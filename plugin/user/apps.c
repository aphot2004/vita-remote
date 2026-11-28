/* apps.c - `apps`, `applog <TID> [n]`, `uninstall <TID>|status`. Ext-command convention: return text
 * length; body "err ..." = one error line; -2 = not ours.
 * applog sources (first hit wins, first output line says which): newest *.log or *log*.txt in
 * ux0:data/<TID>/, then ux0:data/<TID>.log, then the plugin's kernel log ring filtered by <TID>.
 * (Apps that log elsewhere are not covered; that is a convention, not a Vita facility.)
 * uninstall: scePromoterUtilityDeletePkg (runtime-resolved) on its own thread, like install. */
#include <psp2/io/fcntl.h>
#include <psp2/io/dirent.h>
#include <psp2/io/stat.h>
#include <psp2/kernel/clib.h>
#include <psp2/kernel/threadmgr.h>
#include "user.h"

#define SFO_CAP 0x2000
#define LIB_PROMOTER 0x31F237B6u

static int aprintf(char *out, int cap, int n, const char *fmt, ...) __attribute__((format(printf, 4, 5)));
static int aprintf(char *out, int cap, int n, const char *fmt, ...)
{
	if (n >= cap - 1)
		return n;
	__builtin_va_list ap;
	__builtin_va_start(ap, fmt);
	int r = sceClibVsnprintf(out + n, cap - n, fmt, ap);
	__builtin_va_end(ap);
	return r < 0 ? n : (r >= cap - n ? cap - 1 : n + r);
}

static int tid_ok(const char *t)
{
	int n = 0;
	for (; t[n]; n++)
		if (!((t[n] >= 'A' && t[n] <= 'Z') || (t[n] >= '0' && t[n] <= '9')))
			return 0;
	return n == 9;
}

static uint32_t l32(const uint8_t *b) { return b[0] | b[1] << 8 | b[2] << 16 | (uint32_t)b[3] << 24; }

/* param.sfo string value (same layout walk as install.c's sfo_get). */
static int sfo_str(const uint8_t *b, int len, const char *key, char *out, int outlen)
{
	if (len < 20 || b[0] != 0 || b[1] != 'P' || b[2] != 'S' || b[3] != 'F')
		return -1;
	uint32_t ko = l32(b + 8), vo = l32(b + 12), cnt = l32(b + 16);
	if (cnt > 1024 || 20u + cnt * 16u > (uint32_t)len || ko > (uint32_t)len || vo > (uint32_t)len)
		return -1;
	for (uint32_t i = 0; i < cnt; i++) {
		const uint8_t *e = b + 20 + i * 16;
		uint32_t nm = ko + (e[0] | e[1] << 8), vs = l32(e + 4), d = vo + l32(e + 12);
		if (nm >= (uint32_t)len)
			return -1;
		int k = 0;
		while (key[k] && nm + k < (uint32_t)len && b[nm + k] == (uint8_t)key[k])
			k++;
		if (key[k] || nm + k >= (uint32_t)len || b[nm + k])
			continue;
		if (d > (uint32_t)len || vs > (uint32_t)len - d)
			return -1;
		int n = 0;
		while (n < outlen - 1 && (uint32_t)n < vs && b[d + n])
			out[n] = b[d + n] < 0x20 ? ' ' : (char)b[d + n], n++;
		out[n] = 0;
		return n;
	}
	return -1;
}

static void run_titles(char t[2][16])
{
	for (int i = 0; i < 2; i++) {
		PvrFbInfo f;
		sceClibMemset(&f, 0, sizeof(f));
		t[i][0] = 0;
		if (pvrFbInfo(i, &f) >= 0) {
			f.titleid[15] = 0;
			sceClibMemcpy(t[i], f.titleid, 16);
		}
	}
}

static int is_running(const char *tid)
{
	char t[2][16];
	run_titles(t);
	return sceClibStrncmp(t[0], tid, 10) == 0 || sceClibStrncmp(t[1], tid, 10) == 0;
}

static int cmd_apps(char *out, int cap)
{
	static uint8_t sfo[SFO_CAP];
	SceUID d = sceIoDopen("ux0:app");
	if (d < 0)
		return aprintf(out, cap, 0, "err opendir ux0:app 0x%08x", (unsigned)d);
	int n = 0;
	SceIoDirent ent;
	while (sceIoDread(d, &ent) > 0 && n < cap - 160) {
		ent.d_name[sizeof(ent.d_name) - 1] = 0;
		if (!tid_ok(ent.d_name))
			continue;
		char p[64], title[96] = "?";
		sceClibSnprintf(p, sizeof(p), "ux0:app/%s/sce_sys/param.sfo", ent.d_name);
		SceUID fd = sceIoOpen(p, SCE_O_RDONLY, 0);
		if (fd >= 0) {
			int r = sceIoRead(fd, sfo, SFO_CAP);
			sceIoClose(fd);
			if (r > 0)
				sfo_str(sfo, r, "TITLE", title, sizeof(title));
		}
		n = aprintf(out, cap, n, "%s %s%s\n", ent.d_name, title, is_running(ent.d_name) ? " [running]" : "");
	}
	sceIoDclose(d);
	return n ? n : aprintf(out, cap, 0, "ok no apps in ux0:app");
}

