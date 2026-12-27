"""The engine: takes a question, looks in the memory, and goes to PostgreSQL only for what is missing.

    ask()
     |-- a simple question (one table, sums)?    _answer_simple()   the time budget may add columns to it
     |-- a hard one (JOIN, AVG, windows ...)?    hard_questions/    a quiet moment makes the summaries for it
     |-- not for the memory?                     PostgreSQL answers the question as it is
"""
import atexit
import json
import re
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass, field

from .changes import Changes
from .cleaner import Cleaner
from .column_picker import ColumnPicker
from .dictionary import Dictionary
from .errors import Interrupted, NotForMemory
from .hard_questions import HardQuestions
from .history import History
from .memory import NO_DATE, Memory, next_month
from .settings import Settings
from .shared_reads import SharedReads
from .simple_questions import only_select, read_question
from .small_tables import SmallTables
from .table_reader import TableReader
from .tables import JoinedTables
from .terminal import something_typed
from .time_budget import Plan, TimeBudget


@dataclass
class Answer:
    rows: list
    columns: list
    came_from: str                  # memory, table, or both
    seconds: float
    why: str = ""                   # why it did not come from the memory
    alone: float = None             # seconds that PostgreSQL alone needs, when we know it
    summaries: list = field(default_factory=list)       # the summaries that answered
    plan: object = field(default=None, repr=False)      # what the time budget decided


