#!/usr/bin/env python3
"""Fixtures for run.sh, and an independent Python model of head.bin generation."""
import hashlib, os, struct, sys, zipfile, zlib

def sfo(entries):
    keys = b""; vals = b""; tab = b""
    for k, v in entries:
        vb = v.encode() + b"\0"
        tab += struct.pack("<HBBIII", len(keys), 4, 2, len(vb), len(vb), len(vals))
        keys += k.encode() + b"\0"; vals += vb
    keyofs = 20 + len(tab); valofs = keyofs + len(keys)
    return struct.pack("<4sIIII", b"\0PSF", 0x101, keyofs, valofs, len(entries)) + tab + keys + vals

def digest(data):
    s = hashlib.sha1(data).digest()
    b = bytearray(64)
    b[0:8] = s[4:12]; b[8:16] = s[4:12]; b[16:20] = s[12:16]
    b[20] = s[16]; b[21] = s[1]; b[22] = s[2]; b[23] = s[3]
    b[24:32] = b[16:24]
    return hashlib.sha1(bytes(b)).digest()[:16]

def expected_head(tpl, content_id):
    h = bytearray(tpl)
    be = lambda o: struct.unpack(">I", h[o:o + 4])[0]
    h[0x30:0x60] = content_id.encode().ljust(48, b"\0")[:48]
    l1 = be(0xD0); h[l1:l1 + 16] = digest(bytes(h[:l1]))
    off, l2, out = be(0x8), be(0x10), be(0xD4); h[out:out + 16] = digest(bytes(h[off:off + l2 - 64]))
    l3 = be(0xE8); h[l3:l3 + 16] = digest(bytes(h[:l3]))
    return bytes(h)

CID = "EP9000-ABCD12345_00-0000000000000000"

def make(root):
    d = os.path.join(root, "ux0"); os.makedirs(os.path.join(d, "temp"), exist_ok=True)
    os.makedirs(os.path.join(d, "data", "pvremote"), exist_ok=True)
    eboot = bytes((i * 7) & 0xFF for i in range(300000))
    with zipfile.ZipFile(os.path.join(d, "good.vpk"), "w") as z:
        z.writestr("sce_sys/", b"")
        z.writestr(zipfile.ZipInfo("sce_sys/param.sfo"), sfo([("TITLE_ID", "ABCD12345")]))
        z.writestr("eboot.bin", eboot, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("data/stored.txt", b"hello", compress_type=zipfile.ZIP_STORED)
    with zipfile.ZipFile(os.path.join(d, "evil.vpk"), "w") as z:
        z.writestr("ok.txt", b"fine")
        z.writestr("../evil", b"pwned")
    with zipfile.ZipFile(os.path.join(d, "abs.vpk"), "w") as z:
        z.writestr("/etc/x", b"pwned")
    # bomb: deflates 1 MB of zeros but the central directory declares 1000 bytes
    with zipfile.ZipFile(os.path.join(d, "bomb.vpk"), "w") as z:
        z.writestr("big.bin", bytes(1 << 20), compress_type=zipfile.ZIP_DEFLATED)
    patch_cd(os.path.join(d, "bomb.vpk"), usize=1000)
    with zipfile.ZipFile(os.path.join(d, "crc.vpk"), "w") as z:
        z.writestr("a.txt", b"abcdef", compress_type=zipfile.ZIP_STORED)
    patch_cd(os.path.join(d, "crc.vpk"), crc=0x12345678)
    open(os.path.join(d, "notzip.vpk"), "wb").write(b"not a zip at all" * 10)
    good = open(os.path.join(d, "good.vpk"), "rb").read()
    open(os.path.join(d, "trunc.vpk"), "wb").write(good[:len(good) // 2])

def patch_cd(path, usize=None, crc=None):
    b = bytearray(open(path, "rb").read())
    i = b.find(b"PK\x01\x02")
    if crc is not None: b[i + 16:i + 20] = struct.pack("<I", crc)
    if usize is not None: b[i + 24:i + 28] = struct.pack("<I", usize)
    open(path, "wb").write(b)

if __name__ == "__main__":
    if sys.argv[1] == "--check":
        root, tpl = sys.argv[2], open(sys.argv[3], "rb").read()
        got = open(os.path.join(root, "out_head.bin"), "rb").read()
        assert got == expected_head(tpl, CID), "head.bin differs from the Python model"
        print("head.bin matches the independent Python model")
    else:
        root, tpl = sys.argv[1], sys.argv[2]
        make(root)
        open(os.path.join(root, "ux0", "data", "pvremote", "head.bin"), "wb").write(open(tpl, "rb").read())
