#!/usr/bin/env python3
"""vita-remote dev-loop helpers (stdlib): unlock, wait-ready, run.

  unlock [status|learn]            plugin does the work (thumbnail vs lockref.bin, PS / swipe-up,
                                   max 3 verified attempts). `learn` stores the CURRENT screen as
                                   the lock-screen reference: run it once while the lock screen shows.
  wait-ready [--timeout s]         wait for the plugin (TCP 5555, default 600 s), then unlock if needed
  run <vpk> [TITLEID] [--secs N] [--no-launch]
                                   <vpk> = ux0:... path on the Vita, or a local file (uploaded over the
                                   plugin FTP to ux0:data/pvremote/run.vpk, sha1-verified). Unlock,
                                   install (istatus), launch, tail the app log N s (default 10), print
                                   a crash summary if a new dump appears (exit 1).
"""
import hashlib, os, re, socket, sys, time

CMDS = ("wait-ready", "run")
RUN_VPK = "ux0:data/pvremote/run.vpk"


def _err(msg):
    import vita_remote as vr
    return vr.RemoteError(msg)


def ensure_unlocked(c, out=print):
    """Unlock if the plugin says locked/off/unknown. Raises if it stays locked."""
    st = c.ok("unlock status")
    if "state=unlocked" in st:
        return st
    out(f"screen not unlocked ({st}); unlocking")
    r = c.ok("unlock")
    out(r)
    st = c.ok("unlock status")
    if "state=locked" in st or "state=off" in st:
        raise _err(f"still locked: {st}")
    return st


def wait_plugin(connect, timeout=600, out=print, sleep=time.sleep, now=time.monotonic, every=5):
    """connect() -> Client or raises OSError/RemoteError. Polls up to `timeout` s."""
    end, n = now() + timeout, 0
    while True:
        try:
            return connect()
        except Exception as e:      # refused / timeout / auth while booting
            if now() >= end:
                raise _err(f"plugin not reachable after {timeout} s ({e})")
            n += 1
            if n % 6 == 1:
                out(f"waiting for plugin ({int(end - now())} s left)")
            sleep(every)


def wait_ready(connect, rest, out=print, **kw):
    t = 600
    if rest:
        if len(rest) != 2 or rest[0] != "--timeout" or not rest[1].isdigit():
            raise _err("usage: wait-ready [--timeout s]")
        t = int(rest[1])
    c = wait_plugin(connect, t, out, **kw)
    try:
        out(c.ok("info"))
        out(ensure_unlocked(c, out))
    finally:
        c.close()


def new_lines(prev, cur):
    for k in range(min(len(prev), len(cur)), 0, -1):
        if prev[-k:] == cur[:k]:
            return cur[k:]
    return cur


def upload_vpk(c, path, ftp_factory=None):
    import vr_tools
    data = open(path, "rb").read()
    want = hashlib.sha1(data).hexdigest()
    ftp = (ftp_factory or vr_tools.VitaFtp)(c.cmd, c.host, c.token)
    with ftp as f:
        f.put("/" + RUN_VPK.replace(":", ":/", 1), data)
        got = hashlib.sha1(f.get("/" + RUN_VPK.replace(":", ":/", 1))).hexdigest()
    if got != want:
        raise _err(f"upload hash mismatch ({got[:12]} != {want[:12]}); nothing installed")
    return RUN_VPK


def run_dev(c, rest, out=print, ftp_factory=None, sleep=time.sleep, now=time.monotonic):
    import vr_tools
    secs, launch, pos, it = 10, True, [], iter(rest)
    for a in it:
        if a == "--secs":
            v = next(it, "")
            if not v.isdigit():
                raise _err("usage: run <vpk> [TITLEID] [--secs N] [--no-launch]")
            secs = int(v)
        elif a == "--no-launch":
            launch = False
        else:
            pos.append(a)
    if not 1 <= len(pos) <= 2:
        raise _err("usage: run <vpk> [TITLEID] [--secs N] [--no-launch]")
    vpk, tid = pos[0], pos[1] if len(pos) > 1 else None
    if not vpk.startswith("ux0:"):
        if not os.path.isfile(vpk):
            raise _err(f"no such file: {vpk}")
        out(f"uploading {vpk} -> {RUN_VPK}")
        vpk = upload_vpk(c, vpk, ftp_factory)
    ensure_unlocked(c, out)
    before = set(vr_tools.dump_names(c.text("crashes")))
    res = c.install(vpk, out=out)
    m = re.search(r"installed (\w{9})", res)
    tid = tid or (m.group(1) if m else None)
    if not tid:
        raise _err(f"no title id (install said: {res}); pass it as 2nd argument")
    if not launch:
        return out(f"installed {tid}")
    out(c.ok(f"launch {tid}"))
    end, seen = now() + secs, []
    crashed = []
    while True:
        try:
            body = c.text(f"applog {tid} 60").splitlines()
        except Exception:                       # no app log file: fall back to the klog ring
            body = ["source: klog"] + [l for l in c.log(200).splitlines() if tid in l]
        cur = body[1:]
        for l in new_lines(seen, cur):
            out(l)
        seen = cur or seen
        crashed = [n for n in vr_tools.dump_names(c.text("crashes")) if n not in before]
        if crashed or now() >= end:
            break
        sleep(2)
    for n in crashed:
        summ = c.text(f"crash {n}")
        try:
            import vr_crash
            h = vr_crash.note(summ, n)                  # crash history line ('' if it could not be recorded)
        except Exception:
            h = ""
        out(f"=== NEW CRASH {n}\n" + summ + (h + "\n" if h else ""), end="")
    if crashed:
        raise _err(f"app crashed: {', '.join(crashed)}")
    out(f"ok ran {tid} {secs}s, no new crash dump")


