#!/usr/bin/env python3
"""vita-remote helpers (stdlib): crash watcher, diagnostics bundle, taiHEN plugin manager.

  watch-crashes [--interval s] [--elf app.elf] [--module NAME]
  bundle [out.zip]
  plugins list | enable <name> | disable <name>  [--section S] [--force] [--backup-dir D]

Plugin manager edits ur0:tai/config.txt over the plugin's own FTP: backs it up to this
Mac and to ur0:tai/config.txt.bak-<ts>, only comments/uncomments lines (never deletes),
refuses this plugin's own modules and henkaku's unless --force, re-downloads to verify.
`python3 vr_tools.py selftest` runs the config-edit unit tests (no Vita needed).
"""
import ftplib, gzip, io, json, os, re, shutil, struct, subprocess, sys, tempfile, time, zipfile

CMDS = ("watch-crashes", "bundle", "plugins")
CONFIG = "/ur0:/tai/config.txt"
# Lines we refuse to toggle without --force: this plugin (losing it = no remote recovery)
# and HENkaku itself (homebrew stops loading).
PROTECTED = re.compile(r"(?:^|/)(?:plusvita_remote[\w-]*|henkaku)\.s[ku]prx$", re.I)
MODULE = re.compile(r"[a-z]{2}\d:\S+\.s[ku]prx$", re.I)
RECOVERY = """recovery if the Vita misbehaves after the reboot:
  1. hold L while powering on (taiHEN skips all plugins)
  2. restore over VitaShell FTP (SELECT, port 1337): put the Mac backup back as ur0:tai/config.txt,
     or rename ur0:tai/{bak} to config.txt
  3. reboot"""


class ToolError(Exception):
    pass


# ------------------------------------------------------------- config.txt logic ----
def parse_config(text):
    """-> [{line, section, path, enabled, protected}] for every module line (commented or not)."""
    out, section = [], None
    for i, raw in enumerate(text.splitlines()):
        s = raw.strip()
        if s.startswith("*"):
            section = s[1:].strip()
            continue
        body = s.lstrip("#").strip()
        if section and MODULE.fullmatch(body):
            out.append({"line": i, "section": section, "path": body, "enabled": not s.startswith("#"),
                        "protected": bool(PROTECTED.search(body))})
    return out


def find_entry(entries, name, section=None):
    """name = full path or file name (extension optional), case-insensitive."""
    n = name.lower()
    hits = [e for e in entries
            if (section is None or e["section"].lower() == section.lower().lstrip("*"))
            and n in (e["path"].lower(), e["path"].lower().rsplit("/", 1)[-1],
                      e["path"].lower().rsplit("/", 1)[-1].rsplit(".", 1)[0])]
    if not hits:
        raise ToolError(f"no plugin line matches {name!r}" + (f" in *{section}" if section else ""))
    if len(hits) > 1:
        raise ToolError(f"{name!r} matches several lines, add --section: " +
                        ", ".join(f"*{e['section']} {e['path']}" for e in hits))
    return hits[0]


def toggle_config(text, name, enable, section=None, force=False):
    """-> (new_text, entry, changed). Only adds/removes a leading '# ' on one line."""
    e = find_entry(parse_config(text), name, section)
    if e["protected"] and not force:
        raise ToolError(f"refusing to touch {e['path']} (this plugin / HENkaku); use --force if you mean it")
    if e["enabled"] == enable:
        return text, e, False
    lines = text.splitlines(keepends=True)
    raw = lines[e["line"]]
    body = raw.rstrip("\r\n")
    eol = raw[len(body):]
    ind = body[:len(body) - len(body.lstrip())]
    if enable:
        new = ind + body.strip().lstrip("#").strip()
    else:
        new = ind + "# " + body.strip()
    lines[e["line"]] = new + eol
    return "".join(lines), dict(e, enabled=enable), True


