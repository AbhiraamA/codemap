"""Turns what someone typed (a file, a function, file:line) into the thing they meant."""

import os
import re
import sys

from ..paths import norm
from ..ui import clean, dim, say


def find(p, query):
    """Match a file path, a function name, Class.method, or file:line."""
    q = query.strip().rstrip("()").replace("\\", "/")
    if re.match(r"^[\w~]+(::|#)[\w~:]+$", q):  # Shop::open, the way C++ and Rust write it
        q = re.sub(r"::|#", ".", q)
    m = re.match(r"^(.*):(\d+)$", q)
    if m:
        rel = find_file(p, m.group(1))
        if rel:
            line = int(m.group(2))
            inside = [fn for fn in p.files[rel].fns if fn.line <= line <= fn.end and fn.kind != "class"]
            if inside:
                return [min(inside, key=lambda fn: (fn.end - fn.line, fn.kind == "module"))]
    rel = find_file(p, q)
    if rel:
        return [p.files[rel]]
    hits = [
        fn
        for fn in p.fns
        if fn.kind != "module"
        and (fn.name == q or fn.title.rstrip("()") == q or (fn.kind == "trigger" and q in fn.name))
    ]
    if not hits:
        low = q.lower()
        hits = [fn for fn in p.fns if fn.kind != "module" and low in fn.title.lower()]
    hits.sort(key=lambda fn: (fn.file.test, -len(fn.inn) - len(fn.out)))
    return hits


def find_file(p, q):
    q = norm(q)
    if q in p.files:
        return q
    ends = [r for r in p.files if r.endswith("/" + q) or r.rsplit("/", 1)[-1] == q]
    if not ends and "." not in q:
        ends = [r for r in p.files if os.path.splitext(r)[0] == q or os.path.splitext(r)[0].endswith("/" + q)]
        if any(fn.name == q for fn in p.fns):
            return None
    return min(ends, key=lambda r: (p.files[r].test, r.count("/"), r)) if ends else None


def pick(p, query, want_fn=False):
    if not query:
        sys.exit("Tell me which one: a file, a function name, or file:line.")
    hits = find(p, query)
    if not hits:
        import difflib

        names = {fn.name for fn in p.fns} | set(p.files)
        near = difflib.get_close_matches(query, names, 5, 0.5)
        sys.exit(
            "Nothing here is called '%s'.%s" % (clean(query), "  Close: " + ", ".join(map(clean, near)) if near else "")
        )
    hit = hits[0]
    if len(hits) > 1:
        rest = ", ".join(h.where for h in hits[1:5])
        say(
            dim(
                "  %d matches for '%s'. Showing %s. Others: %s%s"
                % (len(hits), clean(query), hit.where, rest, " …" if len(hits) > 5 else "")
            )
        )
    return hit
