# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""perch-gui: build the graphical menu (menu/, LVGL 9.6.0, freestanding aarch64, no libc).

    build(out=build/gui/perch-gui, log=print) -> path of the binary
    python3 -m perch.gui                       builds it into build/gui/perch-gui

Objects are cached in build/gui/obj: an object is rebuilt when its source, one of the headers it
includes (clang -MMD) or the compiler command line changed. Compilation runs in parallel.
"""

import concurrent.futures
import hashlib
import os
import shlex
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MENU = os.path.join(ROOT, "menu")
BUILD = os.path.join(ROOT, "build", "gui")
DEFAULT_OUT = os.path.join(BUILD, "perch-gui")
TOOLS_HINT = "perch-gui needs clang and lld: sudo apt install clang lld"

# Compiler options: no host headers, no libc, no PIC, sections for --gc-sections.
COMMON = [
    "--target=aarch64-linux-gnu", "-ffreestanding", "-nostdlib", "-nostdinc",
    "-O2", "-fno-stack-protector", "-fno-pic", "-fno-pie",
    "-ffunction-sections", "-fdata-sections",
    "-I", MENU, "-I", os.path.join(MENU, "shim"),
    "-DLV_CONF_INCLUDE_SIMPLE=1",
]
# Only our own sources get warnings; LVGL is compiled quietly (its own tree is not ours to fix).
OWN_FLAGS = ["-Wall", "-Wextra", "-Wno-unused-parameter"]
LVGL_FLAGS = ["-w"]
LIBC_FLAGS = ["-fno-builtin", "-mllvm", "-disable-loop-idiom-all"]
LINK_FLAGS = ["--target=aarch64-linux-gnu", "-nostdlib", "-static", "-fuse-ld=lld",
              "-Wl,--gc-sections", "-Wl,--strip-all", "-Wl,-z,norelro", "-O2"]


def _tools():
    clang = shutil.which("clang")
    lld = shutil.which("ld.lld") or shutil.which("lld")
    if not clang or not lld:
        raise SystemExit(TOOLS_HINT)
    return clang


def _sources():
    """menu/*.c plus everything vendored under menu/lvgl/src (sorted, relative to menu/)."""
    out = []
    for name in sorted(os.listdir(MENU)):
        if name.endswith(".c"):
            out.append(name)
    for dirpath, _dirs, files in os.walk(os.path.join(MENU, "lvgl", "src")):
        for f in sorted(files):
            if f.endswith(".c"):
                out.append(os.path.relpath(os.path.join(dirpath, f), MENU))
    return sorted(out)


def _obj_name(src):
    return src.replace(os.sep, "__")[:-2] + ".o"


def _flags_for(src):
    if src.startswith(os.path.join("lvgl", "")):
        return LVGL_FLAGS
    if src == "perch-libc.c":
        return LIBC_FLAGS + OWN_FLAGS
    return OWN_FLAGS


def _stamp(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _deps(dfile):
    """Header paths listed in a make-style dependency file written by clang -MMD."""
    try:
        with open(dfile) as f:
            text = f.read().replace("\\\n", " ")
    except OSError:
        return None
    _, _, rest = text.partition(":")
    return [p for p in shlex.split(rest) if p]


def _up_to_date(obj, cmd_stamp, dfile):
    if not os.path.exists(obj) or not os.path.exists(obj + ".cmd"):
        return False
    with open(obj + ".cmd") as f:
        if f.read() != cmd_stamp:
            return False
    deps = _deps(dfile)
    if deps is None:
        return False
    otime = os.path.getmtime(obj)
    for d in deps:
        if not os.path.exists(d) or os.path.getmtime(d) > otime:
            return False
    return True


def _compile(clang, src, obj, log):
    cmd = [clang] + COMMON + _flags_for(src) + ["-c", os.path.join(MENU, src), "-o", obj,
                                                 "-MMD", "-MF", obj + ".d"]
    cmd_stamp = _stamp(" ".join(cmd))
    dfile = obj + ".d"
    if _up_to_date(obj, cmd_stamp, dfile):
        return False
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("perch-gui: compile failed: %s\n%s" % (src, (r.stderr or r.stdout)[-4000:]))
    with open(obj + ".cmd", "w") as f:
        f.write(cmd_stamp)
    return True


def build(out=DEFAULT_OUT, log=print):
    """Builds the menu binary at OUT (created with its directories). Returns OUT."""
    clang = _tools()
    objdir = os.path.join(BUILD, "obj")
    os.makedirs(objdir, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    srcs = _sources()
    objs = [os.path.join(objdir, _obj_name(s)) for s in srcs]
    # the resource directory of clang holds stddef.h and friends: the only host headers used
    res = subprocess.run([clang, "-print-resource-dir"], capture_output=True, text=True, check=True)
    resdir = res.stdout.strip()
    global COMMON
    if "-isystem" not in COMMON:
        COMMON = COMMON + ["-isystem", os.path.join(resdir, "include")]

    workers = max(1, os.cpu_count() or 1)
    rebuilt = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(_compile, clang, s, o, log): s for s, o in zip(srcs, objs)}
        for fut in concurrent.futures.as_completed(futs):
            if fut.result():
                rebuilt.append(futs[fut])

    link_cmd = [clang] + LINK_FLAGS + ["-o", out + ".tmp"] + objs
    link_stamp = _stamp(" ".join(link_cmd))
    stamp_path = os.path.join(BUILD, "link.cmd")
    prev = open(stamp_path).read() if os.path.exists(stamp_path) else ""
    if rebuilt or not os.path.exists(out) or prev != link_stamp:
        r = subprocess.run(link_cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit("perch-gui: link failed\n%s" % (r.stderr or r.stdout)[-4000:])
        os.replace(out + ".tmp", out)
        with open(stamp_path, "w") as f:
            f.write(link_stamp)
    size = os.path.getsize(out)
    log("perch-gui: %s, %d bytes, %d object(s) rebuilt of %d" % (os.path.relpath(out, ROOT), size,
                                                                  len(rebuilt), len(srcs)))
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    out = argv[0] if argv else DEFAULT_OUT
    build(os.path.abspath(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
