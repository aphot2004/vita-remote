/* sysinfo_util.h - pure helpers of sysinfo.c (no SDK deps; host-tested by test/sysinfo_test.c). */
#ifndef PVR_SYSINFO_UTIL_H
#define PVR_SYSINFO_UTIL_H
#include <stdint.h>

/* sceKernelGetModelForCDialog(): 0x10000 Vita, 0x20000 PS TV (psp2common SCE_KERNEL_MODEL_*). */
static inline const char *si_model(int code)
{
	return code == 0x10000 ? "vita" : code == 0x20000 ? "vitatv" : "unknown";
}

/* Firmware word 0xMMmm.... (SceKernelSystemSwVersion.version / kernel 0x03650000) -> "3.65". */
static inline void si_fw(uint32_t v, char out[8])
{
	unsigned maj = (v >> 24) & 0xF, min = (v >> 16) & 0xFF;
	out[0] = '0' + (char)(maj % 10);
	out[1] = '.';
	out[2] = '0' + (char)((min >> 4) % 10);
	out[3] = '0' + (char)((min & 15) % 10);
	out[4] = 0;
}

/* Plausible firmware word: major 1-9, BCD minor (rejects 0 / garbage from an unknown layout). */
static inline int si_fw_ok(uint32_t v)
{
	return (v >> 28) == 0 && ((v >> 24) & 0xF) >= 1 && ((v >> 24) & 0xF) <= 9 &&
	       ((v >> 20) & 0xF) <= 9 && ((v >> 16) & 0xF) <= 9;
}

/* Vita Wi-Fi is 2.4 GHz only; keep the band honest if a channel > 14 ever shows up. */
static inline const char *si_band(int ch)
{
	return ch >= 1 && ch <= 14 ? "2.4" : ch > 14 && ch < 200 ? "5" : "?";
}

/* Signal bucket from the percentage netctl reports: 0 none, 1 poor, 2 fair, 3 good. */
static inline int si_quality(int pct)
{
	return pct < 0 ? -1 : pct < 25 ? 0 : pct < 45 ? 1 : pct < 70 ? 2 : 3;
}

/* Module names are shown only as [A-Za-z0-9_.-]; anything else (never an identifier) -> '_'. */
static inline void si_clean(char *s, int cap)
{
	for (int i = 0; i < cap && s[i]; i++) {
		char c = s[i];
		if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-' || c == '.'))
			s[i] = '_';
	}
	s[cap - 1] = 0;
}

/* Storage device names we may query (fixed list = no user-supplied path ever reaches the OS). */
static inline int si_pct_used(uint64_t total, uint64_t free_)
{
	return total ? (int)((total - (free_ > total ? total : free_)) * 100 / total) : -1;
}
#endif
