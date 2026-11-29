# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Does Perch's kernel have a driver for everything between each Chromebook and what Perch needs?

For every device tree of the "chromebooks" board: start at the storage controllers (eMMC, SD, NVMe),
the USB host controllers, the embedded controller and its keyboard, and the display (panel, backlight
and everything linked to them), follow what each refers to (supplies, PHYs, clocks, power domains,
resets, pins, GPIOs, interrupts, DMA, IOMMUs, ...) and the buses above it, and ask for each device
reached whether the built kernel has a driver whose match table names one of its "compatible" strings.

The match tables are read out of the kernel Image itself: a struct of_device_id is a 32-byte name, a
32-byte type and a 128-byte compatible, the first two normally empty. That covers drivers of every
registration kind (platform, I2C, SPI, early clocks, timers, interrupt controllers).

A driver in the kernel is not a driver that works: this finds what is missing, nothing more.

    python3 -m perch.dtcheck        # report for the built kernel (test/test_drivers.py fails on gaps)"""

import glob
import os
import re
import struct
import sys

from . import build, fdt, mainline

PATHS = ("storage", "usb", "ec", "display")

STARTS = {
    "usb": r"(dwc3|xhci|mtu3|ehci|ohci)",
    "ec": r"^google,cros-ec-(spi|i2c|keyb)$",
}
STORAGE = r"(mmc|sdhci|dw-mshc|sdmmc)"
PANEL = r"(panel|backlight|anx7625|ps8640|sn65dsi86|it6505)"
GENERIC = {"syscon", "simple-mfd", "simple-bus"}

# references from a node to the device that provides something: property -> the provider's cell count
CELLS = {"clocks": "#clock-cells", "power-domains": "#power-domain-cells", "iommus": "#iommu-cells",
         "phys": "#phy-cells", "pwms": "#pwm-cells", "mboxes": "#mbox-cells", "resets": "#reset-cells",
         "interconnects": "#interconnect-cells", "dmas": "#dma-cells", "interrupts-extended": "#interrupt-cells"}
PHANDLES = re.compile(r".*-supply$|^mediatek,(larb|larbs|smi|infracfg|pericfg|syscon)$|^(extcon|backlight|"
                      r"power-supply|nvmem-cells|ddc-i2c-bus|rockchip,grf|rockchip,pmugrf|interrupt-parent|"
                      r"pinctrl-\d+)$")
# references through which a driver reads another block's registers ("syscon"): no driver needed there
REGISTERS = re.compile(r"^(mediatek,(infracfg|pericfg|syscon)|rockchip,(grf|pmugrf))$")

# Devices whose driver is matched by something other than a device tree match table: parts of a
# multi-function chip are bound by name, ARM's own cells by their ID registers. The configuration
# symbol that builds the driver must be on.
BY_NAME = {
    "mediatek,mt6358-regulator": "CONFIG_REGULATOR_MT6358",
    "mediatek,mt6359-regulator": "CONFIG_REGULATOR_MT6359",
    "arm,pl330": "CONFIG_PL330_DMA",
}

# Gaps that are known and accepted: (compatible, device trees, why). Anything else missing is an error.
KNOWN = [
    (r"^rockchip,rk3399-mipi-dsi$|^innolux,p097pfg$|^kingdisplay,kd097d04$", r"rk3399-gru-scarlet",
     "the scarlet tablets' DSI panels are left for a build of their own: no picture"),
    (r"^starry,ili9882t$", r"mt8186-corsola-starmie",
     "one starmie panel is left for a build of its own: no picture on that variant"),
    (r"^rockchip,rk3399-cdn-dp$", r"rk3399-gru", "USB-C DisplayPort: not needed, the driver does not wait for it"),
    (r"^mediatek,mt8173-disp-(merge|split)$", r"mt8173-elm",
     "no 6.18 driver names them; the display driver does not wait for them"),
    (r"^mediatek,mt8183-scp$|^mediatek,mt81\d\d-scp$", r"mt81", "the companion processor: only sensors use it"),
]


