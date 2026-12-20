# Ubuntu 26.04.1 on the HP Chromebook 11a: black screen (solved)

Started by Perch, Ubuntu's server and desktop installers show nothing on the 11a (MT8183). Logs:
`designdocs/hw-logs/2026-11-27-ubuntu-server/`. Status: **solved**; Ubuntu 26.04.1 Desktop installs to the 11a's
internal disk and runs from it (0.2.0, 2026-12-20). First written 2026-11-27.

## Cause found (2026-12-17)

Ubuntu 26.04's `mt6358-regulator` module has only the alias `platform:mt6358-regulator`, while the device tree's
PMIC node gives the device an `of:` modalias, so udev never loads it. Without the PMIC regulators the eMMC, USB,
power domains, display and GPU stay deferred, and casper finds no medium. The kernel was not at fault. Seen over
the serial port (SuzyQ); loading the module from casper's initramfs brought Ubuntu to its desktop on the 11a.

Perch now appends `ub-modules.gz` to a casper entry's initramfs (letter `p` leaves it off). It loads
`mt6358-regulator` (mt8183, mt8186), `mt6359-regulator` (mt8192, mt8195), `usb_storage` and `uas`. An Ubuntu
installed to disk builds its own initramfs, which this does not change.

**Passed on hardware** (HP 11a, build `5171098b`, the image with `--additional-iso` of the desktop ISO): Perch
installed to the eMMC with the Ubuntu installer, then "Install Ubuntu" from the internal disk's menu booted
through the splash to the graphical login, with display, trackpad and USB working, nothing done by hand.
Installing Ubuntu from there came later: see "Installing Ubuntu to the internal disk" below.

The sections below are the notes from before the cause was known.

## What is known

| | |
|---|---|
| Handover | kexec loads Ubuntu's kernel 7.0.0-30 and its initrd (152 MB) and jumps; nothing appears afterwards |
| Device tree | black with Debian 13's tree (`boot-0001`) and with Perch's 6.18 stock tree (`98o`, `boot-0002`). Ubuntu's own tree sits inside its squashfs and has not been tried. Debian's tree lacks most of the display graph that Ubuntu's and the 6.18 tree have, so it may be a second problem, but it is not the whole one |
| Drivers | by the board's device tree and Ubuntu's module tables, every display driver is in the initrd or built in (mmsys, mutex, iommu, smi, drm, dsi phy, anx7625, panel, display PWM, pwm_bl, regulators, SPI, PMIC). Missing only from the initrd: touchpad and touchscreen, thermal, audio, video codec and CPU frequency drivers |
| QEMU | the server ISO starts through Perch on the `virt` machine and reaches its language screen. This shows the kernel and initrd are handed over correctly; it says nothing about MediaTek hardware |
| Memory | **unverified**: by the firmware's map there is room for the 72 MB kernel below 0x50000000 and for the 152 MB initrd above 0x54700000, clear of the reserved areas, but no boot so far has logged where `kexec_load` put them |
| Keyboard | Ubuntu has `cros_ec`, `cros_ec_spi`, `spi_mt65xx` and `cros_ec_keyb` as modules (all in the initrd): there is no keyboard until udev in the initramfs has loaded them, so a key combination that does nothing says little |
| On the 11a (`panic=10 --- console=tty0`) | black, no restart by itself, and Ctrl+Alt+Del (Ctrl+Alt+Backspace) after 3 minutes did nothing. So either it hangs, early or later, without panicking, or it is alive with neither display nor keyboard |

## Next step: letter `g` (Perch 0.1.7)

In the text menu, the entry's number followed by `g` (for example `98g`) adds a small hook to the started
system's initramfs. For 3 minutes it saves the kernel's messages every 5 seconds to
`perch/logs/target-NNNN.dmesg` on the `PERCH` partition Perch started from (named to the hook by its
PARTUUID, `perch.log=` on the command line); if that one has not appeared 30 seconds after another `PERCH`
partition did, that other one is used. The file's second line says which and why. (Perch 0.1.7 writes to
every `PERCH` partition.) The partition is mounted only for the write, so a hard power-off keeps the last copy. It also makes Perch record in its
own log where `kexec` put the kernel, initramfs and device tree.

