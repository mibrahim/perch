# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Just enough ELF64 little-endian parsing: section contents by name and DT_NEEDED entries."""

import struct


def _sections(data):
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        raise ValueError("not a little-endian ELF64 file")
    shoff, = struct.unpack_from("<Q", data, 0x28)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", data, 0x3A)
    secs = []
    for i in range(shnum):
        off = shoff + i * shentsize
        name, typ, _flags, _addr, offset, size, link = struct.unpack_from("<IIQQQQI", data, off)
        secs.append((name, typ, offset, size, link))
    stroff, strsize = secs[shstrndx][2], secs[shstrndx][3]
    strtab = data[stroff:stroff + strsize]
    out = []
    for name, typ, offset, size, link in secs:
        end = strtab.index(b"\0", name)
        out.append((strtab[name:end].decode(), typ, offset, size, link))
    return out


def section(data, wanted):
    for name, _typ, offset, size, _link in _sections(data):
        if name == wanted:
            return data[offset:offset + size]
    return None


def needed(data):
    """Shared library names from the dynamic section (empty for static binaries)."""
    secs = _sections(data)
    for name, typ, offset, size, link in secs:
        if name == ".dynamic":
            str_off, str_size = secs[link][2], secs[link][3]
            dynstr = data[str_off:str_off + str_size]
            out = []
            for i in range(0, size, 16):
                tag, val = struct.unpack_from("<qQ", data, offset + i)
                if tag == 0:
                    break
                if tag == 1:  # DT_NEEDED
                    out.append(dynstr[val:dynstr.index(b"\0", val)].decode())
            return out
    return []


def modinfo(data):
    """Return the .modinfo key/value pairs of a kernel module as a list of (key, value)."""
    raw = section(data, ".modinfo") or b""
    out = []
    for item in raw.split(b"\0"):
        if b"=" in item:
            k, _, v = item.decode(errors="replace").partition("=")
            out.append((k, v))
    return out
