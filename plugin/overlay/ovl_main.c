/* ovl_main.c - plusvita_remote_overlay.skprx: "REMOTE CONTROL ON" banner, top-left of the LCD,
 * over any app, while the remote plugin is enabled and its user module is alive.
 *
 * Precedent: PSVshell (Electry) / PSVshellPlus / LOLIcon hook SceDisplayForDriver 0x9FED47AC,
 * ksceDisplaySetFrameBufInternal 0x16466675 (head, index, pParam, sync) and draw into pParam->base
 * before TAI_CONTINUE, in the context of the process that sets the frame. PSVshell writes pixels with
 * ksceKernelMemcpyKernelToUser (fails with an error instead of faulting on a bad address).
 * The precedents disagree on the head (PSVshell/LOLIcon: head != 0, PSVshellPlus: primary head,
 * Wi-Fi Turbo: head 0). HW log (fw 3.65, v2): every flip calls the hook for head 0 AND head 1, all
 * index 1, primary head 0; drawing both heads with read-modify-write halved the home-screen fps
 * (56 -> 30). v3 draws only ovl_head_ok() (primary head, else 0), any index, write-only.
 *
 * Safety:
 *  - module_start only checks the kill switch, logs, and starts one thread; NO hook at boot. The thread
 *    installs the hook the first time the remote is seen active, never retries after a failure, and
 *    module_stop releases it.
 *  - the hook: counters + last-seen values (plain word stores), then draws only if g_show, the head
 *    matches and ovl_classify() == OK. No allocation, blocking, file I/O or logging; tiny stack. The
 *    box is pre-rendered once at module_start (opaque, ~50 KB) and only read by the hook.
 *  - every framebuffer access is one ksceKernelMemcpyKernelToUser of exactly one box row
 *    inside the 960x544 frame (ovl_draw.h static_assert + ovl_classify); any copy error aborts the frame.
 *  - ur0:data/pvremote/disable or ux0:data/pvremote/disable (safe mode) hide it; ux0 overlay.off too.
 * Off = no ur0:data/pvremote/enabled at module_start (mirror of the ux0 switch, kept by the user module
 * and Settings): no thread, no hook. Switched off while running (ur0 mirror or ux0 enabled gone, or a
 * disable file): the thread hides the banner, parks the hook (early chain-on) and exits.
 * "Active" = ux0:data/pvremote/enabled exists AND status.txt (rewritten every 5 s by the user module)
 * changed (mtime or size) within the last ~16 s. Polled every 2 s from the thread, never from the hook.
 * Diagnostics: ux0:data/pvremote/overlay.log (ur0:data/pvremote/overlay.log if ux0 is not writable),
 * one state+counter line per poll, written ONLY from module_start and the thread; truncated at 256 KB. */
#include <psp2kern/kernel/modulemgr.h>
#include <psp2kern/kernel/threadmgr.h>
#include <psp2kern/kernel/sysmem.h>
#include <psp2kern/kernel/sysclib.h>
#include <psp2kern/io/fcntl.h>
#include <psp2kern/io/stat.h>
#include <psp2kern/display.h>
#include <taihen.h>
#include "ovl_draw.h"
#include "../pvstatus.h"

#define DIR_UX0   "ux0:data/pvremote"
#define DIR_UR0   "ur0:data/pvremote"
#define POLL_US   (2 * 1000 * 1000)
#define LOG_MAX   (256 * 1024)
#define LOG_EVERY 150                 /* polls (~5 min) between log lines while nothing changes */

#define NID_LIB_DISPLAY_DRV  0x9FED47AC   /* SceDisplayForDriver (vita-headers db/360) */
#define NID_SET_FB_INTERNAL  0x16466675   /* ksceDisplaySetFrameBufInternal            */
#define NID_PRIMARY_HEAD     0xC8E554C5   /* ksceDisplayGetPrimaryHead (diagnostic)    */

int module_get_export_func(SceUID pid, const char *modname, uint32_t libnid,
                           uint32_t funcnid, uintptr_t *func);
SceUID ksceKernelGetProcessId(void);

static int (*p_primary_head)(void);
static SceUID g_hook = -1;
static tai_hook_ref_t g_ref;
static SceUID g_thread = -1;
static volatile int g_run;
static volatile int g_show;
static volatile int g_parked;                 /* plugin switched off: the hook only chains on */
static volatile int g_prim = -1;              /* primary head, refreshed by the thread (-1 = unknown) */
static uint32_t g_act[2][OVL_BOX_W * OVL_ACT_H];   /* activity strip, double-buffered: the thread renders the idle one */
static volatile int g_act_cur = -1;           /* buffer the hook copies, -1 = no strip */
static uint32_t g_box[OVL_BOX_W * OVL_BOX_H];  /* pre-rendered at module_start, read-only afterwards */

