"""The data changed. Add what was added and take away what was deleted, without reading the table again.

There is a list of every change, and before each answer we read it. PostgreSQL's own log can be that list
(list_from_log.py). When it is not allowed to, small triggers write the list (list_from_triggers.py):

    a new sale of 100 in Cairo      -> the summary "sales by city" gets +100 for Cairo
    a deleted sale of 40 in Giza    -> it gets -40 for Giza
"""
import time

from . import measures as M
from .list_from_log import ListFromLog
from .list_from_triggers import ListFromTriggers
from .memory import NO_DATE_SQL, month_start, turned
from .postgres import SQL_TYPES
from .tables import TOO_MANY_KEYS


class Changes:
    def __init__(self, engine):
        self.engine, self.memory, self.source = engine, engine.memory, engine.source
        self.list = None                # where we read the changes
        self.running = []               # reads that are going on right now
        self.following = False
        self.last_change = None         # when we saw a change the last time
        self.seconds_per_mb = 0.05      # how long the list takes to read. It is measured again and again
        self.passed_by = 0              # questions that did not wait for the list

    def begin(self, follow):
        """follow: True, "log" or "triggers". True takes the log, and the triggers when the log cannot be used."""
        if follow:
            infos, ways = list(self.engine.tables.values()), self.ways()
            names = list(ways) if follow is True else [follow]
            reasons = {name: ways[name].why_not(infos) for name in names}
            works = [name for name in names if reasons[name] is None]
            if not works:
                raise RuntimeError("cannot follow the changes: " + "; ".join(f"{n}: {reasons[n]}" for n in names))
            self.list = ways.pop(works[0])
            self.stop(ways)                         # an earlier session may have used the other way
            self._marks(infos, tries=20)
        self.following = bool(follow)

    def ways(self):
        return {"log": ListFromLog(self.source), "triggers": ListFromTriggers(self.source)}

    def left_behind(self):
        """Is there still a list from an earlier session? It grows, and nobody reads it."""
        return any(way.exists() for way in self.ways().values())

    def stop(self, ways=None):
        for way in (ways or self.ways()).values():
            if way.exists():
                way.drop()

    def _marks(self, infos, tries=1):
        """{table: its mark}. A table that is new, or was made again, gets what it needs to be followed."""
        marks = self.source.marks(infos, self.list.READY)
        new = [info for info in infos if not self.list.is_ready(marks[info.key][1])]
        if new:
            self.list.prepare(new, tries)
            marks = self.source.marks(infos, self.list.READY)
        return {table: ":".join(mark) for table, mark in marks.items()}

    def too_many_waiting(self, seconds_alone):
        """A big load came in, and reading all of it would keep this question waiting. Then the table answers, and a
        quiet moment reads the changes. When no quiet moment comes, the fourth question does it."""
        if not self.following:
            return False
        predicted = self.list.waiting_mb() * self.seconds_per_mb
        if predicted <= max(1.0, 0.5 * (seconds_alone or 0)) or self.passed_by >= 3:
            return False
        self.passed_by += 1
        return True

    # ---------- called before every answer, with the memory's lock held
    def apply(self):
        """Bring the memory up to date."""
        if not self.following:
            self._throw_away_old()
            return
        start, waiting = time.perf_counter(), self.list.waiting_mb()
        self._apply()
        self.passed_by = 0
        if waiting > 5:
            measured = (time.perf_counter() - start) / waiting
            self.seconds_per_mb = 0.5 * self.seconds_per_mb + 0.5 * measured

    def _apply(self):
        infos = list(self.engine.tables.values())
        marks, place = self._marks(infos), self.place()
        if place is None:
            self._start_again()
            return
        known = dict(self.memory.rows("SELECT tbl, mark FROM state"))
        for info in infos:
            if known.get(info.key) != marks[info.key]:      # new to us, or emptied, or its columns changed
                self._register(info, marks[info.key])

        got = self.list.read(infos, place)
        if got is None:                                     # a very big load, or it is not our list any more
            self._start_again()
            return
        self.engine.small.forget(self.list.others_changed)
        found, last, forget = got
        if last == place:
            self.list.nothing_new()
            return

        self.last_change = time.time()
        self.memory.db.execute("BEGIN")
        try:
            for table in self._add([c for c in found if c["table"] not in forget], last):
                self._drop_table(table)
            for table in forget:                            # it was emptied: begin again with this table
                self._register(self.engine.table_by_key(table), known.get(table))
            self.memory.rows("UPDATE list_place SET last = ?", [last])
            self.memory.db.execute("COMMIT")
        except BaseException:
            self.memory.db.execute("ROLLBACK")
            raise
        # only now: if the program dies before this line, nothing is counted twice
        self.list.forget()

    def place(self):
        """How far we have read the list of changes."""
        found = self.memory.rows("SELECT last FROM list_place")
        return found[0][0] if found else None

    def _add(self, found, last):
        """Add the changes to all summaries. Returns the tables whose summaries cannot be repaired."""
        broken = set()
        for read in self.running:
            read["late"] += found
        for info in self.engine.tables.values():
            mine = [c for c in found if c["table"] == info.key]
            if not mine:
                continue
            self._stretch_dates(info, mine, info.key, info.date)
            for summary in self.memory.summaries(info.key, temp=True):
                if self.memory.add_changes(info, summary, mine, self.source.already_seen):
                    continue
                if summary.temp:
                    self.memory.drop(summary.id)
                else:
                    broken.add(info.key)

        for joined in list(self.engine.joined_tables.values()):
            mine = [c for c in found if c["table"] in (joined.detail.key, joined.head.key)]
            if not mine:
                continue
            side, column = joined.by
            date_table = joined.head if side == "head" else joined.detail
            self._stretch_dates(joined, mine, date_table.key, column)
            summaries = self.memory.summaries(joined.key, temp=True)
            if summaries and not self._add_to_joined(joined, summaries, mine, last):
                broken.add(joined.key)
        return broken

    def _stretch_dates(self, info, changes, table, column):
        """New rows may be earlier or later than everything we had."""
        days = [c["row"][column] for c in changes if c["table"] == table and c["sign"] > 0 and c["row"].get(column)]
        if days:
            self.memory.rows("UPDATE state SET first_day = LEAST(first_day, ?), last_day = GREATEST(last_day, ?) "
                             "WHERE tbl = ?", [min(days), max(days), info.key])

    # ---------- two joined tables
    def _add_to_joined(self, joined, summaries, changes, last, only=None):
        """The same for heads joined with their lines. False: too many keys changed."""
        keys = joined.touched(changes)
        if len(keys) > TOO_MANY_KEYS:
            return False
        if not keys:
            return True
        with self.source.reading() as db:
            moment = db.seen()
            now = joined.rows_now(db, self.source, keys)

        # changes that came after `last`, but that are already in the rows we just read
        got = self.list.read([joined.detail, joined.head], last, only_look=True)
        if got is None or got[2]:
            return False
        extra = [c for c in got[0] if self.source.already_seen(c, moment)]

        # months that were read at different moments need different changes
        months_by_moment = {}                       # moment -> {summary id: its months}
        for summary in summaries:
            for month, seen in self.memory.months_of(summary.id).items():
                if only is None or month in only:
                    months_by_moment.setdefault(seen, {}).setdefault(summary.id, set()).add(month)
        for seen, months_of in months_by_moment.items():
            after = joined.before(now, [c for c in extra if not self.source.already_seen(c, seen)])
            before = joined.before(after, [c for c in changes if not self.source.already_seen(c, seen)])
            for summary in summaries:
                if summary.id in months_of:
                    lines = self._difference(joined, summary, before, after, keys, months_of[summary.id])
                    self.memory.add_lines(joined, summary, lines)
        return True

    @staticmethod
    def _difference(joined, summary, before, after, keys, months):
        """The rows that leave and the rows that come: [(month, row, how many times, heads that come or go)]."""
        out = []
        for key in keys:
            old, new = joined.joined(before, key), joined.joined(after, key)
            if old == new:
                continue
            lines = []
            heads = {}                              # group -> +1: the head comes, -1: it goes, 0: it stays
            for rows, sign in ((old, -1), (new, +1)):
                groups_here = set()
                for row, times in rows:
                    month = month_start(row.get(joined.date))
                    if month not in months:
                        continue
                    group = (month, *(row.get(d) for d in summary.dims))
                    lines.append((group, month, row, sign * times))
                    if group not in groups_here:
                        groups_here.add(group)
                        heads[group] = heads.get(group, 0) + sign
            for group, month, row, times in lines:
                out.append((month, row, times, heads.pop(group, 0)))        # said once for each group
        return out

    # ---------- groups that lost their biggest or smallest value
    def make_sure(self, tables=None, most=100_000):
        """Read these groups again, and only them. With the memory's lock held, after apply().

        False: some are left. Then a question with MAX or MIN has to go to the table.
        """
        all_fine = True
        for number, key in self.memory.rows("SELECT DISTINCT id, tbl FROM unsure JOIN summaries USING (id)"):
            if tables is not None and key not in tables:
                continue
            summary, groups = self.memory.summary(number), self.memory.unsure_groups(number)
            info = self.engine.table_by_key(key)
            # PostgreSQL can only look for values that are there, so one column needs a value in every group
            full = [i for i in range(len(summary.dims)) if all(group[i] is not None for _, group in groups)]
            if info is None or self.place() is None or not full or len(groups) > most:
                if tables is None:                  # a quiet moment: read the whole months again
                    self.memory.forget_months(summary, sorted({month for month, _ in groups}))
                all_fine = False
                continue
            rows = self._read_extremes(info, summary, groups, full)
            if rows is None:
                all_fine = False                    # somebody wrote in between. The next question tries again
            else:
                self.memory.set_extremes(info, summary, groups, rows)
        return all_fine

    def _read_extremes(self, info, summary, groups, full):
        """MAX and MIN of these groups, as the table has them now. None: the table changed while we were reading."""
        def ref(column):
            return info.ref(column, self.source.name)
        wanted = [m for m in summary.measures if M.split(m)[0] in ("max", "min")]
        extremes = [text for m in wanted for text in M.sql(info, m, ref)]
        columns = [f"COALESCE({self.source.month_of(ref(info.date))}, {NO_DATE_SQL})"] + [ref(d) for d in summary.dims]
        types = ["date"] + [SQL_TYPES[info.kinds[d]] for d in summary.dims]
        given = ", ".join(f"unnest(%s::text[])::{t} AS g{i}" for i, t in enumerate(types))
        on = []
        for i, column in enumerate(columns):
            has_values = i == 0 or i - 1 in full
            on.append(f"{column} {'=' if has_values else 'IS NOT DISTINCT FROM'} u.g{i}")
        months = sorted({month for month, _ in groups})
        sql = (f"SELECT {', '.join(columns + extremes)} FROM {info.place(self.source)} "
               f"JOIN (SELECT {given}) u ON {' AND '.join(on)}"
               f"{self.engine.reader.where(info, self.engine.reader.spans(months))} GROUP BY {', '.join(columns)}")
        with self.source.reading() as db:
            moment = db.seen()
            rows = db.rows(sql, turned([[str(month)] + group for month, group in groups]))

        got = self.list.read(list(self.engine.tables.values()), self.place(), only_look=True)
        mine = {part.key for part in info.parts}
        if got is None or got[2]:
            return None
        if any(c["table"] in mine and self.source.already_seen(c, moment) for c in got[0]):
            return None
        return rows

    # ---------- starting again
    def _start_again(self):
        infos = list(self.engine.tables.values())
        self.engine.small.forget(None)
        place = self.list.start()
        known = {table for (table,) in self.memory.rows("SELECT tbl FROM state")}
        for table in known | {info.key for info in infos}:
            self._drop_table(table)
        self.memory.rows("DELETE FROM list_place")
        self.memory.rows("INSERT INTO list_place VALUES (?)", [place])
        marks = self._marks(infos)
        for info in infos:
            self._register(info, marks[info.key])

    def _register(self, info, mark):
        """Begin with an empty memory for this table."""
        info = self.engine.refresh(info)
        self._drop_table(info.key)
        first, last = self.source.date_range(info)
        self.memory.rows("INSERT OR REPLACE INTO state VALUES (?, ?, ?, ?, ?)", [info.key, mark, first, last, time.time()])
        self.engine.hard.readings.clear()
        for joined in list(self.engine.joined_tables.values()):     # what was joined with it begins again too
            if info.key in (joined.detail.key, joined.head.key):
                self._drop_table(joined.key)
                self.engine.renew(joined)

    def _drop_table(self, table):
        for read in self.running:
            if read["table"] == table:
                read["broken"] = True
        for summary in self.memory.summaries(table, temp=True):
            self.memory.drop(summary.id)

    def _throw_away_old(self):
        """PostgreSQL keeps no list of changes for us: a summary lives for a day, then it is made again.
        What was made while we followed the changes goes too, because nobody tells us any more when it gets old."""
        clock = f"clock {self.memory.zone}"
        known = {table: (mark, made) for table, mark, made in self.memory.rows("SELECT tbl, mark, made FROM state")}
        for info in list(self.engine.tables.values()):
            mark, made = known.get(info.key, (None, 0))
            if mark != clock or (time.time() - made) / 60 > self.engine.settings.max_minutes_without_log:
                self._register(info, clock)

    # ---------- a read that takes a while must not miss what changes meanwhile
    def open_read(self, info):
        read = {"table": info.key, "late": [], "broken": False}
        with self.memory.lock:
            self.running.append(read)
        return read

    def close_read(self, read):
        with self.memory.lock:
            self.running = [r for r in self.running if r is not read]

    def repair(self, info, late):
        """A function for memory.save_months(): it adds the changes that arrived while the months were read."""
        if len(info.parts) == 1:
            def add(summary, months):
                return self.memory.add_changes(info, summary, late, self.source.already_seen, only=months)
            return add

        mine = [c for c in late if c["table"] in (info.detail.key, info.head.key)]

        def add_joined(summary, months):
            if not mine:
                return True
            place = self.place()
            return place is not None and self._add_to_joined(info, [summary], mine, place, months)
        return add_joined
