/* user.h - declarations shared by the plusvita_remote.suprx sources. */
#ifndef PVR_USER_H
#define PVR_USER_H
#include <psp2/types.h>
#include <stdint.h>
#include "../common.h"

/* ---- imports.c: runtime-resolved functions (never call one that is NULL) ---- */
/* Weak import connected? (turbo user/imports.h pattern: an unresolved weak
 * stub is "sub r12, pc, #8 ; mov pc, #0" and would jump to address 0.) */
int imp_ok(const void *fn);
void *resolve_or_weak(const char *mod, uint32_t lib, uint32_t nid, const void *weak);

typedef struct PvrNet {
	int (*socket)(const char *name, int domain, int type, int protocol);
	int (*bind)(int s, const void *addr, unsigned int len);
	int (*listen)(int s, int backlog);
	int (*accept)(int s, void *addr, unsigned int *len);
	int (*recv)(int s, void *buf, unsigned int len, int flags);
	int (*send)(int s, const void *buf, unsigned int len, int flags);
	int (*close)(int s);
	int (*setsockopt)(int s, int level, int name, const void *val, unsigned int len);
	/* optional, FTP only (net_resolve_ftp): */
	int (*getsockname)(int s, void *addr, unsigned int *len);
} PvrNet;
extern PvrNet g_net;
int net_resolve(void);          /* 0 when the 8 core g_net members are non-NULL */
int net_resolve_ftp(void);      /* 0 when getsockname is resolved too */

typedef struct PvrPromoter {
	int (*init)(void);
	int (*exit)(void);
	int (*promote_rif)(const char *path, int sync);
	int (*get_result)(int *res);
} PvrPromoter;
/* Loads ScePromoterUtil and fills *p. Returns 0 on success (then the caller
 * owns Init/Exit and must call promoter_release), PROMOTER_BUSY if it was
 * already loaded by someone else (we must not Init/Exit their instance), or
 * -1 if it cannot be loaded/resolved. */
#define PROMOTER_BUSY (-2)
int  promoter_acquire(PvrPromoter *p);
void promoter_release(void);