# ------------------------------------------------------------------- FTP access ----
class VitaFtp:
    """Plugin FTP session; turns `ftp on` if it was off and back off afterwards.
    send(line) -> reply line (the plugin command channel)."""

    def __init__(self, send, ip, token):
        self.send, self.ip, self.token, self.started = send, ip, token, False

    def __enter__(self):
        st = self.send("ftp status")
        m = re.search(r"state=on port=(\d+)", st)
        if not m:
            r = self.send("ftp on")
            m = re.search(r"port=(\d+)", r)
            if not r.startswith("ok") or not m:
                raise ToolError(f"ftp on: {r}")
            self.started = True
        self.f = ftplib.FTP()
        try:
            self.f.connect(self.ip, int(m.group(1)), timeout=20)
            self.f.login("pv", self.token)
        except BaseException:              # bad login/timeout: close the socket and turn FTP back off
            self.f.close()
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        try:
            self.f.quit()
        except Exception:                  # quit failed (dead/stalled server): still free our socket
            self.f.close()
        if self.started:
            try:
                self.send("ftp off")
            except Exception:
                pass

    def get(self, path):
        b = io.BytesIO()
        self.f.retrbinary(f"RETR {path}", b.write)
        return b.getvalue()

    def put(self, path, data):
        self.f.storbinary(f"STOR {path}", io.BytesIO(data))

    def names(self, path):
        return [n.rsplit("/", 1)[-1] for n in self.f.nlst(path)]


def plugins(send, ip, token, rest, out=print, backup_dir=None, ftp_factory=None):
    """CLI/UI entry. Returns the parsed entries (list) or the toggled entry."""
    av, opt = [], {"--section": None, "--backup-dir": backup_dir, "--force": False}
    it = iter(rest)
    for a in it:
        if a == "--force":
            opt[a] = True
        elif a in opt:
            opt[a] = next(it, None)
        else:
            av.append(a)
    if not av or av[0] not in ("list", "enable", "disable") or len(av) != (1 if av[0] == "list" else 2):
        raise ToolError("usage: plugins list | enable <name> | disable <name> [--section S] [--force]")
    with (ftp_factory or VitaFtp)(send, ip, token) as ftp:
        orig = ftp.get(CONFIG)
        text = orig.decode("utf-8", "replace")
        if av[0] == "list":
            entries = parse_config(text)
            for e in entries:
                out(f"{'on ' if e['enabled'] else 'off'} *{e['section']:<10} {e['path']}"
                    + ("  [protected]" if e["protected"] else ""))
            return entries
        new, e, changed = toggle_config(text, av[1], av[0] == "enable", opt["--section"], opt["--force"])
        if not changed:
            out(f"{e['path']} in *{e['section']} is already {'enabled' if e['enabled'] else 'disabled'}; nothing written")
            return e
        ts = time.strftime("%Y%m%d-%H%M%S")
        bdir = opt["--backup-dir"] or os.path.join(__import__("vr_paths").data_dir(), "backups")
        os.makedirs(bdir, exist_ok=True)
        local = os.path.join(bdir, f"config.txt.{ts}")
        with open(local, "wb") as f:
            f.write(orig)
        bak = f"config.txt.bak-{ts}"
        ftp.put(f"/ur0:/tai/{bak}", orig)
        if ftp.get(f"/ur0:/tai/{bak}") != orig:
            raise ToolError(f"backup ur0:tai/{bak} did not verify; config.txt NOT changed")
        out(f"backup: {local} and ur0:tai/{bak}")
        ftp.put(CONFIG, new.encode())
        got = ftp.get(CONFIG)
        if got != new.encode():
            ftp.put(CONFIG, orig)
            raise ToolError("verify failed after write; original config.txt re-uploaded "
                            f"({'ok' if ftp.get(CONFIG) == orig else 'RESTORE ALSO FAILED: use the backup'})")
        out(f"{'enabled' if e['enabled'] else 'disabled'} *{e['section']} {e['path']} (verified). "
            "Takes effect after a reboot (`restart`).")
        out(RECOVERY.format(bak=bak))
        return e


# --------------------------------------------------------------- crash watcher ----
ADDR = re.compile(r"\b(pc|lr|w\d+)=0x([0-9a-f]{8}) (\S+)\+0x([0-9a-f]+)")


