/* crash.c - `crashes` / `crash [name]`: list and summarize ux0:data/psp2core-*.psp2dmp ON the Vita.
 * Port of tools/parse-crash.py (same HEURISTICS: module names are found by scanning MODULE_INFO,
 * register words 16..19 of each 0x178-byte THREAD_REG_INFO record are read as [?, sp, lr, pc], the
 * first record is reported as the crashed thread). The dump is gzip'd (or raw) ELF; it is inflated as
 * a stream, only the PT_NOTE segments are kept (bounded buffer). Output convention (ext cmds):
 * return text length; a body starting "err " is a single error line; -2 = not our command. */
#include <psp2/io/fcntl.h>
#include <psp2/io/dirent.h>
#include <psp2/io/stat.h>
#include <psp2/kernel/clib.h>
#include <psp2/kernel/sysmem.h>
#include <zlib.h>
#include "user.h"

#define DMP_DIR "ux0:data"
#define MAXC    32
#define N_ARENA 0x10000
#define N_IN    0x4000
#define N_SCR   0x4000
#define N_NOTES 0x38000
#define N_BLOCK (N_ARENA + N_IN + N_SCR + N_NOTES)
#define MAXMOD  48
#define MAXSEG  4
#define MAXPH   128

typedef struct { char name[96]; char when[20]; uint32_t size; uint64_t key; } CEnt;

static int cprintf(char *out, int cap, int n, const char *fmt, ...) __attribute__((format(printf, 4, 5)));
static int cprintf(char *out, int cap, int n, const char *fmt, ...)
{
	if (n >= cap - 1)
		return n;
	__builtin_va_list ap;
	__builtin_va_start(ap, fmt);
	int r = sceClibVsnprintf(out + n, cap - n, fmt, ap);
	__builtin_va_end(ap);
	if (r < 0)
		return n;
	return r >= cap - n ? cap - 1 : n + r;
}

static int name_ok(const char *s)
{
	int n = (int)sceClibStrnlen(s, 100);
	if (n < 18 || n > 95 || sceClibStrncmp(s, "psp2core-", 9) != 0 ||
	    sceClibStrncmp(s + n - 8, ".psp2dmp", 8) != 0)
		return 0;
	for (int i = 0; i < n; i++)
		if (s[i] == '/' || s[i] == ':' || s[i] == '\\' || (s[i] == '.' && s[i + 1] == '.'))
			return 0;
	return 1;
}

static uint64_t tkey(const SceDateTime *t)
{
	return ((((((uint64_t)t->year * 13 + t->month) * 32 + t->day) * 24 + t->hour) * 60 + t->minute) * 60 + t->second);
}

static int list_dumps(CEnt *e, int *total)
{
	int n = 0;
	*total = 0;
	SceUID d = sceIoDopen(DMP_DIR);
	if (d < 0)
		return d;
	SceIoDirent ent;
	while (sceIoDread(d, &ent) > 0) {
		ent.d_name[sizeof(ent.d_name) - 1] = 0;
		if (!name_ok(ent.d_name))
			continue;
		(*total)++;
		CEnt c;
		const SceDateTime *t = &ent.d_stat.st_mtime;
		sceClibSnprintf(c.name, sizeof(c.name), "%s", ent.d_name);
		sceClibSnprintf(c.when, sizeof(c.when), "%04d-%02d-%02d %02d:%02d", t->year, t->month, t->day,
		                t->hour, t->minute);
		c.size = (uint32_t)ent.d_stat.st_size;
		c.key = tkey(t);
		int i = n;
		if (n < MAXC)
			n++;
		else if (e[MAXC - 1].key >= c.key)
			continue;
		else
			i = MAXC - 1;
		while (i > 0 && e[i - 1].key < c.key) {
			e[i] = e[i - 1];
			i--;
		}
		e[i] = c;
	}
	sceIoDclose(d);
	return n;
}

/* ---- streaming reader over a gzip/raw file ---- */
typedef struct {
	SceUID fd;
	int gz, eof;
	z_stream zs;
	uint8_t *arena, *in;
	uint32_t used;
} Dec;
static Dec g_dec;

static voidpf dzalloc(voidpf o, unsigned items, unsigned size)
{
	Dec *d = o;
	uint32_t n = (items * size + 7u) & ~7u;
	if (n > N_ARENA - d->used)
		return Z_NULL;
	void *p = d->arena + d->used;
	d->used += n;
	sceClibMemset(p, 0, n);
	return p;
}
static void dzfree(voidpf o, voidpf p) { (void)o; (void)p; }

