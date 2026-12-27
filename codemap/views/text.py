"""The written views: summary, file tree, focus and flow."""

import os
import sys
from collections import Counter, OrderedDict

from .. import ui
from ..model import File
from ..paths import short_root
from ..settings import LANG_NAMES
from ..ui import (
    FILE_COLORS,
    accent,
    bar,
    bold,
    clean,
    cut,
    cut_left,
    dim,
    fan,
    fcolor,
    fpaint,
    head,
    pad,
    paint,
    plural,
    say,
    vlen,
    warn,
)
from ..window import me
from .find import pick
from .scenes import loops, merged, print_scene, scene_files


def tag(fn, home=None):
    """name + location, colored by file."""
    where = "" if home is fn.file else "  " + dim(cut_left(clean(fn.file.rel), 44) + ":%d" % fn.line)
    return fpaint(fn.file.rel, fn.title) + where


def draw_layers(p, files):
    s = scene_files(p, files, "")
    if not print_scene(
        s, "How the parts connect", "Follow a line down from a box to the things it uses. Each box has its own color."
    ):
        return
    base, weight = s.base, s.weight
    short = lambda n: clean(n[len(base) + 1 :] if base and n.startswith(base + "/") else n)
    top = weight.most_common(12)
    head("Busiest connections", "How many files on the left use something on the right.")
    lw = min(36, max(len(short(a)) for (a, _), _ in top))
    for (a, b), n in top:
        shaft = "━" * max(1, round(12 * n / top[0][1]))
        back = warn("  ⟲ both ways") if (b, a) in weight else ""
        say(
            "  "
            + fpaint(a, pad(cut_left(short(a), lw), lw, right=True))
            + " "
            + fpaint(a, pad(shaft + "▶", 14))
            + fpaint(b, cut_left(short(b), 36))
            + dim("  %d" % n)
            + back
        )


