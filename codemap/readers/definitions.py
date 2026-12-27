"""Finds where functions and classes start and end, for each language read by patterns."""

import re

from ..model import Fn
from ..settings import JS_BUILTINS, MORE_KEYWORDS

WRAP = (
    r"(?:(?:React\.)?(?:memo|forwardRef|useCallback|asyncHandler|catchAsync|debounce|throttle|observer)"
    r"\s*(?:<[^()]*>)?\(\s*)*"
)


JS_FUNC = re.compile(r"\bfunction\s*\*?\s*([\w$]+)\s*(?:<[^(){}]*>)?\s*\(")
JS_ASSIGN = re.compile(
    r"(?:\b(?:const|let|var)\s+|^[ \t]*(?:(?:public|private|protected|static|readonly|override)\s+)*|\.)"
    r"([\w$#]+)\s*(?::(?:[^=;\n]|=>)*)?=\s*" + WRAP + r"(?:async\s*)?(function\b|\(|[\w$]+\s*=>)",
    re.M,
)


JS_PROP = re.compile(r"([\w$]+)\s*:\s*(?:async\s*)?(function\b|\(|[\w$]+\s*=>)")
JS_METHOD = re.compile(
    r"^[ \t]*(?:(?:public|private|protected|static|readonly|override|async|get|set)\s+)*(?:\*[ \t]*)?"
    r"([\w$#]+)\s*(?:<[^(){}]*>)?\(",
    re.M,
)


JS_RET = r"(?::\s*(?:[^;{}()=]|\{[^{}]*\})*)?"
JS_ARROW = re.compile(r"\s*" + JS_RET + r"\s*=>")
JS_BODY = re.compile(r"\s*" + JS_RET + r"\s*\{")
CONTAINER = {
    "js": r"\b(class)\s+([\w$]+)",
    "java": r"\b(class|interface|enum|record)\s+(\w+)",
    "kt": r"\b(class|interface|object)\s+(\w+)",
    "cs": r"\b(class|interface|struct|record)\s+(\w+)",
    "php": r"\b(class|interface|trait|enum)\s+(\w+)",
    "c": r"\b(class|struct)\s+(?:[A-Z][A-Z0-9_]*\s+(?=[A-Za-z_]))?(\w+)(?=[^;(){}=]*\{)",
    "rs": r"\b(struct|enum|trait)\s+(\w+)",
    "go": r"\b(type)\s+(\w+)\s+(?:struct|interface)\b",
    "rb": r"^[ \t]*(class|module)\s+([\w:]+)",
}


