#!/usr/bin/env python3
"""Crash tooling (stdlib): symbolized reports, heuristic backtrace, crash history db.

  crash [name] --symbols <dir|elf> [--dump FILE] [--no-stack]
        Plugin summary (`crash`) with `-> func (file:line)` appended to every pc/lr/stack word of a module whose
        ELF is found in --symbols (or $VITA_SYMBOLS): the ELF is picked per module by name, then GNU build-id
        found inside the dump, then load base+size. The raw dump is fetched over the plugin FTP (or --dump FILE,
        which also works with no Vita) for a BACKTRACE. The backtrace is a HEURISTIC, not an unwinder: the pc,
        lr, then a frame-pointer chain (r7/r11 guessed at register-record words 11/15) or, when no chain
        validates, code pointers found on the stack. It can contain stale or miss frames.
        Needs arm-vita-eabi-addr2line (VitaSDK) or llvm-symbolizer on PATH; without one you still get module+offset.
  crash-history [--limit N] [--json] [--clear --yes]
        Db of past crashes in <data dir>/crash-history.json, one row per signature (module+offset of the pc, or
        NULL<-lr for a call through NULL): count, first/last seen, TITLEID, last symbolized frames. Dumps are
        counted once. Filled by crash --symbols, watch-crashes, watch, run, ci, bundle and the web UI Crashes tab.
Segment i of a module maps to the i-th PT_LOAD of its ELF. Without the raw dump the segment comes from the live
`appmods` map when it agrees with the summary (same module, same offset, i.e. the process is still alive), else the first.
"""
import gzip, json, os, re, struct, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vr_paths, vr_tools

SYMBOLS = None                                   # set by `ui --symbols-dir` (never from the browser)
DUMP_NAME = re.compile(r"psp2core-[\w.-]{1,80}\.psp2dmp", re.A)
TIDRE = re.compile(r"-([A-Z0-9]{9})\.psp2dmp$")
PCLR = re.compile(r"^\s*(pc|lr)=0x([0-9a-f]{8})(?: (\S+)\+0x([0-9a-f]+))?", re.M)
MAXDUMP = 64 << 20


class CrashError(Exception):
    pass


def symbols_path(arg=None):
    return arg or SYMBOLS or os.environ.get("VITA_SYMBOLS") or None


