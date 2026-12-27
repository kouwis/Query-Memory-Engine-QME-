"""One small shop for all tests. pytest skips everything when there is no PostgreSQL."""
import psycopg
import pytest
from helpers import ADMIN_DSN, make_database

ROWS = 200_000


@pytest.fixture(scope="session")
def shop():
    """How to reach a database with 200,000 sales."""
    try:
        psycopg.connect(ADMIN_DSN, connect_timeout=3).close()
    except psycopg.OperationalError as problem:
        pytest.skip(f"no PostgreSQL for the tests, set QME_ADMIN_DSN: {problem}")
    where = make_database("qme_test")
    with psycopg.connect(where) as db:
        db.execute(f"""
            CREATE TABLE sales AS
            SELECT i AS sale_id, DATE '2025-01-01' + (i * 730 / {ROWS + 1})::int AS sale_date,
                   (ARRAY['Cairo', 'Giza', 'Aswan', NULL])[1 + i % 4] AS c15, (ARRAY['done', 'returned'])[1 + i % 2] AS status,
                   i % 50 AS seller, (i * 7919) % 3000 AS customer, i % 100 AS amount, (i % 1000) / 7.0 AS price
            FROM generate_series(1, {ROWS}) i""")
        db.execute("ALTER TABLE sales ADD PRIMARY KEY (sale_id), ALTER sale_date SET NOT NULL, ALTER price TYPE numeric(10, 2)")
        db.execute("CREATE INDEX ON sales (sale_date)")
        db.execute("CREATE TABLE staff AS SELECT i AS seller, 'Employee ' || i AS name FROM generate_series(0, 49) i")
        db.execute("ALTER TABLE staff ADD PRIMARY KEY (seller)")
    with psycopg.connect(where, autocommit=True) as db:
        db.execute("VACUUM ANALYZE")
    return where


@pytest.fixture(params=["log", "triggers"])
def way(request):
    """The two ways to follow the changes."""
    if request.param == "log":
        with psycopg.connect(ADMIN_DSN) as db:
            level, version = db.execute("SELECT current_setting('wal_level'), current_setting('server_version_num')::int").fetchone()
        if level != "logical" and version < 190000:
            pytest.skip("wal_level is not logical, so the log of PostgreSQL cannot tell us about changes")
    return request.param
