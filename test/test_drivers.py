# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""perch/dtcheck.py: does Perch's kernel have a driver for everything between each Chromebook's device
tree and its storage, USB, keyboard and display?

The last tests check the kernel that was built (build/kernel/perch/dist); they are skipped when none
was. Build one with "python3 -m perch.mainline".

Run from the project root:  python3 -m unittest discover -s test -p test_drivers.py
"""

import os
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from perch import dtcheck  # noqa: E402

DIST = os.path.join(ROOT, "build", "kernel", "perch", "dist")

# a laptop with an eMMC and its PHY, a USB controller behind a wrapper, the EC on SPI, and a panel
# behind a bridge
SOURCE = r"""
/dts-v1/;
/ {
	compatible = "google,test", "vendor,soc";
	#address-cells = <1>;
	#size-cells = <0>;
	clk: clock { compatible = "vendor,clk"; #clock-cells = <1>; };
	grf: grf { compatible = "vendor,grf", "syscon"; };
	other: other { compatible = "vendor,other-clk", "syscon"; #clock-cells = <0>; };
	phy: phy { compatible = "vendor,emmc-phy"; #phy-cells = <0>; rockchip,grf = <&grf>; };
	mmc { compatible = "vendor,sdhci"; bus-width = <8>; phys = <&phy>; clocks = <&clk 1>; };
	sdio { compatible = "vendor,wifi-mmc"; bus-width = <4>; cap-sdio-irq; vmmc-supply = <&clk>; };
	mfd { compatible = "vendor,mfd", "simple-mfd"; usb { compatible = "vendor,dwc3"; clocks = <&other>; }; };
	spi { compatible = "vendor,spi"; #address-cells = <1>; #size-cells = <0>;
		ec@0 { compatible = "google,cros-ec-spi"; reg = <0>; };
	};
	bridge { compatible = "analogix,anx7625";
		port { b: endpoint { remote-endpoint = <&d>; }; p: endpoint2 { remote-endpoint = <&q>; }; };
	};
	dsi { compatible = "vendor,dsi"; port { d: endpoint { remote-endpoint = <&b>; }; }; };
	panel { compatible = "vendor,panel"; port { q: endpoint { remote-endpoint = <&p>; }; }; };
	off { compatible = "vendor,off-dwc3"; status = "disabled"; };
};
"""

EVERYTHING = {"vendor,clk", "vendor,emmc-phy", "vendor,sdhci", "vendor,dwc3", "vendor,spi", "google,cros-ec-spi",
              "analogix,anx7625", "vendor,dsi", "vendor,panel", "vendor,other-clk"}


class MatchTableTest(unittest.TestCase):
    def entry(self, compatible, name=b""):
        return name.ljust(32, b"\0") + bytes(32) + compatible.ljust(128, b"\0") + b"\x01" * 8

    def test_reads_compatibles_out_of_match_tables_only(self):
        image = (b"\x07" * 100 + self.entry(b"vendor,a") + self.entry(b"vendor,b") + bytes(200)
                 + b"vendor,only-a-string\0" + b"\x07" * 50 + self.entry(b"vendor,c")[:-8] + bytes(208))
        self.assertEqual(dtcheck.of_compatibles(image), {"vendor,a", "vendor,b", "vendor,c"})


@unittest.skipUnless(shutil.which("dtc"), "dtc is not installed")
class PathTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dtb = subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb"], input=SOURCE.encode(),
                                 capture_output=True, check=True).stdout

    def missing(self, drop=(), name="test.dtb"):
        _counts, missing = dtcheck.check_tree(self.dtb, name, EVERYTHING - set(drop), {})
        return sorted({(m[0], m[1]) for m in missing})

    def test_nothing_is_missing_with_every_driver(self):
        counts, missing = dtcheck.check_tree(self.dtb, "test.dtb", EVERYTHING, {})
        self.assertEqual(missing, [])
        self.assertEqual(set(counts), set(dtcheck.PATHS))
        self.assertTrue(all(counts.values()))

    def test_a_missing_provider_or_bus_is_found_on_its_path(self):
        self.assertEqual(self.missing(drop=["vendor,emmc-phy"]), [("storage", "vendor,emmc-phy")])
        self.assertEqual(self.missing(drop=["vendor,spi"]), [("ec", "vendor,spi")])
        self.assertEqual(self.missing(drop=["vendor,dsi"]), [("display", "vendor,dsi")])

    def test_syscon_read_as_registers_needs_no_driver_but_its_clocks_do(self):
        # grf: only read through rockchip,grf. other: a syscon that is also a clock controller
        self.assertEqual(self.missing(drop=["vendor,other-clk"]), [("usb", "vendor,other-clk")])

    def test_wifi_and_disabled_hosts_are_not_followed(self):
        self.assertNotIn("vendor,wifi-mmc", [c for _p, c in self.missing()])
        self.assertNotIn("vendor,off-dwc3", [c for _p, c in self.missing()])


@unittest.skipUnless(os.path.exists(os.path.join(DIST, "Image")), "Perch's kernel has not been built")
class BuiltKernelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = dtcheck.check_build(DIST)

    def test_every_tree_has_all_four_paths(self):
        self.assertEqual(len(self.results), len(dtcheck.trees(os.path.join(DIST, "dtb"))))
        self.assertGreater(len(self.results), 100)
        for name, counts, _missing in self.results:
            for path in dtcheck.PATHS:
                self.assertGreater(counts[path], 2, "%s: %s" % (name, path))

    def test_nothing_is_missing_but_the_known_gaps(self):
        gaps = [line for line in dtcheck.report(self.results) if line.startswith("MISSING")]
        self.assertEqual(gaps, [], "\n".join(gaps))

    def test_the_boards_without_a_picture_are_these(self):
        dark = {name for name, _c, missing in self.results for m in missing
                if m[0] == "display" and m[4] and "no picture" in m[4]}
        self.assertEqual(sorted(n.split("-sku")[0] for n in dark),
                         ["mt8186-corsola-starmie", "rk3399-gru-scarlet-dumo.dtb", "rk3399-gru-scarlet-inx.dtb",
                          "rk3399-gru-scarlet-kd.dtb"])


if __name__ == "__main__":
    unittest.main()
