/* metrics_util.h - pure logic of metrics.c (no SDK deps; host-tested by test/metrics_test.c). */
#ifndef PVR_METRICS_UTIL_H
#define PVR_METRICS_UTIL_H
#include <stdint.h>

#define MU_RING       1024            /* events; >= 17 s at one per 60 Hz vblank */
#define MU_VBLANK_US  16683u          /* 59.94 Hz LCD */
#define MU_BASE       1               /* event bit: framebuffer base changed (= a flip)        */
#define MU_VBC        2               /* event bit: SceDisplayFrameBufInfo.vblankcount changed */

typedef struct MuEvent { uint32_t t_us; uint32_t bits; } MuEvent;
typedef struct MuRing  { MuEvent e[MU_RING]; volatile uint32_t head; } MuRing;   /* head = total pushed */

static inline void mu_push(MuRing *r, uint32_t t_us, uint32_t bits)
{
	r->e[r->head % MU_RING].t_us = t_us;
	r->e[r->head % MU_RING].bits = bits;
	r->head++;
}

typedef struct MuFps {
	uint32_t flips, setfb, fps_x10, avg_us, worst_us, hitches, repeated;
} MuFps;

/* Stats over events with now - t <= win_us. worst includes the still-open frame
 * (last flip -> now), so a frozen screen shows up. hitch = frame > 1.5x average.
 * repeated = vblanks in the window that showed no new frame. */
static inline void mu_fps(const MuRing *r, uint32_t now, uint32_t win_us, MuFps *o)
{
	uint32_t head = r->head, n = head < MU_RING ? head : MU_RING, prev = 0, nint = 0;
	uint64_t sum = 0;
	int have = 0;
	*o = (MuFps){ 0 };
	for (int pass = 0; pass < 2; pass++) {
		have = 0;
		for (uint32_t k = head - n; k != head; k++) {
			const MuEvent *e = &r->e[k % MU_RING];
			if (now - e->t_us > win_us)
				continue;
			if (pass == 0 && (e->bits & MU_VBC))
				o->setfb++;
			if (!(e->bits & MU_BASE))
				continue;
			if (pass == 0)
				o->flips++;
			if (have) {
				uint32_t d = e->t_us - prev;
				if (pass == 0) {
					sum += d;
					nint++;
					if (d > o->worst_us)
						o->worst_us = d;
				} else if ((uint64_t)d * 2 > (uint64_t)o->avg_us * 3) {
					o->hitches++;
				}
			}
			prev = e->t_us;
			have = 1;
		}
		if (pass == 0)
			o->avg_us = nint ? (uint32_t)(sum / nint) : 0;
	}
	uint32_t open = have ? now - prev : win_us;
	if (open > o->worst_us)
		o->worst_us = open;
	o->fps_x10 = win_us ? (uint32_t)((uint64_t)o->flips * 10000000u / win_us) : 0;
	uint32_t vbl = (win_us + MU_VBLANK_US / 2) / MU_VBLANK_US;
	o->repeated = vbl > o->flips ? vbl - o->flips : 0;
}

/* Busy % of one core from idle-time and wall-time deltas (us), clamped 0..100. */
static inline int mu_cpu_pct(uint64_t idle_d, uint64_t wall_d)
{
	if (!wall_d)
		return -1;
	if (idle_d >= wall_d)
		return 0;
	return (int)(100 - idle_d * 100 / wall_d);
}

/* Thread-time CPU load: add one thread's total run time to its last core's accumulator (cpu 0-3 only). */
static inline void mu_core_add(uint64_t acc[4], int cpu, uint64_t run_us)
{
	if (cpu >= 0 && cpu < 4)
		acc[cpu] += run_us;
}

/* Busy % of a core from the growth of its accumulated thread run time; a shrink (a thread exited or
 * migrated) clamps to 0, more than the wall time clamps to 100; -1 when no wall time passed. */
static inline int mu_busy_pct(uint64_t now_acc, uint64_t prev_acc, uint64_t wall_us)
{
	if (!wall_us)
		return -1;
	if (now_acc <= prev_acc)
		return 0;
	uint64_t d = now_acc - prev_acc;
	return d >= wall_us ? 100 : (int)(d * 100 / wall_us);
}

/* "123" or "0x7b" -> pid > 0; 0 = ok. */
static inline int mu_parse_pid(const char *s, int *out)
{
	uint32_t v = 0;
	int hex = s[0] == '0' && (s[1] == 'x' || s[1] == 'X'), d = 0;
	if (hex)
		s += 2;
	for (; *s; s++, d++) {
		unsigned c = (unsigned char)*s, x;
		if (c >= '0' && c <= '9') x = c - '0';
		else if (hex && (c | 32) >= 'a' && (c | 32) <= 'f') x = (c | 32) - 'a' + 10;
		else return -1;
		if (d >= (hex ? 8 : 10) || (!hex && v > 214748364u))
			return -1;
		v = hex ? v << 4 | x : v * 10 + x;
	}
	if (!d || !v || v > 0x7FFFFFFFu)
		return -1;
	*out = (int)v;
	return 0;
}

static inline const char *mu_state(uint32_t st)
{
	return st & 1 ? "run" : st & 2 ? "ready" : st & 4 ? "standby" : st & 8 ? "wait" : st & 16 ? "dormant"
	     : st & 32 ? "deleted" : st & 64 ? "dead" : st & 128 ? "stagnant" : st & 256 ? "suspended" : "?";
}

/* In place: anything outside printable ASCII (or a space) -> '?', so a name stays one token. */
static inline void mu_clean(char *s, int cap)
{
	for (int i = 0; i < cap && s[i]; i++)
		if (s[i] <= ' ' || s[i] > '~')
			s[i] = s[i] == ' ' ? '_' : '?';
}
#endif
