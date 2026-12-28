"""Takes in what web pages report. Anything in a page can send things here, so nothing it says is trusted."""

import json
import os
import re
import secrets
import threading
import time

from ..ui import clean

MOST = 4_000_000  # bytes in one batch
PAGES, FUNCTIONS, WAITING = 500, 20_000, 200_000  # how many of each we're willing to remember
EVENTS = ("in the page", "plain page")
OPS = ("saves", "changes", "deletes", "reads")
ENDS = ("gives back", "fails", "yields", "waits")
ANY = {"localhost", "127.0.0.1", "[::1]"}


class Wrong(ValueError):
    """Something no page of ours would send."""


def number(v, top=10**9, low=-1):
    if type(v) is not int or not low <= v <= top:
        raise Wrong
    return v


def text(v, most):
    if not isinstance(v, str):
        raise Wrong
    return clean(v[:most])


class Pages:
    """The web pages being watched. `take` runs for each batch that arrives, `ready` hands over what was in them."""

    def __init__(self, root):
        self.root, self.token = os.path.realpath(root), secrets.token_urlsafe(24)
        self.lock, self.new, self.pages, self.files, self.refused = threading.Lock(), [], {}, {}, 0

    def path(self):
        return "/page/" + self.token

    def take(self, path, host, size, read, agent=""):
        """The answer's status code. `read` gets the body, and is only called when everything else is right."""
        name = (host or "").rsplit(":", 1)[0] if not (host or "").endswith("]") else host
        good = name in ANY and secrets.compare_digest(path.encode("utf-8", "replace"), self.path().encode())
        if not good or not size.isdigit() or int(size) > MOST:
            self.refused += 1
            return 413 if good and size.isdigit() else 403
        try:
            page, events, *batch = json.loads(read(int(size)).decode("utf-8"))
            if (
                not re.match(r"[a-z0-9]{1,16}\Z", page)
                or not isinstance(events, list)
                or [type(n) for n in batch] not in ([], [int])
            ):
                raise Wrong
        except (ValueError, TypeError, RecursionError):
            self.refused += 1
            return 400
        with self.lock:
            if page not in self.pages and len(self.pages) >= PAGES or len(self.new) > WAITING:
                return 429
            seen = self.pages.setdefault(page, dict(fns=set(), name="page", browser=browser(agent), batches=set()))
            if batch:  # a page that's being left sends its last ones twice, as either can get lost
                if batch[0] in seen["batches"]:
                    return 204
                if len(seen["batches"]) < WAITING:
                    seen["batches"].add(batch[0])
            for m in events[:50_000]:
                try:
                    self.new.append((page, seen["name"], seen["browser"], self.check(seen, m)))
                except (Wrong, TypeError, IndexError, KeyError, ValueError, OverflowError):
                    self.refused += 1
        return 204

    def check(self, seen, m):
        """The same message, with everything in it checked. Only the kinds a page has a use for get through."""
        kind = m[0]
        if kind == "hello":
            seen["name"] = "page " + (text(m[1], 40) or "/")
            return ["hello"]
        if kind == "bye":
            return ["bye"]
        if kind == "fn":
            _, n, rel, line, name = m
            if len(seen["fns"]) >= FUNCTIONS or not self.known(rel, line):
                raise Wrong
            seen["fns"].add(number(n, low=0))
            return ["fn", n, rel, line, text(name, 120)]
        now = time.time()
        when = lambda t: min(max(float(t), now - 3600), now)
        fn = lambda n: n if number(n) in seen["fns"] or n == -1 else self.wrong()
        call = lambda n: None if n is None else number(n, 10**12, 1)
        if kind == "count":
            if m[2] == -1:
                raise Wrong
            return ["count", fn(m[1]), fn(m[2]), number(m[3], 10**9, 1)]
        if kind == "step":
            _, what, c, f, up, upf, at, given = m
            if what != "calls" and what not in ENDS or f == -1 or c is None:
                raise Wrong
            return ["step", what, call(c), fn(f), call(up), fn(upf), when(at), "MainThread", text(given, 400)]
        if f_missing(m):
            raise Wrong
        if kind == "out":
            _, c, f, host, port, label, at = m
            return ["out", call(c), fn(f), text(host, 80), number(port, 65535, 0), text(label, 80), when(at)]
        if kind == "keep":
            _, c, f, op, place, name, what, at, n = m
            if op not in OPS or not re.match(r"(localStorage|sessionStorage|IndexedDB .*)\Z", place):
                raise Wrong
            return [
                "keep", call(c), fn(f), op, text(place, 60), text(name, 80), text(what, 200), when(at), number(n, low=1),
            ]  # fmt: skip
        raise Wrong

    def wrong(self):
        raise Wrong

    def known(self, rel, line):
        """Is this really a file of this project, or one of the names we use for the page itself?"""
        if rel in EVENTS:
            return line == 0
        number(line, 10**7, 1)
        if rel not in self.files:
            if len(self.files) > FUNCTIONS or not isinstance(rel, str) or "\0" in rel or clean(rel) != rel:
                return False
            full = os.path.realpath(os.path.join(self.root, rel))
            self.files[rel] = full.startswith(self.root.rstrip(os.sep) + os.sep) and os.path.isfile(full)
        return self.files[rel]

    def ready(self):
        with self.lock:
            out, self.new = self.new, []
        return out


def f_missing(m):
    return len(m) < 3 or m[2] == -1


def browser(agent):
    """Which browser is this, going by what it calls itself?"""
    for word, name in (("Edg/", "Edge"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"), ("Safari/", "Safari")):
        if word in agent:
            return name
    return "Browser"
