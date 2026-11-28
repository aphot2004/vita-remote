#include <stdio.h>
/* perf_test.c - host test of user/perf_util.h */
#include <assert.h>
#include <string.h>
#include "../user/perf_util.h"
int main(void)
{
	uint32_t ip;
	assert(!pu_parse_ip("192.168.1.20", &ip) && ((uint8_t *)&ip)[0] == 192 && (ip >> 24) == 20);
	for (const char *b[] = { "1.2.3", "1.2.3.4.5", "256.1.1.1", "a.b.c.d", "1.2.3.4 ", "", "1..2.3", 0 }, **p = b; *p; p++)
		assert(pu_parse_ip(*p, &ip) < 0);
	PingStats s; memset(&s, 0, sizeof s);
	pu_add(&s, 2000); pu_add(&s, 4000); pu_add(&s, 3000);
	assert(s.min == 2000 && s.max == 4000 && pu_avg(&s) == 3000 && pu_jitter(&s) == 1500);
	assert(pu_kbps(1250000, 1000) == 10000 && pu_kbps(5, 0) == 0);
	assert(pu_clock_dom("xbar") == 3 && pu_clock_dom("cpux") < 0 && pu_clock_dom("cp") < 0);
	assert(pu_clock_clamp(0, "9999") < 0 && pu_clock_clamp(0, "0") < 0 && pu_clock_clamp(0, "x") < 0);
	assert(pu_clock_clamp(0, "1000") == 444 && pu_clock_clamp(0, "10") == 41);
	assert(pu_clock_clamp(2, "166") == 166 && pu_clock_clamp(1, "500") == 222);
	puts("perf_test OK");
	return 0;
}
