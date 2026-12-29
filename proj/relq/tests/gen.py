"""Random plans and random event scripts, plus order-insensitive table comparison."""
import math
import random

from relq import BOOL, F64, I64, STR, col, count, if_else, lit, source

NUM = (I64, F64)
SOURCES = {
    "ev": dict(schema={"k": STR, "g": I64, "ts": I64, "x": F64, "n": I64, "b": BOOL}, key=None),
    "kv": dict(schema={"id": I64, "k": STR, "g": I64, "ts": I64, "y": F64, "b": BOOL}, key="id"),
}


def value(r: random.Random, ty):
    if r.random() < 0.12:
        return None
    if ty == I64:
        return r.randint(-3, 6)
    if ty == F64:
        return r.choice([math.nan, math.inf, -math.inf]) if r.random() < 0.06 else r.randint(-20, 20) / 4
    return r.random() < 0.5 if ty == BOOL else r.choice(["a", "b", "", "é`\\\"\n"])


def scalar(r, schema, ty, depth):
    """Every float here is a small dyadic rational, so sums are exact in any order."""
    cols = [c for c, t in schema.items() if t == ty]
    if depth == 0 or r.random() < 0.25:
        if cols and r.random() < 0.8:
            return col(r.choice(cols))
        v = value(r, ty)
        return if_else(lit(True), lit(None), {I64: 0, F64: 0.0, BOOL: False, STR: ""}[ty]) if v is None or v != v else lit(v)
    sub = lambda t: scalar(r, schema, t, depth - 1)  # noqa: E731
    if r.random() < 0.2:
        return if_else(sub(BOOL), sub(ty), sub(ty))
    if ty == BOOL:
        op = r.choice(["and", "or", "not", "null", "cmp", "cmp", "eq", "in"])
        if op == "not":
            return ~sub(BOOL)
        if op == "null":
            return sub(r.choice([I64, F64, BOOL, STR])).is_null()
        if op == "in":
            t = r.choice([I64, STR])
            return sub(t).is_in(v for v in (value(r, t) for _ in range(r.randint(0, 3))) if v is not None)
        if op == "cmp":
            a, b = sub(r.choice(NUM)), sub(r.choice(NUM))
            return r.choice([a < b, a <= b, a > b, a >= b])
        if op == "eq":
            t = r.choice([I64, F64, BOOL, STR])
            return sub(t) == sub(t) if r.random() < 0.5 else sub(t) != sub(t)
        return sub(BOOL) & sub(BOOL) if op == "and" else sub(BOOL) | sub(BOOL)
    if ty == STR:
        return sub(STR).fill_null("z")
    if ty == F64 and r.random() < 0.3:
        return sub(r.choice(NUM)) / r.choice([0, 2, -4, 0.5])
    a, b = sub(ty), sub(ty if ty == I64 else r.choice(NUM))
    if ty == I64 and r.random() < 0.2:
        return a.bucket(r.choice([1, 2, 5]))
    return r.choice([lambda: a + b, lambda: a - b, lambda: a * b])()


def rel(r, depth):
    if depth == 0:
        n = r.choice(list(SOURCES))
        return source(n, **SOURCES[n])
    a = rel(r, depth - 1)
    s = a.schema
    keys = [c for c, t in s.items() if t != F64]
    op = r.choice(["filter", "select", "agg", "agg", "join", "join", "asof", "union"])
    if op == "filter":
        return a.filter(scalar(r, s, BOOL, 3))
    if op == "select":
        keep = r.sample(list(s), r.randint(1, len(s)))
        return a.select(*keep, **{f"e{depth}{i}": scalar(r, s, r.choice([I64, F64, BOOL, STR]), 3) for i in range(r.randint(0, 3))})
    if op == "union":
        return a.union(a.filter(scalar(r, s, BOOL, 2)), a)
    if op == "agg":
        return aggregate(r, a, r.sample(keys, min(len(keys), r.randint(0, 2))), depth)
    b = rel(r, r.randint(0, depth - 1))  # may share a subplan with `a`: a diamond
    b = b.select(**{f"{c}_{depth}": col(c) for c in b.schema})
    t = b.schema
    pairs = [(x, y) for x in keys for y in t if s[x] == t[y]]
    if op == "join":
        return a.join(b, on=r.sample(pairs, min(len(pairs), r.randint(1, 2))), how=r.choice(["inner", "left"])) if pairs else a
    times = [p for p in pairs if s[p[0]] == I64]
    if not times:
        return a
    on = r.choice(times)
    by = [p for p in r.sample(pairs, min(len(pairs), r.randint(0, 2))) if p[1] != on[1]]
    by = list({p[1]: p for p in by}.values())
    b = aggregate(r, b, [on[1], *(p[1] for p in by)], depth * 10)  # makes (by, on) unique
    return a.asof_join(b, on=on, by=by)


def aggregate(r, a, keys, depth):
    s = a.schema
    out = {}
    for i in range(r.randint(1, 3)):
        e = scalar(r, s, r.choice(NUM), 1)
        out[f"a{depth}{i}"] = r.choice([count(), e.sum(), e.min(), e.max(), e.count()])
    return a.group_by(*keys).agg(**out)


def script(r, cycles):
    for _ in range(cycles):
        ups, dels = {}, {}
        for n, d in SOURCES.items():
            if r.random() < 0.3:
                continue
            rows = [{c: value(r, t) for c, t in d["schema"].items()} for _ in range(r.randint(0, 5))]
            if d["key"]:
                for row in rows:
                    row["id"] = r.randint(0, 7)
                if r.random() < 0.6:
                    dels[n] = [{"id": r.randint(0, 7)} for _ in range(r.randint(0, 3))]
            ups[n] = rows
        yield ups, dels


def canon(t):
    f = lambda v: float(f"{v:.10g}") + 0.0 if isinstance(v, float) else v  # noqa: E731
    return sorted((tuple(f(v) for v in row.values()) for row in t.to_pylist()),
                  key=lambda row: [(v is not None, str(type(v)), v if v is not None else 0) for v in row])
