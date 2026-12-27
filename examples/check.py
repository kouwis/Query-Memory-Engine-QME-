"""Ask your own questions, and see if QME gives the same answer as PostgreSQL.

    python examples/check.py "host=localhost user=postgres password=secret dbname=qme_demo"
    python examples/check.py "... dbname=your_database" your_table its_date_column

Type a SELECT on one line and press Enter. Ask it again, or change the year, and look where the answer comes from.
An empty line stops the program.
"""
import sys
import time
from decimal import Decimal

import psycopg

import qme


def cleaned(rows):
    """The rows in any order. 5 and 5.0 are the same number."""
    def clean(value):
        return str(Decimal(value).normalize() + 0) if isinstance(value, (int, float, Decimal)) else str(value)
    return sorted([clean(value) for value in row] for row in rows)


def check(db, postgres, sql):
    postgres.execute(sql)                   # the first reading from the disk is slow, and it should count for nobody
    answer = db.ask(sql)

    start = time.perf_counter()
    right = postgres.execute(sql).fetchall()
    seconds = time.perf_counter() - start

    for row in answer.rows[:5]:
        print("   ", *row, sep="  ")
    if len(answer.rows) > 5:
        print(f"      ... {len(answer.rows)} rows")
    print(f"    QME {answer.seconds:.2f} s, from {answer.came_from}. PostgreSQL {seconds:.2f} s.", answer.why or "")
    print("    SAME ANSWER" if cleaned(answer.rows) == cleaned(right) else "    DIFFERENT ANSWER")


def main():
    if len(sys.argv) not in (2, 4):
        sys.exit(__doc__)
    dsn = sys.argv[1]
    table, date_column = sys.argv[2:] or ("sales", "sale_date")

    with qme.connect(dsn, tables={table: date_column}, memory_file="qme_check.duckdb") as db:
        with psycopg.connect(dsn, autocommit=True) as postgres:
            db.show(wait=False)
            print("For example:  SELECT c15 AS city, SUM(amount) AS sales FROM sales WHERE sale_date >= '2026-01-01' GROUP BY c15")
            while True:
                sql = input("\nSQL> ").strip().rstrip(";")
                if not sql:
                    break
                try:
                    check(db, postgres, sql)
                except (ValueError, psycopg.Error) as problem:
                    print("   ", problem)


if __name__ == "__main__":
    main()
