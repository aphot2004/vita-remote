/* ftp_test.c - compiles the REAL user/ftp.c + user/ftppath.c on the Mac.
 * 1) unit tests of the command splitter / path sandbox / listing format;
 * 2) a driver for ftp_e2e.py: "ftp_test ROOT TOKEN" then stdin commands
 *    ("on <args>", "off", "status", "exit"); each reply is printed on one line.
 * SceNet calls are mapped onto BSD sockets (same sockaddr layout); Vita error
 * codes are 0x80410100 | errno (EAGAIN 35, EADDRINUSE 48, ECONNREFUSED 61 match). */
#include <assert.h>
#include <signal.h>
#include "shim_io.c"

#include "shim_net.c"

PvrNet g_net;
int net_resolve_ftp(void) { g_net.getsockname = n_getsockname; return 0; }
static char g_tok[65];
int server_token(char *out, int cap) { snprintf(out, cap, "%s", g_tok); return (int)strlen(g_tok); }
int imp_ok(const void *fn) { return 1; }
void ulog(const char *fmt, ...) { va_list ap; va_start(ap, fmt); fprintf(stderr, "[ulog] "); vfprintf(stderr, fmt, ap); va_end(ap); fprintf(stderr, "\n"); }
void ubootlog(const char *m) { fprintf(stderr, "[boot] %s\n", m); }
static int g_sessions;
void awake_session(int w, int d) { g_sessions += d; }
void awake_activity(void) {}

#include "../user/ftppath.c"
#include "../user/ftp.c"

static void unit_tests(void)
{
	FtpPath p;
	char b[64], par[FTP_PATH_MAX];
	char *v, *a;
	strcpy(b, "retr my file.bin");
	assert(ftp_split(b, &v, &a) == 0 && !strcmp(v, "RETR") && !strcmp(a, "my file.bin"));
	strcpy(b, "pwd");
	assert(ftp_split(b, &v, &a) == 0 && !strcmp(v, "PWD") && !*a);
	strcpy(b, "X1 a"); assert(ftp_split(b, &v, &a) < 0);
	strcpy(b, "TOOLONG a"); assert(ftp_split(b, &v, &a) < 0);
	strcpy(b, ""); assert(ftp_split(b, &v, &a) < 0);

	assert(ftp_resolve("/", "", 0, &p) == 0 && p.dev < 0 && !strcmp(p.vpath, "/"));
	{   /* an over-long arg is refused, not truncated to a (valid) prefix */
		char big[400];
		memset(big, 'a', sizeof(big)); memcpy(big, "ux0:/", 5); big[300] = 0;
		assert(ftp_resolve("/", big, 0, &p) < 0);
		big[250] = 0;
		assert(ftp_resolve("/", big, 0, &p) == 0);
	}
	assert(ftp_resolve("/", "ux0:", 0, &p) == 0 && !strcmp(p.sys, "ux0:/") && p.depth == 0 && p.writable);
	assert(ftp_resolve("/ux0:/data", "x.vpk", 0, &p) == 0 && !strcmp(p.sys, "ux0:/data/x.vpk") &&
	       !strcmp(p.vpath, "/ux0:/data/x.vpk") && p.depth == 2);
	assert(ftp_resolve("/ux0:", "/ur0:/tai/./config.txt", 0, &p) == 0 && !strcmp(p.sys, "ur0:/tai/config.txt"));
	assert(ftp_resolve("/", "ux0:/data//a", 0, &p) == 0 && !strcmp(p.sys, "ux0:/data/a"));
	/* traversal and malformed */
	assert(ftp_resolve("/ux0:/data", "..", 0, &p) < 0);
	assert(ftp_resolve("/ux0:/data", "../../os0:", 0, &p) < 0);
	assert(ftp_resolve("/ux0:", "a/../../x", 0, &p) < 0);
	assert(ftp_resolve("/ux0:", "a\\b", 0, &p) < 0);
	assert(ftp_resolve("/ux0:", "a:b", 0, &p) < 0);
	assert(ftp_resolve("/", "/data", 0, &p) < 0);           /* not a device */
	assert(ftp_resolve("/", "/foo0:/x", 0, &p) < 0);        /* unknown device */
	assert(ftp_resolve("/", "/ux0", 0, &p) < 0);
	/* partitions */
	assert(ftp_resolve("/", "/os0:/", 0, &p) < 0);
	assert(ftp_resolve("/", "/vs0:/x", 0, &p) < 0);
	assert(ftp_resolve("/", "/os0:/x", 1, &p) == 0 && p.writable);
	assert(ftp_dev_name(0, 0) && !strcmp(ftp_dev_name(0, 0), "ux0"));
	int sys_hidden = 0;
	for (int i = 0; i < ftp_dev_count(); i++)
		if (!ftp_dev_name(i, 0) && ftp_dev_name(i, 1)) sys_hidden++;
	assert(sys_hidden == 7);
	/* lengths */
	char longp[600];
	memset(longp, 'a', sizeof(longp) - 1); longp[sizeof(longp) - 1] = 0;
	assert(ftp_resolve("/ux0:", longp, 0, &p) < 0);
	/* parent */
	ftp_parent("/ux0:/a/b", par); assert(!strcmp(par, "/ux0:/a"));
	ftp_parent("/ux0:/a", par); assert(!strcmp(par, "/ux0:"));
	ftp_parent("/ux0:", par); assert(!strcmp(par, "/"));
	ftp_parent("/", par); assert(!strcmp(par, "/"));
	/* listing */
	SceDateTime t = { 2026, 11, 26, 4, 5, 6, 0 };
	char l[128];
	assert(ftp_list_line(l, sizeof(l), 'L', "f.bin", 0, 5000000000ull, &t) > 0 &&
	       !strcmp(l, "-rw-rw-rw- 1 vita vita 5000000000 Nov 26 04:05 f.bin\r\n"));
	assert(ftp_list_line(l, sizeof(l), 'M', "d", 1, 0, &t) > 0 &&
	       !strcmp(l, "type=dir;size=0;modify=20261126040506; d\r\n"));
	assert(ftp_list_line(l, 8, 'N', "verylongname", 0, 0, &t) < 0);
	uint64_t u;
	assert(ftp_parse_u64("123456789012", &u) == 0 && u == 123456789012ull);
	assert(ftp_parse_u64("12a", &u) < 0 && ftp_parse_u64("", &u) < 0 &&
	       ftp_parse_u64("99999999999999999999", &u) < 0);
	fprintf(stderr, "ftp unit tests OK\n");
}

