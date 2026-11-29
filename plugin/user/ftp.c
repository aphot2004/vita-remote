/* ftp.c - built-in FTP server (OFF by default; `ftp on|off|status`).
 *
 * One thread (16 KiB stack) owns everything: the listener, one control
 * connection and its one passive data connection. It never touches the main
 * protocol server's thread. EVERY socket is non-blocking (SO_NBIO + DONTWAIT)
 * and polled every 5 ms, so no sceNet call can block: the thread notices
 * `ftp off` / module_stop within one poll (or one sceIo call). Nothing relies
 * on SO_RCVTIMEO/SO_SNDTIMEO (on fw 3.65 a blocked recv never woke up).
 * Sockets live in globals and are closed only through take() (atomic swap),
 * so the last-resort close in ftp_shutdown can never double-close a reused fd.
 * One session at a time; a session idle for PREEMPT_US yields to a waiting
 * client (a leaked/stalled client can no longer lock everyone out).
 *
 * Port: default 2121 (or ux0:data/pvremote/ftp.port, or the `ftp on <port>`
 * argument); if bind fails with "address in use" the next ports up to +10 are
 * tried. The listener does NOT set SO_REUSEADDR, so it can never share or
 * steal a port another server is listening on. Login: user "pv", password =
 * ux0:data/pvremote/ftp.token if present, else the main token. Auto-off after
 * idle_min minutes without a control connection (default 15). */
#include <psp2/io/fcntl.h>
#include <psp2/io/stat.h>
#include <psp2/io/dirent.h>
#include <psp2/kernel/clib.h>
#include <psp2/kernel/threadmgr.h>
#include <psp2/kernel/processmgr.h>
#include <psp2/kernel/sysmem.h>
#include <psp2common/net.h>
#include <stdarg.h>
#include "user.h"

#define FTP_DEFAULT_PORT 2121
#define FTP_PORT_TRIES   11
#define FTP_LINE         384
#ifndef FTP_PREAUTH_US
#define FTP_PREAUTH_US   (30ull * 1000000)   /* login must finish within this */
#endif
#ifndef FTP_IDLE_US
#define FTP_IDLE_US      (120ull * 1000000)  /* logged-in control idle -> drop */
#endif
#ifndef FTP_STALL_US
#define FTP_STALL_US     (15ull * 1000000)   /* send/recv without progress -> abort */
#endif
#ifndef FTP_ACCEPT_US
#define FTP_ACCEPT_US    (10ull * 1000000)   /* PASV data connection must arrive */
#endif
#ifndef FTP_PREEMPT_US
#define FTP_PREEMPT_US   (10ull * 1000000)   /* idle this long + a client waits -> yield */
#endif
#define CTRL_IDLE_US     FTP_IDLE_US
#define STALL_US         FTP_STALL_US
#define ACCEPT_DATA_US   FTP_ACCEPT_US
#define PREEMPT_US       FTP_PREEMPT_US
#define POLL_US          5000
/* Above the protocol server's client/stream threads (0xA0): a CPU-bound `stream`
 * or `shot` loop at 0xA0 starved the old 0xB8 FTP thread for seconds per reply
 * (hardware: connect->login 35 s with the web UI open, curl alone 15 ms). The FTP
 * thread is I/O bound (5 ms naps, network waits), so it costs the stream little. */
#define FTP_PRIO         0x9C
#define XFER_BUF         0x10000
#define MAX_LIST         20000
#define ERR_AGAIN        ((int)0x80410123)
#define ERR_TIMEDOUT     ((int)0x8041013C)
#define ERR_ADDRINUSE    ((int)0x80410130)

enum { FS_OFF, FS_ON };

static SceUID          g_th = -1;
static volatile int    g_state = FS_OFF, g_stop, g_port, g_unsafe, g_idle_min, g_client;
static volatile uint64_t g_last;            /* last AUTHENTICATED activity      */
static unsigned int    g_peer_ip;            /* control peer IPv4, network order */
static int             g_ls = -1, g_pasv = -1, g_cs = -1, g_ds = -1, g_next = -1;
static unsigned int    g_next_ip;            /* peer of g_next (preempting client) */
static char            g_pass[65];
static uint8_t        *g_xbuf;               /* 64 KiB memblock, only while on   */
static SceUID          g_xmb = -1;
static FtpPath         g_pa, g_pb;
static char            g_cwd[FTP_PATH_MAX];
static char            g_rnfr[FTP_PATH_MAX];
static uint64_t        g_rest;
static char            g_out[FTP_PATH_MAX + 128];
static char            g_lst[FTP_PATH_MAX + 96];

typedef struct { int len, discard; char buf[FTP_LINE * 2]; } Ctl;
static Ctl g_ctl;

static uint64_t now_us(void) { return (uint64_t)sceKernelGetProcessTimeWide(); }
static int is_timeout(int r) { return r == ERR_AGAIN || r == ERR_TIMEDOUT; }

static void nap(void) { sceKernelDelayThread(POLL_US); }

static void set_nbio(int s)
{
	int one = 1;
	g_net.setsockopt(s, SCE_NET_SOL_SOCKET, SCE_NET_SO_NBIO, &one, sizeof(one));
}

