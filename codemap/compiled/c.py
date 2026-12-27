"""C and C++: what to add to each function, and the compiler settings that go with it."""

import os
import re
import shutil
import subprocess
import sys

from .insert import HIDDEN, SECRET, quote

LANG, END = "c", ""
EXTS = (".c", ".cc", ".cpp", ".cxx")
COMPILERS = ("cc", "gcc", "clang", "c++", "g++", "clang++")
PLAIN = set(
    "const volatile struct union enum class typename unsigned signed register restrict __restrict __restrict__ inline "
    "int char short long float double bool _Bool void auto size_t".split()
)


def params(pieces):
    out = []
    for p in pieces:
        p = re.sub(r"\s*=(?!=).*$", "", re.sub(r"\[\[.*?\]\]|__attribute__\s*\(\(.*?\)\)", "", p), flags=re.S).strip()
        m = re.search(r"\(\s*[*&^]+\s*(?:const\s+)?(\w+)\s*(?:\[[^\]]*\])?\)\s*\(", p)  # int (*callback)(int)
        if m:
            out.append((m.group(1), "function"))
            continue
        m = re.match(r"(.*?[\s*&>])(\w+)\s*((?:\[[^\]]*\]\s*)*)$", p, re.S)
        if not m or m.group(2) in PLAIN or "..." in p or re.search(r"\bregister\b|::\s*$", m.group(1)):
            continue
        if not re.search(r"\w", re.sub(r"\b(const|volatile|struct|union|enum|class|typename)\b", "", m.group(1))):
            continue  # `const Shop &`: a type without a name
        out.append((m.group(2), re.sub(r"\s*([*&]+)$", r" \1", m.group(1).strip()) + ("*" if m.group(3) else "")))
    return out


def skip(f, b):
    return bool(
        re.search(
            r"\b(constexpr|consteval|naked|__asm__|asm|no_instrument_function|ifunc|constructor)\b", b.before + b.head
        )
        or re.search(r"\bco_(await|yield|return)\b", b.code)
    )


def offset(b):
    return 0


def start(rel, b):
    shown = "".join(
        'cm_arg("%s",0,0,"%s");' % (n, HIDDEN) if SECRET.search(n) else 'CM_SHOW("%s",%s,%s);' % (n, n, quote(t, 40))
        for n, t in b.params[:5]
        if t != "function"
    )
    return "CM_ENTER(%d,%d,%s,%s) CM_ARGS(%s) " % (b.id, b.line, quote(rel, 400), quote(b.name, 120), shown)


WRAPPER = """#!/bin/sh
# Stands in for %(name)s while codemap builds the temporary copy: the same compiler, with recording switched on.
link=1 asm= src=
for a in "$@"; do
  case "$a" in
    -c|-S|-E|-M|-MM|-fsyntax-only) link= ;;
    --version|-v|-V|-\\#\\#\\#|-dump*|-print*|--print*|-qversion|--help*) exec "%(real)s" "$@" ;;
    -xassembler*|assembler*|*.s|*.S|*.asm|*.sx) asm=1 ;;
    *.c|*.cc|*.cpp|*.cxx|*.C|*.c++|c|c++|-xc|-xc++|-) src=1 ;;
  esac
done
[ $# = 0 ] && exec "%(real)s"
[ -n "$asm" ] && [ -z "$src" ] && [ -z "$link" ] && exec "%(real)s" "$@"
[ -n "$src" ] && [ -z "$asm" ] && set -- -include "%(header)s" "$@"
[ -n "$link" ] && set -- "$@" -x none "%(recorder)s" -lpthread
exec "%(real)s" "$@" -g -fno-omit-frame-pointer -w %(checks)s
"""


