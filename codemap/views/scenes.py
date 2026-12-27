"""Decides what goes on a map: which boxes, which links, and what each box opens into."""

import os
import re
from collections import Counter, OrderedDict, defaultdict

from .. import ui
from ..model import File
from ..settings import SIDE_DIRS
from ..ui import clean, dim, head, paint, plural, say
from .diagram import Diagram


def loops(nodes, edges):
    """Groups of nodes that depend on each other in a circle (Tarjan, without recursion)."""
    index, low, on, stack, out, n = {}, {}, set(), [], [], 0
    for start in nodes:
        if start in index:
            continue
        work = [(start, iter(edges.get(start, ())))]
        index[start] = low[start] = n
        n += 1
        stack.append(start)
        on.add(start)
        while work:
            v, it = work[-1]
            for w in it:
                if w not in index:
                    index[w] = low[w] = n
                    n += 1
                    stack.append(w)
                    on.add(w)
                    work.append((w, iter(edges.get(w, ()))))
                    break
                if w in on:
                    low[v] = min(low[v], index[w])
            else:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[v])
                if low[v] == index[v]:
                    group = []
                    while True:
                        w = stack.pop()
                        on.discard(w)
                        group.append(w)
                        if w == v:
                            break
                    out.append(group)
    return out


def parts_of(files, most=14):
    """Pick up to 14 groups that describe the project: files if it is small, folders if not."""
    if len(files) <= most:
        return {f.rel: f.rel for f in files}
    groups, depth, done = defaultdict(list), {}, set()
    for f in files:
        g = f.dir.split("/")[0] if f.dir else f.rel
        groups[g].append(f)
        depth[g] = 1
    if len(groups) > most:  # many loose files at the top: keep the best-connected
        keep = sorted(
            groups,
            key=lambda g: (g not in {f.rel for f in files}, sum(len(f.inn) + len(f.out) for f in groups[g])),
            reverse=True,
        )[:most]
        groups = {g: groups[g] for g in keep}
    while len(groups) < most:
        todo = [g for g in groups if g not in done and len(groups[g]) > max(2, len(files) * 0.1)]
        if not todo:
            break
        big = max(todo, key=lambda g: len(groups[g]))
        d, split, rest = depth[big], defaultdict(list), []
        if big.rsplit("/", 1)[-1].lower() in SIDE_DIRS and len(groups) > 1:
            done.add(big)  # thirty separate examples would drown out the project
            continue
        for f in groups[big]:
            parts = f.dir.split("/")
            (split["/".join(parts[: d + 1])] if len(parts) > d else rest).append(f)
        if not split and len(groups) + len(rest) - 1 <= min(most, 12):
            for f in rest:  # a small flat folder: show its files
                split[f.rel] = [f]
            rest = []
        if len(split) == 1 and len(rest) <= 4 and len(groups) + len(rest) <= most:
            for f in rest:  # src/app.py beside src/lib/: show both
                split[f.rel], rest = [f], [x for x in rest if x is not f]
        room = most - len(groups) + (0 if rest else 1)
        order = sorted(split, key=lambda k: -len(split[k]))
        if len(order) > room:
            order = order[: max(0, most - len(groups))]
        if not order:
            done.add(big)
            continue
        left = rest + [f for k in split if k not in order for f in split[k]]
        del groups[big]
        for k in order:
            groups[k], depth[k] = split[k], d + 1
        if left:
            groups[big] = left
            done.add(big)
    return {f.rel: g for g, fs in groups.items() for f in fs}


def common_folder(files):
    dirs = [f.dir.split("/") for f in files]
    out = []
    for level in zip(*dirs) if all(f.dir for f in files) else ():
        if len(set(level)) > 1:
            break
        out.append(level[0])
    return "/".join(out)


def strongest(names, weight, per=1.5):
    """Too many lines and nobody can follow any of them. Keep each box's strongest link, then the
    heaviest of the rest."""
    limit, keep = max(len(names) + 3, int(per * len(names))), []
    ranked = sorted(weight, key=lambda e: (-weight[e], str(e)))
    for n in names:
        for side in (0, 1):
            top = next((e for e in ranked if e[side] == n), None)
            if top and top not in keep:
                keep.append(top)
    for e in ranked:
        if len(keep) >= limit:
            break
        if e not in keep:
            keep.append(e)
    return sorted(keep, key=lambda e: (names.index(e[0]), names.index(e[1])))


