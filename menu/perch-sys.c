/* Perch GUI: raw Linux (aarch64) system interface, no C library.
 * Copyright 2026 The Perch Authors. SPDX-License-Identifier: Apache-2.0 */
#include "perch-sys.h"

/* ---- entry and syscalls (aarch64 numbers) ---- */
long perch_main(long argc, char **argv);

__asm__(".section .text.start,\"ax\",%progbits\n"
	".global _start\n"
	"_start:\n"
	" mov x29, #0\n"
	" ldr x0, [sp]\n"
	" add x1, sp, #8\n"
	" bl ps_entry\n");

void ps_entry(long argc, char **argv) __attribute__((noreturn, used));
void ps_entry(long argc, char **argv) {
	ps_exit((int)perch_main(argc, argv));
}

#define SYS_faccessat 48
#define SYS_openat 56
#define SYS_close 57
#define SYS_lseek 62
#define SYS_read 63
#define SYS_write 64
#define SYS_ioctl 29
#define SYS_mmap 222
#define SYS_clock_gettime 113
#define SYS_exit_group 94
#define SYS_rt_sigprocmask 135
#define SYS_signalfd4 74
#define SYS_ppoll 73

long ps_syscall6(long n, long a, long b, long c, long d, long e, long f) {
	register long x8 __asm__("x8") = n;
	register long x0 __asm__("x0") = a;
	register long x1 __asm__("x1") = b;
	register long x2 __asm__("x2") = c;
	register long x3 __asm__("x3") = d;
	register long x4 __asm__("x4") = e;
	register long x5 __asm__("x5") = f;
	__asm__ volatile("svc 0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4), "r"(x5) : "memory");
	return x0;
}

#define AT_FDCWD (-100)
#define O_RDONLY 0
#define O_RDWR 02
#define O_CLOEXEC 02000000
#define O_NONBLOCK 04000
#define O_NOCTTY 0400

int ps_open(const char *path, int flags) {
	return (int)ps_syscall6(SYS_openat, AT_FDCWD, (long)path, flags, 0644, 0, 0);
}
long ps_read(int fd, void *buf, size_t n) { return ps_syscall6(SYS_read, fd, (long)buf, (long)n, 0, 0, 0); }
long ps_write(int fd, const void *buf, size_t n) { return ps_syscall6(SYS_write, fd, (long)buf, (long)n, 0, 0, 0); }
int ps_close(int fd) { return (int)ps_syscall6(SYS_close, fd, 0, 0, 0, 0, 0); }
long ps_ioctl(int fd, unsigned long req, void *arg) { return ps_syscall6(SYS_ioctl, fd, (long)req, (long)arg, 0, 0, 0); }
long ps_lseek(int fd, long off, int whence) { return ps_syscall6(SYS_lseek, fd, off, whence, 0, 0, 0); }
int ps_access(const char *path) { return (int)ps_syscall6(SYS_faccessat, AT_FDCWD, (long)path, 0, 0, 0, 0); }
void ps_exit(int code) { ps_syscall6(SYS_exit_group, code, 0, 0, 0, 0, 0); for (;;) {} }

void *ps_mmap(size_t n, int shared, int fd) {
	long flags = shared ? 1 : (0x2 | 0x20); /* MAP_SHARED, or MAP_PRIVATE|MAP_ANONYMOUS */
	long r = ps_syscall6(SYS_mmap, 0, (long)n, 3, flags, fd, 0);
	if (r < 0 && r > -4096) return NULL;
	return (void *)r;
}

uint32_t ps_now_ms(void) {
	long ts[2] = { 0, 0 };
	ps_syscall6(SYS_clock_gettime, 1 /* CLOCK_MONOTONIC */, (long)ts, 0, 0, 0, 0);
	return (uint32_t)(ts[0] * 1000 + ts[1] / 1000000);
}

uint32_t perch_tick_ms(void) { return ps_now_ms(); }

/* ---- strings ---- */
size_t ps_strlen(const char *s) { size_t n = 0; while (s[n]) n++; return n; }
int ps_streq(const char *a, const char *b) {
	while (*a && *a == *b) { a++; b++; }
	return *a == *b;
}
void ps_copy(char *dst, const char *src, size_t n) {
	size_t i = 0;
	if (!n) return;
	for (; i + 1 < n && src[i]; i++) dst[i] = src[i];
	dst[i] = 0;
}
void ps_puts(int fd, const char *s) { ps_write(fd, s, ps_strlen(s)); }
void ps_putint(int fd, long v) {
	char b[24]; int k = 0; unsigned long m = v < 0 ? 0UL - (unsigned long)v : (unsigned long)v;
	do { b[k++] = '0' + m % 10; m /= 10; } while (m);
	if (v < 0) b[k++] = '-';
	while (k) ps_write(fd, &b[--k], 1);
}
int ps_parse_int(const char *s, long *out) {
	long v = 0; int neg = 0, any = 0;
	if (*s == '-') { neg = 1; s++; } else if (*s == '+') s++;
	for (; *s >= '0' && *s <= '9'; s++) { v = v * 10 + (*s - '0'); any = 1; }
	if (!any || *s) return -1;
	*out = neg ? -v : v;
	return 0;
}
void ps_fmt_path(char *dst, size_t n, const char *dir, const char *name) {
	size_t d = ps_strlen(dir);
	ps_copy(dst, dir, n);
	if (d && dir[d - 1] != '/' && d + 1 < n) { dst[d] = '/'; dst[d + 1] = 0; d++; }
	ps_copy(dst + d, name, n > d ? n - d : 0);
}

uint8_t *ps_slurp(const char *path, size_t *len) {
	int fd = ps_open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0) return NULL;
	long n = ps_lseek(fd, 0, 2);
	ps_lseek(fd, 0, 0);
	if (n <= 0) { ps_close(fd); return NULL; }
	uint8_t *b = ps_mmap((size_t)n + 1, 0, -1);
	if (!b) { ps_close(fd); return NULL; }
	long got = 0;
	while (got < n) {
		long r = ps_read(fd, b + got, (size_t)(n - got));
		if (r <= 0) break;
		got += r;
	}
	ps_close(fd);
	b[got] = 0;
	*len = (size_t)got;
	return b;
}

