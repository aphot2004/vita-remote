#!/usr/bin/env python3
"""Web UI developer views (same style as vr_uix/vr_uilive): POST /dev, PAGE = inject(PAGE).

  Perf tab        live frame-time graph + CPU / temperature / battery sparklines, fed by every `fps` / `perf`
                  reply the page already gets (no extra polling); thread table with sort, filter, CPU % from run_ms deltas
  Install & run   app launcher grid from `apps` (filter, launch, log, kill the app on screen, uninstall with confirm)
  Dashboard       session notes (kept in this browser) with Markdown export, and a bug report = `bundle` zip
                  (+ notes.txt) over a second, short-lived connection. The bundle switches the plugin FTP on for a
                  moment (restored afterwards), so it needs confirm. Served by the existing GET /report/<run>/bug-bundle.zip.
"""
import os, re, sys, threading, time, zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vita_remote as vr
import vr_tools


class Dev:
    ftp_factory = None                                  # tests inject a fake FTP

    def __init__(self, reports_dir):
        self.reports, self.state, self.lock = reports_dir, None, threading.Lock()

    def handle(self, ui, d):
        op = d.get("op")
        if op == "report_status":
            return {"state": self.state}
        if op != "report":
            raise PermissionError("op report|report_status")
        notes = d.get("notes", "")
        if not isinstance(notes, str) or len(notes) > 8000:
            raise PermissionError("notes: text, max 8000 chars")
        if d.get("confirm") is not True:
            raise PermissionError("needs confirm")
        s = ui.need()
        with self.lock:
            if self.state and self.state["status"] == "running":
                raise vr.RemoteError("a report is already running")
            run = time.strftime("%Y%m%d-%H%M%S-report")
            st = self.state = {"status": "running", "log": [], "file": None}
        threading.Thread(target=self._bundle, args=(s.ip, ui.token, ui.vita_port, run, notes, st), daemon=True).start()
        return {"state": st}

    def _bundle(self, ip, token, port, run, notes, st):
        try:
            d = os.path.join(self.reports, run)
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, "bug-bundle.zip")
            c = vr.Client(ip, token, port=port, timeout=30)      # one extra connection, closed right after (plugin max 3)
            try:
                vr_tools.bundle(c, [p], out=lambda *a, **k: st["log"].append(" ".join(map(str, a))), ftp_factory=self.ftp_factory)
            finally:
                c.close()
            if notes.strip():
                with zipfile.ZipFile(p, "a", zipfile.ZIP_DEFLATED) as z:
                    z.writestr("notes.txt", vr_tools.redact(notes.encode("utf-8"), token))
            st.update(status="done", file=f"/report/{run}/bug-bundle.zip")
        except Exception as e:
            st["log"].append(f"error: {e or type(e).__name__}")
            st["status"] = "error"


