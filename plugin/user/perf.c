/* perf.c - network + performance tools. Own worker thread for netping/speedtest
 * (the server loop only starts/polls them, never blocks). SceNet is used only
 * through g_net (runtime-resolved) plus connect/errno resolved here the same
 * way; every function pointer is NULL-checked. Power/sysmem imports are weak
 * and guarded with imp_ok().
 *   netping <ipv4> [n<=100] [port]   TCP connect RTT (SceNet has no raw ICMP for us); a
 *                                    RST (refused) counts as a reply, timeout = loss.
 *   speedtest <ipv4> <port> <secs>   vs `vita_remote.py speedserver`: 'D' then 'U' phases.
 *   nstatus | nstop                  poll / cancel
 *   perf | clock ...                 see README. */
#include <psp2/kernel/clib.h>
#include <psp2/kernel/processmgr.h>
#include <psp2/kernel/sysmem.h>
#include <psp2/kernel/threadmgr.h>
#include <psp2/net/net.h>
#include <psp2/power.h>
#include "user.h"
#include "perf_util.h"

#define LIB_NET 0x6BF8B2A2u
enum { S_IDLE, S_RUN, S_DONE, S_FAIL };
enum { J_PING, J_SPEED };

static SceUID        g_th = -1;
static volatile int  g_state = S_IDLE, g_cancel;
static int           g_job;
static volatile uint32_t g_done, g_total;
static const char *volatile g_phase = "";
static char          g_res[176];
static uint32_t      g_ip;
static unsigned      g_port, g_n, g_secs;
static char          g_hostname[20];
static char          g_io[8192];

static int (*n_connect)(int, const void *, unsigned int);
static int *(*n_errno)(void);

static int net_ready(void)
{
	if (!g_net.socket || !g_net.close || !g_net.setsockopt || !g_net.send || !g_net.recv)
		return -1;
	if (!n_connect)
		n_connect = resolve_or_weak("SceNet", LIB_NET, 0x11E5B6F6, NULL);
	if (!n_errno)
		n_errno = resolve_or_weak("SceNet", LIB_NET, 0xE37F34AA, NULL);
	return n_connect ? 0 : -1;
}

static int sock_open(uint32_t ip, unsigned port, unsigned to_us, int *err)
{
	int s = g_net.socket("pvperf", SCE_NET_AF_INET, SCE_NET_SOCK_STREAM, 0);
	if (s < 0) { *err = s; return -1; }
	int t = (int)to_us;
	g_net.setsockopt(s, SCE_NET_SOL_SOCKET, SCE_NET_SO_RCVTIMEO, &t, sizeof(t));
	g_net.setsockopt(s, SCE_NET_SOL_SOCKET, SCE_NET_SO_SNDTIMEO, &t, sizeof(t));
	SceNetSockaddrIn a;
	sceClibMemset(&a, 0, sizeof(a));
	a.sin_len = sizeof(a);
	a.sin_family = SCE_NET_AF_INET;
	a.sin_port = (unsigned short)((port >> 8) | ((port & 0xFF) << 8));
	a.sin_addr.s_addr = ip;
	int r = n_connect(s, &a, sizeof(a));
	*err = r;
	if (r < 0 && r == -1 && n_errno && *n_errno() == SCE_NET_ECONNREFUSED)
		*err = (int)SCE_NET_ERROR_ECONNREFUSED;
	if (r < 0) {
		g_net.close(s);
		return -1;
	}
	return s;
}

static uint32_t now_ms(void) { return (uint32_t)(sceKernelGetProcessTimeWide() / 1000u); }