/* ---- framebuffer ---- */
struct fb_bitfield { uint32_t offset, length, msb_right; };
struct fb_var { uint32_t xres, yres, xres_virtual, yres_virtual, xoffset, yoffset, bpp, grayscale;
	struct fb_bitfield red, green, blue, transp; uint32_t rest[24]; };
struct fb_fix { char id[16]; uint64_t smem_start; uint32_t smem_len, type, type_aux, visual;
	uint16_t xpanstep, ypanstep, ywrapstep; uint32_t line_length; uint64_t mmio_start;
	uint32_t mmio_len, accel; uint16_t capabilities, reserved[2]; };

int ps_fb_open(struct ps_fb *fb) {
	struct fb_var vi; struct fb_fix fi;
	int fd = ps_open("/dev/fb0", O_RDWR | O_CLOEXEC);
	if (fd < 0) return -1;
	if (ps_ioctl(fd, 0x4600 /* FBIOGET_VSCREENINFO */, &vi) < 0 ||
	    ps_ioctl(fd, 0x4602 /* FBIOGET_FSCREENINFO */, &fi) < 0) { ps_close(fd); return -2; }
	if (vi.bpp != 16 && vi.bpp != 24 && vi.bpp != 32) { ps_close(fd); return -3; }
	uint32_t vh = vi.yres_virtual ? vi.yres_virtual : vi.yres;
	/* Real hardware (HP 11a, MediaTek DRM): pixels stored through an mmap of /dev/fb0 did not reach the
	 * panel after the first frame. So the picture is kept in RAM and each changed band is handed to the
	 * kernel with write(), which always ends up on the screen (and tells DRM what changed). */
	(void)vh;
	uint8_t *m = ps_mmap((size_t)fi.line_length * vi.yres, 0, -1);
	if (!m) { ps_close(fd); return -4; }
	fb->mem = m;
	fb->fd = fd;
	fb->off = (long)vi.yoffset * fi.line_length;
	fb->w = vi.xres; fb->h = vi.yres; fb->bpp = vi.bpp; fb->line = fi.line_length;
	fb->roff = vi.red.offset; fb->rlen = vi.red.length;
	fb->goff = vi.green.offset; fb->glen = vi.green.length;
	fb->boff = vi.blue.offset; fb->blen = vi.blue.length;
	return 0;
}

