#!/usr/bin/env python3
"""vita-remote test runner, golden frames, monitor and soak (stdlib).

  test <script.json|.py> [--out DIR] [--record] [--no-bundle]
        JSON: {"name": "...", "steps": [{"do": "<step>", ...}]} (or a bare list).
        .py : defines run(t); call t.<step>(**args), e.g. t.btn(keys="cross"). Stops at the first failure.
        Steps (args): unlock | launch(title, keep) | wait_screen(ref|golden, timeout, threshold, region, mask)
          | btn(keys, ms) | touch(x, y, ms) | stick(side, x, y, ms) | swipe(x1, y1, x2, y2, ms) | wait(secs)
          | assert_screen(ref|golden, threshold, region, mask) | assert_fps(min, secs) | assert_no_crash
          | assert_log_contains(text, source=log|app:<TID>, lines) | screenshot(name) | macro(file, speed)
          | find_image(ref, threshold=0.06, region, timeout) | tap_image(ref, ..., ms) | wait_image(ref, timeout=30, ..)
        ref = image path relative to the script; golden = name -> <script dir>/golden/<name>.png
        (--record writes/updates goldens instead of comparing). mask = [[x,y,w,h],...] ignored areas.
        Writes DIR/report.html, report.xml (JUnit), shots/, and bug-bundle.zip on failure; exit 1 on failure.
  golden record <dir> [name]               save the current screen as <dir>/<name>.png (name default: screen)
  golden check <dir> [name] [--threshold t] [--region x,y,w,h] [--mask x,y,w,h ...]
  monitor [--secs N] [--csv out.csv] [--interval s]   battery/temp/volt/clocks/fps/cpu/mem sampler (N=0: until Ctrl-C)
  soak <macro> --hours H [--csv f] [--interval s]     repeat a macro while monitoring; stop on crash or battery <15%
"""
import argparse, csv, html, json, os, re, runpy, sys, threading, time
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vita_remote as vr
import vr_screen, vr_tools

TID = re.compile(r"[A-Z0-9]{9}")
BTNS = re.compile(r"(?:cross|circle|square|triangle|up|down|left|right|l|r|l2|r2|start|select|ps|none)"
                  r"(?:\+(?:cross|circle|square|triangle|up|down|left|right|l|r|l2|r2|start|select|ps|none)){0,7}")
LOW_BATT = 15
METRICS = ("batt_pct", "temp_c", "volt_mv", "fps", "cpu_load", "mem_user_free", "mem_cdram_free", "mem_phycont_free")
MEMS = METRICS[5:]
COLS = ("t_s", "batt_pct", "charging", "temp_c", "volt_mv", "cpu_mhz", "gpu_mhz", "bus_mhz", "xbar_mhz", "fps",
        "cpu_load") + MEMS


class StopTest(Exception):
    pass


def kv(line):
    return dict(t.split("=", 1) for t in line.split()[1:] if "=" in t)


def _mask(img, rects):
    w, h, raw = img
    raw = bytearray(raw)
    for x, y, rw, rh in rects or ():
        for r in range(max(0, y), min(h, y + rh)):
            a = (r * w + max(0, x)) * 3
            raw[a:(r * w + min(w, x + rw)) * 3] = bytes(max(0, (min(w, x + rw) - max(0, x)) * 3))
    return w, h, bytes(raw)


def compare(cur, ref, threshold=4.0, region=None, mask=None):
    """cur/ref: bytes or paths of PPM/PNG. -> mean abs diff (masked areas ignored in both)."""
    rd = vr_screen.read_image
    a, b = _mask(rd(cur), mask), _mask(rd(ref), mask)
    return vr_screen.diff(vr_screen.crop(a, region), vr_screen.crop(b, region))[0]


def _rects(v):
    return [tuple(int(n) for n in r) for r in (v or [])]


