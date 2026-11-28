/* metrics_test.c - host test of user/metrics_util.h (fps stats, cpu %, pid parse, names). */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "../user/metrics_util.h"
static MuRing r;
int main(void)
{
	{ uint64_t a[4] = {0}; mu_core_add(a, 1, 500); mu_core_add(a, 1, 250); mu_core_add(a, 9, 5); mu_core_add(a, -1, 5);
	  assert(a[1] == 750 && !a[0] && !a[2] && !a[3]);
	  assert(mu_busy_pct(750, 250, 1000) == 50 && mu_busy_pct(5, 9, 1000) == 0 && mu_busy_pct(9000, 0, 1000) == 100 && mu_busy_pct(1, 0, 0) == -1); }
	MuFps f;
	/* 30 fps for 1 s: a flip every 2 vblanks, plus one 100 ms hitch at the end. */
	uint32_t t = 1000000;
	for (int i = 0; i < 30; i++, t += 2 * MU_VBLANK_US)
		mu_push(&r, t, MU_BASE | MU_VBC);
	t += 100000 - 2 * MU_VBLANK_US;
	mu_push(&r, t, MU_BASE);
	mu_fps(&r, t, 1100000, &f);
	assert(f.flips == 31 && f.setfb == 30);
	assert(f.worst_us == 100000 && f.avg_us == (29 * 2 * MU_VBLANK_US + 100000) / 30);
	assert(f.hitches == 1 && f.fps_x10 == 281);
	assert(f.repeated == 66 - 31);
	/* window excludes old events; frozen screen -> worst = open frame */
	mu_fps(&r, t + 5000000, 1000000, &f);
	assert(f.flips == 0 && f.worst_us == 1000000 && f.fps_x10 == 0);
	/* ring wrap + u32 time wrap */
	memset(&r, 0, sizeof r);
	t = 0xFFFFFFFFu - 50 * MU_VBLANK_US;
	for (int i = 0; i < 3 * MU_RING; i++, t += MU_VBLANK_US)
		mu_push(&r, t, MU_BASE);
	mu_fps(&r, t - MU_VBLANK_US, 1000000, &f);
	assert(f.flips >= 59 && f.flips <= 61 && f.avg_us == MU_VBLANK_US && f.hitches == 0 && f.repeated <= 1);
	assert(mu_cpu_pct(250000, 1000000) == 75 && mu_cpu_pct(2000000, 1000000) == 0 && mu_cpu_pct(0, 0) == -1);
	int pid;
	assert(!mu_parse_pid("123", &pid) && pid == 123 && !mu_parse_pid("0x40010003", &pid) && pid == 0x40010003);
	for (const char *b[] = { "", "0", "0x", "-1", "12a", "0xg", "2147483648", "0x80000000", "0x123456789", "99999999999", 0 }, **p = b; *p; p++)
		assert(mu_parse_pid(*p, &pid) < 0);
	assert(!strcmp(mu_state(8), "wait") && !strcmp(mu_state(1 | 8), "run") && !strcmp(mu_state(0), "?"));
	char n[8] = { 'a', ' ', 'b', '\n', (char)0xC3, '~', 0 };
	mu_clean(n, sizeof n);
	assert(!strcmp(n, "a_b??~"));
	puts("metrics_test OK");
	return 0;
}
