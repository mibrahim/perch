# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""perch install: try Perch on a Chromebook without a USB stick.

Run on the Chromebook itself, in the Linux that boots from its internal disk. Perch's signed kernel
partition (kpart) is written into a SPARE ChromeOS kernel partition of that disk and marked "try
once": highest priority, tries=1, successful=0. The firmware then starts Perch exactly once; unless
it is marked successful afterwards, every later boot goes back to the partition used before.

Safety rules, all enforced by --try-once:
  * the partition the running system booted from, and the one the firmware would otherwise start,
    are never written and their flags are never changed (--keep and --undo only touch the partition
    that holds Perch);
  * a partition marked successful must remain as the fallback;
  * the old contents and flags of the target partition are saved first, the new contents are read
    back and compared, and the partition is only made bootable after that.
"""

import argparse
import gzip
import hashlib
import io
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import zlib

from . import image

SECTOR = image.SECTOR
LOG_BYTES = 2 << 20          # Perch writes its logs into the last 2 MiB of its partition
LOG_MAGIC = b"PERCHLOG1\n"
LOG_FILES = ("perch.log", "dmesg", "diag")
DEFAULT_BACKUPS = "/var/lib/perch/backup"
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class InstallError(Exception):
    pass


# ---------------------------------------------------------------- reading

def parse_kpart(read):
    """read(offset, length) -> bytes. Returns {"cmdline", "perch", "length"} of a ChromeOS kernel
    partition, or None when there is none."""
    head = read(0, 64)
    if head[:8] != b"CHROMEOS":
        return None
    kb = int.from_bytes(head[16:24], "little")
    if not 0 < kb < (1 << 20):
        return None
    pre = read(kb, 112)
    ps = int.from_bytes(pre[0:8], "little")
    load = int.from_bytes(pre[48:56], "little")
    bootloader = int.from_bytes(pre[56:64], "little")
    body_size = int.from_bytes(pre[88:92], "little")
    if not 0 < ps < (1 << 20) or bootloader < load or body_size <= 0:
        return None
    body = kb + ps
    cmd = read(body + bootloader - load - 8192, 4096).split(b"\0")[0].decode(errors="replace").strip()
    return {"cmdline": cmd, "perch": "perch.kpart=" in cmd, "length": body + body_size}


class Slot:
    """One ChromeOS kernel partition."""

    def __init__(self, part, kpart):
        self.num = part["num"]
        self.guid = part["guid"]
        self.name = part["name"]
        self.start = part["start"]
        self.sectors = part["size"]
        self.attrs = part["attrs"]
        self.priority = (self.attrs >> 48) & 0xF
        self.tries = (self.attrs >> 52) & 0xF
        self.successful = (self.attrs >> 56) & 1
        self.kpart = kpart

    @property
    def size(self):
        return self.sectors * SECTOR

    @property
    def is_perch(self):
        return bool(self.kpart and self.kpart["perch"])

    @property
    def bootable(self):
        """Would the firmware consider it?"""
        return bool(self.kpart and self.priority > 0 and (self.successful or self.tries > 0))

    def flags(self):
        return "priority %d, tries %d, successful %d" % (self.priority, self.tries, self.successful)


def firmware_choice(slots, skip=()):
    """The partition the firmware would start: highest priority among the bootable ones, the lower
    number on a tie."""
    cands = [s for s in slots if s.bootable and s.num not in skip]
    return max(cands, key=lambda s: (s.priority, -s.num)) if cands else None


class Disk:
    def __init__(self, path):
        self.path = path
        try:
            self.is_block = stat.S_ISBLK(os.stat(path).st_mode)
        except OSError as e:
            raise InstallError(str(e))
        if self.is_block and os.geteuid() != 0:
            raise InstallError("reading %s needs root: run with sudo" % path)
        self.reload()

    def reload(self):
        try:
            self.gpt = image.read_gpt(self.path)
        except (OSError, ValueError) as e:
            raise InstallError(str(e))
        self.slots = []
        for p in self.gpt["parts"]:
            if p["type"] != image.CROS_KERNEL_GUID:
                continue
            kp = parse_kpart(lambda off, n, p=p: self.read(p, off, n))
            self.slots.append(Slot(p, kp))

    def read(self, part, offset, length):
        start = part["start"] if isinstance(part, dict) else part.start
        size = (part["size"] if isinstance(part, dict) else part.sectors) * SECTOR
        if offset < 0 or offset >= size:
            return b""
        with open(self.path, "rb") as f:
            f.seek(start * SECTOR + offset)
            return f.read(min(length, size - offset))

    def slot(self, num):
        for s in self.slots:
            if s.num == num:
                return s
        raise InstallError("partition %d of %s is not a ChromeOS kernel partition" % (num, self.path))

    def partition_device(self, num):
        return "%s%s%d" % (self.path, "p" if self.path[-1].isdigit() else "", num)

    def write(self, slot, offset, data):
        """Write inside one partition and make sure it reached the disk (read back and compare)."""
        if offset < 0 or offset + len(data) > slot.size:
            raise InstallError("internal error: write outside partition %d" % slot.num)
        if self.is_block:
            # write through the partition's own device, so the kernel enforces its bounds
            dev = self.partition_device(slot.num)
            sysfs = "/sys/class/block/" + os.path.basename(os.path.realpath(dev))
            try:
                with open(sysfs + "/start") as a, open(sysfs + "/size") as b:
                    seen = (int(a.read()), int(b.read()))
            except OSError as e:
                raise InstallError("cannot check %s: %s" % (dev, e))
            if seen != (slot.start, slot.sectors):
                raise InstallError("%s does not match the partition table (reboot and try again)" % dev)
            target, base, flags = dev, 0, os.O_RDWR | os.O_EXCL  # O_EXCL: refuse if in use
        else:
            target, base, flags = self.path, slot.start * SECTOR, os.O_RDWR
        fd = os.open(target, flags)
        try:
            view, at = memoryview(data), base + offset
            while view:
                n = os.pwrite(fd, view, at)
                view, at = view[n:], at + n
            os.fsync(fd)
            if hasattr(os, "posix_fadvise"):  # read back from the disk, not from the page cache
                os.posix_fadvise(fd, base + offset, len(data), os.POSIX_FADV_DONTNEED)
            back = bytearray()
            while len(back) < len(data):
                chunk = os.pread(fd, len(data) - len(back), base + offset + len(back))
                if not chunk:
                    break
                back += chunk
        finally:
            os.close(fd)
        if hashlib.sha256(back).digest() != hashlib.sha256(data).digest():
            raise InstallError("what was read back from partition %d differs from what was written"
                               % slot.num)


def booted_slots(slots, cmdline):
    """Kernel partitions named on the running system's command line (the firmware puts the booted
    partition's PARTUUID there through %U: root=PARTUUID=..., kern_guid=...)."""
    low = cmdline.lower()
    return [s for s in slots if s.guid.lower() in low]


