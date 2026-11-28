# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""The pure-Python FAT32 writer and reader (perch/fat.py). fsck.vfat -n must report no errors on
every volume written; long names, multi-cluster files, directories larger than a cluster and empty
directories must round-trip.

Run from the project root:  python3 -m unittest discover -s test -p test_fat.py
"""

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from perch import fakefw, fat  # noqa: E402

FSCK = shutil.which("fsck.vfat") or "/usr/sbin/fsck.vfat"


class FatTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="perch-fat-")
        self.img = os.path.join(self.dir, "volume.img")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def fsck(self, path):
        if not os.path.exists(FSCK):
            self.skipTest("fsck.vfat is not installed")
        r = subprocess.run([FSCK, "-n", path], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_round_trip_with_long_names_and_fsck(self):
        big = os.path.join(self.dir, "big.sqfs")
        blob = os.urandom(3 * 1024 * 1024 + 123)
        with open(big, "wb") as f:
            f.write(blob)
        files = {
            "perch-tools-0.0.1.manifest": b"perch-manifest 1\nversion 0.0.1\nend\n",
            "perch/current": b"tools-0.0.1\n",
            "perch/tools-0.0.1.sqfs": big,
            "perch/logs/": None,
            "empty": None,
            "trees/debian/mt8183-kukui-jacuzzi-kappa.dtb": b"\xd0\x0d\xfe\xed" + b"x" * 300,
            "Mixed Case.txt": b"case",
            "README": b"plain 8.3",
            "a.b.c.tar": b"dots",
            "zero.bin": b"",
        }
        for i in range(120):
            files["many/file-number-%03d-with-a-long-name.txt" % i] = b"%d" % i
        fat.make_fat32(self.img, 128 << 20, "PERCH", files, mtime=0)
        self.fsck(self.img)
        got = fat.read_fat32(self.img)
        self.assertEqual(got["perch-tools-0.0.1.manifest"], files["perch-tools-0.0.1.manifest"])
        self.assertEqual(got["perch/current"], b"tools-0.0.1\n")
        self.assertEqual(got["perch/tools-0.0.1.sqfs"], blob)
        self.assertIsNone(got["perch/logs"])
        self.assertIsNone(got["empty"])
        self.assertEqual(got["trees/debian/mt8183-kukui-jacuzzi-kappa.dtb"],
                         files["trees/debian/mt8183-kukui-jacuzzi-kappa.dtb"])
        self.assertEqual(got["Mixed Case.txt"], b"case")
        self.assertEqual(got["README"], b"plain 8.3")
        self.assertEqual(got["a.b.c.tar"], b"dots")
        self.assertEqual(got["zero.bin"], b"")
        for i in (0, 57, 119):
            self.assertEqual(got["many/file-number-%03d-with-a-long-name.txt" % i], b"%d" % i)
        self.assertEqual(len([k for k in got if k.startswith("many/")]), 120)
        self.assertNotIn("", got)

    def test_directory_larger_than_one_cluster(self):
        # with 512-byte clusters a directory of 200 long names needs several clusters
        files = {"d/name-%04d-a-long-enough-name.txt" % i: b"x" for i in range(200)}
        fat.make_fat32(self.img, 64 << 20, "BIG", files, sectors_per_cluster=1)
        self.fsck(self.img)
        got = fat.read_fat32(self.img)
        self.assertEqual(sum(1 for k in got if k.startswith("d/")), 200)

    def test_empty_directories_only(self):
        fat.make_fat32(self.img, 64 << 20, "EMPTY", {"a": None, "a/b": None, "c/d/e": None})
        self.fsck(self.img)
        got = fat.read_fat32(self.img)
        self.assertEqual(got, {"a": None, "a/b": None, "c": None, "c/d": None, "c/d/e": None})

    def test_short_names_are_kept_and_aliases_are_unique(self):
        files = {"LONG NAME ONE.txt": b"1", "long name two.txt": b"2", "longnameone.txt": b"3",
                 "LONGNA~1.TXT": b"4"}
        fat.make_fat32(self.img, 64 << 20, "ALIAS", files)
        self.fsck(self.img)
        got = fat.read_fat32(self.img)
        self.assertEqual(got, {"LONG NAME ONE.txt": b"1", "long name two.txt": b"2",
                               "longnameone.txt": b"3", "LONGNA~1.TXT": b"4"})

    def test_same_names_with_other_case_are_refused(self):
        with self.assertRaises(ValueError):
            fat.make_fat32(self.img, 64 << 20, "X", {"a.txt": b"1", "A.TXT": b"2"})

    def test_file_where_a_directory_is_needed_is_refused(self):
        with self.assertRaises(ValueError):
            fat.make_fat32(self.img, 64 << 20, "X", {"a": b"1", "a/b": b"2"})

    def test_too_small_is_refused(self):
        with self.assertRaises(ValueError):
            fat.make_fat32(self.img, 8 << 20, "SMALL", {})

    def test_too_many_files_for_the_volume_is_refused(self):
        with self.assertRaises(ValueError):
            fat.make_fat32(self.img, 33 << 20, "FULL", {"big": b"x" * (40 << 20)})

    def test_bad_label_is_refused(self):
        with self.assertRaises(ValueError):
            fat.make_fat32(self.img, 64 << 20, "THIS LABEL IS TOO LONG", {})
        with self.assertRaises(ValueError):
            fat.make_fat32(self.img, 64 << 20, "bad/label", {})

    def test_bad_names_are_refused(self):
        for bad in ("a/../b", "x:y", "", "./x"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    fat.make_fat32(self.img, 64 << 20, "X", {bad: b"1"})

    def test_label_and_layout_are_in_the_boot_sector(self):
        fat.make_fat32(self.img, 128 << 20, "PERCH", {"f": b"1"}, volume_id=0x1234ABCD)
        with open(self.img, "rb") as f:
            boot = f.read(512)
            fs = f.read(512)
        self.assertEqual(boot[82:90], b"FAT32   ")
        self.assertEqual(boot[71:82], b"PERCH      ")
        self.assertEqual(struct.unpack_from("<I", boot, 67)[0], 0x1234ABCD)
        self.assertEqual(boot[510:512], b"\x55\xAA")
        self.assertEqual(struct.unpack_from("<I", fs, 0)[0], 0x41615252)
        self.assertEqual(struct.unpack_from("<I", fs, 484)[0], 0x61417272)
        self.assertEqual(boot[66], 0x29)
        self.assertEqual(struct.unpack_from("<H", boot, 17)[0], 0)  # root entries (unused in FAT32)
        self.assertEqual(boot[16], 2)                              # two FATs

    def test_deterministic(self):
        files = {"a/b.txt": b"hello", "c": None, "long name here.dat": b"zz" * 1000}
        fat.make_fat32(self.img, 64 << 20, "SAME", files, volume_id=7, mtime=1700000000)
        other = os.path.join(self.dir, "other.img")
        fat.make_fat32(other, 64 << 20, "SAME", files, volume_id=7, mtime=1700000000)
        with open(self.img, "rb") as a, open(other, "rb") as b:
            self.assertEqual(a.read(), b.read())

    def test_size_is_exact(self):
        fat.make_fat32(self.img, 128 << 20, "PERCH", {"x": b"1"})
        self.assertEqual(os.path.getsize(self.img), 128 << 20)


    def test_small_volumes_are_fat16_and_read_back(self):
        files = {"perch/current": b"tools-1\n", "perch/a long file name.manifest": b"m" * 5000,
                 "perch/logs": None, "big.bin": bytes(range(256)) * 9000, "empty": b""}
        fat.make_volume(self.img, 16 << 20, "PERCH", files, mtime=0)
        with open(self.img, "rb") as f:
            boot = f.read(512)
        self.assertEqual(boot[54:62], b"FAT16   ")
        got = fat.read_fat32(self.img)
        for name, data in files.items():
            self.assertEqual(got[name], data, name)
        view = fakefw.FAT32(self.img, 0, (16 << 20) // 512)
        self.assertEqual(view.read("perch/a long file name.manifest"), b"m" * 5000)
        self.assertEqual(view.read("big.bin"), files["big.bin"])
        self.assertIn("current", view.listdir("perch"))
        if shutil.which("fsck.fat"):
            r = subprocess.run(["fsck.fat", "-n", self.img], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_make_volume_keeps_fat32_for_large_volumes(self):
        fat.make_volume(self.img, 128 << 20, "PERCH", {"x": b"1"})
        with open(self.img, "rb") as f:
            self.assertEqual(f.read(512)[82:90], b"FAT32   ")


if __name__ == "__main__":
    unittest.main()
