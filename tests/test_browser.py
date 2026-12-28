"""Follows web pages in a real browser. Needs: npm ci --prefix tests/browser, and chromedriver or another driver."""

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

from codemap.live.feed import LiveFeed
from codemap.live.pages import Pages

from .browsers import WANTED, Browser, driver, free_port
from .helpers import HOME, ProjectTest, needs

PACKAGES = os.path.join(HOME, "tests", "browser", "node_modules")
VITE = ["node", "node_modules/vite/bin/vite.js"]


def in_browser(test):
    test = unittest.skipUnless(os.path.isdir(PACKAGES), "needs npm ci --prefix tests/browser")(test)
    return needs("node")(unittest.skipUnless(driver(), "needs a driver for " + WANTED)(test))


API = """
    const http = require('http'), { DatabaseSync } = require('node:sqlite');
    const db = new DatabaseSync(':memory:'), log = [];
    db.exec('create table orders(id integer primary key, what text)');
    function insertOrder(what) { return Number(db.prepare('insert into orders(what) values (?)').run(what).lastInsertRowid); }
    function createOrder(body) { return { id: insertOrder(body.what), what: body.what }; }
    http.createServer((req, res) => {
      if (req.url === '/log') return res.end(JSON.stringify(log));
      log.push([req.method, req.url, Object.keys(req.headers).join(' ')]);
      res.setHeader('Access-Control-Allow-Origin', '*');
      if (req.method === 'OPTIONS') { res.statusCode = 403; return res.end(); }
      let text = '';
      req.on('data', (c) => { text += c; });
      req.on('end', () => res.end(JSON.stringify(createOrder(JSON.parse(text)))));
    }).listen(Number(process.env.API_PORT), '127.0.0.1');
    """
SHARED = {
    "api.cjs": API,
    "package.json": '{"private": true, "type": "module"}',
    "src/api.ts": """
        export interface Order { id: number; what: string }

        const base: string = import.meta.env.VITE_API ?? ''

        export async function saveOrder(what: string, password: string): Promise<Order> {
          await pause(5)
          const res = await fetch(`${base}/api/orders`, { method: 'POST', body: JSON.stringify({ what }) })
          const made: Order = await res.json()
          remember(made)
          return made
        }

        export const pause = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))

        export function remember(o: Order): void {
          localStorage.setItem('last', JSON.stringify({ ...o, token: 'abc123' }))
        }
        """,
}


def settings(name, call):
    return """
        import %s from '%s'
        import { defineConfig } from 'vite'

        export default defineConfig({
          plugins: [%s],
          server: { strictPort: true, proxy: { '/api': 'http://127.0.0.1:' + process.env.API_PORT } },
        })
        """ % (name, {"react": "@vitejs/plugin-react", "vue": "@vitejs/plugin-vue"}.get(name, "@sveltejs/vite-plugin-svelte"), call)  # fmt: skip


PAGE = '<!doctype html>\n<html>\n<head><title>Orders</title></head>\n<body><div id="app"></div><script type="module" src="/src/main.%s"></script></body>\n</html>\n'
REACT = dict(
    SHARED,
    **{
        "vite.config.ts": settings("react", "react()"),
        "index.html": PAGE % "tsx",
        "src/main.tsx": """
            import { createRoot } from 'react-dom/client'
            import App from './App'

            createRoot(document.getElementById('app')!).render(<App />)
            """,
        "src/App.tsx": """
            import { useState } from 'react'
            import { saveOrder, type Order } from './api'

            interface Props { label: string }

            function AddButton({ label, onAdd }: Props & { onAdd: () => void }) {
              return <button id="add" onClick={onAdd}>{label}</button>
            }

            export default function App() {
              const [items, setItems] = useState<Order[]>([])

              async function add(): Promise<void> {
                const o = await saveOrder('tea', 'hunter2')
                setItems((old) => [...old, o])
              }

              return (
                <main>
                  <h1 id="title">Orders v1</h1>
                  <AddButton label="Add" onAdd={add} />
                  <p id="n">{items.length}</p>
                </main>
              )
            }
            """,
    },
)
VUE = dict(
    SHARED,
    **{
        "vite.config.ts": settings("vue", "vue()"),
        "index.html": PAGE % "ts",
        "src/main.ts": "import { createApp } from 'vue'\nimport App from './App.vue'\n\ncreateApp(App).mount('#app')\n",
        "src/App.vue": """
            <script setup lang="ts">
            import { reactive, ref } from 'vue'
            import { saveOrder, type Order } from './api'

            const items = ref<Order[]>([])
            const cart = reactive({ total: 0 })

            async function add(): Promise<void> {
              const o = await saveOrder('tea', 'hunter2')
              items.value.push(o)
              tally(cart)
            }

            function tally(c: { total: number }): void {
              c.total++
            }
            </script>

            <template>
              <h1 id="title">Orders v1</h1>
              <button id="add" @click="add">Add</button>
              <p id="n">{{ items.length }}</p>
            </template>
            """,
    },
)
SVELTE = dict(
    SHARED,
    **{
        "vite.config.ts": settings("{ svelte }", "svelte()"),
        "index.html": PAGE % "ts",
        "src/main.ts": "import { mount } from 'svelte'\nimport App from './App.svelte'\n\nmount(App, { target: document.getElementById('app')! })\n",
        "src/App.svelte": """
            <script lang="ts">
              import { saveOrder, type Order } from './api'

              let items: Order[] = $state([])

              async function add(): Promise<void> {
                const o = await saveOrder('tea', 'hunter2')
                items.push(o)
              }
            </script>

            <h1 id="title">Orders v1</h1>
            <button id="add" onclick={add}>Add</button>
            <p id="n">{items.length}</p>
            """,
    },
)