def of_compatibles(image):
    """The compatible strings of the match tables in a kernel Image."""
    found = set()
    for m in re.finditer(rb"\x00{64}(?=([\x21-\x7e][\x20-\x7e]{0,126})\x00)", image):
        s = m.group(1)
        at = m.end()
        if image[at:at + 128] == s + bytes(128 - len(s)):
            found.add(s.decode())
    return found


def _words(raw):
    return list(struct.unpack(">%dI" % (len(raw) // 4), raw[:len(raw) // 4 * 4]))


class Tree:
    def __init__(self, data):
        self.nodes = fdt.parse(data)
        self.enabled = {n.path for n in fdt.enabled_nodes(data)}
        self.bypath = {n.path: n for n in self.nodes}
        self.byhandle = {_words(n.props["phandle"])[0]: n for n in self.nodes if "phandle" in n.props}

    def parent(self, node):
        if node.path == "/":
            return None
        return self.bypath[node.path.rsplit("/", 1)[0] or "/"]

    def device(self, node):
        """The node itself or the nearest one above it that is a device (has a compatible)."""
        while node.path != "/" and not node.compatible:
            node = self.parent(node)
        return node

    def parts(self, device):
        """The device node and the nodes below it that are not devices of their own (ports, regulators)."""
        out, todo = [], [device]
        while todo:
            n = todo.pop()
            out.append(n)
            prefix = n.path.rstrip("/") + "/"
            todo += [c for c in self.nodes if c.path.startswith(prefix) and "/" not in c.path[len(prefix):]
                     and c.path in self.enabled and not c.compatible]
        return out

    def references(self, node, graph):
        for key, raw in node.props.items():
            cells = CELLS.get(key)
            if cells is None and (key == "gpios" or key.endswith("-gpios") or key.endswith("-gpio")):
                cells = "#gpio-cells"
            if cells:
                words, i = _words(raw), 0
                while i < len(words):
                    target = self.byhandle.get(words[i])
                    i += 1
                    if target is None:
                        continue
                    n = target.props.get(cells)
                    i += _words(n)[0] if n else 0
                    yield key, target
            elif PHANDLES.match(key) or (graph and key == "remote-endpoint"):
                for word in _words(raw):
                    if word in self.byhandle:
                        yield key, self.byhandle[word]

    def starts(self, path):
        for n in self.nodes:
            if n.path not in self.enabled or not n.compatible:
                continue
            if path == "storage":
                # SDIO hosts carry the Wi-Fi; PCIe matters on the boards that boot from NVMe
                if any(re.search(STORAGE, c) for c in n.compatible) and "cap-sdio-irq" not in n.props \
                        and ("bus-width" in n.props or "non-removable" in n.props):
                    yield n
            elif path == "display":
                name = n.name.split("@")[0]
                if "panel" in name or any(re.search(PANEL, c) for c in n.compatible):
                    yield n
            elif any(re.search(STARTS[path], c) for c in n.compatible):
                yield n

    def reached(self, path, extra=()):
        """{path of a device node: (the node, {(property, from which node)})} for one of PATHS."""
        graph = path == "display"
        todo = [(n, ("start", "")) for n in list(self.starts(path)) + list(extra)]
        seen = {}
        while todo:
            node, how = todo.pop()
            dev = self.device(node)
            if dev.path in seen:
                seen[dev.path][1].add(how)
                continue
            seen[dev.path] = (dev, {how})
            for part in self.parts(dev):
                for key, target in self.references(part, graph):
                    if target.path not in self.enabled:
                        continue
                    t = self.device(target)
                    if t.path != "/":
                        todo.append((t, (key, dev.path)))
            up = self.parent(dev)
            if up is not None and self.device(up).path != "/":
                todo.append((self.device(up), ("above", dev.path)))
        return seen


def served(device, how, drivers, config):
    """Whether a device node, reached in the ways how, gets what it is needed for from this kernel."""
    compatible = [c for c in device.compatible if c not in GENERIC]
    if not compatible:
        return True  # a plain bus or register block: nothing to bind
    if any(c in drivers or config.get(BY_NAME.get(c, ""), "n") == "y" for c in compatible):
        return True
    # without a driver: the kernel fills a "simple-mfd" with its children by itself, and others read a
    # "syscon" block's registers directly; anything else asked of it (clocks, power, ...) needs a driver
    if all(key == "above" for key, _from in how):
        return "simple-mfd" in device.compatible
    return "syscon" in device.compatible and all(key == "above" and "simple-mfd" in device.compatible
                                                 or REGISTERS.match(key) for key, _from in how)


def known(compatible, tree_name):
    for want, trees, why in KNOWN:
        if re.search(want, compatible) and re.search(trees, tree_name):
            return why
    return None


def check_tree(data, tree_name, drivers, config):
    """({path: number of devices}, [(path, compatible, node, how reached, known reason or None)])."""
    tree = Tree(data)
    counts, missing = {}, []
    for path in PATHS:
        extra = []
        if path == "storage" and "nvme" in tree_name:
            extra = [n for n in tree.nodes if n.path in tree.enabled and
                     any(re.search(r"pcie(?!.*phy)", c) for c in n.compatible)]
        reached = tree.reached(path, extra)
        counts[path] = len(reached)
        for dev, how in reached.values():
            if not served(dev, how, drivers, config):
                compatible = next(c for c in dev.compatible if c not in GENERIC)
                why = ", ".join(sorted("%s of %s" % h if h[1] else h[0] for h in how)[:3])
                missing.append((path, compatible, dev.path, why, known(compatible, tree_name)))
    return counts, missing


def trees(dtbdir):
    """The device trees of the "chromebooks" board in a built kernel's dtb directory."""
    out = []
    for pattern in build.board_conf("chromebooks")["dtb"]:
        out += sorted(glob.glob(os.path.join(dtbdir, pattern)))
    return out


def check_build(dist):
    """check_tree for every tree of a built kernel: [(tree name, counts, missing)]."""
    with open(os.path.join(dist, "Image"), "rb") as f:
        drivers = of_compatibles(f.read())
    with open(os.path.join(dist, "config")) as f:
        config = mainline.parse_config(f.read())
    out = []
    for path in trees(os.path.join(dist, "dtb")):
        with open(path, "rb") as f:
            counts, missing = check_tree(f.read(), os.path.basename(path), drivers, config)
        out.append((os.path.basename(path), counts, missing))
    return out


def report(results):
    """Text lines: the unexplained gaps first, then the known ones, then how much was followed."""
    gaps = {}
    for name, _counts, missing in results:
        for path, compatible, node, why, reason in missing:
            g = gaps.setdefault((reason is not None, path, compatible, reason or why), [])
            g.append(name)
    lines = []
    for (is_known, path, compatible, text), names in sorted(gaps.items(), key=lambda kv: (kv[0][0], kv[0][1:3])):
        lines.append("%s %-8s %-34s %3d trees, e.g. %s: %s" % ("known  " if is_known else "MISSING", path, compatible,
                                                            len(names), names[0], text))
    for path in PATHS:
        found = [c[path] for _n, c, _m in results]
        lines.append("%-8s followed in %d of %d trees (%d to %d devices)" %
                     (path, sum(1 for v in found if v), len(found), min(found), max(found)))
    return lines


def main():
    results = check_build(os.path.join(build.REPO, "build", "kernel", "perch", "dist"))
    print("\n".join(report(results)))
    return 1 if any(m[4] is None for _n, _c, missing in results for m in missing) else 0


if __name__ == "__main__":
    sys.exit(main())
