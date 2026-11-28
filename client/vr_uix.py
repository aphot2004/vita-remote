#!/usr/bin/env python3
"""Web UI additions (stdlib + injected JS, same style as vr_extra/vr_tf): POST /uix, PAGE = inject(PAGE).

  watch toggle    Install & run card; the watched path comes ONLY from the `ui --watch-dir PATH` launch
                  argument, never from the browser (start needs confirm; one background deploy loop).
  find on screen  drag a region on the live frame -> template saved to <data>/refs/tpl/NAME.png; find / tap it
  gamepad         Gamepad API (standard mapping) -> btn / stick commands through the normal whitelisted /cmd
  screen tools    pixel inspector (x, y, RGB), grid + crosshair overlay, loupe, click-to-copy test-script step
"""
import collections, json, os, re, shutil, subprocess, sys, tempfile, threading, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vita_remote as vr
import vr_find, vr_screen, vr_watch

NAME = re.compile(r"[\w-]{1,40}", re.A)
TID = re.compile(r"[A-Z0-9]{9}")


def _int(v, lo, hi, what):
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ValueError(f"{what}: integer {lo}-{hi}")
    return v


def _region(v, min_wh=1):
    if not isinstance(v, (list, tuple)) or len(v) != 4:
        raise ValueError("region: [x, y, w, h]")
    x, y, w, h = (_int(n, 0, 480, "region") for n in v)
    if w < min_wh or h < min_wh or x + w > 480 or y + h > 272:
        raise ValueError("region outside the 480x272 screen")
    return x, y, w, h


class UIWatch:
    poll, debounce = 1.0, 1.5
    ftp_factory = None

    def __init__(self, path):
        self.path = path
        self.lines, self.lock, self.stop = collections.deque(maxlen=60), threading.Lock(), threading.Event()
        self.thread, self.last, self.n = None, None, 0

    def add(self, *a, **k):
        with self.lock:
            self.lines.append(" ".join(map(str, a)).replace("\a", "").rstrip())

    def event(self, status, msg):
        self.last, self.n = status, self.n + 1

    def status(self):
        with self.lock:
            lines = list(self.lines)
        return {"available": bool(self.path), "path": self.path, "running": bool(self.thread and self.thread.is_alive()),
                "last": self.last, "deploys": self.n, "lines": lines}

    def start(self, ui, d):
        if not self.path:
            raise PermissionError("watch disabled: start the UI with --watch-dir PATH")
        if d.get("confirm") is not True:
            raise PermissionError("needs confirm")
        if self.status()["running"]:
            return self.status()
        s = ui.need()
        tid = str(d.get("tid") or "")
        if tid and not TID.fullmatch(tid):
            raise PermissionError("title id: 9 chars A-Z0-9")
        secs = _int(d.get("secs", 10), 1, 120, "secs")
        rest = [self.path] + ([tid] if tid else []) + ["--secs", str(secs)] + ([] if d.get("launch", True) else ["--no-launch"])
        try:
            vr_watch.parse(rest)
        except vr_watch.WatchError as e:
            raise ValueError(str(e))
        ip, token, port = s.ip, ui.token, ui.vita_port
        connect = lambda: vr.Client(ip, token, port=port, timeout=30)
        c = connect()
        self.stop.clear()
        self.lines.clear()
        self.last, self.n = None, 0

        def go():
            try:
                vr_watch.watch(c, rest, self.add, connect=connect, ftp_factory=self.ftp_factory, stop=self.stop.is_set,
                               poll=self.poll, debounce=self.debounce, on_event=self.event, bell=lambda: None)
            except Exception as e:
                self.add(f"watch error: {e}")
            finally:
                c.close()
        self.thread = threading.Thread(target=go, daemon=True)
        self.thread.start()
        return self.status()

    def halt(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=2)
        return self.status()