def save_whole(path, text):
    """Saves without emptying the file first. If Vite looks just when it's empty, it sends the page a module with nothing in
    it, the page loads again, and edits made meanwhile are lost, without codemap as well (compare.py counts them)."""
    with open(path, "r+", encoding="utf-8") as fh:
        fh.write(text)
        fh.truncate()


class BrowserTest(ProjectTest):
    def setUp(self):
        super().setUp()
        if os.path.isdir(PACKAGES) and not os.path.lexists(os.path.join(self.dir, "node_modules")):
            os.symlink(PACKAGES, os.path.join(self.dir, "node_modules"))

    def watching(self, command, url, act, wait="#add", **env):
        """Runs codemap on this command, does something in a browser, stops it, and gives back what codemap said."""
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=HOME, XDG_CACHE_HOME=self.cache, **env)
        proc = subprocess.Popen(
            [sys.executable, "-m", "codemap", "--debug", "--width", "140", "--all", "watch", "--print", *command],
            cwd=self.dir, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )  # fmt: skip
        self.addCleanup(proc.kill)
        browser = None
        try:
            for _ in range(200):
                try:
                    urllib.request.urlopen(url, timeout=20).close()
                    break
                except urllib.error.HTTPError:
                    break
                except OSError:
                    time.sleep(0.1)
            browser = Browser()
            browser.go(url)
            self.assertTrue(browser.until("!!document.querySelector(arguments[0])", wait), "the page never appeared")
            act(browser)
            time.sleep(0.4)
        finally:
            if browser:
                browser.close()
            proc.send_signal(signal.SIGINT)
            out = proc.communicate(timeout=60)[0].decode("utf-8", "replace")
        self.assertNotIn("Traceback", out, out)
        return out

    def trip(self, out, what):
        """The numbered steps that led to this being stored."""
        found = re.search(r"▤ %s .*?\n(.*?)\n\s*▼ (.*?)\n" % re.escape(what), out, re.S)
        self.assertTrue(found, out)
        return re.sub(r"[ \t]+", " ", found.group(1) + "\n" + found.group(2))


@in_browser
class Vite(BrowserTest):
    """One click: from the page, through the dev server, into the API and its database."""

    def full_trail(self, files, app, lines, component):
        for name, text in files.items():
            self.write(name, text)
        api, port = free_port(), free_port()
        before, packages = self.everything(), sorted(os.listdir(PACKAGES))

        def act(b):
            b.click("#add")
            self.assertTrue(b.reads("#n", "1"), "clicking did nothing")

        out = self.watching(
            ["node", "api.cjs", "+", *VITE, "--port", str(port)], "http://localhost:%d/" % port, act, API_PORT=str(api)
        )
        steps = [
            r"in page /", r'1\. click "Add"', r"2\. add\(\) src/%s:%d" % (re.escape(app), lines["add"]),
            r'3\. saveOrder\(\) what="tea", password=••• src/api\.ts:5', r"then in vite", r"4\. passes it on POST /api/orders",
            r"then in api\.cjs", r"5\. every request POST /api/orders", r"6\. on 'end'", r"7\. createOrder\(\)",
            r'8\. insertOrder\(\) what="tea"', r'saves what="tea"',
        ]  # fmt: skip
        self.assertRegex(self.trip(out, "orders"), r"[^\n]*\n ?".join(steps))
        self.assertRegex(self.trip(out, "last"), r"4\. remember\(\).*src/api\.ts:15\n(.*\n)?saves .*id: 1")
        self.check(out, component, without=("hunter2", "abc123", "Couldn't follow", "couldn't be followed"))
        self.assertEqual(before, self.everything(), "a project file changed")
        self.assertEqual(packages, sorted(os.listdir(PACKAGES)))

    def test_react(self):
        self.full_trail(REACT, "App.tsx", {"add": 13}, "AddButton()")

    def test_vue(self):
        self.full_trail(VUE, "App.vue", {"add": 8}, "<App>")

    def test_svelte(self):
        self.full_trail(SVELTE, "App.svelte", {"add": 6}, "<App>")


PLAIN_TS = {
    "api.cjs": API,
    "index.html": """
        <!doctype html>
        <title>Shop</title>
        <button id="old">Old way</button> <button id="many">Many</button> <button id="keep">Keep</button>
        <form id="f" name="search"><input name="q"><button id="go">Go</button></form>
        <form id="away" action="/api/leave" method="post"><button id="leave">Leave</button></form>
        <p id="n">0</p>
        <script type="module" src="/main.ts"></script>
        """,
    "main.ts": """
        interface Reply { id: number }
        const API: string = import.meta.env.VITE_API ?? ''
        const $ = (id: string) => document.getElementById(id)!
        const done = (what: string) => { $('n').textContent = what }

        function oldWay(cb: (r: Reply) => void) {
          const x = new XMLHttpRequest()
          x.open('POST', API + '/api/old')
          x.onload = () => cb(JSON.parse(x.responseText))
          x.send(JSON.stringify({ what: 'old' }))
        }

        async function buy(what: string) {
          const r = await fetch(`${API}/api/buy/${what}`, { method: 'POST', body: JSON.stringify({ what }) })
          return (await r.json()) as Reply
        }

        function keepThings() {
          sessionStorage.setItem('draft:42', 'hello there')
          localStorage.setItem('authToken', 'zzz-very-private')
          localStorage.setItem('blob', 'eyJhbGciOiJIUzI1NiJ9.e30.abc')
          localStorage.removeItem('draft:42')
          const open = indexedDB.open('shop', 1)
          open.onupgradeneeded = () => { open.result.createObjectStore('carts', { keyPath: 'id' }) }
          open.onsuccess = () => putCart(open.result)
        }

        function putCart(db: IDBDatabase) {
          const t = db.transaction('carts', 'readwrite')
          t.objectStore('carts').put({ id: 7, item: 'tea', password: 'zzz-secret' })
          t.oncomplete = () => done('kept')
        }

        function search(q: string) { done('found ' + q) }

        $('old').addEventListener('click', () => oldWay((r) => done('old ' + (r.id > 0))))
        $('many').addEventListener('click', async () => {
          await Promise.all(['a', 'b', 'c', 'd', 'e', 'f'].map((w) => buy(w)))
          done('bought')
        })
        $('keep').addEventListener('click', keepThings)
        $('f').addEventListener('submit', (e) => { e.preventDefault(); search('tea') })
        document.body.className = 'started'
        """,
}


