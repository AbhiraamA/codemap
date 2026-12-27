"""Puts the recorders where a program being watched will load them."""

import os
import pkgutil

# our name for it -> the name it needs in the temporary folder
FILES = {
    "python_recorder.py": "codemap_recorder.py",
    "python_start.py": "sitecustomize.py",  # Python runs a file with this name by itself when it starts
    "node_recorder.cjs": "node_recorder.cjs",
    "ruby_recorder.rb": "ruby_recorder.rb",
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