class UIX:
    def __init__(self, data_dir, watch_path=None):
        self.tpl = os.path.join(data_dir or __import__("vr_paths").data_dir(), "refs", "tpl")
        self.watch = UIWatch(os.path.abspath(watch_path) if watch_path else None)

    def handle(self, ui, d):
        fn = {"watch_status": lambda ui, d: self.watch.status(), "watch_start": self.watch.start,
              "watch_stop": lambda ui, d: self.watch.halt(), "tpl_list": self.tpl_list, "tpl_save": self.tpl_save,
              "find": self.find}.get(d.get("op"))
        if not fn:
            raise PermissionError("unknown op")
        return fn(ui, d)

    def _path(self, name):
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError("name: letters, digits, _ - (max 40)")
        return os.path.join(self.tpl, name + ".png")

    def grab(self, ui):
        """Full 480x272 frame: the live frame when the stream is 1:1, else a one-off shot on a second connection."""
        s = ui.need()
        if s.s.w == 480:
            w, h, raw = s.snapshot()
            return w, h, bytes(raw)
        c = vr.Client(s.ip, ui.token, port=ui.vita_port, timeout=10)
        try:
            return vr_screen.read_image(c.shot())
        finally:
            c.close()

    def tpl_list(self, ui, d):
        try:
            names = sorted(f[:-4] for f in os.listdir(self.tpl) if f.endswith(".png"))
        except FileNotFoundError:
            names = []
        return {"tpls": names, "dir": self.tpl}

    def tpl_save(self, ui, d):
        p = self._path(d.get("name"))
        reg = _region(d.get("region"), 4)
        w, h, raw = vr_screen.crop(self.grab(ui), reg)
        os.makedirs(self.tpl, exist_ok=True)
        vr_screen.write_png(raw, w, h, p)
        return {"saved": d["name"], "w": w, "h": h, "path": p}

    def find(self, ui, d):
        p = self._path(d.get("name"))
        if not os.path.isfile(p):
            raise ValueError("no such template")
        thr = float(d.get("threshold", vr_find.THRESHOLD))
        if not 0 <= thr <= 1:
            raise ValueError("threshold 0-1")
        reg = _region(d["region"]) if d.get("region") else None
        r = vr_find.find(self.grab(ui), vr_screen.read_image(p), thr, reg)
        x, y = vr_find.touch_xy(r)
        return dict(r, touch=[x, y], path=p, text=vr_find.fmt(r, thr))


# ------------------------------------------------------------------ page ----
WATCHUI = ('<div class="card" id="wtcard"><h2>Watch &amp; hot-deploy</h2><div class="row">'
           '<label class="ck"><input type="checkbox" id="wtgl">Watch</label>'
           '<label>Title ID<input id="wttid" placeholder="auto" pattern="[A-Z0-9]{9}" size="10"></label>'
           '<label>Run s<input id="wtsec" type="number" min="1" max="120" value="10" style="width:64px"></label>'
           '<label class="ck"><input type="checkbox" id="wtln" checked>launch + tail log</label></div>'
           '<p class="hint" id="wtpath">Checking...</p><pre id="wtout"></pre>'
           '<p class="hint">On every change of the watched .vpk: upload, install, launch, tail the log, crash summary. '
           'The path is fixed at launch (<code>ui --watch-dir PATH</code>); the browser cannot choose files.</p></div>')

GPUI = ('<div class="card" id="gpcard"><h2>Gamepad</h2><div class="row"><label class="ck"><input type="checkbox" id="gpon">Pass through</label>'
        '<label>Deadzone<input id="gpdz" type="number" min="0.05" max="0.6" step="0.05" value="0.15" style="width:72px"></label>'
        '<label>Min gap ms<input id="gpgap" type="number" min="30" max="500" step="10" value="60" style="width:72px"></label></div>'
        '<p class="hint" id="gpst">No controller. Connect one and press a button.</p>'
        '<table><tbody id="gpmap"></tbody></table><pre id="gpout"></pre>'
        '<p class="hint">Standard-mapping controllers only. Buttons are sent once per press (edge), hold = the Hold ms field. '
        'L2/R2 triggers = rear-touch corners. One analog stick at a time (the plugin centres the other). No rumble.</p></div>')

