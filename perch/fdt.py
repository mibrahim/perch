# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Minimal flattened device tree (DTB) reader: nodes with their compatible, status and name."""

import struct

FDT_MAGIC = 0xD00DFEED
FDT_BEGIN_NODE, FDT_END_NODE, FDT_PROP, FDT_NOP, FDT_END = 1, 2, 3, 4, 9


class Node:
    def __init__(self, path, name):
        self.path = path
        self.name = name
        self.props = {}

    def strings(self, prop):
        raw = self.props.get(prop)
        if raw is None:
            return []
        return [s.decode(errors="replace") for s in raw.rstrip(b"\0").split(b"\0")]

    @property
    def compatible(self):
        return self.strings("compatible")

    @property
    def enabled(self):
        st = self.strings("status")
        return not st or st[0] in ("okay", "ok")


def parse(data):
    """Return all nodes of a DTB in document order."""
    magic, _total, off_struct, off_strings = struct.unpack_from(">IIII", data, 0)
    if magic != FDT_MAGIC:
        raise ValueError("not a DTB")
    pos = off_struct
    stack, nodes = [], []

    def cstr(at):
        end = data.index(b"\0", at)
        return data[at:end].decode(errors="replace"), end + 1

    while True:
        tok, = struct.unpack_from(">I", data, pos)
        pos += 4
        if tok == FDT_BEGIN_NODE:
            name, pos = cstr(pos)
            pos = (pos + 3) & ~3
            path = "/" if not stack else (stack[-1].path.rstrip("/") + "/" + name)
            node = Node(path, name)
            stack.append(node)
            nodes.append(node)
        elif tok == FDT_END_NODE:
            stack.pop()
        elif tok == FDT_PROP:
            ln, nameoff = struct.unpack_from(">II", data, pos)
            pos += 8
            pname, _ = cstr(off_strings + nameoff)
            stack[-1].props[pname] = data[pos:pos + ln]
            pos = (pos + ln + 3) & ~3
        elif tok == FDT_NOP:
            continue
        elif tok == FDT_END:
            return nodes
        else:
            raise ValueError("bad FDT token %d" % tok)


def enabled_nodes(data):
    """Nodes whose own status and all ancestors' status are okay."""
    disabled = []
    out = []
    for n in parse(data):
        if any(n.path.startswith(p.rstrip("/") + "/") for p in disabled):
            continue
        if not n.enabled:
            disabled.append(n.path)
            continue
        out.append(n)
    return out


def modaliases(data):
    """OF modalias strings like the kernel's: of:N<name>T<type>C<compat>C<compat>..."""
    out = []
    for n in enabled_nodes(data):
        comp = n.compatible
        if not comp:
            continue
        name = n.name.split("@")[0]
        typ = n.strings("device_type")
        out.append("of:N%sT%s%s" % (name, typ[0] if typ else "<NULL>", "".join("C" + c for c in comp)))
    return out


def root_compatible(data):
    return parse(data)[0].compatible


def drop_props(data, names):
    """A copy of the DTB with the named properties (in any node) overwritten by NOP tokens."""
    magic, _total, off_struct, off_strings = struct.unpack_from(">IIII", data, 0)
    if magic != FDT_MAGIC:
        raise ValueError("not a DTB")
    out = bytearray(data)
    pos = off_struct
    while True:
        tok, = struct.unpack_from(">I", data, pos)
        start = pos
        pos += 4
        if tok == FDT_BEGIN_NODE:
            pos = (data.index(b"\0", pos) + 1 + 3) & ~3
        elif tok == FDT_PROP:
            ln, nameoff = struct.unpack_from(">II", data, pos)
            pos = (pos + 8 + ln + 3) & ~3
            at = off_strings + nameoff
            if data[at:data.index(b"\0", at)].decode(errors="replace") in names:
                out[start:pos] = struct.pack(">I", FDT_NOP) * ((pos - start) // 4)
        elif tok == FDT_END:
            return bytes(out)
