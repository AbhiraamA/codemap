"""Follows web pages in a real browser. Needs: npm ci --prefix tests/browser, and chromedriver or another driver."""

import json
import os
import re
import shutil
import signal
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


class BrowserTest(ProjectTest):
    def setUp(self):
        super().setUp()
        if os.path.isdir(PACKAGES) and not os.path.lexists(os.path.join(self.dir, "node_modules")):
            os.symlink(PACKAGES, os.path.join(self.dir, "node_modules"))

    def watching(self, command, url, act, wait="#add", **env):
        """Runs codemap on this command, does something in a browser, stops it, and gives back what codemap said."""
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=HOME, XDG_CACHE_HOME=self.cache, **env)
        proc = subprocess.Popen(
            [sys.executable, "-m", "codemap", "--debug", "--width", "140", "watch", "--print", *command],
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
