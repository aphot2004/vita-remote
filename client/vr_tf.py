"""Backend + page fragments of the web UI "Tests & Files" tab (stdlib). vr_ui.py only wires this in:
UI.tf = TF(...), POST /tf -> UI.tf.handle(ui, d), GET /report/... -> UI.tf.report(path), PAGE = inject(PAGE).

Model kept from vr_ui: fixed whitelist, ASCII regexes, no raw passthrough, confirm for rm / restore / test runs.
  tests   : only examples/*.json|py can run (confirm); reports served read-only from <data>/reports.
  monitor : own plugin connection, CSV <data>/monitor.csv, tail for the chart.
  files   : save-data backup/restore only (browsing, upload, download, edit live in the Files tab, vr_fm.py).
"""
import csv, io, os, re, sys, threading, time

import vita_remote as vr
import vr_sync, vr_test, vr_tools

NAME = re.compile(r"[\w-]{1,40}\.(?:json|py)", re.A)
RUN = re.compile(r"[\w.-]{1,80}", re.A)
REPORT_FILE = re.compile(r"report\.html|report\.xml|bug-bundle\.zip|shots/[\w.-]{1,80}\.png", re.A)
ARCH = re.compile(r"[A-Z0-9]{9}-[\w-]{1,40}\.tar\.gz", re.A)
EXAMPLES = os.path.join(getattr(sys, "_MEIPASS", None) or os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir), "examples")


