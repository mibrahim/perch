/* Perch GUI: the handful of C library functions LVGL and perch-gui use (no libc in this build).
 * Copyright 2026 The Perch Authors. SPDX-License-Identifier: Apache-2.0
 * Compiled with the loop-idiom pass disabled, so that the loops below are not turned back into calls. */
#include <stddef.h>
#include <stdint.h>
#include <stdarg.h>
#include <string.h>
#include <stdlib.h>
#include <stdio.h>

void *memcpy(void *dst, const void *src, size_t n) {
	uint8_t *d = dst; const uint8_t *s = src;
	while (n--) *d++ = *s++;
	return dst;
}

void *memmove(void *dst, const void *src, size_t n) {
	uint8_t *d = dst; const uint8_t *s = src;
	if (d == s || n == 0) return dst;
	if (d < s || d >= s + n) { while (n--) *d++ = *s++; }
	else { d += n; s += n; while (n--) *--d = *--s; }
	return dst;
}

void *memset(void *dst, int c, size_t n) {
	uint8_t *d = dst;
	while (n--) *d++ = (uint8_t)c;
	return dst;
}

int memcmp(const void *a, const void *b, size_t n) {
	const uint8_t *p = a, *q = b;
	for (; n; n--, p++, q++) if (*p != *q) return *p < *q ? -1 : 1;
	return 0;
}

void *memchr(const void *s, int c, size_t n) {
	const uint8_t *p = s;
	for (; n; n--, p++) if (*p == (uint8_t)c) return (void *)p;
	return NULL;
}

size_t strlen(const char *s) {
	size_t n = 0;
	while (s[n]) n++;
	return n;
}

int strcmp(const char *a, const char *b) {
	while (*a && *a == *b) { a++; b++; }
	return (uint8_t)*a - (uint8_t)*b;
}

int strncmp(const char *a, const char *b, size_t n) {
	for (; n; n--, a++, b++) {
		if (*a != *b) return (uint8_t)*a - (uint8_t)*b;
		if (!*a) break;
	}
	return 0;
}

char *strcpy(char *dst, const char *src) {
	char *d = dst;
	while ((*d++ = *src++)) ;
	return dst;
}

char *strncpy(char *dst, const char *src, size_t n) {
	char *d = dst;
	for (; n && (*d = *src); n--, d++, src++) ;
	for (; n; n--, d++) *d = 0;
	return dst;
}

char *strchr(const char *s, int c) {
	for (;; s++) { if (*s == (char)c) return (char *)s; if (!*s) return NULL; }
}

char *strrchr(const char *s, int c) {
	const char *r = NULL;
	for (;; s++) { if (*s == (char)c) r = s; if (!*s) return (char *)r; }
}

char *strstr(const char *h, const char *n) {
	size_t ln = strlen(n);
	for (; *h; h++) if (!strncmp(h, n, ln)) return (char *)h;
	return ln ? NULL : (char *)h;
}

/* Heap: LVGL allocates through its own pool (LV_USE_STDLIB_MALLOC builtin), so these are only referenced
 * if something outside LVGL asks; they abort rather than hide a missing allocator. */
void *malloc(size_t n) { (void)n; for (;;) {} }
void *calloc(size_t n, size_t m) { (void)n; (void)m; for (;;) {} }
void *realloc(void *p, size_t n) { (void)p; (void)n; for (;;) {} }
void free(void *p) { (void)p; }

int abs(int v) { return v < 0 ? -v : v; }

long strtol(const char *s, char **end, int base) {
	long v = 0; int neg = 0;
	while (*s == ' ' || *s == '\t') s++;
	if (*s == '-') { neg = 1; s++; } else if (*s == '+') s++;
	for (;; s++) {
		int d;
		if (*s >= '0' && *s <= '9') d = *s - '0';
		else if (*s >= 'a' && *s <= 'z') d = *s - 'a' + 10;
		else if (*s >= 'A' && *s <= 'Z') d = *s - 'A' + 10;
		else break;
		if (d >= base) break;
		v = v * base + d;
	}
	if (end) *end = (char *)s;
	return neg ? -v : v;
}

/* printf family: minimal, for LVGL's few uses of the C names (%d %u %x %s %c %ld %lu %%) */
struct pl_out { char *buf; size_t n, pos; };
static void pl_put(struct pl_out *o, char c) {
	if (o->pos + 1 < o->n) o->buf[o->pos] = c;
	o->pos++;
}
static void pl_num(struct pl_out *o, unsigned long v, unsigned base, int neg, int width, int zero) {
	char tmp[24]; int k = 0;
	do { unsigned d = v % base; tmp[k++] = d < 10 ? '0' + d : 'a' + d - 10; v /= base; } while (v);
	if (neg) tmp[k++] = '-';
	while (width > k) { pl_put(o, zero ? '0' : ' '); width--; }
	while (k) pl_put(o, tmp[--k]);
}
int vsnprintf(char *buf, size_t n, const char *fmt, va_list ap) {
	struct pl_out o = { buf, n, 0 };
	for (; *fmt; fmt++) {
		if (*fmt != '%') { pl_put(&o, *fmt); continue; }
		fmt++;
		int zero = 0, width = 0, lng = 0;
		if (*fmt == '0') { zero = 1; fmt++; }
		while (*fmt >= '0' && *fmt <= '9') width = width * 10 + (*fmt++ - '0');
		while (*fmt == 'l' || *fmt == 'z') { lng = 1; fmt++; }
		switch (*fmt) {
		case 'd': case 'i': {
			long v = lng ? va_arg(ap, long) : va_arg(ap, int);
			unsigned long m = v < 0 ? 0UL - (unsigned long)v : (unsigned long)v;
			pl_num(&o, m, 10, v < 0, width, zero); break; }
		case 'u': pl_num(&o, lng ? va_arg(ap, unsigned long) : va_arg(ap, unsigned), 10, 0, width, zero); break;
		case 'x': pl_num(&o, lng ? va_arg(ap, unsigned long) : va_arg(ap, unsigned), 16, 0, width, zero); break;
		case 'p': pl_num(&o, (unsigned long)va_arg(ap, void *), 16, 0, width, zero); break;
		case 'c': pl_put(&o, (char)va_arg(ap, int)); break;
		case 's': { const char *s = va_arg(ap, const char *); if (!s) s = "(null)";
			for (; *s; s++) pl_put(&o, *s); break; }
		case '%': pl_put(&o, '%'); break;
		default: pl_put(&o, '?'); break;
		}
	}
	if (n) buf[o.pos < n ? o.pos : n - 1] = 0;
	return (int)o.pos;
}
int snprintf(char *buf, size_t n, const char *fmt, ...) {
	va_list ap; va_start(ap, fmt);
	int r = vsnprintf(buf, n, fmt, ap);
	va_end(ap);
	return r;
}
