"""What QME knows about a table, and about two big tables that are joined."""
from collections import Counter
from dataclasses import dataclass, field

TOO_MANY_KEYS = 100_000     # when a change touches more keys than this, the months are read again


@dataclass
class TableInfo:
    """One table of the database."""
    name: str
    schema: str
    date: str                                                   # the date column
    kinds: dict[str, str]                                       # column -> text, int, decimal, date or other
    scales: dict[str, int] = field(default_factory=dict)        # digits after the point, for decimals
    date_can_be_null: bool = False
    moment: str = ""                                            # timestamp or timestamptz, when the date also has a time
    tick: int = 1                                               # the smallest step of that time, in microseconds
    descriptions: dict[str, str] = field(default_factory=dict)  # comments that are written in the database
    distinct: dict[str, int] = field(default_factory=dict)      # about how many different values
    tried: dict = field(default_factory=dict)                   # what was tried on the sample -> seconds
    wide: set = field(default_factory=set)                      # bigint columns: their sum has another type
    nullable: set = field(default_factory=set)
    primary: tuple = ()                                         # the columns of the primary key
    group_guess: dict = field(default_factory=dict)             # columns -> about how many groups

    @property
    def key(self):
        return self.name

    @property
    def parts(self):
        return (self,)

    def ref(self, column, quote):
        """How a column is written in SQL. quote puts the "" around a name. Of a timestamp we only want the day."""
        return quote(column) + ("::date" if self.moment and column == self.date else "")

    def ref_as_it_is(self, column, quote):
        """Without ::date, so that PostgreSQL can use the index on the column."""
        return quote(column)

    def place(self, source, sample=None):
        """The FROM part: the whole table, or a sample of it."""
        if sample:
            return source.sample(self, sample)
        return source.table(self)


class JoinedTables(TableInfo):
    """Two big tables seen as one, for example invoices (heads) with their lines (details).

    A summary of the joined rows is easy to make. A change is harder: when one invoice is cancelled, all its lines
    move. So for every key that changed we look up the rows of today, work out what they were before the change,
    join both, and add only the difference.
    """

    def __init__(self, detail, head, pairs, date):
        """pairs: [(column of the lines, column of the heads)].  date: ("head" or "detail", column)."""
        self.detail, self.head = detail, head
        self.pairs = [tuple(pair) for pair in pairs]
        self.by = tuple(date)

        # a name for every column. A key column is the same on both sides, so it has one name
        detail_name_of = {head_column: detail_column for detail_column, head_column in self.pairs}
        self.names = {}
        for column in detail.kinds:
            self.names["detail", column] = column
        for column in head.kinds:
            self.names["head", column] = detail_name_of.get(column) or f"{head.name}.{column}"

        kinds, scales, wide = dict(detail.kinds), dict(detail.scales), set(detail.wide)
        for column, kind in head.kinds.items():
            name = self.names["head", column]
            if name in kinds:
                continue
            kinds[name] = kind
            if column in head.scales:
                scales[name] = head.scales[column]
            if column in head.wide:
                wide.add(name)

        side, date_column = self.by
        date_table = head if side == "head" else detail
        super().__init__(name=f"{detail.name}*{head.name}", schema=detail.schema, date=self.names[self.by],
                         kinds=kinds, scales=scales, wide=wide,
                         date_can_be_null=date_table.kinds[date_column] == "date" and date_column in date_table.nullable,
                         moment=date_table.moment, tick=date_table.tick)

        self.origin = {}                    # name -> (side, column there)
        for place, name in self.names.items():
            self.origin.setdefault(name, place)
        key_columns = {detail_column for detail_column, _ in self.pairs}
        self.detail_columns = {name for name in kinds if self.origin[name][0] == "detail"} - key_columns

    @property
    def key(self):
        pairs = ",".join(f"{d}={h}" for d, h in self.pairs)
        return f"{self.detail.name}*{self.head.name}({pairs})@{self.by[0]}.{self.by[1]}"

    @property
    def parts(self):
        return (self.detail, self.head)

    def ref(self, column, quote):
        side, name = self.origin[column]
        table, letter = (self.detail, "p") if side == "detail" else (self.head, "k")        # p: the lines, k: the heads
        return f"{letter}.{table.ref(name, quote)}"

    def ref_as_it_is(self, column, quote):
        side, name = self.origin[column]
        return f"{'p' if side == 'detail' else 'k'}.{quote(name)}"

    def place(self, source, sample=None):
        if sample:
            # PostgreSQL wants the alias before the word TABLESAMPLE
            lines = source.sample(self.detail, sample).replace(" TABLESAMPLE", " AS p TABLESAMPLE")
        else:
            lines = source.table(self.detail) + " AS p"
        on = " AND ".join(f"p.{source.name(d)} = k.{source.name(h)}" for d, h in self.pairs)
        return f"{lines} JOIN {source.table(self.head)} AS k ON {on}"

    # ---------- changes
    def _side_of(self, change):
        """0: a line changed.  1: a head changed.  None: another table."""
        if change["table"] == self.detail.key:
            return 0
        if change["table"] == self.head.key:
            return 1
        return None

    def _key_of(self, row, side):
        return tuple(row.get(pair[side]) for pair in self.pairs)

    def touched(self, changes):
        """The keys of all rows that changed. A row without a complete key joins with nothing."""
        keys = set()
        for change in changes:
            side = self._side_of(change)
            if side is None:
                continue
            key = self._key_of(change["row"], side)
            if None not in key:
                keys.add(key)
        return keys

    def rows_now(self, db, source, keys):
        """The rows of today with these keys: [lines, heads]. Each one is {key: Counter of rows}."""
        out = []
        for side, info in enumerate(self.parts):
            columns = known_columns(info)
            key_columns = [pair[side] for pair in self.pairs]
            key_places = [columns.index(c) for c in key_columns]
            found = {}
            for row in db.lookup(info, columns, key_columns, list(keys)):
                key = tuple(row[i] for i in key_places)
                found.setdefault(key, Counter())[tuple(row)] += 1
            out.append(found)
        return out

    def before(self, now, changes):
        """The same rows, without these changes."""
        out = []
        for rows in now:
            out.append({key: Counter(counter) for key, counter in rows.items()})
        for change in changes:
            side = self._side_of(change)
            if side is None:
                continue
            key = self._key_of(change["row"], side)
            if None in key:
                continue
            row = tuple(change["row"].get(c) for c in known_columns(self.parts[side]))
            out[side].setdefault(key, Counter())[row] -= change["sign"]
        return out

    def joined(self, rows, key):
        """All joined rows with this key: [(row, how many times)]."""
        lines, heads = rows[0].get(key), rows[1].get(key)
        if not lines or not heads:
            return []
        out = []
        for head_values, head_times in heads.items():
            if not head_times:
                continue
            head = {}
            for column, value in zip(known_columns(self.head), head_values):
                if value is not None:
                    head[self.names["head", column]] = value
            for line_values, line_times in lines.items():
                if not line_times:
                    continue
                row = dict(head)
                for column, value in zip(known_columns(self.detail), line_values):
                    if value is not None:
                        row[column] = value
                out.append((row, head_times * line_times))
        return out


def known_columns(info):
    """The columns with a type that QME understands."""
    return [column for column, kind in info.kinds.items() if kind != "other"]
