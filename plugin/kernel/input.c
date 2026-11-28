/* input.c - device-wide button and front-touch injection.
 *
 * Buttons: no hooks. ksceCtrlSetButtonEmulation is SceCtrl's own emulation
 * facility (used by controller plugins); it ORs buttons into every process's
 * reads and is documented to expire after `uiMake` samples. That expiry is
 * not verified on hardware, so the kernel also keeps its own deadline and
 * clears the emulation on the next syscall after it passes (input_tick), and
 * the user module sends an explicit release after each hold.
 *
 * Touch: SceTouch has no documented emulation API in vita-headers, so the two
 * syscall entry points sceTouchPeek / sceTouchRead (SceTouch user library,
 * implemented in the SceTouch kernel module) are hooked. The hooks are only
 * installed on the first `touch` request, always call the original first,
 * never allocate, never log, never block, and only write through
 * ksceKernelMemcpyKernelToUser (fails safely on a bad pointer). Injection ends
 * at a deadline checked on every call. */
#include <psp2kern/kernel/threadmgr.h>
#include <psp2kern/kernel/sysmem.h>
#include <psp2kern/kernel/sysclib.h>
#include <psp2kern/ctrl.h>
#include <taihen.h>
#include "../common.h"
#include "klog.h"
#include "kmod.h"

/* NIDs: vita-headers db/360 (SceCtrl.yml, SceTouch.yml). */
#define NID_LIB_CTRL_DRV     0x7823A5D1  /* SceCtrlForDriver            */
#define NID_SET_BTN_EMU      0x1E750326  /* ksceCtrlSetButtonEmulation  */
#define NID_LIB_TOUCH_USER   0x3E4F4A81  /* SceTouch (syscall library)  */
#define NID_TOUCH_PEEK       0xFF082DF0  /* sceTouchPeek                */
#define NID_TOUCH_READ       0x169A1D58  /* sceTouchRead                */

#define EMU_PORT  0
#define EMU_SLOT  3            /* slots 0-3 are ORed; 3 is the least likely to clash */
#define NID_SET_ANALOG_EMU 0x06577FE8  /* ksceCtrlSetAnalogEmulation */
#define SAMPLE_HZ 60           /* default SceCtrl sampling rate */

static int (*p_set_analog_emu)(unsigned int port, unsigned char slot,
                               unsigned char ulx, unsigned char uly, unsigned char urx, unsigned char ury,
                               unsigned char klx, unsigned char kly, unsigned char krx, unsigned char kry,
                               unsigned int make);
static int (*p_set_btn_emu)(unsigned int port, unsigned char slot, unsigned int ubtn,
                            unsigned int kbtn, unsigned int make);

/* ---- touch hooks ---- */
static SceUID          g_hk_peek = -1, g_hk_read = -1;
static tai_hook_ref_t  g_ref_peek, g_ref_read;
static SceUID          g_mtx = -1;

/* Deadlines are single 32-bit words (low 32 bits of the microsecond clock;
 * 0 = off), so every read and write is atomic. Holds are <= 5 s, far below
 * the 2^31 us wrap window. Hooks only READ them: expiry can never clobber a
 * newly armed injection. */
typedef struct {
	volatile uint32_t until;             /* deadline, 0 = off                  */
	uint32_t n;                          /* points (<= max for the panel)      */
	uint32_t xy[PVR_TOUCH_MAX];          /* x | y << 16, panel coordinates     */
} TouchState;
static TouchState g_ts[2];               /* [0] front, [1] rear                */
static volatile uint32_t g_a_until;      /* analog stick deadline, 0 = off     */
static volatile uint32_t g_b_until;      /* button deadline, 0 = off (g_mtx)   */

static inline uint32_t now32(void)
{
	return (uint32_t)ksceKernelGetSystemTimeWide();
}

static inline int expired(uint32_t until)
{
	return (int32_t)(now32() - until) >= 0;
}

static inline uint32_t deadline(int ms)
{
	uint32_t d = now32() + (uint32_t)ms * 1000u;
	return d ? d : 1;
}

/* Layout of SceTouchData: u64 timeStamp, u32 status, u32 reportNum (+12),
 * SceTouchReport report[8] (+16, 16 bytes each). Total 144 bytes. */
#define TD_SIZE        144u
#define TD_REPORTNUM   12u
#define TD_MAX_BUFS    64u