/* Each socket global is closed exactly once, by whoever swaps it to -1 first
 * (the FTP thread, or ftp_shutdown's last resort). */
static void close_sock(int *p)
{
	int s = __atomic_exchange_n(p, -1, __ATOMIC_SEQ_CST);
	if (s >= 0)
		g_net.close(s);
}

/* One pending connection on listener l (NBIO): >=0 socket (made NBIO), <0 error (EAGAIN: none). */
static int accept_peer(int l, unsigned int *ip)
{
	if (l < 0)
		return -1;
	SceNetSockaddrIn a;
	unsigned int al = sizeof(a);
	sceClibMemset(&a, 0, sizeof(a));
	int c = g_net.accept(l, &a, &al);
	if (c >= 0) {
		set_nbio(c);                       /* never inherit/assume blocking mode */
		*ip = a.sin_addr.s_addr;
	}
	return c;
}

/* Send everything on *ps. Polls, never blocks: -1 on error, stop, socket
 * closed, or STALL_US without progress. */
static int send_all_t(int *ps, const void *data, int n)
{
	const char *p = data;
	uint64_t last = now_us();
	while (n > 0) {
		int s = *ps;
		if (g_stop || s < 0)
			return -1;
		int r = g_net.send(s, p, (unsigned)n, SCE_NET_MSG_DONTWAIT);
		if (r > 0) {
			p += r;
			n -= r;
			last = now_us();
			continue;
		}
		if (r == 0 || !is_timeout(r) || now_us() - last > STALL_US)
			return -1;
		nap();
	}
	return 0;
}

/* Receive some bytes from *ps: >0 data, 0 EOF, <0 error/stall/stop. Never blocks. */
static int recv_t(int *ps, void *buf, int cap)
{
	uint64_t start = now_us();
	for (;;) {
		int s = *ps;
		if (g_stop || s < 0)
			return -1;
		int r = g_net.recv(s, buf, (unsigned)cap, SCE_NET_MSG_DONTWAIT);
		if (r >= 0)
			return r;
		if (!is_timeout(r) || now_us() - start > STALL_US)
			return -1;
		nap();
	}
}