int ps_fb_info(const char *path, struct ps_fb_info *out) {
	struct fb_var vi; struct fb_fix fi;
	int fd = ps_open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0) return -1;
	long bad = ps_ioctl(fd, 0x4600 /* FBIOGET_VSCREENINFO */, &vi) < 0 ||
	           ps_ioctl(fd, 0x4602 /* FBIOGET_FSCREENINFO */, &fi) < 0;
	ps_close(fd);
	if (bad) return -2;
	for (int i = 0; i < 16; i++) out->id[i] = fi.id[i];
	out->id[16] = 0;
	out->xres = vi.xres; out->yres = vi.yres; out->xvirtual = vi.xres_virtual; out->yvirtual = vi.yres_virtual;
	out->xoffset = vi.xoffset; out->yoffset = vi.yoffset; out->bpp = vi.bpp; out->grayscale = vi.grayscale;
	out->line = fi.line_length; out->smem_len = fi.smem_len; out->visual = fi.visual;
	const struct fb_bitfield *f[4] = { &vi.red, &vi.green, &vi.blue, &vi.transp };
	for (int i = 0; i < 4; i++) { out->bits[i][0] = f[i]->offset; out->bits[i][1] = f[i]->length; }
	/* the words after transp: nonstd, activate, height, width, ..., rotate is the fifteenth */
	out->mm_h = vi.rest[2]; out->mm_w = vi.rest[3]; out->rotate = vi.rest[14];
	return 0;
}

void ps_fb_push(const struct ps_fb *fb, uint32_t y1, uint32_t y2) {
	if (y2 >= fb->h) y2 = fb->h - 1;
	if (y1 > y2) return;
	const uint8_t *p = fb->mem + (size_t)y1 * fb->line;
	size_t n = (size_t)(y2 - y1 + 1) * fb->line;
	if (ps_lseek(fb->fd, fb->off + (long)y1 * fb->line, 0) < 0) return;
	while (n) {
		long w = ps_write(fb->fd, p, n);
		if (w <= 0) return;
		p += w; n -= (size_t)w;
	}
}

/* ---- console ---- */
#define KDSETMODE 0x4B3A
#define KDGETMODE 0x4B3B
#define KD_TEXT 0
#define KD_GRAPHICS 1
#define TCSETS 0x5402
#define TCFLSH 0x540B

int ps_tty_open(void) {
	return ps_open("/dev/tty1", O_RDWR | O_NOCTTY | O_CLOEXEC);
}

/* struct termios of the kernel: four u32 flags, the line discipline byte, 19 control characters */
struct ps_termios { uint32_t iflag, oflag, cflag, lflag; uint8_t line; uint8_t cc[19]; };

void ps_tty_set_text(int fd) {
	struct ps_termios t;
	uint8_t *p = (uint8_t *)&t;
	for (size_t i = 0; i < sizeof t; i++) p[i] = 0;
	t.iflag = 0x100 | 0x400;             /* ICRNL IXON */
	t.oflag = 0x1 | 0x4;                 /* OPOST ONLCR */
	t.cflag = 0x0f | 0x30 | 0x80 | 0x400; /* B38400 CS8 CREAD HUPCL */
	t.lflag = 0x1 | 0x2 | 0x8 | 0x10 | 0x20 | 0x8000; /* ISIG ICANON ECHO ECHOE ECHOK IEXTEN */
	t.cc[0] = 3; t.cc[1] = 28; t.cc[2] = 127; t.cc[3] = 21; t.cc[4] = 4; t.cc[5] = 0; t.cc[6] = 1;
	ps_ioctl(fd, KDSETMODE, (void *)KD_TEXT);
	ps_ioctl(fd, TCSETS, &t);
}

