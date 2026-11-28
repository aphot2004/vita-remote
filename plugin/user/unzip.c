/* unzip.c - minimal, defensive ZIP (VPK) extractor.
 *
 * Own implementation over zlib's raw inflate. No heap: all buffers live in the
 * caller's `work` block (UNZIP_WORK bytes) and zlib allocates from a bump arena
 * inside it (zcalloc/zcfree below replace zlib's malloc-based ones).
 *
 * Pass 1 walks the whole central directory and rejects the archive before
 * anything is written if any entry has an unsafe name ('..', absolute, '\',
 * ':' or control characters), is encrypted, uses a method other than
 * stored/deflate, is ZIP64, or if the declared sizes exceed the limits.
 * Pass 2 extracts; a stream never writes more than its declared size (zip
 * bombs stop there) and must end with exactly that size and a matching CRC. */
#include <psp2/io/fcntl.h>
#include <psp2/io/stat.h>
#include <psp2/kernel/clib.h>
#include <psp2/kernel/processmgr.h>
#include <zlib.h>
#include "user.h"

#define BUF_SZ      0x10000u                 /* input / output chunk           */
#define ARENA_OFF   (2u * BUF_SZ)
#define ARENA_SZ    (UNZIP_WORK - ARENA_OFF)
#define MAX_NAME    200
#define MAX_PATH    256
#define MAX_TOTAL   (3ull * 1024 * 1024 * 1024)   /* sum of uncompressed sizes */
#define MAX_ENTRIES 20000u

/* ---- zlib allocator: bump arena, reset per entry ---- */
static uint8_t *g_arena;
static uint32_t g_arena_used;

voidpf zcalloc(voidpf opaque, unsigned items, unsigned size)
{
	(void)opaque;
	uint64_t n = (uint64_t)items * size;
	n = (n + 7u) & ~7ull;
	if (!g_arena || n > ARENA_SZ - g_arena_used)
		return Z_NULL;
	void *p = g_arena + g_arena_used;
	g_arena_used += (uint32_t)n;
	sceClibMemset(p, 0, (SceSize)n);
	return p;
}

void zcfree(voidpf opaque, voidpf ptr)
{
	(void)opaque; (void)ptr;     /* the arena is reset per entry */
}

