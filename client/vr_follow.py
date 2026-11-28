#!/usr/bin/env python3
"""`log -f`: live follow of the plugin log ring or an app log (stdlib).

  log -f [--app TITLEID] [--grep TEXT] [--regex RE] [--level warn|error] [--save FILE] [--alert RE]
         [--interval s] [--tail N] [--secs N] [--no-color]

Polls `log` (kernel+user ring) or `applog <TID>` and prints only lines not shown before. --tail N = lines of
backlog on the first poll (default 20, 0 = none). Lines starting with a timestamp ([1.234 ...], 2026-..) are
de-duplicated by their full text; logs without timestamps by overlap of the previous and the new window, so a
log that repeats one identical line forever can miss new copies. If more than 500 lines arrive between two
polls the excess is lost (shorten --interval). --grep is a case-insensitive substring, --regex a regex (both
must match). --alert RE rings the terminal bell on a match. --save appends the plain lines to FILE.
Levels (error / warn) are guessed from the words in the line, like the web UI log filter.
"""
import collections, os, re, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

TS = re.compile(r"^(\[\s*\d|\d{2,4}[-:/.]\d)")
ERR = re.compile(r"\b(err|error|fail(ed|ure)?|fatal|crash(ed)?|exception|panic|assert)\b", re.I)
WARN = re.compile(r"\bwarn(ing)?\b", re.I)
WINDOW = 500


class FollowError(Exception):
    pass


def level(line):
    return 2 if ERR.search(line) else 1 if WARN.search(line) else 0


class Follower:
    """feed(window lines) -> lines not seen before. ponytail: see the module docstring for the ceiling."""

    def __init__(self):
        self.prev, self.seen, self.order = [], set(), collections.deque()

    def _remember(self, l):
        self.seen.add(l)
        self.order.append(l)
        if len(self.order) > 6000:
            self.seen.discard(self.order.popleft())

    def feed(self, cur):
        cur = [l for l in cur if l.strip()]
        if cur and sum(bool(TS.match(l)) for l in cur) * 2 >= len(cur):         # timestamped log: exact dedupe
            new = [l for l in cur if l not in self.seen]
            for l in new:
                self._remember(l)
            self.prev = cur
            return new
        import vr_dev
        new = vr_dev.new_lines(self.prev, cur)
        self.prev = cur or self.prev
        return new


class Filter:
    def __init__(self, grep=None, regex=None, min_level=0):
        self.g, self.min = (grep or "").lower(), min_level
        try:
            self.rx = re.compile(regex) if regex else None
        except re.error as e:
            raise FollowError(f"bad --regex: {e}")

    def __call__(self, l):
        return (not self.g or self.g in l.lower()) and (not self.rx or self.rx.search(l)) and level(l) >= self.min


def parse(rest):
    o = {"--app": None, "--grep": None, "--regex": None, "--level": None, "--save": None, "--alert": None,
         "--interval": "1", "--tail": "20", "--secs": "0"}
    flags, it = {"--no-color": False}, iter(rest)
    for a in it:
        if a in ("-f", "--follow"):
            continue
        if a in o:
            o[a] = next(it, None)
            if o[a] is None:
                raise FollowError(f"{a} needs a value")
        elif a in flags:
            flags[a] = True
        elif a.isdigit():
            raise FollowError("log -f takes no line count (use --tail N)")
        else:
            raise FollowError(f"unknown option {a}; see `python3 client/vr_follow.py` docstring")
    try:
        o["--interval"], o["--tail"], o["--secs"] = float(o["--interval"]), int(o["--tail"]), float(o["--secs"])
    except ValueError:
        raise FollowError("--interval/--secs are numbers, --tail an integer")
    if o["--interval"] < 0.2 or o["--tail"] < 0 or o["--secs"] < 0:
        raise FollowError("--interval >= 0.2, --tail >= 0, --secs >= 0")
    if o["--level"] not in (None, "warn", "error"):
        raise FollowError("--level warn|error")
    if o["--app"] and not re.fullmatch(r"[A-Z0-9]{9}", o["--app"]):
        raise FollowError("--app TITLEID: 9 characters A-Z0-9")
    o["color"] = not flags["--no-color"]
    return o


def fetcher(c, tid=None):
    if not tid:
        return lambda: c.log(WINDOW).splitlines()

    def f():
        try:
            return c.text(f"applog {tid} {WINDOW}").splitlines()[1:]          # line 1 = "source: ..."
        except Exception:                                                    # no app log file: the ring, filtered by TID
            return [l for l in c.log(WINDOW).splitlines() if tid in l]
    return f