/* ---- applog ---- */
static int key_of(const SceDateTime *t)
{
	return (int)((((t->year - 2000) * 13 + t->month) * 32 + t->day) * 1440 + t->hour * 60 + t->minute);
}

static int newest_log(const char *tid, char *path, int cap)
{
	char dir[48];
	sceClibSnprintf(dir, sizeof(dir), "ux0:data/%s", tid);
	SceUID d = sceIoDopen(dir);
	if (d < 0)
		return 0;
	int best = -1, found = 0;
	SceIoDirent ent;
	while (sceIoDread(d, &ent) > 0) {
		ent.d_name[sizeof(ent.d_name) - 1] = 0;
		int l = (int)sceClibStrnlen(ent.d_name, 255);
		int log = l > 4 && sceClibStrncmp(ent.d_name + l - 4, ".log", 5) == 0;
		int txt = l > 4 && sceClibStrncmp(ent.d_name + l - 4, ".txt", 5) == 0;
		if (txt)
			for (int i = 0; i + 3 <= l - 4; i++)
				log |= (ent.d_name[i] | 0x20) == 'l' && (ent.d_name[i + 1] | 0x20) == 'o' &&
				       (ent.d_name[i + 2] | 0x20) == 'g';
		if (!log || SCE_S_ISDIR(ent.d_stat.st_mode) || l > 100)
			continue;
		int k = key_of(&ent.d_stat.st_mtime);
		if (k > best) {
			best = k;
			found = 1;
			sceClibSnprintf(path, cap, "%s/%s", dir, ent.d_name);
		}
	}
	sceIoDclose(d);
	return found;
}

/* Append the last n lines of b[0..len) (optionally only those containing sub) to out. */
static int line_has(const char *b, int i, int e, const char *sub, int sl)
{
	for (int j = i; j + sl <= e; j++)
		if (sceClibMemcmp(b + j, sub, sl) == 0)
			return 1;
	return sl == 0;
}

static int tail_lines(const char *b, int len, int n, const char *sub, char *out, int cap, int w)
{
	int sl = sub ? (int)sceClibStrnlen(sub, 16) : 0, total = 0;
	for (int pass = 0, seen = 0; pass < 2; pass++, seen = 0)
		for (int i = 0; i < len;) {
			int e = i;
			while (e < len && b[e] != '\n')
				e++;
			if (e > i && line_has(b, i, e, sub, sl)) {
				if (pass == 0)
					total++;
				else if (seen++ >= total - n)
					w = aprintf(out, cap, w, "%.*s\n", e - i, b + i);
			}
			i = e + 1;
		}
	return w;
}

static int cmd_applog(int ac, char **av, char *out, int cap)
{
	static char win[0x3000];
	int n = ac > 2 ? 0 : 50;
	if (ac < 2 || !tid_ok(av[1]) || ac > 3)
		return aprintf(out, cap, 0, "err usage: applog <TITLEID> [lines 1-500]");
	if (ac == 3) {
		for (const char *s = av[2]; *s && n >= 0; s++)       /* n < 0 = bad, sticky (no signed overflow) */
			n = *s >= '0' && *s <= '9' && n < 1000 ? n * 10 + (*s - '0') : -1;
		if (n < 1 || n > 500)
			return aprintf(out, cap, 0, "err usage: applog <TITLEID> [lines 1-500]");
	}
	char path[128];
	int have = newest_log(av[1], path, sizeof(path));
	if (!have) {
		sceClibSnprintf(path, sizeof(path), "ux0:data/%s.log", av[1]);
		have = file_exists(path);
	}
	if (have) {
		SceUID fd = sceIoOpen(path, SCE_O_RDONLY, 0);
		if (fd >= 0) {
			SceOff sz = sceIoLseek(fd, 0, SCE_SEEK_END);
			SceOff from = sz > (SceOff)sizeof(win) ? sz - (SceOff)sizeof(win) : 0;
			sceIoLseek(fd, from, SCE_SEEK_SET);
			int r = sceIoRead(fd, win, sizeof(win));
			sceIoClose(fd);
			if (r >= 0) {
				int w = aprintf(out, cap, 0, "source: %s\n", path);
				return tail_lines(win, r, n, NULL, out, cap, w);
			}
		}
	}
	int r = pvrLogRead(win, sizeof(win) - 1 < PVR_LOG_READ ? (int)sizeof(win) - 1 : PVR_LOG_READ, 1000);
	if (r < 0)
		return aprintf(out, cap, 0, "err no app log file and klog read failed 0x%08x", (unsigned)r);
	int w = aprintf(out, cap, 0, "source: klog ring lines containing %s (no log file in ux0:data/%s/)\n",
	                av[1], av[1]);
	return tail_lines(win, r, n, av[1], out, cap, w);
}

