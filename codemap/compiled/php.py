"""PHP isn't built, so there's no copy of the project: only of its .php files, which PHP is handed as it asks for them."""

import re

LANG, END = "php", ""


def params(pieces):
    return []


def skip(f, b):
    return bool(re.search(r"\byield\b", b.code))  # these pause halfway, which would mix up who called what


def offset(b):
    return 0


def start(rel, b):
    q = lambda s: "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"
    return "$codemap__now=\\CodemapRecorder::in(%d,%s,%d,%s,get_defined_vars()); " % (b.id, q(rel), b.line, q(b.name))


def without_shebang(text):
    """`#!/usr/bin/env php` is only allowed in the first file PHP opens. Moves `<?php` up onto that line, so no line moves."""
    m = re.match(r"#![^\n]*\n<\?php\b", text)
    return "<?php\n     " + text[m.end() :] if m else text
