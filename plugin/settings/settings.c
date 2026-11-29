/*
 * plusvita_remote_settings.suprx: one on/off row ("Vita Remote") in Settings > Network.
 * Load ONLY under *NPXS10015. UNTESTED ON HARDWARE.
 * Port of the Wi-Fi Turbo Settings page technique (MIT, juanjsebgarcia/vita-turbo-wifi):
 *   - hook sceKernelLoadStartModule in SceSettings; when system_settings_core loads, install:
 *     scePafMiscLoadXmlLayout (splice our <setting_list>), SceRegMgr get/set/info for the private
 *     category /CONFIG/PVREMOTE, scePafToplevelGetText (title/hint ids -> UTF-16).
 *   - Row titles/hints are STRING IDS resolved by the GetText hook, never literal text
 *     (literal titles crashed Settings, C2-12828-1).
 * Fail closed: any hook that fails to install -> every hook already installed is released, so
 * the page simply does not appear. The row creates/deletes ux0:data/pvremote/enabled (+ its ur0 mirror for
 * the overlay module). Off applies at once (the running plugin shuts itself down); on needs a restart.
 * Control panel: info rows (buttons with no handler, Wi-Fi Turbo's read-only row) whose titles are
 * built from ux0:data/pvremote/status.txt, re-read when the page XML loads and when the first info
 * row is drawn; missing file -> "unavailable". FTP / Stay awake / Restart rows append a whitelisted
 * line to cmd.txt (pvstatus.h), consumed by the plugin's status.c; they write nothing while the
 * status is unavailable (plugin not running), so no command can be left for a later boot.
 */
#include <psp2/kernel/modulemgr.h>
#include <psp2/kernel/processmgr.h>
#include <psp2/io/fcntl.h>
#include <psp2/io/stat.h>
#include <taihen.h>
#include "../pvstatus.h"

#define ENABLED_FILE "ux0:data/pvremote/enabled"
#define OVL_OFF_FILE "ux0:data/pvremote/overlay.off"   /* present = banner hidden (overlay module checks it) */
#define ENABLED_UR0  "ur0:data/pvremote/enabled"   /* mirror for the overlay module (best effort) */
#define CATEGORY "/CONFIG/PVREMOTE"
#define PAGE_MAX 32768

static int s_eqn(const char *a, const char *b, int n)
{ for (int i = 0; i < n; i++) { if (a[i] != b[i]) return 0; if (!a[i]) return 1; } return 1; }
static int s_len(const char *s) { int n = 0; while (s && s[n]) n++; return n; }
static const char *mem_find(const char *h, int hn, const char *n, int nn)
{ for (int i = 0; i + nn <= hn; i++) { int j = 0; while (j < nn && h[i + j] == n[j]) j++; if (j == nn) return h + i; } return 0; }
static void s_cpy(char *d, const char *s, int n) { for (int i = 0; i < n; i++) d[i] = s[i]; }

static const char PV_GROUP[] =
 "<setting_list id=\"pv_settings\" title=\"pv_t_title\" icon=\"tex_spanner\">"
 "<button id=\"pv_i_addr\" title=\"pv_i_addr\" icon=\"tex_spanner\" hint=\"pv_h_addr\"/>"
 "<button id=\"pv_i_ftp\" title=\"pv_i_ftp\" icon=\"tex_spanner\" hint=\"pv_h_ftp\"/>"
 "<button id=\"pv_i_state\" title=\"pv_i_state\" icon=\"tex_spanner\" hint=\"pv_h_info\"/>"
 "<button id=\"pv_i_crash\" title=\"pv_i_crash\" icon=\"tex_spanner\" hint=\"pv_h_info\"/>"
 "<toggle_switch id=\"pv_enable\" title=\"pv_t_enable\" icon=\"tex_spanner\" hint=\"pv_h_enable\" key=\"" CATEGORY "/enabled\"/>"
 "<toggle_switch id=\"pv_banner\" title=\"pv_t_banner\" icon=\"tex_spanner\" hint=\"pv_h_banner\" key=\"" CATEGORY "/banner\"/>"
 "<toggle_switch id=\"pv_ftp\" title=\"pv_t_ftp\" icon=\"tex_spanner\" hint=\"pv_h_ftpsw\" key=\"" CATEGORY "/ftp\"/>"
 "<list id=\"pv_awake\" title=\"pv_t_awake\" icon=\"tex_spanner\" hint=\"pv_h_awake\" key=\"" CATEGORY "/awake\">"
  "<list_item id=\"pv_aw0\" title=\"pv_l_auto\" value=\"0\"/>"
  "<list_item id=\"pv_aw1\" title=\"pv_l_on\" value=\"1\"/>"
  "<list_item id=\"pv_aw2\" title=\"pv_l_off\" value=\"2\"/>"
 "</list>"
 "<list id=\"pv_restart\" title=\"pv_t_restart\" icon=\"tex_spanner\" hint=\"pv_h_restart\" key=\"" CATEGORY "/restart\">"
  "<list_item id=\"pv_rs0\" title=\"pv_l_no\" value=\"0\"/>"
  "<list_item id=\"pv_rs1\" title=\"pv_l_restart\" value=\"1\"/>"
 "</list>"
 "</setting_list>";

