"""`codemap watch`: starts programs, shows them on the live map, and says what happened once they're done."""

import os
import signal
import sys
import tempfile
import time

from .. import ui
from ..ui import clean, dim, head, say, show_rows, warn
from ..views.screen import in_terminal
from .feed import LiveFeed
from .launch import Launcher, split_programs
from .memory import Memory
from .replay import LiveReplay
from .storage import Storage
from .timing import Timing
from .watcher import Watcher


def view_watch(o):
    root = os.path.realpath(o.root or os.getcwd())
    for name in ("SIGHUP", "SIGTERM"):  # window closed or told to stop: still clean up
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: sys.exit(1))
    loose = {"ignore_cleanup_errors": True} if sys.version_info >= (3, 10) else {}
    with tempfile.TemporaryDirectory(prefix="codemap-", **loose) as folder:
        feed = LiveFeed(folder, root)
        feed.listen()
        launcher = Launcher(o, root, folder, feed)
        plans = launcher.plan(split_programs(o.rest))
        feed.runs = launcher.runs
        watcher = Watcher(feed, launcher.runs, o.slow or 0)
        launcher.start(plans, lambda n, line: None if watcher.stopping else watcher.said.append((n, line)))
        try:
            if sys.stdin.isatty() and sys.stdout.isatty() and not o.print:
                in_terminal(watcher.main)
            else:
                follow_quietly(feed, watcher)
        finally:
            watcher.stopping = bool(watcher.running())
            ended = launcher.stop()
        feed.finish()
        report(o, root, feed, launcher.runs, ended, watcher.said)


def follow_quietly(feed, watcher):
    if not watcher.runs:
        sys.exit("Say what to run, for example: watch app.py")
    try:
        while watcher.running():
            feed.poll()
            feed.news = []  # only the live map needs these
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass


def report(o, root, feed, runs, ended, said):
    """What's left in the terminal after the live view closes."""
    for i, r in enumerate(runs):
        lines = [l for n, l in said if n == i]
        if lines:
            head(
                "What %s printed" % r["name"],
                ("Exit code %s" % ended[i] if ended[i] is not None else "Stopped by you")
                + (", last 12 lines" if len(lines) > 12 else ""),
            )
            for l in lines[-12:]:
                say("  " + l)
        feed.crashed(r["name"], ended[i], i)
    if feed.problems:
        head("Problems found", "In red on the map." if sys.stdout.isatty() and not o.print else "")
        show_rows(Memory(feed).problems(ui.WIDTH - 4))
    if any(c.end is not None for c in feed.roots):
        head(
            "What's slow",
            "You used --slow, so these times include the pauses. Run without it to measure."
            if o.slow
            else "Times include recording%s, so compare them with each other rather than with a normal run."
            % (" and memory checks" if feed.checked == "memory" else ""),
        )
        show_rows(Timing(feed).lines(ui.WIDTH - 4))
    if feed.kept:
        head("What's stored", "Follow the numbers: where the data came in, what it passed through, where it ended up.")
        show_rows(Storage(feed).lines(ui.WIDTH - 4))
    if feed.held():
        head("Memory", "")
        show_rows(
            Memory(feed).lines(ui.WIDTH - 4)[len(Memory(feed).problems(ui.WIDTH - 4)) + 1 if feed.problems else 4 :]
        )
    if feed.steps:
        LiveReplay(feed).print_log(30 if not o.all else 10**9)
    elif runs:
        say(warn("\n  Nothing was recorded for this folder: ") + clean(root))
        for tip in tips(feed, runs):
            say("  " + tip)
    for note in feed.notes:
        say(warn("  " + note))
    if feed.skipped:
        say(dim("  Ran normally, but couldn't be followed: " + ", ".join(sorted(map(clean, feed.skipped))[:6])))
    say()


def tips(feed, runs):
    ready = next((r["name"] for r in runs if r["ready_made"]), None)
    return (
        [
            "%s was already built. Say how to build it too, so it can be built with recording" % ready,
            "added, for example:   codemap watch make then %s" % ready,
        ]
        if ready
        else []
    )
