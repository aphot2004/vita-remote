/* launch_test.c - drives the real user/launch.c against a simulated Vita on a
 * virtual clock. The simulation reproduces the 3.73 race seen on hardware:
 * after the running app is closed its framebuffer disappears at once, but its
 * teardown takes TEARDOWN_MS longer, and a launch sent during teardown returns
 * 0 and is silently dropped. A copy of the previous algorithm (break on the
 * first framebuffer change, then launch) is the negative control. */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "shim_io.c"

static uint64_t g_now;                    /* virtual ms */
static char     g_fb0[16], g_fb1[16];     /* framebuffer owners          */
static uint64_t g_teardown_until;         /* app still closing until     */
static uint64_t g_start_at;               /* pending launch shows up at  */
static char     g_pending[16];
static int      g_destroys, g_launches, g_drop_first, g_never_start, g_launch_err, g_blind;
static int      g_lock;                   /* lock screen keeps the display */
static int      g_napps, g_app_ids[4];    /* running-app list            */
static int      TEARDOWN_MS = 2000, BOOT_MS = 1500;

static void tick(void)
{
	if (g_pending[0] && g_now >= g_start_at) {
		if (!g_lock)
			snprintf(g_fb0, 16, "%s", g_pending);
		g_pending[0] = 0;
	}
}
static void s_titles(char t[2][16])
{
	tick();
	snprintf(t[0], 16, "%s", g_blind ? "" : g_fb0);
	snprintf(t[1], 16, "%s", g_blind ? "" : g_fb1);
}
static int s_destroy(void)
{
	g_destroys++;
	if (g_fb0[0]) {
		g_fb0[0] = 0;                         /* framebuffer gone at once ... */
		g_teardown_until = g_now + TEARDOWN_MS; /* ... teardown continues     */
		g_napps = 0;
	}
	return 0;
}
static int s_launch(const char *uri)
{
	g_launches++;
	if (g_launch_err)
		return (int)0x80800001;
	const char *t = strstr(uri, "titleid=");
	assert(t);
	if (g_now < g_teardown_until || g_never_start || (g_drop_first && g_launches == 1))
		return 0;                             /* dropped silently */
	if (g_fb0[0] && strcmp(g_fb0, t + 8))
		return 0;                             /* would show the "will close" prompt */
	snprintf(g_pending, 16, "%s", t + 8);
	g_start_at = g_now + BOOT_MS;
	g_napps = 1;                              /* the app process exists at once */
	g_app_ids[0] = 0x60000 + g_launches;
	return 0;
}
static void s_sleep(int ms) { g_now += (uint64_t)ms; tick(); }
static uint64_t s_now(void) { return g_now; }
static void s_log(const char *m) { (void)m; }
static void s_logx(const char *m, int c) { (void)m; (void)c; }
static int s_apps(int *ids, int max)
{
	if (g_blind)
		return -1;
	for (int i = 0; i < g_napps && i < max; i++)
		ids[i] = g_app_ids[i];
	return g_napps;
}
static const LaunchOps OPS = { s_titles, s_destroy, s_launch, s_sleep, s_now, s_log, s_logx, s_apps };

static void reset(const char *fb0)
{
	g_now = 1000;
	snprintf(g_fb0, 16, "%s", fb0);
	snprintf(g_fb1, 16, "main");
	g_teardown_until = g_start_at = 0;
	g_pending[0] = 0;
	g_destroys = g_launches = g_drop_first = g_never_start = g_launch_err = g_blind = 0;
	g_lock = 0;
	g_napps = fb0[0] ? 1 : 0;
	g_app_ids[0] = 0x50000;
}

/* The previous algorithm (server.c before this fix), kept as negative control. */
static int old_launch(const char *target)
{
	char before[2][16], now[2][16], uri[48];
	s_titles(before);
	if (strcmp(before[0], target) && strcmp(before[1], target)) {
		if (s_destroy() >= 0)
			for (int i = 0; i < 15; i++) {
				s_sleep(100);
				s_titles(now);
				if (strcmp(now[0], before[0]) || strcmp(now[1], before[1]))
					break;
			}
	}
	snprintf(uri, sizeof(uri), "psgm:play?titleid=%s", target);
	return s_launch(uri);
}