static int reply(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static int reply(const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	int n = sceClibVsnprintf(g_out, sizeof(g_out) - 2, fmt, ap);
	va_end(ap);
	if (n < 0)
		n = 0;
	if (n > (int)sizeof(g_out) - 3)
		n = sizeof(g_out) - 3;
	g_out[n++] = '\r';
	g_out[n++] = '\n';
	return send_all_t(&g_cs, g_out, n);
}

/* Drop the first k bytes of the control buffer. */
static void ctl_drop(int k)
{
	int rest = g_ctl.len - k;
	for (int i = 0; i < rest; i++)
		g_ctl.buf[i] = g_ctl.buf[k + i];
	g_ctl.len = rest;
}

/* One command line: >=0 length, -1 closed/error/timeout/stop, -2 too long,
 * -3 idle for PREEMPT_US while another client waits (it is in g_next).
 * After an over-long line everything up to the next '\n' is discarded, so the
 * tail of a long line is never parsed as a command. */
static int ctl_read(char *out, uint64_t max_wait_us)
{
	uint64_t start = now_us();
	for (;;) {
		for (int i = 0; i < g_ctl.len; i++) {
			if (g_ctl.buf[i] != '\n')
				continue;
			if (g_ctl.discard) {               /* end of an over-long line */
				g_ctl.discard = 0;
				ctl_drop(i + 1);
				i = -1;
				continue;
			}
			int n = i;
			if (n > 0 && g_ctl.buf[n - 1] == '\r')
				n--;
			if (n >= FTP_LINE) {
				ctl_drop(i + 1);
				return -2;
			}
			sceClibMemcpy(out, g_ctl.buf, n);
			out[n] = 0;
			ctl_drop(i + 1);
			return n;
		}
		if (g_ctl.discard) {
			g_ctl.len = 0;                     /* still inside the long line */
		} else if (g_ctl.len >= FTP_LINE) {
			g_ctl.len = 0;
			g_ctl.discard = 1;
			return -2;
		}
		int s = g_cs;
		if (g_stop || s < 0 || now_us() - start > max_wait_us)
			return -1;
		int r = g_net.recv(s, g_ctl.buf + g_ctl.len, (unsigned)(sizeof(g_ctl.buf) - g_ctl.len),
		                   SCE_NET_MSG_DONTWAIT);
		if (r > 0) {
			g_ctl.len += r;
			continue;
		}
		if (r == 0 || !is_timeout(r))
			return -1;
		if (g_next < 0 && now_us() - start > PREEMPT_US &&
		    (g_next = accept_peer(g_ls, &g_next_ip)) >= 0)
			return -3;
		nap();
	}
}

/* ---- data connection (passive only) ---- */

static int pasv_open(unsigned char ip[4], int *port)
{
	close_sock(&g_pasv);
	SceNetSockaddrIn a;
	unsigned int al = sizeof(a);
	sceClibMemset(&a, 0, sizeof(a));
	if (g_net.getsockname(g_cs, &a, &al) < 0)
		return -1;
	sceClibMemcpy(ip, &a.sin_addr.s_addr, 4);     /* network byte order */
	int s = g_net.socket("pvftp_data", SCE_NET_AF_INET, SCE_NET_SOCK_STREAM, 0);
	if (s < 0)
		return -1;
	sceClibMemset(&a, 0, sizeof(a));
	a.sin_len = sizeof(a);
	a.sin_family = SCE_NET_AF_INET;
	a.sin_addr.s_addr = SCE_NET_INADDR_ANY;          /* port 0: system picks */
	al = sizeof(a);
	if (g_net.bind(s, &a, sizeof(a)) < 0 || g_net.listen(s, 1) < 0 ||
	    g_net.getsockname(s, &a, &al) < 0) {
		g_net.close(s);
		return -1;
	}
	set_nbio(s);
	*port = ((a.sin_port & 0xFF) << 8) | (a.sin_port >> 8);
	g_pasv = s;
	return 0;
}

/* Accept the one data connection into g_ds (0 ok, -1 none). Only a peer with
 * the control connection's IPv4 address is accepted; anyone else is closed and
 * logged, and we keep waiting until the deadline (no PASV port hijack). */
static int data_accept(void)
{
	uint64_t start = now_us();
	while (!g_stop && g_pasv >= 0 && now_us() - start < ACCEPT_DATA_US) {
		unsigned int ip = 0;
		int c = accept_peer(g_pasv, &ip);
		if (c >= 0) {
			if (ip == g_peer_ip) {
				g_ds = c;
				break;
			}
			ulog("ftp: rejected data connection from a different address");
			g_net.close(c);
			continue;
		}
		if (!is_timeout(c))
			break;
		nap();
	}
	close_sock(&g_pasv);                             /* one data connection */
	return g_ds >= 0 ? 0 : -1;
}

/* ---- file system helpers ---- */

static int write_all(SceUID fd, const void *b, int n)
{
	const char *p = b;
	while (n > 0) {
		int r = sceIoWrite(fd, p, n);
		if (r <= 0)
			return -1;
		p += r;
		n -= r;
	}
	return 0;
}

static int dev_present(const char *name)
{
	char d[12];
	sceClibSnprintf(d, sizeof(d), "%s:", name);
	SceUID h = sceIoDopen(d);
	if (h < 0)
		return 0;
	sceIoDclose(h);
	return 1;
}

static int is_dir(const FtpPath *p)
{
	if (p->dev < 0)
		return 1;
	SceUID h = sceIoDopen(p->sys);
	if (h < 0)
		return 0;
	sceIoDclose(h);
	return 1;
}

static const char *skip_opts(const char *arg)
{
	while (*arg == '-') {                /* "LIST -la [path]" */
		while (*arg && *arg != ' ')
			arg++;
		while (*arg == ' ')
			arg++;
	}
	return arg;
}

static void do_list(const char *arg, int style)
{
	if (ftp_resolve(g_cwd, skip_opts(arg), g_unsafe, &g_pa) < 0 || !is_dir(&g_pa)) {
		reply("550 No such directory");
		return;
	}
	reply("150 Opening data connection for listing");
	if (data_accept() < 0) {
		reply("425 Cannot open data connection (use PASV)");
		return;
	}
	int ok = 1, count = 0;
	if (g_pa.dev < 0) {
		for (int i = 0; i < ftp_dev_count() && ok; i++) {
			const char *n = ftp_dev_name(i, g_unsafe);
			if (!n || !dev_present(n))
				continue;
			char nm[12];
			sceClibSnprintf(nm, sizeof(nm), "%s:", n);
			int l = ftp_list_line(g_lst, sizeof(g_lst), style, nm, 1, 0, NULL);
			if (l > 0 && send_all_t(&g_ds, g_lst, l) < 0)
				ok = 0;
		}
	} else {
		SceUID d = sceIoDopen(g_pa.sys);
		if (d < 0) {
			ok = 0;
		} else {
			static SceIoDirent e;
			while (ok && !g_stop && count < MAX_LIST && sceIoDread(d, &e) > 0) {
				e.d_name[sizeof(e.d_name) - 1] = 0;
				if (e.d_name[0] == '.' && (!e.d_name[1] || (e.d_name[1] == '.' && !e.d_name[2])))
					continue;
				int l = ftp_list_line(g_lst, sizeof(g_lst), style, e.d_name,
				                      SCE_S_ISDIR(e.d_stat.st_mode), (uint64_t)e.d_stat.st_size,
				                      &e.d_stat.st_mtime);
				if (l > 0 && send_all_t(&g_ds, g_lst, l) < 0)
					ok = 0;
				count++;
			}
			sceIoDclose(d);
		}
	}
	close_sock(&g_ds);
	reply(ok && !g_stop ? "226 Listing complete" : "451 Listing aborted");
}

static void do_retr(const char *arg)
{
	uint64_t rest = g_rest;
	g_rest = 0;
	SceIoStat st;
	if (ftp_resolve(g_cwd, arg, g_unsafe, &g_pa) < 0 || g_pa.depth == 0 ||
	    sceIoGetstat(g_pa.sys, &st) < 0 || SCE_S_ISDIR(st.st_mode)) {
		reply("550 No such file");
		return;
	}
	SceUID fd = sceIoOpen(g_pa.sys, SCE_O_RDONLY, 0);
	if (fd < 0) {
		reply("550 Cannot open file");
		return;
	}
	if (rest && sceIoLseek(fd, (SceOff)rest, SCE_SEEK_SET) != (SceOff)rest) {
		sceIoClose(fd);
		reply("554 Bad restart offset");
		return;
	}
	reply("150 Opening BINARY data connection");
	if (data_accept() < 0) {
		sceIoClose(fd);
		reply("425 Cannot open data connection (use PASV)");
		return;
	}
	int ok = 1;
	for (;;) {
		if (g_stop) { ok = 0; break; }
		int r = sceIoRead(fd, g_xbuf, XFER_BUF);
		if (r < 0) { ok = 0; break; }
		if (r == 0) break;
		if (send_all_t(&g_ds, g_xbuf, r) < 0) { ok = 0; break; }
		awake_activity();
	}
	sceIoClose(fd);
	close_sock(&g_ds);
	reply(ok ? "226 Transfer complete" : "426 Transfer aborted");
}

static void do_stor(const char *arg, int append)
{
	uint64_t rest = g_rest;
	g_rest = 0;
	if (ftp_resolve(g_cwd, arg, g_unsafe, &g_pa) < 0 || g_pa.depth == 0) {
		reply("553 Bad file name");
		return;
	}
	if (!g_pa.writable) {
		reply("550 Read-only partition");
		return;
	}
	int flags = SCE_O_WRONLY | SCE_O_CREAT;
	if (append)
		flags |= SCE_O_APPEND;
	else if (!rest)
		flags |= SCE_O_TRUNC;
	SceUID fd = sceIoOpen(g_pa.sys, flags, 0666);
	if (fd < 0) {
		reply("550 Cannot create file");
		return;
	}
	if (rest && !append && sceIoLseek(fd, (SceOff)rest, SCE_SEEK_SET) != (SceOff)rest) {
		sceIoClose(fd);
		reply("554 Bad restart offset");
		return;
	}
	ulog("ftp: %s %s", append ? "APPE" : "STOR", g_pa.sys);
	reply("150 Ready to receive");
	if (data_accept() < 0) {
		sceIoClose(fd);
		reply("425 Cannot open data connection (use PASV)");
		return;
	}
	int ok = 1;
	for (;;) {
		int r = recv_t(&g_ds, g_xbuf, XFER_BUF);
		if (r < 0) { ok = 0; break; }
		if (r == 0) break;
		if (write_all(fd, g_xbuf, r) < 0) { ok = -1; break; }
		awake_activity();
	}
	if (sceIoClose(fd) < 0 && ok == 1)
		ok = -1;
	close_sock(&g_ds);
	if (ok == 1)
		reply("226 Transfer complete");
	else if (ok < 0)
		reply("452 Write failed (disk full?)");
	else
		reply("426 Transfer aborted; partial file kept (resume with REST)");
}

static int write_target(const char *arg, FtpPath *p)
{
	if (ftp_resolve(g_cwd, arg, g_unsafe, p) < 0 || p->depth == 0) {
		reply("550 Bad path");
		return -1;
	}
	if (!p->writable) {
		reply("550 Read-only partition");
		return -1;
	}
	return 0;
}

static int token_eq(const char *a, const char *b)
{
	int la = (int)sceClibStrnlen(a, 65), lb = (int)sceClibStrnlen(b, 65);
	unsigned diff = (unsigned)(la ^ lb);
	int n = la < lb ? la : lb;
	for (int i = 0; i < n; i++)
		diff |= (unsigned char)(a[i] ^ b[i]);
	return lb == 0 || (lb >= 16 && diff == 0);   /* lb == 0: open mode (no token) */
}

static int str_eq(const char *a, const char *b)
{
	while (*a && *a == *b) { a++; b++; }
	return *a == *b;
}

/* ---- one control session ---- */

static void session(void)
{
	static char line[FTP_LINE];
	int authed = 0, user_ok = 0, got_user = 0, fails = 0;
	g_cwd[0] = '/';
	g_cwd[1] = 0;
	g_rnfr[0] = 0;
	g_rest = 0;
	uint64_t connected = now_us();
	reply("220 vita-remote FTP ready");
	for (;;) {
		uint64_t wait = CTRL_IDLE_US;
		if (!authed) {                     /* login must finish within 30 s */
			uint64_t used = now_us() - connected;
			if (used >= FTP_PREAUTH_US) {
				reply("421 Login timeout");
				break;
			}
			wait = FTP_PREAUTH_US - used;
		}
		int n = ctl_read(line, wait);
		if (n == -3) {
			ulog("ftp: idle session closed, another client is waiting");
			reply("421 Idle session closed: another client connected");
			break;
		}
		if (n == -2) {
			reply("500 Line too long");
			continue;
		}
		if (n < 0) {
			if (!authed && now_us() - connected >= FTP_PREAUTH_US)
				reply("421 Login timeout");
			break;
		}
		if (authed) {
			g_last = now_us();             /* only authenticated activity counts */
			awake_activity();
		}
		char *v, *arg;
		if (ftp_split(line, &v, &arg) < 0) {
			reply("500 Syntax error");
			continue;
		}
		if (str_eq(v, "QUIT")) {
			reply("221 Bye");
			break;
		}
		if (str_eq(v, "USER")) {
			got_user = 1;
			user_ok = str_eq(arg, "pv");
			if (authed)                        /* re-login: give the session back */
				awake_session(AWAKE_FTP, -1);
			authed = 0;
			reply("331 Password required");
			continue;
		}
		if (str_eq(v, "PASS")) {
			if (!got_user) {
				reply("503 Send USER first");
				continue;
			}
			if (authed) {
				reply("230 Already logged in");
			} else if (user_ok && token_eq(arg, g_pass)) {
				authed = 1;
				g_last = now_us();
				ulog("ftp: client logged in");
				awake_session(AWAKE_FTP, 1);    /* paired with the -1 on exit/re-USER */
				reply("230 Logged in");
			} else {
				ulog("ftp: login failed");
				sceKernelDelayThread(1000 * 1000);
				reply("530 Login incorrect");
				if (++fails >= 3)
					break;
			}
			sceClibMemset(line, 0, sizeof(line));     /* drop the password */
			continue;
		}
		if (str_eq(v, "SYST")) { reply("215 UNIX Type: L8"); continue; }
		if (str_eq(v, "NOOP")) { reply("200 OK"); continue; }
		if (str_eq(v, "FEAT")) {
			reply("211-Features:\r\n PASV\r\n EPSV\r\n SIZE\r\n MDTM\r\n REST STREAM\r\n"
			      " MLSD\r\n UTF8\r\n211 End");
			continue;
		}
		if (str_eq(v, "OPTS")) { reply("200 OK"); continue; }
		if (!authed) {
			reply("530 Please login with USER and PASS");
			continue;
		}
		if (str_eq(v, "PWD") || str_eq(v, "XPWD")) {
			reply("257 \"%s\" is the current directory", g_cwd);
		} else if (str_eq(v, "CWD") || str_eq(v, "XCWD")) {
			if (ftp_resolve(g_cwd, arg, g_unsafe, &g_pa) == 0 && is_dir(&g_pa)) {
				sceClibSnprintf(g_cwd, sizeof(g_cwd), "%s", g_pa.vpath);
				reply("250 OK");
			} else {
				reply("550 No such directory");
			}
		} else if (str_eq(v, "CDUP") || str_eq(v, "XCUP")) {
			char par[FTP_PATH_MAX];
			ftp_parent(g_cwd, par);
			sceClibSnprintf(g_cwd, sizeof(g_cwd), "%s", par);
			reply("250 OK");
		} else if (str_eq(v, "TYPE")) {
			reply("200 Type set");                      /* always binary */
		} else if (str_eq(v, "MODE")) {
			reply((arg[0] | 0x20) == 's' ? "200 OK" : "504 Only stream mode");
		} else if (str_eq(v, "STRU")) {
			reply((arg[0] | 0x20) == 'f' ? "200 OK" : "504 Only file structure");
		} else if (str_eq(v, "PASV")) {
			unsigned char ip[4];
			int port;
			if (pasv_open(ip, &port) < 0)
				reply("425 Cannot open passive port");
			else
				reply("227 Entering Passive Mode (%u,%u,%u,%u,%d,%d)", ip[0], ip[1], ip[2],
				      ip[3], port >> 8, port & 0xFF);
		} else if (str_eq(v, "EPSV")) {
			unsigned char ip[4];
			int port;
			if (pasv_open(ip, &port) < 0)
				reply("425 Cannot open passive port");
			else
				reply("229 Entering Extended Passive Mode (|||%d|)", port);
		} else if (str_eq(v, "PORT") || str_eq(v, "EPRT")) {
			reply("502 Active mode not supported; use PASV");
		} else if (str_eq(v, "LIST")) {
			do_list(arg, 'L');
		} else if (str_eq(v, "NLST")) {
			do_list(arg, 'N');
		} else if (str_eq(v, "MLSD")) {
			do_list(arg, 'M');
		} else if (str_eq(v, "RETR")) {
			do_retr(arg);
		} else if (str_eq(v, "STOR")) {
			do_stor(arg, 0);
		} else if (str_eq(v, "APPE")) {
			do_stor(arg, 1);
		} else if (str_eq(v, "REST")) {
			if (ftp_parse_u64(arg, &g_rest) < 0) {
				g_rest = 0;
				reply("501 Bad offset");
			} else {
				reply("350 Restarting at %s", arg);
			}
		} else if (str_eq(v, "SIZE") || str_eq(v, "MDTM")) {
			SceIoStat st;
			if (ftp_resolve(g_cwd, arg, g_unsafe, &g_pa) < 0 || g_pa.depth == 0 ||
			    sceIoGetstat(g_pa.sys, &st) < 0 || SCE_S_ISDIR(st.st_mode)) {
				reply("550 No such file");
			} else if (v[0] == 'S') {
				char sz[24];
				uint64_t s = (uint64_t)st.st_size;
				int k = 23;
				sz[k] = 0;
				do { sz[--k] = (char)('0' + s % 10); s /= 10; } while (s && k > 0);
				reply("213 %s", sz + k);
			} else {
				reply("213 %04u%02u%02u%02u%02u%02u", st.st_mtime.year, st.st_mtime.month,
				      st.st_mtime.day, st.st_mtime.hour, st.st_mtime.minute, st.st_mtime.second);
			}
		} else if (str_eq(v, "DELE")) {
			if (write_target(arg, &g_pa) == 0) {
				int r = sceIoRemove(g_pa.sys);
				ulog("ftp: DELE %s -> 0x%08x", g_pa.sys, (unsigned)r);
				reply(r < 0 ? "550 Delete failed" : "250 Deleted");
			}
		} else if (str_eq(v, "MKD") || str_eq(v, "XMKD")) {
			if (write_target(arg, &g_pa) == 0) {
				int r = sceIoMkdir(g_pa.sys, 0777);
				ulog("ftp: MKD %s -> 0x%08x", g_pa.sys, (unsigned)r);
				if (r < 0)
					reply("550 Create failed");
				else
					reply("257 \"%s\" created", g_pa.vpath);
			}
		} else if (str_eq(v, "RMD") || str_eq(v, "XRMD")) {
			if (write_target(arg, &g_pa) == 0) {
				int r = sceIoRmdir(g_pa.sys);
				ulog("ftp: RMD %s -> 0x%08x", g_pa.sys, (unsigned)r);
				reply(r < 0 ? "550 Remove failed (not empty?)" : "250 Removed");
			}
		} else if (str_eq(v, "RNFR")) {
			SceIoStat st;
			if (write_target(arg, &g_pa) == 0) {
				if (sceIoGetstat(g_pa.sys, &st) < 0) {
					reply("550 No such file");
				} else {
					sceClibSnprintf(g_rnfr, sizeof(g_rnfr), "%s", g_pa.sys);
					reply("350 Ready for RNTO");
				}
			}
		} else if (str_eq(v, "RNTO")) {
			if (!g_rnfr[0]) {
				reply("503 Send RNFR first");
			} else if (!imp_ok((const void *)sceIoRename)) {
				reply("502 Rename unavailable");
			} else if (write_target(arg, &g_pb) == 0) {
				int r = sceIoRename(g_rnfr, g_pb.sys);
				ulog("ftp: RNTO %s -> %s = 0x%08x", g_rnfr, g_pb.sys, (unsigned)r);
				reply(r < 0 ? "550 Rename failed" : "250 Renamed");
			}
			g_rnfr[0] = 0;
		} else if (str_eq(v, "ABOR")) {
			reply("225 No transfer in progress");
		} else {
			reply("502 Command not implemented");
		}
	}
	close_sock(&g_pasv);
	close_sock(&g_ds);
	if (authed)
		awake_session(AWAKE_FTP, -1);
}

static int ftp_thread(SceSize args, void *argp)
{
	(void)args; (void)argp;
	int errs = 0;
	const char *why = "ftp off";
	g_last = now_us();
	while (!g_stop) {
		if (g_idle_min > 0 && now_us() - g_last > (uint64_t)g_idle_min * 60000000ull) {
			why = "ftp auto-off (idle timeout)";
			break;
		}
		unsigned int ip = 0;
		int c = __atomic_exchange_n(&g_next, -1, __ATOMIC_SEQ_CST);   /* a preempting client */
		if (c >= 0)
			ip = g_next_ip;
		else
			c = accept_peer(g_ls, &ip);
		if (c < 0) {
			if (g_stop)
				break;
			if (!is_timeout(c) && ++errs >= 5) {
				ulog("ftp: accept failing 0x%08x", (unsigned)c);
				why = "ftp auto-off (listener failed)";
				break;
			}
			sceKernelDelayThread(50 * 1000);
			continue;
		}
		errs = 0;
		sceClibMemset(&g_ctl, 0, sizeof(g_ctl));
		g_cs = c;
		g_peer_ip = ip;
		g_client = 1;
		ulog("ftp: client connected");
		session();
		close_sock(&g_cs);
		g_client = 0;
		ulog("ftp: client disconnected");
	}
	close_sock(&g_pasv);
	close_sock(&g_ds);
	close_sock(&g_cs);
	close_sock(&g_next);
	close_sock(&g_ls);
	sceClibMemset(g_pass, 0, sizeof(g_pass));
	g_xbuf = NULL;
	if (g_xmb >= 0) {
		sceKernelFreeMemBlock(g_xmb);
		g_xmb = -1;
	}
	ubootlog(why);
	g_state = FS_OFF;
	return 0;
}

/* ---- control from the main protocol server ---- */

static int read_small_file(const char *path, char *out, int cap)
{
	SceUID fd = sceIoOpen(path, SCE_O_RDONLY, 0);
	if (fd < 0)
		return -1;
	int n = sceIoRead(fd, out, cap - 1);
	sceIoClose(fd);
	if (n < 0)
		n = 0;
	while (n > 0 && (out[n - 1] == '\n' || out[n - 1] == '\r' || out[n - 1] == ' '))
		n--;
	out[n] = 0;
	return n;
}

static int parse_int(const char *s, int lo, int hi)
{
	int v = 0;
	if (!*s)
		return -1;
	for (; *s; s++) {
		if (*s < '0' || *s > '9' || v > hi)
			return -1;
		v = v * 10 + (*s - '0');
	}
	return (v < lo || v > hi) ? -1 : v;
}

static void reap(void)
{
	if (g_th >= 0 && g_state == FS_OFF) {
		SceUInt to = 2 * 1000 * 1000;
		if (sceKernelWaitThreadEnd(g_th, NULL, &to) >= 0) {
			sceKernelDeleteThread(g_th);
			g_th = -1;
		}
	}
}

static int ftp_on(int ac, char **av, char *msg, int len)
{
	reap();
	if (g_th >= 0 && g_stop)
		return sceClibSnprintf(msg, len, "err ftp still stopping (file operation finishing); retry"), -1;
	if (g_state != FS_OFF || g_th >= 0)
		return sceClibSnprintf(msg, len, "err ftp already on port=%d", g_port), -1;
	if (!g_net.socket || net_resolve_ftp() < 0)
		return sceClibSnprintf(msg, len, "err ftp network not ready"), -1;
	int port = FTP_DEFAULT_PORT, unsafe = 0, idle = 15;
	char b[80];
	if (read_small_file(PVR_DIR "/ftp.port", b, sizeof(b)) > 0) {
		int p = parse_int(b, 1024, 65535);
		if (p > 0)
			port = p;
	}
	for (int i = 0; i < ac; i++) {
		int v;
		if (str_eq(av[i], "unsafe"))
			unsafe = 1;
		else if (!sceClibStrncmp(av[i], "idle=", 5) && (v = parse_int(av[i] + 5, 0, 1440)) >= 0)
			idle = v;
		else if ((v = parse_int(av[i], 1024, 65535)) > 0)
			port = v;
		else
			return sceClibSnprintf(msg, len, "err ftp usage: ftp on [port 1024-65535] [unsafe] [idle=min]"), -1;
	}
	/* Password: ftp.token if present (must be valid), else the main token. */
	int n = read_small_file(PVR_DIR "/ftp.token", b, sizeof(b));
	if (n >= 0) {
		int ok = n >= 16 && n <= 64;
		for (int i = 0; ok && i < n; i++)
			ok = (b[i] >= '0' && b[i] <= '9') || (b[i] >= 'a' && b[i] <= 'z') ||
			     (b[i] >= 'A' && b[i] <= 'Z') || b[i] == '-' || b[i] == '_';
		if (!ok)
			return sceClibSnprintf(msg, len, "err ftp ftp.token invalid (16-64 of [0-9A-Za-z_-])"), -1;
		sceClibMemcpy(g_pass, b, n + 1);
	} else if (server_token(g_pass, sizeof(g_pass)) < 0) {
		return sceClibSnprintf(msg, len, "err ftp no token loaded"), -1;
	}

	/* 64 KiB transfer buffer, only while FTP is on (freed by the thread). */
	g_xmb = sceKernelAllocMemBlock("PvrFtpBuf", SCE_KERNEL_MEMBLOCK_TYPE_USER_RW, XFER_BUF, NULL);
	void *xb = NULL;
	if (g_xmb < 0 || sceKernelGetMemBlockBase(g_xmb, &xb) < 0 || !xb) {
		int e = g_xmb;
		if (g_xmb >= 0)
			sceKernelFreeMemBlock(g_xmb);
		g_xmb = -1;
		sceClibMemset(g_pass, 0, sizeof(g_pass));
		ulog("ftp: cannot allocate the 64 KiB transfer buffer (0x%08x)", (unsigned)e);
		return sceClibSnprintf(msg, len, "err ftp no memory for the 64 KiB buffer (0x%08x)",
		                       (unsigned)e), -1;
	}
	g_xbuf = xb;
	int s = -1, bound = 0, last = 0;
	for (int i = 0; i < FTP_PORT_TRIES && port + i <= 65535; i++) {
		s = g_net.socket("pvftp", SCE_NET_AF_INET, SCE_NET_SOCK_STREAM, 0);
		if (s < 0) {
			last = s;
			break;
		}
		/* No SO_REUSEADDR: an occupied port must fail, never be shared. */
		SceNetSockaddrIn a;
		sceClibMemset(&a, 0, sizeof(a));
		a.sin_len = sizeof(a);
		a.sin_family = SCE_NET_AF_INET;
		a.sin_port = (unsigned short)(((port + i) >> 8) | (((port + i) & 0xFF) << 8));
		a.sin_addr.s_addr = SCE_NET_INADDR_ANY;
		int r = g_net.bind(s, &a, sizeof(a));
		if (r >= 0)
			r = g_net.listen(s, 4);    /* up to 4 clients queue for the one session */
		if (r >= 0) {
			bound = port + i;
			break;
		}
		g_net.close(s);
		s = -1;
		last = r;
		ulog("ftp: port %d unavailable (0x%08x)", port + i, (unsigned)r);
		if (r != ERR_ADDRINUSE)
			break;
	}
	if (!bound) {
		sceClibMemset(g_pass, 0, sizeof(g_pass));
		g_xbuf = NULL;
		sceKernelFreeMemBlock(g_xmb);
		g_xmb = -1;
		return sceClibSnprintf(msg, len, "err ftp no free port from %d (0x%08x)", port,
		                       (unsigned)last), -1;
	}
	set_nbio(s);
	g_ls = s;
	g_port = bound;
	g_unsafe = unsafe;
	g_idle_min = idle;
	g_stop = 0;
	g_client = 0;
	g_cs = g_ds = g_pasv = g_next = -1;
	g_state = FS_ON;
	g_th = sceKernelCreateThread("PvrFtp", ftp_thread, FTP_PRIO, 0x4000, 0, 0, NULL);
	int r = g_th >= 0 ? sceKernelStartThread(g_th, 0, NULL) : g_th;
	if (r < 0) {
		if (g_th >= 0)
			sceKernelDeleteThread(g_th);
		g_th = -1;
		close_sock(&g_ls);
		g_state = FS_OFF;
		sceClibMemset(g_pass, 0, sizeof(g_pass));
		g_xbuf = NULL;
		sceKernelFreeMemBlock(g_xmb);
		g_xmb = -1;
		ulog("ftp: thread create/start failed 0x%08x", (unsigned)r);
		return sceClibSnprintf(msg, len, "err ftp thread start 0x%08x", (unsigned)r), -1;
	}
	char lg[96];
	sceClibSnprintf(lg, sizeof(lg), "ftp on port=%d unsafe=%d idle_min=%d", bound, unsafe, idle);
	ubootlog(lg);
	if (unsafe)
		ubootlog("ftp: UNSAFE mode - system partitions visible and WRITABLE");
	return sceClibSnprintf(msg, len, "ok ftp port=%d user=pv unsafe=%d idle_min=%d",
	                       bound, unsafe, idle), 0;
}

/* Stop and join; returns within ~3.5 s. The thread never blocks in sceNet
 * (all NBIO), so it sees g_stop within one 5 ms poll; only a slow sceIo call
 * (e.g. DELE of a huge file) can delay it. Then every FTP socket (listeners,
 * control, data) is closed from here so peers are released and the port
 * refuses at once, and g_stop stays set: the thread exits by itself after
 * that file call and reap() deletes it (ftp on refuses until then). */
void ftp_shutdown(void)
{
	if (g_th < 0)
		return;
	g_stop = 1;
	SceUInt to = 3000 * 1000;
	if (sceKernelWaitThreadEnd(g_th, NULL, &to) < 0) {
		ulog("ftp: thread busy 3 s (file I/O); closing all FTP sockets, it exits after that call");
		close_sock(&g_ls);
		close_sock(&g_pasv);
		close_sock(&g_cs);
		close_sock(&g_ds);
		close_sock(&g_next);
		to = 500 * 1000;
		if (sceKernelWaitThreadEnd(g_th, NULL, &to) < 0)
			return;                                  /* reaped later by reap() */
	}
	sceKernelDeleteThread(g_th);
	g_th = -1;
}

int ftp_port(void)
{
	return g_state == FS_ON ? g_port : 0;
}

/* `ftp on|off|status ...` from the main server: one reply line into msg. */
void ftp_cmd(int ac, char **av, char *msg, int len)
{
	if (ac >= 1 && str_eq(av[0], "on")) {
		ftp_on(ac - 1, av + 1, msg, len);
	} else if (ac == 1 && str_eq(av[0], "off")) {
		reap();
		if (g_th < 0) {
			sceClibSnprintf(msg, len, "ok ftp already off");
			return;
		}
		ftp_shutdown();
		if (g_th >= 0)
			sceClibSnprintf(msg, len, "ok ftp off (sockets closed; a file operation is finishing)");
		else
			sceClibSnprintf(msg, len, "ok ftp off");
	} else if (ac == 1 && str_eq(av[0], "status")) {
		reap();
		uint64_t idle_left = 0;
		if (g_state == FS_ON && g_idle_min > 0 && !g_client) {
			uint64_t used = (now_us() - g_last) / 1000000ull, lim = (uint64_t)g_idle_min * 60;
			idle_left = used < lim ? lim - used : 0;
		}
		sceClibSnprintf(msg, len, "ftp state=%s port=%d client=%d unsafe=%d idle_min=%d "
		                "idle_left_s=%u",
		                g_state != FS_ON ? "off" : g_stop ? "stopping" : "on", g_state == FS_ON ? g_port : 0,
		                g_client, g_unsafe, g_idle_min, (unsigned)idle_left);
	} else {
		sceClibSnprintf(msg, len, "err ftp usage: ftp on [port] [unsafe] [idle=min] | off | status");
	}
}
