"""Read the big table piece by piece, and write the notebook after every piece."""
import os
import tempfile
import time
from datetime import timedelta

from . import measures as M
from .errors import Interrupted
from .measures import quote
from .memory import NO_DATE, NO_DATE_SQL, date_list, next_month

PIECE_ROWS = 7_000_000          # rows of the table in one piece, when many summaries are made together


def temp_file():
    return tempfile.mktemp(prefix="qme_", suffix=".csv")


def remove_file(path):
    if os.path.exists(path):
        os.unlink(path)


class TableReader:
    def __init__(self, engine):
        self.engine, self.memory, self.source, self.settings = engine, engine.memory, engine.source, engine.settings

    # ---------- writing the SQL
    def sums_of(self, info, measure):
        return M.sql(info, measure, lambda column: info.ref(column, self.source.name))

    def summary_sql(self, info, dims, measures, spans, place=None, by_month=True, conditions=()):
        """The SQL that makes a summary. The rows are kept by month, unless by_month is False or the day is a column."""
        def ref(column):
            return info.ref(column, self.source.name)
        groups = [ref(d) for d in dims]
        if by_month and info.date not in dims:
            groups = [self.source.month_of(ref(info.date))] + groups
        sums = [text for m in measures for text in self.sums_of(info, m)] + ["COUNT(*)"]
        where = self.where(info, spans)
        for condition in conditions:
            where += (" AND " if where else " WHERE ") + f"({condition})"
        place = place or info.place(self.source)
        if "docs" in measures:
            return self._sql_with_heads(info, measures, groups, sums, place, where)
        group_by = f" GROUP BY {', '.join(groups)}" if groups else ""
        return f"SELECT {', '.join(groups + sums)} FROM {place}{where}{group_by}"

    def _sql_with_heads(self, info, measures, groups, sums, place, where):
        """To count the heads: first one row for each head, then count these rows."""
        head_key = [info.ref(d, self.source.name) for d, _ in info.pairs]
        inner = [f"{text} AS g{i}" for i, text in enumerate(groups)] + [f"{text} AS s{i}" for i, text in enumerate(sums)]
        outer = [f"g{i}" for i in range(len(groups))]
        names = [name for m in measures for name, _ in M.store_columns(info, m)] + ["_cnt"]
        totals = ["COUNT(*)" if name == "d_docs" else f"{M.how_to_combine(name)}(s{i})" for i, name in enumerate(names)]
        return (f"SELECT {', '.join(outer + totals)} "
                f"FROM (SELECT {', '.join(inner)} FROM {place}{where} GROUP BY {', '.join(groups + head_key)}) x "
                f"GROUP BY {', '.join(outer)}")

    def where(self, info, spans):
        """[(Jan 1, Apr 1)] -> WHERE date >= Jan 1 AND date < Apr 1. None in the list: rows without a date."""
        if not spans:
            return ""
        day = info.ref_as_it_is(info.date, self.source.name)
        parts = []
        for span in spans:
            parts.append(f"{day} IS NULL" if span is None else f"({day} >= '{span[0]}' AND {day} < '{span[1]}')")
        return " WHERE " + " OR ".join(parts)

    @staticmethod
    def spans(months):
        """[Jan, Feb, Mar, Jul] -> [(Jan 1, Apr 1), (Jul 1, Aug 1)]. None: rows without a date."""
        out = []
        for month in months:
            if month == NO_DATE:
                out.append(None)
            elif out and out[-1] is not None and out[-1][1] == month:
                out[-1] = (out[-1][0], next_month(month))
            else:
                out.append((month, next_month(month)))
        return out

    @staticmethod
    def day_spans(days_of_month):
        """{month: [days]} -> [(first day, the day after the last)] without holes."""
        out = []
        for day in sorted(day for days in days_of_month.values() for day in days):
            tomorrow = day + timedelta(days=1)
            if out and out[-1][1] == day:
                out[-1] = (out[-1][0], tomorrow)
            else:
                out.append((day, tomorrow))
        return out

    # ---------- one summary
    def cut(self, info, months, predicted):
        """Months -> pieces of about half a second. Without an index on the date there is only one piece."""
        if len(months) < 2 or predicted == 0 or not self.source.can_read_by_month(info):
            return [months]
        wish = self.settings.piece_seconds
        if wish <= 0:
            count = len(months)
        else:
            count = max(1, min(len(months), round(predicted / wish)))
        size = -(-len(months) // count)                 # rounded up
        return [months[i:i + size] for i in range(0, len(months), size)]

    def read(self, info, summary, months, *, question=None, days=None, plan=None, started=None, predicted=None, only_days=None):
        """Read `months` into `summary`. Returns the ids of the summaries that were filled.

        With a plan, the brakes are on: if the extra columns turn out too slow, the months that are left are read with
        the question's own columns only, and the list for a quiet moment keeps them.
        """
        started = started or time.perf_counter()
        if predicted is None:
            predicted = plan.predicted if plan else 1e9
        pieces = [months] if only_days else self.cut(info, months, predicted)
        days = days or {month: 30 for month in months}
        all_days = sum(days[m] for m in months)
        done_days, spent = 0, 0.0
        used = [summary.id]
        read = self.engine.changes.open_read(info)
        path = temp_file()
        try:
            with self.source.reading() as db:
                seen = db.seen()
                for number, piece in enumerate(pieces):
                    left = pieces[number:]
                    if plan and question and not self._in_time(plan, started, days, left, done_days, spent, all_days):
                        rest = [month for some in left for month in some]
                        small = self.memory.new_summary(info, plan.plain, sorted(question.measures))
                        used.append(small.id)
                        self._read_piece(db, info, small, rest, seen, read, path)
                        self.memory.read_later(summary, rest)
                        return used
                    start = time.perf_counter()
                    self._read_piece(db, info, summary, piece, seen, read, path, only_days)
                    spent += time.perf_counter() - start
                    done_days += sum(days[m] for m in piece)
            if done_days and not only_days:
                shape = "+".join(sorted(summary.dims)) + "|" + "+".join(sorted(summary.measures))
                self.memory.remember_time(info.key, "read", shape, spent, done_days)
            return used
        finally:
            self.engine.changes.close_read(read)
            remove_file(path)

    def _read_piece(self, db, info, summary, months, seen, read, path, only_days=None):
        spans = self.day_spans(only_days) if only_days else self.spans(months)
        db.to_file(self.summary_sql(info, summary.dims, summary.measures, spans), path)
        with self.memory.lock:
            if read["broken"] or self.memory.summary(summary.id) is None:
                raise Interrupted("the table was emptied or rebuilt while it was read")
            repair = self.engine.changes.repair(info, read["late"])
            if not self.memory.save_months(info, summary, path, months, seen, repair):
                raise Interrupted("a change arrived that cannot be repaired")

    @staticmethod
    def _in_time(plan, started, days, left, done_days, spent, all_days):
        """If this piece is read with the extra columns, can the rest still finish in time without them?"""
        def days_of(piece):
            return sum(days[month] for month in piece)
        per_day = spent / done_days if done_days else plan.predicted / max(all_days, 1)
        plain_per_day = plan.plain_seconds / max(all_days, 1)
        if per_day <= plain_per_day:                    # the extra columns cost nothing, dropping them would not help
            return True
        this_piece = days_of(left[0]) * per_day
        the_rest = sum(days_of(piece) for piece in left[1:]) * plain_per_day
        return (time.perf_counter() - started) + this_piece + the_rest <= plan.limit

    # ---------- many summaries with one read
    def read_many(self, info, wanted):
        """wanted: [(summary, its missing months)].

        Reading a big table is slow, grouping in DuckDB is quick. So we read the columns that all of them need once,
        piece by piece, and DuckDB makes all the groups.
        """
        months = sorted({month for _, some in wanted for month in some})
        size = len(months)
        if self.source.can_read_by_month(info):
            all_rows = max(self.engine.rows_of(info), 1)
            size = max(1, int(len(self.engine.all_months(info)) * PIECE_ROWS / all_rows))
        for start in range(0, len(months), size):
            piece = months[start:start + size]
            now = []
            for summary, some in wanted:
                mine = [month for month in some if month in piece]
                if mine and self.memory.summary(summary.id) is not None:
                    now.append((summary, mine))
            self.engine.saving = {"table": info.name, "summaries": len(wanted), "done": start, "months": len(months)}
            self._read_piece_for_many(info, now, piece)
        self.engine.saving = None

    def _read_piece_for_many(self, info, wanted, months):
        columns, head_key = self._columns_for(info, wanted)
        read = self.engine.changes.open_read(info)
        path = temp_file()
        db = self.memory.db.cursor()                    # a second connection: questions do not have to wait
        try:
            with self.source.reading() as postgres:
                seen = postgres.seen()
                postgres.to_file(f"SELECT {', '.join(sql for _, _, sql in columns)} FROM {info.place(self.source)}"
                                 f"{self.where(info, self.spans(months))}", path)
            file = self.memory.csv([(name, type_) for name, type_, _ in columns])
            db.execute(f"CREATE OR REPLACE TEMP TABLE _read AS SELECT * FROM {file}", [path])
            remove_file(path)
            for summary, some in wanted:
                db.execute("CREATE OR REPLACE TEMP TABLE _made AS "
                           + self._group_sql(info, summary, head_key, some if len(some) < len(months) else None))
                with self.memory.lock:
                    if read["broken"]:
                        raise Interrupted("the table was emptied or rebuilt while it was read")
                    if self.memory.summary(summary.id) is not None:
                        repair = self.engine.changes.repair(info, read["late"])
                        self.memory.save_made(summary, db, some, seen, repair)
        finally:
            self.engine.changes.close_read(read)
            db.close()
            remove_file(path)

    def _columns_for(self, info, wanted):
        """([(name, DuckDB type, SQL)] that all these summaries need together, the key of the heads if they are counted)."""
        def ref(column):
            return info.ref(column, self.source.name)
        dims, parts, count_heads = set(), set(), False
        for summary, _ in wanted:
            dims |= set(summary.dims)
            for measure in summary.measures:
                column = M.split(measure)[1]
                if column is None:
                    count_heads = True
                else:
                    parts.add(column)
        dims.discard(info.date)
        head_key = [d for d, _ in info.pairs if d not in dims] if count_heads else []

        columns = [("_day", "DATE", ref(info.date))]
        for name in sorted(dims) + head_key:
            columns.append((name, self.memory.type_of(info, name), ref(name)))
        for part in sorted(parts - dims - {info.date}):
            text = M.written(part, ref) if M.is_calculation(part) else ref(part)
            columns.append((part, M.type_of_part(info, part), text))
        return columns, head_key

    @staticmethod
    def _group_sql(info, summary, head_key, only_months):
        """Group the rows of _read for one summary."""
        def name(column):
            return "_day" if column == info.date else quote(column)
        month = f"COALESCE(date_trunc('month', _day)::DATE, {NO_DATE_SQL})"
        groups = [month] + [name(d) for d in summary.dims]
        sums = []
        for measure in summary.measures:
            kind, column = M.split(measure)
            if kind == "docs":
                key = ", ".join(quote(c) for c in head_key)
                if not head_key:
                    sums.append("1")
                elif len(head_key) == 1:
                    sums.append(f"COUNT(DISTINCT {key})")
                else:
                    sums.append(f"COUNT(DISTINCT ({key}))")
            elif kind == "sum":
                sums += [f"SUM({name(column)})", f"COUNT({name(column)})"]
            else:
                sums.append(f"{kind.upper()}({name(column)})")
        where = f" WHERE {month} IN ({date_list(only_months)})" if only_months else ""
        return f"SELECT {', '.join(groups + sums)}, COUNT(*) FROM _read{where} GROUP BY {', '.join(groups)}"
