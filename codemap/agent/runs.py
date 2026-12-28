"""Where saved runs are kept: a private folder in the user's cache, never in the project."""

import gzip
import json
import os
import shutil
import sys
import time

from ..compiled.copy import cache_home

KEEP = 10
GONE = 20  # seconds without a sign of life before a run that's going counts as lost


def home():
    return os.path.join(os.path.dirname(cache_home()), "runs")


def folder(number):
    return os.path.join(home(), "%d" % number)


def numbers():
    try:
        return sorted(int(n) for n in os.listdir(home()) if n.isdigit())
    except OSError:
        return []


def write(path, data):
    """All or nothing, and only for this user to read."""
    part = "%s.%d.part" % (path, os.getpid())
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as fh:
        fh.write(data)
    os.replace(part, path)


def new_run(**about):
    """Takes the next number. Numbers are never used twice, so an old one can't come to mean another run."""
    os.makedirs(home(), exist_ok=True)
    os.chmod(home(), 0o700)
    counter = os.path.join(home(), "last")
    try:
        with open(counter) as fh:
            last = int(fh.read())
    except (OSError, ValueError):
        last = 0
    number = max([last] + numbers()) + 1
    while True:
        try:
            os.mkdir(folder(number), 0o700)
            break
        except FileExistsError:
            number += 1
    write(counter, b"%d" % number)
    set_state(number, status="running", when=time.time(), **about)
    return number


def state(number):
    try:
        with open(os.path.join(folder(number), "state.json"), encoding="utf-8") as fh:
            s = json.load(fh)
        if s["status"] == "running" and time.time() - alive_at(number) > GONE:
            s["status"] = "lost"
        return s
    except (OSError, ValueError, KeyError):
        return {"status": "lost"}


def set_state(number, **what):
    old = state(number)
    old.update(what)
    write(os.path.join(folder(number), "state.json"), json.dumps(old).encode())


def alive_at(number):
    for name in ("alive", "state.json"):
        try:
            return os.path.getmtime(os.path.join(folder(number), name))
        except OSError:
            pass
    return 0


def still_here(number):
    with open(os.path.join(folder(number), "alive"), "w"):
        pass
    os.utime(os.path.join(folder(number), "alive"))


def ask_to_stop(number):
    write(os.path.join(folder(number), "stop"), b"")


def told_to_stop(number):
    return os.path.exists(os.path.join(folder(number), "stop"))


def save(number, data, **about):
    write(os.path.join(folder(number), "run.json.gz"), gzip.compress(json.dumps(data).encode(), 5))
    set_state(number, status="done", **about)
    done = [n for n in numbers() if state(n)["status"] != "running"]
    for n in done[:-KEEP]:
        delete(n)


def load(number):
    with gzip.open(os.path.join(folder(number), "run.json.gz"), "rb") as fh:
        return json.loads(fh.read().decode())


def delete(number):
    shutil.rmtree(folder(number), ignore_errors=True)


def choose(number, root):
    """The run that was asked for, or the newest one of this folder. Leaves with an explanation if there isn't one."""
    known = numbers()
    if number is None:
        here = [
            n
            for n in known
            for at in [state(n).get("root")]
            if at and (root == at or root.startswith(at + os.sep) or at.startswith(root + os.sep))
        ]
        if not here:
            sys.exit(
                "There's no saved run of this folder. Record one first: %s record <command>%s"
                % (me(), "\nRuns of other folders: %s show runs" % me() if known else "")
            )
        number = next((n for n in reversed(here) if state(n)["status"] == "done"), here[-1])
    if number not in known:
        sys.exit(
            "There's no run %d. %s"
            % (number, "The last %d are kept: %s show runs" % (KEEP, me()) if known else "Nothing is saved.")
        )
    status = state(number)["status"]
    if status == "running":
        sys.exit("Run %d is still going. Stop it to see what it did: %s record --stop %d" % (number, me(), number))
    if status == "lost":
        sys.exit("Run %d was cut off before it could be saved. Record it again." % number)
    return number


def me():
    """How to start codemap the way it was started now, for the commands we suggest."""
    name, python = os.path.basename(sys.argv[0]), "python" if os.name == "nt" else "python3"
    if name.endswith(".pyz"):
        path = os.path.abspath(sys.argv[0])
        return "%s %s" % (python, path if " " not in path else '"%s"' % path)
    return python + " -m codemap" if name in ("__main__.py", "-c") else "codemap"
