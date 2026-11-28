/* sysinfo.c - read-only device facts: `sysinfo`, `storage`, `wifi`, `battery`, `modules`.
 * PRIVACY: never prints a serial, PSN/account id, MAC/BSSID, SSID or any other identifier.
 * Everything optional is runtime-resolved or imp_ok()-guarded and NULL-checked; a missing piece prints
 * n/a / -1. UNVERIFIED ON HARDWARE (host-tested helpers only): model code, devinfo of imc0/uma0, card-type
 * probe, netctl channel/RSSI, module list contents.
 * Ext-command convention: return text length, "err ..." = one line, -2 = not ours. */
#include <psp2/appmgr.h>
#include <psp2/io/fcntl.h>
#include <psp2/io/stat.h>
#include <psp2/kernel/clib.h>
#include <psp2/kernel/modulemgr.h>
#include <psp2/kernel/processmgr.h>
#include <psp2/kernel/sysmem.h>
#include <psp2/kernel/threadmgr.h>
#include <psp2/net/netctl.h>
#include <psp2/power.h>
#include "user.h"
#include "sysinfo_util.h"

static int sp(char *out, int cap, int n, const char *fmt, ...) __attribute__((format(printf, 4, 5)));
static int sp(char *out, int cap, int n, const char *fmt, ...)
{
	if (n >= cap - 1)
		return n;
	__builtin_va_list ap;
	__builtin_va_start(ap, fmt);
	int r = sceClibVsnprintf(out + n, cap - n, fmt, ap);
	__builtin_va_end(ap);
	return r < 0 ? n : (r >= cap - n ? cap - 1 : n + r);
}

static int exists(const char *p)
{
	SceIoStat st;
	return sceIoGetstat(p, &st) >= 0;
}

/* Real (kernel boot parameter) firmware words; 0 = unknown. -1 = kernel module too old. */
static int kfw(uint32_t v[2])
{
	static uint32_t k[2];
	v[0] = v[1] = 0;
	if (!imp_ok((const void *)pvrFwInfo))
		return -1;
	if (pvrFwInfo(k) >= 0) {
		v[0] = si_fw_ok(k[0]) ? k[0] : 0;
		v[1] = si_fw_ok(k[1]) ? k[1] : 0;
	}
	return 0;
}

static uint32_t ufw(void)
{
	SceKernelSystemSwVersion sv;
	sceClibMemset(&sv, 0, sizeof(sv));
	sv.size = sizeof(sv);
	return imp_ok((const void *)sceKernelGetSystemSwVersion) && sceKernelGetSystemSwVersion(&sv) >= 0 ? sv.version : 0;
}

static void fwstr(uint32_t v, char out[8])
{
	if (v)
		si_fw(v, out);
	else
		sceClibSnprintf(out, 8, "n/a");
}

static int cmd_sysinfo(char *out, int cap)
{
	int model = imp_ok((const void *)sceKernelGetModelForCDialog) ? sceKernelGetModelForCDialog() : -1;
	uint32_t uv = ufw(), kv[2];
	char fw[8], fk[8];
	fwstr(uv, fw);
	kfw(kv);
	fwstr(kv[0], fk);                    /* user land is spoofed by HENkaku; the kernel boot params are not */
	long long up = imp_ok((const void *)sceKernelGetSystemTimeWide) ? (long long)sceKernelGetSystemTimeWide() / 1000000 : -1;
	int enso = exists("ur0:tai/boot_config.txt");
	return sp(out, cap, 0, "sysinfo model=%s model_code=0x%x fw_user=%s fw_user_raw=0x%08x fw_kernel=%s "
	          "enso=%s taihen=%s uptime_s=%lld plugin=%s",
	          si_model(model), (unsigned)model, fw, (unsigned)uv, fk,
	          enso ? "yes" : "no", exists("ur0:tai/config.txt") ? "yes" : "no", up, PVR_VERSION);
}

static int cmd_fwreal(char *out, int cap)
{
	uint32_t uv = ufw(), kv[2];
	char fu[8], fk[8], ff[8];
	if (kfw(kv) < 0)
		return sp(out, cap, 0, "err kernel module too old for fwreal (update plusvita_remote_kernel.skprx)");
	if (!kv[0])
		return sp(out, cap, 0, "err fwreal: kernel boot parameters unavailable");
	fwstr(uv, fu);
	fwstr(kv[0], fk);
	fwstr(kv[1], ff);
	return sp(out, cap, 0, "fwreal kernel=%s kernel_raw=0x%08x factory=%s factory_raw=0x%08x user=%s user_raw=0x%08x spoofed=%s",
	          fk, (unsigned)kv[0], ff, (unsigned)kv[1], fu, (unsigned)uv,
	          !uv ? "unknown" : (uv >> 16) != (kv[0] >> 16) ? "yes" : "no");
}

static int cmd_storage(char *out, int cap)
{
	static const char *const dev[] = { "ux0:", "ur0:", "imc0:", "uma0:", "xmc0:", "grw0:" };
	int n = 0, any = 0;
	n = sp(out, cap, n, "storage");
	/* card type probe (UNVERIFIED): raw devices that exist only for that card kind. */
	n = sp(out, cap, n, " ux0_card=%s\n", exists("sdstor0:xmc-lp-ign-userext") ? "official"
	       : exists("sdstor0:gcd-lp-ign-entire") ? "sd2vita" : exists("imc0:") ? "internal" : "unknown");
	if (!imp_ok((const void *)sceAppMgrGetDevInfo))
		return sp(out, cap, n, "err devinfo unavailable");
	for (unsigned i = 0; i < sizeof(dev) / sizeof(dev[0]); i++) {
		uint64_t max = 0, fr = 0;
		if (sceAppMgrGetDevInfo(dev[i], &max, &fr) < 0 || !max)
			continue;
		any = 1;
		n = sp(out, cap, n, "dev=%.4s total=%llu free=%llu used_pct=%d\n", dev[i], (unsigned long long)max,
		       (unsigned long long)fr, si_pct_used(max, fr));
	}
	return any ? n : sp(out, cap, 0, "err no storage device answered");
}

