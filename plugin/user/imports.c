/* imports.c - functions resolved at runtime, by module name + library NID +
 * function NID (taiGetModuleExportFunc), so the module never holds a link-time
 * import of a library that might not be loaded in SceShell yet.
 * NIDs: vita-headers db/360 (SceNet.yml, SceSysmodule.yml, ScePromoterUtil.yml). */
#include <psp2/sysmodule.h>
#include <taihen.h>
#include "user.h"

PvrNet g_net;

int imp_ok(const void *fn)
{
	if (!fn)
		return 0;
	const volatile uint32_t *w = (const volatile uint32_t *)((uintptr_t)fn & ~(uintptr_t)1);
	/* Unconnected weak stub left by the loader: "sub r12, pc, #8 ; mov pc, #0". */
	if (w[0] == 0xE24FC008u && w[1] == 0xE3A0F000u)
		return 0;
	/* A connected stub starts with an always-executed ARM instruction (movw or
	 * mov r12 for a syscall). The raw, never-processed placeholder starts with a
	 * small flags word (0x8 / 0x10000) followed by NIDs - reject that too. */
	return (w[0] >> 28) == 0xEu;
}

static int resolve(const char *mod, uint32_t lib, uint32_t nid, void *out)
{
	uintptr_t f = 0;
	if (taiGetModuleExportFunc(mod, lib, nid, &f) < 0 || !f)
		return -1;
	*(uintptr_t *)out = f;
	return 0;
}

/* Runtime lookup first; else the weak link-time import, but only if the loader
 * actually connected it; else NULL. */
void *resolve_or_weak(const char *mod, uint32_t lib, uint32_t nid, const void *weak)
{
	void *f = NULL;
	if (resolve(mod, lib, nid, &f) == 0)
		return f;
	return imp_ok(weak) ? (void *)weak : NULL;
}

#define LIB_NET 0x6BF8B2A2u
int net_resolve(void)
{
	PvrNet n;
	if (resolve("SceNet", LIB_NET, 0xF084FCE3, &n.socket) ||
	    resolve("SceNet", LIB_NET, 0x1296A94B, &n.bind) ||
	    resolve("SceNet", LIB_NET, 0x7A8DA094, &n.listen) ||
	    resolve("SceNet", LIB_NET, 0x1ADF9BB1, &n.accept) ||
	    resolve("SceNet", LIB_NET, 0x023643B7, &n.recv) ||
	    resolve("SceNet", LIB_NET, 0xE3DD8CD9, &n.send) ||
	    resolve("SceNet", LIB_NET, 0x29822B4D, &n.close) ||
	    resolve("SceNet", LIB_NET, 0x065505CA, &n.setsockopt))
		return -1;
	n.getsockname = g_net.getsockname;
	g_net = n;          /* publish only a complete table */
	return 0;
}

int net_resolve_ftp(void)
{
	int (*g)(int, void *, unsigned int *) = NULL;
	if (resolve("SceNet", LIB_NET, 0x1C66A6DB, &g))       /* sceNetGetsockname */
		return -1;
	g_net.getsockname = g;
	return 0;
}

/* ---- ScePromoterUtil (VPK install) ---- */
#define LIB_SYSMODULE  0x03FCF19Du
#define LIB_PROMOTER   0x31F237B6u
#define PROMOTER_ID    0x80000024u      /* SCE_SYSMODULE_INTERNAL_PROMOTER_UTIL */

static int (*sm_load)(SceSysmoduleInternalModuleId id);
static int (*sm_unload)(SceSysmoduleInternalModuleId id);

static int sysmodule_resolve(void)
{
	if (!sm_load)
		sm_load = resolve_or_weak("SceSysmodule", LIB_SYSMODULE, 0x2399BF45,
		                          (const void *)sceSysmoduleLoadModuleInternal);
	if (!sm_unload)
		sm_unload = resolve_or_weak("SceSysmodule", LIB_SYSMODULE, 0xFF206B19,
		                            (const void *)sceSysmoduleUnloadModuleInternal);
	return (sm_load && sm_unload) ? 0 : -1;
}

static int promoter_resolve(PvrPromoter *p)
{
	PvrPromoter t;
	if (resolve("ScePromoterUtil", LIB_PROMOTER, 0x93451536, &t.init) ||
	    resolve("ScePromoterUtil", LIB_PROMOTER, 0xC95D24A6, &t.exit) ||
	    resolve("ScePromoterUtil", LIB_PROMOTER, 0x86641BC6, &t.promote_rif) ||
	    resolve("ScePromoterUtil", LIB_PROMOTER, 0x49B473F0, &t.get_result))
		return -1;
	*p = t;
	return 0;
}

static int g_promoter_ours;     /* 1 while we hold a load we made ourselves */

int promoter_acquire(PvrPromoter *p)
{
	if (promoter_resolve(p) == 0) {
		/* Someone else (SceShell) has it loaded: their Init/Exit state is not ours. */
		ulog("install: ScePromoterUtil already loaded by another user - refusing");
		return PROMOTER_BUSY;
	}
	if (sysmodule_resolve() < 0) {
		ulog("install: SceSysmodule functions unresolved");
		return -1;
	}
	int r = sm_load(PROMOTER_ID);
	ulog("install: sceSysmoduleLoadModuleInternal(promoter) = 0x%08x", (unsigned)r);
	if (r < 0)
		return -1;
	g_promoter_ours = 1;
	if (promoter_resolve(p) < 0) {
		ulog("install: ScePromoterUtil exports unresolved after load");
		promoter_release();
		return -1;
	}
	return 0;
}

void promoter_release(void)
{
	if (g_promoter_ours && sm_unload) {
		int r = sm_unload(PROMOTER_ID);
		ulog("install: promoter unloaded (0x%08x)", (unsigned)r);
	}
	g_promoter_ours = 0;
}
