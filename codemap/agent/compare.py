"""`codemap compare`: what changed between two saved runs."""

from collections import Counter, OrderedDict

from ..ui import ms, plural
from .answers import CUT, Answer, called, failures, gaps, name, outcome, printed, problem
from .runs import me
from .saved import safe

SLOWER, WORTH = 1.5, 0.005  # a change in time is worth a line from this many times, and this many seconds


def by_name(r):
    """{(file, name): its place now}. Lines move when code is edited, so they can't be used to match."""
    out = {}
    for info in r.seen:
        if info[0] != "@":
            out.setdefault((info[0], info[2]), info)
    return out


def compare(a, b):
    ans = Answer("Run %d compared with run %d" % (b.number, a.number), key="changes")
    ans.data.update(before=a.number, after=b.number, changes=[])

    def part(title, rows, kind, facts):
        if rows:
            ans.rows.append(title)
            ans.rows += ["  " + x for x in rows]
        ans.data["changes"] += [dict(f, kind=kind) for f in facts]

    if a.data["command"] != b.data["command"]:
        ans.before.append("These weren't the same command, so differences may come from that: %s / %s" % (safe(a.data["command"], 120), safe(b.data["command"], 120)))  # fmt: skip
    endings = lambda r: ", ".join("%s: %s" % (safe(e["name"]), "stopped by codemap" if e["code"] is None else "exit code %s" % e["code"]) for e in r.data["ended"])  # fmt: skip
    ans.before.append("Ended: %s" % endings(a) + (" -> %s" % endings(b) if endings(a) != endings(b) else " (both)"))
    ans.data["ended"] = [a.data["ended"], b.data["ended"]]

    # errors
    kinds = lambda r: OrderedDict((tuple(x.info[::2] for x in same[0]) + (same[0][0].gave,), same) for same in failures(r))  # fmt: skip
    old, new = kinds(a), kinds(b)
    say = lambda r, s: "%s FAILED%s given %s" % (r.label(s[0][0].info), " ×%d" % len(s) if len(s) > 1 else "", safe(s[0][0].given, 120) or "nothing")  # fmt: skip
    fact = lambda r, s: dict(function=name(s[0][0].info), at=r.where(s[0][0].info), times=len(s))
    gone, came = [s for k, s in old.items() if k not in new], [s for k, s in new.items() if k not in old]
    still = [s for k, s in new.items() if k in old]
    part("ERRORS GONE", [say(a, s) for s in gone], "error gone", [fact(a, s) for s in gone])
    part("NEW ERRORS", [say(b, s) for s in came], "new error", [fact(b, s) for s in came])
    part("ERRORS STILL THERE", [say(b, s) for s in still], "error still there", [fact(b, s) for s in still])

    # memory
    def ps(r):
        """The second of a kind in one function gets a number: its line can't tell it apart after an edit."""
        out, many = OrderedDict(), Counter()
        for p in r.problems:
            key = p["kind"], p["title"], p["fn"] and p["fn"][::2]
            many[key] += 1
            out[key + (many[key],)] = p
        return out

    old, new = ps(a), ps(b)
    for title, kind, r, left in (
        ("MEMORY PROBLEMS GONE", "memory problem gone", a, [p for k, p in old.items() if k not in new]),
        ("NEW MEMORY PROBLEMS", "new memory problem", b, [p for k, p in new.items() if k not in old]),
        ("MEMORY PROBLEMS STILL THERE", "memory problem still there", b, [p for k, p in new.items() if k in old]),
    ):
        part(title, [x for p in left for x in problem(r, p)[:2]], kind, [dict(title=problem(r, p)[0]) for p in left])

    # the same call, with another result
    fa, fb = by_name(a), by_name(b)
    ra, rb = results(a), results(b)
    rows, facts = [], []
    for key in sorted(rb, key=lambda k: bool(CUT.search(k[2]))):  # those that surely had the same input first
        if key in ra and set(ra[key]) != set(rb[key]):
            was, now = ra[key], rb[key]
            c = next(x for k, x in now.items() if k not in was) if set(now) - set(was) else next(iter(now.values()))
            before = "; ".join(OrderedDict.fromkeys(outcome(x) for x in list(was.values())[:3]))
            after = "; ".join(OrderedDict.fromkeys(outcome(x) for x in list(now.values())[:3]))
            if before == after:
                continue
            unsure = " (its input was shortened, so it may not be the same)" if CUT.search(c.given) else ""
            rows.append("%s %s: was %s, now %s%s" % (b.label(c.info), called(c), before.replace("-> ", ""), after.replace("-> ", ""), unsure))  # fmt: skip
            facts.append(dict(function=name(c.info), at=b.where(c.info), given=safe(c.given), input_shortened=bool(unsure), before=before.replace("-> ", ""), after=after.replace("-> ", ""), call=c.id))  # fmt: skip
    part(
        "GAVE BACK SOMETHING ELSE FOR THE SAME INPUT (self isn't shown, so it can be the reason)",
        rows,
        "result",
        facts,
    )

    # what ran
    rows, facts = [], []
    for title, r, names in (("only in run %d" % b.number, b, set(fb) - set(fa)), ("only in run %d" % a.number, a, set(fa) - set(fb))):  # fmt: skip
        for k in sorted(names):
            info = (fb if r is b else fa)[k]
            rows.append("%s %s, called %s" % (title, r.label(info), plural(r.seen[info], "time")))
            facts.append(dict(function=name(info), at=r.where(info), only_in=r.number, calls=r.seen[info]))
    for k in fb:
        if k in fa and a.seen[fa[k]] != b.seen[fb[k]]:
            n, m = a.seen[fa[k]], b.seen[fb[k]]
            rows.append("%s called %s -> %s" % (b.label(fb[k]), format(n, ","), plural(m, "time")))
            facts.append(dict(function=name(fb[k]), at=b.where(fb[k]), calls=[n, m]))
    part("WHAT RAN", rows, "calls", facts)

    # stored
    sa, sb = {i[2:]: n for i, n in a.kept.items()}, {i[2:]: n for i, n in b.kept.items()}
    rows, facts = [], []
    count = lambda n: ", ".join("%s ×%d" % (op, n[op]) for op in n if n[op]) or "nothing"
    for k in list(sb) + [k for k in sa if k not in sb]:
        x, y = sa.get(k, Counter()), sb.get(k, Counter())
        if +x != +y:
            rows.append("%s in %s: %s -> %s" % (safe(k[1]), safe(k[0]), count(x), count(y)))
            facts.append(dict(name=safe(k[1]), place=safe(k[0]), before=dict(x), after=dict(y)))
    part("STORED", rows, "stored", facts)

    # time
    rows, facts = [], []
    whole = (a.data["took"], b.data["took"])
    if not (a.data["stopped"] or b.data["stopped"]):
        ans.before.append("Took %s -> %s from start to end." % (ms(whole[0]), ms(whole[1])))
        ans.data["seconds"] = [round(t, 3) for t in whole]
    ta, tb = a.times.whole, b.times.whole
    for k in fb:
        if k in fa and fa[k] in ta and fb[k] in tb:
            x, y = ta[fa[k]], tb[fb[k]]
            guess = fa[k] in a.times.guesses or fb[k] in b.times.guesses
            if abs(x - y) > max(WORTH, 0.02 * max(whole)) and max(x, y) > (2 * SLOWER if guess else SLOWER) * min(x, y):
                rows.append((abs(x - y), "%s %s%s -> %s, %s" % (b.label(fb[k]), "about " if guess else "", ms(x), ms(y), "FASTER" if y < x else "SLOWER")))  # fmt: skip
                facts.append(
                    dict(
                        function=name(fb[k]), at=b.where(fb[k]), own_seconds=[round(x, 6), round(y, 6)], estimated=guess
                    )
                )
    part("TIME RIGHT IN EACH FUNCTION (all its calls together)", [x for _, x in sorted(rows, reverse=True)], "time", facts)  # fmt: skip

    if rows and (a.problems or b.problems):
        ans.rows.append(
            "  (writing the reports about memory problems took time too, so less time may only mean fewer reports)"
        )

    # printed
    pa, pb = printed(a), printed(b)
    if pa != pb:
        was, now = Counter(pa), Counter(pb)
        gone, came = list((was - now).elements()), list((now - was).elements())
        rows = ["- " + safe(l, 200) for l in gone[:8]] + ["+ " + safe(l, 200) for l in came[:8]]
        if len(gone) > 8 or len(came) > 8:
            rows.append("and more: %s show %d output, %s show %d output" % (me(), a.number, me(), b.number))
        part("PRINTED (- before, + after)", rows, "printed", [dict(gone=gone[:8], came=came[:8])] if rows else [])
    if not ans.rows:
        ans.rows.append("Nothing changed that I can see: the same functions ran as often, with the same results.")
    ans.data["not_recorded"] = [safe(g) for g in OrderedDict.fromkeys(gaps(a, "compare") + gaps(b, "compare"))]
    ans.after.append("Times differ a little from run to run, so small changes are left out.")  # fmt: skip
    if counted(a) or counted(b):
        ans.after.append("Calls that repeat very fast are only counted, so their results aren't compared.")
    return ans


def results(r):
    """{(file, name, what it was given): {how it ended: the call}}"""
    out = OrderedDict()
    for c in r.calls.values():
        if c.info[0] != "@" and c.how in ("gives back", "fails"):
            out.setdefault((c.info[0], c.info[2], c.given), OrderedDict()).setdefault((c.how, c.gave), c)
    return out


def counted(r):
    return sum(n for i, n in r.seen.items() if i[0] != "@") > sum(1 for c in r.calls.values() if c.info[0] != "@")