# ---------------------------------------------------------------- test runner ----
class Runner:
    def __init__(self, c, outdir, base=".", name="test", record=False, bundle=True, out=print, ftp_factory=None):
        self.c, self.dir, self.base, self.name = c, outdir, base, name
        self.record, self.bundle, self.out, self.ftp_factory = record, bundle, out, ftp_factory
        self.results, self.bundle_path = [], None
        os.makedirs(os.path.join(outdir, "shots"), exist_ok=True)
        self.crash0 = set(vr_tools.dump_names(c.text("crashes")))

    def __getattr__(self, kind):                       # .py scripts: t.btn(keys="cross")
        if kind.startswith("_") or not hasattr(Runner, "s_" + kind):
            raise AttributeError(kind)
        return lambda **kw: self.step(kind, **kw)

    def shot_file(self, tag, ppm=None):
        rel = f"shots/{len(self.results):02d}-{re.sub(r'[^A-Za-z0-9_-]', '_', tag)[:40]}.png"
        vr.ppm_to_png(ppm or self.c.shot(), os.path.join(self.dir, rel))
        return rel

    def step(self, kind, **kw):
        kind = kind.replace("-", "_")
        name, shots, t0 = kw.pop("name", None) or kind, [], time.monotonic()
        res = {"n": len(self.results) + 1, "kind": kind, "name": name, "args": kw, "shots": shots, "msg": ""}
        try:
            fn = getattr(self, "s_" + kind, None)
            if not fn:
                raise ValueError(f"unknown step {kind!r}")
            res["status"] = "pass"
            res["msg"] = fn(res, **kw) or ""
        except (AssertionError, vr.RemoteError, vr_screen.ScreenError, vr_tools.ToolError, OSError, ValueError,
                KeyError, TypeError) as e:
            res["status"], res["msg"] = "fail", f"{type(e).__name__}: {e}" if not isinstance(e, AssertionError) else str(e)
        res["secs"] = time.monotonic() - t0
        self.results.append(res)
        self.out(f"{res['status'].upper():4} {res['n']:02d} {name} {res['secs']:.2f}s" + (f"  {res['msg']}" if res["msg"] else ""))
        if res["status"] == "fail":
            try:
                shots.append(self.shot_file("fail"))
            except Exception:
                pass
            raise StopTest(res["msg"])
        return res

    # ---- steps: fn(res, **args) -> message or None; raise AssertionError to fail
    def s_unlock(self, res):
        import vr_dev
        return vr_dev.ensure_unlocked(self.c, lambda *_: None)

    def s_launch(self, res, title, keep=False):
        if not TID.fullmatch(str(title)):
            raise ValueError("title: 9 chars A-Z0-9")
        return self.c.ok(f"launch {title}" + (" keep" if keep else ""))

    def _ref(self, ref=None, golden=None):
        if golden:
            if not re.fullmatch(r"[\w-]{1,60}", str(golden)):
                raise ValueError("golden: letters, digits, _ -")
            return os.path.join(self.base, "golden", f"{golden}.png")
        return os.path.join(self.base, ref)

    def s_wait_screen(self, res, ref=None, golden=None, timeout=30, threshold=4.0, region=None, mask=None):
        p, end, best = self._ref(ref, golden), time.monotonic() + float(timeout), None
        while True:
            m = compare(self.c.shot(), p, float(threshold), vr_screen.parse_region(region), _rects(mask))
            best = m if best is None else min(best, m)
            if m <= float(threshold):
                return f"matched mean_abs={m:.2f}"
            if time.monotonic() >= end:
                raise AssertionError(f"screen never matched {os.path.basename(p)} (closest mean_abs={best:.2f} > {threshold})")
            time.sleep(0.3)

    def s_assert_screen(self, res, ref=None, golden=None, threshold=4.0, region=None, mask=None):
        p, ppm = self._ref(ref, golden), self.c.shot()
        if golden and self.record:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            vr.ppm_to_png(ppm, p)
            return f"recorded golden {p}"
        if not os.path.isfile(p):
            raise AssertionError(f"no reference {p} (run once with --record for goldens)")
        m = compare(ppm, p, float(threshold), vr_screen.parse_region(region), _rects(mask))
        res["shots"].append(self.shot_file("actual", ppm))
        if m > float(threshold):
            raise AssertionError(f"screen differs from {os.path.basename(p)}: mean_abs={m:.2f} > {threshold}")
        return f"mean_abs={m:.2f}"

    def s_find_image(self, res, ref, threshold=0.06, region=None, timeout=0):
        import vr_find
        return vr_find.step(self.c, self.base, ref, threshold, region, timeout)

    def s_tap_image(self, res, ref, threshold=0.06, region=None, timeout=0, ms=100):
        import vr_find
        return vr_find.step(self.c, self.base, ref, threshold, region, timeout, tap=True, ms=ms)

    def s_wait_image(self, res, ref, timeout=30, threshold=0.06, region=None):
        import vr_find
        return vr_find.step(self.c, self.base, ref, threshold, region, timeout)

    def s_btn(self, res, keys, ms=100):
        if not BTNS.fullmatch(str(keys)):
            raise ValueError("bad button list")
        vr.run(self.c, "btn", [str(keys), str(int(ms))], out=lambda *a, **k: None)

    def s_touch(self, res, x, y, ms=100):
        vr.run(self.c, "touch", [str(int(x)), str(int(y)), str(int(ms))], out=lambda *a, **k: None)

    def s_stick(self, res, side, x, y, ms=300):
        if side not in ("l", "r"):
            raise ValueError("side l|r")
        vr.run(self.c, "stick", [side, str(int(x)), str(int(y)), str(int(ms))], out=lambda *a, **k: None)

    def s_swipe(self, res, x1, y1, x2, y2, ms=300):
        vr.run(self.c, "swipe", [str(int(v)) for v in (x1, y1, x2, y2, ms)], out=lambda *a, **k: None)

    def s_wait(self, res, secs):
        time.sleep(min(float(secs), 3600))

    def s_assert_fps(self, res, min, secs=3):          # noqa: A002 (script arg name)
        r = self.c.ok(f"fps {max(1, min_(int(secs), 10))}")
        v = float(r.split()[1])
        if v < float(min):
            raise AssertionError(f"fps {v} < {min} ({r})")
        return f"fps {v}"

    def s_assert_no_crash(self, res):
        new = sorted(set(vr_tools.dump_names(self.c.text("crashes"))) - self.crash0)
        if new:
            raise AssertionError("new crash dump(s): " + ", ".join(new))

    def s_assert_log_contains(self, res, text, source="log", lines=200):
        lines = min(int(lines), 500)
        if source == "log":
            body = self.c.log(lines)
        elif source.startswith("app:") and TID.fullmatch(source[4:]):
            body = self.c.text(f"applog {source[4:]} {lines}")
        else:
            raise ValueError("source: log | app:<TITLEID>")
        if text not in body:
            raise AssertionError(f"{text!r} not in the last {lines} lines of {source}")

    def s_screenshot(self, res):                       # file tag = the step's "name"
        res["shots"].append(self.shot_file(res["name"]))

    def s_macro(self, res, file, speed=1.0):
        p = os.path.join(self.base, file)
        if not os.path.isfile(p):
            p = os.path.join(__import__("vr_paths").data_dir(), "macros", f"{file}.txt")
        vr.replay(self.c, p, float(speed), out=lambda *a, **k: None)

    # ---- reports
    def finish(self):
        if any(r["status"] == "fail" for r in self.results) and self.bundle:
            self.bundle_path = os.path.join(self.dir, "bug-bundle.zip")
            try:
                vr_tools.bundle(self.c, [self.bundle_path], lambda *a, **k: None, self.ftp_factory)
            except Exception as e:
                self.out(f"bug bundle failed: {e}")
                self.bundle_path = None
        write_reports(self)
        n_fail = sum(r["status"] == "fail" for r in self.results)
        return {"ok": n_fail == 0, "total": len(self.results), "failed": n_fail, "dir": self.dir}


