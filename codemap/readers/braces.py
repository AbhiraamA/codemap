"""Reads every language that isn't Python, by patterns: finds the calls and what each one refers to."""

import os
import re
from collections import defaultdict

from ..paths import join, shared
from ..settings import COMMON, JS_BUILTINS, MORE_KEYWORDS
from .definitions import Definitions
from .imports import Imports
from .syntax import Brackets, blank, one_branch, strip
from .triggers import Triggers

CALL = re.compile(
    r"(?:\b([\w$]+)\s{0,200}(\?\.|\.|::|->)\s{0,200})?(?<![\w$])([\w$]+)!?\s{0,40}"
    r"(?:(?:::)?<[\w\s,<>\[\]&:'.]{0,200}>\s{0,9})?(?=\()"
)


class BraceReader(Definitions, Imports, Triggers):
    """Pattern-based reader for every language that isn't Python."""

    def __init__(self, p):
        self.p = p
        self.files = [f for f in p.files.values() if f.lang not in ("py", "r", "ex", "erl")]
        self.owners = {}

    def run(self):
        for f in self.files:
            src = f.src
            if f.rel.endswith((".vue", ".svelte")):
                keep = [m.span(1) for m in re.finditer(r"<script[^>]*>(.*?)</script>", src, re.S)]
                out, at = [], 0
                for a, b in keep:
                    out += [blank(src[at:a]), src[a:b]]
                    at = b
                src = "".join(out) + blank(src[at:])
            f.text, f.code = strip(src, f.lang)
            if f.lang == "c":
                f.code = one_branch(f.code)
            f.br = Brackets(f.code)
            f.heads, f.types = set(), set()
            self.define(f)
        self.index()
        for f in self.files:
            getattr(self, "imports_" + f.lang)(f)
        for f in self.files:
            self.var_types(f)
            self.find_triggers(f)
        for f in self.files:
            self.calls(f)
        for f in self.files:
            for fn in f.fns:
                for line, recv, name, how in fn.raw:
                    hit, sure = self.resolve(f, fn, recv, name, how)
                    if hit and not (how == "passes" and (not sure or hit.kind == "class")):
                        if hit.kind == "class" and "constructor" in hit.members:
                            hit = hit.members["constructor"]
                        self.p.edge(fn, hit, line, sure, how)
        for f in self.files:
            self.type_links(f)

    def index(self):
        self.by_name, self.by_type, self.by_ns = defaultdict(list), defaultdict(list), defaultdict(list)
        self.by_base = defaultdict(list)
        for f in self.files:
            if f.lang in ("java", "kt"):
                m = re.search(r"^\s*package\s+([\w.]+)", f.code, re.M)
                f.ns = m.group(1) if m else ""
            elif f.lang in ("cs", "php"):
                m = re.search(r"^\s*namespace\s+([\w.\\]+)", f.code, re.M)
                f.ns = m.group(1).replace("\\", ".") if m else ""
            elif f.lang == "go":
                f.ns = f.dir or "."
            fam = "jvm" if f.lang in ("java", "kt") else f.lang
            f.fam = fam
            self.by_base[f.base].append(f.rel)
            if f.lang in ("java", "kt", "cs", "php", "go"):
                self.by_ns[(fam, f.ns)].append(f)
            for fn in f.fns:
                if fn.kind == "class":
                    self.by_type[(fam, fn.name)].append(fn)
                elif fn.kind in ("func", "method"):
                    self.by_name[(fam, fn.name)].append(fn)
        self.known = defaultdict(set)
        for fam, name in self.by_name:
            self.known[fam].add(name)
        self.go_mods = []
        for d in {""} | set(self.p.dirs):
            m = (
                re.search(r"^module\s+(\S+)", self.p.read(join(d, "go.mod")), re.M)
                if os.path.exists(os.path.join(self.p.root, d, "go.mod"))
                else None
            )
            if m:
                self.go_mods.append((m.group(1), d))
        self.crates = {}
        for f in self.files:
            if f.lang == "rs" and f.base in ("lib.rs", "main.rs"):
                up = f.dir.rsplit("/", 1)[0] if "/" in f.dir else ""
                m = re.search(r'^\s*name\s*=\s*"([\w-]+)"', self.p.read(join(up, "Cargo.toml")), re.M)
                if m and (f.base == "lib.rs" or m.group(1).replace("-", "_") not in self.crates):
                    self.crates[m.group(1).replace("-", "_")] = f.dir

    TYPED = {
        "go": [r"\b(\w+)\s+\*?(?:\w+\.)?([A-Z]\w*)\b", r"\b(\w+)\s*:?=\s*&?(?:\w+\.)?([A-Z]\w*)\{"],
        "js": [r"\b([\w$]+)\??\s*:\s*([A-Z]\w*)\b", r"\b([\w$]+)\s*=\s*new\s+([\w$]+)"],
        "rs": [
            r"\b(\w+)\s*:\s*&?(?:'\w+\s+)?(?:mut\s+)?(?:\w+::)*([A-Z]\w*)\b",
            r"\blet\s+(?:mut\s+)?(\w+)\s*=\s*(?:\w+::)*([A-Z]\w*)\s*(?:::|\{)",
        ],
        "kt": [r"\b(\w+)\s*:\s*([A-Z]\w*)\b", r"\b(\w+)\s*=\s*([A-Z]\w*)\("],
        "php": [r"\b([A-Z]\w*)\s+\$(\w+)\b", r"\$(\w+)\s*=\s*new\s+(\w+)"],
    }

    TYPED_DEFAULT = [r"\b([A-Z]\w*)(?:<[^;(){}]*>)?[\s*&]+(\w+)\s*[=;,)({]"]

    def var_types(self, f):
        """`Repo repo` / `repo: Repo` / `repo = new Repo()` tell us whose method repo.find() is."""
        found = defaultdict(set)
        for i, rx in enumerate(self.TYPED.get(f.lang, self.TYPED_DEFAULT)):
            for a, b in re.findall(rx, f.code):
                if f.lang not in self.TYPED or (f.lang == "php" and i == 0):
                    a, b = b, a
                found[a].add(b)
        f.vars = {k: next(iter(v)) for k, v in found.items() if len(v) == 1}

    def calls(self, f):
        code, words = f.code, MORE_KEYWORDS[f.lang]
        order = sorted(f.fns, key=lambda fn: (fn.a, -fn.b))
        spots = []
        for m in CALL.finditer(code):
            at, name = m.start(3), m.group(3)
            if at in f.heads or name in words or name[0].isdigit():
                continue
            recv = m.group(1)
            if not recv and re.search(r"(\?\.|\.|::|->)\s*$", code[max(0, at - 6) : at]):
                recv = "?"
            spots.append((at, recv, name, "calls"))
        if f.lang == "js":
            for m in re.finditer(r"(?<![\w$.])<([A-Z]\w*)", code):
                spots.append((m.start(1), None, m.group(1), "renders"))
        if f.lang == "rb":
            methods = {n for c in f.fns if c.kind == "class" for n in c.members}
            for m in re.finditer(r"(?:(\w+)\.)?\b([a-z_]\w*[?!]?)(?![\w(:=])", code):
                if (
                    m.start(2) not in f.heads
                    and m.group(2) not in words
                    and (m.group(1) or m.group(2) in f.top or m.group(2) in methods)
                ):
                    spots.append((m.start(2), m.group(1), m.group(2), "calls"))
        if f.lang in ("js", "go", "c"):
            params = set()
            for fn in f.fns:
                if fn.kind in ("func", "method"):
                    k = code.find("(", fn.a)
                    if k >= 0:
                        params.add(k)
            for m in re.finditer(r"[(,]\s*(?:([\w$]+)\.)?([\w$]+)\s*(?=[,)])", code):
                if f.br.around(m.end(2)) not in params and m.group(2) not in words:
                    spots.append((m.start(2), m.group(1), m.group(2), "passes"))
        stack, k = [], 0
        for at, recv, name, how in sorted(spots, key=lambda s: s[0]):
            while k < len(order) and order[k].a <= at:
                stack.append(order[k])
                k += 1
            while stack and stack[-1].b <= at:
                stack.pop()
            fn = next((x for x in reversed(stack) if x.b > at and x.kind != "class"), f.module)
            if (
                fn is f.module
                and how == "calls"
                and f.lang in ("c", "java", "cs")
                and re.search(r"[\w>\]*&]\s*$", code[max(0, at - 4) : at])
            ):
                continue  # `int size(void);` declares, it doesn't call
            if how == "passes" and self.shadowed(f, fn, name):
                continue
            fn.raw.append((f.line_at(at), recv, name, how))
        for t in f.fns:
            if t.kind == "trigger":
                hosts = [h for h in f.fns if h is not t and h.kind != "class" and h.a <= t.a and h.b >= t.b]
                self.p.edge(min(hosts, key=lambda h: h.b - h.a) if hosts else f.module, t, t.line, True, "sets up")

    def shadowed(self, f, fn, name):
        """Is `name` just a local variable here that happens to share a function's name?"""
        if name not in self.known[f.fam]:
            return True
        n, body = re.escape(name), f.code[fn.a : fn.b]
        if f.lang == "c":
            return bool(re.search(r"(?<!\breturn)\b(?!return\b)\w+[\s*&]+%s\s*[=;,)\[]" % n, body))
        if f.lang == "go":
            return bool(re.search(r"\b%s\b[\w, ]*:=|\b%s\s+[*\[\]\w.]+\s*[,)=]" % (n, n), body))
        if re.search(r"\b(?:const|let|var)\s+(?:\w+\s*,\s*)*%s\b" % n, body):
            return fn.kind != "module" and name not in {x.name for x in f.fns if fn.a <= x.a < fn.b and x is not fn}
        k = body.find("(")
        return (
            fn.kind != "module"
            and fn.kind != "trigger"
            and k >= 0
            and bool(re.search(r"\b%s\b" % n, body[k : f.br.close.get(fn.a + k, fn.a + k) - fn.a]))
        )

    def js_symbol(self, rel, name, depth=0):
        """Follow re-exports until we reach the real definition."""
        f = self.p.files.get(rel)
        if not f or depth > 10 or not hasattr(f, "heads"):
            return None
        if name == "default":
            name = f.default
            if not name:
                return None
        if name in f.top:
            return f.top[name]
        b = f.bind.get(name)
        if b and b[0] and b[0] in self.p.files:
            return self.js_symbol(b[0], b[1], depth + 1)
        for s in f.stars:
            hit = self.js_symbol(s, name, depth + 1)
            if hit:
                return hit
        return next((fn for fn in f.fns if fn.name == name and fn.kind in ("func", "method")), None)

    def resolve(self, f, fn, recv, name, how):
        """Returns (Fn, sure?)."""
        fam, files = f.fam, self.p.files
        owner = fn.owner
        if not owner:  # a callback inside a method still has its `this`
            if fn not in self.owners:
                self.owners[fn] = next((h.owner for h in f.fns if h.owner and h.a <= fn.a and h.b >= fn.b), None)
            owner = self.owners[fn]
        named = self.by_name.get((fam, name), [])
        kin = lambda fns: [x for x in fns if x.owner and owner and x.owner.name == owner.name]

        if recv in ("this", "self", "Self", "static", "parent", "super") or (
            f.lang == "go"
            and recv
            and owner
            and re.search(r"^func\s*\(\s*%s\s" % re.escape(recv), f.code[fn.a : fn.a + 80])
        ):
            hits = [x for x in kin(named) if f.lang != "go" or x.file.ns == f.ns]
            if hits:
                return min(hits, key=lambda x: -shared(x.file.rel, f.rel)), True
            return self.guess(f, named, name)

        if not recv:
            if how == "calls" and f.lang in ("java", "kt", "cs", "php", "c", "rb"):
                hits = kin(named)
                if hits:
                    return hits[0], True
            if name in f.top:
                return f.top[name], True
            b = f.bind.get(name)
            if b:
                if b[0] is None:
                    return None, False
                if b[0] in files:
                    return self.js_symbol(b[0], b[1]), True
            if f.lang == "js":
                inner = [x for x in f.fns if x.name == name and x.kind == "func"]
                return (inner[0], True) if inner else (None, False)
            if f.lang == "go":
                for g in self.by_ns.get((fam, f.ns), ()):
                    if name in g.top:
                        return g.top[name], True
                return None, False
            types_ = self.by_type.get((fam, name), [])
            if types_ and f.lang != "rs":
                near = [t for t in types_ if t.file.rel in f.out or t.file.ns == f.ns]
                if near or len(types_) == 1:
                    return (near or types_)[0], bool(near)
            free = [x for x in named if x.kind == "func"]
            if f.lang in ("c", "php", "rb", "kt") and len(free) == 1 and self.p.plausible(f, free[0].file):
                return free[0], True
            return self.guess(f, free, name)

        b = f.bind.get(recv)
        if b:
            if b[0] is None:
                return None, False
            if b[0] == "pkg":
                for g in self.by_ns.get((fam, b[1]), ()):
                    if name in g.top:
                        return g.top[name], True
                return None, False
            if b[0] in files:
                g = files[b[0]]
                if b[1] == "*":
                    return self.js_symbol(b[0], name), True
                target = self.js_symbol(b[0], b[1])
                if target and target.kind == "class" and name in target.members:
                    return target.members[name], True
                inside = [x for x in g.fns if x.name == name and x.kind in ("func", "method")]
                if inside:
                    return inside[0], True
                return self.js_symbol(b[0], name) if name not in COMMON else None, False
        kind = f.vars.get(recv)
        if kind:
            mine = [x for x in named if x.owner and x.owner.name == kind]
            if mine:
                return min(mine, key=lambda x: -shared(x.file.rel, f.rel)), True
            if (fam, kind) not in self.by_type:
                return None, False  # typed as something from outside the project
        if f.lang == "js" and recv in JS_BUILTINS:
            return None, False
        mine = [x for x in named if x.owner and x.owner.name == recv and self.p.plausible(f, x.file)]
        if mine:
            return min(mine, key=lambda x: -shared(x.file.rel, f.rel)), True
        if f.lang == "js" and recv in ("exports", "module") and name in f.top:
            return f.top[name], True
        return self.guess(f, [x for x in named if x.kind == "method" or f.lang == "js"], name)

    def guess(self, f, named, name):
        if len(named) == 1 and name not in COMMON and self.p.plausible(f, named[0].file):
            return named[0], False
        return None, False