def elf_base(path):
    """Virtual address of the first PT_LOAD segment of a 32-bit LE ELF."""
    with open(path, "rb") as f:
        h = f.read(52)
        if h[:4] != b"\x7fELF" or h[4] != 1:
            raise ToolError(f"{path}: not a 32-bit ELF")
        phoff, = struct.unpack_from("<I", h, 28)
        phentsize, phnum = struct.unpack_from("<HH", h, 42)
        for i in range(phnum):
            f.seek(phoff + i * phentsize)
            ptype, _, vaddr = struct.unpack("<III", f.read(12))
            if ptype == 1:
                return vaddr
    raise ToolError(f"{path}: no PT_LOAD segment")


def addr2line():
    return __import__("vr_paths").which("arm-vita-eabi-addr2line") or next(
        (p for p in [os.path.expanduser("~/vitasdk/bin/arm-vita-eabi-addr2line")] if os.access(p, os.X_OK)), None)


def symbolize(summary, elf, module=None, tool=None):
    """Append ' -> func (file:line)' to pc/lr/stack lines of `module` (default: any non-Sce* module).
    ponytail: assumes the offset is into the ELF's first PT_LOAD (text); data-segment hits are wrong."""
    tool = tool or addr2line()
    if not tool:
        return summary + "(symbolize: arm-vita-eabi-addr2line not found)\n"
    base, lines, want = elf_base(elf), summary.splitlines(), []
    for i, l in enumerate(lines):
        m = ADDR.search(l)
        if m and (m.group(3) == module if module else not m.group(3).startswith("Sce")):
            want.append((i, base + int(m.group(4), 16)))
    if not want:
        return summary
    r = subprocess.run([tool, "-f", "-C", "-e", elf] + [hex(a & ~1) for _, a in want],
                       capture_output=True, text=True, timeout=30)
    res = r.stdout.splitlines()
    for k, (i, _) in enumerate(want):
        if 2 * k + 1 < len(res):
            lines[i] += f"  -> {res[2 * k]} ({res[2 * k + 1]})"
    return "\n".join(lines) + "\n"


def dump_names(text):
    return [l.split()[0] for l in text.splitlines() if l.startswith("psp2core-")]


def watch_crashes(text_cmd, rest, out=print, sleep=time.sleep, polls=None, hist_path=None):
    """text_cmd(line) -> body. Prints a summary for every dump that appears after start."""
    opt = {"--interval": "5", "--elf": None, "--module": None}
    it = iter(rest)
    for a in it:
        if a not in opt:
            raise ToolError("usage: watch-crashes [--interval s] [--elf app.elf] [--module NAME]")
        opt[a] = next(it, None)
    if opt["--elf"] and not os.path.isfile(opt["--elf"]):
        raise ToolError(f"no such ELF: {opt['--elf']}")
    seen = set(dump_names(text_cmd("crashes")))
    out(f"watching for new crash dumps ({len(seen)} existing; Ctrl-C to stop)")
    n = 0
    try:
        while polls is None or n < polls:
            n += 1
            sleep(float(opt["--interval"]))
            for name in dump_names(text_cmd("crashes")):
                if name in seen:
                    continue
                seen.add(name)
                summ = text_cmd(f"crash {name}")
                if opt["--elf"]:
                    summ = symbolize(summ, opt["--elf"], opt["--module"])
                import vr_crash
                h = vr_crash.note(summ, name, hist_path)             # crash history line (count, first seen), '' on failure
                out(f"\a=== NEW CRASH {time.strftime('%H:%M:%S')} {name}\n{summ}" + (h + "\n" if h else ""), end="")
    except KeyboardInterrupt:
        pass