/* Hook diagnostics: written by the hook (racy increments are fine), read by the thread. */
static volatile uint32_t c_calls, c_drawn, c_null, c_skip[OVL_SKIP_N], c_copy, c_hidden, c_otherhead;
static volatile uint32_t c_idx[3], c_head[3];    /* [0], [1], [other] */
static volatile int l_head = -1, l_index = -1, l_pid;
static volatile uint32_t l_fmt, l_w, l_h, l_pitch, l_base, l_copy_err, l_base_h[2];
static volatile uint64_t t_sum;                /* uint64: avg uses __aeabi_uldivmod, not uidiv */
static volatile uint32_t t_n, t_max;     /* sampled draw cost (us), every 64th draw */

/* Write-only: one KernelToUser copy per box row from the pre-rendered box. No framebuffer read, no
 * shared mutable buffer (so no lock). Any copy error aborts the frame. */
static void draw(uint32_t base, uint32_t pitch)
{
	int sample = (c_drawn & 63) == 0;
	uint64_t t0 = sample ? (uint64_t)ksceKernelGetSystemTimeWide() : 0;
	for (int y = 0; y < OVL_BOX_H; y++) {
		void *a = (void *)(uintptr_t)ovl_row_addr(base, pitch, y);
		int r = ksceKernelMemcpyKernelToUser(a, &g_box[y * OVL_BOX_W], OVL_BOX_W * 4);
		if (r < 0) {
			l_copy_err = (uint32_t)r;
			c_copy++;
			return;
		}
	}
	int ai = g_act_cur;
	if (ai == 0 || ai == 1)
		for (int y = 0; y < OVL_ACT_H; y++) {
			void *a = (void *)(uintptr_t)ovl_row_addr(base, pitch, OVL_BOX_H + y);
			if (ksceKernelMemcpyKernelToUser(a, &g_act[ai][y * OVL_BOX_W], OVL_BOX_W * 4) < 0)
				break;
		}
	c_drawn++;
	if (sample) {
		uint32_t dt = (uint32_t)((uint64_t)ksceKernelGetSystemTimeWide() - t0);
		t_sum += dt;
		t_n++;
		if (dt > t_max)
			t_max = dt;
	}
}

static int hook_set_fb(int head, int index, const SceDisplayFrameBuf *p, int sync)
{
	if (g_parked)
		return TAI_CONTINUE(int, g_ref, head, index, p, sync);
	c_calls++;
	c_head[head == 0 ? 0 : head == 1 ? 1 : 2]++;
	c_idx[index == 0 ? 0 : index == 1 ? 1 : 2]++;
	if (!p) {
		c_null++;
	} else {
		uint32_t base = (uint32_t)p->base, pitch = p->pitch, fmt = p->pixelformat, w = p->width, h = p->height;
		l_head = head; l_index = index; l_fmt = fmt; l_w = w; l_h = h; l_pitch = pitch; l_base = base;
		if (head == 0 || head == 1)
			l_base_h[head] = base;
		l_pid = ksceKernelGetProcessId();
		int why = ovl_classify(base, pitch, fmt, w, h);
		if (!ovl_head_ok(head, g_prim))
			c_otherhead++;
		else if (why != OVL_OK)
			c_skip[why]++;
		else if (!g_show)
			c_hidden++;
		else
			draw(base, pitch);
	}
	return TAI_CONTINUE(int, g_ref, head, index, p, sync);
}

/* ---- diagnostics file (module_start + thread only) ---- */

static char g_line[480];

static void olog_write(int n)
{
	static const char *const paths[2] = { DIR_UX0 "/overlay.log", DIR_UR0 "/overlay.log" };
	if (n <= 0)
		return;
	if (n > (int)sizeof(g_line) - 1)
		n = sizeof(g_line) - 1;
	for (int i = 0; i < 2; i++) {
		SceIoStat st;
		int flags = SCE_O_WRONLY | SCE_O_CREAT | SCE_O_APPEND;
		if (ksceIoGetstat(paths[i], &st) >= 0 && st.st_size > LOG_MAX)
			flags = SCE_O_WRONLY | SCE_O_CREAT | SCE_O_TRUNC;
		SceUID fd = ksceIoOpen(paths[i], flags, 0666);
		if (fd < 0) {
			ksceIoMkdir(i ? "ur0:data" : "ux0:data", 0777);
			ksceIoMkdir(i ? DIR_UR0 : DIR_UX0, 0777);
			fd = ksceIoOpen(paths[i], flags, 0666);
		}
		if (fd >= 0) {
			ksceIoWrite(fd, g_line, n);
			ksceIoClose(fd);
			return;
		}
	}
}

#define OLOG(...) olog_write(snprintf(g_line, sizeof(g_line), __VA_ARGS__))

