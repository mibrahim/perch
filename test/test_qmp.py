# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""Tests for perch/qmp.py: PPM to PNG, key mapping, a fake QMP server, and a real QEMU run."""

import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from perch import qmp  # noqa: E402

QEMU = "qemu-system-aarch64"


def make_ppm(w, h, pixel):
    header = b"P6\n# a comment\n%d %d\n255\n" % (w, h)
    return header + bytes(pixel) * (w * h)


def decode_png(path):
    """Return (width, height, rows of RGB bytes) for an 8-bit RGB non-interlaced PNG."""
    with open(path, "rb") as f:
        data = f.read()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "bad PNG signature"
    pos = 8
    idat = b""
    width = height = None
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        crc = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0]
        assert crc == zlib.crc32(tag + body) & 0xFFFFFFFF, f"bad CRC in {tag!r}"
        if tag == b"IHDR":
            width, height, depth, ctype, _, _, _ = struct.unpack(">IIBBBBB", body)
            assert (depth, ctype) == (8, 2), "expected 8-bit RGB"
        elif tag == b"IDAT":
            idat += body
        pos += 12 + length
    raw = zlib.decompress(idat)
    stride = width * 3
    rows = []
    for y in range(height):
        line = raw[y * (stride + 1):(y + 1) * (stride + 1)]
        assert line[0] == 0, "expected filter type 0"
        rows.append(line[1:])
    return width, height, rows


class PpmToPngTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="pqt", dir="/tmp")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_round_trip_pixels_and_size(self):
        w, h = 5, 3
        pixel = (10, 200, 30)
        src = os.path.join(self.dir, "a.ppm")
        dst = os.path.join(self.dir, "a.png")
        with open(src, "wb") as f:
            f.write(make_ppm(w, h, pixel))
        qmp.ppm_to_png(src, dst)
        self.assertEqual(qmp.png_size(dst), (w, h))
        width, height, rows = decode_png(dst)
        self.assertEqual((width, height), (w, h))
        for row in rows:
            self.assertEqual(row, bytes(pixel) * w)

    def test_varying_pixels_keep_order(self):
        src = os.path.join(self.dir, "b.ppm")
        dst = os.path.join(self.dir, "b.png")
        raster = bytes(range(2 * 2 * 3))
        with open(src, "wb") as f:
            f.write(b"P6 2 2 255\n" + raster)
        qmp.ppm_to_png(src, dst)
        _, _, rows = decode_png(dst)
        self.assertEqual(b"".join(rows), raster)

    def test_bad_ppm_rejected(self):
        src = os.path.join(self.dir, "bad.ppm")
        with open(src, "wb") as f:
            f.write(b"P6 4 4 255\n" + b"\x00" * 10)  # short raster
        with self.assertRaises(ValueError):
            qmp.ppm_to_png(src, os.path.join(self.dir, "bad.png"))

    def test_png_size_rejects_non_png(self):
        path = os.path.join(self.dir, "x.png")
        with open(path, "wb") as f:
            f.write(b"P6 1 1 255\n\x00\x00\x00")
        with self.assertRaises(ValueError):
            qmp.png_size(path)


class KeyMappingTest(unittest.TestCase):
    def test_letters_and_digits(self):
        self.assertEqual(qmp.keys_for_char("a"), ["a"])
        self.assertEqual(qmp.keys_for_char("z"), ["z"])
        self.assertEqual(qmp.keys_for_char("0"), ["0"])
        self.assertEqual(qmp.keys_for_char("7"), ["7"])

    def test_uppercase_is_shifted(self):
        self.assertEqual(qmp.keys_for_char("A"), ["shift", "a"])
        self.assertEqual(qmp.keys_for_char("Z"), ["shift", "z"])

    def test_whitespace(self):
        self.assertEqual(qmp.keys_for_char(" "), ["spc"])
        self.assertEqual(qmp.keys_for_char("\n"), ["ret"])
        self.assertEqual(qmp.keys_for_char("\t"), ["tab"])

    def test_punctuation(self):
        cases = {
            "-": ["minus"], "=": ["equal"], ".": ["dot"], "/": ["slash"],
            ",": ["comma"], ";": ["semicolon"], "'": ["apostrophe"],
            "[": ["bracket_left"], "]": ["bracket_right"],
        }
        for ch, keys in cases.items():
            with self.subTest(ch=ch):
                self.assertEqual(qmp.keys_for_char(ch), keys)

    def test_shifted_punctuation(self):
        cases = {
            "_": ["shift", "minus"], ":": ["shift", "semicolon"],
            "?": ["shift", "slash"], ">": ["shift", "dot"],
            "!": ["shift", "1"], "(": ["shift", "9"],
        }
        for ch, keys in cases.items():
            with self.subTest(ch=ch):
                self.assertEqual(qmp.keys_for_char(ch), keys)

    def test_unsupported_characters(self):
        for ch in ("é", "€", "\x01"):
            with self.subTest(ch=ch):
                with self.assertRaises(ValueError):
                    qmp.keys_for_char(ch)
        with self.assertRaises(ValueError):
            qmp.keys_for_char("ab")

    def test_qemu_args_escape_commas(self):
        self.assertEqual(qmp.qemu_args("/tmp/pq1/s"), ["-qmp", "unix:/tmp/pq1/s,server=on,wait=off"])
        self.assertEqual(
            qmp.qemu_args("/tmp/a,b"), ["-qmp", "unix:/tmp/a,,b,server=on,wait=off"])


