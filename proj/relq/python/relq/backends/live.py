"""Incremental execution on the Rust engine in crates/relq-live."""
import pyarrow as pa
import relq_live

from ..data import ipc
from ..session import Session as Base


class Session(Base):
    incremental = True

    def __init__(self, plan, notes=None, keep=True):
        """`notes` come from final.annotate. With them, rows that can't matter any more are forgotten."""
        super().__init__(plan)
        self.engine = relq_live.Live(plan.json() if notes is None else plan.json(notes, clocks=[s.name for s in plan.sources if s.time], forget=True, keep=keep))
        self.now: dict[str, int] = {}

    def move(self, **clocks):
        """Clocks for the next tick: from then on, sources have no more rows before these times."""
        self.now.update(clocks)

    def _tick(self, ups, dels):
        now, self.now = self.now, {}
        self.engine.tick([(n, ipc(ups[n], False) if n in ups else None, ipc(dels[n], False) if n in dels else None)
                          for n in ups.keys() | dels.keys()], list(now.items()))

    def held(self) -> dict[str, int]:
        """Rows the engine holds: in tables, waiting for `final()`, and entries in the indexes of joins and groups."""
        return dict(zip(("rows", "waiting", "index"), self.engine.held()))

    def snapshot(self):
        return pa.ipc.open_stream(self.engine.snapshot()).read_all()

    def delta(self) -> pa.Table:
        """Output change made by the last tick, with `__weight` -1 for removed rows and +1 for added."""
        return pa.ipc.open_stream(self.engine.delta()).read_all()
