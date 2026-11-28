<p align="center"><img src="graphics/logo-512.webp" alt="Perch - ARM Chromebook Linux Loader" width="360"></p>

# Perch – ARM Chromebook Linux Loader

> **⚠️ In development: use at your own risk.** Perch is early, experimental software, and we are
> still figuring things out as we test on real hardware. It has been tried on one Chromebook model
> only. Installing Perch erases the Chromebook's internal disk, including ChromeOS and any data on it.
> Things may not work, may change without notice, or may leave your Chromebook needing a ChromeOS
> recovery USB. Back up everything first, and only try it on a Chromebook you are prepared to
> recover.

Perch is a tiny Linux that lives in an ARM Chromebook's kernel partition. It boots on the stock
firmware in developer mode (no firmware flashing), shows a menu, finds the Linux systems and
installers on internal storage, SD cards and USB sticks, and starts the one you pick.

* Boot any installed Linux, from any disk.
* Install the Linux of your choice from its normal USB installer.
* Install Perch itself to the internal disk from the menu, so the USB stick is needed only once.

**Status: in development, version 0.1.8.** First device: HP Chromebook 11a (MT8183). See
[docs/PLAN.md](docs/PLAN.md); the feasibility tests on real hardware are in [docs/PHASE0.md](docs/PHASE0.md).
`bin/perch build` makes `out/perch-kukui-chromebook.img`; `bin/perch test` and `python3 -m perch.v0test`
boot it in QEMU. On the HP 11a, Install Perch, starting from the internal drive, updating, the built-in
Debian installer and starting the installed Debian have worked (up to 0.1.3). **Ubuntu 26.04 shows a black
screen there** ([notes](docs/UBUNTU-11A.md)); newer features have so far run only in QEMU.

## Your Linux stays independent of Perch

Perch is only the doorway. When you pick a system, Perch reads **that system's own boot menu** (its
`grub.cfg`), loads **that system's own kernel** from its own `/boot`, and hands the machine over to it
(`kexec`). After that, Perch is gone from memory; it plays no part in the running system.

* **Any distro:** Debian, Ubuntu, Fedora, Arch, postmarketOS, ... Whatever installs normally and works on
  your Chromebook's hardware boots through Perch. Each distro installs its own GRUB into its own
  partitions, as usual.
* **Upgrade as normal:** `apt upgrade`, new kernels, release upgrades. The distro updates its kernel and
  its `grub.cfg` as on any PC; Perch picks up the new kernel on the next boot.
* **Perch does not need upgrading** to keep your system working. If it boots your Linux today, it keeps
  booting it. An update is only needed for something new: a Chromebook model Perch does not know yet, a
  future filesystem or kernel format a distro starts using, or a fix. Updating is optional and safe
  (the new version is tried once; if it fails, the old one boots).

Perch's own kernel comes from Debian stable, because Perch has to run on the Chromebook before any
distro is installed. That choice does not limit which distro you run.

## Compatibility

Perch comes as two images: **`perch-arm64`** for 64-bit ARM Chromebooks and **`perch-armhf`** for
32-bit ones. "Kernel support" means the Debian kernel Perch uses ships the board's device trees and
drivers; "Tested" means someone booted Perch on that hardware.

**Chromebook QEMU testing:** every build of both images is booted in an emulated Chromebook in QEMU
(`perch test`): `perch-arm64` on a 64-bit ARM machine (Cortex-A53) and `perch-armhf` on a 32-bit one
(Cortex-A15, once that image exists). Firmware loads the Perch kernel partition the way a Chromebook does,
and the test disks hold an installed Linux and a distro installer.

The following tables list testing on **real hardware**. If you tested Perch on a Chromebook, please let us
know your results, whether it worked or not.

### 64-bit (`perch-arm64`)

| Family | Chip | Example models | Kernel support | Tested |
|---|---|---|---|---|
| kukui | MediaTek MT8183 | HP Chromebook 11a, Lenovo IdeaPad Duet | Debian 6.12 and 7.3 (backports) | in progress (HP 11a) |
| oak / elm | MediaTek MT8173 | Acer Chromebook R13 | Debian 6.12 and 7.3 | not yet |
| gru | Rockchip RK3399 | Samsung Chromebook Plus, Asus Chromebook Flip C101PA | Debian 6.12 and 7.3 | not yet |
| trogdor | Qualcomm SC7180 | Lenovo IdeaPad Duet 5, HP Chromebook x2 11 | Debian 6.12 and 7.3 | not yet |
| herobrine | Qualcomm SC7280 | | Debian 6.12 and 7.3 | not yet |
| corsola | MediaTek MT8186 | | Debian 6.12 and 7.3 | not yet |
| asurada | MediaTek MT8192 | Acer Chromebook 514 (CB514-2H) | Debian 6.12 and 7.3 | not yet |
| cherry | MediaTek MT8195 | Acer Chromebook Spin 513 (CP513-2H) | Debian 6.12 and 7.3 | not yet |
| geralt | MediaTek MT8188 | | Debian 7.3 (backports) only | not yet |
| rauru | MediaTek MT8196 | | not in Debian's kernels yet | no |

