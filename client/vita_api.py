#!/usr/bin/env python3
"""vita_api: importable Python API for a Vita running the vita-remote plugin (stdlib only).

    import sys; sys.path.insert(0, "client")
    from vita_api import VitaRemote
    with VitaRemote("192.168.1.50", token_file="token.txt") as v:   # or VITA_IP / VITA_TOKEN(_FILE)
        v.unlock(); v.launch("ABCD12345")
        v.wait_for_screen("ref/menu.png", timeout=20)
        v.tap_image("ref/start.png"); v.btn("cross"); print(v.fps()["fps"])

Every method raises vita_api.RemoteError (== vita_remote.RemoteError) on failure.
Coordinates: `tap`/`swipe` use the touch panel (x 0-959, y 0-543); images/regions are 480x272 screen pixels.
`python3 client/vita_api.py selftest` runs it against the in-process FakeVita.
"""
import os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vita_remote as vr
import vr_dev, vr_find, vr_screen
from vita_remote import RemoteError

TID = re.compile(r"[A-Z0-9]{9}")
_quiet = lambda *a, **k: None


def _kv(line):
    d = {}
    for t in line.split():
        if "=" in t:
            k, v = t.split("=", 1)
            try:
                d[k] = int(v, 0) if re.fullmatch(r"-?(0x[0-9a-fA-F]+|\d+)", v) else float(v)
            except ValueError:
                d[k] = v
    return d


class VitaRemote:
    """One connection to the plugin (up to 3 clients are allowed at once)."""

    def __init__(self, ip=None, token=None, token_file=None, port=vr.PORT, timeout=30, connect=True):
        self.ip = ip or os.environ.get("VITA_IP")
        self.token, self.port, self.timeout, self.c = token, port, timeout, None
        if not self.token:
            tf = token_file or os.environ.get("VITA_TOKEN_FILE")
            if tf:
                with open(tf, encoding="utf-8-sig") as f:
                    self.token = f.read().strip()
            else:
                self.token = (os.environ.get("VITA_TOKEN") or "").strip() or None
        if connect:
            self.connect()

    # ---- connection
    def connect(self):
        """Open (or reopen) the connection and authenticate."""
        if not self.ip or not self.token:
            raise RemoteError("need ip and token (arguments, VITA_IP, VITA_TOKEN or VITA_TOKEN_FILE)")
        self.close()
        self.c = vr.Client(self.ip, self.token, port=self.port, timeout=self.timeout)
        return self

    def close(self):
        if self.c:
            try:
                self.c.cmd("quit")
            except (RemoteError, OSError):
                pass
            self.c.close()
            self.c = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---- raw
    def cmd(self, line):
        """Send one protocol line, return the reply text (single line, or the `text N` body). Raises on `err ...`."""
        return self.c.text(line).rstrip("\n")

    def ping(self):
        return self.cmd("ping") == "pong"

    def info(self):
        return _kv(self.cmd("info"))

    # ---- input
    def btn(self, keys, ms=100):
        """Press buttons for ms: 'cross', 'cross+up', 'l2' / 'r2' (rear-touch corners)."""
        vr.run(self.c, "btn", [str(keys), str(int(ms))], out=_quiet)

    def tap(self, x, y, ms=100):
        """Touch the front panel at x 0-959, y 0-543."""
        if not (0 <= x <= 959 and 0 <= y <= 543):
            raise RemoteError("tap: x 0-959, y 0-543")
        self.cmd(f"touch {int(x)} {int(y)} {int(ms)}")

    def swipe(self, x1, y1, x2, y2, ms=300):
        self.cmd(f"swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}")

    def stick(self, side, x, y, ms=150):
        """Analog stick `l`/`r`, x/y -127..127; blocks ms then re-centres."""
        if side not in ("l", "r"):
            raise RemoteError("stick: side is 'l' or 'r'")
        self.cmd(f"stick {side} {int(x)} {int(y)} {int(ms)}")

    # ---- screen
    def shot(self, path=None, fb=None):
        """Screenshot -> (width, height, rgb bytes); also written as PNG when `path` is given."""
        ppm = self.c.shot(fb)
        if path:
            vr.ppm_to_png(ppm, path)
        return vr_screen.read_image(ppm)

    def wait_for_screen(self, ref, timeout=30.0, threshold=4.0, region=None):
        """Wait until the screen matches the reference image (mean abs diff <= threshold). Returns the diff."""
        try:
            return vr_screen.wait_for_screen(self.c, ref, timeout, threshold, vr_screen.parse_region(region), None, _quiet)
        except vr_screen.ScreenError as e:
            raise RemoteError(str(e))

    def find_image(self, ref, threshold=vr_find.THRESHOLD, region=None):
        """Best match of a template: dict found/x/y/w/h/cx/cy/score (score 0 = identical). Never raises on no match."""
        try:
            return vr_find.locate(self.c, vr_screen.read_image(ref), threshold, vr_screen.parse_region(region))
        except vr_screen.ScreenError as e:
            raise RemoteError(str(e))

    def wait_for_image(self, ref, timeout=30.0, threshold=vr_find.THRESHOLD, region=None):
        r = self._need(ref, threshold, region, timeout)
        return r

    def tap_image(self, ref, threshold=vr_find.THRESHOLD, region=None, timeout=0.0, ms=100):
        """Find the template and touch its centre. Returns the match."""
        r = self._need(ref, threshold, region, timeout)
        x, y = vr_find.touch_xy(r)
        self.tap(x, y, ms)
        return r

    def _need(self, ref, threshold, region, timeout):
        try:
            r = vr_find.locate(self.c, vr_screen.read_image(ref), threshold, vr_screen.parse_region(region), timeout)
        except vr_screen.ScreenError as e:
            raise RemoteError(str(e))
        if not r["found"]:
            raise RemoteError(vr_find.fmt(r, threshold))
        return r

    # ---- perf
    def fps(self, secs=1):
        """Frame rate of the on-screen app: dict with `fps`, `hitches`, `title`, ... (secs 1-10)."""
        line = self.cmd(f"fps {int(secs)}")
        return dict(_kv(line), fps=float(line.split()[1]))

    def perf(self):
        """Clocks, per-core load string, memory, battery as a dict (-1 = unavailable)."""
        return _kv(self.cmd("perf"))

    # ---- apps
    def unlock(self):
        """Unlock the Vita if it shows the lock screen. Returns the unlock status line."""
        return vr_dev.ensure_unlocked(self.c, _quiet)

    def launch(self, tid, keep=False):
        if not TID.fullmatch(tid):
            raise RemoteError("title id: 9 chars A-Z0-9")
        return self.cmd(f"launch {tid}" + (" keep" if keep else ""))

    def kill(self):
        return self.cmd("killapp")

    def install(self, vpk, popup=False, ftp_factory=None):
        """Install a VPK: `ux0:...` path already on the Vita, or a local file (uploaded over the plugin FTP).
        Returns the title id."""
        if not vpk.startswith("ux0:"):
            if not os.path.isfile(vpk):
                raise RemoteError(f"no such file: {vpk}")
            vpk = vr_dev.upload_vpk(self.c, vpk, ftp_factory)
        res = self.c.install(vpk, out=_quiet, popup=popup)
        m = re.search(r"installed (\w{9})", res)
        return m.group(1) if m else res

    def applog(self, tid, n=50):
        """Last n lines of the app's log (first line says which source was used)."""
        return self.cmd(f"applog {tid} {int(n)}")

    def crashes(self):
        """Names of the newest psp2dmp crash dumps."""
        return [l.split()[0] for l in self.cmd("crashes").splitlines() if l.strip()]

    def crash(self, name=None):
        """Parsed summary of a crash dump (newest if no name)."""
        return self.cmd("crash" + (f" {name}" if name else ""))


