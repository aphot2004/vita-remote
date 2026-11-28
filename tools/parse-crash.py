#!/usr/bin/env python3
"""Best-effort reader for a Vita *.psp2dmp crash dump (gzip'd ELF core with Sony notes).
Prints modules (with segment ranges), threads (name/uid) and, for each thread register record, any
word that falls inside a loaded module as `module+offset` (resolve offsets with
arm-vita-eabi-objdump/addr2line on the module's ELF). The register-field layout is INFERRED from two
dumps (words 16..19 of each 0x178-byte record looked like [?, sp, lr, pc]); a pc of 0 means a call
through a NULL pointer (that is how the SceNet weak-import crash looked). Treat as a hint, not truth.
usage: parse-crash.py dump.psp2dmp"""
import gzip, struct, sys, re
def notes(d):
    off, = struct.unpack_from('<I', d, 28); es, n = struct.unpack_from('<HH', d, 42); out = {}
    for i in range(n):
        t, o, va, pa, fs, ms, fl, al = struct.unpack_from('<8I', d, off+i*es)
        if t != 4: continue
        p, end = o, o+fs
        while p < end:
            ns, ds, ty = struct.unpack_from('<3I', d, p); name = d[p+12:p+12+ns].rstrip(b'\0').decode()
            dp = p+12+((ns+3) & ~3); out[name] = d[dp:dp+ds]; p = dp+((ds+3) & ~3)
    return out
def main():
    raw = open(sys.argv[1], 'rb').read()
    d = gzip.decompress(raw) if raw[:2] == b'\x1f\x8b' else raw
    nt = notes(d)
    mods = []                                   # (name, base, size) from MODULE_INFO: 0x? stride varies, scan for names
    mi = nt.get('MODULE_INFO', b'')
    for m in re.finditer(rb'[A-Za-z_][A-Za-z0-9_]{3,30}\x00', mi):
        i = m.start(); nm = m.group().rstrip(b'\0').decode()
        segs = [struct.unpack_from('<II', mi, j) for j in range(i+0x30, i+0x30+0x40, 8) if j+8 <= len(mi)]
        segs = [(a, s) for a, s in segs if 0x81000000 <= a < 0x90000000 and 0 < s < 0x2000000]
        if segs: mods.append((nm, segs))
    print('modules:'); [print('  %-24s %s' % (n, ' '.join('%08x+%x' % s for s in sg))) for n, sg in mods]
    ti = nt.get('THREAD_INFO', b''); names = re.findall(rb'[A-Za-z_@][A-Za-z0-9_@ ]{3,30}\x00', ti)
    print('thread names:', [x.rstrip(b'\0').decode() for x in names])
    r = nt.get('THREAD_REG_INFO', b'')
    for k in range(len(r)//0x178):
        w = struct.unpack_from('<94I', r, k*0x178)
        hits = [(i, x) for i, x in enumerate(w) if any(a <= x < a+s for _, sg in mods for a, s in sg)]
        print('thread rec %d uid=0x%x words16-19=%s' % (k, w[3], [hex(x) for x in w[16:20]]))
        for i, x in hits:
            for n, sg in mods:
                for a, s in sg:
                    if a <= x < a+s: print('    w%d = %08x  %s+0x%x' % (i, x, n, x-a))
main()
