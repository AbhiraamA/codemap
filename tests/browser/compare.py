"""Does codemap get in the way? The same things are done with and without it, taking turns, and what went wrong is counted.

python -m tests.browser.compare hot react 10       quick edits: how many never reach the page?
python -m tests.browser.compare next turbopack 6   clicks in Next.js: how many do nothing?
python -m tests.browser.compare form 15            a form that leaves the page: how often is it seen?
python -m tests.browser.compare typing ABF 20      typing one key at a time: does the first letter get lost?
"""

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from .. import test_browser as t
from ..browsers import Browser, free_port

# How many edits, how far apart, and how long before one last edit
BURSTS = ((1, 0, 0), (8, 0, 0), (8, 0.02, 0), (6, 0.08, 0), (3, 0.2, 0), (8, 0, 0.1), (8, 0.02, 0.1), (30, 0.01, 0.1))
WAIT = 5  # those that come take a tenth of a second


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


def fresh():
    """Vite keeps a cache next to the packages. With codemap it starts without one, so it has to without codemap as well.
    Runs share that folder, so never do two comparisons at once in the same checkout."""
    shutil.rmtree(os.path.join(t.PACKAGES, ".vite"), True)


def turns(rounds):
    for i in range(rounds):
        yield from ((i, True), (i, False)) if i % 2 else ((i, False), (i, True))


def hot(which, rounds):
    files, app = {"react": (t.REACT, "App.tsx"), "vue": (t.VUE, "App.vue"), "svelte": (t.SVELTE, "App.svelte")}[which]
    total = {}
    for i, codemap in turns(rounds):
        test = t.HotReload("test_react")
        test.setUp()
        fresh()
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
                for edits, gap, pause in BURSTS * 4:
                    for left in reversed(range(edits + bool(pause))):
                        version += 1
                        with open(path, "w", encoding="utf-8") as fh:
                            fh.write(original.replace("Orders v1", "Orders v%d" % version))
                        time.sleep(pause if pause and left == 1 else gap if left else 0)
                    t0 = time.time()
                    came = b.reads("#title", "Orders v%d" % version, seconds=WAIT)
                    took = time.time() - t0
                    n = total.setdefault((codemap, edits, gap, pause), [0, 0, 0.0])
                    n[0] += 1
                    n[2] = max(n[2], took if came else 0)
                    if not came:
                        n[1] += 1
                        served = re.search(r"Orders v(\d+)", run.get("src/" + app))
                        print("  round %d %s %d edits %.2fs apart, pause %.1fs: page shows %r, server serves v%s, file has v%d" % (
                            i, "codemap" if codemap else "plain", edits, gap, pause, b.text("#title"), served and served.group(1), version), flush=True)  # fmt: skip
        finally:
            test.doCleanups()
    for codemap in (False, True):
        for edits, gap, pause in BURSTS:
            n = total[codemap, edits, gap, pause]
            print("RESULT hot %-7s %-7s %d edits %.2fs apart%s: %d of %d missed, slowest that came %.2fs" % (which, "codemap" if codemap else "plain", edits, gap, ", then one more" if pause else "", n[1], n[0], n[2]))  # fmt: skip
        rows = [n for k, n in total.items() if k[0] == codemap]
        print("RESULT hot %-7s %-7s TOTAL %d of %d missed" % (which, "codemap" if codemap else "plain", sum(n[1] for n in rows), sum(n[0] for n in rows)))  # fmt: skip


