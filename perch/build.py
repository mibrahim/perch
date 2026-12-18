# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""perch build: assemble the Perch USB image from Debian arm64 packages, without root."""

import fnmatch
import glob
import gzip
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
import uuid

from . import bundle, cpio, debiso, debs, dtbpatch, elf, fat, fdt, image, kernel, kmod, pngraw
from .debs import log

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DEPS = {"debconf", "debconf-2.0", "cdebconf", "dpkg", "perl-base", "init-system-helpers"}

# (package, path inside the package, path in the initramfs)
BINARIES = [
    ("busybox-static", "usr/bin/busybox", "bin/busybox"),
    ("kexec-tools", "usr/sbin/kexec", "sbin/kexec"),
    ("util-linux", "usr/sbin/blkid", "sbin/blkid"),
    ("lz4", "usr/bin/lz4", "bin/lz4"),
    ("zstd", "usr/bin/zstd", "bin/zstd"),   # kernels wrapped as zstd EFI zboot images (Ubuntu)
    ("cgpt", "usr/bin/cgpt", "bin/cgpt"),
    ("device-tree-compiler", "usr/bin/fdtget", "bin/fdtget"),  # device tree choice and merging
    ("device-tree-compiler", "usr/bin/fdtput", "bin/fdtput"),
    ("device-tree-compiler", "usr/bin/dtc", "bin/dtc"),  # "keep Perch" / "remove Perch" on an installed system
]
# packages that hold the shared libraries those binaries need (their Depends are followed too)
LIB_PACKAGES = ["libc6", "libblkid1", "liblz4-1", "libxxhash0", "libuuid1", "libzstd1", "liblzma5", "libfdt1", "libyaml-0-2", "zlib1g", "kexec-tools"]

# Perch's own kernel: Linux must not switch off clocks, power domains or
# supplies it knows no user of, so that whatever the firmware left running keeps running. The Qualcomm
# display driver is told to leave the GPU alone. The kernel messages are saved to PERCH without a key
# press, so that a black screen can be examined elsewhere.
OWN_CMDLINE = ("console=tty1 perch.kpart=%U regulator_ignore_unused clk_ignore_unused pd_ignore_unused "
               "msm.skip_gpu=1 msm.separate_gpu_kms=1 perch.autolog=5,20,60")
# The chromebook kernel gets the command line that was seen to boot on the HP 11a. Perch only passes the
# machine on, so it must not switch off regulators it has no driver using (the kernel does that after about
# 30 s, and the next kernel would find them off): regulator_ignore_unused.
KERNEL_CMDLINE = {"chromebook": "console=tty1 perch.kpart=%U regulator_ignore_unused",
                  "perch": OWN_CMDLINE}
DEFAULT_CMDLINE = "console=ttyS0,115200n8 console=tty1 perch.kpart=%U regulator_ignore_unused"

# boards under test: their unchanged tree travels in the initramfs (etc/perch/trees/stock, menu letter "o")
TEST_TREES = {board: ("mt8183-kukui-jacuzzi-kappa.dtb",) for board in ("kukui", "chromebooks")}

KERN_MIB = 64     # kernel partition size
PERCH_MIB = 128   # FAT32 PERCH partition: bundle, logs, settings
# the "lite" image, for a small stick kept for rescue and updates: smaller partitions (FAT16 PERCH), no ISO
LITE_KERN_MIB, LITE_PERCH_MIB = 32, 16
# files of initramfs/ that are also in the bundle's lib/ (and in the initramfs's lib/perch/)
LIB_SCRIPTS = ("grub.awk", "dtb.sh", "perchfs.sh", "menu.sh", "gui.sh", "selfinstall.sh", "ubuntu.sh", "autolog.sh")


def perch_version():
    """The version this build makes: PERCH_VERSION if set (tests build a newer and an older stick),
    else perch's own. Dotted numbers only."""
    from . import __version__
    v = os.environ.get("PERCH_VERSION", __version__)
    try:
        return bundle.check_version(v)
    except bundle.BundleError as e:
        raise SystemExit("PERCH_VERSION: %s" % e)


