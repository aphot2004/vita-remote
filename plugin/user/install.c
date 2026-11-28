/* install.c - `install <vpk>`: extract to ux0:temp/pkg, add head.bin if the VPK
 * has none, then hand the folder to ScePromoterUtil - the same sequence of
 * system calls VitaShell's package installer uses (own implementation; the
 * head.bin digest procedure follows VitaShell's documented format, GPL-3.0
 * project, no code copied). Runs on its own worker thread; one install at a
 * time; ux0:temp/pkg is removed on every exit path. */
#include <psp2/io/fcntl.h>
#include <psp2/io/stat.h>
#include <psp2/io/dirent.h>
#include <psp2/kernel/clib.h>
#include <psp2/kernel/sysmem.h>
#include <psp2/kernel/threadmgr.h>
#include "user.h"

#define PKG_DIR   "ux0:temp/pkg"
#define HEAD_BIN  PKG_DIR "/sce_sys/package/head.bin"
#define SFO_PATH  PKG_DIR "/sce_sys/param.sfo"
#define SFO_MAX   0x10000
#define HEAD_MAX  0x2000

enum { ST_IDLE, ST_RUN, ST_OK, ST_FAIL };

static SceUID          g_th = -1;
static volatile int    g_state = ST_IDLE;
static volatile int    g_cancel;
static const char *volatile g_stage = "idle";
static const char *volatile g_failed_at = "";
static char            g_path[256];
static char            g_msg[96];          /* result detail; written by the worker */
static UnzipProgress   g_pr;

/* ---- recursive delete (bounded depth, one shared path buffer) ---- */
static char g_rm[256];

static void rm_tree(int len, int depth)
{
	SceUID d = sceIoDopen(g_rm);
	if (d >= 0) {
		SceIoDirent ent;
		while (sceIoDread(d, &ent) > 0) {
			ent.d_name[sizeof(ent.d_name) - 1] = 0;
			if ((ent.d_name[0] == '.' && ent.d_name[1] == 0) ||
			    (ent.d_name[0] == '.' && ent.d_name[1] == '.' && ent.d_name[2] == 0))
				continue;
			int n = sceClibSnprintf(g_rm + len, sizeof(g_rm) - len, "/%s", ent.d_name);
			if (n <= 0 || len + n >= (int)sizeof(g_rm))
				continue;                       /* cannot name it: leave it */
			if (SCE_S_ISDIR(ent.d_stat.st_mode)) {
				if (depth < 16)
					rm_tree(len + n, depth + 1);
			} else {
				sceIoRemove(g_rm);
			}
			g_rm[len] = 0;
		}
		sceIoDclose(d);
	}
	sceIoRmdir(g_rm);
}

static void remove_pkg_dir(void)
{
	sceClibSnprintf(g_rm, sizeof(g_rm), "%s", PKG_DIR);
	rm_tree((int)sceClibStrnlen(g_rm, sizeof(g_rm)), 0);
}

/* ---- small file helpers ---- */
static int read_file(const char *path, void *buf, int cap)
{
	SceUID fd = sceIoOpen(path, SCE_O_RDONLY, 0);
	if (fd < 0)
		return fd;
	int total = 0;
	while (total < cap) {
		int r = sceIoRead(fd, (char *)buf + total, cap - total);
		if (r < 0) { total = r; break; }
		if (r == 0) break;
		total += r;
	}
	if (total == cap) {                      /* file larger than allowed */
		char extra;
		if (sceIoRead(fd, &extra, 1) > 0)
			total = -1;
	}
	sceIoClose(fd);
	return total;
}

