"""`codemap trace node app.js`: runs a Node program with its built-in profiler and reports on it."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict

from ..project import Project
from ..settings import SKIP_DIRS
from ..ui import accent, bold, clean, dim, fpaint, head, ms, plural, say, warn
from ..views.scenes import merged
from ..views.text import fired, flow_tree
from .report import coverage, hotspots
from .tracer import Lanes

PRELOAD = """
process.on('SIGINT', () => { if (process.listenerCount('SIGINT') < 2) process.exit(130); });
process.on('SIGTERM', () => { if (process.listenerCount('SIGTERM') < 2) process.exit(143); });
"""


def run_node(root, argv, o):
    node = shutil.which("node")
    if not node:
        sys.exit("Node isn't installed, or isn't on your PATH.")
    if o.map:
        print(
            dim("For a map of a Node run, use: watch node ... You'll get the usual report here when this ends."),
            file=sys.stderr,
        )
    if o.live:
        print(dim("--live works for Python only. You'll get the full report when this ends."), file=sys.stderr)
    import signal
    from urllib.parse import unquote, urlparse

    with tempfile.TemporaryDirectory(prefix="codemap-") as tmp:
        pre = os.path.join(tmp, "stop.cjs")
        with open(pre, "w") as fh:
            fh.write(PRELOAD)
        prof, cov = os.path.join(tmp, "prof"), os.path.join(tmp, "cov")
        cmd = [node, "--require", pre, "--cpu-prof", "--cpu-prof-dir", prof, "--cpu-prof-interval", "200"] + argv
        began = time.perf_counter()
        child = subprocess.Popen(cmd, env=dict(os.environ, NODE_V8_COVERAGE=cov))
        old = signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C is for the app; we wait for it
        old_term = signal.signal(signal.SIGTERM, lambda *_: child.terminate())
        try:
            status = child.wait()
        finally:
            signal.signal(signal.SIGINT, old)
            signal.signal(signal.SIGTERM, old_term)
        total = time.perf_counter() - began
        load = lambda d: (
            [
                json.load(open(os.path.join(d, n), encoding="utf-8"))
                for n in sorted(os.listdir(d))
                if n.endswith((".json", ".cpuprofile"))
            ]
            if os.path.isdir(d)
            else []
        )
        profiles, covers = load(prof), load(cov)
    real = os.path.realpath(root) + os.sep
    seen = {}

    def rel_of(url):
        if url not in seen:
            seen[url] = None
            if url.startswith("file:"):
                path = unquote(urlparse(url).path)
                path = os.path.realpath(path[1:] if os.name == "nt" else path)
                if path.startswith(real):
                    rel = path[len(real) :].replace(os.sep, "/")
                    if not any(d in SKIP_DIRS for d in rel.split("/")[:-1]):
                        seen[url] = rel
        return seen[url]

    p = Project(root)
    spots = defaultdict(list)
    for fn in p.fns:
        if fn.kind != "class":
            spots[fn.file.rel].append(fn)

    def match(rel, off, name):
        """Which mapped function starts here? Node gives a position and sometimes a name."""
        name = name.split(".")[-1].split(" ")[-1]
        inside = [fn for fn in spots.get(rel, ()) if fn.kind != "module" and fn.a <= off < fn.b]
        if name:
            hits = [
                fn
                for fn in inside
                if fn.name == name or (fn.name == "constructor" and fn.owner and fn.owner.name == name)
            ]
        else:  # an unnamed callback passed straight to app.get(...), .on(...)
            hits = [fn for fn in inside if fn.kind == "trigger" and p.files[rel].br.around(off) == fn.a]
        return max(hits, key=lambda fn: fn.a) if hits else None

    def nameless(rel, off, name):
        inside = [fn for fn in spots.get(rel, ()) if fn.kind != "module" and fn.a <= off < fn.b]
        return clean(name) or "callback inside " + (
            max(inside, key=lambda fn: fn.a).title if inside else p.files[rel].base
        )

    ran, extra, touched = Counter(), Counter(), set()
    for c in covers:
        for script in c.get("result", ()):
            rel = rel_of(script["url"])
            if not rel or rel not in p.files:
                continue
            f = p.files[rel]
            for i, fun in enumerate(script["functions"]):
                r = fun["ranges"][0]
                if not r["count"]:
                    fn = match(rel, r["startOffset"], "") if not fun["functionName"] else None
                    if fn:
                        ran[fn] += 0  # an inline handler we now know didn't fire
                    continue
                if i == 0 and r["startOffset"] == 0 and not fun["functionName"]:
                    ran[f.module] += r["count"]
                    touched.add(rel)
                    continue
                line = f.line_at(r["startOffset"])
                fn = match(rel, r["startOffset"], fun["functionName"])
                if fn:
                    ran[fn] += r["count"]
                else:
                    extra[(rel, nameless(rel, r["startOffset"], fun["functionName"]), line)] += r["count"]
    say()
    say(
        accent("◆ What happened")
        + "  node "
        + clean(" ".join(argv))
        + dim("   %s · %s" % (ms(total), plural(sum(ran.values()) + sum(extra.values()), "call")))
    )
    if not touched:
        say(
            warn("\n  Nothing was recorded for this folder. ")
            + "The app may have been force-closed, or run compiled files (try pointing at the built .js)."
        )
        return status

    head("What ran", "Counts are exact totals for the whole run. The nesting comes from reading the source.")
    entry = next(
        (rel_of("file://" + os.path.realpath(a)) for a in argv if not a.startswith("-") and os.path.exists(a)), None
    )
    roots = ([p.files[entry].module] if entry in p.files else []) + [
        p.files[r].module for r in sorted(touched) if r != entry
    ]
    covered = set()
    for r in roots:
        kids = [k for k in merged(r.out) if fired(k[0], ran)]
        if r.file.rel != entry and (not kids or all(k[0] in covered for k in kids)):
            continue
        say()
        say(fpaint(r.file.rel, "● loads " + clean(r.file.rel), True))
        covered |= flow_tree(r, o.depth, ran, 160 if not o.all else 10**9)[0]
    loose = [fn for fn in ran if ran[fn] and fn not in covered and fn.kind != "module"]
    rest = [(fn.file.rel, fn.title, fn.line, ran[fn]) for fn in loose] + [
        (r, clean(n), l, c) for (r, n, l), c in extra.items()
    ]
    if rest:
        head("Also ran", "These ran too, but the source doesn't show plainly who called them (callbacks, events).")
        for rel, name, line, n in sorted(rest, key=lambda r: -r[3])[: 12 if not o.all else None]:
            say("  " + fpaint(rel, name) + bold(" ×%s" % format(n, ",")) + dim("  %s:%d" % (clean(rel), line)))
        if len(rest) > 12 and not o.all:
            say(dim("  + %d more (--all shows them)" % (len(rest) - 12)))

    lanes, own, length = Lanes(), defaultdict(float), 0.0
    for prof in profiles:
        nodes = {n["id"]: n for n in prof["nodes"]}
        up = {c: n["id"] for n in prof["nodes"] for c in n.get("children", ())}
        home = {}
        for i in nodes:
            j = i
            while j is not None and not rel_of(nodes[j]["callFrame"]["url"]):
                j = up.get(j)
            home[i] = j
        now = 0.0
        deltas = prof.get("timeDeltas", [])
        for k, s in enumerate(prof.get("samples", [])):
            nxt = now + max(0, deltas[k + 1] if k + 1 < len(deltas) else 0) / 1e6
            h = home.get(s)
            if h is not None:
                cf = nodes[h]["callFrame"]
                rel = rel_of(cf["url"])
                lanes.add(rel, now, nxt)
                own[(rel, cf["functionName"], cf["lineNumber"] + 1, cf["columnNumber"])] += nxt - now
            now = nxt
        length = max(length, now)
    if lanes.rows:
        head("Timeline", "When each file was using the CPU, left to right. Taller = busier.")
        lanes.draw(length, clean)
        rows = []
        for (rel, name, line, col), sec in sorted(own.items(), key=lambda kv: -kv[1])[:8]:
            f = p.files.get(rel)
            if f:
                f.line_at(0)
            fn = match(rel, f.starts[min(line, len(f.starts)) - 1] + col, name) if f else None
            title = (
                fn.title
                if fn
                else clean(name)
                or (
                    "loading " + clean(rel)
                    if line == 1 and not col
                    else nameless(rel, f.starts[line - 1] + col, "")
                    if f
                    else "callback"
                )
            )
            rows.append((rel, title, line, ran.get(fn, 0) if fn else 0, sec))
        hotspots(rows, "Includes any library code it called. Sampled, so very quick functions may be missing.")
    coverage(p, {fn for fn in ran if ran[fn]}, touched)
    return status
