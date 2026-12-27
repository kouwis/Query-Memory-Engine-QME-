"""Where the test database is, and small helpers. Tell the tests about your PostgreSQL once:

    export QME_ADMIN_DSN="host=localhost user=postgres password=secret dbname=postgres"

The tests make their own databases (qme_test, qme_company ...) and never touch another one.
"""
import os
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "benchmarks")]

ADMIN_DSN = os.environ.get("QME_ADMIN_DSN", "host=localhost user=postgres dbname=postgres")


def dsn(database):
    return make_conninfo(ADMIN_DSN, dbname=database)


def make_database(name):
    """An empty database. A list of changes that an old test left behind goes too."""
    with psycopg.connect(ADMIN_DSN, autocommit=True) as db:
        db.execute("SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots WHERE database = %s AND NOT active", [name])
        db.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        db.execute(f"CREATE DATABASE \"{name}\" ENCODING 'UTF8' TEMPLATE template0")
    return dsn(name)


def fresh(name):
    """A memory file that does not exist yet."""
    path = Path(tempfile.gettempdir()) / name
    for file in (path, Path(f"{path}.wal")):
        file.unlink(missing_ok=True)
    return str(path)


def cleaned(rows):
    """The same rows, in any order. 5 and Decimal(5) are the same number."""
    def clean(value):
        return str(Decimal(value).normalize() + 0) if isinstance(value, (int, float, Decimal)) else repr(value)
    return sorted(tuple(clean(value) for value in row) for row in rows)


def same(rows, others):
    return cleaned(rows) == cleaned(others)
