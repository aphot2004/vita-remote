/* stream_enc.h - delta encoder for `stream` frames (pure C, host-testable).
 * Payload = token list over the n-byte RGB frame, applied to the previous frame:
 *   0x00..0x7F  literal: c+1 raw bytes follow
 *   0x80..0xFE  skip (unchanged) c-0x7F bytes (1..127)
 *   0xFF        skip u16-LE bytes (>=1) follow
 * Bytes after the last token are unchanged (an unchanged frame is an empty payload).
 * Output never exceeds n + n/128 + 16. */
#ifndef PVR_STREAM_ENC_H
#define PVR_STREAM_ENC_H
#include <stdint.h>

#define STREAM_ENC_CAP(n) ((n) + (n) / 128 + 16)

static int stream_encode(const uint8_t *prev, const uint8_t *cur, int n, uint8_t *out)
{
	int o = 0, i = 0;
	while (i < n) {
		int j = i;
		while (j < n && cur[j] == prev[j]) j++;
		if (j == n)
			break;                                  /* trailing unchanged: implicit */
		for (int run = j - i; run > 0;) {
			int k = run > 65535 ? 65535 : run;
			if (k <= 127) {
				out[o++] = (uint8_t)(0x7F + k);
			} else {
				out[o++] = 0xFF; out[o++] = (uint8_t)k; out[o++] = (uint8_t)(k >> 8);
			}
			run -= k;
		}
		i = j;
		/* literal: until an equal run of >= 4 starts (or the frame ends), <= 128 bytes */
		int e = i;
		while (e < n && e - i < 128) {
			if (cur[e] != prev[e]) { e++; continue; }
			int q = e;
			while (q < n && q - e < 4 && cur[q] == prev[q]) q++;
			if (q - e >= 4 || q == n) break;
			e = q;
		}
		if (e - i > 128) e = i + 128;               /* gap-merge may overshoot the cap */
		out[o++] = (uint8_t)(e - i - 1);
		for (int k = i; k < e; k++) out[o++] = cur[k];
		i = e;
	}
	return o;
}
#endif
