# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Build-time device tree variants: switch nodes off according to a rule file, with fdtput."""

import os
import shutil
import subprocess

from . import fdt


def parse_rules(path):
    rules = {"board": [], "disable": [], "keep": []}
    with open(path) as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            key, _, value = line.partition(" ")
            if key not in rules or not value.strip():
                raise SystemExit("%s: cannot read %r" % (path, line))
            rules[key].append(value.strip())
    return rules


def _matching(nodes, rule):
    if rule.startswith("/"):
        return [n for n in nodes if n.path == rule]
    return [n for n in nodes if rule in n.compatible]


def applies_to(data, rules):
    return any(b in fdt.root_compatible(data) for b in rules["board"])


def disable_nodes(src, dst, rules):
    """Copy the DTB src to dst with the rules applied; return the paths switched off. Fails when a
    rule matches nothing or a node to keep is not enabled afterwards."""
    with open(src, "rb") as f:
        data = f.read()
    enabled = fdt.enabled_nodes(data)
    off = []
    for rule in rules["disable"]:
        hits = _matching(enabled, rule)
        if not hits:
            raise SystemExit("%s: nothing enabled matches 'disable %s'" % (os.path.basename(src), rule))
        off += [n.path for n in hits if n.path not in off]
    shutil.copy(src, dst)
    for path in off:
        subprocess.run(["fdtput", "-t", "s", dst, path, "status", "disabled"], check=True)
    with open(dst, "rb") as f:
        after = fdt.enabled_nodes(f.read())
    for rule in rules["keep"]:
        if not _matching(after, rule):
            raise SystemExit("%s: 'keep %s' is not enabled after the changes" % (os.path.basename(src), rule))
    return off