TYPING = {
    "index.html": """
        <!doctype html><title>In</title>
        <button id="old">x</button><input id="who"><input id="pw" type="password"><input id="spare"><p id="n"></p>
        <script type="module" src="/main.ts"></script>
        """,
    "main.ts": """
        const $ = (id: string) => document.getElementById(id) as HTMLInputElement
        function typed(text: string) { $('n').textContent = String(text.length) }
        function check(entry: string) { $('n').textContent = 'checked ' + entry.length }
        $('who').addEventListener('input', () => typed($('who').value))
        $('pw').addEventListener('keydown', (e) => { if (e.key === 'Enter') check($('pw').value) })
        document.body.className = 'started'
        """,
}


@in_browser
class PlainScripts(BrowserTest):
    """A Vite project with no settings file and no framework: older ways to ask, forms, and what a page keeps.

    The buttons are there before main.ts has run, and do nothing until then. So its last line says that it has started."""

    FILES = PLAIN_TS

    def shop(self, act, *args, wait_at="/", **env):
        api, port = free_port(), free_port()
        env.setdefault("VITE_API", "http://127.0.0.1:%d" % api)
        self.seen = None

        def then(b):
            act(b)
            with urllib.request.urlopen("http://127.0.0.1:%d/log" % api) as r:
                self.seen = json.load(r)

        url = "http://localhost:%d%s" % (port, wait_at)
        return self.watching(
            ["node", "api.cjs", "+", *VITE, "--port", str(port), "--strictPort", *args], url, then, "body.started",
            API_PORT=str(api), **env,
        )  # fmt: skip

    def test_requests_and_forms(self):
        def act(b):
            for button, says in (("#old", "old true"), ("#many", "bought"), ("#go", "found tea")):
                b.click(button)
                self.assertTrue(b.reads("#n", says), button)

        before = self.everything()
        out = self.shop(act)
        self.assertEqual(before, self.everything())
        self.check(
            out, 'click "Old way"', "oldWay()", "POST /api/old", 'click "Many"', 'submit "search"', "search()", 'q="tea"',
        )  # fmt: skip
        self.assertRegex(re.sub(" +", " ", out), r'submit "search" ──▶ search\(\)')
        # The API is another origin, and refuses permission requests: none was ever made, and no header is ours.
        self.assertEqual(sorted(m for m, _, _ in self.seen), ["POST"] * 7)
        self.assertNotIn("codemap", json.dumps(self.seen).lower())
        for word in "abcdef":  # six at once: each one still belongs to the call that made it
            self.assertRegex(out, r"buy\(\) ──▶ ▶ api\.cjs  POST /api/buy/%s" % word)

    def test_what_a_page_keeps(self):
        def act(b):
            b.click("#keep")
            self.assertTrue(b.reads("#n", "kept"))

        out = self.shop(act)
        self.assertRegex(self.trip(out, "draft:*"), r'click "Keep"\n 2\. keepThings\(\).*\nsaves .*hello there')
        self.assertRegex(self.trip(out, "authToken"), "saves •••")
        self.assertRegex(self.trip(out, "blob"), "saves •••")
        self.assertRegex(self.trip(out, "carts"), r"putCart\(\)(.*\n)+saves .*item: \"tea\", password: •••")
        self.check(out, "IndexedDB shop", "sessionStorage", without=("zzz", "eyJ"))

    def test_typing(self):
        """Pressing a key starts something, like a click does. What's typed into a password box is never shown."""
        for name, text in TYPING.items():
            self.write(name, text)

        def act(b):
            # One key at a time, as people type. Sent all at once, Safari often drops one, without codemap as well.
            # Safari can also lose the first letter typed into a page that has just loaded (README.md says so). That's
            # not what this is about, so there it goes into a box that nobody looks at. Not one of the others may be lost.
            for key in "spare" if WANTED == "safari" else "":
                b.type("#spare", key)
            for key in "Ana":
                b.type("#who", key)
            self.assertTrue(b.reads("#n", "3"))
            for key in "open-sesame\ue007":
                b.type("#pw", key)
            self.assertTrue(b.reads("#n", "checked 11"))

        out = self.shop(act)
        self.assertRegex(out, r'input[^\n]* ──▶ typed\(\)  text="Ana"')
        self.assertRegex(out, r"keydown[^\n]* ──▶ check\(\)  entry=•••")
        self.assertNotIn("sesame", out)

    def test_only_this_computer(self):
        """With --host, others on the network can open the app, but get nothing of codemap's and can't send it anything."""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.connect(("192.0.2.1", 9))  # sends nothing: only finds this computer's own address
                lan = s.getsockname()[0]
            except OSError:
                lan = "127.0.0.1"
        if lan.startswith("127."):
            self.skipTest("not on a network")

        def ask(host, port, path, data=None, **headers):
            try:
                with urllib.request.urlopen(
                    urllib.request.Request("http://%s:%s%s" % (host, port, path), data, headers), timeout=20
                ) as r:
                    return r.status, r.read().decode()
            except urllib.error.HTTPError as e:
                e.close()
                return e.code, ""

        def act(b):
            port = b.run("return location.port")
            code, script = ask("localhost", port, "/@codemap/page.js")
            relay, body = re.search(r'"same":"([^"]+)"', script).group(1), b'["abc",[]]'
            self.assertEqual(ask("localhost", port, relay, body)[0], 204)
            self.assertEqual(ask("localhost", port, "/@codemap/guess", body)[0], 404)
            self.assertEqual(ask(lan, port, "/")[0], 200)
            self.assertEqual(ask(lan, port, "/@codemap/page.js"), (200, ""))
            self.assertEqual(ask(lan, port, relay, body)[0], 403)
            other = {"Sec-Fetch-Site": "cross-site"}
            self.assertEqual(ask("localhost", port, "/@codemap/page.js", **other), (200, ""))
            self.assertEqual(ask("localhost", port, relay, body, **other)[0], 403)

        self.shop(act, "--host")

    def test_leaving_the_page(self):
        out = self.shop(lambda b: b.click("#leave") or time.sleep(0.5))
        self.check(out, "submit #away", "POST /api/leave")

    def test_leaving_by_a_link(self):
        self.write("index.html", """
            <!doctype html><title>Shop</title>
            <button id="old">x</button><a id="out" href="/elsewhere">Out</a><p id="n"></p>
            <script type="module" src="/main.ts"></script>
            """)  # fmt: skip
        self.write("main.ts", """
            function lastWord(text: string) { document.getElementById('n')!.textContent = text }
            document.getElementById('out')!.addEventListener('click', () => lastWord('bye'))
            document.body.className = 'started'
            """)  # fmt: skip
        out = self.shop(lambda b: b.click("#out") or time.sleep(0.5))
        self.check(out, 'click "Out"', 'lastWord()  text="bye"', "GET /elsewhere")

    def test_strict_page(self):
        """The page may only talk to its own server, so events have to go through that."""
        rules = "default-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self' ws:"
        self.write(
            "vite.config.mjs",
            "export default (env) => ({ base: '/shop/', server: { headers: { 'Content-Security-Policy': %s } } })"
            % json.dumps(rules),
        )
        got = []

        def act(b):
            b.click("#go")
            self.assertTrue(b.reads("#n", "found tea"))
            got.append(
                b.run(
                    "return performance.getEntriesByType('resource').map(e => e.name).filter(n => /\\/page\\/|codemap/.test(n))"
                )
            )

        out = self.shop(act, wait_at="/shop/")
        self.check(out, "search()", without=("Couldn't follow",))
        self.assertFalse([u for u in got[0] if "/page/" in u], "it tried a way that the page forbids")


