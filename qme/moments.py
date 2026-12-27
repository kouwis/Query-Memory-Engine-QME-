"""The date column may also be a timestamp, like 2026-02-10 14:30. The memory keeps days, not hours.

So every use of such a column in a question is written again for the day:

    created_at::date                    -> the day
    date_trunc('month', created_at)     -> the same for the day
    created_at >= '2026-02-01'          -> the day >= '2026-02-01'
    created_at <= '2026-02-28'          -> refused: it ends at midnight, so only the first moment of the 28th counts
    EXTRACT(HOUR FROM created_at)       -> refused: it needs the hour

A refused question goes to PostgreSQL as it is.
"""
import re
from datetime import datetime, timedelta

from sqlglot import exp

from .errors import NotForMemory

UNITS = {"DAY", "WEEK", "MONTH", "QUARTER", "YEAR", "DECADE", "CENTURY", "MILLENNIUM"}
PARTS = UNITS | {"DOW", "ISODOW", "DOY", "ISOYEAR"}
# to_char: only years, months, weeks and days, and signs between them
DAY_FORMAT = re.compile(r"((FM|TM)?(YYYY|IYYY|YY|MONTH|Month|month|MON|Mon|mon|MM|DDD|DD|DAY|Day|day|DY|Dy|dy|ID|D|IW|WW|W|Q)"
                        r"|[^A-Za-z\"\\])+")
WRITTEN_MOMENT = re.compile(r"\d{4}-\d\d-\d\d([ T]\d\d:\d\d(:\d\d(\.\d{1,6})?)?)?")
LIMITS = (exp.GTE, exp.LT, exp.LTE, exp.GT)
TURNED_ROUND = {exp.GT: exp.LT, exp.LT: exp.GT, exp.GTE: exp.LTE, exp.LTE: exp.GTE}


def use_days(column, info, worked_out_later=False):
    """Write the question again around this column, which is the date column of info.

    worked_out_later: a limit that is no fixed date, like now() - interval '7 days', is kept with a note in its meta.
    The caller has to ask PostgreSQL if it cuts a day in two.
    """
    node = column
    while isinstance(node.parent, exp.Paren):
        node = node.parent
    parent = node.parent

    if _is_day(parent, node):                               # created_at::date, DATE(created_at)
        if isinstance(parent.parent, exp.Select) and parent.arg_key == "expressions" and not isinstance(parent, exp.Cast):
            parent.replace(exp.alias_(column.copy(), "date", quoted=True))
        else:
            parent.replace(column.copy())
    elif _is_same_for_the_day(parent, node):
        node.replace(exp.Cast(this=column.copy(), to=exp.DataType.build(info.moment, dialect="postgres")))
    elif isinstance(parent, exp.Is) and isinstance(parent.expression, exp.Null):
        node.replace(column.copy())
    elif isinstance(parent, exp.Count) and parent.this is node and not parent.expressions:
        node.replace(column.copy())                         # it only counts the rows that have a date
    elif isinstance(parent, exp.Between) and parent.this is node and not parent.args.get("symmetric"):
        low = exp.GTE(this=column.copy(), expression=parent.args["low"].copy())
        high = exp.LTE(this=column.copy(), expression=parent.args["high"].copy())
        parent.replace(exp.Paren(this=exp.And(this=low, expression=high)))
        for limit in (low, high):
            _limit(limit, limit.this, info, worked_out_later)
    elif isinstance(parent, LIMITS):
        _limit(parent, node, info, worked_out_later)
    else:
        raise NotForMemory(f"it needs the time of {info.date}, and the memory keeps days")


def _is_day(parent, node):
    if isinstance(parent, exp.Cast):
        return parent.to.this == exp.DataType.Type.DATE
    return isinstance(parent, (exp.Date, exp.TsOrDsToDate)) and parent.this is node \
        and not any(value for key, value in parent.args.items() if key != "this")


def _is_same_for_the_day(parent, node):
    """Does this give the same for every moment of a day?"""
    if isinstance(parent, (exp.TimestampTrunc, exp.DateTrunc)):
        return parent.this is node and not parent.args.get("zone") and parent.args["unit"].name.upper() in UNITS
    if isinstance(parent, exp.Extract):
        return parent.expression is node and parent.this.name.upper() in PARTS
    if isinstance(parent, exp.TimeToStr) and parent.this is node:
        written = parent.sql(dialect="postgres")            # TO_CHAR(created_at, 'YYYY-MM')
        text = re.search(r", '([^']*)'\)$", written)
        return bool(text and DAY_FORMAT.fullmatch(text.group(1)))
    return False


# ---------- created_at < something
def _limit(node, moment, info, worked_out_later):
    """node: the comparison. moment: the side with our column."""
    column = moment.find(exp.Column)
    kind, other = type(node), node.expression
    if other is moment:                                     # '2026-01-01' <= created_at
        kind, other = TURNED_ROUND[kind], node.this

    value = _fixed(other)
    if value is not None:
        day = _edge_of_day(kind, value, info.tick)
        if day is None:
            raise NotForMemory(_advice(info.date, node, kind, value))
        node.replace(kind(this=column.copy(), expression=exp.Literal.string(str(day))))
        return
    if not worked_out_later or other.find(exp.Column, exp.Select, exp.AggFunc, exp.Window):
        raise NotForMemory(f"{info.date} is compared with something that is no fixed day")
    column.meta["moment"] = True


def _fixed(node):
    """'2026-01-01' or TIMESTAMP '2026-01-01 14:30' -> a datetime. None: not a fixed value."""
    if isinstance(node, exp.Cast) and node.to.sql("postgres") in ("DATE", "TIMESTAMP", "TIMESTAMPTZ"):
        if node.to.this == exp.DataType.Type.DATE and len(node.this.name) != 10:
            return None
        node = node.this
    if isinstance(node, exp.Literal) and node.is_string and WRITTEN_MOMENT.fullmatch(node.name):
        try:
            return datetime.fromisoformat(node.name)
        except ValueError:                                  # the 30th of February
            return None
    return None


def _edge_of_day(kind, value, tick):
    """>= and < fit a day when they start at midnight. <= and > fit it when they stop at its last moment."""
    midnight = datetime.min.time()
    if kind in (exp.GTE, exp.LT):
        return value.date() if value.time() == midnight else None
    after = value + timedelta(microseconds=tick)
    return value.date() if after.time() == midnight else None


def _advice(name, node, kind, value):
    text = node.sql(dialect="postgres")[:60]
    if kind in (exp.LTE, exp.GT) and value.time() == datetime.min.time():
        sign = "<" if kind is exp.LTE else ">="
        return f"{text} means midnight. For the whole day write {name} {sign} '{value.date() + timedelta(days=1)}'"
    return f"{text} cuts a day in two, and the memory keeps days"


def first_and_last(column_name, info):
    """SQL for the first and the last moment of the day d."""
    return (f"CAST({column_name} AS {info.moment})",
            f"(CAST({column_name} + 1 AS {info.moment}) - INTERVAL '{info.tick} microseconds')")
