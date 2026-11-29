# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Which kernel goes into an image, and where its files are once unpacked.

* perch: Perch's own small kernel for arm64 Chromebooks, built here from a mainline release
  (perch/mainline.py).
* chromebook: hexdump0815's mainline kernel for MediaTek Chromebooks (a third-party build, pinned
  by SHA256). The HP 11a's firmware starts it; most drivers are built in.
* stable: Debian 13's own kernel, one package (linux-image-<version>).
* backports: Debian's newer kernel, split into linux-binary (the Image), linux-modules and
  linux-base (config, device trees, modules.builtin)."""

import glob
import os
import shutil
import tarfile

from . import debs, mainline

CHROMEBOOK = {
    "version": "6.18.34-stb-cbm+",
    "url": "https://github.com/hexdump0815/linux-mainline-mediatek-mt81xx-kernel/releases/download/"
           "6.18.34-stb-cbm%2B/6.18.34-stb-cbm%2B.tar.gz",
    "sha256": "d8c4bbde8eb206145aa53733d2ab2d0f985b7b983b9151a5f0543ffe0d5c83ad",
    "source": "https://github.com/hexdump0815/linux-mainline-mediatek-mt81xx-kernel",
    "license": "GPL-2.0-only (the Linux kernel)",
}

# flavour -> Debian sources (None: trixie, trixie-updates, trixie-security); not used by chromebook
DEBIAN_SOURCES = {
    "stable": None,
    "backports": [("https://deb.debian.org/debian", "trixie-backports")],
}
FLAVOURS = ("chromebook", "stable", "backports")
OWN_FLAVOURS = tuple(mainline.FLAVOURS)  # built here from source, for the board "chromebooks"


class Kernel:
    def __init__(self, flavour, version, image, moddir, dtbdir, config, builtin, package_version,
                 origin):
        self.flavour = flavour
        self.version = version      # e.g. 6.12.118+deb13-arm64
        self.image = image          # uncompressed arm64 Image
        self.moddir = moddir        # has kernel/
        self.dtbdir = dtbdir        # has <vendor>/<board>.dtb
        self.config = config
        self.builtin = builtin      # modules.builtin
        self.package_version = package_version
        self.origin = origin        # where it came from (recorded in the image's .json)

    def config_value(self, name):
        """Value of CONFIG_<name> ("y", "m", ...) or None when unset."""
        with open(self.config) as f:
            for line in f:
                if line.startswith("CONFIG_%s=" % name):
                    return line.split("=", 1)[1].strip()
        return None


def _first(patterns, what):
    for p in patterns:
        hits = sorted(glob.glob(p))
        if hits:
            return hits[0]
    raise SystemExit("kernel packages hold no %s (looked for %s)" % (what, ", ".join(patterns)))


def _unpack_release(tarball, version, dest):
    """Extract the kernel, its config, device trees and modules from a release tarball."""
    wanted = ("boot/Image-" + version, "boot/config-" + version, "boot/dtb-%s/" % version,
              "lib/modules/%s/kernel/" % version, "lib/modules/%s/modules." % version)
    if os.path.exists(dest):
        shutil.rmtree(dest)
    os.makedirs(dest)
    with tarfile.open(tarball, "r:gz") as tf:
        for m in tf:
            name = m.name[2:] if m.name.startswith("./") else m.name
            # regular files only, at the listed places: no links, no paths leading elsewhere
            if not m.isfile() or not name.startswith(wanted) or ".." in name.split("/"):
                continue
            out = os.path.join(dest, name)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with tf.extractfile(m) as src, open(out, "wb") as f:
                shutil.copyfileobj(src, f)


def fetch_chromebook(cache, pkgs):
    spec = CHROMEBOOK
    version = spec["version"]
    cdir = os.path.join(cache, "chromebook-kernel")
    os.makedirs(cdir, exist_ok=True)
    tarball = os.path.join(cdir, version + ".tar.gz")
    if not os.path.exists(tarball) or debs.sha256_file(tarball) != spec["sha256"]:
        debs.log("download chromebook kernel %s from %s" % (version, spec["url"]))
        debs.fetch(spec["url"], tarball)
    got = debs.sha256_file(tarball)
    if got != spec["sha256"]:
        os.unlink(tarball)
        raise SystemExit("the chromebook kernel download does not match its pinned SHA256\n"
                         "  expected %s\n  got      %s\nThe release was changed or the download is "
                         "damaged; nothing was used." % (spec["sha256"], got))
    root = os.path.join(pkgs, "chromebook-kernel")
    stamp = os.path.join(root, ".perch-version")
    if not (os.path.exists(stamp) and open(stamp).read() == spec["sha256"]):
        debs.log("unpack chromebook kernel " + version)
        _unpack_release(tarball, version, root)
        with open(stamp, "w") as f:
            f.write(spec["sha256"])

    def need(rel):
        p = os.path.join(root, rel)
        if not os.path.exists(p):
            raise SystemExit("the chromebook kernel tarball holds no " + rel)
        return p

    return Kernel("chromebook", version, need("boot/Image-" + version),
                  need("lib/modules/" + version), need("boot/dtb-" + version),
                  need("boot/config-" + version), need("lib/modules/%s/modules.builtin" % version),
                  version, dict(spec))


def fetch_own(flavour, cache, pkgs):
    built = mainline.build(flavour, cache=cache, build_root=os.path.dirname(pkgs))
    return Kernel(flavour, built.release, built.image, built.moddir, built.dtbdir, built.config,
                  built.builtin, mainline.SOURCE["version"],
                  {"source": "mainline Linux built by perch (kernel/*.config)",
                   "url": mainline.SOURCE["url"], "sha256": mainline.SOURCE["sha256"],
                   "fragments": mainline.fragment_names(flavour),
                   "license": "GPL-2.0-only (the Linux kernel)"})


def fetch(flavour, cache, pkgs, refresh=False, record=None):
    """Download and unpack the arm64 kernel of a flavour; record(archive, name) notes each package.
    Perch's own flavour is built from source."""
    if flavour == "chromebook":
        return fetch_chromebook(cache, pkgs)
    if flavour in OWN_FLAVOURS:
        return fetch_own(flavour, cache, pkgs)
    if flavour not in DEBIAN_SOURCES:
        raise SystemExit("unknown kernel %r (choose from %s)" % (flavour, ", ".join(OWN_FLAVOURS + FLAVOURS)))
    if DEBIAN_SOURCES[flavour] is None:
        arc = debs.Archive(cache, refresh=refresh)
    else:
        arc = debs.Archive(cache, sources=DEBIAN_SOURCES[flavour], refresh=refresh)
    meta = arc.get("linux-image-arm64")
    deps = [d.strip().split(" ")[0] for d in meta["Depends"].split(",")]
    image_pkg = next(d for d in deps if d.startswith("linux-image-"))
    version = image_pkg[len("linux-image-"):]
    split = "linux-modules-" + version in arc.packages
    names = (["linux-%s-%s" % (p, version) for p in ("binary", "modules", "base")] if split
             else [image_pkg])
    roots = []
    for n in names:
        if record:
            record(arc, n)
        roots.append(debs.unpacked(arc, n, pkgs))

    def paths(*rel):
        return [os.path.join(r, x) for r in roots for x in rel]

    image = _first(paths("boot/vmlinuz-" + version, "usr/lib/modules/%s/vmlinuz" % version), "kernel image")
    moddir = os.path.dirname(_first(paths("usr/lib/modules/%s/kernel" % version), "modules"))
    dtbdir = _first(paths("usr/lib/linux-image-" + version, "usr/lib/modules/%s/dtb" % version), "device trees")
    config = _first(paths("boot/config-" + version, "usr/lib/modules/%s/config" % version), "config")
    builtin = _first(paths("usr/lib/modules/%s/modules.builtin" % version), "modules.builtin")
    st = arc.get(names[0])
    return Kernel(flavour, version, image, moddir, dtbdir, config, builtin, st["Version"],
                  {"source": "Debian " + st["_suite"], "version": st["Version"],
                   "license": "GPL-2.0-only (the Linux kernel)"})
