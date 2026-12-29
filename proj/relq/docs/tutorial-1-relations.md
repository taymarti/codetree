# Tutorial 1: relations

This tutorial covers the query language: what a relation is, how to combine them, how missing values behave, and how to find out what a query does. It takes about half an hour. The example is a small lending library.

## The data on this page

```python
import relq as rq
from relq import F64, I64, STR, col, count, if_else

BOOKS = [                                          # list of dicts, one per book
    {"book": 1, "title": "Dune",     "genre": "fiction", "pages": 612},
    {"book": 2, "title": "Emma",     "genre": "fiction", "pages": 474},
    {"book": 3, "title": "Cosmos",   "genre": "science", "pages": 365},
    {"book": 4, "title": "Untitled", "genre": None,      "pages": None},      # None: nobody has filled it in
]
LOANS = [                                          # list of dicts, one per loan; days are counted from the first
    {"loan": 1, "book": 1, "member": "Ada", "day": 0,  "back": 12},
    {"loan": 2, "book": 2, "member": "Ben", "day": 3,  "back": 40},
    {"loan": 3, "book": 1, "member": "Ben", "day": 14, "back": None},         # not back yet
    {"loan": 4, "book": 3, "member": "Ada", "day": 20, "back": 25},
    {"loan": 5, "book": 9, "member": "Cy",  "day": 21, "back": None},         # a book that isn't in the list
]
FEES = [                                           # list of dicts: the fee per day, from a day on
    {"genre": "fiction", "from_day": 0,  "fee": 0.10},
    {"genre": "fiction", "from_day": 10, "fee": 0.25},
    {"genre": "science", "from_day": 0,  "fee": 0.50},
]

books = rq.dataset("books", {"book": I64, "title": STR, "genre": STR, "pages": I64}, key="book")
loans = rq.dataset("loans", {"loan": I64, "book": I64, "member": STR, "day": I64, "back": I64}, key="loan")
fees = rq.dataset("fees", {"genre": STR, "from_day": I64, "fee": F64})

library = rq.Catalog().bind(books, BOOKS).bind(loans, LOANS).bind(fees, FEES)


def show(query):
    """Run a relation on the data above and print it, sorted, because rows have no order."""
    table = library.run(query)                     # pyarrow.Table
    print(table.sort_by([(c, "ascending") for c in table.column_names]).to_pandas().astype(object).to_string(index=False, na_rep="-"))
```

`rq.Catalog` says which rows fill which dataset. [Extending relq](extending.md) is about that; here it only saves repeating the data.

## Rows and columns

`filter` keeps rows, `select` chooses and computes columns, `with_columns` adds some. In all of them, `col.name` stands for a column:

```python
long = books.filter(col.pages > 400)
show(long.select("title", "pages", hours=col.pages / 40))
```

```text
title pages  hours
 Dune   612   15.3
 Emma   474  11.85
```

Names in quotes keep a column as it is. Names with `=` compute one. Nothing is changed in place: `long` is a new relation, and `books` is what it was.

Conditions are combined with `&`, `|` and `~`, with brackets around each part, as in pandas and Polars. Writing `and` is an error that says so:

```python
show(books.filter((col.genre == "fiction") & ~(col.title == "Emma")).select("title"))
try:
    books.filter(col.pages > 400 and col.pages < 500)
except TypeError as error:
    print(error)
```

```text
title
 Dune
use &, | and ~ on expressions, not and/or/not
```

What an expression can contain:

| | |
|---|---|
| Arithmetic | `+ - * /`. Division always gives `F64` |
| Comparison | `== != < <= > >=`. Text can only be compared for equality |
| Logic | `& \| ~` |
| Choice | `if_else(condition, a, b)` |
| Membership | `col.genre.is_in(["fiction", "science"])` |
| Missing values | `.is_null()`, `.fill_null(value)` |
| Intervals | `col.day.bucket(7)`: the start of the week of 7 days a value falls in |
| Numbers | `.to_f64()` |

## Missing values

`None` in the data is a null: a value that nobody knows. Comparing with it gives null too, and a filter keeps a row only if the condition is true. So the untitled book is neither long nor not long:

```python
show(books.filter(col.pages > 400).select("title"))
print("--")
show(books.filter(~(col.pages > 400)).select("title"))
```

```text
title
 Dune
 Emma
--
 title
Cosmos
```

Say what you want for such rows:

```python
show(books.select("title", long=(col.pages > 400).fill_null(False), known=~col.pages.is_null()))
```

```text
   title  long known
  Cosmos False  True
    Dune  True  True
    Emma  True  True
Untitled False False
```

These rules are the same on every engine, also where the engine itself has others. A float that isn't a number counts as null.

## Groups

`group_by(...).agg(...)` gives one row per group. The aggregates are `sum`, `min`, `max`, `mean` and `count` of a column, and `count()` for the number of rows:

```python
show(books.group_by("genre").agg(books=count(), with_pages=col.pages.count(), pages=col.pages.sum(), average=col.pages.mean()))
```

```text
  genre books with_pages pages average
fiction     2          2  1086   543.0
science     1          1   365   365.0
   <NA>     1          0  <NA>    <NA>
```

Aggregates skip nulls, and give null if nothing is left. Books without a genre form a group of their own. `agg` without `group_by` treats the whole relation as one group, and `distinct()` leaves out repeated rows:

```python
show(loans.agg(loans=count(), open=if_else(col.back.is_null(), 1, 0).sum()))
print("--")
show(loans.select("member").distinct())
```

```text
loans open
    5    2
--
member
   Ada
   Ben
    Cy
```

A group key can be computed first. This counts loans per week:

```python
show(loans.select(week=col.day.bucket(7)).group_by("week").agg(loans=count()))
```

```text
week loans
   0     2
  14     2
  21     1
```

## Joins

`join` puts together rows whose keys are equal. The result has the columns of the left side, then those of the right without its keys:

```python
taken = loans.join(books, on="book")
show(taken.select("member", "title", "day"))
```

```text
member  title day
   Ada Cosmos  20
   Ada   Dune   0
   Ben   Dune  14
   Ben   Emma   3
```

Loan 5 is missing, because its book isn't in the list. `how="left"` keeps such rows, with nulls for what wasn't found. That is also how to find what has no match:

```python
show(loans.join(books, on="book", how="left").filter(col.title.is_null()).select("loan", "book"))
```

```text
loan book
   5    9
```

If the keys have different names, give a pair, as in `on=("book", "id")`; for several keys, a list. If both sides have another column of the same name, relq asks you to rename one instead of guessing.

The way to say "has at least one" is a join with the distinct keys:

```python
borrowed_twice = loans.group_by("book").agg(n=count()).filter(col.n >= 2)
show(books.join(borrowed_twice, on="book").select("title", "n"))
```

```text
title n
 Dune 2
```

`union` puts relations with the same columns under each other, and keeps repeated rows.

## The latest value before a time

Fees change. The fee of a loan is the one that was in force when it began: the latest row for the genre whose day isn't after the day of the loan. That is an as-of join.

```python
priced = taken.asof_join(fees, on=("day", "from_day"), by="genre", take=["fee"])
show(priced.select("loan", "title", "day", "fee"))
```

```text
loan  title day   fee
   1   Dune   0   0.1
   2   Emma   3   0.1
   3   Dune  14  0.25
   4 Cosmos  20   0.5
```

- `on` has the time on each side. The left one may be computed, as in `on=(col.day + 7, "from_day")`.
- `by` has to be equal.
- `take` picks columns from the right side, and `{"new": "old"}` renames them.
- `max_age=30` ignores matches older than 30 days.
- The left side always keeps all its rows, with nulls where nothing matches.

Two rows on the right with the same key and time make the answer ambiguous. The reference engine refuses them:

```python
twice = FEES + [{"genre": "fiction", "from_day": 0, "fee": 9.99}]            # list of dicts, with a second fee for day 0
try:
    rq.run(priced, books=BOOKS, loans=LOANS, fees=twice)
except Exception as error:
    print(type(error).__name__, "-", error)
```

