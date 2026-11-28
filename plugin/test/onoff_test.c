/* onoff_test.c - real user/onoff.c: on/off/safe-mode decision, debounced live off, ur0 mirror,
 * shutdown order. Vita paths map under $1 (shim_io.c). Build/run: plugin/test/run.sh */
#include <assert.h>
#include "shim_io.c"

int file_exists(const char *p) { SceIoStat s; return sceIoGetstat(p, &s) == 0; }
static char g_order[256];
#define STEP(f) void f(void) { strcat(g_order, #f " "); }
STEP(server_stop) STEP(ftp_shutdown) STEP(install_stop) STEP(apps_stop) STEP(perf_stop)
STEP(unlock_stop) STEP(metrics_stop) STEP(inputrec_stop) STEP(awake_stop)
#include "../user/onoff.c"

static void touch(const char *v) { SceUID fd = sceIoOpen(v, SCE_O_WRONLY | SCE_O_CREAT, 0666); assert(fd >= 0); sceIoClose(fd); }

int main(int argc, char **argv)
{
	assert(argc == 2);
	snprintf(g_root, sizeof(g_root), "%s", argv[1]);
	const char *dirs[] = { "ux0", "ux0/data", "ux0/data/pvremote", "ur0" };
	char b[1024];
	for (int i = 0; i < 4; i++) { snprintf(b, sizeof(b), "%s/%s", g_root, dirs[i]); mkdir(b, 0777); }

	/* boot decision: off by default, on with the enabled file, safe mode (either disable) wins */
	assert(!onoff_want());
	touch(PVR_ENABLED);
	assert(onoff_want());
	onoff_mirror(1);
	assert(file_exists(PVR_ENABLED_UR0));    /* mkdir'd ur0:data/pvremote itself */
	touch(PVR_DIR_UR0 "/disable");
	assert(!onoff_want());
	sceIoRemove(PVR_DIR_UR0 "/disable");
	touch(PVR_DISABLE);
	assert(!onoff_want());
	sceIoRemove(PVR_DISABLE);
	assert(onoff_want());
	onoff_mirror(1);                         /* idempotent */
	onoff_mirror(0);
	assert(!file_exists(PVR_ENABLED_UR0));

	/* live: stats every 2nd tick, needs two OFF reads in a row */
	int hits = 0;
	for (int i = 0; i < 20; i++) hits += onoff_tick();
	assert(!hits);
	sceIoRemove(PVR_ENABLED);
	assert(!onoff_tick() && !onoff_tick());  /* first read: one miss */
	touch(PVR_ENABLED);                      /* flaky/back: miss count resets */
	assert(!onoff_tick() && !onoff_tick());
	sceIoRemove(PVR_ENABLED);
	int t = 0;
	while (!onoff_tick()) assert(++t < 4);   /* off within 2-4 ticks (s) */
	sceIoRemove(PVR_ENABLED);

	/* shutdown: server first (no command can restart a worker), awake last and only from module_stop */
	onoff_shutdown(1);
	assert(!strcmp(g_order, "server_stop ftp_shutdown install_stop apps_stop perf_stop unlock_stop "
	                        "metrics_stop inputrec_stop "));
	g_order[0] = 0;
	onoff_shutdown(0);
	assert(strstr(g_order, "server_stop ") == g_order && !strcmp(g_order + strlen(g_order) - 11, "awake_stop "));
	printf("onoff_test: OK\n");
	return 0;
}
