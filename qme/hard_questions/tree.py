"""Small helpers to walk through a question. sqlglot gives us the question as a tree."""
from sqlglot import exp

from ..simple_questions import name_of


def schema_of(table):
    return name_of(table.args["db"]) if table.args.get("db") else "public"


def sources(select):
    """The tables and inner questions of one SELECT: [(node, its name in the question, its JOIN or None)]."""
    out = []
    if select.args.get("from_"):
        node = select.args["from_"].this
        out.append((node, node.alias_or_name.lower(), None))
    for join in select.args.get("joins") or []:
        out.append((join.this, join.this.alias_or_name.lower(), join))
    return out


def place_of(column):
    """The name of a column in the summary. None: it is not a column of the big table."""
    return column.meta.get("place")


def both_ways(node):
    """a = b can be read as (a, b) and as (b, a)."""
    return (node.this, node.expression), (node.expression, node.this)


def is_not_null(node):
    return exp.Not(this=exp.Is(this=exp.paren(node.copy()), expression=exp.Null()))