int main(int argc, char **argv)
{
	signal(SIGPIPE, SIG_IGN);
	unit_tests();
	if (argc < 3)
		return 0;
	snprintf(g_root, sizeof(g_root), "%s", argv[1]);
	snprintf(g_tok, sizeof(g_tok), "%s", argv[2]);
	g_net = (PvrNet){ n_socket, n_bind, n_listen, n_accept, n_recv, n_send, n_close, n_setsockopt, 0 };
	char line[256], msg[256];
	setvbuf(stdout, NULL, _IOLBF, 0);
	while (fgets(line, sizeof(line), stdin)) {
		line[strcspn(line, "\r\n")] = 0;
		char *av[8];
		int ac = 0;
		for (char *t = strtok(line, " "); t && ac < 8; t = strtok(NULL, " "))
			av[ac++] = t;
		if (ac == 1 && !strcmp(av[0], "exit"))
			break;
		if (ac == 1 && !strcmp(av[0], "allocfail")) {
			g_shim_alloc_fail = 1;
			printf("ok\n");
			continue;
		}
		if (ac == 1 && !strcmp(av[0], "blocks")) {
			printf("blocks=%d\n", g_shim_live_blocks);
			continue;
		}
		if (ac == 1 && !strcmp(av[0], "prio")) {
			printf("prio=0x%X\n", g_th >= 0 ? g_shth[g_th].prio : 0);
			continue;
		}
		if (ac == 1 && !strcmp(av[0], "sessions")) {
			printf("sessions=%d\n", g_sessions);
			continue;
		}
		ftp_cmd(ac, av, msg, sizeof(msg));
		printf("%s\n", msg);
	}
	ftp_shutdown();
	return 0;
}
