"""Where results go. A program names its outputs; a deployment binds each name to a sink.

    app = rq.App(by_client=by_client)                                          # the program
    rq.run(app, to={"by_client": rq.File("by_client.parquet")}, **sources)     # once
    app.start("python", "live", to={"by_client": rq.SqlTable(db, "markouts")}) # after every cycle

A sink takes changes in one of four modes, and `write` gets Arrow tables accordingly:

    replace   write(table)              the whole result
    append    write(rows)               new rows. Only for outputs that never take a row back
    update    write(upserts, deletes)   rows by key; `deletes` has only the key columns
    changes   write(added, removed)     whole rows; a modified row is one of each

Everything that can be known in advance is checked before any source is read.
"""
from __future__ import annotations

import logging
import os
import tempfile
from collections import Counter

import pyarrow as pa

from . import ir
from .data import ipc, pa_schema

MODES = ("replace", "append", "update", "changes")


# --- what the plan says about an output -------------------------------------------------------------

def key_of(n: ir.Node) -> tuple[str, ...] | None:
    """Columns that identify a row of `n`, if the plan guarantees some. () means there is at most one row."""
    match n:
        case ir.Source():
            return n.key
        case ir.Filter() | ir.Final():
            return key_of(n.input)
        case ir.Select():
            k, kept = key_of(n.input), {x.val: c for c, x in reversed(n.cols) if x.op == "col"}
            return None if k is None or not set(k) <= kept.keys() else tuple(kept[c] for c in k)
        case ir.AggBy():
            return n.keys
        case ir.Asof():
            return key_of(n.left)
        case ir.Join():
            a, b, same = key_of(n.left), key_of(n.right), {r: l for l, r in n.on}
            if a is None or b is None or set(b) <= same.keys():
                return a if b is not None else None
            return tuple(dict.fromkeys(a + tuple(same.get(c, c) for c in b)))
        case ir.Union():
            return key_of(n.inputs[0]) if len(n.inputs) == 1 else None


def revises(n: ir.Node) -> str | None:
    """The first step that can take back a row it already produced, or None if rows are only ever added."""
    if isinstance(n, ir.Final):
        return None
    for i in n.inputs:
        if why := revises(i):
            return why
    match n:
        case ir.Source() if n.key is not None:
            return f"source {n.name!r} replaces rows with the same {', '.join(n.key)}"
        case ir.AggBy() if n.aggs:
            return f"totals by {', '.join(n.keys) or 'nothing'} change as rows arrive"
        case ir.Asof():
            return "a later row can become the as-of match of an earlier one"
        case ir.Join() if n.how == "left":
            return "an unmatched row of a left join can find a match later"
    return None


def bind(name: str, rel, sink: "Sink", live: bool) -> tuple[str, ...] | None:
    """Check that `sink` can take this output. Returns the key for mode "update"."""
    if not isinstance(sink, Sink):
        raise TypeError(f"output {name!r}: {sink!r} is not a sink")
    if live and not sink.live:
        raise ValueError(f"output {name!r}: {sink} takes one-off results only")
    if live and sink.mode == "append" and (why := revises(rel.node)):
        raise ValueError(f"output {name!r}: {sink} can only append, but {why}. If later rows are bounded in time, use .final()")
    key = rel.key if rel.key is not None else key_of(rel.node)
    if sink.mode == "update" and key is None:
        raise ValueError(f"output {name!r}: {sink} updates rows by key, and the query guarantees none. If you know one, declare it with .keyed(...)")
    try:
        sink.check(rel.node.schema, key)
    except Exception as e:
        raise ValueError(f"output {name!r}: {sink}: {e}") from e
    return key


# --- sinks ------------------------------------------------------------------------------------------

class Sink:
    mode = "replace"
    live = True

    def check(self, schema: ir.Schema, key):
        """Raise if this output cannot be written. Called before any source is read."""

    def write(self, *tables: pa.Table):
        raise NotImplementedError

    def __str__(self):
        return type(self).__name__


def _mode(m, allowed=MODES):
    if m not in allowed:
        raise ValueError(f"no mode {m!r}; have {', '.join(allowed)}")
    return m


class Send(Sink):
    """Calls a function: a message bus, a log, an email, a web socket."""

    def __init__(self, fn, mode: str = "changes"):
        self.fn, self.mode = fn, _mode(mode)

    def write(self, *tables):
        self.fn(*tables)

    def __str__(self):
        return f"Send({getattr(self.fn, '__name__', self.fn)}, {self.mode})"


class File(Sink):
    """A .parquet, .arrow or .csv file. Readers see the old file or the new one, never half of one."""

    def __init__(self, path):
        self.path = os.fspath(path)
        self.kind = os.path.splitext(self.path)[1]
        if self.kind not in (".parquet", ".arrow", ".csv"):
            raise ValueError(f"{self.path}: want .parquet, .arrow or .csv")

    def check(self, schema, key):
        folder = os.path.dirname(os.path.abspath(self.path))
        if not os.path.isdir(folder):
            raise FileNotFoundError(f"no folder {folder}")

    def write(self, t):
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(self.path)), suffix=self.kind)
        try:
            with os.fdopen(fd, "wb") as f:
                if self.kind == ".parquet":
                    import pyarrow.parquet as pq
                    pq.write_table(t, f)
                elif self.kind == ".csv":
                    import pyarrow.csv as pc
                    pc.write_csv(t, f)
                else:
                    f.write(ipc(t, True))
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(tmp, 0o666 & ~umask)  # mkstemp makes files private
            os.replace(tmp, self.path)
        except BaseException:
            os.unlink(tmp)
            raise

    def __str__(self):
        return f"File({self.path})"


