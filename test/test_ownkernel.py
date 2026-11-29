# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Perch's own kernel: the configuration fragments and the build's checks (perch/mainline.py), the
image names, defaults and command line, initramfs/autolog.sh, which saves the kernel log to PERCH by
itself, and init's rule for when a self-installed Perch counts as working. No kernel is built here.

Run from the project root:  python3 -m unittest discover -s test -p test_ownkernel.py
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from perch import build, cli, image, kernel, mainline  # noqa: E402

BUSYBOX = os.path.join(ROOT, "build", "pkgs", "busybox-static", "usr", "bin", "busybox")


class ConfigTest(unittest.TestCase):
    def test_parse_both_ways_of_switching_off(self):
        got = mainline.parse_config('# a comment\nCONFIG_A=y\nCONFIG_B=n\n# CONFIG_C is not set\n'
                                    'CONFIG_S="x y"\nCONFIG_N=8\n')
        self.assertEqual(got, {"CONFIG_A": "y", "CONFIG_B": "n", "CONFIG_C": "n", "CONFIG_S": '"x y"',
                               "CONFIG_N": "8"})

    def test_a_mistyped_line_is_refused(self):
        with self.assertRaises(SystemExit):
            mainline.parse_config("CONFIG_A y\n")

    def test_allconfig_text_round_trips(self):
        want = {"CONFIG_A": "y", "CONFIG_B": "n", "CONFIG_N": "8"}
        text = mainline.allconfig_text(want)
        self.assertIn("# CONFIG_B is not set\n", text)
        self.assertEqual(mainline.parse_config(text), want)

    def test_unhonoured_lines_are_reported(self):
        want = {"CONFIG_A": "y", "CONFIG_B": "n", "CONFIG_C": "y", "CONFIG_D": "n"}
        final = "CONFIG_A=y\n# CONFIG_C is not set\nCONFIG_D=y\n"
        self.assertEqual(mainline.config_problems(want, final),
                         ["CONFIG_C: asked for y, got n", "CONFIG_D: asked for n, got y"])

    def test_one_kernel_for_every_family(self):
        full = mainline.requested_config("perch")
        self.assertEqual(full["CONFIG_LOCALVERSION"], '"-perch"')
        for key in ("CONFIG_KEXEC", "CONFIG_KEXEC_FILE", "CONFIG_RD_XZ", "CONFIG_SQUASHFS_XZ",
                    "CONFIG_EXT4_USE_FOR_EXT2", "CONFIG_BINFMT_SCRIPT", "CONFIG_KALLSYMS_ALL", "CONFIG_RANDOMIZE_BASE",
                    "CONFIG_CROS_EC_SPI", "CONFIG_CROS_EC_I2C", "CONFIG_KEYBOARD_CROS_EC", "CONFIG_USB_HID",
                    "CONFIG_ARCH_MEDIATEK", "CONFIG_ARCH_ROCKCHIP", "CONFIG_ARCH_QCOM",
                    "CONFIG_PINCTRL_MT8173", "CONFIG_PINCTRL_MT8183", "CONFIG_PINCTRL_MT8186",
                    "CONFIG_PINCTRL_MT8188", "CONFIG_PINCTRL_MT8192", "CONFIG_PINCTRL_MT8195",
                    "CONFIG_CLK_RK3399", "CONFIG_PINCTRL_SC7180", "CONFIG_PINCTRL_SC7280",
                    "CONFIG_MMC_MTK", "CONFIG_MMC_SDHCI_MSM", "CONFIG_MMC_SDHCI_OF_ARASAN",
                    "CONFIG_USB_XHCI_MTK", "CONFIG_USB_DWC3_QCOM", "CONFIG_USB_DWC3_OF_SIMPLE",
                    "CONFIG_DRM_MEDIATEK", "CONFIG_DRM_ROCKCHIP", "CONFIG_DRM_MSM_DPU",
                    "CONFIG_DRM_ANALOGIX_ANX7625", "CONFIG_DRM_PARADE_PS8640", "CONFIG_DRM_TI_SN65DSI86",
                    "CONFIG_DRM_ITE_IT6505", "CONFIG_DRM_PANEL_EDP", "CONFIG_DRM_PANEL_BOE_TV101WUM_NL6",
                    "CONFIG_GOOGLE_FRAMEBUFFER_COREBOOT", "CONFIG_GOOGLE_MEMCONSOLE_COREBOOT",
                    "CONFIG_DRM_SIMPLEDRM", "CONFIG_FB_DEVICE", "CONFIG_FRAMEBUFFER_CONSOLE",
                    "CONFIG_VIRTIO_BLK", "CONFIG_DRM_VIRTIO_GPU_KMS"):
            self.assertEqual(full.get(key), "y", key)
        self.assertNotIn("m", full.values())
        for gpu in ("CONFIG_DRM_PANFROST", "CONFIG_DRM_PANTHOR", "CONFIG_DRM_LIMA", "CONFIG_MODULES"):
            self.assertNotEqual(full.get(gpu), "y", gpu)

    def test_the_variant_without_display_drivers(self):
        full, bare = mainline.requested_config("perch"), mainline.requested_config("perch-nodisplay")
        self.assertNotIn("perch-nodisplay", mainline.FLAVOURS)
        self.assertLessEqual(set(bare), set(full))
        for key in ("CONFIG_DRM_MEDIATEK", "CONFIG_DRM_ROCKCHIP", "CONFIG_DRM_MSM", "CONFIG_DRM_PANEL_EDP"):
            self.assertNotIn(key, bare)
        self.assertEqual(bare["CONFIG_DRM_SIMPLEDRM"], "y")

    def test_every_fragment_is_used(self):
        files = {n[:-len(".config")] for n in os.listdir(mainline.FRAGMENT_DIR) if n.endswith(".config")}
        self.assertEqual(set(mainline.fragment_names("perch")), files)
        self.assertEqual(len(mainline.fragment_names("perch")), len(files), "no fragment twice")

    def test_no_fragment_asks_for_a_symbol_twice_differently(self):
        seen = {}
        for name in mainline.fragment_names("perch"):
            with open(os.path.join(mainline.FRAGMENT_DIR, name + ".config")) as f:
                for key, value in mainline.parse_config(f.read()).items():
                    self.assertEqual(seen.setdefault(key, value), value, "%s in %s" % (key, name))

    def test_patches_say_their_licence(self):
        found = mainline.patches()
        self.assertTrue(found)
        for path in found:
            with open(path) as f:
                self.assertTrue(f.readline().startswith("SPDX-License-Identifier: GPL-2.0"), path)
        self.assertIn(mainline.SOURCE["sha256"], mainline.source_id())
        self.assertEqual(len(mainline.source_id().split()), 1 + len(found))