def parse_conf(path):
    out = {"dtb": [], "exclude": [], "add": [], "kernel": [], "max-kernel-mib": [], "dtb-rules": []}
    with open(path) as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            key, _, val = line.partition(" ")
            if key not in out:
                raise SystemExit("%s: unknown directive %r" % (path, key))
            out[key].append(val.strip())
    return out


def _resolve_in_root(root, rel):
    """Follow symlinks of rel inside an unpacked package tree; return a real file path or None."""
    p = rel.lstrip("/")
    for _ in range(20):
        full = os.path.join(root, p)
        if os.path.islink(full):
            t = os.readlink(full)
            p = t.lstrip("/") if t.startswith("/") else os.path.normpath(os.path.join(os.path.dirname(p), t))
            continue
        return full if os.path.isfile(full) else None
    return None


def find_lib(roots, soname):
    for root in roots:
        for d in ("usr/lib/aarch64-linux-gnu", "lib/aarch64-linux-gnu", "usr/lib", "lib"):
            f = _resolve_in_root(root, d + "/" + soname)
            if f:
                return f
    return None


def board_conf(board):
    path = os.path.join(REPO, "initramfs", "modules", board + ".conf")
    if not os.path.exists(path):
        raise SystemExit("unknown board %r (no %s)" % (board, path))
    return parse_conf(path)


def default_kernel(board):
    return (board_conf(board)["kernel"] or ["stable"])[0]


def standard_dtb(board, flavour):
    """The device tree variant a build gets when none is named: "minimal" for the board's default
    kernel and Perch's own when the board has rules for a minimal tree (dtb_rules), else "stock"."""
    ours = flavour == default_kernel(board) or flavour in kernel.OWN_FLAVOURS
    return "minimal" if ours and os.path.exists(dtb_rules(board, "minimal")) else "stock"


def dtb_rules(board, variant):
    """The rules file of a device tree variant (which need not exist): initramfs/dtb/<board>-<variant>.conf,
    or the one the board's conf names ("dtb-rules"), for a board that shares another's."""
    shared = board_conf(board)["dtb-rules"]
    name = shared[0] if shared and variant == "minimal" else "%s-%s" % (board, variant)
    return os.path.join(REPO, "initramfs", "dtb", name + ".conf")


def dtb_tag(variant, standard):
    """Image name part for a device tree variant; None for the standard one. The unchanged tree is
    "stockdtb" where minimal is the standard; a minimal tree that is not the standard is "minimal"."""
    if variant == standard:
        return None
    return "stockdtb" if variant == "stock" else variant


def image_tag(iso_tag, variant, standard):
    """Name tag of an image from its ISO name part and device tree part; None for the plain name."""
    return "-".join(p for p in (iso_tag, dtb_tag(variant, standard)) if p) or None


def iso_name_part(path):
    """The first name part of an installer ISO's file name: "otherlinux-42-arm64.iso" gives "otherlinux"."""
    return re.match(r"[a-z0-9]*", os.path.basename(path).lower()).group(0) or "iso"


def additional_iso_plan(paths):
    """(GPT name, path) for each --additional-iso, in order: PERCH-ISO, PERCH-ISO-2, PERCH-ISO-3, ..."""
    return [("PERCH-ISO" if i == 0 else "PERCH-ISO-%d" % (i + 1), p) for i, p in enumerate(paths)]


def iso_sectors(nbytes):
    """Sectors of an ISO partition: the ISO's size rounded up to whole MiB."""
    return (nbytes + (1 << 20) - 1) // (1 << 20) * 2048


def find_dtb(dtbdir, name):
    """A device tree of this name in a kernel's dtb directory: flat (the chromebook kernel) or in a
    vendor folder (Debian's mediatek/...). None when there is none."""
    for p in [os.path.join(dtbdir, name)] + sorted(glob.glob(os.path.join(dtbdir, "*", name))):
        if os.path.isfile(p):
            return p
    return None


def kernel_too_large(conf, size):
    """The board's limit for the unpacked kernel in MiB when size exceeds it, else None."""
    for v in conf["max-kernel-mib"]:
        if size > int(v) << 20:
            return int(v)
    return None


class KernelTooLarge(SystemExit):
    pass


