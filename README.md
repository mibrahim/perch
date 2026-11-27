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

**Status: in development.** First device: HP Chromebook 11a (MT8183). See [docs/PLAN.md](docs/PLAN.md).
Phase 0 (text menu, feasibility test on real hardware): [docs/PHASE0.md](docs/PHASE0.md);
`bin/perch build` makes `out/perch-kukui-chromebook.img`, `bin/perch test` boots it in QEMU.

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

> Screenshots below are added as each step is built; until then the steps describe the plan.

### What you need

* An ARM Chromebook (see [docs/PLAN.md](docs/PLAN.md) for the models being tested).
* A USB stick (any size, 1 GB is plenty) for Perch, and another one for the installer of your Linux
  (or one stick, used twice).
* Your files backed up: turning on developer mode erases the Chromebook's local data.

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

Get `perch-<version>.img` (build it with `perch build`, or download a release) and write it with
GNOME Disks ("Restore Disk Image"), balenaEtcher, or:

```
sudo dd if=perch-<version>.img of=/dev/sdX bs=4M conv=fsync status=progress
```

`/dev/sdX` is the USB stick, not your PC's disk; check with `lsblk` first.

### 4. Boot Perch

Plug the stick into the Chromebook, power on, and press **Ctrl+U** at the "OS verification is off"
screen. The Perch menu appears.

![Perch's phase 0 text menu in the QEMU test machine, listing the Ubuntu installer](docs/screenshots/qemu-perch-menu-ubuntu-iso.png)

*The current text menu, photographed in the QEMU test machine (not on a Chromebook). The graphical menu
comes later.*

(Remember: Ctrl+U, never Space, at that screen.)

### 5. Install Perch to the internal disk

In the menu, choose **Install Perch to this Chromebook**. Perch shows the internal disk and every
partition that will be deleted (ChromeOS included). Type `ERASE` and confirm. Perch copies itself,
checks the copy, and asks you to remove the stick and restart.

*(screenshots: disk warning, confirmation, progress, done)*

From now on the Chromebook boots Perch from its internal disk; the Perch USB stick is no longer needed.

### 6. Install your Linux

Write your distro's normal installer (ISO) to a USB stick, plug it in, and pick it in the Perch menu
("Install Ubuntu", "Install Debian", ...). Install to the free space on the internal disk, as on any PC.

![The Ubuntu 26.04.1 desktop installer, started by Perch in the QEMU test machine](docs/screenshots/qemu-ubuntu-installer.png)

*The Ubuntu 26.04.1 desktop installer, started from the Perch menu in the QEMU test machine (not on a
Chromebook). Installing to the disk from there is not tested yet.*

### 7. Use it

After the install, the menu lists your system (with its own boot menu entries, e.g. older kernels).
Pick a default and a timeout in **Settings**; from then on the Chromebook starts straight into your
Linux after a short countdown.

*(screenshot: menu with the installed system, Settings)*

### Undo: back to ChromeOS

Make a ChromeOS recovery USB with Google's Chromebook Recovery Utility on another computer and boot
it (Esc + Refresh + Power). This restores ChromeOS and removes Perch.

## License

Apache-2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE). The repository holds source only. Images
made by `perch build` also contain GPL-2.0 software (Linux, BusyBox, kexec-tools) downloaded from
Debian at build time, under its own license.
