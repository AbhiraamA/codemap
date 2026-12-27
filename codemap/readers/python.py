"""Reads Python with Python's own parser, so it knows exactly what the code says."""

import ast
import re
import warnings
from collections import defaultdict

from ..model import Fn
from ..paths import shared
from ..settings import COMMON, STDLIB


def dotted(node):
    """a.b.c -> ['a','b','c'];  Foo().bar -> ['Foo','()','bar'];  anything else -> None"""
    parts = []
    while True:
        if isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        elif isinstance(node, ast.Name):
            parts.append(node.id)
            return parts[::-1]
        elif isinstance(node, ast.Call):
            parts.append("()")
            node = node.func
        else:
            return None


HTTP_DECOS = {"route", "get", "post", "put", "delete", "patch", "websocket", "api_route", "head"}
TASK_DECOS = {"task", "shared_task", "periodic_task", "scheduled_job", "cron", "actor", "job", "flow"}
CLI_DECOS = {"command", "group", "callback"}
EVENT_DECOS = {
    "receiver",
    "on_event",
    "listener",
    "event",
    "on",
    "listen",
    "event_handler",
    "connect",
    "listens_for",
    "subscribe",
    "message_handler",
}


HOOK_DECOS = {
    "before_request",
    "after_request",
    "teardown_request",
    "middleware",
    "errorhandler",
    "exception_handler",
    "before_first_request",
    "teardown_appcontext",
    "context_processor",
}


