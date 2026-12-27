"""Starts the programs being watched, with recorders attached, and makes sure none are left behind."""

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time

from ..compiled.build import BUILD_TOOLS, Builder, kind_of
from ..compiled.copy import is_program
from ..project import Project
from ..recorders.install import compile_erlang, erlang_flags, write_recorders
from ..settings import SKIP_DIRS
from ..ui import clean

POSIX = os.name != "nt"
BEAM_TOOLS = ("mix", "elixir", "iex", "rebar3", "erl", "escript")
BEAM_FILES = (".exs", ".erl", ".escript")


def split_programs(words):
    """`python api.py + node web.js` -> one list of words for each program."""
    out = [[]]
    for w in words:
        if w == "+":
            out.append([])
        else:
            out[-1].append(w)
    return [x for x in out if x]


class Launcher:
    def __init__(self, o, root, folder, feed):
        self.o, self.root, self.folder, self.feed = o, root, folder, feed
        self.runs, self.said_to = [], None
        self.project = self.builder = None
        self.env = self.settings()

    def settings(self):
        """The environment that makes each language load its recorder."""
        write_recorders(self.folder)
        own = {"CODEMAP_LIVE": self.folder, "CODEMAP_ROOT": self.root, "CODEMAP_SKIP": ",".join(sorted(SKIP_DIRS))}
        own["CODEMAP_PAGE"] = "http://127.0.0.1:%d%s" % (self.feed.otel_port, self.feed.pages.path())
        env = dict(os.environ, PYTHONUNBUFFERED="1", **own)
        at = lambda n: os.path.join(self.folder, n).replace("\\", "/")
        joins = {
            "PYTHONPATH": (self.folder, os.pathsep, True),
            "NODE_OPTIONS": ('--require "%s" --experimental-vm-modules' % at("node_recorder.cjs"), " ", False),
            "RUBYOPT": ("-r" + at("ruby_recorder.rb"), " ", False),
        }
        if self.uses_erlang():
            if compile_erlang(self.folder):
                joins["ERL_AFLAGS"] = (erlang_flags(self.folder), " ", False)
            elif shutil.which("erl"):
                print("Elixir and Erlang can only be shown live with Erlang 27 or newer.", file=sys.stderr)
        for k, (v, sep, first) in joins.items():
            old = env.get(k)
            env[k] = v if not old else v + sep + old if first else old + sep + v
        # R reads the file named here before anyone's profile, then reads those itself as it always does.
        r = {"R_TESTS": at("r_recorder.R"), "CODEMAP_R_TESTS": os.environ.get("R_TESTS", "")}
        env.update(r)
        otel = {
            "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:%d" % self.feed.otel_port,
            "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
            "OTEL_TRACES_EXPORTER": "otlp",
            "OTEL_METRICS_EXPORTER": "none",
            "OTEL_LOGS_EXPORTER": "none",
            "OTEL_R_TRACES_EXPORTER": "none",  # R has a recorder, and prints an error if its OpenTelemetry isn't there
            "OTEL_BSP_SCHEDULE_DELAY": "300",
        }
        if "OTEL_EXPORTER_OTLP_ENDPOINT" in os.environ:
            otel = {}
        env.update(otel)
        with open(os.path.join(self.folder, "attach.sh"), "w") as fh:
            for k in list(own) + list(joins) + list(r) + list(otel):
                fh.write("export %s=%s\n" % (k, shlex.quote(env[k])))
        return env

    def uses_erlang(self):
        """Is there any Elixir or Erlang here? If not, there's no need to spend time on its recorder."""
        words = [w for w in self.o.rest or () if isinstance(w, str)]
        folders = {self.root, os.getcwd()} | {os.path.join(self.root, w[1:]) for w in words if w.startswith("@")}
        return (
            any(os.path.basename(w).split(".")[0] in BEAM_TOOLS or w.endswith(BEAM_FILES) for w in words)
            or any(os.path.exists(os.path.join(d, n)) for d in folders for n in ("mix.exs", "rebar.config"))
        )  # fmt: skip

    # ── working out what to run ──
    def plan(self, programs):
        """Builds whatever needs building, before anything starts."""
        return [self.plan_one(argv) for argv in programs]

    def plan_one(self, argv):
        home = self.root if self.o.menu else os.getcwd()
        if argv[0].startswith("@") and len(argv) > 1 and os.path.isdir(os.path.join(self.root, argv[0][1:])):
            home, argv = os.path.join(self.root, argv[0][1:]), argv[1:]  # @frontend npm run dev
        builder = self.get_builder() if kind_of(argv) or self.uses_php(argv, home) else None
        env, name = dict(self.env), None
        built = builder.ready(argv, home) if builder else None
        if built:
            name = (
                os.path.basename(built[0][0])
                if "cargo" in argv[0] and os.path.isabs(built[0][0])
                else self.short_name(argv, home)
            )
            argv, home, extra = built
            env.update(extra, CODEMAP_NAME=name)
            if builder.copy not in self.feed.copies:
                self.feed.copies.append(builder.copy)
            self.feed.checked = builder.used_checks or self.feed.checked
        tools = [
            os.path.join(b, v, "bin" if POSIX else "Scripts")
            for b in dict.fromkeys((home, self.root))
            for v in (".venv", "venv", "env")
        ]
        tools = [t for t in tools if os.path.isdir(t)]
        env["PATH"] = os.pathsep.join(tools + [env.get("PATH", "")])
        shown, argv = self.with_interpreter(argv, tools)
        exe = shutil.which(argv[0], path=env["PATH"])
        if not exe and os.path.isfile(os.path.join(home, argv[0])):
            exe = os.path.join(home, argv[0])
        if not exe:
            sys.exit(
                "I can't find '%s'. Is it installed?%s"
                % (
                    clean(argv[0]),
                    ""
                    if argv[0] not in ("npm", "pnpm", "yarn", "bun", "node", "npx")
                    else " Node comes from nodejs.org.",
                )
            )
        return dict(
            argv=[exe] + argv[1:],
            home=home,
            env=env,
            name=name or shown,
            ready_made=not built and os.path.realpath(exe).startswith(self.root + os.sep) and is_program(exe),
        )

    def uses_php(self, argv, home):
        return any(
            w.endswith(".php") or os.path.basename(w) in ("php", "composer", "symfony", "artisan") for w in argv
        ) or any(os.path.exists(os.path.join(d, "composer.json")) for d in (home, self.root))

    def get_builder(self):
        """The project is only read once, and only if something here needs it."""
        if not self.builder:
            self.project = Project(self.root)
            self.builder = Builder(self.project, self.folder, self.o)
            php = self.builder.php_env(self.env)
            self.env.update(php)
        return self.builder

    def short_name(self, argv, home):
        last = argv[len(argv) - argv[::-1].index("then") :] if "then" in argv else argv
        name = os.path.basename(last[0])
        if name == "go" and "run" in last:
            what = os.path.basename(os.path.normpath(next((a for a in last[2:] if not a.startswith("-")), ".")))
            return what if what != "." else os.path.basename(home)
        if name == "java" and "-jar" not in last:
            k = 1
            while k < len(last) and last[k].startswith("-"):
                k += 2 if last[k] in ("-cp", "-classpath", "--class-path", "-p", "--module-path") else 1
            return (
                last[k].split(".")[-1]
                if k < len(last) and not last[k].endswith(".java")
                else last[k]
                if k < len(last)
                else name
            )
        if name == "dotnet" and "run" in last:
            given = [b for a, b in zip(last, last[1:]) if a in ("--project", "-p", "--file")] + ["."]
            return re.sub(r"\.csproj$", "", os.path.basename(os.path.normpath(os.path.join(home, given[0]))))
        if name in ("cargo", "go", "dotnet") or name in BUILD_TOOLS:
            return " ".join([name] + [a for a in last[1:] if not a.startswith("-")][:2])
        return name

    def with_interpreter(self, argv, tools):
        """(name to show, command): a script gets the program that runs it put in front."""
        ext = os.path.splitext(argv[0])[1].lower()
        python = next(
            (q for t in tools for q in [os.path.join(t, "python" if POSIX else "python.exe")] if os.path.isfile(q)),
            shutil.which("python3") or shutil.which("python") or sys.executable,
        )
        if ext == ".py":
            return argv[0], [python] + argv
        if re.match(r"^python[\d.]*$", argv[0]):
            return " ".join(argv[2:3] if argv[1:2] == ["-m"] else argv[1:3]), argv if "/" in argv[0] else [
                python
            ] + argv[1:]
        if ext in (".js", ".mjs", ".cjs", ".ts", ".mts"):
            return argv[0], ["node"] + argv
        if ext in (".html", ".htm"):  # a plain page: we send it to the browser ourselves
            return argv[0], ["node", "--expose-internals", os.path.join(self.folder, "browser_plain.cjs")] + argv
        if ext in (".rb", ".php", ".r"):
            return argv[0], [{".rb": "ruby", ".php": "php", ".r": "Rscript"}[ext]] + argv
        if ext in BEAM_FILES:
            return argv[0], ["elixir" if ext == ".exs" else "escript"] + argv
        if argv[0] in ("node", "ruby", "npm", "npx", "go", "java", "php", "Rscript") + BEAM_TOOLS and len(argv) > 1:
            return " ".join(argv[:3]), argv
        return argv[0], argv

    # ── running ──
    def start(self, plans, heard):
        how = {"start_new_session": True} if POSIX else {"creationflags": 0x200}
        for i, p in enumerate(plans):
            tag = ",".join(x for x in (p["env"].get("OTEL_RESOURCE_ATTRIBUTES"), "codemap.run=%d" % i) if x)
            proc = subprocess.Popen(
                p["argv"],
                cwd=p["home"],
                env=dict(p["env"], OTEL_RESOURCE_ATTRIBUTES=tag),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                **how,
            )
            self.runs.append(dict(proc=proc, name=clean(p["name"])[:24], ready_made=p["ready_made"]))
            threading.Thread(target=self.listen, args=(i, proc.stdout, heard), daemon=True).start()

    def listen(self, n, pipe, heard):
        for raw in iter(pipe.readline, b""):
            text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", raw.decode("utf-8", "replace").rstrip("\r\n"))
            if self.feed.copies and self.feed.reader.heard(n, text):
                continue
            if self.feed.copies:
                self.feed.reader.gave_up(n, text)
            heard(n, clean(text.replace("\t", "    ")))

    def stop(self):
        """Ends every program, and everything they started. Nothing may interrupt this part."""
        for name in ("SIGHUP", "SIGTERM", "SIGINT"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), signal.SIG_IGN)
        ended = [r["proc"].poll() for r in self.runs]
        for r in self.runs if POSIX else ():  # ask them all at once, then make sure of each
            try:
                os.killpg(r["proc"].pid, signal.SIGTERM)
            except OSError:
                pass
        for r in self.runs:
            stop_group(r["proc"])
        signal.signal(signal.SIGINT, signal.default_int_handler)
        return ended


def stop_group(proc):
    for sig, wait in ((signal.SIGTERM, 2), (signal.SIGINT, 1.5), (getattr(signal, "SIGKILL", signal.SIGTERM), 2)):
        try:
            if POSIX:
                os.killpg(proc.pid, sig)
            elif proc.poll() is None:  # Windows: take the programs it started, too
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        except (OSError, ValueError):
            pass
        try:
            proc.wait(wait)
            if POSIX:
                os.killpg(proc.pid, 0)  # anything it started that is still going?
                time.sleep(0.1)
                continue
            return
        except subprocess.TimeoutExpired:
            continue
        except OSError:
            return
