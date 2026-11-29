/* perch-gui: Perch's graphical menu on the Linux framebuffer, built on LVGL (menu/lvgl).
 * Copyright 2026 The Perch Authors. SPDX-License-Identifier: Apache-2.0
 *
 * usage: perch-gui [--timeout SECONDS] [--default KEY] --assets DIR MODEL OUT
 *        perch-gui --restore          put /dev/tty1 back into text mode
 *        perch-gui --mode             print "text" or "graphics" (KDGETMODE of /dev/tty1)
 *        perch-gui --fbinfo [DEVICE]  say what the framebuffer is (default /dev/fb0)
 *        perch-gui --render FILE.ppm --size WxH [--page ID] [--timeout N] [--default KEY]
 *                  [--assets DIR] MODEL       draw the first page to a PPM file (no device)
 * MODEL records (tab separated; see the Perch design, section 8):
 *   H page heading                 I page key label detail more      D key name       S text
 * OUT receives the chosen key and a newline. Exit 0 on a choice, a timeout or SIGTERM (SIGTERM writes
 * nothing); non-zero when it could not run. Text mode is always restored before exit.
 */
#include "perch-sys.h"
#include "lvgl/lvgl.h"
#include <stdio.h>

#define MAXREC 512
#define MAXSTATUS 4
#define MAXPAGE 64

struct rec {
	char type;                       /* 'H' heading, 'I' item */
	int page, more;
	char key[24];
	char label[160];
	char detail[160];
};

static struct rec recs[MAXREC];
static int nrec;
static char status[MAXSTATUS][160];
static int nstatus;
static char def_key[24], def_name[160];
static int have_def;
static char ver_str[32], inst_str[32];   /* the V record: this Perch, and the one installed on the Chromebook */

static long opt_timeout = -1;
static char opt_default[24];
static int have_opt_default;
static const char *assets_dir = "";
static const char *out_path;
static int cur_page;

static uint32_t W, H;
static struct ps_fb fb;
static int tty_fd = -1;
static int render_mode;
static uint8_t *render_buf;      /* render mode: W*H*3 RGB */

static lv_display_t *disp;
static lv_group_t *grp;
static lv_obj_t *list_obj, *detail_lbl, *cursor_obj;
static int list_full_h;          /* the list's greatest height without a countdown */
static lv_obj_t *row_obj[MAXREC + 2];
static int row_rec[MAXREC + 2];   /* record index, -1 for "< Back" */
static int nrow;
static int stk_page[MAXPAGE], stk_rec[MAXPAGE];
static int stk_n;
static int ptr_x, ptr_y, ptr_pressed;
static int cd_active;            /* countdown running */
static long cd_left;
static uint32_t cd_next_ms;
static uint32_t scan_next_ms;
static char digits[8];
static int ndigits;
static uint32_t digits_t;

static uint32_t drawbuf[1920 * 120];   /* LVGL partial-render buffer, rows = size / (W * 4) */
static uint32_t *bg_pixels;            /* screen-sized ARGB8888 wallpaper (or NULL) */
static lv_image_dsc_t bg_dsc, logo_dsc;
static uint32_t *logo_pixels;
static int logo_w, logo_h;

/* colours */
#define COL_BG 0x0b1624
#define COL_TEXT 0xe8eef5
#define COL_DIM 0x9fb4c8
#define COL_ACCENT 0xf5c26b
#define COL_FOCUS 0x2f6fb3
#define COL_PANEL 0x0b1726

/* keys (Linux KEY_* codes) */
#define KEY_ESC 1
#define KEY_1 2
#define KEY_0 11
#define KEY_BACKSPACE 14
#define KEY_TAB 15
#define KEY_ENTER 28
#define KEY_KPENTER 96
#define KEY_HOME 102
#define KEY_UP 103
#define KEY_PAGEUP 104
#define KEY_LEFT 105
#define KEY_RIGHT 106
#define KEY_END 107
#define KEY_DOWN 108
#define KEY_PAGEDOWN 109

static void finish(const char *key, int restore_only) __attribute__((noreturn));
static void build_rows(int page, int focus_rec);
static void open_sub(int rec);
void go_back(void);

/* ---------------------------------------------------------------- model */

static char *split_tabs(char *s, char **f, int max) {
	int n = 0;
	f[n++] = s;
	for (; *s; s++) if (*s == '\t') { *s = 0; if (n < max) f[n++] = s + 1; }
	while (n < max) f[n++] = s;  /* missing fields are empty */
	return s;
}

static void set_text(char *dst, size_t n, const char *s) { ps_copy(dst, s, n); }

static void parse_line(char *line) {
	size_t l = ps_strlen(line);
	if (l && line[l - 1] == '\r') line[l - 1] = 0;
	if (!line[0]) return;
	char *f[6];
	split_tabs(line, f, 6);
	long v;
	switch (line[0]) {
	case 'H':
		if (nrec >= MAXREC || ps_parse_int(f[1], &v)) return;
		recs[nrec].type = 'H'; recs[nrec].page = (int)v; recs[nrec].more = 0;
		set_text(recs[nrec].label, sizeof recs[nrec].label, f[2]);
		recs[nrec].key[0] = 0; recs[nrec].detail[0] = 0;
		nrec++;
		break;
	case 'I':
		if (nrec >= MAXREC || ps_parse_int(f[1], &v)) return;
		recs[nrec].type = 'I'; recs[nrec].page = (int)v;
		set_text(recs[nrec].key, sizeof recs[nrec].key, f[2]);
		set_text(recs[nrec].label, sizeof recs[nrec].label, f[3]);
		set_text(recs[nrec].detail, sizeof recs[nrec].detail, ps_streq(f[4], "-") ? "" : f[4]);
		recs[nrec].more = ps_parse_int(f[5], &v) ? 0 : (int)v;
		nrec++;
		break;
	case 'D':
		set_text(def_key, sizeof def_key, f[1]);
		set_text(def_name, sizeof def_name, f[2]);
		have_def = 1;
		break;
	case 'V':
		set_text(ver_str, sizeof ver_str, f[1]);
		set_text(inst_str, sizeof inst_str, f[2]);
		break;
	case 'S':
		if (nstatus < MAXSTATUS) set_text(status[nstatus++], sizeof status[0], f[1]);
		break;
	default:
		break;
	}
}

static void parse_model(char *b) {
	char *p = b;
	while (*p) {
		char *e = p;
		while (*e && *e != '\n') e++;
		char c = *e;
		*e = 0;
		parse_line(p);
		if (!c) break;
		p = e + 1;
	}
}

static const char *rec_label_for_key(const char *key) {
	for (int i = 0; i < nrec; i++) if (recs[i].type == 'I' && ps_streq(recs[i].key, key)) return recs[i].label;
	return key;
}

/* ---------------------------------------------------------------- pixels */

/* an 8-bit channel in a field of len bits: cut short for 16 bpp, stretched for 30 bpp */
static uint32_t scale_bits(uint32_t v, uint32_t len) {
	if (len >= 8) return len > 16 ? v : (v << (len - 8)) | (v >> (16 - len));
	return v >> (8 - len);
}