def check_host_tools(kernel_compression):
    tools = ["mkimage", "vbutil_kernel", "cgpt", "mksquashfs"]
    missing = image.missing_host_tools(tools)
    if kernel_compression == "lz4" and not shutil.which("lz4"):
        missing.append(("lz4", "lz4"))
    for k in ("kernel.keyblock", "kernel_data_key.vbprivk", "kernel_subkey.vbpubk"):
        if not os.path.exists(os.path.join(image.DEVKEYS, k)):
            missing.append((os.path.join(image.DEVKEYS, k), "vboot-kernel-utils"))
    if missing:
        pk = sorted({p for _t, p in missing})
        raise SystemExit("missing host tools: %s\ninstall them with:\n  sudo apt install %s" %
                         (", ".join(t for t, _p in missing), " ".join(pk)))


BUSYBOX = "@busybox"  # in DI_OVERLAYS: the aarch64 static BusyBox of this build

# what Perch appends to the initramfs of the system it starts, per archive (sources in
# initramfs/debian-installer/ unless a path says otherwise):
DI_OVERLAYS = {
    # for every Debian installer: guided partitioning must not unmark ChromeOS kernel partitions
    "di-keep.gz": (("partman-cros-keep", "usr/lib/partman/update.d/20perch-cros", 0o755),),
    # only for an installer whose media is a DEBIAN-ISO partition: its media search looks there too
    "di-media.gz": (("S34perch-media", "usr/lib/debian-installer-startup.d/S34perch-media", 0o755),
                    ("perch-media", "usr/bin/perch-media", 0o755)),
    # for a casper (Ubuntu) installer, any board: the PMIC regulator modules its initramfs does not load
    "ub-modules.gz": (("../casper/zz-perch-modules", "conf/conf.d/zz-perch-modules", 0o644),),
    # menu letter g, any system: saves the started kernel's messages to PERCH (initramfs/target-log/). Only in
    # the bundle: it carries a BusyBox of its own, which the kernel partition has no room to hold twice
    "di-log.gz": (("../target-log/conf.d", "conf/conf.d/zz-perch-log", 0o644),
                  ("../target-log/S11perch-log", "usr/lib/debian-installer-startup.d/S11perch-log", 0o755),
                  ("../target-log/start", "perch-log/start", 0o755),
                  ("../target-log/loop", "perch-log/loop", 0o755),
                  (BUSYBOX, "perch-log/busybox", 0o755)),
}
# also in Perch's initramfs, where installer_additions finds them (the others: bundle only)
INITRAMFS_OVERLAYS = ("di-keep.gz", "di-media.gz", "ub-modules.gz")


def di_overlay(name, busybox=None):
    """The gzipped cpio archive DI_OVERLAYS names. Never a preseed file: with one in its initramfs the
    installer runs on one console only, on a Chromebook the serial port."""
    src = os.path.join(REPO, "initramfs", "debian-installer")
    ov = cpio.Initramfs(mtime=int(os.environ.get("SOURCE_DATE_EPOCH", "0") or "0"))
    for source, dst, mode in DI_OVERLAYS[name]:
        if source == BUSYBOX:
            if busybox is None:
                raise ValueError("%s needs the build's BusyBox" % name)
            source = busybox
        if isinstance(source, bytes):
            ov.file(dst, source, mode)
            continue
        with open(os.path.join(src, source), "rb") as f:
            ov.file(dst, f.read(), mode)
    return gzip.compress(ov.to_cpio(), 9, mtime=0)


def build_id(parts):
    """8 hex digits that stand for what a build is made of: parts is a list of bytes or file paths.
    PERCH_BUILD overrides it (tests make a second build of the same sources)."""
    forced = os.environ.get("PERCH_BUILD")
    if forced:
        if not re.fullmatch(r"[0-9a-f]{8}", forced):
            raise SystemExit("PERCH_BUILD: %r is not 8 hex digits" % forced)
        return forced
    h = hashlib.sha256()
    for part in parts:
        if not isinstance(part, bytes):
            with open(part, "rb") as f:
                part = f.read()
        h.update(b"%d:" % len(part))
        h.update(part)
    return h.hexdigest()[:8]


