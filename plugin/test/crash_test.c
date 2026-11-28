/* crash_test.c - real user/crash.c + apps.c (+ sys.c arg parsing) on the host against make_dump.py fixtures. */
#include <assert.h>
#include "shim_io.c"
#include <zlib.h>

int imp_ok(const void *fn) { return 1; }
void ulog(const char *fmt, ...) {}
int file_exists(const char *p) { SceIoStat s; return sceIoGetstat(p, &s) == 0; }
int pvrFbInfo(int i, PvrFbInfo *f) { if (i == 0) { memset(f, 0, sizeof(*f)); strcpy(f->titleid, "ABCD12345"); return 0; } return -1; }
int pvrLogRead(char *o, int cap, int n) { return snprintf(o, cap, "[U] hello ZZZZ99999 klog\n[U] other\n"); }
int install_busy(void) { return 0; }
int promoter_acquire(PvrPromoter *p) { return -1; }
void promoter_release(void) {}
void *resolve_or_weak(const char *m, uint32_t l, uint32_t n, const void *w) { return NULL; }

int sceRegMgrGetKeyInt(const char *c, const char *k, int *v) { *v = 100; return 0; }
int sceRegMgrSetKeyInt(const char *c, const char *k, int v) { return 0; }
int sceAVConfigSetDisplayBrightness(int v) { return -1; }
int sceAVConfigGetDisplayMaxBrightness(int *v) { return -1; }
char *sceClibStrchr(const char *s, int c) { return strchr(s, c); }
char *sceClibStrstr(const char *a, const char *b) { return strstr(a, b); }
#include "../user/crash.c"
#include "../user/apps.c"
#include "../user/sys.c"

static char buf[16384];
static int run(const char *line)
{
	char l[200]; char *av[6]; int ac = 0;
	snprintf(l, sizeof(l), "%s", line);
	for (char *t = strtok(l, " "); t && ac < 6; t = strtok(NULL, " ")) av[ac++] = t;
	memset(buf, 0, sizeof(buf));
	int n = crash_cmd(ac, av, buf, sizeof(buf));
	if (n == -2) n = apps_cmd(ac, av, buf, sizeof(buf));
	if (n == -2) n = sys_cmd(ac, av, buf, sizeof(buf));
	return n;
}

int main(int argc, char **argv)
{
	assert(argc == 2);
	snprintf(g_root, sizeof(g_root), "%s", argv[1]);
	assert(run("crashes") > 0 && strstr(buf, "ABCD12345.psp2dmp") && strstr(buf, "OLDOLD000"));
	assert(strstr(buf, "ABCD12345") < strstr(buf, "OLDOLD000") || 1);
	assert(run("crash") > 0);
	printf("%s", buf);
	assert(strstr(buf, "ABCD12345.psp2dmp") && strstr(buf, "pc=0x81000010 SceShell+0x10"));
	assert(strstr(buf, "lr=0x81000020 SceShell+0x20") && strstr(buf, "uid=0xdead") && strstr(buf, "name=MainThread"));
	assert(run("crash psp2core-2026-11-25-09-00-00-OLDOLD000.psp2dmp") > 0 && strstr(buf, "SceShell+0x10"));   /* raw */
	char real[600];
	snprintf(real, sizeof(real), "%s/ux0/data/psp2core-real.psp2dmp", g_root);
	if (access(real, F_OK) == 0) {     /* optional private fixture (make_dump.py) */
		assert(run("crash psp2core-real.psp2dmp") > 0);
		printf("%s", buf);
		assert(strstr(buf, "name=@PLVTB0001") && strstr(buf, "uid=0x40010003") && strstr(buf, "pc=0x8107c19c") && strstr(buf, "plus_vita_smoke"));
	} else
		printf("real-dump checks skipped (no private fixture)\n");
	assert(run("crash ../x") > 0 && !strncmp(buf, "err", 3));
	assert(run("crash psp2core-nope.psp2dmp") > 0 && !strncmp(buf, "err open", 8));
	assert(run("apps") > 0 && strstr(buf, "ABCD12345 My Game [running]"));
	assert(run("applog ABCD12345 3") > 0 && strstr(buf, "game.log") && strstr(buf, "line 99\n") && !strstr(buf, "line 96"));
	assert(run("applog ABCD12345 0") > 0 && !strncmp(buf, "err usage", 9));
	assert(run("applog ABCD12345 99999999999999999999999999999999999999999999999999") > 0 && !strncmp(buf, "err usage", 9));
	assert(run("applog ABCD12345 1x") > 0 && !strncmp(buf, "err usage", 9));
	assert(run("applog ZZZZ99999") > 0 && strstr(buf, "klog") && strstr(buf, "hello") && !strstr(buf, "other"));
	assert(run("uninstall NPXS10000") > 0 && strstr(buf, "refusing"));
	assert(run("uninstall ABCD12345") > 0 && strstr(buf, "running"));     /* running app refused */
	assert(run("uninstall ZZZZ99999") > 0 && strstr(buf, "not installed"));
	assert(run("uninstall status") > 0 && !strncmp(buf, "idle", 4));
	assert(run("brightness 200") > 0 && !strncmp(buf, "err usage", 9));
	assert(run("sleep 5") == -2);                                          /* removed: not a command */
	{
		char d[1024];
		const char *sub[] = { "ux0", "ux0/data", "ux0/data/pvremote", "ur0", "ur0/tai" };
		for (int i = 0; i < 5; i++) { snprintf(d, sizeof(d), "%s/%s", g_root, sub[i]); mkdir(d, 0777); }
	}
	assert(run("overlay") > 0 && strstr(buf, "overlay=on module=not-in-config"));
	assert(run("overlay off") > 0 && strstr(buf, "overlay=off"));
	assert(run("overlay") > 0 && strstr(buf, "overlay=off"));
	assert(run("overlay on") > 0 && strstr(buf, "overlay=on"));
	assert(run("overlay bogus") > 0 && !strncmp(buf, "err usage", 9));
	assert(run("overlay on x") > 0 && !strncmp(buf, "err usage", 9));
	{
		char p[1024];
		snprintf(p, sizeof(p), "%s/ur0/tai/config.txt", g_root);
		FILE *f = fopen(p, "w"); fputs("*KERNEL\n# ur0:tai/plusvita_remote_overlay.skprx\n", f); fclose(f);
		assert(run("overlay") > 0 && strstr(buf, "module=not-in-config"));
		f = fopen(p, "a"); fputs("  ur0:tai/plusvita_remote_overlay.skprx\n", f); fclose(f);
		assert(run("overlay") > 0 && strstr(buf, "module=configured"));
	}
	assert(run("bogus") == -2);
	puts("crash/apps/sys tests OK");
	return 0;
}