def write_reports(r):
    res = r.results
    fails = [x for x in res if x["status"] == "fail"]
    total = sum(x["secs"] for x in res)
    ts = ET.Element("testsuite", name=r.name, tests=str(len(res)), failures=str(len(fails)), time=f"{total:.3f}")
    for x in res:
        tc = ET.SubElement(ts, "testcase", classname=r.name, name=f"{x['n']:02d} {x['name']}", time=f"{x['secs']:.3f}")
        if x["status"] == "fail":
            ET.SubElement(tc, "failure", message=x["msg"]).text = x["msg"]
        elif x["status"] == "skipped":
            ET.SubElement(tc, "skipped")
        if x["shots"]:
            ET.SubElement(tc, "system-out").text = "\n".join(f"[[ATTACHMENT|{s}]]" for s in x["shots"])
    ET.indent(ts)
    ET.ElementTree(ts).write(os.path.join(r.dir, "report.xml"), encoding="utf-8", xml_declaration=True)
    e = html.escape
    rows = "".join(
        f"<tr class={x['status']}><td>{x['n']}<td>{e(x['name'])}<td>{x['status']}<td>{x['secs']:.2f}s<td>{e(x['msg'])}"
        f"<td>{''.join(f'<a href={chr(34)}{s}{chr(34)}><img src={chr(34)}{s}{chr(34)} width=160></a> ' for s in x['shots'])}"
        for x in res)
    open(os.path.join(r.dir, "report.html"), "w", encoding="utf-8").write(
        "<!doctype html><meta charset=utf-8><title>vita-remote test report</title><meta name=color-scheme content='light dark'>"
        "<style>body{font:14px system-ui;margin:16px;max-width:1100px}table{border-collapse:collapse;width:100%}"
        "td{border-bottom:1px solid #8884;padding:6px;vertical-align:top}.fail td:nth-child(3){color:#d33;font-weight:700}"
        ".pass td:nth-child(3){color:#2a2}img{vertical-align:top;border:1px solid #8886}</style>"
        f"<h1>{e(r.name)}: {'FAILED' if fails else 'PASSED'}</h1><p>{len(res)} steps, {len(fails)} failed, {total:.1f}s, "
        f"{e(time.strftime('%Y-%m-%d %H:%M:%S'))}"
        + (f" &middot; <a href=bug-bundle.zip>bug bundle</a>" if r.bundle_path else "")
        + f"</p><table><tr><th>#<th>step<th>result<th>time<th>message<th>screens{rows}</table>")


