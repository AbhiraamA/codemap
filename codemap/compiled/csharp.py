"""C#: finds every function, property and block of code in a file, and what to add to each.

The map's reader only looks for names with (...) after them. Recording needs more: exactly where a body starts and
ends, whether it hands a value back, and which parameters can be looked at. So this walks through the file by itself.
"""

import re

from ..model import File
from ..readers.syntax import Brackets, one_branch, strip
from .insert import angle_end, quote, split_top

LANG, END = "cs", "}"
WORDS = (
    "public private protected internal static sealed abstract partial unsafe new readonly ref file required virtual "
    "override async extern volatile const event fixed implicit explicit"
)
MODS = r"(?:(?:%s)\b\s*)*" % "|".join(WORDS.split())
TYPE = re.compile(
    MODS + r"(?:(?P<what>class|struct|interface|enum|namespace)\s+(?P<name>[\w.]+)"
    r"|record\s+(?:class\s+|struct\s+)?(?P<record>\w+)(?=\s*[<({:;])|(?P<ext>extension)\s*[<(]|delegate\s+(?!\*)[\w(])"
)
NOT_A_TYPE = set(
    "return throw await new else do case goto yield lock using if while for foreach switch catch try finally in is as "
    "stackalloc sizeof typeof nameof default checked unchecked when select from where orderby group join let on".split()
)
LOCAL = re.compile(
    r"(?<=[;{}])\s*(?:\#[^\n]*\n\s*)*(?:\[[^\]]*\]\s*)*(?P<mods>(?:(?:static|async|unsafe|extern|ref|readonly)\b\s*)*)"
    r"(?P<type>(?:\([^;={}]*?\)|(?P<word>[\w.:]+)(?:\s*<[^;={}()]*(?:\([^()]*\)[^;={}()]*)*>)?)(?:\s*[?*]|\s*\[[\s,]*\])*)"
    r"\s*(?<![\w])(?P<name>\w+)\s*(?:<[\w\s,]*>\s*)?\("
)
ROUTE = re.compile(
    r"\.Map(Get|Post|Put|Delete|Patch)\s*\(\s*\"([^\"\n]*)\"\s*,\s*(?:(?:static|async)\s+)*(?=\(|\w+\s*=>)"
)
ITERATOR = re.compile(r"(?:[\w.]+(?:\.|::))?I(?:Async)?Enumera(?:ble|tor)\s*(?:<(.*)>)?\s*\??$", re.S)
# These can only live on the stack, so they can't be handed to a recorder. Neither can pointers.
STACK_ONLY = re.compile(
    r"\*|\b(?:ReadOnly)?Span\b|\b(?:Utf8JsonReader|SequenceReader|TypedReference|ArgIterator|RuntimeArgumentHandle"
    r"|Value(?:StringBuilder|ListBuilder)|\w*InterpolatedStringHandler)\b"
)
own_stack_only = set()  # `ref struct`s in this project


def learn(files):
    """Notes which of the project's own types can only live on the stack."""
    own_stack_only.clear()
    for f in files:
        own_stack_only.update(re.findall(r"\bref\s+(?:partial\s+)?struct\s+(\w+)", f.src))


class Place:
    """One body: a block in braces, or what comes after a =>."""

    def __init__(self, scan, name, at, start, end, arrow=None, params=(), way="", kind=""):
        self.name, self.start, self.end, self.arrow, self.kind = name, start, end, arrow, kind
        self.params, self.type, self.code = list(params), way, scan.code[start:end]
        self.line, self.end_line = scan.f.line_at(at), scan.f.line_at(max(start, end - 1))
        self.at, self.id, self.plain, self.element, self.yields = at, 0, False, None, []


def skip(f, b):
    """Without knowing what a `yield return` hands over, we can't tell when it pauses."""
    return bool(b.yields) and not b.element


def find(rel, text):
    s = Scan(rel, text)
    return s.f, sorted(s.found, key=lambda b: b.start)