/* Unsigned divide: links __aeabi_uldivmod (already proven by the main kernel module), not ldivmod. */
static unsigned secs(void)
{
	return (unsigned)((uint64_t)ksceKernelGetSystemTimeWide() / 1000000u);
}

static int exists(const char *path)
{
	SceIoStat st;
	return ksceIoGetstat(path, &st) >= 0;
}

/* Current operation: status.txt "act=" line, rendered into the spare buffer only when it changes. */
static void act_poll(int show)
{
	static char cur[OVL_ACT_MAX + 1];
	static int which;
	static char buf[PVS_MAX + 1];   /* static: keeps the 0x3000-byte thread stack small (single thread) */
	char txt[OVL_ACT_MAX + 1];
	int n = 0;
	txt[0] = 0;
	if (show) {
		SceUID fd = ksceIoOpen(DIR_UX0 "/status.txt", SCE_O_RDONLY, 0);
		if (fd >= 0) {
			n = ksceIoRead(fd, buf, PVS_MAX);
			ksceIoClose(fd);
		}
		if (n > 0)
			pvs_get(buf, n, "act", txt, sizeof(txt));
	}
	if (!strcmp(txt, cur))
		return;
	strncpy(cur, txt, sizeof(cur) - 1);
	if (!txt[0]) {
		g_act_cur = -1;
		return;
	}
	which ^= 1;
	ovl_render_act(g_act[which], txt);
	g_act_cur = which;
}

static int thread_main(SceSize args, void *argp)
{
	SceIoStat st;
	SceDateTime last_mt;
	SceOff last_size = -1;
	OvlAlive alive_st = { 0, 0 };
	int failed = 0, quiet = 0;
	unsigned last_key = ~0u;
	memset(&last_mt, 0, sizeof(last_mt));
	OLOG("[%u] thread up\n", secs());
	while (g_run) {
		memset(&st, 0, sizeof(st));
		int sr = ksceIoGetstat(DIR_UX0 "/status.txt", &st);
		int changed = sr >= 0 && (memcmp(&st.st_mtime, &last_mt, sizeof(last_mt)) != 0 || st.st_size != last_size);
		int alive = ovl_alive_step(&alive_st, sr >= 0, changed);
		if (sr >= 0) {
			last_mt = st.st_mtime;
			last_size = st.st_size;
		}
		int en = exists(DIR_UX0 "/enabled"), off = exists(DIR_UX0 "/overlay.off");
		int dis0 = exists(DIR_UR0 "/disable"), dis1 = exists(DIR_UX0 "/disable");
		int show = alive && en && !off && !dis0 && !dis1;
		/* Plugin switched off (Settings removes both enabled files; the user module removes the ur0
		 * mirror within ~4 s) or safe mode: stop for good. The hook, if installed, is NOT released
		 * live (a flip may be inside it on another core); it just chains on until the next boot. */
		if (dis0 || dis1 || !exists(DIR_UR0 "/enabled") || (!en && exists(DIR_UX0))) {
			g_show = 0;
			g_parked = 1;
			OLOG("[%u] plugin off (en=%d dis_ur0=%d dis_ux0=%d) - hidden, thread exits, hook parked\n",
			     secs(), en, dis0, dis1);
			break;
		}
		if (show && g_hook < 0 && !failed) {
			g_hook = taiHookFunctionExportForKernel(KERNEL_PID, &g_ref, "SceDisplay",
			                                        NID_LIB_DISPLAY_DRV, NID_SET_FB_INTERNAL, hook_set_fb);
			OLOG("[%u] hook install SceDisplay 0x%08x/0x%08x -> 0x%08x\n",
			     secs(),
			     NID_LIB_DISPLAY_DRV, NID_SET_FB_INTERNAL, (unsigned)g_hook);
			if (g_hook < 0)
				failed = 1;                       /* fail closed: never retry */
		}
		g_show = show && g_hook >= 0;
		act_poll(g_show);
		int prim = p_primary_head ? p_primary_head() : -1;
		g_prim = prim;
		/* No flash write every 2 s: log on a state change or every LOG_EVERY polls; the counters
		 * keep accumulating in RAM meanwhile. */
		unsigned key = (unsigned)(sr >= 0) | (unsigned)alive << 1 | (unsigned)en << 2 | (unsigned)off << 3 |
		               (unsigned)g_show << 4 | (unsigned)(g_hook >= 0) << 5 | (unsigned)(prim + 1) << 6;
		if (key == last_key && ++quiet < LOG_EVERY) {
			ksceKernelDelayThread(POLL_US);
			continue;
		}
		last_key = key;
		quiet = 0;
		uint32_t tn = t_n, tm = t_max;
		uint64_t ts = t_sum;
		t_n = 0; t_sum = 0; t_max = 0;
		OLOG("[%u] st=%s%08x mt=%04d-%02d-%02d %02d:%02d:%02d sz=%d chg=%d since=%d alive=%d en=%d off=%d "
		     "dis_ur0=%d dis_ux0=%d show=%d hook=0x%08x prim=%d | calls=%u drawn=%u hidden=%u null=%u "
		     "fmt=%u size=%u pitchbase=%u copy=%u otherhead=%u h0/h1/hx=%u/%u/%u i0/i1/ix=%u/%u/%u | "
		     "last head=%d idx=%d fmt=0x%08x %ux%u pitch=%u base=0x%08x pid=0x%08x copyerr=0x%08x base_h0/h1=0x%08x/0x%08x | draw_us avg=%u max=%u n=%u\n",
		     secs(),
		     sr >= 0 ? "ok" : "ERR", sr >= 0 ? 0u : (unsigned)sr,
		     st.st_mtime.year, st.st_mtime.month, st.st_mtime.day, st.st_mtime.hour, st.st_mtime.minute,
		     st.st_mtime.second, sr >= 0 ? (int)st.st_size : -1, changed, alive_st.since_change, alive,
		     en, off, dis0, dis1, g_show, (unsigned)g_hook, prim,
		     (unsigned)c_calls, (unsigned)c_drawn, (unsigned)c_hidden, (unsigned)c_null,
		     (unsigned)c_skip[OVL_SKIP_FMT], (unsigned)c_skip[OVL_SKIP_SIZE], (unsigned)c_skip[OVL_SKIP_PITCHBASE],
		     (unsigned)c_copy, (unsigned)c_otherhead, (unsigned)c_head[0], (unsigned)c_head[1], (unsigned)c_head[2],
		     (unsigned)c_idx[0], (unsigned)c_idx[1], (unsigned)c_idx[2],
		     l_head, l_index, (unsigned)l_fmt, (unsigned)l_w, (unsigned)l_h, (unsigned)l_pitch,
		     (unsigned)l_base, (unsigned)l_pid, (unsigned)l_copy_err,
		     (unsigned)l_base_h[0], (unsigned)l_base_h[1], tn ? (unsigned)(ts / tn) : 0u, (unsigned)tm, (unsigned)tn);
		ksceKernelDelayThread(POLL_US);
	}
	g_show = 0;
	OLOG("[%u] thread exit\n", secs());
	return 0;
}