def describe(disk, cmdline):
    booted = {s.num for s in booted_slots(disk.slots, cmdline)}
    nxt = firmware_choice(disk.slots)
    lines = ["Kernel partitions of %s:" % disk.path,
             "  nr    size  priority tries successful  contents"]
    for s in disk.slots:
        if not s.kpart:
            what = "empty or not a kernel"
        elif s.is_perch:
            what = "Perch"
        else:
            what = "kernel: " + (s.kpart["cmdline"][:48] or "(no command line)")
        marks = ("  <- booted" if s.num in booted else "") + (
            "  <- starts at next Ctrl+D" if nxt and s.num == nxt.num else "")
        lines.append("  p%-3d %4d MiB  %5d %7d %7d     %s%s" % (
            s.num, s.size >> 20, s.priority, s.tries, s.successful, what, marks))
    return "\n".join(lines)


# ---------------------------------------------------------------- planning

class Plan:
    def __init__(self, target, priority, current, fallback, notes):
        self.target, self.priority = target, priority
        self.current, self.fallback, self.notes = current, fallback, notes


def plan_try_once(disk, kpart_len, cmdline, current=None, partition=None):
    """Decide which partition to use; raise InstallError instead of guessing."""
    slots, dev = disk.slots, disk.path
    if not slots:
        raise InstallError("%s has no ChromeOS kernel partition" % dev)
    booted = booted_slots(slots, cmdline)
    if len(booted) > 1:
        raise InstallError("the command line names several kernel partitions; cannot tell which one booted")
    if current is not None:
        cur = disk.slot(current)
        if booted and booted[0].num != current:
            raise InstallError("--current %d contradicts the command line, which names partition %d"
                               % (current, booted[0].num))
    elif booted:
        cur = booted[0]
    else:
        raise InstallError(
            "cannot tell which kernel partition the running system booted from (/proc/cmdline names "
            "none of %s).\nLook at the table ('perch install --status') and say it with --current N."
            % dev)
    if not cur.kpart:
        raise InstallError("partition %d holds no kernel, so it cannot be the one you booted from" % cur.num)

    # a Perch that is only on trial is not a fallback
    unproven = [s.num for s in slots if s.is_perch and not s.successful]
    fallback = firmware_choice(slots, skip=unproven)
    if fallback is None:
        raise InstallError("no kernel partition is bootable, so there would be nothing to fall back to")
    if not fallback.successful:
        raise InstallError(
            "partition %d, which the firmware starts now, is not marked successful, so it is no safe "
            "fallback.\nIf your system works from it, mark it first:\n  sudo cgpt add -i %d -S 1 %s"
            % (fallback.num, fallback.num, dev))
    notes = []
    if fallback.num != cur.num:
        notes.append("the fallback is partition %d, not partition %d that you booted from"
                     % (fallback.num, cur.num))

    protected = {cur.num, fallback.num}
    spare = [s for s in slots if s.num not in protected]
    if partition is not None:
        if partition in protected:
            raise InstallError("partition %d is the one in use (booted or fallback); Perch never "
                               "writes there" % partition)
        chosen = disk.slot(partition)
        if chosen.size < kpart_len:
            raise InstallError("partition %d is too small: %.1f MiB, Perch needs %.1f MiB" % (
                partition, chosen.size / (1 << 20), kpart_len / (1 << 20)))
    else:
        fits = [s for s in spare if s.size >= kpart_len]
        if not fits:
            if not spare:
                why = "there is no kernel partition besides the one(s) in use"
            else:
                why = "the spare kernel partition(s) are too small: " + ", ".join(
                    "p%d %.1f MiB" % (s.num, s.size / (1 << 20)) for s in spare)
            raise InstallError("%s; Perch needs %.1f MiB.\nBuild a smaller one with 'perch build "
                               "--kernel-compression lzma', or use a USB stick instead."
                               % (why, kpart_len / (1 << 20)))
        # an old Perch first, then empty ones, then ones the firmware ignores, then the lowest priority
        chosen = min(fits, key=lambda s: (not s.is_perch, s.kpart is not None, s.bootable,
                                          s.priority, s.num))
    if chosen.bootable and not chosen.is_perch:
        notes.append("partition %d holds a kernel the firmware could start (%s); it will be replaced "
                     "(a backup is saved), so that second choice is gone until --undo"
                     % (chosen.num, chosen.flags()))
    others = [s for s in slots if s.num != chosen.num and s.bootable]
    priority = max([s.priority for s in others], default=0) + 1
    if priority > 15:
        top = [s.num for s in others if s.priority == 15]
        raise InstallError(
            "partition(s) %s already have the highest priority, 15, so Perch cannot go above them.\n"
            "Lower them yourself (their contents are not touched), for example:\n%s" % (
                ", ".join(map(str, top)),
                "\n".join("  sudo cgpt add -i %d -P 10 %s" % (n, dev) for n in top)))
    return Plan(chosen, priority, cur, fallback, notes)


