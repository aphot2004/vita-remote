#!/usr/bin/env python3
"""Pure-python (stdlib) deploy and first-time install; OS-agnostic port of tools/deploy.sh and tools/install-fresh.sh.

  deploy [--user [file]] [--kernel [file]] [--autounlock] [--dry-run]
      Safe deploy of the plugin modules to a RUNNING Vita (needs --ip/--token-file like every command).
      default = --user with dist/plusvita_remote.suprx; --kernel = dist/plusvita_remote_kernel.skprx;
      --autounlock creates ux0:data/pvremote/autounlock.on; --dry-run = parse, lock, hash, print the plan, no network.
      Same safety as the bash script: one deploy at a time (lock dir, stale pid reclaimed), backup of what is on the
      device first (non-empty, kept with a timestamp in <data dir>/backups), every upload read back and compared by
      sha1, a bad upload is restored from the backup once and then it stops WITHOUT rebooting, exactly one reboot,
      up to 10 min for the plugin, unlock, `info`. NEVER retries a failed step: it prints the recovery steps.
      Exit: 0 ok, 2 failed (recovery text printed), 64 bad argument, 66 file missing/empty, 69 plugin unreachable
      (nothing changed), 75 another deploy is running.
  install-fresh <vita-ip> [--port 1337] [--dist DIR] [--dry-run]
      First-time install over VitaShell FTP (start VitaShell, press SELECT): uploads the skprx/suprx to ur0:tai/,
      backs up and appends to config.txt (idempotent), creates ux0:data/pvremote/enabled (+ ur0 mirror). Exit 0 ok, 1 error.
"""
import argparse, ftplib, hashlib, io, os, shutil, socket, subprocess, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vr_paths

REPO = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # frozen app: bundled dist/
USER_NAME, KERNEL_NAME = "plusvita_remote.suprx", "plusvita_remote_kernel.skprx"
U_DEV, K_DEV = "/ur0:/tai/" + USER_NAME, "/ur0:/tai/" + KERNEL_NAME
AUTO_DEV = "/ux0:/data/pvremote/autounlock.on"


class DeployError(Exception):
    """A step failed: message + recovery text are printed, exit 2."""


class Usage(Exception):
    pass


# --------------------------------------------------------------------- lock ----
def pid_alive(pid):
    if sys.platform == "win32":                   # os.kill(pid, 0) would TERMINATE the process on Windows
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, 0, pid)       # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return bool(ok) and code.value == 259                           # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Busy(Exception):
    def __init__(self, pid):
        super().__init__(pid)
        self.pid = pid


class Lock:
    """mkdir is atomic; a lock whose pid is dead (or missing) is stale and reclaimed. A live lock is left alone."""

    def __init__(self, path=None):
        self.path = path or os.environ.get("DEPLOY_LOCK") or os.path.join(tempfile.gettempdir(), "vita-deploy.lock")
        self.held = False

    def acquire(self):
        try:
            os.mkdir(self.path)
        except FileExistsError:
            try:
                with open(os.path.join(self.path, "pid")) as f:
                    pid = int(f.read().strip())
            except (OSError, ValueError):
                pid = 0
            if pid > 0 and pid_alive(pid):
                raise Busy(pid)
            shutil.rmtree(self.path, ignore_errors=True)
            try:
                os.mkdir(self.path)
            except OSError:
                raise Busy(0)
        with open(os.path.join(self.path, "pid"), "w") as f:
            f.write(str(os.getpid()))
        self.held = True
        return self

    def release(self):
        if self.held:
            shutil.rmtree(self.path, ignore_errors=True)
            self.held = False


# ------------------------------------------------------------------- deploy ----
def sha(data):
    return hashlib.sha1(data).hexdigest()


def parse(argv):
    o = {"user": False, "kernel": False, "ufile": None, "kfile": None, "auto": False, "dry": False}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--user", "--kernel"):
            k = a[2:]
            o[k] = True
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                o[k[0] + "file"] = argv[i + 1]
                i += 1
        elif a == "--autounlock":
            o["auto"] = True
        elif a == "--dry-run":
            o["dry"] = True
        else:
            raise Usage(f"unknown arg {a}")
        i += 1
    if not o["user"] and not o["kernel"]:
        o["user"] = True
    return o


