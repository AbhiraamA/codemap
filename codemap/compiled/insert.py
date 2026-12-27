"""Finds each function in a source file and adds a short piece of code to its start, without moving any line."""

import re
import zlib

from ..model import File
from ..readers.braces import BraceReader
from ..readers.syntax import Brackets, one_branch, strip

SECRET = re.compile(
    r"pass(word|wd|phrase)?$|passw|secret|token|api_?key|private_?key|credential|auth(orization)?$|cookie|session_?id",
    re.I,
)
HIDDEN = "\u2022\u2022\u2022"


class Body:
    """One function: where its body starts and ends in the text, and what it's given."""

    def __init__(self, fn, start, end, params, before):
        self.name, self.line, self.end_line = fn.title, fn.line, fn.end
        self.start, self.end, self.params, self.before = start, end, params, before
        self.id = 0


def read_text(path):
    """(text, encoding), so that a file can be written back exactly as it was read."""
    with open(path, "rb") as fh:
        raw = fh.read()
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1"


def split_top(code, text, a, b):
    """Splits code[a:b] at its top-level commas. Returns the matching pieces of `text`, trimmed."""
    out, deep, at = [], 0, a
    for i in range(a, b):
        c = code[i]
        if c in "([{<":
            deep += 1
        elif c in ")]}" or c == ">" and code[i - 1] not in "-=":
            deep -= 1
        elif c == "," and deep <= 0:
            out.append(text[at:i].strip())
            at = i + 1
    out.append(text[at:b].strip())
    return [x for x in out if x]


def angle_end(code, i):
    """The end of <...> starting at i, not fooled by -> or =>."""
    deep = 0
    while i < len(code):
        if code[i] == "<":
            deep += 1
        elif code[i] == ">" and code[i - 1] not in "-=":
            deep -= 1
            if not deep:
                return i + 1
        elif code[i] in "{;":
            return i
        i += 1
    return i


def in_directive(text, at):
    """Is this inside a #define? Its lines can end with a backslash."""
    s = text.rfind("\n", 0, at) + 1
    while s > 1 and text[: s - 1].rstrip("\r").endswith("\\"):
        s = text.rfind("\n", 0, s - 1) + 1
    return text[s:at].lstrip().startswith("#")


def find_bodies(rel, lang, text, params_of):
    """Every function in the file that has a body, in order."""
    f = File(rel, lang, text)
    f.text, f.code = strip(text, lang)
    if lang == "c":
        f.code = one_branch(f.code)
    f.br = Brackets(f.code)
    f.heads, f.types = set(), set()
    BraceReader.__new__(BraceReader).define(f)
    opens = {b: a for a, b in f.br.close.items()}
    out = []
    for fn in f.fns:
        if fn.kind not in ("func", "method"):
            continue
        end = fn.b - 1
        start = opens.get(end)
        if start is None or f.code[start : start + 1] != "{" or f.code[end : end + 1] != "}":
            continue  # one-line forms, or something we read wrong
        if lang == "c" and in_directive(text, start):
            continue
        i = f.code.find(fn.name, fn.a) + len(fn.name)
        while i < start and f.code[i] in " \t\r\n":
            i += 1
        if f.code[i : i + 1] == "<":
            i = angle_end(f.code, i)
        elif f.code[i : i + 1] == "[":
            i = f.br.close.get(i, i) + 1
        i = f.code.find("(", i, start)
        if i < 0:
            continue
        params = params_of(split_top(f.code, f.text, i + 1, f.br.close[i]))
        head = max(f.code.rfind(c, 0, fn.a) for c in ";{}")
        out.append(Body(fn, start + 1, end, params, f.code[head + 1 : fn.a]))
        out[-1].head = f.text[i:start]  # parameters and return type
        out[-1].code = f.code[start + 1 : end]
    out.sort(key=lambda b: b.start)
    return f, out


class Inserter:
    """Rewrites files for one copy, and remembers which function each number stands for."""

    def __init__(self):
        self.used, self.places = {}, {}  # number -> function;  file -> [(line, last line, name)]

    def number(self, rel, b):
        n = zlib.crc32(("%s:%d:%s" % (rel, b.line, b.name)).encode()) & 0x7FFFFFFF
        while self.used.get(n, (rel, b.line, b.name)) != (rel, b.line, b.name):
            n = (n + 1) & 0x7FFFFFFF
        self.used[n] = (rel, b.line, b.name)
        return n

    def rewrite(self, language, rel, text, leave=()):
        """The file with recording added. `leave` holds the lines of functions to leave alone.
        A line below zero means: record it, but don't look at what it's given."""
        if hasattr(language, "find"):
            f, bodies = language.find(rel, text)
        else:
            f, bodies = find_bodies(rel, language.LANG, text, language.params)
        puts, places = [], []
        for b in bodies:
            if b.line in leave or language.skip(f, b):
                continue
            b.id = self.number(rel, b)
            if hasattr(language, "pieces"):
                b.plain = -b.line in leave
                puts += language.pieces(rel, b)
            else:
                puts.append((b.start + language.offset(b), 0, language.start(rel, b)))
                closing = getattr(b, "closing", language.END)
                if closing:
                    puts.append((b.end, 0, closing))
            places.append((b.line, b.end_line, b.name))
        self.places[rel] = places
        puts.sort(key=lambda p: p[:2])
        out, at = [], 0
        for i, _, words in puts:
            out += [text[at:i], words]
            at = i
        out.append(text[at:])
        return "".join(out)


def quote(s, most=60):
    """A string literal that means the same in C, C++, Rust, Go and Java."""
    s = re.sub(r"\s+", " ", s)
    s = s if len(s) <= most else s[: most - 1] + "\u2026"
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
