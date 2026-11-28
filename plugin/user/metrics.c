/* metrics.c - `fps [secs]`, `threads [pid|app]`, and the cpu/gpu fields of `perf`.
 *  fps: a sampler thread (started by the first `fps`, exits after 30 s without one) wakes on
 *   every vblank (sceDisplayWaitVblankStart; weak + imp_ok, else 4 ms polling) and reads the
 *   main framebuffer via pvrFbInfo. A changed base address = one flip (double/triple-buffered
 *   apps); a single-buffered app shows 0 fps. Pure stats: metrics_util.h.
 *  cpu: per-core busy % from pvrThreads run-time deltas (shell + app threads).
 *  threads: pvrThreads (kernel, read-only). Default pid = owner of the main framebuffer.
 * Ext-command convention: return text length, "err ..." = one line, -2 = not ours. */
#include <psp2/kernel/clib.h>
#include <psp2/kernel/processmgr.h>
#include <psp2/kernel/threadmgr.h>
#include <psp2/display.h>
#include "user.h"
#include "perf_util.h"
#include "metrics_util.h"

static MuRing        g_ring;
static SceUID        g_fth = -1;
static volatile int  g_frun, g_fstop, g_vsync;
static volatile uint32_t g_fstart, g_fquery;    /* ms */
static volatile int  g_fpid;
static char          g_ftitle[16];

static uint32_t now_us(void) { return (uint32_t)sceKernelGetProcessTimeWide(); }
static uint32_t now_ms(void) { return (uint32_t)(sceKernelGetProcessTimeWide() / 1000u); }

static int fb_now(PvrFbInfo *fi)
{
	return pvrFbInfo(0, fi) >= 0 || pvrFbInfo(1, fi) >= 0 ? 0 : -1;
}

static int fps_thread(SceSize args, void *argp)
{
	(void)args; (void)argp;
	PvrFbInfo fi;
	uint32_t base = 0, vbc = 0;
	int pid = -1;
	g_vsync = imp_ok((const void *)sceDisplayWaitVblankStart);
	while (!g_fstop && now_ms() - g_fquery < 30000) {
		/* A wait that returns at once (display off, odd firmware) would spin this 0x60 thread
		 * and starve SceShell: back off whenever it did not actually block. Costs no accuracy,
		 * the next vblank is still >= 12 ms away. */
		uint32_t t0 = now_us();
		if (!g_vsync || sceDisplayWaitVblankStart() < 0 || now_us() - t0 < 1000)
			sceKernelDelayThread(4000);
		if (fb_now(&fi) < 0)
			continue;
		if (fi.pid != pid) {                          /* another app took the screen: restart */
			pid = fi.pid;
			base = fi.base;
			vbc = fi.vblankcount;
			g_ring.head = 0;
			g_fpid = pid;
			sceClibSnprintf(g_ftitle, sizeof(g_ftitle), "%s", fi.titleid[0] ? fi.titleid : "-");
			g_fstart = now_ms();
			continue;
		}
		uint32_t bits = (fi.base != base ? MU_BASE : 0) | (fi.vblankcount != vbc ? MU_VBC : 0);
		base = fi.base;
		vbc = fi.vblankcount;
		if (bits)
			mu_push(&g_ring, now_us(), bits);
	}
	g_frun = 0;
	return 0;
}

static int fps_start(void)
{
	if (g_frun)
		return 0;
	if (g_fth >= 0) {
		SceUInt to = 200 * 1000;
		if (sceKernelWaitThreadEnd(g_fth, NULL, &to) < 0)
			return -1;
		sceKernelDeleteThread(g_fth);
		g_fth = -1;
	}
	g_fstop = 0;
	g_fpid = -1;
	g_ring.head = 0;
	g_fstart = g_fquery = now_ms();
	g_frun = 1;
	/* 0x60: above SceShell UI threads so vblanks are not missed; it sleeps between them. */
	g_fth = sceKernelCreateThread("PvrFps", fps_thread, 0x60, 0x2000, 0, 0, NULL);
	int r = g_fth >= 0 ? sceKernelStartThread(g_fth, 0, NULL) : g_fth;
	if (r < 0) {
		if (g_fth >= 0)
			sceKernelDeleteThread(g_fth);
		g_fth = -1;
		g_frun = 0;
		return r;
	}
	return 0;
}

void metrics_stop(void)
{
	g_fstop = 1;
	if (g_fth >= 0) {
		SceUInt to = 500 * 1000;
		if (sceKernelWaitThreadEnd(g_fth, NULL, &to) >= 0) {
			sceKernelDeleteThread(g_fth);
			g_fth = -1;
		}
	}
}

