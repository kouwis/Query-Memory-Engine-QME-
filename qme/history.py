"""The history: what was asked, who answered, and how long it took. The dashboard shows it."""
import itertools
import json
import threading
import time
from collections import deque

from sqlglot import exp

from .names import summary_name, title_of

KEEP = 300              # questions


class History:
    def __init__(self, engine):
        self.engine, self.memory = engine, engine.memory
        self.numbers = itertools.count(1)
        self.running = {}                   # number -> a question that has no answer yet
        self.done = deque(maxlen=KEEP)      # the finished ones, the newest last
        self.not_saved = []
        self.mine = threading.local()       # mine.note: the question of this thread
        for (line,) in reversed(self.memory.rows("SELECT line FROM history ORDER BY asked_at DESC LIMIT ?", [KEEP])):
            self.done.append(json.loads(line) | {"id": next(self.numbers)})

    def begin(self, sql, tree, who):
        tables = sorted({table.name for table in tree.find_all(exp.Table)} & set(self.engine.tables))
        note = {"id": next(self.numbers), "at": time.time(), "who": who, "title": title_of(tree), "sql": sql.strip(),
                "tables": tables, "place": "memory", "room": None, "together": 1}
        self.mine.note = note
        self.running[note["id"]] = note

    def update(self, **more):
        """place: where the question is right now, memory or table. room: the questions that are read together."""
        self.mine.note.update(more)

    def finish(self, answer):
        """answer: None when the question failed."""
        note = self.mine.note
        self.running.pop(note["id"], None)
        if answer is None:
            return
        plan = answer.plan
        note.update(came_from=answer.came_from, seconds=answer.seconds, alone=answer.alone, why=answer.why,
                    rows=len(answer.rows), summaries=answer.summaries)
        if plan is not None and plan.predicted != float("inf"):
            note["plan"] = {"alone": plan.alone, "limit": plan.limit, "dims": plan.dims,
                            "notes": [list(line) for line in plan.notes]}
        self.done.append(note)
        self.not_saved.append(note)

    def note_removed(self, summary, reason):
        self.memory.rows("INSERT INTO removed VALUES (?, ?, ?)", [time.time(), summary_name(self.engine, summary), reason])

    def save(self):
        """Called in quiet moments, so that no question has to wait for it."""
        notes, self.not_saved = self.not_saved, []
        for note in notes:
            line = json.dumps({key: value for key, value in note.items() if key != "id"}, default=str)
            self.memory.rows("INSERT INTO history VALUES (?, ?)", [note["at"], line])
        if notes:
            self.memory.rows("DELETE FROM history WHERE asked_at < (SELECT MIN(asked_at) FROM (SELECT asked_at FROM history "
                             "ORDER BY asked_at DESC LIMIT ?))", [KEEP])
