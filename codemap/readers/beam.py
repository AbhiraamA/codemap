"""Reads Elixir and Erlang by patterns: modules, functions, pipes, processes and the messages between them."""

import re
from collections import defaultdict

from ..paths import join
from .spots import add, innermost, set_up_triggers
from .syntax import Brackets, blank

CLOSES = {"(": ")", "[": "]", "{": "}", "<": ">"}
EX_TOKEN = re.compile(
    r"#[^\n]*|~([a-z]|[A-Z][A-Z\d]*)(\"\"\"|'''|[/|\"'(\[{<])|\"\"\"|'''|[\"']|(?<![\w?!)\]])\?(?:\\.|.)", re.S
)
ERL_TOKEN = re.compile(r"%[^\n]*|\"\"\".*?\n\s*\"\"\"|\"(?:\\.|[^\"\\])*\"?|'(?:\\.|[^'\\\n])*'?|\$(?:\\.|.)", re.S)
MODULE = r"(?:__MODULE__|(?:[A-Z]\w*\.)*[A-Z]\w*|:[a-z]\w*)"
NAME = r"[a-z_]\w*[?!]?"
OPERATORS = (
    "do|end|fn|when|and|or|not|in|else|rescue|catch|after|if|unless|case|cond|with|for|try|receive|quote|raise|unquote"
)
NOT_CALLS = set(
    (OPERATORS + "|def|defp|defmodule|defmacro|defmacrop|defdelegate|defstruct|defexception|defprotocol|defimpl|defguard"
    "|defguardp|alias|import|require|use|super|throw|test|describe|setup|setup_all|assert|refute|binding|send|self"
    "|spawn|spawn_link|is_nil|elem|hd|tl|length|to_string|inspect|unquote_splicing|begin|of|fun|receive|bnot|div|rem"
    "|andalso|orelse|xor|band|bor").split("|")
)  # fmt: skip
STANDARD = set(
    """Access Agent Application Atom Base Behaviour Bitwise Calendar Code Collectable Config Date DateTime Dict
    DynamicSupervisor Duration Enum Enumerable Exception ExUnit File Float Function GenEvent GenServer GenStage IEx IO
    Inspect Integer Kernel Keyword List Logger Macro Map MapSet Mix Module NaiveDateTime Node OptionParser PartitionSupervisor
    Path Port Process Protocol Range Record Regex Registry Set Stream String StringIO Supervisor System Task Time Tuple
    URI Version ArgumentError RuntimeError KeyError EEx""".split()
)
CALLBACKS = {"call": "handle_call", "cast": "handle_cast", "send": "handle_info", "send_request": "handle_call"}


def strip_elixir(src):
    """(source without comments, source without comments or string contents, [(place, component used in a template)])"""
    a, b, used, pos = [], [], [], 0
    while True:
        m = EX_TOKEN.search(src, pos)
        if not m:
            a.append(src[pos:])
            b.append(src[pos:])
            return "".join(a), "".join(b), used
        s, t = m.start(), m.group()
        a.append(src[pos:s])
        b.append(src[pos:s])
        if t[0] == "#":
            pos = m.end()
            a.append(blank(t))
            b.append(blank(t))
        elif t[0] == "?":
            pos = m.end()
            a.append(t)
            b.append("0" + blank(t[1:]))
        else:
            kind = m.group(1) or ""
            quote = m.group(2) or t
            pos, spans = string_end(src, m.end(), CLOSES.get(quote, quote), not kind[:1].isupper())
            if kind in ("H", "LVN"):
                spans, used_here = template(src, m.end(), pos)
                used += used_here
            a.append(src[s:pos])
            at = s
            for x, y in spans:
                b.append(hidden(src[at:x], at == s))
                b.append(strip_elixir(src[x:y])[1])
                at = y
            b.append(hidden(src[at:pos], at == s))


def hidden(text, first):
    """A piece of a string without what's in it. It starts with a quote, so it still counts as an argument."""
    return ('"' if first and text else "") + blank(text[1:] if first else text)


def string_end(s, i, close, fills):
    """Where a string that ends with `close` ends, and the #{...} spans in it."""
    spans, n = [], len(s)
    while i < n:
        if s[i] == "\\":
            i += 2
        elif s.startswith(close, i):
            return i + len(close), spans
        elif fills and s.startswith("#{", i):
            j = brace_end(s, i + 2)
            spans.append((i + 2, j))
            i = j + 1
        else:
            i += 1
    return n, spans


