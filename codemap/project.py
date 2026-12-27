"""A whole project: finds its files, has them read, and keeps every link between them.

Nothing in here runs the project's code.
"""

import json
import os
import re
import subprocess
import sys
from collections import OrderedDict, defaultdict

from .model import File
from .paths import join, norm
from .readers.across import link_languages
from .readers.beam import BeamReader
from .readers.braces import BraceReader
from .readers.python import PythonReader
from .readers.r import RReader
from .settings import JS_EXTS, LANGS, MAX_BYTES, SKIP_DIRS
from .ui import clean


class Project:
    def __init__(self, root):
        self.root = os.path.realpath(root)
        self.files = OrderedDict()
        self.triggers = []  # (group, label, file rel, line, Fn or None)
        self.commands = []  # (source, name, command)
        self.failed = []
        self.entry_hint, self.near = set(), {}
        self.hints_only = self.linking = False
        self.discover()
        self.config()
        if len(self.files) > 3000 and sys.stderr.isatty():
            print("Reading %s files. This can take a minute." % format(len(self.files), ","), file=sys.stderr)
        PythonReader(self).run()
        BraceReader(self).run()
        RReader(self).run()
        BeamReader(self).run()
        link_languages(self)
        self.link()

    # ── finding files ──
    def discover(self):
        names = None
        if os.path.isdir(os.path.join(self.root, ".git")):
            try:
                r = subprocess.run(
                    [
                        "git",
                        "-c",
                        "core.fsmonitor=false",
                        "-C",
                        self.root,
                        "ls-files",
                        "-z",
                        "-co",
                        "--exclude-standard",
                    ],
                    capture_output=True,
                    timeout=60,
                )
                if r.returncode == 0:
                    names = [n for n in r.stdout.decode("utf-8", "replace").split("\0") if n]
            except (OSError, subprocess.SubprocessError):
                pass
        if not names:
            names = []
            for d, dirs, files in os.walk(self.root):
                dirs[:] = sorted(
                    x for x in dirs if x not in SKIP_DIRS and not (os.path.exists(os.path.join(d, x, "pyvenv.cfg")))
                )
                names += [os.path.relpath(os.path.join(d, n), self.root) for n in files]
        names = set(n.replace(os.sep, "/") for n in names)
        fetched = {
            join(n.rpartition("/")[0], "deps") + "/" for n in names if re.search(r"(^|/)(mix\.exs|rebar\.config)$", n)
        }
        for rel in sorted(n for n in names if not any(n.startswith(d) for d in fetched)):
            ext = os.path.splitext(rel)[1].lower()
            if ext not in LANGS or any(p in SKIP_DIRS for p in rel.split("/")[:-1]):
                continue
            if re.search(r"\.min\.js$|\.bundle\.js$|_pb2\.py$|\.pb\.go$", rel):
                continue
            path = os.path.join(self.root, rel)
            try:
                if os.path.islink(path) or os.path.getsize(path) > MAX_BYTES:
                    continue
                with open(path, "rb") as fh:
                    src = fh.read().decode("utf-8-sig", "replace").replace("\r\n", "\n")
            except OSError:
                continue
            self.files[rel] = File(rel, LANGS[ext], src)
        self.dirs = defaultdict(list)
        for f in self.files.values():
            self.dirs[f.dir].append(f)

    def listing(self, rel):
        try:
            return sorted(os.listdir(os.path.join(self.root, rel)))
        except OSError:
            return []

    def read(self, rel):
        try:
            with open(os.path.join(self.root, rel), encoding="utf-8", errors="replace") as fh:
                return fh.read(MAX_BYTES)
        except OSError:
            return ""

    # ── what the config files say starts this thing ──
    def config(self):
        self.packages, self.aliases = {}, []
        places = sorted(
            {""} | {"/".join(d.split("/")[: i + 1]) for d in self.dirs for i in range(len(d.split("/")))},
            key=lambda d: (d.count("/"), d),
        )
        for d in places:
            pre = d + "/" if d else ""
            full = os.path.join(self.root, d)
            try:
                here = set(os.listdir(full))
            except OSError:
                continue
            if "package.json" in here:
                try:
                    pkg = json.loads(self.read(pre + "package.json"))
                except ValueError:
                    pkg = {}
                if isinstance(pkg, dict):
                    if isinstance(pkg.get("name"), str):
                        self.packages[pkg["name"]] = (d, pkg)
                    scripts = pkg.get("scripts")
                    for k, v in scripts.items() if isinstance(scripts, dict) else ():
                        self.commands.append((pre + "package.json", "npm run " + k, str(v)))
                        for w in str(v).split():
                            self.hint(pre + w)
                    bins = pkg.get("bin")
                    for v in [pkg.get("main")] + (list(bins.values()) if isinstance(bins, dict) else [bins]):
                        if isinstance(v, str):
                            self.hint(pre + v)
            for name in ("tsconfig.json", "jsconfig.json"):
                if name in here:
                    txt = self.read(pre + name)
                    base = re.search(r'"baseUrl"\s*:\s*"([^"]+)"', txt)
                    base_dir = norm(pre + (base.group(1) if base else "."))
                    for k, v in re.findall(r'"([^"\s]+)"\s*:\s*\[\s*"([^"]+)"', txt):
                        if "/" in v or "*" in v:
                            self.aliases.append((d, k, norm(join(base_dir, v))))
                    if base:
                        self.aliases.append((d, "*", join(base_dir, "*")))
            if "pyproject.toml" in here:
                m = re.search(
                    r"^\[(?:project|tool\.poetry)\.scripts\]\s*\n((?:[^\[\n][^\n]*\n|\n)*)",
                    self.read(pre + "pyproject.toml") + "\n",
                    re.M,
                )
                for k, v in re.findall(r'^\s*"?([\w.-]+)"?\s*=\s*"([^"]+)"', m.group(1) if m else "", re.M):
                    self.commands.append((pre + "pyproject.toml", k, v))
            for name in sorted(here):
                if name == "Procfile":
                    for k, v in re.findall(r"^([\w-]+):\s*(.+)$", self.read(pre + name), re.M):
                        self.commands.append((pre + name, k, v))
                elif name == "Dockerfile" or name.startswith("Dockerfile."):
                    for k, v in re.findall(r"^(CMD|ENTRYPOINT)\s+(.+)$", self.read(pre + name), re.M):
                        self.commands.append((pre + name, "container " + k.lower(), v))

    def hint(self, path):
        hit = self.js_file(norm(path))
        if hit:
            self.entry_hint.add(hit)

    def js_file(self, p):
        if p in self.files:
            return p
        for e in JS_EXTS:
            if p + e in self.files:
                return p + e
        for e in JS_EXTS:
            q = join(p, "index" + e)
            if q in self.files:
                return q
        m = re.match(r"(.*)\.(js|jsx|mjs|cjs)$", p)  # TypeScript imports './x.js' for x.ts
        if m:
            for e in (".ts", ".tsx", ".mts", ".cts"):
                if m.group(1) + e in self.files:
                    return m.group(1) + e
        return None

    # ── wiring ──
    def use(self, f, rel, *names):
        if rel and rel != f.rel and rel in self.files:
            if self.hints_only and rel not in f.out:
                f.soft.add(rel)
            elif not self.hints_only and rel in f.soft and rel in f.out and not self.linking:
                f.soft.discard(rel)
            f.out.setdefault(rel, set()).update(n for n in names if n)

    def edge(self, src, dst, line, sure=True, how="calls"):
        if dst is None or (dst is src and how != "calls"):
            return
        src.out.append((dst, line, sure, how))
        dst.inn.append((src, line, sure, how))
        if sure and dst.kind != "module":
            if src.file.lang in ("py", "c") and dst.file.rel not in src.file.out:
                src.file.soft.add(dst.file.rel)
            self.use(src.file, dst.file.rel, dst.owner.name if dst.owner else dst.name)

    def trigger(self, group, label, f, line, fn=None):
        self.triggers.append((group, clean(label), f.rel, line, fn))

    def link(self):
        for f in self.files.values():
            for rel, names in f.out.items():
                self.files[rel].inn[f.rel] = names
        self.triggers.sort(key=lambda t: (t[2], t[3]))

    @property
    def fns(self):
        return [fn for f in self.files.values() for fn in f.fns]

    def entries(self, tests=False):
        """Best guess at the files things start from."""
        good = [f for f in self.files.values() if tests or not f.test]
        order = []
        for t in self.triggers:
            if t[0] == "Main programs" and t[2] not in order and (tests or not self.files[t[2]].test):
                order.append(t[2])
        order += [f.rel for f in good if f.rel in self.entry_hint and f.rel not in order]
        used = {r for f in good for r in f.out}
        rest = [f for f in good if f.rel not in used and f.out and f.rel not in order]
        rest.sort(key=lambda f: -len(self.reach(f.rel)))
        order += [f.rel for f in rest]
        if not order:
            order = [f.rel for f in sorted(good, key=lambda f: -len(f.out))[:5]]
        return order

    def plausible(self, f, g):
        """Could code in f be calling something in g? Only if they are connected or neighbors."""
        if g.test and not f.test:
            return False
        if f.lang == g.lang == "c" or f.dir == g.dir:  # C and C++ functions are shared by the whole program
            return True
        if f.rel not in self.near:
            self.near[f.rel] = self.reach(f.rel)
        return g.rel in self.near[f.rel] or (
            f.lang == g.lang and "/" in f.rel and f.rel.split("/")[0] == g.rel.split("/")[0]
        )

    def hard(self, f):
        """Real imports only: not type hints, not links we worked out from calls."""
        return [r for r in f.out if r not in f.soft]

    def reach(self, rel):
        seen, todo = {rel}, [rel]
        while todo:
            for r in self.files[todo.pop()].out:
                if r not in seen:
                    seen.add(r)
                    todo.append(r)
        return seen
