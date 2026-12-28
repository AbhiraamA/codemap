"""Kotlin: finds every function, constructor, property and larger block of code in a file, and what to add to each.

Kotlin needs its own reader because so much can be left out: braces, return types and semicolons. It shares its
recorder with Java, so a project with both shows up as one program.
"""

import os
import re

from ..model import File
from ..readers.syntax import Brackets, strip
from .insert import angle_end, quote, split_top

LANG, END = "kt", "}"
NAME = r"(?:`[^`\n]+`|\w+)"
CLASS = re.compile(r"(?<![:\w.])(class|interface|object)\b(?:[ \t]+(%s))?" % NAME)
MODS = re.compile(
    r"(?:(?:@(?:\w+:)?[\w.]+(?:\s*\([^()]*(?:\([^()]*\)[^()]*)*\))?|\b(?:public|private|internal|protected|open|final"
    r"|abstract|override|suspend|inline|noinline|infix|operator|tailrec|external|actual|expect|const|lateinit)\b)\s*)*$"
)
CONSTRUCTOR = re.compile(r"(?:(?:@[\w.:]+(?:\([^()]*\))?|internal|private|protected|public|actual)\s+)*constructor\b")
CONTROL = set("if else for while do when try catch finally init get set constructor return throw in is as".split())
# Blocks given to these run on the spot, often once for each item. The function around them says enough.
SMALL = set(
    "let run with apply also use takeIf takeUnless repeat lazy synchronized forEach forEachIndexed onEach map mapNotNull "
    "mapIndexed mapTo mapValues mapKeys flatMap filter filterNot filterIsInstance filterIndexed find first firstOrNull "
    "last lastOrNull single singleOrNull any all none count sumOf sumBy maxOf minOf maxBy minBy maxByOrNull minByOrNull "
    "groupBy groupingBy associate associateBy associateWith partition fold foldIndexed reduce sortedBy "
    "sortedByDescending sortBy distinctBy joinToString zip chunked windowed takeWhile dropWhile getOrPut getOrElse "
    "ifEmpty ifBlank buildString buildList buildMap buildSet require requireNotNull check checkNotNull error "
    "compareBy compareByDescending also removeIf remember contract".split()
)
STARTS = set(
    "launch async runBlocking withContext coroutineScope supervisorScope withTimeout thread actor produce".split()
)
ROUTE = re.compile(
    r"\b(get|post|put|delete|patch|head|options|webSocket)\s*(?:<[^<>]*>\s*)?\(\s*\"([^\"\n]*)\"[^(){}]*\)\s*$"
)


def build_parts(project):
    """Folders with code for the build itself, not for the program: buildSrc, and what settings.gradle includes."""
    out = {"buildSrc"}
    for n in ("settings.gradle.kts", "settings.gradle"):
        out.update(re.findall(r"includeBuild\s*\(?\s*[\"']([^\"']+)", project.read(n)))
    return {re.sub(r"^\./|/$", "", d) for d in out}


def memory(settings):
    """The project's own settings for Gradle, with room for the compiler too: here it runs inside Gradle, not next to it."""
    words = ""
    for path in settings:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                m = re.search(r"^[ \t]*org\.gradle\.jvmargs[ \t]*[=:][ \t]*((?:\\\r?\n|.)*)", fh.read(), re.M)
        except OSError:
            continue
        if m:
            words = re.sub(r"\\\r?\n\s*", "", m.group(1))
            break
    size = re.search(r"-Xmx(\d+)([gG])", words)
    keep = [w for w in words.split() if not w.startswith(("-Xmx", "-XX:MaxMetaspaceSize"))]
    return " ".join(["-Xmx%dg" % max(4, int(size.group(1)) if size else 0), "-XX:MaxMetaspaceSize=2g"] + keep)


def library(kotlinc):
    """The folder with Kotlin's own library, looked for around its compiler. Homebrew keeps it in libexec."""
    folder = os.path.dirname(os.path.realpath(kotlinc)) if kotlinc else ""
    for _ in range(
        3
    ):  # never through the compiler itself, as in kotlinc/../lib: that only works on a Mac, and not always
        for lib in (os.path.join(folder, "lib"), os.path.join(folder, "libexec", "lib")):
            if folder and os.path.exists(os.path.join(lib, "kotlin-stdlib.jar")):
                return lib
        folder = os.path.dirname(folder)
    return None


