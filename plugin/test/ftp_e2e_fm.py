#!/usr/bin/env python3
"""Regression for the fw 3.65 FTP hang (web file manager write sequence left the FTP thread blocked forever:
`ftp off` -> "still stopping", client=1, listener dead). Real ftp.c (ftp_test) run with FTP_SHIM_NO_TIMEO=1:
SO_RCVTIMEO/SO_SNDTIMEO are accepted but never fire, as observed on hardware, so any blocking socket call hangs.
Test build timeouts (run.sh): data accept 2 s, stall 2 s, idle 6 s, preempt 1 s.
Usage: FTP_SHIM_NO_TIMEO=1 ftp_e2e_fm.py <ftp_test binary> <root dir>"""
import base64, ftplib, io, os, socket, struct, subprocess, sys, threading, time

BIN, ROOT = sys.argv[1], sys.argv[2]
TOKEN = "0123456789abcdef0123456789abcdef"
os.makedirs(os.path.join(ROOT, "ux0/data"), exist_ok=True)
os.makedirs(os.path.join(ROOT, "ur0/tai"), exist_ok=True)
proc = subprocess.Popen([BIN, ROOT, TOKEN], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, text=True, bufsize=1)
plock = threading.Lock()


def cmd(c):
    with plock:
        proc.stdin.write(c + "\n"); proc.stdin.flush()
        return proc.stdout.readline().strip()


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def start():
    r = cmd(f"on {free_port()} idle=5"); assert r.startswith("ok ftp port="), r
    return int(r.split("port=")[1].split()[0])


def login(timeout=8):
    f = ftplib.FTP(); f.connect("127.0.0.1", PORT, timeout=timeout); f.login("pv", TOKEN); return f


def off_fast(what):
    t0 = time.time(); r = cmd("off"); dt = time.time() - t0
    assert r == "ok ftp off" and dt < 4, (what, r, round(dt, 2))
    assert cmd("status").startswith("ftp state=off"), what
    assert cmd("sessions") == "sessions=0", (what, "awake session leaked")
    assert cmd("blocks") == "blocks=0", (what, "buffer not freed")
    s = socket.socket()
    try:
        s.connect(("127.0.0.1", PORT)); raise AssertionError(what + ": port still open after off")
    except ConnectionRefusedError:
        pass
    s.close()


def rst(*socks):                       # abrupt close: RST, like a killed client / dropped Wi-Fi
    for s in socks:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)); s.close()


def raw_login():
    c = socket.create_connection(("127.0.0.1", PORT), timeout=8); r = c.makefile("rb")
    assert r.readline().startswith(b"220")
    for l in (b"USER pv", b"PASS " + TOKEN.encode()):
        c.sendall(l + b"\r\n"); r.readline()
    return c, r


def pasv(c, r):
    c.sendall(b"PASV\r\n"); l = r.readline().decode(); n = l[l.index("(") + 1:l.index(")")].split(",")
    return int(n[4]) * 256 + int(n[5])


def alive(what):                       # the server accepts and serves a new client promptly
    t0 = time.time(); g = login(); g.voidcmd("NOOP"); g.quit()
    assert time.time() - t0 < 4, (what, "new client waited", time.time() - t0)


D = "/ux0:/data"
P = os.path.join(ROOT, "ux0/data")
PORT = start()
pr = int(cmd("prio").split("=")[1], 16)       # must outrank the server's client/stream threads (0xA0)
assert 0x40 <= pr < 0xA0, hex(pr)

# 1) file-manager write sequence on ONE persistent session: MKD, empty STOR, chunked REST+STOR and APPE,
#    SIZE, overwrite (DELE + RNFR/RNTO), MLSD/LIST/RETR/MDTM, RMD of a non-empty and an empty dir.
f = login()
f.sendcmd("OPTS UTF8 ON"); f.voidcmd("TYPE I")
f.mkd(D + "/fm"); f.mkd(D + "/fm/sub")
try:
    f.mkd(D + "/fm"); raise AssertionError("MKD of an existing dir accepted")
except ftplib.error_perm:
    pass
