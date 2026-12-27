"""Go: what to add to each function and file."""

import re

from .insert import quote

LANG, END = "go", ""


def params(pieces):
    named = [p for p in pieces if re.match(r"\w+\s+\S", p) and not re.match(r"(chan|func|struct|interface|map)\b", p)]
    if not named:
        return []  # only types: func(int, string)
    return [
        (re.match(r"\w+", p).group(), "") for p in pieces if re.match(r"\w+", p) and re.match(r"\w+", p).group() != "_"
    ]


def skip(f, b):
    above = "\n".join(f.src.split("\n")[max(0, b.line - 6) : b.line - 1])
    return bool(re.search(r"//go:(nosplit|norace|systemstack|nowritebarrier)[^\n]*(\n//[^\n]*)*$", above))


def offset(b):
    return 0


def start(rel, b):
    names = [n for n, _ in b.params[:5]]
    return 'defer codemap_rec.In(%d, %s, %d, %s, "%s"%s)(); ' % (
        b.id,
        quote(rel, 400),
        b.line,
        quote(b.name, 120),
        ",".join(names),
        "".join(", " + n for n in names),
    )


def add_import(text, module):
    """On the same line as `package main`, so that no line moves."""
    clean = re.sub(r"/\*.*?\*/|//[^\n]*", lambda m: re.sub(r"[^\n]", " ", m.group()), text, flags=re.S)
    m = re.search(r"^[ \t]*package[ \t]+\w+", clean, re.M)
    return (
        text
        if not m
        else text[: m.end()]
        + '; import codemap_rec "%s/codemap_rec"' % module
        + (";" if clean[m.end() :].split("\n", 1)[0].strip() else "")
        + text[m.end() :]
    )