def main_class(src, base):
    """The class to start for a file: its own, or the object that `fun main` is in."""
    package = re.search(r"^\s*package\s+([\w.`]+)", src, re.M)
    named = re.search(r"@file:\s*(?:\[\s*)?JvmName\(\s*\"(\w+)", src)
    name = (
        named.group(1)
        if named
        else re.sub(r"\W", "_", base[:-3])[:1].upper() + re.sub(r"\W", "_", base[:-3])[1:] + "Kt"
    )
    if not re.search(r"^(?:suspend\s+)?fun\s+main\s*\(", src, re.M):
        inside = re.search(r"\bobject\s+(\w+)[^\n]*\{.*@JvmStatic\s+fun\s+main\b", src, re.S)
        name = inside.group(1) if inside else name
    return (package.group(1).replace("`", "") + "." if package else "") + name


def runs_on_java(rel, parts):
    """In a project for several platforms, only what's in jvmMain and jvmTest can use a recorder written in Java."""
    if any(rel.startswith(d + "/") or "/%s/" % d in "/" + rel for d in parts):
        return False
    m = re.search(r"(?:^|/)src/(\w+)/kotlin/", rel)
    return not m or not re.search(r"(?:Main|Test)$", m.group(1)) or m.group(1).startswith(("jvm", "integration"))


class Place:
    """One body: a block in braces, or what comes after an =."""

    def __init__(self, scan, name, at, start, end, kind="block", params=()):
        self.name, self.start, self.end, self.kind, self.params = name, start, end, kind, list(params)
        self.line, self.end_line = scan.f.line_at(at), scan.f.line_at(max(start, end - 1))
        self.at, self.id, self.plain, self.gap = at, 0, False, ""


def skip(f, b):
    return False


def find(rel, text):
    s = Scan(rel, text)
    return s.f, sorted(s.found, key=lambda b: b.start)