class Scene:
    """One map: its boxes, every link between them, and what each box opens into."""

    def __init__(self, title, nodes, weight, opens, alone=(), unit="file"):
        self.title, self.nodes, self.weight, self.opens = title, nodes, weight, opens
        self.alone, self.unit = list(alone), unit

    def draw(self, width):
        names, best = list(self.nodes), None
        tries = [
            (per, title, pack)
            for per, title in ((1.5, 28), (1.5, 22), (1.2, 22), (1.0, 18), (0.7, 14))
            for pack in (1.0, 0.8, 0.6, 0.45)
        ]
        for per, title, pack in tries:  # first one that fits the window
            d = Diagram(self.nodes, strongest(names, self.weight, per), width, title, pack)
            if best is None or d.width < best.width:
                best = d
            if d.width <= width:
                break
        return best


def link_weights(files, part):
    weight = Counter()
    for f in files:
        for rel in f.out:
            if rel in part and part[rel] != part[f.rel]:
                weight[(part[f.rel], part[rel])] += 1
    return weight


def scene_files(p, files, title):
    """A map of folders and files."""
    part = parts_of(files)
    weight = link_weights([f for f in files if f.rel in part], part)
    if not weight or len(set(part.values())) < 3 < len(files):
        busiest = sorted(files, key=lambda f: -len(f.inn) - len(f.out))[:14]  # one flat folder
        flat = {f.rel: f.rel for f in busiest}
        if len(link_weights(busiest, flat)) > len(weight):
            part, weight = flat, link_weights(busiest, flat)
    inside = defaultdict(list)
    for f in files:
        if f.rel in part:
            inside[part[f.rel]].append(f)
    linked = {n for e in weight for n in e}
    base = common_folder([f for n in linked or inside for f in inside[n]])
    nodes, opens = OrderedDict(), {}
    for n in sorted(inside, key=lambda n: (-len(inside[n]), n)):
        if n not in linked and linked:
            continue
        name = n[len(base) + 1 :] if base and n.startswith(base + "/") else n
        if n in p.files:
            nodes[n] = (clean(name), plural(p.files[n].loc, "line"), n)
            opens[n] = p.files[n]
        else:
            other = any(k.startswith(n + "/") for k in inside)
            nodes[n] = (clean(name) + "/", plural(len(inside[n]), "other file" if other else "file"), n)
            opens[n] = (n, inside[n])
    s = Scene(title, nodes, weight, opens, sorted(n for n in inside if n not in nodes))
    s.base = base
    return s


def fn_node(fn, home=None):
    title = fn.title
    if fn.owner and fn.name not in ("__init__", "constructor", "__call__"):
        title = clean(fn.name) + "()"  # the class is on the line below, if there's room
    elif fn.kind == "module":
        title = clean(fn.file.base)
    note = "line %d" % fn.line if home is fn.file else "%s:%d" % (clean(fn.file.base), fn.line)
    return (title, "top level" if fn.kind == "module" else note, fn.file.rel)


def scene_calls(p, fn, most=13):
    """One function: who calls it, and what it sets off."""
    nodes, weight, todo = OrderedDict([(fn, fn_node(fn))]), Counter(), [fn]
    callers = [e[0] for e in merged(fn.inn) if e[0] is not fn]
    callers.sort(key=lambda c: (c.file.test, not c.out))
    for c in callers[:4]:
        nodes[c] = fn_node(c)
    while todo and len(nodes) < most:
        for to, *_ in merged(todo.pop(0).out):
            if to not in nodes and len(nodes) < most:
                nodes[to] = fn_node(to)
                todo.append(to)
    for a in nodes:
        for to, line, sure, how, n in merged(a.out):
            if to in nodes and to is not a:
                weight[(a, to)] += n
    return Scene("%s   %s" % (fn.title, fn.where), nodes, weight, {n: n for n in nodes}, unit="call")


