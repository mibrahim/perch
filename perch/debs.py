# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Debian archive access: package indexes, downloads with SHA256 checks, and .deb unpacking.

Only the Python standard library is used. Trust chain:
  InRelease (OpenPGP-signed; checked with gpgv when a Debian keyring is available)
    -> SHA256 of Packages.xz -> SHA256 of every .deb.
"""

import hashlib
import http.client
import io
import lzma
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request

ARCH = "arm64"

# (base URL, suite) pairs; later suites override earlier ones when they carry a newer version.
DEFAULT_SOURCES = [
    ("https://deb.debian.org/debian", "trixie"),
    ("https://deb.debian.org/debian", "trixie-updates"),
    ("https://security.debian.org/debian-security", "trixie-security"),
]

KEYRINGS = [
    "/usr/share/keyrings/debian-archive-keyring.gpg",
    "/usr/share/keyrings/debian-archive-keyring.pgp",
]

USER_AGENT = "perch-build/0 (+python-urllib)"


def log(msg):
    print("perch: " + msg, file=sys.stderr, flush=True)


def fetch(url, dest=None, tries=3):
    """Download url; return bytes, or write to dest (atomically) and return dest. A broken
    connection is tried again."""
    for attempt in range(1, tries):
        try:
            return _fetch_once(url, dest)
        except urllib.error.HTTPError:
            raise  # the server answered: asking again would not help
        except (OSError, http.client.HTTPException) as e:
            log("download failed (%s), trying again" % e)
            time.sleep(2 * attempt)
    return _fetch_once(url, dest)


def _fetch_once(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=120) as r:
        if dest is None:
            return r.read()
        tmp = dest + ".part"
        with open(tmp, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
    os.replace(tmp, dest)
    return dest


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ---------------------------------------------------------------- Debian version comparison

def _order(c):
    if c.isdigit():
        return 0
    if c.isalpha():
        return ord(c)
    if c == "~":
        return -1
    if c:
        return ord(c) + 256
    return 0


def _cmp_part(a, b):
    ia = ib = 0
    while ia < len(a) or ib < len(b):
        diff = 0
        while (ia < len(a) and not a[ia].isdigit()) or (ib < len(b) and not b[ib].isdigit()):
            ca = _order(a[ia]) if ia < len(a) and not a[ia].isdigit() else 0
            cb = _order(b[ib]) if ib < len(b) and not b[ib].isdigit() else 0
            if ca != cb:
                return ca - cb
            ia += 1
            ib += 1
        while ia < len(a) and a[ia] == "0":
            ia += 1
        while ib < len(b) and b[ib] == "0":
            ib += 1
        while ia < len(a) and a[ia].isdigit() and ib < len(b) and b[ib].isdigit():
            if not diff:
                diff = ord(a[ia]) - ord(b[ib])
            ia += 1
            ib += 1
        if ia < len(a) and a[ia].isdigit():
            return 1
        if ib < len(b) and b[ib].isdigit():
            return -1
        if diff:
            return diff
    return 0


def _split_version(v):
    epoch, rest = v.split(":", 1) if ":" in v else ("0", v)  # later colons belong to the version
    if "-" in rest:
        upstream, _, rev = rest.rpartition("-")
    else:
        upstream, rev = rest, "0"
    return int(epoch or 0), upstream, rev


def version_cmp(a, b):
    """Compare two Debian version strings like dpkg --compare-versions: <0, 0, >0."""
    ea, ua, ra = _split_version(a)
    eb, ub, rb = _split_version(b)
    if ea != eb:
        return ea - eb
    return _cmp_part(ua, ub) or _cmp_part(ra, rb)


# ---------------------------------------------------------------- indexes

def parse_stanzas(text):
    pkg = {}
    key = None
    for line in text.splitlines():
        if not line.strip():
            if pkg:
                yield pkg
            pkg, key = {}, None
        elif line[0] in " \t":
            if key:
                pkg[key] += "\n" + line.strip()
        else:
            key, _, val = line.partition(":")
            pkg[key] = val.strip()
    if pkg:
        yield pkg


def _verify_inrelease(path):
    keyring = next((k for k in KEYRINGS if os.path.exists(k)), None)
    gpgv = shutil.which("gpgv")
    if not keyring or not gpgv:
        log("WARNING: no Debian archive keyring (install 'debian-archive-keyring') or gpgv; "
            "InRelease signature NOT checked, only HTTPS + SHA256 chain")
        return False
    r = subprocess.run([gpgv, "--keyring", keyring, path], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("InRelease signature check failed for %s:\n%s" % (path, r.stderr))
    return True


def _inrelease_sha256(text, member):
    m = re.search(r"^SHA256:\n((?: .*\n?)+)", text, re.M)
    if not m:
        raise SystemExit("InRelease has no SHA256 section")
    for line in m.group(1).splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[2] == member:
            return parts[0], int(parts[1])
    raise SystemExit("InRelease does not list " + member)


class Archive:
    """Merged view over the Packages indexes of several suites."""

    def __init__(self, cache_dir, sources=DEFAULT_SOURCES, refresh=False, arch=ARCH):
        """arch: ARCH for what goes into an image; "amd64" for host tools of the kernel build."""
        self.cache = cache_dir
        self.arch = arch
        self.packages = {}  # name -> stanza (newest version wins), stanza has '_base'
        self.provides = {}  # virtual name -> [package names]
        os.makedirs(os.path.join(cache_dir, "index"), exist_ok=True)
        os.makedirs(os.path.join(cache_dir, "debs"), exist_ok=True)
        for base, suite in sources:
            self._load(base, suite, refresh)

    def _load(self, base, suite, refresh):
        tag = re.sub(r"[^A-Za-z0-9]+", "_", base.split("//", 1)[1]) + "_" + suite
        if self.arch != ARCH:
            tag += "_" + self.arch  # its own index files beside the arm64 ones
        inrel = os.path.join(self.cache, "index", tag + ".InRelease")
        pxz = os.path.join(self.cache, "index", tag + ".Packages.xz")
        if refresh or not os.path.exists(inrel):
            log("index %s %s" % (base, suite))
            fetch("%s/dists/%s/InRelease" % (base, suite), inrel)
            if os.path.exists(pxz):
                os.unlink(pxz)
        _verify_inrelease(inrel)
        with open(inrel, encoding="utf-8") as f:
            text = f.read()
        member = "main/binary-%s/Packages.xz" % self.arch
        want, size = _inrelease_sha256(text, member)
        if not os.path.exists(pxz) or sha256_file(pxz) != want:
            fetch("%s/dists/%s/%s" % (base, suite, member), pxz)
        got = sha256_file(pxz)
        if got != want:
            raise SystemExit("SHA256 mismatch for %s %s" % (suite, member))
        with lzma.open(pxz, "rt", encoding="utf-8") as f:
            for st in parse_stanzas(f.read()):
                st["_base"] = base
                st["_suite"] = suite
                name = st["Package"]
                old = self.packages.get(name)
                if old is None or version_cmp(st["Version"], old["Version"]) > 0:
                    self.packages[name] = st
                for prov in st.get("Provides", "").split(","):
                    prov = prov.strip().split(" ")[0]
                    if prov:
                        self.provides.setdefault(prov, []).append(name)

    def get(self, name):
        if name in self.packages:
            return self.packages[name]
        for real in self.provides.get(name, []):
            return self.packages[real]
        raise KeyError("package %s not in the index" % name)

    def depends(self, name, skip=()):
        """Names of the direct Depends/Pre-Depends of a package (first alternative)."""
        st = self.get(name)
        out = []
        for field in ("Pre-Depends", "Depends"):
            for dep in st.get(field, "").split(","):
                dep = dep.strip()
                if not dep:
                    continue
                alt = dep.split("|")[0].strip()
                dname = alt.split(" ")[0].split(":")[0]
                if dname not in skip:
                    out.append(dname)
        return out

    def closure(self, names, skip=()):
        """Package names reachable via Depends, without the names in skip."""
        seen, todo = [], list(names)
        while todo:
            n = todo.pop(0)
            real = self.get(n)["Package"]
            if real in seen or real in skip:
                continue
            seen.append(real)
            todo.extend(self.depends(real, skip))
        return seen

    def download(self, name):
        """Download a package's .deb into the cache (SHA256 checked); return its path."""
        st = self.get(name)
        fname = os.path.basename(st["Filename"])
        dest = os.path.join(self.cache, "debs", fname)
        if os.path.exists(dest) and sha256_file(dest) == st["SHA256"]:
            return dest
        log("download %s %s (%.1f MB)" % (st["Package"], st["Version"], int(st["Size"]) / 1e6))
        fetch(st["_base"] + "/" + st["Filename"], dest)
        if sha256_file(dest) != st["SHA256"]:
            os.unlink(dest)
            raise SystemExit("SHA256 mismatch for " + fname)
        return dest