class Scan:
    def __init__(self, rel, text):
        self.f = File(rel, LANG, text)
        self.f.text, self.code = strip(text, LANG)
        self.f.code, self.br = self.code, Brackets(self.code)
        self.found, self.taken, self.classes = [], set(), {}  # taken: braces that aren't blocks of code handed around
        self.find_classes()
        self.functions()
        self.members()
        self.blocks()

    # ── small steps ──
    def after(self, i):
        while i < len(self.code) and self.code[i].isspace():
            i += 1
        return i

    def header(self, i, stops="{="):
        """From the end of a function's (...) or a class's name to its body. Gives back where that is, or -1 without one."""
        code = self.code
        while i < len(code):
            c = code[i]
            if c == "\n":
                k = self.after(i)
                before = code[:i].rstrip()[-2:]
                more = code[k : k + 1] in stops + ":,(" or re.match(r"where\b|by\b", code[k : k + 6])
                more = more or stops == "{" and CONSTRUCTOR.match(code, k)
                if not more and before[-1:] not in ":,=" and before != "->":
                    return -1
                i = k
                continue
            if c in stops:
                return i
            if c == "(":
                i = self.br.close.get(i, i)
            elif c == "<":
                i = max(angle_end(code, i), i + 1) - 1
            elif c in ")]};":
                return -1
            i += 1
        return -1

    def expression(self, i):
        """Where an expression that starts at i stops. A new line ends it, unless something is clearly unfinished."""
        code, i, start, types = self.code, self.after(i), i, -1
        while i < len(code):
            c = code[i]
            if c in "([{":
                i = self.br.close.get(i, len(code)) + 1
                continue
            if c == "<" and re.match(r"\w", code[i - 1]):  # Pair<Int, Int>(1, 2) isn't two comparisons
                past = angle_end(code, i)
                if re.match(r"<[\w\s.,<>?*:()@-]+>(?!\w)", code[i:past] + code[past : past + 1]):
                    i = types = past
                    continue
            if c in ")]};,":
                break
            if c == "\n":
                before, k = code[start:i].rstrip(), self.after(i)
                unfinished = re.search(
                    r"(?:[-+*/%=<>&|,:.]|(?<!!)\?|\b(?:else|in|is|as|return|throw|to|and|or|xor|shl|shr|until|downTo|step|by|try"
                    r"|do|object|when|finally|assertIs|shouldBe))$",
                    before,
                ) and not (re.search(r"(?:\+\+|--)$", before) or start + len(before) == types)
                if not unfinished and before.endswith(")"):  # if (...) with the rest on the next line
                    a = self.br.around(start + len(before) - 1)
                    unfinished = a >= 0 and re.search(r"\b(?:if|while|for)\s*$", code[max(start, a - 12) : a])
                goes_on = re.match(r"\.(?!\.)|\?\.|\?:|&&|\|\||(?:else|as|catch|finally)\b|as\?|\{", code[k : k + 8])
                if goes_on and code[k] == "{":
                    goes_on = re.search(r"\bobject\s*:[^\n]*$|\)\s*$", before) and "=" not in before[-2:]
                if not unfinished and not goes_on:
                    break
                i = k
                continue
            i += 1
        return start + len(code[start:i].rstrip())

    def owner(self, at):
        inside = [(a, n) for a, (b, n, _) in self.classes.items() if a < at < b]
        return max(inside)[1] if inside else ""

    def in_class(self, at):
        """Is this directly inside a class, and not in one of its functions?"""
        return self.br.around(at) in self.classes

    def mods(self, at):
        return MODS.search(self.code[max(0, at - 400) : at]).group()

    # ── what's there ──
    def find_classes(self):
        for m in CLASS.finditer(self.code):
            k = self.header(m.end(), "{")
            if k < 0:
                continue
            what, name = m.group(1), m.group(2)
            if not name or name in ("by", "where"):  # a companion, or an object without a name: what it's in says more
                name = self.owner(m.start())
            enum = bool(re.search(r"\benum\s*$", self.code[max(0, m.start() - 8) : m.start()]))
            self.classes[k] = (self.br.close.get(k, len(self.code)), name.strip("`"), enum and what == "class")
            self.taken.add(k)

    def functions(self):
        code = self.code
        for m in re.finditer(r"(?<![\w.`])fun\b(?!\s+interface\b)", code):
            i = self.after(m.end())
            if code[i : i + 1] == "<":
                i = self.after(angle_end(code, i))
            start, name = i, None
            while i < len(code):
                c = code[i]
                word = re.compile(NAME).match(code, i)
                if word:
                    name, i = word, word.end()
                elif c == "<":
                    i = max(angle_end(code, i), i + 1)
                elif c == "(":
                    close = self.br.close.get(i, len(code))
                    if name or code[self.after(close + 1) : self.after(close + 1) + 1] not in (".", "?"):
                        break
                    i = close + 1
                elif c in ".? \t\n@":
                    name, i = None if c in ".?" else name, i + 1
                else:
                    i = len(code)
            if i >= len(code):
                continue
            body = self.header(self.br.close.get(i, i) + 1)
            mods = self.mods(m.start())
            if body < 0:
                continue
            if code[body] == "{":
                self.taken.add(body)
            if "tailrec" in mods:
                continue  # recording would turn its loop back into deep recursion
            owner = self.owner(m.start())
            if name:
                on = re.match(r"(\w+)[^()]*\.\s*$", code[start : name.start()])
                title = (owner or (on.group(1) if on else "")) + "."
                title = title.lstrip(".") + name.group().strip("`") + "()"
            else:
                title = "block in " + self.around(m.start())
            given = self.params(i, "inline" in mods.split())
            typed = ":" in code[self.br.close.get(i, i) : body]
            self.body(title, name.start() if name else m.start(), body, given, typed)

    def body(self, title, at, i, params=(), typed=True):
        """Adds the body that starts with the { or = at i. `typed` is whether it says what kind of value it gives back."""
        code = self.code
        if code[i] == "{":
            start, end = i + 1, self.br.close.get(i, len(code))
            m = re.compile(r"\s*(?:kotlin\.contracts\.)?contract\s*(?=\{)").match(code, start)
            if m:  # has to stay first
                start = self.br.close.get(m.end(), start) + 1
                end_of_it = re.compile(r"[ \t]*[;\n]").match(code, start)
                start = end_of_it.end() - 1 if end_of_it else start
                start += code[start : start + 1] == ";"
            self.found.append(Place(self, title, at, start, end, params=params))
            self.found[-1].gap = ";" if m and code[start - 1] != ";" else ""
        else:
            self.found.append(
                Place(self, title, at, i + 1, self.expression(i + 1), "value" if typed else "guess", params)
            )

    def members(self):
        """Constructors, init blocks, and properties with code of their own."""
        code = self.code
        for m in re.finditer(r"\b(constructor|init|get|set)\b\s*(\(|\{)", code):
            what, i = m.group(1), m.end() - 1
            here = self.in_class(m.start())
            if what == "init":
                if here and code[i] == "{":
                    self.taken.add(i)
                    owner = self.owner(m.start())
                    self.found.append(
                        Place(self, owner + "." + owner + "()", m.start(), i + 1, self.br.close[i], "init")
                    )
                continue
            if code[i] != "(" or not here and self.br.around(m.start()) != -1:
                continue
            close = self.br.close.get(i, len(code))
            k = self.header(close + 1)
            if k < 0 or k in self.classes:
                continue
            owner = self.owner(m.start())
            if what == "constructor":
                if code[k] == "{":
                    self.taken.add(k)
                    self.body(owner + "." + owner + "()", m.start(), k, self.params(i))
                continue
            before = list(
                re.finditer(r"\b(?:val|var)\s+(?:<[^>]*>\s*)?(?:[\w<>?., ]+\.)?(%s)" % NAME, code[: m.start()])
            )
            if not before or what == "get" and code[i + 1 : close].strip():
                continue
            if code[k] == "{":
                self.taken.add(k)
            name = (owner + "." if owner else "") + before[-1].group(1).strip("`")
            end = self.br.close.get(k, k) if code[k] == "{" else self.expression(k + 1)
            if "(" in code[k + 1 : end] or "\n" in code[k:end].strip():  # not one that only hands back a field
                given = [(p, "") for p in re.findall(r"^\s*(\w+)", code[i + 1 : close])]
                self.body(
                    name + (" (set)" if what == "set" else ""), m.start(), k, given, ":" in code[before[-1].end() : k]
                )

    def around(self, at):
        inside = [b for b in self.found if b.start <= at < b.end]
        return max(inside, key=lambda b: b.start).name if inside else self.owner(at) or "(top level)"

    def blocks(self):
        """Blocks handed to something else: launch { ... }, get("/") { ... }. Short ones aren't worth a step of their own."""
        code, new = self.code, []
        for i in self.br.opens:
            if code[i] != "{" or i in self.taken or self.classes.get(self.br.around(i), (0, 0, False))[2]:
                continue
            before, end = code[max(0, i - 300) : i].rstrip(), self.br.close.get(i, len(code))
            if before.endswith("->") or not code[i + 1 : end].strip():
                continue
            k = i - (len(code[max(0, i - 300) : i]) - len(before))
            while before.endswith((")", ">")) and k > 0:
                if before[-1] == ")":
                    a = self.br.around(k - 1)
                    k = a if a >= 0 else 0
                else:
                    deep = 0
                    while k > 0:
                        k -= 1
                        deep += {">": 1, "<": -1}.get(code[k], 0)
                        if not deep:
                            break
                before = code[max(0, k - 300) : k].rstrip()
                k = k - (len(code[max(0, k - 300) : k]) - len(before))
            word = re.search(r"(\w+)(?:@\w*)?$", before)
            word = word.group(1) if word else ""
            if word in CONTROL or word in SMALL or before.endswith("}"):
                continue
            route = ROUTE.search(self.f.text[max(0, i - 300) : i])
            if not route and word not in STARTS and "\n" not in code[i:end]:
                continue
            whole = [b for b in self.found if b.kind in ("value", "guess") and b.start < i and b.end == end + 1]
            if whole and not route:
                continue  # `fun save() = coroutineScope { ... }`: the function and its block are the same thing
            start, given = i + 1, []
            arrow = self.arrow(i + 1, end)
            if arrow:
                given = [
                    (p, "") for p in re.findall(r"(?:^|,)\s*(\w+)\s*(?=[,:]|$)", code[i + 1 : arrow - 2]) if p != "_"
                ]
                start = arrow
            name = "%s %s" % (route.group(1).upper(), route.group(2) or "/") if route else None
            new.append(Place(self, name or "%s in %s" % (word or "block", self.around(i)), i, start, end, params=given))
        self.found += new

    def arrow(self, i, end):
        """Just after the -> of { a, b -> ... }, or None."""
        while i < end:
            if self.code.startswith("->", i):
                return i + 2
            c = self.code[i]
            if c == "(":
                i = self.br.close.get(i, end)
            elif c == "<":
                i = angle_end(self.code, i) - 1
            elif not re.match(r"[\w\s,:?.*]", c):
                return None
            elif (
                c == "\n"
                and self.code[:i].rstrip()[-1:] not in "{,("
                and not re.match(r"[,\-]", self.code[self.after(i)])
            ):
                return None
            i += 1
        return None

    def params(self, at, inline=False):
        """[(name, type)]. A name that starts with ~ can't be looked at, so only the name itself is shown."""
        out = []
        for p in split_top(self.code, self.f.text, at + 1, self.br.close.get(at, at + 1)):
            m = re.match(
                r"((?:(?:@[\w.:]+(?:\([^()]*\))?|vararg|noinline|crossinline|val|var)\s+)*)(%s)\s*:\s*(.*)$" % NAME,
                p,
                re.S,
            )
            if m:
                name, hidden = m.group(2), inline and "noinline" not in m.group(1) and "->" in m.group(3)
                out.append(("~" + name.strip("`") if hidden else name, m.group(3)))
        return out