def tcp_open(ip, port=5555, timeout=2):
    try:
        socket.create_connection((ip, port), timeout=timeout).close()
        return True
    except OSError:
        return False


def deploy(argv, connect, out=print, ftp_factory=None, sleep=time.sleep, now=time.monotonic, probe=None, bdir=None,
           dist=None, lock=None, wait_s=600):
    """connect() -> Client (None allowed for --dry-run). Returns the process exit code."""
    import vr_dev, vr_tools
    try:
        o = parse(argv)
    except Usage as e:
        out(str(e))
        return 64
    dist = dist or os.path.join(REPO, "dist")
    bdir = bdir or os.path.join(vr_paths.data_dir(), "backups")
    ufile = o["ufile"] or os.path.join(dist, USER_NAME)
    kfile = o["kfile"] or os.path.join(dist, KERNEL_NAME)
    ts = time.strftime("%Y%m%d-%H%M%S")
    lock = lock or Lock()
    try:
        lock.acquire()
    except Busy as e:
        out(f"ABORT: another deploy is running (pid {e.pid}). Not starting.")
        return 75
    ip = getattr(connect, "ip", "the Vita")
    recovery = (f"RECOVERY (do not retry blindly):\n"
                f"  1. Wake the Vita (power button), press PS on the lock screen, wait up to 10 more minutes (boot can take ~6 min).\n"
                f"  2. Still no ping on {ip}:5555: hold L while powering on (plugins skipped), then over VitaShell FTP (SELECT, port 1337)\n"
                f"     restore the backups from {bdir} (*.{ts}.bak) to ur0:tai/ and reboot. Config: ur0:tai/config.txt.\n"
                f"  3. Safe mode without removing files: create ur0:data/pvremote/disable.")
    try:
        files = {}
        for key, path in (("user", ufile), ("kernel", kfile)):
            if o[key]:
                try:
                    with open(path, "rb") as f:
                        files[key] = f.read()
                except OSError:
                    files[key] = b""
                if not files[key]:
                    out(f"missing/empty {path}")
                    return 66
        if o["user"]:
            out(f"user:   {sha(files['user'])} {ufile}")
        if o["kernel"]:
            out(f"kernel: {sha(files['kernel'])} {kfile}  (kernel update: full reboot, recovery = hold L)")
        if o["dry"]:
            out(f"dry-run: would back up to {bdir}/*.{ts}.bak, upload+verify, restart, wait {wait_s} s, unlock, info")
            return 0
        try:
            c = connect()
            c.ok("ping")
        except Exception:
            out(f"plugin not reachable at {ip}:5555 - nothing changed")
            return 69
        todo = [(k, USER_NAME if k == "user" else KERNEL_NAME, U_DEV if k == "user" else K_DEV) for k in ("user", "kernel") if o[k]]
        try:
            _transfer(c, files, todo, o["auto"], bdir, ts, out, ftp_factory or vr_tools.VitaFtp)
            try:
                c.ok("restart")
            except Exception as e:
                raise DeployError(f"restart command ({e})")
        finally:
            c.close()
        out(f"rebooting; waiting for plugin (up to {wait_s // 60} min; boot can take ~6 min)...")
        up = probe or (lambda: tcp_open(connect.ip, connect.port))
        for _ in range(30):                        # the port must drop first, else we would talk to the dying plugin
            if not up():
                break
            sleep(2)
        try:
            c = vr_dev.wait_plugin(connect, wait_s, out, sleep=sleep, now=now)
            try:
                vr_dev.ensure_unlocked(c, out)
            except Exception:
                c.close()
                raise
        except Exception as e:
            raise DeployError(f"plugin did not come up / unlock failed within {wait_s // 60} min ({e})")
        try:
            if "ref=none" in c.ok("unlock status"):      # first boot on this build: this IS the lock screen
                out("no lock-screen reference yet: learning it now")
                try:
                    c.ok("unlock learn")
                except Exception:
                    c.ok("btn ps 150")
                    sleep(4)
                    c.ok("unlock learn")
            out(c.ok("info"))
        except Exception as e:
            out(f"warning: post-boot step failed ({e}); the deploy itself is done")
        finally:
            c.close()
        out(f"deploy OK ({ts}). backups in {bdir}")
        return 0
    except DeployError as e:
        out(f"FAILED: {e}")
        out(recovery)
        return 2
    finally:
        lock.release()