class ToolchainTest(unittest.TestCase):
    TOOLS = ("clang", "ld.lld", "llvm-ar", "llvm-nm", "llvm-objcopy", "llvm-objdump", "llvm-readelf",
             "llvm-strip")

    def which(self, *suffixes, without=()):
        names = {t + s for s in suffixes for t in self.TOOLS} - set(without)
        return lambda name: "/usr/bin/" + name if name in names else None

    def test_unversioned_first(self):
        self.assertEqual(mainline.find_llvm(self.which("", "-21")), "1")

    def test_newest_complete_versioned_set(self):
        self.assertEqual(mainline.find_llvm(self.which("-16", "-21", without=("llvm-nm-21",))), "-16")

    def test_none(self):
        with self.assertRaises(SystemExit):
            mainline.find_llvm(self.which("-14"))

    def test_make_environment_drops_the_callers_settings_and_identity(self):
        saved = dict(os.environ)
        try:
            os.environ.update({"ARCH": "x86", "CROSS_COMPILE": "x-", "KBUILD_OUTPUT": "/tmp/x",
                               "MAKEFLAGS": "-j1", "LOCALVERSION": "-me"})
            env = mainline.make_env({"BISON_PKGDATADIR": "/b"})
        finally:
            os.environ.clear()
            os.environ.update(saved)
        for key in ("ARCH", "CROSS_COMPILE", "KBUILD_OUTPUT", "MAKEFLAGS", "LOCALVERSION"):
            self.assertNotIn(key, env)
        self.assertEqual((env["KBUILD_BUILD_USER"], env["KBUILD_BUILD_HOST"]), ("perch", "perch"))
        self.assertIn("1970", env["KBUILD_BUILD_TIMESTAMP"])
        self.assertEqual(env["BISON_PKGDATADIR"], "/b")


