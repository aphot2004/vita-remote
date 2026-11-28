/* klog.c - kernel log: a bounded in-RAM ring (shared by kernel and user lines)
 * plus a best-effort append to <dir>/kernel.log, ux0 first, ur0 fallback.
 *
 * klog/klog_raw only append to RAM (mutex, no I/O): call from thread context
 * (module_start/stop, syscalls), NEVER from a hook or interrupt.
 * File I/O happens only in klog_flush(): at the end of module_start, in
 * module_stop, and when the user module calls pvrLogFlush (explicitly, or
 * because pvrLogWrite reported the ring 3/4 full). Lines that cannot reach a
 * file yet (ux0 not mounted at early boot) stay in the ring until then. */
#include <psp2kern/kernel/threadmgr.h>
#include <psp2kern/kernel/sysclib.h>
#include <psp2kern/kernel/sysmem.h>
#include <psp2kern/io/fcntl.h>
#include <psp2kern/io/stat.h>
#include <stdarg.h>
#include "../common.h"
#include "klog.h"

#define RING        16384u          /* power of two */
#define FILE_MAX    (256u * 1024u)  /* kernel.log truncates past this */
#define FAIL_MAX    64              /* stop retrying files after this many misses */

static char     g_ring[RING];
static uint32_t g_w;               /* total bytes ever written (monotonic) */
static uint32_t g_f;               /* total bytes flushed to the file      */
static SceUID   g_mtx = -1;
static int      g_fail;

static void ring_put(const char *s, int n)
{
	for (int i = 0; i < n; i++)
		g_ring[(g_w + (uint32_t)i) & (RING - 1)] = s[i];
	g_w += (uint32_t)n;
}

static SceUID open_append(const char *dir_ux0, const char *dir_ur0, const char *name)
{
	char path[64];
	const char *dirs[2] = { dir_ux0, dir_ur0 };
	for (int i = 0; i < 2; i++) {
		snprintf(path, sizeof(path), "%s%s", dirs[i], name);
		SceUID fd = ksceIoOpen(path, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_APPEND, 0666);
		if (fd < 0) {                     /* first use: create the directory */
			ksceIoMkdir(i ? "ur0:data" : "ux0:data", 0777);
			ksceIoMkdir(dirs[i], 0777);
			fd = ksceIoOpen(path, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_APPEND, 0666);
		}
		if (fd >= 0)
			return fd;
	}
	return -1;
}

static void flush_locked(void)
{
	if (g_fail >= FAIL_MAX || g_f == g_w)
		return;
	if (g_w - g_f > RING)
		g_f = g_w - RING;                 /* lost the oldest part; keep the rest */
	SceUID fd = open_append(PVR_DIR, PVR_DIR_UR0, PVR_KLOG);
	if (fd < 0) {
		g_fail++;
		return;
	}
	SceOff end = ksceIoLseek(fd, 0, SCE_SEEK_END);
	if (end > (SceOff)FILE_MAX) {
		ksceIoClose(fd);
		/* Truncate whichever file opened: try ux0 then ur0. */
		fd = ksceIoOpen(PVR_DIR PVR_KLOG, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_TRUNC, 0666);
		if (fd < 0)
			fd = ksceIoOpen(PVR_DIR_UR0 PVR_KLOG, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_TRUNC, 0666);
		if (fd < 0) {
			g_fail++;
			return;
		}
	}
	while (g_f != g_w) {
		uint32_t off = g_f & (RING - 1);
		uint32_t n = g_w - g_f;
		if (n > RING - off)
			n = RING - off;
		int r = ksceIoWrite(fd, &g_ring[off], n);
		if (r <= 0) {
			g_fail++;
			break;
		}
		g_f += (uint32_t)r;
	}
	ksceIoClose(fd);
}

void klog_init(void)
{
	if (g_mtx < 0)
		g_mtx = ksceKernelCreateMutex("PvrKLog", 0, 0, NULL);
}

void klog_fini(void)
{
	if (g_mtx >= 0) {
		ksceKernelLockMutex(g_mtx, 1, NULL);
		flush_locked();
		ksceKernelUnlockMutex(g_mtx, 1);
		ksceKernelDeleteMutex(g_mtx);
		g_mtx = -1;
	}
}

/* tag: 'K' kernel or 'U' user. msg need not be NUL-terminated (len bytes).
 * Returns 1 when the unflushed part of the ring is over 3/4 full (the caller
 * should flush soon), else 0. */
