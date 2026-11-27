# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Device tree variants: the build-time "minimal" tree (perch/dtbpatch.py) and init's menu letters
that hand a spare tree to the next kernel.

Run from the project root:  python3 -m unittest discover -s test -p test_trees.py
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from perch import dtbpatch, fdt  # noqa: E402

BUSYBOX = os.path.join(ROOT, "build", "pkgs", "busybox-static", "usr", "bin", "busybox")
KAPPA = os.path.join(ROOT, "build", "pkgs", "chromebook-kernel", "boot", "dtb-6.18.34-stb-cbm+",
                     "mt8183-kukui-jacuzzi-kappa.dtb")
TOOLS = all(shutil.which(t) for t in ("dtc", "fdtput", "fdtget"))

BOARD = """/dts-v1/;
/ {
    compatible = "google,kappa", "mediatek,mt8183";
    mmc@1 { compatible = "mediatek,mt8183-mmc"; };
    mmc@2 { compatible = "mediatek,mt8183-mmc"; wifi { compatible = "qcom,ath10k"; }; };
    gpu@3 { compatible = "mediatek,mt8183b-mali", "arm,mali-bifrost"; status = "okay"; };
    off@4 { compatible = "x,already-off"; status = "disabled"; };
};
"""


def compile_dts(directory, name, text):
    out = os.path.join(directory, name + ".dtb")
    subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", out], input=text, text=True, check=True)
    return out


def enabled_paths(path):
    with open(path, "rb") as f:
        return {n.path for n in fdt.enabled_nodes(f.read())}


@unittest.skipUnless(TOOLS, "needs the device-tree-compiler tools")
class PatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = compile_dts(self.tmp, "board", BOARD)
        self.dst = os.path.join(self.tmp, "out.dtb")

    def test_disables_by_path_and_compatible_only_what_is_named(self):
        rules = {"board": ["google,kappa"], "keep": ["/mmc@1"],
                 "disable": ["/mmc@2", "mediatek,mt8183b-mali"]}
        off = dtbpatch.disable_nodes(self.src, self.dst, rules)
        self.assertEqual(sorted(off), ["/gpu@3", "/mmc@2"])
        self.assertEqual(enabled_paths(self.src) - enabled_paths(self.dst),
                         {"/gpu@3", "/mmc@2", "/mmc@2/wifi"})

    def test_a_rule_matching_nothing_fails(self):
        for rule in ("/nope", "x,already-off"):
            with self.assertRaises(SystemExit):
                dtbpatch.disable_nodes(self.src, self.dst,
                                       {"board": [], "keep": [], "disable": [rule]})

    def test_losing_a_node_to_keep_fails(self):
        with self.assertRaises(SystemExit):
            dtbpatch.disable_nodes(self.src, self.dst, {"board": [], "keep": ["/mmc@1"],
                                                        "disable": ["mediatek,mt8183-mmc"]})

    @unittest.skipUnless(os.path.exists(KAPPA), "chromebook kernel not unpacked")
    def test_kappa_rules_on_the_real_tree(self):
        rules = dtbpatch.parse_rules(os.path.join(ROOT, "initramfs", "dtb", "kukui-minimal.conf"))
        with open(KAPPA, "rb") as f:
            self.assertTrue(dtbpatch.applies_to(f.read(), rules))
        off = dtbpatch.disable_nodes(KAPPA, self.dst, rules)
        gone = enabled_paths(KAPPA) - enabled_paths(self.dst)
        self.assertTrue(all(any(g == o or g.startswith(o + "/") for o in off) for g in gone))
        left = enabled_paths(self.dst)
        for path in ("/soc/mmc@11230000", "/soc/usb@11201000/usb@11200000", "/backlight_lcd0",
                     "/soc/spi@11012000/cros-ec@0/keyboard-controller"):
            self.assertIn(path, left)
        for path in ("/soc/scp@10500000", "/soc/gpu@13040000", "/soc/mmc@11240000", "/mt8183-sound"):
            self.assertNotIn(path, left)


