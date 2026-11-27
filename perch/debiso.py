# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""The installer ISO that goes on the standard image: Debian 13.8.0 "trixie" arm64 netinst, pinned by
name, size and SHA-256.

get() returns a path to the verified ISO in cache/iso/. It uses that file when its hash matches; else
it copies a local file (given, or ~/Downloads/<file>) after checking the hash, never writing to the
source; else it downloads from cdimage.debian.org (release, then archive), checks the SHA256SUMS of
that directory lists the pinned hash, and renames a verified .part file into place."""

import hashlib
import os
import shutil
import urllib.error
import urllib.request

VERSION = "13.8.0"
CODENAME = "trixie"
FILE = "debian-13.8.0-arm64-netinst.iso"
SIZE = 737456128
SHA256 = "f4e05f67b5c74e3ff7b24c2a8f889960f9eb31fe0c1ac8513d27d5656958b6b3"
DIRS = (
    "https://cdimage.debian.org/cdimage/release/13.8.0/arm64/iso-cd/",
    "https://cdimage.debian.org/cdimage/archive/13.8.0/arm64/iso-cd/",
)


class IsoError(RuntimeError):
    pass


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _listed_hash(sums_path):
    """The SHA-256 that a SHA256SUMS file gives for FILE, or None."""
    with open(sums_path, "r", errors="replace") as f:
        for line in f:
            parts = line.split()
            if len(parts) == 2 and parts[1].lstrip("*") == FILE:
                return parts[0].lower()
    return None


def _default_fetch(url, dest):
    """Stream url to dest; raises OSError (urllib.error.URLError and HTTPError included)."""
    with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)


def get(cache_dir, local=None, fetch=None, downloads=None, log=print):
    """Path to the verified installer ISO inside cache_dir/iso/.

    local: a file to copy instead of downloading (must have the pinned hash, else IsoError).
    fetch(url, dest): downloads url to the file dest (default: urllib). Tests pass a fake.
    downloads: the directory searched for FILE when local is None (default ~/Downloads)."""
    fetch = fetch or _default_fetch
    cache = os.path.join(cache_dir, "iso")
    os.makedirs(cache, exist_ok=True)
    target = os.path.join(cache, FILE)
    if os.path.isfile(target) and _matches_file(target):
        return target
    part = target + ".part"

    if local is not None:
        if not os.path.isfile(local):
            raise IsoError("%s does not exist" % local)
        if not _matches_file(local):
            raise IsoError("%s is not the pinned %s (SHA-256 %s expected)" % (local, FILE, SHA256))
        return _copy_verified(local, target, part, log)
    dl = os.path.join(downloads or os.path.expanduser("~/Downloads"), FILE)
    if os.path.isfile(dl):
        if _matches_file(dl):
            return _copy_verified(dl, target, part, log)
        log("%s is not the pinned ISO; downloading instead" % dl)

    errors = []
    for base in DIRS:
        sums = os.path.join(cache, "SHA256SUMS.part")
        try:
            fetch(base + "SHA256SUMS", sums)
            listed = _listed_hash(sums)
            if listed != SHA256:
                raise IsoError("SHA256SUMS of %s lists %s, not the pinned hash" % (base, listed))
            log("downloading %s" % (base + FILE))
            fetch(base + FILE, part)
            if os.path.getsize(part) != SIZE or sha256_file(part) != SHA256:
                raise IsoError("download of %s does not match the pinned size or SHA-256" % FILE)
            os.replace(part, target)
            return target
        except (OSError, IsoError) as e:
            errors.append("%s: %s" % (base, e))
            if os.path.exists(part):
                os.unlink(part)
        finally:
            if os.path.exists(sums):
                os.unlink(sums)
    raise IsoError("cannot get %s:\n  %s" % (FILE, "\n  ".join(errors)))


def _matches_file(path):
    return os.path.getsize(path) == SIZE and sha256_file(path) == SHA256


def _copy_verified(src, target, part, log):
    log("copying %s" % src)
    shutil.copyfile(src, part)
    if not _matches_file(part):
        os.unlink(part)
        raise IsoError("copy of %s does not match the pinned hash" % src)
    os.replace(part, target)
    return target
