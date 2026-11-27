/* Perch GUI: glue between LVGL and perch-gui.c. Copyright 2026 The Perch Authors. SPDX-License-Identifier: Apache-2.0 */
#ifndef PERCH_LV_H
#define PERCH_LV_H
#include <stdint.h>
/* monotonic milliseconds, from clock_gettime in perch-gui.c */
uint32_t perch_tick_ms(void);
#endif
