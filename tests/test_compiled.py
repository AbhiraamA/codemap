"""Programs that are built first. Each has bugs planted in it, and none of their files may change."""

import os
import shutil
import subprocess
import unittest.mock

from codemap.compiled import c, csharp, go, insert, java, kotlin, rust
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


class CSharp(ProjectTest):
    PROJECT = """
        <Project Sdk="Microsoft.NET.Sdk">
          <PropertyGroup>
            <OutputType>Exe</OutputType>
            <TargetFramework>net10.0</TargetFramework>
            <ImplicitUsings>enable</ImplicitUsings>
            <Nullable>enable</Nullable>
            <TreatWarningsAsErrors>true</TreatWarningsAsErrors>
          </PropertyGroup>
        </Project>
        """
    FILES = {
        "shop.csproj": PROJECT,
        "Program.cs": """
            using Shop;

            var cart = new Cart("ana", password: "hunter2");
            cart.Add(new Item("tea", 3));
            cart.Add(new Item("milk", 1));
            Console.WriteLine($"{cart.Total} {(cart.Total > 1 ? "}" : "{")} {string.Join(",", cart.Names())}");
            await cart.Save();
            await foreach (var n in cart.Stream(2)) Console.WriteLine(Tools.Half(n));
            Func<int, int> grow = n => { return Twice(n) + 1; };
            var hits = grow(4);
            Console.WriteLine($"{Tools.Try("42", out var parsed)} {parsed} {new Point(1, 2) + new Point(3, 4)}");
            Tools.Bump(ref hits, stackalloc int[] { 1, 2 });
            Console.WriteLine(hits);
            try { cart.Fail(); } catch (InvalidOperationException e) { Console.WriteLine(e.Message); }
            Tools.Longest(null!);

            static int Twice(int n) => n * 2;
            """,
        "Shop.cs": """
            namespace Shop;
            public record Item(string Name, int Price) { public override string ToString() => throw new Exception("looked"); }
            public readonly struct Point
            {
                readonly int x, y;
                public Point(int x, int y) { this.x = x; this.y = y; }
                public static Point operator +(Point a, Point b) => new(a.x + b.x, a.y + b.y);
                public override string ToString() => $"({x},{y})";
            }
            public class Cart
            {
                readonly List<Item> items = new();
                public Cart(string owner, string password) { }
                public int Total { get => items.Sum(i => i.Price); }
                public void Add(Item item) => items.Add(item);
                public IEnumerable<string> Names()
                {
                    foreach (var i in items)
                        yield return Clean(i.Name);
                }
                static string Clean(string s) => s.Trim();
                public async Task Save() => await Task.WhenAll(Write("a"), Write("b"));
                async Task<int> Write(string where)
                {
                    await Task.Delay(5);
                    return await Flush(where);
                }
                async ValueTask<int> Flush(string where) { await Task.Yield(); return where.Length; }
                public async IAsyncEnumerable<int> Stream(int n)
                {
                    for (int i = 0; i < n; i++) { await Task.Delay(1); yield return i * 10; }
                }
                public void Fail() => throw new InvalidOperationException("no");
            }
            static class Tools
            {
                public static int Half(int n) { return n / 2; }
                public static bool Try(string s, out int value) => int.TryParse(s, out value);
                public static void Bump(ref int n, ReadOnlySpan<int> by) { foreach (var b in by) n += b; }
                public static int Longest(string s) { return s.Length; }
            }
            """,
    }

    def setUp(self):
        super().setUp()
        quiet = {"DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1"}
        patch = unittest.mock.patch.dict(os.environ, quiet)
        patch.start()
        self.addCleanup(patch.stop)
        if shutil.which("dotnet"):  # aim at the .NET that's installed, so that nothing has to be downloaded
            major = (
                subprocess.run(["dotnet", "--version"], capture_output=True, cwd=self.dir).stdout.decode().split(".")[0]
            )
            self.write("shop.csproj", self.PROJECT.replace("net10.0", "net%s.0" % major))

    @needs("dotnet")
    def test_dotnet_run(self):
        before = self.everything()
        out = self.codemap("watch", "--print", "--all", "dotnet", "run")
        self.assertEqual(before, self.everything())
        self.check(out, "4 } tea,milk", "True 42 (4,6)", "12", "Exit code 134", without=["hunter2", "Not recorded"])
        self.check(out, 'Cart.Cart()  owner="ana", password=•••', "Cart.Add()  item=Item", 'yields "tea"', "yields 10")
        self.check(
            out, 'Tools.Try()  s="42", out value', "Tools.Bump()  ref n, by", "Cart.Fail() ╌╌▷ (top level)  raised"
        )
        # each step has the right parent, however the work was passed around
        self.check(
            out,
            'Cart.Write() ──▶ Cart.Flush()  where="b"',
            "Cart.Save() ──▶ Cart.Write()",
            "(top level) ──▶ Tools.Half()",
        )
        self.check(out, "block in (top level) ──▶ Twice()  n=4", "Cart.Names() ──▶ Cart.Clean()")
        self.check(out, "Stopped: NullReferenceException", "Tools.Longest()   Shop.cs:40")

    @needs("dotnet")
    def test_many_at_once(self):
        """Threads, tasks and loops that pass work around: nothing may be lost, or have the wrong parent."""
        self.write("Program.cs", """
            using System.Collections.Concurrent;
            class Load
            {
                static long sum;
                static int Leaf(int n) { return n + 1; }
                static void Work(int n) { Interlocked.Add(ref sum, Leaf(n)); }
                static async Task Request(int id) { await Task.WhenAll(Part(id), Part(id)); }
                static async Task Part(int id) { await Task.Delay(id % 3); Check(id); }
                static void Check(int id) { Interlocked.Increment(ref sum); }
                static async Task Main()
                {
                    Parallel.For(0, 20000, Work);
                    var all = Enumerable.Range(0, 20).Select(t => new Thread(() => { for (int i = 0; i < 500; i++) Work(i); })).ToList();
                    all.ForEach(t => t.Start());
                    all.ForEach(t => t.Join());
                    await Task.WhenAll(Enumerable.Range(0, 1000).Select(Request));
                    Console.WriteLine("sum " + sum);
                }
            }
            """)  # fmt: skip
        os.unlink(os.path.join(self.dir, "Shop.cs"))
        links = self.links("dotnet", "run", said="sum 202517000")
        self.assertEqual(30000, links[("Load.Work()", "Load.Leaf()")])
        self.assertEqual(2000, links[("Load.Request()", "Load.Part()")])
        self.assertEqual(2000, links[("Load.Part()", "Load.Check()")])
        self.assertEqual({"Load.Part()"}, {a for a, b in links if b == "Load.Check()"})

    @needs("dotnet")
    def test_give_way(self):
        """When the compiler turns down something we added, only that one function is left alone."""
        self.write(
            "Program.cs",
            """
            using Later = System.Threading.Tasks.Task<int>;
            Console.WriteLine(await Odd.Slow() + Odd.Fine(2));
            static class Odd
            {
                public static async Later Slow() => await Task.FromResult(2);
                public static int Fine(int n) => n;
            }
            """,
        )
        os.unlink(os.path.join(self.dir, "Shop.cs"))
        out = self.codemap("watch", "--print", "--all", "dotnet", "run")
        self.check(out, "  4", "Odd.Fine()  n=2", "Recording 2 functions", "didn't accept it there: Program.cs:5")


