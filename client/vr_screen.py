"""vr_screen: live view, latency probe and screen checks for vita_remote.py (stdlib only).

  stream [fps] [scale] | live [fps] [scale] [--seconds N] [--dir D] [--every N] [--window]
        continuous delta-coded frames (default 10 fps, scale 2 = 240x136). Prints an FPS/KB/s
        counter, keeps D/latest.png fresh, saves every Nth frame as D/NNNNN.png (--every),
        --window opens a tkinter viewer if tkinter exists. Ctrl-C / --seconds ends it.
  latency <btn> [--runs N] [--fps F] [--scale S] [--threshold T]
        presses the button via the open stream and times press -> first changed frame
        (resolution = 1 frame period; includes the 50 ms hold).
  wait-for-screen <ref.ppm|png> [--timeout s=30] [--threshold t=4] [--region x,y,w,h]
        polls `shot` until mean abs diff (0-255) vs ref <= t. Exit 0 match, 1 timeout.
  imgdiff a b [--threshold t=2] [--region x,y,w,h] [--tol n=8]
        prints mean_abs and pct_changed (pixels with a channel off by > tol). Exit 0 if
        mean_abs <= t, 1 if not, 2 on size mismatch/unreadable file.
Images are PPM P6 or non-interlaced 8-bit PNG; compared at their own size (shots are 480x272).
Wire format of the stream: see plugin/user/stream_enc.h.
"""
import argparse, operator, os, struct, sys, time, zlib


class ScreenError(Exception):
    pass


# ------------------------------------------------------------------ images ----
def _ppm(data):
    parts, pos = [], 0
    while len(parts) < 4:                      # magic w h maxval, '#' comments allowed
        while data[pos:pos + 1].isspace():
            pos += 1
        if data[pos:pos + 1] == b"#":
            pos = data.index(b"\n", pos)
            continue
        end = pos
        while end < len(data) and not data[end:end + 1].isspace():
            end += 1
        parts.append(data[pos:end])
        pos = end
    if parts[0] != b"P6" or parts[3] != b"255":
        raise ScreenError("only P6 maxval 255 PPM supported")
    w, h = int(parts[1]), int(parts[2])
    raw = data[pos + 1:]
    if len(raw) != w * h * 3:
        raise ScreenError("PPM size mismatch")
    return w, h, raw


