#!/usr/bin/env python3
"""End-to-end test of the real user/ftp.c (compiled for the Mac as ftp_test)
with Python's ftplib. Usage: ftp_e2e.py <ftp_test binary> <root dir>"""
import ftplib, io, os, socket, subprocess, sys, time

BIN, ROOT = sys.argv[1], sys.argv[2]
TOKEN = "0123456789abcdef0123456789abcdef"
for d in ("ux0/data", "ur0/tai", "os0"):
    os.makedirs(os.path.join(ROOT, d), exist_ok=True)

def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p

proc = subprocess.Popen([BIN, ROOT, TOKEN], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, text=True, bufsize=1)
def cmd(c):
    proc.stdin.write(c + "\n"); proc.stdin.flush()
    return proc.stdout.readline().strip()

# Port collision: occupy BASE (no SO_REUSEADDR) -> server must take BASE+1 and leave ours alone.
base = free_port()
while True:
    try:
        busy = socket.socket(); busy.bind(("0.0.0.0", base)); busy.listen(1)
        probe = socket.socket(); probe.bind(("0.0.0.0", base + 1)); probe.close()
        break
    except OSError:
        busy.close(); base = free_port()
r = cmd(f"on {base} idle=1")
assert r == f"ok ftp port={base + 1} user=pv unsafe=0 idle_min=1", r
assert cmd(f"on {base}").startswith("err ftp already on"), "double on"
st = cmd("status")
assert f"state=on port={base + 1} client=0" in st and "port1337" not in st, st
port = base + 1
busy.close()

# Auth: no anonymous, wrong password, then correct.
for user, pw in (("anonymous", "x@y"), ("pv", "wrong-password-wrong")):
    f = ftplib.FTP(); f.connect("127.0.0.1", port, timeout=10)
    try:
        f.login(user, pw); raise AssertionError("bad login accepted")
    except ftplib.error_perm as e:
        assert str(e).startswith("530"), e
    f.close()
f = ftplib.FTP(); f.connect("127.0.0.1", port, timeout=10)
try:
    f.nlst(); raise AssertionError("listing before login")
except ftplib.error_perm:
    pass
f.login("pv", TOKEN)
assert cmd("sessions") == "sessions=1"
assert f.pwd() == "/"
root = f.nlst()
assert "ux0:" in root and "ur0:" in root and "os0:" not in root, root
f.cwd("/ux0:/data"); assert f.pwd() == "/ux0:/data"
data = os.urandom(300_000)
f.storbinary("STOR blob.bin", io.BytesIO(data))
assert f.size("blob.bin") == len(data)
got = io.BytesIO(); f.retrbinary("RETR blob.bin", got.write); assert got.getvalue() == data
got = io.BytesIO(); f.retrbinary("RETR blob.bin", got.write, rest=1000); assert got.getvalue() == data[1000:]
f.storbinary("APPE blob.bin", io.BytesIO(b"tail")); assert f.size("blob.bin") == len(data) + 4
# resume upload: REST + STOR keeps the first part
f.storbinary("STOR part.bin", io.BytesIO(data[:5000]))
f.storbinary("STOR part.bin", io.BytesIO(data[5000:9000]), rest=5000)
got = io.BytesIO(); f.retrbinary("RETR part.bin", got.write); assert got.getvalue() == data[:9000]
listing = []; f.retrlines("LIST", listing.append)
assert any(l.endswith(" blob.bin") and l.startswith("-rw") for l in listing), listing
mlsd = dict(f.mlsd()); assert mlsd["blob.bin"]["type"] == "file"
assert f.sendcmd("MDTM blob.bin").startswith("213 ")
f.rename("blob.bin", "renamed.bin"); assert "renamed.bin" in f.nlst()
f.delete("renamed.bin"); f.delete("part.bin")
f.mkd("newdir"); f.cwd("newdir"); assert f.pwd() == "/ux0:/data/newdir"
f.cwd("/ux0:/data"); f.rmd("newdir")
f.cwd("/ux0:/data"); f.sendcmd("CDUP"); assert f.pwd() == "/ux0:"
f.sendcmd("CDUP"); assert f.pwd() == "/"
for bad in ("CWD ..", "CWD /ux0:/../os0:", "CWD /os0:", "CWD /data", "RETR /ux0:/../x", "DELE /",
            "STOR /os0:/x", "MKD /ux0:/a/../../b", "PORT 127,0,0,1,4,1", "BOGUS"):
    try:
        f.sendcmd(bad) if not bad.startswith(("STOR", "RETR")) else f.voidcmd(bad)
        raise AssertionError("accepted: " + bad)
    except (ftplib.error_perm, ftplib.error_temp, ftplib.error_reply):
        pass
assert not os.path.exists(os.path.join(ROOT, "b")) and not os.path.exists(os.path.join(ROOT, "x"))
assert f.sendcmd("FEAT").startswith("211"); assert f.sendcmd("SYST").startswith("215")
f.sendcmd("TYPE I"); f.sendcmd("NOOP"); f.sendcmd("OPTS UTF8 ON")
assert "client=1" in cmd("status")
f.quit()
time.sleep(0.3)
assert cmd("sessions") == "sessions=0", "session leaked on QUIT"

# --- regression H1: awake session count must pair exactly ---
def login():
    g = ftplib.FTP(); g.connect("127.0.0.1", port, timeout=10); g.login("pv", TOKEN); return g