class PythonReader:
    def __init__(self, p):
        self.p = p
        self.mods, self.by_last = {}, defaultdict(list)
        for f in p.files.values():
            if f.lang == "py":
                name = f.rel[:-3].replace("/", ".")
                if name.endswith(".__init__"):
                    name = name[:-9]
                elif name == "__init__":
                    name = ""
                f.mod = name
                self.mods[name] = f.rel
                self.by_last[name.rsplit(".", 1)[-1]].append((name, f.rel))

    def find(self, name, f, exact=False):
        if exact:
            return self.mods.get(name)
        if name.split(".")[0] in STDLIB:
            return None
        if name in self.mods:
            return self.mods[name]
        here = f.dir.replace("/", ".")
        if here and here + "." + name in self.mods:
            return self.mods[here + "." + name]
        best = None
        for d, rel in self.by_last.get(name.rsplit(".", 1)[-1], ()):
            if d.endswith("." + name) and d[: -len(name) - 1] not in self.mods:
                score = shared(rel, f.rel)
                if best is None or score > best[0]:
                    best = (score, rel)
        return best[1] if best else None

    def run(self):
        files = [f for f in self.p.files.values() if f.lang == "py"]
        for f in files:
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    tree = ast.parse(f.src)
                PyVisitor(self, f).visit(tree)
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                self.p.failed.append(f.rel)
        self.p.linking = True
        by_name = defaultdict(list)
        for f in files:
            for fn in f.fns:
                if fn.kind == "method":
                    by_name[fn.name].append(fn)
        for f in files:
            for fn in f.fns:
                for line, parts, how in fn.raw:
                    hit, sure = self.resolve_call(fn, parts), True
                    if hit is None and how == "calls" and len(parts) > 1 and not self.external(fn, parts):
                        name = parts[-1]
                        if (
                            name not in COMMON
                            and not name.startswith("__")
                            and len(by_name[name]) == 1
                            and self.p.plausible(f, by_name[name][0].file)
                        ):
                            hit, sure = by_name[name][0], False
                    if hit is None or (how == "passes" and hit.kind == "class"):
                        continue
                    if how == "serves" and hit.kind == "class":  # Django class views answer by verb
                        verbs = [hit.members[v] for v in ("get", "post", "put", "patch", "delete") if v in hit.members]
                        for v in verbs or [hit]:
                            self.p.edge(fn, v, line)
                        continue
                    if hit.kind == "class" and how == "calls":
                        hit = self.member(hit, "__init__") or hit
                    self.p.edge(fn, hit, line, sure, how)

    def external(self, fn, parts):
        """True when the thing on the left was imported from outside the project."""
        b = fn.file.bind.get(parts[0])
        return bool(b and b[0] == "mod" and b[2] is None) or (
            parts[0] not in fn.file.bind and parts[0] in dir(__builtins__)
        )

    def lookup(self, f, parts, depth=0):
        """Follow a dotted name from file f to the function or class it means."""
        if depth > 12 or not parts:
            return None
        name, rest = parts[0], parts[1:]
        if name in f.top:
            return self.dig(f.top[name], rest, depth)
        b = f.bind.get(name)
        if b and b[0] == "mod":
            mod, rel = b[1], b[2]
            while rest:
                sub = (
                    self.mods.get(mod + "." + rest[0])
                    if rel is None
                    else self.mods.get((self.p.files[rel].mod + "." if self.p.files[rel].mod else "") + rest[0])
                )
                if not sub:
                    break
                mod, rel, rest = mod + "." + rest[0], sub, rest[1:]
            return self.lookup(self.p.files[rel], rest, depth + 1) if rel and rest else None
        if b and b[0] == "sym":
            target = self.p.files[b[1]]
            if target is f and b[2] == name:
                return None
            return self.lookup(target, [b[2]] + rest, depth + 1)
        for rel in f.stars:
            hit = self.lookup(self.p.files[rel], parts, depth + 1)
            if hit:
                return hit
        return None

    def dig(self, fn, rest, depth=0):
        while rest and rest[0] == "()":
            if fn.kind != "class":
                return None
            rest = rest[1:]
        if not rest:
            return fn
        if fn.kind == "class":
            if len(rest) == 1:
                return self.member(fn, rest[0])
            if rest[0] in fn.attrs and depth < 8:
                cls = self.lookup(fn.file, fn.attrs[rest[0]])
                return self.dig(cls, rest[1:], depth + 1) if cls and cls.kind == "class" else None
        return None

    def member(self, cls, name, depth=0, skip_self=False):
        if name in cls.members and not skip_self:
            return cls.members[name]
        for b in cls.bases if depth < 8 else ():
            base = self.lookup(cls.file, b)
            if base and base.kind == "class" and base is not cls:
                hit = self.member(base, name, depth + 1)
                if hit:
                    return hit
        return None

    def resolve_call(self, fn, parts):
        first, rest = parts[0], parts[1:]
        scope, owner = fn, None
        while scope:
            owner = owner or scope.owner
            if first in scope.locals:
                return self.dig(scope.locals[first], rest)
            if first in scope.vars and rest:
                cls = self.lookup(fn.file, scope.vars[first])
                return self.dig(cls, rest) if cls and cls.kind == "class" else None
            scope = scope.parent
        if first in ("self", "cls") and owner and rest:
            hit = self.dig(owner, rest)
            if not hit and len(rest) > 1:
                for b in owner.bases:  # attribute set up by a parent class
                    base = self.lookup(owner.file, b)
                    if base and base.kind == "class":
                        hit = hit or self.dig(base, rest)
            return hit
        if first == "super" and rest[:1] == ["()"] and owner and len(rest) == 2:
            return self.member(owner, rest[1], skip_self=True)
        return self.lookup(fn.file, parts)


