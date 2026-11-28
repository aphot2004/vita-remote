"""Web UI "Files" tab: developer file manager over the plugin FTP (stdlib). vr_ui.py only wires it in:
UI.fm = FM(...), POST /fm -> FM.handle(ui, d) (JSON), POST /fm/dl -> FM.download(ui, handler, d) (streamed bytes),
PAGE = inject(PAGE).

FTP: one plugin FTP session (vr_tools.VitaFtp: `ftp on` if it was off, `ftp off` again on close), opened lazily,
closed after IDLE s without use, on {"op":"close"} (page hidden / tab left) and on UI disconnect.

Sandbox (all checks on the lower-cased path: FAT is case-insensitive):
  paths      'ux0:' or 'ur0:' + components of COMP (ASCII, no / \\ : or control chars, not . / .., no trailing
             dot or space, <=128 chars), <=400 chars in all. Only ux0:*, ur0:data/*, ur0:tai/*. Never os0 sa0 vs0 ...
  secrets    ux0|ur0:data/pvremote/*token*|*enabled*|*disable*: never read, listed as protected.
  writes     never inside ux0|ur0:data/pvremote (the plugin's own files; backups there are written by this
             module only), never the device roots. ur0:tai needs "confirm": true and is backed up first.
  delete     needs confirm; refused for top-level dirs (ux0:data, ux0:app, ur0:tai ...), ux0:app|patch|addcont|
             appmeta|license/<X>, ux0:user/00, ux0:user/00/savedata, and for folders inside ur0:tai.
  edits      <= EDIT_MAX, UTF-8 only (else read-only hex), BOM and CRLF kept, refused if the file changed since it
             was opened (sha1), original backed up to ux0:data/pvremote/.bak/ (+ <data>/backups/fm for ur0:tai).
  uploads    JSON chunks (base64, <= 1 MB) written with REST off + STOR into NAME.vrpart, renamed over the target at the end (overwrite only
             with "overwrite": true); <= UP_MAX per file; cancel deletes the part file.
  downloads  streamed back (file, or a zip of folders/selections); a local copy only into the launch-arg
             --fm-download-dir. Diff only against the launch-arg --fm-local-dir. The browser never names a local path.
"""
import base64, ftplib, hashlib, io, os, re, secrets, struct, threading, time, zipfile

import vita_remote as vr
import vr_sync, vr_tools

COMP = re.compile(r"[A-Za-z0-9_.@+=,()\[\]'&!#~ -]{1,128}", re.A)
MAX_PATH = 400
UP_MAX, CHUNK_MAX = 512 << 20, 1 << 20
EDIT_MAX, IMG_MAX, SFO_MAX, HEX_N = 256 << 10, 4 << 20, 64 << 10, 4096
COPY_MAX, ZIP_MAX, WALK_MAX = 512 << 20, 2 << 30, 5000
TAI_BAK_MAX = 16 << 20
IDLE = 60
PART = ".vrpart"
PV = (("ux0", "data", "pvremote"), ("ur0", "data", "pvremote"))
BAK = ("ux0", "data", "pvremote", ".bak")
SECRET = re.compile(r"token|enabled|disable", re.I)
NO_RM_KIDS = (("ux0", "app"), ("ux0", "patch"), ("ux0", "addcont"), ("ux0", "appmeta"), ("ux0", "license"),
              ("ux0", "user"), ("ux0", "user", "00"), ("ux0", "user", "00", "savedata"))
IMG = {"png": (b"\x89PNG", "image/png"), "jpg": (b"\xff\xd8", "image/jpeg"), "jpeg": (b"\xff\xd8", "image/jpeg"),
       "gif": (b"GIF8", "image/gif"), "bmp": (b"BM", "image/bmp")}


def parse(p):
    """'ux0:data/x' -> ('ux0', 'data', 'x'). PermissionError for anything outside the sandbox."""
    if not isinstance(p, str) or len(p) > MAX_PATH:
        raise PermissionError("bad path")
    m = re.fullmatch(r"(ux0|ur0):(.*)", p, re.A | re.S)
    if not m:
        raise PermissionError("path must start with ux0: or ur0: (lower case)")
    t = (m[1],) + (tuple(m[2].split("/")) if m[2] else ())
    for c in t[1:]:
        if not COMP.fullmatch(c) or c in (".", "..") or c != c.strip() or c.endswith("."):
            raise PermissionError(f"bad name {c[:40]!r} (letters, digits, space _ . - @ + = , ( ) [ ] ' & ! # ~)")
    if t[0] == "ur0" and len(t) > 1 and t[1].lower() not in ("data", "tai"):
        raise PermissionError("ur0: only ur0:data and ur0:tai")
    return t


def child(t, name):
    """t + (name,), name = exactly one valid component."""
    if not isinstance(name, str) or "/" in name:
        raise PermissionError("name: one file or folder name, no '/'")
    return parse(show(t) + ("/" if len(t) > 1 else "") + name)


def show(t):
    return t[0] + ":" + "/".join(t[1:])


low = lambda t: tuple(x.lower() for x in t)
is_tai = lambda t: low(t)[:2] == ("ur0", "tai")
in_pv = lambda t: any(low(t)[:3] == p for p in PV)
secret = lambda t: in_pv(t) and len(t) > 3 and bool(SECRET.search(t[3]))


def check_read(t):
    if secret(t):
        raise PermissionError(f"{show(t)}: protected (plugin token / enable flags are never read)")
    return t


def pv_ok(t, isdir):
    """Inside ux0|ur0:data/pvremote only subfolders (not the plugin's own files, not .bak) are writable."""
    return not secret(t) and (len(t) >= 5 or (len(t) == 4 and isdir)) and low(t)[3] != ".bak"


def check_write(t, d=None, isdir=False):
    if (in_pv(t) and not pv_ok(t, isdir)) or low(t) in PV[0][:2] or len(t) < (3 if t[0] == "ur0" else 2):
        raise PermissionError(f"{show(t)}: protected (plugin files / device roots are read-only here)")
    if is_tai(t) and (d is None or d.get("confirm") is not True):
        raise PermissionError("ur0:tai changes what loads at boot: needs confirm (a backup is made first)")
    return t


def check_rm(t, d, isdir=False):
    """Delete / rename / move source."""
    check_write(t, d, isdir)
    lt = low(t)
    if len(t) <= 2 or lt in NO_RM_KIDS or (len(t) == 3 and lt[:2] in NO_RM_KIDS):
        raise PermissionError(f"{show(t)}: a system folder (refused: delete inside it instead)")
    return t


def hexdump(b, base=0):
    return "".join(f"{base + i:08x}  {b[i:i + 16].hex(' '):<47}  |{''.join(chr(c) if 32 <= c < 127 else '.' for c in b[i:i + 16])}|\n"
                   for i in range(0, len(b), 16))


def parse_sfo(b):
    """param.sfo -> [(key, value)]."""
    if len(b) < 20 or b[:4] != b"\0PSF":
        raise ValueError("not a param.sfo (bad magic)")
    _, kt, dt, n = struct.unpack_from("<IIII", b, 4)
    out = []
    for i in range(min(n, 256)):
        ko, fmt, ln, _, do = struct.unpack_from("<HHIII", b, 20 + 16 * i)
        key = b[kt + ko:b.index(b"\0", kt + ko)].decode("utf-8", "replace")
        raw = b[dt + do:dt + do + ln]
        val = struct.unpack("<I", raw[:4])[0] if fmt == 0x0404 and len(raw) >= 4 else raw.split(b"\0")[0].decode("utf-8", "replace")
        out.append((key, val))
    return out


