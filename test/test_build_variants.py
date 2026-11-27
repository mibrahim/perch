# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Image names of the device tree variants (perch/build.py), Debian's device trees per board, and
the walk through Perch's text menu that perch/qemutest.py makes to find every entry (checked with a
fake console).

Run from the project root:  python3 -m unittest discover -s test -p test_build_variants.py
"""

import os
import re
import shutil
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
        if key == "0" and self.stack:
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
    "  1) Debian GNU/Linux (perch test)  [vdb1]\n"
    "  2) Kernel partition vdb3 priority 10, tries 0, successful 1  [vdb3]\n"
    "  m1) Advanced options for Debian GNU/Linux >  (2 entries)  [vdb1]\n"
    "  m2) Installers >  (1 entry)  [vdb2]\n"
    "  s) rescue shell   r) rescan   i) info   b) reboot   p) power off   t) test options\n"
)
ADVANCED = (
    "  == Advanced options for Debian GNU/Linux ==  [vdb1]\n"
    "  3) Debian GNU/Linux, with Linux 6.1  [vdb1]\n"
    "  m3) Nested >  (1 entry)  [vdb1]\n"
    "  0) back\n"
)
NESTED = (
    "  == Nested ==  [vdb1]\n"
    "  4) Debian GNU/Linux, recovery mode  [vdb1]\n"
    "  0) back\n"
)
INSTALLERS = (
    "  == Installers ==  [vdb2]\n"
    "  5) Installer, no submenu  [vdb2]\n"
    "  0) back\n"
)
TESTS = (
    "  == Test options ==\n"
    "  6) Perch itself  [handover test: should show this menu again]\n"
    "  k) handover self-test  [variant: default]\n"
    "  0) back\n"
)


def fake_menu(**kw):
    views = {
        "main": (MAIN, {"m1": "adv", "m2": "inst", "t": "test"}),
        "adv": (ADVANCED, {"m3": "nested"}),
        "nested": (NESTED, {}),
        "inst": (INSTALLERS, {}),
        "test": (TESTS, {}),
    }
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
        self.assertEqual(sorted(int(n) for n, _t in entries), [1, 2, 3, 4, 5, 6])
        self.assertIn(("6", "Perch itself  [handover test: should show this menu again]"), entries)
        self.assertIn(("4", "Debian GNU/Linux, recovery mode  [vdb1]"), entries)
        self.assertEqual(con.cur, "main")
        self.assertEqual(con.stack, [])
        self.assertEqual(con.sent, ["m1", "m3", "0", "0", "m2", "0", "t", "0"])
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
            self.assertEqual(len(entries), 6, "chunk %d" % chunk)

    def test_submenu_and_test_lines_are_not_entries(self):
        text = "  0) back\n  m1) Advanced >  (2 entries)  [vdb1]\n  s) rescue shell\n"
        self.assertEqual(qemutest.MENU_ENTRY.findall(text), [])
        self.assertEqual(qemutest.MENU_SUBMENU.findall(text), ["m1"])

    def test_main_view_has_submenus_and_no_self_entry(self):
        self.assertIsNotNone(qemutest.MENU_SUBMENU.search(MAIN))
        self.assertIsNone(re.search(qemutest.SELF, MAIN))

    def test_entry_in_a_submenu_is_found_by_its_title(self):
        con = fake_menu()
        view, pos = read_main(con)
        entries, _pos = qemutest.collect_entries(con, view, pos)
        sel = [n for n, t in entries if re.search(r"with Linux 6\.1  \[vdb1", t)]
        self.assertEqual(sel, ["3"])

    def test_missing_prompt_is_an_error(self):
        con = fake_menu(silent=["adv"])
        view, pos = read_main(con)
        with self.assertRaises(qemutest.MenuError):
            qemutest.collect_entries(con, view, pos)

    def test_too_deep_is_an_error(self):
        # a submenu that opens itself, over and over
        views = {"main": ("  m1) a >  (1 entry)\n", {"m1": "a"}), "a": ("  m1) a >  (1 entry)\n", {"m1": "a"})}
        con = FakeConsole(views)
        view, pos = read_main(con)
        with self.assertRaises(qemutest.MenuError):
            qemutest.collect_entries(con, view, pos)


if __name__ == "__main__":
    unittest.main()
