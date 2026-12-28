"""The command line: reads the options and hands over to the right view."""

import os
import pkgutil
import shutil
import sys
import tempfile
import types

from . import __version__, ui
from .agent import command as agent
from .live.command import view_watch
from .menu import menu
from .project import Project
from .trace.command import view_trace
from .ui import clean, dim, say
from .views.explorer import view_explore
from .views.map_browser import view_graph
from .views.text import view_files, view_flow, view_focus, view_map
from .window import no_window, open_window

VIEWS = {
    "map": view_map,
    "files": view_files,
    "focus": view_focus,
    "flow": view_flow,
    "explore": view_explore,
    "graph": view_graph,
}


def parse(argv):
    o = types.SimpleNamespace(
        cmd="map",
        query=None,
        root=None,
        depth=6,
        tests=False,
        all=False,
        live=False,
        print=False,
        map=False,
        menu=False,
        window=False,
        debug=False,
        no_checks=False,
        races=False,
        fresh=False,
        slow=None,
        limit=8,
        rest=[],
        width=None,
        color=None,
    )
    words, i = [], 0

    def value(name):
        nonlocal i
        i += 1
        if i >= len(argv):
            sys.exit("%s needs a value." % name)
        return argv[i]

    while i < len(argv):
        a = argv[i]
        if a == "--version":
            print("codemap " + __version__)
            sys.exit()
        if a in ("-h", "--help"):
            print(pkgutil.get_data("codemap", "help.txt").decode("utf-8").strip())
            sys.exit()
        elif a in ("-C", "--root"):
            o.root = value(a)
        elif a in ("-d", "--depth", "--width"):
            v = value(a)
            if not v.isdigit() or not int(v):
                sys.exit("%s needs a whole number." % a)
            setattr(o, "width" if a == "--width" else "depth", int(v))
        elif a in (
            "--tests",
            "--all",
            "--live",
            "--print",
            "--map",
            "--debug",
            "--window",
            "--no-checks",
            "--races",
            "--fresh",
        ):
            setattr(o, a[2:].replace("-", "_"), True)
        elif a in ("--color", "--no-color"):
            o.color = a == "--color"
        elif a == "--slow":
            v = value(a)
            try:
                o.slow = max(0.0, min(5.0, float(v)))
            except ValueError:
                sys.exit("--slow needs a number of seconds, like --slow 0.4")
        elif words[:1] in (["trace"], ["watch"]):
            o.rest = argv[i:]
            break
        elif a.startswith("-") and len(a) > 1:
            sys.exit("I don't know the option %s. Try --help." % clean(a))
        else:
            words.append(a)
        i += 1
    o.menu = not words or (len(words) == 1 and words[0] not in VIEWS and words[0] not in ("trace", "watch"))
    if words and (words[0] in VIEWS or words[0] in ("trace", "watch")):
        o.cmd = words.pop(0)
        if o.cmd in ("focus", "flow", "graph"):
            o.query = " ".join(words) or None
        elif words:
            o.root = o.root or words[0]
    elif words:
        if not os.path.isdir(words[0]):
            sys.exit("'%s' isn't a folder or a command. Try --help." % clean(words[0]))
        o.root = words[0]
    if o.all:
        o.limit = 10**9
    return o


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    if os.name == "nt":
        os.system("")  # turns on color codes in older Windows terminals
    if agent.first_word(sys.argv[1:]) in agent.COMMANDS:
        sys.exit(agent.main(sys.argv[1:]))
    o = parse(sys.argv[1:])
    ui.USE_COLOR = o.color if o.color is not None else sys.stdout.isatty() and "NO_COLOR" not in os.environ
    ui.WIDTH = o.width or max(60, min(shutil.get_terminal_size((110, 30)).columns, 140))
    if o.root and not os.path.isdir(o.root):
        sys.exit("There's no folder at %s" % clean(o.root))
    if o.window:
        args = sys.argv[1:]
        args.remove("--window")  # the first one is ours; anything later belongs to the program
        opened = open_window(args, not o.menu and o.cmd not in ("graph", "explore"))
        if opened:
            return say(dim("  Opened in its own window. This terminal is free to use."))
        no_window()
        sys.exit(1)
    if o.cmd == "trace":
        return view_trace(o)
    if o.cmd == "watch":
        return view_watch(o)
    if o.menu and sys.stdin.isatty() and sys.stdout.isatty() and not o.print:
        return menu(o)
    p = Project(o.root or os.getcwd())
    if not p.files:
        sys.exit("No source code I can read in %s. Try --help for the languages I know." % clean(p.root))
    VIEWS[o.cmd](p, o)


def run():
    """What the installed `codemap` command calls."""
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except BrokenPipeError:  # e.g. piped into head
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    except Exception as e:
        if "--debug" in sys.argv:
            raise
        if isinstance(e, OSError) and e.errno == 5 or type(e).__module__.endswith("curses") and not sys.stdout.isatty():
            os._exit(1)  # the window was closed: nobody is left to tell
        import traceback

        fd, path = tempfile.mkstemp(prefix="codemap-problem-", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(
                "codemap %s, Python %s, %s\n%s\n\n"
                % (__version__, sys.version.split()[0], sys.platform, " ".join(sys.argv[1:]))
            )
            traceback.print_exc(file=fh)
        sys.exit("Codemap itself hit a problem: %s: %s\nThe details are in %s" % (type(e).__name__, str(e)[:200], path))
