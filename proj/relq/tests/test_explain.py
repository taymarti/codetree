"""The pandas source printed by explain() must compute what the reference backend computes."""
import os
import random

import pyarrow as pa
from gen import canon, rel, script

from relq import open_session
from relq.data import pa_schema


def test_pandas_source_matches_reference():
    for seed in range(int(os.environ.get("RELQ_EXPLAIN", 500))):
        r = random.Random(seed)
        q = rel(r, r.randint(1, 4))
        code = q.explain("pandas")
        assert q.explain("plan").count("\n") == len(q.plan().nodes) - 1
        with open_session(q, "pandas") as ref:
            for ups, dels in script(r, 3):
                ref.tick(*({n: v for n, v in d.items() if n in ref.sources} for d in (ups, dels)))
            env = {n: t.to_pylist() for n, t in ref.tables().items()}
            exec(code, env)
            got = pa.Table.from_pandas(env["result"], schema=pa_schema(q.node.schema), preserve_index=False)
            assert canon(got) == canon(ref.snapshot()), f"seed {seed}\n{code}"
