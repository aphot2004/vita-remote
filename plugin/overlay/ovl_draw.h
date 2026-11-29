/* ovl_draw.h - pure banner renderer for plusvita_remote_overlay.skprx (freestanding, host-tested in
 * test/overlay_test.c). The banner is a fixed OVL_BOX_W x OVL_BOX_H box placed at (OVL_X, OVL_Y) of a
 * 960x544 A8B8G8R8 framebuffer. The box is rendered once (ovl_render) into a
 * static buffer; the kernel hook only copies its rows into the framebuffer (write-only, no blending). */
#ifndef OVL_DRAW_H
#define OVL_DRAW_H
#include <stdint.h>
#include "font8x8.h"

#define OVL_LINE1   "REMOTE CONTROL ON"
#define OVL_LINE2   "anyone on this network can access this Vita"
#define OVL_SH1     1                           /* line 1 scale = 1 << 1: 8x8 glyph -> 16x16 */
#define OVL_SH2     0                           /* line 2 scale = 1: 8x8 (keeps the box ~50 KB) */
#define OVL_S1      (1 << OVL_SH1)
#define OVL_S2      (1 << OVL_SH2)
#define OVL_PAD     4
#define OVL_GAP     3
#define OVL_LEN1    ((int)sizeof(OVL_LINE1) - 1)
#define OVL_LEN2    ((int)sizeof(OVL_LINE2) - 1)
#define OVL_W1      (OVL_LEN1 * 8 * OVL_S1)
#define OVL_W2      (OVL_LEN2 * 8 * OVL_S2)
#define OVL_Y2      (8 * OVL_S1 + OVL_GAP)      /* line 2 top, relative to the padding */
#define OVL_BOX_W   (2 * OVL_PAD + (OVL_W1 > OVL_W2 ? OVL_W1 : OVL_W2) + 1)   /* +1: shadow column */
#define OVL_BOX_H   (2 * OVL_PAD + OVL_Y2 + 8 * OVL_S2 + 1)
#define OVL_X       8
#define OVL_Y       8
#define OVL_FB_W    960
#define OVL_FB_H    544

#define OVL_FG1     0xFF20C0FFu   /* A8B8G8R8 in a little-endian word: amber  */
#define OVL_FG2     0xFFFFFFFFu   /* white                                     */
#define OVL_SHADOW  0xFF000000u
#define OVL_BG      0xFF181818u   /* opaque dark box: write-only, no read of the framebuffer */

_Static_assert(OVL_X + OVL_BOX_W <= OVL_FB_W && OVL_Y + OVL_BOX_H <= OVL_FB_H, "banner must fit 960x544");
_Static_assert(OVL_BOX_W * OVL_BOX_H * 4 <= 80 * 1024, "banner must stay under 80 KB per frame");

/* 1 if the text pixel at box coords (x, y) is set; *color gets its colour. */
static inline int ovl_bit(int x, int y, uint32_t *color)
{
	const char *s;
	int len, ty, sh;   /* shifts, not divides: keeps the kernel ELF free of __aeabi_idiv imports */
	if (x < OVL_PAD || y < OVL_PAD)
		return 0;
	x -= OVL_PAD;
	y -= OVL_PAD;
	if (y < 8 * OVL_S1) {
		s = OVL_LINE1; len = OVL_LEN1; ty = y; sh = OVL_SH1; *color = OVL_FG1;
	} else if (y >= OVL_Y2 && y < OVL_Y2 + 8 * OVL_S2) {
		s = OVL_LINE2; len = OVL_LEN2; ty = y - OVL_Y2; sh = OVL_SH2; *color = OVL_FG2;
	} else {
		return 0;
	}
	int ci = x >> (3 + sh);
	if (ci >= len)
		return 0;
	unsigned char c = (unsigned char)s[ci];
	if (c < 0x20 || c > 0x7E)
		return 0;
	return (ovl_font[c - 0x20][ty >> sh] >> ((x & ((8 << sh) - 1)) >> sh)) & 1;
}

/* Render the whole box once into box[OVL_BOX_W * OVL_BOX_H]: opaque dark background, text with a
 * 1 px drop shadow. The hook only copies these rows out (write-only to video memory). */
static inline void ovl_render(uint32_t *box)
{
	for (int y = 0; y < OVL_BOX_H; y++)
		for (int x = 0; x < OVL_BOX_W; x++) {
			uint32_t c;
			if (ovl_bit(x, y, &c))
				box[y * OVL_BOX_W + x] = c;
			else if (x > 0 && y > 0 && ovl_bit(x - 1, y - 1, &c))
				box[y * OVL_BOX_W + x] = OVL_SHADOW;
			else
				box[y * OVL_BOX_W + x] = OVL_BG;
		}
}

