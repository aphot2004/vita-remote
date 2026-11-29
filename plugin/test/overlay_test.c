/* overlay_test.c - pure banner renderer (overlay/ovl_draw.h): format gate, row clipping, layout.
 * Renders the banner over a gradient 960x544 A8B8G8R8 frame exactly like the kernel hook does (one
 * pre-rendered box row copied in, write-only) and writes it as PPM (argv[1]) for eyeballing. */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "../overlay/ovl_draw.h"

#define PITCH 1024                      /* wider than 960, like real Vita framebuffers */
static uint32_t fb[PITCH * OVL_FB_H + 16];

int main(int argc, char **argv)
{
	/* format gate */
	{   /* activity strip: lit pixels for text, opaque everywhere, long text clipped, empty text = all background */
		static uint32_t b[OVL_BOX_W * OVL_ACT_H];
		ovl_render_act(b, "install 12/34");
		int lit = 0, bad = 0;
		for (int i = 0; i < OVL_BOX_W * OVL_ACT_H; i++) {
			lit += b[i] == OVL_FG2;
			bad += (b[i] >> 24) != 0xFF;
		}
		assert(lit > 40 && !bad);
		ovl_render_act(b, "this text is far too long to fit inside the banner width at all, clipped");
		for (int y = 0; y < OVL_ACT_H; y++)
			assert(b[y * OVL_BOX_W + OVL_BOX_W - 1] != OVL_FG2);
		ovl_render_act(b, "");
		for (int i = 0; i < OVL_BOX_W * OVL_ACT_H; i++)
			assert(b[i] == OVL_BG);
	}
	assert(ovl_fb_ok(0x60000000u, 960, 0, 960, 544));
	assert(ovl_fb_ok(0x60000000u, 1024, 0, 960, 544));
	assert(!ovl_fb_ok(0, 960, 0, 960, 544));
	assert(!ovl_fb_ok(0x60000002u, 960, 0, 960, 544));
	assert(!ovl_fb_ok(0x60000000u, 960, 0x60800000u, 960, 544));   /* 10-bit */
	assert(!ovl_fb_ok(0x60000000u, 720, 0, 720, 408));
	assert(!ovl_fb_ok(0x60000000u, 959, 0, 960, 544));
	assert(!ovl_fb_ok(0x60000000u, 8192, 0, 960, 544));
	assert(!ovl_fb_ok(0xFFFF0000u, 960, 0, 960, 544));                /* address wrap */
	assert(ovl_classify(0x60000000u, 960, 0x60800000u, 960, 544) == OVL_SKIP_FMT);
	assert(ovl_classify(0x60000000u, 720, 0, 720, 408) == OVL_SKIP_SIZE);
	assert(ovl_classify(0x60000000u, 960, 0, 960, 368) == OVL_SKIP_SIZE);
	assert(ovl_classify(0, 960, 0, 960, 544) == OVL_SKIP_PITCHBASE);
	assert(ovl_classify(0x60000001u, 960, 0, 960, 544) == OVL_SKIP_PITCHBASE);
	assert(ovl_classify(0x60000000u, 4097, 0, 960, 544) == OVL_SKIP_PITCHBASE);
	assert(ovl_classify(0xFFF00000u, 960, 0, 960, 544) == OVL_SKIP_PITCHBASE);
	assert(ovl_classify(0x60000000u, 960, 0, 960, 544) == OVL_OK);

	/* liveness: needs an observed status.txt change; stale after OVL_ALIVE_POLLS polls; stat error = dead */
	{
		OvlAlive a = { 0, 0 };
		assert(!ovl_alive_step(&a, 1, 1));            /* first sample never counts */
		assert(!ovl_alive_step(&a, 1, 0));            /* unchanged since first sample */
		assert(ovl_alive_step(&a, 1, 1));             /* changed -> alive */
		for (int i = 0; i < OVL_ALIVE_POLLS - 1; i++)
			assert(ovl_alive_step(&a, 1, 0));
		assert(!ovl_alive_step(&a, 1, 0));            /* 16 s without change -> stale */
		assert(ovl_alive_step(&a, 1, 1));
		assert(!ovl_alive_step(&a, 0, 0));            /* ux0 not readable */
		assert(ovl_alive_step(&a, 1, 0));             /* recent change still counts */
		OvlAlive b = { 0, 0 };
		assert(!ovl_alive_step(&b, 0, 0) && !b.have_last);   /* stat error before first sample */
	}
	assert(OVL_BOX_W <= 960 - OVL_X && OVL_BOX_H <= 544 - OVL_Y);

	/* head selection: primary head, else head 0 */
	assert(ovl_head_ok(0, 0) && !ovl_head_ok(1, 0));
	assert(ovl_head_ok(1, 1) && !ovl_head_ok(0, 1));
	assert(ovl_head_ok(0, -1) && !ovl_head_ok(1, -1));

	/* footprint budget: <= 80 KB written per frame, box fits */
	assert(OVL_BOX_W * OVL_BOX_H * 4 <= 80 * 1024 && OVL_BOX_W <= 640);

	/* pre-render with canaries around the box buffer */
	static uint32_t boxc[OVL_BOX_W * OVL_BOX_H + 2];
	boxc[0] = boxc[OVL_BOX_W * OVL_BOX_H + 1] = 0x12345678u;
	ovl_render(boxc + 1);
	assert(boxc[0] == 0x12345678u && boxc[OVL_BOX_W * OVL_BOX_H + 1] == 0x12345678u);
	const uint32_t *box = boxc + 1;
	for (int i = 0; i < OVL_BOX_W * OVL_BOX_H; i++)
		assert((box[i] >> 24) == 0xFF);                        /* opaque: no blending needed */
	assert(box[0] == OVL_BG);

	/* copy rows into a gradient frame through the same address math as the hook */
	for (int y = 0; y < OVL_FB_H; y++)
		for (int x = 0; x < PITCH; x++)
			fb[y * PITCH + x] = 0xFF000000u | (uint32_t)(x * 255 / 959) << 8 | (uint32_t)(y * 255 / 543) << 16 | 0x40;
	fb[PITCH * OVL_FB_H] = 0xCAFEBABEu;
	uint32_t base = 0x10000000u;
	assert(ovl_fb_ok(base, PITCH, 0, OVL_FB_W, OVL_FB_H));
	for (int y = 0; y < OVL_BOX_H; y++) {
		uint32_t off = (ovl_row_addr(base, PITCH, y) - base) / 4;
		assert(off % PITCH + OVL_BOX_W <= OVL_FB_W && off + OVL_BOX_W <= (uint32_t)PITCH * OVL_FB_H);
		memcpy(&fb[off], &box[y * OVL_BOX_W], OVL_BOX_W * 4);
	}
	assert(fb[PITCH * OVL_FB_H] == 0xCAFEBABEu);
	assert(fb[0] == (0xFF000000u | 0x40));                        /* outside box untouched */
	assert((fb[OVL_Y * PITCH + OVL_X - 1] & 0xFF) == 0x40);
	assert((fb[OVL_Y * PITCH + OVL_X + OVL_BOX_W] & 0xFF) == 0x40);
	assert((fb[(OVL_Y + OVL_BOX_H) * PITCH + OVL_X] & 0xFF) == 0x40);
	/* 'R' of line 1: glyph row 0 = 0x3F -> 6 pixels set from the left at 2x */
	int ty = OVL_Y + OVL_PAD, tx = OVL_X + OVL_PAD;
	assert(fb[ty * PITCH + tx] == OVL_FG1 && fb[ty * PITCH + tx + 11] == OVL_FG1);
	assert(fb[ty * PITCH + tx + 12] == OVL_BG);
	assert(fb[(ty + 1) * PITCH + tx + 12] == OVL_SHADOW);        /* 1 px drop shadow */
	int fg2 = 0;
	for (int x = 0; x < OVL_BOX_W; x++)
		fg2 += fb[(ty + OVL_Y2 + 3) * PITCH + OVL_X + x] == OVL_FG2;
	assert(fg2 > 60);

	if (argc > 1) {
		FILE *f = fopen(argv[1], "wb");
		assert(f);
		fprintf(f, "P6\n%d %d\n255\n", OVL_FB_W, OVL_FB_H);
		for (int y = 0; y < OVL_FB_H; y++)
			for (int x = 0; x < OVL_FB_W; x++) {
				uint32_t p = fb[y * PITCH + x];
				unsigned char rgb[3] = { (unsigned char)p, (unsigned char)(p >> 8), (unsigned char)(p >> 16) };
				fwrite(rgb, 1, 3, f);
			}
		fclose(f);
	}
	printf("overlay tests OK (box %dx%d at %d,%d)\n", OVL_BOX_W, OVL_BOX_H, OVL_X, OVL_Y);
	return 0;
}
