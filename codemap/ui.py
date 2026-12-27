"""Drawing text in the terminal: color, cutting to width, bars, headings.

Everything the tool prints goes through here. `WIDTH` and `USE_COLOR` are set once at startup, so other
modules read them as `ui.WIDTH` and `ui.USE_COLOR`.
"""

import re

USE_COLOR = True
WIDTH = 100
FILE_COLORS = [75, 114, 215, 176, 80, 180, 211, 150, 111, 222, 139, 79, 209, 147]
ANSI = re.compile(r"\x1b\[[0-9;]*m")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def clean(s):
    """Names come from the codebase, so never let one send raw control codes to the terminal."""
    return CONTROL.sub("?", str(s))


def paint(s, code):
    return "\x1b[%sm%s\x1b[0m" % (code, s) if USE_COLOR and s else str(s)


def dim(s):
    return paint(s, "2")


def bold(s):
    return paint(s, "1")


def warn(s):
    return paint(s, "38;5;215")


def accent(s):
    return paint(s, "1;38;5;80")


_color_of = {}


def fcolor(rel):
    if rel not in _color_of:
        _color_of[rel] = FILE_COLORS[len(_color_of) % len(FILE_COLORS)]
    return _color_of[rel]


def fpaint(rel, s, strong=False):
    return paint(s, ("1;" if strong else "") + "38;5;%d" % fcolor(rel))


def vlen(s):
    return len(ANSI.sub("", s))


def cut(s, n):
    """Truncate to n visible characters, leaving color codes intact."""
    if vlen(s) <= n:
        return s
    out, seen, i = [], 0, 0
    while i < len(s) and seen < n - 1:
        m = ANSI.match(s, i)
        if m:
            out.append(m.group())
            i = m.end()
            continue
        out.append(s[i])
        seen += 1
        i += 1
    return "".join(out) + "…" + ("\x1b[0m" if USE_COLOR else "")


def cut_left(s, n):
    return s if len(s) <= n else "…" + s[-(n - 1) :]


def pad(s, n, right=False):
    gap = " " * max(0, n - vlen(s))
    return gap + s if right else s + gap


def say(s=""):
    print(cut(s, WIDTH))


def head(title, note=""):
    say()
    line = "── " + title + " "
    say(accent(line) + dim("─" * max(0, WIDTH - len(line))))
    if note:
        say(dim("   " + note))


def bar(value, top, width=20):
    if not top:
        return ""
    eighths = int(round(width * 8 * value / top))
    full, part = divmod(max(eighths, 1), 8)
    return "█" * full + (" ▏▎▍▌▋▊▉"[part] if part else "")


def plural(n, word):
    return "%s %s%s" % (format(n, ","), word, "" if n == 1 else "es" if word.endswith("ch") else "s")


def ms(sec):
    if sec >= 60:
        return "%dm %02ds" % (sec // 60, sec % 60)
    if sec >= 1:
        return "%.2f s" % sec
    if sec >= 0.001:
        return "%.1f ms" % (sec * 1000)
    return "%d µs" % (sec * 1e6)


def fan(left, center, right, color):
    """callers ──▶ [ center ] ──▶ callees. left/right are (plain text, painted text) pairs."""
    cap = 14

    def trim(items):
        if len(items) <= cap:
            return items
        more = "+ %d more" % (len(items) - cap + 1)
        return items[: cap - 1] + [(more, dim(more))]

    left, right = trim(left), trim(right)
    cw = min(max(len(c) for c in center) + 2, WIDTH // 3)
    side = (WIDTH - cw - 16) // 2
    lw = min(side, max([len(p) for p, _ in left] + [0]))
    rows = max(len(left), len(right), len(center) + 2)
    mid = rows // 2
    l0, r0 = mid - len(left) // 2, mid - len(right) // 2
    c0 = mid - (len(center) + 2) // 2
    c1 = c0 + len(center) + 1

    def joint(i, n, first, is_mid, to_right):
        """Pick the box character where a branch meets the trunk."""
        k = i - first
        on = 0 <= k < n
        up, down = (0 < k < n) or (k >= n and i <= mid), (0 <= k < n - 1) or (k < 0 and i >= mid)
        if n == 0:
            return " "
        west = on if to_right else is_mid
        east = is_mid if to_right else on
        return {
            (0, 0, 0, 0): " ",
            (1, 1, 0, 0): "│",
            (0, 0, 1, 1): "─",
            (0, 1, 1, 0): "┐",
            (1, 0, 1, 0): "┘",
            (0, 1, 0, 1): "┌",
            (1, 0, 0, 1): "└",
            (1, 1, 1, 0): "┤",
            (1, 1, 0, 1): "├",
            (0, 1, 1, 1): "┬",
            (1, 0, 1, 1): "┴",
            (1, 1, 1, 1): "┼",
        }.get((int(up), int(down), int(west), int(east)), "─")

    for i in range(rows):
        k = i - l0
        if 0 <= k < len(left):
            plain, painted = left[k]
            text = pad(cut(painted, lw), lw, right=True) + dim(" ──")
        else:
            text = " " * (lw + 3)
        text += dim(joint(i, len(left), l0, i == mid, True))
        text += dim("──▶ ") if i == mid and left else "    "
        if i == c0:
            text += paint("╔" + "═" * cw + "╗", color)
        elif i == c1:
            text += paint("╚" + "═" * cw + "╝", color)
        elif c0 < i < c1:
            line = center[i - c0 - 1]
            line = pad(" " + cut_left(line, cw - 1), cw)
            text += paint("║", color) + (bold(line) if i == c0 + 1 else dim(line)) + paint("║", color)
        else:
            text += " " * (cw + 2)
        text += dim(" ──") if i == mid and right else "   "
        text += dim(joint(i, len(right), r0, i == mid, False))
        k = i - r0
        if 0 <= k < len(right):
            text += dim("─▶ ") + right[k][1]
        say(text.rstrip())


def show_rows(rows):
    for r in rows:
        say(
            "  "
            + "".join(
                t if c is None else bold(t) if c == 0 else dim(t) if c == -1 else paint(t, "38;5;%d" % c) for t, c in r
            ).rstrip()
        )


def math_ceil(x):
    return int(x) + (x > int(x))
