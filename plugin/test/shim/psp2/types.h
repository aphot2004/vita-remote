/* Host shim: just enough of the VitaSDK API for the user-module sources. */
#ifndef SHIM_TYPES_H
#define SHIM_TYPES_H
#include <stdint.h>
#include <stdarg.h>
#include <stddef.h>
typedef int SceUID; typedef int64_t SceOff; typedef unsigned int SceSize; typedef unsigned int SceUInt;
typedef struct SceDateTime {
	unsigned short year, month, day, hour, minute, second;
	unsigned int microsecond;
} SceDateTime;
#define SCE_O_RDONLY 1
#define SCE_O_WRONLY 2
#define SCE_O_CREAT  0x200
#define SCE_O_TRUNC  0x400
#define SCE_O_APPEND 0x100
#define SCE_SEEK_SET 0
#define SCE_SEEK_END 2
#define SCE_S_ISDIR(m) (((m) & 0xF000) == 0x1000)
typedef struct { unsigned int st_mode, st_attr; SceOff st_size; SceDateTime st_ctime, st_atime, st_mtime; } SceIoStat;
typedef struct { SceIoStat d_stat; char d_name[256]; } SceIoDirent;
#define SCE_KERNEL_MEMBLOCK_TYPE_USER_RW 0x0c20d060
#define SCE_KERNEL_POWER_TICK_DISABLE_AUTO_SUSPEND 1
SceUID sceIoOpen(const char *p, int f, int m); int sceIoClose(SceUID fd);
int sceIoRead(SceUID fd, void *b, SceSize n); int sceIoWrite(SceUID fd, const void *b, SceSize n);
SceOff sceIoLseek(SceUID fd, SceOff o, int w); int sceIoMkdir(const char *p, int m);
int sceIoRemove(const char *p); int sceIoRmdir(const char *p); int sceIoGetstat(const char *p, SceIoStat *s);
int sceIoRename(const char *a, const char *b);
SceUID sceIoDopen(const char *p); int sceIoDread(SceUID d, SceIoDirent *e); int sceIoDclose(SceUID d);
int sceClibSnprintf(char *d, SceSize n, const char *f, ...);
int sceClibMemcmp(const void *a, const void *b, SceSize n);
int sceClibVsnprintf(char *d, SceSize n, const char *f, va_list ap);
int sceClibStrncmp(const char *a, const char *b, SceSize n);
SceSize sceClibStrnlen(const char *s, SceSize n); void *sceClibMemcpy(void *d, const void *s, SceSize n);
void *sceClibMemset(void *d, int c, SceSize n);
int sceKernelPowerTick(int t);
int sceKernelDelayThread(SceUInt us);
int64_t sceKernelGetProcessTimeWide(void);
SceUID sceKernelAllocMemBlock(const char *n, int t, SceSize s, void *o); int sceKernelGetMemBlockBase(SceUID b, void **p);
int sceKernelFreeMemBlock(SceUID b);
typedef int (*SceKernelThreadEntry)(SceSize, void *);
SceUID sceKernelCreateThread(const char *n, SceKernelThreadEntry e, int p, int s, int a, int c, void *o);
int sceKernelStartThread(SceUID t, SceSize a, void *p); int sceKernelWaitThreadEnd(SceUID t, int *s, SceUInt *to);
int sceKernelDeleteThread(SceUID t);
typedef int (*SceKernelCallbackFunction)(int notifyId, int notifyCount, int notifyArg, void *common);
int sceKernelCreateCallback(const char *name, unsigned int attr, SceKernelCallbackFunction func, void *arg);
int sceKernelDeleteCallback(SceUID cb);
int sceKernelDelayThreadCB(SceUInt us);
#endif
