"""Links between languages: a web address or script name in one file, and the code in another that answers it."""

import re

ASKS = re.compile(
    r"(?i)(fetch|axios|\$http|https?|requests?|client|session|\bgot|ky|ajax|urlopen|\bget|\bpost|\bput|\bdelete|"
    r"\bpatch|call|curl|url|api|endpoint|\buri)\w*[^\n;]{0,60}$"
)


def link_languages(project):
    """Match a web address or a script name written in one file to the code in another that answers it.
    This is how programs in different languages usually talk, and no import statement shows it."""
    routes = []
    for group, label, rel, line, fn in project.triggers:
        m = re.match(r"^(?:(?:URL|[A-Z/]+) )?(/.*)$", label)
        if group == "Web requests" and m and fn and not project.files[rel].test:
            parts = [None if re.match(r"^[:<{*\[(]|.*[>}]$", x) else x for x in m.group(1).strip("/").split("/")]
            if any(parts):
                routes.append((set(re.findall(r"\b(GET|POST|PUT|PATCH|DELETE)\b", label.split(" ")[0])), parts, fn))
    declared = {(t[2], t[3]) for t in project.triggers}
    scripts = {f.base: f for f in project.files.values() if f.lang in ("py", "js", "rb", "php", "r")}
    if len({f.lang for f in project.files.values()}) < 2 and not routes:
        return
    text = re.compile(
        r"""(["'`])((?:https?://[^/"'`\s]+|\$?\{[^{}"'`]*\})?/[\w\-./{}$:%]+|[\w\-./]+\.(?:py|js|mjs|rb|php|R))(?:\?[^"'`]*)?\1"""
    )
    for f in list(project.files.values()):
        if f.test:
            continue
        for m in text.finditer(f.src):
            value = m.group(2)
            line = f.line_at(m.start())
            here = [fn for fn in f.fns if fn.kind != "class" and fn.line <= line <= fn.end]
            src = min(here, key=lambda fn: (fn.end - fn.line, fn.kind == "module"))
            base = value.rsplit("/", 1)[-1]
            if base in scripts and "://" not in value:
                g = scripts[base]
                if g.lang != f.lang and g.rel.endswith(value.lstrip("./")):
                    project.edge(src, g.module, line, True, "runs")
                    project.use(f, g.rel, "runs it")
                continue
            left = (
                f.src[max(0, m.start() - 90) : m.start()].rsplit("\n", 1)[-1]
                if f.lang == "py"
                else f.src[max(0, m.start() - 90) : m.start()]
            )
            if (
                (f.rel, line) in declared
                or not ASKS.search(left)
                or re.search(r"(?i)(Mapping|route|router\.\w+|\bapp\.\w+|redirect\w*|render)\s*\([^()]*$", left)
            ):
                continue
            said = re.search(r"(?i)[.\[](get|post|put|patch|delete)\b[^()]*\(\s*$", left) or re.search(
                r"""(?i)method["']?\s*[:=]\s*["'](get|post|put|patch|delete)""", f.src[m.end() : m.end() + 160]
            )
            asked = said.group(1).upper() if said else "GET" if re.search(r"\bfetch\s*\(\s*$", left) else None
            want = [
                None if re.search(r"[${}]", x) else x
                for x in re.sub(r"^(https?://[^/]+|\$?\{[^}]*\})", "", value).strip("/").split("/")
            ]
            best = None
            for verb, parts, fn in routes:
                if fn.file is f or fn in here or (asked and verb and asked not in verb):
                    continue
                for cut_ in range(0, max(1, len(want) - len(parts) + 1)):  # allow a prefix like /api/v1
                    tail = want[cut_:]
                    if (
                        len(tail) == len(parts)
                        and all(a is None or b is None or a == b for a, b in zip(tail, parts))
                        and any(a and a == b for a, b in zip(tail, parts))
                    ):
                        score = (-cut_, sum(a == b for a, b in zip(tail, parts)))
                        if best is None or score > best[0]:
                            best = (score, fn, cut_ == 0)
            if best:
                project.edge(src, best[1], line, best[2], "requests")
                project.use(f, best[1].file.rel, "web request")