data = os.urandom(3 * 1024 * 1024 + 123)
CH = 1 << 20
for part, how in ((D + "/fm/a.bin.vrpart", "REST"), (D + "/fm/b.bin.vrpart", "APPE")):
    f.storbinary("STOR " + part, io.BytesIO(b""))
    assert f.size(part) == 0
    for off in range(0, len(data), CH):
        if how == "REST":
            f.storbinary("STOR " + part, io.BytesIO(data[off:off + CH]), rest=off)
        else:
            f.storbinary("APPE " + part, io.BytesIO(data[off:off + CH]))
    assert f.size(part) == len(data), how
# REST+STOR is idempotent: re-sending the last chunk does not grow the file
off = (len(data) - 1) // CH * CH
f.storbinary("STOR " + D + "/fm/a.bin.vrpart", io.BytesIO(data[off:]), rest=off)
assert f.size(D + "/fm/a.bin.vrpart") == len(data)
f.storbinary("STOR " + D + "/fm/a.bin", io.BytesIO(b"old contents"))          # overwrite target exists
f.delete(D + "/fm/a.bin"); f.rename(D + "/fm/a.bin.vrpart", D + "/fm/a.bin")
f.rename(D + "/fm/b.bin.vrpart", D + "/fm/sub/b.bin")
for name in ("a.bin", "sub/b.bin"):
    got = io.BytesIO(); f.retrbinary(f"RETR {D}/fm/{name}", got.write); assert got.getvalue() == data, name
ents = dict(f.mlsd(D + "/fm", facts=["type", "size", "modify"]))
assert ents["a.bin"]["size"] == str(len(data)) and ents["sub"]["type"] == "dir", ents
assert f.sendcmd("MDTM " + D + "/fm/a.bin").startswith("213 ")
lst = []; f.retrlines("LIST " + D + "/fm", lst.append); assert len(lst) == 2, lst
f.storbinary("STOR " + D + "/fm/a.bin", io.BytesIO(b"short"))                 # plain STOR truncates
assert f.size(D + "/fm/a.bin") == 5
try:
    f.rmd(D + "/fm/sub"); raise AssertionError("RMD of a non-empty dir accepted")
except ftplib.error_perm:
    pass
try:
    f.mlsd(D + "/nope").__next__(); raise AssertionError("MLSD of a missing dir")
except ftplib.error_perm:
    pass
f.voidcmd("NOOP")                      # session still in sync after a 550 with an unused PASV connection
f.delete(D + "/fm/sub/b.bin"); f.rmd(D + "/fm/sub")
f.quit()

# 2) PASV opened but never connected: 425 after the accept deadline, session stays usable
c, r = raw_login(); pasv(c, r)
t0 = time.time(); c.sendall(b"STOR /ux0:/data/fm/never.bin\r\n")
assert r.readline().startswith(b"150"); l = r.readline()
assert l.startswith(b"425") and time.time() - t0 < 5, l
c.sendall(b"NOOP\r\n"); assert r.readline().startswith(b"200")
pasv(c, r); rst(c)                     # PASV then vanish: listener must be released
alive("PASV then disconnect")

# 3) abrupt disconnect (RST) mid-STOR and mid-RETR
c, r = raw_login(); dp = pasv(c, r); d = socket.create_connection(("127.0.0.1", dp), timeout=8)
c.sendall(b"STOR /ux0:/data/fm/cut.bin\r\n"); assert r.readline().startswith(b"150")
d.sendall(os.urandom(200_000)); rst(d, c)
alive("RST mid-STOR")
big = os.urandom(8 << 20); open(os.path.join(P, "fm/big.bin"), "wb").write(big)
c, r = raw_login(); dp = pasv(c, r); d = socket.create_connection(("127.0.0.1", dp), timeout=8)
c.sendall(b"RETR /ux0:/data/fm/big.bin\r\n"); assert r.readline().startswith(b"150")
d.recv(1000); rst(d, c)
alive("RST mid-RETR")

