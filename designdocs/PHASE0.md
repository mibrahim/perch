# Phase 0: Perch on the real HP Chromebook 11a

Goal (see [PLAN.md](PLAN.md), section 8, phase 0): get Perch started by the stock firmware on the 11a with
display, keyboard and eMMC, and get `kexec` into the Linux already on the eMMC working. Perch mounts your
systems read-only; it writes only to its own stick, or to the one spare kernel partition you give it.

**Where things stand:** on the 11a, Perch (minimal device tree) started the **Debian 13 graphical installer**
with display, keyboard and touchpad when the installer got Debian's own device tree (`3b`). That handover is
now the default. Starting the system on the eMMC has not worked yet. **The test to run now is in section 1.**

## 0. Results on the real 11a so far

| tried | result |
|---|---|
| Debian 6.12 kernel (36 MiB unpacked), lz4 and lzma | firmware refuses it: Ctrl+U only beeps |
| Debian 7.3.4 backports kernel (49 MiB unpacked) | same |
| control: Perch's disk layout with hexdump0815's own kukui kernel partition | boots |
| Perch's initramfs with hexdump0815's 6.18.34 kernel (26.7 MiB unpacked) | boots, menu after 7 s |
| menu: eMMC system listed (`Image-6.1.51-stb-mt8+` on p3, root p4; kernel partition p1) | correct |
| `kexec` from that Perch to the eMMC system, entries `1`, `2`, `1d`, `2d` | black screen; the target never reaches journald |
| control on the eMMC system itself: `kexec -l` + `systemctl kexec` (6.1 to 6.1) | works: kernel, display, eMMC, initramfs |

What this means:

* The firmware refuses unpacked kernels somewhere above 27 MiB and below 36 MiB (the compressed size does
  not matter). `perch build` now refuses a kernel above 32 MiB for kukui. The exact limit is unknown. QEMU
  never showed this, because **`perch test` does not run the firmware** (depthcharge): it is not evidence
  that an image will start on a Chromebook.
* **`kexec` very likely never used the device tree Perch passed.** Perch's first kernels did not have the
  newer `kexec_file_load` call; hexdump0815's does, `kexec` prefers it by default, and that call silently
  ignores `--dtb` (confirmed in QEMU with this kernel). So `1d`/`2d` were probably the same as `1`/`2`, all with
  the device tree of Perch's own 6.18 kernel. Perch now names the call explicitly.

Second round (2026-11-27, Chromebook-kernel image with the Debian netinst):

| tried | result |
|---|---|
| menu | fine |
| `k` (Perch starts Perch) | **works**: the menu comes back |
| Debian installer (entry 2, the text-mode `Install`), default, `c`, `u`, `s` | each prints the start text, then black |

So `kexec` itself and restarting the display work from Perch (6.18 to 6.18), while 6.18 to 6.12 (and to 6.1)
stays black. Two explanations fit, and the third round separates them:

1. **Hardware left behind:** Perch's 6.18 kernel starts parts (co-processor, GPU, video, audio, Wi-Fi,
   voltage scaling) that an older kernel cannot take over.
2. **Wrong device tree:** the installer has no tree of its own, so it got Perch's 6.18 tree, which a 6.12
   kernel may not understand (display bindings change between versions).

What changed for the second round: the hexdump0815 kernel is the default; the next system gets **its own
device tree plus the firmware's memory and reserved areas**; the menu has variants of the handover and an
entry that starts Perch itself again; the right device tree is chosen from kernel partitions; the prompt
no longer prints a read error; the log partition is mounted only while saving.

Third round (2026-11-27, `-debian-minimal` image: minimal Perch tree and the Debian netinst; logs
`boot-0001` to `boot-0003`):

| boot | typed | device tree the next kernel got | result |
|---|---|---|---|
| 1 | `k` | Perch's minimal 6.18 tree + firmware additions | **works**: the menu comes back |
| 2 | `3` (`Graphical install`) | the firmware's tree (`/run/perch/fw.dtb`, Perch's minimal 6.18 tree) | **black** |
| 3 | `3b` | **Debian 13's own tree** + the firmware's memory and reserved areas (`/run/perch/merged.dtb`), `kexec_load`, filesystems unmounted | **works**: graphical installer with display, keyboard (arrow keys) and touchpad |