def start(rel, b):
    shown = b.params[:5]
    plain = [n if n.startswith("~") or not b.plain else "~" + n.strip("`") for n, _ in shown]
    return "codemaprec.JavaRecorder.`in`(%d, %s, %d, %s, %s%s)" % (
        b.id,
        quote(rel, 400).replace("$", "\\$"),
        b.line,
        quote(b.name, 120).replace("$", "\\$"),
        quote(",".join(n.strip("`").replace(",", " ") for n in plain), 400).replace("$", "\\$"),
        "".join(", " + n for n in plain if not n.startswith("~")),
    )


def pieces(rel, b):
    """[(where, order, words)]: everything to add for one body. Nothing in it has a line break."""
    v, call = b.start, start(rel, b)
    last = " } catch (codemapE%d: kotlin.Throwable) { codemap%d.fail(codemapE%d); throw codemapE%d } finally { codemap%d.close() } "
    first, last = " try { ", last % (v, v, v, v, v)
    if b.kind == "guess":  # Kotlin works out the type from the value alone, so it has to stand alone here too
        first += "val codemapV%d = " % v
        last = "; codemapV%d" % v + last
    if b.kind in ("value", "guess"):
        return [(b.start, v + 1, " %s.let { codemap%d ->%s" % (call, v, first)), (b.end, -v - 1, last + "}")]
    first = "%s val codemap%d = %s;%s" % (b.gap, v, call, first)
    if b.start == b.end:
        return [(b.start, 0, first + last)]
    return [(b.start, v + 1, first), (b.end, -v - 1, last)]