class Definitions:
    """Finds functions and classes. Mixed into BraceReader."""

    def add(self, f, name, kind, at, a, b):
        fn = Fn(name, f, f.line_at(at), kind, a=a, b=b)
        fn.end = f.line_at(max(a, b - 1))
        f.fns.append(fn)
        return fn

    def define(self, f):
        code, br, lang, words = f.code, f.br, f.lang, MORE_KEYWORDS[f.lang]
        for m in re.finditer(CONTAINER[lang], code, re.M):
            f.heads.add(m.start(2))
            name = m.group(2).split("::")[-1]
            if name in words or name in ("extends", "implements"):
                continue
            if lang == "rb":
                a, b = m.start(), self.ruby_end(f, m.start())
            else:
                k = code.find("{", m.end())
                semi = code.find(";", m.end())
                if k < 0 or (0 <= semi < k):
                    k = -1
                a, b = m.start(), (br.close.get(k, m.end()) + 1 if k >= 0 else m.end())
            cls = self.add(f, name, "class", m.start(2), a, b)
            f.types.add(name)
            f.top.setdefault(name, cls)
        found = {}
        for name, at, a, b in getattr(self, "defs_" + lang, self.defs_c_like)(f):
            f.heads.add(at)
            if isinstance(name, str) and "::" in name:  # void Shop::open(): "open" here is the definition, not a call
                f.heads.add(at + name.rindex("::") + 2)
            if (name[0] if isinstance(name, tuple) else name) in words and name != "constructor":
                continue
            if lang == "js":  # `app.use = function use() {}` is one function, not two
                k = next((k for k, v in found.items() if v[3] == b and k != at), None)
                if k is not None and min(k, at) == k:
                    continue
                found.pop(k, None)
            found.setdefault(at, (name, at, a, b))
        ranges = [(c.a, c.b, c) for c in f.fns if c.kind == "class"]
        if lang == "rs":
            for m in re.finditer(
                r"\bimpl\b(?:\s*<[^{]*?>)?\s+(?:[^{]*?\bfor\s+)?&?(?:mut\s+)?(?:\w+::)*(\w+)[^{;]*\{", code
            ):
                cls = f.top.get(m.group(1)) or Fn(m.group(1), f, f.line_at(m.start()), "class")
                ranges.append((m.start(), br.close.get(m.end() - 1, len(code)), cls))
        ranges.sort(key=lambda r: r[1] - r[0])
        last_end = -1
        for name, at, a, b in sorted(found.values(), key=lambda d: d[1]):
            if lang == "c" and at < last_end:
                continue  # C has no nested functions, so this is a stray match
            last_end = b
            owner = next((c for x, y, c in ranges if x <= at < y), None)
            go_owner = None
            if lang == "go" and isinstance(name, tuple):
                name, go_owner = name
            if lang == "c" and "::" in name:
                cname, name = name.split("::")[-2:]
                owner = f.top.get(cname) or Fn(cname, f, f.line_at(at), "class")
            if lang == "js" and not owner:
                m = re.search(r"([\w$]+)(?:\.prototype)?\.$", code[max(0, at - 60) : at])
                if m and m.group(1) not in JS_BUILTINS | {"exports", "module", "this", "self", "prototype"}:
                    owner = f.top.get(m.group(1))
                    if not owner or owner.kind != "class":
                        owner = Fn(m.group(1), f, f.line_at(at), "class")
            fn = self.add(f, name, "func", at, a, b)
            if go_owner:
                owner = Fn(go_owner, f, fn.line, "class")
            if owner:
                fn.kind, fn.owner = "method", owner
                owner.members.setdefault(name, fn)
            else:
                f.top.setdefault(name, fn)
        if lang == "js":
            m = re.search(
                r"\bexport\s+default\s+(?:async\s+)?(?:function\s*\*?\s*|class\s+)?([\w$]+)", code
            ) or re.search(r"\bmodule\.exports\s*=\s*(?:new\s+|exports\s*=\s*)?([\w$]+)\s*[;\n(]", code)
            f.default = m.group(1) if m else None

    def ruby_end(self, f, at):
        s = f.code.rfind("\n", 0, at) + 1
        indent = re.match(r"[ \t]*", f.code[s:]).group()
        m = re.compile(r"^%send\b" % re.escape(indent), re.M).search(f.code, at)
        return m.end() if m else len(f.code)

    def arrow_end(self, f, i):
        code, br = f.code, f.br
        while i < len(code) and code[i] in " \t\n":
            i += 1
        if code[i : i + 1] == "{":
            return br.close.get(i, len(code)) + 1
        while i < len(code):
            c = code[i]
            if c in "([{":
                i = br.close.get(i, len(code)) + 1
                continue
            if c in ")]};,":
                return i
            if c == "\n" and not re.match(r"\s*[.?:&|+\-*=<)]", code[i : i + 80]):
                return i
            i += 1
        return i

    def defs_js(self, f):
        code, br = f.code, f.br
        types_ = [
            (m.start(), br.close.get(m.end() - 1, m.end()))
            for m in re.finditer(r"\b(?:interface\s+[\w$]+[^{;=]*|type\s+[\w$]+[^=;{]*=\s*(?:[^{;\n]*&\s*)?)\{", code)
        ]
        in_type = lambda i: any(a <= i < b for a, b in types_)
        for m in JS_FUNC.finditer(code):
            k = code.find("{", br.close.get(m.end() - 1, len(code)))
            if k >= 0:
                yield m.group(1), m.start(1), m.start(), br.close.get(k, len(code)) + 1
        for rx in (JS_ASSIGN, JS_PROP):
            for m in rx.finditer(code):
                if in_type(m.start()):
                    continue
                if rx is JS_PROP:
                    k = br.around(m.start())
                    if k < 0 or code[k] != "{":
                        continue
                what, i = m.group(2), m.start(2)
                if what == "function":
                    k = code.find("(", i)
                    k = code.find("{", br.close.get(k, len(code)))
                    if k >= 0:
                        yield m.group(1), m.start(1), m.start(1), br.close.get(k, len(code)) + 1
                elif what == "(":
                    a = JS_ARROW.match(code, br.close.get(i, len(code)) + 1)
                    if a:
                        yield m.group(1), m.start(1), m.start(1), self.arrow_end(f, a.end())
                else:
                    yield m.group(1), m.start(1), m.start(1), self.arrow_end(f, m.end())
        for m in JS_METHOD.finditer(code):
            if m.group(1) in MORE_KEYWORDS["js"] and m.group(1) != "constructor" or in_type(m.start()):
                continue
            b = JS_BODY.match(code, br.close.get(m.end() - 1, len(code)) + 1)
            k = br.around(m.start(1))
            if b and k >= 0 and code[k] == "{":
                yield m.group(1), m.start(1), m.start(1), br.close.get(b.end() - 1, len(code)) + 1

    def defs_go(self, f):
        code, br = f.code, f.br
        for m in re.finditer(
            r"^func\s+(?:\(\s*(?:(\w+)\s+)?\*?\s*(\w+)[^)]*\)\s*)?(\w+)\s*(?:\[[^\]]*\])?\s*\(", code, re.M
        ):
            i = br.close.get(m.end() - 1, len(code)) + 1
            while i < len(code) and code[i] != "\n":
                if code[i] == "(":
                    i = br.close.get(i, len(code))
                elif code[i] == "{":
                    if not re.search(r"\b(interface|struct)\s*$", code[max(0, i - 12) : i]):
                        break
                    i = br.close.get(i, len(code))
                i += 1
            if code[i : i + 1] == "{":
                name = (m.group(3), m.group(2)) if m.group(2) else m.group(3)
                yield name, m.start(3), m.start(), br.close.get(i, len(code)) + 1

    def defs_rs(self, f):
        yield from self.simple(f, r"\bfn\s+(\w+)[^(){;]*\(")

    def defs_php(self, f):
        yield from self.simple(f, r"\bfunction\s+&?\s*(\w+)\s*\(")

    def simple(self, f, rx):
        code, br = f.code, f.br
        for m in re.finditer(rx, code):
            e = br.close.get(m.end() - 1, len(code))
            k = re.compile(r"[{;]").search(code, e)
            if k and k.group() == "{":
                yield m.group(1), m.start(1), m.start(), br.close.get(k.start(), len(code)) + 1

    def defs_kt(self, f):
        code, br = f.code, f.br
        for m in re.finditer(r"\bfun\s+(?:<[^>]*>\s*)?(?:[\w<>?, ]+\.)?(\w+)\s*\(", code):
            e = br.close.get(m.end() - 1, len(code)) + 1
            k = re.compile(r"[^{=\n]*([{=])").match(code, e)
            if k and k.group(1) == "{":
                yield m.group(1), m.start(1), m.start(), br.close.get(k.end() - 1, len(code)) + 1
            elif k:
                yield m.group(1), m.start(1), m.start(), self.arrow_end(f, k.end())

    def defs_rb(self, f):
        for m in re.finditer(r"^[ \t]*def\s+(?:self\.)?([\w?!=]+)", f.code, re.M):
            yield m.group(1), m.start(1), m.start(), self.ruby_end(f, m.start(1))

    def defs_c_like(self, f):
        code, br = f.code, f.br
        after = re.compile(
            r"\s*(?:const\b|noexcept\b|override\b|final\b|&&?|throws\s+[\w.,\s]+|->\s*[\w:<>*&\s]+"
            r"|where\s[^{;]+|:\s*(?:base|this)\s*\([^{;]*|:\s*\w+\s*[({][^;]*?[)}]\s*(?=\{)|\s)*(\{|=>)"
        )
        for m in re.finditer(r"([\w:~]+)\s*(?:<[\w\s,<>]*>)?\s*\(", code):
            name = m.group(1)
            if name.split("::")[-1] in MORE_KEYWORDS[f.lang] or name.startswith(":"):
                continue
            a = after.match(code, br.close.get(m.end() - 1, len(code)) + 1)
            if not a or (a.group(1) == "=>" and f.lang != "cs"):
                continue
            before = code[max(0, m.start() - 60) : m.start()].rstrip()
            word = re.search(r"([\w>\]*&]+)$", before)
            if word and word.group(1) in {"record", "class", "struct"}:
                continue  # `record Point(int x, int y) {` is a type, not a function
            is_ctor = name in f.types or "::" in name
            if not is_ctor and (not word or word.group(1) in {"new", "return", "else", "throw", "await", "case"}):
                continue
            if before.endswith("new") or before.endswith((".", "=", "(", ",")):
                continue
            end = br.close.get(a.end() - 1, len(code)) + 1 if a.group(1) == "{" else self.arrow_end(f, a.end())
            yield name, m.start(1), m.start(1), end
