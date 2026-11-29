/* Perch GUI: raw Linux (aarch64) system interface, no C library.
 * Copyright 2026 The Perch Authors. SPDX-License-Identifier: Apache-2.0 */
#ifndef PERCH_SYS_H
#define PERCH_SYS_H

#include <stdint.h>
#include <stddef.h>

/* ---- syscalls ---- */
long ps_syscall6(long n, long a, long b, long c, long d, long e, long f);
int ps_open(const char *path, int flags);
long ps_read(int fd, void *buf, size_t n);
long ps_write(int fd, const void *buf, size_t n);
int ps_close(int fd);
long ps_ioctl(int fd, unsigned long req, void *arg);
long ps_lseek(int fd, long off, int whence);
void *ps_mmap(size_t n, int shared, int fd);
int ps_access(const char *path);       /* 0 when the path exists */
void ps_exit(int code) __attribute__((noreturn));
uint32_t ps_now_ms(void);              /* CLOCK_MONOTONIC */

/* ---- string and memory helpers ---- */
size_t ps_strlen(const char *s);
int ps_streq(const char *a, const char *b);
void ps_copy(char *dst, const char *src, size_t n);  /* always NUL-terminates */
void ps_puts(int fd, const char *s);
void ps_putint(int fd, long v);
int ps_parse_int(const char *s, long *out);          /* decimal, optional sign; 0 on success */
void ps_fmt_path(char *dst, size_t n, const char *dir, const char *name);
/* read a whole file into an anonymous mapping (NUL-terminated); returns NULL on failure */
uint8_t *ps_slurp(const char *path, size_t *len);

/* ---- framebuffer (/dev/fb0) ---- */
struct ps_fb {
	uint8_t *mem;         /* a copy of the visible area in RAM; ps_fb_push writes it to the screen */
	int fd;               /* /dev/fb0, kept open */
	long off;             /* byte offset of the visible area in /dev/fb0 (yoffset applied) */
	uint32_t w, h, bpp, line;
	uint32_t roff, rlen, goff, glen, boff, blen;
};
int ps_fb_open(struct ps_fb *fb);       /* 0 on success */
/* What the kernel says about /dev/fb0 (FBIOGET_VSCREENINFO and _FSCREENINFO), for --fbinfo. */
struct ps_fb_info {
	char id[17];
	uint32_t xres, yres, xvirtual, yvirtual, xoffset, yoffset, bpp, grayscale, line, smem_len, visual;
	uint32_t bits[4][2];  /* red, green, blue, transparency: offset, length */
	uint32_t mm_w, mm_h;  /* the panel's size, when the driver says */
	uint32_t rotate;
};
int ps_fb_info(const char *path, struct ps_fb_info *out);  /* 0 on success */
void ps_fb_push(const struct ps_fb *fb, uint32_t y1, uint32_t y2);  /* rows y1..y2 to the screen, via write() */

/* ---- console: KD graphics mode, always restored ---- */
int ps_tty_open(void);                  /* returns fd of /dev/tty1, or -1 */
void ps_tty_set_text(int fd);           /* KD_TEXT and a sane terminal */
int ps_tty_get_mode(int fd);            /* KD_TEXT = 0, KD_GRAPHICS = 1, -1 on error */
void ps_tty_set_graphics(int fd, int on);

/* ---- signals: blocked, collected through a signalfd (no handlers) ---- */
int ps_signals_block(void);             /* returns the signalfd, or -1 */
int ps_signal_read(int sfd);            /* the signal number read, or 0 */

/* ---- input (evdev) ---- */
#define PS_MAX_DEV 24
struct ps_dev;
void ps_input_scan(void);                /* open new /dev/input/event* devices, drop lost ones */
/* read all pending events from fd; calls back into perch-gui via ps_input_handle */
void ps_input_drain(int fd);
struct ps_input_sink {
	void (*key)(int code, int pressed);   /* keyboard key: code is a KEY_* value; pressed 1/0/2 repeat */
	void (*wheel)(int dir);
	void (*pointer)(int x, int y, int pressed, int moved); /* pointing device state, screen pixels */
};
void ps_input_set_sink(const struct ps_input_sink *s, int w, int h);

void ps_input_tick(void);                /* ends a tap pulse; call every loop turn */
int ps_input_cursor_seen(void);          /* 1 once a pointing device has moved or clicked */
int ps_input_cursor_x(void);
int ps_input_cursor_y(void);
/* poll the input fds and the signal fd for up to timeout_ms; returns the poll result */
int ps_wait(const int *fds, int n, int sfd, int timeout_ms);
int ps_input_fds(int *fds, int max);

#endif
