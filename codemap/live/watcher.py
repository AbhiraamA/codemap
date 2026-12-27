"""The live map on screen."""

import os
import time
from collections import Counter, deque

from ..ui import FILE_COLORS, cut, cut_left, fcolor, ms, pad, plural
from ..views.screen import read_key, report_screen, start_curses
from .memory import Memory
from .replay import LiveReplay
from .storage import Storage
from .timing import Timing

GREEN, YELLOW, RED, ORANGE = 114, 222, 203, 215
FLASH, FADE = 0.9, 4.0  # how long a line stays bright, then stays lit, in seconds


class Watcher:
    """The live map on screen: lines light up as calls happen and fade again."""

    SPEEDS = [(0, "full speed"), (0.1, "slow"), (0.4, "slower"), (1.0, "slowest")]

    def __init__(self, feed, runs, slow):
        self.feed, self.runs = feed, runs
        self.stopping = False
        self.said = deque(maxlen=400)  # (program, line it printed)
        self.lit, self.glow = {}, {}  # line on the map -> its latest use;  box -> when it was last used
        self.open_calls, self.last, self.focus = Counter(), None, None
        self.level, self.top, self.side, self.follow = "functions", 0, 0, True
        self.map = self.drawing = None
        self.drawn_for, self.drawn_at = None, 0.0
        self.speed = min(range(4), key=lambda i: abs(self.SPEEDS[i][0] - slow))
        self.set_speed()

    def set_speed(self):
        tmp = os.path.join(self.feed.dir, "speed.new")
        with open(tmp, "w") as fh:
            fh.write(str(self.SPEEDS[self.speed][0]))
        os.replace(tmp, os.path.join(self.feed.dir, "speed"))

    def running(self):
        return [r for r in self.runs if r["proc"].poll() is None]

    def main(self, scr):
        """Thirty times a second: read what's new, draw, look for a key."""
        import curses

        self.scr, self.curses, self.color = scr, curses, start_curses(curses)
        rich = curses.COLORS >= 256
        self.gray, self.faint = (self.color(238), self.color(246)) if rich else (curses.A_DIM, curses.A_DIM)
        while True:
            self.feed.poll()
            self.now = time.time()
            self.h, self.w = scr.getmaxyx()
            news, self.feed.news = self.feed.news, []
            self.lay_out()
            for step in news[-4000:]:
                self.happened(step)
            self.draw()
            scr.refresh()
            scr.timeout(33)
            try:
                key = read_key(scr, curses)
            except KeyboardInterrupt:
                return
            if key == "q":
                return
            self.pressed(key)

    # ── keeping up with the programs ──
    def lay_out(self):
        """Arranges the map again when the window changed, or when something new has shown up."""
        size = (self.h, self.w, self.level)
        same_size = self.drawn_for and self.drawn_for[0] == size
        if (
            not self.feed.seen
            or same_size
            and (self.drawn_for[1] == self.feed.version or self.now - self.drawn_at <= 0.7)
        ):
            return
        self.drawn_for, self.drawn_at = (size, self.feed.version), self.now
        r = self.map = LiveReplay.__new__(LiveReplay)
        r.t, r.level, r.trimmed, r.started, r.steps, r.full = self.feed, self.level, False, self.feed.spawned, [], False
        r.build()
        d = self.drawing = r.scene.draw(max(40, self.w - 3)) if r.scene.weight else None
        if d:
            self.base = d.paint()
            self.arcs_at = {
                (x, y): {arc for net in nets for arc in d.via[(x, y, net)]} for (x, y), nets in d.cells.items()
            }
            self.trail = {arc: d.trail(*arc) for arc in d.links}

    def happened(self, step):
        """One step: light up its line and both ends."""
        info, up = step.call.info, step.call.parent
        if info[0] != "@":
            self.open_calls[info] += {"calls": 1, "gives back": -1, "fails": -1}.get(step.kind, 0)
        self.last = step
        if self.map and info in self.map.place and (not up or up.info in self.map.place):
            a, b = self.map.ends(step)
            old = self.lit.get((a, b))
            many = old[4] + 1 if old and self.now - old[0] < 0.5 else 1
            self.lit[(a, b)] = (self.now, step.data, step.kind, True, many)
            self.glow[a] = self.glow[b] = self.now
            self.focus = b if step.kind == "calls" else a

    # ── drawing ──
    def put(self, y, x, text, attr=0):
        if 0 <= y < self.h and 0 <= x < self.w - 1:
            try:
                self.scr.addstr(y, x, text[: self.w - 1 - x], attr)
            except self.curses.error:
                pass

    def draw(self):
        self.log = min(5, max(2, self.h // 9))
        self.body = max(3, self.h - 6 - self.log)
        self.scr.erase()
        alive = self.running()
        self.draw_top(alive)
        if self.drawing:
            self.scroll()
            fresh = {arc: v for arc, v in self.lit.items() if self.now - v[0] < FLASH and arc in self.trail}
            self.draw_lines(fresh)
            self.draw_boxes()
            self.draw_values(fresh)
        else:
            for i, line in enumerate(self.waiting(alive)):
                self.put(3 + i, 3, line, self.curses.A_BOLD if i == 0 else 0)
        self.draw_bottom()

    def draw_top(self, alive):
        state = "live" if alive or not self.runs else "finished"
        self.put(0, 1, "● " + state, self.color(GREEN if state == "live" else YELLOW) | self.curses.A_BOLD)
        about = "%s   %s calls   by %s" % (
            self.SPEEDS[self.speed][1],
            format(sum(self.feed.seen.values()), ","),
            self.level,
        )
        self.put(0, 13, about, self.curses.A_DIM)
        if self.feed.problems:
            self.put(
                0,
                16 + len(about),
                "■ %s found: press m" % plural(len(self.feed.problems), "problem"),
                self.color(RED) | self.curses.A_BOLD,
            )

    def scroll(self):
        """Keeps the box that was used last in view, unless you're looking around yourself."""
        d = self.drawing
        if self.follow and self.focus in d.boxes:
            x, y, w, h = d.boxes[self.focus]
            if not self.top + 1 <= y <= self.top + self.body - h - 1:
                self.top = max(0, min(y + h // 2 - self.body // 2, d.height - self.body))
            if d.width > self.w and not self.side <= x <= self.side + self.w - w - 2:
                self.side = max(0, min(x + w // 2 - self.w // 2, d.width - self.w + 3))
        self.top = max(0, min(self.top, d.height - self.body))
        self.off = self.side if d.width > self.w - 3 else min(0, (d.width - self.w) // 2)

    def visible(self, y):
        return self.top <= y < self.top + self.body

    def bright(self, kind):
        return self.color({"fails": RED, "gives back": GREEN, "yields": GREEN}.get(kind, YELLOW))

    def draw_lines(self, fresh):
        in_use = {}
        for arc, v in sorted(fresh.items(), key=lambda kv: kv[1][0]):
            for c in self.trail[arc]:
                in_use[c] = v[2]
        for (x, y), (ch, _, kind, _) in self.base.items():
            if kind != "line" or ch == " " or not self.visible(y):
                continue
            if (x, y) in in_use:
                attr = self.bright(in_use[(x, y)]) | self.curses.A_BOLD
            else:
                recent = any(self.now - self.lit[a][0] < FADE for a in self.arcs_at.get((x, y), ()) if a in self.lit)
                attr = self.faint if recent else self.gray
            self.put(y - self.top + 1, x - self.off + 1, ch, attr)

    def draw_boxes(self):
        place = self.map.place
        busy = {place[i] for i, n in self.open_calls.items() if n > 0 and i in place}
        wrong = Counter(place[p.info] for p in self.feed.problems.values() if p.info in place)
        for n, box in self.drawing.boxes.items():
            self.draw_box(n, box, n in busy, wrong[n])

    def draw_box(self, n, box, busy, wrong):
        """One box: its name, where it is, how long it takes. Bright while it's working, red if something went wrong in it."""
        x, y, w, _ = box
        bold = self.curses.A_BOLD
        title, note, key = self.map.scene.nodes[n]
        age = self.now - self.glow.get(n, 0)
        hot, warm = age < 0.6, age < 3 or busy
        tint = self.color(RED if key == "loop" else fcolor(key))
        edge = tint | bold if hot else tint if warm else self.gray
        words = (
            bold | (self.curses.A_REVERSE if hot and n == self.focus else 0)
            if hot or busy
            else 0
            if warm
            else self.faint
        )
        if wrong:
            edge, note = self.color(RED) | bold, "■ " + plural(wrong, "problem")
        tl, tr, bl, br, bar, flat, tee = "╔╗╚╝║═╤" if hot else "╭╮╰╯│─┬"
        inner = w - 4
        for j in range(4):
            if not self.visible(y + j):
                continue
            row, left = y + j - self.top + 1, x - self.off + 1
            if j == 0:
                self.put(row, left, tl + flat * (w - 2) + tr, edge)
            elif j == 3:
                self.put(
                    row,
                    left,
                    bl + "".join(tee if (x + i, y + 3) in self.drawing.cells else flat for i in range(1, w - 1)) + br,
                    edge,
                )
            else:
                self.put(row, left, bar, edge)
                self.put(row, left + w - 1, bar, edge)
                self.put(
                    row,
                    left + 1,
                    " " + pad(cut_left(title if j == 1 else note, inner), inner) + " ",
                    words if j == 1 else self.faint if warm else self.gray,
                )
                if j == 2:
                    self.draw_usual_time(n, row, left + 2 + inner, inner, note)

    def draw_usual_time(self, n, row, right, inner, note):
        took = self.feed.times.get(n)
        if not took or inner <= 12:
            return
        usual = took[1] / took[0]
        text = pad(ms(usual), 8, right=True)
        if len(note.strip()) + 9 > inner:
            text = pad(text, inner, right=True)
        slow = (
            self.color(RED) | self.curses.A_BOLD if usual >= 0.5 else self.color(ORANGE) if usual >= 0.1 else self.faint
        )
        self.put(row, right - len(text), text, slow)

    def draw_values(self, fresh):
        """The newest values, on the move along their lines."""
        for arc, (when, data, kind, _, many) in sorted(fresh.items(), key=lambda kv: kv[1][0])[-6:]:
            forward = kind == "calls" and not data.startswith("reads ") and data != "reads"
            path = self.trail[arc] if forward else self.trail[arc][::-1]
            if not path:
                continue
            x, y = path[min(len(path) - 1, int(len(path) * (self.now - when) / 0.45))]
            if not self.visible(y):
                continue
            row, col = y - self.top + 1, x - self.off + 1
            label = (" " + cut(data, 30) if data else "") + (" ×%d" % many if many > 1 else "")
            self.put(row, col, "●", self.bright(kind) | self.curses.A_BOLD)
            if label:
                label += " "
                left = col + 2 if col + 3 + len(label) < self.w else col - 1 - len(label)
                self.put(row, max(1, left), label, self.bright(kind) | self.curses.A_REVERSE)

    def draw_bottom(self):
        """The latest step in words, what the programs printed, and the keys."""
        h, log, dim = self.h, self.log, self.curses.A_DIM
        if self.last and self.map and self.last.call.info in self.map.place:
            who, arrow, whom, words = self.map.say_step(self.last)
            self.put(
                h - log - 4, 1, "%s  %s %s %s" % (ms(max(0, self.last.time)), who, arrow, whom), self.curses.A_BOLD
            )
            self.put(h - log - 3, 1, "   " + words)
        for note in list(self.feed.notes)[-1:]:
            self.put(h - log - 3, 1, note, self.color(ORANGE))
        self.put(
            h - log - 2,
            0,
            "─ what your program%s printed " % ("s" if len(self.runs) > 1 else "") + "─" * self.w,
            self.gray,
        )
        for i, (n, line) in enumerate(list(self.said)[-log:]):
            name = self.runs[n]["name"] + " " if len(self.runs) > 1 else ""
            self.put(h - log - 1 + i, 1, name, self.color(FILE_COLORS[n % len(FILE_COLORS)]))
            self.put(h - log - 1 + i, 1 + len(name), line)
        self.put(
            h - 1,
            1,
            "t time  d data  m memory  space replay  s speed  z %s  arrows look around  f follow  q quit"
            % ("files" if self.level == "functions" else "functions"),
            dim,
        )

    # ── keys ──
    def pressed(self, key):
        c, screens = self.curses, {"t": Timing, "d": Storage, "m": Memory}
        moves = {c.KEY_UP: (-4, 0), c.KEY_DOWN: (4, 0), c.KEY_LEFT: (0, -10), c.KEY_RIGHT: (0, 10)}
        if key in screens:
            report_screen(self.scr, c, self.feed, screens[key])
        elif key == " " and self.feed.steps:
            self.replay()
        elif key == "s":
            self.speed = (self.speed + 1) % 4
            self.set_speed()
        elif key == "z":
            self.level = "files" if self.level == "functions" else "functions"
        elif key == "f":
            self.follow = True
        elif key in moves:
            self.follow = False
            self.top += moves[key][0]
            self.side = max(0, self.side + moves[key][1])

    def replay(self):
        alive = self.running()
        self.feed.poll()
        LiveReplay(self.feed).main(
            self.scr, max(0, len(self.feed.steps) - 1) if alive else 0, not alive, "back to live"
        )
        self.feed.news = []

    def waiting(self, alive):
        if not self.runs:
            return [
                "Waiting for a program.",
                "",
                "In another terminal, run this once:",
                "",
                "    source " + os.path.join(self.feed.dir, "attach.sh"),
                "",
                "then start your programs there as usual. They'll show up here.",
            ]
        if alive:
            return [
                "Running. The map appears as soon as your code does something.",
                "",
                "Is it a web app? Open it in your browser and click around.",
                "",
                "",
            ] + self.tip()
        return [
            "Finished, but nothing was recorded for this folder.",
            "",
            "Is the project somewhere else? Point -C at it.",
        ] + self.tip()

    def tip(self):
        ready = next((r["name"] for r in self.runs if r["ready_made"]), None)
        return (
            [
                "%s was already built, so I can't see inside it." % ready,
                "Say how to build it too:   codemap watch make then %s" % ready,
            ]
            if ready
            else []
        )
