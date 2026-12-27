"""Joins with small tables.

    JOIN customers c ON c.id = s.customer       (id is the whole primary key of customers)

Every sale has at most one customer. So the memory can keep a copy of customers and group by c.country itself. Then nine
countries go back to PostgreSQL instead of two hundred thousand customers. When customers changes, the copy is dropped.
"""
from sqlglot import exp

from ..postgres import KINDS
from ..simple_questions import name_of, split_and
from .block import SmallJoin
from .tree import both_ways, place_of, schema_of, sources


class SmallJoins:
    """A part of BlockRewriter."""

    def take_small_joins(self):
        """Take every join out of the question that the memory can do itself."""
        big_joins = [join for _, _, join, _ in self.big if join is not None]
        if not self.engine.changes.following or any(join.side for join in big_joins):
            return
        found = True
        while found:                    # one join may only be possible after another one: product -> its group
            found = False
            for node, alias, join in sources(self.select):
                small = self.as_small_join(node, alias, join)
                if small is not None:
                    self.b.small.append(small)
                    self.b.joined |= {column for _, column, _ in small.on if column is not None}
                    self.remove_join(join)
                    found = True
                    break
        self.outer = any(join.side == "LEFT" for join in self.select.args.get("joins") or [])

    def as_small_join(self, node, alias, join):
        """A SmallJoin, or None when this one has to stay in the question."""
        if join is None or alias in self.info_of or not isinstance(node, exp.Table):
            return None
        if join.side not in ("", "LEFT") or join.kind == "CROSS" or join.args.get("using") or join.args.get("on") is None:
            return None
        schema, name = schema_of(node), name_of(node.this)
        if name in self.question.with_names or name in self.engine.tables:
            return None
        columns, key = self.engine.catalog(schema, name)
        if not columns or not key or not self.engine.small.is_small(schema, name):
            return None

        on = [self.key_pair(part, alias, columns) for part in split_and(join.args["on"])]
        if None in on or {pair[0] for pair in on} != set(key) or len(on) != len(key):
            return None                 # it is not joined by its whole key: a row may have two partners

        used = [c for c in self.select.find_all(exp.Column)
                if c.meta.get("own") == alias and c.find_ancestor(exp.Join) is not join]
        if any(columns.get(name_of(c.this)) not in KINDS for c in used):
            return None
        small = SmallJoin(schema, name, alias, join.side == "LEFT", on)
        for c in used:
            column = name_of(c.this)
            small.columns[column] = columns[column]
            c.meta["place"] = f"@{alias}.{column}"
        return small

    def key_pair(self, condition, alias, columns):
        """c.id = s.customer -> ('id', 'customer', None).   x.language = 'E' -> ('language', None, 'E')."""
        if not isinstance(condition, exp.EQ):
            return None
        for mine, other in both_ways(condition):
            if not isinstance(mine, exp.Column) or mine.meta.get("own") != alias:
                continue
            name = name_of(mine.this)
            kind = KINDS.get(columns.get(name))
            if isinstance(other, exp.Literal) and other.is_string and kind == "text":
                return name, None, other.this
            if isinstance(other, exp.Column) and place_of(other) and place_of(other) != self.b.info.date \
                    and kind in ("text", "int") and self.b.kind(place_of(other)) == kind:
                return name, place_of(other), None
        return None

    def keeps_rows(self):
        """Does no JOIN repeat a row? True when every other table is joined by its whole key."""
        for node, alias, join in sources(self.select):
            if alias in self.info_of:
                continue
            if not isinstance(node, exp.Table) or self.question.columns_in(node) is None:
                return False
            key = self.engine.catalog(schema_of(node), name_of(node.this))[1]
            if not key or not set(key) <= self._fixed_columns(alias, join):
                return False
        return True

    def _fixed_columns(self, alias, join):
        """The columns of a table that have one value only for each row: c.id = s.customer fixes id."""
        fixed, conditions = set(), []
        if join is not None:
            fixed |= {name_of(u) for u in join.args.get("using") or []}
            if join.args.get("on") is not None:
                conditions += split_and(join.args["on"])
        if self.select.args.get("where") is not None and (join is None or not join.side):
            conditions += split_and(self.select.args["where"].this)
        for condition in conditions:
            if not isinstance(condition, exp.EQ):
                continue
            for mine, other in both_ways(condition):
                is_mine = isinstance(mine, exp.Column) and mine.meta.get("own") == alias
                if is_mine and not any(c.meta.get("own") == alias for c in other.find_all(exp.Column)):
                    fixed.add(name_of(mine.this))
        return fixed
