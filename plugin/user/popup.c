/* popup.c - on-screen install progress while a remote `install` runs.
 *
 * Why not sceMsgDialog (modal progress bar): SceCommonDialog only draws when the
 * owning process renders frames itself and passes its GXM colour surface + display
 * sync object to sceCommonDialogUpdate() every frame. A plugin inside SceShell owns
 * no GXM context and SceShell's UI is PAF, so the dialog would never appear (or
 * would fight SceShell's own dialog state). Not used.
 *
 * Used instead: SceNotificationUtil, the system notification area (the same
 * progress bubble the PS Store's background downloads use). NOT modal: it tells a
 * person holding the Vita what is happening; it does not lock input.
 *
 * Fail closed: everything is resolved at runtime and NULL-checked; any failure
 * only means no popup. Runs on its own thread that polls install_status(), so the
 * install worker is never slowed or blocked; the thread always Finishes the
 * notification it began and gives up after 10 min (watchdog). Gated by the file
 * PVR_POPUP_FLAG (opt-in) and the client's per-install `nopopup` option. */
#include <psp2/kernel/clib.h>
#include <psp2/kernel/threadmgr.h>
#include <psp2/notificationutil.h>
#include <psp2/sysmodule.h>
#include "user.h"
#include "popup_util.h"

#define LIB_NOTIF      0xE19097C3u
#define LIB_NOTIF_PROG 0x75602769u
#define LIB_SYSMODULE  0x03FCF19Du
#define POLL_US        500000
#define WATCHDOG_POLLS (10 * 60 * 2)     /* 10 min at POLL_US */

static int (*n_begin)(SceNotificationUtilProgressInitParam *);
static int (*n_update)(SceNotificationUtilProgressUpdateParam *);
static int (*n_finish)(SceNotificationUtilProgressFinishParam *);
static int (*n_send)(const SceWChar16 *);

static SceUID       g_pth = -1;
static volatile int g_stop;
static char         g_label[40];

static union {                           /* popup thread only; one popup at a time */
	SceNotificationUtilProgressInitParam   init;
	SceNotificationUtilProgressUpdateParam upd;
	SceNotificationUtilProgressFinishParam fin;
	SceWChar16 text[0x410 / 2];          /* sceNotificationUtilSendNotification needs 0x410 bytes */
} g_p;

static void on_event(int id) { (void)id; }

static void *rs(uint32_t lib, uint32_t nid)
{
	return resolve_or_weak("SceNotificationUtil", lib, nid, NULL);
}

static int resolve_notif(void)
{
	n_send   = rs(LIB_NOTIF, 0xDE6F33F4);
	n_begin  = rs(LIB_NOTIF_PROG, 0xFD0769B0);
	n_update = rs(LIB_NOTIF_PROG, 0xD9890A65);
	n_finish = rs(LIB_NOTIF_PROG, 0x8CD688A1);
	if (!n_begin || !n_update || !n_finish)
		n_begin = NULL, n_update = NULL, n_finish = NULL;
	return (n_begin || n_send) ? 0 : -1;
}

static int notif_load(void)
{
	if (resolve_notif() == 0)
		return 0;
	/* ponytail: loaded into SceShell and never unloaded (someone else may share it). */
	int (*load)(SceSysmoduleModuleId) = resolve_or_weak("SceSysmodule", LIB_SYSMODULE,
	        0x79A0160A, (const void *)sceSysmoduleLoadModule);
	int r = load ? load(SCE_SYSMODULE_NOTIFICATION_UTIL) : -1;
	ulog("popup: load NotificationUtil = 0x%08x", (unsigned)r);
	return r < 0 ? -1 : resolve_notif();
}

static void send_plain(const char *a, const char *b)
{
	char s[128];
	if (!n_send)
		return;
	sceClibSnprintf(s, sizeof(s), "%s %s", a, b);
	sceClibMemset(&g_p, 0, sizeof(g_p));
	pu_u16(g_p.text, 0x200, s);
	int r = n_send(g_p.text);
	if (r < 0)
		ulog("popup: SendNotification = 0x%08x", (unsigned)r);
}