# --------------------------------------------------------------------- bundle ----
def redact(data, token):
    """Same-length overwrite of the token (keeps binary layouts intact); gzip members too."""
    if not token or token == "open" or len(token) < 16:
        return data
    if data[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(data)
            if token.encode() in raw:
                return gzip.compress(redact(raw, token))
            return data
        except (OSError, EOFError):
            pass
    return data.replace(token.encode(), b"X" * len(token))


SECRET_NAME = re.compile(r"token", re.I)
SAFE_ENTRY = re.compile(r"[\w][\w .@+=,()-]{0,100}", re.A)     # no '/', '\\', leading dot, '..'


def bundle(c, rest, out=print, ftp_factory=None):
    """Zip of info/perf/fps/threads/log/applog/crash summary+raw dump/screenshot/config."""
    import vita_remote as vr
    path = rest[0] if rest else time.strftime("vita-bundle-%Y%m%d-%H%M%S.zip")
    token = c.token
    man = {"created": time.strftime("%Y-%m-%d %H:%M:%S"), "host": c.host, "files": {}, "errors": {}}
    z = zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED)

    def add(name, data, what):
        if isinstance(data, str):
            data = data.encode()
        z.writestr(name, redact(data, token))
        man["files"][name] = what

    def step(name, what, fn):
        try:
            add(name, fn(), what)
        except Exception as e:
            man["errors"][name] = str(e) or type(e).__name__

    info = ""
    try:
        info = c.ok("info")
    except Exception as e:
        man["errors"]["info.txt"] = str(e)
    if info:
        add("info.txt", info.replace(" ", "\n") + "\n", "plugin `info`")
    step("perf.txt", "`perf`", lambda: c.ok("perf") + "\n")
    step("fps.txt", "`fps 1`", lambda: c.ok("fps 1") + "\n")
    step("threads.txt", "`threads` (app on screen)", lambda: c.text("threads"))
    step("appmods.txt", "`appmods` (app on screen: module segments for symbolizing)", lambda: c.text("appmods"))
    step("log.txt", "plugin log ring (`log 1000`)", lambda: c.log(1000))
    kv = dict(t.split("=", 1) for t in info.split()[1:] if "=" in t)
    tid = next((t for t in (kv.get("fb0_title"), kv.get("fb1_title"))
                if t and re.fullmatch(r"[A-Z0-9]{9}", t) and not t.startswith("NPXS")), None)
    if tid:
        step(f"applog-{tid}.txt", f"`applog {tid} 500`", lambda: c.text(f"applog {tid} 500"))
    else:
        man["errors"]["applog"] = "no app on screen"
    crashes = ""
    try:
        crashes = c.text("crashes")
        add("crashes.txt", crashes, "`crashes`")
    except Exception as e:
        man["errors"]["crashes.txt"] = str(e)
    names = dump_names(crashes)
    if names:
        step("crash-summary.txt", f"`crash` ({names[0]})", lambda: c.text(f"crash {names[0]}"))

    def history():
        import vr_crash
        if names and "crash-summary.txt" in man["files"]:
            vr_crash.note(c.text(f"crash {names[0]}"), names[0])
        return vr_crash.History().text()
    step("crash-history.txt", "Mac-side crash history (vr_crash)", history)

    def shot():
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.png")
            vr.ppm_to_png(c.shot(), p)
            return open(p, "rb").read()
    step("screenshot.png", "`shot`", shot)
    try:
        with (ftp_factory or VitaFtp)(c.ok, c.host, token) as ftp:
            step("config/tai-config.txt", "ur0:tai/config.txt", lambda: ftp.get(CONFIG))
            for n in ftp.names("/ux0:/data/pvremote"):
                if not SAFE_ENTRY.fullmatch(n):               # names come from the device: no zip-slip / odd bytes
                    man["errors"][f"config/pvremote/{n!r}"[:80]] = "skipped (unsafe file name)"
                    continue
                if SECRET_NAME.search(n):
                    man["files"][f"config/pvremote/{n}"] = "EXCLUDED (secret)"
                    continue
                step(f"config/pvremote/{n}", f"ux0:data/pvremote/{n}",
                     lambda n=n: ftp.get(f"/ux0:/data/pvremote/{n}"))
            if names:
                step(f"dumps/{names[0]}", "newest raw dump (token bytes overwritten)",
                     lambda: ftp.get(f"/ux0:/data/{names[0]}"))
    except Exception as e:
        man["errors"]["ftp"] = str(e) or type(e).__name__
    z.writestr("manifest.json", redact(json.dumps(man, indent=1).encode(), token))
    z.close()
    out(f"saved {path}: {len(man['files'])} entries, {len(man['errors'])} errors"
        + "".join(f"\n  {k}: {v}" for k, v in man["errors"].items()))
    return man


# ------------------------------------------------------------------------ CLI ----
def run(c, cmd, rest, out=print):
    try:
        if cmd == "watch-crashes":
            watch_crashes(c.text, rest, out)
        elif cmd == "bundle":
            bundle(c, rest, out)
        elif cmd == "plugins":
            plugins(c.ok, c.host, c.token, rest, out)
    except (ToolError, ftplib.Error) as e:
        import vita_remote as vr
        raise vr.RemoteError(str(e))


