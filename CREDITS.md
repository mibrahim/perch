# Credits

Perch's own code is small. Most of what makes a Chromebook boot Linux comes from the projects below,
and Perch would not exist without them. Thank you.

Licenses and exact versions are in [NOTICE](NOTICE) and `out/perch-<board>.json`. This page says who
did the work and what Perch uses it for.

## The Linux kernel

Perch's own kernel is mainline [Linux](https://kernel.org) (GPL-2.0), the stable release 6.18, with Perch's
configuration and two small patches (`kernel/patches/`, GPL-2.0).

## hexdump0815

Perch first ran on the HP Chromebook 11a because of
[hexdump0815](https://github.com/hexdump0815). From 0.2.0 Perch builds its own kernel from kernel.org's
source, and learned what the 11a needs by comparing with theirs. In 0.1.x, and in images built with
`--kernel chromebook`, these parts are taken unchanged from the [linux-mainline-mediatek-mt81xx-kernel](https://github.com/hexdump0815/linux-mainline-mediatek-mt81xx-kernel)
release 6.18.34-stb-cbm+:

- **The kernel.** It's Linux 6.18 configured for MediaTek Chromebooks, with the display, eMMC, USB,
  keyboard and kexec built in. At 26.7 MiB unpacked, it's small enough for the 11a's firmware.
  Debian's stock arm64 kernels (36 MiB and more) are refused, so without this build Perch would not
  start on this machine.
- **Its modules and device trees.** Perch's own "minimal" device tree for the 11a is the kukui tree
  from this release, with a few devices switched off.
- **The knowledge behind them.** Before Perch, hexdump0815's
  [imagebuilder](https://github.com/hexdump0815/imagebuilder) project and kernel builds had spent
  years getting Linux onto ARM Chromebooks.

Perch downloads the release from its GitHub page at build time and checks it against a pinned
SHA256. The repository doesn't include the release. Built images carry the kernel unchanged, packed and
signed for the firmware. Perch contains no code from imagebuilder.

Thank you, hexdump0815.

## What runs on the Chromebook

| Project | What Perch uses it for | License |
|---|---|---|
| [hexdump0815's MT81xx kernels](https://github.com/hexdump0815/linux-mainline-mediatek-mt81xx-kernel) | The kernel that ran Perch 0.1.x on the kukui boards (HP Chromebook 11a), still available with `--kernel chromebook`. It is a Linux 6.18 build tuned for MediaTek Chromebooks, and small enough for the firmware to load. Debian's stock kernels are too large. hexdump0815's years of work on these machines (see also [imagebuilder](https://github.com/hexdump0815/imagebuilder)) is what made the 11a work. | GPL-2.0 |
| [Linux](https://kernel.org) | Under all of the above, the kernel and its MediaTek, ChromeOS EC and kexec drivers. | GPL-2.0 |
| [LVGL](https://lvgl.io) | The graphical boot menu (`menu/`, vendored as LVGL 9.6.0). | MIT |
| [Montserrat](https://github.com/JulietaUla/Montserrat) by Julieta Ulanovsky and [Font Awesome](https://fontawesome.com) | The menu's lettering and symbols, through LVGL's built-in fonts. | OFL-1.1 |
| [kexec-tools](https://kernel.org/pub/linux/utils/kernel/kexec/) | Starting the chosen system from Perch. | GPL-2.0 |
| [BusyBox](https://busybox.net) | The shell and small tools inside Perch. | GPL-2.0 |
| [util-linux](https://github.com/util-linux/util-linux) (blkid), [LZ4](https://github.com/lz4/lz4), [Zstandard](https://github.com/facebook/zstd), glibc, zlib | Finding systems and unpacking their kernels. | GPL / LGPL / BSD |
| [ChromiumOS vboot](https://chromium.googlesource.com/chromiumos/platform/vboot_reference) | `cgpt` for the boot flags (priority, tries, successful) that decide which slot the firmware starts. | BSD-3-Clause |
| [Debian](https://www.debian.org) | Every package above is taken from Debian's arm64 archive. The standard image carries the Debian 13 network installer unchanged; it is the "Install Debian" entry. | various, free |

## What builds and tests Perch

| Project | What Perch uses it for |
|---|---|
| ChromiumOS vboot (`vbutil_kernel` and the developer keys in `vboot-kernel-utils`) | Signing the kernel partition so the firmware accepts it in developer mode |
| [U-Boot](https://u-boot.org) `mkimage` | Packing the kernel and device trees into a FIT image |
| [squashfs-tools](https://github.com/plougher/squashfs-tools) | The Perch bundle |
| [QEMU](https://www.qemu.org) | The emulated Chromebook in `python3 -m perch.v0test` |

## Thanks

- **hexdump0815**, for the kukui kernel, its device trees and the long-running work on Linux for ARM
  Chromebooks (see above).
- Everyone who maintains the projects above.

If we left out your project or got a detail wrong, please open an issue.
