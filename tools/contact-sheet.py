#!/usr/bin/env python3
"""Tile several 480x272 RGB PNGs from vita_remote.py into one image (stdlib only).
usage: contact-sheet.py out.png in1.png in2.png ...   (3 columns)"""
import zlib, struct, sys
def readpng(p):
    d = open(p, 'rb').read(); pos = 8; idat = b''
    while pos < len(d):
        n, = struct.unpack('>I', d[pos:pos+4]); t = d[pos+4:pos+8]; c = d[pos+8:pos+8+n]
        if t == b'IHDR': w, h = struct.unpack('>II', c[:8])
        if t == b'IDAT': idat += c
        pos += 12 + n
    raw = zlib.decompress(idat)
    return w, h, [raw[y*(w*3+1)+1:(y+1)*(w*3+1)] for y in range(h)]
def main():
    files = sys.argv[2:]; cols = 3; imgs = [readpng(f) for f in files]
    while len(imgs) % cols: imgs.append(imgs[-1])
    w, h, _ = imgs[0]; out = []
    for r in range(len(imgs)//cols):
        for y in range(h):
            out.append(b'\0' + b''.join(imgs[r*cols+c][2][y] for c in range(cols)))
    def ch(t, dd): c = struct.pack('>I', len(dd)) + t + dd; return c + struct.pack('>I', zlib.crc32(t+dd))
    open(sys.argv[1], 'wb').write(b'\x89PNG\r\n\x1a\n' + ch(b'IHDR', struct.pack('>IIBBBBB', w*cols, h*(len(imgs)//cols), 8, 2, 0, 0, 0)) + ch(b'IDAT', zlib.compress(b''.join(out))) + ch(b'IEND', b''))
main()