/* ---- uninstall ---- */
enum { U_IDLE, U_RUN, U_OK, U_FAIL };
static SceUID g_uth = -1;
static volatile int g_ust = U_IDLE;
static char g_utid[12];
static char g_umsg[64];

static int uworker(SceSize args, void *argp)
{
	(void)args; (void)argp;
	PvrPromoter p;
	int a = promoter_acquire(&p);
	if (a < 0) {
		sceClibSnprintf(g_umsg, sizeof(g_umsg), a == PROMOTER_BUSY ? "promoter busy (loaded in SceShell)"
		                                                           : "ScePromoterUtil unavailable");
		goto fail;
	}
	int (*del)(const char *) = resolve_or_weak("ScePromoterUtil", LIB_PROMOTER, 0x7D46752F, NULL);
	if (!del) {
		sceClibSnprintf(g_umsg, sizeof(g_umsg), "DeletePkg export not found");
		promoter_release();
		goto fail;
	}
	int r = p.init();
	ulog("uninstall: init = 0x%08x", (unsigned)r);
	if (r < 0) {
		sceClibSnprintf(g_umsg, sizeof(g_umsg), "promoter init 0x%08x", (unsigned)r);
		promoter_release();
		goto fail;
	}
	r = del(g_utid);
	ulog("uninstall: DeletePkg(%s) = 0x%08x", g_utid, (unsigned)r);
	p.exit();
	promoter_release();
	if (r < 0) {
		sceClibSnprintf(g_umsg, sizeof(g_umsg), "delete 0x%08x", (unsigned)r);
		goto fail;
	}
	sceClibSnprintf(g_umsg, sizeof(g_umsg), "uninstalled %s", g_utid);
	g_ust = U_OK;
	return 0;
fail:
	g_ust = U_FAIL;
	return 0;
}

static int cmd_uninstall(int ac, char **av, char *out, int cap)
{
	if (ac == 1 || (ac == 2 && sceClibStrncmp(av[1], "status", 7) == 0)) {
		switch (g_ust) {
		case U_RUN:  return aprintf(out, cap, 0, "run uninstall %s", g_utid);
		case U_OK:   return aprintf(out, cap, 0, "ok %s", g_umsg);
		case U_FAIL: return aprintf(out, cap, 0, "err %s", g_umsg);
		default:     return aprintf(out, cap, 0, "idle");
		}
	}
	if (ac != 2 || !tid_ok(av[1]))
		return aprintf(out, cap, 0, "err usage: uninstall <TITLEID>|status");
	if (sceClibStrncmp(av[1], "NPXS", 4) == 0)
		return aprintf(out, cap, 0, "err refusing system app / shell (NPXS*)");
	char p[40];
	sceClibSnprintf(p, sizeof(p), "ux0:app/%s", av[1]);
	if (!file_exists(p))
		return aprintf(out, cap, 0, "err not installed under ux0:app (only ux0 apps can be removed)");
	if (g_ust == U_RUN || install_busy())
		return aprintf(out, cap, 0, "err busy (install/uninstall running)");
	if (is_running(av[1]))
		return aprintf(out, cap, 0, "err app is running; killapp first");
	if (g_uth >= 0) {
		SceUInt to = 1000 * 1000;
		if (sceKernelWaitThreadEnd(g_uth, NULL, &to) < 0)
			return aprintf(out, cap, 0, "err previous worker still exiting");
		sceKernelDeleteThread(g_uth);
		g_uth = -1;
	}
	sceClibSnprintf(g_utid, sizeof(g_utid), "%s", av[1]);
	g_umsg[0] = 0;
	g_ust = U_RUN;
	g_uth = sceKernelCreateThread("PvrUninst", uworker, 0xB0, 0x4000, 0, 0, NULL);
	int r = g_uth >= 0 ? sceKernelStartThread(g_uth, 0, NULL) : g_uth;
	if (r < 0) {
		if (g_uth >= 0)
			sceKernelDeleteThread(g_uth);
		g_uth = -1;
		g_ust = U_IDLE;
		return aprintf(out, cap, 0, "err thread start failed 0x%08x", (unsigned)r);
	}
	return aprintf(out, cap, 0, "ok started");
}

/* Plugin off / module_stop: the uninstall worker cannot be cancelled (one promoter call); wait for
 * it up to 5 s, else leave it to finish and exit by itself. */
void apps_stop(void)
{
	SceUInt to = 5 * 1000 * 1000;
	if (g_uth >= 0 && sceKernelWaitThreadEnd(g_uth, NULL, &to) >= 0) {
		sceKernelDeleteThread(g_uth);
		g_uth = -1;
	}
}

int apps_cmd(int ac, char **av, char *out, int cap)
{
	if (sceClibStrncmp(av[0], "apps", 5) == 0)
		return cmd_apps(out, cap);
	if (sceClibStrncmp(av[0], "applog", 7) == 0)
		return cmd_applog(ac, av, out, cap);
	if (sceClibStrncmp(av[0], "uninstall", 10) == 0)
		return cmd_uninstall(ac, av, out, cap);
	return -2;
}