int ps_tty_get_mode(int fd) {
	int m = -1;
	if (ps_ioctl(fd, KDGETMODE, &m) < 0) return -1;
	return m;
}

void ps_tty_set_graphics(int fd, int on) {
	if (on) {
		ps_ioctl(fd, TCFLSH, (void *)0);  /* drop typed-ahead characters */
		ps_ioctl(fd, KDSETMODE, (void *)KD_GRAPHICS);
	} else {
		ps_ioctl(fd, KDSETMODE, (void *)KD_TEXT);
	}
}

/* ---- signals ---- */
#define SIG_BLOCK 0
#define SFD_NONBLOCK O_NONBLOCK
#define SFD_CLOEXEC O_CLOEXEC

int ps_signals_block(void) {
	/* SIGHUP SIGINT SIGQUIT SIGTERM */
	uint64_t mask = (1ULL << (1 - 1)) | (1ULL << (2 - 1)) | (1ULL << (3 - 1)) | (1ULL << (15 - 1));
	if (ps_syscall6(SYS_rt_sigprocmask, SIG_BLOCK, (long)&mask, 0, 8, 0, 0) < 0) return -1;
	long fd = ps_syscall6(SYS_signalfd4, -1, (long)&mask, 8, SFD_NONBLOCK | SFD_CLOEXEC, 0, 0);
	return fd < 0 ? -1 : (int)fd;
}

int ps_signal_read(int sfd) {
	uint8_t buf[128];
	long r = ps_read(sfd, buf, sizeof buf);
	if (r < 4) return 0;
	return (int)(buf[0] | buf[1] << 8 | buf[2] << 16 | (uint32_t)buf[3] << 24);
}

/* ---- input (evdev) ---- */
#define EV_SYN 0
#define EV_KEY 1
#define EV_REL 2
#define EV_ABS 3
#define SYN_REPORT 0
#define REL_X 0
#define REL_Y 1
#define REL_WHEEL 8
#define ABS_X 0
#define ABS_Y 1
#define ABS_MT_SLOT 0x2f
#define ABS_MT_POSITION_X 0x35
#define ABS_MT_POSITION_Y 0x36
#define ABS_MT_TRACKING_ID 0x39
#define KEY_ENTER 28
#define KEY_A 30
#define BTN_LEFT 0x110
#define BTN_TOUCH 0x14a
#define INPUT_PROP_POINTER 0
#define INPUT_PROP_DIRECT 1
#define EVIOCGRAB 0x40044590UL

struct input_event_raw { long sec, usec; uint16_t type, code; int32_t value; };
struct input_absinfo { int32_t value, minimum, maximum, fuzz, flat, resolution; };

static int bit_set(const uint8_t *b, unsigned n) { return (b[n / 8] >> (n % 8)) & 1; }
static unsigned long eviocgbit(unsigned ev, unsigned len) { return 0x80000000UL | ((unsigned long)len << 16) | (0x45UL << 8) | (0x20 + ev); }
static unsigned long eviocgabs(unsigned a) { return 0x80000000UL | (24UL << 16) | (0x45UL << 8) | (0x40 + a); }
static unsigned long eviocgprop(unsigned len) { return 0x80000000UL | ((unsigned long)len << 16) | (0x45UL << 8) | 0x09; }

