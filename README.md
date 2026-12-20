<p align="center"><img src="graphics/logo-512.webp" alt="Perch - ARM Chromebook Linux Loader" width="360"></p>
<p align="center"><b>🌐 <a href="https://mibrahim.github.io/perch">mibrahim.github.io/perch</a></b> · <a href="https://github.com/mibrahim/perch/releases/latest">Download</a></p>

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
* A Linux rescue login (**More... → Rescue shell**, or the `s` key), from the USB stick or from the copy on the internal disk,
  for fixing a system that doesn't start.

**Status: in development, version 0.2.0.** One Chromebook works end to end: the **HP Chromebook 11a**
(MT8183, "kukui"). What was tested on the real machine, and with which version:

| On the HP Chromebook 11a | Result | Tested with |
|---|---|---|
| Perch from a USB stick, graphical menu, keyboard | works | 0.2.0 |
| Install Perch to the internal disk (eMMC), start from it | works | 0.2.0 |
| Update Perch from a newer stick, without erasing | works | 0.2.0 |
| Erase and reinstall Perch | works | 0.2.0 |
| **Install Ubuntu 26.04.1 Desktop to the internal disk, then start it through Perch** | works (installed with Wi-Fi off; [notes](designdocs/UBUNTU-11A.md)) | 0.2.0 |
| Start an installed Debian 13 | works (to the desktop) | 0.2.0 |
| Install Debian 13 with the built-in installer | works (Xfce, Wi-Fi) | 0.1.x |
| Rescue shell | works | 0.2.0 |
| Repair, the lite image, the large countdown, log capture (`g`) | works | 0.1.x |

**New in 0.2.0:** Perch's own kernel, in one image for the arm64 Chromebooks listed below
([kernel/README.md](kernel/README.md)); Ubuntu 26.04 Desktop installs to the internal disk; installing Perch no
longer copies an installer to the disk and makes a 1 GiB swap partition instead; the build asks which installers
go on the stick. **Perch's menu no longer uses the touchpad or touchscreen:** the new kernel has no drivers for
them. Use the keyboard or a USB mouse. The Linux you start is not affected.

Plans and design: [designdocs/PLAN.md](designdocs/PLAN.md); the first hardware experiments: [designdocs/PHASE0.md](designdocs/PHASE0.md).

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