# ---------------------------------------------------------------- .deb unpacking

def ar_members(path):
    """Yield (name, bytes) for each member of an ar archive."""
    with open(path, "rb") as f:
        if f.read(8) != b"!<arch>\n":
            raise ValueError("not an ar archive: " + path)
        while True:
            hdr = f.read(60)
            if len(hdr) < 60:
                return
            name = hdr[0:16].decode().strip().rstrip("/")
            size = int(hdr[48:58].decode().strip())
            data = f.read(size)
            if size % 2:
                f.read(1)
            yield name, data


def _open_tar(name, data):
    if name.endswith(".zst"):
        try:
            from compression import zstd  # Python 3.14+
        except ImportError:
            r = subprocess.run(["zstd", "-dc"], input=data, capture_output=True, check=True)
            return tarfile.open(fileobj=io.BytesIO(r.stdout), mode="r:")
        return tarfile.open(fileobj=io.BytesIO(zstd.decompress(data)), mode="r:")
    return tarfile.open(fileobj=io.BytesIO(data), mode="r:*")


def _check_inside(dest, member):
    """Refuse an archive member that would be written outside dest (directly or through a link)."""
    root = os.path.realpath(dest)
    name = member.name.lstrip("/")
    parent = os.path.realpath(os.path.join(root, os.path.dirname(name)))
    if name != member.name or ".." in name.split("/") or os.path.commonpath([root, parent]) != root:
        raise ValueError("unsafe path in archive: " + member.name)
    if member.islnk() and (member.linkname.startswith("/") or ".." in member.linkname.split("/")):
        raise ValueError("unsafe hard link in archive: " + member.name)


