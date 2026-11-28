/* inputrec_test.c - host test of user/inputrec_util.h (change-only store, deadzones, paged dump). */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "../user/inputrec_util.h"
static IrEv buf[IR_MAX];
int main(void)
{
	volatile uint32_t n = 0;
	IrEv e = { 0, 0, 128, 128, 128, 128, IR_NOTOUCH, IR_NOTOUCH };
	assert(ir_add(buf, IR_MAX, &n, &e) == 1 && n == 1);
	e.ms = 16; e.lx = 128 + IR_DZ_STICK;                 /* jitter inside the deadzone: same event */
	assert(ir_add(buf, IR_MAX, &n, &e) == 0 && n == 1);
	e.ms = 33; e.lx = 128 + IR_DZ_STICK + 1;              /* vs the STORED event, not the last sample */
	assert(ir_add(buf, IR_MAX, &n, &e) == 1 && n == 2);
	e.ms = 50; e.btn = 0x4000;                            /* button change */
	assert(ir_add(buf, IR_MAX, &n, &e) == 1);
	e.ms = 66; e.tx = 100; e.ty = 200;                    /* touch down */
	assert(ir_add(buf, IR_MAX, &n, &e) == 1);
	e.ms = 83; e.tx = 100 + IR_DZ_TOUCH;                  /* small touch move: same */
	assert(ir_add(buf, IR_MAX, &n, &e) == 0);
	e.ms = 99; e.ty = 200 + IR_DZ_TOUCH + 1;
	assert(ir_add(buf, IR_MAX, &n, &e) == 1 && n == 5);
	char out[256];
	uint32_t next;
	int len = ir_format(buf, n, 0, out, sizeof out, &next);
	assert(next == 5 && len == (int)strlen(out));
	assert(!strcmp(out, "0 0 128 128 128 128\n33 0 132 128 128 128\n50 4000 132 128 128 128\n"
	                    "66 4000 132 128 128 128 100 200\n99 4000 132 128 128 128 106 207\n"));
	/* paging: a small buffer stops at a line boundary, the next page resumes there */
	char small[50];
	len = ir_format(buf, n, 0, small, sizeof small, &next);
	assert(next == 2 && len == (int)strlen(small) && small[len - 1] == '\n');
	len = ir_format(buf, n, next, small, sizeof small, &next);
	assert(next == 3 && !strncmp(small, "50 4000", 7));
	assert(ir_format(buf, n, 5, small, sizeof small, &next) == 0 && next == 5 && !small[0]);
	assert(ir_format(buf, n, 0, small, 10, &next) == 0 && next == 0);   /* line never fits: no progress, no overflow */
	/* full store */
	n = 0;
	for (uint32_t i = 0; i < IR_MAX; i++) {
		e.ms = i; e.btn = i & 1;
		assert(ir_add(buf, IR_MAX, &n, &e) == 1);
	}
	e.btn ^= 1;
	assert(ir_add(buf, IR_MAX, &n, &e) == -1 && n == IR_MAX);
	assert(sizeof(IrEv) == 16 && IR_MAX * sizeof(IrEv) <= 0x50000);
	printf("inputrec_test OK\n");
	return 0;
}
