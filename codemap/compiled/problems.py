"""Reads what the memory and thread checks found, and says it in plain words.

The checks are the compilers' own: AddressSanitizer, LeakSanitizer, UndefinedBehaviorSanitizer and ThreadSanitizer for
C and C++, and Go's race detector. Each writes long reports for experts. This keeps what you need to fix the problem:
what happened, where, and where that memory came from.
"""

import os
import re

from ..ui import plural

FRAME = re.compile(r"^\s*#\d+ (?:0x[0-9a-f]+ in )?(.*?)\s+((?:/|[A-Za-z]:)[^:\n]+|[^\s:()]+):(\d+)(?::\d+)?(?:\s|$)")
NAMED = re.compile(r"[\w$]+(\.[\w$]+)+(: .*)?$")
SHORT = re.compile(r"^(java\.(lang|util)|kotlin|System)\.")
GO_FRAME = re.compile(r"^\s+((?:/|[A-Za-z]:)[^:\n]+\.go):(\d+) \+0x")

MEMORY = {
    "heap-use-after-free": (
        "%s memory after it was freed",
        "Something still holds a pointer to memory that was already given back.",
    ),
    "heap-buffer-overflow": (
        "%s past the end of a block of memory",
        "Check the size it was given and the index or length used here.",
    ),
    "stack-buffer-overflow": (
        "%s past the end of a local array",
        "Check the array's size and the index or length used here.",
    ),
    "global-buffer-overflow": (
        "%s past the end of a global array",
        "Check the array's size and the index or length used here.",
    ),
    "container-overflow": ("%s past the end of a container", "The container is smaller than this expects."),
    "stack-use-after-return": (
        "%s a local variable of a function that already ended",
        "A pointer to a local variable was kept or returned.",
    ),
    "stack-use-after-scope": ("%s a local variable after its block ended", "A pointer to it was kept for too long."),
    "stack-buffer-underflow": ("%s before the start of a local array", "Check for a negative index."),
    "dynamic-stack-buffer-overflow": (
        "%s past the end of a local array",
        "Check the array's size and the index used here.",
    ),
    "double-free": ("Frees the same memory twice", "Two places think they own this memory."),
    "alloc-dealloc-mismatch": (
        "Frees memory the wrong way",
        "Match them up: new with delete, new[] with delete[], malloc with free.",
    ),
    "bad-free": ("Frees something that wasn't allocated", "Only what malloc or new returned can be freed."),
    "stack-overflow": ("Runs out of stack space", "Usually a function that keeps calling itself without stopping."),
    "SEGV": (
        "Uses a pointer that doesn't point to anything",
        "The pointer was never set, or what it pointed to is gone.",
    ),
    "strcpy-param-overlap": ("Copies memory onto itself", "Use memmove when the two parts overlap."),
    "memcpy-param-overlap": ("Copies memory onto itself", "Use memmove when the two parts overlap."),
    "allocation-size-too-big": (
        "Asks for an impossible amount of memory",
        "The size is probably negative or was never set.",
    ),
}
NULL = "Uses a pointer that is null", "Check it before using it, or find out why it was never set."
SIGNALS = {
    4: "an illegal instruction",
    6: "it gave up on purpose (abort)",
    7: "a bad memory access",
    8: "a division by zero or similar",
    11: "a bad memory access (segmentation fault)",
    5: "a trap",
}


class Problem:
    """One thing that went wrong. `info` is the function it's in, as the live map knows it: (file, line, name)."""

    def __init__(self, kind, title, info=None, line=0, advice="", more=()):
        self.kind, self.title, self.info, self.line, self.advice = kind, title, info, line, advice
        self.more = list(more)  # (label, function, line)
        self.count, self.bytes = 1, 0

    @property
    def key(self):
        return self.kind, self.info, self.line, self.title if self.kind not in ("leak", "null") else ""