struct ps_dev {
	int used, fd, idx;
	int kbd, rel, abs, direct, touchpad, mt;
	int minx, rangex, miny, rangey;
	int phys;              /* physical button (BTN_LEFT / BTN_TOUCH) pressed */
	int touching;          /* finger on the surface (tracking id) */
	int was_touching;
	int slot;
	int cur_x, cur_y, have_xy;
	int prev_x, prev_y, have_prev;
	int dx, dy;            /* relative motion since the last SYN */
	int tap_moved;
	uint32_t tap_t;
};

static struct ps_dev devs[PS_MAX_DEV];
static const struct ps_input_sink *sink;
static int scr_w, scr_h;
static int cur_x_fp, cur_y_fp;     /* cursor in 1/256 pixel */
static int cursor_seen;
static uint32_t pulse_until;       /* tap: release after this time */
static int pulse_x, pulse_y;
static int dev_index_known[64];

void ps_input_set_sink(const struct ps_input_sink *s, int w, int h) {
	sink = s; scr_w = w; scr_h = h;
	cur_x_fp = (w / 2) * 256; cur_y_fp = (h / 2) * 256;
}

static int clamp_i(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }
static void cursor_moved(void) {
	cur_x_fp = clamp_i(cur_x_fp, 0, (scr_w - 1) * 256);
	cur_y_fp = clamp_i(cur_y_fp, 0, (scr_h - 1) * 256);
	cursor_seen = 1;
}
static void pointer_event(int pressed, int moved) {
	if (sink && sink->pointer) sink->pointer(cur_x_fp >> 8, cur_y_fp >> 8, pressed, moved);
}

static void classify(struct ps_dev *d) {
	uint8_t ev[8] = { 0 }, key[96] = { 0 }, rel[8] = { 0 }, abs_[8] = { 0 }, prop[8] = { 0 };
	ps_ioctl(d->fd, eviocgbit(0, sizeof ev), ev);
	ps_ioctl(d->fd, eviocgbit(EV_KEY, sizeof key), key);
	ps_ioctl(d->fd, eviocgbit(EV_REL, sizeof rel), rel);
	ps_ioctl(d->fd, eviocgbit(EV_ABS, sizeof abs_), abs_);
	ps_ioctl(d->fd, eviocgprop(sizeof prop), prop);
	int has_key = bit_set(ev, EV_KEY), has_rel = bit_set(ev, EV_REL), has_abs = bit_set(ev, EV_ABS);
	d->kbd = has_key && bit_set(key, KEY_A) && bit_set(key, KEY_ENTER);
	d->rel = has_rel && bit_set(rel, REL_X) && bit_set(rel, REL_Y);
	d->mt = has_abs && bit_set(abs_, ABS_MT_POSITION_X) && bit_set(abs_, ABS_MT_POSITION_Y);
	int xy = has_abs && bit_set(abs_, ABS_X) && bit_set(abs_, ABS_Y);
	int btn = has_key && (bit_set(key, BTN_LEFT) || bit_set(key, BTN_TOUCH));
	d->abs = (xy || d->mt) && btn;
	d->direct = bit_set(prop, INPUT_PROP_DIRECT);
	d->touchpad = d->abs && bit_set(prop, INPUT_PROP_POINTER) && !d->direct;
	if (d->abs) {
		int ax = d->mt ? ABS_MT_POSITION_X : ABS_X, ay = d->mt ? ABS_MT_POSITION_Y : ABS_Y;
		struct input_absinfo ix = { 0, 0, 0, 0, 0, 0 }, iy = { 0, 0, 0, 0, 0, 0 };
		ps_ioctl(d->fd, eviocgabs(ax), &ix);
		ps_ioctl(d->fd, eviocgabs(ay), &iy);
		d->minx = ix.minimum; d->rangex = ix.maximum - ix.minimum;
		d->miny = iy.minimum; d->rangey = iy.maximum - iy.minimum;
		if (d->rangex <= 0) d->rangex = 1000;
		if (d->rangey <= 0) d->rangey = 1000;
	}
}