@in_browser
class HotReload(BrowserTest):
    """Saving a file updates the page without loading it again, as often as it would without codemap."""

    def many_edits(self, files, app, line):
        for name, text in files.items():
            self.write(name, text)
        api, port, path = free_port(), free_port(), os.path.join(self.dir, "src", app)
        with open(path, encoding="utf-8") as fh:
            original = fh.read()

        def act(b):
            # On Linux, Vite pays no attention to a change that comes within 50 ms of one it has just noticed, and never looks
            # again. So the last of a quick series can be missed, as often without codemap as with it (compare.py counts
            # them). No one saves that fast, so each series ends with one more after a tenth of a second. That has to arrive.
            b.run("window.stayed = true")
            version = 1
            for edits, gap in ((0, 0), (8, 0), (8, 0.02), (30, 0.01), (6, 0.08), (3, 0.2)):
                for last in [False] * edits + [True]:
                    time.sleep(0.1 if last else 0)
                    version += 1
                    save_whole(path, original.replace("Orders v1", "Orders v%03d" % version))
                    time.sleep(gap)
                self.assertTrue(b.reads("#title", "Orders v%03d" % version), "an edit never reached the page")
            moved = original.replace("async function add", "// one\n// two\nasync function add", 1)
            time.sleep(0.1)
            save_whole(path, moved.replace("Orders v1", "Orders moved"))
            self.assertTrue(b.reads("#title", "Orders moved"))
            self.assertTrue(b.run("return window.stayed === true"), "the page was loaded again")
            b.click("#add")
            self.assertTrue(b.reads("#n", "1"))

        out = self.watching(
            ["node", "api.cjs", "+", *VITE, "--port", str(port)], "http://localhost:%d/" % port, act, API_PORT=str(api)
        )
        self.assertRegex(self.trip(out, "orders"), r"add\(\) src/%s:%d\n" % (re.escape(app), line + 2))

    def test_react(self):
        self.many_edits(REACT, "App.tsx", 13)

    def test_vue(self):
        self.many_edits(VUE, "App.vue", 8)

    def test_svelte(self):
        self.many_edits(SVELTE, "App.svelte", 6)