# ---------------------------------------------------------------- actions

def cgpt(disk, num, *args):
    cmd = ["cgpt", "add", "-i", str(num)] + [str(a) for a in args] + [disk.path]
    print("  $ " + " ".join(map(shlex.quote, cmd)))
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise InstallError("cgpt failed: " + (r.stderr or r.stdout).strip())


def set_flags(disk, num, priority, tries, successful):
    """Change one partition's boot flags with cgpt and check that nothing else changed."""
    disk.reload()
    before = {p["num"]: p for p in disk.gpt["parts"]}
    cgpt(disk, num, "-P", priority, "-T", tries, "-S", successful)
    disk.reload()
    after = {p["num"]: p for p in disk.gpt["parts"]}
    s = disk.slot(num)
    if (s.priority, s.tries, s.successful) != (priority, tries, successful):
        raise InstallError("partition %d has %s after cgpt, not what was asked for" % (num, s.flags()))
    for n in set(before) | set(after):
        a, b = before.get(n), after.get(n)
        if n == num and a and b:
            a, b = dict(a, attrs=0), dict(b, attrs=0)
        if a != b:
            raise InstallError("cgpt changed partition %d unexpectedly; check with 'cgpt show %s'"
                               % (n, disk.path))


def backup_paths(backup_dir, disk, slot):
    stem = "%s-p%d-%s" % (disk.gpt["disk_guid"].lower(), slot.num, slot.guid.lower())
    return os.path.join(backup_dir, stem + ".img"), os.path.join(backup_dir, stem + ".json")


