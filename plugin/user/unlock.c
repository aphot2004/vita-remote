/* unlock.c - `unlock [status|learn]` and the boot-time auto-unlock thread.
 * Detection = 32x17 luma thumbnail of the screen vs a stored lock-screen reference
 * (ux0:data/pvremote/lockref.bin, written by `unlock learn`). Black = screen off. No hooks, no
 * firmware-state guesses. Actions: wake tick, PS button, swipe up; max 3 attempts, each verified by
 * a new thumbnail. Without a reference `unlock` sends the sequence once and says "unverified";
 * the auto thread needs the reference (fails closed) and gives up after 3 attempts.
 * Pure logic takes UnlockOps so plugin/test/unlock_test.c can drive it on the host. */
#include <psp2/kernel/clib.h>
#include <psp2/kernel/threadmgr.h>
#include <psp2/kernel/processmgr.h>
#include <psp2/io/fcntl.h>
#include "user.h"

#define TW 32
#define TH 17
#define TN (TW * TH)
#define LOCK_DIFF   14      /* mean |luma delta| below this = same screen as the reference */
#define BLACK_LUMA  6       /* mean luma below this = screen off                           */
#define MAX_TRIES   3
#define PVR_LOCKREF PVR_DIR "/lockref.bin"
#define PVR_AUTOFLAG PVR_DIR "/autounlock.on"

typedef struct UnlockOps {
	int  (*thumb)(uint8_t *t);      /* TN luma bytes, 0 = ok */
	void (*wake)(void);             /* power tick */
	void (*ps)(void);
	void (*swipe_up)(void);
	void (*sleep_ms)(int ms);
	void (*log)(const char *m);
} UnlockOps;

enum { S_OFF, S_LOCKED, S_OTHER };

static int mean_diff(const uint8_t *a, const uint8_t *b)
{
	int s = 0;
	for (int i = 0; i < TN; i++)
		s += a[i] > b[i] ? a[i] - b[i] : b[i] - a[i];
	return s / TN;
}

static int classify(const uint8_t *t, const uint8_t *ref)
{
	int s = 0;
	for (int i = 0; i < TN; i++)
		s += t[i];
	if (s / TN < BLACK_LUMA)
		return S_OFF;
	return ref && mean_diff(t, ref) < LOCK_DIFF ? S_LOCKED : S_OTHER;
}

/* 0 = unlocked (or already), 1 = sent, unverified (no ref), -1 = still locked after MAX_TRIES,
 * -2 = capture failed. *tries = actions sent. */
static int unlock_run(const UnlockOps *o, const uint8_t *ref, int *tries)
{
	uint8_t t[TN];
	*tries = 0;
	if (o->thumb(t) < 0)
		return -2;
	if (ref && classify(t, ref) == S_OTHER)
		return 0;
	for (int a = 0; a < MAX_TRIES; a++) {
		(*tries)++;
		if (a == 0 || a == 2) {
			o->wake();
			o->ps();
			o->sleep_ms(1200);
		}
		if (a >= 1)
			o->swipe_up();
		o->sleep_ms(1500);
		if (!ref)
			continue;                      /* cannot verify: send the whole sequence once */
		if (o->thumb(t) < 0)
			return -2;
		if (classify(t, ref) == S_OTHER)
			return 0;
	}
	return ref ? -1 : 1;
}

#ifndef UNLOCK_TEST
static uint8_t g_ref[TN];
static int g_have_ref, g_ref_loaded;
static volatile int g_busy;
static uint8_t g_ub[PVR_BAND_BYTES];

static void ref_load(void)
{
	if (g_ref_loaded)
		return;
	g_ref_loaded = 1;
	uint8_t buf[4 + TN];
	SceUID fd = sceIoOpen(PVR_LOCKREF, SCE_O_RDONLY, 0);
	if (fd < 0)
		return;
	int n = sceIoRead(fd, buf, sizeof(buf));
	sceIoClose(fd);
	if (n == (int)sizeof(buf) && !sceClibMemcmp(buf, "LRF1", 4)) {
		sceClibMemcpy(g_ref, buf + 4, TN);
		g_have_ref = 1;
	}
}

static int ref_save(const uint8_t *t)
{
	uint8_t buf[4 + TN];
	sceClibMemcpy(buf, "LRF1", 4);
	sceClibMemcpy(buf + 4, t, TN);
	SceUID fd = sceIoOpen(PVR_LOCKREF, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_TRUNC, 0666);
	if (fd < 0)
		return -1;
	int n = sceIoWrite(fd, buf, sizeof(buf));
	sceIoClose(fd);
	if (n != (int)sizeof(buf))
		return -1;
	sceClibMemcpy(g_ref, t, TN);
	g_have_ref = g_ref_loaded = 1;
	return 0;
}

static int op_thumb(uint8_t *t)
{
	int idx = pick_fb(NULL);
	if (idx < 0)
		return idx;
	for (int row = 0; row < TH; row++) {       /* row `row` of 17 bands: its middle line */
		int r = pvrShotBand(idx, row * PVR_SHOT_BAND, PVR_SHOT_BAND, g_ub);
		if (r < 0)
			return r;
		const uint8_t *s = g_ub + (PVR_SHOT_BAND / 2) * PVR_SHOT_W * 3;
		for (int x = 0; x < TW; x++) {
			const uint8_t *p = s + (x * (PVR_SHOT_W / TW) + 7) * 3;
			t[row * TW + x] = (uint8_t)((p[0] * 3 + p[1] * 6 + p[2]) / 10);
		}
	}
	return 0;
}
static void op_wake(void)
{
	if (imp_ok((const void *)sceKernelPowerTick))
		sceKernelPowerTick(SCE_KERNEL_POWER_TICK_DISABLE_AUTO_SUSPEND);
}
static void op_ps(void)
{
	pvrButtons(0x10000u, 150);
	sceKernelDelayThread(150 * 1000);
	pvrButtons(0, 0);
}
static void op_swipe(void)
{
	for (int i = 0; i <= 18; i++) {
		if (pvrTouch(480, 520 - (520 - 60) * i / 18, 100) < 0)
			break;
		sceKernelDelayThread(16000);
	}
	pvrTouch(0, 0, 0);
}
static void op_sleep(int ms) { sceKernelDelayThread((SceUInt)ms * 1000u); }
static void op_log(const char *m) { ulog("%s", m); }
static const UnlockOps k_ops = { op_thumb, op_wake, op_ps, op_swipe, op_sleep, op_log };

