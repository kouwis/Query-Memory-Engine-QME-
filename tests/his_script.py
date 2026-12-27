import os, random, sys
import psycopg
import qme
DSN = os.environ["QME_ADMIN_DSN"]
with psycopg.connect(DSN, autocommit=True) as pg:
    if not pg.execute("SELECT 1 FROM pg_database WHERE datname = 'analytics_db'").fetchone():
        pg.execute("CREATE DATABASE analytics_db")
dsn = DSN.replace("dbname=postgres", "dbname=analytics_db")
with psycopg.connect(dsn) as pg:
    if pg.execute("SELECT to_regclass('sales')").fetchone()[0] is None:
        pg.execute("CREATE TABLE sales AS SELECT g AS sale_id, (ARRAY['Cairo','Giza','Alexandria'])[1+g%3] AS region, (g%1000)::numeric(10,2) AS total_amount, DATE '2025-01-01' + (g%700) AS sale_date FROM generate_series(1,1000000) g")
        pg.execute("ALTER TABLE sales ADD PRIMARY KEY (sale_id)")
db = qme.connect(dsn, tables={"sales": "sale_date"})
for sql in ["SELECT region, SUM(total_amount) AS sales FROM sales GROUP BY region",
            "SELECT region, SUM(total_amount) AS sales FROM sales WHERE sale_date >= '2026-01-01' GROUP BY region"]:
    answer = db.ask(sql)
    print(answer.came_from, round(answer.seconds, 3), answer.why, answer.rows[:5])
db.show()
