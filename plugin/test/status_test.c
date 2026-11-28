/* status_test.c - pvstatus.h parsers + real user/status.c (status.txt writer, cmd.txt whitelist)
 * on the host. Vita paths map under $1 (shim_io.c). Build/run: plugin/test/run.sh */
#include <assert.h>
#include "shim_io.c"
#include "../pvstatus.h"

int imp_ok(const void *fn) { return 1; }
void ulog(const char *fmt, ...) {}
int pvrLogFlush(void) { return 0; }
void *resolve_or_weak(const char *m, uint32_t l, uint32_t n, const void *w) { return NULL; }
static char g_log[512];
static int g_client, g_ftp, g_busy, g_resets;
int server_client(void) { return g_client; }
static int g_locked, g_scans;                 /* g_locked: a client command holds the server lock */
int server_trylock(void) { return !g_locked; }
void server_unlock(void) {}
int ftp_port(void) { return g_ftp; }
const char *awake_mode(void) { return "auto"; }
int awake_active(void) { return 1; }
int install_busy(void) { return g_busy; }
void install_status(char *o, int n) { snprintf(o, n, "idle"); }
int crash_cmd(int ac, char **av, char *o, int cap) { g_scans++; return snprintf(o, cap, "psp2core-1-2-eboot.bin.psp2dmp 9 x\n"); }
void ftp_cmd(int ac, char **av, char *m, int n) { strcat(g_log, "ftp "); strcat(g_log, av[0]); strcat(g_log, ";"); snprintf(m, n, "ok"); }
void awake_cmd(int ac, char **av, char *m, int n) { strcat(g_log, "awake "); strcat(g_log, av[0]); strcat(g_log, ";"); }
int scePowerRequestColdReset(void) { g_resets++; return 0; }
#include "../user/status.c"

static void put(const char *vpath, const char *s)
{
	char b[1024]; FILE *f = fopen(map(vpath, b), "wb"); assert(f); fputs(s, f); fclose(f);
}
static int slurp(const char *vpath, char *out, int cap)
{
	char b[1024]; FILE *f = fopen(map(vpath, b), "rb"); if (!f) return -1;
	int n = (int)fread(out, 1, cap - 1, f); fclose(f); out[n] = 0; return n;
}

