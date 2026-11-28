/* launch.c - `launch <TITLEID> [keep]` sequencing, written against a small
 * ops table so the host test can drive it with a simulated system.
 *
 * Without `keep`:
 *  1. If the target already owns a framebuffer, nothing is closed.
 *  2. Otherwise the running app is closed (killapp's sceAppMgrDestroyOtherApp)
 *     and we wait, at most CLOSE_WAIT_MS, until no framebuffer slot shows the
 *     old app any more AND the owners have been unchanged for SETTLE_MS AND at
 *     least MIN_CLOSE_MS have passed since the close (if an app was running). On
 *     hardware the old app's framebuffer can disappear before its teardown is
 *     done; a launch sent then is silently dropped (seen on 3.73).
 *  3. Launch, then watch for up to VERIFY_MS (10 s): the target in any
 *     framebuffer slot, any framebuffer owner change, or a running-app list
 *     change all count as started (the lock screen can keep the display while
 *     the app starts behind it). Only if nothing at all changed for the whole
 *     window is the launch sent once more; still nothing ->
 *     PVR_LAUNCH_NOT_STARTED.
 * With `keep`, or when framebuffer title ids are unavailable (all empty; then
 * step 2 is a fixed 3 s wait), the launch is sent once and not verified (with
 * `keep` the system shows its own "will close" prompt, so the target cannot
 * appear by itself). */
#include <psp2/kernel/clib.h>
#include "user.h"

#define CLOSE_WAIT_MS  5000
#define SETTLE_MS      1000
#define MIN_CLOSE_MS   2500     /* the old app's framebuffer can vanish before its
                                   teardown ends; never launch sooner than this */
#define VERIFY_MS      10000
#define POLL_MS        100
#define BLIND_WAIT_MS  3000     /* fixed wait when title ids are unavailable */

static int same(const char *a, const char *b)
{
	return !sceClibStrncmp(a, b, 16);
}

/* An app title: non-empty and not SceShell's own ("main"). */
static int is_app(const char *t)
{
	return t[0] && !same(t, "main");
}

static int shows(char t[2][16], const char *title)
{
	return title[0] && (same(t[0], title) || same(t[1], title));
}

static void wait_closed(const LaunchOps *ops, char before[2][16])
{
	char now[2][16], prev[2][16];
	uint64_t start = ops->now_ms(), stable_since = 0;
	if (!before[0][0] && !before[1][0]) {      /* cannot see owners: fixed wait */
		ops->sleep_ms(BLIND_WAIT_MS);
		return;
	}
	uint64_t min_ms = (is_app(before[0]) || is_app(before[1])) ? MIN_CLOSE_MS : 0;
	ops->titles(prev);
	while (ops->now_ms() - start < CLOSE_WAIT_MS) {
		ops->sleep_ms(POLL_MS);
		ops->titles(now);
		int gone = !(is_app(before[0]) && shows(now, before[0])) &&
		           !(is_app(before[1]) && shows(now, before[1]));
		int steady = same(now[0], prev[0]) && same(now[1], prev[1]);
		if (gone && steady) {
			if (!stable_since)
				stable_since = ops->now_ms();
			if (ops->now_ms() - stable_since >= SETTLE_MS && ops->now_ms() - start >= min_ms)
				return;
		} else {
			stable_since = 0;
		}
		sceClibMemcpy(prev, now, sizeof(prev));
	}
	ops->log("launch: close wait timed out after 5 s; launching anyway");
}

#define MAX_APPS 16

typedef struct Snap {
	char titles[2][16];
	int  napps;                 /* <0: running-app list unavailable */
	int  apps[MAX_APPS];
} Snap;

static void snap(const LaunchOps *ops, Snap *sn)
{
	ops->titles(sn->titles);
	sceClibMemset(sn->apps, 0, sizeof(sn->apps));
	sn->napps = ops->apps ? ops->apps(sn->apps, MAX_APPS) : -1;
	if (sn->napps > MAX_APPS)
		sn->napps = MAX_APPS;
}

static int apps_changed(const Snap *a, const Snap *b)
{
	if (a->napps < 0 || b->napps < 0)
		return 0;
	if (a->napps != b->napps)
		return 1;
	for (int i = 0; i < a->napps; i++)
		if (a->apps[i] != b->apps[i])
			return 1;
	return 0;
}

/* After a launch: 1 as soon as anything shows the system acting on it - the
 * target in a framebuffer slot, any framebuffer owner change, or a change in
 * the running-app list (an app starting behind the lock screen, which keeps
 * the display). 0 only if all of them stayed exactly as before for the whole
 * window, i.e. the shell demonstrably did nothing. */
static int verify(const LaunchOps *ops, const char *target, const Snap *pre)
{
	Snap now;
	uint64_t start = ops->now_ms();
	while (ops->now_ms() - start < VERIFY_MS) {
		ops->sleep_ms(2 * POLL_MS);
		snap(ops, &now);
		if (shows(now.titles, target))
			return 1;
		if (!same(now.titles[0], pre->titles[0]) || !same(now.titles[1], pre->titles[1])) {
			ops->log("launch: framebuffer owner changed - accepting as started");
			return 1;
		}
		if (apps_changed(&now, pre)) {
			ops->log("launch: running-app list changed - accepting as started");
			return 1;
		}
	}
	return 0;
}

int launch_title(const char *target, int keep, const LaunchOps *ops)
{
	char before[2][16], uri[48];
	ops->titles(before);
	int have_titles = before[0][0] || before[1][0];
	if (!keep) {
		if (shows(before, target)) {
			ops->log("launch: target already running, not closing it");
		} else {
			int r = ops->destroy();
			ops->logx("launch: closed running app ->", r);
			if (r >= 0)
				wait_closed(ops, before);
		}
	}
	sceClibSnprintf(uri, sizeof(uri), "psgm:play?titleid=%s", target);
	int attempts = (keep || !have_titles) ? 1 : 2;
	for (int a = 0; a < attempts; a++) {
		Snap pre;
		snap(ops, &pre);
		int r = ops->launch(uri);
		ops->logx("launch: sceAppMgrLaunchAppByUri ->", r);
		if (r < 0)
			return r;
		if (attempts == 1 || shows(pre.titles, target) || verify(ops, target, &pre))
			return 0;
		ops->log(a == 0 ? "launch: nothing changed in 10 s; retrying once"
		                : "launch: nothing changed after the retry either");
	}
	return PVR_LAUNCH_NOT_STARTED;
}