def make_bin(tmp):
    """A PATH holding every BusyBox applet (ash included) and the device-tree tools init's helpers call."""
    bindir = os.path.join(tmp, "bin")
    os.mkdir(bindir)
    for applet in subprocess.run([BUSYBOX, "--list"], capture_output=True, text=True,
                                 check=True).stdout.split():
        os.symlink(BUSYBOX, os.path.join(bindir, applet))
    for tool in ("fdtget", "fdtput", "dtc"):
        os.symlink(shutil.which(tool), os.path.join(bindir, tool))
    return bindir


# Loads init's functions with fake paths. $1 = scratch directory, $2 = project root. /sys/firmware/fdt is
# $FWSRC (no firmware tree when it is empty). The mounted-filesystem list ($1/run/uuids) is written by the test.
INIT_HEADER = ('PERCH_SOURCE_ONLY=1; PERCH_RUN="$1/run"; PERCH_LIB="$2/initramfs"\n'
               'PERCH_DTBMAP="$1/map"; PERCH_TREES="$1/trees"\n'
               '. "$2/initramfs/init"\n'
               'cat() { if [ "$1" = /sys/firmware/fdt ]; then [ -n "$FWSRC" ] || return 1; '
               'command cat "$FWSRC"; else command cat "$@"; fi; }\n')

# One line per case in $1/cases: COMPAT-FILE|FIRMWARE-FILE|KIND|DTB|FLAGS ("-" for none). Prints, per case,
# DTB_PASS|DTB_HOW|DTB_WHY|model of the passed tree|its memory and reserved nodes.
CHOOSE_SCRIPT = INIT_HEADER + (
    'while IFS="|" read -r compat fw kind dtb flags; do\n'
    '  PERCH_COMPAT_FILE=$compat; FWSRC=$fw; KIND=$kind; DTB=$dtb; flags=$flags\n'
    '  [ "$FWSRC" = - ] && FWSRC=""; [ "$DTB" = - ] && DTB=""; [ "$flags" = - ] && flags=""\n'
    '  choose_dtb "$flags"\n'
    '  m=""; mem=""\n'
    '  if [ -n "$DTB_PASS" ]; then\n'
    '    m=$(fdtget -t s "$DTB_PASS" / model 2>/dev/null)\n'
    '    mem=$(fdtget -l "$DTB_PASS" / 2>/dev/null | tr "\\n" " ")\n'
    '  fi\n'
    '  echo "$DTB_PASS|$DTB_HOW|$DTB_WHY|$m|$mem"\n'
    'done < "$1/cases"\n')

# One line per case in $1/cases: PART|MOUNT|KERNEL-FILE|ARGS. Prints each grub_dtb result in brackets,
# then what root_mount_for finds for two root= values.
GRUB_SCRIPT = INIT_HEADER + (
    'PERCH_COMPAT_FILE="$1/compat-board"\n'
    'partuuid() { case $1 in *sda2) echo aaaa-bbbb;; *) echo;; esac; }\n'
    'while IFS="|" read -r part mnt kernel args; do\n'
    '  echo "[$(grub_dtb "$part" "$mnt" "$kernel" "$args")]"\n'
    'done < "$1/cases"\n'
    'echo "root=$(root_mount_for "root=/dev/sdq9 ro")"\n'
    'echo "none=$(root_mount_for "root=UUID=nothing")"\n')


