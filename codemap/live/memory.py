"""The memory screen: what went wrong, and which functions are holding how much."""

from ..compiled.problems import leak_title
from ..ui import bar, clean, cut, pad, plural


def size(n):
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" if unit == "bytes" else "%.1f %s") % (n, unit)
        n /= 1024


class Memory:
    def __init__(self, feed):
        self.feed = feed

    def problems(self, w):
        """One entry per problem: what happened, where, where the memory came from, and what to look at."""
        rows = []
        for p in sorted(self.feed.problems.values(), key=lambda p: (p.kind == "leak", -p.bytes)):
            title = (
                leak_title(p)
                if p.kind == "leak"
                else p.title + ("  (%s times)" % format(p.count, ",") if p.count > 1 else "")
            )
            rows.append([("\u25a0 ", 203), (cut(clean(title), w - 4), 203)])
            spots = (
                p.more
                if p.kind == "race" and p.more
                else ([("allocated in" if p.kind == "leak" else "in", p.info, p.line)] if p.info else []) + p.more
            )
            for label, info, line in spots:
                rows.append(
                    [
                        ("    " + pad(label, 13), 246),
                        (clean(info[2]), 114),
                        ("   " + clean(info[0]) + ":%d" % (line or info[1]), 246),
                    ]
                )
            if p.advice:
                rows.append([("    " + cut(p.advice, w - 6), None)])
            rows.append([("", None)])
        return rows

    def lines(self, w):
        feed, rows = self.feed, []
        rows.append([("PROBLEMS FOUND", 222)])
        if feed.problems:
            rows += self.problems(w)
        else:
            rows += [
                [
                    (
                        "  None so far."
                        if feed.checked
                        else "  None. (Not checked: memory checks are for C and C++, and --no-checks turns them off.)",
                        246,
                    )
                ],
                [("  Leaks show up when the program ends." if feed.checked == "memory" else "", 246)],
                [("", None)],
            ]
        held = feed.held()
        if not held:
            rows.append([("Memory by function is available for C, C++ and Rust.", 246)])
            return rows
        rows.append(
            [
                ("STILL HELD " + ("NOW" if feed.running() else "AT THE END"), 222),
                ("   memory that was allocated by each function and hasn't been freed", 246),
            ]
        )
        still = [h for h in held if h[4] > 0]
        most = max([h[4] for h in still] or [1])
        for info, made, total, live, live_bytes in sorted(still, key=lambda h: -h[4])[:12]:
            rows.append(
                [
                    ("  " + pad(cut(clean(info[2]), 30), 31), 114),
                    (pad(size(live_bytes), 10, right=True) + "  ", 215),
                    (pad(bar(live_bytes, most, 20), 21), 215),
                    ("%s   %s:%d" % (plural(live, "block"), clean(info[0]), info[1]), 246),
                ]
            )
        if not still:
            rows.append([("  Nothing. Everything that was allocated has been freed.", 114)])
        rows += [
            [("", None)],
            [("ALLOCATED IN TOTAL", 222), ("   lots of small allocations are often why something is slow", 246)],
        ]
        for info, made, total, live, live_bytes in sorted(held, key=lambda h: -h[2])[:12]:
            rows.append(
                [
                    ("  " + pad(cut(clean(info[2]), 30), 31), 114),
                    (pad(size(total), 10, right=True), None),
                    ("  in %s" % plural(made, "allocation"), 246),
                ]
            )
        return rows
