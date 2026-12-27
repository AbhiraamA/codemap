"""The menu you get by typing `codemap` on its own."""

import os
import re
import sys
from collections import Counter

from .live.command import view_watch
from .paths import short_root
from .project import Project
from .settings import LANG_NAMES
from .starting import in_words, memory, start_commands
from .ui import accent, bold, clean, cut, dim, head, pad, plural, say, warn
from .views.explorer import view_explore
from .views.map_browser import view_graph
from .views.text import view_map
from .window import me, no_window, open_window


def ask(text):
    try:
        return input(text).strip()
    except EOFError:
        return "q"


def choose_start(p):
    """Works out how to start the project, with the person having the last word. Returns a command line or None."""
    options, last = start_commands(p)[:9], memory(p.root)
    head("How do you start it?", "Watching runs the project on this computer, so only do this with code you trust.")
    if last:
        say("  " + bold("Enter") + "  same as last time: " + accent(clean(last)))
    best, used = [], set()
    for i, (d, words, what) in enumerate(options):
        key = (d or (words[0] if what == "server" else ""), words[0] in ("npm", "pnpm", "yarn", "bun"))
        if (
            key not in used
            and (len(best) < 4)
            and what not in ("script", "main file", "looks like the main file")
            or not best
        ):
            used.add(key)
            best.append(i)
    pick = " ".join(str(i + 1) for i in best)
    for i, (d, words, what) in enumerate(options):
        say("  " + bold(str(i + 1)) + "  " + pad(clean(in_words(d, words)), 46) + dim("  " + cut(clean(what), 50)))
    if not options and not last:
        say("  I couldn't tell how this one starts.")
    say()
    say(dim("  Type a number, several like 1 2, or your own command (use + between two programs)."))
    if options and not last:
        say(dim("  Just Enter starts: " + pick))
    got = ask("  > ")
    if got.lower() in ("q", "b"):
        return None
    if not got:
        got = last if last else pick
    if re.match(r"^\d+([ ,]+\d+)*$", got):
        nums = [int(n) - 1 for n in re.findall(r"\d+", got)]
        if any(n < 0 or n >= len(options) for n in nums):
            say(warn("  There's no number like that on the list."))
            return choose_start(p)
        got = " + ".join(in_words(*options[n][:2]) for n in nums)
    return got or None


def menu(o):
    root = os.path.realpath(o.root or os.getcwd())
    p = Project(root)
    if not p.files:
        say("\n  " + accent("codemap") + "  shows you how a codebase fits together, and what it does when it runs.\n")
        say("  There's no code I can read in " + clean(root) + ".")
        got = os.path.expanduser(ask("  Which folder is the project in? (or Enter to quit) > ").strip("'\""))
        if not got or got == "q":
            return
        if not os.path.isdir(got):
            sys.exit("  There's no folder at %s" % clean(got))
        o.root = got
        return menu(o)
    langs = Counter()
    for f in p.files.values():
        langs[LANG_NAMES[os.path.splitext(f.rel)[1].lower()]] += f.loc
    while True:
        say()
        say(
            accent("◆ " + clean(os.path.basename(root) or root))
            + dim("   %s, %s" % (plural(len(p.files), "file"), ", ".join(n for n, _ in langs.most_common(3))))
        )
        say()
        say(
            "  "
            + bold("1")
            + "  See the map           "
            + dim("boxes and lines you can walk through. Reads the code, never runs it")
        )
        say(
            "  "
            + bold("2")
            + "  Watch it run          "
            + dim("see it live: what's slow, what gets stored, memory bugs")
        )
        say("  " + bold("3") + "  Quick summary         " + dim("what starts it, what everything depends on"))
        say("  " + bold("4") + "  Search and read       " + dim("find any file or function, with its source"))
        if not os.environ.get("CODEMAP_WINDOW"):
            say("  " + bold("w") + "  Open in its own window")
        say("  " + bold("q") + "  Quit")
        say()
        got = ask("  > ").lower()
        if got == "w":
            if open_window(["-C", root], False):
                return say(dim("  Opened in its own window. This terminal is free to use."))
            no_window()
            continue
        if got in ("q", "quit", "exit"):
            return
        if got == "1":
            o.query = None
            view_graph(p, o)
        elif got == "2":
            line = choose_start(p)
            if not line:
                continue
            import shlex

            try:
                o.rest = shlex.split(line, posix=os.name != "nt")
            except ValueError:
                say(warn("  That command has an unclosed quote."))
                continue
            o.root = root
            try:
                view_watch(o)
                memory(root, line)
                here = "" if os.path.realpath(".") == root else " -C " + short_root(root)
                print(dim("  To do this again directly: ") + "%s%s watch %s" % (me(), here, clean(line)))
            except SystemExit as e:
                say("\n  " + warn(clean(e.code)) if isinstance(e.code, str) else "")
            ask(dim("\n  Enter for the menu > "))
        elif got == "3":
            view_map(p, o)
            ask(dim("  Enter for the menu > "))
        elif got == "4":
            view_explore(p, o)
