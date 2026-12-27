"""The date column has a time in it: 2026-02-10 14:30. The answers must be the same as PostgreSQL's, with the same types."""
import random
from decimal import Decimal

import psycopg
import pytest
from helpers import dsn, fresh, make_database

import qme

ZONE = "Africa/Cairo"               # its summer time begins at midnight, so one day a year begins at 1 o'clock
TYPES = ["timestamp", "timestamptz", "timestamp(0)"]

# "memory": the memory has to answer it the second time. "table": it needs the time, so PostgreSQL has to
QUESTIONS = [
    ("memory", "SELECT city, SUM(amount), COUNT(*) FROM orders GROUP BY city"),
    ("memory", "SELECT city, SUM(amount) FROM orders WHERE made_at >= '2026-02-01' AND made_at < '2026-05-01' GROUP BY city"),
    ("memory", "SELECT city, SUM(amount) FROM orders WHERE made_at >= '2026-02-10' AND '2026-05-17' > made_at GROUP BY city"),
    ("memory", "SELECT SUM(amount) FROM orders WHERE made_at >= TIMESTAMP '2026-04-24 00:00:00' AND made_at < '2026-04-25'::date"),
    ("memory", "SELECT made_at::date, SUM(amount) FROM orders GROUP BY made_at::date"),
    ("memory", "SELECT made_at::date AS day, city, COUNT(*) FROM orders GROUP BY 1, 2 ORDER BY 1"),
    ("memory", "SELECT DATE(made_at), COUNT(*) FROM orders WHERE DATE(made_at) BETWEEN '2026-04-20' AND '2026-04-30' GROUP BY DATE(made_at)"),
    ("memory", "SELECT COUNT(*) FROM orders WHERE made_at::date = '2026-10-29'"),
    ("memory", "SELECT COUNT(*) FROM orders WHERE made_at IS NULL"),
    ("memory", "SELECT city, AVG(amount) FROM orders WHERE made_at IS NULL OR made_at >= '2026-06-01' GROUP BY city"),
    ("memory", "SELECT date_trunc('month', made_at) AS m, SUM(amount) FROM orders GROUP BY 1 ORDER BY 1"),
    ("memory", "SELECT date_trunc('month', made_at)::date, SUM(amount) FROM orders GROUP BY 1"),
    ("memory", "SELECT date_trunc('day', made_at), SUM(amount) FROM orders WHERE made_at >= '2026-10-01' GROUP BY 1"),
    ("memory", "SELECT date_trunc('week', made_at) AS w, city, SUM(amount) FROM orders GROUP BY 1, 2"),
    ("memory", "SELECT EXTRACT(YEAR FROM made_at), EXTRACT(MONTH FROM made_at), SUM(amount) FROM orders GROUP BY 1, 2"),
    ("memory", "SELECT EXTRACT(DOW FROM made_at) AS weekday, AVG(amount) FROM orders GROUP BY 1"),
    ("memory", "SELECT to_char(made_at, 'YYYY-MM') AS m, SUM(amount) FROM orders GROUP BY to_char(made_at, 'YYYY-MM')"),
    ("memory", "SELECT to_char(made_at, 'DD Mon YYYY') AS m, AVG(amount) FROM orders GROUP BY 1"),
    ("memory", "SELECT city, MAX(made_at::date), MIN(DATE(made_at)) FROM orders GROUP BY city"),
    ("memory", "SELECT city, COUNT(made_at), COUNT(DISTINCT made_at::date) FROM orders GROUP BY city"),
    ("memory", "SELECT city, SUM(CASE WHEN made_at >= '2026-06-01' THEN amount ELSE 0 END) FROM orders GROUP BY city"),
    ("memory", "SELECT city, AVG(amount) FROM orders WHERE made_at >= DATE '2026-12-01' - INTERVAL '30 days' GROUP BY city"),
    ("memory", "SELECT city, AVG(amount) FROM orders WHERE made_at < CURRENT_DATE - 2000 OR made_at >= '2026-03-01' GROUP BY city"),
    ("memory", "SELECT city, SUM(amount) FROM orders WHERE made_at <= '2026-05-31 23:59:59.999999' GROUP BY city"),
    ("memory", "WITH m AS (SELECT date_trunc('month', made_at) AS m, SUM(amount) AS s FROM orders GROUP BY 1) "
               "SELECT m, s, LAG(s) OVER (ORDER BY m) FROM m"),
    ("memory", "SELECT c.country, date_trunc('month', o.made_at), SUM(o.amount) FROM orders o JOIN cities c ON c.name = o.city GROUP BY 1, 2"),
    ("table", "SELECT city, SUM(amount) FROM orders WHERE made_at <= '2026-05-31' GROUP BY city"),
    ("table", "SELECT city, SUM(amount) FROM orders WHERE made_at BETWEEN '2026-05-01' AND '2026-05-31' GROUP BY city"),
    ("table", "SELECT city, SUM(amount) FROM orders WHERE made_at > '2026-05-31' GROUP BY city"),
    ("table", "SELECT COUNT(*) FROM orders WHERE made_at = '2026-05-31'"),
    ("table", "SELECT COUNT(*) FROM orders WHERE made_at >= '2026-05-31 12:00'"),
    ("table", "SELECT COUNT(*) FROM orders WHERE made_at >= '2026-05-31T00:00:00Z'"),
    ("table", "SELECT city, AVG(amount) FROM orders WHERE made_at >= DATE '2026-12-01' - INTERVAL '36 hours' GROUP BY city"),
    ("table", "SELECT EXTRACT(HOUR FROM made_at), COUNT(*) FROM orders GROUP BY 1"),
    ("table", "SELECT date_trunc('hour', made_at), COUNT(*) FROM orders WHERE made_at >= '2026-10-29' GROUP BY 1"),
    ("table", "SELECT to_char(made_at, 'YYYY-MM-DD HH24'), COUNT(*) FROM orders GROUP BY 1"),
    ("table", "SELECT city, MAX(made_at) FROM orders GROUP BY city"),
    ("table", "SELECT made_at, SUM(amount) FROM orders GROUP BY made_at"),
    ("table", "SELECT (made_at AT TIME ZONE 'UTC')::date, COUNT(*) FROM orders GROUP BY 1"),
    ("table", "SELECT date_trunc('month', made_at + INTERVAL '2 hours'), COUNT(*) FROM orders GROUP BY 1"),
]
# moments on the edges: midnight, the last moment of a day, the nights when the clock changes, and rows without a date
EDGES = ["2026-01-01 00:00:00", "2026-01-31 23:59:59.999999", "2026-02-01 00:00:00", "2026-02-28 23:59:59.5", "2026-04-23 23:59:59",
         "2026-04-24 01:00:00", "2026-05-31 00:00:00", "2026-05-31 23:59:59", "2026-05-31 23:59:59.999999", "2026-06-01 00:00:00",
         "2026-10-29 23:30:00", "2026-10-30 00:00:00", "2026-12-31 23:59:59.999999", None]


