"""Understands enough SQL to say which table a statement touches, and what it does to it."""

import re
from collections import OrderedDict

from ..recorders.python_recorder import SECRET
from ..ui import plural

SQL_SKIP = re.compile(r"(?i)^(sqlite_|pg_|information_schema|sqlalchemy_|dual$|__)")
NAME = r'(?:[`"\[]?[\w$]+[`"\]]?\s*\.\s*)*[`"\[]?([\w$]+)[`"\]]?'


def split_values(text):
    """Splits on commas that aren't inside quotes or brackets."""
    out, depth, cur, quote = [], 0, "", None
    for ch in text:
        if quote:
            cur += ch
            if ch == quote:
                quote = None
            continue
        if ch in "'\"`":
            quote = ch
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    return out + [cur.strip()] if cur.strip() or out else out


def read_sql(sql, params=()):
    """-> [(op, table, what)] where op is 'saves', 'reads', 'changes' or 'deletes'."""
    sql = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.S)
    sql = re.sub(r"\s+", " ", sql).strip().rstrip(";")
    sql = re.sub(
        r"(?i)\b(extract|substring|trim|overlay)\s*\([^()]*\)", r"\1()", sql
    )  # "from" inside these isn't a table
    params, turn = list(params or ()), [0]

    def fill(v, column=""):
        """Put the real value where the placeholder is, and never show a secret."""
        v = v.strip()
        m = re.match(r"^(?:\?|%s|\$(\d+)|%\((\w+)\)s|[:@](\w+))(?:::[\w\[\] ]+)?$", v)
        if m:
            i = int(m.group(1)) - 1 if m.group(1) else turn[0]
            turn[0] += 1
            v = params[i] if 0 <= i < len(params) else "…"
        if SECRET.search(column.strip('`"[] ')):
            return "•••"
        return v if len(v) <= 30 else v[:28] + "…"

    hidden = set(
        re.findall(
            r"(?i)(?:\bwith|,)\s+(?:recursive\s+)?(\w+)(?:\s*\([^)]*\))?\s+as\s+(?:not\s+)?(?:materialized\s+)?\(", sql
        )
    )
    m = re.search(
        r"(?i)\b(?:insert(?:\s+or\s+\w+)?|replace)\s+into\s+" + NAME + r"\s*(?:as \w+\s*)?(?:\(([^)]*)\))?(.*)$", sql
    )
    if m and not SQL_SKIP.match(m.group(1)):
        cols = [c.strip(' `"[]') for c in (m.group(2) or "").split(",") if c.strip()]
        v = re.search(r"(?i)\bvalues?\s*(\(.*)$", m.group(3) or "")
        rows, what = 1, ""
        if v:
            body, depth, end = v.group(1), 0, 0
            quote = None
            for i, ch in enumerate(body):
                if quote:
                    quote = None if ch == quote else quote
                elif ch in "'\"":
                    quote = ch
                else:
                    depth += {"(": 1, ")": -1}.get(ch, 0)
                    if depth == 0 and ch == ")":
                        end = i
                        break
            vals = split_values(body[1:end])
            rows = 1 + len(re.findall(r"\)\s*,\s*\(", body[end:]))
            if cols and len(cols) == len(vals):
                what = ", ".join("%s=%s" % (c, fill(x, c)) for c, x in list(zip(cols, vals))[:5]) + (
                    ", …" if len(cols) > 5 else ""
                )
            else:
                what = ", ".join(cols[:5]) or plural(len(vals), "value")
        else:
            what = ", ".join(cols[:5]) or "rows from another table"
        return [("saves", m.group(1), what + ("  (%d rows)" % rows if rows > 1 else ""))]

    def where(text):
        m = re.search(r"(?i)\bwhere\b(.*?)(?:\b(?:order by|group by|limit|returning|having|for update)\b|$)", text)
        if not m:
            return ""
        bits = []
        for part in re.split(r"(?i)\s+and\s+", m.group(1).strip(" ()"))[:3]:
            p = re.match(r"^\(*" + NAME + r"\s*(=|<>|!=|<=?|>=?|like|ilike|in)\s*(.+?)\)*$", part.strip(), re.I)
            bits.append(
                "%s %s %s" % (p.group(1), p.group(2).lower(), fill(p.group(3), p.group(1)))
                if p and p.group(2).lower() != "in"
                else "%s in a list" % p.group(1)
                if p
                else "…"
            )
        return "where " + " and ".join(bits)

    m = re.search(r"(?i)\bupdate\s+(?:only\s+)?" + NAME + r"\s+(?:as\s+\w+\s+|\w+\s+)?set\s+(.*)$", sql)
    if m and not SQL_SKIP.match(m.group(1)):
        sets = re.split(r"(?i)\bwhere\b", m.group(2))[0]
        pairs = [re.match(r"^\s*" + NAME + r"\s*=\s*(.+)$", x) for x in split_values(sets)]
        what = ", ".join("%s=%s" % (p.group(1), fill(p.group(2), p.group(1))) for p in pairs[:4] if p)
        return [("changes", m.group(1), (what + "  " + where(m.group(2))).strip())]
    m = re.search(r"(?i)\bdelete\s+from\s+(?:only\s+)?" + NAME, sql)
    if m and not SQL_SKIP.match(m.group(1)):
        return [("deletes", m.group(1), where(sql))]
    if re.search(r"(?i)\bselect\b", sql):
        tables = [
            t
            for t in re.findall(r"(?i)\b(?:from|join)\s+(?:only\s+|lateral\s+)?" + NAME + r"(?!\s*\()", sql)
            if t.lower() not in {h.lower() for h in hidden} and not SQL_SKIP.match(t)
        ]
        return [("reads", t, where(sql) if i == 0 else "joined") for i, t in enumerate(OrderedDict.fromkeys(tables))][
            :4
        ]
    return []