class ProblemReader:
    """The checks print their reports among the program's own output. This picks them out again."""

    def __init__(self, copies):
        self.copies, self.open, self.done, self.said, self.stops = copies, {}, [], {}, []

    def heard(self, n, line):
        """Program n printed this line. True if it was part of a report, so it needn't be shown as output."""
        block = self.open.setdefault(n, [])
        if not block:
            if not re.search(r"^={18,}$|:\d+: runtime error: |^==\d+==(ERROR|WARNING): ", line):
                return bool(
                    re.match(
                        r"Found \d+ data race\(s\)$|Shadow bytes around |(=>|  )0x[0-9a-f]+: ?[ \[]?[0-9a-f]{2}\b|\w+Sanitizer:DEADLYSIGNAL$"
                        r"|==\d+==(ABORTING|Register values)|Exiting$",
                        line,
                    )
                )
            block.append(line)
            return True
        short, fenced = "runtime error: " in block[0], len(block[0]) == 18
        if short and not re.match(r"\s*(#\d+ .*)?$|0x[0-9a-f]+: note: | [0-9a-f]{2} |\s*\^", line):
            self.close(n)
            return self.heard(n, line)
        block.append(line)
        if line == block[0] if fenced else line.startswith("SUMMARY:") or short and not line.strip():
            self.close(n)
        elif len(block) > 1000:
            self.close(n)
        return True

    def gave_up(self, n, line):
        """A Rust or Go panic, or a Java exception nobody caught. These stay in the output; we only note them."""
        said = self.said.setdefault(n, ["", 0])
        m = re.search(r"panicked at (\S+?):(\d+):\d+:$", line)
        if m:  # Rust: the place comes first, then the reason
            self.said[n] = [m, 1]
            return
        if said[1] == 1:
            self.said[n] = ["", 0]
            return self.panic(line, said[0].group(1), int(said[0].group(2)))
        m = re.match(
            r"(?:panic|fatal error): (.*)|Exception in thread \"[^\"]*\" (.*)|Unhandled exception\. (.*)",
            line,
        )
        if m:  # Go, Java and C#: the reason comes first, then the steps that led there
            why = m.group(1) or m.group(3) or m.group(2)
            if m.group(2) is not None and not NAMED.match(why):
                why = None  # Gradle can put something else the program printed in the middle of this line
            self.said[n] = [why and SHORT.sub("", why), 40]
        elif said[1] and said[0] is None:
            self.said[n] = [SHORT.sub("", line) if NAMED.match(line) else None, said[1] - 1]
        elif said[1]:
            at = re.match(r"\s+((?:/|[A-Za-z]:)[^:]+\.go):(\d+)", line) or re.match(
                r"\s+at ([\w.$/]+)\(\w+\.java:(\d+)\)", line
            )
            at = at or re.match(r"\s+at .* in (.*\.cs):line (\d+)$", line)
            kt = re.match(r"\s+at (?:[\w.$@-]+/)*([\w.$]+)\((\w+\.kt):(\d+)\)", line)
            if kt:  # a Kotlin file can be in any folder, whatever its package is
                package = re.sub(r"\.?\w+\.[\w$]+$", "", kt.group(1)).replace(".", "/")
                paths = [package + "/" + kt.group(2)] * bool(package) + [kt.group(2)]
                hit = any(self.panic(said[0], p, int(kt.group(3))) for p in paths)
                self.said[n] = ["", 0] if hit else [said[0], said[1] - 1]
                return
            path = at and (
                at.group(1)
                if at.group(1).endswith((".go", ".cs"))
                else re.sub(r"(\$\w+)*\.[\w$<>]+$", "", at.group(1)).split("/")[-1].replace(".", "/") + ".java"
            )
            if at and self.panic(said[0], path, int(at.group(2))):
                self.said[n] = ["", 0]
            else:
                said[1] -= 1

    def panic(self, why, path, line):
        hit = self.place(path, line)
        if hit and "codemap" not in path.rsplit("/", 1)[-1]:
            self.stops.append(
                Problem(
                    "crash",
                    "Stopped: " + why,
                    hit[0],
                    hit[1],
                    "Nothing caught this, so it ended the program or this thread.",
                )
            )
        return bool(hit)

    def close(self, n):
        self.done.append("\n".join(self.open[n]) + "\n")
        self.open[n] = []

    def new(self, ended=False):
        """Problems found since last time."""
        out = []
        for n in list(self.open) if ended else ():
            self.close(n)
        while self.stops:
            out.append(self.stops.pop(0))
        while self.done:
            out += self.read(self.done.pop(0))
        return out

    # ── from a place in the copy to a function on the map ──
    def place(self, path, line):
        for copy in self.copies:
            base = os.path.realpath(copy.dir) + os.sep
            full = os.path.realpath(path) if os.path.isabs(path) else ""
            # Some builds name files from the folder they were compiled in, so those are matched by how they end.
            rel = (
                full[len(base) :].replace(os.sep, "/")
                if full.startswith(base)
                else copy.find(path, copy.dir)
                if not full
                else None
            )
            if rel in copy.p.files:
                inside = [p for p in copy.inserter.places.get(rel, ()) if p[0] <= line <= p[1]]
                if inside:
                    p = max(inside)
                    return (rel, p[0], p[2]), line
                return (rel, line, rel.rsplit("/", 1)[-1]), line
        return None

    def first(self, lines):
        """The first step of a stack that's in your code, not in a library."""
        for i, l in enumerate(lines):
            m = FRAME.match(l)
            if m:
                hit = self.place(m.group(2), int(m.group(3)))
            else:
                m = GO_FRAME.match(l)
                hit = self.place(m.group(1), int(m.group(2))) if m else None
            if hit:
                return hit
        return None

    def read(self, text):
        out = []
        for block in re.split(r"^(?:=====+)\n", text, flags=re.M):
            if "LeakSanitizer: detected" in block:
                out += self.leaks(block)
            elif "AddressSanitizer:" in block and "ERROR:" in block:
                out.append(self.memory(block))
            elif "ThreadSanitizer: SEGV" in block:
                out.append(self.memory(block))
            elif "ThreadSanitizer:" in block or "WARNING: DATA RACE" in block:
                out.append(self.race(block))
            out += self.undefined(block)
        return [p for p in out if p]

    def sections(self, block):
        """[(heading, stack lines)]: a report is a few headings, each followed by a stack."""
        out = []
        for l in block.split("\n"):
            stack = re.match(r"^\s*#\d+ ", l) or GO_FRAME.match(l) or re.match(r"^  [\w./*()\[\]{}-]+\(.*\)$", l)
            if stack:
                if out:
                    out[-1][1].append(l)
            elif l.strip():
                out.append((l.strip(), []))
        return out

    def memory(self, block):
        m = re.search(
            r"(?:Address|Thread)Sanitizer: (?:attempting )?(?:free on address which was not malloc|([\w-]+))", block
        )
        kind = m.group(1) or "bad-free"
        title, advice = MEMORY.get(kind, ("Memory problem: " + kind.replace("-", " "), ""))
        doing = "Writes" if re.search(r"^\s*(?:==\d+==)?.*\bWRITE\b", block, re.M) else "Reads"
        if "%s" in title:
            title = title % (
                {"Writes": "Writes to", "Reads": "Reads"}[doing]
                if "after it was freed" in title or "variable" in title
                else doing
            )
        if kind == "SEGV" and re.search(r"unknown address (?:0x0{8,}[0-9a-f]{0,4}\b|\(nil\))", block):
            kind, (title, advice) = "null", NULL
        parts, more = self.sections(block), []
        main = next((self.first(s) for _, s in parts if s), None)
        for heading, stack in parts:
            label = (
                "freed in"
                if re.match(r"freed by", heading)
                else "allocated in"
                if re.search(r"allocated by", heading)
                else ""
            )
            hit = self.first(stack) if label else None
            if hit:
                more.append((label,) + hit)
        m = re.search(
            r"is located (\d+) bytes (inside of|after|before|to the right of|to the left of) (\d+)-byte region", block
        )
        if m and m.group(2) != "inside of":
            title += " (%s bytes long)" % format(int(m.group(3)), ",")
        name = re.search(r"'(\w+)' \(line \d+\) <== Memory access|global variable '(\w+)", block)
        if name:
            title += ": " + (name.group(1) or name.group(2))
        info, line = main or (None, 0)
        return Problem(kind, title, info, line, advice, more)

    def leaks(self, block):
        out = []
        for heading, stack in self.sections(block):
            m = re.match(r"(Direct|Indirect) leak of (\d+) byte\(s\) in (\d+) object\(s\)", heading)
            hit = self.first(stack) if m else None
            if hit and m.group(1) == "Direct":  # indirect ones are only held by these, so they go when these do
                p = Problem("leak", "", hit[0], hit[1], "Nothing points to it any more, so it can never be freed.")
                p.bytes, p.count = int(m.group(2)), int(m.group(3))
                out.append(p)
        return out

    def race(self, block):
        kind = re.search(r"ThreadSanitizer: ([\w -]+?)(?: \(|$)", block, re.M)
        kind = kind.group(1).strip() if kind else "data race"
        parts = [(h, self.first(s)) for h, s in self.sections(block) if s]
        if any(
            "codemap_rec." in l for h, s in self.sections(block) if re.search(r"\b(read|write)\b", h, re.I) for l in s
        ):
            return None  # our own bookkeeping, not your code
        used = [
            (h, hit) for h, hit in parts if hit and re.match(r"(?:Atomic |Previous |atomic )*(?:read|write)\b", h, re.I)
        ]
        if "lock-order" in kind:
            title, advice = (
                "Could freeze: two locks are taken in a different order in different places",
                "Always take the locks in the same order.",
            )
        elif "data race" in kind or "DATA RACE" in block:
            title, advice = (
                "Two threads use the same memory at the same time",
                "Guard it with a lock, or make it atomic.",
            )
        else:
            title, advice = "Thread problem: " + kind, ""
        name = re.search(r"Location is global '([^']+)'", block)
        if name:
            title += ": " + name.group(1)
        first = used[0][1] if used else next((hit for _, hit in parts if hit), None)
        does = lambda h: "written in" if "rite" in h else "read in"
        info, line = first or (None, 0)
        return Problem(
            "race", title, info, line, advice, [(does(h),) + hit for h, hit in used] if len(used) > 1 else ()
        )

    def undefined(self, block):
        out = []
        for m in re.finditer(r"^(\S[^:\n]*):(\d+)(?::\d+)?: runtime error: (.*)$", block, re.M):
            said = m.group(3)
            hit = self.place(m.group(1), int(m.group(2)))
            title, advice = said[:1].upper() + said[1:], ""
            n = re.match(r"signed integer overflow: (.*) cannot be represented in type '(.*)'", said)
            if n:
                title, advice = (
                    "Number too big for its type: %s doesn't fit in %s" % n.groups(),
                    "Use a bigger type, or check before calculating.",
                )
            n = re.match(r"index (-?\d+) out of bounds for type '(.*)'", said)
            if n:
                title, advice = "Uses item %s of an array that is %s" % n.groups(), "Check the index before using it."
            kind = "null" if "null pointer" in said else "undefined"
            if kind == "null":
                title, advice = NULL
            if "division by zero" in said:
                title, advice = "Divides by zero", "Check the number first."
            if said.startswith("shift"):
                title, advice = "Shifts a number too far: " + said, ""
            if "insufficient space" in said:
                continue  # the memory check reports the same thing, and says more
            if "misaligned" in said:
                title, advice = (
                    "Reads a value from an address it can't start at",
                    "Copy it with memcpy instead of casting the pointer.",
                )
            if hit:
                out.append(Problem(kind, title, hit[0], hit[1], advice))
        return out


def crash(run, code, last):
    """A program that was stopped by the system rather than ending by itself."""
    why = SIGNALS.get(-code)
    if not why:
        return None
    return Problem(
        "crash", "%s crashed: %s" % (run, why), last, 0, "This is the last function it was in." if last else ""
    )


def leak_title(p):
    return "Never frees %s bytes (%s)" % (format(p.bytes, ","), plural(p.count, "block"))
