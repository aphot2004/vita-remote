#!/usr/bin/env python3
"""`ci`: unattended hardware-in-the-loop pipeline (stdlib). Full guide: docs/CI.md.

  ci [<vpk|ux0:path>] [TITLEID] [--suite DIR|SCRIPT] [--junit F] [--out DIR] [--bundle-on-fail] [--perf perf.json]
     [--golden FILE.png]... [--golden-threshold T] [--symbols DIR|ELF] [--wait SECS] [--settle SECS] [--no-launch]

Stages: wait for the plugin (default 300 s) -> unlock -> install the VPK (a local file goes over the plugin FTP,
sha1-verified; TITLEID comes from the install reply or the argument) -> launch -> settle (default 5 s) ->
golden checks -> test scripts (every *.json with steps and *.py in --suite; see `test` in docs/COMMANDS.md) ->
perf thresholds -> crash detection (new psp2dmp since the start, symbolized with --symbols, recorded in the crash history).
Outputs in --out (default vita-ci-<time>): junit.xml (or --junit), summary.json, per-script reports, bug-bundle.zip
with --bundle-on-fail. Exit: 0 pass, 1 test/golden/perf failure, 2 crash detected, 3 infrastructure (plugin
unreachable, unlock/install/launch failed), 64 usage.
perf.json keys (all optional): secs (sampling window 1-10, default 5), min_fps, max_frame_ms (worst frame),
max_avg_frame_ms, max_hitches, max_cpu (busiest core, % busy).
"""
import argparse, json, os, re, sys, time
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

OK, FAIL, CRASH, INFRA, USAGE = 0, 1, 2, 3, 64
TID = re.compile(r"[A-Z0-9]{9}")
PERF_KEYS = {"secs": (1, 10), "min_fps": (0, 1000), "max_frame_ms": (0, 1e6), "max_avg_frame_ms": (0, 1e6),
             "max_hitches": (0, 1e6), "max_cpu": (0, 100)}


class CiError(Exception):
    """Usage problem (exit 64)."""


class Infra(Exception):
    """Environment problem: exit 3."""


