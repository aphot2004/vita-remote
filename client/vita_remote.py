#!/usr/bin/env python3
"""vita-remote client (python3 stdlib only).

Talks to plusvita_remote.suprx (SceShell, TCP 5555) on the Vita.

  vita_remote.py --ip 192.168.1.50 --token-file token.txt info
  VITA_IP=192.168.1.50 VITA_TOKEN=... vita_remote.py shot screen.png
  vita_remote.py selftest            # offline protocol round-trip, no Vita needed

Token: --token T | --token-file F | $VITA_TOKEN | $VITA_TOKEN_FILE
(the token is ux0:data/pvremote/token.txt on the Vita, created on first run).

Commands:
  ping | info | fbinfo
  shot [out.png] [--fb 0|1]        480x272 screenshot of whatever is on screen
  btn <a+b+...> [hold_ms]          cross circle square triangle up down left right
                                   l r start select ps none ; hold <= 5000 ms
  touch <x> <y> [hold_ms]          front panel, x 0-959, y 0-543
  mtouch x,y x,y ... [hold_ms]     multi-touch, up to 6 front points (non-blocking)
  rtouch x,y ... [hold_ms]         rear panel, x 0-959, y 0-443, up to 4 points (non-blocking)
  swipe x1 y1 x2 y2 [ms]           front drag, 32-5000 ms (default 300)
  stick l|r <x> <y> [hold_ms]      analog stick, x/y -127..127 (0 = centered)
  btn ...+l2+r2                    L2/R2 = rear-touch corners (60,60)/(900,60), the usual
                                   Vita remap convention; combine freely, e.g. btn l+r2 200
  stream [fps] [scale] | live [fps] [scale] [--seconds N] [--dir D] [--every N] [--window]
                                   continuous low-latency frames (delta-coded); `stream stop`
  latency <btn> [--runs N]         press -> first changed frame, via the stream
  wait-for-screen <ref.ppm|png> [--timeout s] [--threshold t] [--region x,y,w,h]
  imgdiff a b [--threshold t]      (local) mean abs diff / % changed; exit 0 same, 1 differs
                                   (see vr_screen.py; options go after the command)
  record <file>                    interactive: type commands on stdin, input commands are
                                   logged with timing (EOF/'stop' ends)
  replay <file> [speed]            re-send a recording (speed 2 = twice as fast)
  log [n]                          last n log lines (kernel + user)
  launch <TITLEID> [keep]          closes the running app first (no "will close" prompt),
                                   waits for it to exit, launches and checks the app
                                   started (retries once; up to ~20 s);
                                   keep = do not close it. | killapp
  install <ux0:path.vpk> [nopopup] VPK already on the Vita; waits and shows progress
                                   (Vita notification popup if ux0:data/pvremote/popup.on exists)
  istatus                          install progress / result
  crashes | crash [name]           list / parse (on the Vita) ux0:data/psp2core-*.psp2dmp
  apps | applog <TID> [n]          installed apps (+ running) / app log tail (see README)
  uninstall <TID>                  remove a ux0 app (refuses NPXS*, running apps); waits
  brightness [get|0-100]           display brightness
  overlay [status|on|off]          on-screen "REMOTE CONTROL ON" banner (optional overlay module)
  restart | reboot | shutdown      restart and reboot both cold-reset; shutdown = standby
  ftp on [port] [unsafe] [idle=min] | ftp off | ftp status
                                   built-in FTP server (user pv, password = token or
                                   ftp.token); default port 2121, next free up to +10
  netping [host] [n] [port]        TCP-connect RTT from the Vita (min/avg/max/jitter/loss);
                                   host default = this machine. Closed port still counts (RST).
  speedtest [secs] [port]          Vita<->this machine TCP throughput; run `speedserver` first
  speedserver [port]               (local, no Vita) helper for speedtest, default port 5556
  ui [--port 8080] [--ip IP] [--token-file F]
                                   (local) web UI on http://127.0.0.1:8080 (see README)
  perf                             clocks, per-core CPU busy % (cpu_load=c0/c1/c2/c3), gpu_load=n/a,
                                   free memory (SceShell's budget), battery %/temp/volt
  fps [secs 1-10] [--watch] [--count N]
                                   frame rate of the app on screen (framebuffer flips/s, frame
                                   times, hitches, repeated vblanks); --watch = once a second
  threads [pid|app]                threads of the app on screen (or pid): prio, cpu, state,
                                   run time, stack
  appmods [pid|app]                modules loaded in the app on screen (or pid): uid, name,
                                   segment base+size (0=text 1=data); feeds crash --symbols
  fwreal                           real kernel firmware (boot params) vs spoofed user-land
  clock cpu|gpu|bus|xbar <mhz> | clock reset     ranges cpu 41-444, gpu 41-222, bus/xbar 55-222;
                                   out-of-range is clamped; reset = values before first change
  awake on|off|auto|status|grace <sec>
                                   keep the Vita from auto-suspending (auto = while a
                                   client/FTP session is connected + grace, default 300 s;
                                   also while charging; screen still dims)
  sysinfo | storage | wifi | battery | modules
                                   device facts (model, fw user-land vs kernel, uptime; storage
                                   free/total; Wi-Fi signal/channel/IP, no SSID/MAC; battery health;
                                   modules loaded in SceShell). Never prints serial/PSN/account ids.
  doctor                           PASS/WARN/FAIL checks with fix hints: reachability, versions,
                                   config.txt lines, enabled/disable files, boot.log, crash dumps,
                                   Wi-Fi quality + gateway latency, storage space
  test <script.json|.py> [--out DIR] [--record]   run a scripted test, JUnit+HTML report, bug bundle on failure
  golden record|check <dir> [name]  golden screen frames;  monitor [--secs N] [--csv f];  soak <macro> --hours H
  push|pull|ls|cat|rm <path> ...   FTP file tools (rm needs --yes);  savedata backup|restore <TID>  (see vr_sync.py)
  watch-crashes [--interval s] [--elf app.elf] [--module NAME]
                                   print a summary of every new crash dump (pc/lr symbolized
                                   with arm-vita-eabi-addr2line when --elf is given)
  bundle [out.zip]                 info/perf/fps/threads/appmods/log/applog/crash+dump/screenshot/config
                                   in one zip + manifest.json (token never included)
  unlock [status|learn]            unlock the lock screen / wake the screen (plugin does it; learn =
                                   store the current lock screen as reference; see vr_dev.py)
  wait-ready [--timeout s]         wait up to 600 s for the plugin after a reboot, then unlock
  run <vpk> [TITLEID] [--secs N] [--no-launch]
                                   dev loop: unlock, install (local file is uploaded + sha1-verified),
                                   launch, tail the app log, crash summary on a new dump (exit 1)
  session record [--secs N] [--macro F] | session report DIR    session timeline (vr_session.py)
  inputrec start|stop|status|clear|dump | record-from-vita FILE [--secs N]   Vita-side input -> macro
  watch <dir-or-vpk> [TITLEID] [--secs N] [--no-launch]
                                   hot-deploy: on every change of the .vpk run the `run` flow (see vr_watch.py)
  find-image <ref.png> [--threshold t] [--region x,y,w,h]   locate a template on screen (see vr_find.py)
  tap-image <ref.png> [--threshold t] [--region ..] [--timeout s]   find it, touch its centre
  wait-for-image <ref.png> [--timeout s] [--threshold t] [--region ..]   exit 1 on timeout
  plugins list | enable <name> | disable <name> [--section S] [--force] [--backup-dir D]
                                   toggle ur0:tai/config.txt lines over the plugin FTP (backup
                                   in the data dir + ur0:tai/config.txt.bak-<ts>, verified; see vr_tools.py)
  log -f [--app TID] [--grep S] [--regex R] [--level warn|error] [--save F] [--alert R]   live follow (see vr_follow.py)
  crash [name] --symbols <dir|elf> [--dump F] [--no-stack]   symbolized summary + heuristic backtrace (see vr_crash.py)
  crash-history [--limit N] [--json] [--clear --yes]         past crashes by module+offset, counts, first/last seen
  deploy [--user [f]] [--kernel [f]] [--autounlock] [--dry-run]   safe plugin deploy, pure python (see vr_deploy.py)
  install-fresh <vita-ip> [--port 1337] [--dist DIR] [--dry-run]  first-time install over VitaShell FTP
  init <dir> [--name N] [--tid T] [--force]                  scaffold a VitaSDK project wired to this client
  ci [<vpk>] [TID] [--suite D] [--junit F] [--perf P] [--bundle-on-fail]   unattended pipeline, exit codes (docs/CI.md)
"""
import argparse, os, socket, struct, sys, threading, time, zlib

