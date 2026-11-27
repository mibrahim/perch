/* Perch GUI shim: no C library. Copyright 2026 The Perch Authors. SPDX-License-Identifier: Apache-2.0 */
#ifndef PERCH_SHIM_STDIO_H
#define PERCH_SHIM_STDIO_H
#include <stdarg.h>
#include <stddef.h>
int snprintf(char *buf, size_t n, const char *fmt, ...);
int vsnprintf(char *buf, size_t n, const char *fmt, va_list ap);
#endif
