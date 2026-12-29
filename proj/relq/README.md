# relq

A typed relational language in Python with one plan format and four engines behind it, and a runtime for programs that react to data.

You write what you want as relations over named datasets. Where the data is, which engine does the work, and whether it happens once or all day are decided elsewhere, so the same definition serves research, a dashboard and a program that acts.

```python
import relq as rq
from relq import F64, I64, STR, col

QUOTES = [                                         # list of dicts: prices of two bonds; ts is in seconds
    {"sym": "10Y", "ts": 0,  "mid": 99.5},
    {"sym": "10Y", "ts": 30, "mid": 99.75},
    {"sym": "2Y",  "ts": 40, "mid": 100.25},
    {"sym": "10Y", "ts": 70, "mid": 99.25},
]

quotes = rq.dataset("quotes", {"sym": STR, "ts": I64, "mid": F64}, time="ts", late=2)            # what the rows look like
bars = (quotes.select("sym", "mid", minute=col.ts.bucket(60))                                    # what we want to know
        .group_by("sym", "minute").agg(high=col.mid.max(), low=col.mid.min()))
```

Ask once, over history:

```python
print(rq.run(bars, "polars", quotes=QUOTES).sort_by([("sym", "ascending"), ("minute", "ascending")]).to_pandas().to_string(index=False))
```

```text
sym  minute   high    low
10Y       0  99.75  99.50
10Y      60  99.25  99.25
 2Y       0 100.25 100.25
```

Or keep it up to date, and get each bar once, when no quote can change it any more:

```python
app = rq.App(bars=bars.final()).start("python", "live")
for quote in QUOTES:                               # quote: dict, as it would arrive
    app.stage(quotes=[quote])
    app.cycle()
    print(quote["ts"], app.read("bars").to_pylist())
```

```text
0 []
30 []
40 []
70 [{'sym': '2Y', 'minute': 0, 'high': 100.25, 'low': 100.25}, {'sym': '10Y', 'minute': 0, 'high': 99.75, 'low': 99.5}]
```

## Documentation

- [Start here](docs/index.md)
- [Motivation](docs/motivation.md): why it exists, how it compares, and what it costs
- [Quick start](docs/quickstart.md) for users, and [Extending relq](docs/extending.md) for people who add datasets and sources
- Tutorials: [relations](docs/tutorial-1-relations.md), [live and final results](docs/tutorial-2-live-and-final.md), [datasets](docs/tutorial-3-datasets.md), [programs](docs/tutorial-4-programs.md), [subscriptions and recovery](docs/tutorial-5-subscriptions-and-recovery.md), [trading](docs/tutorial-6-trading.md)
- [relq and Deephaven](docs/deephaven.md)
- [Reference](docs/reference.md), [Theory and references](docs/theory.md), [Roadmap](docs/roadmap.md)

## Engines

| Engine | Runs in | How it works | For |
|---|---|---|---|
| `pandas` | Python | computes everything again | the reference: written to be obviously right, not fast |
| `polars` | Rust, `crates/relq-polars` | computes everything again, optimised | large questions asked once |
| `live` | Rust, `crates/relq-live` | follows changes | anything that runs |
| `deephaven` | Java | follows changes | live tables that people look at |

## Build

Needs Python 3.11 or later and Rust, and Java 17 or later for Deephaven.

```sh
make build        # compiles both Rust engines. The first time takes long, over 20 minutes on 2 cores
make test
```

| Folder | |
|---|---|
| `python/relq` | the language, the runtime and the engines' Python side |
| `python/relq_trading` | orders, limits and a simulated market, on top of relq. relq doesn't know it exists |
| `crates`, `java` | the Rust engines, and a small bridge to Deephaven |
| `examples` | complete programs |
| `tests`, `bench` | random tests against the reference, and measurements |

## State

The Python code is the reference: a feature exists only if it is there and a test covers it. Everything was tested with made-up data on one machine. It hasn't run in production, on Deephaven Enterprise, or against a real trading venue. The [limits](docs/reference.md#limits) are listed, and so is [what comes next](docs/roadmap.md#planned).