def _transfer(c, files, todo, auto, bdir, ts, out, ftp_factory):
    """FTP phase: backup, upload, verify (restore once on mismatch), autounlock. Raises DeployError."""
    import vr_tools
    os.makedirs(bdir, exist_ok=True)
    try:
        ftp_cm = ftp_factory(c.ok, c.host, c.token)
        ftp_cm.__enter__()
    except Exception as e:
        raise DeployError(f"ftp on ({e})")
    try:
        backups = {}
        for key, name, dev in todo:
            try:
                old = ftp_cm.get(dev)
            except Exception as e:
                raise DeployError(f"backup of {dev} failed ({e}); nothing was changed")
            if not old:
                raise DeployError(f"backup of {dev} failed (empty); nothing was changed")
            path = os.path.join(bdir, f"{name}.{ts}.bak")
            with open(path, "wb") as f:
                f.write(old)
            backups[key] = old
            out(f"backup: {sha(old)} -> {path}")
        for key, name, dev in todo:
            try:
                ftp_cm.put(dev, files[key])
                same = sha(ftp_cm.get(dev)) == sha(files[key])
                err = ""
            except (ftplib.Error, OSError) as e:
                same, err = False, f" ({e})"
            if same:
                out(f"uploaded+verified: {dev}")
                continue
            out(f"HASH MISMATCH on {dev}{err} - restoring backup")
            try:
                ftp_cm.put(dev, backups[key])
                out("backup restored and verified" if sha(ftp_cm.get(dev)) == sha(backups[key]) else "BACKUP RESTORE ALSO FAILED")
            except (ftplib.Error, OSError) as e:
                out(f"BACKUP RESTORE ALSO FAILED ({e})")
            raise DeployError(f"upload of {dev} not verified; NOT rebooting")
        if auto:
            try:
                ftp_cm.put(AUTO_DEV, b"x\n")
                out("autounlock.on created")
            except (ftplib.Error, OSError) as e:
                out(f"warning: autounlock.on not created ({e})")
    finally:
        try:
            ftp_cm.__exit__(None, None, None)          # turns the plugin FTP off again if we turned it on
        except Exception:
            pass


# ------------------------------------------------------------ install-fresh ----
class InstallError(Exception):
    pass


NEXT = """
next:
 1. Reboot the Vita (hold power, restart). First boot after install can take ~6 min to bring the plugin up.
    Trouble at boot: hold L while powering on to skip plugins; restore the config.txt backup above.
 2. Start VitaShell, press SELECT (FTP), download ux0:data/pvremote/token.txt to this computer. Keep it private.
 3. export VITA_IP=%s VITA_TOKEN_FILE=<path to token.txt>   (Windows: set instead of export)
    python3 client/vita_remote.py wait-ready && python3 client/vita_remote.py doctor"""


def install_fresh(ip, port=1337, dist=None, dry=False, out=print, bdir=None, ftp_cls=ftplib.FTP):
    dist = dist or os.path.join(REPO, "dist")
    files = ["plusvita_remote_kernel.skprx", "plusvita_remote.suprx"]
    lines = [("*KERNEL", "ur0:tai/plusvita_remote_kernel.skprx"), ("*main", "ur0:tai/plusvita_remote.suprx")]
    for n in files:
        if not os.path.isfile(os.path.join(dist, n)):
            raise InstallError(f"missing {dist}/{n}")
    f = ftp_cls()
    try:
        f.connect(ip, port, timeout=8)
        f.login()
    except (OSError, ftplib.Error) as e:
        f.close()
        raise InstallError(f"Vita FTP not reachable at {ip}:{port} ({e}); start VitaShell, press SELECT")
    try:
        _install_fresh(f, ip, dist, files, lines, dry, out, bdir)
    finally:
        f.close()                                              # no-op after quit(); closes on every error path


