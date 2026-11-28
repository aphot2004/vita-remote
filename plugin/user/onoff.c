/* onoff.c - the plugin's one on/off switch: ux0:data/pvremote/enabled (Settings toggle), overridden
 * by safe mode (ur0:/ux0:data/pvremote/disable).
 *  - Boot: main.c checks onoff_want() before creating anything; OFF -> module_start returns
 *    SCE_KERNEL_START_NO_RESIDENT (the loader unloads us: no thread, socket, hook or memory left).
 *  - Live: onoff_tick() runs on the awake thread (already wakes once a second; no new thread).
 *    Every 2nd tick it stats the three files; two OFF reads in a row (2-4 s, so one flaky stat
 *    cannot kill a session) -> the awake thread calls onoff_shutdown(1), writes status.txt
 *    state=off and leaves its loop. Parked = zero running threads. Back ON = next restart.
 *  - ur0:data/pvremote/enabled mirrors the ux0 flag for the overlay kernel module, which loads
 *    before ux0 is mounted (onoff_mirror; Settings writes it too, best effort). */
#include <psp2/io/fcntl.h>
#include <psp2/io/stat.h>
#include "user.h"

int onoff_want(void)
{
	return file_exists(PVR_ENABLED) && !file_exists(PVR_DISABLE) && !file_exists(PVR_DIR_UR0 "/disable");
}

void onoff_mirror(int on)
{
	if (!on) {
		sceIoRemove(PVR_ENABLED_UR0);
		return;
	}
	if (file_exists(PVR_ENABLED_UR0))
		return;
	sceIoMkdir("ur0:data", 0777);
	sceIoMkdir(PVR_DIR_UR0, 0777);
	SceUID fd = sceIoOpen(PVR_ENABLED_UR0, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_TRUNC, 0666);
	if (fd >= 0)
		sceIoClose(fd);
}

int onoff_tick(void)
{
	static int t, miss;
	if (++t & 1)
		return 0;
	miss = onoff_want() ? 0 : miss + 1;
	return miss >= 2;
}

/* Order matters: the server first, so no client command can start a worker (ftp, install,
 * perf, uninstall, fps, inputrec) after that worker was stopped. Every step is idempotent
 * (module_stop may run after a live off). A client's stream buffer is freed by its own
 * thread on disconnect. */
void onoff_shutdown(int from_awake)
{
	server_stop();          /* listener + client sockets closed, client threads joined (3 s each) */
	ftp_shutdown();
	install_stop();         /* also closes the install popup thread */
	apps_stop();            /* uninstall worker */
	perf_stop();            /* netping/speedtest worker; clocks back to the saved values */
	unlock_stop();          /* boot auto-unlock thread */
	metrics_stop();         /* fps sampler */
	inputrec_stop();
	if (!from_awake)
		awake_stop();       /* after a live off the awake thread has already left its loop */
}
