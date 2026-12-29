"""Differential tests: every backend must agree with pandas after every cycle."""
import os
import random

import pytest
from gen import canon, rel, script

from relq import open_session
from relq.session import BACKENDS

N = {"polars": 300, "live": 1500, "deephaven": 40}
N = {k: int(os.environ.get(f"RELQ_{k.upper()}", v)) for k, v in N.items()}


@pytest.mark.parametrize("backend", [b for b in BACKENDS if b != "pandas"])
def test_matches_reference(backend):
    pytest.importorskip({"polars": "relq_polars", "live": "relq_live", "deephaven": "deephaven_server"}[backend])
    for seed in range(N[backend]):
        r = random.Random(seed)
        q = rel(r, r.randint(1, 4))
        shadow = []
        with open_session(q, "pandas") as ref, open_session(q, backend) as s:
            for i, (ups, dels) in enumerate(script(r, 5)):
                ups, dels = ({n: v for n, v in d.items() if n in ref.sources} for d in (ups, dels))
                ref.tick(ups, dels)
                s.tick(ups, dels)
                want, got = canon(ref.snapshot()), canon(s.snapshot())
                assert got == want, f"seed {seed}, cycle {i}, {backend}"
                if backend == "live":  # published deltas must integrate to the same relation
                    d = s.delta()
                    w = d.column("__weight").to_pylist()
                    rows = [(canon(d.slice(j, 1).drop_columns("__weight"))[0], x) for j, x in enumerate(w)]
                    for row, x in rows:
                        shadow.append(row) if x == 1 else shadow.remove(row)
                    assert sorted(map(repr, shadow)) == sorted(map(repr, want)), f"delta: seed {seed}, cycle {i}"
