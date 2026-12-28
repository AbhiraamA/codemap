"""Plays recorded steps back on the map, one at a time."""

import re
from collections import Counter, OrderedDict, defaultdict

from ..ui import clean, cut, cut_left, dim, fcolor, fpaint, head, ms, pad, plural, say, warn
from ..views.scenes import Scene, print_scene
from ..views.screen import read_key, start_curses
from .feed import SERVICES


class Replay:
    """Turns recorded steps into a map plus a list of moves along it."""

    def __init__(self, tracer, root):
        self.t = tracer
        self.full = len(tracer.steps) == tracer.KEEP
        everything = list(tracer.steps)
        # Importing files sets off a lot of calls that say nothing about how the program works.
        setup = {}

        def importing(c):
            if c is None:
                return False
            if c not in setup:
                setup[c] = (c.info[2].startswith("loads ") and c.info[0] != tracer.main_file) or importing(c.parent)
            return setup[c]

        kept = [s for s in everything if not importing(s.call)]
        self.trimmed = 0 < len(kept) < len(everything)
        everything = kept or everything
        busy = set()  # files that do more at load time than define things
        for s in everything:
            if s.call.parent and s.kind == "calls":
                busy.add(s.call.parent.info)
        self.steps = [
            s for s in everything if not s.call.info[2].startswith("loads ") or s.call.info in busy or not s.call.parent
        ]
        self.steps = [s for s in self.steps if s.kind != "gives back" or not s.call.info[2].startswith("loads ")]
        self.started = tracer.spawned
        self.level = "functions"
        self.build()

    def thread_key(self, name):
        base = re.sub(r"[-_]?\d+", "", re.sub(r"^Thread-\d+ \((.*)\)$", r"\1", name))
        return ("thread", "main" if name == "MainThread" else base or name)

    def build(self):
        """Give every function a box if they fit. Otherwise the busiest get one and the rest share."""
        seen, pairs = self.tallies()
        outside = {i: self.place_outside(i) for i in seen if i[0] == "@"}
        seen = OrderedDict((i, n) for i, n in seen.items() if i[0] != "@")
        links = Counter()
        self.all_fit = len(seen) <= 20
        if self.level == "files":
            files = Counter()
            for i, n in seen.items():
                files[i[0]] += n
            keep = {f for f, _ in files.most_common(14)}
            place = {i: ("file", i[0]) if i[0] in keep else ("rest", "other files") for i in seen}
        elif self.all_fit:
            place = {i: i for i in seen}
        else:
            partners = defaultdict(set)
            for a, b in pairs:
                if a[0] != "thread" and b[0] != "@":
                    partners[a].add(b)
                    partners[b].add(a)
            best = set(sorted(seen, key=lambda i: (-len(partners[i]), -seen[i]))[:13])
            left = Counter()
            for i in seen:
                if i not in best:
                    left[i[0]] += 1
            shown = {f for f, _ in left.most_common(4)}
            best |= {i for i in seen if i[0] in shown and left[i[0]] == 1}  # no box for "1 other function"
            place = {i: i if i in best else ("file", i[0]) if i[0] in shown else ("rest", "other files") for i in seen}
        place.update(outside)
        self.place, nodes = place, OrderedDict()
        size = Counter(place[i] for i in seen)
        for (a, b), n in pairs.items():  # programs and functions, in the order they appear
            a, b = place.get(a, a), place[b]
            for x in (a, b):
                if x not in nodes:
                    nodes[x] = self.label(x, size[x])
            if a != b:
                links[(a, b)] += n
        for s_from, name in self.started:
            a, b = place.get(s_from), self.thread_key(name)
            if a and b in nodes and a != b:
                links[(a, b)] += 1
        self.scene = Scene("", nodes, links, {})
        self.fresh, new = [], set()
        for i, s in enumerate(self.steps):
            e = (self.ends(s), s.kind)
            if e not in new:
                new.add(e)
                self.fresh.append(i)

    def tallies(self):
        """({function: times called}, {(caller, function): times})"""
        seen, pairs = OrderedDict(), Counter()
        for s in self.steps:
            seen[s.call.info] = seen.get(s.call.info, 0) + 1
            if s.kind == "calls" or not s.call.parent:
                up = s.call.parent
                pairs[(up.info if up else self.thread_key(s.call.thread), s.call.info)] += 1
            if s.call.parent:
                pairs[(s.call.parent.info, s.call.info)] += 0
                seen.setdefault(s.call.parent.info, 0)
        return seen, pairs

    def place_outside(self, info):
        return ("rest", info[2])

    def label(self, n, count):
        if n[0] == "thread":
            return (
                "▶ start" if n[1] == "main" else "▶ " + clean(n[1]),
                "main thread" if n[1] == "main" else "thread",
                "thread:" + n[1],
            )
        if n[0] == "file":
            name = clean(n[1]) if self.level == "files" else "rest of " + clean(n[1].rsplit("/", 1)[-1])
            return (name, plural(count, "function"), n[1])
        if n[0] == "rest":
            return (n[1], plural(count, "function"), "rest")
        whole = n[2].endswith("__init__()") or n[0][-2:] in (".R", ".r")  # in R, a dot is part of the name
        name = n[2] if whole else n[2].split(".")[-1]
        if n[2].startswith("loads "):
            return (clean(n[0].rsplit("/", 1)[-1]), "top level", n[0])
        return (clean(name), "%s:%d" % (clean(n[0].rsplit("/", 1)[-1]), n[1]), n[0])

    def ends(self, s):
        c = s.call
        return (
            self.place[c.parent.info] if c.parent and c.parent.info in self.place else self.thread_key(c.thread),
            self.place[c.info],
        )

    def chain(self, s):
        """Everything still running at this moment, outermost first."""
        out, c = [], s.call
        while c:
            if c.info in self.place:
                out.append(c.info)
            c = c.parent
        return [i for i in out[::-1]]

    def say_step(self, s):
        """(who, arrow, whom, words) in plain text."""
        me = clean(s.call.info[2]) if s.call.info[0] != "@" else self.label(self.place[s.call.info], 0)[0]
        par = clean(s.call.parent.info[2]) if s.call.parent else self.label(self.thread_key(s.call.thread), 0)[0]
        me, par = me.replace("loads ", ""), par.replace("loads ", "")
        if s.kind in ("calls", "resumes"):
            return par, "──▶", me, s.data or ("" if s.kind == "calls" else "picks up where it left off")
        words = {"gives back": s.data, "yields": "yields " + s.data, "waits": "waiting", "fails": "raised an error"}
        return me, "╌╌▷", par, words[s.kind]

    def print_log(self, most):
        print_scene(self.scene, "The map of this run", "Lines are calls that really happened.")
        head("What moved, step by step", "──▶ calls, with what it was given     ╌╌▷ what came back")
        useful = [s for s in self.steps if not (s.kind == "gives back" and s.data == "None") and s.kind != "waits"]
        for i, s in enumerate(useful[:most]):
            a, arrow, b, words = self.say_step(s)
            depth = len(self.chain(s))
            text = "  " * min(depth - 1, 12) + a + " " + arrow + " "
            say(
                dim("%5d  " % (i + 1))
                + dim(text)
                + fpaint(s.call.info[0], b if s.kind in ("calls", "resumes") else "")
                + (dim(b) if s.kind not in ("calls", "resumes") else "")
                + ("  " + (warn(words) if s.kind == "fails" else words) if words else "")
            )
        if len(useful) > most:
            say(dim("  + %s more steps (--all shows them)" % format(len(useful) - most, ",")))
        self.fine_print()

    def fine_print(self):
        if self.full:
            say(warn("  A long run: only the last %s steps were kept." % format(self.t.KEEP, ",")))
        if self.trimmed:
            say(dim("  Calls made only while importing files are left out."))

    # ── the moving picture ──
    def main(self, scr, at=0, playing=True, leave="report"):
        import curses

        color = start_curses(curses)
        rich = curses.COLORS >= 256
        gray, faint = (color(238), color(244)) if rich else (curses.A_DIM, curses.A_DIM)
        steps, speed, frame = self.steps, 2, 0
        if not steps:
            return
        at = min(at, len(steps) - 1)
        size, d, trail = None, None, {}
        pace = [900, 550, 320, 170, 70, 20]  # milliseconds a step stays on screen
        while True:
            h, w = scr.getmaxyx()
            if size != (h, w, self.level):
                size = (h, w, self.level)
                d = self.scene.draw(max(40, w - 3))
                base, trail = d.paint(), {}
                spots = {
                    (x, y): {arc for net in nets for arc in d.via[(x, y, net)]} for (x, y), nets in d.cells.items()
                }
            s = steps[at]
            a, b = self.ends(s)
            forward = s.kind in ("calls", "resumes") and not (s.call.info[0] == "@" and s.data.startswith("reads"))
            if (a, b) not in trail:
                trail[(a, b)] = d.trail(a, b)
            path = trail[(a, b)] if forward else trail[(a, b)][::-1]
            here = b if forward else a
            running = {self.place[i] for i in self.chain(s)} | {self.thread_key(s.call.thread)}
            if not forward:
                running.discard(b)
                running.add(a)
            past = {self.ends(x) for x in steps[max(0, at - 4000) : at + 1]}
            visited = {n for e in past for n in e}

            body = max(3, h - 8)
            bx, by, bw, bh = d.boxes[here]
            top = max(0, min(by + bh // 2 - body // 2, d.height - body))
            side = max(0, min(bx + bw // 2 - w // 2, d.width - w + 3)) or min(0, (d.width - w) // 2)

            def put(y, x, text, attr=0):
                if 0 <= y < h and 0 <= x < w - 1:
                    try:
                        scr.addstr(y, x, text[: w - 1 - x], attr)
                    except curses.error:
                        pass

            tint = lambda key: color(203 if key == "loop" else fcolor(key))
            bright = {"fails": color(203), "gives back": color(114), "yields": color(114)}.get(s.kind, color(222))
            onpath = set(path)
            scr.erase()
            put(0, 1, "◆ Replay", curses.A_BOLD)
            put(
                0,
                11,
                "by "
                + self.level
                + ("   last %s steps only" % format(self.t.KEEP, ",") if self.full else "")
                + ("   imports left out" if self.trimmed else ""),
                curses.A_DIM,
            )
            for (x, y), (ch, key, kind, _) in base.items():
                if kind != "line" or ch == " " or not top <= y < top + body:
                    continue
                lit = (x, y) in onpath
                attr = bright | curses.A_BOLD if lit else faint if spots.get((x, y), set()) & past else gray
                put(y - top + 1, x - side + 1, ch, attr)
            for n, (x, y, bw_, bh_) in d.boxes.items():
                title, note, key = self.scene.nodes[n]
                now = n == here
                edge = bright | curses.A_BOLD if now else tint(key) if n in running else faint if n in visited else gray
                words = (
                    curses.A_BOLD | (curses.A_REVERSE if now else 0)
                    if n in running or now
                    else faint
                    if n in visited
                    else gray
                )
                tl, tr, bl, br, bar_, flat = "╔╗╚╝║═" if now else "╭╮╰╯│─"
                iw = bw_ - 4
                for j, text in enumerate((tl + flat * (bw_ - 2) + tr, None, None, bl + flat * (bw_ - 2) + br)):
                    if not top <= y + j < top + body:
                        continue
                    row = y + j - top + 1
                    if text:
                        if j == 3:
                            text = "".join(
                                ("╤" if now else "┬") if 0 < i < bw_ - 1 and (x + i, y + 3) in d.cells else c
                                for i, c in enumerate(text)
                            )
                        put(row, x - side + 1, text, edge)
                    else:
                        put(row, x - side + 1, bar_, edge)
                        put(row, x - side + bw_, bar_, edge)
                        put(
                            row,
                            x - side + 2,
                            " " + pad(cut_left(title if j == 1 else note, iw), iw) + " ",
                            words if j == 1 else words & ~curses.A_REVERSE & ~curses.A_BOLD,
                        )
            if path:  # the value, riding along the line
                k = min(len(path) - 1, int(len(path) * (frame + 1) / 6)) if playing else len(path) * 2 // 3
                x, y = path[k]
                if top <= y < top + body:
                    label = " " + cut(s.data or "call", 30) + " " if s.kind != "fails" else " error "
                    put(y - top + 1, x - side + 1, "●", bright | curses.A_BOLD)
                    left = x - side + 3 if x - side + 4 + len(label) < w else x - side - len(label)
                    put(y - top + 1, max(1, left), label, bright | curses.A_REVERSE)
            who, arrow, whom, words = self.say_step(s)
            put(h - 6, 1, "step %s of %s" % (format(at + 1, ","), format(len(steps), ",")), curses.A_BOLD)
            put(h - 6, 26, "%s   %s" % (ms(s.time), self.label(self.thread_key(s.call.thread), 0)[1]), curses.A_DIM)
            put(h - 5, 1, "%s %s %s" % (who, arrow, whom), bright | curses.A_BOLD)
            put(
                h - 4, 1, {"calls": "given   ", "gives back": "returns "}.get(s.kind, "        ") + (words or "nothing")
            )
            line = " › ".join(
                (clean(i[2]) if i[0] != "@" else self.label(self.place[i], 0)[0]).replace("loads ", "")
                for i in self.chain(s)
            )
            put(h - 3, 1, "running " + cut_left(line, w - 12), curses.A_DIM)
            put(
                h - 1,
                1,
                ("space pause" if playing else "space play") + "  ← → step  tab next new  + - speed  "
                "z %s  r restart  q %s" % ("files" if self.level == "functions" else "functions", leave),
                curses.A_DIM,
            )
            scr.refresh()
            scr.timeout(max(8, pace[speed] // 6) if playing else -1)
            try:
                k = read_key(scr, curses)
            except KeyboardInterrupt:
                return
            if k is None and playing:
                frame += 1
                if frame >= (6 if pace[speed] > 60 else 1):
                    frame = 0
                    if at + 1 < len(steps):
                        at += 1
                    else:
                        playing = False
            elif k == " ":
                playing, frame = not playing, 0
                if playing and at + 1 == len(steps):
                    at = 0
            elif k in (curses.KEY_RIGHT, "l", "n"):
                at, playing = min(at + 1, len(steps) - 1), False
            elif k in (curses.KEY_LEFT, "b"):
                at, playing = max(at - 1, 0), False
            elif k == "\t":
                at, frame = next((i for i in self.fresh if i > at), len(steps) - 1), 0
            elif k in ("+", "="):
                speed = min(speed + 1, len(pace) - 1)
            elif k in ("-", "_"):
                speed = max(speed - 1, 0)
            elif k == "z":
                self.level = "files" if self.level == "functions" else "functions"
                self.build()
            elif k == "r":
                at, playing, frame = 0, True, 0
            elif k == "q":
                return


class LiveReplay(Replay):
    """The replay, fed by several programs at once."""

    def __init__(self, feed):
        self.t, self.level, self.trimmed, self.started = feed, "functions", False, feed.spawned
        self.full = len(feed.steps) == feed.KEEP
        self.steps = list(feed.steps)
        if any(p.get("page") for p in feed.procs.values()):  # what a page reports arrives a little late
            self.steps.sort(key=lambda s: s.time)
        self.build()

    def tallies(self):
        starts = {a for a, _ in self.t.pairs}
        idle = (
            {i for i in self.t.seen if i[0] != "@" and i[2].startswith("loads ") and i not in starts}
            if len(self.t.seen) > 1
            else set()
        )
        known = {k[2].split(" ")[0] for k in self.t.kept}  # tables say more than "connects to Postgres"
        idle |= {
            i
            for i in self.t.seen
            if i[0] == "@" and i[-1] == "link" and (SERVICES.get(i[1]) or str(i[2]).split(" ")[0]) in known
        }
        self.steps = [s for s in self.steps if s.call.info not in idle]
        return (
            OrderedDict((i, n) for i, n in self.t.seen.items() if i not in idle),
            self.shared({e: n for e, n in self.t.pairs.items() if e[1] not in idle}),
        )

    def shared(self, pairs):
        out = Counter()
        for (a, b), n in pairs.items():
            out[(self.thread_key(a[1]) if a[0] == "thread" else a, b)] += n
        return out

    def thread_key(self, name):
        return ("thread", self.t.box(name))

    def place_outside(self, info):
        where = self.t.target(info)
        return self.thread_key(where[1]) if where[0] == "thread" else where

    def label(self, n, count):
        if n[0] == "thread":
            p = self.t.procs.get(n[1]) or dict(name=n[1], lang="program", ports=())
            ports = " · port " + ", ".join(map(str, sorted(p["ports"])[:2])) if p["ports"] else ""
            many = len(self.t.alike.get((p["name"], p["lang"]), ())) if self.t.box(n[1]) == n[1] else 1
            return ("▶ " + clean(p["name"]) + (" ×%d" % many if many > 4 else ""), p["lang"] + ports, "thread:" + n[1])
        if n[0] == "store":
            return ("▤ " + clean(n[1]), clean(n[2]), "store:" + n[1])
        if n[0] == "ext":
            return ("◇ " + clean(n[1]), "outside your code", "ext:" + n[1])
        if len(n) == 3 and n[1] == 0:  # from OpenTelemetry: no line number
            return (clean(n[2]), clean(n[0]), n[0])
        name, note, key = Replay.label(self, n, count)
        return (name, note + " " * 9 if n in self.t.times else note, key)  # room for how long it takes
