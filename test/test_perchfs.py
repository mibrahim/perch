# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Stage 1 of Perch on the PERCH partition: initramfs/perchfs.sh (bundle choice, checks, reasons, settings,
mark successful), the PERCH lookup and entry fields of init, the "n" menu item and the answers of
read_choice with a graphical menu stub. Runs under BusyBox ash (skipped when it cannot run here). The PERCH
partition is a plain directory; the squashfs stand-in is a tar archive of the bundle.

Run from the project root:  python3 -m unittest discover -s test -p test_perchfs.py
"""

import hashlib
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUSYBOX = os.path.join(ROOT, "build", "pkgs", "busybox-static", "usr", "bin", "busybox")
BUNDLE = "tools-0.1.0"

# perchfs.sh with the PF_* variables on plain directories: $1 scratch directory, $2 project root
PF_HEADER = (
    'PF_RUN="$1"; PF_MNT="$1/pmnt"; PF_COPIES="$1/bundle.d"; PF_BUNDLE="$1/bundle"\n'
    'PF_LOG="$1/perch.log"; PF_RELEASE="$1/release"; PF_OWN_VERSION=""\n'
    'PF_MOUNT_RO=":"; PF_UMOUNT=pf_umount_rec; PF_MOUNT_SQ=pf_sq; PF_CGPT="$1/fake-cgpt"\n'
    'pf_sq() { [ -f "$1" ] || return 1; tar -xf "$1" -C "$2"; }\n'
    'pf_umount_rec() { echo "$1" >> "$PF_RUN/umounts"; }\n'
    '. "$2/initramfs/perchfs.sh"\n')

# init, sourced for its functions only; $1 scratch directory, $2 project root
INIT_HEADER = ('PERCH_SOURCE_ONLY=1; PERCH_RUN="$1/run"; PERCH_LIB="$2/initramfs"; PERCH_SYSBLK="$1/sys"\n'
               '. "$2/initramfs/init"\n'
               'out() { printf "%s\\n" "$*"; }; outn() { printf "%s" "$*"; }\n')


def busybox_runs():
    try:
        return subprocess.run([BUSYBOX, "true"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def manifest(lines, digest, name=BUNDLE + ".sqfs"):
    return "perch-manifest 1\nversion 0.1.0\n%s  %s\nend\n" % (digest, name) if lines is None else lines


@unittest.skipUnless(busybox_runs(), "BusyBox does not run here")
class PerchFsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, "bin")
        os.mkdir(self.bin)
        for applet in subprocess.run([BUSYBOX, "--list"], capture_output=True, text=True,
                                     check=True).stdout.split():
            os.symlink(BUSYBOX, os.path.join(self.bin, applet))
        self.ash = os.path.join(self.bin, "ash")
        os.makedirs(os.path.join(self.tmp, "run", "e"))
        # a fake cgpt that records its arguments
        self.cgpt_log = os.path.join(self.tmp, "cgpt.log")
        with open(os.path.join(self.tmp, "fake-cgpt"), "w") as f:
            f.write('#!/bin/sh\n'  # find and show answer from CGPT_A, CGPT_B (numbers) and CGPT_S (successful)
                    'case $1 in\n'
                    'find) case "$*" in *PERCH-KERN-A*) echo "$CGPT_A";; *PERCH-KERN-B*) echo "$CGPT_B";; esac;;\n'
                    'show) echo "${CGPT_S:-0}";;\n'
                    '*) echo "$@" >> "%s";;\n'
                    'esac\n' % self.cgpt_log)
        os.chmod(os.path.join(self.tmp, "fake-cgpt"), 0o755)

    def ash_run(self, header, body):
        script = header + body + "\n"
        r = subprocess.run([self.ash, "-c", script, "t", self.tmp, ROOT], capture_output=True,
                           text=True, timeout=300, env={"PATH": self.bin})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def pf(self, body):
        return self.ash_run(PF_HEADER, body)

    def perch(self, current=BUNDLE + "\n", manifest_text=None, sqfs=True, script=True, sha=None,
              settings=None):
        """The PERCH partition (a directory): perch/ with the bundle named by CURRENT, written as given."""
        d = os.path.join(self.tmp, "pmnt", "perch")
        os.makedirs(d, exist_ok=True)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            if script:
                data = b"# perch.sh stand-in\n"
                info = tarfile.TarInfo("perch.sh")
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        data = buf.getvalue()
        if sqfs:
            with open(os.path.join(d, BUNDLE + ".sqfs"), "wb") as f:
                f.write(data)
        digest = sha or hashlib.sha256(data).hexdigest()
        if current is not None:
            open(os.path.join(d, "current"), "w").write(current)
        if manifest_text is None:
            manifest_text = manifest(None, digest)
        if manifest_text is not False:
            open(os.path.join(d, BUNDLE + ".manifest"), "w").write(manifest_text)
        if settings is not None:
            open(os.path.join(d, "settings.txt"), "w").write(settings)

    def load(self, prefix=""):
        """pf_load on the partition; returns (rc, reason, current) and the log's last line."""
        out = self.pf(prefix + 'pf_load /dev/fake; echo "rc=$?"; echo "reason=$PF_REASON"; '
                      'echo "current=$PF_CURRENT"\n')
        got = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        with open(os.path.join(self.tmp, "perch.log")) as f:
            log = f.read()
        return int(got["rc"]), got["reason"], got["current"], log

    def test_loads_the_bundle_named_by_current(self):
        self.perch(settings="timeout=5\n")
        rc, reason, cur, log = self.load()
        self.assertEqual((rc, reason, cur), (0, "", BUNDLE))
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "bundle", "perch.sh")))
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "bundle.d", BUNDLE + ".sqfs")))
        self.assertIn("bundle " + BUNDLE + " mounted", log)
        # the partition was mounted once and unmounted: nothing of it stays
        with open(os.path.join(self.tmp, "umounts")) as f:
            self.assertEqual(f.read().split(), [os.path.join(self.tmp, "pmnt")])

    def test_own_version_manifest_comes_first(self):
        # current names an older bundle; this initramfs's version has its own manifest
        other = "tools-0.0.1"
        self.perch(current=other + "\n")  # bundle 0.1.0 files, current names 0.0.1 (missing)
        with open(os.path.join(self.tmp, "release"), "w") as f:
            f.write("0.1.0 (Perch)\n")
        rc, reason, cur, _ = self.load()
        self.assertEqual((rc, cur), (0, BUNDLE))
        # without its own manifest, the one named by current is used (and it is missing here)
        os.remove(os.path.join(self.tmp, "release"))
        rc, reason, cur, _ = self.load()
        self.assertEqual((rc, reason), (1, "manifest missing: " + other + ".manifest"))

    def test_the_bundle_of_this_build_comes_before_another_build_of_the_version(self):
        # current names the bundle of an older build; this initramfs has the name of its own
        other = BUNDLE + ".b11111111"
        self.perch(current=other + "\n")
        with open(os.path.join(self.tmp, "release"), "w") as f:
            f.write("0.1.0 (Perch, build 22222222)\n")
        with open(os.path.join(self.tmp, "own"), "w") as f:
            f.write(BUNDLE + "\n")
        rc, _reason, cur, _ = self.load('PF_BUNDLE_FILE="$1/own"\n')
        self.assertEqual((rc, cur), (0, BUNDLE))
        # its own is not on the partition: the one named by current is used (and is missing here)
        with open(os.path.join(self.tmp, "own"), "w") as f:
            f.write(BUNDLE + ".b22222222\n")
        rc, reason, _cur, _ = self.load('PF_BUNDLE_FILE="$1/own"\n')
        self.assertEqual((rc, reason), (1, "manifest missing: " + other + ".manifest"))

    def test_reasons(self):
        digest_bad = "0" * 64
        cases = [
            ("no bundle named in perch/current", dict(current=None)),
            ("no bundle named in perch/current", dict(current="\n")),
            ("no bundle named in perch/current", dict(current="../x\n")),
            ("manifest missing: " + BUNDLE + ".manifest", dict(manifest_text=False)),
            ("manifest invalid or truncated: " + BUNDLE + ".manifest",
             dict(manifest_text="perch-manifest 2\nversion 0.1.0\nend\n")),
            ("manifest invalid or truncated: " + BUNDLE + ".manifest",
             dict(manifest_text="perch-manifest 1\nversion 0.1.0\n%s  %s.sqfs\n" % ("a" * 64, BUNDLE))),
            ("manifest invalid or truncated: " + BUNDLE + ".manifest",
             dict(manifest_text="perch-manifest 1\nversion 0.1.0\nend\n")),
            ("manifest invalid or truncated: " + BUNDLE + ".manifest",
             dict(manifest_text="perch-manifest 1\nversion 0.1.0\n%s  .hidden\nend\n" % ("a" * 64))),
            ("manifest invalid or truncated: " + BUNDLE + ".manifest",
             dict(manifest_text="perch-manifest 1\nversion 0.1.0\n%s  ../x.sqfs\nend\n" % ("a" * 64))),
            ("manifest does not list " + BUNDLE + ".sqfs",
             dict(manifest_text="perch-manifest 1\nversion 0.1.0\n%s  other.sqfs\nend\n" % ("a" * 64))),
            ("file missing: " + BUNDLE + ".sqfs", dict(sqfs=False)),
            ("checksum mismatch: " + BUNDLE + ".sqfs", dict(sha=digest_bad)),
            ("bundle has no perch.sh", dict(script=False)),
        ]
        for reason, over in cases:
            with self.subTest(reason=reason, over=over):
                shutil.rmtree(os.path.join(self.tmp, "pmnt"), ignore_errors=True)
                shutil.rmtree(os.path.join(self.tmp, "bundle"), ignore_errors=True)
                self.perch(**over)
                rc, got, _, log = self.load()
                self.assertEqual((rc, got), (1, reason))
                self.assertIn("Perch bundle not used: " + reason, log)

    def test_mount_failures(self):
        self.perch()
        rc, reason, _, _ = self.load(prefix="PF_MOUNT_RO=false\n")
        self.assertEqual((rc, reason), (1, "cannot mount PERCH"))
        rc, reason, _, _ = self.load(prefix="PF_MOUNT_SQ=false\n")
        self.assertEqual((rc, reason), (1, "squashfs mount failed"))

    def test_settings_keep_valid_lines_only(self):
        self.perch(settings="# a comment\ntimeout=5\ndefault = 2\nbogus=1\ntimeout=x\ndefault=\n")
        self.load()
        with open(os.path.join(self.tmp, "settings")) as f:
            self.assertEqual(f.read(), "timeout=5\ndefault=2\n")

    def test_mark_successful_only_when_it_is_not_yet(self):
        out = self.pf('pf_mark_successful sda 4 "priority 2, tries 1, successful 0"\n'
                      'pf_mark_successful sda 4 "priority 1, tries 0, successful 1"\n'
                      'echo done\n')
        self.assertEqual(out.split(), ["done"])
        with open(self.cgpt_log) as f:
            self.assertEqual(f.read().splitlines(), ["add -i 4 -P 2 -T 0 -S 1 /dev/sda"])

    def test_mark_successful_restores_the_priority_the_firmware_cleared(self):
        # after the last try the firmware leaves priority 0: never copy it back
        for attrs in ("priority 0, tries 0, successful 0", "priority 0, tries 0, successful 1"):
            if os.path.exists(self.cgpt_log):
                os.unlink(self.cgpt_log)
            self.pf('export CGPT_A=1 CGPT_B=2 CGPT_S=1\npf_mark_successful sda 2 "%s"\n' % attrs)
            with open(self.cgpt_log) as f:
                self.assertEqual(f.read().splitlines(),
                                 ["add -i 2 -P 2 -T 0 -S 1 /dev/sda", "add -i 1 -P 1 /dev/sda"], attrs)

    def test_mark_successful_leaves_a_failed_slot_off(self):
        self.pf('export CGPT_A=1 CGPT_B=2 CGPT_S=0\npf_mark_successful sda 1 "priority 0, tries 0, successful 0"\n')
        with open(self.cgpt_log) as f:
            self.assertEqual(f.read().splitlines(), ["add -i 1 -P 2 -T 0 -S 1 /dev/sda"])

    def test_a_kept_perch_goes_above_the_other_bootable_kernels(self):
        sysdir = os.path.join(self.tmp, "sys", "sda")
        for n in range(1, 5):
            os.makedirs(os.path.join(sysdir, "sda%d" % n))
            with open(os.path.join(sysdir, "sda%d" % n, "partition"), "w") as f:
                f.write("%d\n" % n)
        # partition: type priority tries successful; 2 is ours, 3 cannot be started, 4 is not a kernel
        table = {1: ("FE3A2A5D-4F32-41A7-B725-ACCC3285A309", 10, 0, 1), 2: ("x", 0, 0, 0),
                 3: ("FE3A2A5D-4F32-41A7-B725-ACCC3285A309", 12, 0, 0), 4: ("DATA", 14, 0, 1)}
        cases = "".join('"%d -t") echo %s;; "%d -P") echo %d;; "%d -T") echo %d;; "%d -S") echo %d;;'
                        % (n, v[0], n, v[1], n, v[2], n, v[3]) for n, v in table.items())
        body = ('cgpt() { case "$3 $4" in %s esac; }\n'
                'OWN_DISK=sda; OWN_NUM=2; keep_priority\n' % cases)
        self.assertEqual(self.ash_run(INIT_HEADER, body).strip(), "11")

    def test_only_the_logs_of_the_last_starts_are_kept(self):
        logs = os.path.join(self.tmp, "state", "perch", "logs")
        os.makedirs(logs)
        for n in (1, 70, 71, 99, 100):
            for ext in ("log", "dmesg", "diag"):
                open(os.path.join(logs, "boot-%04d.%s" % (n, ext)), "w").close()
        open(os.path.join(logs, "note"), "w").close()
        self.ash_run(INIT_HEADER, 'STATE_DIR="$1/state"; BOOTNO=100; prune_logs\n')
        self.assertEqual(sorted({f.split(".")[0] for f in os.listdir(logs)}),
                         ["boot-0071", "boot-0099", "boot-0100", "note"])

    def test_perch_partition_is_found_by_its_gpt_name(self):
        sysdir = os.path.join(self.tmp, "sys")
        for part, name in [("sda1", "PERCH-KERN-A"), ("sda2", "PERCH-KERN-B"), ("sda3", "PERCH"),
                           ("sda4", "PERCH-ISO")]:
            os.makedirs(os.path.join(sysdir, "sda", part))
            with open(os.path.join(sysdir, "sda", part, "uevent"), "w") as f:
                f.write("PARTNAME=%s\n" % name)
            # like /sys/class/block: the partition also at the top level
            os.symlink(os.path.join(sysdir, "sda", part), os.path.join(sysdir, part))
        out = self.ash_run(INIT_HEADER, 'OWN_DISK=sda; state_dev_find; echo "state=$STATE_DEV"\n'
                           'echo "name=$(partname sda4)"\n')
        self.assertEqual(out.split(), ["state=sda3", "name=PERCH-ISO"])

    def test_missing_perch_beside_a_perch_kernel_is_damage_not_installed_mode(self):
        sysdir = os.path.join(self.tmp, "sys")
        for part, name in [("sda1", "PERCH-KERN"), ("sdb1", "KERN-B")]:
            os.makedirs(os.path.join(sysdir, part))
            with open(os.path.join(sysdir, part, "uevent"), "w") as f:
                f.write("PARTNAME=%s\n" % name)
        out = self.ash_run(INIT_HEADER, 'find_installed() { echo "installed mode for $OWN_PART"; }\n'
                           'find_own_disk() { :; }; OWN_KPART=x\n'
                           'OWN_DISK=sda; OWN_PART=sda1; find_state\n'
                           'OWN_DISK=sdb; OWN_PART=sdb1; find_state\n')
        self.assertEqual(out.splitlines(), ["installed mode for sdb1"])

    def test_entries_record_gpt_name(self):
        mount = os.path.join(self.tmp, "m")
        os.makedirs(os.path.join(mount, "boot"))
        open(os.path.join(mount, "boot", "a"), "w").close()
        cfg = os.path.join(mount, "grub.cfg")
        with open(cfg, "w") as f:
            f.write("menuentry 'Top' {\n\tlinux /boot/a ro\n}\n")
        os.makedirs(os.path.join(self.tmp, "sys", "sda1"))
        with open(os.path.join(self.tmp, "sys", "sda1", "uevent"), "w") as f:
            f.write("PARTNAME=DEBIAN-ISO\n")
        out = self.ash_run(INIT_HEADER, 'NMENU=0; : > "$RUN/menus"\n'
                           'scan_grub sda1 "%s" "%s" "sda1, grub"\n'
                           '. "$RUN/e/1"; echo "gpt=$GPTNAME"; echo "title=$TITLE"\n' % (mount, cfg))
        self.assertEqual(out.splitlines(), ["gpt=DEBIAN-ISO", "title=Top  [sda1, grub]"])

    def test_menu_offers_install_and_shows_the_fallback(self):
        out = self.ash_run(INIT_HEADER,
                           'INSTALLED=0; NENT=0; SELF_N=""; NMENU=0; VIEW=0; : > "$RUN/menus"; : > "$RUN/disks"\n'
                           'PERCH_FALLBACK="no PERCH partition"\n'
                           'install_offer() { echo "install"; }\n'
                           'offer_set  # once per scan, in menu.sh\n'
                           'menu\n')
        self.assertIn("  PERCH PARTITION MISSING OR DAMAGED: no PERCH partition. This is the built-in text menu.",
                      out)
        self.assertIn("  n) Install Perch to this Chromebook", out)

    def test_graphical_answer_on_the_choice_fifo(self):
        # a stub for gui_start: after a moment it answers "gui 3" on the FIFO, as perch-gui's wrapper does
        out = self.ash_run(INIT_HEADER,
                           'TTYS=""; GUI_WANT=1\n'
                           'gui_start() { ( sleep 0.2; echo "gui 3" > $RUN/choice ) & }\n'
                           'read_choice ""\n'
                           'echo "$CHOICE_TTY $CHOICE"; echo "want=[$GUI_WANT] up=[$GUI_UP]"\n')
        self.assertEqual(out.splitlines(), ["gui 3", "want=[] up=[1]"])


if __name__ == "__main__":
    unittest.main()