int imp_ok(const void *fn) { return 1; }
void ulog(const char *fmt, ...) { (void)fmt; }
#include "../user/launch.c"

int main(void)
{
	/* negative control: the old code returns ok but the target never starts */
	reset("VITASHELL");
	assert(old_launch("PLVTB0001") == 0);
	s_sleep(8000);
	assert(strcmp(g_fb0, "PLVTB0001") != 0);

	/* 1. the hardware race: close VitaShell, wait out the teardown, start once */
	reset("VITASHELL");
	assert(launch_title("PLVTB0001", 0, &OPS) == 0);
	assert(g_now - 1000 < CLOSE_WAIT_MS + VERIFY_MS);
	s_sleep(BOOT_MS);                         /* ok may come before the first frame */
	assert(!strcmp(g_fb0, "PLVTB0001") && g_destroys == 1 && g_launches == 1);

	/* 2. teardown longer than the close wait: first launch dropped, retry starts it */
	reset("VITASHELL");
	TEARDOWN_MS = 7000;
	assert(launch_title("PLVTB0001", 0, &OPS) == 0);
	s_sleep(BOOT_MS);
	assert(!strcmp(g_fb0, "PLVTB0001") && g_launches == 2);
	TEARDOWN_MS = 2000;

	/* 3. nothing running (only the shell): close is harmless, launch, verified */
	reset("");
	assert(launch_title("PLVTB0001", 0, &OPS) == 0);
	s_sleep(BOOT_MS);
	assert(!strcmp(g_fb0, "PLVTB0001"));

	/* 4. target already running: never closed */
	reset("PLVTB0001");
	assert(launch_title("PLVTB0001", 0, &OPS) == 0 && g_destroys == 0);

	/* 5. keep: no close, single unverified launch */
	reset("VITASHELL");
	assert(launch_title("PLVTB0001", 1, &OPS) == 0 && g_destroys == 0 && g_launches == 1);

	/* 6. first launch dropped for another reason: the retry starts it */
	reset("VITASHELL");
	g_drop_first = 1;
	assert(launch_title("PLVTB0001", 0, &OPS) == 0 && g_launches == 2);
	s_sleep(BOOT_MS);
	assert(!strcmp(g_fb0, "PLVTB0001"));

	/* 7. never starts: exactly two launches, then the not-started error, bounded */
	reset("VITASHELL");
	g_never_start = 1;
	assert(launch_title("PLVTB0001", 0, &OPS) == PVR_LAUNCH_NOT_STARTED && g_launches == 2);
	assert(g_now - 1000 <= CLOSE_WAIT_MS + 2 * VERIFY_MS + 1000);

	/* 8. launch call fails: its code is returned, no retry */
	reset("VITASHELL");
	g_launch_err = 1;
	assert(launch_title("PLVTB0001", 0, &OPS) == (int)0x80800001 && g_launches == 1);

	/* 9. title ids unavailable: close, fixed 3 s wait (outlasts the 2 s teardown),
	 *    one unverified launch that takes effect */
	reset("VITASHELL");
	g_blind = 1;
	assert(launch_title("PLVTB0001", 0, &OPS) == 0 && g_launches == 1 && g_destroys == 1);
	s_sleep(BOOT_MS);
	assert(!strcmp(g_fb0, "PLVTB0001"));

	/* 10. lock screen after boot: the display stays with the shell, but the
	 *     app starts behind it (running-app list changes) -> ok, one launch */
	reset("");
	g_lock = 1;
	assert(launch_title("VITASHELL", 0, &OPS) == 0 && g_launches == 1);

	/* 11. lock screen and the running-app list is unavailable: fb unchanged for
	 *     the whole window -> two launches, then not started (documented limit) */
	reset("");
	g_lock = 1;
	g_napps = 0;
	{
		LaunchOps o = OPS;
		o.apps = NULL;
		assert(launch_title("VITASHELL", 0, &o) == PVR_LAUNCH_NOT_STARTED && g_launches == 2);
	}

	printf("launch OK\n");
	return 0;
}
