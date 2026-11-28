/* ftppath.c - pure helpers for the FTP server (no I/O, host-testable):
 * command splitting, the virtual path sandbox, and listing line formats.
 *
 * Virtual tree: "/" lists devices; "/ux0:/data/x" maps to "ux0:/data/x".
 * Only devices in k_devs exist. System partitions exist only in unsafe mode.
 * Any ".." component, backslash, control character, or ':' outside the device
 * component is rejected outright (no lexical climbing, so nothing can escape). */
#include <psp2/kernel/clib.h>
#include "user.h"

static const struct { const char *name; int system; } k_devs[] = {
	{ "ux0", 0 }, { "ur0", 0 }, { "uma0", 0 }, { "imc0", 0 }, { "grw0", 0 },
	{ "os0", 1 }, { "sa0", 1 }, { "vs0", 1 }, { "pd0", 1 }, { "tm0", 1 },
	{ "vd0", 1 }, { "ud0", 1 },
};
#define NDEVS ((int)(sizeof(k_devs) / sizeof(k_devs[0])))

int ftp_dev_count(void)
{
	return NDEVS;
}

/* Name of device i if it is visible in this mode, else NULL. */
const char *ftp_dev_name(int i, int unsafe)
{
	if (i < 0 || i >= NDEVS || (k_devs[i].system && !unsafe))
		return NULL;
	return k_devs[i].name;
}

static int dev_lookup(const char *s, int len, int unsafe)
{
	for (int i = 0; i < NDEVS; i++) {
		const char *n = k_devs[i].name;
		int k = 0;
		while (k < len && n[k] && n[k] == s[k])
			k++;
		if (k == len && !n[k])
			return (k_devs[i].system && !unsafe) ? -1 : i;
	}
	return -1;
}

/* Split "VERB arg..." in place. The verb is upper-cased (3-4 letters); arg is
 * the rest of the line (may contain spaces) or "" . Returns 0 or -1. */
int ftp_split(char *line, char **verb, char **arg)
{
	int n = 0;
	while (line[n] && line[n] != ' ') {
		char c = line[n];
		if (c >= 'a' && c <= 'z')
			line[n] = (char)(c - 32);
		else if (c < 'A' || c > 'Z')
			return -1;
		n++;
	}
	if (n < 3 || n > 4)
		return -1;
	*verb = line;
	if (line[n] == ' ') {
		line[n] = 0;
		*arg = line + n + 1;
	} else {
		*arg = line + n;
	}
	return 0;
}

static int append(char *out, int *len, int cap, const char *s, int n)
{
	if (*len + n >= cap)
		return -1;
	sceClibMemcpy(out + *len, s, n);
	*len += n;
	out[*len] = 0;
	return 0;
}

/* Resolve arg (absolute, "dev:..." or relative to cwd) into *o.
 * Returns 0, or -1 for anything outside the sandbox or malformed. */
int ftp_resolve(const char *cwd, const char *arg, int unsafe, FtpPath *o)
{
	char tmp[FTP_PATH_MAX * 2];
	int tl = 0;
	tmp[0] = 0;
	if (!arg)
		arg = "";
	if (sceClibStrnlen(arg, FTP_PATH_MAX + 1) > FTP_PATH_MAX)
		return -1;                          /* never resolve a silently truncated prefix */
	int abs = arg[0] == '/';
	for (int i = 0; arg[i] && arg[i] != '/'; i++)
		if (arg[i] == ':')
			abs = 1;                        /* "ux0:/x" style */
	if (!abs && append(tmp, &tl, sizeof(tmp), cwd, (int)sceClibStrnlen(cwd, FTP_PATH_MAX)) < 0)
		return -1;
	if (append(tmp, &tl, sizeof(tmp), "/", 1) < 0 ||
	    append(tmp, &tl, sizeof(tmp), arg, (int)sceClibStrnlen(arg, FTP_PATH_MAX + 1)) < 0)
		return -1;

	o->dev = -1;
	o->depth = 0;
	o->writable = 0;
	int vl = 0, sl = 0;
	o->vpath[0] = 0;
	o->sys[0] = 0;
	const char *p = tmp;
	while (*p) {
		while (*p == '/')
			p++;
		if (!*p)
			break;
		const char *c = p;
		while (*p && *p != '/')
			p++;
		int cl = (int)(p - c);
		for (int i = 0; i < cl; i++) {
			unsigned char ch = (unsigned char)c[i];
			if (ch < 0x20 || ch == 0x7F || ch == '\\')
				return -1;
			if (ch == ':' && !(o->dev < 0 && i == cl - 1))
				return -1;                  /* ':' only ends the device name */
		}
		if (cl == 1 && c[0] == '.')
			continue;
		if (cl == 2 && c[0] == '.' && c[1] == '.')
			return -1;
		if (o->dev < 0) {
			if (cl < 2 || c[cl - 1] != ':')
				return -1;                  /* first component must be "dev:" */
			int d = dev_lookup(c, cl - 1, unsafe);
			if (d < 0)
				return -1;
			o->dev = d;
			o->writable = !k_devs[d].system || unsafe;
			if (append(o->vpath, &vl, FTP_PATH_MAX, "/", 1) < 0 ||
			    append(o->vpath, &vl, FTP_PATH_MAX, c, cl) < 0 ||
			    append(o->sys, &sl, FTP_PATH_MAX, c, cl) < 0 ||
			    append(o->sys, &sl, FTP_PATH_MAX, "/", 1) < 0)
				return -1;
			continue;
		}
		if (append(o->vpath, &vl, FTP_PATH_MAX, "/", 1) < 0 ||
		    append(o->vpath, &vl, FTP_PATH_MAX, c, cl) < 0 ||
		    (o->depth && append(o->sys, &sl, FTP_PATH_MAX, "/", 1) < 0) ||
		    append(o->sys, &sl, FTP_PATH_MAX, c, cl) < 0)
			return -1;
		o->depth++;
	}
	if (o->dev < 0) {
		o->vpath[0] = '/';
		o->vpath[1] = 0;
	}
	return 0;
}