class SqlTable(Sink):
    """A table behind a DB-API connection that takes `?` parameters. Each write is one transaction, so
    give it a connection of its own.

    update    replaces or deletes the rows whose key changed, and leaves all other rows alone
    append    inserts
    replace   deletes everything in the table first
    """

    def __init__(self, connection, table: str, names: dict[str, str] | None = None, mode: str = "update"):
        self.connection, self.table, self.names = connection, table, names or {}
        self.mode = _mode(mode, ("update", "append", "replace"))

    def _col(self, c):
        return '"' + self.names.get(c, c) + '"'

    def check(self, schema, key):
        if self.mode == "update" and key == ():
            raise ValueError("the result is a single row with no key to update by. Use replace or append")
        # Qualified, because SQLite reads an unknown "name" as a piece of text.
        self.connection.cursor().execute(f"SELECT {', '.join('t.' + self._col(c) for c, _ in schema)} FROM {self.table} t WHERE 1 = 0")

    def write(self, new, gone=None):
        cur = self.connection.cursor()
        try:
            if self.mode == "replace":
                cur.execute(f"DELETE FROM {self.table}")
            elif self.mode == "update":
                key = gone.column_names
                self._delete(cur, key, [tuple(r.values()) for t in (gone, new.select(key)) for r in t.to_pylist()])
            if new.num_rows:
                cols = new.column_names
                cur.executemany(f"INSERT INTO {self.table} ({', '.join(map(self._col, cols))}) VALUES ({', '.join('?' * len(cols))})", list(zip(*(c.to_pylist() for c in new.columns))))
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

    def _delete(self, cur, key, rows):
        shapes: dict[tuple, list] = {}
        for r in rows:  # null is a value here, but `= NULL` never holds in SQL
            shapes.setdefault(tuple(v is None for v in r), []).append([v for v in r if v is not None])
        for null, vals in shapes.items():
            where = " AND ".join(self._col(c) + (" IS NULL" if n else " = ?") for c, n in zip(key, null))
            sql = f"DELETE FROM {self.table} WHERE {where}"
            cur.executemany(sql, vals) if any(not n for n in null) else cur.execute(sql)

    def __str__(self):
        return f"SqlTable({self.table}, {self.mode})"


# --- delivery ---------------------------------------------------------------------------------------

class Delivery:
    """Brings one sink up to date. What could not be written stays pending, is merged with later
    changes, and is tried again, so a sink that was away for a while catches up with one write."""

    def __init__(self, name, rel, sink, live):
        self.name, self.schema, self.sink = name, rel.node.schema, sink
        self.key = bind(name, rel, sink, live)
        self.at = [rel.node.names.index(k) for k in self.key or ()]
        self.added, self.removed = Counter(), Counter()
        self.held = Counter() if sink.mode == "update" and rel.key is not None else None  # a declared key is checked
        self.error: Exception | None = None

    def push(self, added, removed):
        a, r = self.added + Counter(added), self.removed + Counter(removed)
        self.added, self.removed = a - r, r - a
        if self.held is not None:
            self.held.update(map(self._key, added))
            self.held.subtract(map(self._key, removed))
            self.held = +self.held

    def _key(self, row):
        return tuple(row[i] for i in self.at)

    def table(self, rows, schema=None) -> pa.Table:
        want, rows = pa_schema(schema or self.schema), list(rows)
        return pa.table([pa.array(c, f.type) for c, f in zip(zip(*rows) if rows else [()] * len(want), want)], schema=want)

    def write(self, read) -> str:
        """`read` returns the whole output. Returns what was sent, for logs."""
        mode = self.sink.mode
        if mode == "replace":
            t = read()
            self.sink.write(t)
            note = f"{t.num_rows:,} rows"
        elif mode == "update":
            if self.held is not None and (twice := [k for k, n in self.held.items() if n > 1]):
                raise ValueError(f"output {self.name!r}: {', '.join(self.key)} = {', '.join(map(str, twice[0]))} is declared to be a key but has {self.held[twice[0]]} rows")
            new = {self._key(r): r for r in self.added}
            gone = {k for k in map(self._key, self.removed) if k not in new}
            types = dict(self.schema)
            keys = [(k, types[k]) for k in self.key]
            self.sink.write(self.table(new.values()), self.table(gone, keys) if keys else pa.table({}))
            note = f"{len(new):,} upserts, {len(gone):,} deletes"
        else:
            a, r = self.table(self.added.elements()), self.table(self.removed.elements())
            self.sink.write(*((a,) if mode == "append" else (a, r)))
            note = f"{a.num_rows:,} added" + (f", {r.num_rows:,} removed" if mode == "changes" else "")
        self.added, self.removed = Counter(), Counter()
        return f"{self.name} -> {self.sink}: {note}"

    def cycle(self, read):
        """For table apps: a sink that fails must not stop the app."""
        if not self.added and not self.removed:
            self.error = None
            return
        try:
            self.write(read)
            self.error = None
        except Exception as e:
            if self.error is None:  # say so once, not on every cycle
                logging.getLogger("relq").exception("sink of %r failed; retrying after every cycle", self.name)
            self.error = e