static int cmd_fps(int ac, char **av, char *out, int cap)
{
	unsigned secs = 1;
	if (ac > 2 || (ac == 2 && (pu_parse_uint(av[1], 10, &secs) || !secs)))
		return sceClibSnprintf(out, cap, "err usage: fps [secs 1-10]");
	g_fquery = now_ms();
	int r = fps_start();
	if (r < 0)
		return sceClibSnprintf(out, cap, "err fps sampler 0x%08x", (unsigned)r);
	uint32_t have = now_ms() - g_fstart;               /* blocks only while warming up (<= secs) */
	if (have < secs * 1000u)
		sceKernelDelayThread((secs * 1000u - have) * 1000u);
	if (g_fpid < 0)
		return sceClibSnprintf(out, cap, "err fps: no framebuffer");
	have = now_ms() - g_fstart;
	uint32_t win = (have < secs * 1000u ? have : secs * 1000u) * 1000u;
	MuFps f;
	mu_fps(&g_ring, now_us(), win, &f);
	return sceClibSnprintf(out, cap,
	    "fps %u.%u pid=0x%x title=%s window_ms=%u flips=%u frame_ms avg=%u.%02u worst=%u.%02u "
	    "hitches=%u repeated_vblanks=%u setfb=%u src=%s",
	    (unsigned)(f.fps_x10 / 10), (unsigned)(f.fps_x10 % 10), (unsigned)g_fpid, g_ftitle,
	    (unsigned)(win / 1000), (unsigned)f.flips,
	    (unsigned)(f.avg_us / 1000), (unsigned)(f.avg_us % 1000 / 10),
	    (unsigned)(f.worst_us / 1000), (unsigned)(f.worst_us % 1000 / 10),
	    (unsigned)f.hitches, (unsigned)f.repeated, (unsigned)f.setfb, g_vsync ? "vblank" : "poll4ms");
}

/* ---- cpu ----
 * sceKernelGetSystemInfo idle clocks do not work on this firmware (cpu_load was always -1). Source now:
 * sum of per-thread run time (pvrThreads, kernel read-only) of SceShell + the framebuffer-owner app,
 * attributed to each thread's last core, as growth per wall-clock. System/kernel threads of other
 * processes are NOT counted, so this is "shell+app" load, a lower bound of the whole-system load. */
static PvrThread g_cth[PVR_THREADS_MAX];
static uint64_t g_cacc[4], g_ct;
static int g_cpid_fb;

static int cpu_sample(uint64_t acc[4])
{
	PvrFbInfo fi;
	int pids[2] = { (int)sceKernelGetProcessId(), 0 }, ok = 0;
	if (fb_now(&fi) >= 0 && fi.pid > 0 && fi.pid != pids[0])
		pids[1] = fi.pid;
	acc[0] = acc[1] = acc[2] = acc[3] = 0;
	if (!imp_ok((const void *)pvrThreads))        /* older kernel module: syscall missing */
		return -1;
	for (int p = 0; p < 2; p++) {
		int total = 0;
		if (pids[p] <= 0)
			continue;
		int got = pvrThreads(pids[p], g_cth, PVR_THREADS_MAX, &total);
		for (int i = 0; i < got && i < PVR_THREADS_MAX; i++)
			mu_core_add(acc, g_cth[i].cpu, g_cth[i].run_us);
		ok |= got >= 0;
	}
	g_cpid_fb = pids[1];
	return ok ? 0 : -1;
}

/* "busy0/busy1/busy2/busy3" in % since the previous call (or over 200 ms when that is older than 5 s);
 * "n/a" if the thread query fails. ponytail: unlocked, a thread that changes core between samples
 * under-counts that core for one window; per-thread-uid tracking if that matters. */
void metrics_cpu(char *out, int cap)
{
	uint64_t now[4], t;
	if (!g_ct || sceKernelGetProcessTimeWide() - g_ct > 5000000u) {
		g_ct = sceKernelGetProcessTimeWide();
		if (cpu_sample(g_cacc) < 0) { g_ct = 0; sceClibSnprintf(out, cap, "n/a"); return; }
		sceKernelDelayThread(200 * 1000);
	}
	int prevfb = g_cpid_fb;
	t = sceKernelGetProcessTimeWide();
	if (cpu_sample(now) < 0) { sceClibSnprintf(out, cap, "n/a"); return; }
	int n = 0, same = prevfb == g_cpid_fb;       /* app changed: its threads are a new set, restart */
	for (int c = 0; c < 4 && n < cap - 1; c++)
		n += sceClibSnprintf(out + n, cap - n, c ? "/%d" : "%d", same ? mu_busy_pct(now[c], g_cacc[c], t - g_ct) : 0);
	for (int c = 0; c < 4; c++)
		g_cacc[c] = now[c];
	g_ct = t;
}

/* ---- threads ---- */
static PvrThread g_th[PVR_THREADS_MAX];
static volatile int g_thbusy;