/* ---- param.sfo ---- */
static int sfo_get(const uint8_t *b, int len, const char *key, char *out, int outlen)
{
	if (len < 20 || b[0] != 0 || b[1] != 'P' || b[2] != 'S' || b[3] != 'F')
		return -1;
	uint32_t keyofs = b[8] | b[9] << 8 | b[10] << 16 | (uint32_t)b[11] << 24;
	uint32_t valofs = b[12] | b[13] << 8 | b[14] << 16 | (uint32_t)b[15] << 24;
	uint32_t count  = b[16] | b[17] << 8 | b[18] << 16 | (uint32_t)b[19] << 24;
	if (count > 1024 || 20u + count * 16u > (uint32_t)len)
		return -1;
	for (uint32_t i = 0; i < count; i++) {
		const uint8_t *e = b + 20 + i * 16;
		uint32_t name = keyofs + (e[0] | e[1] << 8);
		uint32_t vsize = e[4] | e[5] << 8 | e[6] << 16 | (uint32_t)e[7] << 24;
		uint32_t data = valofs + (e[12] | e[13] << 8 | e[14] << 16 | (uint32_t)e[15] << 24);
		if (name >= (uint32_t)len || keyofs > (uint32_t)len || valofs > (uint32_t)len)
			return -1;
		int k = 0;
		while (key[k] && name + k < (uint32_t)len && b[name + k] == (uint8_t)key[k])
			k++;
		if (key[k] || name + k >= (uint32_t)len || b[name + k] != 0)
			continue;
		if (data > (uint32_t)len || vsize > (uint32_t)len - data)
			return -1;
		int n = 0;
		while (n < outlen - 1 && (uint32_t)n < vsize && b[data + n])
			out[n] = (char)b[data + n], n++;
		out[n] = 0;
		return n;
	}
	return -1;
}

