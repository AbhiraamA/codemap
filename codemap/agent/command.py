"""The commands for coding agents: record, show, compare and agent. No questions asked, no colors, clear exit codes.

0: done, and nothing wrong was seen. 1: done, but the program failed or what you asked for isn't in the run.
2: codemap couldn't do it.
"""

import json
import os
import pkgutil
import sys
import time
import types

from .. import ui
from ..ui import ms
from . import runs
from .answers import NOTE, VIEWS, gaps
from .compare import compare
from .record import Stopped, record, start, stop, verdict
from .runs import me
from .saved import Run, safe

COMMANDS = ("record", "show", "compare", "agent")
PAGE, WIDE = 85, 420  # lines of the long part in one answer, and characters in a line
PAGE_JSON = 40


def first_word(argv):
    """The command, with codemap's own options before it skipped."""
    i = 0
    while i < len(argv):
        if argv[i] in ("-C", "--root", "-d", "--depth", "--width", "--slow"):
            i += 1
        elif not argv[i].startswith("-"):
            return argv[i]
        i += 1
    return None


def whole(text, name):
    if not text.isdigit() or not int(text):
        sys.exit("%s needs a whole number, not '%s'." % (name, safe(text)))
    return int(text)


def parse(argv):
    o = types.SimpleNamespace(
        cmd=None, root=None, json=False, seconds=None, start=False, stop=False, delete=None, number=None, first=1,
        install=False, rest=[], words=[], menu=False, no_checks=False, races=False, fresh=False, slow=None,
    )  # fmt: skip
    i = 0

    def value(name):
        nonlocal i
        i += 1
        if i >= len(argv):
            sys.exit("%s needs a value." % name)
        return argv[i]

    while i < len(argv):
        a = argv[i]
        if a in ("-h", "--help"):
            print(guide())
            sys.exit(0)
        elif a in ("-C", "--root"):
            o.root = value(a)
        elif a == "--json":
            o.json = True
        elif a in ("--debug", "--print", "--no-color", "--color"):
            pass
        elif a == "--width":
            value(a)
        elif a == "--from" and o.cmd in ("show", "compare"):
            o.first = whole(value(a), a)
        elif o.cmd == "record" and a in ("--for", "--run", "--delete"):
            v = value(a)
            if a == "--for":
                try:
                    o.seconds = float(v)
                except ValueError:
                    o.seconds = 0
                if not 0 < o.seconds < 1e6:
                    sys.exit("--for needs a number of seconds, like --for 20")
            elif a == "--run":
                o.number = whole(v, a)
            else:
                o.delete = v if v == "all" else whole(v, "--delete (a run, or all)")
        elif o.cmd == "record" and a in ("--start", "--races", "--no-checks", "--fresh"):
            setattr(o, a[2:].replace("-", "_"), True)
        elif o.cmd == "record" and a == "--stop":
            o.stop = True
            if i + 1 < len(argv) and argv[i + 1].isdigit():
                o.number = int(value(a))
        elif o.cmd == "agent" and a == "--install":
            o.install = True
        elif o.cmd is None and not a.startswith("-"):
            o.cmd = a
        elif o.cmd == "record" and (a == "--" or not a.startswith("-")):
            o.rest = argv[i + (a == "--") :]
            break
        elif a.startswith("-") and len(a) > 1:
            sys.exit("I don't know the option %s for '%s'. Try: %s agent" % (safe(a), o.cmd, me()))
        else:
            o.words.append(a)
        i += 1
    if o.root and not os.path.isdir(o.root):
        sys.exit("There's no folder at %s" % safe(o.root))
    return o


def main(argv):
    """Returns the exit code."""
    ui.USE_COLOR = False
    try:
        o = parse(argv)
        return {"record": do_record, "show": do_show, "compare": do_compare, "agent": do_agent}[o.cmd](o)
    except SystemExit as e:
        if isinstance(e.code, str):
            if "--json" in argv:
                print(json.dumps({"error": e.code}, ensure_ascii=False))
            print(e.code, file=sys.stderr)
            return 2
        return e.code or 0
    except Stopped:
        print("Stopped before the program had started.", file=sys.stderr)
        return 2


# ── printing an answer ──
def tell(o, a, r=None, again="", topic=None):
    """Prints one page of it, and how to get the next."""
    left_out = gaps(r, topic, a.only) if r is not None and topic else []
    long = a.data.get(a.key) if a.key else None
    if o.json:
        out = dict(a.data, about=a.title, note=NOTE)
        if left_out:
            out["not_recorded"] = left_out
        if isinstance(long, list):
            page = long[o.first - 1 :][:PAGE_JSON]
            out[a.key] = page
            rest = len(long) - (o.first - 1) - len(page)
            if rest > 0:
                out["left_out"] = {"count": rest, "of": a.key, "see": "%s --json --from %d" % (again, o.first + len(page))}  # fmt: skip
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return
    lines = [a.title] + a.before
    page = a.rows[o.first - 1 :][:PAGE]
    if o.first > 1:
        lines.append("(from line %d)" % o.first)
    lines += page
    rest = len(a.rows) - (o.first - 1) - len(page)
    if rest > 0:
        lines.append("LEFT OUT: %d more lines. See them: %s --from %d" % (rest, again, o.first + len(page)))
    lines += a.after
    if left_out:
        lines.append("NOT RECORDED (so not seen doesn't mean it didn't happen):")
        lines += ["  " + g for g in left_out]
    lines.append(NOTE)
    for l in lines:
        print(l if len(l) <= WIDE else l[: WIDE - 1] + "…")


