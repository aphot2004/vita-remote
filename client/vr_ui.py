#!/usr/bin/env python3
"""`vita_remote.py ui`: local web UI for Vita developers (stdlib). Binds 127.0.0.1, single user.

The token stays in this process: it comes from --token-file/$VITA_TOKEN(_FILE) or a
POSTed form field, and is never put in a URL or sent back to the browser.
Frames: the Vita `stream` is decoded here (vr_screen.Stream) and served as raw RGB
by a long-poll GET /frame?n=<last seq>; the page draws them on a canvas.
Every other Vita command goes over the same connection (the plugin takes up to 3 clients),
through a fixed whitelist of regexes; destructive ones need "confirm": true.
"""
import argparse, json, os, queue, re, socket, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vita_remote as vr
import vr_screen

TID = r"[A-Z0-9]{9}"
IP4 = r"(?:\d{1,3}\.){3}\d{1,3}"
BTN = r"(?:cross|circle|square|triangle|up|down|left|right|l|r|l2|r2|start|select|ps|none)"
HOLD = r"(?: \d{1,4})?"
# (regex, needs confirm). Full-match only, ASCII only: no raw passthrough.
WHITELIST = [(re.compile(p, re.A), c) for p, c in (
    (rf"btn {BTN}(?:\+{BTN}){{0,7}}{HOLD}", False),
    (rf"touch \d{{1,3}} \d{{1,3}}{HOLD}", False),
    (rf"mtouch(?: \d{{1,3}},\d{{1,3}}){{1,6}}{HOLD}", False),
    (rf"rtouch(?: \d{{1,3}},\d{{1,3}}){{1,4}}{HOLD}", False),
    (rf"swipe(?: \d{{1,3}}){{4}}{HOLD}", False),
    (rf"stick [lr] -?\d{{1,3}} -?\d{{1,3}}{HOLD}", False),
    (r"ping|info|fbinfo|sysinfo|storage|wifi|battery|modules|perf|istatus|nstatus|nstop|apps|crashes|killapp|uninstall status"
     r"|fps(?: \d{1,2})?|(?:threads|appmods)(?: app| [1-9]\d{0,9}| 0x[0-9a-fA-F]{1,8})?|fwreal"
     r"|ftp (?:status|off)|ftp on(?: \d{4,5})?|awake (?:on|off|auto|status)|awake grace \d{1,4}"
     r"|brightness(?: get| \d{1,3})?|log(?: \d{1,4})?", False),
    (rf"launch {TID}(?: keep)?|applog {TID}(?: \d{{1,3}})?|crash(?: psp2core-[\w.-]{{1,80}})?", False),
    (r"install ux0:(?!.*\.\.)[\w./-]{1,200}\.vpk", False),
    (rf"netping(?: {IP4})?(?: \d{{1,3}})?(?: \d{{1,5}})?|speedtest \d{{1,2}}", False),
    (rf"uninstall {TID}|clock (?:(?:cpu|gpu|bus|xbar) \d{{2,3}}|reset)|restart|reboot|shutdown", True))]
NAME = re.compile(r"[\w-]{1,40}", re.A)
BLOB = re.compile(r"(?:text|log) (\d{1,8})")


def lan_ip(ip):
    """Loopback / RFC1918 / link-local IPv4 (or 'localhost')."""
    import ipaddress
    try:
        a = ipaddress.ip_address("127.0.0.1" if ip == "localhost" else ip)
    except ValueError:
        return False
    return a.is_loopback or a.is_private or a.is_link_local


def allowed(line):
    """None if not whitelisted, else whether it needs a confirm."""
    for rx, conf in WHITELIST:
        if rx.fullmatch(line):
            return conf
    return None


def is_input(line):
    return line.split(" ", 1)[0] in vr.INPUT_CMDS and allowed(line) is False


class Session:
    """One Vita connection with a running stream; a reader thread owns the socket input."""

    def __init__(self, ip, token, port=vr.PORT, fps=15, scale=2):
        self.c = vr.Client(ip, token, port=port, timeout=10)
        try:
            self.info = self.c.ok("info")
            self.s = vr_screen.Stream(self.c, fps, scale)
        except Exception:
            self.c.close()
            raise
        self.c.s.settimeout(None)    # reader blocks; replies time out on the queue instead
        self.ip, self.cv, self.seq, self.frame = ip, threading.Condition(), 0, b""
        self.fps = self.kbps = 0.0
        self.rtt_ms = None
        self.err, self.alive = None, True
        self.replies, self.wlock = queue.Queue(), threading.Lock()
        threading.Thread(target=self.reader, daemon=True).start()

    def reader(self):
        n, t, b = 0, time.monotonic(), 0
        try:
            while self.alive:
                k, v = self.s.event()
                if k == "line":
                    m = BLOB.fullmatch(v)    # text/log replies carry a body (plugin writes it whole)
                    self.replies.put((v, self.c.readn(m.group(1)).decode("utf-8", "replace")
                                      if m else None))
                    continue
                n += 1
                if v or not self.seq:
                    with self.cv:
                        self.frame, self.seq = bytes(self.s.frame), self.seq + 1
                        self.cv.notify_all()
                now = time.monotonic()
                if now - t >= 1:
                    self.fps, self.kbps = n / (now - t), (self.s.bytes - b) / 1024 / (now - t)
                    n, t, b = 0, now, self.s.bytes
        except Exception as e:
            if self.alive:
                self.err = f"disconnected: {e}"
        finally:
            self.alive = False
            with self.cv:
                self.cv.notify_all()

    def _send(self, line):           # caller holds wlock
        while not self.replies.empty():
            self.replies.get_nowait()
        self.s.send(line)

    def cmd(self, line):
        """-> (reply line, text body or None). One command in flight; its reply is the next line."""
        with self.wlock:
            t0 = time.perf_counter()     # timed inside the lock: device round trip, not queueing behind other commands
            self._send(line)
            r = self.replies.get(timeout=40 if line.startswith("launch") else 20)
            if line == "ping":
                self.rtt_ms = round((time.perf_counter() - t0) * 1000, 1)
        if line == "info" and r[0].startswith("info"):
            self.info = r[0]
        return r

    def input(self, line):
        """Input command; l2/r2 become rear-touch corners like the CLI (vita_remote.btn_combo)."""
        av = line.split()
        if av[0] == "btn" and any(n in vr.REAR_KEYS for n in av[1].split("+")):
            hold = av[2] if len(av) > 2 else "100"
            names = av[1].split("+")
            r = self.cmd(" ".join(["rtouch"] + [vr.REAR_KEYS[n] for n in names if n in vr.REAR_KEYS] + [hold]))
            keep = "+".join(n for n in names if n not in vr.REAR_KEYS)
            if keep and not r[0].startswith("err"):
                return self.cmd(f"btn {keep} {hold}")
            time.sleep(int(hold) / 1000)
            return r
        return self.cmd(line)

    def snapshot(self):
        with self.cv:
            return self.s.w, self.s.h, self.frame

    def wait_frame(self, seq, timeout):
        with self.cv:
            self.cv.wait_for(lambda: self.seq > seq or not self.alive, timeout)
            if not self.alive:
                raise vr.RemoteError(self.err or "disconnected")
            return self.seq, (self.s.w, self.s.h, self.frame)

    def latency(self, btn, runs, timeout):
        """Command round trip (`ping`) and press -> first changed stream frame."""
        cmd_ms, pic_ms, err = [], [], None
        for _ in range(runs):
            t0 = time.perf_counter()
            self.cmd("ping")
            cmd_ms.append(round((time.perf_counter() - t0) * 1000, 1))
        for _ in range(runs):
            with self.wlock:
                seq, base = self.seq, self.snapshot()
                t0 = time.perf_counter()
                self._send(f"btn {btn} 50")
                pic = None
                while pic is None and time.perf_counter() - t0 < timeout:
                    nseq, img = self.wait_frame(seq, timeout - (time.perf_counter() - t0))
                    if nseq > seq:
                        seq = nseq
                        if vr_screen.diff(base, img)[0] > 1.0:
                            pic = time.perf_counter() - t0
                ack = self.replies.get(timeout=10)[0]
            if ack.startswith("err"):
                raise vr.RemoteError(ack)
            if pic is None:
                err = f"no picture change within {timeout:g} s (button had no visible effect?)"
                break
            pic_ms.append(round(pic * 1000))
            time.sleep(0.8)              # let the screen settle before the next press
        return {"cmd_ms": cmd_ms, "pic_ms": pic_ms, "err": err}

    def close(self):
        alive, self.alive = self.alive, False
        if alive:
            try:
                self.s.send("stream stop")
                self.s.send("quit")
            except OSError:
                pass
        try:
            self.c.s.shutdown(socket.SHUT_RDWR)   # unblocks the reader
        except OSError:
            pass
        self.c.close()