def selftest(port=None, token="0123456789abcdef0123456789abcdef"):
    import tempfile
    fake = None
    if port is None:
        fake = vr.FakeVita(token)
        fake.start()
        port = fake.port
    with tempfile.TemporaryDirectory() as d:
        with VitaRemote("127.0.0.1", token, port=port, timeout=5) as v:
            assert v.ping() and v.info()["version"] == 2.0
            v.btn("cross+up", 50); v.btn("l2", 20); v.tap(10, 20); v.swipe(1, 2, 300, 2, 50); v.stick("l", 0, -100, 50)
            for bad in (lambda: v.tap(960, 0), lambda: v.stick("x", 0, 0), lambda: v.launch("abc")):
                try:
                    bad(); raise AssertionError
                except RemoteError:
                    pass
            png = os.path.join(d, "s.png")
            w, h, rgb = v.shot(png)
            assert (w, h) == (480, 272) and len(rgb) == w * h * 3 and open(png, "rb").read(4) == b"\x89PNG"
            ref = os.path.join(d, "ref.png")
            vr_screen.write_png(vr_screen.crop((w, h, rgb), (10, 20, 40, 30))[2], 40, 30, ref)
            assert v.wait_for_screen(png, 2) == 0
            r = v.find_image(ref)
            assert r["found"] and r["score"] == 0 and v.tap_image(ref)["found"] and v.wait_for_image(ref, 1)["found"]
            odd = os.path.join(d, "odd.png")
            vr_screen.write_png(vr_find._synth(40, 30, 3)[2], 40, 30, odd)
            assert not v.find_image(odd)["found"]
            try:
                v.tap_image(odd); raise AssertionError
            except RemoteError:
                pass
            f = v.fps()
            assert f["fps"] == 59.9 and f["hitches"] == 1 and v.perf()["cpu_mhz"] == 333
            assert v.launch("ABCD12345") == "ok" and v.kill() == "ok" and v.unlock().startswith("unlock")
            assert v.install("ux0:data/x.vpk") == "ABCD12345"
            assert "hello from app" in v.applog("ABCD12345") and v.crashes()[0].startswith("psp2core-")
            assert "pc=" in v.crash()
            try:
                v.cmd("nonsense"); raise AssertionError
            except RemoteError:
                pass
        assert v.c is None
    if fake:
        fake.srv.close()
    print("vita_api selftest OK: connect/ctx, cmd, btn/tap/swipe/stick, shot, wait_for_screen, find/tap/wait image, fps/perf, unlock/launch/install, applog/crash")


if __name__ == "__main__":
    selftest() if sys.argv[1:2] == ["selftest"] else print(__doc__)
