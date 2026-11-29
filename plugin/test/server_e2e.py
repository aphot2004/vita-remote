#!/usr/bin/env python3
"""End-to-end test of the REAL server.c (host build, server_test.c): auth, 3 concurrent
clients, 4th refused, one stream at a time, commands answered while another client
streams, awake session counting. Usage: server_e2e.py <server_test binary> <tmpdir>"""
import os, socket, struct, subprocess, sys, time

TOKEN = "0123456789abcdef0123456789abcdef"


class C:
    def __init__(self, port, token=TOKEN):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.f = self.s.makefile("rwb")
        self.first = self.cmd(f"auth {token}")

    def line(self):
        """Next text line, skipping stream frames ('F' flags u32-LE len payload)."""
        while True:
            b = self.f.read(1)
            if not b:
                raise EOFError
            if b == b"F":
                hdr = self.f.read(5)
                self.f.read(struct.unpack("<I", hdr[1:])[0])
                self.frames = getattr(self, "frames", 0) + 1
                continue
            return (b + self.f.readline()).decode().rstrip("\n")

    def cmd(self, t):
        self.f.write(t.encode() + b"\n")
        self.f.flush()
        return self.line()

    def close(self):
        self.f.close()
        self.s.close()


def main(binary, root):
    os.makedirs(f"{root}/ux0/data/pvremote", exist_ok=True)
    with open(f"{root}/ux0/data/pvremote/token.txt", "w") as f:
        f.write(TOKEN)
    with socket.socket() as k:
        k.bind(("127.0.0.1", 0))
        port = k.getsockname()[1]
    p = subprocess.Popen([binary, root, str(port)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         text=True, bufsize=1)

    def sessions():
        p.stdin.write("sessions\n")
        p.stdin.flush()
        return p.stdout.readline().strip()

    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.05)
        time.sleep(0.2)                       # let the probe's slot be reaped
        assert C(port, "wrong-token-wrong-token").first == "err auth"
        time.sleep(1.3)                       # a failed auth keeps its slot 1 s (slows guessing)
        # slowloris: 1 byte per 0.3 s keeps every recv alive; the total auth deadline (1.5 s here) must still cut it
        for _ in range(3):
            z = socket.create_connection(("127.0.0.1", port), timeout=5)
            t0, cut = time.monotonic(), False
            while time.monotonic() - t0 < 4:
                try:
                    z.sendall(b"a")
                    time.sleep(0.3)
                    z.settimeout(0.01)
                    if z.recv(1) == b"":
                        cut = True
                        break
                except socket.timeout:
                    z.settimeout(5)
                except OSError:
                    cut = True
                    break
            assert cut and time.monotonic() - t0 < 3.5, "trickling unauthenticated client was not cut off"
            z.close()
        time.sleep(1.3)
        # silent clients (connect, send nothing) fill all 3 slots; with socket timeouts that never
        # fire (fw 3.65 model, FTP_SHIM_NO_TIMEO) the auth deadline alone must free them
        mute = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(3)]
        t0 = time.monotonic()
        assert C(port).first.startswith("err busy")
        time.sleep(1.5 + 1.0 + 0.3)           # auth deadline + failed-auth delay + reap
        x = C(port)
        assert x.first == "ok" and x.cmd("ping") == "pong", "silent clients still hold the slots"
        assert time.monotonic() - t0 < 4
        x.close()
        for z in mute:
            assert z.recv(64) in (b"err auth\n", b"")
            z.close()
        time.sleep(0.3)
        # vanished peer mid-`shot`: asks for far more than the socket buffers hold and never reads;
        # its send must give up (stall deadline, 1 s here) instead of holding the command lock
        v, w = C(port), C(port)
        v.s.sendall(b"shot\n" * 200)
        time.sleep(0.5)
        t0 = time.monotonic()
        assert w.cmd("ping") == "pong" and time.monotonic() - t0 < 3, "stalled shot holds the lock"
        w.close()
        v.s.close()
        time.sleep(0.3)
        a, b, c = C(port), C(port), C(port)
        assert (a.first, b.first, c.first) == ("ok", "ok", "ok")
        assert C(port).first.startswith("err busy")          # 4th client refused
        assert b.cmd("stick l 10 10").startswith("err kernel module too old")   # unconnected syscall stub
        assert sessions() == "sessions=3 clients=1", sessions()
        assert a.cmd("stream 30 8") == "stream 60 34 30 8"
        t0 = time.monotonic()
        for _ in range(20):                                  # B and C are served while A streams
            assert b.cmd("ping") == "pong"
            assert c.cmd("info").startswith("info version=")
        assert time.monotonic() - t0 < 5
        assert b.cmd("stream 10 8").startswith("err stream busy")
        assert b.cmd("stream stop").startswith("err stream owned")
        n0 = getattr(a, "frames", 0)
        assert c.cmd("btn cross 300") == "ok"                # holds the lock; stream resumes after
        time.sleep(0.6)
        assert a.cmd("ping") == "pong" and a.frames - n0 > 3, (n0, getattr(a, "frames", 0))
        a.close()                                            # owner leaves -> stream freed
        time.sleep(0.3)
        assert b.cmd("stream 10 8") == "stream 60 34 10 8"
        assert b.cmd("stream stop") == "ok stream stopped"
        assert b.cmd("stream 2 1") == "stream 480 272 2 1"     # full-size (row-copy) path
        time.sleep(0.6)
        assert b.cmd("stream stop") == "ok stream stopped" and getattr(b, "frames", 0) > 0
        d = C(port)                                          # A's slot is free again
        assert d.first == "ok" and d.cmd("quit") == "bye"
        for x in (b, c, d):
            x.close()
        time.sleep(0.3)
        assert sessions() == "sessions=0 clients=0", sessions()
        for _ in range(5):                                   # slots recycle
            x = C(port)
            assert x.first == "ok" and x.cmd("ping") == "pong"
            x.close()
        time.sleep(0.2)
        assert sessions() == "sessions=0 clients=0"
        hold = [C(port) for _ in range(2)]                   # shutdown with clients connected
        p.stdin.write("exit\n")
        p.stdin.flush()
        assert p.stdout.readline().strip() == "stopped sessions=0"
        try:                                                 # listener closed by server_stop
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            raise AssertionError("port still accepting after server_stop")
        except (ConnectionRefusedError, socket.timeout):
            pass
        assert p.wait(10) == 0
        for x in hold:
            x.close()
    finally:
        if p.poll() is None:
            p.kill()
    print("server e2e OK: auth, silent clients cut, stalled shot cut, 3 clients + busy, single stream owner, commands during stream, "
          "session counting, slot reuse, shutdown")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