static void close_dev(struct ps_dev *d) {
	if (d->kbd) ps_ioctl(d->fd, EVIOCGRAB, (void *)0);
	ps_close(d->fd);
	dev_index_known[d->idx] = 0;
	d->used = 0;
}

/* Open every /dev/input/eventN not yet open; keyboards are grabbed so their keys stay out of the console. */
void ps_input_scan(void) {
	char path[32];
	for (int i = 0; i < 64; i++) {
		if (dev_index_known[i]) continue;
		int slot = -1;
		for (int j = 0; j < PS_MAX_DEV; j++) if (!devs[j].used) { slot = j; break; }
		if (slot < 0) break;
		/* "/dev/input/eventNN" */
		char num[8]; int k = 0; int n = i;
		do { num[k++] = '0' + n % 10; n /= 10; } while (n);
		ps_copy(path, "/dev/input/event", sizeof path);
		size_t l = ps_strlen(path);
		while (k) path[l++] = num[--k];
		path[l] = 0;
		int fd = ps_open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
		if (fd < 0) continue;
		struct ps_dev *d = &devs[slot];
		for (size_t z = 0; z < sizeof *d; z++) ((uint8_t *)d)[z] = 0;
		d->fd = fd; d->idx = i;
		classify(d);
		if (!d->kbd && !d->rel && !d->abs) { ps_close(fd); continue; }
		d->used = 1;
		dev_index_known[i] = 1;
		if (d->kbd) ps_ioctl(fd, EVIOCGRAB, (void *)1);
	}
}

int ps_input_fds(int *fds, int max) {
	int n = 0;
	for (int j = 0; j < PS_MAX_DEV && n < max; j++) if (devs[j].used) fds[n++] = devs[j].fd;
	return n;
}

static void handle_event(struct ps_dev *d, const struct input_event_raw *e) {
	if (e->type == EV_KEY) {
		if (e->code == BTN_LEFT || e->code == BTN_TOUCH) {
			if (d->touchpad) {
				if (e->code == BTN_TOUCH) return;   /* a finger on the pad is not a click */
				if (!cursor_seen) {                 /* nothing hidden is clicked */
					if (e->value) { cursor_moved(); pointer_event(0, 0); }
					return;
				}
			}
			d->phys = e->value != 0;
			if (d->abs || d->rel) pointer_event(d->phys, 0);
			return;
		}
		if (d->kbd && sink && sink->key && e->value != 0 && e->code < 0x100) sink->key(e->code, e->value);
		return;
	}
	if (e->type == EV_REL && d->rel) {
		if (e->code == REL_X) d->dx += e->value;
		else if (e->code == REL_Y) d->dy += e->value;
		else if (e->code == REL_WHEEL && sink && sink->wheel && e->value) sink->wheel(e->value > 0);
		return;
	}
	if (e->type == EV_ABS && d->abs) {
		if (e->code == ABS_MT_SLOT) { d->slot = e->value; return; }
		if (e->code == ABS_MT_TRACKING_ID && (!d->mt || d->slot == 0)) { d->touching = e->value >= 0; return; }
		int ax = d->mt ? ABS_MT_POSITION_X : ABS_X, ay = d->mt ? ABS_MT_POSITION_Y : ABS_Y;
		if (d->mt && d->slot != 0) return;
		if (e->code == ax) { d->cur_x = e->value; d->have_xy |= 1; }
		else if (e->code == ay) { d->cur_y = e->value; d->have_xy |= 2; }
		return;
	}
	if (e->type == EV_SYN && e->code == SYN_REPORT) {
		uint32_t now = ps_now_ms();
		if (d->touchpad) {
			int touching = d->touching;
			if (touching && !d->was_touching) {
				d->tap_t = now; d->tap_moved = 0; d->have_prev = 0;
				pointer_event(d->phys, 0);   /* no click, but the menu learns that someone is there */
			}
			if (touching && d->have_prev && d->have_xy == 3) {
				int ddx = d->cur_x - d->prev_x, ddy = d->cur_y - d->prev_y;
				if (ddx || ddy) {
					/* a full sweep of the pad crosses one and a half screens */
					cur_x_fp += (int)((long)ddx * scr_w * 256 * 3 / (2L * d->rangex));
					cur_y_fp += (int)((long)ddy * scr_h * 256 * 3 / (2L * d->rangey));
					cursor_moved();
					d->tap_moved += (ddx < 0 ? -ddx : ddx) + (ddy < 0 ? -ddy : ddy);
					pointer_event(d->phys, 1);
				}
			}
			if (!touching && d->was_touching && !d->phys && now - d->tap_t < 250 &&
			    d->tap_moved < d->rangex / 25) {
				if (cursor_seen) {
					pulse_until = now + 80; pulse_x = cur_x_fp >> 8; pulse_y = cur_y_fp >> 8;
					pointer_event(1, 0);
				} else cursor_moved();   /* the first tap only shows the cursor */
			}
			d->was_touching = touching;
			if (d->have_xy == 3) { d->prev_x = d->cur_x; d->prev_y = d->cur_y; d->have_prev = 1; }
			return;
		}
		if (d->abs) {
			if (d->have_xy == 3) {
				int x = (int)((long)(d->cur_x - d->minx) * (scr_w - 1) / d->rangex);
				int y = (int)((long)(d->cur_y - d->miny) * (scr_h - 1) / d->rangey);
				cur_x_fp = x * 256; cur_y_fp = y * 256;
			}
			int pressed = d->phys || d->touching;
			if (d->have_xy == 3) pointer_event(pressed, 1);
			else if (pressed != d->was_touching) pointer_event(pressed, 0);
			d->was_touching = pressed;
			return;
		}
		if (d->rel && (d->dx || d->dy)) {
			cur_x_fp += d->dx * 256; cur_y_fp += d->dy * 256;
			cursor_moved();
			d->dx = 0; d->dy = 0;
			pointer_event(d->phys, 1);
		}
		d->dx = 0; d->dy = 0;
	}
}