static char g_page[PAGE_MAX];
typedef unsigned short u16;
static u16 g_text[192];

/* ---- status.txt (pvstatus.h), read when the page is built/shown ---- */
static char g_st[PVS_MAX];
static int g_st_n = -1;            /* <0 = unavailable */
static int g_ftp_on, g_awake;      /* last known/selected values for the RegMgr get hook */
static const char *const k_awake[3] = { "auto", "on", "off" };

static int stub_ok(const void *fn);

static void load_status(void)
{
	/* At most one read per second after a good load (the first info row asks on every draw). */
	static SceUInt64 last;
	SceUInt64 now = stub_ok(sceKernelGetProcessTimeWide) ? (SceUInt64)sceKernelGetProcessTimeWide() : 0;
	if (now && last && g_st_n >= 0 && now - last < 1000000u) return;
	last = 0;
	g_st_n = -1;
	SceUID fd = sceIoOpen(PVS_STATUS, SCE_O_RDONLY, 0);
	if (fd < 0) return;
	int n = sceIoRead(fd, g_st, sizeof(g_st));
	sceIoClose(fd);
	char v[8];
	if (n <= 0 || pvs_get(g_st, n, "ver", v, sizeof(v)) <= 0) return;   /* partial/garbage = unavailable */
	if (pvs_get(g_st, n, "state", v, sizeof(v)) > 0 && s_eqn(v, "off", 4)) return;   /* plugin switched off */
	g_st_n = n;
	last = now;
	g_ftp_on = pvs_get(g_st, n, "ftp", v, sizeof(v)) > 0 && !s_eqn(v, "off", 4);
	g_awake = 0;
	pvs_get(g_st, n, "awake", v, sizeof(v));
	for (int i = 0; i < 3; i++) if (s_eqn(v, k_awake[i], 5)) g_awake = i;
}

/* Appends one whitelisted command line; nothing while the plugin is not running. */
static void send_cmd(int id)
{
	if (g_st_n < 0 || id < 0 || id >= PVC_N) return;
	SceUID fd = sceIoOpen(PVS_CMD, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_APPEND, 0666);
	if (fd < 0) return;
	sceIoWrite(fd, pvs_cmds[id], pvs_len(pvs_cmds[id]));
	sceIoWrite(fd, "\n", 1);
	sceIoClose(fd);
}