class UI:
    on_connect = None       # set by vr_launch: called with the Vita IP after a successful connect

    def __init__(self, token=None, ip=None, vita_port=vr.PORT, data_dir=None, watch_path=None, fm_dl=None, fm_local=None):
        self.token, self.ip, self.vita_port, self.sess = token, ip, vita_port, None
        self.lock = threading.Lock()
        self.dirs = {k: os.path.join(data_dir or __import__("vr_paths").data_dir(), k)
                     for k in ("macros", "refs")}
        self.rec = None                  # (name, t0, [lines]) while recording
        self.playing, self.halt = None, threading.Event()
        self.speed_port, self.speed_stop = None, None
        import vr_tf
        self.tf = vr_tf.TF(data_dir or __import__("vr_paths").data_dir())   # Tests & Files tab
        import vr_extra
        self.ex = vr_extra.Extra(data_dir)         # record / profiles / lag check / macro editor
        import vr_uix
        self.ux = vr_uix.UIX(data_dir, watch_path)  # watch toggle, find on screen (POST /uix)
        import vr_uilive
        self.lv = vr_uilive.Live()                  # crash history + symbolized frames, log streaming (POST /live)
        import vr_uidev
        self.dev = vr_uidev.Dev(self.tf.reports)    # bug report bundle (POST /dev)
        import vr_fm
        self.fm = vr_fm.FM(data_dir or __import__("vr_paths").data_dir(), fm_dl, fm_local)   # Files tab (POST /fm, /fm/dl)

    def status(self):
        st = {"have_token": bool(self.token), "ip": self.ip, "recording": self.rec and self.rec[0],
              "playing": self.playing, "speedserver": self.speed_port}
        s = self.sess
        if not s:
            return dict(st, connected=False)
        return dict(st, connected=s.alive, ip=s.ip, info=s.info, err=s.err, fps=round(s.fps, 1),
                    kbps=round(s.kbps), w=s.s.w, h=s.s.h, rtt_ms=s.rtt_ms)

    def need(self):
        s = self.sess
        if not s or not s.alive:
            raise vr.RemoteError("not connected")
        return s

    def connect(self, d):
        token = (d.get("token") or "").strip() or self.token or "open"   # "open": plugin has no token.txt
        ip = (d.get("ip") or "").strip()
        if not re.fullmatch(IP4 + r"|localhost", ip, re.A):
            raise vr.RemoteError("need a Vita IPv4 address")
        if not (d.get("token") or "").strip() and not lan_ip(ip):       # a stored token is never sent to a public host
            raise vr.RemoteError("the stored token is only used for LAN/loopback addresses")
        fps, scale = int(d.get("fps", 15)), int(d.get("scale", 2))
        if not 1 <= fps <= 30 or scale not in (1, 2, 4, 8):
            raise vr.RemoteError("fps 1-30, scale 1|2|4|8")
        with self.lock:
            self.disconnect()
            self.sess = Session(ip, token, self.vita_port, fps, scale)
            self.ip = ip
            if d.get("token"):
                self.token = token      # remembered server-side for reconnects
        if self.on_connect:
            try:
                self.on_connect(ip)     # launcher: remember the IP in config.json (never the token)
            except OSError:
                pass
        return self.status()

    def disconnect(self):
        self.halt.set()
        if self.sess:
            self.fm.close()                 # plugin FTP off while the session can still send it
            self.sess.close()
            self.sess = None

    def cmd(self, line, confirm=False):
        conf = allowed(line)
        if conf is None:
            raise PermissionError("command not allowed")
        if conf and confirm is not True:
            raise PermissionError("needs confirm")
        s = self.need()
        av = line.split()
        me = s.c.s.getsockname()[0]
        if av[0] == "speedtest":
            self.speedserver()
            line = f"speedtest {me} {self.speed_port} {av[1]}"
        elif av[0] == "netping" and (len(av) == 1 or "." not in av[1]):
            line = " ".join(["netping", me] + av[1:])
        if is_input(line):
            rec = self.rec
            if rec:
                rec[2].append(f"{time.monotonic() - rec[1]:.3f} {line}")
            r = s.input(line)
        else:
            r = s.cmd(line)
        return {"cmd": line, "reply": r[0], "text": r[1], **({"rtt_ms": s.rtt_ms} if line == "ping" else {})}

    def plugins(self, d):
        """ur0:tai/config.txt manager (vr_tools.plugins); toggles need confirm, --force is CLI-only."""
        import vr_tools
        op, name, sec = str(d.get("op", "")), str(d.get("name", "")), d.get("section")
        if op not in ("list", "enable", "disable") or (op != "list" and not re.fullmatch(r"[\w./:][\w./:-]{0,199}", name, re.A)) \
                or (sec is not None and not re.fullmatch(r"\*?\w{1,20}", str(sec), re.A)):
            raise PermissionError("op list|enable|disable, name = plugin path or file name")
        if op != "list" and d.get("confirm") is not True:
            raise PermissionError("needs confirm")
        s, log = self.need(), []
        args = [op] + ([name] if op != "list" else []) + (["--section", str(sec)] if sec else [])
        try:
            r = vr_tools.plugins(lambda l: s.cmd(l)[0], s.ip, self.token, args, log.append)
        except vr_tools.ToolError as e:
            raise vr.RemoteError(str(e))
        return {"entries": r if op == "list" else None, "log": "\n".join(log)}

    def dashboard(self, d):
        """Device card data (vr_info.gather) or the doctor run; read-only. The doctor may turn the plugin FTP
        on for a moment (restored afterwards), so it needs confirm."""
        import vr_info
        op = d.get("op")
        if op not in ("facts", "gwping", "doctor") or (op == "doctor" and d.get("confirm") is not True):
            raise PermissionError("op facts|gwping|doctor (doctor needs confirm)")
        s = self.need()

        class Shim:                       # the CLI Client API over the UI session's reply queue
            host, token = s.ip, self.token or ""

            def text(_, line):
                r, t = s.cmd(line)
                if r.startswith("err"):
                    raise vr.RemoteError(r)
                return t if t is not None else r + "\n"

            def cmd(_, line):
                return s.cmd(line)[0]

            def ok(_, line):
                r = s.cmd(line)[0]
                if r.startswith("err"):
                    raise vr.RemoteError(r)
                return r

            def job(_, line, out=None):
                _.ok(line)
                for _i in range(60):
                    time.sleep(0.5)
                    st = s.cmd("nstatus")[0]
                    if not st.startswith("run"):
                        return st
                raise vr.RemoteError("netping timeout")
        c = Shim()
        if op == "facts":                 # ping: false = no gateway netping (a few s on real Wi-Fi); the page asks gwping after
            return vr_info.gather(c, ping=d.get("ping", True) is not False)
        if op == "gwping":
            w = vr_info.parse_kv(c.text("wifi"), "wifi")
            return {"latency": vr_info.latency(c, w.get("gateway"))}
        res = vr_info.run_doctor(c, out=lambda *a, **k: None)
        return {"checks": [dict(status=a, name=b, msg=m, hint=h) for a, b, m, h in res]}

    def speedserver(self):
        if self.speed_port is None:
            ports, self.speed_stop = [], threading.Event()
            threading.Thread(target=vr.speedserver, args=(vr.SPEED_PORT, ports.append, self.speed_stop),
                             daemon=True).start()
            for _ in range(100):
                if ports:
                    break
                time.sleep(0.01)
            if not ports:
                raise vr.RemoteError(f"speedserver could not bind :{vr.SPEED_PORT}")
            self.speed_port = ports[0]
        return {"speedserver": self.speed_port}

    def path(self, kind, name, ext):
        if not NAME.fullmatch(str(name)):
            raise ValueError("name: letters, digits, _ - (max 40)")
        os.makedirs(self.dirs[kind], exist_ok=True)
        return os.path.join(self.dirs[kind], name + ext)

    def names(self, kind, ext):
        try:
            return sorted(f[:-len(ext)] for f in os.listdir(self.dirs[kind]) if f.endswith(ext))
        except FileNotFoundError:
            return []

    def macro(self, d):
        op = d.get("op")
        if op == "list":
            return {"macros": self.names("macros", ".txt")}
        if op == "start":
            p = self.path("macros", d.get("name"), ".txt")
            self.rec = (d["name"], time.monotonic(), [])
            return {"recording": d["name"], "file": p}
        if op == "stop":
            rec, self.rec = self.rec, None
            if not rec:
                raise ValueError("not recording")
            with open(self.path("macros", rec[0], ".txt"), "w", encoding="utf-8") as f:   # same format as CLI `record`
                f.write("".join(l + "\n" for l in rec[2]))
            return {"saved": rec[0], "steps": len(rec[2])}
        if op == "play":
            p, speed = self.path("macros", d.get("name"), ".txt"), float(d.get("speed", 1))
            if self.playing or not 0.1 <= speed <= 20:
                raise ValueError("already playing" if self.playing else "speed 0.1-20")
            steps = []
            with open(p, encoding="utf-8") as f:
                rows = f.readlines()
            for raw in rows:
                t, _, line = raw.strip().partition(" ")
                if line:
                    if not is_input(line):              # files can be edited: same whitelist
                        raise PermissionError(f"macro line not allowed: {line[:60]}")
                    steps.append((float(t) / speed, line))
            s = self.need()
            self.halt.clear()
            self.playing = d["name"]
            threading.Thread(target=self.play, args=(s, steps), daemon=True).start()
            return {"playing": d["name"], "steps": len(steps)}
        if op == "halt":
            self.halt.set()
            return {"halted": True}
        raise ValueError("op: list|start|stop|play|halt")

    def play(self, s, steps):
        t0 = time.monotonic()
        try:
            for t, line in steps:
                if self.halt.wait(max(0, t - (time.monotonic() - t0))):
                    break
                s.input(line)
        except Exception:
            pass
        finally:
            self.playing = None

    def ref(self, d):
        op = d.get("op")
        if op == "list":
            return {"refs": self.names("refs", ".ppm")}
        p = self.path("refs", d.get("name"), ".ppm")
        s = self.need()
        if op == "set":
            w, h, raw = s.snapshot()
            with open(p, "wb") as f:
                f.write(b"P6\n%d %d\n255\n" % (w, h) + raw)
            return {"saved": d["name"], "w": w, "h": h}
        region = vr_screen.parse_region(d["region"]) if d.get("region") else None
        ref = vr_screen.crop(vr_screen.read_image(p), region)
        if op == "diff":
            m, pct = vr_screen.diff(vr_screen.crop(s.snapshot(), region), ref)
            return {"mean_abs": round(m, 2), "pct_changed": round(pct, 2)}
        if op == "wait":
            timeout, thr = min(float(d.get("timeout", 10)), 120), float(d.get("threshold", 4))
            if not timeout >= 0:                          # NaN made the deadline never pass (busy loop)
                raise ValueError("timeout 0-120")
            end, seq, best = time.monotonic() + timeout, -1, None
            while True:
                seq, img = s.wait_frame(seq, max(0, end - time.monotonic()))
                m = vr_screen.diff(vr_screen.crop(img, region), ref)[0]
                best = m if best is None else min(best, m)
                if m <= thr:
                    return {"matched": True, "mean_abs": round(m, 2)}
                if time.monotonic() >= end:
                    return {"matched": False, "best": round(best, 2)}
        raise ValueError("op: list|set|diff|wait")


class Handler(BaseHTTPRequestHandler):
    ui = None

    def log_message(self, *a):
        pass

    def reply(self, code, body=b"", ctype="application/json", headers=()):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in headers:
            self.send_header(k, v)
        try:
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):    # page reloaded mid long-poll: not an error worth a traceback
            self.close_connection = True

    def host_ok(self):           # blocks DNS rebinding and cross-site POSTs: only our loopback origin
        port = self.server.server_address[1]
        hosts = (f"127.0.0.1:{port}", f"localhost:{port}")
        origin = self.headers.get("Origin")
        if self.headers.get("Host") in hosts and (origin is None or origin in [f"http://{h}" for h in hosts]):
            return True
        self.reply(403, {"err": "bad host/origin"})
        return False

    def do_GET(self):
        if not self.host_ok():
            return
        ui, path = self.ui, self.path.split("?")[0]
        if path == "/":
            return self.reply(200, PAGE.encode(), "text/html; charset=utf-8",
                              (("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; "
                                "script-src 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"),))
        if path == "/status":
            return self.reply(200, ui.status())
        if path.startswith("/report/"):                      # test reports (vr_tf), readable while disconnected
            r = ui.tf.report(path)
            return self.reply(200, *r) if r else self.reply(404, {"err": "not found"})
        if path.startswith("/rec/"):                         # recordings (vr_extra), readable while disconnected
            r = ui.ex.file(path)
            return self.reply(200, *r) if r else self.reply(404, {"err": "not found"})
        s = ui.sess
        if not s:
            return self.reply(409, {"err": "not connected"})
        if path == "/frame":
            m = re.search(r"n=(\d+)", self.path)
            last = int(m.group(1)) if m else 0
            with s.cv:
                s.cv.wait_for(lambda: s.seq > last or not s.alive, timeout=2)
                seq, frame = s.seq, s.frame
            if not s.alive:
                return self.reply(409, {"err": s.err or "disconnected"})
            if seq <= last:
                return self.reply(204)
            return self.reply(200, frame, "application/octet-stream",
                              (("X-W", str(s.s.w)), ("X-H", str(s.s.h)), ("X-Seq", str(seq))))
        if path == "/shot.png":
            import tempfile
            w, h, frame = s.snapshot()
            with tempfile.TemporaryDirectory() as d:
                p = os.path.join(d, "s.png")
                vr_screen.write_png(frame, w, h, p)
                data = open(p, "rb").read()
            return self.reply(200, data, "image/png", (("Content-Disposition",
                              f'attachment; filename="vita-{time.strftime("%Y%m%d-%H%M%S")}.png"'),))
        self.reply(404, {"err": "not found"})

    def do_POST(self):
        if not self.host_ok():
            return
        if self.headers.get("Content-Type") != "application/json":   # forces a CORS preflight
            return self.reply(415, {"err": "json only"})
        try:
            n = max(0, int(self.headers.get("Content-Length") or 0))    # negative would make read() wait for EOF
        except ValueError:
            return self.reply(400, {"err": "bad Content-Length"})
        ui = self.ui
        try:
            d = json.loads(self.rfile.read(min(n, 2 << 20 if self.path == "/fm" else 65536 if self.path in ("/extra", "/dev") else 4096)) or b"{}")
            if not isinstance(d, dict):
                raise ValueError("json object expected")
            if self.path == "/connect":
                return self.reply(200, ui.connect(d))
            if self.path == "/disconnect":
                with ui.lock:
                    ui.disconnect()
                return self.reply(200, ui.status())
            if self.path == "/cmd":
                return self.reply(200, ui.cmd(str(d.get("cmd", "")), d.get("confirm")))
            if self.path == "/latency":
                btn, runs = str(d.get("btn", "")), int(d.get("runs", 3))
                if not re.fullmatch(BTN, btn, re.A) or btn in ("l2", "r2", "none") or not 1 <= runs <= 20:
                    raise PermissionError("btn: a real button name; runs 1-20")
                return self.reply(200, ui.need().latency(btn, runs, min(float(d.get("timeout", 5)), 10)))
            if self.path == "/macro":
                return self.reply(200, ui.macro(d))
            if self.path == "/ref":
                return self.reply(200, ui.ref(d))
            if self.path == "/speedserver":
                return self.reply(200, ui.speedserver())
            if self.path == "/plugins":
                return self.reply(200, ui.plugins(d))
            if self.path == "/tf":
                return self.reply(200, ui.tf.handle(ui, d))
            if self.path == "/dash":
                return self.reply(200, ui.dashboard(d))
            if self.path == "/extra":
                return self.reply(200, ui.ex.handle(ui, d))
            if self.path == "/uix":
                return self.reply(200, ui.ux.handle(ui, d))
            if self.path == "/live":
                return self.reply(200, ui.lv.handle(ui, d))
            if self.path == "/dev":
                return self.reply(200, ui.dev.handle(ui, d))
            if self.path == "/fm":
                return self.reply(200, ui.fm.handle(ui, d))
            if self.path == "/fm/dl":
                return ui.fm.download(ui, self, d)
            self.reply(404, {"err": "not found"})
        except PermissionError as e:
            self.reply(400, {"err": str(e)})
        except (vr.RemoteError, vr_screen.ScreenError, OSError, ValueError, KeyError, TypeError, queue.Empty) as e:
            self.reply(502, {"err": str(e) or type(e).__name__})


class _Server(ThreadingHTTPServer):
    def server_bind(self):
        # skip HTTPServer's socket.getfqdn(): reverse DNS stalled startup ~35 s in the packaged macOS app
        import socketserver
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


