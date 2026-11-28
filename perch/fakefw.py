# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""A stand-in for the Chromebook firmware (depthcharge) on a disk image file.

boot() does what depthcharge does for a ChromeOS kernel partition: pick the partition the
firmware starts (install.firmware_choice: highest priority among the bootable ones, the lower
number on a tie), and if it is not marked successful use up one try, written back to both GPT
copies with fresh CRCs before the kernel runs. As in vboot_reference (cgptlib,
GptUpdateKernelEntry): with more than one try left tries goes down by one; spending the last try
sets tries 0 AND priority 0. A successful partition is never changed. Then it takes the kernel and initramfs out of the signed
kpart (qemutest.kpart_contents) and the command line, with %U replaced by the partition's
PARTUUID in lower case and "console=ttyAMA0" put in front.

Also here: a read-only FAT32 reader for the PERCH partition (to read perch/current and the
manifest, and to find a file's bytes for the fallback tests) and GPT rewrites used by the tests
(remove a partition entry). Nothing here needs root; it works on image files only.

Depthcharge's real behaviour differs in detail (it checks the kpart signature and tries the next
partition on failure); this reproduces the choice and the try counting, and fails loudly when
nothing is bootable."""

import os
import shutil
import struct
import zlib

from . import image, install

SECTOR = 512
CONSOLE = "ttyAMA0"


class FakeFWError(Exception):
    pass


# ---------------------------------------------------------------- GPT rewriting

def rewrite_gpt(path, mutate):
    """Apply mutate(table, esize) to the entry table of both GPT copies (primary at LBA 1, backup
    at the header's alternate LBA), then recompute the table and header CRCs. mutate changes the
    bytearray in place; the table length does not change. Refuses a disk without a valid primary."""
    image.read_gpt(path)  # raises ValueError on anything but a good primary copy
    with open(path, "r+b") as f:
        f.seek(SECTOR)
        primary = f.read(SECTOR)
        alt = struct.unpack_from("<Q", primary, 32)[0]
        for lba in (1, alt):
            f.seek(lba * SECTOR)
            h = bytearray(f.read(SECTOR))
            if h[:8] != b"EFI PART":
                raise FakeFWError("%s: no GPT header at LBA %d" % (path, lba))
            hsize = struct.unpack_from("<I", h, 12)[0]
            entries_lba, n, esize = struct.unpack_from("<QII", h, 72)
            f.seek(entries_lba * SECTOR)
            table = bytearray(f.read(n * esize))
            mutate(table, esize)
            struct.pack_into("<I", h, 88, zlib.crc32(table))
            struct.pack_into("<I", h, 16, 0)
            struct.pack_into("<I", h, 16, zlib.crc32(bytes(h[:hsize])))
            f.seek(entries_lba * SECTOR)
            f.write(table)
            f.seek(lba * SECTOR)
            f.write(h)
        f.flush()
        os.fsync(f.fileno())


def set_attrs(num, attrs):
    """A mutate function: write the attribute field of partition num (1-based)."""
    def mutate(table, esize):
        struct.pack_into("<Q", table, (num - 1) * esize + 48, attrs)
    return mutate


def remove_entry(num):
    """A mutate function: clear the entry of partition num, as if the partition were gone."""
    def mutate(table, esize):
        table[(num - 1) * esize:num * esize] = b"\0" * esize
    return mutate


def check_gpt(path):
    """The primary and the backup GPT must both read back with good CRCs and the same entries."""
    primary = image.read_gpt(path)
    with open(path, "rb") as f:
        f.seek(SECTOR)
        alt = struct.unpack_from("<Q", f.read(SECTOR), 32)[0]
        f.seek(alt * SECTOR)
        h = f.read(SECTOR)
        if h[:8] != b"EFI PART":
            raise FakeFWError("%s: no backup GPT header" % path)
        hsize, hcrc = struct.unpack_from("<II", h, 12)
        if zlib.crc32(h[:16] + b"\0" * 4 + h[20:hsize]) != hcrc:
            raise FakeFWError("%s: backup GPT header CRC is wrong" % path)
        entries_lba, n, esize, ecrc = struct.unpack_from("<QIII", h, 72)
        f.seek(entries_lba * SECTOR)
        table = f.read(n * esize)
    if zlib.crc32(table) != ecrc:
        raise FakeFWError("%s: backup GPT entry table CRC is wrong" % path)
    backup = [(i + 1, bytes(table[i * esize:(i + 1) * esize])) for i in range(n)
              if table[i * esize:i * esize + 16] != b"\0" * 16]
    prim = [p["num"] for p in primary["parts"]]
    if [b[0] for b in backup] != prim:
        raise FakeFWError("%s: primary and backup GPT list different partitions" % path)
    return primary


# ---------------------------------------------------------------- the firmware's choice

def _slots(path):
    try:
        return install.Disk(path).slots
    except install.InstallError as e:
        raise FakeFWError(str(e))


def choose(path, skip=()):
    """The ChromeOS kernel partition the firmware would start, or None."""
    return install.firmware_choice(_slots(path), skip=skip)


def extract(path, slot, work):
    """Kernel, initramfs and command line from the partition's kpart. Raises FakeFWError when the
    signature is rejected or the blob is not a kpart. Returns (kernel, initrd, cmdline)."""
    from . import qemutest  # heavy imports: only when a boot is really prepared
    os.makedirs(work, exist_ok=True)
    kpart = os.path.join(work, "slot%d.kpart" % slot.num)
    with open(path, "rb") as f:
        f.seek(slot.start * SECTOR)
        blob = f.read(slot.size)
    with open(kpart, "wb") as f:
        f.write(blob)
    try:
        install.verify_signature(kpart)
    except install.InstallError as e:
        raise FakeFWError("partition %d: %s" % (slot.num, e))
    try:
        kimg, initrd, kcmd = qemutest.kpart_contents(kpart, work)
    except SystemExit as e:
        raise FakeFWError("partition %d: %s" % (slot.num, e))
    return kimg, initrd, kcmd


def command_line(kcmd, partuuid, console=CONSOLE):
    """The kpart's command line with %U replaced by the PARTUUID and console=... in front."""
    return "console=%s %s" % (console, kcmd.replace("%U", partuuid.lower()))


class Boot:
    """What the firmware hands to the kernel: the partition, the files and the command line."""

    def __init__(self, slot, kernel, initrd, cmdline):
        self.num = slot.num
        self.name = slot.name
        self.partuuid = slot.guid.lower()
        self.kernel = kernel
        self.initrd = initrd
        self.cmdline = cmdline
        self.flags_before = slot.flags()

    def __repr__(self):
        return "Boot(p%d %s, %s)" % (self.num, self.name, self.cmdline)


def boot(path, work, console=CONSOLE):
    """Choose the partition, use up a try when it is not successful, and return a Boot. Raises
    FakeFWError when nothing is bootable (or every candidate fails its checks)."""
    skip = set()
    slots = _slots(path)
    while True:
        slot = install.firmware_choice(slots, skip=skip)
        if slot is None:
            cands = ", ".join("p%d (%s)" % (s.num, s.flags()) for s in slots if s.kpart) or "none"
            raise FakeFWError("nothing bootable on %s: no kernel partition has priority > 0 and "
                              "(successful or tries > 0). Kernel partitions: %s" % (path, cands))
        try:
            kernel, initrd, kcmd = extract(path, slot, work)
        except FakeFWError as e:
            print("fakefw: skipping: %s" % e)
            skip.add(slot.num)
            if not slot.successful:  # a bad entry: switched off
                rewrite_gpt(path, set_attrs(slot.num, image.cros_attrs(0, 0, False)))
            continue
        before = slot.flags()
        if not slot.successful:
            left = slot.tries - 1
            priority = slot.priority if left > 0 else 0
            attrs = image.cros_attrs(priority, max(left, 0), False)
            rewrite_gpt(path, set_attrs(slot.num, attrs))
            check_gpt(path)
            print("fakefw: p%d %s: tries %d -> %d, priority %d -> %d" % (
                slot.num, slot.name, slot.tries, max(left, 0), slot.priority, priority))
        else:
            print("fakefw: p%d %s: %s, tries unchanged" % (slot.num, slot.name, before))
        return Boot(slot, kernel, initrd, command_line(kcmd, slot.guid, console))


# ---------------------------------------------------------------- FAT32 (read only)

class FAT32:
    """Read-only FAT32 or FAT16 on one partition of a disk image. Long file names are read; deleted
    entries are skipped. Enough for the PERCH partition (no writes, no FAT12)."""

    def __init__(self, path, start_sector, sectors):
        self.path = path
        self.base = start_sector * SECTOR
        self.size = sectors * SECTOR
        with open(path, "rb") as f:
            f.seek(self.base)
            bs = f.read(SECTOR)
        self.small = bs[54:62] == b"FAT16   "
        if not self.small and bs[82:90] != b"FAT32   ":
            raise FakeFWError("%s: partition at sector %d is not FAT32 or FAT16" % (path, start_sector))
        self.bps = struct.unpack_from("<H", bs, 11)[0]
        self.spc = bs[13]
        reserved = struct.unpack_from("<H", bs, 14)[0]
        nfats = bs[16]
        fatsz = struct.unpack_from("<H", bs, 22)[0] if self.small else struct.unpack_from("<I", bs, 36)[0]
        self.root = 0 if self.small else struct.unpack_from("<I", bs, 44)[0]
        self.root_bytes = struct.unpack_from("<H", bs, 17)[0] * 32 if self.small else 0
        self.fat_at = self.base + reserved * self.bps
        self.root_at = self.fat_at + nfats * fatsz * self.bps
        self.data_at = self.root_at + self.root_bytes
        self.clus_bytes = self.spc * self.bps

    def cluster_offset(self, clus):
        return self.data_at + (clus - 2) * self.clus_bytes

    def _chain(self, f, first):
        out = []
        clus = first
        while 2 <= clus < (0xFFF7 if self.small else 0x0FFFFFF7):
            out.append(clus)
            if len(out) > 1 << 22:
                raise FakeFWError("%s: cluster chain loops" % self.path)
            f.seek(self.fat_at + clus * (2 if self.small else 4))
            if self.small:
                clus = struct.unpack("<H", f.read(2))[0]
            else:
                clus = struct.unpack("<I", f.read(4))[0] & 0x0FFFFFFF
        return out

    def _dir(self, f, first):
        data = bytearray()
        if self.small and not first:  # the root directory of FAT16 is not in clusters
            f.seek(self.root_at)
            data += f.read(self.root_bytes)
        for c in self._chain(f, first):
            f.seek(self.cluster_offset(c))
            data += f.read(self.clus_bytes)
        entries, lfn = [], {}
        for i in range(0, len(data), 32):
            e = data[i:i + 32]
            if e[0] == 0:
                break
            if e[0] == 0xE5:
                lfn = {}
                continue
            attr = e[11]
            if attr == 0x0F:
                seq = e[0] & 0x1F
                chunk = (bytes(e[1:11]) + bytes(e[14:26]) + bytes(e[28:32])).decode("utf-16-le",
                                                                             errors="replace")
                lfn[seq] = chunk
                continue
            if attr & 0x08:
                lfn = {}
                continue
            if lfn:
                name = "".join(lfn[k] for k in sorted(lfn)).split("\0")[0]
            else:
                base = bytes(e[0:8]).decode("cp437").rstrip()
                ext = bytes(e[8:11]).decode("cp437").rstrip()
                name = base + ("." + ext if ext else "")
            lfn = {}
            clus = (struct.unpack_from("<H", e, 20)[0] << 16) | struct.unpack_from("<H", e, 26)[0]
            entries.append({"name": name, "dir": bool(attr & 0x10), "cluster": clus,
                            "size": struct.unpack_from("<I", e, 28)[0]})
        return entries

    def lookup(self, relpath):
        """The directory entry of relpath (e.g. "perch/current"), case-insensitive."""
        parts = [p for p in relpath.split("/") if p]
        with open(self.path, "rb") as f:
            cur = self.root
            for i, want in enumerate(parts):
                hits = [e for e in self._dir(f, cur) if e["name"].lower() == want.lower()]
                if not hits:
                    raise FileNotFoundError(relpath)
                e = hits[0]
                if i < len(parts) - 1 and not e["dir"]:
                    raise FileNotFoundError(relpath)
                cur = e["cluster"] or self.root
            if e["dir"]:
                raise IsADirectoryError(relpath)
            return e

    def listdir(self, relpath=""):
        parts = [p for p in relpath.split("/") if p]
        with open(self.path, "rb") as f:
            cur = self.root
            for want in parts:
                hits = [e for e in self._dir(f, cur) if e["name"].lower() == want.lower() and e["dir"]]
                if not hits:
                    raise FileNotFoundError(relpath)
                cur = hits[0]["cluster"] or self.root
            return [e["name"] for e in self._dir(f, cur) if e["name"] not in (".", "..")]

    def read(self, relpath):
        e = self.lookup(relpath)
        if e["size"] == 0:
            return b""
        out = bytearray()
        with open(self.path, "rb") as f:
            for c in self._chain(f, e["cluster"]):
                f.seek(self.cluster_offset(c))
                out += f.read(self.clus_bytes)
        return bytes(out[:e["size"]])

    def file_offset(self, relpath, within=0):
        """Byte offset in the image of a byte inside the file's first cluster (or the file)."""
        e = self.lookup(relpath)
        return self.cluster_offset(e["cluster"]) + min(within, max(e["size"] - 1, 0), self.clus_bytes - 1)


def perch_fat(path):
    """FAT32 on the partition named PERCH of a Perch image or stick."""
    part = [p for p in image.read_gpt(path)["parts"] if p["name"] == "PERCH"]
    if not part:
        raise FakeFWError("%s has no partition named PERCH" % path)
    return FAT32(path, part[0]["start"], part[0]["size"])


def copy_image(src, dst):
    shutil.copyfile(src, dst)
    return dst
