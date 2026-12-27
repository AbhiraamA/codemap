"""Does codemap get in the way? The same things are done with and without it, taking turns, and what went wrong is counted.

python -m tests.browser.compare hot react 10       quick edits: how many never reach the page?
python -m tests.browser.compare next turbopack 6   clicks in Next.js: how many do nothing?
python -m tests.browser.compare form 15            a form that leaves the page: how often is it seen?
"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

from .. import test_browser as t
from ..browsers import Browser, free_port

BURSTS = ((1, 0), (8, 0), (8, 0.02), (6, 0.08), (3, 0.2))  # the same as in the hot reload tests
WAIT = 10


class Run:
    """One server, started with or without codemap, and one browser."""

    def __init__(self, test, codemap, command, home=t.HOME, **env):
        self.port, self.said = free_port(), os.path.join(test.cache, "said-%d.txt" % time.time_ns())
        before = [sys.executable, "-m", "codemap", "--width", "140", "--all", "watch", "--print"] if codemap else []
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=home, XDG_CACHE_HOME=test.cache, **env)
        with open(self.said, "wb") as out:
            self.proc = subprocess.Popen(
                [*before, *command, str(self.port)], cwd=test.dir, env=env, stdout=out, stderr=subprocess.STDOUT
            )
        self.url, self.browser = "http://localhost:%d/" % self.port, None
        self.get("")

    def get(self, path):
        for _ in range(300):
            try:
                with urllib.request.urlopen(self.url + path, timeout=60) as r:
                    return r.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                return "status %d" % e.code
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("the server never answered")

    def __enter__(self):
        self.browser = Browser()
        return self

    def __exit__(self, *_):
        self.browser.close()
        self.proc.send_signal(signal.SIGINT)
        try:
            self.proc.wait(30)
        except subprocess.TimeoutExpired:
            print("  it didn't stop by itself")
            self.proc.kill()

    def output(self):
        with open(self.said, encoding="utf-8", errors="replace") as fh:
            return re.sub(r"\x1b\[[0-9;]*m", "", fh.read())


def turns(rounds):
    for i in range(rounds):
        yield from ((i, True), (i, False)) if i % 2 else ((i, False), (i, True))


def hot(which, rounds):
    files, app = {"react": (t.REACT, "App.tsx"), "vue": (t.VUE, "App.vue"), "svelte": (t.SVELTE, "App.svelte")}[which]
    total = {}
    for i, codemap in turns(rounds):
        test = t.HotReload("test_react")
        test.setUp()
        try:
            for name, text in files.items():
                test.write(name, text)
            path = os.path.join(test.dir, "src", app)
            with open(path, encoding="utf-8") as fh:
                original = fh.read()
            version = 1
            with Run(test, codemap, [*t.VITE, "--port"], API_PORT="9") as run:
                b = run.browser
                b.go(run.url)
                assert b.until("!!document.querySelector('#title')")
                for edits, gap in BURSTS * 4:
                    for _ in range(edits):
                        version += 1
                        with open(path, "w", encoding="utf-8") as fh:
                            fh.write(original.replace("Orders v1", "Orders v%d" % version))
                        time.sleep(gap)
                    t0 = time.time()
                    came = b.reads("#title", "Orders v%d" % version, seconds=WAIT)
                    took = time.time() - t0
                    n = total.setdefault((codemap, edits, gap), [0, 0, 0.0])
                    n[0] += 1
                    n[2] = max(n[2], took if came else 0)
                    if not came:
                        n[1] += 1
                        served = re.search(r"Orders v(\d+)", run.get("src/" + app))
                        print("  round %d %s %d edits %.2fs apart: page shows %r, server serves v%s, file has v%d" % (
                            i, "codemap" if codemap else "plain", edits, gap, b.text("#title"), served and served.group(1), version), flush=True)  # fmt: skip
        finally:
            test.doCleanups()
    for codemap in (False, True):
        for edits, gap in BURSTS:
            n = total[codemap, edits, gap]
            print("RESULT hot %-7s %-7s %d edits %.2fs apart: %d of %d missed, slowest that came %.2fs" % (which, "codemap" if codemap else "plain", edits, gap, n[1], n[0], n[2]))  # fmt: skip
        rows = [n for k, n in total.items() if k[0] == codemap]
        print("RESULT hot %-7s %-7s TOTAL %d of %d missed" % (which, "codemap" if codemap else "plain", sum(n[1] for n in rows), sum(n[0] for n in rows)))  # fmt: skip


READY = "(() => { const e = document.querySelector('#add'); return !!e && Object.keys(e).some(k => k.startsWith('__reactProps')); })()"


def nextjs(bundler, rounds):
    total, waits = {}, {}
    for i, codemap in turns(rounds):
        test = t.NextJs("test_old_node")
        test.setUp()
        try:
            command = ["node", "node_modules/next/dist/bin/next", "dev", "--" + bundler, "-p"]
            with Run(test, codemap, command, NEXT_TELEMETRY_DISABLED="1") as run:
                b = run.browser
                for load in range(7):  # the first is the slowest. Every other one waits for React
                    b.go(run.url)
                    assert b.until("!!document.querySelector('#add')")
                    t0, patient = time.time(), load % 2 == 1
                    if patient:
                        assert b.until(READY, seconds=60), "React never started"
                    ready = b.run("return " + READY)
                    b.click("#add")
                    came = b.reads("#n", "1", seconds=5)
                    started = b.until(READY, seconds=60)
                    waits.setdefault((codemap, load == 0), []).append(time.time() - t0 if not ready else 0)
                    n = total.setdefault((codemap, ready), [0, 0])
                    n[0] += 1
                    n[1] += not came
                    if not came:
                        b.click("#add")
                        print("  round %d load %d %s: click did nothing. React had started: %s, started later: %s, a second click works: %s" % (
                            i, load, "codemap" if codemap else "plain", ready, started, b.reads("#n", "1", seconds=5)), flush=True)  # fmt: skip
        finally:
            test.doCleanups()
    for (codemap, ready), n in sorted(total.items()):
        print("RESULT next %s %-7s clicked %s React had started: %d of %d did nothing" % (bundler, "codemap" if codemap else "plain", "after " if ready else "before", n[1], n[0]))  # fmt: skip


KEEP = ("cache: 'no-store', body }", "cache: 'no-store', keepalive: body.length < 60000, body }")
ONCE = (
    "        } catch {}\n        me.finish();\n      }, 0);",
    "        } catch {}\n        me.finish();\n        if (type === 'submit' || tag === 'a') while (queue.length && beacon(routes[route], pack()));\n      }, 0);",
)
LOG = (
    "        with self.lock:\n            if page not in",
    "        with open(os.environ['RAW'], 'a') as fh:\n            fh.write(json.dumps([time.time(), events]) + '\\n')\n"
    "        with self.lock:\n            if page not in",
)


def form(rounds):
    totals = {}
    for i in range(rounds):
        for name, changes in (("as it is", ()), ("keepalive", (KEEP,)), ("at once", (ONCE,)), ("both", (KEEP, ONCE))):
            test = t.PlainScripts("test_leaving_the_page")
            test.setUp()
            home = os.path.join(test.cache, "home")
            shutil.copytree(os.path.join(t.HOME, "codemap"), os.path.join(home, "codemap"))
            for file, some in (("recorders/browser_page.js", changes), ("live/pages.py", (LOG,))):
                path = os.path.join(home, "codemap", file)
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
                for old, new in some:
                    assert text.count(old) == 1, (file, old)
                    text = text.replace(old, new)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
            raw = os.path.join(test.cache, "raw.txt")
            try:
                with Run(test, True, [*t.VITE, "--port"], home, VITE_API="http://127.0.0.1:9", RAW=raw) as run:
                    b = run.browser
                    b.go(run.url)
                    assert b.until("!!document.querySelector('#leave')")
                    ready = b.run("return document.readyState + ' ' + !!window.__codemapPage")
                    t0 = time.time()
                    b.click("#leave")
                    clicked = time.time() - t0
                    time.sleep(0.5)
                    at = b.run("return location.pathname + ' ' + document.readyState")
                out = run.output()
                got = ['click "Leave"' in out, "submit #away" in out]
                with open(raw) as fh:
                    came = [
                        "%.2fs:%s" % (at_ - t0, "+".join(m[0] for m in events)) for at_, events in map(json.loads, fh)
                    ]
                print("  round %d %-9s: %s, click took %.2fs, page is now %s, click seen %s, form seen %s %s" % (
                    i, name, ready, clicked, at, *got, "" if all(got) else came), flush=True)  # fmt: skip
                n = totals.setdefault(name, [0, 0])
                n[0] += got[0]
                n[1] += got[1]
            finally:
                test.doCleanups()
    for name, n in totals.items():
        print("RESULT form %-9s: click seen %d, form seen %d, of %d" % (name, *n, rounds))


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.default_int_handler)
    what, *rest = sys.argv[1:]
    print(t.WANTED, sys.platform)
    {"hot": hot, "next": nextjs, "form": form}[what](*rest[:-1], int(rest[-1]))
