"""Draws boxes in rows with lines routed between them.

This module knows nothing about code: it takes boxes and links, and gives back characters at positions.
"""

from collections import Counter, OrderedDict, defaultdict

from ..ui import bold, cut_left, dim, fcolor, pad, paint, say

UP, DOWN, LEFT, RIGHT = 1, 2, 4, 8
LINES = {
    0: " ",
    1: "│",
    2: "│",
    3: "│",
    4: "─",
    8: "─",
    12: "─",
    5: "┘",
    9: "└",
    6: "┐",
    10: "┌",
    7: "┤",
    11: "├",
    13: "┴",
    14: "┬",
    15: "┼",
}


class Diagram:
    """Boxes in rows with lines routed between them.

    Every box sends out one line in its own color, which branches to each thing it uses. Where two
    different lines cross, the sideways one is broken, so a crossing never looks like a join.
    Links that point back up the page (loops) get their own line, ending in ▲."""

    def __init__(self, nodes, links, width, title_max=26, pack=1.0):
        self.nodes = nodes  # id -> (title, note, color key)
        self.links = [(a, b) for a, b in links if a in nodes and b in nodes and a != b]
        self.w = {n: max(12, min(title_max, max(len(t), len(s))) + 4) for n, (t, s, _) in nodes.items()}
        feeds = Counter(b for _, b in self.links)
        self.w = {n: max(w, 2 * feeds[n] + 5) for n, w in self.w.items()}  # room for every arrow
        self.room, self.pack = width, int(width * pack)
        self.boxes, self.cells, self.via = {}, defaultdict(dict), defaultdict(set)
        self.tips = {}
        self.rank()
        self.arrange()
        self.place()
        self.route()

    # 1. which row each box goes in
    def rank(self):
        out, into = defaultdict(list), Counter()
        for a, b in self.links:
            out[a].append(b)
            into[b] += 1
        state, self.back = {}, set()
        for root in sorted(self.nodes, key=lambda n: (into[n] > 0, -len(out[n]))):
            if root in state:
                continue
            state[root], work = 1, [(root, iter(out[root]))]
            while work:
                n, it = work[-1]
                for m in it:
                    if m not in state:
                        state[m] = 1
                        work.append((m, iter(out[m])))
                        break
                    if state[m] == 1:
                        self.back.add((n, m))
                else:
                    state[n] = 2
                    work.pop()
        # (upper, lower, points up?)
        self.arcs = sorted(
            {(b, a, True) if (a, b) in self.back else (a, b, False) for a, b in self.links},
            key=lambda e: (list(self.nodes).index(e[0]), list(self.nodes).index(e[1]), e[2]),
        )
        row = {n: 0 for n in self.nodes}
        for _ in self.nodes:
            for a, b, _up in self.arcs:
                row[b] = max(row[b], row[a] + 1)
        fed = {b for _, b, _ in self.arcs}
        for n in self.nodes:
            kids = [row[b] for a, b, _ in self.arcs if a == n]
            if n not in fed and kids:
                row[n] = min(kids) - 1
        while True:  # split any row that is too wide
            wide = None
            for r in range(max(row.values()) + 1):
                here = [n for n in self.nodes if row[n] == r]
                if len(here) > 1 and sum(self.w[n] + 3 for n in here) > self.pack:
                    wide = (r, here)
                    break
            if not wide:
                break
            r, here = wide
            here.sort(key=lambda n: min([row[b] for a, b, _ in self.arcs if a == n] or [999]))
            used, stay = 0, []
            for n in reversed(here):
                if used + self.w[n] + 3 <= self.pack or not stay:
                    used += self.w[n] + 3
                    stay.append(n)
            for n in self.nodes:
                if row[n] > r or (row[n] == r and n in stay):
                    row[n] += 1
        for i, r in enumerate(sorted(set(row.values()))):
            row = {n: i if v == r else v for n, v in row.items()}
        self.row, self.rows = row, max(row.values()) + 1

    # 2. order within each row, so lines cross as little as possible
    def arrange(self):
        self.nets = OrderedDict()  # (upper box, points up?) -> lower boxes
        for a, b, up in self.arcs:
            self.nets.setdefault((a, up), []).append(b)
        self.levels = [[n for n in self.nodes if self.row[n] == r] for r in range(self.rows)]
        for net, lows in self.nets.items():  # a net passing a row holds a place in it
            for r in range(self.row[net[0]] + 1, max(self.row[b] for b in lows)):
                self.levels[r].append(("via", net, r))
        self.gaps = []
        for r in range(self.rows - 1):
            gap = OrderedDict()
            for net, lows in self.nets.items():
                top, last = self.row[net[0]], max(self.row[b] for b in lows)
                if top <= r < last:
                    ends = [b for b in lows if self.row[b] == r + 1]
                    if last > r + 1:
                        ends.append(("via", net, r + 1))
                    gap[net] = (net[0] if top == r else ("via", net, r), ends)
            self.gaps.append(gap)

        def crossings():
            total = 0
            for r, gap in enumerate(self.gaps):
                a = {n: i for i, n in enumerate(self.levels[r])}
                b = {n: i for i, n in enumerate(self.levels[r + 1])}
                e = [(a[u], b[v]) for u, vs in gap.values() for v in vs]
                total += sum((x1 - x2) * (y1 - y2) < 0 for i, (x1, y1) in enumerate(e) for x2, y2 in e[:i])
            return total

        best = (crossings(), [l[:] for l in self.levels])
        for sweep in range(16):
            down = sweep % 2 == 0
            for r in range(1, self.rows) if down else range(self.rows - 2, -1, -1):
                other = {
                    n: i / max(1, len(self.levels[r - 1 if down else r + 1]))
                    for i, n in enumerate(self.levels[r - 1 if down else r + 1])
                }
                near = defaultdict(list)
                for u, vs in self.gaps[r - 1 if down else r].values():
                    for v in vs:
                        near[v if down else u].append(other[u if down else v])
                spot = {n: i / max(1, len(self.levels[r])) for i, n in enumerate(self.levels[r])}
                self.levels[r].sort(key=lambda n: sum(near[n]) / len(near[n]) if near[n] else spot[n])
            now = crossings()
            if now < best[0]:
                best = (now, [l[:] for l in self.levels])
        self.levels = best[1]

    # 3. where each box sits across the page
    def place(self):
        size = lambda n: self.w[n] if n in self.nodes else 3
        widest = max(sum(size(n) + 2 for n in l) for l in self.levels)
        self.width = max(self.room, widest)
        mid = {}
        for l in self.levels:
            x = (self.width - sum(size(n) + 2 for n in l)) / 2
            for n in l:
                mid[n] = x + size(n) / 2
                x += size(n) + 2
        near = [defaultdict(list), defaultdict(list)]
        for gap in self.gaps:
            for u, vs in gap.values():
                for v in vs:
                    near[0][v].append(u)
                    near[1][u].append(v)
        for sweep in range(12):
            down = sweep % 2 == 0
            for l in self.levels if down else self.levels[::-1]:
                if not l:
                    continue
                want, offs, off = [], [], 0
                for i, n in enumerate(l):
                    if i:
                        off += (size(l[i - 1]) + size(n)) / 2 + 2
                    pull = near[0 if down else 1][n] or near[1 if down else 0][n]
                    want.append((sum(mid[m] for m in pull) / len(pull) if pull else mid[n]) - off)
                    offs.append(off)
                runs = []  # closest spots that keep the order and spacing
                for v in want:
                    runs.append([v, 1])
                    while len(runs) > 1 and runs[-2][0] > runs[-1][0]:
                        v2, k2 = runs.pop()
                        v1, k1 = runs.pop()
                        runs.append([(v1 * k1 + v2 * k2) / (k1 + k2), k1 + k2])
                flat = [v for v, k in runs for _ in range(k)]
                lo, hi = size(l[0]) / 2, self.width - offs[-1] - size(l[-1]) / 2
                for n, v, off in zip(l, flat, offs):
                    mid[n] = min(max(v, lo), max(lo, hi)) + off
        self.left = {n: int(mid[n] - size(n) / 2 + 0.5) for n in mid}
        for l in self.levels:
            edge = 0
            for n in l:
                self.left[n] = max(self.left[n], edge)
                edge = self.left[n] + size(n) + 1
        shift = min(self.left.values())
        self.left = {n: x - shift for n, x in self.left.items()}
        self.width = max(x + size(n) for n, x in self.left.items()) + 1

    # 4. the lines
    def stroke(self, net, x1, y1, x2, y2, arcs):
        a, b = (DOWN, UP) if x1 == x2 else (RIGHT, LEFT)
        if (x1, y1) == (x2, y2):
            return
        for x in range(min(x1, x2), max(x1, x2) + 1):
            for y in range(min(y1, y2), max(y1, y2) + 1):
                bits = (a if (x, y) != (max(x1, x2), max(y1, y2)) else 0) | (
                    b if (x, y) != (min(x1, x2), min(y1, y2)) else 0
                )
                here = self.cells[(x, y)]
                here[net] = here.get(net, 0) | bits
                self.via[(x, y, net)].update(arcs)

    def route(self):
        out_x = {}
        for n in self.nodes:
            c = self.left[n] + self.w[n] // 2
            both = (n, True) in self.nets and (n, False) in self.nets
            out_x[(n, False)] = c - (2 if both else 0)
            out_x[(n, True)] = c + (2 if both else 0)
        y = 0
        reach = {net: {} for net in self.nets}
        for r, level in enumerate(self.levels):
            for n in level:
                if n in self.nodes:
                    self.boxes[n] = (self.left[n], y, self.w[n], 4)
            for net, x in [(n[1], self.left[n] + 1) for n in level if n not in self.nodes]:
                far = [b for b in self.nets[net] if self.row[b] > r]
                self.stroke(net, reach[net]["x"], y - 1, reach[net]["x"], y + 4, self.arcs_of(net, far))
            y += 4
            if r == self.rows - 1:
                break
            gap = self.gaps[r]
            tops = {net: out_x[net] if u in self.nodes else reach[net]["x"] for net, (u, _) in gap.items()}
            taken, ends = set(), {net: [] for net in gap}
            wants = [(v, net) for net, (_, vs) in gap.items() for v in vs]
            for v in self.levels[r + 1]:
                feeds = sorted((n for w, n in wants if w == v), key=lambda n: tops[n])
                x0 = self.left[v]
                spots = list(range(x0 + 2, x0 + self.w[v] - 2)) if v in self.nodes else [x0 + 1, x0, x0 + 2]
                for i, net in enumerate(feeds):
                    # spread several arrows along the top edge; run straight down when possible
                    even = x0 + (i + 1) * self.w[v] // (len(feeds) + 1) if v in self.nodes else x0 + 1
                    foreign = {x for n, x in tops.items() if n != net}
                    score = lambda x: (
                        x in taken,
                        x in foreign,
                        (x - 1 in taken) + (x + 1 in taken),
                        0 if x == tops[net] else 1,
                        abs(x - even),
                    )
                    x = min(spots, key=score)
                    taken.add(x)
                    ends[net].append((v, x))
            span = {
                n: (min([tops[n]] + [x for _, x in ends[n]]), max([tops[n]] + [x for _, x in ends[n]])) for n in gap
            }
            bent = [n for n in gap if span[n][0] != span[n][1]]

            def cost(a, b):  # crossings (and clashes) if a runs above b
                (l1, h1), (l2, h2) = span[a], span[b]
                n = (l1 <= tops[b] <= h1) + sum(l2 <= x <= h2 for _, x in ends[a])
                return n + 50 * sum(x == tops[b] for _, x in ends[a])

            bent.sort(key=lambda n: tops[n])
            for _ in range(len(bent)):
                moved = False
                for i in range(len(bent) - 1):
                    if cost(bent[i], bent[i + 1]) > cost(bent[i + 1], bent[i]):
                        bent[i], bent[i + 1] = bent[i + 1], bent[i]
                        moved = True
                if not moved:
                    break
            tracks, lane = [], {}
            for n in bent:  # share a line of text when they don't meet
                floor = max(
                    [
                        lane[m] + 1
                        for m in lane
                        if cost(m, n) or cost(n, m) or not (span[m][1] + 1 < span[n][0] or span[n][1] + 1 < span[m][0])
                    ]
                    or [0]
                )
                lane[n] = floor
                while len(tracks) <= floor:
                    tracks.append(0)
            bottom = y + len(tracks) + 1
            for net, (u, _) in gap.items():
                lows = {
                    v: ([v] if v in self.nodes else [b for b in self.nets[net] if self.row[b] > r + 1])
                    for v, _ in ends[net]
                }
                everything = [b for vs in lows.values() for b in vs]
                turn = y + 1 + lane[net] if net in lane else bottom
                x0 = tops[net]
                self.stroke(net, x0, y - 1 if u in self.nodes else y, x0, turn, self.arcs_of(net, everything))
                xs = sorted([x for _, x in ends[net]] + [x0])
                for a, b in zip(xs, xs[1:]):
                    past = [t for v, x in ends[net] for t in lows[v] if (x >= b if a >= x0 else x <= a)]
                    self.stroke(net, a, turn, b, turn, self.arcs_of(net, past))
                for v, x in ends[net]:
                    self.stroke(net, x, turn, x, bottom + 1, self.arcs_of(net, lows[v]))
                    if v in self.nodes:
                        if not net[1]:
                            self.tips[(x, bottom)] = ("▼", net, self.arcs_of(net, [v]))
                    else:
                        reach[net]["x"] = x
                if net[1] and u in self.nodes:
                    self.tips[(x0, y)] = ("▲", net, self.arcs_of(net, everything))
            y = bottom + 1
        self.height = y

    def arcs_of(self, net, lows):
        return {(b, net[0]) if net[1] else (net[0], b) for b in lows}

    def trail(self, a, b):
        """The squares a line passes through, in order, from box a to box b."""
        if (a, b) not in self.links:
            return []
        up = (a, b) in self.back
        net, high, low = ((b, True), b, a) if up else ((a, False), a, b)
        x0, y0, w, h = self.boxes[high]
        lx, ly, lw, _ = self.boxes[low]
        start = next(
            ((x, y) for (x, y), nets in self.cells.items() if net in nets and y == y0 + h - 1 and x0 < x < x0 + w), None
        )
        came, todo, end = {start: None}, [start] if start else [], None
        while todo and end is None:
            x, y = todo.pop(0)
            bits = self.cells[(x, y)][net]
            for bit, dx, dy in ((UP, 0, -1), (DOWN, 0, 1), (LEFT, -1, 0), (RIGHT, 1, 0)):
                q = (x + dx, y + dy)
                if bits & bit and q not in came and net in self.cells.get(q, {}):
                    came[q] = (x, y)
                    if q[1] == ly and lx < q[0] < lx + lw:
                        end = (x, y)
                        break
                    todo.append(q)
        path = []
        while end:
            path.append(end)
            end = came[end]
        path = [c for c in path if c[1] > y0 + h - 1]
        return path if up else path[::-1]

    def paint(self, focus=None):
        """{(x, y): (character, color key or None, 'line'/'box'/'title'/'note', lit?)}"""
        out = {}
        for (x, y), nets in self.cells.items():
            order = sorted(
                nets, key=lambda n: (not nets[n] & (UP | DOWN), not any(focus in arc for arc in self.via[(x, y, n)]))
            )
            net = order[0]
            lit = focus is None or any(focus in arc for arc in self.via[(x, y, net)])
            out[(x, y)] = (LINES[nets[net]], "loop" if net[1] else self.nodes[net[0]][2], "line", lit)
        for (x, y), (ch, net, arcs) in self.tips.items():
            out[(x, y)] = (
                ch,
                "loop" if net[1] else self.nodes[net[0]][2],
                "line",
                focus is None or any(focus in arc for arc in arcs),
            )
        friends = {n for arc in self.links for n in arc if focus in arc}
        for n, (x, y, w, h) in self.boxes.items():
            title, note, key = self.nodes[n]
            lit = focus is None or n == focus or n in friends
            heavy = n == focus
            tl, tr, bl, br, side, flat = "╔╗╚╝║═" if heavy else "╭╮╰╯│─"
            rows = [
                tl + flat * (w - 2) + tr,
                side + " " + pad(cut_left(title, w - 4), w - 4) + " " + side,
                side + " " + pad(cut_left(note, w - 4), w - 4) + " " + side,
                bl + flat * (w - 2) + br,
            ]
            for j, text in enumerate(rows):
                for i, ch in enumerate(text):
                    kind = "box" if j in (0, 3) or i in (0, w - 1) else "title" if j == 1 else "note"
                    if j == 3 and (x + i, y + j) in self.cells and 0 < i < w - 1:
                        ch = "╤" if heavy else "┬"
                    out[(x + i, y + j)] = (ch, key, kind, lit)
        return out

    def show(self):
        cells = self.paint()
        first = min((x for x, _ in cells), default=0)
        for y in range(self.height):
            line = ""
            for x in range(first, self.width):
                ch, key, kind, _ = cells.get((x, y), (" ", None, None, True))
                if ch == " ":
                    line += ch
                elif kind in ("line", "box"):
                    line += paint(ch, "38;5;%d" % (203 if key == "loop" else fcolor(key)))
                else:
                    line += bold(ch) if kind == "title" else dim(ch)
            say(" " + line.rstrip().replace("\x1b[0m\x1b[1m", "").replace("\x1b[0m\x1b[2m", ""))
