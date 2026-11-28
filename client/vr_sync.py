#!/usr/bin/env python3
"""vita-remote file tools over the plugin FTP (stdlib): push, pull, ls, cat, rm, savedata.

  push <local> <ux0:path> [--force]      file or dir (recursive); skips same size + remote mtime >= local
  pull <ux0:path> <local> [--force]      recursive; skips same size + same mtime (local mtime is set to remote)
  ls <path>                              name, size, mtime
  cat <path>                             <= 8 MB, raw bytes to stdout
  rm <path> --yes                        recursive delete; refused without --yes
  savedata backup <TITLEID> [--dir D]    ux0:user/00/savedata/<TID> -> D/<TID>-<ts>.tar.gz (default ~/.vita-remote/savedata)
  savedata restore <TITLEID> [archive|latest] --yes [--dir D]
                                         refused while the app runs; the current save is backed up first
  savedata list [<TITLEID>] [--dir D]

Safety: reads only ux0:, ur0:data|user|tai; writes/deletes only ux0:data|user, ur0:data. System partitions
(vs0 os0 sa0 pd0 ...) and '..' are refused here (the plugin also hides them unless `ftp on unsafe`).
Never touched: ux0:data/pvremote (token), ux0:user/NN and its savedata dir itself.
Unchanged-skip caveat: the Vita clock/timezone is unknown, so push compares remote mtime as UTC; use --force.
"""
import argparse, calendar, ftplib, io, os, re, shutil, sys, tarfile, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vr_tools

PATH_RE = re.compile(r"(ux0|ur0):/?([\w .@+=,()-]+(?:/[\w .@+=,()-]+)*)?/?", re.A)
READ_ROOTS = (("ux0",), ("ur0", "data"), ("ur0", "user"), ("ur0", "tai"))
WRITE_ROOTS = (("ux0", "data"), ("ux0", "user"), ("ur0", "data"))
UI_ROOTS = (("ux0", "data"), ("ux0", "user"), ("ur0", "data"))
NO_WRITE = (("ux0", "data", "pvremote"), ("ur0", "data", "pvremote"))
MAX_CAT = 8 << 20
TID_RE = re.compile(r"[A-Z0-9]{9}")


class SyncError(Exception):
    pass


def check(path, write=False, rm=False, roots=None):
    """'ux0:data/x' -> tuple (dev, part, ...). Raises SyncError for anything outside policy."""
    m = PATH_RE.fullmatch(path or "")
    if not m or ".." in path.split("/") or "\\" in path:
        raise SyncError(f"bad path {path!r} (ux0:... or ur0:..., no '..')")
    t = (m.group(1),) + tuple(p for p in (m.group(2) or "").split("/") if p)
    if any(p in (".", "") or p.strip() != p for p in t):
        raise SyncError(f"bad path {path!r}")
    ok = lambda rs: any(t[:len(r)] == r for r in rs)
    if not ok(roots or (WRITE_ROOTS if write else READ_ROOTS)):
        raise SyncError(f"{path}: outside the allowed area ({'write: ' + ' '.join(':'.join(r[:1]) + '/' + '/'.join(r[1:]) for r in WRITE_ROOTS) if write else 'ux0:, ur0:data|user|tai'})")
    low = tuple(p.lower().rstrip(". ") for p in t)       # FAT/exFAT is case-insensitive: PVRemote == pvremote
    if write and (any(low[:len(r)] == r for r in NO_WRITE) or t in WRITE_ROOTS):
        raise SyncError(f"{path}: protected")
    if rm and (len(t) < 3 or (t[:2] == ("ux0", "user") and len(t) < 5)):   # ux0:user/00/savedata/X at least
        raise SyncError(f"{path}: too shallow to delete")
    return t


def rp(t):
    return f"/{t[0]}:/" + "/".join(t[1:]) if len(t) > 1 else f"/{t[0]}:"


def _mtime(s):
    try:
        return calendar.timegm(time.strptime(s[:14], "%Y%m%d%H%M%S"))
    except (ValueError, TypeError):
        return 0


