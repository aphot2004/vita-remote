/* sysinfo_test.c - host test of user/sysinfo_util.h. */
#include <assert.h>
#include <string.h>
#include "../user/sysinfo_util.h"
int main(void)
{
	char b[8];
	assert(!strcmp(si_model(0x10000), "vita") && !strcmp(si_model(0x20000), "vitatv") && !strcmp(si_model(7), "unknown"));
	si_fw(0x03650000, b); assert(!strcmp(b, "3.65"));
	si_fw(0x03730011, b); assert(!strcmp(b, "3.73"));
	assert(si_fw_ok(0x03650011) && si_fw_ok(0x03600000) && !si_fw_ok(0) && !si_fw_ok(0x13650000) && !si_fw_ok(0x036A0000));
	assert(!strcmp(si_band(6), "2.4") && !strcmp(si_band(36), "5") && !strcmp(si_band(-1), "?") && !strcmp(si_band(0), "?"));
	assert(si_quality(-1) == -1 && si_quality(10) == 0 && si_quality(30) == 1 && si_quality(60) == 2 && si_quality(100) == 3);
	char n[16] = "Ab-c.d e/\xff!";
	si_clean(n, sizeof(n)); assert(!strcmp(n, "Ab-c.d_e___"));
	assert(si_pct_used(100, 25) == 75 && si_pct_used(0, 0) == -1 && si_pct_used(10, 99) == 0);
	return 0;
}