int klog_raw(char tag, const char *msg, int len)
{
	if (g_mtx < 0 || !msg || len < 0)
		return 0;
	if (len > PVR_LOG_LINE)
		len = PVR_LOG_LINE;
	char head[32];
	uint64_t t = ksceKernelGetSystemTimeWide();
	int hn = snprintf(head, sizeof(head), "[%u.%03u %c] ",
	                  (unsigned)(t / 1000000u), (unsigned)((t / 1000u) % 1000u), tag);
	if (hn < 0)
		hn = 0;
	if (hn > (int)sizeof(head) - 1)
		hn = sizeof(head) - 1;
	ksceKernelLockMutex(g_mtx, 1, NULL);
	ring_put(head, hn);
	for (int i = 0; i < len; i++) {           /* keep one line per entry */
		char c = msg[i];
		if (c == '\n' || c == '\r' || c == 0)
			c = ' ';
		ring_put(&c, 1);
	}
	ring_put("\n", 1);
	int full = (g_w - g_f) > (RING / 4u) * 3u;
	ksceKernelUnlockMutex(g_mtx, 1);
	return full;
}

void klog(const char *fmt, ...)
{
	char line[PVR_LOG_LINE];
	va_list ap;
	va_start(ap, fmt);
	int n = vsnprintf(line, sizeof(line), fmt, ap);
	va_end(ap);
	if (n < 0)
		return;
	if (n > (int)sizeof(line) - 1)
		n = sizeof(line) - 1;
	klog_raw('K', line, n);
}

void klog_flush(void)
{
	if (g_mtx < 0)
		return;
	ksceKernelLockMutex(g_mtx, 1, NULL);
	g_fail = 0;                     /* explicit flush: try the files again */
	flush_locked();
	ksceKernelUnlockMutex(g_mtx, 1);
}

/* Copy the last nlines lines (at most cap bytes, newest kept) to user memory.
 * Returns bytes copied or <0. */
int klog_read_user(char *uout, int cap, int nlines)
{
	if (g_mtx < 0)
		return PVR_ERR_BUSY;
	if (!uout || cap <= 0 || nlines <= 0)
		return PVR_ERR_ARG;
	if (cap > PVR_LOG_READ)
		cap = PVR_LOG_READ;
	ksceKernelLockMutex(g_mtx, 1, NULL);
	uint32_t avail = g_w < RING ? g_w : RING;
	uint32_t start = g_w - avail;
	/* Walk back over nlines newlines (the last byte is the final '\n'). */
	int seen = 0;
	uint32_t p = g_w;
	while (p > start) {
		if (g_ring[(p - 1) & (RING - 1)] == '\n' && p != g_w) {
			if (++seen >= nlines)
				break;
		}
		p--;
	}
	uint32_t from = p;
	if (g_w - from > (uint32_t)cap)
		from = g_w - (uint32_t)cap;
	int total = 0, r = 0;
	while (from != g_w) {
		uint32_t off = from & (RING - 1);
		uint32_t n = g_w - from;
		if (n > RING - off)
			n = RING - off;
		r = ksceKernelMemcpyKernelToUser(uout + total, &g_ring[off], n);
		if (r < 0)
			break;
		from += n;
		total += (int)n;
	}
	ksceKernelUnlockMutex(g_mtx, 1);
	return r < 0 ? PVR_ERR_COPY : total;
}

/* Called once at the very start of module_start: keep boot.log under 32 KiB. */
void bootlog_trim(void)
{
	static const char *const paths[2] = { PVR_DIR PVR_BOOTLOG, PVR_DIR_UR0 PVR_BOOTLOG };
	for (int i = 0; i < 2; i++) {
		SceIoStat st;
		if (ksceIoGetstat(paths[i], &st) >= 0 && st.st_size > 32 * 1024) {
			SceUID fd = ksceIoOpen(paths[i], SCE_O_WRONLY | SCE_O_TRUNC, 0666);
			if (fd >= 0)
				ksceIoClose(fd);
		}
	}
}

/* One crash-surviving line in <dir>/boot.log: open, write, close. */
void bootlog(const char *msg)
{
	SceUID fd = open_append(PVR_DIR, PVR_DIR_UR0, PVR_BOOTLOG);
	if (fd >= 0) {
		char line[96];
		uint64_t t = ksceKernelGetSystemTimeWide();
		int n = snprintf(line, sizeof(line), "[%u.%03u K] %s\n",
		                 (unsigned)(t / 1000000u), (unsigned)((t / 1000u) % 1000u), msg);
		if (n > (int)sizeof(line) - 1)
			n = sizeof(line) - 1;
		if (n > 0)
			ksceIoWrite(fd, line, n);
		ksceIoClose(fd);
	}
	klog("%s", msg);
}