static uint16_t le16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }
static uint32_t le32(const uint8_t *p)
{
	return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static int read_at(SceUID fd, uint32_t off, void *buf, uint32_t len)
{
	if (sceIoLseek(fd, off, SCE_SEEK_SET) != (SceOff)off)
		return -1;
	uint32_t got = 0;
	while (got < len) {
		int r = sceIoRead(fd, (uint8_t *)buf + got, len - got);
		if (r <= 0)
			return -1;
		got += (uint32_t)r;
	}
	return 0;
}

static int write_all(SceUID fd, const void *buf, uint32_t len)
{
	uint32_t put = 0;
	while (put < len) {
		int r = sceIoWrite(fd, (const uint8_t *)buf + put, len - put);
		if (r <= 0)
			return -1;
		put += (uint32_t)r;
	}
	return 0;
}

static int name_ok(const char *n, int len)
{
	if (len <= 0 || len > MAX_NAME || n[0] == '/')
		return 0;
	int comp = 0;                       /* start of the current component */
	for (int i = 0; i <= len; i++) {
		char ch = i < len ? n[i] : '/';
		if (i < len && ((unsigned char)ch < 0x20 || ch == 0x7F || ch == '\\' || ch == ':'))
			return 0;
		if (ch != '/')
			continue;
		int cl = i - comp;
		if (cl == 0 && i != len)        /* "//" (a trailing '/' is a dir entry) */
			return 0;
		if ((cl == 1 && n[comp] == '.') || (cl == 2 && n[comp] == '.' && n[comp + 1] == '.'))
			return 0;
		comp = i + 1;
	}
	return 1;
}

static void mkdir_parents(char *path, int from)
{
	for (int i = from; path[i]; i++) {
		if (path[i] != '/')
			continue;
		path[i] = 0;
		sceIoMkdir(path, 0777);
		path[i] = '/';
	}
}

typedef struct Entry {
	uint16_t flags, method, nlen;
	uint32_t crc, csize, usize, local_off;
	char     name[MAX_NAME + 1];
} Entry;

/* Read central directory entry at *pos (bounded by end); advances *pos. */
static int cd_entry(SceUID fd, uint32_t *pos, uint32_t end, Entry *e, char *err, int errlen)
{
	uint8_t h[46];
	if (*pos > end || end - *pos < 46 || read_at(fd, *pos, h, 46) < 0 || le32(h) != 0x02014b50u) {
		sceClibSnprintf(err, errlen, "bad central directory");
		return -1;
	}
	e->flags = le16(h + 8);
	e->method = le16(h + 10);
	e->crc = le32(h + 16);
	e->csize = le32(h + 20);
	e->usize = le32(h + 24);
	e->nlen = le16(h + 28);
	uint32_t skip = 46u + e->nlen + le16(h + 30) + le16(h + 32);
	e->local_off = le32(h + 42);
	if (e->nlen == 0 || e->nlen > MAX_NAME || skip > end - *pos ||
	    read_at(fd, *pos + 46, e->name, e->nlen) < 0) {
		sceClibSnprintf(err, errlen, "bad entry name");
		return -1;
	}
	e->name[e->nlen] = 0;
	*pos += skip;
	if (!name_ok(e->name, e->nlen)) {
		sceClibSnprintf(err, errlen, "unsafe path in archive");
		return -1;
	}
	if (e->flags & 1) {
		sceClibSnprintf(err, errlen, "encrypted entry");
		return -1;
	}
	if (e->method != 0 && e->method != 8) {
		sceClibSnprintf(err, errlen, "unsupported method %u", e->method);
		return -1;
	}
	if (e->csize == 0xFFFFFFFFu || e->usize == 0xFFFFFFFFu || e->local_off == 0xFFFFFFFFu) {
		sceClibSnprintf(err, errlen, "zip64 not supported");
		return -1;
	}
	if (e->method == 0 && e->csize != e->usize) {
		sceClibSnprintf(err, errlen, "stored size mismatch");
		return -1;
	}
	return 0;
}

static int extract_one(SceUID zfd, uint32_t zsize, const Entry *e, const char *out,
                       uint8_t *in, uint8_t *obuf, volatile int *cancel, char *err, int errlen)
{
	uint8_t lh[30];
	if (read_at(zfd, e->local_off, lh, 30) < 0 || le32(lh) != 0x04034b50u) {
		sceClibSnprintf(err, errlen, "bad local header");
		return -1;
	}
	uint64_t data = (uint64_t)e->local_off + 30u + le16(lh + 26) + le16(lh + 28);
	if (data + e->csize > zsize) {
		sceClibSnprintf(err, errlen, "entry past end of file");
		return -1;
	}
	SceUID ofd = sceIoOpen(out, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_TRUNC, 0666);
	if (ofd < 0) {
		sceClibSnprintf(err, errlen, "create failed 0x%08x", (unsigned)ofd);
		return -1;
	}
	int rc = -1;
	uint32_t crc = crc32(0L, Z_NULL, 0);
	uint32_t pos = (uint32_t)data, left = e->csize, written = 0;
	z_stream zs;
	int zinit = 0;
	if (e->method == 8) {
		sceClibMemset(&zs, 0, sizeof(zs));
		g_arena_used = 0;
		zs.zalloc = zcalloc;
		zs.zfree = zcfree;
		if (inflateInit2(&zs, -MAX_WBITS) != Z_OK) {
			sceClibSnprintf(err, errlen, "inflateInit failed");
			goto out;
		}
		zinit = 1;
	}
	if (e->method == 0) {
		while (left > 0) {
			uint32_t n = left < BUF_SZ ? left : BUF_SZ;
			if (*cancel) {
				sceClibSnprintf(err, errlen, "cancelled");
				goto out;
			}
			if (read_at(zfd, pos, in, n) < 0) {
				sceClibSnprintf(err, errlen, "read failed");
				goto out;
			}
			if (write_all(ofd, in, n) < 0) {
				sceClibSnprintf(err, errlen, "write failed (disk full?)");
				goto out;
			}
			crc = crc32(crc, in, n);
			pos += n;
			left -= n;
			written += n;
		}
	} else {
		zs.avail_in = 0;
		for (;;) {                    /* each pass consumes input or yields output */
			if (*cancel) {
				sceClibSnprintf(err, errlen, "cancelled");
				goto out;
			}
			if (zs.avail_in == 0 && left > 0) {
				uint32_t n = left < BUF_SZ ? left : BUF_SZ;
				if (read_at(zfd, pos, in, n) < 0) {
					sceClibSnprintf(err, errlen, "read failed");
					goto out;
				}
				pos += n;
				left -= n;
				zs.next_in = in;
				zs.avail_in = n;
			}
			zs.next_out = obuf;
			zs.avail_out = BUF_SZ;
			int zr = inflate(&zs, Z_NO_FLUSH);
			if (zr != Z_OK && zr != Z_STREAM_END) {
				sceClibSnprintf(err, errlen, zr == Z_BUF_ERROR ? "truncated deflate stream"
				                                               : "inflate error %d", zr);
				goto out;
			}
			uint32_t got = BUF_SZ - zs.avail_out;
			if (got > e->usize - written) {          /* more than declared: bomb/corrupt */
				sceClibSnprintf(err, errlen, "entry larger than declared");
				goto out;
			}
			if (got && write_all(ofd, obuf, got) < 0) {
				sceClibSnprintf(err, errlen, "write failed (disk full?)");
				goto out;
			}
			crc = crc32(crc, obuf, got);
			written += got;
			if (zr == Z_STREAM_END)
				break;
		}
	}
	if (written != e->usize || crc != e->crc) {
		sceClibSnprintf(err, errlen, "size/crc mismatch");
		goto out;
	}
	rc = 0;
out:
	if (zinit)
		inflateEnd(&zs);
	if (sceIoClose(ofd) < 0 && rc == 0) {
		sceClibSnprintf(err, errlen, "close failed");
		rc = -1;
	}
	return rc;
}

int unzip_all(const char *path, const char *dst, void *work, UnzipProgress *pr,
              volatile int *cancel, char *err, int errlen)
{
	uint8_t *in = work, *obuf = (uint8_t *)work + BUF_SZ;
	static Entry e;                       /* off the worker stack */
	static char out[MAX_PATH];
	g_arena = (uint8_t *)work + ARENA_OFF;
	pr->done = pr->total = 0;

	SceUID fd = sceIoOpen(path, SCE_O_RDONLY, 0);
	if (fd < 0) {
		sceClibSnprintf(err, errlen, "open failed 0x%08x", (unsigned)fd);
		return -1;
	}
	int rc = -1;
	SceOff fsz = sceIoLseek(fd, 0, SCE_SEEK_END);
	if (fsz < 22 || fsz > 0xFFFFFFFFll) {
		sceClibSnprintf(err, errlen, "not a zip (or > 4 GiB)");
		goto out;
	}
	uint32_t size = (uint32_t)fsz;
	/* End of central directory: last 22 bytes + up to 64 KiB comment. */
	uint32_t tail = size < 22u + 0xFFFFu ? size : 22u + 0xFFFFu;   /* <= 2*BUF_SZ */
	if (read_at(fd, size - tail, in, tail) < 0) {
		sceClibSnprintf(err, errlen, "read failed");
		goto out;
	}
	int eocd = -1;
	for (int i = (int)tail - 22; i >= 0; i--)
		if (le32(in + i) == 0x06054b50u && (uint32_t)i + 22u + le16(in + i + 20) == tail) {
			eocd = i;
			break;
		}
	if (eocd < 0) {
		sceClibSnprintf(err, errlen, "not a zip (no end record)");
		goto out;
	}
	const uint8_t *er = in + eocd;
	uint32_t count = le16(er + 10), cd_size = le32(er + 12), cd_off = le32(er + 16);
	if (le16(er + 4) != 0 || le16(er + 6) != 0 || le16(er + 8) != count ||
	    count == 0xFFFF || cd_off == 0xFFFFFFFFu || count == 0 || count > MAX_ENTRIES ||
	    (uint64_t)cd_off + cd_size > size - tail + (uint32_t)eocd) {
		sceClibSnprintf(err, errlen, "unsupported zip (multi-disk/zip64/empty)");
		goto out;
	}
	uint32_t cd_end = cd_off + cd_size;

	/* Pass 1: validate everything before writing a byte. */
	uint64_t total = 0;
	uint32_t pos = cd_off;
	for (uint32_t i = 0; i < count; i++) {
		if (cd_entry(fd, &pos, cd_end, &e, err, errlen) < 0)
			goto out;
		total += e.usize;
		if (total > MAX_TOTAL) {
			sceClibSnprintf(err, errlen, "archive expands beyond %u MiB",
			                (unsigned)(MAX_TOTAL >> 20));
			goto out;
		}
	}
	pr->total = count;

	/* Pass 2: extract. */
	int dl = sceClibSnprintf(out, sizeof(out), "%s/", dst);
	if (dl <= 0 || dl >= (int)sizeof(out)) {
		sceClibSnprintf(err, errlen, "destination too long");
		goto out;
	}
	pos = cd_off;
	for (uint32_t i = 0; i < count; i++) {
		if (*cancel) {
			sceClibSnprintf(err, errlen, "cancelled");
			goto out;
		}
		if (cd_entry(fd, &pos, cd_end, &e, err, errlen) < 0)
			goto out;
		if (dl + e.nlen >= (int)sizeof(out)) {
			sceClibSnprintf(err, errlen, "path too long");
			goto out;
		}
		sceClibMemcpy(out + dl, e.name, e.nlen + 1u);
		mkdir_parents(out, dl);
		if (e.name[e.nlen - 1] != '/') {
			if (extract_one(fd, size, &e, out, in, obuf, cancel, err, errlen) < 0) {
				int el = (int)sceClibStrnlen(err, errlen);
				if (el < errlen - 2)    /* name the failing entry when there is room */
					sceClibSnprintf(err + el, errlen - el, " (%s)", e.name);
				goto out;
			}
		}
		pr->done = i + 1;
		if (imp_ok((const void *)sceKernelPowerTick))
			sceKernelPowerTick(SCE_KERNEL_POWER_TICK_DISABLE_AUTO_SUSPEND);
	}
	rc = 0;
out:
	sceIoClose(fd);
	g_arena = NULL;
	return rc;
}
