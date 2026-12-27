"""What the tests share: a throwaway project folder, and a way to run codemap in it."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import types
import unittest

from codemap.live.launch import Launcher
from codemap.live.pages import Pages

HOME = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def needs(*tools, windows=False):
    missing = [t for t in tools if not shutil.which(t)]
    return unittest.skipIf(
        missing or os.name == "nt" and not windows, "needs " + ", ".join(missing or ["Linux or macOS"])
    )


class ProjectTest(unittest.TestCase):
    FILES = {}

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.cache = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(shutil.rmtree, self.cache, True)
        for name, text in self.FILES.items():
            self.write(name, text)

    def write(self, name, text):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(textwrap.dedent(text).lstrip())

    def everything(self):
        """Every file in the project and what's in it, to prove that nothing was changed."""
        out = {}
        for d, _, names in os.walk(self.dir):
            for n in names:
                with open(os.path.join(d, n), "rb") as fh:
                    out[os.path.relpath(os.path.join(d, n), self.dir)] = fh.read()
        return out

    def codemap(self, *args):
        env = dict(
            os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=HOME, XDG_CACHE_HOME=self.cache, LOCALAPPDATA=self.cache
        )
        command = [sys.executable, "-m", "codemap", "--debug", "--width", "140", *args]
        r = subprocess.run(command, cwd=self.dir, capture_output=True, timeout=600, env=env)
        out = r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")
        self.assertNotIn("Traceback", out, out)
        return out

    def links(self, *command, said):
        """{(caller, called): how many times} for one run. Counts every call, also the ones too fast to describe."""
        code = """if 1:
            import json, sys
            from codemap import cli
            from codemap.live import command
            def report(o, root, feed, runs, ended, said):
                links = [[a[2] if len(a) > 2 else "", b[2], n] for (a, b), n in feed.pairs.items()]
                print("\\n" + json.dumps([links, [l for _, l in said]]))
            command.report = report
            cli.run()"""
        env = dict(os.environ, PYTHONPATH=HOME, XDG_CACHE_HOME=self.cache, LOCALAPPDATA=self.cache)
        r = subprocess.run(
            [sys.executable, "-c", code, "watch", "--print", *command],
            cwd=self.dir,
            capture_output=True,
            timeout=600,
            env=env,
        )
        self.assertEqual(0, r.returncode, r.stdout.decode() + r.stderr.decode())
        links, printed = json.loads(r.stdout.decode().strip().split("\n")[-1])
        self.assertIn(said, printed)
        out = {}
        for a, b, n in links:
            out[(a, b)] = out.get((a, b), 0) + n
        return out

    def check(self, out, *wanted, without=()):
        for w in wanted:
            self.assertIn(w, out, out)
        for w in without:
            self.assertNotIn(w, out, out)

    def alone_and_watched(self, *command):
        """The same command without and with recording: two of (what it printed, errors, exit code), and the notes."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        feed = types.SimpleNamespace(otel_port=9, pages=Pages(self.dir))
        launcher = Launcher(types.SimpleNamespace(rest=list(command), menu=False), self.dir, folder, feed)
        ran = []
        for env in (dict(os.environ), launcher.env):
            r = subprocess.run(
                command, cwd=self.dir, capture_output=True, timeout=300, env=env, stdin=subprocess.DEVNULL
            )
            ran.append((r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace"), r.returncode))
        notes = []
        for name in sorted(os.listdir(folder)):
            if name.endswith(".log"):
                with open(os.path.join(folder, name), "rb") as fh:
                    notes += [json.loads(line) for line in fh.read().split(b"\n")[:-1]]
        return ran[0], ran[1], notes