KOTLIN = {
    "src/main/kotlin/shop/Main.kt": """
        package shop

        import kotlinx.coroutines.*

        data class Item(val name: String) { override fun toString(): String = throw IllegalStateException("looked") }

        class Cart(val owner: String) {
            private val items = mutableListOf<Item>()
            init {
                println("made")
            }
            constructor(owner: String, password: String) : this(owner) {
                check(password.isNotEmpty())
            }
            fun add(item: Item) { items.add(item) }
            fun names() = items.map { it.name }
                .joinToString(",")
            fun pair(): Pair<String, Int> = Pair<String, Int>(owner, items.size)
            suspend fun save(): Int = coroutineScope {
                val a = async { write("a") }
                val b = async { write("b") }
                a.await() + b.await()
            }
            suspend fun write(where: String): Int { delay(5); return withContext(Dispatchers.IO) { flush(where) } }
            private suspend fun flush(where: String): Int { yield(); return where.measure() }
            companion object { fun open(name: String) = Cart(name, password = "hunter2") }
        }

        fun String.measure() = Sizes.size(this)
        fun broken(s: String?): Int = s!!.length

        fun main(args: Array<String>) = runBlocking {
            val cart = Cart.open("ana")
            cart.add(Item("tea"))
            cart.add(Item("milk"))
            println("${cart.names()} ${cart.pair().second} ${cart.save()} ${args.size}")
            broken(null)
            Unit
        }
        """,
    "src/main/java/shop/Sizes.java": """
        package shop;
        class Sizes { static int size(String s) { return s.length(); } }
        """,
}


