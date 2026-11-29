# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""FIT image, ChromeOS kernel partition (kpart) and GPT disk image writers.

FIT and kpart use the host tools mkimage (u-boot-tools) and vbutil_kernel (vboot-kernel-utils);
the GPT is written in Python as a plain file."""

import lzma
import os
import shutil
import struct
import subprocess
import uuid
import zlib

from . import __version__

DEVKEYS = "/usr/share/vboot/devkeys"
CROS_KERNEL_GUID = "FE3A2A5D-4F32-41A7-B725-ACCC3285A309"
BASIC_DATA_GUID = "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"
SECTOR = 512

def image_name(flavour, ext, tag=None):
    """File names under out/. Perch's own kernel makes the images that are released: one for every
    arm64 Chromebook, named after the Perch version. The chromebook kernel is made for the kukui
    boards only. tag marks a variant, such as the small "lite" image."""
    if flavour == "perch":
        stem = "perch-%s-arm64" % os.environ.get("PERCH_VERSION", __version__)
    elif flavour == "chromebook":
        stem = "perch-kukui-chromebook"
    else:
        stem = "perch-arm64-" + flavour
    return "%s%s.%s" % (stem, "-" + tag if tag else "", ext)


def check_iso(path):
    """Return the size of an ISO 9660 image; refuse anything else."""
    try:
        with open(path, "rb") as f:
            f.seek(32769)
            magic = f.read(5)
    except OSError as e:
        raise SystemExit("cannot read the ISO: %s" % e)
    if magic != b"CD001":
        raise SystemExit("%s is not an ISO 9660 image" % path)
    return os.path.getsize(path)


HOST_TOOLS = {
    "mkimage": "u-boot-tools",
    "vbutil_kernel": "vboot-kernel-utils",
    "cgpt": "cgpt",
    "mkfs.vfat": "dosfstools",
    "mksquashfs": "squashfs-tools",
}


def missing_host_tools(names):
    return [(n, HOST_TOOLS[n]) for n in names if not shutil.which(n)]


def compress_kernel(image, method, workdir):
    """Return (path, FIT compression name) for the kernel Image."""
    if method == "none":
        return image, "none"
    if method == "lz4":
        out = os.path.join(workdir, "Image.lz4")
        # lz4 frame format with block checksums off, as depthcharge's and U-Boot's ulz4f expect
        subprocess.run(["lz4", "-12", "-f", "-q", "--no-frame-crc", image, out], check=True)
        return out, "lz4"
    if method == "lzma":
        out = os.path.join(workdir, "Image.lzma")
        with open(image, "rb") as f:
            data = f.read()
        with open(out, "wb") as f:
            f.write(lzma.compress(data, format=lzma.FORMAT_ALONE, preset=9))
        return out, "lzma"
    raise ValueError("unknown kernel compression " + method)


def write_its(path, kernel, kcomp, initrd, dtbs, description):
    """dtbs: list of (name, path). One configuration per DTB; depthcharge picks the one whose
    DTB matches the board's compatible."""
    q = lambda s: '"%s"' % s.replace("\\", "\\\\").replace('"', '\\"')
    lines = ["/dts-v1/;", "", "/ {",
             "\tdescription = %s;" % q(description),
             "\t#address-cells = <1>;", "", "\timages {",
             "\t\tkernel-1 {",
             "\t\t\tdescription = \"Linux kernel\";",
             "\t\t\tdata = /incbin/(%s);" % q(kernel),
             "\t\t\ttype = \"kernel\";", "\t\t\tarch = \"arm64\";", "\t\t\tos = \"linux\";",
             "\t\t\tcompression = %s;" % q(kcomp),
             "\t\t\tload = <0>;", "\t\t\tentry = <0>;", "\t\t};"]
    if initrd:
        lines += ["\t\tramdisk-1 {",
                  "\t\t\tdescription = \"initramfs\";",
                  "\t\t\tdata = /incbin/(%s);" % q(initrd),
                  "\t\t\ttype = \"ramdisk\";", "\t\t\tarch = \"arm64\";", "\t\t\tos = \"linux\";",
                  "\t\t\tcompression = \"none\";", "\t\t};"]
    for i, (name, p) in enumerate(dtbs, start=1):
        lines += ["\t\tfdt-%d {" % i,
                  "\t\t\tdescription = %s;" % q(name),
                  "\t\t\tdata = /incbin/(%s);" % q(p),
                  "\t\t\ttype = \"flat_dt\";", "\t\t\tarch = \"arm64\";",
                  "\t\t\tcompression = \"none\";", "\t\t};"]
    lines += ["\t};", "", "\tconfigurations {", "\t\tdefault = \"conf-1\";"]
    for i, (name, _p) in enumerate(dtbs, start=1):
        lines += ["\t\tconf-%d {" % i,
                  "\t\t\tdescription = %s;" % q(name),
                  "\t\t\tkernel = \"kernel-1\";"]
        if initrd:
            lines.append("\t\t\tramdisk = \"ramdisk-1\";")
        lines += ["\t\t\tfdt = \"fdt-%d\";" % i, "\t\t};"]
    lines += ["\t};", "};", ""]
    with open(path, "w") as f:
        f.write("\n".join(lines))


def make_fit(its, out):
    subprocess.run(["mkimage", "-f", its, out], check=True, stdout=subprocess.DEVNULL)
    return out


