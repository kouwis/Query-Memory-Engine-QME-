"""Understand a simple question: one table, sums and counts, GROUP BY, WHERE.

read_question() returns a Question when the memory can answer it. If not, it raises NotForMemory with the reason, and
then hard_questions/ has a look. Everything that is not on the short list below is refused, so a wrong answer is not
possible because of something we did not think of.
"""
import calendar
import re
from dataclasses import dataclass
from datetime import date
from functools import cached_property

import sqlglot
from sqlglot import exp

from .errors import NotForMemory
from .moments import use_days
from .tables import TableInfo

MONTH = "_month"                # every summary has this column: the first day of the month
MONTH_UNITS = ("YEAR", "QUARTER", "MONTH")
ALLOWED_PARTS = {"expressions", "from_", "where", "group", "order", "limit"}
COMPARE = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
TURNED_ROUND = {exp.GT: exp.LT, exp.LT: exp.GT, exp.GTE: exp.LTE, exp.LTE: exp.GTE}     # 5 < x is x > 5


@dataclass
class Question:
    sql: str
    table: TableInfo
    tree: exp.Select            # the same question, written for the memory
    dims: set[str]              # columns to group by or to filter on
    measures: set[str]          # columns that are added up
    names: list[str]            # names of the result's columns
    moments: list[int]          # positions where PostgreSQL shows a time beside the date
    days: int = 0               # how many days it asks about
    alone: float = None         # seconds without QME, when somebody already knows it
    plan: object = None         # what the time budget decided for it
    saves: float = None         # how long PostgreSQL alone would have needed

    @property
    def shape(self):
        return "+".join(sorted(self.dims)) + "|" + "+".join(sorted(self.measures))

    @cached_property
    def shown(self):
        """The columns it groups by. The other ones in dims are only there for a filter."""
        parts = list(self.tree.expressions)
        for key in ("group", "order"):
            if self.tree.args.get(key):
                parts.append(self.tree.args[key])
        names = {column.name for part in parts for column in part.find_all(exp.Column)}
        return names & self.dims

    @cached_property
    def filter(self):
        """Its conditions, without those about the date."""
        about_date = {MONTH, self.table.date}
        return [p for p in conditions_of(self.tree) if not {c.name for c in p.find_all(exp.Column)} & about_date]

    @cached_property
    def work(self):
        """What the database has to do for it. Two questions with the same work take about the same time."""
        def without_values(node):
            return exp.Placeholder() if isinstance(node, exp.Literal) else node
        filters = sorted(part.transform(without_values).sql() for part in self.filter)
        month = "month+" if self.by_month else ""
        return month + "+".join(sorted(self.shown)) + " if " + " and ".join(filters) + "|" + "+".join(sorted(self.measures))

    @cached_property
    def by_month(self):
        """Does the answer itself need the month? "WHERE date is in 2026" only chooses which months to read."""
        tree = self.tree.copy()
        only_these_months(tree)
        return MONTH in tree.sql()


# ---------- helpers that other files use too
def conditions_of(tree):
    """WHERE a AND b AND c -> [a, b, c]."""
    where = tree.args.get("where")
    if where is None:
        return []
    return split_and(where.this)


def split_and(node):
    return list(node.flatten()) if isinstance(node, exp.And) else [node]


def only_these_months(tree):
    """Take away the conditions that only choose months. For rows that were read from exactly those months."""
    if tree.args.get("where") is None:
        return
    left = [p for p in conditions_of(tree) if {c.name for c in p.find_all(exp.Column)} != {MONTH}]
    tree.set("where", exp.Where(this=exp.and_(*left)) if left else None)


def name_of(node):
    """The name as PostgreSQL sees it: Sales is sales, but "Sales" stays Sales."""
    if isinstance(node, exp.Identifier) and node.args.get("quoted"):
        return node.name
    return node.name.lower()


def used_parts(node):
    """The parts of a node that are not empty."""
    return {key for key, value in node.args.items() if value}


def only_select(sql):
    """Questions only: one statement, and it must not change anything."""
    try:
        trees = [tree for tree in sqlglot.parse(sql, read="postgres") if tree is not None]
    except sqlglot.errors.SqlglotError as problem:
        raise ValueError(f"this SQL was not understood, so it was not sent: {problem}") from None
    if len(trees) != 1 or not isinstance(trees[0], exp.Query):
        raise ValueError("QME only takes one SELECT")
    for node in trees[0].walk():
        if isinstance(node, (exp.DML, exp.DDL, exp.Into, exp.Command)) and not isinstance(node, exp.Query):
            raise ValueError("QME only takes a SELECT that changes nothing")
    return trees[0]


