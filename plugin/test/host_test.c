/* host_test.c - runs the VPK extractor, path checks, param.sfo parser, SHA-1
 * and head.bin generation from the user module on the Mac, against real zip
 * files made by run.sh. Vita paths "ux0:..." are mapped to $PVR_ROOT/ux0/...
 * Build/run: plugin/test/run.sh */
#include <assert.h>
#include "shim_io.c"

int imp_ok(const void *fn) { return 1; }
void ulog(const char *fmt, ...) { va_list ap; va_start(ap, fmt); vprintf(fmt, ap); va_end(ap); printf("\n"); }
int file_exists(const char *p) { SceIoStat s; return sceIoGetstat(p, &s) == 0; }
int pvrLogFlush(void) { return 0; }
int promoter_acquire(PvrPromoter *p) { return -1; }
void promoter_release(void) {}
void status_tick(void) {}
static volatile int g_off, g_off_shut = -1, g_off_status;
int onoff_tick(void) { return g_off; }
void onoff_shutdown(int from_awake) { g_off_shut = from_awake; }
void onoff_mirror(int on) {}
void status_off(void) { g_off_status++; }
void popup_start(const char *p) {}
void popup_stop(void) {}

#include "../user/unzip.c"
#include "../user/install.c"
#include "../user/sha1.c"
#include "../user/awake.c"

static uint8_t g_work[UNZIP_WORK];

static int extract(const char *zip, char *err)
{
	char vz[300]; UnzipProgress pr; volatile int cancel = 0;
	snprintf(vz, sizeof(vz), "ux0:%s", zip);
	remove_pkg_dir();
	sceIoMkdir("ux0:temp", 0777);
	sceIoMkdir(PKG_DIR, 0777);
	err[0] = 0;
	return unzip_all(vz, PKG_DIR, g_work, &pr, &cancel, err, 96);
}

static void hex(const uint8_t *d, int n, char *o) { for (int i = 0; i < n; i++) sprintf(o + 2 * i, "%02x", d[i]); }