def serve(port=8080, token=None, ip=None, vita_port=vr.PORT, ready=None, data_dir=None, watch_path=None, fm_dl=None, fm_local=None):
    ui = UI(token, ip, vita_port, data_dir, watch_path, fm_dl, fm_local)
    h = type("H", (Handler,), {"ui": ui})
    httpd = _Server(("127.0.0.1", port), h)
    httpd.daemon_threads = True
    if ready:
        ready(httpd, ui)
        return
    print(f"vita-remote UI on http://127.0.0.1:{httpd.server_address[1]}/  (Ctrl-C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        ui.ux.watch.halt()
        ui.disconnect()
        ui.fm.close()


def main(argv):
    ap = argparse.ArgumentParser(prog="vita_remote.py ui")
    ap.add_argument("--port", type=int, default=8080, help="local UI port (default 8080)")
    ap.add_argument("--ip", default=os.environ.get("VITA_IP"), help="prefill Vita IP")
    ap.add_argument("--token-file", default=os.environ.get("VITA_TOKEN_FILE"))
    ap.add_argument("--vita-port", type=int, default=vr.PORT)
    ap.add_argument("--data-dir", help="macros/ and refs/ (default ~/.vita-remote, %%APPDATA%%\\vita-remote on Windows)")
    ap.add_argument("--symbols-dir", help="folder with the app's .elf files (or one .elf): symbolizes crashes in the Crashes tab; set here only, never from the browser (also $VITA_SYMBOLS)")
    ap.add_argument("--fm-download-dir", help="Files tab: 'Save to Mac dir' target (set here only, never from the browser)")
    ap.add_argument("--fm-local-dir", help="Files tab: local folder for 'Diff with local' (set here only, never from the browser)")
    ap.add_argument("--watch-dir", help="enable the Watch toggle: a .vpk or a folder containing one (set here only, never from the browser)")
    a = ap.parse_args(argv)
    if a.symbols_dir:
        import vr_crash
        vr_crash.SYMBOLS = os.path.abspath(a.symbols_dir)
    token = os.environ.get("VITA_TOKEN", "").strip() or None
    if a.token_file:
        with open(a.token_file, encoding="utf-8-sig") as f:
            token = f.read().strip()
    serve(a.port, token, a.ip, a.vita_port, data_dir=a.data_dir, watch_path=a.watch_dir,
          fm_dl=a.fm_download_dir and os.path.abspath(a.fm_download_dir), fm_local=a.fm_local_dir and os.path.abspath(a.fm_local_dir))


def selftest(fake_port, token):
    import tempfile, urllib.request, urllib.error
    box, tmp = [], tempfile.TemporaryDirectory()
    serve(0, None, None, fake_port, ready=lambda h, u: box.append((h, u)), data_dir=tmp.name)
    httpd, ui = box[0]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def req(path, body=None, host=None, origin=None):
        r = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(),
                                   {"Content-Type": "application/json"})
        if host:
            r.add_header("Host", host)
        if origin:
            r.add_header("Origin", origin)
        try:
            with urllib.request.urlopen(r, timeout=15) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def ok(path, body):
        code, b, _ = req(path, body)
        assert code == 200, (path, body, code, b)
        return json.loads(b)

    cmd = lambda c, **k: ok("/cmd", dict(cmd=c, **k))
    assert b"<canvas" in req("/")[1]
    assert req("/", host="evil.example:80")[0] == 403
    assert req("/connect", {"ip": "127.0.0.1"})[0] == 502            # no token anywhere
    ui.token = "t" * 32                                               # stored token (from --token-file)
    assert req("/connect", {"ip": "8.8.8.8"})[0] == 502 and ui.sess is None   # never sent to a public IP
    assert lan_ip("192.168.1.5") and lan_ip("127.0.0.1") and lan_ip("localhost") and lan_ip("169.254.1.1")
    assert not lan_ip("8.8.8.8") and not lan_ip("999.1.1.1") and not lan_ip("1.2.3.4")
    ui.token = None
    assert req("/cmd", {"cmd": "info"}, origin="http://evil.example")[0] == 403
    st = ok("/connect", {"ip": "127.0.0.1", "token": token, "fps": 30, "scale": 8})
    assert st["connected"] and "battery=80" in st["info"] and token not in json.dumps(st)
    code, frame, hd = req("/frame?n=0")
    w, h = int(hd["X-W"]), int(hd["X-H"])
    assert code == 200 and len(frame) == w * h * 3 and frame == FAKE_FRAME(w, h), (code, len(frame))
    for c in ("btn cross", "btn up 200", "btn l2+cross 50", "touch 480 272", "swipe 100 400 800 400 300",
              "mtouch 10,20 300,400 200", "rtouch 60,60 100", "stick l 0 -127 200", "info", "perf",
              "fbinfo", "launch ABCD12345", "launch ABCD12345 keep", "killapp", "ftp on", "ftp status",
              "ftp off", "awake auto", "awake grace 600", "brightness 40", "brightness get",
              "install ux0:data/my_game.vpk", "istatus", "uninstall status", "nstop", "fps", "fps 2",
              "threads", "threads app", "threads 0x40010003", "threads 123"):
        assert not cmd(c)["reply"].startswith("err"), c
    assert cmd("apps")["text"].startswith("ABCD12345 Test Game running")
    assert cmd("applog ABCD12345 100")["text"].startswith("source:")
    assert "psp2core-" in cmd("crashes")["text"]
    assert "pc=" in cmd("crash psp2core-2026-11-26-10-00-00-ABCD12345.psp2dmp")["text"]
    assert "kernel line" in cmd("log 50")["text"]
    assert cmd("threads")["text"].startswith("threads pid=") and cmd("fps")["reply"].startswith("fps ")
    assert cmd("netping")["cmd"] == "netping 127.0.0.1" and cmd("nstatus")["reply"]
    assert cmd("speedtest 1")["cmd"] == f"speedtest 127.0.0.1 {ui.speed_port} 1"
    assert ok("/speedserver", {})["speedserver"] == ui.speed_port
    for c in ("uninstall ABCD12345", "reboot", "shutdown", "restart", "clock cpu 333", "clock reset"):
        assert req("/cmd", {"cmd": c})[0] == 400, c                # destructive: confirm required
        assert req("/cmd", {"cmd": c, "confirm": "yes"})[0] == 400, c
        assert cmd(c, confirm=True)["reply"].startswith("ok"), c
    for c in ("install ux0:../x.vpk", "install ur0:x.vpk", "btn cross\nreboot", "launch abcd12345",
              "btn cross; reboot", "applog ABCD12345 9999", "ftp on 21 unsafe", "touch 1 2 3 4",
              "crash ../../etc", "stream stop", "quit", "auth x", "shot", "clock cpu 9999",
              "netping 1.2.3.4 5 80 9", "fps 100", "fps -1", "threads 0", "threads 0x", "threads x y",
              "btn crоss"):                   # last one: Cyrillic o
        assert req("/cmd", {"cmd": c, "confirm": True})[0] == 400, c
    # macros: record UI input, replay it, files in data_dir use the CLI format
    ok("/macro", {"op": "start", "name": "m1"})
    cmd("btn cross")
    cmd("info")                                                         # not an input command
    cmd("swipe 1 2 3 4")
    assert ok("/macro", {"op": "stop"})["steps"] == 2
    assert ok("/macro", {"op": "list"})["macros"] == ["m1"]
    assert ok("/macro", {"op": "play", "name": "m1", "speed": 20})["steps"] == 2
    for _ in range(50):
        if not json.loads(req("/status")[1])["playing"]:
            break
        time.sleep(0.05)
    assert req("/macro", {"op": "start", "name": "../x"})[0] == 502
    with open(os.path.join(tmp.name, "macros", "bad.txt"), "w") as f:
        f.write("0.1 reboot\n")
    assert req("/macro", {"op": "play", "name": "bad"})[0] == 400
    # reference screens + latency probe (fake picture never changes -> clean error)
    assert ok("/ref", {"op": "set", "name": "home"})["w"] == w
    assert ok("/ref", {"op": "diff", "name": "home"})["mean_abs"] == 0
    assert ok("/ref", {"op": "wait", "name": "home", "timeout": 1, "region": "0,0,10,10"})["matched"]
    assert ok("/ref", {"op": "list"})["refs"] == ["home"]
    assert req("/ref", {"op": "wait", "name": "home", "timeout": float("nan"), "threshold": -1})[0] == 502   # NaN: was a busy loop
    assert req("/connect", {"ip": "127.0.0.1", "fps": [1]})[0] == 502                                      # TypeError: was a dropped socket
    lat = ok("/latency", {"btn": "cross", "runs": 1, "timeout": 0.3})
    assert len(lat["cmd_ms"]) == 1 and lat["err"], lat
    assert req("/latency", {"btn": "reboot"})[0] == 400
    for b in ({"op": "disable", "name": "fps"}, {"op": "disable", "name": "fps", "confirm": "yes"},
              {"op": "rm", "name": "fps", "confirm": True}, {"op": "enable", "name": "a b", "confirm": True},
              {"op": "list", "section": "x;y"}, {"op": "disable", "name": "--backup-dir", "section": "fps", "confirm": True},
              {"op": "disable", "name": "--force", "confirm": True}):
        assert req("/plugins", b)[0] == 400, b
    for b in ({"op": "x"}, {"op": "doctor"}, {"op": "doctor", "confirm": "yes"}, {}):
        assert req("/dash", b)[0] == 400, b                      # unknown op / doctor without confirm
    j = ok("/dash", {"op": "facts"})
    assert j["sysinfo"]["fw_user"] == "3.73" and j["storage"]["devs"][0]["dev"] == "ux0:" and j["modules"] == ["SceShell", "plusvita_remote"]
    assert "serial" not in json.dumps(j) and j["wifi"]["gateway"] == "127.0.0.1"
    dj = ok("/dash", {"op": "doctor", "confirm": True})
    assert {c["name"] for c in dj["checks"]} >= {"reachable + auth", "wifi", "storage ux0:", "ftp"} and dj["checks"][0]["status"] == "PASS", dj
    assert all(allowed(c) is False for c in ("sysinfo", "storage", "wifi", "battery", "modules"))
    assert allowed("sysinfo x") is None and allowed("wifi; restart") is None
    assert req("/plugins", {"op": "list"})[0] == 502            # FakeVita has no FTP: clean error
    assert req("/shot.png")[1][:8] == b"\x89PNG\r\n\x1a\n"
    import vr_tf
    vr_tf.ui_selftest(req, ok, ui)                              # Tests & Files tab
    import vr_extra
    vr_extra.ui_selftest(req, ok, ui)                           # record, profiles, lag check, macro editor, logs UI
    import vr_uix
    print("vr_uix:", vr_uix.ui_selftest(req, ok, ui))                # watch toggle, find on screen, gamepad/screen-tool markup
    import vr_uilive
    vr_uilive.ui_selftest(req, ok, ui)                               # crash history + symbolized frames, log streaming
    import vr_uidev
    print("vr_uidev:", vr_uidev.ui_selftest(req, ok, ui))           # live graphs, threads, app grid, notes/report, dash split
    import vr_fm
    print("vr_fm:", vr_fm.ui_selftest(req, ok, ui))                   # Files tab over tools/fake_ftpd.py
    time.sleep(1.1)
    st = json.loads(req("/status")[1])
    assert st["fps"] > 0 and st["kbps"] >= 0 and token not in json.dumps(st), st
    assert json.loads(req("/disconnect", {})[1])["connected"] is False
    assert req("/frame?n=0")[0] == 409
    assert req("/cmd", {"cmd": "info"})[0] == 502
    httpd.shutdown()
    httpd.server_close()
    if ui.speed_stop:
        ui.speed_stop.set()
    tmp.cleanup()


