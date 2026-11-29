# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Perch's own kernel, built from a pinned mainline release (a proof of concept: the kernel flavours
perch). No root, no cross compiler: clang and lld build it; flex and bison come from
Debian's amd64 packages when the host has none.

The configuration is "make allnoconfig" plus the fragments in kernel/ (see kernel/README.md). The
build stops when a line of a fragment did not end up in the final configuration. Everything is built
in. The result is cached in build/kernel/<flavour>/ and built again only when the source, a
fragment or the toolchain changed."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import time

from . import debs
from .debs import log

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRAGMENT_DIR = os.path.join(REPO, "kernel")
PATCH_DIR = os.path.join(FRAGMENT_DIR, "patches")  # Perch's changes to the kernel (GPL-2.0-only)

SOURCE = {
    "version": "6.18.34",
    "url": "https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.18.34.tar.xz",
    # as listed in https://cdn.kernel.org/pub/linux/kernel/v6.x/sha256sums.asc
    "sha256": "640c4732fb42842166db97e032c1fe7e5ff72c85a8982c75b40f74be3555d760",
}

# One kernel for every arm64 Chromebook mainline knows: the fragments, in the order applied (a later
# one wins). COMMON ends with the firmware's framebuffer; DISPLAY adds the SoCs' own display drivers.
SOCS = ["mediatek", "mt8173", "mt8183", "mt8186", "mt8188", "mt8192", "mt8195", "rk3399", "qcom", "sc7180",
        "sc7280"]
COMMON = ["perch-base", "chromebook"] + SOCS + ["qemu", "display-fb"]
DISPLAY = ["display-drm", "mediatek-drm", "rockchip-drm", "qcom-drm"]
FLAVOURS = {"perch": COMMON + DISPLAY}
# not offered by "perch build": built to see what the display drivers cost ("python3 -m perch.mainline")
MEASURE = {"perch-nodisplay": COMMON}

# host tools the kernel build needs that a desktop often lacks: command -> Debian package
HOST_PACKAGES = {"flex": "flex", "bison": "bison"}
HOST_SOURCES = [("https://deb.debian.org/debian", "trixie")]
OLDEST_LLVM = 15  # the oldest LLVM Linux 6.18 accepts
BUILD_FORMAT = 1  # bump to build cached kernels again after a change of how they are built

_LINE = re.compile(r"^(CONFIG_[A-Za-z0-9_]+)=(.*)$")
_UNSET = re.compile(r"^# (CONFIG_[A-Za-z0-9_]+) is not set$")


class BuildError(SystemExit):
    pass


# ---------------------------------------------------------------- configuration

def parse_config(text):
    """{symbol: value} of a fragment or a .config; "n" for a symbol that is switched off."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        m = _LINE.match(line)
        if m:
            out[m.group(1)] = m.group(2)
            continue
        m = _UNSET.match(line)
        if m:
            out[m.group(1)] = "n"
        elif line and not line.startswith("#"):
            raise BuildError("not a configuration line: %r" % line)
    return out


def fragment_names(flavour):
    return list(FLAVOURS.get(flavour) or MEASURE[flavour])


def requested_config(flavour, directory=FRAGMENT_DIR):
    """What the fragments of a flavour ask for, a later fragment winning."""
    out = {}
    for name in fragment_names(flavour):
        with open(os.path.join(directory, name + ".config")) as f:
            out.update(parse_config(f.read()))
    out["CONFIG_LOCALVERSION"] = '"-%s"' % flavour
    return out


def allconfig_text(requested):
    return "".join("# %s is not set\n" % k if v == "n" else "%s=%s\n" % (k, v)
                   for k, v in requested.items())


def config_problems(requested, final_text):
    """The requested lines that the final .config does not honour, as readable strings."""
    final = parse_config(final_text)
    bad = []
    for key, want in requested.items():
        got = final.get(key, "n")
        if got != want:
            bad.append("%s: asked for %s, got %s" % (key, want, got))
    return bad


# ---------------------------------------------------------------- source and tools

def patches(directory=PATCH_DIR):
    """Perch's patches to the kernel source, in the order applied (by name)."""
    return sorted(os.path.join(directory, n) for n in os.listdir(directory) if n.endswith(".patch")) \
        if os.path.isdir(directory) else []


def source_id():
    """What the unpacked source is made of: the release's SHA256 and those of the patches."""
    return " ".join([SOURCE["sha256"]] + [debs.sha256_file(p) for p in patches()])


