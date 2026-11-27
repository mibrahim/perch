# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Decode PNG files and write Perch's raw graphics (no Pillow, no numpy; zlib only).

Decodes non-interlaced 8-bit PNGs of colour types 2 (RGB), 6 (RGBA) and 3 (palette, with tRNS for
transparency). Resizing is an area average with a cover crop: the image is scaled until it covers
the target size, the middle part is kept, and each output pixel averages the source pixels it covers
(nearest pixel when upscaling).

Raw graphics file: 8-byte header (u32 width, u32 height, little endian), then the rows of pixels:
RGB888 for wall.rgb, RGBA8888 for lowres.rgba.
"""

import math
import operator
import struct
import zlib
from itertools import accumulate

PNG_SIG = b"\x89PNG\r\n\x1a\n"
WALL_SIZE = (1366, 768)
LOWRES_SIZE = (512, 369)


def _chunks(data):
    if data[:8] != PNG_SIG:
        raise ValueError("not a PNG file")
    pos = 8
    while pos + 8 <= len(data):
        n, typ = struct.unpack_from(">I4s", data, pos)
        body = data[pos + 8:pos + 8 + n]
        if len(body) != n or pos + 12 + n > len(data):
            raise ValueError("truncated PNG chunk %r" % typ)
        crc = struct.unpack_from(">I", data, pos + 8 + n)[0]
        if zlib.crc32(typ + body) & 0xFFFFFFFF != crc:
            raise ValueError("bad CRC in PNG chunk %r" % typ)
        yield typ, body
        pos += 12 + n
        if typ == b"IEND":
            return
    raise ValueError("PNG without IEND")


def _up(line, prev):
    """Filter type 2, a whole row at once: per-byte addition mod 256 on big integers, so that no
    carry crosses from one byte into the next."""
    n = len(line)
    hi = int.from_bytes(b"\x80" * n, "big")
    lo = hi ^ int.from_bytes(b"\xff" * n, "big")
    a = int.from_bytes(line, "big")
    b = int.from_bytes(prev, "big")
    return (((a & lo) + (b & lo)) ^ ((a ^ b) & hi)).to_bytes(n, "big")


def _sub(line, bpp):
    out = bytearray(len(line))
    for c in range(bpp):
        out[c::bpp] = bytes(accumulate(line[c::bpp], lambda x, y: (x + y) & 255))
    return bytes(out)


def _average(line, prev, bpp):
    out = bytearray(len(line))
    for i in range(len(line)):
        left = out[i - bpp] if i >= bpp else 0
        out[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
    return bytes(out)


def _paeth(line, prev, bpp):
    n = len(line)
    out = bytearray(n)
    for i in range(n):
        if i >= bpp:
            a = out[i - bpp]
            c = prev[i - bpp]
        else:
            a = c = 0
        b = prev[i]
        pa = abs(b - c)
        pb = abs(a - c)
        pc = abs(a + b - c - c)
        if pa <= pb and pa <= pc:
            pred = a
        elif pb <= pc:
            pred = b
        else:
            pred = c
        out[i] = (line[i] + pred) & 255
    return bytes(out)


def decode(path):
    """Return (width, height, channels, pixels) with channels 3 (RGB) or 4 (RGBA) and pixels as
    bytes of rows (top row first). Palette images are expanded."""
    with open(path, "rb") as f:
        data = f.read()
    ihdr = plte = trns = None
    idat = []
    for typ, body in _chunks(data):
        if typ == b"IHDR":
            ihdr = body
        elif typ == b"PLTE":
            plte = body
        elif typ == b"tRNS":
            trns = body
        elif typ == b"IDAT":
            idat.append(body)
    if ihdr is None or not idat:
        raise ValueError("%s: PNG without IHDR or IDAT" % path)
    w, h, depth, ctype, comp, filt, interlace = struct.unpack(">IIBBBBB", ihdr)
    if depth != 8:
        raise ValueError("%s: only 8-bit PNG is supported (depth %d)" % (path, depth))
    if interlace != 0 or comp != 0 or filt != 0:
        raise ValueError("%s: interlaced or unusual PNG is not supported" % path)
    spp = {2: 3, 6: 4, 3: 1}.get(ctype)
    if spp is None:
        raise ValueError("%s: colour type %d is not supported (use RGB, RGBA or palette)" % (path, ctype))
    if ctype == 3 and plte is None:
        raise ValueError("%s: palette PNG without PLTE" % path)
    raw = zlib.decompress(b"".join(idat))
    stride = w * spp
    if len(raw) != h * (stride + 1):
        raise ValueError("%s: pixel data has the wrong size" % path)

    rows = []
    prev = bytes(stride)
    for y in range(h):
        base = y * (stride + 1)
        ft = raw[base]
        line = raw[base + 1:base + 1 + stride]
        if ft == 0:
            cur = line
        elif ft == 1:
            cur = _sub(line, spp)
        elif ft == 2:
            cur = _up(line, prev)
        elif ft == 3:
            cur = _average(line, prev, spp)
        elif ft == 4:
            cur = _paeth(line, prev, spp)
        else:
            raise ValueError("%s: bad filter type %d" % (path, ft))
        rows.append(cur)
        prev = cur
    pix = b"".join(rows)

    if ctype == 3:
        pal = plte[:len(plte) // 3 * 3]
        alpha = trns or b""
        nch = 4 if trns else 3
        out = bytearray(w * h * nch)
        for c in range(3):
            table = bytes(pal[i * 3 + c] if i * 3 + c < len(pal) else 0 for i in range(256))
            out[c::nch] = pix.translate(table)
        if trns:
            table = bytes(alpha[i] if i < len(alpha) else 255 for i in range(256))
            out[3::4] = pix.translate(table)
        return w, h, nch, bytes(out)
    return w, h, spp, pix


def _bounds(start, span, n, limit):
    """Pixel boundaries of n output cells over [start, start + span) of a source with limit pixels;
    every cell covers at least one source pixel."""
    b = []
    for j in range(n + 1):
        v = min(max(int(math.floor(start + span * j / n)), 0), limit)
        if b and v <= b[-1] and j < n:
            v = min(b[-1] + 1, limit)
        b.append(v)
    b[n] = max(b[n], b[n - 1] + 1) if n else b[n]
    return b


def resize_cover(w, h, ch, pix, W, H):
    """Cover-crop and area-average pix (w x h, ch channels) to W x H. Returns the pixel bytes."""
    scale = max(W / w, H / h)
    span_x, span_y = W / scale, H / scale
    x0, y0 = (w - span_x) / 2, (h - span_y) / 2
    xb = _bounds(x0, span_x, W, w)
    yb = _bounds(y0, span_y, H, h)
    x_lo, x_hi = xb[0], xb[W]
    nx = [xb[j + 1] - xb[j] for j in range(W)]
    rel = [xb[j] - x_lo for j in range(W + 1)]
    stride = w * ch
    out = bytearray(W * H * ch)
    for oy in range(H):
        ya, yb2 = yb[oy], yb[oy + 1]
        acc = None
        for sy in range(ya, yb2):
            seg = pix[sy * stride + x_lo * ch:sy * stride + x_hi * ch]
            acc = list(seg) if acc is None else list(map(operator.add, acc, seg))
        ny = yb2 - ya
        row = bytearray((x_hi - x_lo) * 0)
        vals_by_c = []
        for c in range(ch):
            pref = list(accumulate(acc[c::ch], initial=0))
            dens = [ny * n for n in nx]
            vals_by_c.append(bytes([(pref[rel[j + 1]] - pref[rel[j]] + (d >> 1)) // d
                                    for j, d in enumerate(dens)]))
        o = oy * W * ch
        for c in range(ch):
            out[o + c:o + W * ch:ch] = vals_by_c[c]
    return bytes(out)


def write_raw(path, W, H, ch, pix):
    if len(pix) != W * H * ch:
        raise ValueError("pixel data is %d bytes, expected %d" % (len(pix), W * H * ch))
    with open(path, "wb") as f:
        f.write(struct.pack("<II", W, H))
        f.write(pix)


def read_raw(path):
    """(width, height, pixel bytes) of a raw graphics file; the channel count is the size's ratio."""
    with open(path, "rb") as f:
        W, H = struct.unpack("<II", f.read(8))
        pix = f.read()
    if W == 0 or H == 0 or len(pix) % (W * H):
        raise ValueError("%s: not a raw graphics file of %dx%d" % (path, W, H))
    return W, H, pix


def make_wall(png, out, size=WALL_SIZE):
    """graphics/wall.rgb: RGB888 at size (default 1366x768)."""
    w, h, ch, pix = decode(png)
    rgb = pix if ch == 3 else _drop_alpha(pix)
    W, H = size
    write_raw(out, W, H, 3, resize_cover(w, h, 3, rgb, W, H))


def make_lowres(png, out, size=LOWRES_SIZE):
    """graphics/lowres.rgba: RGBA8888 at size (default 512x369); opaque when the PNG has no alpha."""
    w, h, ch, pix = decode(png)
    if ch == 3:
        pix = _add_alpha(pix)
        ch = 4
    W, H = size
    write_raw(out, W, H, 4, resize_cover(w, h, 4, pix, W, H))


def _drop_alpha(pix):
    out = bytearray(len(pix) // 4 * 3)
    for c in range(3):
        out[c::3] = pix[c::4]
    return bytes(out)


def _add_alpha(pix):
    out = bytearray(len(pix) // 3 * 4)
    for c in range(3):
        out[c::4] = pix[c::3]
    out[3::4] = b"\xff" * (len(pix) // 3)
    return bytes(out)
