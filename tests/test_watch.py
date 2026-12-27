"""Running code that needs no build: Python, Node, Ruby and PHP."""

from .helpers import ProjectTest, needs


class Python(ProjectTest):
    FILES = {
        "app.py": """
            import asyncio
            from store import save_order
            def price(qty):
                return qty * 10
            def create(who, qty):
                return save_order(who, price(qty), password="hunter2")
            def numbers():
                yield 1
                yield 2
            def broken():
                raise ValueError("no")
            async def fetch(n):
                await asyncio.sleep(0)
                return n * 2
            def busy(n):
                return n
            if __name__ == "__main__":
                print("order", create("ana", 3), list(numbers()), asyncio.run(fetch(4)))
                try:
                    broken()
                except ValueError:
                    pass
                for i in range(5000):
                    busy(i)
            """,
        "store.py": """
            import sqlite3
            def save_order(who, total, password):
                db = sqlite3.connect("shop.db")
                db.execute("create table if not exists orders(who, total, password)")
                cur = db.execute("insert into orders(who, total, password) values(?,?,?)", (who, total, password))
                db.commit()
                db.close()
                return cur.lastrowid
            """,
    }

    def test_trace(self):
        self.check(self.codemap("trace", "app.py"), "create()", "price()", "save_order()")

    def test_watch(self):
        out = self.codemap("watch", "--print", "--all", "app.py")
        self.check(
            out,
            "order 1 [1, 2] 8",
            "who='ana', qty=3",
            "SQLite shop.db",
            "total=30",
            "fetch()  n=4",
            without=["hunter2"],
        )
        self.check(out, "yields 1", "yields 2", "raised an error")


class Node(ProjectTest):
    FILES = {
        "web.js": """
            const http = require('http');
            const { tidy } = require('./tidy');
            const greet = (who) => 'hi ' + tidy(who);
            async function main() {
              const server = http.createServer((req, res) => res.end(greet(' Ana ')));
              await new Promise((done) => server.listen(0, '127.0.0.1', done));
              const reply = await fetch('http://127.0.0.1:' + server.address().port + '/hello');
              console.log(await reply.text());
              server.close();
            }
            main();
            """,
        "tidy.js": "exports.tidy = (s) => s.trim();\n",
    }

    @needs("node", windows=True)
    def test_watch(self):
        self.check(self.codemap("watch", "--print", "node", "web.js"), "hi Ana", "greet()", "tidy()")


class Ruby(ProjectTest):
    FILES = {"app.rb": 'def greet(who)\n  "hi " + who.strip\nend\nputs greet(" Ana ")\n'}

    @needs("ruby")
    def test_watch(self):
        self.check(self.codemap("watch", "--print", "ruby", "app.rb"), "hi Ana", "greet")

    @needs("ruby")
    def test_never_runs_the_programs_own_methods(self):
        self.write("nosy.rb", """
            class Touchy
              %w[to_s inspect name class nil? respond_to? ==].each { |m| define_method(m) { |*a| puts "TOUCHED #{m}"; nil } }
              def self.to_s; puts "TOUCHED class to_s"; "x"; end
              def self.name; puts "TOUCHED class name"; "x"; end
              def self.inspect; puts "TOUCHED class inspect"; "x"; end
              def self.make; new; end
              def go(password, map); 1; end
            end
            def take(it, password); it; end
            t = Touchy.make
            def t.only; 2; end
            t.only
            t.go("hunter2", { t => t })
            take(t, t)
            puts "finished"
            """)  # fmt: skip
        before = self.everything()
        out = self.codemap("watch", "--print", "ruby", "nosy.rb")
        self.assertEqual(before, self.everything())
        self.check(out, "finished", "Touchy.make()", "Touchy.go()", "password=•••", without=["TOUCHED", "hunter2"])


class Php(ProjectTest):
    FILES = {
        "app.php": """
            #!/usr/bin/env php
            <?php
            declare(strict_types=1);
            require __DIR__ . '/lib/cart.php';
            function save(Cart $c, string $password): string { return basename(__FILE__) . __LINE__; }
            $c = new Cart();
            $c->add('tea', 3);
            echo $c->total(), ' ', save($c, 'hunter2'), "\\n";
            """,
        "lib/cart.php": """
            <?php
            class Cart {
                private array $items = [];
                public function add(string $name, int $price): static { $this->items[$name] = $price; return $this; }
                public function total(): int { return array_sum($this->items); }
            }
            """,
    }

    @needs("php")
    def test_watch(self):
        out = self.codemap("watch", "--print", "app.php")
        self.check(out, "3 app.php5", 'name="tea", price=3', "save()  c=Cart, password=•••", without=["hunter2"])