static void put_pixel(uint32_t x, uint32_t y, uint32_t r, uint32_t g, uint32_t b) {
	if (x >= W || y >= H) return;
	if (render_mode) {
		uint8_t *p = render_buf + ((size_t)y * W + x) * 3;
		p[0] = r; p[1] = g; p[2] = b;
		return;
	}
	uint8_t *p = fb.mem + (size_t)y * fb.line + (size_t)x * (fb.bpp / 8);
	uint32_t v = (scale_bits(r, fb.rlen) << fb.roff) | (scale_bits(g, fb.glen) << fb.goff) |
	             (scale_bits(b, fb.blen) << fb.boff);
	if (fb.bpp == 32) *(uint32_t *)p = v;
	else if (fb.bpp == 16) *(uint16_t *)p = (uint16_t)v;
	else { p[0] = v; p[1] = v >> 8; p[2] = v >> 16; }
}

static void flush_cb(lv_display_t *d, const lv_area_t *a, uint8_t *px) {
	uint32_t aw = (uint32_t)(a->x2 - a->x1 + 1);
	for (int32_t y = a->y1; y <= a->y2; y++) {
		const uint8_t *s = px + (size_t)(y - a->y1) * aw * 4;
		for (int32_t x = a->x1; x <= a->x2; x++, s += 4)
			put_pixel((uint32_t)x, (uint32_t)y, s[2], s[1], s[0]);
	}
	if (!render_mode) {
		static int32_t dy1 = -1, dy2 = -1;   /* rows changed in this refresh */
		if (dy1 < 0 || a->y1 < dy1) dy1 = a->y1;
		if (a->y2 > dy2) dy2 = a->y2;
		if (lv_display_flush_is_last(d)) {
			ps_fb_push(&fb, (uint32_t)(dy1 < 0 ? 0 : dy1), (uint32_t)dy2);
			dy1 = dy2 = -1;
		}
	}
	lv_display_flush_ready(d);
}

/* ---------------------------------------------------------------- images */

static uint32_t argb(uint32_t a, uint32_t r, uint32_t g, uint32_t b) { return (a << 24) | (r << 16) | (g << 8) | b; }

static uint32_t rd_u32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }

static uint32_t *alloc_pixels(uint32_t n) { return ps_mmap((size_t)n * 4, 0, -1); }

#define WALL_LIGHT 30   /* percent of the picture's brightness in the upper half */
#define WALL_LOW    5   /* and below: the picture's own lettering must not compete with the menu */

/* wall.rgb: cover-scaled (nearest) to the screen */
static int load_wall(const char *path) {
	size_t len = 0;
	uint8_t *f = ps_slurp(path, &len);
	if (!f || len < 8) return -1;
	uint32_t ww = rd_u32(f), wh = rd_u32(f + 4);
	if (!ww || !wh || (uint64_t)ww * wh * 3 + 8 > len) return -1;
	bg_pixels = alloc_pixels(W * H);
	if (!bg_pixels) return -1;
	uint64_t sx = (uint64_t)ww * 65536 / W, sy = (uint64_t)wh * 65536 / H;
	uint64_t s = sx < sy ? sx : sy;
	uint64_t ox = ((uint64_t)ww * 65536 - s * W) / 2, oy = ((uint64_t)wh * 65536 - s * H) / 2;
	const uint8_t *px = f + 8;
	for (uint32_t y = 0; y < H; y++) {
		uint64_t wy = (oy + y * s) >> 16; if (wy >= wh) wy = wh - 1;
		/* full WALL_LIGHT down to 50 % of the height, fading to WALL_LOW at 66 % */
		uint32_t from = H / 2, to = H * 66 / 100;
		uint32_t light = y <= from ? WALL_LIGHT : y >= to ? WALL_LOW
		                 : WALL_LIGHT - (WALL_LIGHT - WALL_LOW) * (y - from) / (to - from);
		for (uint32_t x = 0; x < W; x++) {
			uint64_t wx = (ox + x * s) >> 16; if (wx >= ww) wx = ww - 1;
			const uint8_t *q = px + (wy * ww + wx) * 3;
			bg_pixels[y * W + x] = argb(255, q[0] * light / 100, q[1] * light / 100, q[2] * light / 100);
		}
	}
	return 0;
}

/* lowres.rgba: 8-byte header + RGBA rows. Used as the logo (box-averaged to 80 px high) and,
 * when there is no wall.rgb, centred on the dark background. */
static int load_lowres(const char *path) {
	size_t len = 0;
	uint8_t *f = ps_slurp(path, &len);
	if (!f || len < 8) return -1;
	uint32_t sw = rd_u32(f), sh = rd_u32(f + 4);
	if (!sw || !sh || (uint64_t)sw * sh * 4 + 8 > len) return -1;
	const uint8_t *src = f + 8;
	/* logo: 80 px high */
	int dh = 80, dw = (int)(sw * 80 / sh);
	if (dw < 1) dw = 1;
	logo_pixels = alloc_pixels((uint32_t)(dw * dh));
	if (logo_pixels) {
		logo_w = dw; logo_h = dh;
		for (int y = 0; y < dh; y++) {
			uint32_t sy0 = (uint32_t)y * sh / dh, sy1 = (uint32_t)(y + 1) * sh / dh;
			if (sy1 <= sy0) sy1 = sy0 + 1;
			for (int x = 0; x < dw; x++) {
				uint32_t sx0 = (uint32_t)x * sw / dw, sx1 = (uint32_t)(x + 1) * sw / dw;
				if (sx1 <= sx0) sx1 = sx0 + 1;
				uint32_t n = 0, sa = 0, sr = 0, sg = 0, sb = 0;
				for (uint32_t yy = sy0; yy < sy1 && yy < sh; yy++)
					for (uint32_t xx = sx0; xx < sx1 && xx < sw; xx++) {
						const uint8_t *q = src + ((size_t)yy * sw + xx) * 4;
						sr += q[0]; sg += q[1]; sb += q[2]; sa += q[3]; n++;
					}
				if (!n) n = 1;
				logo_pixels[y * dw + x] = argb(sa / n, sr / n, sg / n, sb / n);
			}
		}
	}
	if (!bg_pixels) {
		/* no wallpaper: dark background with the picture centred 1:1 */
		bg_pixels = alloc_pixels(W * H);
		if (!bg_pixels) return -1;
		for (uint32_t i = 0; i < W * H; i++) bg_pixels[i] = argb(255, 0x0b, 0x16, 0x24);
		for (uint32_t y = 0; y < sh && y < H; y++) {
			int64_t dy = (int64_t)y + ((int64_t)H - sh) / 2;
			if (dy < 0 || dy >= H) continue;
			for (uint32_t x = 0; x < sw && x < W; x++) {
				int64_t dx = (int64_t)x + ((int64_t)W - sw) / 2;
				if (dx < 0 || dx >= W) continue;
				const uint8_t *q = src + ((size_t)y * sw + x) * 4;
				uint32_t a = q[3];
				uint32_t bgc = bg_pixels[dy * W + dx];
				uint32_t br = (bgc >> 16) & 255, bgg = (bgc >> 8) & 255, bb = bgc & 255;
				bg_pixels[dy * W + dx] = argb(255, (q[0] * a + br * (255 - a)) / 255,
				                              (q[1] * a + bgg * (255 - a)) / 255,
				                              (q[2] * a + bb * (255 - a)) / 255);
			}
		}
	}
	return 0;
}

