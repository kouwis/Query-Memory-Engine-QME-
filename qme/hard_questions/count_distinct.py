"""COUNT(DISTINCT x) cannot be added up: a customer of January and February is one customer, not two.

The simple way always works: x becomes a column of the summary, and PostgreSQL counts the different values. In three
cases the memory can do better, and far fewer rows go back to PostgreSQL:

    1. x is the key of the table                    every row is a new value, so we count rows
    2. x is the key of heads joined with lines      the summary keeps the number of heads in every group
    3. every other column is in GROUP BY            the memory counts the different values itself
"""
import sqlglot
from sqlglot import exp

from ..errors import NotForMemory
from ..tables import JoinedTables
from .tree import place_of, sources


class CountDistinct:
    """A part of BlockRewriter."""

    def finish_distinct(self, totals):
        info = self.b.info
        found = {}                                      # column -> [(the COUNT, the column inside it)]
        for total in totals:
            if isinstance(total, exp.Count) and isinstance(total.this, exp.Distinct) and len(total.this.expressions) == 1:
                inside = total.this.expressions[0]
                if isinstance(inside, exp.Column) and place_of(inside):
                    found.setdefault(place_of(inside), []).append((total, inside))

        in_memory = []                                  # case 3
        for name, counts in found.items():
            inside = {id(column) for _, column in counts}
            used_elsewhere = [c for c in self.select.find_all(exp.Column) if place_of(c) == name and id(c) not in inside]
            if isinstance(info, JoinedTables) and name in [detail_column for detail_column, _ in info.pairs]:
                self.count_heads(name, counts, used_elsewhere)
            elif not isinstance(info, JoinedTables) and name in info.primary:
                self.count_rows(name, counts)
            elif not used_elsewhere and self.can_count_in_memory(counts):
                in_memory.append((name, counts))

        if in_memory and self.one_row_per_group({name for name, _ in in_memory}):
            for name, counts in in_memory:
                column = f"{self.b.alias}._d{len(self.b.counted)}"
                self.b.counted.append(name)
                for total, _ in counts:
                    self.swap(total, sqlglot.parse_one(f"COALESCE(MAX({column}), 0)", read="postgres"))

    # ---------- case 1
    def count_rows(self, name, counts):
        """The key may have a second column, like the client in SAP tables. It must have one value only."""
        info = self.b.info
        rest = set(info.primary) - {name}
        if len(rest) != 1 or info.distinct.get(next(iter(rest)), 9) > 2 or not self.keeps_rows():
            return
        self.b.single |= rest                           # checked again with the real rows, see answerer.py
        for total, _ in counts:
            self.swap(total, self.sum_of(self.weight(), total, "bigint", zero=True))

    # ---------- case 2
    def count_heads(self, name, counts, used_elsewhere):
        """COUNT(DISTINCT invoice number), when invoices are joined with their lines."""
        b, info = self.b, self.b.info
        grouped = self.grouped_columns()
        in_totals = self.columns_in_plain_totals()
        line_columns = {place_of(c) for c in self.select.find_all(exp.Column)
                        if place_of(c) in info.detail_columns and id(c) not in in_totals}
        for condition in b.filters:
            for column in condition.find_all(exp.Column):
                if column.name in info.detail_columns:
                    if not isinstance(condition, exp.EQ):
                        raise NotForMemory(f"counts heads and filters the lines by several values of {column.name}")
                    line_columns.add(column.name)
                    grouped.add(column.name)            # one value only, that is as good as a group

        joined_by_key = {head_column for _, head_column in info.pairs} == set(info.head.primary)
        one_group_per_head = line_columns <= grouped and (self.is_plain_group() or not line_columns)
        if used_elsewhere or info.by[0] != "head" or not one_group_per_head or not self.keeps_rows() or not joined_by_key:
            raise NotForMemory(f"COUNT(DISTINCT {name}): one head may be in several groups")
        b.exact = line_columns
        b.single |= {detail_column for detail_column, _ in info.pairs} - {name}
        for total, _ in counts:
            self.swap(total, self.sum_of(self.measure("docs", 0), total, "bigint", zero=True))

    # ---------- case 3
    def can_count_in_memory(self, counts):
        only_big_tables = len(sources(self.select)) == len(self.info_of)
        has_filter = any(isinstance(total.parent, exp.Filter) for total, _ in counts)
        return self.is_plain_group() and only_big_tables and not has_filter and not self.has_inner_question()

    def has_inner_question(self):
        return any(q.find_ancestor(exp.Select) is self.select for q in self.select.find_all(exp.Subquery, exp.Exists))

    def one_row_per_group(self, counted):
        """Is every column that is left a group? Then the summary sends one row for each group."""
        grouped, in_totals = self.grouped_columns(), self.columns_in_plain_totals()
        for column in self.select.find_all(exp.Column):
            name = place_of(column)
            if name is None or name in counted or name in grouped or id(column) in in_totals:
                continue
            if name == self.b.info.date and self.groups_tell_month():
                continue
            return False
        return True

    # ---------- helpers
    def is_plain_group(self):
        """GROUP BY without ROLLUP, CUBE or GROUPING SETS."""
        group = self.select.args.get("group")
        if group and any(group.args.get(key) for key in ("rollup", "cube", "grouping_sets", "totals")):
            return False
        return not any(isinstance(g, (exp.Rollup, exp.Cube, exp.GroupingSets)) for g in self.groups)

    def grouped_columns(self):
        """The columns that are a group themselves: GROUP BY city, but not GROUP BY upper(city)."""
        return {place_of(g) for g in self.groups if isinstance(g, exp.Column) and place_of(g)}

    def columns_in_plain_totals(self):
        """SUM(p.amount), COUNT(*), AVG(p.amount): these columns do not have to be a group."""
        out = set()
        for total in self.inside(exp.AggFunc):
            is_plain = not total.find(exp.Case, exp.Filter) and not isinstance(total.parent, exp.Filter)
            if is_plain and not isinstance(total.this, exp.Distinct):
                out |= {id(column) for column in total.find_all(exp.Column)}
        return out

    def groups_tell_month(self):
        """Do the groups tell the month of a row, with its year?"""
        known = set()
        for g in self.groups:
            for column in g.find_all(exp.Column):
                if place_of(column) == self.b.info.date:
                    known |= self.date_level(column)[1]
        return "month" in known or {"year", "month number"} <= known
