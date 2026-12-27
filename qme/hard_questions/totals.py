"""SUM, COUNT, AVG, MIN and MAX, written for the rows of a summary.

One row of the summary stands for many rows of the big table. So

    SUM(amount)     becomes  SUM(s0)                s0: the sums of amount
    COUNT(*)        becomes  SUM(_cnt)              _cnt: how many rows it stands for
    AVG(amount)     becomes  SUM(s0) / SUM(n0)      n0: how many rows had an amount
    SUM(3)          becomes  SUM(3 * _cnt)
"""
from sqlglot import exp

from ..errors import NotForMemory
from ..simple_questions import name_of
from .block import is_small
from .tree import both_ways, is_not_null, place_of, sources

NUMBERS = {"int2": "int4", "int4": "int4", "int8": "int8", "numeric": "numeric"}
NUMBER_RANK = {"int4": 0, "int8": 1, "numeric": 2}
CASTS = {"DECIMAL": "numeric", "NUMERIC": "numeric", "INT": "int4", "BIGINT": "int8"}


class Totals:
    """A part of BlockRewriter."""

    def rewrite_total(self, total):
        if not self.is_attached(total):
            return                                      # count_distinct.py finished this one
        if isinstance(total, (exp.Min, exp.Max)):
            self.rewrite_extreme(total)
        elif isinstance(total, exp.Count):
            self.rewrite_count(total)
        elif isinstance(total, (exp.Sum, exp.Avg)):
            self.rewrite_sum(total)
        elif not isinstance(total, (exp.LogicalAnd, exp.LogicalOr)):
            raise NotForMemory(f"{type(total).sql_name()} needs all the rows")

    def rewrite_extreme(self, total):
        """MIN and MAX of one column. For everything else its columns become groups, and nothing has to change."""
        if total.expressions:
            raise NotForMemory("GREATEST or LEAST")
        name = place_of(total.this) if isinstance(total.this, exp.Column) else None
        if name is None or is_small(name):
            return
        if self.b.info.kinds[name] not in ("int", "decimal", "date"):
            raise NotForMemory(f"the smallest or biggest text ({name})")
        kind = "max" if isinstance(total, exp.Max) else "min"
        total.this.replace(self.measure(f"{kind} {name}", 0))

    def rewrite_count(self, total):
        if isinstance(total.this, exp.Distinct) or total.expressions:
            return                                      # its columns become groups
        if total.this is None or isinstance(total.this, exp.Star):
            rows = self.weight()
        else:
            rows = self.count_of(total.this)
        self.swap(total, self.sum_of(rows, total, "bigint", zero=True))

    def rewrite_sum(self, total):
        if isinstance(total.this, exp.Distinct):
            raise NotForMemory("SUM or AVG of different values")
        number = self.number_type(total.this)
        if number is None:
            raise NotForMemory(f"the type of {total.this.sql()[:30]} is not clear")
        if isinstance(total, exp.Sum):
            self.swap(total, self.sum_of(self.weigh(total.this), total, "bigint" if number == "int4" else "numeric"))
            return
        rows = self.sum_of(self.count_of(total.this), total, "numeric")
        average = exp.Div(this=self.sum_of(self.weigh(total.this), total, "numeric"),
                          expression=exp.func("NULLIF", rows, exp.Literal.number(0)))
        self.swap(total, exp.paren(average))

    # ---------- building blocks
    def swap(self, total, new):
        """Put the new total in the place of the old one, with its FILTER. The result column keeps its name."""
        old = total.parent if isinstance(total.parent, exp.Filter) else total
        if old.parent is self.select and old.arg_key == "expressions":
            new = exp.alias_(new, type(total).__name__.lower(), quoted=True)
        old.replace(new)

    @staticmethod
    def sum_of(what, total, type_, zero=False):
        """SUM(what) with the FILTER of the old total. zero: 0 instead of NULL when there are no rows."""
        out = exp.Sum(this=what)
        if isinstance(total.parent, exp.Filter):
            out = exp.Filter(this=out, expression=total.parent.expression.copy())
        if zero:
            out = exp.func("COALESCE", out, exp.Literal.number(0))
        return exp.cast(out, type_)

    def weight(self):
        """How many rows of the big table a row of the summary stands for."""
        rows = exp.column("_cnt", table=self.b.alias)
        return exp.func("COALESCE", rows, exp.Literal.number(1)) if self.outer else rows

    def measure(self, name, part):
        """A column of the summary. part 0: the sum, or the value.  part 1: how many rows had a value."""
        if name not in self.b.measures:
            self.b.measures.append(name)
        letter = "s" if part == 0 else "n"
        return exp.column(f"_{letter}{self.b.measures.index(name)}", table=self.b.alias)

    def is_big(self, node):
        """Is it a column of the big table?"""
        return isinstance(node, exp.Column) and place_of(node) is not None and not is_small(place_of(node))

    def uses_big_values(self, node):
        """Is a value of the big table used as a number here? A condition in a CASE does not count."""
        if isinstance(node, exp.Column):
            return self.is_big(node)
        if isinstance(node, exp.Case):
            results = [branch.args["true"] for branch in node.args.get("ifs") or []]
            if node.args.get("default") is not None:
                results.append(node.args["default"])
            return any(self.uses_big_values(result) for result in results)
        return any(self.uses_big_values(child) for child in node.iter_expressions())

    def as_measure(self, node):
        """amount - cost -> '="amount" - "cost"', when it only uses numbers of one row of the big table. Or None."""
        if not self.is_row_calculation(node):
            return None
        if isinstance(node, exp.Column):
            return place_of(node)
        node = node.copy()
        while isinstance(node, exp.Paren):
            node = node.this
        holder = exp.paren(node, copy=False)
        for column in list(holder.find_all(exp.Column)):
            column.replace(exp.column(place_of(column), quoted=True))
        return "=" + holder.this.sql(dialect="postgres")

    def is_row_calculation(self, node):
        if isinstance(node, exp.Column):
            return self.is_big(node) and self.b.info.kinds[place_of(node)] in ("int", "decimal")
        if isinstance(node, exp.Literal):
            return not node.is_string and node.this.replace(".", "", 1).isdigit()
        if isinstance(node, exp.Coalesce):
            return all(self.is_row_calculation(part) for part in [node.this] + node.expressions)
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Paren, exp.Neg)):
            return all(self.is_row_calculation(part) for part in node.iter_expressions())
        return False

    # ---------- the two important ones
    def weigh(self, node):
        """SUM(node) over the big table = SUM(weigh(node)) over the summary."""
        if not self.uses_big_values(node):              # the same value for all rows that the summary row stands for
            return exp.Mul(this=exp.paren(node.copy()), expression=self.weight())
        if isinstance(node, exp.Paren):
            return exp.paren(self.weigh(node.this))
        if isinstance(node, exp.Neg):
            return exp.Neg(this=self.weigh(node.this))
        name = self.as_measure(node)
        if name is not None:
            return self.measure(name, 0)
        if isinstance(node, exp.Mul):                   # amount * rate, and the rate comes from a small table
            for big, other in both_ways(node):
                if not self.uses_big_values(other):
                    return exp.Mul(this=exp.paren(self.weigh(big)), expression=exp.paren(other.copy()))
        if isinstance(node, exp.Case):
            return self.in_every_branch(node, self.weigh)
        if isinstance(node, exp.Cast) and node.to.sql("postgres").upper() in ("DECIMAL", "NUMERIC"):
            return exp.cast(self.weigh(node.this), "numeric")
        raise NotForMemory(f"a calculation the memory cannot add up: {node.sql()[:40]}")

    def count_of(self, node):
        """COUNT(node) over the big table = SUM(count_of(node)) over the summary."""
        if isinstance(node, (exp.Paren, exp.Neg)):
            return self.count_of(node.this)
        name = self.as_measure(node)
        if name is not None:
            return self.measure(name, 1)
        if self.is_big(node):                           # a column that is not a number
            return self.measure(f"count {place_of(node)}", 1)
        if not self.uses_big_values(node):
            return exp.Case(ifs=[exp.If(this=is_not_null(node), true=self.weight())])
        if isinstance(node, exp.Cast):
            return self.count_of(node.this)
        if isinstance(node, exp.Mul):
            for big, other in both_ways(node):
                if not self.uses_big_values(other):
                    return exp.Case(ifs=[exp.If(this=is_not_null(other), true=self.count_of(big))])
        if isinstance(node, exp.Case):
            return self.in_every_branch(node, self.count_of)
        raise NotForMemory(f"a calculation the memory cannot count: {node.sql()[:40]}")

    @staticmethod
    def in_every_branch(node, change):
        """CASE WHEN a THEN x ELSE y END -> CASE WHEN a THEN change(x) ELSE change(y) END."""
        parts = {"ifs": [exp.If(this=branch.this.copy(), true=change(branch.args["true"])) for branch in node.args["ifs"]]}
        if node.args.get("this") is not None:
            parts["this"] = node.this.copy()
        default = node.args.get("default")
        if default is not None and not isinstance(default, exp.Null):
            parts["default"] = change(default)
        return exp.Case(**parts)

    # ---------- types
    def number_type(self, node):
        """int4, int8 or numeric. The SUM of an int4 is a bigint, and dividing whole numbers cuts the rest off."""
        def widest(nodes):
            found = [self.number_type(n) for n in nodes if not isinstance(n, exp.Null)]
            return None if not found or None in found else max(found, key=NUMBER_RANK.get)
        if isinstance(node, exp.Column):
            return self.column_number_type(node)
        if isinstance(node, exp.Literal):
            if node.is_string:
                return None
            if "." in node.this:
                return "numeric"
            return "int4" if int(node.this) < 2**31 else "int8"
        if isinstance(node, (exp.Paren, exp.Neg, exp.Nullif)):
            return self.number_type(node.this)
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div)):
            return widest([node.this, node.expression])
        if isinstance(node, exp.Coalesce):
            return widest([node.this] + node.expressions)
        if isinstance(node, exp.Case):
            results = [branch.args["true"] for branch in node.args["ifs"]]
            if node.args.get("default") is not None:
                results.append(node.args["default"])
            return widest(results)
        if isinstance(node, exp.Cast):
            return CASTS.get(node.to.sql("postgres").upper())
        return None

    def column_number_type(self, column):
        if column.meta.get("own") is None:
            return None
        name = place_of(column)
        if name is None:                                # a column of a small table that stays in the question
            for node, alias, _ in sources(self.select):
                if alias == column.meta["own"] and isinstance(node, exp.Table):
                    return NUMBERS.get((self.question.columns_in(node) or {}).get(name_of(column.this)))
            return None
        if is_small(name):
            return NUMBERS.get(self.b.small_type(name))
        kind = self.b.info.kinds[name]
        if kind == "decimal":
            return "numeric"
        if kind == "int":
            return "int8" if name in self.b.info.wide else "int4"
        return None
