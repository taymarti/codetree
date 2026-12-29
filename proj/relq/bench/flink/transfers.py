"""Do intermediate results add up? Money moves between four accounts, so balances always total 0.

    python bench/flink/transfers.py            # relq; and Flink, where PyFlink is installed (it needs Python < 3.13)

Until every account has both paid and received, the query leaves some out, so its true answer isn't 0 for
the first few transfers. A total counts as wrong if the query doesn't have it after any whole number of
transfers. Every total that an engine puts out along the way is counted, not just the last.
"""
import json
import os
import random
import tempfile

r, ACCOUNTS = random.Random(5), "ABCD"
moves = []
for i in range(300):
    a, b = (ACCOUNTS[i], ACCOUNTS[(i + 1) % 4]) if i < 4 else r.sample(ACCOUNTS, 2)
    moves.append({"id": i, "src": a, "dst": b, "qty": r.randrange(1, 10)})


def true_answers():
    out, got, paid = set(), {}, {}
    for m in moves:
        got[m["dst"]] = got.get(m["dst"], 0) + m["qty"]
        paid[m["src"]] = paid.get(m["src"], 0) + m["qty"]
        both = got.keys() & paid.keys()
        out.add(sum(got[a] - paid[a] for a in both) if both else None)
    return out


def report(name, values):
    right = true_answers()
    wrong = [v for v in values if v not in right]
    print(f"{name:32} {len(values):5} totals, {len(wrong):5} wrong, off by up to {max(map(abs, wrong), default=0):4}, last {values[-1]}")


def relq_():
    import relq as rq
    from relq import I64, STR, Program, col, count
    m = rq.dataset("moves", {"id": I64, "src": STR, "dst": STR, "qty": I64})
    got = m.group_by("dst").agg(q=col.qty.sum()).select("q", a=col.dst)
    paid = m.group_by("src").agg(p=col.qty.sum()).select("p", a=col.src)
    total = got.join(paid, on="a").select(v=col.q - col.p).agg(v=col.v.sum(), n=count())
    for engine in ("pandas", "live"):
        seen = []
        x = Program(total=total).start(engine=engine)
        x.listen(lambda now, ch: seen.extend(r["v"] for r in ch["total"].added) if "total" in ch else None)
        for row in moves:
            x.post(m, row)
        x.run()
        report(f"relq, {engine}", seen)


def flink():
    from pyflink.table import EnvironmentSettings, TableEnvironment
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "moves.json"), "w") as f:
        f.write("\n".join(map(json.dumps, moves)))
    sql = """with got as (select dst a, sum(qty) q from moves group by dst), paid as (select src a, sum(qty) q from moves group by src)
             select sum(got.q - paid.q) from got join paid on got.a = paid.a"""
    for name, stream, conf in (("Flink, streaming", True, {}), ("Flink, streaming, mini-batch", True, {"table.exec.mini-batch.enabled": "true", "table.exec.mini-batch.allow-latency": "1 s", "table.exec.mini-batch.size": "100"}), ("Flink, batch", False, {})):
        s = EnvironmentSettings.new_instance()
        e = TableEnvironment.create((s.in_streaming_mode() if stream else s.in_batch_mode()).build())
        for k, v in {"parallelism.default": "1", **conf}.items():
            e.get_config().set(k, v)
        e.execute_sql(f"create table moves(id bigint, src string, dst string, qty bigint) with ('connector'='filesystem', 'format'='json', 'path'='file://{d}')")
        with e.execute_sql(sql).collect() as rows:
            report(name, [x[0] for x in rows if x.get_row_kind().name in ("INSERT", "UPDATE_AFTER")])


if __name__ == "__main__":
    try:
        relq_()
    except ImportError as e:
        print("relq:", e)
    try:
        flink()
    except ImportError as e:
        print("Flink:", e)