int main(int argc, char **argv)
{
	assert(argc == 2);
	snprintf(g_root, sizeof(g_root), "%s", argv[1]);
	char b[1024], v[32];

	/* parsers */
	assert(pvs_cmd_parse("ftp on", 6) == PVC_FTP_ON && pvs_cmd_parse("restart\r", 8) == PVC_RESTART);
	assert(pvs_cmd_parse("awake off", 9) == PVC_AWAKE_OFF);
	assert(pvs_cmd_parse("ftp on unsafe", 13) < 0 && pvs_cmd_parse("ftp o", 5) < 0 && pvs_cmd_parse("", 0) < 0);
	assert(pvs_cmd_parse("restart now", 11) < 0 && pvs_cmd_parse("RESTART", 7) < 0);
	const char *st = "ver=2.0\nip=1.2.3.4\nportx=9\nport=5555\nbad\nftp=off";
	int n = (int)strlen(st);
	assert(pvs_get(st, n, "port", v, sizeof(v)) == 4 && !strcmp(v, "5555"));
	assert(pvs_get(st, n, "ftp", v, sizeof(v)) == 3 && !strcmp(v, "off"));       /* no trailing \n */
	assert(pvs_get(st, n, "ip", v, 4) == 3 && !strcmp(v, "1.2"));                 /* truncated */
	assert(pvs_get(st, n, "bad", v, sizeof(v)) < 0 && !v[0]);
	assert(pvs_get(st, n, "po", v, sizeof(v)) < 0 && pvs_get(st, 7, "ip", v, sizeof(v)) < 0);
	assert(pvs_get("k=a\x01\xffz", 7, "k", v, sizeof(v)) == 2 && !strcmp(v, "az"));
	assert(pvs_cat(v, pvs_cat(v, 0, 6, "abc"), 6, "defg") == 5 && !strcmp(v, "abcde"));

	/* first tick: stale commands from an earlier boot are deleted unrun; status written */
	snprintf(b, sizeof(b), "%s/ux0", g_root); mkdir(b, 0777);
	snprintf(b, sizeof(b), "%s/ux0/data", g_root); mkdir(b, 0777);
	sceIoMkdir(PVS_DIR, 0777);
	put(PVS_CMD, "restart\n");
	status_tick();
	assert(g_resets == 0 && slurp(PVS_CMD, b, sizeof(b)) < 0);
	assert((n = slurp(PVS_STATUS, b, sizeof(b))) > 0);
	assert(pvs_get(b, n, "ver", v, sizeof(v)) > 0 && !strcmp(v, PVR_VERSION));
	assert(pvs_get(b, n, "state", v, sizeof(v)) > 0 && !strcmp(v, "on"));
	assert(pvs_get(b, n, "ip", v, sizeof(v)) == 1 && !strcmp(v, "?"));            /* no NetCtl */
	assert(pvs_get(b, n, "port", v, sizeof(v)) > 0 && !strcmp(v, "5555"));
	assert(pvs_get(b, n, "ftp", v, sizeof(v)) > 0 && !strcmp(v, "off"));
	assert(pvs_get(b, n, "crash", v, sizeof(v)) > 0 && !strcmp(v, "psp2core-1-2-eboot.bin.psp2dmp"));
	assert(pvs_get(b, n, "up", v, sizeof(v)) > 0 && pvs_get(b, n, "awake", v, sizeof(v)) > 0);

	/* whitelist: junk and near-misses dropped, valid lines run in order, restart last */
	put(PVS_CMD, "ftp on unsafe\nrm -rf ux0:\nftp on\nawake off\r\nrestart\nawake on\n");
	g_busy = 1;
	status_tick();
	assert(!strcmp(g_log, "ftp on;awake off;awake on;") && g_resets == 0);       /* busy: refused */
	assert(slurp(PVS_CMD, b, sizeof(b)) < 0 && slurp(PVS_CMD_WORK, b, sizeof(b)) < 0);
	g_busy = 0; put(PVS_CMD, "restart\n"); status_tick();
	assert(g_resets == 1);

	/* deferred while a client command holds the server lock (no race with its ftp/awake/crash
	 * calls), run once it is free; a connected-but-idle client no longer blocks Settings commands */
	g_log[0] = 0; g_locked = 1; put(PVS_CMD, "ftp off\n");
	int scans = g_scans; last_scan = 0;
	status_tick();
	assert(!g_log[0] && slurp(PVS_CMD, b, sizeof(b)) > 0 && g_scans == scans);  /* no crash scan either */
	g_locked = 0; g_client = 1; status_tick();
	assert(!strcmp(g_log, "ftp off;") && g_scans == scans + 1);
	g_client = 0;

	/* oversized file: only the first PVS_CMD_MAX bytes are read, no overflow */
	memset(b, 'x', 600); b[600] = 0; put(PVS_CMD, b); status_tick();

	/* change detection: ftp state change is written immediately */
	g_ftp = 2121; status_tick();
	n = slurp(PVS_STATUS, b, sizeof(b));
	assert(pvs_get(b, n, "ftp", v, sizeof(v)) > 0 && !strcmp(v, "2121"));
	/* switched off: minimal status (Settings shows "off"), pending commands dropped unrun */
	put(PVS_CMD, "restart\n");
	status_off();
	n = slurp(PVS_STATUS, b, sizeof(b));
	assert(pvs_get(b, n, "state", v, sizeof(v)) > 0 && !strcmp(v, "off") && pvs_get(b, n, "ip", v, sizeof(v)) < 0);
	assert(slurp(PVS_CMD, b, sizeof(b)) < 0 && g_resets == 1);
	printf("status_test: OK\n");
	return 0;
}