def blank(which, rounds):
    """Quick edits again, but what counts is whether Vite is left serving an empty file, read as it was being written."""
    files, app = {"react": (t.REACT, "App.tsx"), "vue": (t.VUE, "App.vue"), "svelte": (t.SVELTE, "App.svelte")}[which]
    total = {}
    for i, codemap in turns(rounds):
        test = t.HotReload("test_react")
        test.setUp()
        fresh()
        try:
            for name, text in files.items():
                test.write(name, text)
            path = os.path.join(test.dir, "src", app)
            with open(path, encoding="utf-8") as fh:
                original = fh.read()
            with Run(test, codemap, [*t.VITE, "--port"], API_PORT="9") as run:
                b = run.browser
                b.go(run.url)
                assert b.until("!!document.querySelector('#title')")
                n = total.setdefault(codemap, [0, 0, 0])
                for burst in range(60):
                    for k in range(8):
                        with open(path, "w", encoding="utf-8") as fh:
                            fh.write(original.replace("Orders v1", "Orders v%d" % (burst * 10 + k)))
                        time.sleep((burst % 2) * 0.02)
                    time.sleep(0.3)
                    served, page = run.get("src/" + app), b.text("#title")
                    n[0] += 1
                    n[1] += "Orders v" not in served
                    n[2] += page is None
                    if page is None or "Orders v" not in served:
                        print("  round %d %s burst %d: page %r, served %d characters: %r" % (i, "codemap" if codemap else "plain", burst, page, len(served), served[-300:]), flush=True)  # fmt: skip
                        time.sleep(0.1)
                        with open(path, "w", encoding="utf-8") as fh:
                            fh.write(original)
                        print("    after one more save the page has %s" % b.until("!!document.querySelector('#title')", seconds=5))  # fmt: skip
                        time.sleep(0.1)
        finally:
            test.doCleanups()
    for codemap, n in sorted(total.items()):
        print("RESULT blank %-7s %-7s %d series: served empty %d, page blank %d" % (which, "codemap" if codemap else "plain", *n))  # fmt: skip


SERIES = ((0, 0), (8, 0), (8, 0.02), (30, 0.01), (6, 0.08), (3, 0.2))


NOTES = """
    window.notes = JSON.parse(sessionStorage.notes || "[]");
    const note = (...a) => { window.notes.push(Math.round(performance.now()) + ' ' + a.map(String).join(' ').slice(0, 300)); sessionStorage.notes = JSON.stringify(window.notes.slice(-40)); };
    addEventListener('pagehide', () => note('THE PAGE IS LEFT'));
    for (const k of ['debug', 'log', 'warn', 'error']) { const real = console[k]; console[k] = (...a) => { note(k, ...a); real.apply(console, a); }; }
    addEventListener('error', (e) => note('ERROR', e.message));
    addEventListener('unhandledrejection', (e) => note('REJECTED', e.reason));
"""


