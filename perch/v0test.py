# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""The v0 acceptance test: Perch on a USB stick, installed on a fake Chromebook disk, Debian
installed beside it, and the fallback and update paths. Run it as

    python3 -m perch.v0test [--image IMG] [--newer-image IMG] [--stage NAME]... [--from-stage NAME]
                            [--install-timeout HOURS] [--work-dir DIR] [--fresh] [--internal-mib N]

Stages run in order (a single letter or the name works): usb (a), handover, install (b), internal (c),
media, debian (d), boot-debian (e), fallback (f), states (b2). "media" runs only when asked for
(--stage media): the bundled Debian installer must find its installation media. Each one is a separate
step; they share the disk files in the work directory (default build/test/v0 under the project), so they
can run in several invocations. A stage that needs an earlier one checks the disks and stops if they are not
in the state it expects. "states" changes which kernel slot boots, so it runs last by default.

Boots: the kernel and initramfs come from the signed kpart of the boot partition, chosen and
counted by perch/fakefw.py (a stand-in for the Chromebook firmware on the image file). QEMU is
"virt" with cortex-a53, virtio-gpu, qemu-xhci with usb-kbd and usb-tablet, user networking, and
the serial console on stdio. The USB stick is usb-storage; the internal disk is a raw sparse file on virtio-blk,
32 GiB unless --internal-mib says otherwise. Screenshots go through QMP to build/test/v0/shots, one serial log per
boot to build/test/v0/logs. The checks are listed in build/test/v0/summary.txt.