def works(compiler, flags, folder):
    """Can this compiler really build and run a program with these checks? Asking it is the only sure way."""
    src, exe = os.path.join(folder, "try.c"), os.path.join(folder, "try.out")
    with open(src, "w") as fh:
        fh.write("int main(void) { return 0; }\n")
    try:
        return (
            subprocess.run([compiler, src, "-o", exe] + flags, capture_output=True, timeout=60).returncode == 0
            and subprocess.run(
                [exe], capture_output=True, timeout=20, env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0")
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


MEMORY = ["-fsanitize=address,undefined", "-fsanitize-recover=address,undefined"]
RACES = ["-fsanitize=thread"]
if sys.platform == "darwin":
    # Apple's tools can't say which function an inlined line came from, so reports would name its caller instead.
    MEMORY, RACES = MEMORY + ["-fno-inline"], RACES + ["-fno-inline"]


def set_up(tools, checks):
    """Puts a stand-in for each installed compiler in `tools`. Returns the kind of checks that work: 'memory', 'races' or ''."""
    header, source = os.path.join(tools, "c_recorder.h"), os.path.join(tools, "c_recorder.c")
    found = {n: shutil.which(n) for n in COMPILERS if shutil.which(n)}
    first = next(iter(found.values()), None)
    if not first:
        return ""
    want = {"memory": MEMORY, "races": RACES}.get(checks, [])
    good, seen = {}, {}
    for n, real in found.items():
        key = os.path.realpath(real)
        if key not in seen:
            seen[key] = bool(want) and works(real, want, tools)
        good[n] = seen[key]
    use = checks if want and any(good.values()) else ""
    recorder = {}
    for checked in {bool(good[n]) for n in found}:
        recorder[checked] = os.path.join(tools, "c_recorder%s.o" % ("_checked" if checked else ""))
        subprocess.run(
            [first, "-O2", "-fPIC", "-w", "-c", source, "-o", recorder[checked]]
            + ({"memory": ["-DCM_CHECKED"], "races": ["-DCM_RACES"]}.get(checks, []) if checked else []),
            check=True,
        )
    for n, real in found.items():
        path = os.path.join(tools, "bin", n)
        with open(path, "w") as fh:
            fh.write(
                WRAPPER
                % dict(
                    name=n,
                    real=real,
                    header=header,
                    recorder=recorder[good[n]],
                    checks=" ".join(want) if good[n] else "",
                )
            )
        os.chmod(path, 0o755)
    return use


def compile_command(files, main, exe):
    """One file was named, like main.cpp. Finds the rest of the program by following its #includes."""
    base = lambda rel: os.path.splitext(rel)[0].rsplit("/", 1)[-1]
    has_main = lambda f: re.search(r"\bmain\s*\([^;{]*\)\s*\{", f.src)
    sources = [f for f in files.values() if f.rel.endswith(EXTS)]
    take, todo, seen = [main], [main], {main}
    while todo:
        text = files[todo.pop()].src
        for name in re.findall(r'^\s*#\s*include\s*"([^"]+)"', text, re.M):
            for f in files.values():
                if (
                    f.rel not in seen
                    and f.lang == "c"
                    and (
                        f.rel == name
                        or f.rel.endswith("/" + name.replace("../", ""))
                        or f.base == name.rsplit("/", 1)[-1]
                    )
                ):
                    seen.add(f.rel)
                    todo.append(f.rel)
            for f in sources:
                if f.rel not in seen and base(f.rel) == base(name) and not has_main(f):
                    seen.add(f.rel)
                    todo.append(f.rel)
                    take.append(f.rel)
    cpp = any(not t.endswith(".c") for t in take)
    dirs = {f.dir or "." for f in files.values() if f.lang == "c"} | {"."}
    more = [f.rel for f in sources if f.rel not in take and not has_main(f) and not f.test]
    command = [("c++" if cpp else "cc"), "-O1"] + ["-I" + d for d in sorted(dirs, key=lambda d: (d.count("/"), d))[:60]]
    tail = ["-o", exe, "-lm"]
    # If something is still missing when it's put together, the second try takes every other file along too.
    return [command + take + tail] + ([command + take + more + tail] if more and len(more) < 400 else [])
