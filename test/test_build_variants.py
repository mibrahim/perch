# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Image names of the device tree variants (perch/build.py), Debian's device trees per board, and
the walk through Perch's text menu that perch/qemutest.py makes to find every entry (checked with a
fake console).

Run from the project root:  python3 -m unittest discover -s test -p test_build_variants.py
"""

import gzip
import os
import re
import shutil
import subprocess
import sys
import struct
import tempfile
import unittest
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from perch import build, image, qemutest  # noqa: E402


class ImageNameTest(unittest.TestCase):
    def test_standard_variant_is_minimal_for_the_default_kernel_only(self):
        self.assertEqual(build.standard_dtb("kukui", "chromebook"), "minimal")
        self.assertEqual(build.standard_dtb("kukui", "stable"), "stock")
        self.assertEqual(build.standard_dtb("kukui", "backports"), "stock")

    def test_dtb_tag(self):
        self.assertIsNone(build.dtb_tag("minimal", "minimal"))
        self.assertIsNone(build.dtb_tag("stock", "stock"))
        self.assertEqual(build.dtb_tag("stock", "minimal"), "stockdtb")
        self.assertEqual(build.dtb_tag("minimal", "stock"), "minimal")

    def test_image_tag_joins_iso_and_device_tree_parts(self):
        self.assertEqual(build.image_tag("debian", "minimal", "minimal"), "debian")
        self.assertEqual(build.image_tag("debian", "stock", "minimal"), "debian-stockdtb")
        self.assertEqual(build.image_tag(None, "stock", "minimal"), "stockdtb")
        self.assertEqual(build.image_tag(None, "minimal", "stock"), "minimal")
        self.assertIsNone(build.image_tag(None, "stock", "stock"))

    def test_image_names(self):
        def name(iso, variant, flavour="chromebook"):
            standard = build.standard_dtb("kukui", flavour)
            return image.image_name(flavour, "img", build.image_tag(iso, variant, standard))

        self.assertEqual(name(None, "minimal"), "perch-kukui-chromebook.img")
        self.assertEqual(name("debian", "minimal"), "perch-kukui-chromebook-debian.img")
        self.assertEqual(name("debian", "stock"), "perch-kukui-chromebook-debian-stockdtb.img")
        self.assertEqual(name(None, "stock"), "perch-kukui-chromebook-stockdtb.img")
        self.assertEqual(name(None, "minimal", "stable"), "perch-arm64-stable-minimal.img")
        self.assertEqual(name(None, "stock", "stable"), "perch-arm64-stable.img")


class FindDtbTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.makedirs(os.path.join(self.dir, "mediatek"))
        os.makedirs(os.path.join(self.dir, "qcom"))
        for p in ("mediatek/mt8183-kukui-jacuzzi-kappa.dtb", "qcom/sc7180-trogdor.dtb", "flat.dtb"):
            open(os.path.join(self.dir, p), "w").close()

    def test_finds_vendor_folders_and_flat_files(self):
        self.assertEqual(build.find_dtb(self.dir, "mt8183-kukui-jacuzzi-kappa.dtb"),
                         os.path.join(self.dir, "mediatek", "mt8183-kukui-jacuzzi-kappa.dtb"))
        self.assertEqual(build.find_dtb(self.dir, "sc7180-trogdor.dtb"),
                         os.path.join(self.dir, "qcom", "sc7180-trogdor.dtb"))
        self.assertEqual(build.find_dtb(self.dir, "flat.dtb"), os.path.join(self.dir, "flat.dtb"))

    def test_none_when_debian_lacks_the_tree(self):
        self.assertIsNone(build.find_dtb(self.dir, "mt8183-kukui-krane.dtb"))


class InstallerOverlayTest(unittest.TestCase):
    """What Perch appends to the Debian installer's initramfs for an ISO in a DEBIAN-ISO partition."""

    LINE = '\tdevices="$(list-devices usb-partition; list-devices disk)"\n'

    def test_archives(self):
        keep = gzip.decompress(build.di_overlay("di-keep.gz"))
        media = gzip.decompress(build.di_overlay("di-media.gz"))
        for data in (keep, media):
            self.assertTrue(data.startswith(b"070701"))
            self.assertIn(b"TRAILER!!!\0", data)
            # a preseed file makes the installer use one console only (on a Chromebook the serial port)
            self.assertNotIn(b"preseed.cfg", data)
        self.assertIn(b"usr/lib/partman/update.d/20perch-cros\0", keep)
        self.assertNotIn(b"perch-media", keep)  # a stick's installer finds its media as it always does
        for name in (b"usr/lib/debian-installer-startup.d/S34perch-media\0", b"usr/bin/perch-media\0"):
            self.assertIn(name, media)

    def test_casper_modules_archive(self):
        data = gzip.decompress(build.di_overlay("ub-modules.gz"))
        self.assertTrue(data.startswith(b"070701"))
        name = b"conf/conf.d/zz-perch-modules\0"
        at = data.index(name)
        self.assertEqual(int(data[at - 110 + 14:at - 110 + 22], 16) & 0o777, 0o644)  # the cpio header's mode
        with open(os.path.join(build.REPO, "initramfs", "casper", "zz-perch-modules"), "rb") as f:
            self.assertIn(f.read(), data)
        self.assertIn("ub-modules.gz", build.INITRAMFS_OVERLAYS)  # Perch's initramfs carries it for installer_additions

    def test_partitioner_keeps_chromeos_kernel_partitions(self):
        hook = os.path.join(build.REPO, "initramfs", "debian-installer", "partman-cros-keep")
        with tempfile.TemporaryDirectory() as d:
            cases = [  # id, name, method, method-old, method afterwards
                ("a", "KERN-A", None, "cros", "cros"),             # guided partitioning set it aside
                ("b", "PERCH-KERN-A", None, None, "cros"),         # Perch's, whatever the history
                ("c", "PERCH-KERN-B", "ext4", "cros", "ext4"),     # the user's choice stays
                ("d", "DEBIAN-ISO", None, None, None),
                ("e", "", None, "format", None)]
            for pid, name, method, old, want in cases:
                os.mkdir(os.path.join(d, pid))
                for fname, text in (("method", method), ("method-old", old)):
                    if text:
                        with open(os.path.join(d, pid, fname), "w") as f:
                            f.write(text + "\n")
                subprocess.run(["sh", hook, d, "1", pid, "1000", "primary", "unknown", "/dev/vda1", name], check=True)
                path = os.path.join(d, pid, "method")
                got = None
                if os.path.exists(path):
                    with open(path) as f:
                        got = f.read().strip()
                self.assertEqual(got, want, (pid, name))
            self.assertEqual(subprocess.run(["sh", hook, d, "1", "free-space", "1", "pri/log", "free", "", ""]).returncode, 0)

    def test_log_capture_archive(self):
        data = gzip.decompress(build.di_overlay("di-log.gz", b"ELF busybox"))
        for name in (b"conf/conf.d/zz-perch-log\0", b"usr/lib/debian-installer-startup.d/S11perch-log\0",
                     b"perch-log/start\0", b"perch-log/loop\0", b"perch-log/busybox\0"):
            self.assertIn(name, data)
        self.assertIn(b"ELF busybox", data)
        self.assertNotIn("di-log.gz", build.INITRAMFS_OVERLAYS)
        with self.assertRaises(ValueError):
            build.di_overlay("di-log.gz")

    def run_log_loop(self, want, disks, rounds=4, appear=None):
        """The capture loop with a stand-in BusyBox over fake disks. disks: {disk: (partition number, GUID)} of
        one PERCH partition each; want: the PARTUUID on the command line or None. Returns {partition: its log
        names}, the mounted devices in order, and the newest log's text per partition."""
        loop = os.path.join(build.REPO, "initramfs", "target-log", "loop")
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        sysd, dev, state = (os.path.join(d, x) for x in ("sys", "dev", "state"))
        for x in (sysd, dev, state, os.path.join(d, "class")):
            os.makedirs(x)
        parts = {}
        for disk, (num, guid) in disks.items():
            name = "%s%d" % (disk, num)
            parts[name] = os.path.join(d, "fs-" + name)
            os.makedirs(os.path.join(parts[name], "perch", "logs"))
            for n in range(1, 13):
                open(os.path.join(parts[name], "perch", "logs", "target-%04d.dmesg" % n), "w").close()
            real = os.path.join(d, "devices", disk, name)
            os.makedirs(real)
            with open(os.path.join(real, "uevent"), "w") as f:
                f.write("PARTNAME=PERCH\n")
            with open(os.path.join(real, "partition"), "w") as f:
                f.write("%d\n" % num)
            os.symlink(real, os.path.join(sysd, name))
            open(os.path.join(dev, name), "w").close()
            table = bytearray(64 * 512)  # a GPT: the header at LBA 1, entries of 128 bytes from LBA 2
            struct.pack_into("<QII", table, 512 + 72, 2, 128, 128)
            table[1024 + (num - 1) * 128 + 16:1024 + (num - 1) * 128 + 32] = uuid.UUID(guid).bytes_le
            with open(os.path.join(dev, disk), "wb") as f:
                f.write(table)
        cmdline = os.path.join(d, "cmdline")
        with open(cmdline, "w") as f:
            f.write(("perch.log=%s " % want if want else "") + "--- quiet\n")
        box = os.path.join(d, "busybox")
        # the other applets are the real ones of the BusyBox that goes into the capture, where it runs here
        real = os.path.join(build.REPO, "build", "pkgs", "busybox-static", "usr", "bin", "busybox")
        try:
            applet = real if subprocess.run([real, "true"], timeout=60).returncode == 0 else ""
        except OSError:
            applet = ""
        with open(box, "w") as f:
            f.write('#!/bin/sh\ncmd=$1; shift\ncase $cmd in\n'
                    'mount) for a; do case $a in %(dev)s/*) p=${a##*/};; esac; done; echo "$p" >> "%(d)s/calls"; '
                    'echo "$p" > "%(d)s/current"; rm -rf "%(d)s/mnt"; cp -r "%(d)s/fs-$p" "%(d)s/mnt";;\n'
                    'umount) p=$(cat "%(d)s/current"); rm -rf "%(d)s/fs-$p"; mv "%(d)s/mnt" "%(d)s/fs-$p";;\n'
                    'dmesg) echo "[ 1.0] hello from the kernel";;\n'
                    'cut) echo 7;;\nsleep) :;;\n*) exec %(applet)s "$cmd" "$@";;\nesac\n'
                    % {"d": d, "dev": dev, "applet": applet})
        os.chmod(box, 0o755)
        env = dict(os.environ, B=box, SYS=sysd, DEVDIR=dev, MNT=d + "/mnt", STATE=state, CMDLINE=cmdline,
                   KMSG=d + "/kmsg", BLOCKTEST="-f", WAIT="2", ROUNDS=str(rounds), PAUSE="0")
        subprocess.run(["sh", loop], env=env, check=True, timeout=60)
        logs = {n: sorted(os.listdir(os.path.join(p, "perch", "logs"))) for n, p in parts.items()}
        calls = []
        if os.path.exists(d + "/calls"):
            with open(d + "/calls") as f:
                calls = f.read().split()
        texts = {}
        for n, p in parts.items():
            with open(os.path.join(p, "perch", "logs", logs[n][-1])) as f:
                texts[n] = f.read()
        return logs, calls, texts

    STICK = "11111111-2222-3333-4444-555566667777"
    EMMC = "aaaaaaaa-bbbb-cccc-dddd-eeeeffff0000"

    def test_log_loop_writes_only_to_the_perch_it_was_told(self):
        disks = {"mmcblk0p": (3, self.EMMC), "sda": (2, self.STICK)}
        logs, calls, texts = self.run_log_loop(self.STICK.upper(), disks)
        self.assertEqual(calls, ["sda2"] * 4)
        self.assertEqual(logs["sda2"][-1], "target-0013.dmesg")  # one file for this start, rewritten each round
        self.assertEqual(logs["sda2"][0], "target-0004.dmesg")   # the ten newest stay
        self.assertEqual(len(logs["mmcblk0p3"]), 12)             # the other disk's Perch is not touched
        self.assertIn("written to sda2, the PERCH partition Perch started from", texts["sda2"])
        self.assertIn("hello from the kernel", texts["sda2"])

    def test_log_loop_falls_back_when_the_named_partition_does_not_appear(self):
        logs, calls, texts = self.run_log_loop("00000000-0000-0000-0000-000000000000",
                                               {"mmcblk0p": (3, self.EMMC), "sda": (2, self.STICK)}, rounds=5)
        self.assertEqual(calls, ["mmcblk0p3"] * 3)  # two rounds of waiting, then the first one
        self.assertIn("another PERCH partition", texts["mmcblk0p3"])
        self.assertEqual(len(logs["sda2"]), 12)

    def test_log_loop_without_a_named_partition_uses_the_first(self):
        _logs, calls, texts = self.run_log_loop(None, {"sda": (2, self.STICK), "sdb": (2, self.EMMC)}, rounds=2)
        self.assertEqual(calls, ["sda2"] * 2)
        self.assertIn("Perch named none", texts["sda2"])

    def test_media_helper_leaves_usb_drives_to_the_installer(self):
        helper = os.path.join(build.REPO, "initramfs", "debian-installer", "perch-media")
        with tempfile.TemporaryDirectory() as d:
            block = os.path.join(d, "class")
            os.makedirs(block)
            for name, parent, label in (("mmcblk0p4", "platform/mmc", "DEBIAN-ISO"), ("sda3", "pci/usb1/1-1", "DEBIAN-ISO"),
                                        ("mmcblk0p3", "platform/mmc", "PERCH")):
                real = os.path.join(d, "devices", parent, name)
                os.makedirs(real)
                with open(os.path.join(real, "uevent"), "w") as f:
                    f.write("DEVNAME=%s\nPARTNAME=%s\n" % (name, label))
                os.symlink(real, os.path.join(block, name))
            r = subprocess.run(["sh", helper], env=dict(os.environ, PERCH_SYSBLOCK=block), check=True,
                               capture_output=True, text=True)
            self.assertEqual(r.stdout.split(), ["/dev/mmcblk0p4"])

    def test_hook_adds_the_partition_to_the_media_search_only_when_the_line_is_known(self):
        hook = os.path.join(build.REPO, "initramfs", "debian-installer", "S34perch-media")
        with tempfile.TemporaryDirectory() as d:
            logger = os.path.join(d, "logger")
            with open(logger, "w") as f:
                f.write("#!/bin/sh\n:\n")
            os.chmod(logger, 0o755)
            for text, changed in ((self.LINE, True), ("devices=$(list-devices cd)\n", False)):
                target = os.path.join(d, "postinst")
                with open(target, "w") as f:
                    f.write(text)
                env = {"PATH": d + os.pathsep + os.environ["PATH"], "PERCH_CDROM_DETECT": target}
                subprocess.run(["sh", hook], env=env, check=True)
                with open(target) as f:
                    got = f.read()
                self.assertEqual("perch-media; list-devices usb-partition" in got, changed, got)
                if not changed:
                    self.assertEqual(got, text)


