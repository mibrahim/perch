# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""init's text menu: the main view, submenu views and the test options, with submenus registered by
scan_grub. Runs menu() of initramfs/init under BusyBox ash (skipped when it cannot run here).

Run from the project root:  python3 -m unittest discover -s test -p test_menu.py
"""

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUSYBOX = os.path.join(ROOT, "build", "pkgs", "busybox-static", "usr", "bin", "busybox")
FIXTURES = os.path.join(ROOT, "test", "data", "grub")

FOOT_MAIN = "  s) rescue shell   r) rescan   i) info   b) reboot   p) power off   t) test options"
FOOT_SUB = "  s) rescue shell   r) rescan   i) info   b) reboot   p) power off"

# Two disks, each with a top-level entry and an "Advanced options" submenu of the same title.
DISK_A = """menuentry 'Debian' {
	linux /boot/a-top ro
}
submenu 'Advanced options' {
	menuentry 'Plain' {
		linux /boot/a-plain ro
	}
	submenu 'Expert' {
		menuentry 'Deep' {
			linux /boot/a-deep ro
		}
	}
}
"""
DISK_B = """menuentry 'Debian B' {
	linux /boot/b-top ro
}
submenu 'Advanced options' {
	menuentry 'Plain B' {
		linux /boot/b-plain ro
	}
}
"""

# Perch's own entry, the last one (number 6 in the two-disk scans above).
SELF = ("add_entry 'Perch itself  [handover test: should show this menu again]' self /dev/sdz '' '' '' sdz\n"
        "SELF_N=$NENT\n")


def busybox_runs():
    try:
        return subprocess.run([BUSYBOX, "true"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@unittest.skipUnless(busybox_runs(), "BusyBox does not run here")
class MenuTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, "bin")
        os.mkdir(self.bin)
        for applet in subprocess.run([BUSYBOX, "--list"], capture_output=True, text=True,
                                     check=True).stdout.split():
            os.symlink(BUSYBOX, os.path.join(self.bin, applet))

    def run_ash(self, body):
        """Sources init, then runs BODY in one BusyBox ash process; returns its standard output."""
        run = os.path.join(self.tmp, "run")
        shutil.rmtree(run, ignore_errors=True)
        os.makedirs(os.path.join(run, "e"))
        open(os.path.join(run, "disks"), "w").close()
        self.run_dir = run
        script = ('PERCH_SOURCE_ONLY=1; PERCH_RUN="$1"; PERCH_LIB="$2/initramfs"\n'
                  '. "$2/initramfs/init"\n'
                  'out() { printf "%s\\n" "$*"; }; outn() { printf "%s" "$*"; }\n'
                  'INSTALLED=0; NENT=0; SELF_N=""; NMENU=0; VIEW=0; : > "$RUN/menus"\n'
                  + body + "\n")
        r = subprocess.run([os.path.join(self.bin, "ash"), "-c", script, "m", run, ROOT],
                           capture_output=True, text=True, timeout=300, env={"PATH": self.bin})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def disk(self, name, cfg):
        """A filesystem with the GRUB config CFG; the kernels and initrds it names exist. Returns (mount, cfg)."""
        mount = os.path.join(self.tmp, name)
        for f in re.findall(r"^\s*(?:linux|initrd)\s+(\S+)", cfg, re.M):
            path = os.path.join(mount, f.lstrip("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").close()
        cfg_path = os.path.join(mount, "grub.cfg")
        with open(cfg_path, "w") as f:
            f.write(cfg)
        return mount, cfg_path

    @staticmethod
    def scan(part, mount, cfg, where):
        """The shell line that registers the entries of one GRUB config (as scan() does per filesystem)."""
        return "scan_grub %s\n" % " ".join(shlex.quote(x) for x in (part, mount, cfg, where))

    def two_disks(self):
        """Two disks whose GRUB menus both hold an "Advanced options" submenu; then Perch's own entry."""
        a = self.disk("a", DISK_A)
        b = self.disk("b", DISK_B)
        return (self.scan("sda1", *a, "sda1, grub") + self.scan("sdb1", *b, "sdb1, grub") + SELF)

    @staticmethod
    def views(text):
        """The output of each "menu" call (each ends with "@@"), as lists of lines; a header is left out."""
        result = []
        for part in text.split("@@\n")[:-1]:
            lines = part.splitlines()
            rules = [i for i, line in enumerate(lines) if line.startswith("====")]
            if rules:
                lines = lines[rules[1] + 1:]
            result.append(lines)
        return result

    def test_main_view_lists_top_level_entries_and_submenus(self):
        text = self.run_ash(self.two_disks() + "menu\necho @@\n")
        self.assertEqual(self.views(text)[0], [
            "",
            "  1) Debian  [sda1, grub]",
            "  m1) Advanced options >  (2 entries)  [sda1, grub]",
            "  4) Debian B  [sdb1, grub]",
            "  m3) Advanced options >  (1 entries)  [sdb1, grub]",
            "",
            FOOT_MAIN,
            "Choose: ",
        ])

    def test_submenu_and_test_views(self):
        body = (self.two_disks()
                + "VIEW=1\nmenu\necho @@\n"
                + "VIEW=2\nmenu\necho @@\n"
                + "VIEW=3\nmenu\necho @@\n"
                + "VIEW=test\nmenu\necho @@\n")
        sub1, sub2, sub3, test = self.views(self.run_ash(body))
        self.assertEqual(sub1, [
            "",
            "  == Advanced options ==  [sda1, grub]",
            "  2) Advanced options > Plain  [sda1, grub]",
            "  m2) Expert >  (1 entries)  [sda1, grub]",
            "  0) back",
            "",
            FOOT_SUB,
            "Choose: ",
        ])
        self.assertEqual(sub2, [
            "",
            "  == Expert ==  [sda1, grub]",
            "  3) Advanced options > Expert > Deep  [sda1, grub]",
            "  0) back",
            "",
            FOOT_SUB,
            "Choose: ",
        ])
        self.assertEqual(sub3, [
            "",
            "  == Advanced options ==  [sdb1, grub]",
            "  5) Advanced options > Plain B  [sdb1, grub]",
            "  0) back",
            "",
            FOOT_SUB,
            "Choose: ",
        ])
        self.assertEqual(test, [
            "",
            "  == test options ==",
            "  Letters after a number change how it starts (e.g. 1c, 2wv):",
            "    w firmware's device tree   d own tree unchanged   e edit command line   v verbose kernel",
            "    b Debian's device tree     o unchanged tree of Perch's kernel (test images)",
            "    c clean shutdown first     u clean + display driver off     s kexec_file_load",
            "  6) Perch itself  [handover test: should show this menu again]",
            "  k) handover self-test: Perch starts itself (letters work too, e.g. kcu)",
            "  0) back",
            "Choose: ",
        ])

    def test_nested_submenus_and_empty_submenu(self):
        with open(os.path.join(FIXTURES, "nested.cfg")) as f:
            mount, cfg = self.disk("nested", f.read())
        body = (self.scan("sda1", mount, os.path.join(FIXTURES, "nested.cfg"), "sda1, grub")
                + "menu\necho @@\nVIEW=1\nmenu\necho @@\nVIEW=2\nmenu\necho @@\nVIEW=3\nmenu\necho @@\n")
        main, sub1, sub2, sub3 = self.views(self.run_ash(body))
        self.assertEqual(main, [
            "",
            "  1) Top  [sda1, grub]",
            "  m1) Advanced options >  (3 entries)  [sda1, grub]",
            "  5) Bottom  [sda1, grub]",
            "",
            FOOT_MAIN,
            "Choose: ",
        ])
        self.assertEqual(sub1, [
            "",
            "  == Advanced options ==  [sda1, grub]",
            "  2) Advanced options > Plain  [sda1, grub]",
            "  m2) Rescue tools >  (2 entries)  [sda1, grub]",
            "  0) back",
            "",
            FOOT_SUB,
            "Choose: ",
        ])
        self.assertEqual(sub2, [
            "",
            "  == Rescue tools ==  [sda1, grub]",
            "  3) Advanced options > Rescue tools > Shell  [sda1, grub]",
            "  m3) Deeper >  (1 entries)  [sda1, grub]",
            "  0) back",
            "",
            FOOT_SUB,
            "Choose: ",
        ])
        self.assertEqual(sub3, [
            "",
            "  == Deeper ==  [sda1, grub]",
            "  4) Advanced options > Rescue tools > Deeper > Deepest  [sda1, grub]",
            "  0) back",
            "",
            FOOT_SUB,
            "Choose: ",
        ])

    def test_registration_in_menus_file(self):
        text = self.run_ash(self.two_disks())
        self.assertEqual(text, "")
        with open(os.path.join(self.run_dir, "menus")) as f:
            self.assertEqual(f.read(), "1\t0\tsda1, grub\tAdvanced options\n"
                                       "2\t1\tsda1, grub\tExpert\n"
                                       "3\t0\tsdb1, grub\tAdvanced options\n")
        menus = []
        for n in range(1, 7):
            with open(os.path.join(self.run_dir, "e", str(n))) as f:
                menus.append(re.search(r"^MENU=(\d+)$", f.read(), re.M).group(1))
        self.assertEqual(menus, ["0", "1", "2", "0", "3", "0"])

    def test_no_bootable_entries(self):
        text = self.run_ash(SELF + "menu\necho @@\n")
        self.assertEqual(self.views(text)[0], ["", "  No bootable systems found.", "", FOOT_MAIN, "Choose: "])

    def test_view_choices(self):
        body = (self.two_disks()
                + 'for c in m1 m2 0 0 t 0 m9 mx m 3 0; do\n'
                  '  if change_view "$c"; then echo "$c VIEW=$VIEW"; else echo "$c not a view choice"; fi\n'
                  'done\n')
        self.assertEqual(self.run_ash(body).splitlines(), [
            "m1 VIEW=1",
            "m2 VIEW=2",
            "0 VIEW=1",
            "0 VIEW=0",
            "t VIEW=test",
            "0 VIEW=0",
            "Unknown choice 'm9'.",
            "m9 VIEW=0",
            "Unknown choice 'mx'.",
            "mx VIEW=0",
            "Unknown choice 'm'.",
            "m VIEW=0",
            "3 not a view choice",
            "0 VIEW=0",
        ])


if __name__ == "__main__":
    unittest.main()