class Scan:
    def __init__(self, rel, text):
        self.text, self.f = text, File(rel, LANG, text)
        self.f.text, code = strip(text, LANG)
        self.code = self.f.code = one_branch(code)
        self.br = Brackets(self.code)
        self.found, self.types, self.arrows = [], [], set()
        end = self.top_level()
        self.members(end, len(self.code), "")
        for b in list(self.found):
            self.local_functions(b)
        self.lambdas()
        for b in self.found:
            self.iterator(b)

    # ── small steps ──
    def space(self, i):
        """The next thing that matters: past spaces and lines like #if."""
        code = self.code
        while i < len(code):
            if code[i].isspace() or code[i] == "\ufeff":
                i += 1
            elif code[i] == "#":
                i = code.find("\n", i) % (len(code) + 1)
            else:
                break
        return i

    def attributes(self, i):
        i = self.space(i)
        while self.code[i : i + 1] == "[":
            i = self.space(self.br.close.get(i, i) + 1)
        return i

    def expression(self, i, ends=";"):
        """Where an expression that starts at i stops."""
        while i < len(self.code):
            c = self.code[i]
            if c in "([{":
                i = self.br.close.get(i, len(self.code))
            elif c in ends or c in ")]}":
                return i
            i += 1
        return i

    def add(self, *a, **k):
        b = Place(self, *a, **k)
        self.found.append(b)
        return b

    # ── a program without a Main: statements at the top of the file ──
    def top_level(self):
        i, code = 0, self.code
        while True:
            i = self.space(i)
            m = re.compile(
                r"extern\s+alias\s+\w+\s*;|(?:global\s+)?using\s+(?:static\s+|unsafe\s+)*(?:\w+\s*=\s*[^;]+|[\w.:]+(?:\s*<[^;]*>)?)\s*;"
                r"|\[\s*(?:assembly|module)\s*:"
            ).match(code, i)
            if not m:
                break
            i = self.br.close.get(i, i) + 1 if code[i] == "[" else m.end()
        start, last = i, None
        while i < len(code):
            j = self.attributes(i)
            if j >= len(code) or TYPE.match(code, j):
                break
            i = last = min(self.statement(j) + 1, len(code))
        if last is None:
            return start
        self.add("(top level)", start, start, last, kind="top")
        return last

    def statement(self, i):
        """Where a statement stops: at its semicolon, or at the end of its block."""
        while i < len(self.code):
            c = self.code[i]
            if c == ";":
                return i
            if c in "([{":
                i = self.br.close.get(i, len(self.code))
                if c == "{" and TYPE.match(self.code, self.attributes(i + 1)):
                    return i
            i += 1
        return i

    # ── what's inside a type or a namespace ──
    def members(self, i, stop, owner):
        code = self.code
        while True:
            i = self.attributes(i)
            if i >= stop:
                return
            if code[i] in ";},":
                i += 1
                continue
            m = TYPE.match(code, i)
            if m:
                i = self.type(m, i, stop, owner)
                continue
            i = self.member(i, stop, owner)

    def type(self, m, i, stop, owner):
        code, k = self.code, m.end()
        name = m.group("name") or m.group("record") or owner
        while k < stop and code[k] not in "{;":
            if code[k] in "([":
                k = self.br.close.get(k, stop)
            k += 1
        if k >= stop or code[k] == ";":
            return k + 1  # `namespace X;` covers the rest of the file, which is read next anyway
        end = self.br.close.get(k, stop)
        if m.group("what") == "namespace":
            self.members(k + 1, end, "")
        elif m.group("what") != "enum":
            self.types.append((k, end, name))
            self.members(k + 1, end, name)
        return end + 1

    def member(self, at, stop, owner):
        """A method, constructor, operator, property, event or field. Gives back where it ends."""
        code, i, args, start = self.code, at, None, at
        while i < stop:
            c = code[i]
            word = re.compile(r"\w+").match(code, i)
            if word:
                if word.group() == "operator" and args is None:
                    m = re.compile(r"\s*(?:checked\s+)?(?:[^\w\s(]+|true\b|false\b|[\w.<>,\[\]?]+)\s*(?=\()").match(
                        code, word.end()
                    )
                    if m:
                        args, name = m.end(), "operator " + m.group().strip()
                        i = self.br.close.get(args, stop) + 1
                        continue
                i = word.end()
            elif c == "(":
                before = code[at:i].rstrip()
                if args is None and re.search(r"[\w>]$", before) and not re.search(r"\b(?:%s)$" % MODS_END, before):
                    args = i
                    end, deep = len(before), before.endswith(">")
                    while deep and end > 0:  # back to the < that opens Name<T>
                        end -= 1
                        deep += {">": 1, "<": -1}.get(before[end], 0) if end < len(before) - 1 else 0
                    named = re.search(r"([~\w]+)\s*$", before[:end])
                    name = named.group(1) if named else "?"
                    start = at + named.start(1) if named else at
                i = self.br.close.get(i, stop) + 1
            elif c == "[":
                if re.search(r"\bthis\s*$", code[at:i]):
                    return self.property(at, i, stop, owner)
                i = self.br.close.get(i, stop) + 1
            elif c == "<":
                i = max(angle_end(code, i), i + 1)
            elif c == ";":
                return i + 1
            elif code.startswith("=>", i) or c == "{":
                if args is None:
                    return self.property(at, None, stop, owner)
                title = "%s%s()" % (owner + "." if owner else "", name)
                head, given = code[at:start], self.params(args, code[self.br.close.get(args, i) : i])
                if c == "{":
                    end = self.br.close.get(i, stop)
                    self.add(title, start, i + 1, end, params=given, way=head)
                    return end + 1
                end = self.expression(i + 2)
                self.arrows.add(i)
                self.add(title, start, i + 2, end, arrow=i, params=given, way=head, kind=self.way(head, name, owner))
                return end + 1
            elif c == "=":
                return self.expression(i + 1) + 1
            else:
                i += 1
        return stop

    def way(self, head, name="", owner=""):
        """Does a => body hand back a value, or is it only something to do?"""
        kind = re.sub(r"^%s" % MODS, "", re.sub(r"\[[^\]]*\]\s*", "", head)).strip()
        nothing = not kind and "operator" not in name or re.match(r"void\b(?!\s*\*)", kind)
        return "does" if nothing or re.search(r"\basync\b", head) and "<" not in kind else "gives"

    def property(self, at, index, stop, owner):
        code = self.code
        i = self.br.close.get(index, stop) + 1 if index is not None else at
        while i < stop and code[i] not in "{;" and not code.startswith("=", i):
            i = max(angle_end(code, i), i + 1) if code[i] == "<" else i + 1
        head = code[at:i]
        if index is None:
            m = re.search(r"(\w+)\s*$", head)
            name, start = (m.group(1), at + m.start(1)) if m else ("?", at)
        else:
            name, start = "this[]", at + code[at:index].rindex("this")
        title = (owner + "." if owner else "") + name
        given = self.params(index) if index is not None else []
        kind = code[at:start]
        if code.startswith("=>", i):
            end = self.expression(i + 2)
            self.arrows.add(i)
            if "(" in code[i:end]:
                self.add(title, start, i + 2, end, arrow=i, params=given, way=kind, kind="get")
            return end + 1
        if code[i : i + 1] != "{":
            return self.expression(i) + 1
        close, k = self.br.close.get(i, stop), i + 1
        while True:
            k = self.attributes(k)
            m = re.compile(
                r"((?:(?:public|private|protected|internal|readonly)\s+)*)(get|set|init|add|remove)\b"
            ).match(code, k)
            if not m or k >= close:
                break
            j, what = self.space(m.end()), m.group(2)
            full = title if what == "get" else "%s (%s)" % (title, what)
            args = given if what == "get" else given + [("value", kind)]
            if code[j : j + 1] == "{":
                end = self.br.close.get(j, close)
                if "(" in code[j:end] or code.count(";", j, end) > 2:
                    self.add(full, m.start(2), j + 1, end, params=args, way=kind)
            elif code.startswith("=>", j):
                end = self.expression(j + 2)
                self.arrows.add(j)
                if "(" in code[j:end]:
                    self.add(
                        full,
                        m.start(2),
                        j + 2,
                        end,
                        arrow=j,
                        params=args,
                        way=kind,
                        kind="gives" if what == "get" else "does",
                    )
            else:
                end = j
            k = end + 1
        after = self.space(close + 1)
        return self.expression(after) + 1 if code[after : after + 1] == "=" else close + 1

    # ── what's inside a body ──
    def local_functions(self, b):
        code = self.code
        for m in LOCAL.finditer(code, b.start, b.end) if b.arrow is None else ():
            self.local(m, b)
        if b.kind == "top":  # nothing comes before the first statement for the pattern to hold on to
            self.local(LOCAL_AT.match(code, b.start), b)

    def local(self, m, b):
        code = self.code
        if not m or m.group("word") in NOT_A_TYPE or m.group("name") in NOT_A_TYPE:
            return
        close = self.br.close.get(m.end() - 1, b.end)
        after = re.compile(r"\s*(?:where\s[^{;=]*)?(\{|=>)").match(code, close + 1)
        if not after or any(o.at == m.start("name") for o in self.found):
            return
        owner = self.owner(m.start("name"))
        title = "%s%s()" % (owner + "." if owner else "", m.group("name"))
        head = m.group("mods") + m.group("type") + " "
        given, i = self.params(m.end() - 1, code[close : after.end()]), after.start(1)
        if after.group(1) == "{":
            self.add(title, m.start("name"), i + 1, self.br.close.get(i, b.end), params=given, way=head)
        else:
            self.arrows.add(i)
            self.add(
                title,
                m.start("name"),
                i + 2,
                self.expression(i + 2),
                arrow=i,
                params=given,
                way=head,
                kind=self.way(head),
            )

    def owner(self, at):
        inside = [t for t in self.types if t[0] < at < t[1]]
        return max(inside)[2] if inside else ""

    def lambdas(self):
        code, routes = self.code, {}
        for m in ROUTE.finditer(self.f.text):
            routes[m.end()] = "%s %s" % (m.group(1).upper(), m.group(2) or "/")
        named = list(self.found)
        for m in re.finditer(r"=>\s*(\{)?|\bdelegate\s*(?=[({])", code):
            if m.start() in self.arrows:
                continue
            if m.group().startswith("delegate"):
                k = self.space(m.end())
                given = self.params(k) if code[k] == "(" else []
                k = self.space(self.br.close.get(k, k) + 1) if code[k] == "(" else k
                at, block = m.start(), k if code[k : k + 1] == "{" else None
            else:
                k = len(code[: m.start()].rstrip()) - 1
                block = m.start(1) if m.group(1) else None
                if k >= 0 and code[k] == ")":
                    at = next((a for a in [self.br.around(k)] if a >= 0 and self.br.close.get(a) == k), None)
                    if at is None:
                        continue
                    given = self.params(at)
                else:
                    word = re.search(r"\w+$", code[max(0, k - 80) : k + 1])
                    if not word:
                        continue
                    at, given = k + 1 - len(word.group()), [(word.group(), "")] if word.group() != "_" else []
            route = routes.get(at)
            if block is None and not route:
                continue  # it may be turned into a database query, which can't hold a block
            around = [b for b in named if b.start <= at < b.end]
            owner = self.owner(at)
            name = route or "block in " + (
                max(around, key=lambda b: b.start).name if around else owner or "(top level)"
            )
            if block is not None:
                self.add(name, at, block + 1, self.br.close.get(block, len(code)), params=given, kind="block")
            else:
                self.add(name, at, m.start() + 2, self.expression(m.end(), ";,"), params=given, kind="route")

    def iterator(self, b):
        """Finds the `yield return`s that belong to this body and not to one inside it."""
        inner = [(o.start, o.end) for o in self.found if o is not b and b.start <= o.start and o.end <= b.end]
        mine = [
            m
            for m in re.finditer(r"\byield\s+(return|break)\b", b.code)
            if not any(x <= b.start + m.start() < y for x, y in inner)
        ]
        if not mine or b.arrow is not None or b.kind:
            return
        kind = ITERATOR.match(re.sub(r"^%s" % MODS, "", b.type.strip()).strip())
        b.element = (kind.group(1) or "object").strip() if kind else ""
        for m in mine:
            if m.group(1) == "return":
                b.yields.append((b.start + m.start(), b.start + m.end(), self.expression(b.start + m.end())))

    # ── parameters ──
    def params(self, at, more=""):
        """[(name, type)]. A name that starts with ~ can't be looked at, so only the name itself is shown."""
        out = []
        for p in split_top(self.code, self.f.text, at + 1, self.br.close.get(at, at + 1)):
            p = re.sub(r"^(?:\[[^\]]*\]\s*)+", "", p)
            p = re.split(r"(?<![=!<>])=(?![=>])", p, maxsplit=1)[0].strip()
            m = re.match(r"((?:(?:this|params|ref|out|in|scoped|readonly)\s+)*)(.*?)(@?\w+)$", p, re.S)
            if not m or m.group(3) == "_" or m.group(3) == "__arglist":
                continue
            how, kind, name = m.group(1).split(), m.group(2).strip(), m.group(3).lstrip("@")
            word = next((w for w in how if w in ("ref", "out", "in")), "")
            stack = STACK_ONLY.search(kind) or own_stack_only & set(re.findall(r"\w+", kind)) or "allows ref" in more
            out.append(("~%s %s" % (word, name) if word else "~" + name if stack else m.group(3), kind))
        return out


