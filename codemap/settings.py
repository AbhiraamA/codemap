"""What counts as source code, which folders to skip, and which words are never function names."""

import sys

LANGS = {
    ".py": "py",
    ".js": "js",
    ".jsx": "js",
    ".mjs": "js",
    ".cjs": "js",
    ".ts": "js",
    ".tsx": "js",
    ".mts": "js",
    ".cts": "js",
    ".vue": "js",
    ".svelte": "js",
    ".go": "go",
    ".rs": "rs",
    ".java": "java",
    ".kt": "kt",
    ".c": "c",
    ".h": "c",
    ".cc": "c",
    ".cpp": "c",
    ".cxx": "c",
    ".hpp": "c",
    ".hh": "c",
    ".cs": "cs",
    ".rb": "rb",
    ".php": "php",
    ".r": "r",
    ".ex": "ex",
    ".exs": "ex",
    ".erl": "erl",
    ".hrl": "erl",
    ".escript": "erl",
}


LANG_NAMES = {
    ".py": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".mts": "TypeScript",
    ".cts": "TypeScript",
    ".vue": "Vue",
    ".svelte": "Svelte",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".c": "C",
    ".h": "C/C++ headers",
    ".cc": "C++",
    ".cpp": "C++",
    ".cxx": "C++",
    ".hpp": "C/C++ headers",
    ".hh": "C/C++ headers",
    ".cs": "C#",
    ".rb": "Ruby",
    ".php": "PHP",
    ".r": "R",
    ".ex": "Elixir",
    ".exs": "Elixir",
    ".erl": "Erlang",
    ".hrl": "Erlang",
    ".escript": "Erlang",
}


SKIP_DIRS = {
    "node_modules",
    ".git",
    ".hg",
    ".svn",
    "venv",
    ".venv",
    "env",
    "virtualenv",
    "__pycache__",
    "site-packages",
    "dist-packages",
    "dist",
    "build",
    "out",
    "target",
    "vendor",
    ".next",
    ".nuxt",
    ".svelte-kit",
    "coverage",
    ".tox",
    ".nox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".idea",
    ".vscode",
    "bower_components",
    ".gradle",
    ".terraform",
    "Pods",
    ".eggs",
    "obj",
    "renv",
    "packrat",
    "_build",
}


MAX_BYTES = 1_000_000
JS_EXTS = [".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte", ".d.ts"]


# Method names that exist on built-in types. A bare `.get()` tells us nothing about whose it is.
COMMON = {n for t in (str, bytes, dict, list, set, int) for n in dir(t)} | set(
    """map filter reduce forEach push shift unshift slice splice concat includes indexOf some every
    find findIndex flat flatMap keys values entries has delete set get then catch finally toString
    valueOf apply call bind match matchAll test exec trim padStart padEnd toLowerCase toUpperCase
    startsWith endsWith substring charAt json text send end write read close open on once emit
    next log error warn info debug add remove clear size length print println printf run start stop
    init new len into iter unwrap expect clone equals hashCode compareTo toList stream collect
    execute commit query submit result cancel put post patch head options string bytes flush seek
    len cap lock unlock wait done to_string as_str is_empty contains insert name type""".split()
)


STDLIB = set(getattr(sys, "stdlib_module_names", ())) or set(
    """abc argparse array ast asyncio base64 bisect calendar cmd code codecs collections configparser
    contextlib copy csv ctypes dataclasses datetime decimal difflib email enum errno functools gc
    getpass glob gzip hashlib heapq hmac html http importlib inspect io ipaddress itertools json
    keyword locale logging math mimetypes multiprocessing numbers operator os parser pathlib pickle
    platform pprint queue random re resource secrets select shelve shlex shutil signal site socket
    sqlite3 ssl stat statistics string struct subprocess symbol sys tempfile test textwrap threading
    time timeit token tokenize trace traceback types typing unittest urllib uuid warnings weakref
    xml zipfile zlib""".split()
)


KEYWORDS = set(
    """if for while switch catch return new do else try case this self super class import throw sizeof
    static const enum struct union interface default""".split()
)


MORE_KEYWORDS = {
    k: KEYWORDS | set(v.split())
    for k, v in {
        "js": "function typeof delete void in of with await yield instanceof export let var async constructor require",
        "go": "func go defer select range make append len cap panic recover print println type var map chan delete close",
        "rs": "match loop unsafe move fn impl where let mut pub mod use as in crate await dyn Some Ok Err None",
        "java": "instanceof synchronized assert yield",
        "kt": "when fun object is in throw typealias",
        "cs": "using lock fixed checked unchecked foreach typeof nameof await when out ref var",
        "c": "defined alignof decltype assert static_assert static_cast dynamic_cast const_cast reinterpret_cast "
        "noexcept throw __attribute__ delete operator va_arg",
        "php": "function elseif foreach array list isset empty unset echo and or fn match exit die include require "
        "include_once require_once use",
        "rb": "def end unless until elsif and or not module begin rescue ensure when then yield puts require "
        "require_relative nil true false private public protected attr_reader attr_accessor lambda proc raise "
        "include extend",
        "r": "function repeat next in library require source list c",
    }.items()
}


# Ordinary names in these languages. In Rust, `new` is what nearly every constructor is called.
MORE_KEYWORDS["rs"] -= set("new default class switch case catch throw this sizeof interface do import".split())


MORE_KEYWORDS["r"] -= set("switch case catch throw try new do this self super class static default".split())
MORE_KEYWORDS["go"] -= set("class this catch throw try while do super enum union static sizeof".split())
SIDE_DIRS = {
    "example",
    "examples",
    "sample",
    "samples",
    "demo",
    "demos",
    "docs",
    "doc",
    "bench",
    "benchmark",
    "benchmarks",
    "scripts",
    "tools",
}


JS_BUILTINS = set(
    """Object Array JSON Math Promise console process window document Number String Reflect
    Symbol Date Buffer Map Set fs path crypto http https url util os stdout stderr stdin globalThis
    global""".split()
)