def FAKE_FRAME(w, h):          # what FakeVita streams (shared with vita_remote.FakeVita)
    return bytes((i * 7) & 255 for i in range(w * h * 3))


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="dark light"><title>Vita Remote</title>
<script>try{var t=localStorage.getItem('theme');if(t=='light'||t=='dark')document.documentElement.dataset.theme=t}catch(e){}</script>
<style>
:root{--bg:#0e1013;--surf:#161920;--surf2:#1d212a;--bd:#2a2f3a;--bd2:#3a4150;--fg:#e8eaef;--mute:#9aa1b0;--acc:#6aa8ff;--acc-fg:#07101f;--bad:#ff7b7b;--good:#52d68a;--warn:#f2b84b;
 --code:#0b0d11;--key:#232834;--key-h:#2d3442;--shadow:0 6px 24px #0008;--r:10px;color-scheme:dark;
 --sans:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
@media (prefers-color-scheme:light){:root:not([data-theme=dark]){--bg:#f4f5f8;--surf:#fff;--surf2:#f0f2f6;--bd:#dde0e7;--bd2:#c3c8d3;--fg:#14171c;--mute:#586070;--acc:#1d58d6;--acc-fg:#fff;--bad:#b3261e;--good:#17743a;--warn:#8a5a00;--code:#f6f7fa;--key:#eef0f5;--key-h:#e2e6ee;--shadow:0 6px 24px #1a233a22;color-scheme:light}}
:root[data-theme=light]{--bg:#f4f5f8;--surf:#fff;--surf2:#f0f2f6;--bd:#dde0e7;--bd2:#c3c8d3;--fg:#14171c;--mute:#586070;--acc:#1d58d6;--acc-fg:#fff;--bad:#b3261e;--good:#17743a;--warn:#8a5a00;--code:#f6f7fa;--key:#eef0f5;--key-h:#e2e6ee;--shadow:0 6px 24px #1a233a22;color-scheme:light}
:root{--card:var(--surf)}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 var(--sans);-webkit-font-smoothing:antialiased}
a{color:var(--acc)}code,.mono{font-family:var(--mono);font-size:.92em}.mono{font-variant-numeric:tabular-nums}
h1{font-size:15px;margin:0;font-weight:650;letter-spacing:.01em}h2{font-size:12px;margin:0 0 10px;color:var(--mute);text-transform:uppercase;letter-spacing:.07em;font-weight:600}
:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
.top{display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center;padding:10px 16px;background:var(--surf);border-bottom:1px solid var(--bd)}
.brand{display:flex;align-items:center;gap:8px}.brand svg{color:var(--acc)}
.sp{flex:1}
#pill{display:inline-flex;align-items:center;gap:7px;padding:3px 11px 3px 9px;border:1px solid var(--bd2);border-radius:999px;font-size:12.5px;font-weight:550;background:var(--surf2);white-space:nowrap}
#pill i{width:8px;height:8px;border-radius:50%;background:var(--mute)}
#pill.ok i{background:var(--good);box-shadow:0 0 0 3px color-mix(in srgb,var(--good) 25%,transparent)}#pill.rec i{background:var(--warn);animation:pulse 1.2s ease-in-out infinite}#pill.off i{background:var(--bad)}
@keyframes pulse{50%{opacity:.3}}
#f{display:flex;flex-wrap:wrap;gap:8px;align-items:end;width:100%}
#st{width:100%;color:var(--mute);font-size:12.5px;font-variant-numeric:tabular-nums;display:flex;flex-wrap:wrap;gap:2px 14px}#st b{color:var(--fg);font-weight:600}
#crashban{width:100%;display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:7px 12px;border:1px solid var(--bad);border-radius:8px;color:var(--bad);background:color-mix(in srgb,var(--bad) 10%,transparent)}#crashban[hidden]{display:none}
main{display:grid;grid-template-columns:minmax(0,1fr);gap:16px;padding:16px;max-width:1560px;margin:0 auto;align-items:start}
@media (min-width:1000px){main{grid-template-columns:minmax(420px,5fr) minmax(0,6fr)}.stagecol{position:sticky;top:12px}}
.card{background:var(--surf);border:1px solid var(--bd);border-radius:var(--r);padding:14px;margin-bottom:14px}.stagecol .card{margin-bottom:0}
form,.row{display:flex;flex-wrap:wrap;gap:8px;align-items:end}
label{display:flex;flex-direction:column;font-size:12px;color:var(--mute);gap:3px}label.ck{flex-direction:row;align-items:center;gap:6px;min-height:32px;color:var(--fg)}
input,select,button{font:inherit;min-height:32px;padding:4px 10px;border:1px solid var(--bd2);border-radius:7px;background:var(--surf2);color:var(--fg)}
input::placeholder{color:var(--mute);opacity:.75}input[type=number]{width:80px;font-variant-numeric:tabular-nums}input[type=checkbox]{min-height:0;width:16px;height:16px;accent-color:var(--acc)}
button{cursor:pointer;transition:background .12s,border-color .12s,transform .06s}button:hover{border-color:var(--acc)}button:active{transform:translateY(1px)}button:disabled{opacity:.5;cursor:default}
button.p{background:var(--acc);color:var(--acc-fg);border-color:var(--acc);font-weight:600}button.p:hover{filter:brightness(1.08)}
button.d{color:var(--bad);border-color:color-mix(in srgb,var(--bad) 55%,var(--bd2));background:transparent}button.d:hover{background:color-mix(in srgb,var(--bad) 12%,transparent);border-color:var(--bad)}
button.g{background:transparent;border-color:transparent;color:var(--mute);padding:4px 8px}button.g:hover{color:var(--fg);border-color:var(--bd2)}button.g[aria-pressed=true]{color:var(--acc);border-color:var(--bd2)}
.sbar{margin:4px 0 10px}.sbh{display:flex;flex-wrap:wrap;justify-content:space-between;gap:2px 10px;font-size:12.5px;color:var(--mute);font-variant-numeric:tabular-nums}.sbh b{color:var(--fg)}
.sbb{height:12px;margin-top:5px;border-radius:6px;background:var(--surf2);border:1px solid var(--bd);overflow:hidden}.sbb i{display:block;height:100%;background:var(--acc)}.sbb i.wn{background:var(--warn)}.sbb i.bad{background:var(--bad)}
progress{width:140px;height:8px;accent-color:var(--acc);vertical-align:middle}
.stage{position:relative;background:#000;border-radius:8px;overflow:hidden;display:flex;justify-content:center;align-items:center;min-height:120px;border:1px solid var(--bd)}
#screen{display:block;width:100%;height:auto;image-rendering:pixelated;image-rendering:crisp-edges;touch-action:none;cursor:crosshair;background:#000}
.stage:fullscreen{border:0;border-radius:0}.stage:fullscreen #screen{width:auto}
#hud{position:absolute;left:8px;top:8px;display:flex;gap:10px;padding:3px 9px;border-radius:6px;background:#000a;color:#e8eaef;font:600 12px var(--mono);font-variant-numeric:tabular-nums;pointer-events:none}#hud[hidden]{display:none}
#idle{position:absolute;inset:0;display:grid;place-content:center;gap:6px;text-align:center;padding:16px;background:#0009;color:#e8eaef;backdrop-filter:blur(3px)}#idle[hidden]{display:none}
#idle b{font-size:15px}#idle span{color:#b4bac6;font-size:12.5px}
.spin{width:22px;height:22px;margin:0 auto 4px;border:3px solid #fff4;border-top-color:#fff;border-radius:50%;animation:rot .8s linear infinite}@keyframes rot{to{transform:rotate(360deg)}}
.tools{display:flex;flex-wrap:wrap;gap:4px;align-items:center;margin-top:8px}.tools .sp{min-width:8px}.abtn{display:inline-flex;align-items:center;min-height:32px;padding:4px 8px;border-radius:7px;color:var(--mute);text-decoration:none;border:1px solid transparent}.abtn:hover{color:var(--fg);border-color:var(--bd2)}
.bar{display:flex;flex-wrap:wrap;justify-content:space-between;gap:4px 10px;margin-top:6px;color:var(--mute);font-size:12.5px;font-variant-numeric:tabular-nums}
#last{font-family:var(--mono);font-size:12px;word-break:break-all;min-height:1.4em}.bad{color:var(--bad)!important}.good{color:var(--good)!important}
.ctl{display:grid;grid-template-columns:auto 1fr auto;gap:6px 10px;align-items:center;margin-top:12px;padding:12px;border:1px solid var(--bd);border-radius:14px;background:var(--surf2)}
.ctl .sh{grid-column:1/-1;display:flex;justify-content:space-between;gap:8px}.sh div{display:flex;gap:6px}
.pill-b{min-width:54px;border-radius:999px;font-weight:600;background:var(--key)}.pill-b.on,button.on{background:var(--acc);color:var(--acc-fg);border-color:var(--acc)}
.mid{display:flex;flex-direction:column;gap:6px;align-items:center}.mid button{min-width:68px;font-size:12px;border-radius:999px;background:var(--key)}
.ctl svg{width:116px;height:116px;display:block;overflow:visible}
.k{fill:var(--key);stroke:var(--bd2);stroke-width:1.5;cursor:pointer;transition:fill .08s}.k:hover{fill:var(--key-h);stroke:var(--acc)}.k.on{fill:var(--acc);stroke:var(--acc)}
.k:focus-visible{outline:2px solid var(--acc);outline-offset:2px}.gl{font:600 17px var(--sans);text-anchor:middle;dominant-baseline:central;pointer-events:none;fill:var(--mute)}
.gl.t{fill:#3fbf8f}.gl.c{fill:#ef6b6b}.gl.x{fill:#6aa8ff}.gl.s{fill:#e48ac4}.ar{fill:var(--mute);pointer-events:none}
.kbd{display:inline-block;min-width:22px;padding:1px 6px;border:1px solid var(--bd2);border-bottom-width:2px;border-radius:5px;background:var(--surf2);font:600 11.5px var(--mono);text-align:center}
.hint{color:var(--mute);font-size:12px;margin:8px 0 0}.hint code{font-size:11px}
[role=tablist]{position:sticky;top:6px;z-index:10;display:flex;gap:4px;overflow-x:auto;scrollbar-width:thin;padding:6px;margin:0 0 14px;background:var(--surf);border:1px solid var(--bd);border-radius:var(--r)}
@media (min-width:1000px){[role=tablist]{position:static}}
[role=tab]{flex:none;border:0;border-radius:7px;background:none;padding:6px 12px;color:var(--mute);font-weight:550;white-space:nowrap}
[role=tab]:hover{color:var(--fg);background:var(--surf2)}[role=tab][aria-selected=true]{color:var(--acc-fg);background:var(--acc)}
.panel{animation:fade .18s ease-out}@keyframes fade{from{opacity:0;transform:translateY(3px)}}
pre{background:var(--code);border:1px solid var(--bd);border-radius:8px;padding:10px;margin:10px 0 0;max-height:420px;overflow:auto;font:12px/1.5 var(--mono);white-space:pre-wrap;word-break:break-word;font-variant-numeric:tabular-nums}pre:empty{display:none}
table{border-collapse:collapse;width:100%;margin-top:8px}td,th{text-align:left;padding:6px 8px;border-bottom:1px solid var(--bd);vertical-align:middle;font-variant-numeric:tabular-nums}
th{font-size:11.5px;color:var(--mute);font-weight:600;text-transform:uppercase;letter-spacing:.05em}tr:last-child td{border-bottom:0}
td:last-child{text-align:right;white-space:nowrap}td button{padding:2px 8px;min-height:26px;font-size:12px;margin-left:3px}
dl{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:8px;margin:8px 0 0}dl div{border:1px solid var(--bd);border-radius:8px;padding:8px 10px;background:var(--surf2)}
dt{font-size:11.5px;color:var(--mute)}dd{margin:2px 0 0;font-size:16px;font-weight:600;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
[data-empty]:empty::before{content:attr(data-empty);display:block;grid-column:1/-1;padding:12px;border:1px dashed var(--bd2);border-radius:8px;color:var(--mute);font-size:12.5px;text-align:center}
tbody[data-empty]:empty::before{border:0;padding:14px 0;text-align:left}
.skel{height:52px;border-radius:8px;background:linear-gradient(90deg,var(--surf2) 25%,var(--bd) 50%,var(--surf2) 75%);background-size:200% 100%;animation:sh 1.2s linear infinite}@keyframes sh{to{background-position:-200% 0}}
.stick,.rear{position:relative;background:var(--code);border:1px solid var(--bd);touch-action:none;cursor:grab}
.stick{width:120px;height:120px;border-radius:50%}.stick i{position:absolute;width:30px;height:30px;border-radius:50%;background:var(--acc);left:45px;top:45px;pointer-events:none}
.rear{width:100%;aspect-ratio:960/444;border-radius:10px;cursor:crosshair;display:grid;place-items:center;color:var(--mute);font-size:12px}
#toasts{position:fixed;right:16px;bottom:16px;z-index:50;display:flex;flex-direction:column;gap:8px;align-items:flex-end;pointer-events:none}
.toast{max-width:min(420px,calc(100vw - 32px));padding:9px 13px;border-radius:9px;background:var(--surf2);border:1px solid var(--bd2);box-shadow:var(--shadow);font-size:13px;word-break:break-word;animation:fade .18s ease-out}
.toast.bad{border-color:var(--bad);color:var(--fg)!important}.toast.bad::before{content:"! ";color:var(--bad);font-weight:700}.toast.ok::before{content:"\2713  ";color:var(--good);font-weight:700}
dialog{border:1px solid var(--bd2);border-radius:14px;background:var(--surf);color:var(--fg);padding:20px;max-width:min(560px,calc(100vw - 24px));box-shadow:var(--shadow)}dialog::backdrop{background:#0009}
dialog td{white-space:normal!important;text-align:left!important}dialog table td:first-child{white-space:nowrap!important}
@media (max-width:640px){body{font-size:15px}main{padding:10px;gap:10px}.top{padding:8px 10px}input,select,button{min-height:40px}td button{min-height:32px}
 #f label{flex:1 1 40%}#f label input,#f label select{width:100%}.ctl svg{width:92px;height:92px}.ctl{padding:8px;gap:6px}.mid button{min-width:56px}#toasts{left:10px;right:10px;align-items:stretch}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:.001ms!important;animation-iteration-count:1!important;transition-duration:.001ms!important}}
</style></head><body>
<header class="top"><div class="brand"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="6" width="20" height="12" rx="4"/><path d="M7 10v4M5 12h4"/><circle cx="16" cy="11" r=".6"/><circle cx="18" cy="13" r=".6"/></svg><h1>Vita Remote</h1></div>
<span id="pill" class="off" role="status"><i></i><span id="pilltx">Not connected</span></span><span class="sp"></span>
<button type="button" class="g" id="helpb" aria-label="Keyboard shortcuts">Shortcuts <span class="kbd">?</span></button>
<button type="button" class="g" id="themeb" aria-label="Toggle light/dark theme">Theme</button>
<form id="f">
<label>Vita IP<input id="ip" required placeholder="192.168.1.50" inputmode="decimal" size="13" autocomplete="off"></label>
<label>Token <span id="th"></span><input id="tok" type="password" autocomplete="off" size="14"></label>
<label>FPS<input id="fps" type="number" min="1" max="30" value="15"></label>
<label>Stream size<select id="scale"><option value="1">480x272</option><option value="2" selected>240x136</option><option value="4">120x68</option><option value="8">60x34</option></select></label>
<button class="p" id="go">Connect</button><button type="button" id="dc">Disconnect</button>
</form><div id="st">Not connected</div><div id="crashban" role="alert" hidden></div></header>
<main><section class="stagecol"><div class="card">
<div class="stage" id="stage"><canvas id="screen" width="480" height="272" tabindex="0" aria-label="Vita screen: click = touch, drag = swipe, shift-click = queue multi-touch point"></canvas>
<div id="hud" aria-hidden="true"><span id="hf">-- fps</span><span id="hk">-- KB/s</span><span id="hl" title="Vita command round trip (ping), timed on the server without queueing">RTT -- ms</span></div>
<div id="idle"><div><div class="spin" hidden id="spin"></div><b id="idt">Not connected</b><br><span id="ids">Enter the Vita IP above (token only if you set one), then press Connect.</span></div></div></div>
<div class="tools"><button type="button" class="g" id="fsb">Fullscreen</button><button type="button" class="g" id="intb" aria-pressed="true" title="Whole-number scaling keeps pixels crisp">Integer scale</button>
<button type="button" class="g" id="hudb" aria-pressed="true">HUD</button><span class="sp"></span><button type="button" class="g" id="cpb">Copy</button><a id="save" class="abtn" href="/shot.png" download="vita.png">Save PNG</a></div>
<div class="bar"><span id="rate">-- fps · -- KB/s</span><span id="last" aria-live="polite"></span></div>
<div class="ctl" id="pad">
 <div class="sh"><div><button class="pill-b" data-b="l2">L2</button><button class="pill-b" data-b="l">L</button></div><div><button class="pill-b" data-b="r">R</button><button class="pill-b" data-b="r2">R2</button></div></div>
 <svg viewBox="0 0 120 120" aria-label="D-pad"><g class="dp">
  <path class="k" data-b="up" role="button" tabindex="0" aria-label="up" d="M42 2h36a4 4 0 014 4v32H38V6a4 4 0 014-4z"><title>Up (arrow key)</title></path>
  <path class="k" data-b="down" role="button" tabindex="0" aria-label="down" d="M38 82h44v32a4 4 0 01-4 4H42a4 4 0 01-4-4z"><title>Down (arrow key)</title></path>
  <path class="k" data-b="left" role="button" tabindex="0" aria-label="left" d="M6 38h32v44H6a4 4 0 01-4-4V42a4 4 0 014-4z"><title>Left (arrow key)</title></path>
  <path class="k" data-b="right" role="button" tabindex="0" aria-label="right" d="M82 38h32a4 4 0 014 4v36a4 4 0 01-4 4H82z"><title>Right (arrow key)</title></path>
  <rect x="38" y="38" width="44" height="44" fill="var(--surf2)" pointer-events="none"/>
  <path class="ar" d="M60 12l8 12H52zM60 108l8-12H52zM12 60l12-8v16zM108 60l-12-8v16z"/></g></svg>
 <div class="mid"><button data-b="select">Select</button><button data-b="ps">PS</button><button data-b="start">Start</button></div>
 <svg viewBox="0 0 120 120" aria-label="Face buttons">
  <g><circle class="k" data-b="triangle" role="button" tabindex="0" aria-label="triangle" cx="60" cy="22" r="20"><title>Triangle (S)</title></circle><text class="gl t" x="60" y="22">&#9651;</text>
  <circle class="k" data-b="square" role="button" tabindex="0" aria-label="square" cx="22" cy="60" r="20"><title>Square (A)</title></circle><text class="gl s" x="22" y="60">&#9633;</text>
  <circle class="k" data-b="circle" role="button" tabindex="0" aria-label="circle" cx="98" cy="60" r="20"><title>Circle (X)</title></circle><text class="gl c" x="98" y="60">&#9675;</text>
  <circle class="k" data-b="cross" role="button" tabindex="0" aria-label="cross" cx="60" cy="98" r="20"><title>Cross (Z)</title></circle><text class="gl x" x="60" y="98">&#10005;</text></g></svg>
</div>
<div class="row" style="margin-top:12px"><label>Hold ms<input id="hold" type="number" min="16" max="5000" value="100"></label>
<label class="ck"><input type="checkbox" id="kbon" checked>Keyboard pad</label>
<button id="mtsend" type="button">Send queued touches (0)</button><button id="mtclr" type="button">Clear</button></div>
<p class="hint">Click = touch · drag = swipe · shift-click queues points for multi-touch · L2/R2 = rear-touch corners. Press <span class="kbd">?</span> for keys.</p>
</div></section>
<section><nav role="tablist" aria-label="Sections">
<button role="tab" data-p="dash">Dashboard</button><button role="tab" data-p="run">Install &amp; run</button><button role="tab" data-p="logs">Logs</button>
<button role="tab" data-p="crash">Crashes</button><button role="tab" data-p="perf">Perf</button>
<button role="tab" data-p="auto">Macros</button><button role="tab" data-p="input">Input</button>
<button role="tab" data-p="sys">System</button></nav>

<div class="panel" id="dash">
 <div class="card"><h2>Device</h2><dl id="dv" data-empty="Connect to read device facts"></dl><p class="hint">No serial, account, MAC or SSID is ever read. Firmware: user-land is spoofed by HENkaku; the real kernel version needs a kernel call (n/a for now).</p>
  <button type="button" id="dref">Refresh</button></div>
 <div class="card"><h2>Storage</h2><div id="dst" data-empty="Connect to read storage"></div></div>
 <div class="card"><h2>Battery &amp; Wi-Fi</h2><dl id="dbw" data-empty="Connect to read battery and Wi-Fi"></dl></div>
 <div class="card"><h2>Modules in SceShell</h2><p id="dmod" data-empty="Connect to list modules"></p></div>
 <div class="card"><h2>Doctor</h2><button type="button" id="ddoc">Run doctor</button><table><tbody id="dchk" data-empty="Run doctor for a health check"></tbody></table>
  <p class="hint">Read-only. May switch the plugin FTP on for a moment to read config, logs and dump names; it is restored afterwards.</p></div>
</div>

<div class="panel" id="run">
 <div class="card"><h2>Install VPK</h2><form id="instf">
  <label style="flex:1">Path on the Vita<input id="vpk" placeholder="ux0:data/build/game.vpk" pattern="ux0:[\w./\-]+\.vpk" required></label>
  <label class="ck"><input type="checkbox" id="autolaunch" checked>launch + follow log</label><button class="p">Install</button></form>
  <pre id="instout"></pre><p class="hint">Copy the VPK over FTP first (System tab). Path: ux0:…, no spaces or <code>..</code>.</p></div>
 <div class="card"><h2>Launch</h2><form id="lf">
  <label>Title ID<input id="tid" placeholder="ABCD12345" pattern="[A-Z0-9]{9}" required size="10"></label>
  <label class="ck"><input type="checkbox" id="keep">keep running app</label>
  <button class="p">Launch</button><button type="button" id="kill">Kill running app</button></form></div>
 <div class="card"><h2>Installed apps</h2><button id="appsr" type="button">Refresh</button>
  <table><tbody id="appsb" data-empty="Press Refresh to list installed apps"></tbody></table><pre id="unout"></pre></div>
</div>

<div class="panel" id="logs" hidden><div class="card"><h2>Logs</h2><form id="logf">
 <label>Source<select id="logsrc"><option value="app">App log (applog)</option><option value="sys">Plugin log ring</option></select></label>
 <label>Title ID<input id="logtid" placeholder="ABCD12345" pattern="[A-Z0-9]{9}" size="10"></label>
 <label>Lines<input id="logn" type="number" min="1" max="500" value="200"></label>
 <button class="p">Refresh</button><label class="ck"><input type="checkbox" id="logauto">auto (2 s)</label></form>
 <pre id="logout"></pre></div></div>

<div class="panel" id="crash" hidden><div class="card"><h2>Crash dumps</h2>
 <div class="row"><button id="crr" type="button">List dumps</button><button id="crn" type="button">Summarize newest</button></div>
 <table><tbody id="crb" data-empty="Press List dumps"></tbody></table><pre id="crout"></pre>
 <p class="hint">Summary is parsed on the Vita; pc=0 means a call through NULL. Full parse: <code>tools/parse-crash.py</code>.</p></div></div>

<div class="panel" id="perf" hidden>
 <div class="card"><h2>Frame rate &amp; load</h2><div class="row"><button id="fpsr" type="button">Measure</button><label class="ck"><input type="checkbox" id="fpsauto">live (1 s)</label><span id="fpsnow" class="hint mono"></span></div>
 <canvas id="fpsg" width="600" height="140" style="width:100%;height:140px;background:var(--code);border:1px solid var(--bd);border-radius:6px;margin-top:8px"></canvas>
 <p class="hint">Accent line: fps (0-60, framebuffer flips of the app on screen). Thin lines: CPU busy % per core (from perf, 0-100). GPU load: n/a (no firmware counter found).</p></div>
 <div class="card"><h2>Threads</h2><div class="row"><button id="thr" type="button">List app threads</button><span id="thh" class="hint mono"></span></div>
 <table><thead><tr><th>Name</th><th>Prio</th><th>CPU</th><th>State</th><th>Run ms</th><th>Stack</th></tr></thead><tbody id="thb" data-empty="Press List app threads"></tbody></table><pre id="thout"></pre></div>
 <div class="card"><h2>Perf</h2><div class="row"><button id="pr" type="button">Read</button><label class="ck"><input type="checkbox" id="pauto">auto (2 s)</label></div><dl id="pdl" data-empty="Press Read for perf counters"></dl></div>
 <div class="card"><h2>Latency</h2><form id="latf"><label>Button<select id="latb"></select></label>
  <label>Runs<input id="latn" type="number" min="1" max="20" value="3"></label><button class="p">Probe</button></form>
  <pre id="latout"></pre><p class="hint">Command RTT = <code>ping</code> round trip. Picture = press → first changed stream frame (pick a button with a visible effect; the frame period caps precision).</p></div>
 <div class="card"><h2>Network</h2><form id="npf"><label>Host (blank = this computer)<input id="nph" placeholder="192.168.1.1" size="13"></label>
  <label>Count<input id="npn" type="number" min="1" max="100" value="10"></label><label>Port<input id="npp" type="number" min="1" max="65535" value="80"></label>
  <button class="p">netping</button></form>
  <form id="spf" class="row" style="margin-top:8px"><label>Seconds<input id="sps" type="number" min="1" max="60" value="5"></label>
  <button class="p">Speedtest</button><button type="button" id="spsrv">Start speedserver</button><span id="spst" class="hint"></span>
  <button type="button" id="nstop">Cancel</button></form><pre id="netout"></pre></div>
 <div class="card"><h2>Clocks</h2><form id="clkf"><label>Domain<select id="clkd"><option>cpu</option><option>gpu</option><option>bus</option><option>xbar</option></select></label>
  <label>MHz<input id="clkm" type="number" min="41" max="444" value="333"></label><button class="d">Set</button><button type="button" id="clkr">Reset</button></form>
  <pre id="clkout"></pre><p class="hint">Clamped cpu 41-444, gpu 41-222, bus/xbar 55-222.</p></div>
</div>

<div class="panel" id="auto" hidden>
 <div class="card"><h2>Macros</h2><form id="mf"><label>Name<input id="mname" pattern="[\w\-]{1,40}" placeholder="boot-to-menu" required></label>
  <button class="p" id="mrec">Record</button><button type="button" id="mstop">Stop &amp; save</button>
  <label>Speed<input id="mspeed" type="number" min="0.1" max="20" step="0.1" value="1"></label><button type="button" id="mhalt">Stop replay</button></form>
  <table><tbody id="mb" data-empty="No macros yet. Record one to see it here."></tbody></table><p class="hint">Records every input you send from this page (pad, screen, sticks, rear). Saved as <code>~/.vita-remote/macros/NAME.txt</code>, same format as CLI <code>record</code>/<code>replay</code>.</p></div>
 <div class="card"><h2>Screen checks</h2><form id="rf"><label>Reference<input id="rname" pattern="[\w\-]{1,40}" placeholder="main-menu" required></label>
  <label>Region x,y,w,h<input id="rreg" placeholder="(whole)" size="12"></label>
  <label>Threshold<input id="rthr" type="number" min="0" max="255" step="0.5" value="4"></label><label>Timeout s<input id="rto" type="number" min="1" max="120" value="10"></label>
  <button class="p">Save current frame</button><button type="button" id="rdiff">Diff now</button><button type="button" id="rwait">Wait for match</button></form>
  <table><tbody id="rb" data-empty="No references yet. Save the current frame."></tbody></table><pre id="rout"></pre><p class="hint">References are stream frames at the current scale; compare at the same scale. Region is in stream pixels.</p></div>
</div>

<div class="panel" id="input" hidden>
 <div class="card"><h2>Analog sticks</h2><div class="row" style="gap:24px"><div><div class="stick" data-s="l"><i></i></div><p class="hint">Left</p></div>
  <div><div class="stick" data-s="r"><i></i></div><p class="hint">Right</p></div></div><p class="hint">Drag; recentres on release. Uses analog emulation (unverified on hardware).</p></div>
 <div class="card"><h2>Rear touch</h2><div class="rear" id="rear">click = rear touch · shift-click queues points (≤4)</div>
  <div class="row" style="margin-top:8px"><button id="rtsend" type="button">Send queued rear touches (0)</button></div></div>
</div>

<div class="panel" id="sys" hidden>
 <div class="card"><h2>Device</h2><div class="row"><button id="infor" type="button">info</button><button id="fbr" type="button">fbinfo</button></div><pre id="infoout"></pre></div>
 <div class="card"><h2>FTP</h2><div class="row"><label>Port<input id="ftpp" type="number" min="1024" max="65535" value="2121"></label>
  <button class="p" id="ftpon" type="button">On</button><button id="ftpoff" type="button">Off</button><button id="ftps" type="button">Status</button></div>
  <pre id="ftpout"></pre><p class="hint" id="ftphint">User <code>pv</code>, password = token. Sandboxed to ux0:/ur0: data paths unless started unsafe (CLI only).</p></div>
 <div class="card"><h2>Stay awake</h2><div class="row"><label>Mode<select id="awm"><option>auto</option><option>on</option><option>off</option></select></label>
  <button id="aws" type="button">Set</button><label>Grace s<input id="awg" type="number" min="0" max="3600" value="300"></label><button id="awgs" type="button">Set grace</button>
  <button id="awst" type="button">Status</button></div><pre id="awout"></pre></div>
 <div class="card"><h2>Display</h2><div class="row"><label>Brightness<input id="bri" type="range" min="0" max="100" value="50"></label>
  <button id="brg" type="button">Read</button></div><pre id="briout"></pre></div>
 <div class="card"><h2>taiHEN plugins</h2><div class="row"><button id="plr" type="button">List ur0:tai/config.txt</button></div>
  <table><tbody id="plb" data-empty="Press List to read config.txt"></tbody></table><pre id="plout"></pre><p class="hint">Edits over the plugin FTP: backup to <code>~/.vita-remote/backups</code> and <code>ur0:tai/config.txt.bak-*</code>, comments lines in/out, verified. Protected lines (this plugin, HENkaku) need the CLI with <code>--force</code>. Applies after a restart.</p></div>
 <div class="card"><h2>Power</h2><div class="row"><button class="d" data-pw="restart">Restart</button><button class="d" data-pw="reboot">Reboot</button>
  <button class="d" data-pw="shutdown">Standby</button></div><p class="hint">Restart and reboot are both a cold reset. The connection drops.</p></div>
</div>
</section></main>
<div id="toasts" aria-live="polite"></div>
<dialog id="help" aria-labelledby="helph"><h2 id="helph">Keyboard shortcuts</h2><table>
<tr><td><span class="kbd">&uarr;</span> <span class="kbd">&darr;</span> <span class="kbd">&larr;</span> <span class="kbd">&rarr;</span></td><td>D-pad</td></tr>
<tr><td><span class="kbd">Z</span> <span class="kbd">X</span> <span class="kbd">A</span> <span class="kbd">S</span></td><td>Cross, Circle, Square, Triangle</td></tr>
<tr><td><span class="kbd">Q</span> <span class="kbd">W</span></td><td>L, R</td></tr>
<tr><td><span class="kbd">Enter</span> <span class="kbd">Backspace</span></td><td>Start, Select</td></tr>
<tr><td>Hold a key</td><td>Repeats the press</td></tr>
<tr><td><span class="kbd">F</span></td><td>Fullscreen screen</td></tr>
<tr><td><span class="kbd">?</span></td><td>This help</td></tr></table>
<p class="hint">Pad keys are off while typing in a field or when "Keyboard pad" is unticked.</p>
<div class="row" style="margin-top:12px"><button class="p" id="helpx" type="button">Close</button></div></dialog>
<script>
const $=id=>document.getElementById(id),Q=s=>document.querySelectorAll(s),cv=$('screen'),ctx=cv.getContext('2d');
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const ls={get(k,d){try{return localStorage.getItem(k)??d}catch(e){return d}},set(k,v){try{localStorage.setItem(k,v)}catch(e){}}};
let seq=0,running=false,stat={};
function el(t,txt,cls){const e=document.createElement(t);if(txt!=null)e.textContent=txt;if(cls)e.className=cls;return e}
function btn(t,fn,cls){const b=el('button',t,cls);b.type='button';b.onclick=fn;return b}
async function post(p,b){const r=await fetch(p,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})});
 const j=await r.json().catch(()=>({err:r.statusText}));if(!r.ok)throw new Error(j.err||r.status);return j}
function note(t,bad){$('last').textContent=t;$('last').className=bad?'bad':'';if(bad)toast(t,'bad')}
let lastToast=['',0];
function toast(t,kind){const n=Date.now();if(lastToast[0]==t&&n-lastToast[1]<2500)return;lastToast=[t,n];const d=el('div',t,'toast '+(kind||''));$('toasts').append(d);
 while($('toasts').children.length>4)$('toasts').firstChild.remove();setTimeout(()=>d.remove(),kind=='bad'?6000:3000)}
async function run(c,ask){const b={cmd:c};if(ask){if(!confirm(ask))throw new Error('cancelled');b.confirm=true}
 note(c+' …');try{const j=await post('/cmd',b);note(j.cmd+' → '+j.reply,j.reply.startsWith('err'));return j}catch(e){note(c+' → '+e.message,true);throw e}}
function out(id,t,bad){$(id).textContent=t;$(id).className=bad?'bad':''}
async function safe(id,fn){try{await fn()}catch(e){if(e.message!='cancelled')out(id,'Error: '+e.message,true)}}
async function job(start,poll,id,ask){out(id,start+' …');const j=await run(start,ask);out(id,j.reply,j.reply.startsWith('err'));if(!j.reply.startsWith('ok'))return j.reply;
 for(let i=0;i<600;i++){await sleep(700);const s=(await run(poll)).reply;out(id,s,s.startsWith('err'));if(!s.startsWith('run'))return s}}
const showText=(id,j)=>out(id,j.text??j.reply,j.reply.startsWith('err'));
// --- status + stream
let wasUp=false,userDc=false,retry=0,recBusy=false,lat=null;
function setIdle(t,sub,spin){$('idle').hidden=t==null;if(t==null)return;$('idt').textContent=t;$('ids').textContent=sub||'';$('spin').hidden=!spin}
function pillSet(c,t){$('pill').className=c;$('pilltx').textContent=t}
// retries back off (1, 2, 4 .. 30 s) and only reset once frames flow: a session that connects and dies at once
// (e.g. "stream busy": another client streams) used to reset the counter and reconnect ~10x per second forever
function reconnect(s){if(!wasUp||userDc)return false;if(retry>=8)return false;
 if(!recBusy){recBusy=true;retry++;setTimeout(()=>{if(userDc){recBusy=false;return}post('/connect',{ip:$('ip').value||s.ip,fps:+$('fps').value,scale:+$('scale').value}).then(x=>{seq=0;show(x);if(!running)loop()}).catch(()=>{}).finally(()=>recBusy=false)},Math.min(30000,1000*2**(retry-1)))}return true}
function show(s){stat=s;if(!$('ip').value&&s.ip)$('ip').value=s.ip;
 if(s.connected){wasUp=true;if(s.fps>0)retry=0;pillSet('ok','Connected · '+s.ip);setIdle(null)}
 else if(reconnect(s)){pillSet('rec','Reconnecting · '+(s.ip||$('ip').value)+' ('+retry+'/8)');setIdle('Reconnecting…','Lost the Vita; retrying with the saved token.',true);lat=null}
 else if(wasUp&&!userDc){pillSet('off','Unplugged · '+(s.ip||$('ip').value));setIdle('Vita unplugged','Check Wi-Fi, the plugin and the IP, then Connect.')}
 else{pillSet('off','Not connected');setIdle('Not connected','Enter the Vita IP above (token only if you set one), then press Connect.')}
 if(!s.connected){$('hf').textContent='-- fps';$('hk').textContent='-- KB/s';$('hl').textContent='RTT -- ms'}
 $('th').textContent=s.have_token?'(optional, server has one)':'';
 $('mrec').textContent=s.recording?'Recording '+s.recording+'…':'Record';$('mrec').classList.toggle('d',!!s.recording);
 $('spst').textContent=s.speedserver?'speedserver on :'+s.speedserver:'';
 if(!s.connected){$('st').textContent=s.err||'';return}
 const kv={};(s.info||'').split(' ').slice(1).forEach(t=>{const i=t.indexOf('=');if(i>0)kv[t.slice(0,i)]=t.slice(i+1)});
 const app=[kv.fb0_title,kv.fb1_title].filter(x=>x&&x!='-'&&x!='none').join(' / ')||'?';
 $('st').replaceChildren();[['App',app],['Battery',(kv.battery||'?')+'%'+(kv.charging=='1'?' ⚡':'')],['FW',kv.fw||'?'],['Plugin',kv.version||'?'],
  ['FTP',kv.ftp||'?'],['Install',kv.install||'-']].concat(s.playing?[['Replaying',s.playing]]:[])
  .forEach(([k,v])=>{const w=el('span');w.append(el('b',k+' '),v);$('st').append(w)});
 $('rate').textContent=s.w+'x'+s.h+' stream';$('hf').textContent=s.fps+' fps';$('hk').textContent=s.kbps+' KB/s';$('hl').textContent=lat==null?'RTT -- ms':'RTT '+lat+' ms'}
async function poll(){try{const s=await(await fetch('/status')).json();show(s);if(s.connected&&!running)loop()}catch(e){}}
let img=null;
async function loop(){running=true;
 while(running){try{if(document.hidden){await new Promise(r=>document.addEventListener('visibilitychange',r,{once:true}));continue}
  const r=await fetch('/frame?n='+seq);if(r.status==204)continue;if(r.status!=200)break;
  seq=+r.headers.get('X-Seq');const w=+r.headers.get('X-W'),h=+r.headers.get('X-H'),b=new Uint8Array(await r.arrayBuffer());
  if(cv.width!=w||cv.height!=h){cv.width=w;cv.height=h;fit()}if(!img||img.width!=w||img.height!=h)img=ctx.createImageData(w,h);const d=img.data;
  if(b.length<w*h*3)continue;for(let i=0,j=0;i<b.length;i+=3,j+=4){d[j]=b[i];d[j+1]=b[i+1];d[j+2]=b[i+2];d[j+3]=255}ctx.putImageData(img,0,0)}catch(e){break}}
 running=false;poll()}
$('fps').value=ls.get('fps',15);$('scale').value=ls.get('scale',2);$('ip').value=ls.get('vita_ip','');
$('f').onsubmit=async e=>{e.preventDefault();userDc=false;retry=0;$('st').textContent='';pillSet('rec','Connecting · '+$('ip').value);setIdle('Connecting…','',true);
 try{['fps','scale'].forEach(k=>ls.set(k,$(k).value));ls.set('vita_ip',$('ip').value);
  const s=await post('/connect',{ip:$('ip').value,token:$('tok').value,fps:+$('fps').value,scale:+$('scale').value});
  $('tok').value='';seq=0;show(s);if(!running)loop();if(!$('dash').hidden)dashRefresh(true)}catch(err){wasUp=false;show({connected:false});setIdle('Could not connect',err.message);toast('Connect failed: '+err.message,'bad')}};
$('dc').onclick=async()=>{userDc=true;wasUp=false;running=false;show(await post('/disconnect'))};
// --- tabs
function tab(p){Q('[role=tab]').forEach(x=>{const on=x.dataset.p==p;x.setAttribute('aria-selected',on);if(on)x.scrollIntoView({block:'nearest',inline:'nearest'})});Q('.panel').forEach(x=>x.hidden=x.id!=p);ls.set('tab',p);if(p=='dash'&&stat.connected&&typeof dashRefresh=='function')dashRefresh()}
Q('[role=tab]').forEach(t=>t.onclick=()=>tab(t.dataset.p));tab(ls.get('tab','dash'));
// --- dashboard
function kvs(id,rows){const d=$(id);d.replaceChildren();rows.forEach(([k,v])=>{const w=el('div');w.append(el('dt',k),el('dd',v==null||v==='undefined'?'n/a':String(v)));d.append(w)})}
const GB=n=>n>=1e9?(n/1e9).toFixed(1)+' GB':(n/1e6).toFixed(0)+' MB';
function dash(j){const si=j.sysinfo||{},w=j.wifi||{},b=j.battery||{},lt=j.latency;
 kvs('dv',[['Model',si.model],['FW (user-land, spoofed)',si.fw_user],['FW (kernel, real)',si.fw_kernel],['Enso',si.enso],['Uptime',si.uptime_s&&Math.round(si.uptime_s/60)+' min'],['Plugin',si.plugin],['Memory card',(j.storage||{}).card]]);
 const st=$('dst');st.replaceChildren();((j.storage||{}).devs||[]).forEach(d=>{const u=Math.max(0,Math.min(100,+d.used_pct||0)),r=el('div',null,'sbar'),h=el('div',null,'sbh'),b=el('div',null,'sbb'),f=el('i',null,u>=90?'bad':u>=75?'wn':'');
  f.style.width=u+'%';b.setAttribute('role','meter');b.setAttribute('aria-valuenow',u);b.setAttribute('aria-valuemin',0);b.setAttribute('aria-valuemax',100);b.setAttribute('aria-label',d.dev+' used');b.append(f);
  h.append(el('b',d.dev),el('span',u+'% used · '+GB(+d.total-(+d.free))+' of '+GB(+d.total)+' · '+GB(+d.free)+' free'));r.append(h,b);st.append(r)});
 kvs('dbw',[['Battery',b.pct&&b.pct+'%'+(b.charging=='1'?' (charging)':'')],['Health',b.health_pct&&b.health_pct+'%'],['Cycles',b.cycles],['Temp C',b.temp_c],['Volt mV',b.volt_mv],
  ['Time left min',b.time_min>=0?b.time_min:'n/a'],['Wi-Fi signal',w.signal_pct&&w.signal_pct+'% ('+w.rssi_dbm+' dBm)'],['Channel',w.channel&&w.channel+' ('+w.band+' GHz)'],['IP',w.ip],['Gateway ms',lt?lt.avg_ms+' (loss '+lt.loss_pct+'%)':lt===undefined?'measuring…':'n/a']]);
 $('dmod').textContent=j.modules?j.modules.join(', '):'n/a'}
function skel(id,n){const d=$(id);d.replaceChildren();for(let i=0;i<n;i++)d.append(el('div',null,'skel'))}
let dashT=0,dashBusy=false;   // facts first (fast), the gateway netping (seconds on real Wi-Fi) fills in after; tab switches reuse a <30 s old read
async function dashRefresh(force){if(dashBusy||force!==true&&Date.now()-dashT<30000&&$('dv').children.length)return;dashBusy=true;dashT=Date.now();
 if(!$('dv').children.length){skel('dv',7);skel('dbw',10);skel('dst',1);skel('dmod',1)}
 try{const j=await post('/dash',{op:'facts',ping:false});j.latency=undefined;dash(j);
  try{j.latency=(await post('/dash',{op:'gwping'})).latency}catch(e){j.latency=null}dash(j)}
 catch(e){['dv','dbw','dst','dmod'].forEach(i=>$(i).replaceChildren());dashT=0;note('dashboard: '+e.message,true)}finally{dashBusy=false}}
$('dref').onclick=()=>dashRefresh(true);
$('ddoc').onclick=async()=>{const t=$('dchk');t.replaceChildren(el('tr'));t.firstChild.append(el('td','Running…'));
 try{const j=await post('/dash',{op:'doctor',confirm:true});t.replaceChildren();j.checks.forEach(c=>{const r=el('tr'),s=el('td',c.status,c.status=='PASS'?'':'bad'),m=el('td',c.name+': '+c.msg);
  if(c.hint&&c.status!='PASS')m.append(el('div',c.hint,'hint'));r.append(s,m);t.append(r)})}catch(e){t.replaceChildren();t.append(el('tr')).append(el('td','Error: '+e.message,'bad'))}};
// --- input
const hold=()=>Math.max(16,Math.min(5000,+$('hold').value||100));
const send=c=>run(c).catch(()=>{});
const KEYS={ArrowUp:'up',ArrowDown:'down',ArrowLeft:'left',ArrowRight:'right',z:'cross',x:'circle',a:'square',s:'triangle',q:'l',w:'r',Enter:'start',Backspace:'select'};
const padEl=n=>document.querySelector('[data-b="'+n+'"]');
function press(n){const b=padEl(n);if(b){b.classList.add('on');setTimeout(()=>b.classList.remove('on'),140)}return send('btn '+n+' '+hold())}
Q('[data-b]').forEach(b=>{if(!b.title&&b.tagName=='BUTTON')b.title=b.dataset.b;b.setAttribute('aria-label',b.dataset.b);b.onclick=()=>press(b.dataset.b);
 b.onkeydown=e=>{if(b.tagName!='BUTTON'&&(e.key==' '||e.key=='Enter')){e.preventDefault();e.stopPropagation();press(b.dataset.b)}}});
let kbBusy=false,kbNext=null;
function kbGo(n){kbBusy=true;press(n).finally(()=>{kbBusy=false;const m=kbNext;kbNext=null;if(m)kbGo(m)})}
document.addEventListener('keydown',e=>{if(e.ctrlKey||e.metaKey||e.altKey)return;const t=e.target.nodeType==1?e.target:document.body,typing=t.matches('input,select,textarea,[contenteditable]');if(typing)return;
 if(e.key=='?'){e.preventDefault();$('help').open?$('help').close():$('help').showModal();return}
 if($('help').open)return;if(e.key=='f'||e.key=='F'){e.preventDefault();fullscreen();return}
 const n=KEYS[e.key.length==1?e.key.toLowerCase():e.key];if(!n||!$('kbon').checked||!stat.connected)return;
 if((n=='start'||n=='select')&&t.matches('button,a,[role=tab]'))return;if(t.matches('[role=tab]')&&n.length>1&&e.key.startsWith('Arrow'))return;
 e.preventDefault();if(kbBusy){if(!e.repeat)kbNext=n;return}kbGo(n)});
$('kbon').checked=ls.get('kbon','1')=='1';$('kbon').onchange=()=>ls.set('kbon',$('kbon').checked?'1':'0');
// --- screen tools, theme, help
function fit(){const st=$('stage'),fs=document.fullscreenElement==st,W=st.clientWidth,H=fs?st.clientHeight:1e9;
 if(!intScale){cv.style.width=fs?'':'';if(fs){const k=Math.min(W/cv.width,H/cv.height);cv.style.width=Math.floor(cv.width*k)+'px'}return}
 const n=Math.max(1,Math.floor(Math.min(W/cv.width,H/cv.height)));cv.style.width=(cv.width*n<=W?cv.width*n:W)+'px'}
let intScale=ls.get('int','1')=='1';$('intb').setAttribute('aria-pressed',intScale);
$('intb').onclick=()=>{intScale=!intScale;ls.set('int',intScale?'1':'0');$('intb').setAttribute('aria-pressed',intScale);fit()};
new ResizeObserver(fit).observe($('stage'));document.addEventListener('fullscreenchange',fit);
function fullscreen(){const st=$('stage');document.fullscreenElement?document.exitFullscreen():st.requestFullscreen&&st.requestFullscreen().catch(e=>toast('Fullscreen blocked: '+e.message,'bad'))}
$('fsb').onclick=fullscreen;
$('hudb').setAttribute('aria-pressed',ls.get('hud','1')=='1');$('hud').hidden=ls.get('hud','1')!='1';
$('hudb').onclick=()=>{const on=$('hud').hidden;$('hud').hidden=!on;$('hudb').setAttribute('aria-pressed',on);ls.set('hud',on?'1':'0')};
$('cpb').onclick=()=>cv.toBlob(async b=>{try{await navigator.clipboard.write([new ClipboardItem({'image/png':b})]);toast('Screenshot copied','ok')}catch(e){toast('Copy failed: '+e.message,'bad')}},'image/png');
$('themeb').onclick=()=>{const r=document.documentElement,cur=r.dataset.theme||(matchMedia('(prefers-color-scheme:light)').matches?'light':'dark'),n=cur=='dark'?'light':'dark';r.dataset.theme=n;ls.set('theme',n)};
$('helpb').onclick=()=>$('help').showModal();$('helpx').onclick=()=>$('help').close();

let down=null,mt=[],rt=[];
const clamp=(v,m)=>Math.max(0,Math.min(m,Math.round(v)));
const pt=(e,el,W,H)=>{const r=el.getBoundingClientRect();return[clamp((e.clientX-r.left)/r.width*W,W),clamp((e.clientY-r.top)/r.height*H,H)]};
function mtLabel(){$('mtsend').textContent='Send queued touches ('+mt.length+')';$('rtsend').textContent='Send queued rear touches ('+rt.length+')'}
cv.onpointerdown=e=>{cv.setPointerCapture(e.pointerId);down={p:pt(e,cv,959,543),t:performance.now(),shift:e.shiftKey}};
cv.onpointerup=e=>{if(!down)return;const[a,b]=down.p,[c,d]=pt(e,cv,959,543),ms=Math.round(Math.min(5000,Math.max(32,performance.now()-down.t))),sh=down.shift;down=null;
 if(Math.hypot(c-a,d-b)>=20)return send('swipe '+a+' '+b+' '+c+' '+d+' '+ms);
 if(sh){if(mt.length<6)mt.push(a+','+b);mtLabel();return note('queued '+mt.join(' '))}
 if(mt.length){mt.push(a+','+b);send('mtouch '+mt.slice(0,6).join(' ')+' '+hold());mt=[];mtLabel()}else send('touch '+a+' '+b+' '+hold())};
$('mtsend').onclick=()=>{if(mt.length)send('mtouch '+mt.join(' ')+' '+hold());mt=[];mtLabel()};
$('mtclr').onclick=()=>{mt=[];rt=[];mtLabel()};
$('rear').onclick=e=>{const[x,y]=pt(e,$('rear'),959,443);if(e.shiftKey){if(rt.length<4)rt.push(x+','+y);mtLabel();return}send('rtouch '+x+','+y+' '+hold())};
$('rtsend').onclick=()=>{if(rt.length)send('rtouch '+rt.join(' ')+' '+hold());rt=[];mtLabel()};
Q('.stick').forEach(s=>{const k=s.querySelector('i');let cur=null,busy=false;
 const pump=async()=>{if(busy)return;busy=true;while(cur){const[x,y]=cur;await run('stick '+s.dataset.s+' '+x+' '+y+' 150').catch(()=>{cur=null})}busy=false};
 const mv=e=>{const r=s.getBoundingClientRect(),dx=(e.clientX-r.left)/r.width*2-1,dy=(e.clientY-r.top)/r.height*2-1,m=Math.max(1,Math.hypot(dx,dy));
  cur=[Math.round(dx/m*127),Math.round(dy/m*127)];k.style.left=(45+dx/m*45)+'px';k.style.top=(45+dy/m*45)+'px';pump()};
 s.onpointerdown=e=>{s.setPointerCapture(e.pointerId);mv(e)};s.onpointermove=e=>{if(s.hasPointerCapture(e.pointerId))mv(e)};
 s.onpointerup=()=>{cur=null;k.style.left=k.style.top='45px'}});
// --- install & run
$('vpk').value=ls.get('vpk','');$('tid').value=ls.get('tid','');$('logtid').value=ls.get('tid','');
function follow(t){$('logtid').value=t;$('logsrc').value='app';$('logauto').checked=true;tab('logs');refreshLog()}
async function launch(t){ls.set('tid',t);$('tid').value=t;const j=await run('launch '+t+($('keep').checked?' keep':''));return j.reply}
$('instf').onsubmit=e=>{e.preventDefault();const p=$('vpk').value.trim();ls.set('vpk',p);safe('instout',async()=>{
 const r=await job('install '+p,'istatus','instout');const m=/^ok installed (\w{9})/.exec(r||'');
 if(m){$('tid').value=m[1];if($('autolaunch').checked){out('instout',r+'\nlaunching '+m[1]+' …');const l=await launch(m[1]);out('instout',r+'\nlaunch '+m[1]+' → '+l,l.startsWith('err'));if(!l.startsWith('err'))follow(m[1])}}})};
$('lf').onsubmit=e=>{e.preventDefault();launch($('tid').value.trim()).catch(()=>{})};
$('kill').onclick=()=>send('killapp');
async function apps(){const j=await run('apps');const tb=$('appsb');tb.replaceChildren();
 tb.dataset.empty='No installed apps reported';
 (j.text||'').split('\n').map(l=>l.trim()).filter(Boolean).forEach(l=>{const a=l.split(/\s+/),t=a[0],on=/^\[?running\]?$/.test(a[a.length-1]);
  const tr=el('tr'),td=el('td');tr.append(el('td',t,'mono'),el('td',a.slice(1,on?-1:undefined).join(' ')),el('td',on?'running':'',on?'good':''));
  td.append(btn('Launch',()=>launch(t).catch(()=>{})),btn('Log',()=>follow(t)));if(on)td.append(btn('Kill',()=>send('killapp')));
  if(!t.startsWith('NPXS'))td.append(btn('Uninstall',()=>safe('unout',()=>job('uninstall '+t,'uninstall status','unout','Uninstall '+t+'? The app is deleted (save data stays). This cannot be undone.').then(apps)),'d'));
  tr.append(td);tb.append(tr)})}
$('appsr').onclick=()=>apps().catch(()=>{});
// --- logs
let logBusy=false;
async function refreshLog(){if(logBusy)return;logBusy=true;try{const n=Math.max(1,Math.min(500,+$('logn').value||200)),t=$('logtid').value.trim();
 const j=$('logsrc').value=='app'?(t?await run('applog '+t+' '+n):null):await run('log '+n);
 if(!j)out('logout','Enter a title ID',true);else{const p=$('logout'),end=p.scrollTop+p.clientHeight>=p.scrollHeight-8;showText('logout',j);if(end)p.scrollTop=p.scrollHeight}}
 catch(e){out('logout','Error: '+e.message,true)}finally{logBusy=false}}
$('logf').onsubmit=e=>{e.preventDefault();ls.set('tid',$('logtid').value);refreshLog()};
// --- crashes
const crash=n=>safe('crout',async()=>showText('crout',await run(n?'crash '+n:'crash')));
$('crn').onclick=()=>crash();
$('crr').onclick=()=>safe('crout',async()=>{const j=await run('crashes'),tb=$('crb');tb.replaceChildren();
 const rows=(j.text||'').split('\n').map(l=>l.trim()).filter(Boolean);if(!rows.length)out('crout','No dumps in ux0:data');
 rows.forEach(l=>{const a=l.split(/\s+/),tr=el('tr'),td=el('td');td.append(btn('Summary',()=>crash(a[0])));
  tr.append(el('td',a[0],'mono'),el('td',(a[2]||'')+' '+(a[3]||'')),el('td',a[1]?(+a[1]/1024).toFixed(0)+' KB':''),td);tb.append(tr)})});
// --- perf & net
const PL={cpu_mhz:'CPU MHz',gpu_mhz:'GPU MHz',bus_mhz:'Bus MHz',xbar_mhz:'Xbar MHz',cpu_load:'CPU busy % c0/c1/c2/c3',gpu_load:'GPU load',mem_user_free:'User mem free',mem_cdram_free:'CDRAM free',
 mem_phycont_free:'Phycont free',batt_pct:'Battery %',charging:'Charging',temp_c:'Battery °C',volt_mv:'Battery mV',cycles:'Cycles'};
const fmtB=v=>v>=1048576?(v/1048576).toFixed(1)+' MB':v>=1024?(v/1024).toFixed(0)+' KB':v;
let perfBusy=false;
async function perf(){if(perfBusy)return;perfBusy=true;try{const j=await run('perf'),dl=$('pdl');dl.replaceChildren();
 const m=/cpu_load=([-\d\/]+)/.exec(j.reply);if(m){CH.push(m[1].split('/').map(Number));if(CH.length>60)CH.shift();graph()}
 j.reply.split(' ').slice(1).forEach(t=>{const[k,v]=t.split('=');if(!k)return;const d=el('div');
  d.append(el('dt',PL[k]||k),el('dd',v=='-1'||v=='n/a'?'n/a':k=='charging'?(v=='1'?'yes':'no'):k.startsWith('mem')?fmtB(+v):v));dl.append(d)})}catch(e){}finally{perfBusy=false}}
$('pr').onclick=perf;
const FH=[],CH=[];let fpsBusy=false,fpsTick=0;
function graph(){const g=$('fpsg'),x=g.getContext('2d'),W=g.width,H=g.height,cs=getComputedStyle(document.documentElement);x.clearRect(0,0,W,H);
 const line=(a,max,col,lw)=>{if(!a.length)return;x.strokeStyle=col;x.lineWidth=lw;x.beginPath();
  a.forEach((v,i)=>{const px=W-(a.length-1-i)*W/59,py=H-2-Math.max(0,Math.min(1,v/max))*(H-4);i?x.lineTo(px,py):x.moveTo(px,py)});x.stroke()};
 for(let c=0;c<4;c++)if(CH.length&&CH[CH.length-1][c]>=0)line(CH.map(r=>Math.max(0,r[c]||0)),100,cs.getPropertyValue('--mute'),1);
 line(FH,60,cs.getPropertyValue('--acc'),2)}
async function fps(){if(fpsBusy)return;fpsBusy=true;try{const r=(await run('fps 1')).reply,kv={};
 r.split(' ').forEach(t=>{const i=t.indexOf('=');if(i>0)kv[t.slice(0,i)]=t.slice(i+1)});const f=parseFloat(r.split(' ')[1]);
 if(r.startsWith('fps ')&&!isNaN(f)){FH.push(f);if(FH.length>60)FH.shift();graph();
  $('fpsnow').textContent=f+' fps | avg '+kv.avg+' ms | worst '+kv.worst+' ms | hitches '+kv.hitches+' | '+kv.title}else $('fpsnow').textContent=r}
 catch(e){}finally{fpsBusy=false}}
$('fpsr').onclick=fps;
$('thr').onclick=()=>safe('thout',async()=>{const j=await run('threads'),tb=$('thb');tb.replaceChildren();out('thout','');
 const L=(j.text||j.reply).split('\n').filter(Boolean);$('thh').textContent=L[0]||'';
 L.slice(2).forEach(l=>{const a=l.trim().split(/\s+/);if(a.length<10)return;const tr=el('tr');
  tr.append(el('td',a.slice(9).join(' '),'mono'),el('td',a[1]),el('td',a[2]),el('td',a[4]),el('td',a[5]),el('td',fmtB(parseInt(a[8],16))));tb.append(tr)});
 if(!tb.children.length)out('thout',j.reply,j.reply.startsWith('err'))});
['cross','circle','square','triangle','up','down','left','right','l','r','start','select','ps'].forEach(b=>$('latb').append(el('option',b)));
$('latf').onsubmit=e=>{e.preventDefault();safe('latout',async()=>{out('latout','probing …');const j=await post('/latency',{btn:$('latb').value,runs:+$('latn').value});
 const st=a=>{if(!a.length)return'-';const s=[...a].sort((x,y)=>x-y);return'min '+s[0]+' · median '+s[s.length>>1]+' · max '+s[s.length-1]+' ms'};
 out('latout','command RTT  '+st(j.cmd_ms)+'\npicture      '+st(j.pic_ms)+(j.err?'\n'+j.err:''),!!j.err)})};
$('npf').onsubmit=e=>{e.preventDefault();const h=$('nph').value.trim();
 safe('netout',()=>job(('netping '+(h?h+' ':'')+(+$('npn').value)+' '+(+$('npp').value)),'nstatus','netout'))};
$('spf').onsubmit=e=>{e.preventDefault();safe('netout',()=>job('speedtest '+(+$('sps').value),'nstatus','netout'))};
$('spsrv').onclick=()=>safe('netout',async()=>{await post('/speedserver');poll()});
$('nstop').onclick=()=>send('nstop');
$('clkf').onsubmit=e=>{e.preventDefault();const d=$('clkd').value,m=+$('clkm').value;
 safe('clkout',async()=>out('clkout',(await run('clock '+d+' '+m,'Set '+d+' clock to '+m+' MHz? Wrong clocks can hang or crash the running app.')).reply))};
$('clkr').onclick=()=>safe('clkout',async()=>out('clkout',(await run('clock reset','Reset all clocks to their original values?')).reply));
// --- macros & checks
async function macros(){const j=await post('/macro',{op:'list'}),tb=$('mb');tb.replaceChildren();
 j.macros.forEach(n=>{const tr=el('tr'),td=el('td');td.append(btn('Replay',()=>post('/macro',{op:'play',name:n,speed:+$('mspeed').value}).then(poll).catch(e=>note(e.message,true))),btn('Use name',()=>$('mname').value=n));
  tr.append(el('td',n,'mono'),td);tb.append(tr)})}
$('mf').onsubmit=e=>{e.preventDefault();post('/macro',{op:'start',name:$('mname').value}).then(poll).catch(e=>note(e.message,true))};
$('mstop').onclick=()=>post('/macro',{op:'stop'}).then(j=>{note('saved '+j.saved+' ('+j.steps+' steps)');poll();macros()}).catch(e=>note(e.message,true));
$('mhalt').onclick=()=>post('/macro',{op:'halt'}).then(poll);
const rbody=op=>({op,name:$('rname').value,region:$('rreg').value.trim(),threshold:+$('rthr').value,timeout:+$('rto').value});
async function refs(){const j=await post('/ref',{op:'list'}),tb=$('rb');tb.replaceChildren();
 j.refs.forEach(n=>{const tr=el('tr'),td=el('td');td.append(btn('Use',()=>$('rname').value=n));tr.append(el('td',n,'mono'),td);tb.append(tr)})}
$('rf').onsubmit=e=>{e.preventDefault();safe('rout',async()=>{const j=await post('/ref',rbody('set'));out('rout','saved '+j.saved+' ('+j.w+'x'+j.h+')');refs()})};
$('rdiff').onclick=()=>safe('rout',async()=>{const j=await post('/ref',rbody('diff'));out('rout','mean_abs '+j.mean_abs+' · '+j.pct_changed+'% pixels changed',j.mean_abs>+$('rthr').value)});
$('rwait').onclick=()=>safe('rout',async()=>{out('rout','waiting …');const j=await post('/ref',rbody('wait'));
 out('rout',j.matched?'matched (mean_abs '+j.mean_abs+')':'timeout: closest mean_abs '+j.best,!j.matched)});
// --- system
$('infor').onclick=()=>safe('infoout',async()=>out('infoout',(await run('info')).reply.split(' ').join('\n')));
$('fbr').onclick=()=>safe('infoout',async()=>out('infoout',(await run('fbinfo')).reply.replaceAll(' | ','\n')));
function ftp(j){out('ftpout',j.reply,j.reply.startsWith('err'));const m=/port=(\d+)/.exec(j.reply),on=/^ok ftp port=|state=on/.test(j.reply);
 const h=$('ftphint');h.replaceChildren('User ',el('code','pv'),', password = token. ');
 if(on&&m){const u='ftp://pv@'+(stat.ip||'VITA')+':'+m[1]+'/';h.append('Connect: ',el('code',u),' (Finder: ⌘K, or any FTP client; PASV).')}}
$('ftpon').onclick=()=>safe('ftpout',async()=>ftp(await run('ftp on '+(+$('ftpp').value))));
$('ftpoff').onclick=()=>safe('ftpout',async()=>ftp(await run('ftp off')));
$('ftps').onclick=()=>safe('ftpout',async()=>ftp(await run('ftp status')));
$('aws').onclick=()=>safe('awout',async()=>out('awout',(await run('awake '+$('awm').value)).reply));
$('awgs').onclick=()=>safe('awout',async()=>out('awout',(await run('awake grace '+(+$('awg').value))).reply));
$('awst').onclick=()=>safe('awout',async()=>out('awout',(await run('awake status')).reply));
$('bri').onchange=()=>safe('briout',async()=>out('briout',(await run('brightness '+$('bri').value)).reply));
$('brg').onclick=()=>safe('briout',async()=>{const r=(await run('brightness get')).reply,m=/brightness=(\d+)/.exec(r);if(m)$('bri').value=m[1];out('briout',r)});
Q('[data-pw]').forEach(b=>b.onclick=()=>run(b.dataset.pw,b.textContent+' the Vita now? Unsaved progress in the running app is lost.').catch(()=>{}));
async function plugins(){const j=await post('/plugins',{op:'list'}),tb=$('plb');tb.replaceChildren();
 j.entries.forEach(e=>{const tr=el('tr'),td=el('td'),nm=e.path.split('/').pop(),op=e.enabled?'disable':'enable';
  if(e.protected)td.append(el('span','protected','hint'));else td.append(btn(e.enabled?'Disable':'Enable',()=>safe('plout',async()=>{
   if(!confirm(op+' '+e.path+' in *'+e.section+'? config.txt is backed up first; takes effect after a restart.'))return;
   const r=await post('/plugins',{op,name:e.path,section:e.section,confirm:true});out('plout',r.log);plugins()}),e.enabled?'d':''));
  tr.append(el('td','*'+e.section,'mono'),el('td',nm,'mono'),el('td',e.enabled?'on':'off',e.enabled?'good':''),td);tb.append(tr)})}
$('plr').onclick=()=>safe('plout',plugins);
// --- crash notifier: poll `crashes`, banner when the newest dump changes (remembered per browser)
async function crashPoll(){if(!stat.connected||document.hidden)return;try{const j=await post('/cmd',{cmd:'crashes'}),n=((j.text||'').match(/psp2core-\S+/)||[])[0];
 if(!n)return;const seen=ls.get('crash_seen',null);if(seen===null){ls.set('crash_seen',n);return}if(n==seen)return;
 const b=$('crashban');b.replaceChildren(el('b','New crash dump: '),el('span',n,'mono'),
  btn('Summarize',()=>{ls.set('crash_seen',n);b.hidden=true;tab('crash');crash(n)}),btn('Dismiss',()=>{ls.set('crash_seen',n);b.hidden=true}));b.hidden=false}catch(e){}}
setInterval(crashPoll,30000);
// --- timers
poll();setInterval(poll,3000);
setInterval(()=>{if(!stat.connected||document.hidden)return;if($('logauto').checked&&!$('logs').hidden)refreshLog();if($('pauto').checked&&!$('perf').hidden)perf()},2000);
setInterval(()=>{if(stat.connected&&!document.hidden&&$('fpsauto').checked&&!$('perf').hidden){fps();if(++fpsTick%2==0&&!$('pauto').checked)perf()}},1000);
setInterval(()=>{if(stat.connected&&!document.hidden)post('/cmd',{cmd:'info'}).catch(()=>{})},30000);
async function ping(){if(!stat.connected||document.hidden||$('hud').hidden)return;try{const j=await post('/cmd',{cmd:'ping'});lat=Math.round(j.rtt_ms);$('hl').textContent='RTT '+lat+' ms'}catch(e){lat=null}}
setInterval(ping,4000);
macros().catch(()=>{});refs().catch(()=>{});
</script></body></html>"""
import vr_tf, vr_extra, vr_uix, vr_uilive, vr_uidev, vr_fm
PAGE = vr_fm.inject(vr_uix.inject(vr_extra.inject(vr_tf.inject(vr_uilive.inject(vr_uidev.inject(PAGE))))))
