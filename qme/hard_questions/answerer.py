"""Answers a hard question with the summaries, and reads what is missing."""
from datetime import date, timedelta

from sqlglot import exp

from .. import measures as M
from ..errors import NotForMemory
from ..measures import quote
from ..memory import NO_DATE, NO_DATE_SQL, date_list, month_start, next_month
from ..postgres import SQL_TYPES
from ..simple_questions import MONTH
from ..table_reader import remove_file, temp_file
from .block import Cover, is_small, split_small, where_from
from .question_rewriter import QuestionRewriter
from .wishes import Wishes

FEW_ROWS = 4000                 # up to this many rows travel inside the question, more go to a temporary table
MOST_ROWS = 6_000_000           # more rows than this are not sent back to PostgreSQL


class HardQuestions:
    def __init__(self, engine):
        self.engine, self.memory, self.source = engine, engine.memory, engine.source
        self.wishes = Wishes(engine)
        self.readings = {}              # sql -> a Reading, or the reason why it is not for the memory
        self.days = {}                  # conditions on the date -> the days that they choose

    def take_apart(self, sql, tree):
        """What does the question need? The same question is not taken apart twice."""
        if sql not in self.readings:
            if len(self.readings) > 500:
                self.readings.clear()
            try:
                self.readings[sql] = QuestionRewriter(self.engine, tree).read()
            except NotForMemory as reason:
                self.readings[sql] = str(reason)
        reading = self.readings[sql]
        if isinstance(reading, str):
            raise NotForMemory(reading)
        return reading

    def answer(self, sql, tree, temps):
        """(rows, columns, where it came from, the summaries that were used). temps: our temporary summaries."""
        engine, came_from = self.engine, "memory"
        reading = self.take_apart(sql, tree)
        self._refuse_when_table_is_faster(sql)
        small = [s for block in reading.blocks for s in block.small]
        if engine.changes.following:
            new = engine.changes.list.watch(reading.others | {s.key for s in small})
            with self.memory.lock:
                engine.small.forget(new)
        for _ in range(6):
            files = []
            try:
                engine.small.load(small)
                with self.memory.lock:
                    engine.changes.apply()
                    if not engine.small.ready(small):
                        continue
                    self._check_extremes(reading)
                    place = engine.changes.place()
                    covers = [self.cover(block, temps) for block in reading.blocks]
                    is_complete = not any(cover.missing for cover in covers)
                    if is_complete:
                        shipped = [self.take_rows(cover, files) for cover in covers]
                        used = [number for cover in covers for number in cover.found if number not in temps]
                        self.memory.used(used, engine.seconds_alone(sql), engine.settings.max_age_days)
                if not is_complete:
                    came_from = self.read_missing(sql, covers, temps, came_from)
                    continue
                rows, columns, seen = self.source.run_with(reading.sql, shipped)
                # PostgreSQL read the small tables a moment later than the memory. Did one of them change in between?
                if engine.changes.following and reading.others & engine.changes.list.changed_since(place, seen):
                    continue
                return rows, columns, came_from, used
            finally:
                for path in files:
                    remove_file(path)
        raise NotForMemory("the tables keep changing too fast")

    def _refuse_when_table_is_faster(self, sql):
        table, memory = self.engine.time_of(sql, "hard"), self.engine.time_of(sql, "hard, from memory")
        if table is None or memory is None or not self.engine.settings.times_faster:
            return
        if memory > 1.1 * table:
            raise NotForMemory(f"the table is faster for this one: {table:.2f} s, the memory needs {memory:.2f} s")

    def _check_extremes(self, reading):
        """MAX and MIN need every group to know its biggest and smallest value."""
        tables = set()
        for block in reading.blocks:
            if any(M.split(m)[0] in ("max", "min") for m in block.measures):
                tables.add(block.info.key)
        if tables and not self.engine.changes.make_sure(tables, most=2000):
            raise NotForMemory("the biggest or smallest value of a group is gone, it is read again in a quiet moment")

    # ---------- which days does it need, and which summaries have them?
    def cover(self, block, temps):
        info = block.info
        first, last = self.engine.days_of(info)
        if first is None:
            raise NotForMemory("the table is empty")
        ready = []
        for summary in self.memory.summaries(info.key, temp=True):
            if summary.temp and summary.id not in temps:
                continue
            if self.fits(block, summary):
                ready.append((self.memory.size_rows(summary), summary, self.memory.months_of(summary.id)))
        ready.sort(key=lambda r: r[0])                  # the smallest one first

        cover = Cover(block, self.days_needed(block, first, last))
        for month, days in cover.days.items():
            month_is_enough = days is None and not block.day
            for _, summary, have in ready:
                if month in have and (month_is_enough or info.date in summary.dims):
                    cover.found.setdefault(summary.id, []).append(month)
                    break
            else:
                cover.missing.append(month)
        return cover

    @staticmethod
    def fits(block, summary):
        """Can this summary answer the block? Without looking at the months."""
        if not block.all_dims - {block.info.date} <= set(summary.dims):
            return False
        if "docs" in block.measures and set(summary.dims) & block.info.detail_columns != block.exact:
            return False
        return all(where_from(measure, summary) for measure in block.measures)

    def days_needed(self, block, first, last):
        """{month: None for the whole month, or the list of days}. PostgreSQL itself works out the conditions."""
        info = block.info
        if block.limits:                                # they move with the clock, so they are worked out every time
            return self._work_out_days(info, block.dates, first, last, block.limits)
        key = (tuple(block.dates), first, last, date.today(), info.date_can_be_null)
        if key not in self.days:
            if len(self.days) > 500:
                self.days.clear()
            self.days[key] = self._work_out_days(info, block.dates, first, last)
        return self.days[key]

    def _work_out_days(self, info, conditions, first, last, limits=()):
        out = {}
        if not conditions:
            month = month_start(first)
            while month <= last:
                out[month] = None
                month = next_month(month)
            if info.date_can_be_null:
                out[NO_DATE] = None
            return out

        # whole numbers, not a series of dates: with summer time a day can start at 1 o'clock
        number_of_days = (last - first).days
        days = f"SELECT DATE '{first}' + i AS d FROM generate_series(0, {number_of_days}) i"
        if info.date_can_be_null:
            days += " UNION ALL SELECT NULL"
        for start, end in limits:
            if self.source.look(f"SELECT 1 FROM ({days}) x WHERE ({start}) IS DISTINCT FROM ({end}) LIMIT 1"):
                raise NotForMemory("a limit cuts a day in two, and the memory keeps days")
        wanted = {day for (day,) in self.source.look(
            f"SELECT d FROM ({days}) x WHERE {' AND '.join(f'({condition})' for condition in conditions)}")}
        if not wanted:
            raise NotForMemory("no day of the table fits the question")
        if None in wanted:
            out[NO_DATE] = None                         # the rows without a date count too
        in_month = {}                                   # month -> how many days of it are in the table
        for i in range(number_of_days + 1):
            day = first + timedelta(days=i)
            month = month_start(day)
            in_month[month] = in_month.get(month, 0) + 1
            if day in wanted:
                out.setdefault(month, []).append(day)
        return {month: None if days is None or len(days) == in_month[month] else days for month, days in out.items()}

    # ---------- the rows of the memory that go back to PostgreSQL
    def take_rows(self, cover, files):
        """(rows or the path of a file, [(name, type)]).

        Three steps: 1. the rows of the summaries  2. the small tables beside them, and the groups
        3. the final columns. Here the different values are counted.
        """
        block, info = cover.block, cover.block.info
        summaries = {number: self.memory.summary(number) for number in cover.found}
        level = sorted((block.dims | block.single) - {info.date})       # one row for each of these groups
        from_dims = set()                                               # MAX(date) can come from the column date itself
        for measure in block.measures:
            for summary in summaries.values():
                how, column = where_from(measure, summary)
                if how == "dim":
                    from_dims.add(column)
        extra = sorted(from_dims - set(level) - set(block.counted))
        needs_day = block.day or info.date in from_dims

        names = set(level + block.counted + extra) | block.joined
        columns = sorted(name for name in names if not is_small(name) and name != info.date)
        parts = []
        for number, months in cover.found.items():
            parts.append(self._summary_sql(cover, summaries[number], months, columns, needs_day))

        if block.shows_date:
            level.append(info.date)
        fine = list(dict.fromkeys(level + block.counted + extra))       # the groups of step 2
        short = {name: f"g{i}" for i, name in enumerate(fine)}
        grouped = self._group_sql(block, parts, fine, short)
        final, types = self._final_sql(block, grouped, level, short)
        return self._send(final, types, [short[name] for name in block.single], files)

    def _summary_sql(self, cover, summary, months, columns, needs_day):
        """Step 1. v0, n0 are the value and the count of the first measure, v1, n1 of the second one ..."""
        block, date_column = cover.block, cover.block.info.date
        some_days = {m: cover.days[m] for m in months if cover.days[m] is not None}
        whole_months = [m for m in months if m not in some_days]

        day = f"NULLIF({MONTH}, {NO_DATE_SQL})"
        if needs_day and date_column in summary.dims:
            day = quote(date_column)
        elif some_days:                                 # only some days of a month count: show the first of them
            whens = " ".join(f"WHEN {MONTH} = DATE '{m}' THEN DATE '{days[0]}'" for m, days in some_days.items())
            day = f"CASE {whens} ELSE {day} END"

        shown = [quote(column) for column in columns]
        for i, measure in enumerate(block.measures):
            value, count = self._value_and_count(block.info, measure, summary, day)
            shown += [f"{value} AS v{i}", f"{count} AS n{i}"]
        shown += [f"{day} AS _day", "_cnt"]

        when = []
        if whole_months:
            when.append(f"{MONTH} IN ({date_list(whole_months)})")
        if some_days:
            when.append(f"{quote(date_column)} IN ({date_list(d for days in some_days.values() for d in days)})")
        where = ["(" + " OR ".join(when) + ")"]
        for condition in block.filters:
            if not about_small_table(condition):
                where.append(f"({condition.sql(dialect='duckdb')})")
        return f"SELECT {', '.join(shown)} FROM {summary.data} WHERE {' AND '.join(where)}"

    @staticmethod
    def _value_and_count(info, measure, summary, day):
        how, source = where_from(measure, summary)
        kind = M.split(measure)[0]
        if how == "dim":
            if kind == "count":
                return "NULL::INTEGER", f"CASE WHEN {quote(source)} IS NOT NULL THEN _cnt ELSE 0 END"
            return (day if source == info.date else quote(source)), "0"
        names = [quote(name) for name, _ in M.store_columns(info, source)]
        if kind == "count":
            return "NULL::INTEGER", names[-1]
        return names[0], names[1] if len(names) > 1 else "0"

    def _group_sql(self, block, parts, fine, short):
        """Step 2. r is the rows of step 1, the others are copies of small tables."""
        date_column = block.info.date

        def spot(name):
            if name == date_column:
                return "_day"
            if is_small(name):
                alias, column = split_small(name)
                return f"{quote(alias)}.{quote(column)}"
            return "r." + quote(name)

        joins = ""
        for small in block.small:
            on = []
            for column, other, text in small.on:
                value = spot(other) if other is not None else "'" + text.replace("'", "''") + "'"
                on.append(f"{quote(small.alias)}.{quote(column)} = {value}")
            joins += (f" {'LEFT ' if small.left else ''}JOIN {self.engine.small.table(small)} AS {quote(small.alias)} "
                      f"ON {' AND '.join(on)}")

        shown = [f"{spot(name)} AS {short[name]}" for name in fine]
        for i, measure in enumerate(block.measures):
            shown += [f"{function_of(measure)}(v{i}) AS v{i}", f"SUM(n{i}) AS n{i}"]
        shown.append("SUM(_cnt) AS _cnt")
        where = [small_condition_sql(c) for c in block.filters if about_small_table(c)]
        where = f" WHERE {' AND '.join(where)}" if where else ""
        group_by = f" GROUP BY {', '.join(spot(name) for name in fine)}" if fine else ""
        return f"SELECT {', '.join(shown)} FROM ({' UNION ALL '.join(parts)}) r{joins}{where}{group_by} HAVING SUM(_cnt) <> 0"

    def _final_sql(self, block, grouped, level, short):
        """Step 3. Returns (the SQL, [(name, type)] of its columns)."""
        info = block.info
        shown = [short[name] for name in level]
        types = [(block.sent_name(name), self._type_of(block, name)) for name in level]
        for i, measure in enumerate(block.measures):
            kind, column = M.split(measure)
            if kind == "docs":
                shown.append(f"SUM(v{i})")
                types.append((f"_s{i}", "bigint"))
            elif kind in ("max", "min"):
                shown.append(f"{function_of(measure)}(v{i})")
                types.append((f"_s{i}", self.source.type_of_kind(info, column)))
            elif kind == "count":
                shown.append("NULL")
                types.append((f"_s{i}", "bigint"))
            else:
                shown.append(f"CASE WHEN SUM(n{i}) > 0 THEN SUM(v{i}) END")
                is_exact_type = M.is_calculation(column) or column in info.wide or M.kind_of(info, column)[0] == "decimal"
                types.append((f"_s{i}", "numeric" if is_exact_type else "bigint"))
            shown.append(f"SUM(n{i})")
            types.append((f"_n{i}", "bigint"))
        for i, name in enumerate(block.counted):
            shown.append(f"COUNT(DISTINCT {short[name]})")
            types.append((f"_d{i}", "bigint"))
        shown.append("SUM(_cnt)::BIGINT")
        types.append(("_cnt", "bigint"))
        groups = f" GROUP BY {', '.join(short[name] for name in level)}" if level else " HAVING COUNT(*) > 0"
        return f"SELECT {', '.join(shown)} FROM ({grouped}){groups}", types

    def _type_of(self, block, name):
        if is_small(name):
            return SQL_TYPES[block.kind(name)]
        return self.source.type_of_kind(block.info, name)

    def _send(self, sql, types, single, files):
        with self.memory.lock:
            self.memory.db.execute(f"CREATE OR REPLACE TEMP TABLE _taken AS {sql}")
            for column in single:
                if self.memory.rows(f"SELECT COUNT(DISTINCT {column}) FROM _taken")[0][0] > 1:
                    raise NotForMemory("a part of the key has more than one value")
            number_of_rows = self.memory.rows("SELECT COUNT(*) FROM _taken")[0][0]
            if number_of_rows > MOST_ROWS:
                raise NotForMemory(f"{number_of_rows:,} rows would go back to PostgreSQL")
            if number_of_rows <= FEW_ROWS:
                return self.memory.rows("SELECT * FROM _taken"), types
            path = temp_file()
            files.append(path)
            self.memory.db.execute(f"COPY _taken TO '{path}' (FORMAT csv, HEADER false, FORCE_QUOTE *)")
            return path, types

    # ---------- something is not in the memory yet
    def read_missing(self, sql, covers, temps, came_from):
        """Read it now, if that does not take longer than the question itself. If it does, a quiet moment reads it."""
        engine = self.engine
        jobs = [self._job_for(cover, sql) for cover in covers if cover.missing]
        alone = engine.time_of(sql, "hard")
        if alone is None:
            self._leave_for_later(jobs)
            raise NotForMemory("first time: a quiet moment will make a summary")

        # is it as fast as asking the table? PostgreSQL tells us the work, earlier questions tell us how long it takes
        work, rows = 0.0, 0
        for job in jobs:
            cost, found = self.source.cost(engine.reader.summary_sql(job["info"], job["dims"], job["measures"], job["spans"]))
            work, rows = work + cost, rows + found
        predicted = work * (engine.pace or 1e-5) + rows * 1.2e-5 + 0.1
        if predicted > engine.budget.limit(alone):
            self._leave_for_later(jobs)
            raise NotForMemory(f"a quiet moment will make the summary ({predicted:.1f} s)")

        for job in jobs:
            self._do(job, temps)
        if came_from == "both" or any(cover.found for cover in covers):
            return "both"
        return "table"

    def _leave_for_later(self, jobs):
        """A summary that only misses some months gets them in a quiet moment. The others are wishes already."""
        for job in jobs:
            if job["summary"] is not None:
                self.memory.read_later(job["summary"], job["months"])

    def _job_for(self, cover, sql):
        """What has to be read for this block? {"info", "dims", "measures", "months", "spans", "days", "summary"}."""
        engine, block, info = self.engine, cover.block, cover.block.info
        self.wishes.check_not_refused(block, engine.time_of(sql, "hard") or 0)
        some_days = {m: cover.days[m] for m in cover.missing if cover.days[m] is not None}
        near = None                                     # a summary that could answer, but does not have these months
        for summary in self.memory.summaries(info.key):
            if self.fits(block, summary) and self.memory.months_of(summary.id):
                near = summary
                break

        job = {"info": info, "measures": list(block.measures), "months": cover.missing, "days": None, "summary": None,
               "spans": engine.reader.spans(cover.missing)}
        if near is not None and cover.found and len(some_days) == len(cover.missing):
            # only the edges are missing: some days of a month. They are read for this question and not kept
            self.wishes.add(cover, sql)
            job |= {"dims": sorted(block.all_dims | {info.date}), "days": some_days, "spans": engine.reader.day_spans(some_days)}
        elif near is not None and (info.date in near.dims or not (block.day or some_days)):
            job |= {"dims": near.dims, "measures": near.measures, "summary": near}
        else:
            self.wishes.add(cover, sql)
            job["dims"] = sorted(block.all_dims | ({info.date} if some_days else set()))
            if near is not None:
                self.memory.read_later(near, cover.missing)
        return job

    def _do(self, job, temps):
        info, months, is_temp = job["info"], job["months"], job["days"] is not None
        summary = job["summary"] or self.memory.new_summary(info, job["dims"], job["measures"], temp=is_temp)
        if is_temp:
            temps.append(summary.id)
        try:
            self.engine.reader.read(info, summary, months, predicted=0, only_days=job["days"])
        except BaseException:
            with self.memory.lock:
                if self.memory.summary(summary.id) and not self.memory.months_of(summary.id):
                    self.memory.drop(summary.id)
            raise
        if not is_temp and job["summary"] is None:      # the other months come in a quiet moment
            self.memory.read_later(summary, [m for m in self.engine.all_months(info) if m not in months])


# ---------- small helpers
def function_of(measure):
    return {"max": "MAX", "min": "MIN"}.get(M.split(measure)[0], "SUM")


def about_small_table(condition):
    return any(is_small(column.name) for column in condition.find_all(exp.Column))


def small_condition_sql(condition):
    """'@c.country' = 'EG' -> ("c"."country" = 'EG')."""
    condition = condition.copy()
    for column in list(condition.find_all(exp.Column)):
        alias, name = split_small(column.name)
        column.replace(exp.column(name, table=alias, quoted=True))
    return f"({condition.sql(dialect='duckdb')})"
