"""Looks at a whole question, finds every SELECT that reads a big table, and has it written again."""
from sqlglot import exp

from ..errors import NotForMemory
from ..simple_questions import name_of
from .block import Reading
from .block_rewriter import BlockRewriter
from .tree import schema_of, sources


class QuestionRewriter:
    def __init__(self, engine, tree):
        self.engine, self.tree = engine, tree.copy()
        self.with_names = {cte.alias_or_name.lower() for cte in self.tree.find_all(exp.CTE)}   # WITH name AS (...)

    def read(self):
        if not isinstance(self.tree, exp.Query):
            raise NotForMemory("not a question")
        blocks, others = [], set()
        for select in list(self.tree.find_all(exp.Select)):
            big = []                                    # the big tables of this SELECT
            for node, alias, join in sources(select):
                if not isinstance(node, exp.Table):
                    continue                            # an inner question: it has its own turn
                if not isinstance(node.this, exp.Identifier):
                    raise NotForMemory("a function instead of a table")
                name = name_of(node.this)
                if not node.args.get("db") and name in self.with_names:
                    continue
                info = self.engine.tables.get(name)
                if info is not None and info.schema == schema_of(node):
                    big.append((node, alias, join, info))
                else:
                    others.add((schema_of(node), name))
            if big:
                blocks.append(BlockRewriter(self, select, big, len(blocks)).rewrite())
        if not blocks:
            raise NotForMemory("no big table in it")

        still_there = set()
        for table in self.tree.find_all(exp.Table):
            if not isinstance(table.this, exp.Identifier):
                continue
            name = name_of(table.this)
            if name in self.engine.tables and name not in self.with_names and not table.args.get("db"):
                raise NotForMemory(f"{name} is used in a way the memory cannot answer")
            still_there.add((schema_of(table), name))
        return Reading(self.tree.sql(dialect="postgres"), blocks, others & still_there)

    # ---------- which table does a column belong to?
    def columns_in(self, node):
        """The columns that a table or an inner question gives: {name: type or None}. None: we do not know."""
        if isinstance(node, exp.Table):
            name, cte = name_of(node.this), None
            if not node.args.get("db"):
                cte = next((c for c in self.tree.find_all(exp.CTE) if c.alias_or_name.lower() == name), None)
            if cte is None:
                return self.engine.catalog(schema_of(node), name)[0]
            node = cte
        elif not isinstance(node, exp.Subquery):
            return None
        alias = node.args.get("alias")
        if alias is not None and alias.args.get("columns"):             # WITH x (a, b) AS ...
            return {c.name.lower(): None for c in alias.args["columns"]}
        names = getattr(node.this, "named_selects", None)
        if not names or "*" in names:
            return None
        return {name.lower(): None for name in names}

    def owner(self, column):
        """(select, alias) of the table that a column belongs to. None: it is the name of a result."""
        name, table = name_of(column.this), column.table.lower()
        select = column.find_ancestor(exp.Select)
        while select is not None:
            found, unsure = [], False
            for node, alias, _ in sources(select):
                if table:
                    if alias == table:
                        return select, alias
                    continue
                columns = self.columns_in(node)
                if columns is None:
                    unsure = True
                elif name in columns:
                    found.append(alias)
            if len(found) > 1 and not self._in_using(select, name):
                raise NotForMemory(f"{name} could belong to two tables")
            if found:
                return select, found[0]
            if unsure:
                raise NotForMemory(f"it is not clear where {name} comes from")
            select = select.find_ancestor(exp.Select)       # an inner question may use columns of the outer one
        return None

    @staticmethod
    def _in_using(select, name):
        """JOIN ... USING (name): then the column is the same in both tables."""
        for join in select.args.get("joins") or []:
            if name in [name_of(u) for u in join.args.get("using") or []]:
                return True
        return False
