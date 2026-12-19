# Copyright 2026 The Perch Authors
# SPDX-License-Identifier: Apache-2.0
"""The questions of 'perch build' on a terminal (which installers go on the stick), with scripted answers and with
a pseudo-terminal; and that scripts (no terminal) and every flag that names the installers get no questions.

Run from the project root:  python3 -m unittest discover -s test -p test_cli_questions.py
"""

import json
import os
import pty
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from perch import cli, debiso  # noqa: E402

# the build is replaced by a function that prints what it was given
CHILD = r'''
import json, sys
sys.path.insert(0, %r)
from perch import build, cli
def fake(**kw):
    print("BUILD " + json.dumps({k: kw[k] for k in ("iso", "no_iso", "additional_isos", "lite")}), flush=True)
build.build = fake
cli.main(sys.argv[1:])
''' % ROOT


def fake_iso(path, mib=1):
    with open(path, "wb") as f:
        f.write(b"\0" * 32769 + b"CD001")
        f.truncate(mib << 20)
    return path


class Scripted:
    """ask() that answers from a list and records the prompts; say() that records the text."""
    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []
        self.text = []

    def ask(self, prompt):
        self.prompts.append(prompt)
        if not self.answers:
            raise AssertionError("asked more than expected: %r" % prompt)
        return self.answers.pop(0)

    def say(self, s):
        self.text.append(s)


class AskInstallersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.dl = os.path.join(self.tmp, "Downloads")
        os.mkdir(self.dl)

    def run_ask(self, answers):
        s = Scripted(answers)
        got = cli.ask_installers(ask=s.ask, say=s.say, downloads=self.dl)
        self.assertEqual(s.answers, [], "unused answers")
        return got, "\n".join(s.text)

    def test_enter_is_the_debian_installer_as_before(self):
        got, text = self.run_ask([""])
        self.assertEqual(got, {"iso": None, "no_iso": False, "additional_iso": []})
        self.assertIn("1) Debian %s netinst (704 MiB)  [default]" % debiso.VERSION, text)
        self.assertIn("about 898 MiB", text)  # the estimate of the resulting image

    def test_ubuntu_offers_the_one_in_downloads_and_enter_takes_it(self):
        ub = fake_iso(os.path.join(self.dl, "ubuntu-26.04.1-desktop-arm64.iso"), 5)
        got, text = self.run_ask(["2", ""])
        self.assertEqual(got, {"iso": ub, "no_iso": False, "additional_iso": []})
        self.assertIn("about 199 MiB", text)

    def test_ubuntu_without_a_download_asks_for_the_path_and_asks_again_on_a_bad_one(self):
        ub = fake_iso(os.path.join(self.tmp, "u.iso"), 2)
        notiso = os.path.join(self.tmp, "x.iso")
        with open(notiso, "wb") as f:
            f.write(b"hello")
        got, text = self.run_ask(["2", "", os.path.join(self.tmp, "missing.iso"), notiso, ub])
        self.assertEqual(got["iso"], ub)
        self.assertIn("an ISO is needed", text)
        self.assertIn("no such file", text)
        self.assertIn("not an ISO 9660 image", text)

    def test_both_keeps_debian_and_adds_ubuntu(self):
        ub = fake_iso(os.path.join(self.dl, "ubuntu-26.04.1-desktop-arm64.iso"), 5)
        got, text = self.run_ask(["3", ub])
        self.assertEqual(got, {"iso": None, "no_iso": False, "additional_iso": [ub]})
        self.assertIn("2 installer(s)", text)

    def test_own_isos_with_debian_are_added_after_it_in_order(self):
        a, b = (fake_iso(os.path.join(self.tmp, n), 1) for n in ("a.iso", "b.iso"))
        got, _ = self.run_ask(["4", "y", a, b, ""])
        self.assertEqual(got, {"iso": None, "no_iso": False, "additional_iso": [a, b]})

    def test_one_own_iso_without_debian_replaces_it(self):
        a = fake_iso(os.path.join(self.tmp, "a.iso"), 1)
        got, _ = self.run_ask(["4", "n", "'%s'" % a])  # quotes (a pasted path) are fine
        self.assertEqual(got, {"iso": a, "no_iso": False, "additional_iso": []})

    def test_none_says_how_to_use_a_separate_stick(self):
        got, text = self.run_ask(["5"])
        self.assertEqual(got, {"iso": None, "no_iso": True, "additional_iso": []})
        self.assertIn("separate USB stick", text)
        self.assertIn("plug that stick in next to Perch's", text)
        self.assertIn("appears in Perch's menu", text)

    def test_a_number_that_is_not_listed_is_asked_again(self):
        got, text = self.run_ask(["9", "x", "1"])
        self.assertEqual(got["iso"], None)
        self.assertEqual(text.count("not a listed number"), 2)