class FakeConsole:
    """Answers like Perch's menu on the serial console: each command's output is followed by
    "Choose: ". Output is delivered in chunks of `chunk` lines, one chunk per wait_for poll, as a
    slow console would, so a reader that does not wait for the prompt would see half a view.
    views: name -> (text, {key: child view name}); "0" goes back up; a number boots."""

    def __init__(self, views, chunk=2, silent=()):
        self.views = views
        self.chunk = chunk
        self.silent = set(silent)  # views printed without the prompt
        self.stack = []
        self.cur = "main"
        self.sent = []
        self.booted = []
        self.buf = ""
        self.pending = []
        self._print("boot log\n", self.cur)

    def _print(self, text, view):
        lines = (text + self._view(view)).splitlines(True)
        self.pending = ["".join(lines[i:i + self.chunk]) for i in range(0, len(lines), self.chunk)]

    def _view(self, name):
        text = self.views[name][0]
        return text if name in self.silent else text + qemutest.MENU_PROMPT

    def send(self, text):
        key = text.strip()
        self.sent.append(key)
        if (key == "0" or (key == "" and self.cur == "info")) and self.stack:
            self.cur = self.stack.pop()
        elif key in self.views[self.cur][1]:
            self.stack.append(self.cur)
            self.cur = self.views[self.cur][1][key]
        elif key.isdigit():
            self.booted.append(key)
            self.pending = ["booting %s\n" % key]
            return
        else:
            self.pending = ["unknown command %r\n" % key + self._view(self.cur)]
            return
        self._print("", self.cur)

    def wait_for(self, pattern, timeout, start=0):
        rx = re.compile(pattern)
        while True:
            m = rx.search(self.buf, start)
            if m or not self.pending:
                return m
            self.buf += self.pending.pop(0)