class TF:
    def __init__(self, data_dir, examples=EXAMPLES, ftp_factory=None):
        self.data, self.examples, self.ftp_factory = data_dir, os.path.normpath(examples), ftp_factory
        self.reports = os.path.join(data_dir, "reports")
        self.csv = os.path.join(data_dir, "monitor.csv")
        self.run_state, self.mon, self.lock = None, None, threading.Lock()

    # ---- helpers
    def _client(self, ui):
        s = ui.need()
        return vr.Client(s.ip, ui.token, port=ui.vita_port, timeout=30)

    def _ftp(self, ui):
        s = ui.need()
        f = (self.ftp_factory or vr_tools.VitaFtp)(lambda l: s.cmd(l)[0], s.ip, ui.token)

        class C:                                               # what vr_sync.app_running needs, via the UI session
            ok = staticmethod(lambda l: s.cmd(l)[0])
            text = staticmethod(lambda l: (lambda r: r[1] if r[1] is not None else r[0] + "\n")(s.cmd(l)))
        return f, C

    def handle(self, ui, d):
        area = d.get("area")
        try:
            if area == "tests":
                return self.tests(ui, d)
            if area == "monitor":
                return self.monitor(ui, d)
            if area == "files":
                return self.files(ui, d)
        except (vr_sync.SyncError, vr_tools.ToolError) as e:
            raise vr.RemoteError(str(e))
        raise PermissionError("area: tests|monitor|files")

    # ---- tests
    def names(self):
        try:
            return sorted(n for n in os.listdir(self.examples) if NAME.fullmatch(n))
        except FileNotFoundError:
            return []

    def tests(self, ui, d):
        op = d.get("op")
        if op == "list":
            return {"tests": self.names(), "state": self.run_state}
        if op == "status":
            return {"state": self.run_state}
        if op != "run" or d.get("name") not in self.names():
            raise PermissionError("op list|status|run, name = an examples/ test")
        if d.get("confirm") is not True:
            raise PermissionError("needs confirm")
        with self.lock:
            if self.run_state and self.run_state["status"] == "running":
                raise vr.RemoteError("a test is already running")
            c = self._client(ui)
            run_id = time.strftime("%Y%m%d-%H%M%S-") + d["name"].rsplit(".", 1)[0]
            st = self.run_state = {"name": d["name"], "status": "running", "log": [], "report": None, "ok": None}
        threading.Thread(target=self._run, args=(c, d["name"], run_id, st), daemon=True).start()
        return {"state": st}

    def _run(self, c, name, run_id, st):
        try:
            r = vr_test.run_script(c, os.path.join(self.examples, name), os.path.join(self.reports, run_id),
                                   out=lambda *a, **k: st["log"].append(" ".join(map(str, a))[:300]),
                                   ftp_factory=self.ftp_factory)
            st["ok"], st["report"] = r["ok"], f"/report/{run_id}/report.html"
            st["status"] = "done"
        except Exception as e:
            st["log"].append(f"error: {e}")
            st["status"], st["ok"] = "done", False
        finally:
            c.close()

    def report(self, path):
        """GET /report/<run>/<file> -> (bytes, ctype, headers) or None."""
        m = re.fullmatch(r"/report/([\w.-]{1,80})/(.+)", path, re.A)
        if not m or not RUN.fullmatch(m[1]) or m[1] in (".", "..") or not REPORT_FILE.fullmatch(m[2]):
            return None
        try:
            data = open(os.path.join(self.reports, m[1], m[2]), "rb").read()
        except OSError:
            return None
        ty = {"html": "text/html; charset=utf-8", "xml": "application/xml", "zip": "application/zip", "png": "image/png"}[m[2].rsplit(".", 1)[1]]
        h = [("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'")]
        if ty == "application/zip":
            h.append(("Content-Disposition", 'attachment; filename="bug-bundle.zip"'))
        return data, ty, tuple(h)

    # ---- monitor
    def monitor(self, ui, d):
        op = d.get("op")
        if op == "start":
            secs, iv = int(d.get("secs", 600)), float(d.get("interval", 3))
            if not 10 <= secs <= 3600 or not 2 <= iv <= 60:
                raise PermissionError("secs 10-3600, interval 2-60")
            with self.lock:
                if self.mon and self.mon[0].is_alive():
                    raise vr.RemoteError("monitor already running")
                c, stop = self._client(ui), threading.Event()

                def go():
                    try:
                        vr_test.monitor(c, secs, self.csv, iv, lambda *a, **k: None, stop)
                    except Exception:
                        pass
                    finally:
                        c.close()
                os.makedirs(self.data, exist_ok=True)
                self.mon = (threading.Thread(target=go, daemon=True), stop)
                self.mon[0].start()
            return {"running": True}
        if op == "stop":
            if self.mon:
                self.mon[1].set()
            return {"running": False}
        if op == "tail":
            n = max(1, min(int(d.get("n", 120)), 300))
            try:
                with open(self.csv, newline="", encoding="utf-8", errors="replace") as f:
                    txt = f.read()
                txt = txt[:txt.rfind("\n") + 1]                 # the sampler may be mid-write: whole lines only
                rows = list(csv.DictReader(io.StringIO(txt)))[-n:]
            except OSError:
                rows = []
            return {"running": bool(self.mon and self.mon[0].is_alive()), "rows": rows, "cols": list(vr_test.COLS)}
        raise PermissionError("op start|stop|tail")

    # ---- files
    def files(self, ui, d):
        op, path = d.get("op"), str(d.get("path", ""))
        tid = str(d.get("tid", ""))
        sd = os.path.join(self.data, "savedata")
        if op == "backups":
            return {"archives": [os.path.basename(p) for p in vr_sync.archives(tid or None, sd)]}

        if op in ("backup", "restore"):
            ftp, C = self._ftp(ui)
            log = []
            o = lambda *a, **k: log.append(" ".join(map(str, a)))
            vr_sync.save_dir(tid)
            if op == "restore":
                if d.get("confirm") is not True:
                    raise PermissionError("needs confirm")
                arch = str(d.get("archive", ""))
                if not ARCH.fullmatch(arch) or not arch.startswith(tid + "-") or arch not in [os.path.basename(p) for p in vr_sync.archives(tid, sd)]:
                    raise PermissionError("archive: pick one from the list")
            with ftp as f:
                if op == "backup":
                    vr_sync.backup(f.f, tid, sd, o)
                else:
                    vr_sync.restore(C, f.f, tid, os.path.join(sd, arch), sd, o)
            return {"log": "\n".join(log)}
        raise PermissionError("op backup|backups|restore (browse files in the Files tab)")


