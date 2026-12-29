"""The markout query as a table app: python examples/markouts_app.py python live   (or: deephaven)"""
import asyncio
import sys

from markouts import DATA, by_client

import relq as rq


def show(update, rt):
    for sign, rows in (("-", update.removed), ("+", update.added)):
        for r in rows:
            print(f"  {sign} {r}")


app = rq.App(by_client=by_client).listen("by_client", show)


async def feed(rt, name, delay):
    """Stand-in for a client library that delivers rows on the event loop."""
    for row in DATA[name]:
        rt.stage(**{name: [row]})
        rt.cycle()
        await asyncio.sleep(delay)


async def main():
    rt = app.start(*(sys.argv[1:] or ["python"]))
    await asyncio.gather(feed(rt, "quotes", 0.01), feed(rt, "rfqs", 0.015))
    print(rt.read("by_client").to_pandas())
    rt.close()


if __name__ == "__main__":
    asyncio.run(main())