def load_perf(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        raise CiError(f"--perf {path}: {e}")
    if not isinstance(d, dict):
        raise CiError("--perf: a JSON object {\"min_fps\": 30, ...}")
    for k, v in d.items():
        if k not in PERF_KEYS:
            raise CiError(f"--perf: unknown key {k!r} (allowed: {', '.join(PERF_KEYS)})")
        lo, hi = PERF_KEYS[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise CiError(f"--perf: {k} must be a number {lo}-{hi}")
    return d


def find_scripts(suite):
    if os.path.isfile(suite):
        return [suite]
    if not os.path.isdir(suite):
        raise CiError(f"--suite: no such file or directory: {suite}")
    import vr_test
    out = []
    for n in sorted(os.listdir(suite)):
        p = os.path.join(suite, n)
        if n.startswith(("_", ".")) or not os.path.isfile(p):
            continue
        if n.endswith(".py"):
            out.append(p)
        elif n.endswith(".json"):
            try:
                vr_test.load_steps(p)
                out.append(p)
            except Exception:                  # perf.json and other non-test JSON live next to the tests
                pass
    return out


def parse(rest):
    ap = argparse.ArgumentParser(prog="ci", add_help=False)
    ap.add_argument("target", nargs="*")
    ap.add_argument("--suite")
    ap.add_argument("--junit")
    ap.add_argument("--out")
    ap.add_argument("--bundle-on-fail", action="store_true")
    ap.add_argument("--perf")
    ap.add_argument("--golden", action="append", default=[])
    ap.add_argument("--golden-threshold", type=float, default=4.0)
    ap.add_argument("--symbols")
    ap.add_argument("--wait", type=int, default=300)
    ap.add_argument("--settle", type=float, default=5.0)
    ap.add_argument("--no-launch", action="store_true")
    def err(m):
        raise CiError(f"ci: {m}\nusage: ci [<vpk|ux0:path>] [TITLEID] [--suite DIR|SCRIPT] [--junit F] [--out DIR] [--bundle-on-fail] "
                      "[--perf perf.json] [--golden F.png] [--symbols DIR|ELF] [--wait S] [--settle S] [--no-launch]")
    ap.error = err
    a = ap.parse_args(rest)
    a.vpk = a.tid = None
    for t in a.target:
        if TID.fullmatch(t) and not os.path.exists(t) and not a.tid:
            a.tid = t
        elif not a.vpk:
            a.vpk = t
        else:
            raise CiError(f"unexpected argument {t!r}")
    if a.vpk and not a.vpk.startswith("ux0:") and not os.path.isfile(a.vpk):
        raise CiError(f"no such file: {a.vpk}")
    if not 0 <= a.wait <= 7200 or not 0 <= a.settle <= 600:
        raise CiError("--wait 0-7200, --settle 0-600")
    a.perf_cfg = load_perf(a.perf) if a.perf else None
    if a.suite:
        a.scripts = find_scripts(a.suite)
    else:
        a.scripts = []
    return a


class Report:
    def __init__(self):
        self.cases, self.extra = [], []            # extra: <testsuite> elements merged from test scripts

    def add(self, name, status, secs=0.0, msg="", suite="ci"):
        self.cases.append({"suite": suite, "name": name, "status": status, "secs": round(secs, 3), "msg": msg})

    def failed(self):
        return [c for c in self.cases if c["status"] in ("fail", "error")]

    def junit(self, path):
        root = ET.Element("testsuites")
        n = len(self.cases)
        ts = ET.SubElement(root, "testsuite", name="ci", tests=str(n), failures=str(sum(c["status"] == "fail" for c in self.cases)),
                           errors=str(sum(c["status"] == "error" for c in self.cases)),
                           time=f"{sum(c['secs'] for c in self.cases):.3f}")
        for c in self.cases:
            tc = ET.SubElement(ts, "testcase", classname=c["suite"], name=c["name"], time=f"{c['secs']:.3f}")
            if c["status"] in ("fail", "error"):
                ET.SubElement(tc, c["status"] == "fail" and "failure" or "error", message=c["msg"][:300]).text = c["msg"]
            elif c["status"] == "skip":
                ET.SubElement(tc, "skipped", message=c["msg"])
        root.extend(self.extra)
        ET.indent(root)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def _timed(rep, name, fn, out, suite="ci"):
    """Run fn() -> msg|None; AssertionError = fail, anything else = error. Returns True when it passed."""
    t0 = time.monotonic()
    try:
        msg = fn() or ""
        rep.add(name, "pass", time.monotonic() - t0, msg, suite)
        out(f"[ci] PASS {name} {msg}".rstrip())
        return True
    except AssertionError as e:
        rep.add(name, "fail", time.monotonic() - t0, str(e), suite)
        out(f"[ci] FAIL {name}: {e}")
    except Exception as e:
        rep.add(name, "error", time.monotonic() - t0, f"{type(e).__name__}: {e}", suite)
        out(f"[ci] ERROR {name}: {type(e).__name__}: {e}")
    return False


def perf_check(c, cfg, rep, out):
    import vr_test
    secs = int(cfg.get("secs", 5))
    c.ok("perf")                                     # primes the per-core busy counters
    f = c.ok(f"fps {secs}")
    p = vr_test.kv(c.ok("perf"))
    k = vr_test.kv(f)
    fps = float(f.split()[1])
    loads = [int(x) for x in p.get("cpu_load", "").split("/") if x.lstrip("-").isdigit() and int(x) >= 0]
    vals = {"min_fps": (fps, ">="), "max_frame_ms": (float(k.get("worst", "nan")), "<="),
            "max_avg_frame_ms": (float(k.get("avg", "nan")), "<="), "max_hitches": (float(k.get("hitches", "nan")), "<="),
            "max_cpu": (float(max(loads)) if loads else float("nan"), "<=")}
    out(f"[ci] perf window {secs}s: {f}  cpu_load={p.get('cpu_load')}")

    def chk(key, limit):
        v, op = vals[key]
        if v != v:                                   # nan: the metric was not reported
            raise AssertionError(f"{key}: no value in the reply")
        good = v >= limit if op == ">=" else v <= limit
        if not good:
            raise AssertionError(f"{key}: measured {v:g} {'<' if op == '>=' else '>'} limit {limit:g}"
                                 + (" (single-buffered app? fps reads 0)" if key == "min_fps" and v == 0 else ""))
        return f"{v:g} {op} {limit:g}"
    for key, limit in cfg.items():
        if key != "secs":
            _timed(rep, f"perf {key}", lambda key=key, limit=limit: chk(key, limit), out)


def crash_check(c, before, rep, out, symbols, ftp_factory):
    import vr_crash, vr_tools
    new = sorted(set(vr_tools.dump_names(c.text("crashes"))) - before)
    if not new:
        rep.add("no new crash dump", "pass")
        out("[ci] PASS no new crash dump")
        return []
    for n in new:
        t0 = time.monotonic()
        try:
            summ = c.text(f"crash {n}")
            dump = None
            if vr_crash.symbols_path(symbols):
                try:
                    with (ftp_factory or vr_tools.VitaFtp)(c.ok, c.host, c.token) as f:
                        dump = vr_crash.Dump(f.get("/ux0:/data/" + n))
                except Exception as e:
                    out(f"[ci] (no backtrace: {e})")
            text, info, _, notes = vr_crash.report(summ, dump, symbols)
            info["name"] = info.get("name") or n
            t = vr_crash.TIDRE.search(n)
            info["tid"] = info.get("tid") or (t.group(1) if t else None)
            e, _ = vr_crash.History().add(info)
            msg = f"{n}: {info['sig']} (seen {e['count']}x since {e['first']})\n" + text + "".join(f"symbols: {x}\n" for x in notes)
        except Exception as e:
            msg = f"{n}: crash summary failed: {e}"
        rep.add(f"crash {n}", "fail", time.monotonic() - t0, msg)
        out(f"[ci] CRASH {msg}".rstrip())
    return new


def ci(a, connect, out=print, ftp_factory=None, sleep=time.sleep, now=time.monotonic):
    """Returns (exit code, Report)."""
    import vita_remote as vr, vr_dev, vr_test, vr_tools, vr_screen
    rep = Report()
    outdir = a.out or time.strftime("vita-ci-%Y%m%d-%H%M%S")
    os.makedirs(outdir, exist_ok=True)
    code, crashed, c = OK, [], None
    try:
        try:
            c = vr_dev.wait_plugin(connect, a.wait, out, sleep=sleep, now=now)
            vr_dev.ensure_unlocked(c, out)
            rep.add("plugin ready + unlocked", "pass")
        except Exception as e:
            rep.add("plugin ready + unlocked", "error", msg=str(e))
            raise Infra(str(e))
        before = set(vr_tools.dump_names(c.text("crashes")))
        tid = a.tid
        if a.vpk:
            def install():
                nonlocal tid
                v = a.vpk if a.vpk.startswith("ux0:") else vr_dev.upload_vpk(c, a.vpk, ftp_factory)
                res = c.install(v, poll=0.2, out=lambda *x: None)
                m = re.search(r"installed (\w{9})", res)
                tid = tid or (m.group(1) if m else None)
                return f"{res} ({a.vpk})"
            if not _timed(rep, "install", install, out):
                raise Infra("install failed: " + rep.cases[-1]["msg"])
        if tid and not a.no_launch:
            if not _timed(rep, f"launch {tid}", lambda: c.ok(f"launch {tid}"), out):
                raise Infra("launch failed: " + rep.cases[-1]["msg"])
            sleep(a.settle)
        for g in a.golden:
            def gold(g=g):
                m = vr_test.compare(c.shot(), g, a.golden_threshold)
                assert m <= a.golden_threshold, f"mean_abs {m:.3f} > {a.golden_threshold}"
                return f"mean_abs {m:.3f}"
            _timed(rep, f"golden {os.path.basename(g)}", gold, out)
        for s in a.scripts:
            name = os.path.splitext(os.path.basename(s))[0]
            d = os.path.join(outdir, name)
            t0 = time.monotonic()
            try:
                r = vr_test.run_script(c, s, d, bundle=False, out=lambda *x: None, ftp_factory=ftp_factory)
                try:
                    suite = ET.parse(os.path.join(d, "report.xml")).getroot()
                    suite.set("name", f"suite:{name}")
                    for tc in suite.iter("testcase"):
                        tc.set("classname", f"suite.{name}")
                    rep.extra.append(suite)
                except (OSError, ET.ParseError):
                    pass
                rep.add(f"script {name}", "pass" if r["ok"] else "fail", time.monotonic() - t0,
                        f"{r['total']} steps, {r['failed']} failed; report {d}/report.html")
                out(f"[ci] {'PASS' if r['ok'] else 'FAIL'} script {name}: {r['total']} steps, {r['failed']} failed")
            except Exception as e:
                rep.add(f"script {name}", "error", time.monotonic() - t0, f"{type(e).__name__}: {e}")
                out(f"[ci] ERROR script {name}: {type(e).__name__}: {e}")
        if a.perf_cfg:
            try:
                perf_check(c, a.perf_cfg, rep, out)
            except Exception as e:
                rep.add("perf sampling", "error", msg=f"{type(e).__name__}: {e}")
                out(f"[ci] ERROR perf sampling: {e}")
        crashed = crash_check(c, before, rep, out, a.symbols, ftp_factory)
        code = CRASH if crashed else FAIL if rep.failed() else OK
    except Infra as e:
        out(f"[ci] INFRASTRUCTURE: {e}")
        code = INFRA
    except (vr.RemoteError, OSError) as e:
        rep.add("connection", "error", msg=str(e))
        out(f"[ci] INFRASTRUCTURE: {e}")
        code = INFRA
    if code != OK and a.bundle_on_fail and c is not None:
        try:
            p = os.path.join(outdir, "bug-bundle.zip")
            vr_tools.bundle(c, [p], lambda *x, **k: None, ftp_factory)
            out(f"[ci] bundle: {p}")
        except Exception as e:
            out(f"[ci] bundle failed: {e}")
    if c is not None:
        c.close()
    junit = a.junit or os.path.join(outdir, "junit.xml")
    rep.junit(junit)
    with open(os.path.join(outdir, "summary.json"), "w", encoding="utf-8") as f:
        json.dump({"exit": code, "crashes": crashed, "junit": junit, "cases": rep.cases}, f, indent=1)
    n_bad = len(rep.failed())
    out(f"[ci] {'PASSED' if code == OK else 'FAILED'} exit={code}: {len(rep.cases)} checks, {n_bad} failed; junit {junit}")
    return code, rep


def main(rest, connect, out=print, **kw):
    try:
        a = parse(rest)
    except CiError as e:
        out(str(e))
        return USAGE
    return ci(a, connect, out, **kw)[0]


# ------------------------------------------------------------------- selftest ----
def selftest(c):
    """c: Client on FakeVita (fps 59.9 worst 33.36, cpu_load 12/40/3/-1, install ok, constant crash list)."""
    import tempfile, vita_remote as vr, vr_sync, vr_test, vr_crash
    port = c.s.getpeername()[1]
    token = c.token
    mk = lambda cls=vr.Client: (lambda: cls("127.0.0.1", token, port=port, timeout=5))
    msgs = []
    out = lambda *a, **k: msgs.append(" ".join(map(str, a)))
    old_home = os.environ.get("VITA_REMOTE_HOME")
    with tempfile.TemporaryDirectory() as d:
        os.environ["VITA_REMOTE_HOME"] = os.path.join(d, "home")
        try:
            suite = os.path.join(d, "tests")
            os.makedirs(suite)
            with open(os.path.join(suite, "smoke.json"), "w") as f:
                json.dump([{"do": "unlock"}, {"do": "assert_no_crash"}, {"do": "assert_fps", "min": 30, "secs": 1}], f)
            with open(os.path.join(suite, "perf.json"), "w") as f:
                json.dump({"secs": 1, "min_fps": 30, "max_frame_ms": 50, "max_avg_frame_ms": 20, "max_hitches": 5, "max_cpu": 90}, f)
            assert find_scripts(suite) == [os.path.join(suite, "smoke.json")]              # perf.json is not a test
            base = ["ux0:data/app.vpk", "--suite", suite, "--perf", os.path.join(suite, "perf.json"), "--settle", "0"]
            # all green
            od = os.path.join(d, "o1")
            rc = main(base + ["--out", od], mk(), out, ftp_factory=vr_sync.FakeFtp, sleep=lambda s: None)
            assert rc == OK, msgs
            x = ET.parse(os.path.join(od, "junit.xml")).getroot()
            assert x.tag == "testsuites" and x.find("testsuite").get("failures") == "0", ET.tostring(x)[:400]
            names = [t.get("name") for t in x.iter("testcase")]
            assert "install" in names and "launch ABCD12345" in names and "perf min_fps" in names and "no new crash dump" in names, names
            assert any(s.get("name") == "suite:smoke" for s in x.findall("testsuite")) and not os.path.exists(os.path.join(od, "bug-bundle.zip"))
            assert json.load(open(os.path.join(od, "summary.json")))["exit"] == 0
            # perf thresholds fail -> exit 1; bundle-on-fail writes the zip
            for bad, key in (({"min_fps": 100}, "min_fps"), ({"max_frame_ms": 10}, "max_frame_ms"), ({"max_cpu": 30}, "max_cpu"),
                             ({"max_hitches": 0}, "max_hitches")):
                pp = os.path.join(d, "bad.json")
                json.dump(dict(bad, secs=1), open(pp, "w"))
                od = os.path.join(d, "o2" + key)
                msgs.clear()
                rc = main(["ux0:data/app.vpk", "--perf", pp, "--settle", "0", "--out", od, "--bundle-on-fail"], mk(), out,
                          ftp_factory=vr_sync.FakeFtp, sleep=lambda s: None)
                assert rc == FAIL and any(f"FAIL perf {key}" in m for m in msgs), (key, rc, msgs)
                assert os.path.isfile(os.path.join(od, "bug-bundle.zip"))
            # failing script, golden mismatch -> 1
            with open(os.path.join(suite, "bad.json"), "w") as f:
                json.dump([{"do": "assert_log_contains", "text": "never printed"}], f)
            os.makedirs(os.path.join(d, "g"))
            vr.ppm_to_png(b"P6\n480 272\n255\n" + bytes(480 * 272 * 3), os.path.join(d, "g", "black.png"))
            msgs.clear()
            rc = main(["ux0:data/app.vpk", "--suite", suite, "--golden", os.path.join(d, "g", "black.png"), "--settle", "0",
                       "--out", os.path.join(d, "o3")], mk(), out, ftp_factory=vr_sync.FakeFtp, sleep=lambda s: None)
            assert rc == FAIL and any("FAIL golden black.png" in m for m in msgs) and any("FAIL script bad" in m for m in msgs), msgs
            # golden that matches: record from the same screen
            vr_test.golden(c, ["record", os.path.join(d, "g2")], out)
            rc = main(["ux0:data/app.vpk", "--golden", os.path.join(d, "g2", "screen.png"), "--settle", "0", "--out", os.path.join(d, "o4")],
                      mk(), out, sleep=lambda s: None)
            assert rc == OK, msgs

            # crash appears after the start -> exit 2, recorded in the history
            class Crashy(vr.Client):
                n = 0

                def text(self, line):
                    r = super().text(line)
                    if line == "crashes":
                        Crashy.n += 1
                        if Crashy.n > 1:
                            r += "psp2core-2026-11-26-10-30-00-ABCD12345.psp2dmp 5 2026-11-26 10:30\n"
                    return r
            msgs.clear()
            rc = main(["ux0:data/app.vpk", "--settle", "0", "--out", os.path.join(d, "o5")], mk(Crashy), out, sleep=lambda s: None)
            assert rc == CRASH and any("CRASH psp2core-2026-11-26-10-30-00" in m for m in msgs), msgs
            h = vr_crash.History().rows()
            # the earlier --bundle-on-fail runs recorded the (constant) fake dump too; the new one is counted on top
            assert len(h) == 1 and h[0]["count"] == 2 and h[0]["tid"] == "ABCD12345" and h[0]["dumps"][-1].startswith("psp2core-2026-11-26-10-30"), h
            # infrastructure: plugin never answers (fake clock) -> 3; nothing else runs
            clock = [0.0]
            msgs.clear()
            rc = main(["--wait", "30", "--out", os.path.join(d, "o6")], lambda: (_ for _ in ()).throw(OSError("refused")), out,
                      sleep=lambda s: clock.__setitem__(0, clock[0] + s), now=lambda: clock[0])
            assert rc == INFRA and any("INFRASTRUCTURE" in m for m in msgs)
            # usage errors -> 64 (bad perf key, missing vpk, bad suite)
            for bad in (["--perf", os.path.join(d, "nope.json")], ["missing.vpk"], ["--suite", os.path.join(d, "nosuch")], ["--wait", "x"],
                        ["a.vpk", "b.vpk"]):
                assert main(bad, mk(), out) == USAGE, bad
            pp = os.path.join(d, "unk.json")
            json.dump({"min_fpz": 3}, open(pp, "w"))
            assert main(["--perf", pp], mk(), out) == USAGE
        finally:
            if old_home is None:
                os.environ.pop("VITA_REMOTE_HOME", None)
            else:
                os.environ["VITA_REMOTE_HOME"] = old_home
    return "ci pipeline: green run + junit merge, perf/golden/script failures (1) + bundle, crash (2) + history, infra (3), usage (64)"


if __name__ == "__main__":
    print(__doc__)