def listdir(f, p):
    """[(name, is_dir, size, mtime)] of remote dir p; raises ftplib.error_perm if not a dir."""
    out = []
    for name, facts in f.mlsd(p, facts=["type", "size", "modify"]):
        ty = facts.get("type", "")
        if ty in ("cdir", "pdir") or name in (".", "..", ""):
            continue
        if any(ch in name for ch in "/\\\0:"):   # a hostile/buggy server must not steer pull/rm outside the tree
            continue                                 # (':' = drive change / ADS in os.path.join on Windows)
        size = facts.get("size") or ""
        out.append((name, ty == "dir", int(size) if size.isdigit() else 0, _mtime(facts.get("modify"))))
    return sorted(out)


def is_dir(f, p):
    try:
        listdir(f, p)
        return True
    except ftplib.error_perm:
        return False


def stat(f, p):
    """(is_dir, size, mtime) or None, via the parent listing."""
    par, _, name = p.rpartition("/")
    if not par or par.endswith(":"):
        return (True, 0, 0) if p.count("/") <= 1 else None
    try:
        for n, d, s, m in listdir(f, par):
            if n == name:
                return d, s, m
    except ftplib.error_perm:
        pass
    return None


def _mkdirs(f, p, made):
    parts = p.split("/")[1:]
    for i in range(2, len(parts) + 1):               # parts[0] is the 'ux0:' device
        d = "/" + "/".join(parts[:i])
        if d not in made:
            try:
                f.mkd(d)
            except ftplib.error_perm:
                pass                                  # exists (or fails later on STOR)
            made.add(d)


def push(f, local, t, force=False, out=print):
    """Upload file or dir `local` to remote tuple t. Returns (sent, skipped)."""
    made, sent, skipped = set(), 0, 0
    todo = []
    if os.path.isdir(local):
        for root, _, names in os.walk(local):
            for n in sorted(names):
                lp = os.path.join(root, n)
                todo.append((lp, rp(t) + "/" + os.path.relpath(lp, local).replace(os.sep, "/")))
    elif os.path.isfile(local):
        dst = rp(t) + ("/" + os.path.basename(local) if (stat(f, rp(t)) or (0,))[0] is True else "")
        todo.append((local, dst))
    else:
        raise SyncError(f"{local}: no such file or directory")
    cache = {}
    for lp, dst in todo:
        st = os.stat(lp)
        par = dst.rpartition("/")[0]
        if par not in cache:
            try:
                cache[par] = {n: (s, m) for n, d, s, m in listdir(f, par) if not d}
            except ftplib.error_perm:
                cache[par] = {}
        r = cache[par].get(dst.rpartition("/")[2])
        if not force and r and r[0] == st.st_size and r[1] >= int(st.st_mtime) - 2:
            skipped += 1
            continue
        _mkdirs(f, par, made)
        with open(lp, "rb") as fh:
            f.storbinary(f"STOR {dst}", fh)
        sent += 1
        out(f"push {dst} ({st.st_size} B)")
    out(f"push done: {sent} sent, {skipped} unchanged")
    return sent, skipped


def pull(f, t, local, force=False, out=print):
    """Download remote tuple t (file or dir) into local. Returns (got, skipped)."""
    p = rp(t)
    st = stat(f, p)
    if st is None:
        raise SyncError(f"{p}: no such file or directory")
    files = []                                        # (remote, local, size, mtime)

    def walk(rpath, lpath):
        for n, d, s, m in listdir(f, rpath):
            if d:
                walk(rpath + "/" + n, os.path.join(lpath, n))
            else:
                files.append((rpath + "/" + n, os.path.join(lpath, n), s, m))
    if st[0]:
        os.makedirs(local, exist_ok=True)
        walk(p, local)
    else:
        files.append((p, os.path.join(local, t[-1]) if os.path.isdir(local) else local, st[1], st[2]))
    got = skipped = 0
    for rpth, lp, s, m in files:
        if not force and os.path.isfile(lp) and os.path.getsize(lp) == s and abs(os.path.getmtime(lp) - m) <= 2:
            skipped += 1
            continue
        os.makedirs(os.path.dirname(os.path.abspath(lp)), exist_ok=True)
        with open(lp + ".part", "wb") as fh:
            f.retrbinary(f"RETR {rpth}", fh.write)
        os.replace(lp + ".part", lp)
        if m:
            os.utime(lp, (m, m))
        got += 1
        out(f"pull {rpth} ({s} B)")
    out(f"pull done: {got} fetched, {skipped} unchanged")
    return got, skipped


