"""Show what a relation compiles to: the plan, or equivalent pandas source.

The source is for reading and for taking elsewhere. The pandas *backend* interprets the plan
directly and stays the reference; tests/test_explain.py checks the two against each other.
"""
from . import ir

OPS = {"add": "+", "sub": "-", "mul": "*", "div": "/", "eq": "==", "ne": "!=", "lt": "<", "le": "<=", "gt": ">", "ge": ">=", "and": "&", "or": "|"}
DT = {"i64": "Int64", "f64": "Float64", "bool": "boolean", "str": "string"}
ARITH, CMP = {"add", "sub", "mul", "div"}, {"eq", "ne", "lt", "le", "gt", "ge"}


def show(x: ir.X) -> str:
    a = [show(e) for e in x.args]
    match x.op:
        case "col": return x.val
        case "lit": return "null" if x.val is None else repr(x.val) if x.ty == "str" else x.val
        case "in": return f"{a[0]} in {x.val if len(x.val) < 60 else '[...]'}"
        case "f64": return f"f64({a[0]})"
        case "bucket": return f"bucket({a[0]}, {a[1]})"
        case "not": return f"not {a[0]}"
        case "is_null": return f"{a[0]} is null"
        case "if": return f"if({a[0]}, {a[1]}, {a[2]})"
    return f"({a[0]} {OPS[x.op]} {a[1]})"


def plan(p: ir.Plan) -> str:
    out = []
    for i, n in enumerate(p.nodes):
        ins = ", ".join(f"#{p.index[x]}" for x in n.inputs)
        match n:
            case ir.Source():
                d = f"Source {n.name}" + (f" key={list(n.key)}" if n.key else " append-only")
            case ir.Filter():
                d = f"Filter {ins}: {show(n.pred)}"
            case ir.Select():
                keep = [c for c, x in n.cols if x.op == "col" and x.val == c]
                new = [f"{c} = {show(x)}" for c, x in n.cols if c not in keep]
                d = f"Select {ins}: " + "; ".join(([", ".join(keep)] if keep else []) + new)
            case ir.AggBy():
                d = f"AggBy {ins}: by {list(n.keys)}; " + "; ".join(f"{a.out} = {a.f}({a.col or ''})" for a in n.aggs)
            case ir.Join():
                d = f"Join {ins}: {n.how}, " + " and ".join(f"left.{a} == right.{b}" for a, b in n.on)
            case ir.Asof():
                d = f"Asof {ins}: latest right.{n.on[1]} <= left.{n.on[0]}" + "".join(f", left.{a} == right.{b}" for a, b in n.by)
            case ir.Union():
                d = f"Union {ins}"
            case ir.Final():
                from .final import waits
                d = f"Final {ins}: {waits(n)}"
        out.append(f"#{i:<2} {d}")
    return "\n".join(out)


HEAD = '''import numpy as np
import pandas as pd

def null_nan(s):  # an undefined float result is null
    return s.mask(np.isnan(s.to_numpy("float64", na_value=np.nan)))
'''


