"""Readable names for questions and summaries. Only people read them, no answer depends on them."""
from sqlglot import exp

from . import measures as M


def title_of(tree):
    """SELECT c15 AS city, SUM(amount) AS sales ... GROUP BY c15  ->  "sales by city"."""
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if select is None:
        return "a question"
    source = select.args.get("from_")
    if select.is_star and source and isinstance(source.this, exp.Subquery):         # SELECT * FROM (SELECT ...) x
        return title_of(source.this.this)
    totals, groups = [], []
    for e in select.expressions:
        is_total = e.find(exp.AggFunc) is not None
        name = e.alias
        if not name:
            column = e.find(exp.Column)
            name = column.name if column and not is_total else e.sql(dialect="postgres").lower()
        name = name.replace("_", " ")
        if is_total:
            totals.append(name)
        else:
            groups.append(name)
    if not totals and not select.args.get("group"):
        table = tree.find(exp.Table)
        return f"rows of {table.name}" if table else "rows"
    title = join_words(totals or groups)
    if totals and groups:
        title += " by " + join_words(groups)
    return title


def join_words(words, most=3):
    """[a, b, c, d, e] -> "a, b, c and 2 more"."""
    if len(words) > most:
        return ", ".join(words[:most]) + f" and {len(words) - most} more"
    if len(words) > 1:
        return ", ".join(words[:-1]) + " and " + words[-1]
    return "".join(words)


def home_of(info, column):
    """(table, column there). A summary of two joined tables has columns of both."""
    if len(info.parts) == 1:
        return info.key, column
    side, name = info.origin[column]
    return (info.head.key if side == "head" else info.detail.key), name


def measure_name(engine, info, measure):
    """What people call it: SUM(netwr) is "sales", when somebody wrote SUM(netwr) AS sales."""
    kind, column = M.split(measure)
    if kind == "docs":
        return "number of " + info.head.name
    if M.is_calculation(column):
        names = [engine.dictionary.meaning(*home_of(info, c)) for c in sorted(M.columns_in(measure))]
        return "a calculation with " + join_words(names)
    table, name = home_of(info, column)
    if kind == "sum":
        meaning = engine.dictionary.meaning(table, f"SUM({name})")
        if meaning != f"SUM({name})":
            return meaning
        return engine.dictionary.meaning(table, name)
    word = {"count": "number of", "max": "biggest", "min": "smallest"}[kind]
    return f"{word} {engine.dictionary.meaning(table, name)}"


def summary_name(engine, summary):
    """ "sales by customer, channel and 3 more"."""
    info = engine.table_by_key(summary.table)
    if info is None:
        return summary.table
    plain = [m for m in summary.measures if not M.is_calculation(M.split(m)[1] or "")]
    plain.sort(key=lambda m: M.split(m)[0] != "sum")            # what is added up comes first
    totals = [measure_name(engine, info, m) for m in plain] or ["number of rows"]
    groups = []
    for dim in summary.dims:
        if different_values(info, dim) != 1:                    # a column with one value says nothing
            groups.append("day" if dim == info.date else engine.dictionary.meaning(*home_of(info, dim)))
    return join_words(totals, 1) + " by " + join_words(groups or ["month"])


def different_values(info, column):
    """How many different values does the column have? None when we do not know."""
    if len(info.parts) == 2:
        side, column = info.origin[column]
        info = info.head if side == "head" else info.detail
    return info.distinct.get(column)
