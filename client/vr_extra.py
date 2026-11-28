"""vr_extra: record-video, ab / ab-run, profile, lagcheck + their web UI parts (stdlib only).

  record-video [--secs N=5] [--out f.gif|f.mp4] [--fps F=10] [--scale 1|2|4|8 =2] [--stamp]
        Captures the delta stream (`stream`) and writes a GIF (pure-python LZW, 3-3-2 colours) or, for .mp4,
        an H.264 file via ffmpeg if it is on PATH (else falls back to .gif). --stamp burns "time fps" into the
        corner (fps = stream frames delivered per second, not the game's fps). Identical frames are merged.
  ab-run <label> [--secs N=30 | --script s.json|.py] [--dir D] [--tick s=1]
        One measured run: samples `fps 1` (frame ms), `perf` (cpu/temp/battery) and `netping` while the
        script (vr_test runner) or a fixed duration runs; saved to D/<label>.json (default ~/.vita-remote/ab).
  ab <A> <B> [--out report.html] [--gap s=0] [--secs N=30] [--dir D] [--tick s=1]
        A/B = test script (.json/.py) | seconds | saved ab-run label or file. Scripts/durations are run now
        (A then B, --gap seconds between so you can swap the build); writes an HTML report (inline SVG
        charts, medians/p95/worst) and prints a verdict (B REGRESSED / IMPROVED / NO SIGNIFICANT DIFFERENCE).
  profile list | profile apply <name> [--yes] [--dry-run] [--dir D]
        Power/perf presets (clock + brightness through the normal commands, ranges clamped). Built-ins plus
        D/profiles.json: {"name": {"desc": "..", "clock": "reset" | {"cpu": 333, ..}, "brightness": 40}}.
  lagcheck
        Is lag Wi-Fi or the app? netping (jitter/loss) + speedtest (own speedserver) + wifi + fps/frame
        times of the foreground app + stream KB/s -> verdict with evidence (heuristic thresholds below).
"""
import argparse, collections, html, json, math, os, re, shutil, struct, subprocess, sys, tempfile, threading, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vita_remote as vr
import vr_screen, vr_test

import vr_paths
DATA = vr_paths.data_dir()
LABEL = re.compile(r"[\w-]{1,40}", re.A)
JOB_POLL = 0.5                     # nstatus poll interval (tests shrink it)


class ExtraError(Exception):
    pass


def _quiet(*a, **k):
    pass


# ------------------------------------------------------------------ stats ----
def med(v):
    v = sorted(v)
    n = len(v)
    return None if not n else v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def pctl(v, p):
    v = sorted(v)
    return None if not v else v[max(0, math.ceil(p / 100 * len(v)) - 1)]


def _f(x):
    try:
        x = float(x)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------ GIF / video ----
