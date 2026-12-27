"""Records a Python program from start to finish, inside this process."""

import os
import sys
import threading
import time
import types
from collections import Counter, OrderedDict, deque

from .. import ui
from ..recorders.python_recorder import brief, how_it_left, passed
from ..settings import SKIP_DIRS
from ..ui import clean, cut_left, dim, fpaint, ms, pad, say


class Lanes:
    """Time spent per file, in buckets that widen as the run gets longer (fixed memory)."""

    N = 480

    def __init__(self):
        self.w, self.rows, self.first = 0.0005, {}, {}

    def add(self, key, a, b):
        if b <= a:
            return
        while b >= self.w * self.N:
            for k, r in self.rows.items():
                self.rows[k] = [r[i] + r[i + 1] for i in range(0, self.N, 2)] + [0.0] * (self.N // 2)
            self.w *= 2
        row = self.rows.get(key)
        if row is None:
            row = self.rows[key] = [0.0] * self.N
            self.first[key] = a
        i, j = int(a / self.w), int(b / self.w)
        if i == j:
            row[i] += b - a
            return
        row[i] += (i + 1) * self.w - a
        for k in range(i + 1, j):
            row[k] += self.w
        row[j] += b - j * self.w

    def draw(self, total, name):
        if not self.rows or total <= 0:
            return
        rows = sorted(self.rows, key=lambda k: self.first[k])[:16]
        nw = min(34, max(len(name(k)) for k in rows))
        cols = max(20, min(ui.WIDTH - nw - 14, 100))
        for k in rows:
            row, line = self.rows[k], ""
            for c in range(cols):
                a, b = c * total / cols, (c + 1) * total / cols
                got = 0.0
                for i in range(int(a / self.w), min(self.N - 1, int(b / self.w)) + 1):
                    over = min(b, (i + 1) * self.w) - max(a, i * self.w)
                    got += row[i] * max(0, over) / self.w
                share = min(1.0, got / (b - a))
                line += "·" if share <= 0 else "▁▂▃▄▅▆▇█"[min(7, int(share * 8))]
            say(
                "  "
                + fpaint(k, pad(cut_left(name(k), nw), nw))
                + " "
                + "".join(dim(c) if c == "·" else fpaint(k, c) for c in line)
                + dim(" " + ms(sum(row)))
            )
        mark = pad("0", cols - len(ms(total))) + ms(total)
        say("  " + " " * nw + " " + dim(mark))
        if len(self.rows) > 16:
            say(dim("  + %d more files" % (len(self.rows) - 16)))


class Node:
    __slots__ = ("code", "count", "total", "own", "kids", "loops")

    def __init__(self, code):
        self.code, self.count, self.total, self.own, self.kids, self.loops = code, 0, 0.0, 0.0, OrderedDict(), 0


class PyTracer:
    """Records every call between functions in the project. Libraries are skipped."""

    MAX_DEPTH = 80
    HIDDEN = {"<listcomp>", "<dictcomp>", "<setcomp>", "<genexpr>"}

    KEEP = 20000  # steps kept for a replay: the latest ones

    def __init__(self, root, live=False, depth=6, keep=False):
        self.root = os.path.realpath(root) + os.sep
        self.recording, self.steps, self.spawned = keep, deque(maxlen=self.KEEP), []
        self.main_file = None
        self.live, self.depth = live, depth
        self.codes, self.paths, self.threads, self.entry = {}, {}, [], {}
        self.lanes, self.handoffs = Lanes(), Counter()
        self.local, self.guard = threading.local(), threading.Lock()
        self.t0 = time.perf_counter()

    def info(self, code):
        """(rel path, line, name) for project code, None for everything else."""
        name = code.co_filename
        if name not in self.paths:
            rel = None
            if name[:1] != "<":
                full = os.path.realpath(name)
                if full.startswith(self.root):
                    rel = full[len(self.root) :].replace(os.sep, "/")
                    if any(d in SKIP_DIRS for d in rel.split("/")[:-1]):
                        rel = None
            self.paths[name] = rel
        rel = self.paths[name]
        if rel is None or code.co_name in self.HIDDEN:
            return None
        if not code.co_flags & 1 and code.co_name != "<module>":  # the body of a class statement
            return None
        qual = getattr(code, "co_qualname", code.co_name).replace("<locals>.", "")
        return rel, code.co_firstlineno, "loads " + rel if code.co_name == "<module>" else qual + "()"

    def state(self):
        s = self.local.__dict__.get("s")
        if s is None:
            s = self.local.s = types.SimpleNamespace(
                root=Node(None),
                stack=[],
                last=time.perf_counter() - self.t0,
                name=threading.current_thread().name,
                said=None,
                repeat=0,
            )
            with self.guard:
                self.threads.append(s)
        return s

    def hook(self, frame, event, arg):
        if event != "call" and event != "return":
            if self.recording and event == "c_call" and arg.__name__ in ("start_new_thread", "start_joinable_thread"):
                stack, who = self.state().stack, frame.f_locals.get("self")
                if stack and isinstance(who, threading.Thread):
                    self.spawned.append((stack[-1][2], who.name))
            return
        code = frame.f_code
        try:
            info = self.codes[code]
        except KeyError:
            info = self.codes[code] = self.info(code)
        if info is None:
            return
        s = self.state()
        now = time.perf_counter() - self.t0
        stack = s.stack
        if stack:
            top = stack[-1]
            top[0].own += now - s.last
            with self.guard:
                self.lanes.add(top[2][0], s.last, now)
        s.last = now
        if event == "call":
            parent = stack[-1][0] if stack else s.root
            looped = parent.code is code or len(stack) >= self.MAX_DEPTH
            if parent.code is code:
                node = parent
                node.loops += 1
            elif looped:
                node = parent
            else:
                node = parent.kids.get(code)
                if node is None:
                    node = parent.kids[code] = Node(code)
            # Generators and coroutines pause and resume; only their first entry is a new call.
            fresh = not code.co_flags & 0x2A0 or self.entry.setdefault(code, frame.f_lasti) == frame.f_lasti
            if fresh:
                node.count += 1
            call = None
            if self.recording:
                call = Call(info, stack[-1][4] if stack else None, s.name)
                self.record(
                    Step(
                        "calls" if fresh else "resumes",
                        now,
                        s.name,
                        call,
                        passed(frame) if fresh and code.co_name != "<module>" else "",
                    )
                )
            if stack and stack[-1][2][0] != info[0]:
                self.handoffs[(stack[-1][2][0], info[0])] += 1
            stack.append((node, None if looped else now, info, code, call))
            if self.live:
                self.tell(s, info, len(stack), now)
        elif stack:
            while len(stack) > 1 and stack[-1][3] is not code:
                stack.pop()
            if stack[-1][3] is code:
                node, began, _, _, call = stack.pop()
                if self.recording and call:
                    kind = how_it_left(frame, arg)
                    self.record(Step(kind, now, s.name, call, brief(arg) if kind in ("gives back", "yields") else ""))
                if began is not None:
                    node.total += now - began

    def record(self, step):
        self.steps.append(step)

    def tell(self, s, info, level, now):
        if level > self.depth:
            return
        key = (info, level)
        if key == s.said:
            s.repeat += 1
            if s.repeat > 2:
                return
        else:
            if s.repeat > 2:
                sys.stderr.write(dim("%10s %s  … %d times\n" % ("", "│ " * (level - 1), s.repeat + 1)))
            s.said, s.repeat = key, 0
        who = "" if s.name == "MainThread" else dim(" [%s]" % clean(s.name))
        sys.stderr.write(
            dim("%10s " % ms(now))
            + dim("│ " * (level - 1))
            + "▶ "
            + fpaint(info[0], clean(info[2]))
            + dim("  %s:%d" % (clean(info[0]), info[1]))
            + who
            + "\n"
        )

    def start(self):
        self.t0 = time.perf_counter()
        threading.setprofile(self.hook)
        sys.setprofile(self.hook)

    def stop(self):
        sys.setprofile(None)
        threading.setprofile(None)
        self.live = self.recording = False
        self.total = time.perf_counter() - self.t0


def merge_node(a, b):
    a.count += b.count
    a.total += b.total
    a.own += b.own
    a.loops += b.loops
    for c, n in b.kids.items():
        if c in a.kids:
            merge_node(a.kids[c], n)
        else:
            a.kids[c] = n


class Step:
    """One thing that happened: a call, or a value coming back."""

    __slots__ = ("kind", "time", "thread", "call", "data")

    def __init__(self, kind, when, thread, call, data=""):
        self.kind, self.time, self.thread, self.call, self.data = kind, when, thread, call, data


class Call:
    """One running call, linked to the one that made it."""

    __slots__ = ("info", "parent", "thread", "start", "end", "kids", "given")

    def __init__(self, info, parent, thread):
        self.info, self.parent, self.thread = info, parent, thread
        self.start = self.end = None
        self.kids, self.given = [], ""
