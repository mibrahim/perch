# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Perch's menu (initramfs/menu.sh, and the scan and the boot choices of initramfs/init): the items of the drive
groups, the main page, the submenus, the More and Settings pages, the defaults and the countdown, the settings
kept on the PERCH partition, the names of systems and installers, the hidden kinds, the model of the graphical
menu, and the Wi-Fi line of the handover. Runs under BusyBox ash with a fake sysfs, fake mount points and a fake
blkid, so a whole scan runs here. Skipped when BusyBox does not run here; the Wi-Fi tests also need dtc,
fdtget and fdtput.

Run from the project root:  python3 -m unittest discover -s test -p test_menu.py
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from perch import v0test  # noqa: E402
BUSYBOX = os.path.join(ROOT, "build", "pkgs", "busybox-static", "usr", "bin", "busybox")

GRUB_DEBIAN = """set default=0
menuentry 'Debian GNU/Linux' {
	linux /boot/vmlinuz-6.12.0 root=UUID=u2 ro quiet
	initrd /boot/initrd.img-6.12.0
}
submenu 'Advanced options for Debian' {
	menuentry 'Debian GNU/Linux, with Linux 6.1.0' {
		linux /boot/vmlinuz-6.1.0 ro
		initrd /boot/initrd.img-6.1.0
	}
}
"""
# the Debian installer (its default is "Graphical install"); its rescue mode sits in a submenu
GRUB_DEBIAN_ISO = """menuentry 'Install' {
	linux /install.a64/vmlinuz --- quiet
	initrd /install.a64/initrd.gz
}
menuentry 'Graphical install' {
	linux /install.a64/vmlinuz --- quiet
	initrd /install.a64/gtk/initrd.gz
}
submenu 'Advanced options ...' {
	menuentry '... Graphical rescue mode' {
		linux /install.a64/vmlinuz rescue/enable=true --- quiet
		initrd /install.a64/gtk/initrd.gz
	}
}
"""
GRUB_UBUNTU_ISO = """menuentry 'Install Ubuntu Server' {
	linux /casper/vmlinuz quiet ---
	initrd /casper/initrd
}
menuentry 'Check disc' {
	linux /casper/vmlinuz quiet ---
	initrd /casper/initrd
}
"""
OS_DEBIAN = 'NAME="Debian GNU/Linux"\nVERSION_ID="13"\n'
DISK_INFO_DEBIAN = 'Debian GNU/Linux 13.0.0 "Trixie" - Official arm64 netinst\n'
DISK_INFO_UBUNTU = 'Ubuntu-Server 26.04 LTS "Resolute Raccoon" - Release arm64\n'

# the fake machine: block devices (sysfs path below dev/, attributes) and partitions (disk, number, GPT name, size)
DISKS = {
    "mmcblk0": ("pci/mmc0", dict(type="MMC", size="31116288")),           # internal eMMC
    "mmcblk1": ("pci/mmc1", dict(type="SD", size="31116288")),            # an SD card
    "sdb": ("pci/usb1/1-2", dict(vendor="Kingston", model="DT", size="31266816")),  # the bundled ISO's stick
    "sdc": ("pci/usb1/1-1", dict(vendor="SanDisk ", model="Ultra", size="62521344")),  # an Ubuntu ISO stick
}
PARTS = {
    "mmcblk0p2": ("mmcblk0", 2, "ROOT", "30000000"),
    "mmcblk1p1": ("mmcblk1", 1, "SDROOT", "30000000"),
    "sdb1": ("sdb", 1, "PERCH-KERN-A", "131072"),
    "sdb2": ("sdb", 2, "PERCH", "262144"),
    "sdb3": ("sdb", 3, "DEBIAN-ISO", "2000000"),
}
# blkid's answers: partition, TYPE, UUID, PARTUUID, LABEL ("-" for none). The root PARTUUIDs are not in sysfs,
# so the scan's cache answers for them.
BLKID = """mmcblk0p2 ext4 u2 pu2 -
mmcblk1p1 ext4 u3 pu3 -
sdb1 - - pu-kern -
sdb2 vfat - pu-perch PERCH
sdb3 iso9660 - pu-iso DEBIAN-ISO
sdc iso9660 - - UBUNTU
"""

# run after init is sourced: the consoles print to stdout, and blkid and mount are the fakes
HEADER = """out() { printf '%s\\n' "$*"; }; outn() { printf '%s' "$*"; }
VERSION=0.1.0; HANDOVER=""; CMD_TIMEOUT=""; CMD_DEFAULT=""; INSTALLED=0; PERCH_FALLBACK=""; OWN_DISK=${PERCH_TEST_OWN:-sdb}
perch_installed() { return 1; }; dmesg() { :; }  # Information must not look at the machine running the test
blkid() { # the table BLKID_TABLE: "partition TYPE UUID PARTUUID LABEL"
	_b_f=""; for _b_a in "$@"; do _b_d=$_b_a; done
	case "$*" in *"-s TYPE"*) _b_f=2;; *"-s UUID"*) _b_f=3;; *PARTUUID*) _b_f=4;; *LABEL*) _b_f=5;; *) return 1;; esac
	awk -v d="${_b_d#/dev/}" -v f=$_b_f '$1 == d && $f != "-" { print $f; exit }' "$BLKID_TABLE"
}
mount() { return 0; }  # the scan's mount points are the test's directories
"""

