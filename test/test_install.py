# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Tests for `perch install` (perch/install.py) on plain disk image files.

Nothing here touches a block device, needs root or the network. Every test builds its own GPT
image in a tempfile directory, runs install.main() in-process and checks the image bytes, the GPT
flags, the backups and the logs.

"Regression" comments mark cases that once failed.

Run from the project root:  python3 -m unittest discover -s test -p test_install.py
Needs cgpt (the GPT tests are skipped without it). vbutil_kernel and the developer keys are used
for the signature tests when present."""

import contextlib
import gzip
import hashlib
import io
import json
import os
import random
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import uuid
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from perch import image, install  # noqa: E402

MiB = 1 << 20
SEC = image.SECTOR
KERNEL = image.CROS_KERNEL_GUID
DATA = image.BASIC_DATA_GUID
PERCH_CMD = "console=ttyS0,115200n8 console=tty1 perch.kpart=%U"
STOCK_CMD = "console=tty1 root=PARTUUID=%U/PARTNROFF=1 init=/sbin/init"
# the newest kernel partition a build left anywhere under out/, None before the first build
REAL_KPART = max((ROOT / "out").rglob("perch*.kpart"), key=lambda p: p.stat().st_mtime, default=None)
HAVE_CGPT = shutil.which("cgpt") is not None
HAVE_VBUTIL = shutil.which("vbutil_kernel") is not None and os.path.exists(
    os.path.join(image.DEVKEYS, "kernel_subkey.vbpubk"))


def fake_kpart(total, cmdline, seed=0):
    """A kernel partition laid out the way install.parse_kpart reads it. Not signed."""
    assert total >= 0x6000
    kb, ps, load = 0x1000, 0x1000, 0x100000          # keyblock size, preamble size, load address
    bootloader = load + 0x4000
    body = kb + ps
    buf = bytearray(random.Random(seed).randbytes(total))
    buf[0:8] = b"CHROMEOS"
    struct.pack_into("<Q", buf, 16, kb)
    struct.pack_into("<Q", buf, kb, ps)
    struct.pack_into("<Q", buf, kb + 48, load)
    struct.pack_into("<Q", buf, kb + 56, bootloader)
    struct.pack_into("<I", buf, kb + 88, total - body)
    off = body + bootloader - load - 8192
    buf[off:off + 4096] = cmdline.encode() + b"\0" + b"\xaa" * (4096 - len(cmdline) - 1)
    return bytes(buf)


STOCK = fake_kpart(64 * 1024, STOCK_CMD, seed=2)
PERCH = fake_kpart(MiB, PERCH_CMD, seed=3)


def rnd(seed, n):
    return random.Random(seed).randbytes(n)


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tar_bytes(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data in files:
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def log_area(files):
    """What Perch leaves in the last 2 MiB of its partition."""
    gz = gzip.compress(tar_bytes(files))
    head = b"PERCHLOG1\n%d\n" % len(gz)
    return (head.ljust(SEC, b"\0") + gz).ljust(install.LOG_BYTES, b"\0")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="perch-install-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.backup = os.path.join(self.tmp, "backup")
        self.img = None
        # The kernel signature is checked by vbutil_kernel; the fake kparts here are unsigned, so
        # most tests replace the check. Tests that want the real check call use_real_verify().
        self._verify = mock.patch.object(install, "verify_signature", lambda path: None)
        self._verify.start()
        self.addCleanup(self._stop_verify)

    def _stop_verify(self):
        try:
            self._verify.stop()
        except Exception:
            pass

    def use_real_verify(self):
        self._stop_verify()

    # ------------------------------------------------------------ building disks

    def build(self, parts, name="disk.img", size_mib=64):
        """parts: dicts name, type, mib, attrs, blob (bytes or None). Partitions 1..n in order."""
        path = os.path.join(self.tmp, name)
        specs, start = [], 2048
        for i, p in enumerate(parts, 1):
            sectors = p["mib"] * MiB // SEC
            spec = {"name": p["name"], "type": p["type"], "guid": str(uuid.uuid4()),
                    "start": start, "size": sectors, "attrs": p.get("attrs", 0)}
            if p.get("blob") is not None:
                blob = os.path.join(self.tmp, "%s.%d.bin" % (name, i))
                with open(blob, "wb") as f:
                    f.write(p["blob"])
                spec["data"] = blob
            specs.append(spec)
            start += sectors
        image.write_gpt_image(path, specs, size_mib * MiB)
        self.img = path
        return path

    def standard(self, a_attrs=None, a_blob=STOCK, b_attrs=0, b_blob=None, b_kernel=True,
                 b_mib=8):
        """Like a Chromebook: p1 KernelA (booted, fallback), p2 KernelB (spare), p3 and p4 data."""
        if a_attrs is None:
            a_attrs = image.cros_attrs(10, 0, True)
        if b_blob is None:
            b_blob = rnd(2, MiB)           # leftover bytes of an old install
        return self.build([
            dict(name="KernelA", type=KERNEL, mib=8, attrs=a_attrs, blob=a_blob),
            dict(name="KernelB", type=KERNEL if b_kernel else DATA, mib=b_mib, attrs=b_attrs,
                 blob=b_blob),
            dict(name="DataC", type=DATA, mib=2, blob=rnd(3, 2 * MiB)),
            dict(name="DataD", type=DATA, mib=2, blob=rnd(4, 2 * MiB)),
        ])

    def write_file(self, name, data):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    # ------------------------------------------------------------ reading disks

    def parts(self, path=None):
        return {p["num"]: p for p in image.read_gpt(path or self.img)["parts"]}

    def guid(self, num):
        return self.parts()[num]["guid"]

    def part_bytes(self, num, path=None):
        p = self.parts(path)[num]
        with open(path or self.img, "rb") as f:
            f.seek(p["start"] * SEC)
            return f.read(p["size"] * SEC)

    def gpt_tables(self, path=None):
        """Raw 128-byte entries of the primary and the backup table, and both headers' CRC check.
        Raises AssertionError when a GPT structure is wrong."""
        path = path or self.img
        size = os.path.getsize(path)
        nsect = size // SEC
        out = []
        with open(path, "rb") as f:
            for lba, expect_alt in ((1, nsect - 1), (nsect - 1, 1)):
                f.seek(lba * SEC)
                h = f.read(SEC)
                self.assertEqual(h[:8], b"EFI PART", "GPT header at LBA %d" % lba)
                hsize, hcrc = struct.unpack_from("<II", h, 12)
                z = bytearray(h[:hsize])
                z[16:20] = b"\0" * 4
                self.assertEqual(zlib.crc32(bytes(z)), hcrc, "GPT header CRC at LBA %d" % lba)
                self.assertEqual(struct.unpack_from("<Q", h, 32)[0], expect_alt)
                elba, n, esize, ecrc = struct.unpack_from("<QIII", h, 72)
                f.seek(elba * SEC)
                table = f.read(n * esize)
                self.assertEqual(zlib.crc32(table), ecrc, "GPT entry table CRC at LBA %d" % lba)
                out.append(table)
        return out[0], out[1]

    def assert_gpt_valid(self, path=None):
        path = path or self.img
        prim, back = self.gpt_tables(path)
        self.assertEqual(prim, back, "primary and secondary GPT entries differ")
        r = subprocess.run(["cgpt", "show", path], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.strip(), "")

    def entry(self, table, num):
        return table[(num - 1) * 128:num * 128]

    def cgpt_set(self, num, priority, tries, successful):
        subprocess.run(["cgpt", "add", "-i", str(num), "-P", str(priority), "-T", str(tries),
                        "-S", str(successful), self.img], check=True, capture_output=True)

    def firmware_uses_try(self, num):
        """The firmware spent the one try of partition num: tries 0 and priority 0, not successful."""
        subprocess.run(["cgpt", "add", "-i", str(num), "-P", "0", "-T", "0", self.img], check=True,
                       capture_output=True)

    def flags(self, num):
        s = self.parts_slot(num)
        return (s["priority"], s["tries"], s["successful"])

    def parts_slot(self, num):
        a = self.parts()[num]["attrs"]
        return {"priority": (a >> 48) & 0xF, "tries": (a >> 52) & 0xF, "successful": (a >> 56) & 1}

    def poke(self, num, offset, data):
        """Write bytes inside partition num (test-only tampering)."""
        p = self.parts()[num]
        with open(self.img, "r+b") as f:
            f.seek(p["start"] * SEC + offset)
            f.write(data)

    def booted(self, num):
        return "console=tty1 kern_guid=%s root=/dev/dm-0 ro" % self.guid(num)

    # ------------------------------------------------------------ running perch install

    def cli(self, args, cmdline, yes=True):
        cf = os.path.join(self.tmp, "cmdline")
        with open(cf, "w") as f:
            f.write(cmdline + "\n")
        argv = list(args) + ["--disk", self.img, "--cmdline-file", cf,
                             "--backup-dir", self.backup]
        if yes:
            argv.append("--yes")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = install.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def try_once(self, kpart, num=1, yes=True, extra=()):
        kp = self.write_file("perch-%d.kpart" % len(kpart), kpart)
        return self.cli(["--try-once", "--kpart", kp] + list(extra), self.booted(num), yes=yes)

    def assert_refused(self, args, cmdline, msg=None, yes=True, backup=False):
        before = sha(self.img)
        rc, out, err = self.cli(args, cmdline, yes=yes)
        self.assertEqual(rc, 1, out + err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(sha(self.img), before, "the image changed although the run was refused")
        if not backup:
            self.assertFalse(os.path.exists(self.backup), "a backup was written although refused")
        if msg:
            self.assertIn(msg, err)
        return err


# ================================================================ pure functions


class FirmwareChoiceTest(unittest.TestCase):
    def slot(self, num, prio, tries, succ, kernel=True):
        part = {"num": num, "guid": "G%d" % num, "name": "K%d" % num, "start": 0, "size": 16,
                "attrs": image.cros_attrs(prio, tries, succ)}
        kp = {"cmdline": "", "perch": False, "length": 1} if kernel else None
        return install.Slot(part, kp)

    def pick(self, *slots, skip=()):
        s = install.firmware_choice(list(slots), skip)
        return s.num if s else None

    def test_highest_priority_wins(self):
        self.assertEqual(self.pick(self.slot(1, 10, 0, 1), self.slot(2, 5, 0, 1)), 1)
        self.assertEqual(self.pick(self.slot(1, 5, 0, 1), self.slot(2, 9, 0, 1)), 2)

    def test_tie_goes_to_lower_number(self):
        self.assertEqual(self.pick(self.slot(2, 7, 0, 1), self.slot(1, 7, 0, 1)), 1)
        self.assertEqual(self.pick(self.slot(3, 7, 0, 1), self.slot(2, 7, 0, 1), self.slot(4, 7, 0, 1)), 2)

    def test_tries_left_counts_as_bootable(self):
        self.assertEqual(self.pick(self.slot(1, 3, 1, 0)), 1)
        self.assertEqual(self.pick(self.slot(1, 3, 2, 0), self.slot(2, 2, 0, 1)), 1)

    def test_successful_or_tries_needed(self):
        # priority 9, no tries left, not successful: the firmware ignores it
        self.assertEqual(self.pick(self.slot(1, 9, 0, 0), self.slot(2, 1, 0, 1)), 2)
        self.assertIsNone(self.pick(self.slot(1, 9, 0, 0)))

    def test_priority_zero_is_never_chosen(self):
        self.assertIsNone(self.pick(self.slot(1, 0, 5, 1), self.slot(2, 0, 0, 1)))

    def test_success_does_not_beat_priority(self):
        self.assertEqual(self.pick(self.slot(1, 4, 0, 1), self.slot(2, 9, 1, 0)), 2)

    def test_entries_without_kernel_are_ignored(self):
        self.assertEqual(self.pick(self.slot(1, 15, 0, 1, kernel=False), self.slot(2, 2, 0, 1)), 2)

    def test_skip_argument(self):
        self.assertEqual(self.pick(self.slot(1, 10, 0, 1), self.slot(2, 5, 0, 1), skip=[1]), 2)
        self.assertIsNone(self.pick(self.slot(1, 10, 0, 1), skip=[1]))

    def test_empty(self):
        self.assertIsNone(self.pick())


class ParseKpartTest(unittest.TestCase):
    def parse(self, blob):
        return install.parse_kpart(lambda off, n: blob[off:off + n])

    def test_stock_and_perch(self):
        self.assertEqual(self.parse(STOCK)["cmdline"], STOCK_CMD)
        self.assertFalse(self.parse(STOCK)["perch"])
        info = self.parse(PERCH)
        self.assertTrue(info["perch"])
        self.assertEqual(info["length"], len(PERCH))

    @unittest.skipUnless(REAL_KPART, "no built Perch kpart in out/")
    def test_real_kpart(self):
        blob = REAL_KPART.read_bytes()
        info = self.parse(blob)
        self.assertTrue(info["perch"])
        self.assertEqual(info["length"], len(blob))

    def test_not_a_kernel(self):
        self.assertIsNone(self.parse(b"\0" * 4096))
        self.assertIsNone(self.parse(b"EFI PART" + b"\0" * 4096))

    def test_broken_preamble_fields(self):
        bad = bytearray(PERCH)
        struct.pack_into("<Q", bad, 16, 0)                 # keyblock size 0
        self.assertIsNone(self.parse(bytes(bad)))
        bad = bytearray(PERCH)
        struct.pack_into("<I", bad, 0x1000 + 88, 0)        # body size 0
        self.assertIsNone(self.parse(bytes(bad)))
        bad = bytearray(PERCH)
        struct.pack_into("<Q", bad, 0x1000 + 56, 0)        # bootloader below load address
        self.assertIsNone(self.parse(bytes(bad)))

    def test_no_cmdline_is_not_perch(self):
        blob = bytearray(STOCK)
        blob[0x4000:0x4000 + 4096] = b"\0" * 4096
        self.assertFalse(self.parse(bytes(blob))["perch"])


class DiskHelpersTest(unittest.TestCase):
    def test_partition_device_names(self):
        d = install.Disk.__new__(install.Disk)
        d.path = "/dev/mmcblk0"
        self.assertEqual(d.partition_device(2), "/dev/mmcblk0p2")
        d.path = "/dev/sda"
        self.assertEqual(d.partition_device(2), "/dev/sda2")

    def test_nonroot_refuses_block_device_before_reading(self):
        # A regular file is made to look like a block device, so no real device is ever opened.
        path = os.path.join(tempfile.mkdtemp(prefix="perch-install-test-"), "fake-block")
        self.addCleanup(shutil.rmtree, os.path.dirname(path), True)
        with open(path, "wb") as f:
            f.write(b"\0" * 1024)
        with mock.patch.object(install.os, "geteuid", return_value=1000), \
                mock.patch.object(install.stat, "S_ISBLK", return_value=True), \
                mock.patch.object(install.Disk, "reload") as reload:
            with self.assertRaises(install.InstallError) as cm:
                install.Disk(path)
            self.assertIn("needs root", str(cm.exception))
            reload.assert_not_called()

    def test_find_disk_needs_root(self):
        with mock.patch.object(install.os, "geteuid", return_value=1000), \
                mock.patch.object(install.os, "listdir") as ls:
            with self.assertRaises(install.InstallError):
                install.find_disk("console=tty1")
            ls.assert_not_called()


# ================================================================ disk-level tests


@unittest.skipUnless(HAVE_CGPT, "cgpt is not installed")
class StatusTest(Base):
    def test_status_lists_partitions_and_marks_booted_and_next(self):
        self.standard()
        before = sha(self.img)
        rc, out, err = self.cli(["--status"], self.booted(1))
        self.assertEqual(rc, 0, err)
        self.assertEqual(sha(self.img), before)
        p1 = [l for l in out.splitlines() if l.lstrip().startswith("p1")][0]
        p2 = [l for l in out.splitlines() if l.lstrip().startswith("p2")][0]
        self.assertIn("<- booted", p1)
        self.assertIn("<- starts at next Ctrl+D", p1)
        self.assertNotIn("<- booted", p2)
        self.assertIn("  10", p1)  # priority column of p1


@unittest.skipUnless(HAVE_CGPT, "cgpt is not installed")
class TryOnceTest(Base):
    def test_writes_exact_kpart_into_partition_2_and_sets_flags(self):
        self.standard()
        orig_b = self.part_bytes(2)
        orig_parts = {n: self.part_bytes(n) for n in (1, 3, 4)}
        orig_tables = self.gpt_tables()
        rc, out, err = self.try_once(PERCH)
        self.assertEqual(rc, 0, out + err)
        b = self.part_bytes(2)
        log_at = len(b) - install.LOG_BYTES
        self.assertEqual(b[:len(PERCH)], PERCH, "the kpart is not at the partition start")
        # Outside the kpart only the (now cleared) log area may change.
        self.assertEqual(b[len(PERCH):log_at], orig_b[len(PERCH):log_at])
        self.assertEqual(b[log_at:], bytes(install.LOG_BYTES))
        self.assertEqual(self.flags(2), (11, 1, 0))     # A has 10, so Perch goes above it
        self.assertEqual(self.flags(1), (10, 0, 1))
        for n in (1, 3, 4):
            self.assertEqual(self.part_bytes(n), orig_parts[n], "partition %d changed" % n)
        new_tables = self.gpt_tables()
        for n in (1, 3, 4):
            for i in (0, 1):
                self.assertEqual(self.entry(new_tables[i], n), self.entry(orig_tables[i], n),
                                 "GPT entry %d changed" % n)
        self.assert_gpt_valid()

    def test_backup_holds_the_old_partition_and_its_record(self):
        self.standard()
        orig_b = self.part_bytes(2)
        rc, out, err = self.try_once(PERCH)
        self.assertEqual(rc, 0, err)
        img = os.path.join(self.backup, [f for f in os.listdir(self.backup) if f.endswith(".img")][0])
        meta = img[:-4] + ".json"
        with open(img, "rb") as f:
            self.assertEqual(f.read(), orig_b)
        with open(meta) as f:
            rec = json.load(f)
        self.assertEqual(rec["sha256"], hashlib.sha256(orig_b).hexdigest())
        self.assertEqual(rec["partition"], 2)
        self.assertFalse(rec["was_perch"])
        self.assertEqual(rec["priority"], 0)

    def test_gpt_stays_valid_and_status_shows_perch(self):
        self.standard(b_blob=PERCH)  # an old Perch in the spare: exercises the "old Perch" path
        rc, out, err = self.try_once(PERCH)
        self.assertEqual(rc, 0, err)
        self.assert_gpt_valid()
        rc, out, err = self.cli(["--status"], self.booted(1))
        self.assertIn("Perch", out)
        self.assertIn("starts at next Ctrl+D", out)

    @unittest.skipUnless(HAVE_VBUTIL and REAL_KPART, "needs vbutil_kernel and out/ kpart")
    def test_real_signed_kpart_accepted_with_real_signature_check(self):
        self.use_real_verify()
        self.standard(b_mib=32)
        blob = REAL_KPART.read_bytes()
        rc, out, err = self.try_once(blob)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.part_bytes(2)[:len(blob)], blob)
        self.assertEqual(self.flags(2), (11, 1, 0))
        self.assert_gpt_valid()

    @unittest.skipUnless(HAVE_VBUTIL, "needs vbutil_kernel and the developer keys")
    def test_unsigned_perch_kpart_refused_by_real_signature_check(self):
        self.use_real_verify()
        self.standard()
        self.assert_refused(["--try-once", "--kpart", self.write_file("p.kpart", PERCH)],
                            self.booted(1), msg="vbutil_kernel --verify rejects")

    def test_dry_run_changes_nothing(self):
        self.standard()
        before = sha(self.img)
        rc, out, err = self.try_once(PERCH, extra=["--dry-run"])
        self.assertEqual(rc, 0, err)
        self.assertIn("Dry run", out)
        self.assertEqual(sha(self.img), before)
        self.assertFalse(os.path.exists(self.backup))


@unittest.skipUnless(HAVE_CGPT, "cgpt is not installed")
class RefusalTest(Base):
    def test_booted_partition_unknown(self):
        self.standard()
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH)],
                            "console=tty1 root=/dev/dm-0", msg="cannot tell which kernel partition")

    def test_current_contradicts_command_line(self):
        self.standard()
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH), "--current", "2"],
                            self.booted(1), msg="contradicts")

    def test_command_line_names_two_kernel_partitions(self):
        self.standard()
        cmd = self.booted(1) + " " + self.booted(2)
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH)], cmd,
                            msg="several kernel partitions")

    def test_partition_flag_names_booted_partition(self):
        self.standard()
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH),
                             "--partition", "1"], self.booted(1), msg="in use")

    def test_partition_flag_names_data_partition(self):
        self.standard()
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH),
                             "--partition", "3"], self.booted(1), msg="not a ChromeOS kernel")

    def test_partition_flag_names_missing_partition(self):
        self.standard()
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH),
                             "--partition", "9"], self.booted(1))

    def test_no_spare_partition_besides_booted_and_fallback(self):
        # booted from p2 while p1 (fallback, higher priority) is the other kernel
        self.standard(a_attrs=image.cros_attrs(10, 0, True), a_blob=STOCK,
                      b_attrs=image.cros_attrs(5, 0, True), b_blob=STOCK)
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH)],
                            self.booted(2), msg="no kernel partition besides")

    def test_no_second_kernel_partition_at_all(self):
        self.standard(b_kernel=False)
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH)],
                            self.booted(1), msg="no kernel partition besides")

    def test_spare_partition_too_small(self):
        self.standard(b_mib=1)
        big = fake_kpart(MiB + 64 * 1024, PERCH_CMD, seed=6)   # does not fit in 1 MiB
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", big)],
                            self.booted(1), msg="too small")
        # --partition has the same size check
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", big), "--partition", "2"],
                            self.booted(1), msg="too small")

    def test_fallback_not_marked_successful(self):
        self.standard(a_attrs=image.cros_attrs(10, 3, False))
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH)],
                            self.booted(1), msg="not marked successful")

    def test_no_bootable_partition_at_all(self):
        self.standard(a_attrs=image.cros_attrs(0, 0, True))
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH)],
                            self.booted(1), msg="no kernel partition is bootable")

    def test_another_partition_already_at_priority_15(self):
        # p4 is a second kernel at priority 15: the firmware starts it, so Perch cannot go above it
        self.build([
            dict(name="KernelA", type=KERNEL, mib=8, attrs=image.cros_attrs(10, 0, True), blob=STOCK),
            dict(name="KernelB", type=KERNEL, mib=8, attrs=0, blob=rnd(2, MiB)),
            dict(name="DataC", type=DATA, mib=2, blob=rnd(3, 2 * MiB)),
            dict(name="KernelD", type=KERNEL, mib=8, attrs=image.cros_attrs(15, 0, True), blob=STOCK),
        ])
        err = self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH)],
                                  self.booted(1), msg="highest priority, 15")
        self.assertIn("cgpt add -i 4 -P 10", err)

    def test_kpart_that_is_not_perch(self):
        self.standard()
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", STOCK)],
                            self.booted(1), msg="is not a complete Perch kernel partition")

    def test_truncated_perch_kpart(self):
        self.standard()
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH[:len(PERCH) // 2])],
                            self.booted(1), msg="is not a complete Perch kernel partition")

    def test_missing_kpart_file(self):
        self.standard()
        self.assert_refused(["--try-once", "--kpart", os.path.join(self.tmp, "nope.kpart")],
                            self.booted(1), msg="cannot read the kernel partition file")

    def test_confirmation_answered_wrongly(self):
        self.standard()
        with mock.patch("builtins.input", return_value="yes"):
            self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH)],
                                self.booted(1), msg="cancelled", yes=False)

    def test_confirmation_at_end_of_input(self):
        self.standard()
        with mock.patch("builtins.input", side_effect=EOFError):
            self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH)],
                                self.booted(1), msg="cancelled", yes=False)

    def test_confirmation_right_answer_proceeds(self):
        self.standard()
        with mock.patch("builtins.input", return_value="p2"):
            rc, out, err = self.try_once(PERCH, yes=False)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.flags(2), (11, 1, 0))

    def test_corrupt_gpt_refused(self):
        self.standard()
        cmd = self.booted(1)
        self.poke_gpt_header_byte()
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH)],
                            cmd, msg="GPT")

    def poke_gpt_header_byte(self):
        with open(self.img, "r+b") as f:
            f.seek(SEC + 20)        # inside the primary header, CRC no longer matches
            b = f.read(1)
            f.seek(SEC + 20)
            f.write(bytes([b[0] ^ 0xFF]))

    def test_booted_from_perch_on_trial_with_no_spare(self):
        self.standard()
        self.try_once(PERCH)
        self.firmware_uses_try(2)          # now booting Perch from p2, its try spent
        # Perch on p2 is the system in use, p1 the fallback, p3 and p4 are data: nothing free.
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH)],
                            self.booted(2), msg="no kernel partition besides", backup=True)

    def test_booted_into_kept_perch_fallback_is_protected(self):
        self.standard()
        self.try_once(PERCH)
        self.firmware_uses_try(2)
        rc, _, err = self.cli(["--keep", "--force"], self.booted(1))
        self.assertEqual(rc, 0, err)
        # p2 is now the kept Perch and the firmware's fallback: it must not be overwritten
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH)],
                            self.booted(1), msg="no kernel partition besides", backup=True)


@unittest.skipUnless(HAVE_CGPT, "cgpt is not installed")
class BootedFromSpareTest(Base):
    """Booted from p2 while p1 has the higher priority: the firmware would start p1, p2 is in use."""

    def setUp(self):
        super().setUp()
        self.standard(a_attrs=image.cros_attrs(10, 0, True), a_blob=STOCK,
                      b_attrs=image.cros_attrs(5, 0, True), b_blob=STOCK)

    def test_try_once_never_writes_either(self):
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH)], self.booted(2))

    def test_partition_flag_cannot_pick_either(self):
        for n in ("1", "2"):
            self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH),
                                 "--partition", n], self.booted(2))

    def test_current_flag_cannot_pick_either(self):
        self.assert_refused(["--try-once", "--kpart", self.write_file("p", PERCH), "--current", "1"],
                            self.booted(2), msg="contradicts")


# ================================================================ retry, keep


@unittest.skipUnless(HAVE_CGPT, "cgpt is not installed")
class RetryAndKeepTest(Base):
    def setUp(self):
        super().setUp()
        self.standard()
        self.orig_b = self.part_bytes(2)
        rc, _, err = self.try_once(PERCH)
        self.assertEqual(rc, 0, err)

    def test_retry_keeps_the_original_backup(self):
        self.firmware_uses_try(2)
        img = os.path.join(self.backup, [f for f in os.listdir(self.backup) if f.endswith(".img")][0])
        meta = img[:-4] + ".json"
        with open(img, "rb") as f:
            first = f.read()
        with open(meta, "rb") as f:
            meta_before = f.read()
        self.assertEqual(first, self.orig_b)
        rc, out, err = self.try_once(PERCH)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("Keeping the earlier backup", out)
        with open(img, "rb") as f:
            self.assertEqual(f.read(), self.orig_b)
        with open(meta, "rb") as f:
            self.assertEqual(f.read(), meta_before)
        self.assertEqual(self.flags(2), (11, 1, 0))

    def test_retry_while_first_try_is_still_pending(self):
        # tries 1 and not yet booted: Perch on p2 is unproven and is the target again
        rc, out, err = self.try_once(PERCH)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.flags(2), (11, 1, 0))

    def test_keep_refused_while_tries_left(self):
        rc, out, err = self.cli(["--keep"], self.booted(1))
        self.assertEqual(rc, 1)
        self.assertIn("has not been tried yet", err)

    def test_keep_refused_without_logs(self):
        self.firmware_uses_try(2)
        before = sha(self.img)
        rc, out, err = self.cli(["--keep"], self.booted(1))
        self.assertEqual(rc, 1)
        self.assertIn("no log showing", err)
        self.assertEqual(sha(self.img), before)

    def test_keep_with_force_without_logs(self):
        self.firmware_uses_try(2)
        rc, out, err = self.cli(["--keep", "--force"], self.booted(1))
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.flags(2), (11, 0, 1))
        self.assertEqual(self.flags(1), (10, 0, 1))
        self.assert_gpt_valid()

    def test_keep_twice_is_harmless(self):
        self.firmware_uses_try(2)
        self.cli(["--keep", "--force"], self.booted(1))
        before = sha(self.img)
        rc, out, err = self.cli(["--keep", "--force"], self.booted(1))
        self.assertEqual(rc, 0)
        self.assertIn("already kept", out)
        self.assertEqual(sha(self.img), before)

    def test_keep_restores_the_priority_the_firmware_cleared(self):
        # after the try the firmware leaves 0/0/0: keep goes one above the other kernels again
        self.firmware_uses_try(2)
        self.assertEqual(self.flags(2), (0, 0, 0))
        rc, out, err = self.cli(["--keep", "--force"], self.booted(1))
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.flags(2), (11, 0, 1))


# ================================================================ logs


@unittest.skipUnless(HAVE_CGPT, "cgpt is not installed")
class LogsTest(Base):
    def setUp(self):
        super().setUp()
        self.standard()
        self.try_once(PERCH)
        self.firmware_uses_try(2)
        self.log_off = self.parts()[2]["size"] * SEC - install.LOG_BYTES

    def write_logs(self, files):
        self.poke(2, self.log_off, log_area(files))

    def test_keep_accepts_menu_ready_log_without_force(self):
        self.write_logs([("perch.log", b"init\nmenu ready\n"), ("dmesg", b"d\n"), ("diag", b"x\n")])
        rc, out, err = self.cli(["--keep"], self.booted(1))
        self.assertEqual(rc, 0, err)
        self.assertIn("Kept.", out)
        self.assertEqual(self.flags(2), (11, 0, 1))
        self.assert_gpt_valid()

    def test_keep_refused_when_log_lacks_menu_ready(self):
        self.write_logs([("perch.log", b"init\nkernel panic\n")])
        before = sha(self.img)
        rc, out, err = self.cli(["--keep"], self.booted(1))
        self.assertEqual(rc, 1)
        self.assertEqual(sha(self.img), before)

    def test_logs_extracts_exactly_the_three_files(self):
        files = {"perch.log": b"menu ready\n", "dmesg": rnd(9, 3000), "diag": b"diag\n"}
        self.write_logs(list(files.items()) + [("evil", b"no")])
        dest = os.path.join(self.tmp, "logs")
        rc, out, err = self.cli(["--logs", dest], self.booted(1))
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(os.listdir(dest)), sorted(files))
        for name, data in files.items():
            with open(os.path.join(dest, name), "rb") as f:
                self.assertEqual(f.read(), data)

    def test_malicious_member_names_write_nothing_outside(self):
        outside = os.path.join(self.tmp, "escape-target")
        self.write_logs([
            ("../escape-target", b"pwned"),
            (outside, b"pwned abs"),
            ("./dmesg", b"dot"),
            ("sub/../../escape-target2", b"pwned"),
            ("perch.log", b"menu ready\n"),
        ])
        dest = os.path.join(self.tmp, "logs")
        before = set(os.listdir(self.tmp))
        rc, out, err = self.cli(["--logs", dest], self.booted(1))
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(os.listdir(dest)), ["perch.log"])
        self.assertFalse(os.path.exists(outside))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "escape-target")))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "escape-target2")))
        self.assertEqual(set(os.listdir(self.tmp)) - before, {"logs"})

    def test_corrupt_log_areas_give_clean_errors(self):
        bodies = {
            "bad length": b"PERCHLOG1\nxyz\n",
            "length too big": b"PERCHLOG1\n%d\n" % (install.LOG_BYTES),
            "not gzip": b"PERCHLOG1\n5\n" + b"hello",
            "gzip not tar": None,
            "empty tar": None,
            "truncated gzip": None,
        }
        for name in bodies:
            with self.subTest(name):
                if name == "gzip not tar":
                    gz = gzip.compress(b"this is not a tar archive" * 50)
                elif name == "empty tar":
                    gz = gzip.compress(tar_bytes([("other", b"x")]))
                elif name == "truncated gzip":
                    gz = gzip.compress(tar_bytes([("perch.log", b"menu ready" * 500)]))[:40]
                else:
                    gz = None
                if gz is not None:
                    head = b"PERCHLOG1\n%d\n" % len(gz)
                    area = (head.ljust(SEC, b"\0") + gz).ljust(install.LOG_BYTES, b"\0")
                else:
                    area = bodies[name].ljust(install.LOG_BYTES, b"\0")
                self.poke(2, self.log_off, area)
                dest = os.path.join(self.tmp, "logs-" + name.replace(" ", "-"))
                rc, out, err = self.cli(["--logs", dest], self.booted(1))
                self.assertEqual(rc, 1)
                self.assertIn("holds no Perch logs", err)
                self.assertNotIn("Traceback", err)
                rc, out, err = self.cli(["--keep"], self.booted(1))
                self.assertEqual(rc, 1)
                self.assertNotIn("Traceback", err)

    def test_corrupt_deflate_stream_in_log_area_is_a_clean_error(self):
        # Regression (fixed): read_logs() catches (ValueError, OSError, EOFError, tarfile.TarError) but
        # gzip.decompress() raises zlib.error for a corrupt deflate body (install.py:452-458).
        # The exception escapes main(), which only catches InstallError and OSError, so the user
        # gets a Python traceback instead of "perch install: ...". Nothing is written, but --logs
        # and --keep both crash.
        body = b"\x1f\x8b\x08\x00" + b"\0" * 6 + b"\xff" * 64
        head = b"PERCHLOG1\n%d\n" % len(body)
        self.poke(2, self.log_off, (head.ljust(SEC, b"\0") + body).ljust(install.LOG_BYTES, b"\0"))
        before = sha(self.img)
        rc, out, err = self.cli(["--logs", os.path.join(self.tmp, "l")], self.booted(1))
        self.assertEqual(rc, 1)
        self.assertEqual(sha(self.img), before)

    def test_stale_logs_from_an_earlier_try_do_not_satisfy_keep(self):
        # Regression (fixed): try_once() clears the log area only if the kpart leaves at least 1 MiB free before
        # it (install.py:414). A new kpart that ends in the band (log start - 1 MiB, log start]
        # leaves the earlier Perch's logs in place. A new, never-started Perch then passes the
        # "menu ready" check of --keep without --force, and the firmware is told to keep it.
        self.write_logs([("perch.log", b"menu ready\n")])   # logs of the first, started Perch
        second = fake_kpart(5 * MiB + 512 * 1024, PERCH_CMD, seed=5)  # 5.5 MiB, log at 6 MiB
        rc, out, err = self.try_once(second)
        self.assertEqual(rc, 0, err)
        self.firmware_uses_try(2)
        rc, out, err = self.cli(["--keep"], self.booted(1))
        self.assertEqual(rc, 1, "keep accepted logs that were left over from the earlier try")


# ================================================================ undo


@unittest.skipUnless(HAVE_CGPT, "cgpt is not installed")
class UndoTest(Base):
    def setUp(self):
        super().setUp()
        self.standard(b_attrs=image.cros_attrs(5, 0, True), b_blob=STOCK)
        self.orig_b = self.part_bytes(2)
        self.orig_flags = self.flags(2)
        rc, _, err = self.try_once(PERCH)
        self.assertEqual(rc, 0, err)

    def test_undo_restores_partition_bytes_and_flags(self):
        self.assertEqual(self.orig_flags, (5, 0, 1))
        rc, out, err = self.cli(["--undo"], self.booted(1))
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.part_bytes(2), self.orig_b)
        self.assertEqual(self.flags(2), (5, 0, 1))
        self.assertEqual(self.flags(1), (10, 0, 1))
        self.assert_gpt_valid()

    def test_undo_refused_when_no_other_successful_partition(self):
        self.cgpt_set(1, 10, 1, 0)           # p1 now only has a try left, not successful
        before = sha(self.img)
        rc, out, err = self.cli(["--undo"], self.booted(1))
        self.assertEqual(rc, 1)
        self.assertIn("no other partition is marked successful", err)
        self.assertEqual(sha(self.img), before)

    def test_undo_refused_when_nothing_else_is_bootable(self):
        self.cgpt_set(1, 0, 0, 0)
        before = sha(self.img)
        rc, out, err = self.cli(["--undo"], self.booted(1))
        self.assertEqual(rc, 1)
        self.assertEqual(sha(self.img), before)

    def test_undo_with_force_when_nothing_else_is_bootable(self):
        self.cgpt_set(1, 0, 0, 0)
        rc, out, err = self.cli(["--undo", "--force"], self.booted(1))
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.part_bytes(2), self.orig_b)
        # the restored p2 is a bootable kernel again, so the firmware has something to start
        self.assertIn("Next Ctrl+D boot: partition 2", out)

    def test_tampered_backup_is_refused_and_changes_nothing(self):
        img = [os.path.join(self.backup, f) for f in os.listdir(self.backup) if f.endswith(".img")][0]
        with open(img, "r+b") as f:
            f.seek(100)
            f.write(b"\x00\x01\x02")
        before = sha(self.img)
        rc, out, err = self.cli(["--undo"], self.booted(1))
        self.assertEqual(rc, 1)
        self.assertIn("does not match its record", err)
        self.assertEqual(sha(self.img), before)

    def test_no_restore_only_switches_perch_off(self):
        perch_bytes = self.part_bytes(2)
        rc, out, err = self.cli(["--undo", "--no-restore"], self.booted(1))
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.flags(2), (0, 0, 0))
        self.assertEqual(self.part_bytes(2), perch_bytes)

    def test_unreadable_backup_record_is_a_clean_error(self):
        # Regression (fixed): undo() calls json.load() on the backup record and reads keys without checking
        # (install.py:499-503). A corrupt record raises json.JSONDecodeError (a ValueError), which
        # main() does not catch, so the user gets a traceback. Nothing is changed before that.
        meta = [os.path.join(self.backup, f) for f in os.listdir(self.backup) if f.endswith(".json")][0]
        with open(meta, "w") as f:
            f.write("{not json")
        before = sha(self.img)
        rc, out, err = self.cli(["--undo"], self.booted(1))
        self.assertEqual(rc, 1)
        self.assertEqual(sha(self.img), before)


# ================================================================ misc


@unittest.skipUnless(HAVE_CGPT, "cgpt is not installed")
class CliGuardTest(Base):
    def test_missing_disk_file_is_a_clean_error(self):
        self.standard()
        cf = os.path.join(self.tmp, "cmdline")
        with open(cf, "w") as f:
            f.write(self.booted(1))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = install.main(["--status", "--disk", os.path.join(self.tmp, "absent.img"),
                               "--cmdline-file", cf])
        self.assertEqual(rc, 1)
        self.assertIn("absent.img", err.getvalue())

    def test_disk_without_gpt_is_a_clean_error(self):
        path = os.path.join(self.tmp, "plain.img")
        with open(path, "wb") as f:
            f.write(b"\0" * (4 * MiB))
        cf = os.path.join(self.tmp, "cmdline")
        with open(cf, "w") as f:
            f.write("x\n")
        errio = io.StringIO()
        with contextlib.redirect_stderr(errio):
            rc = install.main(["--status", "--disk", path, "--cmdline-file", cf])
        self.assertEqual(rc, 1)
        self.assertIn("no GPT", errio.getvalue())

    def test_no_disk_option_as_nonroot_refuses(self):
        self.standard()
        cf = os.path.join(self.tmp, "cmdline")
        with open(cf, "w") as f:
            f.write(self.booted(1))
        errio = io.StringIO()
        with mock.patch.object(install.os, "geteuid", return_value=1000), \
                contextlib.redirect_stderr(errio):
            rc = install.main(["--status", "--cmdline-file", cf])
        self.assertEqual(rc, 1)
        self.assertIn("needs root", errio.getvalue())


if __name__ == "__main__":
    unittest.main()