def brace_end(s, i):
    depth, n = 1, len(s)
    while i < n:
        m = EX_TOKEN.match(s, i)
        if s[i] == "{":
            depth += 1
        elif s[i] == "}":
            depth -= 1
            if not depth:
                return i
        elif m and m.group()[0] not in "?#":
            quote = m.group(2) or m.group()
            i = string_end(s, m.end(), CLOSES.get(quote, quote), not (m.group(1) or "a")[:1].isupper())[0]
            continue
        i += 1
    return n


def template(src, a, b):
    """A HEEx template: the spans with code in them, and the components it uses."""
    spans, i = [], a
    while i < b:
        if src.startswith("<%!--", i):
            i = max(src.find("--%>", i, b), i) + 4
        elif src.startswith("<%", i):
            j = src.find("%>", i, b)
            j = b if j < 0 else j
            spans.append((i + 2 + (src[i + 2 : i + 3] == "="), j))
            i = j + 2
        elif src[i] == "{":
            j = min(brace_end(src, i + 1), b)
            spans.append((i + 1, j))
            i = j + 1
        else:
            i += 1
    used = [
        (m.start(1), m.group(1)) for m in re.compile(r"<(\.[a-z_]\w*[?!]?|[A-Z][\w.]*\.[a-z_]\w*)").finditer(src, a, b)
    ]
    return spans, used


def strip_erlang(src):
    a, b, pos = [], [], 0
    for m in ERL_TOKEN.finditer(src):
        t = m.group()
        a.append(src[pos : m.start()])
        b.append(src[pos : m.start()])
        pos = m.end()
        a.append(blank(t) if t[0] == "%" else t)
        if t[0] == "'" and re.match(r"'[\w.@]+'$", t):
            b.append(t)  # an ordinary name, in quotes
        else:
            b.append(blank(t) if t[0] == "%" else ("0" if t[0] == "$" else '"') + blank(t[1:]))
    return "".join(a) + src[pos:], "".join(b) + src[pos:]


