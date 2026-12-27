"""Rust: what to add to each function and crate."""

import os
import re

from .insert import HIDDEN, SECRET, quote

LANG, END = "rs", ""


def params(pieces):
    out = []
    for p in pieces:
        m = re.match(r"(?:#\[[^\]]*\]\s*)*(?:mut\s+)?(\w+)\s*:\s*(.+)$", p, re.S)
        if m and m.group(1) not in ("self", "_"):
            out.append((m.group(1), m.group(2)))
    return out


def skip(f, b):
    if re.search(r"\bconst\b(?!\s*\w+\s*:)", b.before.rsplit("]", 1)[-1]) or "naked" in b.before:
        return True
    if not hasattr(f, "macros"):
        f.macros = [
            (m.start(), f.br.close.get(m.end() - 1, m.end()))
            for m in re.finditer(r"\b(?:macro_rules!\s*\w+|quote(?:_spanned)?!|cfg_if!|lazy_static!)\s*[({]", f.code)
        ]
    return any(x < b.start < y for x, y in f.macros)


def offset(b):
    m = re.match(r"(?:\s*#!\[[^\]]*\])+", b.code)  # settings for the function have to stay first
    return m.end() if m else 0


def start(rel, b):
    shown = "".join(
        '_a.add("%s", "%s".into());' % (n, HIDDEN)
        if SECRET.search(n)
        else '_a.add("%s", (&&::codemap_rec::Show(&%s)).text(%s));' % (n, n, quote(t, 40))
        for n, t in b.params[:5]
    )
    site = "{ static S: ::codemap_rec::Site = ::codemap_rec::Site::new(%d, %d, %s, %s); &S }" % (
        b.id,
        b.line,
        quote(rel, 400),
        quote(b.name, 120),
    )
    look = (
        "|_a| { #[allow(unused_imports)] use ::codemap_rec::{Items as _, Printable as _, Unprintable as _}; %s }"
        % shown
    )
    if is_async(b):
        gives = re.search(r"\)\s*->\s*(.*?)\s*(?:\bwhere\b.*)?$", b.head, re.S)
        gives = gives.group(1) if gives else "()"
        hint = (
            ""
            if "impl " in gives
            else "if false { return ::codemap_rec::never::<%s>(); } " % re.sub(r"\s+", " ", gives)
        )
        b.closing = " }).await "
        return (
            "let _codemap_site: &'static ::codemap_rec::Site = %s; let _codemap_given = ::codemap_rec::given(_codemap_site, %s); ::codemap_rec::Follow::new(_codemap_site, _codemap_given, async move { %s"
            % (site, look, hint)
        )
    return "let _codemap_now = ::codemap_rec::Now::new(%s, %s); " % (site, look)


def is_async(b):
    return bool(re.search(r"\basync\b", b.before))


RECORDER_TOML = (
    '[package]\nname = "codemap_rec"\nversion = "0.0.0"\nedition = "2021"\n\n[lib]\npath = "lib.rs"\n\n[workspace]\n'
)
WRAPPER = '#!/bin/sh\n# Runs the real compiler, but never stops a build over a warning about the code codemap added.\nexec "$@" --cap-lints warn\n'


def crate_of(rel, tomls):
    """The folder of the crate this file belongs to: the nearest one above it with a Cargo.toml that has a [package]."""
    d = rel
    while "/" in d:
        d = d.rsplit("/", 1)[0]
        if "[package]" in tomls.get(d, ""):
            return d
    return "" if "[package]" in tomls.get("", "") else None


def usable(rel, tomls, roots):
    """Can this file's crate take the recorder?"""
    d = crate_of(rel, tomls)
    name = rel[len(d) + 1 if d else 0 :] if d is not None else ""
    if d is None or name == "build.rs" or re.search(r"^\s*proc-macro\s*=\s*true", tomls[d], re.M):
        return False
    return not any(
        re.search(r"^\s*#!\[no_std\]", text, re.M) for root, text in roots.items() if crate_of(root, tomls) == d
    )


def is_root(rel, tomls):
    """Is this the first file of a crate: main.rs, lib.rs, a program in src/bin, a test or an example?"""
    d = crate_of(rel, tomls)
    if d is None:
        return False
    name = rel[len(d) + 1 if d else 0 :]
    return bool(
        re.match(
            r"(src/(main|lib)\.rs|src/bin/([^/]+\.rs|[^/]+/main\.rs)|(tests|examples|benches)/([^/]+\.rs|[^/]+/main\.rs))$",
            name,
        )
        or re.search(r'^\s*path\s*=\s*"(?:\./)?%s"' % re.escape(name), tomls[d], re.M)
    )


def root_end(rel, text, toml, own_allocator):
    """What goes at the very end of a crate's first file."""
    old = not re.search(r"^\s*edition(?:\.workspace)?\s*=", toml, re.M) or re.search(
        r'^\s*edition\s*=\s*"2015"', toml, re.M
    )
    runs = re.search(r"\bfn\s+main\s*\(", text)
    return (
        ("" if not old else "\nextern crate codemap_rec;")
        + (
            "\n#[global_allocator] static CODEMAP_COUNTS_MEMORY: ::codemap_rec::Counting = ::codemap_rec::Counting;"
            if runs and not own_allocator
            else ""
        )
        + "\n"
    )


def add_dependency(toml, folder):
    return toml.rstrip("\n") + '\n\n[dependencies.codemap_rec]\npath = "%s"\n' % folder.replace(os.sep, "/")


def add_speed(toml):
    """Your code is built the way it always is, but the recorder is always optimized: it runs on every call."""
    return (
        toml.rstrip("\n")
        + "\n\n[profile.dev.package.codemap_rec]\nopt-level = 3\ndebug-assertions = false\noverflow-checks = false\n"
    )


def is_top(d, tomls):
    """Is this the Cargo.toml that settings for the whole build go in?"""
    ups = ["/".join(d.split("/")[:i]) for i in range(len(d.split("/")))] if d else []
    return "[workspace]" in tomls[d] or not any("[workspace]" in tomls.get(u, "") for u in ups)