def scene_inside(p, f, most=14):
    """One file: its functions, how they call each other, and the files around it."""
    fns = [fn for fn in f.fns if fn.kind != "class" and (fn.out or fn.inn)]
    fns.sort(key=lambda fn: -len(merged(fn.inn)) - len(merged(fn.out)))
    keep = sorted(fns[: most - 4], key=lambda fn: fn.line)
    nodes, weight, around = OrderedDict((fn, fn_node(fn, f)) for fn in keep), Counter(), Counter()
    for fn in keep:
        for to, line, sure, how, n in merged(fn.out):
            if to in nodes and to is not fn:
                weight[(fn, to)] += n
            elif to.file is not f:
                around[to.file] += n
        for a, line, sure, how, n in merged(fn.inn):
            if a.file is not f:
                around[a.file] += n
    for g in sorted(around, key=lambda g: (g.test, -around[g]))[:4]:
        plain = re.match(r"(index|main|mod|lib|__init__)\.", g.base)  # say which index.js
        nodes[g] = (clean("/".join(g.rel.split("/")[-2:]) if plain else g.base), "another file", g.rel)
        for fn in keep:
            n_out = sum(e[4] for e in merged(fn.out) if e[0].file is g)
            n_in = sum(e[4] for e in merged(fn.inn) if e[0].file is g)
            if n_out:
                weight[(fn, g)] += n_out
            if n_in:
                weight[(g, fn)] += n_in
    linked = {n for e in weight for n in e}
    shown = OrderedDict((n, v) for n, v in nodes.items() if n in linked)
    return Scene(
        "Inside " + clean(f.rel),
        shown,
        weight,
        {n: n for n in shown},
        [fn.title for fn in f.fns if fn.kind in ("func", "method") and fn not in shown],
        "call",
    )


def scene_functions(files, title, most=14):
    """Files that don't use each other, or only one file: map the functions instead."""
    fns = [fn for f in files for fn in f.fns if fn.kind != "class"]
    fns = sorted(
        (fn for fn in fns if any(e[0] is not fn for e in fn.out + fn.inn)),
        key=lambda fn: -len(merged(fn.inn)) - len(merged(fn.out)),
    )[:most]
    fns.sort(key=lambda fn: (fn.file.rel, fn.line))
    nodes, weight = OrderedDict((fn, fn_node(fn)) for fn in fns), Counter()
    for a in fns:
        for to, line, sure, how, n in merged(a.out):
            if to in nodes and to is not a:
                weight[(a, to)] += n
    linked = {n for e in weight for n in e}
    nodes = OrderedDict((n, v) for n, v in nodes.items() if n in linked)
    return Scene(title, nodes, weight, {n: n for n in nodes}, unit="call")


def scene_for(p, it, o):
    if it is None or isinstance(it, tuple):
        files = it[1] if it else [f for f in p.files.values() if o.tests or not f.test]
        title = clean(it[0]) + "/" if it else clean(os.path.basename(p.root))
        s = scene_files(p, files, title)
        return s if s.weight else scene_functions(files, title)
    if isinstance(it, File):
        return scene_inside(p, it)
    return scene_calls(p, it)


def print_scene(s, title, note, extra=True):
    if not s.nodes or not s.weight:
        return None
    d = s.draw(ui.WIDTH - 3)
    head(title, note)
    if getattr(s, "base", ""):
        say(dim("   All of these are inside %s/" % clean(s.base)))
    d.show()
    hidden = len(s.weight) - len(set(d.links))
    if hidden > 0:
        say(
            dim(
                "  Showing the %d strongest of %d links, so the lines stay readable."
                % (len(set(d.links)), len(s.weight))
            )
        )
    if any(net[1] for net in d.nets):
        say("  " + paint("▲", "38;5;203") + dim(" = points back up: these need each other in a loop."))
    if s.alone and extra:
        say(
            dim(
                "  Not linked to the rest: "
                + ", ".join(map(clean, s.alone[:8]))
                + (" and %d more" % (len(s.alone) - 8) if len(s.alone) > 8 else "")
            )
        )
    return d


def merged(edges):
    """Combine repeat links to the same function."""
    out = OrderedDict()
    for fn, line, sure, how in edges:
        k = (id(fn), how)
        if k in out:
            out[k][4] += 1
            out[k][2] = out[k][2] or sure
        else:
            out[k] = [fn, line, sure, how, 1]
    return list(out.values())
