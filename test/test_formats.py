# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for perch's pure-Python format code: cpio, GPT/FIT images, DTB reader, Debian packages.

Run from the project root:  python3 -m unittest discover -s test
Host tools (cgpt, mkimage, dtc, dpkg) are optional; tests needing one are skipped without it.
Nothing here needs root or network; temporary files live in tempfile directories."""

import io
import lzma
import os
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import uuid
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from perch import cpio, debs, fdt, image  # noqa: E402


def have(tool):
    return shutil.which(tool) is not None


def align4(n):
    return (n + 3) & ~3


def parse_newc(blob):
    """Independent newc reader. Returns (entries, trailer, end) and checks 4-byte alignment."""
    entries, pos = [], 0
    while True:
        if blob[pos:pos + 6] != b"070701":
            raise AssertionError("bad cpio magic at offset %d" % pos)
        f = [int(blob[pos + 6 + 8 * i:pos + 14 + 8 * i], 16) for i in range(13)]
        ino, mode, uid, gid, nlink, mtime, filesize, dmaj, dmin, rmaj, rmin, namesize, check = f
        pos += 110
        raw_name = blob[pos:pos + namesize]
        if not raw_name.endswith(b"\0"):
            raise AssertionError("name not NUL terminated at %d" % pos)
        name = raw_name[:-1].decode()
        pos = align4(pos + namesize)
        data_off = pos
        data = blob[pos:pos + filesize]
        pos = align4(pos + filesize)
        ent = dict(name=name, ino=ino, mode=mode, uid=uid, gid=gid, nlink=nlink, mtime=mtime,
                   size=filesize, rdev=(rmaj, rmin), data=data, data_off=data_off,
                   devmajor=dmaj, devminor=dmin, check=check)
        if name == "TRAILER!!!":
            return entries, ent, pos
        entries.append(ent)


class CpioTests(unittest.TestCase):
    def build(self):
        ir = cpio.Initramfs(mtime=1700000000)
        ir.mkdir("etc", 0o750)
        ir.file("etc/motd", b"hello\n", 0o644)          # 6 bytes: not a multiple of 4
        ir.file("init", b"#!/bin/sh\n", 0o755)           # 10 bytes
        ir.symlink("bin/sh", "busybox")
        ir.chardev("dev/console", 5, 1, 0o600)
        ir.file("a/b/c/deep.bin", b"xyz", 0o600)         # 3 bytes
        return ir, ir.to_cpio()

    def setUp(self):
        self.ir, self.blob = self.build()
        self.entries, self.trailer, self.end = parse_newc(self.blob)
        self.by_name = {e["name"]: e for e in self.entries}

    def test_names_are_exactly_the_tree(self):
        self.assertEqual(
            set(self.by_name),
            {"a", "a/b", "a/b/c", "a/b/c/deep.bin", "bin", "bin/sh", "dev", "dev/console",
             "etc", "etc/motd", "init"})

    def test_modes(self):
        e = self.by_name
        self.assertTrue(stat.S_ISDIR(e["etc"]["mode"]))
        self.assertEqual(stat.S_IMODE(e["etc"]["mode"]), 0o750)
        self.assertTrue(stat.S_ISREG(e["init"]["mode"]))
        self.assertEqual(stat.S_IMODE(e["init"]["mode"]), 0o755)
        self.assertEqual(stat.S_IMODE(e["a/b/c/deep.bin"]["mode"]), 0o600)
        self.assertTrue(stat.S_ISLNK(e["bin/sh"]["mode"]))
        self.assertTrue(stat.S_ISCHR(e["dev/console"]["mode"]))
        self.assertEqual(stat.S_IMODE(e["dev/console"]["mode"]), 0o600)

    def test_file_data_and_symlink_target(self):
        self.assertEqual(self.by_name["etc/motd"]["data"], b"hello\n")
        self.assertEqual(self.by_name["etc/motd"]["size"], 6)
        self.assertEqual(self.by_name["init"]["data"], b"#!/bin/sh\n")
        # newc stores the symlink target without a terminating NUL
        self.assertEqual(self.by_name["bin/sh"]["data"], b"busybox")
        self.assertEqual(self.by_name["bin/sh"]["size"], 7)

    def test_char_device_major_minor(self):
        dev = self.by_name["dev/console"]
        self.assertEqual(dev["rdev"], (5, 1))
        self.assertEqual(dev["size"], 0)

    def test_parent_directories_created(self):
        for d in ("a", "a/b", "a/b/c", "bin", "dev"):
            self.assertTrue(stat.S_ISDIR(self.by_name[d]["mode"]), d)
            self.assertEqual(stat.S_IMODE(self.by_name[d]["mode"]), 0o755, d)

    def test_parents_sort_before_children(self):
        names = [e["name"] for e in self.entries]
        self.assertLess(names.index("a"), names.index("a/b"))
        self.assertLess(names.index("a/b/c"), names.index("a/b/c/deep.bin"))

    def test_padding_and_block_size(self):
        # parse_newc asserts 4-byte alignment of every name and data field
        for e in self.entries:
            self.assertEqual(e["data_off"] % 4, 0, e["name"])
        self.assertEqual(len(self.blob) % 512, 0)
        self.assertLess(len(self.blob) - self.end, 512)
        self.assertEqual(self.blob[self.end:], b"\0" * (len(self.blob) - self.end))

    def test_trailer(self):
        self.assertEqual(self.trailer["name"], "TRAILER!!!")
        self.assertEqual(self.trailer["size"], 0)
        self.assertEqual(self.trailer["mode"], 0)
        self.assertEqual(self.trailer["nlink"], 1)
        self.assertNotIn("TRAILER!!!", [e["name"] for e in self.entries])

    def test_header_fields(self):
        self.assertEqual(self.by_name["etc/motd"]["mtime"], 1700000000)
        self.assertEqual(self.by_name["etc"]["nlink"], 2)
        self.assertEqual(self.by_name["etc/motd"]["nlink"], 1)
        self.assertEqual(self.by_name["etc/motd"]["check"], 0)
        inos = [e["ino"] for e in self.entries]
        self.assertEqual(len(set(inos)), len(inos))

    def test_deterministic_and_overwrite(self):
        self.assertEqual(self.build()[1], self.blob)
        ir = cpio.Initramfs()
        ir.file("x", b"1")
        ir.file("x", b"22")
        entries, _t, _e = parse_newc(ir.to_cpio())
        self.assertEqual([(e["name"], e["data"]) for e in entries], [("x", b"22")])

    def test_empty_archive_is_just_trailer(self):
        blob = cpio.Initramfs().to_cpio()
        entries, trailer, end = parse_newc(blob)
        self.assertEqual(entries, [])
        self.assertEqual(trailer["name"], "TRAILER!!!")
        self.assertEqual(len(blob), 512)

    def test_xz_for_kernel_roundtrip_and_crc32(self):
        xz = cpio.xz_for_kernel(self.blob)
        self.assertEqual(lzma.decompress(xz), self.blob)
        # XZ stream header: 6 magic bytes, 2 flag bytes; low nibble of flags[1] is the check type
        self.assertEqual(xz[:6], b"\xfd7zXZ\x00")
        self.assertEqual(xz[7] & 0x0F, lzma.CHECK_CRC32)

    def test_xz_corruption_is_detected(self):
        xz = bytearray(cpio.xz_for_kernel(self.blob))
        xz[len(xz) // 2] ^= 0xFF
        try:
            out = lzma.decompress(bytes(xz))
        except lzma.LZMAError:
            return
        self.assertNotEqual(out, self.blob)


# ---------------------------------------------------------------- GPT / cros attributes

def read_gpt_header(f, lba):
    f.seek(lba * 512)
    raw = f.read(512)
    (sig, rev, hsize, hcrc, _res, current, backup, first, last, dguid,
     elba, num, esize, ecrc) = struct.unpack_from("<8sIII4sQQQQ16sQIII", raw, 0)
    zeroed = bytearray(raw[:hsize])
    zeroed[16:20] = b"\0" * 4
    return dict(raw=raw, sig=sig, rev=rev, hsize=hsize, hcrc=hcrc, crc_ok=zlib.crc32(zeroed) == hcrc,
                current=current, backup=backup, first=first, last=last,
                guid=uuid.UUID(bytes_le=dguid), entries_lba=elba, num=num, esize=esize,
                entries_crc=ecrc)


def read_gpt_entries(f, hdr):
    f.seek(hdr["entries_lba"] * 512)
    raw = f.read(hdr["num"] * hdr["esize"])
    parts = []
    for i in range(hdr["num"]):
        t, g, first, last, attrs, name = struct.unpack_from("<16s16sQQQ72s", raw, i * 128)
        if t == b"\0" * 16:
            continue
        parts.append(dict(index=i + 1, type=uuid.UUID(bytes_le=t), guid=uuid.UUID(bytes_le=g),
                          start=first, end=last, size=last - first + 1, attrs=attrs,
                          name=name.decode("utf-16-le").rstrip("\0")))
    return raw, parts


class GptTests(unittest.TestCase):
    SIZE = 1 << 20          # 2048 sectors
    NSECT = SIZE // 512

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.kdata = self.dir / "kernel.bin"
        self.kbytes = bytes(range(256)) * 8        # 2048 bytes = 4 sectors
        self.kdata.write_bytes(self.kbytes)
        self.img = str(self.dir / "disk.img")
        self.disk_guid = str(uuid.UUID(int=0x1234))
        self.attrs = image.cros_attrs(5, 3, True)
        parts = [
            {"name": "kernel", "type": image.CROS_KERNEL_GUID, "start": 64, "size": 8,
             "attrs": self.attrs, "guid": str(uuid.UUID(int=0xAB)), "data": str(self.kdata)},
            {"name": "rootfs", "type": image.BASIC_DATA_GUID, "start": 128, "size": 64,
             "guid": str(uuid.UUID(int=0xCD)), "data": None},
        ]
        got = image.write_gpt_image(self.img, parts, self.SIZE, disk_guid=self.disk_guid)
        self.assertEqual(got, self.disk_guid)
        with open(self.img, "rb") as f:
            self.f_bytes = f.read()
            self.prim = read_gpt_header(_BytesFile(self.f_bytes), 1)
            self.bak = read_gpt_header(_BytesFile(self.f_bytes), self.NSECT - 1)
            self.prim_raw, self.parts = read_gpt_entries(_BytesFile(self.f_bytes), self.prim)
            self.bak_raw, _ = read_gpt_entries(_BytesFile(self.f_bytes), self.bak)

    def test_image_size(self):
        self.assertEqual(len(self.f_bytes), self.SIZE)

    def test_protective_mbr(self):
        mbr = self.f_bytes[:512]
        self.assertEqual(mbr[510:512], b"\x55\xaa")
        self.assertEqual(mbr[450], 0xEE)
        first_lba, nsect = struct.unpack_from("<II", mbr, 454)
        self.assertEqual(first_lba, 1)
        self.assertEqual(nsect, self.NSECT - 1)
        self.assertEqual(mbr[446], 0)                       # not bootable
        self.assertEqual(mbr[462:478], b"\0" * 16)          # no other MBR partitions

    def test_primary_header(self):
        p = self.prim
        self.assertEqual(p["sig"], b"EFI PART")
        self.assertEqual(p["rev"], 0x00010000)
        self.assertEqual(p["hsize"], 92)
        self.assertTrue(p["crc_ok"])
        self.assertEqual(p["current"], 1)
        self.assertEqual(p["backup"], self.NSECT - 1)
        self.assertEqual(p["first"], 34)
        self.assertEqual(p["last"], self.NSECT - 34)
        self.assertEqual(p["guid"], uuid.UUID(self.disk_guid))
        self.assertEqual((p["entries_lba"], p["num"], p["esize"]), (2, 128, 128))
        self.assertEqual(p["entries_crc"], zlib.crc32(self.prim_raw))

    def test_backup_header(self):
        b = self.bak
        self.assertEqual(b["sig"], b"EFI PART")
        self.assertTrue(b["crc_ok"])
        self.assertEqual(b["current"], self.NSECT - 1)
        self.assertEqual(b["backup"], 1)
        self.assertEqual(b["entries_lba"], self.NSECT - 1 - 32)
        self.assertEqual(b["first"], 34)
        self.assertEqual(b["last"], self.NSECT - 34)
        self.assertEqual(b["guid"], uuid.UUID(self.disk_guid))
        self.assertEqual(b["entries_crc"], zlib.crc32(self.bak_raw))

    def test_backup_entries_equal_primary(self):
        self.assertEqual(self.bak_raw, self.prim_raw)

    def test_entries(self):
        self.assertEqual(len(self.parts), 2)
        k, r = self.parts
        self.assertEqual(k["type"], uuid.UUID(image.CROS_KERNEL_GUID))
        self.assertEqual(k["guid"], uuid.UUID(int=0xAB))
        self.assertEqual((k["start"], k["end"], k["name"]), (64, 71, "kernel"))
        self.assertEqual(k["attrs"], self.attrs)
        self.assertEqual(r["type"], uuid.UUID(image.BASIC_DATA_GUID))
        self.assertEqual((r["start"], r["end"], r["name"]), (128, 191, "rootfs"))
        self.assertEqual(r["attrs"], 0)

    def test_partition_data_at_offset(self):
        self.assertEqual(self.f_bytes[64 * 512:64 * 512 + len(self.kbytes)], self.kbytes)
        self.assertEqual(self.f_bytes[63 * 512:64 * 512], b"\0" * 512)
        self.assertEqual(self.f_bytes[128 * 512:192 * 512], b"\0" * (64 * 512))

    def test_oversize_partition_raises(self):
        big = self.dir / "big.bin"
        big.write_bytes(b"\x01" * (8 * 512 + 1))
        parts = [{"name": "kernel", "type": image.CROS_KERNEL_GUID, "start": 64, "size": 8,
                  "guid": str(uuid.uuid4()), "data": str(big)}]
        with self.assertRaises(SystemExit) as cm:
            image.write_gpt_image(str(self.dir / "small.img"), parts, self.SIZE)
        self.assertIn("kernel", str(cm.exception.code))

    def test_cros_attrs_layout(self):
        self.assertEqual(image.cros_attrs(0xF, 0, False), 0xF << 48)
        self.assertEqual(image.cros_attrs(0, 0xF, False), 0xF << 52)
        self.assertEqual(image.cros_attrs(0, 0, True), 1 << 56)
        self.assertEqual(image.cros_attrs(1, 2, True), (1 << 48) | (2 << 52) | (1 << 56))
        self.assertEqual(image.cros_attrs(0, 0, False), 0)
        # fields are masked to 4 bits
        self.assertEqual(image.cros_attrs(0x10, 0, False), 0)
        self.assertEqual(image.cros_attrs(0, 0x13, False), 3 << 52)
        # bit 56 and nothing above it
        self.assertEqual(image.cros_attrs(0xF, 0xF, True).bit_length(), 57)

    def test_entry_attrs_bits_on_disk(self):
        raw_attrs = self.prim_raw[48:56]           # attributes of entry 1 (offset 48 in its 128 bytes)
        value = struct.unpack("<Q", raw_attrs)[0]
        self.assertEqual((value >> 48) & 0xF, 5)
        self.assertEqual((value >> 52) & 0xF, 3)
        self.assertEqual((value >> 56) & 1, 1)

    @unittest.skipUnless(have("cgpt"), "cgpt not installed")
    def test_cgpt_agrees(self):
        def cgpt(*args):
            r = subprocess.run(["cgpt", "show", *args, self.img], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.strip()

        self.assertEqual(int(cgpt("-i", "1", "-P")), 5)
        self.assertEqual(int(cgpt("-i", "1", "-T")), 3)
        self.assertEqual(int(cgpt("-i", "1", "-S")), 1)
        self.assertEqual(int(cgpt("-i", "1", "-b")), 64)
        self.assertEqual(int(cgpt("-i", "1", "-s")), 8)
        self.assertEqual(int(cgpt("-i", "2", "-b")), 128)
        self.assertEqual(int(cgpt("-i", "2", "-s")), 64)


class _BytesFile:
    """Tiny seekable reader over bytes, so the GPT helpers need no second file handle."""

    def __init__(self, data):
        self.data = data
        self.pos = 0

    def seek(self, pos):
        self.pos = pos

    def read(self, n):
        out = self.data[self.pos:self.pos + n]
        self.pos += n
        return out


# ---------------------------------------------------------------- FIT (.its)

BOARD_DTS = """/dts-v1/;
/ {
\tcompatible = "acme,board", "acme,soc";
\tmodel = "Acme Board";
\tsoc {
\t\tcompatible = "simple-bus";
\t\t#address-cells = <1>;
\t\tserial@1000 {
\t\t\tcompatible = "ns16550a";
\t\t\tdevice_type = "serial";
\t\t\treg = <0x1000 0x100>;
\t\t};
\t\tdisabled@2000 {
\t\t\tcompatible = "vendor,dead";
\t\t\tstatus = "disabled";
\t\t\tchild@0 {
\t\t\t\tcompatible = "vendor,child";
\t\t\t};
\t\t};
\t\tgpu@3000 {
\t\t\tcompatible = "vendor,gpu";
\t\t\tstatus = "okay";
\t\t};
\t};
};
"""

ROOT_DISABLED_DTS = """/dts-v1/;
/ {
\tstatus = "disabled";
\tchild {
\t\tcompatible = "vendor,child";
\t};
};
"""


def compile_dts(workdir, text, name):
    src = os.path.join(workdir, name + ".dts")
    dtb = os.path.join(workdir, name + ".dtb")
    with open(src, "w") as f:
        f.write(text)
    subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", dtb, src], check=True,
                   stderr=subprocess.DEVNULL)
    with open(dtb, "rb") as f:
        return f.read()


class ItsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        self.its = os.path.join(self.dir, "fit.its")

    def read_its(self):
        with open(self.its) as f:
            return f.read()

    def test_without_initrd_has_no_ramdisk(self):
        image.write_its(self.its, "/k/Image", "none", None, [("acme,board", "/k/a.dtb")], "T")
        text = self.read_its()
        self.assertNotIn("ramdisk", text)
        self.assertIn('data = /incbin/("/k/Image");', text)
        self.assertIn('compression = "none";', text)
        self.assertIn('fdt = "fdt-1";', text)
        self.assertIn('kernel = "kernel-1";', text)
        self.assertIn('data = /incbin/("/k/a.dtb");', text)

    def test_with_initrd_has_ramdisk_node_and_property(self):
        image.write_its(self.its, "/k/Image", "lzma", "/k/init.cpio",
                        [("acme,board", "/k/a.dtb")], "T")
        text = self.read_its()
        self.assertIn("ramdisk-1 {", text)
        self.assertIn('data = /incbin/("/k/init.cpio");', text)
        self.assertIn('type = "ramdisk";', text)
        self.assertIn('ramdisk = "ramdisk-1";', text)
        self.assertIn('compression = "lzma";', text)

    def test_one_configuration_per_dtb(self):
        dtbs = [("acme,board-a", "/k/a.dtb"), ("acme,board-b", "/k/b.dtb"), ("acme,board-c", "/k/c.dtb")]
        image.write_its(self.its, "/k/Image", "none", "/k/init.cpio", dtbs, "T")
        text = self.read_its()
        for i in (1, 2, 3):
            self.assertIn("fdt-%d {" % i, text)
            self.assertIn("conf-%d {" % i, text)
            self.assertIn('fdt = "fdt-%d";' % i, text)
        self.assertEqual(text.count('ramdisk = "ramdisk-1";'), 3)
        self.assertIn('default = "conf-1";', text)

    def test_quotes_and_backslashes_escaped(self):
        image.write_its(self.its, "/k/Image", "none", None,
                        [('acme "x"', "/k/a.dtb")], 'say "hi" \\ there')
        text = self.read_its()
        self.assertIn(r'description = "say \"hi\" \\ there";', text)
        self.assertIn(r'description = "acme \"x\"";', text)

    @unittest.skipUnless(have("mkimage") and have("dtc"), "mkimage and dtc needed")
    def test_fit_compiles_and_reads_back(self):
        dtb_path = os.path.join(self.dir, "board.dtb")
        with open(dtb_path, "wb") as f:
            f.write(compile_dts(self.dir, BOARD_DTS, "board"))
        kernel = os.path.join(self.dir, "Image")
        kbytes = b"\x01KERNEL" * 500
        with open(kernel, "wb") as f:
            f.write(kbytes)
        initrd = os.path.join(self.dir, "init.cpio")
        ir = cpio.Initramfs()
        ir.file("init", b"#!/bin/sh\n", 0o755)
        with open(initrd, "wb") as f:
            f.write(ir.to_cpio())
        with open(initrd, "rb") as f:
            rbytes = f.read()

        out = os.path.join(self.dir, "fit.itb")
        image.write_its(self.its, kernel, "none", initrd, [("acme,board", dtb_path)], "perch test")
        image.make_fit(self.its, out)
        with open(out, "rb") as f:
            nodes = {n.path: n for n in fdt.parse(f.read())}

        self.assertIn("/images/kernel-1", nodes)
        self.assertEqual(nodes["/images/kernel-1"].props["data"], kbytes)
        self.assertEqual(nodes["/images/kernel-1"].strings("type"), ["kernel"])
        self.assertEqual(nodes["/images/ramdisk-1"].props["data"], rbytes)
        self.assertEqual(nodes["/images/ramdisk-1"].strings("type"), ["ramdisk"])
        self.assertEqual(nodes["/images/fdt-1"].strings("type"), ["flat_dt"])
        conf = nodes["/configurations/conf-1"]
        self.assertEqual(conf.strings("kernel"), ["kernel-1"])
        self.assertEqual(conf.strings("ramdisk"), ["ramdisk-1"])
        self.assertEqual(conf.strings("fdt"), ["fdt-1"])
        self.assertEqual(nodes["/configurations"].strings("default"), ["conf-1"])

    @unittest.skipUnless(have("mkimage") and have("dtc"), "mkimage and dtc needed")
    def test_fit_without_initrd(self):
        dtb_path = os.path.join(self.dir, "board.dtb")
        with open(dtb_path, "wb") as f:
            f.write(compile_dts(self.dir, BOARD_DTS, "board"))
        kernel = os.path.join(self.dir, "Image")
        with open(kernel, "wb") as f:
            f.write(b"K" * 1024)
        out = os.path.join(self.dir, "fit2.itb")
        image.write_its(self.its, kernel, "none", None, [("acme,board", dtb_path)], "no initrd")
        image.make_fit(self.its, out)
        with open(out, "rb") as f:
            nodes = {n.path: n for n in fdt.parse(f.read())}
        self.assertNotIn("/images/ramdisk-1", nodes)
        conf = nodes["/configurations/conf-1"]
        self.assertEqual(conf.strings("ramdisk"), [])
        self.assertNotIn("ramdisk", conf.props)
        self.assertEqual(conf.strings("kernel"), ["kernel-1"])


# ---------------------------------------------------------------- DTB reader

@unittest.skipUnless(have("dtc"), "dtc not installed")
class FdtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.data = compile_dts(cls.tmp.name, BOARD_DTS, "board")
        cls.root_disabled = compile_dts(cls.tmp.name, ROOT_DISABLED_DTS, "rootdis")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_magic_and_parse_order(self):
        self.assertEqual(struct.unpack_from(">I", self.data, 0)[0], fdt.FDT_MAGIC)
        paths = [n.path for n in fdt.parse(self.data)]
        self.assertEqual(paths, ["/", "/soc", "/soc/serial@1000", "/soc/disabled@2000",
                                 "/soc/disabled@2000/child@0", "/soc/gpu@3000"])

    def test_root_compatible(self):
        self.assertEqual(fdt.root_compatible(self.data), ["acme,board", "acme,soc"])

    def test_node_properties(self):
        nodes = {n.path: n for n in fdt.parse(self.data)}
        self.assertEqual(nodes["/soc/serial@1000"].name, "serial@1000")
        self.assertEqual(nodes["/soc/serial@1000"].compatible, ["ns16550a"])
        self.assertEqual(nodes["/soc/serial@1000"].strings("device_type"), ["serial"])
        self.assertTrue(nodes["/soc/gpu@3000"].enabled)
        self.assertFalse(nodes["/soc/disabled@2000"].enabled)

    def test_enabled_nodes_hides_children_of_disabled_parent(self):
        paths = [n.path for n in fdt.enabled_nodes(self.data)]
        self.assertEqual(paths, ["/", "/soc", "/soc/serial@1000", "/soc/gpu@3000"])
        self.assertNotIn("/soc/disabled@2000/child@0", paths)

    def test_enabled_nodes_hides_children_of_disabled_root(self):
        # BUG: fdt.py:76 builds the prefix as p + "/" with p == "/", giving "//", so no child
        # of a disabled root is ever hidden.
        self.assertEqual(fdt.enabled_nodes(self.root_disabled), [])

    def test_modaliases_format(self):
        self.assertEqual(fdt.modaliases(self.data), [
            "of:NT<NULL>Cacme,boardCacme,soc",
            "of:NsocT<NULL>Csimple-bus",
            "of:NserialTserialCns16550a",
            "of:NgpuT<NULL>Cvendor,gpu",
        ])

    def test_drop_props_removes_only_named_property(self):
        out = fdt.drop_props(self.data, {"model"})
        self.assertEqual(len(out), len(self.data))
        nodes = {n.path: n for n in fdt.parse(out)}
        self.assertNotIn("model", nodes["/"].props)
        self.assertEqual(nodes["/"].compatible, ["acme,board", "acme,soc"])
        self.assertEqual(nodes["/soc/serial@1000"].compatible, ["ns16550a"])
        self.assertEqual(nodes["/soc/gpu@3000"].props["status"], b"okay\0")
        self.assertEqual([n.path for n in fdt.parse(out)],
                         [n.path for n in fdt.parse(self.data)])

    def test_drop_props_compatible_everywhere(self):
        out = fdt.drop_props(self.data, {"compatible"})
        self.assertEqual(fdt.modaliases(out), [])
        self.assertEqual(fdt.root_compatible(out), [])
        nodes = {n.path: n for n in fdt.parse(out)}
        self.assertEqual(nodes["/soc/gpu@3000"].strings("status"), ["okay"])
        self.assertEqual(len(nodes), 6)

    def test_bad_magic_rejected(self):
        with self.assertRaises(ValueError):
            fdt.parse(b"\0" * 64)
        with self.assertRaises(ValueError):
            fdt.drop_props(b"\0" * 64, {"model"})


# ---------------------------------------------------------------- Debian versions and indexes

def dpkg_sign(a, b):
    """-1, 0 or 1 as reported by dpkg --compare-versions."""
    for op, sign in (("eq", 0), ("lt", -1)):
        r = subprocess.run(["dpkg", "--compare-versions", a, op, b], capture_output=True)
        if r.returncode == 0:
            return sign
    return 1


def sign(n):
    return (n > 0) - (n < 0)


# Each pair (a, b) satisfies a < b in dpkg's ordering.
VERSION_ORDERED = [
    ("1.0~~", "1.0~"),
    ("1.0~", "1.0"),
    ("1.0~rc1", "1.0~rc2"),
    ("1.0~rc9", "1.0"),
    ("1.0~beta", "1.0~rc"),
    ("1.0", "1.0a"),
    ("1.0a", "1.0b"),
    ("1.0a", "1.0+"),
    ("1.0", "1.0.1"),
    ("1.0", "1.0-0.1"),
    ("1.0", "1.0-1"),
    ("1.0-1~bpo1", "1.0-1"),
    ("1.0-1", "1.0-1+b1"),
    ("1.0-1", "1.0-1.1"),
    ("1.0-1.1", "1.0-2"),
    ("1.0-9", "1.0-10"),
    ("1.0-1ubuntu1", "1.0-1ubuntu2"),
    ("1.9", "1.10"),
    ("1.01", "1.2"),
    ("2.0", "10.0"),
    ("9.9", "1:0.1"),
    ("1.0-2", "1:0.5"),
    ("1:0.5", "1:0.10"),
    ("1:1.0", "2:0.1"),
]
VERSION_EQUAL = [
    ("1.0", "1.0-0"),
    ("1.0", "0:1.0"),
    ("0:1.0-0", "1.0"),
    ("2:1.0", "2:1.0"),
]


class VersionTests(unittest.TestCase):
    def test_known_ordering(self):
        for a, b in VERSION_ORDERED:
            with self.subTest(a=a, b=b):
                self.assertEqual(sign(debs.version_cmp(a, b)), -1)
                self.assertEqual(sign(debs.version_cmp(b, a)), 1)

    def test_known_equal(self):
        for a, b in VERSION_EQUAL:
            with self.subTest(a=a, b=b):
                self.assertEqual(debs.version_cmp(a, b), 0)
                self.assertEqual(debs.version_cmp(b, a), 0)

    @unittest.skipUnless(have("dpkg"), "dpkg not installed")
    def test_agrees_with_dpkg(self):
        for a, b in VERSION_ORDERED + VERSION_EQUAL:
            with self.subTest(a=a, b=b):
                self.assertEqual(sign(debs.version_cmp(a, b)), dpkg_sign(a, b))

    def test_colon_in_upstream_version_with_epoch(self):
        # BUG: debs.py:107 splits the epoch at the LAST colon (rpartition), so "1:2:3-1" becomes
        # epoch "1:2" and raises ValueError. dpkg splits at the first colon and orders it.
        self.assertLess(debs.version_cmp("1:2:3-1", "1:2:3-2"), 0)


STANZAS = """Package: alpha
Version: 1.0-1
Depends: libc6 (>= 2.38),
 libfoo | libbar
