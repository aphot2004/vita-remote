/* awake.c - keep the console from AUTO-SUSPENDING while someone is using it.
 *
 * Only sceKernelPowerTick(SCE_KERNEL_POWER_TICK_DISABLE_AUTO_SUSPEND), every
 * 10 s, which just restarts the auto-suspend timer: the screen still dims and
 * turns off normally, and no power lock is taken, so nothing of Wi-Fi Turbo's
 * (which uses the same stateless tick) can be undone.
 *
 * Modes: auto (default) = tick while an authenticated remote client or FTP
 * session exists, and for a grace period after the last one leaves (default
 * 5 min, `awake grace <sec>`; the CLI client connects once per command, so
 * the grace is what keeps a working session alive); on = always, until
 * `awake off`; off = never. Charging does NOT release the hold (a charging
 * Vita still auto-suspends and drops Wi-Fi, seen on hardware); it is only
 * reported in `awake status`. The tick is issued whether the screen is on,
 * dimmed, off or on the lock screen. Ticking stops when:
 *  - the power button is pressed: while ticking, a press only turns the screen
 *    off and SceShell does not sleep (turbo, tested on device), so we stop and,
 *    if we were ticking and no suspend has started 3 s later, request the
 *    suspend ourselves (turbo requests at 2 s, so with turbo active its request
 *    wins and ours is skipped). A resume, or the screen coming back first,
 *    re-arms ticking;
 *  - (auto mode) 30 minutes have passed with no client command or transfer
 *    progress, so a leaked session count can never keep the Vita awake forever.
 * Without the ScePower callback there is no power-button release, so we then
 * never tick at all. Thread: 12 KiB stack (status_tick runs here too), priority 0xBC, wakes once a second
 * in sceKernelDelayThreadCB so the callback is delivered on it. It also watches the enabled switch
 * (onoff_tick): when the plugin is switched off it shuts everything down and exits (no tick, no
 * callback, no thread left running). */
#include <psp2/kernel/clib.h>
#include <psp2/kernel/processmgr.h>
#include <psp2/kernel/threadmgr.h>
#include <psp2/power.h>
#include "user.h"

#define TICK_EVERY_US  (10ull * 1000000)
#define GRACE_DEFAULT_S 300
#define GRACE_MAX_S     3600
#ifndef AWAKE_CAP_US
#define AWAKE_CAP_US   (30ull * 60 * 1000000)   /* max ticking without activity */
#endif
#define SLEEP_GRACE_US (3ull * 1000000)

enum { AW_AUTO, AW_ON, AW_OFF };
static const char *const k_mode[] = { "auto", "on", "off" };

static SceUID          g_aw_th = -1;
static int             g_aw_err;             /* thread create/start error       */
static volatile int    g_stop, g_mode = AW_AUTO, g_active;
/* One counter per writer thread (0 = main server, 1 = FTP), so no update can
 * be lost without atomics; readers just add them. */
static volatile int    g_sess[2];
#define g_sessions (g_sess[0] + g_sess[1])
static volatile uint64_t g_last_end, g_last_activity;
static volatile int    g_grace_s = GRACE_DEFAULT_S;
static volatile int    g_sleep_req, g_suspending, g_was_ticking;
static volatile uint64_t g_sleep_at;

static uint64_t now_us(void) { return (uint64_t)sceKernelGetProcessTimeWide(); }

/* NULL = keep the Vita awake, else the reason not to. */
static const char *why_released(void)
{
	if (g_mode == AW_OFF)
		return "mode off";
	if (g_sleep_req || g_suspending)
		return "power button / suspend";
	if (g_mode == AW_ON)
		return NULL;                     /* until `awake off` */
	if (!(g_sessions > 0 ||
	      (g_last_end && now_us() - g_last_end < (uint64_t)g_grace_s * 1000000ull)))
		return "no session (grace over)";
	if (now_us() - g_last_activity > AWAKE_CAP_US)
		return "30 min without client activity";
	return NULL;
}

static int __attribute__((unused)) want(void)   /* used by the host test */
{
	return why_released() == NULL;
}

