"""The connector. Everything QME needs from PostgreSQL is in this file and nowhere else."""
import json
import re
import time
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg
from psycopg.conninfo import conninfo_to_dict

from .tables import TableInfo

TOO_MANY_CHANGES = 200_000      # after a big load it is faster to read the table again

# Small looks happen while the memory is locked. If a TRUNCATE waits for one of our reads, and that read waits for the
# memory, everybody would wait forever. So a look gives up after 2 seconds, and that question goes to the table.
SMALL_LOOK = "-c datestyle=ISO -c lock_timeout=2000"

# PostgreSQL's type -> our kind of column
KINDS = {"int2": "int", "int4": "int", "int8": "int", "numeric": "decimal", "text": "text", "varchar": "text",
         "date": "date"}
# our kind of column -> the type we use in SQL
SQL_TYPES = {"text": "text", "int": "bigint", "date": "date", "decimal": "numeric"}

# one column in the list of changes looks like   name[type]:value
PIECE = re.compile(r"""("(?:[^"]|"")+"|\w+)\[.*?\]:('(?:[^']|'')*'|\S+)|new-tuple:""")


class PostgresSource:
    def __init__(self, dsn):
        self.dsn = dsn
        self._looks = None                      # one open connection for the small, frequent looks
        self._slot = None                       # the name of our list of changes
        self._place = None                      # how far we have read that list
        self._seconds_to_look, self._moved_at = 0.0, 0.0
        self.others_changed = set()             # tables QME does not follow, but that changed

    # ---------- questions
    def run(self, sql):
        """Send the question as it is. The transaction is read only, so nobody can change data from here."""
        with psycopg.connect(self.dsn) as db:
            db.read_only = True
            cursor = db.execute(sql, prepare=True)      # prepare: PostgreSQL then accepts one statement only
            return cursor.fetchall(), [column.name for column in cursor.description]

    def look(self, sql, values=None):
        """A small, quick question of our own."""
        if self._looks is None or self._looks.closed:
            self._looks = psycopg.connect(self.dsn, autocommit=True, options=SMALL_LOOK)
        try:
            return self._looks.execute(sql, values).fetchall()
        except psycopg.OperationalError:                # the connection was lost: try once more
            self._looks.close()
            self._looks = psycopg.connect(self.dsn, autocommit=True, options=SMALL_LOOK)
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
            raise ValueError(f"{table}.{date_column} must be a column of type date")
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
        date_name = self.name(column)
        return self.look(f"SELECT MIN({date_name}), MAX({date_name}) FROM {self.table(table)}")[0]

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
        with psycopg.connect(self.dsn, options="-c datestyle=ISO -c jit=off") as db:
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
        with psycopg.connect(self.dsn, options="-c datestyle=ISO") as db:
            db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            db.read_only = True
            db.execute("SET LOCAL work_mem = '64MB'")
            yield Reading(db)

    # ---------- the list of changes that PostgreSQL keeps for us (a replication slot)
    @property
    def slot(self):
        if self._slot is None:
            self._slot = "qme_" + re.sub(r"[^a-z0-9_]", "_", self.database_name().lower())[:50]
        return self._slot

    def why_not_follow(self):
        """None when the database is able to tell us what changed."""
        if self.look("SHOW wal_level")[0][0] != "logical":
            return "wal_level is not 'logical'. Run ALTER SYSTEM SET wal_level = 'logical' and restart PostgreSQL"
        return None

    def prepare_to_follow(self, infos):
        """PostgreSQL must write the old values of a changed row into its log, not only the key of the row."""
        for info in infos:
            identity = self.look("SELECT relreplident FROM pg_class WHERE oid = %s::regclass", [self.table(info)])[0][0]
            if identity not in ("f", b"f"):
                with psycopg.connect(self.dsn) as db:
                    db.execute(f"ALTER TABLE {self.table(info)} REPLICA IDENTITY FULL")

    def log_exists(self):
        """Does PostgreSQL still keep a list of changes for us, from an earlier session?"""
        return bool(self.look("SELECT 1 FROM pg_replication_slots WHERE slot_name = %s", [self.slot]))

    def start_log(self):
        """A new, empty list of changes."""
        self.drop_log()
        self.look("SELECT pg_create_logical_replication_slot(%s, 'test_decoding')", [self.slot])

    def drop_log(self):
        self.look("""SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots
                     WHERE slot_name = %s AND database = current_database()""", [self.slot])

    def marks(self, infos):
        """(is the list still there?, {table: a mark that changes when the table is emptied, rebuilt or gets a column})."""
        rows = self.look("""
            SELECT (SELECT wal_status FROM pg_replication_slots WHERE slot_name = %s),
                   ARRAY(SELECT COALESCE(pg_relation_filenode(to_regclass(t))::text, '') || ':' ||
                         COALESCE((SELECT md5(string_agg(a.attname || a.atttypid || a.attnotnull, ',' ORDER BY a.attnum))
                                   FROM pg_attribute a WHERE a.attrelid = to_regclass(t) AND a.attnum > 0), '')
                         FROM unnest(%s::text[]) WITH ORDINALITY AS u(t, i) ORDER BY i)""",
                         [self.slot, [self.table(info) for info in infos]])
        status, marks = rows[0]
        alive = status not in (None, "lost")
        return alive, {info.key: mark for info, mark in zip(infos, marks)}

    def changes(self, infos, last, only_look=False):
        """Everything that was committed after `last`: (changes, new last, tables to forget).

        None: too many changes. PostgreSQL keeps the list until forget_changes().
        """
        start = time.perf_counter()
        until = self.look("SELECT pg_current_wal_flush_lsn()::text")[0][0]
        lines = self.look("""
            SELECT (lsn - '0/0')::bigint, xid::text::bigint, data
            FROM pg_logical_slot_peek_changes(%s, %s::pg_lsn, %s)""", [self.slot, until, TOO_MANY_CHANGES])
        if len(lines) >= TOO_MANY_CHANGES:
            return None

        by_name = {self._name_in_log(info): info for info in infos}
        found, forget, others = [], set(), set()
        transaction = []                                # the lines since the last BEGIN
        for number, writer, text in lines:
            if text.startswith("BEGIN"):
                transaction = []
            elif text.startswith("COMMIT"):
                if number > last:                       # the older ones are in the memory already
                    for info, by, line in transaction:
                        found += self._read_line(info, by, line)
                    last = number
            elif text.startswith("table "):
                name, _, rest = text[len("table "):].partition(": ")
                if name in by_name and rest.startswith("TRUNCATE"):
                    forget.add(by_name[name].key)
                elif name in by_name:
                    transaction.append((by_name[name], writer, rest))
                elif "TRUNCATE" in rest:                # one line may name several tables
                    forget |= {info.key for n, info in by_name.items() if n in name}
                    others |= {self._schema_and_name(n) for n in name.split(",")}
                else:
                    others.add(self._schema_and_name(name))
        if not only_look:
            self._place, self.others_changed = until, others
            self._seconds_to_look = time.perf_counter() - start
        return found, last, forget

    def changed_since(self, last, seen):
        """{(schema, table)} that changed after `last`, and that somebody at the moment `seen` could already see."""
        out = set()
        lines = self.look("""SELECT (lsn - '0/0')::bigint, xid::text::bigint, data
                             FROM pg_logical_slot_peek_changes(%s, NULL, %s)""", [self.slot, TOO_MANY_CHANGES])
        for number, writer, text in lines:
            if number > last and text.startswith("table ") and self.already_seen({"writer": writer}, seen):
                name = text[len("table "):].partition(": ")[0]
                out.add(self._schema_and_name(name))
        return out

    def waiting_mb(self):
        """About how much was written since we read the list the last time."""
        found = self.look("""SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), confirmed_flush_lsn) / 1e6
                             FROM pg_replication_slots WHERE slot_name = %s""", [self.slot])
        return float(found[0][0] or 0) if found else 0.0

    def nothing_new(self):
        """There were no changes, but looking took a while: PostgreSQL starts at an old place in its log. Move it."""
        if self._seconds_to_look > 0.03 and time.time() - self._moved_at > 20:
            self._moved_at = time.time()
            self.forget_changes()

    def forget_changes(self):
        """Tell PostgreSQL that we have everything up to here."""
        if self._place is not None:
            self.look("SELECT pg_replication_slot_advance(%s, %s)", [self.slot, self._place])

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

    # ---------- taking one line of the list apart
    @staticmethod
    def _schema_and_name(text):
        return tuple(text.strip().replace('"', "").split(".", 1))

    def _name_in_log(self, info):
        """The list writes simple names without "" and all others with them."""
        simple = re.compile(r"[a-z_][a-z0-9_$]*")
        return ".".join(n if simple.fullmatch(n) else self.name(n) for n in (info.schema, info.name))

    def _read_line(self, info, writer, text):
        """'INSERT: id[integer]:5 ...' -> [change]. An UPDATE is two changes: the old row leaves, the new one comes."""
        action, rest = text.split(":", 1)
        old, new = {}, {}
        row = new
        if action == "UPDATE" and rest.startswith(" old-key:"):
            row, rest = old, rest[len(" old-key:"):]
        for piece in PIECE.finditer(rest):
            name, value = piece.groups()
            if name is None:                            # the word new-tuple: the new values start here
                row = new
                continue
            if name[0] == '"':
                name = name[1:-1].replace('""', '"')
            if value == "unchanged-toast-datum":        # a long text that did not change
                row[name] = old.get(name)
            elif value != "null" and name in info.kinds:
                row[name] = self._value(info.kinds[name], value)

        def change(sign, values):
            return {"table": info.key, "sign": sign, "row": values, "writer": writer}
        if action == "INSERT":
            return [change(+1, new)]
        if action == "DELETE":
            return [change(-1, new)]
        return [change(-1, old), change(+1, new)]

    @staticmethod
    def _value(kind, value):
        if value[0] == "'":
            value = value[1:-1].replace("''", "'")
        convert = {"int": int, "decimal": Decimal, "date": date.fromisoformat}.get(kind, str)
        return convert(value)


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
        shown = ", ".join(f"t.{name(c)}" for c in columns)
        given = ", ".join(f"%s::{SQL_TYPES[info.kinds[key]]}[]" for key in keys)
        key_names = ", ".join(f"k{i}" for i in range(len(keys)))
        on = " AND ".join(f"t.{name(key)} = u.k{i}" for i, key in enumerate(keys))
        for start in range(0, len(values), 5000):
            part = [list(column) for column in zip(*values[start:start + 5000])]
            yield from self.rows(f"SELECT {shown} FROM unnest({given}) AS u({key_names}) "
                                 f"JOIN {name(info.schema)}.{name(info.name)} AS t ON {on}", part)