class _Pandas:
    def __init__(self, p: ir.Plan):
        self.p, self.nan = p, False

    def const(self, x, t):
        v = "pd.NA" if x.val is None else self.scalar(x)
        return f'pd.Series({v}, index={t}.index, dtype="{DT[x.ty]}")'

    def scalar(self, x):
        if x.ty == "f64":
            return f'float("{x.val}")' if "inf" in x.val else x.val
        return {"i64": x.val, "bool": x.val.capitalize(), "str": repr(x.val)}[x.ty]

    def raw(self, x: ir.X, t: str, bare: bool = False) -> str:
        """May still hold NaN; `val` clears it wherever that could be seen."""
        if x.op == "col":
            return f'{t}["{x.val}"]'
        if x.op == "lit":
            return self.const(x, t)
        if x.op == "f64":
            return f'{self.raw(x.args[0], t)}.astype("Float64")'
        if x.op == "bucket":
            v = self.raw(x.args[0], t)
            return f"({v} - {v} % {x.args[1].val})"
        if x.op in OPS:
            f = self.raw if x.op in ARITH else self.val
            l, r = x.args
            b = self.scalar(r) if r.op == "lit" and r.val is not None else f(r, t)
            s = f"({f(l, t)} {OPS[x.op]} {b})"
            # comparing strings yields an Arrow bool, which does not combine with nullable booleans
            return f'{s}.astype("boolean")' if l.ty == "str" and not bare else s
        a = x.args
        if x.op == "not":
            return f"(~{self.val(a[0], t)})"
        if x.op == "in":
            v = self.val(a[0], t)
            return f'{v}.isin({x.val}).astype("boolean").mask({v}.isna())'
        if x.op == "is_null":
            return f'{self.val(a[0], t)}.isna().astype("boolean")'
        return f"{self.raw(a[1], t)}.where({self.val(a[0], t)}.fillna(False).astype(bool), {self.raw(a[2], t)})"

    def val(self, x: ir.X, t: str, bare: bool = False) -> str:
        def risky(e):
            return e.op in ARITH or e.op == "if" and any(map(risky, e.args[1:]))
        if x.ty == "f64" and risky(x):
            self.nan = True
            return f"null_nan({self.raw(x, t)})"
        return self.raw(x, t, bare)

    def node(self, n: ir.Node, o: str, t: list[str]) -> str:
        q = lambda cs: "[" + ", ".join(f'"{c}"' for c in cs) + "]"  # noqa: E731
        match n:
            case ir.Source():
                types = ", ".join(f'"{c}": "{DT[ty]}"' for c, ty in n.schema)
                return f"{o} = pd.DataFrame({n.name}, columns={q(n.names)}).astype({{{types}}})"
            case ir.Filter():
                return f"{o} = {t[0]}[{self.val(n.pred, t[0], bare=True)}]  # a null condition counts as false"
            case ir.Select():
                if all(x.op == "col" and x.val == c for c, x in n.cols):
                    return f"{o} = {t[0]}[{q(n.names)}]"
                same = [c for c, x in n.cols if x.op == "col" and x.val == c]
                new = [(c, x) for c, x in n.cols if c not in same]
                if same == n.inputs[0].names and all(c.isidentifier() for c, _ in new):
                    return f"{o} = {t[0]}.assign(" + ", ".join(f"{c}={self.val(x, t[0])}" for c, x in new) + ")"
                return f"{o} = pd.DataFrame({{\n" + "".join(f'    "{c}": {self.val(x, t[0])},\n' for c, x in n.cols) + "})"
            case ir.AggBy():
                if not n.aggs:
                    return f"{o} = {t[0]}[{q(n.keys)}].drop_duplicates()"
                by = q(n.keys) if n.keys else f"np.zeros(len({t[0]}))"
                s = f"g = {t[0]}.groupby({by}, dropna=False, sort=False)  # keep the null group\n{o} = pd.DataFrame({{\n"
                for a in n.aggs:
                    e = {"n": 'g.size().astype("Int64")', "sum": f'g["{a.col}"].sum(min_count=1)'}.get(a.f, f'g["{a.col}"].{a.f}()')
                    if a.f == "sum" and n.types[a.out] == "f64":
                        self.nan, e = True, f"null_nan({e})"
                    s += f'    "{a.out}": {e},\n'
                return s + "})" + (".reset_index()" if n.keys else ".reset_index(drop=True)")
            case ir.Union():
                return f"{o} = pd.concat([{', '.join(t)}], ignore_index=True)"
        l, r = t
        k = len(n.inputs[0].schema)
        pay = n.names[k:]
        on = n.on if isinstance(n, ir.Join) else n.by
        keys = [f"_k{i}" for i in range(len(on))]
        left = [f'_k{i}={l}["{a}"]' for i, (a, _) in enumerate(on)]
        right = [f'"_k{i}": {r}["{b}"]' for i, (_, b) in enumerate(on)]
        body = [f'"{c}": {r}["{c}"]' for c in pay]
        if isinstance(n, ir.Join):
            return (f"{o} = {l}.assign({', '.join(left)}).merge(\n"
                    f"    pd.DataFrame({{{', '.join(right + body)}}}).dropna(subset={q(keys)}),  # null keys never match\n"
                    f'    on={q(keys)}, how="{n.how}",\n)[{q(n.names)}]')
        a, b = n.on
        by = f", by={q(keys)}" if keys else ""
        time = f'"_t": {r}["{b}"]'
        return (f"{o} = pd.merge_asof(\n"
                f'    {l}.assign({", ".join([f"""_t={l}["{a}"].fillna(-2**63).astype("int64")"""] + left)}).sort_values("_t"),\n'
                f'    pd.DataFrame({{{", ".join([time] + right + body)}}}).dropna(subset={q(["_t"] + keys)})'
                f'.astype({{"_t": "int64"}}).sort_values("_t"),\n'
                f'    on="_t"{by},\n)[{q(n.names)}]')

    def source(self) -> str:
        names, body = [], []
        for i, n in enumerate(self.p.nodes):
            o = f"t{i}"
            names.append(o)
            body.append(self.node(n, o, [names[self.p.index[x]] for x in n.inputs]))
        body.append(f"result = {names[-1]}")
        head = HEAD if self.nan else "import numpy as np\nimport pandas as pd\n"
        return head + "\n" + "\n\n".join(body) + "\n"


def explain(rel, target: str = "plan") -> str:
    """`target` is "plan" or "pandas". The pandas source reads one variable per source, named after it."""
    p = rel.plan()
    if target == "pandas":  # over complete data, every row is final
        from .final import expand
        p = ir.Plan.of(expand(rel.node))
    return {"plan": lambda: plan(p), "pandas": lambda: _Pandas(p).source()}[target]()
