"""The memory: one DuckDB file with the summaries, the notebook, the counters and the dictionary.

A summary is one DuckDB table with one row per month and group:

    _month | the group columns | s_x and n_x for every column that is added up | _cnt (number of rows)

The notebook has one line per summary and month: "this month is done, and it was read at this moment".
"""
import json
import math
import threading
import time
from datetime import date, datetime, timedelta

import duckdb
from sqlglot import exp

from . import measures as M
from .measures import quote
from .simple_questions import MONTH, conditions_of, only_these_months

NO_DATE = date(1, 1, 1)         # the "month" of rows without a date
NO_DATE_SQL = "DATE '0001-01-01'"

TABLES = """
CREATE SEQUENCE IF NOT EXISTS ids;
CREATE TABLE IF NOT EXISTS summaries (id INTEGER PRIMARY KEY, tbl VARCHAR, dims VARCHAR, measures VARCHAR,
    temp BOOLEAN, whole BOOLEAN, uses DOUBLE, last_used DOUBLE, saved_seconds DOUBLE, made DOUBLE);
CREATE TABLE IF NOT EXISTS notebook (id INTEGER, month DATE, seen VARCHAR, PRIMARY KEY (id, month));
CREATE TABLE IF NOT EXISTS todo (id INTEGER, month DATE, PRIMARY KEY (id, month));
CREATE TABLE IF NOT EXISTS asked (tbl VARCHAR, month DATE, times INTEGER, PRIMARY KEY (tbl, month));
CREATE TABLE IF NOT EXISTS counters (tbl VARCHAR, col VARCHAR, uses DOUBLE, last_used DOUBLE, PRIMARY KEY (tbl, col));
CREATE TABLE IF NOT EXISTS times (tbl VARCHAR, kind VARCHAR, shape VARCHAR, seconds DOUBLE, days INTEGER,
    PRIMARY KEY (tbl, kind, shape));
CREATE TABLE IF NOT EXISTS state (tbl VARCHAR PRIMARY KEY, mark VARCHAR, first_day DATE, last_day DATE, made DOUBLE);
CREATE TABLE IF NOT EXISTS list_place (last VARCHAR);
CREATE TABLE IF NOT EXISTS views (key VARCHAR PRIMARY KEY, detail VARCHAR, head VARCHAR, pairs VARCHAR, side VARCHAR,
    col VARCHAR);
CREATE TABLE IF NOT EXISTS wishes (tbl VARCHAR, dims VARCHAR, measures VARCHAR, day BOOLEAN, edges BOOLEAN,
    shape VARCHAR, times INTEGER, PRIMARY KEY (tbl, dims, measures, shape));
CREATE TABLE IF NOT EXISTS unsure (id INTEGER, month DATE, line VARCHAR, PRIMARY KEY (id, month, line));
CREATE TABLE IF NOT EXISTS suggestions (tbl VARCHAR, col VARCHAR, made DOUBLE, PRIMARY KEY (tbl, col));
CREATE TABLE IF NOT EXISTS recent (sql VARCHAR, who VARCHAR, asked_at DOUBLE);
CREATE TABLE IF NOT EXISTS dictionary (tbl VARCHAR, col VARCHAR, kind VARCHAR, different INTEGER, note VARCHAR,
    calculation BOOLEAN, meaning VARCHAR, said_by VARCHAR, PRIMARY KEY (tbl, col));
CREATE TABLE IF NOT EXISTS aliases (tbl VARCHAR, col VARCHAR, alias VARCHAR, who VARCHAR, times INTEGER,
    PRIMARY KEY (tbl, col, alias, who));
CREATE TABLE IF NOT EXISTS column_uses (tbl VARCHAR, col VARCHAR, times INTEGER, PRIMARY KEY (tbl, col));
CREATE TABLE IF NOT EXISTS history (asked_at DOUBLE, line VARCHAR);
CREATE TABLE IF NOT EXISTS removed (removed_at DOUBLE, name VARCHAR, reason VARCHAR);
"""