int module_start(SceSize argc, const void *args)
{
	(void)argc; (void)args;
	unsigned t = secs();
	if (exists(DIR_UR0 "/disable")) {
		OLOG("[%u] module_start: SAFE MODE (ur0:data/pvremote/disable exists) - nothing armed\n", t);
		return SCE_KERNEL_START_SUCCESS;
	}
	/* ux0 is usually not mounted yet: the user module / Settings mirror the enabled switch to ur0. */
	if (!exists(DIR_UR0 "/enabled")) {
		OLOG("[%u] module_start: plugin off (no ur0:data/pvremote/enabled) - no thread, no hook\n", t);
		return SCE_KERNEL_START_SUCCESS;
	}
	uintptr_t f = 0;
	int r = module_get_export_func(KERNEL_PID, "SceDisplay", NID_LIB_DISPLAY_DRV, NID_PRIMARY_HEAD, &f);
	if (r >= 0 && f)
		p_primary_head = (int (*)(void))f;
	ovl_render(g_box);
	g_run = 1;
	g_thread = ksceKernelCreateThread("PvrOverlay", thread_main, 0x3C, 0x3000, 0, 0x10000, NULL);
	int s = g_thread >= 0 ? ksceKernelStartThread(g_thread, 0, NULL) : -1;
	OLOG("[%u] module_start " OVL_LINE1 " v3: primary_head resolve 0x%08x (%s) thread=0x%08x start=0x%08x\n",
	     t, (unsigned)r, p_primary_head ? "ok" : "MISSING", (unsigned)g_thread, (unsigned)s);
	if (s < 0) {
		g_run = 0;
		if (g_thread >= 0)
			ksceKernelDeleteThread(g_thread);
		g_thread = -1;
	}
	return SCE_KERNEL_START_SUCCESS;
}

int module_stop(SceSize argc, const void *args)
{
	(void)argc; (void)args;
	g_show = 0;
	g_run = 0;
	if (g_thread >= 0) {
		SceUInt timeout = 5 * 1000 * 1000;
		ksceKernelWaitThreadEnd(g_thread, NULL, &timeout);
		ksceKernelDeleteThread(g_thread);
		g_thread = -1;
	}
	if (g_hook >= 0) {
		taiHookReleaseForKernel(g_hook, g_ref);
		g_hook = -1;
	}
	return SCE_KERNEL_STOP_SUCCESS;
}