def unpack_deb(path, dest):
    """Extract data.tar.* of a .deb into dest (no device nodes, no setuid bits, no paths outside dest)."""
    os.makedirs(dest, exist_ok=True)
    for name, data in ar_members(path):
        if name.startswith("data.tar"):
            with _open_tar(name, data) as tf:
                members = [m for m in tf.getmembers() if not (m.ischr() or m.isblk() or m.isfifo())]
                for m in members:
                    m.mode &= 0o777
                if hasattr(tarfile, "tar_filter"):
                    tf.extractall(dest, members=members, filter="tar")
                else:  # Python older than 3.11.4 / 3.10.12: check the paths ourselves
                    for m in members:
                        _check_inside(dest, m)
                        tf.extract(m, dest)
            return dest
    raise ValueError("no data.tar in " + path)


def unpacked(archive, name, root):
    """Download and unpack a package into root/<package>; reuse an earlier unpack of the same version."""
    st = archive.get(name)
    dest = os.path.join(root, st["Package"])
    stamp = os.path.join(dest, ".perch-version")
    if os.path.exists(stamp) and open(stamp).read() == st["Version"]:
        return dest
    deb = archive.download(name)
    if os.path.exists(dest):
        shutil.rmtree(dest)
    log("unpack %s" % st["Package"])
    unpack_deb(deb, dest)
    with open(stamp, "w") as f:
        f.write(st["Version"])
    return dest
