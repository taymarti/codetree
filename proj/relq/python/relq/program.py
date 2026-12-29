"""Programs with components and services: what they are. events.py runs them.

    @rq.component(reads={"seen": seen}, emits=[alerts], state={"open": []})
    def stale(change, me):
        for r in change.seen.added:
            me.at(r["last"] + 30 * SEC, r["sym"])
        for sym in change.timers:
            me.emit(alerts, sym=sym, at=me.now)

    broker = rq.service("broker", takes=orders, gives=[fills])
    program = rq.Program(components=[stale], services=[broker], board=board)

A component reacts to changes of relations and emits rows into datasets. It declares everything it uses,
so relq can work out the order in which components run, record and replay what they do, and restore them.
A service is a protocol with something outside: it takes one relation (commands, or topics to subscribe
to) and gives datasets. The deployment says who fills it, simulated or real.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field

from . import ir
from .datasets import KNOWN, Catalog, Dataset
from .dsl import Rel

SETTINGS = {"feedback": ("before_next_tick", "next_step"), "send": ("settled", "each_step")}


def _names(datasets, what) -> dict[str, ir.Source]:
    out = {}
    for d in [datasets] if isinstance(datasets, Rel) else datasets or ():
        if not isinstance(d, Rel) or not isinstance(d.node, ir.Source):
            raise TypeError(f"{what} takes datasets, not {d!r}")
        if isinstance(d, Dataset) and d.define is not None:
            raise TypeError(f"{what}: {d.name} is computed from its definition, so nobody can write to it")
        out[d.node.name] = d.node
    return out


def _rels(given, single, what) -> dict[str, Rel]:
    given = {} if given is None else {single: given} if isinstance(given, Rel) else dict(given)
    for n, r in given.items():
        if not isinstance(r, Rel):
            raise TypeError(f"{what}: {n} is not a relation")
        if n in ("timers", "started") or not n.isidentifier():
            raise ValueError(f"{what}: {n!r} can't be the name of something it reads")
    return given


@dataclass(eq=False)
class Service:
    """A protocol. `takes` is what goes out, `gives` what may come in."""
    name: str
    takes: dict[str, Rel]
    gives: dict[str, ir.Source]
    topics: dict[str, str] | None = None
    default: object = None  # makes one that fills it, if the deployment says nothing


@dataclass(eq=False)
class Component:
    name: str
    handle: object
    reads: dict[str, Rel]
    emits: dict[str, ir.Source]
    needs: dict[Service, Rel] = field(default_factory=dict)
    state: dict = field(default_factory=dict)
    feedback: frozenset = frozenset()
    start: bool = False

    def __call__(self, change, me):
        return self.handle(change, me)


def service(name: str, takes=None, gives=(), topics: dict[str, str] | None = None, default=None) -> Service:
    """`takes`: the relation whose changes go out, or several by name. After each settled step the service
    gets their net change. In the service a single one is called `commands`.

    `topics` instead of `takes` is for services that one subscribes to. The relation is then the union of
    what everything in the program `needs` of it, and is called `topics`."""
    if (takes is None) == (topics is None):
        raise TypeError(f"service {name}: give takes= or topics=")
    return Service(name, _rels(takes, "commands", f"service {name}"), _names(gives, f"service {name}: gives"), topics, default)


def component(fn=None, *, name=None, reads=None, emits=(), needs=None, state=None, feedback=(), start=False):
    """Make a component of a function `handle(change, me)`.

    reads     relations, by the name they have in `change`. It is called when one of them changes
    emits     the datasets it may write
    needs     {service: relation}: topics to stay subscribed to, on top of what others need
    state     what it remembers in `me.state`, with starting values. Has to be plain JSON data
    feedback  datasets that it reads, directly or not, although a component after it writes them. It then
              sees them after the fact, in another round of the same step
    start     whether to call it once at the very start, with change.started
    """
    def make(fn):
        n = name or fn.__name__
        rels = _rels(reads, fn.__name__, f"component {n}")
        try:
            json.dumps(state or {})
        except TypeError as e:
            raise TypeError(f"component {n}: its state has to be plain JSON data: {e}") from None
        return Component(n, fn, rels, _names(emits, f"component {n}: emits"), dict(needs or {}), dict(state or {}), frozenset(_names(feedback, f"component {n}: feedback")), start)
    return make if fn is None else make(fn)


class Program:
    """Outputs, components and services. Like an App, it is a declaration: starting it doesn't change it.

    feedback="before_next_tick"  what components emit runs its course before the next outside event
             "next_step"         it queues behind the events that already wait
    send="settled"               services get the net change after that
         "each_step"             they get every change on the way
    limit                        how many steps one outside event may cause
    """

    def __init__(self, components=(), services=(), needs: dict | None = None, feedback: str = "before_next_tick", send: str = "settled", limit: int = 1000, **outputs):
        self.components, self.services, self.needs, self.outputs = list(components), list(services), dict(needs or {}), outputs
        self._add_keepers()
        self.settings = {"feedback": feedback, "send": send}
        self.limit = limit
        for k, v in self.settings.items():
            if v not in SETTINGS[k]:
                raise ValueError(f"{k}={v!r}: have {', '.join(SETTINGS[k])}")
        both = [c.name for c in self.components] + [s.name for s in self.services]
        if twice := sorted({n for n in both if both.count(n) > 1}):
            raise ValueError(f"used more than once as the name of a component or service: {twice}")
        if bad := [n for n in outputs if n.startswith("_")]:
            raise ValueError(f"names of outputs can't start with _: {bad}")
        known = set(self.services)
        for who, ns in [("the program", self.needs), *((f"component {c.name}", c.needs) for c in self.components)]:
            for s, r in ns.items():
                if s not in known:
                    raise ValueError(f"{who} needs {getattr(s, 'name', s)!r}, which is not a service of this program")
                if s.topics is None or dict(r.schema) != dict(s.topics):
                    raise TypeError(f"{who} needs topics of {s.name} with the columns {dict(r.schema)}, but its topics have {s.topics}")
        given: dict[str, str] = {}
        for s in self.services:
            for d in s.gives:
                if d in given:
                    raise ValueError(f"both {given[d]} and {s.name} give {d}")
                given[d] = s.name
        for c in self.components:
            if bad := sorted(c.emits.keys() & given.keys()):
                raise ValueError(f"component {c.name} emits {bad}, which only service {given[bad[0]]} may")

    def _add_keepers(self):
        """Datasets of moments bring the service that fills them."""
        while True:
            have = {n for s in self.services for n in s.gives}
            rels = [*self.outputs.values(), *self.needs.values(), *(r for c in self.components for r in [*c.reads.values(), *c.needs.values()]), *(r for s in self.services for r in s.takes.values())]
            nodes = Catalog().resolve([r.node for r in rels], False, lenient=True)[0]
            new = {s.name: KNOWN[s.name].service for n in nodes for s in ir.Plan.of(n).sources if s.name in KNOWN and KNOWN[s.name].service and s.name not in have}
            if not new:
                return
            self.services += [new[n] for n in sorted(new)]

    @property
    def inside(self) -> dict[str, ir.Source]:
        """The datasets that the program itself fills, through components and services."""
        out = {}
        for x in [*(c.emits for c in self.components), *(s.gives for s in self.services)]:
            for n, s in x.items():
                if out.setdefault(n, s) != s:
                    raise ValueError(f"two different datasets are called {n!r}")
        return out

    def outside(self, rels) -> dict[str, ir.Source]:
        """The datasets that somebody else has to fill."""
        return {s.name: s for r in rels.values() for s in r.plan().sources if s.name not in self.inside}

    def relations(self) -> dict[str, Rel]:
        """Everything that has to be computed, by a name for each: outputs, and what each part reads."""
        out = dict(self.outputs)
        for c in self.components:
            out |= {f"_{c.name}.{n}": r for n, r in c.reads.items()}
        for s in self.services:
            out |= {f"_{s.name}.{n}": r for n, r in s.takes.items()}
            if s.topics is not None:
                rels = [ns[s] for ns in [self.needs, *(c.needs for c in self.components)] if s in ns]
                if rels:
                    first, *rest = [r.select(*s.topics) for r in rels]
                    out[f"_{s.name}.topics"] = first.union(*rest).distinct()
        return out

    def ranks(self, rels: dict[str, Rel]) -> dict[str, int]:
        """The order of components: each after those that write what it reads."""
        reads = {c.name: set().union(*({s.name for s in rels[f"_{c.name}.{n}"].plan().sources} for n in c.reads)) - c.feedback for c in self.components}
        by, rank = {c.name: c for c in self.components}, {}

        def of(n, path):
            if n in path:
                loop = [*path[path.index(n):], n]
                via = [sorted(reads[b] & by[a].emits.keys())[0] for b, a in zip(loop, loop[1:])]
                raise ValueError("these components wait for each other: " + " <- ".join(x for pair in zip(loop, [f"({v})" for v in via] + [""]) for x in pair if x)
                                 + ". Cut the loop with a service, or declare feedback=[...] on the one that may see it after the fact")
            if n not in rank:
                rank[n] = 1 + max((of(m, (*path, n)) for m in sorted(by) if m != n and by[m].emits.keys() & reads[n]), default=0)
            return rank[n]

        return {n: of(n, ()) for n in sorted(by)}

    def fresh_state(self, name: str) -> dict:
        return copy.deepcopy(next(c.state for c in self.components if c.name == name))

    @property
    def meaning(self) -> str:
        """A fingerprint of everything declared. The code of handlers is not part of it."""
        import hashlib
        out = {"rels": {n: r.plan().json() for n, r in sorted(self.relations().items())}, "settings": self.settings,
               "parts": sorted([c.name, sorted(c.emits), sorted(c.state)] for c in self.components) + sorted([s.name, sorted(s.gives), []] for s in self.services)}
        return hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()[:16]

    def describe(self) -> dict:
        """What this program consists of, as plain data."""
        cols = lambda r: dict(r.schema)  # noqa: E731
        rels = self._resolve(Catalog(), {}, live=False)[0]
        rank, outside = self.ranks(rels), self.outside(rels)
        return {
            "settings": dict(self.settings),
            "outputs": {n: cols(r) for n, r in self.outputs.items()},
            "inputs": {n: {"columns": dict(s.schema), "key": list(s.key or ())} for n, s in sorted(outside.items())},
            "components": {c.name: {"rank": rank[c.name], "reads": sorted(c.reads), "emits": sorted(c.emits), "needs": sorted(s.name for s in c.needs)} for c in sorted(self.components, key=lambda c: (rank[c.name], c.name))},
            "services": {s.name: {"takes": {n: cols(r) for n, r in s.takes.items()} if s.topics is None else {"topics": s.topics}, "gives": sorted(s.gives)} for s in self.services},
        }

    def _resolve(self, catalog: Catalog, given, live=True, allow_partial=False, lenient=True):
        rels = self.relations()
        nodes, supply, notes = catalog.resolve([r.node for r in rels.values()], live, allow_partial, given, leave=self.inside.keys(), lenient=lenient)
        return {n: Rel(x, r.key) for (n, r), x in zip(rels.items(), nodes)}, supply, notes

    def start(self, runtime: str = "python", engine: str = "live", **options):
        """Run it with relq's event manager: see `events.EventManager` for the options."""
        if runtime != "python":
            raise ValueError(f"{runtime} can't run components and services: it has no defined order for them. The event manager (runtime=\"python\") can, with any engine, over the same tables")
        from .events import EventManager
        return EventManager(self, engine=engine, **options)

    def simulate(self, data, services=None, engine: str = "live", **options):
        """Run it over history, in simulated time, to the end: see `events.simulate`."""
        from .events import simulate
        return simulate(self, data, services, engine, **options)
