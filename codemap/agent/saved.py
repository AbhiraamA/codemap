"""One recorded run: collected from the live feed, saved as plain data, and read back in the same shape."""

import re
from collections import Counter, OrderedDict, defaultdict, deque

from ..live.timing import Timing
from ..recorders.python_recorder import SECRET
from ..trace.tracer import Call

FIRST, LAST, FAILED = 20_000, 60_000, 2_000  # calls kept from the start, from the end, and those that failed in between
LINES = 200  # of what each program prints: this many from the start, and as many from the end
ODD = re.compile("[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]")
HIDE = re.compile(r"""(?i)(["']?[\w.-]*["']?)(\s*[=:]\s*)("[^"]*"|'[^']*'|[^\s,;&"'{}()\[\]]+)""")


def safe(text, most=200):
    """What came from the program, on one line: no line breaks, hidden characters or endless values."""
    text = ODD.sub(lambda m: m.group().encode("unicode_escape").decode(), str(text))
    return text if len(text) <= most else text[: most - 1] + "…"


def hide(text):
    """Takes out what follows a secret-looking name, as in password=hunter2, also after 'Authorization: Bearer'."""

    def cover(m):
        name = m.group(1).strip("\"'").rsplit(".", 1)[-1]
        return m.group(1) + m.group(2) + "•••" if name and SECRET.search(name.replace("-", "_")) else m.group()

    text = re.sub(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}", r"\1 •••", text)
    text = re.sub(r"(://[^\s:/@]*:)[^\s@/]+@", r"\1•••@", text)
    return HIDE.sub(cover, text)


def hide_words(words):
    """The same for a command: --token abc"""
    out, secret = [], False
    for w in words:
        out.append("•••" if secret and not w.startswith("-") else hide(w))
        secret = w.startswith("-") and "=" not in w and bool(SECRET.search(w.strip("-").replace("-", "_")))
    return out


class Collector:
    """Takes every step from the feed as it comes in. The feed itself forgets what a call gave back once it's drawn."""

    def __init__(self, feed):
        self.feed, self.first, self.last, self.failed = feed, [], deque(), []
        self.ends, self.dropped, self.yields = {}, 0, Counter()
        self.said = {}

    def heard(self, n, line):
        kept = self.said.setdefault(n, dict(first=[], last=deque(maxlen=LINES), total=0))
        kept["total"] += 1
        (kept["first"] if len(kept["first"]) < LINES else kept["last"]).append(safe(hide(line), 500))

    def take(self):
        news, self.feed.news = self.feed.news, []
        for s in news:
            c = s.call
            if s.kind == "calls":
                if len(self.first) < FIRST:
                    self.first.append(c)
                else:
                    self.last.append(c)
                    if len(self.last) > LAST:
                        old = self.last.popleft()
                        self.dropped += 1
                        if self.ends.get(old, ("",))[0] != "fails":
                            self.ends.pop(old, None)
            elif s.kind == "yields":
                self.yields[c] += 1
                self.ends[c] = ("yields", s.data)
            elif s.kind == "gives back" and self.yields[c]:
                pass  # its last value says more than the None it ends with
            elif s.kind in ("gives back", "fails"):
                self.ends[c] = (s.kind, s.data)
                if s.kind == "fails" and len(self.failed) < FAILED:
                    self.failed.append(c)

    def run_of(self, p):
        """Which of the commands this process belongs to. A very quick one is gone before the feed can ask."""
        if p.get("run") is not None:
            return p["run"]
        pids = [r["proc"].pid for r in self.feed.runs]
        return next((pids.index(x) for x in (p.get("pid"), p.get("ppid")) if x in pids), 0 if len(pids) == 1 else None)

    def data(self, **about):
        """Everything worth keeping, as plain lists."""
        feed, fns, calls, ids = self.feed, OrderedDict(), OrderedDict(), {}
        for c in self.first + self.failed + list(self.last):
            while c is not None and c.start is not None and c not in calls:  # with whoever called it
                calls[c] = True
                c = c.parent
        number = lambda info: fns.setdefault(tuple(info), len(fns))
        ordered = sorted(calls, key=lambda c: c.start)
        for i, c in enumerate(ordered):
            ids[c] = i + 1
        rows = []
        for c in ordered:
            how, gave = self.ends.get(c, ("", ""))
            up = c.parent
            rows.append(
                [
                    ids[c],
                    ids.get(up, 0),
                    number(up.info) if up is not None and up not in ids else -1,
                    number(c.info),
                    c.thread,
                    round(c.start, 6),
                    None if c.end is None else round(c.end, 6),
                    how,
                    c.given or "",
                    gave,
                    self.yields.get(c, 0),
                ]
            )
        counts = [
            [number(a) if a[0] != "thread" else -1, a[1] if a[0] == "thread" else "", number(b), n]
            for (a, b), n in feed.pairs.items()
        ]
        held = [[number(h[0])] + list(h[1:]) for h in feed.held()]
        kept = [[number(k["info"]), dict(k["n"])] for k in feed.kept.values()]
        problems = [
            dict(
                kind=p.kind, title=p.title, fn=number(p.info) if p.info else -1, line=p.line, advice=p.advice,
                count=p.count, bytes=p.bytes, more=[[label, number(info), line] for label, info, line in p.more],
            )
            for p in feed.problems.values()
        ]  # fmt: skip
        return dict(
            about,
            programs={
                k: dict(name=p["name"], lang=p["lang"], ports=sorted(p["ports"]), run=self.run_of(p), page=bool(p.get("page")))
                for k, p in feed.procs.items()
            },
            targets=[[i, list(feed.target(info))] for info, i in list(fns.items()) if info[0] == "@"],
            fns=[list(f) for f in fns],
            calls=rows,
            counts=counts,
            kept=kept,
            held=held,
            problems=problems,
            checked=feed.checked,
            dropped=self.dropped,
            output=[
                dict(run=n, total=k["total"], first=k["first"], last=list(k["last"])) for n, k in sorted(self.said.items())
            ],
        )  # fmt: skip


