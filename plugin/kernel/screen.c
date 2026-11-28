/* screen.c - device-wide screenshot of whatever owns the main display.
 *
 * No hooks. ksceDisplayGetProcFrameBufInternal(-1, head 0, index) returns the
 * framebuffer currently configured on the LCD together with its owner pid.
 * The pixels are read with ksceKernelCopyFromUserProc(owner pid, ...), which
 * walks the owner's page tables and returns an error for an unmapped address
 * instead of faulting. Nothing is mapped, nothing is written to the owner.
 *
 * All three firmware functions are resolved at runtime (module_get_export_func)
 * so a missing NID disables screenshots instead of failing the module load.
 * Only A8B8G8R8 and A2B10G10R10 (the two SceDisplayPixelFormat values) are
 * converted; anything else returns PVR_ERR_FORMAT. */
#include <psp2kern/kernel/threadmgr.h>
#include <psp2kern/kernel/sysmem.h>
#include <psp2kern/kernel/sysclib.h>
#include <psp2kern/display.h>
#include <taihen.h>
#include "../common.h"
#include "klog.h"
#include "kmod.h"

/* NIDs: vita-headers db/360 (SceDisplay.yml, SceSysmem.yml). */
#define NID_LIB_DISPLAY_DRV   0x9FED47AC  /* SceDisplayForDriver           */
#define NID_GET_PROC_FB       0x3BC165EF  /* ksceDisplayGetProcFrameBufInternal */
#define NID_LIB_SYSMEM_DRV    0x6F25E18A  /* SceSysmemForDriver            */
#define NID_COPY_FROM_PROC    0x605275F8  /* ksceKernelCopyFromUserProc    */
#define NID_LIB_SYSROOT_KRN   0x3691DA45  /* SceSysrootForKernel (db/360; a ForKernel
                                             NID may differ on 3.63+: fails closed) */
#define NID_GET_TITLEID       0xEC3124A3  /* ksceKernelSysrootGetProcessTitleId */
#define PID_KERNEL            0x10005

#define FMT_ABGR8888   0x00000000u
#define FMT_ABGR2101010 0x60800000u
#define MAX_W 1920
#define MAX_H 1088
#define MAX_PITCH 4096

static int (*p_get_fb)(SceUID pid, int head, int index, SceDisplayFrameBufInfo *info);
static int (*p_copy_proc)(SceUID pid, void *dst, const void *src, SceSize len);
static int (*p_titleid)(SceUID pid, char *titleid, SceSize len);

static SceUID   g_mtx = -1;
static uint32_t g_row[MAX_W];            /* one source row       */
static uint8_t  g_band[PVR_BAND_BYTES];  /* one output band      */

/* Resolved exactly once, in screen_init (thread context). The shot path never
 * resolves or logs: a missing export is just a NULL pointer -> error code. */
void screen_init(void)
{
	g_mtx = ksceKernelCreateMutex("PvrShot", 0, 0, NULL);
	pvr_resolve("SceDisplay", NID_LIB_DISPLAY_DRV, NID_GET_PROC_FB, (void **)&p_get_fb);
	pvr_resolve("SceSysmem", NID_LIB_SYSMEM_DRV, NID_COPY_FROM_PROC, (void **)&p_copy_proc);
	pvr_resolve("SceSysmem", NID_LIB_SYSROOT_KRN, NID_GET_TITLEID, (void **)&p_titleid);
	klog("screen: getfb=%s copyproc=%s titleid=%s",
	     p_get_fb ? "ok" : "MISSING", p_copy_proc ? "ok" : "MISSING", p_titleid ? "ok" : "MISSING");
}

void screen_fini(void)
{
	if (g_mtx >= 0) {
		ksceKernelDeleteMutex(g_mtx);
		g_mtx = -1;
	}
}

int screen_status(void)
{
	return (p_get_fb ? PVR_ST_DISP_FN : 0) | (p_copy_proc ? PVR_ST_COPY_FN : 0);
}

/* Fetch and sanity-check the current framebuffer of (head 0, index). */
static int get_fb(int index, SceDisplayFrameBufInfo *info)
{
	if (index != 0 && index != 1)
		return PVR_ERR_ARG;
	if (!p_get_fb)
		return PVR_ERR_RESOLVE;
	memset(info, 0, sizeof(*info));
	info->size = sizeof(*info);
	info->framebuf.size = sizeof(info->framebuf);
	int r = p_get_fb(-1, 0, index, info);
	if (r < 0)
		return r;
	/* No owner, a kernel-owned buffer, or no backing memory: not ours to read. */
	if (info->pid <= 0 || info->pid == PID_KERNEL || !info->paddr || !info->framebuf.base)
		return PVR_ERR_NOFB;
	return PVR_OK;
}