class FM:
    def __init__(self, data_dir, dl_dir=None, local_dir=None, ftp_factory=None):
        self.data, self.dl_dir, self.local_dir, self.ftp_factory = data_dir, dl_dir, local_dir, ftp_factory
        self.lock, self.conn, self.csess, self.last, self.ups = threading.Lock(), None, None, 0.0, {}
        threading.Thread(target=self._reaper, daemon=True).start()

    # ---- connection
    def _open(self, ui):
        s = ui.need()
        if self.conn and self.csess is not s:
            self._close()
        if self.conn and time.monotonic() - self.last > 1:
            try:                                          # the plugin drops idle sessions (idle limit, or
                self.conn.f.voidcmd("NOOP")               # another client waiting): reconnect, never fail the op
            except (ftplib.Error, EOFError, OSError):
                self._close()
        if not self.conn:
            c = (self.ftp_factory or vr_tools.VitaFtp)(lambda l: s.cmd(l)[0], s.ip, ui.token)
            c.__enter__()
            self.conn, self.csess = c, s
        self.last = time.monotonic()
        return self.conn.f

    def _close(self):
        c, self.conn = self.conn, None
        if c:
            try:
                c.__exit__(None, None, None)
            except Exception:
                pass

    def close(self, wait=2):
        if self.lock.acquire(timeout=wait):
            try:
                self._close()
            finally:
                self.lock.release()

    def _reaper(self):
        while True:
            time.sleep(5)
            if self.conn and time.monotonic() - self.last > IDLE and self.lock.acquire(blocking=False):
                try:
                    if time.monotonic() - self.last > IDLE:
                        self._close()
                finally:
                    self.lock.release()

    def _locked(self, ui, fn):
        if not self.lock.acquire(timeout=30):
            raise vr.RemoteError("file manager busy (a transfer is running)")
        try:
            return fn(self._open(ui))
        except PermissionError:
            raise
        except ftplib.error_perm as e:
            raise vr.RemoteError(f"ftp: {e}")
        except (ftplib.Error, EOFError, OSError) as e:          # broken session: reopen next time
            self._close()
            raise vr.RemoteError(f"ftp: {e}" if str(e) else f"ftp: {type(e).__name__}")
        except (vr_tools.ToolError, vr_sync.SyncError) as e:
            raise vr.RemoteError(str(e))
        finally:
            self.last = time.monotonic()
            self.lock.release()

    # ---- ftp helpers
    def _ls(self, f, t):
        if t == ("ur0",):
            return [("data", True, 0, 0), ("tai", True, 0, 0)]
        return vr_sync.listdir(f, vr_sync.rp(t))

    def _stat(self, f, t):
        if len(t) == 1 or (t[0] == "ur0" and len(t) == 2):
            return (True, 0, 0)
        try:
            ents = self._ls(f, t[:-1])
        except ftplib.error_perm:                     # parent missing
            return None
        for n, dr, sz, mt in ents:
            if n.lower() == t[-1].lower():
                return dr, sz, mt
        return None

    def _get(self, f, t, cap):
        st = self._stat(f, t)
        if st is None or st[0]:
            raise vr.RemoteError(f"{show(t)}: not a file")
        if st[1] > cap:
            raise vr.RemoteError(f"{show(t)}: {st[1]} bytes > {cap} limit")
        b = io.BytesIO()
        f.retrbinary("RETR " + vr_sync.rp(t), b.write)
        return b.getvalue()

    def _head(self, f, t, n):
        f.voidcmd("TYPE I")
        conn, buf = f.transfercmd("RETR " + vr_sync.rp(t)), b""
        try:
            while len(buf) < n:
                b = conn.recv(n - len(buf))
                if not b:
                    break
                buf += b
        finally:
            conn.close()
        try:
            f.voidresp()                                      # 226, or 426 when we stopped early
        except (ftplib.error_temp, ftplib.error_perm):
            pass
        return buf

    def _put(self, f, t, data):
        f.storbinary("STOR " + vr_sync.rp(t), io.BytesIO(data))

    def _mkdirs(self, f, t):
        for i in range(2, len(t) + 1):
            if self._stat(f, t[:i]) is None:
                f.mkd(vr_sync.rp(t[:i]))

    def _backup(self, f, t, data):
        name = time.strftime("%Y%m%d-%H%M%S-") + f"{int(time.time() * 1000) % 1000:03d}_" + "_".join(t)
        name = name[:128].rstrip(". ")
        self._mkdirs(f, BAK)
        self._put(f, BAK + (name,), data)
        if is_tai(t):
            d = os.path.join(self.data, "backups", "fm")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, name), "wb") as fh:
                fh.write(data)
        return show(BAK + (name,))

    def _walk(self, f, t, rel, out, cap=WALK_MAX):
        """files below dir t -> out [(t, rel, size)]; secrets and unsafe names are skipped (listed in out as size -1)."""
        for n, dr, sz, _ in self._ls(f, t):
            c = t + (n,)
            if not COMP.fullmatch(n) or n in (".", "..") or secret(c):
                out.append((c, rel + n, -1))
                continue
            if dr:
                self._walk(f, c, rel + n + "/", out, cap)
            else:
                out.append((c, rel + n, sz))
            if len(out) > cap:
                raise vr.RemoteError(f"more than {cap} files: pick a smaller folder")

    def _files(self, f, ts):
        """selection -> [(t, arcname, size)] (size -1 = skipped)."""
        out = []
        for t in ts:
            st = self._stat(f, t)
            if st is None:
                raise vr.RemoteError(f"{show(t)}: no such file or folder")
            if st[0]:
                self._walk(f, t, (t[-1] if len(t) > 1 else t[0]) + "/", out)
            else:
                out.append((t, t[-1], st[1]))
        return out

    # ---- JSON ops
    def handle(self, ui, d):
        op = d.get("op")
        fn = getattr(self, "op_" + op, None) if isinstance(op, str) and re.fullmatch(r"[a-z_]{2,10}", op) else None
        if not fn and op not in ("close", "status", "df"):
            raise PermissionError("op: list df mkdir rename paste delete read save up_begin up_chunk up_end up_abort find diff save_local status close")
        if op == "close":
            self.close()
            return {"open": False}
        if op == "status":
            return {"open": bool(self.conn), "dl_dir": self.dl_dir, "local_dir": self.local_dir,
                    "limits": {"upload": UP_MAX, "chunk": CHUNK_MAX, "edit": EDIT_MAX, "image": IMG_MAX}}
        if op == "df":
            import vr_info
            r, body = ui.need().cmd("storage")
            if r.startswith("err"):
                raise vr.RemoteError(r)
            return vr_info.parse_storage(body if body is not None else r)
        return self._locked(ui, lambda f: fn(f, d))

    @staticmethod
    def _paths(d, key="paths"):
        ps = d.get(key)
        if not isinstance(ps, list) or not 1 <= len(ps) <= 500:
            raise PermissionError(f"{key}: list of 1-500 paths")
        return [parse(p) for p in ps]

    def op_list(self, f, d):
        t = parse(d.get("path"))
        ents = []
        for n, dr, sz, mt in self._ls(f, t)[:3000]:
            ok = bool(COMP.fullmatch(n)) and n not in (".", "..") and n == n.strip() and not n.endswith(".")
            c = t + (n,)
            ents.append({"name": n, "dir": dr, "size": sz, "mtime": mt, "bad": not ok,
                         "prot": ok and secret(c), "ro": ok and in_pv(c) and not pv_ok(c, dr)})
        return {"path": show(t), "entries": ents, "tai": is_tai(t) and len(t) > 1, "ro": in_pv(t) or len(t) < (3 if t[0] == "ur0" else 1)}

    def op_mkdir(self, f, d):
        t = check_write(child(parse(d.get("path")), d.get("name")), d, True)
        if self._stat(f, t) is not None:
            raise vr.RemoteError(f"{show(t)}: already exists")
        f.mkd(vr_sync.rp(t))
        return {"made": show(t)}

    def op_rename(self, f, d):
        src = parse(d.get("path"))
        st = self._stat(f, src)
        if st is None:
            raise vr.RemoteError(f"{show(src)}: no such file or folder")
        check_rm(src, d, st[0])
        dst = check_write(child(src[:-1], d.get("name")), d, st[0])
        if low(dst) != low(src) and self._stat(f, dst) is not None:
            raise vr.RemoteError(f"{show(dst)}: already exists")
        f.rename(vr_sync.rp(src), vr_sync.rp(dst))
        return {"renamed": show(dst)}

    def op_paste(self, f, d):
        mode, dest = d.get("mode"), parse(d.get("dest"))
        if mode not in ("move", "copy"):
            raise PermissionError("mode: move|copy")
        st = self._stat(f, dest)
        if not st or not st[0]:
            raise vr.RemoteError(f"{show(dest)}: not a folder")
        log, total = [], 0
        for src in self._paths(d):
            sst = self._stat(f, src)
            if sst is None:
                raise vr.RemoteError(f"{show(src)}: no such file or folder")
            check_rm(src, d, sst[0]) if mode == "move" else check_read(src)
            dst = check_write(dest + (src[-1],), d, sst[0])
            if low(dst)[:len(src)] == low(src):
                raise PermissionError(f"{show(src)}: cannot {mode} a folder into itself")
            if self._stat(f, dst) is not None:
                raise vr.RemoteError(f"{show(dst)}: already exists")
            if mode == "move":
                if src[0] != dst[0]:
                    raise PermissionError("move works on one device only: copy, then delete")
                f.rename(vr_sync.rp(src), vr_sync.rp(dst))
                log.append(f"moved {show(src)} -> {show(dst)}")
                continue
            files = self._files(f, [src])
            total += sum(max(s, 0) for _, _, s in files)
            if total > COPY_MAX:
                raise vr.RemoteError(f"copy is limited to {COPY_MAX >> 20} MB")
            if sst[0]:
                self._mkdirs(f, dst)
            for t, arc, sz in files:
                if sz < 0:
                    log.append(f"skipped {show(t)} (protected or unsafe name)")
                    continue
                to = dst + tuple(arc.split("/")[1:]) if len(arc.split("/")) > 1 else dst
                check_write(to, d)
                self._mkdirs(f, to[:-1])
                self._put(f, to, self._get(f, t, COPY_MAX))
            log.append(f"copied {show(src)} -> {show(dst)}")
        return {"log": "\n".join(log)}

    def op_delete(self, f, d):
        if d.get("confirm") is not True:
            raise PermissionError("delete needs confirm")
        ts, log, sts = self._paths(d), [], []
        for t in ts:                                  # check everything before deleting anything
            st = self._stat(f, t)
            if st is None:
                raise vr.RemoteError(f"{show(t)}: no such file or folder")
            check_rm(t, d, st[0])
            sts.append(st)
        for t, st in zip(ts, sts):
            if is_tai(t):
                if st[0]:
                    raise PermissionError("folders inside ur0:tai are not deleted from here")
                log.append(f"backup {self._backup(f, t, self._get(f, t, TAI_BAK_MAX))}")
            if st[0]:
                out = []
                self._walk(f, t, "", out)
                if any(s < 0 for _, _, s in out):
                    raise PermissionError(f"{show(t)}: contains protected or unsafe names, not deleted")
            vr_sync.rm(f, t, log.append)
        return {"log": "\n".join(log)}

    def op_read(self, f, d):
        t, mode = check_read(parse(d.get("path"))), d.get("mode")
        st = self._stat(f, t)
        if st is None or st[0]:
            raise vr.RemoteError(f"{show(t)}: not a file")
        base = {"path": show(t), "size": st[1], "mtime": st[2]}
        if mode == "hex":
            return dict(base, hex=hexdump(self._head(f, t, HEX_N)), shown=min(st[1], HEX_N))
        if mode == "image":
            ext = t[-1].rsplit(".", 1)[-1].lower()
            if ext not in IMG:
                raise PermissionError("image: png jpg gif bmp")
            b = self._get(f, t, IMG_MAX)
            if not b.startswith(IMG[ext][0]):
                raise vr.RemoteError("not a valid image (magic bytes do not match the extension)")
            return dict(base, mime=IMG[ext][1], data=base64.b64encode(b).decode())
        if mode == "sfo":
            try:
                return dict(base, sfo=[[k, v] for k, v in parse_sfo(self._get(f, t, SFO_MAX))])
            except (ValueError, struct.error, IndexError) as e:
                raise vr.RemoteError(f"param.sfo: {e or 'truncated'}")
        if mode != "text":
            raise PermissionError("mode: text|image|hex|sfo")
        if st[1] > EDIT_MAX:
            return dict(base, binary=True, why=f"larger than {EDIT_MAX >> 10} KB: download it", hex=hexdump(self._head(f, t, HEX_N)))
        b = self._get(f, t, EDIT_MAX)
        try:
            if b"\0" in b:
                raise UnicodeError
            txt = b.decode("utf-8-sig")
        except UnicodeError:
            return dict(base, binary=True, why="not UTF-8 text: read-only hex view", hex=hexdump(b[:HEX_N]))
        return dict(base, text=txt.replace("\r\n", "\n"), crlf=b"\r\n" in b, bom=b.startswith(b"\xef\xbb\xbf"),
                    sha1=hashlib.sha1(b).hexdigest(), tai=is_tai(t))

    def op_save(self, f, d):
        t, text, base = check_write(check_read(parse(d.get("path"))), d), d.get("text"), d.get("base")
        if not isinstance(text, str):
            raise PermissionError("text: string")
        st = self._stat(f, t)
        if st is not None and st[0]:
            raise vr.RemoteError(f"{show(t)}: is a folder")
        old = b"" if st is None else self._get(f, t, EDIT_MAX)
        if (st is None) != (base is None) or (st is not None and hashlib.sha1(old).hexdigest() != base):
            raise vr.RemoteError(f"{show(t)}: changed on the Vita since it was opened (reload it)" if st else f"{show(t)}: does not exist any more")
        crlf, bom = b"\r\n" in old, old.startswith(b"\xef\xbb\xbf")
        text = text.replace("\r\n", "\n")
        new = (b"\xef\xbb\xbf" if bom else b"") + (text.replace("\n", "\r\n") if crlf else text).encode("utf-8")
        if len(new) > EDIT_MAX:
            raise PermissionError(f"text larger than {EDIT_MAX >> 10} KB")
        bak = self._backup(f, t, old) if st is not None else None
        self._put(f, t, new)
        if self._get(f, t, EDIT_MAX) != new:
            raise vr.RemoteError(f"verify failed after write; original kept at {bak}")
        return {"saved": show(t), "bytes": len(new), "backup": bak, "sha1": hashlib.sha1(new).hexdigest()}

    def op_up_begin(self, f, d):
        rel, size = str(d.get("rel", "")), d.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= UP_MAX:
            raise PermissionError(f"size: 0-{UP_MAX >> 20} MB")
        t = check_write(parse(show(parse(d.get("dir"))).rstrip(":") + (":" if len(parse(d.get("dir"))) == 1 else "/") + rel), d)
        part = check_write(t[:-1] + (t[-1] + PART,), d)
        if len(part[-1]) > 128 or t[-1].lower().endswith(PART):
            raise PermissionError("name too long")
        for i in range(len(parse(d.get("dir"))) + 1, len(t)):   # folder upload: each new dir is a write too
            check_write(t[:i], d, True)
        st = self._stat(f, t)
        if st is not None and (st[0] or d.get("overwrite") is not True):
            raise vr.RemoteError(f"{show(t)}: already exists" + (" (folder)" if st[0] else ""))
        now = time.monotonic()
        for k in [k for k, u in self.ups.items() if now - u["t0"] > 3600]:
            del self.ups[k]
        self._mkdirs(f, t[:-1])
        self._put(f, part, b"")
        uid = secrets.token_hex(8)
        self.ups[uid] = {"t": t, "part": part, "size": size, "off": 0, "t0": now, "confirm": d.get("confirm")}
        return {"id": uid, "path": show(t)}

    def _up(self, d):
        u = self.ups.get(d.get("id")) if isinstance(d.get("id"), str) else None
        if not u:
            raise PermissionError("unknown upload id")
        return u

    def op_up_chunk(self, f, d):
        u = self._up(d)
        try:
            data = base64.b64decode(str(d.get("data", "")), validate=True)
        except ValueError:
            raise PermissionError("data: base64")
        if d.get("off") != u["off"] or not data or len(data) > CHUNK_MAX or u["off"] + len(data) > u["size"]:
            raise PermissionError(f"chunk: offset must be {u['off']}, 1 B - 1 MB, not past the declared size")
        f.storbinary("STOR " + vr_sync.rp(u["part"]), io.BytesIO(data), rest=u["off"])   # REST+STOR: a retried
                                                                                            # chunk never appends twice
        u["off"] += len(data)
        return {"off": u["off"]}

    def op_up_end(self, f, d):
        u = self._up(d)
        t, part = u["t"], u["part"]
        if u["off"] != u["size"]:
            raise PermissionError(f"incomplete: {u['off']} of {u['size']} bytes")
        f.voidcmd("TYPE I")
        if u["size"] and f.size(vr_sync.rp(part)) != u["size"]:
            raise vr.RemoteError("size check failed on the Vita; part file kept")
        bak = None
        st = self._stat(f, t)
        if st is not None:
            if is_tai(t):
                bak = self._backup(f, t, self._get(f, t, TAI_BAK_MAX))
            f.delete(vr_sync.rp(t))
        f.rename(vr_sync.rp(part), vr_sync.rp(t))
        del self.ups[d["id"]]
        return {"done": show(t), "bytes": u["size"], "backup": bak}

    def op_up_abort(self, f, d):
        u = self.ups.pop(d.get("id"), None) if isinstance(d.get("id"), str) else None
        if u:
            try:
                f.delete(vr_sync.rp(u["part"]))
            except ftplib.error_perm:
                pass
        return {"aborted": bool(u)}

    def op_find(self, f, d):
        t, q = check_read(parse(d.get("path"))), d.get("q")
        if not isinstance(q, str) or not 1 <= len(q) <= 64:
            raise PermissionError("q: 1-64 chars")
        q, hits, todo, seen, end = q.lower(), [], [t], 0, time.monotonic() + 20
        while todo and len(hits) < 500 and seen < 3000 and time.monotonic() < end:
            cur = todo.pop()
            seen += 1
            try:
                ents = self._ls(f, cur)
            except ftplib.error_perm:
                continue
            for n, dr, sz, mt in ents:
                if not COMP.fullmatch(n) or n in (".", ".."):
                    continue
                if q in n.lower():
                    hits.append({"path": show(cur + (n,)), "dir": dr, "size": sz, "mtime": mt})
                if dr:
                    todo.append(cur + (n,))
        return {"hits": hits, "complete": not todo, "dirs": seen}

    def op_diff(self, f, d):
        if not self.local_dir:
            raise PermissionError("diff disabled: start the UI with --fm-local-dir DIR")
        t = check_read(parse(d.get("path")))
        rem, loc, out = {}, {}, []
        self._walk(f, t, "", out)
        mt = {}                                       # remote mtimes, one listing per dir (vr_sync.listdir)
        for c, rel, sz in out:
            if sz >= 0 and c[:-1] not in mt:
                mt[c[:-1]] = {n: m for n, _, _, m in self._ls(f, c[:-1])}
            if sz >= 0:
                rem[rel] = (sz, mt[c[:-1]].get(c[-1], 0))
        root = self.local_dir
        for dp, dns, fns in os.walk(root):
            dns.sort()
            for n in fns:
                p = os.path.join(dp, n)
                loc[os.path.relpath(p, root).replace(os.sep, "/")] = (os.path.getsize(p), int(os.path.getmtime(p)))
                if len(loc) > WALK_MAX:
                    raise vr.RemoteError(f"local folder has more than {WALK_MAX} files")
        rows = []
        for rel in sorted(set(rem) | set(loc)):
            r, l = rem.get(rel), loc.get(rel)
            if not r:
                rows.append(["local only", rel, l[0], None])
            elif not l:
                rows.append(["vita only", rel, None, r[0]])
            elif r[0] != l[0]:
                rows.append(["size differs", rel, l[0], r[0]])
            elif r[1] < l[1] - 2:                     # vr_sync.push rule: same size + remote not older = unchanged
                rows.append(["local newer", rel, l[0], r[0]])
            else:
                rows.append(["same", rel, l[0], r[0]])
        return {"local": root, "vita": show(t), "rows": rows}

    def op_save_local(self, f, d):
        if not self.dl_dir:
            raise PermissionError("disabled: start the UI with --fm-download-dir DIR")
        files, log = self._files(f, [check_read(t) for t in self._paths(d)]), []
        if sum(max(s, 0) for _, _, s in files) > COPY_MAX:
            raise vr.RemoteError(f"more than {COPY_MAX >> 20} MB: use the CLI `pull`")
        for t, arc, sz in files:
            if sz < 0:
                log.append(f"skipped {show(t)}")
                continue
            dst = os.path.join(self.dl_dir, *arc.split("/"))
            base, n = dst, 1
            while os.path.exists(dst):
                dst = f"{base}-{n}"
                n += 1
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst + ".part", "wb") as fh:
                f.retrbinary("RETR " + vr_sync.rp(t), fh.write)
            os.replace(dst + ".part", dst)
            log.append(f"{show(t)} -> {dst}")
        return {"log": "\n".join(log), "dir": self.dl_dir}

    # ---- streamed download (POST /fm/dl)
    def download(self, ui, h, d):
        ts = [check_read(t) for t in self._paths(d)]
        if not self.lock.acquire(timeout=30):
            raise vr.RemoteError("file manager busy (a transfer is running)")
        try:
            try:
                f = self._open(ui)
                st = self._stat(f, ts[0])
                if st is None:
                    raise vr.RemoteError(f"{show(ts[0])}: no such file or folder")
                single = len(ts) == 1 and not st[0]
                files = None if single else self._files(f, ts)
            except ftplib.Error as e:
                raise vr.RemoteError(f"ftp: {e}")
            name = ts[0][-1] if single else (ts[0][-1] if len(ts) == 1 and len(ts[0]) > 1 else "vita-files") + ".zip"
            total = st[1] if single else sum(max(s, 0) for _, _, s in files)
            if total > ZIP_MAX:
                raise vr.RemoteError(f"more than {ZIP_MAX >> 30} GB: use the CLI `pull`")
            h.send_response(200)
            for k, v in (("Content-Type", "application/octet-stream"), ("Cache-Control", "no-store"),
                         ("X-Content-Type-Options", "nosniff"), ("Content-Disposition", f'attachment; filename="{name}"'),
                         ("X-Name", name), ("X-Total", str(total)), ("Connection", "close")) + \
                    ((("Content-Length", str(st[1])),) if single else ()):
                h.send_header(k, v)
            h.end_headers()
            h.close_connection = True
            try:
                if single:
                    f.retrbinary("RETR " + vr_sync.rp(ts[0]), h.wfile.write)
                else:
                    with zipfile.ZipFile(h.wfile, "w", zipfile.ZIP_DEFLATED) as z:
                        skipped = []
                        for t, arc, sz in files:
                            if sz < 0:
                                skipped.append(show(t))
                                continue
                            with z.open(arc, "w", force_zip64=True) as w:
                                f.retrbinary("RETR " + vr_sync.rp(t), w.write)
                        if skipped:
                            z.writestr("SKIPPED.txt", "protected or unsafe names, not included:\n" + "\n".join(skipped) + "\n")
            except Exception:                         # browser cancelled / FTP broke mid-stream: reset the session
                self._close()
        finally:
            self.last = time.monotonic()
            self.lock.release()