def cat(f, t):
    p = rp(t)
    st = stat(f, p)
    if st is None or st[0]:
        raise SyncError(f"{p}: not a file")
    if st[1] > MAX_CAT:
        raise SyncError(f"{p}: {st[1]} bytes > {MAX_CAT} (use pull)")
    b = io.BytesIO()
    f.retrbinary(f"RETR {p}", b.write)
    return b.getvalue()


def rm(f, t, out=print):
    n = [0]

    def go(p):
        for name, d, _, _ in listdir(f, p):
            if d:
                go(p + "/" + name)
            else:
                f.delete(p + "/" + name)
                n[0] += 1
        f.rmd(p)
    p = rp(t)
    st = stat(f, p)
    if st is None:
        raise SyncError(f"{p}: no such file or directory")
    if st[0]:
        go(p)
    else:
        f.delete(p)
        n[0] += 1
    out(f"rm {p}: {n[0]} files removed")
    return n[0]


# ------------------------------------------------------------------ savedata ----
def save_dir(tid):
    if not TID_RE.fullmatch(tid or ""):
        raise SyncError("title id: 9 chars A-Z0-9")
    return ("ux0", "user", "00", "savedata", tid)


def app_running(c, tid):
    if any(l.startswith(tid) and l.rstrip().endswith("running") for l in c.text("apps").splitlines()):
        return True
    kv = dict(x.split("=", 1) for x in c.ok("info").split()[1:] if "=" in x)
    return tid in (kv.get("fb0_title"), kv.get("fb1_title"))


def default_dir():
    return os.path.join(__import__("vr_paths").data_dir(), "savedata")


def backup(f, tid, dest=None, out=print, tag=""):
    dest = dest or default_dir()
    os.makedirs(dest, exist_ok=True)
    arc = os.path.join(dest, f"{tid}-{time.strftime('%Y%m%d-%H%M%S')}{tag}.tar.gz")
    with tempfile.TemporaryDirectory() as d:
        n = pull(f, save_dir(tid), os.path.join(d, tid), True, lambda *_: None)[0]
        if n == 0:
            raise SyncError(f"no save data for {tid} (empty or missing)")
        with tarfile.open(arc, "w:gz") as tf:
            tf.add(os.path.join(d, tid), arcname=tid)
    out(f"saved {arc}: {n} files")
    return arc


def archives(tid, dest=None):
    d = dest or default_dir()
    try:
        return sorted(os.path.join(d, n) for n in os.listdir(d)
                      if n.endswith(".tar.gz") and (not tid or n.startswith(tid + "-")))
    except FileNotFoundError:
        return []


def restore(c, f, tid, arc=None, dest=None, out=print):
    t = save_dir(tid)
    if app_running(c, tid):
        raise SyncError(f"{tid} is running: close it first (killapp)")
    arc = arc or (archives(tid, dest) or [None])[-1]
    if not arc or not os.path.isfile(arc):
        raise SyncError("no archive to restore")
    with tarfile.open(arc) as tf:
        for m in tf.getmembers():
            n = m.name.split("/")
            if not (m.isfile() or m.isdir()) or n[0] != tid or ".." in n or m.name.startswith("/"):
                raise SyncError(f"{arc}: unsafe member {m.name!r}")
        backup(f, tid, dest, out, "-pre-restore")
        with tempfile.TemporaryDirectory() as d:
            tf.extractall(d)
            check("ux0:user/00/savedata/" + tid, write=True)
            sent = push(f, os.path.join(d, tid), t, True, lambda *_: None)[0]
    out(f"restored {arc} -> ux0:user/00/savedata/{tid}: {sent} files (files not in the archive were left)")
    return sent


