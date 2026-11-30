# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Tests for the v0 acceptance helpers: perch/fakefw.py (firmware choice, tries, GPT rewrites, FAT
reading), perch/v0test.py (preseed, command-line edit, layout and snapshot checks, PNG colour count)
and the menu walker of perch/qemutest.py against a scripted console. No QEMU is started.

Run from the project root:  python3 -m unittest discover -s test -p test_v0test.py
Needs cgpt and mkfs.vfat for the GPT and FAT tests (skipped without them)."""

import hashlib
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from perch import fakefw, image, install, qemutest, qmp, v0test  # noqa: E402

HAVE_CGPT = shutil.which("cgpt") is not None
HAVE_MKFS = shutil.which("mkfs.vfat") is not None
KERNEL = image.CROS_KERNEL_GUID
DATA = image.BASIC_DATA_GUID
MiB = 1 << 20
CMD = "root=PARTUUID=%U/PARTNROFF=1 perch.kpart=%U console=tty1"


def fake_kpart(total, cmdline, seed=0):
    """A kernel partition laid out the way install.parse_kpart reads it. Not signed."""
    kb, ps, load = 0x1000, 0x1000, 0x100000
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


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="v0t")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def path(self, name):
        return os.path.join(self.dir, name)

    def write(self, name, data):
        p = self.path(name)
        with open(p, "wb") as f:
            f.write(data)
        return p


def kern_image(path, slots, data=None):
    """slots: list of (name, priority, tries, successful). Each kernel partition holds a fake kpart
    (or the bytes given). Returns the path."""
    parts = []
    start = 2048
    for i, (name, prio, tries, succ) in enumerate(slots):
        blob = fake_kpart(MiB, CMD, seed=i + 1)
        dp = os.path.join(os.path.dirname(path), "kp-%s.bin" % name)
        with open(dp, "wb") as f:
            f.write(blob)
        parts.append({"name": name, "type": KERNEL, "guid": "0000000%d-AAAA-4BBB-8CCC-00000000000%d" % (i, i),
                      "start": start, "size": 2048, "attrs": image.cros_attrs(prio, tries, succ),
                      "data": dp})
        start += 2048
    image.write_gpt_image(path, parts, 16 * MiB)
    return path


class FakeFWChoice(Tmp):
    def test_choice_is_highest_priority_then_lower_number(self):
        p = kern_image(self.path("d.img"), [("A", 2, 1, 0), ("B", 5, 0, 1), ("C", 5, 1, 0)])
        s = fakefw.choose(p)
        self.assertEqual(s.name, "B")  # priority 5 ties with C; B is the lower number

    def test_unbootable_partitions_are_skipped(self):
        # priority 0, or not successful with no tries left, can never be chosen
        p = kern_image(self.path("d.img"), [("A", 0, 0, 1), ("B", 3, 0, 0), ("C", 1, 2, 0)])
        self.assertEqual(fakefw.choose(p).name, "C")

    def test_nothing_bootable_is_a_clear_error(self):
        p = kern_image(self.path("d.img"), [("A", 2, 0, 0), ("B", 0, 3, 1)])
        with self.assertRaises(fakefw.FakeFWError) as cm:
            fakefw.boot(p, self.path("work"))
        self.assertIn("nothing bootable", str(cm.exception))
        self.assertIn("p1 (priority 2, tries 0, successful 0)", str(cm.exception))


class FakeFWTries(Tmp):
    def setUp(self):
        super().setUp()
        self.img = kern_image(self.path("d.img"), [("A", 2, 3, 0), ("B", 1, 0, 1)])
        # boot() reads the kernel out of the kpart; the signed-kpart extraction is tested
        # separately (it needs lz4 and the kernel tools), so it is replaced here
        patcher = mock.patch.object(fakefw, "extract",
                                    lambda path, slot, work: ("kimg", "initrd", CMD))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_one_try_is_used_per_boot_and_written_to_both_copies(self):
        b = fakefw.boot(self.img, self.path("w"))
        self.assertEqual(b.num, 1)
        s = [x for x in install.Disk(self.img).slots if x.num == 1][0]
        self.assertEqual((s.priority, s.tries, s.successful), (2, 2, 0))
        fakefw.check_gpt(self.img)  # both headers and tables have good CRCs and agree
        fakefw.boot(self.img, self.path("w"))
        fakefw.boot(self.img, self.path("w"))
        s = [x for x in install.Disk(self.img).slots if x.num == 1][0]
        self.assertEqual((s.priority, s.tries, s.successful), (0, 0, 0))  # the last try clears the priority
        # now A has no tries left and B is the one the firmware starts
        self.assertEqual(fakefw.boot(self.img, self.path("w")).num, 2)

    def test_successful_partition_keeps_its_tries(self):
        p = kern_image(self.path("e.img"), [("A", 2, 2, 1)])
        fakefw.boot(p, self.path("w"))
        s = install.Disk(p).slots[0]
        self.assertEqual((s.priority, s.tries, s.successful), (2, 2, 1))

    def test_command_line_gets_partuuid_and_console_in_front(self):
        b = fakefw.boot(self.img, self.path("w"))
        guid = install.Disk(self.img).slot(1).guid.lower()
        self.assertEqual(b.cmdline, "console=ttyAMA0 root=PARTUUID=%s/PARTNROFF=1 perch.kpart=%s console=tty1"
                         % (guid, guid))
        self.assertEqual(b.partuuid, guid)

    @unittest.skipUnless(HAVE_CGPT, "needs cgpt")
    def test_cgpt_reads_the_rewritten_tries(self):
        fakefw.boot(self.img, self.path("w"))
        out = subprocess.run(["cgpt", "show", "-i", "1", "-T", self.img], capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "2")
        out = subprocess.run(["cgpt", "show", "-i", "1", "-P", self.img], capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "2")

    def test_corrupt_backup_is_detected(self):
        fakefw.boot(self.img, self.path("w"))
        size = os.path.getsize(self.img)
        with open(self.img, "r+b") as f:  # wreck the backup entry table
            f.seek(size - 512 - 32 * 512)
            f.write(b"\xff" * 16)
        with self.assertRaises(fakefw.FakeFWError):
            fakefw.check_gpt(self.img)


class GPTRemove(Tmp):
    def test_remove_entry_leaves_a_valid_gpt(self):
        p = kern_image(self.path("d.img"), [("A", 2, 1, 0), ("B", 1, 1, 0)])
        fakefw.rewrite_gpt(p, fakefw.remove_entry(2))
        names = [x["name"] for x in fakefw.check_gpt(p)["parts"]]
        self.assertEqual(names, ["A"])
        if HAVE_CGPT:
            out = subprocess.run(["cgpt", "show", p], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)


class FAT32Build:
    """A tiny FAT32 writer (test only, no mtools): files given as {"dir/name": bytes}."""

    @staticmethod
    def build(path, files, label="PERCH", mib=40):
        subprocess.run(["mkfs.vfat", "-F", "32", "-n", label, "-C", path, str(mib * 1024)],
                       check=True, stdout=subprocess.DEVNULL)
        with open(path, "r+b") as f:
            bs = f.read(512)
            bps = struct.unpack_from("<H", bs, 11)[0]
            spc = bs[13]
            reserved = struct.unpack_from("<H", bs, 14)[0]
            nfats = bs[16]
            fatsz = struct.unpack_from("<I", bs, 36)[0]
            fat_at = reserved * bps
            data_at = fat_at + nfats * fatsz * bps
            cb = spc * bps
            nclusters = (os.path.getsize(path) - data_at) // cb
            fat = bytearray(fatsz * bps)
            struct.pack_into("<I", fat, 0, 0x0FFFFFF8)
            struct.pack_into("<I", fat, 4, 0x0FFFFFFF)
            dirs = {"": {"cluster": 2, "entries": []}}
            nxt = [3]

            def alloc(n):
                first = nxt[0]
                for i in range(n):
                    c = nxt[0] + i
                    struct.pack_into("<I", fat, c * 4, c + 1 if i + 1 < n else 0x0FFFFFFF)
                nxt[0] += n
                return first

            def ensure_dir(d):
                if d in dirs:
                    return
                parent, _, leaf = d.rpartition("/")
                ensure_dir(parent)
                c = alloc(1)
                dirs[d] = {"cluster": c, "entries": []}
                dirs[parent]["entries"].append((leaf, True, c, 0))

            for rel, data in files.items():
                d, _, leaf = rel.rpartition("/")
                ensure_dir(d)
                n = max(1, (len(data) + cb - 1) // cb)
                c = alloc(n)
                f.seek(data_at + (c - 2) * cb)
                f.write(data + b"\0" * (n * cb - len(data)))
                dirs[d]["entries"].append((leaf, False, c, len(data)))
            assert nxt[0] < nclusters
            for fc in range(nfats):
                f.seek(fat_at + fc * fatsz * bps)
                f.write(bytes(fat))
            for d, info in dirs.items():
                raw = bytearray()
                for leaf, is_dir, c, size in info["entries"]:
                    raw += FAT32Build.lfn_entries(leaf)
                    short = (leaf.upper().replace(".", "")[:8].ljust(8) + "   ").encode()
                    e = bytearray(32)
                    e[0:11] = short
                    e[11] = 0x10 if is_dir else 0x20
                    struct.pack_into("<H", e, 20, (c >> 16) & 0xFFFF)
                    struct.pack_into("<H", e, 26, c & 0xFFFF)
                    struct.pack_into("<I", e, 28, size)
                    raw += e
                raw += b"\0" * 32
                f.seek(data_at + (info["cluster"] - 2) * cb)
                f.write(bytes(raw) + b"\0" * (cb - len(raw) if len(raw) < cb else 0))

    @staticmethod
    def lfn_entries(name):
        units = list(name.encode("utf-16-le"))
        chars = [name[i:i + 13] for i in range(0, len(name), 13)]
        out = b""
        for idx in reversed(range(len(chars))):
            e = bytearray(32)
            e[0] = (idx + 1) | (0x40 if idx == len(chars) - 1 else 0)
            e[11] = 0x0F
            seg = chars[idx].encode("utf-16-le")
            seg = seg + b"\0\0" if len(chars[idx]) < 13 else seg
            seg = seg.ljust(26, b"\xff")
            e[1:11] = seg[0:10]
            e[14:26] = seg[10:22]
            e[28:32] = seg[22:26]
            out += bytes(e)
        return out


@unittest.skipUnless(HAVE_MKFS, "needs mkfs.vfat")
class FAT32Reader(Tmp):
    def make(self, files):
        p = self.path("fat.img")
        FAT32Build.build(p, files)
        return p

    def test_reads_long_names_in_subdirectories(self):
        files = {"perch/current": b"tools-0.1.0\n", "perch/tools-0.1.0.sqfs": bytes(range(256)) * 300,
                 "perch/tools-0.1.0.manifest": b"perch-manifest 1\nversion 0.1.0\nend\n"}
        p = self.make(files)
        fat = fakefw.FAT32(p, 0, 40 * 2048)
        self.assertEqual(sorted(fat.listdir("perch")),
                         ["current", "tools-0.1.0.manifest", "tools-0.1.0.sqfs"])
        for name, data in files.items():
            self.assertEqual(fat.read(name), data, name)
        self.assertEqual(v0test.manifest_version(fat.read("perch/tools-0.1.0.manifest").decode()), "0.1.0")

    def test_missing_file_and_file_offset(self):
        p = self.make({"perch/current": b"x\n", "perch/a.sqfs": b"A" * 5000})
        fat = fakefw.FAT32(p, 0, 40 * 2048)
        with self.assertRaises(FileNotFoundError):
            fat.read("perch/nope")
        off = fat.file_offset("perch/a.sqfs", within=1 << 20)
        with open(p, "rb") as f:
            f.seek(off)
            self.assertEqual(f.read(4), b"AAAA")

    def test_damage_changes_the_bundle_hash_only_for_the_bundle(self):
        files = {"perch/current": b"tools-0.1.0\n", "perch/tools-0.1.0.sqfs": b"S" * 70000,
                 "perch/tools-0.1.0.manifest": b"perch-manifest 1\nend\n"}
        p = self.make(files)
        fat = fakefw.FAT32(p, 0, 40 * 2048)
        before = hashlib.sha256(fat.read("perch/tools-0.1.0.sqfs")).hexdigest()
        off = fat.file_offset("perch/tools-0.1.0.sqfs", within=1 << 20)
        with open(p, "r+b") as f:
            f.seek(off)
            d = f.read(64)
            f.seek(off)
            f.write(bytes(b ^ 0xFF for b in d))
        self.assertNotEqual(hashlib.sha256(fat.read("perch/tools-0.1.0.sqfs")).hexdigest(), before)
        self.assertEqual(fat.read("perch/current"), b"tools-0.1.0\n")


class PreseedAndCommandLine(unittest.TestCase):
    def test_preseed_keeps_perch_and_the_iso_and_has_test_values(self):
        text = v0test.preseed_text("rootpw-test", "perch", "userpw-test")
        self.assertIn("d-i partman/unmount_active boolean false", text)
        self.assertIn("select biggest_free", text)
        self.assertNotIn("d-i partman-auto/disk", text)  # that would erase the whole disk
        self.assertIn("passwd/root-password password rootpw-test", text)
        self.assertIn("passwd/username string perch", text)
        self.assertIn("debian-installer/exit/poweroff boolean true", text)
        self.assertNotIn("grub", text)  # no bootloader in the installed system (Perch boots it)

    def test_installer_extras(self):
        e = v0test.installer_extras(8123)
        self.assertIn("preseed/url=http://10.0.2.2:8123/preseed.cfg", e.split())
        self.assertIn("auto=true", e.split())

    def test_edit_puts_extras_before_dashes_and_console_after(self):
        shown = "root=PARTUUID=abc/PARTNROFF=1 ro quiet --- console=tty1"
        new = v0test.edit_cmdline(shown, "auto=true priority=critical")
        self.assertEqual(new, "root=PARTUUID=abc/PARTNROFF=1 ro quiet auto=true priority=critical --- "
                              "console=tty1 console=ttyAMA0")

    def test_edit_without_dashes_is_refused(self):
        with self.assertRaises(ValueError):
            v0test.edit_cmdline("root=/dev/vda1 ro", "auto=true")

    def test_edit_does_not_duplicate_console(self):
        new = v0test.edit_cmdline("ro --- console=ttyAMA0", "auto=true")
        self.assertEqual(new.count("console=ttyAMA0"), 1)

    def test_edit_regex_reads_shown_line(self):
        text = "Command line (empty line keeps it):\r\n  root=x ro --- quiet\r\n> "
        m = re.search(v0test.EDIT_RE, text)
        self.assertEqual(m.group("shown").strip(), "root=x ro --- quiet")


class LayoutAndSnapshot(Tmp):
    @unittest.skipUnless(HAVE_CGPT, "needs cgpt")
    def test_layout_matches_spec_section_1(self):
        usb = kern_image(self.path("usb.img"), [("PERCH-KERN", 15, 0, 1)])
        # rebuild with the real Perch names and sizes
        parts = [
            {"name": "PERCH-KERN", "type": KERNEL, "guid": "1" * 8 + "-0000-4000-8000-000000000001",
             "start": 2048, "size": 2048, "attrs": image.cros_attrs(15, 0, True),
             "data": self.write("k.bin", fake_kpart(MiB, CMD))},
            {"name": "PERCH", "type": DATA, "guid": "1" * 8 + "-0000-4000-8000-000000000002",
             "start": 4096, "size": 4096, "data": self.write("p.bin", b"P" * 1000)},
            {"name": "DEBIAN-ISO", "type": DATA, "guid": "1" * 8 + "-0000-4000-8000-000000000003",
             "start": 8192, "size": 2048, "data": self.write("i.bin", b"I" * 1000)},
        ]
        image.write_gpt_image(usb, parts, 32 * MiB)
        good = self.path("int.img")
        ints = [
            {"name": "PERCH-KERN-A", "type": KERNEL, "guid": "2" * 8 + "-0000-4000-8000-000000000001",
             "start": 2048, "size": 2048, "attrs": image.cros_attrs(2, 0, True)},
            {"name": "PERCH-KERN-B", "type": KERNEL, "guid": "2" * 8 + "-0000-4000-8000-000000000002",
             "start": 4096, "size": 2048, "attrs": image.cros_attrs(1, 0, True)},
            {"name": "PERCH", "type": DATA, "guid": "2" * 8 + "-0000-4000-8000-000000000003",
             "start": 6144, "size": 4096},
            {"name": "DEBIAN-ISO", "type": DATA, "guid": "2" * 8 + "-0000-4000-8000-000000000004",
             "start": 10240, "size": 2048},
        ]
        image.write_gpt_image(good, ints, 32 * MiB)
        self.assertEqual(v0test.check_install_layout(good, usb, 0, 0), [])
        self.assertTrue(v0test.check_install_layout(good, usb))  # the real least sizes are far larger
        bad = self.path("bad.img")
        ints[0]["attrs"] = image.cros_attrs(2, 1, False)  # wrong flags for slot A
        image.write_gpt_image(bad, ints, 32 * MiB)
        problems = v0test.check_install_layout(bad, usb, 0, 0)
        self.assertTrue(any("PERCH-KERN-A" in p and "want (2, 0, 1)" in p for p in problems), problems)

    def test_snapshot_diff_reports_changes(self):
        before = {"parts": {"PERCH": {"num": 3, "attrs": 0}}, "sha": {"PERCH-KERN-A": "aa"},
                  "bundle": {"current": "x", "t.sqfs": "y"}}
        same = v0test.diff_snapshots(before, before)
        self.assertEqual(same, [])
        after = {"parts": {"PERCH": {"num": 3, "attrs": 0}}, "sha": {"PERCH-KERN-A": "bb"},
                 "bundle": {"current": "x"}}
        problems = v0test.diff_snapshots(before, after)
        self.assertTrue(any("PERCH-KERN-A" in p for p in problems))
        self.assertTrue(any("t.sqfs" in p for p in problems))


class PNGColours(Tmp):
    def encode(self, w, h, pixels, filt):
        """An 8-bit RGB PNG using one filter type for every row (0, 1 Sub, 2 Up, 4 Paeth-free check)."""
        stride = w * 3
        raw = bytearray()
        prev = bytearray(stride)
        for y in range(h):
            row = bytearray(pixels[y * stride:(y + 1) * stride])
            out = bytearray(stride)
            for i in range(stride):
                if filt == 0:
                    out[i] = row[i]
                elif filt == 1:
                    out[i] = (row[i] - (row[i - 3] if i >= 3 else 0)) & 0xFF
                elif filt == 2:
                    out[i] = (row[i] - prev[i]) & 0xFF
            raw += bytes([filt]) + out
            prev = row

        def chunk(tag, body):
            return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

        png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b""))
        p = self.path("s%d.png" % filt)
        with open(p, "wb") as f:
            f.write(png)
        return p

    def test_counts_colours_for_each_filter(self):
        w, h = 16, 8
        px = bytearray()
        for y in range(h):
            for x in range(w):
                px += bytes([x * 15, y * 30, (x + y) & 0xFF])
        for filt in (0, 1, 2):
            p = self.encode(w, h, px, filt)
            self.assertEqual(v0test.png_colors(p, step=1), w * h, "filter %d" % filt)

    def test_flat_screen_has_one_colour(self):
        p = self.encode(10, 10, bytes([7, 7, 7]) * 100, 0)
        self.assertEqual(v0test.png_colors(p), 1)

    def test_qmp_png_writer_round_trip(self):
        ppm = self.path("a.ppm")
        with open(ppm, "wb") as f:
            f.write(b"P6\n4 2\n255\n" + bytes(range(24)))
        png = self.path("a.png")
        qmp.ppm_to_png(ppm, png)
        self.assertEqual(v0test.png_colors(png, step=1), 8)


class MenuWalker(unittest.TestCase):
    """qemutest's walker against a scripted console: the views are keyed by the key typed."""

    VIEWS = {
        "": "  1) Debian 13\n  2) Install Debian 13\n  m) More...\n  m2) Other systems >\nChoose: ",
        "m": "  d) Rescue (Debian installer)\n  i) Information\n  t) Test options\n  p) Power off\n  0) back\nChoose: ",
        "i": "  3) Kernel partition vdb3\n  4) Perch itself\nPress Enter to return to the menu.",
        "t": "  5) Perch self-test\n  0) back\nChoose: ",
        "m2": "  6) Old system\n  0) back\nChoose: ",
        "p": "Powering off\n",
    }

    class Con:
        def __init__(self, views):
            self.views = views
            self.stack = [""]
            self.buf = views[""]
            self.sent = []

        def send(self, text):
            key = text.strip()
            self.sent.append(key)
            if key == "0" or (key == "" and self.stack[-1] == "i"):
                self.stack.pop()
                self.buf += self.views[self.stack[-1]]
            else:
                self.stack.append(key)
                self.buf += self.views[key]

        def wait_for(self, pattern, timeout, start=0):
            return re.compile(pattern).search(self.buf, start)

    def test_walk_collects_every_numbered_entry_and_goes_back(self):
        con = self.Con(self.VIEWS)
        with mock.patch.object(qemutest, "MENU_SETTLE", 0):
            menu = con.buf
            entries, pos = qemutest.collect_entries(con, menu, len(menu))
        titles = dict(entries)
        self.assertEqual(sorted(titles), ["1", "2", "3", "4", "5", "6"])
        self.assertIn("Kernel partition vdb3", titles["3"])
        self.assertEqual(con.stack, [""], "back to the main view")

    def test_power_off_goes_through_more(self):
        con = self.Con(self.VIEWS)
        with mock.patch.object(qemutest, "MENU_SETTLE", 0):
            qemutest.power_off(con, len(con.buf))
        self.assertEqual(con.sent[-2:], ["m", "p"])


