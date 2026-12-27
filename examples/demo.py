"""A shop to play with: sales with strange column names, and five people and agents who ask questions about them.

    python examples/demo.py "host=localhost user=postgres password=secret dbname=postgres" [rows]

It makes a new database, qme_demo, with 5 million sales (or as many as you say). Then it opens the dashboard at
http://localhost:7777 and asks questions until you press Ctrl+C. The data is made up.
"""
import random
import sys
import threading
import time

import psycopg
from psycopg.conninfo import make_conninfo

import qme

DATABASE = "qme_demo"
DAYS = 730                      # 2025 and 2026
CITIES = "Cairo Giza Alexandria Mansoura Tanta Zagazig Ismailia Suez Damietta Fayoum Minya Assiut Sohag Luxor Aswan".split()
PRODUCTS = "Phones Laptops TVs Fridges Shoes Shirts Toys Books Coffee Tea".split()

# {year} and {month} change every time, so nobody asks exactly the same thing twice
SIMPLE = [
    "SELECT c15 AS city, SUM(amount) AS sales FROM sales WHERE sale_date >= '{year}-{month:02}-01' GROUP BY c15",
    "SELECT prd_typ AS product, SUM(amount) AS revenue, COUNT(*) AS orders FROM sales WHERE sale_date >= '{year}-01-01' GROUP BY prd_typ",
    "SELECT date_trunc('month', sale_date)::date AS month, SUM(amount) AS sales FROM sales WHERE status = 'done' GROUP BY 1 ORDER BY 1",
    "SELECT c15 AS branch, prd_typ AS product, SUM(amount) AS sales FROM sales WHERE sale_date >= '{year}-{month:02}-01' GROUP BY 1, 2",
    "SELECT status, COUNT(*) AS orders, SUM(c7) AS total_tax FROM sales WHERE sale_date >= '{year}-01-01' GROUP BY status",
    "SELECT seller, SUM(amount) AS sales FROM sales GROUP BY seller ORDER BY sales DESC LIMIT 5",
]
HARD = [
    # a join with a small table
    """SELECT t.name AS employee, SUM(s.amount) AS sales, COUNT(*) AS orders
FROM sales s JOIN staff t ON t.seller = s.seller
WHERE s.sale_date >= '{year}-01-01'
GROUP BY t.name ORDER BY sales DESC, t.name LIMIT 10""",
    # an average, and a filter on the total
    """SELECT s.c15 AS city, AVG(s.amount) AS average_sale, SUM(s.c7) AS tax
FROM sales s
WHERE s.status = 'done' AND s.sale_date >= '{year}-01-01'
GROUP BY s.c15 HAVING SUM(s.amount) > 1000""",
    # a moving average over the months
    """WITH m AS (SELECT c15 AS city, date_trunc('month', sale_date)::date AS month, SUM(amount) AS sales FROM sales GROUP BY 1, 2)
SELECT city, month, AVG(sales) OVER (PARTITION BY city ORDER BY month ROWS 2 PRECEDING) AS moving_average
FROM m ORDER BY city, month""",
    # the three best sellers of every city
    """SELECT * FROM (
  SELECT c15 AS city, seller, SUM(amount) AS sales, RANK() OVER (PARTITION BY c15 ORDER BY SUM(amount) DESC) AS place
  FROM sales WHERE sale_date >= '{year}-01-01' GROUP BY c15, seller) best
WHERE place <= 3 ORDER BY city, place, seller""",
    # returned goods as a share of all sales
    """SELECT prd_typ AS product, ROUND(100.0 * SUM(CASE WHEN status = 'returned' THEN amount ELSE 0 END) / SUM(amount), 2) AS returned_share
FROM sales WHERE sale_date >= '{year}-01-01' GROUP BY prd_typ ORDER BY 2 DESC, 1""",
    # different customers, month by month
    """SELECT date_trunc('month', sale_date)::date AS month, COUNT(DISTINCT cust_no) AS customers, SUM(amount) AS sales
FROM sales GROUP BY 1 ORDER BY 1""",
    # the best product of every employee
    """SELECT * FROM (
  SELECT t.name AS employee, s.prd_typ AS product, SUM(s.amount) AS sales,
         ROW_NUMBER() OVER (PARTITION BY t.name ORDER BY SUM(s.amount) DESC, s.prd_typ) AS place
  FROM sales s JOIN staff t ON t.seller = s.seller WHERE s.sale_date >= '{year}-01-01' GROUP BY t.name, s.prd_typ) best
WHERE place = 1 ORDER BY sales DESC, employee LIMIT 10""",
]
TABLE_ONLY = [                  # nothing is added up, or all rows are needed: PostgreSQL answers these
    "SELECT sale_id, sale_date, c15 AS city, amount FROM sales ORDER BY amount DESC, sale_id LIMIT 20",
    "SELECT status, percentile_cont(0.5) WITHIN GROUP (ORDER BY amount) AS median_sale FROM sales WHERE sale_date >= '2026-12-01' GROUP BY status",
]