# ----------------------------------------------------------------------- CLI ----
def run(c, cmd, rest, out=print, ftp_factory=None):
    ap = argparse.ArgumentParser(prog=cmd)
    ap.add_argument("pos", nargs="*")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--dir")
    try:
        a = ap.parse_args(rest)
    except SystemExit:
        raise SyncError("bad arguments (see vr_sync.py docstring)")
    pos, usage = a.pos, f"usage: {cmd} " + {
        "push": "<local> <ux0:path> [--force]", "pull": "<ux0:path> <local> [--force]", "ls": "<path>",
        "cat": "<path>", "rm": "<path> --yes",
        "savedata": "backup <TID> | restore <TID> [archive] --yes | list [<TID>]  [--dir D]"}[cmd]
    sub = pos.pop(0) if cmd == "savedata" and pos else None
    n = {"push": 2, "pull": 2, "ls": 1, "cat": 1, "rm": 1}.get(cmd)
    if (n and len(pos) != n) or (cmd == "savedata" and (sub not in ("backup", "restore", "list") or len(pos) > 2
                                                         or (sub == "backup" and len(pos) != 1)
                                                         or (sub == "restore" and not pos))):
        raise SyncError(usage)
    try:
        if cmd == "savedata" and sub == "list":
            for p in archives(pos[0] if pos else None, a.dir):
                out(f"{p} {os.path.getsize(p)}")
            return
        if cmd == "rm" and not a.yes:
            raise SyncError(f"rm {pos[0]}: add --yes to delete (recursive, no undo)")
        if cmd == "savedata" and sub == "restore" and not a.yes:
            raise SyncError("restore overwrites the save: add --yes")
        t = None if cmd == "savedata" else check(pos[1], write=True) if cmd == "push" \
            else check(pos[0], write=cmd == "rm", rm=cmd == "rm")
        with (ftp_factory or vr_tools.VitaFtp)(c.ok, c.host, c.token) as ftp:
            f = ftp.f
            if cmd == "push":
                push(f, pos[0], t, a.force, out)
            elif cmd == "pull":
                pull(f, t, pos[1], a.force, out)
            elif cmd == "ls":
                for nme, d, s, m in listdir(f, rp(t)):
                    out(f"{'d' if d else '-'} {s:>10} {time.strftime('%Y-%m-%d %H:%M', time.gmtime(m))} {nme}{'/' if d else ''}")
            elif cmd == "cat":
                sys.stdout.flush()
                out(cat(f, t).decode("utf-8", "replace"), end="")
            elif cmd == "rm":
                rm(f, t, out)
            elif sub == "backup":
                backup(f, pos[0], a.dir, out)
            else:
                restore(c, f, pos[0], pos[1] if len(pos) > 1 else None, a.dir, out)
    except (SyncError, ftplib.Error, vr_tools.ToolError) as e:
        import vita_remote as vr
        raise vr.RemoteError(str(e))


