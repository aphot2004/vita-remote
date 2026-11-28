#!/usr/bin/env python3
"""vita_api demo. Real Vita: VITA_IP=192.168.1.50 VITA_TOKEN_FILE=token.txt python3 examples/api_example.py [vpk]
No Vita: python3 examples/api_example.py --fake   (in-process fake plugin)"""
import os, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "client"))
from vita_api import VitaRemote
import vita_remote


def main(argv):
    kw = {}
    if "--fake" in argv:
        argv.remove("--fake")
        tok = "0123456789abcdef0123456789abcdef"
        fake = vita_remote.FakeVita(tok)
        fake.start()
        kw = dict(ip="127.0.0.1", token=tok, port=fake.port)
    with VitaRemote(**kw) as v:
        print("connected:", v.info().get("version"))
        v.unlock()
        tid = v.install(argv[0]) if argv else "ABCD12345"
        print("launch:", v.launch(tid))
        print("fps:", v.fps()["fps"], "cpu_mhz:", v.perf()["cpu_mhz"])
        v.btn("cross"); v.tap(480, 272); v.swipe(100, 400, 800, 400)
        w, h, _ = v.shot(os.path.join(os.path.dirname(os.path.abspath(__file__)), "api_example.png"))
        print(f"screenshot {w}x{h} saved")
        print("log tail:", v.applog(tid, 5).splitlines()[-1])
        print("new crashes:", v.crashes()[:1])


if __name__ == "__main__":
    main(sys.argv[1:])