class HandoverChoice(unittest.TestCase):
    PAGE = ("  == Install Debian 13 ==\r\n  1) Install\r\n  2) Graphical install\r\n  m1) Advanced options >\r\n"
            "  47) Install with speech synthesis\r\n  0) back\r\nChoose: ")

    def test_the_text_installer_is_chosen(self):
        entries = [(e.group(1), e.group(2)) for e in qemutest.MENU_ENTRY.finditer(self.PAGE)]
        self.assertEqual(v0test.find_entry(entries, v0test.TEXT_INSTALLER), ("1", "Install"))
        self.assertEqual(v0test.find_entry([("5", "Install  [Debian 13.8.0 arm64 n on sda3]")],
                                           v0test.TEXT_INSTALLER)[0], "5")


class CoreTier(Tmp):
    def test_parts_are_the_unit_tests_and_the_core_stages(self):
        parts = v0test.core_parts("/img", "/work")
        self.assertEqual([n for n, _c in parts], ["unit tests", "usb", "handover", "install+internal"])
        self.assertIn("discover", parts[0][1])
        self.assertEqual(parts[2][1][-2:], ["--stage", "handover"])
        self.assertEqual(parts[3][1][-4:], ["--stage", "install", "--stage", "internal"])
        works = [c[c.index("--work-dir") + 1] for _n, c in parts[1:]]
        self.assertEqual(len(set(works)), 3, "each group has disks of its own")

    def test_a_failed_part_fails_the_run_and_the_others_still_report(self):
        ok = [sys.executable, "-c", "print('3 of 3 checks passed')"]
        bad = [sys.executable, "-c", "import sys; print('FAILED (failures=1)'); sys.exit(1)"]
        self.assertEqual(v0test.run_parts([("a", ok)], self.path("w")), 0)
        self.assertEqual(v0test.run_parts([("a", ok), ("b c", bad)], self.path("w")), 1)
        self.assertTrue(os.path.exists(self.path("w/b-c.log")))


