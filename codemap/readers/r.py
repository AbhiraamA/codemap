"""Reads R by patterns: functions, S3, S4, R6 and reference classes, Shiny apps, and which file uses which."""

import re
from collections import defaultdict

from ..paths import join, shared
from ..settings import MORE_KEYWORDS
from .spots import add, innermost, set_up_triggers
from .syntax import Brackets, strip

NAME = r"(?:[A-Za-z.][\w.]*|`[^`\n]+`)"
FUNCTION = r"(?:\bfunction\s*\(|\\\()"
DEFINED = re.compile(r"(?<![\w.$@`])(" + NAME + r"|[\"'][^\"'\n]*[\"'])\s*(<<?-|=(?!=)|:=)\s*" + FUNCTION)
FIELD = re.compile(r"(?<![\w.`])(" + NAME + r")\s*[$@]\s*(" + NAME + r")\s*(?:<<?-|=(?!=))\s*" + FUNCTION)
CALL = re.compile(r"(?:(" + NAME + r")\s*(:::?|\$|@)\s*)?(?<![\w.`])(" + NAME + r")\s{0,9}(?=\()")
PASSED = re.compile(r"(?<=[(,=])\s*(" + NAME + r")\s*(?=[,)])")
REACTIVE = re.compile(
    r"(?<![\w.$])(" + NAME + r")\s*(?:<<?-|=(?!=))\s*(?:shiny::)?(reactive|eventReactive|reactiveVal|reactivePoll)\s*\("
)
OUTPUT = re.compile(
    r"\boutput\s*(?:\$\s*(" + NAME + r")|\[\[[^\]]*\]\])\s*(?:<<?-|=(?!=))\s*((?:[\w.]+::)?[\w.]+)\s*\("
)
OBSERVE = re.compile(r"(?<![\w.$])(?:shiny::)?(observeEvent|observe)\s*\(")
CONTINUES = re.compile(r"(?:[-+*/^&|~=<>,:$@!(\[{]|%[^%\n]*%|<-|\belse|\bin)\s*$")
plain = lambda name: name.strip("`\"'")


