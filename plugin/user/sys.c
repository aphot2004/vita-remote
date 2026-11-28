/* sys.c - `brightness [get|0-100]`, `overlay [status|on|off]`.
 * Everything is runtime-resolved (taiGetModuleExportFunc) and NULL-checked; nothing is hooked.
 *  brightness: read /CONFIG/DISPLAY brightness via SceRegMgr; set via sceAVConfigSetDisplayBrightness
 *   (range 21..sceAVConfigGetDisplayMaxBrightness), then mirror into the registry so Settings agrees.
 *  overlay [status|on|off]: ux0:data/pvremote/overlay.off hides the optional banner module
 *   (plusvita_remote_overlay.skprx); status also says whether ur0:tai/config.txt loads it.
 * Ext-command convention: return text length, "err ..." = one line, -2 = not ours. */
#include <psp2/kernel/clib.h>
#include <psp2/io/fcntl.h>
#include <psp2/registrymgr.h>
#include <psp2/avconfig.h>
#include "user.h"

#define BR_MIN  21

typedef int (*GetInt)(const char *, const char *, int *);
typedef int (*SetInt)(const char *, const char *, int);

static int sprintn(char *out, int cap, int n, const char *fmt, ...) __attribute__((format(printf, 4, 5)));
static int sprintn(char *out, int cap, int n, const char *fmt, ...)
{
	if (n >= cap - 1)
		return n;
	__builtin_va_list ap;
	__builtin_va_start(ap, fmt);
	int r = sceClibVsnprintf(out + n, cap - n, fmt, ap);
	__builtin_va_end(ap);
	return r < 0 ? n : (r >= cap - n ? cap - 1 : n + r);
}

static int parse_num(const char *s, int max)
{
	int v = 0;
	if (!*s)
		return -1;
	for (; *s; s++) {
		if (*s < '0' || *s > '9' || v > max)
			return -1;
		v = v * 10 + (*s - '0');
	}
	return v > max ? -1 : v;
}

/* Both libs are syscall-backed (kernel modules, so taiGetModuleExportFunc would return unusable
 * kernel addresses): weak stub imports, guarded by imp_ok(). */
static GetInt reg_get(void) { return imp_ok((const void *)sceRegMgrGetKeyInt) ? sceRegMgrGetKeyInt : NULL; }
static SetInt reg_set(void) { return imp_ok((const void *)sceRegMgrSetKeyInt) ? sceRegMgrSetKeyInt : NULL; }

static int cmd_brightness(int ac, char **av, char *out, int cap)
{
	GetInt g = reg_get();
	int max = 0, cur = 0;
	int (*getmax)(int *) = imp_ok((const void *)sceAVConfigGetDisplayMaxBrightness) ? sceAVConfigGetDisplayMaxBrightness : NULL;
	if (getmax && (getmax(&max) < 0 || max <= BR_MIN))
		max = 0;
	int have_cur = g && g("/CONFIG/DISPLAY", "brightness", &cur) >= 0;
	if (ac == 1 || (ac == 2 && sceClibStrncmp(av[1], "get", 4) == 0)) {
		if (!have_cur)
			return sprintn(out, cap, 0, "err brightness registry key unreadable");
		int pct = max > BR_MIN ? (cur - BR_MIN) * 100 / (max - BR_MIN) : -1;
		return sprintn(out, cap, 0, "ok brightness=%d raw=%d max=%d", pct < 0 ? -1 : (pct > 100 ? 100 : pct),
		               cur, max);
	}
	int pct = ac == 2 ? parse_num(av[1], 100) : -1;
	if (pct < 0)
		return sprintn(out, cap, 0, "err usage: brightness [get|0-100]");
	int (*set)(int) = imp_ok((const void *)sceAVConfigSetDisplayBrightness) ? sceAVConfigSetDisplayBrightness : NULL;
	if (!set || max <= BR_MIN)
		return sprintn(out, cap, 0, "err AVConfig brightness functions unavailable");
	int raw = BR_MIN + pct * (max - BR_MIN) / 100;
	int r = set(raw);
	ulog("brightness: %d%% raw=%d -> 0x%08x", pct, raw, (unsigned)r);
	if (r < 0)
		return sprintn(out, cap, 0, "err brightness 0x%08x", (unsigned)r);
	SetInt s = reg_set();
	if (s && have_cur)
		s("/CONFIG/DISPLAY", "brightness", raw);        /* best effort: keeps Settings in sync */
	return sprintn(out, cap, 0, "ok brightness=%d raw=%d", pct, raw);
}

#define OVL_OFF  PVR_DIR "/overlay.off"
#define OVL_SKPRX "plusvita_remote_overlay.skprx"

/* 1 if an uncommented line of ur0:tai/config.txt names the overlay module (first 8 KB). */
static int overlay_configured(void)
{
	static char b[8193];
	SceUID fd = sceIoOpen("ur0:tai/config.txt", SCE_O_RDONLY, 0);
	if (fd < 0)
		return 0;
	int n = sceIoRead(fd, b, sizeof(b) - 1);
	sceIoClose(fd);
	if (n <= 0)
		return 0;
	b[n] = 0;
	for (char *l = b; l && *l; ) {
		char *e = sceClibStrchr(l, '\n');
		if (e)
			*e = 0;
		while (*l == ' ' || *l == '\t')
			l++;
		if (*l != '#' && sceClibStrstr(l, OVL_SKPRX))
			return 1;
		l = e ? e + 1 : NULL;
	}
	return 0;
}

static int cmd_overlay(int ac, char **av, char *out, int cap)
{
	const char *a = ac > 1 ? av[1] : "status";
	if (ac > 2 || (sceClibStrncmp(a, "status", 7) && sceClibStrncmp(a, "on", 3) && sceClibStrncmp(a, "off", 4)))
		return sprintn(out, cap, 0, "err usage: overlay [status|on|off]");
	if (!sceClibStrncmp(a, "on", 3) && file_exists(OVL_OFF) && sceIoRemove(OVL_OFF) < 0)
		return sprintn(out, cap, 0, "err cannot remove overlay.off");
	if (!sceClibStrncmp(a, "off", 4) && !file_exists(OVL_OFF)) {
		SceUID fd = sceIoOpen(OVL_OFF, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_TRUNC, 0666);
		if (fd < 0)
			return sprintn(out, cap, 0, "err cannot create overlay.off");
		sceIoClose(fd);
	}
	return sprintn(out, cap, 0, "ok overlay=%s module=%s (banner updates within ~2 s)",
	               file_exists(OVL_OFF) ? "off" : "on", overlay_configured() ? "configured" : "not-in-config");
}

int sys_cmd(int ac, char **av, char *out, int cap)
{
	if (sceClibStrncmp(av[0], "overlay", 8) == 0)
		return cmd_overlay(ac, av, out, cap);
	if (sceClibStrncmp(av[0], "brightness", 11) == 0)
		return cmd_brightness(ac, av, out, cap);
	return -2;
}