# ------------------------------------------------------------------ page ----
NAV = '<button role="tab" data-p="tf">Tests &amp; Saves</button>'
PANEL = r"""<div class="panel" id="tf" hidden>
 <div class="card"><h2>Tests</h2><div class="row"><label>Example<select id="tfname"></select></label>
  <button class="p" id="tfrun" type="button">Run</button><a id="tfrep" target="_blank" rel="noopener" hidden>Open report</a></div>
  <pre id="tfout"></pre><p class="hint">Runs <code>examples/*.json|py</code> on the Vita over a second connection (launches/inputs are real). JUnit + HTML in <code>~/.vita-remote/reports/</code>; a failure adds a bug bundle.</p></div>
 <div class="card"><h2>Monitor</h2><div class="row"><label>Secs<input id="tfms" type="number" min="10" max="3600" value="300"></label>
  <label>Every s<input id="tfmi" type="number" min="2" max="60" value="3"></label>
  <label>Metric<select id="tfmm"></select></label><button class="p" id="tfmgo" type="button">Start</button><button id="tfmstop" type="button">Stop</button></div>
  <canvas id="tfchart" width="640" height="150" style="width:100%;max-width:640px;border:1px solid var(--bd);border-radius:8px;background:var(--code)"></canvas><pre id="tfmout"></pre></div>
 <div class="card"><h2>Save data</h2><div class="row"><label>Title ID<input id="tftid" size="10" maxlength="9" placeholder="ABCD12345"></label>
  <button class="p" id="tfbk" type="button">Back up</button><label>Archive<select id="tfarc"></select></label><button id="tfrs" type="button">Restore</button></div>
  <pre id="tffout"></pre><p class="hint">Browse, upload, download and edit files in the Files tab. Backups: <code>~/.vita-remote/savedata/</code>. Restore is refused while the app runs and backs up the current save first.</p></div>
</div>
"""
JS = r"""
// --- Tests & Files
(()=>{const T=(a,b)=>post('/tf',Object.assign({area:a},b)),sel=(id,vals)=>{const s=$(id);s.replaceChildren(...vals.map(v=>{const o=el('option',v);o.value=v;return o}))};
let tfRun=null;
function tfState(st){if(!st)return;out('tfout',(st.log||[]).join('\n')||st.status,st.ok===false);const a=$('tfrep');a.hidden=!st.report;if(st.report){a.href=st.report}
 if(st.status=='running')setTimeout(()=>safe('tfout',async()=>tfState((await T('tests',{op:'status'})).state)),1000)}
async function tfList(){const j=await T('tests',{op:'list'});sel('tfname',j.tests);tfState(j.state)}
$('tfrun').onclick=()=>safe('tfout',async()=>{const n=$('tfname').value;if(!n)return;if(!confirm('Run '+n+' on the Vita now? It sends real inputs and may launch apps.'))return;tfState((await T('tests',{op:'run',name:n,confirm:true})).state)});
const MET=['fps','batt_pct','temp_c','volt_mv','cpu_load','cpu_mhz','mem_user_free','mem_cdram_free','mem_phycont_free'];sel('tfmm',MET);
$('tfmgo').onclick=()=>safe('tfmout',async()=>{await T('monitor',{op:'start',secs:+$('tfms').value,interval:+$('tfmi').value});tfChart()});
$('tfmstop').onclick=()=>safe('tfmout',async()=>{await T('monitor',{op:'stop'})});
async function tfChart(){const j=await T('monitor',{op:'tail',n:200}),m=$('tfmm').value,cv=$('tfchart'),x=cv.getContext('2d'),W=cv.width,H=cv.height;
 const v=j.rows.map(r=>r[m]===''||r[m]==null?NaN:+r[m]);x.clearRect(0,0,W,H);const f=v.filter(a=>!isNaN(a));
 out('tfmout',(j.running?'running ':'stopped ')+j.rows.length+' samples'+(f.length?'  '+m+' last '+f[f.length-1]+'  min '+Math.min(...f)+'  max '+Math.max(...f):''));if(f.length<2)return;
 const lo=Math.min(...f),hi=Math.max(...f),sp=(hi-lo)||1;x.strokeStyle=getComputedStyle(document.body).color;x.lineWidth=1.5;x.beginPath();
 v.forEach((a,i)=>{const px=i/(v.length-1)*(W-8)+4,py=H-8-((a-lo)/sp)*(H-16);if(isNaN(a))return;i?x.lineTo(px,py):x.moveTo(px,py)});x.stroke()}
$('tfmm').onchange=()=>safe('tfmout',tfChart);
const tid=()=>$('tftid').value.trim();
async function tfArc(){if(!/^[A-Z0-9]{9}$/.test(tid()))return;sel('tfarc',(await T('files',{op:'backups',tid:tid()})).archives)}
$('tftid').onchange=()=>safe('tffout',tfArc);
$('tfbk').onclick=()=>safe('tffout',async()=>{out('tffout',(await T('files',{op:'backup',tid:tid()})).log);tfArc()});
$('tfrs').onclick=()=>safe('tffout',async()=>{const a=$('tfarc').value;if(!a||!confirm('Restore '+a+' over the save data of '+tid()+'? The current save is backed up first; the app must be closed.'))return;
 out('tffout',(await T('files',{op:'restore',tid:tid(),archive:a,confirm:true})).log)});
setInterval(()=>{if(stat.connected&&!$('tf').hidden)safe('tfmout',tfChart)},3000);
Q('[role=tab]').forEach(t=>{if(t.dataset.p=='tf')t.addEventListener('click',()=>safe('tfout',tfList))});
if(ls.get('tab','run')=='tf')safe('tfout',tfList);
})();
"""


