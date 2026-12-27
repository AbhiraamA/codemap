"""Works out which kind of program `codemap trace` was given."""

import os
import re
import shutil
import sys

from ..ui import clean
from .run_node import run_node
from .run_python import run_python


def view_trace(o):
    argv = o.rest
    if not argv:
        sys.exit("What should I run? For example: trace app.py   or   trace node server.js")
    root = o.root or os.getcwd()
    first = os.path.basename(argv[0]).lower()
    if first.endswith(".exe"):
        first = first[:-4]
    if re.match(r"^python[\d.]*$|^py$", first):
        argv = argv[1:]
        if not argv or (argv[0].startswith("-") and argv[0] != "-m"):
            sys.exit("I can trace 'python script.py' or 'python -m module', without other flags to Python itself.")
        return run_python(root, argv, o)
    if first == "node" and len(argv) > 1:
        sys.exit(run_node(root, argv[1:], o))
    ext = os.path.splitext(argv[0])[1].lower()
    if ext in (".js", ".mjs", ".cjs", ".ts", ".mts"):
        sys.exit(run_node(root, argv, o))
    if argv[0] == "-m" or ext == ".py":
        return run_python(root, argv, o)
    local = shutil.which(argv[0])
    if first in ("npm", "yarn", "pnpm", "npx", "bun"):
        sys.exit("Give me the node command behind that script instead (see package.json), like: trace node server.js")
    if local and open(local, "rb").read(120).startswith(b"#!") and b"python" in open(local, "rb").readline():
        return run_python(root, [local] + argv[1:], o)  # pytest, flask, uvicorn ...
    sys.exit("I can trace Python and Node programs. For '%s', use the map, flow and focus views." % clean(argv[0]))
