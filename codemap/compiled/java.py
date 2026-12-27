"""Java: what to add to each method."""

import re

from .insert import quote

LANG, END = "java", "} "


def params(pieces):
    out = []
    for p in pieces:
        p = re.sub(r"@[\w.]+(?:\s*\([^()]*\))?\s*|\bfinal\s+", "", p)
        m = re.match(r"(.+?[\s>\].])(\w+)\s*(?:\[\s*\]\s*)*$", p, re.S)
        if m and m.group(2) not in ("this", "_"):
            out.append((m.group(2), m.group(1).strip()))
    return out


def skip(f, b):
    return False


def offset(b):
    """A constructor has to call super(...) or this(...) before anything else."""
    m = re.match(r"\s*(?:<[^>]*>\s*)?(?:[\w.]+\.)?(?:super|this)\s*\(", b.code)
    if not m:
        return 0
    deep, i = 1, m.end()
    while i < len(b.code) and deep:
        deep += {"(": 1, ")": -1}.get(b.code[i], 0)
        i += 1
    return b.code.find(";", i) + 1


def start(rel, b):
    names = [n for n, _ in b.params[:5]]
    return 'try (codemaprec.JavaRecorder codemapNow = codemaprec.JavaRecorder.in(%d, %s, %d, %s, "%s"%s)) { ' % (
        b.id,
        quote(rel, 400),
        b.line,
        quote(b.name, 120),
        ",".join(names),
        "".join(", (Object) " + n for n in names),
    )


WRAPPER = """#!/bin/sh
# Stands in for javac while codemap builds the temporary copy: the same compiler, with the recorder included.
for a in "$@"; do case "$a" in *.java|@*) exec "%s" "$@" "%s" ;; esac; done
exec "%s" "$@"
"""
