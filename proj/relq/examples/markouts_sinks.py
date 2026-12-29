"""One program, three deployments that differ only in what its names are bound to."""
import json
import sqlite3
import tempfile
from pathlib import Path

import pyarrow.parquet as pq
from markouts import DATA, by_client, marks

import relq as rq

# --- the program: what is computed, and the names of its results ---
app = rq.App(by_client=by_client, marks=marks)


def publish(added, removed):
    """Stand-in for a message bus."""
    for sign, t in (("-", removed), ("+", added)):
        for r in t.to_pylist():
            print("   bus", sign, json.dumps({c: r[c] for c in ("id", "m0", "m5", "edge")}))


if __name__ == "__main__":
    folder = Path(tempfile.mkdtemp())
    print("1. once, into files")
    rq.run(app, "live", log=lambda m: print("  ", m), to={"by_client": rq.File(folder / "by_client.parquet"), "marks": rq.File(folder / "marks.csv")}, **DATA)
    print(pq.read_table(folder / "by_client.parquet").to_pandas().to_string())

    print("\n2. live, into a database table and onto a bus")
    db = sqlite3.connect(":memory:")
    db.execute(f"CREATE TABLE client_markouts ({', '.join(by_client.schema)})")
    rt = app.start("python", "live", to={"by_client": rq.SqlTable(db, "client_markouts"), "marks": rq.Send(publish)})
    for name in DATA:
        for row in DATA[name]:
            rt.stage(**{name: [row]})
            rt.cycle()
    print("  ", db.execute("SELECT * FROM client_markouts").fetchall())
    assert not rt.behind

    print("\n3. bindings that can't work are refused before anything runs")
    for out, sink in (("marks", rq.Send(publish, "append")), ("by_client", rq.SqlTable(db, "client_markouts", {"client": "customer"}))):
        try:
            app.start(to={out: sink})
        except ValueError as e:
            print("  ", e)