FINDUI = ('<div class="card" id="fdcard"><h2>Find on screen</h2><div class="row">'
          '<button type="button" id="fdsel">Select region on screen</button><span id="fdreg" class="hint">no region</span>'
          '<label>Save as<input id="fdname" placeholder="name" pattern="[\\w\\-]{1,40}" size="12"></label>'
          '<button class="p" type="button" id="fdsave">Save template</button></div>'
          '<div class="row" style="margin-top:8px"><label>Template<select id="fdsel2"></select></label>'
          '<label>Threshold<input id="fdthr" type="number" min="0" max="1" step="0.01" value="0.06" style="width:72px"></label>'
          '<label class="ck"><input type="checkbox" id="fdrg">search only in selection</label>'
          '<button type="button" id="fdfind">Find</button><button type="button" id="fdtap">Find + tap</button>'
          '<button type="button" class="g" id="fdcopy">Copy step</button></div><pre id="fdout"></pre>'
          '<p class="hint">Drag on the live screen to crop a template from the current frame (saved as PNG under '
          '<code>refs/tpl</code>). Score = mean RGB difference / 255, 0 = identical. Use stream size 480x272 or 240x136 for a precise crop.</p></div>')

TOOLUI = ('<div class="tools" id="uxtools"><button type="button" class="g" id="uxin" aria-pressed="false" title="Hover = x,y,RGB; click = copy a test step">Inspect</button>'
          '<button type="button" class="g" id="uxgr" aria-pressed="false" title="Grid every 32 px + crosshair">Grid</button>'
          '<button type="button" class="g" id="uxlp" aria-pressed="true" title="Zoom loupe while inspecting">Loupe</button>'
          '<span id="uxread" class="hint" style="margin:0 0 0 8px;font-family:var(--mono)">&nbsp;</span></div>'
          '<canvas id="loupe" width="96" height="96" hidden style="position:absolute;right:8px;top:8px;width:96px;height:96px;z-index:3;'
          'border:2px solid #fff;image-rendering:pixelated;pointer-events:none;background:#000"></canvas>')

GPLIB = r"""
const GP_BTN=[['cross',0],['circle',1],['square',2],['triangle',3],['l',4],['r',5],['l2',6],['r2',7],['select',8],['start',9],['up',12],['down',13],['left',14],['right',15],['ps',16]];
function gpDead(x,y,dz){const m=Math.hypot(x,y);if(!(m>dz))return[0,0];const k=Math.min(1,(m-dz)/(1-dz))/m;return[Math.round(x*k*127)||0,Math.round(y*k*127)||0]}
function gpDown(p){const s=new Set();for(const[n,i]of GP_BTN){const b=p.buttons[i];if(b&&(b.pressed||b.value>0.5))s.add(n)}return s}
function gpEdges(prev,cur){return[...cur].filter(n=>!prev.has(n))}
function gpStick(p,dz){const l=gpDead(p.axes[0]||0,p.axes[1]||0,dz),r=gpDead(p.axes[2]||0,p.axes[3]||0,dz),ml=Math.hypot(l[0],l[1]),mr=Math.hypot(r[0],r[1]);
 if(!ml&&!mr)return null;return ml>=mr?['l',l[0],l[1]]:['r',r[0],r[1]]}
function gpBtnCmd(names,hold){return names.length?'btn '+names.slice(0,8).join('+')+' '+hold:null}
"""