def fair(which, how, rounds):
    """The hot reload tests' own steps, with a new server and page each time. `how` a save is done: "emptied" first and then
    written, so that Vite can find the file empty, or "whole", where it's complete at every moment."""
    files, app = {"react": (t.REACT, "App.tsx"), "vue": (t.VUE, "App.vue"), "svelte": (t.SVELTE, "App.svelte")}[which]
    total = {}
    for i, codemap in turns(rounds):
        test = t.HotReload("test_react")
        test.setUp()
        fresh()
        try:
            for name, text in files.items():
                test.write(name, text)
            path = os.path.join(test.dir, "src", app)
            with open(path, encoding="utf-8") as fh:
                original = fh.read()
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(original.replace("Orders v1", "Orders v001"))
            with Run(test, codemap, [*t.VITE, "--port"], API_PORT="9") as run:
                b = run.browser
                b.go(run.url)
                assert b.until("!!document.querySelector('#add')")
                b.run(NOTES)
                version = 1
                for nr, (edits, gap) in enumerate(SERIES):
                    for last in [False] * edits + [True]:
                        time.sleep(0.1 if last else 0)
                        version += 1
                        with open(path, "w" if how == "emptied" else "r+", encoding="utf-8") as fh:
                            fh.write(original.replace("Orders v1", "Orders v%03d" % version))
                        time.sleep(gap)
                    came = b.reads("#title", "Orders v%03d" % version, seconds=6)
                    n = total.setdefault((codemap, nr), [0, 0])
                    n[0] += 1
                    n[1] += not came
                    if not came:
                        served = re.search(r"Orders v(\d+)", run.get("src/" + app))
                        print("  round %d %s series %d: page shows %r, server serves v%s, file has v%d" % (i, "codemap" if codemap else "plain", nr, b.text("#title"), served and served.group(1), version), flush=True)  # fmt: skip
                        print(
                            "    " + "\n    ".join(b.run("return JSON.parse(sessionStorage.notes || '[]').slice(-12)")),
                            flush=True,
                        )
                        print("    server: " + "\n    ".join(run.output().splitlines()[-12:]), flush=True)
                        print("    asked for: " + ", ".join(b.run("return performance.getEntriesByType('resource').filter(e => /App\\./.test(e.name)).slice(-6).map(e => e.name.split('?')[1] + ' ' + Math.round(e.startTime) + '-' + Math.round(e.responseEnd))")), flush=True)  # fmt: skip
        finally:
            test.doCleanups()
    for (codemap, nr), n in sorted(total.items()):
        print("RESULT fair %-7s %-7s %-7s series %d: %d of %d missed" % (which, how, "codemap" if codemap else "plain", nr, n[1], n[0]))  # fmt: skip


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
                for load in range(4):  # the first is the slowest. Every other one waits for React
                    b.go(run.url)
                    assert b.until("!!document.querySelector('#add')")
                    t0, patient = time.time(), (load + i) % 2 == 1
                    if patient:
                        assert b.until(READY, seconds=60), "React never started"
                    ready = b.run("return " + READY)
                    b.run(
                        "window.same = true; window.clicks = 0; document.addEventListener('click', () => window.clicks++, true)"
                    )
                    b.click("#add")
                    came = b.reads("#n", "1", seconds=5)
                    started = b.until(READY, seconds=60)
                    waits.setdefault((codemap, load == 0), []).append(time.time() - t0 if not ready else 0)
                    n = total.setdefault((codemap, load == 0, ready), [0, 0])
                    n[0] += 1
                    n[1] += not came
                    if not came:
                        print("  same page: %s, clicks it saw: %s, requests: %s, shows %r" % (
                            b.run("return !!window.same"), b.run("return window.clicks"), b.run("return performance.getEntriesByType('resource').filter(e => /api.orders/.test(e.name)).length"), b.text("#n")))  # fmt: skip
                        b.click("#add")
                        print("  round %d load %d %s: click did nothing. React had started: %s, started later: %s, a second click works: %s" % (
                            i, load, "codemap" if codemap else "plain", ready, started, b.reads("#n", "1", seconds=5)), flush=True)  # fmt: skip
        finally:
            test.doCleanups()
    for (codemap, fresh, ready), n in sorted(total.items()):
        print("RESULT next %s %-7s %s load, clicked %s React had started: %d of %d did nothing" % (
            bundler, "codemap" if codemap else "plain", "first" if fresh else "later", "after " if ready else "before", n[1], n[0]))  # fmt: skip


def form(rounds):
    seen = [0, 0]
    for i in range(rounds):
        test = t.PlainScripts("test_leaving_the_page")
        test.setUp()
        try:
            with Run(test, True, [*t.VITE, "--port"], VITE_API="http://127.0.0.1:9") as run:
                b = run.browser
                b.go(run.url)
                assert b.until("!!document.querySelector('#leave')")
                b.click("#leave")
                time.sleep(0.5)
                at = b.run("return location.pathname + ' ' + document.readyState")
            out = run.output()
            got = ['click "Leave"' in out, "submit #away" in out and "POST /api/leave" in out]
            print("  round %d: page is now %s, click seen %s, form seen %s" % (i, at, *got), flush=True)
            seen = [a + g for a, g in zip(seen, got)]
        finally:
            test.doCleanups()
    print("RESULT form: click seen %d, form seen %d, of %d" % (*seen, rounds))


# Runs before anything else in the page and notes what happens there. It only saves when the page is left, to disturb nothing.
WATCHER = """<script>
    window.all = JSON.parse(sessionStorage.typing || '[]');
    const page = { ran: 0, load: 0, keys: [], inputs: [] }; all.push(page);
    addEventListener('load', () => { page.load = performance.now(); });
    addEventListener('pagehide', () => { sessionStorage.typing = JSON.stringify(all); });
    for (const [kind, list] of [['keydown', page.keys], ['input', page.inputs]])
      addEventListener(kind, (e) => { list.push([performance.now(), !!page.ran, e.target.id, kind === 'input' ? e.target.value : e.key]); }, true);
</script>"""
ARMS = {  # with codemap? wait a second after loading? hold back what's sent until then? type into a spare box first?
    "A plain, at once": (False, False, False, False),
    "B codemap, at once": (True, False, False, False),
    "C plain, after 1 s": (False, True, False, False),
    "D codemap, after 1 s": (True, True, False, False),
    "E codemap silent for 1 s, at once": (True, False, True, False),
    "F codemap, a spare box first": (True, False, False, True),  # as test_typing does in Safari
}


