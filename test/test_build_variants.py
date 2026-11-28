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
import tempfile
import unittest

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

    def test_log_loop_saves_to_perch_partitions_only(self):
        """The loop with a stand-in BusyBox: it mounts what is named PERCH, writes a numbered file, unmounts."""
        loop = os.path.join(build.REPO, "initramfs", "target-log", "loop")
        with tempfile.TemporaryDirectory() as d:
            disk = os.path.join(d, "disk")
            os.makedirs(os.path.join(disk, "perch", "logs"))
            for n in range(1, 13):
                open(os.path.join(disk, "perch", "logs", "target-%04d.dmesg" % n), "w").close()
            sysd = os.path.join(d, "sys")
            for name, label in (("sda2", "PERCH"), ("sda3", "ROOT")):
                os.makedirs(os.path.join(sysd, name))
                with open(os.path.join(sysd, name, "uevent"), "w") as f:
                    f.write("PARTNAME=%s\n" % label)
            box = os.path.join(d, "busybox")
            with open(box, "w") as f:
                f.write('#!/bin/sh\ncmd=$1; shift\ncase $cmd in\n'
                        'mount) echo "mount $*" >> "%(d)s/calls"; rm -rf "%(d)s/mnt"; cp -r "%(d)s/disk" "%(d)s/mnt";;\n'
                        'umount) echo "umount $*" >> "%(d)s/calls"; rm -rf "%(d)s/disk"; mv "%(d)s/mnt" "%(d)s/disk";;\n'
                        'dmesg) echo "[ 1.0] hello from the kernel";;\n'
                        'sleep) :;;\n*) exec "$cmd" "$@";;\nesac\n' % {"d": d})
            os.chmod(box, 0o755)
            with open(loop) as f:
                text = f.read()
            for old, new in (("B=/bin/busybox", "B=" + box), ("/mnt", d + "/mnt"), ("/sys/class/block", sysd),
                             ('"/num-$2"', '"%s/num-$2"' % d), ('"/told-$2"', '"%s/told-$2"' % d),
                             ('[ -b "/dev/$d" ]', "true"), ("/dev/kmsg", d + "/kmsg"),
                             ('cat /proc/uptime', 'echo 7'), ('$B cat /proc/cmdline', 'echo cmdline')):
                text = text.replace(old, new)
            script = os.path.join(d, "loop")
            with open(script, "w") as f:
                f.write(text)
            subprocess.run(["sh", script], env=dict(os.environ, ROUNDS="3"), check=True, timeout=60)
            logs = sorted(os.listdir(os.path.join(disk, "perch", "logs")))
            self.assertEqual(logs[-1], "target-0013.dmesg")   # one file for this start, rewritten each round
            self.assertEqual(logs[0], "target-0004.dmesg")    # the ten newest stay
            with open(os.path.join(disk, "perch", "logs", "target-0013.dmesg")) as f:
                self.assertIn("hello from the kernel", f.read())
            with open(os.path.join(d, "calls")) as f:
                calls = f.read().splitlines()
            self.assertEqual(len([c for c in calls if c.startswith("mount ")]), 3)
            self.assertEqual(len([c for c in calls if c.startswith("umount ")]), 3)
            self.assertTrue(all("/dev/sda2" in c for c in calls if c.startswith("mount ")), calls)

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


if __name__ == "__main__":
    unittest.main()