class RReader:
    def __init__(self, p):
        self.p = p
        self.files = [f for f in p.files.values() if f.lang == "r"]

    def run(self):
        if not self.files:
            return
        self.by_name, self.classes, self.packages = defaultdict(list), {}, {}
        for f in self.files:
            f.text, f.code = strip(f.src, "r")
            f.br = Brackets(f.code)
            f.heads, f.links = set(), []
            f.home = self.home(f)
            self.define(f)
        for f in self.files:
            for fn in f.fns:
                if fn.kind in ("func", "method"):
                    self.by_name[fn.name].append(fn)
        for f in self.files:
            self.imports(f)
        self.shared_folders()
        for f in self.files:
            self.triggers(f)
        for f in self.files:
            self.calls(f)

    def home(self, f):
        """The package or app this file belongs to. Its files see each other without asking."""
        d = f.dir
        while True:
            if d not in self.packages:
                text = self.p.read(join(d, "DESCRIPTION"))
                name = re.search(r"^Package:\s*([\w.]+)", text, re.M)
                app = any(join(d, n) in self.p.files for n in ("app.R", "server.R", "app.r", "server.r"))
                self.packages[d] = name.group(1) if name else "" if app else None
            if self.packages[d] is not None:
                return d
            if not d:
                return None
            d = d.rsplit("/", 1)[0] if "/" in d else ""

    # ── what is defined ──
    def ends(self, f, i):
        """Where the expression that starts at i ends."""
        code, n = f.code, len(f.code)
        while i < n and code[i] in " \t\n":
            i += 1
        if code[i : i + 1] == "{":
            return f.br.close.get(i, n) + 1
        start = i
        while i < n:
            c = code[i]
            if c in "([{":
                i = f.br.close.get(i, n) + 1
            elif c in ")]};,":
                return i
            elif c == "\n" and code[start:i].strip() and not CONTINUES.search(code[max(start, i - 80) : i]):
                return i
            else:
                i += 1
        return n

    def body(self, f, k):
        """The end of a function whose parameters open at k."""
        return self.ends(f, f.br.close.get(k, len(f.code)) + 1)

    def define(self, f):
        code, br, spans = f.code, f.br, []

        def owner_at(at):
            inside = [(b - a, cls) for a, b, cls in spans if a <= at < b]
            return min(inside, key=lambda x: x[0])[1] if inside else None

        for m in re.finditer(
            r"(?:(" + NAME + r")\s*(?:<<?-|=(?!=))\s*)?(?<![\w.])(?:[\w.]+::)?(R6Class|setRefClass|setClass)\s*\(", code
        ):
            k = m.end() - 1
            said = re.compile(r"\s*(?:\w+\s*=\s*)?[\"']([^\"'\n]+)[\"']").match(f.text, k + 1)
            name = said.group(1) if said else plain(m.group(1) or "")
            if not name:
                continue
            end = br.close.get(k, len(code)) + 1
            cls = add(f, name, "class", m.start(), m.start(), end)
            cls.r_kind = m.group(2)
            if m.group(1):
                f.top.setdefault(plain(m.group(1)), cls)
                self.classes.setdefault(plain(m.group(1)), cls)
            self.classes.setdefault(name, cls)
            spans.append((k, end, cls))
            base = re.search(r"\b(?:inherit|contains)\s*=\s*[\"']?([\w.]+)", f.text[k:end])
            cls.bases = [base.group(1)] if base else []
        for m in re.finditer(
            r"(" + NAME + r")\s*\$\s*methods\s*\(", code
        ):  # Account$methods(deposit = function(x) ...)
            cls = f.top.get(plain(m.group(1)))
            if cls is not None and cls.kind == "class":
                spans.append((m.end() - 1, br.close.get(m.end() - 1, len(code)) + 1, cls))
        for m in re.finditer(r"(?<![\w.])(?:methods::)?(setMethod|setGeneric|setReplaceMethod)\s*\(", code):
            k = m.end() - 1
            end = br.close.get(k, len(code)) + 1
            said = re.compile(r"\s*(?:\w+\s*=\s*)?[\"']([^\"'\n]+)[\"']\s*(.*)", re.S).match(f.text, k + 1, end)
            made = re.compile(FUNCTION).search(code, k, end)
            if not said:
                continue
            f.heads.add(m.start(1))
            if m.group(1) == "setGeneric":
                fn = add(f, said.group(1), "func", m.start(), m.start(), end)
                fn.generic = True
            elif made:
                named = re.sub(r"\b\w+\s*=\s*(?=[\"'])", "", f.text[said.start(2) : made.start()])
                types = re.findall(r"[\"']([^\"'\n]+)[\"']", named)
                cls = self.classes.get(types[0]) if types else None
                if cls is None and types:
                    cls = add(f, types[0], "class", m.start(), m.start(), m.start())
                    f.top.pop(types[0], None)
                add(f, said.group(1), "method" if cls else "func", m.start(), m.start(), end, cls)
        for m in DEFINED.finditer(code):
            quoted = m.group(1)[0] in "\"'"  # the name is hidden in `code`, so look at the text
            name = plain(f.text[m.start(1) : m.end(1)] if quoted else m.group(1))
            end = self.body(f, m.end() - 1)
            cls = owner_at(m.start())
            # Inside a class only the functions in its lists are methods, not the ones inside those.
            within = cls and any(x.owner is cls and x.a <= m.start() < x.b for x in f.fns)
            k = br.around(m.start())
            if m.group(2) == "=" and k >= 0 and code[k] == "(" and not cls and self.is_argument(f, k):
                continue  # sapply(x, FUN = function(y) ...) has no name of its own
            f.heads.add(m.start(1))
            if cls and not within:
                add(f, name, "method", m.start(), m.start(), end, cls)
            else:
                fn = add(f, name, "func", m.start(), m.start(), end)
                fn.generic = bool(re.search(r"(?<![\w.])UseMethod\s*\(", code[m.end() : end]))
        for m in FIELD.finditer(code):
            thing = plain(m.group(1))
            f.heads.add(m.start(2))
            cls = f.top.get(thing)
            if cls is None or cls.kind != "class":
                cls = add(f, thing, "class", m.start(), m.start(), m.start())
                f.top.pop(thing, None)
            add(f, plain(m.group(2)), "method", m.start(), m.start(), self.body(f, m.end() - 1), cls)
        for m in re.finditer(r"(?<![\w.])shinyServer\s*\(\s*" + FUNCTION + r"|^" + FUNCTION, code, re.M):
            if "server" not in f.top and (m.group()[:5] == "shiny" or f.base.lower() == "server.r"):
                add(f, "server", "func", m.start(), m.start(), self.body(f, m.end() - 1))  # it has no name of its own
        for m in REACTIVE.finditer(code):  # data <- reactive({ ... }) is used like a function: data()
            f.heads.add(m.start(1))
            add(f, plain(m.group(1)), "func", m.start(), m.start(), br.close.get(m.end() - 1, len(code)) + 1)

    def is_argument(self, f, k):
        """Is this bracket a call's, and not a list of functions?"""
        word = re.search(r"([\w.]+)\s*$", f.code[max(0, k - 60) : k])
        return bool(word) and word.group(1) not in ("list", "c")

    # ── which file uses which ──
    def imports(self, f):
        names = {n: d for d, n in self.packages.items() if n}
        for m in re.finditer(r"(?<![\w.])(?:sys\.)?source\s*\(", f.code):
            inside = f.text[m.end() : f.br.close.get(m.end() - 1, m.end())]
            parts = re.findall(r"[\"']([^\"'\n]+)[\"']", inside.split("encoding")[0])
            path = "/".join(parts)
            hit = self.find(f, path) if re.search(r"\.[rR]$", path) else None
            if hit:
                self.p.use(f, hit)
                f.links.append(hit)
        for m in re.finditer(r"list\.files\s*\(\s*(?:path\s*=\s*)?[\"']([^\"'\n]+)[\"']", f.text):
            if re.search(r"(?<![\w.])source\b", f.code):  # for (x in list.files("R")) source(x)
                for d in (join(f.dir, m.group(1)), join("", m.group(1))):
                    for g in self.p.dirs.get(d, ()):
                        if g.lang == "r" and g is not f:
                            self.p.use(f, g.rel)
                            f.links.append(g.rel)
        used = re.findall(
            r"(?<![\w.])(?:library|require|requireNamespace|loadNamespace)\s*\(\s*(?:package\s*=\s*)?[\"']?([\w.]+)",
            f.text,
        )
        for name in used + re.findall(r"(?<![\w.])([A-Za-z][\w.]*):::?[\w.`]", f.code):
            if name in names:
                f.links.append("package:" + names[name])
            else:
                f.external[name] += 1

    def find(self, f, path):
        up = f.dir
        while True:  # beside this file, or in a folder above it: that's where scripts are run from
            if join(up, path) in self.p.files:
                return join(up, path)
            if not up:
                break
            up = up.rsplit("/", 1)[0] if "/" in up else ""
        path = re.sub(r"^(\.\.?/)+", "", path)
        best = [g.rel for g in self.files if g.rel == path or g.rel.endswith("/" + path)]
        return max(best, key=lambda r: shared(r, f.rel)) if best else None

    def shared_folders(self):
        self.sees = {}
        for f in self.files:
            seen, todo = {f.rel}, [f.rel]
            while todo:
                for rel in self.p.files[todo.pop()].links:
                    more = [rel]
                    if rel.startswith("package:"):
                        more = [g.rel for g in self.files if g.home == rel[8:] and g.dir == join(rel[8:], "R")]
                    for r in more:
                        if r not in seen:
                            seen.add(r)
                            todo.append(r)
            self.sees[f.rel] = seen

    # ── what starts it ──
    def triggers(self, f):
        code, br, p = f.code, f.br, self.p

        def make(group, label, at, a, b):
            t = add(f, label, "trigger", at, a, b)
            p.trigger(group, label, f, t.line, t)

        for m in OUTPUT.finditer(code):
            end = br.close.get(m.end() - 1, len(code)) + 1
            make("Events", "output$" + plain(m.group(1) or "..."), m.start(), m.start(), end)
        for m in OBSERVE.finditer(code):
            end = br.close.get(m.end() - 1, len(code)) + 1
            what = re.match(r"\s*(?:eventExpr\s*=\s*)?([\w.$`]+)\s*,", code[m.end() : end])
            named = m.group(1) == "observeEvent" and what
            make("Events", "when %s changes" % what.group(1) if named else "observe", m.start(), m.start(), end)
        for m in re.finditer(r"^#[*']\s*@(get|post|put|delete|patch|head|use)\s+(\S+)", f.src, re.M | re.I):
            after = [fn for fn in f.fns if fn.kind == "func" and fn.a >= m.end()]
            k = re.compile(r"(?:^\s*#[^\n]*\n|\s)*" + FUNCTION, re.M).match(f.src, f.src.find("\n", m.end()))
            label = "%s %s" % (m.group(1).upper(), m.group(2))
            if k:  # the usual way: a function with no name, right below the comment
                make("Web requests", label, k.end() - 1, k.end() - 1, self.body(f, k.end() - 1))
            elif after:
                fn = min(after, key=lambda fn: fn.a)
                p.trigger("Web requests", label, f, fn.line, fn)
        if re.search(r"(?<![\w.])(?:shiny::)?(shinyApp|runApp|shinyServer)\s*\(", code) and not f.test:
            server = f.top.get("server")
            p.trigger("Main programs", "Shiny app in " + f.rel, f, server.line if server else 1, server or f.module)
        elif not f.test and (
            f.src.startswith("#!") or re.search(r"(?<![\w.])(commandArgs|interactive|sys\.nframe)\s*\(", code)
        ):
            if f.module.a == 0 and (f.src.startswith("#!") or not self.packages.get(f.home)):
                p.trigger("Main programs", "Rscript " + f.rel, f, 1, f.module)

    # ── what calls what ──
    def calls(self, f):
        code, words, spots = f.code, MORE_KEYWORDS["r"], []
        for m in CALL.finditer(code):
            name = plain(m.group(3))
            if m.start(3) not in f.heads and m.start() not in f.heads and name not in words:
                spots.append((m.start(3), m.group(1) and plain(m.group(1)), m.group(2), name, "calls"))
        for m in PASSED.finditer(code):
            name = plain(m.group(1))
            if name in self.by_name and m.start(1) not in f.heads:
                spots.append((m.start(1), None, None, name, "passes"))
        for m in re.finditer(r"(?<![\w.])(?:do\.call|match\.fun)\s*\(\s*[\"']([\w.]+)[\"']", f.text):
            spots.append((m.start(1), None, None, m.group(1), "calls"))
        for m in re.finditer(r"(?<![\w.])(?:callModule|new)\s*\(\s*[\"']?([\w.]+)", f.text):
            spots.append((m.start(1), None, None, m.group(1), "calls"))
        for fn, (at, recv, op, name, how) in innermost(f, spots):
            if how == "passes" and self.is_local(f, fn, name):
                continue
            hit, sure = self.resolve(f, fn, recv, op, name)
            if hit is not None and hit is not fn or how == "calls" and hit is fn:
                self.p.edge(fn, hit, f.line_at(at), sure, how)
        for fn in f.fns:  # a generic function hands over to the version for the kind of thing it was given
            if getattr(fn, "generic", False):
                for name, versions in list(self.by_name.items()):
                    for v in versions:
                        s3 = name.startswith(fn.name + ".") and v.kind == "func"
                        s4 = name == fn.name and v.kind == "method" and getattr(v.owner, "r_kind", "") != "R6Class"
                        if (s3 or s4) and v is not fn and self.near(f, v.file):
                            self.p.edge(fn, v, fn.line)
        set_up_triggers(self.p, f)

    def is_local(self, f, fn, name):
        """Is it a variable here that only shares its name with a function?"""
        if fn.kind == "module":
            return False
        n, body = re.escape(name), f.code[fn.a : fn.b]
        k = body.find("(")
        params = body[k : f.br.close.get(fn.a + k, fn.a) - fn.a] if k >= 0 else ""
        return bool(
            re.search(r"(?<![\w.$])%s\s*(?:<-|=(?!=))(?!\s*(?:function\b|\\\())" % n, body)
            or re.search(r"\bfor\s*\(\s*%s\b" % n, body)
            or fn.kind != "trigger"
            and re.search(r"(?<![\w.])%s(?![\w.])" % n, params)
        )

    def near(self, f, g):
        return g.rel in self.sees[f.rel] or f.rel in self.sees[g.rel] or (f.home is not None and f.home == g.home)

    def method(self, cls, name, depth=0):
        """A method of this class, or of the one it inherits from."""
        if cls is None or depth > 9:
            return None
        up = self.classes.get(cls.bases[0]) if cls.bases else None
        return cls.members.get(name) or (self.method(up, name, depth + 1) if up is not cls else None)

    def resolve(self, f, fn, recv, op, name):
        """Returns (Fn, sure?)."""
        around = [x for x in f.fns if x.owner and x.a <= fn.a and x.b >= fn.b]
        cls = fn.owner or (around[0].owner if around else None)
        if op in ("$", "@"):
            if recv in ("self", "private", "super", ".self") and cls:
                up = self.classes.get(cls.bases[0]) if recv == "super" and cls.bases else cls
                return self.method(up, name), True
            made = self.classes.get(recv)
            if name == "new" and made is not None:
                return self.method(made, "initialize") or made, True
            if made is not None and name in made.members:
                return made.members[name], True
            kind = re.search(r"(?<![\w.$])%s\s*(?:<<?-|=)\s*([\w.]+)\s*\$\s*new\s*\(" % re.escape(recv), f.code)
            if kind:
                return self.method(self.classes.get(kind.group(1)), name), True
            mine = [x for x in self.by_name.get(name, ()) if x.kind == "method" and self.near(f, x.file)]
            return (mine[0], False) if len(mine) == 1 and name not in MORE_KEYWORDS["r"] else (None, False)
        named = [x for x in self.by_name.get(name, ()) if x.kind == "func"]
        if op:  # pkg::name
            home = next((d for d, n in self.packages.items() if n and n == recv), None)
            return next((x for x in named if home is not None and x.file.home == home), None), True
        if cls and getattr(cls, "r_kind", "") == "setRefClass" and self.method(cls, name):
            return self.method(cls, name), True
        own = [x for x in named if x.file is f and (x.a <= fn.a < x.b or fn.a <= x.a < fn.b or f.top.get(name) is x)]
        if own:
            return max(own, key=lambda x: x.a if x.a <= fn.b else -1), True
        if name in f.top:
            return f.top[name], True
        close = [x for x in named if x.file.top.get(name) is x and self.near(f, x.file)]
        if close:
            return max(close, key=lambda x: (x.file.rel in self.sees[f.rel], shared(x.file.rel, f.rel))), True
        made = self.classes.get(name)
        if made is not None and self.near(f, made.file):
            return self.method(made, "initialize") or made, True
        free = [x for x in named if x.file.top.get(name) is x]
        return (free[0], False) if len(free) == 1 and self.p.plausible(f, free[0].file) else (None, False)
