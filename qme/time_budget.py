"""The time budget. Before a question runs, decide which extra columns fit in its time.

    "sales by city" takes 0.18 s, so it may take 0.38 s
    with the day it would take 0.31 s       -> the day is added
    with the product it would take 0.82 s   -> the product stays out
"""
import time
from dataclasses import dataclass, field


@dataclass
class Plan:
    dims: list
    measures: list
    alone: float            # seconds, the question by itself
    limit: float            # seconds, the most it may take
    predicted: float        # seconds, with the extra columns
    plain: list             # the smallest set of columns that answers the question
    plain_seconds: float    # seconds to read only those
    notes: list = field(default_factory=list)       # [(column, was it added?, seconds or None, the reason)]

    @property
    def fits(self):
        return self.predicted <= self.limit


class TimeBudget:
    def __init__(self, engine):
        self.engine, self.memory, self.source, self.settings = engine, engine.memory, engine.source, engine.settings

    def limit(self, alone):
        """20% more time, and never less than a moment that nobody feels."""
        return max(alone * (1 + self.settings.extra_time), alone + self.settings.least_extra_seconds)

    # ---------- facts about a table, from a small sample
    def look_at(self, info):
        """About how many rows the table has, and how many different values are in each column."""
        if info.distinct:
            return
        settings = self.settings
        columns = [c for c, kind in info.kinds.items() if kind != "other"]
        info.rows = self.source.row_estimate(info)
        known = self.source.different_values(info)
        info.percent = 100
        if info.rows * settings.sample_percent / 100 >= 2000:           # small tables are read whole
            # 1% of a very big table is still a lot, so there is a limit on the rows too
            info.percent = min(settings.sample_percent, round(100 * settings.sample_rows / info.rows, 6))
        if info.rows <= 0 or any(c not in known for c in columns):      # the database does not know: count in the sample
            known = self._count_different(info, columns)
        info.distinct = {c: max(1, known[c]) for c in columns}

    def _count_different(self, info, columns):
        counts = ", ".join(f"COUNT(DISTINCT {info.ref(c, self.source.name)})" for c in columns)
        rows, *different = self.source.look(f"SELECT COUNT(*), {counts} FROM {self.place(info)}")[0]
        info.rows = max(1, int(rows * 100 / info.percent))
        out = {}
        for column, number in zip(columns, different):
            # nearly every row of the sample is different: then the table has more values than the sample
            out[column] = int(number * 100 / info.percent) if number > 0.3 * rows else number
        return out

    def place(self, info):
        """The FROM part: a sample of the table."""
        return info.place(self.source, info.percent if info.percent < 100 else None)

    def groups(self, info, dims, days, all_days):
        """About how many rows a summary will have."""
        self.look_at(info)
        rows = info.rows * days / max(all_days, 1)
        groups = days if info.date in dims else max(1, days / 30)
        for dim in dims:
            if dim != info.date:
                groups *= info.distinct.get(dim, info.rows)
        return min(rows, groups)

    # ---------- how long will it take?
    def seconds(self, info, dims, measures, days, all_days):
        """To read the table for a summary."""
        def write(place):
            return self.engine.reader.summary_sql(info, dims, measures, None, place=place)
        shape = "+".join(sorted(dims)) + "|" + "+".join(sorted(measures))
        return self._time(info, "read", shape, days, all_days, write)

    def alone(self, question, days, all_days):
        """For the question itself, without QME. With its filter: "one seller" is much lighter than "by seller"."""
        if question.alone is not None:
            return question.alone
        info = question.table
        conditions = [part.sql(dialect="postgres") for part in question.filter]

        def write(place):
            return self.engine.reader.summary_sql(info, sorted(question.shown), sorted(question.measures), None,
                                                  place=place, by_month=question.by_month, conditions=conditions)
        return self._time(info, "question", question.work, days, all_days, write)

    def _time(self, info, kind, shape, days, all_days, write):
        """1. The time it really took before.  2. A try on the sample."""
        known = self.memory.known_time(info.key, kind, shape, days)
        if known is not None:
            return known
        if (kind, shape) not in info.tried:
            self.look_at(info)
            info.tried[kind, shape] = self.try_on_sample(info, write(self.place(info)), write(None))
        return info.tried[kind, shape] * days / max(all_days, 1)

    def try_on_sample(self, info, sample_sql, whole_sql):
        """Run it on the sample, and work out how long the whole table takes."""
        with self.source.reading() as db:
            db.seen()                       # now the connection is open, and the clock can start
            start = time.perf_counter()
            db.rows(sample_sql)
            seconds = (time.perf_counter() - start) * 100 / info.percent
        if info.percent < 100:              # the sample runs on one process, the whole table on several
            seconds /= self.source.workers(whole_sql)
        return seconds

    # ---------- the plan for a new summary
    def plan(self, question, days, all_days, started, candidates=()):
        """Start with the question's own columns, then try the candidates one by one."""
        info = question.table
        own = sorted(question.dims)
        measures = self.engine.useful_measures(question)
        alone = self.alone(question, days, all_days)
        limit = self.limit(alone)
        most_rows = self.engine.max_rows(info)
        notes = []

        # with the day or without it? The day is nearly free, and it answers many more questions
        choices = [own] if info.date in own else [[info.date] + own, own]
        choices = [dims for dims in choices if self.groups(info, dims, days, all_days) <= most_rows]
        if not choices:
            reason = "too many different values to keep"
            return Plan(own, measures, alone, limit, float("inf"), own, alone, [("+".join(own), False, None, reason)])
        dims, seconds = None, None
        for choice in choices:
            t = self.seconds(info, choice, measures, days, all_days)
            if seconds is None or t < seconds:
                dims, seconds = choice, t
            if t <= limit:
                break
        if info.date in dims and info.date not in own:
            notes.append((info.date, True, seconds, "added"))
        plain, plain_seconds = dims, seconds

        tries = 0
        for column in candidates:
            if column in dims or info.kinds.get(column, "other") == "other":
                continue
            different = info.distinct.get(column, info.rows)
            if different > self.settings.many_values:
                notes.append((column, False, None, f"about {different:,} different values"))
                continue
            size = self.groups(info, dims + [column], days, all_days)
            if size > most_rows:
                notes.append((column, False, None, f"the summary would have about {int(size):,} rows"))
                continue
            spent = time.perf_counter() - started
            if tries >= 5 or spent > 0.10 * alone + 0.5 * self.settings.least_extra_seconds:
                notes.append((column, False, None, "no time left to try it"))
                break
            tries += 1
            t = self.seconds(info, dims + [column], measures, days, all_days)
            if (time.perf_counter() - started) + t <= limit:
                dims, seconds = dims + [column], t
                notes.append((column, True, t, "added"))
            else:
                notes.append((column, False, t, "over the limit"))
        return Plan(dims, measures, alone, limit, seconds, plain, plain_seconds, notes)