On the newer MediaTek chips (corsola, asurada, cherry, geralt), the kernel's support for some hardware
(display, sound, Wi-Fi) is still partial.

### 32-bit (`perch-armhf`, planned after the 64-bit image)

| Family | Chip | Example models | Kernel support | Tested |
|---|---|---|---|---|
| snow | Samsung Exynos 5250 | Samsung Chromebook (XE303C12) | Debian armhf (`armmp-lpae`) | not yet |
| peach | Samsung Exynos 5420 / 5800 | Samsung Chromebook 2 | Debian armhf | not yet |
| nyan | Nvidia Tegra K1 | Acer Chromebook 13 (CB5-311), HP Chromebook 14 G3 | Debian armhf | not yet |
| veyron | Rockchip RK3288 | Asus Chromebook C201, Asus Chromebook Flip C100PA | Debian armhf | not yet |

### How Perch is tested

* **Real hardware:** the only device the maintainer has is the **HP Chromebook 11a** (kukui, MT8183), so
  that is the only model tested on real hardware. Every other row is based on what the Debian kernel
  supports, not on a test.
* **QEMU:** checks the menu, the disk scan and the handoff on every build, but not real Chromebook
  hardware (display panels, keyboards, Wi-Fi chips).

**Testers wanted.** If you have another ARM Chromebook, please try Perch and open an issue with the
model, its board name (shown in Perch's menu), what worked (display, keyboard, touchpad, internal disk,
USB, booting your Linux) and what did not. Reports from other models are what turn "not yet" into "works".

## Install

> The screenshots are from the QEMU test machine (1280x800), not from a Chromebook.

### What you need

* An ARM Chromebook (see [docs/PLAN.md](docs/PLAN.md) for the models being tested; today the image is built
  for the MT8183 "kukui" family).
* A USB stick or USB SSD of 2 GB or more for Perch. The Debian 13 network installer is already on it.
* For another distro: a second stick with that distro's installer ISO.
* Your files backed up: turning on developer mode erases the Chromebook's local data, and installing Perch
  erases the internal disk.

### 1. Turn on developer mode (once)

Developer mode lets the Chromebook boot software that Google has not signed. It does not flash or
change the firmware.

1. Back up anything stored on the Chromebook itself (Downloads folder).
2. Enter recovery mode: hold **Esc + Refresh (⟳)** and press **Power**. On tablets/detachables: hold
   **Volume Up + Volume Down + Power** for about 10 seconds.
3. At the recovery screen press **Ctrl+D**. On newer models (menu-style recovery screen), you can also
   pick *Advanced options → Enable developer mode*. Confirm.
4. The Chromebook erases local data and switches to developer mode (about 5–10 minutes). Let it finish.
5. From now on every boot starts with an **"OS verification is off"** screen. Ctrl+D (or waiting about
   30 seconds) boots the internal disk; Ctrl+U boots USB.

> **Never press Space (or pick "Turn on OS verification") at that screen.** It turns developer mode off
> and erases the disk again; with Perch installed, the Chromebook then needs a ChromeOS recovery USB.

### 2. Allow booting from USB (once)

Go through ChromeOS's first setup screens (you can browse as Guest), then open a terminal: press
**Ctrl+Alt+T**, type `shell`, Enter. If `shell` is not available, press **Ctrl+Alt+→** (the F2 key),
log in as `chronos` instead. Then run:

```
sudo crossystem dev_boot_usb=1
```

### 3. Write Perch to a USB stick

Build the image on a Linux PC (packages: `u-boot-tools vboot-kernel-utils cgpt squashfs-tools lz4 zstd
device-tree-compiler clang lld`):

```bash
bin/perch build
```

The build downloads what it needs, including the Debian 13.8.0 arm64 network installer (it uses your copy in
`~/Downloads` if there is one) and checks it against a pinned SHA256. Write
`out/perch-kukui-chromebook.img` (about 900 MB) to the stick with GNOME Disks ("Restore Disk Image"),
balenaEtcher, or:

```bash
sudo dd if=out/perch-kukui-chromebook.img of=/dev/sdX bs=4M conv=fsync status=progress
```

`/dev/sdX` is the USB stick, not your PC's disk; check with `lsblk` first. Everything on it is erased.

**A small rescue and update stick:** `bin/perch build --lite` makes `out/perch-kukui-chromebook-lite.img`,
about 50 MiB, for a stick of 60 MB or more. It starts, installs, updates and repairs Perch like the full
image, but carries no Debian installer: installing a Linux then needs an installer ISO on another stick.
The internal drive gets the same partition sizes as from the full image, so either kind of stick can
update it later.

### 4. Boot Perch

Plug the stick into the Chromebook, power on, and press **Ctrl+U** at the "OS verification is off"
screen. (Ctrl+U, never Space.) The Perch menu appears:

![Perch's menu started from USB: Install Perch to this Chromebook, the built-in Debian installer, More](docs/screenshots/v0-usb-menu.png)

Choose with the arrow keys, the touchpad or a mouse, and press Enter. **More >** (or the right arrow) opens
an item's other choices. **More...** holds rescue, settings, information, reboot and power off.

### 5. Install Perch to the internal disk

Choose **Install Perch to this Chromebook**. Perch shows the internal disk and what is on it, and asks you
to type `ERASE` and then `yes`. **This erases the whole internal disk, ChromeOS included.**

![The warning: the disk, its partitions, the new layout, and the request to type ERASE](docs/screenshots/v0-install-warning.png)

Perch writes two kernel partitions (one for later updates), its data partition and the Debian installer,
checks every copy, and leaves the rest of the disk free for your Linux.

![Progress, checks and the request to remove the stick](docs/screenshots/v0-install-done.png)

Remove the stick, press Enter, and at the "OS verification is off" screen press **Ctrl+D**. Perch now starts
from the internal disk; the stick is no longer needed:

![Perch's menu started from the internal disk](docs/screenshots/v0-internal-menu.png)

**Updating Perch later:** boot a stick with a newer Perch; the menu offers "Update Perch on this
Chromebook". It erases nothing: the new version goes to the second kernel partition, is tried once, and the
old one starts again if it fails.

### 6. Install your Linux

* **Debian 13:** choose **Install Debian 13** (built in). It is Debian's own network installer, so **the
  bundled Debian installer needs a network connection; on Chromebooks where its Wi-Fi does not work, use a
  full installer ISO on a USB stick.** At partitioning choose **Guided - use the largest continuous free
  space**, never the entire disk, and leave the partitions named `PERCH...` and `DEBIAN-ISO` alone. If the
  installer says it cannot install a boot loader, continue: that is expected, Perch is the boot loader.
* **Another distro:** write its installer ISO to a second USB stick, plug it in, and choose it in the Perch
  menu ("Install Ubuntu 26.04 (USB stick)"). Install to the free space, as on any PC. *On the HP 11a, the
  Ubuntu 26.04 live installer started by Perch showed a black screen; not solved yet.*

![Debian 13 with Xfce on an HP Chromebook 11a, installed with Perch's built-in installer and started by Perch](docs/screenshots/hw-11a-debian-xfce.jpg)

*Debian 13 with Xfce on the HP Chromebook 11a (photo of the real screen), installed with Perch's built-in
installer and started by Perch, Wi-Fi working.*

**Debian desktop on MediaTek Chromebooks (kukui):** if the desktop does not start and X reports "Cannot run
in framebuffer mode. Please specify busIDs", tell X which device drives the screen. Find the card whose driver
is `mediatek-drm` (`for c in /sys/class/drm/card?; do echo $c $(basename $(readlink -f $c/device/driver)); done`),
then as root create `/etc/X11/xorg.conf.d/10-mediatek.conf` (use that card's number; on the HP 11a it is
`card0`, as below, tested):

```
Section "Device"
    Identifier "MediaTek display"
    Driver "modesetting"
    Option "kmsdev" "/dev/dri/card0"
EndSection
```

and restart the login screen (`systemctl restart display-manager`). The login screen may also be on
Ctrl+Alt+F1 rather than on the console shown after start-up.

> **If Perch stops starting from the internal disk after an install**, start from the Perch USB stick and
> choose **Repair Perch on this Chromebook**. It marks Perch's two kernel partitions again and erases
> nothing. (Do not use "Reinstall Perch" for this: it erases the disk.)
>
> What can cause it: Debian's guided partitioning turns those two partitions into ordinary Linux
> partitions. Perch prevents that in Debian installers it starts, the built-in one and Debian 13 ISOs on
> your own stick. Ubuntu 26.04's installer keeps the type of existing partitions according to its code;
> an install with it has not been tried. Other installers are unknown.

![The Ubuntu 26.04.1 desktop installer, started by Perch in the QEMU test machine](docs/screenshots/qemu-ubuntu-installer.png)

*The Ubuntu 26.04.1 desktop installer, started from an earlier Perch menu in the QEMU test machine.
Installing to the disk from there is not tested yet.*

### 7. Use it

After the install, the menu lists your system by name; its other kernels and recovery entries are under
**More >**. Once a system is installed, Perch starts the last one you used after 5 seconds, counting down
in large figures; any key or touch stops the countdown (Enter starts the highlighted entry at once). In the
text menu, Esc and then Enter stop it. **More... → Settings** chooses the default system and the countdown (or
turns it off).

### Undo: back to ChromeOS

Make a ChromeOS recovery USB with Google's Chromebook Recovery Utility on another computer and boot
it (Esc + Refresh + Power). This restores ChromeOS and removes Perch.

## License

Apache-2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE). The repository holds source only. Images
made by `perch build` also contain GPL-2.0 software (Linux, BusyBox, kexec-tools) downloaded from
Debian at build time, under its own license.