def make_kpart(fit, cmdline, out, workdir, keys=DEVKEYS):
    cfg = os.path.join(workdir, "cmdline.txt")
    with open(cfg, "w") as f:
        f.write(cmdline + "\n")
    stub = os.path.join(workdir, "bootloader.bin")
    with open(stub, "wb") as f:
        f.write(b"\0" * 512)  # unused on ARM, but vbutil_kernel requires one
    subprocess.run(["vbutil_kernel", "--pack", out, "--version", "1", "--arch", "arm",
                    "--keyblock", os.path.join(keys, "kernel.keyblock"),
                    "--signprivate", os.path.join(keys, "kernel_data_key.vbprivk"),
                    "--vmlinuz", fit, "--bootloader", stub, "--config", cfg],
                   check=True, stdout=subprocess.DEVNULL)
    return out


def verify_kpart(kpart, keys=DEVKEYS):
    r = subprocess.run(["vbutil_kernel", "--verify", kpart,
                        "--signpubkey", os.path.join(keys, "kernel_subkey.vbpubk"), "--verbose"],
                       capture_output=True, text=True)
    return r.returncode == 0, r.stdout + r.stderr


# ---------------------------------------------------------------- GPT

def _guid_bytes(s):
    return uuid.UUID(s).bytes_le


def cros_attrs(priority, tries, successful):
    return (priority & 0xF) << 48 | (tries & 0xF) << 52 | (1 if successful else 0) << 56


def write_gpt_image(path, parts, size_bytes, disk_guid=None):
    """parts: list of dicts {name, type, start (sector), size (sectors), attrs, guid, data(path|None)}.
    Writes a protective MBR, primary and backup GPT and the partition contents."""
    nsect = size_bytes // SECTOR
    n_entries, esize = 128, 128
    tbl_sectors = n_entries * esize // SECTOR
    disk_guid = disk_guid or str(uuid.uuid4())

    entries = bytearray(n_entries * esize)
    for i, p in enumerate(parts):
        name = p["name"].encode("utf-16-le")[:72]
        struct.pack_into("<16s16sQQQ72s", entries, i * esize, _guid_bytes(p["type"]),
                         _guid_bytes(p["guid"]), p["start"], p["start"] + p["size"] - 1,
                         p.get("attrs", 0), name)
    ecrc = zlib.crc32(entries)

    def header(current, backup, entries_lba):
        h = bytearray(struct.pack("<8sIII4sQQQQ16sQIII", b"EFI PART", 0x00010000, 92, 0, b"\0" * 4,
                                  current, backup, 34, nsect - 34, _guid_bytes(disk_guid),
                                  entries_lba, n_entries, esize, ecrc))
        struct.pack_into("<I", h, 16, zlib.crc32(h))
        return bytes(h) + b"\0" * (SECTOR - len(h))

    # protective MBR: one partition of type 0xEE covering the disk
    mbr = bytearray(SECTOR)
    struct.pack_into("<B3sB3sII", mbr, 446, 0, b"\x00\x02\x00", 0xEE, b"\xff\xff\xff", 1,
                     min(nsect - 1, 0xFFFFFFFF))
    mbr[510:512] = b"\x55\xaa"

    with open(path, "wb") as f:
        f.truncate(size_bytes)
        f.write(mbr)
        f.write(header(1, nsect - 1, 2))
        f.write(entries)
        f.seek((nsect - 1 - tbl_sectors) * SECTOR)
        f.write(entries)
        f.write(header(nsect - 1, 1, nsect - 1 - tbl_sectors))
        for p in parts:
            if p.get("data"):
                length = os.path.getsize(p["data"])
                if length > p["size"] * SECTOR:
                    raise SystemExit("%s (%d bytes) does not fit partition %s" %
                                     (p["data"], length, p["name"]))
                f.seek(p["start"] * SECTOR)
                with open(p["data"], "rb") as src:
                    shutil.copyfileobj(src, f, 4 << 20)
    return disk_guid


def read_gpt(path):
    """Read and check the primary GPT of a disk or disk image (512-byte sectors). Returns
    {"disk_guid", "parts": [{"num", "type", "guid", "name", "start", "size", "attrs"}]};
    start and size are in sectors, GUIDs upper-case strings. Raises ValueError."""
    with open(path, "rb") as f:
        f.seek(SECTOR)
        h = f.read(SECTOR)
        if len(h) < SECTOR or h[:8] != b"EFI PART":
            raise ValueError("%s has no GPT (or does not use 512-byte sectors)" % path)
        hsize, hcrc = struct.unpack_from("<II", h, 12)
        if not 92 <= hsize <= SECTOR or zlib.crc32(h[:16] + b"\0" * 4 + h[20:hsize]) != hcrc:
            raise ValueError("%s: the GPT header checksum is wrong" % path)
        entries_lba, n, esize, ecrc = struct.unpack_from("<QIII", h, 72)
        if not 128 <= esize <= 4096 or not 0 < n <= 1024:
            raise ValueError("%s: implausible GPT entry table" % path)
        f.seek(entries_lba * SECTOR)
        table = f.read(n * esize)
    if zlib.crc32(table) != ecrc:
        raise ValueError("%s: the GPT entry table checksum is wrong" % path)
    parts = []
    for i in range(n):
        typ, guid, first, last, attrs, name = struct.unpack_from("<16s16sQQQ72s", table, i * esize)
        if typ == b"\0" * 16:
            continue
        parts.append({"num": i + 1, "type": str(uuid.UUID(bytes_le=typ)).upper(),
                      "guid": str(uuid.UUID(bytes_le=guid)).upper(),
                      "name": name.decode("utf-16-le", errors="replace").split("\0")[0],
                      "start": first, "size": last - first + 1, "attrs": attrs})
    return {"disk_guid": str(uuid.UUID(bytes_le=h[56:72])).upper(), "parts": parts}