# Just enough of Kotlin's own library to compile the recorder against, whichever version the project uses.
STUBS = {
    "kotlin/coroutines/CoroutineContext.java": "package kotlin.coroutines; public interface CoroutineContext { }",
    "kotlin/coroutines/Continuation.java": "package kotlin.coroutines; public interface Continuation<T> "
    "{ CoroutineContext getContext(); void resumeWith(Object result); }",
    "kotlin/coroutines/jvm/internal/CoroutineStackFrame.java": "package kotlin.coroutines.jvm.internal; "
    "public interface CoroutineStackFrame { CoroutineStackFrame getCallerFrame(); StackTraceElement getStackTraceElement(); }",
}
SOURCES = {
    "codemaprec/JavaRecorder.java": "JavaRecorder.java",
    "codemaprec/KotlinCoroutines.java": "KotlinCoroutines.java",
    "kotlin/coroutines/jvm/internal/DebugProbesKt.java": "DebugProbesKt.java",
}

# Gradle runs this before the project's own build files. It adds the recorder to every part of the project that runs on
# Java, first in line, because one of its classes takes the place of an empty one in Kotlin's own library.
GRADLE = """// Added while codemap builds the temporary copy.
def recorder = "%s"
if (gradle.parent == null && gradle.startParameter.projectProperties["codemap.compile"]) {
    gradle.taskGraph.whenReady { graph -> // the first time, only compile: what's needed for that, and nothing else
        def todo = graph.allTasks.findAll { it.name.startsWith("compile") } as List
        def needed = new HashSet()
        while (todo) {
            def task = todo.remove(0)
            if (needed.add(task)) { todo.addAll(graph.getDependencies(task)) }
        }
        graph.allTasks.each { if (!needed.contains(it)) { it.enabled = false } }
    }
}
gradle.beforeProject { project ->
    project.plugins.withId("java") {
        project.dependencies.add("implementation", project.files(recorder))
    }
    project.plugins.withId("org.jetbrains.kotlin.multiplatform") {
        project.configurations.matching { it.name == "jvmMainImplementation" }.configureEach {
            it.dependencies.add(project.dependencies.create(project.files(recorder)))
        }
    }
    project.tasks.configureEach { task ->
        if (task instanceof JavaExec || task instanceof Test) {
            def jar = project.files(recorder)
            task.doFirst { it.classpath = jar + it.classpath }
            task.outputs.upToDateWhen { false } // Gradle skips tests that passed before, and then there's nothing to see
        }
        if (task.hasProperty("compilerOptions") && task.name.startsWith("compile")) {
            try { task.compilerOptions.allWarningsAsErrors.set(false) } catch (Throwable ignored) { }
        }
    }
}
"""
