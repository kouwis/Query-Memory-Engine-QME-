"""Writes one SELECT with a big table again, so that it reads the rows of a summary."""
from datetime import date

import sqlglot
from sqlglot import exp

from ..errors import NotForMemory
from ..moments import first_and_last, use_days
from ..simple_questions import MONTH_UNITS, conditions_of, name_of, split_and
from ..tables import JoinedTables
from .block import Block
from .count_distinct import CountDistinct
from .small_joins import SmallJoins
from .totals import Totals
from .tree import place_of


class BlockRewriter(SmallJoins, CountDistinct, Totals):
    """Every column in the tree gets notes in column.meta:

        own     the name of its table in this SELECT, or None
        place   its name in the summary, when it is a column of the big table
    """

    def __init__(self, question, select, big, number):
        self.question, self.engine = question, question.engine
        self.select, self.big, self.number = select, big, number
        self.info_of = {alias: info for _, alias, _, info in big}
        self.b = Block(select, alias=big[0][1])
        self.joins = select.args.get("joins") or []
        self.outer = any(join.side == "LEFT" for join in self.joins)

    def rewrite(self):
        """Returns the Block. The tree of the question is changed on the way."""
        self.refuse_special()
        self.note_owners()
        self.keep_days_only()
        self.groups = self.read_groups()
        totals = self.find_totals()
        self.refuse_plain_rows(totals)

        conditions = self.conditions()
        if len(self.big) == 1:
            self.b.info = self.big[0][3]
        else:
            conditions = self.join_heads(conditions)
        for column in self.select.find_all(exp.Column):
            if column.meta.get("own") in self.info_of:
                column.meta["place"] = self.name_in_summary(column.meta["own"], name_of(column.this))

        self.take_small_joins()
        self.take_conditions(conditions)
        if any(column.meta.get("moment") for column in self.select.find_all(exp.Column)):
            raise NotForMemory("a limit that may cut a day in two")
        self.finish_distinct(totals)
        for total in totals:
            self.rewrite_total(total)
        for column in [c for c in self.select.find_all(exp.Column) if place_of(c)]:
            self.show_column(column)
        self.show_using_columns()
        self.put_summary_in()
        return self.b

    # ---------- first look
    def refuse_special(self):
        select = self.select
        for join in self.joins:
            if join.side in ("RIGHT", "FULL") or join.args.get("method"):
                raise NotForMemory("RIGHT, FULL or NATURAL JOIN with the big table itself")
        distinct = select.args.get("distinct")
        if any(select.args.get(key) for key in ("laterals", "sample", "into", "qualify", "connect")) \
                or (distinct and distinct.args.get("on")):
            raise NotForMemory("DISTINCT ON, LATERAL or TABLESAMPLE")
        for e in select.expressions:
            if isinstance(e, exp.Star) or (isinstance(e, exp.Column) and isinstance(e.this, exp.Star)):
                raise NotForMemory("shows whole rows")

    def note_owners(self):
        """Every column remembers which table it belongs to."""
        select = self.select
        result_names = {e.alias.lower() for e in select.expressions if isinstance(e, exp.Alias)}
        for column in select.find_all(exp.Column):
            column.meta.clear()
            in_order_by = isinstance(column.parent, exp.Ordered) and column.parent.parent.parent is select
            if in_order_by and not column.table and column.name.lower() in result_names:
                continue                                # ORDER BY the name of a result
            home = self.question.owner(column)
            if home:
                home_select, alias = home
                column.meta["known"] = True
                column.meta["own"] = alias if home_select is select else None

    def keep_days_only(self):
        """A date column with a time in it: from here on it is a date, see moments.py."""
        for column in list(self.select.find_all(exp.Column)):
            info = self.info_of.get(column.meta.get("own"))
            if info is not None and info.moment and name_of(column.this) == info.date:
                use_days(column, info, worked_out_later=True)

    def read_groups(self):
        """The real expressions behind GROUP BY 1 and GROUP BY month."""
        group = self.select.args.get("group")
        if not group:
            return []
        out = []
        for g in group.expressions:
            if isinstance(g, exp.Literal) and not g.is_string:
                e = self.select.expressions[int(g.this) - 1]
                g = e.this if isinstance(e, exp.Alias) else e
            elif isinstance(g, exp.Column) and not g.table and not g.meta.get("known"):
                for e in self.select.expressions:
                    if isinstance(e, exp.Alias) and e.alias.lower() == g.name.lower():
                        g = e.this
                        break
            out.append(g)
        return out

    def find_totals(self):
        """SUM, COUNT ... of this SELECT, without those that belong to a window: SUM(x) OVER (...)."""
        out = []
        for total in self.inside(exp.AggFunc):
            parent = total.parent
            if isinstance(parent, exp.Filter):
                parent = parent.parent
            if not isinstance(parent, exp.Window):
                out.append(total)
        return out

    def refuse_plain_rows(self, totals):
        select, parent = self.select, self.select.parent
        if select.args.get("group") or totals or select.args.get("distinct"):
            return
        if isinstance(parent, exp.Subquery):
            parent = parent.parent
        if not isinstance(parent, (exp.In, exp.Exists)):        # EXISTS (SELECT ...) needs no totals
            raise NotForMemory("shows rows, nothing is added up")

    def inside(self, kind):
        """All nodes of this kind in this SELECT, but not in the questions inside it."""
        out = []

        def walk(node):
            for child in node.iter_expressions():
                if isinstance(child, exp.Subquery) or (isinstance(child, exp.Query) and not isinstance(child, exp.Table)):
                    continue
                if isinstance(child, kind):
                    out.append(child)
                walk(child)
        walk(self.select)
        return out

    def is_attached(self, node):
        """Is this node still a part of the SELECT, or did we take it out?"""
        while node is not None:
            if node is self.select:
                return True
            node = node.parent
        return False

    def name_in_summary(self, alias, column):
        info = self.info_of[alias]
        if column not in info.kinds:
            raise NotForMemory(f"no column called {column}")
        if not isinstance(self.b.info, JoinedTables):
            return column
        side = "head" if info.key == self.b.info.head.key else "detail"
        return self.b.info.names[side, column]

    # ---------- conditions
    def conditions(self):
        """All conditions that every row of the big table must fulfil: [(node, its JOIN or None)]."""
        out = []
        big_joins = [join for _, _, join, _ in self.big if join is not None]
        if not any(join.side for join in big_joins):
            out += [(part, None) for part in conditions_of(self.select)]
        for join in self.joins:
            on = join.args.get("on")
            is_big = any(join is j for j in big_joins)
            if on is None or (join.side == "LEFT" and not is_big):
                continue
            out += [(part, join) for part in split_and(on)]
        return out

    def drop_condition(self, node, join):
        """Take a condition out of the question: the memory takes care of it."""
        if join is not None:
            left = [part for part in split_and(join.args["on"]) if part is not node]
            join.set("on", exp.and_(*left, copy=False) if left else None)
            return
        where = self.select.args["where"]
        left = [part for part in split_and(where.this) if part is not node]
        if left:
            where.set("this", exp.and_(*left, copy=False))
        else:
            self.select.set("where", None)

    def take_conditions(self, conditions):
        """Conditions on the date choose the months. Simple conditions on one column go to the memory."""
        b = self.b
        for node, join in conditions:
            if not self.is_attached(node):
                continue
            columns = list(node.find_all(exp.Column))
            if not columns or not all(place_of(c) for c in columns) or node.find(exp.Select, exp.AggFunc, exp.Window):
                continue
            names = {place_of(c) for c in columns}
            if len(names) != 1:
                continue
            name = names.pop()
            condition = node.copy()
            if name == b.info.date:
                self.note_limits(condition)
                for column in list(condition.find_all(exp.Column)):
                    column.replace(exp.column("d"))
                b.dates.append(condition.sql(dialect="postgres"))
            elif self.is_simple(node, b.kind(name)):
                for column in list(condition.find_all(exp.Column)):
                    column.replace(exp.column(name, quoted=True))
                b.filters.append(condition)
                b.hidden.add(name)
            else:
                continue
            self.drop_condition(node, join)

    def note_limits(self, condition):
        """created_at >= now() - interval '7 days' is only right for a whole day when it is the same at both ends."""
        for column in [c for c in condition.find_all(exp.Column) if c.meta.get("moment")]:
            ends = []
            for end in first_and_last("d", self.b.info):
                limit = column.parent.copy()
                for same in list(limit.find_all(exp.Column)):
                    same.replace(sqlglot.parse_one(end, read="postgres"))
                ends.append(limit.sql(dialect="postgres"))
            self.b.limits.append(tuple(ends))
        for column in [c for c in condition.find_all(exp.Column) if c.meta.get("moment")]:
            column.replace(sqlglot.parse_one(first_and_last("d", self.b.info)[0], read="postgres"))

    def is_simple(self, node, kind):
        """Does this condition mean exactly the same in DuckDB and in PostgreSQL?"""
        def fixed(value):
            if not isinstance(value, exp.Literal):
                return False
            return value.is_string if kind == "text" else kind == "int" and value.this.isdigit()
        if isinstance(node, (exp.Paren, exp.Not)):
            return self.is_simple(node.this, kind)
        if isinstance(node, (exp.And, exp.Or)):
            return self.is_simple(node.this, kind) and self.is_simple(node.expression, kind)
        if not isinstance(node.this, exp.Column):
            return False
        if isinstance(node, exp.Is):
            return isinstance(node.expression, exp.Null)
        if isinstance(node, (exp.EQ, exp.NEQ)):
            return fixed(node.expression)
        if isinstance(node, (exp.GT, exp.GTE, exp.LT, exp.LTE)):
            return kind == "int" and fixed(node.expression)
        if isinstance(node, exp.In):
            return bool(node.expressions) and all(fixed(value) for value in node.expressions)
        return False

    # ---------- two big tables: heads and their lines
    def join_heads(self, conditions):
        """Two big tables that are joined by a key are seen as one. Returns the conditions that are left."""
        if len(self.big) > 2 or self.big[0][3].key == self.big[1][3].key:
            raise NotForMemory("the big table more than once, or three big tables")
        if any(join is not None and join.side for _, _, join, _ in self.big):
            raise NotForMemory("LEFT JOIN between two big tables")
        (_, first_alias, _, first), (_, second_alias, _, second) = self.big

        pairs, left = set(), []                         # pairs: (column of the first, column of the second)
        for node, join in conditions:
            if isinstance(node, exp.EQ) and isinstance(node.this, exp.Column) and isinstance(node.expression, exp.Column):
                sides = {c.meta.get("own"): name_of(c.this) for c in (node.this, node.expression)}
                if set(sides) == {first_alias, second_alias}:
                    pairs.add((sides[first_alias], sides[second_alias]))
                    self.drop_condition(node, join)
                    continue
            left.append((node, join))
        for _, _, join, _ in self.big:
            for column in (join.args.get("using") or []) if join is not None else []:
                name = name_of(column)
                if name in first.kinds and name in second.kinds:
                    pairs.add((name, name))
        if not pairs:
            raise NotForMemory("two big tables that are not joined by a key")

        # the table with fewer rows has the heads
        if self.engine.rows_of(first) <= self.engine.rows_of(second):
            head, head_alias, detail, detail_alias = first, first_alias, second, second_alias
            pairs = {(b, a) for a, b in pairs}
        else:
            head, head_alias, detail, detail_alias = second, second_alias, first, first_alias

        # both have a date. Which one does the question use more often?
        uses = {"head": 0, "detail": 0}
        for column in self.select.find_all(exp.Column):
            if column.meta.get("own") == head_alias and name_of(column.this) == head.date:
                uses["head"] += 1
            if column.meta.get("own") == detail_alias and name_of(column.this) == detail.date:
                uses["detail"] += 1
        by = ("detail", detail.date) if uses["detail"] > uses["head"] else ("head", head.date)
        self.b.info = self.engine.join(detail, head, sorted(pairs), by)
        return left

    # ---------- the columns that stay in the question
    def show_column(self, column):
        """A column outside of a total: the summary has to show it."""
        b, name = self.b, place_of(column)
        if b.kind(name) == "other":
            raise NotForMemory(f"{name} has a type the memory does not keep")
        if name == b.info.date:
            b.shows_date = True
            if self.date_level(column)[0] == "day":
                b.day = True
        else:
            b.dims.add(name)
        new = exp.column(b.sent_name(name), table=b.alias, quoted=True)
        if column.parent is self.select and column.arg_key == "expressions":
            new = exp.alias_(new, column.name, quoted=True)         # the result keeps its name
        column.replace(new)

    def show_using_columns(self):
        """JOIN ... USING (x) needs the column x in the summary."""
        big_joins = [join for _, _, join, _ in self.big[1:]]
        for join in self.select.args.get("joins") or []:
            if any(join is j for j in big_joins):
                continue
            for column in join.args.get("using") or []:
                name = name_of(column)
                if any(info.moment and name == info.date for info in self.info_of.values()):
                    raise NotForMemory(f"joined by the time in {name}")
                if any(name in info.kinds for info in self.info_of.values()):
                    if self.b.info.kinds[name] == "other":
                        raise NotForMemory(f"{name} has a type the memory does not keep")
                    self.b.dims.add(name)

    @staticmethod
    def date_level(column):
        """How exactly is the date needed here? ('month' or 'day', what a group with it tells about a row).

        The month is enough for EXTRACT(YEAR FROM d), date_trunc('month', d), to_char(d, 'YYYY-MM') and d >= the 1st.
        """
        parent = column.parent
        if isinstance(parent, exp.Cast) and parent.to.sql("postgres").upper() in ("DATE", "TIMESTAMP", "TIMESTAMPTZ"):
            column, parent = parent, parent.parent

        if isinstance(parent, exp.Extract) and parent.expression is column:
            unit = parent.this.name.upper()
            if unit in MONTH_UNITS:
                return "month", {{"YEAR": "year", "QUARTER": "quarter number", "MONTH": "month number"}[unit]}

        if isinstance(parent, (exp.TimestampTrunc, exp.DateTrunc)) and parent.this is column and parent.args.get("unit"):
            unit = parent.args["unit"].name.upper()
            if unit in MONTH_UNITS:
                return "month", {"month", "year"} if unit == "MONTH" else {unit.lower()}

        if isinstance(parent, exp.TimeToStr) and parent.this is column and isinstance(parent.args.get("format"), exp.Literal):
            text = parent.args["format"].name
            rest = text.replace("%Y", "").replace("%m", "")
            if not any(letter.isalpha() or letter == "%" for letter in rest):
                if "%Y" in text and "%m" in text:
                    return "month", {"year", "month"}
                return "month", {"year"} if "%Y" in text else {"month number"}

        if isinstance(parent, (exp.GTE, exp.LT)) and parent.this is column:
            other = parent.expression
            while isinstance(other, exp.Cast):
                other = other.this
            try:
                if isinstance(other, exp.Literal) and other.is_string and date.fromisoformat(other.this).day == 1:
                    return "month", set()
            except ValueError:
                pass                                    # not a date
        return "day", {"day", "month", "year"}

    # ---------- the last step
    def put_summary_in(self):
        """_memory_0 takes the place of the big table."""
        select = self.select
        summary = exp.alias_(exp.to_table(f"_memory_{self.number}"), self.b.alias, table=True)
        stays = next((one for one in self.big if one[2] is None), self.big[0])
        for one in self.big:
            join = one[2]
            if one is stays or join is None:
                continue
            if join.args.get("on") is not None:         # the conditions of its JOIN still count
                select.where(join.args["on"].copy(), copy=False)
            self.remove_join(join)

        join = stays[2]
        if join is None:
            select.args["from_"].set("this", summary)
            return
        join.set("this", summary)
        if join.args.get("on") is None and not join.args.get("using"):
            if join.side:
                join.set("on", exp.true())
            else:
                join.set("kind", "CROSS")

    def remove_join(self, join):
        self.select.args["joins"].remove(join)
        if not self.select.args["joins"]:
            self.select.set("joins", None)