# 4) stalled client keeps everyone out no longer: an idle/half-sent session yields to a waiting client
c, r = raw_login(); c.sendall(b"NOO")                                   # half a command, then silence
alive("stalled control + new client")
assert r.readline().startswith(b"421")                                # told why, then closed
c.close()
c, r = raw_login(); dp = pasv(c, r); d = socket.create_connection(("127.0.0.1", dp), timeout=8)
c.sendall(b"STOR /ux0:/data/fm/stall.bin\r\n"); assert r.readline().startswith(b"150")
d.sendall(b"x" * 1000)                 # then stall mid-transfer: aborted after the stall limit, 426
t0 = time.time(); l = r.readline(); assert l.startswith(b"426") and time.time() - t0 < 5, l
c.close(); d.close()

# 5) up to 3 parallel clients, many quick connections (connect-per-op style)
errs = []
def worker(i):
    try:
        for k in range(6):
            g = login(timeout=15)
            name = f"{D}/fm/p{i}_{k}.bin"; blob = os.urandom(20_000 + i)
            g.storbinary("STOR " + name, io.BytesIO(blob))
            got = io.BytesIO(); g.retrbinary("RETR " + name, got.write); assert got.getvalue() == blob
            list(g.mlsd(D + "/fm")); g.delete(name); g.quit()
    except Exception as e:
        errs.append(f"{i}: {type(e).__name__} {e}")
ts = [threading.Thread(target=worker, args=(i,)) for i in range(3)]
t0 = time.time(); [t.start() for t in ts]; [t.join(60) for t in ts]
assert not errs and time.time() - t0 < 40, (errs, time.time() - t0)
time.sleep(0.3); assert cmd("sessions") == "sessions=0", cmd("sessions")

# 6) `ftp off` while a client is logged in and idle (blocked in a control recv on the old build)
g = login(); g.voidcmd("NOOP")
off_fast("off with idle client")
g.close()

# 7) `ftp off` while an upload is streaming and while an upload is stalled
PORT = start()
c, r = raw_login(); dp = pasv(c, r); d = socket.create_connection(("127.0.0.1", dp), timeout=8)
c.sendall(b"STOR /ux0:/data/fm/live.bin\r\n"); assert r.readline().startswith(b"150")
stop = threading.Event()
def pump():
    try:
        while not stop.is_set():
            d.sendall(b"y" * 65536)
    except OSError:
        pass
pt = threading.Thread(target=pump); pt.start(); time.sleep(0.5)
off_fast("off during STOR"); stop.set(); pt.join(10); c.close(); d.close()
PORT = start()
c, r = raw_login(); dp = pasv(c, r); d = socket.create_connection(("127.0.0.1", dp), timeout=8)
c.sendall(b"STOR /ux0:/data/fm/stall2.bin\r\n"); assert r.readline().startswith(b"150"); d.sendall(b"z" * 10)
time.sleep(0.5); off_fast("off during stalled STOR"); c.close(); d.close()

# 8) `ftp off` while a download is blocked on a client that stopped reading (send buffer full)
PORT = start()
c, r = raw_login(); dp = pasv(c, r)
d = socket.socket(); d.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096); d.connect(("127.0.0.1", dp))
c.sendall(b"RETR /ux0:/data/fm/big.bin\r\n"); assert r.readline().startswith(b"150")
time.sleep(0.5); off_fast("off during stalled RETR"); c.close(); d.close()

# 9) off while a client waits for the data connection, and while an unauthenticated client idles
PORT = start()
c, r = raw_login(); pasv(c, r); c.sendall(b"RETR /ux0:/data/fm/big.bin\r\n"); assert r.readline().startswith(b"150")
off_fast("off during data accept"); c.close()
PORT = start()
u = socket.create_connection(("127.0.0.1", PORT), timeout=8); u.recv(100)
off_fast("off with unauthenticated client"); u.close()

# 10) the real web file manager (client/vr_fm.py FM + vr_tools.VitaFtp) against the real server
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "client"))
import tempfile, vr_fm


class Sess:
    ip = "127.0.0.1"
    def cmd(self, line):               # "ftp on|off|status" -> the ftp_test driver
        return cmd(line.split(" ", 1)[1]), None


