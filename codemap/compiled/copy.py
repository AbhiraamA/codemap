"""The temporary copy of a project. Only files that changed are written again, so later builds are quick."""

import hashlib
import json
import os
import pkgutil
import re
import shutil
import sys
import time

from ..paths import join
from ..settings import MAX_BYTES
from . import c, csharp, go, insert, java, kotlin, rust

LANGUAGES = {"c": c, "rs": rust, "go": go, "java": java, "cs": csharp, "kt": kotlin}
RECORDERS = (
    "c_recorder.h",
    "c_recorder.c",
    "rust_recorder.rs",
    "go_recorder.go",
    "go_http.go",
    "go_race.go",
    "go_norace.go",
    "JavaRecorder.java",
    "CodemapRecorder.cs",
    "KotlinCoroutines.java",
    "DebugProbesKt.java",
)
LEAVE_OUT = {
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".hg",
    ".svn",
    "target",
    ".gradle",
    ".idea",
    ".vscode",
    ".vs",
    ".mypy_cache",
    ".pytest_cache",
    ".cache",
    ".next",
    "bower_components",
    ".tox",
}
BUILT = (".o", ".obj", ".lo", ".d", ".gch", ".pch", ".class", ".gcda", ".gcno", ".pdb", ".ilk")
MAX_TOTAL, BIG, KEEP = 3_000_000_000, 100_000_000, 6


def cache_home():
    base = (
        os.environ.get("XDG_CACHE_HOME")
        or (
            os.path.join(os.path.expanduser("~"), "Library", "Caches")
            if sys.platform == "darwin"
            else os.environ.get("LOCALAPPDATA")
            if os.name == "nt"
            else None
        )
        or os.path.join(os.path.expanduser("~"), ".cache")
    )
    return os.path.join(base, "codemap", "builds")


def recorders_mark():
    """Changes whenever what we add does, so that a newer codemap never reuses what an older one built."""
    parts = (
        [("codemap.recorders", n) for n in RECORDERS]
        + [
            ("codemap.compiled", n)
            for n in ("insert.py", "c.py", "rust.py", "go.py", "java.py", "csharp.py", "kotlin.py")
        ]
        + [("codemap.readers", n) for n in ("definitions.py", "syntax.py")]
    )
    return hashlib.sha256(b"".join(pkgutil.get_data(*p) for p in parts)).hexdigest()


