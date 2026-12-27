"""The map you walk around with the arrow keys."""

import os
import sys
from collections import Counter

from ..model import File, Fn
from ..paths import norm
from ..ui import clean, dim, fcolor, say
from .find import pick
from .scenes import print_scene, scene_for
from .screen import in_terminal, read_key, start_curses


class MapBrowser:
    """The drawn map, with a box selected. Its lines light up; everything else fades."""

    def __init__(self, p, o, it=None):
        self.p, self.o = p, o
        self.history = []
        self.open(it)

    def open(self, it):
        s = scene_for(self.p, it, self.o)
        if not s.nodes or not s.weight:
            return False
        focus = it if not isinstance(it, tuple) and it in s.nodes else next(iter(s.nodes))
        self.history.append([s, focus, None, 0])
        return True

    def move(self, d, at, dx, dy):
        """Nearest box that way. Up and down prefer boxes joined by a line."""
        mid = lambda n: (d.boxes[n][0] + d.boxes[n][2] / 2, d.boxes[n][1])
        x, y = mid(at)
        joined = {n for arc in d.links if at in arc for n in arc}
        best = None
        for n in d.boxes:
            nx, ny = mid(n)
            if n == at or (dy and (ny - y) * dy <= 0) or (dx and (ny != y or (nx - x) * dx <= 0)):
                continue
            score = (n not in joined if dy else 0, abs(ny - y), abs(nx - x))
            if best is None or score < best[0]:
                best = (score, n)
        return best[1] if best else at

    def main(self, scr):
        import curses

        color = start_curses(curses)
        said = ""
        while True:
            state = self.history[-1]
            s, at = state[0], state[1]
            h, w = scr.getmaxyx()
            if state[2] is None or state[3] != w:
                state[2], state[3] = s.draw(max(40, w - 3)), w
            d = state[2]

            def put(y, x, text, attr=0):
                if 0 <= y < h and 0 <= x < w - 1:
                    try:
                        scr.addstr(y, x, text[: w - 1 - x], attr)
                    except curses.error:
                        pass

            body = max(3, h - 6)
            bx, by, bw, bh = d.boxes[at]
            top = max(0, min(by + bh // 2 - body // 2, d.height - body))
            side = max(0, min(bx + bw // 2 - w // 2, d.width - w + 3)) or min(0, (d.width - w) // 2)
            scr.erase()
            put(0, 1, "◆ " + s.title, curses.A_BOLD)
            for (x, y), (ch, key, kind, lit) in d.paint(at).items():
                if ch != " " and top <= y < top + body:
                    c = color(203 if key == "loop" else fcolor(key))
                    attr = (
                        (c | curses.A_BOLD if kind != "note" else c)
                        if lit
                        else color(238 if curses.COLORS >= 256 else -1)
                    )
                    if kind == "title" and lit:
                        attr = curses.A_BOLD | (
                            curses.A_REVERSE if d.boxes[at][1] + 1 == y and bx < x < bx + bw - 1 else 0
                        )
                    put(y - top + 1, x - side + 1, ch, attr)
            name = lambda n: s.nodes[n][0] + (" ×%d" % count[n] if count[n] > 1 else "")
            verbs = ("Used by", "Uses") if s.unit == "file" else ("Called by", "Calls")
            for i, side_ in enumerate((0, 1)):
                count = Counter({e[side_]: n for e, n in s.weight.items() if e[1 - side_] == at})
                names = ", ".join(name(n) for n, _ in count.most_common(8))
                more = " +%d" % (len(count) - 8) if len(count) > 8 else ""
                put(h - 4 + i, 1, "%-10s" % verbs[i], curses.A_DIM)
                put(h - 4 + i, 12, (names or "nothing on this map") + more)
            back = "← " if top or side > 0 or top + body < d.height else ""
            put(h - 2, 1, said, curses.A_BOLD)
            put(
                h - 1,
                1,
                "arrows: follow the lines   enter: go inside   b: back   o: list and source   h: whole map   q: quit"
                + ("   (map continues off screen)" if back else ""),
                curses.A_DIM,
            )
            scr.refresh()
            said = ""
            k = read_key(scr, curses)
            if k is None:
                continue
            arrows = {
                curses.KEY_DOWN: (0, 1),
                curses.KEY_UP: (0, -1),
                curses.KEY_LEFT: (-1, 0),
                curses.KEY_RIGHT: (1, 0),
            }
            if k in arrows:
                state[1] = self.move(d, at, *arrows[k])
            elif k in ("\n", "\r", curses.KEY_ENTER):
                it = s.opens[at]
                same = isinstance(it, Fn) and s.title.startswith(it.title + "   " + it.where)
                if same or not self.open(it):
                    said = "Nothing more to open here. Press o to read the source."
            elif k in ("b", "\x7f", "\b", "\x1b", curses.KEY_BACKSPACE):
                if len(self.history) > 1:
                    self.history.pop()
            elif k == "h":
                del self.history[1:]
                if self.history[0][0].title != clean(os.path.basename(self.p.root)):
                    if self.open(None):
                        del self.history[0]
            elif k == "o":
                it = s.opens[at]
                if isinstance(it, tuple):
                    said = "That's a folder. Press enter to go inside."
                else:
                    from .explorer import Explorer  # they open each other

                    e = Explorer(self.p, self.o)
                    e.open(("file" if isinstance(it, File) else "fn", it))
                    if e.main(scr, nested=True) == "quit":
                        return "quit"
            elif k == "q":
                return "quit"


def view_graph(p, o):
    it = None
    if o.query:
        q = norm(o.query.rstrip("/"))
        inside = [f for f in p.files.values() if f.rel.startswith(q + "/")]
        it = (q, inside) if inside and q not in p.files else pick(p, o.query)
        if isinstance(it, Fn) and it.kind == "class":
            it = it.file
    if sys.stdin.isatty() and sys.stdout.isatty() and not o.print:
        b = MapBrowser(p, o, it)
        if b.history:
            return in_terminal(b.main)
    s = scene_for(p, it, o)
    if not print_scene(
        s,
        s.title,
        "Follow a line down from a box to what it uses. Each box has its own color.",
        not isinstance(it, File),
    ):
        say(dim("\n  Nothing in here calls or uses anything else, so there's no map to draw."))
    say()
