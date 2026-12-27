"""Shared reads. Several people ask at the same moment: read the table once for all of them, if that fits in the time.

    agent 1: sales by city  |  agent 2: sales by product  |  agent 3: sales by seller
    -> one read of the table, three answers

When one of them asks for something heavy, they are split again, so that nobody waits for somebody else.
"""
import threading
import time

from .table_reader import remove_file, temp_file


class Room:
    """Heavy questions about one table wait here for a moment."""

    def __init__(self):
        self.members = []               # [(question, its missing months)]
        self.temps = []                 # temporary summaries that all members may use
        self.done = threading.Event()
        self.split = False              # it does not pay to read together: everybody reads alone
        self.plan = ""                  # what was decided, in words


class Together:
    """Several questions seen as one question with all their columns."""

    def __init__(self, info, questions, alone):
        self.table, self.alone = info, alone
        self.dims = set().union(*(q.dims for q in questions))
        self.measures = set().union(*(q.measures for q in questions))
        self.by_month = any(q.by_month for q in questions)
        self.shape = self.work = "+".join(sorted(self.dims)) + "|" + "+".join(sorted(self.measures))


class SharedReads:
    def __init__(self, engine):
        self.engine, self.source = engine, engine.source
        self.rooms = {}                 # table -> the room that is open now
        self.lock = threading.Lock()

    def enter(self, question, missing, alone):
        """Returns (room, am I the one who reads?)."""
        table = question.table.key
        with self.lock:
            room = self.rooms.get(table)
            first = room is None
            if first:
                room = self.rooms[table] = Room()
            room.members.append((question, missing))
        if first:
            if self.engine.asking > 1:          # somebody else is asking right now, maybe about the same table
                # never wait longer than half of the extra time that this question may take
                extra = self.engine.budget.limit(alone) - alone
                time.sleep(min(self.engine.settings.wait_seconds, extra / 2))
            with self.lock:
                del self.rooms[table]
        return room, first

    def read_for(self, room):
        """The first one in the room reads for everybody."""
        started = time.perf_counter()
        most_months = max((set(missing) for _, missing in room.members), key=len)
        members = [(q, missing) for q, missing in room.members if set(missing) == most_months]
        questions, months = [q for q, _ in members], members[0][1]
        if len({q.shape for q in questions}) < 2:
            room.plan = "the same question: one read"
            self.engine.fill(questions[0], months, room.temps, started)
            return

        budget, info = self.engine.budget, questions[0].table
        asked = sum(days for days, _ in months.values())
        all_days = self.engine.all_days(info)
        slowest = max(budget.alone(q, asked, all_days) for q in questions)
        limit = budget.limit(slowest)           # nobody should wait much longer than the slowest one alone

        # plan 1: one summary that answers all of them
        together = Together(info, questions, slowest)
        plan = budget.plan(together, asked, all_days, started, self.engine.picker.candidates(together))
        plan.limit = limit
        if plan.fits:
            room.plan = "one summary for all"
            self.engine.fill(together, months, room.temps, started, plan)
            return

        # plan 2: one read, and a small result for each
        sets = self._sets(info, questions, asked, all_days)
        measures = sorted(together.measures)
        if self._time_of_sets(info, sets, measures, asked, all_days) <= limit:
            room.plan = "one read, a result for each"
            self._read_sets(info, sets, measures, list(months), room)
            return

        # plan 3: each one alone
        room.plan = "each one alone"
        room.split = True

    # ---------- plan 2 uses GROUPING SETS: several groupings in one read
    def _sets(self, info, questions, asked, all_days):
        """One set for every different grouping: {"dims", "month": keep the month?, "keep": good for later questions?}."""
        sets = {}
        for question in questions:
            one = sets.setdefault(frozenset(question.dims), {"dims": sorted(question.dims), "month": False})
            one["month"] = one["month"] or question.by_month
        for one in sets.values():
            rows = self.engine.budget.groups(info, one["dims"], asked, all_days)
            one["keep"] = rows <= self.engine.max_rows(info)
            one["month"] = one["month"] or one["keep"]
        return list(sets.values())

    def _sets_sql(self, info, sets, measures, spans, place=None):
        """(the SQL, the columns that are in it)."""
        def name(column):
            return info.ref(column, self.source.name)
        dims = sorted({d for one in sets for d in one["dims"]})
        month = self.source.month_of(name(info.date))
        groups = []
        for one in sets:
            columns = ([month] if one["month"] else []) + [name(d) for d in one["dims"]]
            groups.append("(" + ", ".join(columns) + ")")
        shown = [month if any(one["month"] for one in sets) else "NULL"]
        shown += [name(d) for d in dims]
        shown += [text for m in measures for text in self.engine.reader.sums_of(info, m)] + ["COUNT(*)"]
        shown += [f"GROUPING({name(d)})" for d in dims]         # 1: this line does not group by that column
        shown = [f"{text} AS k{i}" for i, text in enumerate(shown)]
        sql = (f"SELECT {', '.join(shown)} FROM {place or self.source.table(info)}{self.engine.reader.where(info, spans)} "
               f"GROUP BY GROUPING SETS ({', '.join(groups)})")
        return sql, dims

    def _time_of_sets(self, info, sets, measures, days, all_days):
        budget = self.engine.budget
        sample, _ = self._sets_sql(info, sets, measures, None, budget.place(info))
        whole, _ = self._sets_sql(info, sets, measures, None)
        seconds = budget.try_on_sample(info, f"SELECT COUNT(*) FROM ({sample}) q", whole)
        return seconds * days / max(all_days, 1)

    def _read_sets(self, info, sets, measures, months, room):
        engine, memory = self.engine, self.engine.memory
        read = engine.changes.open_read(info)
        path = temp_file()
        try:
            with self.source.reading() as db:
                seen = db.seen()
                sql, dims = self._sets_sql(info, sets, measures, engine.reader.spans(months))
                db.to_file(sql, path)
            with memory.lock:
                if read["broken"]:
                    return
                made = []
                for one in sets:
                    made.append(memory.new_summary(info, one["dims"], measures, temp=not one["keep"], whole=not one["month"]))
                room.temps += [summary.id for summary in made if summary.temp]
                memory.save_sets(info, made, dims, measures, path, months, seen, read["late"], self.source.already_seen)
        finally:
            engine.changes.close_read(read)
            remove_file(path)