/* Builds the dynamic text for an info id into b; 0 if id is not an info id. */
static int info_text(const char *id, char *b, int cap)
{
	char ip[20], v[100];
	int n = 0, ok = g_st_n >= 0;
	if (ok) pvs_get(g_st, g_st_n, "ip", ip, sizeof(ip));
#define CAT(s) (n = pvs_cat(b, n, cap, (s)))
#define VAL(k) (pvs_get(g_st, g_st_n, (k), v, sizeof(v)), CAT(v))
	if (s_eqn(id, "pv_i_addr", 10)) {
		load_status();   /* first info row drawn = page shown: refresh */
		ok = g_st_n >= 0;
		if (ok) pvs_get(g_st, g_st_n, "ip", ip, sizeof(ip));
		if (!ok) CAT("Status: unavailable");
		else { CAT("Address: "); CAT(ip); CAT(":"); VAL("port"); }
	} else if (s_eqn(id, "pv_h_addr", 10)) {
		if (!ok) CAT("Plugin off: nothing runs. Enable it below, then restart the console.");
		else { CAT("On the Mac: python3 vita_remote.py ui --ip "); CAT(ip); CAT("  (token: ux0:data/pvremote/token.txt)"); }
	} else if (s_eqn(id, "pv_i_ftp", 9)) {
		if (!ok) CAT("FTP: unavailable");
		else if (!g_ftp_on) CAT("FTP: off");
		else { CAT("FTP: "); CAT(ip); CAT(":"); VAL("ftp"); CAT("  user pv"); }
	} else if (s_eqn(id, "pv_h_ftp", 9)) {
		CAT("Login user pv, password = the token (ux0:data/pvremote/token.txt). Turns off after 15 idle min.");
	} else if (s_eqn(id, "pv_i_state", 11)) {
		if (!ok) CAT("unavailable");
		else { CAT("v"); VAL("ver"); CAT("  up "); VAL("up"); CAT("  client "); VAL("client");
		       CAT("  awake "); VAL("awake"); CAT("  batt "); VAL("batt"); CAT("%  install "); VAL("install"); }
	} else if (s_eqn(id, "pv_i_crash", 11)) {
		if (!ok) CAT("unavailable");
		else { CAT("Last crash: "); VAL("crash"); }
	} else if (s_eqn(id, "pv_h_info", 10)) {
		CAT("Read from ux0:data/pvremote/status.txt (written by the plugin every 5 s). Reopen the page to refresh.");
	} else {
		return 0;
	}
#undef CAT
#undef VAL
	return 1;
}

/* id -> UTF-16 (ASCII only); NULL for ids that are not ours */
static const u16 *pv_text(const char *id)
{
	static char dyn[192];
	const char *t = 0;
	if (s_eqn(id, "pv_t_title", 11)) t = "Vita Remote";
	else if (s_eqn(id, "pv_t_enable", 12)) t = "Enable Vita Remote";
	else if (s_eqn(id, "pv_h_enable", 12)) t = "Off: nothing runs (no server, FTP, stay-awake or banner). Turning off applies immediately; turning on needs a console restart.";
	else if (s_eqn(id, "pv_t_banner", 12)) t = "Show on-screen banner";
	else if (s_eqn(id, "pv_h_banner", 12)) t = "The top-left \"remote control enabled\" notice. Off hides it; the plugin keeps running.";
	else if (s_eqn(id, "pv_t_ftp", 9)) t = "FTP server";
	else if (s_eqn(id, "pv_h_ftpsw", 11)) t = "Starts/stops the plugin's FTP server (default port 2121). Needs the plugin running.";
	else if (s_eqn(id, "pv_t_awake", 11)) t = "Stay awake";
	else if (s_eqn(id, "pv_h_awake", 11)) t = "Auto: while a client is connected (+5 min). Always: until set back. Never: normal auto-sleep.";
	else if (s_eqn(id, "pv_l_auto", 10)) t = "Auto";
	else if (s_eqn(id, "pv_l_on", 8)) t = "Always";
	else if (s_eqn(id, "pv_l_off", 9)) t = "Never";
	else if (s_eqn(id, "pv_t_restart", 13)) t = "Restart console";
	else if (s_eqn(id, "pv_h_restart", 13)) t = "Choose Restart now to cold-restart the Vita within a second (refused while an install runs).";
	else if (s_eqn(id, "pv_l_no", 8)) t = "-";
	else if (s_eqn(id, "pv_l_restart", 13)) t = "Restart now";
	else if (info_text(id, dyn, sizeof(dyn))) t = dyn;
	if (!t) return 0;
	int n = 0;
	while (t[n] && n < (int)(sizeof(g_text) / sizeof(g_text[0])) - 1) { g_text[n] = (u16)(unsigned char)t[n]; n++; }
	g_text[n] = 0;
	return g_text;
}

