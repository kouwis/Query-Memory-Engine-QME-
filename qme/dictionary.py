"""The dictionary learns what a column means from the questions that people already write.

    SELECT c15 AS city, status AS s12 FROM sales

tells us: c15 is also written city, and status is also written s12. One of the two names is enough to understand it.
Nobody has to type anything in.
"""
import re
import time

from sqlglot import exp


class Dictionary:
    def __init__(self, engine, ai=None):
        self.engine, self.memory, self.ai = engine, engine.memory, ai
        self.waiting = []               # questions that were not looked at yet

    # ---------- collecting names
    def start(self, info):
        """The first time a table is seen, all its columns get a line."""
        if self.memory.rows("SELECT 1 FROM dictionary WHERE tbl = ? LIMIT 1", [info.key]):
            return
        self.engine.budget.look_at(info)
        for column in info.kinds:
            self._new_line(info, column)

    def _new_line(self, info, column):
        self.memory.rows("INSERT OR IGNORE INTO dictionary VALUES (?, ?, ?, ?, ?, false, NULL, NULL)",
                         [info.key, column, info.kinds[column], info.distinct.get(column), info.descriptions.get(column)])

    def learn(self, tree, who):
        """Called for every question. It only puts the question aside: nobody should wait for the dictionary."""
        with self.memory.lock:
            self.waiting.append((tree, who, time.time()))
            if len(self.waiting) >= 25:
                self.write_down()

    def write_down(self):
        """Take the names out of the questions that were put aside."""
        with self.memory.lock:
            questions, self.waiting = self.waiting, []
            if not questions:
                return
            self.memory.db.execute("BEGIN")
            known = set(self.memory.rows("SELECT tbl, col FROM dictionary"))
            for tree, who, asked_at in questions:
                for select in tree.find_all(exp.Select):
                    self._learn_select(select, who, known)
                self.memory.rows("INSERT INTO recent VALUES (?, ?, ?)", [self.hide_values(tree), who, asked_at])
            self.memory.rows("""DELETE FROM recent WHERE asked_at < (SELECT MIN(asked_at) FROM
                                (SELECT asked_at FROM recent ORDER BY asked_at DESC LIMIT 50))""")
            self.memory.db.execute("COMMIT")

    def _learn_select(self, select, who, known):
        tables = self._tables_of(select)
        for e in select.expressions:
            if isinstance(e, exp.Alias):
                self._learn_alias(e.this, e.alias, tables, who)
        names = {column.name for column in select.find_all(exp.Column)}
        for info in {id(i): i for i in tables.values() if i}.values():
            for column in names & set(info.kinds):
                if (info.key, column) not in known:         # a column that comes back gets its line back
                    self._new_line(info, column)
                self.memory.rows("INSERT INTO column_uses VALUES (?, ?, 1) ON CONFLICT DO UPDATE SET times = times + 1",
                                 [info.key, column])

    def _tables_of(self, select):
        """{the name in the question: the table} for one SELECT. None: a table we do not know."""
        sources = list(select.args.get("joins") or [])
        if select.args.get("from_"):
            sources.insert(0, select.args["from_"])
        out = {}
        for source in sources:
            if isinstance(source.this, exp.Table):
                table = source.this
                out[(table.alias or table.name).lower()] = self.engine.tables.get(table.name.lower())
            else:
                out["?"] = None
        return out

    @staticmethod
    def _table_of(column, tables):
        """Which table does this column belong to? None when it is not clear."""
        if column.table:
            info = tables.get(column.table.lower())
            return info if info and column.name in info.kinds else None
        have = [info for info in tables.values() if info and column.name in info.kinds]
        all_known = None not in tables.values()
        if len(have) == 1 and (len(tables) == 1 or all_known):
            return have[0]
        return None

    def _learn_alias(self, node, alias, tables, who):
        """c15 AS city: the column c15 is also written city."""
        infos = {id(info): info for info in (self._table_of(c, tables) for c in node.find_all(exp.Column))}
        if len(infos) != 1 or None in infos.values():
            return
        info = next(iter(infos.values()))
        if isinstance(node, exp.Column):
            name = node.name
            if alias.lower() == name.lower():
                return
        else:                           # a name for a calculation belongs to the calculation, not to the column
            clean = node.copy()
            for column in clean.find_all(exp.Column):
                column.set("table", None)
            name = self.hide_values(clean)
            self.memory.rows("INSERT OR IGNORE INTO dictionary VALUES (?, ?, NULL, NULL, NULL, true, NULL, NULL)",
                             [info.key, name])
        who = "agent" if who.lower().startswith("agent") else "person"
        self.memory.rows("INSERT INTO aliases VALUES (?, ?, ?, ?, 1) ON CONFLICT DO UPDATE SET times = times + 1",
                         [info.key, name, alias, who])

    def hide_values(self, tree):
        """The question without the values in it: WHERE c15 = 'Cairo' becomes WHERE c15 = '?'."""
        tree = tree.copy()
        if not self.engine.settings.ai_sees_values:
            for value in list(tree.find_all(exp.Literal)):
                if value.is_string:
                    value.replace(exp.Literal.string("?"))
                elif value.find_ancestor(exp.Where, exp.Having, exp.Case):
                    value.replace(exp.Literal.number(0))
        return tree.sql(dialect="postgres", comments=False)

    def remove(self, table, column):
        for name in ("dictionary", "aliases"):
            self.memory.rows(f"DELETE FROM {name} WHERE tbl = ? AND col = ?", [table, column])

    # ---------- reading it
    def names(self, table, column):
        """Other names of a column, the strongest first. A person counts three times: an agent may be guessing."""
        found = self.memory.rows("""
            SELECT alias, SUM(times * CASE who WHEN 'person' THEN 3 ELSE 1 END) AS weight
            FROM aliases WHERE tbl = ? AND col = ? GROUP BY alias ORDER BY weight DESC, alias""", [table, column])
        return [alias for alias, _ in found]

    def lines(self, table):
        """Everything we know about the columns of a table."""
        self.write_down()
        out = []
        for column, kind, different, note, calculation, meaning, said_by in self.memory.rows(
                """SELECT col, kind, different, note, calculation, meaning, said_by FROM dictionary
                   WHERE tbl = ? ORDER BY calculation, rowid""", [table]):
            out.append({"column": column, "type": kind, "different_values": different, "description": note,
                        "calculation": calculation, "also_written_as": self.names(table, column),
                        "meaning": meaning, "said_by": said_by})
        return out

    def meaning(self, table, column):
        """city for c15, or c15 when we do not know better."""
        found = self.memory.rows("SELECT meaning FROM dictionary WHERE tbl = ? AND col = ?", [table, column])
        return found[0][0] if found and found[0][0] else column

    # ---------- understanding
    @staticmethod
    def readable(name):
        """Does this look like a word? city: yes.  c15, s12, x9, prd_typ: no."""
        if re.search(r"\d", name):
            return False
        words = re.findall(r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", name).lower())
        good = [word for word in words if len(word) >= 3 and re.search(r"[aeiou]", word)]
        return bool(good) and len(good) >= len(words) / 2

    def understand(self, table):
        """Fill in the meanings."""
        info = self.engine.table_by_key(table)
        self.start(info)
        self._understand_from_names(table)
        if self.ai is not None:
            values = self._some_values(info) if self.engine.settings.ai_sees_values else {}
            lines = {line["column"]: line for line in self.lines(table)}
            for column, meaning in self.ai.explain(table, list(lines.values()), values).items():
                if column in lines and lines[column]["said_by"] != "you" and isinstance(meaning, str) and meaning.strip():
                    self._save(table, column, meaning.strip()[:100], "AI")
        return self.lines(table)

    def _understand_from_names(self, table):
        """Without an AI: take the name that looks like a word. What people write is better than the column's own name."""
        for line in self.lines(table):
            if line["said_by"] in ("AI", "you"):
                continue
            readable = [name for name in line["also_written_as"] if self.readable(name)]
            if line["description"]:
                self._save(table, line["column"], line["description"], "database")
            elif readable:
                self._save(table, line["column"], readable[0].replace("_", " "), "names")
            elif not line["calculation"] and self.readable(line["column"]):
                self._save(table, line["column"], line["column"].replace("_", " "), "names")

    def correct(self, table, column, meaning):
        """Somebody typed the meaning in the dashboard. That is stronger than every guess."""
        self._save(table, column, meaning.strip()[:100], "you")

    def _save(self, table, column, meaning, by):
        self.memory.rows("UPDATE dictionary SET meaning = ?, said_by = ? WHERE tbl = ? AND col = ?",
                         [meaning, by, table, column])

    def _some_values(self, info):
        """A few values of each column. Never from a column with very many values, like names or customer numbers."""
        out, source = {}, self.engine.source
        for column, kind in info.kinds.items():
            if kind == "text" and info.distinct.get(column, 1e9) <= self.engine.settings.many_values:
                rows = source.look(f"SELECT DISTINCT {info.ref(column, source.name)} FROM {self.engine.budget.place(info)}")
                out[column] = [value for (value,) in rows if value is not None][:5]
        return out

    # ---------- the AI suggests, the time budget decides
    def suggest(self, table):
        """Which columns will be asked for next? They only become candidates."""
        if self.ai is None:
            return []
        self.write_down()
        info = self.engine.table_by_key(table)
        recent = self.memory.rows("SELECT sql FROM recent ORDER BY asked_at DESC LIMIT 30")
        questions = [sql for (sql,) in reversed(recent)]
        found = [c for c in self.ai.next_columns(table, self.lines(table), questions) if c in info.kinds][:5]
        self.memory.rows("DELETE FROM suggestions WHERE tbl = ?", [table])
        for i, column in enumerate(found):
            self.memory.rows("INSERT OR REPLACE INTO suggestions VALUES (?, ?, ?)", [table, column, time.time() + i])
        return found

    def suggested(self, table):
        return [c for (c,) in self.memory.rows("SELECT col FROM suggestions WHERE tbl = ? ORDER BY made", [table])]