static int power_cb(int notify_id, int notify_count, int info, void *common)
{
	(void)notify_id; (void)notify_count; (void)common;
	if (info & SCE_POWER_CB_BUTTON_POWER_PRESS) {
		g_was_ticking = g_active;
		g_sleep_at = now_us();
		g_sleep_req = 1;
	}
	if (info & SCE_POWER_CB_SYSTEM_SUSPEND)
		g_suspending = 1;
	else if ((info & SCE_POWER_CB_APP_RESUMING) && g_sleep_req && !g_suspending &&
	         !(info & SCE_POWER_CB_BUTTON_POWER_PRESS))
		g_sleep_req = 0;                     /* screen back on before sleeping */
	if (info & (SCE_POWER_CB_SYSTEM_RESUMING | SCE_POWER_CB_SYSTEM_RESUME)) {
		g_sleep_req = 0;
		g_suspending = 0;
	}
	return 0;
}

static int awake_thread(SceSize args, void *argp)
{
	(void)args; (void)argp;
	uint64_t last_tick = 0;
	SceUID cb = -1;
	int cb_reg = 0, sleep_sent = 0;
	int ok = imp_ok((const void *)sceKernelPowerTick);
	if (!ok)
		ulog("awake: sceKernelPowerTick not connected - stay-awake disabled");
	if (imp_ok((const void *)sceKernelCreateCallback) &&
	    imp_ok((const void *)scePowerRegisterCallback) &&
	    imp_ok((const void *)sceKernelDelayThreadCB)) {
		cb = sceKernelCreateCallback("PvrPowerCb", 0, power_cb, NULL);
		cb_reg = cb >= 0 && scePowerRegisterCallback(cb) >= 0;
	}
	if (!cb_reg) {
		ulog("awake: power-button callback unavailable (0x%08x) - stay-awake disabled",
		     (unsigned)cb);
		ok = 0;                 /* never tick without the power-button release */
	}
	const char *last_why = "";
	while (!g_stop) {
		const char *why = ok ? why_released() : "unavailable";
		int w = why == NULL;
		if (w != g_active || (!w && why != last_why)) {
			g_active = w;
			ulog("awake: %s%s (mode=%s sessions=%d)", w ? "holding off auto-suspend" : "released: ",
			     w ? "" : why, k_mode[g_mode], g_sessions);
		}
		last_why = w ? "" : why;
		if (w && now_us() - last_tick >= TICK_EVERY_US) {
			sceKernelPowerTick(SCE_KERNEL_POWER_TICK_DISABLE_AUTO_SUSPEND);
			last_tick = now_us();
		}
		if (!g_sleep_req) {
			sleep_sent = 0;
		} else if (!sleep_sent && g_was_ticking && !g_suspending &&
		           now_us() - g_sleep_at >= SLEEP_GRACE_US) {
			sleep_sent = 1;                  /* our tick may have blocked the sleep */
			if (imp_ok((const void *)scePowerRequestSuspend)) {
				int r = scePowerRequestSuspend();
				ulog("awake: power button - requested suspend (0x%08x)", (unsigned)r);
			}
		}
		if (onoff_tick()) {                  /* Settings toggle off / safe mode (onoff.c) */
			ulog("awake: plugin switched off - stopping everything");
			onoff_shutdown(1);
			if (!file_exists(PVR_ENABLED))
				onoff_mirror(0);
			status_off();
			pvrLogFlush();
			break;                           /* parked: this was the last running thread */
		}
		status_tick();                       /* Settings page channel (status.c) */
		if (cb_reg)
			sceKernelDelayThreadCB(1000 * 1000);
		else
			sceKernelDelayThread(1000 * 1000);
	}
	if (cb_reg && imp_ok((const void *)scePowerUnregisterCallback))
		scePowerUnregisterCallback(cb);
	if (cb >= 0 && imp_ok((const void *)sceKernelDeleteCallback))
		sceKernelDeleteCallback(cb);
	g_active = 0;
	return 0;
}

void awake_start(void)
{
	if (g_aw_th >= 0)
		return;
	g_stop = 0;
	g_last_activity = now_us();
	g_aw_th = sceKernelCreateThread("PvrAwake", awake_thread, 0xBC, 0x3000, 0, 0, NULL);
	int r = g_aw_th >= 0 ? sceKernelStartThread(g_aw_th, 0, NULL) : g_aw_th;
	if (r < 0) {
		if (g_aw_th >= 0)
			sceKernelDeleteThread(g_aw_th);
		g_aw_th = -1;
		g_aw_err = r;
		ulog("awake: thread create/start failed 0x%08x - stay-awake disabled", (unsigned)r);
	} else {
		g_aw_err = 0;
	}
}

