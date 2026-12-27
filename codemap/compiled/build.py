"""Works out what a command needs before it can be followed, and builds it in the temporary copy."""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile

from .. import ui
from ..paths import join
from ..ui import clean, dim, say, warn
from . import c, insert, kotlin, php
from .copy import Copy

BUILD_TOOLS = {
    "make",
    "gmake",
    "cmake",
    "ninja",
    "meson",
    "mvn",
    "mvnw",
    "gradle",
    "gradlew",
    "ant",
    "javac",
    "gcc",
    "g++",
    "clang",
    "clang++",
    "cc",
    "c++",
    "rustc",
    "configure",
    "bazel",
    "just",
    "autogen.sh",
}
GO_VALUES = {
    "-tags",
    "-ldflags",
    "-gcflags",
    "-asmflags",
    "-mod",
    "-modfile",
    "-p",
    "-buildmode",
    "-C",
    "-o",
    "-overlay",
    "-pkgdir",
}
DOTNET_BUILDS = ("build", "msbuild", "publish", "pack", "watch", "vstest", "clean", "restore")
DOTNET_VALUES = set(
    "-c --configuration -f --framework -r --runtime -a --arch --os -v --verbosity --artifacts-path --property".split()
)
DOTNET_RUN_VALUES = DOTNET_VALUES | set("--project -p --file -lp --launch-profile -e --environment".split())
TRIES = 12


class CannotBuild(Exception):
    pass


def split_then(argv):
    """`make then ./server 8080` -> [[make], [./server, 8080]]"""
    out = [[]]
    for a in argv:
        if a == "then":
            out.append([])
        else:
            out[-1].append(a)
    return [x for x in out if x]


def kind_of(argv):
    """What kind of command is this? None means it needs nothing from us."""
    name = os.path.basename(argv[0])
    ext = os.path.splitext(name)[1].lower()
    if "then" in argv[1:-1]:
        return "steps"
    if ext in c.EXTS:
        return "c file"
    if ext in (".rs", ".go", ".java", ".kt"):
        return ext[1:] + " file"
    words = [a for a in argv[1:] if not a.startswith(("+", "-"))]
    if name == "cargo" and words:
        return (
            "cargo run"
            if words[0] in ("run", "r")
            else "cargo test"
            if words[0] in ("test", "t", "bench")
            else "in copy"
        )
    if name == "go" and words:
        return "go run" if words[0] == "run" else "in copy" if words[0] == "test" else None
    if name == "java" and any(a.endswith(".java") for a in argv[1:]):
        return "java file"
    if ext == ".cs":
        return "cs file"
    if name == "dotnet" and words:
        if words[0] in ("run", "test"):
            return "dotnet " + words[0]
        return "cs file" if words[0].endswith(".cs") else "in copy" if words[0] in DOTNET_BUILDS else None
    return "in copy" if name in BUILD_TOOLS else None


