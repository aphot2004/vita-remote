/* inputrec.c - `inputrec start|stop|status|dump [from]|clear`: records the physical controller (and
 * the first front-touch point) of a human using the Vita, for replay as a client macro.
 *  - user-level only: a low-priority thread polls sceCtrlPeekBufferPositive / sceTouchPeek at ~60 Hz.
 *    No hooks, no kernel code. Both are WEAK link-time syscall stubs, imp_ok()-checked at `start`
 *    (a runtime taiGetModuleExportFunc lookup cannot work: see ir_start);
 *    without the ctrl function `start` fails closed, without touch it records buttons/sticks only.
 *  - it runs inside SceShell, so it only sees what SceShell's process is given: while another app
 *    has the input focus SceCtrl reports SCE_CTRL_INTERCEPTED instead of the buttons (counted in
 *    `status` as intercepted=). Expect real data on the home screen/LiveArea/system UI only.
 *  - change-only store (inputrec_util.h), IR_MAX events in one memblock allocated on first `start`
 *    (kept for `dump` until `clear` or module_stop); auto-stop after IR_MAX_MS or when full.
 *    The hot loop does not allocate.
 * Ext-command convention: return text length, "err ..." = one line, -2 = not ours. */
#include <psp2/kernel/clib.h>
#include <psp2/kernel/processmgr.h>
#include <psp2/kernel/sysmem.h>
#include <psp2/kernel/threadmgr.h>
#include <psp2/ctrl.h>
#include <psp2/touch.h>
#include <taihen.h>
#include "user.h"
#include "perf_util.h"
#define IR_SNPRINTF sceClibSnprintf
#include "inputrec_util.h"

#define IR_MAX_MS   (10u * 60u * 1000u)
#define IR_PERIOD   16667u                /* us */
#define IR_BLOCK    0x50000u              /* >= IR_MAX * sizeof(IrEv), 4 KiB multiple */

static int (*g_peek)(int port, SceCtrlData *d, int n);
static int (*g_tpeek)(SceUInt32 port, SceTouchData *d, SceUInt32 n);
static SceUID g_mb = -1, g_th = -1;
static IrEv *g_ev;
static volatile uint32_t g_n, g_end, g_samples, g_icpt, g_errs;
static volatile int g_run, g_stop, g_full, g_auto;

static int ir_thread(SceSize args, void *argp)
{
	(void)args; (void)argp;
	SceCtrlData cd;
	SceTouchData td;
	IrEv e;
	uint64_t t0 = sceKernelGetProcessTimeWide();
	while (!g_stop) {
		uint32_t ms = (uint32_t)((sceKernelGetProcessTimeWide() - t0) / 1000u);
		if (ms >= IR_MAX_MS) {
			g_auto = 1;
			break;
		}
		sceClibMemset(&cd, 0, sizeof(cd));
		if (g_peek(0, &cd, 1) >= 0) {
			e.ms = ms;
			e.btn = cd.buttons;
			e.lx = cd.lx; e.ly = cd.ly; e.rx = cd.rx; e.ry = cd.ry;
			e.tx = e.ty = IR_NOTOUCH;
			if (g_tpeek) {
				sceClibMemset(&td, 0, sizeof(td));
				if (g_tpeek(SCE_TOUCH_PORT_FRONT, &td, 1) > 0 && td.reportNum > 0 &&
				    td.report[0].x >= 0 && td.report[0].x < 1920 && td.report[0].y >= 0 && td.report[0].y < 1088) {
					e.tx = (uint16_t)td.report[0].x;
					e.ty = (uint16_t)td.report[0].y;
				}
			}
			g_samples++;
			if (cd.buttons & SCE_CTRL_INTERCEPTED)
				g_icpt++;
			if (ir_add(g_ev, IR_MAX, &g_n, &e) < 0) {
				g_full = 1;
				break;
			}
		} else {
			g_errs++;
		}
		g_end = ms;
		sceKernelDelayThread(IR_PERIOD);
	}
	g_run = 0;
	return 0;
}

/* Wait for a finished/stopping thread and delete it. -> 0 gone, -1 still running (keep its memory). */
static int ir_join(SceUInt timeout_us)
{
	if (g_th < 0)
		return 0;
	SceUInt to = timeout_us;
	if (sceKernelWaitThreadEnd(g_th, NULL, &to) < 0)
		return -1;
	sceKernelDeleteThread(g_th);
	g_th = -1;
	return 0;
}

