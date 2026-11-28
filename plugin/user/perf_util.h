/* perf_util.h - pure logic of perf.c (no SDK deps; host-tested by test/perf_test.c). */
#ifndef PVR_PERF_UTIL_H
#define PVR_PERF_UTIL_H
#include <stdint.h>

/* Dotted-quad IPv4 -> network-order value in *out (bytes a.b.c.d in memory order). 0 = ok. */
static inline int pu_parse_ip(const char *s, uint32_t *out)
{
	uint8_t b[4];
	for (int i = 0; i < 4; i++) {
		if (*s < '0' || *s > '9')
			return -1;
		unsigned v = 0;
		int d = 0;
		while (*s >= '0' && *s <= '9') {
			v = v * 10 + (unsigned)(*s++ - '0');
			if (++d > 3 || v > 255)
				return -1;
		}
		b[i] = (uint8_t)v;
		if (i < 3 && *s++ != '.')
			return -1;
	}
	if (*s)
		return -1;
	*out = b[0] | (b[1] << 8) | (b[2] << 16) | ((uint32_t)b[3] << 24);
	return 0;
}

/* Non-negative decimal, at most `max`; 0 = ok. */
static inline int pu_parse_uint(const char *s, unsigned max, unsigned *out)
{
	unsigned v = 0;
	if (!*s)
		return -1;
	for (; *s; s++) {
		if (*s < '0' || *s > '9' || (v = v * 10 + (unsigned)(*s - '0')) > max)
			return -1;
	}
	*out = v;
	return 0;
}

typedef struct PingStats {
	uint32_t n, lost, min, max, last, jn;      /* RTTs in microseconds */
	uint64_t sum, jsum;
} PingStats;

static inline void pu_add(PingStats *s, uint32_t us)
{
	if (s->n == 0 || us < s->min) s->min = us;
	if (us > s->max) s->max = us;
	if (s->n) {
		s->jsum += us > s->last ? us - s->last : s->last - us;   /* RFC 3550-style mean delta */
		s->jn++;
	}
	s->last = us;
	s->sum += us;
	s->n++;
}
static inline uint32_t pu_avg(const PingStats *s)    { return s->n ? (uint32_t)(s->sum / s->n) : 0; }
static inline uint32_t pu_jitter(const PingStats *s) { return s->jn ? (uint32_t)(s->jsum / s->jn) : 0; }

/* kbit/s from bytes over ms (0 ms -> 0). */
static inline uint32_t pu_kbps(uint64_t bytes, uint32_t ms) { return ms ? (uint32_t)(bytes * 8 / ms) : 0; }

/* Clock domains: 0 cpu(arm) 1 bus 2 gpu 3 xbar. Hard hardware range in MHz. */
static inline int pu_clock_dom(const char *n)
{
	const char *t[] = { "cpu", "bus", "gpu", "xbar" };
	for (int i = 0; i < 4; i++) {
		const char *a = n, *b = t[i];
		while (*a && *a == *b) { a++; b++; }
		if (!*a && !*b) return i;
	}
	return -1;
}
static inline void pu_clock_range(int dom, int *lo, int *hi)
{
	static const int L[4] = { 41, 55, 41, 55 }, H[4] = { 444, 222, 222, 222 };
	*lo = L[dom]; *hi = H[dom];
}
/* Validate then clamp: garbage / 0 / >1000 -> -1; else clamped into the safe range. */
static inline int pu_clock_clamp(int dom, const char *arg)
{
	unsigned v; int lo, hi;
	if (pu_parse_uint(arg, 1000, &v) || !v)
		return -1;
	pu_clock_range(dom, &lo, &hi);
	return (int)v < lo ? lo : (int)v > hi ? hi : (int)v;
}
#endif
