"""Works out which file an import refers to, for each language read by patterns."""

import re

from ..paths import join, norm, shared


class Imports:
    """Follows imports. Mixed into BraceReader."""

    def js_resolve(self, f, spec):
        p = self.p
        if spec.startswith("."):
            return p.js_file(join(f.dir, spec))
        for d, k, v in sorted(p.aliases, key=lambda a: (-len(a[0]), -len(a[1]))):
            if d and not f.rel.startswith(d + "/"):
                continue
            if k.endswith("*") and spec.startswith(k[:-1]):
                hit = p.js_file(norm(v.replace("*", spec[len(k) - 1 :])))
            else:
                hit = p.js_file(v) if k == spec else None
            if hit:
                return hit
        if spec[:2] in ("@/", "~/"):
            parts = f.dir.split("/")
            for i in range(len(parts), -1, -1):
                base = "/".join(parts[:i])
                for sub in ("src", ""):
                    hit = p.js_file(join(join(base, sub), spec[2:]))
                    if hit:
                        return hit
        for name, (d, pkg) in p.packages.items():
            if spec == name or spec.startswith(name + "/"):
                rest = spec[len(name) + 1 :]
                tries = (
                    [join(d, rest), join(join(d, "src"), rest)]
                    if rest
                    else [join(d, str(pkg.get("main") or "index")), join(d, "src/index"), join(d, "index")]
                )
                for t in tries:
                    if p.js_file(t):
                        return p.js_file(t)
        return None

    def imports_js(self, f):
        names = r"([\w$*\s{},:]+?)"
        for m in re.finditer(
            r"\b(import|export)\s+(?:type\s+)?(?:" + names + r"\s*\bfrom\s*)?['\"]([^'\"\n]+)['\"]"
            r"|(?:\b(?:const|let|var)\s+([\w$]+|\{[^}=]*\})\s*=\s*(?:await\s+)?)?\b(?:require|import)\s*\(\s*['\"]([^'\"\n]+)['\"]\s*\)(\.[\w$]+)?",
            f.text,
        ):
            if not f.code[m.start()].strip():
                continue
            spec = m.group(3) or m.group(5)
            rel = self.js_resolve(f, spec)
            if not rel:
                if not spec.startswith("."):
                    f.external["/".join(spec.split("/")[: 2 if spec[0] == "@" else 1])] += 1
            self.p.use(f, rel)
            what = m.group(2) or m.group(4) or ""
            brace = re.search(r"\{([^}]*)\}", what)
            for part in brace.group(1).split(",") if brace else []:
                part = re.sub(r"^\s*type\s+", "", part.split("=")[0]).strip()
                bits = [b.strip() for b in re.split(r"\s+as\s+|:", part)]
                if bits[0]:
                    f.bind[bits[-1]] = (rel, bits[0])
                    self.p.use(f, rel, bits[0])
            outside = re.sub(r"\{[^}]*\}", "", what)
            star = re.search(r"\*\s*(?:as\s+([\w$]+))?", outside)
            if star and star.group(1):
                f.bind[star.group(1)] = (rel, "*")
            elif star and m.group(1) == "export" and rel:
                f.stars.append(rel)
            for name in re.findall(r"[\w$]+", re.sub(r"\*\s*(as\s+[\w$]+)?", "", outside)):
                f.bind[name] = (rel, m.group(6)[1:] if m.group(6) else "default")

    def imports_go(self, f):
        block = "\n".join(
            re.findall(r"^import\s*\((.*?)\)", f.text, re.S | re.M) + re.findall(r"^import\s+(.+)$", f.text, re.M)
        )
        for alias, path in re.findall(r'([\w.]+\s+)?"([^"\n]+)"', block):
            alias = alias.strip()
            target = None
            for mod, d in self.go_mods:
                if path == mod or path.startswith(mod + "/"):
                    target = join(d, path[len(mod) + 1 :]) or "."
            if target and (f.fam, target) in self.by_ns:
                name = alias or self.go_pkg(target)
                f.bind[name] = ("pkg", target)
                for used in set(re.findall(r"\b%s\.(\w+)" % re.escape(name), f.code)):
                    for g in self.by_ns[(f.fam, target)]:
                        if used in g.top:
                            self.p.use(f, g.rel, used)
            else:
                f.external[path] += 1
                f.bind[alias or path.rsplit("/", 1)[-1]] = (None, "")

    def go_pkg(self, d):
        for g in self.by_ns[("go", d)]:
            m = re.search(r"^package\s+(\w+)", g.code, re.M)
            if m and not g.test:
                return m.group(1)
        return d.rsplit("/", 1)[-1]

    def imports_java(self, f):
        for name, star in re.findall(
            r"^\s*import\s+(?:static\s+)?([\w.]+?)(\.\*)?\s*(?:as\s+\w+\s*)?;?\s*$", f.code, re.M
        ):
            hit = False
            if star:
                hit = (f.fam, name) in self.by_ns
                for g in self.by_ns.get((f.fam, name), ()):
                    for t in g.types:
                        if t != f.base and re.search(r"\b%s\b" % t, f.code):
                            f.bind[t] = (g.rel, t)
                            self.p.use(f, g.rel, t)
            parts = name.split(".")
            for i in range(len(parts), 0, -1):
                for g in self.by_ns.get((f.fam, ".".join(parts[: i - 1])), ()):
                    if parts[i - 1] in g.top:
                        f.bind[parts[i - 1]] = (g.rel, parts[i - 1])
                        self.p.use(f, g.rel, parts[i - 1])
                        hit = True
                if hit:
                    break
            if not hit:
                f.external[".".join(parts[:2])] += 1

    imports_kt = imports_java

    def imports_cs(self, f):
        f.usings = [f.ns]
        for name in re.findall(r"^\s*(?:global\s+)?using\s+(?:static\s+)?([\w.]+)\s*;", f.code, re.M):
            f.usings.append(name)
            if (f.fam, name) not in self.by_ns:
                f.external[name.split(".")[0]] += 1
        parts = f.ns.split(".")
        f.usings += [".".join(parts[:i]) for i in range(1, len(parts))]

    def imports_php(self, f):
        for name, alias in re.findall(r"^\s*use\s+(?:function\s+)?\\?([\w\\]+)(?:\s+as\s+(\w+))?\s*;", f.code, re.M):
            ns, _, last = name.replace("\\", ".").rpartition(".")
            hit = next((g for g in self.by_ns.get((f.fam, ns), ()) if last in g.top), None)
            if hit:
                f.bind[alias or last] = (hit.rel, last)
                self.p.use(f, hit.rel, last)
            else:
                f.external[name.split("\\")[0]] += 1
        for path in re.findall(r"\b(?:require|include)(?:_once)?\b[^;'\"]*['\"]([^'\"]+)['\"]", f.text):
            self.p.use(f, self.by_path(f, path.lstrip("/")))

    def by_path(self, f, path):
        near = join(f.dir, path)
        if near in self.p.files:
            return near
        path = re.sub(r"^(\.\.?/)+", "", path)
        best = [r for r in self.by_base.get(path.rsplit("/", 1)[-1], ()) if r == path or r.endswith("/" + path)]
        return max(best, key=lambda r: shared(r, f.rel)) if best else None

    def imports_c(self, f):
        for q, path in re.findall(r"^\s*#\s*include\s*([<\"])([^>\"\n]+)[>\"]", f.text, re.M):
            rel = self.by_path(f, path)
            if rel:
                self.p.use(f, rel)
            else:
                f.external[path] += 1

    def imports_rb(self, f):
        for rel, path in re.findall(r"^\s*require(_relative)?\s*\(?\s*['\"]([^'\"]+)['\"]", f.text, re.M):
            hit = self.by_path(f, path + ("" if path.endswith(".rb") else ".rb"))
            if hit:
                self.p.use(f, hit)
            else:
                f.external[path.split("/")[0]] += 1

    def imports_rs(self, f):
        files = self.p.files
        own = f.dir if f.base in ("main.rs", "lib.rs", "mod.rs") else f.rel[:-3]
        root, up = f.dir, f.dir  # the crate starts where main.rs or lib.rs lives
        while join(up, "main.rs") not in files and join(up, "lib.rs") not in files and up:
            up = up.rsplit("/", 1)[0] if "/" in up else ""
        if join(up, "main.rs") in files or join(up, "lib.rs") in files:
            root = up

        def mod_file(d, name):
            for r in (join(d, name + ".rs"), join(d, name + "/mod.rs")):
                if r in files:
                    return r
            return None

        for name in re.findall(r"\bmod\s+(\w+)\s*;", f.code):
            rel = mod_file(own, name)
            if rel:
                self.p.use(f, rel)
                f.bind[name] = (rel, "*")

        def walk(parts):
            """crate::a::b::Thing -> (file, 'Thing')"""
            d, i, rel = None, 1, None
            if parts[0] == "crate":
                d = root
            elif parts[0] == "self":
                d, rel = own, f.rel
            elif parts[0] == "super":
                d = own
                i = 0
                while i < len(parts) and parts[i] == "super":
                    d = d.rsplit("/", 1)[0] if "/" in d else ""
                    i += 1
            elif parts[0] in self.crates:
                d = self.crates[parts[0]]
            elif mod_file(own, parts[0]):
                d, i = own, 0
            else:
                return None
            for base in ("lib.rs", "main.rs", "mod.rs"):
                if rel is None and join(d, base) in files:
                    rel = join(d, base)
            if rel is None and d + ".rs" in files:
                rel = d + ".rs"
            while i < len(parts):
                nxt = mod_file(d, parts[i])
                if not nxt:
                    break
                rel, d, i = nxt, join(d, parts[i]), i + 1
            return (rel, parts[i] if i < len(parts) else "*") if rel else None

        def expand(s):
            s = s.strip()
            m = re.match(r"^([^{}]*)\{(.*)\}$", s, re.S)
            if not m:
                return [s] if s else []
            depth, cur, items = 0, "", []
            for c in m.group(2):
                depth += {"{": 1, "}": -1}.get(c, 0)
                if c == "," and not depth:
                    items.append(cur)
                    cur = ""
                else:
                    cur += c
            return [m.group(1) + x for it in items + [cur] for x in expand(it)]

        for stmt in re.findall(r"\buse\s+([^;]+);", f.code):
            for path in expand(stmt):
                path, _, alias = path.partition(" as ")
                parts = [x.strip() for x in path.split("::") if x.strip()]
                if not parts:
                    continue
                if parts[-1] == "self":
                    parts.pop()
                hit = walk(parts) if parts else None
                if hit:
                    self.p.use(f, hit[0], hit[1] if hit[1] != "*" else None)
                    f.bind[alias.strip() or parts[-1]] = hit
                elif parts:
                    f.external[parts[0]] += 1
        for path in set(re.findall(r"\b((?:crate|super|self)(?:::\w+)+)", f.code)):
            hit = walk(path.split("::"))
            if hit:
                self.p.use(f, hit[0], hit[1] if hit[1] != "*" else None)
                f.bind.setdefault(path.split("::")[-1], hit)
                f.bind.setdefault(path.split("::")[-2], (hit[0], "*"))

    def type_links(self, f):
        """Languages where files in the same package see each other without importing."""
        if f.lang not in ("java", "kt", "cs", "php", "go"):
            return
        words = set(re.findall(r"\b[A-Za-z_]\w*\b", f.code)) - set(f.top)
        spaces = f.usings if f.lang == "cs" else [f.ns]
        for ns in spaces:
            for g in self.by_ns.get((f.fam, ns), ()):
                if g is not f:
                    for t in g.types & words:
                        if t not in f.bind:
                            self.p.use(f, g.rel, t)
                            f.bind.setdefault(t, (g.rel, t))