/* dst NULL = discard. Returns bytes produced (< n at end of data) or <0. */
static int dec_read(Dec *d, uint8_t *dst, uint32_t n, uint8_t *scr)
{
	uint32_t got = 0;
	while (got < n) {
		uint32_t want = n - got;
		uint8_t *p = dst ? dst + got : scr;
		if (!dst && want > N_SCR)
			want = N_SCR;
		if (!d->gz) {
			int r = sceIoRead(d->fd, p, want);
			if (r < 0)
				return r;
			if (r == 0)
				break;
			got += (uint32_t)r;
			continue;
		}
		if (d->zs.avail_in == 0 && !d->eof) {
			int r = sceIoRead(d->fd, d->in, N_IN);
			if (r < 0)
				return r;
			if (r == 0)
				d->eof = 1;
			d->zs.next_in = d->in;
			d->zs.avail_in = (uInt)r;
		}
		d->zs.next_out = p;
		d->zs.avail_out = want;
		int z = inflate(&d->zs, Z_NO_FLUSH);
		got += want - d->zs.avail_out;
		if (z == Z_STREAM_END)
			break;
		if (z != Z_OK && z != Z_BUF_ERROR)
			return -1;
		if (z == Z_BUF_ERROR && d->eof && d->zs.avail_in == 0)
			break;
	}
	return (int)got;
}

static uint32_t u32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }
static uint32_t rd32(const uint8_t *b, int len, int off)
{
	return off >= 0 && off + 4 <= len ? u32(b + off) : 0;
}

typedef struct { const uint8_t *p; int n; } Blob;
static int nm_is(const uint8_t *nm, uint32_t ns, const char *want)
{
	uint32_t l = (uint32_t)sceClibStrnlen(want, 32);
	if (ns < l || sceClibMemcmp(nm, want, l) != 0)
		return 0;
	for (uint32_t i = l; i < ns; i++)
		if (nm[i])
			return 0;
	return 1;
}
typedef struct { char name[32]; uint32_t seg[MAXSEG][2]; int ns; } Mod;

static int is_nc(uint8_t c)
{
	return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_';
}

