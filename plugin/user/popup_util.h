/* popup_util.h - pure logic of popup.c (no SDK deps; host-tested by test/popup_test.c). */
#ifndef PVR_POPUP_UTIL_H
#define PVR_POPUP_UTIL_H
#include <stdint.h>

enum { PU_RUN = 0, PU_OK = 1, PU_FAIL = 2 };

static inline int pu_starts(const char *s, const char *p)
{
	while (*p)
		if (*s++ != *p++)
			return 0;
	return 1;
}

/* Copies `src` (ASCII; anything else -> '?') into a NUL-terminated UTF-16 buffer of `cap` units. */
static inline void pu_u16(uint16_t *dst, int cap, const char *src)
{
	int i = 0;
	for (; src && src[i] && i < cap - 1; i++) {
		unsigned char c = (unsigned char)src[i];
		dst[i] = (c >= 0x20 && c < 0x7F) ? c : '?';
	}
	if (cap > 0)
		dst[i] = 0;
}

/* Label from a VPK path: basename without ".vpk", at most cap-1 chars. */
static inline void pu_label(const char *path, char *out, int cap)
{
	const char *b = path;
	for (const char *p = path; *p; p++)
		if (*p == '/' || *p == ':')
			b = p + 1;
	int n = 0;
	while (b[n])
		n++;
	if (n > 4 && b[n - 4] == '.')
		n -= 4;
	if (n > cap - 1)
		n = cap - 1;
	for (int i = 0; i < n; i++)
		out[i] = b[i];
	out[n > 0 ? n : 0] = 0;
}

/* install_status() line -> PU_RUN (with *pct 0..99), PU_OK or PU_FAIL (*pct 100).
 * `detail` gets the text after "ok " / "err " (or the stage while running). */
static inline int pu_parse(const char *st, int *pct, char *detail, int cap)
{
	int r = PU_FAIL;
	const char *d = st;
	*pct = 100;
	if (pu_starts(st, "run ")) {
		d = st + 4;
		uint32_t done = 0, total = 0;
		const char *p = d;
		while (*p && *p != ' ')
			p++;
		if (*p == ' ') {
			p++;
			while (*p >= '0' && *p <= '9' && done < 100000000u)
				done = done * 10 + (uint32_t)(*p++ - '0');
			if (*p++ == '/')
				while (*p >= '0' && *p <= '9' && total < 100000000u)
					total = total * 10 + (uint32_t)(*p++ - '0');
		}
		/* extract 0..90, then head.bin 90, promote 95, cleanup 99 */
		if (pu_starts(d, "extract "))
			*pct = total ? (int)((uint64_t)(done > total ? total : done) * 90 / total) : 0;
		else if (pu_starts(d, "headbin "))
			*pct = 90;
		else if (pu_starts(d, "promote "))
			*pct = 95;
		else if (pu_starts(d, "cleanup "))
			*pct = 99;
		else
			*pct = 0;
		r = PU_RUN;
	} else if (pu_starts(st, "ok ")) {
		d = st + 3;
		r = PU_OK;
	} else if (pu_starts(st, "err ")) {
		d = st + 4;
	}
	int n = 0;
	while (n < cap - 1 && d[n] && !(r == PU_RUN && d[n] == ' '))
		detail[n] = d[n], n++;
	if (cap > 0)
		detail[n] = 0;
	return r;
}
#endif
