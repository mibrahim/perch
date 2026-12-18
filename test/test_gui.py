# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""The graphical menu: perch-gui (menu/, built by perch/gui.py) and initramfs/gui.sh.

* gui.sh functions run under BusyBox ash with a stub perch-gui (a shell script that writes the key it is
  told to, fails, or waits for SIGTERM); skipped when BusyBox does not run here.
* perch-gui --render draws the first page (and a submenu page) to a PPM file with no device; the picture
  must not be blank. Skipped when clang/lld are missing or the aarch64 binary cannot run (binfmt).
* perch-gui --mode and --restore need /dev/tty1; without access they must fail cleanly (exit 1, a message).
* perch-gui --fbinfo on something that is no framebuffer must fail cleanly.

Run from the project root:  python3 -m unittest discover -s test -p test_gui.py
"""

import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUSYBOX = os.path.join(ROOT, "build", "pkgs", "busybox-static", "usr", "bin", "busybox")
GUI_SH = os.path.join(ROOT, "initramfs", "gui.sh")
BIN = os.path.join(ROOT, "build", "gui", "perch-gui")

MODEL = (
    "H\t0\tInstall\n"
    "I\t0\tn\tInstall Perch to this Chromebook\tErases the internal disk\t0\n"
    "H\t0\tInternal storage\n"
    "I\t0\t3\tDebian 13\tDebian 13.8.0 on internal disk, partition 3\t5\n"
    "H\t0\tUSB stick (SanDisk Ultra 29.8 GB)\n"
    "I\t0\t2\tDebian 13 netinst ISO\tDebian 13.8.0 netinst ISO on USB stick, partition 3\t0\n"
    "H\t0\tBuilt in\n"
    "I\t0\t4\tInstall Debian 13\tBundled installer, Graphical install\t0\n"
    "I\t0\t-\tMore...\tRescue, settings, information, test options, text menu\t1\n"
    "H\t1\tRescue and tools\n"
    "I\t1\t9\tRescue (Debian installer)\tGraphical rescue mode of the bundled ISO\t0\n"
    "I\t1\t10\tInformation\tPerch version, disks, kernel partitions\t0\n"
    "D\t3\tDebian 13\n"
    "S\tPerch 0.1.0: the bundled ISO is 3.9 GB\n"
)


def busybox_runs():
    try:
        return subprocess.run([BUSYBOX, "true"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def tools_present():
    return shutil.which("clang") is not None and (shutil.which("ld.lld") or shutil.which("lld")) is not None


def built_binary():
    """Builds perch-gui (once per run) and returns its path, or None when that cannot be done here."""
    if not tools_present():
        return None
    from perch.gui import build
    try:
        build(BIN, log=lambda *_: None)
    except SystemExit:
        return None
    return BIN


def runs_here(path):
    try:
        return subprocess.run([path, "--mode"], capture_output=True, timeout=30).returncode in (0, 1)
    except OSError:
        return False


# arg() as init has it: perch.NAME=VALUE from GUI_TEST_ARGS (the "kernel command line"), else the default
ARG_FN = r'''
arg() { _a=""; for _w in $GUI_TEST_ARGS; do case $_w in perch.$1=*) _a=${_w#perch.$1=};; esac; done; echo "${_a:-$2}"; }
'''

# a stand-in perch-gui: --mode prints STUB_MODE_OUT, --restore logs, otherwise STUB_MODE picks the behaviour
STUB = r'''#!/bin/sh
case "$1" in
	--mode)  # graphics lasts until --restore, unless STUB_STUCK is set
		if [ -z "$STUB_STUCK" ] && grep -qs restored "$STUB_LOG"; then echo text; else echo "${STUB_MODE_OUT:-text}"; fi
		exit 0;;
	--restore) echo restored >> "$STUB_LOG"; exit 0;;
esac
for a in "$@"; do out=$a; done
case "${STUB_MODE:-ok}" in
	fail) exit 3;;
	term) trap 'echo terminated >> "$STUB_LOG"; exit 0' TERM; while :; do sleep 1; done;;
	*) echo "$STUB_KEY" > "$out"; exit 0;;
esac
'''


@unittest.skipUnless(busybox_runs(), "BusyBox does not run here")
class GuiShellTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, "bin")
        os.mkdir(self.bin)
        for applet in subprocess.run([BUSYBOX, "--list"], capture_output=True, text=True,
                                     check=True).stdout.split():
            os.symlink(BUSYBOX, os.path.join(self.bin, applet))
        self.bundle = os.path.join(self.tmp, "bundle")
        os.makedirs(os.path.join(self.bundle, "bin"))
        self.stub = os.path.join(self.bundle, "bin", "perch-gui")
        with open(self.stub, "w") as f:
            f.write(STUB)
        os.chmod(self.stub, 0o755)
        self.run_dir = os.path.join(self.tmp, "run")
        os.makedirs(self.run_dir)
        self.stub_log = os.path.join(self.tmp, "stub.log")

    def read_stub_log(self):
        if not os.path.exists(self.stub_log):
            return ""
        with open(self.stub_log) as f:
            return f.read()

    def ash(self, body, env=None, args=""):
        """Sources gui.sh and runs BODY in one BusyBox ash; returns (stdout, stderr)."""
        script = ('RUN="$1"; LOG="$RUN/perch.log"; PERCH_BUNDLE="$2"; TIMEOUT=""; DEFAULT=""\n'
                  'out() { printf "%s\\n" "$*"; }\n'
                  'log() { echo "[t] $*" >> "$LOG"; }\n' + ARG_FN +
                  '. "$3"\n' + body + "\n")
        e = {"PATH": self.bin, "GUI_TEST_ARGS": args, "STUB_LOG": self.stub_log}
        e.update(env or {})
        r = subprocess.run([os.path.join(self.bin, "ash"), "-c", script, "t", self.run_dir,
                            self.bundle, GUI_SH], capture_output=True, text=True, timeout=120, env=e)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout, r.stderr

    def test_model_is_what_menu_model_prints(self):
        """gui_model writes exactly the records menu_model prints (menu_model is init's; a stand-in here)."""
        model = os.path.join(self.run_dir, "model")
        with open(os.path.join(self.tmp, "records.txt"), "w") as f:
            f.write(MODEL)
        self.ash('menu_model() { cat "%s"; }\ngui_model "%s"' % (os.path.join(self.tmp, "records.txt"), model))
        with open(model) as f:
            self.assertEqual(f.read(), MODEL)

    def test_available_needs_binary_and_switch(self):
        has_fb = os.path.exists("/dev/fb0")
        out, _ = self.ash('gui_available && echo yes || echo no')
        self.assertEqual(out.strip(), "yes" if has_fb else "no")
        out, _ = self.ash('gui_available && echo yes || echo no', args="perch.gui=0")
        self.assertEqual(out.strip(), "no")
        os.remove(self.stub)
        out, _ = self.ash('gui_available && echo yes || echo no')
        self.assertEqual(out.strip(), "no")

    def test_start_reports_the_choice(self):
        fifo = os.path.join(self.run_dir, "choice")
        os.mkfifo(fifo)
        out, _ = self.ash('gui_start "%s"\nread line < "%s"\necho "$line"\ngui_stop' % (fifo, fifo),
                          env={"STUB_KEY": "3"})
        self.assertIn("gui 3", out.splitlines())   # the handback prints "Starting ..." after it
        self.assertIn("restored", self.read_stub_log())

    def test_back_is_not_announced_as_a_start(self):
        out, _ = self.ash('CHOICE=0; gui_handback; CHOICE=12; gui_handback')
        self.assertEqual(out.split("\n")[:2], ["", "Starting ..."])

    def test_failed_binary_reports_failed(self):
        fifo = os.path.join(self.run_dir, "choice")
        os.mkfifo(fifo)
        out, _ = self.ash('gui_start "%s"\nread line < "%s"\necho "$line"' % (fifo, fifo),
                          env={"STUB_MODE": "fail"})
        self.assertEqual(out.strip(), "gui !failed")

    def test_stop_sends_term_and_hands_back(self):
        fifo = os.path.join(self.run_dir, "choice")
        os.mkfifo(fifo)
        out, _ = self.ash('gui_start "%s"\nsleep 1\ngui_stop\necho stopped' % fifo,
                          env={"STUB_MODE": "term"})
        self.assertIn("stopped", out)
        log = self.read_stub_log()
        self.assertIn("terminated", log)
        self.assertIn("restored", log)

    def test_console_check_restores_graphics_only(self):
        self.ash('console_check', env={"STUB_MODE_OUT": "text"})
        self.assertNotIn("restored", self.read_stub_log())
        out, _ = self.ash('console_check', env={"STUB_MODE_OUT": "graphics"})
        self.assertEqual(out.splitlines(), ["  console was in graphics mode, restoring text mode",
                                            "  console text mode"])
        self.assertIn("restored", self.read_stub_log())

    def test_console_check_says_when_restoring_did_not_help(self):
        out, _ = self.ash('console_check', env={"STUB_MODE_OUT": "graphics", "STUB_STUCK": "1"})
        self.assertEqual(out.splitlines()[-1], "  console graphics mode")


class FontTest(unittest.TestCase):
    """Every character Perch itself writes into the graphical menu is in the menu's fonts."""

    SOURCES = ("initramfs/init", "initramfs/menu.sh", "initramfs/gui.sh", "initramfs/selfinstall.sh",
               "initramfs/ubuntu.sh", "initramfs/perchfs.sh", "initramfs/dtb.sh", "initramfs/grub.awk", "menu/perch-gui.c")

    def font_characters(self):
        """The characters every enabled Montserrat font has, from the generator options each file records."""
        with open(os.path.join(ROOT, "menu", "lv_conf.h")) as f:
            sizes = re.findall(r"^#define LV_FONT_MONTSERRAT_(\d+) +1\b", f.read(), re.M)
        self.assertTrue(sizes)
        common = None
        for size in sizes:
            path = os.path.join(ROOT, "menu", "lvgl", "src", "font", "lv_font_montserrat_%s.c" % size)
            with open(path) as f:
                ranges = re.search(r"--font Montserrat-Medium\.ttf -r (\S+)", f.read(4096)).group(1)
            chars = set()
            for part in ranges.split(","):
                lo, _, hi = part.partition("-")
                chars.update(range(int(lo, 0), int(hi or lo, 0) + 1))
            common = chars if common is None else common & chars
        return common

    def test_labels_use_only_characters_the_fonts_have(self):
        have = self.font_characters()
        self.assertNotIn(0x2192, have)  # the arrow that showed as an empty box
        bad = []
        for name in self.SOURCES:
            with open(os.path.join(ROOT, name), encoding="utf-8") as f:
                for n, line in enumerate(f, 1):
                    bad += ["%s:%d U+%04X" % (name, n, ord(c)) for c in line if ord(c) > 0x7E and ord(c) not in have]
        self.assertEqual(bad, [])


@unittest.skipUnless(built_binary() and runs_here(BIN or ""), "perch-gui cannot be built or run here")
class GuiRenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        assets = os.path.join(cls.tmp, "graphics")
        os.makedirs(assets)
        w, h = 1366, 768
        with open(os.path.join(assets, "wall.rgb"), "wb") as f:  # a gradient stands in for the wallpaper
            f.write(struct.pack("<II", w, h))
            row = bytearray()
            for y in range(h):
                for x in range(w):
                    row += bytes((x * 255 // w, y * 255 // h, 128))
            f.write(bytes(row))
        lw, lh = 64, 48
        px = bytearray()  # a checkerboard logo with transparent squares
        for y in range(lh):
            for x in range(lw):
                px += bytes((230, 170, 60, 255 if (x // 8 + y // 8) % 2 else 0))
        with open(os.path.join(assets, "lowres.rgba"), "wb") as f:
            f.write(struct.pack("<II", lw, lh))
            f.write(bytes(px))
        cls.assets = assets
        cls.model = os.path.join(cls.tmp, "model")
        with open(cls.model, "w") as f:
            f.write(MODEL)

    def render(self, name, *extra):
        path = os.path.join(self.tmp, name + ".ppm")
        r = subprocess.run([BIN, "--assets", self.assets, "--render", path, "--size", "1366x768",
                            *extra, self.model], capture_output=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr.decode(errors="replace"))
        with open(path, "rb") as f:
            data = f.read()
        parts = data.split(b"\n", 3)
        self.assertEqual(parts[0], b"P6")
        self.assertEqual(parts[1], b"1366 768")
        pixels = parts[3]
        self.assertEqual(len(pixels), 1366 * 768 * 3)
        return pixels

    def test_main_page_is_not_blank(self):
        px = self.render("main")
        colours = {px[i:i + 3] for i in range(0, len(px), 3 * 97)}
        self.assertGreater(len(colours), 200)

    def test_submenu_page_differs_from_main(self):
        main = self.render("main2")
        sub = self.render("sub", "--page", "1")
        self.assertNotEqual(main, sub)
        self.assertGreater(len({sub[i:i + 3] for i in range(0, len(sub), 3 * 97)}), 200)

    def test_versions_are_drawn_in_the_title(self):
        def top(px):  # the header band: the list is centred below it
            return px[:1366 * 110 * 3]
        with open(self.model) as f:
            model = f.read()
        seen = []
        for name, record in (("none", ""), ("own", "V\t0.1.4\t\n"), ("both", "V\t0.1.4\t0.1.2\n")):
            path = os.path.join(self.tmp, name + ".model")
            with open(path, "w") as f:
                f.write(record + model)
            out = os.path.join(self.tmp, name + "-title.ppm")
            subprocess.run([BIN, "--assets", self.assets, "--render", out, "--size", "1366x768", path],
                           check=True, capture_output=True, timeout=120)
            with open(out, "rb") as f:
                seen.append(top(f.read().split(b"\n", 3)[3]))
        self.assertEqual(len(set(seen)), 3, "the version and the installed version each change the header")

    def test_countdown_is_drawn_large_in_the_lower_half(self):
        blue = bytes((0x2f, 0x6f, 0xb3))  # the selection bar's colour

        def blue_below_middle(px):
            half = px[1366 * 3 * 420: 1366 * 3 * 660]
            return sum(1 for i in range(0, len(half), 3) if half[i:i + 3] == blue)

        still = blue_below_middle(self.render("no-countdown"))
        counting = blue_below_middle(self.render("countdown", "--timeout", "5", "--default", "1"))
        self.assertGreater(counting - still, 3000, "the number and the name, in the selection bar's blue")

    def test_fbinfo_of_something_else_fails_cleanly(self):
        for path, says in (("/dev/null", b"not a framebuffer"), (os.path.join(self.tmp, "none"), b"cannot be opened")):
            r = subprocess.run([BIN, "--fbinfo", path], capture_output=True, timeout=30)
            self.assertEqual(r.returncode, 1, r)
            self.assertIn(says, r.stderr)

    def test_mode_without_tty_fails_cleanly(self):
        if os.access("/dev/tty1", os.R_OK | os.W_OK):
            self.skipTest("this account can open /dev/tty1")
        for args in (["--mode"], ["--restore"]):
            r = subprocess.run([BIN, *args], capture_output=True, timeout=30)
            self.assertEqual(r.returncode, 1, r)
            self.assertIn(b"tty1", r.stderr)


if __name__ == "__main__":
    unittest.main()