def view_map(p, o):
    files = [f for f in p.files.values() if o.tests or not f.test]
    tests = sum(f.test for f in p.files.values())
    nfn = sum(fn.kind in ("func", "method") for fn in p.fns)
    say()
    say(
        accent("◆ " + clean(os.path.basename(p.root) or p.root))
        + dim(
            "   %s · %s · %s%s"
            % (
                plural(len(p.files), "file"),
                plural(sum(f.loc for f in p.files.values()), "line"),
                plural(nfn, "function"),
                " · %s left out (--tests adds them)" % plural(tests, "test file") if tests and not o.tests else "",
            )
        )
    )
    langs = Counter()
    for f in p.files.values():
        langs[LANG_NAMES[os.path.splitext(f.rel)[1].lower()]] += f.loc
    total = sum(langs.values()) or 1
    strip_, legend = "", []
    for i, (name, n) in enumerate(langs.most_common(6)):
        c = "38;5;%d" % FILE_COLORS[i]
        strip_ += paint("━" * max(1, round(50 * n / total)), c)
        legend.append(paint("●", c) + " %s %d%%" % (name, round(100 * n / total)))
    say("  " + strip_)
    say("  " + "   ".join(legend))

    trig = [t for t in p.triggers if o.tests or not p.files[t[2]].test]
    if trig or p.commands:
        head("What sets it off", "The places where something outside the code makes it run.")
        groups = OrderedDict()
        for g, label, rel, line, fn in trig:
            groups.setdefault(g, []).append((label, rel, line, fn))
        icons = {"Main programs": "▶", "Web requests": "⇄", "Commands": "$", "Background jobs": "⟳", "Events": "⚡"}
        for g in ("Main programs", "Web requests", "Commands", "Background jobs", "Events"):
            items = groups.get(g, [])
            if not items:
                continue
            say("  " + bold("%s %s" % (icons[g], g)) + dim("  %d" % len(items)))
            w = min(38, max(len(i[0].split(" in ")[0]) for i in items[: o.limit]))
            for label, rel, line, fn in items[: o.limit]:
                does, loc = "", "%s:%d" % (clean(rel), line)
                if g == "Main programs" and " in " in label:
                    label = label.split(" in ")[0]
                if fn and fn.kind == "trigger":
                    kids = [x[0] for x in fn.out if x[2]]
                    does = " → " + fpaint(rel, kids[0].title) if kids else ""
                elif fn and fn.kind != "module" and g != "Main programs":
                    does = " → " + fpaint(rel, fn.title)
                left = "    " + pad(cut(label, w), w) + does
                say(left + "  " + dim(cut_left(loc, max(20, ui.WIDTH - vlen(left) - 2))))
            if len(items) > o.limit:
                say(dim("    + %d more (--all shows them)" % (len(items) - o.limit)))
        if p.commands:
            say("  " + bold("$ Set in config files") + dim("  %d" % len(p.commands)))
            w = min(28, max(len(c[1]) for c in p.commands[: o.limit]))
            for src, name, cmd in p.commands[: o.limit]:
                say("    " + pad(cut(clean(name), w), w) + "  " + clean(cmd) + dim("  " + clean(src)))
            if len(p.commands) > o.limit:
                say(dim("    + %d more (--all shows them)" % (len(p.commands) - o.limit)))

    draw_layers(p, files)

    keep = {f.rel for f in files}
    hubs = sorted(((sum(r in keep for r in f.inn), f) for f in files), key=lambda x: (-x[0], x[1].rel))
    hubs = [h for h in hubs if h[0] > 1][:8]
    if hubs:
        head("Files everything leans on", "Change these carefully: the number is how many files use them.")
        w = min(48, max(len(f.rel) for _, f in hubs))
        for n, f in hubs:
            say(
                "  "
                + fpaint(f.rel, pad(cut_left(clean(f.rel), w), w))
                + "  "
                + fpaint(f.rel, pad(bar(n, hubs[0][0], 24), 25))
                + "%d" % n
            )
    graph = {f.rel: [r for r in p.hard(f) if r in keep] for f in files}
    rings = [g for g in loops(list(graph), graph) if len(g) > 1]
    if rings:
        head("Loops", "Files that need each other in a circle, so they are hard to change one at a time.")
        for g in sorted(rings, key=len)[:5]:
            shown = " ⇄ ".join(fpaint(r, clean(r)) for r in sorted(g)[:3])
            say("  " + warn("⟲ ") + shown + (dim("  + %d more" % (len(g) - 3)) if len(g) > 3 else ""))
    if p.failed:
        say()
        say(warn("  Could not parse %s: %s" % (plural(len(p.failed), "file"), ", ".join(map(clean, p.failed[:4])))))
    start = next((t[4] for t in trig if t[4] and any(e[2] for e in t[4].out)), None)
    busy = hubs[0][1].rel if hubs else (files[0].rel if files else "")
    head("Look closer")
    where = "" if os.path.realpath(".") == p.root else " -C " + short_root(p.root)
    cmd = me()
    if start:
        name = start.where if start.kind in ("module", "trigger") else start.name
        say("  %s flow %s%s" % (cmd, name, where) + dim("   what it sets off"))
    say("  %s focus %s%s" % (cmd, clean(busy), where) + dim("   who uses it, what it uses"))
    say("  %s graph%s" % (cmd, where) + dim("   walk around this map with the arrow keys"))
    say("  %s explore%s" % (cmd, where) + dim("   browse as a list, with source"))
    say()


