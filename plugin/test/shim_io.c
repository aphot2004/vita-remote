/* shim_io.c - host (macOS/POSIX) stand-ins for the VitaSDK calls the user
 * module makes, so the real sources can be compiled and run on the Mac.
 * Any "dev:..." path maps to $ROOT/dev/... ; threads are pthreads. */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>
/* macOS defines st_mtime etc. as macros; the Vita SceIoStat uses the names. */
#undef st_atime
#undef st_mtime
#undef st_ctime

#include "../user/user.h"

static char g_root[512];

static const char *map(const char *p, char *buf)
{
	const char *c = strchr(p, ':');
	if (c && c - p < 8 && !memchr(p, '/', (size_t)(c - p))) {
		snprintf(buf, 1024, "%s/%.*s/%s", g_root, (int)(c - p), p, c + 1);
		return buf;
	}
	return p;
}

SceUID sceIoOpen(const char *p, int f, int m)
{
	char b[1024];
	int fl = (f & 3) == SCE_O_RDONLY ? O_RDONLY : O_WRONLY;
	if (f & SCE_O_CREAT) fl |= O_CREAT;
	if (f & SCE_O_TRUNC) fl |= O_TRUNC;
	if (f & SCE_O_APPEND) fl |= O_APPEND;
	int fd = open(map(p, b), fl, m);
	return fd < 0 ? -1 : fd;
}
int sceIoClose(SceUID fd) { return close(fd); }
int sceIoRead(SceUID fd, void *b, SceSize n) { return (int)read(fd, b, n); }
int sceIoWrite(SceUID fd, const void *b, SceSize n) { return (int)write(fd, b, n); }
SceOff sceIoLseek(SceUID fd, SceOff o, int w) { return lseek(fd, o, w == SCE_SEEK_END ? SEEK_END : SEEK_SET); }
int sceIoMkdir(const char *p, int m) { char b[1024]; return mkdir(map(p, b), 0777); }
int sceIoRemove(const char *p) { char b[1024]; return unlink(map(p, b)); }
int sceIoRmdir(const char *p) { char b[1024]; return rmdir(map(p, b)); }
int sceIoRename(const char *a, const char *b)
{
	char x[1024], y[1024];
	return rename(map(a, x), map(b, y));
}

static void fill_stat(const struct stat *st, SceIoStat *s)
{
	memset(s, 0, sizeof(*s));
	s->st_mode = S_ISDIR(st->st_mode) ? 0x1000 : 0x2000;
	s->st_size = st->st_size;
	struct tm tm;
	gmtime_r(&st->st_mtimespec.tv_sec, &tm);
	s->st_mtime.year = (unsigned short)(tm.tm_year + 1900);
	s->st_mtime.month = (unsigned short)(tm.tm_mon + 1);
	s->st_mtime.day = (unsigned short)tm.tm_mday;
	s->st_mtime.hour = (unsigned short)tm.tm_hour;
	s->st_mtime.minute = (unsigned short)tm.tm_min;
	s->st_mtime.second = (unsigned short)tm.tm_sec;
}

int sceIoGetstat(const char *p, SceIoStat *s)
{
	char b[1024];
	struct stat st;
	if (stat(map(p, b), &st) < 0)
		return -1;
	fill_stat(&st, s);
	return 0;
}

static struct { DIR *d; char path[1024]; } g_dirs[64];
static pthread_mutex_t g_dir_mtx = PTHREAD_MUTEX_INITIALIZER;

SceUID sceIoDopen(const char *p)
{
	char b[1024];
	const char *m = map(p, b);
	DIR *d = opendir(m);
	if (!d)
		return -1;
	pthread_mutex_lock(&g_dir_mtx);
	for (int i = 0; i < 64; i++)
		if (!g_dirs[i].d) {
			g_dirs[i].d = d;
			snprintf(g_dirs[i].path, sizeof(g_dirs[i].path), "%s", m);
			pthread_mutex_unlock(&g_dir_mtx);
			return i;
		}
	pthread_mutex_unlock(&g_dir_mtx);
	closedir(d);
	return -1;
}
int sceIoDread(SceUID d, SceIoDirent *e)
{
	struct dirent *de = readdir(g_dirs[d].d);
	if (!de)
		return 0;
	memset(e, 0, sizeof(*e));
	snprintf(e->d_name, sizeof(e->d_name), "%s", de->d_name);
	char full[2048];
	struct stat st;
	snprintf(full, sizeof(full), "%s/%s", g_dirs[d].path, de->d_name);
	if (stat(full, &st) == 0)
		fill_stat(&st, &e->d_stat);
	else
		e->d_stat.st_mode = de->d_type == DT_DIR ? 0x1000 : 0x2000;
	return 1;
}
int sceIoDclose(SceUID d)
{
	closedir(g_dirs[d].d);
	pthread_mutex_lock(&g_dir_mtx);
	g_dirs[d].d = NULL;
	pthread_mutex_unlock(&g_dir_mtx);
	return 0;
}