MAIN = (
    "Perch\n\n"
    "Internal storage\n"
    "  1) Debian 13                                 (m1: more)\n"
    "  5) Other system\n"
    "  m) More...\n\n"
)
ADVANCED = (
    "  == Debian 13 ==\n"
    "  1) Debian GNU/Linux (perch test)\n"
    "  m3) Advanced options for Debian GNU/Linux >\n"
    "  0) back\n"
)
NESTED = (
    "  == Advanced options for Debian GNU/Linux ==\n"
    "  3) Debian GNU/Linux, with Linux 6.1\n"
    "  4) Debian GNU/Linux, with Linux 6.1 (recovery mode)\n"
    "  0) back\n"
)
MORE = (
    "  == More ==\n"
    "  o) Settings >\n"
    "  i) Information\n"
    "  t) Test options and self-test\n"
    "  p) Power off\n"
    "  0) back\n"
)
INFO = "== Perch\nentries not in the menu:\n  2) Kernel partition vdb3\nPress Enter to return to the menu."
TESTS = (
    "  == test options ==\n"
    "  6) Perch itself  [handover test: should show this menu again]\n"
    "  k) handover self-test: Perch starts itself\n"
    "  0) back\n"
)


def fake_menu(**kw):
    views = {
        "main": (MAIN, {"m1": "adv", "m": "more"}),
        "adv": (ADVANCED, {"m3": "nested"}),
        "nested": (NESTED, {}),
        "more": (MORE, {"i": "info", "t": "test"}),
        "info": (INFO, {"": "more"}),
        "test": (TESTS, {}),
    }
    kw.setdefault("silent", [])
    kw["silent"] = list(kw["silent"]) + ["info"]
    return FakeConsole(views, **kw)