# ------------------------------------------------------------------ page ----
NAV = '<button role="tab" data-p="fm">Files</button>'
CSS = r"""
.fmwrap{display:grid;grid-template-columns:minmax(130px,200px) minmax(0,1fr);gap:10px;margin-top:10px}
@media (max-width:760px){.fmwrap{grid-template-columns:minmax(0,1fr)}.fmtree{max-height:150px!important}}
.fmtree,.fmlist{border:1px solid var(--bd);border-radius:8px;max-height:540px;overflow:auto;background:var(--surf)}
.fmtree{padding:6px;font-size:12.5px}.fmtree ul{list-style:none;margin:0;padding-left:14px}.fmtree>ul{padding-left:0}
.fmtree button,.fmn,.fmcrumb button{border:0;background:none;min-height:24px;padding:1px 4px;color:var(--fg);text-align:left;font-size:inherit;border-radius:5px}
.fmtree button:hover,.fmn:hover,.fmcrumb button:hover{background:var(--surf2);color:var(--acc)}.fmtree .tw{width:20px;color:var(--mute);padding:0}
.fmtree .cur{color:var(--acc);font-weight:600}
.fmlist.over{outline:2px dashed var(--acc);outline-offset:-4px}.fmlist table{margin:0}
.fmlist th{position:sticky;top:0;z-index:1;background:var(--surf);cursor:pointer;user-select:none;white-space:nowrap}
.fmlist td{padding:4px 8px}.fmlist td.mono{white-space:nowrap}.fmlist tr.sel td{background:color-mix(in srgb,var(--acc) 12%,transparent)}
.fmn{word-break:break-all;padding:2px 4px}.fmn.dir{color:var(--acc);font-weight:600}.fmn:disabled{color:var(--mute)}
.fmcrumb{display:flex;flex-wrap:wrap;align-items:center;gap:0;font:13px var(--mono)}.fmcrumb span{color:var(--mute)}
.fmtag{font-size:11px;color:var(--mute);border:1px solid var(--bd2);border-radius:5px;padding:0 5px;margin-left:6px}.fmtag.w{color:var(--warn);border-color:var(--warn)}
.fmjob{display:flex;flex-wrap:wrap;gap:8px;align-items:center;font-size:12.5px;margin-top:6px}.fmjob span{min-width:0;overflow-wrap:anywhere}
.fmwarn{border:1px solid var(--warn);color:var(--warn);border-radius:8px;padding:6px 10px;margin-top:8px;font-size:12.5px}
#fmdlg{max-width:min(1000px,calc(100vw - 24px));width:100%}#fmdlg h2{text-transform:none;letter-spacing:0;font:600 13px var(--mono);color:var(--fg);overflow-wrap:anywhere}
.fmedbar{display:flex;flex-wrap:wrap;gap:4px 6px;align-items:center;margin-top:8px;font-size:12.5px}.fmedbar input,.fmedbar button{min-height:28px;padding:2px 8px;font-size:12.5px}
.fmdirty{color:var(--warn);font-weight:600}
.fmedw{display:flex;height:60vh;margin-top:8px;border:1px solid var(--bd2);border-radius:8px;background:var(--code);overflow:hidden}
.fmedw pre,.fmedw textarea{margin:0;border:0;border-radius:0;max-height:none;font:12px/18px var(--mono);tab-size:4;white-space:pre;word-break:normal;overflow-wrap:normal;padding:8px}
.fmgut{flex:none;min-width:3.5em;text-align:right;color:var(--mute);background:var(--surf2);overflow:hidden;user-select:none;border-right:1px solid var(--bd)!important}
.fmedc{position:relative;flex:1;min-width:0}.fmedc>*{position:absolute;inset:0;width:100%;height:100%;overflow:auto}
.fmhl{background:transparent;color:var(--fg);pointer-events:none;scrollbar-width:none}.fmhl::-webkit-scrollbar{display:none}
.fmedc textarea{background:transparent;color:transparent;caret-color:var(--fg);resize:none;outline:0}.fmedc textarea::selection{background:color-mix(in srgb,var(--acc) 35%,transparent);color:transparent}
.hc{color:var(--mute);font-style:italic}.hs{color:var(--good)}.hn{color:var(--warn)}.hk{color:var(--acc);font-weight:600}
#fmdlg img{max-width:100%;max-height:65vh;display:block;margin:8px auto 0;image-rendering:pixelated;background:repeating-conic-gradient(var(--surf2) 0 25%,var(--surf) 0 50%) 0 0/16px 16px}
.fmbm{display:flex;flex-wrap:wrap;gap:4px;margin-top:8px}.fmbm button{min-height:26px;padding:2px 8px;font-size:12px}
"""
PANEL = r"""<div class="panel" id="fm" hidden>
 <div class="card"><div class="row" style="align-items:center"><nav class="fmcrumb" id="fmcrumb" aria-label="Current folder"></nav><span class="sp"></span><span class="hint" id="fmdf" style="margin:0"></span></div>
  <div class="row" style="margin-top:8px"><label style="flex:1 1 220px">Path<input id="fmpath" value="ux0:data" maxlength="400" spellcheck="false" autocomplete="off"></label>
   <button type="button" class="p" id="fmgo">Go</button><button type="button" id="fmup" title="Parent folder">Up</button><button type="button" id="fmref">Refresh</button>
   <label>Filter<input id="fmfilt" size="10" placeholder="name contains"></label>
   <label>Search below<input id="fmq" size="10" maxlength="64"></label><button type="button" id="fmfind">Find</button></div>
  <div class="fmbm" id="fmbm"></div>
  <div class="row" style="margin-top:8px"><button type="button" id="fmupf">Upload files</button><button type="button" id="fmupd">Upload folder</button>
   <input type="file" id="fmfiles" multiple hidden><input type="file" id="fmdir" webkitdirectory multiple hidden>
   <button type="button" id="fmmk">New folder</button><button type="button" id="fmnew">New file</button>
   <span class="sp"></span><span class="hint" id="fmseln" style="margin:0"></span>
   <button type="button" id="fmdl">Download</button><button type="button" id="fmsave" hidden>Save to Mac dir</button>
   <button type="button" id="fmcut">Cut</button><button type="button" id="fmcopy">Copy</button><button type="button" id="fmpaste" disabled>Paste</button>
   <button type="button" class="d" id="fmdel">Delete</button><button type="button" id="fmdiff" hidden>Diff with local</button></div>
  <div id="fmtaiw" class="fmwarn" hidden>ur0:tai holds the taiHEN plugins and config.txt that load at boot. A bad change here can stop the Vita from booting into HENkaku: every write asks first and the original is backed up (ux0:data/pvremote/.bak + ~/.vita-remote/backups/fm). Recovery: hold L while powering on.</div>
  <div class="fmwrap"><div class="fmtree" id="fmtree" aria-label="Folders"></div>
   <div class="fmlist" id="fmdrop"><table><thead><tr><th style="width:28px"><input type="checkbox" id="fmall" aria-label="Select all"></th><th data-k="name">Name</th><th data-k="size">Size</th><th data-k="mtime">Modified</th><th></th></tr></thead>
   <tbody id="fmb" data-empty="Connect, then pick a folder"></tbody></table></div></div>
  <div id="fmjobs"></div><pre id="fmout"></pre>
  <p class="hint">Drop files or folders on the list to upload; <span class="kbd">F2</span> renames, <span class="kbd">Del</span> deletes the selection; drop one <code>.vpk</code> to upload and install it. Over the plugin FTP (turned on when needed, off again after 60 s idle or when you leave this tab). Areas: ux0:, ur0:data, ur0:tai. The plugin's token and enable files are never read or written.</p></div>
 <dialog id="fmdlg" aria-labelledby="fmdlgh"><h2 id="fmdlgh"></h2><div id="fmdlgi" class="hint"></div><div id="fmdlgb"></div>
  <div class="row" style="margin-top:12px"><button type="button" class="p" id="fmdlgs" hidden>Save</button><button type="button" id="fmdlgr" hidden>Save &amp; restart Vita</button><button type="button" id="fmdlgx">Close</button></div></dialog>
</div>
"""
JS = r"""
// --- Files (vr_fm)
(()=>{const F=(op,b)=>post('/fm',Object.assign({op},b||{}));const CH=1<<20;
let cur='ux0:data',ents=[],sk=ls.get('fm_sort','name'),sd=1,sel=new Set(),clip=null,jobs=0,st={},found=null;
const J=(p,n)=>p.endsWith(':')?p+n:p+'/'+n,PAR=p=>{const i=p.lastIndexOf('/');return i<0?p.slice(0,p.indexOf(':')+1):p.slice(0,i)},
 BN=p=>p.slice(Math.max(p.lastIndexOf('/'),p.indexOf(':'))+1)||p,TAI=p=>/^ur0:tai(\/|$)/i.test(p);
const sz=n=>n==null?'':n<1024?n+' B':n<1048576?(n/1024).toFixed(1)+' KB':n<1073741824?(n/1048576).toFixed(1)+' MB':(n/1073741824).toFixed(2)+' GB';
const dt=t=>t?new Date(t*1000).toISOString().slice(0,16).replace('T',' '):'';
const EXT=n=>(n.match(/\.([a-z0-9]+)$/i)||['',''])[1].toLowerCase();
const KIND=n=>{const e=EXT(n);if(/^(png|jpe?g|gif|bmp)$/.test(e))return'image';if(e=='sfo')return'sfo';
 if(/^(txt|log|ini|cfg|conf|json|xml|md|c|h|cpp|hpp|lua|py|js|yml|yaml|csv|sh|toml|lst|inf)$/.test(e)||!e)return'text';return'hex'};
const say=(t,bad)=>out('fmout',t,bad);
const err=e=>{if(e&&e.message!='cancelled'){say('Error: '+e.message,true);toast(e.message,'bad')}};
const go=p=>{found=null;return list(p).catch(err)};
async function list(p){p=p||cur;const j=await F('list',{path:p});cur=j.path;$('fmpath').value=cur;ents=j.entries;sel.clear();ls.set('fm_path',cur);
 $('fmtaiw').hidden=!TAI(cur);crumb();render();tree()}
function crumb(){const c=$('fmcrumb');c.replaceChildren();const dev=cur.slice(0,4),parts=cur.slice(4).split('/').filter(Boolean);
 c.append(btn(dev,()=>go(dev)));let p=dev;parts.forEach((x,i)=>{p=i?p+'/'+x:p+x;const q=p;c.append(el('span','/'),btn(x,()=>go(q)))})}
function sorted(){const f=$('fmfilt').value.trim().toLowerCase();return ents.filter(e=>!f||e.name.toLowerCase().includes(f)).sort((a,b)=>
 (b.dir-a.dir)||(sk=='name'?a.name.localeCompare(b.name,undefined,{numeric:true,sensitivity:'base'}):(a[sk]-b[sk]))*sd)}
function render(){const tb=$('fmb');tb.replaceChildren();if(found)return renderFound();
 sorted().forEach(e=>{const p=J(cur,e.name),tr=el('tr'),ck=el('input');ck.type='checkbox';ck.checked=sel.has(p);ck.disabled=e.bad||e.prot;ck.setAttribute('aria-label','select '+e.name);
  ck.onchange=()=>{ck.checked?sel.add(p):sel.delete(p);tr.classList.toggle('sel',ck.checked);selUI()};
  const nm=btn(e.name+(e.dir?'/':''),()=>e.dir?go(p):open(p,KIND(e.name)),'fmn'+(e.dir?' dir':''));nm.disabled=e.bad||(e.prot&&!e.dir);
  const td=el('td');td.append(nm);if(e.prot)td.append(el('span','protected','fmtag'));else if(e.ro)td.append(el('span','read-only','fmtag'));if(e.bad)td.append(el('span','unsafe name','fmtag w'));
  const act=el('td');if(!e.bad&&!e.prot){if(!e.dir){act.append(btn('Hex',()=>open(p,'hex')));if(EXT(e.name)=='vpk')act.append(btn('Install',()=>install(p)))}
   act.append(btn('↓',()=>dl([p]).catch(err)));if(!e.ro)act.append(btn('Rename',()=>rename(p,e.name)))}
  nm.addEventListener('focus',()=>focusP=p);tr.dataset.p=p;tr.onclick=ev=>{if(ev.target==tr||ev.target.tagName=='TD')focusP=p};
  const c0=el('td');c0.append(ck);tr.append(c0,td,el('td',e.dir?'':sz(e.size),'mono'),el('td',dt(e.mtime),'mono'),act);tr.classList.toggle('sel',ck.checked);tb.append(tr)});
 tb.dataset.empty=ents.length?'Nothing matches the filter':'Empty folder';selUI()}
function renderFound(){const tb=$('fmb');found.hits.forEach(h=>{const tr=el('tr'),td=el('td');td.append(btn(h.path+(h.dir?'/':''),()=>h.dir?go(h.path):go(PAR(h.path)).then(()=>open(h.path,KIND(h.path))),'fmn'+(h.dir?' dir':'')));
 tr.append(el('td'),td,el('td',h.dir?'':sz(h.size),'mono'),el('td',dt(h.mtime),'mono'),el('td'));tb.append(tr)});tb.dataset.empty='No matches'}
function selUI(){$('fmseln').textContent=sel.size?sel.size+' selected':'';['fmdl','fmcut','fmcopy','fmdel','fmsave'].forEach(i=>$(i).disabled=!sel.size);
 $('fmpaste').disabled=!clip;$('fmpaste').textContent=clip?'Paste '+clip.paths.length+' ('+clip.mode+')':'Paste'}
Q('#fmdrop th[data-k]').forEach(th=>th.onclick=()=>{sd=sk==th.dataset.k?-sd:1;sk=th.dataset.k;ls.set('fm_sort',sk);render()});
$('fmall').onchange=()=>{sel.clear();if($('fmall').checked)ents.filter(e=>!e.bad&&!e.prot).forEach(e=>sel.add(J(cur,e.name)));render()};
$('fmfilt').oninput=render;
// tree: lazy folders under the three areas
async function node(ul,p,label){const li=el('li'),tw=btn('▸',null,'tw'),b=btn(label||BN(p),()=>go(p)),kids=el('ul');kids.hidden=true;b.dataset.p=p;
 tw.onclick=async()=>{if(kids.hidden){try{const j=await F('list',{path:p});kids.replaceChildren();j.entries.filter(e=>e.dir&&!e.bad).forEach(e=>node(kids,J(p,e.name)));kids.hidden=false;tw.textContent='▾'}catch(e){err(e)}}else{kids.hidden=true;tw.textContent='▸'}};
 li.append(tw,b,kids);ul.append(li)}
function tree(){const t=$('fmtree');if(!t.firstChild){const ul=el('ul');t.append(ul);[['ux0:','ux0:'],['ur0:data','ur0:data'],['ur0:tai','ur0:tai']].forEach(([p,l])=>node(ul,p,l))}
 t.querySelectorAll('button[data-p]').forEach(b=>b.classList.toggle('cur',b.dataset.p==cur))}
// bookmarks: fixed dev paths + your own (this browser only)
const BM=[['ux0:data','ux0:data'],['ux0:app','ux0:app'],['App on screen',null],['Saves','ux0:user/00/savedata'],['ux0:tai','ux0:tai'],['ur0:tai','ur0:tai'],['ur0:data','ur0:data']];
function myBm(){try{const a=JSON.parse(ls.get('fm_bm','[]'));return Array.isArray(a)?a.filter(x=>typeof x=='string'&&/^u[xr]0:/.test(x)).slice(0,20):[]}catch(e){return[]}}
function bms(){const b=$('fmbm');b.replaceChildren();BM.forEach(([l,p])=>b.append(btn(l,()=>{if(p)return go(p);const m=/fb0_title=([A-Z0-9]{9})/.exec(stat.info||'');
 const t=m&&!m[1].startsWith('NPXS')?m[1]:prompt('Title ID (ux0:app/<TID>)','');if(t&&/^[A-Z0-9]{9}$/.test(t))go('ux0:app/'+t)},'g')));
 myBm().forEach(p=>{b.append(btn('★ '+p,()=>go(p),'g'),btn('×',()=>{ls.set('fm_bm',JSON.stringify(myBm().filter(x=>x!=p)));bms()},'g'))});
 b.append(btn('+ bookmark this folder',()=>{const a=myBm();if(!a.includes(cur))a.push(cur);ls.set('fm_bm',JSON.stringify(a));bms()},'g'))}
// viewer / editor: overlay highlighter (pre under a transparent textarea), gutter, find/replace, native undo
let ed=null;const dlg=$('fmdlg');
const dirty=()=>ed&&ed.ta&&ed.ta.value!=ed.orig;
function dlgOpen(title,info){dlg.onkeydown=null;$('fmdlgh').textContent=title;$('fmdlgi').textContent=info||'';$('fmdlgb').replaceChildren();$('fmdlgs').hidden=true;$('fmdlgr').hidden=true;ed=null;if(!dlg.open)dlg.showModal()}
const leave=()=>!dirty()||confirm('Discard unsaved changes?');
$('fmdlgx').onclick=()=>{if(leave())dlg.close()};dlg.addEventListener('cancel',e=>{if(!leave())e.preventDefault()});
addEventListener('beforeunload',e=>{if(dirty()){e.preventDefault();e.returnValue=''}});
const KW={c:'auto break case char const continue default do double else enum extern float for goto if inline int long register return short signed sizeof static struct switch typedef union unsigned void volatile while bool true false NULL uint8_t uint16_t uint32_t uint64_t int8_t int16_t int32_t int64_t size_t SceUID',
 py:'False None True and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield self',
 lua:'and break do else elseif end false for function goto if in local nil not or repeat return then true until while',json:'true false null'};
const LANG=n=>{const e=EXT(n);return /^(c|h|cpp|hpp|js)$/.test(e)?'c':e=='py'?'py':e=='lua'?'lua':e=='json'?'json':/^(xml|html|svg|plist)$/.test(e)?'xml':/^(cfg|conf|ini|toml|yml|yaml|sh|txt|lst|inf)$/.test(e)||!e?'cfg':'txt'};
function rx(lang){const S=String.raw`"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'`,N=String.raw`\b(?:0x[0-9a-fA-F]+|\d+(?:\.\d+)?)\b`,W=String.raw`\b[A-Za-z_]\w*\b`;
 const cm={c:String.raw`//[^\n]*|/\*[\s\S]*?\*/`,py:'#[^\\n]*',lua:'--[^\\n]*',json:'(?!)',xml:'<!--[\\s\\S]*?-->',cfg:'(?:^|(?<=\\n))[ \\t]*[#;][^\\n]*',txt:'(?!)'}[lang];
 const extra=lang=='xml'?String.raw`|(?<k></?[\w:.-]+|/?>)`:lang=='cfg'?String.raw`|(?<k>(?:^|(?<=\n))[ \t]*(?:\*[^\n]*|\[[^\]\n]*\]))`:'';
 return new RegExp(`(?<c>${cm})|(?<s>${S})${extra}|(?<n>${N})|(?<w>${W})`,'g')}
function paint(){if(!ed||!ed.hl)return;const v=ed.ta.value,hl=ed.hl;hl.replaceChildren();
 if(v.length<=150000&&ed.lang!='txt'){const kw=new Set((KW[ed.lang]||'').split(' '));let last=0;
  for(const m of v.matchAll(ed.rx)){const g=m.groups,k=g.c!=null?'c':g.s!=null?'s':g.k!=null?'k':g.n!=null?'n':kw.has(m[0])?'k':null;if(!k)continue;
   if(m.index>last)hl.append(v.slice(last,m.index));hl.append(el('span',m[0],'h'+k));last=m.index+m[0].length}hl.append(v.slice(last))}
 else hl.append(v);hl.append('\n ');
 const n=v.split('\n').length;if(n!=ed.lines){ed.lines=n;ed.gut.textContent=Array.from({length:n},(_,i)=>i+1).join('\n')+'\n '}
 sync();stat2()}
function sync(){if(!ed)return;ed.hl.scrollTop=ed.ta.scrollTop;ed.hl.scrollLeft=ed.ta.scrollLeft;ed.gut.scrollTop=ed.ta.scrollTop}
function stat2(){if(!ed)return;const v=ed.ta.value,p=ed.ta.selectionStart,ln=v.slice(0,p).split('\n');
 ed.st.textContent=(dirty()?'● unsaved · ':'saved · ')+'Ln '+ln.length+', Col '+(ln[ln.length-1].length+1)+' · '+ed.lines+' lines';ed.st.className=dirty()?'fmdirty':'';
 $('fmdlgh').textContent=(dirty()?'● ':'')+ed.p}
let pt=0;const repaint=()=>{cancelAnimationFrame(pt);pt=requestAnimationFrame(paint)};
const ins=t=>{ed.ta.focus();if(!document.execCommand('insertText',false,t))ed.ta.setRangeText(t,ed.ta.selectionStart,ed.ta.selectionEnd,'end');repaint()};
function findNext(back){const q=ed.fq.value;if(!q)return false;const v=ed.ta.value.toLowerCase(),ql=q.toLowerCase();
 let i=back?v.lastIndexOf(ql,ed.ta.selectionStart-1):v.indexOf(ql,ed.ta.selectionEnd);if(i<0)i=back?v.lastIndexOf(ql):v.indexOf(ql);
 if(i<0){ed.fm.textContent='not found';return false}ed.ta.focus();ed.ta.setSelectionRange(i,i+q.length);
 const line=ed.ta.value.slice(0,i).split('\n').length,lh=parseFloat(getComputedStyle(ed.ta).lineHeight)||18;ed.ta.scrollTop=Math.max(0,(line-4)*lh);sync();
 const all=v.split(ql).length-1;ed.fm.textContent=all+' match'+(all==1?'':'es');stat2();return true}
function replaceOne(){const q=ed.fq.value,s=ed.ta.value.slice(ed.ta.selectionStart,ed.ta.selectionEnd);if(q&&s.toLowerCase()==q.toLowerCase())ins(ed.fr.value);findNext()}
function replaceAll(){const q=ed.fq.value;if(!q)return;const re=new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'),'gi'),v=ed.ta.value,n=(v.match(re)||[]).length;if(!n){ed.fm.textContent='not found';return}
 ed.ta.focus();ed.ta.select();ins(v.replace(re,()=>ed.fr.value));ed.fm.textContent=n+' replaced (Ctrl/Cmd+Z undoes)'}
async function open(p,kind){try{say('reading '+p+' …');const j=await F('read',{path:p,mode:kind});say('');
 if(kind=='image'){dlgOpen(p,sz(j.size)+' · '+j.mime);const i=el('img');i.alt=BN(p);i.src='data:'+j.mime+';base64,'+j.data;$('fmdlgb').append(i);return}
 if(kind=='sfo'){dlgOpen(p,'param.sfo · '+sz(j.size));const t=el('table'),tb=el('tbody');j.sfo.forEach(([k,v])=>{const tr=el('tr');tr.append(el('td',k,'mono'),el('td',String(v),'mono'));tb.append(tr)});t.append(tb);$('fmdlgb').append(t);return}
 if(kind=='hex'||j.binary){dlgOpen(p,(j.why?j.why+' · ':'')+'first '+Math.min(j.size,4096)+' of '+j.size+' bytes');const pr=el('pre',j.hex);$('fmdlgb').append(pr);return}
 dlgOpen(p,'UTF-8'+(j.bom?' + BOM':'')+(j.crlf?' · CRLF (kept)':' · LF')+' · '+sz(j.size)+' · Ctrl/Cmd+S saves, Ctrl/Cmd+F finds');edit(p,j.text,j.sha1,j.tai)}catch(e){err(e)}}
function edit(p,text,base,tai){const B=$('fmdlgb'),bar=el('div',null,'fmedbar'),fq=el('input'),fr=el('input'),fm=el('span',null,'hint'),st=el('span');
 fq.placeholder='Find';fr.placeholder='Replace with';fq.size=14;fr.size=14;fm.style.margin='0';
 const wrap=el('div',null,'fmedw'),gut=el('pre',null,'fmgut'),box=el('div',null,'fmedc'),hl=el('pre',null,'fmhl'),ta=el('textarea');
 hl.setAttribute('aria-hidden','true');ta.value=text;ta.spellcheck=false;ta.wrap='off';ta.setAttribute('autocapitalize','off');ta.setAttribute('aria-label','Contents of '+p);
 box.append(hl,ta);wrap.append(gut,box);ed={p,base,ta,orig:ta.value,tai,hl,gut,st,fq,fr,fm,lines:0,lang:LANG(p)};ed.rx=rx(ed.lang);
 bar.append(fq,btn('Next',()=>findNext()),btn('Prev',()=>findNext(true)),fr,btn('Replace',replaceOne),btn('All',replaceAll),btn('Undo',()=>{ta.focus();document.execCommand('undo');repaint()},'g'),btn('Redo',()=>{ta.focus();document.execCommand('redo');repaint()},'g'),fm,el('span',null,'sp'),st);
 if(tai)B.append(el('div','ur0:tai: taiHEN reads config.txt and the plugins only at boot. A broken file can stop HENkaku from loading (hold L at power-on to skip plugins). The original is backed up before saving; restart the Vita to apply.','fmwarn'));
 B.append(bar,wrap);$('fmdlgs').hidden=false;$('fmdlgr').hidden=!tai;
 ta.addEventListener('input',repaint);ta.addEventListener('scroll',sync);['keyup','click','select'].forEach(k=>ta.addEventListener(k,stat2));
 const keys=e=>{const m=e.ctrlKey||e.metaKey;if(m&&e.key.toLowerCase()=='s'){e.preventDefault();save()}else if(m&&e.key.toLowerCase()=='f'){e.preventDefault();fq.focus();fq.select()}
  else if(e.key=='F3'||(m&&e.key.toLowerCase()=='g')){e.preventDefault();findNext(e.shiftKey)}};
 dlg.onkeydown=keys;ta.addEventListener('keydown',e=>{if(e.key=='Tab'&&!e.ctrlKey&&!e.metaKey&&!e.altKey){e.preventDefault();ins('\t')}});
 fq.onkeydown=e=>{if(e.key=='Enter'){e.preventDefault();findNext(e.shiftKey)}};fr.onkeydown=e=>{if(e.key=='Enter'){e.preventDefault();replaceOne()}};
 paint();setTimeout(()=>{ta.focus();ta.setSelectionRange(0,0)},0)}
async function save(restart){if(!ed||!ed.ta)return;const b={path:ed.p,text:ed.ta.value,base:ed.base};
 if(ed.tai){if(!confirm('Write '+ed.p+'? taiHEN loads it at boot. The original is backed up first.'))return;b.confirm=true}
 try{const j=await F('save',b);ed.base=j.sha1;ed.orig=ed.ta.value;stat2();$('fmdlgi').textContent='Saved '+sz(j.bytes)+(j.backup?' · original backed up to '+j.backup:'')+(ed.tai?' · restart the Vita to apply':'');
  toast('Saved '+BN(ed.p),'ok');list().catch(()=>{});
  if(restart===true)await run('restart','Saved. Restart the Vita now so taiHEN reloads its config? The connection drops for about a minute.').catch(()=>{})}
 catch(e){if(/changed on the Vita/.test(e.message)){if(confirm('This file changed on the Vita since you opened it.\n\nOK = reload it from the Vita (your edits here are discarded)\nCancel = keep editing (copy your text out first)')){ed.orig=ed.ta.value;open(ed.p,'text')}}else err(e)}}
$('fmdlgs').onclick=()=>save();$('fmdlgr').onclick=()=>save(true);
// transfers
function job(label){jobs++;const d=el('div',null,'fmjob'),pg=el('progress'),tx=el('span',label),c=btn('Cancel',()=>{j.stop=true;if(j.ab)j.ab.abort()},'g');pg.max=1;pg.value=0;
 d.append(pg,tx,c);$('fmjobs').append(d);const j={stop:false,set:(v,t)=>{pg.value=v;if(t)tx.textContent=t},done:(t,bad)=>{jobs--;c.remove();pg.remove();tx.textContent=t;tx.className=bad?'bad':'';setTimeout(()=>d.remove(),bad?15000:5000)}};return j}
function b64(u8){let s='';for(let i=0;i<u8.length;i+=32768)s+=String.fromCharCode.apply(null,u8.subarray(i,i+32768));return btoa(s)}
async function upOne(file,rel,dir,j){const base={dir,rel,size:file.size};let b;
 if(TAI(dir))base.confirm=true;
 try{b=await F('up_begin',base)}catch(e){if(!/already exists/.test(e.message)||/folder/.test(e.message)||!confirm(J(dir,rel)+' exists. Overwrite?'+(TAI(dir)?' (backed up first)':'')))throw e;b=await F('up_begin',Object.assign({overwrite:true},base))}
 for(let off=0;off<file.size;off+=CH){if(j.stop){await F('up_abort',{id:b.id});throw new Error('cancelled')}
  const buf=new Uint8Array(await file.slice(off,off+CH).arrayBuffer());await F('up_chunk',{id:b.id,off,data:b64(buf)});j.set((off+buf.length)/file.size||1,rel+'  '+sz(off+buf.length)+' / '+sz(file.size))}
 return F('up_end',{id:b.id})}
async function upload(items,dir){dir=dir||cur;if(!items.length)return;
 if(TAI(dir)&&!confirm('Upload '+items.length+' file(s) into '+dir+'? ur0:tai changes what loads at boot; replaced files are backed up.'))return;
 const tot=items.reduce((a,x)=>a+x.file.size,0),j=job('upload '+items.length+' file(s), '+sz(tot));let n=0,last=null;
 try{for(const it of items){if(j.stop)throw new Error('cancelled');last=await upOne(it.file,it.rel,dir,j);n++}j.done('uploaded '+n+' file(s) to '+dir)}
 catch(e){j.done(e.message=='cancelled'?'upload cancelled ('+n+' done, partial file removed)':'upload failed after '+n+': '+e.message,e.message!='cancelled')}
 list().catch(()=>{});return last}
async function walkEntry(en,pre,out){if(en.isFile){await new Promise((r,x)=>en.file(f=>{out.push({file:f,rel:pre+f.name});r()},x));return}
 const rd=en.createReader();for(;;){const batch=await new Promise((r,x)=>rd.readEntries(r,x));if(!batch.length)break;for(const c of batch)await walkEntry(c,pre+en.name+'/',out)}}
const drop=$('fmdrop');drop.addEventListener('dragover',e=>{if(e.dataTransfer.types.includes('Files')){e.preventDefault();drop.classList.add('over')}});
drop.addEventListener('dragleave',()=>drop.classList.remove('over'));
drop.addEventListener('drop',async e=>{e.preventDefault();drop.classList.remove('over');const out=[],ens=[...e.dataTransfer.items].map(i=>i.webkitGetAsEntry&&i.webkitGetAsEntry()).filter(Boolean);
 try{if(ens.length)for(const en of ens)await walkEntry(en,'',out);else[...e.dataTransfer.files].forEach(f=>out.push({file:f,rel:f.name}))}catch(x){return err(x)}
 if(out.length==1&&EXT(out[0].rel)=='vpk'&&confirm('Upload '+out[0].rel+' and install it?')){const dir=/^ux0:/.test(cur)&&!/pvremote/i.test(cur)?cur:'ux0:data';
  const r=await upload(out,dir);if(r&&r.done)install(r.done);return}
 upload(out)});
$('fmupf').onclick=()=>$('fmfiles').click();$('fmupd').onclick=()=>$('fmdir').click();
$('fmfiles').onchange=e=>{upload([...e.target.files].map(f=>({file:f,rel:f.name})));e.target.value=''};
$('fmdir').onchange=e=>{upload([...e.target.files].map(f=>({file:f,rel:f.webkitRelativePath||f.name})));e.target.value=''};
async function dl(paths){const j=job('download '+(paths.length==1?BN(paths[0]):paths.length+' items'));j.ab=new AbortController();
 try{const r=await fetch('/fm/dl',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({paths}),signal:j.ab.signal});
  if(!r.ok)throw new Error((await r.json().catch(()=>({}))).err||r.status);const tot=+(r.headers.get('X-Total')||0),name=r.headers.get('X-Name')||'download',rd=r.body.getReader(),parts=[];let got=0;
  for(;;){const {done,value}=await rd.read();if(done)break;parts.push(value);got+=value.length;j.set(tot?Math.min(1,got/tot):0,name+'  '+sz(got)+(tot?' / '+sz(tot):''))}
  const a=el('a');a.href=URL.createObjectURL(new Blob(parts));a.download=name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),20000);j.done('downloaded '+name+' ('+sz(got)+')')}
 catch(e){j.done(e.name=='AbortError'?'download cancelled':'download failed: '+e.message,e.name!='AbortError')}}
$('fmdl').onclick=()=>dl([...sel]);
$('fmsave').onclick=()=>safe('fmout',async()=>say((await F('save_local',{paths:[...sel]})).log));
// file ops
let focusP=null;
function rename(p,old){const tr=[...$('fmb').rows].find(r=>r.dataset.p==p);if(!tr)return;const td=tr.cells[1],inp=el('input');inp.value=old;inp.size=Math.min(60,old.length+4);inp.setAttribute('aria-label','New name for '+old);
 td.replaceChildren(inp);inp.focus();const dot=old.lastIndexOf('.');inp.setSelectionRange(0,dot>0?dot:old.length);let done=false;
 const fin=async ok=>{if(done)return;done=true;const n=inp.value.trim();if(!ok||!n||n==old){render();return}const b={path:p,name:n};
  if(TAI(p)){if(!confirm('Rename inside ur0:tai? config.txt refers to plugins by path.')){render();return}b.confirm=true}
  try{say('renamed to '+(await F('rename',b)).renamed);focusP=J(cur,n);await list()}catch(e){err(e);render()}};
 inp.onkeydown=e=>{e.stopPropagation();if(e.key=='Enter'){e.preventDefault();fin(true)}else if(e.key=='Escape'){e.preventDefault();fin(false)}};inp.onblur=()=>fin(true)}
document.addEventListener('keydown',e=>{const t=e.target;if($('fm').hidden||dlg.open||(t.matches&&t.matches('textarea,select,input:not([type=checkbox])')))return;
 if(e.key=='F2'){const p=sel.size==1?[...sel][0]:focusP;if(p&&ents.some(x=>J(cur,x.name)==p)){e.preventDefault();rename(p,BN(p))}}
 else if(e.key=='Delete'&&sel.size){e.preventDefault();$('fmdel').click()}});
$('fmmk').onclick=()=>safe('fmout',async()=>{const n=prompt('New folder in '+cur);if(!n)return;const b={path:cur,name:n};if(TAI(cur)){if(!confirm('Create a folder in ur0:tai?'))return;b.confirm=true}say('created '+(await F('mkdir',b)).made);await list()});
$('fmnew').onclick=()=>{const n=prompt('New text file in '+cur,'notes.txt');if(!n)return;dlgOpen(J(cur,n),'new file · UTF-8');edit(J(cur,n),'',null,TAI(cur))};
$('fmcut').onclick=()=>{clip={mode:'move',paths:[...sel]};selUI()};$('fmcopy').onclick=()=>{clip={mode:'copy',paths:[...sel]};selUI()};
$('fmpaste').onclick=()=>safe('fmout',async()=>{if(!clip)return;const b={mode:clip.mode,paths:clip.paths,dest:cur};
 if(TAI(cur)||clip.paths.some(TAI)){if(!confirm(clip.mode+' touches ur0:tai, which loads at boot. Continue?'))return;b.confirm=true}
 const j=job(clip.mode+' '+clip.paths.length+' item(s) to '+cur);try{const r=await F('paste',b);j.done(clip.mode+' done');say(r.log);if(clip.mode=='move')clip=null}catch(e){j.done(clip.mode+' failed: '+e.message,true);throw e}await list()});
$('fmdel').onclick=()=>safe('fmout',async()=>{const ps=[...sel];if(!ps.length)return;const nd=ps.filter(p=>(ents.find(x=>J(cur,x.name)==p)||{}).dir).length;
 if(!confirm('Delete '+ps.length+' item(s): '+(ps.length-nd)+' file(s), '+nd+' folder(s)?\n\n'+ps.slice(0,12).join('\n')+(ps.length>12?'\n…':'')+'\n\nFolders are deleted with everything in them. There is no undo'+(ps.some(TAI)?' (ur0:tai files are backed up first).':'.')))return;
 const r=await F('delete',{paths:ps,confirm:true});say(r.log);await list()});
async function install(p){if(!/^ux0:[\w.\/-]{1,200}\.vpk$/.test(p))return say('install needs a ux0: path of letters, digits, _ . - / (rename the file first)',true);
 if(!confirm('Install '+p+' on the Vita now?'))return;tab('fm');try{const r=await job0(p);say('install: '+r,!/^ok/.test(r||''))}catch(e){err(e)}}
const job0=p=>window.job('install '+p,'istatus','fmout');
$('fmfind').onclick=()=>safe('fmout',async()=>{const q=$('fmq').value.trim();if(!q)return go(cur);say('searching '+cur+' …');found=await F('find',{path:cur,q});
 say(found.hits.length+' match(es) for "'+q+'" under '+cur+(found.complete?'':' (stopped early: '+found.dirs+' folders scanned)'));render()});
$('fmq').onkeydown=e=>{if(e.key=='Enter')$('fmfind').click()};
$('fmdiff').onclick=()=>safe('fmout',async()=>{const j=await F('diff',{path:cur}),c={};j.rows.forEach(r=>c[r[0]]=(c[r[0]]||0)+1);
 say('diff '+j.local+'  vs  '+j.vita+'\n'+Object.entries(c).map(([k,v])=>v+' '+k).join(', ')+'\n\n'+j.rows.filter(r=>r[0]!='same').map(r=>r[0].padEnd(13)+r[1]+'  (mac '+sz(r[2])+', vita '+sz(r[3])+')').join('\n'))});
$('fmgo').onclick=()=>go($('fmpath').value.trim());$('fmpath').onkeydown=e=>{if(e.key=='Enter')go($('fmpath').value.trim())};
$('fmup').onclick=()=>go(PAR(cur)||cur);$('fmref').onclick=()=>{go(cur);df()};
async function df(){try{const j=await F('df');$('fmdf').textContent=j.devs.map(d=>d.dev+' '+sz(+d.free)+' free of '+sz(+d.total)).join(' · ')}catch(e){}}
async function init(){if(!stat.connected){$('fmb').dataset.empty='Connect to the Vita first';return}
 try{st=await F('status');$('fmsave').hidden=!st.dl_dir;$('fmdiff').hidden=!st.local_dir;if(st.local_dir)$('fmdiff').title='compare '+st.local_dir+' with the current folder'}catch(e){}
 df();go(ls.get('fm_path',cur))}
const closeFtp=()=>{if(!jobs)fetch('/fm',{method:'POST',keepalive:true,headers:{'Content-Type':'application/json'},body:'{"op":"close"}'}).catch(()=>{})};
Q('[role=tab]').forEach(t=>t.addEventListener('click',()=>{if(t.dataset.p=='fm')init();else closeFtp()}));
addEventListener('pagehide',closeFtp);bms();selUI();
if(ls.get('tab','dash')=='fm')setTimeout(init,800);
})();
"""