static void load_assets(void) {
	char p[256];
	ps_fmt_path(p, sizeof p, assets_dir, "wall.rgb");
	int have_wall = load_wall(p) == 0;
	ps_fmt_path(p, sizeof p, assets_dir, "lowres.rgba");
	if (load_lowres(p) != 0 && !have_wall) bg_pixels = 0;
}

/* ---------------------------------------------------------------- UI */

static int focus_index(void) {
	lv_obj_t *f = lv_group_get_focused(grp);
	for (int i = 0; i < nrow; i++) if (row_obj[i] == f) return i;
	return -1;
}

static void update_detail(int ri) {
	const char *d = "";
	if (ri >= 0 && row_rec[ri] >= 0) d = recs[row_rec[ri]].detail;
	lv_label_set_text(detail_lbl, d);
}

static void focus_row(int ri) {
	if (ri < 0 || ri >= nrow) return;
	lv_group_focus_obj(row_obj[ri]);
	lv_obj_scroll_to_view(row_obj[ri], LV_ANIM_OFF);
	update_detail(ri);
}

static void countdown_hide(void);

static void countdown_stop(void) {
	if (!cd_active) return;
	cd_active = 0;
	countdown_hide();
}

/* Nothing is chosen in the menu's first moments: an Enter or a click meant for what was on the screen
 * before (a second press of "Enter to return", say) must not start a system. */
#define ARM_MS 700
static uint32_t shown_ms;
static int armed(void) { return ps_now_ms() - shown_ms >= ARM_MS; }

static void row_event(lv_event_t *e) {
	int ri = (int)(intptr_t)lv_event_get_user_data(e);
	lv_event_code_t code = lv_event_get_code(e);
	if (lv_event_get_target(e) != row_obj[ri]) return;
	if (code == LV_EVENT_PRESSED) {
		lv_group_focus_obj(row_obj[ri]);
		update_detail(ri);
	} else if (code == LV_EVENT_CLICKED) {
		countdown_stop();
		if (!armed()) return;
		int rec = row_rec[ri];
		if (rec < 0) go_back();
		else if (ps_streq(recs[rec].key, "-")) { if (recs[rec].more) open_sub(rec); }
		else finish(recs[rec].key, 0);
	}
}

static void more_event(lv_event_t *e) {
	if (lv_event_get_code(e) != LV_EVENT_CLICKED) return;
	countdown_stop();
	if (!armed()) return;
	int ri = (int)(intptr_t)lv_event_get_user_data(e);
	if (row_rec[ri] >= 0) open_sub(row_rec[ri]);
}

