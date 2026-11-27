# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""init's choice of a kernel partition's FIT configuration: by the device tree's compatible, never by
position. Runs the functions of initramfs/init under BusyBox ash (skipped when it cannot run here or
dtc / mkimage / fdtget are missing).

Run from the project root:  python3 -m unittest discover -s test -p test_fit.py
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from perch import image  # noqa: E402

BUSYBOX = os.path.join(ROOT, "build", "pkgs", "busybox-static", "usr", "bin", "busybox")
TOOLS = ("dtc", "mkimage", "fdtget")


def busybox_runs():
    try:
        return subprocess.run([BUSYBOX, "true"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@unittest.skipUnless(busybox_runs() and all(shutil.which(t) for t in TOOLS), "needs BusyBox, dtc, mkimage")
class FitChoiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # BusyBox applets by name, as in the initramfs; the host's device tree tools beside them
        self.bin = os.path.join(self.tmp, "bin")
        os.mkdir(self.bin)
        for applet in subprocess.run([BUSYBOX, "--list"], capture_output=True, text=True,
                                     check=True).stdout.split():
            os.symlink(BUSYBOX, os.path.join(self.bin, applet))
        for tool in ("fdtget", "fdtput", "dtc"):
            os.symlink(shutil.which(tool), os.path.join(self.bin, tool))

    def fit(self, *boards):
        """A FIT with one configuration per board, in the given order."""
        kernel = os.path.join(self.tmp, "kernel")
        with open(kernel, "wb") as f:
            f.write(b"not a real kernel" * 64)
        dtbs = []
        for i, compat in enumerate(boards):
            dts = os.path.join(self.tmp, "b%d.dts" % i)
            with open(dts, "w") as f:
                f.write('/dts-v1/;\n/ { compatible = %s; };\n' % ", ".join('"%s"' % c for c in compat))
            dtb = dts[:-1] + "b"
            subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", dtb, dts], check=True)
            dtbs.append(("tree-%d" % i, dtb))
        its = os.path.join(self.tmp, "t.its")
        image.write_its(its, kernel, "none", None, dtbs, "test")
        return image.make_fit(its, os.path.join(self.tmp, "t.itb"))

    def choose(self, fit, board):
        compat = os.path.join(self.tmp, "compatible")
        with open(compat, "wb") as f:
            f.write(b"".join(c.encode() + b"\0" for c in board))
        run = os.path.join(self.tmp, "run")
        os.makedirs(run, exist_ok=True)
        script = ('PERCH_SOURCE_ONLY=1; PERCH_RUN="$1"; PERCH_LIB="$2/initramfs"; PERCH_COMPAT_FILE="$3"\n'
                  '. "$2/initramfs/init"\n'
                  'fit_walk "$4"\n'
                  'if fit_board_config "$4"; then echo "$CONF"; else echo none; fi\n')
        r = subprocess.run([os.path.join(self.bin, "ash"), "-c", script, "t", run, ROOT, compat, fit],
                           capture_output=True, text=True, timeout=200, env={"PATH": self.bin})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip().splitlines()[-1]

    def test_picks_this_board_not_the_first_configuration(self):
        fit = self.fit(["google,elm", "mediatek,mt8173"], ["google,krane", "mediatek,mt8183"],
                       ["google,kappa", "mediatek,mt8183"])
        self.assertEqual(self.choose(fit, ["google,kappa", "mediatek,mt8183"]), "conf-3")

    def test_prefers_the_most_specific_compatible(self):
        fit = self.fit(["google,krane", "mediatek,mt8183"],
                       ["google,krane-sku176", "google,krane", "mediatek,mt8183"])
        self.assertEqual(self.choose(fit, ["google,krane-sku176", "google,krane", "mediatek,mt8183"]),
                         "conf-2")

    def test_same_chip_is_not_the_same_board(self):
        fit = self.fit(["google,krane", "mediatek,mt8183"])
        self.assertEqual(self.choose(fit, ["google,kappa", "mediatek,mt8183"]), "none")


if __name__ == "__main__":
    unittest.main()
