# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Kernel module selection without depmod: read every module's .modinfo, match device tree
modaliases, resolve depends/softdeps, and emit the modules in load order."""

import fnmatch
import json
import lzma
import os
import re

from . import elf, fdt


def _modname(path):
    base = os.path.basename(path)
    base = re.sub(r"\.ko(\.xz|\.zst|\.gz)?$", "", base)
    return base.replace("-", "_")


def _read_ko(path):
    with open(path, "rb") as f:
        data = f.read()
    if path.endswith(".xz"):
        data = lzma.decompress(data)
    elif path.endswith(".zst"):
        from compression import zstd
        data = zstd.decompress(data)
    return data


class ModuleIndex:
    def __init__(self, moddir, cache_file, builtin_file=None):
        """moddir = .../lib/modules/<version>; cache_file holds the parsed .modinfo (JSON);
        builtin_file = modules.builtin (default: the one in moddir, if any)."""
        self.moddir = moddir
        self.builtin = set()
        builtin_file = builtin_file or os.path.join(moddir, "modules.builtin")
        if os.path.exists(builtin_file):
            with open(builtin_file) as f:
                self.builtin = {_modname(line.strip()) for line in f if line.strip()}
        stamp = os.path.getmtime(moddir)
        if os.path.exists(cache_file):
            with open(cache_file) as f:
                cached = json.load(f)
            if cached.get("stamp") == stamp and cached.get("moddir") == moddir:
                self.mods = cached["mods"]
                return
        self.mods = {}
        for root, _dirs, files in os.walk(os.path.join(moddir, "kernel")):
            for fn in files:
                if ".ko" not in fn:
                    continue
                p = os.path.join(root, fn)
                info = elf.modinfo(_read_ko(p))
                name = _modname(fn)
                rec = {"path": os.path.relpath(p, moddir), "depends": [], "softdep": [], "alias": []}
                for k, v in info:
                    if k == "depends":
                        rec["depends"] = [d.replace("-", "_") for d in v.split(",") if d]
                    elif k == "softdep":
                        # "pre: a b post: c"
                        rec["softdep"] += [w.replace("-", "_") for w in v.split()
                                           if not w.endswith(":")]
                    elif k == "alias":
                        rec["alias"].append(v)
                self.mods[name] = rec
        with open(cache_file, "w") as f:
            json.dump({"stamp": stamp, "moddir": moddir, "mods": self.mods}, f)

    def resolve(self, name):
        n = name.replace("-", "_")
        if n in self.mods:
            return n
        for mname, rec in self.mods.items():  # alias lookup, e.g. "crypto-crc32c"
            if any(fnmatch.fnmatchcase(name, a) for a in rec["alias"]):
                return mname
        return None

    def available(self, names):
        """The names that are modules or built into this kernel."""
        return [n for n in names if self.resolve(n) is not None or n.replace("-", "_") in self.builtin]

    def for_dtb(self, dtb_data):
        """Modules whose OF aliases match an enabled node of the DTB: {module: [compatible,...]}."""
        aliases = [(m, a) for m, r in self.mods.items() for a in r["alias"] if a.startswith("of:")]
        hits = {}
        compats = [n.compatible[0] for n in fdt.enabled_nodes(dtb_data) if n.compatible]
        for ma, compat in zip(fdt.modaliases(dtb_data), compats):  # same nodes, same order
            for m, a in aliases:
                if fnmatch.fnmatchcase(ma, a):
                    hits.setdefault(m, set()).add(compat)
        return {m: sorted(v) for m, v in hits.items()}

    def load_order(self, names):
        """Dependency-first order of names plus their depends and softdeps (missing softdeps skipped)."""
        order, state = [], {}

        def visit(n, soft):
            if n.replace("-", "_") in self.builtin:
                return
            real = self.resolve(n)
            if real is None:
                if soft:
                    return
                raise KeyError("module %s not found" % n)
            if state.get(real) == "done":
                return
            if state.get(real) == "busy":
                return  # softdep cycles exist (pre/post); break them
            state[real] = "busy"
            rec = self.mods[real]
            for d in rec["depends"]:
                visit(d, False)
            for d in rec["softdep"]:
                visit(d, True)
            state[real] = "done"
            order.append(real)

        for n in names:
            visit(n, False)
        return order

    def decompressed(self, name):
        return _read_ko(os.path.join(self.moddir, self.mods[name]["path"]))