static lv_obj_t *new_row(lv_obj_t *parent) {
	lv_obj_t *o = lv_obj_create(parent);
	lv_obj_remove_style_all(o);
	lv_obj_set_width(o, LV_PCT(100));
	lv_obj_set_height(o, LV_SIZE_CONTENT);
	lv_obj_set_flex_flow(o, LV_FLEX_FLOW_ROW);
	lv_obj_set_flex_align(o, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
	lv_obj_set_style_pad_all(o, 8, 0);
	lv_obj_set_style_pad_left(o, 18, 0);
	lv_obj_set_style_pad_column(o, 12, 0);
	lv_obj_set_style_radius(o, 10, 0);
	lv_obj_set_style_text_color(o, lv_color_hex(COL_TEXT), 0);
	lv_obj_set_style_bg_color(o, lv_color_hex(COL_FOCUS), LV_STATE_FOCUSED);
	lv_obj_set_style_bg_opa(o, LV_OPA_COVER, LV_STATE_FOCUSED);
	lv_obj_set_style_text_color(o, lv_color_hex(0xffffff), LV_STATE_FOCUSED);
	lv_obj_set_style_bg_color(o, lv_color_hex(0x244a78), LV_STATE_PRESSED);
	lv_obj_set_style_bg_opa(o, LV_OPA_COVER, LV_STATE_PRESSED);
	lv_obj_add_flag(o, LV_OBJ_FLAG_CLICKABLE);
	return o;
}

static void make_label(lv_obj_t *parent, const char *text, int font_px, uint32_t colour) {
	lv_obj_t *l = lv_label_create(parent);
	lv_label_set_long_mode(l, LV_LABEL_LONG_DOT);
	lv_label_set_text(l, text);
	lv_obj_set_style_text_color(l, lv_color_hex(colour), 0);
	lv_obj_set_style_text_font(l, font_px == 18 ? &lv_font_montserrat_18 : &lv_font_montserrat_24, 0);
}

static void clear_rows(void) {
	if (grp) lv_group_remove_all_objs(grp);
	nrow = 0;
	if (list_obj) lv_obj_clean(list_obj);
}

/* builds the list of PAGE and focuses FOCUS_REC (or the first row when it is not on the page) */
static void build_rows(int page, int focus_rec) {
	clear_rows();
	cur_page = page;
	if (page != 0) {
		lv_obj_t *r = new_row(list_obj);
		lv_obj_t *l = lv_label_create(r);
		lv_label_set_text(l, LV_SYMBOL_LEFT "  Back");
		lv_obj_set_style_text_font(l, &lv_font_montserrat_24, 0);
		lv_obj_set_flex_grow(l, 1);
		lv_obj_add_event_cb(r, row_event, LV_EVENT_ALL, (void *)(intptr_t)nrow);
		row_obj[nrow] = r; row_rec[nrow] = -1; nrow++;
		lv_group_add_obj(grp, r);
	}
	int shown = 0;
	for (int i = 0; i < nrec && nrow < MAXREC + 1; i++) {
		if (recs[i].page != page) continue;
		shown++;
		if (recs[i].type == 'H') {
			lv_obj_t *h = lv_label_create(list_obj);
			lv_label_set_text(h, recs[i].label);
			lv_obj_set_width(h, LV_PCT(100));
			lv_obj_set_style_text_font(h, &lv_font_montserrat_18, 0);
			lv_obj_set_style_text_color(h, lv_color_hex(COL_DIM), 0);
			lv_obj_set_style_pad_top(h, nrow || i ? 16 : 0, 0);
			lv_obj_set_style_pad_left(h, 18, 0);
			row_obj[nrow] = h; row_rec[nrow] = -2; nrow++;
			continue;
		}
		lv_obj_t *r = new_row(list_obj);
		lv_obj_t *l = lv_label_create(r);
		lv_label_set_long_mode(l, LV_LABEL_LONG_DOT);
		lv_label_set_text(l, recs[i].label);
		lv_obj_set_style_text_font(l, &lv_font_montserrat_24, 0);
		lv_obj_set_flex_grow(l, 1);
		lv_obj_set_style_min_width(l, 0, 0);
		if (have_def && ps_streq(recs[i].key, def_key)) {
			lv_obj_set_style_border_side(r, LV_BORDER_SIDE_LEFT, 0);
			lv_obj_set_style_border_width(r, 5, 0);
			lv_obj_set_style_border_color(r, lv_color_hex(COL_ACCENT), 0);
			lv_obj_set_style_border_opa(r, LV_OPA_COVER, 0);
		}
		lv_obj_add_event_cb(r, row_event, LV_EVENT_ALL, (void *)(intptr_t)nrow);
		row_obj[nrow] = r; row_rec[nrow] = i;
		if (recs[i].more && !ps_streq(recs[i].key, "-")) {
			lv_obj_t *b = lv_obj_create(r);
			lv_obj_remove_style_all(b);
			lv_obj_set_height(b, LV_SIZE_CONTENT);
			lv_obj_set_width(b, LV_SIZE_CONTENT);
			lv_obj_set_style_pad_hor(b, 12, 0);
			lv_obj_set_style_pad_ver(b, 4, 0);
			lv_obj_set_style_radius(b, 8, 0);
			lv_obj_set_style_bg_color(b, lv_color_hex(0x3c6ea0), LV_STATE_PRESSED);
			lv_obj_set_style_bg_opa(b, LV_OPA_COVER, LV_STATE_PRESSED);
			lv_obj_set_style_text_color(b, lv_color_hex(COL_TEXT), 0);
			lv_obj_add_flag(b, LV_OBJ_FLAG_CLICKABLE);
			lv_obj_t *bl = lv_label_create(b);
			lv_label_set_text(bl, "More " LV_SYMBOL_RIGHT);
			lv_obj_set_style_text_font(bl, &lv_font_montserrat_18, 0);
			lv_obj_add_event_cb(b, more_event, LV_EVENT_CLICKED, (void *)(intptr_t)nrow);
		}
		row_obj[nrow] = r; row_rec[nrow] = i;
		nrow++;
		lv_group_add_obj(grp, r);
	}
	if (!shown) {
		lv_obj_t *h = lv_label_create(list_obj);
		lv_label_set_text(h, "Nothing here.");
		lv_obj_set_style_text_font(h, &lv_font_montserrat_18, 0);
		lv_obj_set_style_text_color(h, lv_color_hex(COL_DIM), 0);
		lv_obj_set_style_pad_left(h, 18, 0);
		row_obj[nrow] = h; row_rec[nrow] = -2; nrow++;
	}
	/* focus: the requested record, else the default, else the first focusable row */
	int target = -1, first = -1, def = -1;
	for (int i = 0; i < nrow; i++) {
		if (row_rec[i] == -2) continue;
		if (first < 0) first = i;
		if (row_rec[i] >= 0 && row_rec[i] == focus_rec) target = i;
		if (row_rec[i] >= 0 && have_def && ps_streq(recs[row_rec[i]].key, def_key)) def = i;
	}
	if (target < 0) target = (page == 0 && def >= 0) ? def : first;
	if (target >= 0) focus_row(target);
	else lv_label_set_text(detail_lbl, "");
}

static void open_sub(int rec) {
	if (stk_n >= MAXPAGE) return;
	stk_page[stk_n] = cur_page;
	stk_rec[stk_n] = rec;
	stk_n++;
	countdown_stop();
	build_rows(recs[rec].more, -1);
}

void go_back(void) {
	if (cur_page == 0 || stk_n == 0) return;
	countdown_stop();
	stk_n--;
	build_rows(stk_page[stk_n], stk_rec[stk_n]);
}

static void move_focus(int delta) {
	int fi = focus_index();
	int ri = fi < 0 ? (delta > 0 ? -1 : nrow) : fi;
	for (int k = 0; k < nrow; k++) {
		ri += delta > 0 ? 1 : -1;
		if (ri < 0) ri = nrow - 1;
		if (ri >= nrow) ri = 0;
		if (row_rec[ri] != -2) { focus_row(ri); return; }
	}
}

static void focus_edge(int last) {
	for (int k = 0; k < nrow; k++) {
		int ri = last ? nrow - 1 - k : k;
		if (row_rec[ri] != -2) { focus_row(ri); return; }
	}
}

static void activate_focused(void) {
	int ri = focus_index();
	if (ri < 0) return;
	lv_obj_send_event(row_obj[ri], LV_EVENT_CLICKED, NULL);
}

/* a box as large as its children, without any look of its own */
static lv_obj_t *flex_box(lv_obj_t *parent, lv_flex_flow_t flow, lv_flex_align_t cross) {
	lv_obj_t *o = lv_obj_create(parent);
	lv_obj_remove_style_all(o);
	lv_obj_set_size(o, LV_SIZE_CONTENT, LV_SIZE_CONTENT);
	lv_obj_set_flex_flow(o, flow);
	lv_obj_set_flex_align(o, LV_FLEX_ALIGN_START, cross, cross);
	return o;
}

static void build_ui(void) {
	lv_obj_t *scr = lv_screen_active();
	lv_obj_set_style_bg_color(scr, lv_color_hex(COL_BG), 0);
	lv_obj_set_style_bg_opa(scr, LV_OPA_COVER, 0);
	if (bg_pixels) {
		lv_obj_t *bg = lv_image_create(scr);
		bg_dsc.header.magic = LV_IMAGE_HEADER_MAGIC;
		bg_dsc.header.cf = LV_COLOR_FORMAT_ARGB8888;
		bg_dsc.header.w = W; bg_dsc.header.h = H; bg_dsc.header.stride = W * 4;
		bg_dsc.data_size = W * H * 4; bg_dsc.data = (const uint8_t *)bg_pixels;
		lv_image_set_src(bg, &bg_dsc);
		lv_obj_set_size(bg, W, H);
		lv_obj_set_pos(bg, 0, 0);
		lv_obj_remove_flag(bg, LV_OBJ_FLAG_CLICKABLE);
	}
	lv_obj_t *root = lv_obj_create(scr);
	lv_obj_remove_style_all(root);
	lv_obj_set_size(root, W, H);
	lv_obj_set_flex_flow(root, LV_FLEX_FLOW_COLUMN);
	lv_obj_set_flex_align(root, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
	lv_obj_set_style_pad_all(root, 0, 0);
	lv_obj_set_style_pad_row(root, 8, 0);
	lv_obj_set_style_text_color(root, lv_color_hex(COL_TEXT), 0);
	lv_obj_set_style_text_font(root, &lv_font_montserrat_24, 0);

	/* header: logo and name */
	lv_obj_t *head = lv_obj_create(root);
	lv_obj_remove_style_all(head);
	lv_obj_set_width(head, LV_PCT(100));
	lv_obj_set_height(head, LV_SIZE_CONTENT);
	lv_obj_set_flex_flow(head, LV_FLEX_FLOW_ROW);
	lv_obj_set_flex_align(head, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
	lv_obj_set_style_pad_column(head, 14, 0);
	lv_obj_set_style_pad_left(head, 24, 0);
	lv_obj_set_style_pad_top(head, 16, 0);
	if (logo_pixels) {
		lv_obj_t *img = lv_image_create(head);
		logo_dsc.header.magic = LV_IMAGE_HEADER_MAGIC;
		logo_dsc.header.cf = LV_COLOR_FORMAT_ARGB8888;
		logo_dsc.header.w = logo_w; logo_dsc.header.h = logo_h; logo_dsc.header.stride = logo_w * 4;
		logo_dsc.data_size = logo_w * logo_h * 4; logo_dsc.data = (const uint8_t *)logo_pixels;
		lv_image_set_src(img, &logo_dsc);
	}
	/* "Perch 0.1.4" on one baseline; below it, from a stick, the version found on the Chromebook */
	lv_obj_t *title = flex_box(head, LV_FLEX_FLOW_COLUMN, LV_FLEX_ALIGN_START);
	lv_obj_t *line = flex_box(title, LV_FLEX_FLOW_ROW, LV_FLEX_ALIGN_END);
	lv_obj_set_style_pad_column(line, 10, 0);
	lv_obj_t *name = lv_label_create(line);
	lv_label_set_text(name, "Perch");
	lv_obj_set_style_text_font(name, &lv_font_montserrat_32, 0);
	lv_obj_set_style_text_color(name, lv_color_hex(COL_TEXT), 0);
	if (ver_str[0]) {
		lv_obj_t *v = lv_label_create(line);
		lv_label_set_text(v, ver_str);
		lv_obj_set_style_text_font(v, &lv_font_montserrat_18, 0);
		lv_obj_set_style_text_color(v, lv_color_hex(COL_DIM), 0);
		/* bottoms are aligned: lift the small text by the difference of the descents */
		lv_obj_set_style_translate_y(v, -(int32_t)(lv_font_montserrat_32.base_line - lv_font_montserrat_18.base_line), 0);
	}
	if (inst_str[0]) {
		char b[64];
		snprintf(b, sizeof b, "On this Chromebook: %s", inst_str);
		lv_obj_t *on = lv_label_create(title);
		lv_label_set_text(on, b);
		lv_obj_set_style_text_font(on, &lv_font_montserrat_18, 0);
		lv_obj_set_style_text_color(on, lv_color_hex(COL_DIM), 0);
	}

	/* status lines */
	for (int i = 0; i < nstatus; i++) {
		lv_obj_t *s = lv_label_create(root);
		lv_label_set_long_mode(s, LV_LABEL_LONG_DOT);
		lv_label_set_text(s, status[i]);
		lv_obj_set_width(s, LV_PCT(96));
		lv_obj_set_style_text_font(s, &lv_font_montserrat_18, 0);
		lv_obj_set_style_text_color(s, lv_color_hex(COL_ACCENT), 0);
	}

	/* the list: centred, as high as its items, scrolling when they do not fit */
	list_obj = lv_obj_create(root);
	lv_obj_remove_style_all(list_obj);
	lv_obj_set_width(list_obj, LV_PCT(72));
	lv_obj_set_style_max_width(list_obj, 900, 0);
	lv_obj_set_height(list_obj, LV_SIZE_CONTENT);
	/* the screen less the header (104), the footer bar (96), the gaps and any status lines */
	list_full_h = (int)H - 230 - nstatus * 30;
	lv_obj_set_style_max_height(list_obj, list_full_h, 0);
	lv_obj_set_flex_flow(list_obj, LV_FLEX_FLOW_COLUMN);
	lv_obj_set_flex_align(list_obj, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_START);
	lv_obj_set_style_pad_all(list_obj, 10, 0);
	lv_obj_set_style_text_font(list_obj, &lv_font_montserrat_24, 0);
	lv_obj_add_flag(list_obj, LV_OBJ_FLAG_SCROLLABLE);
	lv_obj_set_scroll_dir(list_obj, LV_DIR_VER);
	lv_obj_set_scrollbar_mode(list_obj, LV_SCROLLBAR_MODE_AUTO);

	/* what is left of the height, so that the footer bar sits at the bottom */
	lv_obj_t *gap = lv_obj_create(root);
	lv_obj_remove_style_all(gap);
	lv_obj_set_width(gap, 1);
	lv_obj_set_flex_grow(gap, 1);

	/* footer bar: the detail line of the selected item, the countdown and the key hints */
	lv_obj_t *band = lv_obj_create(root);
	lv_obj_remove_style_all(band);
	lv_obj_set_width(band, LV_PCT(100));
	lv_obj_set_height(band, LV_SIZE_CONTENT);
	lv_obj_set_flex_flow(band, LV_FLEX_FLOW_COLUMN);
	lv_obj_set_flex_align(band, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
	lv_obj_set_style_pad_all(band, 8, 0);
	lv_obj_set_style_pad_row(band, 14, 0);

	detail_lbl = lv_label_create(band);
	lv_label_set_long_mode(detail_lbl, LV_LABEL_LONG_DOT);
	lv_obj_set_width(detail_lbl, LV_PCT(100));
	lv_obj_set_style_text_align(detail_lbl, LV_TEXT_ALIGN_CENTER, 0);
	lv_obj_set_style_text_font(detail_lbl, &lv_font_montserrat_18, 0);
	lv_obj_set_style_text_color(detail_lbl, lv_color_hex(COL_TEXT), 0);

	lv_obj_t *foot = lv_label_create(band);
	lv_label_set_long_mode(foot, LV_LABEL_LONG_DOT);
	lv_label_set_text(foot, LV_SYMBOL_UP LV_SYMBOL_DOWN " choose    Enter start    " LV_SYMBOL_RIGHT
	                        " more    Esc back");
	lv_obj_set_width(foot, LV_PCT(100));
	lv_obj_set_style_text_align(foot, LV_TEXT_ALIGN_CENTER, 0);
	lv_obj_set_style_text_font(foot, &lv_font_montserrat_18, 0);
	lv_obj_set_style_text_color(foot, lv_color_hex(COL_DIM), 0);

	/* the pointer cursor, above everything */
	cursor_obj = lv_obj_create(lv_layer_top());
	lv_obj_remove_style_all(cursor_obj);
	lv_obj_set_size(cursor_obj, 16, 16);
	lv_obj_set_style_radius(cursor_obj, 8, 0);
	lv_obj_set_style_bg_color(cursor_obj, lv_color_hex(0xffffff), 0);
	lv_obj_set_style_bg_opa(cursor_obj, LV_OPA_COVER, 0);
	lv_obj_set_style_border_color(cursor_obj, lv_color_hex(0x000000), 0);
	lv_obj_set_style_border_width(cursor_obj, 2, 0);
	lv_obj_set_style_border_opa(cursor_obj, LV_OPA_COVER, 0);
	lv_obj_add_flag(cursor_obj, LV_OBJ_FLAG_HIDDEN);
	lv_obj_remove_flag(cursor_obj, LV_OBJ_FLAG_CLICKABLE);

	grp = lv_group_create();
}

/* ---------------------------------------------------------------- countdown, keys, pointer */

/* The countdown is large, in the selection bar's blue, centred in the lower half: the seconds left as the
 * biggest thing on the screen, what starts under them. The menu's list stays above it meanwhile. */
#define NUM_SCALE 3                     /* the digits: the 48 px font drawn three times as large */
static lv_obj_t *cd_box, *cd_num, *cd_name;
static lv_image_dsc_t num_dsc;
static uint32_t *num_pixels;
#define NUM_MAX_W 900
#define NUM_MAX_H 200

/* Draws the digits of TEXT into num_pixels. Each glyph of the 48 px font is enlarged by reading its
 * coverage between the pixels and then steepening it, which keeps the edges sharp. */
static void draw_number(const char *text) {
	const lv_font_t *f = &lv_font_montserrat_48;
	int w = 0, top = 0, bottom = 0;     /* pixels of the small font; y upwards from the baseline */
	lv_font_glyph_dsc_t g;
	for (const char *c = text; *c; c++) {
		if (!lv_font_get_glyph_dsc(f, &g, (uint32_t)*c, 0)) continue;
		w += g.adv_w;
		if (g.ofs_y + g.box_h > top) top = g.ofs_y + g.box_h;
		if (g.ofs_y < bottom) bottom = g.ofs_y;
	}
	int ow = w * NUM_SCALE, oh = (top - bottom) * NUM_SCALE;
	if (ow <= 0 || oh <= 0 || ow > NUM_MAX_W || oh > NUM_MAX_H) return;
	for (int i = 0; i < ow * oh; i++) num_pixels[i] = argb(0, 0, 0, 0);
	int pen = 0;
	for (const char *c = text; *c; c++) {
		if (!lv_font_get_glyph_dsc(f, &g, (uint32_t)*c, 0) || !g.box_w || !g.box_h) continue;
		lv_draw_buf_t *buf = lv_draw_buf_create(g.box_w, g.box_h, LV_COLOR_FORMAT_A8, 0);
		if (!buf) return;
		const lv_draw_buf_t *got = lv_font_get_glyph_bitmap(&g, buf);
		if (got) {
			int gw = g.box_w * NUM_SCALE, gh = g.box_h * NUM_SCALE;
			int ox = (pen + g.ofs_x) * NUM_SCALE, oy = (top - g.ofs_y - g.box_h) * NUM_SCALE;
			for (int y = 0; y < gh; y++) {
				for (int x = 0; x < gw; x++) {
					/* the source position of this pixel's centre, in 1/256 of a small pixel */
					int sx = (2 * x + 1) * 128 / NUM_SCALE - 128, sy = (2 * y + 1) * 128 / NUM_SCALE - 128;
					int x0 = (sx + 256) / 256 - 1, y0 = (sy + 256) / 256 - 1;
					int fx = sx - x0 * 256, fy = sy - y0 * 256, v[4];
					for (int k = 0; k < 4; k++) {
						int px = x0 + (k & 1), py = y0 + (k >> 1);
						v[k] = px < 0 || py < 0 || px >= g.box_w || py >= g.box_h
						       ? 0 : got->data[(size_t)py * got->header.stride + px];
					}
					int a = ((v[0] * (256 - fx) + v[1] * fx) * (256 - fy) +
					         (v[2] * (256 - fx) + v[3] * fx) * fy) >> 16;
					a = (a - 128) * (NUM_SCALE * 9) / 10 + 128;
					a = a < 0 ? 0 : a > 255 ? 255 : a;
					int dx = ox + x, dy = oy + y;
					if (a && dx >= 0 && dy >= 0 && dx < ow && dy < oh)
						num_pixels[dy * ow + dx] = argb((uint32_t)a, (COL_FOCUS >> 16) & 255,
						                                (COL_FOCUS >> 8) & 255, COL_FOCUS & 255);
				}
			}
		}
		lv_draw_buf_destroy(buf);
		pen += g.adv_w;
	}
	num_dsc.header.magic = LV_IMAGE_HEADER_MAGIC;
	num_dsc.header.cf = LV_COLOR_FORMAT_ARGB8888;
	num_dsc.header.w = ow; num_dsc.header.h = oh; num_dsc.header.stride = ow * 4;
	num_dsc.data_size = ow * oh * 4; num_dsc.data = (const uint8_t *)num_pixels;
	lv_image_set_src(cd_num, &num_dsc);
	lv_obj_invalidate(cd_num);
}

static void countdown_show_left(void) {
	char b[24];
	snprintf(b, sizeof b, "%ld", cd_left);
	draw_number(b);
}

static void countdown_hide(void) {
	if (!cd_box) return;
	lv_obj_add_flag(cd_box, LV_OBJ_FLAG_HIDDEN);
	lv_obj_set_style_max_height(list_obj, list_full_h, 0);
}

static void countdown_start(void) {
	if (!have_def || opt_timeout <= 0) return;
	if (!num_pixels) num_pixels = alloc_pixels(NUM_MAX_W * NUM_MAX_H);
	if (!num_pixels) return;            /* no countdown rather than one nobody sees */
	cd_active = 1;
	cd_left = opt_timeout;
	cd_next_ms = ps_now_ms() + 1000;

	cd_box = flex_box(lv_screen_active(), LV_FLEX_FLOW_COLUMN, LV_FLEX_ALIGN_CENTER);
	lv_obj_set_width(cd_box, LV_PCT(100));
	lv_obj_add_flag(cd_box, LV_OBJ_FLAG_IGNORE_LAYOUT);
	lv_obj_remove_flag(cd_box, LV_OBJ_FLAG_CLICKABLE);
	lv_obj_set_style_pad_row(cd_box, 10, 0);
	lv_obj_align(cd_box, LV_ALIGN_TOP_MID, 0, (int32_t)(H * 54 / 100));
	cd_num = lv_image_create(cd_box);
	cd_name = lv_label_create(cd_box);
	lv_label_set_long_mode(cd_name, LV_LABEL_LONG_DOT);
	lv_obj_set_width(cd_name, LV_PCT(92));
	lv_obj_set_height(cd_name, lv_font_montserrat_48.line_height);
	lv_obj_set_style_text_align(cd_name, LV_TEXT_ALIGN_CENTER, 0);
	lv_obj_set_style_text_font(cd_name, &lv_font_montserrat_48, 0);
	lv_obj_set_style_text_color(cd_name, lv_color_hex(COL_FOCUS), 0);
	char b[256];
	snprintf(b, sizeof b, "Starting %s", def_name[0] ? def_name : def_key);
	lv_label_set_text(cd_name, b);
	lv_obj_t *hint = lv_label_create(cd_box);
	lv_label_set_text(hint, "Press any key to stop");
	lv_obj_set_style_text_font(hint, &lv_font_montserrat_18, 0);
	lv_obj_set_style_text_color(hint, lv_color_hex(COL_DIM), 0);
	countdown_show_left();

	/* the list ends above the countdown, with the default in view */
	lv_obj_set_style_max_height(list_obj, (int32_t)(H * 52 / 100) - 114, 0);
	lv_obj_update_layout(list_obj);
	for (int i = 0; i < nrow; i++)
		if (row_rec[i] >= 0 && ps_streq(recs[row_rec[i]].key, def_key)) lv_obj_scroll_to_view(row_obj[i], LV_ANIM_OFF);
}

static void countdown_tick(uint32_t now) {
	if (!cd_active || now < cd_next_ms) return;
	cd_next_ms += 1000;
	cd_left--;
	if (cd_left <= 0) finish(def_key, 0);
	countdown_show_left();
}

/* highlights the item of this page whose key is KEY; 0 when there is none */
static int focus_key(const char *key) {
	for (int k = 0; k < nrow; k++) {
		int ri = row_rec[k];
		if (ri >= 0 && ps_streq(recs[ri].key, key)) { focus_row(k); return 1; }
	}
	return 0;
}

static void handle_key(int code, int value) {
	int was_counting = cd_active;
	if (value == 1 || value == 2) countdown_stop();
	if (code == KEY_ESC) {
		if (!was_counting) go_back();   /* Esc while counting down only pauses */
		return;
	}
	if (value != 1 && value != 2) return;
	switch (code) {
	case KEY_UP: move_focus(-1); return;
	case KEY_DOWN: move_focus(1); return;
	case KEY_TAB: move_focus(1); return;
	case KEY_PAGEUP: for (int i = 0; i < 5; i++) move_focus(-1); return;
	case KEY_PAGEDOWN: for (int i = 0; i < 5; i++) move_focus(1); return;
	case KEY_HOME: focus_edge(0); return;
	case KEY_END: focus_edge(1); return;
	case KEY_LEFT: case KEY_BACKSPACE: go_back(); return;
	case KEY_RIGHT: {
		int fi = focus_index();
		if (fi >= 0 && row_rec[fi] >= 0 && recs[row_rec[fi]].more) open_sub(row_rec[fi]);
		return;
	}
	case KEY_ENTER: case KEY_KPENTER:
		if (value == 1) activate_focused();
		return;
	default:
		break;
	}
	if (value != 1) return;
	int d = -1;
	static const int kp[10] = { 82, 79, 80, 81, 75, 76, 77, 71, 72, 73 };  /* keypad 0..9 */
	if (code >= KEY_1 && code <= KEY_0) d = code == KEY_0 ? 0 : code - KEY_1 + 1;
	else for (int i = 0; i < 10; i++) if (code == kp[i]) d = i;
	if (d < 0) return;
	uint32_t now = ps_now_ms();
	if (now - digits_t > 1500) ndigits = 0;
	digits_t = now;
	if (ndigits < 7) digits[ndigits++] = '0' + d;
	digits[ndigits] = 0;
	if (focus_key(digits)) return;
	/* no item with these digits: start over with the last digit */
	ndigits = 0;
	digits[ndigits++] = '0' + d;
	digits[ndigits] = 0;
	focus_key(digits);
}

static void sink_key(int code, int value) { handle_key(code, value); }
static void sink_wheel(int up) { handle_key(up ? KEY_UP : KEY_DOWN, 1); }
static void sink_pointer(int x, int y, int pressed, int moved) {
	(void)moved;
	ptr_x = x; ptr_y = y; ptr_pressed = pressed;
	countdown_stop();
}

static void pointer_read(lv_indev_t *ind, lv_indev_data_t *d) {
	(void)ind;
	d->point.x = ptr_x;
	d->point.y = ptr_y;
	d->state = ptr_pressed ? LV_INDEV_STATE_PRESSED : LV_INDEV_STATE_RELEASED;
}

static void update_cursor(void) {
	if (!cursor_obj) return;
	if (!ps_input_cursor_seen()) return;
	lv_obj_remove_flag(cursor_obj, LV_OBJ_FLAG_HIDDEN);
	lv_obj_set_pos(cursor_obj, ptr_x - 8, ptr_y - 8);
}

/* ---------------------------------------------------------------- output and exit */

static void restore_console(void) {
	if (tty_fd >= 0) {
		ps_tty_set_text(tty_fd);
		ps_close(tty_fd);
		tty_fd = -1;
	}
}

static void finish(const char *key, int restore_only) {
	(void)restore_only;
	restore_console();
	if (out_path && !render_mode) {
		int fd = ps_open(out_path, 1 | 0100 | 01000 | 02000000);  /* O_WRONLY|O_CREAT|O_TRUNC|O_CLOEXEC */
		if (fd >= 0) {
			size_t n = ps_strlen(key);
			ps_write(fd, key, n);
			ps_write(fd, "\n", 1);
			ps_close(fd);
			ps_exit(0);
		}
		ps_puts(2, "perch-gui: cannot write the choice\n");
		ps_exit(1);
	}
	ps_exit(0);
}

/* SIGTERM and friends: restore and leave without a choice */
static void cancelled(void) {
	restore_console();
	ps_exit(0);
}

/* ---------------------------------------------------------------- render (PPM) */

static int write_all(int fd, const void *b, size_t n) {
	const uint8_t *p = b;
	while (n) {
		long r = ps_write(fd, p, n);
		if (r <= 0) return -1;
		p += r; n -= (size_t)r;
	}
	return 0;
}

static int render_ppm(const char *path) {
	char hdr[64];
	snprintf(hdr, sizeof hdr, "P6\n%u %u\n255\n", W, H);
	int fd = ps_open(path, 1 | 0100 | 01000 | 02000000);
	if (fd < 0) return 1;
	int rc = write_all(fd, hdr, ps_strlen(hdr)) || write_all(fd, render_buf, (size_t)W * H * 3);
	ps_close(fd);
	return rc ? 1 : 0;
}

/* ---------------------------------------------------------------- setup */

static int display_setup(void) {
	disp = lv_display_create((int32_t)W, (int32_t)H);
	if (!disp) return -1;
	lv_display_set_flush_cb(disp, flush_cb);
	lv_display_set_color_format(disp, LV_COLOR_FORMAT_ARGB8888);
	uint32_t rows = (uint32_t)(sizeof drawbuf / (W * 4));
	if (rows < 16) return -1;
	lv_display_set_buffers(disp, drawbuf, NULL, rows * W * 4, LV_DISPLAY_RENDER_MODE_PARTIAL);
	return 0;
}

static void ui_start(int page, int focus_rec) {
	build_ui();
	build_rows(page, focus_rec);
	if (cd_active == 0) countdown_start();
}

static int parse_size(const char *s, uint32_t *w, uint32_t *h) {
	long a = 0, b = 0;
	const char *x = s;
	while (*x && *x != 'x') x++;
	if (*x != 'x') return -1;
	char left[16], right[16];
	size_t ln = (size_t)(x - s);
	if (ln >= sizeof left) return -1;
	ps_copy(left, s, sizeof left);
	ps_copy(right, x + 1, sizeof right);
	left[ln] = 0;
	if (ps_parse_int(left, &a) || ps_parse_int(right, &b)) return -1;
	if (a < 64 || b < 64 || a > 4096 || b > 4096) return -1;
	*w = (uint32_t)a; *h = (uint32_t)b;
	return 0;
}

static int load_model(const char *path) {
	size_t len = 0;
	char *b = (char *)ps_slurp(path, &len);
	if (!b) return -1;
	parse_model(b);
	return 0;
}

/* --fbinfo: what /dev/fb0 is, for the saved diagnostics. Changes nothing. */
static int fbinfo_main(const char *path) {
	struct ps_fb_info in;
	char b[512];
	int r = ps_fb_info(path, &in);
	if (r != 0) {
		snprintf(b, sizeof b, "perch-gui: %s: %s\n", path, r == -1 ? "cannot be opened" : "is not a framebuffer");
		ps_puts(2, b);
		return 1;
	}
	snprintf(b, sizeof b,
	         "id %s\nvisible %ux%u, virtual %ux%u, offset %u,%u\nbits per pixel %u, grayscale %u, visual %u\n"
	         "line length %u, memory %u\nred %u:%u, green %u:%u, blue %u:%u, transparency %u:%u (offset:length)\n"
	         "size %ux%u mm, rotate %u\n",
	         in.id, in.xres, in.yres, in.xvirtual, in.yvirtual, in.xoffset, in.yoffset, in.bpp, in.grayscale,
	         in.visual, in.line, in.smem_len, in.bits[0][0], in.bits[0][1], in.bits[1][0], in.bits[1][1],
	         in.bits[2][0], in.bits[2][1], in.bits[3][0], in.bits[3][1], in.mm_w, in.mm_h, in.rotate);
	ps_puts(1, b);
	return 0;
}

static void usage(void) {
	ps_puts(2, "usage: perch-gui [--timeout S] [--default KEY] --assets DIR MODEL OUT\n"
	           "       perch-gui --restore | --mode | --fbinfo [DEVICE]\n"
	           "       perch-gui --render FILE.ppm --size WxH [--page ID] MODEL\n");
}

static int mode_main(void) {
	int fd = ps_tty_open();
	if (fd < 0) { ps_puts(2, "perch-gui: cannot open /dev/tty1\n"); return 1; }
	int m = ps_tty_get_mode(fd);
	ps_close(fd);
	if (m < 0) { ps_puts(2, "perch-gui: KDGETMODE failed\n"); return 1; }
	ps_puts(1, m == 1 /* KD_GRAPHICS */ ? "graphics\n" : "text\n");
	return 0;
}

static int restore_main(void) {
	int fd = ps_tty_open();
	if (fd < 0) { ps_puts(2, "perch-gui: cannot open /dev/tty1\n"); return 1; }
	ps_tty_set_text(fd);
	ps_close(fd);
	return 0;
}

static uint32_t next_wake(uint32_t lv_ms, uint32_t now) {
	uint32_t w = lv_ms < 1000 ? lv_ms : 1000;
	if (cd_active && cd_next_ms > now && cd_next_ms - now < w) w = cd_next_ms - now;
	if (scan_next_ms > now && scan_next_ms - now < w) w = scan_next_ms - now;
	return w;
}

long perch_main(long argc, char **argv) {
	int render = 0, page_arg = 0;
	const char *model = 0, *render_path = 0;
	uint32_t rw = 0, rh = 0;
	for (long i = 1; i < argc; i++) {
		const char *a = argv[i];
		if (ps_streq(a, "--restore")) return restore_main();
		if (ps_streq(a, "--mode")) return mode_main();
		if (ps_streq(a, "--fbinfo")) return fbinfo_main(i + 1 < argc ? argv[i + 1] : "/dev/fb0");
		if (ps_streq(a, "--timeout") && i + 1 < argc) { if (ps_parse_int(argv[++i], &opt_timeout)) { usage(); return 2; } }
		else if (ps_streq(a, "--default") && i + 1 < argc) { ps_copy(opt_default, argv[++i], sizeof opt_default); have_opt_default = 1; }
		else if (ps_streq(a, "--assets") && i + 1 < argc) assets_dir = argv[++i];
		else if (ps_streq(a, "--render") && i + 1 < argc) { render = 1; render_path = argv[++i]; }
		else if (ps_streq(a, "--size") && i + 1 < argc) { if (parse_size(argv[++i], &rw, &rh)) { usage(); return 2; } }
		else if (ps_streq(a, "--page") && i + 1 < argc) { long p; if (ps_parse_int(argv[++i], &p)) { usage(); return 2; } page_arg = (int)p; }
		else if (!model) model = a;
		else if (!out_path) out_path = a;
		else { usage(); return 2; }
	}
	if (!model || (!render && !out_path) || (render && !rw)) { usage(); return 2; }

	if (load_model(model) != 0) { ps_puts(2, "perch-gui: cannot read the model\n"); return 1; }
	if (have_opt_default) {
		ps_copy(def_key, opt_default, sizeof def_key);
		def_name[0] = 0;
		const char *l = rec_label_for_key(def_key);
		ps_copy(def_name, l, sizeof def_name);
		have_def = 1;
	} else if (have_def) {
		/* the D record's name is the label of the item it names, when that item exists */
		const char *l = rec_label_for_key(def_key);
		if (!def_name[0] || ps_streq(def_name, def_key)) ps_copy(def_name, l, sizeof def_name);
	}
	if (render) {
		W = rw; H = rh; render_mode = 1;
		render_buf = ps_mmap((size_t)W * H * 3, 0, -1);
		if (!render_buf) { ps_puts(2, "perch-gui: no memory\n"); return 1; }
	}

	lv_init();
	lv_tick_set_cb(ps_now_ms);  /* LVGL 9 has no LV_TICK_CUSTOM: without a clock it never redraws after the first frame */
	int sfd = -1;
	if (!render) {
		sfd = ps_signals_block();
		if (sfd < 0) { ps_puts(2, "perch-gui: cannot block signals\n"); return 1; }
	}
	if (!render) {
		tty_fd = ps_tty_open();
		if (tty_fd < 0) { ps_puts(2, "perch-gui: cannot open /dev/tty1\n"); return 1; }
		ps_tty_set_graphics(tty_fd, 1);
		if (ps_fb_open(&fb) != 0) {
			restore_console();
			ps_puts(2, "perch-gui: no usable /dev/fb0 (32, 24 or 16 bpp)\n");
			return 1;
		}
		W = fb.w; H = fb.h;
	}
	if (W > 1920 * 2 || H > 4096) { restore_console(); return 1; }
	if (display_setup() != 0) { restore_console(); ps_puts(2, "perch-gui: display setup failed\n"); return 1; }
	load_assets();
	if (!render) {
		static const struct ps_input_sink live_sink = { sink_key, sink_wheel, sink_pointer };  /* must outlive this block */
		ps_input_set_sink(&live_sink, (int)W, (int)H);
		lv_indev_t *ind = lv_indev_create();
		lv_indev_set_type(ind, LV_INDEV_TYPE_POINTER);
		lv_indev_set_read_cb(ind, pointer_read);
		ps_input_scan();
		scan_next_ms = ps_now_ms() + 1000;
	} else {
		static const struct ps_input_sink no_sink = { 0, 0, 0 };
		ps_input_set_sink(&no_sink, (int)W, (int)H);
	}

	ui_start(page_arg, -1);

	if (render) {
		for (int i = 0; i < 4; i++) lv_timer_handler();
		lv_obj_invalidate(lv_screen_active());
		lv_refr_now(disp);
		if (cursor_obj) lv_obj_add_flag(cursor_obj, LV_OBJ_FLAG_HIDDEN);
		lv_refr_now(disp);
		return render_ppm(render_path);
	}

	lv_refr_now(disp);
	shown_ms = ps_now_ms();
	for (;;) {
		uint32_t lv_ms = lv_timer_handler();
		uint32_t now = ps_now_ms();
		countdown_tick(now);
		if (now >= scan_next_ms) { ps_input_scan(); scan_next_ms = now + 1000; }
		ps_input_tick();
		update_cursor();
		uint32_t wait = next_wake(lv_ms, now);
		int fds[PS_MAX_DEV];
		int n = ps_input_fds(fds, PS_MAX_DEV);
		ps_wait(fds, n, sfd, (int)wait);
		if (ps_signal_read(sfd)) cancelled();
		n = ps_input_fds(fds, PS_MAX_DEV);
		for (int i = 0; i < n; i++) ps_input_drain(fds[i]);
	}
	return 0;
}