Not verified until the on-device code exists: the menu texts this file looks for (the keys and
prompts are those of initramfs/menu.sh, init and selfinstall.sh."""

import argparse
import hashlib
import http.server
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib

from . import __version__, fakefw, image, install, qemutest, qmp
from .build import REPO
from .debs import log

WORK_DEFAULT = os.path.join(REPO, "build", "test", "v0")
IMAGE_DEFAULT = os.path.join(REPO, "out", image.image_name("perch", "img"))
INTERNAL_BYTES = 32 << 30
INTERNAL_PARTS = ("PERCH-KERN-A", "PERCH-KERN-B", "PERCH", "DEBIAN-ISO", "PERCH-ISO")
KERN_MIN_SECTORS, PERCH_MIN_SECTORS = 64 * 2048, 128 * 2048  # the least an install makes them
LINUX_FS_GUID = qemutest.LINUX_FS_GUID
CONSOLE = "ttyAMA0"
GUEST_HOST = "10.0.2.2"  # the host as seen from QEMU's user networking

# what the menu prints for the letter e: the command line, then a "> " prompt for the new one
EDIT_RE = r"Command line \(empty line keeps it\):\r?\n  (?P<shown>[^\r\n]*)\r?\n> "
KERNEL_HANDOVER_RE = r"kexec: loaded|kexec -l failed|Boot failed"
CONSOLE_BEFORE_KEXEC_RE = r"console (\w+) mode|Boot failed"  # Perch says the first just before kexec
# the text installer of the bundled Debian ISO, which the stage "handover" starts, and its first screen
TEXT_INSTALLER = r"^Install\s*(\[|$)"
INSTALLER_FIRST_SCREEN = r"Select a language"
# the installer partitions of a stick or disk: DEBIAN-ISO, PERCH-ISO, PERCH-ISO-2, ...
ISO_NAME = re.compile(r"DEBIAN-ISO|PERCH-ISO(-[0-9]+)?")
# the installer's network question (only the installation media lead to it) and the media errors
MEDIA_OK = r"Configure the network|enter the hostname|hostname for this system"
MEDIA_FAIL = (r"media couldn't be detected|No device for installation media|Load drivers from removable media|"
              r"not a Debian CD|Detect and mount installation media.*failed")
MEDIA_EXTRAS = "locale=en_US.UTF-8 keymap=us"  # the words the media check adds before the --- word
MEDIA_WAIT = 1200  # seconds after kexec for the installer to ask its first question

STAGE_ORDER = ["usb", "handover", "install", "internal", "media", "capture", "repair", "debian-stick",
               "debian-perch-stick", "debian", "boot-debian", "fallback", "states"]
ON_REQUEST = ("media", "capture", "debian-stick", "debian-perch-stick")
CORE_STAGES = (("usb",), ("handover",), ("install", "internal"))  # --core: each group on disks of its own, at the same time
CAPTURE_WAIT = 300  # seconds after kexec: the installer's start under emulation and most of the 3 minutes  # not part of a run of all stages: it installs a system, as "debian" does
STAGE_LETTERS = {"a": "usb", "b": "install", "c": "internal", "d": "debian", "e": "boot-debian",
                 "f": "fallback", "b2": "states", "r": "repair"}
DEBIAN_INSTALLER = r"^Install Debian 13"
DEBIAN_SYSTEM = r"^Debian 13(?![\w.])"
LINUX_DATA_GUID = "0FC63DAF-8483-4772-8E79-3D69D8477DE4"  # what Debian's guided partitioning leaves
# damage name -> (cgpt arguments per kernel partition number, boot flags after the repair)
DAMAGE = {
    "types": ({1: ["-t", LINUX_DATA_GUID], 2: ["-t", LINUX_DATA_GUID]},
              {"PERCH-KERN-A": (2, 0, 1), "PERCH-KERN-B": (1, 0, 1)}),
    "priorities": ({1: ["-P", "0", "-T", "0", "-S", "1"], 2: ["-P", "0", "-T", "0", "-S", "0"]},
                   {"PERCH-KERN-A": (2, 0, 1), "PERCH-KERN-B": (0, 0, 0)}),
}
MENU_BLUE = bytes((0x2f, 0x6f, 0xb3))  # the selection bar and the countdown
COUNTDOWN_ROWS = (0.55, 0.85)  # where only the countdown is blue: the list ends above, the footer starts below
COUNTDOWN_PIXELS = 3000  # the large number and the name have more
GTK_COLOURS = 200  # the installer's banner has more; a text console has a handful


class StageFail(Exception):
    """A stage cannot go on: recorded as a FAIL check and the run stops."""


# ---------------------------------------------------------------- pure helpers (unit tested)

def edit_cmdline(shown, extras, console=CONSOLE):
    """The command line the 'e' editor gets: extras go before the "---" word, console=... after
    it (the installed system gets it). Raises ValueError without a "---" word."""
    words = shown.split()
    if "---" not in words:
        raise ValueError("the command line has no '---' word: %r" % shown)
    i = words.index("---")
    tail = words[i + 1:]
    if not any(w == "console=" + console for w in tail):
        tail = tail + ["console=" + console]
    return " ".join(words[:i] + extras.split() + ["---"] + tail)


def preseed_text(root_password, user, user_password):
    """Preseed for a fully automatic minimal install on the internal disk. No bootloader: Perch
    boots the plain kernel from /boot (the installer finds no EFI and cannot install grub).
    Test values only; they are written by the test run and never printed."""
    return "\n".join([
        "# Perch v0 acceptance: automatic minimal installation into the free space of /dev/vda",
        "d-i debconf/priority string critical",
        "d-i debian-installer/locale string en_US.UTF-8",
        "d-i keyboard-configuration/xkb-keymap select us",
        "d-i netcfg/choose_interface select auto",
        "d-i netcfg/get_hostname string perch-debian",
        "d-i netcfg/get_domain string local",
        "d-i mirror/protocol string http",
        "d-i mirror/country string manual",
        "d-i mirror/http/hostname string deb.debian.org",
        "d-i mirror/http/directory string /debian",
        "d-i mirror/http/proxy string",
        "d-i clock-setup/utc boolean true",
        "d-i time/zone string UTC",
        "d-i clock-setup/ntp boolean false",
        # the Perch partitions and the DEBIAN-ISO the installer boots from are never touched:
        # only the largest free space is partitioned, and the source ISO stays mounted
        "d-i partman/unmount_active boolean false",
        # no partman-auto/disk here: naming a disk makes the installer use the whole of it
        "d-i partman-auto/init_automatically_partition select biggest_free",
        "d-i partman-auto/choose_recipe select atomic",
        "d-i partman-partitioning/confirm_write_new_label boolean true",
        "d-i partman/choose_partition select finish",
        "d-i partman/confirm boolean true",
        "d-i partman/confirm_nooverwrite boolean true",
        "d-i passwd/root-login boolean true",
        "d-i passwd/root-password password %s" % root_password,
        "d-i passwd/root-password-again password %s" % root_password,
        "d-i passwd/make-user boolean true",
        "d-i passwd/user-fullname string Perch test user",
        "d-i passwd/username string %s" % user,
        "d-i passwd/user-password password %s" % user_password,
        "d-i passwd/user-password-again password %s" % user_password,
        "tasksel tasksel/first multiselect",
        "d-i pkgsel/include string",
        "d-i pkgsel/upgrade select none",
        "popularity-contest popularity-contest/participate boolean false",
        "d-i nobootloader/confirmation_common boolean true",
        "d-i finish-install/reboot_in_progress note",
        "d-i debian-installer/exit/poweroff boolean true",
        "",
    ])


def installer_extras(port):
    """Kernel command line words that start the preseeded installer (before the --- word)."""
    return ("auto=true priority=critical DEBIAN_FRONTEND=text "
            "preseed/url=http://%s:%d/preseed.cfg" % (GUEST_HOST, port))


def check_install_layout(internal, usb, kern_min=KERN_MIN_SECTORS, perch_min=PERCH_MIN_SECTORS,
                         iso="DEBIAN-ISO"):
    """The internal disk after "Install Perch" against the layout of the v0 spec, section 1.
    iso: the installer partition the internal disk must have, None for Perch alone; none is expected
    when the stick has no partition of that name. Returns the list of problems (empty when it matches)."""
    problems = []
    ug = image.read_gpt(usb)
    src = {p["name"]: dict(p) for p in ug["parts"]}
    for name, least in (("PERCH-KERN", kern_min), ("PERCH", perch_min)):  # the lite stick's are smaller
        src[name]["size"] = max(src[name]["size"], least)
    want = [
        ("PERCH-KERN-A", image.CROS_KERNEL_GUID, src["PERCH-KERN"], (2, 0, 1)),
        ("PERCH-KERN-B", image.CROS_KERNEL_GUID, src["PERCH-KERN"], (1, 0, 1)),
        ("PERCH", image.BASIC_DATA_GUID, src["PERCH"], None),
    ]
    if iso is not None and iso in src:
        want.append((iso, image.BASIC_DATA_GUID, src[iso], None))
    got = image.read_gpt(internal)["parts"]
    if [p["name"] for p in got] != [w[0] for w in want]:
        return ["partition names are %s, want %s" % ([p["name"] for p in got], [w[0] for w in want])]
    for p, (name, typ, s, flags) in zip(got, want):
        if p["type"] != typ:
            problems.append("%s: type %s, want %s" % (name, p["type"], typ))
        if p["size"] != s["size"]:
            problems.append("%s: %d sectors, want %d" % (name, p["size"], s["size"]))
        if flags is not None:
            fl = flags_of(p["attrs"])
            if fl != flags:
                problems.append("%s: priority %d tries %d successful %d, want %s"
                                % ((name,) + fl + (flags,)))
    return problems


def iso_partitions(path):
    """The installer partitions of a disk image (DEBIAN-ISO, PERCH-ISO, PERCH-ISO-2, ...), in GPT order."""
    return [p["name"] for p in image.read_gpt(path)["parts"] if ISO_NAME.fullmatch(p["name"] or "")]


def parse_install_question(text):
    """What "Choose what to install" offers, from its text up to the "Choose by number" prompt: (default,
    options, too_large). default is the ISO partition name that Enter installs (None: Perch only). options
    are (number, title) pairs; too_large holds the titles under "Too large for this disk:", which have no
    number. Raises ValueError when no choice is marked "(default)"."""
    options = re.findall(r"^[ \t]*(\d+)\) (.*?)[ \t\r]*$", text, re.M)
    defaults = [t for _n, t in options if t.endswith("(default)")]
    if not defaults:
        raise ValueError("the install question has no default choice: %r" % text[-200:])
    default = None if "Perch only" in defaults[0] else "DEBIAN-ISO"
    too_large, lines = [], text.splitlines()
    for i, line in enumerate(lines):
        if "Too large for this disk:" in line:
            for rest in lines[i + 1:]:
                if not rest.strip() or re.match(r"[ \t]*\d+\)", rest) or "Choose by number" in rest:
                    break
                too_large.append(rest.strip())
            break
    return default, options, too_large


def built_in_rows(view):
    """The "Install ..." rows under the "Built in" heading of a menu page, up to the next other line. An
    installer with one entry only (Ubuntu's) has no "(mN: more)"."""
    i = view.find("Built in")
    if i < 0:
        return []
    rows = []
    for line in view[i:].splitlines()[1:]:
        if not line.strip():
            continue
        if not re.match(r"[ \t]*\d+\) Install ", line):
            break
        rows.append(line.strip())
    return rows


def usb_menu_keys(installers, rescue):
    """The keys from the graphical menu's first row to its Information row. The rows are "Install Perch", one
    per installer, then "More...": Down to More, Enter, then Down to Information, which has one row more above
    it when More starts with "Rescue (Debian)"."""
    return ["down"] * (installers + 1) + ["ret"] + ["down"] * (3 if rescue else 2)


def flags_of(attrs):
    """(priority, tries, successful) of a ChromeOS kernel partition's attribute field."""
    return ((attrs >> 48) & 0xF, (attrs >> 52) & 0xF, (attrs >> 56) & 1)


def diff_snapshots(before, after):
    """Problems between two snapshot() results of the internal disk: Perch's partitions must have
    the same GPT entries and the same kernel and ISO bytes; the bundle files must match too.
    The log files on PERCH change with every boot and are not compared."""
    problems = []
    for name in INTERNAL_PARTS:
        if before["parts"].get(name) != after["parts"].get(name):
            problems.append("%s: GPT entry changed: %s -> %s" % (name, before["parts"].get(name),
                                                                 after["parts"].get(name)))
    for name, digest in before["sha"].items():
        if after["sha"].get(name) != digest:
            problems.append("%s: contents changed" % name)
    for name, digest in before["bundle"].items():
        if after["bundle"].get(name) != digest:
            problems.append("PERCH %s: changed or missing" % name)
    return problems


def png_colors(path, step=2):
    """Distinct colours in a PNG, sampling every step-th row. A text console has a few colours; a graphical
    menu with a wallpaper has thousands."""
    colours = set()
    for _y, _h, pixels in png_rows(path):
        if _y % step == 0:
            colours.update(pixels)
    return len(colours)


def png_count(path, rgb, top, bottom):
    """Pixels of exactly the colour rgb between the rows at the fractions top and bottom of the height."""
    return sum(pixels.count(rgb) for y, h, pixels in png_rows(path) if top * h <= y < bottom * h)


def png_rows(path):
    """(row number, height, the row's pixels as 3-byte RGB values) of a PNG (8-bit RGB or RGBA, not
    interlaced)."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("%s is not a PNG" % path)
    pos, idat, w = 8, [], 0
    h = ctype = depth = 0
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        if tag == b"IHDR":
            w, h, depth, ctype, _c, _f, interlace = struct.unpack(">IIBBBBB", body)
            if depth != 8 or ctype not in (2, 6) or interlace:
                raise ValueError("unsupported PNG: depth %d colour type %d" % (depth, ctype))
        elif tag == b"IDAT":
            idat.append(body)
        elif tag == b"IEND":
            break
        pos += 12 + length
    bpp = 3 if ctype == 2 else 4
    stride = w * bpp
    raw = zlib.decompress(b"".join(idat))
    prev = bytearray(stride)
    for y in range(h):
        base = y * (stride + 1)
        ft = raw[base]
        line = bytearray(raw[base + 1:base + 1 + stride])
        if ft == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif ft == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ft == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ft == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
        elif ft != 0:
            raise ValueError("bad PNG filter %d" % ft)
        yield y, h, [bytes(line[i:i + 3]) for i in range(0, stride, bpp)]
        prev = line


def manifest_version(text):
    for line in text.splitlines():
        if line.startswith("version "):
            return line.split(None, 1)[1].strip()
    return None


def file_sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def kernel_flags(path):
    """{GPT name: (priority, tries, successful)} of the ChromeOS kernel partitions."""
    return {p["name"]: flags_of(p["attrs"]) for p in image.read_gpt(path)["parts"]
            if p["type"] == image.CROS_KERNEL_GUID}


def _copy_sparse(src, dst):
    """A copy of a disk image that keeps its holes."""
    subprocess.run(["cp", "--sparse=always", src, dst], check=True)


def part_sha(path, part, sectors=None):
    """sha256 of a partition's contents, or of its first sectors."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        f.seek(part["start"] * 512)
        left = (sectors or part["size"]) * 512
        while left > 0:
            chunk = f.read(min(left, 1 << 20))
            if not chunk:
                break
            h.update(chunk)
            left -= len(chunk)
    return h.hexdigest()


def bundle_hashes(path):
    """sha256 of the bundle files on the PERCH partition of a disk: perch/current, the squashfs
    and the manifest files (not the logs, which every boot writes)."""
    fat = fakefw.perch_fat(path)
    out = {}
    for name in sorted(fat.listdir("perch")):
        if name == "current" or name.endswith(".sqfs") or name.endswith(".manifest"):
            out[name] = hashlib.sha256(fat.read("perch/" + name)).hexdigest()
    return out


def snapshot(path):
    """What the install must not change: the Perch partitions' GPT entries, their kernel and ISO
    bytes, and the bundle files."""
    gpt = image.read_gpt(path)
    snap = {"parts": {}, "sha": {}, "bundle": bundle_hashes(path)}
    for p in gpt["parts"]:
        if p["name"] in INTERNAL_PARTS:
            snap["parts"][p["name"]] = {k: p[k] for k in ("num", "type", "guid", "start", "size", "attrs")}
            if p["name"] != "PERCH":
                snap["sha"][p["name"]] = part_sha(path, p)
    return snap


def damage_fallback_copy(path):
    """Flip bytes in the middle of the squashfs bundle on the PERCH partition of a copy."""
    fat = fakefw.perch_fat(path)
    name = [n for n in fat.listdir("perch") if n.endswith(".sqfs")][0]
    off = fat.file_offset("perch/" + name, within=1 << 20)
    with open(path, "r+b") as f:
        f.seek(off)
        data = f.read(64)
        f.seek(off)
        f.write(bytes(b ^ 0xFF for b in data))
    return "perch/" + name


def remove_perch_entry(path):
    """The fallback copy with the PERCH partition's GPT entry removed."""
    num = [p["num"] for p in image.read_gpt(path)["parts"] if p["name"] == "PERCH"][0]
    fakefw.rewrite_gpt(path, fakefw.remove_entry(num))
    fakefw.check_gpt(path)


# ---------------------------------------------------------------- QEMU and the serial console

def _esc(path):
    return os.fspath(path).replace(",", ",,")


def qemu_command(sock, boot, stick=None, internal=None, smp=4, accel=None):
    cmd = ["qemu-system-aarch64", "-M", "virt", "-cpu", "cortex-a53", "-smp", str(smp), "-m", "4G",
           "-display", "none", "-monitor", "none", "-serial", "stdio", "-no-reboot",
           "-kernel", boot.kernel, "-initrd", boot.initrd, "-append", boot.cmdline,
           "-device", "virtio-gpu-pci", "-device", "qemu-xhci",
           "-device", "usb-kbd", "-device", "usb-tablet",
           "-netdev", "user,id=net0", "-device", "virtio-net-pci,netdev=net0"]
    if accel:
        cmd += ["-accel", accel]
    if stick:
        cmd += ["-drive", "if=none,format=raw,id=stick,file=" + _esc(stick),
                "-device", "usb-storage,drive=stick"]
    if internal:
        cmd += ["-drive", "if=none,format=raw,id=internal,file=" + _esc(internal),
                "-device", "virtio-blk-pci,drive=internal"]
    return cmd + qmp.qemu_args(sock)


class Session:
    """One QEMU boot: serial console (qemutest.Console), QMP for screenshots and quit."""

    def __init__(self, run, stage, tag, boot, stick=None, internal=None, smp=4, accel=None):
        self.run = run
        self.stage = stage
        self.tag = tag
        self.sockdir = tempfile.mkdtemp(prefix="pv", dir="/tmp")  # unix socket paths must be short
        sock = os.path.join(self.sockdir, "qmp")
        cmd = qemu_command(sock, boot, stick, internal, smp, accel)
        logfile = os.path.join(run.dirs["logs"], "%s-%s.serial.log" % (stage, tag))
        log("%s: QEMU for %s, serial log %s" % (stage, tag, logfile))
        self.con = qemutest.Console(cmd, logfile)
        self.q = None
        try:
            self.q = qmp.QMP(sock, timeout=120)
        except Exception:
            self.close(kill=True)
            raise

    def shot(self, name):
        path = os.path.join(self.run.dirs["shots"], "%s-%s.png" % (self.stage, name))
        self.q.screendump(path)
        log("%s: screenshot %s" % (self.stage, path))
        return path

    def wait_exit(self, timeout):
        """The QEMU exit code, or None when it is still running after timeout seconds."""
        try:
            return self.con.p.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def close(self, kill=False):
        if kill:
            self.con.p.kill()
        if self.q is not None:
            try:
                self.q.close()
            except OSError:
                pass
        self.con.close(timeout=60)
        shutil.rmtree(self.sockdir, ignore_errors=True)

    def quit(self):
        try:
            self.q.execute("quit")
        except qmp.QMPError:
            pass


def wait_menu(s, timeout=600):
    m = s.con.wait_for(re.escape(qemutest.MENU_PROMPT), timeout)
    if not m:
        raise StageFail("the Perch menu did not appear within %d s" % timeout)
    time.sleep(qemutest.MENU_SETTLE)  # what is typed before the port is open again is lost
    return m


def answer(s, text):
    """Type on the serial console after a pause: Perch opens the port for reading only after it has
    printed its prompt, and what arrives before that is lost."""
    time.sleep(qemutest.MENU_SETTLE)
    s.con.send(text)


def menu_entries(s, timeout=600):
    """Walk the menu: (view text up to the first prompt, entries (number, title), pos)."""
    m = wait_menu(s, timeout)
    view = s.con.buf[:m.end()]
    entries, pos = qemutest.collect_entries(s.con, view, m.end())
    return view, entries, pos


def find_entry(entries, pattern):
    for n, t in entries:
        if re.search(pattern, t):
            return n, t
    return None, None


class PreseedServer:
    """Serves the preseed file over HTTP on the host; the guest reaches it at GUEST_HOST."""

    def __init__(self, text, logf):
        body = text.encode()
        log_lines = logf

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != "/preseed.cfg":
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                log_lines("preseed served to %s" % self.client_address[0])

            def log_message(self, fmt, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


# ---------------------------------------------------------------- the run

class Run:
    """The work directory, the state file (checks and stage results) and the shared settings."""

    def __init__(self, work, image_path, newer_image, install_timeout_h, internal_mib=None):
        self.work = work
        self.image = image_path
        self.newer = newer_image
        self.install_timeout = install_timeout_h * 3600
        self.internal_mib = internal_mib  # None: the default size
        self.internal_bytes = (internal_mib << 20) if internal_mib else INTERNAL_BYTES
        self.dirs = {k: os.path.join(work, k) for k in ("shots", "logs", "fw")}
        for d in self.dirs.values():
            os.makedirs(d, exist_ok=True)
        self.usb = os.path.join(work, "usb.img")
        self.usb_newer = os.path.join(work, "usb-newer.img")
        self.internal = os.path.join(work, "internal.img")
        self.state_path = os.path.join(work, "state.json")
        if os.path.exists(self.state_path):
            with open(self.state_path) as f:
                self.state = json.load(f)
        else:
            self.state = {"checks": [], "stages": {}}

    def save(self):
        with open(self.state_path, "w") as f:
            json.dump(self.state, f, indent=1)

    def check(self, stage, name, ok, detail=""):
        self.state["checks"].append({"stage": stage, "name": name, "ok": bool(ok), "detail": detail})
        log("%s: [%s] %s%s" % (stage, "PASS" if ok else "FAIL", name, (" (" + detail + ")") if detail else ""))
        self.save()
        return ok

    def forget(self, stage):
        self.state["checks"] = [c for c in self.state["checks"] if c["stage"] != stage]

    def stage_passed(self, name):
        return self.state["stages"].get(name) == "pass"

    def firmware_dir(self, stage):
        return os.path.join(self.dirs["fw"], stage)

    def test_values(self):
        if "test" not in self.state:
            self.state["test"] = {"root_password": os.urandom(9).hex(), "user": "perch",
                                  "user_password": os.urandom(9).hex()}
            self.save()
        return self.state["test"]


def _require_file(path, what, stage_name):
    if not os.path.exists(path):
        raise StageFail("%s is missing (%s); run the earlier stages first" % (what, stage_name))


def _internal_blank(run):
    try:
        image.read_gpt(run.internal)
        return False
    except ValueError:
        return True


# ---------------------------------------------------------------- stages

def has_installer(path):
    return bool(iso_partitions(path))


def prepare_disks(run):
    """A fresh copy of the image as the stick, and a blank internal disk."""
    shutil.copyfile(run.image, run.usb)
    with open(run.internal, "wb") as f:
        f.truncate(run.internal_bytes)


def stage_usb(run):
    st = "usb"
    run.forget(st)
    prepare_disks(run)
    boot = fakefw.boot(run.usb, run.firmware_dir(st))
    names = iso_partitions(run.usb)
    has_iso = bool(names)
    s = Session(run, st, "stick", boot, stick=run.usb, internal=run.internal)
    try:
        m = wait_menu(s)
        buf = s.con.buf
        run.check(st, "the bundle is used (serial: stage 2)",
                  re.search(r"(?i)stage 2", buf) and "Perch bundle not used" not in buf)
        run.check(st, "serial menu offers 'n) Install Perch to this Chromebook'",
                  bool(re.search(r"n\) Install Perch to this Chromebook", buf)))
        view, entries, pos = menu_entries(s)
        titles = [t for _n, t in entries]
        if has_iso:
            rows = built_in_rows(view)
            run.check(st, "each installer partition has one 'Install ...' row under 'Built in'",
                      len(rows) == len(names), "%s for %s" % ("; ".join(rows), ", ".join(names)))
        if "DEBIAN-ISO" in names:
            run.check(st, "menu lists 'Install Debian 13' with its submenu",
                      bool(re.search(r"Install Debian 13\s+\(m\d+: more\)", view)))
            run.check(st, "More offers 'Rescue (Debian)'", "d) Rescue (Debian)" in s.con.buf)
            run.check(st, "the submenu holds the installer's other modes",
                      any("Graphical expert install" in t for t in titles))
        if not has_iso:
            run.check(st, "a stick without an installer offers none, and no 'Built in' group",
                      "Install Debian" not in s.con.buf and "Built in" not in view and "Rescue (Debian)" not in s.con.buf)
        time.sleep(5)  # let the graphical menu draw
        png = s.shot("menu-graphical")
        colours = png_colors(png)
        run.check(st, "the graphical menu is up", colours > 1000, "%d colours on screen" % colours)
        s.q.send_key("down")
        time.sleep(4)
        down = s.shot("menu-after-down")
        run.check(st, "the screen changes after Down", file_sha(down) != file_sha(png))
        s.q.send_key("up")
        time.sleep(4)
        run.check(st, "Up draws the first screen again", file_sha(s.shot("menu-after-up")) == file_sha(png))
        # Information is a page of the graphical menu; leaving it with Enter starts nothing
        for key in usb_menu_keys(len(names), "DEBIAN-ISO" in names):
            s.q.send_key(key)
            time.sleep(2)
        more = s.shot("menu-more")
        s.q.send_key("ret")
        time.sleep(4)
        run.check(st, "Information opens in the graphical menu", file_sha(s.shot("menu-information")) != file_sha(more))
        s.q.send_key("ret")  # on "Back"
        time.sleep(4)
        run.check(st, "Enter returns from Information to the same screen",
                  file_sha(s.shot("menu-information-back")) == file_sha(more))
        time.sleep(15)
        run.check(st, "nothing was started and the serial menu still waits",
                  "Starting: " not in s.con.buf[m.end():] and "kexec: loaded" not in s.con.buf[m.end():])
        pos = qemutest.power_off(s.con, pos)
        run.check(st, "Perch powers off from the menu", s.wait_exit(180) is not None)
    finally:
        s.close(kill=True)
    if not has_iso:
        run.state["stages"][st] = "pass" if all(c["ok"] for c in run.state["checks"] if c["stage"] == st) else "fail"
        return
    # a second start: an entry chosen in the graphical menu, to see the console before kexec
    s = Session(run, st, "stick-gui", fakefw.boot(run.usb, run.firmware_dir(st)), stick=run.usb,
                internal=run.internal)
    try:
        m = wait_menu(s)
        time.sleep(15)
        s.q.send_key("down")  # from "Install Perch to this Chromebook" to the bundled installer
        time.sleep(2)
        s.q.send_key("ret")
        k = s.con.wait_for(CONSOLE_BEFORE_KEXEC_RE, 600, start=m.end())
        after = s.con.buf[m.end():]
        run.check(st, "the graphical menu's choice starts the Debian installer",
                  bool(re.search(r"Starting: .*Debian 13", after)) and "kexec: loaded" in after)
        run.check(st, "the console is in text mode (KD_TEXT) before kexec",
                  k is not None and k.group(1) == "text", k.group(0) if k else "no console line")
        run.check(st, "the menu had given the console back itself", "console was in graphics mode" not in after)
    finally:
        s.close(kill=True)
    # a third start: the graphical installer, with Perch's additions in its initramfs, up to its first screen.
    # Its command line stays as the ISO has it: no console= word, so the device tree's serial port is the
    # preferred console, as on the Chromebook, and the screen must still show the installer
    s = Session(run, st, "stick-gtk", fakefw.boot(run.usb, run.firmware_dir(st)), stick=run.usb,
                internal=run.internal, smp=8, accel="tcg,thread=multi")
    try:
        view, entries, pos = menu_entries(s)
        n, _t = find_entry(entries, DEBIAN_INSTALLER)
        if n is None:
            raise StageFail("no installer entry")
        answer(s, "%s\n" % n)
        k = s.con.wait_for(CONSOLE_BEFORE_KEXEC_RE, 600, start=pos)
        after = s.con.buf[pos:]
        loaded = k is not None and "kexec: loaded" in after
        run.check(st, "the graphical installer is started with Perch's additions",
                  loaded and "Starting: Graphical install" in after and "installer.initrd" in after)
        # without a handover the screen still shows Perch's own colourful menu: that does not count
        colours, deadline = 0, time.time() + (900 if loaded else 0)
        while time.time() < deadline and colours < GTK_COLOURS:
            time.sleep(20)
            colours = png_colors(s.shot("installer-gtk"))
        run.check(st, "the graphical installer draws its first screen", loaded and colours >= GTK_COLOURS,
                  "%d colours on screen" % colours)
    finally:
        s.close(kill=True)
    run.state["stages"][st] = "pass" if all(c["ok"] for c in run.state["checks"] if c["stage"] == st) else "fail"


def start_text_installer(s, m, extras):
    """From the Perch menu of session s (its prompt ends at m): the text installer of the "Install Debian 13"
    submenu is chosen with "e", and its command line gets extras before the "---" word and the serial console
    after it. Returns the offset after the edit, where the handover is read from."""
    sub = re.search(r"Install Debian 13\s+\(m(\d+): more\)", s.con.buf[:m.end()])
    if not sub:
        raise StageFail("no installer submenu on the menu's first page")
    answer(s, "m%s\n" % sub.group(1))
    page = s.con.wait_for(re.escape(qemutest.MENU_PROMPT), 120, start=m.end())
    entries = [(e.group(1), e.group(2)) for e in
               qemutest.MENU_ENTRY.finditer(s.con.buf[m.end():page.end() if page else None])]
    n, _t = find_entry(entries, TEXT_INSTALLER)
    if n is None:
        raise StageFail("no text installer in the submenu: %s" % entries)
    answer(s, "%se\n" % n)
    ed = s.con.wait_for(EDIT_RE, 120, start=page.end() if page else m.end())
    if not ed:
        raise StageFail("the command line editor did not open ('Command line ... > ')")
    answer(s, edit_cmdline(ed.group("shown").strip(), extras) + "\n")
    return ed.end()


def stage_handover(run):
    """The handover, which is Perch's whole job, short enough for the core tier: Perch starts the Debian
    installer on the image, as a user would, and the installer has to show its first screen. Its text mode is
    chosen and put on the serial console, and the stage stops at the first question. An image without an
    installer ("lite") starts another copy of Perch instead."""
    st = "handover"
    run.forget(st)
    if not os.path.exists(run.usb):  # on its own, without stage usb before it
        prepare_disks(run)
    started = time.time()
    s = Session(run, st, "stick", fakefw.boot(run.usb, run.firmware_dir(st)), stick=run.usb,
                internal=run.internal, smp=8, accel="tcg,thread=multi")
    try:
        m = wait_menu(s)
        if has_installer(run.usb):
            pos = start_text_installer(s, m, "")  # the edit adds the serial console
            proof, what = INSTALLER_FIRST_SCREEN, "the Debian installer shows its first screen"
        else:
            pos = m.end()
            answer(s, "k\n")
            proof, what = re.escape(qemutest.MENU_PROMPT), "the new Perch shows its menu"
        k = s.con.wait_for(KERNEL_HANDOVER_RE, 600, start=pos)
        loaded = bool(k) and "loaded" in k.group(0)
        run.check(st, "Perch loads the next kernel and jumps to it", loaded, k.group(0) if k else "nothing")
        if not loaded:
            raise StageFail("no handover: " + " | ".join(s.con.buf[pos:].strip().splitlines()[-6:]))
        ok = s.con.wait_for(proof, 900, start=k.end())
        run.check(st, what, bool(ok), "%.0f s after the start of the stage" % (time.time() - started))
    finally:
        s.close(kill=True)
    run.state["stages"][st] = "pass" if all(c["ok"] for c in run.state["checks"] if c["stage"] == st) else "fail"


def check_media(run, st, name, s, m):
    """The bundled Debian installer, started as text from the menu of session s, must find its installation
    media: its network question comes up only once it has read them. A media error fails the check."""
    pos = start_text_installer(s, m, MEDIA_EXTRAS)
    k = s.con.wait_for(KERNEL_HANDOVER_RE, 600, start=pos)
    loaded = bool(k) and "loaded" in k.group(0)
    run.check(st, "%s: Perch loads the installer" % name, loaded, k.group(0) if k else "nothing")
    if not loaded:
        raise StageFail("no handover: " + " | ".join(s.con.buf[pos:].strip().splitlines()[-6:]))
    hit = s.con.wait_for("(?:%s)|(?:%s)" % (MEDIA_OK, MEDIA_FAIL), MEDIA_WAIT, start=k.end())
    s.shot("%s-final" % name)
    passed = bool(hit) and re.search(MEDIA_OK, hit.group(0)) is not None
    run.check(st, "%s: the installer finds its installation media" % name, passed,
              hit.group(0) if hit else "neither the network question nor an error within %d s" % MEDIA_WAIT)


def stage_media(run):
    """The bundled Debian installer finds its media, from the stick and, when stage install put the installer
    on the internal disk, from there too without the stick. Stages handover and debian do not check this."""
    st = "media"
    run.forget(st)
    _require_file(run.usb, "the USB copy", "stage usb")
    s = Session(run, st, "stick", fakefw.boot(run.usb, run.firmware_dir(st)), stick=run.usb,
                internal=run.internal, smp=8, accel="tcg,thread=multi")
    try:
        m = wait_menu(s)
        check_media(run, st, "stick", s, m)
    finally:
        s.close(kill=True)
    if run.stage_passed("install") and run.state.get("install_iso") == "DEBIAN-ISO":
        _require_file(run.internal, "the internal disk", "stage install")
        s = Session(run, st, "internal", fakefw.boot(run.internal, run.firmware_dir(st + "-internal")),
                    internal=run.internal, smp=8, accel="tcg,thread=multi")
        try:
            m = wait_menu(s)
            check_media(run, st, "internal", s, m)
        finally:
            s.close(kill=True)
    run.state["stages"][st] = "pass" if all(c["ok"] for c in run.state["checks"] if c["stage"] == st) else "fail"


def stage_install(run):
    st = "install"
    run.forget(st)
    if not os.path.exists(run.usb):  # on its own, without stage usb before it
        prepare_disks(run)
    if not _internal_blank(run):
        raise StageFail("the internal disk is not blank; run stage usb first")
    boot = fakefw.boot(run.usb, run.firmware_dir(st))
    s = Session(run, st, "stick", boot, stick=run.usb, internal=run.internal, smp=8,
                accel="tcg,thread=multi")
    try:
        m = wait_menu(s)
        time.sleep(15)  # the graphical menu draws; its first item is "Install Perch to this Chromebook"
        s.shot("menu-install-item")
        s.q.send_key("ret")  # chosen in the graphical menu, with the virtual keyboard
        # with an installer on the stick, a question comes first: Perch only, or Perch with the installer
        w = s.con.wait_for(r"Choose what to install|Type ERASE", 300, start=m.end())
        if not w:
            raise StageFail("no install question and no warning after Enter in the graphical menu")
        names = iso_partitions(run.usb)
        if w.group(0) == "Choose what to install":
            p = s.con.wait_for(r"Choose by number", 120, start=w.end())
            if not p:
                raise StageFail("the install question has no 'Choose by number' prompt")
            iso, options, too_large = parse_install_question(s.con.buf[w.start():p.end()])
            titles = [t for _n, t in options]
            run.check(st, "the install question offers 'Perch only'", any("Perch only" in t for t in titles),
                      "; ".join(titles))
            if run.internal_mib is not None:  # a small disk: only Perch fits, the installer is listed as too large
                run.check(st, "small disk: the question offers only 'Perch only' and lists an installer as too large",
                          len(titles) == 1 and "Perch only" in titles[0] and bool(too_large),
                          "too large: %s" % "; ".join(too_large))
            time.sleep(4)
            s.shot("install-choice")
            s.q.send_key("ret")  # Enter takes the default
            w = s.con.wait_for(r"Type ERASE", 300, start=p.end())
        else:  # an older image: no question, and the installer goes to the internal disk with Perch
            iso = "DEBIAN-ISO" if "DEBIAN-ISO" in names else None
        run.state["install_iso"] = iso
        run.save()
        if not w:
            raise StageFail("the install warning did not appear after the install question")
        run.check(st, "'Install Perch' chosen in the graphical menu opens the warning", True)
        run.check(st, "warning names the internal disk (vda)", "vda" in s.con.buf[m.end():])
        run.check(st, "warning says everything is erased", bool(re.search(r"erased", s.con.buf[m.end():], re.I)))
        time.sleep(4)
        s.shot("install-warning")
        s.q.type_text("ERASE", delay=0.3)
        time.sleep(0.5)
        s.q.send_key("ret")
        y = s.con.wait_for(r"Type yes", 120, start=w.end())
        if not y:
            raise StageFail("no 'Type yes' confirmation after ERASE")
        run.check(st, "ERASE typed on the virtual keyboard is accepted", True)
        time.sleep(3)
        s.q.type_text("yes", delay=0.3)
        time.sleep(0.5)
        s.q.send_key("ret")
        done = s.con.wait_for(r"Remove the USB stick", 3 * 3600, start=y.end())
        run.check(st, "install finishes ('Remove the USB stick')", bool(done))
        if not done:
            raise StageFail("the install did not finish")
        time.sleep(4)
        s.shot("install-done")
        s.q.send_key("ret")
        code = s.wait_exit(300)
        run.check(st, "QEMU exits after the restart request", code is not None)
    finally:
        s.close(kill=True)
    if code is None:
        raise StageFail("QEMU did not exit after Enter")
    problems = check_install_layout(run.internal, run.usb, iso=iso)
    run.check(st, "internal GPT matches the layout of spec section 1 (names, types, sizes, A=2/0/1, B=1/0/1)",
              not problems, "; ".join(problems))
    usbp = {p["name"]: p for p in image.read_gpt(run.usb)["parts"]}
    inp = {p["name"]: p for p in image.read_gpt(run.internal)["parts"]}
    pairs = [("PERCH-KERN-A", "PERCH-KERN"), ("PERCH-KERN-B", "PERCH-KERN")]
    if iso:
        pairs.append((iso, iso))  # the installer partition is a copy of the stick's, under the same name
    for kname, uname in pairs:
        if kname in inp and uname in usbp:
            same = part_sha(run.usb, usbp[uname]) == part_sha(run.internal, inp[kname], usbp[uname]["size"])
            run.check(st, "%s starts with the stick's %s, byte for byte" % (kname, uname), same)
    try:
        run.check(st, "PERCH bundle files equal the stick's",
                  bundle_hashes(run.internal) == bundle_hashes(run.usb))
        fat = fakefw.perch_fat(run.internal)
        run.check(st, "perch/install.txt written on the installed PERCH",
                  any(n == "install.txt" for n in fat.listdir("perch")))
    except fakefw.FakeFWError as e:
        run.check(st, "PERCH partition readable after install", False, str(e))
    run.state["stages"][st] = "pass" if all(c["ok"] for c in run.state["checks"] if c["stage"] == st) else "fail"


def stage_internal(run):
    st = "internal"
    run.forget(st)
    _require_file(run.internal, "the internal disk", "stage install")
    if not run.stage_passed("install"):
        raise StageFail("stage install did not pass; run it first")
    # twice: the firmware changes the boot flags at a start, and the second start depends on them
    for nth, name in ((1, "internal"), (2, "internal-again")):
        view = start_internal(run, st, name, nth, "PERCH-KERN-A",
                              {"PERCH-KERN-A": (2, 0, 1), "PERCH-KERN-B": (1, 0, 1)})
        if run.state.get("install_iso", "DEBIAN-ISO") is None:  # Perch alone: no installer in the menu
            run.check(st, "%s: the menu shows no 'Install Debian' and no 'Built in'" % name,
                      "Install Debian" not in view and "Built in" not in view)
    run.state["stages"][st] = "pass" if all(c["ok"] for c in run.state["checks"] if c["stage"] == st) else "fail"


def start_internal(run, st, name, nth, slot, flags):
    """One start from the internal disk alone: the firmware model picks `slot`, Perch's menu comes up, and
    the kernel partitions then carry `flags`."""
    boot = fakefw.boot(run.internal, run.firmware_dir("%s-%s" % (st, name)))
    run.check(st, "start %d: the firmware picks %s" % (nth, slot), boot.name == slot, repr(boot))
    s = Session(run, st, name, boot, internal=run.internal)
    try:
        view, entries, pos = menu_entries(s)
        s.shot("menu-%s" % name)
        run.check(st, "start %d: the menu comes up from the internal disk alone" % nth, True)
        qemutest.power_off(s.con, pos)
        run.check(st, "start %d: Perch powers off from the menu" % nth, s.wait_exit(180) is not None)
    finally:
        s.close(kill=True)
    got = kernel_flags(run.internal)
    run.check(st, "start %d: boot flags afterwards %s" % (nth, flags), got == flags, str(got))
    return view


def stage_repair(run):
    """The installed disk damaged so that the firmware starts nothing, repaired from the stick, and
    started again. The disk is put back as it was afterwards."""
    st = "repair"
    run.forget(st)
    _require_file(run.internal, "the internal disk", "stage install")
    if not run.stage_passed("internal"):
        raise StageFail("stage internal did not pass; run it first")
    cgpt = shutil.which("cgpt")
    if not cgpt:
        raise StageFail("the repair stage needs cgpt on this computer")
    keep = run.internal + ".before-repair"
    _copy_sparse(run.internal, keep)
    try:
        for name, (damage, want) in DAMAGE.items():
            _copy_sparse(keep, run.internal)
            for num, args in damage.items():
                subprocess.run([cgpt, "add", "-i", str(num)] + args + [run.internal], check=True)
            run.check(st, "%s damaged: the firmware finds nothing to start on the disk" % name,
                      fakefw.choose(run.internal) is None)
            others = [p for p in image.read_gpt(run.internal)["parts"] if p["num"] > 2]
            repair_from_stick(run, st, name)
            got = kernel_flags(run.internal)
            run.check(st, "%s: after the repair both are ChromeOS kernels with flags %s" % (name, want),
                      got == want, str(got))
            run.check(st, "%s: the other partitions' entries are unchanged" % name,
                      [p for p in image.read_gpt(run.internal)["parts"] if p["num"] > 2] == others)
            start_internal(run, st, "after-%s" % name, 1, "PERCH-KERN-A", want)
    finally:
        os.replace(keep, run.internal)
    run.state["stages"][st] = "pass" if all(c["ok"] for c in run.state["checks"] if c["stage"] == st) else "fail"


def repair_from_stick(run, st, name):
    boot = fakefw.boot(run.usb, run.firmware_dir("%s-%s" % (st, name)))
    s = Session(run, st, name, boot, stick=run.usb, internal=run.internal)
    try:
        m = wait_menu(s)
        top = s.con.buf[:m.end()]
        run.check(st, "%s: the stick offers 'Repair Perch on this Chromebook', not an install" % name,
                  "n) Repair Perch on this Chromebook" in top and "Install Perch" not in top
                  and "Update Perch" not in top)
        time.sleep(8)
        s.shot("menu-%s" % name)
        answer(s, "n\n")
        y = s.con.wait_for(r"Type yes", 120, start=m.end())
        if not y:
            raise StageFail("no 'Type yes' before the repair")
        answer(s, "yes\n")
        done = s.con.wait_for(r"press Enter to restart", 600, start=y.end())
        run.check(st, "%s: the repair finishes and asks to restart" % name, bool(done))
        if not done:
            raise StageFail("the repair did not finish")
        time.sleep(qemutest.MENU_SETTLE)
        answer(s, "\n")
        run.check(st, "%s: Perch restarts after the repair" % name, s.wait_exit(600) is not None)
    finally:
        s.close(kill=True)


def stage_capture(run):
    """Letter g: the Debian installer, started from the stick with the log capture, leaves its kernel's
    messages on the stick's PERCH partition; the emulator is stopped without warning, as by a hard power-off."""
    st = "capture"
    run.forget(st)
    prepare_disks(run)
    before = {p["name"]: part_sha(run.usb, p) for p in image.read_gpt(run.usb)["parts"] if p["name"] != "PERCH"}
    s = Session(run, st, "stick", fakefw.boot(run.usb, run.firmware_dir(st)), stick=run.usb,
                internal=run.internal, smp=8, accel="tcg,thread=multi")
    try:
        view, entries, pos = menu_entries(s)
        n, _t = find_entry(entries, DEBIAN_INSTALLER)
        if n is None:
            raise StageFail("no installer entry")
        answer(s, "%sg\n" % n)
        k = s.con.wait_for(KERNEL_HANDOVER_RE, 600, start=pos)
        after = s.con.buf[pos:]
        run.check(st, "Perch says the messages will be saved and hands over",
                  bool(k) and "loaded" in k.group(0) and "log capture: the started system saves" in after)
        time.sleep(CAPTURE_WAIT)
        s.shot("capture-running")
    finally:
        s.close(kill=True)  # no shutdown: what is on the disk now is what a hard power-off leaves
    fat = fakefw.perch_fat(run.usb)
    names = sorted(x for x in fat.listdir("perch/logs") if x.startswith("target-") and x.endswith(".dmesg"))
    run.check(st, "one target-NNNN.dmesg is on the stick's PERCH", names == ["target-0001.dmesg"], str(names))
    text = fat.read("perch/logs/" + names[-1]).decode("utf-8", "replace") if names else ""
    run.check(st, "it holds the installer kernel's messages from its start",
              "Linux version 6.12" in text and "perch: saving kernel messages" in text, "%d bytes" % len(text))
    saved = re.search(r"saved ([0-9.]+) s after its start", text)
    run.check(st, "it was rewritten for minutes",
              bool(saved) and float(saved.group(1)) > 90, saved.group(0) if saved else "no time")
    run.check(st, "it went to the PERCH Perch started from, by that partition's PARTUUID",
              "the PERCH partition Perch started from" in text and "perch.log=" in text)
    log_text = "".join(fat.read("perch/logs/" + x).decode("utf-8", "replace")
                       for x in fat.listdir("perch/logs") if x.startswith("boot-") and x.endswith(".log"))
    run.check(st, "Perch's log says where kexec put the segments", "segment[0]" in log_text)
    changed = [p["name"] for p in image.read_gpt(run.usb)["parts"]
               if p["name"] != "PERCH" and part_sha(run.usb, p) != before[p["name"]]]
    run.check(st, "no other partition of the stick changed", not changed, str(changed))
    run.state["stages"][st] = "pass" if all(c["ok"] for c in run.state["checks"] if c["stage"] == st) else "fail"


def stage_debian_stick(run):
    """As stage debian, with the installer from a stick of one's own: the plain Debian ISO written to a USB
    drive beside the installed disk. Needs a work directory whose disk has no system installed yet."""
    iso = os.path.join(os.path.dirname(run.internal), "own-stick.img")
    _copy_sparse(os.path.join(REPO, "cache", "iso", "debian-13.8.0-arm64-netinst.iso"), iso)
    stage_debian(run, "debian-stick", iso)


def stage_debian_perch_stick(run):
    """As stage debian, with the installer that a Perch stick carries (its DEBIAN-ISO, on USB), started from
    the installed Perch: the installer finds its media by itself. Needs a disk with no system installed yet."""
    stick = os.path.join(os.path.dirname(run.internal), "perch-stick.img")
    shutil.copyfile(run.usb, stick)
    stage_debian(run, "debian-perch-stick", stick)


def stage_debian(run, st="debian", stick=None):
    run.forget(st)
    _require_file(run.internal, "the internal disk", "stage install")
    if not run.stage_passed("internal"):
        raise StageFail("stage internal did not pass; run it first")
    before = snapshot(run.internal)
    run.state["snapshot"] = before
    run.save()
    tv = run.test_values()
    srv = PreseedServer(preseed_text(tv["root_password"], tv["user"], tv["user_password"]),
                        lambda msg: log(st + ": " + msg))
    srv.start()
    extras = installer_extras(srv.port)
    boot = fakefw.boot(run.internal, run.firmware_dir(st))
    s = Session(run, st, "internal", boot, stick=stick, internal=run.internal)
    try:
        view, entries, pos = menu_entries(s)
        s.shot("menu")
        n, t = find_entry(entries, DEBIAN_INSTALLER)  # groups: a stick's installer comes before the built-in
        run.check(st, "menu offers 'Install Debian 13'", n is not None)
        if stick:
            run.check(st, "the first installer offered is the stick's", bool(t) and "USB" in t, str(t))
        if n is None:
            raise StageFail("no installer entry")
        answer(s, "%se\n" % n)
        ed = s.con.wait_for(EDIT_RE, 120, start=pos)
        if not ed:
            raise StageFail("the command line editor did not open ('Command line ... > ')")
        shown = ed.group("shown").strip()
        new = edit_cmdline(shown, extras)
        run.check(st, "command line edited (preseed before ---, console after)", True, new)
        answer(s, new + "\n")
        k = s.con.wait_for(KERNEL_HANDOVER_RE, 600, start=ed.end())
        run.check(st, "Perch hands over to the installer", bool(k) and "loaded" in k.group(0))
        if not k or "loaded" not in k.group(0):
            raise StageFail("kexec did not load the installer")
        run.check(st, "the installer is started with Perch's additions",
                  "installer.initrd" in s.con.buf[ed.end():])
        t0 = time.time()
        next_shot = t0
        n_shot = 0
        while True:
            if s.wait_exit(0) is not None or time.time() - t0 > run.install_timeout:
                break
            if time.time() >= next_shot:
                s.shot("install-%03d" % n_shot)
                n_shot += 1
                next_shot += 300
            time.sleep(5)
        code = s.wait_exit(0)
        run.check(st, "the installer powers the machine off within the timeout (%.0f min)"
                  % (run.install_timeout / 60), code is not None)
        if code is None:
            raise StageFail("the install did not finish in time; QEMU is stopped")
    finally:
        if s.con.p.poll() is None:
            s.close(kill=True)
        else:
            s.close()
        srv.stop()
    after = snapshot(run.internal)
    problems = diff_snapshots(before, after)
    run.check(st, "Perch partitions and their contents are unchanged after the install",
              not problems, "; ".join(problems))
    gpt_now = image.read_gpt(run.internal)["parts"]
    new_linux = [p for p in gpt_now if p["type"] == LINUX_FS_GUID]
    run.check(st, "the installed system's partition(s) exist on the free space", bool(new_linux),
              ", ".join("%s %d MiB" % (p["name"] or "(no name)", p["size"] // 2048) for p in new_linux))
    run.state["stages"][st] = "pass" if all(c["ok"] for c in run.state["checks"] if c["stage"] == st) else "fail"


def stage_boot_debian(run):
    st = "boot-debian"
    run.forget(st)
    _require_file(run.internal, "the internal disk", "stage debian")
    if not run.stage_passed("debian"):
        raise StageFail("stage debian did not pass; run it first")
    # the countdown of the installed system: large in the lower half, and any key stops it
    s = Session(run, st, "countdown", fakefw.boot(run.internal, run.firmware_dir(st + "-countdown")),
                internal=run.internal)
    try:
        m = wait_menu(s)
        seen, deadline = 0, time.time() + 30
        while time.time() < deadline and seen < COUNTDOWN_PIXELS:
            png = s.shot("countdown")
            seen = png_count(png, MENU_BLUE, *COUNTDOWN_ROWS)
        run.check(st, "the countdown is large in the lower half of the screen", seen >= COUNTDOWN_PIXELS,
                  "%d blue pixels" % seen)
        s.q.send_key("shift")
        time.sleep(15)
        left = png_count(s.shot("countdown-stopped"), MENU_BLUE, *COUNTDOWN_ROWS)
        run.check(st, "a key hides the countdown", left < COUNTDOWN_PIXELS // 10, "%d blue pixels" % left)
        run.check(st, "nothing starts after the countdown was stopped", "Starting: " not in s.con.buf[m.end():])
    finally:
        s.close(kill=True)
    boot = fakefw.boot(run.internal, run.firmware_dir(st))
    s = Session(run, st, "internal", boot, internal=run.internal)
    try:
        view, entries, pos = menu_entries(s)
        s.shot("menu")
        n, t = find_entry(entries, DEBIAN_SYSTEM)
        run.check(st, "menu lists the installed Debian system", n is not None, t or "")
        if n is None:
            raise StageFail("no installed system in the menu")
        answer(s, "%s\n" % n)
        lg = s.con.wait_for(r"login:", 900, start=pos)
        run.check(st, "the installed system reaches 'login:' on serial", bool(lg))
        time.sleep(3)
        s.shot("login")
        s.quit()
    finally:
        s.close(kill=True)
    run.state["stages"][st] = "pass" if all(c["ok"] for c in run.state["checks"] if c["stage"] == st) else "fail"


def stage_fallback(run):
    st = "fallback"
    run.forget(st)
    _require_file(run.usb, "the USB copy", "stage usb")
    variants = [
        ("no-partition", "PERCH partition's GPT entry removed", remove_perch_entry, "no PERCH partition"),
        ("damaged-bundle", "bytes flipped in the squashfs", damage_fallback_copy, "checksum mismatch"),
    ]
    for name, what, damage, want in variants:
        copy = os.path.join(run.work, "fallback-%s.img" % name)
        shutil.copyfile(run.usb, copy)
        damage(copy)
        boot = fakefw.boot(copy, run.firmware_dir(st + "-" + name))
        s = Session(run, st, name, boot, stick=copy)
        try:
            m = wait_menu(s)
            line = re.search(r"PERCH PARTITION MISSING OR DAMAGED: ([^\r\n]*)", s.con.buf)
            reason = line.group(1) if line else ""
            run.check(st, "%s: text menu says PERCH PARTITION MISSING OR DAMAGED" % name, bool(line), reason)
            run.check(st, "%s: reason names '%s'" % (name, want), want in reason, reason)
            s.shot("fallback-" + name)
            pos = m.end()
            qemutest.power_off(s.con, pos)
            run.check(st, "%s: Perch powers off" % name, s.wait_exit(180) is not None)
        finally:
            s.close(kill=True)
    run.state["stages"][st] = "pass" if all(c["ok"] for c in run.state["checks"] if c["stage"] == st) else "fail"


def stage_states(run):
    st = "states"
    run.forget(st)
    _require_file(run.internal, "the internal disk", "stage install")
    if not run.stage_passed("install"):
        raise StageFail("stage install did not pass; run it first")
    # 1. the same version on the stick: no update item; More has the reinstall item
    boot = fakefw.boot(run.usb, run.firmware_dir(st + "-same"))
    s = Session(run, st, "same", boot, stick=run.usb, internal=run.internal)
    try:
        m = wait_menu(s)
        top = s.con.buf[:m.end()]
        run.check(st, "same version: no 'Update Perch' item on the main screen",
                  "Update Perch on this Chromebook" not in top)
        view, entries, pos = menu_entries(s)
        titles = [t for _n, t in entries]
        run.check(st, "same version: More offers 'Reinstall Perch (erases the internal disk)'",
                  "n) Reinstall Perch (erases the internal disk)" in s.con.buf)
        qemutest.power_off(s.con, pos)
        s.wait_exit(180)
    finally:
        s.close(kill=True)
    if not run.newer:
        raise StageFail("the update test needs --newer-image (a higher PERCH_VERSION, or another build of the same one)")
    shutil.copyfile(run.newer, run.usb_newer)
    newer = fakefw.perch_fat(run.usb_newer)
    new_name = newer.read("perch/current").decode().strip()
    new_ver = manifest_version(newer.read("perch/%s.manifest" % new_name).decode())
    old_name = fakefw.perch_fat(run.usb).read("perch/current").decode().strip()
    old_ver = manifest_version(fakefw.perch_fat(run.usb).read("perch/%s.manifest" % old_name).decode())

    def current():
        return fakefw.perch_fat(run.internal).read("perch/current").decode().strip()

    # 2. a newer version on the stick: the update item; the other slot is written
    update_from_newer(run, st, "update", old_ver, new_ver)
    kern = {p["name"]: p for p in image.read_gpt(run.internal)["parts"] if p["type"] == image.CROS_KERNEL_GUID}
    got = kernel_flags(run.internal)
    run.check(st, "after update: B is priority 2 tries 1, A priority 1 successful",
              got == {"PERCH-KERN-A": (1, 0, 1), "PERCH-KERN-B": (2, 1, 0)}, str(got))
    usbk = [p for p in image.read_gpt(run.usb_newer)["parts"] if p["name"] == "PERCH-KERN"][0]
    run.check(st, "new slot holds this USB's kernel partition",
              part_sha(run.internal, kern["PERCH-KERN-B"], usbk["size"]) == part_sha(run.usb_newer, usbk))
    bh = bundle_hashes(run.internal)
    nb = bundle_hashes(run.usb_newer)
    run.check(st, "the new version's bundle files are on the internal PERCH",
              all(bh.get(k) == v for k, v in nb.items() if k.endswith(".sqfs") or k.endswith(".manifest")))
    run.check(st, "the old version's bundle is kept", any(k == "%s.sqfs" % old_name for k in bh))
    run.check(st, "perch/current still names the version that works", current() == old_name, current())
    # 3. a failed update: the firmware spends B's try, and B never reaches its menu
    lost = fakefw.boot(run.internal, run.firmware_dir(st + "-lost"))
    run.check(st, "the firmware tries the new slot first", lost.name == "PERCH-KERN-B", repr(lost))
    failed = {"PERCH-KERN-A": (1, 0, 1), "PERCH-KERN-B": (0, 0, 0)}
    start_internal(run, st, "after-failed", 1, "PERCH-KERN-A", failed)
    run.check(st, "after the failed update perch/current is still the old version", current() == old_name, current())
    # 4. the stick offers the update again, and this time the new slot gets to its menu
    update_from_newer(run, st, "update-again", old_ver, new_ver)
    done = {"PERCH-KERN-A": (1, 0, 1), "PERCH-KERN-B": (2, 0, 1)}
    for nth, name in ((1, "newslot"), (2, "newslot-again")):
        start_internal(run, st, name, nth, "PERCH-KERN-B", done)
    run.check(st, "perch/current now names the new version", current() == new_name, current())
    run.state["stages"][st] = "pass" if all(c["ok"] for c in run.state["checks"] if c["stage"] == st) else "fail"


def update_item(old_ver, new_ver):
    """The menu item of a stick that can update the installed Perch."""
    if old_ver == new_ver:
        return "Update Perch on this Chromebook (%s, another build)" % new_ver
    return "Update Perch on this Chromebook (%s -> %s)" % (old_ver, new_ver)


def update_from_newer(run, st, name, old_ver, new_ver):
    """Boot the newer stick beside the installed disk and run "Update Perch" from its menu."""
    boot = fakefw.boot(run.usb_newer, run.firmware_dir("%s-%s" % (st, name)))
    s = Session(run, st, name, boot, stick=run.usb_newer, internal=run.internal)
    try:
        m = wait_menu(s)
        top = s.con.buf[:m.end()]
        item = update_item(old_ver, new_ver)
        up = re.search(re.escape(item).replace(re.escape(" -> "), r"\W+"), top)
        run.check(st, "%s: the newer stick offers '%s'" % (name, item), bool(up))
        if not up:
            raise StageFail("no update item")
        answer(s, "n\n")
        y = s.con.wait_for(r"Type yes", 120, start=m.end())
        if not y:
            raise StageFail("no 'Type yes' before the update")
        answer(s, "yes\n")
        done = s.con.wait_for(r"press Enter to restart", 3600, start=y.end())
        run.check(st, "%s: the update finishes and asks to restart" % name, bool(done))
        if not done:
            raise StageFail("the update did not finish")
        time.sleep(qemutest.MENU_SETTLE)
        answer(s, "\n")
        code = s.wait_exit(600)
        run.check(st, "%s: Perch restarts after the update" % name, code is not None)
        if code is None:
            raise StageFail("the update did not finish")
    finally:
        s.close(kill=True)


STAGE_FUNCS = {"usb": stage_usb, "handover": stage_handover, "install": stage_install, "internal": stage_internal,
               "media": stage_media,
               "repair": stage_repair,
               "capture": stage_capture, "debian-stick": stage_debian_stick, "debian-perch-stick": stage_debian_perch_stick,
               "debian": stage_debian, "boot-debian": stage_boot_debian, "fallback": stage_fallback,
               "states": stage_states}


def stage_name(s):
    s = s.strip()
    if s in STAGE_LETTERS:
        return STAGE_LETTERS[s]
    if s in STAGE_FUNCS:
        return s
    raise SystemExit("unknown stage %r (known: %s)" % (s, ", ".join(
        "%s=%s" % (k, v) for k, v in STAGE_LETTERS.items())))


def summary_text(run):
    lines = []
    total = len(run.state["checks"])
    for c in run.state["checks"]:
        lines.append("[%s] %-12s %s%s" % ("PASS" if c["ok"] else "FAIL", c["stage"], c["name"],
                                         (" -- " + c["detail"]) if c["detail"] else ""))
    passed = sum(1 for c in run.state["checks"] if c["ok"])
    lines.append("%d of %d checks passed" % (passed, total))
    return "\n".join(lines)


def run(image_path=IMAGE_DEFAULT, stages=None, work_dir=WORK_DEFAULT, from_stage=None,
        newer_image=None, install_timeout=4.0, fresh=False, internal_mib=None):
    """Run the chosen stages (all by default) in order. Returns 0 when every check passed.
    internal_mib: the size of the blank internal disk in MiB (default 32 GiB)."""
    if not os.path.isfile(image_path):
        raise SystemExit("no image at %s; build it with 'bin/perch build' first" % image_path)
    gpt_names = [p["name"] for p in image.read_gpt(image_path)["parts"]]
    if "PERCH" not in gpt_names:
        raise SystemExit("%s has no partition named PERCH" % image_path)
    if fresh and os.path.isdir(work_dir):
        shutil.rmtree(work_dir)
    os.makedirs(work_dir, exist_ok=True)
    chosen = [stage_name(s) for s in stages] if stages else [s for s in STAGE_ORDER if s not in ON_REQUEST]
    if from_stage:
        start = STAGE_ORDER.index(stage_name(from_stage))
        chosen = [s for s in STAGE_ORDER[start:] if s in chosen or not stages]
    else:
        chosen = [s for s in STAGE_ORDER if s in chosen]
    r = Run(work_dir, image_path, newer_image, install_timeout, internal_mib)
    for name in chosen:
        log("=== stage %s" % name)
        try:
            STAGE_FUNCS[name](r)
        except StageFail as e:
            r.check(name, "stage runs", False, str(e))
            r.state["stages"][name] = "fail"
        except (fakefw.FakeFWError, install.InstallError, OSError, ValueError) as e:
            r.check(name, "stage runs", False, "%s: %s" % (type(e).__name__, e))
            r.state["stages"][name] = "fail"
        r.save()
        if r.state["stages"].get(name) != "pass":
            log("stage %s failed; stopping" % name)
            break
    text = summary_text(r)
    with open(os.path.join(work_dir, "summary.txt"), "w") as f:
        f.write(text + "\n")
    print("\n== perch v0 acceptance (%s)" % work_dir)
    print(text)
    return 0 if r.state["checks"] and all(c["ok"] for c in r.state["checks"]) else 1


def manifest_of(image_path):
    """The version of the bundle on an image's PERCH partition."""
    fat = fakefw.perch_fat(image_path)
    name = fat.read("perch/current").decode().strip()
    return manifest_version(fat.read("perch/%s.manifest" % name).decode()) or "?"


def core_parts(image_path, work_dir):
    """(name, command) of the core tier's parts, which run at the same time (designdocs/PLAN.md, section 7)."""
    parts = [("unit tests", [sys.executable, "-m", "unittest", "discover", "-s", "test"])]
    for group in CORE_STAGES:
        name = "+".join(group)
        cmd = [sys.executable, "-m", "perch.v0test", "--image", image_path, "--fresh",
               "--work-dir", os.path.join(work_dir, name)]
        for stage in group:
            cmd += ["--stage", stage]
        parts.append((name, cmd))
    return parts


def run_parts(parts, work_dir):
    """Runs the parts side by side, each with its output in a file of work_dir. Returns 0 when all passed."""
    os.makedirs(work_dir, exist_ok=True)
    running = []
    for name, cmd in parts:
        path = os.path.join(work_dir, name.replace(" ", "-") + ".log")
        out = open(path, "wb")
        running.append((name, path, out, subprocess.Popen(cmd, cwd=REPO, stdout=out, stderr=subprocess.STDOUT)))
    failed = []
    try:
        for name, path, out, p in running:
            code = p.wait()
            out.close()
            with open(path, "r", errors="replace") as f:
                lines = f.read().splitlines()
            summary = [x for x in lines if re.match(r"Ran \d+ tests|OK\b|FAILED|\d+ of \d+ checks passed|\[FAIL\]", x)]
            log("core: %s: %s (%s)" % (name, "passed" if code == 0 else "FAILED", os.path.relpath(path, REPO)))
            for x in summary:
                log("    " + x)
            if code:
                failed.append(name)
    finally:
        for _name, _path, _out, p in running:
            if p.poll() is None:
                p.terminate()
    log("core tier: " + ("FAILED: " + ", ".join(failed) if failed else "all passed"))
    return 1 if failed else 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m perch.v0test", description=__doc__.split("\n")[0])
    ap.add_argument("--image", default=IMAGE_DEFAULT, help="the Perch USB image (out/...img)")
    ap.add_argument("--newer-image", help="for stage states: a build with a higher PERCH_VERSION, or another build of the same one")
    ap.add_argument("--stage", action="append", help="run only this stage (repeatable): usb, install, ...")
    ap.add_argument("--from-stage", help="run from this stage on, in order")
    ap.add_argument("--install-timeout", type=float, default=4.0, help="hours for the Debian install")
    ap.add_argument("--work-dir", default=WORK_DEFAULT)
    ap.add_argument("--fresh", action="store_true", help="delete the work directory first")
    ap.add_argument("--internal-mib", type=int, metavar="N",
                    help="size of the blank internal disk in MiB (default: 32 GiB)")
    ap.add_argument("--core", action="store_true",
                    help="the core tier, for every change and image: the unit tests and the stages usb, handover, "
                         "install and internal, side by side")
    a = ap.parse_args(argv)
    if a.core:
        if a.stage or a.from_stage:
            ap.error("--core runs its own stages: leave out --stage and --from-stage")
        work = a.work_dir if a.work_dir != WORK_DEFAULT else os.path.join(REPO, "build", "test", "core")
        if not os.path.isfile(a.image):
            raise SystemExit("no image at %s; build it with 'bin/perch build' first" % a.image)
        have = manifest_of(a.image)
        log("core tier on %s (Perch %s; the sources are %s)" % (os.path.relpath(a.image, REPO), have, __version__))
        return run_parts(core_parts(os.path.abspath(a.image), work), work)
    return run(a.image, a.stage, a.work_dir, a.from_stage, a.newer_image, a.install_timeout, a.fresh,
               internal_mib=a.internal_mib)


if __name__ == "__main__":
    sys.exit(main())
