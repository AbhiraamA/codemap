"""The two things everything else is about: a source file, and a chunk of code inside one."""

import bisect
import re
from collections import Counter

from .ui import clean


class Fn:
    """A chunk of code: a function, method, class, trigger handler, or a file's top level."""

    def __init__(self, name, file, line, kind="func", owner=None, a=0, b=0):
        self.name, self.file, self.line, self.kind, self.owner = name, file, line, kind, owner
        self.a, self.b, self.end = a, b, line
        self.raw = []  # calls as written, before we know what they point to
        self.out, self.inn = [], []  # (Fn, line, sure, how)
        self.parent, self.stub = None, False  # stub: exists for type checkers, never runs
        self.locals, self.vars = {}, {}
        self.members, self.bases, self.attrs = {}, [], {}  # classes only

    @property
    def title(self):
        if self.kind == "module":
            return "(top level)"
        if self.kind in ("trigger", "class"):
            return clean(self.name)
        own = self.owner.name + "." if self.owner else ""
        return clean(own + self.name) + "()"

    @property
    def where(self):
        return "%s:%d" % (clean(self.file.rel), self.line)


class File:
    def __init__(self, rel, lang, src):
        self.rel, self.lang, self.src = rel, lang, src
        self.base = rel.rsplit("/", 1)[-1]
        self.dir = rel.rsplit("/", 1)[0] if "/" in rel else ""
        self.loc = src.count("\n") + (1 if src and not src.endswith("\n") else 0)
        self.fns, self.top, self.bind, self.stars = [], {}, {}, []
        self.out, self.inn = {}, {}  # rel -> set of names used
        self.soft = set()  # links that aren't imports
        self.external = Counter()
        self.default = None
        self.module = Fn("(top level)", self, 1, "module", b=len(src))
        self.module.end = self.loc
        self.fns.append(self.module)
        self.ns = ""
        parts = rel.lower().split("/")
        self.test = any(
            p in ("test", "tests", "__tests__", "spec", "testdata", "__mocks__") for p in parts[:-1]
        ) or bool(
            re.search(
                r"(^test_|_test\.|\.test\.|\.spec\.|_spec\.|^conftest\.py$|tests?\.(java|kt|cs)$|_(suite|tests)\.erl$)",
                parts[-1],
            )
        )
        self.starts = None

    def line_at(self, off):
        if self.starts is None:
            self.starts = [0] + [m.end() for m in re.finditer("\n", self.src)]
        return bisect.bisect_right(self.starts, off)
