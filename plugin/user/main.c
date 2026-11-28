/* main.c - plusvita_remote.suprx (loaded under *main = SceShell).
 *
 * module_start does no networking and no hooking: it checks the core weak
 * imports, safe mode, the enable file and the kernel module, then starts the
 * server thread (server.c), which waits for the shell to finish booting before
 * touching SceNet. Default is OFF: without ux0:data/pvremote/enabled nothing
 * starts and the module unloads itself. Switching it off while running: onoff.c. */
#include <psp2/io/fcntl.h>
#include <psp2/io/stat.h>
#include <psp2/kernel/clib.h>
#include <psp2/kernel/modulemgr.h>
#include <psp2/kernel/threadmgr.h>
#include <psp2/kernel/processmgr.h>
#include <taihen.h>
#include "user.h"

/* Every "stay idle" path returns NO_RESIDENT: the loader unloads the module, so nothing of ours
 * (thread, socket, hook, memory) stays in SceShell. Only the success path is resident. */
#define IDLE SCE_KERNEL_START_NO_RESIDENT

int module_start(SceSize argc, const void *args)
{
	(void)argc; (void)args;
	/* Libraries every process has before any plugin: if even these are not
	 * connected something is badly off - do nothing at all. */
	if (!imp_ok((const void *)sceIoOpen) || !imp_ok((const void *)sceIoWrite) ||
	    !imp_ok((const void *)sceIoClose) || !imp_ok((const void *)sceIoGetstat) ||
	    !imp_ok((const void *)sceIoMkdir) || !imp_ok((const void *)sceIoRemove) ||
	    !imp_ok((const void *)sceClibSnprintf) ||
	    !imp_ok((const void *)sceClibVsnprintf) || !imp_ok((const void *)sceClibStrnlen) ||
	    !imp_ok((const void *)sceKernelCreateThread) || !imp_ok((const void *)sceKernelStartThread) ||
	    !imp_ok((const void *)sceKernelDelayThread) ||
	    !imp_ok((const void *)sceKernelGetProcessTimeWide))
		return IDLE;

	ubootlog_trim();
	ubootlog("user " PVR_VERSION ": module_start");
	if (file_exists(PVR_DISABLE) || file_exists(PVR_DIR_UR0 "/disable")) {
		ubootlog("user: SAFE MODE (disable file present) - unloaded");
		return IDLE;
	}
	tai_module_info_t ti;
	ti.size = sizeof(ti);
	if (taiGetModuleInfo("SceShell", &ti) < 0) {
		ubootlog("user: not inside SceShell - unloaded (list me under *main only)");
		return IDLE;
	}
	if (!onoff_want()) {
		onoff_mirror(0);            /* overlay module: stay off from the next boot on */
		status_off();               /* Settings must not show a previous boot's status */
		ubootlog("user: disabled (Settings > Network > Vita Remote, or ux0:data/pvremote/enabled) - unloaded");
		return IDLE;
	}
	if (pvrPing() != PVR_MAGIC) {
		ubootlog("user: kernel module did not answer pvrPing - unloaded");
		return IDLE;
	}
	if (pvrStatus() & PVR_ST_SAFE) {
		ubootlog("user: kernel is in safe mode - unloaded");
		return IDLE;
	}
	onoff_mirror(1);
	int r = server_start();
	if (r < 0) {
		/* server_start may already have started the awake thread: stop it before unloading */
		onoff_shutdown(0);
		ubootlog("user: server thread could not be created - unloaded");
		return IDLE;
	}
	ubootlog("user: server thread started - start complete");
	unlock_auto_start();        /* own thread, waits 20 s; fails closed */
	pvrLogFlush();              /* kernel boot lines reach kernel.log now ux0 is up */
	return SCE_KERNEL_START_SUCCESS;
}

int module_stop(SceSize argc, const void *args)
{
	(void)argc; (void)args;
	ulog("user: module_stop");
	onoff_shutdown(0);
	return SCE_KERNEL_STOP_SUCCESS;
}