def silent():
    """A copy of codemap whose page script sends nothing until a second after the page has loaded."""
    home = tempfile.mkdtemp()
    shutil.copytree(os.path.join(t.HOME, "codemap"), os.path.join(home, "codemap"))
    path = os.path.join(home, "codemap", "recorders", "browser_page.js")
    with open(path, encoding="utf-8") as fh:
        code = fh.read()
    old = "function soon() { if (!timer) timer = later(flush, 40); }"
    assert code.count(old) == 1
    new = """let held = true; addEventListener('load', () => later(() => { held = false; soon(); }, 1000));
  function soon() { if (!timer && !held) timer = later(flush, 40); }"""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(code.replace(old, new))
    return home


def typing(only, rounds):
    """What test_typing does, one key at a time, with a new server and browser each time."""
    total, word, secret, home = {}, "Ana", "open-sesame", silent()
    arms = [a for a in ARMS if a[0] in only]
    for i in range(rounds):
        for arm in arms[i % len(arms) :] + arms[: i % len(arms)]:
            codemap, wait, hold, spare = ARMS[arm]
            test = t.PlainScripts("test_typing")
            test.setUp()
            fresh()
            try:
                test.write(
                    "index.html", t.TYPING["index.html"].replace("<title>In</title>", "<title>In</title>" + WATCHER)
                )
                test.write("main.ts", t.TYPING["main.ts"] + "\n;(window as any).all.at(-1).ran = performance.now()\n")
                with Run(test, codemap, [*t.VITE, "--port"], home if hold else t.HOME) as run:
                    b = run.browser
                    b.go(run.url)
                    assert b.until("!!document.querySelector('body.started')")
                    if wait:
                        assert b.until("all.at(-1).load > 0")
                        time.sleep(1)
                    for box, keys in (("#spare", "spare" * spare), ("#who", word), ("#pw", secret + "\ue007")):
                        for key in keys:
                            b.type(box, key)
                    time.sleep(1.5 if hold else 0.3)
                    pages = b.run("return all")
                    boxes = b.run("return ['who', 'pw', 'spare'].map(id => document.getElementById(id).value)")
                out = run.output()
            finally:
                test.doCleanups()
            keys = [k for p in pages for k in p["keys"] if len(k[3]) == 1]
            n = total.setdefault(
                arm, dict(tries=0, lost=0, first=0, spare=0, keydowns=0, inputs=0, reloads=0, unseen=0, gaps=[])
            )
            n["tries"] += 1
            n["lost"] += boxes[:2] != [word, secret]
            n["spare"] += boxes[2] != "spare" * spare
            n["first"] += boxes[0] == word[1:]
            n["keydowns"] += len(keys)
            n["inputs"] += sum(len(p["inputs"]) for p in pages)
            n["reloads"] += len(pages) > 1
            n["unseen"] += codemap and not re.search(r"input[^\n]* ──▶ typed\(\)", out)  # did codemap still see it?
            gap = round(keys[0][0] - pages[-1]["load"])
            n["gaps"].append(gap)
            print("  %d %s: first key %d ms after load, main.ts %s, boxes %r, keydowns %d, inputs %d, pages %d" % (i, arm, gap, "ran" if all(k[1] for k in keys) else "NOT YET RUN", boxes, len(keys), sum(len(p["inputs"]) for p in pages), len(pages)), flush=True)  # fmt: skip
    shutil.rmtree(home, True)
    for arm, n in sorted(total.items()):
        n["gaps"].sort()
        print("RESULT typing %-34s %s" % (arm, n))


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.default_int_handler)
    what, *rest = sys.argv[1:]
    print(t.WANTED, sys.platform)
    {"hot": hot, "fair": fair, "blank": blank, "next": nextjs, "form": form, "typing": typing}[what](
        *rest[:-1], int(rest[-1])
    )
