"""Reading code without running it: the maps, trees and summaries."""

import os
import subprocess
import unittest
from unittest import mock

from codemap.live.feed import LiveFeed
from codemap.live.sql import read_sql
from codemap.project import Project
from codemap.starting import in_words, start_commands
from codemap.window import launch_script

from .helpers import ProjectTest


class Views(ProjectTest):
    FILES = {
        "app.py": """
            from store import save_order
            def price(qty):
                return qty * 10
            def create(who, qty):
                return save_order(who, price(qty))
            if __name__ == "__main__":
                create("ana", 3)
            """,
        "store.py": """
            def save_order(who, total):
                return 1
            """,
    }

    def test_every_view_draws(self):
        views = ["map"], ["files"], ["graph", "--print"], ["focus", "store.py"], ["graph", "--print", "create"]
        for args in views:
            self.check(self.codemap(*args), "store.py")
        self.check(self.codemap("flow", "create"), "save_order")

    def test_one_file_still_gets_a_map(self):
        os.remove(os.path.join(self.dir, "store.py"))
        self.check(self.codemap("graph", "--print"), "price()")

    def test_other_languages(self):
        self.write("shop.h", "class SHOP_API Shop { public: void open(); };\n")
        self.write("shop.cpp", '#include "shop.h"\nstatic int lamp() { return 1; }\nvoid Shop::open() { lamp(); }\n')
        self.write("Pair.java", "record Pair(int a, int b) { int sum() { return a + b; } }\n")
        p = Project(self.dir)
        names = {fn.title for f in p.files.values() for fn in f.fns}
        self.assertLessEqual({"Shop.open()", "lamp()", "Pair.sum()"}, names)
        self.assertNotIn("Pair.Pair()", names)
        lamp = next(fn for fn in p.files["shop.cpp"].fns if fn.name == "lamp")
        self.assertEqual(["Shop.open()"], [caller.title for caller, *_ in lamp.inn])


class Starting(ProjectTest):
    def found(self):
        return [in_words(d, w) for d, w, _ in start_commands(Project(self.dir))]

    def test_web_projects(self):
        self.write("ui/package.json", '{"scripts": {"dev": "vite", "build": "vite build"}}')
        self.write("ui/x.js", "let a = 1;")
        self.write("api.py", "from fastapi import FastAPI\napp = FastAPI()\n")
        self.assertIn("@ui npm run dev", self.found())
        self.assertIn("python -m uvicorn api:app", self.found())

    def test_built_projects(self):
        self.write("main.c", "int main(void) { return 0; }\n")
        self.assertEqual(["main.c"], self.found())
        self.write("Makefile", "OUT = server\n$(OUT): main.o\n\t$(CC) -o $@ $^\n%.o: %.c\n\t$(CC) -c $<\n")
        self.assertEqual(["make then ./server"], self.found())
        self.write(
            "CMakeLists.txt",
            "project(shop)\nadd_executable(${PROJECT_NAME} main.c)\nadd_executable(shop_test main.c)\n",
        )
        self.assertEqual(["cmake -S . -B build then cmake --build build -j4 then ./build/shop"], self.found())


class Pieces(unittest.TestCase):
    def test_reads_sql(self):
        for sql, want in (
            ("insert into users(name, password) values ('ana', 'x')", ("saves", "users", "name='ana', password=•••")),
            ("UPDATE users SET name=$1 WHERE id = $2", ("changes", "users", "name=…  where id = …")),
            ("select * from \"orders\" o where o.who = 'ana'", ("reads", "orders", "where who = 'ana'")),
            ("delete from carts where id=3", ("deletes", "carts", "where id = 3")),
        ):
            self.assertEqual(read_sql(sql)[0], want)

    def test_starts_without_looking_anything_up(self):
        """Python's HTTP server asks for this computer's name, and on some Macs the answer takes 35 seconds."""
        feed = LiveFeed("")
        with mock.patch("socket.getfqdn", side_effect=AssertionError("looked up a name")):
            feed.listen()
        self.addCleanup(feed.server.server_close)
        self.addCleanup(feed.server.shutdown)
        self.assertGreater(feed.otel_port, 0)

    @unittest.skipIf(os.name == "nt", "shell script")
    def test_window_script(self):
        path = launch_script(["echo", 'it\'s a "test"'], False)
        out = subprocess.run(["sh", path], capture_output=True, text=True).stdout
        self.assertIn('it\'s a "test"', out)
        self.assertFalse(os.path.exists(path))
