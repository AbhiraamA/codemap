"""`codemap record`: runs programs without the live screen and saves what happened."""

import contextlib
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time

from ..live.command import tips
from ..live.feed import LiveFeed
from ..live.launch import Launcher, split_programs
from ..ui import clean, plural
from ..window import relaunch
from . import runs
from .runs import me
from .saved import Collector, Run, hide_words, safe

FORGOTTEN = 600  # seconds: one started in the background stops by itself, in case nobody comes back for it
SETTLE = 1.5  # seconds without news before a program in the background counts as up


class Stopped(Exception):
    """Someone asked us to stop: end the programs and save what there is."""


def note(text):
    """What isn't part of the answer goes to stderr, so --json stays clean."""
    print(text, file=sys.stderr, flush=True)


def record(o):
    """Runs it to the end, or until time is up. Returns (run number, the saved run)."""
    root = os.path.realpath(o.root or os.getcwd())
    programs = split_programs(o.rest)
    if not programs:
        sys.exit("Say what to run: %s record <command>, for example: %s record app.py" % (me(), me()))
    number = o.number or runs.new_run(root=root, command=" ".join(hide_words(o.rest)), pid=os.getpid())
    try:
        with staying_alive(number):
            data = watch(o, root, programs, number)
            ended = data["ended"]
            runs.save(number, data, ended=[e["code"] for e in ended])
    except BaseException:
        if runs.state(number)["status"] != "done":
            runs.delete(number) if not o.number else runs.set_state(number, status="failed")
        raise
    return number, Run(number, data)


@contextlib.contextmanager
def staying_alive(number):
    """Shows other codemaps that this run is still going, also while a build takes minutes."""
    over = threading.Event()

    def beat():
        while not over.is_set():
            try:
                runs.still_here(number)
            except OSError:
                return
            over.wait(2)

    t = threading.Thread(target=beat, daemon=True)
    t.start()
    try:
        yield
    finally:
        over.set()
        t.join(5)


def watch(o, root, programs, number):
    def stop(*_):
        raise Stopped

    for name in ("SIGHUP", "SIGTERM", "SIGINT"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)
    loose = {"ignore_cleanup_errors": True} if sys.version_info >= (3, 10) else {}
    with tempfile.TemporaryDirectory(prefix="codemap-", **loose) as folder:
        feed = LiveFeed(folder, root)
        feed.listen()
        got = Collector(feed)
        launcher = Launcher(o, root, folder, feed)
        with contextlib.redirect_stdout(sys.stderr):  # what the build says
            plans = launcher.plan(programs)
        feed.runs = launcher.runs
        begin, stopped, over = time.time(), False, threading.Event()
        try:
            launcher.start(plans, lambda n, line: None if over.is_set() else got.heard(n, line))
            stopped = follow(o, feed, got, launcher.runs, number, begin)
        except Stopped:
            stopped = True
        finally:
            took = time.time() - begin
            if not stopped:
                time.sleep(0.1)  # the last lines it printed are still on their way
            over.set()
            ended = launcher.stop()
        feed.finish()
        for i, r in enumerate(launcher.runs):
            feed.crashed(r["name"], ended[i], i)
        got.take()
        return got.data(
            version=1, root=root, command=" ".join(hide_words(o.rest)), when=begin, took=took, stopped=stopped,
            ended=[dict(name=r["name"], code=ended[i]) for i, r in enumerate(launcher.runs)],
            gaps=gaps(feed, got, launcher.runs),
        )  # fmt: skip


def follow(o, feed, got, programs, number, begin):
    """True if it was stopped rather than ending by itself."""
    told, quiet, before = False, time.time(), None
    until = begin + o.seconds if o.seconds else None
    while any(r["proc"].poll() is None for r in programs):
        if feed.poll():
            quiet = time.time()
        got.take()
        now = time.time()
        ports = sorted({n for p in feed.procs.values() for n in p["ports"]})
        ready = now - quiet > SETTLE and (ports or now - begin > 5)
        if (ports, bool(ready)) != before:
            before = (ports, bool(ready))
            runs.set_state(number, ports=ports, ready=bool(ready))
        if ports and not told and not until:
            told = True
            note("Listening on port %s. It runs until you stop it: %s record --stop %d   (next time: --for 20, or --start)" % (", ".join(map(str, ports)), me(), number))  # fmt: skip
        if until and now >= until or runs.told_to_stop(number):
            return True
        time.sleep(0.05)
    return False


# ── what this run can't tell ──
IN_C = {"C", "C++"}