static SceUID h_load = -1, h_xml = -1, h_get = -1, h_set = -1, h_info = -1, h_text = -1;
static tai_hook_ref_t r_load, r_xml, r_get, r_set, r_info, r_text;
static int g_installed;

static int is_pv(const char *cat) { return cat && s_eqn(cat, CATEGORY, sizeof(CATEGORY)); }

static int xml_hook(void *out, void *buf, int size, void *a4)
{
	const char *s = (const char *)buf;
	if (s && size > 0 && size < PAGE_MAX - (int)sizeof(PV_GROUP) &&
	    mem_find(s, size, "plugin=\"network_settings_plugin\"", 32)) {
		const char *ins = 0, *p = s;
		for (;;) {   /* last </setting_list> = the page's own closing tag */
			const char *f = mem_find(p, size - (int)(p - s), "</setting_list>", 15);
			if (!f) break;
			ins = f; p = f + 15;
		}
		if (ins) {
			int head = (int)(ins - s), gl = (int)sizeof(PV_GROUP) - 1;
			s_cpy(g_page, s, head);
			s_cpy(g_page + head, PV_GROUP, gl);
			s_cpy(g_page + head + gl, ins, size - head);
			buf = g_page; size += gl;
			load_status();   /* page built: refresh the info rows */
		}
	}
	return TAI_CONTINUE(int, r_xml, out, buf, size, a4);
}

static int get_hook(const char *cat, const char *name, int *val)
{
	if (is_pv(cat) && val) {
		SceIoStat st;
		*val = 0;
		if (name && s_eqn(name, "enabled", 8)) *val = sceIoGetstat(ENABLED_FILE, &st) >= 0;
		else if (name && s_eqn(name, "banner", 7)) *val = sceIoGetstat(OVL_OFF_FILE, &st) < 0;
		else if (name && s_eqn(name, "ftp", 4)) *val = g_ftp_on;
		else if (name && s_eqn(name, "awake", 6)) *val = g_awake;
		return 0;
	}
	return TAI_CONTINUE(int, r_get, cat, name, val);
}

static int set_hook(const char *cat, const char *name, int v)
{
	if (is_pv(cat)) {
		if (name && s_eqn(name, "enabled", 8)) {
			if (v) {
				sceIoMkdir("ux0:data/pvremote", 0777);   /* exists already -> harmless error */
				SceUID fd = sceIoOpen(ENABLED_FILE, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_TRUNC, 0666);
				if (fd >= 0) sceIoClose(fd);
				sceIoMkdir("ur0:data/pvremote", 0777);
				fd = sceIoOpen(ENABLED_UR0, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_TRUNC, 0666);
				if (fd >= 0) sceIoClose(fd);
			} else {   /* the running plugin sees this within ~4 s and stops everything (user/onoff.c) */
				sceIoRemove(ENABLED_FILE);
				sceIoRemove(ENABLED_UR0);
			}
		} else if (name && s_eqn(name, "banner", 7)) {
			if (v) sceIoRemove(OVL_OFF_FILE);
			else {
				sceIoMkdir("ux0:data/pvremote", 0777);
				SceUID fd = sceIoOpen(OVL_OFF_FILE, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_TRUNC, 0666);
				if (fd >= 0) sceIoClose(fd);
			}
		} else if (name && s_eqn(name, "ftp", 4)) {
			send_cmd(v ? PVC_FTP_ON : PVC_FTP_OFF);
			if (g_st_n >= 0) g_ftp_on = v != 0;
		} else if (name && s_eqn(name, "awake", 6) && v >= 0 && v <= 2) {
			send_cmd(PVC_AWAKE_AUTO + v);
			if (g_st_n >= 0) g_awake = v;
		} else if (name && s_eqn(name, "restart", 8) && v == 1) {
			send_cmd(PVC_RESTART);
		}
		return 0;
	}
	return TAI_CONTINUE(int, r_set, cat, name, v);
}

