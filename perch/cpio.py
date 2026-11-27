# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""newc (SVR4, no CRC) cpio writer for initramfs images. Builds the tree in memory, so device
nodes and root ownership need no privileges on the build host."""

import lzma
import stat

S_IFDIR, S_IFREG, S_IFLNK, S_IFCHR = 0o040000, 0o100000, 0o120000, 0o020000


class Initramfs:
    def __init__(self, mtime=0):
        self.entries = {}  # path -> (mode, data, rdev)
        self.mtime = mtime

    def _parents(self, path):
        parts = path.strip("/").split("/")[:-1]
        cur = ""
        for p in parts:
            cur = cur + "/" + p if cur else p
            if cur not in self.entries:
                self.entries[cur] = (S_IFDIR | 0o755, b"", (0, 0))

    def mkdir(self, path, mode=0o755):
        path = path.strip("/")
        self._parents(path)
        self.entries[path] = (S_IFDIR | mode, b"", (0, 0))

    def file(self, path, data, mode=0o644):
        path = path.strip("/")
        self._parents(path)
        self.entries[path] = (S_IFREG | mode, bytes(data), (0, 0))

    def symlink(self, path, target):
        path = path.strip("/")
        self._parents(path)
        self.entries[path] = (S_IFLNK | 0o777, target.encode(), (0, 0))

    def chardev(self, path, major, minor, mode=0o600):
        path = path.strip("/")
        self._parents(path)
        self.entries[path] = (S_IFCHR | mode, b"", (major, minor))

    def has(self, path):
        return path.strip("/") in self.entries

    def size(self):
        return sum(len(d) for _m, d, _r in self.entries.values())

    def to_cpio(self):
        out = bytearray()

        def rec(ino, name, mode, data, rdev):
            nb = name.encode() + b"\0"
            hdr = "070701" + "".join("%08X" % v for v in (
                ino, mode, 0, 0, 2 if stat.S_ISDIR(mode) else 1, self.mtime, len(data),
                0, 0, rdev[0], rdev[1], len(nb), 0))
            out.extend(hdr.encode())
            out.extend(nb)
            out.extend(b"\0" * (-len(out) % 4))
            out.extend(data)
            out.extend(b"\0" * (-len(out) % 4))

        # parents sort before children because "a" < "a/b"; order is deterministic
        for ino, name in enumerate(sorted(self.entries), start=1):
            mode, data, rdev = self.entries[name]
            rec(ino, name, mode, data, rdev)
        rec(0, "TRAILER!!!", 0, b"", (0, 0))
        out.extend(b"\0" * (-len(out) % 512))
        return bytes(out)


def xz_for_kernel(data):
    """xz as the kernel's initramfs decompressor wants it: CRC32 check, LZMA2 only."""
    return lzma.compress(data, format=lzma.FORMAT_XZ, check=lzma.CHECK_CRC32,
                         filters=[{"id": lzma.FILTER_LZMA2, "preset": 9 | lzma.PRESET_EXTREME,
                                   "dict_size": 1 << 20}])
