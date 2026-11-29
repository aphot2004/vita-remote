/* server_test.c - compiles the REAL user/server.c + user/stream.c on the Mac with
 * stubbed kernel/apps calls; driver for server_e2e.py:
 *   server_test ROOT PORT   (token = ROOT/ux0/data/pvremote/token.txt)
 * stdin: "sessions" -> "sessions=<awake MAIN count> clients=<server_client()>", "exit". */
#include <assert.h>
#include <signal.h>
#include "shim_io.c"
#include "shim_net.c"

static int g_test_port;
#undef PVR_PORT
#define PVR_PORT g_test_port
#define BOOT_DELAY_US 0
#define AUTH_DEADLINE_US 1500000    /* short, so the slowloris/silent-client tests are fast */
#define SEND_STALL_US 1000000

/* ---- what server.c needs beyond the shared shims ---- */
typedef struct { SceSize size; char versionString[16]; unsigned version, unk; } SceKernelSystemSwVersion;
typedef struct { SceSize size; int size_user, size_cdram, size_phycont; } SceKernelFreeMemorySizeInfo;
enum { SCE_CTRL_SELECT = 1, SCE_CTRL_START = 8, SCE_CTRL_UP = 0x10, SCE_CTRL_RIGHT = 0x20, SCE_CTRL_DOWN = 0x40,
       SCE_CTRL_LEFT = 0x80, SCE_CTRL_LTRIGGER = 0x100, SCE_CTRL_RTRIGGER = 0x200, SCE_CTRL_TRIANGLE = 0x1000,
       SCE_CTRL_CIRCLE = 0x2000, SCE_CTRL_CROSS = 0x4000, SCE_CTRL_SQUARE = 0x8000, SCE_CTRL_PSBUTTON = 0x10000 };
typedef int SceInt32;
int sceKernelGetSystemSwVersion(SceKernelSystemSwVersion *v) { snprintf(v->versionString, 16, "3.73"); return 0; }
int sceKernelGetFreeMemorySize(SceKernelFreeMemorySizeInfo *i) { i->size_user = 1; i->size_cdram = 2; return 0; }
int sceKernelGetRandomNumber(void *b, SceSize n) { memset(b, 7, n); return 0; }
int sceAppMgrDestroyOtherApp(void) { return 0; }
int sceAppMgrLaunchAppByUri(int f, const char *u) { return 0; }
int sceAppMgrGetRunningAppIdListForShell(SceInt32 *ids, int max) { return 0; }
int scePowerRequestStandby(void) { return 0; }
int scePowerRequestColdReset(void) { return 0; }
char *sceClibStrchr(const char *s, int c) { return strchr(s, c); }

static pthread_mutex_t g_mx[4];
static int g_nmx;
SceUID sceKernelCreateMutex(const char *n, SceUInt a, int c, void *o) { pthread_mutex_init(&g_mx[g_nmx], NULL); return g_nmx++; }
int sceKernelDeleteMutex(SceUID m) { return pthread_mutex_destroy(&g_mx[m]); }
int sceKernelLockMutex(SceUID m, int n, unsigned *to) { return pthread_mutex_lock(&g_mx[m]); }
int sceKernelUnlockMutex(SceUID m, int n) { return pthread_mutex_unlock(&g_mx[m]); }
int sceKernelTryLockMutex(SceUID m, int n) { return pthread_mutex_trylock(&g_mx[m]) ? -1 : 0; }

int pvrStick(unsigned p, int h);
void act_set(const char *label) { (void)label; }

/* pvrStick plays a syscall missing from an older kernel module (unconnected stub). */
int imp_ok(const void *fn) { return fn != (const void *)pvrStick; }
void *resolve_or_weak(const char *m, uint32_t l, uint32_t n, const void *w) { return (void *)w; }
void ulog(const char *fmt, ...) { va_list ap; va_start(ap, fmt); fprintf(stderr, "[ulog] "); vfprintf(stderr, fmt, ap); va_end(ap); fprintf(stderr, "\n"); }
void ubootlog(const char *m) { fprintf(stderr, "[boot] %s\n", m); }
void ensure_dirs(void) {}
PvrNet g_net;
int net_resolve(void)
{
	g_net = (PvrNet){ n_socket, n_bind, n_listen, n_accept, n_recv, n_send, n_close, n_setsockopt, 0 };
	return 0;
}
static int g_sess;
void awake_start(void) {}
void awake_session(int w, int d) { if (w == AWAKE_MAIN) g_sess += d; }
void awake_activity(void) {}
const char *awake_info(void) { return "off"; }
void awake_cmd(int ac, char **av, char *m, int l) { snprintf(m, l, "awake mode=auto"); }
int ftp_port(void) { return 0; }
void ftp_cmd(int ac, char **av, char *m, int l) { snprintf(m, l, "ftp state=off"); }
int perf_handles(const char *c) { return 0; }
void perf_cmd(int ac, char **av, char *m, int l) {}
int install_busy(void) { return 0; }
int install_begin(const char *p, int pop, char *e, int el) { snprintf(e, el, "no"); return -1; }
void install_status(char *o, int l) { snprintf(o, l, "idle"); }
int crash_cmd(int ac, char **av, char *o, int c) { return -2; }
int apps_cmd(int ac, char **av, char *o, int c) { return -2; }
int sys_cmd(int ac, char **av, char *o, int c) { return -2; }
int metrics_cmd(int ac, char **av, char *o, int c) { return -2; }
int unlock_cmd(int ac, char **av, char *o, int c) { return -2; }
int inputrec_cmd(int ac, char **av, char *o, int c) { return -2; }
int sysinfo_cmd(int ac, char **av, char *o, int c) { return -2; }
void metrics_cpu(char *o, int c) { snprintf(o, c, "-"); }
void metrics_stop(void) {}
int launch_title(const char *t, int k, const LaunchOps *o) { return 0; }

static volatile unsigned g_vbl;
int pvrStatus(void) { return 0; }
int pvrLogFlush(void) { return 0; }
int pvrLogRead(char *o, int cap, int n) { memcpy(o, "line\n", 5); return 5; }
int pvrFbInfo(int i, PvrFbInfo *f) { memset(f, 0, sizeof(*f)); if (i) return -1; f->vblankcount = g_vbl++; strcpy(f->titleid, "MAIN00000"); return 0; }
int pvrShotBand(int i, int y, int n, void *o) { memset(o, y & 0xFF, PVR_BAND_BYTES); return 0; }
/* btn holds for real so the lock is visibly held across a slow command */
int pvrButtons(unsigned b, int h) { return 0; }
int pvrTouch(int x, int y, int h) { return 0; }
int pvrTouchMulti(const uint32_t *xy, int n, int r, int h) { return 0; }
int pvrStick(unsigned p, int h) { return 0; }

#define g_mb g_stream_mb            /* shim_io.c has its own g_mb */
#include "../user/stream.c"
#undef g_mb
#include "../user/server.c"

int main(int argc, char **argv)
{
	signal(SIGPIPE, SIG_IGN);
	if (argc < 3)
		return 2;
	snprintf(g_root, sizeof(g_root), "%s", argv[1]);
	g_test_port = atoi(argv[2]);
	setvbuf(stdout, NULL, _IOLBF, 0);
	assert(server_start() == 0);
	char line[64];
	while (fgets(line, sizeof(line), stdin)) {
		if (!strncmp(line, "exit", 4))
			break;
		if (!strncmp(line, "sessions", 8))
			printf("sessions=%d clients=%d\n", g_sess, server_client());
	}
	server_stop();
	printf("stopped sessions=%d\n", g_sess);
	return 0;
}