def make_perch_partition(work, version, trees, kexec, busybox, epoch, log=log, size_mib=PERCH_MIB, build=None):
    """The PERCH partition (FAT32, design sections 2 and 3) as a file in work: the bundle (perch.sh,
    lib/, sbin/kexec, bin/perch-gui when built, the device trees, graphics) and an empty perch/logs/.
    Returns (path, bundle info)."""
    tree = {}
    with open(os.path.join(REPO, "initramfs", "init"), "rb") as f:
        tree["perch.sh"] = f.read()
    for name in LIB_SCRIPTS:
        p = os.path.join(REPO, "initramfs", name)
        if os.path.exists(p):
            tree["lib/" + name] = p
    tree["sbin/kexec"] = kexec
    # the graphical menu is always brought up to date (gui.build compiles only what changed)
    from . import gui
    gui_bin = gui.build(os.path.join(REPO, "build", "gui", "perch-gui"), log=log)
    tree["bin/perch-gui"] = gui_bin
    tree.update(trees)
    tree.update({name: di_overlay(name, busybox) for name in DI_OVERLAYS})
    gdir = os.path.join(work, "graphics")
    os.makedirs(gdir, exist_ok=True)
    wall = os.path.join(gdir, "wall.rgb")
    lowres = os.path.join(gdir, "lowres.rgba")
    pngraw.make_wall(os.path.join(REPO, "graphics", "16_9.png"), wall)
    pngraw.make_lowres(os.path.join(REPO, "graphics", "lowres.png"), lowres)
    tree["graphics/wall.rgb"] = wall
    tree["graphics/lowres.rgba"] = lowres
    tree["graphics/bw-square-1bit-small.png"] = os.path.join(REPO, "graphics", "bw-square-1bit-small.png")
    try:
        bun = bundle.make_bundle(os.path.join(work, "bundle"), version, tree, epoch=epoch, build=build)
    except bundle.BundleError as e:
        raise SystemExit("bundle: %s" % e)
    files = dict(bun["partition_files"])
    files["perch/logs/"] = None
    path = os.path.join(work, "perch-partition.fat")
    fat.make_volume(path, size_mib << 20, "PERCH", files, mtime=epoch)
    log("bundle %s: %.1f MB squashfs, %d files" % (bun["name"], bun["sqfs_bytes"] / 1e6, len(bun["contents"])))
    return path, bun


