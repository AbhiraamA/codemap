"""What gets stored, and the trip it took to get there."""

import re

from ..ui import clean, cut, pad
from .timing import Timing

OPS = {"saves": 215, "changes": 215, "deletes": 203, "reads": 114}


class Storage:
    """Everything the programs kept or looked up, by table, file or key."""

    def __init__(self, feed):
        self.feed, self.timing = feed, Timing(feed)
        self.came = {c: out for out, c in self.timing.inside.items()}  # work caused by a request from elsewhere

    def trip(self, call):
        """Who called whom, back to where the data came in: [(program, call)]"""
        out, c, guard = [], call.parent, 0
        while c is not None and guard < 60:
            guard += 1
            if c.info[0] != "@" and not c.info[2].startswith("loads "):
                out.append(c)
            c = c.parent if c.parent is not None else self.came[c].parent if c in self.came else None
        return out[::-1]

    def lines(self, width, most=12):
        kept = self.feed.kept
        if not kept:
            return [
                [("Nothing has been saved or read yet, as far as I can see.", None)],
                [],
                [("I can follow SQL databases, Redis, MongoDB and files from Python and Node, and databases that", -1)],
                [("OpenTelemetry reports from any language. Also what a web page keeps in your browser.", -1)],
                [("Use your app, then look again.", -1)],
            ]
        out = []
        count = lambda k: sum(k["n"][op] for op in ("saves", "changes", "deletes"))
        order = sorted(kept.values(), key=lambda k: (-(count(k) > 0), -count(k), -k["n"]["reads"]))
        written = [k for k in order if count(k)]
        only_read = [k for k in order if not count(k)]
        out.append([("WHAT GETS STORED", 0), ("   newest example of each", -1)])
        if not written:
            out.append([("Nothing was saved, only read.", None)])
        for k in written[:most]:
            _, _, place, name = k["info"]
            tally = ", ".join(
                "%s %s×"
                % (
                    {"saves": "saved", "changes": "changed", "deletes": "deleted", "reads": "read"}[op],
                    format(k["n"][op], ","),
                )
                for op in ("saves", "changes", "deletes", "reads")
                if k["n"][op]
            )
            out.append([])
            out.append([("▤ " + clean(name), 0), ("   " + clean(place) + "   ", -1), (tally, None)])
            call, op, what = k["last"]
            path, last, step = self.trip(call), None, 0
            for c in path[-9:]:
                prog = clean(self.feed.procs.get(c.thread, {"name": "?"})["name"])
                if prog != last:
                    out.append([("    " + ("then in " if last else "in ") + prog, 150)])
                    last = prog
                step += 1
                given = clean(re.sub(r"^(?:req|request)=((?:[A-Z]+ )?/[^,]*).*", r"\1", c.given or ""))
                name_ = clean(c.info[2])
                out.append(
                    [
                        ("      %d. " % step, -1),
                        (name_, None),
                        ("  " + given if given else "", 222),
                        ("  %s:%d" % (clean(c.info[0]), c.info[1]) if c.info[1] else "", -1),
                    ]
                )
            out.append(
                [
                    ("      ▼ ", OPS[op]),
                    ({"saves": "saves", "changes": "changes", "deletes": "deletes"}[op] + "  ", OPS[op]),
                    (what or "", None),
                ]
            )
            if not path:
                out.append([("      (outside any function I followed)", -1)])
        if len(written) > most:
            out.append([("+ %d more" % (len(written) - most), -1)])
        if only_read:
            out += [[], [("WHAT ONLY GETS READ", 0)]]
            nw = min(34, max(len(clean(k["info"][3])) for k in only_read[:20]))
            for k in only_read[:20]:
                who = ", ".join(clean(n) for n, _ in k["who"].most_common(3))
                out.append(
                    [
                        ("▤ " + pad(cut(clean(k["info"][3]), nw), nw), None),
                        ("  " + pad(cut(clean(k["info"][2]), 24), 24), -1),
                        (pad("read %s×" % format(k["n"]["reads"], ","), 12), 114),
                        (" by " + who, None),
                    ]
                )
        both = [k for k in written if k["n"]["reads"]]
        if both:
            out += [[], [("SAVED, THEN USED AGAIN", 0)]]
            for k in both[:8]:
                w, r = k["writers"], k["readers"]
                out.append(
                    [
                        ("▤ " + clean(k["info"][3]), None),
                        ("   saved by ", -1),
                        (", ".join(clean(x) for x, _ in w.most_common(3)), 215),
                        ("   read by ", -1),
                        (", ".join(clean(x) for x, _ in r.most_common(3)), 114),
                    ]
                )
        return out
