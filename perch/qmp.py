# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""QEMU Machine Protocol client for the test harness: screendumps and keyboard input.

Standard library only. The client talks JSON over a unix socket that QEMU opens with -qmp.
Asynchronous event messages are skipped by execute() and kept in QMP.events."""

import json
import os
import socket
import struct
import time
import zlib

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# Characters typed by type_text(): unshifted and shifted qcodes (US keyboard layout).
_BASE_KEYS = {
    " ": "spc",
    "\n": "ret",
    "\t": "tab",
    "-": "minus",
    "=": "equal",
    ".": "dot",
    "/": "slash",
    ",": "comma",
    ";": "semicolon",
    "'": "apostrophe",
    "[": "bracket_left",
    "]": "bracket_right",
    "\\": "backslash",
    "`": "grave_accent",
}
_SHIFTED_KEYS = {
    "_": "minus",
    "+": "equal",
    ">": "dot",
    "?": "slash",
    "<": "comma",
    ":": "semicolon",
    '"': "apostrophe",
    "{": "bracket_left",
    "}": "bracket_right",
    "|": "backslash",
    "~": "grave_accent",
    "!": "1",
    "@": "2",
    "#": "3",
    "$": "4",
    "%": "5",
    "^": "6",
    "&": "7",
    "*": "8",
    "(": "9",
    ")": "0",
}


class QMPError(Exception):
    """A QMP error reply, or a connection problem."""


def qemu_args(sock_path):
    """QEMU arguments that open a QMP server on a unix socket, without waiting for a client."""
    # A comma in the path must be doubled inside QEMU's option syntax.
    path = os.fspath(sock_path).replace(",", ",,")
    return ["-qmp", f"unix:{path},server=on,wait=off"]


def keys_for_char(ch):
    """The qcode list that types one character on a US keyboard."""
    if len(ch) != 1:
        raise ValueError(f"expected one character, got {ch!r}")
    if "a" <= ch <= "z" or "0" <= ch <= "9":
        return [ch]
    if "A" <= ch <= "Z":
        return ["shift", ch.lower()]
    if ch in _BASE_KEYS:
        return [_BASE_KEYS[ch]]
    if ch in _SHIFTED_KEYS:
        return ["shift", _SHIFTED_KEYS[ch]]
    raise ValueError(f"cannot type {ch!r} with the virtual keyboard")


class QMP:
    """A connection to one QEMU QMP unix socket. Usable as a context manager."""

    def __init__(self, sock_path, timeout=30):
        self.sock_path = os.fspath(sock_path)
        self.timeout = timeout
        self.events = []
        self._sock = None
        self._file = None
        self._png_ok = None  # None until the first screendump shows whether QEMU does png
        self._connect(timeout)
        try:
            greeting = self._read_message()
            if "QMP" not in greeting:
                raise QMPError(f"unexpected QMP greeting: {greeting!r}")
            self.execute("qmp_capabilities")
        except BaseException:
            self.close()
            raise

    def _connect(self, timeout):
        deadline = time.monotonic() + timeout
        while True:
            if os.path.exists(self.sock_path):
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    sock.connect(self.sock_path)
                except OSError:
                    # The socket file exists but QEMU is not accepting yet.
                    sock.close()
                else:
                    sock.settimeout(self.timeout)
                    self._sock = sock
                    self._file = sock.makefile("rb")
                    return
            if time.monotonic() >= deadline:
                raise QMPError(f"no QMP socket at {self.sock_path} after {timeout}s")
            time.sleep(0.05)

    def _read_message(self):
        try:
            line = self._file.readline()
        except socket.timeout as e:
            raise QMPError(f"timed out waiting for QMP reply after {self.timeout}s") from e
        if not line:
            raise QMPError("QMP connection closed")
        return json.loads(line)

    def execute(self, command, arguments=None):
        """Run one QMP command and return its "return" value.

        Raises QMPError with QEMU's error description on an error reply."""
        if self._sock is None:
            raise QMPError("QMP connection is closed")
        msg = {"execute": command}
        if arguments is not None:
            msg["arguments"] = arguments
        self._sock.sendall(json.dumps(msg).encode() + b"\n")
        while True:
            reply = self._read_message()
            if "event" in reply:
                self.events.append(reply)
                continue
            if "error" in reply:
                err = reply["error"]
                raise QMPError(f"{command}: {err.get('class', 'Error')}: {err.get('desc', '')}")
            if "return" in reply:
                return reply["return"]
            raise QMPError(f"unexpected QMP message: {reply!r}")

    def screendump(self, png_path):
        """Write a PNG of the primary display to png_path."""
        png_path = os.path.abspath(png_path)
        if self._png_ok is not False:
            try:
                self.execute("screendump", {"filename": png_path, "format": "png"})
                self._png_ok = True
                return
            except QMPError as e:
                text = str(e).lower()
                if self._png_ok or not ("format" in text or "png" in text):
                    raise
                self._png_ok = False
        # This QEMU does not know the png format: take a PPM and convert it here.
        ppm_path = png_path + ".ppm"
        try:
            self.execute("screendump", {"filename": ppm_path})
            ppm_to_png(ppm_path, png_path)
        finally:
            if os.path.exists(ppm_path):
                os.unlink(ppm_path)

    def send_key(self, *qcodes, hold_ms=None):
        """Press the keys together: send_key("ctrl", "alt", "delete") or send_key("ret")."""
        if not qcodes:
            raise ValueError("send_key needs at least one qcode")
        args = {"keys": [{"type": "qcode", "data": q} for q in qcodes]}
        if hold_ms is not None:
            args["hold-time"] = int(hold_ms)
        self.execute("send-key", args)

    def type_text(self, text, delay=0.02):
        """Type ASCII text on the virtual keyboard, one key combination per character."""
        keysets = [keys_for_char(ch) for ch in text]  # validate everything before typing
        for i, keys in enumerate(keysets):
            self.send_key(*keys)
            if delay and i + 1 < len(keysets):
                time.sleep(delay)

    def close(self):
        for f in (self._file, self._sock):
            if f is not None:
                try:
                    f.close()
                except OSError:
                    pass
        self._file = None
        self._sock = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def ppm_to_png(ppm_path, png_path):
    """Convert a binary PPM (P6, maxval 255) to an 8-bit RGB PNG."""
    with open(ppm_path, "rb") as f:
        data = f.read()
    fields = []
    pos = 0
    while len(fields) < 4:
        while pos < len(data) and data[pos:pos + 1].isspace():
            pos += 1
        if pos < len(data) and data[pos:pos + 1] == b"#":
            while pos < len(data) and data[pos:pos + 1] not in (b"\n", b"\r"):
                pos += 1
            continue
        start = pos
        while pos < len(data) and not data[pos:pos + 1].isspace():
            pos += 1
        if start == pos:
            raise ValueError(f"{ppm_path}: truncated PPM header")
        fields.append(data[start:pos])
    pos += 1  # exactly one whitespace byte separates the header from the raster
    magic, w, h, maxval = fields[0], int(fields[1]), int(fields[2]), int(fields[3])
    if magic != b"P6" or maxval != 255:
        raise ValueError(f"{ppm_path}: only binary P6 with maxval 255 is supported")
    stride = w * 3
    raster = data[pos:pos + stride * h]
    if w <= 0 or h <= 0 or len(raster) != stride * h:
        raise ValueError(f"{ppm_path}: raster is {len(raster)} bytes, expected {stride * h}")

    raw = b"".join(b"\x00" + raster[y * stride:(y + 1) * stride] for y in range(h))

    def chunk(tag, body):
        crc = zlib.crc32(tag + body) & 0xFFFFFFFF
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", crc)

    png = (
        PNG_SIGNATURE
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
    with open(png_path, "wb") as f:
        f.write(png)


def png_size(path):
    """(width, height) from the IHDR chunk of a PNG file."""
    with open(path, "rb") as f:
        head = f.read(24)
    if len(head) < 24 or head[:8] != PNG_SIGNATURE or head[12:16] != b"IHDR":
        raise ValueError(f"{path} is not a PNG file")
    return struct.unpack(">II", head[16:24])
