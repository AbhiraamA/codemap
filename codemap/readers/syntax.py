"""Text-level tools for languages without a parser here: hiding comments and strings, matching brackets."""

import bisect
import re


def blank(s):
    return re.sub(r"[^\n]", " ", s)


CHAR = r"'(?:\\[^\n']+|[^\\'\n])'"
DQ = r'"(?:\\.|[^"\\\n])*"?'
SQ = r"'(?:\\.|[^'\\\n])*'?"
BLOCK = r"/\*.*?(?:\*/|\Z)|//[^\n]*"
TOKENS = {
    "js": BLOCK + "|" + DQ + "|" + SQ + "|`|/",
    "go": BLOCK + "|" + DQ + "|" + CHAR + "|`[^`]*`?",
    "rs": BLOCK + r'|r(#*)".*?"\1|"(?:\\.|[^"\\])*"?|' + CHAR,
    "java": BLOCK + r'|""".*?(?:"""|\Z)|' + DQ + "|" + CHAR,
    "c": BLOCK + r'|\bR"([^()\\\s]*)\(.*?\)\1"|' + DQ + "|" + CHAR,
    "cs": BLOCK + r'|""".*?(?:"""|\Z)|\$?@\$?"(?:""|[^"])*"?|' + DQ + "|" + CHAR,
    "php": BLOCK + r'|\#(?!\[)[^\n]*|"(?:\\.|[^"\\])*"?|' + r"'(?:\\.|[^'\\])*'?",
    "r": r"""\b[rR](["'])(-*)(?:\(.*?\)|\[.*?\]|\{.*?\})\2\1|\#[^\n]*|`[^`\n]*`|"(?:\\.|[^"\\])*"?|'(?:\\.|[^'\\])*'?""",
    "rb": r"^=begin.*?^=end|\#(?!\{)[^\n]*|" + DQ + "|" + SQ,
}


TOKENS["kt"] = TOKENS["java"]
TOKENS = {k: re.compile(v, re.S | re.M) for k, v in TOKENS.items()}
REGEX_LIT = re.compile(r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[a-z]*")


def template_end(s, i):
    """End of a JS template literal starting at i, plus the ${...} spans inside it."""
    spans, i, n = [], i + 1, len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
        elif c == "`":
            return i + 1, spans
        elif c == "$" and s[i + 1 : i + 2] == "{":
            depth, j = 1, i + 2
            while j < n and depth:
                if s[j] == "`":
                    j = template_end(s, j)[0]
                    continue
                if s[j] in "'\"":
                    m = re.compile(DQ if s[j] == '"' else SQ).match(s, j)
                    j = m.end()
                    continue
                depth += {"{": 1, "}": -1}.get(s[j], 0)
                j += 1
            spans.append((i + 2, j - 1))
            i = j
        else:
            i += 1
    return n, spans


def strip(src, lang):
    """Returns (source without comments, source without comments or string contents)."""
    a, b, pos, rx = [], [], 0, TOKENS[lang]
    while True:
        m = rx.search(src, pos)
        if not m:
            a.append(src[pos:])
            b.append(src[pos:])
            return "".join(a), "".join(b)
        s, e, t = m.start(), m.end(), m.group()
        a.append(src[pos:s])
        b.append(src[pos:s])
        if lang == "js" and t == "`":
            e, spans = template_end(src, s)
            a.append(src[s:e])
            at = s
            for x, y in spans:
                b.append(blank(src[at:x]))
                b.append(strip(src[x:y], lang)[1])
                at = y
            b.append(blank(src[at:e]))
        elif lang == "js" and t == "/":
            before = src[max(0, s - 40) : s].rstrip()
            is_regex = (
                not before
                or before[-1] in "(,=:[!&|?{;+-*%~^\n"
                or re.search(r"\b(return|typeof|case|in|of|do|else)$", before)
            )
            r = REGEX_LIT.match(src, s) if is_regex else None
            if r:
                e = r.end()
                a.append(blank(r.group()))
                b.append(blank(r.group()))
            else:
                a.append("/")
                b.append("/")
        elif t[:2] in ("/*", "//") or (t[0] == "#" and lang in ("php", "rb", "r")) or t.startswith("=begin"):
            a.append(blank(t))
            b.append(blank(t))
        elif t[0] == "`" and lang == "r":  # an ordinary name, in quotes
            a.append(t)
            b.append(t)
        else:
            a.append(t)
            b.append(t[0] + blank(t[1:-1]) + t[-1] if len(t) > 1 else t)
        pos = e


def one_branch(code):
    """`#if A / int main() { / #else / int wmain() { / #endif` opens one function, not two."""
    leaf = r"((?:(?!^[ \t]*#[ \t]*(?:if|el|endif)).)*)"

    def fix(m):
        cond, first, second = m.group(1), m.group(2), m.group(3)
        if first.count("{") == first.count("}"):
            return m.group()
        drop_first = re.search(r"WIN32|_MSC_VER", cond) and not re.search(r"!|ifndef", cond)
        a, b = (blank(first), second) if drop_first else (first, blank(second))
        return (
            blank(cond)
            + a
            + blank(m.group()[m.end(2) - m.start() : m.start(3) - m.start()])
            + b
            + blank(m.group()[m.end(3) - m.start() :])
        )

    return re.sub(
        r"(^[ \t]*#[ \t]*if[^\n]*\n)" + leaf + r"^[ \t]*#[ \t]*else[^\n]*\n" + leaf + r"^[ \t]*#[ \t]*endif",
        fix,
        code,
        flags=re.S | re.M,
    )


class Brackets:
    PAIR = {")": "(", "]": "[", "}": "{"}

    def __init__(self, code):
        self.close, self.up, self.opens, stack = {}, {}, [], []
        for m in re.finditer(r"[(){}\[\]]", code):
            c, i = m.group(), m.start()
            if c in "([{":
                self.up[i] = stack[-1] if stack else -1
                self.opens.append(i)
                stack.append(i)
            else:
                want = self.PAIR[c]
                k = len(stack) - 1
                while k >= 0 and code[stack[k]] != want:
                    k -= 1
                if k >= 0:
                    self.close[stack[k]] = i
                    del stack[k:]
        for i in stack:
            self.close[i] = len(code)

    def around(self, pos):
        """The innermost bracket that contains pos, or -1."""
        k = bisect.bisect_left(self.opens, pos) - 1
        i = self.opens[k] if k >= 0 else -1
        while i >= 0 and self.close.get(i, -1) < pos:
            i = self.up[i]
        return i