Description: short line
 long line one
 .
 long line two

Package: beta
Version: 2:0.3~rc1-2
Provides: virtual-x

"""


def ar_bytes(members):
    out = bytearray(b"!<arch>\n")
    for name, data in members:
        out += ("%-16s%-12s%-6s%-6s%-8s%-10d`\n" % (name, "0", "0", "0", "100644", len(data))).encode()
        out += data
        if len(data) % 2:
            out += b"\n"
    return bytes(out)


def tar_xz(members):
    """members: list of (TarInfo, payload bytes or None)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tf:
        for info, payload in members:
            tf.addfile(info, io.BytesIO(payload) if payload is not None else None)
    return buf.getvalue()


def reg(name, data, mode=0o644):
    ti = tarfile.TarInfo(name)
    ti.mode = mode
    ti.size = len(data)
    return ti, data


def dirent(name, mode=0o755):
    ti = tarfile.TarInfo(name)
    ti.type = tarfile.DIRTYPE
    ti.mode = mode
    return ti, None


def symlink(name, target):
    ti = tarfile.TarInfo(name)
    ti.type = tarfile.SYMTYPE
    ti.linkname = target
    return ti, None


def make_deb(path, data_members):
    control = tar_xz([reg("control", b"Package: demo\nVersion: 1.0\n")])
    data = tar_xz(data_members)
    with open(path, "wb") as f:
        f.write(ar_bytes([("debian-binary", b"2.0\n"), ("control.tar.xz", control),
                          ("data.tar.xz", data)]))
    return path


