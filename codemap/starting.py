"""Works out how a project is normally started, and remembers what you chose."""

import json
import os
import re

from .paths import join
from .settings import SIDE_DIRS


def start_commands(p):
    """The likely ways to start this project: [(folder, [command, words], what it is)], best first."""
    found, seen = [], set()
    aside = lambda d: any(
        x.lower() in SIDE_DIRS | {"test", "tests", "e2e", "fixtures", "templates", "docs", "fuzz"}
        for x in d.split("/")
        if x
    )
    has = lambda d, n: os.path.exists(os.path.join(p.root, d, n))

    def add(d, words, what, rank):
        if (d, tuple(words)) not in seen and not aside(d):
            seen.add((d, tuple(words)))
            found.append((rank + d.count("/") + bool(d), len(found), d, words, what))

    spots = {""} | {"/".join(d.split("/")[: i + 1]) for d in p.dirs for i in range(min(3, len(d.split("/"))))}
    for d in sorted(spots):
        if has(d, "package.json"):
            try:
                pkg = json.loads(p.read(join(d, "package.json")))
            except ValueError:
                pkg = {}
            scripts = pkg.get("scripts") if isinstance(pkg, dict) else {}
            up = [d] + ["/".join(d.split("/")[:i]) for i in range(len(d.split("/")) - 1, -1, -1)] if d else [""]
            tool = next(
                (
                    t
                    for u in up
                    for f, t in (
                        ("pnpm-lock.yaml", "pnpm"),
                        ("yarn.lock", "yarn"),
                        ("bun.lockb", "bun"),
                        ("bun.lock", "bun"),
                        ("package-lock.json", "npm"),
                    )
                    if has(u, f)
                ),
                "npm",
            )
            for i, k in enumerate(("dev", "start:dev", "develop", "start", "serve")):
                if isinstance(scripts, dict) and scripts.get(k):
                    add(d, [tool, "run", k], str(scripts[k]), i * 0.1)
                    break
        if has(d, "manage.py"):
            add(d, ["python", "manage.py", "runserver", "--noreload"], "Django", 0)
        if has(d, "Cargo.toml") and (
            has(d, "src/main.rs") or has(d, "src/bin") or "[[bin]]" in p.read(join(d, "Cargo.toml"))
        ):
            add(d, ["cargo", "run"], "Rust program", 1)
        if any(has(d, n) and "shiny" in p.read(join(d, n)) for n in ("app.R", "server.R")) or has(d, "ui.R"):
            add(d, ["Rscript", "-e", "shiny::runApp()"], "Shiny app", 0)
        if has(d, "mix.exs"):
            text = p.read(join(d, "mix.exs"))
            if re.search(r"\{:phoenix,|\bphoenix:", text):
                add(d, ["mix", "phx.server"], "Phoenix app", 0)
            elif re.search(r"\bmod:\s*\{", text):
                add(d, ["mix", "run", "--no-halt"], "Elixir application", 1)
        if has(d, "config.ru"):
            add(
                d,
                ["bundle", "exec", "rails", "server"] if has(d, "bin/rails") else ["bundle", "exec", "rackup"],
                "Ruby web app",
                0,
            )
    for f in p.files.values():
        if f.test:
            continue
        if f.lang == "py":
            m = re.search(r"^(\w+)\s*(?::[^=\n]+)?=\s*(FastAPI|Starlette|Litestar|Flask|Sanic|Quart)\(", f.src, re.M)
            made = re.search(r"^def (create_app|make_app)\(", f.src, re.M) if not m and "Flask(" in f.src else None
            if m or made:
                # Run from the folder its own imports are written for: the first one up without __init__.py.
                d = f.dir
                while d and join(d, "__init__.py") in p.files:
                    d = d.rsplit("/", 1)[0] if "/" in d else ""
                pkg = re.search(r"^\s*(?:from|import)\s+(\w+)", f.src, re.M)
                names = set(re.findall(r"^\s*(?:from|import)\s+(\w+)", f.src, re.M))
                if d and d.split("/")[-1] in names and pkg:
                    d = d.rsplit("/", 1)[0] if "/" in d else ""
                mod = f.rel[len(d) + 1 if d else 0 : -3].replace("/", ".")
                mod = mod[:-9] if mod.endswith(".__init__") else mod
                if made or m.group(2) == "Flask":
                    if not re.search(r"\.run\(", f.src) or "__main__" not in f.src:
                        add(d, ["python", "-m", "flask", "--app", mod, "run"], "Flask", 0)
                    else:
                        add(d, ["python", f.rel[len(d) + 1 if d else 0 :]], "Flask", 0)
                elif m.group(2) in ("Sanic", "Quart"):
                    add(d, ["python", f.rel[len(d) + 1 if d else 0 :]], m.group(2), 0)
                else:
                    add(d, ["python", "-m", "uvicorn", "%s:%s" % (mod, m.group(1))], m.group(2), 0)
        elif (
            f.lang == "go" and re.search(r"^package\s+main\b", f.src, re.M) and re.search(r"^func main\(", f.src, re.M)
        ):
            root = next(
                (
                    d
                    for m_, d in sorted(
                        (
                            (m_, d)
                            for d in spots
                            if has(d, "go.mod")
                            for m_ in [d]
                            if f.dir == d or f.dir.startswith(d + "/") or not d
                        ),
                        key=lambda x: -len(x[1]),
                    )
                ),
                None,
            )
            if root is not None:
                add(root, ["go", "run", "./" + f.dir[len(root) :].strip("/")], "Go program", 1)
    SERVES = {
        "py": r"\.serve_forever\(|uvicorn\.run\(|\bweb\.run_app\(",
        "js": r"\.listen\(\s*(?:\d|port|PORT|process\.env|config|\+)",
        "rb": r"TCPServer\.new|WEBrick::HTTPServer\.new|require ['\"]sinatra['\"]",
    }
    covered = {r[2] for r in found if r[0] < 2}
    for f in p.files.values():  # a file that opens a port is a server someone starts
        if (
            f.lang in SERVES
            and not f.test
            and re.search(SERVES[f.lang], f.src)
            and not any(d == "" or f.rel.startswith(d + "/") for d in covered)
        ):
            add("", [f.rel], "server", 0.5)
    for d, n, cmd, what in (
        ("", "mvnw", ["./mvnw", "spring-boot:run"], "Spring app"),
        ("", "gradlew", ["./gradlew", "bootRun"], "Spring app"),
    ):
        build = p.read("pom.xml") + p.read("build.gradle") + p.read("build.gradle.kts")
        if has(d, n) and "spring-boot" in build or has(d, n) and "springframework.boot" in build:
            add(d, cmd, what, 0)
            break
    for d, words, what, rank in (
        built_programs(p, has) + dotnet_programs(p, has) + kotlin_programs(p, has) + php_programs(p, has)
    ):
        add(d, words, what, rank)
    if not any(r[0] < 1 for r in found) or not found:
        for t in p.triggers:
            f = p.files[t[2]]
            if (
                t[0] == "Main programs"
                and not f.test
                and f.lang
                in ("py", "js", "rb", "php", "r") + (("ex", "erl") if f.rel.endswith((".exs", ".escript")) else ())
            ):
                add("", [f.rel], "script", 2)
        for rel in sorted(p.entry_hint):
            if p.files[rel].lang == "js" and not p.files[rel].test:
                add("", ["node", rel], "main file", 3)
        for n in ("main.py", "app.py", "server.py", "server.js", "index.js", "app.js", "main.rb", "app.rb", "main.R"):
            if n in p.files:
                if not any(r[3][-1] == n for r in found):
                    add("", [n], "looks like the main file", 3)
    if not found and has("", "index.html"):
        add("", ["index.html"], "web page", 3)
    return [(d, words, what) for _, _, d, words, what in sorted(found, key=lambda x: x[:2])]