def is_program(path):
    """A finished program from an earlier build. It would be mistaken for the one we're about to build."""
    try:
        with open(path, "rb") as fh:
            return fh.read(4) in (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe") or path.endswith(".exe")
    except OSError:
        return False


def built_folder(path):
    """An old build folder: CMake, Meson and Ninja all leave their own files in theirs. .NET and Gradle put theirs next to the project."""
    ends = {
        "bin": ".csproj .fsproj .vbproj",
        "obj": ".csproj .fsproj .vbproj",
        "build": "build.gradle build.gradle.kts",
    }
    ends = tuple(ends.get(os.path.basename(path), "").split())
    if ends and any(n.endswith(ends) for n in os.listdir(os.path.dirname(path))):
        return True
    return any(
        os.path.exists(os.path.join(path, n))
        for n in ("CMakeCache.txt", "CMakeFiles", "build.ninja", "CACHEDIR.TAG", "meson-info")
    )


class Copy:
    def __init__(self, project, checks, fresh=False):
        self.p, self.root, self.checks = project, project.root, checks
        name = hashlib.sha256(("%s|%s|%s" % (self.root, checks, recorders_mark())).encode()).hexdigest()[:16]
        self.base = os.path.join(
            cache_home(), re.sub(r"[^\w.-]", "_", os.path.basename(self.root) or "root")[:40] + "-" + name
        )
        os.makedirs(self.base, exist_ok=True)
        os.chmod(self.base, 0o700)  # it holds your source code
        self.lock()
        self.dir, self.tools = os.path.join(self.base, "src"), os.path.join(self.base, "tools")
        self.note = os.path.join(self.base, "copied.json")
        if fresh:
            shutil.rmtree(self.dir, ignore_errors=True)
        try:
            with open(self.note) as fh:
                self.was = json.load(fh)
        except (OSError, ValueError):
            self.was = {}
        if not os.path.isdir(self.dir):
            self.was = {}
        self.inserter = insert.Inserter()
        self.leave = {
            k: set(v) for k, v in self.was.get("leave", {}).items() if self.was.get("left", {}).get(k) == self.age(k)
        }  # rel -> lines of functions left alone; 0 is the whole file
        self.files, self.single = {}, None

    def lock(self):
        """Two codemaps building the same project at once would trip over each other: the second gets its own copy."""
        try:
            import fcntl
        except ImportError:
            return
        for i in range(20):
            path = self.base + ("-%d" % i if i else "")
            os.makedirs(path, exist_ok=True)
            self.held = open(os.path.join(path, "lock"), "w")
            try:
                fcntl.flock(self.held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.base = path
                return
            except OSError:
                self.held.close()

    def tidy(self):
        """Keeps the newest few copies and removes older ones."""
        home = cache_home()
        try:
            others = sorted((os.path.join(home, n) for n in os.listdir(home)), key=os.path.getmtime, reverse=True)
        except OSError:
            return
        for path in others[KEEP:]:
            if path != self.base and time.time() - os.path.getmtime(path) > 3600:
                shutil.rmtree(path, ignore_errors=True)

    # ── copying ──
    def walk(self):
        total = 0
        for d, dirs, names in os.walk(self.root):
            rel = os.path.relpath(d, self.root).replace(os.sep, "/")
            rel = "" if rel == "." else rel
            keep = []
            for x in sorted(dirs):
                full = os.path.join(d, x)
                if x == ".git" or os.path.islink(full):
                    yield join(rel, x), full, "link"
                elif (
                    x not in LEAVE_OUT
                    and not built_folder(full)
                    and not os.path.exists(os.path.join(full, "pyvenv.cfg"))
                ):
                    keep.append(x)
            dirs[:] = keep
            for n in names:
                full = os.path.join(d, n)
                if n.endswith(BUILT):
                    continue
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                if not (os.path.isfile(full) or os.path.islink(full)):
                    continue  # sockets and pipes
                total += st.st_size
                if total > MAX_TOTAL:
                    sys.exit("This folder is too big to copy (over 3 GB). Point -C at just the project.")
                if st.st_size > 10_000 and "." not in n[1:] or n.endswith(".exe"):
                    if is_program(full):
                        continue
                yield join(rel, n), full, "link" if os.path.islink(full) or st.st_size > BIG else st

    def refresh(self, langs):
        """Brings the copy up to date. Returns how many functions will be recorded."""
        old, new = self.was.get("files", {}), {}
        self.langs = langs
        self.prepare(langs)
        for rel, full, st in self.walk():
            to = os.path.join(self.dir, rel)
            if st == "link":
                target = os.path.join(os.path.dirname(full), os.readlink(full)) if os.path.islink(full) else full
                inside = os.path.relpath(os.path.realpath(target), self.root)
                here = (
                    os.path.join(self.dir, inside)
                    if not inside.startswith("..") and rel != ".git" and os.path.islink(full)
                    else target
                )
                if not os.path.islink(to) or os.readlink(to) != here:
                    self.remove(to)
                    os.makedirs(os.path.dirname(to), exist_ok=True)
                    os.symlink(here, to)
                new[rel] = "link"
                continue
            f = self.p.files.get(rel)
            changed = (
                self.changed_text(rel, full)
                if (f is not None and f.lang in langs or os.path.basename(rel) in ("Cargo.toml", "go.mod"))
                and st.st_size <= MAX_BYTES
                else None
            )
            if changed is None:
                mark = [st.st_mtime, st.st_size]
                if old.get(rel) != mark or not os.path.exists(to):
                    self.remove(to)
                    os.makedirs(os.path.dirname(to), exist_ok=True)
                    shutil.copy2(full, to)
                new[rel] = mark
            else:
                self.write(to, *changed)
                shutil.copymode(full, to)
                new[rel] = "changed"
        for rel in set(old) - set(new):
            self.remove(os.path.join(self.dir, rel))
        self.files = self.was["files"] = new
        self.extras(langs)
        self.save()
        return sum(map(len, self.inserter.places.values()))

    def remove(self, path):
        if os.path.islink(path) or os.path.isfile(path):
            os.unlink(path)
        elif os.path.isdir(path):
            shutil.rmtree(path)

    def write(self, path, text, encoding="utf-8"):
        raw = text.encode(encoding, "xmlcharrefreplace")
        try:
            with open(path, "rb") as fh:
                if fh.read() == raw:
                    return  # untouched, so the build won't redo it
        except OSError:
            pass
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.remove(path)
        with open(path, "wb") as fh:
            fh.write(raw)

    def age(self, rel):
        """Changes when the file does. What the compiler said about an older version no longer counts."""
        try:
            st = os.stat(os.path.join(self.root, rel))
            return [st.st_mtime, st.st_size]
        except OSError:
            return None

    def save(self):
        tmp = self.note + ".new"
        with open(tmp, "w") as fh:
            leave = {k: sorted(v) for k, v in self.leave.items()}
            left = {k: self.age(k) for k in leave}
            json.dump({"files": self.files, "leave": leave, "left": left, "root": self.root}, fh)
        os.replace(tmp, self.note)

    # ── what gets added ──
    def prepare(self, langs):
        self.tomls, self.roots, self.modules, self.crates = {}, {}, [], set()
        if "rs" in langs:
            for d, _, names in os.walk(self.root):
                rel = os.path.relpath(d, self.root).replace(os.sep, "/")
                if any(x in LEAVE_OUT for x in rel.split("/")):
                    continue
                if "Cargo.toml" in names:
                    self.tomls["" if rel == "." else rel] = self.p.read(join("" if rel == "." else rel, "Cargo.toml"))
            self.roots = {
                f.rel: f.src for f in self.p.files.values() if f.lang == "rs" and rust.is_root(f.rel, self.tomls)
            }
            if self.single and self.single in self.p.files:
                self.roots[self.single] = self.p.files[self.single].src
            self.own_allocator = any(f.lang == "rs" and "#[global_allocator]" in f.src for f in self.p.files.values())
            self.crates = {
                rust.crate_of(r, self.tomls)
                for r in self.roots
                if r != self.single and rust.usable(r, self.tomls, self.roots)
            }
        self.build_parts = kotlin.build_parts(self.p) if "kt" in langs else set()
        if "cs" in langs:
            csharp.learn(f for f in self.p.files.values() if f.lang == "cs")
        if "go" in langs:
            for d in {""} | {
                "/".join(f.dir.split("/")[: i + 1])
                for f in self.p.files.values()
                if f.lang == "go" and f.dir
                for i in range(f.dir.count("/") + 1)
            }:
                m = re.search(r"^module\s+\"?([^\s\"]+)", self.p.read(join(d, "go.mod")), re.M)
                if m:
                    self.modules.append((d, m.group(1)))
            if not self.modules:
                self.modules.append(("", "codemap_program"))
            self.modules.sort(key=lambda m: -len(m[0]))

    def module_of(self, rel):
        return next(((d, m) for d, m in self.modules if not d or rel.startswith(d + "/")), None)

    def changed_text(self, rel, full):
        """(new text, encoding) for a file we add something to, or None to copy it as it is."""
        text, encoding = insert.read_text(full)
        name = rel.rsplit("/", 1)[-1]
        d = rel.rsplit("/", 1)[0] if "/" in rel else ""
        if name == "Cargo.toml":
            if d not in self.tomls or not self.crates:
                return None
            new = rust.add_dependency(text, os.path.join(self.tools, "rust")) if d in self.crates else text
            new = rust.add_speed(new) if rust.is_top(d, self.tomls) else new
            return (new, encoding) if new != text else None
        if name == "go.mod":
            return None
        lang = self.p.files[rel].lang
        left = self.leave.get(rel, set())
        language = LANGUAGES[lang]
        if lang == "rs" and not self.single and not rust.usable(rel, self.tomls, self.roots):
            return None
        if lang == "go" and not self.module_of(rel) or rel.endswith(("module-info.java", "package-info.java")):
            return None
        if lang == "kt" and not kotlin.runs_on_java(rel, self.build_parts):
            return None
        if 0 in left:
            self.inserter.places.pop(rel, None)
            out = text
        else:
            out = self.inserter.rewrite(language, rel, text, left)
        if lang == "rs" and rel in self.roots:
            out += rust.root_end(
                rel,
                text,
                'edition = "2021"' if self.single else self.tomls[rust.crate_of(rel, self.tomls)],
                self.own_allocator,
            )
        if lang == "go" and self.inserter.places.get(rel):
            out = go.add_import(out, self.module_of(rel)[1])
        return (out, encoding) if out != text else None

    def extras(self, langs):
        """The recorders themselves, and stand-ins for the compilers that need one."""
        get = lambda n: pkgutil.get_data("codemap.recorders", n).decode("utf-8")
        os.makedirs(os.path.join(self.tools, "bin"), exist_ok=True)
        self.write(os.path.join(self.tools, "c_recorder.h"), get("c_recorder.h"))
        self.write(os.path.join(self.tools, "c_recorder.c"), get("c_recorder.c"))
        self.write(os.path.join(self.tools, "rust", "Cargo.toml"), rust.RECORDER_TOML)
        self.write(os.path.join(self.tools, "rust", "lib.rs"), get("rust_recorder.rs"))
        self.write(os.path.join(self.tools, "rustc.sh"), rust.WRAPPER)
        os.chmod(os.path.join(self.tools, "rustc.sh"), 0o755)
        if "go" in langs:
            for d, module in self.modules:
                web = any(
                    f.lang == "go" and '"net/http"' in f.src for f in self.p.files.values()
                )  # it's slow to build, so only if it's used
                for n in ("go_recorder.go", "go_race.go", "go_norace.go") + (("go_http.go",) if web else ()):
                    self.write(os.path.join(self.dir, d, "codemap_rec", n), get(n))
                if module == "codemap_program":
                    self.write(os.path.join(self.dir, "go.mod"), "module codemap_program\n\ngo 1.21\n")
        if "cs" in langs:
            recorder = os.path.join(self.tools, "csharp", "CodemapRecorder.cs")
            self.write(recorder, get("CodemapRecorder.cs"))
            self.write(os.path.join(self.tools, "csharp", "codemap.targets"), csharp.TARGETS % recorder)
        if "kt" in langs:
            for n, words in dict(kotlin.STUBS, **{n: get(ours) for n, ours in kotlin.SOURCES.items()}).items():
                self.write(os.path.join(self.tools, "kotlin", n), words)
            self.write(os.path.join(self.tools, "kotlin", "codemap.gradle"), kotlin.GRADLE % self.recorder_jar())
        elif "java" in langs:
            recorder = os.path.join(self.tools, "java", "codemaprec", "JavaRecorder.java")
            self.write(recorder, get("JavaRecorder.java"))
            for d in {
                m.group(1)
                for f in self.p.files.values()
                if f.lang == "java"
                for m in [re.match(r"((?:.*/)?src/main/java)/", f.rel)]
                if m
            }:
                self.write(os.path.join(self.dir, d, "codemaprec", "JavaRecorder.java"), get("JavaRecorder.java"))
            javac = shutil.which("javac")
            if javac:
                path = os.path.join(self.tools, "bin", "javac")
                self.write(path, java.WRAPPER % (javac, recorder, javac))
                os.chmod(path, 0o755)

    def recorder_jar(self):
        return os.path.join(self.tools, "kotlin", "codemaprec.jar").replace("\\", "/")

    # ── when a build stops at something we added ──
    def give_way(self, said, home):
        """Finds the files named in the build's errors and stops recording what it stopped at. False if there's nothing left to try."""
        did = False
        for name, line in dict.fromkeys(
            re.findall(r"([\w./+@\\-]+\.(?:c|cc|cpp|cxx|h|hh|hpp|rs|go|java|inl|ipp|tpp)):\[?(\d+)", said)
            + re.findall(r"^\s*(.+?\.cs)\((\d+),\d+\): error ", said, re.M)
            + re.findall(r"^e: (?:file://)?(.+?\.kt):(\d+):\d+", said, re.M)
            + re.findall(r"^(.+?\.kt):(\d+):\d+: error: ", said, re.M)
        ):
            rel = self.find(name, home)
            places = self.inserter.places.get(rel)
            if not places:
                continue
            hit = [p for p in places if p[0] <= int(line) <= p[1]]
            left = self.leave.get(rel, set())
            fresh = {p[0] for p in hit} - left
            if hit and hasattr(LANGUAGES[self.p.files[rel].lang], "pieces"):
                line = min(hit, key=lambda p: p[1] - p[0])[0]  # the innermost one, and first without looking at values
                fresh = {line if -line in left else -line}
            self.leave.setdefault(rel, set()).update(fresh or {0})
            did = True
        return did

    def find(self, name, home):
        """A path from a compiler's message -> the file it means."""
        for base in (home, self.dir):
            full = os.path.realpath(os.path.join(base, name))
            rel = os.path.relpath(full, os.path.realpath(self.dir)).replace(os.sep, "/")
            if rel in self.files:
                return rel
        tail = re.sub(r"^(\.\.?/)+", "", name.replace("\\", "/"))
        ends = [r for r in self.inserter.places if r == tail or r.endswith("/" + tail)]
        return ends[0] if len(ends) == 1 else None

    def real(self, text):
        """The same text with our paths turned back into yours."""
        return text.replace(self.dir + os.sep, "").replace(self.dir, self.root)
