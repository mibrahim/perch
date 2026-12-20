# Perch's own kernel

One small arm64 kernel for the Chromebooks mainline Linux knows: enough to show Perch's menu, read the
keyboard, reach disks and USB sticks and start another system with kexec. It is mainline Linux 6.18.34,
pinned by SHA256 in [perch/mainline.py](../perch/mainline.py). No GPU, no touchpad, no Wi-Fi, no sound,
no modules.

It is the default from Perch 0.2.0. **It runs on the HP Chromebook 11a** (MT8183, kappa): display, keyboard,
eMMC, USB and starting Debian 13 and Ubuntu 26.04. **It has not been started on any other Chromebook**; for
those, only the device trees and the drivers they need were checked, and QEMU exercises none of a real board's
drivers. The third-party kernel of 0.1.x is
still built by `bin/perch build --kernel chromebook` (kukui only).

| | Image, unpacked | compressed (lz4) |
|---|---|---|
| third-party kernel of 0.1.x (MediaTek only) | 26.7 MiB | 14.0 MB |
| `perch` | 14.6 MiB | 6.6 MB |
| `perch` without the display drivers | 12.7 MiB | 5.8 MB |

## Building

    bin/perch build             # out/perch-<version>-arm64.img, board "chromebooks"
    bin/perch build --lite      # out/perch-<version>-arm64-lite.img, for a rescue and update stick

No root and no cross compiler: clang, lld and the llvm tools (15 or newer) build it. flex and bison are
taken from Debian's amd64 packages into `build/hosttools/` when the host has none. The result is kept in
`build/kernel/<flavour>/` and rebuilt only when the source, a fragment, a patch or the compiler changes.
A clean build takes about 90 s on 32 cores. `python3 -m perch.mainline perch-nodisplay` builds a
variant without display drivers, only to measure what they cost: it is not meant to run.

## What it covers

