"""Copies of small tables, like customers and products. A copy lives in DuckDB only until its table changes."""
import threading

from .measures import quote
from .table_reader import remove_file, temp_file

SMALL_TABLE = 1_000_000         # rows. A bigger table stays in PostgreSQL


class SmallTables:
    def __init__(self, engine):
        self.engine, self.memory, self.source = engine, engine.memory, engine.source
        self.copies = {}                # (schema, name) -> {"table": its name in DuckDB, "columns": ..., "mark": ...}
        self.being_read = set()         # copies that are on their way
        self.lock = threading.Lock()
        self.number = 0

    def is_small(self, schema, name):
        return 0 < self.source.rows_guess(schema, name) <= SMALL_TABLE

    @staticmethod
    def needed_columns(small):
        """The columns that the question uses, and those of the JOIN. small: see hard_questions/block.py."""
        return set(small.columns) | {column for column, _, _ in small.on}

    def load(self, wanted):
        """Fetch what is not here yet."""
        for small in wanted:
            with self.lock:
                have = self.copies.get(small.key)
                need = self.needed_columns(small)
                if have and need <= have["columns"]:
                    continue
                if have:
                    need = need | have["columns"]
                self._fetch(small, sorted(need), have)

    def _fetch(self, small, columns, old_copy):
        types = self.engine.catalog(small.schema, small.name)[0]
        kinds = [(column, self._duckdb_type(small, column, types[column])) for column in columns]
        path = temp_file()
        try:
            mark = self.source.file_mark(small.schema, small.name)
            self.being_read.add(small.key)
            with self.source.reading() as db:
                names = ", ".join(self.source.name(c) for c in columns)
                db.to_file(f"SELECT {names} FROM {self.source.full_name(small.schema, small.name)}", path)
            with self.memory.lock:
                if small.key not in self.being_read:    # it changed while we were reading it
                    return
                self.number += 1
                table = f"small_{self.number}"
                self.memory.db.execute(f"CREATE TEMP TABLE {table} AS SELECT * FROM {self.memory.csv(kinds)}", [path])
                self.copies[small.key] = {"table": table, "columns": set(columns), "mark": mark}
                if old_copy:
                    self.memory.db.execute(f"DROP TABLE IF EXISTS {old_copy['table']}")
        finally:
            remove_file(path)

    def _duckdb_type(self, small, column, postgres_type):
        if postgres_type == "date":
            return "DATE"
        if postgres_type == "numeric":
            return f"DECIMAL(38, {self.source.scale_of(small.schema, small.name, column)})"
        if postgres_type.startswith("int"):
            return "BIGINT"
        return "VARCHAR"

    def ready(self, wanted):
        """Are the copies still here? Call it after the changes were read."""
        for small in wanted:
            have = self.copies.get(small.key)
            if have is None or not self.needed_columns(small) <= have["columns"]:
                return False
            if self.source.file_mark(small.schema, small.name) != have["mark"]:     # it was emptied or rebuilt
                self.forget({small.key})
                return False
        return True

    def table(self, small):
        return quote(self.copies[small.key]["table"])

    def forget(self, names):
        """These tables changed. None: all of them."""
        self.being_read = set() if names is None else self.being_read - names
        for key in list(self.copies):
            if names is None or key in names:
                copy = self.copies.pop(key)
                with self.memory.lock:
                    self.memory.db.execute(f"DROP TABLE IF EXISTS {copy['table']}")
