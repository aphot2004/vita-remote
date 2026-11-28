#!/usr/bin/env python3
"""Mini FTP server (stdlib sockets) for host tests: tools/install_fresh_test.sh, vr_deploy and the web UI Files tab.
CLI: prints its port, serves until killed; initial files from argv as path=localfile.
Import: serve(files) -> server (thread started; .files/.dirs live dicts, .server_address[1] = port).
Paths are kept exactly as sent ('ur0:tai/x' VitaShell style or '/ux0:/data/x' plugin style); a dir exists if
MKD made it or a file lies below it. Verbs: USER PASS TYPE NOOP OPTS PASV MKD RMD RETR STOR APPE DELE SIZE
MLSD NLST RNFR RNTO REST QUIT (REST + STOR writes at the offset without truncating, like the plugin). RNTO onto an existing name fails like sceIoRename."""
import socket, socketserver, sys, threading, time


class H(socketserver.StreamRequestHandler):
    def handle(self):
        srv, ps, ip, rnfr, rest = self.server, None, self.connection.getsockname()[0], None, 0
        F, D = srv.files, srv.dirs
        w = lambda s: self.wfile.write((s + "\r\n").encode())
        norm = lambda a: a.rstrip("/") if len(a) > 1 else a
        isdir = lambda p: p in D or any(k.startswith(p + "/") for k in F)

        def data():
            d, _ = ps.accept()
            ps.close()
            return d
        w("220 fake")
        while (l := self.rfile.readline()):
            c, _, arg = l.decode("utf-8", "replace").strip().partition(" ")
            c, arg = c.upper(), norm(arg)
            if c == "USER": w("331 pw")
            elif c == "PASS": w("230 ok")
            elif c in ("TYPE", "NOOP", "OPTS"): w("200 ok")
            elif c == "REST": rest = int(arg); w("350 ok")
            elif c == "MKD": D.add(arg); w("257 ok")
            elif c == "RMD":
                if arg in D and not any(k.startswith(arg + "/") for k in list(F) + list(D)): D.discard(arg); w("250 ok")
                else: w("550 Remove failed (not empty?)")
            elif c == "DELE":
                if F.pop(arg, None) is None: w("550 Delete failed")
                else: w("250 Deleted")
            elif c == "SIZE":
                w(f"213 {len(F[arg])}" if arg in F else "550 No such file")
            elif c == "RNFR":
                rnfr = arg if arg in F or isdir(arg) else None
                w("350 Ready for RNTO" if rnfr else "550 No such file")
            elif c == "RNTO":
                if not rnfr or arg in F or isdir(arg): w("550 Rename failed")
                else:
                    for k in [k for k in F if k == rnfr or k.startswith(rnfr + "/")]:
                        F[arg + k[len(rnfr):]] = F.pop(k)
                    for k in [k for k in D if k == rnfr or k.startswith(rnfr + "/")]:
                        D.discard(k); D.add(arg + k[len(rnfr):])
                    w("250 Renamed")
                rnfr = None
            elif c == "PASV":
                ps = socket.socket(); ps.bind((ip, 0)); ps.listen(1); p = ps.getsockname()[1]
                w("227 Entering Passive Mode (%s,%d,%d)" % (ip.replace(".", ","), p >> 8, p & 255))
            elif c in ("MLSD", "NLST"):
                if not isdir(arg): w("550 No such directory"); ps and ps.close(); continue
                kids = {}
                for k in list(F) + list(D):
                    if k.startswith(arg + "/"):
                        n, sub, _ = k[len(arg) + 1:].partition("/")
                        kids[n] = kids.get(n) or (sub or k in D) and "dir" or k
                w("150 go"); d = data()
                for n, v in sorted(kids.items()):
                    if c == "NLST": line = n
                    else:
                        sz, ty = (0, "dir") if v == "dir" else (len(F[v]), "file")
                        mt = srv.mtimes.get(v, 1700000000)
                        line = f"type={ty};size={sz};modify={time.strftime('%Y%m%d%H%M%S', time.gmtime(mt))}; {n}"
                    d.sendall((line + "\r\n").encode())
                d.close(); w("226 ok")
            elif c == "RETR":
                if arg not in F: w("550 no"); ps and ps.close(); continue
                w("150 go"); d = data()
                try:
                    d.sendall(F[arg]); d.close(); w("226 ok")
                except OSError:               # client stopped reading (head / cancelled download)
                    d.close(); w("426 Transfer aborted")
            elif c in ("STOR", "APPE"):
                w("150 go"); d = data(); b = b""
                while (x := d.recv(65536)): b += x
                d.close(); ps = None
                old = F.get(arg, b"")
                F[arg] = old + b if c == "APPE" else old[:rest] + b"\0" * (rest - len(old)) + b + old[rest + len(b):] if rest else b
                rest = 0
                srv.mtimes[arg] = int(time.time()); w("226 ok")
            elif c == "QUIT": w("221 bye"); return
            else: w("502 no")


class S(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def serve(files=None, host="127.0.0.1"):
    s = S((host, 0), H)
    s.files, s.dirs, s.mtimes = dict(files or {}), set(), {}
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


if __name__ == "__main__":
    init = {}
    for a in sys.argv[1:]:
        k, v = a.split("=", 1)
        init[k] = open(v, "rb").read()
    s = S(("127.0.0.1", 0), H)
    s.files, s.dirs, s.mtimes = init, set(), {}
    print(s.server_address[1], flush=True)
    s.serve_forever()
