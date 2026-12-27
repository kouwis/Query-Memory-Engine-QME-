"""What a summary keeps for every group.

Each measure is written as a short text:

    netwr                   the sum of a column, and how many rows had a value (the two together give the average)
    =("netwr" - "wavwr")    the sum of a calculation inside one row
    count prctr             how many rows had a value
    max fkdat, min fkdat    the biggest and the smallest value
    docs                    how many different heads (only when heads are joined with their lines)
"""
from decimal import Decimal
from functools import lru_cache

import sqlglot
from sqlglot import exp


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def split(measure):
    """'max fkdat' -> ('max', 'fkdat').  'netwr' -> ('sum', 'netwr')."""
    if measure == "docs":
        return "docs", None
    for kind in ("count", "max", "min"):
        if measure.startswith(kind + " "):
            return kind, measure[len(kind) + 1:]
    return "sum", measure


def is_calculation(column):
    return column.startswith("=")


@lru_cache(maxsize=1000)
def parsed(calculation):
    """The text after the = as a tree."""
    return sqlglot.parse_one(calculation[1:], read="postgres")


def columns_in(measure):
    """The real columns that a measure needs."""
    _, column = split(measure)
    if column is None:
        return set()
    if is_calculation(column):
        return {c.name for c in parsed(column).find_all(exp.Column)}
    return {column}


# ---------- types
def kind_of(info, column):
    """('int', 0), ('decimal', 5), ('date', 0) ... for a column or a calculation. The number: digits after the point."""
    if not is_calculation(column):
        return info.kinds[column], info.scales.get(column, 0)
    return _kind_of_node(info, parsed(column))


def _kind_of_node(info, node):
    if isinstance(node, exp.Column):
        return info.kinds[node.name], info.scales.get(node.name, 0)
    if isinstance(node, exp.Literal):
        if "." in node.this:
            return "decimal", len(node.this.split(".")[1])
        return "int", 0
    if isinstance(node, (exp.Paren, exp.Neg)):
        return _kind_of_node(info, node.this)

    if isinstance(node, exp.Coalesce):
        inside = [node.this] + node.expressions
    else:                                               # +, - and *
        inside = [node.this, node.expression]
    kinds, scales = zip(*[_kind_of_node(info, n) for n in inside])
    scale = sum(scales) if isinstance(node, exp.Mul) else max(scales)
    return ("decimal" if "decimal" in kinds else "int"), scale


def duckdb_type(kind, scale, int_type="BIGINT"):
    return {"int": int_type, "date": "DATE", "text": "VARCHAR"}.get(kind) or f"DECIMAL(38, {scale})"


def store_columns(info, measure):
    """The columns that one measure gets in a summary: [(name, DuckDB type)].

    s_ sum, n_ number of rows with a value, x_ biggest, i_ smallest, d_docs different heads.
    """
    kind, column = split(measure)
    if kind == "docs":
        return [("d_docs", "BIGINT")]
    if kind == "count":
        return [("n_" + column, "BIGINT")]
    if kind == "max":
        return [("x_" + column, duckdb_type(*kind_of(info, column)))]
    if kind == "min":
        return [("i_" + column, duckdb_type(*kind_of(info, column)))]
    return [("s_" + column, duckdb_type(*kind_of(info, column), int_type="HUGEINT")), ("n_" + column, "BIGINT")]


def type_of_part(info, column):
    """The type of a column, or of a calculation, in a file with single rows."""
    return duckdb_type(*kind_of(info, column), int_type="HUGEINT")


def how_to_combine(name):
    """How rows of one group are put together again: MAX for x_, MIN for i_, and SUM for all others."""
    return {"x_": "MAX", "i_": "MIN"}.get(name[:2], "SUM")


# ---------- SQL for PostgreSQL
def written(calculation, ref):
    """The calculation as SQL. ref(column) says how a column is written."""
    tree = parsed(calculation).copy()
    for column in list(tree.find_all(exp.Column)):
        column.replace(exp.maybe_parse(ref(column.name), dialect="postgres"))
    return f"({tree.sql(dialect='postgres')})"


def sql(info, measure, ref):
    """What PostgreSQL has to send for one measure, in the order of store_columns()."""
    kind, column = split(measure)
    if kind == "docs":
        return ["COUNT(*)"]                 # table_reader has one row for each head at this point
    if is_calculation(column):
        text = written(column, ref)
        if kind_of(info, column)[0] == "int":
            text = f"({text})::numeric"     # a sum of big whole numbers must not overflow
    else:
        text = ref(column)

    if kind == "sum":
        return [f"SUM({text})", f"COUNT({text})"]
    return [f"{kind.upper()}({text})"]


# ---------- one row that changed
def value(column, row):
    """The value of a column or a calculation in one row, in exact numbers."""
    if not is_calculation(column):
        return row.get(column)
    return _value_of_node(parsed(column), row)


def _value_of_node(node, row):
    if isinstance(node, exp.Column):
        return row.get(node.name)
    if isinstance(node, exp.Literal):
        return Decimal(node.this) if "." in node.this else int(node.this)
    if isinstance(node, exp.Paren):
        return _value_of_node(node.this, row)
    if isinstance(node, exp.Neg):
        inside = _value_of_node(node.this, row)
        return None if inside is None else -inside
    if isinstance(node, exp.Coalesce):
        for part in [node.this] + node.expressions:
            inside = _value_of_node(part, row)
            if inside is not None:
                return inside
        return None

    left, right = _value_of_node(node.this, row), _value_of_node(node.expression, row)
    if left is None or right is None:
        return None
    if isinstance(node, exp.Mul):
        return left * right
    if isinstance(node, exp.Add):
        return left + right
    return left - right


def of_change(measure, times, row):
    """What a changed row adds to the columns of store_columns(). times: +1 the row came, -1 it left."""
    kind, column = split(measure)
    if kind == "docs":
        return [None]                       # changes.py fills it in
    number = value(column, row)
    count = 0 if number is None else times
    if kind == "count":
        return [count]
    if kind in ("max", "min"):
        return [number if times > 0 else None]      # a row that leaves is checked in memory.py
    return [0 if number is None else times * number, count]