def view_files(p, o):
    head("File tree", "Start at an entry point; everything indented under a file is something it pulls in.")
    seen, shown, deeper = set(), 0, []

    def walk(rel, prefix, depth):
        kids = [
            r
            for r in sorted(p.files[rel].out, key=lambda r: (-len(p.files[r].out), r))
            if o.tests or not p.files[r].test
        ]
        for i, r in enumerate(kids):
            last = i == len(kids) - 1
            names = sorted(clean(n) for n in p.files[rel].out[r] if n != "*")
            note = (
                dim("  " + ", ".join(names[:4]) + (" +%d" % (len(names) - 4) if len(names) > 4 else ""))
                if names
                else ""
            )
            again = r in seen and any(x not in (rel,) for x in p.files[r].out)
            more = r not in seen and depth >= o.depth and p.files[r].out
            say(
                dim(prefix + ("└─ " if last else "├─ "))
                + fpaint(r, clean(r))
                + (dim(" ↑ see above") if again else bold(" …") if more else "")
                + note
            )
            if more:
                deeper.append(1)
            elif r not in seen:
                seen.add(r)
                walk(r, prefix + ("   " if last else "│  "), depth + 1)

    for rel in p.entries(o.tests):
        if rel in seen:
            continue
        if shown >= (999 if o.all else 6):
            left = [r for r in p.entries(o.tests) if r not in seen]
            say(dim("\n  + %d more starting points (--all shows them)" % len(left)))
            break
        shown += 1
        seen.add(rel)
        say()
        say(fpaint(rel, "● " + clean(rel), True))
        walk(rel, "", 1)
    if deeper:
        say(dim("\n  … = there is more inside: add --depth %d" % (o.depth + 3)))
    say()


def view_focus(p, o):
    it = pick(p, o.query)
    say()
    if isinstance(it, File):
        side = lambda d: [(clean(r), fpaint(r, clean(r))) for r in sorted(d, key=lambda r: (p.files[r].test, r))]
        say(dim("  used by" + " " * 20 + "→ this file →" + " " * 20 + "uses"))
        fan(
            side(it.inn),
            [
                clean(it.rel),
                "%s · %s"
                % (plural(it.loc, "line"), plural(sum(f.kind in ("func", "method") for f in it.fns), "function")),
            ],
            side(it.out),
            "38;5;%d" % fcolor(it.rel),
        )
        if it.external:
            say(dim("\n  From outside the project: ") + ", ".join(clean(k) for k, _ in it.external.most_common(12)))
        fns = [fn for fn in it.fns if fn.kind != "module" or fn.out]
        head("Inside " + clean(it.rel), "← calls coming in   → calls going out")
        top = max([len(f.inn) for f in fns] + [1])
        for fn in sorted(fns, key=lambda f: f.line):
            n_in, n_out = len(merged(fn.inn)), len(merged(fn.out))
            deep = "    " if fn.owner or fn.parent else "  "
            say(
                dim("%5d " % fn.line)
                + pad(deep + (bold(fn.title) if fn.kind == "class" else fpaint(it.rel, fn.title)), 46)
                + dim("← ")
                + pad(str(n_in), 4)
                + dim("→ ")
                + pad(str(n_out), 4)
                + fpaint(it.rel, bar(len(fn.inn), top, 12) if n_in else "")
            )
    else:

        def side(edges):
            short = lambda fn: "%s:%d" % (clean(fn.file.base), fn.line)
            return [
                (
                    "%s %s%s" % (e[0].title, short(e[0]), "" if e[2] else " ?"),
                    fpaint(e[0].file.rel, e[0].title) + ("" if e[2] else warn(" ?")) + dim(" " + short(e[0])),
                )
                for e in merged(edges)
            ]

        say(dim("  called by" + " " * 18 + "→ this function →" + " " * 18 + "calls"))
        fan(side(it.inn), [it.title, it.where], side(it.out), "38;5;%d" % fcolor(it.file.rel))
        note_guess(it.inn + it.out)
        head("Source")
        lines = it.file.src.split("\n")[it.line - 1 : it.end]
        for i, l in enumerate(lines[:30]):
            say(dim("%5d │ " % (it.line + i)) + clean(l.replace("\t", "    ")))
        if len(lines) > 30:
            say(dim("      │ … %d more lines" % (len(lines) - 30)))
    say()


def note_guess(edges):
    if any(not e[2] for e in edges):
        say(
            warn("  ?") + dim(" = best guess: matched by name only, because the source doesn't say which object it is.")
        )


