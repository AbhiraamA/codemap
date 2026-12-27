"""The recorder that runs inside your Python programs.

This file is copied next to a program being watched, so it may only use the standard library, and it must
never change how the program behaves.
"""

import contextvars
import json
import os
import re
import sys
import threading
import time
import types

SECRET = re.compile(
    r"(?i)pass(word|wd|phrase)?$|passw|secret|token|api_?key|private_?key|credential|auth(orization)?$|cookie|session_?id"
)
PLAIN = (int, float, bool, type(None), complex)


def brief(v, name="", deep=True):
    """A short, safe description of a value. Never calls the program's own code to get it."""
    if name and SECRET.search(name) and v is not None:
        return "•••"
    t = type(v)
    try:
        if t in PLAIN:
            return repr(v)[:24]
        if t is str:
            return repr(v if len(v) <= 28 else v[:27] + "…")
        if t is bytes:
            return "%d bytes" % len(v)
        if t in (list, tuple, set, frozenset):
            a, b = {"list": "[]", "tuple": "()"}.get(t.__name__, "{}")
            if not v:
                return "empty " + t.__name__
            if not deep:
                return "%s%d items%s" % (a, len(v), b)
            first = [brief(x, "", False) for _, x in zip(range(3), v)]
            return a + ", ".join(first) + (", … %d in all" % len(v) if len(v) > 3 else "") + b
        if t is dict:
            if not v:
                return "empty dict"
            if not deep:
                return "{%d keys}" % len(v)
            first = [
                "%s: %s" % (k if type(k) is str else brief(k, "", False), brief(x, k if type(k) is str else "", False))
                for _, (k, x) in zip(range(3), v.items())
            ]
            return "{" + ", ".join(first) + (", … %d keys" % len(v) if len(v) > 3 else "") + "}"
        if t.__name__ in ("ndarray", "DataFrame", "Series", "Tensor", "Array"):
            return "%s%s" % (t.__name__, tuple(v.shape))
        if t is type:
            return "class " + v.__name__
        if t in (types.FunctionType, types.MethodType, types.BuiltinFunctionType):
            return v.__name__ + "()"
        if t is types.GeneratorType:
            return "generator"
        inside = object.__getattribute__(v, "__dict__") if deep else {}
        if type(inside) is dict:
            some = [
                "%s=%s" % (k, brief(x, k, False))
                for k, x in list(inside.items())[:8]
                if type(k) is str and k[:1] != "_" and (type(x) in PLAIN or type(x) is str)
            ][:3]
            return t.__name__ + ("(%s)" % ", ".join(some) if some else "")
    except Exception:
        pass
    return t.__name__


def passed(frame):
    """The arguments a function was just called with."""
    code, values = frame.f_code, frame.f_locals
    n = code.co_argcount + code.co_kwonlyargcount + bool(code.co_flags & 4) + bool(code.co_flags & 8)
    out = []
    for i, k in enumerate(code.co_varnames[:n]):
        if k in values and not (i == 0 and k in ("self", "cls")):
            if i >= code.co_argcount + code.co_kwonlyargcount and not values[k]:
                continue  # unused *args, **kwargs
            out.append("%s=%s" % (k, brief(values[k], k)))
    return ", ".join(out[:5]) + (", …" if len(out) > 5 else "")


def how_it_left(frame, arg):
    """'gives back', 'yields', 'waits' or 'fails': Python reports all of them as a return."""
    code, at = frame.f_code, frame.f_lasti
    if arg is not None:
        return (
            "yields"
            if code.co_flags & 0x220 and "RETURN" not in op_at(code, at)
            else ("waits" if code.co_flags & 0x80 and "RETURN" not in op_at(code, at) else "gives back")
        )
    op = op_at(code, at)
    if "RETURN" in op:
        return "gives back"
    if "YIELD" in op or op in ("SEND", "RESUME", "JUMP_BACKWARD_NO_INTERRUPT"):
        return "waits" if code.co_flags & 0x80 else "yields"
    return "fails"


