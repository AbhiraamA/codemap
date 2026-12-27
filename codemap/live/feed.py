"""Collects what every running program reports and turns it into one stream of steps."""

import json
import os
import re
import subprocess
import threading
import time
from collections import Counter, OrderedDict, deque

from ..compiled.problems import ProblemReader, crash
from ..recorders.python_recorder import brief
from ..trace.tracer import Call, Step
from ..ui import clean, ms
from .otel import otel_spans
from .pages import Pages
from .sql import read_sql

SERVICES = {
    5432: "Postgres",
    3306: "MySQL",
    6379: "Redis",
    27017: "MongoDB",
    1433: "SQL Server",
    5672: "RabbitMQ",
    9092: "Kafka",
    11211: "Memcached",
    9200: "Elasticsearch",
}


LOCAL = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "::"}


class LiveFeed:
    """Collects what every running program reports, in the same shape the replay uses."""

    KEEP = 20000
    main_file = None

    def __init__(self, folder, root=""):
        self.dir, self.files, self.steps, self.spawned = folder, {}, deque(maxlen=self.KEEP), []
        self.t0 = time.time()
        self.procs, self.ports, self.calls, self.seen, self.pairs = OrderedDict(), {}, {}, OrderedDict(), Counter()
        self.targets, self.news, self.skipped, self.launch = {}, [], set(), []
        self.spans, self.span_calls = [], {}
        self.version = 0
        self.roots, self.times, self.kept = deque(maxlen=3000), {}, OrderedDict()
        self.lock = threading.Lock()
        self.runs, self.owners, self.services, self.batch, self.launches = [], {}, {}, [], {}
        self.copies, self.checked, self.problems, self.memory = [], "", OrderedDict(), {}  # for programs we built
        self.reader = ProblemReader(self.copies)
        self.pages, self.notes = Pages(root), OrderedDict()  # what web pages report; what couldn't be followed, and why
        self.over = OrderedDict()  # calls that ended a moment ago: something they set off may still be coming
        self.alike, self.branches = {}, 0  # programs with the same name; calls kept in `roots`

    # ── OpenTelemetry, for every language without its own recorder ──
    def listen(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from socketserver import TCPServer

        feed = self

        class In(BaseHTTPRequestHandler):
            def do_POST(self):
                import zlib

                if self.path.startswith("/page/"):
                    h = self.headers
                    self.send_response(
                        feed.pages.take(
                            self.path,
                            h.get("Host"),
                            h.get("Content-Length") or "",
                            self.rfile.read,
                            h.get("User-Agent") or "",
                        )
                    )
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                try:
                    size = min(int(self.headers.get("Content-Length") or 0), 20_000_000)
                    body = self.rfile.read(size)
                    if "gzip" in (self.headers.get("Content-Encoding") or ""):
                        body = zlib.decompressobj(31).decompress(body, 50_000_000)
                    is_json = "json" in (self.headers.get("Content-Type") or "")
                    if self.path.rstrip("/").endswith("traces"):
                        got = otel_spans(body, is_json)
                        with feed.lock:
                            feed.spans += [(time.time(), s) for s in got]
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json" if is_json else "application/x-protobuf")
                    self.end_headers()
                    self.wfile.write(b"{}" if is_json else b"")
                except Exception:
                    self.send_error(400)

            def log_message(self, *a):
                pass

        class Server(ThreadingHTTPServer):
            def server_bind(self):
                """Python's own version also looks up this computer's name, which can take half a minute on a Mac."""
                TCPServer.server_bind(self)
                self.server_name, self.server_port = self.server_address[:2]

        for port in (4318, 0):
            try:
                self.server = Server(("127.0.0.1", port), In)
                break
            except OSError:
                continue
        self.server.daemon_threads = True
        self.otel_port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def take_spans(self):
        with self.lock:
            ready = [s for t, s in self.spans if time.time() - t > 0.4]  # wait a moment for parents to arrive
            self.spans = [(t, s) for t, s in self.spans if time.time() - t <= 0.4]
        ready.sort(key=lambda s: s["start"])
        for s in ready:
            service = str(s["res"].get("service.name") or "service")
            lang = str(s["res"].get("telemetry.sdk.language") or "")
            if not lang and service.startswith("unknown_service"):
                service = service.split(":")[-1]
            key = self.services.get(service) or self.run_for(service, s["res"])
            self.services[service] = key
            proc = self.procs.setdefault(
                key,
                dict(
                    name=service,
                    lang={
                        "go": "Go",
                        "java": "Java",
                        "dotnet": "C#",
                        "php": "PHP",
                        "rust": "Rust",
                        "cpp": "C++",
                        "nodejs": "Node",
                        "python": "Python",
                        "ruby": "Ruby",
                    }.get(lang, lang or "service"),
                    ports=set(),
                ),
            )
            a = s["attrs"]
            info = (
                service if not service.startswith("unknown_service") else self.procs[key]["name"],
                0,
                s["name"][:60],
            )
            by = self.span_calls.get(s["parent"])
            if not proc.get("lang") or proc["lang"] == "program":
                proc["lang"] = {
                    "go": "Go",
                    "java": "Java",
                    "dotnet": "C#",
                    "php": "PHP",
                    "rust": "Rust",
                    "cpp": "C++",
                }.get(lang, lang or "program")
            call = Call(info, by, key)
            self.span_calls[s["id"]] = call
            system = str(a.get("db.system.name") or a.get("db.system") or "")
            if system and by is not None and by.info:
                nice = {
                    "postgresql": "Postgres",
                    "mysql": "MySQL",
                    "sqlite": "SQLite",
                    "redis": "Redis",
                    "mongodb": "MongoDB",
                    "mssql": "SQL-Server",
                }.get(system, system)
                text = str(a.get("db.query.text") or a.get("db.statement") or "")
                place = (nice + " " + str(a.get("db.namespace") or a.get("db.name") or "")).strip()
                found = read_sql(text) if text else []
                if not found and (
                    a.get("db.collection.name") or a.get("db.sql.table") or a.get("db.mongodb.collection")
                ):
                    verb = str(a.get("db.operation.name") or a.get("db.operation") or "").lower()
                    found = [
                        (
                            "saves"
                            if re.match("insert|set|put|add", verb)
                            else "changes"
                            if re.match("update|modify", verb)
                            else "deletes"
                            if re.match("del|remove", verb)
                            else "reads",
                            str(a.get("db.collection.name") or a.get("db.sql.table") or a.get("db.mongodb.collection")),
                            "",
                        )
                    ]
                if found:
                    self.calls[(key, "otel")] = by
                    for op, table, what in found:
                        self.keep(key, "otel", by.info, op, place, table, what, s["start"])
                    self.span_calls[s["id"]] = by
                    continue
            given = next(
                (
                    str(a[k])
                    for k in (
                        "db.query.text",
                        "db.statement",
                        "url.path",
                        "http.target",
                        "http.route",
                        "http.url",
                        "url.full",
                        "messaging.destination.name",
                        "rpc.method",
                    )
                    if a.get(k)
                ),
                "",
            )
            code = a.get("http.response.status_code") or a.get("http.status_code")
            self.batch.append(Step("calls", s["start"] - self.t0, key, call, brief(given)[1:-1] if given else ""))
            self.batch.append(
                Step(
                    "fails" if s["failed"] else "gives back",
                    s["end"] - self.t0,
                    key,
                    call,
                    ("status %s, " % code if code else "") + ms(max(0, s["end"] - s["start"])),
                )
            )
        if len(self.span_calls) > 50000:
            self.span_calls = dict(list(self.span_calls.items())[-20000:])

    # ── programs without a recorder of ours ──
    def group(self, pid):
        """Which of the commands we started does this process belong to?"""
        pid = int(pid) if str(pid).isdigit() else None
        try:
            g = os.getpgid(pid) if pid else None
        except (OSError, ValueError, TypeError, AttributeError):
            return None
        return next((i for i, r in enumerate(self.runs) if r["proc"].pid == g), None)

    def run_box(self, i):
        key = "run:%d" % i
        self.procs.setdefault(key, dict(name=self.runs[i]["name"], lang="program", ports=set()))
        return key

    def run_for(self, service, res):
        """Match an OpenTelemetry service to the command that is sending it."""
        n = str(res.get("codemap.run", ""))
        i = int(n) if n.isdigit() and int(n) < len(self.runs) else self.group(res.get("process.pid"))
        if i is None:
            followed = {self.group(p.get("pid")) for p in self.procs.values() if p.get("pid")}
            spare = [
                n for n in range(len(self.runs)) if n not in followed and "run:%d" % n not in self.services.values()
            ]
            i = spare[0] if len(spare) == 1 else None
        return "otel:" + service if i is None else self.box_of_run(i)

    def box_of_run(self, i, pids=()):
        """The program this command started that we can see inside, or else a box for the command as a whole."""
        inside = [k for k, p in self.procs.items() if p.get("run") == i]
        return next(
            (k for k in inside if str(self.procs[k]["pid"]) in pids), inside[0] if inside else None
        ) or self.run_box(i)

    def owner(self, port):
        """Which of our programs is listening on this port?"""
        known = self.owners.get(port)
        if known and (known[0] is not None or time.time() - known[1] < 2):
            return known[0]
        pids = set()
        try:
            if os.path.exists("/proc/net/tcp"):
                want = set()
                for name in filter(os.path.exists, ("/proc/net/tcp", "/proc/net/tcp6")):
                    with open(name) as fh:
                        for line in fh.readlines()[1:]:
                            c = line.split()
                            if c[3] == "0A" and int(c[1].rsplit(":", 1)[1], 16) == port:
                                want.add("socket:[%s]" % c[9])
                for pid in filter(str.isdigit, os.listdir("/proc")):
                    if want and self.group(pid) is not None:
                        for fd in os.listdir("/proc/%s/fd" % pid):
                            try:
                                if os.readlink("/proc/%s/fd/%s" % (pid, fd)) in want:
                                    pids.add(pid)
                            except OSError:
                                pass
            else:
                out = subprocess.run(
                    ["lsof", "-nP", "-iTCP:%d" % port, "-sTCP:LISTEN", "-Fp"], capture_output=True, timeout=3
                )
                pids = {l[1:] for l in out.stdout.decode().split() if l.startswith("p")}
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        run = next((i for i in map(self.group, pids) if i is not None), None)
        found = self.box_of_run(run, pids) if run is not None else None
        self.owners[port] = (found, time.time())
        if found is not None:
            self.procs[found]["ports"].add(port)
        return found

    # ── our own recorders ──
    def poll(self):
        """Read whatever is new. Returns True if anything happened."""
        before = len(self.news)
        try:
            names = os.listdir(self.dir)
        except OSError:
            names = []
        for n in names:
            if not n.endswith(".log"):
                continue
            f = self.files.get(n)
            if f is None:
                f = self.files[n] = dict(fh=open(os.path.join(self.dir, n), "rb"), rest=b"", fns={}, key=n)
            data = f["fh"].read(2_000_000)
            if not data:
                continue
            lines = (f["rest"] + data).split(b"\n")
            f["rest"] = lines.pop()
            for line in lines:
                try:
                    self.read(f, json.loads(line))
                except (ValueError, KeyError, IndexError, TypeError):
                    pass
        for page, name, browser, m in self.pages.ready():
            try:
                self.read_page(page, name, browser, m)
            except (ValueError, KeyError, IndexError, TypeError):
                pass
        self.take_spans()
        self.found(self.reader.new())
        for key, p in list(self.procs.items()):  # which function started this program?
            if p.get("ppid") and not p.get("linked") and p["ppid"] in self.launches:
                p["linked"] = True
                self.spawned.append((self.launches[p["ppid"]], key))
                self.version += 1
        self.batch.sort(key=lambda s: s.time)
        for s in self.batch:
            self.happened(s)
        self.batch = []
        return len(self.news) > before

    def finish(self):
        """Everything has ended: read what's left."""
        time.sleep(0.1)
        self.poll()
        time.sleep(0.45)
        self.poll()
        self.found(self.reader.new(ended=True))
        for f in self.files.values():  # Windows can't delete files that are still open
            if f["fh"]:
                f["fh"].close()
        self.server.shutdown()
        self.server.server_close()

    def running(self):
        return any(r["proc"].poll() is None for r in self.runs)

    def found(self, problems):
        for p in problems:
            old = self.problems.get(p.key)
            if old:
                if p.kind == "leak":  # the rest is reported once for each place anyway
                    old.count += p.count
                    old.bytes += p.bytes
            else:
                self.problems[p.key] = p
                self.version += 1

    def crashed(self, name, code, run):
        """If the system stopped this program, note it, along with the last function it was in."""
        keys = [k for k, p in self.procs.items() if self.runs[run]["proc"].pid == p.get("pid")]
        last = next(
            (
                s.call.info
                for s in reversed(self.steps)
                if s.call.thread in keys and s.kind == "calls" and s.call.end is None and s.call.info[0] != "@"
            ),
            None,
        )
        p = crash(name, code, last) if code is not None and code < 0 else None
        if p:
            self.found([p])

    def held(self):
        """[(function, times allocated, bytes, blocks still held, bytes still held)], over every program."""
        out = {}
        for (_, info), n in self.memory.items():
            old = out.get(info, (0, 0, 0, 0))
            out[info] = tuple(a + b for a, b in zip(old, n))
        return [(info,) + n for info, n in out.items()]

    def read_page(self, page, name, browser, m):
        """The same messages, from a web page. Loading a page again gives it the same box, with calls of its own."""
        key = "page:%s:%s" % (browser, name)
        f = self.files.setdefault(page, dict(fns={}, key=key, fh=None))
        f["key"] = key
        self.procs.setdefault(key, dict(name=name, lang=browser, ports=set(), page=True))
        if m[0] == "step":
            m[2], m[4] = (page, m[2]), m[4] and (page, m[4])
        elif m[0] in ("out", "keep"):
            m[1] = (page, m[1])
        if m[0] == "bye":
            for k in [k for k in self.calls if k[0] == key and k[1][0] == page]:
                self.calls.pop(k).end = time.time() - self.t0
        elif m[0] != "hello":
            self.read(f, m)

    def read(self, f, m):
        kind, key = m[0], f["key"]
        if kind == "hello":
            name = os.path.basename(m[4].split(" ")[0]) if m[4].split(" ")[0].startswith("/") else m[4].split(" ")[0]
            args = [a for a in m[4].split(" ")[1:] if not a.startswith("-")]
            self.procs[key] = dict(
                name=clean(name),
                lang=m[3],
                pid=m[1],
                ppid=m[2],
                ports=set(),
                args=" ".join(args)[:40],
                run=self.group(m[1]),
            )
            f["pid"] = m[1]
            self.alike.setdefault((clean(name), m[3]), []).append(key)
        elif kind == "fn":
            f["fns"][m[1]] = (m[2], m[3], m[4])
        elif kind == "bye":  # it left through exit(), so main() never got to its last line
            now = max([s.time for s in self.batch[-50:] or list(self.steps)[-1:]] or [0])
            for k in [k for k in self.calls if k[0] == key]:
                c = self.calls.pop(k)
                if c.end is None and c.start is not None:
                    c.end = max(now, c.start)
        elif kind == "memory":
            self.memory[(key, f["fns"][m[1]])] = tuple(m[2:6])
        elif kind == "launch":
            self.launches[f["pid"]] = f["fns"][m[1]]
        elif kind == "listen":
            self.ports[m[1]] = key
            self.procs[key]["ports"].add(m[1])
            self.version += 1
        elif kind == "browser":
            if m[1] == "on":  # "vite" says more than where npm keeps it
                self.procs[key]["name"] = clean(m[2])
            else:
                self.notes["Couldn't follow the browser part: " + clean(m[2])] = True
        elif kind == "skip":
            self.skipped.add(m[1])
        elif kind == "count":
            a, b = f["fns"].get(m[1]), f["fns"][m[2]]
            self.tally(a or ("thread", key), b, m[3])
        elif kind == "step":
            _, what, cid, fid, pid, pfid, at, thread, data = m
            k = (key, cid)
            if what == "calls":
                up = self.calls.get((key, pid)) or self.over.get((key, pid)) if pid is not None else None
                if up is None and pfid >= 0:
                    up = Call(f["fns"][pfid], None, key)  # its details were skipped, but we know which it was
                call = self.calls[k] = Call(f["fns"][fid], up, key)
            else:
                call = self.calls.get(k) if what == "yields" else self.calls.pop(k, None)
                if call is None:
                    return
                if what != "yields":
                    self.over[k] = call
                    if len(self.over) > 5000:
                        self.over.popitem(last=False)
            self.batch.append(Step(what, at - self.t0, key, call, clean(data)))
        elif kind == "sql":
            _, cid, fid, system, where, text, params, at, n = m
            for op, table, what in read_sql(text, params):
                self.keep(key, cid, f["fns"][fid], op, (system + " " + where).strip(), table, what, at, n)
        elif kind == "keep":
            _, cid, fid, op, place, name, what, at, n = m
            self.keep(key, cid, f["fns"][fid], op, place, name, what, at, n)
        elif kind == "out":
            _, cid, fid, host, port, label, at = m
            up = self.calls.get((key, cid)) or self.over.get((key, cid)) or Call(f["fns"][fid], None, key)
            info = ("@", port, host) + (("link",) if label in ("connects", "opens") else ())
            self.target(info)
            self.batch.append(Step("calls", at - self.t0, key, Call(info, up, key), clean(label)))

    def keep(self, key, cid, by, op, place, name, what, at, n=1):
        """Something was saved or looked up: a table, a file, a key."""
        up = self.calls.get((key, cid)) or self.over.get((key, cid)) or Call(by, None, key)
        info = ("@", "store", place, name)
        call = Call(info, up, key)
        self.batch.append(Step("calls", at - self.t0, key, call, op + (" " + clean(what) if what else "")))
        k = self.kept.setdefault(
            info, dict(info=info, n=Counter(), who=Counter(), writers=Counter(), readers=Counter(), last=None)
        )
        k["n"][op] += n
        k["who"][by[2]] += n
        k["readers" if op == "reads" else "writers"][by[2]] += n
        if op != "reads" and n:
            k["last"] = (call, op, clean(what))
            call.start = at - self.t0

    def box(self, key):
        """Which program's box this one is shown in. A test suite can start the same program hundreds of times: those share one."""
        p = self.procs.get(key)
        same = self.alike.get((p["name"], p["lang"]), ()) if p and not p["ports"] else ()
        return same[0] if len(same) > 4 else key

    def tally(self, a, b, n=1):
        new = b not in self.seen or (a, b) not in self.pairs
        self.seen[b] = self.seen.get(b, 0) + n
        self.pairs[(a, b)] += n
        if new:
            self.version += 1

    def happened(self, step):
        c = step.call
        if step.kind == "calls":
            c.start, c.given = step.time, step.data
            if c.parent is None:
                self.roots.append(c)
            elif len(c.parent.kids) < 3000:
                c.parent.kids.append(c)
                self.branches += 1
                if self.branches > 600_000:  # enough memory: let go of the oldest half
                    for _ in range(len(self.roots) // 2):
                        self.roots.popleft()
                    self.branches = 300_000
        elif step.kind in ("gives back", "fails"):
            c.end = step.time
            if c.start is not None:
                t = self.times.setdefault(c.info, [0, 0.0])
                t[0] += 1
                t[1] += c.end - c.start
        self.steps.append(step)
        self.news.append(step)
        if step.kind == "calls":
            self.tally(step.call.parent.info if step.call.parent else ("thread", step.call.thread), step.call.info)

    def target(self, info):
        """What is on the other end of a connection: one of your programs, a known database, or a host."""
        if info[1] == "store":
            return ("store", info[3], info[2])
        port, host = info[1], info[2]
        if host.lower() in LOCAL and port in self.ports:
            return ("thread", self.ports[port])
        mine = self.owner(port) if host.lower() in LOCAL and port and self.runs else None
        if mine is not None:
            return ("thread", mine)
        if host.startswith("SQLite"):
            return ("ext", clean(host))
        name = SERVICES.get(port)
        where = "" if host.lower() in LOCAL else clean(host)
        return ("ext", " ".join(x for x in (name, where) if x) or "port %d" % port)