# ------------------------------------------------------------------ page ----
# Pure reply parsers (tested with node in js_selftest). Real fw 3.65 reply shapes are in the selftest below.
LIB = r"""
function kvParse(r){const o={};String(r||'').split(/\s+/).slice(1).forEach(t=>{const i=t.indexOf('=');if(i>0)o[t.slice(0,i)]=t.slice(i+1)});return o}
function fpsParse(r){r=String(r||'');if(!/^fps \d/.test(r))return null;const k=kvParse(r),n=x=>x==null||isNaN(+x)?null:+x;
 return{fps:parseFloat(r.split(' ')[1]),avg:n(k.avg),worst:n(k.worst),hitches:+k.hitches||0,title:k.title||''}}
function perfParse(r){r=String(r||'');if(!/^perf /.test(r))return null;const k=kvParse(r),c=(k.cpu_load||'').split('/').filter(v=>v!=='').map(Number).filter(v=>v>=0);
 const n=(x,lo)=>x==null||isNaN(+x)||+x<lo?null:+x;
 return{cpu:c.length?Math.round(c.reduce((a,b)=>a+b,0)/c.length*10)/10:null,cpuMax:c.length?Math.max(...c):null,temp:n(k.temp_c,-40),batt:n(k.batt_pct,0)}}
function thrParse(t){const L=String(t||'').split('\n'),rows=[];
 L.slice(1).forEach(l=>{const a=l.trim().split(/\s+/);if(a.length<10||!/^0x[0-9a-f]+$/i.test(a[0]))return;
  rows.push({uid:a[0],prio:+a[1],cpu:+a[2],aff:a[3],state:a[4],run_ms:+a[5],preempt:+a[6],stack_sz:parseInt(a[8],16),name:a.slice(9).join(' ')})});
 return{hdr:/^threads /.test(L[0]||'')?L[0]:'',rows}}
function thrLoad(prev,cur,dtMs){if(!prev||!(dtMs>0))return;const m={};prev.forEach(r=>m[r.uid]=r.run_ms);
 cur.forEach(r=>{if(m[r.uid]!=null&&r.run_ms>=m[r.uid])r.load=Math.round((r.run_ms-m[r.uid])/dtMs*1000)/10})}
function appsParse(t){return String(t||'').split('\n').map(l=>l.trim()).map(l=>{const m=/^([A-Z0-9]{9})(?:\s+(.*))?$/.exec(l);if(!m)return null;
 let name=(m[2]||'').trim(),run=false;const r=/\s*\[?running\]?$/.exec(name);if(r&&r.index>0){run=true;name=name.slice(0,r.index)}
 return{tid:m[1],name:name||m[1],running:run}}).filter(Boolean)}
"""

LIVEUI = ('<div class="card"><h2>Live metrics</h2><div class="row"><span class="hint">Fed by Measure / live fps and perf replies above and below; tick <b>live (1 s)</b> to stream.</span>'
          '<span class="sp"></span><button type="button" class="g" id="lvclr">Clear</button></div>'
          '<div class="lvhead"><span>Frame time (ms)</span><span id="lvft" class="mono"></span></div>'
          '<canvas id="lvg" width="600" height="120" class="lvc" aria-label="Frame time graph: avg (accent) and worst (warn) per sample, guides at 16.7 and 33.3 ms"></canvas>'
          '<div class="sparks"><div><div class="lvhead"><span>CPU busy % (avg of cores)</span><b id="lvcpu" class="mono">--</b></div><canvas id="lvs0" width="200" height="40" class="lvc"></canvas></div>'
          '<div><div class="lvhead"><span>Battery &deg;C</span><b id="lvtmp" class="mono">--</b></div><canvas id="lvs1" width="200" height="40" class="lvc"></canvas></div>'
          '<div><div class="lvhead"><span>Battery %</span><b id="lvbat" class="mono">--</b></div><canvas id="lvs2" width="200" height="40" class="lvc"></canvas></div></div></div>')
THRUI = ('<div class="card"><h2>Threads</h2><div class="row"><button id="thr" type="button">List app threads</button>'
         '<label class="ck"><input type="checkbox" id="thauto">auto (2 s)</label><label>Filter<input id="thq" placeholder="name or state" size="14"></label>'
         '<span id="thh" class="hint mono"></span></div><div class="tscroll"><table class="tsort"><thead><tr>'
         '<th><button type="button" data-k="name">Name</button></th><th><button type="button" data-k="prio">Prio</button></th>'
         '<th><button type="button" data-k="cpu">Core</button></th><th><button type="button" data-k="state">State</button></th>'
         '<th><button type="button" data-k="load">CPU %</button></th><th><button type="button" data-k="run_ms">Run ms</button></th>'
         '<th><button type="button" data-k="preempt">Preempt</button></th><th><button type="button" data-k="stack_sz">Stack</button></th>'
         '</tr></thead><tbody id="thb" data-empty="Press List app threads"></tbody></table></div><pre id="thout"></pre>'
         '<p class="hint">Threads of the app on screen. CPU % = run_ms growth between two refreshes (needs a second refresh). Core -1 = any.</p></div>')
THROLD = ('<div class="card"><h2>Threads</h2><div class="row"><button id="thr" type="button">List app threads</button><span id="thh" class="hint mono"></span></div>\n'
          ' <table><thead><tr><th>Name</th><th>Prio</th><th>CPU</th><th>State</th><th>Run ms</th><th>Stack</th></tr></thead><tbody id="thb" data-empty="Press List app threads"></tbody></table><pre id="thout"></pre></div>')