_ops = {}


def op_at(code, at):
    if code not in _ops:
        import dis

        raw = code.co_code
        _ops[code] = (dis, raw)
    dis, raw = _ops[code]
    return dis.opname[raw[at]] if 0 <= at < len(raw) else ""


class Pair(tuple):
    """(what to report, which kind it is): compared by kind only."""

    def __hash__(self):
        return hash(self[1])

    def __eq__(self, other):
        return self[1] == other[1]


class Listener:
    """Notices when a database library is imported, so its saves and lookups can be followed."""

    NAMES = {
        "sqlite3",
        "psycopg",
        "psycopg2",
        "asyncpg",
        "pymysql.cursors",
        "redis.client",
        "redis.asyncio.client",
        "pymongo.collection",
    }

    def __init__(self, agent):
        self.agent, self.busy = agent, set()

    def find_spec(self, name, path=None, target=None):
        if name not in self.NAMES or name in self.busy:
            return None
        import importlib.util

        self.busy.add(name)
        spec = importlib.util.find_spec(name)
        if spec and spec.loader and hasattr(spec.loader, "exec_module"):
            run, agent = spec.loader.exec_module, self.agent

            def exec_module(module):
                run(module)
                try:
                    agent.found(name, module)
                except Exception:
                    pass

            spec.loader.exec_module = exec_module
        return spec


