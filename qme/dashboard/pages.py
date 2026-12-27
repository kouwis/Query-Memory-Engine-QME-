"""What the page shows, as plain dicts. Everything comes from the running engine, nothing is made up here."""
import re
import time

from .. import measures as M
from ..names import home_of, join_words, measure_name, summary_name


class Pages:
    def __init__(self, engine):
        self.engine = engine
        self.address = engine.source.address()
        self.session = str(time.time())         # the page starts from zero when this changes
        self.last_sizes = None
        self.read = {"/api/live": self.live, "/api/memory": self.memory, "/api/question": self.question,
                     "/api/dictionary": self.dictionary}
        self.change = {"/api/forget": self.forget, "/api/meaning": self.meaning}

    # ---------- Live
    def live(self, after="0"):
        """What happens right now, and the questions that are newer than number `after`."""
        changes = self.engine.changes
        return {
            "session": self.session, "database": self.address,
            "following": changes.following,
            "max_age_hours": self.engine.settings.max_minutes_without_log / 60,
            "seconds_since_change": time.time() - changes.last_change if changes.last_change else None,
            "running": [self.short(note) for note in list(self.engine.history.running.values())],
            "done": [self.short(note) for note in list(self.engine.history.done) if note["id"] > int(after)],
            "saving": self.engine.saving,
            "memory": self.sizes(),
            "tables": [{"name": info.name, "rows": getattr(info, "rows", 0)} for info in list(self.engine.tables.values())],
        }

    @staticmethod
    def short(note):
        """A question without its SQL. The list is sent every second, so it has to be small."""
        out = {key: note.get(key) for key in ("id", "at", "who", "title", "tables", "place", "together", "came_from",
                                              "seconds", "alone", "why", "summaries")}
        out["room"] = str(note.get("room"))
        out["running_for"] = time.time() - note["at"]
        return out

    def sizes(self):
        """How full is the memory? When a question is using it for long, we show what we saw a moment ago."""
        if self.engine.memory.lock.acquire(timeout=0.3):
            try:
                settings, lines = self.engine.settings, self.engine.cleaner.report()
                self.last_sizes = {
                    "mb": sum(line["mb"] for line in lines), "limit": settings.memory_mb,
                    "clean_at": settings.clean_at, "clean_to": settings.clean_to,
                    "summaries": [{"id": line["summary"].id, "mb": line["mb"]} for line in reversed(lines)]}
            finally:
                self.engine.memory.lock.release()
        return self.last_sizes

    # ---------- Memory
    def memory(self):
        """Every summary, the most useful first, and what left the memory lately."""
        with self.engine.memory.lock:
            lines = [self.one_summary(line) for line in reversed(self.engine.cleaner.report())]
        removed = self.engine.memory.rows("SELECT removed_at, name, reason FROM removed ORDER BY removed_at DESC LIMIT 5")
        return {"summaries": [line for line in lines if line],
                "removed": [{"at": at, "name": name, "reason": reason} for at, name, reason in removed],
                "max_age_days": self.engine.settings.max_age_days, "sizes": self.sizes()}

    def one_summary(self, line):
        summary = line["summary"]
        info = self.engine.table_by_key(summary.table)
        if info is None:                    # its table is not in connect(tables=...) this time
            return None
        known = {str(month)[:7] for month in self.engine.memory.months_of(summary.id)}
        first, last = self.engine.days_of(info)
        columns = []
        for dim in summary.dims:
            table, column = home_of(info, dim)
            columns.append({"column": column, "means": self.engine.dictionary.meaning(table, column)})
        adds = [measure_name(self.engine, info, measure) for measure in summary.measures]
        return {"id": summary.id, "name": summary_name(self.engine, summary), "mb": line["mb"], "uses": line["uses"],
                "saves": line["saves"], "idle_seconds": line["days_idle"] * 86400,
                "tables": [part.name for part in info.parts], "rows": self.engine.memory.size_rows(summary),
                "of": getattr(info, "rows", None), "columns": columns, "adds": adds, "by_month": not summary.whole,
                "known": sorted(known), "first_day": first, "last_day": last}

    def forget(self, id):
        """The button "Forget this summary"."""
        with self.engine.memory.lock:
            summary = self.engine.memory.summary(int(id))
            if summary is not None:
                self.engine.history.note_removed(summary, "you removed it")
                self.engine.memory.drop(summary.id)
        return {"ok": True}

    # ---------- Questions
    def question(self, id):
        """One question with its SQL, and what the time budget decided."""
        notes = [note for note in list(self.engine.history.done) if note["id"] == int(id)]
        if not notes:
            raise ValueError("this question is not in the history any more")
        note = notes[0]
        out = self.short(note) | {"sql": note["sql"], "rows": note.get("rows"), "plan": None}
        out["summary_names"] = []
        for number in note.get("summaries") or []:
            summary = self.engine.memory.summary(number)
            if summary is not None:
                out["summary_names"].append(summary_name(self.engine, summary))
        if note.get("plan"):
            out["plan"] = self.plan(note)
        return out

    def plan(self, note):
        """The bars of the time budget: what was asked, then every column that was tried."""
        table = note["plan"]
        info = next((self.engine.tables[name] for name in note["tables"] if name in self.engine.tables), None)
        if info is None:
            return None
        uses = dict(self.engine.memory.rows("SELECT col, times FROM column_uses WHERE tbl = ?", [info.key]))

        def means(column):
            return "day" if column == info.date else self.engine.dictionary.meaning(info.key, column)

        added = [line[0] for line in table["notes"] if line[1]]
        kept = [means(column) for column in table["dims"] if column not in added]
        bars, not_tried = [{"name": join_words(kept) or "only the total", "seconds": table["alone"], "kind": "asked"}], []
        for column, was_added, seconds, reason in table["notes"]:
            if seconds is None:
                not_tried.append({"name": means(column), "reason": reason})
                continue
            bars.append({"name": join_words(kept + [means(column)], 4), "seconds": seconds, "column": means(column),
                         "uses": uses.get(column, 0),
                         "kind": "left out" if not was_added else "added" if seconds <= table["limit"] else "later"})
            if was_added:
                kept.append(means(column))
        return {"limit": table["limit"], "bars": bars, "not_tried": not_tried}

    # ---------- Dictionary
    def dictionary(self):
        in_memory, adds = set(), set()
        for summary in self.engine.memory.summaries():
            columns = self.engine.cleaner.columns_of(summary)
            in_memory |= columns
            plain = {M.split(measure)[1] for measure in summary.measures if M.split(measure)[0] == "sum"}
            adds |= {(table, column) for table, column in columns if column in plain}
        out = []
        for info in list(self.engine.tables.values()):
            uses = dict(self.engine.memory.rows("SELECT col, times FROM column_uses WHERE tbl = ?", [info.key]))
            named = dict(self.engine.memory.rows("SELECT col, SUM(times)::INT FROM aliases WHERE tbl = ? GROUP BY col",
                                                 [info.key]))
            lines = []
            for line in self.engine.dictionary.lines(info.key):
                name = line["column"]
                if line["calculation"]:                 # SUM(amount) is in the memory when amount is added up there
                    there = (info.key, name[4:-1]) in adds if name.startswith("SUM(") else False
                    times = named.get(name, 0)
                else:
                    there, times = (info.key, name) in in_memory, uses.get(name, 0)
                simple = not line["calculation"] or bool(re.fullmatch(r"(SUM|COUNT|AVG|MIN|MAX)\([^()]*\)", name))
                lines.append({"column": name, "simple": simple, "means": line["meaning"], "written": line["also_written_as"][:6],
                              "learned_from": line["said_by"], "asked": times, "in_memory": there})
            lines.sort(key=lambda line: -line["asked"])
            out.append({"table": info.name, "key": info.key, "lines": lines})
        return {"tables": out, "has_ai": self.engine.dictionary.ai is not None,
                "names_leave": self.engine.settings.names_leave_with_column}

    def meaning(self, table, column, meaning):
        """Somebody typed what a column means."""
        if not isinstance(meaning, str) or not meaning.strip():
            raise ValueError("the meaning is empty")
        self.engine.dictionary.correct(table, column, meaning)
        return {"ok": True}