APPOLD = '<table><tbody id="appsb" data-empty="Press Refresh to list installed apps"></tbody></table>'
APPUI = ('<label style="margin-left:8px">Filter<input id="appq" placeholder="name or title ID" size="16"></label>'
         '<div id="appsb" class="appgrid" data-empty="Press Refresh to list installed apps"></div>')
NOTEUI = ('<div class="card"><h2>Session notes &amp; report</h2><textarea id="notes" rows="5" placeholder="What you tried, what you saw, build id..." aria-label="Session notes"></textarea>'
          '<div class="row" style="margin-top:8px"><button type="button" id="ntexp">Export notes (.md)</button><button type="button" class="p" id="ntrep">Report...</button>'
          '<a id="ntlink" class="abtn" hidden download>Download bundle</a><span id="ntst" class="hint"></span></div><pre id="ntout"></pre>'
          '<p class="hint">Notes stay in this browser. Export = notes + device status + recent commands + live metric summary. '
          'Report = <code>bundle</code> zip (info, perf, fps, threads, logs, crash summary + newest dump, screenshot, config; token scrubbed) '
          'with your notes as <code>notes.txt</code>. It turns the plugin FTP on for a moment (restored afterwards).</p></div>')
CSS = ('.lvc{display:block;width:100%;background:var(--code);border:1px solid var(--bd);border-radius:6px}#lvg{height:120px;margin-top:4px}.sparks canvas{height:40px}'
       '.lvhead{display:flex;justify-content:space-between;gap:8px;margin-top:10px;font-size:12px;color:var(--mute)}.lvhead b{color:var(--fg)}'
       '.sparks{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:4px 12px}'
       '.tscroll{overflow-x:auto}.tsort th button{all:unset;cursor:pointer;white-space:nowrap}.tsort th button:focus-visible{outline:2px solid var(--acc)}'
       '.tsort th[aria-sort=ascending] button::after{content:" \\25B2"}.tsort th[aria-sort=descending] button::after{content:" \\25BC"}.tsort td:last-child{text-align:left}'
       '.appgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px;margin-top:10px}'
       '.app{display:flex;flex-direction:column;gap:6px;padding:10px;border:1px solid var(--bd);border-radius:10px;background:var(--surf2);min-width:0}'
       '.app.on{border-color:var(--good)}.app .ic{width:36px;height:36px;border-radius:9px;display:grid;place-items:center;font-weight:700;color:#fff}'
       '.app .nm{font-weight:600;overflow-wrap:anywhere;line-height:1.25}.app .tid{font:11.5px var(--mono);color:var(--mute)}'
       '.app .bt{display:flex;flex-wrap:wrap;gap:4px;margin-top:auto}.app .bt button{min-height:28px;padding:2px 8px;font-size:12px}'
       'textarea{font:13px/1.45 var(--mono);width:100%;padding:8px 10px;border:1px solid var(--bd2);border-radius:7px;background:var(--surf2);color:var(--fg);resize:vertical}'
       'mark{background:color-mix(in srgb,var(--warn) 40%,transparent);color:inherit;border-radius:2px}'
       '@media (max-width:640px){.app .bt button{min-height:36px}}')