static void touch_patch(int ret, uint32_t port, void *data, uint32_t nbufs)
{
	if (ret <= 0 || port > 1 || !data)
		return;
	TouchState *ts = &g_ts[port];
	uint32_t until = ts->until;
	if (!until || expired(until))
		return;
	__asm__ volatile("dmb" ::: "memory");   /* n/xy were written before until */
	uint32_t cnt = ts->n;
	if (cnt > PVR_TOUCH_MAX)
		return;
	struct {                            /* reportNum + report[0..cnt) (SceTouchReport) */
		uint32_t num;
		struct {
			uint8_t  id, force;
			int16_t  x, y;
			uint8_t  reserved[8];
			uint16_t info;
		} __attribute__((packed)) r[PVR_TOUCH_MAX];
	} __attribute__((packed)) patch;
	_Static_assert(sizeof(patch) == 4 + 16 * PVR_TOUCH_MAX, "reportNum + SceTouchReport[]");
	_Static_assert(sizeof(patch) <= TD_SIZE - TD_REPORTNUM, "fits SceTouchData");
	memset(&patch, 0, sizeof(patch));
	patch.num = cnt;
	for (uint32_t k = 0; k < cnt; k++) {
		uint32_t xy = ts->xy[k];
		patch.r[k].id = (uint8_t)(k + 1);
		patch.r[k].force = 128;
		patch.r[k].x = (int16_t)(xy & 0xFFFF);
		patch.r[k].y = (int16_t)(xy >> 16);
	}
	uint32_t n = (uint32_t)ret;
	if (n > nbufs)
		n = nbufs;
	if (n > TD_MAX_BUFS)
		n = TD_MAX_BUFS;
	for (uint32_t i = 0; i < n; i++) {
		char *dst = (char *)data + i * TD_SIZE + TD_REPORTNUM;
		if (ksceKernelMemcpyKernelToUser(dst, &patch, sizeof(patch)) < 0)
			break;
	}
}

static int hook_peek(uint32_t port, void *data, uint32_t nbufs)
{
	int ret = TAI_CONTINUE(int, g_ref_peek, port, data, nbufs);
	touch_patch(ret, port, data, nbufs);
	return ret;
}

static int hook_read(uint32_t port, void *data, uint32_t nbufs)
{
	int ret = TAI_CONTINUE(int, g_ref_read, port, data, nbufs);
	touch_patch(ret, port, data, nbufs);
	return ret;
}

static void unhook_touch(void)
{
	g_ts[0].until = 0;
	g_ts[1].until = 0;
	if (g_hk_peek >= 0) {
		taiHookReleaseForKernel(g_hk_peek, g_ref_peek);
		g_hk_peek = -1;
	}
	if (g_hk_read >= 0) {
		taiHookReleaseForKernel(g_hk_read, g_ref_read);
		g_hk_read = -1;
	}
}

static int hook_touch_locked(void)
{
	if (g_hk_peek >= 0 && g_hk_read >= 0)
		return PVR_OK;
	if (pvr_safe_mode())
		return PVR_ERR_SAFE;
	g_hk_peek = taiHookFunctionExportForKernel(KERNEL_PID, &g_ref_peek, "SceTouch",
	                                           NID_LIB_TOUCH_USER, NID_TOUCH_PEEK, hook_peek);
	g_hk_read = taiHookFunctionExportForKernel(KERNEL_PID, &g_ref_read, "SceTouch",
	                                           NID_LIB_TOUCH_USER, NID_TOUCH_READ, hook_read);
	klog("touch hooks: peek=0x%08x read=0x%08x", (unsigned)g_hk_peek, (unsigned)g_hk_read);
	if (g_hk_peek < 0 || g_hk_read < 0) {
		unhook_touch();                 /* all or nothing */
		return PVR_ERR_HOOK;
	}
	return PVR_OK;
}

void input_init(void)
{
	g_mtx = ksceKernelCreateMutex("PvrInput", 0, 0, NULL);
	pvr_resolve("SceCtrl", NID_LIB_CTRL_DRV, NID_SET_BTN_EMU, (void **)&p_set_btn_emu);
	pvr_resolve("SceCtrl", NID_LIB_CTRL_DRV, NID_SET_ANALOG_EMU, (void **)&p_set_analog_emu);
	klog("input: ctrl emulation %s; touch hooks deferred to first use",
	     p_set_btn_emu ? "ok" : "MISSING");
}

static int set_stick_locked(uint32_t packed, int hold_ms)
{
	uint8_t v[4] = { packed, packed >> 8, packed >> 16, packed >> 24 };
	unsigned int samples = (unsigned int)hold_ms * SAMPLE_HZ / 1000u + 1u;
	if (!hold_ms || packed == 0x80808080u) {
		v[0] = v[1] = v[2] = v[3] = 0x80;     /* centered, 1 sample */
		samples = 1;
		g_a_until = 0;
	} else {
		g_a_until = deadline(hold_ms);
	}
	return p_set_analog_emu(EMU_PORT, EMU_SLOT, v[0], v[1], v[2], v[3], v[0], v[1], v[2], v[3], samples);
}

void input_fini(void)
{
	g_b_until = 0;
	g_a_until = 0;
	if (p_set_btn_emu)
		p_set_btn_emu(EMU_PORT, EMU_SLOT, 0, 0, 1);
	if (p_set_analog_emu)
		set_stick_locked(0x80808080u, 0);
	unhook_touch();
	if (g_mtx >= 0) {
		ksceKernelDeleteMutex(g_mtx);
		g_mtx = -1;
	}
}

int input_status(void)
{
	return (p_set_btn_emu ? PVR_ST_CTRL_FN : 0) | (p_set_analog_emu ? PVR_ST_ANALOG_FN : 0) |
	       ((g_hk_peek >= 0 && g_hk_read >= 0) ? PVR_ST_TOUCH_HOOK : 0);
}

