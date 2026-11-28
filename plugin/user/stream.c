/* stream.c - live view: nearest-neighbour downscaled frames, delta-encoded (stream_enc.h).
 * Buffers come from one memblock allocated on `stream` and freed on `stream stop`, so an
 * idle plugin holds no extra RAM. The server thread drives it (no thread of its own). */
#include <psp2/kernel/sysmem.h>
#include <psp2/kernel/clib.h>
#include "user.h"
#include "stream_enc.h"

static SceUID  g_mb = -1;
static uint8_t *g_prev, *g_cur, *g_out;
static int g_n, g_w, g_h, g_s;

int stream_active(void) { return g_mb >= 0; }

/* scale must be 1, 2, 4 or 8. Returns 0 or <0. */
int stream_start(int scale, int *w, int *h)
{
	if (g_mb >= 0)
		return -1;
	if (scale != 1 && scale != 2 && scale != 4 && scale != 8)
		return -2;
	int n = (PVR_SHOT_W / scale) * (PVR_SHOT_H / scale) * 3;
	unsigned sz = ((unsigned)(2 * n + STREAM_ENC_CAP(n)) + 0xFFFu) & ~0xFFFu;
	SceUID mb = sceKernelAllocMemBlock("PvrStream", SCE_KERNEL_MEMBLOCK_TYPE_USER_RW, sz, NULL);
	if (mb < 0)
		return mb;
	void *base = NULL;
	if (sceKernelGetMemBlockBase(mb, &base) < 0 || !base) {
		sceKernelFreeMemBlock(mb);
		return -3;
	}
	g_mb = mb;
	g_prev = base;
	g_cur = g_prev + n;
	g_out = g_cur + n;
	g_n = n; g_s = scale;
	g_w = PVR_SHOT_W / scale; g_h = PVR_SHOT_H / scale;
	sceClibMemset(g_prev, 0, n);       /* first frame = full literal diff vs black */
	*w = g_w; *h = g_h;
	return 0;
}

void stream_stop(void)
{
	if (g_mb >= 0) {
		sceKernelFreeMemBlock(g_mb);
		g_mb = -1;
	}
}

/* Grab + encode one frame. band = PVR_BAND_BYTES scratch. Returns payload length
 * (0 = unchanged) or <0 on capture error; payload is in *out until the next call. */
int stream_frame(int idx, void *band, const uint8_t **out)
{
	if (g_mb < 0)
		return -1;
	const uint8_t *b = band;
	for (int y0 = 0; y0 < PVR_SHOT_H; y0 += PVR_SHOT_BAND) {
		int r = pvrShotBand(idx, y0, PVR_SHOT_BAND, band);
		if (r < 0)
			return r;
		for (int row = 0; row < PVR_SHOT_BAND; row += g_s) {
			uint8_t *d = g_cur + ((y0 + row) / g_s) * g_w * 3;
			const uint8_t *s = b + row * PVR_SHOT_W * 3;
			if (g_s == 1) {                  /* full size: plain row copy */
				sceClibMemcpy(d, s, PVR_SHOT_W * 3);
				continue;
			}
			for (int x = 0; x < g_w; x++, d += 3) {
				const uint8_t *p = s + x * g_s * 3;
				d[0] = p[0]; d[1] = p[1]; d[2] = p[2];
			}
		}
	}
	int len = stream_encode(g_prev, g_cur, g_n, g_out);
	uint8_t *t = g_prev; g_prev = g_cur; g_cur = t;
	*out = g_out;
	return len;
}