static int cmd_wifi(char *out, int cap)
{
	static int (*get)(int, void *);
	static SceNetCtlInfo ni;
	if (!get)
		get = resolve_or_weak("SceLibNetCtl", 0xC6083AE1, 0xB26D07F3, NULL);
	if (!get)
		return sp(out, cap, 0, "err netctl unavailable");
	int link = -1, dbm = -1, pct = -1, ch = -1;
	char ip[16] = "?", gw[16] = "?";
	sceClibMemset(&ni, 0, sizeof(ni));
	if (get(SCE_NETCTL_INFO_GET_LINK, &ni) >= 0) link = (int)ni.link;
	sceClibMemset(&ni, 0, sizeof(ni));
	if (get(SCE_NETCTL_INFO_GET_RSSI_DBM, &ni) >= 0) dbm = (int)ni.rssi_dbm;
	sceClibMemset(&ni, 0, sizeof(ni));
	if (get(SCE_NETCTL_INFO_GET_RSSI_PERCENTAGE, &ni) >= 0) pct = (int)ni.rssi_percentage;
	sceClibMemset(&ni, 0, sizeof(ni));
	if (get(SCE_NETCTL_INFO_GET_CHANNEL, &ni) >= 0) ch = (int)ni.channel;
	sceClibMemset(&ni, 0, sizeof(ni));
	if (get(SCE_NETCTL_INFO_GET_IP_ADDRESS, &ni) >= 0 && ni.ip_address[0]) { ni.ip_address[15] = 0; sceClibSnprintf(ip, sizeof(ip), "%s", ni.ip_address); }
	sceClibMemset(&ni, 0, sizeof(ni));
	if (get(SCE_NETCTL_INFO_GET_DEFAULT_ROUTE, &ni) >= 0 && ni.default_route[0]) { ni.default_route[15] = 0; sceClibSnprintf(gw, sizeof(gw), "%s", ni.default_route); }
	sceClibMemset(&ni, 0, sizeof(ni));        /* never leave SSID/BSSID-sized data around */
	return sp(out, cap, 0, "wifi link=%d rssi_dbm=%d signal_pct=%d quality=%d channel=%d band=%s ip=%s gateway=%s",
	          link, dbm, pct, si_quality(pct), ch, si_band(ch), ip, gw);
}

#define PW(f) (imp_ok((const void *)(f)) ? (int)(f)() : -1)
static int cmd_battery(char *out, int cap)
{
	int temp = PW(scePowerGetBatteryTemp);
	return sp(out, cap, 0, "battery pct=%d charging=%d low=%d time_min=%d temp_c=%d.%02d volt_mv=%d cycles=%d "
	          "health_pct=%d remain_mah=%d full_mah=%d",
	          PW(scePowerGetBatteryLifePercent), PW(scePowerIsBatteryCharging), PW(scePowerIsLowBattery),
	          PW(scePowerGetBatteryLifeTime), temp / 100, temp < 0 ? 0 : temp % 100,
	          PW(scePowerGetBatteryVolt), PW(scePowerGetBatteryCycleCount), PW(scePowerGetBatterySOH),
	          PW(scePowerGetBatteryRemainCapacity), PW(scePowerGetBatteryFullCapacity));
}

/* Modules loaded in THIS process (SceShell): shows user plugins (*main) and the taiHEN/system stack.
 * Kernel plugins are not visible from user land; the client cross-checks config.txt. */
static int cmd_modules(char *out, int cap)
{
	static SceUID ids[96];
	static SceKernelModuleInfo mi;
	SceSize num = sizeof(ids) / sizeof(ids[0]);
	if (!imp_ok((const void *)sceKernelGetModuleList) || !imp_ok((const void *)sceKernelGetModuleInfo))
		return sp(out, cap, 0, "err module list unavailable");
	if (sceKernelGetModuleList(0xFF, ids, &num) < 0)
		return sp(out, cap, 0, "err module list failed");
	int n = sp(out, cap, 0, "modules count=%u\n", (unsigned)num);
	for (SceSize i = 0; i < num && i < sizeof(ids) / sizeof(ids[0]); i++) {
		sceClibMemset(&mi, 0, sizeof(mi));
		mi.size = sizeof(mi);
		if (sceKernelGetModuleInfo(ids[i], &mi) < 0)
			continue;
		mi.module_name[sizeof(mi.module_name) - 1] = 0;
		si_clean(mi.module_name, sizeof(mi.module_name));
		n = sp(out, cap, n, "module=%s\n", mi.module_name);   /* no path: it can embed user dirs */
	}
	return n;
}

int sysinfo_cmd(int ac, char **av, char *out, int cap)
{
	const char *c = av[0];
	if (!sceClibStrcmp(c, "sysinfo")) return cmd_sysinfo(out, cap);
	if (!sceClibStrcmp(c, "fwreal")) return cmd_fwreal(out, cap);
	if (!sceClibStrcmp(c, "storage")) return cmd_storage(out, cap);
	if (!sceClibStrcmp(c, "wifi")) return cmd_wifi(out, cap);
	if (!sceClibStrcmp(c, "battery")) return cmd_battery(out, cap);
	if (!sceClibStrcmp(c, "modules")) return cmd_modules(out, cap);
	return -2;
}
