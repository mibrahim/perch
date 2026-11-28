# menu: perch-gui, the graphical menu

Copyright 2026 The Perch Authors. Apache-2.0 for the Perch files (perch-gui.c, perch-sys.c/.h,
perch-libc.c, lv_conf.h, shim/). LVGL (in lvgl/) is MIT: see lvgl/LICENCE.txt and lvgl/COPYRIGHTS.md.

Built by `perch/gui.py` (`python3 -m perch.gui`, or `build()` from the build) into build/gui/perch-gui.
Needs clang and lld (`sudo apt install clang lld`). Freestanding aarch64, no libc, raw Linux syscalls.

## Vendored LVGL

* Version: LVGL 9.6.0 (MIT).
* Where from: https://github.com/lvgl/lvgl, release v9.6.0, file lvgl-v9.6.0-lite.zip,
  SHA256 3cbb7ddbedeb1672ad04908afe8ae290561d625d9307ea6a875d3863dae348ae.
* Kept: lvgl.h, lv_version.h, LICENCE.txt, COPYRIGHTS.md, include/ (public headers), src/ with
  core, display, draw (software renderer, blend and convert), font (Montserrat 18, 24, 32, 48, fmt_txt),
  indev, layouts/flex, misc, stdlib (builtin malloc, string, sprintf), themes/default, tick, osal/none,
  image (decoder core and bin decoder), libs/rle (used by the bin decoder), logging, fs (lv_fs core),
  widgets label, button, image, and the debugging/ headers that lv_global.h and lv_init.c include.
* Left out: drivers/ (all displays, input drivers, OS ports); libs/ except rle (PNG, JPEG, WebP, GIF,
  FreeType, TinyTTF, thorvg, lottie, ...); hardware draw backends (eve, nanovg, nema_gfx, nxp, opengles,
  renesas, sdl, sifli, vg_lite, dma2d, espressif: headers kept only because lv_draw_utils.c includes
  them); 3D, vector and gradient drawing; file systems other than lv_fs; the monkey, sysmon, profiler,
  test and fragment modules; widgets other than label, button and image; other Montserrat sizes.
* Changes to the vendored files: lvgl/include/lvgl/lvgl.h no longer includes the drivers/ headers, and
  lvgl/src/lv_init.c no longer includes the wayland private header. Nothing else was edited.
* The configuration is menu/lv_conf.h (ours, not the template).
* Size: about 6.5 MB on disk, 119 .c files compiled into the binary (375 KB, stripped).

## Build notes

* Compiled with `--target=aarch64-linux-gnu -ffreestanding -nostdlib -nostdinc -O2` and the clang resource
  headers only (stddef.h, stdint.h, stdarg.h, ...); menu/shim/ supplies string.h, stdlib.h, stdio.h,
  inttypes.h, math.h as far as needed. perch-libc.c provides memcpy and friends, built with the loop-idiom
  pass disabled so the loops are not turned back into calls.
* LVGL memory: its builtin allocator, a 2 MiB pool (LV_MEM_SIZE). Draw buffer: a static 1920x120 ARGB8888
  area (rows = buffer / (width x 4)).
* Object files are cached in build/gui/obj (rebuilt when the source, a header or the command line changes).