typedef struct { int size; const char *name; int type; int unk; } keys_info;
static int info_hook(const char *cat, void *info, int unk)
{
	if (is_pv(cat)) {
		keys_info *ki = (keys_info *)info;
		if (ki) ki->type = 0x00040000;   /* int */
		return 0;
	}
	return TAI_CONTINUE(int, r_info, cat, info, unk);
}

static void *text_hook(void *arg, char **msg)
{
	if (msg && *msg && s_eqn(*msg, "pv_", 3)) { const u16 *t = pv_text(*msg); if (t) return (void *)t; }
	return TAI_CONTINUE(void *, r_text, arg, msg);
}

static void release_ui(void)
{
	if (h_text >= 0) { taiHookRelease(h_text, r_text); h_text = -1; }
	if (h_info >= 0) { taiHookRelease(h_info, r_info); h_info = -1; }
	if (h_set >= 0)  { taiHookRelease(h_set, r_set);   h_set = -1; }
	if (h_get >= 0)  { taiHookRelease(h_get, r_get);   h_get = -1; }
	if (h_xml >= 0)  { taiHookRelease(h_xml, r_xml);   h_xml = -1; }
}

/* sceKernelLoadStartModule as SceSettings imports it: SIX args (HENkaku user.c) */
static SceUID load_hook(const char *path, SceSize args, void *argp, int flags, void *option, int *status)
{
	SceUID ret = TAI_CONTINUE(SceUID, r_load, path, args, argp, flags, option, status);
	if (!g_installed && path && mem_find(path, s_len(path), "system_settings_core", 20)) {
		g_installed = 1;
		h_xml  = taiHookFunctionImport(&r_xml, "SceSettings", 0x3D643CE8, 0x19FE55A8, xml_hook);
		h_get  = taiHookFunctionImport(&r_get, "SceSystemSettingsCore", 0xC436F916, 0x16DDF3DC, get_hook);
		h_set  = taiHookFunctionImport(&r_set, "SceSystemSettingsCore", 0xC436F916, 0xD72EA399, set_hook);
		h_info = taiHookFunctionImport(&r_info, "SceSystemSettingsCore", 0xC436F916, 0x58421DD1, info_hook);
		h_text = taiHookFunctionImport(&r_text, "SceSystemSettingsCore", 0x4D9A9DD0, 0x19CEFDA7, text_hook);
		if (h_xml < 0 || h_get < 0 || h_set < 0 || h_info < 0 || h_text < 0)
			release_ui();   /* partial set would show the row without its text/state: show nothing */
	}
	return ret;
}

/* Weak import connected by the loader? (same test as user/imports.c imp_ok: an unconnected weak
 * stub is "sub r12, pc, #8 ; mov pc, #0"; a connected one starts with an always-executed ARM op).
 * A plain `!fn` test is always false for a stub address. */
static int stub_ok(const void *fn)
{
	const volatile unsigned *w = (const volatile unsigned *)((unsigned)fn & ~1u);
	return fn && !(w[0] == 0xE24FC008u && w[1] == 0xE3A0F000u) && (w[0] >> 28) == 0xEu;
}

int module_start(SceSize argc, const void *args)
{
	(void)argc; (void)args;
	if (!stub_ok(sceIoGetstat) || !stub_ok(sceIoOpen) || !stub_ok(sceIoClose) ||
	    !stub_ok(sceIoRemove) || !stub_ok(sceIoMkdir))
		return SCE_KERNEL_START_NO_RESIDENT;   /* fail closed */
	h_load = taiHookFunctionImport(&r_load, "SceSettings", 0xCAE9ACE6, 0x2DCC4AFA, load_hook);
	if (h_load < 0) { h_load = -1; return SCE_KERNEL_START_NO_RESIDENT; }
	return SCE_KERNEL_START_SUCCESS;
}

int module_stop(SceSize argc, const void *args)
{
	(void)argc; (void)args;
	release_ui();
	if (h_load >= 0) { taiHookRelease(h_load, r_load); h_load = -1; }
	return SCE_KERNEL_STOP_SUCCESS;
}
