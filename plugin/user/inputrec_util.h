/* inputrec_util.h - pure logic of inputrec.c: change-only (run-length) event store and the
 * paged text dump. No SDK deps; host-tested by test/inputrec_test.c.
 * An event = the full pad state that began at `ms` and held until the next event's ms
 * (or the recording's end). Analog/touch jitter below the deadzones does not make a new event. */
#ifndef PVR_INPUTREC_UTIL_H
#define PVR_INPUTREC_UTIL_H
#include <stdint.h>
#ifndef IR_SNPRINTF
#include <stdio.h>
#define IR_SNPRINTF snprintf
#endif

#define IR_MAX      20000u        /* events; 16 B each = 320 000 B (one 0x50000 memblock) */
#define IR_DZ_STICK 3             /* analog units (0..255) */
#define IR_DZ_TOUCH 6             /* front panel units (0..1919 x 0..1087) */
#define IR_NOTOUCH  0xFFFFu

typedef struct IrEv {
	uint32_t ms, btn;
	uint8_t  lx, ly, rx, ry;
	uint16_t tx, ty;              /* first front touch point, tx = IR_NOTOUCH when none */
} IrEv;

static inline int ir_absd(int a, int b) { return a > b ? a - b : b - a; }

/* 1 when b differs from a enough to be a new event. */
static inline int ir_changed(const IrEv *a, const IrEv *b)
{
	if (a->btn != b->btn || (a->tx == IR_NOTOUCH) != (b->tx == IR_NOTOUCH))
		return 1;
	if (ir_absd(a->lx, b->lx) > IR_DZ_STICK || ir_absd(a->ly, b->ly) > IR_DZ_STICK ||
	    ir_absd(a->rx, b->rx) > IR_DZ_STICK || ir_absd(a->ry, b->ry) > IR_DZ_STICK)
		return 1;
	return a->tx != IR_NOTOUCH && (ir_absd(a->tx, b->tx) > IR_DZ_TOUCH || ir_absd(a->ty, b->ty) > IR_DZ_TOUCH);
}

/* Append e if it changed vs the last stored event. *n is published after the write (a reader may
 * format [0,*n) concurrently). -> 1 stored, 0 unchanged, -1 full. */
static inline int ir_add(IrEv *buf, uint32_t cap, volatile uint32_t *n, const IrEv *e)
{
	uint32_t k = *n;
	if (k && !ir_changed(&buf[k - 1], e))
		return 0;
	if (k >= cap)
		return -1;
	buf[k] = *e;
	__sync_synchronize();
	*n = k + 1;
	return 1;
}

/* Lines "ms btn_hex lx ly rx ry [tx ty]" for events [from, n), as many as fit in cap
 * (always NUL-terminated). -> bytes written; *next = first event not written. */
static inline int ir_format(const IrEv *buf, uint32_t n, uint32_t from, char *out, int cap, uint32_t *next)
{
	int len = 0;
	uint32_t i = from;
	if (cap > 0)
		out[0] = 0;
	for (; i < n; i++) {
		char line[64];
		const IrEv *e = &buf[i];
		int l = e->tx == IR_NOTOUCH
		    ? IR_SNPRINTF(line, sizeof line, "%u %x %u %u %u %u\n", (unsigned)e->ms, (unsigned)e->btn,
		                  e->lx, e->ly, e->rx, e->ry)
		    : IR_SNPRINTF(line, sizeof line, "%u %x %u %u %u %u %u %u\n", (unsigned)e->ms, (unsigned)e->btn,
		                  e->lx, e->ly, e->rx, e->ry, e->tx, e->ty);
		if (l <= 0 || len + l >= cap)
			break;
		for (int j = 0; j <= l; j++)          /* incl. NUL */
			out[len + j] = line[j];
		len += l;
	}
	*next = i;
	return len;
}
#endif
