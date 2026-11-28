/* procinfo.c - read-only process facts: real firmware words (pvrFwInfo) and the loaded
 * modules of one user process (pvrModules).
 *
 * Same rules as threads.c: no hooks, nothing written to any process, every firmware
 * function resolved at runtime (missing NID = that feature off, module still loads),
 * static buffers under a mutex, output only through ksceKernelMemcpyKernelToUser.
 *
 * Firmware: HENkaku hooks ksceKernelGetSystemSwVersion (SceModulemgrForDriver 0x5182E212)
 * to return the spoofed version, so that call cannot give the real one. The boot
 * parameters (SceKblParam, from the real bootloader) are not touched by the spoof: we read
 * current_fw_version / factory_fw_version from the pointer SceSysroot hands out.
 *
 * Modules: SceModulemgrForKernel NIDs CHANGED on 3.63+ (vita-headers db/360 vs db/363),
 * so both pairs are tried; a pair must resolve from the same library or the feature is off. */
#include <psp2kern/kernel/modulemgr.h>
#include <psp2kern/kernel/threadmgr.h>
#include <psp2kern/kernel/sysmem.h>
#include <psp2kern/kernel/sysclib.h>
#include "../common.h"
#include "klog.h"
#include "kmod.h"

#define NID_LIB_SYSROOT_KRN  0x3691DA45   /* SceSysrootForKernel (unchanged on 3.63+; HENkaku hooks it on 3.65) */
#define NID_GET_KBL_PARAM    0x9DB56D1F   /* ksceKernelSysrootGetKblParam */
#define NID_LIB_MODMGR_363   0x92C9FFC2   /* SceModulemgrForKernel, 3.63+ (db/363) */
#define NID_MODLIST_363      0xB72C75A4
#define NID_MODINFO_363      0xDAA90093
#define NID_LIB_MODMGR_360   0xC445FA63   /* SceModulemgrForKernel, 3.60 (db/360) */
#define NID_MODLIST_360      0x97CF7B4E
#define NID_MODINFO_360      0xD269F915
#define PID_KERNEL           0x10005
#define LIST_CAP             256          /* ids fetched; at most PVR_MODULES_MAX are described */

static void *(*p_kbl)(void);
static int (*p_mlist)(SceUID pid, int f1, int f2, SceUID *ids, SceSize *num);
static int (*p_minfo)(SceUID pid, SceUID modid, SceKernelModuleInfo *info);

static SceUID              g_mtx = -1;
static SceUID              g_ids[LIST_CAP];
static SceKernelModuleInfo g_mi;
static PvrModule           g_m;

static void resolve_pair(unsigned lib, unsigned nl, unsigned ni)
{
	void *l = NULL, *i = NULL;
	if (pvr_resolve("SceKernelModulemgr", lib, nl, &l) == PVR_OK &&
	    pvr_resolve("SceKernelModulemgr", lib, ni, &i) == PVR_OK) {
		p_mlist = l;
		p_minfo = i;
	}
}

void procinfo_init(void)
{
	g_mtx = ksceKernelCreateMutex("PvrProcInfo", 0, 0, NULL);
	pvr_resolve("SceSysmem", NID_LIB_SYSROOT_KRN, NID_GET_KBL_PARAM, (void **)&p_kbl);
	resolve_pair(NID_LIB_MODMGR_363, NID_MODLIST_363, NID_MODINFO_363);
	if (!p_mlist)
		resolve_pair(NID_LIB_MODMGR_360, NID_MODLIST_360, NID_MODINFO_360);
	klog("procinfo: kbl=%s modules=%s", p_kbl ? "ok" : "MISSING", p_mlist ? "ok" : "MISSING");
}

void procinfo_fini(void)
{
	if (g_mtx >= 0) {
		ksceKernelDeleteMutex(g_mtx);
		g_mtx = -1;
	}
}

int procinfo_fw(uint32_t *uout)
{
	if (!uout)
		return PVR_ERR_ARG;
	if (!p_kbl)
		return PVR_ERR_RESOLVE;
	const volatile uint32_t *k = p_kbl();
	if (!k)
		return PVR_ERR_RESOLVE;
	uint32_t hdr = k[0], v[2] = { k[1], k[2] };    /* u16 version, u16 size; current; factory */
	if ((hdr >> 16) != 0x100 && (hdr >> 16) != 0x200)
		return PVR_ERR_FORMAT;                      /* not the layout we know: say nothing */
	return ksceKernelMemcpyKernelToUser(uout, v, sizeof(v)) < 0 ? PVR_ERR_COPY : PVR_OK;
}

int procinfo_modules(int pid, PvrModule *uout, int max, int *utotal)
{
	if (pid <= 0 || pid == PID_KERNEL || !uout || max <= 0 || max > PVR_MODULES_MAX)
		return PVR_ERR_ARG;
	if (!p_mlist || !p_minfo)
		return PVR_ERR_RESOLVE;
	if (g_mtx < 0)
		return PVR_ERR_BUSY;
	unsigned int to = 2 * 1000 * 1000;
	if (ksceKernelLockMutex(g_mtx, 1, &to) < 0)
		return PVR_ERR_BUSY;
	SceSize num = LIST_CAP;
	int r = p_mlist(pid, 0xFF, 1, g_ids, &num);    /* taiHEN's flags; fails on a non-process uid */
	if (r >= 0) {
		int total = num > LIST_CAP ? LIST_CAP : (int)num, n = 0;   /* never trust a count past our buffer */
		r = PVR_OK;
		for (int i = 0; i < total && n < max; i++) {
			memset(&g_mi, 0, sizeof(g_mi));
			g_mi.size = sizeof(g_mi);
			if (p_minfo(pid, g_ids[i], &g_mi) < 0)
				continue;                           /* unloaded meanwhile */
			memset(&g_m, 0, sizeof(g_m));
			g_m.uid = g_ids[i];
			for (int s = 0; s < 4; s++) {
				if (!g_mi.segments[s].vaddr || !g_mi.segments[s].memsz)
					continue;
				g_m.seg[g_m.nseg].base = (uint32_t)(uintptr_t)g_mi.segments[s].vaddr;
				g_m.seg[g_m.nseg].size = g_mi.segments[s].memsz;
				g_m.seg[g_m.nseg].perms = g_mi.segments[s].perms;
				g_m.nseg++;
			}
			memcpy(g_m.name, g_mi.module_name, sizeof(g_m.name) - 1);   /* path never leaves the kernel */
			if (ksceKernelMemcpyKernelToUser(&uout[n], &g_m, sizeof(g_m)) < 0) {
				r = PVR_ERR_COPY;
				break;
			}
			n++;
		}
		memset(&g_mi, 0, sizeof(g_mi));
		if (r == PVR_OK && utotal && ksceKernelMemcpyKernelToUser(utotal, &total, sizeof(total)) < 0)
			r = PVR_ERR_COPY;
		if (r == PVR_OK)
			r = n;
	}
	ksceKernelUnlockMutex(g_mtx, 1);
	return r;
}