_TR = bytes(v & 0xE0 for v in range(256))
_TG = bytes((v >> 3) & 0x1C for v in range(256))
_TB = bytes(v >> 6 for v in range(256))
PAL = bytes(x for i in range(256) for x in ((i >> 5) * 255 // 7, ((i >> 2) & 7) * 255 // 7, (i & 3) * 255 // 3))


def quant(rgb):
    """RGB bytes -> RGB332 palette indices (bigint OR of the translated channel planes: no per-pixel loop)."""
    rgb = bytes(rgb)
    v = (int.from_bytes(rgb[0::3].translate(_TR), "big") | int.from_bytes(rgb[1::3].translate(_TG), "big")
         | int.from_bytes(rgb[2::3].translate(_TB), "big"))
    return v.to_bytes(len(rgb) // 3, "big")


def lzw(data):
    """GIF LZW, min code size 8. Clears the table before it overflows."""
    out, st = bytearray(), [0, 0]          # st = bit accumulator, bit count

    def put(code, size):
        st[0] |= code << st[1]
        st[1] += size
        while st[1] >= 8:
            out.append(st[0] & 255)
            st[0] >>= 8
            st[1] -= 8
    size, nxt, d = 9, 258, {}
    put(256, size)
    p = data[0]
    for c in data[1:]:
        k = (p << 8) | c
        q = d.get(k)
        if q is not None:
            p = q
            continue
        put(p, size)
        d[k] = nxt
        if nxt == (1 << size) and size < 12:
            size += 1
        nxt += 1
        if nxt > 4094:
            put(256, size)
            d.clear()
            nxt, size = 258, 9
        p = c
    put(p, size)
    if nxt == (1 << size) and size < 12:   # the decoder's table grows once more after this last code
        size += 1
    put(257, size)
    if st[1]:
        out.append(st[0] & 255)
    return bytes(out)


def write_gif(path, w, h, frames):
    """frames: [(rgb bytes, seconds)]"""
    g = bytearray(b"GIF89a" + struct.pack("<HHBBB", w, h, 0xF7, 0, 0) + PAL
                  + b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00")
    for rgb, dur in frames:
        g += b"\x21\xf9\x04\x04" + struct.pack("<H", max(2, round(dur * 100))) + b"\x00\x00"
        g += b"\x2c" + struct.pack("<HHHHB", 0, 0, w, h, 0) + b"\x08"
        z = lzw(quant(rgb))
        for i in range(0, len(z), 255):
            g += bytes((len(z[i:i + 255]),)) + z[i:i + 255]
        g += b"\x00"
    with open(path, "wb") as f:
        f.write(g + b"\x3b")


FONT = {"0": (7, 5, 5, 5, 7), "1": (2, 6, 2, 2, 7), "2": (7, 1, 7, 4, 7), "3": (7, 1, 7, 1, 7), "4": (5, 5, 7, 1, 1),
        "5": (7, 4, 7, 1, 7), "6": (7, 4, 7, 5, 7), "7": (7, 1, 1, 1, 1), "8": (7, 5, 7, 5, 7), "9": (7, 5, 7, 1, 7),
        ":": (0, 2, 0, 2, 0), ".": (0, 0, 0, 0, 2), "s": (3, 4, 2, 1, 6), "f": (3, 4, 6, 4, 4), "p": (6, 5, 6, 4, 4)}


def stamp(rgb, w, h, text, s=2):
    """Black box + white 3x5 text in the top-left corner (clipped to the image)."""
    f = bytearray(rgb)
    bw, bh = min(w, (len(text) * 4 + 1) * s), min(h, 7 * s)
    for y in range(bh):
        f[y * w * 3:(y * w + bw) * 3] = bytes(bw * 3)
    for i, ch in enumerate(text):
        for r, bits in enumerate(FONT.get(ch, ())):
            for cb in range(3):
                if bits >> (2 - cb) & 1:
                    for dy in range(s):
                        for dx in range(s):
                            x, y = s + (i * 4 + cb) * s + dx, s + r * s + dy
                            if x < w and y < h:
                                f[(y * w + x) * 3:(y * w + x) * 3 + 3] = b"\xff\xff\xff"
    return bytes(f)


def stream_poll(s, clock=time.monotonic):
    """poll() for capture(): -> (rgb or None if unchanged, frames delivered in the last second)."""
    arr, first = collections.deque(), [True]

    def poll():
        k, v = s.event()
        if k != "frame":
            return None, len(arr)
        now = clock()
        arr.append(now)
        while now - arr[0] > 1.0:
            arr.popleft()
        ch, first[0] = v or first[0], False
        return (bytes(s.frame) if ch else None), len(arr)
    return poll


def capture(poll, secs, stop=None, max_frames=600, clock=time.monotonic):
    """-> ([(t, rgb, rate)] of changed frames, elapsed s), both relative to the first frame."""
    t0, frames = clock(), []
    while clock() - t0 < secs and not (stop and stop.is_set()) and len(frames) < max_frames:
        rgb, rate = poll()
        if rgb is not None:
            frames.append((clock() - t0, rgb, rate))
    el = clock() - t0
    if frames:
        o = frames[0][0]
        frames, el = [(t - o, r, q) for t, r, q in frames], el - o
    return frames, max(el, 0.05)


def _dedupe(frames, el):
    """[(t, rgb, rate)] -> [[t, rgb, rate, duration]] with identical neighbours merged."""
    ts, keep = [f[0] for f in frames] + [el], []
    for i, (t, rgb, rate) in enumerate(frames):
        d = max(0.0, ts[i + 1] - t)
        if keep and keep[-1][1] == rgb:
            keep[-1][3] += d
        else:
            keep.append([t, rgb, rate, d])
    return keep


def _label(t, rate):
    return f"{t:05.1f}s {rate:.0f}fps"


def write_mp4(ff, path, w, h, keep, el, fps, stamp_on):
    p = subprocess.Popen([ff, "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
                          "-r", str(fps), "-i", "-", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-pix_fmt", "yuv420p",
                          os.path.abspath(path)], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    j = 0
    try:
        for i in range(max(1, round(el * fps))):
            t = i / fps
            while j + 1 < len(keep) and keep[j + 1][0] <= t:
                j += 1
            rgb = keep[j][1]
            p.stdin.write(stamp(rgb, w, h, _label(t, keep[j][2])) if stamp_on else rgb)
        p.stdin.close()
    except BrokenPipeError:
        pass
    err = p.stderr.read().decode("utf-8", "replace")[-300:].strip()
    if p.wait():
        raise ExtraError(f"ffmpeg failed: {err}")


def _ext(path):
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".gif", ".mp4"):
        raise ExtraError("--out must end in .gif or .mp4")
    return ext


def save_video(frames, el, w, h, path, stamp_on=False, fps=10, out=print):
    """-> path actually written (an .mp4 request falls back to .gif without ffmpeg)."""
    if not frames:
        raise ExtraError("no frames captured")
    ext = _ext(path)
    keep = _dedupe(frames, el)
    if ext == ".mp4":
        ff = vr_paths.which("ffmpeg")
        if ff:
            write_mp4(ff, path, w, h, keep, el, fps, stamp_on)
            return path
        out("ffmpeg not found on PATH: writing a GIF instead")
        path = path[:-4] + ".gif"
    write_gif(path, w, h, [(stamp(r, w, h, _label(t, q)) if stamp_on else r, d) for t, r, q, d in keep])
    return path


def record_video(c, secs=5.0, path=None, fps=10, scale=2, stamp_on=False, out=print):
    path = path or time.strftime("vita-%Y%m%d-%H%M%S.gif")
    _ext(path)
    s = vr_screen.Stream(c, fps, scale)
    try:
        frames, el = capture(stream_poll(s), secs)
    finally:
        try:
            s.stop()
        except (vr_screen.ScreenError, OSError):
            pass
    p = save_video(frames, el, s.w, s.h, path, stamp_on, fps, out)
    out(f"saved {p} ({len(frames)} changed frames, {el:.1f}s, {os.path.getsize(p) // 1024} KB)")
    return p


# ------------------------------------------------------------------- A/B ----
def parse_fps(reply):
    p = reply.split()
    if len(p) < 2 or p[0] != "fps":
        return {}
    k = vr_test.kv(reply)
    return {"fps": _f(p[1]), "avg_ms": _f(k.get("avg")), "worst_ms": _f(k.get("worst")),
            "hitches": _f(k.get("hitches")), "flips": _f(k.get("flips")), "title": k.get("title")}


def sample_row(c, t0):
    row = {"t": round(time.monotonic() - t0, 1)}
    try:
        row.update(parse_fps(c.ok("fps 1")))
    except Exception:
        pass
    try:
        p = vr_test.kv(c.ok("perf"))
        loads = [float(x) for x in p.get("cpu_load", "").split("/") if x.isdigit()]
        row["cpu"] = round(sum(loads) / len(loads), 1) if loads else None
        for k in ("temp_c", "batt_pct"):
            v = _f(p.get(k))
            row[k] = v if v is not None and v >= 0 else None
    except Exception:
        pass
    return row


def net_row(c, host, port=None, n=3):
    st = c.job(f"netping {host} {n}" + (f" {port}" if port else ""), poll=JOB_POLL, out=_quiet)
    k = vr_test.kv(st)
    a, j = _f(k.get("avg")), _f(k.get("jitter"))
    return {"rtt_ms": a / 1000 if a is not None else None, "jitter_ms": j / 1000 if j is not None else None,
            "loss": _f(k.get("loss_pct"))}


class Sampler(threading.Thread):
    """Own connection, samples until .stop is set; netping every `net_every` ticks."""

    def __init__(self, c, net_host=None, tick=1.0, net_every=10):
        super().__init__(daemon=True)
        self.c, self.net_host, self.tick, self.net_every = c, net_host, tick, net_every
        self.stop, self.rows, self.err = threading.Event(), [], None

    def run(self):
        t0, i, bad = time.monotonic(), 0, 0
        while not self.stop.is_set():
            t1 = time.monotonic()
            row = sample_row(self.c, t0)
            if self.net_host and i % self.net_every == 0:
                try:
                    row.update(net_row(self.c, self.net_host))
                except Exception:
                    pass
            bad = 0 if len(row) > 1 else bad + 1
            if bad >= 5:
                self.err = "the Vita stopped answering"
                return
            self.rows.append(row)
            i += 1
            self.stop.wait(max(0.0, self.tick - (time.monotonic() - t1)))


def summarize(rows):
    def col(k):
        return [x for x in (_f(r.get(k)) for r in rows if isinstance(r, dict)) if x is not None]
    fps, avg, wst, cpu, tmp, bat = (col(k) for k in ("fps", "avg_ms", "worst_ms", "cpu", "temp_c", "batt_pct"))
    rtt, loss, hit = col("rtt_ms"), col("loss"), col("hitches")
    return {"samples": len(rows), "fps_med": med(fps), "fps_p5": pctl(fps, 5), "avg_ms_med": med(avg),
            "avg_ms_p95": pctl(avg, 95), "worst_ms_p95": pctl(wst, 95), "worst_ms_max": max(wst, default=None),
            "hitches": sum(hit) if hit else None, "cpu_med": med(cpu), "temp_max": max(tmp, default=None),
            "batt_drop": bat[0] - bat[-1] if len(bat) > 1 else None, "rtt_ms_p95": pctl(rtt, 95),
            "loss_max": max(loss, default=None)}


# key, label, unit, lower is better, relative threshold, absolute floor, headline (decides the verdict)
METRICS = (("fps_med", "fps median", "fps", False, .05, 1, True), ("fps_p5", "fps p5 (low)", "fps", False, .10, 2, False),
           ("avg_ms_med", "frame ms median", "ms", True, .10, 1, True), ("avg_ms_p95", "frame ms p95", "ms", True, .10, 1.5, True),
           ("worst_ms_p95", "worst frame p95", "ms", True, .25, 5, False), ("worst_ms_max", "worst frame max", "ms", True, .25, 5, True),
           ("hitches", "hitches (total)", "", True, .25, 2, False), ("cpu_med", "cpu load median", "%", True, .10, 3, False),
           ("temp_max", "temp max", "C", True, 0, 2, False), ("batt_drop", "battery drop", "%", True, 0, 2, False),
           ("rtt_ms_p95", "net rtt p95", "ms", True, .25, 2, False), ("loss_max", "net loss max", "%", True, 0, 1, False))


def compare(sa, sb):
    """-> (rows, verdict). status: better|worse|same|n/a from B's side."""
    rows = []
    for key, label, unit, lower, rel, floor, head in METRICS:
        a, b = sa.get(key), sb.get(key)
        if a is None or b is None:
            st, d = "n/a", None
        else:
            d = b - a
            st = "same" if abs(d) < max(floor, rel * abs(a)) else "worse" if (d > 0) == lower else "better"
        rows.append({"key": key, "label": label, "unit": unit, "a": a, "b": b, "delta": d, "status": st, "head": head})
    heads = [r for r in rows if r["head"] and r["status"] != "n/a"]
    worse, better = [r["label"] for r in heads if r["status"] == "worse"], [r["label"] for r in heads if r["status"] == "better"]
    if not heads:
        v = "INCONCLUSIVE: no fps data in one of the runs (was an app in the foreground?)"
    elif worse:
        v = "B REGRESSED: " + ", ".join(worse)
    elif better:
        v = "B IMPROVED: " + ", ".join(better)
    else:
        v = "NO SIGNIFICANT DIFFERENCE in fps / frame times"
    side = [r["label"] for r in rows if not r["head"] and r["status"] == "worse"]
    return rows, v + (f" (also worse: {', '.join(side)})" if side else "")


def _fmt(v):
    return "-" if v is None else f"{v:.1f}" if abs(v) < 1000 else f"{v:.0f}"


def _svg_bars(rows):
    out = []
    for i, r in enumerate(rows):
        y, m = 8 + i * 34, max(r["a"], r["b"], 1e-9)
        out.append(f'<text x="0" y="{y + 12}" class="t">{html.escape(r["label"])} ({html.escape(r["unit"])})</text>')
        for j, (k, v) in enumerate((("a", r["a"]), ("b", r["b"]))):
            wd = max(1, 300 * v / m)
            out.append(f'<rect x="150" y="{y + j * 12}" width="{wd:.0f}" height="10" class="{k}"/>'
                       f'<text x="{154 + wd:.0f}" y="{y + 9 + j * 12}" class="t">{_fmt(v)}</text>')
    return f'<svg viewBox="0 0 560 {34 * len(rows) + 8}" role="img" aria-label="Medians and worst values, A vs B">{"".join(out)}</svg>'


def _svg_line(title, ra, rb, key, unit):
    pts = {"a": [(r["t"], r[key]) for r in ra if r.get(key) is not None], "b": [(r["t"], r[key]) for r in rb if r.get(key) is not None]}
    allv = [v for s in pts.values() for _, v in s]
    if not allv:
        return f'<p class="t">{html.escape(title)}: no data</p>'
    vmax, tmax = max(allv) * 1.1 or 1, max(t for s in pts.values() for t, _ in s) or 1
    g = [f'<text x="40" y="12" class="t">{html.escape(title)} ({html.escape(unit)})</text>',
         '<line x1="40" y1="150" x2="540" y2="150" class="ax"/><line x1="40" y1="20" x2="40" y2="150" class="ax"/>',
         f'<text x="2" y="24" class="t">{vmax:.0f}</text><text x="2" y="150" class="t">0</text><text x="500" y="166" class="t">{tmax:.0f}s</text>']
    for k, s in pts.items():
        if s:
            pp = " ".join("%.1f,%.1f" % (40 + 500 * t / tmax, 150 - 130 * v / vmax) for t, v in s)
            g.append(f'<polyline class="l{k}" fill="none" points="{pp}"/>')
    return f'<svg viewBox="0 0 560 170" role="img" aria-label="{html.escape(title)} over time">{"".join(g)}</svg>'


def report_html(A, B):
    rows, verdict = compare(A["summary"], B["summary"])
    e = html.escape
    tr = "".join("<tr class=\"%s\"><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>"
                 % (r["status"], e(r["label"]), _fmt(r["a"]), _fmt(r["b"]), "-" if r["delta"] is None else "%+.1f" % r["delta"], r["status"])
                 for r in rows)
    bars = _svg_bars([r for r in rows if r["key"] in ("fps_med", "avg_ms_med", "avg_ms_p95", "worst_ms_p95", "worst_ms_max", "cpu_med")
                      and r["a"] is not None and r["b"] is not None])
    lines = "".join(_svg_line(t, A["rows"], B["rows"], k, u) for t, k, u in
                    (("fps", "fps", "fps"), ("frame time (avg per second)", "avg_ms", "ms"), ("worst frame per second", "worst_ms", "ms"),
                     ("cpu load", "cpu", "%"), ("temperature", "temp_c", "C"), ("net rtt", "rtt_ms", "ms")))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Vita A/B report</title><style>
:root{{--bg:#fff;--fg:#14171c;--mute:#586070;--a:#1d58d6;--b:#d9731a;--bad:#b3261e;--good:#17743a;--bd:#dde0e7;color-scheme:light dark}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0e1013;--fg:#e8eaef;--mute:#9aa1b0;--a:#6aa8ff;--b:#f2a14b;--bad:#ff7b7b;--good:#52d68a;--bd:#2a2f3a}}}}
body{{margin:0 auto;max-width:760px;padding:16px;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif}}
h1{{font-size:18px}}table{{border-collapse:collapse;width:100%}}td,th{{padding:5px 8px;border-bottom:1px solid var(--bd);text-align:right}}td:first-child,th:first-child{{text-align:left}}
tr.worse td:last-child{{color:var(--bad);font-weight:600}}tr.better td:last-child{{color:var(--good);font-weight:600}}
svg{{width:100%;height:auto;margin:8px 0}}.t{{font:11px system-ui,sans-serif;fill:var(--mute)}}p.t{{fill:none;color:var(--mute)}}.a{{fill:var(--a)}}.b{{fill:var(--b)}}.ax{{stroke:var(--bd);stroke-width:1}}
.la,.lb{{stroke-width:2}}.la{{stroke:var(--a)}}.lb{{stroke:var(--b)}}
.v{{padding:10px 12px;border:1px solid var(--bd);border-radius:8px;font-weight:600}}.sa{{color:var(--a)}}.sb{{color:var(--b)}}</style></head><body>
<h1>Vita A/B performance report</h1><p><b class="sa">A</b> = {e(A["label"])} ({A["summary"]["samples"]} samples) &nbsp; <b class="sb">B</b> = {e(B["label"])} ({B["summary"]["samples"]} samples)</p>
<p class="v">{e(verdict)}</p>{bars}<table><tr><th>metric</th><th>A</th><th>B</th><th>B-A</th><th>B is</th></tr>{tr}</table>{lines}
<p class="t">Thresholds: fps +/-5% (min 1), frame ms +/-10% (min 1), worst frame +/-25% (min 5 ms), cpu +/-10% (min 3 pts), temp 2 C, battery 2 pts, rtt +/-25% (min 2 ms), loss 1 pt.
Each fps sample is a 1 s window: "median/p95 of frame ms" are over per-window averages, "worst" over per-window maxima. Lines: A blue, B orange.</p></body></html>"""


def measure(c, target, label, tick=1.0, say=print):
    """Run `target` ('secs', n) | ('script', path) on c while a second connection samples. -> run dict."""
    kind, val = target
    c2 = type(c)(c.host, c.token, port=c.s.getpeername()[1], timeout=30)
    smp = Sampler(c2, c.s.getsockname()[0], tick)
    smp.start()
    meta = {"kind": kind, "target": str(val), "ok": True}
    try:
        if kind == "script":
            with tempfile.TemporaryDirectory() as d:
                meta["ok"] = bool(vr_test.run_script(c, val, d, bundle=False, out=say)["ok"])
        else:
            time.sleep(val)
    finally:
        smp.stop.set()
        smp.join(timeout=tick + 20)
        c2.close()
    if smp.err:
        say(f"warning: sampler stopped: {smp.err}")
    if not meta["ok"]:
        say("warning: the script failed; the samples cover the failed run")
    return {"label": label, "rows": smp.rows, "summary": summarize(smp.rows), "meta": meta}


def _resolve(spec, d):
    if re.fullmatch(r"\d+(?:\.\d+)?", spec):
        return ("secs", float(spec))
    p = spec if os.path.isfile(spec) else os.path.join(d, spec + ".json") if LABEL.fullmatch(spec) else spec
    if not os.path.isfile(p):
        raise ExtraError(f"{spec!r}: not a seconds value, script, or saved ab-run label in {d}")
    if p.endswith(".py"):
        return ("script", p)
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict) and isinstance(data.get("rows"), list):
        rows = [r for r in data["rows"] if isinstance(r, dict)][:20000]
        return ("run", {"label": str(data.get("label") or os.path.basename(p))[:60], "rows": rows, "summary": summarize(rows)})
    return ("script", p)


def _run_label(kind, val):
    return os.path.basename(val) if kind == "script" else f"{val:g}s run"


def ab_cmd(c, cmd, rest, out=print):
    ap = argparse.ArgumentParser(prog=cmd)
    ap.add_argument("pos", nargs="*")
    ap.add_argument("--out"); ap.add_argument("--dir", default=os.path.join(DATA, "ab"))
    ap.add_argument("--secs", type=float, default=30); ap.add_argument("--gap", type=float, default=0)
    ap.add_argument("--script"); ap.add_argument("--tick", type=float, default=1.0)
    a = ap.parse_args(rest)
    if a.tick < 0.05 or not 1 <= a.secs <= 3600 or not 0 <= a.gap <= 3600:
        raise ExtraError("--tick >= 0.05, --secs 1-3600, --gap 0-3600")
    if cmd == "ab-run":
        if len(a.pos) != 1 or not LABEL.fullmatch(a.pos[0]):
            raise ExtraError("usage: ab-run <label> [--secs N | --script f] [--dir D]")
        r = measure(c, ("script", a.script) if a.script else ("secs", a.secs), a.pos[0], a.tick, out)
        os.makedirs(a.dir, exist_ok=True)
        p = os.path.join(a.dir, a.pos[0] + ".json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"label": r["label"], "rows": r["rows"], "meta": r["meta"]}, f)
        out(f"saved {p}: " + ", ".join(f"{k}={_fmt(v)}" for k, v in r["summary"].items() if v is not None))
        return r
    if len(a.pos) != 2:
        raise ExtraError("usage: ab <A> <B> [--out report.html] [--gap s]  (A/B: script | seconds | saved label)")
    specs = [_resolve(s, a.dir) for s in a.pos]
    runs = []
    for i, (kind, val) in enumerate(specs):
        if kind == "run":
            runs.append(val)
            continue
        if i and a.gap > 0:
            out(f"waiting {a.gap:g}s (swap the build now)")
            time.sleep(a.gap)
        out(f"--- run {'AB'[i]}: {_run_label(kind, val)}")
        runs.append(measure(c, (kind, val), _run_label(kind, val), a.tick, out))
    path = a.out or time.strftime("vita-ab-%Y%m%d-%H%M%S.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(report_html(*runs))
    rows, verdict = compare(runs[0]["summary"], runs[1]["summary"])
    for r in rows:
        if r["status"] != "n/a":
            out(f"{r['label']:18} A {_fmt(r['a']):>8}  B {_fmt(r['b']):>8}  {r['status']}")
    out(f"VERDICT: {verdict}\nreport {path}")
    return verdict


# --------------------------------------------------------------- profiles ----
LIMITS = {"cpu": (41, 444), "gpu": (41, 222), "bus": (55, 222), "xbar": (55, 222)}   # same clamps as the plugin / UI hint
BRIGHT = (5, 100)                                                                    # never fully black
BUILTIN = {"battery": {"desc": "save power: cpu 222, gpu/bus/xbar 111, brightness 30",
                       "clock": {"cpu": 222, "gpu": 111, "bus": 111, "xbar": 111}, "brightness": 30},
           "balanced": {"desc": "default clocks, brightness 50", "clock": "reset", "brightness": 50},
           "performance": {"desc": "max clocks (cpu 444, gpu/bus/xbar 222), brightness 70; hotter, drains faster",
                           "clock": {"cpu": 444, "gpu": 222, "bus": 222, "xbar": 222}, "brightness": 70},
           "dev-bright": {"desc": "default clocks, brightness 100 (screen capture / outdoor dev)", "clock": "reset", "brightness": 100}}


def _clean(v):
    """Validate one user profile -> dict or raise ValueError."""
    if not isinstance(v, dict) or not set(v) <= {"desc", "clock", "brightness"} or not ({"clock", "brightness"} & set(v)):
        raise ValueError("needs clock and/or brightness (+ optional desc)")
    c, b = v.get("clock"), v.get("brightness")
    if "clock" in v and c != "reset" and not (isinstance(c, dict) and c and set(c) <= set(LIMITS)
                                              and all(type(x) is int for x in c.values())):
        raise ValueError('clock: "reset" or {"cpu"|"gpu"|"bus"|"xbar": int}')
    if "brightness" in v and type(b) is not int:
        raise ValueError("brightness: int")
    out = {k: v[k] for k in ("clock", "brightness") if k in v}
    out["desc"] = str(v.get("desc", ""))[:100]
    return out


def load_profiles(data_dir=None):
    profs, warn = {k: dict(v) for k, v in BUILTIN.items()}, []
    try:
        with open(os.path.join(data_dir or DATA, "profiles.json"), encoding="utf-8") as f:
            user = json.load(f)
        if not isinstance(user, dict):
            raise ValueError("top level must be an object")
    except FileNotFoundError:
        user = {}
    except (OSError, ValueError) as e:
        user = {}
        warn.append(f"profiles.json ignored: {e}")
    for n, v in user.items():
        try:
            if not LABEL.fullmatch(n):
                raise ValueError("name: letters, digits, _ -")
            profs[n] = _clean(v)
        except ValueError as e:
            warn.append(f"profile {n[:40]!r} skipped: {e}")
    return profs, warn


def plan(p):
    """-> (command lines, clamp notes)"""
    lines, notes = [], []
    c = p.get("clock")
    if c == "reset":
        lines.append("clock reset")
    for d, m in (c.items() if isinstance(c, dict) else ()):
        lo, hi = LIMITS[d]
        n = min(hi, max(lo, m))
        if n != m:
            notes.append(f"{d} {m} -> {n}")
        lines.append(f"clock {d} {n}")
    if p.get("brightness") is not None:
        n = min(BRIGHT[1], max(BRIGHT[0], p["brightness"]))
        if n != p["brightness"]:
            notes.append(f"brightness {p['brightness']} -> {n}")
        lines.append(f"brightness {n}")
    return lines, notes


def apply_profile(send, p, say=print):
    for line in plan(p)[0]:
        r = send(line)
        say(f"{line} -> {r}")
        if r.startswith("err"):
            raise ExtraError(f"{line}: {r}")


def profile_cmd(c, rest, out=print, ask=None, data_dir=None):
    ap = argparse.ArgumentParser(prog="profile")
    ap.add_argument("pos", nargs="*")
    ap.add_argument("--yes", action="store_true"); ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--dir")
    a = ap.parse_args(rest)
    profs, warn = load_profiles(a.dir or data_dir)
    for w in warn:
        out("warning: " + w)
    if a.pos == ["list"]:
        for n, p in profs.items():
            ln, notes = plan(p)
            out(f"{n:12} {p['desc']}  [{'; '.join(ln)}]" + (f"  (clamped: {', '.join(notes)})" if notes else ""))
        return
    if len(a.pos) != 2 or a.pos[0] != "apply" or a.pos[1] not in profs:
        raise ExtraError("usage: profile list | profile apply <" + "|".join(profs) + "> [--yes] [--dry-run]")
    p = profs[a.pos[1]]
    ln, notes = plan(p)
    out(f"profile {a.pos[1]}: " + "; ".join(ln) + (f"  (clamped: {', '.join(notes)})" if notes else ""))
    if a.dry_run:
        return
    if not a.yes and not (ask and ask("apply? Wrong clocks can hang the running app [y/N] ").strip().lower() == "y"):
        raise ExtraError("not applied: confirm with --yes (or answer y at the prompt)")
    apply_profile(c.ok, p, out)


# --------------------------------------------------------------- lagcheck ----
NET_LOSS, NET_JITTER_MS, NET_RTT_MS, NET_MIN_KBPS, WIFI_MIN_DBM = 2.0, 15.0, 50.0, 3000, -80
APP_MIN_FPS, APP_HITCH_PER_S, APP_WORST_MS = 28.0, 1.0, 100.0


def decide(net, speed, wifi, app, strm=None):
    """Pure verdict from parsed evidence dicts (None = not measured). -> (verdict, [(level, text)])"""
    ev, nbad, abad = [], [], []
    if net:
        if net["loss"] >= NET_LOSS:
            nbad.append(f"packet loss {net['loss']:.0f}%")
        if net["jitter"] > NET_JITTER_MS:
            nbad.append(f"jitter {net['jitter']:.0f} ms")
        if net["rtt"] > NET_RTT_MS:
            nbad.append(f"rtt {net['rtt']:.0f} ms")
        ev.append(("BAD" if nbad else "ok", f"netping Vita->PC: {net['loss']:.0f}% loss, rtt avg {net['rtt']:.1f} ms, jitter {net['jitter']:.1f} ms"))
    if speed:
        low = speed["down"] < NET_MIN_KBPS
        ev.append(("BAD" if low else "ok", f"speedtest: down {speed['down']:.0f} kbps, up {speed['up']:.0f} kbps"))
        if low:
            nbad.append(f"throughput {speed['down']:.0f} kbps")
    if wifi:
        weak = wifi["rssi"] is not None and wifi["rssi"] <= WIFI_MIN_DBM
        ev.append(("BAD" if weak else "ok", f"wifi: rssi {wifi['rssi']} dBm, signal {wifi['pct']}%, channel {wifi['ch']}"))
        if weak:
            nbad.append(f"weak signal {wifi['rssi']} dBm")
    if app and not app["fps"]:
        ev.append(("info", f"app {app['title']}: no frames presented in the window (static screen?), cannot judge"))
        app = None
    elif app:
        if app["fps"] < APP_MIN_FPS:
            abad.append(f"avg {app['fps']:.0f} fps")
        if app["hitch_s"] >= APP_HITCH_PER_S:
            abad.append(f"{app['hitch_s']:.1f} hitches/s")
        if app["worst"] > APP_WORST_MS:
            abad.append(f"worst frame {app['worst']:.0f} ms")
        ev.append(("BAD" if abad else "ok", f"app {app['title']}: {app['fps']:.1f} fps, frame avg {app['avg']:.1f} ms, "
                                             f"worst {app['worst']:.1f} ms, {app['hitch_s']:.2f} hitches/s"))
    else:
        ev.append(("info", "foreground app: no fps data"))
    if strm:
        ev.append(("info", f"stream to this computer: {strm[1]:.0f} KB/s at {strm[0]:.1f} fps delivered"))
    if not net and not app:
        return "inconclusive", ev
    return ("both" if nbad and abad else "wifi" if nbad else "app" if abad else "neither"), ev


def verdict_text(v):
    return "VERDICT: " + {"wifi": "Wi-Fi / network path (the app's frame pacing looks fine)", "app": "the app (the network looks fine)",
                          "both": "both the network and the app", "neither": "nothing found: network and frame pacing look healthy",
                          "inconclusive": "inconclusive (see evidence)"}[v]


def measure_stream(c, secs=3.0, fps=10, scale=2):
    """-> (frames/s delivered, KB/s) of a throwaway stream on c."""
    s, n, t0 = vr_screen.Stream(c, fps, scale), 0, time.monotonic()
    try:
        while time.monotonic() - t0 < secs:
            n += s.event()[0] == "frame"
        el = max(time.monotonic() - t0, 0.1)
    finally:
        try:
            s.stop()
        except (vr_screen.ScreenError, OSError):
            pass
    return n / el, s.bytes / 1024 / el


def lagcheck(c, out=print, speed_port=None, stream="cli", net_n=10, speed_secs=3, fps_n=3, stream_secs=3.0):
    """stream: 'cli' = measure with a stream on c, a callable -> (fps, KB/s), or None to skip."""
    me, stop = c.s.getsockname()[0], threading.Event()
    if speed_port is None:                       # own helper on a free port; the OS firewall may prompt once
        ports = []
        threading.Thread(target=vr.speedserver, args=(0, ports.append, stop), daemon=True).start()
        for _ in range(100):
            if ports:
                break
            time.sleep(0.01)
        speed_port = ports[0] if ports else None
    net = speed = wifi = app = strm = None
    notes = []
    try:
        if speed_port:
            try:
                out(f"netping {me}:{speed_port} x{net_n} ...")
                k = vr_test.kv(c.job(f"netping {me} {net_n} {speed_port}", poll=JOB_POLL, out=_quiet))
                if "loss_pct" in k:
                    net = {"loss": _f(k["loss_pct"]) or 0.0, "rtt": (_f(k.get("avg")) or 0) / 1000, "jitter": (_f(k.get("jitter")) or 0) / 1000}
                else:
                    notes.append("netping failed (firewall blocking the Vita?)")
            except Exception as e:
                notes.append(f"netping failed: {e}")
            try:
                out(f"speedtest {speed_secs}s ...")
                k = vr_test.kv(c.job(f"speedtest {me} {speed_port} {speed_secs}", poll=JOB_POLL, out=_quiet))
                if "down_kbps" in k:
                    speed = {"down": _f(k["down_kbps"]) or 0.0, "up": _f(k.get("up_kbps")) or 0.0}
                else:
                    notes.append("speedtest failed")
            except Exception as e:
                notes.append(f"speedtest failed: {e}")
        else:
            notes.append("speedserver could not start: no netping/speedtest")
        try:
            k = vr_test.kv(c.text("wifi").splitlines()[0])
            wifi = {"rssi": _f(k.get("rssi_dbm")), "pct": k.get("signal_pct", "?"), "ch": k.get("channel", "?")}
        except Exception as e:
            notes.append(f"wifi unreadable: {e}")
        try:
            out(f"fps {fps_n} x 2s ...")
            rs = [parse_fps(c.ok("fps 2")) for _ in range(fps_n)]
            rs = [r for r in rs if r.get("fps") is not None]
            if rs:
                live = [r["fps"] for r in rs if r["flips"]]
                app = {"fps": med(live) if live else 0.0, "avg": med([r["avg_ms"] for r in rs if r["avg_ms"] is not None]) or 0.0,
                       "worst": max((r["worst_ms"] or 0.0) for r in rs),
                       "hitch_s": sum(r["hitches"] or 0 for r in rs) / (2.0 * len(rs)), "title": rs[0].get("title") or "?"}
        except Exception as e:
            notes.append(f"fps unreadable: {e}")
        try:
            strm = measure_stream(c, stream_secs) if stream == "cli" else stream() if callable(stream) else None
        except Exception as e:
            notes.append(f"stream stats unavailable: {e}")
    finally:
        stop.set()
    v, ev = decide(net, speed, wifi, app, strm)
    lines = [f"  [{lv:4}] {t}" for lv, t in ev] + [f"  [note] {n}" for n in notes] + [verdict_text(v)]
    for ln in lines:
        out(ln)
    return {"verdict": v, "lines": lines}


# -------------------------------------------------------------------- CLI ----
def run(c, cmd, rest, out=print):
    try:
        if cmd == "record-video":
            ap = argparse.ArgumentParser(prog=cmd)
            ap.add_argument("--secs", type=float, default=5); ap.add_argument("--out"); ap.add_argument("--fps", type=int, default=10)
            ap.add_argument("--scale", type=int, default=2, choices=(1, 2, 4, 8)); ap.add_argument("--stamp", action="store_true")
            a = ap.parse_args(rest)
            if not 1 <= a.secs <= 60 or not 1 <= a.fps <= 30:
                raise ExtraError("--secs 1-60, --fps 1-30")
            record_video(c, a.secs, a.out, a.fps, a.scale, a.stamp, out)
        elif cmd in ("ab", "ab-run"):
            ab_cmd(c, cmd, rest, out)
        elif cmd == "profile":
            profile_cmd(c, rest, out, ask=input if sys.stdin.isatty() else None)
        elif cmd == "lagcheck":
            if rest:
                raise ExtraError("usage: lagcheck")
            lagcheck(c, out)
    except SystemExit:
        raise ExtraError(f"bad arguments for {cmd} (see vr_extra.py docstring)")
    except (ValueError, OSError, vr_screen.ScreenError) as e:
        raise ExtraError(f"{cmd}: {e}")


# ----------------------------------------------------------------- web UI ----
class Extra:
    """POST /extra backend (vr_ui wires it in: UI.ex, GET /rec/<file>, PAGE = inject(PAGE))."""
    REC = re.compile(r"vita-\d{8}-\d{6}\.(?:gif|mp4)", re.A)

    def __init__(self, data_dir):
        self.data = data_dir or DATA
        self.recdir = os.path.join(self.data, "recordings")
        self.lock, self.stop = threading.Lock(), threading.Event()
        self.rec, self.lag = {"status": "idle", "file": None, "msg": ""}, {"status": "idle", "lines": [], "verdict": None}

    def handle(self, ui, d):
        try:
            fn = {"profile_list": self.profile_list, "profile_apply": self.profile_apply, "rec_start": self.rec_start,
                  "rec_stop": self.rec_stop, "rec_status": self.rec_status, "lag_start": self.lag_start,
                  "lag_status": lambda ui, d: self.lag, "macro_get": self.macro_get, "macro_save": self.macro_save}.get(d.get("op"))
            if not fn:
                raise PermissionError("unknown op")
            return fn(ui, d)
        except ExtraError as e:                  # vr_ui turns ValueError into a clean 502
            raise ValueError(str(e))

    # profiles
    def profile_list(self, ui, d):
        profs, warn = load_profiles(self.data)
        return {"profiles": {n: {"desc": p["desc"], "plan": plan(p)[0], "notes": plan(p)[1]} for n, p in profs.items()}, "warnings": warn}

    def profile_apply(self, ui, d):
        profs, _ = load_profiles(self.data)
        if d.get("confirm") is not True:
            raise PermissionError("needs confirm")
        if d.get("name") not in profs:
            raise PermissionError("unknown profile")
        log = []
        apply_profile(lambda l: ui.cmd(l, confirm=True)["reply"], profs[d["name"]], log.append)   # the UI whitelist still applies
        return {"log": log}

    # recording
    def rec_status(self, ui, d):
        return dict(self.rec, ffmpeg=bool(vr_paths.which("ffmpeg")))

    def rec_stop(self, ui, d):
        self.stop.set()
        return self.rec_status(ui, d)

    def rec_start(self, ui, d):
        secs, fmt = float(d.get("secs", 8)), d.get("fmt", "gif")
        if not 1 <= secs <= 60 or fmt not in ("gif", "mp4"):
            raise PermissionError("secs 1-60, fmt gif|mp4")
        if fmt == "mp4" and not vr_paths.which("ffmpeg"):
            raise ExtraError("ffmpeg not found on PATH: use gif")
        s = ui.need()
        with self.lock:
            if self.rec["status"] in ("recording", "encoding"):
                raise ExtraError("already recording")
            name = time.strftime("vita-%Y%m%d-%H%M%S") + "." + fmt
            self.stop.clear()
            self.rec = {"status": "recording", "file": None, "msg": ""}
        threading.Thread(target=self._rec, args=(s, secs, name, d.get("stamp") is True), daemon=True).start()
        return self.rec_status(ui, d)

    def _rec(self, s, secs, name, stamp_on):
        seq = [-1]

        def poll():
            n, _ = s.wait_frame(seq[0], 0.5)
            if n > seq[0]:
                seq[0] = n
                return bytes(s.snapshot()[2]), s.fps
            return None, s.fps
        try:
            frames, el = capture(poll, secs, self.stop)
            self.rec = {"status": "encoding", "file": None, "msg": ""}
            w, h, _ = s.snapshot()
            os.makedirs(self.recdir, exist_ok=True)
            p = save_video(frames, el, w, h, os.path.join(self.recdir, name), stamp_on, max(1, round(s.fps)) if s.fps else 10)
            for old in sorted(f for f in os.listdir(self.recdir) if self.REC.fullmatch(f))[:-20]:   # keep the newest 20
                os.remove(os.path.join(self.recdir, old))
            self.rec = {"status": "done", "file": "/rec/" + os.path.basename(p), "msg": f"{len(frames)} frames"}
        except Exception as e:
            self.rec = {"status": "error", "file": None, "msg": str(e) or type(e).__name__}

    def file(self, path):
        """GET /rec/<name> -> (bytes, ctype, headers) | None"""
        n = path[len("/rec/"):]
        if not self.REC.fullmatch(n):
            return None
        try:
            data = open(os.path.join(self.recdir, n), "rb").read()
        except OSError:
            return None
        return data, "image/gif" if n.endswith(".gif") else "video/mp4", (("Content-Security-Policy", "default-src 'none'"),)

    # lag check
    def lag_start(self, ui, d):
        s = ui.need()
        with self.lock:
            if self.lag["status"] == "running":
                raise ExtraError("lag check already running")
            c2 = vr.Client(s.ip, ui.token, port=ui.vita_port, timeout=30)
            port = ui.speedserver()["speedserver"]
            st = self.lag = {"status": "running", "lines": ["lag check running (about 25 s) ..."], "verdict": None}

        def go():
            try:
                r = lagcheck(c2, lambda *a, **k: st["lines"].append(" ".join(map(str, a))[:300]), speed_port=port,
                             stream=lambda: (s.fps, s.kbps))
                st["verdict"] = r["verdict"]
            except Exception as e:
                st["lines"].append(f"error: {e}")
            finally:
                st["status"] = "done"
                c2.close()
        threading.Thread(target=go, daemon=True).start()
        return st

    # macro editor
    def macro_get(self, ui, d):
        steps = []
        with open(ui.path("macros", d.get("name"), ".txt"), encoding="utf-8") as f:
            rows = f.readlines()
        for raw in rows:
            t, _, line = raw.strip().partition(" ")
            if line:
                steps.append({"t": float(t), "line": line})
        return {"steps": steps}

    def macro_save(self, ui, d):
        import vr_ui
        p, steps = ui.path("macros", d.get("name"), ".txt"), d.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 500:
            raise PermissionError("steps: 1-500")
        out = []
        for s in steps:
            t, line = (s.get("t"), s.get("line")) if isinstance(s, dict) else (None, None)
            if type(t) not in (int, float) or not 0 <= t <= 3600 or not isinstance(line, str) or not vr_ui.is_input(line):
                raise PermissionError(f"bad step (t 0-3600, whitelisted input command): {str(line)[:60]}")
            out.append((float(t), line))
        with open(p, "w", encoding="utf-8") as f:   # same format as the CLI `record` and UI recorder
            f.write("".join(f"{t:.3f} {line}\n" for t, line in sorted(out, key=lambda x: x[0])))
        return {"saved": d["name"], "steps": len(out)}


NAVTOOLS = ('<input id="recs" type="number" min="1" max="60" value="8" title="Record seconds" aria-label="Record seconds" style="width:60px;min-height:32px">'
            '<select id="recf" aria-label="Record format"><option>gif</option><option>mp4</option></select>'
            '<label class="ck" title="Burn time + stream fps into the video"><input type="checkbox" id="recst">stamp</label>'
            '<button type="button" class="g" id="recb">Record</button><a id="reclink" class="abtn" href="#" hidden>Save</a>')
LOGUI = ('<div class="row" style="margin-top:8px"><label>Filter<input id="lgq" placeholder="text" size="14"></label>'
         '<label>Level<select id="lgl"><option value="0">all</option><option value="1">warn+</option><option value="2">errors</option></select></label>'
         '<button type="button" id="lgp">Pause</button><button type="button" id="lgd">Download</button><span id="lgc" class="hint"></span></div>'
         '<pre id="logout"></pre></div>'
         '<div class="card"><h2>Command history</h2><div class="row"><button type="button" id="hcl">Clear</button>'
         '<span class="hint">Every command and status from this page, newest first (kept in this browser).</span></div><pre id="hist"></pre></div></div>')
LAGUI = ('<div class="card"><h2>Lag check</h2><div class="row"><button class="p" id="lagb" type="button">Is it Wi-Fi or the app?</button></div>'
         '<pre id="lagout"></pre><p class="hint">Runs netping, speedtest, wifi, fps of the foreground app and stream KB/s (about 25 s), then names the likely culprit. Read-only.</p></div>')
PROFUI = ('<div class="card"><h2>Profiles</h2><div class="row"><label>Preset<select id="prsel"></select></label>'
          '<button class="d" id="pra" type="button">Apply...</button></div><pre id="prout"></pre>'
          '<p class="hint">Clock + brightness presets (clamped). Your own: <code>~/.vita-remote/profiles.json</code>.</p></div>')
EDUI = ('<div class="card"><h2>Macro editor</h2><div class="row"><label>Macro<select id="edsel"></select></label><button type="button" id="edld">Load</button>'
        '<label>Save as<input id="edname" pattern="[\\w\\-]{1,40}" placeholder="name" size="12"></label><button class="p" type="button" id="edsv">Save</button>'
        '<button type="button" id="edpl">Replay</button></div>'
        '<table><thead><tr><th>Time s</th><th>Command</th><th></th></tr></thead><tbody id="edb" data-empty="Load a macro (record one above first)"></tbody></table>'
        '<div class="row" style="margin-top:8px"><label>Pad button<select id="edbtn"><option>cross</option><option>circle</option><option>square</option><option>triangle</option>'
        '<option>up</option><option>down</option><option>left</option><option>right</option><option>l</option><option>r</option><option>start</option><option>select</option><option>ps</option></select></label>'
        '<button type="button" id="edad">Add btn step</button><label>Time x<input id="edsc" type="number" min="0.1" max="10" step="0.1" value="1"></label>'
        '<button type="button" id="edrt">Retime</button></div><p class="hint">Record from the pad with Record / Stop &amp; save above, then load it here. '
        'Only whitelisted input commands are saved.</p></div>')
JS = r"""
(function(){
document.head.append(el('style','.wn{color:var(--warn)}#logout{max-height:min(65vh,900px);min-height:160px}'));
// ---- video record
const rb=$('recb');let rt=null;
function recUI(s){rb.textContent=s.status=='recording'?'Stop rec':s.status=='encoding'?'Encoding…':'Record';rb.classList.toggle('d',s.status=='recording');rb.disabled=s.status=='encoding';
 const a=$('reclink');if(s.status=='done'&&s.file){a.href=s.file;a.download=s.file.split('/').pop();a.textContent='Save '+a.download;a.hidden=false}else a.hidden=true;
 if(!s.ffmpeg){$('recf').value='gif';$('recf').options[1].disabled=true}}
async function recPoll(){try{const s=await post('/extra',{op:'rec_status'});recUI(s);if(s.status=='error')toast('Record: '+s.msg,'bad');
 if(s.status=='recording'||s.status=='encoding')rt=setTimeout(recPoll,600);else{rt=null;if(s.status=='done')toast('Recording saved','ok')}}catch(e){rt=null}}
rb.onclick=async()=>{try{const stop=rb.textContent=='Stop rec';recUI(await post('/extra',{op:stop?'rec_stop':'rec_start',secs:+$('recs').value||8,fmt:$('recf').value,stamp:$('recst').checked}));if(!rt)recPoll()}catch(e){toast(e.message,'bad')}};
recPoll();
// ---- logs: filter / level / pause / download
const lg={raw:'',paused:false};
const lvl=l=>/\b(err|error|fail(ed|ure)?|fatal|crash(ed)?|exception|panic|assert)\b/i.test(l)?2:/\bwarn(ing)?\b/i.test(l)?1:0;
function lgShown(){const q=$('lgq').value.toLowerCase(),m=+$('lgl').value;return lg.raw.split('\n').filter(l=>l&&(!q||l.toLowerCase().includes(q))&&lvl(l)>=m)}
function lgRender(){if(lg.paused)return;const p=$('logout'),end=p.scrollTop+p.clientHeight>=p.scrollHeight-8,sh=lgShown(),q=$('lgq').value.toLowerCase(),f=document.createDocumentFragment();p.className='';
 sh.forEach(l=>{const v=lvl(l),s=el('span',null,v==2?'bad':v==1?'wn':'');let i=0,k;const lo=l.toLowerCase();   // search hits are <mark>ed
  while(q&&(k=lo.indexOf(q,i))>=0){s.append(l.slice(i,k),el('mark',l.slice(k,k+q.length)));i=k+q.length}s.append(l.slice(i)+'\n');f.append(s)});
 p.replaceChildren(f);if(end)p.scrollTop=p.scrollHeight;$('lgc').textContent=sh.length+' lines'}   // sticks to the tail unless you scrolled up
const _out=out;out=function(id,t,bad){if(id!='logout')return _out(id,t,bad);if(bad){if(!lg.paused)_out(id,t,bad);return}lg.raw=t;lgRender()};
$('lgq').oninput=lgRender;$('lgl').onchange=lgRender;
$('lgp').onclick=()=>{lg.paused=!lg.paused;$('lgp').textContent=lg.paused?'Resume':'Pause';lgRender()};
$('lgd').onclick=()=>{const a=document.createElement('a'),u=URL.createObjectURL(new Blob([lgShown().join('\n')+'\n'],{type:'text/plain'}));
 a.href=u;a.download='vita-log-'+new Date().toISOString().replace(/[:.]/g,'-').slice(0,19)+'.txt';document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(u),2000)};
// ---- command history
let hist=[];try{hist=JSON.parse(ls.get('vrhist','[]'))}catch(e){}
function hDraw(){const f=document.createDocumentFragment();hist.slice().reverse().slice(0,60).forEach(h=>f.append(el('span',h[0]+'  '+h[1]+'\n',h[2]?'bad':'')));$('hist').replaceChildren(f)}
const _note=note;note=function(t,bad){if(!/ …$/.test(t)){hist.push([new Date().toTimeString().slice(0,8),String(t).slice(0,200),!!bad]);hist=hist.slice(-100);ls.set('vrhist',JSON.stringify(hist));hDraw()}_note(t,bad)};
$('hcl').onclick=()=>{hist=[];ls.set('vrhist','[]');hDraw()};hDraw();
// ---- profiles
let profs={};
function prShow(){const p=profs[$('prsel').value];out('prout',p?p.desc+'\n'+p.plan.join('\n')+(p.notes.length?'\nclamped: '+p.notes.join(', '):''):'')}
async function prLoad(){const j=await post('/extra',{op:'profile_list'});profs=j.profiles;$('prsel').replaceChildren(...Object.keys(profs).map(n=>el('option',n)));prShow();
 if(j.warnings.length)$('prout').textContent+='\nwarning: '+j.warnings.join('; ')}
$('prsel').onchange=prShow;
$('pra').onclick=()=>safe('prout',async()=>{const n=$('prsel').value,p=profs[n];if(!p||!confirm('Apply profile '+n+'?\n'+p.plan.join('\n')+'\nWrong clocks can hang or crash the running app.'))return;
 out('prout',(await post('/extra',{op:'profile_apply',name:n,confirm:true})).log.join('\n'))});
Q('[role=tab]').forEach(t=>{if(t.dataset.p=='sys')t.addEventListener('click',()=>safe('prout',prLoad))});safe('prout',prLoad);
// ---- lag check
async function lagPoll(){const s=await post('/extra',{op:'lag_status'});out('lagout',s.lines.join('\n'));$('lagb').disabled=s.status=='running';if(s.status=='running')setTimeout(()=>lagPoll().catch(()=>{}),800)}
$('lagb').onclick=()=>safe('lagout',async()=>{await post('/extra',{op:'lag_start'});await lagPoll()});
// ---- macro editor
let rows=[];
async function edList(){const j=await post('/macro',{op:'list'});$('edsel').replaceChildren(...j.macros.map(n=>el('option',n)))}
function edDraw(){const tb=$('edb');tb.replaceChildren();rows.forEach((r,i)=>{const tr=el('tr'),a=el('td'),b=el('td'),c=el('td'),t=el('input'),l=el('input');
 t.type='number';t.min=0;t.step=0.05;t.value=r[0];t.style.width='84px';t.setAttribute('aria-label','time');t.oninput=()=>r[0]=+t.value;
 l.value=r[1];l.size=28;l.setAttribute('aria-label','command');l.oninput=()=>r[1]=l.value;a.append(t);b.append(l);c.append(btn('Delete',()=>{rows.splice(i,1);edDraw()},'d'));tr.append(a,b,c);tb.append(tr)})}
$('edld').onclick=()=>safe('edb',async()=>{const n=$('edsel').value,j=await post('/extra',{op:'macro_get',name:n});rows=j.steps.map(s=>[s.t,s.line]);$('edname').value=n;edDraw()});
$('edad').onclick=()=>{rows.push([rows.length?+(rows[rows.length-1][0]+0.3).toFixed(3):0,'btn '+$('edbtn').value+' 100']);edDraw()};
$('edrt').onclick=()=>{const k=+$('edsc').value||1;rows.forEach(r=>r[0]=+(r[0]*k).toFixed(3));edDraw()};
$('edsv').onclick=()=>post('/extra',{op:'macro_save',name:$('edname').value,steps:rows.map(r=>({t:+r[0],line:r[1]}))}).then(j=>{toast('Saved '+j.saved+' ('+j.steps+' steps)','ok');return macros()}).catch(e=>toast(e.message,'bad'));
$('edpl').onclick=()=>post('/macro',{op:'play',name:$('edname').value,speed:+$('mspeed').value}).then(()=>typeof poll=='function'&&poll()).catch(e=>toast(e.message,'bad'));
const _m=macros;macros=async function(){await _m();edList().catch(()=>{})};edList().catch(()=>{});
})();
"""
_ANCHORS = (('<button type="button" class="g" id="cpb">Copy</button>', NAVTOOLS, 0), ('<pre id="logout"></pre></div></div>', LOGUI, -1),
            ('<div class="card"><h2>Latency</h2>', LAGUI, 0), ('<div class="card"><h2>taiHEN plugins</h2>', PROFUI, 0),
            ('<div class="card"><h2>Screen checks</h2>', EDUI, 0), ('// --- crash notifier', JS, 0))


def inject(page):
    """Insert the page fragments at their anchors (fail loudly if vr_ui.PAGE changed). pos -1 = replace anchor."""
    for a, frag, pos in _ANCHORS:
        assert page.count(a) >= 1, f"vr_extra.inject: anchor {a!r} missing"
        page = page.replace(a, frag if pos < 0 else frag + a, 1)
    return page


# ----------------------------------------------------------------- selftest ----
def _gif_decode(data):
    """Independent mini GIF decoder (spec LZW) -> (w, h, [(index bytes, delay_cs)])."""
    assert data[:6] == b"GIF89a" and data[-1] == 0x3B
    w, h = struct.unpack("<HH", data[6:10])
    pos, frames, delay = 13 + 768, [], 0
    while data[pos] != 0x3B:
        if data[pos] == 0x21:
            if data[pos + 1] == 0xF9:
                delay = struct.unpack("<H", data[pos + 4:pos + 6])[0]
            pos += 2
            while data[pos]:
                pos += data[pos] + 1
            pos += 1
        else:
            assert data[pos] == 0x2C and data[pos + 9] == 0 and data[pos + 10] == 8
            pos, blob = pos + 11, bytearray()
            while data[pos]:
                blob += data[pos + 1:pos + 1 + data[pos]]
                pos += data[pos] + 1
            pos += 1
            frames.append((_lzw_decode(bytes(blob), w * h), delay))
    return w, h, frames


def _lzw_decode(blob, n):
    bits = acc = pos = 0
    out, size, prev = bytearray(), 9, None
    table, nxt = {i: bytes((i,)) for i in range(256)}, 258
    while True:
        while bits < size:
            acc |= blob[pos] << bits
            pos += 1
            bits += 8
        code, acc, bits = acc & ((1 << size) - 1), acc >> size, bits - size
        if code == 256:
            table, nxt, size, prev = {i: bytes((i,)) for i in range(256)}, 258, 9, None
            continue
        if code == 257:
            break
        if prev is None:
            ent = table[code]
        else:
            ent = table[code] if code in table else prev + prev[:1]
            table[nxt] = prev + ent[:1]
            nxt += 1
            if nxt == (1 << size) and size < 12:
                size += 1
        out += ent
        prev = ent
    assert len(out) == n, (len(out), n)
    return bytes(out)


def selftest(c):
    """CLI part, against FakeVita through client c."""
    global JOB_POLL
    import contextlib, io, random
    JOB_POLL = 0.05
    quiet_err = lambda: contextlib.redirect_stderr(io.StringIO())      # argparse usage noise
    # GIF writer: independent decoder round trip incl. table overflow (random data) and a flat frame
    rnd = random.Random(1)
    w, h = 100, 100
    f1 = bytes(rnd.randrange(256) for _ in range(w * h * 3))
    f2 = bytes(w * h * 3)
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "t.gif")
        write_gif(p, w, h, [(f1, 0.25), (f2, 0.5)])
        gw, gh, fr = _gif_decode(open(p, "rb").read())
        assert (gw, gh) == (w, h) and len(fr) == 2 and fr[0][0] == quant(f1) and fr[1][0] == quant(f2) and [x[1] for x in fr] == [25, 50]
        s = stamp(f2, w, h, "00:01.5 12fps")                     # stamp touches only its corner
        assert s != f2 and s[(60 * w) * 3:] == f2[(60 * w) * 3:] and len(s) == len(f2)
        keep = _dedupe([(0, f1, 5), (0.5, f1, 5), (1.0, f2, 5)], 1.5)       # dedupe merges identical frames
        assert len(keep) == 2 and abs(keep[0][3] - 1.0) < 1e-9 and abs(keep[1][3] - 0.5) < 1e-9
        assert save_video([(0, f1, 5), (1.0, f2, 5)], 2.0, w, h, os.path.join(d, "v.gif"), True).endswith("v.gif")
        if vr_paths.which("ffmpeg"):
            m = os.path.join(d, "v.mp4")
            assert save_video([(0, f1, 5), (1.0, f2, 5)], 2.0, w, h, m, True, 5) == m and open(m, "rb").read(12)[4:8] == b"ftyp"
        out = []                                                  # record-video against the FakeVita stream (static picture)
        run(c, "record-video", ["--secs", "1", "--out", os.path.join(d, "r.gif"), "--stamp"], out=lambda *a, **k: out.append(" ".join(map(str, a))))
        gw, gh, fr = _gif_decode(open(os.path.join(d, "r.gif"), "rb").read())
        assert (gw, gh) == (240, 136) and len(fr) == 1 and "saved" in out[-1], out
        for bad in (["--secs", "0"], ["--out", "x.avi"], ["--scale", "3"], ["--bogus"]):
            try:
                with quiet_err():
                    run(c, "record-video", bad, out=print)
                raise AssertionError(bad)
            except ExtraError:
                pass
    # stats / compare / report
    assert med([3, 1, 2]) == 2 and med([1, 2, 3, 4]) == 2.5 and pctl(range(1, 101), 95) == 95 and med([]) is None
    rows = lambda fps, ms, wst: [{"t": i, "fps": fps, "avg_ms": ms, "worst_ms": wst, "cpu": 40, "temp_c": 30 + i, "batt_pct": 80 - i, "hitches": 0} for i in range(5)]
    A, B = {"label": "a<script>", "rows": rows(60, 16.7, 20)}, {"label": "b", "rows": rows(42, 23.8, 60)}
    A["summary"], B["summary"] = summarize(A["rows"]), summarize(B["rows"])
    assert A["summary"]["fps_med"] == 60 and A["summary"]["batt_drop"] == 4 and A["summary"]["temp_max"] == 34
    _, v = compare(A["summary"], B["summary"])
    assert v.startswith("B REGRESSED") and "fps median" in v, v
    assert compare(B["summary"], A["summary"])[1].startswith("B IMPROVED")
    assert compare(A["summary"], A["summary"])[1].startswith("NO SIGNIFICANT")
    assert compare(A["summary"], summarize([]))[1].startswith("INCONCLUSIVE")
    page = report_html(A, B)
    assert "<svg" in page and "polyline" in page and "a<script>" not in page and "a&lt;script&gt;" in page and "B REGRESSED" in page
    # ab / ab-run against FakeVita: script run + fixed duration, saved run reuse
    with tempfile.TemporaryDirectory() as d:
        sc = os.path.join(d, "s.json")
        json.dump([{"do": "wait", "secs": 0.4}], open(sc, "w"))
        lines = []
        say = lambda *a, **k: lines.append(" ".join(map(str, a)))
        r = ab_cmd(c, "ab-run", ["base", "--secs", "1", "--dir", d, "--tick", "0.05"], say)
        assert r["rows"] and os.path.isfile(os.path.join(d, "base.json")) and r["summary"]["fps_med"] == 59.9, r["summary"]
        assert r["summary"]["rtt_ms_p95"] == 1.0 and r["summary"]["avg_ms_med"] == 16.68, r["summary"]
        rep = os.path.join(d, "rep.html")
        v = ab_cmd(c, "ab", [sc, "base", "--out", rep, "--dir", d, "--tick", "0.05"], say)
        assert v.startswith("NO SIGNIFICANT") and "<svg" in open(rep).read() and any("VERDICT" in x for x in lines), lines
        for bad in (["x"], ["nonexistent", "base"], ["1", "base", "--tick", "0"]):
            try:
                with quiet_err():
                    ab_cmd(c, "ab", bad + ["--dir", d], say)
                raise AssertionError(bad)
            except (ExtraError, SystemExit):
                pass
    # profiles: clamping, user file validation, confirm, apply on the fake
    assert plan({"clock": {"cpu": 9999, "gpu": 10}, "brightness": 0}) == (["clock cpu 444", "clock gpu 41", "brightness 5"], ["cpu 9999 -> 444", "gpu 10 -> 41", "brightness 0 -> 5"])
    with tempfile.TemporaryDirectory() as d:
        json.dump({"mine": {"clock": {"gpu": 150}, "brightness": 40}, "bad name": {"clock": "reset"}, "x": {"clock": {"cpu": "fast"}},
                   "y": {"clock": "reset", "extra": 1}, "battery": {"desc": "override", "brightness": 20}}, open(os.path.join(d, "profiles.json"), "w"))
        profs, warn = load_profiles(d)
        assert set(profs) == set(BUILTIN) | {"mine"} and len(warn) == 3 and profs["battery"]["desc"] == "override", (profs.keys(), warn)
        lines = []
        say = lambda *a, **k: lines.append(" ".join(map(str, a)))
        profile_cmd(c, ["list", "--dir", d], say)
        assert any(l.startswith("mine") for l in lines)
        try:
            profile_cmd(c, ["apply", "performance", "--dir", d], say)
            raise AssertionError("applied without confirm")
        except ExtraError:
            pass
        profile_cmd(c, ["apply", "performance", "--dry-run", "--dir", d], say)
        profile_cmd(c, ["apply", "performance", "--dir", d], say, ask=lambda p: "y")
        assert any(l.startswith("clock cpu 444 -> ok") for l in lines) and any(l.startswith("brightness 70 -> ok brightness=70") for l in lines), lines
        profile_cmd(c, ["apply", "balanced", "--yes", "--dir", d], say)
        for bad in (["apply", "nope"], ["apply"], ["bogus"], ["apply", "balanced", "--wat"]):
            try:
                with quiet_err():
                    profile_cmd(c, bad + ["--dir", d], say)
                raise AssertionError(bad)
            except (ExtraError, SystemExit):
                pass
    # lagcheck: pure decision table + live run against the fake
    ok_net, ok_sp, ok_wf = {"loss": 0, "rtt": 2, "jitter": 1}, {"down": 9000, "up": 8000}, {"rssi": -55, "pct": "80", "ch": "6"}
    ok_app = {"fps": 59.9, "avg": 16.7, "worst": 30, "hitch_s": 0.1, "title": "T"}
    bad_net, bad_app = {"loss": 8, "rtt": 90, "jitter": 40}, {"fps": 18, "avg": 55, "worst": 250, "hitch_s": 2, "title": "T"}
    assert decide(ok_net, ok_sp, ok_wf, ok_app)[0] == "neither" and decide(bad_net, ok_sp, ok_wf, ok_app)[0] == "wifi"
    assert decide(ok_net, ok_sp, ok_wf, bad_app)[0] == "app" and decide(bad_net, ok_sp, ok_wf, bad_app)[0] == "both"
    assert decide(ok_net, {"down": 500, "up": 500}, ok_wf, ok_app)[0] == "wifi" and decide(ok_net, ok_sp, dict(ok_wf, rssi=-85), ok_app)[0] == "wifi"
    assert decide(None, None, None, None)[0] == "inconclusive" and decide(ok_net, None, None, dict(ok_app, fps=0.0))[0] == "neither"
    lines = []
    r = lagcheck(c, lambda *a, **k: lines.append(" ".join(map(str, a))), net_n=3, speed_secs=1, fps_n=1, stream_secs=0.5)
    txt = "\n".join(lines)
    assert r["verdict"] == "neither" and "netping Vita->PC" in txt and "speedtest: down 9000" in txt and "59.9 fps" in txt and "KB/s" in txt, txt
    print("vr_extra selftest OK: gif/lzw round trip, stamp, dedupe, record-video, stats/compare/report, ab/ab-run, profiles, lagcheck")


def ui_selftest(req, ok, ui):
    """Web part, called from vr_ui.selftest with its req()/ok() helpers and a connected UI."""
    ex = lambda **k: ok("/extra", k)
    code = lambda **k: req("/extra", k)[0]
    page = req("/")[1].decode()
    for marker in ('id="recb"', 'id="lagb"', 'id="prsel"', 'id="edb"', 'id="lgq"', 'id="hist"'):
        assert marker in page, marker
    assert code(op="nope") == 400
    pl = ex(op="profile_list")                                   # profiles
    assert "battery" in pl["profiles"] and pl["profiles"]["performance"]["plan"][0] == "clock cpu 444", pl
    assert code(op="profile_apply", name="battery") == 400 and code(op="profile_apply", name="battery", confirm="yes") == 400
    assert code(op="profile_apply", name="nope", confirm=True) == 400
    log = ex(op="profile_apply", name="performance", confirm=True)["log"]
    assert log[0].startswith("clock cpu 444 -> ok") and log[-1].startswith("brightness 70"), log
    got = ex(op="macro_get", name="m1")["steps"]                 # macro editor
    assert [s["line"] for s in got] == ["btn cross", "swipe 1 2 3 4"], got
    st = [{"t": 0.4, "line": "touch 10 20"}, {"t": 0.1, "line": "btn cross 100"}]
    assert ex(op="macro_save", name="m2", steps=st)["steps"] == 2
    assert [s["line"] for s in ex(op="macro_get", name="m2")["steps"]] == ["btn cross 100", "touch 10 20"]     # sorted by time
    assert "m2" in ok("/macro", {"op": "list"})["macros"]
    for bad in ([{"t": 0, "line": "reboot"}], [{"t": -1, "line": "btn cross"}], [{"t": 1, "line": "btn cross\nreboot"}], [],
                [{"t": 1, "line": "info"}], [{"t": "1", "line": "btn cross"}], [{"t": 1}], ["btn cross"],
                [{"t": 0, "line": "btn cross"}] * 501):
        assert code(op="macro_save", name="m3", steps=bad) == 400, bad
    assert code(op="macro_save", name="../x", steps=st) in (400, 502) and code(op="macro_get", name="../x") in (400, 502)
    assert ex(op="lag_start")["status"] == "running"             # lag check
    for _ in range(300):
        s = ex(op="lag_status")
        if s["status"] == "done":
            break
        time.sleep(0.1)
    assert s["status"] == "done" and s["verdict"] == "neither" and any("VERDICT" in l for l in s["lines"]), s
    assert code(op="rec_start", secs=0) == 400 and code(op="rec_start", fmt="avi") == 400 and code(op="rec_start", secs=99) == 400
    assert ex(op="rec_start", secs=1, fmt="gif", stamp=True)["status"] in ("recording", "encoding")      # recording
    assert code(op="rec_start", secs=1) == 502                                          # already running
    for _ in range(100):
        s = ex(op="rec_status")
        if s["status"] in ("done", "error"):
            break
        time.sleep(0.1)
    assert s["status"] == "done" and s["file"].startswith("/rec/vita-"), s
    c_, body, hd = req(s["file"])
    assert c_ == 200 and body[:6] == b"GIF89a" and hd["Content-Type"] == "image/gif" and "default-src 'none'" in hd["Content-Security-Policy"]
    for bad in ("/rec/../x.gif", "/rec/vita-20260101-000000.png", "/rec/vita-20260101-000000.gif", "/rec/"):
        assert req(bad)[0] == 404, bad
    if vr_paths.which("ffmpeg"):
        assert ex(op="rec_start", secs=1, fmt="mp4")["status"] in ("recording", "encoding")
        for _ in range(150):
            s = ex(op="rec_status")
            if s["status"] in ("done", "error"):
                break
            time.sleep(0.1)
        assert s["status"] == "done" and req(s["file"])[1][4:8] == b"ftyp", s