PORT = 5555


class RemoteError(Exception):
    pass


class Client:
    def __init__(self, host, token, port=PORT, timeout=30):
        self.s = socket.create_connection((host, port), timeout=timeout)
        self.f = self.s.makefile("rwb")
        self.host, self.token = host, token       # vr_tools: plugin FTP login, bundle redaction
        try:
            r = self.cmd(f"auth {token}")
        except BaseException:                     # closed/timeout during auth: do not leak the socket
            self.close()
            raise
        if r != "ok":
            self.close()
            raise RemoteError(f"Vita {r[4:]}" if r.startswith("err busy") else "auth failed (wrong token?)")

    def close(self):
        try:
            self.f.close()
        finally:
            self.s.close()

    def line(self):
        raw = self.f.readline()
        if not raw:
            raise RemoteError("connection closed by the Vita")
        return raw.decode("utf-8", "replace").rstrip("\r\n")

    def cmd(self, text):
        if "\n" in text or len(text) > 250:
            raise RemoteError("command line too long or contains a newline")
        self.f.write(text.encode() + b"\n")
        self.f.flush()
        return self.line()

    def ok(self, text):
        r = self.cmd(text)
        if r.startswith("err"):
            raise RemoteError(r)
        return r

    def readn(self, size):
        """read exactly `size` (a decimal string from a reply header) bytes."""
        if not size.isdigit() or len(size) > 9:   # int("-1") would make read() wait for EOF
            raise RemoteError(f"bad length {size!r} from the Vita")
        n = int(size)
        data = self.f.read(n)
        if len(data) != n:
            raise RemoteError(f"short read: {len(data)}/{n}")
        return data

    def blob(self, text, tag):
        head = self.cmd(text).split()
        if len(head) != 2 or head[0] != tag:
            raise RemoteError(" ".join(head))
        return self.readn(head[1])

    def shot(self, fb=None):
        return self.blob("shot" if fb is None else f"shot {fb}", "ppm")

    def log(self, n=50):
        return self.blob(f"log {n}", "log").decode("utf-8", "replace")

    def job(self, text, poll=0.5, out=print):
        """Start a worker-thread job (netping/speedtest) and poll nstatus to its result."""
        self.ok(text)
        last = None
        while True:
            st = self.cmd("nstatus")
            if st != last and st.startswith("run"):
                out(st)
            last = st
            if st.startswith("err"):
                raise RemoteError(st)
            if not st.startswith("run"):
                return st
            time.sleep(poll)

    def text(self, line):
        """Reply is one line, or `text <n>` + n bytes (crashes/crash/apps/applog...)."""
        r = self.cmd(line)
        if r.startswith("text "):
            return self.readn(r[5:].strip()).decode("utf-8", "replace")
        if r.startswith("err"):
            raise RemoteError(r)
        return r + "\n"

    def uninstall(self, tid, poll=1.0, out=print):
        self.ok(f"uninstall {tid}")
        while True:
            st = self.cmd("uninstall status")
            if st.startswith("err"):
                raise RemoteError(st)
            if st.startswith("ok") or st == "idle":
                return st
            time.sleep(poll)

    def install(self, path, poll=1.0, out=print, popup=True):
        self.ok(f"install {path}" + ("" if popup else " nopopup"))
        last = None
        while True:
            st = self.cmd("istatus")
            if st != last:
                out(st)
                last = st
            if st.startswith("err"):
                raise RemoteError(st)
            if st.startswith("ok") or st == "idle":
                return st
            time.sleep(poll)


def ppm_to_png(ppm, path):
    import vr_screen                              # one PPM parser / PNG writer for the whole client
    try:
        if ppm[:2] != b"P6":
            raise vr_screen.ScreenError("not P6")
        w, h, raw = vr_screen.read_image(ppm)
    except vr_screen.ScreenError as e:
        raise RemoteError(f"bad PPM from the Vita ({e})")
    vr_screen.write_png(raw, w, h, path, level=9)


