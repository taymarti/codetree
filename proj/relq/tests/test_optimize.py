"""An optimized plan must give the same answer as the plan it came from."""
import os
import random

from gen import canon, rel, script

from relq import Rel, open_session
from relq.optimize import optimize


def test_same_answer():
    smaller = 0
    for seed in range(int(os.environ.get("RELQ_OPT", 800))):
        r = random.Random(seed)
        q = rel(r, r.randint(1, 5))
        o = Rel(optimize(q.node))
        assert o.node.schema == q.node.schema
        assert optimize(o.node) == o.node, f"seed {seed}: not settled"
        smaller += len(o.plan().nodes) < len(q.plan().nodes)
        with open_session(q, "pandas") as a, open_session(o, "pandas") as b, open_session(o, "live") as c:
            for ups, dels in script(r, 3):
                for s in (a, b, c):
                    s.tick(*({n: v for n, v in d.items() if n in s.sources} for d in (ups, dels)))
            want = canon(a.snapshot())
            assert canon(b.snapshot()) == want and canon(c.snapshot()) == want, f"seed {seed}\n{q.explain()}\n\n{o.explain()}"
    assert smaller