def inject(page):
    """Tab button (after Install & run), panel, CSS and script into vr_ui.PAGE (fail loudly if an anchor moved)."""
    edits = (('<button role="tab" data-p="logs">', NAV + '<button role="tab" data-p="logs">'),
             ('<div class="panel" id="sys" hidden>', PANEL + '<div class="panel" id="sys" hidden>'),
             ("</style>", CSS + "</style>"),
             ("// --- crash notifier", JS + "// --- crash notifier"))
    for a, b in edits:
        assert page.count(a) >= 1, f"vr_fm.inject: anchor {a!r} missing"
        page = page.replace(a, b, 1)
    return page


# ------------------------------------------------------------- selftest ----
def unit_selftest():
    for good in ("ux0:", "ur0:", "ux0:data", "ux0:data/My Game (USA)/save.bin", "ur0:tai/config.txt", "ur0:TAI/x", "ux0:app/PCSE00001/sce_sys/param.sfo"):
        parse(good)
    for bad in ("vs0:", "os0:kd", "sa0:x", "pd0:", "tm0:", "vd0:", "ud0:", "UX0:data", "Ux0:data", "ux0:/data", "ux0:data/", "ux0:data//x",
                "ux0:data/../app", "ux0:data/./x", "ux0:data/a\\b", "ux0:data/a:b", "ux0:data/x:ads", "ur0:app/x", "ur0:vsh",
                "ux0:data/é", "ux0:data/a\nb", "ux0:data/a\0", "ux0:data/" + "a" * 129, "ux0:" + "/a" * 300, "ux0:data/x.",
                "ux0:data/x ", "ux0:data/ x", "/ux0:/data", "ux0:data/a\"b", "ux0:data/a<b", "ux0:data/a*", None, 5, "ux0 data"):
        try:
            parse(bad)
            raise AssertionError(bad)
        except PermissionError:
            pass
    for p in ("ux0:data/pvremote/token.txt", "ux0:data/PVRemote/Token.txt", "ux0:DATA/pvremote/ftp.token", "ur0:data/pvremote/disable",
              "ux0:data/pvremote/enabled", "ur0:Data/PVREMOTE/Disable"):
        assert secret(parse(p)), p
        for fn in (check_read, lambda t: check_write(t, {"confirm": True})):
            try:
                fn(parse(p))
                raise AssertionError(p)
            except PermissionError:
                pass
    assert check_read(parse("ux0:data/pvremote/status.txt")) and not secret(parse("ux0:data/pvremote"))
    for p in ("ux0:data/pvremote/status.txt", "ux0:data/pvremote/cmd.txt", "ux0:data/PVREMOTE/x", "ux0:", "ur0:data", "ur0:tai", "ur0:"):
        try:
            check_write(parse(p), {"confirm": True})
            raise AssertionError(p)
        except PermissionError:
            pass
    assert check_write(parse("ux0:data/pvremote/fmtest"), None, True) and check_write(parse("ux0:data/pvremote/fmtest/a.txt"))
    for p, isdir in (("ux0:data/pvremote/fmtest", False), ("ux0:data/pvremote/.bak", True), ("ux0:data/pvremote/.BAK/x", False),
                     ("ux0:data/pvremote/token.txt", True), ("ux0:data/pvremote/Enabled", True)):
        try:
            check_write(parse(p), None, isdir)
            raise AssertionError(p)
        except PermissionError:
            pass
    try:
        check_write(parse("ur0:tai/config.txt"), {})
        raise AssertionError("tai without confirm")
    except PermissionError:
        pass
    assert check_write(parse("ur0:tai/config.txt"), {"confirm": True}) and check_write(parse("ux0:newdir"))
    for p in ("ux0:data", "ux0:app", "ux0:app/PCSE00001", "ux0:user/00", "ux0:user/00/savedata",
              "ux0:license/app", "ux0:music", "ux0:patch/X", "ur0:data/x" + "", "ux0:tai"):
        try:
            check_rm(parse(p), {"confirm": True})
            if p == "ur0:data/x":
                continue
            raise AssertionError(p)
        except PermissionError:
            pass
    assert check_rm(parse("ux0:app/PCSE00001/eboot.bin"), {}) and check_rm(parse("ux0:data/game/x"), {})
    assert check_rm(parse("ux0:user/00/savedata/PCSE00001/slot0"), {})
    sfo = _sfo([("TITLE", "My \"Game\" <b>"), ("TITLE_ID", "ABCD12345"), ("ATTRIBUTE", 0x8000)])
    assert parse_sfo(sfo) == [("TITLE", "My \"Game\" <b>"), ("TITLE_ID", "ABCD12345"), ("ATTRIBUTE", 0x8000)]
    assert hexdump(b"AB\0\x7f" * 5).startswith("00000000  41 42 00 7f") and "|AB..AB" in hexdump(b"AB\0\x7f" * 2)