static int popup_thread(SceSize args, void *argp)
{
	(void)args; (void)argp;
	char st[128], det[64], head[64], sub[64];
	int pct = 0, last = -1, res = PU_RUN, polls = 0, began = 0;

	if (notif_load() < 0) {
		ulog("popup: SceNotificationUtil unavailable - no popup");
		return 0;
	}
	sceClibSnprintf(head, sizeof(head), "Installing %s", g_label);
	if (n_begin) {
		sceClibMemset(&g_p, 0, sizeof(g_p));
		pu_u16(g_p.init.notificationText, SCE_NOTIFICATIONUTIL_TEXT_MAX, head);
		pu_u16(g_p.init.notificationSubText, SCE_NOTIFICATIONUTIL_TEXT_MAX, "0%");
		g_p.init.eventHandler = on_event;
		int r = n_begin(&g_p.init);
		ulog("popup: ProgressBegin = 0x%08x", (unsigned)r);
		began = r >= 0;
	}
	if (!began)
		send_plain(head, "");

	while (!g_stop && polls++ < WATCHDOG_POLLS) {
		install_status(st, sizeof(st));
		res = pu_parse(st, &pct, det, sizeof(det));
		if (res != PU_RUN)
			break;
		if (began && pct != last) {
			last = pct;
			sceClibSnprintf(sub, sizeof(sub), "%d%% (%s)", pct, det);
			sceClibMemset(&g_p, 0, sizeof(g_p));
			pu_u16(g_p.upd.notificationText, SCE_NOTIFICATIONUTIL_TEXT_MAX, head);
			pu_u16(g_p.upd.notificationSubText, SCE_NOTIFICATIONUTIL_TEXT_MAX, sub);
			g_p.upd.targetProgress = (SceFloat)pct;
			n_update(&g_p.upd);
		}
		sceKernelDelayThread(POLL_US);
	}

	const char *t = res == PU_OK ? "Installed" : res == PU_FAIL ? "Install failed:" :
	                "Install still running";
	if (res == PU_RUN)
		sceClibSnprintf(det, sizeof(det), "%s", g_label);
	if (began) {                             /* always close what we opened */
		sceClibMemset(&g_p, 0, sizeof(g_p));
		pu_u16(g_p.fin.notificationText, SCE_NOTIFICATIONUTIL_TEXT_MAX, t);
		pu_u16(g_p.fin.notificationSubText, SCE_NOTIFICATIONUTIL_TEXT_MAX, det);
		int r = n_finish(&g_p.fin);
		ulog("popup: ProgressFinish = 0x%08x", (unsigned)r);
	} else {
		send_plain(t, det);
	}
	return 0;
}

void popup_start(const char *path)
{
	if (!file_exists(PVR_POPUP_FLAG))
		return;
	if (g_pth >= 0) {                        /* reap the last one; still busy -> skip */
		SceUInt to = 0;
		if (sceKernelWaitThreadEnd(g_pth, NULL, &to) < 0) {
			ulog("popup: previous popup still open - skipped");
			return;
		}
		sceKernelDeleteThread(g_pth);
		g_pth = -1;
	}
	pu_label(path, g_label, sizeof(g_label));
	g_stop = 0;
	g_pth = sceKernelCreateThread("PvrPopup", popup_thread, 0xB8, 0x2000, 0, 0, NULL);
	if (g_pth >= 0 && sceKernelStartThread(g_pth, 0, NULL) < 0) {
		sceKernelDeleteThread(g_pth);
		g_pth = -1;
	}
	if (g_pth < 0)
		ulog("popup: thread start failed - no popup");
}

void popup_stop(void)
{
	if (g_pth < 0)
		return;
	g_stop = 1;
	SceUInt to = 2 * 1000 * 1000;
	if (sceKernelWaitThreadEnd(g_pth, NULL, &to) >= 0)
		sceKernelDeleteThread(g_pth);
	g_pth = -1;
}