class Engine:
    def __init__(self, source, tables, settings=None, ai=None, follow_changes=False):
        """tables: {"sales": "sale_date"} means the table sales with its date column."""
        self.source, self.settings = source, settings or Settings()
        if follow_changes and source.why_not_follow():
            raise RuntimeError(f"cannot follow the changes: {source.why_not_follow()}")
        self.tables = {}
        for table, date_column in tables.items():
            info = source.table_info(table, date_column)
            self.tables[info.name] = info
        if self.settings.memory_mb is None:
            self.settings.memory_mb = max(200, 0.3 * source.size_mb(self.tables.values()))
        self.memory = Memory(self.settings.memory_file, source.zone())
        self.joined_tables = {}         # two big tables that some question joined, see tables.py
        self._catalog = {}              # (schema, name) -> the columns and the key of any table

        self.reader, self.budget, self.picker = TableReader(self), TimeBudget(self), ColumnPicker(self)
        self.shared, self.changes, self.small = SharedReads(self), Changes(self), SmallTables(self)
        self.hard, self.cleaner = HardQuestions(self), Cleaner(self)
        self.dictionary, self.history = Dictionary(self, ai), History(self)
        self._load_joined_tables()

        self.asking = 0                 # questions that are being answered right now
        self.asked = 0                  # questions that were answered since the start
        self.last_asked = time.time()
        self.saving = None              # what is being read in the background right now
        self.last_problem = None        # the last error inside the memory. The user got an answer anyway
        self._counter_lock, self._users_of_temp = threading.Lock(), {}
        self.background = self.dashboard = None
        self._closed = False
        atexit.register(self.close)     # when Python ends, everything of ours ends too

        self.changes.begin(follow_changes)
        self._get_to_know_tables()

    def _load_joined_tables(self):
        for detail, head, pairs, side, column in self.memory.rows("SELECT detail, head, pairs, side, col FROM views"):
            if detail in self.tables and head in self.tables:
                joined = JoinedTables(self.tables[detail], self.tables[head], json.loads(pairs), (side, column))
                self.joined_tables[joined.key] = joined

    def _get_to_know_tables(self):
        """Now, so that the first question does not have to wait for it."""
        with self.memory.lock:
            try:
                self.changes.apply()
                for info in self.tables.values():
                    self.budget.look_at(info)
                    self.dictionary.start(info)
                for joined in self.joined_tables.values():
                    self.budget.look_at(joined)
            except Exception as problem:            # the database is busy. The first question tries again
                self.last_problem = problem

    # ---------- opening and closing
    @property
    def url(self):
        return self.dashboard.url if self.dashboard else None

    def show(self, wait=None):
        """Open the dashboard in the browser. If it is still open there from the last time, that page is used again.

        The dashboard closes when the program ends, so a script waits here until you press Enter or run something else
        in the same terminal, and then goes on with its next line. A notebook does not wait. wait=False: never wait."""
        if self.dashboard is None:
            raise RuntimeError("the dashboard is off. Use qme.connect(..., dashboard=True)")
        if self.dashboard.is_open():
            print("QME: look at the page that is already open in your browser", flush=True)
        else:
            webbrowser.open(self.url)
        if wait is None:
            wait = not hasattr(sys, "ps1") and threading.current_thread() is threading.main_thread()
        if wait:
            print("QME: the dashboard stays open until you press Enter, or run something else here", flush=True)
            try:
                while not self._closed and not something_typed():
                    time.sleep(0.1)
            except KeyboardInterrupt:
                print()

    def close(self, wait_seconds=30):
        """Stop the dashboard and the background work, and close the connections.
        Questions that other threads have asked get their answer first."""
        if self._closed:
            return
        self._closed = True
        end = time.time() + wait_seconds
        while self.asking and time.time() < end:
            time.sleep(0.05)
        atexit.unregister(self.close)
        if self.dashboard:
            self.dashboard.stop()
        if self.background:
            self.background.stop()
        self.dictionary.write_down()
        self.history.save()
        self.source.close()
        self.memory.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    # ---------- the one function that everybody uses
    def ask(self, sql, who="engineer"):
        """Ask one SELECT. Returns an Answer with .rows, .columns, .came_from and .seconds."""
        start = time.perf_counter()
        tree = only_select(sql)
        answer, temps = None, []
        with self._counter_lock:
            if self._closed:
                raise RuntimeError("QME is closed. Connect again with qme.connect()")
            self.asking += 1
        self.history.begin(sql, tree, who)
        try:
            answer = self._answer(sql, tree, start, temps)
            return answer
        finally:
            self.history.finish(answer)
            self.dictionary.learn(tree, who)
            self._let_go(temps)
            with self._counter_lock:
                self.asking -= 1
                self.asked += 1
                self.last_asked = time.time()

    def _answer(self, sql, tree, start, temps):
        question, why = None, ""
        try:
            question = read_question(sql, tree, self.tables)
        except NotForMemory:
            pass                                    # it is not a simple one, maybe a hard one

        if self.changes.too_many_waiting(self.time_of(sql, "hard")):
            why = "many changes are waiting, they are read in a quiet moment"
        else:
            try:
                if question is not None:
                    return self._answer_simple(question, start, temps)
                return self._answer_hard(sql, tree, start, temps)
            except NotForMemory as reason:
                why = str(reason)
            except Interrupted as reason:
                why = f"problem in the memory: {reason}"
            except Exception as problem:            # whatever happens in the memory, the user gets an answer
                why = f"problem in the memory: {problem}"
                self.last_problem = problem
        return self._answer_from_table(sql, question, start, why)

    def _answer_from_table(self, sql, question, start, why):
        """PostgreSQL answers the question as it is. We only remember how long it took."""
        self.history.update(place="table")
        began = time.perf_counter()
        rows, columns = self.source.run(sql)
        alone = time.perf_counter() - began
        if question is not None:
            self._remember_alone(question, alone)
        else:
            self._remember_hard(sql, alone)
        plan = question.plan if question is not None else None
        return Answer(rows, columns, "table", time.perf_counter() - start, why, alone, plan=plan)

    def _answer_hard(self, sql, tree, start, temps):
        rows, columns, came_from, used = self.hard.answer(sql, tree, temps)
        seconds = time.perf_counter() - start
        if came_from == "memory":
            self.memory.remember_time("", "hard, from memory", self.shape(sql), seconds, 1)
        return Answer(rows, columns, came_from, seconds, alone=self.seconds_alone(sql), summaries=used)

    # ---------- simple questions
    def _answer_simple(self, question, start, temps):
        read_something = had_something = counted = False
        for _ in range(6):
            with self.memory.lock:
                self.changes.apply()
                question.table = self.table_by_key(question.table.key)      # its columns may have changed
                months = self._months_needed(question)
                question.days = days_asked(months)
                found, missing = self.memory.cover(question, list(months), temps)
                if not counted:
                    counted, had_something = True, bool(found)
                    self.picker.judge(question, had_to_read=bool(missing) and not found)
                    self.memory.count_columns(question.table.key, question.dims, self.settings.max_age_days)
                if not missing:
                    if not found:
                        raise NotForMemory("the table is empty")
                    return self._simple_answer(question, found, months, start, temps, read_something, had_something)
            read_something = True
            self._read_missing(question, {m: months[m] for m in missing}, bool(found), start, temps)
        raise NotForMemory("the table keeps changing too fast")

    def _simple_answer(self, question, found, months, start, temps, read_something, had_something):
        rows = self.memory.answer(question, found)
        seconds = time.perf_counter() - start
        used = [number for number in found if number not in temps]
        if read_something:
            came_from = "both" if had_something else "table"
            alone = question.plan.alone if question.plan else question.saves
        else:
            came_from, alone = "memory", self._seconds_without_us(question, found, months)
            self.memory.used(used, alone - seconds, self.settings.max_age_days)
        return Answer(rows, question.names, came_from, seconds, alone=alone, summaries=used, plan=question.plan)

    def _seconds_without_us(self, question, found, months):
        """How long would PostgreSQL need? 1. measured  2. tried on a sample  3. as long as reading its months
        4. as long as other questions about this table."""
        info, table, days = question.table, question.table.key, days_asked(months)
        for kind in ("question", "guess"):
            known = self.memory.known_time(table, kind, question.work, days)
            if known:
                return known
        tried = info.tried.get(("question", question.work))
        if tried:
            return tried * days / self.all_days(info)
        total = 0.0
        for number, some in found.items():
            summary = self.memory.summary(number)
            shape = "+".join(sorted(summary.dims)) + "|" + "+".join(sorted(summary.measures))
            total += self.memory.known_time(table, "read", shape, sum(months[m][0] for m in some)) or 0.0
        return total or self.memory.usual_time(table, days)

    def _read_missing(self, question, missing, partly, start, temps):
        """The memory does not have everything. Wait a moment for similar questions, then read."""
        asked, there = days_asked(missing), sum(all_days for _, all_days in missing.values())
        if asked * (1 + self.settings.extra_time) < there and not partly:
            raise NotForMemory(f"asks about {asked} of {there} days: too light to add anything")
        self.history.update(place="table")
        alone = self.budget.alone(question, asked, self.all_days(question.table))
        question.saves = alone
        room, first = self.shared.enter(question, missing, alone)
        self.history.update(room=id(room))
        try:
            if not first:
                room.done.wait()
            elif len(room.members) == 1:
                self.fill(question, missing, room.temps, start, partly=partly)
            else:
                self.shared.read_for(room)
        finally:
            if first:
                self._share_temps(room)
                room.done.set()
            temps += room.temps
        self.history.update(together=1 if room.split else len(room.members))
        if room.split:
            self.fill(question, missing, temps, start, partly=partly)

    def fill(self, question, missing, temps, start, plan=None, partly=False):
        """Read what is missing. partly: the memory had some of the months."""
        info, months = question.table, list(missing)
        days = {month: asked for month, (asked, _) in missing.items()}
        if partly and not self._asked_before(info, months):
            self._read_once(question, months, days, temps)      # the first time a missing month is not kept
            return

        summary = self._summary_that_fits(question)
        if summary is not None:
            plan = self._plan_for_old_summary(question, summary, days)
            if not plan.fits:
                self.memory.read_later(summary, months)
                if not partly:
                    raise NotForMemory("too slow to keep now, it is left for a quiet moment")
                self._read_once(question, months, days, temps)
                return
        else:
            if plan is None:
                candidates = self.picker.candidates(question)
                plan = self.budget.plan(question, sum(days.values()), self.all_days(info), start, candidates)
            question.plan = plan
            self.memory.remember_time(info.key, "guess", question.work, plan.alone, sum(days.values()))
            if plan.predicted == float("inf"):
                raise NotForMemory(plan.notes[0][3])
            summary = self.memory.new_summary(info, plan.dims, plan.measures)
            if not plan.fits:                       # even without extra columns it is too slow to keep now
                self.memory.read_later(summary, months)
                raise NotForMemory("too slow to keep now, it is left for a quiet moment")
            self.picker.note(question, plan)
        self._read_and_replace(question, summary, months, days, plan, start)

    def _summary_that_fits(self, question):
        for summary in self.memory.summaries(question.table.key):
            if question.dims <= set(summary.dims) and question.measures <= set(summary.measures):
                return summary
        return None

    def _plan_for_old_summary(self, question, summary, days):
        """There is a summary with these columns, it only has to get more months."""
        info, asked = question.table, sum(days.values())
        alone = self.budget.alone(question, asked, self.all_days(info))
        predicted = self.budget.seconds(info, summary.dims, summary.measures, asked, self.all_days(info))
        return Plan(summary.dims, summary.measures, alone, self.budget.limit(alone), predicted, sorted(question.dims), alone)

    def _read_and_replace(self, question, summary, months, days, plan, start):
        info = question.table
        try:
            used = self.reader.read(info, summary, months, question=question, days=days, plan=plan, started=start)
        except BaseException:
            with self.memory.lock:
                if self.memory.summary(summary.id) and not self.memory.months_of(summary.id):
                    self.memory.drop(summary.id)
            raise
        for number in used:
            self._replace_smaller(info, number)

    def _read_once(self, question, months, days, temps):
        """Read into a temporary summary, only for this question."""
        info, own, measures = question.table, sorted(question.dims), sorted(question.measures)
        asked, all_days = sum(days.values()), self.all_days(info)
        choices = [own] if info.date in own else [[info.date] + own, own]       # by day is often faster than by month
        choices = [dims for dims in choices if self.budget.groups(info, dims, asked, all_days) <= self.max_rows(info)] or [own]
        predicted, dims = min((self.budget.seconds(info, dims, measures, asked, all_days), dims) for dims in choices)
        if predicted > self.budget.alone(question, question.days, all_days) * (1 + self.settings.extra_time):
            raise NotForMemory("reading the missing months alone is not faster")
        summary = self.memory.new_summary(info, dims, measures, temp=True)
        temps.append(summary.id)
        self.reader.read(info, summary, months, days=days, predicted=predicted)

    def _replace_smaller(self, info, number):
        """A wider summary takes the place of a smaller one that it can answer for."""
        with self.memory.lock:
            new = self.memory.summary(number)
            if new is None:
                return
            months = set(self.memory.months_of(number))
            for old in self.memory.summaries(info.key):
                has_columns = set(old.dims) <= set(new.dims) and set(old.measures) <= set(new.measures)
                if old.id != number and has_columns and set(self.memory.months_of(old.id)) <= months:
                    self.memory.rows("UPDATE summaries SET uses = uses + ? WHERE id = ?", [old.uses, number])
                    self.memory.drop(old.id)

    def _months_needed(self, question):
        first, last = self.days_of(question.table)
        if first is None:
            raise NotForMemory("the table is empty")
        return self.memory.days_needed(question, first, last)

    def _asked_before(self, info, months):
        """Were these months missing before? Writes it down for the next time."""
        with self.memory.lock:
            before = dict(self.memory.rows("SELECT month, times FROM asked WHERE tbl = ?", [info.key]))
            for month in months:
                self.memory.rows("INSERT OR REPLACE INTO asked VALUES (?, ?, ?)", [info.key, month, before.get(month, 0) + 1])
        return all(before.get(month, 0) >= 1 for month in months)

    def useful_measures(self, question):
        """The columns that this question adds up, and those that the memory already adds up for this table."""
        kept = {m for summary in self.memory.summaries(question.table.key) for m in summary.measures}
        return sorted(question.measures | {m for m in kept if m in question.table.kinds})

    # ---------- temporary summaries belong to everybody who reads together: the last one deletes them
    def _share_temps(self, room):
        with self._counter_lock:
            for number in room.temps:
                self._users_of_temp[number] = len(room.members)

    def _let_go(self, temps):
        for number in temps:
            with self._counter_lock:
                users = self._users_of_temp.pop(number, 1) - 1
                if users > 0:
                    self._users_of_temp[number] = users
            if users <= 0:
                self.memory.drop(number)

    # ---------- quiet moments: finish what was left for later, then clean
    def quiet_work(self, only_one=False):
        """only_one: stop after one table, or as soon as somebody asks something. Returns True when more is left."""
        with self.memory.lock:
            self.changes.apply()
            self.changes.make_sure()
        self.hard.wishes.make_summaries()
        try:
            for info, wanted in self._left_for_later():
                if only_one and self.asking:
                    break
                try:
                    self.reader.read_many(info, wanted)
                except Interrupted:
                    continue
                for summary, _ in wanted:
                    if "docs" not in summary.measures:
                        self._replace_smaller(info, summary.id)
                if only_one:
                    break
        finally:
            self.saving = None
        self.history.save()
        self.cleaner.clean()
        return bool(self._left_for_later())

    def _left_for_later(self):
        """Summaries of the same table are read together: [(table, [(summary, its missing months)])]."""
        out = {}
        for number, months in self.memory.rows("SELECT id, list(month ORDER BY month) FROM todo GROUP BY id ORDER BY id"):
            summary = self.memory.summary(number)
            if summary is not None and self.table_by_key(summary.table) is not None:
                out.setdefault(summary.table, []).append((summary, months))
        return [(self.table_by_key(table), wanted) for table, wanted in out.items()]

    # ---------- following the changes
    def stop_following(self):
        """PostgreSQL keeps its list of changes until we read it. Call this when you will not use QME any more."""
        self.changes.following = False
        self.source.drop_log()

    # ---------- tables
    def table_by_key(self, key):
        return self.tables.get(key) or self.joined_tables.get(key)

    def refresh(self, info):
        """The table changed its columns: read them again."""
        self._catalog.clear()
        self.tables[info.name] = self.source.table_info(f"{info.schema}.{info.name}", info.date)
        return self.tables[info.name]

    def join(self, detail, head, pairs, date):
        """Two big tables seen as one."""
        joined = JoinedTables(detail, head, pairs, date)
        if joined.key not in self.joined_tables:
            with self.memory.lock:
                self.memory.rows("INSERT OR REPLACE INTO views VALUES (?, ?, ?, ?, ?, ?)",
                                 [joined.key, detail.key, head.key, json.dumps(joined.pairs), *joined.by])
                self.renew(joined)
        return self.joined_tables[joined.key]

    def renew(self, joined):
        """Build it again from its two tables, after one of them changed."""
        detail, head = self.table_by_key(joined.detail.key), self.table_by_key(joined.head.key)
        new = JoinedTables(detail, head, joined.pairs, joined.by)
        self.joined_tables[new.key] = new
        first, last = self.source.date_range(new)
        self.memory.rows("INSERT OR REPLACE INTO state VALUES (?, 'view', ?, ?, ?)", [new.key, first, last, time.time()])

    def catalog(self, schema, name):
        """({column: type} or None, primary key) of any table in the database."""
        if (schema, name) not in self._catalog:
            columns, key = self.source.columns_of(schema, name)
            self._catalog[schema, name] = (columns or None, key)
        return self._catalog[schema, name]

    def days_of(self, info):
        """(the first day, the last day) in the table."""
        found = self.memory.rows("SELECT first_day, last_day FROM state WHERE tbl = ?", [info.key])
        return found[0] if found else (None, None)

    def all_days(self, info):
        first, last = self.days_of(info)
        return 1 if first is None else (last - first).days + 1

    def all_months(self, info):
        first, last = self.days_of(info)
        out = []
        if first is not None:
            month = first.replace(day=1)
            while month <= last:
                out.append(month)
                month = next_month(month)
        return out + ([NO_DATE] if info.date_can_be_null else [])

    # ---------- how many rows?
    def rows_of(self, info):
        self.budget.look_at(info)
        return max(getattr(info, "rows", 1), 1)

    def max_rows(self, info, hard=False):
        """A summary with more rows is not made. For hard questions only the space counts: a third of the memory."""
        if self.settings.max_rows:
            return self.settings.max_rows
        if hard:
            return int(self.settings.memory_mb / 3 * 1e6 / 15)
        return max(300_000, min(1_000_000, self.rows_of(info) // 16))

    def guess_groups(self, info, dims, by_month):
        """About how many rows will a summary have? We look at a sample: how many groups appear there only once?"""
        key = (tuple(sorted(dims)), by_month)
        if key not in info.group_guess:
            total, percent = self.rows_of(info), 100.0
            if total > 200_000:
                percent = max(0.0001, round(100 * 200_000 / total, 4))
            groups = [info.ref(dim, self.source.name) for dim in dims]
            if by_month:
                groups.insert(0, self.source.month_of(info.ref(info.date, self.source.name)))
            place = info.place(self.source, percent if percent < 100 else None)
            rows, found, once = self.source.look(f"""
                SELECT COALESCE(SUM(c), 0)::bigint, COUNT(*), COUNT(*) FILTER (WHERE c = 1)
                FROM (SELECT COUNT(*) AS c FROM {place} GROUP BY {', '.join(groups) or '()'}) x""")[0]
            # Haas and Stokes: many groups that appear once in the sample mean many more groups in the table
            info.group_guess[key] = min(total, int(rows * found / max(rows - once + once * rows / total, 1)))
        return info.group_guess[key]

    # ---------- how long do hard questions take?
    @staticmethod
    def shape(sql):
        """The question without its values: two such questions take about the same time."""
        return re.sub(r"'[^']*'|\b\d+(\.\d+)?\b", "?", " ".join(sql.split()))

    def time_of(self, sql, kind):
        return self.memory.known_time("", kind, self.shape(sql), 1)

    def seconds_alone(self, sql):
        """How long PostgreSQL needs for a question like this. Worked out when it was never asked there."""
        known = self.time_of(sql, "hard") or self.time_of(sql, "hard, worked out")
        if known is None:
            known = self.source.cost(sql)[0] * (self.pace or 5e-6)
            self.memory.remember_time("", "hard, worked out", self.shape(sql), known, 1)
        return known

    @property
    def pace(self):
        """Seconds for one unit of work, as PostgreSQL counts work. None before the first hard question."""
        return self.memory.known_time("", "pace", "", 1)

    def _remember_hard(self, sql, seconds):
        is_first = self.time_of(sql, "hard") is None
        self.memory.remember_time("", "hard", self.shape(sql), seconds, 1)
        if is_first and seconds > 0.02:
            new, old = seconds / max(self.source.cost(sql)[0], 1), self.pace
            self.memory.remember_time("", "pace", "", new if old is None else 0.7 * old + 0.3 * new, 1)

    def _remember_alone(self, question, seconds):
        try:
            with self.memory.lock:
                if self.days_of(question.table)[0] is None:
                    self.changes.apply()
                days = days_asked(self._months_needed(question))
                self.memory.remember_time(question.table.key, "question", question.work, seconds, days)
        except NotForMemory:
            pass


def days_asked(months):
    """{month: (days the question asks for, days in the month)} -> how many days it asks for."""
    return sum(asked for asked, _ in months.values())