def fired(fn, ran):
    """Did this run? A route with its own inline handler is counted directly. One that only names a
    shared handler can't be, so it counts as possible if that handler ran."""
    return ran.get(fn) or (fn.kind == "trigger" and fn not in ran and any(ran.get(x[0]) for x in fn.out))


def flow_tree(root, depth, ran=None, budget=400):
    """Yield the printed lines of everything `root` sets off. `ran` limits it to functions that really ran."""
    seen, guesses, left, deeper = {root}, [], [budget], []

    def walk(fn, prefix, d):
        kids = merged(fn.out)
        if ran is not None:
            kids = [k for k in kids if fired(k[0], ran)]
        for i, (to, line, sure, how, n) in enumerate(kids):
            if left[0] <= 0:
                if left[0] == 0:
                    say(dim(prefix + "… stopped here to keep this readable"))
                left[0] = -1
                return
            left[0] -= 1
            last = i == len(kids) - 1
            arm = {
                "passes": "┄┄▷ ",
                "sets up": "─⚡ ",
                "requests": "─⇄ ",
                "runs": "─$ ",
                "spawns": "─⟳ ",
                "messages": "─» ",
            }.get(how, "─▶ ")
            more = to in seen and to.out
            count = ran.get(to, 0) if ran is not None else n
            text = dim(prefix + ("└" if last else "├") + arm) + tag(to, fn.file)
            if count > 1:
                text += bold(" ×%s" % format(count, ","))
            if not sure:
                text += warn(" ?")
                guesses.append(1)
            if how == "passes":
                text += dim("  handed over to run later")
            elif how in ("requests", "runs"):
                text += dim("  by web request" if how == "requests" else "  started as its own program")
            elif how in ("spawns", "messages"):
                text += dim("  as a process of its own" if how == "spawns" else "  by sending it a message")
            if ran is not None and to.kind == "trigger" and to not in ran:
                text += dim("  may have fired: its handler ran")
            if to is fn:
                text += dim(" ↻ calls itself")
            elif more:
                text += dim(" ↑ shown above")
            elif d >= depth and to.out:
                text += bold(" …")
                deeper.append(1)
            say(text)
            if to not in seen and d < depth:
                seen.add(to)
                walk(to, prefix + ("   " if last else "│  ") + " ", d + 1)

    walk(root, "", 1)
    if deeper:
        say(dim("  … = there is more inside: add --depth %d" % (depth + 3)))
    return seen, bool(guesses)


def view_flow(p, o):
    if o.query:
        it = pick(p, o.query)
        roots = [it]
        if isinstance(it, File):
            roots = [f for f in it.fns if f.out and (f.kind in ("module", "trigger") or f.name == "main")]
            roots = roots or [f for f in it.fns if f.out and not any(x[0].file is it for x in f.inn)][:6] or [it.module]
    else:
        roots = [t[4] for t in p.triggers if t[4] and t[4].out and (o.tests or not p.files[t[2]].test)][:4]
        if not roots:  # a library: start from its busiest front doors
            free = [
                fn for fn in p.fns if fn.out and not fn.inn and fn.kind != "class" and (o.tests or not fn.file.test)
            ]
            roots = sorted(free, key=lambda fn: -len(merged(fn.out)))[:3]
        if not roots:
            sys.exit("I can't find any calls to follow here. Try: focus <file>")
    head("What it sets off", "Top to bottom, in the order the calls are written. Color = file.")
    guess = False
    for r in roots:
        if r.kind == "module" and not r.out and len(roots) > 1:
            continue
        say()
        say(fpaint(r.file.rel, "● " + r.title, True) + "  " + dim(r.where))
        if not r.out:
            say(dim("  Nothing else in this project that I can see."))
        guess = flow_tree(r, o.depth)[1] or guess
    say()
    if guess:
        note_guess([(0, 0, False, 0)])
    say()