def min_(a, b):
    return a if a < b else b


def load_steps(path):
    """-> (name, steps list | None, py run(t) | None)"""
    name = os.path.splitext(os.path.basename(path))[0]
    if path.endswith(".json"):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        steps = d if isinstance(d, list) else d["steps"]
        if not isinstance(steps, list) or not all(isinstance(s, dict) and "do" in s for s in steps):
            raise ValueError("steps: list of {\"do\": ...}")
        return (name if isinstance(d, list) else d.get("name", name)), steps, None
    if path.endswith(".py"):
        g = runpy.run_path(path)
        if not callable(g.get("run")):
            raise ValueError("a .py test must define run(t)")
        return name, None, g["run"]
    raise ValueError("script must be .json or .py")


def run_script(c, path, outdir=None, record=False, bundle=True, out=print, ftp_factory=None):
    name, steps, fn = load_steps(path)
    outdir = outdir or time.strftime(f"vita-test-{name}-%Y%m%d-%H%M%S")
    r = Runner(c, outdir, os.path.dirname(os.path.abspath(path)), name, record, bundle, out, ftp_factory)
    try:
        if fn:
            fn(r)
        else:
            for s in steps:
                r.step(s["do"], **{k: v for k, v in s.items() if k != "do"})
    except StopTest:
        for s in (steps or [])[len(r.results):]:
            r.results.append({"n": len(r.results) + 1, "kind": s["do"], "name": s.get("name") or s["do"], "args": {},
                              "shots": [], "msg": "", "status": "skipped", "secs": 0.0})
    res = r.finish()
    out(f"{'PASSED' if res['ok'] else 'FAILED'}: {res['total']} steps, {res['failed']} failed; report {outdir}/report.html"
        + (f"; bundle {r.bundle_path}" if r.bundle_path else ""))
    return res


