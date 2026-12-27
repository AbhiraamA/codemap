"""Programs that are built first. Each has bugs planted in it, and none of their files may change."""

from codemap.compiled import c, go, insert, java, rust
from codemap.compiled.problems import ProblemReader

from .helpers import ProjectTest, needs


class C(ProjectTest):
    FILES = {
        "main.c": """
            #include <stdlib.h>
            #include <limits.h>
            #include <stdio.h>
            #include "util.h"
            struct user { int id; };
            static struct user *open_user(int id, const char *password) {
              struct user *u = malloc(sizeof *u);
              u->id = id;
              return u;
            }
            static void close_user(struct user *u) { free(u); }
            static int stale(struct user *u) { return u->id; }
            static int grow(int n) { return n + 1; }
            int main(void) {
              struct user *u = open_user(7, "hunter2");
              close_user(u);
              printf("%d %d\\n", stale(u) != 1, grow(INT_MAX) != 1);
              make_note(100);
              return 0;
            }
            """,
        "util.h": "void make_note(int size);\n",
        "util.c": '#include <stdlib.h>\n#include "util.h"\nvoid make_note(int size) { char *p = malloc(size); if (p) p[0] = 0; }\n',
        "Makefile": "app: main.o util.o\n\t$(CC) -o $@ $^\n",
    }

    def look(self, *command):
        before = self.everything()
        out = self.codemap("watch", "--print", *command)
        self.assertEqual(before, self.everything())
        self.check(out, "1 1", "open_user()  id=7, password=•••", "make_note()  size=100", without=["hunter2"])
        return out

    @needs("cc")
    def test_one_file(self):
        out = self.look("main.c")
        if "Memory checks are on" in out:
            self.check(out, "Reads memory after it was freed", "stale()   main.c:12", "close_user()   main.c:11")
            self.check(out, "Number too big for its type: 2147483647 + 1 doesn't fit in int")

    @needs("cc", "make")
    def test_make_without_checks(self):
        self.check(
            self.look("--no-checks", "make", "then", "./app"), "Recording 6 functions.", without=["Problems found"]
        )

    @needs("c++")
    def test_cpp(self):
        self.write("t.cpp", """
            #include <stdexcept>
            #include <string>
            #include <thread>
            #define TWICE(x) do { x; x; } while (0)
            constexpr int four() { return 4; }
            template <class T> T same(const T& t) { return t; }
            struct Shop {
              Shop(int size) : size_{size} {}
              int open(const std::string& who) const { if (who.empty()) throw std::runtime_error("nobody"); return size_; }
              int size_;
            };
            void work(int n) { same(n); }
            int main() {
              Shop s(four());
              TWICE(s.open("ana"));
              try { s.open(""); } catch (const std::exception&) {}
              std::thread t(work, 3);
              t.join();
              return s.open("bo") - 4;
            }
            """)  # fmt: skip
        out = self.codemap("watch", "--print", "t.cpp")
        self.check(
            out,
            'who="ana"',
            "Shop.Shop()  size=4",
            "work()  n=3",
            "same()  t=3",
            "Exit code 0" if "printed" in out else "main()",
        )

    @needs("c++")
    def test_threads_that_allocate_first(self):
        """On a Mac, a new thread's first allocation used to send the recorder round in circles until it crashed."""
        self.write("t.cpp", """
            #include <cstdio>
            #include <string>
            #include <thread>
            #include <vector>
            static int fill(int n) { std::vector<std::string> v(n, std::string(100, 'x')); return (int)v.size(); }
            int main() {
              std::vector<std::thread> all;
              int got[8] = {0};
              for (int i = 0; i < 8; i++) all.emplace_back([i, &got] { std::string s(200, 'y'); got[i] = fill(i) + (int)s.size(); });
              int sum = 0;
              for (int i = 0; i < 8; i++) { all[i].join(); sum += got[i]; }
              std::printf("sum %d\\n", sum);
            }
            """)  # fmt: skip
        before = self.everything()
        out = self.codemap("watch", "--print", "t.cpp")
        self.assertEqual(before, self.everything())
        self.check(out, "sum 1628", "fill()  n=7", without=["crashed"])

    @needs("c++")
    def test_races(self):
        self.write("r.cpp", """
            #include <cstdio>
            #include <thread>
            static int hits;
            static void visit(int n) { for (int i = 0; i < n; i++) hits++; }
            int main() { std::thread a(visit, 1000), b(visit, 1000); a.join(); b.join(); std::puts("done"); }
            """)  # fmt: skip
        out = self.codemap("watch", "--print", "--races", "r.cpp")
        self.check(out, "done", "visit()")
        if "Thread checks are on" in out:
            self.check(out, "Two threads use the same memory at the same time")