def fetch_source(cache, root):
    """Download (SHA256 pinned), unpack and patch the kernel source; returns its directory."""
    cdir = os.path.join(cache, "linux")
    os.makedirs(cdir, exist_ok=True)
    name = os.path.basename(SOURCE["url"])
    tarball = os.path.join(cdir, name)
    src = os.path.join(root, "src", name[:-len(".tar.xz")])
    stamp = src + ".perch-sha256"
    want = source_id()
    if os.path.isdir(src) and os.path.exists(stamp):
        with open(stamp) as f:
            if f.read() == want:
                return src
    if not os.path.exists(tarball) or debs.sha256_file(tarball) != SOURCE["sha256"]:
        log("download %s" % SOURCE["url"])
        debs.fetch(SOURCE["url"], tarball)
    got = debs.sha256_file(tarball)
    if got != SOURCE["sha256"]:
        os.unlink(tarball)
        raise BuildError("the kernel source download does not match its pinned SHA256\n  expected %s\n"
                         "  got      %s" % (SOURCE["sha256"], got))
    # unpacked into a new, empty directory of its own, then moved into place
    fresh = os.path.join(root, "src", ".unpack")
    shutil.rmtree(fresh, ignore_errors=True)
    shutil.rmtree(src, ignore_errors=True)
    os.makedirs(fresh)
    log("unpack %s" % name)
    subprocess.run(["tar", "-C", fresh, "-xJf", tarball], check=True)
    os.rename(os.path.join(fresh, os.path.basename(src)), src)
    os.rmdir(fresh)
    for patch in patches():
        log("kernel patch " + os.path.basename(patch))
        r = subprocess.run(["patch", "-d", src, "-p1", "--forward", "--fuzz=0", "-i", patch],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise BuildError("the patch %s does not apply:\n%s%s" % (patch, r.stdout, r.stderr))
    with open(stamp, "w") as f:
        f.write(want)
    return src


def find_llvm(which=shutil.which):
    """The value of make's LLVM= for the newest complete LLVM toolchain: "1" (unversioned names) or
    "-NN" (Debian's and Ubuntu's versioned names)."""
    tools = ("clang", "ld.lld", "llvm-ar", "llvm-nm", "llvm-objcopy", "llvm-objdump", "llvm-readelf",
             "llvm-strip")
    if all(which(t) for t in tools):
        return "1"
    for n in range(40, OLDEST_LLVM - 1, -1):
        if all(which("%s-%d" % (t, n)) for t in tools):
            return "-%d" % n
    raise BuildError("no complete LLVM toolchain (clang, lld and the llvm tools, version %d or newer):\n"
                     "  sudo apt install clang lld llvm" % OLDEST_LLVM)


def host_tools(cache, build_root):
    """Environment additions that make flex and bison available. What the host lacks is unpacked from
    Debian's amd64 packages into build/hosttools/ (nothing is installed)."""
    missing = [t for t in HOST_PACKAGES if not shutil.which(t)]
    for t in ("make", "m4", "bc"):
        if not shutil.which(t):
            raise BuildError("%s is missing: sudo apt install make m4 bc" % t)
    if not missing:
        return {}
    if os.uname().machine != "x86_64":
        raise BuildError("missing %s: sudo apt install %s" % (", ".join(missing), " ".join(missing)))
    root = os.path.abspath(os.path.join(build_root, "hosttools"))  # make runs elsewhere
    dirs = {t: os.path.join(root, HOST_PACKAGES[t]) for t in missing}
    if not all(os.path.exists(os.path.join(d, "usr", "bin", t)) for t, d in dirs.items()):
        arc = debs.Archive(cache, sources=HOST_SOURCES, arch="amd64")
        for t in missing:
            debs.unpacked(arc, HOST_PACKAGES[t], root)
    env = {"PATH": os.pathsep.join([os.path.join(d, "usr", "bin") for d in dirs.values()]
                                   + [os.environ.get("PATH", "")])}
    if "bison" in dirs:
        env["BISON_PKGDATADIR"] = os.path.join(dirs["bison"], "usr", "share", "bison")
    return env


def make_env(extra):
    """The environment for make: nothing of the caller's kernel build settings, and a fixed build
    identity, so the image does not carry the builder's user and host name."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("KBUILD_", "MAKE", "MFLAGS")) and
           k not in ("ARCH", "LLVM", "CROSS_COMPILE", "CC", "LD", "LOCALVERSION", "KCFLAGS", "KCONFIG_CONFIG")}
    env.update(extra)
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "0") or "0")
    env.update({"KBUILD_BUILD_TIMESTAMP": time.strftime("%a %b %e %H:%M:%S UTC %Y", time.gmtime(epoch)),
                "KBUILD_BUILD_USER": "perch", "KBUILD_BUILD_HOST": "perch", "KBUILD_BUILD_VERSION": "1",
                "LC_ALL": "C"})
    return env


# ---------------------------------------------------------------- build

class Built:
    """A built kernel's files, all in dist/."""

    def __init__(self, dist, release):
        self.dist = dist
        self.release = release                       # uname -r
        self.image = os.path.join(dist, "Image")
        self.config = os.path.join(dist, "config")
        self.moddir = os.path.join(dist, "modules")  # empty: nothing is a module
        self.builtin = os.path.join(dist, "modules", "modules.builtin")
        self.modinfo = os.path.join(dist, "modules.builtin.modinfo")
        self.dtbdir = os.path.join(dist, "dtb")      # <vendor>/<board>.dtb


def _run(cmd, env, logf):
    logf.write(("$ %s\n" % " ".join(cmd)).encode())
    logf.flush()
    r = subprocess.run(cmd, env=env, stdout=logf, stderr=subprocess.STDOUT)
    if r.returncode != 0:
        with open(logf.name, errors="replace") as f:
            tail = f.read().splitlines()[-30:]
        raise BuildError("the kernel build failed (full log: %s):\n%s" % (logf.name, "\n".join(tail)))


def build(flavour, cache=None, build_root=None, jobs=None):
    """Build (or reuse) the kernel of a flavour; returns Built."""
    cache = cache or os.path.join(REPO, "cache")
    build_root = build_root or os.path.join(REPO, "build")
    requested = requested_config(flavour)
    root = os.path.join(build_root, "kernel")
    work = os.path.join(root, flavour)
    obj, dist = os.path.join(work, "obj"), os.path.join(work, "dist")
    llvm = find_llvm()
    clang = "clang" if llvm == "1" else "clang" + llvm
    compiler = subprocess.run([clang, "--version"], capture_output=True, text=True, check=True).stdout
    stamp = hashlib.sha256(json.dumps(
        [BUILD_FORMAT, source_id(), sorted(requested.items()), compiler.splitlines()[0],
         os.environ.get("SOURCE_DATE_EPOCH", "0")]).encode()).hexdigest()
    stampfile = os.path.join(dist, ".perch-stamp")
    if os.path.exists(stampfile):
        with open(stampfile) as f:
            have = f.read().split()
        if have[:1] == [stamp] and os.path.exists(os.path.join(dist, "Image")):
            log("kernel %s: using the build in %s" % (have[1], os.path.relpath(dist, REPO)))
            return Built(dist, have[1])

    t0 = time.time()
    env = make_env(host_tools(cache, build_root))
    src = fetch_source(cache, root)
    # Objects built from other sources are thrown away: a file that lost a patch is older than its object
    # again, and make would keep the patched one.
    built_from = os.path.join(work, "source-id")
    if os.path.isdir(obj):
        old = ""
        if os.path.exists(built_from):
            with open(built_from) as f:
                old = f.read()
        if old != source_id():
            shutil.rmtree(obj)
    os.makedirs(obj, exist_ok=True)
    with open(built_from, "w") as f:
        f.write(source_id())
    allconfig = os.path.join(work, "allconfig")
    with open(allconfig, "w") as f:
        f.write(allconfig_text(requested))
    make = ["make", "-C", src, "O=" + obj, "ARCH=arm64", "LLVM=" + llvm,
            "-j%d" % (jobs or os.cpu_count() or 4)]
    logpath = os.path.join(work, "build.log")
    log("kernel %s (%s): building, log in %s" % (SOURCE["version"], flavour, os.path.relpath(logpath, REPO)))
    with open(logpath, "wb") as logf:
        _run(make + ["allnoconfig", "KCONFIG_ALLCONFIG=" + allconfig], env, logf)
        with open(os.path.join(obj, ".config")) as f:
            bad = config_problems(requested, f.read())
        if bad:
            raise BuildError("the configuration fragments were not honoured (a dependency is missing, or "
                             "the option is gone):\n  " + "\n  ".join(bad))
        _run(make + ["Image", "dtbs", "modules.builtin", "modules.builtin.modinfo"], env, logf)
    with open(os.path.join(obj, "include", "config", "kernel.release")) as f:
        release = f.read().strip()

    shutil.rmtree(dist, ignore_errors=True)
    os.makedirs(os.path.join(dist, "modules", "kernel"))
    shutil.copy(os.path.join(obj, "arch", "arm64", "boot", "Image"), os.path.join(dist, "Image"))
    shutil.copy(os.path.join(obj, ".config"), os.path.join(dist, "config"))
    shutil.copy(os.path.join(obj, "modules.builtin"), os.path.join(dist, "modules", "modules.builtin"))
    shutil.copy(os.path.join(obj, "modules.builtin.modinfo"), os.path.join(dist, "modules.builtin.modinfo"))
    dts = os.path.join(obj, "arch", "arm64", "boot", "dts")
    for vendor in sorted(os.listdir(dts)):
        names = [n for n in sorted(os.listdir(os.path.join(dts, vendor))) if n.endswith(".dtb")] \
            if os.path.isdir(os.path.join(dts, vendor)) else []
        if names:
            os.makedirs(os.path.join(dist, "dtb", vendor))
        for n in names:
            shutil.copy(os.path.join(dts, vendor, n), os.path.join(dist, "dtb", vendor, n))
    with open(stampfile, "w") as f:
        f.write("%s %s\n" % (stamp, release))
    log("kernel %s built in %.0f s: Image %.1f MiB" %
        (release, time.time() - t0, os.path.getsize(os.path.join(dist, "Image")) / 1048576))
    return Built(dist, release)


if __name__ == "__main__":
    import sys
    for name in sys.argv[1:] or list(FLAVOURS):
        b = build(name)
        print("%s: Image %d bytes (%.2f MiB), %s" % (name, os.path.getsize(b.image),
                                                     os.path.getsize(b.image) / 1048576, b.dist))