class FlavourTest(unittest.TestCase):
    def test_not_part_of_all(self):
        self.assertEqual(kernel.OWN_FLAVOURS, ("perch",))
        self.assertNotIn("perch", kernel.FLAVOURS)
        self.assertEqual(cli.flavours("all", "kukui"), list(kernel.FLAVOURS))

    def test_image_names_carry_the_version(self):
        saved = os.environ.get("PERCH_VERSION")
        os.environ["PERCH_VERSION"] = "9.8.7"
        try:
            self.assertEqual(image.image_name("perch", "img"), "perch-9.8.7-arm64.img")
            self.assertEqual(image.image_name("perch", "img", "lite"), "perch-9.8.7-arm64-lite.img")
            self.assertEqual(image.image_name("perch", "kpart"), "perch-9.8.7-arm64.kpart")
            self.assertEqual(image.image_name("chromebook", "img"), "perch-kukui-chromebook.img")
        finally:
            if saved is None:
                del os.environ["PERCH_VERSION"]
            else:
                os.environ["PERCH_VERSION"] = saved

    def test_board_chromebooks(self):
        self.assertEqual(build.default_kernel("kukui"), "chromebook")
        conf = build.board_conf("chromebooks")
        self.assertEqual(conf["kernel"], ["perch"])
        for family in ("mt8173", "mt8183", "mt8186", "mt8188", "mt8192", "mt8195", "rk3399", "sc7180", "sc7280"):
            self.assertTrue(any(family in g for g in conf["dtb"]), family)
        # the kappa tree is made minimal with kukui's rules, which touch no other board
        self.assertEqual(build.standard_dtb("chromebooks", "perch"), "minimal")
        self.assertEqual(build.dtb_rules("chromebooks", "minimal"), build.dtb_rules("kukui", "minimal"))
        self.assertEqual(build.standard_dtb("chromebooks", "stable"), "stock")

    def test_perch_kernel_is_the_default(self):
        seen = []
        real = build.build
        build.build = lambda **kw: seen.append((kw["board"], kw["flavour"]))
        try:
            for argv in ([], ["--kernel", "perch"], ["--kernel", "chromebook"], ["--board", "kukui"],
                         ["--board", "kukui", "--kernel", "perch"], ["--kernel", "stable"]):
                cli.main(["build"] + argv)
        finally:
            build.build = real
        self.assertEqual(seen, [("chromebooks", "perch"), ("chromebooks", "perch"), ("kukui", "chromebook"),
                                ("kukui", "chromebook"), ("kukui", "perch"), ("kukui", "stable")])

    def test_the_unchanged_test_board_tree_travels_in_both_boards_images(self):
        self.assertEqual(build.TEST_TREES["chromebooks"], build.TEST_TREES["kukui"])

    def test_a_build_is_named_after_what_it_is_made_of(self):
        saved = os.environ.pop("PERCH_BUILD", None)
        try:
            a = build.build_id([b"one", b"two"])
            self.assertRegex(a, r"^[0-9a-f]{8}$")
            self.assertEqual(build.build_id([b"one", b"two"]), a)
            self.assertNotEqual(build.build_id([b"one", b"Two"]), a)
            self.assertNotEqual(build.build_id([b"onet", b"wo"]), a)
            os.environ["PERCH_BUILD"] = "00000002"
            self.assertEqual(build.build_id([b"one"]), "00000002")
            os.environ["PERCH_BUILD"] = "next"
            with self.assertRaises(SystemExit):
                build.build_id([b"one"])
        finally:
            os.environ.pop("PERCH_BUILD", None)
            if saved is not None:
                os.environ["PERCH_BUILD"] = saved

    def test_command_line(self):
        words = build.KERNEL_CMDLINE["perch"].split()
        for w in ("console=tty1", "perch.kpart=%U", "clk_ignore_unused", "pd_ignore_unused",
                  "regulator_ignore_unused", "msm.skip_gpu=1", "msm.separate_gpu_kms=1",
                  "perch.autolog=5,20,60"):
            self.assertIn(w, words)
        self.assertNotIn("autolog", build.KERNEL_CMDLINE["chromebook"])


