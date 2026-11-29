/* server.c - the TCP line protocol on port 5555 (up to MAX_CLIENTS clients).
 *
 * An accept thread hands each connection to its own low-priority client thread
 * inside SceShell; never on the shell's own threads. Commands of all clients are
 * serialized by one mutex (g_buf and the kernel calls are shared); a stream
 * frame is captured under it and sent outside it, and only one client may stream.
 * Every reply is exactly one line, except `shot` (a "ppm <len>"
 * line + binary) and `log` (a "log <len>" line + text). Lines are bounded.
 * Client sockets are non-blocking and polled against deadlines (same as ftp.c:
 * on fw 3.65 a blocked recv never woke up, SO_RCVTIMEO or not), so a silent or
 * vanished peer cannot hold a slot or g_lock. The listener is recreated whenever
 * accept() fails (Wi-Fi down, suspend), so the server comes back by itself. */
#include <psp2/kernel/clib.h>
#include <stdarg.h>
#include <psp2/kernel/threadmgr.h>
#include <psp2/kernel/processmgr.h>
#include <psp2/kernel/modulemgr.h>
#include <psp2/kernel/sysmem.h>
#include <psp2/kernel/rng.h>
#include <psp2/io/fcntl.h>
#include <psp2/appmgr.h>
#include <psp2/power.h>
#include <psp2common/net.h>
#include <psp2common/ctrl.h>
#include "user.h"

#define LINE_MAX      256
#ifndef AUTH_DEADLINE_US
#define AUTH_DEADLINE_US (8 * 1000 * 1000)    /* total, so a 1-byte/recv trickle cannot hold a slot */
#endif
#define IDLE_TIMEO_US (300 * 1000 * 1000)
#ifndef SEND_STALL_US
#define SEND_STALL_US (5 * 1000 * 1000)       /* send without progress (may hold g_lock: keep short) */
#endif
#define POLL_US       5000
#define ERR_AGAIN     0x80410123u
#ifndef BOOT_DELAY_US
#define BOOT_DELAY_US (5 * 1000 * 1000)
#endif
#define DEFAULT_HOLD  100
#define MAX_CLIENTS   3
#define CLIENT_STACK  0x4000

static SceUID       g_thread = -1;
static volatile int g_stop;
static volatile int g_ls = -1;
static char         g_token[65];
static int          g_auth;     /* 0 = not loaded (refuse everything), 1 = token required, 2 = open mode */
static uint8_t      g_buf[PVR_BAND_BYTES];   /* screenshot band / log text (under g_lock) */

typedef struct Conn {
	int  s;
	int  len;
	int  nb;            /* read_line must not block (streaming) */
	uint64_t dl;        /* absolute deadline (process time us) for the line being read, 0 = none */
	char buf[2 * LINE_MAX];
} Conn;

/* state: 0 free, 1 thread running, 2 thread finished (accept thread reaps it).
 * Only the accept thread moves 0->1 and 2->0; only the client thread moves 1->2. */
typedef struct Slot {
	volatile int state;
	SceUID       th;
	Conn         c;
} Slot;
static Slot         g_slot[MAX_CLIENTS];
/* ponytail: one global lock for every command; a long `launch` (~25 s) stalls the
 * other clients and the stream meanwhile. Split per resource if that bites. */
static SceUID       g_lock = -1;            /* < 0: no mutex -> serve one client only */
static volatile int g_clients;              /* authenticated clients (under g_lock) */

/* live view state (stream.c does the pixels); owned by g_st_owner's thread */
static Conn    *g_st_owner;
static int      g_st_idx, g_st_fps, g_st_fails;
static uint64_t g_st_next;

static void lock(void)   { if (g_lock >= 0) sceKernelLockMutex(g_lock, 1, NULL); }
static void unlock(void) { if (g_lock >= 0) sceKernelUnlockMutex(g_lock, 1); }

/* For other threads (status.c on the awake thread): 1 = holds g_lock (release with
 * server_unlock), 0 = busy. Never blocks. Without a mutex: only while no client is connected. */
int server_trylock(void)
{
	if (g_lock < 0)
		return g_clients == 0;
	return imp_ok((const void *)sceKernelTryLockMutex) && sceKernelTryLockMutex(g_lock, 1) >= 0;
}
void server_unlock(void) { unlock(); }

/* Syscalls added after the first kernel module: with an older skprx still loaded their stubs
 * are unconnected (a call would jump to 0 inside SceShell), so check before every use. */
#define KERNEL_OLD "err kernel module too old for this command (update plusvita_remote_kernel.skprx)"

/* ---- small helpers (no newlib stdio) ---- */

static int str_eq(const char *a, const char *b)
{
	while (*a && *a == *b) { a++; b++; }
	return *a == *b;
}

/* Parse a non-negative decimal integer <= max. Returns -1 on error. */
static int parse_uint(const char *s, int max)
{
	if (!s || !*s)
		return -1;
	int v = 0;
	for (; *s; s++) {
		if (*s < '0' || *s > '9')
			return -1;
		v = v * 10 + (*s - '0');
		if (v > max)
			return -1;
	}
	return v;
}

/* Split line in place into at most max space-separated words. */
static int split(char *line, char **argv, int max)
{
	int n = 0;
	char *p = line;
	while (*p && n < max) {
		while (*p == ' ') p++;
		if (!*p) break;
		argv[n++] = p;
		while (*p && *p != ' ') p++;
		if (*p) *p++ = 0;
	}
	return n;
}

