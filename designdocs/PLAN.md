# Perch: ARM Chromebook Linux Loader (plan)

Status: the plan the project started from (2026-11-26), with later sections added as it was built. What works
today is in the [README](../README.md). License of this project: Apache-2.0.

## 1. What Perch is

ARM Chromebooks in developer mode boot only one thing: a signed **kernel partition** (a "kpart":
kernel + initramfs + device trees, packed with `vbutil_kernel`), from internal storage, SD or USB.
The firmware (depthcharge) cannot read Linux filesystems, run GRUB or show a menu, and replacing it
means flashing firmware, which most users should not do.

**Perch is a tiny Linux that lives in that kernel partition.** It boots in a few seconds, shows a
graphical menu over the Perch wallpaper, scans eMMC, SD and USB for installed systems and installers,
and hands off to the chosen one with `kexec` (load the next kernel and jump to it, no reboot).

* **Boot an installed system** from any partition on any disk.
* **Install** any distro from its normal USB installer (tested first: Debian stable, Ubuntu desktop).
* **Upgrades just work.** The installed system keeps its kernel in its own `/boot`; Perch starts
  whatever kernel is newest there, so `apt upgrade` needs no kernel-partition repacking.
* **Stock firmware, no flashing.** Developer mode only.

Target: **all ARM Chromebooks**, starting with the HP Chromebook 11a (MT8183, kukui/kappa). Not
x86 Chromebooks (they have UEFI firmware options already).

Non-goals: replacing the firmware, secure boot with Google keys, running in normal (verified) mode.

## 2. Facts checked (2026-11-26)

| Question | Answer | How checked |
|---|---|---|
| Does Debian 13 ship device trees for ARM Chromebooks? | Yes: kukui (`mt8183-kukui-jacuzzi-kappa.dtb`, the 11a), elm (MT8173), corsola (MT8186), asurada (MT8192), cherry (MT8195), trogdor (SC7180), gru (RK3399) | Debian trixie `Contents-arm64` |
| Does Debian 13's arm64 kernel (6.12.107) have the drivers? | Yes, mostly as modules: `ARCH_MEDIATEK/ROCKCHIP/QCOM`, `DRM_MEDIATEK`, `DRM_PANEL_EDP`, `MMC_MTK`, `CROS_EC(_SPI)`, `KEYBOARD_CROS_EC`, `USB_XHCI_MTK`, `MTK_IOMMU`, `DRM_PANFROST`, `MT7921S` | `/boot/config-*` from `linux-image-6.12.107+deb13-arm64-unsigned` |
| Can Debian's kernel do kexec? | `KEXEC=y`, `KEXEC_FILE` not set: kexec works with kexec-tools' classic `kexec_load` | same config |
| Does a Chromebook-tuned kernel (hexdump0815, 6.18.34) do kexec? | `KEXEC=y`, `KEXEC_FILE=y`, MT8183 display/eMMC/USB/keyboard built in; one kernel covers 5 MediaTek families (55 device trees) | its `config-*` |
| Kernel image size limit | not the partition size (Perch sizes its own partitions) but the firmware's load limit, per family: **512 MiB** kukui, corsola, asurada, cherry, geralt, trogdor, herobrine; **32 MiB** oak/elm, gru; **16 MiB** veyron, nyan; **8 MiB** snow, peach. Phase 0 kpart: 23.1 MB, so the arm64 image fits every family; the armhf image must stay under 8 MiB for snow/peach | `depthcharge-tools` `boards.ini` (`image-max-size`) |
| Does display/Wi-Fi/GPU work after kexec on MT8183? | **unknown** | phase 0, real 11a only |

Consequence: **Perch can be built entirely from Debian stable packages** (kernel, modules, busybox,
kexec-tools), with security updates from Debian, and one kernel for every arm64 Chromebook family.
The Chromebook-tuned kernel stays as plan B if Debian's misses something on a device.

## 3. Options considered

| | A. Perch (Linux + kexec) | B. U-Boot in the kpart (adds UEFI) | C. No loader: installer + `depthcharge-tools` |
|---|---|---|---|
| Menu, boot USB or internal | yes | yes | no |
| Normal distro upgrades | yes (kernel in `/boot`) | yes | yes (`depthcharge-tools` repacks the kpart on every kernel upgrade; in Debian 13, v0.6.2) |
| Works on the 11a today | needs phase 0 (kexec handover) | no: kukui has no upstream U-Boot port | yes |
| Work | moderate, mostly ours | per-board U-Boot porting incl. display | small |

