"""Datasets: what programs read. Bindings: which physical data fills them.

    quotes = rq.dataset("quotes", {"sym": STR, "ts": I64, "mid": F64}, time="ts", late=2 * SEC, owner="rates data")

    here = rq.Catalog()                                                        # one deployment
    here.bind(quotes, rq.Sql(oracle, "QUOTE_HIST", names), "history", until=midnight)
    here.bind(quotes, server.table("MktQuotes", names), "plant", since=midnight)

    here.run(query)          # like rq.run, without naming any table
    here.start(app)          # like app.start

A dataset is a relation, so it can be used wherever one can. A binding claims to hold *all* rows of the
dataset within what it covers: a stretch of its time column, and possibly only some values of others. The
catalog works out from the query which rows it needs, and

  * refuses, before anything is read, if some of them are covered by nothing (allow_partial=True overrides);
  * reads each row from one binding only, the first that covers it, so sources may overlap;
  * leaves out bindings that the query doesn't need.

A dataset can have a definition of its own (`define`). A deployment then chooses between computing it and
reading a table that somebody else has filled, or both: the table for what it covers, computed for the rest.
"""
from __future__ import annotations

import hashlib
import json
import time as _time
from collections import Counter
from dataclasses import dataclass, field, replace
from itertools import product

from . import ir
from .dsl import Rel, source
from .ir import BOOL, I64, X
from .optimize import conjuncts, rebuild
from .sinks import key_of

#: datasets by name, as last declared in this process
KNOWN: dict[str, "Dataset"] = {}


class Dataset(Rel):
    """A named relation with a contract, independent of where its rows are."""
    instants = service = None  # moments.py
    defaults = None  # serve.py: rows that are there unless somebody gives others

    def __init__(self, node, define=None, units=None, owner="", doc="", time=None):
        super().__init__(node, node.key)
        self.time = time or node.time  # with a key, it only says what a binding covers
        self.name, self.define, self.units, self.owner, self.doc = node.name, define, dict(units or {}), owner, doc

    def __repr__(self):
        return f"Dataset({self.name}: {', '.join(f'{c}: {t}' for c, t in self.node.schema)})"

    @property
    def meaning(self) -> str:
        """A fingerprint of the contract and, for a derived dataset, of how it is computed."""
        return _meaning(self, ())


def dataset(name: str, schema: dict[str, str] | None = None, key=None, time: str | None = None, late: int | None = None, too_late: str = "drop", define: Rel | None = None,
            units: dict[str, str] | None = None, owner: str = "", doc: str = "") -> Dataset:
    """Declare a dataset. Its contract says which columns it has, what identifies a row (`key`; without one,
    rows are only ever added), which column orders it, and how late a row may be.

    `define` gives a query that computes it. Schema and key then follow from the query."""
    if not name or "/" in name or "@" in name:
        raise ValueError(f"{name!r} is not a usable name for a dataset")
    if define is not None:
        if schema is not None and dict(schema) != dict(define.schema):
            raise TypeError(f"{name}: the schema given differs from that of its definition, {dict(define.schema)}")
        schema = dict(define.schema)
        key = key if key is not None else (define.key or key_of(define.node)) if time is None else key
    elif schema is None:
        raise TypeError(f"{name}: give a schema, or a definition")
    if bad := set(units or {}) - set(schema):
        raise ValueError(f"{name}: units for columns it doesn't have: {sorted(bad)}")
    if time is not None and schema.get(time) != I64:
        raise TypeError(f"{name}: the time has to be an i64 column")
    if key and late is not None:
        raise TypeError(f"{name}: late= is for datasets without a key, whose rows are never replaced")
    d = KNOWN[name] = Dataset(source(name, schema, key=key or None, time=None if key else time, late=late, too_late=too_late).node, define, units, owner, doc, time)
    return d


def load_packages(group: str = "relq.datasets") -> list[str]:
    """Import what installed packages offer under this entry point group. Each entry is a module that
    declares datasets. Two packages that mean different things by one name are an error."""
    from importlib.metadata import entry_points
    done, by = [], {}
    for e in sorted(entry_points(group=group), key=lambda e: e.name):
        before = dict(KNOWN)
        e.load()
        for n, d in KNOWN.items():
            if before.get(n) is d:
                continue
            if n in by and by[n][1] != d.meaning:
                raise ValueError(f"dataset {n!r} means different things in {by[n][0]!r} and {e.name!r}")
            by[n] = (e.name, d.meaning)
        done.append(e.name)
    return done


