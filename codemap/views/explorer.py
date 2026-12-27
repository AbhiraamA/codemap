"""The searchable list of files and functions, with source alongside."""

import os
import sys

from ..model import Fn
from ..ui import clean, fcolor
from .map_browser import MapBrowser
from .scenes import merged
from .screen import in_terminal, read_key, start_curses


class Explorer:
    def __init__(self, p, o):
        self.p, self.o = p, o
        self.history = []
        self.open(("home", None))

    # each row is (text, color, target, preview file, preview line); target None = heading
    def rows_for(self, page):
        kind, it = page
        p, rows = self.p, []
        hdr = lambda s: rows.append((s, 0, None, None, 0))

        def link(fn, text=None, extra=""):
            rows.append(((text or fn.title) + extra, fcolor(fn.file.rel), ("fn", fn), fn.file, fn.line))

        if kind == "home":
            trig = [t for t in p.triggers if self.o.tests or not p.files[t[2]].test]
            if trig:
                hdr("WHAT SETS IT OFF")
                for g, label, rel, line, fn in trig:
                    rows.append(("%s  %s" % (label, clean(rel)), fcolor(rel), ("fn", fn), p.files[rel], line))
            hdr("FILES  (← used by  → uses)")
            last = None
            for f in sorted(p.files.values(), key=lambda f: (f.test, f.dir, f.base)):
                if f.dir != last and f.dir:
                    rows.append((clean(f.dir) + "/", -1, None, None, 0))
                last = f.dir
                rows.append(
                    (
                        "%s%s  ←%d →%d" % ("  " if f.dir else "", clean(f.base), len(f.inn), len(f.out)),
                        fcolor(f.rel),
                        ("file", f),
                        f,
                        1,
                    )
                )
        elif kind == "file":
            for title, group in (("USED BY", it.inn), ("USES", it.out)):
                hdr("%s  %d" % (title, len(group)))
                for r in sorted(group):
                    g = p.files[r]
                    names = ", ".join(sorted(clean(n) for n in group[r] if n != "*")[:3])
                    rows.append((clean(r) + ("   " + names if names else ""), fcolor(r), ("file", g), g, 1))
            hdr("INSIDE")
            for fn in sorted(it.fns, key=lambda f: f.line):
                link(
                    fn,
                    ("  " if fn.owner or fn.parent else "") + fn.title,
                    "  ←%d →%d" % (len(merged(fn.inn)), len(merged(fn.out))),
                )
        else:
            rows.append(("in " + clean(it.file.rel), fcolor(it.file.rel), ("file", it.file), it.file, it.line))
            for title, group in (("CALLED BY", it.inn), ("CALLS", it.out)):
                m = merged(group)
                hdr("%s  %d" % (title, len(m)))
                for fn, line, sure, how, n in m:
                    arrow = {
                        "passes": "hands over ",
                        "sets up": "sets up ",
                        "requests": "web request to ",
                        "runs": "starts ",
                        "spawns": "starts a process: ",
                        "messages": "sends a message to ",
                    }.get(how, "")
                    link(
                        fn,
                        arrow + fn.title,
                        "  %s%s%s" % (fn.where, " ×%d" % n if n > 1 else "", "" if sure else "  ? guess"),
                    )
            if it.members:
                hdr("METHODS")
                for fn in it.members.values():
                    link(fn)
        return rows

    def open(self, page):
        self.history.append([page, 0, ""])

    def title(self):
        kind, it = self.history[-1][0]
        if kind == "home":
            return clean(os.path.basename(self.p.root))
        return clean(it.rel) if kind == "file" else "%s   %s" % (it.title, it.where)

    def visible(self):
        page, cur, filt = self.history[-1]
        if not filt:
            return self.rows_for(page)
        low, p = filt.lower(), self.p  # search covers the whole project
        files = [f for f in p.files.values() if low in f.rel.lower()]
        fns = [fn for fn in p.fns if fn.kind != "module" and low in fn.title.lower()]
        fns.sort(key=lambda fn: (fn.file.test, not fn.name.lower().startswith(low), -len(fn.inn), fn.title))
        rows = [("FILES  %d" % len(files), 0, None, None, 0)] if files else []
        rows += [(clean(f.rel), fcolor(f.rel), ("file", f), f, 1) for f in files[:100]]
        rows += [("FUNCTIONS  %d" % len(fns), 0, None, None, 0)] if fns else []
        rows += [
            ("%s  %s" % (fn.title, fn.where), fcolor(fn.file.rel), ("fn", fn), fn.file, fn.line) for fn in fns[:400]
        ]
        return rows

    def main(self, scr, nested=False):
        import curses

        color = start_curses(curses)

        def put(y, x, s, w, attr=0):
            h, full = scr.getmaxyx()
            w = min(w, full - x - 1)
            if 0 <= y < h and w > 0:
                try:
                    scr.addstr(y, x, s if len(s) <= w else s[: w - 1] + "…", attr)
                except curses.error:
                    pass

        typing, rows, dirty = False, self.visible(), True
        while True:
            state = self.history[-1]
            if dirty:
                rows, dirty = self.visible(), False
            picks = [i for i, r in enumerate(rows) if r[2]]
            if picks and state[1] not in picks:
                state[1] = min(picks, key=lambda i: abs(i - state[1]))
            h, w = scr.getmaxyx()
            split = w if w < 90 else w // 2
            body = max(1, h - 4)
            top = max(0, min(state[1] - body // 2, len(rows) - body))
            scr.erase()
            put(0, 1, "◆ " + self.title(), w - 2, curses.A_BOLD)
            trail = " › ".join(
                "home" if s[0][0] == "home" else clean(getattr(s[0][1], "base", None) or s[0][1].title)
                for s in self.history[-5:]
            )
            put(1, 1, trail, w - 2, curses.A_DIM)
            for i, r in enumerate(rows[top : top + body]):
                here = top + i == state[1]
                attr = color(r[1]) | (curses.A_REVERSE if here else 0)
                put(2 + i, 1, ("▸ " if here else "  " if r[2] else "") + r[0], split - 2, attr)
            if not picks:
                put(3, 3, "Nothing matches." if state[2] else "Nothing here.", split - 4, curses.A_DIM)
            if split < w and picks:
                r = rows[state[1]]
                put(2, split, "│ " + clean(r[3].rel), w - split, color(fcolor(r[3].rel)) | curses.A_BOLD)
                src = r[3].src.split("\n")
                first = max(0, r[4] - 3)
                for i in range(body - 1):
                    n = first + i
                    line = clean(src[n].replace("\t", "    ")) if n < len(src) else None
                    put(
                        3 + i,
                        split,
                        "│ " + ("%4d  %s" % (n + 1, line) if line is not None else ""),
                        w - split,
                        curses.A_BOLD if n + 1 == r[4] and r[4] > 1 else curses.A_DIM if line is None else 0,
                    )
            foot = (
                "search: " + state[2] + "▏   enter: done typing   esc: clear"
                if typing
                else "↑↓ move   enter open   ← back   / search   m map   h home   q quit"
                + ("    search: " + state[2] if state[2] else "")
            )
            put(h - 1, 1, foot, w - 2, curses.A_DIM)
            scr.refresh()
            k = read_key(scr, curses)
            if k is None:
                continue
            if k == curses.KEY_RESIZE:
                continue
            step = {curses.KEY_DOWN: 1, curses.KEY_UP: -1, curses.KEY_NPAGE: body // 2, curses.KEY_PPAGE: -(body // 2)}
            if not typing:
                step.update({"j": 1, "k": -1})
            if k in step and picks:
                at = picks.index(state[1]) + step[k]
                state[1] = picks[max(0, min(len(picks) - 1, at))]
            elif typing:
                if k in ("\n", "\r", curses.KEY_ENTER):
                    typing = False
                elif k == "\x1b":
                    typing, state[2], dirty = False, "", True
                elif k in ("\x7f", "\b", curses.KEY_BACKSPACE):
                    state[2], dirty = state[2][:-1], True
                elif isinstance(k, str) and k.isprintable():
                    state[2], state[1], dirty = state[2] + k, 0, True
            elif k in ("\n", "\r", curses.KEY_ENTER, curses.KEY_RIGHT, "l") and picks:
                self.open(rows[state[1]][2])
                dirty = True
            elif k in (curses.KEY_LEFT, "\x7f", "\b", curses.KEY_BACKSPACE, "b", "\x1b"):
                if state[2]:
                    state[2] = ""
                elif len(self.history) > (2 if nested else 1):
                    self.history.pop()
                elif nested:
                    return "back"
                dirty = True
            elif k == "/":
                typing = True
            elif k == "h":
                del self.history[1:]
                dirty = True
            elif k == "m" and picks and not nested:
                it = rows[state[1]][2][1]
                b = MapBrowser(self.p, self.o, it.file if isinstance(it, Fn) and it.kind == "class" else it)
                if not b.history:
                    b.open(None)
                if b.history and b.main(scr) == "quit":
                    return "quit"
            elif k == "q":
                return "quit"


def view_explore(p, o):
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("'explore' is interactive, so it needs a real terminal window.")
    in_terminal(Explorer(p, o).main)
