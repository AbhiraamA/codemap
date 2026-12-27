"""Spots what sets code off from outside: web routes, timers, events, main programs."""

import re

HTTP_VERBS = {"get", "post", "put", "delete", "patch", "all", "ws", "head", "options"}


class Triggers:
    """Finds what sets code off. Mixed into BraceReader."""

    def make_trigger(self, f, group, label, at, a, b):
        t = self.add(f, label, "trigger", at, a, b)
        self.p.trigger(group, label, f, t.line, t)
        return t

    def next_fn(self, f, pos):
        after = [fn for fn in f.fns if fn.kind in ("func", "method") and fn.a >= pos]
        return min(after, key=lambda fn: fn.a) if after else None

    def find_triggers(self, f):
        text, code, br, p = f.text, f.code, f.br, self.p
        live = lambda m: code[m.start()].strip()
        if f.lang == "js":
            for m in re.finditer(
                r"([\w$)\]]+)\s*\.\s*(get|post|put|delete|patch|all|ws|use|on|once|addEventListener|schedule)"
                r"\s*\(\s*(['\"`])([^'\"`\n]*)\3\s*,",
                text,
            ):
                if not live(m):
                    continue
                recv, verb, arg = m.group(1), m.group(2), m.group(4)
                k = code.find("(", m.end(2))
                end = br.close.get(k, len(code)) + 1
                if verb in HTTP_VERBS:
                    if arg[:1] in ("/", "*") and re.search(r"(?i)(app|rout|server|api|fastify|hono)", recv):
                        self.make_trigger(f, "Web requests", "%s %s" % (verb.upper(), arg), m.start(), k, end)
                elif verb == "use":
                    if arg[:1] == "/":
                        self.make_trigger(f, "Web requests", "mount %s" % arg, m.start(), k, end)
                elif verb == "schedule":
                    self.make_trigger(f, "Background jobs", "cron %s" % arg, m.start(), k, end)
                else:
                    self.make_trigger(f, "Events", "%s '%s'" % (recv, arg), m.start(), k, end)
            for m in re.finditer(r"\b(setInterval|createServer)\s*\(", code):
                k = m.end() - 1
                if m.group(1) == "setInterval":
                    self.make_trigger(f, "Background jobs", "repeating timer", m.start(), k, br.close.get(k, k) + 1)
                elif br.close.get(k, k) > k + 1:
                    self.make_trigger(f, "Web requests", "every HTTP request", m.start(), k, br.close.get(k, k) + 1)
            for m in re.finditer(r"@(Get|Post|Put|Delete|Patch)\(\s*(?:['\"]([^'\"]*)['\"])?\s*\)", text):
                fn = self.next_fn(f, m.end())
                if live(m) and fn:
                    p.trigger(
                        "Web requests", "%s /%s" % (m.group(1).upper(), (m.group(2) or "").lstrip("/")), f, fn.line, fn
                    )
            m = re.search(r"(?:^|/)app/(.*?)/?route\.[jt]sx?$", f.rel) or re.search(
                r"(?:^|/)pages/(api/.*)\.[jt]sx?$", f.rel
            )
            if m:
                verbs = [v for v in ("GET", "POST", "PUT", "PATCH", "DELETE") if v in f.top]
                for v in verbs:
                    p.trigger("Web requests", "%s /%s" % (v, m.group(1)), f, f.top[v].line, f.top[v])
                if not verbs and f.default in f.top:
                    p.trigger("Web requests", "ANY /" + m.group(1), f, f.top[f.default].line, f.top[f.default])
        elif f.lang == "go":
            for m in re.finditer(
                r"\b\w+\.(HandleFunc|Handle|GET|POST|PUT|DELETE|PATCH|Get|Post|Put|Delete|Patch)\s*\(\s*\"([^\"\n]*)\"\s*,",
                text,
            ):
                if live(m) and "/" in m.group(2):
                    k = code.find("(", m.end(1))
                    verb = "" if m.group(1).startswith("Handle") else m.group(1).upper() + " "
                    self.make_trigger(f, "Web requests", verb + m.group(2), m.start(), k, br.close.get(k, k) + 1)
        elif f.lang in ("java", "kt"):
            for m in re.finditer(
                r"@(?:(Get|Post|Put|Delete|Patch|Request)Mapping|(Scheduled|EventListener|KafkaListener|RabbitListener))\b"
                r"(?:\s*\(\s*(?:\w+\s*=\s*)?\{?\s*\"([^\"]*)\")?",
                text,
            ):
                fn = self.next_fn(f, m.end())
                between = text[m.end() : fn.a] if fn else ""
                if not live(m) or not fn or re.search(r"\b(class|interface)\b", between):
                    continue
                if m.group(1):
                    verb = "ANY" if m.group(1) == "Request" else m.group(1).upper()
                    p.trigger("Web requests", "%s %s" % (verb, m.group(3) or "/"), f, fn.line, fn)
                else:
                    p.trigger(
                        "Background jobs" if m.group(2) == "Scheduled" else "Events", "@" + m.group(2), f, fn.line, fn
                    )
        elif f.lang == "cs":
            for m in re.finditer(r"\[Http(Get|Post|Put|Delete|Patch)(?:\(\s*\"([^\"]*)\")?", text):
                fn = self.next_fn(f, m.end())
                if live(m) and fn:
                    p.trigger("Web requests", "%s %s" % (m.group(1).upper(), m.group(2) or "/"), f, fn.line, fn)
            for m in re.finditer(r"\.Map(Get|Post|Put|Delete|Patch)\s*\(\s*\"([^\"]*)\"", text):
                k = code.find("(", m.start())
                self.make_trigger(
                    f, "Web requests", "%s %s" % (m.group(1).upper(), m.group(2)), m.start(), k, br.close.get(k, k) + 1
                )
        elif f.lang == "php":
            for m in re.finditer(r"\bRoute::(get|post|put|delete|patch)\s*\(\s*['\"]([^'\"]*)['\"]", text):
                k = code.find("(", m.end(1))
                self.make_trigger(
                    f,
                    "Web requests",
                    "%s /%s" % (m.group(1).upper(), m.group(2).lstrip("/")),
                    m.start(),
                    k,
                    br.close.get(k, k) + 1,
                )
        if f.lang in ("go", "rs", "c", "java", "kt", "cs"):
            for fn in f.fns:
                if fn.name in ("main", "Main") and fn.kind in ("func", "method"):
                    if f.lang == "go" and not re.search(r"^package\s+main\b", code, re.M):
                        continue
                    p.trigger("Main programs", "main() in " + f.rel, f, fn.line, fn)
        elif f.lang == "js" and (f.src.startswith("#!") or "require.main === module" in f.src):
            p.trigger("Main programs", "node " + f.rel, f, 1, f.module)