/* Activity strip under the banner: one dark line of 8x8 text (current operation, from status.txt "act="). Rendered by
 * the overlay thread into a spare buffer only when the text changes; the hook just copies rows (write-only). */
#define OVL_ACT_PAD 2
#define OVL_ACT_H   (2 * OVL_ACT_PAD + 8 + 1)
#define OVL_ACT_MAX ((OVL_BOX_W - 2 * OVL_ACT_PAD - 1) >> 3)   /* chars that fit */
_Static_assert(OVL_Y + OVL_BOX_H + OVL_ACT_H <= OVL_FB_H, "strip must fit");

static inline int ovl_act_bit(const char *s, int n, int x, int y)
{
	x -= OVL_ACT_PAD;
	y -= OVL_ACT_PAD;
	if (x < 0 || y < 0 || y >= 8 || (x >> 3) >= n)
		return 0;
	unsigned char c = (unsigned char)s[x >> 3];
	if (c < 0x20 || c > 0x7E)
		return 0;
	return (ovl_font[c - 0x20][y] >> (x & 7)) & 1;
}

static inline void ovl_render_act(uint32_t *buf, const char *s)
{
	int n = 0;
	while (s[n] && n < OVL_ACT_MAX)
		n++;
	for (int y = 0; y < OVL_ACT_H; y++)
		for (int x = 0; x < OVL_BOX_W; x++)
			buf[y * OVL_BOX_W + x] = ovl_act_bit(s, n, x, y) ? OVL_FG2
			    : (x > 0 && y > 0 && ovl_act_bit(s, n, x - 1, y - 1)) ? OVL_SHADOW : OVL_BG;
}

/* Why a frame is not drawn (diagnostic counters in ovl_main.c). Only the common format is drawn:
 * A8B8G8R8 (pixelformat 0), exactly 960x544, pitch 960..4096, 4-byte aligned non-NULL base, no
 * address wrap. Everything else (PSP emu scaling, 720x408 games, 10-bit) is skipped. */
enum { OVL_OK, OVL_SKIP_FMT, OVL_SKIP_SIZE, OVL_SKIP_PITCHBASE, OVL_SKIP_N };

static inline int ovl_classify(uint32_t base, uint32_t pitch, uint32_t fmt, uint32_t w, uint32_t h)
{
	if (fmt != 0)
		return OVL_SKIP_FMT;
	if (w != OVL_FB_W || h != OVL_FB_H)
		return OVL_SKIP_SIZE;
	if (!base || (base & 3) || pitch < OVL_FB_W || pitch > 4096 || base + pitch * 4u * OVL_FB_H <= base)
		return OVL_SKIP_PITCHBASE;
	return OVL_OK;
}

static inline int ovl_fb_ok(uint32_t base, uint32_t pitch, uint32_t fmt, uint32_t w, uint32_t h)
{
	return ovl_classify(base, pitch, fmt, w, h) == OVL_OK;
}

/* Liveness of the user module from status.txt polls: alive once its mtime has been seen to change
 * and for OVL_ALIVE_POLLS polls after the last change. A failed stat means not alive. */
#define OVL_ALIVE_POLLS 8
typedef struct { int have_last, since_change; } OvlAlive;

static inline int ovl_alive_step(OvlAlive *a, int stat_ok, int changed)
{
	if (!stat_ok)
		return 0;
	if (!a->have_last) {
		a->have_last = 1;
		a->since_change = OVL_ALIVE_POLLS;      /* first sample: no change seen yet */
		return 0;
	}
	if (changed)
		a->since_change = 0;
	else if (a->since_change < OVL_ALIVE_POLLS)
		a->since_change++;
	return a->since_change < OVL_ALIVE_POLLS;
}

/* Which head to draw on. Every flip calls the hook once per head (HW log, fw 3.65: heads 0 and 1
 * alternate, all index 1, primary head = 0); drawing both doubled the cost. Draw only the primary
 * head, or head 0 when ksceDisplayGetPrimaryHead could not be resolved (prim < 0). */
static inline int ovl_head_ok(int head, int prim)
{
	return head == (prim >= 0 ? prim : 0);
}

/* Byte address of box row y inside the framebuffer (caller already checked ovl_fb_ok). */
static inline uint32_t ovl_row_addr(uint32_t base, uint32_t pitch, int y)
{
	return base + ((uint32_t)(OVL_Y + y) * pitch + OVL_X) * 4u;
}
#endif
