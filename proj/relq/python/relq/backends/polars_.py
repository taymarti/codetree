"""Batch lowering to Polars, done in Rust (crates/relq-polars)."""
import pyarrow as pa
import relq_polars

from ..data import ipc, pa_schema
from ..session import BatchSession


class Session(BatchSession):
    def execute(self, tables):
        out = relq_polars.execute(self.plan.json(), [(n, ipc(t, True)) for n, t in tables.items()])
        return pa.ipc.open_file(out).read_all().cast(pa_schema(self.plan.root.schema))

    def explain(self) -> str:
        return relq_polars.explain(self.plan.json(), [(n, ipc(t, True)) for n, t in self.tables().items()])