static int cmd_threads(int ac, char **av, char *out, int cap)
{
	PvrFbInfo fi;
	int pid = 0;
	if (ac > 2 || (ac == 2 && sceClibStrcmp(av[1], "app") && mu_parse_pid(av[1], &pid)))
		return sceClibSnprintf(out, cap, "err usage: threads [pid|app]");
	if (!imp_ok((const void *)pvrThreads))
		return sceClibSnprintf(out, cap, "err kernel module too old for threads (update plusvita_remote_kernel.skprx)");
	if (!pid) {
		if (fb_now(&fi) < 0)
			return sceClibSnprintf(out, cap, "err threads: no framebuffer owner");
		pid = fi.pid;
	}
	if (__sync_lock_test_and_set(&g_thbusy, 1))
		return sceClibSnprintf(out, cap, "err busy");
	int total = 0;
	int got = pvrThreads(pid, g_th, PVR_THREADS_MAX, &total);
	int n;
	if (got < 0) {
		n = sceClibSnprintf(out, cap, "err threads pid=0x%x: 0x%08x", (unsigned)pid, (unsigned)got);
	} else {
		n = sceClibSnprintf(out, cap, "threads pid=0x%x n=%d total=%d\n"
		                    "uid        prio cpu aff  state    run_ms     preempt  stack      stack_sz name\n",
		                    (unsigned)pid, got, total);
		for (int i = 0; i < got && i < PVR_THREADS_MAX && n < cap - 1; i++) {
			PvrThread *t = &g_th[i];
			t->name[sizeof(t->name) - 1] = 0;
			mu_clean(t->name, sizeof(t->name));
			n += sceClibSnprintf(out + n, cap - n, "0x%08x %4d %3d 0x%02x %-8s %10u %8u 0x%08x 0x%06x %s\n",
			                     (unsigned)t->uid, (int)t->prio, (int)t->cpu, (unsigned)(t->affinity & 0xFF),
			                     mu_state(t->status), (unsigned)(t->run_us / 1000u), (unsigned)t->preempt,
			                     (unsigned)t->stack, (unsigned)t->stack_size, t->name[0] ? t->name : "-");
		}
	}
	__sync_lock_release(&g_thbusy);
	return n < cap ? n : cap - 1;
}

/* ---- appmods: modules of a user process (pvrModules, kernel read-only) ---- */
static PvrModule g_md[PVR_MODULES_MAX];

static int cmd_appmods(int ac, char **av, char *out, int cap)
{
	PvrFbInfo fi;
	int pid = 0;
	if (ac > 2 || (ac == 2 && sceClibStrcmp(av[1], "app") && mu_parse_pid(av[1], &pid)))
		return sceClibSnprintf(out, cap, "err usage: appmods [pid|app]");
	if (!imp_ok((const void *)pvrModules))
		return sceClibSnprintf(out, cap, "err kernel module too old for appmods (update plusvita_remote_kernel.skprx)");
	if (!pid) {
		if (fb_now(&fi) < 0)
			return sceClibSnprintf(out, cap, "err appmods: no framebuffer owner");
		pid = fi.pid;
	}
	if (__sync_lock_test_and_set(&g_thbusy, 1))      /* shares the threads guard: one kernel walk at a time */
		return sceClibSnprintf(out, cap, "err busy");
	int total = 0;
	int got = pvrModules(pid, g_md, PVR_MODULES_MAX, &total);
	int n;
	if (got < 0) {
		n = sceClibSnprintf(out, cap, "err appmods pid=0x%x: 0x%08x", (unsigned)pid, (unsigned)got);
	} else {
		n = sceClibSnprintf(out, cap, "appmods pid=0x%x n=%d total=%d\nuid        name segments(base+size, 0=text 1=data)\n",
		                    (unsigned)pid, got, total);
		for (int i = 0; i < got && i < PVR_MODULES_MAX && n < cap - 1; i++) {
			PvrModule *m = &g_md[i];
			m->name[sizeof(m->name) - 1] = 0;
			mu_clean(m->name, sizeof(m->name));
			n += sceClibSnprintf(out + n, cap - n, "0x%08x %s", (unsigned)m->uid, m->name[0] ? m->name : "-");
			for (unsigned s = 0; s < m->nseg && s < 4 && n < cap - 1; s++)
				n += sceClibSnprintf(out + n, cap - n, " %08x+%x", (unsigned)m->seg[s].base, (unsigned)m->seg[s].size);
			if (n < cap - 1)
				n += sceClibSnprintf(out + n, cap - n, "\n");
		}
	}
	__sync_lock_release(&g_thbusy);
	return n < cap ? n : cap - 1;
}

int metrics_cmd(int ac, char **av, char *out, int cap)
{
	if (!sceClibStrcmp(av[0], "appmods"))
		return cmd_appmods(ac, av, out, cap);
	if (!sceClibStrcmp(av[0], "fps"))
		return cmd_fps(ac, av, out, cap);
	if (!sceClibStrcmp(av[0], "threads"))
		return cmd_threads(ac, av, out, cap);
	return -2;
}