def find_table(tree, tables):
    """The one table of a simple question, or None."""
    found = list(tree.find_all(exp.Table))
    if len(found) != 1 or not isinstance(found[0].this, exp.Identifier) or found[0].args.get("catalog"):
        return None
    info = tables.get(name_of(found[0].this))
    schema = found[0].args.get("db")
    if info is None or (schema and name_of(schema) != info.schema):
        return None
    return info


def read_question(sql, tree, tables):
    return SimpleReader(sql, tree.copy(), tables).read()


# ---------- the reader
class SimpleReader:
    """Goes through one question and writes every part again for the memory.

        SELECT c15, SUM(amount) FROM sales WHERE sale_date >= '2026-01-01' GROUP BY c15
    becomes
        SELECT "c15", SUM("s_amount") FROM sales WHERE _month >= '2026-01-01' GROUP BY "c15"
    """

    def __init__(self, sql, tree, tables):
        self.sql, self.tree, self.tables = sql, tree, tables
        self.dims, self.measures = set(), set()
        self.totals = 0                         # how many SUM and COUNT are in it

    def read(self):
        tree = self.tree
        if type(tree) is not exp.Select:
            raise NotForMemory("not a simple SELECT")
        special = used_parts(tree) - ALLOWED_PARTS
        if special:
            raise NotForMemory("uses " + ", ".join(sorted(part.strip("_") for part in special)))
        if len(list(tree.find_all(exp.Select))) != 1:
            raise NotForMemory("a question inside a question")

        self.info = find_table(tree, self.tables)
        if self.info is None:
            raise NotForMemory("more than one table, or a table QME does not know")
        self.check_table(tree.find(exp.Table))

        # GROUP BY and ORDER BY may use the names that are given in the SELECT
        self.given = {name_of(e.args["alias"]): e.this for e in tree.expressions if isinstance(e, exp.Alias)}
        names = [self.result_name(e) for e in tree.expressions]
        if self.info.moment:
            for column in list(tree.find_all(exp.Column)):
                if isinstance(column.this, exp.Identifier) and name_of(column.this) == self.info.date \
                        and not self.is_given_name(column):
                    use_days(column, self.info)
            self.given = {name_of(e.args["alias"]): e.this for e in tree.expressions if isinstance(e, exp.Alias)}
        moments = []
        for i, e in enumerate(tree.expressions):
            inside = e.this if isinstance(e, exp.Alias) else e
            if isinstance(inside, (exp.TimestampTrunc, exp.DateTrunc)):
                moments.append(i)

        tree.set("expressions", [self.item(e) for e in tree.expressions])
        if tree.args.get("group"):
            self.read_group(tree.args["group"])
        if tree.args.get("where"):
            tree.args["where"].set("this", self.condition(tree.args["where"].this))
        if tree.args.get("order"):
            for part in tree.args["order"].expressions:
                self.read_order(part)
        if tree.args.get("limit"):
            self.check_limit(tree.args["limit"])
        if not self.totals:
            raise NotForMemory("nothing is added up")
        return Question(self.sql, self.info, tree, self.dims, self.measures, names, moments)

    def is_given_name(self, column):
        """ORDER BY created_at, when the SELECT says: created_at::date AS created_at."""
        return isinstance(column.parent, exp.Ordered) and not column.table and name_of(column.this) in self.given

    def check_table(self, table):
        if used_parts(table) - {"this", "db", "alias"}:
            raise NotForMemory("special table options")
        self.table_name = self.info.name.lower()
        if table.args.get("alias"):
            if table.args["alias"].args.get("columns"):
                raise NotForMemory("special table options")
            self.table_name = table.alias.lower()

    def check_limit(self, limit):
        is_plain = type(limit) is exp.Limit and isinstance(limit.expression, exp.Literal)
        if not is_plain or used_parts(limit) - {"expression"}:
            raise NotForMemory("a special LIMIT")
        if not self.tree.args.get("order"):
            raise NotForMemory("LIMIT without ORDER BY")

    # ---------- SELECT
    def item(self, node):
        if isinstance(node, exp.Alias):
            return exp.alias_(self.item(node.this), node.alias, quoted=True)
        if isinstance(node, (exp.Sum, exp.Count)):
            return self.total(node)
        return self.value(node)

    def total(self, node):
        """SUM(amount) and COUNT(amount), written for the memory."""
        if node.expressions:
            raise NotForMemory("a count of several columns")
        self.totals += 1
        if isinstance(node, exp.Count) and isinstance(node.this, exp.Star):
            return sqlglot.parse_one("COALESCE(SUM(_cnt), 0)")
        name = self.column(node.this)
        kind = self.info.kinds[name]
        if kind not in ("int", "decimal"):
            if isinstance(node, exp.Sum):
                raise NotForMemory(f"{name} is a {kind} column, its sum is not exact")
            raise NotForMemory(f"COUNT({name}) is only kept for number columns")
        self.measures.add(name)
        if isinstance(node, exp.Count):
            return sqlglot.parse_one(f'COALESCE(SUM("n_{name}"), 0)')
        return sqlglot.parse_one(f'CASE WHEN SUM("n_{name}") > 0 THEN SUM("s_{name}") END')

    def result_name(self, node):
        """The name that PostgreSQL gives to a column of the result."""
        if isinstance(node, exp.Alias):
            return name_of(node.args["alias"])
        if isinstance(node, exp.Column):
            return node.name
        if isinstance(node, exp.Cast):
            return self.result_name(node.this)
        if isinstance(node, exp.Extract):
            return "extract"
        if isinstance(node, (exp.TimestampTrunc, exp.DateTrunc)):
            return "date_trunc"
        if isinstance(node, (exp.Date, exp.TsOrDsToDate)):
            return "date"
        return type(node).__name__.lower()

    # ---------- GROUP BY and ORDER BY
    def read_group(self, group):
        if used_parts(group) - {"expressions"}:
            raise NotForMemory("special GROUP BY")
        parts = []
        for part in group.expressions:
            if isinstance(part, exp.Literal) and not part.is_string:            # GROUP BY 1
                if not 1 <= int(part.this) <= len(self.tree.expressions):
                    raise NotForMemory("GROUP BY a number that is not there")
                parts.append(part)
                continue
            if isinstance(part, exp.Column) and not part.table:                 # GROUP BY city
                name = name_of(part.this)
                if name not in self.info.kinds and name in self.given:
                    part = self.given[name].copy()
            parts.append(self.value(part))
        group.set("expressions", parts)
        # a group whose rows were all deleted must not come back with a zero
        self.tree.set("having", exp.Having(this=sqlglot.parse_one("SUM(_cnt) > 0")))

    def read_order(self, part):
        node = part.this
        sorted_by = None                        # the column behind it
        if isinstance(node, exp.Column) and not node.table and name_of(node.this) in self.given:
            sorted_by = self.given[name_of(node.this)]
            part.set("this", exp.column(self.alias_of(node), quoted=True))
        elif isinstance(node, exp.Literal) and not node.is_string and 1 <= int(node.this) <= len(self.tree.expressions):
            shown = self.tree.expressions[int(node.this) - 1]
            shown = shown.this if isinstance(shown, exp.Alias) else shown
            if isinstance(shown, exp.Column) and self.info.kinds.get(shown.name) == "text":
                raise NotForMemory("sorted by text, each database sorts text its own way")
        else:
            sorted_by = node
            part.set("this", self.item(node.copy()))
        if isinstance(sorted_by, exp.Column) and self.info.kinds[self.column(sorted_by)] == "text":
            raise NotForMemory("sorted by text, each database sorts text its own way")

    def alias_of(self, node):
        wanted = name_of(node.this).lower()
        for e in self.tree.expressions:
            if isinstance(e, exp.Alias) and e.alias.lower() == wanted:
                return e.alias

    # ---------- one value: a column, or the year, quarter or month of the date
    def column(self, node):
        if not isinstance(node, exp.Column) or not isinstance(node.this, exp.Identifier):
            raise NotForMemory(f"a calculation inside the question: {node.sql()[:40]}")
        if node.args.get("db") or (node.table and node.table.lower() != self.table_name):
            raise NotForMemory("a column of another table")
        name = name_of(node.this)
        if name not in self.info.kinds:
            raise NotForMemory(f"no column called {node.name}")
        return name

    def value(self, node):
        part = self.month_part(node)
        if part is not None:
            return part
        name = self.column(node)
        if self.info.kinds[name] == "other":
            raise NotForMemory(f"{name} has a type the memory does not keep")
        self.dims.add(name)
        return exp.column(name, quoted=True)

    def month_part(self, node):
        """YEAR, QUARTER and MONTH of the date need only the month of a row. None: it is something else."""
        if isinstance(node, exp.Cast) and node.to.this == exp.DataType.Type.DATE:       # date_trunc('month', d)::date
            part = self.month_part(node.this)
            return part if isinstance(part, exp.Cast) else None

        cut = False                             # date_trunc cuts, EXTRACT gives a number
        if isinstance(node, exp.Extract):
            unit, inside = node.this.name.upper(), node.expression
        elif type(node) in (exp.Year, exp.Quarter, exp.Month):
            unit, inside = type(node).__name__.upper(), node.this
        elif isinstance(node, (exp.TimestampTrunc, exp.DateTrunc)) and node.args.get("unit") and not node.args.get("zone"):
            unit, inside, cut = node.args["unit"].name.upper(), node.this, True
        else:
            return None
        if unit not in MONTH_UNITS:
            return None

        if isinstance(inside, exp.TsOrDsToDate) or (self.info.moment and isinstance(inside, exp.Cast)):
            inside = inside.this                        # the cast is from moments.py
        if self.column(inside) != self.info.date:
            raise NotForMemory("the month of another date column")
        if cut:
            return sqlglot.parse_one(f"CAST(DATE_TRUNC('{unit.lower()}', {MONTH}) AS DATE)", read="duckdb")
        return sqlglot.parse_one(f"EXTRACT({unit} FROM {MONTH})", read="duckdb")

    # ---------- WHERE
    def condition(self, node):
        kind = type(node)
        if kind in (exp.And, exp.Or):
            return kind(this=self.condition(node.this), expression=self.condition(node.expression))
        if kind in (exp.Not, exp.Paren):
            return kind(this=self.condition(node.this))
        if kind is exp.Is and isinstance(node.expression, exp.Null):
            out = exp.Is(this=self.value(node.this), expression=exp.Null())
            return exp.Not(this=out) if node.args.get("negate") else out
        if kind is exp.In and node.expressions and not node.args.get("query"):
            column = self.value(node.this)
            return exp.In(this=column, expressions=[self.constant(v, node.this) for v in node.expressions])
        if kind is exp.Between and not node.args.get("symmetric"):
            low = self.compare(exp.GTE, node.this, node.args["low"])
            high = self.compare(exp.LTE, node.this, node.args["high"])
            return exp.Paren(this=exp.And(this=low, expression=high))
        if kind in COMPARE:
            left, right = node.this, node.expression
            if isinstance(left, (exp.Literal, exp.National, exp.Cast, exp.Neg)):
                left, right = right, left
                kind = TURNED_ROUND.get(kind, kind)
            return self.compare(kind, left, right)
        raise NotForMemory(f"a condition that is not simple: {node.sql()[:40]}")

    def compare(self, kind, left, right):
        name = self.column(left) if isinstance(left, exp.Column) else None
        value = self.constant(right, left)
        if name and self.info.kinds[name] == "text" and kind not in (exp.EQ, exp.NEQ):
            raise NotForMemory("text compared with < or >")
        if name == self.info.date and self.is_edge_of_month(kind, date.fromisoformat(value.this.this)):
            return kind(this=exp.column(MONTH), expression=value)
        return kind(this=self.value(left), expression=value)

    @staticmethod
    def is_edge_of_month(kind, day):
        """A limit on the edge of a month needs only the month: >= the 1st, < the 1st, <= the last day, > the last day."""
        if kind in (exp.GTE, exp.LT):
            return day.day == 1
        if kind in (exp.LTE, exp.GT):
            return day.day == calendar.monthrange(day.year, day.month)[1]
        return False

    def constant(self, node, beside):
        """A fixed value, and only when its type is the type of the column beside it."""
        if isinstance(node, exp.National):
            node = exp.Literal.string(node.name)
        kind = "int"
        if isinstance(beside, exp.Column):
            kind = self.info.kinds[self.column(beside)]
        elif isinstance(beside, (exp.TimestampTrunc, exp.DateTrunc, exp.Cast)):
            kind = "date"
        if isinstance(node, exp.Cast) and node.to.this == exp.DataType.Type.DATE and kind == "date":
            node = node.this

        negative = isinstance(node, exp.Neg)
        if negative:
            node = node.this
        if isinstance(node, exp.Literal):
            text = node.this
            if kind == "date" and node.is_string and not negative and re.fullmatch(r"\d{4}-\d\d-\d\d|\d{8}", text):
                try:
                    return sqlglot.parse_one(f"CAST('{date.fromisoformat(text)}' AS DATE)")
                except ValueError:
                    raise NotForMemory(f"{text} is not a date") from None
            if kind == "text" and node.is_string and not negative:
                return exp.Literal.string(text)
            if kind == "int" and not node.is_string and re.fullmatch(r"\d{1,18}", text):
                number = exp.Literal.number(int(text))
                return exp.Neg(this=number) if negative else number
        raise NotForMemory(f"compared with {node.sql()[:30]}")
