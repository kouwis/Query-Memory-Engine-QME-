"""The cleaner keeps the memory small. The least useful summary leaves first.

A summary is useful when it is used often, when it saves many seconds, and when it is small:

    score = how often it was used * the seconds it saves / its size

A new summary was not used yet. It counts as used once, and saves what the question without it took.
"""
import time

from . import measures as M


class Cleaner:
    def __init__(self, engine):
        self.engine, self.memory, self.settings = engine, engine.memory, engine.settings

    def report(self):
        """One line for every summary, the least useful first."""
        lines = []
        for summary in self.memory.summaries():
            size = max(self.memory.size_mb(summary), 0.001)
            uses = summary.uses * self.memory.fade(summary.last_used, self.settings.max_age_days)
            lines.append({"summary": summary, "mb": size, "uses": uses, "saves": summary.saved_seconds,
                          "days_idle": (time.time() - summary.last_used) / 86400,
                          "score": max(uses, 1) * self._saves(summary) / size})
        return sorted(lines, key=lambda line: line["score"])

    def _saves(self, summary):
        if summary.saved_seconds:
            return summary.saved_seconds
        info = self.engine.table_by_key(summary.table)
        return self.memory.usual_time(summary.table, self.engine.all_days(info)) if info else 0

    def has_room(self, mb, seconds, planned_mb):
        """Can a new summary stay, or would the cleaner take it away again at once? planned_mb: other new ones."""
        better = sum(line["mb"] for line in self.report() if line["score"] >= seconds / mb)
        return better + planned_mb + mb <= self.settings.clean_to * self.settings.memory_mb

    def clean(self):
        """Returns [(summary, reason)] for everything that left."""
        gone = []
        with self.memory.lock:
            self.engine.dictionary.write_down()
            # 1. nobody used it for a week
            for line in self.report():
                if line["days_idle"] > self.settings.max_age_days:
                    self._remove(line["summary"], f"nobody used it for {line['days_idle']:.0f} days", gone)

            # 2. the memory is 90% full: the least useful ones leave until it is back at 70%
            left = self.report()
            total, limit = sum(line["mb"] for line in left), self.settings.memory_mb
            if total >= self.settings.clean_at * limit:
                for line in left:
                    if total <= self.settings.clean_to * limit:
                        break
                    self._remove(line["summary"], f"the least useful when the memory was at {total / limit:.0%}", gone)
                    self.engine.hard.wishes.was_removed(line["summary"], line["mb"])
                    total -= line["mb"]

            if gone and self.settings.names_leave_with_column:
                self._forget_names([summary for summary, _ in gone])
            self._press()
            if gone:
                self.memory.db.execute("CHECKPOINT")
        return gone

    def _remove(self, summary, reason, gone):
        self.engine.history.note_removed(summary, reason)
        self.memory.drop(summary.id)
        gone.append((summary, reason))

    def _forget_names(self, gone):
        """A column that is in no summary any more loses its line in the dictionary."""
        still_there = set()
        for summary in self.memory.summaries():
            still_there |= self.columns_of(summary)
        for summary in gone:
            for table, column in self.columns_of(summary) - still_there:
                self.engine.dictionary.remove(table, column)

    def columns_of(self, summary):
        """{(table, column)}. A summary of two joined tables has columns of both."""
        info = self.engine.table_by_key(summary.table)
        names = set(summary.dims)
        for measure in summary.measures:
            names |= M.columns_in(measure)
        if info is None or len(info.parts) == 1:
            return {(summary.table, name) for name in names}
        out = set()
        for name in names:
            side, column = info.origin[name]
            table = info.head if side == "head" else info.detail
            out.add((table.key, column))
        return out

    def _press(self):
        """Changes are added as small extra rows. When there are many, put them together."""
        for summary in self.memory.summaries():
            info = self.engine.table_by_key(summary.table)
            if info is None or not self.memory.months_of(summary.id):
                continue
            if self.memory.extra.get(summary.id, 0) >= 100 + 0.1 * self.memory.size_rows(summary):
                self.memory.press(info, summary)
