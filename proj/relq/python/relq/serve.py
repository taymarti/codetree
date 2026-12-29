"""What a running program offers to clients: describe, read, follow, request.

    knobs = rq.parameters("knobs", width=0.05, most=3)          # a dataset with one row and defaults
    quotes = knobs.on(quotes).with_columns(bid=col.mid - col.width)

    api = rq.Api(m, writable=[knobs, orders_by_hand])
    api.serve(8080)                                             # in a thread, on this machine only
    c = rq.Client("http://127.0.0.1:8080")
    c.request("knobs", {**c.read("knobs")[0], "width": 0.1})
    for change in c.follow("positions", sym="A"): ...

Everything a client can do is one of these four, and everything it writes is a row in a dataset, so it is
recorded and replayed like any other event. A client sees the state after an event and all it caused,
never in between. A slow client gets fewer, larger changes, not a growing queue.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter

from .datasets import Dataset, dataset
from .dsl import Rel, lit
from .events import EventManager, order
from .ir import BOOL, F64, I64, STR


class Parameters(Dataset):
    """One row of settings that a program reads like any other data, so they can change while it runs."""

    def on(self, rel: Rel) -> Rel:
        """`rel` with every parameter as an extra column."""
        if both := sorted(set(rel.schema) & set(self.schema)):
            raise ValueError(f"{self.name} and the relation both have columns {both}")
        return rel.with_columns(one=lit(0)).join(self, on="one").select(*rel.schema, *(c for c in self.schema if c != "one"))


def parameters(name: str, doc: str = "", **defaults) -> Parameters:
    types = {bool: BOOL, int: I64, float: F64, str: STR}
    if bad := [k for k, v in defaults.items() if type(v) not in types] or [k for k in defaults if k == "one"]:
        raise TypeError(f"{name}: give {bad} as a number, text or truth value" if bad != ["one"] else f"{name}: `one` is taken")
    d = dataset(name, {"one": I64, **{k: types[type(v)] for k, v in defaults.items()}}, key="one", doc=doc)
    d.__class__ = Parameters
    d.defaults = [{"one": 0, **defaults}]
    return d


class Follower:
    """One client's view of one output. `next` gives what changed since the last time."""

    def __init__(self, api, output, where):
        self.api, self.output, self.where = api, output, where
        self.ready, self.closed, self.first, self.version = threading.Condition(), False, True, api.version
        self.net = Counter(tuple(r.items()) for r in api._rows(output, where))

    def _tell(self, version, update):
        with self.ready:
            for sign, rows in ((1, update.added), (-1, update.removed)):
                for r in rows:
                    if all(r[c] == v for c, v in self.where.items()):
                        t = tuple(r.items())
                        self.net[t] += sign
                        if not self.net[t]:
                            del self.net[t]
            self.version = version
            if self.net:
                self.ready.notify_all()

    def next(self, timeout: float | None = None) -> dict | None:
        """{"version", "added", "removed"}, and "first" with everything there is. None after `timeout`."""
        with self.ready:
            if not self.ready.wait_for(lambda: self.net or self.first or self.closed, timeout) or self.closed:
                return None
            rows = sorted(self.net.items(), key=lambda x: order(tuple(v for _, v in x[0])))
            out = {"version": self.version, "added": [dict(t) for t, n in rows for _ in range(n)], "removed": [dict(t) for t, n in rows for _ in range(-n)]}
            if self.first:
                out["first"] = True
            self.net, self.first = Counter(), False
            return out

    def close(self):
        with self.api.lock:
            if self in self.api.followers:
                self.api.followers.remove(self)
        with self.ready:
            self.closed = True
            self.ready.notify_all()


class Refused(PermissionError):
    pass


