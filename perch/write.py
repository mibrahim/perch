# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""perch write /dev/sdX: copy the image to a USB stick or SD card, with safety checks.
Needs write access to the device (run it with sudo, or be in the 'disk' group)."""

import os
import stat
import sys


def _sysfs(dev):
    return os.path.join("/sys/class/block", os.path.basename(os.path.realpath(dev)))


def check_device(dev):
    real = os.path.realpath(dev)
    st = os.stat(real)
    if not stat.S_ISBLK(st.st_mode):
        raise SystemExit("%s is not a block device" % dev)
    sysd = _sysfs(real)
    if os.path.exists(os.path.join(sysd, "partition")):
        raise SystemExit("%s is a partition; give the whole disk (e.g. /dev/sdb, not /dev/sdb1)" % dev)
    name = os.path.basename(real)
    with open("/proc/mounts") as f:
        for line in f:
            src = line.split()[0]
            if os.path.basename(os.path.realpath(src)).startswith(name) and src.startswith("/dev/"):
                raise SystemExit("%s is mounted (%s); unmount it first" % (dev, line.split()[1]))
    removable = open(os.path.join(sysd, "removable")).read().strip() == "1"
    usb = "/usb" in os.path.realpath(os.path.join(sysd, "device"))
    size = int(open(os.path.join(sysd, "size")).read()) * 512
    model = ""
    for p in ("device/model", "device/name"):
        try:
            model = open(os.path.join(sysd, p)).read().strip()
            break
        except OSError:
            pass
    return real, removable or usb, size, model


def write_image(dev, img, yes=False):
    if not os.path.exists(img):
        raise SystemExit("%s not found; run 'perch build' first" % img)
    real, removable, size, model = check_device(dev)
    isize = os.path.getsize(img)
    if size < isize:
        raise SystemExit("%s (%d MB) is smaller than the image (%d MB)" % (dev, size // 10**6, isize // 10**6))
    print("Device: %s  %s  %.1f GB  %s" % (real, model, size / 1e9, "removable/USB" if removable else "NOT REMOVABLE"))
    if not removable:
        print("Refusing: %s is not a removable or USB disk. Use dd yourself if you really mean it." % real)
        sys.exit(1)
    if not yes:
        ans = input("Everything on %s will be overwritten. Type the device name (%s) to continue: "
                    % (real, os.path.basename(real)))
        if ans.strip() != os.path.basename(real):
            raise SystemExit("cancelled")
    done = 0
    with open(img, "rb") as src, open(real, "r+b", buffering=0) as dst:
        while True:
            block = src.read(4 << 20)
            if not block:
                break
            dst.write(block)
            done += len(block)
            print("\r%d / %d MiB" % (done >> 20, isize >> 20), end="", flush=True)
        # wipe the old backup GPT at the end of the stick, so tools do not see a stale table
        dst.seek(size - 33 * 512)
        dst.write(b"\0" * 33 * 512)
        os.fsync(dst.fileno())
    print("\nDone. The GPT backup header is not at the end of the stick; that is normal and harmless")
    print("(depthcharge reads the primary GPT). 'sudo sgdisk -e %s' would move it." % real)
