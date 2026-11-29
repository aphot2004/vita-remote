/* status.c - file channel to the Settings page (plusvita_remote_settings.suprx runs in the Settings
 * process, so it cannot call us). status_tick() runs once a second on the awake thread (the server
 * thread blocks in accept()):
 *   - writes ux0:data/pvremote/status.txt (pvstatus.h keys) every 5 s and whenever a field changes;
 *   - consumes cmd.txt: renamed to cmd.work, read (<= PVS_CMD_MAX bytes), deleted, and only exact
 *     whitelisted lines run (ftp on/off, awake auto/on/off, restart). Commands left from an earlier
 *     boot are deleted unread on the first tick, so a stale "restart" can never reboot-loop.
 * Everything optional fails closed: no NetCtl -> ip=?, no ScePower -> batt=-1 / restart refused.
 * status_off() leaves "ver=..\nstate=off\n" when the plugin is switched off (Settings: "off"). */
#include <psp2/io/fcntl.h>
#include <psp2/io/stat.h>
#include <psp2/kernel/clib.h>
#include <psp2/kernel/processmgr.h>
#include <psp2/power.h>
#include "user.h"
#include "../pvstatus.h"

#define WRITE_EVERY_US (5ull * 1000000)
#define CRASH_EVERY_US (60ull * 1000000)

/* sceNetCtlInetGetInfo(SCE_NETCTL_INFO_GET_IP_ADDRESS = 15) -> dotted IP; "?" when unknown. */
static void local_ip(char *out, int cap)
{
	static int (*get)(int, void *);
	static char info[0x100];                         /* SceNetCtlInfo */
	if (!get)                                        /* NetCtl loads after us: retry every tick */
		get = resolve_or_weak("SceLibNetCtl", 0xC6083AE1, 0xB26D07F3, NULL);
	sceClibMemset(info, 0, sizeof(info));
	if (!get || get(15, info) < 0 || !info[0]) {
		sceClibSnprintf(out, cap, "?");
		return;
	}
	info[15] = 0;
	sceClibSnprintf(out, cap, "%s", info);
}

/* Newest psp2core-*.psp2dmp name via crash.c's lister, or "none". */
static void last_crash(char *out, int cap)
{
	static char b[160];
	char *av[1] = { "crashes" };
	int n = crash_cmd(1, av, b, sizeof(b));
	int i = 0;
	if (n > 9 && !sceClibStrncmp(b, "psp2core-", 9))
		while (i < n && i < cap - 1 && b[i] != ' ' && b[i] != '\n') { out[i] = b[i]; i++; }
	if (!i)
		sceClibSnprintf(out, cap, "none");
	else
		out[i] = 0;
}

static void do_restart(void)
{
	if (install_busy() || !imp_ok((const void *)scePowerRequestColdReset)) {
		ulog("status: cmd restart refused (install running or no ScePower)");
		return;
	}
	ulog("status: cmd restart (from Settings)");
	pvrLogFlush();
	sceKernelDelayThread(500 * 1000);
	scePowerRequestColdReset();
}

static void run_cmds(void)
{
	static char b[PVS_CMD_MAX + 1], msg[128];
	/* Caller holds the server lock, so ftp/awake commands never race a client's. */
	if (!imp_ok((const void *)sceIoRename) || !imp_ok((const void *)sceIoRead))
		return;
	sceIoRemove(PVS_CMD_WORK);
	if (sceIoRename(PVS_CMD, PVS_CMD_WORK) < 0)
		return;                                      /* no pending commands */
	int n = 0;
	SceUID fd = sceIoOpen(PVS_CMD_WORK, SCE_O_RDONLY, 0);
	if (fd >= 0) {
		n = sceIoRead(fd, b, PVS_CMD_MAX);
		sceIoClose(fd);
	}
	sceIoRemove(PVS_CMD_WORK);
	int restart = 0;
	for (int i = 0; i < n;) {
		int e = i;
		while (e < n && b[e] != '\n')
			e++;
		int id = pvs_cmd_parse(b + i, e - i);
		char *av[1];
		msg[0] = 0;
		switch (id) {
		case PVC_FTP_ON:     av[0] = "on";   ftp_cmd(1, av, msg, sizeof(msg)); break;
		case PVC_FTP_OFF:    av[0] = "off";  ftp_cmd(1, av, msg, sizeof(msg)); break;
		case PVC_AWAKE_AUTO: av[0] = "auto"; awake_cmd(1, av, msg, sizeof(msg)); break;
		case PVC_AWAKE_ON:   av[0] = "on";   awake_cmd(1, av, msg, sizeof(msg)); break;
		case PVC_AWAKE_OFF:  av[0] = "off";  awake_cmd(1, av, msg, sizeof(msg)); break;
		case PVC_RESTART:    restart = 1; break;
		default:             if (e > i) ulog("status: cmd.txt line ignored (not whitelisted)");
		}
		if (msg[0])
			ulog("status: cmd %s -> %.80s", pvs_cmds[id], msg);
		i = e + 1;
	}
	if (restart)
		do_restart();
}

