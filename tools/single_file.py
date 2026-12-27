"""Packs codemap into one file that runs with any Python: python tools/single_file.py  ->  dist/codemap.pyz"""

import os
import shutil
import tempfile
import zipapp

HOME = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    os.makedirs(os.path.join(HOME, "dist"), exist_ok=True)
    out = os.path.join(HOME, "dist", "codemap.pyz")
    with tempfile.TemporaryDirectory() as folder:
        shutil.copytree(
            os.path.join(HOME, "codemap"), os.path.join(folder, "codemap"), ignore=shutil.ignore_patterns("__pycache__")
        )
        zipapp.create_archive(folder, out, interpreter="/usr/bin/env python3", main="codemap.cli:run", compressed=True)
    print("%s (%d KB)" % (out, os.path.getsize(out) // 1024))


if __name__ == "__main__":
    main()
