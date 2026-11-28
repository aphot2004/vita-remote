#!/usr/bin/env python3
"""vr_session: session recorder + one-file HTML timeline, and the Vita-side input recorder wrappers (stdlib only).

  session record [--secs N] [--out DIR] [--fps F=2] [--scale 1|2|4|8 =4] [--tick s=1] [--net-every K=5]
                 [--macro FILE [--speed X=1]] [--app TID] [--no-stream]
        Records concurrently over up to 3 plugin connections (the plugin's limit; close the web UI first):
        this one streams downscaled frames (changed frames only), a second samples `fps 1`, `perf`, `log`,
        `crashes` (+ `applog TID`) every tick and `netping` every K ticks, a third replays --macro and logs
        each input it sends. --secs defaults to 60, or to the macro's length (+2 s) with --macro. Ctrl-C stops.
        Writes DIR/meta.json, DIR/events.jsonl ({"t": s, "kind": ...} per line), DIR/frames/*.png.
  session report DIR [--out FILE.html] [--max-frames 600]
        ONE self-contained HTML file (inline JS/SVG/CSS, frames as data: URIs): scrubbable frames synced to
        fps / frame time / cpu / temp / battery / RTT graphs, markers for logs, inputs, crashes, errors and
        auto-flagged hitches (worst frame > max(50 ms, 2.5x median avg)); click a marker or graph to jump,
        search logs, "Export bug-report zip" (events, meta, logs, current frame, notes) built in the browser.
  inputrec start|stop|status|clear       Vita-side physical input recorder (plugin, ~60 Hz, <=10 min)
  inputrec dump [--out FILE]             raw run-length events: "ms buttons_hex lx ly rx ry [tx ty]"
  record-from-vita FILE [--secs N]       (inputrec start, wait N s,) stop, dump, convert to a macro file for
                                         `replay FILE` (format "<seconds> <command>", see record/replay)
"""
import base64, bisect, json, os, statistics, sys, threading, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vita_remote as vr
import vr_paths


class SessionError(Exception):
    pass


def _opts(rest, spec):
    """spec {"--name": default}; flags have default False. -> (dict, positionals)."""
    o, pos, i = dict(spec), [], 0
    while i < len(rest):
        a = rest[i]
        if a in spec:
            if spec[a] is False:
                o[a] = True
            else:
                if i + 1 >= len(rest):
                    raise SessionError(f"{a} needs a value")
                o[a] = rest[i + 1]
                i += 1
        elif a.startswith("--"):
            raise SessionError(f"unknown option {a}")
        else:
            pos.append(a)
        i += 1
    return o, pos


def connector(c):
    port = c.s.getpeername()[1]
    return lambda: vr.Client(c.host, c.token, port=port, timeout=30)


