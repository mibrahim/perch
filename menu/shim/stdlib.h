/* Perch GUI shim: no C library. Copyright 2026 The Perch Authors. SPDX-License-Identifier: Apache-2.0 */
#ifndef PERCH_SHIM_STDLIB_H
#define PERCH_SHIM_STDLIB_H
#include <stddef.h>
void *malloc(size_t n);
void free(void *p);
void *realloc(void *p, size_t n);
void *calloc(size_t n, size_t m);
int abs(int v);
long strtol(const char *s, char **end, int base);
#define EXIT_SUCCESS 0
#define EXIT_FAILURE 1
#endif