MAIN = re.compile(r"\bmain\s*\([^;{)]*\)\s*(?:->\s*int\s*)?\{")
NOT_THE_APP = re.compile(r"test|bench|example|sample|demo|fuzz|tutorial", re.I)


def dotnet_programs(p, has):
    """C# projects that make a program, not a library."""
    out = []
    folders = {"/".join(f.dir.split("/")[:n]) for f in p.files.values() if f.lang == "cs" for n in range(5)}
    for d in sorted(folders, key=lambda d: (d.count("/"), d)):
        try:
            names = sorted(n for n in os.listdir(os.path.join(p.root, d)) if n.endswith(".csproj"))
        except OSError:
            continue
        for n in names:
            text, what = p.read(join(d, n)), join(d, n)
            web = "Microsoft.NET.Sdk.Web" in text
            if (web or re.search(r"<OutputType>\s*(Win)?Exe", text, re.I)) and not NOT_THE_APP.search(what):
                words = ["dotnet", "run"] + (["--project", d] if d else [])
                out.append(("", words, "ASP.NET Core app" if web else "C# program", 0 if web else 1))
    return out[:4]


def kotlin_programs(p, has):
    """What Gradle can run, or without Gradle a single file."""
    files = [f for f in p.files.values() if f.lang == "kt" and not f.test]
    out = []
    if files and has("", "gradlew"):
        for d in [""] + sorted({f.rel.split("/")[0] for f in files if "/" in f.rel}):
            build = p.read(join(d, "build.gradle.kts")) + p.read(join(d, "build.gradle"))
            if re.search(r"\bapplication\s*[{};\n]|[\"']application[\"']", build):
                words = ["./gradlew", ":%s:run" % d if d else "run"]
                out.append(
                    ("", words, "Ktor app" if "io.ktor" in build else "Kotlin program", 0 if "io.ktor" in build else 1)
                )
    elif not any(has("", n) for n in ("build.gradle", "build.gradle.kts", "pom.xml")):
        out = [
            ("", [f.rel], "Kotlin program", 2)
            for f in files
            if re.search(r"^(?:suspend )?fun main\b", f.src, re.M) and not NOT_THE_APP.search(f.rel)
        ]
    return out[:4]


