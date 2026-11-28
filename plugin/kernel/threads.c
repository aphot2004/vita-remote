/* threads.c - read-only thread list of one user process (pvrThreads).
 *
 * No hooks, nothing written to the target. Both firmware functions are
 * SceThreadmgrForDriver exports resolved at runtime (a missing NID = feature
 * off, module still loads). All buffers are static under a mutex (no big
 * stack); output goes through ksceKernelMemcpyKernelToUser, which fails on a
 * bad user pointer instead of faulting. The kernel process is refused. */
#include <psp2kern/kernel/threadmgr.h>
#include <psp2kern/kernel/sysmem.h>
#include <psp2kern/kernel/sysclib.h>
#include "../common.h"
#include "klog.h"
#include "kmod.h"

/* NIDs: vita-headers db/360 SceKernelThreadMgr.yml (ForDriver NIDs are stable across fw). */
#define NID_LIB_THREADMGR_DRV  0xE2C40624
#define NID_GET_THREAD_IDLIST  0xEA7B8AEF   /* ksceKernelGetThreadIdList */
#define NID_GET_THREAD_INFO    0x283807E2   /* ksceKernelGetThreadInfo   */
#define PID_KERNEL             0x10005

static int (*p_idlist)(SceUID pid, SceUID *ids, int n, int *copied);
static int (*p_tinfo)(SceUID thid, SceKernelThreadInfo *info);

static SceUID              g_mtx = -1;
static SceUID              g_ids[PVR_THREADS_MAX];
static SceKernelThreadInfo g_ti;
static PvrThread           g_t;

void threads_init(void)
{
	g_mtx = ksceKernelCreateMutex("PvrThreads", 0, 0, NULL);
	pvr_resolve("SceKernelThreadMgr", NID_LIB_THREADMGR_DRV, NID_GET_THREAD_IDLIST, (void **)&p_idlist);
	pvr_resolve("SceKernelThreadMgr", NID_LIB_THREADMGR_DRV, NID_GET_THREAD_INFO, (void **)&p_tinfo);
	klog("threads: idlist=%s info=%s", p_idlist ? "ok" : "MISSING", p_tinfo ? "ok" : "MISSING");
}

void threads_fini(void)
{
	if (g_mtx >= 0) {
		ksceKernelDeleteMutex(g_mtx);
		g_mtx = -1;
	}
}

int threads_list(int pid, PvrThread *uout, int max, int *utotal)
{
	if (pid <= 0 || pid == PID_KERNEL || !uout || max <= 0 || max > PVR_THREADS_MAX)
		return PVR_ERR_ARG;
	if (!p_idlist || !p_tinfo)
		return PVR_ERR_RESOLVE;
	if (g_mtx < 0)
		return PVR_ERR_BUSY;
	unsigned int to = 2 * 1000 * 1000;
	if (ksceKernelLockMutex(g_mtx, 1, &to) < 0)
		return PVR_ERR_BUSY;
	int got = 0, n = 0;
	int total = p_idlist(pid, g_ids, max, &got);    /* fails on a non-process uid */
	int r = total;
	if (total >= 0) {
		if (got < 0)
			got = 0;
		if (got > max)                              /* never trust a count past our buffer */
			got = max;
		r = PVR_OK;
		for (int i = 0; i < got; i++) {
			memset(&g_ti, 0, sizeof(g_ti));
			g_ti.size = sizeof(g_ti);
			if (p_tinfo(g_ids[i], &g_ti) < 0)
				continue;                           /* exited meanwhile */
			memset(&g_t, 0, sizeof(g_t));
			g_t.uid = g_ids[i];
			g_t.status = g_ti.status;
			g_t.prio = g_ti.currentPriority;
			g_t.init_prio = g_ti.initPriority;
			g_t.affinity = (uint32_t)g_ti.currentCpuAffinityMask;
			g_t.cpu = g_ti.lastExecutedCpuId;
			g_t.stack = (uint32_t)(uintptr_t)g_ti.stack;
			g_t.stack_size = g_ti.stackSize;
			g_t.wait_type = g_ti.waitType;
			g_t.preempt = g_ti.intrPreemptCount + g_ti.threadPreemptCount;
			g_t.run_us = g_ti.runClocks;
			memcpy(g_t.name, g_ti.name, sizeof(g_t.name) - 1);
			if (ksceKernelMemcpyKernelToUser(&uout[n], &g_t, sizeof(g_t)) < 0) {
				r = PVR_ERR_COPY;
				break;
			}
			n++;
		}
		if (r == PVR_OK && utotal && ksceKernelMemcpyKernelToUser(utotal, &total, sizeof(total)) < 0)
			r = PVR_ERR_COPY;
		if (r == PVR_OK)
			r = n;
	}
	ksceKernelUnlockMutex(g_mtx, 1);
	return r;
}