Give it at least 5 minutes: in QEMU, loading Ubuntu with `g` took about 3.5 minutes longer than without
(the memory-layout record is not the cause; Debian's installer showed no such delay; why is not known). In
QEMU the capture worked with Ubuntu Server and with Debian's installer.

How to read the result, after switching the laptop off and starting Perch again:

* **A new `target-NNNN.dmesg`:** the kernel reached its initramfs and storage came up. The file's first line
  says how long after the start it was last written; its end shows what happened last.
* **No new file:** the hook never saw a `PERCH` partition. Most likely the kernel stopped before its
  initramfs ran. It could also be an initramfs that ran while neither the stick's nor the eMMC's driver came
  up; the capture cannot tell these two apart. (Ubuntu's initrd has both sets of drivers as modules:
  `xhci-mtk`, `usb-storage`/`uas`, `mtk-sd`.)

## Other steps

* **Use the system's own tree** from the squashfs (`usr/lib/firmware/<version>/device-tree/mediatek/`):
  Perch's kernel can mount it (squashfs with xz and zstd, loop). Worth building only once the log says the
  tree matters.
* **If there is no file:** the remaining ways to see an early stop are a serial console (a SuzyQ cable) or a
  Perch kernel of this project's own that hands the display over lit.

## Not worth it now

* **ramoops.** The firmware reserves 1 MiB at 0xffedb000 and the handed-over tree keeps it. Perch's kernel has
  no pstore (`CONFIG_PSTORE` is not set); the area lies outside System RAM, so reading it through `/dev/mem`
  should be possible (untested). But Ubuntu records no console there (`CONFIG_PSTORE_CONSOLE` is not set) and
  loads ramoops as a module, so only a panic late in start-up would be saved, and only if the memory survives
  the reset needed to get back to Perch (unknown on this machine).

## Not possible with the present Perch kernel

**Handing over a lit screen** (a `simple-framebuffer` node for the next kernel's simpledrm):

* `kexec` shuts every device down first (`kernel_kexec` → `device_shutdown`), and both the MediaTek DRM driver
  (`drm_atomic_helper_shutdown`) and the eDP panel driver turn the display off there (Linux 6.18 source).
  Unbinding the drivers turns it off as well.
* The framebuffer is scattered memory behind the IOMMU. Without the IOMMU it must be contiguous, and Perch's
  kernel has no CMA; a 1366×768×32 buffer is just over the 4 MiB the page allocator can give in one piece.

Both need a Perch kernel built by this project (patched shutdown, CMA, or a small framebuffer driver of its
own). simpledrm itself would take the clocks, regulators and power domains from the node.

## Installing Ubuntu to the internal disk (2026-12-18)

What was found (QEMU, with Perch's real internal-disk layout, Ubuntu 26.04.1 desktop, no UEFI):

* **Casper makes a partition.** Ubuntu's startup (casper) finds its media on a partition of a disk and then makes
  a "writable" ext4 partition of all the free space of that disk, unless the command line has `nopersistent`.
  That is the first thing the Ubuntu installer then sees (a full `vda5`), and it leaves no free space to install
  to. Perch now adds `nopersistent` to every casper kernel's arguments (not when `persistent` is there).
  A Chromebook whose Ubuntu was started by an earlier Perch may already have such a partition: look with
  `cgpt show /dev/mmcblk0`; a partition without a name after the Perch ones, with ext4 label `writable`, can be
  deleted.
* **The installer's disk page.** Without a file it offers only manual partitioning, and the boot-loader device
  list greys out the disk (BIOS mode needs a `bios_grub` partition at the start). With an autoinstall file the
  desktop installer skips those pages and installs where the file says. The file Perch gives it
  (`initramfs/ubuntu.sh`) keeps every existing partition (offset, size and **type**: curtin otherwise rewrites
  the type of each partition it is not told, which would have turned Perch's ChromeOS kernel partitions into
  ordinary ones), makes one ext4 root in the largest free gap, sets `grub_device` on the disk (curtin installs no
  GRUB on arm64 without UEFI), and leaves language, keyboard, network, user and time zone to the user.
* **`source` must not be interactive.** The mirror step waits for the source page, which the desktop installer
  does not show once an autoinstall file is loaded; the installer then hangs on its last page. `source`, `apt`
  (no geoip, offline fallback) are set in the file.
* **Why the file is not at /run/perch from conf.d.** casper's conf.d is sourced before /init mounts the tmpfs on
  /run; `casper/zz-perch-modules` copies the file there from a background shell once `/run/initramfs` exists.
* **The installed system** uses dracut: `/etc/dracut.conf.d/90-perch.conf` has `force_drivers` for the two PMIC
  regulators and usb_storage/uas (the initramfs then has them and `rd.driver.pre=` lines for them), and the
  names are also appended to `/etc/initramfs-tools/modules`. flash-kernel is purged, as it fails on machines it
  does not know.
* **The installed system's display drivers.** On the 11a (2026-12-19, build f00f257b) the installed Ubuntu started, but
  its screen stayed black with the backlight on, with Ubuntu's own device tree and with Debian's. Its journal shows
  the desktop running and `mtk_crtc 0 CMDQ execute command timeout!` / `flip_done timed out` from the start. Ubuntu's
  dracut leaves the `drm` module out, so `mediatek-drm` loaded only from the mounted disk, 6.5 s after the display's
  IOMMU (`mtk_iommu`); in the live session, whose initramfs has it, the gap is about 0.4 s and the screen works with
  the same kernel. `90-perch.conf` therefore also has `add_drivers` for the
  display drivers of ARM Chromebooks (MediaTek, Rockchip and Qualcomm, bridges, backlight, PWM, IOMMU). dracut's own
  `drm` module would do it too, but it brings the firmware of every NVIDIA, AMD and Intel chip: 230 MB instead of 79.
  QEMU cannot show this fault, only that the drivers are in the initramfs.
  Confirmed on the 11a on 2026-12-20 with build 22bef8c8: Perch erased and reinstalled, Ubuntu 26.04.1 installed offline
  from the stick, and the installed system started from the internal disk to the desktop with the screen working.

## Memory on a 4 GB Chromebook (2026-12-18)

On the 11a (build 9c1add2b), with Wi-Fi connected, GNOME said "Device memory is nearly full" and the installer
crashed during the last apt upgrade. With no network the installer does not run the updates at all (subiquity runs
unattended-upgrades only when it has a network), which is why the first tests never saw it.

* **Compressed swap in the live system.** The casper fragment (`initramfs/casper/zz-perch-modules`) writes a systemd
  unit into /run/systemd/system that loads zram and makes swap as big as the memory (zstd, priority 100,
  swappiness 100). It fails harmlessly (`ExecStart=-`, the script always exits 0) when the module is missing. It is
  in the overlay Perch adds to every casper initramfs, so it also works for a plain Ubuntu ISO written to a USB stick.
* **The drivers before the first initramfs.** The installed system builds its initramfs (dracut) when curtin copies
  the packages, long before the updates, and again for every new kernel (online installs switch to
  linux-generic-hwe, a newer kernel, before the updates run). The autoinstall file's `early-commands` start a watcher
  (`/run/perch/target-watch.sh`) that writes `/etc/dracut.conf.d/90-perch.conf` into /target as soon as the system is
  there; the late commands run the same script again, then `update-initramfs`, as a backup (running it twice changes
  nothing). There is no supported curtin hook between the copy and the first initramfs.
* **Measured** (QEMU `-m 3800M`, MemTotal 3605 MB in the guest, TCG; the guest reports through a virtio-balloon
  and a virtio-serial port, see `perch/ubuntu_e2e.py`). QEMU is not the 11a: no GPU memory, other drivers, and
  emulation makes everything take hours, so these show the trend, not the Chromebook's numbers.

  | run | zram | network | result | lowest MemFree / MemAvailable | peak swap used | OOM |
  |---|---|---|---|---|---|---|
  | control | no | yes | the installer was stopped by the OOM killer before the updates began; GNOME showed "Application Stopped: Device memory is nearly full" (the 11a's message) | 48 MB / 265 MB | none | 3 kernel lines, 1 kill |
  | offline | yes | no | installed in 137 minutes (emulated); Perch lists it and it starts to the login screen | 59 MB / 657 MB | 1030 MB of 3605 | 0 |
  | online, stopped in the updates | yes | yes | stopped (QEMU quit) about 90 s after unattended-upgrades started; the new kernel's initrd (the installer switches to linux-generic-hwe before the updates) and the old one both have the drivers; starts from Perch to the login screen | 58 MB / 702 MB | 1456 MB | 0 |
  | online, to the end | yes | yes | the updates started (installer log: "Starting unattended upgrades script", unattended-upgrades log on the disk) and were still running CPU-bound after 3 more emulated hours when this was written, with no OOM | 60 MB / 700 MB | 1588 MB | 0 |

  The offline run needs about 1 GB of swap even though it runs no updates: a 4 GB machine without zram is
  tight there too. The victim of the control's kill was not identified (the guest was too slow to ask).

## PERCH-SWAP (the internal disk's swap partition)

Perch's install writes a fourth partition, `PERCH-SWAP` (1 GiB, Linux swap type, swap signature made by Perch's
install; see PLAN.md). Ubuntu uses it like this:

* **Live session.** casper already turns on every swap partition it finds, in its initramfs and before systemd
  starts: the journal of the QEMU install has `Adding 1048572k swap on /dev/vda4. Priority:-1` ahead of anything of
  Perch's. So PERCH-SWAP is in use in the live session whatever Perch does, at priority -1, below zram's 100 (zram
  fills first; after a whole install PERCH-SWAP's contents were unchanged). Perch's `/run/perch/swap.sh` (written by
  `casper/zz-perch-modules`, started by `perch-swap.service` after zram) is a safeguard for an Ubuntu that does not
  do this: it turns on a partition that is called `PERCH-SWAP` (its GPT name, `PARTNAME` in sysfs), has the Linux swap
  type (`blkid -p`: `PART_ENTRY_TYPE`), already has a swap signature (`TYPE=swap`) and is on a fixed internal disk
  (not removable, not USB, an MMC type for mmcblk), with `swapon -p 10`; it never runs mkswap and never touches another
  swap partition. In that run it found the partition already on and exited after 1.5 s, so only the unit tests (fake
  sysfs and tools) show that its own swapon works.
* **curtin and swapoff.** Not seen here: the autoinstall keeps the disk `preserve: true`, curtin's log has no swapoff
  and no clear_holders call, and the watcher's `swap before/after` lines in the journal both say 2 devices (taken after
  the system was copied). The watcher still runs `swap.sh` once more at that point: harmless.
* **Installed system.** The partition is kept in the autoinstall storage config as a preserved partition with its
  type, and has no format or mount entry there. subiquity then still adds Ubuntu's own swap file (it drops the
  file when a swap *partition* has a mount in the storage config). The watcher waits for curtin's real `/etc/fstab`
  (a line that is not a comment and has `/` as its mount point) and appends
  `PARTUUID=<uuid> none swap sw,pri=10,nofail 0 0 # PERCH-SWAP` once; the late commands run it again without
  waiting. `nofail`: the system starts when the partition is gone.

**Measured** (QEMU, `-m 3800M`, offline, 2026-12-19, images build f00f257b; the Ubuntu ISO on the USB stick, Perch on
the internal disk):

* Install: 89 minutes (emulated). The live session had SwapTotal 4.74 GB from the first sample (zram 3.69 GB plus
  PERCH-SWAP 1 GiB: `/dev/vda4` and `/dev/zram0` in /proc/swaps), and the 10-second samples never showed PERCH-SWAP
  switched off during the partitioning or later, so curtin's swapoff did not leave it off here (the watcher's second
  `swap.sh` run is harmless and stays). Lowest MemAvailable 577 MB, peak swap in use 827 MB, no OOM. After the install
  PERCH-SWAP's bytes were still identical (zram, at priority 100, took everything).
* Installed system after a start from Perch's menu (login, desktop): `/etc/fstab` has the root, Ubuntu's `/swap.img`
  and `PARTUUID=<the partition's> none swap sw,pri=10,nofail 0 0 # PERCH-SWAP`; `swapon --show` lists
  `/swap.img` (3.5 GB, priority -1) and `/dev/vda4` (1024 MB, priority 10). The initrd has the drivers as before.
  Perch's partitions 1 to 4 (GPT entries and bytes) and the boot0/boot1 stand-ins were identical after the install.
  After the start of the installed system the bytes of PERCH-SWAP had changed (154 of the first 16384 pages are not
  zero; swapon showed 0 B used at the time, so the cause, the installed system's use of it or a shutdown, is not
  established), the swap header intact and the GPT entry unchanged; the check now compares only its header page.
* Reinstall over an older Perch's disk (an installer copy in partition 4): see perch/ubuntu_e2e.py `oldlayout`;
  14 checks passed, including that nothing of the old installer is left in the swap partition and that
  `blkid -p` sees exactly `swap` there.
* Debian's installer (13.8.0, `partman-basicfilesystems`) does **not** pick up an existing swap partition:
  `lib/partman/init.d/80autouse_swap` begins with "disable automatic use of existing swap" and exits. It also formats
  and lists in fstab only partitions whose method is swap, which only a user choice or a recipe sets, so Debian
  neither uses nor formats PERCH-SWAP unless asked (found by reading the udebs on the netinst ISO; the installer
  was not run for this).