class BeamReader:
    def __init__(self, p):
        self.p = p
        self.files = [f for f in p.files.values() if f.lang in ("ex", "erl")]

    def run(self):
        if not self.files:
            return
        self.modules, self.parts = {}, defaultdict(dict)  # name -> its class, class -> {(function, arity): Fn}
        for f in self.files:
            f.heads, f.aliases, f.imported, f.uses, f.used, f.mods = set(), {}, [], [], [], []
            if f.lang == "ex":
                f.text, f.code, f.used = strip_elixir(f.src)
            else:
                f.text, f.code = strip_erlang(f.src)
            f.br = Brackets(f.code)
            (self.elixir if f.lang == "ex" else self.erlang)(f)
        for f in self.files:
            self.imports(f)
        for f in self.files:
            self.triggers(f)
        self.config()
        for f in self.files:
            self.calls(f)

    # ── what is defined ──
    def module(self, f, name, at, a, b):
        cls = add(f, name, "class", at, a, b)
        self.modules.setdefault(name, cls)
        f.mods.append(cls)
        return cls

    def function(self, f, cls, name, arity, least, a, b):
        """Adds a function, or one more clause to the one above it."""
        known = self.parts[cls] if cls else {}
        old = known.get((name, arity))
        if old:
            old.b, old.end = max(old.b, b), max(old.end, f.line_at(max(a, b - 1)))
            return old
        fn = add(f, name, "method" if cls else "func", a, a, b, cls)
        fn.exact, fn.least = arity, least
        known[(name, arity)] = fn
        return fn

    def blocks(self, f):
        """do -> its end, and fn -> its end."""
        f.ends, stack = {}, []
        for m in re.finditer(r"(?<![\w.:@&])(do|fn|end)\b(?![:?!])", f.code):
            if m.group(1) != "end":
                stack.append(m.start())
            elif stack:
                f.ends[stack.pop()] = m.end()
        for i in stack:
            f.ends[i] = len(f.code)

    def finish(self, f, at, k):
        """Where a definition that starts at `at` ends. Its head has been read up to k."""
        code, n = f.code, len(f.code)
        i = k
        while i < n:
            c = code[i]
            if c in "([{":
                i = f.br.close.get(i, n) + 1
            elif i in f.ends and code[i] == "d":
                return f.ends[i]
            elif re.compile(r"\bdo:").match(code, i) or (
                c == "\n" and not re.search(r"(,|\bwhen|\\\\|\band|\bor|=)\s*$", code[max(k, i - 90) : i])
            ):
                break
            else:
                i += 1
        # Written on one line, or continued on lines that are further to the right.
        line = code.rfind("\n", 0, at) + 1
        indent = at - line
        for m in re.compile(r"^([ \t]*)\S", re.M).finditer(code, code.find("\n", i) + 1 or n):
            if len(m.group(1)) <= indent:
                end = m.start()
                while code[end - 2 : end - 1] in ("\n", " ", "\t"):  # blank lines don't belong to it
                    end -= 1
                return end
        return n

    def elixir(self, f):
        self.blocks(f)
        code, text, spans = f.code, f.text, []
        for m in re.finditer(r"(?<![\w.:@])(defmodule|defprotocol|defimpl)\s*\(?\s*(" + MODULE + r")", code):
            k = next((i for i in sorted(f.ends) if i > m.end() and code[i] == "d"), None)
            if k is None:
                continue
            around = [s for s in spans if s[0] < m.start() < s[1]]
            name = m.group(2)
            if m.group(1) == "defimpl":
                who = re.search(r"\bfor:\s*\[?\s*(" + MODULE + ")", code[m.end() : k])
                name += "." + (self.full(f, who.group(1), around) if who else around[-1][2].name if around else "Any")
            elif around:
                name = around[-1][2].name + "." + name
                f.aliases.setdefault(m.group(2).split(".")[0], around[-1][2].name + "." + m.group(2).split(".")[0])
            cls = self.module(f, name, m.start(), m.start(), f.ends[k])
            cls.moments = []
            spans.append((m.start(), f.ends[k], cls))
        f.spans = spans
        for m in re.finditer(
            r"(?<![\w.:@])(def|defp|defmacro|defmacrop|defdelegate|defguard|defguardp)[ \t(]+(?:unquote\()?("
            + NAME
            + r")(?=[\s(,)]|$)",
            code,
        ):
            cls = self.owner(f, m.start())
            if cls is None or m.group(2) in ("unquote", "when"):
                continue
            k = m.end()
            args = []
            if code[k : k + 1] == "(":
                args = self.arguments(f, k)
                k = f.br.close.get(k, k) + 1
            least = len([1 for a in args if "\\\\" not in a])
            fn = self.function(f, cls, m.group(2), len(args), least, m.start(), self.finish(f, m.start(), k))
            fn.private = m.group(1) in ("defp", "defmacrop", "defguardp")
            f.heads.add(m.start(2))
            f.heads.add(m.start(1))
            if m.group(1) == "defdelegate":
                to = re.compile(r"\bto:\s*(" + MODULE + r")(?:.{0,40}?\bas:\s*:(\w+[?!]?))?", re.S).search(
                    code, k, fn.b
                )
                if to:
                    fn.delegate = (to.group(1), to.group(2) or m.group(2), len(args), to.start(1))
            said = re.match(r"\(\s*\"([^\"\n]+)\"", text[m.end(2) : k])
            if said:
                cls.moments.append((m.group(2), len(args), said.group(1), m.start(), fn))
        groups = [
            (m.start(), f.ends[k], m.group(1))
            for m in re.finditer(r"(?<![\w.:@])describe\s*\(?\s*\"([^\"\n]*)\"\s*,?\s*(?=do\b)", text)
            for k in [m.end()]
            if k in f.ends
        ]
        for m in re.finditer(r"(?<![\w.:@])(?:test|property)\s*\(?\s*\"([^\"\n]*)\"[^\n]*?\s(?=do\b)", text):
            cls = self.owner(f, m.start())
            if cls is not None and m.end() in f.ends:
                group = next((g for a, b, g in groups if a < m.start() < b), "")
                self.function(
                    f, cls, "test " + (group + " " if group else "") + m.group(1), 1, 1, m.start(), f.ends[m.end()]
                )

    def owner(self, f, at):
        inside = [s for s in f.spans if s[0] <= at < s[1]]
        return inside[-1][2] if inside else None

    def erlang(self, f):
        code = f.code
        name = re.search(r"^\s*-\s*module\s*\(\s*'?([\w.@]+)'?\s*\)", code, re.M)
        cls = None
        if name or f.src.startswith("#!"):
            cls = self.module(
                f, name.group(1) if name else f.base.replace(".", "_"), name.start() if name else 0, 0, len(code)
            )
            cls.moments = []
            cls.line = f.line_at(name.start(1)) if name else 1
        f.spans = [(0, len(code), cls)] if cls else []
        i, n = max(code.find("\n"), 0) if f.src.startswith("#!") else 0, len(code)
        while i < n:
            start = re.compile(r"\s*").match(code, i).end()
            i = start
            while i < n:  # a form ends with a dot that has space after it
                c = code[i]
                if c in "([{":
                    i = f.br.close.get(i, n) + 1
                elif c == "." and (i + 1 >= n or code[i + 1].isspace()):
                    break
                else:
                    i += 1
            m = re.compile(r"('[^'\n]+'|[a-z][\w@]*)\s*\(").match(code, start)
            if m:
                k = m.end() - 1
                args = len(self.arguments(f, k))
                fn = self.function(f, cls, m.group(1).strip("'"), args, args, start, min(i + 1, n))
                own = re.compile(r"(?<![\w@:?.])" + re.escape(m.group(1)) + r"\s*\(")
                for c in own.finditer(code, start, i):
                    before = code[max(start, c.start() - 90) : c.start()].rstrip()
                    if not before or before[-1] == ";" and f.br.around(c.start()) < start:
                        f.heads.add(c.start())  # the start of each clause
                fn.private = False
            elif code.startswith("-", start):
                f.heads.update(range(start, start + 1))
                if not re.compile(r"-\s*define\b").match(code, start):
                    f.skips = getattr(f, "skips", []) + [(start, i)]
            i += 1

    def arguments(self, f, k):
        """The arguments, as written, in the brackets that open at k."""
        code, end = f.code, f.br.close.get(k, len(f.code))
        out, at, i = [], k + 1, k + 1
        while i < end:
            c = code[i]
            if c in "([{":
                i = f.br.close.get(i, end) + 1
            elif i in getattr(f, "ends", ()):
                i = f.ends[i]
            elif code.startswith("<<", i):
                i = max(code.find(">>", i, end), i) + 2
            elif c == ",":
                out.append(code[at:i])
                i += 1
                at = i
            else:
                i += 1
        if out or code[at:end].strip():
            out.append(code[at:end])
        return out

    # ── which file uses which ──
    def full(self, f, name, around=(), at=None):
        """The whole name of a module, as it's written in this file."""
        name = name.lstrip(":")
        if name == "__MODULE__" or name.startswith("__MODULE__."):
            own = around[-1][2] if around else self.owner(f, at) if at is not None else None
            return (own.name if own else "") + name[10:]
        first, _, rest = name.partition(".")
        if first in f.aliases:
            return f.aliases[first] + ("." + rest if rest else "")
        return name

    def imports(self, f):
        code = f.code
        if f.lang == "erl":
            for m in re.finditer(r"^\s*-\s*import\s*\(\s*(\w+)", code, re.M):
                f.imported.append(m.group(1))
            for m in re.finditer(r"^\s*-\s*include(?:_lib)?\s*\(\s*\"([^\"\n]+)\"", f.text, re.M):
                tail = m.group(1).rsplit("/", 1)[-1]
                near = [join(f.dir, m.group(1)), join(f.dir, "../include/" + m.group(1))]
                hit = next((r for r in near if r in self.p.files), None) or next(
                    (g.rel for g in self.files if g.base == tail), None
                )
                self.p.use(f, hit)
            return
        for m in re.finditer(r"(?<![\w.:@])alias\s+(" + MODULE + r")(?:\.\{([^}]*)\}|\s*,\s*as:\s*(\w+))?", code):
            whole = self.full(f, m.group(1), at=m.start())
            if m.group(2) is not None:
                for x in re.findall(r"[A-Z][\w.]*", m.group(2)):
                    f.aliases[x.split(".")[-1]] = whole + "." + x
            else:
                f.aliases[m.group(3) or whole.split(".")[-1]] = whole
        for m in re.finditer(r"(?<![\w.:@])(import|use|require)\s+(" + MODULE + r")(?:\s*,\s*:(\w+))?", code):
            whole = self.full(f, m.group(2), at=m.start())
            mod = self.modules.get(whole)
            if m.group(1) != "require":
                f.imported.append(whole)
            if mod is None:
                if whole.split(".")[0] not in STANDARD:
                    f.external[whole.split(".")[0]] += 1
                continue
            self.p.use(f, mod.file.rel, whole)
            if m.group(1) == "use":
                f.uses.append((mod, m.group(3), m.start()))

    def sees(self, f):
        """The modules whose functions this file can use by their name alone."""
        if not hasattr(f, "seen"):
            f.seen = list(f.imported)
            for mod, *_ in f.uses:  # `use MyAppWeb, :controller` brings in what MyAppWeb imports
                f.seen += [x for x in mod.file.imported if x not in f.seen]
        return f.seen

    # ── what starts it ──
    def is_server(self, cls):
        return any((n, a) in self.parts[cls] for n, a in (("handle_call", 3), ("handle_cast", 2), ("handle_info", 2)))

    def triggers(self, f):
        p, code, text = self.p, f.code, f.text
        for cls in f.mods:
            fns = self.parts[cls]
            inner = f.text[cls.a : cls.b]
            web = "LiveView" in inner or ":live_view" in inner or ":live_component" in inner
            if self.is_server(cls) and ("init", 1) in fns and not web and not f.test:
                p.trigger("Background jobs", "process " + cls.name, f, fns[("init", 1)].line, fns[("init", 1)])
            for name, arity, said, at, fn in getattr(cls, "moments", ()):
                if name == "handle_event" and web:
                    p.trigger("Events", "'%s' in %s" % (said, cls.name.split(".")[-1]), f, f.line_at(at), fn)
            if re.search(r"\buse\s+Oban\.Worker\b", inner) and ("perform", 1) in fns:
                p.trigger("Background jobs", "job " + cls.name, f, fns[("perform", 1)].line, fns[("perform", 1)])
            if cls.name.startswith("Mix.Tasks.") and ("run", 1) in fns:
                words = [re.sub(r"(?<=[a-z\d])(?=[A-Z])", "_", x).lower() for x in cls.name.split(".")[2:]]
                p.trigger("Commands", "mix " + ".".join(words), f, fns[("run", 1)].line, fns[("run", 1)])
            if f.lang == "erl" and f.src.startswith("#!") and ("main", 1) in fns:
                p.trigger("Main programs", "escript " + f.rel, f, fns[("main", 1)].line, fns[("main", 1)])
        if (
            f.lang == "ex"
            and f.rel.endswith(".exs")
            and not f.test
            and f.base not in ("mix.exs", ".formatter.exs", "test_helper.exs")
        ):
            if "config" not in f.rel.split("/")[:-1] and not re.search(r"(^|/)priv/|(^|/)\.", f.rel):
                p.trigger("Main programs", "elixir " + f.rel, f, 1, f.module)
        if f.lang == "ex" and re.search(
            r"(?<![\w.])use\s+(?:Phoenix\.Router|Plug\.Router|[\w.]+\s*,\s*:router)\b", code
        ):
            self.routes(f)
        if f.lang == "erl":
            for m in re.finditer(r"\{\s*\"(/[^\"\n]*)\"\s*,\s*([a-z]\w*)\s*,", text):
                mod = self.modules.get(m.group(2))
                if mod is not None and ("init", 2) in self.parts[mod]:
                    fn = self.parts[mod][("init", 2)]
                    p.trigger("Web requests", m.group(1), fn.file, fn.line, fn)

    def routes(self, f):
        code, text, p = f.code, f.text, self.p
        scopes = []
        for m in re.finditer(r"(?<![\w.:@])(scope|live_session)\b([^\n]*?)\s(?=do\b)", text):
            if m.end() in f.ends:
                said = m.group(2)
                path = re.search(r"\"([^\"]*)\"", said) if m.group(1) == "scope" else None
                mod = re.search(r"(?:,|^|alias:)\s*(" + MODULE + r")", said) if m.group(1) == "scope" else None
                scopes.append((m.start(), f.ends[m.end()], path.group(1) if path else "", mod.group(1) if mod else ""))
        for m in re.finditer(
            r"(?<![\w.:@])(get|post|put|patch|delete|options|head|live|resources|forward|match)[\s(]+\"([^\"\n]*)\"(?:\s*,\s*(?:to:\s*)?("
            + MODULE + r"))?(?:\s*,\s*:(\w+[?!]?))?([^\n]*)", text
        ):  # fmt: skip
            around = [s for s in scopes if s[0] < m.start() < s[1]]
            path = "/" + "/".join(x.strip("/") for x in [s[2] for s in around] + [m.group(2)] if x.strip("/"))
            verb, line = m.group(1), f.line_at(m.start())
            label = "%s %s" % ({"live": "LIVE", "forward": "ANY", "match": "ANY"}.get(verb, verb.upper()), path)
            f.heads.add(m.start(1))
            if not m.group(3):
                k = next((i for i in sorted(f.ends) if i >= m.end(2) and code[i] == "d"), None)
                if k is not None and "\n" not in code[m.end(2) : k]:  # Plug: get "/" do ... end
                    t = add(f, label, "trigger", m.start(), m.start(), f.ends[k])
                    p.trigger("Web requests", label, f, line, t)
                continue
            full = ".".join([s[3] for s in around if s[3]] + [m.group(3)])
            mod = self.modules.get(full) or self.modules.get(self.full(f, m.group(3), at=m.start()))
            fns = self.parts[mod] if mod is not None else {}
            if verb == "resources":
                some = re.search(r"\b(only|except):\s*(?:\[([^\]]*)\]|~w\(([^)]*)\)a)", m.group(5))
                listed = set(re.findall(r"\w+", (some.group(2) or some.group(3) or "") if some else ""))
                for action, v, tail in (
                    ("index", "GET", ""), ("new", "GET", "/new"), ("show", "GET", "/:id"), ("create", "POST", ""),
                    ("edit", "GET", "/:id/edit"), ("update", "PATCH", "/:id"), ("delete", "DELETE", "/:id"),
                ):  # fmt: skip
                    if some and (action in listed) != (some.group(1) == "only"):
                        continue
                    fn = fns.get((action, 2))
                    if fn or some:
                        p.trigger("Web requests", v + " " + path + tail, f, line, fn)
                continue
            fn = fns.get((m.group(4), 2)) or next(
                (fns[k] for k in (("mount", 3), ("render", 1), ("call", 2)) if k in fns), None
            )
            p.trigger("Web requests", label, f, line, fn or mod)

    def config(self):
        """mix.exs and *.app.src say which module starts the application."""
        for f in self.files:
            if f.base == "mix.exs":
                for m in re.finditer(r"\bmod:\s*\{\s*(" + MODULE + r")|\bmain_module:\s*(" + MODULE + ")", f.code):
                    mod = self.modules.get(m.group(1) or m.group(2))
                    fn = mod and self.parts[mod].get(("start", 2) if m.group(1) else ("main", 1))
                    if fn:
                        label = "mix run" if m.group(1) else "escript"
                        self.p.trigger("Main programs", "%s (%s)" % (label, mod.name), fn.file, fn.line, fn)
        for d in sorted({f.dir for f in self.files if f.lang == "erl"}):
            for name in self.p.listing(d):
                if name.endswith((".app.src", ".app.src.script")):
                    m = re.search(
                        r"\{\s*mod\s*,\s*\{\s*'?([\w.]+)'?", re.sub(r"%[^\n]*", "", self.p.read(join(d, name)))
                    )
                    mod = self.modules.get(m.group(1)) if m else None
                    fn = mod and self.parts[mod].get(("start", 2))
                    if fn:
                        self.p.trigger("Main programs", "application " + name.split(".")[0], fn.file, fn.line, fn)

    # ── what calls what ──
    def get(self, name, fn, arity):
        """The function with this name in a module. Arity is None when we can't tell how much it's given."""
        mod = self.modules.get(name)
        if mod is None:
            return None
        fns = self.parts[mod]
        if (fn, arity) in fns:
            return fns[(fn, arity)]
        same = [x for (n, _), x in fns.items() if n == fn]
        fit = [x for x in same if arity is None or x.least <= arity <= x.exact]
        return min(fit, key=lambda x: x.exact) if fit else None

    def arity(self, f, k, at):
        """How many arguments a call gets, with one more if something is piped into it. None if there are no brackets."""
        if f.code[k : k + 1] != "(":
            return None
        return len(self.arguments(f, k)) + self.piped(f, at)

    def piped(self, f, at):
        return f.lang == "ex" and f.code[max(0, at - 200) : at].rstrip().endswith("|>")

    def calls(self, f):
        code, ex, spots = f.code, f.lang == "ex", []  # spot: (place, module or None, name, arity, how)
        skips = getattr(f, "skips", [])
        hush = lambda at: any(a <= at < b for a, b in skips)
        remote = (
            r"(?<![\w.@])(" + MODULE + r")\.(" + NAME + ")"
            if ex
            else r"(?<![\w@?'])(\?MODULE|'[^'\n]+'|[a-z]\w*)\s*:\s*('[^'\n]+'|[a-z]\w*)(?=\s*[(/])"
        )
        for m in re.finditer(remote, code):
            if hush(m.start()):
                continue
            mod, name, k = self.name(f, m.group(1), m.start()), m.group(2).strip("'"), m.end()
            handed = (
                re.compile(r"/(\d+)").match(code, k)
                if re.search(r"(&|\bfun)\s*$", code[max(0, m.start() - 8) : m.start()])
                else None
            )
            k = k if ex else re.compile(r"\s*").match(code, k).end()
            how = "passes" if handed else "calls"
            arity = int(handed.group(1)) if handed else self.arity(f, k, m.start())
            if mod in self.modules:
                spots.append((m.start(), mod, name, arity, how))
            else:
                self.processes(f, spots, mod, name, k, m.start())
                if ex and mod.split(".")[0] not in STANDARD and mod[:1].isupper():
                    f.external[mod.split(".")[0]] += 1
        own = {n for cls in f.mods for n, _ in self.parts[cls]}
        local = r"(?<![\w.@:%?'&])(" + NAME + r")(?=\()" if ex else r"(?<![\w.@:?'#])('[^'\n]+'|[a-z][\w@]*)\s*(?=\()"
        for m in re.finditer(local, code):
            name = m.group(1).strip("'")
            if m.start() in f.heads or hush(m.start()) or name in NOT_CALLS and name not in own:
                if name in ("send", "spawn", "spawn_link", "spawn_monitor") and not hush(m.start()):
                    self.processes(f, spots, "", name, m.end(), m.start())
                continue
            spots.append((m.start(), None, name, self.arity(f, m.end(), m.start()), "calls"))
        for m in re.finditer(
            r"&(" + NAME + r")/(\d+)" if ex else r"(?<!\w)fun\s+('[^'\n]+'|[a-z]\w*)\s*/\s*(\d+)", code
        ):
            spots.append((m.start(1), None, m.group(1).strip("'"), int(m.group(2)), "passes"))
        if ex:
            for m in re.finditer(r"&(" + NAME + r")(?=\()", code):
                spots.append((m.start(1), None, m.group(1), self.arity(f, m.end(), m.start()), "calls"))
            for m in re.finditer(r"\|>\s*(" + NAME + r")(?![\w(.?!:])", code):
                spots.append((m.start(1), None, m.group(1), 1, "calls"))
            known = "|".join(
                sorted(
                    (re.escape(n) for n in own if re.match(NAME + "$", n) and n not in NOT_CALLS), key=len, reverse=True
                )
            )
            if known:  # `log item, 2`: a call without brackets, if it's a function of this module
                free = r"(?<![\w.@:%&?|])(" + known + r")[ \t]+(?!(?:" + OPERATORS + r")\b)(?=[\w\"'%\[{&@~]|:\w)"
                for m in re.finditer(free, code):
                    if m.start() not in f.heads and not re.search(
                        r"\bdef\w*\s*$", code[max(0, m.start() - 14) : m.start()]
                    ):
                        spots.append((m.start(), None, m.group(1), None, "calls"))
            for at, name in f.used:
                mod, _, part = name.rpartition(".")
                spots.append((at, self.name(f, mod, at) if mod else None, part, 1, "calls"))
        for m in re.finditer(
            r"(?<![\w.@])(" + MODULE + r")\s*,\s*:(" + NAME + r")\s*,\s*(\[)"
            if ex
            else r"(?<![\w@'])(\?MODULE|[a-z]\w*)\s*,\s*([a-z]\w*)\s*,\s*(\[)",
            code,
        ):  # spawn(Shop, :work, [1]), {shop, start_link, []}
            mod = self.name(f, m.group(1), m.start())
            if mod in self.modules and not hush(m.start()):
                before = code[max(0, m.start() - 60) : m.start()]
                starts = re.search(
                    r"\b(spawn\w*|start_link|start|async\w*|start_child)\s*\([^()]*$", before
                ) or m.group(2) in ("start_link", "start")
                spots.append(
                    (m.start(), mod, m.group(2), len(self.arguments(f, m.start(3))), "spawns" if starts else "passes")
                )
        for cls in f.mods:
            self.children(f, cls, spots)
            for fn in self.parts[cls].values():
                if hasattr(fn, "delegate"):
                    mod, name, arity, at = fn.delegate
                    spots.append((at, self.full(f, mod, at=at), name, arity, "calls"))
        for mod, name, at in f.uses:
            spots.append((at, mod.name, name or "__using__", 0 if name else 1, "calls"))
        for fn, (at, mod, name, arity, how) in innermost(f, spots):
            hit, sure = self.resolve(f, fn, at, mod, name, arity)
            if hit is not None and (hit is not fn or how == "calls"):
                self.p.edge(fn, hit, f.line_at(at), sure and not getattr(hit, "maybe", False), how)
        set_up_triggers(self.p, f)

    def name(self, f, written, at):
        if f.lang == "ex":
            return self.full(f, written, at=at)
        if written == "?MODULE":
            return f.mods[0].name if f.mods else ""
        return written.strip("'")

    def resolve(self, f, fn, at, mod, name, arity):
        if mod is not None:
            sure = not mod.startswith("?")
            return self.get(mod.lstrip("?"), name, arity), sure
        own = self.owner(f, at)
        if own is not None:
            hit = self.get(own.name, name, arity)
            if hit is not None:
                return hit, True
        elif f.lang == "erl":
            hit = f.top.get(name)
            return hit, True
        for other in self.sees(f):
            hit = self.get(other, name, arity)
            if hit is not None and not getattr(hit, "private", False):
                return hit, True
        return None, False

    # ── processes ──
    def processes(self, f, spots, mod, name, k, at):
        """GenServer.call(X, ...) ends up in handle_call of X, and so on."""
        if f.code[k : k + 1] != "(":
            return
        args = [a.strip() for a in self.arguments(f, k)]
        if self.piped(f, at):
            args.insert(0, "")
        own = self.owner(f, at)
        if mod in ("GenServer", "gen_server", "Process", "erlang", "") and name in CALLBACKS and args:
            to = self.target(f, args[0], at)
            if to is None and (own is None or not self.is_server(own)):
                return
            handler = CALLBACKS[name]
            sure = "" if to else "?"  # a process it was handed: most likely one of its own
            to = to or own.name
            spots.append((at, sure + to, handler, {"handle_call": 3}.get(handler, 2), "messages"))
        elif name in ("start_link", "start", "start_monitor") and mod in (
            "GenServer",
            "gen_server",
            "gen_statem",
            "gen_event",
            "supervisor",
            "Supervisor",
            "DynamicSupervisor",
            "Agent",
            ":gen_statem",
        ):
            for a in args[:2]:
                to = self.target(f, a, at) if not a.startswith("{") else None
                if to:
                    spots.append((at, to, "init", 1, "spawns"))
                    break

    def target(self, f, arg, at):
        """The module an argument names, if it names one of yours."""
        m = re.match(
            r"(?:\{\s*(?:local|global)\s*,\s*)?("
            + (MODULE if f.lang == "ex" else r"\?MODULE|\?SERVER|[a-z]\w*")
            + r")\s*\}?$",
            arg,
        )
        if not m:
            return None
        if m.group(1) == "?SERVER":
            said = re.search(r"-define\(\s*SERVER\s*,\s*(\?MODULE|\w+)", f.code)
            return self.name(f, said.group(1), at) if said else None
        name = self.name(f, m.group(1), at)
        return name if name in self.modules else None

    def children(self, f, cls, spots):
        """What a supervisor starts: [Shop.Cart, {Shop.Worker, arg}]"""
        if f.lang != "ex" or not re.search(r"Supervisor\b|\bchildren\b", f.code[cls.a : cls.b]):
            return
        for m in re.compile(r"(?<=[\[,{(\n])\s*(\{\s*)?(" + MODULE + r")\s*(?=[,\]\n])").finditer(f.code, cls.a, cls.b):
            name = self.full(f, m.group(2), at=m.start())
            k = f.br.around(m.start(2))
            within = f.code[k] if k >= 0 else ""
            if within in "[{(" and within and name in self.modules and name != cls.name:
                hit = self.get(name, "start_link", None)
                if hit is not None:
                    spots.append((m.start(2), name, "start_link", None, "spawns"))