JS = r"""
(function(){
document.head.append(el('style',""" + repr(CSS) + r"""));
// ---- live metrics: every fps/perf reply that goes through run() feeds the graphs (no extra commands)
const LV={ft:[],cpu:[],tmp:[],bat:[]},N=120;
const push=(a,v)=>{if(v==null||typeof v=='number'&&isNaN(v))return;a.push(v);if(a.length>N)a.shift()};
function cssv(n){return getComputedStyle(document.documentElement).getPropertyValue(n).trim()}
function plot(cv,series,lo,hi,guides){const x=cv.getContext('2d'),r=window.devicePixelRatio||1,W=cv.clientWidth||cv.width,H=cv.clientHeight||cv.height;
 if(cv.width!=Math.round(W*r)){cv.width=Math.round(W*r);cv.height=Math.round(H*r)}x.setTransform(r,0,0,r,0,0);x.clearRect(0,0,W,H);
 const y=v=>H-3-Math.max(0,Math.min(1,(v-lo)/((hi-lo)||1)))*(H-6);
 (guides||[]).forEach(([g,lab])=>{x.strokeStyle=cssv('--bd2');x.setLineDash([3,3]);x.lineWidth=1;x.beginPath();x.moveTo(0,y(g));x.lineTo(W,y(g));x.stroke();x.setLineDash([]);
  x.fillStyle=cssv('--mute');x.font='10px ui-monospace,monospace';x.fillText(lab,4,y(g)-3)});
 series.forEach(([a,col,lw])=>{if(a.length<1)return;x.strokeStyle=col;x.lineWidth=lw;x.beginPath();a.forEach((v,i)=>{const px=W-(a.length-1-i)*W/(N-1);i?x.lineTo(px,y(v)):x.moveTo(px,y(v))});x.stroke()})}
const rng=(a,pad,minSpan)=>{if(!a.length)return[0,1];let lo=Math.min(...a),hi=Math.max(...a);if(hi-lo<minSpan){const m=(hi+lo)/2;lo=m-minSpan/2;hi=m+minSpan/2}return[lo-pad,hi+pad]};
function lvDraw(){if($('perf').hidden)return;const fa=LV.ft.map(v=>v.avg),fw=LV.ft.map(v=>v.worst),top=Math.max(40,...fw.map(v=>Math.min(v,250)))*1.1;
 plot($('lvg'),[[fw,cssv('--warn'),1.2],[fa,cssv('--acc'),2]],0,top,[[16.7,'16.7 ms (60 fps)'],[33.3,'33.3 ms (30 fps)']]);
 const l=LV.ft[LV.ft.length-1];$('lvft').textContent=l?'avg '+l.avg+' · worst '+l.worst+' · hitches '+l.hitches+' · '+LV.ft.length+' samples':'';
 [[LV.cpu,'lvs0','lvcpu',[0,100],'%'],[LV.tmp,'lvs1','lvtmp',rng(LV.tmp,0.2,2),' °C'],[LV.bat,'lvs2','lvbat',rng(LV.bat,0.5,4),'%']].forEach(([a,c,t,[lo,hi],u])=>{
  plot($(c),[[a,cssv('--acc'),1.5]],lo,hi);$(t).textContent=a.length?a[a.length-1]+u:'--'})}
function lvFeed(r){const f=fpsParse(r);if(f&&f.avg!=null)push(LV.ft,f);const p=perfParse(r);if(p){push(LV.cpu,p.cpu);push(LV.tmp,p.temp);push(LV.bat,p.batt)}if(f||p)lvDraw()}
const _run=run;run=async function(c,ask){const j=await _run(c,ask);try{lvFeed(j.reply)}catch(e){}return j};
$('lvclr').onclick=()=>{LV.ft=[];LV.cpu=[];LV.tmp=[];LV.bat=[];lvDraw()};
Q('[role=tab]').forEach(t=>{if(t.dataset.p=='perf')t.addEventListener('click',()=>setTimeout(lvDraw,0))});new ResizeObserver(lvDraw).observe($('lvg'));
matchMedia('(prefers-color-scheme:light)').addEventListener('change',lvDraw);$('themeb').addEventListener('click',()=>setTimeout(lvDraw,0));
// ---- threads: sort / filter / CPU % from run_ms deltas
const TH={rows:[],prev:null,t:0,k:'run_ms',dir:-1,busy:false};
function thDraw(){const q=$('thq').value.trim().toLowerCase(),tb=$('thb');tb.replaceChildren();
 Q('.tsort th').forEach(th=>{const b=th.firstChild;th.setAttribute('aria-sort',b.dataset.k==TH.k?(TH.dir>0?'ascending':'descending'):'none')});
 TH.rows.filter(r=>!q||r.name.toLowerCase().includes(q)||r.state.toLowerCase().includes(q)).sort((a,b)=>{const x=a[TH.k],y=b[TH.k];
  return(x==null?-1e9:x)<(y==null?-1e9:y)?-TH.dir:(x==null?-1e9:x)>(y==null?-1e9:y)?TH.dir:0}).forEach(r=>{const tr=el('tr');
  tr.append(el('td',r.name,'mono'),el('td',r.prio),el('td',r.cpu),el('td',r.state,r.state=='run'||r.state=='ready'?'good':''),el('td',r.load==null?'-':r.load),
   el('td',r.run_ms),el('td',r.preempt),el('td',fmtB(r.stack_sz)));tb.append(tr)});
 if(TH.rows.length&&!tb.children.length)tb.dataset.empty='No thread matches the filter'}
async function thLoad(){if(TH.busy)return;TH.busy=true;try{const j=await run('threads'),p=thrParse(j.text||'');$('thh').textContent=p.hdr;out('thout','');
 const now=performance.now();thrLoad(TH.prev,p.rows,now-TH.t);TH.prev=p.rows;TH.t=now;TH.rows=p.rows;$('thb').dataset.empty='Press List app threads';thDraw();
 if(!p.rows.length)out('thout',j.text||j.reply,j.reply.startsWith('err'))}catch(e){out('thout','Error: '+e.message,true)}finally{TH.busy=false}}
$('thr').onclick=thLoad;$('thq').oninput=thDraw;
Q('.tsort th button').forEach(b=>b.onclick=()=>{if(TH.k==b.dataset.k)TH.dir=-TH.dir;else{TH.k=b.dataset.k;TH.dir=b.dataset.k=='name'||b.dataset.k=='state'?1:-1}thDraw()});
setInterval(()=>{if(stat.connected&&!document.hidden&&$('thauto').checked&&!$('perf').hidden)thLoad()},2000);
// ---- app launcher grid
let APPS=[];
function onScreen(){const kv=kvParse(stat.info||'');return[kv.fb0_title,kv.fb1_title].filter(t=>/^[A-Z0-9]{9}$/.test(t||''))}
function hue(s){let h=0;for(const c of s)h=(h*31+c.charCodeAt(0))%360;return h}
function appsDraw(){const g=$('appsb'),q=$('appq').value.trim().toLowerCase(),fg=onScreen();g.replaceChildren();
 g.dataset.empty=APPS.length?'No app matches the filter':'No installed apps reported';
 APPS.filter(a=>!q||a.name.toLowerCase().includes(q)||a.tid.toLowerCase().includes(q)).forEach(a=>{const on=a.running||fg.includes(a.tid),c=el('div',null,'app'+(on?' on':''));
  const ic=el('div',(a.name.match(/[A-Za-z0-9]/g)||['?']).slice(0,2).join('').toUpperCase(),'ic');ic.style.background='hsl('+hue(a.tid)+' 45% 42%)';ic.setAttribute('aria-hidden','true');
  const b=el('div',null,'bt');b.append(btn('Launch',()=>launch(a.tid).catch(()=>{}),'p'),btn('Log',()=>follow(a.tid)));
  if(on)b.append(btn('Kill',()=>send('killapp')));
  if(!a.tid.startsWith('NPXS'))b.append(btn('Uninstall',()=>safe('unout',()=>job('uninstall '+a.tid,'uninstall status','unout','Uninstall '+a.name+' ('+a.tid+')? The app is deleted (save data stays). This cannot be undone.').then(apps)),'d'));
  c.append(ic,el('div',a.name,'nm'),el('div',a.tid+(on?' · on screen':''),'tid'),b);g.append(c)})}
apps=async function(){const j=await run('apps');APPS=appsParse(j.text);appsDraw()};
$('appq').oninput=appsDraw;
// ---- session notes + report (bundle)
$('notes').value=ls.get('notes','');$('notes').oninput=()=>ls.set('notes',$('notes').value);
function dl(name,text){const a=document.createElement('a'),u=URL.createObjectURL(new Blob([text],{type:'text/markdown'}));a.href=u;a.download=name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(u),2000)}
const stats=a=>a.length?'min '+Math.min(...a)+' / max '+Math.max(...a)+' / last '+a[a.length-1]:'n/a';
$('ntexp').onclick=()=>{let h=[];try{h=JSON.parse(ls.get('vrhist','[]'))}catch(e){}const ts=new Date().toISOString();
 dl('vita-notes-'+ts.replace(/[:.]/g,'-').slice(0,19)+'.md','# Vita session notes\n\n'+ts+'\n\n## Notes\n\n'+($('notes').value||'(none)')+'\n\n## Device\n\n```\n'+(stat.info||'not connected')+
  '\n```\n\n## Live metrics ('+LV.ft.length+' fps samples)\n\n- frame avg ms: '+stats(LV.ft.map(v=>v.avg))+'\n- frame worst ms: '+stats(LV.ft.map(v=>v.worst))+'\n- CPU %: '+stats(LV.cpu)+
  '\n- battery C: '+stats(LV.tmp)+'\n- battery %: '+stats(LV.bat)+'\n\n## Recent commands\n\n```\n'+h.slice(-60).map(x=>x[0]+'  '+x[1]+(x[2]?'  [ERR]':'')).join('\n')+'\n```\n')};
function ntState(s){if(!s)return;out('ntout',(s.log||[]).join('\n'),s.status=='error');$('ntst').textContent=s.status=='running'?'collecting… (10-30 s)':s.status;
 $('ntrep').disabled=s.status=='running';const a=$('ntlink');a.hidden=!s.file;if(s.file)a.href=s.file;
 if(s.status=='running')setTimeout(()=>post('/dev',{op:'report_status'}).then(j=>ntState(j.state)).catch(()=>{}),1000);else if(s.status=='done')toast('Bug report ready','ok')}
$('ntrep').onclick=()=>safe('ntout',async()=>{if(!confirm('Collect a bug-report bundle from the Vita? Read-only, but it turns the plugin FTP on for a moment (restored afterwards). Your notes are added as notes.txt.'))return;
 ntState((await post('/dev',{op:'report',notes:$('notes').value,confirm:true})).state)});
post('/dev',{op:'report_status'}).then(j=>{if(j.state&&j.state.status!='running')ntState(Object.assign({},j.state,{status:j.state.status=='done'?'last report':j.state.status}))}).catch(()=>{});
})();
"""

