# Theory

relq rests on a handful of ideas, most of them older than the tools that use them. This page explains each one, shows it at work, and says where it comes from. The last part lists the [references](#references) with a line on what relq takes from each.

None of this is needed to use relq. It is here for those who want to judge the design, extend it, or explain it to somebody else.

## The data on this page

```python
import relq as rq
from relq import F64, I64, STR, col, count

TRANSFERS = [                                      # list of dicts: money moved between accounts
    {"id": 1, "src": "A", "dst": "B", "amount": 5},
    {"id": 2, "src": "B", "dst": "A", "amount": 3},
    {"id": 3, "src": "A", "dst": "B", "amount": 2},
    {"id": 4, "src": "B", "dst": "A", "amount": 7},
]
QUOTES = [                                         # list of dicts: prices, times in seconds, in the order they arrive
    {"sym": "10Y", "ts": 10,  "mid": 99.50},
    {"sym": "10Y", "ts": 50,  "mid": 99.75},
    {"sym": "10Y", "ts": 65,  "mid": 99.25},
    {"sym": "10Y", "ts": 58,  "mid": 99.90},       # arrives 7 seconds behind the newest
    {"sym": "10Y", "ts": 125, "mid": 99.50},
]

transfers = rq.dataset("transfers", {"id": I64, "src": STR, "dst": STR, "amount": I64})
quotes = rq.dataset("quotes", {"sym": STR, "ts": I64, "mid": F64}, time="ts", late=10)
```

## 1. Relations and snapshots

The relational model separates what is asked from how it is found [[Codd 1970](#references)]. A relation is a set of facts. A query is an expression over relations and is itself a relation, so queries can be built from queries.

relq keeps two consequences strictly:

- **A result has no order.** Order would tie the meaning to one way of computing it.
- **Meaning is defined on snapshots.** At any moment t the sources hold certain rows, and the output is `query(sources at t)`. Nothing else is said about it: not when it is computed, not from what intermediate results.

The second is the contract of every engine, and it is what tests check: after each change, the output of an engine has to equal the reference evaluated on the rows at that point.

A table and a stream of changes carry the same information. Adding up the changes gives the table, and comparing successive tables gives the changes [[Sax et al. 2018](#references)]. relq treats this as an implementation matter. A user writes about tables, an engine passes changes, and changes appear where the program meets the world: in sinks, components and clients. The authors of Google's Dataflow model reach a similar view when they look back at it after ten years: retractions belong inside the engine, and users should meet them only at its edges [[Akidau et al. 2026](#references)].

## 2. Computing changes from changes

If a table has a million rows and one arrives, evaluating the query again does a million rows of work for one row of news. Incremental view maintenance derives the change of the output from the change of the inputs [[Gupta et al. 1993](#references)]. For a filter or a sum the rule is plain. For a join of `A` and `B`, with `ΔA` and `ΔB` the changes:

```
Δ(A ⋈ B)  =  ΔA ⋈ B  +  A ⋈ ΔB  +  ΔA ⋈ ΔB
```

Changes carry signs: a row that is taken back counts as -1. Later work treats such signed collections as an algebra in which these rules can be derived mechanically, for nested and recursive queries too [[Koch et al. 2014](#references), [Budiu et al. 2023](#references)].

relq's Rust engine works this way. Here is a running total, and what one new row changes:

```python
received = transfers.group_by("dst").agg(total=col.amount.sum())

app = rq.App(received=received)
running = app.start("python", "live")
running.stage(transfers=TRANSFERS[:2])
running.cycle()
running.stage(transfers=TRANSFERS[2:3])            # one more transfer, to B
change = running.cycle()["received"]               # Update, with .added and .removed
print("removed", change.removed)
print("added  ", change.added)
running.close()
```

```text
removed [{'dst': 'B', 'total': 5}]
added   [{'dst': 'B', 'total': 7}]
```

A's total isn't mentioned, because nothing about it changed. Whether an engine reruns or maintains is invisible in the results, which is why a slow, plain one can serve as the reference for a fast one.

## 3. One consistent state after another

Maintaining changes raises a problem that rerunning doesn't have. If a value reaches a join along two paths, the join may see the new value on one side and still the old one on the other. For a moment it shows a result that was never true.

Money makes this easy to see. Every transfer leaves one account and enters another, so the balances of all accounts always add up to zero:

```python
paid = transfers.group_by("src").agg(out=col.amount.sum())
balance = received.join(paid, on=[("dst", "src")]).select(account=col.dst, value=col.total - col.out)
total = balance.agg(value=col.value.sum(), accounts=count())

app = rq.App(total=total)
running = app.start("python", "live")
seen = []                                          # list of dicts: every value the total ever had
for row in TRANSFERS:
    running.stage(transfers=[row])
    if update := running.cycle().get("total"):
        seen += update.added
running.close()
print(seen)
```

```text
[{'value': 0, 'accounts': 2}]
```

The total first appears when both accounts have paid and received. It is 0 then and never anything else, although each transfer changes both sides of the join.

Many systems for streams don't do this. A system is called *internally consistent* if every output is the right answer for some of the inputs so far. An experiment much like this one, with ten million transfers, found that Flink's table API and ksqlDB put out mostly wrong totals along the way, while differential dataflow didn't [[Brandon 2021](#references)]. `bench/flink/transfers.py` repeats it on a small scale. With 300 transfers, streaming Flink 2.4 put out 1,034 totals of which 944 were never true, and relq none.

The remedy has long been known. Programs in the synchronous languages, made for control systems in aircraft and power plants, react in steps: within a step, everything is computed in an order that respects dependencies, and nothing outside sees the inside of a step [[Benveniste et al. 2003](#references)]. In reactive programming the wrong values in between are called glitches and are avoided in the same way, by updating in topological order [[Cooper and Krishnamurthi 2006](#references), [Bainomugisha et al. 2013](#references)]. Deephaven does this for tables, once per update cycle. relq does it for tables and components alike.

## 4. Time, and results that are final

Rows have a time of their own, which isn't when they arrive. A result about a minute can't be trusted while rows of that minute may still be on their way. So a program needs some statement about what can no longer happen.

Such statements have been called punctuations [[Tucker et al. 2003](#references)] and, in the form most systems use, watermarks: no row before this time will come any more [[Akidau et al. 2015](#references)]. relq has one per source, called its clock. It is the newest time seen, less what the dataset declares as `late`.

What a clock is good for depends on the query. relq works out for each row of a result which times it depends on, through joins, groups and unions, and releases the row when the clocks have passed them all:

```python
highs = quotes.select("sym", "mid", minute=col.ts.bucket(60)).group_by("sym", "minute").agg(high=col.mid.max())

app = rq.App(now=highs, final=highs.final())
running = app.start("python", "live")
for row in QUOTES:
    running.stage(quotes=[row])
    changes = running.cycle()                      # dict: output name -> Update
    new = {name: [(r["minute"], r["high"]) for r in update.added] for name, update in changes.items()}
    print(f"quote at {row['ts']:3}: {new}")
running.close()
print(highs.final().explain().splitlines()[-1].strip())
```

```text
quote at  10: {'now': [(0, 99.5)]}
quote at  50: {'now': [(0, 99.75)]}
quote at  65: {'now': [(60, 99.25)]}
quote at  58: {'now': [(0, 99.9)]}
quote at 125: {'now': [(120, 99.5)], 'final': [(0, 99.9)]}
#5  Final #4: once quotes is past minute + 59
```

`now` is always right for the rows so far, and is corrected when the late quote arrives. `final` says nothing until the first minute is closed, and then says it once.

There is a theory of when waiting is needed at all. The CALM theorem says that the problems which can be solved consistently without coordination are the monotonic ones, where new input never takes back old output [[Hellerstein and Alvaro 2020](#references)]. A filter is monotonic: its rows can be sent on at once. A maximum isn't, and needs to know that its group is complete. relq uses the distinction in two places. A sink that can only append accepts a query that never takes rows back, and refuses others unless they are made `final()`. And a query whose rows could never become final is refused with the reason.

A row that comes after the clock is handled at the source, once, for the whole program. If each operator judged lateness by itself, one could drop a row that another counts, and the results would contradict each other.

## 5. Where rows come from

A dataset is a relation that a program assumes, and a binding says that some table holds a part of it. Finding out which bindings together answer a query is the problem of *answering queries using views* [[Halevy 2001](#references)]. In the terms of data integration, relq's bindings are the kind in which each source is described by means of the global schema [[Lenzerini 2002](#references)]. That is what lets sources be added without touching the queries.

The general problem is hard. relq solves a small part of it exactly. A binding covers a stretch of time and possibly certain values of other columns, which makes it a box. relq computes the box of rows that a query can depend on, by pushing its conditions down to the sources, and checks that the bindings cover it:

```python
catalog = rq.Catalog()
catalog.bind(quotes, [q for q in QUOTES if q["ts"] < 60], "old", until=60)
catalog.bind(quotes, [q for q in QUOTES if q["ts"] >= 60], "new", since=60)

print(catalog.explain(highs.filter(col.minute == 0)))        # only the first minute, so only one binding
print("--")
print(catalog.explain(highs))
```

```text
quotes: old, where (ts < 60)
--
quotes: old, where (ts < 60)
quotes: new, where (ts >= 60)
```

Every row is read from exactly one binding, so sources may overlap. If a box isn't covered, that is an error, unless the deployment accepts a partial answer by name.

The rest of planning is ordinary: conditions and column lists move towards the sources, and the parts of a query that a server can run are sent to it. Apache Calcite does the same with much more machinery, for many kinds of sources [[Begoli et al. 2018](#references)]. relq's own planner is small because its language is.

## 6. Reactions

Relations can't express everything. Remembering that an order was sent, waiting half a minute, or answering a request takes state and effects. The aim is to add these without losing what the relational part guarantees.

relq's event manager follows the synchronous model. Outside events form one sequence. Each is applied, all relations are brought up to date, and components run in an order derived from what they declare, each after all that write what it reads. Only when nothing is left to do does anything go out. The component below never sees a balance without the total that belongs to it:

```python
alerts = rq.dataset("alerts", {"account": STR, "value": I64, "sum": I64})


@rq.component(reads={"balance": balance, "total": total}, emits=[alerts])
def overdrawn(change, me):
    for row in change.balance.added:
        if row["value"] < 0:
            me.emit(alerts, account=row["account"], value=row["value"], sum=me.row("total")["value"])


program = rq.Program(components=[overdrawn], alerts=alerts)
run = program.start(now=0)
for time, row in enumerate(TRANSFERS):
    run.post(transfers, row, at=time)
run.run()
print(run.rows("alerts"))
```

```text
[{'account': 'A', 'value': -4, 'sum': 0}, {'account': 'A', 'value': -2, 'sum': 0}, {'account': 'B', 'value': -3, 'sum': 0}]
```

What a component writes may lead to more work, for itself or others. By default all of it is done before the next outside event. That choice isn't universal. In csp a value that is fed back arrives in a later engine cycle, so another event of the same instant can come in between. Neither is wrong, but a program can depend on the difference, so relq makes it a [setting](reference.md#settings-of-a-program) of the program.

Since every step follows from the sequence of outside events, running the sequence again gives the same results. This is the state machine approach to reliability: copies of a deterministic machine that see the same inputs in the same order stay identical [[Schneider 1990](#references)]. relq uses it for testing, for research and for restarts:

```python
again = rq.replay(program, run.record)             # raises rq.Diverged if anything differs
print(again.rows("alerts") == run.rows("alerts"))
```

```text
True
```

## 7. Restarts and the world outside

A program that is cut off has to go on as if it hadn't been. Databases write what they are going to do to a log before they do it, and after a crash repeat the log from the last checkpoint [[Mohan et al. 1992](#references)]. relq does the same with outside events. Its checkpoint is simple because the program is a single process and pauses between events. Systems spread over machines need the more careful snapshots of [[Chandy and Lamport 1985](#references)], which Flink's are based on [[Carbone et al. 2017](#references)].

A log can't settle one question: was the last command received by the other side? No amount of care inside the program answers that. It is an instance of the end-to-end argument, by which such guarantees can only be completed by the parties at the ends [[Saltzer et al. 1984](#references)]. So after a restart relq tells each service what it had been told, and which commands are in doubt, and the service compares that with the world. [Tutorial 5](tutorial-5-subscriptions-and-recovery.md) shows it.

## Where relq differs on purpose

| Common choice | relq | Why |
|---|---|---|
| Emit early, correct later | One consistent state per step | A wrong number in between can trigger a reaction that can't be taken back |
| Windows and triggers in the language | Ordinary grouping by a computed column, and `final()` | A bar is a group whose key comes from the time. When to publish is a separate question |
| Late rows handled by each operator | Handled once, at the source | Otherwise two outputs of one program can disagree |
| The engine picks a match if several rows tie | An error, in the reference and the Rust engine | A silent choice differs from engine to engine |
| Nulls and NaN as each engine has them | One set of rules, listed in `python/relq/ir.py` | Results shouldn't change with the engine |
| State inside operators and objects | In datasets where possible, declared where not | Data can be queried, replayed and saved |

The first line has a price. On a stream spread over many machines, one consistent state per step needs coordination, and relq doesn't try: it runs in one process.

## References

The notes say what relq takes from a work, not what is in it.

**Relations and views**

- Codd 1970. [A relational model of data for large shared data banks](https://doi.org/10.1145/362384.362685). The separation of what is asked from how it is found.
- Gupta, Mumick, Subrahmanian 1993. [Maintaining views incrementally](https://doi.org/10.1145/170036.170066). Counting rows with signs, to know when one is gone.
- Koch, Ahmad, Kennedy et al. 2014. [DBToaster: higher-order delta processing for dynamic, frequently fresh views](https://doi.org/10.1007/s00778-013-0348-4). How far maintenance can be pushed when it is compiled.
- Budiu, Chajed, McSherry et al. 2023. [DBSP: automatic incremental view maintenance for rich query languages](https://doi.org/10.14778/3587136.3587137). A small algebra from which incremental forms can be derived.
- Halevy 2001. [Answering queries using views: a survey](https://doi.org/10.1007/s007780100054). The problem behind bindings and coverage.
- Lenzerini 2002. [Data integration: a theoretical perspective](https://doi.org/10.1145/543613.543644). Describing sources by a global schema.
- Begoli, Camacho-Rodríguez, Hyde et al. 2018. [Apache Calcite: a foundational framework for optimized query processing over heterogeneous data sources](https://doi.org/10.1145/3183713.3190662). Planning across engines, with adapters that say what they can do.
- Moseley, Marks 2006. Out of the tar pit ([summary](https://blog.acolyer.org/2015/03/20/out-of-the-tar-pit/)). The argument for keeping state in relations and everything else apart from it. Presented at the SPA conference; it has no DOI.

**Streams and time**

- Tucker, Maier, Sheard et al. 2003. [Exploiting punctuation semantics in continuous data streams](https://doi.org/10.1109/TKDE.2003.1198390). Statements in a stream about what will not come any more.
- Murray, McSherry, Isaacs et al. 2013. [Naiad: a timely dataflow system](https://doi.org/10.1145/2517349.2522738). Tracking progress through a graph, so that results can be known to be complete.
- Akidau, Bradshaw, Chambers et al. 2015. [The dataflow model](https://doi.org/10.14778/2824032.2824076). Event time, watermarks, and the trade between completeness and delay.
- Sax, Wang, Weidlich et al. 2018. [Streams and tables: two sides of the same coin](https://doi.org/10.1145/3242153.3242155). Tables and their changes as one thing.
- Begoli, Akidau, Hueske et al. 2019. [One SQL to rule them all](https://doi.org/10.1145/3299869.3314040). A single query language for tables at rest and in motion.
- Hellerstein, Alvaro 2020. [Keeping CALM: when distributed consistency is easy](https://doi.org/10.1145/3369736). Which questions can be answered without waiting.
- Brandon 2021. [Internal consistency in streaming systems](https://scattered-thoughts.net/writing/internal-consistency-in-streaming-systems/). The definition used above, and the experiment.
- Akidau, Fernández-Moctezuma, Lax et al. 2026. [The dataflow model revisited](https://doi.org/10.14778/3827998.3838710). What its authors would do differently. They would let users declare how fresh a result has to be, and leave the scheduling to the engine.

**Reactions and recovery**

- Benveniste, Caspi, Edwards et al. 2003. [The synchronous languages 12 years later](https://doi.org/10.1109/JPROC.2002.805826). Reacting in steps that nobody can see inside.
- Cooper, Krishnamurthi 2006. [Embedding dynamic dataflow in a call-by-value language](https://doi.org/10.1007/11693024_20). Updating in topological order to avoid glitches.
- Bainomugisha, Carreton, Van Cutsem et al. 2013. [A survey on reactive programming](https://doi.org/10.1145/2501654.2501666). The vocabulary, and a comparison of approaches.
- Saltzer, Reed, Clark 1984. [End-to-end arguments in system design](https://doi.org/10.1145/357401.357402). Why the ends have to compare notes after a failure.
- Chandy, Lamport 1985. [Distributed snapshots](https://doi.org/10.1145/214451.214456). What a checkpoint takes when there is more than one machine.
- Schneider 1990. [Implementing fault-tolerant services using the state machine approach: a tutorial](https://doi.org/10.1145/98163.98167). Determinism as the way to reliability.
- Mohan, Haderle, Lindsay et al. 1992. [ARIES](https://doi.org/10.1145/128765.128770). Writing the log first, and repeating it.
- Carbone, Ewen, Fóra et al. 2017. [State management in Apache Flink](https://doi.org/10.14778/3137765.3137777). Snapshots of a running dataflow.

**Systems**

- Deephaven: [incremental update model](https://deephaven.io/core/docs/conceptual/table-update-model/) and [its graph of tables](https://deephaven.io/core/docs/conceptual/dag/). relq's Rust engine follows the same model, without row order.
- [csp](https://github.com/Point72/csp) and [hgraph](https://github.com/hhenson/hgraph), two engines for graphs of events with Python on top.
- [Apache Flink](https://flink.apache.org/), [Materialize](https://materialize.com/blog/consistency/) and [Apache Calcite](https://calcite.apache.org/).
