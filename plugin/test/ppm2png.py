"""ppm2png.py IN.ppm OUT.png - stdlib P6 -> PNG (used for dist/overlay-preview.png)."""
import struct, sys, zlib
d = open(sys.argv[1], "rb").read()
hdr = d.split(b"\n", 3)
w, h = map(int, hdr[1].split())
px = hdr[3]
raw = b"".join(b"\0" + px[y * w * 3:(y + 1) * w * 3] for y in range(h))
chunk = lambda t, b: struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b))
open(sys.argv[2], "wb").write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                              + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