class InstallerLayout(Tmp):
    """Disks made with the names of the v0 layout: the stick's installers and the internal disk's (no cgpt needed)."""

    def make(self, name, parts):
        """parts: (name, type, sectors, attrs or None) in order; the partitions follow one another."""
        out, start = [], 2048
        for i, (pn, typ, size, attrs) in enumerate(parts):
            d = {"name": pn, "type": typ, "guid": "%08x-0000-4000-8000-%012x" % (0x7000 + i, i + 1),
                 "start": start, "size": size}
            if attrs is not None:
                d["attrs"] = attrs
            out.append(d)
            start += size
        p = self.path(name)
        image.write_gpt_image(p, out, 64 * MiB)
        return p

    def stick(self, name, isos):
        """A stick with PERCH-KERN, PERCH and the installers isos (sizes: 2048, 4096, then 1024 each)."""
        parts = [("PERCH-KERN", KERNEL, 2048, None), ("PERCH", DATA, 4096, None)]
        parts += [(n, DATA, 1024, None) for n in isos]
        return self.make(name, parts)

    def internal(self, name, isos):
        """The internal disk after Install Perch: the two kernels (A=2/0/1, B=1/0/1), PERCH and the installers."""
        parts = [("PERCH-KERN-A", KERNEL, 2048, image.cros_attrs(2, 0, 1)),
                 ("PERCH-KERN-B", KERNEL, 2048, image.cros_attrs(1, 0, 1)), ("PERCH", DATA, 4096, None)]
        parts += [(n, DATA, 1024, None) for n in isos]
        return self.make(name, parts)

    def test_iso_partitions_in_gpt_order(self):
        p = self.stick("s.img", ["PERCH-ISO-2", "DEBIAN-ISO", "PERCH-ISO"])
        self.assertEqual(v0test.iso_partitions(p), ["PERCH-ISO-2", "DEBIAN-ISO", "PERCH-ISO"])
        self.assertTrue(v0test.has_installer(p))

    def test_other_names_are_not_installers(self):
        p = self.make("n.img", [("PERCH-KERN", KERNEL, 2048, None), ("PERCH", DATA, 4096, None),
                                ("PERCH-ISOX", DATA, 1024, None), ("DEBIAN-ISO-OLD", DATA, 1024, None)])
        self.assertEqual(v0test.iso_partitions(p), [])
        self.assertFalse(v0test.has_installer(p))

    def test_perch_iso_alone_is_an_installer(self):
        p = self.stick("p.img", ["PERCH-ISO"])
        self.assertEqual(v0test.iso_partitions(p), ["PERCH-ISO"])
        self.assertTrue(v0test.has_installer(p))

    def test_layout_with_perch_alone(self):
        usb = self.stick("u.img", [])
        good = self.internal("i.img", [])
        self.assertEqual(v0test.check_install_layout(good, usb, 0, 0, iso=None), [])
        # a stick without installers expects none by default either
        self.assertEqual(v0test.check_install_layout(good, usb, 0, 0), [])
        # with a stick's installer, Perch alone is wrong when the default is DEBIAN-ISO
        usb_iso = self.stick("u2.img", ["DEBIAN-ISO"])
        self.assertEqual(v0test.check_install_layout(good, usb_iso, 0, 0, iso=None), [])
        self.assertTrue(v0test.check_install_layout(good, usb_iso, 0, 0))

    def test_layout_with_several_installers_on_the_stick(self):
        usb = self.stick("u.img", ["DEBIAN-ISO", "PERCH-ISO", "PERCH-ISO-2"])
        good = self.internal("i.img", ["PERCH-ISO-2"])
        self.assertEqual(v0test.check_install_layout(good, usb, 0, 0, iso="PERCH-ISO-2"), [])
        problems = v0test.check_install_layout(good, usb, 0, 0, iso="PERCH-ISO")
        self.assertTrue(problems, "PERCH-ISO is not on the internal disk")

    def test_installer_size_is_checked(self):
        usb = self.stick("u.img", ["PERCH-ISO-2"])
        bad = self.make("b.img", [("PERCH-KERN-A", KERNEL, 2048, image.cros_attrs(2, 0, 1)),
                                  ("PERCH-KERN-B", KERNEL, 2048, image.cros_attrs(1, 0, 1)),
                                  ("PERCH", DATA, 4096, None), ("PERCH-ISO-2", DATA, 2048, None)])
        problems = v0test.check_install_layout(bad, usb, 0, 0, iso="PERCH-ISO-2")
        self.assertTrue(any("PERCH-ISO-2" in p and "2048 sectors, want 1024" in p for p in problems), problems)


