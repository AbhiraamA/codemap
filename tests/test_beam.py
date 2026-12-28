"""Elixir and Erlang: reading them, and running them with recording."""

import os
import re
import shutil
import subprocess
import unittest
from collections import Counter

from codemap.project import Project

from .helpers import ProjectTest, needs


def erlang_version():
    if not shutil.which("erl") or not shutil.which("erlc"):
        return 0
    try:
        ask = 'io:format("~s", [erlang:system_info(otp_release)]), halt().'
        r = subprocess.run(["erl", "-noshell", "-eval", ask], capture_output=True, timeout=60)
        return int(re.sub(rb"\D.*", b"", r.stdout) or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


live = unittest.skipUnless(erlang_version() >= 27, "needs Erlang 27 or newer")


def edges(root):
    p = Project(root)
    return p, {(a.title, b.title, how) for f in p.files.values() for a in f.fns for b, _, _, how in a.out}


CART = """
    defmodule Shop.Cart do
      @moduledoc "Not a call: nothing(1)"
      use GenServer

      def start_link(opts), do: GenServer.start_link(__MODULE__, opts, name: __MODULE__)
      def add(item, qty \\\\ 1), do: GenServer.call(__MODULE__, {:add, item, qty})
      def clear, do: GenServer.cast(__MODULE__, :clear)

      @impl true
      def init(_), do: {:ok, %{}}

      @impl true
      def handle_call({:add, item, qty}, _from, state) do
        new = Map.update(state, item, qty, &(&1 + qty))
        {:reply, new |> Enum.map(&price/1) |> Enum.sum(), new}
      end

      @impl true
      def handle_cast(:clear, _), do: {:noreply, %{}}

      defp price({_item, qty}), do: qty * 10
    end
    """


class ElixirMap(ProjectTest):
    FILES = {
        "mix.exs": """
            defmodule Shop.MixProject do
              use Mix.Project
              def project, do: [app: :shop, version: "0.1.0", deps: []]
              def application, do: [mod: {Shop.Application, []}]
            end
            """,
        "lib/app.ex": """
            defmodule Shop.Application do
              use Application
              def start(_type, _args) do
                Supervisor.start_link([Shop.Cart, {Task.Supervisor, name: Shop.Tasks}], strategy: :one_for_one)
              end
            end
            """,
        "lib/cart.ex": CART,
        "lib/shop.ex": """
            defmodule Shop do
              alias Shop.Cart
              import Shop.Text, only: [shout: 1]

              def buy(who, item) when is_binary(who) do
                "#{greet(who)} } end" |> shout |> IO.puts()
                Cart.add(item, 2)
                spawn(__MODULE__, :report, [who])
              end
              def buy(_, _), do: :error

              def greet(name) do
                if name == ?" do "?" else ~s(hello "#{name}") end
              end

              def report(who), do: log who
              defp log(who), do: Cart.clear() && who
              defdelegate loud(text), to: Shop.Text, as: :shout
            end
            """,
        "lib/text.ex": """
            defmodule Shop.Text do
              def shout(text), do: String.upcase(text)
            end
            """,
        "deps/other/lib/other.ex": "defmodule Other do\n  def nope, do: 1\nend\n",
    }

    def test_map(self):
        self.check(self.codemap("graph", "--print"), "shop.ex", "cart.ex", "app.ex", without=["other.ex"])
        self.check(self.codemap("map"), "Elixir", "mix run (Shop.Application)", "process Shop.Cart")
        out = self.codemap("flow", "buy")
        self.check(out, "Shop.greet()", "Shop.Text.shout()", "Shop.Cart.add()", without=["nothing"])
        self.check(out, "Shop.Cart.handle_call()  by sending it a message", "as a process of its own", "Shop.log()")

    def test_links(self):
        p, all_ = edges(self.dir)
        self.assertLessEqual(
            {
                ("Shop.Application.start()", "Shop.Cart.start_link()", "spawns"),
                ("Shop.Cart.start_link()", "Shop.Cart.init()", "spawns"),
                ("Shop.Cart.clear()", "Shop.Cart.handle_cast()", "messages"),
                ("Shop.Cart.handle_call()", "Shop.Cart.price()", "passes"),
                ("Shop.buy()", "Shop.Text.shout()", "calls"),
                ("Shop.buy()", "Shop.report()", "spawns"),
                ("Shop.report()", "Shop.log()", "calls"),
                ("Shop.loud()", "Shop.Text.shout()", "calls"),
            },
            all_,
        )
        lines = {fn.title: (fn.line, fn.end) for fn in p.files["lib/shop.ex"].fns}
        self.assertEqual((5, 10), lines["Shop.buy()"])  # both clauses
        self.assertEqual((12, 14), lines["Shop.greet()"])

    def test_phoenix(self):
        self.write("lib/web/router.ex", """
            defmodule ShopWeb.Router do
              use ShopWeb, :router
              scope "/", ShopWeb do
                get "/", PageController, :home
                live "/cart", CartLive
                resources "/items", ItemController, only: [:index, :create]
              end
              scope "/api", ShopWeb.Api do
                post "/buy", BuyController, :create
              end
            end
            """)  # fmt: skip
        self.write("lib/web/web.ex", """
            defmodule ShopWeb do
              def controller do
                quote do
                  import ShopWeb.Parts
                end
              end
              defmacro __using__(which), do: apply(__MODULE__, which, [])
            end
            """)  # fmt: skip
        self.write("lib/web/pages.ex", """
            defmodule ShopWeb.Parts do
              def badge(assigns), do: assigns
            end
            defmodule ShopWeb.PageController do
              use ShopWeb, :controller
              def home(conn, _params), do: page(%{conn: conn})
              def page(assigns) do
                ~H\"\"\"
                <h1 class="end do"><.badge text={label(@conn)} /> it's {Shop.greet("you")}</h1>
                \"\"\"
              end
              defp label(_), do: "x"
            end
            defmodule ShopWeb.CartLive do
              use Phoenix.LiveView
              def mount(_, _, socket), do: {:ok, socket}
              def handle_event("add", _, socket), do: {:noreply, socket}
            end
            defmodule ShopWeb.ItemController do
              def index(conn, _), do: conn
              def create(conn, _), do: conn
            end
            defmodule ShopWeb.Api.BuyController do
              def create(conn, _), do: Shop.buy("ana", conn)
            end
            """)  # fmt: skip
        p, all_ = edges(self.dir)
        starts = {(t[1], t[4].title) for t in p.triggers if t[0] in ("Web requests", "Events")}
        self.assertEqual(
            {
                ("GET /", "ShopWeb.PageController.home()"),
                ("LIVE /cart", "ShopWeb.CartLive.mount()"),
                ("GET /items", "ShopWeb.ItemController.index()"),
                ("POST /items", "ShopWeb.ItemController.create()"),
                ("POST /api/buy", "ShopWeb.Api.BuyController.create()"),
                ("'add' in CartLive", "ShopWeb.CartLive.handle_event()"),
            },
            starts,
        )
        page = {b for a, b, _ in all_ if a == "ShopWeb.PageController.page()"}
        self.assertEqual({"ShopWeb.Parts.badge()", "ShopWeb.PageController.label()", "Shop.greet()"}, page)


STORE = """
    -module(store).
    -behaviour(gen_server).
    -export([start_link/0, put/2, init/1, handle_call/3, handle_cast/2]).
    -define(SERVER, ?MODULE).

    start_link() -> gen_server:start_link({local, ?SERVER}, ?MODULE, [], []).
    put(Key, Value) ->
        gen_server:call(?SERVER, {put, Key, Value}).   % not a call: nothing()

    init([]) -> {ok, #{}}.
    handle_call({put, K, V}, _From, State) -> {reply, size_of(State#{K => V}), State#{K => V}}.
    handle_cast(_, State) -> {noreply, State}.
    size_of(M) -> maps:size(M).
    """

MAIN = """
    #!/usr/bin/env escript
    main(_) ->
        io:format("~p ~s~n", [total([1, 2, 3]), greet("ana", "hunter2")]),
        timer:sleep(50),
        greet("bo", "hunter3"),
        Me = self(),
        [spawn(fun() -> worker(Me, N) end) || N <- [1, 2, 3]],
        io:format("~p~n", [lists:sum([receive {done, X} -> X end || _ <- [1, 2, 3]])]),
        catch fail(1),
        wait(3),
        halt(4).
    total([]) -> 0;
    total([H | T]) -> H + total(T).
    greet(Name, _Password) -> "hi. " ++ Name.
    worker(To, N) -> To ! {done, twice(N)}.
    twice(N) -> N * 2.
    fail(X) -> error({bad, X}).
    wait(0) -> ok;
    wait(N) -> timer:sleep(10), wait(N - 1).
    """


class Erlang(ProjectTest):
    FILES = {
        "rebar.config": "{erl_opts, [debug_info]}.\n",
        "src/shop.app.src": '{application, shop, [{vsn, "1"}, {mod, {shop_app, []}}, {applications, [kernel]}]}.\n',
        "src/shop_app.erl": """
            -module(shop_app).
            -export([start/2, stop/1]).
            start(_, _) -> shop_sup:start_link().
            stop(_) -> ok.
            """,
        "src/shop_sup.erl": """
            -module(shop_sup).
            -export([start_link/0, init/1]).
            start_link() -> supervisor:start_link({local, ?MODULE}, ?MODULE, []).
            init([]) ->
                {ok, {{one_for_one, 1, 5}, [{store, {store, start_link, []}, permanent, 5000, worker, [store]}]}}.
            """,
        "src/store.erl": STORE,
        "src/shop.erl": """
            -module(shop).
            -export([buy/1]).
            -spec buy(atom()) -> integer().
            buy(Item) when Item =/= $. ->
                N = store:put(Item, 'a.b'), lists:map(fun double/1, [N]), "50% off. ";
            buy(_) -> error.
            double(X) -> X * 2.
            """,
        "test/shop_tests.erl": """
            -module(shop_tests).
            -include_lib("eunit/include/eunit.hrl").
            buy_test() ->
                {ok, _} = store:start_link(),
                shop:buy(tea),
                ?assertEqual(2, store:put(cup, 1)).
            """,
        "tool.escript": MAIN,
    }

    def test_map(self):
        p, all_ = edges(self.dir)
        self.assertLessEqual(
            {
                ("shop_app.start()", "shop_sup.start_link()", "calls"),
                ("shop_sup.start_link()", "shop_sup.init()", "spawns"),
                ("shop_sup.init()", "store.start_link()", "spawns"),
                ("store.put()", "store.handle_call()", "messages"),
                ("shop.buy()", "store.put()", "calls"),
                ("shop.buy()", "shop.double()", "passes"),
                ("tool_escript.total()", "tool_escript.total()", "calls"),
            },
            all_,
        )
        self.assertNotIn("nothing", str(all_))
        self.assertLessEqual({"application shop", "escript tool.escript", "process store"}, {t[1] for t in p.triggers})
        self.assertTrue(p.files["test/shop_tests.erl"].test)
        self.check(self.codemap("map"), "Erlang")

    @live
    def test_watch(self):
        before = self.everything()
        out = self.codemap("watch", "--print", "--all", "tool.escript")
        self.assertEqual(before, self.everything())
        self.check(out, "6 hi. ana", 'Name="bo", Password=•••', "N=3", without=["hunter2"])
        self.check(
            out,
            "worker() ──▶ tool_escript.twice()",
            "tool_escript.main process",
            "tool_escript.fail() ╌╌▷ tool_escript.main()  raised an error",
        )

    @live
    def test_same_output_and_exit_code(self):
        alone, watched, notes = self.alone_and_watched("escript", "tool.escript")
        self.assertEqual(alone, watched)
        self.assertEqual(4, alone[2])
        self.assertNotIn("hunter", str(notes))

    @live
    def test_your_modules_can_have_the_names_of_erlangs(self):
        # OTP has these too. If we loaded its own first, yours would be kept out.
        self.write("own/trace.erl", """
            -module(trace).
            -export([log/1, process/4, function/4, session_create/3]).
            log(X) -> io:format("my own trace: ~p~n", [X]).
            process(_, _, _, _) -> io:format("process was called~n").
            function(_, _, _, _) -> io:format("function was called~n").
            session_create(_, _, _) -> io:format("session_create was called~n").
            """)  # fmt: skip
        self.write("own/filelib.erl", """
            -module(filelib).
            -export([mine/0, wildcard/1]).
            mine() -> io:format("my own filelib~n").
            wildcard(_) -> io:format("wildcard was called~n"), [].
            """)  # fmt: skip
        self.write("own/late.erl", """
            -module(late).
            -export([main/0]).
            main() -> code:add_patha(os:getenv("MORE")), trace:log(one(1.5)), filelib:mine(),
                io:format("~p~n", [lists:sort([M || {M, _} <- code:all_loaded(), M =/= codemap_recorder])]),
                case os:getenv("ENDING") of "halt" -> halt(3); _ -> init:stop(3) end.
            one(X) -> X + 1.
            """)  # fmt: skip
        built, more = os.path.join(self.cache, "built"), os.path.join(self.cache, "more")
        for folder, names in ((built, ["late"]), (more, ["trace", "filelib"])):
            os.mkdir(folder)
            files = [os.path.join(self.dir, "own", n + ".erl") for n in names]
            subprocess.run(["erlc", "+debug_info", "-o", folder, *files], check=True, timeout=120, cwd=self.cache)
        before = self.everything()
        os.environ["MORE"] = more
        self.addCleanup(os.environ.pop, "MORE", None)
        self.addCleanup(os.environ.pop, "ENDING", None)
        # The folder is added when it's already running, as Mix does, or there from the start.
        for first, ending in (([], "stop"), (["-pa", more], "stop"), ([], "halt"), (["-pa", more], "halt")):
            os.environ["ENDING"] = ending
            alone, watched, notes = self.alone_and_watched(
                "erl", "-noshell", *first, "-pa", built, "-s", "late", "main"
            )
            self.assertEqual(alone, watched)
            self.assertEqual(3, alone[2], alone[0])
            self.assertIn("my own trace: 2.5", alone[0])
            seen = {n[4] for n in notes if n[0] == "fn"}
            # halt() stops the machine that very moment, with whatever we hadn't written yet (see the flood test below).
            wanted = {"late.one()", "trace.log()", "filelib.mine()"} if ending == "stop" else set()
            self.assertLessEqual(wanted, seen)
        self.assertEqual(before, self.everything())

    @live
    @needs("rebar3")
    def test_rebar3(self):
        before = self.everything()
        env = {k: os.environ.get(k) for k in ("REBAR_BASE_DIR",)}
        with_folder = os.path.join(self.dir + "-built")
        self.addCleanup(shutil.rmtree, with_folder, True)
        os.environ["REBAR_BASE_DIR"] = with_folder
        try:
            alone, watched, notes = self.alone_and_watched("rebar3", "eunit")
        finally:
            for k, v in env.items():
                os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)
        self.assertEqual((0, 0), (alone[2], watched[2]), alone[0] + watched[0])
        self.assertIn("1 test", watched[0])
        names = {n[1]: n[4] for n in notes if n[0] == "fn"}
        self.assertLessEqual(
            {"shop_tests.buy_test()", "shop.buy()", "store.put()", "store.handle_call()"}, set(names.values())
        )
        self.assertEqual(before, self.everything())