class LiveAgent:
    """The Python recorder. Its source is copied out of this file into the temporary folder."""

    HIDDEN = {"<listcomp>", "<dictcomp>", "<setcomp>", "<genexpr>", "<lambda>"}
    BURST = 25  # full detail for this many calls per route, every tenth of a second

    def __init__(self):
        self.dir, self.root = os.environ["CODEMAP_LIVE"], os.environ["CODEMAP_ROOT"].rstrip(os.sep) + os.sep
        self.skip = set(os.environ["CODEMAP_SKIP"].split(","))
        self.codes, self.paths, self.known, self.local = {}, {}, {}, threading.local()
        self.window, self.used, self.missed, self.slow = 0.0, {}, {}, 0.0
        self.live, self.fd, self.next = {}, None, 0
        self.inside = contextvars.ContextVar("codemap", default=None)  # follows tasks to who started them
        self.lock = threading.RLock()

    def write(self, *what):
        with self.lock:
            if self.fd is None:
                argv = list(getattr(sys, "argv", None) or ["python"])
                name = argv[0] if argv[0] not in ("", "-c", "-m") else "python"
                if os.path.basename(name) == "__main__.py":  # python -m uvicorn
                    name = os.path.basename(os.path.dirname(os.path.abspath(name)))
                self.fd = os.open(
                    os.path.join(self.dir, "%d-%d.log" % (os.getpid(), time.time() * 1000)),
                    os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                    0o600,
                )
                self.write("hello", os.getpid(), os.getppid(), "Python", " ".join([name] + argv[1:])[:200])
            try:
                os.write(self.fd, (json.dumps(what, ensure_ascii=True) + "\n").encode())
            except OSError:
                pass

    def forked(self):
        self.fd, self.lock = None, threading.RLock()
        self.known.clear()

    def info(self, code):
        name = code.co_filename
        if name not in self.paths:
            rel = None
            if name[:1] != "<":
                full = os.path.realpath(name)
                if full.startswith(self.root):
                    rel = full[len(self.root) :].replace(os.sep, "/")
                    if any(d in self.skip for d in rel.split("/")[:-1]):
                        rel = None
            self.paths[name] = rel
        rel = self.paths[name]
        if rel is None or code.co_name in self.HIDDEN or (not code.co_flags & 1 and code.co_name != "<module>"):
            return None
        if code.co_name == "<module>":
            return rel, 1, "loads " + rel
        return rel, code.co_firstlineno, getattr(code, "co_qualname", code.co_name).replace("<locals>.", "") + "()"

    def number(self, code, frame):
        if code not in self.known:
            rel, line, name = self.codes[code]
            me = frame.f_locals.get("self") if code.co_argcount and "." not in name else None
            if me is not None and code.co_varnames[0] == "self":
                name = type(me).__name__ + "." + name  # Python before 3.11 doesn't know the class
            self.known[code] = len(self.known)
            self.write("fn", self.known[code], rel, line, name)
        return self.known[code]

    def tick(self, now):
        """Every tenth of a second: report what was too fast to describe, and check the speed setting."""
        self.window = now
        self.used = {}
        missed, self.missed = self.missed, {}
        for (a, b), n in missed.items():
            if a == "kept":
                self.write(*b[0], now, n)
            else:
                self.write("count", a, b, n)
        try:
            with open(os.path.join(self.dir, "speed")) as fh:
                self.slow = float(fh.read() or 0)
        except (OSError, ValueError):
            self.slow = 0.0

    def hook(self, frame, event, arg):
        try:
            self.heard(frame, event, arg)
        except Exception:
            pass

    def heard(self, frame, event, arg):
        if event != "call" and event != "return":
            if event == "c_return" and arg.__name__ in ("execute", "executemany"):
                self.query_done(arg.__self__)
            return
        code = frame.f_code
        try:
            info = self.codes[code]
        except KeyError:
            info = self.codes[code] = self.info(code)
        if info is None:
            return
        try:
            stack = self.local.stack
        except AttributeError:
            stack = self.local.stack = []
        if event == "call":
            self.called(frame, code, info, stack)
        elif stack:
            while len(stack) > 1 and stack[-1][0] is not code:
                stack.pop()
            if stack[-1][0] is code:
                self.left(frame, arg, stack.pop())

    def query_done(self, cur):
        """psycopg2 keeps the finished query on the cursor."""
        try:
            if type(cur).__mro__[-2].__module__.startswith("psycopg2") and getattr(cur, "query", None):
                self.sql("Postgres", cur.connection.info.dbname, cur.query.decode("utf-8", "replace"))
        except Exception:
            pass

    def called(self, frame, code, info, stack):
        top = stack[-1] if stack else None
        if top and top[3]:  # still importing: not how the program works
            stack.append((code, None, None, True))
            return
        if code.co_name == "<module>" and frame.f_globals.get("__name__") != "__main__":
            stack.append((code, None, None, True))
            return
        paused = code.co_flags & 0x2A0
        if paused and id(frame) in self.live:  # a generator or coroutine carrying on
            stack.append((code,) + self.live[id(frame)] + (False,))
            self.inside.set(self.live[id(frame)])
            return
        now = time.time()
        if now - self.window > 0.1:
            self.tick(now)
        me = self.number(code, frame)
        came = self.inside.get()
        up, by = (top[1], top[2]) if top else came or (None, -1)
        key = (by, me)
        self.used[key] = self.used.get(key, 0) + 1
        call = None
        if self.used[key] <= self.BURST or self.slow:
            self.next += 1
            call = self.next
            self.write(
                "step",
                "calls",
                call,
                me,
                up,
                by,
                now,
                threading.current_thread().name,
                passed(frame) if code.co_name != "<module>" else "",
            )
        else:
            self.missed[key] = self.missed.get(key, 0) + 1
        if paused:
            self.live[id(frame)] = (call, me)
        stack.append((code, call, me, False))
        self.local.came = came if not top else getattr(self.local, "came", None)
        self.inside.set((call, me))
        self.wait()

    def left(self, frame, arg, entry, kind=None):
        code, call, me, importing = entry
        if importing:
            return
        kind = kind or how_it_left(frame, arg)
        if code.co_flags & 0x2A0:
            if kind == "waits":
                return
            if kind != "yields":
                self.live.pop(id(frame), None)
        stack = self.local.stack
        self.inside.set(stack[-1][1:3] if stack and stack[-1][2] is not None else getattr(self.local, "came", None))
        if call is not None:
            self.write(
                "step",
                kind,
                call,
                me,
                None,
                -1,
                time.time(),
                threading.current_thread().name,
                brief(arg) if kind in ("gives back", "yields") else "",
            )
            self.wait()

    def wait(self):
        """Slow motion."""
        if not self.slow:
            return
        end = time.time() + self.slow
        while self.slow:
            left = end - time.time()
            if left <= 0:
                break
            time.sleep(min(left, 0.05))
            if left > 0.05:
                try:
                    with open(os.path.join(self.dir, "speed")) as fh:
                        self.slow = float(fh.read() or 0)
                except (OSError, ValueError):
                    pass

    def current(self):
        for _, call, me, importing in reversed(getattr(self.local, "stack", None) or []):
            if me is not None and not importing:
                return call, me
        return None, -1

    def reach(self, host, port, label):
        """This code talked to something outside itself: another service, a database, a website."""
        call, me = self.current()
        if me >= 0:
            self.write("out", call, me, str(host), int(port or 0), label, time.time())

    # ── what gets stored ──
    def kept(self, key, *what):
        """Report a save or a lookup, but only count it when the same one repeats very fast."""
        key = ("kept", key)
        self.used[key] = n = self.used.get(key, 0) + 1
        if n <= self.BURST or self.slow:
            self.write(*what, time.time(), 1)
        else:
            old = next((k for k in self.missed if k[0] == "kept" and k[1][1] == key[1]), None)
            if old:
                self.missed[old] += 1
            else:
                self.missed[("kept", Pair((what, key[1])))] = 1

    def sql(self, system, where, text, params=()):
        try:
            call, me = self.current()
            if me < 0 or not text:
                return
            if isinstance(text, bytes):
                text = text.decode("utf-8", "replace")
            text = str(text)
            if isinstance(params, dict):
                names = re.findall(r"%\((\w+)\)s|[:@](\w+)", text)
                params = [params.get(a or b) for a, b in names]
            params = [brief(p, "", False) for p in list(params or ())[:40]] if isinstance(params, (list, tuple)) else []
            self.kept((me, text[:60]), "sql", call, me, system, str(where or "")[:40], text[:4000], params)
        except Exception:
            pass

    def thing(self, op, place, name, what=""):
        try:
            call, me = self.current()
            if me >= 0:
                self.kept((me, op, name), "keep", call, me, op, place, str(name)[:60], str(what)[:80])
        except Exception:
            pass

    def around(self, owner, name, before):
        """Calls `before` with the same arguments each time owner.name is used."""
        real = getattr(owner, name, None)
        if real is None or getattr(real, "_codemap", False):
            return
        if (
            name.startswith("a")
            and hasattr(real, "__code__")
            and real.__code__.co_flags & 0x80
            or (hasattr(real, "__code__") and real.__code__.co_flags & 0x80)
        ):

            async def wrapped(*a, **k):
                try:
                    before(*a, **k)
                except Exception:
                    pass
                return await real(*a, **k)
        else:

            def wrapped(*a, **k):
                try:
                    before(*a, **k)
                except Exception:
                    pass
                return real(*a, **k)

        wrapped._codemap, wrapped.__name__, wrapped.__doc__ = True, name, real.__doc__
        try:
            setattr(owner, name, wrapped)
        except TypeError:
            pass

    def found(self, name, mod):
        """A database library was just imported: listen in on it."""
        if name == "sqlite3":
            real, agent = mod.connect, self

            def connect(database, *a, **k):
                db = real(database, *a, **k)
                try:
                    where = os.path.basename(str(database)) or "in memory"
                    db.set_trace_callback(
                        lambda text: agent.sql("SQLite", where if where != ":memory:" else "in memory", text)
                    )
                except Exception:
                    pass
                return db

            mod.connect = mod.dbapi2.connect = connect
        elif name == "psycopg2":
            if hasattr(self, "tool"):
                self.monitor_queries()
        elif name == "psycopg":
            text = lambda c, q: q if isinstance(q, (str, bytes)) else q.as_string(c)
            for cls in (mod.Cursor, mod.AsyncCursor):
                for m in ("execute", "executemany"):
                    self.around(
                        cls,
                        m,
                        lambda c, q, p=None, *a, **k: self.sql(
                            "Postgres",
                            c.connection.info.dbname,
                            text(c, q),
                            (list(p)[0] if isinstance(p, list) and p and isinstance(p[0], (list, tuple, dict)) else p),
                        ),
                    )
        elif name == "asyncpg":
            C = mod.connection.Connection
            for m in ("execute", "fetch", "fetchrow", "fetchval", "executemany"):
                self.around(
                    C,
                    m,
                    lambda c, q, *a, **k: self.sql(
                        "Postgres",
                        getattr(c._params, "database", ""),
                        q,
                        a[0][0] if a and isinstance(a[0], list) and a[0] and isinstance(a[0][0], (list, tuple)) else a,
                    ),
                )
            P = mod.prepared_stmt.PreparedStatement
            for m in ("fetch", "fetchrow", "fetchval"):
                self.around(P, m, lambda p, *a, **k: self.sql("Postgres", "", p._query, a))
        elif name == "pymysql.cursors":
            self.around(
                mod.Cursor,
                "execute",
                lambda c, q, a=None: self.sql(
                    "MySQL",
                    (c.connection.db or b"").decode() if isinstance(c.connection.db, bytes) else c.connection.db,
                    q,
                    a,
                ),
            )
        elif name in ("redis.client", "redis.asyncio.client"):
            self.around(mod.Redis, "execute_command", lambda c, *a, **k: self.redis(a))
            self.around(mod.Pipeline, "execute_command", lambda c, *a, **k: self.redis(a))
        elif name == "pymongo.collection":
            for m, op in (
                ("insert_one", "saves"),
                ("insert_many", "saves"),
                ("update_one", "changes"),
                ("update_many", "changes"),
                ("replace_one", "changes"),
                ("delete_one", "deletes"),
                ("delete_many", "deletes"),
                ("find", "reads"),
                ("find_one", "reads"),
                ("aggregate", "reads"),
            ):
                self.around(
                    mod.Collection,
                    m,
                    lambda c, *a, op=op, **k: self.thing(
                        op, "MongoDB " + c.database.name, c.name, brief(a[0]) if a else ""
                    ),
                )

    def redis(self, a):
        cmd = str(a[0]).upper().split(" ")[0]
        op = (
            "deletes"
            if cmd in ("DEL", "UNLINK", "HDEL", "SREM", "ZREM", "LREM")
            else "reads"
            if re.match(
                r"^(GET|MGET|HGET|HMGET|HGETALL|LRANGE|LLEN|SMEMBERS|SISMEMBER|ZRANGE|ZSCORE|EXISTS|TTL|LPOP|RPOP|BLPOP|BRPOP|KEYS|SCAN|XREAD)",
                cmd,
            )
            else "saves"
            if re.match(r"^(SET|MSET|HSET|HMSET|LPUSH|RPUSH|SADD|ZADD|INCR|DECR|APPEND|EXPIRE|PUBLISH|XADD|HINCR)", cmd)
            else None
        )
        if op and len(a) > 1:
            key = a[1].decode("utf-8", "replace") if isinstance(a[1], bytes) else str(a[1])
            group = re.sub(
                r"(?<=[:/_\-.])(\d+|[0-9a-fA-F\-]{8,})(?=$|[:/_\-.])", "*", key
            )  # user:17 and user:18 are one kind of thing
            self.thing(
                op,
                "Redis",
                group,
                (key + " " if group != key else "")
                + (
                    " ".join(brief(x, "secret" if "sess" in key.lower() else key, False) for x in a[2:4])
                    if op == "saves"
                    else ""
                ),
            )

    def file(self, path, mode, flags):
        path = os.fspath(path) if not isinstance(path, int) else ""
        if not path or not isinstance(path, str):
            return
        writes = bool(re.search("[wax+]", mode or "")) or bool((flags or 0) & (os.O_WRONLY | os.O_RDWR))
        full = os.path.abspath(path)
        ext = os.path.splitext(full)[1].lower()
        if full.startswith(("/dev/", "/proc/", "/sys/", self.dir)) or ext in (
            ".pyc",
            ".py",
            ".so",
            ".pth",
            ".pyi",
            ".sqlite-journal",
        ):
            return
        inside = full.startswith(self.root)
        if any(d in self.skip for d in (full[len(self.root) :] if inside else full).split(os.sep)[:-1]) or (
            not inside and not writes
        ):
            return
        if not writes and ext not in (
            ".json",
            ".csv",
            ".txt",
            ".yaml",
            ".yml",
            ".toml",
            ".xml",
            ".md",
            ".html",
            ".tsv",
            ".parquet",
            ".jsonl",
            ".ini",
            ".cfg",
            ".env",
            ".xlsx",
            ".pkl",
            ".png",
            ".jpg",
            ".jpeg",
            ".pdf",
            ".log",
            ".dat",
        ):
            return
        self.thing(
            "saves" if writes else "reads",
            "file" if inside else "file in " + os.path.dirname(full),
            full[len(self.root) :].replace(os.sep, "/") if inside else os.path.basename(full),
            "adds to it" if "a" in (mode or "") else "",
        )

    def audit(self, event, args):
        try:
            if event == "open":
                self.file(args[0], args[1], args[2])
            elif event == "socket.bind" and isinstance(args[1], tuple):
                sock = args[0]
                self.local.bound = sock
            elif event == "socket.connect" and isinstance(args[1], tuple):
                f, depth = sys._getframe(1), 0
                while f and depth < 12:
                    if f.f_code.co_filename.endswith(("http/client.py", "http\\client.py")):
                        return
                    f, depth = f.f_back, depth + 1
                self.reach(args[1][0], args[1][1], "connects")
            elif event == "subprocess.Popen":
                call, me = self.current()
                if me >= 0:
                    self.write("launch", me)
            elif event == "sqlite3.connect":
                self.reach("SQLite " + os.path.basename(str(args[0])), 0, "opens")
        except Exception:
            pass

    def start(self):
        import http.client
        import socket

        agent = self
        send, listen = http.client.HTTPConnection.putrequest, socket.socket.listen

        def putrequest(self, method, url, *a, **k):
            try:
                agent.reach(self.host, self.port, "%s %s" % (method, str(url).split("?")[0][:60]))
            except Exception:
                pass
            return send(self, method, url, *a, **k)

        def listening(self, *a):
            out = listen(self, *a)
            try:
                agent.write("listen", self.getsockname()[1])
            except Exception:
                pass
            return out

        http.client.HTTPConnection.putrequest = putrequest
        sys.meta_path.insert(0, Listener(self))
        try:
            socket.socket.listen = listening
        except TypeError:
            pass
        sys.addaudithook(self.audit)
        if hasattr(os, "register_at_fork"):
            os.register_at_fork(after_in_child=self.forked)
        import atexit

        atexit.register(lambda: (self.tick(time.time()), self.fd is not None and self.write("bye")))
        if not self.monitor():
            threading.setprofile(self.hook)
            sys.setprofile(self.hook)

    # ── Python 3.12 and newer have a quicker way to listen ──
    def monitor(self):
        """Python stops telling us about code outside the project after its first call, so libraries run at full speed."""
        m = getattr(sys, "monitoring", None)
        tool = next((i for i in (4, 3) if m.get_tool(i) is None), None) if m else None
        if tool is None:
            return False
        m.use_tool_id(tool, "codemap")
        e, off, frame_of, codes = m.events, m.DISABLE, sys._getframe, self.codes

        def stack_for(code):
            """This thread's stack, or None if the code isn't part of the project."""
            try:
                info = codes[code]
            except KeyError:
                info = codes[code] = self.info(code)
            if info is None:
                return None
            try:
                return self.local.stack
            except AttributeError:
                self.local.stack = []
                return self.local.stack

        known, inside, burst = self.known, self.inside, self.BURST

        def starts(code, at, *_):
            # The short way, for calls that repeat too fast to describe one by one. They're only counted.
            me = known.get(code)
            if me is not None and not code.co_flags & 0x2A0 and not self.slow:
                stack = getattr(self.local, "stack", None)
                if stack and not stack[-1][3]:
                    key = (stack[-1][2], me)
                    n = self.used.get(key, 0) + 1
                    if n > burst and n & 15:  # every 16th goes the long way, which looks at the clock
                        self.used[key] = n
                        self.missed[key] = self.missed.get(key, 0) + 1
                        stack.append((code, None, me, False))
                        inside.set((None, me))
                        return
            stack = stack_for(code)
            if stack is None:
                return off
            try:
                self.called(frame_of(1), code, codes[code], stack)
            except Exception:  # never let a problem of ours reach your program
                pass

        def ends(kind):
            def left(code, at, value):
                stack = getattr(self.local, "stack", None)
                if (
                    stack
                    and len(stack) > 1
                    and stack[-1][0] is code
                    and stack[-1][1] is None
                    and not stack[-1][3]
                    and not code.co_flags & 0x2A0
                ):
                    stack.pop()
                    inside.set(stack[-1][1:3])
                    return
                stack = stack_for(code)
                if stack is None:
                    return None if kind == "fails" else off
                while len(stack) > 1 and stack[-1][0] is not code:
                    stack.pop()
                if stack and stack[-1][0] is code:
                    how = kind
                    if kind == "yields" and (
                        code.co_flags & 0x80
                        or code.co_flags & 0x200
                        and type(value).__name__ != "async_generator_wrapped_value"
                    ):
                        how = "waits"
                    try:
                        self.left(frame_of(1), None if kind == "fails" else value, stack.pop(), how)
                    except Exception:
                        pass

            return left

        def throws(code, at, error):  # an error sent into a paused generator: it carries on from there
            stack = stack_for(code)
            if stack is not None:
                try:
                    self.called(frame_of(1), code, codes[code], stack)
                except Exception:
                    pass

        for event, do in (
            (e.PY_START, starts),
            (e.PY_RESUME, starts),
            (e.PY_RETURN, ends("gives back")),
            (e.PY_YIELD, ends("yields")),
            (e.PY_UNWIND, ends("fails")),
            (e.PY_THROW, throws),
        ):
            m.register_callback(tool, event, do)
        self.events = e.PY_START | e.PY_RESUME | e.PY_RETURN | e.PY_YIELD | e.PY_UNWIND | e.PY_THROW
        m.set_events(tool, self.events)
        self.tool = tool
        return True

    def monitor_queries(self):
        """psycopg2 is written in C, so it can't be wrapped. Listen for its calls finishing instead."""
        m = sys.monitoring

        in_c = (
            types.BuiltinFunctionType,
            types.MethodDescriptorType,
        )  # only these: asking anything else for its name could run your code

        def calls(code, at, fn, first):
            return None if type(fn) in in_c and fn.__name__ in ("execute", "executemany") else m.DISABLE

        def done(code, at, fn, first):
            if type(fn) in in_c and fn.__name__ in ("execute", "executemany"):
                self.query_done(fn.__self__ if type(fn) is in_c[0] else first)

        m.register_callback(self.tool, m.events.CALL, calls)
        m.register_callback(self.tool, m.events.C_RETURN, done)
        m.set_events(self.tool, self.events | m.events.CALL)
