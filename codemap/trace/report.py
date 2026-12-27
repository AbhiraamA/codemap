"""The report after a run: what ran, when, where the time went, and what never ran."""

import re
from collections import Counter, OrderedDict

from .. import ui
from ..project import Project
from ..ui import accent, bar, bold, clean, cut, cut_left, dim, fpaint, head, ms, pad, plural, say, vlen, warn
from ..views.scenes import Scene, print_scene
from .tracer import merge_node


def report_python(t, root, cmd, failure, o):
    p = Project(root)
    known = {(fn.file.rel, fn.line): fn for fn in p.fns if fn.kind in ("func", "method")}
    for c, i in t.codes.items():  # Python before 3.11 doesn't record class names on methods
        if i and "." not in i[2] and (i[0], i[1]) in known:
            t.codes[c] = (i[0], i[1], known[(i[0], i[1])].title)
    flat, calls = {}, 0

    def collect(node):
        nonlocal calls
        todo = [node]
        while todo:
            n = todo.pop()
            todo += n.kids.values()
            if n.code:
                f = flat.setdefault(n.code, [0, 0.0])
                f[0] += n.count
                f[1] += n.own
                calls += n.count

    for s in t.threads:
        collect(s.root)
    say()
    say(
        accent("◆ What happened")
        + "  "
        + clean(cmd)
        + dim(
            "   %s · %s · %s"
            % (
                ms(t.total),
                plural(calls, "call"),
                "stopped by an error" if failure else plural(len(t.threads), "thread"),
            )
        )
    )
    if not calls:
        say(warn("\n  No code from this folder ran. Check that -C points at the project: ") + clean(root))
        return

    head("What ran, in order", "Indented = called by the line above. Order is first call. Color = file.")
    budget, deeper = [160 if not o.all else 10**9], []

    def show(node, prefix, depth, home, kids):
        for i, n in enumerate(kids):
            if budget[0] <= 0:
                if budget[0] == 0:
                    say(dim(prefix + "… more below (--all shows everything)"))
                budget[0] = -1
                return
            budget[0] -= 1
            rel, line, name = t.codes[n.code]
            last = i == len(kids) - 1
            what = clean(name)
            text = dim(prefix + ("└" if last else "├") + "─▶ ") + fpaint(rel, what)
            if n.count > 1:
                text += bold(" ×%s" % format(n.count, ","))
            if n.loops:
                text += dim(" ↻ calls itself")
            if rel != home and not name.startswith("loads "):
                text += dim("  %s:%d" % (clean(rel), line))
            inner = list(n.kids.values())
            if inner and depth >= o.depth:
                text += bold(" …")
                deeper.append(1)
            took = ms(n.total)
            gap = ui.WIDTH - vlen(text) - 22
            if gap < 1:
                text, gap = cut(text, ui.WIDTH - 23), 1
            heat = bar(n.total, t.total, 10)
            say(text + " " * gap + dim(pad(took, 9, right=True)) + " " + fpaint(rel, heat))
            if inner and depth < o.depth:
                show(n, prefix + ("   " if last else "│  ") + " ", depth + 1, rel, inner)

    merged_threads = OrderedDict()
    for s in t.threads:
        merged_threads.setdefault(re.sub(r"[-_]?\d+", "", re.sub(r"^Thread-\d+ \((.*)\)$", r"\1", s.name)), []).append(
            s
        )
    for name, group in merged_threads.items():
        if not any(s.root.kids for s in group):
            continue
        say()
        if name == "MainThread":
            say(bold("● main"))
        else:
            say(bold("● thread: " + clean(name)) + (bold(" ×%d" % len(group)) if len(group) > 1 else ""))
        root_kids = OrderedDict()
        for s in group:
            for c, n in s.root.kids.items():
                if c in root_kids:
                    merge_node(root_kids[c], n)
                else:
                    root_kids[c] = n
        show(None, "", 1, None, list(root_kids.values()))

    if deeper:
        say(dim("\n  … = there is more inside: add --depth %d" % (o.depth + 3)))

    head("Timeline", "When each file was busy, left to right. Taller = busier. Waiting counts as busy.")
    t.lanes.draw(t.total, clean)

    route = Counter({e: n for e, n in t.handoffs.items()})
    if route:
        busy = Counter()
        for (a, b), n in route.items():
            busy[a] += n
            busy[b] += n
        stops = [r_ for r_, _ in busy.most_common(14)]
        order = sorted(stops, key=lambda r_: t.lanes.first.get(r_, 0))
        nodes = OrderedDict((r_, (clean(r_), "#%d to run" % (i + 1), r_)) for i, r_ in enumerate(order))
        route = Counter({e: n for e, n in route.items() if e[0] in nodes and e[1] in nodes})
        print_scene(
            Scene("", nodes, route, {}),
            "The route it took",
            "Lines are calls that really happened, from one file into another.",
        )
        head("Handoffs", "How often one file called into another during this run.")
        rows = t.handoffs.most_common(12)
        lw = min(38, max(len(a) for (a, _), _ in rows))
        for (a, b), n in rows:
            say(
                "  "
                + fpaint(a, pad(cut_left(clean(a), lw), lw, right=True))
                + " "
                + fpaint(a, pad("━" * max(1, round(12 * n / rows[0][1])) + "▶", 14))
                + fpaint(b, clean(b))
                + dim("  ×%s" % format(n, ","))
            )

    slow = sorted(flat.items(), key=lambda kv: -kv[1][1])[:8]
    hotspots(
        [(t.codes[c][0], clean(t.codes[c][2]), t.codes[c][1], n, own) for c, (n, own) in slow],
        "Includes any library code it called, but not your other functions. Recording adds some time.",
    )

    hit = {(t.codes[c][0], t.codes[c][1]) for c in flat}
    touched = {r for r, _ in hit}
    coverage(p, {fn for k, fn in known.items() if k in hit}, touched)