# -------------------------------------------------------------------- golden ----
def golden(c, rest, out=print):
    ap = argparse.ArgumentParser(prog="golden")
    ap.add_argument("pos", nargs="+")
    ap.add_argument("--threshold", type=float, default=4.0)
    ap.add_argument("--region")
    ap.add_argument("--mask", action="append", default=[])
    a = ap.parse_args(rest)
    if a.pos[0] not in ("record", "check") or not 2 <= len(a.pos) <= 3 or not re.fullmatch(r"[\w-]{1,60}", a.pos[-1] if len(a.pos) == 3 else "screen"):
        raise vr.RemoteError("usage: golden record|check <dir> [name]")
    p = os.path.join(a.pos[1], (a.pos[2] if len(a.pos) == 3 else "screen") + ".png")
    ppm = c.shot()
    if a.pos[0] == "record":
        os.makedirs(a.pos[1], exist_ok=True)
        vr.ppm_to_png(ppm, p)
        return out(f"recorded {p}")
    try:
        m = compare(ppm, p, a.threshold, vr_screen.parse_region(a.region), [vr_screen.parse_region(x) for x in a.mask])
    except (vr_screen.ScreenError, OSError) as e:
        raise vr.RemoteError(str(e))
    out(f"golden {p}: mean_abs={m:.3f} {'MATCH' if m <= a.threshold else 'DIFFERENT'}")
    if m > a.threshold:
        raise vr.RemoteError("golden check failed")