@pytest.fixture(params=TYPES)
def orders(request, shop):
    make_database("qme_moments")
    with psycopg.connect(dsn("postgres"), autocommit=True) as db:
        db.execute(f"ALTER DATABASE qme_moments SET timezone = '{ZONE}'")
    where = dsn("qme_moments")
    with psycopg.connect(where) as db:
        db.execute(f"CREATE TABLE orders (id bigint PRIMARY KEY, made_at {request.param}, city text, amount int)")
        db.execute("CREATE INDEX ON orders (made_at)")
        db.execute("""INSERT INTO orders SELECT i, TIMESTAMP '2026-01-01' + i * INTERVAL '26.27 minutes',
                      (ARRAY['Cairo', 'Giza', 'Aswan', NULL])[1 + i % 4], i % 100 FROM generate_series(1, 20000) i""")
        for i, edge in enumerate(EDGES * 3):
            db.execute("INSERT INTO orders VALUES (%s, %s, 'Cairo', 1000)", [100_000 + i, edge])
        db.execute("INSERT INTO orders SELECT 200000 + i, TIMESTAMPTZ '2026-10-29 18:00+00' + i * INTERVAL '7 minutes', 'Giza', 1 "
                   "FROM generate_series(1, 100) i")
        db.execute("CREATE TABLE cities AS SELECT * FROM (VALUES ('Cairo', 'EG'), ('Giza', 'EG'), ('Aswan', 'X')) v (name, country)")
        db.execute("ALTER TABLE cities ADD PRIMARY KEY (name)")
        db.execute("ANALYZE")
    return where


