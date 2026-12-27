"""Python runs this by itself at startup, because of its name in the temporary folder (see install.py)."""

import os
import sys

if os.environ.get("CODEMAP_LIVE"):
    try:
        import codemap_recorder

        codemap_recorder.LiveAgent().start()
    except Exception as e:
        sys.stderr.write("codemap: could not follow this Python: %r\n" % (e,))
here = os.path.dirname(os.path.abspath(__file__))
rest = [p for p in sys.path if os.path.abspath(p or ".") != here]
import importlib.machinery  # run the sitecustomize this one is standing in front of
import importlib.util

spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
if spec and spec.loader:
    try:
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
    except Exception:
        pass