@in_browser
class PlainPage(BrowserTest):
    """A page with no tools around it: `codemap watch index.html`."""

    FILES = {
        "site/index.html": """
            <!doctype html>
            <html>
            <head>
              <meta charset="utf-8">
              <title>Café</title>
              <link rel="stylesheet" href="look.css">
            </head>
            <body>
              <button id="add" onclick="bump()">More</button> <button id="slow">Slow</button> <p id="n">0</p>
              <script src="first.js"></script>
              <script src="js/second.js"></script>
              <script>
                var greeting = "it's </b> fine";
                function greet(who) {
                  return 'hé ' + who;
                }
              </script>
              <script type="module">
                import { slowly } from './js/third.js';
                document.getElementById('slow').addEventListener('click', async () => { show(await slowly(greet('Ana'))); });
              </script>
              <script type="application/json">{"function": "x() {}"}</script>
            </body>
            </html>
            """,
        "site/look.css": "p { color: green }",
        "site/first.js": """
            'use strict';
            var count = 0;
            function bump() {
              count++;
              show(count);
            }
            function strict() { return this === undefined; }
            """,
        "site/js/second.js": """
            const show = (n) => { document.getElementById('n').textContent = n; };
            function sloppy() { return this !== undefined; }
            """,
        "site/js/third.js": """
            export async function slowly(what) {
              await new Promise((r) => setTimeout(r, 5));
              return shout(what);
            }
            const shout = (s) => s.toUpperCase();
            """,
        "secret.txt": "not part of the site",
    }

    def test_followed(self):
        port, got = free_port(), {}

        def act(b):
            b.click("#add")
            self.assertTrue(b.reads("#n", "1"))
            got["same"] = b.run('return strict() && sloppy() && greeting === "it\'s </b> fine"')
            b.click("#slow")
            self.assertTrue(b.reads("#n", "HÉ ANA"))
            for path, code in (
                ("/look.css", 200),
                ("/nothing", 404),
                ("/..%2fsecret.txt", 404),
                ("/%2e%2e/secret.txt", 404),
            ):
                r = b.run(
                    "const x = new XMLHttpRequest(); x.open('GET', arguments[0], false); x.send(); return x.status",
                    path,
                )
                self.assertEqual(r, code, path)

        before = self.everything()
        out = self.watching(["site/index.html"], "http://localhost:%d/" % port, act, PORT=str(port))
        self.assertEqual(before, self.everything())
        self.assertTrue(got["same"], "a script behaves differently")
        out = re.sub(" +", " ", out)
        self.check(
            out, 'click "More" ──▶ bump()', "bump() ──▶ show() n=1", 'click "Slow" ──▶ greet() who="Ana"', 'click "Slow" ──▶ slowly()',
            "slowly() ──▶ shout()", 'click "Slow" ──▶ show()', "first.js:3", "index.html:14", "third.js:1", "third.js:5",
            without=("Couldn't follow", "couldn't be followed"),
        )  # fmt: skip


NEXT = {
    "package.json": '{"private": true, "scripts": {"dev": "next dev", "build": "next build"}}',
    "next.config.mjs": "export default { cacheComponents: true, generateBuildId: () => 'same' };\n",
    "app/layout.jsx": """
        export default function Layout({ children }) {
          return <html lang="en"><head><title>Shop</title></head><body>{children}</body></html>
        }
        """,
    "app/page.jsx": """
        import Orders from './orders'

        async function loadTitle() {
          'use cache'
          return 'Shop'
        }

        export default async function Page() {
          return <section><h2>{await loadTitle()}</h2><Orders /></section>
        }
        """,
    "app/orders.jsx": """
        'use client'
        import { useState } from 'react'
        import { hello } from './actions'
        import { saveOrder } from './api'

        export default function Orders() {
          const [n, setN] = useState(0)

          async function add() {
            await saveOrder('tea')
            setN((old) => old + 1)
          }

          return (
            <main>
              <h1 id="title">Orders v1</h1>
              <button id="add" onClick={add}>Add</button>
              <button id="greet" onClick={async () => { document.getElementById('said').textContent = await hello('Ana') }}>Greet</button>
              <p id="n">{n}</p><p id="said"></p>
            </main>
          )
        }
        """,
    "app/api.js": """
        export async function saveOrder(what) {
          const res = await fetch('/api/orders', { method: 'POST', body: JSON.stringify({ what }) })
          return res.json()
        }
        """,
    "app/actions.js": """
        'use server'

        export async function hello(name) {
          return greeting(name)
        }

        function greeting(name) {
          return 'Hello ' + name
        }
        """,
    "app/api/orders/route.js": """
        import { DatabaseSync } from 'node:sqlite'

        const db = new DatabaseSync(':memory:')
        db.exec('create table orders(id integer primary key, what text)')

        export async function POST(req) {
          const body = await req.json()
          return Response.json({ id: insertOrder(body.what) })
        }

        function insertOrder(what) {
          return Number(db.prepare('insert into orders(what) values (?)').run(what).lastInsertRowid)
        }
        """,
}


