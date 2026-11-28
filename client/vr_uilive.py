#!/usr/bin/env python3
"""Web UI additions (same style as vr_uix): POST /live, PAGE = inject(PAGE).

  Crashes tab    crash history table (counts, first/last seen, last frames) and symbolized summaries. The symbols
                 directory comes ONLY from `ui --symbols-dir DIR` / $VITA_SYMBOLS, never from the browser. The summary
                 comes from the Vita over the existing connection (`crash <dump>`); the heuristic backtrace needs the
                 raw dump over the plugin FTP, which turns FTP on for a moment, so it needs confirm.
  Logs tab       "stream" checkbox: polls the log server side and appends only new lines (vr_follow.Follower) to the
                 existing filter / level / pause / download view; optional alert regex (toast + beep).
"""
import os, re, sys, threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vita_remote as vr
import vr_crash, vr_follow, vr_tools

DUMP = re.compile(r"psp2core-[\w.-]{1,80}\.psp2dmp", re.A)
TID = re.compile(r"[A-Z0-9]{9}")


class Live:
    ftp_factory = None                                   # tests inject a fake dump source

    def __init__(self):
        self.fol, self.lock = {}, threading.Lock()

    def handle(self, ui, d):
        fn = {"crash_history": self.crash_history, "crash_sym": self.crash_sym, "log_follow": self.log_follow}.get(d.get("op"))
        if not fn:
            raise PermissionError("unknown op")
        return fn(ui, d)

    def _rows(self):
        return {"rows": vr_crash.History().rows(50), "symbols": bool(vr_crash.symbols_path())}

    def crash_history(self, ui, d):
        return self._rows()

    def crash_sym(self, ui, d):
        name = d.get("name")
        if not isinstance(name, str) or not DUMP.fullmatch(name):
            raise PermissionError("name: psp2core-*.psp2dmp as listed by `crashes`")
        stack = d.get("stack") is True
        if stack and d.get("confirm") is not True:
            raise PermissionError("needs confirm")
        s = ui.need()
        r = s.cmd("crash " + name)
        if r[0].startswith("err"):
            raise vr.RemoteError(r[0])
        summary, dump, notes = r[1] if r[1] is not None else r[0] + "\n", None, []
        if stack:
            try:
                with (self.ftp_factory or vr_tools.VitaFtp)(lambda l: s.cmd(l)[0], s.ip, ui.token) as f:
                    dump = vr_crash.Dump(f.get("/ux0:/data/" + name))
            except Exception as e:
                notes.append(f"backtrace skipped: could not fetch/parse the dump ({e})")
        text, info, _, more = vr_crash.report(summary, dump, None, stack=stack)
        info["name"] = info.get("name") or name
        t = vr_crash.TIDRE.search(name)
        info["tid"] = info.get("tid") or (t.group(1) if t else None)
        entry, new = vr_crash.History().add(info)
        return dict(self._rows(), text=text + "".join(f"symbols: {n}\n" for n in more + notes), entry=entry, new=new)

    def log_follow(self, ui, d):
        src, tid = d.get("src"), str(d.get("tid") or "")
        n = d.get("n", 200)
        if src not in ("app", "sys") or (src == "app" and not TID.fullmatch(tid)) or isinstance(n, bool) or not isinstance(n, int):
            raise PermissionError("src app (+ tid) | sys; n integer")
        n = max(1, min(500, n))
        s = ui.need()
        with self.lock:
            key = (src, tid)
            if d.get("reset") is True or key not in self.fol:
                self.fol = {key: vr_follow.Follower()}
            fol = self.fol[key]
            r = s.cmd(f"applog {tid} {n}" if src == "app" else f"log {n}")
            if r[0].startswith("err"):
                raise vr.RemoteError(r[0])
            lines = (r[1] or "").splitlines()
            return {"lines": fol.feed(lines[1:] if src == "app" else lines)}