def _install_fresh(f, ip, dist, files, lines, dry, out, bdir):

    def get(p):
        b = io.BytesIO()
        try:
            f.retrbinary("RETR " + p, b.write)
        except ftplib.error_perm:
            return None
        return b.getvalue()

    def put(p, data):
        out(("[dry-run] would upload " if dry else "upload ") + p + f" {len(data)} bytes")
        if not dry:
            f.storbinary("STOR " + p, io.BytesIO(data))
    cfg = "ux0:tai/config.txt" if get("ux0:tai/config.txt") is not None else "ur0:tai/config.txt"
    old = get(cfg)
    if old is None:
        raise InstallError(f"{cfg} not found: is taiHEN/HENkaku installed?")
    out("config: " + cfg)
    for n in files:
        with open(os.path.join(dist, n), "rb") as fh:
            put("ur0:tai/" + n, fh.read())
    txt = old.decode("utf-8", "replace")
    have = {l.strip() for l in txt.splitlines()}
    add = "".join(f"\n{s}\n{l}\n" for s, l in lines if l not in have)
    if add:
        ts = time.strftime("%Y%m%d-%H%M%S")
        bk = bdir or os.path.join(vr_paths.data_dir(), "backups")
        if not dry:
            os.makedirs(bk, exist_ok=True)
            with open(os.path.join(bk, f"config.txt.{ts}"), "wb") as fh:
                fh.write(old)
        put(cfg + ".bak-" + ts, old)                           # backup first
        put(cfg, (txt.rstrip("\n") + "\n" + add).encode())     # taiHEN accepts repeated section headers
        out(f"config lines appended; backups: device {cfg}.bak-{ts} and {bk}")
    else:
        out("config already has both lines (unchanged)")
    if not dry:
        for d in ("ux0:data", "ux0:data/pvremote", "ur0:data", "ur0:data/pvremote"):
            try:
                f.mkd(d)
            except ftplib.all_errors:
                pass
    put("ux0:data/pvremote/enabled", b"")
    put("ur0:data/pvremote/enabled", b"")      # mirror read by the overlay module at boot (ux0 not up yet)
    f.quit()
    out(NEXT % ip)


def install_fresh_main(rest, out=print):
    ap = argparse.ArgumentParser(prog="install-fresh")
    ap.add_argument("ip")
    ap.add_argument("--port", type=int, default=1337)
    ap.add_argument("--dist")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(rest)
    try:
        install_fresh(a.ip, a.port, a.dist, a.dry_run, out)
    except InstallError as e:
        print("error:", e, file=sys.stderr)
        return 1
    return 0


