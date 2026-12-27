"""Shared by every full-screen view: starting curses, colors and reading keys."""

import os
import sys

_pairs = {}


def basic_color(n):
    """The closest of the six basic colors, for terminals that only have those."""
    n -= 16
    rgb = [v and 55 + 40 * v for v in (n // 36, n // 6 % 6, n % 6)]
    top, low = max(rgb), min(rgb)
    if top - low < 40:
        return 7
    return sum(1 << i for i, v in enumerate(rgb) if v - low > (top - low) * 0.6) or 7


def start_curses(curses):
    """Returns color(n) for our 256-color numbers. 0 = bold, below 0 = dim."""
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    curses.start_color()
    curses.use_default_colors()
    pairs, rich = _pairs, curses.COLORS >= 256  # shared, so one screen opening another keeps its colors

    def color(n):
        if n <= 0:
            return curses.A_BOLD if n == 0 else curses.A_DIM
        if n not in pairs and len(pairs) < curses.COLOR_PAIRS - 2:
            pairs[n] = len(pairs) + 1
            curses.init_pair(pairs[n], n if rich else basic_color(n), -1)
        return curses.color_pair(pairs.get(n, 0))

    return color


def read_key(scr, curses):
    """One key press, or None if the wait ran out. Some terminals and SSH sessions send arrows as raw
    codes that curses doesn't translate, so those are read here instead of being taken for Esc."""
    try:
        k = scr.get_wch()
    except curses.error:
        return None
    if k != "\x1b":
        return k
    scr.timeout(25)
    try:
        if scr.get_wch() not in ("[", "O"):
            return k
        code = scr.get_wch()
        if code in ("5", "6"):
            scr.get_wch()
        return {
            "A": curses.KEY_UP,
            "B": curses.KEY_DOWN,
            "C": curses.KEY_RIGHT,
            "D": curses.KEY_LEFT,
            "5": curses.KEY_PPAGE,
            "6": curses.KEY_NPAGE,
        }.get(code)
    except curses.error:
        return k
    finally:
        scr.timeout(-1)


def in_terminal(run):
    try:
        import curses
    except ImportError:
        sys.exit(
            "On Windows this needs one extra package:  pip install windows-curses\n"
            "Or add --print to draw the map without it."
        )
    os.environ.setdefault("ESCDELAY", "25")
    try:
        curses.wrapper(run)
    except KeyboardInterrupt:
        pass


def report_screen(scr, curses, feed, what):
    """A written breakdown (timing or storage), on its own scrolling screen."""
    color, top = start_curses(curses), 0
    rows = what(feed).lines(max(60, scr.getmaxyx()[1] - 5))
    while True:
        h, w = scr.getmaxyx()
        scr.erase()
        top = max(0, min(top, len(rows) - (h - 3)))
        for y, r in enumerate(rows[top : top + h - 3]):
            x = 2
            for text, c in r:
                if x < w - 1:
                    try:
                        scr.addstr(y + 1, x, text[: w - 1 - x], 0 if c is None else color(c))
                    except curses.error:
                        pass
                x += len(text)
        try:
            scr.addstr(h - 1, 1, ("↑↓ scroll   r refresh   q back to the map")[: w - 2], curses.A_DIM)
        except curses.error:
            pass
        scr.refresh()
        scr.timeout(-1)
        k = read_key(scr, curses)
        if k in (curses.KEY_UP, "k"):
            top -= 1
        elif k in (curses.KEY_DOWN, "j"):
            top += 1
        elif k in (curses.KEY_NPAGE, " "):
            top += h - 4
        elif k == curses.KEY_PPAGE:
            top -= h - 4
        elif k == "r":
            feed.poll()
            rows = what(feed).lines(max(60, w - 5))
        elif k in ("q", "t", "d", "m", "b", "\x1b"):
            return
