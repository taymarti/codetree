# relq documentation

relq is a language in Python for questions about data, and a runtime for programs that react to it. You write what you want as relations over named datasets. Where the data is, which engine does the work, and whether it happens once or all day are decided elsewhere.

| If you want to | Read |
|---|---|
| know why it exists, and what it costs | [Motivation](motivation.md) |
| use it today | [Quick start](quickstart.md) |
| add a dataset, or a source for one | [Extending relq](extending.md) |
| look something up | [Reference](reference.md) |
| know where it is going | [Roadmap](roadmap.md) |
| know what it is based on | [Theory and references](theory.md) |

## Tutorials

Each stands alone, with an example of its own. They get harder.

1. [Relations](tutorial-1-relations.md): filters, groups, joins, missing values, and the latest value before a time. A library.
2. [Live results and final ones](tutorial-2-live-and-final.md): the same query over data that arrives, and when a result can't change any more. Bicycle counters.
3. [One dataset, many sources](tutorial-3-datasets.md): a file, a database and a live feed behind one name. An energy market.
4. [Programs that react](tutorial-4-programs.md): components, timers, services, replay. A greenhouse.
5. [Subscriptions and recovery](tutorial-5-subscriptions-and-recovery.md): asking only for what is needed, and being stopped at a bad moment. Parcels.
6. [Trading](tutorial-6-trading.md): orders as rows, limits, and a position that moves to a new bond. Bonds.

Then [relq and Deephaven](deephaven.md), for those who have a Deephaven server.

## Which pages for whom

- **You ask questions of data:** quick start, tutorials 1 and 3.
- **You build dashboards:** quick start, tutorial 2, Deephaven.
- **You look after a dataset:** Extending relq, tutorial 3.
- **You write programs that act:** tutorials 4, 5 and 6.
- **You decide whether to use it:** Motivation, Roadmap, and the limits in the [Reference](reference.md#limits).

## About the examples

Every example runs as it is. A page defines all data and names it uses at its top or where they first appear, and what it prints was put there by running it. `python tests/test_docs.py` checks this. To try a page yourself, paste its blocks into one Python session in order.

The two exceptions are marked. Sketches of things that don't exist yet are called proposals, and a few snippets need a server of yours. These name what you have to bring in a comment.

All data is made up.