QUESTION = ("Choose what to install on /dev/vda:\n"
            "  1) Perch with the Debian 13.8.0 netinst installer (default)\n"
            "  2) Perch only\n"
            "Choose by number [1]: ")
QUESTION_TOO_LARGE = ("Choose what to install on /dev/vda:\r\n"
                      "  Too large for this disk:\r\n"
                      "    Debian 13.8.0 netinst installer\r\n"
                      "  1) Perch only (default)\r\n"
                      "Choose by number [1]: ")


class InstallQuestion(unittest.TestCase):
    def test_default_is_the_debian_installer(self):
        default, options, too_large = v0test.parse_install_question(QUESTION)
        self.assertEqual(default, "DEBIAN-ISO")
        self.assertEqual(options, [("1", "Perch with the Debian 13.8.0 netinst installer (default)"),
                                   ("2", "Perch only")])
        self.assertEqual(too_large, [])

    def test_default_is_perch_only_when_the_installer_is_too_large(self):
        default, options, too_large = v0test.parse_install_question(QUESTION_TOO_LARGE)
        self.assertIsNone(default)
        self.assertEqual(options, [("1", "Perch only (default)")])
        self.assertEqual(too_large, ["Debian 13.8.0 netinst installer"])

    def test_a_question_without_default_is_refused(self):
        with self.assertRaises(ValueError):
            v0test.parse_install_question("  1) Perch only\nChoose by number [1]: ")