class PyVisitor(ast.NodeVisitor):
    def __init__(self, reader, f):
        self.r, self.p, self.f = reader, reader.p, f
        self.fn, self.cls = f.module, None

    # imports
    def visit_Import(self, node):
        for a in node.names:
            rel = self.r.find(a.name, self.f)
            if rel:
                self.p.use(self.f, rel)
            else:
                self.f.external[a.name.split(".")[0]] += 1
            if a.asname:
                self.f.bind[a.asname] = ("mod", a.name, rel)
            else:
                top = a.name.split(".")[0]
                self.f.bind[top] = (
                    "mod",
                    self.p.files[rel].mod.rsplit(a.name, 1)[0] + top if rel else top,
                    self.r.find(top, self.f),
                )

    def visit_ImportFrom(self, node):
        name, exact = node.module or "", False
        if node.level:
            exact = True
            up = self.f.dir.split("/") if self.f.dir else []
            up = up[: len(up) - node.level + 1] if node.level > 1 else up
            name = ".".join(up + ([name] if name else []))
        rel = self.r.find(name, self.f, exact)
        base = self.p.files[rel].mod if rel else name
        for a in node.names:
            if a.name == "*":
                if rel:
                    self.p.use(self.f, rel, "*")
                    self.f.stars.append(rel)
                continue
            sub = self.r.mods.get((base + "." if base else "") + a.name) or (
                None if rel else self.r.find((name + "." if name else "") + a.name, self.f, exact)
            )
            here = a.asname or a.name
            if sub and not (rel and self.defines(rel, a.name)):
                self.p.use(self.f, sub)
                self.f.bind[here] = ("mod", self.p.files[sub].mod, sub)
            elif rel:
                self.p.use(self.f, rel, a.name)
                self.f.bind[here] = ("sym", rel, a.name)
            else:
                self.f.external[name.split(".")[0] or "?"] += 1
                self.f.bind[here] = ("mod", name + "." + a.name, None)

    def defines(self, rel, name):
        return re.search(r"^(?:def|class|async def)\s+%s\b" % re.escape(name), self.p.files[rel].src, re.M)

    # definitions
    def define(self, node, kind):
        line = min([node.lineno] + [d.lineno for d in node.decorator_list])
        fn = Fn(node.name, self.f, line, kind, owner=self.cls if kind == "method" else None)
        fn.def_line, fn.end = node.lineno, getattr(node, "end_lineno", node.lineno)
        fn.parent = self.fn if self.fn.kind != "module" else None
        fn.stub = self.p.hints_only or any((dotted(d) or [""])[-1] == "overload" for d in node.decorator_list)
        self.f.fns.append(fn)
        if kind == "method":
            self.cls.members.setdefault(node.name, fn)
        elif self.cls:
            pass
        elif self.fn.kind == "module":
            self.f.top[node.name] = fn
        else:
            self.fn.locals[node.name] = fn
        return fn

    def visit_FunctionDef(self, node):
        fn = self.define(node, "method" if self.cls else "func")
        self.decorators(node, fn)
        args = node.args
        for a in args.args + args.kwonlyargs + getattr(args, "posonlyargs", []):
            t = self.type_of(a.annotation)
            if t:
                fn.vars[a.arg] = t
        for d in args.defaults + [d for d in args.kw_defaults if d]:
            self.visit(d)
        keep = self.fn, self.cls
        self.fn, self.cls = fn, None
        for s in node.body:
            self.visit(s)
        self.fn, self.cls = keep

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        cls = self.define(node, "class")
        cls.owner = None
        cls.bases = [b for b in map(dotted, node.bases) if b]
        self.decorators(node, cls)
        keep, self.cls = self.cls, cls
        for s in node.body:
            self.visit(s)
        self.cls = keep

    def type_of(self, node):
        """Annotation -> dotted class name, looking inside Optional[X], 'X' and X | None."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value.split(".") if re.match(r"^[\w.]+$", node.value) else None
        if isinstance(node, ast.BinOp):
            return self.type_of(node.left)
        if isinstance(node, ast.Subscript):
            name = dotted(node.value)
            if name and name[-1] in ("Optional", "Annotated"):
                inner = node.slice
                inner = getattr(inner, "value", inner) if type(inner).__name__ == "Index" else inner
                return self.type_of(inner.elts[0] if isinstance(inner, ast.Tuple) and inner.elts else inner)
            return None
        parts = dotted(node) if node is not None else None
        return parts if parts and "()" not in parts and parts != ["None"] else None

    # calls
    def visit_Call(self, node):
        parts = dotted(node.func)
        if parts:
            self.fn.raw.append((node.lineno, parts, "calls"))
        for a in list(node.args) + [k.value for k in node.keywords]:
            if isinstance(a, (ast.Name, ast.Attribute)):
                ref = dotted(a)
                if ref and "()" not in ref:
                    self.fn.raw.append((a.lineno, ref, "passes"))
        if (
            self.f.base == "urls.py"
            and parts
            and parts[-1] in ("path", "re_path", "url")
            and len(node.args) > 1
            and isinstance(node.args[0], ast.Constant)
        ):
            view = dotted(node.args[1])
            if view and view[-1] != "include":
                t = Fn("URL /" + str(node.args[0].value).lstrip("/"), self.f, node.lineno, "trigger")
                t.end = getattr(node, "end_lineno", node.lineno)
                view = [v for v in view if v not in ("()", "as_view")]
                t.raw.append((node.lineno, view, "serves"))
                self.f.fns.append(t)
                self.p.trigger("Web requests", t.name, self.f, node.lineno, t)
        self.generic_visit(node)

    def visit_Assign(self, node):
        self.infer(node.targets, node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node):
        t = self.type_of(node.annotation)
        if t and isinstance(node.target, ast.Name):
            (self.cls.attrs if self.cls else self.fn.vars)[node.target.id] = t
        elif t:
            self.set_attr(node.target, t)
        elif node.value:
            self.infer([node.target], node.value)
        self.generic_visit(node)

    def infer(self, targets, value):
        """x = Foo() tells us later x.bar() is Foo.bar."""
        if isinstance(value, ast.Name) and value.id in self.fn.vars:
            t = self.fn.vars[value.id]
        elif isinstance(value, ast.Call):
            t = dotted(value.func)
            if not t or "()" in t:
                return
        else:
            return
        for target in targets:
            if isinstance(target, ast.Name):
                (self.cls.attrs if self.cls else self.fn.vars)[target.id] = t
            else:
                self.set_attr(target, t)

    def set_attr(self, target, t):
        owner, scope = None, self.fn
        while scope and not owner:
            owner, scope = scope.owner, scope.parent
        if (
            owner
            and isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id == "self"
        ):
            owner.attrs.setdefault(target.attr, t)

    # what sets things off
    def decorators(self, node, fn):
        for d in node.decorator_list:
            self.visit(d)
            call = d if isinstance(d, ast.Call) else None
            parts = dotted(call.func if call else d)
            if not parts:
                continue
            last = parts[-1]
            arg = call.args[0].value if call and call.args and isinstance(call.args[0], ast.Constant) else None
            if last in HTTP_DECOS and len(parts) > 1 and isinstance(arg, str):
                verb = "ANY" if last in ("route", "api_route") else last.upper()
                for k in call.keywords:
                    if k.arg == "methods" and isinstance(k.value, (ast.List, ast.Tuple, ast.Set)):
                        verb = "/".join(str(e.value) for e in k.value.elts if isinstance(e, ast.Constant))
                self.p.trigger("Web requests", "%s %s" % (verb, arg), self.f, fn.line, fn)
            elif last in HOOK_DECOS:
                self.p.trigger("Web requests", "%s hook" % last, self.f, fn.line, fn)
            elif last in TASK_DECOS:
                self.p.trigger("Background jobs", "@" + ".".join(parts), self.f, fn.line, fn)
            elif last in CLI_DECOS and (len(parts) > 1 or call):
                self.p.trigger("Commands", str(arg or node.name), self.f, fn.line, fn)
            elif last in EVENT_DECOS and call:
                what = arg or next((".".join(x) for x in map(dotted, call.args) if x), "")
                self.p.trigger("Events", ("%s %s" % (last, what)).strip(), self.f, fn.line, fn)

    def visit_If(self, node):
        t = node.test
        if (
            isinstance(t, ast.Compare)
            and isinstance(t.left, ast.Name)
            and t.left.id == "__name__"
            and self.fn.kind == "module"
        ):
            self.p.trigger("Main programs", "python " + self.f.rel, self.f, node.lineno, self.f.module)
        if (dotted(t) or [""])[-1] == "TYPE_CHECKING":  # imports for type hints never load at run time
            self.p.hints_only = True
            for s in node.body:
                self.visit(s)
            self.p.hints_only = False
            for s in node.orelse:
                self.visit(s)
            return
        self.generic_visit(node)
