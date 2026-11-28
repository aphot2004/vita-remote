/* stream_test.c - delta encoder: golden vector (also decoded by client/vr_screen.py selftest)
 * + randomized round-trip with a reference decoder + size bound. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../user/stream_enc.h"

static int decode(uint8_t *frame, int n, const uint8_t *p, int len)
{
	int i = 0, o = 0;
	while (i < len) {
		int c = p[i++];
		if (c < 0x80) { memcpy(frame + o, p + i, c + 1); o += c + 1; i += c + 1; }
		else if (c < 0xFF) o += c - 0x7F;
		else { o += p[i] | (p[i + 1] << 8); i += 2; }
		if (o > n) return -1;
	}
	return 0;
}

int main(void)
{
	uint8_t prev[16] = {0}, cur[16] = {1, 2, 3, 0,0,0,0,0,0,0, 9}, out[64];
	static const uint8_t gold[] = {2, 1, 2, 3, 0x86, 0, 9};
	int n = stream_encode(prev, cur, 16, out);
	assert(n == (int)sizeof(gold) && !memcmp(out, gold, n));
	assert(stream_encode(cur, cur, 16, out) == 0);
	srand(7);
	for (int t = 0; t < 300; t++) {
		int sz = 1 + rand() % 200000;
		uint8_t *a = malloc(sz), *b = malloc(sz), *e = malloc(STREAM_ENC_CAP(sz));
		for (int i = 0; i < sz; i++) a[i] = rand();
		int dens = 1 + rand() % 100;
		for (int i = 0; i < sz; i++) b[i] = (rand() % 100 < dens) ? rand() : a[i];
		int len = stream_encode(a, b, sz, e);
		assert(len <= STREAM_ENC_CAP(sz));
		assert(decode(a, sz, e, len) == 0 && !memcmp(a, b, sz));
		free(a); free(b); free(e);
	}
	puts("stream_test OK");
	return 0;
}