class BuiltInRows(unittest.TestCase):
    def test_rows_under_built_in(self):
        view = ("  1) Debian 13\nBuilt in\n  2) Install Debian 13  (m1: more)\n"
                "  3) Install Other 2.0  (m2: more)\n  m) More...\nChoose: ")
        self.assertEqual(v0test.built_in_rows(view), ["2) Install Debian 13  (m1: more)",
                                                      "3) Install Other 2.0  (m2: more)"])

    def test_an_installer_without_a_submenu_counts(self):
        view = "Built in\r\n  2) Install Debian 13  (m1: more)\r\n  8) Install Other 2.0\r\n  m) More...\r\n"
        self.assertEqual(len(v0test.built_in_rows(view)), 2)

    def test_no_built_in_heading_no_rows(self):
        self.assertEqual(v0test.built_in_rows("  1) Debian 13\n  m) More...\nChoose: "), [])


class UsbMenuKeys(unittest.TestCase):
    def test_zero_and_one_installer_keep_the_old_sequences(self):
        self.assertEqual(v0test.usb_menu_keys(0, False), ["down", "ret", "down", "down"])
        self.assertEqual(v0test.usb_menu_keys(1, True), ["down", "down", "ret", "down", "down", "down"])

    def test_each_installer_is_one_row_more_above_more_only(self):
        self.assertEqual(v0test.usb_menu_keys(3, True), ["down"] * 4 + ["ret"] + ["down"] * 3)
        self.assertEqual(v0test.usb_menu_keys(1, False), ["down", "down", "ret", "down", "down"])