static char g_act[40];
static volatile uint64_t g_act_t;

void act_set(const char *label)
{
	uint64_t now = (uint64_t)sceKernelGetProcessTimeWide();
	if (!label || !label[0])
		return;
	if (sceClibStrncmp(g_act, label, sizeof(g_act)) != 0) {   /* racy copy is fine: display text only */
		int i = 0;
		for (; label[i] && i < (int)sizeof(g_act) - 1; i++)
			g_act[i] = (label[i] >= 0x20 && label[i] < 0x7F) ? label[i] : '?';
		g_act[i] = 0;
	}
	g_act_t = now;
}

/* Status body without the uptime line (so change detection ignores the clock). */
static int format(char *o, int cap, const char *crash)
{
	char ip[20], inst[64];
	local_ip(ip, sizeof(ip));
	install_status(inst, sizeof(inst));
	for (char *p = inst; *p; p++)
		if (*p == '\n' || *p == '\r') *p = ' ';
	int batt = imp_ok((const void *)scePowerGetBatteryLifePercent) ? scePowerGetBatteryLifePercent() : -1;
	int fp = ftp_port();
	char ftp[8];
	if (fp > 0) sceClibSnprintf(ftp, sizeof(ftp), "%d", fp);
	else        sceClibSnprintf(ftp, sizeof(ftp), "off");
	char act[40] = "";
	if (!sceClibStrncmp(inst, "run ", 4))
		sceClibSnprintf(act, sizeof(act), "install %s", inst + 4);
	else if ((uint64_t)sceKernelGetProcessTimeWide() - g_act_t < 4 * 1000 * 1000)
		sceClibSnprintf(act, sizeof(act), "%s", g_act);
	int n = sceClibSnprintf(o, cap,
	        "ver=%s\nstate=on\nip=%s\nport=%d\nftp=%s\nclient=%d\nawake=%s\nawake_active=%d\nbatt=%d\n"
	        "install=%s\ncrash=%s\nact=%s\n",
	        PVR_VERSION, ip, PVR_PORT, ftp, server_client(), awake_mode(), awake_active(), batt,
	        inst, crash, act);
	return n < 0 ? 0 : n >= cap ? cap - 1 : n;
}

/* Write status.tmp, then rename it over status.txt, so Settings never reads a truncated file.
 * If rename refuses an existing target, remove + rename (file missing for an instant = "unavailable",
 * never a partial read). Without sceIoRename: the old in-place write. */
static void write_status(const char *b, int n)
{
	int tmp = imp_ok((const void *)sceIoRename);
	SceUID fd = sceIoOpen(tmp ? PVS_STATUS_T : PVS_STATUS, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_TRUNC, 0666);
	if (fd < 0)
		return;
	int w = sceIoWrite(fd, b, n);
	sceIoClose(fd);
	if (!tmp)
		return;
	if (w != n) {
		sceIoRemove(PVS_STATUS_T);
		return;
	}
	if (sceIoRename(PVS_STATUS_T, PVS_STATUS) < 0) {
		sceIoRemove(PVS_STATUS);
		sceIoRename(PVS_STATUS_T, PVS_STATUS);
	}
}

static uint64_t last_scan;                           /* file scope: the host test resets it */

void status_tick(void)
{
	static int init;
	static uint64_t last_write;
	static char crash[100] = "none", cur[PVS_MAX], prev[PVS_MAX];
	uint64_t now = (uint64_t)sceKernelGetProcessTimeWide();
	if (!init) {
		init = 1;
		sceIoMkdir(PVS_DIR, 0777);
		sceIoRemove(PVS_CMD);                        /* never run commands from an earlier boot */
		sceIoRemove(PVS_CMD_WORK);
	}
	/* Commands and the crash scan (crash.c's static tables) only under the server lock; if a client
	 * command holds it, skip this tick (never block the awake thread: it delivers the power callback). */
	if (server_trylock()) {
		run_cmds();
		if (!last_scan || now - last_scan >= CRASH_EVERY_US) {
			last_scan = now;
			last_crash(crash, sizeof(crash));
		}
		server_unlock();
	}
	int n = format(cur, sizeof(cur) - 24, crash);
	if (last_write && now - last_write < WRITE_EVERY_US && !sceClibStrncmp(cur, prev, sizeof(prev)))
		return;
	sceClibMemcpy(prev, cur, sizeof(prev));
	last_write = now;
	unsigned up = (unsigned)(now / 60000000ull);
	n += sceClibSnprintf(cur + n, sizeof(cur) - n, "up=%uh%02um\n", up / 60, up % 60);
	write_status(cur, n);
}

/* Plugin switched off (boot or live): the Settings page shows "off" and sends no commands; a
 * pending cmd.txt is dropped so nothing runs at a later boot either. */
void status_off(void)
{
	static const char b[] = "ver=" PVR_VERSION "\nstate=off\n";
	sceIoMkdir(PVS_DIR, 0777);
	sceIoRemove(PVS_CMD);
	sceIoRemove(PVS_CMD_WORK);
	write_status(b, sizeof(b) - 1);
}