static void ping_job(void)
{
	PingStats st;
	sceClibMemset(&st, 0, sizeof(st));
	int lasterr = 0;
	for (unsigned i = 0; i < g_n && !g_cancel; i++) {
		int err = 0;
		uint64_t t0 = sceKernelGetProcessTimeWide();
		int s = sock_open(g_ip, g_port, 1000000, &err);
		uint32_t us = (uint32_t)(sceKernelGetProcessTimeWide() - t0);
		if (s >= 0) { g_net.close(s); pu_add(&st, us); }
		else if (err == (int)SCE_NET_ERROR_ECONNREFUSED) pu_add(&st, us);   /* RST = host answered */
		else { st.lost++; lasterr = err; }
		g_done = i + 1;
		sceKernelDelayThread(200 * 1000);
	}
	uint32_t sent = st.n + st.lost;
	sceClibSnprintf(g_res, sizeof(g_res),
	    "ok ping host=%s port=%u sent=%u recv=%u loss_pct=%u rtt_us min=%u avg=%u max=%u jitter=%u%s",
	    g_hostname, g_port, (unsigned)sent, (unsigned)st.n, sent ? (unsigned)(st.lost * 100 / sent) : 0,
	    (unsigned)st.min, (unsigned)pu_avg(&st), (unsigned)st.max, (unsigned)pu_jitter(&st),
	    g_cancel ? " cancelled=1" : "");
	if (st.lost) {
		int n = sceClibStrnlen(g_res, sizeof(g_res));
		sceClibSnprintf(g_res + n, sizeof(g_res) - n, " last_err=0x%08x", (unsigned)lasterr);
	}
	g_state = S_DONE;
}

static int speed_phase(char mode, uint32_t *kbps, int *err)
{
	int s = sock_open(g_ip, g_port, 3000000, err);
	if (s < 0)
		return -1;
	if (g_net.send(s, &mode, 1, 0) != 1) { *err = -2; g_net.close(s); return -1; }
	sceClibMemset(g_io, 0x5A, sizeof(g_io));
	uint64_t bytes = 0;
	uint32_t t0 = now_ms(), el;
	while (!g_cancel && (el = now_ms() - t0) < g_secs * 1000u) {
		g_done = el / 1000;
		int n = mode == 'D' ? g_net.recv(s, g_io, sizeof(g_io), 0) : g_net.send(s, g_io, sizeof(g_io), 0);
		if (n <= 0) { if (!bytes) *err = n; break; }
		bytes += (unsigned)n;
	}
	el = now_ms() - t0;
	g_net.close(s);
	*kbps = pu_kbps(bytes, el);
	return bytes ? 0 : -1;
}

static void speed_job(void)
{
	uint32_t down = 0, up = 0;
	int err = 0;
	g_total = g_secs;
	g_phase = "down";
	if (speed_phase('D', &down, &err) < 0) goto fail;
	g_phase = "up";
	if (!g_cancel && speed_phase('U', &up, &err) < 0) goto fail;
	sceClibSnprintf(g_res, sizeof(g_res), "ok speed host=%s port=%u secs=%u down_kbps=%u up_kbps=%u%s",
	                g_hostname, g_port, g_secs, (unsigned)down, (unsigned)up, g_cancel ? " cancelled=1" : "");
	g_state = S_DONE;
	return;
fail:
	sceClibSnprintf(g_res, sizeof(g_res), "err speed %s: no data (code 0x%08x; is `speedserver` running?)",
	                (const char *)g_phase, (unsigned)err);
	g_state = S_FAIL;
}

static int worker(SceSize args, void *argp)
{
	(void)args; (void)argp;
	if (g_job == J_PING) ping_job(); else speed_job();
	return 0;
}

static int job_start(int job, char *msg, int len)
{
	if (net_ready() < 0) { sceClibSnprintf(msg, len, "err network unavailable"); return -1; }
	if (g_state == S_RUN) { sceClibSnprintf(msg, len, "err busy"); return -1; }
	if (g_th >= 0) {
		SceUInt to = 1000 * 1000;
		if (sceKernelWaitThreadEnd(g_th, NULL, &to) < 0) { sceClibSnprintf(msg, len, "err previous worker still exiting"); return -1; }
		sceKernelDeleteThread(g_th);
		g_th = -1;
	}
	g_job = job; g_cancel = 0; g_done = 0; g_phase = ""; g_res[0] = 0;
	g_total = job == J_PING ? g_n : g_secs;
	g_state = S_RUN;
	g_th = sceKernelCreateThread("PvrPerf", worker, 0xB0, 0x4000, 0, 0, NULL);
	int r = g_th >= 0 ? sceKernelStartThread(g_th, 0, NULL) : g_th;
	if (r < 0) {
		if (g_th >= 0) sceKernelDeleteThread(g_th);
		g_th = -1; g_state = S_IDLE;
		sceClibSnprintf(msg, len, "err thread start failed 0x%08x", (unsigned)r);
		return -1;
	}
	sceClibSnprintf(msg, len, "ok started");
	return 0;
}