class RunSettings(Tmp):
    def test_internal_mib_sets_the_size_of_the_blank_disk(self):
        img = self.write("p.img", b"stick")
        r = v0test.Run(self.path("w"), img, None, 4.0, internal_mib=100)
        v0test.prepare_disks(r)
        self.assertEqual(os.path.getsize(r.internal), 100 << 20)
        self.assertEqual(os.path.getsize(r.usb), 5)

    def test_default_internal_disk_is_32_gib(self):
        r = v0test.Run(self.path("w"), self.write("p.img", b"x"), None, 4.0)
        self.assertEqual(r.internal_bytes, 32 << 30)
        self.assertIsNone(r.internal_mib)


class MediaCheck(unittest.TestCase):
    def test_the_network_question_passes_and_media_errors_fail(self):
        self.assertIsNotNone(re.search(v0test.MEDIA_OK, "Configure the network"))
        self.assertIsNotNone(re.search(v0test.MEDIA_OK, "Please enter the hostname for this system"))
        for text in ("No device for installation media", "Load drivers from removable media",
                     "Detect and mount installation media: failed"):
            self.assertIsNone(re.search(v0test.MEDIA_OK, text), text)
            self.assertIsNotNone(re.search(v0test.MEDIA_FAIL, text), text)


if __name__ == "__main__":
    unittest.main()
