# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""The Perch bundle (design sections 2 and 3): the squashfs with perch.sh, the tools and graphics,
its manifest, and the "current" file of the PERCH partition.

make_bundle() builds the squashfs with mksquashfs (squashfs-tools; reproducible: the times come from
SOURCE_DATE_EPOCH, default 0) and returns the files the PERCH partition holds. check_partition() reads
such a partition back and verifies it the way stage 1 does (current, manifest, checksums)."""

import hashlib
import os
import re
import shutil
import subprocess

MANIFEST_MAGIC = "perch-manifest 1"
VERSION_RE = re.compile(r"[0-9]+(\.[0-9]+)*")
SHA_LINE_RE = re.compile(r"([0-9a-f]{64})  ([^\x00-\x1f/]+)")


class BundleError(ValueError):
    pass


def check_version(version):
    """A version of dotted numbers, e.g. 0.0.1; raise BundleError otherwise."""
    if not VERSION_RE.fullmatch(version or ""):
        raise BundleError("version %r is not dotted numbers (like 0.0.1)" % version)
    return version


def bundle_name(version, build=None):
    """tools-<version>, with ".b<build>" (8 hex digits) when the build is told apart from others of the
    version, so that both can be on one PERCH partition."""
    if build is not None and not re.fullmatch(r"[0-9a-f]{8}", build):
        raise BundleError("build %r is not 8 hex digits" % build)
    return "tools-" + check_version(version) + (".b" + build if build else "")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _check_file_name(name):
    if not name or "/" in name or name.startswith(".") or "\n" in name or "\x00" in name:
        raise BundleError("bad file name in manifest: %r" % name)
    return name


def format_manifest(version, files):
    """files: [(sha256 hex, name)]. Returns the manifest text (section 2)."""
    lines = [MANIFEST_MAGIC, "version " + check_version(version)]
    lines += ["%s  %s" % (sha, _check_file_name(name)) for sha, name in files]
    lines.append("end")
    return "\n".join(lines) + "\n"


def parse_manifest(data):
    """Parse manifest text (str or bytes). Returns {"version": str, "files": [(sha, name)]}.
    Raises BundleError when it is not a valid, complete manifest."""
    if isinstance(data, bytes):
        try:
            data = data.decode("utf-8")
        except UnicodeDecodeError:
            raise BundleError("manifest is not text")
    if not data.endswith("\n"):
        raise BundleError("manifest is truncated (no final line end)")
    lines = data[:-1].split("\n")
    if not lines or lines[0] != MANIFEST_MAGIC:
        raise BundleError("not a Perch manifest (first line is not %r)" % MANIFEST_MAGIC)
    if len(lines) < 2 or lines[-1] != "end":
        raise BundleError("manifest is truncated (no end line)")
    if not lines[1].startswith("version "):
        raise BundleError("manifest has no version line")
    version = check_version(lines[1][len("version "):])
    files = []
    for ln in lines[2:-1]:
        m = SHA_LINE_RE.fullmatch(ln)
        if not m:
            raise BundleError("bad manifest line %r" % ln)
        files.append((m.group(1), _check_file_name(m.group(2))))
    if not files:
        raise BundleError("manifest lists no files")
    return {"version": version, "files": files}


def check_partition(root):
    """Verify the bundle that perch/current names in the PERCH partition's tree at root (the directory
    that holds perch/). Returns {"name", "version", "files": [(sha, name)]} and raises BundleError
    with the reason otherwise (the same reasons stage 1 reports)."""
    pdir = os.path.join(root, "perch")
    try:
        with open(os.path.join(pdir, "current"), "rb") as f:
            cur = f.read()
    except OSError:
        raise BundleError("no perch/current")
    try:
        name = cur.decode("ascii").strip("\n")
    except UnicodeDecodeError:
        raise BundleError("perch/current is not text")
    if not name or "\n" in name:
        raise BundleError("perch/current is empty")
    if not re.fullmatch(r"tools-[0-9]+(\.[0-9]+)*(\.b[0-9a-f]{8})?", name):
        raise BundleError("perch/current names %r, not a bundle" % name)
    man_path = os.path.join(pdir, name + ".manifest")
    if not os.path.exists(man_path):
        raise BundleError("manifest %s.manifest is missing" % name)
    with open(man_path, "rb") as f:
        man = parse_manifest(f.read())
    if re.sub(r"\.b[0-9a-f]{8}$", "", name) != bundle_name(man["version"]):
        raise BundleError("manifest version %s does not match %s" % (man["version"], name))
    names = [n for _s, n in man["files"]]
    if name + ".sqfs" not in names:
        raise BundleError("manifest does not list %s.sqfs" % name)
    for sha, fname in man["files"]:
        path = os.path.join(pdir, fname)
        if not os.path.isfile(path):
            raise BundleError("file %s is missing" % fname)
        if sha256_file(path) != sha:
            raise BundleError("checksum mismatch: %s" % fname)
    return {"name": name, "version": man["version"], "files": man["files"]}


def _stage(staging, tree, version):
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging)
    entries = dict(tree)
    if "VERSION" in entries:
        raise BundleError("VERSION is written by make_bundle")
    entries["VERSION"] = (version + "\n").encode("ascii")
    for rel in sorted(entries):
        if rel.startswith("/") or ".." in rel.split("/") or not rel:
            raise BundleError("bad bundle path %r" % rel)
        dst = os.path.join(staging, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        src = entries[rel]
        if isinstance(src, (bytes, bytearray)):
            with open(dst, "wb") as f:
                f.write(src)
        else:
            shutil.copyfile(src, dst)
        executable = rel.endswith(".sh") or rel.startswith(("sbin/", "bin/"))
        os.chmod(dst, 0o755 if executable else 0o644)
    return entries


def make_bundle(work, version, tree, epoch=None, build=None):
    """Build the bundle in work/ and return {"name", "version", "sqfs", "manifest", "current",
    "partition_files": {path on PERCH: local file}, "contents": {bundle path: sha256}}.

    tree maps paths inside the squashfs (e.g. "perch.sh", "lib/dtb.sh", "bin/perch-gui") to a source
    file path or bytes; VERSION is added. The PERCH partition gets perch/current, perch/<name>.sqfs,
    perch/<name>.manifest; the caller adds the rest (logs/, settings.txt)."""
    check_version(version)
    if shutil.which("mksquashfs") is None:
        raise BundleError("mksquashfs is missing: sudo apt install squashfs-tools")
    if epoch is None:
        epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "0") or "0")
    name = bundle_name(version, build)
    os.makedirs(work, exist_ok=True)
    staging = os.path.join(work, "bundle-tree")
    entries = _stage(staging, tree, version)
    sqfs = os.path.join(work, name + ".sqfs")
    if os.path.exists(sqfs):
        os.unlink(sqfs)
    cmd = ["mksquashfs", staging, sqfs, "-comp", "xz", "-all-root", "-noappend", "-quiet",
           "-mkfs-time", str(epoch), "-all-time", str(epoch)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise BundleError("mksquashfs failed:\n" + r.stderr)
    sqfs_sha = sha256_file(sqfs)
    manifest = os.path.join(work, name + ".manifest")
    with open(manifest, "w") as f:
        f.write(format_manifest(version, [(sqfs_sha, name + ".sqfs")]))
    current = os.path.join(work, "current")
    with open(current, "w") as f:
        f.write(name + "\n")
    contents = {}
    for rel in sorted(entries):
        dst = os.path.join(staging, rel)
        contents[rel] = sha256_file(dst)
    return {"name": name, "version": version, "sqfs": sqfs, "manifest": manifest, "current": current,
            "partition_files": {"perch/current": current,
                                "perch/%s.sqfs" % name: sqfs,
                                "perch/%s.manifest" % name: manifest},
            "contents": contents, "sqfs_sha256": sqfs_sha, "sqfs_bytes": os.path.getsize(sqfs)}
