/* shim_net.c - SceNet calls on BSD sockets for host tests (same sockaddr layout);
 * Vita error codes are 0x80410100 | errno (EAGAIN 35, EADDRINUSE 48, ECONNREFUSED 61 match).
 * Include after shim_io.c. */
#include <sys/socket.h>
#include <netinet/in.h>
#include <psp2common/net.h>

/* ---- SceNet over BSD sockets ---- */
static int verr(void) { return (int)(0x80410100u | (unsigned)(errno & 0xFF)); }
static int n_socket(const char *n, int d, int t, int p)
{
	int s = socket(AF_INET, SOCK_STREAM, 0);
	if (s < 0) return verr();
	int one = 1;
	setsockopt(s, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof(one));
	return s;
}
static int n_bind(int s, const void *a, unsigned l) { return bind(s, a, l) < 0 ? verr() : 0; }
static int n_listen(int s, int b) { return listen(s, b) < 0 ? verr() : 0; }
static int n_accept(int s, void *a, unsigned *l)
{
	int c = accept(s, a, (socklen_t *)l);
	if (c < 0) return verr();
	int one = 1;
	setsockopt(c, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof(one));
	return c;
}
static int n_recv(int s, void *b, unsigned n, int f) { ssize_t r = recv(s, b, n, f & MSG_DONTWAIT); return r < 0 ? verr() : (int)r; }
static int n_send(int s, const void *b, unsigned n, int f) { ssize_t r = send(s, b, n, f & MSG_DONTWAIT); return r < 0 ? verr() : (int)r; }
static int n_close(int s) { return close(s); }
static int n_getsockname(int s, void *a, unsigned *l) { return getsockname(s, a, (socklen_t *)l) < 0 ? verr() : 0; }
static int n_setsockopt(int s, int lv, int nm, const void *v, unsigned l)
{
	if (lv == SCE_NET_SOL_SOCKET && nm == SCE_NET_SO_NBIO) {
		int fl = fcntl(s, F_GETFL);
		return fcntl(s, F_SETFL, *(const int *)v ? fl | O_NONBLOCK : fl & ~O_NONBLOCK) < 0 ? verr() : 0;
	}
	/* FTP_SHIM_NO_TIMEO=1 models the fw 3.65 hang: timeouts are accepted but never fire,
	 * so a blocking recv/send/accept waits forever (code must poll instead). */
	if (lv == SCE_NET_SOL_SOCKET && (nm == SCE_NET_SO_RCVTIMEO || nm == SCE_NET_SO_SNDTIMEO) &&
	    getenv("FTP_SHIM_NO_TIMEO"))
		return 0;
	if (lv == SCE_NET_SOL_SOCKET && (nm == SCE_NET_SO_RCVTIMEO || nm == SCE_NET_SO_SNDTIMEO)) {
		int us = *(const int *)v;
		struct timeval tv = { us / 1000000, us % 1000000 };
		return setsockopt(s, SOL_SOCKET, nm == SCE_NET_SO_RCVTIMEO ? SO_RCVTIMEO : SO_SNDTIMEO,
		                  &tv, sizeof(tv)) < 0 ? verr() : 0;
	}
	return setsockopt(s, SOL_SOCKET, nm, v, l) < 0 ? verr() : 0;
}