void ps_input_drain(int fd) {
	struct ps_dev *d = 0;
	for (int j = 0; j < PS_MAX_DEV; j++) if (devs[j].used && devs[j].fd == fd) d = &devs[j];
	if (!d) return;
	struct input_event_raw ev[32];
	for (;;) {
		long r = ps_read(fd, ev, sizeof ev);
		if (r == -11) return;          /* EAGAIN: nothing more */
		if (r <= 0) { close_dev(d); return; }  /* ENODEV or a read error: the device went away */
		for (long i = 0; i < r / (long)sizeof ev[0]; i++) handle_event(d, &ev[i]);
		if (r < (long)sizeof ev) return;
	}
}

/* Called every main-loop turn: ends a tap pulse. */
void ps_input_tick(void) {
	if (pulse_until && ps_now_ms() >= pulse_until) {
		pulse_until = 0;
		pointer_event(0, 0);
	}
}

int ps_input_cursor_seen(void) { return cursor_seen; }
int ps_input_cursor_x(void) { return cur_x_fp >> 8; }
int ps_input_cursor_y(void) { return cur_y_fp >> 8; }

/* ppoll over the given fds and the signal fd; returns after timeout_ms or when something is readable */
int ps_wait(const int *fds, int n, int sfd, int timeout_ms) {
	struct { int fd; short events, revents; } pf[PS_MAX_DEV + 2];
	int k = 0;
	for (int i = 0; i < n; i++) { pf[k].fd = fds[i]; pf[k].events = 1; pf[k].revents = 0; k++; }
	pf[k].fd = sfd; pf[k].events = 1; pf[k].revents = 0; k++;
	long ts[2] = { timeout_ms / 1000, (long)(timeout_ms % 1000) * 1000000L };
	long r = ps_syscall6(SYS_ppoll, (long)pf, k, (long)ts, 0, 8, 0);
	return (int)r;
}