g = login(); g.sendcmd("USER x"); g.quit(); time.sleep(0.3)
assert cmd("sessions") == "sessions=0", "H1: USER after login leaked a session"
g = login(); assert g.sendcmd("PASS " + TOKEN).startswith("230"); g.quit(); time.sleep(0.3)
assert cmd("sessions") == "sessions=0", "H1: double PASS leaked a session"
g = login(); g.sendcmd("USER pv"); g.sendcmd("PASS " + TOKEN); g.quit(); time.sleep(0.3)
assert cmd("sessions") == "sessions=0", "H1: re-login leaked a session"

# --- regression H2: a PASV data connection from another address is refused ---
def lan_ip():
    try:
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.connect(("10.255.255.255", 1))
        ip = u.getsockname()[0]; u.close()
        return None if ip.startswith("127.") else ip
    except OSError:
        return None
ip = lan_ip()
if ip is None:
    print("SKIP H2: no non-loopback address on this machine")
else:
    g = login()
    r = g.sendcmd("PASV"); n = r[r.index("(") + 1:r.index(")")].split(",")
    dport = int(n[4]) * 256 + int(n[5])
    evil = socket.create_connection((ip, dport), timeout=5)       # different source IP
    g.sock.sendall(b"STOR /ux0:/data/victim.bin\r\n")
    time.sleep(0.3)
    good = socket.create_connection(("127.0.0.1", dport), timeout=5)
    assert g.getresp().startswith("150")
    try:
        evil.sendall(b"ATTACKER CONTENT")
    except OSError:
        pass
    good.sendall(b"victim content"); good.close()
    assert g.getresp().startswith("226")
    got = open(os.path.join(ROOT, "ux0/data/victim.bin"), "rb").read()
    assert got == b"victim content", ("H2: data hijacked", got)
    evil.settimeout(3)
    try:
        assert evil.recv(10) == b"", "H2: attacker connection not closed"
    except ConnectionResetError:
        pass
    evil.close(); g.delete("/ux0:/data/victim.bin"); g.quit(); time.sleep(0.3)

# --- regression L1: the tail of an over-long line is never run as a command ---
g = login(); g.storbinary("STOR /ux0:/data/keep.bin", io.BytesIO(b"keep"))
g.sock.sendall(b"A" * 390); time.sleep(0.3)
g.sock.sendall(b"DELE /ux0:/data/keep.bin\r\nNOOP\r\n")
r1 = g.getline(); r2 = g.getline()
assert r1.startswith("500") and r2.startswith("200"), (r1, r2)
assert os.path.exists(os.path.join(ROOT, "ux0/data/keep.bin")), "L1: tail of long line executed"
g.delete("/ux0:/data/keep.bin"); g.quit(); time.sleep(0.3)

# --- regression M2: unauthenticated connections are closed after the login timeout ---
raw = socket.create_connection(("127.0.0.1", port), timeout=10)
rf = raw.makefile("rb"); assert rf.readline().startswith(b"220")
t0 = time.time(); line = rf.readline()
assert line.startswith(b"421") and time.time() - t0 < 6, line   # test build: 2 s
assert rf.readline() == b""; raw.close()
f = login()
# ftp off while a client is connected: must join promptly and free the port
t0 = time.time(); r = cmd("off"); dt = time.time() - t0
assert r == "ok ftp off" and dt < 4, (r, dt)
f.close()
assert cmd("sessions") == "sessions=0"
s = socket.socket()
try:
    s.connect(("127.0.0.1", port)); raise AssertionError("port still open after off")
except ConnectionRefusedError:
    pass
s.close()
assert cmd("off") == "ok ftp already off"
assert cmd("blocks") == "blocks=0", "M4: transfer buffer not freed on off"
# M4: allocation failure is a clean error, nothing left bound
assert cmd("allocfail") == "ok"
r = cmd(f"on {port}"); assert r.startswith("err ftp no memory"), r
assert cmd("status").startswith("ftp state=off") and cmd("blocks") == "blocks=0"
assert cmd("status").startswith("ftp state=off port=0")
# unsafe + system partition visible; usage errors
assert cmd("on 80").startswith("err ftp usage"), "port < 1024 accepted"
r = cmd(f"on {port} unsafe idle=1"); assert "unsafe=1" in r, r
f = ftplib.FTP(); f.connect("127.0.0.1", int(r.split("port=")[1].split()[0]), timeout=10); f.login("pv", TOKEN)
assert "os0:" in f.nlst(); f.quit()
assert cmd("off") == "ok ftp off"
# ftp.token overrides the main token
os.makedirs(os.path.join(ROOT, "ux0/data/pvremote"), exist_ok=True)
open(os.path.join(ROOT, "ux0/data/pvremote/ftp.token"), "w").write("ftp-only-token-123456\n")
r = cmd(f"on {port} idle=1"); p2 = int(r.split("port=")[1].split()[0])
f = ftplib.FTP(); f.connect("127.0.0.1", p2, timeout=10)
try:
    f.login("pv", TOKEN); raise AssertionError("main token accepted although ftp.token exists")
except ftplib.error_perm:
    pass
f.close()
f = ftplib.FTP(); f.connect("127.0.0.1", p2, timeout=10); f.login("pv", "ftp-only-token-123456"); f.quit()
assert cmd("off") == "ok ftp off"
cmd("exit"); proc.wait(timeout=10)
print("ftp e2e OK: port collision, auth, no anonymous, STOR/RETR/REST/APPE/LIST/MLSD/NLST/"
      "SIZE/MDTM/RNFR/RNTO/DELE/MKD/RMD/CDUP, traversal + partition refusals, off joins <4s, "
      "unsafe, ftp.token, H1 session pairing, H2 PASV hijack refused, L1 long-line tail, "
      "M2 login timeout, M4 buffer alloc/free")
