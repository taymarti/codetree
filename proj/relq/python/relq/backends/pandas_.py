"""Reference backend: a direct, unoptimised reading of the rules in ir.py."""
import json

import numpy as np
import pandas as pd
import pyarrow as pa

from .. import ir
from ..data import pa_schema
from ..session import BatchSession

DT = {"i64": "Int64", "f64": "Float64", "bool": "boolean", "str": "string"}
LIT = {"i64": int, "f64": float, "bool": lambda v: v == "true", "str": str}


def floats(values, null) -> pd.Series:
    v = np.asarray(values, dtype="float64")
    return pd.Series(pd.array(v, dtype="Float64", copy=True)).mask(np.isnan(v) | np.asarray(null, bool))


def ev(x: ir.X, df: pd.DataFrame) -> pd.Series:
    if x.op == "col":
        return df[x.val]
    if x.op == "lit":
        v = pd.NA if x.val is None else LIT[x.ty](x.val)
        return pd.Series([v] * len(df), index=df.index, dtype=DT[x.ty])
    a = [ev(e, df) for e in x.args]
    match x.op:
        case "f64":
            return a[0].astype("Float64")
        case "add" | "sub" | "mul" | "div" if x.ty == "f64":
            null = a[0].isna() | a[1].isna()
            l, r = (s.to_numpy("float64", na_value=0.0) for s in a)
            f = {"add": np.add, "sub": np.subtract, "mul": np.multiply, "div": np.divide}[x.op]
            with np.errstate(all="ignore"):
                return floats(f(l, r), null)
        case "add":
            return a[0] + a[1]
        case "sub":
            return a[0] - a[1]
        case "mul":
            return a[0] * a[1]
        case "bucket":
            return a[0] - a[0] % a[1]
        case "eq" | "ne" | "lt" | "le" | "gt" | "ge":
            return getattr(a[0], x.op)(a[1]).astype("boolean")
        case "and":
            return a[0] & a[1]
        case "or":
            return a[0] | a[1]
        case "not":
            return ~a[0]
        case "in":
            return a[0].isin(json.loads(x.val)).astype("boolean").mask(a[0].isna())
        case "is_null":
            return a[0].isna().astype("boolean")
        case "if":
            return a[1].where(a[0].fillna(False).astype(bool), a[2])
    raise ValueError(x.op)


def drop_null(df, cols):
    return df.dropna(subset=list(cols)) if cols else df


def lower(n: ir.Node, ins: list[pd.DataFrame], tables) -> pd.DataFrame:
    match n:
        case ir.Source():
            t = tables[n.name]
            return pd.DataFrame({c: pd.Series(t.column(c).to_pylist(), dtype=DT[ty]) for c, ty in n.schema})
        case ir.Filter():
            return ins[0][ev(n.pred, ins[0]).fillna(False).astype(bool)].reset_index(drop=True)
        case ir.Select():
            return pd.DataFrame({c: ev(x, ins[0]) for c, x in n.cols}, index=ins[0].index)
        case ir.AggBy():
            df = ins[0].assign(__one=1)
            g = df.groupby(list(n.keys) or "__one", dropna=False, sort=False)
            out = {}
            for a in n.aggs:
                if a.f == "n":
                    out[a.out] = g.size().astype("Int64")
                elif a.f == "sum":
                    s = g[a.col].sum(min_count=1)
                    out[a.out] = s if n.types[a.out] == "i64" else s.astype("Float64").mask(
                        np.isnan(s.to_numpy("float64", na_value=np.nan)))
                else:
                    out[a.out] = getattr(g[a.col], a.f)()
            res = pd.DataFrame(out, index=g.size().index)
            return res.reset_index()[n.names]
        case ir.Join():
            lk, rk = [a for a, _ in n.on], [f"__r_{b}" for _, b in n.on]
            r = drop_null(ins[1].add_prefix("__r_"), rk)  # pandas would match null to null
            j = ins[0].merge(r, how=n.how, left_on=lk, right_on=rk)
        case ir.Asof():
            # Quadratic per key but plainly correct: pair up, keep right.on <= left.on, take the latest.
            t = f"__r_{n.on[1]}"
            lk, rk = [a for a, _ in n.by] + ["__one"], [f"__r_{b}" for _, b in n.by] + ["__one"]
            r = drop_null(ins[1].add_prefix("__r_"), rk[:-1] + [t]).assign(__one=1)
            if r.duplicated(rk + [t]).any():
                raise ValueError("as-of join: right side is not unique per (by, on)")
            l = ins[0].assign(__one=1, __id=range(len(ins[0])))
            m = l[list(dict.fromkeys(["__id", n.on[0], *lk]))].merge(r, left_on=lk, right_on=rk)
            m = m[(m[t] <= m[n.on[0]]).fillna(False).astype(bool)]
            m = m.sort_values(t).drop_duplicates("__id", keep="last")
            j = l.merge(m[["__id"] + list(ins[1].add_prefix("__r_").columns)], how="left", on="__id")
        case ir.Union():
            return pd.concat(ins, ignore_index=True)
    k = len(ins[0].columns)
    return pd.DataFrame({c: j[c if i < k else f"__r_{c}"].astype(DT[t]) for i, (c, t) in enumerate(n.schema)})


class Session(BatchSession):
    def execute(self, tables):
        done: list[pd.DataFrame] = []
        for n in self.plan.nodes:
            done.append(lower(n, [done[self.plan.index[i]] for i in n.inputs], tables))
        return pa.Table.from_pandas(done[-1], schema=pa_schema(self.plan.root.schema), preserve_index=False)