/* Parent of a resolved virtual path ("/ux0:/a/b" -> "/ux0:/a", "/ux0:" -> "/"). */
void ftp_parent(const char *vpath, char *out)
{
	int n = (int)sceClibStrnlen(vpath, FTP_PATH_MAX - 1);
	sceClibMemcpy(out, vpath, n);
	out[n] = 0;
	while (n > 1 && out[n - 1] != '/')
		n--;
	if (n > 1)
		n--;                                /* drop the separator */
	out[n > 0 ? n : 1] = 0;
	if (n <= 0)
		out[0] = '/';
}

static int put_u64(char *o, uint64_t v)
{
	char t[24];
	int n = 0;
	do { t[n++] = (char)('0' + v % 10); v /= 10; } while (v);
	for (int i = 0; i < n; i++)
		o[i] = t[n - 1 - i];
	o[n] = 0;
	return n;
}

/* One listing line ending in CRLF. style: 'L' LIST, 'M' MLSD, 'N' NLST.
 * Returns length, or -1 if it does not fit (the entry is then skipped). */
int ftp_list_line(char *out, int cap, int style, const char *name, int isdir,
                  uint64_t size, const SceDateTime *t)
{
	static const char *const mon[12] = { "Jan", "Feb", "Mar", "Apr", "May", "Jun",
	                                     "Jul", "Aug", "Sep", "Oct", "Nov", "Dec" };
	char sz[24];
	put_u64(sz, size);
	unsigned m = (t && t->month >= 1 && t->month <= 12) ? t->month : 1;
	int n;
	if (style == 'N')
		n = sceClibSnprintf(out, cap, "%s\r\n", name);
	else if (style == 'M')
		n = sceClibSnprintf(out, cap, "type=%s;size=%s;modify=%04u%02u%02u%02u%02u%02u; %s\r\n",
		                    isdir ? "dir" : "file", sz, t ? t->year : 1970, m, t ? t->day : 1,
		                    t ? t->hour : 0, t ? t->minute : 0, t ? t->second : 0, name);
	else
		n = sceClibSnprintf(out, cap, "%s 1 vita vita %s %s %2u %02u:%02u %s\r\n",
		                    isdir ? "drwxrwxrwx" : "-rw-rw-rw-", sz, mon[m - 1],
		                    t ? t->day : 1, t ? t->hour : 0, t ? t->minute : 0, name);
	return (n > 0 && n < cap) ? n : -1;
}

/* Parse a decimal uint64 (REST). Returns 0 or -1. */
int ftp_parse_u64(const char *s, uint64_t *out)
{
	uint64_t v = 0;
	if (!*s)
		return -1;
	for (; *s; s++) {
		if (*s < '0' || *s > '9' || v > 0x0CCCCCCCCCCCCCCBull)
			return -1;
		v = v * 10 + (uint64_t)(*s - '0');
	}
	*out = v;
	return 0;
}
