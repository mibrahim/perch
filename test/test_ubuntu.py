# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""initramfs/ubuntu.sh under BusyBox ash: the free gap of an internal GPT disk over a fake sysfs tree (real GPT
images, read by cgpt), the autoinstall YAML (checked by PyYAML, and its late-commands run against a fake /target),
the question (yes, Enter, p, no gap), the ARGS placement, the gzipped cpio that is appended to the initramfs, and the
casper fragment that copies the file into /run/perch. Everything happens in a temporary directory: no host device
is read or written (the disks are image files under the test's own dev directory).

Run from the project root:  python3 -m unittest discover -s test -p test_ubuntu.py
"""

import gzip
import io
import os
import re
import shutil
import subprocess
import time
import sys
import tempfile
import unittest
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUSYBOX = os.path.join(ROOT, "build", "pkgs", "busybox-static", "usr", "bin", "busybox")
CGPT = shutil.which("cgpt")
sys.path.insert(0, ROOT)

from perch.image import write_gpt_image  # noqa: E402

try:
    import yaml
except ImportError:  # the YAML checks are skipped without PyYAML
    yaml = None

DATA = "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"
KERNEL = "FE3A2A5D-4F32-41A7-B725-ACCC3285A309"


def type_of(num):
    """The partition type of test partition NUM: 1 is a ChromeOS kernel, the others are data."""
    return KERNEL if num == 1 else DATA
GIB = 2097152                 # sectors per GiB
DISK = GIB                    # a 1 GiB test disk, in sectors
# the GPT of the test disk: partitions 1 to 3 (sectors). Its gaps, by hand: 2048-4096 (2048 long), 8192-20480
# (12288), 30720-1048576 (1017856), and from the end of partition 3 (1051076) up to the usable end 2095104, which
# is aligned up to 1052672: 1042432 sectors. The last one is the largest.
PARTS = [(1, 4096, 4096), (2, 20480, 10240), (3, 1049576, 1500)]
GAP_START = 1052672
GAP_SIZE = 1042432
UB_ARG = "subiquity.autoinstallpath=/run/perch/autoinstall.yaml"


def busybox_runs():
    try:
        return subprocess.run([BUSYBOX, "true"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def cpio_entries(data):
    """The entries of a newc cpio archive: {name: (mode, bytes)}; the trailer is checked and dropped."""
    entries = {}
    pos = 0
    while True:
        hdr = data[pos:pos + 110]
        if hdr[:6] != b"070701":
            raise ValueError("not a newc header at %d" % pos)
        f = [int(hdr[6 + 8 * i:14 + 8 * i], 16) for i in range(13)]
        mode, filesize, namesize = f[1], f[6], f[11]
        pos += 110
        name = data[pos:pos + namesize - 1].decode()
        pos = (pos + namesize + 3) & ~3
        body = data[pos:pos + filesize]
        pos = (pos + filesize + 3) & ~3
        if name == "TRAILER!!!":
            return entries
        entries[name] = (mode, body)


class UbuntuTest(unittest.TestCase):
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
        self.sys = os.path.join(self.tmp, "sys", "class", "block")
        self.devices = os.path.join(self.tmp, "sys", "devices")
        self.run_dir = os.path.join(self.tmp, "run")
        for d in (self.dev, self.sys, self.devices, self.run_dir):
            os.makedirs(d)
        self.initrd = os.path.join(self.tmp, "initrd.cpio.gz")
        with open(self.initrd, "wb") as f:
            f.write(b"ORIGINAL-INITRAMFS" * 8)

    # ---------------------------------------------------------------- fixtures
    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def add_disk(self, name, rel, sectors, parts=(), dtype=None, removable=0, gpt=True):
        """A disk in the fake sysfs (its partitions under it, linked from class/block) and, when GPT, an image
        of it with the same partitions, so that cgpt and sysfs describe one disk. Without GPT the image is zeros."""
        path = os.path.join(self.devices, rel, "block", name)
        self.write(os.path.join(path, "size"), "%d\n" % sectors)
        self.write(os.path.join(path, "removable"), "%d\n" % removable)
        os.makedirs(os.path.join(path, "holders"), exist_ok=True)
        if dtype:
            self.write(os.path.join(path, "device", "type"), dtype + "\n")
        os.symlink(path, os.path.join(self.sys, name))
        for num, start, size in parts:
            pname = name + ("p" if name[-1].isdigit() else "") + str(num)
            ppath = os.path.join(path, pname)
            self.write(os.path.join(ppath, "partition"), "%d\n" % num)
            self.write(os.path.join(ppath, "start"), "%d\n" % start)
            self.write(os.path.join(ppath, "size"), "%d\n" % size)
            os.symlink(ppath, os.path.join(self.sys, pname))
        node = os.path.join(self.dev, name)
        if gpt:
            write_gpt_image(node, [dict(name="P%d" % n, type=type_of(n), guid=str(uuid.uuid4()), start=s, size=z)
                                   for n, s, z in parts], sectors * 512)
        else:
            with open(node, "wb") as f:
                f.truncate(sectors * 512)

    def add_fake_partition(self, name, num, start, size):
        """A partition that sysfs shows and the GPT does not (the two disagree)."""
        pname = name + ("p" if name[-1].isdigit() else "") + str(num)
        ppath = os.path.join(self.devices, "platform", "mmc", "mmc0", "block", name, pname)
        self.write(os.path.join(ppath, "partition"), "%d\n" % num)
        self.write(os.path.join(ppath, "start"), "%d\n" % start)
        self.write(os.path.join(ppath, "size"), "%d\n" % size)
        os.symlink(ppath, os.path.join(self.sys, pname))

    def internal_world(self):
        """The test machine: mmcblk0 is the eMMC with PARTS. A USB disk and an SD card have bigger gaps, and so
        do the boot0 and rpmb areas of the eMMC: none of them may be chosen."""
        self.add_disk("mmcblk0", "platform/mmc/mmc0", DISK, PARTS, dtype="MMC")
        self.add_disk("mmcblk0boot0", "platform/mmc/mmc0", DISK, (), dtype="MMC", gpt=False)
        self.add_disk("mmcblk0rpmb", "platform/mmc/mmc0", DISK, (), dtype="MMC", gpt=False)
        self.add_disk("sdb", "usb1/1-1", 4 * GIB, (), removable=0, gpt=False)
        self.add_disk("mmcblk1", "platform/mmc/mmc1", 4 * GIB, (), dtype="SD", gpt=False)

    def ash(self, body, stdin="", env=None):
        """BODY in one BusyBox ash that has sourced init (with the fake sysfs and dev) and the Ubuntu functions."""
        script = ('. "$PERCH_LIB/init"\n'
                  'out() { printf "%s\\n" "$*"; }; outn() { printf "%s" "$*"; }\n'
                  'read_choice() { CHOICE=""; read -r CHOICE || CHOICE=""; }\n' + body + "\n")
        full = {"PATH": self.bin, "PERCH_SOURCE_ONLY": "1", "PERCH_RUN": self.run_dir,
                "PERCH_LIB": os.path.join(ROOT, "initramfs"), "PERCH_SYSBLK": self.sys,
                "SI_SYS": self.sys, "SI_DEV": self.dev, "SI_CGPT": "cgpt"}
        full.update(env or {})
        r = subprocess.run([os.path.join(self.bin, "ash"), "-c", script, "u"], input=stdin, capture_output=True,
                           text=True, timeout=300, env=full)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def yaml_of(self, parts=None, gap=(GAP_START, GAP_SIZE)):
        """The autoinstall YAML for the test disk, as ub_autoinstall writes it, parsed."""
        if parts is None:
            parts = PARTS
        args = " ".join("%d:%d:%d:%s" % (p + (type_of(p[0]).lower(),)) for p in parts)
        text = self.ash("ub_autoinstall mmcblk0 %d %d %s" % (gap[0], gap[1], args))
        self.assertTrue(text.startswith("version: 1\n"), text)
        return text, yaml.safe_load(text) if yaml else None

    # ---------------------------------------------------------------- the gap
    @unittest.skipUnless(busybox_runs() and CGPT, "BusyBox does not run here or cgpt is not installed")
    def test_largest_gap_of_the_internal_disk(self):
        self.internal_world()
        out = self.ash('ub_free_space && echo "$UB_DISK $UB_START $UB_SIZE"\n'
                       'echo "$UB_PARTS"\n', env={"UB_MIN_GAP": "1000000"})
        self.assertEqual(out.splitlines(), ["mmcblk0 %d %d" % (GAP_START, GAP_SIZE),
                                            "1:4096:4096:%s 2:20480:10240:%s 3:1049576:1500:%s" % (KERNEL.lower(), DATA.lower(), DATA.lower())])

    @unittest.skipUnless(busybox_runs() and CGPT, "BusyBox does not run here or cgpt is not installed")
    def test_gap_start_and_size_are_aligned_and_inside_the_usable_range(self):
        self.internal_world()
        out = self.ash('ub_free_space && echo "$UB_START $UB_SIZE"\n', env={"UB_MIN_GAP": "1"})
        start, size = map(int, out.split())
        self.assertEqual(start % 2048, 0)
        self.assertEqual(size % 2048, 0)
        self.assertGreaterEqual(start, 2048)
        self.assertLessEqual(start + size, DISK - 2048)
        self.assertEqual((start, size), (GAP_START, GAP_SIZE))

    @unittest.skipUnless(busybox_runs() and CGPT, "BusyBox does not run here or cgpt is not installed")
    def test_too_small_gap_is_refused(self):
        self.internal_world()
        # the default is 12 GiB: the test gap (about 0.5 GiB) is far too small
        self.assertEqual(self.ash('ub_free_space; echo "rc $?"; echo "min $UB_MIN_GAP"\n').splitlines(),
                         ["rc 1", "min 25165824"])
        # one sector more than the gap: refused; the gap itself: accepted
        self.assertIn("rc 1", self.ash('ub_free_space; echo "rc $?"\n',
                                       env={"UB_MIN_GAP": str(GAP_SIZE + 1)}).splitlines())
        self.assertIn("rc 0", self.ash('ub_free_space; echo "rc $?"\n',
                                       env={"UB_MIN_GAP": str(GAP_SIZE)}).splitlines())

    @unittest.skipUnless(busybox_runs() and CGPT, "BusyBox does not run here or cgpt is not installed")
    def test_only_the_fixed_internal_disk_is_chosen(self):
        # the USB disk, the SD card, boot0 and rpmb all have bigger gaps than the eMMC's
        self.internal_world()
        self.add_disk("sdc", "pci0000:00/ata9", 4 * GIB, (), removable=1, gpt=False)   # removable, not USB
        out = self.ash('ub_free_space && echo "$UB_DISK $UB_START $UB_SIZE"\n', env={"UB_MIN_GAP": "1000000"})
        self.assertEqual(out.strip(), "mmcblk0 %d %d" % (GAP_START, GAP_SIZE))

    @unittest.skipUnless(busybox_runs() and CGPT, "BusyBox does not run here or cgpt is not installed")
    def test_disk_without_a_gpt_is_refused(self):
        self.add_disk("mmcblk0", "platform/mmc/mmc0", DISK, (), dtype="MMC", gpt=False)
        self.assertIn("rc 1", self.ash('ub_free_space; echo "rc $?"\n', env={"UB_MIN_GAP": "1"}).splitlines())

    @unittest.skipUnless(busybox_runs() and CGPT, "BusyBox does not run here or cgpt is not installed")
    def test_sysfs_partition_the_gpt_lacks_is_refused(self):
        self.add_disk("mmcblk0", "platform/mmc/mmc0", DISK, PARTS, dtype="MMC")
        self.add_fake_partition("mmcblk0", 9, 3000000, 2048)   # sysfs has a partition 9 that the GPT does not
        self.assertIn("rc 1", self.ash('ub_free_space; echo "rc $?"\n', env={"UB_MIN_GAP": "1"}).splitlines())

    # ---------------------------------------------------------------- the YAML
    @unittest.skipUnless(busybox_runs(), "BusyBox does not run here")
    def test_yaml_keeps_every_partition_with_its_bytes_and_adds_the_root(self):
        text, doc = self.yaml_of()
        if doc is None:
            self.skipTest("PyYAML is not installed")
        self.assertEqual(doc["version"], 1)
        self.assertEqual(set(doc["storage"]), {"config"})
        self.assertEqual(doc["interactive-sections"], ["locale", "keyboard", "network", "identity", "timezone"])
        self.assertEqual(doc["source"], {"id": "ubuntu-desktop-minimal", "search_drivers": False})
        self.assertEqual(doc["apt"], {"geoip": False, "fallback": "offline-install"})
        config = doc["storage"]["config"]
        disk = config[0]
        self.assertEqual(disk, {"type": "disk", "id": "disk0", "path": disk["path"], "ptable": "gpt",
                                "preserve": True, "grub_device": True})
        self.assertTrue(disk["path"].endswith("/mmcblk0"))
        parts = [c for c in config if c.get("type") == "partition" and c["id"].startswith("part")]
        self.assertEqual(len(parts), len(PARTS))
        for c, (num, start, size) in zip(parts, PARTS):
            self.assertEqual(c, {"type": "partition", "id": "part%d" % num, "device": "disk0", "number": num,
                                 "offset": start * 512, "size": size * 512,
                                 "partition_type": type_of(num).lower(), "preserve": True})
        root = [c for c in config if c.get("id") == "perch-root"]
        self.assertEqual(root, [{"type": "partition", "id": "perch-root", "device": "disk0", "number": 4,
                                 "offset": GAP_START * 512, "size": GAP_SIZE * 512}])
        self.assertEqual(config[-2:], [
            {"type": "format", "id": "perch-rootfs", "volume": "perch-root", "fstype": "ext4", "label": "ubuntu"},
            {"type": "mount", "id": "perch-mount", "device": "perch-rootfs", "path": "/"}])

    @unittest.skipUnless(busybox_runs(), "BusyBox does not run here")
    def test_yaml_lists_a_partition_that_has_no_gap_before_it_and_numbers_the_root_after_the_highest(self):
        parts = [(1, 2048, 8192), (2, 10240, 8192), (7, 40960, 2048)]
        text, doc = self.yaml_of(parts=parts, gap=(45056, 1000000))
        if doc is None:
            self.skipTest("PyYAML is not installed")
        numbers = [c["number"] for c in doc["storage"]["config"] if c.get("type") == "partition"]
        self.assertEqual(numbers, [1, 2, 7, 8])
        self.assertEqual(doc["storage"]["config"][-3]["offset"], 45056 * 512)

    @unittest.skipUnless(busybox_runs(), "BusyBox does not run here")
    def test_bad_partition_tokens_are_refused(self):
        self.assertIn("rc 1", self.ash('ub_autoinstall mmcblk0 2048 1000 1:2:3; echo "rc $?"\n').splitlines())
        self.assertIn("rc 1", self.ash('ub_autoinstall mmcblk0 2048 1000 x:2:3:aa; echo "rc $?"\n').splitlines())
        self.assertIn("rc 1", self.ash('ub_autoinstall mmcblk0 2048 1000 1:2:3:not-a-guid!; echo "rc $?"\n').splitlines())
        self.assertIn("rc 1", self.ash('ub_autoinstall mmcblk0 2048 1000 128:2:3:aa; echo "rc $?"\n').splitlines())

    @unittest.skipUnless(busybox_runs(), "BusyBox does not run here")
    def test_the_commands_quote_correctly_and_the_watcher_writes_the_files(self):
        text, doc = self.yaml_of()
        if doc is None:
            self.skipTest("PyYAML is not installed")
        late = doc["late-commands"]
        self.assertEqual(late, ["curtin in-target -- apt-get purge -y flash-kernel",
                                "sh /run/perch/target-watch.sh now",
                                "curtin in-target -- update-initramfs -u -k all"])
        self.assertEqual(doc["early-commands"], ["setsid -f sh /run/perch/target-watch.sh >/dev/null 2>&1 </dev/null"])
        script = os.path.join(self.tmp, "target-watch.sh")
        with open(script, "w") as f:
            f.write(self.ash("ub_watcher\n"))
        # the script as the installer runs it, with /target in a temporary directory
        target = os.path.join(self.tmp, "target")
        with open(script) as f:
            body = f.read().replace("/target/", target + "/")
        with open(script, "w") as f:
            f.write(body)
        env = {"PATH": self.bin}
        ash = os.path.join(self.bin, "ash")
        # without a system in /target "now" writes nothing; started early, it waits for the system
        subprocess.run([ash, script, "now"], check=True, env=env)
        self.assertFalse(os.path.exists(os.path.join(target, "etc", "dracut.conf.d")))
        waiter = subprocess.Popen([ash, script], env=env)
        time.sleep(1)
        self.assertIsNone(waiter.poll())
        self.assertFalse(os.path.exists(os.path.join(target, "etc", "dracut.conf.d")))
        self.write(os.path.join(target, "etc", "os-release"), "NAME=Ubuntu\n")
        self.assertEqual(waiter.wait(30), 0)
        for _ in range(2):   # the second time (the late command) changes nothing
            subprocess.run([ash, script, "now"], check=True, env=env)
            with open(os.path.join(target, "etc", "dracut.conf.d", "90-perch.conf")) as f:
                self.assertEqual(f.read(), 'hostonly="no"\n'
                                 'force_drivers+=" mt6358-regulator mt6359-regulator usb_storage uas "\n'
                                 'add_drivers+=" =drivers/gpu/drm/bridge =drivers/gpu/drm/mediatek =drivers/gpu/drm/rockchip '
                                 '=drivers/gpu/drm/msm =drivers/video/backlight =drivers/pwm =drivers/iommu "\n')
            with open(os.path.join(target, "etc", "initramfs-tools", "modules")) as f:
                self.assertEqual(f.read(), "mt6358-regulator\nmt6359-regulator\nusb_storage\nuas\n")

    # ---------------------------------------------------------------- PERCH-SWAP
    SWAP_TYPE = "0657fd6d-a4ab-43c4-84e5-0933c84b4f4f"

    def test_the_autoinstall_keeps_perch_swap_as_a_preserved_partition_with_its_type(self):
        text = self.ash("ub_autoinstall mmcblk0 4000000 25165824 1:2048:8192:fe3a2a5d-4f32-41a7-b725-accc3285a309 "
                        "4:51200:2097152:%s" % self.SWAP_TYPE)
        self.assertIn("{type: partition, id: part4, device: disk0, number: 4, offset: %d, size: %d, "
                      "partition_type: %s, preserve: true}" % (51200 * 512, 2097152 * 512, self.SWAP_TYPE), text)
        # no format or mount of it: subiquity then keeps adding Ubuntu's own swap file (it drops that when a swap
        # partition is mounted); the new system's fstab line comes from the watcher
        self.assertNotIn("fstype: swap", text)
        self.assertNotIn("swap:", text)

    @unittest.skipUnless(busybox_runs() and CGPT, "BusyBox does not run here or cgpt is not installed")
    def test_the_swap_partition_is_found_by_name_and_type(self):
        node = os.path.join(self.dev, "mmcblk0")
        g = [str(uuid.uuid4()) for _ in range(3)]
        write_gpt_image(node, [
            dict(name="PERCH", type="EBD0A0A2-B9E5-4433-87C0-68B6B72699C7", guid=g[0], start=2048, size=2048),
            dict(name="PERCH-SWAP", type="EBD0A0A2-B9E5-4433-87C0-68B6B72699C7", guid=g[1], start=4096, size=2048),
            dict(name="other-swap", type=self.SWAP_TYPE.upper(), guid=g[2], start=8192, size=2048),
        ], 65536 * 512)
        # right name, wrong type; right type, wrong name: neither
        self.assertEqual(self.ash('ub_swap_uuid mmcblk0; echo "[$UB_SWAP_UUID]"').strip(), "[]")
        write_gpt_image(node, [
            dict(name="PERCH-SWAP", type=self.SWAP_TYPE.upper(), guid=g[1], start=4096, size=2048),
            dict(name="other-swap", type=self.SWAP_TYPE.upper(), guid=g[2], start=8192, size=2048),
        ], 65536 * 512)
        self.assertEqual(self.ash('ub_swap_uuid mmcblk0; echo "[$UB_SWAP_UUID]"').strip(), "[%s]" % g[1].lower())

    def watcher_script(self, uuid_value):
        script = os.path.join(self.tmp, "watch-%s.sh" % (uuid_value or "none"))
        text = self.ash("UB_SWAP_UUID=%s; ub_watcher\n" % uuid_value)
        target = os.path.join(self.tmp, "target")
        with open(script, "w") as f:
            f.write(text.replace("/target/", target + "/"))
        return script, target

    @unittest.skipUnless(busybox_runs(), "BusyBox does not run here")
    def test_the_watcher_adds_the_fstab_line_once_and_only_after_curtin_wrote_the_fstab(self):
        script, target = self.watcher_script("1234abcd-0000-4000-8000-000000000001")
        env, ash = {"PATH": self.bin}, os.path.join(self.bin, "ash")
        self.write(os.path.join(target, "etc", "os-release"), "NAME=Ubuntu\n")
        # a fstab with only comments (curtin has not written the real one): nothing is added, "now" gives up
        self.write(os.path.join(target, "etc", "fstab"), "# / was on /dev/vda5 during curtin installation\n")
        subprocess.run([ash, script, "now"], check=True, env=env)
        with open(os.path.join(target, "etc", "fstab")) as f:
            self.assertNotIn("PERCH-SWAP", f.read())
        # the waiting watcher adds it once the real root line is there
        waiter = subprocess.Popen([ash, script], env=env)
        time.sleep(1)
        self.assertIsNone(waiter.poll())
        self.write(os.path.join(target, "etc", "fstab"),
                   "# / was on /dev/vda5 during curtin installation\n/dev/disk/by-uuid/x / ext4 defaults 0 1\n")
        self.assertEqual(waiter.wait(30), 0)
        for _ in range(2):  # and the late command does not add it again
            subprocess.run([ash, script, "now"], check=True, env=env)
        with open(os.path.join(target, "etc", "fstab")) as f:
            lines = f.read().splitlines()
        self.assertEqual([x for x in lines if "PERCH-SWAP" in x],
                         ["PARTUUID=1234abcd-0000-4000-8000-000000000001 none swap sw,pri=10,nofail 0 0 # PERCH-SWAP"])
        self.assertEqual(lines[-1].split()[2], "swap")  # appended, the root line stays

    @unittest.skipUnless(busybox_runs(), "BusyBox does not run here")
    def test_the_watcher_without_a_swap_partition_leaves_the_fstab_alone(self):
        script, target = self.watcher_script("")
        self.write(os.path.join(target, "etc", "os-release"), "NAME=Ubuntu\n")
        self.write(os.path.join(target, "etc", "fstab"), "/dev/x / ext4 defaults 0 1\n")
        subprocess.run([os.path.join(self.bin, "ash"), script, "now"], check=True, env={"PATH": self.bin})
        with open(os.path.join(target, "etc", "fstab")) as f:
            self.assertEqual(f.read(), "/dev/x / ext4 defaults 0 1\n")

    def swap_run(self, partname="PERCH-SWAP", ptype=None, fstype="swap", removable=0, dtype="MMC", disk="mmcblk0",
                 active=False):
        """Runs the live system's swap.sh on a fake sysfs with fake blkid and swapon: returns the tool calls."""
        run2 = self.fragment_run(False)
        with open(os.path.join(run2, "run", "perch", "swap.sh")) as f:
            script = f.read()
        self.add_disk(disk, "platform/mmc/mmc0" if disk.startswith("mmc") else "pci/ata", 65536,
                      ((4, 2048, 2048),), dtype=dtype, removable=removable, gpt=False)
        pname = disk + ("p4" if disk[-1].isdigit() else "4")
        self.write(os.path.join(self.devices, "platform/mmc/mmc0" if disk.startswith("mmc") else "pci/ata",
                                "block", disk, pname, "uevent"), "PARTNAME=%s\n" % partname)
        fakebin, calls = os.path.join(self.tmp, "fakebin"), os.path.join(self.tmp, "calls")
        os.makedirs(fakebin)
        self.write(os.path.join(self.tmp, "ptype"), (ptype or self.SWAP_TYPE).upper() + "\n")
        self.write(os.path.join(self.tmp, "fstype"), fstype + "\n")
        self.write(os.path.join(fakebin, "blkid"), '#!/bin/sh\ncase "$*" in *PART_ENTRY_TYPE*) cat %s/ptype;; *TYPE*) cat %s/fstype;; esac\n'
                   % (self.tmp, self.tmp))
        for name in ("swapon", "mkswap"):
            self.write(os.path.join(fakebin, name), '#!/bin/sh\necho "%s $*" >> %s\n' % (name, calls))
        for name in ("blkid", "swapon", "mkswap"):
            os.chmod(os.path.join(fakebin, name), 0o755)
        devdir = os.path.join(self.tmp, "devnodes")
        os.makedirs(devdir)
        self.write(os.path.join(devdir, pname), "")
        self.write(os.path.join(self.tmp, "swaps"),
                   "Filename Type Size Used Priority\n" + ("%s/%s partition 1 0 10\n" % (devdir, pname) if active else ""))
        body = script.replace("/sys/class/block", self.sys).replace("/dev/kmsg", os.path.join(self.tmp, "kmsg")) \
            .replace("/dev/$n", devdir + "/$n").replace("/proc/swaps", os.path.join(self.tmp, "swaps")) \
            .replace('[ -b "$dev" ]', '[ -e "$dev" ]')
        self.write(os.path.join(self.tmp, "swap.sh"), body)
        r = subprocess.run(["/bin/sh", os.path.join(self.tmp, "swap.sh")], capture_output=True, text=True,
                           env={"PATH": fakebin + ":/usr/bin:/bin"})
        self.assertEqual(r.returncode, 0, r.stderr)
        if not os.path.exists(calls):
            return []
        with open(calls) as f:
            return [x.replace(devdir, "DEV") for x in f.read().splitlines()]

    def test_swap_sh_turns_on_the_internal_swap_partition_at_a_low_priority_and_never_makes_it(self):
        self.assertEqual(self.swap_run(), ["swapon -p 10 DEV/mmcblk0p4"])

    def test_swap_sh_does_nothing_for_anything_else(self):
        for label, kw in (("another name", dict(partname="other")),
                          ("another type", dict(ptype="ebd0a0a2-b9e5-4433-87c0-68b6b72699c7")),
                          ("no swap signature", dict(fstype="")),
                          ("a swap signature of nothing swap", dict(fstype="ext4")),
                          ("a removable disk", dict(removable=1)),
                          ("an SD card", dict(dtype="SD")),
                          ("already on", dict(active=True))):
            with self.subTest(label):
                self.tearDown_fake()
                self.assertEqual(self.swap_run(**kw), [])

    def tearDown_fake(self):
        for d in ("fakebin", "devnodes", "fake-run", "fake-root", "sys", "calls", "kmsg"):
            path = os.path.join(self.tmp, d)
            if os.path.isdir(path):
                shutil.rmtree(path)
            elif os.path.exists(path):
                os.remove(path)
        os.makedirs(self.sys)
        os.makedirs(self.devices, exist_ok=True)

    def test_the_fragment_starts_swap_sh_after_zram_in_its_own_unit(self):
        run2 = self.fragment_run(False)
        for _ in range(100):
            if os.path.lexists(os.path.join(run2, "run", "systemd", "system", "sysinit.target.wants", "perch-swap.service")):
                break
            time.sleep(0.1)
        with open(os.path.join(run2, "run", "systemd", "system", "perch-swap.service")) as f:
            text = f.read()
        self.assertIn("After=perch-zram.service", text)
        self.assertIn("DefaultDependencies=no", text)   # else it would be ordered both before and after sysinit.target
        self.assertIn("ExecStart=-/bin/sh ", text)
        self.assertIn("swap.sh wait", text)
        self.assertNotIn("Type=oneshot", text)   # a minute of waiting for a disk that is not there delays no boot

    # ---------------------------------------------------------------- ARGS
    @unittest.skipUnless(busybox_runs(), "BusyBox does not run here")
    def test_the_option_goes_before_the_dashes(self):
        cases = {
            "quiet ---": "quiet %s ---" % UB_ARG,
            "--- quiet": "%s --- quiet" % UB_ARG,
            "quiet --- splash": "quiet %s --- splash" % UB_ARG,
            "quiet": "quiet %s" % UB_ARG,
            "": UB_ARG,
        }
        for args, want in cases.items():
            with self.subTest(args=args):
                out = self.ash("ub_args '%s'\n" % args)
                self.assertEqual(out.strip(), want)

    # ---------------------------------------------------------------- the question
    @unittest.skipUnless(busybox_runs() and CGPT, "BusyBox does not run here or cgpt is not installed")
    def test_yes_appends_the_archive_and_changes_args(self):
        self.internal_world()
        body = ('INITRD="%s"; ARGS="quiet ---"; UB_MIN_GAP=1000000\n'
                'ub_offer ""; echo "rc $?"; echo "args $ARGS"; echo "initrd $INITRD"\n') % self.initrd
        out = self.ash(body, stdin="yes\n", env={"UB_MIN_GAP": "1000000"}).splitlines()
        self.assertIn("Install Ubuntu into the free space of /dev/mmcblk0 (0 GiB)? Its installer cannot choose "
                      "this disk by itself here. Nothing already on the disk is changed.", out)
        self.assertIn("rc 0", out)
        self.assertIn("args quiet nopersistent %s ---" % UB_ARG, out)
        initrd = os.path.join(self.run_dir, "installer.initrd")
        self.assertIn("initrd " + initrd, out)
        with open(initrd, "rb") as f:
            data = f.read()
        with open(self.initrd, "rb") as f:
            original = f.read()
        self.assertTrue(data.startswith(original))
        gz = data[len(original):]
        entries = cpio_entries(gzip.decompress(gz))
        self.assertEqual(sorted(entries), ["perch-ubuntu", "perch-ubuntu/autoinstall.yaml", "perch-ubuntu/target-watch.sh"])
        self.assertEqual(entries["perch-ubuntu"][0] & 0o170000, 0o040000)   # a directory
        with open(os.path.join(self.run_dir, "ubuntu", "perch-ubuntu", "autoinstall.yaml"), "rb") as f:
            self.assertEqual(entries["perch-ubuntu/autoinstall.yaml"][1], f.read())

    @unittest.skipUnless(busybox_runs() and CGPT, "BusyBox does not run here or cgpt is not installed")
    def test_enter_or_anything_else_starts_ubuntu_without_it(self):
        self.internal_world()
        body = ('INITRD="%s"; ARGS="quiet ---"; UB_MIN_GAP=1000000\n'
                'ub_offer ""; echo "args $ARGS"\n') % self.initrd
        for answer in ("", "no", "Yes"):
            with self.subTest(answer=answer):
                out = self.ash(body, stdin=answer + "\n", env={"UB_MIN_GAP": "1000000"}).splitlines()
                # the answer is not echoed in the test: its line carries the message after the prompt
                self.assertTrue(any(l.endswith("Ubuntu starts without this.") for l in out), out)
                self.assertIn("args quiet nopersistent ---", out)
        self.assertFalse(os.path.exists(os.path.join(self.run_dir, "installer.initrd")))

    @unittest.skipUnless(busybox_runs() and CGPT, "BusyBox does not run here or cgpt is not installed")
    def test_letter_p_asks_nothing(self):
        self.internal_world()
        body = ('INITRD="%s"; ARGS="quiet ---"; UB_MIN_GAP=1000000\n'
                'ub_offer p; echo "args $ARGS"\n') % self.initrd
        out = self.ash(body, stdin="yes\n", env={"UB_MIN_GAP": "1000000"}).splitlines()
        self.assertEqual(out, ["args quiet nopersistent ---"])

    @unittest.skipUnless(busybox_runs() and CGPT, "BusyBox does not run here or cgpt is not installed")
    def test_no_gap_prints_one_line_and_does_not_ask(self):
        self.internal_world()
        body = 'INITRD="%s"; ARGS="quiet ---"\nub_offer ""; echo "args $ARGS"\n' % self.initrd
        out = self.ash(body, stdin="yes\n").splitlines()
        self.assertEqual(len(out), 2, out)
        self.assertIn("will not be able to use the internal disk (it needs 12 GiB of unpartitioned space)", out[0])
        self.assertEqual(out[1], "args quiet nopersistent ---")

    @unittest.skipUnless(busybox_runs() and CGPT, "BusyBox does not run here or cgpt is not installed")
    def test_the_option_is_in_the_edit_prompt_and_the_handover_summary(self):
        self.internal_world()
        self.write(os.path.join(self.run_dir, "e", "1"),
                   "KIND=grub\nKERNEL=/mnt/sda4/casper/vmlinuz\nINITRD=%s\nDTB=\nARGS='quiet ---'\n"
                   "TITLE=Ubuntu\nKEY=iso\nGPTNAME=PERCH-ISO\nROOTP=sda4\n" % self.initrd)
        body = ('log() { :; }; installer_additions() { :; }; unpack_kernel() { KERNEL=$RUN/u.Image; }\n'
                'log_capture() { :; }; choose_dtb() { :; }; wifi_status() { echo absent; }\n'
                'release_all() { :; }; autolog_release() { :; }; kexec() { :; }\n'
                'UB_MIN_GAP=1000000\n'
                'boot_entry 1 e; echo "rc $?"\n')
        out = self.ash(body, stdin="yes\n\n", env={"UB_MIN_GAP": "1000000"}).splitlines()
        shown = [l for l in out if l.startswith("  ") and UB_ARG in l]
        self.assertEqual(len(shown), 2, out)   # the edit prompt's line, and the summary's "args" line
        self.assertIn("rc 1", out)             # the stubbed kexec is not a kexec -e: boot_entry returns 1
        self.assertIn("  args    quiet nopersistent %s ---" % UB_ARG, out)

    @unittest.skipUnless(busybox_runs(), "BusyBox does not run here")
    def test_eMMC_scale_offsets_past_4_GiB_are_exact(self):
        # a 30 GiB disk with a 10 GiB partition from 1 MiB: the gap starts past 4 GiB (8388608 sectors)
        self.assertEqual(self.ash('printf "1 2048 20971520\\n" | ub_gap 62914560\n').strip(),
                         "%d %d" % (20973568, 62912512 - 20973568))
        text = self.ash('ub_autoinstall mmcblk0 20973568 %d 1:2048:20971520:fe3a2a5d-4f32-41a7-b725-accc3285a309\n' % (62912512 - 20973568))
        self.assertIn("offset: %d, size: %d" % (20973568 * 512, (62912512 - 20973568) * 512), text)
        self.assertIn("offset: 1048576, size: %d" % (20971520 * 512), text)

    @unittest.skipUnless(busybox_runs() and CGPT, "BusyBox does not run here or cgpt is not installed")
    def test_a_system_kernel_is_not_asked_about(self):
        self.internal_world()
        self.write(os.path.join(self.run_dir, "e", "1"),
                   "KIND=grub\nKERNEL=/mnt/sda4/vmlinuz\nINITRD=%s\nDTB=\nARGS='quiet ---'\n"
                   "TITLE=Debian\nKEY=iso\nGPTNAME=PERCH-ISO\nROOTP=sda4\n" % self.initrd)
        body = ('log() { :; }; installer_additions() { :; }; unpack_kernel() { KERNEL=$RUN/u.Image; }\n'
                'log_capture() { :; }; choose_dtb() { :; }; wifi_status() { echo absent; }\n'
                'release_all() { :; }; autolog_release() { :; }; kexec() { :; }\n'
                'boot_entry 1 ""; echo "rc $?"\n')
        out = self.ash(body, stdin="yes\n", env={"UB_MIN_GAP": "1000000"}).splitlines()
        self.assertFalse([l for l in out if "Ubuntu" in l or "subiquity" in l], out)
        self.assertIn("rc 1", out)

    @unittest.skipUnless(busybox_runs(), "BusyBox does not run here")
    def test_nopersistent_is_added_before_the_separator_and_only_once(self):
        # casper makes a "writable" partition of the free space of its media's disk unless told not to
        cases = {
            "quiet splash ---": "quiet splash nopersistent ---",
            "--- quiet splash": "nopersistent --- quiet splash",
            "quiet": "quiet nopersistent",
            "": "nopersistent",
            "quiet persistent ---": "quiet persistent ---",
            "quiet nopersistent ---": "quiet nopersistent ---",
        }
        for args, want in cases.items():
            self.assertEqual(self.ash("ub_nopersistent '%s'\n" % args).strip(), want, args)

    # ---------------------------------------------------------------- casper's fragment
    def test_casper_fragment_copies_the_file_and_sets_the_systemd_environment(self):
        with open(os.path.join(ROOT, "initramfs", "casper", "zz-perch-modules")) as f:
            fragment = f.read()
        # sourced by /init: it must not exit or stop on an error (the zram script inside the here-document may)
        sourced = re.sub(r"<<'(\w+)'.*?\n\1\n", "", fragment, flags=re.S)
        self.assertNotIn("exit", sourced)
        self.assertNotIn("set -e", sourced)
        src = os.path.join(self.tmp, "fake-root")
        run2 = os.path.join(self.tmp, "fake-run")
        modules = os.path.join(self.tmp, "modules")
        self.write(os.path.join(src, "perch-ubuntu", "autoinstall.yaml"), "version: 1\n")
        self.write(modules, "e1000\n")
        os.makedirs(os.path.join(run2, "run", "initramfs"))   # what /init makes once it has mounted /run
        body = fragment.replace("/conf/modules", modules) \
            .replace("/perch-ubuntu/", src + "/perch-ubuntu/") \
            .replace("/run/", run2 + "/run/")
        self.write(os.path.join(self.tmp, "fragment.sh"), body)
        env = {"PATH": self.bin}
        r = subprocess.run([os.path.join(self.bin, "ash"), "-c", '. "%s/fragment.sh"; echo "status $?"'
                            % self.tmp], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("status 0", r.stdout)
        for _ in range(100):   # a background shell does the copy
            if os.path.exists(os.path.join(run2, "run", "systemd", "system.conf.d", "90-perch.conf")):
                break
            time.sleep(0.1)
        with open(os.path.join(run2, "run", "perch", "autoinstall.yaml")) as f:
            self.assertEqual(f.read(), "version: 1\n")
        with open(os.path.join(run2, "run", "systemd", "system.conf.d", "90-perch.conf")) as f:
            self.assertEqual(f.read(), '[Manager]\nDefaultEnvironment="FK_MACHINE=linux,dummy-virt"\n')
        with open(modules) as f:
            self.assertIn("mt6358-regulator", f.read())

    def fragment_run(self, with_file):
        """Runs the casper fragment on fake /run and /perch-ubuntu; returns the fake /run's parent."""
        with open(os.path.join(ROOT, "initramfs", "casper", "zz-perch-modules")) as f:
            fragment = f.read()
        src = os.path.join(self.tmp, "fake-root") if with_file else os.path.join(self.tmp, "absent")
        run2 = os.path.join(self.tmp, "fake-run")
        if with_file:
            self.write(os.path.join(src, "perch-ubuntu", "autoinstall.yaml"), "version: 1\n")
        os.makedirs(os.path.join(run2, "run", "initramfs"))
        body = fragment.replace("/conf/modules", os.path.join(self.tmp, "modules")) \
            .replace("/perch-ubuntu/", src + "/perch-ubuntu/") \
            .replace("/run/", run2 + "/run/")
        self.write(os.path.join(self.tmp, "fragment.sh"), body)
        r = subprocess.run([os.path.join(self.bin, "ash"), "-c", '. "%s/fragment.sh"; echo "status $?"'
                            % self.tmp], capture_output=True, text=True, env={"PATH": self.bin})
        self.assertIn("status 0", r.stdout)
        unit = os.path.join(run2, "run", "systemd", "system", "sysinit.target.wants", "perch-zram.service")
        for _ in range(100):
            if os.path.lexists(unit):
                break
            time.sleep(0.1)
        return run2

    def test_casper_fragment_without_the_autoinstall_file_only_adds_the_swap(self):
        run2 = self.fragment_run(False)
        self.assertFalse(os.path.exists(os.path.join(run2, "run", "perch", "autoinstall.yaml")))
        self.assertFalse(os.path.exists(os.path.join(run2, "run", "systemd", "system.conf.d", "90-perch.conf")))
        unit = os.path.join(run2, "run", "systemd", "system", "sysinit.target.wants", "perch-zram.service")
        self.assertTrue(os.path.islink(unit))
        with open(os.path.join(run2, "run", "systemd", "system", "perch-zram.service")) as f:
            text = f.read()
        self.assertIn("ExecStart=-/bin/sh ", text)   # the minus: a failure does not fail the unit
        self.assertTrue(os.path.exists(os.path.join(run2, "run", "perch", "zram.sh")))

    def zram_run(self, tools, meminfo="MemTotal:        3800000 kB\n"):
        """Runs the zram script on a fake /sys and /proc with the given tool scripts; returns (calls, sysfs dir)."""
        run2 = self.fragment_run(False)
        with open(os.path.join(run2, "run", "perch", "zram.sh")) as f:
            script = f.read()
        sysdir = os.path.join(self.tmp, "sys")
        calls = os.path.join(self.tmp, "calls")
        fakebin = os.path.join(self.tmp, "fakebin")
        os.makedirs(fakebin)
        for name, rc in tools.items():
            self.write(os.path.join(fakebin, name), '#!/bin/sh\necho "%s $*" >> %s\nexit %d\n' % (name, calls, rc))
            os.chmod(os.path.join(fakebin, name), 0o755)
        self.write(os.path.join(self.tmp, "meminfo"), meminfo)
        os.makedirs(os.path.join(sysdir, "block", "zram0"))
        for f in ("disksize", "comp_algorithm"):
            self.write(os.path.join(sysdir, "block", "zram0", f), "")
        body = script.replace("/sys/", sysdir + "/").replace("/proc/meminfo", os.path.join(self.tmp, "meminfo")) \
            .replace("/dev/zram0", "ZRAM0").replace("/dev/kmsg", os.path.join(self.tmp, "kmsg"))
        self.write(os.path.join(self.tmp, "zram.sh"), body)
        # the host's sh, as in the live system (BusyBox's ash would run its own applets before the fakes)
        r = subprocess.run(["/bin/sh", os.path.join(self.tmp, "zram.sh")],
                           env={"PATH": fakebin + ":/usr/bin:/bin"}, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)   # always: a failure must not fail the unit or the boot
        out = []
        if os.path.exists(calls):
            with open(calls) as f:
                out = f.read().splitlines()
        return out, sysdir

    def test_zram_script_makes_swap_as_big_as_the_memory(self):
        calls, sysdir = self.zram_run({"modprobe": 0, "mkswap": 0, "swapon": 0, "sysctl": 0})
        self.assertEqual(calls[0], "modprobe zram")
        self.assertEqual(calls[1], "mkswap -L perch-zram ZRAM0")
        self.assertEqual(calls[2], "swapon -p 100 ZRAM0")
        with open(os.path.join(sysdir, "block", "zram0", "disksize")) as f:
            self.assertEqual(f.read().strip(), "3800000K")

    def test_zram_script_fails_harmlessly_without_the_module(self):
        calls, sysdir = self.zram_run({"modprobe": 1, "mkswap": 0, "swapon": 0})
        self.assertEqual(calls, ["modprobe zram"])   # nothing else was tried
        with open(os.path.join(sysdir, "block", "zram0", "disksize")) as f:
            self.assertEqual(f.read(), "")

    def test_zram_script_fails_harmlessly_when_mkswap_fails(self):
        calls, _ = self.zram_run({"modprobe": 0, "mkswap": 1, "swapon": 0})
        self.assertNotIn("swapon -p 100 ZRAM0", calls)


if __name__ == "__main__":
    unittest.main()
