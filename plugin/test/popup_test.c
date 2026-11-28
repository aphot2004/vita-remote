/* popup_test.c - host test of user/popup_util.h */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "../user/popup_util.h"
int main(void)
{
	char d[64], l[40];
	int pct;
	assert(pu_parse("run extract 45/90", &pct, d, sizeof d) == PU_RUN && pct == 45 && !strcmp(d, "extract"));
	assert(pu_parse("run extract 0/0", &pct, d, sizeof d) == PU_RUN && pct == 0);
	assert(pu_parse("run extract 9/3", &pct, d, sizeof d) == PU_RUN && pct == 90);
	assert(pu_parse("run promote 3/3", &pct, d, sizeof d) == PU_RUN && pct == 95);
	assert(pu_parse("run starting 0/0", &pct, d, sizeof d) == PU_RUN && pct == 0);
	assert(pu_parse("run extract 99999999999/99999999999", &pct, d, sizeof d) == PU_RUN && pct <= 90);
	assert(pu_parse("ok installed PLVTB0001", &pct, d, sizeof d) == PU_OK && pct == 100 && !strcmp(d, "installed PLVTB0001"));
	assert(pu_parse("err extract: bad zip", &pct, d, sizeof d) == PU_FAIL && !strcmp(d, "extract: bad zip"));
	assert(pu_parse("idle", &pct, d, sizeof d) == PU_FAIL);
	assert(pu_parse("err a very long reason", &pct, d, 5) == PU_FAIL && !strcmp(d, "a ve"));
	pu_label("ux0:data/VitaPlus.vpk", l, sizeof l); assert(!strcmp(l, "VitaPlus"));
	pu_label("ux0:x.VPK", l, 3); assert(!strcmp(l, "x"));
	pu_label("ux0:abcdef.vpk", l, 4); assert(!strcmp(l, "abc"));
	uint16_t u[4];
	pu_u16(u, 4, "a\xe9" "bcd"); assert(u[0] == 'a' && u[1] == '?' && u[2] == 'b' && u[3] == 0);
	puts("popup_test OK");
	return 0;
}