Perch needs its own kernel, because it has to run on the Chromebook before any distro is installed. From
0.2.0 that is a small build of mainline Linux 6.18 with only what Perch uses (about 15 MiB unpacked; the
11a's firmware refuses kernels larger than about 32 MiB, which rules out Debian's stock arm64 kernels).
It is built from the kernel.org source, pinned by SHA256, with [Perch's configuration](kernel/README.md).
Versions 0.1.x used [hexdump0815's MT81xx kernel](https://github.com/hexdump0815/linux-mainline-mediatek-mt81xx-kernel),
which `bin/perch build --kernel chromebook` still builds for kukui. Perch's kernel does not limit which
distro you run; each distro boots its own kernel.

## Compatibility

One image covers the 64-bit families below except rauru; the firmware picks the device tree of
the machine. A 32-bit image is planned. "Kernel support" says which kernel carries the board's device trees
and drivers; for the untested rows that is on paper only. The RK3399 "scarlet" tablets and one MT8186
tablet variant have no picture yet
([kernel/README.md](kernel/README.md)). "Tested" means someone booted Perch on that hardware.

The following tables list testing on **real hardware**. If you tested Perch on a Chromebook, please let us
know your results, whether it worked or not.

### 64-bit (`perch-arm64`)

| Family | Chip | Example models | Kernel support | Tested |
|---|---|---|---|---|
| kukui | MediaTek MT8183 | HP Chromebook 11a, Lenovo IdeaPad Duet | Perch's kernel 6.18 | **works** (HP 11a: Perch, Debian 13, Ubuntu 26.04); Duet not yet |
| oak / elm | MediaTek MT8173 | Acer Chromebook R13 | Perch's kernel 6.18 | not yet |
| gru | Rockchip RK3399 | Samsung Chromebook Plus, Asus Chromebook Flip C101PA (not the scarlet tablets: no picture) | Perch's kernel 6.18 | not yet |
| trogdor | Qualcomm SC7180 | Lenovo IdeaPad Duet 5, HP Chromebook x2 11 | Perch's kernel 6.18 | not yet |
| herobrine | Qualcomm SC7280 | | Perch's kernel 6.18 | not yet |
| corsola | MediaTek MT8186 | | Perch's kernel 6.18 | not yet |
| asurada | MediaTek MT8192 | Acer Chromebook 514 (CB514-2H) | Perch's kernel 6.18 | not yet |
| cherry | MediaTek MT8195 | Acer Chromebook Spin 513 (CP513-2H) | Perch's kernel 6.18 | not yet |
| geralt | MediaTek MT8188 | | Perch's kernel 6.18 | not yet |
| rauru | MediaTek MT8196 | | not in Perch's kernel yet | no |

On the newer MediaTek chips (corsola, asurada, cherry, geralt), the support in your Linux's own kernel for
some hardware (display, sound, Wi-Fi) may still be partial.

### 32-bit (`perch-armhf`, planned after the 64-bit image)

| Family | Chip | Example models | Kernel support | Tested |
|---|---|---|---|---|
| snow | Samsung Exynos 5250 | Samsung Chromebook (XE303C12) | Debian armhf (`armmp-lpae`) | not yet |
| peach | Samsung Exynos 5420 / 5800 | Samsung Chromebook 2 | Debian armhf | not yet |
| nyan | Nvidia Tegra K1 | Acer Chromebook 13 (CB5-311), HP Chromebook 14 G3 | Debian armhf | not yet |
| veyron | Rockchip RK3288 | Asus Chromebook C201, Asus Chromebook Flip C100PA | Debian armhf | not yet |

### How Perch is tested

* **Real hardware:** the only device the maintainer has is the **HP Chromebook 11a** (kukui, MT8183), so
  that is the only model tested on real hardware. Every other row is based on kernel support, not on a test.
* **QEMU:** an emulated 64-bit ARM machine boots the Perch image with its kernel partition loaded the way a
  Chromebook's firmware does, and runs scripted stages: the menu, installing Perch to a virtual internal
  disk, starting from it, updates and failed updates, repair, and full Debian installs that are then started
  through Perch (`python3 -m perch.v0test`; `--core` runs the quick set). QEMU cannot check real Chromebook
  hardware: the firmware's own checks, display panels, keyboards, Wi-Fi chips. Several bugs so far showed
  up only on the 11a, which is why hardware results are listed separately.

**Testers wanted.** If you have another ARM Chromebook, please try Perch and open an issue with the
model, its board name (shown in Perch's menu), what worked (display, keyboard, touchpad, internal disk,
USB, booting your Linux) and what did not. Reports from other models are what turn "not yet" into "works".

## Install

> The menu screenshots are from the QEMU test machine (1280x800); the Debian desktop photo is from the
> real HP 11a.

### What you need

* A 64-bit ARM Chromebook from the [table above](#64-bit-perch-arm64). Only the HP 11a has been tested.
* A USB stick or USB SSD of 2 GB or more for Perch. The Debian 13 network installer is already on it.
* For Ubuntu 26.04 Desktop: its arm64 ISO, on a second stick, or on Perch's own stick if you build the image
  yourself (8 GB or more). Perch's downloads do not include Ubuntu.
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

**Download** `perch-0.2.0-arm64.img.xz` from the [releases page](https://github.com/mibrahim/perch/releases/latest)
and write it to the stick (everything on the stick is erased; check the name with `lsblk` first):

```bash
xz -dc perch-0.2.0-arm64.img.xz | sudo dd of=/dev/sdX bs=4M conv=fsync status=progress
```

Then go on with step 4. **Or build it yourself**, which also lets you choose the installers on the stick. On a
Linux PC (packages: `u-boot-tools vboot-kernel-utils cgpt squashfs-tools lz4 zstd
device-tree-compiler clang lld llvm make m4 bc libssl-dev`):

```bash
bin/perch build
```

The build downloads what it needs, including the kernel source (150 MB; compiling it takes about two minutes
on 32 cores, once) and the Debian 13.8.0 arm64 network installer (it uses your copy in `~/Downloads` if
there is one), and checks both against pinned SHA256 sums.

**Which installers go on the stick:** run in a terminal with none of `--iso`, `--additional-iso`, `--no-iso`
and `--lite`, the build first asks. Enter takes the default, the Debian installer, as before:

```
Which installers go on the USB stick?
  1) Debian 13.8.0 netinst (704 MiB)  [default]
  2) Ubuntu Desktop (your ISO; the image grows by its size)
  3) Both: Debian and Ubuntu Desktop
  4) My own installer ISO(s), with or without Debian
  5) None: I keep my installer on a separate USB stick
```

It shows the sizes and about how large the image becomes, offers an Ubuntu Desktop ISO it finds in
`~/Downloads` (Perch never downloads Ubuntu: give it the path of your copy), and asks again when a path is not
an ISO. With any of those four options, or when the input is not a terminal (scripts, tests), nothing is asked
and the build is as it was. With **5** the image carries Perch alone (`--no-iso`): write your installer's ISO
to **another USB stick** and plug it in next to Perch's; it appears in Perch's menu, as in step 6. Write `out/perch-0.2.0-arm64.img` (about 900 MB)
to the stick with GNOME Disks ("Restore Disk Image"), balenaEtcher, or:

```bash
sudo dd if=out/perch-0.2.0-arm64.img of=/dev/sdX bs=4M conv=fsync status=progress
```

`/dev/sdX` is the USB stick, not your PC's disk; check with `lsblk` first. Everything on it is erased.

**A small rescue and update stick:** `bin/perch build --lite` makes `out/perch-0.2.0-arm64-lite.img`,
about 50 MiB, for a stick of 60 MB or more. It starts, installs, updates and repairs Perch like the full
image, but carries no Debian installer: installing a Linux then needs an installer ISO on another stick.
The internal drive gets the same partition sizes as from the full image, so either kind of stick can
update it later.

**More installers on the stick:** `--additional-iso PATH` adds any installer ISO you choose beside the Debian
one. The path may be relative.

```bash
bin/perch build --additional-iso ./otherlinux-42-arm64.iso
```

This makes `out/perch-0.2.0-arm64-otherlinux.img` (the name is the ISO file name's first part): the Debian
installer as before (partition `DEBIAN-ISO`) and your ISO after it (partition `PERCH-ISO`). Repeat the option
for more (`PERCH-ISO-2`, and so on). The menu lists each under **Built in**, named after the ISO itself
(its `.disk/info`, else its volume label). The stick needs room for all of them. `--iso PATH` instead
*replaces* the Debian installer. Perch lists an ISO's installer only if it finds a `boot/grub/grub.cfg` or a
kernel in it, and whether that installer then starts and finds its media depends on the ISO: Debian's and
Ubuntu's have been tried. Perch helps only the bundled Debian installer find its media on an internal disk, so
a second Debian ISO added this way is for use from the stick.

### 4. Boot Perch

Plug the stick into the Chromebook, power on, and press **Ctrl+U** at the "OS verification is off"
screen. (Ctrl+U, never Space.) The Perch menu appears:

![Perch's menu started from USB: Install Perch to this Chromebook, the built-in Debian installer, More](designdocs/screenshots/v0-usb-menu.png)

Choose with the arrow keys or a USB mouse, and press Enter. (The built-in touchpad and touchscreen do not work in
Perch's menu in 0.2.0; they work in the Linux you start.) **More >** (or the right arrow) opens
an item's other choices. **More...** holds rescue, settings, information, reboot and power off.

### 5. Install Perch to the internal disk

Choose **Install Perch to this Chromebook**. Perch shows the disk and what is on it, and asks you to type
`ERASE` and then `yes`. **This erases the whole internal disk, ChromeOS included.** It needs a disk of at
least 2.3 GiB (1 GiB of that is kept spare). No installer is copied to the disk: installers stay on the USB stick, or
on another stick you plug in.

![The warning: the disk, its partitions, the new layout, and the request to type ERASE](designdocs/screenshots/v0-install-warning.png)

Perch writes two kernel partitions (one for later updates), its data partition and a **1 GiB swap partition**
named `PERCH-SWAP` (plain Linux swap, made by Perch), checks every copy, and leaves the rest of the disk free
for your Linux. Ubuntu's live session and installed Ubuntu use `PERCH-SWAP` as swap beside Ubuntu's own swap
file; another system can use it too (it is an ordinary swap partition), for example with a line
`PARTLABEL=PERCH-SWAP none swap sw,nofail 0 0` in its `/etc/fstab`. Debian's installer (13.8.0) leaves an existing
swap partition alone: it neither formats nor uses it (its partitioner has automatic use of existing swap switched
off), so add that line to the installed Debian's `/etc/fstab` yourself (untested with Debian).

![Progress, checks and the request to remove the stick](designdocs/screenshots/v0-install-done.png)

Remove the stick, press Enter, and at the "OS verification is off" screen press **Ctrl+D**. Perch now starts
from the internal disk. To install a Linux from the stick's installer, plug the stick in again before you start;
without it and before any Linux is installed, the menu has only More...:

![Perch's menu started from the internal disk](designdocs/screenshots/v0-internal-menu.png)

**Updating Perch later:** boot a stick with a newer Perch (from 0.2.0 also a rebuilt one of the same
version); the menu offers "Update Perch on this Chromebook". It erases nothing: the new Perch goes to the
second kernel partition, is tried once, and the old one starts again if it fails. Update and Repair never add
or remove a partition.

**Reinstalling:** with Perch already on the disk, the stick offers **Update Perch** and, under More (and on
the text menu as `e`), **Erase and reinstall Perch**, which asks for `ERASE` and `yes` like a first install and
writes the layout above. That is how a disk from an older Perch (0.2.0 builds before this layout put a copy of
an installer in partition 4, `DEBIAN-ISO` or `PERCH-ISO`) gets the swap partition. Such disks keep working as
they are: Perch lists and starts them, and an update changes no partition.

### 6. Install your Linux

* **Debian 13:** with Perch's stick plugged in, choose **Install Debian 13**. It is Debian's own network installer, so **the
  bundled Debian installer needs a network connection; on Chromebooks where its Wi-Fi does not work, use a
  full installer ISO on a USB stick.** On the HP 11a the Wi-Fi works; when the installer asks for missing
  firmware files `ath10k/cal-sdio-…` and `pre-cal-sdio-…`, answer **No** (they are optional). At partitioning choose **Guided - use the largest continuous free
  space**, never the entire disk, and leave the partitions named `PERCH...` (and, on a disk from an older Perch, `DEBIAN-ISO`) alone. If the
  installer says it cannot install a boot loader, continue: that is expected, Perch is the boot loader.
* **Another distro:** write its installer ISO to a second USB stick, plug it in, and choose it in the Perch
  menu ("Install Ubuntu 26.04 (USB stick)"). Install to the free space, as on any PC.
* **Ubuntu 26.04 to the internal disk:** Ubuntu's installer, started without UEFI, cannot choose the
  internal disk by itself. Perch prepares it: the disk needs **12 GiB of unpartitioned space** after Perch's
  own partitions. Choose the Ubuntu installer in the Perch menu (the entry that says Install Ubuntu); Perch asks
  whether to install into the free space of the internal disk. Type **yes**. **Leave Wi-Fi off during the install** and
  update afterwards: that is the way it was tested on the HP 11a. The installer then asks its
  usual questions (language, keyboard, network, name and password, time zone), shows a summary and installs.
  Perch's own partitions are kept. The installed Ubuntu appears in Perch's menu and starts from there (Perch
  starts its kernel and initramfs; no boot loader is installed). Pressing Enter at the question starts the
  installer as before, and the letter **p** (see above) skips the question. Perch also starts any Ubuntu with
  `nopersistent`: otherwise Ubuntu's startup turns all the free space of the disk into a partition named
  "writable". Perch also gives Ubuntu's live session compressed swap in memory (zram, as big as the memory):
  on a 4 GB Chromebook the installer, its desktop and the updates it downloads do not fit otherwise. The
  installed system's initramfs is built with the MediaTek PMIC regulator drivers and the ARM Chromebooks' display
  drivers, from the moment the system is
  copied to the disk (so an install that stops during the updates still starts). **Tested on the
  HP 11a on 2026-12-20:** Ubuntu 26.04.1 Desktop, from an image built with `--additional-iso`, installed to the
  internal disk and started from it to the desktop. Not yet tried on a Chromebook: the ISO on a second stick, an
  install with Wi-Fi on, and a kernel update of the installed Ubuntu. Ubuntu Server's installer is not supported.

![Debian 13 with Xfce on an HP Chromebook 11a, installed with Perch's built-in installer and started by Perch](designdocs/screenshots/hw-11a-debian-xfce.jpg)

*Debian 13 with Xfce on the HP Chromebook 11a (photo of the real screen), installed with Perch's built-in
installer and started by Perch, Wi-Fi working.*

**Xfce and other X11 desktops on MediaTek Chromebooks (kukui):** Ubuntu's own desktop (GNOME, on Wayland) needs
nothing extra. Desktops that run on X11, such as Xfce on Debian or `xubuntu-desktop` on Ubuntu, may show no
picture: the screen and the graphics chip are two devices, and X can pick the wrong one ("Cannot run in
framebuffer mode. Please specify busIDs" in X's log). Tell X which one drives the screen:

1. Press **Ctrl+Alt+F3** and log in on the text screen.
2. Find the card whose line ends in `mediatek-drm`: `ls -l /sys/class/drm/card?/device/driver`
3. `sudo mkdir -p /etc/X11/xorg.conf.d`, then as root create `/etc/X11/xorg.conf.d/10-mediatek.conf` with that
   card's number (on the HP 11a it was `card1` with Ubuntu 26.04 and `card0` with Debian 13):

```
Section "Device"
    Identifier "MediaTek display"
    Driver "modesetting"
    Option "kmsdev" "/dev/dri/card1"
EndSection
```

4. Restart the login screen: `sudo systemctl restart display-manager`. It may also be on Ctrl+Alt+F1.

Tested on the HP 11a with Debian 13 (Xfce) and with Ubuntu 26.04 plus `xubuntu-desktop`.

> **If Perch stops starting from the internal disk after an install**, start from the Perch USB stick and
> choose **Repair Perch on this Chromebook**. It marks Perch's two kernel partitions again and erases
> nothing. (Do not use "Reinstall Perch" for this: it erases the disk.)
>
> What can cause it: Debian's guided partitioning turns those two partitions into ordinary Linux
> partitions. Perch prevents that in Debian installers it starts, the built-in one and Debian 13 ISOs on
> your own stick. Ubuntu 26.04 Desktop, installed the way Perch offers, leaves them as they are. Other
> installers are unknown.

![The Ubuntu 26.04.1 desktop installer, started by Perch in the QEMU test machine](designdocs/screenshots/qemu-ubuntu-installer.png)

*The Ubuntu 26.04.1 desktop installer, started by Perch in the QEMU test machine.*

### 7. Use it

After the install, the menu lists your system by name; its other kernels and recovery entries are under
**More >**. Once a system is installed, Perch starts the last one you used after 5 seconds, counting down
in large figures; any key or touch stops the countdown (Enter starts the highlighted entry at once). In the
text menu, Esc and then Enter stop it. **More... → Settings** chooses the default system and the countdown (or
turns it off).

### Undo: back to ChromeOS

Make a ChromeOS recovery USB with Google's Chromebook Recovery Utility on another computer and boot
it (Esc + Refresh + Power). This restores ChromeOS and removes Perch.

## Credits

Perch stands on other people's work: [hexdump0815's kernel](https://github.com/hexdump0815/linux-mainline-mediatek-mt81xx-kernel)
ran 0.1.x on the HP 11a, mainline [Linux](https://kernel.org) is what Perch's own kernel is built from,
[LVGL](https://lvgl.io) draws the menu, kexec-tools starts your system, and
BusyBox, ChromiumOS vboot and Debian supply the rest. See [CREDITS.md](CREDITS.md) for the full list
and what each one does.

## License

Apache-2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE). The repository holds source only. Images
made by `perch build` also contain software downloaded at build time under its own licenses: GPL-2.0 Linux
(built from kernel.org's source with the patches in `kernel/patches/`, which are GPL-2.0 too; or, with
`--kernel chromebook`, hexdump0815's build), BusyBox and kexec-tools from Debian packages, and the
unmodified Debian 13 network installer ISO.
