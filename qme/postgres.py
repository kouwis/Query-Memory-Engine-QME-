"""The connector. Everything QME needs from PostgreSQL is in this file and nowhere else."""
import json
import re
import time
from contextlib import contextmanager
from zoneinfo import ZoneInfo

import psycopg
from psycopg.conninfo import conninfo_to_dict

from .errors import Busy
from .tables import TableInfo

# Small looks happen while the memory is locked. If a TRUNCATE waits for one of our reads, and that read waits for the
# memory, everybody would wait forever. So a look gives up after 2 seconds, and that question goes to the table.
SMALL_LOOK = "-c datestyle=ISO -c lock_timeout=2000"

# PostgreSQL's type -> our kind of column
KINDS = {"int2": "int", "int4": "int", "int8": "int", "numeric": "decimal", "text": "text", "varchar": "text",
         "date": "date"}
MOMENTS = {"timestamp": "timestamp", "timestamptz": "timestamptz"}      # a date with a time. It may be the date column
# our kind of column -> the type we use in SQL
SQL_TYPES = {"text": "text", "int": "bigint", "date": "date", "decimal": "numeric"}


class PostgresSource:
    def __init__(self, dsn):
        self.dsn = dsn
        self._looks = None                      # one open connection for the small, frequent looks

    def _connect(self, ours="", **more):
        """Our options are added to those of the user. His time zone has to stay: it decides when a day begins."""
        his = conninfo_to_dict(self.dsn).get("options") or ""
        return psycopg.connect(self.dsn, options=f"{his} {ours}".strip(), **more)

    # ---------- questions
    def run(self, sql):
        """Send the question as it is. The transaction is read only, so nobody can change data from here."""
        with self._connect() as db:
            db.read_only = True
            cursor = db.execute(sql, prepare=True)      # prepare: PostgreSQL then accepts one statement only
            return cursor.fetchall(), [column.name for column in cursor.description]

    def look(self, sql, values=None):
        """A small, quick question of our own."""
        if self._looks is None or self._looks.closed:
            self._looks = self._connect(SMALL_LOOK, autocommit=True)
        try:
            return self._looks.execute(sql, values).fetchall()
        except psycopg.OperationalError:                # the connection was lost: try once more
            self._looks.close()
            self._looks = self._connect(SMALL_LOOK, autocommit=True)
            return self._looks.execute(sql, values).fetchall()

    def close(self):
        if self._looks is not None:
            self._looks.close()

    def zone(self):
        return ZoneInfo(self.look("SHOW timezone")[0][0])

    def database_name(self):
        return self.look("SELECT current_database()")[0][0]

    def address(self):
        """shop@localhost, for people. Never the user or the password."""
        host = conninfo_to_dict(self.dsn).get("host") or "localhost"
        return f"{self.database_name()}@{'localhost' if str(host).startswith('/') else host}"

    # ---------- how names are written
    @staticmethod
    def name(column):
        return '"' + column.replace('"', '""') + '"'

    def full_name(self, schema, table):
        return f"{self.name(schema)}.{self.name(table)}"

    def table(self, info):
        return self.full_name(info.schema, info.name)

    def sample(self, info, percent):
        return f"{self.table(info)} TABLESAMPLE SYSTEM ({percent}) REPEATABLE (1)"      # the same rows every time

    @staticmethod
    def month_of(column):
        return f"date_trunc('month', {column})::date"

    # ---------- what is in a table
    def table_info(self, table, date_column):
        schema, name = table.split(".") if "." in table else ("public", table)
        rows = self.look("""
            SELECT a.attname, t.typname, a.atttypmod, a.attnotnull, col_description(c.oid, a.attnum),
                   COALESCE(co.collisdeterministic, true)
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                 JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
                 JOIN pg_type t ON t.oid = a.atttypid
                 LEFT JOIN pg_collation co ON co.oid = a.attcollation
            WHERE c.relname = %s AND n.nspname = %s AND c.relkind = 'r' ORDER BY a.attnum""", [name, schema])
        if not rows:
            raise ValueError(f"there is no table called {table}")

        info = TableInfo(name, schema, date_column, kinds={})
        for column, type_name, size, not_null, comment, normal_text in rows:
            kind = KINDS.get(type_name, "other")
            if column == date_column and type_name in MOMENTS:
                kind, info.moment = "date", MOMENTS[type_name]
                info.tick = 10 ** (6 - size) if size >= 0 else 1            # timestamp(0) has whole seconds
            if not normal_text:                         # text where a and A are the same: DuckDB would not agree
                kind = "other"
            if type_name == "numeric":
                if size < 0:                            # numeric without a size: any number of digits
                    kind = "other"
                else:
                    info.scales[column] = (size - 4) & 0x7FF
            info.kinds[column] = kind
            if type_name == "int8":
                info.wide.add(column)
            if not not_null:
                info.nullable.add(column)
            if comment:
                info.descriptions[column] = comment
        if info.kinds.get(date_column) != "date":
            types = {column: type_name for column, type_name, *_ in rows}
            if date_column not in types:
                raise ValueError(f"{table} has no column called {date_column}")
            raise ValueError(f"{table}.{date_column} is a column of type {types[date_column]}. "
                             "QME needs a date, a timestamp or a timestamptz")
        info.date_can_be_null = date_column in info.nullable
        info.primary = self.columns_of(schema, name)[1]
        return info

    def columns_of(self, schema, name):
        """({column: type}, columns of the primary key) of any table, also of those QME does not follow."""
        columns = self.look("""
            SELECT a.attname, t.typname
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                 JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
                 JOIN pg_type t ON t.oid = a.atttypid
            WHERE c.relname = %s AND n.nspname = %s AND c.relkind IN ('r', 'p', 'm', 'v', 'f') ORDER BY a.attnum""",
                            [name, schema])
        key = self.look("""
            SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
            WHERE i.indisprimary AND i.indrelid = to_regclass(%s)""", [self.full_name(schema, name)])
        return dict(columns), tuple(sorted(column for (column,) in key))

    def scale_of(self, schema, name, column):
        """Digits after the point of a numeric column."""
        return self.look("""SELECT CASE WHEN atttypmod < 0 THEN 10 ELSE (atttypmod - 4) & 2047 END
                            FROM pg_attribute WHERE attrelid = to_regclass(%s) AND attname = %s""",
                         [self.full_name(schema, name), column])[0][0]

    @staticmethod
    def type_of_kind(info, column):
        kind = info.kinds.get(column, "decimal")
        if kind == "int" and column not in info.wide:
            return "int"
        return SQL_TYPES.get(kind, "int")

    def different_values(self, info):
        """{column: about how many different values}. PostgreSQL knows it since its last ANALYZE."""
        if len(info.parts) == 2:                        # two joined tables
            out = {}
            for side, part in (("head", info.head), ("detail", info.detail)):
                for column, number in self.different_values(part).items():
                    out[info.names[side, column]] = number
            return out
        rows = max(self.row_estimate(info), 1)
        out = {}
        for column, number in self.look("SELECT attname, n_distinct FROM pg_stats WHERE schemaname = %s AND tablename = %s",
                                        [info.schema, info.name]):
            if number < 0:                              # a negative number is a part of all rows
                number = -number * rows
            if info.moment and column == info.date:
                number = min(number, 4000)              # we only keep its days
            out[column] = max(1, int(number))
        return out

    def size_mb(self, infos):
        """How much disk these tables take."""
        names = [self.table(info) for info in infos]
        return float(self.look("SELECT SUM(pg_total_relation_size(name)) / 1e6 FROM unnest(%s::regclass[]) name", [names])[0][0])

    def row_estimate(self, info):
        """About how many rows, without reading the table. Joined tables have as many rows as there are lines."""
        return self.look("SELECT reltuples::bigint FROM pg_class WHERE oid = %s::regclass", [self.table(info.parts[0])])[0][0]

    def rows_guess(self, schema, name):
        """The same for any table. 0 when nobody knows."""
        found = self.look("SELECT reltuples::bigint FROM pg_class WHERE oid = to_regclass(%s)", [self.full_name(schema, name)])
        return max(found[0][0], 0) if found else 0

    def file_mark(self, schema, name):
        """This number changes when the table is emptied or rebuilt."""
        return self.look("SELECT pg_relation_filenode(to_regclass(%s))", [self.full_name(schema, name)])[0][0]

    # ---------- the date
    @staticmethod
    def home_of_date(info):
        """The real table and column behind the date."""
        if len(info.parts) == 1:
            return info, info.date
        side, column = info.by
        return (info.head if side == "head" else info.detail), column

    def date_range(self, info):
        table, column = self.home_of_date(info)
        date_name, day = self.name(column), "::date" if table.moment else ""
        return self.look(f"SELECT MIN({date_name}){day}, MAX({date_name}){day} FROM {self.table(table)}")[0]

    def can_read_by_month(self, info):
        """Without an index on the date, every month would read the whole table."""
        table, column = self.home_of_date(info)
        return bool(self.look("""
            SELECT 1 FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]
            WHERE i.indrelid = %s::regclass AND a.attname = %s AND i.indpred IS NULL LIMIT 1""", [self.table(table), column]))

    # ---------- what PostgreSQL plans to do
    def _plan(self, sql):
        plan = self.look(f"EXPLAIN (FORMAT JSON) {sql}")[0][0]
        return json.loads(plan) if isinstance(plan, str) else plan

    def cost(self, sql):
        """(work, rows) that PostgreSQL expects. The unit of the work is its own: only good to compare two questions."""
        plan = self._plan(sql)[0]["Plan"]
        return plan["Total Cost"], plan["Plan Rows"]

    def workers(self, sql):
        """How many processes PostgreSQL plans to use."""
        planned = re.findall(r'"Workers Planned": (\d+)', json.dumps(self._plan(sql)))
        return 1 + max([int(n) for n in planned], default=0)

    # ---------- a hard question with parts of the memory in it
    def run_with(self, sql, shipped):
        """shipped: for each _memory_N in the SQL: (rows or the path of a file, [(column, type)]).

        Returns (rows, columns, the moment that PostgreSQL showed us).
        """
        with self._connect("-c datestyle=ISO -c jit=off") as db:
            db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            inside, values = [], []
            for i, (rows, types) in enumerate(shipped):
                if isinstance(rows, str):               # many rows: a temporary table
                    self._ship_file(db, i, rows, types)
                else:                                   # a few rows travel inside the question
                    names = ", ".join(self.name(column) for column, _ in types)
                    lists = ", ".join(f"%s::{type_}[]" for _, type_ in types)
                    inside.append(f"_memory_{i}({names}) AS (SELECT * FROM unnest({lists}))")
                    values += [list(c) for c in zip(*rows)] if rows else [[] for _ in types]
            cursor = db.execute(self._with_first(sql.replace("%", "%%"), inside), values)
            rows, columns = cursor.fetchall(), [column.name for column in cursor.description]
            seen = db.execute("SELECT pg_current_snapshot()::text").fetchone()[0]
            db.rollback()                               # nothing that happened here stays
        return rows, columns, seen

    def _ship_file(self, db, number, path, types):
        columns = ", ".join(f"{self.name(column)} {type_}" for column, type_ in types)
        db.execute(f"CREATE TEMP TABLE _memory_{number} ({columns}) ON COMMIT DROP")
        with open(path, "rb") as file, db.cursor().copy(f"COPY _memory_{number} FROM STDIN (FORMAT csv)") as copy:
            while block := file.read(1 << 20):
                copy.write(block)
        db.execute(f"ANALYZE _memory_{number}")

    @staticmethod
    def _with_first(sql, parts):
        """Put our parts in front of the question's own WITH."""
        if not parts:
            return sql
        start = re.match(r"\s*WITH\s+(RECURSIVE\s+)?", sql, re.I)
        if start is None:
            return f"WITH {', '.join(parts)} {sql}"
        return f"WITH {start.group(1) or ''}{', '.join(parts)}, {sql[start.end():]}"

    # ---------- reading for the memory
    @contextmanager
    def reading(self):
        """All reads inside this block see the tables at the same moment."""
        with self._connect("-c datestyle=ISO") as db:
            db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            db.read_only = True
            db.execute("SET LOCAL work_mem = '64MB'")
            yield Reading(db)

    # ---------- following the changes, see list_from_log.py and list_from_triggers.py
    @contextmanager
    def changing(self, wait_ms=2000):
        """A transaction that may change something. When a table is busy for longer than wait_ms, it gives up."""
        with self._connect(f"-c lock_timeout={wait_ms}") as db:
            yield db

    def when_free(self, work, tries=20):
        """work(db) changes a table, and has to wait until nobody writes into it. While we wait, new writers wait behind
        us, so we wait a third of a second at most, let them pass, and try again."""
        for left in range(tries - 1, -1, -1):
            try:
                with self.changing(wait_ms=300) as db:
                    return work(db)
            except psycopg.errors.LockNotAvailable:
                if not left:
                    raise Busy("somebody is writing into the tables for a long time. Try again later") from None
                time.sleep(0.2)

    def why_not_ordinary(self, table):
        """Views and tables with parts: a change is written down under another name. None: it is an ordinary table."""
        found = self.look("""SELECT c.relkind::text, EXISTS (SELECT 1 FROM pg_inherits WHERE c.oid IN (inhrelid, inhparent))
                             FROM pg_class c WHERE c.oid = to_regclass(%s)""", [table])
        if not found or found[0][0] != "r":
            return f"{table} is not an ordinary table"
        return f"{table} is a part of another table, or has parts" if found[0][1] else None

    def run_alone(self, sql):
        """For VACUUM, which does not want to be inside a transaction."""
        with self._connect(SMALL_LOOK, autocommit=True) as db:
            db.execute(sql)

    def marks(self, infos, ready="''"):
        """{table: (a mark that changes when the table is emptied, rebuilt or gets a column, is it ready?)}.
        The time zone is in the mark, because it decides when a day begins.
        ready: SQL that tells if the changes of the table t are written down."""
        rows = self.look(f"""
            SELECT current_setting('TimeZone') || ':' || COALESCE(pg_relation_filenode(to_regclass(t))::text, '') || ':' ||
                   COALESCE((SELECT md5(string_agg(a.attname || a.atttypid || ':' || a.atttypmod || a.attnotnull, ','
                                                   ORDER BY a.attnum))
                             FROM pg_attribute a WHERE a.attrelid = to_regclass(t) AND a.attnum > 0), ''),
                   COALESCE({ready}, '')
            FROM unnest(%s::text[]) WITH ORDINALITY AS u(t, i) ORDER BY i""", [[self.table(info) for info in infos]])
        return {info.key: row for info, row in zip(infos, rows)}

    @staticmethod
    def already_seen(change, seen):
        """A summary was read at the moment `seen` ("low:high:running"). Does it already hold this change?"""
        low, high, running = seen.split(":")
        low, high = int(low), int(high)
        # the list writes 32 bit numbers, the moment is written with 64 bits
        number = (high & ~0xFFFFFFFF) | change["writer"]
        if number > high + 0x7FFFFFFF:
            number -= 1 << 32
        elif number < high - 0x7FFFFFFF:
            number += 1 << 32
        if number < low:
            return True
        return number < high and str(number) not in running.split(",")