def read_main(con):
    """The main view as run_scenario reads it: the first prompt."""
    m = con.wait_for(re.escape(qemutest.MENU_PROMPT), 1)
    return con.buf[:m.end()], m.end()


class MenuWalkTest(unittest.TestCase):
    def setUp(self):  # the pause before typing is for a real serial port only
        settle, qemutest.MENU_SETTLE = qemutest.MENU_SETTLE, 0
        self.addCleanup(setattr, qemutest, "MENU_SETTLE", settle)

    def test_collects_every_entry_and_returns_to_the_main_view(self):
        con = fake_menu()
        view, pos = read_main(con)
        entries, pos = qemutest.collect_entries(con, view, pos)
        self.assertEqual(sorted({int(n) for n, _t in entries}), [1, 2, 3, 4, 5, 6])
        self.assertIn(("1", "Debian 13"), entries)
        self.assertIn(("1", "Debian GNU/Linux (perch test)"), entries)
        self.assertIn(("2", "Kernel partition vdb3"), entries)
        self.assertIn(("6", "Perch itself  [handover test: should show this menu again]"), entries)
        self.assertEqual(con.cur, "main")
        self.assertEqual(con.stack, [])
        self.assertEqual(con.sent, ["m1", "m3", "0", "0", "m", "i", "", "t", "0", "0"])
        self.assertEqual(con.booted, [])

    def test_offset_after_the_walk_is_the_main_prompt(self):
        con = fake_menu()
        view, pos = read_main(con)
        _entries, pos = qemutest.collect_entries(con, view, pos)
        self.assertEqual(con.buf[pos - len(qemutest.MENU_PROMPT):pos], qemutest.MENU_PROMPT)
        self.assertEqual(pos, len(con.buf))

    def test_chunked_output_is_read_whole(self):
        for chunk in (1, 2, 3, 50):
            con = fake_menu(chunk=chunk)
            view, pos = read_main(con)
            entries, _pos = qemutest.collect_entries(con, view, pos)
            self.assertEqual(len({n for n, _t in entries}), 6, "chunk %d" % chunk)

    def test_submenu_lines_are_not_entries(self):
        text = "  0) back\n  m1) Advanced >\n  s) Rescue shell\n  m) More...\n"
        self.assertEqual(qemutest.MENU_ENTRY.findall(text), [])

    def test_entry_in_a_submenu_is_found_by_its_title(self):
        con = fake_menu()
        view, pos = read_main(con)
        entries, _pos = qemutest.collect_entries(con, view, pos)
        sel = [n for n, t in entries if re.search(qemutest.GRUB_ADV, t)]
        self.assertEqual(sel, ["3"])

    def test_missing_prompt_is_an_error(self):
        con = fake_menu(silent=["adv"])
        view, pos = read_main(con)
        with self.assertRaises(qemutest.MenuError):
            qemutest.collect_entries(con, view, pos)

    def test_too_deep_is_an_error(self):
        # a chain of submenus deeper than the walker follows
        views = {"main": ("  m1) a >\n", {"m1": "v1"})}
        for i in range(1, 12):
            views["v%d" % i] = ("  m%d) a >\n" % (i + 1), {"m%d" % (i + 1): "v%d" % (i + 1)})
        views["v12"] = ("  0) back\n", {})
        con = FakeConsole(views)
        view, pos = read_main(con)
        with self.assertRaises(qemutest.MenuError):
            qemutest.collect_entries(con, view, pos)