static uint32_t be32(const uint8_t *p)
{
	return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

/* The 16-byte digest head.bin carries (format as used by VitaShell). */
static void head_digest(const uint8_t *data, uint32_t len, uint8_t out[16])
{
	uint8_t s[20], buf[64];
	sha1(data, len, s);
	sceClibMemset(buf, 0, sizeof(buf));
	sceClibMemcpy(&buf[0], &s[4], 8);
	sceClibMemcpy(&buf[8], &s[4], 8);
	sceClibMemcpy(&buf[16], &s[12], 4);
	buf[20] = s[16];
	buf[21] = s[1];
	buf[22] = s[2];
	buf[23] = s[3];
	sceClibMemcpy(&buf[24], &buf[16], 8);
	sha1(buf, sizeof(buf), s);
	sceClibMemcpy(out, s, 16);
}

/* work: >= SFO_MAX + HEAD_MAX bytes. Returns 0 or -1 (g_msg set). */
static int make_head_bin(uint8_t *work, char *titleid_out)
{
	char titleid[12], contentid[48];
	int sl = read_file(SFO_PATH, work, SFO_MAX);
	if (sl < 0 || sfo_get(work, sl, "TITLE_ID", titleid, sizeof(titleid)) != 9) {
		sceClibSnprintf(g_msg, sizeof(g_msg), "missing/invalid sce_sys/param.sfo TITLE_ID");
		return -1;
	}
	for (int i = 0; i < 9; i++)
		if (!((titleid[i] >= 'A' && titleid[i] <= 'Z') || (titleid[i] >= '0' && titleid[i] <= '9'))) {
			sceClibSnprintf(g_msg, sizeof(g_msg), "TITLE_ID must be 9 chars A-Z0-9");
			return -1;
		}
	sceClibMemcpy(titleid_out, titleid, 10);
	if (sfo_get(work, sl, "CONTENT_ID", contentid, sizeof(contentid)) <= 0)
		sceClibSnprintf(contentid, sizeof(contentid), "EP9000-%s_00-0000000000000000", titleid);

	if (file_exists(HEAD_BIN))
		return 0;                              /* the VPK brought its own */

	uint8_t *h = work + SFO_MAX;
	int hl = read_file(PVR_HEAD_TPL, h, HEAD_MAX);
	if (hl < 0x100) {
		sceClibSnprintf(g_msg, sizeof(g_msg), "VPK has no head.bin and %s is missing", PVR_HEAD_TPL);
		return -1;
	}
	uint32_t L = (uint32_t)hl;
	uint32_t len1 = be32(h + 0xD0), off2 = be32(h + 0x08), len2 = be32(h + 0x10);
	uint32_t out2 = be32(h + 0xD4), len3 = be32(h + 0xE8);
	if (len1 > L - 16 || len2 < 64 || off2 > L || len2 - 64 > L - off2 || out2 > L - 16 ||
	    len3 > L - 16 || 0x30 + 48 > L) {
		sceClibSnprintf(g_msg, sizeof(g_msg), "head.bin template is malformed");
		return -1;
	}
	sceClibMemset(h + 0x30, 0, 48);
	for (int i = 0; i < 47 && contentid[i]; i++)
		h[0x30 + i] = (uint8_t)contentid[i];
	uint8_t d[16];
	head_digest(h, len1, d);
	sceClibMemcpy(h + len1, d, 16);
	head_digest(h + off2, len2 - 64, d);
	sceClibMemcpy(h + out2, d, 16);
	head_digest(h, len3, d);
	sceClibMemcpy(h + len3, d, 16);

	sceIoMkdir(PKG_DIR "/sce_sys/package", 0777);
	SceUID fd = sceIoOpen(HEAD_BIN, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_TRUNC, 0666);
	int w = fd >= 0 ? sceIoWrite(fd, h, L) : fd;
	if (fd >= 0)
		sceIoClose(fd);
	if (w != hl) {
		sceClibSnprintf(g_msg, sizeof(g_msg), "writing head.bin failed 0x%08x", (unsigned)w);
		return -1;
	}
	ulog("install: generated head.bin for %s", titleid);
	return 0;
}

static int promote(void)
{
	PvrPromoter p;
	int a = promoter_acquire(&p);
	if (a == PROMOTER_BUSY) {
		sceClibSnprintf(g_msg, sizeof(g_msg), "promoter busy (already loaded in SceShell)");
		return -1;
	}
	if (a < 0) {
		sceClibSnprintf(g_msg, sizeof(g_msg), "ScePromoterUtil unavailable");
		return -1;
	}
	int rc = -1;
	int r = p.init();
	ulog("install: scePromoterUtilityInit = 0x%08x", (unsigned)r);
	if (r < 0) {
		sceClibSnprintf(g_msg, sizeof(g_msg), "promoter init 0x%08x", (unsigned)r);
	} else {
		r = p.promote_rif(PKG_DIR, 1);
		int res = 0;
		int gr = p.get_result(&res);
		ulog("install: PromotePkgWithRif = 0x%08x, GetResult = 0x%08x res=0x%08x",
		     (unsigned)r, (unsigned)gr, (unsigned)res);
		if (r < 0 || (gr >= 0 && res < 0))
			sceClibSnprintf(g_msg, sizeof(g_msg), "promote 0x%08x result 0x%08x",
			                (unsigned)r, (unsigned)res);
		else
			rc = 0;
		r = p.exit();                   /* only after our own successful Init */
		ulog("install: scePromoterUtilityExit = 0x%08x", (unsigned)r);
	}
	promoter_release();
	return rc;
}

static int worker(SceSize args, void *argp)
{
	(void)args; (void)argp;
	char titleid[12] = "?";
	SceUID mb = -1;
	void *work = NULL;
	int ok = 0;

	ulog("install: start %s", g_path);
	g_stage = "prepare";
	remove_pkg_dir();
	sceIoMkdir("ux0:temp", 0777);
	if (sceIoMkdir(PKG_DIR, 0777) < 0 && !file_exists(PKG_DIR)) {
		sceClibSnprintf(g_msg, sizeof(g_msg), "cannot create " PKG_DIR);
		goto done;
	}
	mb = sceKernelAllocMemBlock("PvrInstall", SCE_KERNEL_MEMBLOCK_TYPE_USER_RW, UNZIP_WORK, NULL);
	if (mb < 0 || sceKernelGetMemBlockBase(mb, &work) < 0 || !work) {
		sceClibSnprintf(g_msg, sizeof(g_msg), "no memory for the %u KiB work buffer (0x%08x)",
		                UNZIP_WORK / 1024, (unsigned)mb);
		goto done;
	}
	g_stage = "extract";
	if (unzip_all(g_path, PKG_DIR, work, &g_pr, &g_cancel, g_msg, sizeof(g_msg)) < 0)
		goto done;
	ulog("install: extracted %u entries", (unsigned)g_pr.total);
	g_stage = "headbin";
	if (make_head_bin(work, titleid) < 0)
		goto done;
	g_stage = "promote";
	if (g_cancel) {
		sceClibSnprintf(g_msg, sizeof(g_msg), "cancelled");
		goto done;
	}
	if (promote() < 0)
		goto done;
	sceClibSnprintf(g_msg, sizeof(g_msg), "installed %s", titleid);
	ok = 1;
done:
	if (mb >= 0)
		sceKernelFreeMemBlock(mb);
	if (!ok)
		g_failed_at = g_stage;
	g_stage = "cleanup";
	remove_pkg_dir();
	ulog("install: %s - %s", ok ? "OK" : "FAILED", g_msg);
	pvrLogFlush();
	g_state = ok ? ST_OK : ST_FAIL;
	return 0;
}

static int path_ok(const char *p)
{
	int n = (int)sceClibStrnlen(p, 201);
	if (n < 9 || n > 200 || sceClibStrncmp(p, "ux0:", 4) != 0)
		return 0;
	/* Nothing inside ux0:temp/pkg (wiped before extraction), compared without
	 * case; "//" is rejected below so slashes cannot be doubled to dodge it. */
	static const char scratch[] = "ux0:temp/pkg";
	int k = 0;
	while (scratch[k] && (p[k] | 0x20) == (scratch[k] | 0x20))
		k++;
	if (!scratch[k] && (p[k] == '/' || p[k] == 0))
		return 0;
	for (int i = 0; i < n; i++) {
		char c = p[i];
		if (c < 0x21 || c > 0x7E || c == '\\')
			return 0;
		if (c == '.' && p[i + 1] == '.')
			return 0;
		if (c == '/' && p[i + 1] == '/')
			return 0;
	}
	const char *e = p + n - 4;
	return e[0] == '.' && (e[1] | 0x20) == 'v' && (e[2] | 0x20) == 'p' && (e[3] | 0x20) == 'k';
}

int install_busy(void)
{
	return g_state == ST_RUN;
}

int install_begin(const char *path, int popup, char *err, int errlen)
{
	if (install_busy()) {
		sceClibSnprintf(err, errlen, "busy (an install is running)");
		return -1;
	}
	if (!path_ok(path)) {
		sceClibSnprintf(err, errlen, "bad path (ux0:..., no '..', ends .vpk)");
		return -1;
	}
	if (!file_exists(path)) {
		sceClibSnprintf(err, errlen, "file not found");
		return -1;
	}
	if (g_th >= 0) {                           /* reap the previous worker */
		SceUInt to = 1000 * 1000;
		if (sceKernelWaitThreadEnd(g_th, NULL, &to) < 0) {
			sceClibSnprintf(err, errlen, "previous worker still exiting");
			return -1;
		}
		sceKernelDeleteThread(g_th);
		g_th = -1;
	}
	sceClibSnprintf(g_path, sizeof(g_path), "%s", path);
	g_msg[0] = 0;
	g_cancel = 0;
	g_pr.done = g_pr.total = 0;
	g_stage = "starting";
	g_state = ST_RUN;
	g_th = sceKernelCreateThread("PvrInstall", worker, 0xB0, 0x8000, 0, 0, NULL);
	int r = g_th >= 0 ? sceKernelStartThread(g_th, 0, NULL) : g_th;
	if (r < 0) {
		if (g_th >= 0)
			sceKernelDeleteThread(g_th);
		g_th = -1;
		g_state = ST_IDLE;
		sceClibSnprintf(err, errlen, "thread start failed 0x%08x", (unsigned)r);
		return -1;
	}
	if (popup)
		popup_start(g_path);
	return 0;
}

void install_status(char *out, int outlen)
{
	switch (g_state) {
	case ST_RUN:
		sceClibSnprintf(out, outlen, "run %s %u/%u", g_stage, (unsigned)g_pr.done,
		                (unsigned)g_pr.total);
		break;
	case ST_OK:
		sceClibSnprintf(out, outlen, "ok %s", g_msg);
		break;
	case ST_FAIL:
		sceClibSnprintf(out, outlen, "err %s: %s", g_failed_at, g_msg);
		break;
	default:
		sceClibSnprintf(out, outlen, "idle");
	}
}

void install_stop(void)
{
	popup_stop();
	if (g_th < 0)
		return;
	g_cancel = 1;
	SceUInt to = 5 * 1000 * 1000;
	if (sceKernelWaitThreadEnd(g_th, NULL, &to) >= 0)
		sceKernelDeleteThread(g_th);
	g_th = -1;
}