static int send_all(int s, const void *data, int n)
{
	const char *p = data;
	uint64_t last = sceKernelGetProcessTimeWide();
	while (n > 0) {
		int r = g_net.send(s, p, (unsigned)n, SCE_NET_MSG_DONTWAIT);
		if (r > 0) {
			p += r;
			n -= r;
			last = sceKernelGetProcessTimeWide();
			continue;
		}
		if (r == 0 || (unsigned)r != ERR_AGAIN || g_stop ||
		    sceKernelGetProcessTimeWide() - last > SEND_STALL_US)
			return -1;
		sceKernelDelayThread(POLL_US);
	}
	return 0;
}

static int reply(Conn *c, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static int reply(Conn *c, const char *fmt, ...)
{
	char line[LINE_MAX];
	va_list ap;
	va_start(ap, fmt);
	int n = sceClibVsnprintf(line, sizeof(line) - 1, fmt, ap);
	va_end(ap);
	if (n < 0)
		n = 0;
	if (n > (int)sizeof(line) - 2)
		n = sizeof(line) - 2;
	line[n++] = '\n';
	return send_all(c->s, line, n);
}

/* Returns line length, -1 on socket error/deadline/stop, -2 if the line is too long,
 * -3 if nb and no complete line is pending. Never blocks in recv: polls every 5 ms,
 * 20 ms once idle for 1 s. */
static int read_line(Conn *c, char *out)
{
	for (int idle = 0;;) {
		for (int i = 0; i < c->len; i++) {
			if (c->buf[i] != '\n')
				continue;
			int n = i;
			if (n > 0 && c->buf[n - 1] == '\r')
				n--;
			if (n >= LINE_MAX)
				return -2;
			sceClibMemcpy(out, c->buf, n);
			out[n] = 0;
			int rest = c->len - (i + 1);
			for (int k = 0; k < rest; k++)
				c->buf[k] = c->buf[i + 1 + k];
			c->len = rest;
			return n;
		}
		if (c->len >= LINE_MAX)
			return -2;
		if (c->dl && sceKernelGetProcessTimeWide() > c->dl)
			return -1;
		int r = g_net.recv(c->s, c->buf + c->len, (unsigned)(sizeof(c->buf) - c->len),
		                   SCE_NET_MSG_DONTWAIT);
		if ((unsigned)r == ERR_AGAIN) {
			if (c->nb)
				return -3;
			if (g_stop)
				return -1;
			sceKernelDelayThread(++idle > 200 ? 4 * POLL_US : POLL_US);
			continue;
		}
		if (r <= 0)
			return -1;
		c->len += r;
		idle = 0;
	}
}

/* ---- token ---- */

static int token_char_ok(char ch)
{
	return (ch >= '0' && ch <= '9') || (ch >= 'a' && ch <= 'z') ||
	       (ch >= 'A' && ch <= 'Z') || ch == '-' || ch == '_';
}

static int token_load(void)
{
	char b[80];
	SceUID fd = sceIoOpen(PVR_TOKEN, SCE_O_RDONLY, 0);
	if (fd < 0 && fd != (int)0x80010002) {   /* not ENOENT: I/O trouble must never mean "open" */
		ulog("token: cannot read token.txt (0x%08x); not serving", (unsigned)fd);
		return -1;
	}
	if (fd >= 0) {
		int n = sceIoRead(fd, b, sizeof(b) - 1);
		sceIoClose(fd);
		if (n < 0)
			n = 0;
		while (n > 0 && (b[n - 1] == '\n' || b[n - 1] == '\r' || b[n - 1] == ' '))
			n--;
		if (n < 16 || n > 64) {
			ulog("token: token.txt must hold 16-64 chars of [0-9A-Za-z_-]; not serving");
			return -1;
		}
		for (int i = 0; i < n; i++)
			if (!token_char_ok(b[i])) {
				ulog("token: token.txt has an invalid character; not serving");
				return -1;
			}
		sceClibMemcpy(g_token, b, n);
		g_token[n] = 0;
		g_auth = 1;
		ulog("token: loaded (%d chars)", n);
		return 0;
	}
	/* No token.txt: open mode (anyone on the network may connect). Create token.txt to require one. */
	g_token[0] = 0;
	g_auth = 2;
	ulog("token: none set - open mode");
	return 0;
}

/* given points into a LINE_MAX buffer, so reading 65 bytes from it is in
 * bounds. Full-length, branch-free comparison (no early exit on mismatch). */
static int token_ok(const char *given)
{
	int tl = (int)sceClibStrnlen(g_token, sizeof(g_token));
	int gl = (int)sceClibStrnlen(given, 65);
	unsigned diff = (unsigned)(tl ^ gl);
	for (int i = 0; i < tl; i++)
		diff |= (unsigned char)(given[i] ^ g_token[i]);
	if (g_auth == 2)
		return 1;                                  /* open mode */
	return g_auth == 1 && tl >= 16 && diff == 0;
}

int server_token(char *out, int cap)
{
	if (g_auth == 0)
		return -1;          /* nothing loaded: FTP must not come up passwordless */
	int n = (int)sceClibStrnlen(g_token, sizeof(g_token));
	if (n >= cap)
		return -1;
	sceClibMemcpy(out, g_token, n + 1);
	return n;
}

/* ---- commands ---- */

static const struct { const char *name; unsigned bit; } k_buttons[] = {
	{ "cross", SCE_CTRL_CROSS }, { "circle", SCE_CTRL_CIRCLE },
	{ "square", SCE_CTRL_SQUARE }, { "triangle", SCE_CTRL_TRIANGLE },
	{ "up", SCE_CTRL_UP }, { "down", SCE_CTRL_DOWN },
	{ "left", SCE_CTRL_LEFT }, { "right", SCE_CTRL_RIGHT },
	{ "l", SCE_CTRL_LTRIGGER }, { "r", SCE_CTRL_RTRIGGER },
	{ "start", SCE_CTRL_START }, { "select", SCE_CTRL_SELECT },
	{ "ps", SCE_CTRL_PSBUTTON }, { "none", 0 },
};

static int parse_buttons(char *s, unsigned *out)
{
	unsigned m = 0;
	while (*s) {
		char *e = s;
		while (*e && *e != '+') e++;
		char save = *e;
		*e = 0;
		unsigned i, found = 0;
		for (i = 0; i < sizeof(k_buttons) / sizeof(k_buttons[0]); i++)
			if (str_eq(s, k_buttons[i].name)) {
				m |= k_buttons[i].bit;
				found = 1;
				break;
			}
		*e = save;
		if (!found)
			return -1;
		s = save ? e + 1 : e;
	}
	*out = m;
	return 0;
}

/* "x,y" -> x | y<<16 within xmax/ymax. Returns 0 / -1. */
static int parse_pt(const char *s, int xmax, int ymax, uint32_t *out)
{
	char b[16];
	int i = 0, x, y;
	while (s[i] && s[i] != ',' && i < 8) { b[i] = s[i]; i++; }
	if (s[i] != ',')
		return -1;
	b[i] = 0;
	x = parse_uint(b, xmax);
	y = parse_uint(s + i + 1, ymax);
	if (x < 0 || y < 0)
		return -1;
	*out = (uint32_t)x | ((uint32_t)y << 16);
	return 0;
}

/* mtouch / rtouch: x,y [x,y ...] [hold_ms] */
static int cmd_mtouch(Conn *c, char **av, int ac, int rear)
{
	uint32_t xy[PVR_TOUCH_MAX];
	int n = 0, hold = DEFAULT_HOLD, maxn = rear ? PVR_REAR_MAX : PVR_TOUCH_MAX, i;
	for (i = 1; i < ac; i++) {
		if (!str_eq(av[i], "") && n < maxn && parse_pt(av[i], 959, rear ? 443 : 543, &xy[n]) == 0) {
			n++;
			continue;
		}
		if (i == ac - 1 && n && (hold = parse_uint(av[i], PVR_HOLD_MAX_MS)) >= 0)
			break;
		n = 0;
		break;
	}
	if (!imp_ok((const void *)pvrTouchMulti))
		return reply(c, KERNEL_OLD);
	if (!n)
		return reply(c, "err usage: %s x,y [x,y ...] [hold_ms<=5000]  (x 0-959, y 0-%d, max %d pts)",
		             rear ? "rtouch" : "mtouch", rear ? 443 : 543, maxn);
	int r = pvrTouchMulti(xy, n, rear, hold);
	return r < 0 ? reply(c, "err touch 0x%08x", (unsigned)r) : reply(c, "ok");
}

/* signed -127..127 -> 1..255 (128 = centered). -1 on error. */
static int parse_axis(const char *s)
{
	int neg = (*s == '-');
	int v = parse_uint(s + (neg || *s == '+'), 127);
	return v < 0 ? -1 : 128 + (neg ? -v : v);
}

/* stick l|r x y [hold_ms]: other stick stays centered. Blocks for the hold, then releases. */
static int cmd_stick(Conn *c, char **av, int ac)
{
	int side = ac >= 4 ? (str_eq(av[1], "l") ? 0 : str_eq(av[1], "r") ? 1 : -1) : -1;
	int x = side < 0 ? -1 : parse_axis(av[2]), y = side < 0 ? -1 : parse_axis(av[3]);
	int hold = ac > 4 ? parse_uint(av[4], PVR_HOLD_MAX_MS) : DEFAULT_HOLD;
	if (x < 0 || y < 0 || hold <= 0 || ac > 5)
		return reply(c, "err usage: stick l|r <x -127..127> <y -127..127> [hold_ms 1-5000]");
	if (!imp_ok((const void *)pvrStick))
		return reply(c, KERNEL_OLD);
	unsigned p = 0x80808080u;
	p &= side ? 0x0000FFFFu : 0xFFFF0000u;
	p |= side ? ((unsigned)x << 16 | (unsigned)y << 24) : ((unsigned)x | (unsigned)y << 8);
	int r = pvrStick(p, hold);
	if (r >= 0) {
		sceKernelDelayThread((SceUInt)hold * 1000u);
		r = pvrStick(0x80808080u, 0);
	}
	return r < 0 ? reply(c, "err stick 0x%08x", (unsigned)r) : reply(c, "ok");
}

/* swipe x1 y1 x2 y2 [ms]: linear drag, ~16 ms per step; blocks for ms, then lifts. */
static int cmd_swipe(Conn *c, char **av, int ac)
{
	int v[4], i, ms = ac > 5 ? parse_uint(av[5], PVR_HOLD_MAX_MS) : 300;
	for (i = 0; i < 4; i++)
		v[i] = ac >= 5 ? parse_uint(av[i + 1], i & 1 ? 543 : 959) : -1;
	if (ac < 5 || ac > 6 || ms < 32 || v[0] < 0 || v[1] < 0 || v[2] < 0 || v[3] < 0)
		return reply(c, "err usage: swipe x1 y1 x2 y2 [ms 32-5000]");
	int steps = ms / 16, r = 0;
	for (i = 0; i <= steps && r >= 0; i++) {
		r = pvrTouch(v[0] + (v[2] - v[0]) * i / steps, v[1] + (v[3] - v[1]) * i / steps, 100);
		if (r >= 0)
			sceKernelDelayThread(16000);
	}
	pvrTouch(0, 0, 0);
	return r < 0 ? reply(c, "err swipe 0x%08x", (unsigned)r) : reply(c, "ok");
}

int pick_fb(const char *arg)
{
	if (arg)
		return parse_uint(arg, 1);
	PvrFbInfo a, b;
	int ra = pvrFbInfo(0, &a), rb = pvrFbInfo(1, &b);
	if (ra < 0 && rb < 0)
		return ra;
	if (ra < 0) return 1;
	if (rb < 0) return 0;
	/* Both configured: prefer the one being refreshed right now. */
	sceKernelDelayThread(50 * 1000);
	PvrFbInfo a2, b2;
	if (pvrFbInfo(1, &b2) >= 0 && b2.vblankcount != b.vblankcount &&
	    !(pvrFbInfo(0, &a2) >= 0 && a2.vblankcount != a.vblankcount))
		return 1;
	return 0;
}

/* Returns -1 when a send failed (peer gone/stalled: close, do not stall again on the next command). */
static int cmd_shot(Conn *c, const char *arg)
{
	int idx = pick_fb(arg);
	if (idx < 0)
		return reply(c, "err shot 0x%08x", (unsigned)idx);
	int r = pvrShotBand(idx, 0, PVR_SHOT_BAND, g_buf);
	if (r < 0)
		return reply(c, "err shot 0x%08x", (unsigned)r);
	static const char hdr[] = "P6\n480 272\n255\n";
	int total = (int)sizeof(hdr) - 1 + PVR_SHOT_W * PVR_SHOT_H * 3;
	if (reply(c, "ppm %d", total) < 0 || send_all(c->s, hdr, sizeof(hdr) - 1) < 0 ||
	    send_all(c->s, g_buf, PVR_BAND_BYTES) < 0)
		return -1;
	int fails = 0;
	for (int y = PVR_SHOT_BAND; y < PVR_SHOT_H; y += PVR_SHOT_BAND) {
		if (pvrShotBand(idx, y, PVR_SHOT_BAND, g_buf) < 0) {
			sceClibMemset(g_buf, 0, PVR_BAND_BYTES);  /* keep the stream length */
			fails++;
		}
		if (send_all(c->s, g_buf, PVR_BAND_BYTES) < 0)
			return -1;
	}
	if (fails)
		ulog("shot: %d band(s) failed mid-frame (sent black)", fails);
	return 0;
}

/* stream [fps 1-30 (10)] [scale 1|2|4|8 (2)] | stream stop. Frames: 'F' flags(0) u32-LE len
 * + delta payload (stream_enc.h); other lines (ok/err replies) interleave between frames. */
static int cmd_stream(Conn *c, int ac, char **av)
{
	int other = stream_active() && g_st_owner != c;
	if (ac > 1 && str_eq(av[1], "stop")) {
		if (other)
			return reply(c, "err stream owned by another client");
		int was = stream_active();
		stream_stop();
		g_st_owner = NULL;
		c->nb = 0;
		return reply(c, was ? "ok stream stopped" : "ok stream not running");
	}
	int fps = ac > 1 ? parse_uint(av[1], 30) : 10;
	int scale = ac > 2 ? parse_uint(av[2], 8) : 2;
	if (fps < 1 || scale < 1 || ac > 3)
		return reply(c, "err usage: stream [fps 1-30] [scale 1|2|4|8] | stream stop");
	if (other)
		return reply(c, "err stream busy (another client is streaming)");
	int idx = pick_fb(NULL), w = 0, h = 0;
	if (idx < 0)
		return reply(c, "err stream 0x%08x", (unsigned)idx);
	int r = stream_start(scale, &w, &h);
	if (r < 0)
		return reply(c, "err stream start %d", r);
	g_st_idx = idx; g_st_fps = fps; g_st_fails = 0; g_st_next = 0;
	g_st_owner = c;
	c->nb = 1;
	return reply(c, "stream %d %d %d %d", w, h, fps, scale);
}

/* One paced frame step; returns -1 if the socket died. Called without g_lock:
 * the pacing sleep lets other clients in, the capture takes the lock, and the
 * send needs none (p is stream.c's own buffer, only rewritten by this thread). */
static int stream_tick(Conn *c)
{
	uint64_t now = sceKernelGetProcessTimeWide();
	if (now < g_st_next) {
		uint64_t d = g_st_next - now;
		sceKernelDelayThread(d > 5000 ? 5000 : (SceUInt)d);   /* stay responsive to input */
		return 0;
	}
	g_st_next = now + 1000000u / (unsigned)g_st_fps;
	act_set("streaming");
	const uint8_t *p;
	lock();
	int len = stream_frame(g_st_idx, g_buf, &p);
	if (len < 0) {
		int alt = pick_fb(NULL), r = 0;
		if (alt >= 0)
			g_st_idx = alt;
		if (++g_st_fails >= 50) {
			stream_stop();
			g_st_owner = NULL;
			c->nb = 0;
			r = reply(c, "err stream capture 0x%08x (stopped)", (unsigned)len);
		}
		unlock();
		return r;
	}
	unlock();
	g_st_fails = 0;
	uint8_t h[6] = { 'F', 0, (uint8_t)len, (uint8_t)(len >> 8), (uint8_t)(len >> 16), (uint8_t)(len >> 24) };
	if (send_all(c->s, h, sizeof(h)) < 0 || (len && send_all(c->s, p, len) < 0))
		return -1;
	return 0;
}

static void cmd_info(Conn *c)
{
	char fw[32] = "?";
	if (imp_ok((const void *)sceKernelGetSystemSwVersion)) {
		SceKernelSystemSwVersion sv;
		sceClibMemset(&sv, 0, sizeof(sv));
		sv.size = sizeof(sv);
		if (sceKernelGetSystemSwVersion(&sv) >= 0) {
			sv.versionString[sizeof(sv.versionString) - 1] = 0;
			sceClibSnprintf(fw, sizeof(fw), "%s", sv.versionString);
		}
	}
	int batt = -1, chg = -1;
	if (imp_ok((const void *)scePowerGetBatteryLifePercent))
		batt = scePowerGetBatteryLifePercent();
	if (imp_ok((const void *)scePowerIsBatteryCharging))
		chg = scePowerIsBatteryCharging() ? 1 : 0;
	SceKernelFreeMemorySizeInfo fm;
	sceClibMemset(&fm, 0, sizeof(fm));
	fm.size = sizeof(fm);
	if (!imp_ok((const void *)sceKernelGetFreeMemorySize) || sceKernelGetFreeMemorySize(&fm) < 0)
		fm.size_user = fm.size_cdram = -1;
	char ftpb[16];
	if (ftp_port())
		sceClibSnprintf(ftpb, sizeof(ftpb), "on:%d", ftp_port());
	else
		sceClibSnprintf(ftpb, sizeof(ftpb), "off");
	PvrFbInfo f0, f1;
	sceClibMemset(&f0, 0, sizeof(f0));
	sceClibMemset(&f1, 0, sizeof(f1));
	pvrFbInfo(0, &f0);
	pvrFbInfo(1, &f1);
	f0.titleid[15] = f1.titleid[15] = 0;
	reply(c, "info version=%s fw=%s battery=%d charging=%d shell_free_user=%d shell_free_cdram=%d "
	         "fb0_title=%s fb1_title=%s kstatus=0x%x install=%s ftp=%s awake=%s",
	      PVR_VERSION, fw, batt, chg, fm.size_user, fm.size_cdram,
	      f0.titleid[0] ? f0.titleid : "-", f1.titleid[0] ? f1.titleid : "-",
	      (unsigned)pvrStatus(), install_busy() ? "running" : "idle", ftpb,
	      awake_info());
}

static void cmd_fbinfo(Conn *c)
{
	char out[2][112];
	for (int i = 0; i < 2; i++) {
		PvrFbInfo f;
		sceClibMemset(&f, 0, sizeof(f));
		int r = pvrFbInfo(i, &f);
		f.titleid[15] = 0;
		if (r < 0)
			sceClibSnprintf(out[i], sizeof(out[i]), "%d:err=0x%08x", i, (unsigned)r);
		else
			sceClibSnprintf(out[i], sizeof(out[i]),
			                "%d:pid=0x%x title=%s base=0x%08x pitch=%u fmt=0x%x %ux%u vblank=%u",
			                i, (unsigned)f.pid, f.titleid[0] ? f.titleid : "-", (unsigned)f.base,
			                (unsigned)f.pitch, (unsigned)f.pixelformat, (unsigned)f.width,
			                (unsigned)f.height, (unsigned)f.vblankcount);
	}
	reply(c, "fbinfo %s | %s", out[0], out[1]);
}

static int titleid_ok(const char *t)
{
	int n = 0;
	for (; t[n]; n++)
		if (!((t[n] >= 'A' && t[n] <= 'Z') || (t[n] >= '0' && t[n] <= '9')))
			return 0;
	return n == 9;
}

/* Title ids currently owning the two framebuffer slots ("" if unknown). */
static void fb_titles(char t[2][16])
{
	for (int i = 0; i < 2; i++) {
		PvrFbInfo f;
		sceClibMemset(&f, 0, sizeof(f));
		t[i][0] = 0;
		if (pvrFbInfo(i, &f) >= 0) {
			f.titleid[15] = 0;
			sceClibMemcpy(t[i], f.titleid, 16);
		}
	}
}

/* ---- real ops for launch.c ---- */
static int (*g_launch_fn)(int, const char *);
static int op_destroy(void)
{
	return imp_ok((const void *)sceAppMgrDestroyOtherApp) ? sceAppMgrDestroyOtherApp() : -1;
}
static int op_launch(const char *uri) { return g_launch_fn(0xFFFFF, uri); }
static void op_sleep(int ms) { sceKernelDelayThread((SceUInt)ms * 1000u); }
static uint64_t op_now(void) { return (uint64_t)sceKernelGetProcessTimeWide() / 1000u; }
static void op_log(const char *m) { ulog("%s", m); }
static void op_logx(const char *m, int c) { ulog("%s 0x%08x", m, (unsigned)c); }
/* SceAppMgrUser (user module SceDriverUser, db/360): runtime lookup first. */
static int op_apps(int *ids, int max)
{
	static int (*fn)(SceInt32 *, int);
	if (!fn)
		fn = resolve_or_weak("SceDriverUser", 0xA6605D6F, 0x613A70E2,
		                     (const void *)sceAppMgrGetRunningAppIdListForShell);
	return fn ? fn((SceInt32 *)ids, max) : -1;
}
static const LaunchOps k_launch_ops = { fb_titles, op_destroy, op_launch, op_sleep, op_now,
                                        op_log, op_logx, op_apps };

/* Reply first, flush the logs, wait so the reply leaves, then act. */
static void cmd_power(Conn *c, const char *what)
{
	int standby = str_eq(what, "shutdown");
	if (install_busy()) {
		reply(c, "err install running");
		return;
	}
	int (*fn)(void) = standby ? scePowerRequestStandby : scePowerRequestColdReset;
	if (!imp_ok((const void *)fn)) {
		reply(c, "err power unavailable");
		return;
	}
	reply(c, "ok");
	ulog("power: %s requested by client", what);
	pvrLogFlush();
	sceKernelDelayThread(500 * 1000);
	int r = fn();
	ulog("power: %s returned 0x%08x", what, (unsigned)r);
}

/* Returns 0 to keep the connection, -1 to close it. */
static int dispatch(Conn *c, char *line)
{
	char *av[10];
	int ac = split(line, av, 10);
	if (ac == 0)
		return reply(c, "err empty");
	const char *cmd = av[0];

	/* what the on-screen banner shows under "REMOTE CONTROL ON"; polling commands (ping, info...) say nothing */
	{
		static const char *const k_act[] = { "shot", "stream", "launch", "killapp", "install", "uninstall",
		    "ftp", "reboot", "restart", "shutdown", "brightness", "awake", "unlock" };
		static const char *const k_in[] = { "btn", "touch", "mtouch", "rtouch", "stick", "swipe" };
		char lab[40];
		for (unsigned i = 0; i < sizeof(k_act) / sizeof(*k_act); i++)
			if (str_eq(cmd, k_act[i])) {
				if (ac > 1 && i >= 2 && i <= 6)
					sceClibSnprintf(lab, sizeof(lab), "%s %s", cmd, av[1]);
				else
					sceClibSnprintf(lab, sizeof(lab), "%s", cmd);
				act_set(lab);
			}
		for (unsigned i = 0; i < sizeof(k_in) / sizeof(*k_in); i++)
			if (str_eq(cmd, k_in[i]))
				act_set("input");
	}

	if (str_eq(cmd, "ping"))
		return reply(c, "pong");
	if (str_eq(cmd, "quit")) {
		reply(c, "bye");
		return -1;
	}
	if (str_eq(cmd, "shot"))
		return cmd_shot(c, ac > 1 ? av[1] : NULL);
	if (str_eq(cmd, "stream"))
		return cmd_stream(c, ac, av);
	if (str_eq(cmd, "btn")) {
		unsigned m;
		int hold = ac > 2 ? parse_uint(av[2], PVR_HOLD_MAX_MS) : DEFAULT_HOLD;
		if (ac < 2 || parse_buttons(av[1], &m) < 0 || hold < 0)
			return reply(c, "err usage: btn <a+b> [hold_ms<=5000]");
		int r = pvrButtons(m, hold);
		if (r >= 0 && m && hold) {
			/* Release explicitly instead of trusting SceCtrl's own expiry. */
			sceKernelDelayThread((SceUInt)hold * 1000u);
			r = pvrButtons(0, 0);
		}
		return r < 0 ? reply(c, "err btn 0x%08x", (unsigned)r) : reply(c, "ok");
	}
	if (str_eq(cmd, "touch")) {
		int x = ac > 1 ? parse_uint(av[1], 959) : -1;
		int y = ac > 2 ? parse_uint(av[2], 543) : -1;
		int hold = ac > 3 ? parse_uint(av[3], PVR_HOLD_MAX_MS) : DEFAULT_HOLD;
		if (x < 0 || y < 0 || hold < 0)
			return reply(c, "err usage: touch <x 0-959> <y 0-543> [hold_ms<=5000]");
		int r = pvrTouch(x, y, hold);
		return r < 0 ? reply(c, "err touch 0x%08x", (unsigned)r) : reply(c, "ok");
	}
	if (str_eq(cmd, "mtouch"))
		return cmd_mtouch(c, av, ac, 0);
	if (str_eq(cmd, "rtouch"))
		return cmd_mtouch(c, av, ac, 1);
	if (str_eq(cmd, "stick"))
		return cmd_stick(c, av, ac);
	if (str_eq(cmd, "swipe"))
		return cmd_swipe(c, av, ac);
	if (str_eq(cmd, "log")) {
		int n = ac > 1 ? parse_uint(av[1], 1000) : 50;
		if (n <= 0)
			return reply(c, "err usage: log [1-1000]");
		int r = pvrLogRead((char *)g_buf, PVR_LOG_READ, n);
		if (r < 0)
			return reply(c, "err log 0x%08x", (unsigned)r);
		if (reply(c, "log %d", r) < 0)
			return -1;
		return send_all(c->s, g_buf, r);
	}
	if (str_eq(cmd, "launch")) {
		int keep = ac > 2 && str_eq(av[2], "keep");
		if (ac < 2 || !titleid_ok(av[1]) || (ac > 2 && !keep))
			return reply(c, "err usage: launch <TITLEID (9 chars A-Z0-9)> [keep]");
		/* SceAppMgrUser lives in the user module SceDriverUser (db/360). */
		int (*launch)(int, const char *) = resolve_or_weak("SceDriverUser", 0xA6605D6F,
		        0x003C634F, (const void *)sceAppMgrLaunchAppByUri);
		if (!launch)
			return reply(c, "err appmgr unavailable");
		g_launch_fn = launch;
		ulog("launch %s%s", av[1], keep ? " (keep)" : "");
		int r = launch_title(av[1], keep, &k_launch_ops);
		if (r == PVR_LAUNCH_NOT_STARTED)
			return reply(c, "err launch not started");
		return r < 0 ? reply(c, "err launch 0x%08x", (unsigned)r) : reply(c, "ok");
	}
	if (str_eq(cmd, "killapp")) {
		if (!imp_ok((const void *)sceAppMgrDestroyOtherApp))
			return reply(c, "err appmgr unavailable");
		int r = sceAppMgrDestroyOtherApp();
		ulog("killapp -> 0x%08x", (unsigned)r);
		return r < 0 ? reply(c, "err killapp 0x%08x", (unsigned)r) : reply(c, "ok");
	}
	if (str_eq(cmd, "info")) {
		cmd_info(c);
		return 0;
	}
	if (str_eq(cmd, "fbinfo")) {
		cmd_fbinfo(c);
		return 0;
	}
	if (str_eq(cmd, "install")) {
		char err[64];
		int popup = ac == 2 || (ac == 3 && str_eq(av[2], "popup"));
		if (ac < 2 || ac > 3 || (ac == 3 && !popup && !str_eq(av[2], "nopopup")))
			return reply(c, "err usage: install ux0:<path>.vpk [nopopup]");
		if (install_begin(av[1], popup, err, sizeof(err)) < 0)
			return reply(c, "err %s", err);
		return reply(c, "ok started");
	}
	if (str_eq(cmd, "istatus")) {
		char st[128];
		install_status(st, sizeof(st));
		return reply(c, "%s", st);
	}
	if (str_eq(cmd, "ftp")) {
		char msg[160];
		ftp_cmd(ac - 1, av + 1, msg, sizeof(msg));
		return reply(c, "%s", msg);
	}
	if (perf_handles(cmd)) {
		char msg[LINE_MAX - 8];      /* perf line is ~230 chars */
		perf_cmd(ac, av, msg, sizeof(msg));
		return reply(c, "%s", msg);
	}
	if (str_eq(cmd, "awake")) {
		char msg[160];
		awake_cmd(ac - 1, av + 1, msg, sizeof(msg));
		return reply(c, "%s", msg);
	}
	{
		int n = crash_cmd(ac, av, (char *)g_buf, 16384);
		if (n == -2)
			n = apps_cmd(ac, av, (char *)g_buf, 16384);
		if (n == -2)
			n = sys_cmd(ac, av, (char *)g_buf, 16384);
		if (n == -2)
			n = metrics_cmd(ac, av, (char *)g_buf, 16384);
		if (n == -2)
			n = sysinfo_cmd(ac, av, (char *)g_buf, 16384);
		if (n == -2)
			n = unlock_cmd(ac, av, (char *)g_buf, 16384);
		if (n == -2)
			n = inputrec_cmd(ac, av, (char *)g_buf, 16384);
		if (n >= 0) {            /* body has no NUL padding; single line -> plain reply */
			g_buf[n] = 0;
			if (!sceClibStrchr((char *)g_buf, '\n'))
				return reply(c, "%s", (char *)g_buf);
			if (reply(c, "text %d", n) < 0)
				return -1;
			return send_all(c->s, g_buf, n);
		}
	}
	if (str_eq(cmd, "restart") || str_eq(cmd, "reboot") || str_eq(cmd, "shutdown")) {
		cmd_power(c, cmd);
		return 0;
	}
	return reply(c, "err unknown command");
}

static void serve(Conn *c)
{
	char line[LINE_MAX];
	c->dl = sceKernelGetProcessTimeWide() + AUTH_DEADLINE_US;
	int n = read_line(c, line);
	if (n < 0 || sceClibStrncmp(line, "auth ", 5) != 0 || !token_ok(line + 5)) {
		ulog("client: auth failed");
		reply(c, "err auth");
		sceKernelDelayThread(1000 * 1000);      /* slow down guessing */
		return;
	}
	sceClibMemset(line, 0, sizeof(line));
	reply(c, "ok");
	lock();
	g_clients++;
	awake_session(AWAKE_MAIN, 1);
	unlock();
	ulog("client: authenticated (%d connected)", g_clients);
	while (!g_stop) {
		c->dl = sceKernelGetProcessTimeWide() + IDLE_TIMEO_US;
		n = read_line(c, line);
		if (n == -3) {                       /* streaming, no command pending */
			awake_activity();
			if (stream_tick(c) < 0)
				break;
			continue;
		}
		if (n == -2) {
			reply(c, "err line too long");
			break;
		}
		if (n < 0)
			break;
		awake_activity();
		lock();
		int r = dispatch(c, line);
		unlock();
		if (r < 0)
			break;
	}
	lock();
	if (g_st_owner == c) {
		stream_stop();
		g_st_owner = NULL;
	}
	g_clients--;
	awake_session(AWAKE_MAIN, -1);
	unlock();
	ulog("client: disconnected");
}

/* The listener id is closed exactly once, by whoever swaps it to -1 first. */
static void close_listener(void)
{
	int s = __atomic_exchange_n(&g_ls, -1, __ATOMIC_SEQ_CST);
	if (s >= 0)
		g_net.close(s);
}

static int client_thread(SceSize args, void *argp)
{
	Slot *sl = &g_slot[args == sizeof(int) ? *(int *)argp : 0];
	serve(&sl->c);
	g_net.close(sl->c.s);
	sl->state = 2;                  /* last touch: the accept thread may reap us now */
	return 0;
}

/* Delete finished client threads; all=1 (shutdown) also waits for running ones. */
static void reap(int all)
{
	for (int i = 0; i < MAX_CLIENTS; i++) {
		Slot *sl = &g_slot[i];
		if (sl->state == 0 || (sl->state == 1 && !all))
			continue;
		SceUInt to = all ? 3 * 1000 * 1000 : 100 * 1000;
		if (sceKernelWaitThreadEnd(sl->th, NULL, &to) >= 0) {
			sceKernelDeleteThread(sl->th);
			sl->state = 0;
		}
	}
}

static void hand_off(int cs)
{
	static const char busy[] = "err busy (too many clients)\n";
	int max = g_lock >= 0 ? MAX_CLIENTS : 1, i, one = 1;
	g_net.setsockopt(cs, SCE_NET_SOL_SOCKET, SCE_NET_SO_NBIO, &one, sizeof(one));
	reap(0);
	for (i = 0; i < max && g_slot[i].state; i++)
		;
	if (i == max) {
		ulog("server: refused a client (%d connected)", max);
		send_all(cs, busy, sizeof(busy) - 1);
		g_net.close(cs);
		return;
	}
	Slot *sl = &g_slot[i];
	sceClibMemset(&sl->c, 0, sizeof(sl->c));
	sl->c.s = cs;
	sl->state = 1;
	sl->th = sceKernelCreateThread("PvrClient", client_thread, 0xA0, CLIENT_STACK, 0, 0, NULL);
	if (sl->th < 0 || sceKernelStartThread(sl->th, sizeof(i), &i) < 0) {
		ulog("server: client thread failed 0x%08x", (unsigned)sl->th);
		if (sl->th >= 0)
			sceKernelDeleteThread(sl->th);
		g_net.close(cs);
		sl->state = 0;
	}
}

static int make_listener(void)
{
	int s = g_net.socket("pvremote", SCE_NET_AF_INET, SCE_NET_SOCK_STREAM, 0);
	if (s < 0)
		return s;
	int one = 1;
	g_net.setsockopt(s, SCE_NET_SOL_SOCKET, SCE_NET_SO_REUSEADDR, &one, sizeof(one));
	SceNetSockaddrIn a;
	sceClibMemset(&a, 0, sizeof(a));
	a.sin_len = sizeof(a);
	a.sin_family = SCE_NET_AF_INET;
	a.sin_port = (unsigned short)((PVR_PORT >> 8) | ((PVR_PORT & 0xFF) << 8));  /* htons */
	a.sin_addr.s_addr = SCE_NET_INADDR_ANY;
	int r = g_net.bind(s, &a, sizeof(a));
	if (r >= 0)
		r = g_net.listen(s, MAX_CLIENTS);
	if (r < 0) {
		g_net.close(s);
		return r;
	}
	return s;
}

static int server_thread(SceSize args, void *argp)
{
	(void)args; (void)argp;
	sceKernelDelayThread(BOOT_DELAY_US);         /* let SceShell finish booting */
	ubootlog("user: server thread: resolving SceNet");
	for (int tries = 0; !g_stop && net_resolve() < 0; tries++) {
		if (tries % 30 == 0)
			ulog("server: SceNet exports not available yet (try %d)", tries);
		sceKernelDelayThread(2 * 1000 * 1000);
	}
	if (g_stop)
		return 0;
	ubootlog("user: SceNet resolved");
	pvrLogFlush();
	if (token_load() < 0) {
		ubootlog("user: no usable token - server not started");
		return 0;
	}
	for (int fails = 0; !g_stop;) {
		int ls = make_listener();
		if (ls < 0) {
			if (fails++ % 20 == 0)
				ulog("server: listen on %d failed 0x%08x (retrying)", PVR_PORT, (unsigned)ls);
			sceKernelDelayThread(3 * 1000 * 1000);
			continue;
		}
		fails = 0;
		g_ls = ls;
		ulog("server: listening on port %d", PVR_PORT);
		while (!g_stop) {
			int cs = g_net.accept(ls, NULL, NULL);
			if (cs < 0) {
				if (!g_stop)
					ulog("server: accept failed 0x%08x; recreating listener", (unsigned)cs);
				break;
			}
			hand_off(cs);
		}
		close_listener();
		if (!g_stop)
			sceKernelDelayThread(1000 * 1000);
	}
	return 0;
}

int server_client(void) { return g_clients > 0; }

int server_start(void)
{
	g_stop = 0;
	if (imp_ok((const void *)sceKernelCreateMutex) && imp_ok((const void *)sceKernelLockMutex) &&
	    imp_ok((const void *)sceKernelUnlockMutex))
		g_lock = sceKernelCreateMutex("PvrServer", 0, 0, NULL);
	if (g_lock < 0)
		ulog("server: no mutex (0x%08x); serving one client at a time", (unsigned)g_lock);
	awake_start();
	g_thread = sceKernelCreateThread("PvrServer", server_thread, 0xA0, 0x4000, 0, 0, NULL);
	if (g_thread < 0)
		return g_thread;
	int r = sceKernelStartThread(g_thread, 0, NULL);
	if (r < 0) {
		sceKernelDeleteThread(g_thread);
		g_thread = -1;
	}
	return r;
}

void server_stop(void)
{
	g_stop = 1;
	/* Unblock accept(). Client sockets are closed only by their own thread (no
	 * double close of an id FTP may have reused); they poll g_stop within 20 ms. */
	if (g_net.close)
		close_listener();
	if (g_thread >= 0) {
		SceUInt to = 3 * 1000 * 1000;
		if (sceKernelWaitThreadEnd(g_thread, NULL, &to) >= 0)
			sceKernelDeleteThread(g_thread);
		g_thread = -1;
	}
	reap(1);
	for (int i = 0; i < MAX_CLIENTS; i++)
		if (g_slot[i].state) {          /* a client thread is still alive: it may still use g_lock */
			ulog("server: client thread still running at stop; mutex kept");
			return;
		}
	if (g_lock >= 0) {
		sceKernelDeleteMutex(g_lock);
		g_lock = -1;
	}
}