class DtbFixture:
    """Fake trees for the device-tree choice: Perch's Debian and stock trees for board google,kappa, the
    firmware's tree, and the entry's own trees (one for this board, one for another, one corrupt)."""

    COMPATS = {  # the board's compatible strings, most specific first; the last one is the SoC
        "board": ["google,kappa", "x,soc"],
        "second": ["google,newrev", "google,kappa", "x,soc"],
        "nosoc": ["google,newrev", "x,soc"],
        "acme": ["acme,other", "x,soc"],
    }

    def __init__(self, test):
        self.test = test
        self.tmp = tempfile.mkdtemp()
        test.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = make_bin(self.tmp)
        self.ash = os.path.join(self.bin, "ash")
        self.run = os.path.join(self.tmp, "run")
        os.mkdir(self.run)
        self.run_fw = os.path.join(self.run, "fw.dtb")  # where init copies the firmware's tree
        self.fw = compile_dts(self.tmp, "fw", '/dts-v1/;\n/ { compatible = "google,kappa", "x,soc";\n'
                              'memory@0 { device_type = "memory"; reg = <0 1>; }; };\n')
        self.own = compile_dts(self.tmp, "own", '/dts-v1/;\n/ { compatible = "google,kappa", "x,soc";'
                               ' model = "own"; memory@5 { device_type = "memory"; reg = <0 5>; }; };\n')
        self.other = compile_dts(self.tmp, "other", '/dts-v1/;\n/ { compatible = "acme,board"; model = "other"; };\n')
        self.corrupt = os.path.join(self.tmp, "corrupt.dtb")
        with open(self.corrupt, "wb") as f:
            f.write(b"not a device tree\n")
        self.debian = os.path.join(self.tmp, "trees", "debian", "k.dtb")
        for kind, text in (("debian", 'compatible = "google,kappa"; model = "debian";'),
                           ("stock", 'compatible = "google,kappa"; model = "stock";')):
            os.makedirs(os.path.join(self.tmp, "trees", kind), exist_ok=True)
            compile_dts(os.path.join(self.tmp, "trees", kind), "k", "/dts-v1/;\n/ { %s };\n" % text)
        compile_dts(os.path.join(self.tmp, "trees", "debian"), "soc",
                    '/dts-v1/;\n/ { compatible = "x,soc"; model = "soc"; };\n')
        with open(os.path.join(self.tmp, "map"), "w") as f:
            f.write("google,kappa k.dtb\nx,soc soc.dtb\n")
        self.compat = {}
        for name, names in self.COMPATS.items():
            self.compat[name] = os.path.join(self.tmp, "compat-" + name)
            with open(self.compat[name], "wb") as f:
                f.write(b"".join(n.encode() + b"\0" for n in names))
        self.paths = {"fw": self.fw, "nofw": "-", "own": self.own, "other": self.other,
                      "corrupt": self.corrupt, "-": "-"}

    def case(self, compat, fw, kind, dtb, flags="-"):
        return "|".join([self.compat[compat], self.paths[fw], kind, self.paths[dtb], flags or "-"])

    def choose(self, cases):
        with open(os.path.join(self.tmp, "cases"), "w") as f:
            f.write("\n".join(cases) + "\n")
        r = subprocess.run([self.ash, "-c", CHOOSE_SCRIPT, "t", self.tmp, ROOT],
                           capture_output=True, text=True, timeout=300, env={"PATH": self.bin})
        self.test.assertEqual(r.returncode, 0, r.stderr)
        rows = [line.split("|", 4) for line in r.stdout.splitlines()]
        self.test.assertEqual(len(rows), len(cases), r.stdout + r.stderr)
        return rows