def _png(data):
    pos, idat, hdr = 8, [], None
    while pos < len(data):
        n, t = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        pos += 12 + n
        if t == b"IHDR":
            hdr = struct.unpack(">IIBBBBB", body)
        elif t == b"IDAT":
            idat.append(body)
    w, h, depth, ctype, _, _, inter = hdr
    ch = {0: 1, 2: 3, 4: 2, 6: 4}.get(ctype)
    if depth != 8 or inter or ch is None:
        raise ScreenError("PNG must be 8-bit, non-interlaced, gray/RGB/RGBA")
    raw = zlib.decompress(b"".join(idat))
    stride, out, prev = w * ch, bytearray(), bytearray(w * ch)
    for y in range(h):
        f = raw[y * (stride + 1)]
        row = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if len(row) != stride or f > 4:
            raise ScreenError("corrupt PNG data")
        for i in (range(stride) if f else ()):    # filter 0 (what our encoders write): no per-byte work
            a = row[i - ch] if i >= ch else 0
            b = prev[i]
            c = prev[i - ch] if i >= ch else 0
            if f == 1: row[i] = (row[i] + a) & 255
            elif f == 2: row[i] = (row[i] + b) & 255
            elif f == 3: row[i] = (row[i] + ((a + b) >> 1)) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                row[i] = (row[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        out += row
        prev = row
    if ch == 3:
        return w, h, bytes(out)
    g = out[0::ch] if ch < 3 else None          # gray / gray+alpha -> grey level
    px = bytearray(w * h * 3)
    if g is not None:
        px[0::3] = px[1::3] = px[2::3] = g
    else:                                       # RGBA: drop alpha
        px[0::3], px[1::3], px[2::3] = out[0::4], out[1::4], out[2::4]
    return w, h, bytes(px)


def read_image(src):
    """path or bytes -> (w, h, rgb bytes)"""
    if isinstance(src, (bytes, bytearray)):
        data = src
    else:
        with open(src, "rb") as f:
            data = f.read()
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return _png(data)
        if data[:2] == b"P6":
            return _ppm(data)
    except (struct.error, IndexError, TypeError, ValueError, zlib.error) as e:   # truncated/odd file
        raise ScreenError(f"corrupt image: {e}")
    raise ScreenError("not a PPM(P6) or PNG file")


def parse_region(s):
    """'x,y,w,h' or a 4-sequence -> validated tuple; None/empty -> None (whole image)."""
    if not s:
        return None
    try:
        x, y, w, h = map(int, s.split(",") if isinstance(s, str) else s)
    except (ValueError, TypeError):
        raise ScreenError("region must be x,y,w,h")
    if x < 0 or y < 0 or w <= 0 or h <= 0:
        raise ScreenError("bad region")
    return x, y, w, h


def crop(img, region):
    w, h, raw = img
    if not region:
        return img
    x, y, rw, rh = region
    if x + rw > w or y + rh > h:
        raise ScreenError(f"region outside {w}x{h} image")
    return rw, rh, b"".join(raw[((y + r) * w + x) * 3:((y + r) * w + x + rw) * 3] for r in range(rh))


def diff(a, b, tol=8):
    """(mean_abs 0-255, pct_changed 0-100) of two (w,h,rgb) images of equal size."""
    if a[:2] != b[:2]:
        raise ScreenError(f"size mismatch {a[0]}x{a[1]} vs {b[0]}x{b[1]}")
    ra, rb = a[2], b[2]
    if ra == rb:
        return 0.0, 0.0
    d = bytes(map(abs, map(operator.sub, ra, rb)))
    mean = sum(d) / len(d)
    ch = sum(1 for x, y, z in zip(d[0::3], d[1::3], d[2::3]) if x > tol or y > tol or z > tol)
    return mean, 100.0 * ch / (a[0] * a[1])


def imgdiff_main(argv, out=print):
    ap = argparse.ArgumentParser(prog="imgdiff")
    ap.add_argument("a"); ap.add_argument("b")
    ap.add_argument("--threshold", type=float, default=2.0)
    ap.add_argument("--region"); ap.add_argument("--tol", type=int, default=8)
    n = ap.parse_args(argv)
    try:
        reg = parse_region(n.region) if n.region else None
        m, p = diff(crop(read_image(n.a), reg), crop(read_image(n.b), reg), n.tol)
    except (ScreenError, OSError, ValueError, zlib.error) as e:
        out(f"imgdiff: {e}")
        return 2
    out(f"mean_abs={m:.3f} pct_changed={p:.3f} {'SAME' if m <= n.threshold else 'DIFFERENT'}")
    return 0 if m <= n.threshold else 1


def wait_for_screen(c, ref, timeout=30.0, threshold=4.0, region=None, fb=None, out=print, poll=0.3):
    refimg = crop(read_image(ref), region)
    end, best = time.monotonic() + timeout, None
    while True:
        m, _ = diff(crop(read_image(c.shot(fb)), region), refimg)
        best = m if best is None else min(best, m)
        if m <= threshold:
            out(f"screen matched (mean_abs={m:.2f})")
            return m
        if time.monotonic() >= end:
            raise ScreenError(f"timeout: screen never matched (closest mean_abs={best:.2f} > {threshold})")
        time.sleep(poll)


# ------------------------------------------------------------------ stream ----
def apply_delta(frame, payload):
    """Apply a stream_enc.h payload to bytearray `frame` in place."""
    i, o, n = 0, 0, len(payload)
    while i < n:
        c = payload[i]; i += 1
        if c < 0x80:
            c += 1
            if o + c > len(frame) or i + c > n: raise ScreenError("corrupt frame")
            frame[o:o + c] = payload[i:i + c]; i += c; o += c
        elif c < 0xFF:
            o += c - 0x7F
        else:
            if i + 2 > n: raise ScreenError("corrupt frame")
            o += payload[i] | payload[i + 1] << 8; i += 2
        if o > len(frame): raise ScreenError("corrupt frame")


class Stream:
    """Owns the connection while active. events: ('frame', changed) / ('line', text)."""

    def __init__(self, c, fps=10, scale=2):
        r = c.cmd(f"stream {fps} {scale}").split()
        if len(r) != 5 or r[0] != "stream":
            raise ScreenError(" ".join(r))
        self.c, self.w, self.h = c, int(r[1]), int(r[2])
        self.frame = bytearray(self.w * self.h * 3)
        self.bytes = 0

    def send(self, text):
        self.c.f.write(text.encode() + b"\n")
        self.c.f.flush()

    def event(self):
        f = self.c.f
        t = f.read(1)
        if not t:
            raise ScreenError("connection closed")
        if t == b"F":
            hdr = f.read(5)
            if len(hdr) != 5: raise ScreenError("short frame header")
            n = struct.unpack("<I", hdr[1:])[0]
            if n > len(self.frame) * 2 + 64: raise ScreenError("bad frame length")
            p = f.read(n)
            if len(p) != n: raise ScreenError("short frame")
            apply_delta(self.frame, p)
            self.bytes += n + 6
            return "frame", n > 0
        return "line", (t + f.readline()).decode("utf-8", "replace").rstrip("\r\n")

    def stop(self):
        self.send("stream stop")
        while True:
            k, v = self.event()
            if k == "line" and v.startswith(("ok stream", "err")):
                return v

    def ppm(self):
        return b"P6\n%d %d\n255\n" % (self.w, self.h) + bytes(self.frame)


def write_png(rgb, w, h, path, level=1):
    rows = b"".join(b"\0" + rgb[y * w * 3:(y + 1) * w * 3] for y in range(h))
    ch = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    with open(path + ".tmp", "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + ch(b"IDAT", zlib.compress(rows, level)) + ch(b"IEND", b""))
    os.replace(path + ".tmp", path)


def live(c, fps=10, scale=2, seconds=0, outdir="frames", every=0, window=False, out=print):
    s = Stream(c, fps, scale)
    os.makedirs(outdir, exist_ok=True)
    win = None
    if window:
        try:
            import tkinter
            win = tkinter.Tk(); win.title("vita")
            lab = tkinter.Label(win); lab.pack()
        except Exception as e:
            out(f"no window ({e}); writing files only")
    n = saved = 0
    t0 = tl = time.monotonic()
    nl = 0
    try:
        while not seconds or time.monotonic() - t0 < seconds:
            k, v = s.event()
            if k != "frame":
                continue
            n += 1
            now = time.monotonic()
            if v or n == 1:
                if now - tl >= 0.25 or n == 1 or every:    # latest.png at <=4 Hz
                    write_png(bytes(s.frame), s.w, s.h, os.path.join(outdir, "latest.png"))
                if win:
                    import tkinter
                    img = tkinter.PhotoImage(data=s.ppm()).zoom(2)
                    lab.configure(image=img); lab.image = img; win.update()
            if every and n % every == 0:
                write_png(bytes(s.frame), s.w, s.h, os.path.join(outdir, f"{saved:05d}.png")); saved += 1
            if now - tl >= 1.0:
                out(f"{(n - nl) / (now - tl):.1f} fps  {s.w}x{s.h}  {s.bytes / 1024 / (now - t0):.0f} KB/s avg")
                tl, nl = now, n
    except KeyboardInterrupt:
        pass
    finally:
        try:
            s.stop()
        except (ScreenError, OSError):
            pass
    out(f"{n} frames in {time.monotonic() - t0:.1f}s")


def latency(c, btn, runs=5, fps=30, scale=4, threshold=1.0, out=print):
    s = Stream(c, fps, scale)
    res = []
    try:
        def settle(sec):                      # drain frames until `sec` without change
            quiet = time.monotonic()
            while time.monotonic() - quiet < sec:
                k, v = s.event()
                if k == "frame" and v:
                    quiet = time.monotonic()
        settle(1.0)
        for _ in range(runs):
            base = (s.w, s.h, bytes(s.frame))
            t0 = time.perf_counter()
            s.send(f"btn {btn} 50")
            ack = pic = None
            while pic is None:
                k, v = s.event()
                now = time.perf_counter() - t0
                if k == "line" and ack is None:
                    ack = now
                    if v.startswith("err"): raise ScreenError(v)
                elif k == "frame" and v and diff(base, (s.w, s.h, bytes(s.frame)))[0] > threshold:
                    pic = now
                if now > 5: raise ScreenError("no picture change within 5 s (button had no visible effect?)")
            res.append(pic)
            out(f"press->ack {ack * 1000 if ack else float('nan'):.0f} ms, press->picture {pic * 1000:.0f} ms")
            settle(1.0)
    finally:
        try:
            s.stop()
        except (ScreenError, OSError):
            pass
    res.sort()
    if res:
        out(f"latency over {len(res)} runs: min {res[0]*1000:.0f} median {res[len(res)//2]*1000:.0f} "
            f"max {res[-1]*1000:.0f} ms (frame period {1000 // fps} ms)")
    return res


def run(c, cmd, rest, fb=None, out=print):
    ap = argparse.ArgumentParser(prog=cmd)
    ap.add_argument("pos", nargs="*")
    ap.add_argument("--timeout", type=float, default=30); ap.add_argument("--threshold", type=float)
    ap.add_argument("--region"); ap.add_argument("--seconds", type=float, default=0)
    ap.add_argument("--dir", default="frames"); ap.add_argument("--every", type=int, default=0)
    ap.add_argument("--window", action="store_true"); ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--fps", type=int, default=30); ap.add_argument("--scale", type=int, default=4)
    a = ap.parse_args(rest)
    try:
        if cmd == "wait-for-screen":
            if len(a.pos) != 1: raise ScreenError("usage: wait-for-screen <ref> [--timeout s] [--threshold t] [--region x,y,w,h]")
            wait_for_screen(c, a.pos[0], a.timeout, 4.0 if a.threshold is None else a.threshold,
                            parse_region(a.region) if a.region else None, fb, out)
        elif cmd == "latency":
            if len(a.pos) != 1: raise ScreenError("usage: latency <btn> [--runs N] [--fps F] [--scale S]")
            latency(c, a.pos[0], a.runs, a.fps, a.scale, 1.0 if a.threshold is None else a.threshold, out)
        else:  # live / stream
            if a.pos[:1] == ["stop"]:
                out(c.ok("stream stop")); return
            fps = int(a.pos[0]) if a.pos else 10
            scale = int(a.pos[1]) if len(a.pos) > 1 else 2
            live(c, fps, scale, a.seconds, a.dir, a.every, a.window, out)
    except ValueError as e:
        raise ScreenError(str(e))


# ---------------------------------------------------------------- selftest ----
def _encode(prev, cur):                       # python twin of stream_enc.h (simple, correct)
    out, i, n = bytearray(), 0, len(cur)
    while i < n:
        j = i
        while j < n and cur[j] == prev[j]: j += 1
        if j == n: break
        run = j - i
        while run:
            k = min(run, 65535)
            out += bytes([0x7F + k]) if k <= 127 else bytes([0xFF, k & 255, k >> 8])
            run -= k
        e = j
        while e < n and e - j < 128 and (cur[e] != prev[e]):
            e += 1
        out += bytes([e - j - 1]) + cur[j:e]
        i = e
    return bytes(out)


def _png_regressions():
    """filters 1-4, RGBA/gray/gray+alpha conversion, truncated inputs -> ScreenError (not struct.error)."""
    def png(w, h, ctype, ch, px):
        rows, prev = b"", bytes(w * ch)
        for y in range(h):
            cur, f = px[y * w * ch:(y + 1) * w * ch], y % 5
            enc = bytearray()
            for i in range(w * ch):
                a = cur[i - ch] if i >= ch else 0
                b, c = prev[i], (prev[i - ch] if i >= ch else 0)
                p = a + b - c
                pr = a if abs(p - a) <= abs(p - b) and abs(p - a) <= abs(p - c) else b if abs(p - b) <= abs(p - c) else c
                enc.append((cur[i] - (0, a, b, (a + b) >> 1, pr)[f]) & 255)
            rows += bytes([f]) + bytes(enc)
            prev = cur
        ck = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
        return (b"\x89PNG\r\n\x1a\n" + ck(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, ctype, 0, 0, 0))
                + ck(b"IDAT", zlib.compress(rows)) + ck(b"IEND", b""))
    w, h = 7, 6
    src = bytes((i * 37 + 11) & 255 for i in range(w * h * 4))
    assert read_image(png(w, h, 6, 4, src)) == (w, h, bytes(v for i, v in enumerate(src) if i % 4 != 3))
    assert read_image(png(w, h, 2, 3, src[:w * h * 3])) == (w, h, src[:w * h * 3])
    assert read_image(png(w, h, 0, 1, src[:w * h])) == (w, h, bytes(v for v in src[:w * h] for _ in range(3)))
    assert read_image(png(w, h, 4, 2, src[:w * h * 2])) == (w, h, bytes(v for v in src[:w * h * 2:2] for _ in range(3)))
    good = png(w, h, 2, 3, src[:w * h * 3])
    for bad in (good[:20], good[:8] + b"\0\0\0\x05IDAT", b"P6\n4 x\n255\n", b"P6\n"):
        try:
            read_image(bad); raise AssertionError(f"accepted {bad[:12]!r}")
        except ScreenError:
            pass
    for bad in (bytes([0xFF, 1]), bytes([5, 1])):      # truncated long skip / literal run
        try:
            apply_delta(bytearray(16), bad); raise AssertionError("corrupt delta accepted")
        except ScreenError:
            pass
    import io
    st = Stream.__new__(Stream)
    st.c, st.frame = type("C", (), {"f": io.BytesIO(b"F\0\1")})(), bytearray(16)
    try:
        st.event(); raise AssertionError("short frame header accepted")
    except ScreenError:
        pass


def selftest():
    import socket, tempfile, threading
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import vita_remote as vr
    f = bytearray(16)
    apply_delta(f, bytes([2, 1, 2, 3, 0x86, 0, 9]))        # golden vector from plugin/test/stream_test.c
    assert f == bytearray([1, 2, 3] + [0] * 7 + [9] + [0] * 5)
    W, H = 60, 34
    pic = [bytearray(bytes((x * 3 + y) & 255 for y in range(1) for x in range(W * H * 3)))]
    state = {"pic": 0, "log": []}
    frames = [bytes(pic[0]), bytes(255 - b for b in pic[0])]
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)

    def serve():
        cs, _ = srv.accept()
        f = cs.makefile("rwb")
        f.readline(); f.write(b"ok\n"); f.flush()
        cs.settimeout(0.02)
        prev, streaming, flip_at = bytes(W * H * 3), False, None
        buf = b""
        while True:
            try:
                d = cs.recv(256)
                if not d: return
                buf += d
            except socket.timeout:
                pass
            except OSError:
                return
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                av = line.decode().split()
                if av[0] == "shot":
                    ppm = b"P6\n480 272\n255\n" + bytes([state["pic"] * 100]) * (480 * 272 * 3)
                    f.write(b"ppm %d\n" % len(ppm) + ppm)
                elif av[0] == "stream" and av[1] != "stop":
                    streaming = True; f.write(b"stream %d %d 30 8\n" % (W, H))
                elif av[0] == "stream":
                    streaming = False; f.write(b"ok stream stopped\n")
                elif av[0] == "btn":
                    f.write(b"ok\n"); flip_at = time.monotonic() + 0.08
                elif av[0] == "quit":
                    f.write(b"bye\n"); f.flush(); return
                f.flush()
            if flip_at and time.monotonic() >= flip_at:
                state["pic"] ^= 1; flip_at = None
            if streaming:
                cur = frames[state["pic"]]
                p = _encode(prev, cur); prev = cur
                f.write(b"F\0" + struct.pack("<I", len(p)) + p); f.flush()
                time.sleep(0.03)
    threading.Thread(target=serve, daemon=True).start()
    c = vr.Client("127.0.0.1", "t", port=srv.getsockname()[1], timeout=5)
    lines = []
    out = lambda *a, end="\n": lines.append(" ".join(map(str, a)))
    with tempfile.TemporaryDirectory() as d:
        live(c, 30, 8, 0.4, os.path.join(d, "fr"), 3, False, out)
        w, h, raw = read_image(os.path.join(d, "fr", "latest.png"))
        assert (w, h) == (W, H) and raw in frames, "live frame mismatch"
        assert os.path.exists(os.path.join(d, "fr", "00000.png"))
        res = latency(c, "cross", 2, 30, 8, 1.0, out)
        assert len(res) == 2 and all(0.05 < r < 1.0 for r in res), res
        # screen checks vs fake shots (grey level = pic*100)
        grey = lambda v: b"P6\n480 272\n255\n" + bytes([v]) * (480 * 272 * 3)
        a, b_, e = (os.path.join(d, n) for n in ("a.ppm", "b.ppm", "e.ppm"))
        open(a, "wb").write(grey(0)); open(b_, "wb").write(grey(100))
        state["pic"] = 0
        assert wait_for_screen(c, a, 1, 4, None, None, out) == 0
        try:
            wait_for_screen(c, b_, 0.5, 4, None, None, out, poll=0.1); raise AssertionError("no timeout")
        except ScreenError as ex:
            assert "timeout" in str(ex)
        assert imgdiff_main([a, a], out) == 0 and imgdiff_main([a, b_], out) == 1
        assert "pct_changed=100.000" in lines[-1] and "mean_abs=100.000" in lines[-1]
        open(e, "wb").write(b"P6\n2 2\n255\n" + bytes(12))
        assert imgdiff_main([a, e], out) == 2
        assert imgdiff_main([a, b_, "--region", "0,0,10,10", "--threshold", "150"], out) == 0
        write_png(bytes(range(60)) * 1, 5, 4, e)                 # png round trip incl. filters=0
        assert read_image(e) == (5, 4, bytes(range(60)))
        _png_regressions()
    c.cmd("quit"); c.close(); srv.close()
    print("vr_screen selftest OK: delta golden, live, latency, wait-for-screen, imgdiff")
