# Ubuntu 26.04.1 on the HP Chromebook 11a: black screen

Started by Perch, Ubuntu's server and desktop installers show nothing on the 11a (MT8183). Logs:
`docs/hw-logs/2026-11-27-ubuntu-server/`. Status: **cause unknown**. Written 2026-11-27.

## What is known

| | |
|---|---|
| Handover | kexec loads Ubuntu's kernel 7.0.0-30 and its initrd (152 MB) and jumps; nothing appears afterwards |
| Device tree | black with Debian 13's tree (`boot-0001`) and with Perch's 6.18 stock tree (`98o`, `boot-0002`). Ubuntu's own tree sits inside its squashfs and has not been tried. Debian's tree lacks most of the display graph that Ubuntu's and the 6.18 tree have, so it may be a second problem, but it is not the whole one |
| Drivers | by the board's device tree and Ubuntu's module tables, every display driver is in the initrd or built in (mmsys, mutex, iommu, smi, drm, dsi phy, anx7625, panel, display PWM, pwm_bl, regulators, SPI, PMIC). Missing only from the initrd: touchpad and touchscreen, thermal, audio, video codec and CPU frequency drivers |
| QEMU | the server ISO starts through Perch on the `virt` machine and reaches its language screen. This shows the kernel and initrd are handed over correctly; it says nothing about MediaTek hardware |
| Memory | by the firmware's map, the kernel fits below 0x50000000 and the initrd above 0x54700000, clear of the reserved areas. Not verified: Perch does not log where `kexec` put the segments |

## Next steps that need no new kernel

1. **Does it panic?** On the Chromebook, choose the installer with letter `e` (text menu) and add `panic=10`
   to the command line. A reboot some seconds later means the kernel ran and panicked; a screen that stays
   black means it hangs or runs without a display.
2. **Capture the next kernel's log on the stick** (to be built): append to the installer's initramfs a udev
   rule that, when the `PERCH` partition appears, keeps writing `dmesg` to it. It works with a dead screen
   as long as the kernel reaches udev, and with any distribution whose initramfs runs udev.
3. **Log the `kexec` segments** (`kexec -d`) into Perch's log (to be built).
4. **Use the system's own tree** from the squashfs (`usr/lib/firmware/<version>/device-tree/mediatek/`):
   Perch's kernel can mount it (squashfs with xz and zstd, loop). Worth building only once the screen works
   or the log says the tree matters.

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
