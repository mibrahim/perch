# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Tests for initramfs/grub.awk, run under the host awk and under BusyBox awk.

Run from the project root:  python3 -m unittest discover -s test -p 'test_grub.py'
"""

import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AWK_SCRIPT = os.path.join(ROOT, "initramfs", "grub.awk")
FIXTURES = os.path.join(ROOT, "test", "data", "grub")
BUSYBOX = os.path.join(ROOT, "build", "pkgs", "busybox-static", "usr", "bin", "busybox")

U_DEBIAN = "0a1b2c3d-1111-2222-3333-444455556666"
U_FEDORA = "a1b2c3d4-0000-4000-8000-000000000001"

# Expected output per fixture, one string per menu entry (fields joined with tabs). The seventh field is the
# enclosing submenu titles, outermost first, joined by SEP; "-" for a top-level entry.
SEP = "\x1f"
ADV = "Advanced options for Debian GNU/Linux"
EXPECTED = {
    "debian.cfg": [
        f"Debian GNU/Linux\t{U_DEBIAN}\t/boot/vmlinuz-6.1.0-18-amd64\t/boot/initrd.img-6.1.0-18-amd64"
        "\t-\troot=UUID=" + U_DEBIAN + " ro quiet splash\t-",
        f"Advanced options for Debian GNU/Linux > Debian GNU/Linux, with Linux 6.1.0-18-amd64\t{U_DEBIAN}"
        "\t/boot/vmlinuz-6.1.0-18-amd64\t/boot/initrd.img-6.1.0-18-amd64\t-\troot=UUID=" + U_DEBIAN
        + " ro quiet splash\t" + ADV,
        f"Advanced options for Debian GNU/Linux > Debian GNU/Linux, with Linux 6.1.0-18-amd64 (recovery mode)"
        f"\t{U_DEBIAN}\t/boot/vmlinuz-6.1.0-18-amd64\t/boot/initrd.img-6.1.0-18-amd64\t-\troot=UUID="
        + U_DEBIAN + " ro single\t" + ADV,
        f"Advanced options for Debian GNU/Linux > Debian GNU/Linux, with Linux 6.1.0-17-amd64\t{U_DEBIAN}"
        "\t/boot/vmlinuz-6.1.0-17-amd64\t/boot/initrd.img-6.1.0-17-amd64\t-\troot=UUID=" + U_DEBIAN
        + " ro quiet\t" + ADV,
        f"Memory test (memtest86+)\t{U_DEBIAN}\t/boot/memtest86+.bin\t-\t-\t-\t-",
    ],
    "ubuntu-arm64-live.cfg": [
        "Try or Install Ubuntu\t-\t/casper/vmlinuz\t/casper/initrd\t-\t--- quiet splash\t-",
        "Try or Install Ubuntu (safe graphics)\t-\t/casper/vmlinuz\t/casper/initrd\t-\t--- nomodeset quiet splash\t-",
        "Install Ubuntu (OEM) on this machine\t-\t/casper/vmlinuz\t/casper/initrd\t-"
        "\t--- oem-config/enable=true quiet splash\t-",
        "Check disc for defects\t-\t/casper/vmlinuz\t/casper/initrd\t-\t--- integrity-check quiet splash\t-",
    ],
    "fedora.cfg": [
        f"Fedora Linux (6.1.4-200.fc37.x86_64) 37 (Workstation Edition)\t{U_FEDORA}"
        "\t/vmlinuz-6.1.4-200.fc37.x86_64\t/initramfs-6.1.4-200.fc37.x86_64.img\t-"
        "\troot=UUID=a1b2c3d4-0000-4000-8000-000000000002 ro rhgb quiet\t-",
        f"Fedora's rescue (6.1.4-200.fc37.x86_64)\t{U_FEDORA}\t/vmlinuz-6.1.4-200.fc37.x86_64"
        "\t/initramfs-6.1.4-200.fc37.x86_64.img\t-\troot=/dev/mapper/fedora-root ro rd.break=pre-mount\t-",
        f"Fedora (kernel without initrd)\t{U_FEDORA}\t/vmlinuz-0\t-\t-\troot=/dev/sda3\t-",
    ],
    "debian-netinst.cfg": [
        "Graphical install\t-\t/install.a64/gtk/vmlinuz\t/install.a64/gtk/initrd.gz\t-\tvga=788 --- quiet\t-",
        "Install\t-\t/install.a64/vmlinuz\t/install.a64/initrd.gz\t-\t--- quiet\t-",
        "Advanced options ... > ... Graphical expert install\t-\t/install.a64/gtk/vmlinuz"
        "\t/install.a64/gtk/initrd.gz\t-\tpriority=low vga=788 ---\tAdvanced options ...",
        "Advanced options ... > ... Accessible installs > ... Expert install with speech synthesis\t-"
        "\t/install.a64/gtk/vmlinuz\t/install.a64/gtk/initrd.gz\t-\tpriority=low speakup.synth=soft --- quiet"
        "\tAdvanced options ..." + SEP + "... Accessible installs",
        "Rescue mode\t-\t/install.a64/vmlinuz\t/install.a64/initrd.gz\t-\trescue/enable=true --- quiet\t-",
        "bare-title\t-\t/install.a64/vmlinuz\t-\t-\t-\t-",
        "-\t-\t/install.a64/untitled\t-\t-\t-\t-",
    ],
    "edge.cfg": [
        "Boot {slot A} (main)\t5555-6666\t/vmlinuz-5.10\t/initrd.img-5.10\t-\troot=/dev/sda2 ro\t-",
        "Alpha {beta}\t5555-6666\t/vmlinuz-5.15\t/initrd.img-5.15\t/dtbs/board.dtb\troot=UUID=5555-6666 ro\t-",
        "Tab in title\t5555-6666\t/vmlinuz-6.1\t/initrd-6.1.img\t-\tconsole=ttyS0 quiet\t-",
        "Fallback\t5555-6666\t/memtest.bin\t-\t-\t-\t-",
        "Outer > Inner {x} > Deep\t5555-6666\t/boot/deep.img\t-\t-\tquiet\tOuter" + SEP + "Inner {x}",
        "Outer > After inner\t5555-6666\t/boot/after.img\t-\t-\t-\tOuter",
        "Last one\t5555-6666\t/boot/last.img\t-\t-\tro\t-",
    ],
    # two levels of submenus; a submenu without a bootable entry does not show up; a top-level entry after them
    "nested.cfg": [
        "Top\t-\t/boot/top\t-\t-\t-\t-",
        "Advanced options > Plain\t-\t/boot/plain\t-\t-\t-\tAdvanced options",
        "Advanced options > Rescue tools > Shell\t-\t/boot/shell\t/boot/shell.img\t-\t-"
        "\tAdvanced options" + SEP + "Rescue tools",
        "Advanced options > Rescue tools > Deeper > Deepest\t-\t/boot/deepest\t-\t-\t-"
        "\tAdvanced options" + SEP + "Rescue tools" + SEP + "Deeper",
        "Bottom\t-\t/boot/bottom\t-\t-\t-\t-",
    ],
}


def busybox_usable():
    try:
        p = subprocess.run([BUSYBOX, "awk", "BEGIN { exit 0 }"], capture_output=True, timeout=30)
        return p.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class GrubAwkTest(unittest.TestCase):
    # (label, argv prefix that runs awk)
    INTERPRETERS = [("host awk", ["awk"]), ("busybox awk", [BUSYBOX, "awk"])]

    def run_awk(self, prefix, cfg):
        p = subprocess.run(prefix + ["-f", AWK_SCRIPT, cfg], capture_output=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr.decode(errors="replace"))
        return p.stdout.decode("utf-8")

    def check(self, cfg_path, expected_lines):
        for label, prefix in self.INTERPRETERS:
            with self.subTest(interpreter=label):
                if label.startswith("busybox") and not busybox_usable():
                    self.skipTest("BusyBox awk does not run on this host")
                out = self.run_awk(prefix, cfg_path)
                self.assertEqual(out, "".join(line + "\n" for line in expected_lines))

    def test_fixtures(self):
        for name, expected in sorted(EXPECTED.items()):
            with self.subTest(fixture=name):
                self.check(os.path.join(FIXTURES, name), expected)

    def test_trailing_blanks_and_missing_kernel(self):
        cfg = (
            "menuentry 'X' {\n"
            "\tlinux /k a \n"
            "\tinitrd /i   \n"
            "}\n"
            "menuentry 'NoKernel' {\n"
            "\tinitrd /only\n"
            "}\n"
            "menuentry 'Dollar initrd' {\n"
            "\tlinux /k2\n"
            "\tinitrd $nothing\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "grub.cfg")
            with open(path, "w", encoding="utf-8") as f:
                f.write(cfg)
            self.check(path, ["X\t-\t/k\t/i\t-\ta\t-", "Dollar initrd\t-\t/k2\t-\t-\t-\t-"])


if __name__ == "__main__":
    unittest.main()
