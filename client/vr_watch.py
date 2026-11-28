#!/usr/bin/env python3
"""watch: hot-deploy loop (stdlib).

  watch <dir-or-vpk> [TITLEID] [--secs N] [--no-launch]

Polls a local .vpk (or the newest .vpk under a directory, 2 levels deep). When it has changed
(mtime/size, stable for the debounce time, a valid zip, different sha1 than the last deploy) it runs
the existing `run` flow (unlock, upload+install, launch, tail log N s, crash summary) and prints one
status line. A crash rings the terminal bell. Ctrl-C stops cleanly. The first pass deploys at once.
"""
import hashlib, os, re, sys, threading, time, zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vita_remote as vr
import vr_dev

TID = re.compile(r"[A-Z0-9]{9}")
USAGE = "usage: watch <dir-or-vpk> [TITLEID] [--secs N] [--no-launch]"


class WatchError(Exception):
    pass


def _vpks(d, depth=2):
    try:
        with os.scandir(d) as it:
            for e in it:
                if e.name.startswith("."):
                    continue
                if e.is_file() and e.name.lower().endswith(".vpk"):
                    yield e.path
                elif e.is_dir() and depth > 1:
                    yield from _vpks(e.path, depth - 1)
    except OSError:
        return


def find_vpk(path):
    """file -> itself (if it exists); dir -> newest .vpk below it; else None."""
    if os.path.isfile(path):
        return path
    best = None
    for p in _vpks(path):
        try:
            m = os.stat(p).st_mtime_ns
        except OSError:
            continue
        if best is None or m > best[0]:
            best = (m, p)
    return best[1] if best else None


def _sha1(p):
    h = hashlib.sha1()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


class Watcher:
    """tick(now) is one poll; deploy(vpk) -> (status OK|CRASH|FAIL, message, lines)."""

    def __init__(self, path, deploy, out=print, debounce=1.5, bell=None, on_event=None, clock=time.strftime):
        self.path, self.deploy, self.out, self.debounce = path, deploy, out, debounce
        self.bell = bell or (lambda: (sys.stdout.write("\a"), sys.stdout.flush()))
        self.on_event, self.clock = on_event or (lambda *_: None), clock
        self.sig, self.sig_t, self.pending, self.done, self.waiting = None, 0.0, False, None, False
        self.n = self.crashes = self.fails = 0

    def tick(self, now):
        t = find_vpk(self.path)
        if not t:
            if not self.waiting:
                self.waiting = True
                self.out(f"waiting for a .vpk in {self.path}")
            self.sig = None
            return None
        self.waiting = False
        try:
            st = os.stat(t)
        except OSError:
            return None
        sig = (t, st.st_mtime_ns, st.st_size)
        if sig != self.sig:
            self.sig, self.sig_t, self.pending = sig, now, True
            return None
        if not self.pending or now - self.sig_t < self.debounce or st.st_size == 0:
            return None
        if not zipfile.is_zipfile(t):                 # still being written
            return None
        self.pending = False
        h = _sha1(t)
        if h == self.done:
            return "same"
        self.done = h
        return self.fire(t, h, st.st_size)

    def fire(self, vpk, h, size):
        self.n += 1
        t0 = time.monotonic()
        try:
            status, msg, lines = self.deploy(vpk)
        except (vr.RemoteError, OSError) as e:
            status, msg, lines = "FAIL", str(e), []
        dt = time.monotonic() - t0
        if status == "CRASH":
            self.crashes += 1
            self.bell()
        elif status == "FAIL":
            self.fails += 1
        self.out(f"{self.clock('%H:%M:%S')} #{self.n} {os.path.basename(vpk)} {size / 1048576:.1f}MB sha={h[:8]} "
                 f"{status} {dt:.1f}s {msg}".rstrip())
        if status != "OK":
            for l in lines[-12:]:
                self.out("  " + l)
        self.on_event(status, msg)
        return status


def parse(rest):
    secs, launch, pos, it = 10, True, [], iter(rest)
    for a in it:
        if a == "--secs":
            v = next(it, "")
            if not v.isdigit():
                raise WatchError(USAGE)
            secs = int(v)
        elif a == "--no-launch":
            launch = False
        else:
            pos.append(a)
    if not 1 <= len(pos) <= 2 or (len(pos) == 2 and not TID.fullmatch(pos[1])):
        raise WatchError(USAGE)
    if not os.path.exists(pos[0]):
        raise WatchError(f"no such file or directory: {pos[0]}")
    return pos[0], (pos[1] if len(pos) > 1 else None), secs, launch


def make_deploy(c, tid, secs, launch, connect=None, ftp_factory=None):
    holder = [c]

    def deploy(vpk):
        args = [vpk] + ([tid] if tid else []) + ["--secs", str(secs)] + ([] if launch else ["--no-launch"])
        lines = []
        for attempt in (0, 1):
            try:
                vr_dev.run_dev(holder[0], args, lambda *a, **k: lines.append(" ".join(map(str, a))), ftp_factory)
                return "OK", (lines[-1] if lines else ""), lines
            except (vr.RemoteError, OSError) as e:
                lost = isinstance(e, OSError) or "connection closed" in str(e)
                if lost and attempt == 0 and connect:
                    lines.append(f"connection lost ({e}); reconnecting")
                    holder[0] = connect()
                    continue
                return ("CRASH" if "app crashed" in str(e) else "FAIL"), str(e), lines
    return deploy