def read_token(args):
    if args.token:
        return args.token.strip()
    path = args.token_file or os.environ.get("VITA_TOKEN_FILE")
    if path:
        with open(path, encoding="utf-8-sig") as f:   # -sig: Notepad-saved token files start with a BOM
            return f.read().strip()
    if os.environ.get("VITA_TOKEN"):
        return os.environ["VITA_TOKEN"].strip()
    return "open"   # no token given: fine when the plugin is in open mode (no token.txt on the Vita)


REAR_KEYS = {"l2": "60,60", "r2": "900,60"}
INPUT_CMDS = ("btn", "touch", "mtouch", "rtouch", "stick", "swipe")


def btn_combo(c, rest, out):
    """btn with l2/r2: those become rear touches (held by the plugin until their deadline,
    non-blocking), the real buttons go in one blocking btn call (or a sleep if none)."""
    names = rest[0].split("+")
    hold = rest[1] if len(rest) > 1 else "100"
    pts = [REAR_KEYS[n] for n in names if n in REAR_KEYS]
    keep = "+".join(n for n in names if n not in REAR_KEYS) or "none"
    c.ok(" ".join(["rtouch"] + pts + [hold]))
    if keep != "none":
        out(c.ok(f"btn {keep} {hold}"))
    else:
        time.sleep(int(hold) / 1000)
        out("ok")


def record(c, path, lines, out=print, clock=time.monotonic):
    """Send each line from `lines`, logging input commands as '<seconds> <line>'."""
    t0 = clock()
    with open(path, "w", encoding="utf-8") as f:
        for line in lines:
            line = line.strip()
            if line == "stop":
                break
            if not line:
                continue
            av = line.split()
            if av[0] in INPUT_CMDS:
                f.write(f"{clock() - t0:.3f} {line}\n")
                f.flush()
            run(c, av[0], av[1:], out=out)


def replay(c, path, speed=1.0, out=print, clock=time.monotonic, sleep=time.sleep):
    t0 = clock()
    with open(path, encoding="utf-8") as f:
        rows = f.readlines()
    for raw in rows:
        t, _, line = raw.strip().partition(" ")
        if not line:
            continue
        wait = float(t) / speed - (clock() - t0)
        if wait > 0:
            sleep(wait)
        av = line.split()
        run(c, av[0], av[1:], out=out)


TEXT_CMDS = ("crashes", "crash", "apps", "applog", "uninstall", "brightness", "threads", "appmods", "fwreal")


def fps_cmd(c, rest, out=print, sleep=time.sleep):
    watch, count, secs = "--watch" in rest, 0, [a for a in rest if a != "--watch"]
    if "--count" in secs:
        i = secs.index("--count")
        count, secs = int(secs[i + 1]), secs[:i] + secs[i + 2:]
    if len(secs) > 1:
        raise RemoteError("usage: fps [secs 1-10] [--watch] [--count N]")
    line = " ".join(["fps"] + (secs or (["1"] if watch else [])))
    n = 0
    while True:
        out(c.ok(line))
        n += 1
        if not watch or (count and n >= count):
            return
        sleep(1)


def run(c, cmd, rest, fb=None, out=print):
    if cmd == "btn" and rest and any(n in REAR_KEYS for n in rest[0].split("+")):
        btn_combo(c, rest, out)
    elif cmd == "record":
        if len(rest) != 1:
            raise RemoteError("usage: record <file>")
        record(c, rest[0], sys.stdin, out=out)
    elif cmd == "replay":
        if not 1 <= len(rest) <= 2:
            raise RemoteError("usage: replay <file> [speed]")
        replay(c, rest[0], float(rest[1]) if len(rest) > 1 else 1.0, out=out)
    elif cmd == "shot":
        path = rest[0] if rest else "vita.png"
        ppm_to_png(c.shot(fb), path)
        out(f"saved {path}")
    elif cmd in ("stream", "live", "latency", "wait-for-screen"):
        import vr_screen
        try:
            vr_screen.run(c, cmd, rest, fb, out)
        except vr_screen.ScreenError as e:
            raise RemoteError(str(e))
    elif cmd in ("find-image", "tap-image", "wait-for-image"):
        import vr_find
        try:
            vr_find.run(c, cmd, rest, fb, out)
        except vr_find.ScreenError as e:
            raise RemoteError(str(e))
    elif cmd == "watch":
        import vr_watch
        try:
            vr_watch.run(c, rest, out)
        except vr_watch.vr.RemoteError as e:       # vr_watch imports its own copy of this module when run as a script
            raise RemoteError(str(e))
    elif cmd == "log" and ("-f" in rest or "--follow" in rest):
        import vr_follow
        try:
            vr_follow.run(c, rest, out)
        except vr_follow.FollowError as e:
            raise RemoteError(str(e))
    elif cmd == "log":
        out(c.log(int(rest[0]) if rest else 50), end="")
    elif cmd == "crash" and any(a.startswith("--") for a in rest):
        import vr_crash
        try:
            vr_crash.run(c, rest, out)
        except vr_crash.CrashError as e:
            raise RemoteError(str(e))
    elif cmd == "install":
        if len(rest) not in (1, 2) or rest[1:] not in ([], ["nopopup"]):
            raise RemoteError("usage: install ux0:path/file.vpk [nopopup]")
        c.install(rest[0], out=out, popup=not rest[1:])
    elif cmd == "uninstall" and rest and rest[0] != "status":
        out(c.uninstall(rest[0], out=out))
    elif cmd in TEXT_CMDS:
        out(c.text(" ".join([cmd] + rest)), end="")
    elif cmd in ("sysinfo", "storage", "wifi", "battery", "modules", "doctor"):
        import vr_info
        vr_info.run(c, cmd, rest, out)
    elif cmd in ("record-video", "ab", "ab-run", "profile", "lagcheck"):
        import vr_extra
        try:
            vr_extra.run(c, cmd, rest, out)
        except vr_extra.ExtraError as e:
            raise RemoteError(str(e))
    elif cmd in ("session", "inputrec", "record-from-vita"):
        import vr_session
        vr_session.run(c, cmd, rest, out)
    elif cmd in ("watch-crashes", "bundle", "plugins"):
        import vr_tools
        vr_tools.run(c, cmd, rest, out)
    elif cmd in ("test", "golden", "monitor", "soak"):
        import vr_test
        vr_test.run(c, cmd, rest, out)
    elif cmd in ("push", "pull", "ls", "cat", "rm", "savedata"):
        import vr_sync
        vr_sync.run(c, cmd, rest, out)
    elif cmd == "run":
        import vr_dev, vr_tools
        try:
            vr_dev.run_dev(c, rest, out)
        except vr_tools.ToolError as e:
            raise RemoteError(str(e))
    elif cmd == "netping":
        me = c.s.getsockname()[0]
        host = socket.gethostbyname(rest[0]) if rest else me
        out(c.job(" ".join(["netping", host] + rest[1:]), out=out))
    elif cmd == "speedtest":
        secs = rest[0] if rest else "5"
        port = rest[1] if len(rest) > 1 else str(SPEED_PORT)
        out(c.job(f"speedtest {c.s.getsockname()[0]} {port} {secs}", out=out))
    elif cmd == "fps":
        fps_cmd(c, rest, out)
    elif cmd in ("perf", "clock", "nstatus", "nstop", "ping", "info", "fbinfo", "istatus", "killapp", "restart", "reboot",
                 "shutdown", "unlock", "btn", "touch", "mtouch", "rtouch", "swipe", "stick", "launch", "ftp", "awake", "overlay"):
        out(c.ok(" ".join([cmd] + rest)))
    else:
        raise RemoteError(f"unknown command {cmd!r}")


