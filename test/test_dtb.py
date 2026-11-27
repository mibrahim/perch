# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Tests for initramfs/dtb.sh (board_compats, dtb_rank, merge_firmware_dtb), run under BusyBox ash
and under /bin/sh, with the device-tree-compiler tools fdtget and fdtput.

Every test writes its own small .dts sources, compiles them with dtc, runs the functions through
`. initramfs/dtb.sh; ...` and checks the results with fdtget on the host. Nothing needs root or the
network. The BusyBox variant is skipped when the BusyBox binary cannot run here.

Run from the project root:  python3 -m unittest discover -s test -p test_dtb.py
"""

import filecmp
import hashlib
import os
import random
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DTB_SH = os.path.join(ROOT, "initramfs", "dtb.sh")
BUSYBOX = os.path.join(ROOT, "build", "pkgs", "busybox-static", "usr", "bin", "busybox")

BIG_LEN = 65536  # bytes in the large property: checks that long byte lists go through intact


def _busybox_runs():
    if not os.access(BUSYBOX, os.X_OK):
        return False
    try:
        r = subprocess.run([BUSYBOX, "ash", "-c", "echo ok"], capture_output=True, text=True, timeout=60)
    except OSError:
        return False
    return r.returncode == 0 and r.stdout.strip() == "ok"


BUSYBOX_OK = _busybox_runs()


def shells():
    """(name, argv prefix) for each shell the functions must work under."""
    found = []
    if BUSYBOX_OK:
        found.append(("busybox-ash", [BUSYBOX, "ash"]))
    found.append(("sh", ["/bin/sh"]))
    return found


def _big_bytes():
    rnd = random.Random(1234)
    return bytes(rnd.randrange(256) for _ in range(BIG_LEN))


BIG = _big_bytes()

FW_DTS = """/dts-v1/;
/ {
	#address-cells = <2>;
	#size-cells = <2>;
	compatible = "fw,board", "mediatek,mt8183";
	fw-root-only {
		value = <1>;
	};
	memory@40000000 {
		device_type = "memory";
		reg = <0x0 0x40000000 0x0 0x80000000>;
	};
	memory@100000000 {
		device_type = "memory";
		reg = <0x1 0x0 0x0 0x40000000>;
	};
	reserved-memory {
		#address-cells = <2>;
		#size-cells = <2>;
		ranges;
		fw-rmem-note = "from fw";
		ramoops@ffedb000 {
			compatible = "ramoops";
			reg = <0x0 0xffedb000 0x0 0x100000>;
			record-size = <0x20000>;
			console-size = <0x20000>;
			phandle = <0x7f>;
		};
		nomap@1000 {
			reg = <0x0 0x1000 0x0 0x1000>;
			no-map;
			linux,phandle = <0x55>;
		};
	};
	firmware {
		coreboot {
			compatible = "coreboot";
			version = "24.02";
			cells = <1 2 3>;
			flags;
			blob = [00 ff 10 20 00];
			strs = "one", "two";
			big = [BIG_HEX];
			child@1 {
				x = <0x11223344>;
				deep {
					y = "a", "b";
					empty;
				};
			};
		};
	};
};
""".replace("BIG_HEX", " ".join(f"{b:02x}" for b in BIG))

# Firmware without memory, reserved-memory or /firmware: merging must change nothing.
FW_BARE_DTS = """/dts-v1/;
/ {
	compatible = "fw,bare";
	other {
		value = <2>;
	};
};
"""

OWN_DTS = """/dts-v1/;
/ {
	#address-cells = <2>;
	#size-cells = <2>;
	compatible = "own,board", "mediatek,mt8183";
	memory@0 {
		device_type = "memory";
		reg = <0x0 0x0 0x0 0x0>;
	};
	reserved-memory {
		#address-cells = <2>;
		#size-cells = <2>;
		ranges;
		tfa_rmem: tfa@43000000 {
			reg = <0x0 0x43000000 0x0 0x40000>;
			no-map;
		};
		own_ramoops: ramoops@ffedb000 {
			compatible = "own,ramoops";
			reg = <0x0 0xffedb000 0x0 0x80000>;
			ramoops-only = "kept";
		};
	};
	soc {
		compatible = "own,soc";
		pstore-ref = <&own_ramoops>;
		display {
			memory-region = <&tfa_rmem>;
		};
	};
};
"""


def fdtget(*args):
    return subprocess.run(["fdtget", *args], capture_output=True, text=True)


def node_props(dtb, node):
    """{property name: value bytes} for one node. fdtget -t bx prints each byte as one hex token
    (without zero padding), so the tokens are parsed as hex numbers."""
    r = fdtget("-p", dtb, node)
    assert r.returncode == 0, r.stderr
    out = {}
    for name in r.stdout.split():
        v = fdtget("-t", "bx", dtb, node, name)
        assert v.returncode == 0, v.stderr
        out[name] = bytes(int(tok, 16) for tok in v.stdout.split())
    return out


def node_children(dtb, node):
    r = fdtget("-l", dtb, node)
    assert r.returncode == 0, r.stderr
    return r.stdout.split()


def walk(dtb, node):
    """{path: props} for node and all its descendants."""
    result = {node: node_props(dtb, node)}
    for child in node_children(dtb, node):
        path = f"/{child}" if node == "/" else f"{node}/{child}"
        result.update(walk(dtb, path))
    return result


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class DtbCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test_dtb_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def compile(self, name, text):
        src = os.path.join(self.tmp, name + ".dts")
        out = os.path.join(self.tmp, name + ".dtb")
        with open(src, "w") as f:
            f.write(text)
        r = subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", out, src],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return out

    def run_sh(self, argv, body, compat_file=None):
        env = dict(os.environ)
        if compat_file is not None:
            env["PERCH_COMPAT_FILE"] = compat_file
        script = f'. {shlex.quote(DTB_SH)} || exit 99\n{body}\n'
        return subprocess.run(argv + ["-c", script], capture_output=True, text=True, env=env,
                              cwd=ROOT, timeout=300)

    def merge(self, argv, own, fw, out):
        return self.run_sh(argv, f"merge_firmware_dtb {shlex.quote(own)} {shlex.quote(fw)} "
                                 f"{shlex.quote(out)}")


class SourceTest(DtbCase):
    def test_sourcing_prints_nothing(self):
        for name, argv in shells():
            with self.subTest(shell=name):
                r = self.run_sh(argv, "true")
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))


class BusyBoxTest(DtbCase):
    def test_busybox_ash_runs(self):
        if not BUSYBOX_OK:
            self.skipTest(f"cannot run {BUSYBOX}; the BusyBox ash variants are not exercised")
        r = self.run_sh([BUSYBOX, "ash"], 'fdtget -h >/dev/null 2>&1; echo "$?"')
        self.assertEqual(r.stdout.strip(), "0")


class BoardCompatsTest(DtbCase):
    def test_nul_separated_file(self):
        path = os.path.join(self.tmp, "compat")
        with open(path, "wb") as f:
            f.write(b"google,krane-sku1\0google,krane\0mediatek,mt8183\0")
        for name, argv in shells():
            with self.subTest(shell=name):
                r = self.run_sh(argv, "board_compats", compat_file=path)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout.split("\n"),
                                 ["google,krane-sku1", "google,krane", "mediatek,mt8183", ""])

    def test_no_trailing_nul_and_missing_file(self):
        path = os.path.join(self.tmp, "compat")
        with open(path, "wb") as f:
            f.write(b"linux,dummy-virt")
        missing = os.path.join(self.tmp, "absent")
        for name, argv in shells():
            with self.subTest(shell=name):
                r = self.run_sh(argv, "board_compats", compat_file=path)
                self.assertEqual((r.returncode, r.stdout.strip()), (0, "linux,dummy-virt"))
                r = self.run_sh(argv, "board_compats", compat_file=missing)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(r.stdout, "")


class DtbRankTest(DtbCase):
    def rank(self, argv, board, file_compat, name="cand"):
        compat_path = os.path.join(self.tmp, "compat-" + name)
        with open(compat_path, "wb") as f:
            f.write(b"".join(c.encode() + b"\0" for c in board))
        dtb = self.compile(name, '/dts-v1/;\n/ { compatible = ' +
                           ", ".join(f'"{c}"' for c in file_compat) + '; };\n')
        return self.run_sh(argv, f"dtb_rank {shlex.quote(dtb)}", compat_file=compat_path)

    def test_cases(self):
        cases = [
            # (board list, file compatible, expected index or None)
            (["google,krane", "mediatek,mt8183"], ["google,krane", "mediatek,mt8183"], 0),
            (["google,krane-sku1", "google,krane", "mediatek,mt8183"], ["google,krane"], 1),
            (["google,krane-sku1", "google,krane", "mediatek,mt8183"],
             ["google,krane", "google,krane-sku1"], 0),
            (["google,krane", "mediatek,mt8183"], ["mediatek,mt8183"], None),
            (["google,krane", "mediatek,mt8183"], ["other,board", "mediatek,mt8183"], None),
            (["google,krane", "mediatek,mt8183"], ["google,krane2"], None),
            (["google,krane-sku1", "google,krane", "mediatek,mt8183"], ["mediatek,mt8183", "x,y"],
             None),
            (["linux,dummy-virt"], ["linux,dummy-virt"], 0),
            (["linux,dummy-virt"], ["linux,other"], None),
        ]
        for name, argv in shells():
            for i, (board, fc, want) in enumerate(cases):
                with self.subTest(shell=name, case=i, board=board, file=fc):
                    r = self.rank(argv, board, fc, name=f"{name}-{i}".replace("/", "_"))
                    if want is None:
                        self.assertEqual((r.returncode, r.stdout), (1, ""), r.stderr)
                    else:
                        self.assertEqual((r.returncode, r.stdout.strip()), (0, str(want)), r.stderr)

    def test_file_without_compatible_or_missing(self):
        nocompat = self.compile("nocompat", "/dts-v1/;\n/ { model = \"x\"; };\n")
        compat_path = os.path.join(self.tmp, "compat")
        with open(compat_path, "wb") as f:
            f.write(b"linux,dummy-virt\0")
        for name, argv in shells():
            with self.subTest(shell=name):
                r = self.run_sh(argv, f"dtb_rank {shlex.quote(nocompat)}", compat_file=compat_path)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(r.stdout, "")
                r = self.run_sh(argv, f"dtb_rank {shlex.quote(self.tmp + '/absent.dtb')}",
                                compat_file=compat_path)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(r.stdout, "")


class MergeTest(DtbCase):
    def setUp(self):
        super().setUp()
        self.fw = self.compile("fw", FW_DTS)
        self.own = self.compile("own", OWN_DTS)

    def assertMergedOk(self, r):
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_full_merge(self):
        fw_before, own_before = sha256(self.fw), sha256(self.own)
        for name, argv in shells():
            with self.subTest(shell=name):
                out = os.path.join(self.tmp, f"out-{name}.dtb")
                r = self.merge(argv, self.own, self.fw, out)
                self.assertMergedOk(r)
                self.assertEqual(
                    sorted(e for e in os.listdir(self.tmp) if ".tmp." in e), [])
                # the result is a valid DTB
                self.assertEqual(subprocess.run(["dtc", "-q", "-I", "dtb", "-O", "dts", out],
                                                capture_output=True).returncode, 0)
                self.check_full(out)
        self.assertEqual(sha256(self.fw), fw_before)
        self.assertEqual(sha256(self.own), own_before)

    def check_full(self, out):
        fw, own = self.fw, self.own
        # root: memory replaced by FW's two nodes; OWN placeholder gone; other root nodes untouched
        root = node_children(out, "/")
        self.assertEqual(sorted(n for n in root if n.startswith("memory")),
                         ["memory@100000000", "memory@40000000"])
        self.assertIn("soc", root)
        self.assertNotIn("fw-root-only", root)
        self.assertNotIn("memory@0", root)
        for mem in ("memory@40000000", "memory@100000000"):
            self.assertEqual(node_props(out, "/" + mem), node_props(fw, "/" + mem))
        self.assertEqual(walk(out, "/soc"), walk(own, "/soc"))
        self.assertEqual(node_props(out, "/"), node_props(own, "/"))

        # /reserved-memory: FW's properties and children merged into OWN's
        rm = "/reserved-memory"
        rm_fw = node_props(fw, rm)
        rm_out = node_props(out, rm)
        for k, v in rm_fw.items():
            self.assertEqual(rm_out[k], v, k)
        self.assertEqual(sorted(node_children(out, rm)),
                         ["nomap@1000", "ramoops@ffedb000", "tfa@43000000"])
        # OWN-only child intact, byte for byte
        self.assertEqual(walk(out, rm + "/tfa@43000000"), walk(own, rm + "/tfa@43000000"))
        # same-named child: FW's properties overwrite, OWN-only properties stay, phandle kept
        ram_out = node_props(out, rm + "/ramoops@ffedb000")
        ram_fw = node_props(fw, rm + "/ramoops@ffedb000")
        ram_own = node_props(own, rm + "/ramoops@ffedb000")
        for k in ("compatible", "reg", "record-size", "console-size"):
            self.assertEqual(ram_out[k], ram_fw[k], k)
        self.assertEqual(ram_out["ramoops-only"], ram_own["ramoops-only"])
        self.assertEqual(ram_out["phandle"], ram_own["phandle"])
        # new child from FW: properties copied, phandle properties never copied
        nomap = node_props(out, rm + "/nomap@1000")
        self.assertEqual(nomap["reg"], node_props(fw, rm + "/nomap@1000")["reg"])
        self.assertEqual(nomap["no-map"], b"")  # empty property present
        self.assertNotIn("linux,phandle", nomap)
        self.assertNotIn("phandle", nomap)

        # /firmware: a recursive copy of FW's tree (FW has no phandles there)
        self.assertEqual(walk(out, "/firmware"), walk(fw, "/firmware"))
        self.assertEqual(node_props(out, "/firmware/coreboot")["blob"], b"\x00\xff\x10\x20\x00")
        self.assertEqual(node_props(out, "/firmware/coreboot")["strs"],
                         node_props(fw, "/firmware/coreboot")["strs"])
        self.assertEqual(node_props(out, "/firmware/coreboot")["big"], BIG)

        # OWN's phandle references still point at the same nodes
        ref_out = node_props(out, "/soc/display")["memory-region"]
        ref_own = node_props(own, "/soc/display")["memory-region"]
        self.assertEqual(ref_out, ref_own)
        self.assertEqual(node_props(out, "/soc")["pstore-ref"],
                         node_props(own, "/soc")["pstore-ref"])
        self.assertEqual(node_props(out, rm + "/tfa@43000000")["phandle"],
                         node_props(own, rm + "/tfa@43000000")["phandle"])
        self.assertEqual(node_props(out, rm + "/tfa@43000000")["phandle"],
                         node_props(out, "/soc/display")["memory-region"])

    def test_fw_without_memory_keeps_own_memory(self):
        fw = self.compile("fw_nomem", "/dts-v1/;\n/ { compatible = \"fw,x\";\n"
                                      "\treserved-memory { fw-note = \"n\"; };\n};\n")
        for name, argv in shells():
            with self.subTest(shell=name):
                out = os.path.join(self.tmp, f"out-{name}.dtb")
                self.assertMergedOk(self.merge(argv, self.own, fw, out))
                self.assertEqual(node_props(out, "/memory@0"), node_props(self.own, "/memory@0"))
                self.assertEqual(node_props(out, "/reserved-memory")["fw-note"], b"n\x00")
                self.assertEqual(walk(out, "/soc"), walk(self.own, "/soc"))

    def test_fw_without_nodes_gives_identical_copy(self):
        fw = self.compile("fw_bare", FW_BARE_DTS)
        for name, argv in shells():
            with self.subTest(shell=name):
                out = os.path.join(self.tmp, f"out-{name}.dtb")
                self.assertMergedOk(self.merge(argv, self.own, fw, out))
                self.assertTrue(filecmp.cmp(self.own, out, shallow=False))

    def test_failures_leave_no_out(self):
        garbage = os.path.join(self.tmp, "garbage.dtb")
        with open(garbage, "wb") as f:
            f.write(b"not a device tree at all")
        missing = os.path.join(self.tmp, "missing.dtb")
        own_before = sha256(self.own)
        fw_before = sha256(self.fw)
        # (case, OWN, FW, OUT) with OUT made per shell; "stale" OUT files must be removed too
        cases = [
            ("own missing", missing, self.fw, "out.dtb"),
            ("own garbage", garbage, self.fw, "out.dtb"),
            ("fw garbage", self.own, garbage, "out.dtb"),
            ("fw missing", self.own, missing, "out.dtb"),
            ("out dir missing", self.own, self.fw, "nodir/out.dtb"),
            ("out is own", self.own, self.fw, None),
            ("out is fw", self.own, self.fw, None),
        ]
        for name, argv in shells():
            for case, own, fw, out_name in cases:
                with self.subTest(shell=name, case=case):
                    if out_name is None:
                        out = self.own if case == "out is own" else self.fw
                    else:
                        out = os.path.join(self.tmp, name + "-" + out_name)
                        if "/" not in out_name:
                            with open(out, "w") as f:
                                f.write("stale")
                    r = self.merge(argv, own, fw, out)
                    self.assertNotEqual(r.returncode, 0)
                    self.assertTrue(r.stderr.strip(), "errors go to stderr")
                    self.assertEqual(r.stdout, "")
                    if out_name is not None and "/" not in out_name:
                        self.assertFalse(os.path.exists(out), "no OUT after failure")
                    self.assertEqual([e for e in os.listdir(self.tmp) if ".tmp." in e], [])
        self.assertEqual(sha256(self.own), own_before)
        self.assertEqual(sha256(self.fw), fw_before)

    def test_wrong_argument_count(self):
        for name, argv in shells():
            with self.subTest(shell=name):
                out = os.path.join(self.tmp, "out.dtb")
                r = self.run_sh(argv, f"merge_firmware_dtb {shlex.quote(self.own)} "
                                      f"{shlex.quote(self.fw)}")
                self.assertNotEqual(r.returncode, 0)
                self.assertFalse(os.path.exists(out))


class NopTokenTest(DtbCase):
    """A running kernel overwrites removed properties (rng-seed) with NOP tokens, and fdtget -l
    cannot list such a tree; the merge has to cope."""

    def test_trees_with_nop_tokens(self):
        sys.path.insert(0, ROOT)
        from perch import fdt
        fw = self.compile("fw", FW_DTS)
        own = self.compile("own", OWN_DTS)
        for path in (fw, own):
            with open(path, "rb") as f:
                blob = fdt.drop_props(f.read(), {"device_type", "#size-cells"} if path == own
                                      else {"console-size", "value"})
            with open(path, "wb") as f:
                f.write(blob)
        for name, argv in shells():
            with self.subTest(shell=name):
                out = os.path.join(os.path.dirname(fw), "merged-%s.dtb" % name)
                r = self.run_sh(argv, "merge_firmware_dtb %s %s %s" %
                                (shlex.quote(own), shlex.quote(fw), shlex.quote(out)))
                self.assertEqual(r.returncode, 0, r.stderr)
                listing = subprocess.run(["fdtget", "-l", out, "/reserved-memory"], capture_output=True,
                                         text=True, check=True).stdout.split()
                self.assertIn("ramoops@ffedb000", listing)
                self.assertIn("tfa@43000000", listing)
                self.assertEqual([f for f in os.listdir(os.path.dirname(out)) if ".dtb." in f], [])


if __name__ == "__main__":
    unittest.main()
