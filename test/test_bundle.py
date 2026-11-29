# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""The Perch bundle and its manifest (perch/bundle.py), the PNG decoder and resizer (perch/pngraw.py),
the pinned installer ISO fetch (perch/debiso.py, with a fake fetch: no network) and the version
override (perch/build.py). The squashfs tests need mksquashfs and unsquashfs (squashfs-tools).

Run from the project root:  python3 -m unittest discover -s test -p test_bundle.py
"""

import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from perch import build, bundle, debiso, pngraw  # noqa: E402

PINNED = (debiso.SIZE, debiso.SHA256)     # before any test patches them

HAVE_SQUASH = shutil.which("mksquashfs") is not None and shutil.which("unsquashfs") is not None


def sha(data):
    return hashlib.sha256(data).hexdigest()


def _read(path, mode="rb"):
    with open(path, mode) as f:
        return f.read()


class ManifestTest(unittest.TestCase):
    def text(self, name="tools-0.0.1.sqfs", digest=None):
        return bundle.format_manifest("0.0.1", [(digest or sha(b"x"), name)])

    def test_round_trip(self):
        m = bundle.parse_manifest(self.text())
        self.assertEqual(m["version"], "0.0.1")
        self.assertEqual(m["files"], [(sha(b"x"), "tools-0.0.1.sqfs")])

    def test_format_is_as_in_the_design(self):
        t = self.text()
        lines = t.split("\n")
        self.assertEqual(lines[0], "perch-manifest 1")
        self.assertEqual(lines[1], "version 0.0.1")
        self.assertEqual(lines[2], sha(b"x") + "  tools-0.0.1.sqfs")
        self.assertEqual(lines[3], "end")
        self.assertEqual(lines[4], "")

    def test_invalid_manifests_are_refused(self):
        good = self.text()
        bad = [
            good[:-4],                                           # truncated: no end line
            good.replace("perch-manifest 1", "perch-manifest 2"),
            good.replace("version 0.0.1\n", ""),
            good.replace("tools-0.0.1.sqfs", "../tools.sqfs").replace(sha(b"x"), sha(b"x")),
            good.replace(sha(b"x") + "  tools-0.0.1.sqfs", "zz  tools-0.0.1.sqfs"),
            "perch-manifest 1\nversion 0.0.1\nend\n",           # no file lines
            "perch-manifest 1\nversion 0.0.1\n" + sha(b"x") + "  .hidden\nend\n",
            "perch-manifest 1\nversion x.y\n" + sha(b"x") + "  a\nend\n",
            good[:-1],                                           # no final newline
            "",
        ]
        for text in bad:
            with self.subTest(text=text[:40]):
                with self.assertRaises(bundle.BundleError):
                    bundle.parse_manifest(text)

    def test_version_must_be_dotted_numbers(self):
        for v in ("0.0.1", "10.2", "3"):
            bundle.check_version(v)
        for v in ("", "1.x", "1..2", "v1", "1.0-rc1", "../1"):
            with self.assertRaises(bundle.BundleError):
                bundle.check_version(v)


class PartitionCheckTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="perch-part-")
        self.pdir = os.path.join(self.root, "perch")
        os.makedirs(self.pdir)
        self.sqfs = os.path.join(self.pdir, "tools-0.0.1.sqfs")
        with open(self.sqfs, "wb") as f:
            f.write(b"hsqs-fake-bundle" * 100)
        self.write_manifest(sha(_read(self.sqfs)))
        with open(os.path.join(self.pdir, "current"), "w") as f:
            f.write("tools-0.0.1\n")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def write_manifest(self, digest):
        with open(os.path.join(self.pdir, "tools-0.0.1.manifest"), "w") as f:
            f.write(bundle.format_manifest("0.0.1", [(digest, "tools-0.0.1.sqfs")]))

    def test_valid_partition(self):
        info = bundle.check_partition(self.root)
        self.assertEqual(info["name"], "tools-0.0.1")
        self.assertEqual(info["version"], "0.0.1")

    def test_a_bundle_named_after_its_build(self):
        name = bundle.bundle_name("0.0.1", "0a1b2c3d")
        self.assertEqual(name, "tools-0.0.1.b0a1b2c3d")
        os.rename(self.sqfs, os.path.join(self.pdir, name + ".sqfs"))
        with open(os.path.join(self.pdir, name + ".manifest"), "w") as f:
            f.write(bundle.format_manifest("0.0.1", [(sha(_read(os.path.join(self.pdir, name + ".sqfs"))),
                                                     name + ".sqfs")]))
        with open(os.path.join(self.pdir, "current"), "w") as f:
            f.write(name + "\n")
        self.assertEqual(bundle.check_partition(self.root)["name"], name)
        for bad in ("0a1b", "0A1B2C3D", "zzzzzzzz"):
            with self.assertRaises(bundle.BundleError):
                bundle.bundle_name("0.0.1", bad)

    def test_checksum_mismatch_names_the_file(self):
        with open(self.sqfs, "ab") as f:
            f.write(b"!")
        with self.assertRaisesRegex(bundle.BundleError, "checksum mismatch: tools-0.0.1.sqfs"):
            bundle.check_partition(self.root)

    def test_missing_file(self):
        os.unlink(self.sqfs)
        with self.assertRaisesRegex(bundle.BundleError, "missing"):
            bundle.check_partition(self.root)

    def test_no_current_and_bad_current(self):
        os.unlink(os.path.join(self.pdir, "current"))
        with self.assertRaisesRegex(bundle.BundleError, "no perch/current"):
            bundle.check_partition(self.root)
        with open(os.path.join(self.pdir, "current"), "w") as f:
            f.write("")
        with self.assertRaises(bundle.BundleError):
            bundle.check_partition(self.root)

    def test_manifest_missing_or_truncated(self):
        man = os.path.join(self.pdir, "tools-0.0.1.manifest")
        with open(man) as f:
            text = f.read()
        with open(man, "w") as f:
            f.write(text[:-4])
        with self.assertRaisesRegex(bundle.BundleError, "truncated"):
            bundle.check_partition(self.root)
        os.unlink(man)
        with self.assertRaisesRegex(bundle.BundleError, "missing"):
            bundle.check_partition(self.root)

    def test_current_must_name_the_manifest_version(self):
        with open(os.path.join(self.pdir, "current"), "w") as f:
            f.write("tools-0.0.2\n")
        with self.assertRaises(bundle.BundleError):
            bundle.check_partition(self.root)


@unittest.skipUnless(HAVE_SQUASH, "mksquashfs/unsquashfs (squashfs-tools) not installed")
class SquashBundleTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="perch-bundle-")
        self.src = os.path.join(self.dir, "src")
        os.makedirs(self.src)
        with open(os.path.join(self.src, "init.sh"), "wb") as f:
            f.write(b"#!/bin/sh\necho hi\n")
        self.tree = {
            "perch.sh": os.path.join(self.src, "init.sh"),
            "lib/dtb.sh": b"# dtb\n",
            "sbin/kexec": b"\x7fELF-fake",
            "trees/debian/a.dtb": b"\xd0\x0d\xfe\xed" * 10,
            "graphics/wall.rgb": bytes(range(256)) * 20,
        }

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, work, version="0.0.1", epoch=0):
        return bundle.make_bundle(work, version, self.tree, epoch=epoch)

    def test_bundle_contents_and_partition_files(self):
        work = os.path.join(self.dir, "work")
        b = self.make(work)
        self.assertEqual(b["name"], "tools-0.0.1")
        self.assertEqual(set(b["partition_files"]), {"perch/current", "perch/tools-0.0.1.sqfs",
                                                     "perch/tools-0.0.1.manifest"})
        self.assertEqual(b["contents"]["VERSION"], sha(b"0.0.1\n"))
        self.assertEqual(b["contents"]["perch.sh"], sha(b"#!/bin/sh\necho hi\n"))
        listing = subprocess.run(["unsquashfs", "-l", b["sqfs"]], capture_output=True, text=True).stdout
        for name in ("squashfs-root/perch.sh", "squashfs-root/VERSION", "squashfs-root/lib/dtb.sh",
                     "squashfs-root/sbin/kexec", "squashfs-root/trees/debian/a.dtb",
                     "squashfs-root/graphics/wall.rgb"):
            self.assertIn(name, listing)
        out = os.path.join(self.dir, "out")
        r = subprocess.run(["unsquashfs", "-d", out, "-f", b["sqfs"]], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(_read(os.path.join(out, "VERSION")), b"0.0.1\n")
        self.assertEqual(_read(os.path.join(out, "graphics/wall.rgb")), self.tree["graphics/wall.rgb"])

    def test_partition_verifies_after_being_laid_out(self):
        work = os.path.join(self.dir, "work")
        b = self.make(work)
        root = os.path.join(self.dir, "partition")
        os.makedirs(os.path.join(root, "perch"))
        for dst, src in b["partition_files"].items():
            shutil.copy(src, os.path.join(root, dst))
        info = bundle.check_partition(root)
        self.assertEqual(info["name"], "tools-0.0.1")
        with open(os.path.join(root, "perch/tools-0.0.1.sqfs"), "r+b") as f:
            f.seek(100)
            f.write(b"\xff")
        with self.assertRaisesRegex(bundle.BundleError, "checksum mismatch"):
            bundle.check_partition(root)

    def test_reproducible_with_epoch(self):
        a = self.make(os.path.join(self.dir, "a"), epoch=1700000000)
        b = self.make(os.path.join(self.dir, "b"), epoch=1700000000)
        self.assertEqual(a["sqfs_sha256"], b["sqfs_sha256"])
        c = self.make(os.path.join(self.dir, "c"), epoch=0)
        self.assertNotEqual(a["sqfs_sha256"], c["sqfs_sha256"])

    def test_refuses_reserved_and_bad_paths(self):
        for key in ("VERSION", "../x", "/abs"):
            with self.subTest(key=key):
                self.tree = {key: b"x"}
                with self.assertRaises(bundle.BundleError):
                    self.make(os.path.join(self.dir, "w"))

    def test_bad_version_is_refused(self):
        with self.assertRaises(bundle.BundleError):
            self.make(os.path.join(self.dir, "w"), version="1.x")


class PerchVersionTest(unittest.TestCase):
    def test_override_and_validation(self):
        with mock.patch.dict(os.environ, {"PERCH_VERSION": "0.0.1"}):
            self.assertEqual(build.perch_version(), "0.0.1")
        with mock.patch.dict(os.environ, {"PERCH_VERSION": "0.0.1-rc"}):
            with self.assertRaises(SystemExit):
                build.perch_version()
        env = dict(os.environ)
        env.pop("PERCH_VERSION", None)
        with mock.patch.dict(os.environ, env, clear=True):
            from perch import __version__
            self.assertEqual(build.perch_version(), __version__)


# ---------------------------------------------------------------- PNG

def _paeth_pred(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def encode_png(path, w, h, ctype, pix, bpp, filters, palette=None, trns=None):
    """A test PNG: pix is w*h*bpp bytes (or palette indexes when ctype 3); row y uses filters[y % 5]."""
    stride = w * bpp
    raw = bytearray()
    prev = bytes(stride)
    for y in range(h):
        line = pix[y * stride:(y + 1) * stride]
        ft = filters[y % len(filters)]
        out = bytearray(stride)
        for i in range(stride):
            x = line[i]
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if ft == 0:
                pred = 0
            elif ft == 1:
                pred = a
            elif ft == 2:
                pred = b
            elif ft == 3:
                pred = (a + b) // 2
            else:
                pred = _paeth_pred(a, b, c)
            out[i] = (x - pred) & 255
        raw.append(ft)
        raw += out
        prev = line
    def chunk(typ, body):
        return struct.pack(">I", len(body)) + typ + body + struct.pack(">I", zlib.crc32(typ + body) & 0xFFFFFFFF)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, ctype, 0, 0, 0))
    if palette is not None:
        data += chunk(b"PLTE", palette)
    if trns is not None:
        data += chunk(b"tRNS", trns)
    data += chunk(b"IDAT", zlib.compress(bytes(raw)))
    data += chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(data)


class PngTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="perch-png-")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_rgb_and_rgba_with_every_filter(self):
        w, h = 9, 11
        pix = bytes((x * 37 + y * 101 + c * 53) & 255 for y in range(h) for x in range(w) for c in range(3))
        p = os.path.join(self.dir, "rgb.png")
        encode_png(p, w, h, 2, pix, 3, [0, 1, 2, 3, 4])
        self.assertEqual(pngraw.decode(p), (w, h, 3, pix))
        pix4 = bytes((x * 13 + y * 7 + c * 91) & 255 for y in range(h) for x in range(w) for c in range(4))
        p4 = os.path.join(self.dir, "rgba.png")
        encode_png(p4, w, h, 6, pix4, 4, [4, 3, 2, 1, 0])
        self.assertEqual(pngraw.decode(p4), (w, h, 4, pix4))
        for f in range(5):
            pf = os.path.join(self.dir, "f%d.png" % f)
            encode_png(pf, w, h, 2, pix, 3, [f])
            self.assertEqual(pngraw.decode(pf)[3], pix, "filter %d" % f)

    def test_palette_with_trns(self):
        w, h = 5, 4
        idx = bytes((x + 2 * y) % 3 for y in range(h) for x in range(w))
        pal = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255])
        p = os.path.join(self.dir, "pal.png")
        encode_png(p, w, h, 3, idx, 1, [4, 2, 0], palette=pal, trns=bytes([0, 128]))
        dw, dh, ch, pix = pngraw.decode(p)
        self.assertEqual((dw, dh, ch), (w, h, 4))
        expect = bytearray()
        alpha = {0: 0, 1: 128, 2: 255}
        for i in idx:
            expect += bytes(pal[i * 3:i * 3 + 3]) + bytes([alpha[i]])
        self.assertEqual(pix, bytes(expect))

    def test_palette_without_trns_is_rgb(self):
        w, h = 3, 2
        idx = bytes([0, 1, 2, 1, 0, 2])
        pal = bytes([10, 20, 30, 40, 50, 60, 70, 80, 90])
        p = os.path.join(self.dir, "pal3.png")
        encode_png(p, w, h, 3, idx, 1, [0], palette=pal)
        self.assertEqual(pngraw.decode(p)[2], 3)
        self.assertEqual(pngraw.decode(p)[3], b"".join(pal[i * 3:i * 3 + 3] for i in idx))

    def test_resize_cover_and_raw_files(self):
        # 8x4 with red = 30 * column, halved to 4x2: each output pixel averages a 2x2 block
        w, h = 8, 4
        pix = bytearray()
        for y in range(h):
            for x in range(w):
                pix += bytes([x * 30, 0, 0])
        out = pngraw.resize_cover(w, h, 3, bytes(pix), 4, 2)
        self.assertEqual(len(out), 4 * 2 * 3)
        # columns 2j and 2j+1 average to 60j + 15
        self.assertEqual([out[i * 3] for i in range(4)], [15, 75, 135, 195])
        raw = os.path.join(self.dir, "x.raw")
        pngraw.write_raw(raw, 4, 2, 3, out)
        self.assertEqual(pngraw.read_raw(raw), (4, 2, out))
        self.assertEqual(_read(raw)[:8], struct.pack("<II", 4, 2))

    def test_make_wall_and_lowres_from_the_project_graphics(self):
        src = os.path.join(ROOT, "graphics", "16_9.png")
        if not os.path.exists(src):
            self.skipTest("no graphics/16_9.png")
        wall = os.path.join(self.dir, "wall.rgb")
        pngraw.make_wall(src, wall)
        W, H, pix = pngraw.read_raw(wall)
        self.assertEqual((W, H), (1366, 768))
        self.assertEqual(len(pix), 1366 * 768 * 3)
        low = os.path.join(self.dir, "lowres.rgba")
        pngraw.make_lowres(os.path.join(ROOT, "graphics", "lowres.png"), low)
        W, H, pix = pngraw.read_raw(low)
        self.assertEqual((W, H), (512, 369))
        self.assertEqual(len(pix), 512 * 369 * 4)


# ---------------------------------------------------------------- Debian installer ISO

class DebIsoTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="perch-iso-")
        self.cache = os.path.join(self.dir, "cache")
        self.payload = b"CD001 fake installer " * 50
        self.digest = sha(self.payload)
        self.patches = [mock.patch.object(debiso, "SIZE", len(self.payload)),
                        mock.patch.object(debiso, "SHA256", self.digest)]
        for p in self.patches:
            p.start()
        self.log = []

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def sums(self, digest=None, name=None):
        return "%s  %s\n" % (digest or self.digest, name or debiso.FILE)

    def fake(self, calls, sums_text=None, iso=None, fail=()):
        """A fetch(url, dest) that serves files from a dict of url -> bytes; calls records urls."""
        serve = {debiso.DIRS[0] + "SHA256SUMS": (sums_text or self.sums()).encode(),
                 debiso.DIRS[0] + debiso.FILE: iso if iso is not None else self.payload}
        serve.setdefault(debiso.DIRS[1] + "SHA256SUMS", (sums_text or self.sums()).encode())
        serve.setdefault(debiso.DIRS[1] + debiso.FILE, iso if iso is not None else self.payload)

        def fetch(url, dest):
            calls.append(url)
            if url in fail or url not in serve:
                raise OSError("404 for %s" % url)
            with open(dest, "wb") as f:
                f.write(serve[url])
        return fetch

    def test_cache_hit_needs_no_fetch(self):
        os.makedirs(os.path.join(self.cache, "iso"))
        with open(os.path.join(self.cache, "iso", debiso.FILE), "wb") as f:
            f.write(self.payload)
        calls = []
        path = debiso.get(self.cache, fetch=self.fake(calls), downloads=self.dir, log=self.log.append)
        self.assertEqual(path, os.path.join(self.cache, "iso", debiso.FILE))
        self.assertEqual(calls, [])

    def test_local_copy_is_verified_and_source_is_untouched(self):
        src = os.path.join(self.dir, debiso.FILE)
        with open(src, "wb") as f:
            f.write(self.payload)
        before = os.stat(src).st_mtime_ns
        calls = []
        path = debiso.get(self.cache, local=src, fetch=self.fake(calls), log=self.log.append)
        self.assertEqual(_read(path), self.payload)
        self.assertEqual(calls, [])
        self.assertEqual(os.stat(src).st_mtime_ns, before)

    def test_wrong_local_file_is_refused(self):
        src = os.path.join(self.dir, "other.iso")
        with open(src, "wb") as f:
            f.write(b"not the installer")
        with self.assertRaises(debiso.IsoError):
            debiso.get(self.cache, local=src, fetch=self.fake([]), log=self.log.append)
        self.assertFalse(os.path.exists(os.path.join(self.cache, "iso", debiso.FILE)))

    def test_download_when_nothing_local(self):
        calls = []
        path = debiso.get(self.cache, fetch=self.fake(calls), downloads=os.path.join(self.dir, "none"),
                          log=self.log.append)
        self.assertEqual(_read(path), self.payload)
        self.assertEqual(calls, [debiso.DIRS[0] + "SHA256SUMS", debiso.DIRS[0] + debiso.FILE])
        self.assertFalse(os.path.exists(path + ".part"))

    def test_archive_used_when_release_is_missing(self):
        calls = []
        fetch = self.fake(calls, fail={debiso.DIRS[0] + "SHA256SUMS"})
        path = debiso.get(self.cache, fetch=fetch, downloads=os.path.join(self.dir, "none"), log=self.log.append)
        self.assertEqual(_read(path), self.payload)
        self.assertEqual(calls[-2:], [debiso.DIRS[1] + "SHA256SUMS", debiso.DIRS[1] + debiso.FILE])

    def test_sums_must_list_the_pinned_hash(self):
        calls = []
        fetch = self.fake(calls, sums_text=self.sums(digest="0" * 64))
        with self.assertRaises(debiso.IsoError):
            debiso.get(self.cache, fetch=fetch, downloads=os.path.join(self.dir, "none"), log=self.log.append)
        self.assertNotIn(debiso.DIRS[0] + debiso.FILE, calls)

    def test_corrupt_download_is_not_kept(self):
        calls = []
        fetch = self.fake(calls, iso=b"corrupted")
        with self.assertRaises(debiso.IsoError):
            debiso.get(self.cache, fetch=fetch, downloads=os.path.join(self.dir, "none"), log=self.log.append)
        iso_dir = os.path.join(self.cache, "iso")
        self.assertFalse(os.path.exists(os.path.join(iso_dir, debiso.FILE)))
        self.assertEqual([n for n in os.listdir(iso_dir) if n.endswith(".part")], [])

    def test_pinned_constants(self):
        self.assertEqual(PINNED, (737456128, "f4e05f67b5c74e3ff7b24c2a8f889960f9eb31fe0c1ac8513d27d5656958b6b3"))
        self.assertEqual(debiso.VERSION, "13.8.0")
        self.assertEqual(debiso.CODENAME, "trixie")
        self.assertEqual(debiso.FILE, "debian-13.8.0-arm64-netinst.iso")


if __name__ == "__main__":
    unittest.main()