@in_browser
class NextJs(BrowserTest):
    """Experimental. One program is both the server and what makes the page."""

    FILES = NEXT

    def setUp(self):
        super().setUp()  # Next wants its packages inside the project, not behind a link
        os.unlink(os.path.join(self.dir, "node_modules"))
        copy = ["cp", "-c", "-R"] if sys.platform == "darwin" else ["cp", "--reflink=auto", "-R"]
        subprocess.run([*copy, PACKAGES, os.path.join(self.dir, "node_modules")], check=True)

    def mine(self):
        return {k: v for k, v in self.everything().items() if k.split(os.sep)[0] not in (".next", "node_modules")}

    def react_starts(self, b):
        """Next sends a finished page first, and its buttons do nothing until React has started in the browser. That's so
        without codemap too: tests/browser/compare.py counts clicks before and after, with and without it."""
        started = "Object.keys(document.querySelector('#add') || {}).some((k) => k.startsWith('__reactProps'))"
        self.assertTrue(b.until(started), "React never started")

    def dev(self, *args, env=None, sabotage=None):
        port, before = free_port(), self.mine()

        def act(b):
            self.react_starts(b)
            b.click("#add")
            self.assertTrue(b.reads("#n", "1"), "clicking did nothing")
            b.click("#greet")
            self.assertTrue(b.reads("#said", "Hello Ana"))
            b.run("window.stayed = true")
            path = os.path.join(self.dir, "app", "orders.jsx")
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            for v in range(2, 9):
                save_whole(path, text.replace("Orders v1", "Orders v%d" % v))
                time.sleep(0.05)
            self.assertTrue(b.reads("#title", "Orders v8"), "an edit never reached the page")
            self.assertTrue(b.run("return window.stayed === true"), "the page was loaded again")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)

        command = ["node", "node_modules/next/dist/bin/next", "dev", "-p", str(port), *args]
        out = self.watching(command, "http://localhost:%d/" % port, act, NEXT_TELEMETRY_DISABLED="1", **(env or {}))
        after = self.mine()
        for made in ("next-env.d.ts", "AGENTS.md", "CLAUDE.md"):  # Next.js makes these by itself
            after.pop(made, None)
        self.assertEqual(before, after, "a project file changed")
        return out

    def followed(self, *args):
        out = self.dev(*args)
        steps = [r"in page /", r'1\. click "Add"', r"2\. add\(\) app/orders\.jsx:9", r'3\. saveOrder\(\) what="tea" app/api\.js:1',
                 r"then in next", r"4\. answers POST /api/orders", r"5\. POST\(\).*route\.js:6", r'6\. insertOrder\(\) what="tea"']  # fmt: skip
        self.assertRegex(self.trip(out, "orders"), r"[^\n]*\n ?".join(steps))
        self.check(out, "hello()", "greeting()", "Page()", "loadTitle()", without=("Couldn't follow",))

    def test_build(self):
        """What `next build` makes is the same with and without codemap, apart from what differs every time anyway."""
        env = dict(os.environ, PYTHONPATH=HOME, NEXT_TELEMETRY_DISABLED="1", XDG_CACHE_HOME=self.cache)
        env["NEXT_SERVER_ACTIONS_ENCRYPTION_KEY"] = "MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTIzNDU2Nzg5MDE="

        def built(*before):
            shutil.rmtree(os.path.join(self.dir, ".next"), True)
            command = [*before, "npm", "run", "build"]
            r = subprocess.run(command, cwd=self.dir, env=env, capture_output=True, timeout=200)
            self.assertEqual(r.returncode, 0, r.stdout.decode() + r.stderr.decode())
            made = {k[6:]: v for k, v in self.everything().items() if k.startswith(".next" + os.sep)}
            return {k: v for k, v in made.items() if k.split(os.sep)[0] in ("static", "server")}

        plain, again, watched = built(), built(), built(sys.executable, "-m", "codemap", "watch", "--print")
        steady = {k for k in plain if plain[k] == again.get(k)}
        self.assertTrue({k for k in plain if k.startswith("static")} <= steady, "the scripts differ every time")
        self.assertGreater(len(steady), len(plain) * 0.8)
        self.assertEqual(set(plain), set(watched))
        self.assertEqual([k for k in steady if plain[k] != watched[k]], [])
        self.assertFalse([k for k, v in watched.items() if b"__cm" in v or b"codemap" in v])

    def left_behind(self, bundler):
        """Next keeps what it made in .next. Running it again without codemap must not bring any recording back."""
        self.followed(bundler)
        port, env = free_port(), dict(os.environ, NEXT_TELEMETRY_DISABLED="1")
        command = ["node", "node_modules/next/dist/bin/next", "dev", "-p", str(port), bundler]
        proc = subprocess.Popen(command, cwd=self.dir, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(proc.wait, 20)
        self.addCleanup(proc.terminate)
        at = "http://localhost:%d" % port
        for _ in range(100):
            try:
                with urllib.request.urlopen(at + "/", timeout=60) as r:
                    page = r.read().decode()
                break
            except OSError:
                time.sleep(0.1)
        scripts = set(re.findall(r'src="(/_next/[^"]+)"', page))
        self.assertTrue(scripts)
        for path in scripts:
            with urllib.request.urlopen(at + path.replace("&amp;", "&"), timeout=60) as r:
                page += r.read().decode()
        self.assertIn("Orders v", page)
        self.assertNotIn("__cm", page)
        self.assertNotIn("codemap", page)
        b = Browser()
        try:
            b.go(at)
            self.react_starts(b)
            b.click("#add")
            self.assertTrue(b.reads("#n", "1"))
        finally:
            b.close()

    def test_nothing_left_by_turbopack(self):
        self.left_behind("--turbopack")

    def test_nothing_left_by_webpack(self):
        self.left_behind("--webpack")

    def test_old_node(self):
        self.write("old.cjs", "require('module').registerHooks = undefined;")
        out = self.dev(env={"NODE_OPTIONS": '--require "%s"' % os.path.join(self.dir, "old.cjs")})
        self.check(
            out, "saveOrder()", "insertOrder()", without=("Couldn't follow",)
        )  # unlike Vite, this needs nothing new

    def test_our_part_throws(self):
        self.write("bad.cjs", """
            Object.defineProperty(globalThis, '__codemapNext', { set() { throw new Error('no thanks'); }, configurable: true });
            """)  # fmt: skip
        out = self.dev(env={"NODE_OPTIONS": '--require "%s"' % os.path.join(self.dir, "bad.cjs")})
        self.check(out, "Couldn't follow the browser part: no thanks", without=("saveOrder()",))

    def test_settings_moved(self):
        self.write("moved.cjs", """
            const fs = require('fs'), read = fs.readFileSync;
            fs.readFileSync = (p, ...r) => {
              const text = read(p, ...r);
              return /next.dist.server.config\\.js$/.test(String(p)) ? String(text).replaceAll('loadConfig(', 'readConfig(').replace('return loadConfig;', 'return readConfig;') : text;
            };
            """)  # fmt: skip
        out = self.dev(env={"NODE_OPTIONS": '--require "%s"' % os.path.join(self.dir, "moved.cjs")})
        self.check(out, "Couldn't follow the browser part: this version of Next.js", without=("saveOrder()",))


@in_browser
class WhenItCannot(BrowserTest):
    """Vite and Node change. When the browser part can't be followed, the app has to work anyway, and codemap says so."""

    def still_works(self, sabotage="", args=(), says=(), without=()):
        for name, text in REACT.items():
            self.write(name, text)
        self.write("sabotage.cjs", "const Module = require('module');\n" + sabotage)
        api, port = free_port(), free_port()

        def act(b):
            b.click("#add")
            self.assertTrue(b.reads("#n", "1"), "clicking did nothing")

        out = self.watching(
            ["node", "api.cjs", "+", *VITE, "--port", str(port), *args], "http://localhost:%d/" % port, act,
            API_PORT=str(api), NODE_OPTIONS='--require "%s"' % os.path.join(self.dir, "sabotage.cjs"),
        )  # fmt: skip
        self.check(out, "insertOrder()", *says, without=without)  # the server is followed either way

    def test_old_node(self):
        self.still_works(
            "Module.registerHooks = undefined;", says=["Couldn't follow the browser part: it needs Node 22.15"]
        )

    def test_settings_read_another_way(self):
        self.still_works(args=["--configLoader", "runner"], says=["Couldn't follow the browser part: its settings"])

    def test_our_part_does_not_load(self):
        self.still_works(
            "const load = Module._load;\n"
            "Module._load = function (n, ...r) { if (/browser_vite/.test(n)) throw new Error('changed'); return load.call(this, n, ...r); };",
            says=["Couldn't follow the browser part: changed"],
        )

    def test_a_hook_that_throws(self):
        self.still_works(
            "Object.defineProperty(globalThis, '__codemapSettings', { set() { throw new Error('no thanks'); }, configurable: true });",
            says=["Couldn't follow the browser part: no thanks"],
        )

    def test_every_script_fails(self):
        self.still_works(
            "Module.SourceMap = class { constructor() { throw new Error('changed'); } };",
            says=["couldn't be followed", "src/App.tsx"], without=["saveOrder()"],
        )  # fmt: skip

    def test_scripts_we_get_wrong(self):
        """If the page's own part is missing, scripts that already have recording in them must not mind."""
        self.still_works(
            "const fs = require('fs'), read = fs.readFileSync;\n"
            "fs.readFileSync = (p, ...r) => (/browser_page\\.js$/.test(String(p)) ? 'throw new Error(\"broken\")' : read(p, ...r));",
            without=["saveOrder()"],
        )

    def test_hooks_given_nonsense(self):
        self.write(
            "try.cjs",
            """
            const { plugin } = require(process.argv[2]), said = [];
            const p = plugin({ to: 'http://127.0.0.1:1/page/x', root: '/x/', mine: () => true, trouble: (e) => said.push(e), skip: (f) => said.push(f), attached() {}, request: (a, b, next) => next() });
            (async () => {
              for (const f of [p.config, p.configResolved, p.configureServer, p.resolveId, p.load, p.transformIndexHtml.handler, p.transform])
                for (const given of [[], [null], [{}], [1, 2, 3], ['code', '/x/a.ts'], [null, '/x/a.ts?vue', null]])
                  if ((await f.apply(undefined, given)) instanceof Error) process.exit(1);
              console.log('fine', said.length > 0);
            })();
            """,
        )
        recorder = os.path.join(HOME, "codemap", "recorders", "browser_vite.cjs")
        r = subprocess.run(["node", "try.cjs", recorder], cwd=self.dir, capture_output=True, timeout=30)
        self.assertEqual(r.stdout.decode().strip(), "fine true", r.stderr.decode())


@in_browser
class Builds(BrowserTest):
    """Only the dev server is recorded. What gets built for real users is the same, byte for byte."""

    def built(self, *command):
        out = os.path.join(self.dir, "dist")
        shutil.rmtree(out, True)
        env = dict(os.environ, PYTHONPATH=HOME, XDG_CACHE_HOME=self.cache, PYTHONIOENCODING="utf-8")
        r = subprocess.run(command, cwd=self.dir, env=env, capture_output=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout.decode() + r.stderr.decode())
        everything = self.everything()
        made = {k: v for k, v in everything.items() if k.startswith("dist")}
        self.assertGreater(len(made), 1)
        return made, {k: v for k, v in everything.items() if k not in made}

    def test_vite_build(self):
        for name, text in dict(
            REACT, **{"package.json": '{"type": "module", "scripts": {"build": "vite build"}}'}
        ).items():
            self.write(name, text)
        plain = self.built("npm", "run", "build")
        self.assertEqual(plain, self.built("npm", "run", "build"), "building twice gives different results by itself")
        watch = [sys.executable, "-m", "codemap", "watch", "--print"]
        self.assertEqual(plain, self.built(*watch, "npm", "run", "build"))
        self.assertEqual(plain, self.built(*watch, *VITE, "build"))
        self.assertNotIn(b"codemap", b"".join(plain[0].values()))


class NodeBody(ProjectTest):
    """A server reads what it was sent in a callback that Node runs later. That still belongs to the request."""

    FILES = {
        "server.js": """
            const http = require('http');
            const save = (text) => text.length;
            const server = http.createServer((req, res) => {
              const seen = () => {};
              req.on('data', seen);
              req.removeListener('data', seen);
              if (req.listenerCount('data')) throw new Error('listener still there');
              let text = '';
              req.on('data', (c) => { text += c; }).on('end', () => res.end(String(save(text))));
            });
            server.listen(0, '127.0.0.1', () => {
              const ask = http.request({ port: server.address().port, host: '127.0.0.1', path: '/save', method: 'POST' }, (res) => {
                res.on('data', (c) => console.log('answer ' + c)).on('end', () => server.close());
              });
              ask.end('hello');
            });
            """
    }

    @needs("node", windows=True)
    def test_watch(self):
        out = self.codemap("watch", "--print", "--all", "node", "server.js")
        self.check(out, "answer 5", "server() ──▶ on 'end'", "on 'end' ──▶ save()", without=("still there",))


class OldScripts(ProjectTest):
    """In Node 22.15 to 22.22.2 (and some 23, 24 and 25), `require` loses its cache in an imported script when anyone listens in."""

    FILES = {
        "old.cjs": """
            #!/usr/bin/env node
            'use strict';
            const had = delete require.cache[__filename];
            exports.go = function go() { return had && this === undefined ? 'fine' : 'changed'; };
            exports.strict = (function () { return this === undefined; })();
            """,
        "main.mjs": """
            import { go, strict } from './old.cjs';
            const f = go;
            console.log('answer', f(), strict);
            """,
    }

    @needs("node", windows=True)
    def test_watch(self):
        before = self.everything()
        out = self.codemap("watch", "--print", "--all", "node", "main.mjs")
        self.check(out, "answer fine true", "go()")
        self.assertEqual(before, self.everything())


class FromPages(unittest.TestCase):
    """What a page sends can't be trusted: anything that runs in it can send things, too."""

    def setUp(self):
        self.pages = Pages(os.path.join(HOME, "codemap"))
        self.path = self.pages.path()

    def send(self, *events, path=None, host="127.0.0.1:4318", page="abc", size=None):
        body = json.dumps([page, list(events)]).encode()
        size = str(len(body)) if size is None else size
        return self.pages.take(self.path if path is None else path, host, size, lambda n: body[:n])

    def got(self):
        return [m for _, _, _, m in self.pages.ready()]

    FN = ["fn", 0, "cli.py", 3, "go()"]
    CALL = ["step", "calls", 1, 0, None, -1, 5.0, ""]

    def test_only_this_run_and_this_computer(self):
        self.assertEqual(self.send(self.FN, path="/page/wrong"), 403)
        self.assertEqual(self.send(self.FN, path="/page/é"), 403)
        self.assertEqual(self.send(self.FN, host="evil.example:4318"), 403)
        self.assertEqual(self.send(self.FN, host=None), 403)
        self.assertEqual(self.send(self.FN, size="999999999"), 413)
        self.assertEqual(self.send(self.FN, size="-1"), 403)
        self.assertEqual(self.send(self.FN, page="../x"), 400)
        self.assertEqual(self.got(), [])
        self.assertEqual(self.send(self.FN, self.CALL), 204)
        self.assertEqual([m[0] for m in self.got()], ["fn", "step"])

    def test_the_same_batch_twice(self):
        """When a page is left, what was on its way is sent again. It must not count twice, whichever arrives."""
        for page, batch, new in (("abc", 1, 2), ("abc", 1, 0), ("abc", 2, 2), ("abc", 1, 0), ("def", 1, 2)):
            body = json.dumps([page, [self.FN, self.CALL], batch]).encode()
            self.assertEqual(self.pages.take(self.path, "localhost", str(len(body)), lambda n, b=body: b[:n]), 204)
            self.assertEqual(len(self.got()), new)
        for wrong in ([1, 2], ["1"], [None], [True], [[1]]):
            body = json.dumps(["abc", [self.FN], *wrong]).encode()
            self.assertEqual(self.pages.take(self.path, "localhost", str(len(body)), lambda n, b=body: b[:n]), 400)

    def test_nonsense_is_dropped(self):
        bad = [
            ["fn", 1, "../setup.py", 3, "x"], ["fn", 1, "/etc/passwd", 3, "x"], ["fn", 1, "nothing.py", 3, "x"],
            ["fn", 1, "cli.py", "3", "x"], ["fn", True, "cli.py", 3, "x"], ["fn", 10**30, "cli.py", 3, "x"],
            ["step", "calls", 1, 7, None, -1, 5.0, ""], ["step", "explodes", 1, 0, None, -1, 5.0, ""],
            ["step", "calls", 1, 0, None, -1, float("nan"), 5], ["step", "calls", None, 0, None, -1, 5.0, ""],
            ["sql", 1, 0, "SQLite", "", "drop table x", [], 5.0, 1], ["listen", 80], ["launch", 0], ["memory", 0, 1, 1, 1, 1],
            ["browser", "off", "x"], ["keep", 1, 0, "saves", "Postgres", "x", "y", 5.0, 1],
            ["out", 1, 0, "localhost", 99999999, "GET /", 5.0], [], 5, None, "x", {}, [[]],
        ]  # fmt: skip
        self.assertEqual(self.send(self.FN, *bad), 204)
        self.assertEqual(len(self.got()), 1)
        self.assertEqual(self.pages.take(self.path, "localhost", "4", lambda n: b"\xff\xfe[["), 400)
        self.assertEqual(self.pages.take(self.path, "localhost", "90000", lambda n: b"[" * 90000), 400)

    def test_no_control_codes_reach_the_terminal(self):
        self.send(["fn", 0, "cli.py", 3, "\x1b[2Jgo"], self.CALL[:-1] + ["\x1b]0;owned\x07"], ["hello", "/\x1b[31m"])
        self.assertNotIn("\x1b", json.dumps(self.got(), ensure_ascii=False))
        self.assertNotIn("\x1b", self.pages.pages["abc"]["name"])

    def test_times_cannot_come_from_the_future(self):
        self.send(self.FN, self.CALL[:6] + [9e99, ""])
        self.assertLessEqual(self.got()[1][6], time.time())

    def test_over_http(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        feed = LiveFeed(folder, os.path.join(HOME, "codemap"))
        feed.listen()
        self.addCleanup(feed.server.server_close)
        self.addCleanup(feed.server.shutdown)
        at = "http://127.0.0.1:%d" % feed.otel_port
        body = json.dumps(["abc", [["hello", "/shop"], self.FN, self.CALL]]).encode()
        with urllib.request.urlopen(at + feed.pages.path(), body) as r:
            self.assertEqual(r.status, 204)
        with self.assertRaises(urllib.error.HTTPError) as wrong:
            urllib.request.urlopen(at + "/page/guess", body)
        wrong.exception.close()
        self.assertEqual(wrong.exception.code, 403)
        feed.poll()
        self.assertEqual([s.call.info for s in feed.steps], [("cli.py", 3, "go()")])


if __name__ == "__main__":
    unittest.main()