def _meaning(d: Dataset, path) -> str:
    if d.name in path:
        raise ValueError(f"dataset {d.name!r} is defined in terms of itself: {' > '.join((*path, d.name))}")
    n = d.node
    out = {"name": n.name, "schema": n.schema, "key": n.key, "time": d.time, "late": n.late, "too_late": n.too_late, "units": sorted(d.units.items())}
    if d.define is not None:
        plan = ir.Plan.of(d.define.node)
        out["plan"] = json.loads(plan.json())
        out["from"] = {s.name: _meaning(KNOWN[s.name], (*path, d.name)) if s.name in KNOWN else repr(s) for s in plan.sources}
    return hashlib.sha256(json.dumps(out, sort_keys=True, default=str).encode()).hexdigest()[:16]


# --- boxes: which rows matter -----------------------------------------------------------------------

@dataclass(frozen=True)
class Box:
    """Rows whose columns lie in ranges (both ends included, None is open) and sets."""
    ranges: dict = field(default_factory=dict)
    sets: dict = field(default_factory=dict)

    def __and__(self, o: "Box") -> "Box":
        r, s = dict(self.ranges), dict(self.sets)
        for c, (lo, hi) in o.ranges.items():
            a, b = r.get(c, (None, None))
            r[c] = (lo if a is None else a if lo is None else max(a, lo), hi if b is None else b if hi is None else min(b, hi))
        for c, v in o.sets.items():
            s[c] = v & s[c] if c in s else v
        return Box(r, s)

    def only(self, cols) -> "Box":
        return Box({c: v for c, v in self.ranges.items() if c in cols}, {c: v for c, v in self.sets.items() if c in cols})


FLIP = {"lt": "gt", "le": "ge", "gt": "lt", "ge": "le", "eq": "eq"}


def _box(pred: X) -> Box:
    out = Box()
    for x in conjuncts(pred):
        if x.op == "in" and x.args[0].op == "col":
            out &= Box({}, {x.args[0].val: frozenset(json.loads(x.val))})
        if x.op not in FLIP or "lit" not in {a.op for a in x.args}:
            continue
        (a, b), op = x.args, x.op
        if a.op == "lit":
            a, b, op = b, a, FLIP[op]
        if b.op != "lit" or b.val is None:
            continue
        if a.ty == I64 and b.ty == I64 and (at := _shift(a)):
            v = int(b.val)
            out &= Box({at[0]: _back({"lt": (None, v - 1), "le": (None, v), "gt": (v + 1, None), "ge": (v, None), "eq": (v, v)}[op], *at[1:])})
        if op == "eq" and a.op == "col" and a.ty in ("i64", "str"):
            out &= Box({}, {a.val: frozenset([int(b.val) if a.ty == I64 else b.val])})
    return out


