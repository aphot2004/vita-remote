#!/usr/bin/env python3
"""find-image / tap-image / wait-for-image (stdlib, pure python).

  find-image <ref.png> [--threshold t] [--region x,y,w,h]    best match of a template in the screen
  tap-image <ref.png> [--threshold t] [--region ..] [--timeout s] [--ms hold]   find, then touch its centre
  wait-for-image <ref.png> [--timeout s] [--threshold t] [--region ..]          poll until it shows up

score = mean absolute RGB difference / 255 at the best position (0 = identical, lower is better);
a match needs score <= threshold (default 0.06). Output: `found x= y= w= h= cx= cy= score=`.
Search: normalized SAD on a box-downsampled grayscale copy (factor from the template size),
the best few candidates are refined at full resolution, the final score uses all RGB channels.
Coordinates are 480x272 screen pixels; the touch panel is twice that (tap-image does the x2).
"""
import argparse, heapq, operator, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vr_screen
from vr_screen import ScreenError

THRESHOLD = 0.06
_sub, _abs = operator.sub, abs


def _rows(img):
    w, h, raw = img
    g = [(r * 77 + gg * 150 + b * 29) >> 8 for r, gg, b in zip(raw[0::3], raw[1::3], raw[2::3])]
    return [g[y * w:(y + 1) * w] for y in range(h)]


