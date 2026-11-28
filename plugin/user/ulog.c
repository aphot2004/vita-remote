/* ulog.c - user-side logging. Normal lines go to the kernel ring (pvrLogWrite),
 * which timestamps them and appends to kernel.log. ubootlog() additionally
 * writes boot.log directly with open/write/close per line, so it survives a
 * crash right after the call. Never log the auth token. */
#include <psp2/io/fcntl.h>
#include <psp2/io/stat.h>
#include <psp2/kernel/clib.h>
#include <stdarg.h>
#include "user.h"

void ulog(const char *fmt, ...)
{
	char line[PVR_LOG_LINE];
	va_list ap;
	va_start(ap, fmt);
	int n = sceClibVsnprintf(line, sizeof(line), fmt, ap);
	va_end(ap);
	if (n <= 0)
		return;
	if (n > (int)sizeof(line) - 1)
		n = sizeof(line) - 1;
	if (pvrLogWrite(line, n) == 1)
		pvrLogFlush();                  /* the kernel only writes files on request */
}

int file_exists(const char *path)
{
	SceIoStat st;
	return sceIoGetstat(path, &st) >= 0;
}

void ensure_dirs(void)
{
	sceIoMkdir("ux0:data", 0777);
	sceIoMkdir(PVR_DIR, 0777);
}

/* Keep ux0 boot.log under 32 KiB (the kernel trims it too when ux0 is up early). */
void ubootlog_trim(void)
{
	SceIoStat st;
	if (sceIoGetstat(PVR_DIR PVR_BOOTLOG, &st) >= 0 && st.st_size > 32 * 1024) {
		SceUID fd = sceIoOpen(PVR_DIR PVR_BOOTLOG, SCE_O_WRONLY | SCE_O_TRUNC, 0666);
		if (fd >= 0)
			sceIoClose(fd);
	}
}

void ubootlog(const char *msg)
{
	SceUID fd = sceIoOpen(PVR_DIR PVR_BOOTLOG, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_APPEND, 0666);
	if (fd < 0) {
		ensure_dirs();
		fd = sceIoOpen(PVR_DIR PVR_BOOTLOG, SCE_O_WRONLY | SCE_O_CREAT | SCE_O_APPEND, 0666);
	}
	if (fd >= 0) {
		char line[128];
		int n = sceClibSnprintf(line, sizeof(line), "[U] %s\n", msg);
		if (n > (int)sizeof(line) - 1)
			n = sizeof(line) - 1;
		if (n > 0)
			sceIoWrite(fd, line, n);
		sceIoClose(fd);
	}
	if (pvrLogWrite(msg, (int)sceClibStrnlen(msg, PVR_LOG_LINE)) == 1)
		pvrLogFlush();
}