def built_programs(p, has):
    """C, C++ and Java: how to build it, then what to run. [(folder, words, what it is, rank)]"""
    out = []
    lists = (
        {
            f: p.read(f)
            for f in ["CMakeLists.txt"]
            + sorted(join(d, "CMakeLists.txt") for d in p.dirs if d and d.count("/") < 3 and has(d, "CMakeLists.txt"))
        }
        if has("", "CMakeLists.txt")
        else {}
    )
    project = (re.search(r"\bproject\s*\(\s*([\w.-]+)", lists.get("CMakeLists.txt", ""), re.I) or [0, "app"])[1]
    for path, text in lists.items():
        d = path.rsplit("/", 1)[0] if "/" in path else ""
        for name in re.findall(r"^\s*add_executable\s*\(\s*\"?([^\s)\"]+)", text, re.M | re.I):
            name = re.sub(r"\$\{(?:CMAKE_)?PROJECT_NAME\}", project, name)
            if re.match(r"[\w.+-]+$", name) and not NOT_THE_APP.search(join(d, name)):
                out.append(
                    (
                        "",
                        "cmake -S . -B build then cmake --build build -j4 then".split()
                        + ["./" + join(join("build", d), name)],
                        "built with CMake",
                        1,
                    )
                )
    makefile = next((n for n in ("GNUmakefile", "makefile", "Makefile") if has("", n)), None)
    if makefile and not lists:
        for name in made_by(p.read(makefile))[:2]:
            out.append(("", ["make", "then", "./" + name], "built with make", 1))
    if (has("", "configure") or has("", "configure.ac")) and not out:
        name = (re.search(r"AC_INIT\(\s*\[?([\w.-]+)", p.read("configure.ac")) or [0, "program"])[1]
        out.append(
            (
                "",
                ([] if has("", "configure") else ["autoreconf", "-fi", "then"])
                + ["./configure", "then", "make", "-j4", "then", "./" + name],
                "built with make",
                1,
            )
        )
    if not out:
        for f in p.files.values():
            if (
                not f.test
                and not NOT_THE_APP.search(f.rel)
                and (
                    f.rel.endswith((".c", ".cc", ".cpp", ".cxx"))
                    and MAIN.search(f.src)
                    or f.lang == "java"
                    and "static void main" in f.src
                    and not has("", "pom.xml")
                )
            ):
                out.append(
                    ("", [f.rel], "%s program" % {".java": "Java", ".c": "C"}.get(os.path.splitext(f.rel)[1], "C++"), 2)
                )
    return out[:4]


def made_by(text):
    """The programs a Makefile links: targets whose recipe has `-o`."""
    values = dict(re.findall(r"^(\w+)\s*[:?]?=\s*([^#\n]*?)\s*$", text, re.M))
    fill = lambda t: re.sub(r"\$[({](\w+)[)}]", lambda m: values.get(m.group(1), ""), t)
    names = []
    for target, recipe in re.findall(r"^([^\s:#=][^:#=\n]*):(?!=)[^\n]*\n((?:\t[^\n]*\n?)+)", text, re.M):
        for name in fill(target).split():
            if (
                re.search(r"\s-o\b", recipe)
                and " -c" not in recipe
                and re.match(r"[\w./+-]+$", name)
                and "%" not in name
                and not name.endswith((".o", ".a", ".so", ".dylib"))
                and not NOT_THE_APP.search(name)
            ):
                names.append(name)
    return names


def php_programs(p, has):
    if not any(f.lang == "php" for f in p.files.values()):
        return []
    if has("", "artisan"):
        return [("", ["php", "artisan", "serve"], "Laravel", 0)]
    if has("", "public/index.php"):
        return [("", ["php", "-S", "localhost:8000", "-t", "public"], "PHP web app", 0)]
    if has("", "index.php"):
        return [("", ["php", "-S", "localhost:8000"], "PHP web app", 0)]
    return []


def in_words(d, words):
    return ("@%s " % d if d else "") + " ".join(w if re.match(r"^[\w@%+=:,./-]+$", w) else '"%s"' % w for w in words)


def memory(root, value=None):
    """Remembers, in your home folder, how you last started each project."""
    base = (
        os.environ.get("APPDATA")
        if os.name == "nt"
        else os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    )
    path = os.path.join(base or os.path.expanduser("~"), "codemap", "started.json")
    try:
        with open(path, encoding="utf-8") as fh:
            all_ = json.load(fh)
    except (OSError, ValueError):
        all_ = {}
    if not isinstance(all_, dict):
        all_ = {}
    if value is None:
        old = all_.get(root)
        return old if isinstance(old, str) else None
    try:
        all_[root] = value
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(all_, fh, indent=1)
    except OSError:
        pass