**Choice: A.** C is the fallback and also useful inside A (installed systems that want to boot
without Perch). B is out until U-Boot supports these boards.

### 3.1 Prior art (checked 2026-11-26)

* **Submarine** (Fyra Labs, GPL-3.0, beta, v0.5.1 Oct 2026): same core idea, a minimal Linux in a 16 MB
  kernel partition that kexecs a full distro; arm64 + x86_64; own kernel build + u-root (Go); used by
  Ultramarine Linux. Perch copies none of its code (license) and differs in: Apache-2.0, Debian-only
  build, graphical laptop menu, self-install, Wi-Fi network installs, 32-bit Chromebooks, user-facing docs
  with screenshots.
* **petitboot** (GPL-2.0): the original kexec loader (IBM POWER); text UI; source of ideas for `grub.cfg`
  handling, no code reused.
* **depthcharge-tools**: per-distro kernel repacking, no menu; Perch's fallback (option C).

## 4. How it boots

```
power on (dev mode) -> depthcharge -> Perch kpart (KERN partition on USB/SD/eMMC)
  -> Perch kernel + initramfs: load modules for this board (from the depthcharge-chosen DTB)
  -> show wallpaper + menu (graphical; text fallback on the console)
  -> scan disks: eMMC, SD, USB; read /boot of every Linux partition
  -> user picks (or timeout -> last choice)
  -> kexec: target kernel + initrd + DTB + command line  ->  installed Linux / installer
```

* **Each installed Linux keeps its own GRUB.** Distros install GRUB as usual, into their own partitions
  (`/boot/grub` and, for arm64, their own small EFI system partition). Perch never touches it and never
  needs its own config for them: it reads that system's `grub.cfg`, which the distro regenerates on every
  kernel upgrade (`update-grub`), and follows it: its menu entries, its default (`GRUB_DEFAULT`, and
  `saved_entry` in `grubenv`), its kernel command line and its `devicetree` line. There is no UEFI on
  these Chromebooks, so the GRUB binary itself never runs; Perch is the part that executes the config.
  This is the petitboot approach, used on IBM POWER servers for years.
  * Installers expect to write UEFI boot variables, which do not exist here. The Debian install handoff
    preseeds `grub-installer/force-efi-extra-removable true` and no NVRAM update so `grub-install`
    succeeds; other distros need the same, documented per distro.
  * Perch shows a system's entries grouped under it ("Debian 13 on eMMC p3" -> its GRUB entries,
    including "Advanced options" and older kernels).