int main(int argc, char **argv)
{
	assert(argc == 2);
	snprintf(g_root, sizeof(g_root), "%s", argv[1]);
	char err[96], h[41];
	uint8_t d[20];

	sha1("abc", 3, d); hex(d, 20, h);
	assert(!strcmp(h, "a9993e364706816aba3e25717850c26c9cd0d89d"));
	sha1("abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq", 56, d); hex(d, 20, h);
	assert(!strcmp(h, "84983e441c3bd26ebaae4aa1f95129e5e54670f1"));

	assert(name_ok("a/b.txt", 7) && name_ok("dir/", 4) && name_ok("sce_sys/param.sfo", 17));
	assert(!name_ok("../x", 4) && !name_ok("a/../x", 6) && !name_ok("/abs", 4) && !name_ok("a//b", 4));
	assert(!name_ok("a\\b", 3) && !name_ok("ux0:x", 5) && !name_ok("./x", 3) && !name_ok("..", 2));
	assert(path_ok("ux0:data/x.vpk") && path_ok("ux0:a.VPK"));
	assert(!path_ok("ur0:data/x.vpk") && !path_ok("ux0:data/../x.vpk") && !path_ok("ux0:data/x.zip"));
	assert(!path_ok("ux0:da ta/x.vpk") && !path_ok("ux0:.vpk") && !path_ok("ux0:temp/pkg/x.vpk"));
	assert(!path_ok("ux0:Temp/PKG/x.vpk") && !path_ok("ux0:temp//pkg/x.vpk") && path_ok("ux0:temp/pkgx/a.vpk"));

	assert(extract("good.vpk", err) == 0);
	{
		char p[1024]; snprintf(p, sizeof(p), "%s/ux0/temp/pkg/eboot.bin", g_root);
		FILE *f = fopen(p, "rb"); assert(f); fseek(f, 0, SEEK_END); assert(ftell(f) == 300000); fclose(f);
	}
	/* head.bin from template + sfo (expected bytes computed independently by run.sh) */
	char tid[12];
	assert(make_head_bin(g_work, tid) == 0 && !strcmp(tid, "ABCD12345"));
	{
		char a[1024], b[1024], buf[HEAD_MAX];
		FILE *f = fopen(map(HEAD_BIN, a), "rb"); assert(f);
		size_t n = fread(buf, 1, sizeof(buf), f); fclose(f);
		snprintf(b, sizeof(b), "%s/out_head.bin", g_root);
		f = fopen(b, "wb"); assert(f && fwrite(buf, 1, n, f) == n); fclose(f);
	}

	static const struct { const char *zip, *want; } bad[] = {
		{ "evil.vpk", "unsafe path" }, { "abs.vpk", "unsafe path" },
		{ "bomb.vpk", "larger than declared" }, { "crc.vpk", "size/crc" },
		{ "notzip.vpk", "not a zip" }, { "trunc.vpk", "" },
	};
	for (unsigned i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
		int r = extract(bad[i].zip, err);
		printf("%-10s -> %d %s\n", bad[i].zip, r, err);
		assert(r < 0 && strstr(err, bad[i].want));
	}
	/* evil.vpk must not have produced anything outside the package dir */
	{ char p[1024]; snprintf(p, sizeof(p), "%s/ux0/temp/evil", g_root); assert(access(p, F_OK) != 0); }
	remove_pkg_dir();
	{ char p[1024]; snprintf(p, sizeof(p), "%s/ux0/temp/pkg", g_root); assert(access(p, F_OK) != 0); }
	/* stay-awake policy (awake.c); compiled with AWAKE_CAP_US = 2 s */
	char m[128];
	awake_cmd(0, NULL, m, sizeof(m));
	assert(!strncmp(m, "awake mode=auto active=0 sessions=0 grace_s=300 thread=none power=", 66));
	awake_activity();
	assert(!want());                                 /* no session */
	awake_session(AWAKE_MAIN, 1);
	assert(want());
	awake_session(AWAKE_MAIN, -1);
	assert(want());                                  /* 5 min grace */
	g_last_end = now_us() - 299000000ull;
	assert(want());
	g_last_end = now_us() - 301000000ull;
	assert(!want());
	awake_session(AWAKE_MAIN, -1);
	assert(g_sessions == 0 && !want());              /* never negative, no new grace */
	awake_session(AWAKE_FTP, 1);
	assert(want() && g_sessions == 1);
	/* hard cap: no client activity for longer than the cap stops ticking */
	g_last_activity = now_us() - 3000000ull;
	assert(!want() && !strcmp(why_released(), "30 min without client activity"));
	awake_activity();
	assert(want());
	/* charging never releases the hold (hardware: a charging Vita still slept) */
	g_shim_online = 1; g_shim_percent = 60; g_shim_charging = 1;
	assert(want());
	awake_cmd(1, (char *[]){ "status" }, m, sizeof(m));
	assert(strstr(m, "power=ac battery=60 charging=1"));
	g_shim_online = 0;
	/* power button: release; screen back on -> re-arm; resume clears */
	power_cb(0, 0, (int)SCE_POWER_CB_BUTTON_POWER_PRESS, NULL);
	assert(!want());
	power_cb(0, 0, SCE_POWER_CB_APP_RESUMING, NULL);
	assert(want());
	power_cb(0, 0, (int)SCE_POWER_CB_BUTTON_POWER_PRESS, NULL);
	power_cb(0, 0, SCE_POWER_CB_SYSTEM_SUSPEND, NULL);
	assert(!want());
	power_cb(0, 0, SCE_POWER_CB_SYSTEM_RESUME, NULL);
	assert(want());
	awake_session(AWAKE_FTP, -1);
	g_last_end = now_us() - 301000000ull;
	assert(!want());
	/* grace is configurable */
	awake_cmd(2, (char *[]){ "grace", "600" }, m, sizeof(m));
	assert(!strncmp(m, "ok awake", 8) && strstr(m, "grace_s=600") && want());
	awake_cmd(2, (char *[]){ "grace", "3601" }, m, sizeof(m));
	assert(!strncmp(m, "err", 3));
	awake_cmd(1, (char *[]){ "grace" }, m, sizeof(m));
	assert(!strncmp(m, "err", 3));
	awake_cmd(2, (char *[]){ "grace", "0" }, m, sizeof(m));
	assert(!want());                                 /* no grace at all */
	awake_cmd(2, (char *[]){ "grace", "300" }, m, sizeof(m));
	/* on: indefinitely, the inactivity cap does not apply; power button still wins */
	awake_cmd(1, (char *[]){ "on" }, m, sizeof(m));
	assert(!strncmp(m, "ok awake mode=on", 16) && want());
	g_last_activity = now_us() - 3000000ull;
	assert(want());
	power_cb(0, 0, (int)SCE_POWER_CB_BUTTON_POWER_PRESS, NULL);
	assert(!want());
	power_cb(0, 0, SCE_POWER_CB_SYSTEM_RESUME, NULL);
	assert(want());
	awake_cmd(1, (char *[]){ "off" }, m, sizeof(m));
	awake_session(AWAKE_MAIN, 1);
	assert(!want());
	awake_session(AWAKE_MAIN, -1);
	awake_cmd(1, (char *[]){ "onx" }, m, sizeof(m));
	assert(!strncmp(m, "err", 3));
	awake_cmd(1, (char *[]){ "auto" }, m, sizeof(m));
	awake_activity();
	/* thread: ticks while active, requests suspend after a press while ticking */
	awake_start();
	awake_session(AWAKE_MAIN, 1);
	sceKernelDelayThread(1500 * 1000);
	assert(awake_active() && g_shim_ticks >= 1 && !strcmp(awake_info(), "on"));
	awake_cmd(1, (char *[]){ "status" }, m, sizeof(m));
	assert(strstr(m, "thread=ok"));
	g_shim_cb(0, 0, (int)SCE_POWER_CB_BUTTON_POWER_PRESS, NULL);
	sceKernelDelayThread(4500 * 1000);
	assert(!awake_active() && g_shim_suspends == 1);
	g_shim_cb(0, 0, SCE_POWER_CB_SYSTEM_RESUME, NULL);
	int64_t t0 = sceKernelGetProcessTimeWide();
	awake_stop();
	assert(sceKernelGetProcessTimeWide() - t0 < 2500000 && !awake_active());
	awake_session(AWAKE_MAIN, -1);
	/* live off: the awake thread shuts everything down from its own loop, writes the off status
	 * and exits (no tick, no callback left); awake_stop afterwards just reaps it */
	awake_start();
	awake_session(AWAKE_MAIN, 1);
	sceKernelDelayThread(1500 * 1000);
	assert(awake_active());
	int ticks = g_shim_ticks;
	g_off = 1;
	sceKernelDelayThread(1500 * 1000);
	assert(g_off_shut == 1 && g_off_status == 1 && !awake_active());
	assert(!g_shim_cb && g_shim_ticks == ticks);   /* loop left: power callback deleted, no more ticks */
	awake_stop();
	awake_session(AWAKE_MAIN, -1);
	printf("awake OK\n");
	printf("host_test OK\n");
	return 0;
}