/* ---- perf / clock ---- */
static int  g_orig[4], g_saved;
static const int k_default[4] = { 333, 222, 111, 111 };   /* fallback only if the read-back failed */

static int clk_get(int d)
{
	static int (*const g[4])(void) = { scePowerGetArmClockFrequency, scePowerGetBusClockFrequency,
	                                   scePowerGetGpuClockFrequency, scePowerGetGpuXbarClockFrequency };
	return imp_ok((const void *)g[d]) ? g[d]() : -1;
}
static int clk_set(int d, int mhz)
{
	static int (*const s[4])(int) = { scePowerSetArmClockFrequency, scePowerSetBusClockFrequency,
	                                  scePowerSetGpuClockFrequency, scePowerSetGpuXbarClockFrequency };
	return imp_ok((const void *)s[d]) ? s[d](mhz) : -1;
}
static void clk_save(void)
{
	if (g_saved) return;
	for (int d = 0; d < 4; d++) { int v = clk_get(d); g_orig[d] = v > 0 ? v : k_default[d]; }
	g_saved = 1;
}

static void cmd_perf(char *msg, int len)
{
	SceKernelFreeMemorySizeInfo mi;
	sceClibMemset(&mi, 0, sizeof(mi));
	mi.size = sizeof(mi);
	int mok = imp_ok((const void *)sceKernelGetFreeMemorySize) && sceKernelGetFreeMemorySize(&mi) >= 0;
	int temp = imp_ok((const void *)scePowerGetBatteryTemp) ? scePowerGetBatteryTemp() : -1;
	char cpu[24];
	metrics_cpu(cpu, sizeof(cpu));
	/* sceKernelGetFreeMemorySize reports the CALLER's (SceShell's) budget, not system RAM; it
	 * reads negative when SceShell is over its soft budget (seen: -1048576) -> -1 (n/a). */
	sceClibSnprintf(msg, len,
	    "perf cpu_mhz=%d bus_mhz=%d gpu_mhz=%d xbar_mhz=%d cpu_load=%s gpu_load=n/a mem_user_free=%d mem_cdram_free=%d "
	    "mem_phycont_free=%d batt_pct=%d charging=%d temp_c=%d.%02d volt_mv=%d cycles=%d",
	    clk_get(0), clk_get(1), clk_get(2), clk_get(3), cpu,
	    mok && mi.size_user >= 0 ? mi.size_user : -1, mok ? mi.size_cdram : -1, mok ? mi.size_phycont : -1,
	    imp_ok((const void *)scePowerGetBatteryLifePercent) ? scePowerGetBatteryLifePercent() : -1,
	    imp_ok((const void *)scePowerIsBatteryCharging) ? (int)scePowerIsBatteryCharging() : -1,
	    temp / 100, temp < 0 ? 0 : temp % 100,
	    imp_ok((const void *)scePowerGetBatteryVolt) ? scePowerGetBatteryVolt() : -1,
	    imp_ok((const void *)scePowerGetBatteryCycleCount) ? scePowerGetBatteryCycleCount() : -1);
}

