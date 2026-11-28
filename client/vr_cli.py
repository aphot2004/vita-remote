#!/usr/bin/env python3
"""Entry for the commands that do not fit the one-connection `run()` flow (stdlib).

  deploy, ci            need to survive the Vita rebooting, so they get a connect() factory and reconnect themselves
  install-fresh, init   no plugin involved
  crash-history         Mac-side database, no Vita needed
  crash ... --dump F    offline analysis of a dump file, no Vita needed
Global options (--ip --port --token --token-file) may stand before or after the command, like everywhere else;
`install-fresh --port` is the VitaShell FTP port instead.
"""
import argparse, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

VALOPTS = ("--ip", "--port", "--token", "--token-file", "--fb")
OURS = ("deploy", "install-fresh", "init", "ci", "crash-history", "crash")


def split(argv):
    """-> (globals dict, command | None, rest). Order of the remaining arguments is kept."""
    g, rest, cmd, i = {}, [], None, 0
    while i < len(argv):
        a = argv[i]
        name, eq, val = a.partition("=")
        if name in VALOPTS and not (cmd == "install-fresh" and name == "--port"):
            if not eq:
                i += 1
                val = argv[i] if i < len(argv) else ""
            g[name] = val
        elif cmd is None and not a.startswith("-"):
            cmd = a
        else:
            rest.append(a)
        i += 1
    return g, cmd, rest


class Conn:
    """Callable returning a fresh authenticated Client; .ip/.port let deploy watch the port drop during the reboot."""

    def __init__(self, ip, port, token):
        self.ip, self.port, self.token = ip, port, token

    def __call__(self):
        import vita_remote as vr
        c = vr.Client(self.ip, self.token, port=self.port, timeout=10)
        c.s.settimeout(30)
        return c


def connector(g):
    import vita_remote as vr
    ip = g.get("--ip") or os.environ.get("VITA_IP")
    if not ip:
        return None
    ns = argparse.Namespace(token=g.get("--token"), token_file=g.get("--token-file"))
    return Conn(ip, int(g.get("--port") or vr.PORT), vr.read_token(ns))


def dispatch(argv):
    """-> exit code, or None when the command is not one of ours (the caller continues with its own flow)."""
    g, cmd, rest = split(argv)
    if cmd not in OURS or (cmd == "crash" and "--dump" not in rest):
        return None
    import vita_remote as vr, vr_crash
    out = lambda *a, end="\n": print(*a, end=end)
    try:
        if cmd == "init":
            import vr_init
            return vr_init.main(rest, out)
        if cmd == "install-fresh":
            import vr_deploy
            return vr_deploy.install_fresh_main(rest, out)
        if cmd == "crash-history":
            vr_crash.history_cmd(rest, out)
            return 0
        if cmd == "crash":
            vr_crash.run(None, rest, out)
            return 0
        conn = None if (cmd == "deploy" and "--dry-run" in rest) else connector(g)
        if conn is None and not (cmd == "deploy" and "--dry-run" in rest):
            print("no address: use --ip or VITA_IP", file=sys.stderr)
            return 64
        if cmd == "deploy":
            import vr_deploy
            return vr_deploy.deploy(rest, conn, out)
        import vr_ci
        return vr_ci.main(rest, conn, out)
    except (vr.RemoteError, vr_crash.CrashError, OSError) as e:
        print(str(e) or type(e).__name__, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


def selftest():
    assert split(["--ip", "1.2.3.4", "deploy", "--user", "f", "--token-file=t.txt"]) == (
        {"--ip": "1.2.3.4", "--token-file": "t.txt"}, "deploy", ["--user", "f"])
    assert split(["install-fresh", "10.0.0.5", "--port", "1337", "--dry-run"]) == ({}, "install-fresh", ["10.0.0.5", "--port", "1337", "--dry-run"])
    assert split(["ci", "a.vpk", "--port", "5556"])[0] == {"--port": "5556"}
    assert split(["--ip", "x"]) == ({"--ip": "x"}, None, [])
    assert dispatch(["info"]) is None and dispatch(["crash", "psp2core-1.psp2dmp"]) is None and dispatch(["--ip", "x", "log", "-f"]) is None
    print("vr_cli selftest OK: option splitting, passthrough of other commands")


if __name__ == "__main__":
    selftest() if sys.argv[1:2] == ["selftest"] else print(__doc__)