def make_iso(path):
    """A file that passes image.check_iso: the ISO 9660 magic at 32769, and nothing else."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.seek(32769)
        f.write(b"CD001")
    return path


class AdditionalIsoTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_cli_passes_absolute_paths_and_keeps_their_order(self):
        from unittest import mock
        from perch import cli
        a = make_iso(os.path.join(self.dir, "ubuntu-26.04.1-desktop-arm64.iso"))
        b = make_iso(os.path.join(self.dir, "fedora-44-arm64.iso"))
        cwd = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.object(build, "build") as built:
            cli.main(["build", "--kernel", "perch", "--additional-iso", "ubuntu-26.04.1-desktop-arm64.iso",
                      "--additional-iso", os.path.relpath(b, self.dir)])
        self.assertEqual(built.call_args.kwargs["additional_isos"], [a, b])
        self.assertIsNone(built.call_args.kwargs["iso"])

    def test_cli_without_the_option_passes_none_as_an_empty_list(self):
        from unittest import mock
        from perch import cli
        with mock.patch.object(build, "build") as built:
            cli.main(["build", "--kernel", "perch"])
        self.assertEqual(built.call_args.kwargs["additional_isos"], [])

    def test_cli_refuses_a_missing_file_and_a_non_iso_before_building(self):
        from unittest import mock
        from perch import cli
        bad = os.path.join(self.dir, "notes.txt")
        with open(bad, "w") as f:
            f.write("not an image\n")
        for path, words in ((os.path.join(self.dir, "missing.iso"), "no such file"), (bad, "not an ISO 9660")):
            with self.subTest(path=path), mock.patch.object(build, "build") as built:
                with self.assertRaises(SystemExit) as cm:
                    cli.main(["build", "--kernel", "perch", "--additional-iso", path])
                self.assertIn(words, str(cm.exception))
                self.assertIn(path, str(cm.exception))
                built.assert_not_called()

    def test_rejected_with_iso_no_iso_or_lite(self):
        iso = make_iso(os.path.join(self.dir, "debian.iso"))
        extra = make_iso(os.path.join(self.dir, "ubuntu.iso"))
        for kw in ({"iso": iso}, {"no_iso": True}, {"lite": True}):
            with self.subTest(kw=kw):
                with self.assertRaises(SystemExit) as cm:
                    build.build(additional_isos=[extra], **kw)
                self.assertIn("--additional-iso", str(cm.exception))

    def test_partition_names_follow_the_order(self):
        self.assertEqual(build.additional_iso_plan(["/a.iso", "/b.iso", "/c.iso"]),
                         [("PERCH-ISO", "/a.iso"), ("PERCH-ISO-2", "/b.iso"), ("PERCH-ISO-3", "/c.iso")])
        self.assertEqual(build.additional_iso_plan([]), [])

    def test_partition_size_is_rounded_up_to_whole_mib(self):
        self.assertEqual(build.iso_sectors(0), 0)
        self.assertEqual(build.iso_sectors(1), 2048)
        self.assertEqual(build.iso_sectors(1 << 20), 2048)
        self.assertEqual(build.iso_sectors((1 << 20) + 1), 4096)

    def test_name_part_of_an_iso_file(self):
        self.assertEqual(build.iso_name_part("/x/ubuntu-26.04.1-desktop-arm64.iso"), "ubuntu")
        self.assertEqual(build.iso_name_part("debian-13.8.0-arm64-netinst.iso"), "debian")
        self.assertEqual(build.iso_name_part("_odd.iso"), "iso")

    def test_image_is_tagged_with_the_name_parts(self):
        tag = build.image_tag("-".join(build.iso_name_part(p) for p in ("ubuntu-x.iso", "fedora-y.iso")),
                              "minimal", "minimal")
        self.assertEqual(tag, "ubuntu-fedora")
        self.assertTrue(image.image_name("perch", "img", "ubuntu").endswith("-arm64-ubuntu.img"))


if __name__ == "__main__":
    unittest.main()