class TerminalTest(unittest.TestCase):
    """'perch build' run in a child: with a pseudo-terminal it asks; without one, or with a flag, it does not."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(self.home, "Downloads"))
        self.env = {"PATH": os.environ["PATH"], "HOME": self.home}

    def tty(self, args, answers, timeout=60):
        master, slave = pty.openpty()
        p = subprocess.Popen([sys.executable, "-I", "-c", CHILD] + args, stdin=slave, stdout=slave, stderr=slave,
                             env=self.env, close_fds=True)
        os.close(slave)
        out, sent, end = b"", 0, time.time() + timeout
        while time.time() < end:
            r, _, _ = select.select([master], [], [], 0.2)
            if r:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
                # answer each prompt as it comes: one answer per "number [1]: "-like colon-space
                while sent < len(answers) and out.count(b": ") > sent:
                    os.write(master, (answers[sent] + "\n").encode())
                    sent += 1
            elif p.poll() is not None:
                break
        p.wait(timeout=30)
        os.close(master)
        return out.decode(errors="replace").replace("\r", ""), p.returncode

    def piped(self, args):
        r = subprocess.run([sys.executable, "-I", "-c", CHILD] + args, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, env=self.env, timeout=60)
        return r.stdout + r.stderr, r.returncode

    @staticmethod
    def built(out):
        lines = [x for x in out.splitlines() if x.startswith("BUILD ")]
        return json.loads(lines[-1][6:]) if lines else None

    def test_on_a_terminal_the_question_is_asked_and_enter_builds_the_default(self):
        out, rc = self.tty(["build"], [""])
        self.assertEqual(rc, 0, out)
        self.assertIn("Which installers go on the USB stick?", out)
        self.assertEqual(self.built(out), {"iso": None, "no_iso": False, "additional_isos": [], "lite": False})

    def test_on_a_terminal_none_builds_without_an_iso(self):
        out, rc = self.tty(["build"], ["5"])
        self.assertEqual(rc, 0, out)
        self.assertTrue(self.built(out)["no_iso"], out)
        self.assertIn("appears in Perch's menu", out)

    def test_on_a_terminal_an_ubuntu_iso_is_asked_for_and_checked(self):
        ub = fake_iso(os.path.join(self.tmp, "ubuntu-26.04.1-desktop-arm64.iso"), 2)
        out, rc = self.tty(["build"], ["3", "/nonexistent.iso", ub])
        self.assertEqual(rc, 0, out)
        self.assertIn("no such file", out)
        self.assertEqual(self.built(out)["additional_isos"], [ub])

    def test_without_a_terminal_there_are_no_questions(self):
        out, rc = self.piped(["build"])
        self.assertEqual(rc, 0, out)
        self.assertNotIn("Which installers", out)
        self.assertEqual(self.built(out), {"iso": None, "no_iso": False, "additional_isos": [], "lite": False})

    def test_flags_that_name_the_installers_mean_no_questions_even_on_a_terminal(self):
        a = fake_iso(os.path.join(self.tmp, "a.iso"), 1)
        for args, key, value in ((["--no-iso"], "no_iso", True), (["--lite"], "lite", True),
                                 (["--iso", a], "iso", a), (["--additional-iso", a], "additional_isos", [a])):
            with self.subTest(args=args):
                out, rc = self.tty(["build"] + args, [])
                self.assertEqual(rc, 0, out)
                self.assertNotIn("Which installers", out)
                self.assertEqual(self.built(out)[key], value)


if __name__ == "__main__":
    unittest.main()