RUNP = '</div>\n\n<div class="panel" id="run">'          # end of the Dashboard panel: notes card goes last in it
_EDITS = ((THROLD, THRUI), (APPOLD, APPUI), ('<div class="card"><h2>Frame rate &amp; load</h2>', LIVEUI + '<div class="card"><h2>Frame rate &amp; load</h2>'),
          (RUNP, NOTEUI + RUNP), ('// --- crash notifier', LIB + JS + '// --- crash notifier'))


def inject(page):
    """Apply the edits (fail loudly if vr_ui.PAGE changed)."""
    for old, new in _EDITS:
        assert page.count(old) == 1, f"vr_uidev.inject: anchor {old[:50]!r} missing"
        page = page.replace(old, new, 1)
    return page


# ---------------------------------------------------------------- selftest ----
def js_selftest():
    """Reply parsers against real fw 3.65 replies (node, skipped if missing)."""
    import subprocess, tempfile
    node = __import__("vr_paths").which("node")
    if not node:
        return "js parser checks skipped (no node)"
    test = LIB + r"""
const eq=(a,b)=>{if(JSON.stringify(a)!=JSON.stringify(b))throw new Error(JSON.stringify(a)+' != '+JSON.stringify(b))};
eq(fpsParse('fps 60.0 pid=0x11935 title=main window_ms=1000 flips=60 frame_ms avg=16.68 worst=24.46 hitches=0 repeated_vblanks=0 setfb=60 src=vblank'),
   {fps:60,avg:16.68,worst:24.46,hitches:0,title:'main'});
eq(fpsParse('err fps: no framebuffer'),null);eq(fpsParse('fps x'),null);
eq(perfParse('perf cpu_mhz=333 bus_mhz=222 gpu_mhz=111 xbar_mhz=111 cpu_load=0/0/0/36 gpu_load=n/a mem_user_free=-1 mem_cdram_free=0 batt_pct=45 charging=0 temp_c=29.83 volt_mv=3733 cycles=10'),
   {cpu:9,cpuMax:36,temp:29.83,batt:45});
eq(perfParse('perf cpu_load=-1/-1/-1/-1 batt_pct=-1'),{cpu:null,cpuMax:null,temp:null,batt:null});eq(perfParse('info x=1'),null);
const T='threads pid=0x11935 n=2 total=117\nuid        prio cpu aff  state    run_ms     preempt  stack      stack_sz name\n'+
 '0x00011b2b   76   3 0x00 wait          16749     5249 0x815d1000 0x006000 SceShellMain\n0x00011e65   64  -1 0x00 dormant           0        0 0x81701000 0x144000 mempool thread\n';
const p=thrParse(T);eq(p.hdr,'threads pid=0x11935 n=2 total=117');eq(p.rows.length,2);
eq(p.rows[0],{uid:'0x00011b2b',prio:76,cpu:3,aff:'0x00',state:'wait',run_ms:16749,preempt:5249,stack_sz:24576,name:'SceShellMain'});eq(p.rows[1].name,'mempool thread');
const q=thrParse(T.replace('16749','16949'));thrLoad(p.rows,q.rows,2000);eq(q.rows[0].load,10);eq(q.rows[1].load,0);eq(thrParse('err no app').rows,[]);
eq(appsParse('SKGD3PL0Y VitaDeploy\nPCSI00011 PlayStation®Mobile Runtime Package\nABCD12345 Test Game running\nbogus line\nNZZMBSPTB Nazi Zombies: Portable\n'),
   [{tid:'SKGD3PL0Y',name:'VitaDeploy',running:false},{tid:'PCSI00011',name:'PlayStation®Mobile Runtime Package',running:false},
    {tid:'ABCD12345',name:'Test Game',running:true},{tid:'NZZMBSPTB',name:'Nazi Zombies: Portable',running:false}]);
eq(appsParse(''),[]);eq(kvParse('info a=1 b=x=y c'),{a:'1',b:'x=y'});
"""
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "t.js")
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(test)
        r = subprocess.run([node, p], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
    return "uidev parsers (node)"


def ui_selftest(req, ok, ui):
    """Called from vr_ui.selftest with its req()/ok() helpers and a connected UI (FakeVita behind it)."""
    page = req("/")[1].decode()
    for marker in ('id="lvg"', 'id="lvs2"', 'id="thq"', 'id="thauto"', 'class="appgrid"', 'id="appq"', 'id="notes"', 'id="ntrep"',
                   "function appsParse", "apps=async function"):
        assert marker in page, marker
    assert page.count('id="thb"') == 1 and page.count('id="appsb"') == 1 and page.count('id="notes"') == 1
    dv = lambda **k: ok("/dev", k)
    code = lambda **k: req("/dev", k)[0]
    for b in ({"op": "nope"}, {"op": "report"}, {"op": "report", "confirm": "yes"}, {"op": "report", "confirm": True, "notes": 5},
              {"op": "report", "confirm": True, "notes": "x" * 8001}):
        assert code(**b) == 400, b
    tok = ui.token
    st = dv(op="report", confirm=True, notes="saw a hitch on menu open; token " + str(tok))["state"]
    for _ in range(200):
        st = dv(op="report_status")["state"]
        if st["status"] != "running":
            break
        time.sleep(0.1)
    assert st["status"] == "done" and st["file"].endswith("/bug-bundle.zip"), st
    c_, body, hd = req(st["file"])
    assert c_ == 200 and hd["Content-Type"] == "application/zip", c_
    import io
    z = zipfile.ZipFile(io.BytesIO(body))
    names = z.namelist()
    assert {"info.txt", "perf.txt", "notes.txt", "manifest.json"} <= set(names), names
    notes = z.read("notes.txt").decode()
    assert "saw a hitch" in notes and (not tok or tok not in notes), notes
    # dashboard split: facts without the gateway netping, then gwping on its own
    j = ok("/dash", {"op": "facts", "ping": False})
    assert j["latency"] is None and j["sysinfo"]
    assert "latency" in ok("/dash", {"op": "gwping"})
    assert ok("/cmd", {"cmd": "ping"})["rtt_ms"] >= 0
    return js_selftest()


if __name__ == "__main__":
    print(__doc__)
