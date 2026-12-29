"""Arrow is the interchange format: any leaf that yields Arrow can feed any backend."""
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc

PA = {"i64": pa.int64(), "f64": pa.float64(), "bool": pa.bool_(), "str": pa.string()}


def pa_schema(schema) -> pa.Schema:
    return pa.schema([(c, PA[t]) for c, t in schema])


def to_arrow(data, schema) -> pa.Table:
    """Accepts pyarrow, pandas, a dict of columns, a list of dicts, or anything exporting an Arrow stream."""
    want = pa_schema(schema)
    if isinstance(data, pa.RecordBatch):
        data = pa.Table.from_batches([data])
    elif isinstance(data, pd.DataFrame):
        data = pa.Table.from_pandas(data, preserve_index=False)
    elif isinstance(data, dict):
        data = pa.table({c: pa.array(data[c], want.field(c).type) for c in want.names}, schema=want)
    elif isinstance(data, list):
        data = pa.Table.from_pylist(data, schema=want)
    elif not isinstance(data, pa.Table):
        data = pa.table(data)
    t = data.select(want.names).cast(want)
    for i, f in enumerate(want):
        if f.type == pa.float64():  # NaN is null, see ir.py
            c = t.column(i)
            t = t.set_column(i, f, pc.if_else(pc.is_nan(c), pa.scalar(None, f.type), c))
    return t.combine_chunks()


def ipc(t: pa.Table, file: bool) -> bytes:
    sink = pa.BufferOutputStream()
    with (pa.ipc.new_file if file else pa.ipc.new_stream)(sink, t.schema) as w:
        w.write_table(t)
    return sink.getvalue().to_pybytes()