* **Boot entries found** (in this order): the system's `grub.cfg` (the common subset `update-grub` and
  other distros' generators write: `menuentry`/`submenu`, `linux`, `initrd`, `devicetree`, `search
  --fs-uuid`, `set root`, `set default`, `load_env`; no arbitrary scripting), Boot Loader Spec files
  (`/loader/entries/*.conf`), `extlinux.conf`, and last plain `/boot/vmlinuz-*` + `/boot/initrd.img-*`
  (newest first) for systems with no bootloader config at all.
* **Device tree:** the target's own `/boot/dtb-*` or `/usr/lib/linux-image-*/<vendor>/<board>.dtb`
  matching the board's `compatible`; fallback: the DTB depthcharge chose (`/sys/firmware/fdt`).
* **Command line:** from the entry; if none, `root=PARTUUID=<partition> rw rootwait` plus `console=`.
* **Remember last choice** in a small state file on the Perch disk (FAT or ext4 partition next to
  the kpart), never on the target systems.
* **Install Debian stable:** Perch finds a Debian arm64 netinst/DVD ISO or the plain installer files
  on a USB stick (`install.a64/vmlinuz`, `initrd.gz`) and kexecs the Debian installer with the board's
  DTB. Disk layout on Chromebooks is special (the internal disk has a ChromeOS GPT and the Perch kpart
  must survive), so Perch prepares the partitions first and hands d-i a preseed that installs into
  the prepared root partition. Exact flow: phase 4 design.

## 5. The GUIs

### 5.1 On the Chromebook (boot menu)

* **Wallpaper:** `graphics/16_9.png` (the 16:9 artwork), scaled and cropped at build time to the
  board's panel (11a: 1366x768), so the initramfs carries a small image, not the full-size PNG.
  `graphics/square.png` is the full-size logo source; `graphics/logo-512.webp` (README) and `logo-256.webp` (small icon, e.g. the repo avatar) are small copies of it. `graphics/perch.svg` is the eagle alone as a vector (transparent background):
  for web docs and favicons, and rasterized by `perch build` for the boot menu's header (LVGL does not
  render SVG cheaply, so no SVG code goes into the image). `graphics/lowres.png` (512x369, 36-colour palette with transparency, 16 KB) is the
  low-memory logo: centered on black at its own size; used by the armhf image (8 MiB limit on snow/peach)
  and whenever the full wallpaper does not fit. Built in as LVGL 8-bit indexed data with alpha (189 KB raw,
  ~13 KB compressed), no PNG decoder in the image. `graphics/bw-square-1bit-small.png` (512x375, 1-bit, ~4 KB compressed) is the fallback for a
  monochrome or text-only screen.
* **Menu:** big, readable entries over the wallpaper: one per bootable system ("Debian 13 on internal
  eMMC, partition 3", kernel version), plus "Install Debian from USB", "Rescue shell", "Power off".
  Countdown to the default. Keyboard (arrows, Enter, Esc) and touchpad; touch screen where present.
* **Graphics stack: no X, no Wayland, no Xvfb, no desktop.** One static program draws straight to the
  screen through the kernel's framebuffer (DRM/KMS, or `/dev/fb0`, which Debian's kernel provides) and
  reads keyboard, touchpad and touch screen from `/dev/input` (evdev). Xvfb would not help: it renders
  into memory, not onto the panel, and pulls in an X server (4.6 MB in Debian).
* **Toolkit: LVGL** (MIT license, C), the standard small GUI library for exactly this (embedded screens
  without a window system): buttons, lists, a mouse pointer, keyboard focus, PNG/JPEG, anti-aliased
  fonts. The whole menu is one statically linked binary of a few hundred KB. Debian has no LVGL package,
  so Perch vendors the LVGL source (MIT, compatible with Apache-2.0) and builds it. Proof that it works
  in an initramfs: Debian's `unl0kr` (disk unlock screen at boot, 624 KB installed) is built on LVGL;
  Perch only learns from it, it copies nothing (unl0kr is GPL-3).
* **Input:** keyboard (arrows, Enter, Esc, number keys), touchpad/mouse with a visible pointer, touch.
  Plain look, like the setup screens of Linux-based firmware (petitboot on POWER servers, Heads'
  `fbwhiptail`, LinuxBoot menus): a framed list of boot entries over the wallpaper, a status line, a
  key-help bar at the bottom (Enter boot, E edit command line, Tab details, Esc back), large text, no
  animations. Mouse and touch work on the same list.
* **Fallback:** if no display driver comes up, the same menu runs as text on the console.
* **Size budget (estimate, to measure in phase 0):** menu binary ~0.5 MB, wallpaper pre-scaled to the
  panel as JPEG ~0.2 MB, busybox 2 MB, kexec-tools 0.3 MB. The kernel and its modules are by far the
  largest part (several MB compressed); the graphics are a small fraction.
* Shows what it is doing ("Starting Debian 13 ...", errors with a "back" button), never a frozen screen.

### 5.2 Build once, configure on the device

**Goal: one Perch image for all ARM Chromebooks**, made by `perch build` and written to a USB stick.
**The repository holds only source** (Apache-2.0): scripts, the menu program, configs, graphics. Built
images, kernel partitions, initramfs files and downloaded `.deb`s are never committed (`.gitignore`).
Whether prebuilt images are also offered as release downloads is an open question (section 11).

* **Why one image works:** depthcharge picks the device tree that matches the board from the FIT image
  (by its `compatible`), Debian's kernel covers MediaTek, Rockchip and Qualcomm, and Perch loads the
  modules for the board it finds itself on. The wallpaper is scaled at run time to whatever panel the
  board has.
* **If it does not fit** the kernel-partition size (to measure in phase 0): one image per SoC vendor
  (MediaTek / Rockchip / Qualcomm), still built once.
* **Settings live on the device, not in the build:** default system, timeout, last-choice vs fixed
  default, hide entries, text vs graphical menu, wallpaper on/off. Changed from a **Settings** screen in
  the boot menu, saved in Perch's small state partition. Nothing to rebuild.
* **Recovery:** hold Esc at power-on to skip the default and always show the menu.

**Split layout (built in v0).** The kernel partition holds the kernel, the board's device trees and a small
initramfs, tuned to what depthcharge accepts (kukui: unpacked kernel under ~32 MiB, see PHASE0.md); the
initramfs can run the text menu alone. Perch's own FAT32 partition `PERCH` holds the tools as a read-only
bundle `perch/tools-<version>.sqfs` (menu script, graphical menu, kexec, device trees, graphics), its
manifest of SHA256 sums, `current`, `settings.txt` and the logs. The initramfs runs the bundle whose version
is its own, else the one `current` names, after checking the sums; each kernel slot therefore keeps its own
tools.

| Drive | 1 | 2 | 3 | 4 | then |
|---|---|---|---|---|---|
| USB | `PERCH-KERN` | `PERCH` | `DEBIAN-ISO` (netinst) | `PERCH-ISO`, `PERCH-ISO-2`, ... (`--additional-iso`) | |
| Internal disk | `PERCH-KERN-A` | `PERCH-KERN-B` (update slot, try once) | `PERCH` | `PERCH-SWAP` (1 GiB Linux swap) | free for the user's Linux |

No installer is copied to the internal disk: installers stay on the USB stick (or on another stick, which
appears in the menu). The fourth partition is `PERCH-SWAP`, a plain 1 GiB swap partition (Linux swap type GUID
0657FD6D-A4AB-43C4-84E5-0933C84B4F4F, a swap signature written by the install) for the systems that run from the
disk, because the eMMC of a small Chromebook is short of memory; the rest of the disk stays unpartitioned.
Disks installed by earlier 0.2.0 builds have `DEBIAN-ISO` or `PERCH-ISO` there instead: they are listed, started
and updated as before (the update changes no partition); "Erase and reinstall Perch" gives them the new layout.
The Debian installer's media search is helped for `DEBIAN-ISO` only.

**Two images: `perch-arm64.img` and `perch-armhf.img`.** 64-bit and 32-bit ARM Chromebooks need different
kernels and a different kernel-partition format, so one image cannot cover both.

| Image | Kernel (Debian) | Families |
|---|---|---|
| `perch-arm64` | arm64; stable 6.12 or **trixie-backports** (7.3 on 2026-11-26) | kukui (HP 11a), oak/elm, gru, trogdor, herobrine, corsola, asurada, cherry; geralt only with the backports kernel (its device trees are in 7.3, not 6.12); rauru not yet in Debian |
| `perch-armhf` | armhf `armmp-lpae` (all four chips are Cortex-A15/A17 with LPAE) | snow, peach (Exynos), nyan (Tegra K1), veyron (RK3288) |

* `perch build --arch arm64|armhf`; same menu code, compiled for each.
* Kernel choice for arm64 (phase 0 decides): Debian stable's kernel is the most conservative; the
  backports kernel adds newer Chromebooks (geralt) and better support for corsola/asurada/cherry.
  Perch's kernel never reaches the user's system, so a newer one here has no upgrade cost for users.
* armhf is lower priority (2012-2015 machines); `kexec` support in Debian's `armmp-lpae` config and the
  32-bit kpart layout are checked when that image is started.

### 5.3 On the PC: scripts only, no app

* **Users:** run `perch build` (or download a prebuilt image, if releases offer one) and write it to a
  USB stick with a tool they already have (`dd`, GNOME Disks "Restore Disk Image", balenaEtcher,
  Raspberry Pi Imager "custom image"), or `perch write <device>`. A Perch app would only repeat that.
* **Developers / CI:** `perch build` assembles the image from Debian packages and `perch test` boots it
  in the fake laptop. These are scripts; build-time choices (kernel source, debug console) are their
  options.

### 5.4 Installing Perch to the internal disk (from Perch itself)

A user with only a Chromebook and a downloaded image has no `dd` for the internal drive, so **Perch
installs itself**: menu entry **"Install Perch to this Chromebook"**, running from the USB stick.

* **Targets:** the internal eMMC, NVMe or SATA disk (whatever depthcharge boots from). Never the disk
  Perch is running from; removable disks are not offered.
* **Two modes:**
  1. **Erase the whole internal disk** (most users): new ChromeOS-style GPT with two Perch kernel
     partitions (A and B, for safe Perch updates), the Perch state partition, and the rest left free
     for the Linux the user installs next. ChromeOS and all data on that disk are deleted.
  2. **Keep the existing partitions:** only offered when a spare kernel partition big enough for Perch
     already exists (for example a disk that already holds a Linux installed by another tool). Writes
     Perch there, deletes nothing. On a ChromeOS layout the spare kernel partition is too small, so
     keeping ChromeOS (dual boot) is not offered in the first version.
* **Warnings, before anything is written:**
  * a screen listing the disk (model, size) and **every partition that will be deleted** with its label,
    size and the system found on it ("ChromeOS", "Debian 13", "unknown");
  * the user types `ERASE` (mode 1) and confirms a second time; Esc cancels at every step;
  * a plain-language note: ChromeOS will be gone; getting it back needs a ChromeOS recovery USB made with
    Google's Chromebook Recovery Utility on another computer; **never press Space at the white
    "OS verification is off" screen** (that turns developer mode off, the firmware then refuses Perch and
    the laptop needs that recovery USB).
* **Safe write:** write both kernel partitions, read them back and compare SHA256, then set both
  successful: A at priority 2, B at priority 1. They hold the kernel that this firmware has just started from
  the stick, and the firmware never switches off a successful partition; B is there if A cannot be read.
  USB still works with Ctrl+U.
* **Perch updates:** the new version goes to the slot that is not in use as "try once" (priority 2,
  `tries=1`, `successful=0`) and the slot in use stays successful at priority 1. The firmware spends the
  try **and sets priority 0** before the new kernel runs (vboot `GptUpdateKernelEntry`), so the new Perch,
  once its menu is up, sets itself priority 2 successful and the other slot priority 1: fixed values, never
  copied from the disk; a slot that is not successful is never given that bit by the other one. A new Perch
  that does not get that far stays at 0, the old one starts again, and because `perch/current` changes only
  when the new Perch reaches its menu, a stick offers the update again. Since 0.2.0 a stick also updates an
  installed Perch of its own version when it is another build (a version keeps its number while it is being
  tested): the bundle is `tools-<version>.b<build ID>`, so the one in use stays beside the new one. From 0.2.0, on a Chromebook, reaching
  the menu is not enough: a Perch that is not yet marked also needs a display (not just the firmware's
  framebuffer) and the EC's keyboard or buttons, waiting up to 20 s for them; without them it leaves its
  flags alone, says so, and the next start uses the old one. A display that is detected but stays dark
  cannot be noticed.
* **Tools this adds to the image:** `cgpt` (Debian `cgpt`), `sgdisk`/`sfdisk`, `mkfs.vfat`/`mkfs.ext4`:
  about 2–3 MB.
* **Testing:** the fake laptop gets a second virtio disk playing the internal drive: install from the
  "USB" disk, power off, remove it, boot again from the "internal" disk alone.

### 5.5 Perch is not in the upgrade path

The installed Linux runs **its own kernel** from its own `/boot`, picked through its own `grub.cfg`. Perch's
kernel only lives for the few seconds of the menu, then `kexec` replaces it completely. So the user upgrades
their Linux like any normal installation (`apt upgrade`, new kernels, distro release upgrades) and Perch
needs no change for that.

Perch itself needs an update only in rare cases, like firmware:
* **new devices** (a Chromebook family the current Perch has no drivers or device tree for);
* **reading `/boot`:** if a distro starts creating filesystems with features Perch's older kernel cannot
  mount, or a new boot-config format, Perch cannot see that system until it is updated;
* **new kernel image formats** for kexec (for example the compressed EFI "zboot" `vmlinuz` that Ubuntu's
  arm64 kernels use; kexec-tools handles it since 2.0.26, so Perch must keep a current kexec-tools);
* **security:** Perch runs no network services and lives seconds, so its exposure is small, but a bug in
  how it parses disks is still a reason to update.

Updates are optional and safe: the new Perch goes into the other kernel partition as "try once" (5.4), and a
"Perch version" line in the menu shows what is installed.

### 5.6 User guide with screenshots

In **README.md** (so users do not have to look for it), written once the self-install works (phase 1) and refreshed each release, with
screenshots from the fake laptop (QMP screendumps, so they always match the current version):
1. developer mode and `crossystem dev_boot_usb=1` (photos/illustrations of the Chromebook screens, since
   the firmware screens cannot be captured in QEMU);
2. writing the image to a USB stick (dd, GNOME Disks, balenaEtcher);
3. Ctrl+U, the Perch menu;
4. "Install Perch to this Chromebook": the disk and partition warning screens, `ERASE`, progress, done;
5. first boot from the internal disk;
6. installing a distro from a USB installer (Debian stable, Ubuntu desktop) from the Perch menu;
7. the installed system appearing in the menu, and the default/timeout Settings screen;
8. undo: getting ChromeOS back with a recovery USB.
`perch test --screenshots` regenerates all QEMU screenshots in one run.

### 5.7 Network install: "Install from the internet"

A menu entry that boots a distro's **network installer** straight from the internet, so no installer USB
stick is needed. Perch downloads the distro's small netboot kernel + initrd, checks it against the distro's
**signed** checksums, and hands off with kexec; the installer then fetches the rest itself.

**Offered distros (all publish arm64 netboot images, checked 2026-11-26):**

| Menu entry | Source |
|---|---|
| Debian 13 stable | `deb.debian.org/debian/dists/stable/main/installer-arm64/current/images/netboot/` |
| Debian testing (rolling) | `.../dists/testing/main/installer-arm64/current/...`; when that snapshot is broken (testing's installer can lag behind testing's kernel), fall back to the daily build `d-i.debian.org/daily-images/arm64/daily/netboot/` |
| Kali (rolling) | `http.kali.org/kali/dists/kali-rolling/main/installer-arm64/...` (Debian installer format) |
| Fedora (current release) | `dl.fedoraproject.org/pub/fedora/linux/releases/<N>/Everything/aarch64/os/images/pxeboot/` |
| AlmaLinux / Rocky Linux (current) | `.../BaseOS/aarch64/os/images/pxeboot/` |
| openSUSE Tumbleweed | `download.opensuse.org/ports/aarch64/tumbleweed/repo/oss/boot/aarch64/` |
| Alpine (latest stable) | `dl-cdn.alpinelinux.org/alpine/latest-stable/releases/aarch64/netboot/` |

* **Catalog:** the list is a small signed file in the Perch repository (distro, version, URLs, checksum file,
  signing key), fetched at run time with a copy built in for offline use, so new releases need no new Perch.
  "Current release" entries (Fedora N, Alma/Rocky) are resolved from the catalog, not hard-coded.
* **Not offered (no arm64 network installer):** Ubuntu Desktop / Xubuntu (ISO only), Ubuntu Server's netboot
  (downloads the whole ISO into RAM, too big for 4 GB machines), Arch Linux ARM / Void / Gentoo (root
  filesystem archives). A later feature can cover ISO-only distros by downloading the ISO to free disk space
  and booting it from there.
* **Flow when the user picks "Install from the internet":**
  1. **Connect** (skipped when already online):
     * a plugged-in USB Ethernet adapter connects by itself (DHCP) and the screen moves on;
     * otherwise the **Wi-Fi screen**: nearby networks sorted by signal, with lock icon and strength;
       pick one, type the password (physical keyboard or on-screen keyboard, "show password" toggle),
       **Connect**; status line ("Connecting...", "Wrong password", "Connected, IP 192.168.1.23");
     * saved networks connect automatically next time (tick box "Remember this network", on by default;
       stored unencrypted on the Perch state partition, said on screen; "Forget network" in Settings);
     * **Other network...** for hidden SSIDs; **Rescan**; **Back**;
     * first version: WPA2/WPA3 Personal and open networks. Not supported at first: WPA-Enterprise (802.1X,
       e.g. eduroam), captive-portal hotspots (hotel/airport login pages), static IP and proxies; the
       screen says so instead of failing silently.
  2. **Pick a distro** from the catalog (Debian 13 stable, Debian testing, Kali, Fedora, Alma, Rocky,
     openSUSE Tumbleweed, Alpine), each with a one-line description and download size.
  3. **Download and check:** progress bar, speed, time left, Cancel; signature check; then hand off.
     The Wi-Fi connection does not carry over (the new kernel starts fresh): the distro installer asks for
     the network again, which the screen says before handing off.
* **Network software:** Wi-Fi driver + firmware for the board, `wpa_supplicant`, BusyBox `udhcpc` and
  `wget`, `gpgv` + distro keys. USB Ethernet drivers for common adapters (Realtek, ASIX, CDC).
* **Settings → Network:** saved networks (forget), Wi-Fi on/off, MAC address shown for networks that
  filter by MAC.
* **Size:** the network parts (~3–6 MB with Wi-Fi firmware for the board) ship as an add-on on the state
  partition, loaded only when this entry is opened, so the kernel partition and normal boot stay small.
* **Safety:** a download that fails its signature check is never booted; progress, speed, Cancel, clear errors.

## 6. Building (no root, no emulation)

Everything Perch needs is an arm64 Debian package, so the build is unpack-and-pack on the host:

1. Read Debian stable's package index, download the `.deb`s (kernel image, modules subset, busybox,
   kexec-tools, the menu program's libs), check SHA256 against the index.
2. Unpack in Python (ar + tar), pick the modules this board needs (from its DTB's compatible strings),
   write the initramfs as a `newc` cpio in Python, compress (zstd or xz).
3. Make the FIT image (kernel + initramfs + the board's DTBs) and sign it with `vbutil_kernel` using
   the developer keys (`vboot-kernel-utils`).
4. Make the USB image: ChromeOS-style GPT with the Perch kernel partition (priority/tries/successful
   set) and a small state partition. Disk images are plain files, so no root and no loop devices.

The menu program (C, LVGL) is cross-compiled with Debian's `gcc-aarch64-linux-gnu` or built in a
Debian arm64 container/VM; decide in phase 2.

## 7. Testing

* **Fake laptop (CI and `perch test`):** QEMU `virt` (arm64, `-cpu cortex-a53`), virtio GPU/disk/input,
  firmware = upstream U-Boot `qemu_arm64` with `CONFIG_BOOTMETH_CROS` (unmodified, built by Perch's
  own script) so the kpart is booted the way depthcharge would. Check: Perch menu appears, finds a test
  disk with a Debian install, kexecs it, the target reaches its login. Screenshots via QMP.
* **Unit tests:** boot-entry parsers against real `grub.cfg` files generated by Debian, Ubuntu and
  Fedora (and BLS, extlinux), DTB matching, cpio/FIT/GPT writers.
* **Real hardware:** the HP 11a first; a checklist per device (display, keyboard, touchpad, eMMC, SD,
  USB, Wi-Fi, audio after handover).

### Test tiers (from 0.1.7)

| Tier | When | What |
|---|---|---|
| **Unit** | every change | `python3 -m unittest discover -s test` (about 3 minutes) |
| **Core** | every minor release: each image handed to a user | the unit tests and the QEMU stages `usb`, `handover`, `install`, `internal`: `python3 -m perch.v0test --core` (after `bin/perch build`; `--image` for another one) |
| **Area** | with a minor release, for each area it changed | self-install, update, boot flags or partition table: `states` and `repair`; installer additions or handover to an installer: the Debian install concerned (`debian`, `debian-stick`, `debian-perch-stick`); the stick's installer partitions: `media` (the Debian installer reads its media); the install onto a small disk: `install`, `internal`, `states` with `--internal-mib 2306` (the least Perch accepts with the swap partition); the log capture (letter `g`): `capture` |
| **Full** | every major release | core, `repair`, `states` (with `--newer-image`), `debian`, `boot-debian`, `debian-stick`, `debian-perch-stick`, `capture`, and the 16 scenarios of `bin/perch test` |

The core tier includes a handover of its own (`handover`, from 0.2.0): Perch starts the Debian installer on
the image (its text mode, on the serial console) and the installer has to show its first question, "Select a
language", where the stage stops. Starting another system is Perch's whole job; a Perch that cannot must
fail here, not only in the full suite.

Several changes are gathered into one minor release rather than running QEMU for each. A stage is run with
`python3 -m perch.v0test --stage NAME --image IMG --work-dir DIR`; most need the disks that `install` and
`internal` leave in `DIR`. Every report names the stages that ran.

## 8. Phases

0. **Feasibility on the real 11a (do first; it can kill the design).** Hand-built minimal Perch on
   USB: Debian 13 kernel + MT8183 modules + busybox + kexec-tools, no GUI. On the 11a: developer mode,
   `crossystem dev_boot_usb=1`, Ctrl+U at the boot screen. Then: does Debian's kernel bring up display,
   keyboard and eMMC? Does `kexec` into the Linux already on the eMMC work, and do display, Wi-Fi and
   suspend still work after the handover? Measure kpart size and boot time. Same test with the
   Chromebook-tuned kernel if Debian's fails.
**Perch v0 (agreed 2026-11-27).** The next release, all of it testable in QEMU (`python3 -m perch.v0test`):

1. **Split layout and graphical menu.** Kernel partition: kernel, minimal device tree and a small initramfs
   that holds the text menu as a fallback. `PERCH` partition (FAT32): the tools bundle (squashfs: menu
   script, LVGL graphical menu, kexec, device trees, graphics) with a manifest of SHA256 sums, `current`,
   settings and logs. Perch finds it beside its own kernel partition by GPT name. Missing or damaged:
   the text menu, with the reason.
2. **Install Perch to this Chromebook** from the menu: lists the internal disk and what will be erased, asks
   for `ERASE`, writes `PERCH-KERN-A`, `PERCH-KERN-B`, `PERCH` and the chosen installer (if any), leaves the
   rest free,
   checks every copy by SHA256 and sets both kernel slots successful (A before B). With a newer stick:
   update in the other slot, "try once", without erasing anything.
3. **Boot from the internal disk** without the stick: menu, disk scan, boot what is found; the running
   slot marks itself successful.
4. **Install a Linux** from the built-in Debian 13 netinst (`DEBIAN-ISO`, pinned by version and SHA256) or
   from any installer on a USB stick, and boot the installed system through Perch. Perch appends small
   archives to a Debian installer's initramfs (files under `install.a64`): every one gets a partman script
   that keeps ChromeOS kernel partitions marked (guided partitioning otherwise takes the mark off, and the
   firmware no longer starts the disk); one started from `DEBIAN-ISO` also gets the media search that finds
   a partition of the internal disk. Never a preseed file there: d-i then runs on one console only, the
   serial port on a Chromebook. The paths are those of Debian 13's installer (merged `/usr`).
   Ubuntu 26.04.1's installer (curtin) takes `partition_type` from the probed disk for partitions it keeps,
   so by its code it leaves them as they are; not tried.
5. **Repair** (from a stick): a Perch found by its partition names and bundle, whose kernel partitions
   have another type or no flags the firmware would act on, is offered "Repair Perch on this Chromebook":
   type ChromeOS kernel; flags kept when one slot can be started, else the successful slot in front, and a
   slot that never was successful is only tried.

The menu (v0): one line per installed system and per installer, grouped by drive (internal, SD, USB),
then the built-in installer, then "More..."; everything else (other modes and kernels, rescue, settings,
information, test options, power) one level down. Once a system is installed it starts after 5 s unless a
key is pressed.

After v0:

5. **Network install (5.7):** USB Ethernet + Debian stable/testing netboot first, then Wi-Fi on the 11a, then
   the other catalog distros.
6. **Updates and tooling:** tools-only updates of `PERCH`, a download release, CI that builds and tests every
   commit.
7. **More devices:** other MediaTek families (elm, corsola, asurada, cherry, geralt), RK3399 gru,
   Qualcomm trogdor; a per-device "verified" table. 32-bit ARM Chromebooks (snow, peach, nyan, veyron)
   only if someone needs them (Debian armhf kernel).

## 9. Repository layout (proposed)

```
perch/
  LICENSE  NOTICE  README.md
  graphics/            logo and wallpaper sources
  designdocs/          PLAN.md, DEVICES.md, design notes
  docs/                the website (GitHub Pages)
  perch/               Python package: debs, cpio, fit, gpt, sign, devices, cli
  menu/                on-device menu (C, LVGL) + text fallback
  initramfs/           init script, module lists per board family
  devices/devices.json ARM Chromebook list (board, SoC, DTBs, panel size, status)
  test/                unit tests, fake-laptop scripts
