"""What the R, Elixir and Erlang readers share: adding functions, and giving each call to the code it's written in."""

from ..model import Fn


def add(f, name, kind, at, a, b, owner=None):
    """Adds a function, class or trigger that is named at `at` and reaches from `a` to `b`."""
    fn = Fn(name, f, f.line_at(at), kind, owner=owner, a=a, b=b)
    fn.end = f.line_at(max(a, b - 1))
    f.fns.append(fn)
    if owner is not None and kind == "method":
        owner.members.setdefault(name, fn)
    elif kind != "trigger":
        f.top.setdefault(name, fn)
    return fn


def innermost(f, spots):
    """[(function, spot)]: each spot, which starts with its position, and the smallest function around it."""
    order = sorted((fn for fn in f.fns if fn.kind not in ("class", "module")), key=lambda fn: (fn.a, -fn.b))
    stack, k, out = [], 0, []
    for spot in sorted(spots, key=lambda s: s[0]):
        while k < len(order) and order[k].a <= spot[0]:
            stack.append(order[k])
            k += 1
        while stack and stack[-1].b <= spot[0]:
            stack.pop()
        out.append((next((x for x in reversed(stack) if x.b > spot[0]), f.module), spot))
    return out


def set_up_triggers(p, f):
    """Whoever contains a trigger is the one that sets it up."""
    for t in f.fns:
        if t.kind == "trigger":
            around = [
                h for h in f.fns if h is not t and h.kind not in ("class", "module") and h.a <= t.a and h.b >= t.b
            ]
            p.edge(min(around, key=lambda h: h.b - h.a) if around else f.module, t, t.line, True, "sets up")