/* MODULE_INFO name scan: regex [A-Za-z_][A-Za-z0-9_]{3,30}\0 (see parse-crash.py). */
static int scan_modules(Blob mi, Mod *m)
{
	int nm = 0;
	for (int i = 0; i < mi.n && nm < MAXMOD;) {
		uint8_t c = mi.p[i];
		int j = i;
		while (j < mi.n && j - i < 32 && is_nc(mi.p[j]))
			j++;
		int len = j - i;
		if (((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || c == '_') && len >= 4 && len <= 31 &&
		    j < mi.n && mi.p[j] == 0) {
			Mod *x = &m[nm];
			sceClibMemcpy(x->name, mi.p + i, len);
			x->name[len] = 0;
			x->ns = 0;
			for (int k = i + 0x30; k + 8 <= mi.n && k < i + 0x70 && x->ns < MAXSEG; k += 8) {
				uint32_t a = u32(mi.p + k), s = u32(mi.p + k + 4);
				if (a >= 0x81000000u && a < 0x90000000u && s > 0 && s < 0x2000000u) {
					x->seg[x->ns][0] = a;
					x->seg[x->ns][1] = s;
					x->ns++;
				}
			}
			if (x->ns)
				nm++;
			i = j + 1;
		} else {
			i++;
		}
	}
	return nm;
}

static int find_mod(const Mod *m, int nm, uint32_t x, uint32_t *off)
{
	for (int i = 0; i < nm; i++)
		for (int s = 0; s < m[i].ns; s++)
			if (x >= m[i].seg[s][0] && x - m[i].seg[s][0] < m[i].seg[s][1]) {
				*off = x - m[i].seg[s][0];
				return i;
			}
	return -1;
}

static int fmt_addr(char *out, int cap, int n, const char *lbl, uint32_t x, const Mod *m, int nm)
{
	uint32_t off;
	int i = find_mod(m, nm, x & ~1u, &off);
	if (i >= 0)
		return cprintf(out, cap, n, "%s=0x%08x %s+0x%x\n", lbl, (unsigned)x, m[i].name, (unsigned)off);
	return cprintf(out, cap, n, "%s=0x%08x%s\n", lbl, (unsigned)x, x == 0 ? " (NULL call?)" : "");
}

/* Pure: notes blobs -> summary text. Returns text length. */
static int summarize(Blob mi, Blob ti, Blob ri, char *out, int cap)
{
	static Mod mods[MAXMOD];
	int nm = scan_modules(mi, mods), n = 0;
	int nrec = ri.n / 0x178;
	/* thread names: same scan as the python (indexed by record, a guess) */
	char tn[8][32];
	int nt = 0;
	for (int i = 0; i < ti.n && nt < 8;) {
		int j = i;
		while (j < ti.n && j - i < 32 && (is_nc(ti.p[j]) || ti.p[j] == '@' || ti.p[j] == ' '))
			j++;
		if ((ti.p[i] == '@' || ti.p[i] == '_' || (ti.p[i] | 0x20) >= 'a') && j - i >= 4 && j - i <= 31 &&
		    j < ti.n && ti.p[j] == 0) {
			sceClibMemcpy(tn[nt], ti.p + i, j - i);
			tn[nt++][j - i] = 0;
			i = j + 1;
		} else {
			i++;
		}
	}
	if (nrec == 0)
		n = cprintf(out, cap, n, "no THREAD_REG_INFO in dump (modules=%d)\n", nm);
	for (int k = 0; k < nrec && k < 8; k++) {
		const uint8_t *r = ri.p + k * 0x178;
		uint32_t pc = rd32(r, 0x178, 19 * 4);
		n = cprintf(out, cap, n, "%s thread rec %d uid=0x%x name=%s\n", k ? "other" : "CRASHED?", k,
		            (unsigned)rd32(r, 0x178, 3 * 4), nrec == nt ? tn[k] : "?");
		n = fmt_addr(out, cap, n, " pc", pc, mods, nm);
		n = fmt_addr(out, cap, n, " lr", rd32(r, 0x178, 18 * 4), mods, nm);
		n = cprintf(out, cap, n, " sp=0x%08x\n", (unsigned)rd32(r, 0x178, 17 * 4));
		if (k == 0)
			for (int w = 0, h = 0; w < 94 && h < 12; w++) {
				uint32_t x = rd32(r, 0x178, w * 4), off;
				int i = find_mod(mods, nm, x, &off);
				if (i >= 0 && w != 18 && w != 19) {
					n = cprintf(out, cap, n, " w%d=0x%08x %s+0x%x\n", w, (unsigned)x, mods[i].name, (unsigned)off);
					h++;
				}
			}
	}
	n = cprintf(out, cap, n, "modules (%d, offsets are into the segment list order):\n", nm);
	for (int i = 0; i < nm; i++)
		n = cprintf(out, cap, n, " %-24s %08x+%x\n", mods[i].name, (unsigned)mods[i].seg[0][0],
		            (unsigned)mods[i].seg[0][1]);
	return n;
}

static int cmd_crash(const char *want, char *out, int cap)
{
	static CEnt e[MAXC];
	char name[96];
	int total, n = list_dumps(e, &total);
	if (want) {
		if (!name_ok(want))
			return cprintf(out, cap, 0, "err bad dump name (psp2core-*.psp2dmp in %s)", DMP_DIR);
		sceClibSnprintf(name, sizeof(name), "%s", want);
	} else if (n > 0) {
		sceClibSnprintf(name, sizeof(name), "%s", e[0].name);
	} else {
		return cprintf(out, cap, 0, "err no crash dumps in %s", DMP_DIR);
	}
	char path[128];
	sceClibSnprintf(path, sizeof(path), DMP_DIR "/%s", name);

	SceUID mb = sceKernelAllocMemBlock("PvrCrash", SCE_KERNEL_MEMBLOCK_TYPE_USER_RW, N_BLOCK, NULL);
	uint8_t *base = NULL;
	if (mb < 0 || sceKernelGetMemBlockBase(mb, (void **)&base) < 0 || !base) {
		if (mb >= 0)
			sceKernelFreeMemBlock(mb);
		return cprintf(out, cap, 0, "err no memory for crash parse (0x%08x)", (unsigned)mb);
	}
	Dec *d = &g_dec;
	sceClibMemset(d, 0, sizeof(*d));
	d->arena = base;
	d->in = base + N_ARENA;
	uint8_t *scr = d->in + N_IN, *notes = scr + N_SCR;
	int len = 0;
	d->fd = sceIoOpen(path, SCE_O_RDONLY, 0);
	if (d->fd < 0) {
		len = cprintf(out, cap, 0, "err open %s 0x%08x", name, (unsigned)d->fd);
		goto done;
	}
	uint8_t h[64];
	int r = sceIoRead(d->fd, h, 2);
	d->gz = r == 2 && h[0] == 0x1f && h[1] == 0x8b;
	sceIoLseek(d->fd, 0, SCE_SEEK_SET);
	if (d->gz) {
		d->zs.zalloc = dzalloc;
		d->zs.zfree = dzfree;
		d->zs.opaque = d;
		if (inflateInit2(&d->zs, 15 + 16) != Z_OK) {
			len = cprintf(out, cap, 0, "err inflateInit");
			goto done;
		}
	}
	uint32_t pos = 0;
	if (dec_read(d, h, 52, scr) != 52 || sceClibMemcmp(h, "\177ELF", 4) != 0) {
		len = cprintf(out, cap, 0, "err %s: not an ELF core (gz=%d)", name, d->gz);
		goto done;
	}
	pos = 52;
	uint32_t phoff = u32(h + 28), es = h[42] | h[43] << 8, pn = h[44] | h[45] << 8;
	if (phoff < 52 || phoff > 0x1000 || es < 32 || es > 64 || pn == 0 || pn > MAXPH) {
		len = cprintf(out, cap, 0, "err %s: odd ELF header", name);
		goto done;
	}
	if (dec_read(d, NULL, phoff - 52, scr) != (int)(phoff - 52) ||
	    dec_read(d, notes, es * pn, scr) != (int)(es * pn)) {
		len = cprintf(out, cap, 0, "err %s: truncated", name);
		goto done;
	}
	pos = phoff + es * pn;
	uint32_t so[MAXPH], ss[MAXPH];
	int nseg = 0;
	for (uint32_t i = 0; i < pn; i++) {
		const uint8_t *ph = notes + i * es;
		if (u32(ph) != 4 || u32(ph + 16) == 0 || nseg >= MAXPH)
			continue;
		int j = nseg++;            /* insertion sort by file offset */
		while (j > 0 && so[j - 1] > u32(ph + 4)) {
			so[j] = so[j - 1];
			ss[j] = ss[j - 1];
			j--;
		}
		so[j] = u32(ph + 4);
		ss[j] = u32(ph + 16);
	}
	Blob mi = { 0, 0 }, ti = { 0, 0 }, ri = { 0, 0 };
	uint32_t used = 0;
	int trunc = 0;
	for (int s = 0; s < nseg; s++) {
		if (so[s] < pos || dec_read(d, NULL, so[s] - pos, scr) != (int)(so[s] - pos))
			break;
		uint32_t take = ss[s] > N_NOTES - used ? N_NOTES - used : ss[s];
		trunc |= take < ss[s];
		if (dec_read(d, notes + used, take, scr) != (int)take)
			break;
		pos = so[s] + take;
		if (take < ss[s]) {
			if (dec_read(d, NULL, ss[s] - take, scr) < 0)
				break;
			pos = so[s] + ss[s];
		}
		for (uint32_t p = used; p + 12 <= used + take;) {
			uint32_t ns = u32(notes + p), ds = u32(notes + p + 4);
			uint32_t dp = p + 12 + ((ns + 3) & ~3u);
			if (ns > 64 || dp > used + take || ds > used + take - dp)
				break;
			Blob b = { notes + dp, (int)ds };
			if (nm_is(notes + p + 12, ns, "MODULE_INFO"))
				mi = b;
			else if (nm_is(notes + p + 12, ns, "THREAD_INFO"))
				ti = b;
			else if (nm_is(notes + p + 12, ns, "THREAD_REG_INFO"))
				ri = b;
			p = dp + ((ds + 3) & ~3u);
		}
		used += take;
		if (mi.p && ti.p && ri.p)   /* later PT_NOTEs are memory pages */
			break;
	}
	if (!mi.p && !ri.p) {
		len = cprintf(out, cap, 0, "err %s: no module/thread notes found", name);
		goto done;
	}
	len = cprintf(out, cap, 0, "dump %s%s\n", name, trunc ? " (notes truncated)" : "");
	len += summarize(mi, ti, ri, out + len, cap - len);
done:
	if (d->gz && d->zs.state)
		inflateEnd(&d->zs);
	if (d->fd >= 0)
		sceIoClose(d->fd);
	sceKernelFreeMemBlock(mb);
	return len;
}

int crash_cmd(int ac, char **av, char *out, int cap)
{
	if (sceClibStrncmp(av[0], "crashes", 8) == 0) {
		static CEnt e[MAXC];
		int total, n = list_dumps(e, &total), len = 0;
		if (n < 0)
			return cprintf(out, cap, 0, "err opendir " DMP_DIR " 0x%08x", (unsigned)n);
		if (n == 0)
			return cprintf(out, cap, 0, "ok no crash dumps");
		for (int i = 0; i < n && i < 10; i++)
			len = cprintf(out, cap, len, "%s %u %s\n", e[i].name, (unsigned)e[i].size, e[i].when);
		return len;
	}
	if (sceClibStrncmp(av[0], "crash", 6) == 0)
		return cmd_crash(ac > 1 ? av[1] : NULL, out, cap);
	return -2;
}