127 device trees, all in the one image ([chromebooks.conf](../initramfs/modules/chromebooks.conf)); the
firmware picks the one that matches the machine. **123 of them are covered; 4 have no picture** (see "Left
for builds of their own"): the three RK3399 scarlet tablets and one MT8186 starmie variant. They are still
in the image.

| SoC | boards | device trees |
|---|---|---|
| MT8173 | elm, hana | 3 |
| MT8183 | kukui: krane, kodama, kakadu, katsu; jacuzzi: burnet, cozmo, damu, fennel, juniper, kappa, kenzo, makomo, pico, willow | 27 |
| MT8186 | corsola: chinchou, magneton, ponyta, rusty, squirtle, starmie, steelix, tentacool, tentacruel, voltorb | 19 |
| MT8188 | geralt: ciri | 8 |
| MT8192 | asurada: hayato, spherion | 2 |
| MT8195 | cherry: dojo, tomato | 4 |
| RK3399 | gru: bob, kevin (and scarlet's 3 trees, without a picture) | 5 |
| SC7180 | trogdor: coachz, homestar, kingoftown, lazor, limozeen, pazquel, pazquel360, pompom, quackingstick, wormdingler and the reference board | 47 |
| SC7280 | herobrine: evoker, villager, zombie and the reference boards | 12 |

Not covered: the 32-bit Chromebooks (RK3288, Tegra K1, Exynos).

## Display

Chromebook firmware switches its display off before it starts the kernel (depthcharge's handoff
cleanup, from its source), so the picture needs the SoC's own display drivers. The firmware's
framebuffer is still built in (coreboot's table, `simple-framebuffer`, `simpledrm`): it costs little, and
the saved logs show whether the record exists. The real driver removes it when it takes over, so that
`/dev/fb0` is the screen that works. Without any framebuffer Perch shows its text menu only on a serial
console.

| piece | boards |
|---|---|
| MediaTek DRM (DSI, DisplayPort/eDP, HDMI) | every MT81xx above |
| Rockchip DRM, Analogix eDP | gru bob, kevin |
| Qualcomm DRM: DPU, DSI, DisplayPort | every SC7180 and SC7280 above |
| ANX7625 bridge | kukui jacuzzi (12 boards), corsola (7), asurada |
| PS8640 bridge | elm, hana; corsola tentacool, tentacruel; trogdor lazor, limozeen, pazquel (Parade), pazquel360, kingoftown, homestar |
| SN65DSI86 bridge | trogdor, coachz, homestar, lazor, limozeen, pazquel (TI), pompom |
| IT6505 bridge (the USB-C DisplayPort; the display waits for it) | corsola |
| eDP panels (`panel-edp`) | every laptop above, bob and kevin included |
| BOE TV101WUM family of DSI panels | krane, kodama, kakadu, katsu, quackingstick, wormdingler |
| Himax HX83102 panels | geralt, starmie |
| Samsung ATNA33XC20 OLED | homestar |

The command line keeps `clk_ignore_unused pd_ignore_unused regulator_ignore_unused`, and
`msm.skip_gpu=1 msm.separate_gpu_kms=1`: Linux 6.18 compiles Qualcomm's GPU code into its display driver
(about 210 KiB of object code, no switch to leave it out), and these keep the display from waiting for a
GPU that has no clocks here.

### Left for builds of their own

| board | what is missing | effect |
|---|---|---|
| rk3399 scarlet, 3 trees (Chromebook Tab 10, CT100) | DSI, Innolux P097PFG and Kingdisplay KD097D04 panels | no picture |
| mt8186 starmie, the variant with the ILI9882T panel | that panel's driver | no picture |
| rk3399 gru | PCIe (its Wi-Fi), the USB-C DisplayPort | none for Perch |

## Saved logs

Perch saves what the kernel knows to its PERCH partition (the stick's, or the internal drive's once
installed) by itself, 5, 20 and 60 seconds after start ([initramfs/autolog.sh](../initramfs/autolog.sh)):
`perch/logs/auto-NNNN-tSS.txt`, with
`/proc/fb`, the framebuffer's modes and pixel format (`perch-gui --fbinfo`, from the 20 s file on), DRM
connectors, backlight, the coreboot bus and firmware log, the firmware's device tree nodes, drivers
bound, deferred probes, power domains, regulators and dmesg. The newest 8 starts are kept, fewer when the
partition is small (the lite stick).

## Updating

A stick offers **Update Perch** to an installed Perch of an older version, and to one of the same version
that is another build: while a version is being tested, rebuilds keep its number. Every build has an ID
(8 hex digits, from everything it is made of; shown in the saved logs' first line), and its bundle on the
PERCH partition is `tools-<version>.b<ID>`, so the old bundle stays for the old kernel. The very same build
is offered only as "Reinstall", which erases the internal disk.

### When an updated Perch counts as working

An update goes into the spare kernel partition and is tried once. The new Perch marks itself as working
when it reaches its menu **and**, on a Chromebook, has a display other than the firmware's framebuffer and
the EC's keyboard or buttons. Without them it changes no flags, and the next start uses the old Perch. A
display that the kernel finds but that stays dark cannot be noticed: try a new image from the stick before
updating from it. To go back by hand, from the old stick's rescue shell, switch the new slot off (`cgpt
show /dev/mmcblk0` says which of PERCH-KERN-A and -B is the new one, the one with priority 2):

    cgpt add -i NUMBER -P 0 -T 0 -S 0 /dev/mmcblk0

## Fragments

The configuration is `make allnoconfig` plus these, in this order; a later line wins. The build fails when
a requested line is not in the final `.config`.

| fragment | what it holds |
|---|---|
| `perch-base.config` | what every board needs: errata, init, kexec, filesystems, console, USB storage and keyboards |
| `chromebook.config` | ChromeOS EC (SPI and I2C) and its keyboard, coreboot's tables, NVMe |
| `mediatek.config`, `mt81*.config` | MediaTek: shared drivers, then each SoC's clocks and pins |
| `rk3399.config` | Rockchip RK3399 |
| `qcom.config`, `sc7*.config` | Qualcomm: shared drivers, then each SoC |
| `qemu.config` | QEMU's virt machine, for the tests |
| `display-fb.config` | the firmware's framebuffer and the text console |
| `display-drm.config` | bridges, panels, backlight |
| `mediatek-drm.config`, `rockchip-drm.config`, `qcom-drm.config` | the SoCs' display engines |

## Adding a family or a board

1. Write `<soc>.config` (and a vendor fragment where several SoCs share one), add it to `SOCS` in
   [perch/mainline.py](../perch/mainline.py), and the board's device trees to
   [chromebooks.conf](../initramfs/modules/chromebooks.conf). ChromiumOS's split configs
   (`chromeos/config/` in its kernel tree) show which options a family needs; take the options, not the
   whole configuration.
2. Check dependencies, not only drivers: one missing provider leaves its users waiting for ever.
   MediaTek's power controller needs the clock drivers of blocks Perch never uses; a MediaTek display waits
   for every output in its graph. `python3 -m perch.dtcheck` follows every board's storage, USB, keyboard
   and display to their supplies, PHYs, clocks, power domains and the rest, and names the devices for which
   the built kernel has no driver ([perch/dtcheck.py](../perch/dtcheck.py)). `test/test_drivers.py` fails on
   any gap that is not listed there as known.
3. `allnoconfig` also switches off options Kconfig would default to on. Check the sub-options of a new
   driver (QEMU's display showed nothing without `DRM_VIRTIO_GPU_KMS`).

## Patches

`patches/*.patch` are applied to the unpacked source. They change the Linux kernel and are therefore
**GPL-2.0-only**, unlike the rest of Perch (Apache-2.0).

* `0001-coreboot-table-reg-fallback.patch`: on the HP 11a every boot of a 6.18 kernel logs that the
  coreboot table driver failed with error -22, which would also cost `/sys/firmware/log`. The patch uses
  the node's `reg` as written (only if it points into DRAM) and logs what it found. **Whether it helps is
  unknown**; the saved logs will say.
* `0002-drm-mediatek-remove-firmware-framebuffers.patch`: MediaTek's display driver removes the
  firmware's framebuffer when it binds, as Rockchip's and Qualcomm's do.

## Known limits

* No CPU frequency scaling: the CPUs run at the speed the firmware left.
* The USB-C ports rely on the embedded controller and the state the firmware left.
* Tablets without their keyboard have no input.
* The graphical menu draws at the panel's own resolution, so its text is small on high-resolution
  tablets, and sideways on a panel mounted portrait.
* The firmware's size limits are known for the HP 11a only. The kernel partition holds 20.6 MB.
* A kernel that dies before `/init` leaves no log.