# ------------------------------------------------------------------- selftest ----
def selftest():
    import vr_dev
    tools = os.path.join(REPO, "tools", "fake_ftpd.py")
    with tempfile.TemporaryDirectory() as d:
        old_u, old_k = b"OLD-USER" * 50, b"OLD-KERNEL" * 50
        new_u, new_k = b"NEW-USER" * 80, b"NEW-KERNEL" * 80
        paths = {n: os.path.join(d, n) for n in ("ou", "ok", "nu", "nk", "cfg")}
        for k, v in (("ou", old_u), ("ok", old_k), ("nu", new_u), ("nk", new_k),
                     ("cfg", b"*KERNEL\nur0:tai/henkaku.skprx\n*main\nur0:tai/henkaku.suprx\n")):
            with open(paths[k], "wb") as f:
                f.write(v)

        def fakeftpd(*init):
            p = subprocess.Popen([sys.executable, tools] + list(init), stdout=subprocess.PIPE, text=True)
            return p, int(p.stdout.readline())

        def srv_get(port, path):
            f = ftplib.FTP()
            f.connect("127.0.0.1", port, timeout=8)
            f.login()
            b = io.BytesIO()
            try:
                f.retrbinary("RETR " + path, b.write)
                return b.getvalue()
            except ftplib.error_perm:
                return None
            finally:
                f.close()

        class C:
            host, token = "127.0.0.1", "t" * 32

            def __init__(s, port, log, ftp="on", boots=0):
                s.port, s.log, s.ftp = port, log, ftp

            def ok(s, line):
                s.log.append(line)
                if line == "ftp status":
                    return f"ftp state=on port={s.port} user=pv" if s.ftp == "on" else "ftp state=off"
                if line == "ftp on":
                    return f"ok ftp port={s.port} user=pv"
                if line == "unlock status":
                    return "unlock ref=yes state=unlocked auto=off"
                return {"ping": "pong", "info": "info version=test"}.get(line, "ok")

            def close(s):
                pass

        class Conn:
            """What vr_cli.connector returns: call -> Client; .ip/.port for the reboot probe."""
            ip, port = "127.0.0.1", 5555

            def __init__(s, ftpport, log, fail_after_restart=False, ftp="on"):
                s.ftpport, s.log, s.fail, s.ftp = ftpport, log, fail_after_restart, ftp

            def __call__(s):
                if s.fail and "restart" in s.log:
                    raise OSError("refused")
                return C(s.ftpport, s.log, s.ftp)
        sleeps, clock = [], [0.0]
        kw = dict(sleep=lambda x: (sleeps.append(x), clock.__setitem__(0, clock[0] + x)), now=lambda: clock[0], probe=lambda: False)
        msgs = []
        out = lambda *a, **k: msgs.append(" ".join(map(str, a)))
        lk = lambda: Lock(os.path.join(d, "lock"))
        bd = os.path.join(d, "bk")
        # arg handling, dry-run (no network, nothing written, lock released), missing file
        assert deploy(["--bogus"], None, out, lock=lk(), bdir=bd) == 64 and not os.path.exists(os.path.join(d, "lock"))
        assert deploy(["--dry-run", "--user", paths["nu"], "--kernel", paths["nk"]], None, out, lock=lk(), bdir=bd) == 0
        assert any(m.startswith("user:") for m in msgs) and any(m.startswith("kernel:") for m in msgs) and "dry-run" in msgs[-1]
        assert not os.path.exists(bd) and not os.path.exists(os.path.join(d, "lock"))
        assert deploy(["--dry-run"], None, out, lock=lk(), dist=d) == 66          # default dist has no files
        assert not parse(["--kernel"])["user"] and parse(["--kernel"])["kernel"]
        assert parse([])["user"] and parse(["--user", "f.x", "--autounlock"])["ufile"] == "f.x"
        # lock: a live pid refuses and is left alone; a dead pid / pid-less lock is reclaimed
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            os.mkdir(os.path.join(d, "lock"))
            with open(os.path.join(d, "lock", "pid"), "w") as f:
                f.write(str(sleeper.pid))
            msgs.clear()
            assert deploy(["--dry-run"], None, out, lock=lk(), dist=d) == 75 and "another deploy is running" in msgs[0]
            assert os.path.isdir(os.path.join(d, "lock"))
        finally:
            sleeper.kill()
            sleeper.wait()
        assert not pid_alive(sleeper.pid)
        assert deploy(["--dry-run", "--user", paths["nu"]], None, out, lock=lk()) == 0      # stale pid reclaimed
        os.mkdir(os.path.join(d, "lock"))
        assert deploy(["--dry-run", "--user", paths["nu"]], None, out, lock=lk()) == 0      # no pid file: stale
        # success: backup of both, upload verified, autounlock, exactly one restart, ftp left as found
        p, port = fakeftpd(f"{U_DEV}={paths['ou']}", f"{K_DEV}={paths['ok']}")
        try:
            log, msgs[:] = [], []
            rc = deploy(["--user", paths["nu"], "--kernel", paths["nk"], "--autounlock"], Conn(port, log), out, bdir=bd, lock=lk(), **kw)
            assert rc == 0, msgs
            assert srv_get(port, U_DEV) == new_u and srv_get(port, K_DEV) == new_k and srv_get(port, AUTO_DEV) == b"x\n"
            baks = sorted(os.listdir(bd))
            assert len(baks) == 2 and all(b.endswith(".bak") for b in baks), baks
            assert {open(os.path.join(bd, b), "rb").read() for b in baks} == {old_u, old_k}
            assert log.count("restart") == 1 and log.index("ping") < log.index("restart") and "ftp off" not in log   # ftp was already on
            assert any("deploy OK" in m for m in msgs) and any("uploaded+verified" in m for m in msgs)
            assert not os.path.exists(os.path.join(d, "lock"))
        finally:
            p.kill()
            p.wait()
        # FTP was off: we turn it on and off again
        p, port = fakeftpd(f"{U_DEV}={paths['ou']}")
        try:
            log = []
            assert deploy(["--user", paths["nu"]], Conn(port, log, ftp="off"), out, bdir=bd, lock=lk(), **kw) == 0
            assert "ftp on" in log and log.index("ftp on") < log.index("ftp off") < log.index("restart"), log
        finally:
            p.kill()
            p.wait()
        # hash mismatch on read-back: backup restored, NOT rebooting, recovery printed, exit 2
        class Corrupt(__import__("vr_tools").VitaFtp):
            def get(self, path):
                data = super().get(path)
                if getattr(self, "n", 0) == 1 and path == U_DEV:        # 1st read = backup, 2nd = read-back after the upload
                    self.n = 2
                    return data[:-1] + b"?"
                self.n = getattr(self, "n", 0) + 1
                return data
        p, port = fakeftpd(f"{U_DEV}={paths['ou']}")
        try:
            log, msgs[:] = [], []
            assert deploy(["--user", paths["nu"]], Conn(port, log), out, ftp_factory=Corrupt, bdir=bd, lock=lk(), **kw) == 2
            assert "restart" not in log and srv_get(port, U_DEV) == old_u, (log, msgs)
            assert any("HASH MISMATCH" in m for m in msgs) and any("backup restored and verified" in m for m in msgs)
            assert any("NOT rebooting" in m for m in msgs) and any(m.startswith("RECOVERY") for m in msgs) and "hold L" in msgs[-1]
        finally:
            p.kill()
            p.wait()
        # nothing on the device to back up: refuse before changing anything
        p, port = fakeftpd()
        try:
            log, msgs[:] = [], []
            assert deploy(["--user", paths["nu"]], Conn(port, log), out, bdir=bd, lock=lk(), **kw) == 2
            assert "restart" not in log and srv_get(port, U_DEV) is None and any("nothing was changed" in m for m in msgs)
            # unreachable plugin: 69, nothing touched
            msgs[:] = []
            assert deploy(["--user", paths["nu"]], lambda: (_ for _ in ()).throw(OSError("no")), out, bdir=bd, lock=lk(), **kw) == 69
            assert any("nothing changed" in m for m in msgs)
        finally:
            p.kill()
            p.wait()
        # plugin never returns after the (single) restart: waits 10 min on the fake clock, fails, never retries restart
        p, port = fakeftpd(f"{U_DEV}={paths['ou']}")
        try:
            log, msgs[:] = [], []
            clock[0] = 0
            assert deploy(["--user", paths["nu"]], Conn(port, log, fail_after_restart=True), out, bdir=bd, lock=lk(), **kw) == 2
            assert log.count("restart") == 1 and clock[0] >= 600 and any("did not come up" in m for m in msgs), (log, clock)
        finally:
            p.kill()
            p.wait()
        # install-fresh against the fake FTP: dry-run writes nothing, real run idempotent, backups kept
        dd = os.path.join(d, "dist")
        os.makedirs(dd)
        for n, v in ((USER_NAME, new_u), (KERNEL_NAME, new_k)):
            with open(os.path.join(dd, n), "wb") as f:
                f.write(v)
        p, port = fakeftpd(f"ur0:tai/config.txt={paths['cfg']}")
        try:
            msgs[:] = []
            install_fresh("127.0.0.1", port, dd, True, out, os.path.join(d, "ibk"))
            assert any("dry-run" in m for m in msgs) and srv_get(port, "ux0:data/pvremote/enabled") is None
            install_fresh("127.0.0.1", port, dd, False, out, os.path.join(d, "ibk"))
            c1 = srv_get(port, "ur0:tai/config.txt")
            assert srv_get(port, "ux0:data/pvremote/enabled") == b"" and srv_get(port, "ur0:tai/plusvita_remote.suprx") == new_u
            assert c1.count(b"plusvita_remote") == 2 and b"henkaku.skprx" in c1 and len(os.listdir(os.path.join(d, "ibk"))) == 1
            msgs[:] = []
            install_fresh("127.0.0.1", port, dd, False, out, os.path.join(d, "ibk"))
            assert any("unchanged" in m for m in msgs) and srv_get(port, "ur0:tai/config.txt") == c1
            try:
                install_fresh("127.0.0.1", 1, dd, False, out)
                raise AssertionError("unreachable accepted")
            except InstallError:
                pass
            try:
                install_fresh("127.0.0.1", port, d, False, out)
                raise AssertionError("missing dist accepted")
            except InstallError:
                pass
        finally:
            p.kill()
            p.wait()
    print("vr_deploy selftest OK: args, dry-run, lock (live/stale), backup+verify+autounlock, one restart, ftp restore, mismatch->restore+no reboot, "
          "no-backup refusal, unreachable 69, never-returns fail, install-fresh idempotent")


if __name__ == "__main__":
    selftest() if sys.argv[1:2] == ["selftest"] else print(__doc__)