class Kotlin(ProjectTest):
    FILES = KOTLIN

    def look(self, out):
        self.check(out, "Cart.open()", "Cart.add()  item=Item", without=["hunter2", "Not recorded"])
        self.check(out, 'Cart.Cart()  owner="ana", password=•••', "main() ──▶ Cart.add()")
        # each step has the right parent, although every wait can carry on in another thread
        self.check(
            out,
            'async in Cart.save() ──▶ Cart.write()  where="b"',
            'withContext in Cart.write() ──▶ Cart.flush()  where="b"',
        )
        self.check(out, "Cart.flush() ──▶ String.measure()", 'String.measure() ──▶ Sizes.size()  s="a"')
        self.check(out, "Stopped: NullPointerException", "broken()   src/main/kotlin/shop/Main.kt:30")

    @needs("kotlinc", "java", "javac")
    def test_one_file(self):
        before = self.everything()
        out = self.codemap("watch", "--print", "--all", "src/main/kotlin/shop/Main.kt", "x")
        self.assertEqual(before, self.everything())
        self.look(out)
        self.links("src/main/kotlin/shop/Main.kt", "x", said="tea,milk 2 2 1")

    @needs("gradle", "java", "javac")
    def test_gradle(self):
        self.write("settings.gradle.kts", 'rootProject.name = "shop"\n')
        self.write(
            "build.gradle.kts",
            """
            plugins { kotlin("jvm") version "2.4.21"; application }
            repositories { mavenCentral() }
            dependencies {
                implementation("org.jetbrains.kotlinx:kotlinx-coroutines-core:1.10.2")
                testImplementation(kotlin("test"))
            }
            tasks.test { useJUnitPlatform() }
            application { mainClass.set("shop.MainKt") }
            """,
        )
        self.write(
            "src/test/kotlin/shop/SizesTest.kt",
            """
            package shop
            import kotlin.test.*
            class SizesTest { @Test fun measures() { assertEquals(3, "abc".measure()) } }
            """,
        )
        before = self.everything()
        out = self.codemap("watch", "--print", "--all", "gradle", "run", "--args=x")
        self.assertEqual(before, self.everything())
        if "Could not resolve" in out or "was not found in any of the following sources" in out:
            self.skipTest("needs the internet, for Gradle's Kotlin plugin")
        self.check(
            out, "Recording 1", 'async in Cart.save() ──▶ Cart.write()  where="b"', without=["hunter2", "Not recorded"]
        )
        self.check(out, 'String.measure() ──▶ Sizes.size()  s="a"', "broken()   src/main/kotlin/shop/Main.kt:30")
        for _ in range(2):  # the second time, too, when Gradle knows that nothing changed
            out = self.codemap("watch", "--print", "--all", "gradle", "test")
            self.check(out, "measures() ──▶ String.measure()", 'String.measure() ──▶ Sizes.size()  s="abc"')
        self.assertEqual(before, self.everything())

    @needs("kotlinc", "java", "javac")
    def test_many_at_once(self):
        """Threads and thousands of coroutines: nothing may be lost, or have the wrong parent."""
        self.write("Load.kt", """
            import java.util.concurrent.atomic.AtomicLong
            import kotlin.coroutines.*
            import kotlinx.coroutines.*

            val sum = AtomicLong()
            fun leaf(n: Int): Int = n + 1
            fun work(n: Int) { sum.addAndGet(leaf(n).toLong()) }
            fun check(n: Int) { sum.incrementAndGet() }
            suspend fun jump(n: Int): Int = suspendCoroutine { c -> Thread { c.resume(n) }.start() }
            suspend fun request(id: Int) = coroutineScope { launch { part(id) }; launch { part(id) } }
            suspend fun part(id: Int) { delay((id % 3).toLong()); check(id); inner(id) }
            suspend fun inner(id: Int) { withContext(Dispatchers.IO) { yield(); check(id) }; if (id % 10 == 0) after(jump(id)) }
            fun after(id: Int) { sum.incrementAndGet() }
            fun main() {
                val all = List(20) { Thread { for (i in 0 until 1000) work(i) } }
                all.forEach { it.start() }
                all.forEach { it.join() }
                runBlocking(Dispatchers.Default) { repeat(2000) { id -> launch { request(id) } } }
                println("sum " + sum.get())
            }
            """)  # fmt: skip
        links = self.links("Load.kt", said="sum 10018400")
        self.assertEqual(20000, links[("work()", "leaf()")])
        self.assertEqual(4000, links[("part()", "check()")])
        self.assertEqual(4000, links[("withContext in inner()", "check()")])
        self.assertEqual(400, links[("inner()", "after()")])
        self.assertEqual({"part()", "withContext in inner()"}, {a for a, b in links if b == "check()"})
        self.assertEqual({"launch in request()"}, {a for a, b in links if b == "part()"})

    @needs()
    def test_finds_kotlins_library(self):
        """Each way of installing Kotlin puts it somewhere else, and often there's only a link to the compiler."""
        for compiler, lib in (
            ("share/kotlinc/bin/kotlinc", "share/kotlinc/lib"),  # GitHub's Linux machines, SDKMAN, or by hand
            ("Cellar/kotlin/2.2/bin/kotlinc", "Cellar/kotlin/2.2/libexec/lib"),  # Homebrew
        ):
            self.write(compiler, "#!/bin/sh")
            self.assertIsNone(kotlin.library(os.path.join(self.dir, compiler)))
            self.write(lib + "/kotlin-stdlib.jar", "")
            link = os.path.join(self.dir, "kotlinc")
            os.symlink(os.path.join(self.dir, compiler), link)
            for way in (link, os.path.join(self.dir, compiler)):
                self.assertEqual(os.path.join(self.dir, lib), kotlin.library(way))
            os.unlink(link)
        self.assertIsNone(kotlin.library(None))

    def test_where_a_value_ends(self):
        """A mistake here could change what a program does, so the ways a line can go on are checked one by one."""
        for value in (
            "a",
            "a\n    .b()\n    ?.c()",
            "a ?: b",
            "a\n    ?: b",
            "a +\n    b",
            "a\n    && b\n    || c",
            "if (a)\n    b\n  else\n    c",
            "when (a) {\n    1 -> 2\n    else -> 3\n  }",
            "try { a } catch (e: E) { b }\n    finally { c }",
            "Pair<Int, String>(1, x)",
            "f<A, B>(1)\n    .g()",
            "object : A() {\n    val b = 1\n  }",
            "a { b }",
            "a as\n    B",
            "a!!",
            "this is B<*>",
            "a[1] as? Map<A, B> ?: b()",
            "a as Map<A, (B) -> C?>",
            "a < b",
            "a > b",
            "a < b && c > d",
        ):
            for after in ("\n  val z = 1\n}\n", "\n}\n", "\n\n  @Test fun b() {}\n}\n"):
                text = "class A {\n  fun f() = %s%s" % (value, after)
                place = next(b for b in kotlin.find("a.kt", text)[1] if b.name == "A.f()")
                self.assertEqual(value, text[place.start : place.end].strip())

    def test_first_constructors(self):
        """A class's first constructor can be on a line of its own. It has no body: the braces after it are the class."""
        text = "class A\n@Inject internal constructor(\n  val b: Int,\n) : C(b) {\n  fun d() { }\n  constructor() : this(1) { }\n}\n"
        self.assertEqual(["A.d()", "A.A()"], [b.name for b in kotlin.find("a.kt", text)[1]])

    def test_main_class(self):
        for text, wanted in (
            ("package a.b\nfun main() {}\n", "a.b.MyAppKt"),
            ('@file:JvmName("Go")\nsuspend fun main() {}\n', "Go"),
            ("package a\nobject App {\n  @JvmStatic fun main(args: Array<String>) {}\n}\n", "a.App"),
        ):
            self.assertEqual(wanted, kotlin.main_class(text, "myApp.kt"))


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
            (
                csharp,
                "class A\n{\n  // int no() { }\n  int B => C(\n    1);\n  int C(int n)\n    => n;\n  void D() { E(() => { \n }); }\n}\n",
            ),
            (
                kotlin,
                "class A(val a: Int)\n{\n  // fun no() { }\n  fun b() =\n    a\n      + 1\n  fun c(n: Int): Int\n  {\n    return n\n  }\n}\n",
            ),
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