def make_data(admin_dsn, rows):
    with psycopg.connect(admin_dsn, autocommit=True) as db:
        if db.execute("SELECT 1 FROM pg_database WHERE datname = %s", [DATABASE]).fetchone():
            print(f"the database {DATABASE} is already there, using it")
            return
        print(f"making {rows:,} sales, this takes a moment ...")
        db.execute(f"CREATE DATABASE {DATABASE} ENCODING 'UTF8' TEMPLATE template0")

    def one_of(words, seed):
        words = ", ".join(f"'{word}'" for word in words)
        return f"(ARRAY[{words}])[1 + abs(hashint8extended(i, {seed})) % array_length(ARRAY[{words}], 1)]"

    def number(most, seed):
        return f"(1 + abs(hashint8extended(i, {seed})) % {most})::int"

    with psycopg.connect(make_conninfo(admin_dsn, dbname=DATABASE)) as db:
        # c15 is the city and c7 is the tax. Nothing in the database says so
        db.execute(f"""
            CREATE TABLE sales AS
            SELECT i AS sale_id, DATE '2025-01-01' + ((i - 1) * {DAYS} / {rows})::int AS sale_date,
                   {one_of(CITIES, 1)} AS c15, {one_of(["done", "done", "done", "returned"], 2)} AS status,
                   {one_of(PRODUCTS, 3)} AS prd_typ, {number(200, 4)} AS seller, {number(5_000, 5)} AS cust_no,
                   {number(490, 6)} + 9 AS amount, {number(60, 7)} AS c7, {number(3, 8)} AS x9
            FROM generate_series(1, {rows}::bigint) i""")
        db.execute("ALTER TABLE sales ADD PRIMARY KEY (sale_id), ALTER sale_date SET NOT NULL")
        db.execute("CREATE INDEX ON sales (sale_date)")
        db.execute("COMMENT ON COLUMN sales.cust_no IS 'customer number'")
        db.execute("CREATE TABLE staff AS SELECT i AS seller, 'Employee ' || i AS name FROM generate_series(1, 200) i")
        db.execute("ALTER TABLE staff ADD PRIMARY KEY (seller)")
    with psycopg.connect(make_conninfo(admin_dsn, dbname=DATABASE), autocommit=True) as db:
        db.execute("VACUUM ANALYZE")


def ask(db, who, question):
    sql = question.format(year=random.choice([2025, 2026]), month=random.randint(1, 12))
    answer = db.ask(sql, who=who)
    print(f"{who:9} {answer.came_from:7} {answer.seconds:6.2f} s   {sql.splitlines()[0][:90]}")


def together(db, questions):
    """Several agents ask at the same moment."""
    threads = [threading.Thread(target=ask, args=(db, f"agent {i + 1}", q)) for i, q in enumerate(questions)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    admin_dsn, rows = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 5_000_000
    make_data(admin_dsn, rows)
    with psycopg.connect(admin_dsn) as db:
        follow = db.execute("SHOW wal_level").fetchone()[0] == "logical"

    with qme.connect(make_conninfo(admin_dsn, dbname=DATABASE), tables={"sales": "sale_date"},
                     memory_file="qme_demo.duckdb", memory_mb=6, follow_changes=follow) as db:     # small, to see it fill up
        db.show(wait=False)
        try:
            while True:
                together(db, random.sample(SIMPLE, 3))
                time.sleep(2)
                ask(db, "analyst", random.choice(HARD))
                time.sleep(1)
                ask(db, "engineer", random.choice(SIMPLE + HARD + TABLE_ONLY))
                time.sleep(4)           # a quiet moment: QME makes the summaries for the hard questions
        except KeyboardInterrupt:
            pass
        if follow:
            db.stop_following()         # PostgreSQL would keep its list of changes for us


if __name__ == "__main__":
    main()