# ------------------------------------------------------------ speedserver ----
SPEED_PORT = 5556


def speedserver(port=SPEED_PORT, ready=None, stop=None):
    """Helper for `speedtest`: first byte 'D' = send data until the peer closes,
    'U' = read until the peer closes. Serves until `stop` (an Event) or Ctrl-C."""
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("", port))
    srv.listen(4)
    srv.settimeout(0.5)
    if ready:
        ready(srv.getsockname()[1])

    def handle(k):
        try:
            k.settimeout(10)
            mode = k.recv(1)
            if mode == b"D":
                blob = b"\x5a" * 65536
                while True:
                    k.sendall(blob)
            elif mode == b"U":
                while k.recv(65536):
                    pass
        except OSError:
            pass
        finally:
            k.close()

    while not (stop and stop.is_set()):
        try:
            k, _ = srv.accept()
        except socket.timeout:
            continue
        threading.Thread(target=handle, args=(k,), daemon=True).start()
    srv.close()


# ---------------------------------------------------------------- selftest ----
class FakeVita(threading.Thread):
    """In-process stand-in for the plugin, speaking the same line protocol."""

    def __init__(self, token):
        super().__init__(daemon=True)
        self.token = token
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(5)
        self.port = self.srv.getsockname()[1]
        self.seen = []
        self.polls = 0

    def run(self):
        while True:
            try:
                cs, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(cs,), daemon=True).start()   # up to 3 clients, like the plugin

    def handle(self, cs):
        try:
            with cs, cs.makefile("rwb") as f:
                self.serve(f)
        except OSError:          # client went away mid-write
            pass

    def serve(self, f):
        wl, streaming = threading.Lock(), threading.Event()

        def send(s, blob=b""):
            with wl:
                f.write(s.encode() + b"\n" + blob)
                f.flush()

        def frames(w, h):        # first frame = full picture, then "unchanged" every 30 ms
            import vr_ui, vr_screen
            p = vr_screen._encode(bytes(w * h * 3), vr_ui.FAKE_FRAME(w, h))
            try:
                while streaming.is_set():
                    with wl:
                        f.write(b"F\0" + struct.pack("<I", len(p)) + p)
                        f.flush()
                    p = b""
                    time.sleep(0.03)
            except (OSError, ValueError):
                pass
        if f.readline().decode().strip() != f"auth {self.token}":
            return send("err auth")
        send("ok")
        for raw in iter(f.readline, b""):
            line = raw.decode().strip()
            self.seen.append(line)
            av = line.split() or [""]
            cmd = av[0]
            if cmd == "stream" and av[1:] == ["stop"]:
                was = streaming.is_set()
                streaming.clear()
                send("ok stream stopped" if was else "ok stream not running")
            elif cmd == "stream":
                w, h = 480 // int(av[2]), 272 // int(av[2])
                send(f"stream {w} {h} {av[1]} {av[2]}")
                streaming.set()
                threading.Thread(target=frames, args=(w, h), daemon=True).start()
            elif cmd == "ping":
                send("pong")
            elif cmd == "quit":
                return send("bye")
            elif cmd == "shot":
                ppm = b"P6\n480 272\n255\n" + bytes(range(256)) * (480 * 272 * 3 // 256)
                send(f"ppm {len(ppm)}", ppm)
            elif cmd == "log":
                text = b"[1.000 K] kernel line\n[2.000 U] user line\n"
                send(f"log {len(text)}", text)
            elif cmd in INPUT_CMDS and len(av) >= 2:
                send("ok")
            elif cmd == "launch":
                ok = len(av[1]) == 9 if len(av) == 2 else (len(av) == 3 and av[2] == "keep")
                if ok and av[1] == "NOSTART00":
                    send("err launch not started")
                else:
                    send("ok" if ok else "err usage: launch <TITLEID (9 chars A-Z0-9)> [keep]")
            elif cmd in ("killapp", "restart", "reboot", "shutdown", "nstop"):
                send("ok")
            elif cmd == "info":
                send("info version=2.0 fw=3.65 battery=80")
            elif cmd == "fbinfo":
                send("fbinfo 0:pid=0x1 | 1:err=0x80000000")
            elif cmd == "install":
                good = av[2:] in ([], ["nopopup"]) and len(av) >= 2 and av[1].startswith("ux0:") and av[1].endswith(".vpk") \
                    and ".." not in av[1]
                self.polls = 0
                send("ok started" if good else "err bad path (ux0:..., no '..', ends .vpk)")
            elif cmd == "ftp":
                sub = av[1:] or [""]
                fport = int(os.environ.get("VR_FAKE_FTP_PORT") or 2122)    # a tools/fake_ftpd.py port (Files tab selftest)
                if sub[0] == "on":
                    self.ftp = True
                    send(f"ok ftp port={fport} user=pv unsafe=0 idle_min=15")
                elif sub[0] == "off":
                    send("ok ftp off" if getattr(self, "ftp", False) else "ok ftp already off")
                    self.ftp = False
                elif sub[0] == "status":
                    on = getattr(self, "ftp", False)
                    send(f"ftp state={'on' if on else 'off'} port={fport if on else 0} client=0 "
                         "unsafe=0 idle_min=15 idle_left_s=900")
                else:
                    send("err ftp usage: ftp on [port] [unsafe] [idle=min] | off | status")
            elif cmd == "overlay":
                send(f"ok overlay={'off' if av[1:] == ['off'] else 'on'} module=configured (banner updates within ~2 s)")
            elif cmd == "awake":
                mode = av[1] if len(av) > 1 else "status"
                tail = "thread=ok power=ac battery=80 charging=1"
                if mode in ("on", "off", "auto"):
                    send(f"ok awake mode={mode} active=1 sessions=1 grace_s=300 {tail}")
                elif mode == "status":
                    send(f"awake mode=auto active=1 sessions=1 grace_s=300 {tail}")
                elif mode == "grace" and len(av) == 3 and av[2].isdigit() and int(av[2]) <= 3600:
                    send(f"ok awake mode=auto active=1 sessions=1 grace_s={av[2]} {tail}")
                else:
                    send("err usage: awake on|off|auto|status")
            elif cmd in ("netping", "speedtest"):
                self.njob = cmd
                self.npoll = 0
                send("ok started")
            elif cmd == "nstatus":
                self.npoll += 1
                if self.npoll < 2:
                    send("run ping  1/3")
                elif self.njob == "netping":
                    send("ok ping host=1.2.3.4 port=80 sent=3 recv=3 loss_pct=0 rtt_us min=900 avg=1000 max=1100 jitter=100")
                else:
                    send("ok speed host=1.2.3.4 port=5556 secs=1 down_kbps=9000 up_kbps=8000")
            elif cmd == "fps":
                ok = len(av) == 1 or (len(av) == 2 and av[1].isdigit() and 1 <= int(av[1]) <= 10)
                send("fps 59.9 pid=0x40010003 title=ABCD12345 window_ms=1000 flips=60 frame_ms avg=16.68 "
                     "worst=33.36 hitches=1 repeated_vblanks=0 setfb=60 src=vblank" if ok else "err usage: fps [secs 1-10]")
            elif cmd == "threads":
                t = (b"threads pid=0x40010003 n=2 total=2\nuid        prio cpu aff  state    run_ms     preempt  "
                     b"stack      stack_sz name\n0x40010005  160   0 0x01 run            1234       10 0x81000000 0x040000 main\n"
                     b"0x40010007  191   1 0x02 wait             12        3 0x81100000 0x004000 audio\n")
                send(f"text {len(t)}", t)
            elif cmd == "appmods":
                t = (b"appmods pid=0x40010003 n=2 total=2\nuid        name segments(base+size, 0=text 1=data)\n"
                     b"0x40010011 eboot.bin 81000000+20000 81100000+1000\n0x40010013 SceLibKernel 8a000000+8000\n")
                send(f"text {len(t)}", t)
            elif cmd == "fwreal":
                send("fwreal kernel=3.65 kernel_raw=0x03650011 factory=3.60 factory_raw=0x03600011 user=3.73 "
                     "user_raw=0x03730011 spoofed=yes")
            elif cmd in ("sysinfo", "storage", "wifi", "battery", "modules"):
                t = {"sysinfo": b"sysinfo model=vita model_code=0x10000 fw_user=3.73 fw_user_raw=0x03730011 fw_kernel=3.65 enso=yes taihen=yes uptime_s=900 plugin=2.0\n",
                     "storage": b"storage ux0_card=sd2vita\ndev=ux0: total=64000000000 free=32000000000 used_pct=50\ndev=ur0: total=1000000000 free=900000000 used_pct=10\n",
                     "wifi": b"wifi link=1 rssi_dbm=-50 signal_pct=80 quality=3 channel=6 band=2.4 ip=127.0.0.1 gateway=127.0.0.1\n",
                     "battery": b"battery pct=80 charging=1 low=0 time_min=-1 temp_c=30.12 volt_mv=4000 cycles=9 health_pct=90 remain_mah=1500 full_mah=2000\n",
                     "modules": b"modules count=2\nmodule=SceShell\nmodule=plusvita_remote\n"}[cmd]
                send(f"text {len(t)}", t)
            elif cmd == "perf":
                send("perf cpu_mhz=333 bus_mhz=222 gpu_mhz=111 xbar_mhz=111 cpu_load=12/40/3/-1 gpu_load=n/a mem_user_free=1 "
                     "mem_cdram_free=2 mem_phycont_free=3 batt_pct=80 charging=1 temp_c=30.12 volt_mv=4000 cycles=9")
            elif cmd == "clock":
                ok = len(av) == 2 and av[1] == "reset" or (len(av) == 3 and av[1] in ("cpu", "gpu", "bus", "xbar"))
                send("ok clock" if ok else "err usage: clock cpu|gpu|bus|xbar <mhz> | clock reset")
            elif cmd == "crashes":
                t = b"psp2core-2026-11-26-10-00-00-ABCD12345.psp2dmp 1234 2026-11-26 10:00\n" + getattr(self, "crash_extra", b"")
                send(f"text {len(t)}", t)
            elif cmd in ("apps", "applog", "crash"):
                t = {"apps": b"ABCD12345 Test Game running\nPCSE00001 Other App\n",
                     "applog": b"source: ux0:data/ABCD12345/log.txt\nhello from app\n",
                     "crash": b"thread main pc=eboot.bin+0x1234 lr=eboot.bin+0x1200\n"}[cmd]
                send(f"text {len(t)}", t)
            elif cmd == "inputrec":
                ev = [b"0 0 128 128 128 128\n", b"100 4000 128 128 128 128\n", b"300 0 128 128 128 128\n",
                      b"400 0 128 128 128 128 200 300\n", b"500 0 128 128 128 128\n"]
                if av[1:2] == ["dump"]:
                    frm = int(av[2]) if len(av) > 2 else 0
                    nxt = min(len(ev), frm + 2 if frm == 0 else len(ev))      # two pages
                    t = f"inputrec_dump from={frm} next={nxt} events={len(ev)} end_ms=600 state=stopped\n".encode() \
                        + b"".join(ev[frm:nxt])
                    send(f"text {len(t)}", t)
                elif av[1:] in (["start"], ["stop"], ["status"], ["clear"]):
                    send({"start": "ok inputrec started max_events=20000 max_s=600 touch=yes"}.get(av[1],
                         ("ok inputrec stopped" if av[1] == "stop" else "inputrec") +
                         " state=stopped events=5 dur_ms=600 samples=36 intercepted=0 read_errs=0 full=0 auto_stopped=0 touch=yes"))
                else:
                    send("err usage: inputrec start|stop|status|dump [from]|clear")
            elif cmd == "unlock":
                send("unlock ref=yes state=unlocked auto=off" if av[1:] == ["status"] else "ok unlocked tries=1")
            elif cmd == "brightness":
                send("ok brightness=50 raw=32768 max=65536" if av[1:] in ([], ["get"]) else "ok brightness=" + av[1])
            elif cmd == "uninstall":
                self.polls = getattr(self, "polls", 0) + 1
                send("ok started" if av[1:] != ["status"] else "ok uninstalled ABCD12345")
            elif cmd == "istatus":
                self.polls += 1
                send("run extract 1/2" if self.polls < 2 else "ok installed ABCD12345")
            else:
                send("err unknown command")


def _odd_reply_selftest():
    """Regression: hostile/odd replies raise RemoteError (no hang on `text -5`), auth failure closes the socket."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0)); srv.listen(4)
    replies = [b"ok\ntext -5\n", b"ok\nlog abc\n", b"ok\nppm 99999\nxx", b""]

    def serve():
        for r in replies:
            k, _ = srv.accept()
            k.recv(256)
            if r:
                k.sendall(r[:3]); k.recv(256); k.sendall(r[3:])
                if b"ppm" not in r:               # keep it open until the client gives up (a hang = timeout);
                    k.recv(256)                   # the truncated ppm must be closed to be detectable
            k.close()
    threading.Thread(target=serve, daemon=True).start()
    port = srv.getsockname()[1]
    for call in (lambda c: c.text("crashes"), lambda c: c.log(5), lambda c: c.shot()):
        c = Client("127.0.0.1", "t", port=port, timeout=5)
        try:
            call(c); raise AssertionError("odd reply accepted")
        except RemoteError:
            pass
        finally:
            c.close()
    import gc, warnings
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always", ResourceWarning)
        try:
            Client("127.0.0.1", "t", port=port, timeout=5); raise AssertionError("closed auth accepted")
        except RemoteError:
            pass
        gc.collect()
    assert not [x for x in w if issubclass(x.category, ResourceWarning)], "socket leaked on failed auth"
    srv.close()


def selftest():
    import shutil, tempfile
    _odd_reply_selftest()
    home, old_home = tempfile.mkdtemp(), os.environ.get("VITA_REMOTE_HOME")
    os.environ["VITA_REMOTE_HOME"] = home          # crash history etc. never touch the real data dir
    token = "0123456789abcdef0123456789abcdef"
    fake = FakeVita(token)
    fake.start()
    lines = []
    out = lambda *a, end="\n": lines.append(" ".join(map(str, a)) + end)

    c = Client("127.0.0.1", token, port=fake.port, timeout=5)
    assert c.ok("ping") == "pong"
    with tempfile.TemporaryDirectory() as d:
        png = os.path.join(d, "s.png")
        run(c, "shot", [png], out=out)
        data = open(png, "rb").read()
        assert data[:8] == b"\x89PNG\r\n\x1a\n"
        assert struct.unpack(">II", data[16:24]) == (480, 272)
        idat_len = struct.unpack(">I", data[33:37])[0]
        assert data[37:41] == b"IDAT"
        assert len(zlib.decompress(data[41:41 + idat_len])) == 272 * (1 + 480 * 3)
    run(c, "btn", ["cross+up", "150"], out=out)
    run(c, "crashes", [], out=out)
    assert "psp2core-" in lines[-1] and lines[-1].endswith("\n")
    run(c, "brightness", ["get"], out=out)
    assert lines[-1].startswith("ok brightness=50")
    run(c, "uninstall", ["ABCD12345"], out=out)
    assert lines[-1].startswith("ok uninstalled")
    run(c, "unlock", ["status"], out=out)
    assert "state=unlocked" in lines[-1]
    run(c, "run", ["ux0:data/x.vpk", "--secs", "0"], out=out)       # unlock check, install, launch, tail
    assert any("ok installed" in l for l in lines) and any("hello from app" in l for l in lines)
    run(c, "touch", ["100", "200", "300"], out=out)
    run(c, "mtouch", ["10,20", "300,400", "200"], out=out)
    run(c, "rtouch", ["60,60", "100"], out=out)
    run(c, "swipe", ["100", "400", "800", "400", "300"], out=out)
    run(c, "stick", ["l", "0", "-127", "500"], out=out)
    run(c, "btn", ["l+r2", "200"], out=out)       # -> rtouch 900,60 200 ; btn l 200
    run(c, "btn", ["l2+r2", "10"], out=out)       # rear only
    with tempfile.TemporaryDirectory() as d:
        rec = os.path.join(d, "r.txt")
        record(c, rec, ["btn cross", "ping", "", "swipe 1 2 3 4", "stop", "btn up"], out=out)
        got = [l.split(" ", 1)[1] for l in open(rec).read().splitlines()]
        assert got == ["btn cross", "swipe 1 2 3 4"], got      # ping is not an input command
        mark = len(fake.seen)
        replay(c, rec, 1000.0, out=out)
        assert fake.seen[mark:] == ["btn cross", "swipe 1 2 3 4"], fake.seen[mark:]
    run(c, "log", ["2"], out=out)
    assert "kernel line" in "".join(lines) and "user line" in "".join(lines)
    for cmd, rest in (("launch", ["ABCD12345"]), ("launch", ["ABCD12345", "keep"]),
                      ("killapp", []), ("info", []), ("fbinfo", [])):
        run(c, cmd, rest, out=out)
    for bad in (["ABCD12345", "bogus"], ["NOSTART00"]):
        try:
            run(c, "launch", bad, out=out)
            raise AssertionError("launch error not raised")
        except RemoteError as e:
            assert bad[0] != "NOSTART00" or "not started" in str(e)
    run(c, "install", ["ux0:data/x.vpk"], out=out)
    assert any("ok installed ABCD12345" in l for l in lines)
    run(c, "install", ["ux0:data/x.vpk", "nopopup"], out=out)
    for bad in (lambda: run(c, "install", ["ux0:../x.vpk"], out=out), lambda: c.ok("bogus")):
        try:
            bad()
            raise AssertionError("bad request accepted")
        except RemoteError:
            pass
    run(c, "ftp", ["on", "2121"], out=out)
    assert lines[-1].startswith("ok ftp port=2122")
    run(c, "ftp", ["status"], out=out)
    assert "state=on port=2122" in lines[-1]
    run(c, "ftp", ["off"], out=out)
    assert lines[-1].strip() == "ok ftp off"
    run(c, "overlay", ["off"], out=out)
    assert lines[-1].startswith("ok overlay=off")
    run(c, "awake", ["status"], out=out)
    assert lines[-1].startswith("awake mode=auto")
    run(c, "awake", ["off"], out=out)
    run(c, "awake", ["grace", "600"], out=out)
    assert "grace_s=600" in lines[-1]
    for bad in (["ftp", "bogus"], ["awake", "bogus"], ["awake", "grace", "99999"]):
        try:
            run(c, bad[0], bad[1:], out=out)
            raise AssertionError("bad request accepted")
        except RemoteError:
            pass
    for p in ("restart", "reboot", "shutdown"):
        run(c, p, [], out=out)
    run(c, "perf", [], out=out)
    assert "cpu_mhz=" in lines[-1] and "cpu_load=12/40/3/-1" in lines[-1]
    for k in ("sysinfo", "storage", "wifi", "battery", "modules"):
        run(c, k, [], out=out)
    import vr_info
    vr_info.selftest()
    rr = vr_info.gather(c, ping=False)
    assert rr["sysinfo"]["fw_user"] == "3.73" and rr["storage"]["devs"][0]["dev"] == "ux0:" and rr["wifi"]["quality"] == "3"
    assert rr["modules"] == ["SceShell", "plusvita_remote"] and rr["battery"]["cycles"] == "9"
    run(c, "fps", [], out=out)
    assert lines[-1].startswith("fps 59.9") and "worst=" in lines[-1]
    fps_cmd(c, ["2", "--watch", "--count", "2"], out=out, sleep=lambda s: None)
    assert lines[-1].startswith("fps ") and lines[-2].startswith("fps ")
    run(c, "threads", ["0x40010003"], out=out)
    assert "main" in lines[-1] and "total=2" in lines[-1]
    run(c, "appmods", ["app"], out=out)
    assert "eboot.bin 81000000+20000 81100000+1000" in lines[-1]
    run(c, "fwreal", [], out=out)
    assert "kernel=3.65" in lines[-1] and "spoofed=yes" in lines[-1]
    for bad in (["fps", "99"], ["fps", "1", "2"]):
        try:
            run(c, bad[0], bad[1:], out=out)
            raise AssertionError("bad fps accepted")
        except RemoteError:
            pass
    run(c, "clock", ["gpu", "166"], out=out)
    run(c, "clock", ["reset"], out=out)
    try:
        run(c, "clock", ["bogus", "1"], out=out)
        raise AssertionError("bad clock accepted")
    except RemoteError:
        pass
    run(c, "netping", ["127.0.0.1", "3"], out=out)
    assert "loss_pct=0" in lines[-1] and "jitter=" in lines[-1]
    # speedserver round trip, both directions, against the real helper
    stop, ports = threading.Event(), []
    threading.Thread(target=speedserver, args=(0, ports.append, stop), daemon=True).start()
    while not ports:
        time.sleep(0.01)
    for mode in (b"D", b"U"):
        k = socket.create_connection(("127.0.0.1", ports[0]), timeout=5)
        k.sendall(mode)
        if mode == b"D":
            assert len(k.recv(65536)) > 0
        else:
            k.sendall(b"x" * 100000)
        k.close()
    stop.set()
    run(c, "speedtest", ["1"], out=out)
    assert "down_kbps=" in lines[-1]
    assert c.cmd("quit") == "bye"
    c.close()
    for want in ("btn cross+up 150", "touch 100 200 300", "mtouch 10,20 300,400 200",
                 "rtouch 900,60 200", "btn l 200", "rtouch 60,60 900,60 10",
                 "swipe 100 400 800 400 300", "stick l 0 -127 500", "install ux0:data/x.vpk", "istatus",
                 "launch ABCD12345 keep", "perf", "fps", "fps 2", "threads 0x40010003", "clock gpu 166", "clock reset", "netping 127.0.0.1 3",
                 f"speedtest 127.0.0.1 {SPEED_PORT} 1",
                 "ftp on 2121", "ftp off", "awake off"):
        assert want in fake.seen, want
    try:
        Client("127.0.0.1", "wrong-token-wrong-token", port=fake.port, timeout=5)
        raise AssertionError("wrong token accepted")
    except RemoteError:
        pass
    import vr_tools, zipfile
    with tempfile.TemporaryDirectory() as d:          # bundle against FakeVita, FTP unavailable
        c = Client("127.0.0.1", token, port=fake.port, timeout=5)
        man = vr_tools.bundle(c, [os.path.join(d, "b.zip")], out=out)
        c.close()
        z = zipfile.ZipFile(os.path.join(d, "b.zip"))
        assert {"info.txt", "perf.txt", "log.txt", "crashes.txt", "crash-summary.txt", "screenshot.png",
                "manifest.json"} <= set(z.namelist()) and "ftp" in man["errors"], (z.namelist(), man)
        assert all(token.encode() not in z.read(n) for n in z.namelist())
    vr_tools.selftest()
    import vr_sync, vr_test
    vr_sync.selftest()
    c = Client("127.0.0.1", token, port=fake.port, timeout=5)
    vr_test.selftest(c)
    import vr_extra
    vr_extra.selftest(c)
    import vr_session
    jp, vr_extra.JOB_POLL = vr_extra.JOB_POLL, 0.05
    vr_session.selftest(c, fake)
    vr_extra.JOB_POLL = jp
    import vr_find, vr_watch, vita_api, vr_portable
    vr_portable.selftest()
    vr_find.selftest()
    vr_find.runner_selftest(c)
    vr_watch.selftest(c)
    vita_api.selftest(fake.port, token)
    import vr_cli, vr_crash, vr_follow, vr_deploy, vr_init, vr_ci
    vr_cli.selftest()
    vr_crash.selftest()
    vr_follow.selftest()
    vr_deploy.selftest()
    vr_init.selftest()
    print(vr_ci.selftest(c))
    lines.clear()
    run(c, "log", ["-f", "--tail", "5", "--secs", "0.3", "--interval", "0.2", "--no-color"], out=out)      # ring: kernel+user line
    assert any("kernel line" in l for l in lines) and any("user line" in l for l in lines), lines
    lines.clear()
    run(c, "log", ["-f", "--app", "ABCD12345", "--grep", "HELLO", "--secs", "0.2", "--interval", "0.2"], out=out)
    assert any("hello from app" in l for l in lines)
    try:
        run(c, "log", ["-f", "--bogus"], out=out)
        raise AssertionError("bad log -f option accepted")
    except RemoteError:
        pass
    lines.clear()
    run(c, "crash", ["--symbols", home, "--no-stack"], out=out)                                           # summary + history record
    assert any("thread main pc=" in l for l in lines) and any("crash history:" in l for l in lines), lines
    assert len(vr_crash.History().rows()) >= 1
    c.close()
    import vr_ui
    vr_ui.selftest(fake.port, token)
    import subprocess       # regression: helper-module RemoteError once escaped main() as a traceback (double-loaded module)
    r = subprocess.run([sys.executable, os.path.abspath(__file__), "--ip", "127.0.0.1", "--port", str(fake.port), "--token", token,
                        "rm", "--yes", "ux0:data/pvremote/x"], capture_output=True, text=True, timeout=30)
    assert "Traceback" not in r.stderr and "protected" in r.stderr and r.returncode != 0, r.stderr
    fake.srv.close()
    import vr_screen
    vr_screen.selftest()
    os.environ.pop("VITA_REMOTE_HOME", None) if old_home is None else os.environ.__setitem__("VITA_REMOTE_HOME", old_home)
    shutil.rmtree(home, ignore_errors=True)
    print("selftest OK: auth, ping, shot->png, btn, touch, mtouch/rtouch/swipe/stick, l2/r2 combos, record/replay, log, launch, killapp, info, fbinfo, "
          "install+istatus, bad path, unknown cmd, launch keep, ftp on/status/off, awake, "
          "restart/reboot/shutdown, perf/clock, fps/threads, netping, speedserver+speedtest, "
          "unlock/run dev loop, deploy/install-fresh/init/ci/crash/log -f, quit, bad token, web ui (all panels, whitelist/confirm/host/origin guards, macros, refs, latency, tests & files tab, test runner/golden/monitor/soak, push/pull/rm/savedata)")


def main():
    if sys.argv[1:2] == ["selftest"]:
        if not os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "tools", "fake_ftpd.py")):
            import vr_portable, vr_launch      # pip-installed: full selftest needs the source checkout (tools/, examples/)
            vr_portable.selftest(); vr_launch.selftest()
            return print("installed smoke test OK (full selftest: run `python3 client/vita_remote.py selftest` from a source checkout)")
        return selftest()
    import vr_cli
    ec = vr_cli.dispatch(sys.argv[1:])        # deploy, ci, init, install-fresh, crash-history, crash --dump
    if ec is not None:
        sys.exit(ec)
    if sys.argv[1:2] == ["imgdiff"]:
        import vr_screen
        sys.exit(vr_screen.imgdiff_main(sys.argv[2:]))
    if sys.argv[1:2] == ["ui"]:
        import vr_ui
        return vr_ui.main(sys.argv[2:])
    if sys.argv[1:2] == ["speedserver"]:
        port = int(sys.argv[2]) if len(sys.argv) > 2 else SPEED_PORT
        print(f"speedserver on :{port} (Ctrl-C to stop)")
        try:
            speedserver(port)
        except KeyboardInterrupt:
            pass
        return
    if sys.argv[1:2] == ["wait-ready"]:      # must work while the plugin is still down
        import vr_dev
        a = argparse.ArgumentParser()
        a.add_argument("--ip", default=os.environ.get("VITA_IP"))
        a.add_argument("--token")
        a.add_argument("--token-file")
        a.add_argument("--timeout", default="600")
        a.add_argument("cmd")
        a, extra = a.parse_known_args()
        if not a.ip:
            sys.exit("no address: use --ip or VITA_IP")
        tok = read_token(a)
        try:
            return vr_dev.wait_ready(lambda: Client(a.ip, tok, timeout=10), ["--timeout", a.timeout])
        except (RemoteError, OSError) as e:
            sys.exit(str(e))
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ip", default=os.environ.get("VITA_IP"), help="Vita IP (or $VITA_IP)")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--token")
    ap.add_argument("--token-file")
    ap.add_argument("--fb", type=int, choices=(0, 1), help="shot: framebuffer index (default auto)")
    ap.add_argument("command")
    ap.add_argument("args", nargs="*")
    a, extra = ap.parse_known_args()      # vr_screen options (--timeout ...) follow the command
    a.args += extra
    if a.command in ("watch-crashes", "bundle", "plugins", "test", "monitor", "soak", "golden", "push", "pull", "rm", "savedata",
                     "record-video", "ab", "ab-run", "profile", "lagcheck", "session", "inputrec", "record-from-vita",
                     "watch", "find-image", "tap-image", "wait-for-image", "log", "crash"):   # options with values: keep order
        a.args = sys.argv[sys.argv.index(a.command) + 1:]
    if not a.ip:
        sys.exit("no address: use --ip or VITA_IP")
    try:
        c = Client(a.ip, read_token(a), port=a.port)
    except (RemoteError, OSError) as e:
        sys.exit(str(e))
    try:
        run(c, a.command, a.args, fb=a.fb, out=lambda *x, end="\n": print(*x, end=end))
        try:
            c.cmd("quit")
        except (RemoteError, OSError):
            pass
    except (RemoteError, OSError, ValueError) as e:     # ValueError: `log abc`, `replay f x` -> message, not a traceback
        sys.exit(str(e))
    finally:
        c.close()


if __name__ == "__main__":
    # Helper modules do `import vita_remote`; running this file as __main__ would load a SECOND copy with a different
    # RemoteError class, so their errors escaped main()'s handler as tracebacks. Re-enter through the imported module.
    import vita_remote as _vr
    _vr.main()