# ---------- small helpers
def month_start(day):
    return NO_DATE if day is None else day.replace(day=1)


def next_month(month):
    return (month.replace(day=28) + timedelta(days=4)).replace(day=1)


def date_list(days):
    """[2026-01-01, 2026-02-01] -> "DATE '2026-01-01', DATE '2026-02-01'"."""
    return ", ".join(f"DATE '{day}'" for day in days)


def turned(rows):
    """Rows -> columns. DuckDB takes long lists fastest when they come column by column."""
    return [list(column) for column in zip(*rows)]


class Summary:
    """One line of the table summaries."""

    def __init__(self, row):
        (self.id, self.table, dims, measures, self.temp, self.whole,
         self.uses, self.last_used, self.saved_seconds, self.made) = row
        self.dims, self.measures = json.loads(dims), json.loads(measures)

    @property
    def data(self):
        """The name of its table in DuckDB."""
        return f"s_{self.id}"


def open_file(file):
    try:
        return duckdb.connect(file)
    except duckdb.IOException as problem:
        if "lock" in str(problem) or "another process" in str(problem):
            raise RuntimeError(f"another program is using the memory {file}. Stop that one first, "
                               "or give this one its own file: qme.connect(..., memory_file='other.duckdb')") from None
        raise


class Memory:
    def __init__(self, file, zone=None):
        self.db = open_file(file)
        self.lock = threading.RLock()       # only one thread at a time touches the memory
        self.zone = zone                    # the time zone of the database
        self.extra = {}                     # summary id -> small extra rows that came from changes
        self.db.execute("SET memory_limit = '50%'")     # DuckDB takes 80% of the RAM, but PostgreSQL lives here too
        self.db.execute(TABLES)
        for (old,) in self.db.execute("SELECT id FROM summaries WHERE temp").fetchall():
            self.drop(old)                  # left over from a program that was stopped

    def rows(self, sql, values=None):
        with self.lock:
            return self.db.execute(sql, values or []).fetchall()

    # ---------- summaries
    def columns_of(self, info, dims, measures):
        """[(name, DuckDB type)] of a summary, in the order that is used everywhere."""
        columns = [(MONTH, "DATE")]
        for dim in dims:
            columns.append((dim, self.type_of(info, dim)))
        for measure in measures:
            columns += M.store_columns(info, measure)
        columns.append(("_cnt", "BIGINT"))
        return columns

    @staticmethod
    def type_of(info, dim):
        return M.duckdb_type(info.kinds[dim], info.scales.get(dim, 0))

    def new_summary(self, info, dims, measures, temp=False, whole=False, will_save=0):
        """An empty summary. temp: only for the questions of this moment. whole: its rows are not kept by month.
        will_save: how many seconds we think it will save."""
        with self.lock:
            number = self.rows("SELECT nextval('ids')")[0][0]
            now = time.time()
            self.rows("INSERT INTO summaries VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
                      [number, info.key, json.dumps(dims), json.dumps(measures), temp, whole, now, will_save, now])
            columns = ", ".join(f"{quote(name)} {type_}" for name, type_ in self.columns_of(info, dims, measures))
            self.db.execute(f"CREATE TABLE s_{number} ({columns})")
            return self.summary(number)

    def summary(self, number):
        found = self.rows("SELECT * FROM summaries WHERE id = ?", [number])
        return Summary(found[0]) if found else None

    def summaries(self, table=None, temp=False):
        """All summaries, or only those of one table. temp=True: the temporary ones too."""
        found = self.rows("SELECT * FROM summaries WHERE (tbl = ? OR ? IS NULL) AND (NOT temp OR ?) ORDER BY id",
                          [table, table, temp])
        return [Summary(row) for row in found]

    def drop(self, number):
        with self.lock:
            self.db.execute(f"DROP TABLE IF EXISTS s_{number}")
            for table in ("notebook", "todo", "unsure", "summaries"):
                self.db.execute(f"DELETE FROM {table} WHERE id = ?", [number])

    def size_rows(self, summary):
        return self.rows(f"SELECT COUNT(*) FROM {summary.data}")[0][0]

    def size_mb(self, summary):
        """DuckDB packs its columns well: we measured about 15 bytes for a row."""
        return self.guess_mb(self.size_rows(summary), summary.dims, summary.measures)

    @staticmethod
    def guess_mb(rows, dims, measures):
        return rows * (4 + 1.5 * len(dims) + 3 * len(measures)) / 1e6

    # ---------- the notebook
    def months_of(self, number):
        """{month: the moment it was read}."""
        return dict(self.rows("SELECT month, seen FROM notebook WHERE id = ? ORDER BY month", [number]))

    def read_later(self, summary, months):
        """Write these months on the list for a quiet moment."""
        with self.lock:
            for month in months:
                self.rows("INSERT OR IGNORE INTO todo VALUES (?, ?)", [summary.id, month])

    @staticmethod
    def csv(columns):
        """The FROM part that reads a file from PostgreSQL. columns: [(name, type)]."""
        types = ", ".join("'" + name.replace("'", "''") + "': '" + type_ + "'" for name, type_ in columns)
        return ("read_csv(?, header = false, auto_detect = false, delim = ',', quote = '\"', escape = '\"', "
                "nullstr = '', allow_quoted_nulls = false, columns = {" + types + "})")

    def save_months(self, info, summary, path, months, seen, repair):
        """Some months were read into a file. Put them in the summary and write them in the notebook.

        seen: the moment PostgreSQL showed us. repair: adds the changes that arrived while we were reading.
        """
        with self.lock:
            columns = self.columns_of(info, summary.dims, summary.measures)
            month = MONTH
            if info.date in summary.dims:       # the file has the day, so the month comes from it
                columns = [c for c in columns if c[0] != MONTH]
                month = f"date_trunc('month', {quote(info.date)})::DATE"
            names = ", ".join(quote(name) for name, _ in columns if name != MONTH)
            self.db.execute("BEGIN")
            try:
                self.db.execute(f"DELETE FROM {summary.data} WHERE list_contains(?::DATE[], {MONTH})", [months])
                self.db.execute(f"INSERT INTO {summary.data} SELECT COALESCE({month}, {NO_DATE_SQL}), {names} "
                                f"FROM {self.csv(columns)}", [path])
                self._write_notebook(summary, months, seen)
                fine = repair(summary, set(months))
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            return fine

    def save_made(self, summary, connection, months, seen, repair):
        """The same, for rows that are ready in the DuckDB table _made.

        First the rows, then the notebook: a crash between the two does no harm.
        """
        connection.execute("BEGIN")
        connection.execute(f"DELETE FROM {summary.data} WHERE list_contains(?::DATE[], {MONTH})", [months])
        connection.execute(f"INSERT INTO {summary.data} SELECT * FROM _made")
        connection.execute("COMMIT")
        self.db.execute("BEGIN")
        try:
            self._write_notebook(summary, months, seen)
            fine = repair(summary, set(months))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        if not fine:
            self.drop(summary.id)

    def _write_notebook(self, summary, months, seen):
        self.db.executemany("INSERT OR REPLACE INTO notebook VALUES (?, ?, ?)", [[summary.id, m, seen] for m in months])
        for table in ("todo", "unsure"):
            self.db.execute(f"DELETE FROM {table} WHERE id = ? AND list_contains(?::DATE[], month)", [summary.id, months])

    def save_sets(self, info, summaries, dims, measures, path, months, seen, late_changes, already_seen):
        """One file with several groupings in it (see shared_reads.py). Every summary takes its own lines."""
        flags = [(f"_g{i}", "INTEGER") for i in range(len(dims))]       # 1: this line does not group by column i
        columns = self.columns_of(info, dims, measures) + flags
        sums = [name for m in measures for name in ("s_" + m, "n_" + m)]
        with self.lock:
            self.db.execute(f"CREATE OR REPLACE TEMP TABLE _sets AS SELECT * FROM {self.csv(columns)}", [path])
            for summary in summaries:
                mine = " AND ".join(f"_g{i} = {0 if d in summary.dims else 1}" for i, d in enumerate(dims)) or "true"
                names = ", ".join(quote(n) for n in list(summary.dims) + sums + ["_cnt"])
                self.db.execute(f"INSERT INTO {summary.data} SELECT COALESCE({MONTH}, {NO_DATE_SQL}), {names} "
                                f"FROM _sets WHERE {mine}")
                self.db.executemany("INSERT INTO notebook VALUES (?, ?, ?)", [[summary.id, m, seen] for m in months])
                if not self.add_changes(info, summary, late_changes, already_seen):
                    self.drop(summary.id)
            self.db.execute("DROP TABLE _sets")

    # ---------- changes
    def add_changes(self, info, summary, changes, already_seen, only=None):
        """New rows are added, deleted rows are taken away. False: this summary cannot be repaired."""
        notes = self.months_of(summary.id)
        lines = []
        for change in changes:
            if change["table"] != info.key:
                continue
            row = change["row"]
            month = month_start(row.get(info.date))
            if month not in notes or (only is not None and month not in only):
                continue
            if already_seen(change, notes[month]):
                continue
            if summary.whole:               # its rows are not kept by month
                return False
            lines.append((month, row, change["sign"], None))
        self.add_lines(info, summary, lines)
        return True

    def add_lines(self, info, summary, lines):
        """lines: [(month, row, how many times, change in the number of heads)]. -1 times takes a row away."""
        rows = []
        balance = {}            # (max or min measure, group, value) -> how many times it came minus how often it left
        new_extremes = []       # places in rows that hold such a value
        for month, row, times, heads in lines:
            line = [month] + [row.get(d) for d in summary.dims]
            group = tuple(line)
            for measure in summary.measures:
                line += [heads] if measure == "docs" else M.of_change(measure, times, row)
                kind, column = M.split(measure)
                if kind not in ("max", "min"):
                    continue
                value = M.value(column, row)
                if value is None:
                    continue
                key = (measure, group, value)
                balance[key] = balance.get(key, 0) + times
                if times > 0:
                    new_extremes.append((line, len(line) - 1, key))
            line.append(times)
            rows.append(line)

        # a value that came and left again in the same list of changes never counted
        for line, place, key in new_extremes:
            if balance[key] <= 0:
                line[place] = None

        if rows:
            self._insert(summary, [type_ for _, type_ in self.columns_of(info, summary.dims, summary.measures)], rows)
            self.extra[summary.id] = self.extra.get(summary.id, 0) + len(rows)

        lost = {}               # measure -> [(group, value)] that left
        for (measure, group, value), times in balance.items():
            if times < 0:
                lost.setdefault(measure, []).append((group, value))
        for measure, values in lost.items():
            self._note_lost_extremes(info, summary, measure, values)

    def _insert(self, summary, types, rows):
        for start in range(0, len(rows), 5000):
            part = turned(rows[start:start + 5000])
            self.db.execute(f"INSERT INTO {summary.data} SELECT " + ", ".join(f"unnest(?::{t}[])" for t in types), part)

    def _note_lost_extremes(self, info, summary, measure, lost):
        """The biggest (or smallest) value of a group left, and nobody knows the second biggest.

        We write these groups down in the table unsure. changes.make_sure() reads them again, and only them.
        """
        name, kind = M.store_columns(info, measure)[0]
        types = ["DATE"] + [self.type_of(info, d) for d in summary.dims] + [kind]
        keys = [quote(MONTH)] + [quote(d) for d in summary.dims]
        groups = [f"g{i}" for i in range(len(keys))]
        given = ", ".join(f"unnest(?::{t}[]) AS {n}" for t, n in zip(types, groups + ["v"]))
        same_group = " AND ".join(f"t.{key} IS NOT DISTINCT FROM u.{g}" for key, g in zip(keys, groups))
        function, compare = ("MAX", "<=") if measure.startswith("max") else ("MIN", ">=")
        self.db.execute(f"""
            CREATE OR REPLACE TEMP TABLE _lost AS
            SELECT DISTINCT {', '.join(groups)}, rows
            FROM (SELECT {', '.join('u.' + g for g in groups)}, u.v,
                         {function}(t.{quote(name)}) AS best, SUM(t._cnt) AS rows
                  FROM (SELECT {given}) u JOIN {summary.data} t ON {same_group}
                  GROUP BY ALL)
            WHERE best {compare} v""", turned([list(group) + [value] for group, value in lost]))
        # a group without any rows needs no value
        self.db.execute(f"UPDATE {summary.data} AS t SET {quote(name)} = NULL FROM _lost u WHERE u.rows = 0 AND {same_group}")
        for month, *group in self.db.execute(f"SELECT {', '.join(groups)} FROM _lost WHERE rows <> 0").fetchall():
            line = json.dumps([None if x is None else str(x) for x in group])
            self.db.execute("INSERT OR IGNORE INTO unsure VALUES (?, ?, ?)", [summary.id, month, line])

    def forget_months(self, summary, months):
        """These months have to be read again."""
        if not summary.temp:
            self.db.executemany("INSERT OR IGNORE INTO todo VALUES (?, ?)", [[summary.id, m] for m in months])
        self.db.execute(f"DELETE FROM {summary.data} WHERE list_contains(?::DATE[], {MONTH})", [months])
        for table in ("notebook", "unsure"):
            self.db.execute(f"DELETE FROM {table} WHERE list_contains(?::DATE[], month) AND id = ?", [months, summary.id])

    def unsure_groups(self, number):
        """[(month, the values of the group)] that lost their biggest or smallest value."""
        found = self.rows("SELECT month, line FROM unsure WHERE id = ? ORDER BY month", [number])
        return [(month, json.loads(line)) for month, line in found]

    def set_extremes(self, info, summary, groups, rows):
        """groups: what unsure_groups() gave. rows: [(month, the group ..., each max and min)] as they are now."""
        columns = self.columns_of(info, summary.dims, summary.measures)
        extremes = [M.store_columns(info, m)[0][0] for m in summary.measures if M.split(m)[0] in ("max", "min")]
        keys = [MONTH] + list(summary.dims)
        types = dict(columns)
        given = ", ".join(f"unnest(?::VARCHAR[])::{types[key]} AS g{i}" for i, key in enumerate(keys))
        same_group = " AND ".join(f"t.{quote(key)} IS NOT DISTINCT FROM u.g{i}" for i, key in enumerate(keys))
        self.db.execute("BEGIN")
        try:
            # 1. take the old values away
            empty = ", ".join(f"{quote(name)} = NULL" for name in extremes)
            self.db.execute(f"UPDATE {summary.data} AS t SET {empty} FROM (SELECT {given}) u WHERE {same_group}",
                            turned([[str(month)] + line for month, line in groups]))
            # 2. add one extra row per group with the new values, and 0 everywhere else
            if rows:
                places = {name: i for i, name in enumerate(keys + extremes)}
                parts, values = [], []
                for name, type_ in columns:
                    if name in places:
                        parts.append(f"unnest(?::{type_}[])")
                        values.append([row[places[name]] for row in rows])
                    else:
                        parts.append("0")
                self.db.execute(f"INSERT INTO {summary.data} SELECT {', '.join(parts)}", values)
            self.db.execute("DELETE FROM unsure WHERE id = ?", [summary.id])
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def press(self, info, summary):
        """Changes were added as small extra rows. Put them together with the other rows again."""
        columns = [name for name, _ in self.columns_of(info, summary.dims, summary.measures)]
        keys = 1 + len(summary.dims)
        names = [quote(name) for name in columns[:keys]]
        sums = [f"{M.how_to_combine(name)}({quote(name)}) AS {quote(name)}" for name in columns[keys:]]
        self.db.execute("BEGIN")
        self.db.execute(f"CREATE TEMP TABLE pressed AS SELECT {', '.join(names + sums)} FROM {summary.data} "
                        f"GROUP BY ALL HAVING SUM(_cnt) <> 0")
        self.db.execute(f"DELETE FROM {summary.data}")
        self.db.execute(f"INSERT INTO {summary.data} SELECT * FROM pressed")
        self.db.execute("DROP TABLE pressed")
        self.db.execute("COMMIT")
        self.extra[summary.id] = 0

    # ---------- which months does a question need, and which ones are here?
    def days_needed(self, question, first, last):
        """{month: (days the question asks for, days in the month)} for a table with dates from first to last."""
        info = question.table
        about_date = []
        for condition in conditions_of(question.tree):
            names = {column.name for column in condition.find_all(exp.Column)}
            if names and names <= {info.date, MONTH}:
                about_date.append(condition.sql(dialect="duckdb"))
        rows_without_date = "UNION ALL SELECT NULL::DATE, NULL::DATE" if info.date_can_be_null else ""
        rows = self.rows(f"""
            WITH days AS (
                SELECT d AS {quote(info.date)}, date_trunc('month', d)::DATE AS {MONTH}
                FROM (SELECT unnest(generate_series(?::DATE, ?::DATE, INTERVAL 1 DAY))::DATE AS d)
                {rows_without_date})
            SELECT COALESCE({MONTH}, {NO_DATE_SQL}) AS m,
                   COUNT(*) FILTER (WHERE {" AND ".join(about_date) or "true"}),
                   COUNT(*)
            FROM days GROUP BY m ORDER BY m""", [first, last])
        return {month: (asked, all_days) for month, asked, all_days in rows if asked}

    def cover(self, question, months, mine=()):
        """({summary id: [months it can answer]}, [months that nobody has]). mine: my own temporary summaries."""
        ready = []
        for summary in self.summaries(question.table.key, temp=True):
            if summary.temp and summary.id not in mine:
                continue
            if not question.dims <= set(summary.dims) or not question.measures <= set(summary.measures):
                continue
            have = self.months_of(summary.id)
            if summary.whole:
                if set(have) == set(months):
                    return {summary.id: list(months)}, []
                continue
            ready.append((self.size_rows(summary), summary.id, have))

        # the summary with the most months first, and the smallest one when two have the same
        ready.sort(key=lambda r: (-len(set(months) & set(r[2])), r[0]))
        found, missing = {}, []
        for month in months:
            for _, number, have in ready:
                if month in have:
                    found.setdefault(number, []).append(month)
                    break
            else:
                missing.append(month)
        return found, missing

    def answer(self, question, found):
        """Ask the memory. found: {summary id: [months]}."""
        sums = [name for m in sorted(question.measures) for name in ("s_" + m, "n_" + m)]
        shown = ", ".join(quote(c) for c in sorted(question.dims) + sums + ["_cnt"])
        parts, some_whole = [], False
        for number, months in found.items():
            summary = self.summary(number)
            some_whole = some_whole or summary.whole
            where = "" if summary.whole else f"WHERE {MONTH} IN ({date_list(months)})"
            parts.append(f"SELECT NULLIF({MONTH}, {NO_DATE_SQL}) AS {MONTH}, {shown} FROM {summary.data} {where}")

        tree = question.tree.copy()
        if some_whole:
            only_these_months(tree)
        tree.find(exp.Table).replace(exp.to_table("_facts"))
        rows = self.rows(f"WITH _facts AS ({' UNION ALL '.join(parts)}) {tree.sql(dialect='duckdb')}")
        if question.moments:
            zone = None if question.table.moment == "timestamp" else self.zone
            rows = [self._with_midnight(row, question.moments, zone) for row in rows]
        return rows

    @staticmethod
    def _with_midnight(row, places, zone):
        """PostgreSQL's date_trunc gives midnight in its own time zone, not only a date. For a timestamp: without a zone."""
        row = list(row)
        for i in places:
            if row[i]:
                row[i] = datetime.combine(row[i], datetime.min.time(), zone)
        return tuple(row)

    # ---------- wishes: summaries that would have helped a hard question
    def wish(self, table, dims, measures, day, edges, shape):
        self.rows("""INSERT INTO wishes VALUES (?, ?, ?, ?, ?, ?, 1) ON CONFLICT DO UPDATE
                     SET day = day OR excluded.day, edges = edges OR excluded.edges, times = times + 1""",
                  [table, json.dumps(dims), json.dumps(measures), day, edges, shape])

    def wishes(self):
        found = self.rows("""
            SELECT w.tbl, w.dims, w.measures, w.day, w.edges, w.times, COALESCE(t.seconds, 1)
            FROM wishes w LEFT JOIN times t ON t.tbl = '' AND t.kind = 'hard' AND t.shape = w.shape""")
        return [{"table": table, "dims": json.loads(dims), "measures": json.loads(measures), "day": day, "edges": edges,
                 "times": times, "seconds": seconds} for table, dims, measures, day, edges, times, seconds in found]

    def forget_wishes(self, table):
        self.rows("DELETE FROM wishes WHERE tbl = ?", [table])

    # ---------- counters
    @staticmethod
    def fade(last_used, days):
        """An old count is worth less: after `days` days, half of it is gone."""
        return math.pow(0.5, max(0.0, time.time() - last_used) / (days * 86400))

    def count_columns(self, table, columns, days):
        now = time.time()
        for column in columns:
            old = self.rows("SELECT uses, last_used FROM counters WHERE tbl = ? AND col = ?", [table, column])
            uses = 1
            if old:
                uses += old[0][0] * self.fade(old[0][1], days)
            self.rows("INSERT OR REPLACE INTO counters VALUES (?, ?, ?, ?)", [table, column, uses, now])

    def counts(self, table, days):
        """{column: how often it was asked for lately}."""
        found = self.rows("SELECT col, uses, last_used FROM counters WHERE tbl = ?", [table])
        return {column: uses * self.fade(last_used, days) for column, uses, last_used in found}

    def used(self, numbers, saved_seconds, days):
        """These summaries just answered a question, and that saved some seconds."""
        saved_seconds = max(saved_seconds, 0)
        for number in numbers:
            summary = self.summary(number)
            uses = 1 + summary.uses * self.fade(summary.last_used, days)
            if summary.uses == 0 or summary.saved_seconds == 0:       # until now it was only a guess
                saved = saved_seconds
            else:
                saved = (summary.saved_seconds + saved_seconds) / 2
            self.rows("UPDATE summaries SET uses = ?, last_used = ?, saved_seconds = ? WHERE id = ?",
                      [uses, time.time(), saved, number])

    # ---------- how long things took
    def remember_time(self, table, kind, shape, seconds, days):
        self.rows("INSERT OR REPLACE INTO times VALUES (?, ?, ?, ?, ?)", [table, kind, shape, seconds, max(days, 1)])

    def known_time(self, table, kind, shape, days):
        found = self.rows("SELECT seconds, days FROM times WHERE tbl = ? AND kind = ? AND shape = ?", [table, kind, shape])
        if not found:
            return None
        seconds, known_days = found[0]
        return seconds * max(days, 1) / known_days

    def usual_time(self, table, days):
        """How long questions about this table usually take in PostgreSQL. 0 when nothing is known yet."""
        found = self.rows("""SELECT MEDIAN(seconds / days) FROM times
                             WHERE tbl = ? AND kind IN ('question', 'guess', 'read')""", [table])
        return (found[0][0] or 0.0) * max(days, 1)