def _down(rows, f):
    if f == 1:
        return rows
    w = len(rows[0]) // f
    out = []
    for by in range(len(rows) // f):
        cs = [sum(c) for c in zip(*rows[by * f:(by + 1) * f])]
        out.append([sum(cs[bx * f:(bx + 1) * f]) // (f * f) for bx in range(w)])
    return out


def _scan(S, T, xs, ys):
    """-> [(sad, x, y)] for every top-left (x, y) in xs x ys."""
    th, tw = len(T), len(T[0])
    res = []
    for y in ys:
        win = S[y:y + th]
        for x in xs:
            s = 0
            for sr, tr in zip(win, T):
                s += sum(map(_abs, map(_sub, sr[x:x + tw], tr)))
            res.append((s, x, y))
    return res


def _score(scene, tmpl, x, y):
    sw = scene[0]
    tw, th, traw = tmpl
    s = 0
    for r in range(th):
        o = ((y + r) * sw + x) * 3
        s += sum(map(_abs, map(_sub, scene[2][o:o + tw * 3], traw[r * tw * 3:(r + 1) * tw * 3])))
    return s / (tw * th * 3 * 255)


def find(scene, tmpl, threshold=THRESHOLD, region=None, cands=8):
    """scene/tmpl: (w, h, rgb) or path/bytes. -> dict found,x,y,w,h,cx,cy,score (best match even if not found)."""
    scene = vr_screen.read_image(scene) if not isinstance(scene, tuple) else scene
    tmpl = vr_screen.read_image(tmpl) if not isinstance(tmpl, tuple) else tmpl
    ox, oy = (region[0], region[1]) if region else (0, 0)
    scene = vr_screen.crop(scene, region)
    sw, sh, tw, th = scene[0], scene[1], tmpl[0], tmpl[1]
    if tw > sw or th > sh:
        raise ScreenError(f"template {tw}x{th} is larger than the search area {sw}x{sh}")
    G, T = _rows(scene), _rows(tmpl)
    f = max(1, min(8, min(tw, th) // 8))
    gs, ts = _down(G, f), _down(T, f)
    cs = _scan(gs, ts, range(len(gs[0]) - len(ts[0]) + 1), range(len(gs) - len(ts) + 1))
    best = None
    for _, cx, cy in heapq.nsmallest(cands, cs):
        if f == 1:
            pts = [(cx, cy)]
        else:                                       # refine around the coarse hit at full resolution
            xs = range(max(0, cx * f - f), min(sw - tw, cx * f + f) + 1)
            ys = range(max(0, cy * f - f), min(sh - th, cy * f + f) + 1)
            pts = [(x, y) for _, x, y in heapq.nsmallest(1, _scan(G, T, xs, ys))]
        for x, y in pts:
            sc = _score(scene, tmpl, x, y)
            if best is None or sc < best[0]:
                best = (sc, x, y)
    sc, x, y = best
    x, y = x + ox, y + oy
    return {"found": sc <= threshold, "x": x, "y": y, "w": tw, "h": th, "cx": x + tw // 2, "cy": y + th // 2,
            "score": round(sc, 4)}


def touch_xy(r):
    """screen centre -> front touch panel coordinates (960x544)."""
    return min(959, r["cx"] * 2), min(543, r["cy"] * 2)


def fmt(r, threshold=None):
    s = f"x={r['x']} y={r['y']} w={r['w']} h={r['h']} cx={r['cx']} cy={r['cy']} score={r['score']:.4f}"
    return ("found " + s) if r["found"] else f"not found (best {s}" + (f" > {threshold})" if threshold is not None else ")")


def locate(c, tmpl, threshold=THRESHOLD, region=None, timeout=0.0, fb=None, poll=0.3, sleep=time.sleep,
           now=time.monotonic):
    """Screenshot + find, repeated until found or `timeout` s passed (one try if 0). Returns the last result."""
    end = now() + timeout
    best = None
    while True:
        r = find(vr_screen.read_image(c.shot(fb)), tmpl, threshold, region)
        if best is None or r["score"] < best["score"]:
            best = r
        if r["found"] or now() >= end:
            return r if r["found"] else dict(best, found=False)
        sleep(poll)


def step(c, base, ref, threshold=THRESHOLD, region=None, timeout=0, tap=False, ms=100):
    """test-runner step body: returns a message, raises AssertionError when not found."""
    p = os.path.join(base, ref)
    if not os.path.isfile(p):
        raise AssertionError(f"no template {p}")
    reg = vr_screen.parse_region(region)
    r = locate(c, vr_screen.read_image(p), float(threshold), reg, float(timeout))
    if not r["found"]:
        raise AssertionError(fmt(r, float(threshold)) + f" for {os.path.basename(p)}")
    if tap:
        x, y = touch_xy(r)
        c.ok(f"touch {x} {y} {int(ms)}")
    return fmt(r)


def run(c, cmd, rest, fb=None, out=print):
    ap = argparse.ArgumentParser(prog=cmd)
    ap.add_argument("pos", nargs="*")
    ap.add_argument("--threshold", type=float, default=THRESHOLD)
    ap.add_argument("--region")
    ap.add_argument("--timeout", type=float)
    ap.add_argument("--ms", type=int, default=100)
    try:
        a = ap.parse_args(rest)
    except SystemExit:
        raise ScreenError(f"usage: {cmd} <ref.png> [--threshold t] [--region x,y,w,h]"
                          + (" [--timeout s]" if cmd != "find-image" else "") + (" [--ms hold]" if cmd == "tap-image" else ""))
    if len(a.pos) != 1:
        raise ScreenError(f"usage: {cmd} <ref.png> [--threshold t] [--region x,y,w,h]")
    reg = vr_screen.parse_region(a.region) if a.region else None
    tmpl = vr_screen.read_image(a.pos[0])
    timeout = a.timeout if a.timeout is not None else (30.0 if cmd == "wait-for-image" else 0.0)
    r = locate(c, tmpl, a.threshold, reg, timeout, fb)
    out(fmt(r, a.threshold))
    if not r["found"]:
        raise ScreenError(f"{cmd}: no match" + (f" within {timeout:g} s" if timeout else ""))
    if cmd == "tap-image":
        x, y = touch_xy(r)
        out(c.ok(f"touch {x} {y} {a.ms}"))
    return r


# ---------------------------------------------------------------- selftest ----
def _synth(w, h, seed=1, block=1):
    """deterministic unique scene of block x block random-colour cells"""
    s, cells = seed, {}
    for cy in range((h + block - 1) // block):
        for cx in range((w + block - 1) // block):
            s = (s * 1103515245 + 12345) & 0x7FFFFFFF
            cells[cx, cy] = bytes(((s >> 16) & 255, (s >> 8) & 255, s & 255))
    return w, h, b"".join(cells[x // block, y // block] for y in range(h) for x in range(w))


def selftest():
    import random
    sc = _synth(480, 272, 1, 3)
    for (x, y, tw, th) in ((0, 0, 20, 20), (123, 77, 40, 30), (400, 240, 80, 32), (11, 5, 6, 6), (200, 100, 120, 90)):
        t = vr_screen.crop(sc, (x, y, tw, th))
        t0 = time.monotonic()
        r = find(sc, t)
        assert (r["x"], r["y"]) == (x, y) and r["score"] == 0 and r["found"], (x, y, tw, th, r)
        assert time.monotonic() - t0 < 3, "too slow"
        r2 = find(sc, t, region=(max(0, x - 5), max(0, y - 5), min(480 - max(0, x - 5), tw + 12), min(272 - max(0, y - 5), th + 12)))
        assert (r2["x"], r2["y"]) == (x, y), r2                       # region offsets are mapped back
    # tolerance: brightness shift + noise still lands on the right spot, a different image is rejected
    x, y, tw, th = 150, 90, 48, 36
    sc = _synth(480, 272, 5, 6)
    t = vr_screen.crop(sc, (x, y, tw, th))
    rnd = random.Random(3)
    t2 = (tw, th, bytes(min(255, max(0, v + 12 + rnd.randint(-6, 6))) for v in t[2]))
    r = find(sc, t2, 0.08)
    assert (r["x"], r["y"]) == (x, y) and r["found"] and 0.03 < r["score"] < 0.08, r
    other = _synth(48, 36, seed=99)
    r = find(sc, other)
    assert not r["found"] and r["score"] > 0.15, r
    # a smooth gradient scene with one bright square (what a game screen looks like)
    w, h = 480, 272
    px = bytearray(w * h * 3)
    for yy in range(h):
        for xx in range(w):
            o = (yy * w + xx) * 3
            px[o:o + 3] = bytes((xx // 3 & 255, yy // 2 & 255, 40))
    for yy in range(180, 200):
        for xx in range(300, 330):
            o = (yy * w + xx) * 3
            px[o:o + 3] = b"\xff\xff\x00"
    t = (30, 20, b"\xff\xff\x00" * 600)
    r = find((w, h, bytes(px)), t)
    assert (r["x"], r["y"], r["found"]) == (300, 180, True) and (r["cx"], r["cy"]) == (315, 190), r
    assert touch_xy(r) == (630, 380) and touch_xy({"cx": 479, "cy": 271}) == (958, 542)
    try:
        find(sc, _synth(500, 10))
        raise AssertionError
    except ScreenError:
        pass
    print("vr_find selftest OK: exact hits at 5 sizes, region offset, noise tolerance, reject, flat-colour square")


def runner_selftest(c):
    """test-runner steps + CLI commands against FakeVita (static periodic screen)."""
    import json, tempfile, vr_test
    out = lambda *a, **k: None
    with tempfile.TemporaryDirectory() as d:
        shot = vr_screen.read_image(c.shot())
        vr_screen.write_png(vr_screen.crop(shot, (10, 20, 40, 30))[2], 40, 30, os.path.join(d, "tpl.png"))
        vr_screen.write_png(_synth(40, 30, 7)[2], 40, 30, os.path.join(d, "nope.png"))
        sc = os.path.join(d, "f.json")
        ok = [{"do": "find_image", "ref": "tpl.png"}, {"do": "tap_image", "ref": "tpl.png", "ms": 50},
              {"do": "wait_image", "ref": "tpl.png", "timeout": 2, "region": [0, 0, 300, 200]}]
        json.dump({"steps": ok}, open(sc, "w"))
        r = vr_test.run_script(c, sc, os.path.join(d, "o1"), out=out, bundle=False)
        assert r["ok"] and r["total"] == 3, r
        json.dump({"steps": [{"do": "find_image", "ref": "nope.png"}]}, open(sc, "w"))
        r = vr_test.run_script(c, sc, os.path.join(d, "o2"), out=out, bundle=False)
        assert not r["ok"] and r["failed"] == 1, r
        lines = []
        run(c, "find-image", [os.path.join(d, "tpl.png")], out=lines.append)
        assert lines[0].startswith("found x=") and "score=0.0000" in lines[0], lines
        run(c, "tap-image", [os.path.join(d, "tpl.png"), "--ms", "50"], out=lines.append)
        assert lines[-1] == "ok", lines
        t0 = time.monotonic()
        try:
            run(c, "wait-for-image", [os.path.join(d, "nope.png"), "--timeout", "0.5"], out=lines.append)
            raise AssertionError
        except ScreenError as e:
            assert "no match" in str(e) and time.monotonic() - t0 >= 0.4, e
    return "find-image/tap-image/wait-for-image CLI + find_image/tap_image/wait_image steps"


if __name__ == "__main__":
    selftest() if sys.argv[1:2] == ["selftest"] else print(__doc__)