def _sfo(items):
    keys, data, ents = b"", b"", []
    for k, v in items:
        raw, fmt = (struct.pack("<I", v), 0x0404) if isinstance(v, int) else (v.encode() + b"\0", 0x0204)
        ents.append(struct.pack("<HHIII", len(keys), fmt, len(raw), len(raw), len(data)))
        keys += k.encode() + b"\0"
        data += raw
    kt = 20 + 16 * len(items)
    keys += b"\0" * (-len(keys) % 4)
    return b"\0PSF" + struct.pack("<IIII", 0x101, kt, kt + len(keys), len(items)) + b"".join(ents) + keys + data


def ui_selftest(req, ok, ui):
    """From vr_ui.selftest (FakeVita connected): real VitaFtp over tools/fake_ftpd.py, `ftp on` via FakeVita."""
    import importlib.util, json, tempfile, urllib.request
    unit_selftest()
    spec = importlib.util.spec_from_file_location("fake_ftpd", os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "tools", "fake_ftpd.py"))
    fk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fk)
    srv = fk.serve({"/ux0:/data/app1/log.txt": b"hello\r\nlog\r\n", "/ux0:/data/pvremote/token.txt": b"T" * 32,
                    "/ux0:/data/pvremote/status.txt": b"ok", "/ux0:/data/pvremote/enabled": b"",
                    "/ur0:/tai/config.txt": b"*KERNEL\nur0:tai/henkaku.skprx\n", "/ux0:/data/pic.png": b"\x89PNG\r\n\x1a\nxx",
                    "/ux0:/data/fake.png": b"<svg onload=alert(1)>", "/ux0:/data/bin.dat": bytes(range(256)) * 40,
                    "/ux0:/app/ABCD12345/sce_sys/param.sfo": _sfo([("TITLE", "<img src=x>"), ("TITLE_ID", "ABCD12345")]),
                    "/ux0:/data/latin1.txt": b"caf\xe9", "/ux0:/data/Evil:name": b"x", "/ux0:/data/sub/a.txt": b"A",
                    "/ux0:/data/sub/deep/b.txt": b"BB"})
    F = srv.files
    os.environ["VR_FAKE_FTP_PORT"] = str(srv.server_address[1])
    tmp = tempfile.TemporaryDirectory()
    fm = ui.fm
    old = fm.data, fm.dl_dir, fm.local_dir
    fm.data, fm.dl_dir, fm.local_dir = tmp.name, os.path.join(tmp.name, "dl"), os.path.join(tmp.name, "loc")
    try:
        page = req("/")[1].decode()
        assert 'data-p="fm"' in page and 'id="fmdrop"' in page and "// --- Files (vr_fm)" in page
        o = lambda op, **k: ok("/fm", dict(op=op, **k))
        c = lambda op, **k: req("/fm", dict(op=op, **k))[0]
        j = o("list", path="ux0:data")
        names = {e["name"]: e for e in j["entries"]}
        assert names["app1"]["dir"] and names["latin1.txt"]["size"] == 4 and "Evil:name" not in names   # listdir drops ':' names
        assert fm.conn is not None and fm.conn.started                              # FakeVita `ftp on` was sent
        pv = {e["name"]: e for e in o("list", path="ux0:data/pvremote")["entries"]}
        assert pv["token.txt"]["prot"] and pv["enabled"]["prot"] and not pv["status.txt"]["prot"] and pv["status.txt"]["ro"]
        assert o("list", path="ur0:")["entries"][0]["name"] == "data"
        assert o("df")["devs"][0]["dev"] == "ux0:"
        # sandbox rejections (400) for every op that takes a path
        for b in ({"op": "list", "path": "vs0:"}, {"op": "list", "path": "os0:"}, {"op": "list", "path": "ux0:data/../app"},
                  {"op": "list", "path": "UX0:data"}, {"op": "list", "path": "ur0:vsh"}, {"op": "list", "path": "ux0:data/a:b"},
                  {"op": "read", "path": "ux0:data/pvremote/token.txt", "mode": "text"},
                  {"op": "read", "path": "ux0:data/PVRemote/TOKEN.TXT", "mode": "hex"},
                  {"op": "read", "path": "ux0:data/pvremote/ftp.token", "mode": "hex"},
                  {"op": "save", "path": "ux0:data/pvremote/enabled", "text": "", "base": None},
                  {"op": "save", "path": "ur0:tai/config.txt", "text": "x", "base": "0"},
                  {"op": "delete", "paths": ["ux0:data/app1"]}, {"op": "delete", "paths": ["ux0:data"], "confirm": True},
                  {"op": "delete", "paths": ["ux0:app/ABCD12345"], "confirm": True},
                  {"op": "delete", "paths": ["ux0:data/pvremote/token.txt"], "confirm": True},
                  {"op": "rename", "path": "ux0:data/pvremote", "name": "x"}, {"op": "rename", "path": "ux0:data/app1", "name": "../x"},
                  {"op": "rename", "path": "ux0:data/app1", "name": "a/b"}, {"op": "mkdir", "path": "ux0:data", "name": ".."},
                  {"op": "up_begin", "dir": "ux0:data/pvremote", "rel": "x", "size": 1},
                  {"op": "up_begin", "dir": "ux0:data", "rel": "../x", "size": 1},
                  {"op": "up_begin", "dir": "ux0:data", "rel": "x", "size": UP_MAX + 1},
                  {"op": "up_begin", "dir": "ur0:tai", "rel": "x.suprx", "size": 1},
                  {"op": "up_chunk", "id": "nope", "off": 0, "data": "QQ=="},
                  {"op": "paste", "mode": "move", "paths": ["ux0:data/app1"], "dest": "ux0:data/app1"},
                  {"op": "paste", "mode": "copy", "paths": ["ux0:data/pvremote/token.txt"], "dest": "ux0:data"},
                  {"op": "diff", "path": "vs0:"}, {"op": "find", "path": "ux0:data", "q": ""}, {"op": "bogus"}, {"op": "_locked"}):
            assert c(**b) == 400, b
        cd, body, _ = req("/fm/dl", {"paths": ["ux0:data/pvremote/token.txt"]})
        assert cd == 400 and b"T" * 32 not in body
        # read: text (CRLF kept), image (magic checked), hex, sfo (strings come back raw: the page uses textContent)
        r = o("read", path="ux0:data/app1/log.txt", mode="text")
        assert r["text"] == "hello\nlog\n" and r["crlf"] and "binary" not in r
        assert o("read", path="ux0:data/latin1.txt", mode="text")["binary"]
        assert o("read", path="ux0:data/pic.png", mode="image")["mime"] == "image/png"
        assert c("read", path="ux0:data/fake.png", mode="image") == 502
        h = o("read", path="ux0:data/bin.dat", mode="hex")
        assert h["hex"].count("\n") == 256 and h["size"] == 10240
        assert o("read", path="ux0:app/ABCD12345/sce_sys/param.sfo", mode="sfo")["sfo"][0] == ["TITLE", "<img src=x>"]
        # edit: backup of the original, CRLF kept, stale base refused
        s = o("save", path="ux0:data/app1/log.txt", text="hello\nedited\n", base=r["sha1"])
        assert F["/ux0:/data/app1/log.txt"] == b"hello\r\nedited\r\n" and s["backup"].startswith("ux0:data/pvremote/.bak/")
        bak = [k for k in F if k.startswith("/ux0:/data/pvremote/.bak/")]
        assert len(bak) == 1 and F[bak[0]] == b"hello\r\nlog\r\n"
        assert c("save", path="ux0:data/app1/log.txt", text="x", base=r["sha1"]) == 502                 # changed since opened
        assert c("save", path="ux0:data/new.txt", text="x", base="abc") == 502
        o("save", path="ux0:data/new.txt", text="new", base=None)
        assert F["/ux0:/data/new.txt"] == b"new"
        tr = o("read", path="ur0:tai/config.txt", mode="text")
        assert tr["tai"] and o("save", path="ur0:tai/config.txt", text=tr["text"] + "# x\n", base=tr["sha1"], confirm=True)["backup"]
        assert os.listdir(os.path.join(tmp.name, "backups", "fm"))                                       # tai: local copy too
        # upload: chunks, overwrite, cancel, folder upload
        data = os.urandom(CHUNK_MAX + 5000)
        u = o("up_begin", dir="ux0:data", rel="up/big.bin", size=len(data))
        assert c("up_chunk", id=u["id"], off=5, data="QQ==") == 400                                       # wrong offset
        o("up_chunk", id=u["id"], off=0, data=base64.b64encode(data[:CHUNK_MAX]).decode())
        o("up_chunk", id=u["id"], off=CHUNK_MAX, data=base64.b64encode(data[CHUNK_MAX:]).decode())
        assert o("up_end", id=u["id"])["done"] == "ux0:data/up/big.bin"
        assert F["/ux0:/data/up/big.bin"] == data and not any(k.endswith(PART) for k in F)
        assert c("up_begin", dir="ux0:data", rel="up/big.bin", size=1) == 502                             # exists
        u = o("up_begin", dir="ux0:data", rel="up/big.bin", size=2, overwrite=True)
        o("up_chunk", id=u["id"], off=0, data="QQ==")
        assert c("up_end", id=u["id"]) == 400                                                              # incomplete
        assert o("up_abort", id=u["id"])["aborted"] and F["/ux0:/data/up/big.bin"] == data               # original kept
        u = o("up_begin", dir="ux0:data", rel="e.txt", size=0)
        o("up_end", id=u["id"])
        assert F["/ux0:/data/e.txt"] == b""
        # download: single file streamed, folder as zip (protected files skipped)
        cd, body, hd = req("/fm/dl", {"paths": ["ux0:data/up/big.bin"]})
        assert cd == 200 and body == data and hd["X-Name"] == "big.bin" and "attachment" in hd["Content-Disposition"]
        cd, body, hd = req("/fm/dl", {"paths": ["ux0:data/sub"]})
        z = zipfile.ZipFile(io.BytesIO(body))
        assert cd == 200 and sorted(z.namelist()) == ["sub/a.txt", "sub/deep/b.txt"] and z.read("sub/deep/b.txt") == b"BB"
        cd, body, _ = req("/fm/dl", {"paths": ["ux0:data/pvremote"]})
        z = zipfile.ZipFile(io.BytesIO(body))
        assert "pvremote/status.txt" in z.namelist() and "pvremote/token.txt" not in z.namelist() and b"T" * 32 not in body
        assert b"token.txt" in z.read("SKIPPED.txt")
        # rename, mkdir, copy, move, delete (confirm), find, diff, save to the launch-arg dir
        o("mkdir", path="ux0:data", name="d1")
        assert c("mkdir", path="ux0:data", name="d1") == 502
        o("rename", path="ux0:data/new.txt", name="renamed.txt")
        assert "/ux0:/data/renamed.txt" in F and "/ux0:/data/new.txt" not in F
        o("paste", mode="copy", paths=["ux0:data/sub", "ux0:data/renamed.txt"], dest="ux0:data/d1")
        assert F["/ux0:/data/d1/sub/deep/b.txt"] == b"BB" and F["/ux0:/data/d1/renamed.txt"] == b"new"
        o("paste", mode="move", paths=["ux0:data/renamed.txt"], dest="ux0:data/sub")
        assert "/ux0:/data/sub/renamed.txt" in F and "/ux0:/data/renamed.txt" not in F
        assert c("paste", mode="move", paths=["ux0:data/sub"], dest="ur0:data") == 400                    # across devices
        hits = o("find", path="ux0:data", q="B.TXT")["hits"]
        assert {h["path"] for h in hits} == {"ux0:data/sub/deep/b.txt", "ux0:data/d1/sub/deep/b.txt"}
        os.makedirs(os.path.join(fm.local_dir, "deep"))
        open(os.path.join(fm.local_dir, "a.txt"), "w").write("A")
        open(os.path.join(fm.local_dir, "deep", "b.txt"), "w").write("changed")
        open(os.path.join(fm.local_dir, "only.txt"), "w").write("x")
        srv.mtimes["/ux0:/data/sub/a.txt"] = int(time.time()) + 100
        rows = {r[1]: r[0] for r in o("diff", path="ux0:data/sub")["rows"]}
        assert rows == {"a.txt": "same", "deep/b.txt": "size differs", "only.txt": "local only", "renamed.txt": "vita only"}, rows
        o("save_local", paths=["ux0:data/sub/deep"])
        assert open(os.path.join(fm.dl_dir, "deep", "b.txt"), "rb").read() == b"BB"
        tai_up = o("up_begin", dir="ur0:tai", rel="config.txt", size=1, overwrite=True, confirm=True)
        o("up_chunk", id=tai_up["id"], off=0, data="QQ==")
        assert o("up_end", id=tai_up["id"])["backup"] and F["/ur0:/tai/config.txt"] == b"A"
        assert c("delete", paths=["ur0:tai/config.txt"]) == 400
        assert "backup ux0:data/pvremote/.bak/" in o("delete", paths=["ur0:tai/config.txt"], confirm=True)["log"]
        assert "/ur0:/tai/config.txt" not in F
        o("delete", paths=["ux0:data/d1", "ux0:data/up/big.bin"], confirm=True)
        assert not any(k.startswith("/ux0:/data/d1/") for k in F) and "/ux0:/data/up/big.bin" not in F
        assert F["/ux0:/data/pvremote/token.txt"] == b"T" * 32 and "/ux0:/data/pvremote/enabled" in F
        # pvremote: subfolders are a scratch area (the real-Vita write test runs in ux0:data/pvremote/fmtest)
        assert c("mkdir", path="ux0:data/pvremote", name="token2.txt") == 400 and c("mkdir", path="ux0:data/pvremote", name=".bak") == 400
        o("mkdir", path="ux0:data/pvremote", name="fmtest")
        u = o("up_begin", dir="ux0:data/pvremote/fmtest", rel="a.txt", size=2)
        o("up_chunk", id=u["id"], off=0, data="aGk=")
        o("up_end", id=u["id"])
        assert c("up_begin", dir="ux0:data/pvremote", rel="cmd.txt", size=1) == 400
        assert c("rename", path="ux0:data/pvremote/status.txt", name="s.txt") == 400
        assert c("delete", paths=["ux0:data/pvremote/.bak"], confirm=True) == 400
        o("delete", paths=["ux0:data/pvremote/fmtest"], confirm=True)
        assert not any(k.startswith("/ux0:/data/pvremote/fmtest") for k in F) and "/ux0:/data/pvremote/fmtest" not in srv.dirs
        # close turns the plugin FTP back off; next op reopens it
        assert o("close") == {"open": False} and fm.conn is None
        assert o("list", path="ux0:")["path"] == "ux0:" and fm.conn
        fm.last = 0
        time.sleep(5.5)
        assert fm.conn is None                                                                              # idle reaper
    finally:
        os.environ.pop("VR_FAKE_FTP_PORT", None)
        fm.close()
        fm.data, fm.dl_dir, fm.local_dir = old
        srv.shutdown()
        srv.server_close()
        tmp.cleanup()
    return "list/df/read(text,image,hex,sfo)/edit+backup/upload chunks+overwrite+cancel/download+zip/rename/mkdir/copy/move/delete/find/diff/save_local/sandbox+secret rejections/idle close"