class ElixirLive(ProjectTest):
    FILES = {
        "shop.exs": CART.replace("\n    ", "\n")
        + """
            defmodule Shop do
              def run(who, password) do
                {:ok, _} = Shop.Cart.start_link([])
                IO.puts(greet(who, password))
                IO.inspect(Shop.Cart.add("tea", 2))
                Shop.Cart.clear()
                IO.inspect(Shop.Cart.add("cup", 5))
                count(3)
                try do fail(1) rescue e -> IO.puts(Exception.message(e)) end
                Task.await(Task.async(fn -> square(4) end))
              end
              def greet(who, _password), do: "hello " <> who
              def count(0), do: :ok
              def count(n), do: count(n - 1)
              def square(n), do: n * n
              def fail(n), do: raise("bad #{n}")
            end
            Shop.run("ana", "hunter2")
            """,
    }

    # Everything here prints what a program could notice: with recording on it has to print the same.
    NOSY = r"""
        defmodule Touchy do
          defstruct [:a, :password]
          defimpl Inspect do
            def inspect(_, _), do: (IO.puts("TOUCHED"); "x")
          end
          defimpl String.Chars do
            def to_string(_), do: (IO.puts("TOUCHED"); "x")
          end
          defimpl Enumerable do
            def count(_), do: (IO.puts("TOUCHED"); {:ok, 1})
            def member?(_, _), do: (IO.puts("TOUCHED"); {:ok, true})
            def reduce(_, _, _), do: (IO.puts("TOUCHED"); {:done, 1})
            def slice(_), do: (IO.puts("TOUCHED"); {:error, __MODULE__})
          end
        end

        defmodule Nosy do
          def pass(x), do: x
          def take(_x, password), do: String.length(password)
          def deep(0), do: raise(ArgumentError, "deep")
          def deep(n), do: 1 + deep(n - 1)
          def tail(0), do: hd(Process.get(:nothing, []))
          def tail(n), do: tail(n - 1)
          def first(x), do: second(x)
          def second(x), do: third(x) + 1
          def third(x), do: :erlang.error({:bad, x})
          def throws(x), do: throw({:ball, x})
          def look(f) do
            f.()
          catch
            kind, what -> {kind, what, Enum.map(__STACKTRACE__, fn {m, f, _, l} -> {m, f, l[:line]} end)}
          end
          def around, do: (r = Process.info(self(), :current_stacktrace); r)
          def about(pid), do: Process.info(pid, [:message_queue_len, :monitors, :trap_exit, :priority, :current_function])
          def server(n) do
            receive do
              {:get, from} -> send(from, {:n, n}); server(n)
              :inc -> server(n + 1)
              :stop -> exit(:shutdown)
            end
          end
          def spin(0), do: :ok
          def spin(n), do: spin(n - 1)
          def held([_ | _]), do: 1

          def main do
            pass(struct(Touchy, a: 1, password: "hunter3")); pass([struct(Touchy), %{token: "hunter4"}])
            pass(password: "hunter5"); pass({:secret, "hunter6"}); IO.inspect(take(1, "hunter2"))
            for f <- [fn -> deep(5) end, fn -> tail(5) end, fn -> first(1) end, fn -> throws(1) end] do
              IO.inspect(look(f), limit: :infinity)
            end
            IO.inspect(around(), limit: :infinity)
            pid = spawn_link(fn -> server(0) end)
            for _ <- 1..5, do: send(pid, :inc)
            send(pid, {:get, self()}); IO.inspect(receive do m -> m end); IO.inspect(about(pid))
            send(self(), :one); send(self(), :two); receive do :two -> :ok end
            IO.inspect(Process.info(self(), :messages)); receive do :one -> :ok end
            Process.flag(:trap_exit, true); send(pid, :stop); IO.inspect(receive do {:EXIT, _, r} -> r end)
            IO.inspect(%{zebra: 1, team: 2, name: 3, apple: 4, rest: 5, top: 6})
            IO.inspect(Enum.sum(Enum.map(Task.async_stream(1..50, &pass/1), &elem(&1, 1))))
            IO.inspect(spin(1_000_000)); IO.inspect(:erlang.trace_info(self(), :flags))
            big = Enum.to_list(1..100_000); IO.inspect(Enum.sum(for _ <- 1..200, do: held(big)))
            IO.puts(:stderr, "to stderr"); System.halt(3)
          end
        end
        Nosy.main()
        """

    @live
    @needs("elixir")
    def test_watch(self):
        before = self.everything()
        out = self.codemap("watch", "--print", "--all", "shop.exs")
        self.assertEqual(before, self.everything())
        self.check(out, "hello ana", "bad 1", 'who="ana", password=•••', without=["hunter2"])
        self.check(out, "Shop.Cart.add() ──▶ Shop.Cart process", "Shop.Cart process ──▶ Shop.Cart.handle_call()")
        self.check(out, "Shop.Cart.clear() ──▶ Shop.Cart process  :clear", "──▶ Shop.square()  n=4", "n=0")

    @live
    @needs("elixir")
    def test_changes_nothing_a_program_can_notice(self):
        self.write("nosy.exs", self.NOSY)
        before = self.everything()
        alone, watched, notes = self.alone_and_watched("elixir", "nosy.exs")
        self.assertEqual(before, self.everything())
        self.assertEqual(alone, watched)
        self.assertEqual(3, alone[2], alone[1])
        self.assertNotIn("TOUCHED", alone[0])
        self.assertNotIn("hunter", str(notes))
        self.assertIn("hello", {n[0] for n in notes})
        # What was recorded is for the next test. System.halt() stops the machine that very moment, and what we hadn't got
        # round to by then is gone. Waiting for us would change what the program does.

    def calls(self, notes):
        """How often each function was called, going by what was recorded."""
        name, made = {n[1]: n[4] for n in notes if n[0] == "fn"}, Counter()
        for n in notes:
            if n[0] == "count" or n[:2] == ["step", "calls"]:
                made[name[n[2] if n[0] == "count" else n[3]]] += n[3] if n[0] == "count" else 1
        return made

    @live
    @needs("elixir")
    def test_every_function_is_seen_in_a_flood(self):
        # The same program, but one that ends the usual way. A function that was called at all has to be there, also when
        # that was only while we were catching up, and so does every call.
        end = "System.halt(3)"
        self.assertEqual(1, self.NOSY.count(end))
        self.write("nosy.exs", self.NOSY.replace(end, "exit({:shutdown, 3})"))
        self.write("gaps.exs", """
            defmodule Gaps do
              def flood(0), do: :ok
              def flood(n), do: flood(n - 1)
              for i <- 1..300, do: def(unquote(:"once#{i}")(), do: unquote(i))
            end
            sum = for i <- 1..300, reduce: 0 do
              sum -> Gaps.flood(3000); sum + apply(Gaps, :"once#{i}", [])
            end
            IO.inspect(sum)
            """)  # fmt: skip
        before = self.everything()
        nosy = {
            "Nosy.%s()" % name for name in "pass take deep tail first second third throws look server spin held".split()
        }
        gaps = {"Gaps.flood()"} | {"Gaps.once%d()" % (i + 1) for i in range(300)}
        for name, code, wanted in (("nosy.exs", 3, nosy), ("gaps.exs", 0, gaps)):
            alone, watched, notes = self.alone_and_watched("elixir", name)
            self.assertEqual(alone, watched)
            self.assertEqual(code, alone[2], alone[1])
            self.assertNotIn("hunter", str(notes))
            self.assertEqual(set(), wanted - {n[4] for n in notes if n[0] == "fn"})
            made = self.calls(notes)
            self.assertEqual(set(), wanted - set(made))
        self.assertEqual(dict({name: 1 for name in gaps}, **{"Gaps.flood()": 300 * 3001}), {k: made[k] for k in gaps})
        self.assertEqual(before, self.everything())

    @live
    @needs("elixir")
    def test_a_program_with_tracing_of_its_own(self):
        self.write("trace.exs", """
            defmodule Traced do
              def f(x), do: g(x) + 1
              def g(x), do: x * 2
              def heard, do: receive(do: (m -> [m | heard()]), after: (200 -> []))
            end
            me = self()
            helper = spawn(fn -> Enum.each(1..4, fn _ -> receive do m -> send(me, put_elem(m, 1, :pid)) end end) end)
            Traced.f(0)
            IO.inspect(:erlang.trace(me, true, [:call, {:tracer, helper}]))
            IO.inspect(:erlang.trace_pattern({Traced, :_, :_}, [{:_, [], [{:return_trace}]}], [:local]))
            Traced.f(5)
            :erlang.trace(me, false, [:call]); :erlang.trace_pattern({Traced, :_, :_}, false, [:local])
            IO.inspect(Traced.heard())
            :erlang.trace_pattern({Traced, :g, 1}, true, [:call_count])
            for i <- 1..10, do: Traced.f(i)
            IO.inspect(:erlang.trace_info({Traced, :g, 1}, :call_count))
            """)  # fmt: skip
        alone, watched, notes = self.alone_and_watched("elixir", "trace.exs")
        self.assertEqual(alone, watched)
        self.assertIn("{:call_count, 10}", alone[0])
        self.assertIn("Traced.g()", {n[4] for n in notes if n[0] == "fn"})

    @live
    @needs("elixir")
    def test_who_started_or_asked_a_process_in_any_order(self):
        # The machine can tell us what two processes did in any order. Here the recorder is stopped, given both the
        # possible orders for processes that don't exist, and then let go, so the bad ones are there every time.
        self.write("order.exs", """
            defmodule Order do
              use GenServer
              def init(_), do: {:ok, 0}
              def handle_call(_, _, n), do: {:reply, n, n}
              def handle_cast(_, n), do: {:noreply, n}
              for name <- [:starts, :asks, :asks_much, :tells, :next, :child, :lost], do: def(unquote(name)(), do: :ok)
              def pid(n), do: :erlang.list_to_pid(~c"<0.#{900_000 + n}.0>")
              def note(pid, what), do: List.to_tuple([:trace_ts, pid] ++ what ++ [:erlang.monotonic_time()])
              def call(pid, f), do: note(pid, [:call, {Order, f, 0}, {:undefined, [], :own_}])
              def back(pid, f), do: note(pid, [:return_from, {Order, f, 0}, :ok])
              def within(pid, f, did), do: [call(pid, f)] ++ did ++ [back(pid, f), call(pid, :next)]
              def born(pid, by), do: [note(pid, [:spawned, by, {Order, :child, []}]), call(pid, :child),
                                      back(pid, :child), note(pid, [:exit, :normal])]
              def handle(pid, f, args), do: [note(pid, [:call, {Order, f, length(args) + 1}, {{:gen_server, :any, 4}, args}]),
                                             note(pid, [:return_to, {:gen_server, :any, 4}])]
              def main do
                child(); recorder = Process.whereis(:codemap_recorder)
                notes = for turned <- [0, 100] do
                  [a, b, c, d, e, f, g, h] = for n <- 1..8, do: pid(n + turned)
                  from = {c, make_ref()}
                  pairs = [
                    {within(a, :starts, [note(a, [:spawn, b, {Order, :child, []}])]), born(b, a)},
                    {within(c, :asks, [note(c, [:send, {:"$gen_call", from, :q}, d])]), handle(d, :handle_call, [:q, from])},
                    {within(e, :tells, [note(e, [:send, {:"$gen_cast", :t}, f])]), handle(f, :handle_cast, [:t])},
                    # One after another: a new process starts one more, and both are heard before the first of all.
                    {within(g, :starts, [note(g, [:spawn, h, {Order, :child, []}])]),
                     [note(pid(9 + turned), [:spawned, h, {Order, :child, []}]) | born(h, g) |> List.insert_at(2, note(h, [:spawn, pid(9 + turned), {Order, :child, []}]))]}
                  ]
                  # The question itself is too large for us to hear. These are made in the order in which they'd happen.
                  [i, j] = for n <- 10..11, do: pid(n + turned)
                  asked = call(i, :asks_much)
                  handled = handle(j, :handle_call, [[1, 2], {i, make_ref()}])
                  pairs = pairs ++ [{[asked, back(i, :asks_much), call(i, :next)], handled}]
                  for {one, other} <- pairs, do: if(turned == 0, do: one ++ other, else: other ++ one)
                end
                # Nobody ever says that they started this one. What it does has to be recorded all the same.
                lost = [note(pid(500), [:spawned, pid(501), {Order, :child, []}]), call(pid(500), :lost)]
                if recorder do
                  :erlang.suspend_process(recorder)
                  for n <- List.flatten([notes, lost]), do: send(recorder, n)
                  :erlang.resume_process(recorder)
                end
                IO.puts("done")
              end
            end
            Order.main()
            """)  # fmt: skip
        alone, watched, notes = self.alone_and_watched("elixir", "order.exs")
        self.assertEqual(alone, watched)
        name = {n[1]: n[4] for n in [["fn", -1, "", 0, "nobody"]] + notes if n[0] == "fn"}
        made = Counter((name[n[5]], name[n[3]]) for n in notes if n[:2] == ["step", "calls"])
        links = {k: n for k, n in made.items() if k[1].endswith(" process") or k[1] == "Order.lost()"}
        self.assertEqual(
            {
                ("Order.starts()", "Order.child process"): 4,
                ("Order.child()", "Order.child process"): 2,
                ("Order.asks()", "Order process"): 2,
                ("Order.asks_much()", "Order process"): 2,
                ("Order.tells()", "Order process"): 2,
                ("nobody", "Order.child process"): 1,
                ("Order.child process", "Order.lost()"): 1,
            },
            links,
        )

    @live
    @needs("elixir")
    def test_thousands_of_processes(self):
        self.write("many.exs", CART.replace("\n    ", "\n") + """
            defmodule Many do
              def one(i), do: Enum.reduce(1..20, 0, fn k, sum -> sum + step(i, k) end)
              def step(i, k), do: rem(i * k, 3)
              def fib(n) when n < 2, do: n
              def fib(n), do: fib(n - 1) + fib(n - 2)
              def main do
                tasks = for i <- 1..5000, do: Task.async(fn -> one(i) end)
                IO.inspect(Enum.sum(Task.await_many(tasks, 60_000)))
                {:ok, _} = Shop.Cart.start_link([])
                adds = Task.async_stream(1..2000, fn _ -> Shop.Cart.add("tea", 1) end, max_concurrency: 100)
                IO.inspect(Enum.count(adds)); for _ <- 1..5000, do: Shop.Cart.clear()
                IO.inspect(Shop.Cart.add("cup", 1)); IO.inspect(fib(27))
              end
            end
            Many.main()
            """)  # fmt: skip
        alone, watched, notes = self.alone_and_watched("elixir", "many.exs")
        self.assertEqual(alone, watched)
        self.assertLess(len(notes), 20000)  # most of it is only counted
        # We can't keep up with this, but the machine's own count says what went by. Not one call too few or too many.
        true = {"one": 5000, "step": 5000 * 20, "fib": 635621, "main": 1}
        true = dict(
            {"Many.%s()" % k: n for k, n in true.items()}, **{"Shop.Cart.add()": 2001, "Shop.Cart.clear()": 5000}
        )
        made = self.calls(notes)
        self.assertEqual(true, {k: made[k] for k in true})
        groups = [n[4] for n in notes if n[0] == "fn" and n[4].endswith(" process")]
        self.assertLess(len(groups), 5)  # processes that run the same code are one box

    @live
    @needs("mix")
    def test_mix(self):
        for rel, text in ElixirMap.FILES.items():
            if not rel.startswith("deps/"):
                self.write(rel, text)
        self.write("test/test_helper.exs", "ExUnit.start(seed: 0)\n")
        self.write("test/shop_test.exs", """
            defmodule ShopTest do
              use ExUnit.Case
              describe "greet" do
                test "says hello", do: assert(Shop.greet("ana") == ~s(hello "ana"))
              end
            end
            """)  # fmt: skip
        before = self.everything()
        out = self.codemap("watch", "--print", "--all", "mix", "run", "-e", 'Shop.buy("ana", "tea"); Process.sleep(50)')
        self.check(out, "Shop.buy() ──▶ Shop.Cart.add()", "Shop.Cart.price()", "HELLO")
        self.check(out, "Shop.Application.start() ──▶ Shop.Cart.start_link()", "Shop.buy() ──▶ Shop.report process")
        out = self.codemap("watch", "--print", "--all", "mix", "test")
        self.check(out, "1 test, 0 failures", "ShopTest.test greet says hello()", 'Shop.greet()  name="ana"')
        built = os.path.join(self.dir, "_build")  # Mix makes this whenever it runs, with codemap or without
        self.assertTrue(os.path.isdir(built))
        shutil.rmtree(built)
        self.assertEqual(before, self.everything())