def gaps(feed, got, programs):
    """[{text, about: the questions it matters for, short: a few words, if it's true of every run}]"""
    out = []
    langs = {p["lang"] for p in feed.procs.values()}
    every = ["errors", "slow", "stored", "function", "request", "memory", "compare"]
    if not feed.seen:
        out.append(("No function of this project was recorded. The program may not use code from this folder, or is in a language or version I can't follow. " + " ".join(tips(feed, programs)), every))  # fmt: skip
    if feed.skipped:
        out.append(("These ran normally but couldn't be followed: " + ", ".join(sorted(map(clean, feed.skipped))[:6]), every))  # fmt: skip
    out += [(n, every) for n in feed.notes]
    silent = [r["name"] for i, r in enumerate(programs) if i not in {got.run_of(p) for p in feed.procs.values()}]
    if silent and feed.seen:
        out.append(("Nothing was recorded from %s." % ", ".join(silent), every))
    if got.dropped:
        out.append(("%s calls from the middle of the run weren't kept (this run was too long), only counted." % format(got.dropped, ","), ["errors", "slow", "stored", "function", "request", "compare"]))  # fmt: skip
    going = sum(1 for c in got.first + list(got.last) if c.end is None and c.info[0] != "@")
    if going:
        out.append(("%s hadn't finished when the run ended: no result or time." % plural(going, "call"), ["errors", "slow", "function", "request"]))  # fmt: skip
    out.append(("Only functions of this project are followed, not libraries or built-ins. Lambdas and one-line loops count as part of the function they're in.", ["function", "request", "errors"], "library functions"))  # fmt: skip
    out.append(("Values are shortened, so two that look the same can differ in what was cut. Secrets are shown as •••. Values inside a function, between its start and its end, aren't recorded.", ["function", "request"], "what was cut from long values, and values inside a function"))  # fmt: skip
    if any(i[0] == "@" and i[1] != "store" for i in feed.seen):
        out.append(
            (
                "Requests to other programs are seen when they're sent. Whether an answer came, or the caller gave up waiting, isn't recorded.",
                ["errors", "request", "slow"],
            )
        )
    if any(how == "gives back" and not gave for how, gave in got.ends.values()):
        out.append(
            (
                "Where it only says 'returned', what a function gave back isn't recorded.",
                ["function", "request", "compare"],
            )
        )
    if "Python" in langs:
        out.append(("Python doesn't tell me why a function failed: look at what was printed, or at what the function was given.", ["errors", "function"], "why a Python function failed (see what was printed)"))  # fmt: skip
    if langs - {"Python", "Node"} and feed.seen:
        out.append(("What gets stored is only seen in Python and Node programs, on web pages, and through OpenTelemetry.", ["stored"], "what non-Python, non-Node programs store"))  # fmt: skip
    if langs & {"Python", "Node"}:
        out.append(("What gets stored is seen for common databases, Redis, MongoDB and files, not for every library.", ["stored"], "storage through less common libraries"))  # fmt: skip
    if feed.problems:
        out.append(
            ("The first time a step hits a memory problem, writing the report about it takes extra time.", ["slow"])
        )
    if feed.checked == "memory" and sys.platform == "darwin":
        out.append(("Memory that's never freed isn't searched for on a Mac. 'Still held at the end' shows where to look.", ["memory"]))  # fmt: skip
    elif not feed.checked:
        out.append(("Memory is only checked in C and C++ programs that I build%s." % (", and wasn't with --no-checks" if IN_C & langs else ""), ["memory"]))  # fmt: skip
    return [dict(text=g[0], about=g[1], short=g[2] if len(g) > 2 else "") for g in out]


# ── in the background ──
def start(o):
    """Starts recording in the background, waits until the program is up, and returns the run's number."""
    root = os.path.realpath(o.root or os.getcwd())
    if not split_programs(o.rest):
        sys.exit("Say what to run: %s record --start <command>" % me())
    number = runs.new_run(root=root, command=" ".join(hide_words(o.rest)))
    log = os.path.join(runs.folder(number), "log.txt")
    how = {"start_new_session": True} if os.name != "nt" else {"creationflags": 0x208}  # detached, with its own group
    flags = ["--run", str(number), "--for", str(o.seconds or FORGOTTEN), "-C", root]
    flags += [f for f, on in (("--races", o.races), ("--no-checks", o.no_checks), ("--fresh", o.fresh)) if on]
    with os.fdopen(os.open(log, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as fh:
        proc = subprocess.Popen(
            relaunch(sys.executable) + ["record"] + flags + ["--"] + o.rest,
            stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, **how,
        )  # fmt: skip
    while True:
        s = runs.state(number)
        if s["status"] == "done" or s.get("ready"):
            return number, s
        if proc.poll() is not None:
            s = runs.state(number)
            if s["status"] == "done":
                return number, s
            with open(log, encoding="utf-8", errors="replace") as fh:
                said = [l for l in fh.read().splitlines() if l.strip()][-15:]
            runs.delete(number)
            sys.exit("It couldn't be started.\n" + "\n".join("  " + safe(l, 300) for l in said))
        time.sleep(0.1)


def stop(number, root):
    """Ends a run in the background and waits until it's saved."""
    going = [n for n in runs.numbers() if runs.state(n)["status"] == "running"]
    if number is None:
        here = [n for n in going if runs.state(n).get("root") == root] or going
        if len(here) != 1:
            sys.exit("Nothing is being recorded." if not here else "Which one? %s record --stop <run>. Going: %s" % (me(), ", ".join(map(str, here))))  # fmt: skip
        number = here[0]
    if number not in going:
        if number in runs.numbers() and runs.state(number)["status"] == "done":
            return number  # it ended by itself
        runs.choose(number, root)
    runs.ask_to_stop(number)
    late = time.time() + 60
    while runs.state(number)["status"] == "running":
        if time.time() > late:
            sys.exit("Run %d was told to stop but is still busy, perhaps with a build. Try again in a moment." % number)
        time.sleep(0.05)
    return number


def verdict(r):
    """The exit code: 1 if a program ended with an error or a memory problem was found."""
    return 1 if any(e["code"] for e in r.data["ended"]) or r.problems else 0