static int set_buttons_locked(unsigned int buttons, int hold_ms)
{
	unsigned int samples = (unsigned int)hold_ms * SAMPLE_HZ / 1000u + 1u;  /* >= 1 */
	if (!buttons || !hold_ms) {
		buttons = 0;
		samples = 1;
	}
	g_b_until = buttons ? deadline(hold_ms) : 0;
	/* The PS button is a kernel-only button: user processes cannot receive it. */
	return p_set_btn_emu(EMU_PORT, EMU_SLOT, buttons & 0xFFFFu, buttons, samples);
}

/* Called at the start of every feature syscall: if a button hold has passed
 * its deadline, clear the emulation ourselves instead of trusting uiMake. */
void input_tick(void)
{
	uint32_t until = g_b_until, au = g_a_until;
	int b_due = until && expired(until) && p_set_btn_emu;
	int a_due = au && expired(au) && p_set_analog_emu;
	if (!(b_due || a_due) || g_mtx < 0)
		return;
	unsigned int to = 100 * 1000;
	if (ksceKernelLockMutex(g_mtx, 1, &to) < 0)
		return;
	until = g_b_until;                   /* re-check under the lock */
	if (b_due && until && expired(until))
		set_buttons_locked(0, 0);
	au = g_a_until;
	if (a_due && au && expired(au))
		set_stick_locked(0x80808080u, 0);
	ksceKernelUnlockMutex(g_mtx, 1);
}

int input_buttons(unsigned int buttons, int hold_ms)
{
	if (hold_ms < 0 || hold_ms > PVR_HOLD_MAX_MS)
		return PVR_ERR_ARG;
	buttons &= 0x0001FFFFu;              /* digital buttons + PS (0x10000) only */
	if (!p_set_btn_emu)
		return PVR_ERR_RESOLVE;          /* resolved once in input_init */
	if (g_mtx < 0)
		return PVR_ERR_BUSY;
	unsigned int to = 1000 * 1000;
	if (ksceKernelLockMutex(g_mtx, 1, &to) < 0)
		return PVR_ERR_BUSY;
	int r = set_buttons_locked(buttons, hold_ms);
	ksceKernelUnlockMutex(g_mtx, 1);
	return r;
}

/* Multi-point touch on the front (rear=0, <=6 points, 960x544) or rear
 * (rear=1, <=4 points, 960x444 -> 1920x890 panel) surface. n==0 or hold_ms==0
 * releases that surface. */
int input_touch_multi(const uint32_t *xy, int n, int rear, int hold_ms)
{
	int maxn = rear ? PVR_REAR_MAX : PVR_TOUCH_MAX, maxy = rear ? 444 : 544;
	if (hold_ms < 0 || hold_ms > PVR_HOLD_MAX_MS || n < 0 || n > maxn || (unsigned)rear > 1)
		return PVR_ERR_ARG;
	for (int i = 0; i < n; i++)
		if ((xy[i] & 0xFFFF) >= 960 || (xy[i] >> 16) >= (unsigned)maxy)
			return PVR_ERR_ARG;
	if (g_mtx < 0)
		return PVR_ERR_BUSY;
	TouchState *ts = &g_ts[rear];
	if (hold_ms == 0 || n == 0) {
		ts->until = 0;
		return PVR_OK;
	}
	unsigned int to = 1000 * 1000;
	if (ksceKernelLockMutex(g_mtx, 1, &to) < 0)
		return PVR_ERR_BUSY;
	int r = hook_touch_locked();
	if (r == PVR_OK) {
		ts->until = 0;                    /* hooks ignore n/xy meanwhile */
		__asm__ volatile("dmb" ::: "memory");
		ts->n = (uint32_t)n;
		for (int i = 0; i < n; i++)       /* panels are 2x the screen space */
			ts->xy[i] = ((xy[i] & 0xFFFF) * 2) | ((xy[i] >> 16) * 2 << 16);
		__asm__ volatile("dmb" ::: "memory");
		ts->until = deadline(hold_ms);
	}
	ksceKernelUnlockMutex(g_mtx, 1);
	return r;
}

int input_touch(int x, int y, int hold_ms)
{
	if (x < 0 || x >= 960 || y < 0 || y >= 544)
		return PVR_ERR_ARG;
	uint32_t xy = (uint32_t)x | ((uint32_t)y << 16);
	return input_touch_multi(&xy, 1, 0, hold_ms);
}

/* packed = lx | ly<<8 | rx<<16 | ry<<24, 0x80 = centered. hold_ms 0 = release. */
int input_stick(uint32_t packed, int hold_ms)
{
	if (hold_ms < 0 || hold_ms > PVR_HOLD_MAX_MS)
		return PVR_ERR_ARG;
	if (!p_set_analog_emu)
		return PVR_ERR_RESOLVE;
	if (g_mtx < 0)
		return PVR_ERR_BUSY;
	unsigned int to = 1000 * 1000;
	if (ksceKernelLockMutex(g_mtx, 1, &to) < 0)
		return PVR_ERR_BUSY;
	int r = set_stick_locked(packed, hold_ms);
	ksceKernelUnlockMutex(g_mtx, 1);
	return r;
}