def save_backup(backup_dir, disk, slot):
    img, meta = backup_paths(backup_dir, disk, slot)
    if os.path.exists(meta) and os.path.exists(img):
        if slot.is_perch:
            print("Keeping the earlier backup of what was there before Perch: " + img)
            return img
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for p in (img, meta):
            os.replace(p, "%s.old-%s" % (p, stamp))
    os.makedirs(backup_dir, exist_ok=True)
    data = disk.read(slot, 0, slot.size)
    if len(data) != slot.size:
        raise InstallError("could not read all of partition %d for the backup" % slot.num)
    with open(img, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    with open(meta, "w") as f:
        json.dump({"disk": disk.path, "partition": slot.num, "guid": slot.guid, "bytes": slot.size,
                   "sha256": hashlib.sha256(data).hexdigest(), "priority": slot.priority,
                   "tries": slot.tries, "successful": slot.successful, "was_perch": slot.is_perch}, f,
                  indent=1)
    print("Saved the old contents and flags of partition %d to %s" % (slot.num, img))
    return img


def confirm(word, yes):
    if yes:
        return
    try:
        ans = input("Type %s to continue: " % word)
    except EOFError:
        ans = ""
    if ans.strip() != word:
        raise InstallError("cancelled; nothing was changed")


def verify_signature(path):
    keys = os.path.join(image.DEVKEYS, "kernel_subkey.vbpubk")
    if not shutil.which("vbutil_kernel") or not os.path.exists(keys):
        print("Note: vbutil_kernel or the developer keys are missing; the signature is not checked.")
        return
    ok, text = image.verify_kpart(path)
    if not ok:
        raise InstallError("vbutil_kernel --verify rejects %s:\n%s" % (path, text.strip()))


def try_once(disk, kpart_path, cmdline, a):
    try:
        with open(kpart_path, "rb") as f:
            blob = f.read()
    except OSError as e:
        raise InstallError("cannot read the kernel partition file: %s (run 'perch build', or pass "
                           "--kpart FILE)" % e)
    info = parse_kpart(lambda off, n: blob[off:off + n])
    if not info or not info["perch"] or info["length"] > len(blob):
        raise InstallError("%s is not a complete Perch kernel partition" % kpart_path)
    verify_signature(kpart_path)
    if not shutil.which("cgpt"):
        raise InstallError("cgpt is not installed: sudo apt install cgpt")
    plan = plan_try_once(disk, len(blob), cmdline, a.current, a.partition)
    t = plan.target
    print(describe(disk, cmdline))
    print("\nPlan:")
    print("  write  %s (%.1f MiB) into partition %d (%d MiB), now: %s" % (
        kpart_path, len(blob) / (1 << 20), t.num, t.size >> 20,
        "an older Perch" if t.is_perch else
        ("a kernel, command line: " + t.kpart["cmdline"]) if t.kpart else "no kernel"))
    print("  flags  partition %d: priority %d, tries 1, successful 0" % (t.num, plan.priority))
    print("  keep   partition %d (booted) and partition %d (fallback) untouched" % (
        plan.current.num, plan.fallback.num))
    for n in plan.notes:
        print("  note   " + n)
    print("The next boot with Ctrl+D starts Perch once. After that the firmware goes back to "
          "partition %d on its own, unless you choose 'keep Perch'." % plan.fallback.num)
    if a.dry_run:
        print("Dry run: nothing was changed.")
        return
    confirm("p%d" % t.num, a.yes)

    save_backup(a.backup_dir, disk, t)
    set_flags(disk, t.num, 0, 0, 0)  # never bootable while half written
    t = disk.slot(t.num)
    # no logs of an earlier try may survive: --keep takes them as proof that this Perch started
    # (where the new kpart reaches into the log area, writing it destroys them anyway)
    if len(blob) <= t.size - LOG_BYTES:
        disk.write(t, t.size - LOG_BYTES, bytes(LOG_BYTES))
    if t.size - LOG_BYTES < info["length"] + (1 << 20):
        print("Note: partition %d has no room behind the kernel, so this Perch keeps no logs." % t.num)
    disk.write(t, 0, blob)
    print("Written and read back: identical.")
    set_flags(disk, t.num, plan.priority, 1, 0)
    print("\nDone. " + disk.slot(t.num).flags())
    print("Reboot and press Ctrl+D at the developer-mode screen.")
    print("To undo before or after the try:  sudo perch install --undo --disk %s" % disk.path)


def perch_slot(disk, partition):
    found = [s for s in disk.slots if s.is_perch]
    if partition is not None:
        s = disk.slot(partition)
        if not s.is_perch:
            raise InstallError("partition %d does not hold Perch" % partition)
        return s
    if not found:
        raise InstallError("no kernel partition of %s holds Perch" % disk.path)
    if len(found) > 1:
        raise InstallError("Perch is in several partitions (%s); choose one with --partition N"
                           % ", ".join(str(s.num) for s in found))
    return found[0]


def read_logs(disk, slot):
    """{name: bytes} of the logs Perch left in its partition, or None."""
    if slot.size < LOG_BYTES:
        return None
    area = disk.read(slot, slot.size - LOG_BYTES, LOG_BYTES)
    if not area.startswith(LOG_MAGIC):
        return None
    try:
        n = int(area[len(LOG_MAGIC):SECTOR].split(b"\n")[0])
        if not 0 < n <= LOG_BYTES - SECTOR:
            return None
        with gzip.GzipFile(fileobj=io.BytesIO(area[SECTOR:SECTOR + n])) as gz:
            raw = gz.read((64 << 20) + 1)  # a bounded read: the data comes from a disk
        if len(raw) > 64 << 20:
            return None
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tf:
            out = {}
            for m in tf.getmembers():
                if m.isfile() and m.name in LOG_FILES:  # fixed names only
                    out[m.name] = tf.extractfile(m).read()
        return out or None
    except (ValueError, OSError, EOFError, tarfile.TarError, zlib.error):
        return None


def keep_priority(disk, s):
    """One above the other kernel partitions the firmware could start, at most 15. The firmware sets
    priority 0 when it spends the last try, so a tried Perch has no priority of its own left."""
    return min(max([o.priority for o in disk.slots if o.num != s.num and o.bootable], default=0) + 1, 15)


def keep(disk, a):
    s = perch_slot(disk, a.partition)
    if s.successful and s.priority > 0:
        print("Perch (partition %d) is already kept: %s" % (s.num, s.flags()))
        return
    logs = read_logs(disk, s)
    started = bool(logs and b"menu ready" in logs.get("perch.log", b""))
    if not a.force:
        if s.tries > 0:
            raise InstallError("Perch has not been tried yet (tries %d). Reboot with Ctrl+D first."
                               % s.tries)
        if not started:
            raise InstallError(
                "there is no log showing that Perch reached its menu. If you saw the menu work, add "
                "--force; if not, run --try-once again.\nA kept Perch that does not start can only be passed by booting from USB "
                "(Ctrl+U).")
    if firmware_choice(disk.slots, skip=[s.num]) is None:
        print("Warning: no other partition is bootable; there will be no fallback.")
    if s.tries > 0 or not started:
        print("WARNING: nothing shows that this Perch ever reached its menu. A kept Perch that does not "
              "start is tried at every Ctrl+D with NO automatic way back; you would need a USB stick "
              "(Ctrl+U) to undo it.")
    print("Perch (partition %d) will start at every Ctrl+D boot." % s.num)
    priority = s.priority or keep_priority(disk, s)
    confirm("keep", a.yes)
    set_flags(disk, s.num, priority, 0, 1)
    print("Kept. To go back:  sudo perch install --undo --disk %s" % disk.path)


def undo(disk, a):
    s = perch_slot(disk, a.partition)
    other = firmware_choice(disk.slots, skip=[s.num])
    if (other is None or not other.successful) and not a.force:
        raise InstallError(
            "no other partition is marked successful and bootable; taking Perch away could leave "
            "nothing to start.\nMark the partition of your system first (sudo cgpt add -i N -S 1 -P 10 "
            "%s), or add --force." % disk.path)
    img, meta = backup_paths(a.backup_dir, disk, s)
    saved = None
    if not a.no_restore and os.path.exists(meta) and os.path.exists(img):
        try:
            with open(meta) as f:
                saved = json.load(f)
            wanted = saved["sha256"]
            old_flags = (int(saved["priority"]), int(saved["tries"]), int(saved["successful"]))
        except (ValueError, KeyError, TypeError):
            raise InstallError("the backup record %s is damaged; nothing was changed "
                               "(--no-restore only switches Perch off)" % meta)
        with open(img, "rb") as f:
            data = f.read()
        if len(data) != s.size or hashlib.sha256(data).hexdigest() != wanted:
            raise InstallError("the backup %s does not match its record; nothing was changed "
                               "(--no-restore only switches Perch off)" % img)
    print("Partition %d: Perch is taken out of the boot order." % s.num)
    if saved:
        print("Then its earlier contents and flags are restored from %s" % img)
    elif not a.no_restore:
        print("No backup found in %s, so Perch's data stays there, switched off." % a.backup_dir)
    confirm("undo", a.yes)
    set_flags(disk, s.num, 0, 0, 0)
    if saved:
        disk.write(disk.slot(s.num), 0, data)
        # a backup of an older Perch is not something to switch back on
        flags = (0, 0, 0) if saved.get("was_perch") else old_flags
        set_flags(disk, s.num, *flags)
        print("Restored.")
    disk.reload()
    nxt = firmware_choice(disk.slots)
    print("Next Ctrl+D boot: %s" % ("partition %d" % nxt.num if nxt else "NO bootable partition"))


def logs(disk, a):
    s = perch_slot(disk, a.partition)
    found = read_logs(disk, s)
    if not found:
        raise InstallError("partition %d holds no Perch logs (not started yet, it never reached init, "
                           "or the partition has no room for them)" % s.num)
    os.makedirs(a.logs, exist_ok=True)
    for name, data in found.items():
        with open(os.path.join(a.logs, name), "wb") as f:
            f.write(data)
    print("Wrote %s to %s/" % (", ".join(sorted(found)), a.logs))


def find_disk(cmdline):
    """The disk whose kernel partition the running system names; else the only fixed disk that has
    kernel partitions."""
    if os.geteuid() != 0:
        raise InstallError("looking at the disks needs root: run with sudo (or pass --disk)")
    named, fixed = [], []
    for name in sorted(os.listdir("/sys/class/block")):
        sysfs = "/sys/class/block/" + name
        if os.path.exists(sysfs + "/partition") or name.startswith(("loop", "ram", "zram", "dm-", "mtd")):
            continue
        try:
            d = Disk("/dev/" + name)
        except InstallError:
            continue
        if not d.slots:
            continue
        if booted_slots(d.slots, cmdline):
            named.append(d)
        with open(sysfs + "/removable") as f:
            if f.read().strip() == "0":
                fixed.append(d)
    for group in (named, fixed):
        if len(group) == 1:
            return group[0]
    raise InstallError("cannot tell which disk to use; say it with --disk (for example /dev/mmcblk0)")


def main(argv):
    p = argparse.ArgumentParser(
        prog="perch install",
        description="Try Perch on this Chromebook from a spare kernel partition (no USB stick). "
                    "The partition your system boots from is never written.")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--status", action="store_true", help="show the kernel partitions and their boot flags")
    g.add_argument("--try-once", action="store_true", help="write Perch to a spare partition; boot it once")
    g.add_argument("--keep", action="store_true", help="after a good try: start Perch at every boot")
    g.add_argument("--undo", action="store_true", help="switch Perch off and restore the partition")
    g.add_argument("--logs", metavar="DIR", help="copy the logs Perch left in its partition to DIR")
    p.add_argument("--disk", help="whole disk, e.g. /dev/mmcblk0 (default: the one you booted from)")
    p.add_argument("--kernel", choices=["perch", "chromebook", "stable", "backports"],
                   help="use that image's kpart from out/")
    p.add_argument("--kpart", help="Perch kernel partition file")
    p.add_argument("--current", type=int, help="partition number you booted from, if it cannot be detected")
    p.add_argument("--partition", type=int, help="partition number to use for Perch")
    p.add_argument("--backup-dir", default=DEFAULT_BACKUPS, help="default: %(default)s")
    p.add_argument("--no-restore", action="store_true", help="--undo: only switch Perch off")
    p.add_argument("--force", action="store_true", help="--keep/--undo: skip the checks described there")
    p.add_argument("--dry-run", action="store_true", help="--try-once: show the plan, change nothing")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    p.add_argument("--cmdline-file", default="/proc/cmdline", help=argparse.SUPPRESS)  # for tests
    a = p.parse_args(argv)
    try:
        with open(a.cmdline_file) as f:
            cmdline = f.read().strip()
        disk = Disk(a.disk) if a.disk else find_disk(cmdline)
        if a.status:
            print(describe(disk, cmdline))
        elif a.try_once:
            kpart = a.kpart or (a.kernel and os.path.join(REPO, "out", image.image_name(a.kernel, "kpart")))
            if not kpart:
                raise InstallError("say which Perch: --kernel chromebook, or --kpart FILE")
            try_once(disk, kpart, cmdline, a)
        elif a.keep:
            keep(disk, a)
        elif a.undo:
            undo(disk, a)
        else:
            logs(disk, a)
    except InstallError as e:
        print("perch install: %s" % e, file=sys.stderr)
        return 1
    except OSError as e:
        print("perch install: %s" % e, file=sys.stderr)
        return 1
    return 0