What this means: the next kernel needs **its own** device tree, with the firmware's memory and reserved
areas. All three ran on the minimal Perch tree; `3b` on the unchanged Perch tree was not tried, so whether
the minimal tree is also needed is not proven. It stays the standard.

## 1. Next round: the test to run

Image: `out/perch-kukui-chromebook-debian.img` (Perch with the minimal device tree, now the standard, and the
Debian netinst on partition 3). Write it to the USB SSD and boot with **Ctrl+U**. The header must say
`Perch 0.0.1 (kukui, minimal device tree)`. No letters are needed: the working handover is the default.

> **Do not install anything.** Stop at "Select a language": the installer can see the eMMC, and confirming a
> partitioning step would overwrite it.

For each step write down what was on the screen and how long you waited (at least **3 minutes** for black).

| step | type | expected | tests |
|---|---|---|---|
| 1 | the number of `Graphical install  [Debian ...]` (3 on your 11a; check the label) | the installer, as with `3b` before | the new default |
| 2 | the number of the system on the eMMC (`... [mmcblk0p3, root mmcblk0p4]`, 1 so far) | it boots | **the main open question**: its own 6.1 tree + firmware additions |
| 3 | step 2's number with `v` (for example `1v`) | kernel messages | only if step 2 stays black: photograph the last lines |
| 4 | step 2's number with `u` | | only if step 2 stays black |
| 5 | step 2's number with `b` | | only if step 2 stays black: Debian's 6.12 tree instead of the system's own |

Before pressing Enter, nothing to check; before the jump Perch prints `dtb`, `tree` and `reason`, which say
which device tree it chose. For the eMMC system the tree should be "own tree ...".

**Send:** your notes per step and the whole `perch` folder of `PERCHSTATE` (`perch/logs/boot-NNNN.log`
records the entry, the letters, the `kexec` call, the device tree and why it was chosen).

### The device tree the next system gets

Without letters, the first of these that exists:

1. **the system's own tree** for this board, merged with the firmware's memory, reserved areas and `/firmware`
   node: from the `devicetree` line of its `grub.cfg`; or found in the installed system (`/boot/dtbs`,
   `/boot/dtb-<version>`, `/usr/lib/linux-image-<version>`, `/usr/lib/firmware/<version>/device-tree`, also in
   the root filesystem when `/boot` is separate); or inside its ChromeOS kernel partition;
2. else **Debian 13's tree** for this board, carried by Perch, merged the same way (this is what installer
   ISOs get);
3. else the firmware's tree (the one Perch itself runs on).

`perch.log` says which one was chosen and why.

### Menu