def _back(span, k, w):
    """Where v lies if bucket(v, w) + k lies in the span."""
    lo, hi = span
    return None if lo is None else -(-(lo - k) // w) * w, None if hi is None else (hi - k) // w * w + w - 1


def _shift(x: X):
    """x as (column, k, width): x = bucket(column, width) + k, with width 1 for none."""
    if x.op == "col":
        return x.val, 0, 1
    if x.op in ("add", "sub") and x.ty == I64:
        a, b = x.args
        if x.op == "add" and a.op == "lit":
            a, b = b, a
        if b.op == "lit" and b.val is not None and (s := _shift(a)):
            return s[0], s[1] + (int(b.val) if x.op == "add" else -int(b.val)), s[2]
    if x.op == "bucket" and (s := _shift(x.args[0])) and s[1] == 0 and s[2] == 1:
        return s[0], 0, int(x.args[1].val)
    return None


def needs(root: ir.Node) -> dict[ir.Source, list[Box]]:
    """For each source, the rows that can matter to the result, one box per place it is used."""
    known: dict[ir.Node, Box] = {}

    def up(n) -> Box:  # what is certain about the rows of n
        if n not in known:
            known[n] = _up(n)
        return known[n]

    def _up(n):
        match n:
            case ir.Filter():
                return up(n.input) & _box(n.pred)
            case ir.Select():
                i, r, s = up(n.input), {}, {}
                for c, x in n.cols:
                    if at := _shift(x):
                        v, k, w = at
                        if v in i.ranges:
                            lo, hi = i.ranges[v]
                            r[c] = (None if lo is None else lo // w * w + k, None if hi is None else hi // w * w + k)
                        if v in i.sets and k == 0 and w == 1:
                            s[c] = i.sets[v]
                return Box(r, s)
            case ir.AggBy():
                return up(n.input).only(n.keys)
            case ir.Join():
                return up(n.left) & up(n.right).only(n.names) if n.how == "inner" else up(n.left)
            case ir.Asof():
                return up(n.left)
            case ir.Final() | ir.Release():
                return up(n.input)
            case ir.Union():
                bs = [up(i) for i in n.inputs]
                r = {c: (None if any(b.ranges[c][0] is None for b in bs) else min(b.ranges[c][0] for b in bs), None if any(b.ranges[c][1] is None for b in bs) else max(b.ranges[c][1] for b in bs))
                     for c in bs[0].ranges if all(c in b.ranges for b in bs)}
                return Box(r, {c: frozenset().union(*(b.sets[c] for b in bs)) for c in bs[0].sets if all(c in b.sets for b in bs)})
        return Box()

    out: dict[ir.Source, list[Box]] = {}

    def down(n, box: Box):
        match n:
            case ir.Source():
                if box not in out.setdefault(n, []):
                    out[n].append(box)
            case ir.Outputs():
                for i in n.inputs:
                    down(i, Box())
            case ir.Union():
                for i in n.inputs:
                    down(i, box)
            case ir.Filter():
                down(n.input, box & _box(n.pred))
            case ir.Final() | ir.Release():
                down(n.input, box)
            case ir.Select():
                b = Box()
                for c, x in n.cols:
                    if at := _shift(x):
                        v, k, w = at
                        if c in box.ranges:
                            b &= Box({v: _back(box.ranges[c], k, w)})
                        if c in box.sets and k == 0 and w == 1:
                            b &= Box({}, {v: box.sets[c]})
                down(n.input, b)
            case ir.AggBy():
                down(n.input, box.only(n.keys))
            case ir.Join() | ir.Asof():
                left, right = up(n.left) & box.only(n.left.names), up(n.right)
                mine = box.only(n.left.names)
                on = n.on if isinstance(n, ir.Join) else n.by
                theirs = Box()
                if isinstance(n, ir.Join):
                    theirs = box.only([c for c in n.right.names if c in n.names and c not in n.left.names])
                for a, b in on:
                    theirs &= Box({b: left.ranges[a]} if a in left.ranges else {}, {b: left.sets[a]} if a in left.sets else {})
                    if isinstance(n, ir.Join) and n.how == "inner":
                        mine &= Box({a: right.ranges[b]} if b in right.ranges else {}, {a: right.sets[b]} if b in right.sets else {})
                if isinstance(n, ir.Asof) and n.on[0] in left.ranges:
                    lo, hi = left.ranges[n.on[0]]
                    theirs &= Box({n.on[1]: (None if lo is None or n.horizon is None else lo - n.horizon, hi)})
                down(n.left, mine)
                down(n.right, theirs)

    down(root, Box())
    return out


# --- bindings ---------------------------------------------------------------------------------------

@dataclass
class Binding:
    name: str
    query: Rel  # over sources of its own
    supply: dict  # what fills those
    since: object = None  # first time covered; a number, or a function asked at every start
    until: object = None  # first time no longer covered
    only: dict = field(default_factory=dict)  # column -> the only values covered
    live: bool = False
    computed: bool = False

    def span(self):
        a, b = (v() if callable(v) else v for v in (self.since, self.until))
        return a, b


def _show(lo, hi, cell=()):
    where = "at any time" if lo is None and hi is None else f"before {hi}" if lo is None else f"from {lo} on" if hi is None else f"from {lo} until {hi}"
    return where + "".join(f", {c} {'other than ' + ', '.join(map(repr, v)) if other else '= ' + repr(v)}" for c, v, other in cell)


class Gap(ValueError):
    """Rows that a query needs and no binding covers."""


class Catalog:
    """The bindings of one deployment."""

    def __init__(self, datasets: dict[str, Dataset] | None = None):
        self.datasets, self.bindings, self.now = datasets, {}, None

    def _find(self, name) -> Dataset | None:
        return (KNOWN if self.datasets is None else self.datasets).get(name)

    # --- declaring

    def bind(self, what: Dataset, given, name: str | None = None, since=None, until=None, only: dict | None = None, live: bool | None = None, via: Rel | None = None,
             record: dict | None = None, vouched_by: str = "") -> "Catalog":
        """Say that `given` holds every row of the dataset from `since` until just before `until` and, with
        `only`, for just these values of some columns. `given` is anything rq.run takes as a source.

        If its columns or units differ, `via` is a query that turns it into the dataset, over sources of
        its own; `given` is then a dict of what fills those.

        A binding is `live` if rows keep coming. Ticking tables are recognised.

        A table with the results of a derived dataset has to be trusted to mean the same: give the
        `record` made when it was published (see `record`), or say who vouches for it."""
        n = what.node
        name = name or f"binding{len(self.bindings.get(n.name, [])) + 1}"
        if any(b.name == name for b in self.bindings.get(n.name, [])):
            raise ValueError(f"{n.name}: there already is a binding called {name!r}")
        if (since is not None or until is not None) and what.time is None:
            raise ValueError(f"{n.name} has no time column, so a binding can't cover a part of it by time")
        if (since is not None or until is not None) and n.key is not None and what.time not in n.key:
            raise ValueError(f"{n.name} has one row per {', '.join(n.key)}, the latest. A binding can't cover part of it by {what.time}, because a key may have rows on both sides")
        if bad := set(only or {}) - {c for c, t in n.schema if t in ("i64", "str")}:
            raise ValueError(f"{n.name}: only= takes text and integer columns of the dataset, not {sorted(bad)}")
        if n.key is not None and set(only or {}) - set(n.key):
            raise ValueError(f"{n.name}: only= has to name key columns, because the latest row of a key may leave the values of any other")
        if what.define is not None and record is None and not vouched_by:
            raise ValueError(f"{n.name} is derived. Give the record its publisher made, or say who vouches that this table means the same (vouched_by=)")
        if record is not None:
            if record["meaning"] != what.meaning:
                raise ValueError(f"{n.name}: this table was published with another definition ({record['meaning']}, here {what.meaning}). Its rows may differ from what this program means")
            since, until = record.get("since") if since is None else since, record.get("until") if until is None else until
        if via is None:
            via, given = Rel(replace(n, name="table")), {"table": given}
        elif not isinstance(given, dict):
            raise TypeError(f"{n.name}: with via=, give a dict of what fills its sources")
        if dict(via.schema) != n.types:
            raise TypeError(f"{n.name}: via has the columns {dict(via.schema)}, the dataset {n.types}")
        if n.key is not None and key_of(via.node) != n.key and via.key != n.key:
            raise TypeError(f"{n.name} has one row per {', '.join(n.key)}, which via doesn't guarantee")
        inner = {s.name for s in via.plan().sources if self._find(s.name) is None or s.name in given}
        if inner != given.keys():
            raise TypeError(f"{n.name}: via reads {sorted(inner)}, but given fills {sorted(given)}")
        if live is None:
            live = any(_ticks(v) for v in given.values())
        self.bindings.setdefault(n.name, []).append(Binding(name, via, dict(given), since, until, {c: frozenset(v) for c, v in (only or {}).items()}, live))
        return self

    def compute(self, what: Dataset) -> "Catalog":
        """Compute a derived dataset wherever no binding before this one covers it. This is what happens
        anyway if it has no binding at all."""
        if what.define is None:
            raise ValueError(f"{what.name} has no definition to compute it by")
        self.bindings.setdefault(what.name, []).append(Binding("computed", what.define, {}, live=True, computed=True))
        return self

    def record(self, what: Dataset, since=None, until=None, accepted=()) -> dict:
        """What to keep with a table to which this dataset is published, for those who bind it. Plain JSON."""
        return {"dataset": what.name, "meaning": what.meaning, "since": since, "until": until, "accepted": sorted(accepted), "made": _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime())}

    # --- using

    def run(self, query, engine: str = "pandas", log=None, to=None, until=None, allow_partial: bool = False, now: int | None = None, **more):
        """rq.run, with sources filled by the bindings. `more` fills sources that aren't bound. `now` is the
        time for relations that depend on which moments have passed."""
        from .session import run
        self.now = now
        return self._with(query, more, False, allow_partial, log, until, lambda q, src, u: run(q, engine, log=log, to=to, until=u, **src))

    def start(self, app, runtime: str | None = None, engine: str | None = None, allow_partial: bool = False, log=None, late: dict | None = None, **more):
        """app.start, with sources filled by the bindings. Options and sources go in `more`."""
        from .program import Program
        if isinstance(app, Program):
            return app.start(runtime or "python", engine or "live", catalog=self, allow_partial=allow_partial, log=log, late=late, **more)
        options = {k: more.pop(k) for k in ("to", "keep", "accept") if k in more}
        def go(a, supply, late):
            rt = a.start(runtime, engine, late=late, **options, **supply)
            if hasattr(rt, "clock"):  # a binding that isn't live has given all it has
                rt.advance(**{n: None for n in self.ended if n in rt.sources and rt.sources[n].time})
            return rt

        return self._with(app, more, True, allow_partial, log, late, go)

    def _with(self, query, more, live, allow_partial, log, by_name, go):
        from .app import App
        one = isinstance(query, Rel)
        outs = {"result": query} if one else query.outputs
        root, supply, notes = self.resolve([q.node for q in outs.values()], live, allow_partial, more)
        for x in notes if log else ():
            log(x)
        rels = [Rel(n, q.key) for n, q in zip(root, outs.values())]
        if one:
            target = rels[0]
        else:
            target = App(**dict(zip(outs, rels)))
            for attr in ("listeners", "late_listeners"):
                setattr(target, attr, list(getattr(query, attr)))
            for k, v in vars(query).items():
                if k not in vars(target):
                    setattr(target, k, v)
        if isinstance(by_name, dict):  # settings by dataset hold for every binding that fills it
            left = {s.name for n in root for s in ir.Plan.of(n).sources if s.time}
            by_name = {s: v for n, v in by_name.items() for s in left if s == n or s.startswith(n + "/")}
        return go(target, supply, by_name)

    def explain(self, query, live: bool = False) -> str:
        """Which binding would supply what."""
        from .app import App
        outs = query.outputs.values() if isinstance(query, App) else [query]
        return "\n".join(self.resolve([q.node for q in outs], live)[2])

    def resolve(self, roots: list[ir.Node], live: bool, allow_partial: bool = False, given=(), leave=(), lenient: bool = False):
        """The queries over the sources of bindings, what fills those, and notes on the choices. Datasets in
        `leave` stay as they are and, if lenient, so do those that nothing is bound to."""
        root, supply, notes = ir.Outputs((), tuple(roots)), dict(given), []
        self.ended = set()
        for _ in range(100):
            want = {s: b for s, b in needs(root).items() if s.name not in supply}
            todo = {s: b for s, b in want.items() if (d := self._find(s.name)) is not None and s.name not in given and s.name not in leave
                    and not (lenient and d.define is None and (d.instants is None or self.now is None) and s.name not in self.bindings)}
            if not todo:
                break
            # One that others are computed from waits for them, so that all its uses count when it is filled.
            under = set().union(*(self._under(s.name) for s in todo))
            if not (first := {s: b for s, b in todo.items() if s.name not in under}):
                raise ValueError(f"dataset {next(iter(todo)).name!r} is defined in terms of itself")
            swap = {}
            for s, boxes in first.items():
                d = self._find(s.name)
                if d.node != s:
                    raise ValueError(f"the program uses another dataset called {s.name!r} than the one declared last")
                swap[s] = self._fill(d, boxes, live, allow_partial, supply, notes)
            root = _swap(root, swap)
        return list(root.inputs), supply, notes

    def _under(self, name: str) -> set[str]:
        """The datasets that this one is computed from, in this deployment."""
        out, todo = set(), [name]
        while todo:
            d = self._find(todo.pop())
            if d is None:
                continue
            bs = self.bindings.get(d.name, [])
            for q in [b.query for b in bs] if bs else [q for q in (d.define, d.instants) if q is not None]:
                for s in q.plan().sources:
                    if s.name not in out and not any(s.name in b.supply for b in bs):
                        out.add(s.name)
                        todo.append(s.name)
        return out

    def _fill(self, d: Dataset, boxes: list[Box], live, allow_partial, supply, notes) -> ir.Node:
        n, bs = d.node, self.bindings.get(d.name, [])
        if not bs and d.instants is not None:
            if self.now is None:
                raise ValueError(f"{d.name} has the moments that have passed, so say what time it is: run(..., now=...)")
            notes.append(f"{d.name}: moments until {self.now}")
            q = d.instants.distinct()
            return ir.Filter(n.schema, q.node, X("le", BOOL, (X("col", I64, val="at"), X("lit", I64, val=str(self.now)))))
        if not bs and d.defaults is not None:
            notes.append(f"{d.name}: defaults")
            supply[n.name] = d.defaults
            return n
        if not bs:
            if d.define is None:
                raise ValueError(f"nothing is bound to dataset {d.name!r}" + (f" (owner: {d.owner})" if d.owner else ""))
            notes.append(f"{d.name}: computed")
            return self._own(n, Binding("computed", d.define, {}, computed=True), supply)
        cols = sorted({c for b in bs for c in b.only})
        named = {c: sorted(frozenset().union(*(b.only.get(c, frozenset()) for b in bs))) for c in cols}
        spans = {}
        for b in bs:
            lo, hi = b.span()
            if live and d.time and not b.live and hi is None:
                raise ValueError(f"{d.name}: binding {b.name!r} isn't live but has no until=, so a running app can't tell where its rows end")
            spans[b.name] = (lo, hi)
        pieces: dict[str, dict] = {b.name: {} for b in bs}  # binding -> cell -> stretches of time
        gaps, used = [], set()
        if len(cells := list(product(*[[(v, False) for v in named[c]] + [(None, True)] for c in cols]))) > 20_000:
            raise ValueError(f"{d.name}: too many combinations of only= values")
        for cell in cells:
            free = [(None, None)]
            for b in bs:
                if all(not other and v in b.only[c] for c, (v, other) in zip(cols, cell) if c in b.only):
                    mine, free = _take(free, spans[b.name])
                    if mine:
                        pieces[b.name][cell] = mine
            for box in boxes:
                if not all((bool(box.sets[c] - set(named[c])) if other else v in box.sets[c]) if c in box.sets else True for c, (v, other) in zip(cols, cell)):
                    continue
                lo, hi = box.ranges.get(d.time, (None, None))
                ask = (lo, None if hi is None else hi + 1)
                if None not in ask and ask[0] >= ask[1]:
                    continue
                used |= {b.name for b in bs if cell in pieces[b.name] and _take(pieces[b.name][cell], ask)[0]}
                for g in _take(free, ask)[0]:
                    gaps.append(_show(*g, [(c, named[c] if other else v, other) for c, (v, other) in zip(cols, cell)]))
        if gaps:
            text = f"{d.name}: nothing covers it {'; '.join(dict.fromkeys(gaps))}. Bindings: " + ", ".join(f"{b.name} ({_show(*spans[b.name])})" for b in bs)
            if not allow_partial:
                raise Gap(text + (". Limit the query" if not live else ". Bind something live") + ", bind more, or accept it with allow_partial=True")
            notes.append("PARTIAL " + text)
        parts = []
        for b in bs:
            if b.name not in used:
                continue
            node = self._own(n, b, supply)
            whole = {c: b.only.get(c) for c in cols}
            pred = _where(n, d.time, cols, named, pieces[b.name], cells, whole)
            notes.append(f"{d.name}: {b.name}" + (f", {_words(n, pred)}" if pred is not None else ""))
            parts.append(node if pred is None else ir.Filter(node.schema, node, pred))
        if not parts:  # nothing needed, or nothing there
            supply[f"{n.name}/nothing"] = []
            return replace(n, name=f"{n.name}/nothing")
        return parts[0] if len(parts) == 1 else ir.Union(n.schema, tuple(parts))

    def _own(self, n: ir.Source, b: Binding, supply) -> ir.Node:
        """The query of a binding, over sources with names of their own, and columns in the dataset's order."""
        plan = b.query.plan()
        swap = {s: replace(s, name=f"{n.name}/{b.name}" if len(b.supply) == 1 else f"{n.name}/{b.name}/{s.name}") for s in plan.sources if s.name in b.supply}
        for s, t in swap.items():
            supply[t.name] = b.supply[s.name]
            if not b.live:
                self.ended.add(t.name)
        node = _swap(b.query.node, swap)
        return node if node.schema == n.schema else ir.Select(n.schema, node, tuple((c, X("col", t, val=c)) for c, t in n.schema))

    def compare(self, what: Dataset, binding: str, where=None, engine: str = "polars", **more) -> tuple[Counter, Counter]:
        """Rows that only the table has, and rows that only its definition gives. For tables that somebody
        vouched for, and for datasets published before a change."""
        b = next((b for b in self.bindings.get(what.name, []) if b.name == binding), None)
        if b is None or what.define is None:
            raise ValueError(f"{what.name} has no binding called {binding!r}" if b is None else f"{what.name} has no definition to compare with")
        lo, hi = b.span()
        t = what.time
        box = [X("ge", BOOL, (X("col", I64, val=t), X("lit", I64, val=str(lo))))] if lo is not None else []
        box += [X("lt", BOOL, (X("col", I64, val=t), X("lit", I64, val=str(hi))))] if hi is not None else []
        q = Rel(what.node)
        for p in box:
            q = Rel(ir.Filter(q.node.schema, q.node, p))
        for c, v in b.only.items():
            q = Rel(ir.Filter(q.node.schema, q.node, X("in", BOOL, (X("col", what.node.types[c], val=c),), json.dumps(sorted(v)))))
        q = q if where is None else q.filter(where)
        out = []
        for bs in ([b], []):
            c = Catalog(self.datasets)
            c.bindings = {**self.bindings, what.name: bs}
            out.append(Counter(tuple(round(v, 9) if isinstance(v, float) else v for v in r.values()) for r in c.run(q, engine, **more).to_pylist()))
        return out[0] - out[1], out[1] - out[0]


def _ticks(given) -> bool:
    """Whether a Deephaven table keeps changing."""
    if not hasattr(given, "server"):
        return False
    try:
        return bool(given.table().is_refreshing)
    except Exception:
        return False


def _swap(root: ir.Node, swap: dict) -> ir.Node:
    new = {}
    for n in ir.Plan.of(root).nodes:
        new[n] = swap[n] if n in swap else rebuild(n, [new[i] for i in n.inputs]) if not isinstance(n, (ir.Final, ir.Release)) else replace(n, input=new[n.input])
    return new[root]


def _take(free: list, span) -> tuple[list, list]:
    """Split stretches [lo, hi) into what lies in the span, and the rest."""
    lo, hi = span
    low = lambda a, b: b if a is None else a if b is None else max(a, b)  # noqa: E731
    high = lambda a, b: b if a is None else a if b is None else min(a, b)  # noqa: E731
    real = lambda a, b: a is None or b is None or a < b  # noqa: E731
    mine, rest = [], []
    for a, b in free:
        if real(x := low(a, lo), y := high(b, hi)):
            mine.append((x, y))
        if lo is not None and real(a, y := high(b, lo)):
            rest.append((a, y))
        if hi is not None and real(x := low(a, hi), b):
            rest.append((x, b))
    return mine, rest


def _where(n: ir.Source, time_column, cols, named, pieces: dict, cells, whole) -> X | None:
    """The condition that a row falls to this binding. None if every row does."""
    both = lambda op, xs: xs[0] if len(xs) == 1 else X(op, BOOL, (xs[0], both(op, xs[1:])))  # noqa: E731
    lit = lambda v: X("lit", I64, val=str(v))  # noqa: E731
    at = lambda: X("col", I64, val=time_column)  # noqa: E731
    groups: dict = {}
    for cell, spans in pieces.items():
        groups.setdefault(tuple(spans), []).append(cell)
    ways = []
    for spans, mine in groups.items():
        times = []
        for lo, hi in spans:
            p = ([X("ge", BOOL, (at(), lit(lo)))] if lo is not None else []) + ([X("lt", BOOL, (at(), lit(hi)))] if hi is not None else [])
            times.append(both("and", p) if p else None)
        time = None if None in times else both("or", times)
        if len(mine) == len(cells):
            where = None
        else:
            some = []
            for cell in mine:
                p = []
                for c, (v, other) in zip(cols, cell):
                    x = X("in", BOOL, (X("col", n.types[c], val=c),), json.dumps(named[c] if other else [v]))
                    p.append(X("or", BOOL, (X("is_null", BOOL, (x.args[0],)), X("not", BOOL, (x,)))) if other else x)
                some.append(both("and", p))
            if len(cols) == 1 and not any(cell[0][1] for cell in mine):
                some = [X("in", BOOL, (X("col", n.types[cols[0]], val=cols[0]),), json.dumps([cell[0][0] for cell in mine]))]
            where = both("or", some)
        p = [x for x in (where, time) if x is not None]
        if not p:
            return None
        ways.append(both("and", p))
    return both("or", ways)


def _words(n, pred) -> str:
    from .explain import show
    return "where " + show(pred)