def watch(c, rest, out=print, connect=None, ftp_factory=None, stop=None, poll=1.0, debounce=1.5,
          sleep=time.sleep, now=time.monotonic, on_event=None, bell=None, max_deploys=None):
    path, tid, secs, launch = parse(rest)
    w = Watcher(path, make_deploy(c, tid, secs, launch, connect, ftp_factory), out, debounce, bell, on_event)
    out(f"watching {path} (every {poll:g}s, debounce {debounce:g}s; Ctrl-C to stop)")
    try:
        while not (stop and stop()) and not (max_deploys and w.n >= max_deploys):
            w.tick(now())
            sleep(poll)
    except KeyboardInterrupt:
        pass
    out(f"watch stopped: {w.n} deploys, {w.crashes} crashes, {w.fails} failures")
    return w


def run(c, rest, out=print):
    try:
        connect = lambda: vr.Client(c.host, c.token, port=c.s.getpeername()[1], timeout=30)
        watch(c, rest, out, connect=connect)
    except WatchError as e:
        raise vr.RemoteError(str(e))


# ---------------------------------------------------------------- selftest ----
class MemFtp:
    """in-memory stand-in for vr_tools.VitaFtp (put/get only), for tests"""
    store = {}

    def __init__(self, *a):
        pass

    __enter__ = lambda self: self
    __exit__ = lambda self, *e: None
    put = lambda self, p, data: MemFtp.store.__setitem__(p, data)
    get = lambda self, p: MemFtp.store[p]


def _zip(p, payload):
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("eboot.bin", payload)


def selftest(c):
    import tempfile
    lines, rings, calls = [], [], []
    out = lambda *a, **k: lines.append(" ".join(map(str, a)))
    with tempfile.TemporaryDirectory() as d:
        sub = os.path.join(d, "build")
        os.mkdir(sub)
        a, b = os.path.join(sub, "a.vpk"), os.path.join(d, "b.vpk")
        _zip(a, "1")
        os.utime(a, (1, 1))
        _zip(b, "2")
        assert find_vpk(d) == b and find_vpk(a) == a and find_vpk(os.path.join(d, "none")) is None
        res = iter(["OK", "OK", "CRASH", "FAIL"])

        def dep(v):
            calls.append(v)
            s = next(res)
            return s, "m", ["l1", "l2"]
        w = Watcher(b, dep, out, debounce=1.5, bell=lambda: rings.append(1), clock=lambda f: "12:00:00")
        assert w.tick(0) is None and w.tick(1) is None and not calls            # changed -> debouncing
        assert w.tick(2) == "OK" and len(calls) == 1                           # stable -> deploy
        assert w.tick(5) is None and len(calls) == 1                           # nothing new
        os.utime(b, (500, 500))                                                  # touched, same content
        assert w.tick(6) is None and w.tick(8) == "same" and len(calls) == 1
        _zip(b, "changed")                                                       # new content
        assert w.tick(9) is None and w.tick(11) == "OK" and len(calls) == 2
        with open(b, "wb") as f:                                                 # half written: not a zip yet
            f.write(b"PK\x03\x04junk")
        assert w.tick(12) is None and w.tick(14) is None and len(calls) == 2
        _zip(b, "crashy")
        assert w.tick(15) is None and w.tick(17) == "CRASH" and rings == [1]
        _zip(b, "failing")
        assert w.tick(18) is None and w.tick(20) == "FAIL" and w.fails == 1 and w.crashes == 1
        assert any("#3 b.vpk" in l and "CRASH" in l for l in lines) and "  l2" in lines, lines
        try:
            parse([os.path.join(d, "nope")])
            raise AssertionError
        except WatchError:
            pass
        try:
            parse([d, "lower1234"])
            raise AssertionError
        except WatchError:
            pass
        # integration with FakeVita: initial deploy installs + launches, then an edit redeploys
        lines.clear()
        done = []

        def edit_then_stop(i=[0]):
            i[0] += 1
            if not done and any(" OK " in l for l in lines):     # after the first deploy: change the file
                _zip(b, "v2")
                done.append(1)
            return i[0] > 600
        w = watch(c, [b, "ABCD12345", "--secs", "0"], out, ftp_factory=MemFtp, stop=edit_then_stop,
                  poll=0.01, debounce=0.03, max_deploys=2, bell=lambda: None)
        assert w.n == 2 and w.fails == 0, (w.n, w.fails, lines)
        assert sum("OK" in l and "#" in l for l in lines) == 2, lines
    return "watch: newest-vpk pick, debounce, partial-zip guard, same-content skip, crash bell, FakeVita redeploy loop"


if __name__ == "__main__":
    print(__doc__)