def row(key, name, sub):
    """A main-page line of the text menu, as main_view prints it."""
    return "  %s) %-42s(m%s: more)" % (key, name, sub)


MAIN = ["", "Perch", "", "Internal storage", row(1, "Debian 13", 3), "SD card",
        row(3, "vmlinuz-6.8.0-1", 4), "USB stick (SanDisk Ultra 32 GB)",
        row(8, "Install Ubuntu 26.04 (USB stick)", 6), "Built in", row(6, "Install Debian 13", 5),
        "  m) More...", "", "Choose: "]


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
        self.run = os.path.join(self.tmp, "run")
        self.sys = os.path.join(self.tmp, "sys")
        self.mnt = os.path.join(self.tmp, "mnt")
        self.dev = os.path.join(self.tmp, "dev")
        for d in (os.path.join(self.run, "e"), self.sys, self.mnt, self.dev):
            os.makedirs(d, exist_ok=True)
        self.blkid = os.path.join(self.tmp, "blkid")
        self.write(self.blkid, BLKID)

    # ------------------------------------------------------------ the fake machine
    def write(self, path, text=""):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def kernels(self, mount, cfg):
        """The kernels and initrds that a GRUB config names exist under the filesystem MOUNT."""
        for f in re.findall(r"^\s*(?:linux|initrd)\s+(\S+)", cfg, re.M):
            self.write(os.path.join(mount, f.lstrip("/")))

    def build_machine(self):
        for name, (where, attrs) in DISKS.items():
            d = os.path.join(self.dev, where, "block", name)
            self.write(os.path.join(d, "size"), attrs["size"] + "\n")
            if "type" in attrs:
                self.write(os.path.join(d, "device", "type"), attrs["type"] + "\n")
            if "vendor" in attrs:
                self.write(os.path.join(d, "device", "vendor"), attrs["vendor"] + "\n")
                self.write(os.path.join(d, "device", "model"), attrs["model"] + "\n")
            os.symlink(d, os.path.join(self.sys, name))
        for part, (disk, num, gpt, size) in PARTS.items():
            d = os.path.join(self.dev, DISKS[disk][0], "block", disk, part)
            self.write(os.path.join(d, "partition"), "%d\n" % num)
            self.write(os.path.join(d, "size"), size + "\n")
            self.write(os.path.join(d, "uevent"), "PARTNAME=%s\n" % gpt)
            os.symlink(d, os.path.join(self.sys, part))
        m = os.path.join(self.mnt, "mmcblk0p2")  # Debian: grub, os-release
        self.write(os.path.join(m, "etc", "os-release"), OS_DEBIAN)
        self.write(os.path.join(m, "boot", "grub", "grub.cfg"), GRUB_DEBIAN)
        self.kernels(m, GRUB_DEBIAN)
        m = os.path.join(self.mnt, "mmcblk1p1")  # the SD card: plain kernels, no os-release
        for k in ("vmlinuz-6.8.0-1", "vmlinuz-6.5.0-2", "initrd.img-6.8.0-1"):
            self.write(os.path.join(m, "boot", k))
        m = os.path.join(self.mnt, "sdb3")  # the bundled Debian ISO
        self.write(os.path.join(m, ".disk", "info"), DISK_INFO_DEBIAN)
        self.write(os.path.join(m, "boot", "grub", "grub.cfg"), GRUB_DEBIAN_ISO)
        self.kernels(m, GRUB_DEBIAN_ISO)
        m = os.path.join(self.mnt, "sdc")  # an Ubuntu ISO on a USB stick
        self.write(os.path.join(m, ".disk", "info"), DISK_INFO_UBUNTU)
        self.write(os.path.join(m, "boot", "grub", "grub.cfg"), GRUB_UBUNTU_ISO)
        self.kernels(m, GRUB_UBUNTU_ISO)

    def ash(self, body, scan=False, env=None):
        """Runs BODY in one BusyBox ash that has sourced init (and scanned the fake machine when SCAN)."""
        if scan:
            self.build_machine()
        script = '. "$PERCH_LIB/init"\n' + HEADER + ("scan\n" if scan else "") + body + "\n"
        full = {"PATH": self.bin, "PERCH_SOURCE_ONLY": "1", "PERCH_RUN": self.run,
                "PERCH_LIB": os.path.join(ROOT, "initramfs"), "PERCH_SYSBLK": self.sys,
                "SI_SYS": self.sys, "SI_DEV": self.dev,  # the installers' disk helpers never read the host's disks
                "PERCH_MNT": self.mnt, "BLKID_TABLE": self.blkid}
        full.update(env or {})
        r = subprocess.run([os.path.join(self.bin, "ash"), "-c", script, "t"], capture_output=True,
                           text=True, timeout=300, env=full)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def settings(self, text):
        self.write(os.path.join(self.run, "settings"), text)

    @staticmethod
    def views(text):
        """Each "menu" output of BODY, split into lines: the body echoes a line "@@" after each one."""
        return [part.split("\n") for part in text.split("@@\n")[:-1]]

    # ------------------------------------------------------------ the text menu
    def test_main_view_of_the_sample(self):
        # the sample: Debian on the internal disk, a plain-kernel SD card, an Ubuntu ISO on a USB stick and the
        # Debian installer built in; each item is one line, and the defaults are the entries 1, 3, 8 and 6
        self.assertEqual(self.ash("menu\n", scan=True).split("\n"), MAIN)
        # everything reaches the consoles through out/outn: nothing is printed on init's own output
        said = self.ash('scan\nout() { printf "%s\\n" "$*" >> "$PERCH_RUN/said"; }; outn() { :; }\nmenu\n')
        self.assertEqual(said, "")

    def test_item_submenus_nest_the_grub_submenus(self):
        body = "".join("VIEW=%s\nmenu\necho @@\n" % v for v in (3, 1, 4, 5, 6))
        debian, grub, sd, installer, ubuntu = self.views(self.ash(body, scan=True))
        self.assertEqual(debian, ["", "  == Debian 13 ==", "  1) Debian GNU/Linux",
                                  "  m1) Advanced options for Debian >", "  0) back", "Choose: "])
        self.assertEqual(grub, ["", "  == Advanced options for Debian ==",
                                "  2) Debian GNU/Linux, with Linux 6.1.0",
                                "  0) back", "Choose: "])
        self.assertEqual(sd, ["", "  == vmlinuz-6.8.0-1 ==", "  3) vmlinuz-6.8.0-1", "  4) vmlinuz-6.5.0-2",
                              "  0) back", "Choose: "])
        self.assertEqual(installer, ["", "  == Install Debian 13 ==", "  5) Install", "  6) Graphical install",
                                     "  m2) Advanced options >", "  0) back", "Choose: "])
        self.assertEqual(ubuntu, ["", "  == Install Ubuntu 26.04 (USB stick) ==",
                                  "  8) Install Ubuntu Server", "  9) Check disc", "  0) back", "Choose: "])

    def test_submenus_with_several_entries_are_grouped_without_looping(self):
        # the installer's real shape: submenus with many entries, nested several deep
        self.build_machine()
        iso = os.path.join(self.mnt, "sdb3")
        with open(os.path.join(ROOT, "test", "data", "grub", "debian-netinst.cfg")) as f:
            cfg = f.read()
        self.write(os.path.join(iso, "boot", "grub", "grub.cfg"), cfg)
        self.kernels(iso, cfg)
        body = ('scan\nmenu_model > "$RUN/model"\n'
                'i=1; while [ $i -le $NMENU ]; do read_menu $i; p=$M_PARENT; n=0\n'
                '  while [ "$p" != 0 ] && [ $n -lt 20 ]; do read_menu $p; p=$M_PARENT; n=$((n + 1)); done\n'
                '  echo "$i $n"; i=$((i + 1)); done\n')
        depths = [int(line.split()[1]) for line in self.ash(body).splitlines() if line[:1].isdigit()]
        self.assertTrue(depths)
        self.assertTrue(all(d < 10 for d in depths), depths)

    def test_more_and_settings_pages(self):
        body = "VIEW=7\nmenu\necho @@\nVIEW=8\nmenu\necho @@\n"
        more, settings = self.views(self.ash(body, scan=True))
        self.assertEqual(more, ["", "  == More ==", "  d) Rescue (Debian)", "  o) Settings >", "  i) Information",
                                "  t) Test options and self-test", "  r) Rescan", "  s) Rescue shell",
                                "  b) Reboot", "  p) Power off", "  0) back", "Choose: "])
        self.assertEqual(settings, ["", "  == Settings ==", "  c0) Countdown: off", "  c3) Countdown: 3 s",
                                    "  c5) Countdown: 5 s (now)", "  c10) Countdown: 10 s", "  c30) Countdown: 30 s",
                                    "  f0) Default: last started", "  f1) Default: Debian 13",
                                    "  f3) Default: vmlinuz-6.8.0-1", "  0) back", "Choose: "])

    def test_more_offers_reinstall_and_install_offer_is_on_the_main_page(self):
        body = ('install_offer() { echo update 1.2.0 1.3.0 sda; }\noffer_set\nmenu\necho @@\n'
                'install_offer() { echo reinstall; }\noffer_set\nVIEW=7\nmenu\necho @@\n')
        main, more = self.views(self.ash(body, scan=True))
        # with Perch installed and updatable, the stick offers the update and the erase flow, both
        self.assertEqual(main[1:6], ["Perch", "",
                                     "  n) Update Perch on this Chromebook (1.2.0 -> 1.3.0)",
                                     "  e) Erase and reinstall Perch (erases the internal disk)", ""])
        self.assertIn("  n) Erase and reinstall Perch (erases the internal disk)", more)
        self.assertNotIn("  n) Update Perch on this Chromebook (1.2.0 -> 1.3.0)", more)

    def test_the_erase_key_is_offered_next_to_update_and_repair_only(self):
        offers = ("update 1.2.0 1.3.0 sda", "repair sda", "install", "reinstall", "")
        body = "".join('install_offer() { echo %s; }\noffer_set\nVIEW=7\nmenu\necho @@\nmenu_model\necho @@\n' % o
                       for o in offers)
        views = self.views(self.ash(body, scan=True))
        for i, offer in enumerate(offers):
            more, model = views[2 * i], views[2 * i + 1]
            has_text = "  e) Erase and reinstall Perch (erases the internal disk)" in more
            has_item = any(x.startswith("I\t0\te\tErase and reinstall Perch\t") for x in model)
            self.assertEqual((has_text, has_item), (offer.split()[:1] in (["update"], ["repair"]),) * 2, offer)

    def test_an_update_to_another_build_of_the_same_version_says_so(self):
        body = 'install_offer() { echo update 0.2.0 0.2.0 sda; }\noffer_set\nmenu\necho @@\n'
        main = self.views(self.ash(body, scan=True))[0]
        self.assertIn("  n) Update Perch on this Chromebook (0.2.0, another build)", main)
        self.assertEqual(v0test.update_item("0.2.0", "0.2.0"), main[3][5:])

    def test_repair_is_offered_on_the_main_page(self):
        body = 'install_offer() { echo repair sda; }\noffer_set\nmenu\necho @@\nmenu_model\necho @@\n'
        main, model = self.views(self.ash(body, scan=True))
        self.assertIn("  n) Repair Perch on this Chromebook", main)
        self.assertTrue(any(x.startswith("I\t0\tn\tRepair Perch on this Chromebook\t") and "Erases nothing" in x
                            for x in model), model[:3])

    def test_countdown_line_above_the_prompt(self):
        body = "countdown_start\nmenu\n"
        self.assertEqual(self.ash(body, scan=True).split("\n")[-4:],
                         ["  m) More...", "", "  Starting Debian 13 in 5 s, press Esc to pause", "Choose: "])

    def test_countdown_is_not_started_without_an_installed_system(self):
        body = "HAVE_SYS=0; countdown_start; echo \"t=[$TIMEOUT]\"\n"
        self.assertEqual(self.ash(body, scan=True).strip(), "t=[]")

    def test_test_options_view(self):
        text = self.ash("VIEW=test\nmenu\n", scan=True).split("\n")
        self.assertEqual(text[1:3], ["  == test options ==",
                                     "  Letters after a number change how it starts (e.g. 1c, 2wv):"])
        self.assertEqual(text[-2:], ["  0) back", "Choose: "])

    def test_views_and_choices(self):
        body = ('for c in m3 0 m o 0 t 0 0 m9 mx zz; do\n'
                '  if change_view "$c"; then echo "$c VIEW=$VIEW"; else echo "$c not a view choice"; fi\n'
                'done\n')
        self.assertEqual(self.ash(body, scan=True).splitlines(), [
            "m3 VIEW=3", "0 VIEW=0", "m VIEW=7", "o VIEW=8", "0 VIEW=7", "t VIEW=test", "0 VIEW=7", "0 VIEW=0",
            "Unknown choice 'm9'.", "m9 VIEW=0", "Unknown choice 'mx'.", "mx VIEW=0", "zz not a view choice"])

    # ------------------------------------------------------------ defaults, countdown and settings
    def test_default_from_settings(self):
        body = ('echo "a=$DEF_N"\n'
                'printf "default=pu3\\n" > "$RUN/settings"; menu_settings; echo "b=$DEF_N"\n'
                'printf "default=last\\nlast=pu3\\n" > "$RUN/settings"; menu_settings; echo "c=$DEF_N $DEF_NAME"\n'
                'printf "timeout=0\\n" > "$RUN/settings"; menu_settings; countdown_start; echo "d=$WAIT_SECS [$TIMEOUT]"\n'
                'printf "timeout=10\\n" > "$RUN/settings"; menu_settings; countdown_start; echo "e=$TIMEOUT"\n'
                'rm -f "$RUN/settings"; CMD_DEFAULT=2; menu_settings; echo "f=$DEF_N"\n')
        self.assertEqual(self.ash(body, scan=True).splitlines(), [
            "a=1", "b=3", "c=3 vmlinuz-6.8.0-1", "d=0 []", "e=10", "f=2"])

    def test_settings_are_saved_on_the_perch_partition(self):
        state = os.path.join(self.tmp, "state")
        self.write(os.path.join(state, "perch", "settings.txt"), "# keep me\ntimeout=5\n")
        body = ('state_open() { return 0; }; state_close() { :; }; STATE_DEV=sdb2\n'
                'save_setting timeout 10; save_setting default last; save_setting last pu2\n'
                'setting_choice c30; echo "view=$VIEW"\n')
        out = self.ash(body, scan=True, env={"STATE_DIR": state})
        self.assertEqual(out.splitlines(), ["view=0"])
        with open(os.path.join(state, "perch", "settings.txt")) as f:
            self.assertEqual(f.read(), "# keep me\ndefault=last\nlast=pu2\ntimeout=30\n")

    def test_settings_choice_for_a_system_sets_its_default(self):
        state = os.path.join(self.tmp, "state")
        self.write(os.path.join(state, "perch", "settings.txt"), "")
        body = ('state_open() { return 0; }; state_close() { :; }; STATE_DEV=sdb2\n'
                'setting_choice f3; echo "default=$DEF_N"\n')
        self.assertEqual(self.ash(body, scan=True, env={"STATE_DIR": state}).splitlines(), ["default=3"])
        with open(os.path.join(state, "perch", "settings.txt")) as f:
            self.assertEqual(f.read(), "default=pu3\n")

    def test_read_choice_answers_with_the_default_when_the_countdown_runs_out(self):
        body = 'TTYS=nonexist; DEFAULT=3; read_choice 1; echo "$CHOICE_TTY $CHOICE"\n'
        self.assertEqual(self.ash(body).strip(), "timeout 3")

    def test_read_choice_waits_only_for_its_own_readers(self):
        # on a Chromebook the screen is the only console, so under the graphical menu there is no reader; the
        # delayed log save, a background job, must not be waited for (it held a choice for 36 s)
        body = ('TTYS=""; GUI_WANT=1; gui_start() { echo "gui 1" > "$1"; }\n'
                'sleep 20 >/dev/null 2>&1 & late=$!\n'
                'start=$(date +%s); read_choice ""; end=$(date +%s)\n'
                'kill $late && echo "$CHOICE_TTY $CHOICE $((end - start < 5))"\n')
        self.assertEqual(self.ash(body).strip(), "gui 1 1")

    def edit_run(self, *lines):
        """Each line is sent to the console FIFO, then read_choice reads it in edit mode; prints the answers."""
        fifo = os.path.join(self.dev, "tty9")
        if not os.path.exists(fifo):
            os.mkfifo(fifo)
        body = 'exec 8<>"$PERCH_DEV/tty9"; TTYS=tty9\n'
        for i, data in enumerate(lines):
            path = os.path.join(self.tmp, "keys%d" % i)
            with open(path, "wb") as f:
                f.write(data)
            body += 'cat "%s" >&8; read_choice "" edit; echo "[$CHOICE_TTY][$CHOICE]"\n' % path
        return self.ash(body, env={"PERCH_DEV": self.dev}).splitlines()

    def test_edit_mode_takes_a_plain_line(self):
        self.assertEqual(self.edit_run(b'cat a\\b "c d"\n'), ['[tty9][cat a\\b "c d"]'])

    def test_edit_mode_backspace_and_del_erase_the_character_before_them(self):
        self.assertEqual(self.edit_run(b"abc\010\010X\177Y\n", b"\010\010quiet\n", b"a\tb\n", b"\177\n"), [
            "[tty9][aY]", "[tty9][quiet]", "[tty9][a b]", "[tty9][]"])

    def test_edit_mode_refuses_arrow_keys_and_takes_the_next_good_line(self):
        refused = "[tty9][\001]"  # REJECT: the escape and the arrow are not dropped, the line is refused
        self.assertEqual(self.edit_run(b"\033[A\n", b"ls\033[D -l\n", b"ls -l\n"),
                         [refused, refused, "[tty9][ls -l]"])

    def test_edit_mode_empty_line_keeps_and_a_typed_pause_is_a_line(self):
        self.assertEqual(self.edit_run(b"\n", b"pause\n"), ["[tty9][]", "[tty9][pause]"])

    def test_edit_prompt_keeps_or_changes_the_command_line(self):
        fifo = os.path.join(self.dev, "tty9")
        if not os.path.exists(fifo):
            os.mkfifo(fifo)
        keys = os.path.join(self.tmp, "keys")
        with open(keys, "wb") as f:
            f.write(b"\033[D\nroot=/dev/sda2\n")
        body = ('exec 8<>"$PERCH_DEV/tty9"; TTYS=tty9; ARGS="quiet splash"\n'
                'cat "%s" >&8; edit_arguments; echo "ARGS=[$ARGS]"\n') % keys
        self.assertEqual(self.ash(body, env={"PERCH_DEV": self.dev}).splitlines(), [
            "Command line (empty line keeps it):", "  quiet splash", "> Line not taken: it has keys this prompt "
            "can't use (arrow keys don't move here; only Backspace works).",
            "Command line unchanged, type it again, or press Enter to keep:", "  quiet splash",
            "> Command line changed:", "  root=/dev/sda2", "ARGS=[root=/dev/sda2]"])

    def test_menu_mode_drops_control_bytes_and_pauses_on_escape(self):
        fifo = os.path.join(self.dev, "tty9")
        if not os.path.exists(fifo):
            os.mkfifo(fifo)
        keys = os.path.join(self.tmp, "keys")
        with open(keys, "wb") as f:
            f.write(b"\001junk\n\033x\n3\n")
        body = 'exec 8<>"$PERCH_DEV/tty9"; TTYS=tty9\ncat "%s" >&8; read_choice ""; echo "[$CHOICE_TTY][$CHOICE]"\n' % keys
        self.assertEqual(self.ash(body, env={"PERCH_DEV": self.dev}).splitlines(), ["[tty9][3]"])

    def test_screen_console_is_back_before_the_menu_says_what_starts(self):
        body = ('gui_stop() { echo "stop [$TTYS]"; }; TTYS=" ttyS0 tty1"\n'
                'gui_begin; echo "menu [$TTYS]"; GUI_UP=1; gui_leave; echo "after [$TTYS]"\n')
        self.assertEqual(self.ash(body).splitlines(),
                         ["menu [ ttyS0]", "stop [ ttyS0 tty1]", "after [ ttyS0 tty1]"])

    def test_perch_additions_go_to_debian_installers_only(self):
        iso = "/mnt/sdb/install.a64/vmlinuz"
        body = ('add_installer_overlay() { echo "$*"; }; log() { :; }\n'
                'drive_of() { case $1 in sd*) echo usb:${1%[0-9]};; *) echo internal;; esac; }\n'
                'run() { GPTNAME=$1 ROOTP=$2 KERNEL=$3; echo "[$1 $2] $(installer_additions "$4")"; }\n'
                'run DEBIAN-ISO mmcblk0p4 ' + iso + '\n'
                'run DEBIAN-ISO sda3 ' + iso + '\n'
                'run - sdc ' + iso + '\n'
                'run ROOT sdc /mnt/sdc/casper/vmlinuz\n'
                'run ROOT mmcblk0p3 /mnt/mmcblk0p3/vmlinuz\n'
                'for f in v p vp; do run - sdc ' + iso + ' $f; done\n')
        self.assertEqual(self.ash(body).splitlines(), [
            "[DEBIAN-ISO mmcblk0p4] di-keep.gz di-media.gz",  # internal: the installer must also find its media
            "[DEBIAN-ISO sda3] di-keep.gz",                   # on a stick it finds the media by itself
            "[- sdc] di-keep.gz",                             # a Debian ISO on a stick of the user's
            "[ROOT sdc] ub-modules.gz", "[ROOT mmcblk0p3] ",  # casper (Ubuntu) on any board; an installed system
            "[- sdc] di-keep.gz",
            "[- sdc] installer: unchanged, without Perch's additions",
            "[- sdc] installer: unchanged, without Perch's additions"])

    def test_casper_installers_get_the_modules_fragment_with_or_without_letter_p(self):
        body = ('log() { :; }; add_installer_overlay() { echo "added $*"; }\n'
                'drive_of() { echo internal; }\n'
                'run() { GPTNAME=$1 ROOTP=$2 KERNEL=$3; echo "[$1 $2] $(installer_additions "$4")"; }\n'
                'run - sda2 /mnt/sda2/casper/vmlinuz\n'
                'run ROOT mmcblk0p3 /mnt/mmcblk0p3/casper/vmlinuz v\n'
                'run - sdc /mnt/sdc/casper/vmlinuz p\n'
                'run ROOT sdc /mnt/sdc/vmlinuz\n')
        self.assertEqual(self.ash(body).splitlines(), [
            "[- sda2] added ub-modules.gz",
            "[ROOT mmcblk0p3] added ub-modules.gz",
            "[- sdc] installer: unchanged, without Perch's additions",
            "[ROOT sdc] "])

    def test_boot_entry_adds_to_a_casper_initrd_whose_kernel_it_unpacks(self):
        # Ubuntu's vmlinuz is compressed: unpack_kernel replaces KERNEL with a file whose path says nothing
        body = ('log() { :; }; add_installer_overlay() { echo "added $*"; }; drive_of() { echo internal; }\n'
                'unpack_kernel() { KERNEL=$RUN/u.Image; }; log_capture() { :; }; choose_dtb() { :; }\n'
                'wifi_status() { echo absent; }; release_all() { :; }; sync() { :; }; autolog_release() { :; }\n'
                'kexec() { :; }; have_fn() { return 1; }\n'
                'mkdir -p $RUN/e\n'
                "printf \"KIND=grub\\nKERNEL=/mnt/sda4/casper/vmlinuz\\nINITRD=/mnt/sda4/casper/initrd\\n"
                "DTB=\\nARGS=quiet\\nTITLE=Ubuntu\\nKEY=iso\\nGPTNAME=PERCH-ISO\\nROOTP=sda4\\n\" > $RUN/e/1\n"
                'boot_entry 1 ""; :\n')
        self.assertIn("added ub-modules.gz", self.ash(body).splitlines())

    def test_casper_fragment_appends_to_the_modules_file(self):
        with open(os.path.join(ROOT, "initramfs", "casper", "zz-perch-modules")) as f:
            fragment = f.read()
        # the zram script in the here-document may exit; the fragment itself is sourced by /init and must not
        sourced = re.sub(r"<<'(\w+)'.*?\n\1\n", "", fragment, flags=re.S)
        self.assertNotIn("exit", sourced)
        self.assertNotIn("set -e", sourced)
        path = os.path.join(self.tmp, "modules")
        self.write(path, "e1000\nusb_storage\n")
        # its background part writes under /run: a temporary directory instead (it waits for /run/initramfs, absent)
        self.write(os.path.join(self.tmp, "fragment.sh"), fragment.replace("/conf/modules", path)
                   .replace("/run/", os.path.join(self.tmp, "fake-run", "")))
        body = '. "%s/fragment.sh"; echo "status $?"; cat "%s"\n' % (self.tmp, path)
        self.assertEqual(self.ash(body).splitlines(), [
            "status 0", "e1000", "usb_storage", "mt6358-regulator", "mt6359-regulator", "usb_storage", "uas"])

    def test_letter_g_adds_the_log_capture_after_the_other_additions(self):
        for name, text in (("initrd", "I"), ("di-keep.gz", "K"), ("di-log.gz", "L")):
            self.write(os.path.join(self.tmp, name), text)
        body = ('log() { :; }; PERCH_BUNDLE="$T"; drive_of() { echo usb:sda; }\n'
                'for f in "" g; do INITRD="$T/initrd"; GPTNAME=- ROOTP=sda KERNEL=/mnt/sda/install.a64/vmlinuz\n'
                '  installer_additions "$f"; log_capture "$f"; echo "[$f] $(cat "$INITRD")"; done\n'
                'INITRD=; log_capture g\n'
                'STATE_DEV=sda2; partuuid() { echo abcd-12; }; INITRD="$T/initrd"; ARGS="--- quiet"; log_capture g\n'
                'echo "$ARGS"\n').replace("$T", self.tmp)
        self.assertEqual(self.ash(body).splitlines(), [
            "[] IK", "log capture: the started system saves its kernel messages to PERCH for 3 minutes",
            "[g] IKL", "log capture: not possible, Perch cannot add to this entry's initramfs",
            "log capture: the started system saves its kernel messages to PERCH for 3 minutes",
            "perch.log=abcd-12 --- quiet"])

    def test_only_the_iso_beside_the_running_perch_is_built_in(self):
        # started from the internal disk (here mmcblk0) with a Perch stick plugged in
        out = self.ash("menu\n", scan=True, env={"PERCH_TEST_OWN": "mmcblk0"}).split("\n")
        self.assertNotIn("Built in", out)
        self.assertTrue(any("Install Debian 13 (USB stick)" in x for x in out), out)

    def add_iso_partition(self, disk, part, num, gpt, info, grub):
        """An ISO partition PART (GPT name GPT) on DISK, with its contents mounted at PERCH_MNT/PART."""
        d = os.path.join(self.dev, DISKS[disk][0], "block", disk, part)
        self.write(os.path.join(d, "partition"), "%d\n" % num)
        self.write(os.path.join(d, "size"), "2000000\n")
        self.write(os.path.join(d, "uevent"), "PARTNAME=%s\n" % gpt)
        os.symlink(d, os.path.join(self.sys, part))
        m = os.path.join(self.mnt, part)
        self.write(os.path.join(m, ".disk", "info"), info)
        self.write(os.path.join(m, "boot", "grub", "grub.cfg"), grub)
        self.kernels(m, grub)
        with open(self.blkid, "a") as f:
            f.write("%s iso9660 - pu-%s %s\n" % (part, part, gpt))

    def test_perch_isos_on_own_disk_are_built_in(self):
        # Perch runs from sdb: its DEBIAN-ISO and a PERCH-ISO (Ubuntu) are built in; the PERCH-ISO on the SD card
        # (mmcblk1) is listed under the SD card only
        self.build_machine()
        self.add_iso_partition("sdb", "sdb4", 4, "PERCH-ISO", DISK_INFO_UBUNTU, GRUB_UBUNTU_ISO)
        self.add_iso_partition("mmcblk1", "mmcblk1p2", 2, "PERCH-ISO", DISK_INFO_UBUNTU, GRUB_UBUNTU_ISO)
        entries = self.ash('scan\nfor f in $RUN/e/*; do . "$f"; case $GPTNAME in DEBIAN-ISO|PERCH-ISO*) '
                           'echo "$SRC $GPTNAME $DRV";; esac; done\n').splitlines()
        self.assertEqual(sorted(set(entries)), ["mmcblk1p2 PERCH-ISO sd", "sdb3 DEBIAN-ISO builtin",
                                                "sdb4 PERCH-ISO builtin"])
        out = self.ash("scan\nmenu\n").split("\n")
        built = []
        for line in out[out.index("Built in") + 1:]:
            if not line.startswith("  ") or "More..." in line:
                break
            built.append(line)
        self.assertEqual(len(built), 2, out)
        self.assertTrue(any("Install Debian 13" in x for x in built), built)
        self.assertTrue(any("Install Ubuntu 26.04" in x for x in built), built)

    def test_an_iso_without_disk_info_is_named_by_its_volume_label(self):
        with open(self.blkid, "a") as f:
            f.write("sdd iso9660 - - OTHERLINUX-42\n")
        body = ('mkdir -p "$PERCH_MNT/sdd" "$PERCH_MNT/sde"\n'
                'for p in sdd sde; do echo "$(inst_name "$PERCH_MNT/$p") / $(iso_label "$PERCH_MNT/$p")"; done\n')
        self.assertEqual(self.ash(body).splitlines(),
                         ["Install OTHERLINUX-42 / OTHERLINUX-42", "Install ISO / ISO"])

    def test_additions_are_appended_after_the_installer_initramfs(self):
        for name, text in (("initrd", "INITRD"), ("di-keep.gz", "KEEP"), ("di-media.gz", "MEDIA")):
            self.write(os.path.join(self.tmp, name), text)
        body = ('log() { :; }; PERCH_BUNDLE="$T"; INITRD="$T/initrd"; add_installer_overlay di-keep.gz di-media.gz\n'
                'echo "$INITRD" | sed "s|$RUN|RUN|"; cat "$INITRD"\n').replace("$T", self.tmp)
        self.assertEqual(self.ash(body).splitlines(), ["RUN/installer.initrd", "INITRDKEEPMEDIA"])

    # ------------------------------------------------------------ names, groups, hidden entries, model
    def test_names_of_systems_and_installers(self):
        for d, text in (("ubuntu", 'NAME="Ubuntu"\nVERSION_ID="24.04"\n'),
                        ("bare", 'NAME="Debian GNU/Linux"\n')):
            self.write(os.path.join(self.tmp, d, "etc", "os-release"), text)
        self.write(os.path.join(self.tmp, "iso", ".disk", "info"), DISK_INFO_UBUNTU)
        self.write(os.path.join(self.tmp, "deb", ".disk", "info"), DISK_INFO_DEBIAN)
        body = ('echo "$(sys_name "$T/ubuntu" first)"; echo "$(sys_name "$T/bare" first)"; '
                'echo "$(sys_name "$T/none" first)"; echo "$(inst_name "$T/iso")"; echo "$(inst_name "$T/deb")"; '
                'echo "$(inst_name "$T/none")"\n').replace("$T", self.tmp)
        self.assertEqual(self.ash(body).splitlines(), [
            "Ubuntu 24.04", "Debian", "first", "Install Ubuntu 26.04", "Install Debian 13", "Install ISO"])

    def test_hidden_entries_are_not_in_the_menu_but_are_listed_in_information(self):
        body = ('add_entry "Kernel partition sdb1  [ChromeOS kpart: priority 1]" kpart /dev/sdb1 "" "" "" sdb1\n'
                'add_entry "Perch itself  [handover test: should show this menu again]" self /dev/sdb2 "" "" "" sdb2\n'
                'group_items\nmenu\necho @@\ninfo\n')
        text = self.ash(body)
        menu_part, info_part = text.split("@@\n", 1)
        self.assertEqual(menu_part.split("\n"), ["", "Perch", "", "  No bootable systems found.",
                                                 "  m) More...", "", "Choose: "])
        self.assertIn("  1) Kernel partition sdb1", info_part)
        self.assertIn("  2) Perch itself", info_part)

    def test_model_of_the_graphical_menu(self):
        out = self.ash("menu_model\n", scan=True).splitlines()
        for line in [
            "H\t0\tInternal storage",
            "I\t0\t1\tDebian 13\tDebian 13 on internal storage, partition 2, kernel 6.12.0\t3",
            "I\t0\t3\tvmlinuz-6.8.0-1\tvmlinuz-6.8.0-1 on SD card, partition 1, kernel 6.8.0-1\t4",
            "I\t0\t8\tInstall Ubuntu 26.04 (USB stick)\tUbuntu-Server 26.04 ISO on USB stick\t6",
            "H\t0\tBuilt in",
            "I\t0\t6\tInstall Debian 13\tDebian 13.0.0 ISO, built in, partition 3\t5",
            "I\t0\t-\tMore...\t-\t7",
            "D\t1\tDebian 13",
            "H\t3\tDebian 13",
            "I\t3\t1\tDebian GNU/Linux\t-\t0",
            "I\t3\t-\tAdvanced options for Debian\t-\t1",
            "I\t7\td\tRescue (Debian)\t-\t0",
            "I\t7\t-\tSettings\t-\t8",
            "I\t8\tc5\tCountdown: 5 s (now)\t-\t0",
        ]:
            self.assertIn(line, out)
        self.assertFalse([x for x in out if x.startswith("S\t")])
        # Information is a page of the graphical menu, its lines choose nothing
        self.assertIn("I\t7\t-\tInformation\t-\t9", out)
        self.assertIn("H\t9\tInformation", out)
        lines = [x.split("\t") for x in out if x.startswith("I\t9\t")]
        self.assertTrue(lines and all(x[2] == "-" and x[5] == "0" for x in lines), lines)
        self.assertTrue(any("entries not in the menu" in x[3] for x in lines), lines)

    def test_title_record_of_the_model(self):
        stick = ('si_is_usb() { return 0; }; perch_installed() { PI_VERSION=0.1.2; }; OWN_DISK=sda\n')
        self.assertEqual(self.ash(stick + "menu_model\n", scan=True).splitlines()[0], "V\t0.1.0\t0.1.2")
        self.assertEqual(self.ash(stick + "PERCH_BUNDLE_VERSION=0.1.9; title_record\n"), "V\t0.1.9\t0.1.2\n")
        internal = 'si_is_usb() { return 1; }; perch_installed() { PI_VERSION=0.1.2; }; OWN_DISK=mmcblk0\n'
        self.assertEqual(self.ash(internal + "title_record\n"), "V\t0.1.0\t\n")
        none = 'si_is_usb() { return 0; }; OWN_DISK=sda\n'
        self.assertEqual(self.ash(none + "title_record\n"), "V\t0.1.0\t\n")

    def test_model_names_keep_to_the_menu_font(self):
        text = ('I\t0\t1\tUbuntu 26.04 \u2013 \u201cResolute\u201d\u2019s \u2192 more\u2026\t-\t0\n'
                'I\t0\t2\tD\u00e9bian \u65e5\u672c ISO\t-\t0\n')
        self.write(os.path.join(self.tmp, "names"), text)
        out = self.ash('model_ascii < "%s"\n' % os.path.join(self.tmp, "names"))
        self.assertEqual(out, 'I\t0\t1\tUbuntu 26.04 - "Resolute"\'s -> more...\t-\t0\n'
                              'I\t0\t2\tD?bian ? ISO\t-\t0\n')

    def test_wifi_line_of_the_handed_over_tree(self):
        if not all(shutil.which(t) for t in ("dtc", "fdtget")):
            self.skipTest("needs dtc and fdtget")
        trees = {"okay": "/dts-v1/;\n/ { soc { mmc@11240000 { compatible = \"x\"; }; }; };",
                 "disabled": "/dts-v1/;\n/ { soc { mmc@11240000 { status = \"disabled\"; }; }; };",
                 "absent": "/dts-v1/;\n/ { soc { other { }; }; };"}
        paths = {}
        for name, text in trees.items():
            src = os.path.join(self.tmp, name + ".dts")
            self.write(src, text)
            paths[name] = os.path.join(self.tmp, name + ".dtb")
            subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", paths[name], src], check=True)
        body = "".join('echo "%s=$(wifi_status %s)"\n' % (n, p) for n, p in paths.items())
        body += 'echo "none=$(wifi_status "")"\n'
        env = {"PATH": self.bin + ":" + os.environ.get("PATH", "")}
        self.assertEqual(self.ash(body, env=env).splitlines(),
                         ["okay=okay", "disabled=disabled", "absent=absent", "none=absent"])


if __name__ == "__main__":
    unittest.main()