```text
ValueError - as-of join: right side is not unique per (by, on)
```

If a source has such rows, say which counts by grouping first, for instance `fees.group_by("genre", "from_day").agg(fee=col.fee.max())`.

## Building from parts

A relation is a value, so ordinary Python does the rest. A function that takes relations and returns one is a building block. This one gives the row with the highest value of a column in each group, for any relation:

```python
def highest(rel, by, value):
    """The rows of `rel` with the largest `value` in each group of `by`.

    rel: relation. by, value: str, names of its columns."""
    top = rel.group_by(by).agg(**{value: col(value).max()})
    return rel.join(top, on=[by, value])


show(highest(books, "genre", "pages").select("genre", "title", "pages"))
print("--")
show(highest(loans, "member", "day").select("member", "loan"))
```

```text
  genre  title pages
fiction   Dune   612
science Cosmos   365
--
member loan
   Ada    4
   Ben    3
    Cy    5
```

`col("name")` is the same as `col.name`, for names that are in a variable. The book without a genre has no partner in the join and is left out, since nulls match nothing.

Larger questions are put together from named parts, which can each be looked at on their own:

```python
TODAY = 30                                                                   # int: the day we are asking on

length = priced.select("member", "fee", days=col.back.fill_null(TODAY) - col.day)
bills = length.group_by("member").agg(loans=count(), due=(col.days * col.fee).sum())
show(bills)
```

```text
member loans  due
   Ada     2  3.7
   Ben     2  7.7
```

## Seeing what a query does

`print(query)` shows its columns. `explain()` shows its steps, and `explain("pandas")` equivalent pandas code, which helps if you know pandas better than relq:

```python
print(long.explain())
print("--")
print(long.select("title").explain("pandas"))
```

```text
#0  Source books key=['book']
#1  Filter #0: (pages > 400)
--
import numpy as np
import pandas as pd

t0 = pd.DataFrame(books, columns=["book", "title", "genre", "pages"]).astype({"book": "Int64", "title": "string", "genre": "string", "pages": "Int64"})

t1 = t0[(t0["pages"] > 400)]  # a null condition counts as false

t2 = t1[["title"]]

result = t2

```

relq asks each source only for the columns, rows and keys that can matter. A list of rows can't make use of that, but a database can. Here the loans are read first, and then only the books that occur in them:

```python
import sqlite3

db = sqlite3.connect(":memory:")                                             # stands for a real database
db.execute("create table books(book integer, title text, genre text, pages integer)")
db.executemany("insert into books values (:book, :title, :genre, :pages)", BOOKS)
shelf = rq.Sql(db, "books")                                                  # a source: this table

titles = loans.filter(col.member == "Ada").join(books, on="book").select("title")
print(rq.run(titles, loans=LOANS, books=shelf).to_pylist())
print(shelf.last)                                                            # str: the last question the database got
```

```text
[{'title': 'Dune'}, {'title': 'Cosmos'}]
SELECT t."book", t."title" FROM books t WHERE t."book" IN (?, ?)
```

`log=print` as an argument of `run` shows this for every source.

## Testing a query

A dozen rows and an exact answer make a good test. Results are Arrow tables, and rows have no order, so compare sorted lists:

```python
def test_open_loans_are_charged_until_today():
    got = rq.run(bills, books=BOOKS[:1], loans=[LOANS[2]], fees=FEES).to_pylist()
    assert got == [{"member": "Ben", "loans": 1, "due": (TODAY - 14) * 0.25}]


test_open_loans_are_charged_until_today()
print("passed")
```

```text
passed
```

For more speed on more rows, name another engine: `rq.run(bills, "polars", ...)`. The answer is the same.

## What the language can't do yet

There is no sorting, no ranking, no running or rolling window, no integer division and no function of your own inside a query. Often there is a way around it. The latest or largest row per group is a group and a join, as above. A window over fixed intervals is a `bucket`. For the rest, take the result out of relq as the last step: `library.run(bills).to_pandas()`. The [roadmap](roadmap.md) says what is planned.

Next: [Tutorial 2: live results and final ones](tutorial-2-live-and-final.md).
