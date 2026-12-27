"""Is every answer the same as the one of PostgreSQL, and do the answers soon come from the memory?"""
import threading
import time

import psycopg
import pytest
from helpers import fresh, same

import qme

SIMPLE = [
    "SELECT c15 AS city, SUM(amount) AS sales, COUNT(*) FROM sales GROUP BY c15",
    "SELECT date_trunc('month', sale_date)::date AS month, SUM(price) FROM sales WHERE sale_date >= '2026-01-01' GROUP BY 1 ORDER BY 1",
    "SELECT SUM(amount) FROM sales WHERE c15 = 'Cairo' OR c15 IS NULL",
    "SELECT status, COUNT(*) FROM sales WHERE sale_date BETWEEN '2025-02-10' AND '2026-08-20' GROUP BY status",
    "SELECT seller, SUM(amount) AS sales FROM sales GROUP BY seller ORDER BY sales DESC, seller LIMIT 5",
]
HARD = [
    "SELECT t.name, AVG(s.price) FROM sales s JOIN staff t USING (seller) WHERE s.c15 = 'Giza' GROUP BY t.name",
    "SELECT date_trunc('month', sale_date) AS month, COUNT(DISTINCT seller) FROM sales GROUP BY 1",
    """WITH m AS (SELECT seller, EXTRACT(YEAR FROM sale_date) AS year, SUM(amount) AS sales FROM sales GROUP BY 1, 2)
       SELECT *, RANK() OVER (PARTITION BY year ORDER BY sales DESC) FROM m""",
    "SELECT c15, SUM(CASE WHEN status = 'returned' THEN -amount ELSE amount END) FROM sales GROUP BY c15 HAVING COUNT(*) > 10",
]
FOR_POSTGRES = [
    "SELECT * FROM sales ORDER BY sale_id LIMIT 3",
    "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY amount) FROM sales",
]
NOT_ALLOWED = [
    "DELETE FROM sales",
    "DROP TABLE sales",
    "SELECT 1; DROP TABLE sales",
    "WITH x AS (DELETE FROM sales RETURNING *) SELECT * FROM x",
    "SELECT * INTO copy FROM sales",
]


@pytest.fixture(scope="module")
def db(shop):
    # times_faster=0: keep a summary for every question, also for these small ones
    with qme.connect(shop, {"sales": "sale_date"}, memory_file=fresh("qme_answers.duckdb"), dashboard=False, background=False,
                     times_faster=0, least_extra_seconds=5) as db:
        yield db


@pytest.mark.parametrize("sql", SIMPLE + HARD)
def test_soon_from_memory(db, shop, sql):
    with psycopg.connect(shop) as direct:
        right = direct.execute(sql).fetchall()
    for _ in range(3):              # a month that was missing is only kept when somebody asks for it again
        answer = db.ask(sql)
        assert same(answer.rows, right)
        while db.quiet_work():
            pass
    assert answer.came_from == "memory", answer.why
    assert db.last_problem is None


@pytest.mark.parametrize("sql", FOR_POSTGRES)
def test_postgres_answers_the_rest(db, shop, sql):
    with psycopg.connect(shop) as direct:
        right = direct.execute(sql).fetchall()
    answer = db.ask(sql)
    assert same(answer.rows, right)
    assert answer.came_from == "table" and answer.why


@pytest.mark.parametrize("sql", NOT_ALLOWED)
def test_only_questions(db, sql):
    with pytest.raises((ValueError, psycopg.Error)):
        db.ask(sql)
    assert db.ask("SELECT COUNT(*) FROM sales").rows == [(200_000,)]


def test_dictionary_learns(db):
    for _ in range(2):
        db.ask("SELECT c15 AS city, SUM(amount) AS sales FROM sales GROUP BY c15")
    lines = {line["column"]: line for line in db.dictionary.understand("sales")}
    assert lines["c15"]["meaning"] == "city"
    assert lines["SUM(amount)"]["meaning"] == "sales"
    db.dictionary.correct("sales", "c15", "branch")
    assert {line["column"]: line["meaning"] for line in db.dictionary.understand("sales")}["c15"] == "branch"


def test_cleaner(shop):
    with qme.connect(shop, {"sales": "sale_date"}, memory_file=fresh("qme_cleaner.duckdb"), dashboard=False, background=False,
                     memory_mb=0.02, guess=False) as db:
        for column in ("c15", "status", "seller"):
            db.ask(f"SELECT {column}, SUM(amount) FROM sales GROUP BY {column}")
        before = len(db.memory.summaries())
        gone = db.cleaner.clean()
        assert gone and len(db.memory.summaries()) == before - len(gone)


def test_small_memory(shop):
    """There is not enough room for everything. QME keeps the best and does not make the same summary again and again."""
    with qme.connect(shop, {"sales": "sale_date"}, memory_file=fresh("qme_small.duckdb"), dashboard=False, background=False,
                     times_faster=0, memory_mb=0.3, guess=False) as db:
        for _ in range(6):
            for sql in HARD:
                db.ask(sql)
            while db.quiet_work():
                pass
        removed = [name for name, in db.memory.rows("SELECT name FROM removed")]
        assert len(removed) == len(set(removed))
        assert sum(line["mb"] for line in db.cleaner.report()) <= 0.3


def test_memory_grows_with_the_tables(shop):
    with qme.connect(shop, {"sales": "sale_date"}, memory_file=fresh("qme_size.duckdb"), dashboard=False) as db:
        assert db.settings.memory_mb == 200             # the tables are small
        db.settings.memory_mb = None
        assert db.source.size_mb(db.tables.values()) > 10


def test_closed(shop):
    """Questions that are running get their answer, new ones a clear message."""
    db = qme.connect(shop, {"sales": "sale_date"}, memory_file=fresh("qme_closed.duckdb"), dashboard=False)
    answers = []
    slow = "SELECT COUNT(*), SUM(a.amount) FROM sales a JOIN generate_series(1, 12) g ON true WHERE a.status = 'done'"
    thread = threading.Thread(target=lambda: answers.append(db.ask(slow)))
    thread.start()
    while not db.asking:
        time.sleep(0.01)
    db.close()
    thread.join()
    assert answers[0].rows[0][0] == 1_200_000
    with pytest.raises(RuntimeError, match="closed"):
        db.ask("SELECT COUNT(*) FROM sales")