/* ---- ulog.c ---- */
void ulog(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
void ubootlog(const char *msg);
void ubootlog_trim(void);
int  file_exists(const char *path);
void ensure_dirs(void);

/* ---- server.c ---- */
int  server_start(void);
void server_stop(void);
int  server_token(char *out, int cap);    /* copies the loaded token; returns its length */
int  server_client(void);                 /* 1 while a client socket is open */
int  server_trylock(void);                /* 1 = got the command lock (never blocks); then server_unlock() */
void server_unlock(void);

/* ---- status.c: status.txt / cmd.txt for the Settings page (pvstatus.h) ---- */
void act_set(const char *label);          /* current operation shown under the on-screen banner (4 s) */
void status_tick(void);                   /* once a second, awake thread */
void status_off(void);                    /* final status.txt "state=off"; drops pending cmd.txt */

/* ---- onoff.c: the enabled switch (boot gate + live off) ---- */
int  onoff_want(void);                    /* enabled file present and no safe-mode file */
void onoff_mirror(int on);                /* ur0:data/pvremote/enabled for the overlay module */
int  onoff_tick(void);                    /* awake thread, 1/s: 1 = switched off, shut down now */
void onoff_shutdown(int from_awake);      /* stop every thread/socket the module owns */
void apps_stop(void);                     /* apps.c: join the uninstall worker */
void perf_stop(void);                     /* perf.c: cancel+join netping/speedtest, restore clocks */
void unlock_stop(void);                   /* unlock.c: stop+join the boot auto-unlock thread */

/* ---- ftp.c / ftppath.c ---- */
#define FTP_PATH_MAX 256
typedef struct FtpPath {
	char vpath[FTP_PATH_MAX];   /* "/", "/ux0:", "/ux0:/a/b"            */
	char sys[FTP_PATH_MAX];     /* "", "ux0:/", "ux0:/a/b"               */
	int  dev;                   /* device index, -1 = virtual root       */
	int  depth;                 /* components below the device           */
	int  writable;
} FtpPath;
void ftp_cmd(int ac, char **av, char *msg, int len);
void ftp_shutdown(void);
int  ftp_port(void);                      /* 0 = off */
int  ftp_split(char *line, char **verb, char **arg);
int  ftp_resolve(const char *cwd, const char *arg, int unsafe, FtpPath *out);
void ftp_parent(const char *vpath, char *out);
int  ftp_dev_count(void);
const char *ftp_dev_name(int i, int unsafe);
int  ftp_list_line(char *out, int cap, int style, const char *name, int isdir,
                   uint64_t size, const SceDateTime *t);
int  ftp_parse_u64(const char *s, uint64_t *out);

/* ---- launch.c ---- */
typedef struct LaunchOps {
	void     (*titles)(char t[2][16]);       /* framebuffer owner title ids  */
	int      (*destroy)(void);               /* close the running app        */
	int      (*launch)(const char *uri);
	void     (*sleep_ms)(int ms);
	uint64_t (*now_ms)(void);
	void     (*log)(const char *msg);
	void     (*logx)(const char *msg, int code);
	int      (*apps)(int *ids, int max);     /* running app ids; <0 or NULL = unknown */
} LaunchOps;
#define PVR_LAUNCH_NOT_STARTED (-0x7E000101)
int launch_title(const char *target, int keep, const LaunchOps *ops);

/* ---- crash.c / apps.c / sys.c: text commands. Return body length (>=0), -2 = not this module's
 * command. A body starting "err " or containing no '\n' is sent as one reply line, otherwise as
 * "text <len>" + body. */
int crash_cmd(int ac, char **av, char *out, int cap);
int apps_cmd(int ac, char **av, char *out, int cap);
int sys_cmd(int ac, char **av, char *out, int cap);
int sysinfo_cmd(int ac, char **av, char *out, int cap);   /* sysinfo.c: sysinfo storage wifi battery modules */

/* ---- unlock.c: lock-screen unlock command + boot auto-unlock thread ---- */
int  unlock_cmd(int ac, char **av, char *out, int cap);
void unlock_auto_start(void);             /* only if ux0:data/pvremote/autounlock.on exists */
int  pick_fb(const char *arg);            /* server.c: framebuffer index being refreshed */

/* ---- awake.c ---- */
void awake_start(void);
void awake_stop(void);
#define AWAKE_MAIN 0
#define AWAKE_FTP  1
void awake_session(int which, int delta);
void awake_activity(void);                /* client command / transfer progress */
int  awake_active(void);
const char *awake_info(void);            /* "on" | "off" | "off(no thread)" */
const char *awake_mode(void);            /* "auto" | "on" | "off" */
void awake_cmd(int ac, char **av, char *msg, int len);

/* ---- perf.c ---- */
int  perf_handles(const char *cmd);
void perf_cmd(int ac, char **av, char *msg, int len);

/* ---- metrics.c: fps / threads / cpu ---- */
int  metrics_cmd(int ac, char **av, char *out, int cap);   /* ext-command convention */
void metrics_cpu(char *out, int cap);
void metrics_stop(void);

/* ---- inputrec.c: physical-input recorder (SceShell-visible input only) ---- */
int  inputrec_cmd(int ac, char **av, char *out, int cap);   /* ext-command convention */
void inputrec_stop(void);

/* ---- install.c ---- */
int  install_begin(const char *path, int popup, char *err, int errlen);   /* 0 = worker started */
void install_status(char *out, int outlen);
int  install_busy(void);
void install_stop(void);

/* ---- popup.c: install progress notification (needs PVR_POPUP_FLAG; never blocks) ---- */
void popup_start(const char *path);
void popup_stop(void);

/* ---- unzip.c ---- */
typedef struct UnzipProgress {
	volatile uint32_t done, total;
} UnzipProgress;
/* Extracts zip `path` under `dst` (no trailing slash). work: >= UNZIP_WORK bytes. */
#define UNZIP_WORK (0x40000)
int unzip_all(const char *path, const char *dst, void *work, UnzipProgress *pr,
              volatile int *cancel, char *err, int errlen);

/* ---- sha1.c ---- */
void sha1(const void *data, uint32_t len, uint8_t out[20]);

/* ---- stream.c: live view ---- */
int stream_active(void);
int stream_start(int scale, int *w, int *h);
void stream_stop(void);
int stream_frame(int idx, void *band, const uint8_t **out);

#endif