int sceClibSnprintf(char *d, SceSize n, const char *f, ...)
{
	va_list ap;
	va_start(ap, f);
	int r = vsnprintf(d, n, f, ap);
	va_end(ap);
	return r;
}
int sceClibMemcmp(const void *a, const void *b, SceSize n) { return memcmp(a, b, n); }
int sceClibVsnprintf(char *d, SceSize n, const char *f, va_list ap) { return vsnprintf(d, n, f, ap); }
int sceClibStrncmp(const char *a, const char *b, SceSize n) { return strncmp(a, b, n); }
SceSize sceClibStrnlen(const char *s, SceSize n) { return (SceSize)strnlen(s, n); }
void *sceClibMemcpy(void *d, const void *s, SceSize n) { return memcpy(d, s, n); }
void *sceClibMemset(void *d, int c, SceSize n) { return memset(d, c, n); }
static int g_shim_ticks;
int sceKernelPowerTick(int t) { (void)t; g_shim_ticks++; return 0; }
/* memblocks: malloc-backed; g_shim_alloc_fail makes the next allocation fail */
static void *g_mb[8];
static int g_shim_alloc_fail, g_shim_live_blocks;
SceUID sceKernelAllocMemBlock(const char *n, int t, SceSize s, void *o)
{
	if (g_shim_alloc_fail) { g_shim_alloc_fail = 0; return (int)0x80020190; }
	for (int i = 0; i < 8; i++)
		if (!g_mb[i]) { g_mb[i] = malloc(s); g_shim_live_blocks++; return i; }
	return -1;
}
int sceKernelGetMemBlockBase(SceUID b, void **p) { if (b < 0 || b >= 8 || !g_mb[b]) return -1; *p = g_mb[b]; return 0; }
int sceKernelFreeMemBlock(SceUID b)
{
	if (b < 0 || b >= 8 || !g_mb[b]) return -1;
	free(g_mb[b]); g_mb[b] = NULL; g_shim_live_blocks--; return 0;
}
/* power: state the tests can set */
static int g_shim_online, g_shim_percent = 50, g_shim_charging, g_shim_suspends;
static SceKernelCallbackFunction g_shim_cb;
int scePowerIsPowerOnline(void) { return g_shim_online; }
int scePowerGetBatteryLifePercent(void) { return g_shim_percent; }
int scePowerIsBatteryCharging(void) { return g_shim_charging; }
int scePowerRequestSuspend(void) { g_shim_suspends++; return 0; }
int sceKernelCreateCallback(const char *n, unsigned int a, SceKernelCallbackFunction f, void *arg) { g_shim_cb = f; return 1; }
int sceKernelDeleteCallback(SceUID cb) { g_shim_cb = NULL; return 0; }
int scePowerRegisterCallback(SceUID cb) { return 0; }
int scePowerUnregisterCallback(SceUID cb) { return 0; }
int sceKernelDelayThreadCB(SceUInt us) { usleep(us); return 0; }
int sceKernelDelayThread(SceUInt us) { usleep(us); return 0; }
int64_t sceKernelGetProcessTimeWide(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (int64_t)ts.tv_sec * 1000000 + ts.tv_nsec / 1000;
}

/* ---- threads ---- */
static struct {
	int used;
	SceKernelThreadEntry fn;
	pthread_t th;
	volatile int done;
	SceSize argc;
	int prio;
	char argv[16];          /* copied like the Vita does (thread-stack copy) */
} g_shth[16];

static void *thread_tramp(void *arg)
{
	int i = (int)(intptr_t)arg;
	g_shth[i].fn(g_shth[i].argc, g_shth[i].argc ? g_shth[i].argv : NULL);
	g_shth[i].done = 1;
	return NULL;
}
SceUID sceKernelCreateThread(const char *n, SceKernelThreadEntry e, int p, int s, int a, int c, void *o)
{
	for (int i = 0; i < 16; i++)
		if (!g_shth[i].used) {
			g_shth[i].used = 1;
			g_shth[i].fn = e;
			g_shth[i].prio = p;
			g_shth[i].done = 0;
			return i;
		}
	return -1;
}
int sceKernelStartThread(SceUID t, SceSize a, void *p)
{
	g_shth[t].argc = a <= sizeof(g_shth[t].argv) ? a : 0;
	if (g_shth[t].argc)
		memcpy(g_shth[t].argv, p, a);
	return pthread_create(&g_shth[t].th, NULL, thread_tramp, (void *)(intptr_t)t) ? -1 : 0;
}
int sceKernelWaitThreadEnd(SceUID t, int *s, SceUInt *to)
{
	int64_t end = sceKernelGetProcessTimeWide() + (to ? *to : 1000000000);
	while (!g_shth[t].done) {
		if (sceKernelGetProcessTimeWide() > end)
			return -1;
		usleep(1000);
	}
	pthread_join(g_shth[t].th, NULL);
	return 0;
}
int sceKernelDeleteThread(SceUID t) { g_shth[t].used = 0; return 0; }