class StanzaTests(unittest.TestCase):
    def test_continuation_lines(self):
        pkgs = list(debs.parse_stanzas(STANZAS))
        self.assertEqual(len(pkgs), 2)
        alpha, beta = pkgs
        self.assertEqual(alpha["Package"], "alpha")
        self.assertEqual(alpha["Depends"], "libc6 (>= 2.38),\nlibfoo | libbar")
        self.assertEqual(alpha["Description"], "short line\nlong line one\n.\nlong line two")
        self.assertEqual(beta["Version"], "2:0.3~rc1-2")
        self.assertEqual(beta["Provides"], "virtual-x")

    def test_last_stanza_without_blank_line(self):
        pkgs = list(debs.parse_stanzas("Package: gamma\nVersion: 1\nArchitecture: arm64"))
        self.assertEqual(pkgs, [{"Package": "gamma", "Version": "1", "Architecture": "arm64"}])

    def test_empty_input(self):
        self.assertEqual(list(debs.parse_stanzas("")), [])


class DebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.realpath(self.tmp.name)
        self.dest = os.path.join(self.root, "dest")

    def path(self, *parts):
        return os.path.join(self.root, *parts)

    def test_ar_members(self):
        p = self.path("x.deb")
        with open(p, "wb") as f:
            f.write(ar_bytes([("debian-binary", b"2.0\n"), ("odd", b"abc"), ("data.tar.xz", b"zz")]))
        self.assertEqual(list(debs.ar_members(p)),
                         [("debian-binary", b"2.0\n"), ("odd", b"abc"), ("data.tar.xz", b"zz")])

    def test_unpack_regular_files_and_dirs(self):
        deb = make_deb(self.path("demo.deb"), [
            dirent("./usr/"), dirent("./usr/share/"),
            reg("./usr/share/doc.txt", b"doc text\n", 0o644),
            reg("./usr/bin/tool", b"#!/bin/sh\n", 0o4755),
        ])
        out = debs.unpack_deb(deb, self.dest)
        self.assertEqual(out, self.dest)
        with open(os.path.join(self.dest, "usr/share/doc.txt"), "rb") as f:
            self.assertEqual(f.read(), b"doc text\n")
        mode = os.stat(os.path.join(self.dest, "usr/bin/tool")).st_mode
        self.assertEqual(mode & 0o6000, 0, "setuid/setgid bits must be stripped")

    def test_device_nodes_and_fifos_skipped(self):
        dev = tarfile.TarInfo("dev/null")
        dev.type = tarfile.CHRTYPE
        dev.devmajor, dev.devminor, dev.mode = 1, 3, 0o666
        fifo = tarfile.TarInfo("run/pipe")
        fifo.type = tarfile.FIFOTYPE
        deb = make_deb(self.path("dev.deb"), [(dev, None), (fifo, None),
                                              reg("ok.txt", b"ok")])
        debs.unpack_deb(deb, self.dest)
        self.assertFalse(os.path.lexists(os.path.join(self.dest, "dev/null")))
        self.assertFalse(os.path.lexists(os.path.join(self.dest, "run/pipe")))
        self.assertTrue(os.path.exists(os.path.join(self.dest, "ok.txt")))

    def assert_contained(self, deb, forbidden):
        """Unpacking may refuse the member (tarfile filter error) or succeed inside dest,
        but the forbidden path outside dest must never be created."""
        try:
            debs.unpack_deb(deb, self.dest)
        except tarfile.TarError:
            pass
        self.assertFalse(os.path.lexists(forbidden), "wrote outside destination: " + forbidden)

    def test_relative_traversal_member(self):
        deb = make_deb(self.path("evil1.deb"), [reg("../escape.txt", b"pwned")])
        self.assert_contained(deb, self.path("escape.txt"))

    def test_absolute_member_name(self):
        outside = self.path("outside_abs")
        os.makedirs(outside)
        target = os.path.join(outside, "abs.txt")
        deb = make_deb(self.path("evil2.deb"), [reg(target, b"pwned")])
        self.assert_contained(deb, target)

    def test_relative_symlink_escape(self):
        outside = self.path("outside")
        os.makedirs(outside)
        deb = make_deb(self.path("evil3.deb"), [
            symlink("lnk", "../../outside"),
            reg("lnk/pwn.txt", b"pwned"),
        ])
        self.assert_contained(deb, os.path.join(outside, "pwn.txt"))

    def test_absolute_symlink_escape(self):
        outside = self.path("outside_abs_link")
        os.makedirs(outside)
        deb = make_deb(self.path("evil4.deb"), [
            symlink("abs", outside),
            reg("abs/pwn.txt", b"pwned"),
        ])
        self.assert_contained(deb, os.path.join(outside, "pwn.txt"))

    def test_no_data_member_raises(self):
        p = self.path("nodata.deb")
        with open(p, "wb") as f:
            f.write(ar_bytes([("debian-binary", b"2.0\n"), ("control.tar.xz", b"")]))
        with self.assertRaises(ValueError):
            debs.unpack_deb(p, self.dest)


if __name__ == "__main__":
    unittest.main()