static int fb_plausible(const SceDisplayFrameBuf *fb)
{
	uint32_t base = (uint32_t)fb->base;
	if (fb->pixelformat != FMT_ABGR8888 && fb->pixelformat != FMT_ABGR2101010)
		return 0;
	if (fb->width == 0 || fb->width > MAX_W || fb->height == 0 || fb->height > MAX_H)
		return 0;
	if (fb->pitch < fb->width || fb->pitch > MAX_PITCH)
		return 0;
	if (base & 3)
		return 0;
	uint32_t span = fb->pitch * fb->height * 4u;   /* <= 4096*1088*4, no overflow */
	if (base + span < base)                         /* wraps the address space    */
		return 0;
	return 1;
}

int screen_fbinfo(int index, PvrFbInfo *uout)
{
	if (!uout)
		return PVR_ERR_ARG;
	SceDisplayFrameBufInfo info;
	int r = get_fb(index, &info);
	if (r < 0)
		return r;
	PvrFbInfo k;
	memset(&k, 0, sizeof(k));
	k.pid = info.pid;
	k.base = (uint32_t)info.framebuf.base;
	k.pitch = info.framebuf.pitch;
	k.pixelformat = info.framebuf.pixelformat;
	k.width = info.framebuf.width;
	k.height = info.framebuf.height;
	k.vblankcount = info.vblankcount;
	if (p_titleid && p_titleid(info.pid, k.titleid, sizeof(k.titleid)) < 0)
		k.titleid[0] = 0;
	k.titleid[sizeof(k.titleid) - 1] = 0;
	if (ksceKernelMemcpyKernelToUser(uout, &k, sizeof(k)) < 0)
		return PVR_ERR_COPY;
	return PVR_OK;
}

static inline void px_to_rgb(uint32_t px, uint32_t fmt, uint8_t *o)
{
	if (fmt == FMT_ABGR8888) {          /* memory bytes R,G,B,A */
		o[0] = (uint8_t)px;
		o[1] = (uint8_t)(px >> 8);
		o[2] = (uint8_t)(px >> 16);
	} else {                            /* R bits 0-9, G 10-19, B 20-29 */
		o[0] = (uint8_t)((px >> 2) & 0xFF);
		o[1] = (uint8_t)((px >> 12) & 0xFF);
		o[2] = (uint8_t)((px >> 22) & 0xFF);
	}
}

int screen_band(int index, int y0, int nrows, void *uout)
{
	if (!uout || y0 < 0 || y0 >= PVR_SHOT_H || nrows <= 0 || nrows > PVR_SHOT_BAND ||
	    y0 + nrows > PVR_SHOT_H)
		return PVR_ERR_ARG;
	if (g_mtx < 0)
		return PVR_ERR_BUSY;
	SceDisplayFrameBufInfo info;
	int r = get_fb(index, &info);
	if (r < 0)
		return r;
	if (!p_copy_proc)
		return PVR_ERR_RESOLVE;
	const SceDisplayFrameBuf *fb = &info.framebuf;
	if (!fb_plausible(fb))
		return PVR_ERR_FORMAT;

	uint32_t w = fb->width, h = fb->height, fmt = fb->pixelformat;
	uintptr_t base = (uintptr_t)fb->base;
	unsigned int to = 2 * 1000 * 1000;
	if (ksceKernelLockMutex(g_mtx, 1, &to) < 0)
		return PVR_ERR_BUSY;
	r = PVR_OK;
	for (int i = 0; i < nrows && r == PVR_OK; i++) {
		uint32_t sy = (uint32_t)(y0 + i) * h / PVR_SHOT_H;
		const void *src = (const void *)(base + (uintptr_t)sy * fb->pitch * 4u);
		if (p_copy_proc(info.pid, g_row, src, w * 4u) < 0) {
			r = PVR_ERR_COPY;
			break;
		}
		uint8_t *o = &g_band[i * PVR_SHOT_W * 3];
		for (uint32_t x = 0; x < PVR_SHOT_W; x++)
			px_to_rgb(g_row[x * w / PVR_SHOT_W], fmt, &o[x * 3]);
	}
	if (r == PVR_OK &&
	    ksceKernelMemcpyKernelToUser(uout, g_band, (SceSize)nrows * PVR_SHOT_W * 3) < 0)
		r = PVR_ERR_COPY;
	ksceKernelUnlockMutex(g_mtx, 1);
	return r;
}