# ------------------------------------------------------------------ selftest ----
class FakeFtp:
    """In-memory stand-in for vr_tools.VitaFtp (+ its .f ftplib object). files: '/ux0:/data/a' -> bytes."""
    files, mt = {}, {}

    def __init__(self, *a):
        self.f = self

    __enter__ = lambda self: self
    __exit__ = lambda self, *e: None

    def _isdir(self, p):
        return any(k.startswith(p.rstrip("/") + "/") for k in self.files)

    def mlsd(self, p, facts=None):
        p = p.rstrip("/")
        if not self._isdir(p):
            raise ftplib.error_perm("550 No such directory")
        seen = {}
        for k, v in self.files.items():
            if k.startswith(p + "/"):
                n, _, rest = k[len(p) + 1:].partition("/")
                seen[n] = (rest != "", len(v), self.mt.get(k, 0))
        for n, (d, s, m) in seen.items():
            yield n, {"type": "dir" if d else "file", "size": str(s),
                      "modify": time.strftime("%Y%m%d%H%M%S", time.gmtime(m))}

    def mkd(self, p):
        pass

    get = lambda self, p: self.files[p]
    names = lambda self, p: [k.rsplit("/", 1)[-1] for k in self.files if k.startswith(p + "/")]

    def retrbinary(self, cmd, cb):
        cb(self.files[cmd[5:]])

    def storbinary(self, cmd, fh):
        self.files[cmd[5:]] = fh.read()
        self.mt[cmd[5:]] = int(time.time())

    def delete(self, p):
        del self.files[p]

    def rmd(self, p):
        assert not self._isdir(p), "rmd on non-empty dir"