def follow(fetch, o, out=print, sleep=time.sleep, now=time.monotonic, polls=None, save=None):
    """Poll loop. fetch() -> window lines. Returns the number of lines printed."""
    flt = Filter(o["--grep"], o["--regex"], {"warn": 1, "error": 2}.get(o["--level"], 0))
    alert = re.compile(o["--alert"]) if o["--alert"] else None
    fol, shown, n, end, first = Follower(), 0, 0, (now() + o["--secs"]) if o["--secs"] else None, True
    paint = {2: "\x1b[31m%s\x1b[0m", 1: "\x1b[33m%s\x1b[0m", 0: "%s"} if o["color"] else {0: "%s", 1: "%s", 2: "%s"}
    try:
        while polls is None or n < polls:
            n += 1
            new = [l for l in fol.feed(fetch())]
            if first:
                new, first = (new[-o["--tail"]:] if o["--tail"] else []), False
            for l in new:
                if not flt(l):
                    continue
                shown += 1
                bell = alert and alert.search(l)
                out(paint[level(l)] % l + ("\a" if bell else ""))
                if save:
                    save.write(l + "\n")
                    save.flush()
            if end is not None and now() >= end:
                break
            sleep(o["--interval"])
    except KeyboardInterrupt:
        pass
    return shown


def run(c, rest, out=print):
    o = parse(rest)
    if o["color"] and not (sys.stdout.isatty() and (sys.platform != "win32" or os.environ.get("WT_SESSION") or os.environ.get("TERM"))
                           and "NO_COLOR" not in os.environ):
        o["color"] = False
    f = open(o["--save"], "a", encoding="utf-8") if o["--save"] else None
    try:
        out(f"following {'applog ' + o['--app'] if o['--app'] else 'plugin log ring'} (Ctrl-C to stop)")
        follow(fetcher(c, o["--app"]), o, out, save=f)
    finally:
        if f:
            f.close()


def selftest():
    import tempfile
    # Follower: timestamped (exact dedupe, window slides), plain (overlap), blank lines dropped
    f = Follower()
    assert f.feed(["[1.0 K] a", "[2.0 U] b"]) == ["[1.0 K] a", "[2.0 U] b"]
    assert f.feed(["[2.0 U] b", "[3.0 U] c", "[3.0 U] c2"]) == ["[3.0 U] c", "[3.0 U] c2"]
    assert f.feed(["[1.0 K] a", "[2.0 U] b"]) == []                       # ring rewound: nothing new
    p = Follower()
    assert p.feed(["x", "y"]) == ["x", "y"] and p.feed(["y", "z", ""]) == ["z"] and p.feed(["y", "z"]) == []
    # filters + levels
    fl = Filter("boot", None, 0)
    assert fl("BOOT ok") and not fl("other")
    assert Filter(None, r"fps=\d+", 0)("fps=60") and not Filter(None, r"fps=\d+", 0)("fps=x")
    assert Filter(None, None, 2)("ERROR x") and not Filter(None, None, 2)("warn x") and Filter(None, None, 1)("warning x")
    try:
        Filter(None, "(", 0)
        raise AssertionError
    except FollowError:
        pass
    # follow(): windows from a script, tail, grep, alert bell, save, color
    wins = iter([["[1] boot ok", "[2] tick", "[3] warn low"], ["[2] tick", "[3] warn low", "[4] ERROR boom", "[5] tick"], ["[5] tick"]])
    got = []
    with tempfile.TemporaryDirectory() as d:
        sp = os.path.join(d, "s.log")
        o = parse(["-f", "--tail", "2", "--alert", "ERROR", "--save", sp, "--interval", "0.2"])
        with open(sp, "a") as fh:
            n = follow(lambda: next(wins), o, got.append, sleep=lambda s: None, polls=3, save=fh)
        assert got == ["[2] tick", "\x1b[33m[3] warn low\x1b[0m", "\x1b[31m[4] ERROR boom\x1b[0m\a", "[5] tick"], got
        assert n == 4 and open(sp).read() == "[2] tick\n[3] warn low\n[4] ERROR boom\n[5] tick\n"
    got.clear()
    o = parse(["--no-color", "--grep", "TICK", "--tail", "0", "--secs", "1"])
    t = [0.0]
    wins = iter([["[1] tick"], ["[1] tick", "[2] tick", "[3] x"]])
    follow(lambda: next(wins), o, got.append, sleep=lambda s: t.__setitem__(0, t[0] + s), now=lambda: t[0])
    assert got == ["[2] tick"], got                                           # tail 0: no backlog; grep ignores "[3] x"
    # fetcher: app log strips the source line; falls back to the ring
    class C:
        def text(s, l): return "source: f\na\nb\n"
        def log(s, n): return "[1] ABCD12345 x\n[2] other\n"
    assert fetcher(C(), "ABCD12345")() == ["a", "b"] and fetcher(C())() == ["[1] ABCD12345 x", "[2] other"]
    class D(C):
        def text(s, l): raise RuntimeError("err no log")
    assert fetcher(D(), "ABCD12345")() == ["[1] ABCD12345 x"]
    for bad in (["--tail", "x"], ["--app", "abc"], ["--bogus"], ["--level", "info"], ["20"], ["--interval", "0"], ["--grep"]):
        try:
            parse(bad)
            raise AssertionError(bad)
        except FollowError:
            pass
    print("vr_follow selftest OK: dedupe (timestamp + overlap), grep/regex/level, tail, bell alert, save, color, app fetch/fallback")


if __name__ == "__main__":
    selftest() if sys.argv[1:2] == ["selftest"] else print(__doc__)
