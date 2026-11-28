/* pvstatus.h - the file channel between the SceShell plugin (user/status.c) and the Settings
 * module (settings/settings.c), which run in different processes.
 *   status.txt: "key=value\n" lines written by status.c (<= PVS_MAX bytes).
 *   cmd.txt:    one command per line appended by Settings; status.c renames it away, then runs
 *               only lines that EXACTLY match pvs_cmds[] (anything else is dropped).
 * Freestanding (no libc): the Settings module has none. Host-tested in test/status_test.c. */
#ifndef PVSTATUS_H
#define PVSTATUS_H

#define PVS_DIR      "ux0:data/pvremote"
#define PVS_STATUS   PVS_DIR "/status.txt"
#define PVS_STATUS_T PVS_DIR "/status.tmp"
#define PVS_CMD      PVS_DIR "/cmd.txt"
#define PVS_CMD_WORK PVS_DIR "/cmd.work"
#define PVS_MAX      512
#define PVS_CMD_MAX  128

enum { PVC_NONE = -1, PVC_FTP_ON, PVC_FTP_OFF, PVC_AWAKE_AUTO, PVC_AWAKE_ON, PVC_AWAKE_OFF,
       PVC_RESTART, PVC_N };
static const char *const pvs_cmds[PVC_N] = {
	"ftp on", "ftp off", "awake auto", "awake on", "awake off", "restart"
};

static inline int pvs_len(const char *s) { int n = 0; while (s && s[n]) n++; return n; }

/* Whole-line match of s[0..n) (a trailing '\r' is ignored) -> PVC_*, else PVC_NONE. */
static inline int pvs_cmd_parse(const char *s, int n)
{
	if (n > 0 && s[n - 1] == '\r')
		n--;
	for (int i = 0; i < PVC_N; i++) {
		const char *c = pvs_cmds[i];
		int j = 0;
		while (j < n && c[j] && c[j] == s[j])
			j++;
		if (j == n && !c[j])
			return i;
	}
	return PVC_NONE;
}

/* Value of the "key=" line in buf[0..n) into out (always NUL-terminated, printable ASCII only,
 * truncated to cap-1). Returns its length, or -1 (out = "") when the key is absent. */
static inline int pvs_get(const char *buf, int n, const char *key, char *out, int cap)
{
	int kl = pvs_len(key);
	if (cap <= 0)
		return -1;
	out[0] = 0;
	for (int i = 0; i < n;) {
		int e = i;
		while (e < n && buf[e] != '\n')
			e++;
		int k = 0;
		while (k < kl && i + k < e && buf[i + k] == key[k])
			k++;
		if (k == kl && i + kl < e && buf[i + kl] == '=') {
			int o = 0;
			for (int p = i + kl + 1; p < e && o < cap - 1; p++)
				if (buf[p] >= 0x20 && buf[p] < 0x7F)
					out[o++] = buf[p];
			out[o] = 0;
			return o;
		}
		i = e + 1;
	}
	return -1;
}

/* Bounded append: dst holds at most cap-1 chars; returns the new length. */
static inline int pvs_cat(char *dst, int at, int cap, const char *s)
{
	while (s && *s && at < cap - 1)
		dst[at++] = *s++;
	if (cap > 0)
		dst[at < cap ? at : cap - 1] = 0;
	return at;
}

#endif