@unittest.skipUnless(TOOLS and os.access(BUSYBOX, os.X_OK), "needs BusyBox and the dtc tools")
class LetterTest(unittest.TestCase):
    """choose_dtb: letters t and o pass a spare tree, merged with the firmware's."""

    def test_spare_trees(self):
        # letters b, t, o, w, d and the default (no letter) with a bundled Debian tree
        h = DtbFixture(self)
        cases = [
            h.case("board", "fw", "file", "own", "b"),
            h.case("board", "fw", "file", "own", "t"),
            h.case("board", "fw", "file", "own", "o"),
            h.case("board", "fw", "file", "own", "w"),
            h.case("board", "fw", "file", "own", "d"),
            h.case("board", "fw", "file", "-", "d"),
            h.case("board", "fw", "file", "-", ""),
        ]
        rows = h.choose(cases)
        self.assertRegex(rows[0][1], r"^Debian 13's tree, with the firmware's memory and reserved areas$")
        self.assertEqual(rows[0][3], "debian")
        self.assertRegex(rows[1][1], r"^Debian 13's tree, with")
        self.assertRegex(rows[2][1], r"^the unchanged tree of Perch's kernel, with the firmware's memory")
        self.assertEqual(rows[2][3], "stock")
        self.assertEqual(rows[3][0], h.run_fw)
        self.assertEqual(rows[3][1], "the firmware's tree")
        self.assertEqual(rows[4][1], "own tree %s, unchanged" % h.own)
        self.assertEqual(rows[4][0], h.own)
        self.assertEqual(rows[5][0], h.run_fw)
        self.assertIn("has none", rows[5][2])
        self.assertEqual(rows[6][1], "Debian 13's tree, with the firmware's memory and reserved areas")
        self.assertTrue(all(r[2] for r in rows), rows)

    def test_own_tree_is_preferred(self):
        h = DtbFixture(self)
        rows = h.choose([
            h.case("board", "fw", "file", "own"),       # found in the system, for this board
            h.case("board", "fw", "file-dtb", "other"),  # a grub.cfg devicetree line: used anyway
            h.case("board", "fw", "kpart", "own"),       # the kernel partition's own FIT tree
            h.case("board", "fw", "file", "other"),      # found in the system, for another board
            h.case("board", "fw", "file", "-"),          # the entry has no tree of its own
            h.case("board", "nofw", "file", "own"),      # no firmware tree to merge with
        ])
        self.assertEqual(rows[0][0], os.path.join(h.tmp, "run", "merged.dtb"))
        self.assertEqual(rows[0][1], "own tree %s, with the firmware's memory and reserved areas" % h.own)
        self.assertIn("is for this board", rows[0][2])
        self.assertEqual(rows[0][3], "own")
        self.assertIn("memory@0", rows[0][4].split())   # the firmware's memory replaces the own memory@5
        self.assertNotIn("memory@5", rows[0][4].split())
        self.assertEqual(rows[1][1], "own tree %s, with the firmware's memory and reserved areas" % h.other)
        self.assertIn("grub.cfg names", rows[1][2])
        self.assertEqual(rows[1][3], "other")
        self.assertEqual(rows[2][3], "own")
        self.assertIn("FIT", rows[2][2])
        self.assertEqual(rows[3][3], "debian")
        self.assertEqual(rows[3][1], "Debian 13's tree, with the firmware's memory and reserved areas")
        self.assertIn("%s is not for this board" % h.other, rows[3][2])
        self.assertEqual(rows[4][3], "debian")
        self.assertIn("the entry has no device tree of its own", rows[4][2])
        self.assertEqual(rows[5][0], h.own)
        self.assertEqual(rows[5][1], "own tree %s, unchanged" % h.own)

    def test_fallbacks_when_no_own_tree_applies(self):
        h = DtbFixture(self)
        rows = h.choose([
            h.case("acme", "fw", "file", "-"),           # no Debian tree for this board: firmware
            h.case("nosoc", "fw", "file", "-"),          # the SoC's name is never used: firmware
            h.case("second", "fw", "file", "-"),         # the second compatible has the file: Debian
            h.case("board", "fw", "file-dtb", "corrupt"),  # merging the own tree fails: Debian
            h.case("board", "nofw", "file", "-"),        # no firmware tree: Debian unmerged
            h.case("acme", "nofw", "file", "-"),         # nothing at all
            h.case("board", "nofw", "file", "own"),      # no firmware tree: own unmerged
        ])
        for i in (0, 1):
            self.assertEqual(rows[i][0], h.run_fw)
            self.assertEqual(rows[i][1], "the firmware's tree")
            self.assertIn("Perch carries no Debian tree for this board", rows[i][2])
        self.assertEqual(rows[2][3], "debian")
        self.assertEqual(rows[2][1], "Debian 13's tree, with the firmware's memory and reserved areas")
        self.assertEqual(rows[3][3], "debian")
        self.assertIn("merging %s failed" % h.corrupt, rows[3][2])
        self.assertEqual(rows[4][0], h.debian)
        self.assertEqual(rows[4][1], "Debian 13's tree, without the firmware's additions")
        self.assertEqual(rows[5][0], "")
        self.assertIn("no firmware tree either", rows[5][2])
        self.assertEqual(rows[6][0], h.own)
        self.assertEqual(rows[6][1], "own tree %s, unchanged" % h.own)

    def test_letters_when_the_spare_tree_is_missing(self):
        h = DtbFixture(self)
        rows = h.choose([
            h.case("acme", "fw", "file", "own", "b"),
            h.case("acme", "fw", "file", "own", "o"),
            h.case("acme", "fw", "file", "own", "d"),
        ])
        self.assertEqual(rows[0][0], h.run_fw)
        self.assertEqual(rows[0][1], "the firmware's tree")
        self.assertIn("Perch carries no Debian tree for this board", rows[0][2])
        self.assertEqual(rows[1][0], h.run_fw)
        self.assertIn("Perch carries no stock tree for this board", rows[1][2])
        self.assertEqual(rows[2][0], h.own)
        self.assertEqual(rows[2][1], "own tree %s, unchanged" % h.own)

    def test_verbose_command_line(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        bindir = os.path.join(tmp, "bin")
        os.mkdir(bindir)
        for applet in subprocess.run([BUSYBOX, "--list"], capture_output=True, text=True,
                                     check=True).stdout.split():
            os.symlink(BUSYBOX, os.path.join(bindir, applet))
        script = ('PERCH_SOURCE_ONLY=1; PERCH_RUN="$1"; PERCH_LIB="$2/initramfs"\n'
                  '. "$2/initramfs/init"\n'
                  'shift 2; for a in "$@"; do verbose_args "$a"; done\n')
        cases = {
            "--- quiet": "console=tty1 initcall_debug ignore_loglevel --- quiet",
            "vga=788 --- quiet ": "vga=788 console=tty1 initcall_debug ignore_loglevel --- quiet",
            "priority=low ---": "priority=low console=tty1 initcall_debug ignore_loglevel ---",
            "--- quiet splash console=tty0": "initcall_debug ignore_loglevel --- quiet splash console=tty0",
            "root=/dev/sda1 console=tty1": "root=/dev/sda1 console=tty1 initcall_debug ignore_loglevel",
            "root=/dev/sda1 console=ttyS0": "root=/dev/sda1 console=ttyS0 initcall_debug ignore_loglevel",
        }
        r = subprocess.run([os.path.join(bindir, "ash"), "-c", script, "v", tmp, ROOT] + list(cases),
                           capture_output=True, text=True, timeout=200, env={"PATH": bindir})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), list(cases.values()))