def inject(page):
    """Add the tab button, panel and script to vr_ui.PAGE at their anchors (fail loudly if the page changed)."""
    for anchor in ('</nav>', '<div class="panel" id="sys" hidden>', '// --- crash notifier'):
        assert page.count(anchor) >= 1, f"vr_tf.inject: anchor {anchor!r} missing"
    page = page.replace("</nav>", NAV + "</nav>", 1)
    page = page.replace('<div class="panel" id="sys" hidden>', PANEL + '<div class="panel" id="sys" hidden>', 1)
    return page.replace("// --- crash notifier", JS + "// --- crash notifier", 1)


# ------------------------------------------------------------- selftest ----
def ui_selftest(req, ok, ui):
    """Called from vr_ui.selftest with its req()/ok() helpers and a connected UI (FakeVita behind it)."""
    import vr_ui
    assert 'data-p="tf"' in req("/")[1].decode() and 'id="tfchart"' in req("/")[1].decode()
    ui.tf.ftp_factory = vr_sync.FakeFtp
    vr_sync.FakeFtp.files, vr_sync.FakeFtp.mt = {}, {}
    tf = lambda area, **k: ok("/tf", dict(area=area, **k))
    code = lambda area, **k: req("/tf", dict(area=area, **k))[0]
    # tests: list, confirm, only examples, run + report link + report served with its own CSP
    assert "smoke.json" in tf("tests", op="list")["tests"]
    assert code("tests", op="run", name="smoke.json") == 400 and code("tests", op="run", name="../x.json", confirm=True) == 400
    assert code("tests", op="run", name="nope.json", confirm=True) == 400
    st = tf("tests", op="run", name="smoke.json", confirm=True)["state"]
    for _ in range(100):
        st = tf("tests", op="status")["state"]
        if st["status"] == "done":
            break
        time.sleep(0.1)
    assert st["status"] == "done" and st["ok"] is True and st["report"].endswith("/report.html"), st
    c, body, hd = req(st["report"])
    assert c == 200 and b"smoke" in body and "default-src 'none'" in hd["Content-Security-Policy"]
    assert req("/report/../x/report.html")[0] == 404 and req(st["report"].rsplit("/", 1)[0] + "/secret.txt")[0] == 404
    assert req("/report/%2e%2e/report.html")[0] == 404
    # monitor: start, tail gets CSV rows, stop
    assert code("monitor", op="start", secs=1) == 400
    assert tf("monitor", op="start", secs=10, interval=2)["running"]
    for _ in range(100):
        j = tf("monitor", op="tail", n=5)
        if j["rows"]:
            break
        time.sleep(0.1)
    assert j["rows"] and j["rows"][0]["batt_pct"] == "80" and "fps" in j["cols"], j
    tf("monitor", op="stop")
    # files: savedata backup/restore (browsing moved to the Files tab: old ops are gone)
    F = vr_sync.FakeFtp
    F.files["/ux0:/user/00/savedata/ABCD12345/slot0"] = b"save1"
    for old in ("list", "cat", "rm"):
        assert code("files", op=old, path="ux0:data", confirm=True) == 400
    assert "1 files" in tf("files", op="backup", tid="ABCD12345")["log"]
    arc = tf("files", op="backups", tid="ABCD12345")["archives"][0]
    assert arc.startswith("ABCD12345-") and code("files", op="backup", tid="abc") in (400, 502)
    assert code("files", op="restore", tid="ABCD12345", archive=arc) == 400            # no confirm
    assert code("files", op="restore", tid="ABCD12345", archive="../../x.tar.gz", confirm=True) == 400
    F.files["/ux0:/user/00/savedata/ABCD12345/slot0"] = b"CHANGED"
    assert code("files", op="restore", tid="ABCD12345", archive=arc, confirm=True) == 502   # FakeVita: ABCD12345 is "running"
    assert F.files["/ux0:/user/00/savedata/ABCD12345/slot0"] == b"CHANGED"
    assert code("nope") == 400
    F.files["/ux0:/user/00/savedata/PCSE00001/slot0"] = b"s1"
    tf("files", op="backup", tid="PCSE00001")
    arc = tf("files", op="backups", tid="PCSE00001")["archives"][0]
    F.files["/ux0:/user/00/savedata/PCSE00001/slot0"] = b"CHANGED"
    time.sleep(1.1)
    assert "restored" in tf("files", op="restore", tid="PCSE00001", archive=arc, confirm=True)["log"]
    assert F.files["/ux0:/user/00/savedata/PCSE00001/slot0"] == b"s1"


import time  # noqa: E402  (used by ui_selftest)
