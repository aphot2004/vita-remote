"""Per-user data dir, OS-agnostic: $VITA_REMOTE_HOME, else %APPDATA%\\vita-remote (Windows), else ~/.vita-remote."""
import os, sys


def data_dir():
    p = os.environ.get("VITA_REMOTE_HOME")
    if not p and sys.platform == "win32" and os.environ.get("APPDATA"):
        p = os.path.join(os.environ["APPDATA"], "vita-remote")
    return os.path.expanduser(p or os.path.join("~", ".vita-remote"))


def which(name):
    """shutil.which that also finds NAME.exe (PATHEXT is honoured by shutil on Windows)."""
    import shutil
    return shutil.which(name) or (shutil.which(name + ".exe") if sys.platform == "win32" else None)