class FakeQMPServer:
    """Speaks just enough QMP for the client: greeting, capabilities, and scripted replies."""

    def __init__(self, sock_path, replies):
        self.sock_path = sock_path
        self.replies = replies  # list of (line_bytes) sent after each command
        self.commands = []
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        self.ready.wait(5)

    def _run(self):
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.sock_path)
        srv.listen(1)
        self.ready.set()
        conn, _ = srv.accept()
        f = conn.makefile("rwb")
        f.write(b'{"QMP": {"version": {}, "capabilities": []}}\n')
        f.flush()
        for reply in self.replies:
            line = f.readline()
            if not line:
                break
            self.commands.append(json.loads(line))
            f.write(reply + b"\n")
            f.flush()
        f.close()
        conn.close()
        srv.close()


class FakeServerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="pq", dir="/tmp")
        self.sock = os.path.join(self.dir, "q")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_capabilities_events_and_errors(self):
        server = FakeQMPServer(self.sock, [
            b'{"return": {}}',                                   # qmp_capabilities
            b'{"event": "RESET", "timestamp": {"seconds": 1}}\n{"return": {"x": 1}}',
            b'{"error": {"class": "GenericError", "desc": "boom"}}',
        ])
        server.start()
        with qmp.QMP(self.sock, timeout=5) as q:
            # The event arrives before the return value; execute() skips it and keeps it.
            self.assertEqual(q.execute("query-status"), {"x": 1})
            self.assertEqual([e["event"] for e in q.events], ["RESET"])
            with self.assertRaises(qmp.QMPError) as cm:
                q.execute("bad-command")
            self.assertIn("boom", str(cm.exception))
        self.assertEqual(server.commands[0]["execute"], "qmp_capabilities")

    def test_waits_for_socket(self):
        def late_server():
            import time
            time.sleep(0.3)
            FakeQMPServer(self.sock, [b'{"return": {}}']).start()

        threading.Thread(target=late_server, daemon=True).start()
        with qmp.QMP(self.sock, timeout=10) as q:
            self.assertIsNotNone(q)

    def test_missing_socket_times_out(self):
        with self.assertRaises(qmp.QMPError):
            qmp.QMP(os.path.join(self.dir, "none"), timeout=0.2)


@unittest.skipUnless(shutil.which(QEMU), f"{QEMU} is not installed")
class QemuIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="pq", dir="/tmp")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_screendump_key_and_quit(self):
        sock = os.path.join(self.dir, "q")
        cmd = [QEMU, "-M", "virt", "-cpu", "cortex-a53", "-m", "256", "-display", "none",
               "-serial", "null", "-monitor", "none", "-S", "-device", "virtio-gpu-pci",
               *qmp.qemu_args(sock)]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            with qmp.QMP(sock, timeout=30) as q:
                png = os.path.join(self.dir, "screen.png")
                q.screendump(png)
                self.assertTrue(os.path.exists(png))
                with open(png, "rb") as f:
                    self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
                w, h = qmp.png_size(png)
                self.assertGreater(w, 0)
                self.assertGreater(h, 0)
                q.send_key("ret")
                q.type_text("a")
                try:
                    q.execute("quit")
                except qmp.QMPError:
                    pass  # QEMU may close the socket before replying
            proc.wait(timeout=15)
        finally:
            if proc.poll() is None:
                proc.kill()  # our own handle only
                proc.wait(timeout=15)
            proc.stdout.close()
            proc.stderr.close()
        self.assertIsNotNone(proc.returncode, "QEMU did not exit after quit")


if __name__ == "__main__":
    unittest.main()
