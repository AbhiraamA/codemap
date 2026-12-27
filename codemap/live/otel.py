"""Reads OpenTelemetry data, for programs in languages without a recorder of ours."""

import json


def protobuf(data):
    """Reads the standard protobuf format: yields (field number, value)."""
    i, n = 0, len(data)

    def number():
        nonlocal i
        shift = out = 0
        while True:
            b = data[i]
            i += 1
            out |= (b & 127) << shift
            if b < 128:
                return out
            shift += 7

    while i < n:
        tag = number()
        kind = tag & 7
        if kind == 0:
            yield tag >> 3, number()
        elif kind in (1, 5):
            size = 8 if kind == 1 else 4
            yield tag >> 3, data[i : i + size]
            i += size
        elif kind == 2:
            size = number()
            yield tag >> 3, data[i : i + size]
            i += size
        else:
            raise ValueError("not protobuf")


def otel_spans(body, is_json):
    """OpenTelemetry trace data -> [{service, name, id, parent, start, end, attrs, failed}]"""
    out = []
    if is_json:

        def attrs(items):
            return {a.get("key"): next(iter((a.get("value") or {}).values()), "") for a in items or ()}

        for rs in json.loads(body).get("resourceSpans", ()):
            res = attrs((rs.get("resource") or {}).get("attributes"))
            for ss in rs.get("scopeSpans", ()):
                for s in ss.get("spans", ()):
                    out.append(
                        dict(
                            res=res,
                            name=s.get("name", ""),
                            id=s.get("spanId", ""),
                            parent=s.get("parentSpanId", ""),
                            start=int(s.get("startTimeUnixNano", 0)) / 1e9,
                            end=int(s.get("endTimeUnixNano", 0)) / 1e9,
                            attrs=attrs(s.get("attributes")),
                            failed=(s.get("status") or {}).get("code") in (2, "STATUS_CODE_ERROR"),
                        )
                    )
        return out

    def attr(raw):
        key, val = "", ""
        for f, v in protobuf(raw):
            if f == 1:
                key = v.decode("utf-8", "replace")
            elif f == 2:
                for g, w in protobuf(v):
                    val = w.decode("utf-8", "replace") if g == 1 else w if g in (2, 3) else ""
        return key, val

    for f, rs in protobuf(body):
        res = {}
        for g, v in protobuf(rs):
            if g == 1:
                res = dict(attr(w) for h, w in protobuf(v) if h == 1)
            elif g == 2:
                for h, raw in protobuf(v):
                    if h != 2:
                        continue
                    s = dict(res=res, name="", id="", parent="", start=0, end=0, attrs={}, failed=False)
                    for k, w in protobuf(raw):
                        if k == 2:
                            s["id"] = w.hex()
                        elif k == 4:
                            s["parent"] = w.hex()
                        elif k == 5:
                            s["name"] = w.decode("utf-8", "replace")
                        elif k in (7, 8):
                            s["start" if k == 7 else "end"] = int.from_bytes(w, "little") / 1e9
                        elif k == 9:
                            a, b = attr(w)
                            s["attrs"][a] = b
                        elif k == 15:
                            s["failed"] = any(a == 3 and b == 2 for a, b in protobuf(w))
                    out.append(s)
    return out