class Reading:
    """One open transaction that reads for the memory."""

    def __init__(self, db):
        self.db = db

    def seen(self):
        """The moment that this transaction sees."""
        return self.db.execute("SELECT pg_current_snapshot()::text").fetchone()[0]

    def rows(self, sql, values=None):
        return self.db.execute(sql, values).fetchall()

    def to_file(self, sql, path):
        with open(path, "wb") as file, self.db.cursor().copy(f"COPY ({sql}) TO STDOUT (FORMAT csv)") as copy:
            for block in copy:
                file.write(block)

    def lookup(self, info, columns, keys, values):
        """All rows with one of these keys. values: [(value of the first key column, value of the second ...)]."""
        name = PostgresSource.name
        shown = ", ".join(f"t.{info.ref(c, name)}" for c in columns)
        given = ", ".join(f"%s::{SQL_TYPES[info.kinds[key]]}[]" for key in keys)
        key_names = ", ".join(f"k{i}" for i in range(len(keys)))
        on = " AND ".join(f"t.{name(key)} = u.k{i}" for i, key in enumerate(keys))
        for start in range(0, len(values), 5000):
            part = [list(column) for column in zip(*values[start:start + 5000])]
            yield from self.rows(f"SELECT {shown} FROM unnest({given}) AS u({key_names}) "
                                 f"JOIN {name(info.schema)}.{name(info.name)} AS t ON {on}", part)
