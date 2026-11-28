/* unlock_test.c - real unlock.c logic (UNLOCK_TEST: no firmware ops) against a simulated screen. */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "shim_io.c"
#define UNLOCK_TEST 1
int file_exists(const char *p);
#include "../user/unlock.c"

static uint8_t g_ref[TN];
static int g_state, g_unlock_after, g_acts, g_ps, g_swipes;   /* g_state: 0 off 1 locked 2 home */
static int g_cap_fail;
static void fill(uint8_t *t, int st)
{
	for (int i = 0; i < TN; i++)
		t[i] = st == 0 ? 0 : st == 1 ? g_ref[i] : (uint8_t)((i * 37) & 255);
	if (st == 1)
		for (int i = 0; i < 20; i++)
			t[i] = (uint8_t)(t[i] + 60);                /* clock changes: below LOCK_DIFF on average */
}
static int s_thumb(uint8_t *t) { if (g_cap_fail) return -1; fill(t, g_state); return 0; }
static void s_wake(void) {}
static void adv(void) { if (++g_acts > g_unlock_after && g_unlock_after >= 0 && g_state == 1) g_state = 2; }
static void s_ps(void) { g_ps++; if (g_state == 0) { g_state = 1; return; } adv(); }
static void s_swipe(void) { g_swipes++; if (g_state == 1) adv(); }
static void s_sleep(int ms) {}
static void s_log(const char *m) {}
static const UnlockOps O = { s_thumb, s_wake, s_ps, s_swipe, s_sleep, s_log };

static int run(int st, int after, int have_ref, int *tries)
{
	g_state = st; g_unlock_after = after; g_acts = g_ps = g_swipes = 0;
	return unlock_run(&O, have_ref ? g_ref : NULL, tries);
}

int main(void)
{
	for (int i = 0; i < TN; i++) g_ref[i] = (uint8_t)(90 + (i * 5) % 70);
	uint8_t t[TN];
	fill(t, 0); assert(classify(t, g_ref) == S_OFF);
	fill(t, 1); assert(classify(t, g_ref) == S_LOCKED);
	fill(t, 2); assert(classify(t, g_ref) == S_OTHER);
	fill(t, 1); assert(classify(t, NULL) == S_OTHER);              /* no ref: never "locked" */
	int tries;
	assert(run(2, -1, 1, &tries) == 0 && tries == 0 && !g_ps);     /* already unlocked: no key spam */
	assert(run(1, 0, 1, &tries) == 0 && tries == 1 && g_ps == 1);  /* locked: PS unlocks */
	assert(run(1, 1, 1, &tries) == 0 && tries == 2 && g_swipes == 1);
	assert(run(0, 1, 1, &tries) == 0);                             /* screen off: wake, then swipe */
	assert(run(1, -1, 1, &tries) == -1 && tries == MAX_TRIES);     /* never unlocks: stops at 3 */
	assert(g_ps <= 2 && g_swipes <= 2);
	assert(run(1, 0, 0, &tries) == 1 && tries == MAX_TRIES);       /* no ref: unverified, sequence once */
	g_cap_fail = 1; assert(run(1, 0, 1, &tries) == -2 && tries == 0); g_cap_fail = 0;
	puts("unlock_test OK");
	return 0;
}