def hotspots(rows, note):
    rows = [r for r in rows if r[4] > 0]
    if not rows:
        return
    head("Where the time went", note)
    w = min(44, max(len(r[1]) for r in rows))
    for rel, name, line, n, own in rows:
        count = "×%s" % format(n, ",") if n else ""
        say(
            "  "
            + fpaint(rel, pad(cut(name, w), w))
            + " "
            + pad(ms(own), 9, right=True)
            + " "
            + fpaint(rel, pad(bar(own, rows[0][4], 16), 17))
            + pad(count, 9)
            + dim("%s:%d" % (clean(rel), line))
        )


def coverage(p, ran, touched):
    head("What didn't run", "Functions in the files this run touched that were never called.")
    any_ = False
    for rel in sorted(touched):
        f = p.files.get(rel)
        fns = [fn for fn in f.fns if fn.kind in ("func", "method") and not fn.stub] if f else []
        idle = [fn for fn in fns if fn not in ran]
        if not fns:
            continue
        any_ = True
        done = len(fns) - len(idle)
        names = ", ".join(fn.title for fn in idle[:4]) + (" +%d" % (len(idle) - 4) if len(idle) > 4 else "")
        full = round(10 * done / len(fns))
        say(
            "  "
            + fpaint(rel, "■" * full)
            + dim("□" * (10 - full))
            + pad(" %d/%d" % (done, len(fns)), 9)
            + fpaint(rel, clean(rel))
            + (dim("  idle: " + names) if idle else "")
        )
    if not any_:
        say(dim("  Nothing to compare."))
    langs = {p.files[r].lang for r in touched if r in p.files}
    rest = [f for f in p.files.values() if f.rel not in touched and not f.test and f.lang in langs]
    if rest:
        say(
            dim(
                "  %s never loaded: %s%s"
                % (plural(len(rest), "file"), ", ".join(clean(f.rel) for f in rest[:4]), " …" if len(rest) > 4 else "")
            )
        )
    say()