JS = r"""
(function(){
// ---- watch toggle (path is server-side only)
const wt={path:null,avail:false};
async function wtPoll(){try{const s=await post('/uix',{op:'watch_status'});wt.avail=s.available;$('wtgl').disabled=!s.available;$('wtgl').checked=s.running;
 $('wtpath').textContent=s.available?'Watching '+s.path+(s.running?' ('+s.deploys+' deploys, last '+(s.last||'-')+')':' (off)'):'Disabled: start the UI with --watch-dir PATH (a .vpk or a folder containing one).';
 out('wtout',s.lines.join('\n'),s.last=='CRASH'||s.last=='FAIL');if(s.last=='CRASH')toast('Watch: app crashed','bad')}catch(e){}}
$('wtgl').onchange=()=>safe('wtout',async()=>{if($('wtgl').checked){if(!stat.connected){$('wtgl').checked=false;throw new Error('not connected')}
 if(!confirm('Watch: every change of the .vpk will be installed on the Vita and launched. Start?')){$('wtgl').checked=false;return}
 await post('/uix',{op:'watch_start',confirm:true,tid:$('wttid').value.trim()||$('tid').value.trim(),secs:+$('wtsec').value||10,launch:$('wtln').checked})}
 else await post('/uix',{op:'watch_stop'});wtPoll()});
setInterval(()=>{if(!$('run').hidden||$('wtgl').checked)wtPoll()},2000);wtPoll();

// ---- gamepad
""" + GPLIB + r"""
let gpOn=ls.get('gpon','0')=='1',gpPrev=new Set(),gpPend=new Set(),gpLast=0,gpBusy=false,gpSent=0,gpErr=0,gpCmd='',gpT=0;
$('gpon').checked=gpOn;$('gpon').onchange=()=>{gpOn=$('gpon').checked;ls.set('gpon',gpOn?'1':'0');gpPrev=new Set();gpPend.clear()};
const gpPad=()=>{const l=navigator.getGamepads?[...navigator.getGamepads()].filter(p=>p&&p.connected):[];return{std:l.find(p=>p.mapping=='standard')||null,any:l[0]||null}};
const gpRows={};GP_BTN.forEach(([n,i])=>{const tr=el('tr'),a=el('td','pad button '+i),b=el('td',n);tr.append(a,b);gpRows[n]=tr;$('gpmap').append(tr)});
async function gpPump(p){if(gpBusy)return;const gap=Math.max(30,+$('gpgap').value||60);if(performance.now()-gpLast<gap)return;
 let cmd=null;if(gpPend.size){cmd=gpBtnCmd([...gpPend],hold());gpPend.clear()}else{const s=gpStick(p,+$('gpdz').value||0.15);if(s)cmd='stick '+s[0]+' '+s[1]+' '+s[2]+' 150'}
 if(!cmd)return;gpBusy=true;try{const j=await post('/cmd',{cmd});gpSent++;gpCmd=cmd+' -> '+j.reply}catch(e){gpErr++;gpCmd=cmd+' -> '+e.message}finally{gpBusy=false;gpLast=performance.now()}}
function gpTick(){const{std,any}=gpPad(),now=performance.now();
 if(now-gpT>200){gpT=now;$('gpst').textContent=std?'Controller: '+std.id.slice(0,60)+' (standard mapping)':any?'Controller found but its mapping is "'+(any.mapping||'none')+'", not standard: unsupported.':'No controller. Connect one and press a button.';
  if(!$('input').hidden){const cur=std?gpDown(std):new Set();GP_BTN.forEach(([n])=>gpRows[n].className=cur.has(n)?'on':'');
   const dz=+$('gpdz').value||0.15,l=std?gpDead(std.axes[0]||0,std.axes[1]||0,dz):[0,0],r=std?gpDead(std.axes[2]||0,std.axes[3]||0,dz):[0,0];
   $('gpout').textContent='left '+l+'  right '+r+'\nsent '+gpSent+'  errors '+gpErr+'\n'+(gpOn?gpCmd:'(off)')}}
 if(!gpOn||!std||!stat.connected){gpPrev=new Set();return}
 const cur=gpDown(std);gpEdges(gpPrev,cur).forEach(n=>gpPend.add(n));gpPrev=cur;gpPump(std)}
document.head.append(el('style','#gpmap tr.on td{background:var(--acc);color:var(--acc-fg)}'));
setInterval(gpTick,16);

// ---- screen tools: overlay, inspector, loupe, find-on-screen
const ov=document.createElement('canvas');ov.id='ovl';ov.style.cssText='position:absolute;image-rendering:pixelated;pointer-events:none;z-index:2';$('stage').insertBefore(ov,$('hud'));
const octx=ov.getContext('2d'),lp=$('loupe'),lctx=lp.getContext('2d');lctx.imageSmoothingEnabled=false;
const T={inspect:false,grid:false,loupe:ls.get('uxlp','1')=='1',sel:false,rect:null,hover:null,drag:null,mark:null,markT:0,region:null};
const toScr=v=>Math.floor(v*480/cv.width);
function evpt(e){const r=cv.getBoundingClientRect();return[Math.max(0,Math.min(cv.width-1,Math.floor((e.clientX-r.left)/r.width*cv.width))),Math.max(0,Math.min(cv.height-1,Math.floor((e.clientY-r.top)/r.height*cv.height)))]}
const touchXY=(fx,fy)=>[Math.min(959,Math.round((fx+.5)/cv.width*960)),Math.min(543,Math.round((fy+.5)/cv.height*544))];
function ovDraw(){if(ov.width!=cv.width||ov.height!=cv.height){ov.width=cv.width;ov.height=cv.height}
 ov.style.left=cv.offsetLeft+'px';ov.style.top=cv.offsetTop+'px';ov.style.width=cv.offsetWidth+'px';ov.style.height=cv.offsetHeight+'px';
 const on=T.inspect||T.sel;ov.style.pointerEvents=on?'auto':'none';ov.style.cursor=on?'crosshair':'';
 const w=cv.width,h=cv.height,lw=Math.max(.5,w/Math.max(1,cv.offsetWidth));octx.clearRect(0,0,w,h);octx.lineWidth=lw;
 if(T.grid){octx.strokeStyle='rgba(255,255,255,.28)';octx.beginPath();const st=32*w/480;for(let x=st;x<w;x+=st){octx.moveTo(x,0);octx.lineTo(x,h)}for(let y=st;y<h;y+=st){octx.moveTo(0,y);octx.lineTo(w,y)}octx.stroke()}
 if((T.grid||T.inspect)&&T.hover){octx.strokeStyle='rgba(255,60,100,.8)';octx.beginPath();octx.moveTo(T.hover[0]+.5,0);octx.lineTo(T.hover[0]+.5,h);octx.moveTo(0,T.hover[1]+.5);octx.lineTo(w,T.hover[1]+.5);octx.stroke()}
 const R=T.drag||T.rect;if(R){octx.strokeStyle='#4af';octx.setLineDash([4*lw,3*lw]);octx.strokeRect(R[0]+.5,R[1]+.5,R[2],R[3]);octx.setLineDash([])}
 if(T.mark&&Date.now()-T.markT<4000){const k=w/480;octx.strokeStyle='#3f6';octx.lineWidth=2*lw;octx.strokeRect(T.mark[0]*k,T.mark[1]*k,T.mark[2]*k,T.mark[3]*k)}}
function readout(){const h=T.hover;if(!h||!T.inspect){$('uxread').textContent=' ';lp.hidden=true;return}
 const[fx,fy]=h,d=ctx.getImageData(fx,fy,1,1).data,t=touchXY(fx,fy),hex='#'+[d[0],d[1],d[2]].map(v=>v.toString(16).padStart(2,'0')).join('');
 $('uxread').textContent='x='+toScr(fx)+' y='+toScr(fy)+'  touch '+t[0]+','+t[1]+'  rgb('+d[0]+','+d[1]+','+d[2]+') '+hex;
 if(T.loupe){lp.hidden=false;lctx.clearRect(0,0,96,96);lctx.drawImage(cv,fx-6,fy-6,12,12,0,0,96,96);lctx.strokeStyle='#f36';lctx.lineWidth=1;lctx.strokeRect(48-4,48-4,8,8)}else lp.hidden=true}
async function copyText(t,msg){try{await navigator.clipboard.writeText(t);toast(msg||'Copied','ok')}catch(e){toast('Copy failed: '+e.message,'bad')}}
ov.onpointermove=e=>{T.hover=evpt(e);if(T.drag){const[x0,y0]=T.drag.s,[x,y]=T.hover;T.drag=[Math.min(x0,x),Math.min(y0,y),Math.abs(x-x0),Math.abs(y-y0)];T.drag.s=[x0,y0]}readout();ovDraw()};
ov.onpointerleave=()=>{if(!T.drag){T.hover=null;readout();ovDraw()}};
ov.onpointerdown=e=>{ov.setPointerCapture(e.pointerId);const p=evpt(e);if(T.sel){T.drag=[p[0],p[1],0,0];T.drag.s=p}};
ov.onpointerup=e=>{const p=evpt(e);
 if(T.drag){const R=T.drag,k=480/cv.width;T.drag=null;T.sel=false;$('fdsel').classList.remove('p');
  if(R[2]<2||R[3]<2){note('Region too small',true)}else{T.rect=R;const x=Math.floor(R[0]*k),y=Math.floor(R[1]*k),w=Math.max(4,Math.min(480-x,Math.ceil((R[2]+1)*k))),h=Math.max(4,Math.min(272-y,Math.ceil((R[3]+1)*k)));
   T.region=[x,y,w,h];$('fdreg').textContent='region '+x+','+y+','+w+','+h}ovDraw();return}
 if(T.inspect){const t=touchXY(p[0],p[1]);copyText(e.shiftKey?t[0]+','+t[1]:'{"do": "touch", "x": '+t[0]+', "y": '+t[1]+'}',e.shiftKey?'Copied x,y':'Copied touch step')}};
function tog(id,key,on){T[key]=on;$(id).setAttribute('aria-pressed',on);ovDraw();readout()}
$('uxin').onclick=()=>tog('uxin','inspect',!T.inspect);$('uxgr').onclick=()=>tog('uxgr','grid',!T.grid);
$('uxlp').setAttribute('aria-pressed',T.loupe);$('uxlp').onclick=()=>{ls.set('uxlp',!T.loupe?'1':'0');tog('uxlp','loupe',!T.loupe)};
setInterval(ovDraw,400);new ResizeObserver(ovDraw).observe($('stage'));
async function tplList(sel){try{const j=await post('/uix',{op:'tpl_list'}),cur=$('fdsel2').value;$('fdsel2').replaceChildren(...j.tpls.map(n=>el('option',n)));if(sel||cur)$('fdsel2').value=sel||cur}catch(e){}}
$('fdsel').onclick=()=>{T.sel=true;T.rect=null;$('fdsel').classList.add('p');note('Drag a rectangle on the screen');ovDraw()};
$('fdsave').onclick=()=>safe('fdout',async()=>{if(!T.region)throw new Error('select a region first');const j=await post('/uix',{op:'tpl_save',name:$('fdname').value.trim(),region:T.region});
 out('fdout','saved '+j.w+'x'+j.h+' -> '+j.path);await tplList(j.saved)});
async function doFind(){const n=$('fdsel2').value;if(!n)throw new Error('save or pick a template');
 const b={op:'find',name:n,threshold:+$('fdthr').value};if($('fdrg').checked&&T.region)b.region=T.region;const j=await post('/uix',b);
 out('fdout',j.text,!j.found);if(j.found){T.mark=[j.x,j.y,j.w,j.h];T.markT=Date.now();ovDraw()}return j}
$('fdfind').onclick=()=>safe('fdout',doFind);
$('fdtap').onclick=()=>safe('fdout',async()=>{const j=await doFind();if(j.found)await send('touch '+j.touch[0]+' '+j.touch[1])});
$('fdcopy').onclick=()=>{const n=$('fdsel2').value;if(!n)return toast('No template','bad');
 post('/uix',{op:'tpl_list'}).then(j=>copyText('{"do": "find_image", "ref": '+JSON.stringify(j.dir.replace(/\\/g,'/')+'/'+n+'.png')+'}','Copied find_image step')).catch(e=>toast(e.message,'bad'))};
tplList();
})();
"""

