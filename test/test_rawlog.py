# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""The raw log area of an installed Perch: what init's save_raw_log writes, "perch install --logs"
must read. Runs init's function under BusyBox ash against a file standing in for the partition.

Run from the project root:  python3 -m unittest discover -s test -p test_rawlog.py
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from perch import install  # noqa: E402

BUSYBOX = os.path.join(ROOT, "build", "pkgs", "busybox-static", "usr", "bin", "busybox")


def busybox_runs():
    try:
        return subprocess.run([BUSYBOX, "true"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class FilePartition:
    """What install.read_logs() needs of a disk: one partition, backed by a file."""

    def __init__(self, path):
        self.path, self.size = path, os.path.getsize(path)

    def read(self, _slot, offset, length):
        with open(self.path, "rb") as f:
            f.seek(offset)
            return f.read(length)


@unittest.skipUnless(busybox_runs(), "BusyBox does not run here")
class RawLogTest(unittest.TestCase):
    def test_written_by_init_read_by_install(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        bindir, run = os.path.join(tmp, "bin"), os.path.join(tmp, "run")
        os.mkdir(bindir)
        os.mkdir(run)
        for applet in subprocess.run([BUSYBOX, "--list"], capture_output=True, text=True,
                                     check=True).stdout.split():
            os.symlink(BUSYBOX, os.path.join(bindir, applet))
        part = os.path.join(tmp, "partition")
        with open(part, "wb") as f:
            f.truncate(8 << 20)
        script = ('PERCH_SOURCE_ONLY=1; PERCH_RUN="$1"; PERCH_LIB="$2/initramfs"\n'
                  '. "$2/initramfs/init"\n'
                  'diag() { echo "a diagnosis"; }; dmesg() { echo "kernel messages"; }\n'
                  'echo "menu ready" > "$LOG"\n'
                  'OWN_PART="..$3"; LOG_START=$(( (8 * 1048576) / 512 - LOG_SECTORS ))\n'
                  'save_raw_log\n')
        r = subprocess.run([os.path.join(bindir, "ash"), "-c", script, "s", run, ROOT, part],
                           capture_output=True, text=True, timeout=200, env={"PATH": bindir})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.path.getsize(part), 8 << 20)
        slot = FilePartition(part)
        head = slot.read(None, slot.size - install.LOG_BYTES, 1024)
        self.assertRegex(head[:32], rb"^PERCHLOG1\n[0-9]+\n")
        self.assertEqual(head[512:514], b"\x1f\x8b")  # the archive starts in the second sector
        found = install.read_logs(slot, slot)
        self.assertEqual(found["perch.log"].splitlines()[-1], b"menu ready")
        self.assertEqual(found["diag"], b"a diagnosis\n")


if __name__ == "__main__":
    unittest.main()