class Builder:
    """Builds one command. `ready()` gives back what to run in its place, where, and with which settings."""

    def __init__(self, project, live, o):
        self.p, self.live, self.o = project, live, o
        self.checks = "races" if o.races else "" if o.no_checks else "memory"
        self.used_checks, self.copy, self.told = "", None, False
        self.functions, self.took = 0, 0.0

    # ── PHP needs no build ──
    def php_env(self, env):
        files = [f for f in self.p.files.values() if f.lang == "php"]
        if not files or not shutil.which("php"):
            return {}
        folder = os.path.join(self.live, "php")
        os.makedirs(os.path.join(folder, "ini"), exist_ok=True)
        put, table = insert.Inserter(), {}
        import pkgutil

        with open(os.path.join(folder, "recorder.php"), "wb") as fh:
            fh.write(pkgutil.get_data("codemap.recorders", "php_recorder.php"))
        for i, f in enumerate(files):
            real = os.path.realpath(os.path.join(self.p.root, f.rel))
            text, encoding = insert.read_text(real)
            new = php.without_shebang(put.rewrite(php, f.rel, text))
            path = os.path.join(folder, "%d.php" % i)
            with open(path, "wb") as fh:
                fh.write(new.encode(encoding))
            if self.php_ok(text, path):
                top = insert.Body.__new__(insert.Body)
                top.line, top.name = 1, "loads " + f.rel
                table[real] = [
                    path,
                    put.number(f.rel, top),
                    f.rel,
                    not new.startswith("#!") and "__halt_compiler" not in new,
                ]
        with open(os.path.join(folder, "files.json"), "w") as fh:
            json.dump(table, fh)
        with open(os.path.join(folder, "ini", "codemap.ini"), "w") as fh:
            fh.write(
                'auto_prepend_file="%s"\nopcache.enable=0\nopcache.enable_cli=0\n'
                % os.path.join(folder, "recorder.php").replace("\\", "/")
            )
        return {
            "CODEMAP_PHP": os.path.join(folder, "files.json"),
            "PHP_INI_SCAN_DIR": env.get("PHP_INI_SCAN_DIR", "") + os.pathsep + os.path.join(folder, "ini"),
        }

    def php_ok(self, text, path):
        """A stray brace in a template can fool the reader. Few files have enough HTML in them to be at risk, so only those are checked."""
        if text.count("<?php") + text.count("<?=") + text.count("?>") < 2:
            return True
        return subprocess.run(["php", "-n", "-l", path], capture_output=True).returncode == 0

    # ── everything that is built ──
    def languages(self, kind, argv):
        known = {
            "c file": {"c"},
            "rs file": {"rs"},
            "go file": {"go"},
            "java file": {"java"},
            "kt file": {"kt", "java"},
            "cargo run": {"rs", "c"},
            "cargo test": {"rs", "c"},
            "go run": {"go"},
            "cs file": {"cs"},
            "dotnet run": {"cs"},
            "dotnet test": {"cs"},
        }.get(kind)
        gradle = os.path.basename(argv[0]) in ("gradle", "gradlew")  # the only build tool Kotlin is followed with
        built = {"c", "rs", "go", "java", "cs"} | ({"kt"} if gradle else set())
        return known or {f.lang for f in self.p.files.values()} & built

    def ready(self, argv, home):
        """(command, folder, settings), or None if this command needs nothing from us."""
        kind = kind_of(argv)
        if not kind:
            return None
        langs = self.languages(kind, argv)
        if os.name == "nt":
            if kind not in ("steps", "in copy", "dotnet run", "dotnet test"):
                sys.exit(
                    "Following programs that are built first doesn't work on Windows itself yet. It does inside WSL."
                )
            return None
        if not langs:
            return None
        checks = self.checks
        while True:
            try:
                return self.attempt(kind, argv, home, langs, checks)
            except CannotBuild as e:
                if checks and re.search(r"[al]?san\b|sanitize|-static|libubsan|libtsan", str(e)):
                    say(
                        warn(
                            "  This can't be built with the %s checks, so I'm leaving them out."
                            % ("memory" if checks == "memory" else "thread")
                        )
                    )
                    checks = ""
                    continue
                sys.exit(
                    "\n%s\n\n%s"
                    % (
                        "\n".join("  " + clean(l) for l in str(e).strip().split("\n")[-30:]),
                        "The build stopped there. That's from your project's own build, run on a temporary copy.\nDoes it build without codemap? If it does, add --fresh to start from a clean copy.",
                    )
                )

    def attempt(self, kind, argv, home, langs, checks):
        t = time.time()
        rel = os.path.relpath(home, self.p.root).replace(os.sep, "/")
        rel = "" if rel == "." or rel.startswith("..") else rel
        if not self.copy or self.copy.checks != checks:
            self.copy = Copy(self.p, checks, self.o.fresh)
        copy = self.copy
        copy.single = join(rel, next((a for a in argv if a.endswith(".rs")), "")) if kind == "rs file" else None
        say(dim("  Making a copy with recording added. Your own files stay as they are."))
        self.functions = copy.refresh(langs)
        self.used_checks = c.set_up(copy.tools, checks) if "c" in langs else ""
        if not any(f.lang == "c" for f in self.p.files.values()):
            self.used_checks = ""
        if "go" in langs and checks == "races":
            self.used_checks = "races"
        self.env = self.settings()
        os.makedirs(os.path.join(copy.base, "out"), exist_ok=True)
        there = os.path.join(copy.dir, rel)
        ready = getattr(self, "do_" + kind.replace(" ", "_"))(argv, there, rel)
        copy.save()
        copy.tidy()
        self.took = time.time() - t
        self.tell()
        return ready

    def tell(self):
        checks = {"memory": "Memory checks are on.", "races": "Thread checks are on."}.get(self.used_checks, "")
        say(dim("  Built in %s. Recording %s functions. %s" % (ui.ms(self.took), format(self.functions, ","), checks)))
        left = {r: v for r, v in self.copy.leave.items() if any(n >= 0 for n in v) and r in self.copy.files}
        if left:
            names = [
                "%s:%d" % (r, n) if n else r for r in sorted(left) for n in sorted(left[r]) if n > 0 or left[r] == {0}
            ] or sorted(left)
            say(
                dim(
                    "  Not recorded, because the build didn't accept it there: "
                    + ", ".join(names[:4])
                    + (" and %d more" % (len(names) - 4) if len(names) > 4 else "")
                )
            )

    def settings(self):
        """Environment for building."""
        copy = self.copy
        env = dict(os.environ)
        env["PATH"] = os.path.join(copy.tools, "bin") + os.pathsep + env.get("PATH", "")
        env["ASAN_OPTIONS"] = "detect_leaks=0"
        env.pop("CARGO_TARGET_DIR", None)
        for k in ("CC", "CXX"):
            name = os.path.basename(env.get(k, "").split(" ")[0])
            if name:
                env[k] = os.path.join(copy.tools, "bin", name) if name in c.COMPILERS else {"CC": "cc", "CXX": "c++"}[k]
        if os.name != "nt":
            env["RUSTC_WORKSPACE_WRAPPER"] = os.path.join(copy.tools, "rustc.sh")
        if "cs" in copy.langs:
            env["CustomAfterMicrosoftCommonTargets"] = os.path.join(copy.tools, "csharp", "codemap.targets")
            env.update(MSBUILDDISABLENODEREUSE="1", UseSharedCompilation="false", DOTNET_CLI_USE_MSBUILD_SERVER="0")
        env["GOFLAGS"] = (env.get("GOFLAGS", "") + " -buildvcs=false").strip()
        return env

    def running(self):
        """Environment for running: carry on after a problem, as the program would have by itself."""
        leaks = "detect_leaks=%d" % (sys.platform.startswith("linux"))
        extra = {
            "ASAN_OPTIONS": "halt_on_error=0:print_legend=0:exitcode=0:abort_on_error=0:color=never:" + leaks,
            "LSAN_OPTIONS": "exitcode=0:print_suppressions=0",
            "UBSAN_OPTIONS": "print_stacktrace=1:halt_on_error=0:color=never",
            "TSAN_OPTIONS": "halt_on_error=0:exitcode=0:history_size=4:color=never",
            "GORACE": "halt_on_error=0 exitcode=0",
        }
        for k in list(extra):
            if os.environ.get(k):  # the person's own settings, such as suppressions, still count
                extra[k] += (" " if k == "GORACE" else ":") + os.environ[k]
        cpp = any(r.endswith((".cc", ".cpp", ".cxx")) for r in self.copy.inserter.places)
        if "kt" in self.copy.langs:
            both = any(r.endswith(".java") for r in self.copy.inserter.places)
            extra["CODEMAP_JVM"] = "Kotlin + Java" if both else "Kotlin"
        return dict(extra, CODEMAP_LANG="C++" if cpp else "C")

    def build(self, commands, there, env=None, again=None):
        """Runs build commands in order. When one stops at something we added, takes that out and tries again."""
        for _ in range(TRIES):
            for argv in commands:
                code, said = self.run(argv, there, env)
                if code:
                    break
            else:
                return
            if again and re.search(r"undefined reference|undefined symbol|symbol\(s\) not found", said):
                commands, again = again, None
                continue
            if not self.copy.give_way(said, there):
                raise CannotBuild(self.copy.real(said))
            self.functions = self.copy.refresh(self.copy.langs)
        raise CannotBuild(self.copy.real(said))

    def run(self, argv, there, env=None):
        env = dict(self.env, **(env or {}))
        exe = shutil.which(argv[0], path=env["PATH"]) if "/" not in argv[0] else os.path.join(there, argv[0])
        if not exe or not os.path.exists(exe):
            raise CannotBuild("I can't find '%s'. Is it installed?" % argv[0])
        show = sys.stdout.isatty()
        proc = subprocess.Popen(
            [exe] + argv[1:],
            cwd=there,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        lines = []
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", "replace").rstrip()
                lines.append(line)
                if show and line.strip():
                    sys.stdout.write("\r\x1b[K  " + ui.cut(clean(self.copy.real(line)).strip(), max(20, ui.WIDTH - 4)))
                    sys.stdout.flush()
        finally:
            if proc.poll() is None and sys.exc_info()[0]:
                proc.kill()
            if show:
                sys.stdout.write("\r\x1b[K")
        return proc.wait(), "\n".join(lines)

    # ── one per kind of command ──
    def do_steps(self, argv, there, rel):
        steps = split_then(argv)
        self.build(steps[:-1], there)
        return self.last(steps[-1], there, rel)

    def last(self, argv, there, rel):
        """The program itself: the one we just built, started from your own folder."""
        real = os.path.join(self.p.root, rel)
        if kind_of(argv):
            raise CannotBuild(
                "The last step has to be the program itself, such as ./server. '%s' is another build step."
                % " ".join(argv)
            )

        def ours(word):
            """A file the build made exists only in the copy."""
            path = os.path.normpath(os.path.join(rel, word)).replace(os.sep, "/")
            full = os.path.join(self.copy.dir, path)
            made = (
                os.path.exists(full)
                and path not in self.copy.files
                and not any(f.startswith(path + "/") for f in self.copy.files)
            )
            return full if made and word not in ("", ".", "/") and not os.path.isabs(word) else word

        out = []
        for i, a in enumerate(argv):
            if i == 0 and "/" not in a:
                out.append(a)
            else:
                out.append(os.pathsep.join(ours(x) for x in a.split(os.pathsep)) if "://" not in a else a)
        return out, real, self.running()

    def do_in_copy(self, argv, there, rel):
        """make run, mvn exec, go test: the tool starts the program itself, so all of it happens in the copy."""
        if os.path.basename(argv[0]) == "go":
            race = ["-race"] if self.used_checks == "races" else []
            argv = argv[:2] + race + argv[2:]
            self.build([argv[:2] + ["-run", "^$"] + argv[2:]], there)
        if "kt" in self.copy.langs:
            argv = self.gradle(argv, there)
        env = {k: v for k, v in self.env.items() if os.environ.get(k) != v}
        env.update(self.running())
        return argv, there, env

    def do_c_file(self, argv, there, rel):
        exe = os.path.join(self.copy.base, "out", os.path.splitext(os.path.basename(argv[0]))[0])
        main = os.path.normpath(join(rel, argv[0])).replace(os.sep, "/")
        if main not in self.p.files:
            raise CannotBuild("There's no file called %s here." % argv[0])
        first, *second = c.compile_command(self.p.files, main, exe)
        self.build([first], self.copy.dir, again=[second[0]] if second else None)
        return [exe] + argv[1:], os.path.join(self.p.root, rel), self.running()

    def do_rs_file(self, argv, there, rel):
        exe = os.path.join(self.copy.base, "out", os.path.splitext(os.path.basename(argv[0]))[0])
        lib = os.path.join(self.copy.tools, "rust")
        self.build(
            [
                [
                    "rustc",
                    "--edition",
                    "2021",
                    "--crate-type",
                    "rlib",
                    "--crate-name",
                    "codemap_rec",
                    "-O",
                    os.path.join(lib, "lib.rs"),
                    "--out-dir",
                    lib,
                ],
                [
                    "rustc",
                    "--edition",
                    "2021",
                    "-g",
                    argv[0],
                    "-o",
                    exe,
                    "--extern",
                    "codemap_rec=" + os.path.join(lib, "libcodemap_rec.rlib"),
                    "--cap-lints",
                    "warn",
                ],
            ],
            there,
        )
        return [exe] + argv[1:], os.path.join(self.p.root, rel), self.running()

    def do_cargo_run(self, argv, there, rel):
        """Cargo decides which program to run, so we ask it: a stand-in 'runner' writes the answer down instead of running it."""
        want, runner = os.path.join(self.copy.base, "out", "want"), os.path.join(self.copy.tools, "want.sh")
        with open(runner, "w") as fh:
            fh.write('#!/bin/sh\nprintf \'%s\\0\' "$@" > "$CODEMAP_WANT"\n')
        os.chmod(runner, 0o755)
        said = subprocess.run(["rustc", "-vV"], capture_output=True, cwd=there).stdout.decode()
        triple = (re.search(r"^host: (\S+)", said, re.M) or [0, ""])[1]
        if os.path.exists(want):
            os.unlink(want)
        self.build(
            [argv], there, {"CARGO_TARGET_%s_RUNNER" % triple.upper().replace("-", "_"): runner, "CODEMAP_WANT": want}
        )
        with open(want, encoding="utf-8") as fh:
            command = fh.read().split("\0")[:-1]
        return [os.path.join(there, command[0])] + command[1:], os.path.join(self.p.root, rel), self.running()

    def do_cargo_test(self, argv, there, rel):
        at = argv.index("--") if "--" in argv else len(argv)
        self.build([argv[:at] + ["--no-run"]], there)
        return self.do_in_copy(argv, there, rel)

    def do_go_file(self, argv, there, rel):
        n = next((i for i, a in enumerate(argv) if not a.endswith(".go")), len(argv))
        return self.do_go_run(["go", "run"] + argv[:n] + argv[n:], there, rel)

    def do_go_run(self, argv, there, rel):
        i, exe = 2, os.path.join(self.copy.base, "out", "program" + (".exe" if os.name == "nt" else ""))
        while i < len(argv) and argv[i].startswith("-"):
            i += 2 if argv[i] in GO_VALUES else 1
        flags, k = argv[2:i], i
        while k < len(argv) and argv[k].endswith(".go"):
            k += 1
        k = max(k, i + 1)
        race = ["-race"] if self.used_checks == "races" and "-race" not in flags else []
        self.build([["go", "build"] + flags + race + ["-o", exe] + argv[i:k]], there)
        return [exe] + argv[k:], os.path.join(self.p.root, rel), self.running()

    def do_java_file(self, argv, there, rel):
        i = next(i for i, a in enumerate(argv) if a.endswith(".java"))
        flags, main, out = argv[1:i], argv[i], os.path.join(self.copy.base, "out", "java")
        f = self.p.files.get(os.path.normpath(join(rel, main)).replace(os.sep, "/"))
        if not f:
            raise CannotBuild("There's no file called %s here." % main)
        package = (re.search(r"^\s*package\s+([\w.]+)", f.src, re.M) or [0, ""])[1]
        up = "/".join(f.dir.split("/")[: -len(package.split("."))]) if package else f.dir
        shutil.rmtree(out, ignore_errors=True)
        given = next((flags[k + 1] for k, a in enumerate(flags[:-1]) if a in ("-cp", "-classpath", "--class-path")), "")
        self.build(
            [
                ["javac", "-g", "-d", out, "-sourcepath", os.path.join(self.copy.dir, up)]
                + (["-cp", given] if given else [])
                + [main]
            ],
            there,
        )
        flags = [
            a
            for k, a in enumerate(flags)
            if a not in ("-cp", "-classpath", "--class-path")
            and (not k or flags[k - 1] not in ("-cp", "-classpath", "--class-path"))
        ]
        name = (package + "." if package else "") + f.base[:-5]
        return (
            ["java"] + flags + ["-cp", out + (os.pathsep + given if given else ""), name] + argv[i + 1 :],
            os.path.join(self.p.root, rel),
            self.running(),
        )

    # ── C# ──
    def do_cs_file(self, argv, there, rel):
        i = next(i for i, a in enumerate(argv) if a.endswith(".cs"))
        folder = os.path.dirname(os.path.join(there, argv[i]))
        if not os.path.isfile(os.path.join(there, argv[i])):
            raise CannotBuild("There's no file called %s here." % argv[i])
        if any(n.endswith(".csproj") for n in os.listdir(folder)):  # part of a project, so it can't run alone
            what = ["--project", os.path.dirname(argv[i]) or "."]
        else:
            what = ["--file", argv[i]]
        return self.do_dotnet_run(["dotnet", "run"] + what + ["--"] + argv[i + 1 :], there, rel)

    def do_dotnet_run(self, argv, there, rel):
        """Builds in the copy, then starts it from your own folder with the options you gave."""
        options, given, what, i = [], [], None, argv.index("run") + 1
        inside = lambda path: path if os.path.isabs(path) else os.path.normpath(os.path.join(there, path))
        while i < len(argv) and argv[i].startswith("-") and argv[i] != "--":
            word, _, value = argv[i].partition("=")
            takes = argv[i] in DOTNET_RUN_VALUES and i + 1 < len(argv)
            if word in ("--project", "--file", "-p") and (takes or value and word != "-p"):
                what = ["--file" if word == "--file" else "--project", inside(value or argv[i + 1])]
            elif argv[i] != "--no-build":
                options += argv[i : i + 1 + takes]
                if word in DOTNET_VALUES or word.startswith(("-p:", "--property:", "--self-contained", "--sc")):
                    given += argv[i : i + 1 + takes]
            i += 1 + takes
        rest = argv[i + 1 :] if argv[i : i + 1] == ["--"] else argv[i:]
        if not what and rest and rest[0].endswith(".cs") and not any(n.endswith("proj") for n in os.listdir(there)):
            what, rest = ["--file", inside(rest[0])], rest[1:]
        if not what:
            what = ["--project", there]
        self.build([["dotnet", "build", what[1]] + given], there)
        run = ["dotnet", "run", "--no-build"] + what + options + (["--"] + rest if rest else [])
        return run, os.path.join(self.p.root, rel), self.running()

    def do_dotnet_test(self, argv, there, rel):
        given, i = [], argv.index("test") + 1
        while i < len(argv) and argv[i] != "--":
            takes = argv[i] in DOTNET_VALUES and i + 1 < len(argv)
            if takes or argv[i].startswith(("-p:", "--property:")):
                given += argv[i : i + 1 + takes]
            elif argv[i] in ("--project", "--solution") and i + 1 < len(argv):
                given.insert(0, argv[i + 1])
                takes = True
            elif i == argv.index("test") + 1 and not argv[i].startswith("-"):
                given.insert(0, argv[i])
            i += 1 + takes
        self.build([["dotnet", "build"] + given], there)
        return self.do_in_copy(argv, there, rel)

    # ── Kotlin ──
    def recorder_jar(self):
        """The recorder for Kotlin and Java, ready to use. Made once for each copy."""
        jar, folder = self.copy.recorder_jar(), os.path.join(self.copy.tools, "kotlin")
        if os.path.exists(jar):
            return jar
        javac = shutil.which("javac") or os.path.join(os.environ.get("JAVA_HOME", ""), "bin", "javac")
        if not os.path.exists(javac):
            raise CannotBuild("Following Kotlin needs a JDK, and I can't find 'javac'. Is one installed?")
        classes = os.path.join(folder, "classes")
        command = [javac, "-nowarn", "-encoding", "UTF-8", "-d", classes] + sorted([*kotlin.STUBS, *kotlin.SOURCES])
        if self.run(command[:1] + ["--release", "8"] + command[1:], folder)[0]:  # too old or too new to know Java 8
            code, said = self.run(command, folder)
            if code:
                raise CannotBuild(said)
        with zipfile.ZipFile(jar + ".new", "w") as z:
            for d, _, names in os.walk(classes):
                for n in names:
                    rel = os.path.relpath(os.path.join(d, n), classes).replace(os.sep, "/")
                    if rel.startswith("codemaprec/") or "DebugProbesKt" in rel:
                        z.write(os.path.join(d, n), rel)
        os.replace(jar + ".new", jar)
        return jar

    def gradle(self, argv, there):
        """Compiles first, so that anything the compiler turns down can be taken out. Then runs what you asked for."""
        self.recorder_jar()
        homes = [os.environ.get("GRADLE_USER_HOME") or os.path.expanduser("~/.gradle"), there, self.copy.dir]
        extra = ["--no-daemon", "--no-build-cache", "-I", os.path.join(self.copy.tools, "kotlin", "codemap.gradle")]
        extra += ["-Pkotlin.compiler.execution.strategy=in-process", "-Dorg.gradle.configuration-cache=false"]
        extra.append("-Dorg.gradle.jvmargs=" + kotlin.memory([os.path.join(d, "gradle.properties") for d in homes]))
        self.build([argv + extra + ["-Pcodemap.compile=true"]], there)
        return argv + extra

    def do_kt_file(self, argv, there, rel):
        main = self.p.files.get(os.path.normpath(join(rel, argv[0])).replace(os.sep, "/"))
        if not main:
            raise CannotBuild("There's no file called %s here." % argv[0])
        kotlinc, lib = os.path.realpath(shutil.which("kotlinc") or ""), None
        for up in range(1, 4):
            for sub in ("lib", os.path.join("libexec", "lib")):
                home = os.path.join(kotlinc, *[".."] * up, sub)
                if not lib and os.path.exists(os.path.join(home, "kotlin-stdlib.jar")):
                    lib = os.path.normpath(home)
        if not lib:
            raise CannotBuild("I can't find 'kotlinc' and Kotlin's own library next to it. Is Kotlin installed?")
        files, todo = [], [main.rel]
        while todo:  # the file, and every file it uses
            f = self.p.files.get(todo.pop())
            if f and f.lang in ("kt", "java") and f.rel not in files:
                files.append(f.rel)
                todo += list(f.out)
        jars = [self.recorder_jar(), os.path.join(lib, "kotlin-stdlib.jar")]
        if any("kotlinx.coroutines" in self.p.files[r].src for r in files):
            jars.append(os.path.join(lib, "kotlinx-coroutines-core-jvm.jar"))
        jars += [j for j in os.environ.get("CLASSPATH", "").split(os.pathsep) if j]
        out = os.path.join(self.copy.base, "out", "kotlin")
        shutil.rmtree(out, ignore_errors=True)
        steps = [["kotlinc"] + files + ["-nowarn", "-d", out, "-cp", os.pathsep.join(jars)]]
        java = [r for r in files if r.endswith(".java")]
        if java:
            steps.append(["javac", "-g", "-nowarn", "-d", out, "-cp", os.pathsep.join(jars + [out])] + java)
        self.build(steps, self.copy.dir)
        name = [kotlin.main_class(main.src, main.base)] + argv[1:]
        classpath = os.pathsep.join([jars[0], out] + jars[1:])
        return ["java", "-cp", classpath] + name, os.path.join(self.p.root, rel), self.running()