_ANCHORS = (('<div class="bar"><span id="rate">', TOOLUI, 0), ('<div class="card"><h2>Launch</h2><form id="lf">', WATCHUI, 0),
            ('<div class="card"><h2>Rear touch</h2>', GPUI, 0), ('<div class="card"><h2>Screen checks</h2>', FINDUI, 0),
            ('// --- crash notifier', JS, 0))


def inject(page):
    """Insert the fragments at their anchors (fail loudly if vr_ui.PAGE changed)."""
    for a, frag, _ in _ANCHORS:
        assert page.count(a) >= 1, f"vr_uix.inject: anchor {a!r} missing"
        page = page.replace(a, frag + a, 1)
    return page


# ---------------------------------------------------------------- selftest ----
def js_selftest():
    """Gamepad maths + page script syntax with node, if installed (skipped otherwise)."""
    node = __import__("vr_paths").which("node")
    if not node:
        return "js checks skipped (no node)"
    test = GPLIB + r"""
const eq=(a,b)=>{if(JSON.stringify(a)!=JSON.stringify(b))throw new Error(JSON.stringify(a)+' != '+JSON.stringify(b))};
eq(gpDead(0.1,0.1,0.15),[0,0]); eq(gpDead(1,0,0.15),[127,0]); eq(gpDead(0,-1,0.15),[0,-127]);
eq(gpDead(0.65,0,0.15),[75,0]); eq(gpDead(-0.3,0,0.15),[-22,0]);
const mk=(b,a)=>({buttons:Array.from({length:17},(_,i)=>({pressed:b.includes(i),value:b.includes(i)?1:0})),axes:a||[0,0,0,0]});
const p=mk([0,6,12]); p.buttons[7]={pressed:false,value:0.7};
const cur=gpDown(p); eq([...cur].sort(),['cross','l2','r2','up']);
eq(gpEdges(new Set(['cross']),cur).sort(),['l2','r2','up']); eq(gpEdges(cur,cur),[]);
eq(gpStick(mk([],[0.05,0.05,0,0]),0.15),null); eq(gpStick(mk([],[0.5,0,0,-1]),0.15),['r',0,-127]); eq(gpStick(mk([],[1,0,0,0.4]),0.15),['l',127,0]);
eq(gpBtnCmd(['l2','cross'],100),'btn l2+cross 100'); eq(gpBtnCmd([],100),null);
"""
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "t.js")
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(test)
        r = subprocess.run([node, p], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        import vr_ui
        m = re.search(r"<script>(.*?)</script>", vr_ui.PAGE, re.S)
        p2 = os.path.join(d, "page.js")
        with open(p2, "w", encoding="utf-8", newline="\n") as f:
            f.write(m.group(1))
        r = subprocess.run([node, "--check", p2], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
    return "gamepad maths + page script syntax (node)"


def ui_selftest(req, ok, ui):
    """Called from vr_ui.selftest with its req()/ok() helpers and a connected UI (FakeVita behind it)."""
    page = req("/")[1].decode()
    for marker in ('id="gpcard"', 'id="gpon"', 'id="fdsel"', 'id="wtgl"', 'id="uxread"', 'id="loupe"', 'id="uxin"'):
        assert marker in page, marker
    ux = lambda **k: ok("/uix", k)
    code = lambda **k: req("/uix", k)[0]
    assert code(op="nope") == 400
    # watch: disabled without --watch-dir; the path can never come from the request
    assert ux(op="watch_status")["available"] is False
    assert code(op="watch_start", confirm=True) == 400
    with tempfile.TemporaryDirectory() as d:
        import zipfile
        vpk = os.path.join(d, "g.vpk")
        vr_watch._zip(vpk, "v1")
        w = ui.ux.watch
        w.path, w.poll, w.debounce, w.ftp_factory = vpk, 0.05, 0.1, vr_watch.MemFtp
        assert code(op="watch_start") == 400 and code(op="watch_start", confirm="yes") == 400          # needs confirm
        assert code(op="watch_start", confirm=True, tid="abc") == 400 and code(op="watch_start", confirm=True, secs=0) == 502
        assert code(op="watch_start", confirm=True, path="/etc/passwd", tid="", secs=1) == 200         # `path` is ignored
        assert ui.ux.watch.path == vpk
        for _ in range(100):
            st = ux(op="watch_status")
            if st["deploys"] >= 1:
                break
            time.sleep(0.1)
        assert st["running"] and st["last"] == "OK" and any("g.vpk" in l and "OK" in l for l in st["lines"]), st
        assert not ux(op="watch_stop")["running"]
        w.path = None
    # templates + find (FakeVita's screen is a periodic pattern: the crop is found with score 0)
    for b in ({"name": "../x", "region": [0, 0, 10, 10]}, {"name": "a", "region": [0, 0, 3, 10]}, {"name": "a", "region": [470, 0, 20, 20]},
              {"name": "a", "region": [0, 0, "9", 10]}, {"name": "a b", "region": [0, 0, 10, 10]}):
        assert code(op="tpl_save", **b) == 502, b
    j = ux(op="tpl_save", name="t1", region=[10, 20, 40, 30])
    assert (j["w"], j["h"]) == (40, 30) and os.path.isfile(j["path"]) and ux(op="tpl_list")["tpls"] == ["t1"]
    r = ux(op="find", name="t1")
    assert r["found"] and r["score"] == 0 and r["touch"] == [min(959, r["cx"] * 2), min(543, r["cy"] * 2)], r
    assert ux(op="find", name="t1", region=[0, 0, 200, 100], threshold=0.01)["found"]
    assert code(op="find", name="nope") == 502 and code(op="find", name="t1", threshold=7) == 502 and code(op="find", name="t1", region=[1, 2, 3]) == 502
    return js_selftest()


if __name__ == "__main__":
    print(__doc__)