class SavedCall(Call):
    __slots__ = ("id", "how", "gave", "yields", "by")


class Times(Timing):
    """The same sums as the live screen, with the place of every function next to its name, and two corrections.

    A generator is open while its caller works, so its time says nothing: it isn't counted. And calls that were only
    counted get the usual time of the ones that were described, or all their time would seem to be their caller's.
    """

    def __init__(self, run):
        self.spans, spans, described = {}, defaultdict(list), Counter()
        for c in run.calls.values():
            described[c.info] += 1
            if c.info[0] != "@" and c.end is not None and not c.yields:
                spans[c.info].append(c.end - c.start)
        self.usual = {i: sorted(s)[len(s) // 2] for i, s in spans.items()}
        self.counted = defaultdict(list)  # function -> [(what it calls too fast to describe, times in each call)]
        for (a, b), n in run.pairs.items():
            if a is not None and b in self.usual and run.seen[b] > described[b]:
                self.counted[a].append((b, n / max(1, run.seen[a])))
        # Where the clock only ticks now and then, most quick calls seem to take no time at all.
        self.untimed = {i for i, t in self.usual.items() if t < 5e-7 and run.seen[i] > described[i]}
        super().__init__(run)
        self.spans = {}  # those worked out before all requests were joined can be too short
        self.requests = [c for c in self.requests if not c.yields]
        self.whole = {  # function -> about how long was spent right in it, in all its calls
            i: own / n * max(n, run.seen[i]) for i, (n, own) in self.own.items() if i in self.usual
        }
        # Describing a call takes time too, so estimates come out too high. All together can't be more than there was.
        self.guesses = {i for i in self.whole if run.seen[i] > self.own[i][0]}
        real = sum(c.end - c.start for c in self.requests + list(self.inside.values()))
        guessed = sum(self.whole[i] for i in self.guesses)
        room = max(0.0, real - sum(t for i, t in self.whole.items() if i not in self.guesses))
        for i in self.guesses if guessed > room else ():
            self.whole[i] *= room / guessed

    def mixed(self, info):
        """Quick calls it made that couldn't be timed: their time seems to be its own."""
        return [i for i, _ in self.counted.get(info, ()) if i in self.untimed]

    def below(self, c):
        """What a call set off. What a generator did counts as done by whoever took its values."""
        out, todo = [], list(c.kids)
        while todo:
            k = todo.pop()
            if k.yields:
                todo += k.kids
            else:
                out.append(k)
        return sorted(out, key=lambda k: k.start)

    def hidden(self, c):
        """[(function, how many times, about how long in all)] for what this call did that was only counted."""
        out = []
        for info, each in self.counted.get(c.info, ()):
            n = each - sum(1 for k in c.kids if k.info == info)
            if n >= 1:
                out.append((info, n, n * self.usual[info]))
        for k in c.kids:
            if k.yields:
                out += self.hidden(k)
        guess = sum(t for _, _, t in out)
        room = max(0.0, c.end - c.start - self.busy(c)) if c.end is not None else guess
        return [(i, n, t * room / guess) for i, n, t in out] if guess > room else out

    def span(self, c):
        """From its start until what it set off is over: a function that hands back a promise is done long before that."""
        if c.yields:
            return None
        if c not in self.spans:
            s = self.spans[c] = super().span(c)
            if s and c.info[0] != "@":
                ends = [k[1] for k in map(self.span, self.below(c)) if k]
                self.spans[c] = s[0], max([s[1]] + ends)
        return self.spans[c]

    def busy(self, c):
        """How long something it set off, and that was described, was going on."""
        busy, reach = 0.0, c.start
        for a, b in sorted(filter(None, map(self.span, self.below(c)))):
            a, b = max(a, reach), min(b, c.end)
            if b > a:
                busy, reach = busy + b - a, b
        return busy

    def alone(self, c):
        if c.yields:
            return 0.0
        return max(0.0, c.end - c.start - self.busy(c) - sum(t for _, _, t in self.hidden(c)))

    def name(self, c):
        # A mark goes before what's outside, as on the live screen: Timing takes the first two characters off.
        return self.feed.label(c.info) if c.info[0] != "@" else "◇ " + self.feed.other(c.info)


class Run:
    """A saved run. It has what the live screens need from a feed, so the same code works out the times."""

    def __init__(self, number, data):
        self.number, self.data = number, data
        self.procs, self.checked = data["programs"], data["checked"]
        for p in self.procs.values():
            p["ports"] = set(p["ports"])
        self.fns = [self.renamed(tuple(f)) for f in data["fns"]]
        self.targets = {self.fns[i]: tuple(t) for i, t in data["targets"]}
        self.calls, self.roots, self.loose, self.seen, self.pairs = {}, [], [], Counter(), Counter()
        for id_, up, by, fn, key, start, end, how, given, gave, yields in data["calls"]:
            c = self.calls[id_] = SavedCall(self.fns[fn], self.calls.get(up), key)
            c.id, c.start, c.end, c.how, c.given, c.gave, c.yields = id_, start, end, how, given, gave, yields
            c.by = c.parent.info if c.parent else self.fns[by] if by >= 0 else None
            if c.parent:
                c.parent.kids.append(c)
            else:
                (self.loose if c.by else self.roots).append(c)
        for a, key, b, n in data["counts"]:
            self.seen[self.fns[b]] += n
            self.pairs[(self.fns[a] if a >= 0 else None, self.fns[b])] += n
        self.problems = [
            dict(p, fn=self.fns[p["fn"]] if p["fn"] >= 0 else None, more=[(l, self.fns[f], n) for l, f, n in p["more"]])
            for p in data["problems"]
        ]
        self.kept = {self.fns[i]: Counter(n) for i, n in data["kept"]}
        self.held = [(self.fns[h[0]],) + tuple(h[1:]) for h in data["held"]]
        self._times = None

    @staticmethod
    def renamed(info):
        """A script's own lines are work like any other here. The live screen leaves them out as setting up."""
        if info[0] != "@" and info[2].startswith("loads "):
            return info[0], info[1], info[2][6:].rsplit("/", 1)[-1] + " (top level)"
        return info

    @property
    def times(self):
        if self._times is None:
            self._times = Times(self)
        return self._times

    def target(self, info):
        return self.targets[info]

    def label(self, info):
        """Always the name and the place: price()  shop.py:12"""
        return "%s %s" % (safe(info[2], 80), self.where(info)) if info[1] else safe(info[2], 80)

    def where(self, info, line=0):
        return "%s:%d" % (safe(info[0]), line or info[1])

    def other(self, info):
        """What's on the other end: a program of this run, a database, a table, a website."""
        t = self.targets[info]
        if t[0] == "store":
            return "%s in %s" % (safe(t[1]), safe(t[2]))
        return "program " + safe(self.procs[t[1]]["name"]) if t[0] == "thread" else safe(t[1])

    def failed_in(self, call):
        """The call that failed because of this one, if any: it did nothing more after it."""
        up = call.parent
        if up is None or up.how != "fails" or call.end is None or up.end is None:
            return None
        return up if not any(k.start > call.end for k in up.kids) else None