OLD_CRASH = "const crash=n=>safe('crout',async()=>showText('crout',await run(n?'crash '+n:'crash')));"
NEW_CRASH = r"""function chDraw(rows,sym){const tb=$('chb');tb.replaceChildren();(rows||[]).forEach(e=>{const tr=el('tr'),f=el('td');
 (e.frames||[]).slice(0,6).forEach(x=>f.append(el('div',x,'mono')));
 tr.append(el('td',e.count+'x'),el('td',e.sig,'mono'),el('td',e.tid||''),el('td',e.first+' to '+e.last),f);tb.append(tr)});
 $('chs').textContent=sym?'Symbols configured on the server.':'No symbols: start the UI with --symbols-dir DIR (or set VITA_SYMBOLS) to get function names.'}
async function chLoad(){const j=await post('/live',{op:'crash_history'});chDraw(j.rows,j.symbols)}
const crash=(n,stack)=>safe('crout',async()=>{if(!n){const j=await run('crashes');n=((j.text||'').match(/psp2core-\S+/)||[])[0];if(!n)throw new Error('no crash dumps')}
 const j=await post('/live',{op:'crash_sym',name:n,stack:!!stack,confirm:!!stack});out('crout',j.text);chDraw(j.rows,j.symbols)});"""
CRASH_HINT = '<p class="hint">Summary is parsed on the Vita; pc=0 means a call through NULL. Full parse: <code>tools/parse-crash.py</code>.</p></div></div>'
CRASH_CARD = (CRASH_HINT[:-len("</div>")] +
              '<div class="card"><h2>Crash history</h2><div class="row"><button id="chr" type="button">Refresh</button>'
              '<button id="chbt" type="button">Backtrace of newest...</button><span id="chs" class="hint"></span></div>'
              '<table><thead><tr><th>Seen</th><th>Signature</th><th>Title</th><th>First to last</th><th>Last frames</th></tr></thead>'
              '<tbody id="chb" data-empty="No crashes recorded yet (Summary / Summarize records them)"></tbody></table>'
              '<p class="hint">Signature = module+offset of the pc. Summary / Summarize symbolize and record the dump (once per dump). '
              'Backtrace is a heuristic (frame-pointer chain or stack scan) and fetches the dump over the plugin FTP. '
              'CLI: <code>crash --symbols DIR</code>, <code>crash-history</code>.</p></div></div>')
LOGROW = ('<div class="row"><label class="ck"><input type="checkbox" id="lgs">stream (append new lines only)</label>'
          '<label>Alert on regex<input id="lga" placeholder="ERROR|crash" size="14"></label><span id="lgsn" class="hint"></span></div>')
LOGANCHOR = '<label class="ck"><input type="checkbox" id="logauto">auto (2 s)</label></form>'
JS = r"""
(function(){
// ---- crash history
$('chr').onclick=()=>safe('crout',chLoad);
$('chbt').onclick=()=>{if(confirm('Fetch the newest dump over the plugin FTP (turns FTP on for a moment) for a heuristic backtrace?'))crash(undefined,true)};
Q('[role=tab]').forEach(t=>{if(t.dataset.p=='crash')t.addEventListener('click',()=>safe('crout',chLoad))});
// ---- log streaming: server-side dedupe, only new lines come back; the existing filter/level/pause view renders them
const S={on:false,buf:[],t:null,busy:false,key:''};
function beep(){try{const a=new (window.AudioContext||window.webkitAudioContext)(),o=a.createOscillator();o.connect(a.destination);o.frequency.value=880;o.start();setTimeout(()=>{o.stop();a.close()},150)}catch(e){}}
async function lgPull(){if(S.busy||!S.on||!stat.connected||$('logs').hidden)return;S.busy=true;try{
 const src=$('logsrc').value,tid=$('logtid').value.trim(),n=Math.max(1,Math.min(500,+$('logn').value||200));
 if(src=='app'&&!tid){out('logout','Enter a title ID',true);return}
 const key=src+':'+tid,j=await post('/live',{op:'log_follow',src:src,tid:tid,n:n,reset:S.key!=key});
 if(S.key!=key){S.buf=[];S.key=key}
 if(j.lines.length){S.buf=S.buf.concat(j.lines).slice(-5000);out('logout',S.buf.join('\n'));
  let rx=null;try{rx=$('lga').value?new RegExp($('lga').value):null}catch(e){}
  const hit=rx?j.lines.find(l=>rx.test(l)):null;if(hit){toast('Log alert: '+hit.slice(0,80),'bad');beep()}}
 $('lgsn').textContent=S.buf.length+' lines buffered'}catch(e){out('logout','Error: '+e.message,true)}finally{S.busy=false}}
$('lgs').onchange=()=>{S.on=$('lgs').checked;clearInterval(S.t);if(S.on){$('logauto').checked=false;S.key='';S.buf=[];lgPull();S.t=setInterval(lgPull,1000)}};
})();
"""