# ------------------------------------------------------------------ raw dump ----
class Dump:
    """gzip'd (or plain) ELF core with Sony notes: modules, thread register records, memory segments."""

    def __init__(self, raw):
        try:
            d = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
            if len(d) > MAXDUMP * 4 or d[:4] != b"\x7fELF" or d[4] != 1:
                raise CrashError("not a 32-bit ELF core")
            self.d = d
            phoff, = struct.unpack_from("<I", d, 28)
            es, n = struct.unpack_from("<HH", d, 42)
            self.loads, notes = [], {}
            for i in range(n):
                t, o, va, _, fs, _, _, _ = struct.unpack_from("<8I", d, phoff + i * es)
                if t == 1:
                    self.loads.append((va, fs, o))
                elif t == 4:
                    p, end = o, o + fs
                    while p + 12 <= end:
                        ns, ds, _ = struct.unpack_from("<3I", d, p)
                        name = d[p + 12:p + 12 + ns].rstrip(b"\0").decode("latin-1")
                        dp = p + 12 + ((ns + 3) & ~3)
                        notes[name] = d[dp:dp + ds]
                        p = dp + ((ds + 3) & ~3)
        except (struct.error, OSError, EOFError, ValueError) as e:
            raise CrashError(f"bad dump: {e}")
        mi = notes.get("MODULE_INFO", b"")
        self.mods = []                            # (name, [(base, size), ...]); same scan as plugin/user/crash.c
        for m in re.finditer(rb"[A-Za-z_][A-Za-z0-9_]{3,30}\x00", mi):
            segs = [struct.unpack_from("<II", mi, j) for j in range(m.start() + 0x30, m.start() + 0x70, 8) if j + 8 <= len(mi)]
            segs = [(a, s) for a, s in segs if 0x81000000 <= a < 0x90000000 and 0 < s < 0x2000000]
            if segs:
                self.mods.append((m.group().rstrip(b"\0").decode(), segs))
        r = notes.get("THREAD_REG_INFO", b"")
        self.regs = [struct.unpack_from("<94I", r, k * 0x178) for k in range(len(r) // 0x178)]

    def mod_of(self, x):
        """-> (module, segment index, offset) or None. x may carry the thumb bit."""
        x &= ~1
        for name, segs in self.mods:
            for i, (a, s) in enumerate(segs):
                if a <= x < a + s:
                    return name, i, x - a
        return None

    def read(self, addr, n, clip=False):
        for va, fs, off in self.loads:
            if va <= addr < va + fs and (clip or addr + n <= va + fs):
                n = min(n, va + fs - addr)
                return self.d[off + addr - va:off + addr - va + n]
        return None


APPMOD = re.compile(r"^0x[0-9a-f]{8} ([\w.-]{1,27})((?: [0-9a-f]{8}\+[0-9a-f]{1,8}){1,4})$", re.M | re.A)


class LiveMods:
    """`appmods` text (plugin) -> same mod_of() as Dump, so a live process's segments can place pc/lr."""
    def __init__(self, text):
        self.mods = [(m.group(1), [tuple(int(x, 16) for x in t.split("+")) for t in m.group(2).split()])
                     for m in APPMOD.finditer(text or "")]

    mod_of = Dump.mod_of


def backtrace(d, rec=0, limit=24):
    """-> [(addr, how)]. HEURISTIC (see module docstring). Register layout inferred, not documented:
    r0-r12 = words 4..16, sp = 17, lr = 18, pc = 19 (sp/lr/pc match plugin/user/crash.c)."""
    if rec >= len(d.regs):
        return []
    r = d.regs[rec]
    sp, lr, pc = r[17], r[18], r[19]
    frames = [(pc, "pc")]
    if d.mod_of(lr):
        frames.append((lr, "lr"))
    best = []
    for w in (11, 15):                            # r7 (Thumb frame pointer), r11 (ARM)
        chain, fp = [], r[w]
        for _ in range(limit):
            b = d.read(fp, 8) if fp and fp % 4 == 0 else None
            if not b:
                break
            nfp, nlr = struct.unpack("<II", b)
            if not d.mod_of(nlr):
                break
            chain.append(nlr)
            if nfp <= fp:
                break
            fp = nfp
        if len(chain) > len(best):
            best = chain
    if len(best) >= 2:
        frames += [(a, "fp-chain") for a in best if a != frames[-1][0]]
    else:                                         # stack scan: Thumb return addresses (odd) into a module's first segment
        b = d.read(sp, 512, clip=True) or b""
        for (w,) in struct.iter_unpack("<I", b[:len(b) // 4 * 4]):
            m = d.mod_of(w)
            if w & 1 and m and m[1] == 0 and w != frames[-1][0]:
                frames.append((w, "stack"))
    return frames[:limit]


# ----------------------------------------------------------------- ELF / symbols ----
def elf_info(path):
    """-> ([(vaddr, filesz, memsz)] of PT_LOAD, GNU build-id bytes | None)."""
    with open(path, "rb") as f:
        h = f.read(52)
        if h[:4] != b"\x7fELF" or h[4] != 1:
            raise CrashError(f"{path}: not a 32-bit ELF")
        phoff, = struct.unpack_from("<I", h, 28)
        es, n = struct.unpack_from("<HH", h, 42)
        loads, bid = [], None
        for i in range(n):
            f.seek(phoff + i * es)
            t, o, va, _, fs, ms = struct.unpack("<6I", f.read(24))
            if t == 1:
                loads.append((va, fs, ms))
            elif t == 4 and fs < 65536:
                f.seek(o)
                b, p = f.read(fs), 0
                while p + 12 <= len(b):
                    ns, ds, ty = struct.unpack_from("<3I", b, p)
                    dp = p + 12 + ((ns + 3) & ~3)
                    if b[p + 12:p + 16] == b"GNU\0" and ty == 3:
                        bid = b[dp:dp + ds]
                    p = dp + ((ds + 3) & ~3)
    return loads, bid


def find_elfs(sym):
    if os.path.isfile(sym):
        return [sym]
    out = []
    for root, dirs, files in os.walk(sym):
        if root[len(sym):].count(os.sep) >= 4:
            dirs[:] = []
        out += [os.path.join(root, f) for f in files if f.lower().endswith(".elf")]
        if len(out) > 2000:
            break
    return out


def pick_elf(elfs, mod, dump=None):
    """-> (path | None, why). name, then build-id inside the dump, then base+size, then 'only ELF' for a non-Sce module."""
    stem = re.sub(r"\.(bin|elf|self|suprx|skprx)$", "", mod, flags=re.I).lower()
    mt = lambda p: os.path.getmtime(p)
    exact = [e for e in elfs if os.path.splitext(os.path.basename(e))[0].lower() in (mod.lower(), stem)]
    if exact:
        return max(exact, key=mt), "name"
    infos = {}
    for e in elfs:
        try:
            infos[e] = elf_info(e)
        except (CrashError, OSError, struct.error):
            pass
    if dump:
        for e, (_, bid) in infos.items():
            if bid and bid in dump.d:
                return e, "build-id"
        seg = next((s for n, s in dump.mods if n == mod), [(0, 0)])[0]
        sized = [e for e, (ld, _) in infos.items() if ld and ld[0][0] == seg[0] and abs(ld[0][2] - seg[1]) <= 0x1000]
        if sized:
            return max(sized, key=mt), "load base+size"
    if len(infos) == 1 and not mod.startswith("Sce"):
        return next(iter(infos)), "only ELF given"
    return None, "no matching ELF"


def tool():
    t = vr_tools.addr2line()
    if t:
        return t, "addr2line"
    t = vr_paths.which("llvm-symbolizer")
    return (t, "llvm") if t else (None, None)


def resolve(exe, kind, elf, addrs):
    """-> ['func (file:line)' | None] per address."""
    if kind == "llvm":
        cmd = [exe, f"--obj={elf}", "--demangle", "--inlining=false", "--functions=short"] + [hex(a) for a in addrs]
    else:
        cmd = [exe, "-f", "-C", "-e", elf] + [hex(a) for a in addrs]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    lines = r.stdout.splitlines()
    if kind == "llvm":
        groups = r.stdout.strip().split("\n\n")
        pairs = [g.splitlines()[:2] for g in groups]
    else:
        pairs = [lines[i:i + 2] for i in range(0, len(lines), 2)]
    res = []
    for k in range(len(addrs)):
        p = pairs[k] if k < len(pairs) else []
        fn, loc = (p + ["", ""])[:2]
        res.append(None if not fn or fn.startswith("??") else f"{fn} ({loc.split(' (')[0]})")
    return res


def symbolize(frames, sym, dump=None, exe=None, kind=None, notes=None):
    """frames: [{addr, mod, seg, off, how}] -> fills f['sym'] (str | None). Returns the notes list."""
    notes = notes if notes is not None else []
    if not sym:
        return notes
    if not exe:
        exe, kind = tool()
    if not exe:
        notes.append("no arm-vita-eabi-addr2line / llvm-symbolizer on PATH: module+offset only")
        return notes
    elfs = find_elfs(sym)
    if not elfs:
        notes.append(f"no .elf under {sym}")
        return notes
    for mod in sorted({f["mod"] for f in frames if f.get("mod")}):
        elf, why = pick_elf(elfs, mod, dump)
        fs = [f for f in frames if f.get("mod") == mod]
        if not elf:
            notes.append(f"{mod}: {why}")
            continue
        try:
            loads, _ = elf_info(elf)
            todo = [f for f in fs if f["seg"] < len(loads)]
            # return addresses point after the call: look up the call instruction (-2, Thumb), not the next line
            addrs = [(loads[f["seg"]][0] + f["off"] - (0 if f["how"] == "pc" else 2)) & ~1 for f in todo]
            for f, s in zip(todo, resolve(exe, kind, elf, addrs) if todo else []):
                f["sym"] = s
        except (CrashError, OSError, subprocess.SubprocessError, struct.error) as e:
            notes.append(f"{mod}: {e}")
            continue
        notes.append(f"{mod}: {os.path.basename(elf)} (picked by {why})")
    return notes


# --------------------------------------------------------------------- report ----
def summary_info(text):
    """Plugin `crash` summary -> {name, tid, pc, lr, sig}; pc/lr = (addr, mod|None, off|None) of the first thread record."""
    info = {"name": None, "tid": None, "pc": None, "lr": None}
    m = re.search(r"^dump (\S+)", text, re.M)
    if m:
        info["name"] = m.group(1)
        t = TIDRE.search(m.group(1))
        info["tid"] = t.group(1) if t else None
    if not info["tid"]:                  # real fw names dumps psp2core-<ts>-0x<pid>-eboot.bin: take the crashed thread "@TITLEID"
        t = re.search(r"^CRASHED\? thread rec \d+ uid=\S+ name=@([A-Z0-9]{9})$", text, re.M | re.A)
        info["tid"] = t.group(1) if t else None
    for lab, a, mod, off in PCLR.findall(text):
        if info[lab] is None:
            info[lab] = (int(a, 16), mod or None, int(off, 16) if off else None)
    info["sig"] = signature(info)
    return info


def signature(info):
    pc, lr = info.get("pc"), info.get("lr")
    fmt = lambda x: f"{x[1]}+0x{x[2]:x}" if x and x[1] else f"0x{x[0]:08x}" if x else "?"
    if pc and pc[1]:
        return fmt(pc)
    if pc and pc[0] == 0:
        return "NULL<-" + fmt(lr)
    return "unresolved:" + fmt(pc)


def dump_info(d, name=None):
    """Same dict as summary_info, from a raw dump (record 0)."""
    def at(x):
        m = d.mod_of(x)
        return (x, m[0], m[2]) if m else (x, None, None)
    info = {"name": name, "tid": None, "pc": None, "lr": None}
    if name and TIDRE.search(name):
        info["tid"] = TIDRE.search(name).group(1)
    if d.regs:
        info["pc"], info["lr"] = at(d.regs[0][19]), at(d.regs[0][18])
    info["sig"] = signature(info)
    return info


def report(summary="", dump=None, sym=None, exe=None, kind=None, stack=True, live=None):
    """-> (text, info, frames, notes). Pure: no network. summary = plugin text, dump = Dump | None,
    live = LiveMods | None (used only without a dump, and only where it agrees with the summary)."""
    sym = symbols_path(sym)
    frames, lines, where = [], summary.splitlines(), []
    for i, l in enumerate(lines):                  # pc / lr / wN lines of the summary (module offsets are into segment 0)
        m = vr_tools.ADDR.search(l)
        if m:
            a = int(m.group(2), 16)
            off = int(m.group(4), 16)
            seg = dump.mod_of(a) if dump else live.mod_of(a) if live else None
            if seg and not dump and (seg[0] != m.group(3) or seg[2] != off):
                seg = None                              # live map is another process/layout: do not guess
            f = {"addr": a, "mod": m.group(3), "seg": seg[1] if seg else 0, "off": off,
                 "how": "pc" if m.group(1) == "pc" else "lr"}
            frames.append(f)
            where.append((i, f))
    bt = []
    if dump and stack:
        for a, how in backtrace(dump):
            m = dump.mod_of(a)
            bt.append({"addr": a, "mod": m[0] if m else None, "seg": m[1] if m else 0, "off": m[2] if m else 0, "how": how})
    notes = symbolize(frames + bt, sym, dump, exe, kind) if frames or bt else []
    for i, f in where:
        if f.get("sym"):
            lines[i] += f"  -> {f['sym']}"
    out = "\n".join(lines) + ("\n" if lines else "")
    if bt:
        out += ("backtrace (HEURISTIC: pc, lr, then frame-pointer chain or stack scan; frames may be stale or missing):\n"
                + "".join(f"  #{n} 0x{f['addr']:08x} {(f['mod'] + '+0x%x' % f['off']) if f['mod'] else '?'}"
                          f"{'  -> ' + f['sym'] if f.get('sym') else ''}  [{f['how']}]\n" for n, f in enumerate(bt)))
    if not symbols_path(sym) and (frames or bt):
        notes.append("no symbols given (--symbols DIR|ELF or $VITA_SYMBOLS): module+offset only")
    info = summary_info(summary)
    if dump and info["pc"] is None:                # the summary had no pc (or none was given): take it from the raw dump
        info = dump_info(dump, info["name"])
    if bt:
        info["frames"] = [f"{f['mod']}+0x{f['off']:x}" + (f" {f['sym']}" if f.get("sym") else "") if f["mod"] else f"0x{f['addr']:08x}"
                          for f in bt[:12]]
    return out, info, bt or frames, notes


# --------------------------------------------------------------------- history ----
class History:
    """Json db; signature -> entry. ponytail: read-modify-write without a lock (one dev, one tool at a time)."""

    def __init__(self, path=None):
        self.path = path or os.path.join(vr_paths.data_dir(), "crash-history.json")

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d.get("sigs"), dict) and isinstance(d.get("seen"), list):
                return d
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError):
            try:
                os.replace(self.path, self.path + ".bad")
            except OSError:
                pass
        return {"version": 1, "sigs": {}, "seen": []}

    def add(self, info, now=None):
        """-> (entry, is_new_dump). A dump name is counted once."""
        db = self.load()
        now = now or time.strftime("%Y-%m-%d %H:%M:%S")
        sig, name = info["sig"], info.get("name")
        e = db["sigs"].setdefault(sig, {"sig": sig, "count": 0, "first": now, "last": now, "tid": info.get("tid"), "dumps": [],
                                        "frames": []})
        new = not name or name not in db["seen"] or e["count"] == 0
        if new:
            e["count"] += 1
            e["last"] = now
            if name:
                if name not in db["seen"]:
                    db["seen"] = (db["seen"] + [name])[-500:]
                e["dumps"] = (e["dumps"] + [name])[-10:]
        if info.get("tid"):
            e["tid"] = info["tid"]
        if info.get("frames"):
            e["frames"] = info["frames"]
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(db, f, indent=1)
        os.replace(tmp, self.path)
        return e, new

    def rows(self, limit=0):
        r = sorted(self.load()["sigs"].values(), key=lambda e: e["last"], reverse=True)
        return r[:limit] if limit else r

    def text(self, limit=0):
        rows = self.rows(limit)
        if not rows:
            return "no crashes recorded\n"
        return "".join(f"{e['count']:>3}x  {e['sig']}  {e.get('tid') or '-'}  first {e['first']}  last {e['last']}\n"
                       + "".join(f"        {fr}\n" for fr in e.get("frames", [])[:4]) for e in rows)

    def clear(self):
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass


def note(summary, name=None, path=None):
    """Record a plugin summary in the history; one status line ('' on any failure: never breaks the dev loop)."""
    try:
        info = summary_info(summary)
        if name and not info["name"]:
            info["name"] = name
            t = TIDRE.search(name)
            info["tid"] = t.group(1) if t else None
        e, new = History(path).add(info)
        return f"crash history: {e['sig']} seen {e['count']}x, first {e['first']}" + ("" if new else " (this dump already counted)")
    except Exception:
        return ""


# ------------------------------------------------------------------------ CLI ----
def _opts(rest, spec, flags=()):
    o, pos, it = {k: None for k in spec}, [], iter(rest)
    o.update({f: False for f in flags})
    for a in it:
        if a in spec:
            o[a] = next(it, None)
            if o[a] is None:
                raise CrashError(f"{a} needs a value")
        elif a in flags:
            o[a] = True
        elif a.startswith("--"):
            raise CrashError(f"unknown option {a}")
        else:
            pos.append(a)
    return o, pos


def run(c, rest, out=print, ftp_factory=None, exe=None, kind=None):
    """crash [name] --symbols X [--dump F] [--no-stack]; c may be None with --dump (offline)."""
    o, pos = _opts(rest, ("--symbols", "--dump"), ("--no-stack",))
    if len(pos) > 1 or (pos and not DUMP_NAME.fullmatch(pos[0])):
        raise CrashError("usage: crash [psp2core-....psp2dmp] [--symbols DIR|ELF] [--dump FILE] [--no-stack]")
    name = pos[0] if pos else None
    summary, dump = "", None
    if c is not None:
        summary = c.text("crash" + (" " + name if name else ""))
        m = re.search(r"^dump (\S+)", summary, re.M)
        name = name or (m.group(1) if m else None)
    if o["--dump"]:
        try:
            with open(o["--dump"], "rb") as f:
                dump = Dump(f.read())
        except OSError as e:
            raise CrashError(str(e))
        name = name or os.path.basename(o["--dump"])
    elif c is not None and not o["--no-stack"] and name and DUMP_NAME.fullmatch(name):
        try:
            with (ftp_factory or vr_tools.VitaFtp)(c.ok, c.host, c.token) as f:
                dump = Dump(f.get("/ux0:/data/" + name))
        except Exception as e:
            out(f"(backtrace skipped: could not fetch the dump over FTP: {e})")
    live = None
    if dump is None and c is not None:               # no raw dump: a still-running process's map fixes segments
        try:
            live = LiveMods(c.text("appmods"))
        except Exception:
            live = None
    text, info, _, notes = report(summary, dump, o["--symbols"], exe, kind, stack=not o["--no-stack"], live=live)
    if name and not info.get("name"):
        info["name"] = name
        t = TIDRE.search(name)
        info["tid"] = t.group(1) if t else None
    out(text, end="")
    for n in notes:
        out("symbols: " + n)
    e, new = History().add(info)
    out(f"crash history: {e['sig']} seen {e['count']}x, first {e['first']}" + ("" if new else " (this dump already counted)"))


def history_cmd(rest, out=print, path=None):
    o, pos = _opts(rest, ("--limit",), ("--json", "--clear", "--yes"))
    if pos or (o["--limit"] and not o["--limit"].isdigit()):
        raise CrashError("usage: crash-history [--limit N] [--json] [--clear --yes]")
    h = History(path)
    if o["--clear"]:
        if not o["--yes"]:
            raise CrashError("--clear deletes the whole history: add --yes")
        h.clear()
        return out("crash history cleared")
    lim = int(o["--limit"] or 0)
    out(json.dumps(h.rows(lim), indent=1) if o["--json"] else h.text(lim), end="" if not o["--json"] else "\n")


# ------------------------------------------------------------------- selftest ----
def _build_core(base=0x81000000, name="game_main", bid=b"", sp=0x40100000, chain=True):
    """Synthetic psp2dmp: 2 notes (modules + one register record) + a stack PT_LOAD."""
    mi = name.encode().ljust(0x30, b"\0") + struct.pack("<II", base, 0x20000) + struct.pack("<II", base + 0x100000, 0x1000) + bid
    mi += b"\0" * 0x20
    regs = [0] * 94
    pc, lr = base + 0x1011, base + 0x2021                   # Thumb addresses
    regs[19], regs[18], regs[17] = pc, lr, sp
    regs[11] = sp + 0x10 if chain else 0                    # r7 = frame pointer -> [saved fp, lr]
    stack = bytearray(0x100)
    if chain:
        struct.pack_into("<II", stack, 0x10, sp + 0x30, base + 0x3031)
        struct.pack_into("<II", stack, 0x30, sp + 0x50, base + 0x4041)
        struct.pack_into("<II", stack, 0x50, 0, base + 0x5051)
    else:
        struct.pack_into("<I", stack, 0x08, base + 0x6061)   # stack scan finds this one (and not the even word below)
        struct.pack_into("<I", stack, 0x0C, base + 0x7070)
    notes = b""
    for nm, data in (("MODULE_INFO", mi), ("THREAD_REG_INFO", struct.pack("<94I", *regs))):
        nb = nm.encode() + b"\0"
        notes += struct.pack("<3I", len(nb), len(data), 0) + nb.ljust((len(nb) + 3) & ~3, b"\0") + data.ljust((len(data) + 3) & ~3, b"\0")
    ph = 52 + 32 * 2
    hdr = bytearray(52)
    hdr[:5] = b"\x7fELF\x01"
    struct.pack_into("<I", hdr, 28, 52)
    struct.pack_into("<HH", hdr, 42, 32, 2)
    p1 = struct.pack("<8I", 4, ph, 0, 0, len(notes), 0, 0, 4)
    p2 = struct.pack("<8I", 1, ph + len(notes), sp, 0, len(stack), len(stack), 6, 4)
    return bytes(hdr) + p1 + p2 + notes + bytes(stack)


def _build_elf(path, base=0x81000000, bid=None):
    ph = [struct.pack("<8I", 1, 0, base, 0, 0x100, 0x20000, 5, 4)]
    if bid:
        note = struct.pack("<3I", 4, len(bid), 3) + b"GNU\0" + bid
        ph.append(struct.pack("<8I", 4, 52 + 64, 0, 0, len(note), len(note), 4, 4))
    hdr = bytearray(52)
    hdr[:5] = b"\x7fELF\x01"
    struct.pack_into("<I", hdr, 28, 52)
    struct.pack_into("<HH", hdr, 42, 32, len(ph))
    body = bytes(hdr) + b"".join(ph)
    with open(path, "wb") as f:
        f.write(body.ljust(52 + 64, b"\0") + (note if bid else b""))


def selftest():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        core = _build_core()
        dm = Dump(gzip.compress(core))
        assert dm.mods == [("game_main", [(0x81000000, 0x20000), (0x81100000, 0x1000)])], dm.mods
        assert dm.mod_of(0x81100010) == ("game_main", 1, 0x10) and dm.mod_of(0x90000000) is None
        bt = backtrace(dm)
        assert [h for _, h in bt] == ["pc", "lr", "fp-chain", "fp-chain", "fp-chain"], bt
        assert [hex(a) for a, _ in bt][2:] == [hex(0x81003031), hex(0x81004041), hex(0x81005051)], bt
        bt2 = backtrace(Dump(_build_core(chain=False)))
        assert [h for _, h in bt2] == ["pc", "lr", "stack"] and bt2[2][0] == 0x81006061, bt2     # even word 0x81007070 ignored
        for bad in (b"", b"\x7fELF\x02" + b"\0" * 60, b"nope"):
            try:
                Dump(bad)
                raise AssertionError("bad dump accepted")
            except CrashError:
                pass
        # ELF pick: name, build-id, base+size, only-ELF, none
        bid = bytes(range(20))
        sd = os.path.join(d, "syms")
        os.makedirs(os.path.join(sd, "sub"))
        _build_elf(os.path.join(sd, "game_main.elf"))
        _build_elf(os.path.join(sd, "sub", "other.elf"), bid=bid)
        elfs = find_elfs(sd)
        assert pick_elf(elfs, "game_main.bin") == (os.path.join(sd, "game_main.elf"), "name")
        assert pick_elf(elfs, "zz_mod")[0] is None
        dm_b = Dump(_build_core(name="zz_mod", bid=bid))
        assert pick_elf(elfs, "zz_mod", dm_b) == (os.path.join(sd, "sub", "other.elf"), "build-id")
        os.remove(os.path.join(sd, "sub", "other.elf"))
        assert pick_elf(find_elfs(sd), "zz_mod", dm_b)[1] == "load base+size"
        assert pick_elf([os.path.join(sd, "game_main.elf")], "app_x")[1] == "only ELF given"
        assert pick_elf([os.path.join(sd, "game_main.elf")], "SceLibKernel")[0] is None
        # symbolization through a fake addr2line (POSIX shell script) and the whole report
        summary = ("dump psp2core-2026-11-26-10-00-00-ABCD12345.psp2dmp\nCRASHED? thread rec 0 uid=0x1 name=main\n"
                   " pc=0x81001011 game_main+0x1011\n lr=0x81002021 game_main+0x2021\n sp=0x40100000\n"
                   " w5=0x81100010 game_main+0x10\nmodules (1):\n game_main 81000000+20000\n")
        lm = LiveMods("appmods pid=0x40010003 n=2 total=2\nuid        name segments\n"
                      "0x40010011 game_main 81000000+20000 81100000+1000\n0x40010013 SceLibKernel 8a000000+8000\nbad line\n")
        assert lm.mods == [("game_main", [(0x81000000, 0x20000), (0x81100000, 0x1000)]), ("SceLibKernel", [(0x8a000000, 0x8000)])]
        fr = report(summary, None, None, stack=False, live=lm)[2]
        assert [f["seg"] for f in fr] == [0, 0, 1], fr                # w5 lies in the live data segment
        fr = report(summary, None, None, stack=False, live=LiveMods("0x40010011 game_main 82000000+20000 82100000+1000\n"))[2]
        assert [f["seg"] for f in fr] == [0, 0, 0], fr                # other layout (app relaunched): no guess
        info = summary_info(summary)
        assert info["sig"] == "game_main+0x1011" and info["tid"] == "ABCD12345" and info["name"].startswith("psp2core-2026"), info
        assert summary_info(" pc=0x00000000 (NULL call?)\n lr=0x81002021 game_main+0x2021\n")["sig"] == "NULL<-game_main+0x2021"
        assert summary_info(" pc=0xdeadbeef\n")["sig"] == "unresolved:0xdeadbeef"
        real = ("dump psp2core-1795689486-0x0000072d0b-eboot.bin.psp2dmp\nCRASHED? thread rec 0 uid=0x40010003 name=@PLVTB0001\n"
                " pc=0x8107c19c\nother thread rec 2 uid=0x400100f7 name=@pvremote\n")    # real fw 3.65 reply
        assert summary_info(real)["tid"] == "PLVTB0001" and summary_info(real.replace("@PLVTB0001", "@SceMain"))["tid"] is None
        text, inf, frames, notes = report(summary, dm, sd)             # no tool configured: honest note, still a backtrace
        if os.name == "posix":
            fake = os.path.join(d, "a2l")
            with open(fake, "w") as f:
                f.write("#!/bin/sh\nshift 4\nfor a; do echo fn_$a; echo src.c:1; done\n")
            os.chmod(fake, 0o755)
            text, inf, frames, notes = report(summary, dm, sd, exe=fake, kind="addr2line")
            assert " pc=0x81001011 game_main+0x1011  -> fn_0x81001010 (src.c:1)" in text, text
            assert "w5=0x81100010 game_main+0x10\n" in text, text          # segment 1 but the ELF has one PT_LOAD: no guess
            assert "#2 0x81003031 game_main+0x3030  -> fn_0x8100302e (src.c:1)  [fp-chain]" in text, text   # -2: call site
            assert "HEURISTIC" in text and any("picked by name" in n for n in notes), notes
            assert inf["frames"][0].startswith("game_main+0x1010 fn_"), inf
        else:
            assert "HEURISTIC" in text
        # history: dedupe by dump name, counts, ordering, persistence, corrupt file
        h = History(os.path.join(d, "h.json"))
        e, new = h.add(dict(info, name="psp2core-1-ABCD12345.psp2dmp"), now="2026-01-01 10:00:00")
        assert new and e["count"] == 1
        e, new = h.add(dict(info, name="psp2core-1-ABCD12345.psp2dmp"), now="2026-01-02 10:00:00")
        assert not new and e["count"] == 1 and e["last"] == "2026-01-01 10:00:00"
        e, new = h.add(dict(info, name="psp2core-2-ABCD12345.psp2dmp"), now="2026-01-03 10:00:00")
        assert new and e["count"] == 2 and e["first"] == "2026-01-01 10:00:00" and e["last"] == "2026-01-03 10:00:00"
        h.add(dict(info, sig="other+0x1", name="psp2core-3-ABCD12345.psp2dmp"), now="2026-01-04 10:00:00")
        assert [r["sig"] for r in h.rows()] == ["other+0x1", "game_main+0x1011"] and "  2x  game_main+0x1011" in h.text()
        assert "game_main+0x1011" in History(h.path).text()
        assert note(summary, path=h.path).startswith("crash history: game_main+0x1011 seen 3x"), note(summary, path=h.path)
        with open(h.path, "w") as f:
            f.write("{broken")
        assert h.rows() == [] and os.path.exists(h.path + ".bad")
        # CLI: offline --dump, history cmd, --clear needs --yes
        got = []
        hp = os.path.join(d, "cli.json")
        old_home = os.environ.get("VITA_REMOTE_HOME")
        os.environ["VITA_REMOTE_HOME"] = d
        try:
            dp = os.path.join(d, "psp2core-9-ABCD12345.psp2dmp")
            with open(dp, "wb") as f:
                f.write(gzip.compress(core))
            run(None, ["--dump", dp, "--symbols", sd], lambda *a, end="\n": got.append("".join(map(str, a)) + end))
            joined = "".join(got)
            assert "backtrace" in joined and "crash history: game_main+0x1010 seen 1x" in joined, joined
            got.clear()
            history_cmd([], lambda *a, end="\n": got.append("".join(map(str, a)) + end))
            assert "game_main+0x1010" in got[0] and "ABCD12345" in got[0], got
            got.clear()
            history_cmd(["--json"], lambda *a, end="\n": got.append("".join(map(str, a)) + end))
            assert json.loads(got[0])[0]["count"] == 1
            try:
                history_cmd(["--clear"], print)
                raise AssertionError("clear without --yes")
            except CrashError:
                pass
            history_cmd(["--clear", "--yes"], lambda *a, **k: None)
            assert History().rows() == []
        finally:
            if old_home is None:
                os.environ.pop("VITA_REMOTE_HOME", None)
            else:
                os.environ["VITA_REMOTE_HOME"] = old_home
        for bad in (["--bogus"], ["../x"], ["a", "b"]):
            try:
                run(None, bad)
                raise AssertionError(bad)
            except CrashError:
                pass
    print("vr_crash selftest OK: dump parse, fp-chain/stack backtrace, elf pick (name/build-id/base+size), symbolize, history dedupe/persist/corrupt, CLI")


if __name__ == "__main__":
    selftest() if sys.argv[1:2] == ["selftest"] else print(__doc__)
