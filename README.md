# QME: Query Memory Engine for PostgreSQL

QME stands in front of PostgreSQL and remembers small summaries of the questions people ask. The next question that needs the same numbers is answered from the memory, in milliseconds, without reading the big table again.

Your data stays in PostgreSQL. QME only keeps summaries, in a small DuckDB file.

[Install](#install) · [Use it](#use-it) · [How it works](#how-it-works) · [Results](#results) · [Limits](#limits)

[![Watch the two-minute video](docs/video.png)](docs/qme.mp4)

*Click the picture to watch the two-minute video.*

## The idea

An analyst asks for the sales of every city in 2026:

```sql
SELECT c15 AS city, SUM(amount) AS sales FROM sales WHERE sale_date >= '2026-01-01' GROUP BY c15
```

PostgreSQL reads millions of rows and answers. A normal cache would keep this one answer, and it would help only somebody who asks exactly the same thing again.

QME keeps something more useful: the sales **by city and by day**. For 15 cities and two years that is about 11,000 rows, however many sales there are. Now all of these come from the memory:

- the sales of every city in 2025, or in the last week
- the sales per month, for Cairo only
- the five best cities of this spring
- the moving average of every city, or its share of all sales

<img src="docs/how_it_works.gif" alt="The first question is answered by PostgreSQL, a summary is saved, and the next question is answered from the memory" width="560">

When you let QME [follow the changes](#when-the-data-changes), new, changed and deleted rows are added to the summaries as they happen.

## The dashboard

QME opens a page at `http://localhost:7777` when you connect, and closes it when your session ends. Only your own computer can open it. These pictures show the demo with 20 million sales.

**Live**: every question, where its answer came from, and how long PostgreSQL alone would have needed.

![Live](docs/dashboard_live.png)

**Memory**: what is stored, how big it is, how much time it saves, and what leaves first when the memory is full.

![Memory](docs/dashboard_memory.png)

**Questions**: what QME did with one question, step by step.

![Questions](docs/dashboard_question.png)

**Dictionary**: what the strange column names mean, learned from the queries. You can correct every line.

![Dictionary](docs/dashboard_dictionary.png)

## Install

You need Python 3.11 or newer and a PostgreSQL that you can reach.

```bash
pip install git+https://github.com/kouwis/Query-Memory-Engine-QME-.git
```

Without git: `pip install https://github.com/kouwis/Query-Memory-Engine-QME-/archive/refs/heads/main.zip`

It was tested on Windows, on Linux, and on Macs with an Intel and with an Apple chip.

## Use it

```python
import qme

db = qme.connect(
    "host=localhost dbname=shop user=postgres password=secret",
    tables={"sales": "sale_date"},      # your big tables, each with its date column
)

answer = db.ask("SELECT c15 AS city, SUM(amount) AS sales FROM sales GROUP BY c15")

print(answer.rows)          # [('Cairo', Decimal('...')), ...]
print(answer.columns)       # ['city', 'sales']
print(answer.came_from)     # 'memory', 'table' or 'both'
print(answer.seconds)       # 0.03
print(answer.why)           # when it did not come from the memory: the reason, in words

db.show()           # opens the dashboard in your browser. A script waits here until you press Enter
db.close()          # questions that are still running get their answer first, then the dashboard closes too
```

The dashboard lives inside your program and closes with it. That is why a script waits at `db.show()`. Change your question and run the script again in the same terminal: the old run ends by itself, and the page that is already open shows the new one. In a notebook `show()` does not wait, and `db.show(wait=False)` never waits.

`with qme.connect(...) as db:` works too, and closes everything at the end.

Name only the **big** tables in `tables`. Small tables that you join with them need nothing.

The date column can be a `date`, a `timestamp` or a `timestamptz`. The memory keeps days, so with a time in the column:

| Your question says | Answered from |
|---|---|
| `created_at >= '2026-02-01' AND created_at < '2026-03-01'` | the memory |
| `created_at::date`, `date_trunc('month', created_at)`, `EXTRACT(DOW FROM created_at)`, `to_char(created_at, 'YYYY-MM')` | the memory |
| `created_at >= CURRENT_DATE - 30` | the memory |
| `created_at <= '2026-02-28'` | PostgreSQL. It means midnight, so it leaves out the sales of the 28th. `answer.why` tells you what to write |
| `EXTRACT(HOUR FROM created_at)`, `created_at >= now() - interval '7 days'`, `MAX(created_at)` | PostgreSQL. They need the time |

A day begins at midnight in the time zone of your PostgreSQL connection.

### See it work in two minutes

The demo makes its own database with 5 million made-up sales, opens the dashboard, and lets an engineer, an analyst and three agents ask questions:

```bash
git clone https://github.com/kouwis/Query-Memory-Engine-QME-.git
cd Query-Memory-Engine-QME-
pip install .
python examples/demo.py "host=localhost user=postgres password=secret dbname=postgres"
```

On a Mac with [Postgres.app](https://postgresapp.com) there is no password: `"host=localhost dbname=postgres"`. The first time, Postgres.app asks if Python may connect. Click OK.

### Check the answers yourself

After the demo, type any question you like. It is asked to QME and to PostgreSQL, and the two answers are compared:

```bash
python examples/check.py "host=localhost user=postgres password=secret dbname=qme_demo"
```

### When the data changes

Say so, and every answer includes every change that was committed before you asked:

```python
db = qme.connect(dsn, tables={"sales": "sale_date"}, follow_changes=True)
```

**You do not have to restart PostgreSQL or change its settings.** QME looks at your server and picks one of two ways:

| | When | What it does | What it costs |
|---|---|---|---|
| `"log"` | PostgreSQL 19, or an older one that already has `wal_level = logical` | reads the changes from PostgreSQL's own log | nothing for the people who write, but PostgreSQL keeps its log until QME has read it |
| `"triggers"` | every other PostgreSQL from version 13 | small triggers write every change of your tables into the schema `qme_changes`. QME reads it there and deletes it | a new row takes 0.03 ms longer, a changed one 0.05 ms. A load of 10,000 to 100,000 rows at once takes twice as long, one of a million 5% longer |

`follow_changes="log"` or `"triggers"` picks one yourself.

- The user needs to own the tables, and for the triggers the right to make a schema: `GRANT CREATE ON DATABASE shop TO mahmoud`.
- A small table that a question joins gets triggers too. They only write down that it changed.
- Putting the triggers on a table waits until nobody writes into it, for a third of a second at most, and tries again.
- Let one program follow a database at a time. A second one with its own memory file starts its list again and again, so the answers stay right, but both lose what they remember.

When you stop using QME, call `db.stop_following()` once. It removes the triggers, the schema and the list. If you forget it, the list of the triggers stops at 256 MB and gets only a short line for every write after that. The log of PostgreSQL has no such limit: it grows until the disk is full.

**Without `follow_changes`** QME does not see changes. It prints a warning when it starts, and it throws the memory away after 24 hours (`max_minutes_without_log`), so an answer can be up to a day old.

### For AI agents

Several agents can share one engine, one memory and one dictionary over MCP:

```bash
pip install "qme-engine[agents] @ git+https://github.com/kouwis/Query-Memory-Engine-QME-.git"
```

```python
from qme import agents

agents.serve(db)        # then connect your agent to http://127.0.0.1:8765/mcp
```

An agent gets three tools: `ask`, `tables`, and `columns`, which tells it what `c15` means.

### Settings

Pass any of them to `connect()`. The full list, with a line about each, is in [`qme/settings.py`](qme/settings.py).

| Setting | Default | What it does |
|---|---|---|
| `memory_mb` | `None` | how big the memory may become. `None`: 30% of the size of your big tables, and at least 200 MB |
| `memory_file` | `qme_memory.duckdb` | where it is stored. It is still there after a restart |
| `extra_time` | 0.20 | a question may take 20% longer, so that more is remembered |
| `least_extra_seconds` | 0.2 | a quick question may always take this much longer |
| `clean_at`, `clean_to` | 0.90, 0.70 | cleaning starts when the memory is 90% full and stops at 70% |
| `max_age_days` | 7 | a summary that nobody used for 7 days leaves |
| `times_faster` | 3 | a summary for a hard question is kept only if it is 3 times faster |
| `port` | 7777 | the port of the dashboard. If it is taken, the next free one is used |
| `dashboard` | `True` | `False`: no dashboard |

The dictionary can also ask an AI what a column means, when the queries do not say it: `qme.connect(..., ai=qme.AI())`. It needs an `ANTHROPIC_API_KEY`, it is off by default, and it sees column names and questions but no values from your tables.

## How it works

1. **Read the question.** QME reads the SQL and finds out which columns it groups by, filters on and adds up.
2. **Look in the memory.** If a summary has all of it, DuckDB answers. If only some months are missing, only those are read from PostgreSQL.
3. **Otherwise PostgreSQL answers,** and QME decides what is worth keeping.

What makes it work in practice:

**Time budget.** QME may not slow anybody down just because it wants to remember more. Say a question takes 0.18 s, and its limit is 0.38 s. Adding the day to the summary takes 0.31 s, so it is added. Adding the product takes 0.82 s, so it is left out. The times come from a quick try on a 1% sample.

**Column picker.** It counts which columns people ask for. If the city is asked for often, it is added when somebody asks about products, and the next question about cities is ready. After three wrong guesses in a row it stops guessing.

**Shared reads.** Three agents ask three different questions about the same table at the same moment: QME reads the table once for all of them. If one of them asks for something heavy, it is separated, so that nobody waits for somebody else.

**Hard questions.** For questions with joins, averages, `COUNT(DISTINCT ...)`, `CASE`, subqueries or window functions, QME replaces only the big table by its summary, and PostgreSQL does the rest. The summaries for them are made in the background, in quiet moments.

**Cleaning.** Every summary has a score: how often it is used × the seconds it saves ÷ its size. When the memory is 90% full, the lowest scores leave until it is at 70%. A new summary counts as used once, so it gets a chance, and a summary that would not fit is not made at all.

**Dictionary.** Somebody writes `c15 AS city`, and QME remembers that `c15` is the city. Nobody has to describe the columns by hand.

**In doubt, PostgreSQL answers.** When QME is not sure, or something goes wrong in the memory, the question goes to PostgreSQL as it is. QME only accepts `SELECT`, in a read-only transaction.

## Results

40 questions that people in companies really ask (which good customers stopped buying, sales against target, did the margin change because of the price or the quantity ...), on a made-up company with SAP-like tables: invoices, invoice lines, stock movements, customers and products. PostgreSQL 16, 2 CPU cores, 8 GB of RAM. Every answer was compared with the one of PostgreSQL.

| Invoice lines | PostgreSQL alone | With QME | | Answered from memory | Wrong answers |
|---:|---:|---:|---:|---:|---:|
| 1 million | 6.5 s | 4.3 s | 1.5× | 14 of 40 | 0 |
| 20 million | 146 s | 32 s | 4.6× | 32 of 40 | 0 |
| 100 million | 987 s | 80 s | 12× | 34 of 40 | 0 |

The times are for all 40 questions together. The first time a question is asked it takes a little longer than usual, and the summaries are made once in the background: 4 minutes for 20 million lines, 24 minutes for 100 million. After that they are only kept up to date. The memory took 15% of the space of the tables at 20 million lines.

This table and the 17,000 answers below were measured with the versions just before this one.

The slowest question, sales, invoices and customers per month, went from 96.7 s to 1.5 s on 100 million lines. The same question about another year, which nobody had asked before, went from 78.2 s to 1.5 s.

**On Windows and on a Mac.** The same 40 questions with version 0.1 as it is here, installed with `pip` on the computers of GitHub Actions, with the dashboard open and `follow_changes=True`:

| Computer | Invoice lines | PostgreSQL alone | With QME | | Answered from memory | Wrong answers |
|---|---:|---:|---:|---:|---:|---:|
| Windows Server 2025, PostgreSQL 17 | 1 million | 11.4 s | 7.0 s | 1.6× | 24 of 40 | 0 |
| Windows Server 2025, PostgreSQL 17 | 5 million | 47.9 s | 15.3 s | 3.1× | 30 of 40 | 0 |
| Windows Server 2025, PostgreSQL 17 | 100 million | 1,829 s | 172 s | 10.6× | 33 of 40 | 0 |
| Mac with an Apple chip, PostgreSQL 17 | 1 million | 15.1 s | 5.1 s | 3.0× | 23 of 40 | 0 |
| Mac with an Apple chip, PostgreSQL 19 | 1 million | 16.0 s | 7.5 s | 2.1× | 23 of 40 | 0 |
| Mac with an Intel chip, PostgreSQL 17 | 1 million | 43.7 s | 15.1 s | 2.9× | 29 of 40 | 0 |

The 100 million lines on Windows with other dates in the questions: 2,139 s and 115 s. After a day of new, changed and deleted rows: 1,929 s and 100 s. The first time, with an empty memory, the questions took 6% longer than without QME. Making the summaries took an hour in the background, and they fill 3.6 GB.

In a second test the data of a smaller company never stood still: new, cancelled, moved and deleted invoices, emptied tables, restarts. More than 17,000 answers were compared with PostgreSQL, and none was wrong. The test is in [`tests/changing_company.py`](tests/changing_company.py).

Measure it yourself:

```bash
export QME_ADMIN_DSN="host=localhost user=postgres password=secret dbname=postgres"
python benchmarks/company_data.py 1_000_000
python benchmarks/run.py
```

## Limits

This is version 0.1. Try it on a copy of your data first.

- PostgreSQL only. It was tested with versions 16, 17 and 19.
- A big table needs a column of type `date`, `timestamp` or `timestamptz`. A date that is written as text or as a number is not supported, and neither are partitioned tables.
- Questions that show single rows, medians and percentiles always go to PostgreSQL.
- Sums of `real`, `double precision`, and `numeric` columns without a size go to PostgreSQL too.
- On small tables you will not notice a difference: PostgreSQL is already fast there.
- The dashboard has no password. It only listens on your own computer, so do not put it on a network.

## The code

Start with [`qme/engine.py`](qme/engine.py) and its method `ask()`.

| File | What it does |
|---|---|
| `engine.py` | takes a question, looks in the memory, goes to PostgreSQL for what is missing |
| `simple_questions.py` | understands a question about one table |
| `moments.py` | a date column with a time in it: what is the same for the whole day? |
| `hard_questions/` | rewrites questions with joins, averages and subqueries |
| `memory.py` | the summaries in DuckDB, and the notebook of the months each one has |
| `changes.py` | adds new, changed and deleted rows to the summaries |
| `list_from_log.py`, `list_from_triggers.py` | the two ways to hear about changes |
| `time_budget.py`, `column_picker.py` | decide which extra columns are worth it |
| `shared_reads.py` | one read for several questions |
| `cleaner.py` | decides what leaves the memory |
| `dictionary.py` | learns what the columns mean |
| `postgres.py` | everything that talks to PostgreSQL |
| `dashboard/` | the page at `localhost:7777` |

Tests: `pip install -e ".[dev]"`, set `QME_ADMIN_DSN` as above, then `pytest`. Two longer tests change the data without a pause while questions are asked: `python tests/changing_company.py` and `python tests/stress.py`.

## Made with

[Python](https://www.python.org), [PostgreSQL](https://www.postgresql.org), [DuckDB](https://duckdb.org) for the memory, [sqlglot](https://github.com/tobymao/sqlglot) to read SQL, [psycopg](https://www.psycopg.org) to talk to PostgreSQL, and [MCP](https://modelcontextprotocol.io) for the agents. The dashboard is plain HTML, CSS and JavaScript with the [IBM Plex](https://github.com/IBM/plex) font, and Python's own web server.

## Ideas that helped

- Gupta, Mumick, Subrahmanian. *Maintaining Views Incrementally*. SIGMOD 1993
- Dar, Franklin, Jónsson, Srivastava, Tan. *Semantic Data Caching and Replacement*. VLDB 1996
- Kotidis, Roussopoulos. *DynaMat: A Dynamic View Management System for Data Warehouses*. SIGMOD 1999
- van Renen et al. *Why TPC Is Not Enough: An Analysis of the Amazon Redshift Fleet*. PVLDB 2024
- Liu et al. *Supporting Our AI Overlords: Redesigning Data Systems to be Agent-First*. CIDR 2026
- Bindschaedler. *Semantic Caching for OLAP via LLM-Based Query Canonicalization*. arXiv 2602.19811, 2026

Some of the 40 questions follow the projects [moreno287/sap-erp-analytics](https://github.com/moreno287/sap-erp-analytics) and [beingbrute/Sales-Margin-Plant-Cost-Analytics](https://github.com/beingbrute/Sales-Margin-Plant-Cost-Analytics) and the SAP Community.

## Credits

Idea and design: **Mahmoud Kouwis** ([@kouwis](https://github.com/kouwis)).
The web page of the dashboard was made with Claude.