def inject(page):
    """Apply the edits (fail loudly if vr_ui.PAGE changed). Call it before the other injectors."""
    for old, new in ((OLD_CRASH, NEW_CRASH), (CRASH_HINT, CRASH_CARD), (LOGANCHOR, LOGANCHOR + LOGROW)):
        assert page.count(old) == 1, f"vr_uilive.inject: anchor {old[:50]!r} missing"
        page = page.replace(old, new, 1)
    a = "// --- crash notifier"
    assert page.count(a) >= 1, "vr_uilive.inject: crash notifier anchor missing"
    return page.replace(a, JS + a, 1)


def ui_selftest(req, ok, ui):
    """Called from vr_ui.selftest with its req()/ok() helpers and a connected UI (FakeVita behind it)."""
    import gzip
    page = req("/")[1].decode()
    for marker in ('id="lgs"', 'id="lga"', 'id="chb"', 'id="chbt"', "async function chLoad", "const crash=(n,stack)"):
        assert marker in page, marker
    assert "run(n?'crash '+n" not in page and page.count('id="logout"') == 1
    lv = lambda **k: ok("/live", k)
    code = lambda **k: req("/live", k)[0]
    assert code(op="nope") == 400
    h0 = lv(op="crash_history")
    assert h0["symbols"] == bool(vr_crash.symbols_path())
    c0 = {r["sig"]: r["count"] for r in h0["rows"]}.get("unresolved:?", 0)
    # summary + record: the same dump is counted once
    n1 = "psp2core-2026-12-01-09-00-00-ABCD12345.psp2dmp"
    j = lv(op="crash_sym", name=n1)
    assert j["new"] and j["entry"]["count"] == c0 + 1 and j["entry"]["tid"] == "ABCD12345" and "pc=" in j["text"], j
    j = lv(op="crash_sym", name=n1)
    assert not j["new"] and j["entry"]["count"] == c0 + 1, j
    for bad in ("../x", "psp2core-1/../../etc", "psp2core-1", 5, None):
        assert code(op="crash_sym", name=bad) == 400, bad
    assert code(op="crash_sym", name=n1, stack=True) == 400 and code(op="crash_sym", name=n1, stack=True, confirm="yes") == 400
    # heuristic backtrace from a synthetic raw dump served by an injected FTP (no network)

    class DumpFtp:
        def __init__(self, *a):
            pass
        __enter__ = lambda self: self
        __exit__ = lambda self, *e: None
        get = lambda self, p: gzip.compress(vr_crash._build_core())
    ui.lv.ftp_factory = DumpFtp
    try:
        j = lv(op="crash_sym", name="psp2core-2026-12-01-11-00-00-ABCD12345.psp2dmp", stack=True, confirm=True)
    finally:
        ui.lv.ftp_factory = None
    assert "backtrace (HEURISTIC" in j["text"] and "[fp-chain]" in j["text"] and j["entry"]["sig"] == "game_main+0x1010", j
    assert {"unresolved:?", "game_main+0x1010"} <= {r["sig"] for r in j["rows"]}
    # log streaming: only new lines come back
    a = lv(op="log_follow", src="sys", n=50, reset=True)
    assert a["lines"] == ["[1.000 K] kernel line", "[2.000 U] user line"], a
    assert lv(op="log_follow", src="sys", n=50)["lines"] == []
    assert lv(op="log_follow", src="sys", n=50, reset=True)["lines"] == a["lines"]
    assert lv(op="log_follow", src="app", tid="ABCD12345", n=50)["lines"] == ["hello from app"]
    assert lv(op="log_follow", src="app", tid="ABCD12345", n=50)["lines"] == []
    for bad in ({"src": "x"}, {"src": "app", "tid": "abc"}, {"src": "app"}, {"src": "sys", "n": "9"}, {"src": "sys", "n": True}):
        assert code(op="log_follow", **bad) == 400, bad


if __name__ == "__main__":
    print(__doc__)
