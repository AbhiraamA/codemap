"""Small helpers for project paths, which always use forward slashes."""

import os


def norm(p):
    p = os.path.normpath(p).replace(os.sep, "/")
    return "" if p == "." else p


def join(a, b):
    return norm(a + "/" + b if a else b)


def shared(a, b):
    n = 0
    for x, y in zip(a.split("/"), b.split("/")):
        if x != y:
            break
        n += 1
    return n


def short_root(root):
    home = os.path.expanduser("~")
    s = "~" + root[len(home) :] if root.startswith(home + os.sep) else root
    return s if " " not in s else '"%s"' % root