def selftest():
    # policy
    for bad in ("vs0:data/x", "ux0:data/../app", "ux0:/../x", "os0:kd", "sa0:", "ur0:tai/../x", "ux0:data\\x", "ur0:app"):
        try:
            check(bad, write=bad.startswith("ux0:data"))
            raise AssertionError(bad)
        except SyncError:
            pass
    assert check("ux0:app/PCSE00001") == ("ux0", "app", "PCSE00001") and check("ur0:tai/config.txt")
    for bad, kw in (("ux0:app/X", dict(write=True)), ("ux0:data", dict(write=True)), ("ux0:data/pvremote/token.txt", dict(write=True)),
                    ("ux0:user/00", dict(write=True, rm=True)),("ux0:user/00/savedata", dict(write=True, rm=True)),
                    ("ur0:tai/config.txt", dict(write=True))):
        try:
            check(bad, **kw)
            raise AssertionError(bad)
        except SyncError:
            pass
    assert check("ux0:data/g/sub/x.bin", write=True, rm=True)
    for bad in ("ux0:data/PVRemote/token.txt", "ux0:data/PVREMOTE", "ur0:data/Pvremote/x", "ux0:data/pvremote./token.txt"):
        try:
            check(bad, write=True)
            raise AssertionError(bad)                                    # case-insensitive FAT: still protected
        except SyncError:
            pass

    class Evil:                                                          # server returning hostile names
        def mlsd(self, p, facts=None):
            for n in ("ok.txt", "../../evil", "a/b", "x\\y", "..", "C:evil", "f.txt:ads"):
                yield n, {"type": "file", "size": "1", "modify": "20200101000000"}
            yield "odd.txt", {"type": "file", "size": "-1x", "modify": "garbage"}
    assert [e[:3] for e in listdir(Evil(), "/ux0:/data")] == [("odd.txt", False, 0), ("ok.txt", False, 1)]
    FakeFtp.files, FakeFtp.mt = {}, {}

    class C:
        host, token = "x", "t" * 32
        running = False
        ok = lambda s, l: "info fb0_title=NPXS10001 fb1_title=none"
        text = lambda s, l: "ABCD12345 Game running\n" if C.running else "ABCD12345 Game\n"
    c, lines = C(), []
    out = lambda *a, end="\n": lines.append(" ".join(map(str, a)) + end)
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "src")
        os.makedirs(src + "/sub")
        open(src + "/a.txt", "w").write("hello")
        open(src + "/sub/b.bin", "wb").write(b"\0\1\2")
        run(c, "push", [src, "ux0:data/proj"], out, FakeFtp)
        assert FakeFtp.files["/ux0:/data/proj/a.txt"] == b"hello" and FakeFtp.files["/ux0:/data/proj/sub/b.bin"] == b"\0\1\2"
        run(c, "push", [src, "ux0:data/proj"], out, FakeFtp)
        assert "0 sent, 2 unchanged" in lines[-1], lines[-1]            # unchanged skipped
        open(src + "/a.txt", "w").write("HELLO")                          # same size, newer
        os.utime(src + "/a.txt", (time.time() + 100, time.time() + 100))
        run(c, "push", [src, "ux0:data/proj"], out, FakeFtp)
        assert "1 sent" in lines[-1] and FakeFtp.files["/ux0:/data/proj/a.txt"] == b"HELLO"
        run(c, "push", [src + "/a.txt", "ux0:data/one.txt"], out, FakeFtp)
        assert FakeFtp.files["/ux0:/data/one.txt"] == b"HELLO"
        run(c, "ls", ["ux0:data/proj"], out, FakeFtp)
        assert any(l.startswith("d") and l.strip().endswith("sub/") for l in lines)
        dst = os.path.join(d, "dst")
        run(c, "pull", ["ux0:data/proj", dst], out, FakeFtp)
        assert open(dst + "/sub/b.bin", "rb").read() == b"\0\1\2" and "2 fetched" in lines[-1]
        FakeFtp.mt["/ux0:/data/proj/a.txt"] = FakeFtp.mt["/ux0:/data/proj/sub/b.bin"] = 1700000000
        run(c, "pull", ["ux0:data/proj", dst], out, FakeFtp)             # mtimes differ once -> refetch, then skipped
        run(c, "pull", ["ux0:data/proj", dst], out, FakeFtp)
        assert "0 fetched, 2 unchanged" in lines[-1], lines[-1]
        run(c, "cat", ["ux0:data/one.txt"], out, FakeFtp)
        assert lines[-1] == "HELLO"
        for bad in (("push", [src, "ux0:app/x"]), ("rm", ["ux0:data/proj"]), ("rm", ["vs0:x", "--yes"]),
                    ("ls", ["vs0:"]), ("pull", ["os0:kd", d])):
            try:
                run(c, bad[0], bad[1], out, FakeFtp)
                raise AssertionError(bad)
            except Exception as e:
                assert type(e).__name__ == "RemoteError", (bad, e)
        run(c, "rm", ["ux0:data/proj", "--yes"], out, FakeFtp)
        assert not any(k.startswith("/ux0:/data/proj") for k in FakeFtp.files) and "/ux0:/data/one.txt" in FakeFtp.files
        # savedata
        sd = "/ux0:/user/00/savedata/ABCD12345/"
        FakeFtp.files[sd + "sce_sys/x.bin"], FakeFtp.files[sd + "slot0"] = b"sys", b"save1"
        bd = os.path.join(d, "bk")
        run(c, "savedata", ["backup", "ABCD12345", "--dir", bd], out, FakeFtp)
        arcs = archives("ABCD12345", bd)
        assert len(arcs) == 1 and "ABCD12345/slot0" in tarfile.open(arcs[0]).getnames()
        FakeFtp.files[sd + "slot0"] = b"CHANGED"
        for kw, why in ((["restore", "ABCD12345", "--dir", bd], "--yes"),):
            try:
                run(c, "savedata", kw, out, FakeFtp)
                raise AssertionError("restore w/o --yes")
            except Exception as e:
                assert "--yes" in str(e)
        C.running = True
        try:
            run(c, "savedata", ["restore", "ABCD12345", "--yes", "--dir", bd], out, FakeFtp)
            raise AssertionError("restore while running")
        except Exception as e:
            assert "running" in str(e)
        assert FakeFtp.files[sd + "slot0"] == b"CHANGED"
        C.running = False
        time.sleep(1.1)                                                  # timestamped names differ
        run(c, "savedata", ["restore", "ABCD12345", "--yes", "--dir", bd], out, FakeFtp)
        assert FakeFtp.files[sd + "slot0"] == b"save1" and len(archives("ABCD12345", bd)) == 2   # + pre-restore backup
        try:
            run(c, "savedata", ["backup", "abc", "--dir", bd], out, FakeFtp)
            raise AssertionError("bad tid")
        except Exception as e:
            assert "title id" in str(e)
    print("vr_sync selftest OK: path policy, push/pull skip-unchanged, ls/cat/rm(confirm), savedata backup/restore")


if __name__ == "__main__":
    selftest()