def start(where, name="qme_moments.duckdb", new=True, **more):
    return qme.connect(where, {"orders": "made_at"}, memory_file=fresh(name) if new else name, dashboard=False, background=False,
                       times_faster=0, least_extra_seconds=5, **more)


def same(answer, right):
    def line(row):
        out = []
        for value in row:
            if isinstance(value, (int, Decimal)):                       # 5 and Decimal(5) are the same number
                out.append(str(Decimal(value).normalize() + 0))
            else:                                                       # but a day is not a midnight
                out.append((type(value).__name__, value.utcoffset() if hasattr(value, "utcoffset") else None, str(value)))
        return out
    return sorted(map(line, answer.rows), key=str) == sorted(map(line, right[0]), key=str) and answer.columns == right[1]


def check(db, sql):
    answer, right = db.ask(sql), db.source.run(sql)
    assert same(answer, right), (sql, answer.came_from, answer.why, sorted(set(answer.rows) ^ set(right[0]), key=str)[:6])
    return answer


def test_questions(orders):
    with start(orders) as db:
        for _ in range(2):
            for _, sql in QUESTIONS:
                check(db, sql)
            db.quiet_work()
        for place, sql in QUESTIONS:
            answer = check(db, sql)
            if "00Z'" in sql and db.tables["orders"].moment == "timestamp":
                place = "memory"                    # PostgreSQL does not look at the zone here, so it is midnight
            if "made_at <= '2026-05-31 23" not in sql or db.tables["orders"].tick == 1:
                assert (answer.came_from == "memory") == (place == "memory"), (sql, answer.came_from, answer.why)
        assert "write made_at < '2026-06-01'" in db.ask(QUESTIONS[26][1]).why


def test_random_questions(orders, seed=7, times_each=150):
    r = random.Random(seed)
    shown = ["made_at::date", "date_trunc('month', made_at)", "date_trunc('day', made_at)", "EXTRACT(MONTH FROM made_at)", "city",
             "EXTRACT(HOUR FROM made_at)", "to_char(made_at, 'IYYY-IW')", "date_trunc('quarter', made_at)::date"]
    times = ["", "", "", " 00:00", " 00:00:00", " 23:59:59", " 23:59:59.999999", " 12:30"]
    came = {}
    with start(orders) as db:
        for number in range(times_each):
            column = r.choice(shown)
            limits = []
            for _ in range(r.randint(0, 2)):
                moment = f"2026-{r.randint(1, 12):02}-{r.choice(['01', '01', '15', '24', '28', '29', '30'])}{r.choice(times)}"
                moment = moment.replace("02-29", "02-28").replace("02-30", "02-28")
                left = r.choice(["made_at", "made_at", "made_at", "made_at::date"])
                limits.append(f"{left} {r.choice(['>=', '<', '>=', '<', '<=', '>', '='])} '{moment}'")
            where = f" WHERE {r.choice([' AND ', ' AND ', ' OR ']).join(limits)}" if limits else ""
            total = r.choice(["SUM(amount)", "COUNT(*)", "AVG(amount)", "COUNT(made_at)"])
            sql = f"SELECT {column} AS x, {total} FROM orders{where} GROUP BY 1"
            answer = check(db, sql)
            came[answer.came_from] = came.get(answer.came_from, 0) + 1
            if number % 10 == 0:
                db.quiet_work()
    assert came["memory"] > times_each / 4, came