def busybox_runs():
    try:
        return subprocess.run([BUSYBOX, "true"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@unittest.skipUnless(busybox_runs(), "BusyBox does not run here")
class AutologTest(unittest.TestCase):
    KPART = "11111111-2222-3333-4444-555555555555"

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = self.path("bin")
        os.mkdir(self.bin)
        for applet in subprocess.run([BUSYBOX, "--list"], capture_output=True, text=True,
                                     check=True).stdout.split():
            os.symlink(BUSYBOX, os.path.join(self.bin, applet))
        # blkid knows the PARTUUID of sda1 only; dmesg is a fixed line
        self.stub("blkid", 'case $5 in */sda1) echo %s;; *) echo other;; esac' % self.KPART.upper())
        # a disk sda (Perch's stick) and a disk mmcblk0 with a PERCH partition that must never be used
        block = self.path("sys", "class", "block")
        os.makedirs(block)
        for disk, parts in (("sda", (("sda1", "PERCH-KERN"), ("sda2", "PERCH"))),
                            ("mmcblk0", (("mmcblk0p1", "PERCH"),))):
            d = self.path("sys", "devices", disk)
            os.makedirs(d)
            os.symlink(d, os.path.join(block, disk))
            for part, name in parts:
                self.write(os.path.join(d, part, "partition"), "1\n")
                self.write(os.path.join(d, part, "uevent"), "DEVNAME=%s\nPARTNAME=%s\n" % (part, name))
                os.symlink(os.path.join(d, part), os.path.join(block, part))
        self.write(self.path("sys", "class", "drm", "card0-eDP-1", "status"), "connected\n")
        self.write(self.path("sys", "firmware", "log"), "coreboot says hello\n")
        self.write(self.path("proc", "uptime"), "100.00 1.00\n")
        self.write(self.path("proc", "fb"), "0 simpledrmdrmfb\n")
        self.write(self.path("proc", "cmdline"), "console=tty1\n")
        self.write(self.path("proc", "device-tree", "firmware", "coreboot", "reg"), "\x01\x02")
        os.mkdir(self.path("stick"))  # what "mounting" sda2 shows

    def path(self, *parts):
        return os.path.join(self.tmp, *parts)

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def stub(self, name, body):
        p = os.path.join(self.bin, name)
        if os.path.lexists(p):
            os.unlink(p)
        self.write(p, "#!%s/sh\necho \"%s $*\" >> %s\n%s\n" % (self.bin, name, self.path("calls"), body))
        os.chmod(p, 0o755)

    def sh(self, script):
        # "mounting" replaces the mount point by a link to the directory that stands for the partition
        self.stub("fakemount", 'echo "$1" >> %s; rmdir "$2"; ln -s %s "$2"' % (self.path("mounted"), self.path("stick")))
        self.stub("fakeumount", 'rm "$1"')
        env = {"PATH": self.bin, "PERCH_RUN": self.path("run"), "AL_SYS": self.path("sys"),
               "AL_PROC": self.path("proc"), "AL_DEV": "/dev", "AL_MOUNT": "fakemount",
               "AL_UMOUNT": "fakeumount", "AL_LATE": "2"}
        head = ('AL_SOURCE_ONLY=1; . "%s/initramfs/autolog.sh"; mkdir -p "$RUN"\n'
                # a function: ash would run its own dmesg applet before a stub in PATH
                "dmesg() { echo '[    1.0] hello from the kernel'; }\n") % ROOT
        r = subprocess.run([os.path.join(self.bin, "ash"), "-c", head + script], env=env, capture_output=True,
                           text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def logs(self):
        d = self.path("stick", "perch", "logs")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def read(self, *parts):
        with open(self.path(*parts), errors="replace") as f:
            return f.read()

    def test_only_the_perch_partition_of_the_boot_disk(self):
        self.assertEqual(self.sh('perch_dev %s' % self.KPART), "sda2\n")
        self.assertEqual(self.sh('perch_dev 99999999-0000 || echo none'), "none\n")

    def test_saves_each_time_under_one_number(self):
        os.makedirs(self.path("stick", "perch", "logs"))
        self.write(self.path("stick", "perch", "logs", "auto-0009-t5.txt"), "old")
        self.sh('main 5,20,x,60 %s' % self.KPART)
        self.assertEqual(self.logs(), ["auto-0009-t5.txt", "auto-0010-t20.txt", "auto-0010-t5.txt",
                                       "auto-0010-t60.txt"])
        text = self.read("stick", "perch", "logs", "auto-0010-t20.txt")
        self.assertIn("no menu program yet", text)
        for want in ("0 simpledrmdrmfb", "card0-eDP-1/status: connected", "coreboot says hello",
                     "firmware/coreboot/reg:  01 02", "hello from the kernel", "console=tty1"):
            self.assertIn(want, text)
        self.assertEqual(set(self.read("mounted").split()), {"/dev/sda2"})
        self.assertFalse(os.path.exists(self.path("run", "autolog.lock")))

    def test_asks_the_menu_program_for_the_pixel_format(self):
        gui = self.path("run", "bundle", "bin", "perch-gui")
        self.write(gui, "#!%s/sh\necho \"red 16:8 ($1)\"\n" % self.bin)
        os.chmod(gui, 0o755)
        self.sh('main 5 %s' % self.KPART)
        self.assertIn("red 16:8 (--fbinfo)", self.read("stick", "perch", "logs", "auto-0001-t5.txt"))

    def test_removes_older_starts_when_room_is_short(self):
        d = self.path("stick", "perch", "logs")
        for n in range(1, 4):
            self.write(os.path.join(d, "auto-%04d-t5.txt" % n), "old")
        self.write(os.path.join(d, "boot-0001.log"), "Perch's own")
        # a stand-in df: 1 MiB free for every file of this kind that is gone
        df = ('df() { _n=$(ls "$2" | grep -c "^auto-"); echo "Filesystem 1K-blocks Used Available Use%% Mounted"; '
              'echo "x 1 1 $(( (4 - _n) * 1024 )) 1%% /m"; }\nROOM=3500\n')
        self.sh(df + 'main 5 %s' % self.KPART)
        self.assertEqual(self.logs(), ["auto-0004-t5.txt", "boot-0001.log"])

    def test_leaves_a_full_partition_alone(self):
        out = self.sh('df() { echo head; echo "x 1 1 0 100%% /m"; }\nmain 5 %s' % self.KPART)
        self.assertIn("no room on PERCH", out)
        self.assertIn("t=5 not saved", out)
        self.assertEqual(self.logs(), [])

    def usable(self, compat, framebuffer, inputs, script='unusable_why 0'):
        self.write(self.path("compatible"), compat)
        for sub_ in ("gfx", "input"):
            shutil.rmtree(self.path(sub_), ignore_errors=True)
        if framebuffer:
            self.write(self.path("gfx", "fb0", "name"), framebuffer + "\n")
        for i, name in enumerate(inputs):
            self.write(self.path("input", "input%d" % i, "name"), name + "\n")
        head = ('PERCH_SOURCE_ONLY=1; PERCH_RUN="$1/run"; PERCH_LIB="$2/initramfs"; PERCH_SYSBLK="$1/sys"\n'
                '. "$2/initramfs/init"\nsleep() { :; }; PERCH_COMPAT_FILE="$1/compatible"\n'
                'PERCH_SYSGFX="$1/gfx"; PERCH_SYSINPUT="$1/input"\n'
                'log() { echo "log: $*"; }; out() { echo "out: $*"; }\n')
        r = subprocess.run([os.path.join(self.bin, "ash"), "-c", head + script, "t", self.tmp, ROOT],
                           env={"PATH": self.bin}, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    CHROMEBOOK = "google,kappa\0mediatek,mt8183\0"

    def test_a_perch_with_a_picture_and_keys_counts_as_working(self):
        self.assertEqual(self.usable(self.CHROMEBOOK, "mediatekdrmfb", ["cros_ec", "cros_ec_buttons"]), "")
        self.assertEqual(self.usable(self.CHROMEBOOK, "msmdrmfb", ["gpio-keys", "cros_ec_buttons"]), "")
        self.assertEqual(self.usable("linux,dummy-virt\0", "", []), "", "other machines are not judged")

    def test_a_perch_without_them_does_not(self):
        self.assertEqual(self.usable(self.CHROMEBOOK, "", ["cros_ec"]), "no display")
        self.assertIn("firmware's framebuffer", self.usable(self.CHROMEBOOK, "simpledrmdrmfb", ["cros_ec"]))
        self.assertEqual(self.usable(self.CHROMEBOOK, "mediatekdrmfb", ["Elan Touchpad"]),
                         "no built-in keyboard or buttons")
        self.assertEqual(self.usable(self.CHROMEBOOK, "", []), "no display, and no built-in keyboard or buttons")

    def test_flags_change_only_for_a_working_perch(self):
        script = ('OWN_DISK=mmcblk0; OWN_NUM=2; OWN_PART=mmcblk0p2; PERCH_PROVE_WAIT=0\n'
                  'kpart_attrs() { echo "$ATTRS"; }; pf_mark_successful() { echo "marked $*"; PF_PROMOTED=1; }\n'
                  'set_current() { echo current; }\nATTRS="priority 0, tries 0, successful 0"; prove_self\n')
        good = self.usable(self.CHROMEBOOK, "mediatekdrmfb", ["cros_ec"], script)
        self.assertIn("marked mmcblk0 2", good)
        self.assertIn("current", good)
        bad = self.usable(self.CHROMEBOOK, "", ["cros_ec"], script)
        self.assertNotIn("marked mmcblk0", bad)
        self.assertNotIn("\ncurrent", bad)
        self.assertIn("NOT marked as working (no display)", bad)
        proven = self.usable(self.CHROMEBOOK, "", [], script.replace('ATTRS="priority 0, tries 0, successful 0"',
                                                                     'ATTRS="priority 2, tries 0, successful 1"'))
        self.assertEqual(proven, "", "a Perch already marked is not judged again")

    def test_init_waits_for_a_display_on_chromebooks_only(self):
        for compat, want in (("google,lazor\0qcom,sc7180\0", "1"), ("google,kevin\0rockchip,rk3399\0", "1"),
                             ("linux,dummy-virt\0", "0")):
            self.write(self.path("compatible"), compat)
            script = ('PERCH_SOURCE_ONLY=1; PERCH_RUN="$1/run"; PERCH_LIB="$2/initramfs"; PERCH_SYSBLK="$1/sys"\n'
                      '. "$2/initramfs/init"\nlog() { :; }; usleep() { :; }; ls() { :; }\n'
                      'WAIT=1; OWN_KPART=""; PERCH_COMPAT_FILE="$1/compatible"; wait_disks; echo "$panel"\n')
            r = subprocess.run([os.path.join(self.bin, "ash"), "-c", script, "t", self.tmp, ROOT],
                               env={"PATH": self.bin}, capture_output=True, text=True, timeout=120)
            self.assertEqual(r.stdout.split(), [want], r.stderr)

    def test_keeps_the_newest_eight_starts(self):
        d = self.path("stick", "perch", "logs")
        for n in range(1, 13):
            self.write(os.path.join(d, "auto-%04d-t5.txt" % n), "old")
        self.write(os.path.join(d, "boot-0001.log"), "Perch's own")
        self.sh('main 5 %s' % self.KPART)
        self.assertEqual(self.logs(), ["auto-%04d-t5.txt" % n for n in range(6, 14)] + ["boot-0001.log"])

    def test_nothing_is_mounted_while_init_holds_the_partition(self):
        out = self.sh('mkdir "$RUN/autolog.hold"; echo x > "$RUN/s"; save 5 sda2 "$RUN/s"; echo "rc $?"')
        self.assertIn("rc 2", out)
        self.assertFalse(os.path.exists(self.path("mounted")))
        self.assertFalse(os.path.exists(self.path("run", "autolog.lock")))

    def test_waits_out_a_long_hold(self):
        # held for longer than the tries allow: still saved once released
        out = self.sh('mkdir "$RUN/autolog.hold"; ( sleep 4; rmdir "$RUN/autolog.hold" ) & main 5 %s; wait' % self.KPART)
        self.assertIn("t=5 saved to sda2", out)

    def test_gives_up_without_a_perch_partition(self):
        self.assertIn("t=5 not saved", self.sh('main 5 99999999-0000'))
        self.assertIn("no perch.kpart", self.sh('main 5 "" || true'))

    def test_init_holds_after_a_write_under_way(self):
        env = {"PATH": self.bin}
        script = ('PERCH_SOURCE_ONLY=1; PERCH_RUN="$1/run"; PERCH_LIB="$2/initramfs"; PERCH_SYSBLK="$1/sys"\n'
                  '. "$2/initramfs/init"\nmkdir -p "$RUN/autolog.lock"\n'
                  '( sleep 1; echo written >> "$1/order"; rmdir "$RUN/autolog.lock" ) &\n'
                  'autolog_hold; echo held >> "$1/order"; [ -d "$RUN/autolog.hold" ] && echo yes\n'
                  'autolog_release; autolog_release; [ -d "$RUN/autolog.hold" ] || echo released\n'
                  'wait\n')
        r = subprocess.run([os.path.join(self.bin, "ash"), "-c", script, "t", self.tmp, ROOT], env=env,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.stdout.split(), ["yes", "released"], r.stderr)
        self.assertEqual(self.read("order").split(), ["written", "held"])


if __name__ == "__main__":
    unittest.main()