The main view lists each system's top-level entries. A `grub.cfg` submenu is one line, `m1) Advanced
options ... >`: type `m1` to open it, `0` to go back. Entry numbers are the same in every view. `t` opens the
test options: the letters below and the handover self-test ("Perch itself").

| letter | effect |
|---|---|
| (none) | the device tree as above; `kexec_load`; filesystems unmounted |
| `b` | force Debian 13's tree for the board, even if the system has its own; `t` does the same |
| `w` | the firmware's device tree (as Perch got it) |
| `d` | the entry's own device tree, unchanged |
| `o` | the unchanged tree of Perch's kernel, plus the firmware's additions (board under test only) |
| `c` | clean shutdown before the jump: unmount, sync, release the framebuffer console |
| `u` | `c`, and unbind the display driver |
| `s` | `kexec_file_load` (takes no device tree) |
| `p` | a Debian installer starts unchanged, without Perch's additions to its initramfs (the media search in a `DEBIAN-ISO` partition); an Ubuntu (casper) installer without its regulator modules |
| `g` | for finding out why a started system shows nothing: it saves its kernel messages to `PERCH` for 3 minutes (see [UBUNTU-11A.md](UBUNTU-11A.md)), and `kexec` logs where it puts everything |
| `v` | add `initcall_debug ignore_loglevel` to the started kernel's command line (before a `---`), and `console=tty1` if the entry names no console, as the installer's does not |
| `e` | edit the command line first (Backspace erases; keys it cannot use, such as arrows, are refused and asked again) |

`k` (when Perch runs from a USB drive) starts the self-test; when Perch is installed on the internal disk, `k`
means "keep Perch" and the self-test is only reachable by its number.

### The minimal device tree

The standard kukui build (`--dtb minimal`, the default with the chromebook kernel) changes the tree of the
board under test (`google,kappa`) in Perch's kernel partition; the other boards' trees are untouched. It is the only kappa configuration there, so it is the one
the firmware picks. Rules: `initramfs/dtb/kukui-minimal.conf`. These 23 nodes get `status = "disabled"`:

| switched off | nodes |
|---|---|
| co-processor (SCP) and the EC channel through it | `/soc/scp@10500000`<br>`/soc/scp@10500000/cros-ec-rpmsg` |
| GPU | `/soc/gpu@13040000` |
| video decoder, encoder, JPEG | `/soc/video-codec@16020000`<br>`/soc/vcodec@17020000`<br>`/soc/jpeg-encoder@17030000` |
| image processor (MDP3) | `/soc/dma-controller0@14001000`<br>`/soc/mdp3-rsz0@14003000`<br>`/soc/mdp3-rsz1@14004000`<br>`/soc/dma-controller@14005000`<br>`/soc/mdp3-wdma@14006000`<br>`/soc/mdp3-ccorr@1401c000` |
| audio | `/soc/audio-controller@11220000/mt8183-afe-pcm`<br>`/soc/pwrap@1000d000/pmic/audio-codec`<br>`/soc/i2c@11016000/ts3a227e@3b`<br>`/mt8183-sound`<br>`/max98357a`<br>`/bt-sco` |
| Wi-Fi and Bluetooth | `/soc/mmc@11240000`<br>`/wifi-pwrseq`<br>`/wifi-wakeup`<br>`/soc/serial@11003000/bluetooth` |
| voltage scaling (SVS) | `/soc/svs@1100bc00` |

Left on: display pipeline, eDP bridge and panel, backlight, eMMC, USB, the embedded controller with
keyboard, touchpad and touchscreen, PMIC, regulators, clocks, power domains, IOMMU and the memory arbiters
("larbs"), thermal sensors, the TPM and the small flash chip. This tree has no camera node to switch off.
Menu letters do not change the tree Perch itself runs on.

## Building the image (on the PC)

What phase 0 Perch is: a Linux kernel, a few modules, busybox, kexec-tools, blkid, lz4, zstd, cgpt, dtc,
a shell `init`, and a numbered **text** menu. There is no graphical menu yet. Everything except the kernel
comes from Debian 13.

| `--kernel` | image | note |
|---|---|---|
| `chromebook` (default) | `out/perch-kukui-chromebook.img` | hexdump0815's mainline build for MediaTek Chromebooks |
| `stable`, `backports` | `out/perch-arm64-<kernel>.img` | Debian's kernels; **the 11a refuses them**; need `--allow-large-kernel` |

The chromebook kernel is **Linux 6.18.34-stb-cbm+** (GPL-2.0), release tarball from
<https://github.com/hexdump0815/linux-mainline-mediatek-mt81xx-kernel> (sources, configuration and patches
there), downloaded by the build and refused unless its SHA256 is
`d8c4bbde8eb206145aa53733d2ab2d0f985b7b983b9151a5f0543ffe0d5c83ad`. It is a third-party build: its updates do not come from Debian. It has
`KEXEC` and `KEXEC_FILE`; pstore is off, so a crashed kernel leaves no record in RAM.

Needs Python 3.10 or newer and these host packages (the last one optional: it lets the build check the
signature of Debian's package index; without it the build relies on HTTPS and SHA256):

```bash
sudo apt install u-boot-tools vboot-kernel-utils cgpt dosfstools e2fsprogs lz4 zstd device-tree-compiler qemu-system-arm debian-archive-keyring
```

```bash
bin/perch build
```

With an installer ISO on the same drive (the image is then named after the ISO, here `-debian`; the ISO is
copied unchanged into partition 3, and Perch and the installer read it from there):

```bash
bin/perch build --iso cache/iso/debian-13.8.0-arm64-netinst.iso
```

The Debian ISO used here (737,456,128 bytes) has SHA256
`f4e05f67b5c74e3ff7b24c2a8f889960f9eb31fe0c1ac8513d27d5656958b6b3`, as Debian publishes for 13.8.0.

The minimal device tree is the standard for the chromebook kernel and adds nothing to the name;
`--dtb stock` builds Perch with the unchanged tree and adds `-stockdtb`. Every build carries Debian 13's trees
(from the Debian 6.12 kernel package) for the boards Debian knows, and the unchanged kappa tree for the
letter `o`.

Each build writes `.img` (for a stick: GPT, partition 1 `PERCH-KERN`, a ChromeOS kernel partition with
priority 15 and successful=1; partition 2 `PERCH-STATE`, FAT, for logs), `.kpart` (the same kernel
partition on its own, signed with the vboot developer keys, checked with `vbutil_kernel --verify`) and
`.json` (sizes, modules, kernel origin, exact package versions).

### Sizes of the default image (measured 2026-11-27)

| | |
|---|---|
| kernel, unpacked arm64 Image | 28,047,368 B (26.7 MiB) |
| kernel, lz4 | 13,956,370 B (13.3 MiB) |
| initramfs, unpacked / xz | 10,542,080 B (10.1 MiB) / 2,698,144 B (2.6 MiB) |
| **kpart** | **18,481,152 B (17.6 MiB)** |
| whole USB image | 102,760,448 B (98.0 MiB) |
| whole USB image with the Debian netinst (`-debian`) | 840,957,952 B (802.0 MiB) |

Installed on the internal disk, Perch needs one kernel partition at least as big as the kpart (3 MiB more
if it should keep logs there): 32 MiB is enough, a 16 MiB partition as in old ChromeOS layouts is not.

## 2. Write it to a USB stick

For the next round use `out/perch-kukui-chromebook-debian.img` on the USB SSD; the plain
`out/perch-kukui-chromebook.img` (98 MiB) has no installer. Any drive of 1 GB or more that the firmware can read. **Everything on it is erased.** Find the stick's name with `lsblk` (for example
`/dev/sdb`; it is the whole disk, not `/dev/sdb1`), then either:

```bash
sudo bin/perch write --image out/perch-kukui-chromebook-debian.img /dev/sdX
```

(checks that it is a removable/USB disk that is not mounted, and asks you to type its name), or:

```bash
sudo dd if=out/perch-kukui-chromebook-debian.img of=/dev/sdX bs=4M conv=fsync status=progress
```

## 3. Allow USB boot on the 11a (once)

The 11a must be in developer mode (it is, since it boots the Linux on the eMMC with Ctrl+D).
USB booting must also be switched on. **Never press Space at the developer-mode screen** (it leaves
developer mode and erases the Chromebook). Whoever set up the Linux on the eMMC may already have switched
USB booting on (for example to boot a live image from USB first). To check, boot the stick as in section 4:
if it starts, skip the rest of this section. If Ctrl+U only beeps, switch it on:

* from the **Linux on the eMMC**, if it has `crossystem` (Debian package `vboot-utils`):
  `sudo crossystem dev_boot_usb=1`, then `crossystem dev_boot_usb` should print `1`;
* or, if `crossystem` is missing or reports an error there, from **ChromeOS** if it is still installed:
  open a shell (Ctrl+Alt+→ and log in as `chronos`, or crosh `shell`) and run
  `sudo crossystem dev_boot_usb=1`.

## 4. Boot Perch

1. Power off. Plug the stick into the 11a (either port).
2. Power on. At the developer-mode screen press **Ctrl+U** (not Ctrl+D).
3. Start a stopwatch when you press Ctrl+U and stop it when the Perch menu is on the screen. Perch waits
   up to 10 seconds for the disks and the panel.
4. The menu looks like this (example; your entries will differ):

```
==============================================================
 Perch 0.0.1 (kukui, minimal device tree)  -  kernel 6.18.34-stb-cbm+  -  google,kappa  -  up 7.0 s
