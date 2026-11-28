#!/usr/bin/env python3
"""make_dump.py <root>: synthetic psp2dmp (gzip ELF core, one PT_NOTE) + an app with param.sfo + an app log."""
import gzip, struct, sys, os
root = sys.argv[1]
def note(name, desc):
    nm = name.encode() + b"\0"
    nm += b"\0" * (-len(nm) % 4)
    d = desc + b"\0" * (-len(desc) % 4)
    return struct.pack("<3I", len(name) + 1, len(desc), 1) + nm + d
mod = b"\0" * 8 + b"SceShell\0" + b"\0" * 7
mod += b"\0" * (8 + 0x30 - 16 - 8 + 0) if False else b""
mi = bytearray(b"\0" * 0x20 + b"SceShell\0")
mi += b"\0" * (0x20 + 0x30 - len(mi)) + struct.pack("<II", 0x81000000, 0x1000) + b"\0" * 0x40
reg = bytearray(0x178)
struct.pack_into("<I", reg, 12, 0xDEAD)
struct.pack_into("<4I", reg, 64, 0, 0x81000f00, 0x81000020, 0x81000010)   # words 16..19
ti = b"\0" * 8 + b"MainThread\0"
notes = note("MODULE_INFO", bytes(mi)) + note("THREAD_INFO", ti) + note("THREAD_REG_INFO", bytes(reg))
ph = struct.pack("<8I", 4, 52 + 32, 0, 0, len(notes), 0, 0, 4)
eh = b"\x7fELF" + b"\1\1\1" + b"\0" * 9 + struct.pack("<HHIIIIIHHHHHH", 4, 40, 1, 0, 52, 0, 0, 52, 32, 1, 0, 0, 0)
assert len(eh) == 52
core = eh + ph + notes
d = os.path.join(root, "ux0/data"); os.makedirs(d, exist_ok=True)
with open(os.path.join(d, "psp2core-2026-11-26-10-00-00-ABCD12345.psp2dmp"), "wb") as f:
    f.write(gzip.compress(core))
with open(os.path.join(d, "psp2core-2026-11-25-09-00-00-OLDOLD000.psp2dmp"), "wb") as f:
    f.write(core)                                   # raw (non-gz) variant
a = os.path.join(root, "ux0/app/ABCD12345/sce_sys"); os.makedirs(a, exist_ok=True)
keys = b"TITLE\0TITLE_ID\0"
vals = b"My Game\0".ljust(16, b"\0") + b"ABCD12345\0".ljust(16, b"\0")
ents = struct.pack("<HBBIII", 0, 4, 2, 8, 16, 0) + struct.pack("<HBBIII", 6, 4, 2, 10, 16, 16)
ko = 20 + len(ents)
sfo = b"\0PSF" + struct.pack("<IIII", 0x101, ko, ko + len(keys), 2) + ents + keys + vals
open(os.path.join(a, "param.sfo"), "wb").write(sfo)
os.makedirs(os.path.join(root, "ux0/data/ABCD12345"), exist_ok=True)
open(os.path.join(root, "ux0/data/ABCD12345/game.log"), "w").write("".join(f"line {i}\n" for i in range(100)))
import shutil
# Optional real-device dump (never published: core dumps can hold device/network data). Kept git-ignored in
# plugin/test/fixtures-private/ or pointed to by $VR_REAL_DUMP; crash_test skips the real-dump checks without it.
real = os.environ.get("VR_REAL_DUMP") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures-private/real.psp2dmp")
if os.path.isfile(real):
    shutil.copy(real, os.path.join(d, "psp2core-real.psp2dmp"))
    os.utime(os.path.join(d, "psp2core-real.psp2dmp"), (1e9, 1e9))   # oldest, so bare `crash` still picks the synthetic one