void awake_stop(void)
{
	if (g_aw_th < 0)
		return;
	g_stop = 1;
	SceUInt to = 3 * 1000 * 1000;
	if (sceKernelWaitThreadEnd(g_aw_th, NULL, &to) >= 0)
		sceKernelDeleteThread(g_aw_th);
	g_aw_th = -1;
	g_active = 0;
}

/* +1 when a session authenticates, -1 when it ends. which: AWAKE_MAIN/AWAKE_FTP;
 * each counter is only ever written by its own thread. */
void awake_session(int which, int delta)
{
	if (which < 0 || which > 1)
		return;
	int before = g_sessions;
	int n = g_sess[which] + delta;
	g_sess[which] = n < 0 ? 0 : n;
	if (delta > 0)
		g_last_activity = now_us();
	if (before > 0 && g_sessions == 0)
		g_last_end = now_us();       /* the last session just ended: start grace */
}

void awake_activity(void)
{
	g_last_activity = now_us();
}

int awake_active(void)
{
	return g_active;
}

/* "on", "off", or "off(no thread)" for `info`. */
const char *awake_info(void)
{
	if (g_aw_th < 0 && g_aw_err)
		return "off(no thread)";
	return g_active ? "on" : "off";
}

const char *awake_mode(void) { return k_mode[g_mode]; }

/* Charging state, informational only. */
static void power_info(char *out, int len)
{
	int online = imp_ok((const void *)scePowerIsPowerOnline) ? scePowerIsPowerOnline() : -1;
	int pct = imp_ok((const void *)scePowerGetBatteryLifePercent) ? scePowerGetBatteryLifePercent() : -1;
	int chg = imp_ok((const void *)scePowerIsBatteryCharging) ? scePowerIsBatteryCharging() : -1;
	sceClibSnprintf(out, len, "power=%s battery=%d charging=%d",
	                online == 1 ? "ac" : online == 0 ? "battery" : "?", pct, chg);
}

/* `awake [on|off|auto|status|grace <sec>]`: one reply line into msg. */
void awake_cmd(int ac, char **av, char *msg, int len)
{
	const char *arg = ac > 0 ? av[0] : NULL;
	int m = -1, set_grace = 0;
	if (arg)
		for (int i = 0; i < 3; i++)
			if (!sceClibStrncmp(arg, k_mode[i], 5) &&
			    sceClibStrnlen(arg, 6) == sceClibStrnlen(k_mode[i], 6))
				m = i;
	if (arg && !sceClibStrncmp(arg, "grace", 6)) {
		int v = -1;
		if (ac == 2) {
			v = 0;
			for (const char *p = av[1]; *p && v >= 0; p++)
				v = (*p >= '0' && *p <= '9' && v <= GRACE_MAX_S) ? v * 10 + (*p - '0') : -1;
			if (!av[1][0] || v > GRACE_MAX_S)
				v = -1;
		}
		if (v < 0) {
			sceClibSnprintf(msg, len, "err usage: awake grace <0-%d seconds>", GRACE_MAX_S);
			return;
		}
		g_grace_s = v;
		set_grace = 1;
		ulog("awake: grace -> %d s", v);
	} else if (arg && sceClibStrncmp(arg, "status", 7) && m < 0) {
		sceClibSnprintf(msg, len, "err usage: awake on|off|auto|status|grace <sec>");
		return;
	}
	if (m >= 0 && m != g_mode) {
		g_mode = m;
		g_last_activity = now_us();
		ulog("awake: mode -> %s", k_mode[m]);
	}
	char th[24], pw[48];
	if (g_aw_th >= 0)
		sceClibSnprintf(th, sizeof(th), "ok");
	else if (g_aw_err)
		sceClibSnprintf(th, sizeof(th), "failed(0x%08x)", (unsigned)g_aw_err);
	else
		sceClibSnprintf(th, sizeof(th), "none");
	power_info(pw, sizeof(pw));
	sceClibSnprintf(msg, len, "%s mode=%s active=%d sessions=%d grace_s=%d thread=%s %s",
	                (m >= 0 || set_grace) ? "ok awake" : "awake", k_mode[g_mode], g_active,
	                g_sessions, g_grace_s, th, pw);
}
