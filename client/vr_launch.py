#!/usr/bin/env python3
"""Friendly UI launcher (`vita-remote-ui`, the packaged app): remembers Vita IP + token FILE path (never the token),
--open browser, picks a free port when 8080 is busy.
  vr_launch.py [ui] [--open] [--no-prompt] [ui options...]   UI stays bound to 127.0.0.1 (vr_ui.serve)."""
import getpass, json, os, socket, sys, threading, webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vr_paths


def _cfg_path():
    return os.path.join(vr_paths.data_dir(), "config.json")


def load():
    try:
        with open(_cfg_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save(ip=None, token_file=None):
    d = load()
    if ip:
        d["ip"] = ip
    if token_file:
        d["token_file"] = os.path.abspath(token_file)
    os.makedirs(vr_paths.data_dir(), exist_ok=True)
    p = _cfg_path()
    with open(p, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2)
    try:
        os.chmod(p, 0o600)          # no-op-ish on Windows
    except OSError:
        pass


def _opt(argv, name):
    for i, x in enumerate(argv):
        if x == name and i + 1 < len(argv):
            return argv[i + 1]
        if x.startswith(name + "="):
            return x.split("=", 1)[1]


def free_port(preferred=8080):
    """PREFERRED if it can be bound on 127.0.0.1, else any free port.
    ponytail: probe-then-bind race (another app may grab it in between); the UI then fails loudly, rerun picks again."""
    for p in (preferred, 0):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
            return s.getsockname()[1]
        except OSError:
            continue
        finally:
            s.close()
    raise OSError("no free local port")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    argv = [x for x in argv if not x.startswith("-psn_")]       # old macOS Finder launch arg
    if argv[:1] == ["ui"]:
        argv = argv[1:]
    frozen = getattr(sys, "frozen", False)          # packaged app: double-click = no args, no terminal to prompt in
    if frozen and not argv:
        argv = ["--open"]
    want_open = "--open" in argv
    noprompt = "--no-prompt" in argv or frozen
    argv = [x for x in argv if x not in ("--open", "--no-prompt")]
    if "-h" in argv or "--help" in argv:
        import vr_ui
        return vr_ui.main(argv)
    cfg = load()
    ip = _opt(argv, "--ip") or os.environ.get("VITA_IP") or cfg.get("ip")
    tf = _opt(argv, "--token-file") or os.environ.get("VITA_TOKEN_FILE") or cfg.get("token_file")
    if tf and not os.path.isfile(tf):
        print(f"token file not found: {tf}")
        tf = None
    interactive = sys.stdin.isatty() and not noprompt
    if not ip and interactive:
        ip = input("Vita IP (shown in VitaShell/Settings, e.g. 192.168.1.50): ").strip() or None
    if not tf and not os.environ.get("VITA_TOKEN") and interactive:
        a = input("Token file path (blank = paste token, hidden): ").strip().strip("\"'")
        if a and os.path.isfile(os.path.expanduser(a)):
            tf = os.path.expanduser(a)
        elif a:
            print("not a file; ignored")
        else:
            t = getpass.getpass("Token (hidden, memory only; blank = enter in browser): ").strip()
            if t:
                os.environ["VITA_TOKEN"] = t
    try:
        save(ip, tf)
    except OSError as e:
        print(f"note: could not save config ({e})")
    port = _opt(argv, "--port")
    if port is None:
        port = str(free_port())
        argv += ["--port", port]
    for flag, val in (("--ip", ip), ("--token-file", tf)):
        if val and _opt(argv, flag) is None:
            argv += [flag, val]
    url = f"http://127.0.0.1:{port}/"
    print(f"\n  Vita Remote is running: {url}\n  Open that address in your browser. Keep this window open; press Ctrl+C to quit.\n", flush=True)
    if want_open:
        threading.Timer(1.0, webbrowser.open, (url,)).start()
    import vr_ui
    vr_ui.UI.on_connect = staticmethod(lambda ip: save(ip))     # remember the IP typed in the browser (never the token)
    return vr_ui.main(argv)


def selftest():
    import tempfile
    with tempfile.TemporaryDirectory() as t:
        os.environ["VITA_REMOTE_HOME"] = t
        assert load() == {}
        save("1.2.3.4", __file__)
        assert load() == {"ip": "1.2.3.4", "token_file": os.path.abspath(__file__)}
        assert "token" not in open(_cfg_path()).read().replace("token_file", "")
        busy = socket.socket()
        busy.bind(("127.0.0.1", 0))
        bp = busy.getsockname()[1]
        assert free_port(bp) != bp and free_port(free_port()) > 0    # busy preferred port -> another free one
        busy.close()
    print("vr_launch OK")


def entry():
    """Packaged-app entry: no args / `ui` / launcher options -> web UI; anything else -> the CLI (`selftest`, `info`, ...)."""
    for n in ("stdout", "stderr"):                  # windowed macOS app: no console streams
        if getattr(sys, n) is None:
            setattr(sys, n, open(os.devnull, "w"))
    a = sys.argv[1:2]
    if (sys.platform == "darwin" and getattr(sys, "frozen", False) and not a and not sys.stdin.isatty()
            and not os.environ.get("VR_NO_TERMINAL")):
        # Finder double-click: a windowed app with no event loop cannot be quit from the Dock, so run in a
        # Terminal window instead (shows the URL; Ctrl+C or closing the window quits). macOS only.
        import subprocess
        return subprocess.call(["/usr/bin/open", "-a", "Terminal", sys.executable])
    if a == ["--selftest"]:
        return selftest()
    if not a or a == ["ui"] or a[0].startswith("-") and a[0] not in ("-h", "--help"):
        return main()
    import vita_remote
    return vita_remote.main()


if __name__ == "__main__":
    entry()
