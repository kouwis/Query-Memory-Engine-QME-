"""The notes that we take about a hard question."""
from dataclasses import dataclass, field

from sqlglot import exp

from .. import measures as M
from ..postgres import KINDS


@dataclass
class SmallJoin:
    """A small table that the memory joins itself, because it is joined by its whole key."""
    schema: str
    name: str
    alias: str
    left: bool                                          # LEFT JOIN: a row without a partner stays
    on: list                                            # [(its column, a column of the summary or None, a fixed text)]
    columns: dict = field(default_factory=dict)         # the columns that the question uses -> their type

    @property
    def key(self):
        return self.schema, self.name


@dataclass
class Block:
    """One SELECT that reads a big table, and what it needs from it.

    A column is written as its name. A column of a small table that we join ourselves is written '@alias.column'.
    """
    select: exp.Select
    alias: str
    info: object = None                                 # the big table, or two joined ones
    dims: set = field(default_factory=set)              # columns that must stay visible in the summary
    measures: list = field(default_factory=list)
    dates: list = field(default_factory=list)           # conditions on the date only. The date is called d in them
    limits: list = field(default_factory=list)          # limits like now() - 7 days: (for the first moment of d, for the last)
    filters: list = field(default_factory=list)         # simple conditions that the memory applies itself
    hidden: set = field(default_factory=set)            # columns that are only needed for these filters
    counted: list = field(default_factory=list)         # COUNT(DISTINCT column) that the memory can finish
    single: set = field(default_factory=set)            # columns that must have one value only
    day: bool = False                                   # needs the day, not only the month
    shows_date: bool = False
    exact: set = None                                   # heads are only counted right with exactly these line columns
    small: list = field(default_factory=list)           # the small tables that the memory joins itself
    joined: set = field(default_factory=set)            # columns of the big table that these joins need

    @property
    def all_dims(self):
        """Every column of the big table that a summary must have."""
        names = self.dims | self.hidden | set(self.counted) | self.single | self.joined
        out = {name for name in names if not is_small(name)}
        if self.day:
            return out | {self.info.date}
        return out - {self.info.date}

    def small_type(self, name):
        """The PostgreSQL type of '@alias.column'."""
        alias, column = split_small(name)
        return next(small for small in self.small if small.alias == alias).columns[column]

    def kind(self, name):
        if is_small(name):
            return KINDS.get(self.small_type(name), "other")
        return self.info.kinds[name]

    def sent_name(self, name):
        """The name of a column in the rows that go back to PostgreSQL."""
        if is_small(name):
            return name
        short = name.split(".")[-1]
        if "." in name and short in self.info.kinds:    # both joined tables have a column with this name
            return short + "_h"
        return short


def is_small(name):
    return name.startswith("@")


def split_small(name):
    """'@c.country' -> ('c', 'country')."""
    return name[1:].split(".", 1)


@dataclass
class Reading:
    """A question that was taken apart."""
    sql: str                    # the question for PostgreSQL, with _memory_0, _memory_1 ... in it
    blocks: list
    others: set                 # the small tables that PostgreSQL still reads


@dataclass
class Cover:
    """Which summaries have what a block needs?"""
    block: Block
    days: dict                                          # month -> None (all of it) or [days]
    found: dict = field(default_factory=dict)           # summary id -> [months]
    missing: list = field(default_factory=list)         # months


def where_from(measure, summary):
    """How a measure comes out of a summary: ('own', measure), ('dim', column), or None when it cannot.

    'dim': MAX(day) can be worked out when the summary has a column day.
    """
    if measure in summary.measures:
        return "own", measure
    kind, column = M.split(measure)
    if kind == "count" and column in summary.measures:
        return "own", column
    if kind in ("count", "max", "min") and column in summary.dims:
        return "dim", column
    return None
