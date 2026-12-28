"""Puts the recorders where a program being watched will load them."""

import os
import pkgutil
import shutil
import subprocess

# our name for it -> the name it needs in the temporary folder
FILES = {
    "python_recorder.py": "codemap_recorder.py",
    "python_start.py": "sitecustomize.py",  # Python runs a file with this name by itself when it starts
    "node_recorder.cjs": "node_recorder.cjs",
    "ruby_recorder.rb": "ruby_recorder.rb",
    "r_recorder.R": "r_recorder.R",
    "browser_page.js": "browser_page.js",
    "browser_vite.cjs": "browser_vite.cjs",
    "browser_plain.cjs": "browser_plain.cjs",
    "browser_next.cjs": "browser_next.cjs",
    "browser_empty.config.mjs": "browser_empty.config.mjs",
}


def write_recorders(folder):
    for ours, theirs in FILES.items():
        with open(os.path.join(folder, theirs), "wb") as fh:
            fh.write(pkgutil.get_data("codemap.recorders", ours))


def erlang_flags(folder):
    """Every Erlang program reads ERL_AFLAGS when it starts. If our file isn't there any more, nothing happens."""
    return "-pz '%s' -s code ensure_modules_loaded codemap_recorder" % folder.replace("\\", "/")


def compile_erlang(folder):
    """The recorder for Elixir and Erlang has to match the version that's installed, so it's compiled here. False if it can't be."""
    erlc = shutil.which("erlc")
    if not erlc:
        return False
    source = os.path.join(folder, "codemap_recorder.erl")
    with open(source, "wb") as fh:
        fh.write(pkgutil.get_data("codemap.recorders", "codemap_recorder.erl"))
    try:
        subprocess.run([erlc, "-o", folder, source], cwd=folder, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return os.path.exists(os.path.join(folder, "codemap_recorder.beam"))