class UI:
    token = TOKEN
    def __init__(self): self.s = Sess()
    def need(self): return self.s


os.makedirs(os.path.join(P, "pvremote"), exist_ok=True)
open(os.path.join(P, "pvremote/ftp.port"), "w").write(str(free_port()))   # VitaFtp sends a bare `ftp on`
ui, tmp = UI(), tempfile.mkdtemp()
fm = vr_fm.FM(tmp)
o = lambda op, **k: fm.handle(ui, dict(op=op, **k))
TIMES, _real = [], (ftplib.FTP.connect, ftplib.FTP.putcmd, ftplib.FTP.getresp)
def _c(self, *a, **k): self._tc = ("connect/220", time.time()); return _real[0](self, *a, **k)
def _p(self, line): self._tc = (line.split(" ")[0], time.time()); return _real[1](self, line)
def _g(self):
    try:
        return _real[2](self)
    finally:
        TIMES.append((self._tc[0], round(time.time() - self._tc[1], 3)))
ftplib.FTP.connect, ftplib.FTP.putcmd, ftplib.FTP.getresp = _c, _p, _g
t0 = time.time()                       # vr_fm's exact first ops: ftp on, connect, USER/PASS, OPTS MLST, PASV, MLSD, MKD, list
assert o("mkdir", path="ux0:data", name="fmui") == {"made": "ux0:data/fmui"}
o("list", path="ux0:data")
ftplib.FTP.connect, ftplib.FTP.putcmd, ftplib.FTP.getresp = _real
slow = [x for x in TIMES if x[1] > 0.5]
assert TIMES and not slow and time.time() - t0 < 2, ("a command waited on a timer", slow, TIMES)
PORT = int(cmd("status").split("port=")[1].split()[0])
blob = os.urandom(2 * vr_fm.CHUNK_MAX + 777)
def upload(name, overwrite=False):
    u = o("up_begin", dir="ux0:data/fmui", rel=name, size=len(blob), overwrite=overwrite)
    for off in range(0, len(blob), vr_fm.CHUNK_MAX):
        assert o("up_chunk", id=u["id"], off=off, data=base64.b64encode(blob[off:off + vr_fm.CHUNK_MAX]).decode())["off"] == min(len(blob), off + vr_fm.CHUNK_MAX)
    return o("up_end", id=u["id"])
assert upload("x.bin")["bytes"] == len(blob)
assert upload("x.bin", overwrite=True)["done"] == "ux0:data/fmui/x.bin"
assert open(os.path.join(P, "fmui/x.bin"), "rb").read() == blob
names = {e["name"] for e in o("list", path="ux0:data/fmui")["entries"]}
assert names == {"x.bin"}, names                                       # no .vrpart left
assert o("rename", path="ux0:data/fmui/x.bin", name="y.bin")["renamed"] == "ux0:data/fmui/y.bin"
open(os.path.join(P, "fmui/note.txt"), "w").write("hi\n")
assert o("read", path="ux0:data/fmui/note.txt", mode="text")["text"] == "hi\n"
# server drops the idle FM session (another client preempts it): the next op must reconnect transparently
time.sleep(1.3); x = login(); x.voidcmd("NOOP"); x.quit()
assert o("list", path="ux0:data/fmui")["path"] == "ux0:data/fmui"
o("delete", paths=["ux0:data/fmui"], confirm=True)
assert not os.path.exists(os.path.join(P, "fmui"))
fm.close()
assert cmd("status").startswith("ftp state=off"), "FM close did not turn FTP off"
assert cmd("sessions") == "sessions=0"

cmd("exit"); proc.wait(timeout=10)
print("ftp e2e fm OK (no socket timeouts): MKD, REST+STOR/APPE chunks, overwrite, RNFR/RNTO, DELE, RMD, MLSD, "
      "PASV unused, RST mid-STOR/RETR, stalled client preempted, stall 426, 3 parallel x6, off <4s (idle, "
      "STOR streaming/stalled, RETR stalled, data accept, unauth), vr_fm FM upload/overwrite/rename/delete/reconnect")