class Rust(ProjectTest):
    FILES = {
        "Cargo.toml": '[package]\nname = "shop"\nversion = "0.1.0"\nedition = "2021"\n',
        "src/main.rs": """
            mod cart;
            #[derive(Debug)]
            struct User { name: String, password: String }
            const fn limit() -> usize { 3 }
            fn sign_in(user: User) -> usize { user.name.len() + user.password.len() }
            async fn later(n: u32) -> Result<u32, String> { if n > 9 { return Err("big".into()); } Ok(n) }
            fn main() {
                let mut c = cart::Cart::new(limit());
                c.add("tea", vec![1, 2, 3, 4]);
                println!("{} {}", c.items.len(), sign_in(User { name: "ana".into(), password: "hunter2".into() }));
                let mut f = Box::pin(later(5));
                let _ = f.as_mut().poll(&mut std::task::Context::from_waker(std::task::Waker::noop()));
                let i = c.items.len() + 5;
                println!("{}", pick(&c.items, i));
            }
            fn pick(items: &[u32], i: usize) -> u32 { items[i] }
            use std::future::Future;
            """,
        "src/cart.rs": """
            pub struct Cart { pub items: Vec<u32>, max: usize }
            impl Cart {
                pub fn new(max: usize) -> Self { Cart { items: vec![], max } }
                pub fn add(&mut self, name: &str, more: Vec<u32>) { if name.len() <= self.max { self.items.extend(more) } }
            }
            """,
    }  # fmt: skip

    @needs("cargo")
    def test_cargo_run(self):
        before = self.everything()
        out = self.codemap("watch", "--print", "cargo", "run")
        self.assertEqual(before, self.everything())
        self.check(
            out,
            'name="tea", more=[1, 2, 3, … 4 in all]',
            'User { name: "ana", password: •••',
            "later()  n=5",
            without=["hunter2"],
        )
        self.check(out, "Stopped: index out of bounds", "pick()   src/main.rs:", "STILL HELD")


class Go(ProjectTest):
    FILES = {
        "go.mod": "module example.com/shop\n\ngo 1.21\n",
        "main.go": """
            package main

            import (
            	"fmt"
            	"sync"
            )

            type User struct{ Name, Password string }

            var hits int

            func signIn(u User) bool { return u.Password != "" }
            func visit(wg *sync.WaitGroup) { defer wg.Done(); hits++ }
            func safe() (err error) {
            	defer func() { err = fmt.Errorf("saved %v", recover()) }()
            	panic("ouch")
            }

            func main() {
            	fmt.Println(signIn(User{"ana", "hunter2"}), safe())
            	var wg sync.WaitGroup
            	wg.Add(2)
            	go visit(&wg)
            	go visit(&wg)
            	wg.Wait()
            }
            """,
    }

    @needs("go")
    def test_go_run(self):
        before = self.everything()
        out = self.codemap("watch", "--print", "go", "run", ".")
        self.assertEqual(before, self.everything())
        self.check(out, "true saved ouch", 'User(Name="ana", Password=•••)', "visit()", without=["hunter2"])

    @needs("go", "cc")
    def test_races(self):
        out = self.codemap("watch", "--print", "--races", "main.go")
        self.check(out, "Two threads use the same memory at the same time", "visit()   main.go:13")
        self.assertEqual(1, out.count("Two threads use"), out)


class Java(ProjectTest):
    FILES = {
        "src/shop/Main.java": """
            package shop;
            public class Main {
                record Pair(int a, int b) { int sum() { return a + b; } }
                static class Base { Base(int n) {} }
                static class Item extends Base {
                    final String name;
                    Item(String name) { super(1); this.name = name; }
                }
                static int longest(Item i, String password) { return i.name.length(); }
                static int loop(int n) { while (true) { if (n > 3) return n; n++; } }
                public static void main(String[] args) {
                    System.out.println(longest(new Item("tea"), "hunter2") + loop(1) + new Pair(1, 2).sum() + Cart.size());
                    longest(null, "x");
                }
            }
            """,
        "src/shop/Cart.java": "package shop;\nclass Cart { static int size() { return 0; } }\n",
    }

    @needs("java", "javac")
    def test_one_file(self):
        before = self.everything()
        out = self.codemap("watch", "--print", "src/shop/Main.java")
        self.assertEqual(before, self.everything())
        self.check(
            out, "10", 'Item.Item()  name="tea"', "password=•••", "Cart.size()", without=["hunter2", "Not recorded"]
        )
        self.check(out, "Stopped: NullPointerException")


class Inserting(ProjectTest):
    def rewrite(self, language, text):
        return insert.Inserter().rewrite(language, "x", text)

    def test_lines_never_move(self):
        for language, text in (
            (
                c,
                "int a(int n)\n{\n  return n;\n}\n/* int no() { */\n#define X(a) int a() { return 1; }\nint b(void) { return a(1); }\n",
            ),
            (rust, "fn a<T: Fn(u8) -> u8>(f: T) {\n}\nmacro_rules! m { () => { fn no() {} } }\nasync fn b() {\n}\n"),
            (go, "package x\n\nfunc a(b, c int) (d int) {\n\treturn\n}\n"),
            (java, "class A {\n  A(int a) {\n    this();\n  }\n}\n"),
        ):
            new = self.rewrite(language, text)
            self.assertNotEqual(text, new)
            self.assertEqual(text.count("\n"), new.count("\n"))
            self.assertEqual([], [n for n in ("no",) if '"no()"' in new])

    def test_c_parameters(self):
        pieces = [
            "const std::string& who",
            "int (*done)(int)",
            "char buf[16]",
            "unsigned int",
            "const Shop&",
            "int n = 3",
            "...",
        ]
        self.assertEqual(["who", "done", "buf", "n"], [n for n, _ in c.params(pieces)])


class Reports(ProjectTest):
    """Reports from the checks are mixed in with what the program prints."""

    def test_picks_them_out(self):
        reader, lines = (
            ProblemReader([]),
            [
                "hello",
                "=" * 65,
                "==1==ERROR: AddressSanitizer: attempting double-free on 0x1",
                "    #0 0x1 in free x.c:1",
            ],
        )
        lines += [
            "SUMMARY: AddressSanitizer: double-free x.c:1 in free",
            "Shadow bytes around the buggy address:",
            "  0x1: fa fa fa",
            "bye",
        ]
        self.assertEqual(["hello", "bye"], [l for l in lines if not reader.heard(0, l)])
        self.assertEqual(["Frees the same memory twice"], [p.title for p in reader.new()])
