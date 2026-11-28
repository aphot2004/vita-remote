#!/usr/bin/env python3
"""pytest-style tests on a Vita; pytest is optional.
  pytest examples/test_vita_example.py          (needs VITA_IP + VITA_TOKEN_FILE; skipped without)
  python3 examples/test_vita_example.py --fake  (built-in mini runner, no pytest, no Vita)"""
import os, sys, tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "client"))
from vita_api import VitaRemote
import vita_remote, vr_screen

try:
    import pytest
    fixture = pytest.fixture
except ImportError:
    fixture = lambda f: f

FAKE = {}


@fixture
def vita():
    if FAKE:
        v = VitaRemote("127.0.0.1", FAKE["token"], port=FAKE["port"], timeout=5)
    elif os.environ.get("VITA_IP"):
        v = VitaRemote()
    else:
        pytest.skip("set VITA_IP and VITA_TOKEN_FILE")
    yield v
    v.close()


def test_plugin_alive(vita):
    assert vita.ping()


def test_app_launches_and_runs(vita):
    vita.launch("ABCD12345")
    assert vita.fps(1)["fps"] > 20


def test_no_new_crash(vita):
    before = set(vita.crashes())
    vita.btn("cross")
    assert set(vita.crashes()) == before


def test_find_template(vita):
    w, h, rgb = vita.shot()
    with tempfile.TemporaryDirectory() as d:
        ref = os.path.join(d, "t.png")
        vr_screen.write_png(vr_screen.crop((w, h, rgb), (10, 20, 40, 30))[2], 40, 30, ref)
        assert vita.find_image(ref)["found"]


def _run_all():
    """mini runner: calls every test_* with a fresh fixture value"""
    failed = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith("test_"):
            continue
        gen = vita.__wrapped__() if hasattr(vita, "__wrapped__") else vita()
        v = next(gen)
        try:
            fn(v)
            print("PASS", name)
        except Exception as e:
            failed += 1
            print("FAIL", name, type(e).__name__, e)
        finally:
            next(gen, None)
    return failed


if __name__ == "__main__":
    if "--fake" in sys.argv:
        tok = "0123456789abcdef0123456789abcdef"
        f = vita_remote.FakeVita(tok)
        f.start()
        FAKE.update(token=tok, port=f.port)
    sys.exit(1 if _run_all() else 0)
