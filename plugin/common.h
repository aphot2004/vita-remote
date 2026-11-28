/* common.h - shared between plusvita_remote_kernel.skprx and plusvita_remote.suprx.
 *
 * The kernel module exports the "SceVitaRemote" syscall library (kernel.yml).
 * Every pointer argument is a USER pointer; the kernel copies through
 * ksceKernelCopy{From,To}User[Proc], which fail with an error on a bad address
 * instead of faulting. Syscalls take at most 4 arguments (all in registers). */
#ifndef PVR_COMMON_H
#define PVR_COMMON_H

#include <stdint.h>

#define PVR_VERSION     "2.0"
#define PVR_MAGIC       0x50565232   /* pvrPing() result: 'PVR2' */

#define PVR_DIR         "ux0:data/pvremote"
#define PVR_DIR_UR0     "ur0:data/pvremote"
#define PVR_ENABLED     PVR_DIR "/enabled"     /* must exist, or the user module stays idle */
#define PVR_DISABLE     PVR_DIR "/disable"     /* safe mode: both modules do nothing        */
#define PVR_ENABLED_UR0 PVR_DIR_UR0 "/enabled" /* mirror of PVR_ENABLED for the overlay (ur0 is up at kernel load) */
#define PVR_TOKEN       PVR_DIR "/token.txt"
#define PVR_POPUP_FLAG  PVR_DIR "/popup.on"    /* opt-in: install progress notification   */
#define PVR_HEAD_TPL    PVR_DIR "/head.bin"    /* head.bin template for VPKs without one   */
#define PVR_BOOTLOG     "/boot.log"
#define PVR_KLOG        "/kernel.log"

#define PVR_PORT        5555

/* Screenshot geometry: always 480x272 RGB888, streamed in bands of rows. */
#define PVR_SHOT_W      480
#define PVR_SHOT_H      272
#define PVR_SHOT_BAND   16                       /* rows per pvrShotBand call */
#define PVR_BAND_BYTES  (PVR_SHOT_W * 3 * PVR_SHOT_BAND)

#define PVR_HOLD_MAX_MS 5000
#define PVR_TOUCH_MAX   6                        /* front multi-touch points (Vita max) */
#define PVR_REAR_MAX    4                        /* rear touch points (Vita max)        */
#define PVR_LOG_LINE    200                      /* max bytes per pvrLogWrite  */
#define PVR_LOG_READ    16384                    /* max bytes per pvrLogRead   */

/* Error codes (negative, distinct from Sony's 0x80xxxxxx space). */
#define PVR_OK            0
#define PVR_ERR_ARG       (-0x7E000001)
#define PVR_ERR_SAFE      (-0x7E000002)  /* safe mode (disable file present) */
#define PVR_ERR_RESOLVE   (-0x7E000003)  /* a firmware export could not be found */
#define PVR_ERR_FORMAT    (-0x7E000004)  /* unsupported/implausible framebuffer  */
#define PVR_ERR_NOFB      (-0x7E000005)  /* no framebuffer configured            */
#define PVR_ERR_COPY      (-0x7E000006)  /* user/process memory copy failed      */
#define PVR_ERR_BUSY      (-0x7E000007)
#define PVR_ERR_HOOK      (-0x7E000008)

/* pvrStatus() bits */
#define PVR_ST_SAFE       0x01
#define PVR_ST_TOUCH_HOOK 0x02
#define PVR_ST_CTRL_FN    0x04
#define PVR_ST_DISP_FN    0x08
#define PVR_ST_COPY_FN    0x10
#define PVR_ST_ANALOG_FN  0x20

typedef struct PvrFbInfo {
	int32_t  pid;          /* owner process of the framebuffer          */
	uint32_t base;         /* user VA inside that process               */
	uint32_t pitch;        /* pixels                                    */
	uint32_t pixelformat;
	uint32_t width;
	uint32_t height;
	uint32_t vblankcount;
	char     titleid[16];  /* owner's title id ("" if unknown)          */
} PvrFbInfo;

#define PVR_THREADS_MAX 64                       /* max entries per pvrThreads call */

/* One thread of a user process (from ksceKernelGetThreadInfo). 80 bytes. */
typedef struct PvrThread {
	int32_t  uid;
	uint32_t status;       /* SCE_THREAD_* bits                         */
	int32_t  prio;         /* current priority                          */
	int32_t  init_prio;
	uint32_t affinity;     /* current CPU affinity mask                 */
	int32_t  cpu;          /* last executed CPU id                      */
	uint32_t stack;        /* stack base VA in the owner process        */
	int32_t  stack_size;
	uint32_t wait_type;
	uint32_t preempt;      /* interrupt + thread preemptions            */
	uint64_t run_us;       /* total run time (SceKernelSysClock)        */
	char     name[32];
} PvrThread;

#define PVR_MODULES_MAX 64                       /* max entries per pvrModules call */

/* One loaded module of a user process (from ksceKernelGetModuleInfo). 84 bytes. No path (privacy). */
typedef struct PvrModule {
	int32_t  uid;
	uint32_t nseg;         /* valid entries of seg[] (0-4)              */
	struct { uint32_t base, size, perms; } seg[4];   /* seg 0 = text, 1 = data (usually) */
	char     name[28];
} PvrModule;

/* ---- SceVitaRemote syscalls (implemented in kernel/main.c) ---- */
int pvrPing(void);
int pvrStatus(void);
/* Returns 0, or 1 when the ring is 3/4 unflushed (call pvrLogFlush), or <0. */
int pvrLogWrite(const char *line, int len);
int pvrLogRead(char *out, int cap, int nlines);
int pvrLogFlush(void);
int pvrFbInfo(int index, PvrFbInfo *out);
/* Writes nrows*PVR_SHOT_W*3 bytes of RGB888 for output rows [y0, y0+nrows). */
int pvrShotBand(int index, int y0, int nrows, void *out);
int pvrButtons(unsigned int buttons, int hold_ms);
/* x,y in 960x544 screen space; hold_ms 1..PVR_HOLD_MAX_MS, 0 = release now. */
int pvrTouch(int x, int y, int hold_ms);
/* Multi-touch: xy[i] = x | y<<16 in screen space (x 0-959; y 0-543 front, 0-443 rear), n points
 * (front <=6, rear <=4); rear=1 -> back panel. hold_ms 0 or n 0 = release that panel. */
int pvrTouchMulti(const uint32_t *xy, int n, int rear, int hold_ms);
/* packed = lx | ly<<8 | rx<<16 | ry<<24 (0-255, 128 = centered); hold_ms 0 = release. */
int pvrStick(unsigned int packed, int hold_ms);
/* Threads of user process pid (>0, not the kernel). Writes up to max (1..PVR_THREADS_MAX)
 * entries to out, the process's thread count to *total (may be NULL). Returns entries written. */
int pvrThreads(int pid, PvrThread *out, int max, int *total);
/* Real firmware words from the kernel boot parameters (SceKblParam; HENkaku's version spoof hooks
 * ksceKernelGetSystemSwVersion but not these): out[0] = current, out[1] = factory. 0 or <0. */
int pvrFwInfo(uint32_t *out);
/* Loaded modules of user process pid (>0, not the kernel). Writes up to max (1..PVR_MODULES_MAX)
 * entries to out, the process's module count to *total (may be NULL). Returns entries written. */
int pvrModules(int pid, PvrModule *out, int max, int *total);

#endif