/* ext-command convention (see user.h). */
int unlock_cmd(int ac, char **av, char *out, int cap)
{
	if (sceClibStrcmp(av[0], "unlock"))
		return -2;
	if (__sync_lock_test_and_set(&g_busy, 1))      /* atomic: the boot auto thread shares g_ub/g_busy */
		return sceClibSnprintf(out, cap, "err unlock busy");
	ref_load();
	int n, tries = 0;
	if (ac > 1 && sceClibStrcmp(av[1], "status") && sceClibStrcmp(av[1], "learn")) {
		n = sceClibSnprintf(out, cap, "err usage: unlock [status|learn]");
	} else if (ac > 1 && !sceClibStrcmp(av[1], "learn")) {
		uint8_t t[TN];
		op_wake();
		int r = op_thumb(t);
		if (r < 0)
			n = sceClibSnprintf(out, cap, "err learn capture 0x%08x", (unsigned)r);
		else if (classify(t, NULL) == S_OFF)
			n = sceClibSnprintf(out, cap, "err learn: screen is off (wake it first)");
		else if (ref_save(t) < 0)
			n = sceClibSnprintf(out, cap, "err learn: cannot write lockref.bin");
		else
			n = sceClibSnprintf(out, cap, "ok learned current screen as lock reference");
	} else if (ac > 1) {
		uint8_t t[TN];
		int r = op_thumb(t);
		n = sceClibSnprintf(out, cap, "unlock ref=%s state=%s auto=%s", g_have_ref ? "yes" : "none",
		        r < 0 ? "unknown" : classify(t, g_have_ref ? g_ref : NULL) == S_OFF ? "off" :
		        !g_have_ref ? "unknown" : classify(t, g_ref) == S_LOCKED ? "locked" : "unlocked",
		        file_exists(PVR_AUTOFLAG) ? "on" : "off");
	} else {
		int r = unlock_run(&k_ops, g_have_ref ? g_ref : NULL, &tries);
		ulog("unlock: result %d after %d attempt(s)", r, tries);
		n = r == 0 ? sceClibSnprintf(out, cap, "ok unlocked tries=%d", tries) :
		    r == 1 ? sceClibSnprintf(out, cap, "ok unverified tries=%d (no lockref: run `unlock learn` on the lock screen)", tries) :
		    r == -1 ? sceClibSnprintf(out, cap, "err still locked after %d attempts", tries) :
		              sceClibSnprintf(out, cap, "err unlock capture failed");
	}
	__sync_lock_release(&g_busy);
	return n < 0 ? 0 : n;
}

/* Boot helper: ~20 s after module_start, poll up to 90 s for the lock screen, then unlock once.
 * Sleeps in 1 s steps so unlock_stop() (plugin off / module_stop) is seen within ~1 s. */
static SceUID g_ath = -1;
static volatile int g_astop;

static int auto_wait(int secs)
{
	for (int i = 0; i < secs && !g_astop; i++)
		sceKernelDelayThread(1000 * 1000);
	return g_astop;
}

static int auto_thread(SceSize a, void *p)
{
	(void)a; (void)p;
	if (auto_wait(20))
		return 0;
	ref_load();
	if (!g_have_ref) {
		ulog("autounlock: no lockref.bin - idle (run `unlock learn` on the lock screen)");
		return 0;
	}
	for (int i = 0; i < 30 && !g_astop; i++) {
		uint8_t t[TN];
		if (!__sync_lock_test_and_set(&g_busy, 1)) {
			int tries = 0, r = -2;
			if (op_thumb(t) >= 0 && classify(t, g_ref) == S_LOCKED) {
				r = unlock_run(&k_ops, g_ref, &tries);
				__sync_lock_release(&g_busy);
				ulog("autounlock: result %d after %d attempt(s)", r, tries);
				return 0;
			}
			__sync_lock_release(&g_busy);
		}
		if (auto_wait(3))
			return 0;
	}
	if (!g_astop)
		ulog("autounlock: lock screen not seen - nothing done");
	return 0;
}

void unlock_auto_start(void)
{
	if (g_ath >= 0 || !file_exists(PVR_AUTOFLAG))
		return;
	g_astop = 0;
	g_ath = sceKernelCreateThread("PvrUnlock", auto_thread, 0xBC, 0x3000, 0, 0, NULL);
	if (g_ath >= 0 && sceKernelStartThread(g_ath, 0, NULL) < 0) {
		sceKernelDeleteThread(g_ath);
		g_ath = -1;
	}
}

/* An unlock attempt in progress (~2 s) is finished, not interrupted. */
void unlock_stop(void)
{
	g_astop = 1;
	SceUInt to = 5 * 1000 * 1000;
	if (g_ath >= 0 && sceKernelWaitThreadEnd(g_ath, NULL, &to) >= 0) {
		sceKernelDeleteThread(g_ath);
		g_ath = -1;
	}
}
#endif
