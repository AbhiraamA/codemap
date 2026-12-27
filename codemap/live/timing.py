"""Works out where the time went, following each request through every program it touched."""

import re
from collections import OrderedDict, defaultdict

from ..ui import bar, clean, cut, math_ceil, ms, pad, plural

REQUEST = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) (/[^\s,?]*)")


def same_request(asked, call):
    """Is this call about the request that was asked for? None if it doesn't say which request it is about."""
    a, b = REQUEST.search(asked or ""), REQUEST.search(call.given or "") or REQUEST.search(call.info[2])
    if not a or not b:
        return None
    route = "/".join("[^/]+" if x[:1] == ":" else re.escape(x) for x in b.group(2).rstrip("/").split("/"))
    return a.group(1) == b.group(1) and bool(re.match(route + r"/?\Z", a.group(2)))


class Timing:
    """Works out where the time went, following each request through every program it touched."""

    def __init__(self, feed):
        self.feed = feed
        page = lambda c: feed.procs.get(c.thread, {}).get("lang") == "PHP"  # a PHP page is a request, not setting up
        roots, todo = [], list(feed.roots)
        while todo:
            c = todo.pop()
            if c.end is None:  # still going, like the loop of a server: look at what it has finished
                todo += [k for k in c.kids if k.info[0] != "@"]
            elif not c.info[2].startswith("loads ") or page(c):
                roots.append(c)
        self.claimed = set()
        waiting = defaultdict(list)
        for c in sorted(roots, key=lambda c: c.start):
            waiting[c.thread].append(c)
        self.inside = {}  # outgoing request -> the work it caused elsewhere
        outs = []

        def look(c):
            todo = [c]
            while todo:
                x = todo.pop()
                for k in x.kids:
                    if k.info[0] == "@":
                        outs.append((k, x))
                    else:
                        todo.append(k)

        for c in roots:
            look(c)
        self.guessed = set()  # requests that could just as well have been another one
        for out, caller in sorted(outs, key=lambda p: p[0].start):
            where = feed.target(out.info)
            for c in waiting.get(where[1], ()) if where[0] == "thread" else ():
                if (
                    c not in self.claimed
                    and c.start >= out.start - 0.02
                    and (caller.end is None or c.start <= caller.end)
                    and same_request(out.given, c) is not False
                ):
                    if out not in self.inside:
                        self.inside[out] = c
                        if same_request(out.given, c):
                            break
                    else:
                        self.guessed.add(out)
                        break
            if out in self.inside:
                self.claimed.add(self.inside[out])
        self.requests = sorted((c for c in roots if c not in self.claimed), key=lambda c: c.start - c.end)
        self.own = defaultdict(lambda: [0, 0.0])
        for c in roots:
            todo = [c]
            while todo:
                x = todo.pop()
                if x.info[0] != "@" and x.end is not None:
                    self.own[x.info][0] += 1
                    self.own[x.info][1] += self.alone(x)
                    todo += x.kids

    def span(self, c):
        if c.info[0] == "@":
            other = self.inside.get(c)
            return (other.start, other.end) if other else None
        return (c.start, c.end) if c.end is not None else None

    def alone(self, c):
        """Time in this function itself: its own code, plus libraries and databases it waited for."""
        busy, reach = 0.0, c.start
        for a, b in sorted(filter(None, map(self.span, c.kids))):
            a, b = max(a, reach), min(b, c.end)
            if b > a:
                busy += b - a
                reach = b
        return max(0.0, c.end - c.start - busy)

    def name(self, c):
        if c.info[0] == "@":
            where = self.feed.target(c.info)
            return (
                "◇ " + clean(where[1])
                if where[0] == "ext"
                else "▤ " + clean(where[1])
                if where[0] == "store"
                else "▶ " + clean(self.feed.procs[where[1]]["name"])
            )
        return clean(re.sub("^loads ", "", c.info[2]))

    def lines(self, width, most=3):
        """The whole breakdown, as rows of (text, color). Color: a number, 0 bold, -1 dim, None plain."""
        out = []
        if not self.requests:
            return [[("Nothing has finished yet. Use your app, then look again.", None)]]
        if self.feed.checked and self.feed.problems:
            out.append([("The first time a step hits a problem, writing the report about it takes extra time.", -1)])
        heat = lambda share: 203 if share >= 0.5 else 215 if share >= 0.2 else 114
        shown, kinds = 0, set()
        for r in self.requests:
            kind = (r.info, r.given if "/" in (r.given or "") else "")
            if kind in kinds or shown >= most:
                continue
            kinds.add(kind)
            shown += 1
            same = [x for x in self.requests if x.info == r.info]
            # What it set off can go on after it: a server's function is over before the request's body has arrived.
            total = max([r.end] + [k.end for k in r.kids if k.end is not None]) - r.start or 1e-9
            out.append(
                [
                    ("%s  " % ("SLOWEST" if shown == 1 else "NEXT"), 0),
                    (ms(r.end - r.start), heat(1 if total >= 1 else 0.3 if total >= 0.2 else 0)),
                    (
                        "   "
                        + clean(re.sub("^loads ", "", r.info[2]))
                        + (
                            "  " + clean(re.sub(r"^(?:req|request)=((?:[A-Z]+ )?/[^,]*).*", r"\1", r.given))
                            if r.given
                            else ""
                        ),
                        0,
                    ),
                    (
                        "   ran %s, usually %s"
                        % (plural(len(same), "time"), ms(sorted(x.end - x.start for x in same)[len(same) // 2]))
                        if len(same) > 1
                        else "",
                        -1,
                    ),
                ]
            )
            out.append(
                [
                    ("left to right is time. ", -1),
                    ("█", 215),
                    (" = working or waiting right there   ", -1),
                    ("─", -1),
                    (" = waiting for the steps below it", -1),
                ]
            )
            nw = max(24, min(46, width * 2 // 5))
            cols = max(20, width - nw - 14)
            budget = [45]

            def row(label, a, b, own, color, tail=""):
                x, y = int((a - r.start) / total * cols), int(math_ceil((b - r.start) / total * cols))
                x, y = max(0, min(x, cols - 1)), max(1, min(y, cols))
                y = max(y, x + 1)
                solid = own is None
                bar_ = [(" " * x, None)]
                if solid:
                    bar_.append(("█" * (y - x), color))
                else:
                    marks = ["─"] * (y - x)
                    for p, q in own:
                        i, j = int((p - r.start) / total * cols), int(math_ceil((q - r.start) / total * cols))
                        for k in range(max(i, x), min(j, y)):
                            marks[k - x] = "█"
                    at = 0
                    while at < len(marks):
                        to = at
                        while to < len(marks) and marks[to] == marks[at]:
                            to += 1
                        bar_.append(("".join(marks[at:to]), color if marks[at] == "█" else -1))
                        at = to
                bar_.append((" " * (cols - y), None))
                out.append(
                    [(pad(cut(label, nw), nw), color if color != 114 else None)]
                    + bar_
                    + [(pad(ms(b - a), 10, right=True), color), (tail, -1)]
                )

            def gaps(c):
                """The stretches when nothing below this step was running. Very short ones are only noise."""
                at, got = c.start, []
                for a, b in sorted(filter(None, map(self.span, c.kids))):
                    if a > at:
                        got.append((at, a))
                    at = max(at, b)
                if c.end > at:
                    got.append((at, c.end))
                return [g for g in got if g[1] - g[0] >= total / cols / 2]

            def walk(c, depth):
                kids = [k for k in c.kids if self.span(k)]
                groups = OrderedDict()
                for k in sorted(kids, key=lambda k: self.span(k)[0]):
                    groups.setdefault(k.info, []).append(k)
                hidden, lost = 0, 0.0
                for info, ks in groups.items():
                    spent = sum(b - a for a, b in map(self.span, ks))
                    if spent < total * 0.01 or budget[0] <= 0:
                        hidden += len(ks)
                        lost += spent
                        continue
                    budget[0] -= 1
                    first, last = self.span(ks[0])[0], max(self.span(k)[1] for k in ks)
                    if len(ks) == 1:
                        k = ks[0]
                        inner = self.inside.get(k) if k.info[0] == "@" else k
                        a, b = self.span(k)
                        alone_ = self.alone(inner)
                        if k.info[0] == "@":
                            row("  " * depth + self.name(k), a, b, [], 114)
                            walk_one(inner, depth + 1)
                        else:
                            row("  " * depth + self.name(k), a, b, gaps(k) if k.kids else None, heat(alone_ / total))
                            walk(k, depth + 1)
                    else:
                        row(
                            "  " * depth + self.name(ks[0]) + " ×%d" % len(ks),
                            first,
                            last,
                            None,
                            heat(spent / total),
                            "",
                        )
                        slowest = max(ks, key=lambda k: self.span(k)[1] - self.span(k)[0])
                        inner = self.inside.get(slowest) if slowest.info[0] == "@" else slowest
                        if len(ks) <= 3 and inner:
                            walk(inner, depth + 1)
                if hidden and lost > total * 0.01:
                    out.append([("  " * depth + "+ %s, %s" % (plural(hidden, "quick step"), ms(lost)), -1)])

            def walk_one(c, depth):
                budget[0] -= 1
                row(
                    "  " * depth + self.name(c),
                    c.start,
                    c.end,
                    gaps(c) if c.kids else None,
                    heat(self.alone(c) / total),
                )
                walk(c, depth + 1)

            walk_one(r, 0)
            out.append([])
            for tip in self.tips(r, total):
                import textwrap

                for i, line in enumerate(textwrap.wrap(tip, width - 4)):
                    out.append([("→ " if i == 0 else "  ", 215), (line, None)])
            out.append([])

        ranked = sorted(self.own.items(), key=lambda kv: -kv[1][1])[:8]
        whole = sum(v[1] for v in self.own.values()) or 1
        out.append(
            [("WHERE ALL THE TIME WENT", 0), ("   everything so far, counting only time spent right in each step", -1)]
        )
        nw = max(20, min(44, max(len(clean(i[2])) for i, _ in ranked)))
        for i, (n, t) in ranked:
            if t / whole < 0.005:
                continue
            where = "%s:%d" % (clean(i[0]), i[1]) if i[1] else clean(i[0])
            out.append(
                [
                    (pad(cut(clean(i[2]), nw), nw) + " ", None),
                    (pad(ms(t), 9, right=True) + " ", heat(t / whole)),
                    (pad(bar(t, ranked[0][1][1], 16), 17), heat(t / whole)),
                    (pad("%d%%" % round(100 * t / whole), 5), None),
                    (pad("×%s" % format(self.feed.seen.get(i, n), ","), 8), -1),
                    (where, -1),
                ]
            )
        return out

    def tips(self, r, total):
        """Plain observations about one slow request. Only things the numbers actually show."""
        found = []
        todo = [r]
        while todo:
            c = todo.pop()
            groups = defaultdict(list)
            for k in c.kids:
                if self.span(k):
                    groups[k.info].append(k)
                inner = self.inside.get(k) if k.info[0] == "@" else k
                if inner and inner.end is not None:
                    todo.append(inner)
            for info, ks in groups.items():
                spent = sum(b - a for a, b in map(self.span, ks))
                if len(ks) >= 5 and spent >= total * 0.15:
                    found.append(
                        (
                            spent,
                            "%s runs %d times inside one %s, %s in total. Can it do them all in one go?"
                            % (self.name(ks[0]), len(ks), self.name(c), ms(spent)),
                        )
                    )
            big = sorted(
                (
                    self.span(k) + (k,)
                    for ks in groups.values()
                    if len(ks) == 1
                    for k in ks
                    if self.span(k)[1] - self.span(k)[0] >= total * 0.15
                ),
                key=lambda s: s[0],
            )
            if len(big) >= 2 and all(big[i][1] <= big[i + 1][0] + 0.001 for i in range(len(big) - 1)):
                found.append(
                    (
                        sum(b - a for a, b, _ in big) * 0.5,
                        "In %s, %s run one after another. If they don't need each other's "
                        "results, running them together would save up to %s."
                        % (
                            self.name(c),
                            " and ".join(self.name(k) for _, _, k in big),
                            ms(sum(b - a for a, b, _ in big) - max(b - a for a, b, _ in big)),
                        ),
                    )
                )
            alone_ = self.alone(c) if c.end is not None else 0
            if alone_ >= total * 0.25:
                asks = [self.name(k) for k in c.kids if k.info[0] == "@" and not self.span(k)]
                found.append(
                    (
                        alone_,
                        "%s of the time (%s) is right inside %s%s."
                        % (
                            "%d%%" % round(100 * alone_ / total),
                            ms(alone_),
                            self.name(c),
                            ", which also talks to " + asks[0][2:]
                            if asks
                            else ": its own code, or a library or database it waits for",
                        ),
                    )
                )
        found.sort(key=lambda f: -f[0])
        return [t for _, t in found[:4]]
