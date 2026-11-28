# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""A small FAT32 and FAT16 writer and reader in pure Python: no mtools, no root, no mkfs.

make_fat32(path, size_bytes, label, files) writes a volume. files maps "dir/sub/name" to a source
file path or to bytes; a value of None makes an empty directory. Parent directories are created as
needed. Names that are not plain upper-case 8.3 get VFAT long file name entries (with the checksum
of their unique 8.3 alias). The volume has an FSInfo sector, a backup boot sector and two FATs.

make_fat16 writes the same for volumes too small for FAT32 (under about 33 MiB: the "lite" image's
PERCH partition). make_volume picks the right one.

read_fat32(path) reads either kind back as {"dir/sub/name": bytes, "empty/dir": None}.

The output is deterministic: the volume id is an argument and every timestamp is mtime (seconds
since the epoch, clamped to 1980 as FAT cannot store earlier dates; default 1980-01-01).
"""

import os
import struct
import time

SECTOR = 512
RESERVED_SECTORS = 32
NUM_FATS = 2
FSINFO_SECTOR = 1
BACKUP_BOOT_SECTOR = 6
EOC = 0x0FFFFFFF
MIN_FAT32_CLUSTERS = 65525      # fewer clusters make a volume FAT16 by definition
MIN_FAT16_CLUSTERS = 4085       # and fewer than this, FAT12
FAT16_ROOT_ENTRIES = 512
FAT16_EOC = 0xFFFF

ATTR_RO = 0x01
ATTR_VOLID = 0x08
ATTR_DIR = 0x10
ATTR_ARCHIVE = 0x20
ATTR_LFN = 0x0F
LFN_CHARS = 13
LFN_OFFSETS = (1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30)
DIR_ENTRY = 32

# characters a FAT 8.3 short name may hold (lower case is not among them)
SHORT_OK = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!#$%&'()-@^_`{}~")
BAD_NAME_CHARS = frozenset('*:<>?|\\"')


class _Node:
    def __init__(self, name, is_dir, src=None, parent=None):
        self.name = name
        self.is_dir = is_dir
        self.src = src
        self.parent = parent    # None for the root
        self.children = {}      # casefolded name -> _Node
        self.short = None       # 11-byte 8.3 name
        self.lfn = False        # needs long name entries
        self.clusters = []      # allocated chain (contiguous)
        self.size = 0

    def sorted_children(self):
        return [self.children[k] for k in sorted(self.children, key=lambda k: self.children[k].name)]


def _check_name(name, key):
    if name in (".", "..") or not name or len(name) > 255:
        raise ValueError("bad file name %r in %r" % (name, key))
    if any(c in BAD_NAME_CHARS or ord(c) < 0x20 for c in name):
        raise ValueError("file name %r has characters FAT cannot hold" % name)


def _split_ext(name):
    i = name.rfind(".")
    if i <= 0:
        return name, ""
    return name[:i], name[i + 1:]


def _is_83(name):
    base, ext = _split_ext(name)
    if not base or len(base) > 8 or len(ext) > 3 or "." in base:
        return False
    if (base + ("." + ext if ext else "")) != name:
        return False
    return all(c in SHORT_OK for c in base + ext)


def _alias_pieces(name):
    base, ext = _split_ext(name)
    base = "".join(c for c in base.upper() if c not in " .")
    ext = "".join(c for c in ext.upper() if c not in " .")
    base = "".join(c if c in SHORT_OK else "_" for c in base) or "FILE"
    ext = "".join(c if c in SHORT_OK else "_" for c in ext)[:3]
    return base, ext


def _assign_short_names(node):
    """Give every child of a directory its 8.3 name: the name itself when it is a valid short name,
    else a unique ~N alias. Names are assigned before aliases so an alias never takes a real name."""
    kids = node.sorted_children()
    used = set()
    for k in kids:
        if _is_83(k.name):
            base, ext = _split_ext(k.name)
            k.short = (base.ljust(8) + ext.ljust(3)).encode("ascii")
            k.lfn = False
            used.add(k.short)
        else:
            k.lfn = True
    for k in kids:
        if not k.lfn:
            continue
        base, ext = _alias_pieces(k.name)
        for n in range(1, 1000000):
            tail = "~%d" % n
            cand = ((base[:8 - len(tail)] + tail).ljust(8) + ext.ljust(3)).encode("ascii")
            if cand not in used:
                used.add(cand)
                k.short = cand
                break
        else:
            raise ValueError("no unique short name for %r" % k.name)
    for k in kids:
        if k.is_dir:
            _assign_short_names(k)


def _build_tree(files):
    root = _Node("", True)
    for key in sorted(files):
        parts = [p for p in key.split("/") if p]
        if not parts:
            raise ValueError("empty file name %r" % key)
        node = root
        for comp in parts[:-1]:
            _check_name(comp, key)
            node = _child(node, comp, key)
        leaf = parts[-1]
        _check_name(leaf, key)
        if files[key] is None:
            _child(node, leaf, key)
        else:
            if leaf.casefold() in node.children:
                raise ValueError("%r is given twice (names are not case sensitive)" % key)
            node.children[leaf.casefold()] = _Node(leaf, False, files[key], parent=node)
    return root


def _child(node, name, key):
    k = name.casefold()
    if k in node.children:
        c = node.children[k]
        if not c.is_dir:
            raise ValueError("%r: %r is a file, not a directory" % (key, name))
        return c
    c = _Node(name, True, parent=node)
    node.children[k] = c
    return c


def _size_of(src):
    if isinstance(src, (bytes, bytearray)):
        return len(src)
    return os.path.getsize(src)


def _dos_time(mtime):
    t = time.gmtime(max(int(mtime), 315532800))
    tm = (t.tm_hour << 11) | (t.tm_min << 5) | (t.tm_sec // 2)
    dt = ((t.tm_year - 1980) << 9) | (t.tm_mon << 5) | t.tm_mday
    return tm, dt


def _checksum(name11):
    s = 0
    for b in name11:
        s = (((s & 1) << 7) + (s >> 1) + b) & 0xFF
    return s


def _dir_entry(name11, attr, cluster, size, tm, dt):
    e = bytearray(DIR_ENTRY)
    e[0:11] = name11
    e[11] = attr
    struct.pack_into("<BBHHHHHHHI", e, 12, 0, 0, tm, dt, dt, cluster >> 16, tm, dt, cluster & 0xFFFF, size)
    return bytes(e)


def _lfn_entries(name, short):
    raw = name.encode("utf-16-le")
    units = [struct.unpack_from("<H", raw, i)[0] for i in range(0, len(raw), 2)]
    if len(units) % LFN_CHARS:
        units.append(0)                      # terminator, then 0xFFFF padding
        while len(units) % LFN_CHARS:
            units.append(0xFFFF)
    n = len(units) // LFN_CHARS
    cs = _checksum(short)
    out = []
    for i in range(n - 1, -1, -1):
        e = bytearray(DIR_ENTRY)
        e[0] = (i + 1) | (0x40 if i == n - 1 else 0)
        chunk = units[i * LFN_CHARS:(i + 1) * LFN_CHARS]
        for j, off in enumerate(LFN_OFFSETS):
            struct.pack_into("<H", e, off, chunk[j])
        e[11] = ATTR_LFN
        e[13] = cs
        out.append(bytes(e))
    return out


def _entries_of(node, is_root, label11, tm, dt):
    ents = []
    if is_root:
        ents.append(_dir_entry(label11, ATTR_VOLID, 0, 0, tm, dt))
    else:
        parent = node.parent
        ents.append(_dir_entry(b".          ", ATTR_DIR, node.clusters[0], 0, tm, dt))
        ents.append(_dir_entry(b"..         ", ATTR_DIR,
                               0 if parent.parent is None else parent.clusters[0], 0, tm, dt))
    for k in node.sorted_children():
        if k.lfn:
            ents += _lfn_entries(k.name, k.short)
        if k.is_dir:
            ents.append(_dir_entry(k.short, ATTR_DIR, k.clusters[0], 0, tm, dt))
        else:
            first = k.clusters[0] if k.clusters else 0
            ents.append(_dir_entry(k.short, ATTR_ARCHIVE, first, k.size, tm, dt))
    return ents


def _entry_count(node, is_root):
    n = 1 if is_root else 2
    for k in node.children.values():
        n += (len(k.name.encode("utf-16-le")) // 2 + LFN_CHARS - 1) // LFN_CHARS if k.lfn else 0
        n += 1
    return n


def _geometry(total_sectors, spc):
    fatsz = 1
    while True:
        nclus = (total_sectors - RESERVED_SECTORS - NUM_FATS * fatsz) // spc
        need = ((nclus + 2) * 4 + SECTOR - 1) // SECTOR
        if need <= fatsz:
            return fatsz, nclus
        fatsz = need


def _pick_spc(total_sectors):
    spc = 1
    while total_sectors // spc > (1 << 20) and spc < 64:
        spc *= 2
    return spc


def _label11(label):
    label = label.upper()
    if not label or len(label) > 11 or any(c not in SHORT_OK and c != " " for c in label):
        raise ValueError("bad volume label %r (1 to 11 characters of A-Z, 0-9, _ and the 8.3 punctuation)" % label)
    return label.ljust(11).encode("ascii")


def _allocate(root, csize, nclus, root_in_clusters):
    """Gives every directory and file its clusters, from cluster 2: directories first (the root too when it
    lives in clusters, as in FAT32), then files, each contiguous. Returns (dirs, files, clusters used)."""
    nxt = [2]

    def take(n):
        c = nxt[0]
        nxt[0] += n
        return list(range(c, c + n))

    dirs = []
    stack = [(root, True)]
    while stack:
        node, is_root = stack.pop(0)
        if is_root and not root_in_clusters:
            node.clusters = []
        else:
            node.clusters = take(max(1, (_entry_count(node, is_root) * DIR_ENTRY + csize - 1) // csize))
        dirs.append((node, is_root))
        stack.extend((k, False) for k in node.sorted_children() if k.is_dir)
    files_nodes = []
    stack = [root]
    while stack:
        d = stack.pop(0)
        for k in d.sorted_children():
            if k.is_dir:
                stack.append(k)
            else:
                k.size = _size_of(k.src)
                if k.size >= 1 << 32:
                    raise ValueError("%s is too big for FAT32" % k.name)
                k.clusters = take((k.size + csize - 1) // csize) if k.size else []
                files_nodes.append(k)
    used = nxt[0] - 2
    if used > nclus:
        raise ValueError("the files need %d MiB, the volume holds %d MiB" %
                         (-(-used * csize // (1 << 20)), nclus * csize >> 20))
    return dirs, files_nodes, used


def make_volume(path, size_bytes, label, files, **kw):
    """FAT32, or FAT16 when size_bytes is too small for FAT32."""
    total = size_bytes // SECTOR
    big = _geometry(total, _pick_spc(total))[1] >= MIN_FAT32_CLUSTERS
    return (make_fat32 if big else make_fat16)(path, size_bytes, label, files, **kw)


def make_fat32(path, size_bytes, label, files, volume_id=0x50455243, mtime=0, sectors_per_cluster=None):
    """Write a FAT32 volume of size_bytes (rounded down to 512) to path. See the module docstring."""
    label11 = _label11(label)
    total = size_bytes // SECTOR
    spc = sectors_per_cluster or _pick_spc(total)
    fatsz, nclus = _geometry(total, spc)
    if nclus < MIN_FAT32_CLUSTERS:
        raise ValueError("%d bytes is too small for FAT32 (needs %d clusters, has %d)" %
                         (size_bytes, MIN_FAT32_CLUSTERS, nclus))
    csize = spc * SECTOR
    data_start = RESERVED_SECTORS + NUM_FATS * fatsz

    root = _build_tree(files)
    _assign_short_names(root)
    tm, dt = _dos_time(mtime)
    dirs, files_nodes, used = _allocate(root, csize, nclus, True)

    fat = bytearray(fatsz * SECTOR)
    struct.pack_into("<I", fat, 0, 0x0FFFFFF8)
    struct.pack_into("<I", fat, 4, EOC)
    chains = [k for (k, _r) in dirs] + files_nodes
    for node in chains:
        cl = node.clusters
        for i, c in enumerate(cl):
            struct.pack_into("<I", fat, c * 4, cl[i + 1] if i + 1 < len(cl) else EOC)
    free = nclus - used

    boot = bytearray(SECTOR)
    boot[0:3] = b"\xEB\x58\x90"
    boot[3:11] = b"MSDOS5.0"
    struct.pack_into("<HBHBHHBHHHIIIHHIHH", boot, 11,
                     SECTOR, spc, RESERVED_SECTORS, NUM_FATS, 0, 0, 0xF8, 0, 63, 255, 0,
                     total, fatsz, 0, 0, 2, FSINFO_SECTOR, BACKUP_BOOT_SECTOR)
    boot[64] = 0x80
    boot[66] = 0x29
    struct.pack_into("<I", boot, 67, volume_id & 0xFFFFFFFF)
    boot[71:82] = label11
    boot[82:90] = b"FAT32   "
    boot[510:512] = b"\x55\xAA"
    fsinfo = bytearray(SECTOR)
    struct.pack_into("<I", fsinfo, 0, 0x41615252)
    struct.pack_into("<I", fsinfo, 484, 0x61417272)
    struct.pack_into("<I", fsinfo, 488, free)
    struct.pack_into("<I", fsinfo, 492, next_free(fat, nclus))
    struct.pack_into("<I", fsinfo, 508, 0xAA550000)

    with open(path, "wb") as f:
        f.truncate(total * SECTOR)
        f.seek(0)
        f.write(boot)
        f.seek(FSINFO_SECTOR * SECTOR)
        f.write(fsinfo)
        f.seek(BACKUP_BOOT_SECTOR * SECTOR)
        f.write(boot)
        f.seek((BACKUP_BOOT_SECTOR + FSINFO_SECTOR) * SECTOR)
        f.write(fsinfo)
        for i in range(NUM_FATS):
            f.seek((RESERVED_SECTORS + i * fatsz) * SECTOR)
            f.write(fat)
        for node, is_root in dirs:
            ents = _entries_of(node, is_root, label11, tm, dt)
            blob = b"".join(ents)
            blob += b"\0" * (len(node.clusters) * csize - len(blob))
            f.seek((data_start + (node.clusters[0] - 2) * spc) * SECTOR)
            f.write(blob)
        for node in files_nodes:
            if not node.clusters:
                continue                        # empty file: no data
            f.seek((data_start + (node.clusters[0] - 2) * spc) * SECTOR)
            _copy_into(f, node.src, node.size)
    return path


def make_fat16(path, size_bytes, label, files, volume_id=0x50455243, mtime=0):
    """Write a FAT16 volume of size_bytes (rounded down to 512) to path: one reserved sector, two FATs,
    a root directory of fixed size, then the clusters."""
    label11 = _label11(label)
    total = size_bytes // SECTOR
    root_sectors = FAT16_ROOT_ENTRIES * DIR_ENTRY // SECTOR
    spc = 1
    while True:
        fatsz = 1
        while True:
            nclus = (total - 1 - NUM_FATS * fatsz - root_sectors) // spc
            need = ((nclus + 2) * 2 + SECTOR - 1) // SECTOR
            if need <= fatsz:
                break
            fatsz = need
        if nclus < MIN_FAT32_CLUSTERS or spc >= 64:
            break
        spc *= 2
    if not MIN_FAT16_CLUSTERS <= nclus < MIN_FAT32_CLUSTERS:
        raise ValueError("%d bytes does not make a FAT16 volume (%d clusters)" % (size_bytes, nclus))
    csize = spc * SECTOR
    root_start = 1 + NUM_FATS * fatsz
    data_start = root_start + root_sectors

    root = _build_tree(files)
    _assign_short_names(root)
    tm, dt = _dos_time(mtime)
    if _entry_count(root, True) > FAT16_ROOT_ENTRIES:
        raise ValueError("too many files in the root directory")
    dirs, files_nodes, _used = _allocate(root, csize, nclus, False)

    fat = bytearray(fatsz * SECTOR)
    struct.pack_into("<HH", fat, 0, 0xFFF8, FAT16_EOC)
    for node in [k for (k, _r) in dirs] + files_nodes:
        cl = node.clusters
        for i, c in enumerate(cl):
            struct.pack_into("<H", fat, c * 2, cl[i + 1] if i + 1 < len(cl) else FAT16_EOC)

    boot = bytearray(SECTOR)
    boot[0:3] = b"\xEB\x3C\x90"
    boot[3:11] = b"MSDOS5.0"
    struct.pack_into("<HBHBHHBHHHII", boot, 11, SECTOR, spc, 1, NUM_FATS, FAT16_ROOT_ENTRIES,
                     total if total < 0x10000 else 0, 0xF8, fatsz, 63, 255, 0,
                     total if total >= 0x10000 else 0)
    boot[36] = 0x80
    boot[38] = 0x29
    struct.pack_into("<I", boot, 39, volume_id & 0xFFFFFFFF)
    boot[43:54] = label11
    boot[54:62] = b"FAT16   "
    boot[510:512] = b"\x55\xAA"

    with open(path, "wb") as f:
        f.truncate(total * SECTOR)
        f.write(boot)
        for i in range(NUM_FATS):
            f.seek((1 + i * fatsz) * SECTOR)
            f.write(fat)
        for node, is_root in dirs:
            blob = b"".join(_entries_of(node, is_root, label11, tm, dt))
            if is_root:
                f.seek(root_start * SECTOR)
            else:
                blob += b"\0" * (len(node.clusters) * csize - len(blob))
                f.seek((data_start + (node.clusters[0] - 2) * spc) * SECTOR)
            f.write(blob)
        for node in files_nodes:
            if not node.clusters:
                continue
            f.seek((data_start + (node.clusters[0] - 2) * spc) * SECTOR)
            _copy_into(f, node.src, node.size)
    return path


def next_free(fat, nclus):
    for c in range(2, nclus + 2):
        if struct.unpack_from("<I", fat, c * 4)[0] & 0x0FFFFFFF == 0:
            return c
    return 0xFFFFFFFF


def _copy_into(f, src, size):
    if isinstance(src, (bytes, bytearray)):
        f.write(bytes(src))
        return
    left = size
    with open(src, "rb") as s:
        while left:
            block = s.read(min(left, 4 << 20))
            if not block:
                raise OSError("%s shrank while it was written" % src)
            f.write(block)
            left -= len(block)


# ---------------------------------------------------------------- reading

def read_fat32(path):
    """Read a FAT32 volume written by make_fat32 (or any FAT32 with 8.3 and VFAT names): returns
    {"dir/sub/name": bytes} for files and {"dir/empty": None} for directories. Raises ValueError."""
    with open(path, "rb") as f:
        boot = f.read(SECTOR)
        if len(boot) < SECTOR or boot[510:512] != b"\x55\xAA":
            raise ValueError("%s is not a FAT volume (no boot signature)" % path)
        bps = struct.unpack_from("<H", boot, 11)[0]
        spc = boot[13]
        rsv = struct.unpack_from("<H", boot, 14)[0]
        nfats = boot[16]
        small = boot[54:62] == b"FAT16   "
        fatsz = struct.unpack_from("<H", boot, 22)[0] if small else struct.unpack_from("<I", boot, 36)[0]
        root_clus = 0 if small else struct.unpack_from("<I", boot, 44)[0]
        root_bytes = struct.unpack_from("<H", boot, 17)[0] * DIR_ENTRY
        if bps != SECTOR or spc == 0 or fatsz == 0 or nfats == 0:
            raise ValueError("%s is not a FAT32 or FAT16 volume" % path)
        root_at = (rsv + nfats * fatsz) * SECTOR
        data_start = root_at + (root_bytes if small else 0)
        csize = spc * SECTOR
        f.seek(rsv * SECTOR)
        fat = f.read(fatsz * SECTOR)
        width, last = (2, 0xFFF0) if small else (4, 0x0FFFFFF0)

        def entry(c):
            return struct.unpack_from("<H" if small else "<I", fat, c * width)[0] & 0x0FFFFFFF

        def chain(c):
            out = []
            while 2 <= c < last:
                out.append(c)
                if len(out) > len(fat) // width:
                    raise ValueError("cluster chain loops in %s" % path)
                c = entry(c)
            return out

        def read_clusters(cl):
            blobs = []
            for c in cl:
                f.seek(data_start + (c - 2) * csize)
                blobs.append(f.read(csize))
            return b"".join(blobs)

        result = {}

        def walk(first, prefix):
            if small and not first:     # the root directory of FAT16 is not in clusters
                f.seek(root_at)
                data = f.read(root_bytes)
            else:
                data = read_clusters(chain(first))
            lfn, lfn_sum = {}, None
            for off in range(0, len(data), DIR_ENTRY):
                e = data[off:off + DIR_ENTRY]
                if e[0] == 0:
                    break
                if e[0] == 0xE5:
                    lfn, lfn_sum = {}, None
                    continue
                attr = e[11]
                if attr & 0x3F == ATTR_LFN:
                    seq = e[0] & 0x1F
                    if e[0] & 0x40:
                        lfn, lfn_sum = {}, e[13]
                    raw = b"".join(e[o:o + 2] for o in LFN_OFFSETS)
                    lfn[seq] = raw
                    continue
                name11 = bytes(e[0:11])
                use_lfn = (lfn and lfn_sum == _checksum(name11) and sorted(lfn) == list(range(1, len(lfn) + 1)))
                if use_lfn:
                    raw = b"".join(lfn[s] for s in sorted(lfn))
                    units = [struct.unpack_from("<H", raw, i)[0] for i in range(0, len(raw), 2)]
                    if 0 in units:
                        units = units[:units.index(0)]
                    name = struct.pack("<%dH" % len(units), *units).decode("utf-16-le")
                else:
                    base = name11[:8].rstrip(b" ").decode("ascii", "replace")
                    ext = name11[8:].rstrip(b" ").decode("ascii", "replace")
                    name = base + ("." + ext if ext else "")
                lfn, lfn_sum = {}, None
                if attr & ATTR_VOLID and not attr & ATTR_DIR:
                    continue
                if name in (".", ".."):
                    continue
                cluster = (struct.unpack_from("<H", e, 20)[0] << 16) | struct.unpack_from("<H", e, 26)[0]
                size = struct.unpack_from("<I", e, 28)[0]
                path_in = prefix + name
                if attr & ATTR_DIR:
                    result[path_in] = None
                    walk(cluster, path_in + "/")
                else:
                    cl = chain(cluster) if cluster else []
                    result[path_in] = read_clusters(cl)[:size]
                    if len(result[path_in]) != size:
                        raise ValueError("%s: file %s is cut short" % (path, path_in))

        walk(root_clus, "")
    return result