```

## 10. Licensing

* Perch's own code and docs: **Apache-2.0**, `NOTICE` names "The Perch Authors". Fresh code only:
  nothing is copied from imagebuilder (GPL-3.0), including the parts written for its fork.
* The repository contains no binaries, only Apache-2.0 source plus the vendored LVGL source (MIT).
* The images `perch build` makes contain GPL software that keeps its own license: Linux, busybox and
  kexec-tools (GPL-2.0), downloaded from Debian at build time. A user building their own image
  distributes nothing. **If** the project ever publishes prebuilt images, each must list the exact Debian
  package versions and link their source packages (Debian keeps them), which covers the GPL source
  offer. U-Boot (GPL-2.0) is only a test tool on the PC, never shipped.

## 11. Open questions

1. Debian kernel vs Chromebook-tuned kernel as the default: decided by phase 0.
1. How far to go with `grub.cfg`: Debian's and Ubuntu's generated files use only the common subset;
   hand-written configs with scripting fall back to the plain `/boot/vmlinuz-*` entries.
2. Dual boot with ChromeOS: resizing ChromeOS's stateful partition to make room (like the old `chrx`
   tool did) is possible but risky; not in the first version.
3. Disk layout for installs to the internal eMMC (keep ChromeOS? dual boot?).
4. Distros after Debian stable: Ubuntu, Fedora, postmarketOS? Each needs its installer handoff.
5. Hosting: GitHub repo name (`perch-loader`?). Source only in git; offer prebuilt images as GitHub
   release downloads too (convenient, but then the GPL source-offer list is required), or build-only?
