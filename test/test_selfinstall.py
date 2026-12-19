# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""initramfs/selfinstall.sh under BusyBox ash: eligibility over a fake sysfs tree, the install flow,
the cancel paths, refusals, detection of an installed Perch and the try-once update. The flows run
against image files (cgpt works on image files); the partition that is mounted in the device is a
tar archive in the test, written back on unmount.

Run from the project root:  python3 -m unittest discover -s test -p test_selfinstall.py
"""

import hashlib
import io
import os
import random
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import uuid
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUSYBOX = os.path.join(ROOT, "build", "pkgs", "busybox-static", "usr", "bin", "busybox")
CGPT = shutil.which("cgpt")
sys.path.insert(0, ROOT)

from perch import fakefw  # noqa: E402
from perch.image import cros_attrs, read_gpt, write_gpt_image  # noqa: E402
from test_v0test import fake_kpart  # noqa: E402

KERNEL = "FE3A2A5D-4F32-41A7-B725-ACCC3285A309"
DATA = "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"
SECT = 512
SWAP = "0657FD6D-A4AB-43C4-84E5-0933C84B4F4F"
SWAP_T = 2097152                # PERCH-SWAP: 1 GiB in sectors
SRC_SECTORS = 131072            # 64 MiB: the USB stick
TGT_SECTORS = 4300000           # 2.05 GiB: the layout (with the 1 GiB swap partition) plus the 1 GiB spare
K = 8192                        # kernel partition size, sectors (4 MiB)
P = 32768                       # PERCH partition size (16 MiB)
I = 2048                        # ISO partition size (1 MiB)
# where the target's layout lands (see selfinstall.sh): A 2048, B 10240, PERCH 18432, then the swap (or, on a
# disk of an older Perch, the ISO) at 51200
ISO_T = 51200
SRC_ISO_START = 43008           # the stick's first ISO partition (after its PERCH partition)


def busybox_runs():
    try:
        return subprocess.run([BUSYBOX, "true"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def region(path, start, count):
    with open(path, "rb") as f:
        f.seek(start * SECT)
        return f.read(count * SECT)


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def text(path):
    with open(path) as f:
        return f.read()


def parts(path):
    return {p["name"]: p for p in read_gpt(path)["parts"]}


def table(path):
    """Every partition entry of the disk: (number, name, type, start, size), in number order."""
    return [(p["num"], p["name"], p["type"], p["start"], p["size"])
            for p in sorted(read_gpt(path)["parts"], key=lambda p: p["num"])]


def flags(attrs):
    return ((attrs >> 48) & 0xF, (attrs >> 52) & 0xF, (attrs >> 56) & 1)


def bundle_name(version, build=None):
    return "tools-%s" % version + (".b%s" % build if build else "")


def manifest(version, sqfs, build=None):
    return ("perch-manifest 1\nversion %s\n%s  %s.sqfs\nend\n"
            % (version, hashlib.sha256(sqfs).hexdigest(), bundle_name(version, build))).encode()


def bundle(version, logs=True, extra=(), build=None):
    """The files of a PERCH partition with one bundle (and, with LOGS, a log area), as {path: bytes}.
    BUILD: the bundle is named after that build of the version."""
    sq = b"SQFS-" + (version + (build or "")).encode() * 50
    name = bundle_name(version, build)
    files = {
        "perch/current": (name + "\n").encode(),
        "perch/%s.sqfs" % name: sq,
        "perch/%s.manifest" % name: manifest(version, sq, build),
        "perch/settings.txt": b"timeout=5\n",
    }
    if logs:
        files["perch/logs/boot-0001.log"] = b"boot log\n"
        files["perch/bootcount"] = b"3\n"
        files["perch/last.log"] = b"last\n"
    for v in extra:
        s = b"OLD-" + v.encode() * 40
        files["perch/tools-%s.sqfs" % v] = s
        files["perch/tools-%s.manifest" % v] = manifest(v, s)
    return files


def tar_bytes(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for d in ("perch", "perch/logs"):
            ti = tarfile.TarInfo(d)
            ti.type = tarfile.DIRTYPE
            ti.mode = 0o755
            t.addfile(ti)
        for name, data in sorted(files.items()):
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def untar(data, dest):
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        t.extractall(dest)
    return dest


MOCK = r'''
SI_K_MIN=0; SI_P_MIN=0  # the test disks have tiny partitions
si_mount_part() { # DISK NUMBER DIR ro|rw: test stand-in: the partition is a tar archive
	_mm_n=$(si_node "$1")
	_mm_s=$($SI_CGPT show -i "$2" -b "$_mm_n" 2>/dev/null)
	_mm_c=$($SI_CGPT show -i "$2" -s "$_mm_n" 2>/dev/null)
	dd if="$_mm_n" bs=512 skip="$_mm_s" count="$_mm_c" 2>/dev/null | tar -x -C "$3" || return 1
	printf '%s %s %s %s\n' "$_mm_n" "$_mm_s" "$_mm_c" "$4" > "$3.mock"
}
si_umount() { # DIR: test stand-in: a read-write mount is written back into its partition
	[ -f "$1.mock" ] || return 0
	read -r _mu_n _mu_s _mu_c _mu_m < "$1.mock"
	rm -f "$1.mock"
	if [ "$_mu_m" = rw ]; then
		tar -c -C "$1" . > "$1.tar" || return 1
		[ "$(wc -c < "$1.tar")" -le $((_mu_c * 512)) ] || return 1
		dd if="$1.tar" of="$_mu_n" bs=512 seek="$_mu_s" conv=notrunc 2>/dev/null
		rm -f "$1.tar"
	fi
	return 0
}
'''

# the disk is an image file here, so its partition 4 has no device file: the stand-in makes the swap space in a file of
# the partition's size (with the real mkswap, the same arguments) and writes that into the image
MOCK_SWAP = r'''
si_swap_dev() { # DISK NUMBER: a file with the first 2 MiB of the partition (the real si_mkswap works on it)
	_ms_s=$($SI_CGPT show -i "$2" -b "$(si_node "$1")" 2>/dev/null)
	dd if="$(si_node "$1")" of="$RUN/swap.img" bs=512 skip="$_ms_s" count=4096 2>/dev/null
	echo "$RUN/swap.img"
}
si_swap_done() { # DISK NUMBER NODE: write the file back into the partition
	_ms_s=$($SI_CGPT show -i "$2" -b "$(si_node "$1")" 2>/dev/null)
	dd if="$3" of="$(si_node "$1")" bs=512 seek="$_ms_s" count=4096 conv=notrunc 2>/dev/null
	rm -f "$3"
}
'''

NO_REREAD = ("si_reread() { :; }\nsi_wait_parts() { return 0; }\nsi_drop_caches() { :; }\n"
             "si_reboot() { echo REBOOT; }\n")


@unittest.skipUnless(busybox_runs() and CGPT, "BusyBox does not run here or cgpt is not installed")
class SelfInstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, "bin")
        os.mkdir(self.bin)
        for applet in subprocess.run([BUSYBOX, "--list"], capture_output=True, text=True,
                                     check=True).stdout.split():
            os.symlink(BUSYBOX, os.path.join(self.bin, applet))
        os.symlink(CGPT, os.path.join(self.bin, "cgpt"))
        self.dev = os.path.join(self.tmp, "dev")
        self.sysroot = os.path.join(self.tmp, "sys")
        self.run_dir = os.path.join(self.tmp, "run")
        os.makedirs(self.dev)
        os.makedirs(os.path.join(self.sysroot, "class", "block"))
        os.makedirs(self.run_dir)
        self.mounts = os.path.join(self.tmp, "mounts")
        open(self.mounts, "w").close()
        self.rng = random.Random(7)
        self.src = os.path.join(self.dev, "sda")
        self.tgt = os.path.join(self.dev, "mmcblk0")
        self.src_kpart = None

    # ---------------------------------------------------------------- fixtures
    def rand(self, n, name):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(self.rng.randbytes(n))
        return path

    def write_tar(self, files, name):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(tar_bytes(files))
        return path

    def build_src(self, version="0.1.0", kern_data=None, isos=("DEBIAN-ISO",), build=None):
        """The USB stick: kernel (priority 15, successful 1), PERCH (bundle of VERSION), then the ISO partitions
        ISOS, one after another from SRC_ISO_START. self.src_iso_start maps each name to its start."""
        kern = self.rand(K * SECT, "kern.bin")
        if kern_data is not None:
            with open(kern, "wb") as f:
                f.write(kern_data)
        perch = self.write_tar(bundle(version, build=build), "perch.tar")
        g = [str(uuid.uuid4()) for _ in range(2)]
        dicts = [
            dict(name="PERCH-KERN", type=KERNEL, guid=g[0], start=2048, size=K,
                 attrs=cros_attrs(15, 0, 1), data=kern),
            dict(name="PERCH", type=DATA, guid=g[1], start=10240, size=P, data=perch),
        ]
        self.src_iso_start = {}
        start = SRC_ISO_START
        for name in isos:
            dicts.append(dict(name=name, type=DATA, guid=str(uuid.uuid4()), start=start, size=I,
                              data=self.rand(I * SECT, "iso-%s.bin" % name)))
            self.src_iso_start[name] = start
            start += I
        write_gpt_image(self.src, dicts, SRC_SECTORS * SECT)
        self.src_kpart = g[0].lower()
        return kern, perch

    def build_fresh_target(self, sectors=TGT_SECTORS):
        """An internal disk with an older ChromeOS-like partition table and leftovers of it."""
        old = self.rand(1 << 20, "old.bin")
        write_gpt_image(self.tgt, [
            dict(name="KERN-A", type=KERNEL, guid=str(uuid.uuid4()), start=2048, size=2048, data=old),
            dict(name="ROOT-A", type=DATA, guid=str(uuid.uuid4()), start=4096, size=4096),
        ], sectors * SECT)
        with open(self.tgt, "r+b") as f:
            f.seek(100 * SECT)
            f.write(b"\x55" * SECT)                                  # old leftovers near the start
            f.seek((sectors - 4096) * SECT)
            f.write(b"\x66" * (4056 * SECT))                         # and at the end

    def build_installed_target(self, version, slot_a=(2, 0, 1), slot_b=(0, 0, 0), a_data=None, build=None,
                               isos=("DEBIAN-ISO",)):
        """An internal disk with Perch of VERSION installed (kernel A active, B empty), and the ISO partitions
        ISOS (names) from ISO_T on."""
        kern_a = self.rand(K * SECT, "a.bin")
        if a_data is not None:
            with open(kern_a, "wb") as f:
                f.write(a_data)
        perch = self.write_tar(bundle(version, extra=("0.0.0",) if version == "0.0.1" else (), build=build), "pt.tar")
        dicts = [
            dict(name="PERCH-KERN-A", type=KERNEL, guid=str(uuid.uuid4()), start=2048, size=K,
                 attrs=cros_attrs(*slot_a), data=kern_a),
            dict(name="PERCH-KERN-B", type=KERNEL, guid=str(uuid.uuid4()), start=10240, size=K,
                 attrs=cros_attrs(*slot_b)),
            dict(name="PERCH", type=DATA, guid=str(uuid.uuid4()), start=18432, size=P, data=perch),
        ]
        for i, name in enumerate(isos):
            dicts.append(dict(name=name, type=DATA, guid=str(uuid.uuid4()), start=ISO_T + i * I, size=I,
                              data=self.rand(I * SECT, "iso_t%d.bin" % i)))
        write_gpt_image(self.tgt, dicts, TGT_SECTORS * SECT)

    def make_sysfs(self, disks):
        """Fake sysfs: each disk is a directory under devices/, linked from class/block/."""
        for d in disks:
            path = os.path.join(self.sysroot, "devices", d["rel"], "block", d["name"])
            os.makedirs(path, exist_ok=True)
            with open(os.path.join(path, "size"), "w") as f:
                f.write("%d\n" % d.get("size", 0))
            with open(os.path.join(path, "removable"), "w") as f:
                f.write("%d\n" % d.get("removable", 0))
            if d.get("partition"):
                with open(os.path.join(path, "partition"), "w") as f:
                    f.write("1\n")
            if d.get("dtype") is not None:
                os.makedirs(os.path.join(path, "device"), exist_ok=True)
                with open(os.path.join(path, "device", "type"), "w") as f:
                    f.write(d["dtype"] + "\n")
            if d.get("holders"):
                os.makedirs(os.path.join(path, "holders", "dm-0"), exist_ok=True)
            else:
                os.makedirs(os.path.join(path, "holders"), exist_ok=True)
            link = os.path.join(self.sysroot, "class", "block", d["name"])
            if not os.path.lexists(link):
                os.symlink(path, link)

    def sysfs_default(self, tgt_size=TGT_SECTORS):
        self.make_sysfs([
            dict(name="sda", rel="usb1/1-1", size=SRC_SECTORS, removable=1),
            dict(name="mmcblk0", rel="platform/mmc/mmc0", size=tgt_size, dtype="MMC"),
        ])

    def run_ash(self, body, stdin="", own="sda", version="0.1.0 (test board, kukui)", extra="",
                mounts="", kpart=None):
        """Sources init and selfinstall.sh, sets the fake world, runs BODY in one BusyBox ash."""
        script = ('PERCH_SOURCE_ONLY=1; PERCH_RUN="$1"; PERCH_LIB="$2/initramfs"\n'
                  '. "$2/initramfs/init"\n'
                  'out() { printf "%s\\n" "$*"; }; outn() { printf "%s" "$*"; }\n'
                  'read_choice() { CHOICE_TTY=console; CHOICE=""; read -r CHOICE || CHOICE=""; }\n'
                  'SI_SYS="$3"; SI_DEV="$4"; SI_MOUNTS="$5"; SI_CGPT=cgpt\n'
                  'OWN_DISK="$6"; OWN_KPART="$7"; VERSION="$8"; LATE_SAVE=""\n'
                  '. "$2/initramfs/selfinstall.sh"\n'
                  # the menu reads /dev/NAME with blkid: never the labels of the host's own disks
                  'iso_volume() { :; }\n'
                  + NO_REREAD + MOCK + MOCK_SWAP + extra + "\n" + body + "\n")
        mounts_file = os.path.join(self.tmp, "mounts-file")
        with open(mounts_file, "w") as f:
            f.write(mounts)
        r = subprocess.run([os.path.join(self.bin, "ash"), "-c", script, "m", self.run_dir, ROOT,
                            os.path.join(self.sysroot, "class", "block"), self.dev, mounts_file,
                            own, kpart if kpart is not None else (self.src_kpart or ""), version],
                           input=stdin, capture_output=True, text=True, timeout=900,
                           env={"PATH": self.bin})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    # ---------------------------------------------------------------- eligibility
    def test_eligibility_over_fake_sysfs(self):
        self.build_src()
        self.make_sysfs([
            dict(name="sda", rel="usb1/1-1", size=SRC_SECTORS, removable=1),
            dict(name="sdb", rel="pci0000:00/ahci/ata1", size=TGT_SECTORS),
            dict(name="sdc", rel="pci0000:00/ahci/ata2", size=TGT_SECTORS, removable=1),
            dict(name="sdd", rel="usb2/2-1", size=TGT_SECTORS),
            dict(name="sde", rel="pci0000:00/ahci/ata3", size=1048576),
            dict(name="sdf", rel="pci0000:00/ahci/ata5", size=TGT_SECTORS, holders=True),
            dict(name="sdb1", rel="pci0000:00/ahci/ata1", size=1024, partition=True),
            dict(name="mmcblk0", rel="platform/mmc/mmc0", size=TGT_SECTORS, dtype="MMC"),
            dict(name="mmcblk1", rel="platform/mmc/mmc1", size=TGT_SECTORS, dtype="SD"),
            dict(name="mmcblk2", rel="platform/mmc/mmc2", size=TGT_SECTORS),
            dict(name="mmcblk0boot0", rel="platform/mmc/mmc0", size=8192),
            dict(name="mmcblk0rpmb", rel="platform/mmc/mmc0", size=8192),
            dict(name="nvme0n1", rel="pci0000:00/nvme", size=TGT_SECTORS),
            dict(name="vda", rel="virtio2/block", size=TGT_SECTORS),
            dict(name="loop0", rel="virtual/loop0", size=2048),
            dict(name="ram0", rel="virtual/ram0", size=2048),
            dict(name="zram0", rel="virtual/zram0", size=2048),
            dict(name="dm-0", rel="virtual/dm0", size=TGT_SECTORS),
        ])
        out = self.run_ash("install_targets\n"
                           "for d in sda sdb sdc sdd sde sdf sdb1 mmcblk1 mmcblk2 mmcblk0boot0 "
                           "mmcblk0rpmb loop0 dm-0; do echo \"R $d: $(si_reason $d)\"; done\n")
        lines = out.splitlines()
        targets = [x for x in lines if not x.startswith("R ")]
        self.assertEqual(targets, ["mmcblk0", "nvme0n1", "sdb", "vda"])
        reason = {x.split(":")[0][2:]: x.split(": ", 1)[1] for x in lines if x.startswith("R ")}
        self.assertIn("removable", reason["sdc"])
        self.assertIn("on USB", reason["sdd"])
        self.assertIn("too small: 512 MiB; Perch needs", reason["sde"])
        self.assertIn("in use", reason["sdf"])
        self.assertEqual(reason["sdb1"], "a partition")
        self.assertIn("not eMMC", reason["mmcblk1"])
        self.assertIn("not eMMC", reason["mmcblk2"])
        self.assertEqual(reason["mmcblk0boot0"], "not a disk")
        self.assertEqual(reason["mmcblk0rpmb"], "not a disk")
        self.assertEqual(reason["loop0"], "not a disk")
        self.assertEqual(reason["dm-0"], "not a disk")
        self.assertIn("removable", reason["sda"])  # Perch's own disk is never offered

    def test_vercmp_and_manifest(self):
        out = self.run_ash("echo V=$(si_vercmp 0.10.0 0.9.9),$(si_vercmp 0.1.0 0.1.0),"
                           "$(si_vercmp 0.0.1 0.1.0),$(si_vercmp x 0.1),$(si_vercmp 1.2 1.2.0)\n"
                           "printf 'perch-manifest 1\\nversion 0.1.0\\n%s  tools-0.1.0.sqfs\\nend\\n' "
                           "$(printf a | sha256sum | cut -c1-64) > $RUN/m.good\n"
                           "printf 'perch-manifest 1\\nversion 0.1.0\\n' > $RUN/m.bad\n"
                           "echo GOOD=$(si_manifest_version $RUN/m.good) BAD=$(si_manifest_version $RUN/m.bad)\n")
        self.assertIn("V=1,0,0,2,0", out)
        self.assertIn("GOOD=0.1.0 BAD=", out)

    # ---------------------------------------------------------------- the install flow
    def test_full_install_on_image_files(self):
        self.sysfs_default()
        kern, perch = self.build_src()
        self.build_fresh_target()
        src_before = sha(self.src)
        out = self.run_ash("install_perch; echo RC=$?\n", stdin="ERASE\nyes\n\n")
        self.assertIn("Perch is installed. Remove the USB stick, then press Enter to restart.", out)
        self.assertIn("REBOOT", out)
        self.assertIn("RC=0", out)
        self.assertEqual(sha(self.src), src_before, "the USB stick must not change")

        p = parts(self.tgt)
        self.assertEqual(sorted(p), ["PERCH", "PERCH-KERN-A", "PERCH-KERN-B", "PERCH-SWAP"])
        self.assertEqual((p["PERCH-KERN-A"]["num"], p["PERCH-KERN-A"]["type"]), (1, KERNEL))
        self.assertEqual((p["PERCH-KERN-B"]["num"], p["PERCH-KERN-B"]["type"]), (2, KERNEL))
        self.assertEqual((p["PERCH"]["num"], p["PERCH"]["type"]), (3, DATA))
        self.assertEqual((p["PERCH-SWAP"]["num"], p["PERCH-SWAP"]["type"]), (4, SWAP))
        sp = parts(self.src)
        for name, src_name in (("PERCH-KERN-A", "PERCH-KERN"), ("PERCH-KERN-B", "PERCH-KERN"),
                               ("PERCH", "PERCH")):
            self.assertEqual(p[name]["size"], sp[src_name]["size"], name)
        self.assertEqual((p["PERCH-KERN-A"]["start"], p["PERCH-KERN-B"]["start"]), (2048, 10240))
        self.assertEqual((p["PERCH"]["start"], p["PERCH-SWAP"]["start"]), (18432, ISO_T))

        # both kernel slots hold the running kernel and are successful, A in front of B
        self.assertEqual(flags(p["PERCH-KERN-A"]["attrs"]), (2, 0, 1))
        self.assertEqual(flags(p["PERCH-KERN-B"]["attrs"]), (1, 0, 1))

        # copied bytes identical (kernel; PERCH is edited after the check, see below)
        self.assertEqual(region(self.tgt, 2048, K), region(self.src, 2048, K))
        self.assertEqual(region(self.tgt, 10240, K), region(self.src, 2048, K))

        # PERCH: logs, bootcount and last.* gone; install.txt written; bundle kept
        tdir = untar(region(self.tgt, 18432, P), os.path.join(self.tmp, "t_perch"))
        self.assertEqual(os.listdir(os.path.join(tdir, "perch", "logs")), [])
        self.assertFalse(os.path.exists(os.path.join(tdir, "perch", "bootcount")))
        self.assertFalse(os.path.exists(os.path.join(tdir, "perch", "last.log")))
        self.assertIn("from sda", text(os.path.join(tdir, "perch", "install.txt")))
        self.assertEqual(text(os.path.join(tdir, "perch", "current")), "tools-0.1.0\n")
        self.assertEqual(read_bytes(os.path.join(tdir, "perch", "tools-0.1.0.sqfs")),
                         bundle("0.1.0")["perch/tools-0.1.0.sqfs"])

        # old leftovers: the start and the end of the disk are zero outside the new tables
        self.assertEqual(region(self.tgt, 100, 1), b"\0" * SECT)
        self.assertEqual(region(self.tgt, TGT_SECTORS - 2048, 2048 - 34), b"\0" * ((2048 - 34) * SECT))

    def test_cancel_paths_write_nothing(self):
        # init's read_choice reads with busybox read, which strips blanks at the ends of a line,
        # so "ERASE " counts as ERASE; every other wrong answer must cancel
        self.sysfs_default()
        self.build_src()
        for text in ("", "erase\nyes\n", "ERASE\nno\n", "ERASE\nYes\n", "yes\n",
                     "ERASE\n", "ERASE\n\n"):
            with self.subTest(input=text):
                self.build_fresh_target()
                before = sha(self.tgt)
                out = self.run_ash("install_perch; echo RC=$?\n", stdin=text)
                self.assertIn("Nothing changed.", out)
                self.assertIn("RC=1", out)
                self.assertNotIn("REBOOT", out)
                self.assertEqual(sha(self.tgt), before, "the target was written")

    def test_verification_failure_sets_no_flags(self):
        self.sysfs_default()
        self.build_src()
        self.build_fresh_target()
        corrupt = ('si_drop_caches() { printf X | dd of="$(si_node mmcblk0)" bs=1 '
                   'seek=$((2048 * 512 + 5000)) conv=notrunc 2>/dev/null; }\n')
        out = self.run_ash("install_perch; echo RC=$?\n", stdin="ERASE\nyes\n", extra=corrupt)
        self.assertIn("FAILED: a copy does not match its source", out)
        self.assertIn("RC=1", out)
        self.assertNotIn("REBOOT", out)
        p = parts(self.tgt)
        self.assertEqual(flags(p["PERCH-KERN-A"]["attrs"]), (0, 0, 0))
        self.assertEqual(flags(p["PERCH-KERN-B"]["attrs"]), (0, 0, 0))

    def test_too_small_target_refused_untouched(self):
        self.sysfs_default(tgt_size=1048576)
        self.build_src()
        self.build_fresh_target()
        before = sha(self.tgt)
        out = self.run_ash("install_perch; echo RC=$?\n", stdin="ERASE\nyes\n")
        self.assertRegex(out, r"too small: 512 MiB; Perch needs 2074 MiB \(1050 MiB")
        self.assertIn("No internal disk can take Perch", out)
        self.assertNotIn("Type ERASE", out)
        self.assertIn("RC=1", out)
        self.assertEqual(sha(self.tgt), before)

    def test_mounted_target_refused_untouched(self):
        self.sysfs_default()
        self.build_src()
        self.build_fresh_target()
        before = sha(self.tgt)
        out = self.run_ash("install_perch; echo RC=$?\n", stdin="ERASE\nyes\n",
                           mounts="%s/mmcblk0p3 /mnt/mmcblk0p3 vfat ro 0 0\n" % self.dev,
                           extra="si_umount() { return 1; }\n")
        self.assertIn("stays mounted", out)
        self.assertIn("RC=1", out)
        self.assertEqual(sha(self.tgt), before)

    # ---------------------------------------------------------------- detection and offers
    def test_install_offer_states(self):
        self.sysfs_default()
        self.build_src("0.1.0")
        self.build_fresh_target()
        cases = [
            ("not installed", None, "0.1.0 (kukui)", "sda", "install"),
            ("older installed", "0.0.1", "0.1.0 (kukui)", "sda", "update 0.0.1 0.1.0 mmcblk0"),
            ("same installed", "0.1.0", "0.1.0 (kukui)", "sda", "reinstall"),
            ("newer installed", "0.2.0", "0.1.0 (kukui)", "sda", "reinstall"),
            ("running from internal disk", "0.0.1", "0.1.0 (kukui)", "mmcblk0", ""),
        ]
        for label, installed, version, own, want in cases:
            with self.subTest(state=label):
                if installed:
                    self.build_installed_target(installed)
                else:
                    self.build_fresh_target()
                before = sha(self.tgt)
                out = self.run_ash("echo OFFER=$(install_offer)\n"
                                   "perch_installed && echo PI=$PI_DISK/$PI_VERSION/$PI_SLOT\ntrue\n",
                                   own=own, version=version)
                self.assertEqual([x for x in out.splitlines() if x.startswith("OFFER=")],
                                 ["OFFER=" + want])
                if installed and own == "sda":
                    self.assertIn("PI=mmcblk0/%s/A" % installed, out)
                self.assertEqual(sha(self.tgt), before, "detection must not write")

    # ---------------------------------------------------------------- the update
    def test_update_keeps_old_slot_and_logs(self):
        self.sysfs_default()
        kern, perch = self.build_src("0.1.0")
        self.build_installed_target("0.0.1")
        a_before = region(self.tgt, 2048, K)
        iso_before = region(self.tgt, ISO_T, I)
        old_sq = bundle("0.0.1")["perch/tools-0.0.1.sqfs"]
        out = self.run_ash("update_perch; echo RC=$?\n", stdin="yes\n", version="0.1.0 (kukui)")
        self.assertIn("Remove the USB stick, then press Enter to restart.", out)
        self.assertIn("REBOOT", out)
        self.assertIn("RC=0", out)
        p = parts(self.tgt)
        self.assertEqual(flags(p["PERCH-KERN-A"]["attrs"]), (1, 0, 1))   # old slot: still successful
        self.assertEqual(flags(p["PERCH-KERN-B"]["attrs"]), (2, 1, 0))   # new slot: try once
        self.assertEqual(region(self.tgt, 2048, K), a_before, "the old slot was written")
        self.assertEqual(region(self.tgt, 10240, K), region(self.src, 2048, K))
        self.assertEqual(region(self.tgt, ISO_T, I), iso_before, "another partition changed")
        tdir = untar(region(self.tgt, 18432, P), os.path.join(self.tmp, "u_perch"))
        perch_dir = os.path.join(tdir, "perch")
        # still the version that works: the new one writes its own name when its menu is up
        self.assertEqual(text(os.path.join(perch_dir, "current")), "tools-0.0.1\n")
        self.assertEqual(read_bytes(os.path.join(perch_dir, "tools-0.1.0.sqfs")),
                         bundle("0.1.0")["perch/tools-0.1.0.sqfs"])
        self.assertEqual(read_bytes(os.path.join(perch_dir, "tools-0.0.1.sqfs")), old_sq)
        self.assertFalse(os.path.exists(os.path.join(perch_dir, "tools-0.0.0.sqfs")),
                         "older bundles are deleted")
        self.assertEqual(text(os.path.join(perch_dir, "logs", "boot-0001.log")), "boot log\n")
        self.assertEqual(text(os.path.join(perch_dir, "bootcount")), "3\n")

    def test_update_repairs_a_disk_whose_good_slot_has_priority_0(self):
        # what Perch 0.1.0 and 0.1.1 left after the first start from the internal disk: nothing bootable
        self.sysfs_default()
        self.build_src("0.1.0")
        self.build_installed_target("0.0.1", slot_a=(0, 0, 1), slot_b=(0, 0, 0))
        a_before = region(self.tgt, 2048, K)
        out = self.run_ash("update_perch; echo RC=$?\n", stdin="yes\n", version="0.1.0 (kukui)")
        self.assertIn("RC=0", out)
        p = parts(self.tgt)
        self.assertEqual(flags(p["PERCH-KERN-A"]["attrs"]), (1, 0, 1))
        self.assertEqual(flags(p["PERCH-KERN-B"]["attrs"]), (2, 1, 0))
        self.assertEqual(region(self.tgt, 2048, K), a_before)

    # ---------------------------------------------------------------- starting it, as the firmware does
    def start(self):
        """One start from the internal disk: the firmware (fakefw: vboot's rules) picks a slot and spends
        a try, then that Perch reaches its menu and runs pf_mark_successful. Returns the slot's number."""
        with mock.patch.object(fakefw, "extract", lambda *a: ("kimg", "initrd", "perch.kpart=%U")):
            num = fakefw.boot(self.tgt, os.path.join(self.tmp, "fw")).num
        f = flags(next(v for v in parts(self.tgt).values() if v["num"] == num)["attrs"])
        wrapper = os.path.join(self.bin, "cgpt-img")
        with open(wrapper, "w") as w:  # perchfs names the disk /dev/NAME: here it is the image
            w.write('#!%s\nn=$#; i=0; while [ $i -lt $n ]; do a=$1; shift; case $a in /dev/mmcblk0) '
                    'a=%s;; esac; set -- "$@" "$a"; i=$((i + 1)); done\nexec %s "$@"\n'
                    % (os.path.join(self.bin, "ash"), self.tgt, CGPT))
        os.chmod(wrapper, 0o755)
        self.run_ash('PF_CGPT=%s; pf_mark_successful mmcblk0 %d "priority %d, tries %d, successful %d"\n'
                     % ((wrapper, num) + f))
        return num

    def slot_flags(self):
        p = parts(self.tgt)
        return flags(p["PERCH-KERN-A"]["attrs"]), flags(p["PERCH-KERN-B"]["attrs"])

    def test_installed_disk_starts_again_and_again(self):
        self.sysfs_default()
        self.build_src(kern_data=fake_kpart(K * SECT, "perch.kpart=%U"))
        self.build_fresh_target()
        self.assertIn("RC=0", self.run_ash("install_perch; echo RC=$?\n", stdin="ERASE\nyes\n\n"))
        self.assertEqual([self.start(), self.start(), self.start()], [1, 1, 1])
        self.assertEqual(self.slot_flags(), ((2, 0, 1), (1, 0, 1)))

    def update_target(self):
        self.sysfs_default()
        self.build_src("0.1.0", kern_data=fake_kpart(K * SECT, "perch.kpart=%U", seed=2))
        self.build_installed_target("0.0.1", slot_a=(2, 0, 1),
                                    a_data=fake_kpart(K * SECT, "perch.kpart=%U", seed=1))
        self.assertIn("RC=0", self.run_ash("update_perch; echo RC=$?\n", stdin="yes\n",
                                           version="0.1.0 (kukui)"))

    def test_updated_disk_starts_the_new_slot_again_and_again(self):
        self.update_target()
        self.assertEqual([self.start(), self.start(), self.start()], [2, 2, 2])
        self.assertEqual(self.slot_flags(), ((1, 0, 1), (2, 0, 1)))

    def test_failed_update_stays_off_and_is_offered_again(self):
        self.update_target()
        with mock.patch.object(fakefw, "extract", lambda *a: ("kimg", "initrd", "perch.kpart=%U")):
            self.assertEqual(fakefw.boot(self.tgt, os.path.join(self.tmp, "fw")).num, 2)  # never gets to its menu
        self.assertEqual([self.start(), self.start()], [1, 1])
        self.assertEqual(self.slot_flags(), ((1, 0, 1), (0, 0, 0)))
        out = self.run_ash("echo OFFER=$(install_offer)\n", version="0.1.0 (kukui)")
        self.assertIn("OFFER=update 0.0.1 0.1.0 mmcblk0", out)

    # ---------------------------------------------------------------- two builds of one version
    def stick_build(self, build):
        """PF_BUNDLE_FILE as the initramfs of that build of the stick has it."""
        path = os.path.join(self.tmp, "perch-bundle")
        with open(path, "w") as f:
            f.write(bundle_name("0.2.0", build) + "\n")
        return "PF_BUNDLE_FILE=%s\n" % path

    def test_another_build_of_the_same_version_is_offered_as_an_update(self):
        self.sysfs_default()
        self.build_src("0.2.0", build="22222222")
        for installed, want in (("11111111", "update 0.2.0 0.2.0 mmcblk0"),  # an older build
                                (None, "update 0.2.0 0.2.0 mmcblk0"),        # one without a name of its own
                                ("22222222", "reinstall")):                  # this very build
            with self.subTest(installed=installed):
                self.build_installed_target("0.2.0", build=installed)
                out = self.run_ash("echo OFFER=$(install_offer)\n", version="0.2.0 (test, build 22222222)",
                                   extra=self.stick_build("22222222"))
                self.assertIn("OFFER=" + want + "\n", out)

    def test_an_update_between_builds_keeps_the_old_bundle_for_the_old_kernel(self):
        self.sysfs_default()
        self.build_src("0.2.0", kern_data=fake_kpart(K * SECT, "perch.kpart=%U", seed=2), build="22222222")
        self.build_installed_target("0.2.0", slot_a=(2, 0, 1), build="11111111",
                                    a_data=fake_kpart(K * SECT, "perch.kpart=%U", seed=1))
        old = bundle("0.2.0", build="11111111")
        out = self.run_ash("update_perch; echo RC=$?\n", stdin="yes\n", version="0.2.0 (test, build 22222222)",
                           extra=self.stick_build("22222222"))
        self.assertIn("0.2.0, another build", out)
        self.assertIn("RC=0", out)
        self.assertEqual(self.slot_flags(), ((1, 0, 1), (2, 1, 0)))
        perch_dir = os.path.join(untar(region(self.tgt, 18432, P), os.path.join(self.tmp, "u_perch")), "perch")
        self.assertEqual(text(os.path.join(perch_dir, "current")), "tools-0.2.0.b11111111\n")
        for build in ("11111111", "22222222"):
            name = bundle_name("0.2.0", build)
            self.assertEqual(read_bytes(os.path.join(perch_dir, name + ".sqfs")),
                             bundle("0.2.0", build=build)["perch/%s.sqfs" % name], build)
        self.assertEqual(read_bytes(os.path.join(perch_dir, "tools-0.2.0.b11111111.manifest")),
                         old["perch/tools-0.2.0.b11111111.manifest"])
        # the new slot never reaches its menu: the old one starts and the stick offers the update again
        with mock.patch.object(fakefw, "extract", lambda *a: ("kimg", "initrd", "perch.kpart=%U")):
            self.assertEqual(fakefw.boot(self.tgt, os.path.join(self.tmp, "fw")).num, 2)
        self.assertEqual(self.start(), 1)
        out = self.run_ash("echo OFFER=$(install_offer)\n", version="0.2.0 (test, build 22222222)",
                           extra=self.stick_build("22222222"))
        self.assertIn("OFFER=update 0.2.0 0.2.0 mmcblk0", out)

    # ---------------------------------------------------------------- the lite stick
    def test_install_from_a_lite_stick_makes_the_usual_slots_and_no_iso(self):
        self.sysfs_default()
        self.build_src(isos=())
        self.build_fresh_target()
        out = self.run_ash("install_perch; echo RC=$?\n", stdin="ERASE\nyes\n\n",
                           extra="SI_K_MIN=%d; SI_P_MIN=%d\n" % (K + 2048, P + 4096))
        self.assertIn("RC=0", out)
        self.assertNotIn("Choose what to install", out)  # a stick without an ISO asks nothing
        p = parts(self.tgt)
        self.assertEqual(sorted(p), ["PERCH", "PERCH-KERN-A", "PERCH-KERN-B", "PERCH-SWAP"])
        self.assertEqual([p[n]["size"] for n in ("PERCH-KERN-A", "PERCH-KERN-B", "PERCH")],
                         [K + 2048, K + 2048, P + 4096])
        for n in ("PERCH-KERN-A", "PERCH-KERN-B"):
            self.assertEqual(region(self.tgt, p[n]["start"], K), region(self.src, 2048, K))
        self.assertEqual(self.slot_flags(), ((2, 0, 1), (1, 0, 1)))

    # ---------------------------------------------------------------- repair
    LINUX = "0FC63DAF-8483-4772-8E79-3D69D8477DE4"  # what Debian's guided partitioning leaves

    def repair_target(self, slot_a, slot_b, types=KERNEL):
        self.sysfs_default()
        self.build_src("0.1.0")
        self.build_installed_target("0.1.0", slot_a=slot_a, slot_b=slot_b)
        for n in (1, 2):
            subprocess.run([CGPT, "add", "-i", str(n), "-t", types, self.tgt], check=True, capture_output=True)

    def repair(self, stdin="yes\n\n"):
        regions = [(2048, K), (10240, K), (18432, P), (ISO_T, I)]
        before = [region(self.tgt, *r) for r in regions]
        out = self.run_ash("echo OFFER=$(install_offer)\nrepair_perch; echo RC=$?\necho AFTER=$(install_offer)\n",
                           stdin=stdin, version="0.1.0 (kukui)")
        self.assertEqual([region(self.tgt, *r) for r in regions], before, "the repair changes only the table")
        p = parts(self.tgt)
        return out, (p["PERCH-KERN-A"]["type"], p["PERCH-KERN-B"]["type"]), self.slot_flags()

    def test_repair_marks_the_kernel_partitions_again_and_keeps_good_flags(self):
        self.repair_target((1, 0, 1), (2, 0, 1), types=self.LINUX)
        out, types, got = self.repair()
        self.assertIn("OFFER=repair mmcblk0", out)
        self.assertIn("RC=0", out)
        self.assertIn("REBOOT", out)
        self.assertEqual(types, (KERNEL, KERNEL))
        self.assertEqual(got, ((1, 0, 1), (2, 0, 1)))  # the newer slot B stays in front

    def test_repair_of_boot_flags(self):
        for before, after in (
                (((0, 0, 1), (0, 0, 0)), ((2, 0, 1), (0, 0, 0))),  # what 0.1.0 and 0.1.1 left behind
                (((0, 0, 1), (0, 0, 1)), ((2, 0, 1), (1, 0, 1))),
                (((0, 0, 0), (0, 0, 1)), ((0, 0, 0), (2, 0, 1))),  # A never worked: it is not called successful
                (((0, 0, 0), (0, 0, 0)), ((2, 1, 0), (0, 0, 0)))):  # nothing proven: A is tried once
            with self.subTest(before=before):
                self.repair_target(*before)
                out, types, got = self.repair()
                self.assertIn("OFFER=repair mmcblk0", out)
                self.assertIn("RC=0", out)
                self.assertEqual(got, after)

    def test_repair_asks_first_and_is_not_offered_to_a_good_disk(self):
        self.repair_target((0, 0, 1), (0, 0, 0), types=self.LINUX)
        out, types, got = self.repair(stdin="no\n")
        self.assertIn("Nothing changed.", out)
        self.assertEqual((types, got), ((self.LINUX, self.LINUX), ((0, 0, 1), (0, 0, 0))))
        self.repair_target((2, 0, 1), (1, 0, 1))
        out, _types, _got = self.repair()
        self.assertNotIn("OFFER=repair", out)
        self.assertIn("needs no repair", out)

    def test_update_failure_leaves_flags_unchanged(self):
        self.sysfs_default()
        self.build_src("0.1.0")
        self.build_installed_target("0.0.1")
        a_before = region(self.tgt, 2048, K)
        corrupt = ('si_drop_caches() { printf X | dd of="$(si_node mmcblk0)" bs=1 '
                   'seek=$((10240 * 512 + 5000)) conv=notrunc 2>/dev/null; }\n')
        out = self.run_ash("update_perch; echo RC=$?\n", stdin="yes\n", version="0.1.0 (kukui)",
                           extra=corrupt)
        self.assertIn("FAILED", out)
        self.assertIn("RC=1", out)
        p = parts(self.tgt)
        self.assertEqual(flags(p["PERCH-KERN-A"]["attrs"]), (2, 0, 1))
        self.assertEqual(flags(p["PERCH-KERN-B"]["attrs"]), (0, 0, 0))
        self.assertEqual(region(self.tgt, 2048, K), a_before)

    # ---------------------------------------------------------------- the swap partition, no installer copy
    STICK = ("DEBIAN-ISO", "PERCH-ISO", "PERCH-ISO-2")
    NEW_LAYOUT = ["PERCH", "PERCH-KERN-A", "PERCH-KERN-B", "PERCH-SWAP"]

    def test_the_install_asks_nothing_about_installers_and_copies_none(self):
        self.sysfs_default()
        self.build_src(isos=self.STICK)
        self.build_fresh_target()
        out = self.run_ash("install_perch; echo RC=$?\n", stdin="ERASE\nyes\n\n")
        self.assertIn("RC=0", out)
        self.assertNotIn("Choose what to install", out)
        self.assertNotIn("Choose by number", out)
        self.assertIn("installers stay on the USB stick", out)
        self.assertIn("  4  PERCH-SWAP  Linux swap  1024 MiB", out)
        p = parts(self.tgt)
        self.assertEqual(sorted(p), self.NEW_LAYOUT)
        self.assertEqual([(p[n]["num"], p[n]["type"]) for n in ("PERCH-KERN-A", "PERCH-KERN-B", "PERCH", "PERCH-SWAP")],
                         [(1, KERNEL), (2, KERNEL), (3, DATA), (4, SWAP)])
        self.assertEqual((p["PERCH-SWAP"]["start"], p["PERCH-SWAP"]["size"]), (ISO_T, SWAP_T))
        # the rest of the disk stays unpartitioned: nothing starts after the swap partition
        self.assertEqual(max(x["start"] + x["size"] for x in p.values()), ISO_T + SWAP_T)

    def test_the_swap_partition_has_a_valid_swap_signature_and_label(self):
        self.sysfs_default()
        self.build_src()
        self.build_fresh_target()
        self.run_ash("install_perch\n", stdin="ERASE\nyes\n\n")
        page = region(self.tgt, ISO_T, 8)
        self.assertEqual(page[4086:4096], b"SWAPSPACE2")
        self.assertEqual(page[1052:1052 + 10], b"PERCH-SWAP")  # the label field of swap header version 1
        # the type is the Linux swap one and the partition is flagless
        self.assertEqual(read_gpt(self.tgt)["parts"][3]["attrs"] & 0xFFFFFFFFFFFF0000, 0)

    def test_the_confirmation_is_unchanged_and_cancelling_writes_nothing_with_isos_on_the_stick(self):
        self.sysfs_default()
        self.build_src(isos=self.STICK)
        for text in ("", "erase\nyes\n", "ERASE\nno\n", "yes\n"):
            with self.subTest(input=text):
                self.build_fresh_target()
                before = sha(self.tgt)
                out = self.run_ash("install_perch; echo RC=$?\n", stdin=text)
                self.assertIn("Nothing changed.", out)
                self.assertEqual(sha(self.tgt), before)

    def test_a_small_disk_needs_the_swap_too(self):
        small = 2150400  # 1050 MiB: the old layout with Perch alone, no longer enough
        self.sysfs_default(tgt_size=small)
        self.build_src()
        self.build_fresh_target(sectors=small)
        out = self.run_ash("echo OFFER=$(install_offer)\n")
        self.assertIn("OFFER=\n", out)

    # ---------------------------------------------------------------- an older Perch's disk
    OLD_ISOS = (("DEBIAN-ISO",), ("DEBIAN-ISO", "PERCH-ISO-2"))

    def test_an_old_layout_is_detected_and_offered_update_or_reinstall(self):
        for isos in self.OLD_ISOS:
            with self.subTest(isos=isos):
                self.sysfs_default()
                self.build_src("0.1.0")
                self.build_installed_target("0.0.1", isos=isos)
                out = self.run_ash("echo OFFER=$(install_offer)\n", version="0.1.0 (kukui)")
                self.assertIn("OFFER=update 0.0.1 0.1.0 mmcblk0", out)

    def test_reinstalling_over_an_old_layout_gives_the_new_one(self):
        self.sysfs_default()
        self.build_src("0.1.0", isos=self.STICK)
        self.build_installed_target("0.1.0", isos=("DEBIAN-ISO", "PERCH-ISO-2"))
        self.assertIn("DEBIAN-ISO", parts(self.tgt))
        out = self.run_ash("install_perch; echo RC=$?\n", stdin="ERASE\nyes\n\n", version="0.1.0 (kukui)")
        self.assertIn("RC=0", out)
        self.assertEqual(sorted(parts(self.tgt)), self.NEW_LAYOUT)
        self.assertEqual(region(self.tgt, ISO_T, 8)[4086:4096], b"SWAPSPACE2")
        # the old installer copy that was in partition 4 left nothing behind the swap header
        old = region(self.tgt, ISO_T, I)
        self.assertEqual(old[:1024], b"\0" * 1024)
        self.assertEqual(old[4096:], b"\0" * (len(old) - 4096))

    def test_an_update_leaves_a_new_layout_alone(self):
        self.sysfs_default()
        self.build_src("0.1.0")
        self.build_fresh_target()
        self.run_ash("install_perch\n", stdin="ERASE\nyes\n\n", version="0.0.1 (kukui)")
        before = table(self.tgt)
        swap_before = region(self.tgt, ISO_T, SWAP_T // 64)
        out = self.run_ash("update_perch; echo RC=$?\n", stdin="yes\n\n", version="0.1.0 (kukui)")
        self.assertIn("RC=", out)
        after = table(self.tgt)
        self.assertEqual([r for r in after if r[1] == "PERCH-SWAP"], [r for r in before if r[1] == "PERCH-SWAP"])
        self.assertEqual(region(self.tgt, ISO_T, SWAP_T // 64), swap_before)

    # ---------------------------------------------------------------- update and repair keep every entry
    TARGETS = ((), ("DEBIAN-ISO",), ("DEBIAN-ISO", "PERCH-ISO-2"))  # ISO partitions on the internal disk

    def test_update_keeps_every_partition_entry(self):
        for stick in ((), self.STICK):
            for target in self.TARGETS:
                with self.subTest(stick=stick, target=target):
                    self.sysfs_default()
                    self.build_src("0.1.0", isos=stick)
                    self.build_installed_target("0.0.1", isos=target)
                    before = table(self.tgt)
                    out = self.run_ash("update_perch; echo RC=$?\n", stdin="yes\n", version="0.1.0 (kukui)")
                    self.assertIn("RC=0", out)
                    self.assertEqual(table(self.tgt), before)

    def test_repair_keeps_every_partition_entry_but_the_kernel_types(self):
        for stick in ((), self.STICK):
            for target in self.TARGETS:
                with self.subTest(stick=stick, target=target):
                    self.sysfs_default()
                    self.build_src("0.1.0", isos=stick)
                    self.build_installed_target("0.1.0", slot_a=(1, 0, 1), slot_b=(2, 0, 1), isos=target)
                    for n in (1, 2):
                        subprocess.run([CGPT, "add", "-i", str(n), "-t", self.LINUX, self.tgt],
                                       check=True, capture_output=True)
                    before = table(self.tgt)
                    out = self.run_ash("repair_perch; echo RC=$?\n", stdin="yes\n\n", version="0.1.0 (kukui)")
                    self.assertIn("RC=0", out)
                    want = [(num, name, KERNEL if num in (1, 2) else typ, start, size)
                            for num, name, typ, start, size in before]
                    self.assertEqual(table(self.tgt), want)


if __name__ == "__main__":
    unittest.main()