def test_changes(orders, way):
    """The writers live in New York and Tokyo, so their midnight is not ours."""
    r = random.Random(3)
    questions = [sql for place, sql in QUESTIONS if place == "memory"]
    db = start(orders, follow_changes=way)
    for sql in questions:
        check(db, sql)
    db.quiet_work()
    for number in range(12):
        with psycopg.connect(orders, autocommit=True, options=f"-c timezone={r.choice(['America/New_York', 'Asia/Tokyo', 'UTC'])}") as writer:
            writer.execute(r.choice([
                f"INSERT INTO orders VALUES ({300_000 + number}, '{r.choice([e for e in EDGES if e])}', 'Giza', 777)",
                f"INSERT INTO orders VALUES ({300_000 + number}, NULL, 'Giza', 777)",
                f"INSERT INTO orders VALUES ({300_000 + number}, '2027-0{number % 9 + 1}-01 02:00', 'Giza', 777)",
                f"UPDATE orders SET made_at = made_at + INTERVAL '5 hours' WHERE id BETWEEN {number * 1000} AND {number * 1000 + 300}",
                f"UPDATE orders SET amount = amount + 1 WHERE id % 97 = {number}",
                f"DELETE FROM orders WHERE id % 211 = {number}",
            ]))
        came = [check(db, sql).came_from for sql in questions]
        assert came.count("memory") + came.count("both") >= len(questions) - 6, came
        if number == 6:
            db.close()
            db = start(orders, name=db.settings.memory_file, new=False, follow_changes=way)
    db.stop_following()
    db.close()


def test_two_tables_with_times(orders):
    """Heads and lines, both with a time."""
    with psycopg.connect(orders) as writer:
        writer.execute("CREATE TABLE lines AS SELECT o.id AS order_id, n, o.made_at + n * INTERVAL '9 hours' AS sent_at, n * 10 AS price "
                       "FROM orders o, generate_series(1, 3) n")
        writer.execute("ALTER TABLE lines ADD PRIMARY KEY (order_id, n)")
        writer.execute("ANALYZE")
    questions = [
        "SELECT date_trunc('month', o.made_at) AS m, o.city, SUM(l.price), COUNT(DISTINCT o.id) FROM orders o JOIN lines l ON l.order_id = o.id GROUP BY 1, 2",
        "SELECT o.city, SUM(l.price) FROM orders o JOIN lines l ON l.order_id = o.id WHERE l.sent_at >= '2026-04-01' AND l.sent_at < '2026-07-01' GROUP BY 1",
        "SELECT o.made_at::date, SUM(l.price) FROM orders o JOIN lines l ON l.order_id = o.id WHERE l.sent_at::date > o.made_at::date GROUP BY 1",
        "SELECT o.city, SUM(l.price) FROM orders o JOIN lines l ON l.order_id = o.id WHERE l.sent_at > o.made_at + INTERVAL '10 hours' GROUP BY 1",
    ]
    with qme.connect(orders, {"orders": "made_at", "lines": "sent_at"}, memory_file=fresh("qme_two.duckdb"), dashboard=False,
                     background=False, times_faster=0, follow_changes="triggers") as db:
        for number in range(4):
            for sql in questions:
                for _ in range(2):
                    answer = check(db, sql)
            db.quiet_work()
            assert number == 0 or check(db, questions[0]).came_from == "memory", check(db, questions[0]).why
            with psycopg.connect(orders, autocommit=True, options="-c timezone=Asia/Tokyo") as writer:
                writer.execute(f"UPDATE orders SET made_at = made_at + INTERVAL '20 hours' WHERE id % 50 = {number}")
                writer.execute(f"DELETE FROM lines WHERE order_id % 50 = {number + 10}")
        assert answer.came_from == "table"
        db.stop_following()


def test_other_types_are_refused(shop):
    with pytest.raises(ValueError, match="column of type text"):
        qme.connect(shop, {"sales": "c15"}, dashboard=False, memory_file=fresh("qme_no.duckdb"))
    with pytest.raises(ValueError, match="no column called nothing"):
        qme.connect(shop, {"sales": "nothing"}, dashboard=False, memory_file=fresh("qme_no.duckdb"))