static int ir_start(char *out, int cap)
{
	if (g_run)
		return sceClibSnprintf(out, cap, "err inputrec already running (inputrec stop)");
	if (ir_join(200 * 1000) < 0)
		return sceClibSnprintf(out, cap, "err inputrec previous thread did not exit");
	/* SceCtrl/SceTouch are KERNEL modules exporting syscall libraries: they are not in SceShell's module
	 * list, so taiGetModuleExportFunc (looks in the caller's process) always fails for them (fw 3.65:
	 * "unresolved"). Weak link-time stubs (SceCtrl_stub_weak/SceTouch_stub_weak) are connected by the
	 * loader because the kernel modules exist since boot; imp_ok() checks that it happened. */
	if (!g_peek && imp_ok((const void *)sceCtrlPeekBufferPositive))
		g_peek = sceCtrlPeekBufferPositive;
	if (!g_tpeek && imp_ok((const void *)sceTouchPeek))
		g_tpeek = sceTouchPeek;
	if (!g_peek)
		return sceClibSnprintf(out, cap, "err inputrec: SceCtrl stub lib 0x%08x nid 0x%08x (sceCtrlPeekBufferPositive) "
		                       "not connected by the loader (stub=%p w0=0x%08x)", 0xD197E3C7u, 0xA9C3CED6u,
		                       (void *)sceCtrlPeekBufferPositive,
		                       (unsigned)*(const volatile uint32_t *)((uintptr_t)sceCtrlPeekBufferPositive & ~(uintptr_t)1));
	if (g_mb < 0) {
		g_mb = sceKernelAllocMemBlock("PvrInputRec", SCE_KERNEL_MEMBLOCK_TYPE_USER_RW, IR_BLOCK, NULL);
		void *base = NULL;
		if (g_mb < 0 || sceKernelGetMemBlockBase(g_mb, &base) < 0 || !base) {
			int r = g_mb;
			if (g_mb >= 0)
				sceKernelFreeMemBlock(g_mb);
			g_mb = -1;
			return sceClibSnprintf(out, cap, "err inputrec memblock 0x%08x", (unsigned)r);
		}
		g_ev = base;
	}
	g_n = g_end = g_samples = g_icpt = g_errs = 0;
	g_stop = g_full = g_auto = 0;
	g_run = 1;
	/* 0xA0: below SceShell UI work; it sleeps 16 ms between ~1 us polls. */
	g_th = sceKernelCreateThread("PvrInputRec", ir_thread, 0xA0, 0x2000, 0, 0, NULL);
	int r = g_th >= 0 ? sceKernelStartThread(g_th, 0, NULL) : g_th;
	if (r < 0) {
		if (g_th >= 0)
			sceKernelDeleteThread(g_th);
		g_th = -1;
		g_run = 0;
		return sceClibSnprintf(out, cap, "err inputrec thread 0x%08x", (unsigned)r);
	}
	return sceClibSnprintf(out, cap, "ok inputrec started max_events=%u max_s=%u touch=%s",
	                       IR_MAX, IR_MAX_MS / 1000u, g_tpeek ? "yes" : "no");
}

static const char *ir_state(void)
{
	return g_run ? "run" : g_mb >= 0 ? "stopped" : "idle";
}

static int ir_status(char *out, int cap, const char *tag)
{
	return sceClibSnprintf(out, cap, "%s state=%s events=%u dur_ms=%u samples=%u intercepted=%u read_errs=%u "
	                       "full=%d auto_stopped=%d touch=%s",
	                       tag, ir_state(), (unsigned)g_n, (unsigned)g_end, (unsigned)g_samples, (unsigned)g_icpt,
	                       (unsigned)g_errs, g_full, g_auto, g_tpeek ? "yes" : "no");
}

static int ir_dump(int ac, char **av, char *out, int cap)
{
	unsigned from = 0;
	if (ac > 3 || (ac == 3 && pu_parse_uint(av[2], 1000000, &from)))
		return sceClibSnprintf(out, cap, "err usage: inputrec dump [from]");
	if (g_mb < 0)
		return sceClibSnprintf(out, cap, "err inputrec: nothing recorded (inputrec start)");
	uint32_t n = g_n, next = 0;
	if (from > n)
		from = n;
	/* Header is rewritten with the real `next` once the body is formatted; 96 bytes reserved. */
	int body = ir_format(g_ev, n, from, out + 96, cap - 96, &next);
	char head[96];
	int h = sceClibSnprintf(head, sizeof(head), "inputrec_dump from=%u next=%u events=%u end_ms=%u state=%s\n",
	                        from, (unsigned)next, (unsigned)n, (unsigned)g_end, ir_state());
	sceClibMemmove(out + h, out + 96, body + 1);
	sceClibMemcpy(out, head, h);
	return h + body;
}

void inputrec_stop(void)
{
	g_stop = 1;
	if (ir_join(500 * 1000) == 0 && g_mb >= 0) {       /* never free memory a live thread writes */
		sceKernelFreeMemBlock(g_mb);
		g_mb = -1;
		g_ev = NULL;
	}
}

int inputrec_cmd(int ac, char **av, char *out, int cap)
{
	if (sceClibStrcmp(av[0], "inputrec"))
		return -2;
	const char *sub = ac > 1 ? av[1] : "status";
	if (!sceClibStrcmp(sub, "start") && ac == 2)
		return ir_start(out, cap);
	if (!sceClibStrcmp(sub, "stop") && ac == 2) {
		g_stop = 1;
		if (ir_join(200 * 1000) < 0)
			return sceClibSnprintf(out, cap, "err inputrec thread did not stop yet (retry)");
		return ir_status(out, cap, "ok inputrec stopped");
	}
	if (!sceClibStrcmp(sub, "status") && ac <= 2)
		return ir_status(out, cap, "inputrec");
	if (!sceClibStrcmp(sub, "dump"))
		return ir_dump(ac, av, out, cap);
	if (!sceClibStrcmp(sub, "clear") && ac == 2) {
		if (g_run)
			return sceClibSnprintf(out, cap, "err inputrec running (inputrec stop first)");
		inputrec_stop();
		return sceClibSnprintf(out, cap, g_mb < 0 ? "ok inputrec cleared" : "err inputrec thread still alive");
	}
	return sceClibSnprintf(out, cap, "err usage: inputrec start|stop|status|dump [from]|clear");
}