def selftest():
    import shutil, tempfile
    home, old_home = tempfile.mkdtemp(), os.environ.get("VITA_REMOTE_HOME")
    os.environ["VITA_REMOTE_HOME"] = home                # the crash history goes to a scratch dir
    class C:
        host, token = "x", "t"
        def __init__(s, crash=False, locked=0):
            s.crash, s.n, s.locked, s.sent = crash, 0, locked, []
        def ok(s, line):
            s.sent.append(line)
            if line == "unlock status":
                return "unlock ref=yes state=%s auto=on" % ("locked" if s.locked else "unlocked")
            if line == "unlock":
                s.locked = 0
                return "ok unlocked tries=1"
            return "ok"
        def text(s, line):
            if line == "crashes":
                s.n += 1
                return "psp2core-9-ABCD12345.psp2dmp 1 t\n" + ("psp2core-10-ABCD12345.psp2dmp 1 t\n" if s.crash and s.n > 1 else "")
            if line.startswith("crash "):
                return "thread main pc=eboot.bin+0x10\n"
            return "source: f\nl1\nl2\n"
        def install(s, p, out=print):
            s.sent.append("install " + p)
            return "ok installed ABCD12345"
        def log(s, n): return ""
        def close(s): pass
    for a, b, want in (([], ["a"], ["a"]), (["a", "b"], ["b", "c"], ["c"]), (["a", "b"], ["x"], ["x"]),
                       (["a", "b"], ["a", "b"], [])):
        assert new_lines(a, b) == want, (a, b)
    got = []
    out = lambda *a, end="\n": got.append(" ".join(map(str, a)))
    c = C(locked=1)
    run_dev(c, ["ux0:data/a.vpk", "--secs", "0"], out, sleep=lambda s: None)
    assert c.sent[:3] == ["unlock status", "unlock", "unlock status"], c.sent        # unlocked first
    assert "install ux0:data/a.vpk" in c.sent and "launch ABCD12345" in c.sent and "l2" in got
    try:
        run_dev(C(crash=True), ["ux0:data/a.vpk", "--secs", "5"], out, sleep=lambda s: None)
        raise AssertionError("crash not reported")
    except Exception as e:
        assert "crashed" in str(e), e
    assert "NEW CRASH psp2core-10" in "\n".join(got)
    class Stuck(C):
        def ok(s, l): return "unlock ref=yes state=locked auto=off" if l == "unlock status" else "ok x"
    try:
        ensure_unlocked(Stuck(), out)
        raise AssertionError
    except Exception as e:
        assert "still locked" in str(e)
    # wait_plugin: fails twice, then connects; and times out without retrying forever
    calls, clock = [], [0]
    def conn():
        calls.append(1)
        if len(calls) < 3:
            raise OSError("refused")
        return "client"
    assert wait_plugin(conn, 600, out, sleep=lambda s: clock.__setitem__(0, clock[0] + s), now=lambda: clock[0]) == "client"
    clock[0] = 0
    try:
        wait_plugin(lambda: (_ for _ in ()).throw(OSError("no")), 30, out,
                    sleep=lambda s: clock.__setitem__(0, clock[0] + s), now=lambda: clock[0])
        raise AssertionError
    except Exception as e:
        assert "not reachable" in str(e)
    os.environ.pop("VITA_REMOTE_HOME", None) if old_home is None else os.environ.__setitem__("VITA_REMOTE_HOME", old_home)
    shutil.rmtree(home, ignore_errors=True)
    print("vr_dev selftest OK: unlock-first, install/launch/tail, crash report, new_lines, wait_plugin")


if __name__ == "__main__":
    selftest() if sys.argv[1:2] == ["selftest"] else print(__doc__)