# ------------------------------------------------------------------- monitor ----
def sample(c, t0=None):
    """One row dict from `perf` + `fps 1` (-1 / missing -> '')."""
    p, row = kv(c.ok("perf")), {}
    row["t_s"] = round(time.monotonic() - t0, 1) if t0 else 0
    for k in ("batt_pct", "charging", "temp_c", "volt_mv", "cpu_mhz", "gpu_mhz", "bus_mhz", "xbar_mhz") + MEMS:
        row[k] = p.get(k, "")
    loads = [float(x) for x in p.get("cpu_load", "").split("/") if x.lstrip("-").isdigit() and int(x) >= 0]
    row["cpu_load"] = round(sum(loads) / len(loads), 1) if loads else ""
    try:
        row["fps"] = c.ok("fps 1").split()[1]
    except (vr.RemoteError, IndexError):
        row["fps"] = ""
    for k, v in row.items():
        if str(v).startswith("-"):
            row[k] = ""
    return row


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def summary(rows):
    """Drift (mean of first vs last quarter) per metric; memory drops > 5% flagged as possible leaks."""
    lines, flags = [], []
    k = max(1, len(rows) // 4)
    for m in METRICS:
        v = [x for x in (_num(r.get(m)) for r in rows) if x is not None]
        if len(v) < 2:
            continue
        a, b = sum(v[:k]) / len(v[:k]), sum(v[-k:]) / len(v[-k:])
        lines.append(f"{m:16} start {a:12.2f}  end {b:12.2f}  drift {b - a:+.2f}")
        if m in MEMS and a > 0 and (a - b) / a > 0.05:
            flags.append(f"possible leak: {m} fell {100 * (a - b) / a:.1f}%")
        if m == "temp_c" and b - a >= 10:
            flags.append(f"temperature rose {b - a:.1f} C")
        if m == "fps" and a > 0 and (a - b) / a > 0.10:
            flags.append(f"fps dropped {100 * (a - b) / a:.1f}%")
    return lines + flags + ([] if flags else ["no drift flags"]), flags


def monitor(c, secs=0, csv_path=None, interval=3.0, out=print, stop=None, check=None, sleep=time.sleep):
    """Sample every `interval` s for `secs` (0 = until stop/Ctrl-C). check(row) -> reason str stops it."""
    rows, t0, fh, w = [], time.monotonic(), None, None
    if csv_path:
        fh = open(csv_path, "w", newline="", encoding="utf-8")
        w = csv.DictWriter(fh, COLS, extrasaction="ignore")
        w.writeheader()
    try:
        while not (stop and stop.is_set()):
            row = sample(c, t0)
            rows.append(row)
            if w:
                w.writerow(row)
                fh.flush()
            out(" ".join(f"{k}={row[k]}" for k in ("t_s", "batt_pct", "temp_c", "volt_mv", "cpu_mhz", "fps", "cpu_load", "mem_user_free") if row[k] != ""))
            why = check(row) if check else None
            if why:
                return rows, why
            if secs and time.monotonic() - t0 + interval > secs:
                break
            sleep(interval)
    except KeyboardInterrupt:
        pass
    finally:
        if fh:
            fh.close()
    return rows, "done"


class Locked:
    """Share one Client between the macro thread and the sampler: whole commands are atomic."""

    def __init__(self, c):
        self._c, self._l = c, threading.RLock()

    def __getattr__(self, n):
        v = getattr(self._c, n)
        if not callable(v):
            return v

        def f(*a, **k):
            with self._l:
                return v(*a, **k)
        return f


def soak(c, macro, hours, csv_path=None, interval=5.0, out=print, clock=time.monotonic):
    if not os.path.isfile(macro):
        macro = os.path.join(__import__("vr_paths").data_dir(), "macros", f"{macro}.txt")
    if not os.path.isfile(macro):
        raise vr.RemoteError(f"macro not found: {macro}")
    lc, stop, why, crash0 = Locked(c), threading.Event(), ["done"], set(vr_tools.dump_names(c.text("crashes")))

    def check(row):
        b = _num(row["batt_pct"])
        if b is not None and b < LOW_BATT and row["charging"] in ("0", ""):
            return f"low battery ({b:.0f}% < {LOW_BATT}%)"
        new = set(vr_tools.dump_names(lc.text("crashes"))) - crash0
        return f"crash dump: {sorted(new)[0]}" if new else None

    res = {}

    def mon():
        res["rows"], r = monitor(lc, 0, csv_path, interval, out, stop, check)
        if r != "done":
            why[0] = r
        stop.set()
    th = threading.Thread(target=mon, daemon=True)
    th.start()
    t0, end, n = clock(), clock() + hours * 3600, 0
    try:
        while not stop.is_set() and clock() < end:
            vr.replay(lc, macro, out=lambda *a, **k: None)
            n += 1
    except KeyboardInterrupt:
        why[0] = "interrupted"
    except (vr.RemoteError, OSError) as e:
        why[0] = f"macro failed: {e}"
    stop.set()
    th.join(timeout=interval + 15)
    rows = res.get("rows", [])
    lines, flags = summary(rows)
    out(f"soak: {n} macro runs in {clock() - t0:.0f}s, {len(rows)} samples, stopped: {why[0]}")
    for l in lines:
        out("  " + l)
    return {"runs": n, "samples": len(rows), "stopped": why[0], "flags": flags,
            "ok": why[0] in ("done",) and not flags}


# ----------------------------------------------------------------------- CLI ----
def run(c, cmd, rest, out=print, ftp_factory=None):
    try:
        if cmd == "golden":
            return golden(c, rest, out)
        ap = argparse.ArgumentParser(prog=cmd)
        ap.add_argument("pos", nargs="*")
        ap.add_argument("--out"); ap.add_argument("--record", action="store_true"); ap.add_argument("--no-bundle", action="store_true")
        ap.add_argument("--secs", type=float, default=0); ap.add_argument("--csv"); ap.add_argument("--interval", type=float, default=3.0)
        ap.add_argument("--hours", type=float)
        a = ap.parse_args(rest)
        if cmd == "test":
            if len(a.pos) != 1:
                raise vr.RemoteError("usage: test <script.json|.py> [--out DIR] [--record] [--no-bundle]")
            r = run_script(c, a.pos[0], a.out, a.record, not a.no_bundle, out, ftp_factory)
            if not r["ok"]:
                raise vr.RemoteError(f"test failed: {r['failed']} of {r['total']} steps")
        elif cmd == "monitor":
            rows, _ = monitor(c, a.secs, a.csv, max(0.2, a.interval), out)
            out("\n".join(summary(rows)[0]))
        elif cmd == "soak":
            if len(a.pos) != 1 or not a.hours or a.hours <= 0:
                raise vr.RemoteError("usage: soak <macro> --hours H [--csv f] [--interval s]")
            if not soak(c, a.pos[0], a.hours, a.csv, max(0.2, a.interval), out)["ok"]:
                raise vr.RemoteError("soak ended early or flagged drift (see above)")
    except SystemExit:
        raise vr.RemoteError(f"bad arguments for {cmd} (see vr_test.py docstring)")
    except (ValueError, json.JSONDecodeError, FileNotFoundError, vr_screen.ScreenError) as e:
        raise vr.RemoteError(f"{cmd}: {e}")


# ------------------------------------------------------------------ selftest ----
def selftest(c):
    """c: Client on FakeVita (static screen, fps 59.9, crashes constant)."""
    import tempfile, xml.dom.minidom, vr_sync
    out = lambda *a, **k: None
    with tempfile.TemporaryDirectory() as d:
        sc = os.path.join(d, "t.json")
        steps = [{"do": "unlock"}, {"do": "launch", "title": "ABCD12345"}, {"do": "btn", "keys": "cross+up", "ms": 50},
                 {"do": "touch", "x": 10, "y": 20}, {"do": "stick", "side": "l", "x": 0, "y": -100, "ms": 50},
                 {"do": "swipe", "x1": 1, "y1": 2, "x2": 300, "y2": 2, "ms": 50}, {"do": "wait", "secs": 0.01},
                 {"do": "screenshot", "name": "home"}, {"do": "assert_screen", "golden": "home", "mask": [[0, 0, 50, 20]]},
                 {"do": "wait_screen", "golden": "home", "timeout": 2},
                 {"do": "assert_fps", "min": 30, "secs": 1}, {"do": "assert_no_crash"},
                 {"do": "assert_log_contains", "text": "kernel line"}]
        json.dump({"name": "fake", "steps": steps}, open(sc, "w"))
        rd = os.path.join(d, "r1")
        r = run_script(c, sc, os.path.join(d, "r0"), out=out, ftp_factory=vr_sync.FakeFtp)      # no golden yet
        assert not r["ok"] and r["failed"] == 1 and os.path.isfile(d + "/r0/bug-bundle.zip"), r
        r = run_script(c, sc, rd, record=True, out=out, ftp_factory=vr_sync.FakeFtp)
        assert r["ok"] and r["total"] == len(steps), r                      # --record writes golden, rest passes
        assert os.path.isfile(d + "/golden/home.png")
        r = run_script(c, sc, os.path.join(d, "r2"), out=out, ftp_factory=vr_sync.FakeFtp)
        assert r["ok"], r
        x = ET.parse(rd + "/report.xml").getroot()
        assert x.tag == "testsuite" and x.get("failures") == "0" and len(x.findall("testcase")) == len(steps)
        assert "PASSED" in open(rd + "/report.html").read() and os.path.isfile(rd + "/shots/07-home.png")
        # failing run: fps below threshold -> report FAILED, remaining steps skipped, bundle written, CLI exit via RemoteError
        steps[10]["min"] = 100
        json.dump(steps, open(sc, "w"))
        rf = os.path.join(d, "rf")
        try:
            run(c, "test", [sc, "--out", rf], out, vr_sync.FakeFtp)
            raise AssertionError("expected failure")
        except vr.RemoteError as e:
            assert "1 of" in str(e) and "failed" in str(e), e
        x = ET.parse(rf + "/report.xml").getroot()
        assert x.get("failures") == "1" and len(x.findall("testcase/failure")) == 1 and len(x.findall("testcase/skipped")) == 2
        assert "FAILED" in open(rf + "/report.html").read() and "fps 59.9 &lt; 100" in open(rf + "/report.html").read()
        import zipfile
        assert "manifest.json" in zipfile.ZipFile(rf + "/bug-bundle.zip").namelist()
        # .py script
        py = os.path.join(d, "t.py")
        open(py, "w").write("def run(t):\n    t.btn(keys='start', ms=20)\n    t.assert_no_crash()\n    t.assert_fps(min=1)\n")
        assert run_script(c, py, os.path.join(d, "rp"), out=out)["ok"]
        open(py, "w").write("def run(t):\n    t.assert_log_contains(text='no such line')\n    t.btn(keys='start')\n")
        assert not run_script(c, py, os.path.join(d, "rq"), bundle=False, out=out)["ok"]
        # golden record/check
        gd = os.path.join(d, "g")
        run(c, "golden", ["record", gd], out)
        run(c, "golden", ["check", gd, "--mask", "0,0,10,10"], out)
        ppm_ = c.shot()
        w_, h_, raw_ = vr_screen.read_image(ppm_)
        bad = bytearray(raw_)
        bad[3 * (100 * w_ + 100):3 * (100 * w_ + 100) + 3] = b"\xff\xff\xff"        # change one pixel
        assert compare(ppm_, ppm_, 1) == 0 and compare(b"P6\n%d %d\n255\n" % (w_, h_) + bytes(bad), ppm_, 0.0) > 0
        assert compare(b"P6\n%d %d\n255\n" % (w_, h_) + bytes(bad), ppm_, 0.0, mask=[(90, 90, 20, 20)]) == 0
        # monitor
        csvp = os.path.join(d, "m.csv")
        rows, why = monitor(c, 0.3, csvp, 0.1, out)
        assert why == "done" and len(rows) >= 2 and rows[0]["batt_pct"] == "80" and rows[0]["cpu_load"] == 18.3
        lines = open(csvp).read().splitlines()
        assert lines[0].split(",")[:3] == ["t_s", "batt_pct", "charging"] and len(lines) == len(rows) + 1
        run(c, "monitor", ["--secs", "0.3", "--interval", "0.2", "--csv", csvp], out)
        # summary: leak + fps drop flagged
        rows = [{"mem_user_free": 1000 - i * 20, "fps": 60 - i * 3, "temp_c": 30 + 2 * i} for i in range(8)]
        _, fl = summary(rows)
        assert any("leak" in f for f in fl) and any("fps" in f for f in fl) and any("temperature" in f for f in fl), fl
        assert summary([{"mem_user_free": 5}] * 6)[1] == []
        # soak: macro on the fake, then stop on crash and on low battery (stubs)
        mac = os.path.join(d, "m.txt")
        open(mac, "w").write("0.0 btn cross 20\n0.05 touch 1 2\n")
        res = soak(c, mac, 0.0004, csvp, 0.2, out)
        assert res["ok"] and res["runs"] >= 1 and res["samples"] >= 1 and res["stopped"] == "done", res

        class Stub:
            def __init__(s, batt=80, crash=False):
                s.n, s.batt, s.crash, s.s = 0, batt, crash, c.s
            def ok(s, l):
                if l == "perf":
                    s.n += 1
                    b = s.batt - s.n * 5
                    return f"perf cpu_mhz=333 cpu_load=10/-1/-1/-1 batt_pct={b} charging=0 temp_c=30 volt_mv=4000 mem_user_free=100"
                return "fps 60.0" if l.startswith("fps") else "ok"
            def text(s, l):
                return "psp2core-new.psp2dmp 1 x\n" if s.crash and s.n >= 2 else ""
            def cmd(s, l):
                time.sleep(0.01)
                return "ok"
        r = soak(Stub(), mac, 0.01, None, 0.05, out)
        assert r["stopped"].startswith("low battery") and not r["ok"], r
        r = soak(Stub(100, True), mac, 0.01, None, 0.05, out)
        assert r["stopped"].startswith("crash dump: psp2core-new"), r
    return "test runner (json/py steps, goldens+mask, junit/html, bug bundle, skip-after-fail), golden record/check, monitor csv, soak stop rules"


if __name__ == "__main__":
    print(__doc__)