==============================================================
  disk: MMC mmcblk0 (...) 29820 MiB
  disk: USB/SCSI sda (...) 7632 MiB

  1) Image-6.1.51-stb-mt8+  [mmcblk0p3, root mmcblk0p4]
  2) Kernel partition mmcblk0p1  [ChromeOS kpart: priority 10, tries 0, successful 1]

  s) rescue shell   r) rescan   i) info   b) reboot   p) power off   t) test options
Choose:
```

   Type a number and Enter. A `grub.cfg` submenu shows as `m1) Advanced options ... >` (type `m1`; `0` goes
   back). What Perch lists, for every filesystem and disk (except its own partitions):
   * the entries of a `grub.cfg` (including "Advanced options"), with their `devicetree` line if they have one;
   * otherwise plain kernels in `/boot` (or at the top of a separate boot partition): `vmlinuz-*`, `Image-*`,
     with a matching `initrd.img-*`;
   * ChromeOS kernel partitions (kparts), with their priority flags: Perch takes the kernel, initramfs (if
     any) and command line out of the partition and fills in `%U` as the firmware would. "Reading the FIT
     image ..." takes a few seconds.
   * installer ISOs written to a stick or card (their `grub.cfg`, shown with the ISO's name);
   * Not read yet: `extlinux.conf`, Boot Loader Spec files, encrypted, LVM or f2fs filesystems.

   **Which one boots your eMMC Linux:** if it boots today with Ctrl+D, the **kernel partition** with the
   highest priority that says `successful 1` (or has tries left) is the same kernel and command line the
   firmware would start.

   **Device tree:** chosen as described in section 1; letters change it. The old-style memory reservation
   list in the tree's header is not copied.

   **Command line:** for plain kernels `root=PARTUUID=<root partition> rw rootwait` plus Perch's consoles.
   `1e` shows it and lets you replace it.
5. `i` shows a short diagnosis (modules, display, input devices, disks, kernel errors).
   `s` opens a shell (`exit` returns to the menu); `dmesg`, `cat /run/perch/perch.log`, `ls /dev` work there.

Perch mounts the other disks read-only without replaying journals, and writes only to the stick's
`PERCH-STATE` partition (mounted just while saving, so switching off leaves it clean). The kernel you start with kexec then uses your disks as it normally would.

### If the screen stays black

Perch may still be running. Wait **one minute** (it saves its log when the menu is ready and again 40
seconds later), then hold the power button and read the log: with a stick, plug it into the PC and look at
the `PERCHSTATE` partition (`perch/last.diag`: display, input, USB, partitions, modules and **deferred
probes**, meaning drivers still waiting for something; `perch/last.dmesg`; `perch/last.log`); with
Perch installed (4b), `sudo bin/perch install --logs DIR`.

If there is no log at all, either the firmware did not start Perch's kernel, or the kernel did not get as
far as `init` with a working disk. Tell me what the screen showed (beep, firmware screen staying, black,
text).

Blind keyboard test: with the screen black, wait a minute, type `p` and Enter. If the machine powers off,
the keyboard and Perch both work.

To test kexec without a display, build an image that boots one entry by itself after 15 s (check in the
log which number that entry has):

```bash
bin/perch build --out build/timeout-test --cmdline "perch.timeout=15 perch.default=1"
```

(`--out` keeps it apart from your normal images; write or install the files from `build/timeout-test/`.)

## 4b. Without a USB stick: try Perch once from the internal disk

`perch install --try-once` runs **on the Chromebook**, in the Linux that boots from the eMMC. It writes
Perch's kpart into a **spare** ChromeOS kernel partition and marks it priority highest, `tries=1`,
`successful=0`. By the firmware's rules it then starts Perch at the next Ctrl+D **once**: it uses up the
try before starting it, so if Perch hangs or crashes, the boot after that goes back to your current
kernel partition by itself.

> This fallback is how the ChromeOS firmware's boot flags are designed to work, and the same mechanism
> ChromeOS updates rely on. It has been tested here only with a simulation of the firmware's flag
> handling, **not on the 11a**. Before you start, have a way back that does not depend on it: a USB stick
> with a bootable Linux (Ctrl+U) or a ChromeOS recovery USB, and a backup of anything you cannot lose.

What it refuses to do: write or re-flag the partition you booted from or the one the firmware would start
now (only an earlier, never-kept Perch trial is replaced); run without a partition marked successful to
fall back to; guess which partition you booted from.

### Get Perch onto the Chromebook

Copy the project folder, including `out/*.kpart`, from the PC (for example with `scp -r` or a stick), or
build there (needs about 1.5 GB free and the packages
`sudo apt install python3 u-boot-tools vboot-kernel-utils cgpt dosfstools lz4 zstd`). For installing only:

```bash
sudo apt install python3 cgpt vboot-kernel-utils
```

(`vboot-kernel-utils` is optional; with it the kpart's signature is checked before writing.)

### Look first

```bash
sudo bin/perch install --status
```

```bash
sudo cgpt show /dev/mmcblk0
```

```bash
cat /proc/cmdline
```

`--status` lists the kernel partitions (`cgpt show` calls their type "ChromeOS kernel") with size, priority,
tries and successful, and marks the one you booted from. That is found through the partition's PARTUUID,
which the firmware puts on the command line (`root=PARTUUID=.../PARTNROFF=...` or `kern_guid=...`). If
neither is there, you must say which one it is with `--current N`: normally the one with the highest
priority that has `successful 1`. **Be sure of N:** the tool believes you. A wrong number can let it
overwrite the partition you really booted from. Check it against `cgpt show` (and, if unsure, compare the
kernel in each partition with `uname -r`), and read the "keep ... untouched" line of the dry run before
going on.

### Install for one boot

```bash
sudo bin/perch install --try-once --kernel chromebook --dry-run
```

shows the plan and changes nothing. If it names the partitions you expect:

```bash
sudo bin/perch install --try-once --kernel chromebook
```

It asks you to type the target's name (for example `p2`). It saves the target partition's old contents and
flags in `/var/lib/perch/backup/` (needs as much free space as the partition is big; copy the backup
somewhere safe), switches the partition off, writes the kpart, reads it back, and only then sets the flags.
If it says the spare partition is too small, use the stick. If
the spare holds another kernel the firmware could start (an older one kept as second choice), the plan says
so: that second choice is gone until you undo. If it says another partition already has priority 15, it
prints the `cgpt` command that lowers it; that changes a flag of your current system's partition, so only
run it knowing that.

Now reboot and press **Ctrl+D**. The Perch menu should appear, with the line "Perch is installed in
mmcblk0 partition N (priority 0, tries 0, successful 0)" and "Not kept" (the firmware clears the priority when it
spends the last try). Your current system is in the list as a
"Kernel partition" entry; starting it from there is the kexec test. (Only kernel partitions holding the
usual FIT image are listed. If yours is missing, report that.)

* Black screen or hang: hold power to switch off, power on, Ctrl+D. The previous system starts.
* To run another try, run the same `--try-once` command again.

### Keep it, or take it away

* In the Perch menu: `k` keeps Perch (it then starts at **every** Ctrl+D), `u` takes it out of the boot
  order. Keep it only after kexec into your system works.
* From your Linux: `sudo bin/perch install --keep` (only after a try that reached the menu). It looks for
  the log of that try; if your partition had no room for logs (try-once says so), use `--keep --force`, and
  only if you saw the menu yourself.
* Logs of the last try: `sudo bin/perch install --logs perch-logs`
* Undo completely (switches Perch off and restores the partition's old contents and flags; it refuses if no
  other partition is marked successful):

```bash
sudo bin/perch install --undo
```

If a kept Perch ever fails to start your system, boot from USB with Ctrl+U. With a **Perch stick**, open its
rescue shell (`s`) and switch the installed Perch off, where `N` is Perch's partition:
`cgpt add -i N -P 0 -T 0 -S 0 /dev/mmcblk0` (the stick has no `perch install`). With another Linux stick
that has Python, run `sudo bin/perch install --undo --disk /dev/mmcblk0`.

**Kernel upgrades:** a system whose tools write new kernels into the "other" kernel partition (for example
`depthcharge-tools`, or a manual `dd` of a new kpart) will overwrite Perch there, or may change the
priorities. That is harmless for your system, but run `--status` after upgrades.

### The same by hand

This is what the tool does, without its safety checks. `N` is the spare partition, `P` is one higher than
the highest priority of your other kernel partitions (15 at most). **Never use the number of the partition
you booted from.**

```bash
sudo cgpt show /dev/mmcblk0
```

```bash
sudo dd if=/dev/mmcblk0pN of=perch-backup-pN.img bs=4M
```

```bash
sudo cgpt add -i N -P 0 -T 0 -S 0 /dev/mmcblk0
```

```bash
sudo dd if=out/perch-kukui-chromebook.kpart of=/dev/mmcblk0pN bs=4M conv=fsync
```

```bash
sudo cgpt add -i N -P P -T 1 -S 0 /dev/mmcblk0
```

Keep it (after a good try): `sudo cgpt add -i N -S 1 /dev/mmcblk0`

Undo: switch it off, restore the old contents, and set the flags you saw in the first `cgpt show`:

```bash
sudo cgpt add -i N -P 0 -T 0 -S 0 /dev/mmcblk0
```

```bash
sudo dd if=perch-backup-pN.img of=/dev/mmcblk0pN bs=4M conv=fsync
```

```bash
sudo cgpt add -i N -P OLDPRIORITY -T OLDTRIES -S OLDSUCCESSFUL /dev/mmcblk0
```

## 5. What `perch test` checked already (QEMU, not real hardware)

`bin/perch test` boots the built image in QEMU (`-M virt -cpu cortex-a53`; default: the chromebook
kernel). It does **not** run Chromebook firmware: the kernel and initramfs are taken out of the signed
kpart and started with `-kernel`/`-initrd`, and the "firmware" device tree is QEMU's. A fake target disk
holds systems that use the same kernel with a small test initramfs.

| scenario | what happens |
|---|---|
| grub | first `grub.cfg` entry; also checks that the main view shows the submenu as one line and hides "Perch itself" |
| dtb-merged, dtb-own, dtb-firmware | a `grub.cfg` entry with `devicetree`, by default, with `d`, with `w`; the started kernel's device tree is checked for a reserved area and a `/firmware` node that only the "firmware" tree has |
| plain, wrapped-kernel | `/boot` kernels without boot loader config, one wrapped like Ubuntu's |
| kpart-merged | a kernel partition whose FIT lists another board's tree first: the right one is chosen and merged |
| clean-verbose | `cv`, after 45 s in the menu |
| file-load | `s` (`kexec_file_load`) |
| self, self-display-off | Perch starts itself, default and with `cu` and a virtual display |
| kpart-noinitrd | a kpart without initramfs (ends when the target kernel waits for its root) |
| timeout | no input; the countdown boots entry 1 |
| hard-poweroff | power cut at the menu |
| installed-keep, installed-remove | `perch install --try-once` into a fake internal disk, Perch boots from it, `k` or `u`, then `--logs` and `--undo` |

Every scenario that boots from the stick also fails if the menu prints a read error or the log partition is
left marked as not unmounted. `python3 -m unittest discover -s test` runs the unit tests.

QEMU's board has no tree in Perch, so **choosing Debian's tree, and finding a system's tree in `/boot` or
`/usr/lib`, are not exercised in QEMU**; unit tests cover both with made-up trees.

**Not covered:** the firmware (does it accept the kpart, what is in its device tree, does it fall back from a
"try once" partition), every MT8183 driver, `kexec` on real hardware, whether unbinding the MediaTek display
driver works, and `perch write` / `perch install` on real block devices.

### The Debian installer on the combined image

```bash
bin/perch test --iso-image out/perch-kukui-chromebook-debian.img
```

The image is attached to QEMU as **one USB disk** (xHCI + usb-storage), as on the test SSD, with a virtio
GPU, USB keyboard and network. Checked on 2026-11-27 with the current image:

* the menu shows `Graphical install  [Debian 13.8.0 arm64 n on sda3]` at the top level, and the submenus as
  `m1) Advanced options ... >` and one line for the dark-contrast menu; the test walks all of them and finds
  all 47 installer entries ([menu](screenshots/qemu-perch-menu-debian.png));
* the default handover reaches "Select a language" ([installer](screenshots/qemu-debian-installer.png)).

Checked with the previous image (same installer, older Perch menu) and not repeated: `c` and `s` also
reach "Select a language"; after pressing Enter on language, country and keyboard the installer finds its
media on partition 3 ([loading components](screenshots/qemu-debian-installer-media.png)).

QEMU starts Perch with its own device tree, so **neither the minimal tree nor Debian's tree is exercised
there**.

Nothing was installed. On the 11a the installer gets a MediaTek device tree and different drivers: this
says nothing about whether its screen or USB come up there.

### An installer ISO: Ubuntu 26.04.1 desktop (arm64)

```bash
bin/perch test --iso cache/iso/ubuntu-26.04.1-desktop-arm64.iso
```

The ISO (4,154,798,080 bytes, from `cdimage.ubuntu.com/releases/26.04.1/release/`, checked against its
`SHA256SUMS`, whose signature verified) is not downloaded by Perch. The fake laptop has 4 emulated
Cortex-A53 cores, 4 GB, a virtio GPU, USB keyboard and tablet, network, the Perch image, the ISO as a raw
disk (like a stick written with `dd`) and an empty 32 GB disk. Run on 2026-11-26 with the **Debian
backports** image of the first round (not repeated with the chromebook kernel):

| step | result | screenshot |
|---|---|---|
| Perch lists the ISO from its `grub.cfg` | `Try or Install Ubuntu  [Ubuntu 26.04.1 LTS arm64 on vdb]` | [menu](screenshots/qemu-perch-menu-ubuntu-iso.png) |
| Perch unpacks the kernel and runs kexec | arguments `--- quiet splash console=tty0` (the entry's line; its empty `$cmdline` variable is dropped), 22 s after power-on | |
| Ubuntu boots | splash screen | [booting](screenshots/qemu-ubuntu-booting.png) |
| login screen | after about 18 minutes (full emulation) | [login](screenshots/qemu-ubuntu-login-screen.png) |
| desktop with the installer | after pressing Enter on "Live session user" | [installer](screenshots/qemu-ubuntu-installer.png) |

In a first run without keyboard input the guest blanked its screen at the login screen and stayed there;
the test now sends a harmless key regularly, and Enter was typed through the test's `keys` file. Whether
a real live session also waits at that screen is not known.

Not done: installing Ubuntu to the empty disk and booting it through Perch (many hours under emulation),
the ISO with the stable kernel, the ISO on a USB device (it was a virtio disk), and other distributions'
ISOs. This used QEMU's direct kernel boot for Perch, not a U-Boot or firmware boot. It says nothing about
whether Ubuntu's kernel works on the 11a's hardware.

## 6. Also to report (try-once only)

- [ ] `sudo bin/perch install --status` and `sudo cgpt show /dev/mmcblk0` before installing
- [ ] After the try, without `k`: did the next Ctrl+D start your old system by itself? (yes / no)

## 7. Open risks

* **Hardware state after kexec.** The next kernel inherits devices Perch's kernel set up (display pipeline,
  IOMMU, eMMC, the embedded controller). The Debian installer copes with that (third round); the eMMC system
  is not shown to yet.
* **Two kernels apart.** Perch's 6.18 hands over to Debian's 6.12 with Debian's tree. The 6.1 system on the
  eMMC with its own tree is untested.
* **A borrowed tree.** A system without a tree of its own gets Debian 13's 6.12 tree, whatever its kernel's
  version; only Debian's own installer has been tried with it.
* **Third-party kernel.** Perch now depends on one maintainer's builds. Updating it means changing the
  pinned version and checksum in `perch/kernel.py` and testing on hardware.
* **Firmware size limit.** Known only as "26.7 MiB boots, 36 MiB does not".

## 8. Differences from the plan, to decide after the test

* The default kernel for kukui is not Debian's (the plan's choice A assumed Debian's would start).
* Images are made for one board family (`perch-kukui-chromebook`); the plan's single arm64 image comes later.
* `grub.cfg` support is the minimal subset: `menuentry`, `submenu`, `linux`, `initrd` (the last one if
  several), `devicetree`, `search --fs-uuid`. `set default`, `grubenv` and variables are ignored.