class Api:
    """
    writable   the datasets that clients may write to. None by default
    may        may(user, action, name) -> whether; action is "read" or "write". Everything by default
    """

    def __init__(self, manager: EventManager, writable=(), may=None):
        self.m, self.may, self.version = manager, may or (lambda user, action, name: True), manager.events
        self.writable = {d if isinstance(d, str) else d.node.name for d in writable}
        if bad := sorted(self.writable - manager.open):
            raise ValueError(f"nobody outside may write to {bad}; have {sorted(manager.open)}")
        self.followers: list[Follower] = []
        self.lock = manager.busy
        self.changed: dict = {}
        self.server = None
        manager.listen(self._heard)
        manager.after_event.append(self._settled)

    def _heard(self, now, updates):
        for o, u in updates.items():
            have = self.changed.get(o)
            if have is None:
                self.changed[o] = type(u)(o, list(u.added), list(u.removed))
            else:
                have.added += u.added
                have.removed += u.removed

    def _settled(self):
        changed, self.changed, self.version = self.changed, {}, self.m.events
        for f in list(self.followers):
            for o in changed.keys() & {self.m.output_of[f.output]}:
                f._tell(self.version, changed[o])

    def _allow(self, user, action, name):
        if action == "read" and name not in self.m.program.outputs or action == "write" and name not in self.writable:
            raise KeyError(f"nothing called {name!r} to {action}")
        if not self.may(user, action, name):
            raise Refused(f"not allowed to {action} {name}")

    def _where(self, name, where, schema):
        if bad := sorted(set(where) - set(schema)):
            raise ValueError(f"{name} has no column {bad}")
        return where

    def _rows(self, output, where) -> list[dict]:
        o = self.m.output_of[output]
        rows = self.m.mirrors[o].find(where) if o in self.m.mirrors else [r for r in self.m.read(output).to_pylist() if all(r[c] == v for c, v in where.items())]
        return sorted(rows, key=lambda r: order(tuple(r.values())))

    # --- the four

    def describe(self, user=None) -> dict:
        """What there is, for programs as well as people: outputs with their columns, and what can be written."""
        from .datasets import KNOWN
        out = {n: r for n, r in self.m.program.outputs.items() if self.may(user, "read", n)}
        about = lambda d: {k: v for k, v in (("doc", d.doc), ("units", d.units), ("owner", d.owner)) if v} if isinstance(d, Dataset) else {}  # noqa: E731
        ins = {}
        for n in sorted(self.writable):
            if self.may(user, "write", n):
                d, s = KNOWN.get(n), self.m.rt.sources[n]
                ins[n] = {"columns": dict(s.schema), "key": list(s.key or ()), **about(d), **({"defaults": d.defaults[0]} if d is not None and d.defaults else {})}
        return {"version": self.version, "meaning": self.m.program.meaning, "outputs": {n: {"columns": dict(r.schema), "key": list(self._key(r) or ()), **about(r)} for n, r in out.items()}, "inputs": ins}

    @staticmethod
    def _key(r):
        from .sinks import key_of
        return r.key or key_of(r.node)

    def read(self, output: str, where: dict | None = None, limit: int | None = None, user=None) -> dict:
        self._allow(user, "read", output)
        where = self._where(output, where or {}, self.m.program.outputs[output].schema)
        with self.lock:
            rows = self._rows(output, where)
            return {"version": self.version, "rows": rows[:limit], "total": len(rows)}

    def follow(self, output: str, where: dict | None = None, user=None) -> Follower:
        self._allow(user, "read", output)
        where = self._where(output, where or {}, self.m.program.outputs[output].schema)
        with self.lock:
            f = Follower(self, output, where)
            self.followers.append(f)
            return f

    def request(self, dataset: str, rows=(), delete=(), user=None, timeout: float = 30.0) -> dict:
        """Write rows, and wait until everything they lead to inside the program is done. Whatever services
        reply comes later."""
        self._allow(user, "write", dataset)
        done, at = threading.Event(), []
        self.m.post(dataset, rows, delete=delete, done=lambda: (at.append(self.m.events), done.set()))
        if not done.wait(timeout):
            raise TimeoutError("the program has stopped" if self.m.error else "the program is busy, or not running. The rows are still waiting")
        if self.m.error:
            raise RuntimeError("the program stopped while handling this") from self.m.error
        return {"version": at[0]}

    # --- over HTTP

    def serve(self, port: int = 0, host: str = "127.0.0.1", user=None) -> str:
        """Answer HTTP in a thread, and return the address. `user(headers)` says who is asking, or None to
        turn them away. Without it, only this machine is served.

        GET  /describe
        GET  /read/<output>?column=value&_limit=100
        GET  /follow/<output>?column=value       server-sent events
        POST /request/<dataset>                  {"rows": [...], "delete": [...]}
        _text=1 gives i64 as text, for clients that can't hold 64 bits, such as JavaScript."""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        here = {"127.0.0.1", "localhost", "::1"}
        if host not in here and user is None:
            raise ValueError("to be reached from other machines, the program has to know who is asking: give user=")
        api = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, form, *args):
                logging.getLogger("relq").debug(form, *args)

            def send(self, code, body):
                data = json.dumps(body, allow_nan=False).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def answer(self, post):
                try:
                    url = urllib.parse.urlsplit(self.path)
                    what, _, name = url.path.strip("/").partition("/")
                    args = dict(urllib.parse.parse_qsl(url.query, keep_blank_values=True))
                    text, limit = args.pop("_text", "") == "1", args.pop("_limit", None)
                    who = user(self.headers) if user else "local"
                    if who is None:
                        return self.send(401, {"error": "who are you?"})
                    # Web pages elsewhere must not get at a program on this machine through the browser.
                    if user is None and (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]") not in here:
                        return self.send(403, {"error": "this address is only for this machine"})
                    if post:
                        if self.headers.get_content_type() != "application/json":
                            return self.send(415, {"error": "send application/json"})
                        size = int(self.headers.get("Content-Length") or 0)
                        if size > 16_000_000:
                            return self.send(413, {"error": "too much at once"})
                        body = json.loads(self.rfile.read(size))
                        if what != "request":
                            raise KeyError(f"can't post to {what!r}")
                        columns = api.m.rt.sources[name].types if name in api.writable else {}
                        rows = [{c: _back(v, columns.get(c)) for c, v in r.items()} for r in body.get("rows", ())]
                        return self.send(200, api.request(name, rows, body.get("delete", ()), who))
                    if what == "describe":
                        return self.send(200, api.describe(who))
                    schema = api.m.program.outputs[name].schema if name in api.m.program.outputs else {}
                    where = {c: _parse(v, schema.get(c)) for c, v in args.items()}
                    if what == "read":
                        got = api.read(name, where, int(limit) if limit else None, who)
                        return self.send(200, {**got, "rows": [_out(r, schema, text) for r in got["rows"]]})
                    if what == "follow":
                        return self.stream(api.follow(name, where, who), schema, text)
                    raise KeyError(f"nothing at {url.path}")
                except (Refused, KeyError, ValueError, TypeError, TimeoutError, RuntimeError) as e:
                    code = 403 if isinstance(e, Refused) else 404 if isinstance(e, KeyError) else 400 if isinstance(e, (ValueError, TypeError)) else 503
                    self.send(code, {"error": str(e.args[0]) if e.args else type(e).__name__})
                except (BrokenPipeError, ConnectionError):
                    self.close_connection = True

            def stream(self, f, schema, text):
                self.close_connection = True
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    while not f.closed:
                        x = f.next(5.0)
                        if x is None:
                            self.wfile.write(b": still here\n\n")
                        else:
                            x = {k: [_out(r, schema, text) for r in v] if isinstance(v, list) else v for k, v in x.items()}
                            self.wfile.write(b"data: " + json.dumps(x, allow_nan=False).encode() + b"\n\n")
                        self.wfile.flush()
                finally:
                    f.close()

            def do_GET(self):
                self.answer(False)

            def do_POST(self):
                self.answer(True)

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, address):  # a client that has gone is no news
                logging.getLogger("relq").debug("client %s", address, exc_info=True)

        self.server = Server((host, port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True, name="relq-api").start()
        return f"http://{host}:{self.server.server_address[1]}"

    def close(self):
        for f in list(self.followers):
            f.close()
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        if self._heard in self.m.listeners:
            self.m.listeners.remove(self._heard)
            self.m.after_event.remove(self._settled)


def _out(row, schema, text):
    """A row as strict JSON: it knows no infinity."""
    return {c: str(v) if text and schema[c] == I64 and v is not None else ("Infinity" if v > 0 else "-Infinity") if isinstance(v, float) and math.isinf(v) else v for c, v in row.items()}


def _back(v, t):
    if isinstance(v, str) and t in (I64, F64):
        return int(v) if t == I64 else float(v)
    return float(v) if t == F64 and type(v) is int else v


def _parse(v: str, t):
    if t == BOOL:
        if v not in ("true", "false"):
            raise ValueError(f"{v!r} is neither true nor false")
        return v == "true"
    return int(v) if t == I64 else float(v) if t == F64 else v


class Client:
    """The other end, for Python."""

    def __init__(self, url: str, headers: dict | None = None, timeout: float = 30.0):
        self.url, self.headers, self.timeout = url.rstrip("/"), dict(headers or {}), timeout
        self.about = self.describe()

    def _open(self, path, body=None, **query):
        query = {k: str(v).lower() if isinstance(v, bool) else v for k, v in query.items()}
        url = f"{self.url}/{path}" + ("?" + urllib.parse.urlencode(query) if query else "")
        data = None if body is None else json.dumps(body).encode()
        r = urllib.request.Request(url, data, {**self.headers, **({"Content-Type": "application/json"} if body is not None else {})})
        try:
            return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r, timeout=self.timeout) if "127.0.0.1" in self.url else urllib.request.urlopen(r, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{e.code}: {json.loads(e.read())['error']}") from None

    def describe(self) -> dict:
        with self._open("describe") as r:
            return json.load(r)

    def _rows(self, output, rows):
        t = self.about["outputs"][output]["columns"]
        return [{c: _back(v, t[c]) for c, v in r.items()} for r in rows]

    def read(self, output: str, **where) -> list[dict]:
        with self._open(f"read/{output}", **where) as r:
            return self._rows(output, json.load(r)["rows"])

    def request(self, dataset: str, rows=(), delete=()) -> dict:
        one = lambda x: [x] if isinstance(x, dict) else list(x)  # noqa: E731
        with self._open(f"request/{dataset}", {"rows": one(rows), "delete": one(delete)}) as r:
            return json.load(r)

    def follow(self, output: str, **where):
        """Yields {"version", "added", "removed"}; the first one, marked "first", has everything."""
        with self._open(f"follow/{output}", **where) as r:
            for line in r:
                if line.startswith(b"data: "):
                    x = json.loads(line[6:])
                    yield {**x, "added": self._rows(output, x["added"]), "removed": self._rows(output, x["removed"])}
