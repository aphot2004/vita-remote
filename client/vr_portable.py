#!/usr/bin/env python3
"""CI-style portability check (stdlib): fails on POSIX/Mac-only calls in client/*.py.
  python3 client/vr_portable.py          (also run by `vita_remote.py selftest`)"""
import glob, os, re, sys

BAD = [(r"\bimport\s+fcntl|\bfcntl\.", "fcntl is POSIX-only"), (r"SIGALRM|signal\.alarm", "SIGALRM is POSIX-only"),
       (r"os\.fork\(|os\.getuid\(|os\.geteuid\(", "POSIX-only os call"), (r"shell\s*=\s*True", "shell=True is shell-specific"),
       (r"\b(?:pkill|afplay|osascript|pbcopy|ipconfig|ifconfig)\b(?!\")", "OS-specific tool"), (r"['\"]/tmp[/'\"]", "hardcoded /tmp"),
       (r"['\"]~[/\\\\]", "~ without expanduser/data_dir"), (r"\bimport\s+select\b|select\.select\(", "select on files is POSIX-only"),
       (r"subprocess\.\w+\(\s*\[?['\"]open['\"]", "macOS open")]


def check(root=None):
    root = root or os.path.dirname(os.path.abspath(__file__))
    bad = []
    for p in sorted(glob.glob(os.path.join(root, "*.py"))):
        if os.path.basename(p) == "vr_portable.py":
            continue
        for n, line in enumerate(open(p, encoding="utf-8", errors="replace"), 1):
            code = line.split("#", 1)[0]
            if "PAGE" in code or "expanduser" in code or code.lstrip().startswith(('"', "'")):
                continue                                   # prose / embedded HTML
            for rx, why in BAD:
                if re.search(rx, code):
                    bad.append(f"{os.path.basename(p)}:{n}: {why}: {line.strip()[:80]}")
    return bad


def selftest():
    bad = check()
    assert not bad, "\n".join(bad)
    print("vr_portable OK: no fcntl/SIGALRM/fork/shell=True/hardcoded /tmp or ~ in client/*.py")


if __name__ == "__main__":
    selftest()