SAMPLE = """# taiHEN config
*KERNEL
ur0:tai/henkaku.skprx
ur0:tai/plusvita_remote_kernel.skprx
# ux0:tai/old_kernel.skprx
*main
ur0:tai/henkaku.suprx
ur0:tai/plusvita_remote.suprx
*NPXS10015
ur0:tai/henkaku.suprx
ur0:tai/wifiturbo_settings.suprx
*PLVTB0001
# ux0:tai/fps.suprx
\tux0:tai/fps2.suprx\r
*ALL
ux0:tai/notes.txt
"""


def selftest():
    import socket
    sk = socket.socket(); sk.bind(("127.0.0.1", 0)); dead = sk.getsockname()[1]; sk.close()   # nothing listens
    sent = []
    send = lambda l: sent.append(l) or ("ok ftp state=off" if l == "ftp status" else f"ok ftp on port={dead}")
    try:
        with VitaFtp(send, "127.0.0.1", "t"):
            raise AssertionError("connect to a dead port succeeded")
    except OSError:
        pass
    assert sent[-1] == "ftp off", sent            # regression: a failed login left the plugin FTP on
    e = parse_config(SAMPLE)
    by = {(x["section"], x["path"]): x for x in e}
    assert len(e) == 9, e
    assert by[("KERNEL", "ux0:tai/old_kernel.skprx")]["enabled"] is False
    assert by[("main", "ur0:tai/plusvita_remote.suprx")]["protected"]
    assert by[("NPXS10015", "ur0:tai/henkaku.suprx")]["protected"]
    assert not by[("NPXS10015", "ur0:tai/wifiturbo_settings.suprx")]["protected"]
    assert ("ALL", "ux0:tai/notes.txt") not in by                     # not a module
    # disable / enable round trip touches exactly one line
    t, ent, ch = toggle_config(SAMPLE, "wifiturbo_settings", False)
    assert ch and "# ur0:tai/wifiturbo_settings.suprx\n" in t and len(t.splitlines()) == len(SAMPLE.splitlines())
    diff = [(a, b) for a, b in zip(SAMPLE.splitlines(), t.splitlines()) if a != b]
    assert diff == [("ur0:tai/wifiturbo_settings.suprx", "# ur0:tai/wifiturbo_settings.suprx")], diff
    t2, _, ch = toggle_config(t, "ur0:tai/wifiturbo_settings.suprx", True)
    assert ch and t2 == SAMPLE
    # idempotent
    assert toggle_config(SAMPLE, "wifiturbo_settings.suprx", True)[2] is False
    # enable a commented line; CRLF + indentation kept
    t, _, _ = toggle_config(SAMPLE, "fps", True)
    assert "\nux0:tai/fps.suprx\n" in t
    t, _, _ = toggle_config(SAMPLE, "fps2", False)
    assert "\t# ux0:tai/fps2.suprx\r\n" in t
    # protected without / with force
    for name, sec in (("plusvita_remote", None), ("plusvita_remote_kernel", None), ("henkaku.skprx", None),
                      ("henkaku", "NPXS10015")):
        try:
            toggle_config(SAMPLE, name, False, sec)
            raise AssertionError(name)
        except ToolError as x:
            assert "refusing" in str(x), x
    t, _, ch = toggle_config(SAMPLE, "plusvita_remote", False, force=True)
    assert ch and "# ur0:tai/plusvita_remote.suprx" in t
    # ambiguous / missing / section filter
    for name, sec in (("henkaku.suprx", None), ("nope", None), ("fps", "main")):
        try:
            toggle_config(SAMPLE, name, False, sec, force=True)
            raise AssertionError(name)
        except ToolError:
            pass
    assert toggle_config(SAMPLE, "henkaku.suprx", False, "*main", force=True)[1]["section"] == "main"
    # redaction: plain and gzip
    tok = "0123456789abcdef0123456789abcdef"
    assert tok.encode() not in redact(b"a" + tok.encode() + b"b", tok)
    assert len(redact(b"a" + tok.encode(), tok)) == 33
    assert tok.encode() not in gzip.decompress(redact(gzip.compress(tok.encode() * 3), tok))
    assert all(SAFE_ENTRY.fullmatch(n) for n in ("status.txt", "boot.log", "lockref.bin", "head.bin"))
    assert not any(SAFE_ENTRY.fullmatch(n) for n in ("..", ".", "../x", "a/b", "a\\b", ".hidden", "", "x\n"))
    # watcher: baseline, then one new dump
    got = []

    def tc(line):
        return next(seq) if line == "crashes" else f"dump {line.split()[1]}\n pc=0x81000010 eboot.bin+0x10\n"
    seq = iter(["psp2core-1.psp2dmp 1 t\n", "psp2core-1.psp2dmp 1 t\n",
                "psp2core-2.psp2dmp 2 t\npsp2core-1.psp2dmp 1 t\n"])
    with tempfile.TemporaryDirectory() as hd:
        hp = os.path.join(hd, "h.json")
        watch_crashes(tc, ["--interval", "0"], out=lambda *a, end="\n": got.append("".join(a)), polls=2, hist_path=hp)
        import vr_crash
        assert [r["sig"] for r in vr_crash.History(hp).rows()] == ["eboot.bin+0x10"], vr_crash.History(hp).rows()
    assert len(got) == 2 and "NEW CRASH" in got[1] and "psp2core-2" in got[1] and "psp2core-1" not in got[1], got
    assert "crash history: eboot.bin+0x10 seen 1x" in got[1], got
    # symbolize with a fake addr2line and a minimal ELF (PT_LOAD at 0x81000000)
    with tempfile.TemporaryDirectory() as d:
        elf = os.path.join(d, "a.elf")
        hdr = bytearray(52 + 32)
        hdr[:5] = b"\x7fELF\x01"
        struct.pack_into("<I", hdr, 28, 52)
        struct.pack_into("<HH", hdr, 42, 32, 1)
        struct.pack_into("<III", hdr, 52, 1, 0, 0x81000000)
        open(elf, "wb").write(hdr)
        if os.name == "posix":                  # the fake addr2line is a /bin/sh script
            fake = os.path.join(d, "a2l")
            open(fake, "w").write("#!/bin/sh\nshift 4\nfor a; do echo fn_$a; echo src.c:1; done\n")
            os.chmod(fake, 0o755)
            s = symbolize(" pc=0x81000011 eboot.bin+0x11\n lr=0x81100000 SceLibKernel+0x20\n", elf, tool=fake)
            assert "-> fn_0x81000010 (src.c:1)" in s and "SceLibKernel+0x20\n" in s, s
    # plugins() end to end on a fake FTP: backups, one-line change, verify, protected refusal
    class FakeFtp:
        files = {CONFIG: SAMPLE.encode(), "/ux0:/data/pvremote/token.txt": tok.encode()}

        def __init__(self, *a):
            pass
        __enter__ = lambda self: self
        __exit__ = lambda self, *e: None
        get = lambda self, p: self.files[p]
        names = lambda self, p: [k.rsplit("/", 1)[-1] for k in self.files if k.startswith(p + "/")]

        def put(self, p, d):
            self.files[p] = d
    with tempfile.TemporaryDirectory() as d:
        log = []
        plugins(None, "x", tok, ["disable", "wifiturbo_settings"], log.append, d, FakeFtp)
        baks = [k for k in FakeFtp.files if "config.txt.bak-" in k]
        assert len(baks) == 1 and FakeFtp.files[baks[0]] == SAMPLE.encode() and len(os.listdir(d)) == 1
        assert b"# ur0:tai/wifiturbo_settings.suprx" in FakeFtp.files[CONFIG] and "verified" in log[1], log
        assert "hold L" in log[-1]
        try:
            plugins(None, "x", tok, ["disable", "plusvita_remote"], log.append, d, FakeFtp)
            raise AssertionError("protected toggled")
        except ToolError:
            pass
        assert len(parse_config(FakeFtp.files[CONFIG].decode())) == 9
    print("vr_tools selftest OK: config parse/toggle/protect/force/sections/CRLF, redaction, watcher, symbolize")


if __name__ == "__main__":
    if sys.argv[1:2] == ["selftest"]:
        selftest()
    else:
        print(__doc__)