@unittest.skipUnless(TOOLS and os.access(BUSYBOX, os.X_OK), "needs BusyBox and the dtc tools")
class GrubDtbTest(unittest.TestCase):
    """grub_dtb: the system's own tree for this board, in the entry's filesystem or the root's."""

    def test_finds_the_systems_own_tree(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        bindir = make_bin(tmp)
        run = os.path.join(tmp, "run")
        os.mkdir(run)
        board = '/dts-v1/;\n/ { compatible = "google,kappa", "x,soc"; model = "%s"; };\n'
        acme = '/dts-v1/;\n/ { compatible = "acme,board"; };\n'

        def tree(root, rel, text):  # compiles TEXT to root/REL (its name without .dtb is the file)
            path = os.path.join(root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            compile_dts(os.path.dirname(path), os.path.splitext(os.path.basename(path))[0], text)
            return path

        m1 = os.path.join(tmp, "mnt", "sda1")   # the entry's filesystem (/boot, and /usr/lib too)
        m2 = os.path.join(tmp, "mnt", "sda2")   # the root filesystem of the entry above
        m3 = os.path.join(tmp, "mnt", "sdb1")   # a separate /boot with no trees, root on sda2
        for m in (m1, m2, m3):
            os.makedirs(m)
        for rel in ("boot/vmlinuz-6.1.0-x", "casper/vmlinuz", "boot/vmlinuz-6.2.0-w"):
            os.makedirs(os.path.dirname(os.path.join(m1, rel)), exist_ok=True)
            open(os.path.join(m1, rel), "w").close()
        ver = tree(m1, "boot/dtbs/6.1.0-x/k.dtb", board % "versioned")
        tree(m1, "boot/dtbs/k.dtb", board % "unversioned")
        linux_image = tree(m1, "usr/lib/linux-image-6.1.0-l/k.dtb", board % "linux-image")
        vendor = tree(m1, "usr/lib/firmware/6.8.0-f/device-tree/google/k.dtb", board % "firmware")
        tree(m1, "boot/dtbs/6.2.0-w/k.dtb", acme)     # the version's tree is for another board
        root_tree = tree(m2, "usr/lib/linux-image-6.3.0-r/k.dtb", board % "root")
        flash = os.path.join(m1, "boot", "dtb-6.4.0-s")  # flash-kernel: the tree itself, no folder
        os.rename(tree(m1, "boot/single.dtb", board % "single file"), flash)
        open(os.path.join(m1, "boot", "vmlinuz-6.4.0-s"), "w").close()
        linked = tree(m2, "usr/lib/dtbs-6.5.0/k.dtb", board % "linked")
        os.symlink("../usr/lib/dtbs-6.5.0", os.path.join(m1, "boot", "dtb-6.5.0-y"))
        os.makedirs(os.path.join(m1, "usr", "lib", "dtbs-6.5.0"))
        shutil.copy(linked, os.path.join(m1, "usr", "lib", "dtbs-6.5.0", "k.dtb"))
        os.makedirs(os.path.join(m3, "boot"))
        open(os.path.join(m3, "boot", "vmlinuz-6.3.0-r"), "w").close()
        unversioned = os.path.join(m1, "boot", "dtbs", "k.dtb")
        with open(os.path.join(tmp, "compat-board"), "wb") as f:
            f.write(b"google,kappa\0x,soc\0")
        with open(os.path.join(tmp, "map"), "w") as f:
            f.write("google,kappa k.dtb\n")
        # the root's trees are in sda2, found by UUID or PARTUUID; /boot's by its own mount point
        with open(os.path.join(run, "uuids"), "w") as f:
            f.write("%s uuid-boot ext4\n%s uuid-root ext4\n%s uuid-other ext4\n/mnt/sdq9 uuid-q ext4\n"
                    % (m1, m2, m3))
        cases = [
            (m1, "%s/boot/vmlinuz-6.1.0-x" % m1, "root=UUID=uuid-boot ro", ver),
            (m1, "%s/boot/vmlinuz-6.1.0-l" % m1, "root=UUID=uuid-boot ro", linux_image),
            (m1, "%s/boot/vmlinuz-6.8.0-f" % m1, "root=UUID=uuid-boot ro", vendor),
            (m1, "%s/boot/vmlinuz-6.2.0-w" % m1, "root=UUID=uuid-boot ro", unversioned),
            (m1, "%s/casper/vmlinuz" % m1, "root=UUID=uuid-boot ro", unversioned),
            (m1, "%s/boot/vmlinuz-6.4.0-s" % m1, "root=UUID=uuid-boot ro", flash),
            (m1, "%s/boot/vmlinuz-6.5.0-y" % m1, "root=UUID=uuid-boot ro", m1 + "/boot/dtb-6.5.0-y/k.dtb"),
            (m3, "%s/boot/vmlinuz-6.3.0-r" % m3, "root=UUID=uuid-root ro", root_tree),
            (m3, "%s/boot/vmlinuz-6.3.0-r" % m3, "root=PARTUUID=AAAA-BBBB ro", root_tree),
            (m3, "%s/boot/vmlinuz-9.9.9" % m3, "root=UUID=uuid-boot ro", unversioned),
            (m3, "%s/boot/vmlinuz-9.9.9" % m3, "root=UUID=uuid-other ro", ""),
        ]
        with open(os.path.join(tmp, "cases"), "w") as f:
            for mnt, kernel, args, _ in cases:
                f.write("sdx|%s|%s|%s\n" % (mnt, kernel, args))
        script = GRUB_SCRIPT
        r = subprocess.run([os.path.join(bindir, "ash"), "-c", script, "g", tmp, ROOT],
                           capture_output=True, text=True, timeout=300, env={"PATH": bindir})
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        for line, (_, _, _, want) in zip(lines, cases):
            self.assertEqual(line.replace("//", "/"), "[%s]" % want)
        self.assertEqual(lines[len(cases)], "root=/mnt/sdq9")
        self.assertEqual(lines[len(cases) + 1], "none=")


if __name__ == "__main__":
    unittest.main()