# ------------------------------------------------------------------ record ----
def record(c, connect, secs=None, outdir=None, fps=2, scale=4, tick=1.0, net_every=5, macro=None, speed=1.0,
           app=None, stream=True, out=print, clock=time.monotonic):
    import vr_extra, vr_screen
    outdir = outdir or os.path.join(vr_paths.data_dir(), "sessions", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(os.path.join(outdir, "frames"), exist_ok=True)
    rows = []
    if macro:
        with open(macro, encoding="utf-8") as f:
            for raw in f:
                t, _, line = raw.strip().partition(" ")
                if line:
                    rows.append((float(t) / speed, line))
    if secs is None:
        secs = (rows[-1][0] + 2.0) if rows else 60.0
    meta = {"version": 1, "started": time.strftime("%Y-%m-%d %H:%M:%S"), "fps": fps, "scale": scale,
            "tick": tick, "macro": os.path.basename(macro) if macro else None, "app": app}
    try:
        meta["info"] = c.ok("info")
    except vr.RemoteError as e:
        meta["info"] = str(e)
    t0, lock, stop, nframes = clock(), threading.Lock(), threading.Event(), [0]
    evf = open(os.path.join(outdir, "events.jsonl"), "w", encoding="utf-8")

    def emit(kind, **kw):
        with lock:
            evf.write(json.dumps({"t": round(clock() - t0, 3), "kind": kind, **kw}) + "\n")
            evf.flush()

    def guarded(name, fn):
        def run():
            try:
                fn()
            except Exception as e:                         # one failing source must not end the session
                emit("error", src=name, text=f"{type(e).__name__}: {e}")
        return run

    def streamer():
        s = vr_screen.Stream(c, fps, scale)
        meta["w"], meta["h"] = s.w, s.h
        poll = vr_extra.stream_poll(s)
        try:
            while not stop.is_set() and nframes[0] < 5000:
                rgb, _ = poll()
                if rgb is not None:
                    name = f"{nframes[0]:05d}.png"
                    vr_screen.write_png(rgb, s.w, s.h, os.path.join(outdir, "frames", name))
                    nframes[0] += 1
                    emit("frame", file=name)
        finally:
            try:
                s.stop()
            except (vr_screen.ScreenError, OSError):
                pass

    def new_lines(text, seen):
        fresh = [ln for ln in text.splitlines() if ln.strip() and ln not in seen]
        seen.update(fresh)
        if len(seen) > 20000:                              # ponytail: bounded by reset, a line may repeat once
            seen.clear()
            seen.update(text.splitlines())
        return fresh

    def sampler():
        sc = connect()
        try:
            host, seen, crashes, i = sc.s.getsockname()[0], {"log": set(), "app": set()}, set(), 0

            def logs(first=False):
                srcs = [("log", lambda: sc.log(200))] + ([("app", lambda: sc.text(f"applog {app} 50"))] if app else [])
                for src, get in srcs:
                    try:
                        for ln in new_lines(get(), seen[src]):
                            if not first:
                                emit("log", src=src, text=ln)
                    except vr.RemoteError:
                        pass

            def crash_scan(first=False):
                try:
                    names = {ln.split()[0] for ln in sc.text("crashes").splitlines() if ln.strip()}
                except vr.RemoteError:
                    return
                for n in sorted(names - crashes):
                    if not first:
                        emit("crash", name=n)
                crashes.update(names)
            logs(True)                                     # pre-session lines/dumps are not events
            crash_scan(True)
            bad = 0
            while not stop.is_set():
                t1 = clock()
                row = vr_extra.sample_row(sc, t1)
                row.pop("t", None)
                bad = 0 if row else bad + 1
                if bad >= 5:
                    raise SessionError("the Vita stopped answering the sampler")
                if row:
                    emit("sample", **row)
                if net_every and i % net_every == 0:
                    try:
                        emit("rtt", **vr_extra.net_row(sc, host))
                    except (vr.RemoteError, OSError):
                        pass
                logs()
                if i % 5 == 0:
                    crash_scan()
                i += 1
                stop.wait(max(0.0, tick - (clock() - t1)))
        finally:
            sc.close()

    def player():
        mc = connect()
        try:
            for t, line in rows:
                while not stop.is_set() and clock() - t0 < t:
                    stop.wait(min(0.05, t - (clock() - t0)))
                if stop.is_set():
                    return
                emit("input", src="macro", line=line)
                av = line.split()
                vr.run(mc, av[0], av[1:], out=lambda *a, **k: None)
            emit("input", src="macro", line="(macro done)")
        finally:
            mc.close()

    threads = [threading.Thread(target=guarded(n, f), daemon=True)
               for n, f, on in (("stream", streamer, stream), ("sampler", sampler, True), ("macro", player, bool(rows)))
               if on]
    out(f"session: recording {secs:.0f}s to {outdir} (Ctrl-C stops)")
    for th in threads:
        th.start()
    try:
        while clock() - t0 < secs:
            time.sleep(0.1)
    except KeyboardInterrupt:
        out("session: stopping")
    stop.set()
    for th in threads:
        th.join(timeout=15)
    meta["dur"] = round(clock() - t0, 3)
    meta["frames"] = nframes[0]
    with lock:
        evf.close()
    with open(os.path.join(outdir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1)
    out(f"session: {meta['dur']:.1f}s, {nframes[0]} frames -> {outdir}  (report: session report {outdir})")
    return outdir


# ------------------------------------------------------------------ report ----
def load(d):
    try:
        with open(os.path.join(d, "meta.json"), encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, ValueError) as e:
        raise SessionError(f"not a session folder ({e})")
    ev = []
    with open(os.path.join(d, "events.jsonl"), encoding="utf-8") as f:
        for ln in f:
            try:
                e = json.loads(ln)
            except ValueError:                             # torn last line after a crash: skip
                continue
            if isinstance(e, dict) and isinstance(e.get("t"), (int, float)) and isinstance(e.get("kind"), str):
                ev.append(e)
    ev.sort(key=lambda e: e["t"])
    return meta, ev


def hitches(ev):
    """Auto-flag frame-time spikes: worst > max(50 ms, 2.5x median of avg frame ms)."""
    s = [e for e in ev if e["kind"] == "sample" and isinstance(e.get("worst_ms"), (int, float))]
    avg = [e["avg_ms"] for e in s if isinstance(e.get("avg_ms"), (int, float))]
    lim = max(50.0, 2.5 * statistics.median(avg)) if avg else 50.0
    return [{"t": e["t"], "kind": "hitch", "text": f"frame {e['worst_ms']:.0f} ms (limit {lim:.0f})"}
            for e in s if e["worst_ms"] > lim]


def report(d, path=None, max_frames=600):
    meta, ev = load(d)
    frames = [e for e in ev if e["kind"] == "frame"]
    step = max(1, -(-len(frames) // max_frames))           # ponytail: even thinning, keep-changed-most if it matters
    fr = []
    for e in frames[::step]:
        p = os.path.join(d, "frames", os.path.basename(str(e.get("file", ""))))
        try:
            with open(p, "rb") as f:
                fr.append([e["t"], base64.b64encode(f.read()).decode()])
        except OSError:
            pass
    ev = [e for e in ev if e["kind"] != "frame"] + hitches(ev)
    ev.sort(key=lambda e: e["t"])
    dur = max([meta.get("dur") or 0] + [e["t"] for e in ev] + [f[0] for f in fr] + [0.1])
    data = {"meta": meta, "dur": dur, "frames": fr, "events": ev, "name": os.path.basename(os.path.abspath(d))}
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    path = path or os.path.join(d, "report.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(HTML.replace("__DATA__", blob))
    return path


HTML = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Vita session</title>
<style>
:root{--bg:#fff;--fg:#1b1f24;--mut:#667;--ln:#d8dce2;--ac:#2563eb;--log:#64748b;--input:#16a34a;--crash:#dc2626;--hitch:#d97706;--error:#9333ea}
@media (prefers-color-scheme:dark){:root{--bg:#111418;--fg:#e6e8eb;--mut:#99a;--ln:#2c323a;--ac:#60a5fa}}
*{box-sizing:border-box}body{margin:0;padding:12px 16px;background:var(--bg);color:var(--fg);font:13px/1.4 system-ui,sans-serif}
h1{font-size:16px;margin:0 0 4px}.mut{color:var(--mut)}.row{display:flex;gap:16px;flex-wrap:wrap}
#scr{flex:0 0 auto;max-width:100%}#scr img{width:480px;max-width:100%;image-rendering:pixelated;background:#000;display:block;aspect-ratio:480/272}
#side{flex:1 1 380px;min-width:0}input[type=range]{width:100%}button{font:inherit;padding:3px 10px}
svg{display:block;width:100%;cursor:pointer}.ch{border-top:1px solid var(--ln);padding:2px 0}.ch b{font-weight:600}
.k{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:4px;vertical-align:middle}
#list{max-height:340px;overflow:auto;border:1px solid var(--ln);font:12px/1.35 ui-monospace,monospace}
#list div{padding:1px 6px;cursor:pointer;white-space:pre-wrap;word-break:break-all}#list div:hover{background:var(--ln)}
textarea{width:100%;height:48px;font:inherit;background:var(--bg);color:var(--fg);border:1px solid var(--ln)}
#q{width:100%;padding:3px 6px;font:inherit;background:var(--bg);color:var(--fg);border:1px solid var(--ln)}
</style></head><body>
<h1>Vita session <span id="nm" class="mut"></span></h1><div id="info" class="mut"></div>
<div class="row" style="margin-top:8px"><div id="scr"><img id="img" alt="screen at cursor">
<input id="rng" type="range" min="0" step="0.05" aria-label="time"><div>
<button id="play">Play</button> <span id="tl"></span> <span id="vals" class="mut"></span></div>
<div style="margin-top:8px"><textarea id="notes" placeholder="Notes for the bug report"></textarea>
<button id="zip">Export bug-report zip</button></div></div>
<div id="side"><div id="charts"></div><div class="ch"><b>markers</b> <span id="legend"></span><svg id="mk" viewBox="0 0 1000 24" preserveAspectRatio="none" height="24"></svg></div></div></div>
<div style="margin-top:10px"><input id="q" placeholder="Search logs / inputs / markers"> <div id="kinds" style="margin:4px 0"></div><div id="list"></div></div>
<script id="data" type="application/json">__DATA__</script>
<script>
"use strict";
const D=JSON.parse(document.getElementById("data").textContent),T=D.dur,$=id=>document.getElementById(id);
const NS="http://www.w3.org/2000/svg",KC={log:"--log",input:"--input",crash:"--crash",hitch:"--hitch",error:"--error"};
const S=D.events.filter(e=>e.kind==="sample"),R=D.events.filter(e=>e.kind==="rtt");
const M=D.events.filter(e=>KC[e.kind]);
$("nm").textContent=D.name;$("info").textContent=[D.meta.started,D.meta.info,"macro: "+(D.meta.macro||"-"),T.toFixed(1)+" s",D.frames.length+" frames"].join("  |  ");
function el(n,a,p){const e=document.createElementNS(NS,n);for(const k in a)e.setAttribute(k,a[k]);if(p)p.appendChild(e);return e}
const X=t=>t/T*1000,cursors=[];
function seekFromClick(ev,svg){const r=svg.getBoundingClientRect();seek((ev.clientX-r.left)/r.width*T)}
const CH=[["fps",S,["fps"]],["frame ms avg / worst",S,["avg_ms","worst_ms"]],["cpu %",S,["cpu"]],["temp °C",S,["temp_c"]],["battery %",S,["batt_pct"]],["RTT ms",R,["rtt_ms"]]];
for(const [title,rows,keys] of CH){
 const d=document.createElement("div");d.className="ch";const vals=rows.flatMap(r=>keys.map(k=>r[k])).filter(v=>typeof v==="number");
 const lo=Math.min(0,...vals),hi=Math.max(1,...vals);d.innerHTML="<b></b> <span class=mut></span>";d.firstChild.textContent=title;
 d.children[1].textContent=vals.length?`${Math.min(...vals).toFixed(1)}..${hi.toFixed(1)}`:"no data";
 const svg=el("svg",{viewBox:"0 0 1000 50",preserveAspectRatio:"none",height:"50"},d);
 keys.forEach((k,i)=>{const pts=rows.filter(r=>typeof r[k]==="number").map(r=>X(r.t).toFixed(1)+","+(48-(r[k]-lo)/(hi-lo)*46).toFixed(1));
  if(pts.length)el("polyline",{points:pts.join(" "),fill:"none",stroke:i?"var(--hitch)":"var(--ac)","stroke-width":"1.5","vector-effect":"non-scaling-stroke"},svg)});
 cursors.push(el("line",{y1:0,y2:50,stroke:"var(--fg)","stroke-width":"1","vector-effect":"non-scaling-stroke"},svg));
 svg.onclick=ev=>seekFromClick(ev,svg);$("charts").appendChild(d)}
const mk=$("mk");for(const e of M){const l=el("line",{x1:X(e.t),x2:X(e.t),y1:e.kind==="log"?14:2,y2:22,stroke:`var(${KC[e.kind]})`,"stroke-width":e.kind==="log"?"1":"3","vector-effect":"non-scaling-stroke"},mk);
 el("title",{},l).textContent=e.kind+" "+txt(e)}
cursors.push(el("line",{y1:0,y2:24,stroke:"var(--fg)","vector-effect":"non-scaling-stroke"},mk));mk.onclick=ev=>seekFromClick(ev,mk);
function txt(e){return e.kind==="crash"?e.name:e.kind==="input"?e.line:(e.src&&e.kind!=="hitch"?e.src+": ":"")+(e.text||"")}
const on={};for(const k in KC){on[k]=true;const lab=document.createElement("label");lab.innerHTML='<input type=checkbox checked> <span class=k></span>';
 lab.children[1].style.background=`var(${KC[k]})`;lab.append(k+" ("+M.filter(e=>e.kind===k).length+")  ");lab.firstChild.onchange=ev=>{on[k]=ev.target.checked;list()};$("kinds").appendChild(lab);
 const s=document.createElement("span");s.innerHTML='<span class=k></span>';s.firstChild.style.background=`var(${KC[k]})`;s.append(k+" ");$("legend").appendChild(s)}
function list(){const q=$("q").value.toLowerCase(),L=$("list");L.textContent="";let n=0;
 for(const e of M){if(!on[e.kind]||(q&&!txt(e).toLowerCase().includes(q)))continue;if(++n>3000)break;
  const d=document.createElement("div");d.textContent=e.t.toFixed(2).padStart(8)+"  "+e.kind.padEnd(6)+txt(e);d.style.borderLeft=`3px solid var(${KC[e.kind]})`;d.onclick=()=>seek(e.t);L.appendChild(d)}}
$("q").oninput=list;list();
const FT=D.frames.map(f=>f[0]);let cur=0,timer=null;
function at(arr,t){let lo=0,hi=arr.length-1,r=-1;while(lo<=hi){const m=(lo+hi)>>1;if(arr[m].t<=t){r=m;lo=m+1}else hi=m-1}return r<0?null:arr[r]}
function seek(t){cur=Math.max(0,Math.min(T,t));$("rng").value=cur;$("tl").textContent=cur.toFixed(2)+" / "+T.toFixed(1)+" s";
 let i=-1,lo=0,hi=FT.length-1;while(lo<=hi){const m=(lo+hi)>>1;if(FT[m]<=cur){i=m;lo=m+1}else hi=m-1}
 if(i<0&&FT.length)i=0;if(i>=0&&$("img").dataset.i!=i){$("img").src="data:image/png;base64,"+D.frames[i][1];$("img").dataset.i=i}
 for(const c of cursors){c.setAttribute("x1",X(cur));c.setAttribute("x2",X(cur))}
 const s=at(S,cur),r=at(R,cur),f=(v,u)=>typeof v==="number"?v.toFixed(1)+u:"-";
 $("vals").textContent=s?`fps ${f(s.fps,"")}  frame ${f(s.avg_ms,"")}/${f(s.worst_ms,"ms")}  cpu ${f(s.cpu,"%")}  ${f(s.temp_c,"°C")}  batt ${f(s.batt_pct,"%")}  rtt ${f(r&&r.rtt_ms,"ms")}`:""}
$("rng").max=T;$("rng").oninput=e=>seek(+e.target.value);
$("play").onclick=()=>{if(timer){clearInterval(timer);timer=null;$("play").textContent="Play";return}
 if(cur>=T)seek(0);$("play").textContent="Pause";timer=setInterval(()=>{seek(cur+0.1);if(cur>=T)$("play").click()},100)};
document.addEventListener("keydown",e=>{if(e.target.tagName==="INPUT"&&e.target.type!=="range"||e.target.tagName==="TEXTAREA")return;
 if(e.key==="ArrowRight")seek(cur+(e.shiftKey?5:0.5));else if(e.key==="ArrowLeft")seek(cur-(e.shiftKey?5:0.5));else if(e.key===" "){e.preventDefault();$("play").click()}});
let CT=null;function crc(b){if(!CT){CT=new Uint32Array(256);for(let n=0;n<256;n++){let c=n;for(let k=0;k<8;k++)c=c&1?0xEDB88320^(c>>>1):c>>>1;CT[n]=c}}
 let c=0xFFFFFFFF;for(let i=0;i<b.length;i++)c=CT[(c^b[i])&255]^(c>>>8);return(c^0xFFFFFFFF)>>>0}
function zip(files){const E=new TextEncoder(),parts=[],cd=[];let off=0;
 for(const[name,data]of files){const nm=E.encode(name),c=crc(data),h=new DataView(new ArrayBuffer(30)),z=new DataView(new ArrayBuffer(46));
  [[0,0x04034b50,4],[4,20,2],[6,0x800,2],[8,0,2],[10,0,2],[12,0x21,2],[14,c,4],[18,data.length,4],[22,data.length,4],[26,nm.length,2],[28,0,2]].forEach(([o,v,s])=>s===4?h.setUint32(o,v,true):h.setUint16(o,v,true));
  [[0,0x02014b50,4],[4,20,2],[6,20,2],[8,0x800,2],[10,0,2],[12,0,2],[14,0x21,2],[16,c,4],[20,data.length,4],[24,data.length,4],[28,nm.length,2],[42,off,4]].forEach(([o,v,s])=>s===4?z.setUint32(o,v,true):z.setUint16(o,v,true));
  parts.push(h,nm,data);cd.push(z,nm);off+=30+nm.length+data.length}
 const cs=cd.reduce((a,p)=>a+p.byteLength,0),e=new DataView(new ArrayBuffer(22));
 e.setUint32(0,0x06054b50,true);e.setUint16(8,files.length,true);e.setUint16(10,files.length,true);e.setUint32(12,cs,true);e.setUint32(16,off,true);
 return new Blob([...parts,...cd,e],{type:"application/zip"})}
$("zip").onclick=()=>{const E=new TextEncoder(),files=[["meta.json",E.encode(JSON.stringify(D.meta,null,1))],
 ["events.jsonl",E.encode(D.events.map(e=>JSON.stringify(e)).join("\n")+"\n")],
 ["logs.txt",E.encode(D.events.filter(e=>e.kind==="log").map(e=>e.t.toFixed(3)+" "+e.src+": "+e.text).join("\n")+"\n")],
 ["markers.txt",E.encode(M.filter(e=>e.kind!=="log").map(e=>e.t.toFixed(3)+" "+e.kind+" "+txt(e)).join("\n")+"\n")],
 ["notes.txt",E.encode(`cursor ${cur.toFixed(2)} s\n`+$("notes").value+"\n")]];
 const i=$("img").dataset.i;if(i!==undefined)files.push([`frame-${cur.toFixed(2)}s.png`,Uint8Array.from(atob(D.frames[i][1]),ch=>ch.charCodeAt(0))]);
 const a=document.createElement("a");a.href=URL.createObjectURL(zip(files));a.download=D.name+"-bugreport.zip";document.body.appendChild(a);a.click();a.remove()};
seek(0);
</script></body></html>
"""


# ---------------------------------------------------------------- inputrec ----
BTN_BITS = ((0x1, "select"), (0x8, "start"), (0x10, "up"), (0x20, "right"), (0x40, "down"), (0x80, "left"),
            (0x100, "l"), (0x200, "r"), (0x1000, "triangle"), (0x2000, "circle"), (0x4000, "cross"), (0x8000, "square"))
STICK_DZ, STICK_STEP, SWIPE_PX, HOLD_MAX = 24, 24, 16, 5000


def dump(c):
    """-> (events [(ms, btn, lx, ly, rx, ry, tx|None, ty|None)], end_ms, header dict) over all pages."""
    import vr_test
    ev, frm, end, head = [], 0, 0, {}
    for _ in range(1000):
        lines = c.text(f"inputrec dump {frm}").splitlines()
        if not lines or not lines[0].startswith("inputrec_dump "):
            raise SessionError(f"unexpected dump reply: {lines[:1]}")
        head = vr_test.kv(lines[0])
        for ln in lines[1:]:
            p = ln.split()
            if len(p) not in (6, 8):
                raise SessionError(f"bad dump line {ln!r}")
            v = [int(p[0]), int(p[1], 16)] + [int(x) for x in p[2:6]]
            ev.append(tuple(v + ([int(p[6]), int(p[7])] if len(p) == 8 else [None, None])))
        nxt, n, end = int(head["next"]), int(head["events"]), int(head["end_ms"])
        if nxt >= n or nxt == frm:
            break
        frm = nxt
    return ev, max([end] + [e[0] for e in ev]), head


def _axis(v):
    return max(-127, min(127, v - 128))


def _chunks(t_ms, dur, fmt, lo=1):
    """Split a hold longer than the plugin's 5000 ms max into back-to-back commands."""
    out = []
    while dur > 0:
        d = min(dur, HOLD_MAX)
        out.append((t_ms, fmt(max(lo, d))))
        t_ms, dur = t_ms + d, dur - d
    return out


def to_macro(ev, end_ms):
    """Run-length events -> sorted [(t_ms, command)] for `replay`.
    ponytail: the plugin's btn/stick/swipe block for their hold, so overlapping inputs (stick held while a
    button is pressed) replay one after another; real chords of buttons are kept (one btn a+b)."""
    out, ends = [], [e[0] for e in ev[1:]] + [end_ms]
    # buttons: one segment per distinct non-zero mask of known buttons
    seg = None
    for e, stop in zip(ev, ends):
        names = "+".join(n for b, n in BTN_BITS if e[1] & b)
        if seg and seg[1] == names:
            seg[2] = stop
            continue
        if seg and seg[1]:
            out += _chunks(seg[0], seg[2] - seg[0], lambda d, n=seg[1]: f"btn {n} {d}")
        seg = [e[0], names, stop]
    if seg and seg[1]:
        out += _chunks(seg[0], seg[2] - seg[0], lambda d, n=seg[1]: f"btn {n} {d}")
    # sticks: active = off-centre beyond STICK_DZ; a new segment when it moves more than STICK_STEP
    for side, ix in (("l", 2), ("r", 4)):
        seg = None
        for e, stop in zip(ev, ends):
            x, y = _axis(e[ix]), _axis(e[ix + 1])
            act = max(abs(x), abs(y)) > STICK_DZ
            if seg and act and max(abs(x - seg[1]), abs(y - seg[2])) <= STICK_STEP:
                seg[3] = stop
                continue
            if seg:
                out += _chunks(seg[0], seg[3] - seg[0], lambda d, s=seg: f"stick {side} {s[1]} {s[2]} {d}")
            seg = [e[0], x, y, stop] if act else None
        if seg:
            out += _chunks(seg[0], seg[3] - seg[0], lambda d, s=seg: f"stick {side} {s[1]} {s[2]} {d}")
    # front touch: one contact = consecutive events with a point; moved >= SWIPE_PX (960x544 space) -> swipe
    con = None
    for e, stop in zip(ev + [(end_ms, 0, 128, 128, 128, 128, None, None)], ends + [end_ms]):
        if e[6] is not None:
            p = (min(959, e[6] // 2), min(543, e[7] // 2))
            con = [con[0], con[1], p, stop] if con else [e[0], p, p, stop]
            continue
        if con:
            (x1, y1), (x2, y2), d = con[1], con[2], con[3] - con[0]
            if abs(x2 - x1) + abs(y2 - y1) >= SWIPE_PX:
                out.append((con[0], f"swipe {x1} {y1} {x2} {y2} {max(32, min(HOLD_MAX, d))}"))
            else:
                out += _chunks(con[0], d, lambda d, x=x1, y=y1: f"touch {x} {y} {d}")
            con = None
    out.sort(key=lambda r: r[0])
    return out


def write_macro(rows, path):
    with open(path, "w", encoding="utf-8") as f:
        for t, line in rows:
            f.write(f"{t / 1000:.3f} {line}\n")


def record_from_vita(c, path, secs=None, out=print, sleep=time.sleep):
    if secs is not None:
        out(c.ok("inputrec start"))
        out(f"recording the Vita's controller for {secs:g}s: play now")
        try:
            sleep(secs)
        except KeyboardInterrupt:
            out("stopping early")
    st = c.ok("inputrec stop")
    out(st)
    ev, end, _ = dump(c)
    rows = to_macro(ev, end)
    write_macro(rows, path)
    k = {}
    for w in st.split():
        a, _, b = w.partition("=")
        k[a] = b
    out(f"saved {path}: {len(rows)} commands from {len(ev)} events over {end / 1000:.1f}s")
    if k.get("samples", "0") != "0" and k.get("intercepted") == k.get("samples"):
        out("note: every sample was 'intercepted': another app had the input focus, the plugin (in SceShell) "
            "cannot see a game's input")
    return rows


# --------------------------------------------------------------------- CLI ----
def run(c, cmd, rest, out=print):
    try:
        _run(c, cmd, rest, out)
    except SessionError as e:
        raise vr.RemoteError(str(e))


def _run(c, cmd, rest, out):
    if cmd == "session":
        sub = rest[0] if rest else ""
        if sub == "record":
            o, pos = _opts(rest[1:], {"--secs": None, "--out": None, "--fps": "2", "--scale": "4", "--tick": "1",
                                      "--net-every": "5", "--macro": None, "--speed": "1", "--app": None,
                                      "--no-stream": False})
            if pos or o["--scale"] not in ("1", "2", "4", "8") or not 1 <= int(o["--fps"]) <= 30:
                raise SessionError("usage: session record [--secs N] [--out DIR] [--fps 1-30] [--scale 1|2|4|8] "
                                   "[--tick s] [--net-every K] [--macro FILE [--speed X]] [--app TID] [--no-stream]")
            m = o["--macro"]
            if m and not os.path.isfile(m):
                m = os.path.join(vr_paths.data_dir(), "macros", f"{m}.txt")
                if not os.path.isfile(m):
                    raise SessionError(f"macro not found: {o['--macro']}")
            record(c, connector(c), float(o["--secs"]) if o["--secs"] else None, o["--out"], int(o["--fps"]),
                   int(o["--scale"]), float(o["--tick"]), int(o["--net-every"]), m, float(o["--speed"]), o["--app"],
                   not o["--no-stream"], out)
        elif sub == "report":
            o, pos = _opts(rest[1:], {"--out": None, "--max-frames": "600"})
            if len(pos) != 1:
                raise SessionError("usage: session report DIR [--out FILE.html] [--max-frames N]")
            out(f"saved {report(pos[0], o['--out'], int(o['--max-frames']))}")
        else:
            raise SessionError("usage: session record [...] | session report DIR [--out FILE.html]")
    elif cmd == "inputrec":
        if rest[:1] == ["dump"]:
            o, pos = _opts(rest[1:], {"--out": None})
            ev, end, _ = dump(c)
            text = "".join(" ".join(str(v) if i != 1 else f"{v:x}" for i, v in enumerate(e) if v is not None) + "\n"
                           for e in ev) + f"end {end}\n"
            if o["--out"]:
                with open(o["--out"], "w", encoding="utf-8") as f:
                    f.write(text)
                out(f"saved {o['--out']} ({len(ev)} events, {end / 1000:.1f}s)")
            else:
                out(text, end="")
        elif len(rest) == 1 and rest[0] in ("start", "stop", "status", "clear"):
            out(c.ok(f"inputrec {rest[0]}"))
        else:
            raise SessionError("usage: inputrec start|stop|status|clear | inputrec dump [--out FILE]")
    elif cmd == "record-from-vita":
        o, pos = _opts(rest, {"--secs": None})
        if len(pos) != 1:
            raise SessionError("usage: record-from-vita FILE [--secs N]")
        record_from_vita(c, pos[0], float(o["--secs"]) if o["--secs"] else None, out)


# ---------------------------------------------------------------- selftest ----
def selftest(c, fake):
    import tempfile, zipfile
    # converter: cross held 200 ms, chord, stick, tap, swipe, a hold > 5 s split, intercepted-only ignored
    ev = [(0, 0, 128, 128, 128, 128, None, None), (100, 0x4000, 128, 128, 128, 128, None, None),
          (300, 0x4000 | 0x100, 128, 128, 128, 128, None, None), (400, 0, 128, 128, 128, 128, None, None),
          (500, 0, 255, 128, 128, 128, None, None), (600, 0, 250, 130, 128, 128, None, None),
          (900, 0, 128, 128, 128, 128, 200, 300), (950, 0, 128, 128, 128, 128, 204, 302),
          (1000, 0, 128, 128, 128, 128, None, None), (1100, 0, 128, 128, 128, 128, 100, 100),
          (1200, 0, 128, 128, 128, 128, 400, 100), (1300, 0x10000, 128, 128, 128, 128, None, None),
          (1400, 0x8, 128, 128, 128, 128, None, None)]
    rows = to_macro(ev, 7400)
    assert rows == [(100, "btn cross 200"), (300, "btn l+cross 100"), (500, "stick l 127 0 400"),
                    (900, "touch 100 150 100"), (1100, "swipe 50 50 200 50 200"),
                    (1400, "btn start 5000"), (6400, "btn start 1000")], rows
    with tempfile.TemporaryDirectory() as d:
        mac = os.path.join(d, "m.txt")
        write_macro(rows[:2], mac)
        assert open(mac).read() == "0.100 btn cross 200\n0.300 btn l+cross 100\n"
        # inputrec CLI + paged dump against FakeVita
        lines = []
        out = lambda *a, end="\n": lines.append(" ".join(map(str, a)) + end)
        run(c, "inputrec", ["start"], out)
        run(c, "record-from-vita", [os.path.join(d, "v.txt")], out)
        got = open(os.path.join(d, "v.txt")).read()
        assert got == "0.100 btn cross 200\n0.400 touch 100 150 100\n", got
        assert any("intercepted" not in l and l.startswith("saved") for l in lines), lines
        run(c, "inputrec", ["dump"], out)
        assert lines[-1].endswith("end 600\n") and "400 0 128 128 128 128 200 300\n" in lines[-1], lines[-1]
        # session record (stream + sampler + macro) -> report
        fake.crash_extra = b""
        sd = os.path.join(d, "sess")
        write_macro([(100, "btn cross 50"), (300, "touch 10 10 50")], mac)
        threading.Timer(0.6, lambda: setattr(fake, "crash_extra", b"psp2core-new.psp2dmp 1 x\n")).start()
        record(c, connector(c), secs=1.6, outdir=sd, fps=5, tick=0.2, net_every=2, macro=mac, out=_quiet)
        meta, ev = load(sd)
        kinds = {e["kind"] for e in ev}
        assert {"frame", "sample", "rtt", "input", "crash"} <= kinds, kinds
        assert meta["frames"] >= 1 and os.path.isfile(os.path.join(sd, "frames", "00000.png"))
        assert [e["line"] for e in ev if e["kind"] == "input"][:2] == ["btn cross 50", "touch 10 10 50"]
        assert not [e for e in ev if e["kind"] == "error"], [e for e in ev if e["kind"] == "error"]
        with open(os.path.join(sd, "events.jsonl"), "a") as f:     # injected spike + hostile log text + torn line
            f.write(json.dumps({"t": 1.0, "kind": "sample", "avg_ms": 16.7, "worst_ms": 120.0}) + "\n")
            f.write(json.dumps({"t": 1.1, "kind": "log", "src": "log", "text": "</script><b>x"}) + "\n{\"t\": 1.2, \"ki")
        p = report(sd)
        h = open(p, encoding="utf-8").read()
        assert h.count("</script>") == 2 and "<\\/script><b>x" in h and "cdn" not in h.lower() and "http://" not in h.replace("http://www.w3.org/2000/svg", "")
        data = json.loads(h.split('type="application/json">', 1)[1].split("</script>", 1)[0])
        assert data["frames"] and any(e["kind"] == "hitch" for e in data["events"]), data["events"][-3:]
    print("vr_session selftest OK: macro converter (chords, sticks, tap/swipe, >5 s split), inputrec dump paging + "
          "record-from-vita, session record (stream/sampler/macro/crash) -> self-contained report with hitch flag")


def _quiet(*a, **k):
    pass


if __name__ == "__main__":
    print(__doc__)