def build(board="chromebooks", flavour=None, out_dir=None, kernel_compression="lz4", refresh=False,
          cmdline_extra="", allow_large=False, iso=None, no_iso=False, dtb_variant=None, lite=False,
          additional_isos=None):
    t0 = time.time()
    additional_isos = list(additional_isos or [])
    if additional_isos and (iso or no_iso or lite):
        raise SystemExit("--additional-iso cannot be used with --iso, --no-iso or --lite")
    # checked now, before the long build: each additional ISO is one partition after the installer's
    additional = [(name, path, image.check_iso(path)) for name, path in additional_iso_plan(additional_isos)]
    version = perch_version()
    flavour = flavour or default_kernel(board)
    standard = standard_dtb(board, flavour)
    dtb_variant = dtb_variant or standard
    check_host_tools(kernel_compression)
    if iso and no_iso:
        raise SystemExit("--iso and --no-iso cannot be used together")
    if lite and (iso or no_iso):
        raise SystemExit("--lite never carries an ISO: leave out --iso and --no-iso")
    kern_mib, perch_mib = (LITE_KERN_MIB, LITE_PERCH_MIB) if lite else (KERN_MIB, PERCH_MIB)
    iso_tag = None
    iso_path = None     # the installer ISO that goes on partition 3, if any
    if lite:
        iso_tag = "lite"
    elif no_iso:
        iso_tag = "noiso"
    elif iso:
        image.check_iso(iso)
        iso_path = iso
        # "debian-13.8.0-arm64-netinst.iso" gives images named ...-debian
        iso_tag = iso_name_part(iso)
    else:
        try:
            iso_path = debiso.get(os.path.join(REPO, "cache"))
        except debiso.IsoError as e:
            raise SystemExit(str(e))
        # the additional ISOs' file names name the image: otherlinux-42.iso gives ...-arm64-otherlinux.img
        iso_tag = "-".join(iso_name_part(path) for _, path, _ in additional) or None
    if dtb_variant != "stock":
        rules_file = dtb_rules(board, dtb_variant)
        if not os.path.exists(rules_file):
            raise SystemExit("no device tree variant %r for %s (no %s)" % (dtb_variant, board, rules_file))
        if not shutil.which("fdtput"):
            raise SystemExit("--dtb %s needs fdtput: sudo apt install device-tree-compiler" % dtb_variant)
    tag = image_tag(iso_tag, dtb_variant, standard)
    cache = os.path.join(REPO, "cache")
    work = os.path.join(REPO, "build", "%s-%s" % (board, flavour))
    pkgs = os.path.join(REPO, "build", "pkgs")
    out_dir = out_dir or os.path.join(REPO, "out")
    for d in (work, pkgs, out_dir):
        os.makedirs(d, exist_ok=True)

    arc = debs.Archive(cache, refresh=refresh)
    manifest = {}

    def record_to(target):
        """A record(archive, name) callback that notes each package in target."""
        def rec(archive, name):
            st = archive.get(name)
            target[st["Package"]] = {"version": st["Version"],
                                     "source": st.get("Source", st["Package"]).split(" ")[0],
                                     "suite": st["_suite"]}
        return rec

    record = record_to(manifest)

    def unpack(name):
        record(arc, name)
        return debs.unpacked(arc, name, pkgs)

    # ---- kernel
    kern = kernel.fetch(flavour, cache, pkgs, refresh=refresh, record=record)
    kver, moddir, dtbdir, kimage = kern.version, kern.moddir, kern.dtbdir, kern.image
    log("kernel %s (%s, %s)" % (kver, kern.package_version, flavour))
    if kern.config_value("KEXEC") != "y":
        raise SystemExit("kernel %s has no CONFIG_KEXEC; Perch cannot start other systems with it" % kver)

    # ---- board config, DTBs, modules
    conf = board_conf(board)
    limit = kernel_too_large(conf, os.path.getsize(kimage))
    if limit:
        text = ("kernel %s is %.1f MiB unpacked; the %s firmware refused kernels above about %d MiB "
                "(seen on the HP 11a: it only beeps)" % (kver, os.path.getsize(kimage) / 1048576, board, limit))
        if not allow_large:
            raise KernelTooLarge(text + ".\nUse --kernel %s, or --allow-large-kernel to build it anyway "
                                 "(for QEMU tests)." % default_kernel(board))
        log("WARNING: " + text)
    common = parse_conf(os.path.join(REPO, "initramfs", "modules", "common.conf"))
    dtbs = []
    for g in conf["dtb"]:
        # Debian sorts device trees into vendor folders, the chromebook kernel keeps them flat
        dtbs += (sorted(glob.glob(os.path.join(dtbdir, g)))
                 or sorted(glob.glob(os.path.join(dtbdir, os.path.basename(g)))))
    if not dtbs:
        raise SystemExit("no device trees match %s in %s" % (conf["dtb"], dtbdir))
    log("%d device trees" % len(dtbs))

    stock_dtbs = list(dtbs)
    disabled = {}
    if dtb_variant != "stock":
        rules = dtbpatch.parse_rules(rules_file)
        vdir = os.path.join(work, "dtb-" + dtb_variant)
        shutil.rmtree(vdir, ignore_errors=True)
        os.makedirs(vdir)
        for i, d in enumerate(dtbs):
            with open(d, "rb") as f:
                if not dtbpatch.applies_to(f.read(), rules):
                    continue
            dtbs[i] = os.path.join(vdir, os.path.basename(d))
            disabled[os.path.basename(d)] = dtbpatch.disable_nodes(d, dtbs[i], rules)
        if not disabled:
            raise SystemExit("no device tree of this build is for %s" % ", ".join(rules["board"]))
        for name, paths in sorted(disabled.items()):
            log("%s device tree %s: %d nodes disabled" % (dtb_variant, name, len(paths)))

    mi = kmod.ModuleIndex(moddir, os.path.join(REPO, "build", "modinfo-%s.json" % kver), kern.builtin)
    from_dtb = {}
    for d in dtbs:
        with open(d, "rb") as f:
            for m, comps in mi.for_dtb(f.read()).items():
                from_dtb.setdefault(m, set()).update(comps)
    excluded = sorted(m for m in from_dtb if any(fnmatch.fnmatchcase(m, x) for x in conf["exclude"]))
    missing = [m for m in conf["add"] + common["add"]
               if mi.resolve(m) is None and m not in mi.builtin]
    if missing:
        log("not in this kernel (neither built in nor a module): " + ", ".join(missing))
    wanted = sorted(set(from_dtb) - set(excluded)) + [m for m in conf["add"] + common["add"]
                                                      if m not in missing]
    order = mi.load_order(wanted)
    log("modules: %d from device trees (%d excluded), %d with dependencies" %
        (len(from_dtb), len(excluded), len(order)))

    # ---- initramfs tree
    ir = cpio.Initramfs(mtime=int(os.environ.get("SOURCE_DATE_EPOCH", "0")))
    for d in ("dev", "proc", "sys", "run", "tmp", "mnt", "state", "bin", "sbin", "usr/bin", "usr/sbin", "etc"):
        ir.mkdir(d)
    ir.chardev("dev/console", 5, 1)
    ir.symlink("lib64", "lib")
    ir.symlink("bin/sh", "busybox")
    with open(os.path.join(REPO, "initramfs", "init"), "rb") as f:
        ir.file("init", f.read(), 0o755)
    for name in LIB_SCRIPTS:
        p = os.path.join(REPO, "initramfs", name)
        if not os.path.exists(p):
            log("warning: initramfs/%s does not exist yet; lib/perch/%s is left out" % (name, name))
            continue
        with open(p, "rb") as f:
            ir.file("lib/perch/" + name, f.read())

    # other device trees Perch can hand to the next kernel (menu letters "o" and "t"): the unchanged
    # trees of the test boards, and Debian stable's tree of every device tree of this build
    bundle_trees = {}     # the same trees for the bundle, by their path in it
    for d in stock_dtbs:
        if os.path.basename(d) in TEST_TREES.get(board, ()):
            with open(d, "rb") as f:
                data = f.read()
            ir.file("etc/perch/trees/stock/" + os.path.basename(d), data)
            bundle_trees["trees/stock/" + os.path.basename(d)] = data
    debian_pkgs = {}
    if flavour == "stable":
        deb_dtbdir = kern.dtbdir
    else:
        # kept apart from the manifest: these packages may share names with the main kernel's
        deb_dtbdir = kernel.fetch("stable", cache, pkgs, refresh=refresh,
                                  record=record_to(debian_pkgs)).dtbdir
    bundled, lacking = [], []
    for name in sorted({os.path.basename(d) for d in dtbs}):
        src = find_dtb(deb_dtbdir, name)
        if not src:
            lacking.append(name)
            continue
        with open(src, "rb") as f:
            data = f.read()
        ir.file("etc/perch/trees/debian/" + name, data)
        bundle_trees["trees/debian/" + name] = data
        bundled.append(name)
    log("Debian stable device trees bundled: %d of %d" % (len(bundled), len(bundled) + len(lacking)))
    if lacking:
        log("Debian stable has no device tree for: " + ", ".join(lacking))

    dmap = []
    for d in dtbs:
        with open(d, "rb") as f:
            comp = fdt.root_compatible(f.read())
        if comp:
            dmap.append("%s %s" % (comp[0], os.path.basename(d)))
    ir.file("etc/perch/dtb-map", ("\n".join(dmap) + "\n").encode())
    ir.file("etc/perch/empty.cpio", cpio.Initramfs().to_cpio())
    for name in INITRAMFS_OVERLAYS:
        ir.file("etc/perch/" + name, di_overlay(name))

    for m in order:
        ir.file("lib/modules/%s/%s.ko" % (kver, m), mi.decompressed(m))
    ir.file("lib/modules/%s/perch.order" % kver, ("\n".join(order) + "\n").encode())

    lib_roots = [unpack(n) for n in arc.closure(LIB_PACKAGES, skip=SKIP_DEPS)]
    todo = []
    bin_data = {}
    for pkg, src, dst in BINARIES:
        root = unpack(pkg)
        real = _resolve_in_root(root, src)
        if not real:
            raise SystemExit("%s not found in %s" % (src, pkg))
        with open(real, "rb") as f:
            data = f.read()
        ir.file(dst, data, 0o755)
        bin_data[dst] = data
        todo += elf.needed(data)
    done = set()
    while todo:
        so = todo.pop()
        if so in done:
            continue
        done.add(so)
        f = find_lib(lib_roots, so)
        if not f:
            raise SystemExit("shared library %s not found in %s" % (so, LIB_PACKAGES))
        with open(f, "rb") as fh:
            data = fh.read()
        if so.startswith("ld-linux"):
            ir.file("lib/" + so, data, 0o755)
        else:
            ir.file("lib/aarch64-linux-gnu/" + so, data, 0o755)
        todo += elf.needed(data)
    log("binaries: %s; libraries: %s" % (", ".join(b[2] for b in BINARIES), ", ".join(sorted(done))))

    # this build's identity, from everything it is made of: it names the bundle, and tells two builds of one
    # version apart
    cmdline = KERNEL_CMDLINE.get(flavour, DEFAULT_CMDLINE) + (" " + cmdline_extra if cmdline_extra else "")
    from . import gui
    gui_bin = gui.build(os.path.join(REPO, "build", "gui", "perch-gui"), log=log)
    ident = build_id([ir.to_cpio(), ("%s %s %s" % (version, board, cmdline)).encode(), kimage, gui_bin,
                      di_overlay("di-log.gz", bin_data["bin/busybox"])]
                     + [os.path.join(REPO, "graphics", n) for n in
                        ("16_9.png", "lowres.png", "bw-square-1bit-small.png")]
                     + dtbs + [bundle_trees[n] for n in sorted(bundle_trees)])
    label = "%s, build %s" % (board, ident)
    if dtb_variant != "stock":
        label += ", %s device tree" % dtb_variant
    ir.file("etc/perch-release", ("%s (%s)\n" % (version, label)).encode())
    ir.file("etc/perch-bundle", (bundle.bundle_name(version, ident) + "\n").encode())
    log("build %s of Perch %s" % (ident, version))

    raw = ir.to_cpio()
    initrd = os.path.join(work, "initramfs.cpio.xz")
    with open(initrd, "wb") as f:
        f.write(cpio.xz_for_kernel(raw))
    log("initramfs: %.1f MB raw, %.1f MB xz" % (len(raw) / 1e6, os.path.getsize(initrd) / 1e6))
    shutil.copy(kimage, os.path.join(work, "Image"))

    # ---- FIT and kpart
    kfile, kcomp = image.compress_kernel(os.path.join(work, "Image"), kernel_compression, work)
    its = os.path.join(work, "perch.its")
    image.write_its(its, kfile, kcomp, initrd, [(os.path.basename(d), d) for d in dtbs],
                    "Perch %s (%s) kernel %s" % (version, board, kver))
    itb = image.make_fit(its, os.path.join(work, "perch.itb"))
    kpart = os.path.join(out_dir, image.image_name(flavour, "kpart", tag))
    image.make_kpart(itb, cmdline, kpart, work)
    ok, text = image.verify_kpart(kpart)
    if not ok:
        raise SystemExit("vbutil_kernel --verify failed:\n" + text)
    log("kpart %.1f MB (kernel %s %.1f MB, initramfs %.1f MB), vbutil_kernel --verify OK" % (
        os.path.getsize(kpart) / 1e6, kcomp, os.path.getsize(kfile) / 1e6, os.path.getsize(initrd) / 1e6))
    if os.path.getsize(kpart) > kern_mib << 20:
        raise SystemExit("kpart larger than the %d MiB kernel partition" % kern_mib)

    # ---- PERCH partition, installer ISO and GPT image (design section 1)
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "0") or "0")
    perch_img, bun = make_perch_partition(work, version, bundle_trees, bin_data["sbin/kexec"],
                                          bin_data["bin/busybox"], epoch, size_mib=perch_mib, build=ident)
    img = os.path.join(out_dir, image.image_name(flavour, "img", tag))
    s0 = 2048
    kern_s, perch_s = kern_mib * 2048, perch_mib * 2048
    parts = [
        {"name": "PERCH-KERN", "type": image.CROS_KERNEL_GUID, "guid": str(uuid.uuid4()), "start": s0,
         "size": kern_s, "attrs": image.cros_attrs(15, 0, True), "data": kpart},
        {"name": "PERCH", "type": image.BASIC_DATA_GUID, "guid": str(uuid.uuid4()),
         "start": s0 + kern_s, "size": perch_s, "data": perch_img},
    ]
    end = s0 + kern_s + perch_s
    iso_info = None
    if iso_path:
        # a third partition holding the ISO as it is: Perch and the installer mount it from there
        iso_bytes = image.check_iso(iso_path)
        iso_s = iso_sectors(iso_bytes)
        pname = "PERCH-ISO" if iso else "DEBIAN-ISO"
        parts.append({"name": pname, "type": image.BASIC_DATA_GUID, "guid": str(uuid.uuid4()),
                      "start": end, "size": iso_s, "data": iso_path})
        end += iso_s
        iso_info = {"file": os.path.basename(iso_path), "bytes": iso_bytes,
                    "sha256": debs.sha256_file(iso_path), "partition": pname}
        log("partition 3: %s as %s (%.0f MiB)" % (os.path.basename(iso_path), pname, iso_bytes / 1048576))
    else:
        log("no installer ISO on this image")
    additional_infos = []
    for pname, path, nbytes in additional:
        n = len(parts) + 1
        size_s = iso_sectors(nbytes)
        parts.append({"name": pname, "type": image.BASIC_DATA_GUID, "guid": str(uuid.uuid4()),
                      "start": end, "size": size_s, "data": path})
        end += size_s
        additional_infos.append({"file": os.path.basename(path), "bytes": nbytes,
                                 "sha256": debs.sha256_file(path), "partition": pname})
        log("partition %d: %s as %s (%.0f MiB)" % (n, os.path.basename(path), pname, nbytes / 1048576))
    size = (end + 2048) * 512
    image.write_gpt_image(img, parts, size)
    show = subprocess.run(["cgpt", "show", img], capture_output=True, text=True)
    if show.returncode != 0:
        raise SystemExit("cgpt does not accept the image:\n" + show.stderr)

    info = {
        "board": board, "flavour": flavour, "kernel": kver, "kernel_image": kimage,
        "kernel_origin": kern.origin, "dtb_paths": dtbs, "dtb_variant": dtb_variant,
        "dtb_disabled": disabled,
        "moddir": moddir, "builtin": kern.builtin,
        "kexec_config": {n: kern.config_value(n) for n in ("KEXEC", "KEXEC_FILE")},
        "fit_bytes": os.path.getsize(itb), "kernel_compression": kcomp, "cmdline": cmdline,
        "image": img, "image_bytes": size, "kpart_bytes": os.path.getsize(kpart),
        "kernel_bytes": os.path.getsize(kfile), "kernel_raw_bytes": os.path.getsize(kimage),
        "initramfs_bytes": os.path.getsize(initrd), "initramfs_raw_bytes": len(raw),
        "dtbs": [os.path.basename(d) for d in dtbs], "modules": order, "modules_excluded": excluded,
        "kern_partuuid": parts[0]["guid"], "packages": manifest,
        "standard_dtb": standard, "bundled_debian_dtbs": bundled, "debian_dtb_packages": debian_pkgs,
    }
    info["version"] = version
    info["build"] = ident
    info["bundle"] = {"name": bun["name"], "version": bun["version"], "sqfs_bytes": bun["sqfs_bytes"],
                      "sqfs_sha256": bun["sqfs_sha256"], "files": bun["contents"]}
    info["iso"] = iso_info
    info["isos"] = ([iso_info] if iso_info else []) + additional_infos  # every ISO, in partition order
    info["partitions"] = [{"num": i + 1, "name": p["name"], "start": p["start"], "size": p["size"]}
                          for i, p in enumerate(parts)]
    with open(os.path.join(out_dir, image.image_name(flavour, "json", tag)), "w") as f:
        json.dump(info, f, indent=1)
    log("wrote %s (%d MiB) in %.0f s" % (img, size >> 20, time.time() - t0))
    print(show.stdout)
    return info