# ── the commands ──
def do_record(o):
    if o.delete:
        return delete(o)
    root = os.path.realpath(o.root or os.getcwd())
    if o.start:
        number, s = start(o)
        if s["status"] == "running":
            ports = s.get("ports") or []
            at = " It listens on port %s." % " and ".join(map(str, ports)) if ports else " It hasn't opened a port."
            stop_with = "%s record --stop %d" % (me(), number)
            if o.json:
                print(json.dumps(dict(run=number, status="running", ports=ports, stop=stop_with)))
            else:
                print("Run %d is being recorded.%s Use it now, then stop it and see what happened: %s" % (number, at, stop_with))  # fmt: skip
                print("It stops by itself after %d seconds." % (o.seconds or 600))
            return 0
        r = Run(number, runs.load(number))
        print("It ended by itself.", file=sys.stderr)
    elif o.stop:
        number = stop(o.number, root)
        r = Run(number, runs.load(number))
    else:
        number, r = record(o)
    tell(o, VIEWS["summary"](r), again="%s show %d" % (me(), number))
    return verdict(r)


def delete(o):
    going = [n for n in runs.numbers() if runs.state(n)["status"] == "running"]
    which = [n for n in runs.numbers() if n not in going] if o.delete == "all" else [o.delete]
    if o.delete in going:
        sys.exit("Run %d is still going. Stop it first: %s record --stop %d" % (o.delete, me(), o.delete))
    if o.delete != "all" and o.delete not in runs.numbers():
        sys.exit("There's no run %d." % o.delete)
    for n in which:
        runs.delete(n)
    print(json.dumps({"deleted": which}) if o.json else "Deleted %s." % (", ".join("run %d" % n for n in which) or "nothing: no runs were saved"))  # fmt: skip
    return 0


def do_show(o):
    words = list(o.words)
    number = int(words.pop(0)) if words and words[0].isdigit() else None
    what = words.pop(0) if words else "summary"
    if what == "runs":
        return show_runs(o)
    if what not in VIEWS:
        sys.exit("I can show: %s, runs. For example: %s show slow" % (", ".join(VIEWS), me()))
    arg = " ".join(words) or None
    if what == "function" and not arg:
        sys.exit("Which function? For example: %s show function Cart.total, or file.py:12" % me())
    number = runs.choose(number, os.path.realpath(o.root or os.getcwd()))
    r = Run(number, runs.load(number))
    a = VIEWS[what](r, arg)
    again = "%s show %d %s%s" % (me(), number, what, " '%s'" % arg.replace("'", "'\\''") if arg else "")
    tell(o, a, r, again, what if what not in ("summary", "gaps", "output") else None)
    return 1 if a.data.get("found") is False else 0


def show_runs(o):
    out = []
    for n in reversed(runs.numbers()):
        s = runs.state(n)
        out.append(dict(run=n, status=s["status"], command=safe(s.get("command", "?")), folder=safe(s.get("root", "?")),
                        seconds_ago=int(time.time() - s.get("when", time.time())), exit_codes=s.get("ended")))  # fmt: skip
    if o.json:
        print(json.dumps({"runs": out}, ensure_ascii=False, indent=1))
        return 0
    print("Saved runs, newest first. The last %d are kept. Delete: %s record --delete <run>, or --delete all" % (runs.KEEP, me()))  # fmt: skip
    for r in out:
        print("  %d  %s  %s ago  %s  in %s" % (r["run"], r["status"], ms(max(1, r["seconds_ago"])), r["command"], r["folder"]))  # fmt: skip
    if not out:
        print("  none")
    return 0


def do_compare(o):
    if len(o.words) != 2 or not all(w.isdigit() for w in o.words):
        sys.exit("Say which two runs, the older first: %s compare 3 4. The list: %s show runs" % (me(), me()))
    root = os.path.realpath(o.root or os.getcwd())
    a, b = (Run(n, runs.load(n)) for n in [runs.choose(int(w), root) for w in o.words])
    tell(o, compare(a, b), b, "%s compare %s %s" % (me(), o.words[0], o.words[1]), "compare" if not o.json else None)
    return 0


# ── helping agents find it ──
def guide():
    return pkgutil.get_data("codemap.agent", "guide.md").decode("utf-8").strip().replace("{codemap}", me())


HEAD = """---
name: codemap
description: See what a program really did when it ran - which functions were called, with what, what they gave back, what failed, what was slow, what got stored, memory problems. Use when debugging wrong results, slowness, crashes or programs that talk to each other, when reading the code doesn't explain it, and to check that a fix worked.
---

"""


def do_agent(o):
    if o.words:
        sys.exit("'agent' takes no words, only --install.")
    if not o.install:
        print(json.dumps({"guide": guide()}, ensure_ascii=False) if o.json else guide())
        return 0
    folder = os.path.join(os.path.expanduser("~"), ".claude", "skills", "codemap")
    path = os.path.join(folder, "SKILL.md")
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            if "codemap record" not in fh.read().replace("-m codemap", "codemap").replace(".pyz", ""):
                sys.exit("There's already another skill at %s, so I left it alone." % path)
    os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(HEAD + guide() + "\n")
    print(json.dumps({"installed": path}) if o.json else "Installed for Claude Code: %s\nTo remove it, delete that folder." % path)  # fmt: skip
    return 0
