/* main.c - plusvita_remote_kernel.skprx entry points and the SceVitaRemote
 * syscall library (see common.h and kernel.yml).
 *
 * module_start installs NO hooks: it starts the log, checks safe mode and
 * resolves a few firmware exports. Touch hooks are installed on first use
 * (input.c); screenshots and buttons need no hooks at all. */
#include <psp2kern/kernel/modulemgr.h>
#include <psp2kern/kernel/sysmem.h>
#include <psp2kern/kernel/sysclib.h>
#include <psp2kern/io/stat.h>
#include <taihen.h>
#include "../common.h"
#include "klog.h"
#include "kmod.h"

int module_get_export_func(SceUID pid, const char *modname, uint32_t libnid,
                           uint32_t funcnid, uintptr_t *func);

static int g_safe = 1;     /* until module_start has decided otherwise */

int pvr_resolve(const char *mod, unsigned int libnid, unsigned int funcnid, void **out)
{
	uintptr_t f = 0;
	int r = module_get_export_func(KERNEL_PID, mod, libnid, funcnid, &f);
	if (r < 0 || !f) {
		klog("resolve %s 0x%08x/0x%08x failed (0x%08x)", mod, libnid, funcnid, (unsigned)r);
		return r < 0 ? r : PVR_ERR_RESOLVE;
	}
	*out = (void *)f;
	return PVR_OK;
}

int pvr_safe_mode(void)
{
	SceIoStat st;
	if (ksceIoGetstat(PVR_DISABLE, &st) >= 0 || ksceIoGetstat(PVR_DIR_UR0 "/disable", &st) >= 0)
		g_safe = 1;
	return g_safe;
}

/* ---- SceVitaRemote syscalls ---- */

int pvrPing(void)
{
	return PVR_MAGIC;
}

int pvrStatus(void)
{
	if (g_safe)
		return PVR_ST_SAFE;
	input_tick();
	return screen_status() | input_status();
}

int pvrLogWrite(const char *line, int len)
{
	char k[PVR_LOG_LINE];
	if (!line || len <= 0)
		return PVR_ERR_ARG;
	if (len > (int)sizeof(k))
		len = sizeof(k);
	if (ksceKernelMemcpyUserToKernel(k, line, (SceSize)len) < 0)
		return PVR_ERR_COPY;
	return klog_raw('U', k, len);     /* 1 = ring 3/4 full, please pvrLogFlush */
}

int pvrLogRead(char *out, int cap, int nlines)
{
	return klog_read_user(out, cap, nlines);
}

int pvrLogFlush(void)
{
	if (!g_safe)
		input_tick();
	klog_flush();
	return PVR_OK;
}

int pvrFbInfo(int index, PvrFbInfo *out)
{
	if (g_safe)
		return PVR_ERR_SAFE;
	input_tick();
	return screen_fbinfo(index, out);
}

int pvrShotBand(int index, int y0, int nrows, void *out)
{
	if (g_safe)
		return PVR_ERR_SAFE;
	input_tick();
	return screen_band(index, y0, nrows, out);
}

int pvrButtons(unsigned int buttons, int hold_ms)
{
	if (g_safe)
		return PVR_ERR_SAFE;
	input_tick();
	return input_buttons(buttons, hold_ms);
}

int pvrTouch(int x, int y, int hold_ms)
{
	if (g_safe)
		return PVR_ERR_SAFE;
	input_tick();
	return input_touch(x, y, hold_ms);
}

int pvrTouchMulti(const uint32_t *xy, int n, int rear, int hold_ms)
{
	uint32_t k[PVR_TOUCH_MAX];
	if (g_safe)
		return PVR_ERR_SAFE;
	if (n < 0 || n > PVR_TOUCH_MAX)
		return PVR_ERR_ARG;
	input_tick();
	if (n && (!xy || ksceKernelMemcpyUserToKernel(k, xy, (SceSize)n * sizeof(k[0])) < 0))
		return PVR_ERR_COPY;
	return input_touch_multi(k, n, rear, hold_ms);
}

int pvrStick(unsigned int packed, int hold_ms)
{
	if (g_safe)
		return PVR_ERR_SAFE;
	input_tick();
	return input_stick(packed, hold_ms);
}

int pvrThreads(int pid, PvrThread *out, int max, int *total)
{
	if (g_safe)
		return PVR_ERR_SAFE;
	input_tick();
	return threads_list(pid, out, max, total);
}

int pvrFwInfo(uint32_t *out)
{
	if (g_safe)
		return PVR_ERR_SAFE;
	return procinfo_fw(out);
}

int pvrModules(int pid, PvrModule *out, int max, int *total)
{
	if (g_safe)
		return PVR_ERR_SAFE;
	input_tick();
	return procinfo_modules(pid, out, max, total);
}

/* ---- lifecycle ---- */

int module_start(SceSize argc, const void *args)
{
	(void)argc; (void)args;
	klog_init();
	bootlog_trim();
	bootlog("kernel " PVR_VERSION ": module_start");
	g_safe = 0;
	if (pvr_safe_mode()) {
		bootlog("kernel: SAFE MODE (disable file present) - nothing armed");
		klog_flush();
		return SCE_KERNEL_START_SUCCESS;
	}
	screen_init();
	bootlog("kernel: screen ready");
	input_init();
	threads_init();
	procinfo_init();
	bootlog("kernel: input ready (no hooks yet) - start complete");
	klog_flush();                       /* best-effort; ux0 may not be up yet */
	return SCE_KERNEL_START_SUCCESS;
}

int module_stop(SceSize argc, const void *args)
{
	(void)argc; (void)args;
	klog("kernel: module_stop");
	g_safe = 1;
	input_fini();
	threads_fini();
	procinfo_fini();
	screen_fini();
	klog_fini();
	return SCE_KERNEL_STOP_SUCCESS;
}