static void cmd_clock(int ac, char **av, char *msg, int len)
{
	static const char *nm[4] = { "cpu", "bus", "gpu", "xbar" };
	int dom = -1, want[4];
	if (ac == 2 && !sceClibStrcmp(av[1], "reset")) {
		if (!g_saved) { sceClibSnprintf(msg, len, "ok clock nothing changed"); return; }
		for (int d = 0; d < 4; d++) want[d] = g_orig[d];
	} else if (ac == 3 && (dom = pu_clock_dom(av[1])) >= 0) {
		int v = pu_clock_clamp(dom, av[2]);
		if (v < 0) { sceClibSnprintf(msg, len, "err clock: bad mhz %.8s", av[2]); return; }
		clk_save();
		for (int d = 0; d < 4; d++) want[d] = d == dom ? v : 0;
	} else if (ac == 1) {
		cmd_perf(msg, len);
		return;
	} else {
		sceClibSnprintf(msg, len, "err usage: clock cpu|gpu|bus|xbar <mhz> | clock reset");
		return;
	}
	int fail = 0;
	for (int d = 0; d < 4; d++)
		if (want[d] && clk_set(d, want[d]) < 0) fail |= 1 << d;
	int n = sceClibSnprintf(msg, len, "%s clock", fail ? "err" : "ok");
	for (int d = 0; d < 4; d++)
		if (want[d])
			n += sceClibSnprintf(msg + n, len - n, " %s=%d(req %d)%s", nm[d], clk_get(d), want[d],
			                     fail & (1 << d) ? "!" : "");
}

/* Plugin off / module_stop: cancel and join the worker, put changed clocks back. */
void perf_stop(void)
{
	g_cancel = 1;
	SceUInt to = 3 * 1000 * 1000;
	if (g_th >= 0 && sceKernelWaitThreadEnd(g_th, NULL, &to) >= 0) {
		sceKernelDeleteThread(g_th);
		g_th = -1;
	}
	if (g_saved) {
		for (int d = 0; d < 4; d++)
			clk_set(d, g_orig[d]);
		g_saved = 0;
	}
}

int perf_handles(const char *c)
{
	return !sceClibStrcmp(c, "netping") || !sceClibStrcmp(c, "speedtest") || !sceClibStrcmp(c, "nstatus") ||
	       !sceClibStrcmp(c, "nstop") || !sceClibStrcmp(c, "perf") || !sceClibStrcmp(c, "clock");
}

void perf_cmd(int ac, char **av, char *msg, int len)
{
	const char *c = av[0];
	unsigned v;
	int starting = !sceClibStrcmp(c, "netping") || !sceClibStrcmp(c, "speedtest");
	if (starting && g_state == S_RUN) { sceClibSnprintf(msg, len, "err busy"); return; }   /* before touching g_* */
	if (!sceClibStrcmp(c, "perf")) return cmd_perf(msg, len);
	if (!sceClibStrcmp(c, "clock")) return cmd_clock(ac, av, msg, len);
	if (!sceClibStrcmp(c, "nstop")) { g_cancel = 1; sceClibSnprintf(msg, len, "ok"); return; }
	if (!sceClibStrcmp(c, "nstatus")) {
		if (g_state == S_RUN) sceClibSnprintf(msg, len, "run %s %s %u/%u", g_job == J_PING ? "ping" : "speed", g_phase, (unsigned)g_done, (unsigned)g_total);
		else if (g_state == S_IDLE) sceClibSnprintf(msg, len, "idle");
		else sceClibSnprintf(msg, len, "%s", g_res);
		return;
	}
	if (!sceClibStrcmp(c, "netping")) {
		g_n = 10; g_port = 80;
		if (ac < 2 || ac > 4 || pu_parse_ip(av[1], &g_ip) ||
		    (ac > 2 && (pu_parse_uint(av[2], 100, &v) || !v || ((g_n = v), 0))) ||
		    (ac > 3 && (pu_parse_uint(av[3], 65535, &v) || !v || ((g_port = v), 0)))) {
			sceClibSnprintf(msg, len, "err usage: netping <ipv4> [count 1-100] [port]");
			return;
		}
	} else {   /* speedtest <ipv4> <port> <secs> */
		if (ac != 4 || pu_parse_ip(av[1], &g_ip) || pu_parse_uint(av[2], 65535, &g_port) || !g_port ||
		    pu_parse_uint(av[3], 60, &g_secs) || !g_secs) {
			sceClibSnprintf(msg, len, "err usage: speedtest <ipv4> <port> <secs 1-60>");
			return;
		}
	}
	sceClibSnprintf(g_hostname, sizeof(g_hostname), "%.15s", av[1]);
	job_start(!sceClibStrcmp(c, "netping") ? J_PING : J_SPEED, msg, len);
}