MODS_END = "|".join(WORDS.split() + ["where", "in", "out"])
LOCAL_AT = re.compile(LOCAL.pattern.replace(r"(?<=[;{}])", "", 1))


def start(rel, b):
    """The first half of what's added: note the call, then run the body."""
    shown = b.params[:5]
    plain = [n if n.startswith("~") or not b.plain else "~" + n for n, _ in shown]
    given = "".join(", (object)" + n for n in plain if not n.startswith("~"))
    return 'var codemap%d = global::CodemapRec.Recorder.In(%d, %s, %d, %s, "%s"%s); try { ' % (
        b.start,
        b.id,
        quote(rel, 400),
        b.line,
        quote(b.name, 120),
        ",".join(plain).replace("@", ""),
        given,
    )


def pieces(rel, b):
    """[(where, order, words)]: everything to add for one body. Nothing in it has a line break."""
    v = b.start
    ends = "finally { codemap%d.Ends(); } " % v
    if b.element is None:  # a function with `yield return` in it can't have a catch
        ends = (
            "catch (global::System.Exception codemapE%d) when (codemap%d.Fails(codemapE%d)) { throw; } " % (v, v, v)
            + ends
        )
    first, last = start(rel, b), " } " + ends
    if b.kind == "route":
        return [(b.start, v + 1, " { " + first + "return "), (b.end, -v - 1, "; " + last + "}")]
    if b.arrow is not None:
        gives = b.kind != "does" and not re.match(r"\s*throw\b", b.code)
        whole = b.kind == "get"  # `int Size => 3;` is short for `int Size { get { return 3; } }`
        return [
            (b.arrow, v + 1, ("{ get { " if whole else "{ ") + first + ("return " if gives else "") + "/*"),
            (b.arrow + 2, v + 1, "*/ "),
            (b.end + 1, -v - 1, last + ("} }" if whole else "}")),
        ]
    if b.start == b.end:
        return [(b.start, 0, first + last)]
    out = [(b.start, v + 1, first), (b.end, -v - 1, last)]
    for a, z, end in b.yields if b.element else ():
        out += [
            (a, v + 1, "{ "),
            (z, v + 1, " codemap%d.Gives<%s>(" % (v, re.sub(r"\s+", " ", b.element))),
            (end, -v - 1, ")"),
            (end + 1, -v - 1, " codemap%d.Resumes(); }" % v),
        ]
    return out


TARGETS = """<Project>
  <!-- Added to each C# project while codemap builds the temporary copy. -->
  <PropertyGroup Condition="'$(MSBuildProjectExtension)' == '.csproj'">
    <TreatWarningsAsErrors>false</TreatWarningsAsErrors>
    <MSBuildTreatWarningsAsErrors>false</MSBuildTreatWarningsAsErrors>
    <WarningsAsErrors></WarningsAsErrors>
    <RunAnalyzers>false</RunAnalyzers>
    <EnforceCodeStyleInBuild>false</EnforceCodeStyleInBuild>
  </PropertyGroup>
  <ItemGroup Condition="'$(MSBuildProjectExtension)' == '.csproj'">
    <Compile Include="%s" Visible="false" />
  </ItemGroup>
</Project>
"""
