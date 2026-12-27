"""A wish is a summary that would have helped a question. In a quiet moment, similar wishes become one new summary."""
from ..errors import NotForMemory
from ..tables import JoinedTables
from .block import where_from


class Wishes:
    def __init__(self, engine):
        self.engine, self.memory = engine, engine.memory
        self.refused = {}               # (table, columns) -> (why there is no summary for them, how slow the table was)
        self.made_for = {}              # number of a summary -> the wishes it was made for

    def add(self, cover, sql):
        block = cover.block
        needs_edges = any(days is not None for days in cover.days.values())     # some months are only needed in part
        self.memory.wish(block.info.key, sorted(block.all_dims - {block.info.date}), sorted(block.measures), block.day,
                         needs_edges, self.engine.shape(sql))

    def check_not_refused(self, block, seconds_now):
        """When the table has become much slower, we think again."""
        key = block.info.key, tuple(sorted(block.all_dims - {block.info.date}))
        if key in self.refused:
            why, seconds_then = self.refused[key]
            if seconds_now <= max(1.5 * seconds_then, 0.15):
                raise NotForMemory(why)

    # ---------- in a quiet moment
    def make_summaries(self):
        """Make empty summaries for the wishes. The table reader fills them later."""
        wishes, made, new_mb = self.memory.wishes(), [], 0
        for table in dict.fromkeys(wish["table"] for wish in wishes):
            info = self.engine.table_by_key(table)
            if info is not None:
                mine = [wish for wish in wishes if wish["table"] == table]
                groups = self._put_together(info, self._worth_it(info, mine))
                for group in sorted(groups, key=lambda g: -g["seconds"] / g["rows"]):       # what saves most comes first
                    mb = max(0.001, self.memory.guess_mb(group["rows"], group["dims"], group["measures"]))
                    if self.engine.cleaner.has_room(mb, group["seconds"], new_mb):
                        made.append(self._make(info, group))
                        new_mb += mb
                    else:
                        self._refuse(info.key, group["wishes"], mb)
            self.memory.forget_wishes(table)
        return made

    def was_removed(self, summary, mb):
        """The cleaner had no room for a summary that nobody has used yet. We do not make it again and again."""
        wishes = self.made_for.pop(summary.id, [])
        if summary.uses == 0:
            self._refuse(summary.table, wishes, mb)

    def _refuse(self, table, wishes, mb):
        for dims, seconds in wishes:
            self.refused[(table, dims)] = (f"no room for a summary of {mb:,.0f} MB, memory_mb is "
                                           f"{self.engine.settings.memory_mb:,.0f}", seconds)

    def _worth_it(self, info, wishes):
        """The wishes that no summary can answer yet, and that would be much faster than the table."""
        out = []
        most_rows = self.engine.max_rows(info, hard=True)
        there = self.memory.summaries(info.key)
        for wish in wishes:
            if any(self.can_serve(info, summary, wish) for summary in there):
                continue
            rows = self._rows(info, wish["dims"], wish["day"])
            key, seconds = (info.key, tuple(wish["dims"])), wish["seconds"]
            if seconds < self.engine.settings.times_faster * (0.05 + rows * 1e-7):
                self.refused[key] = (f"the table needs {seconds:.1f}s, a summary with {rows:,} rows would not be much "
                                     f"faster", seconds)
            elif rows > most_rows:
                self.refused[key] = (f"a summary by {', '.join(wish['dims'])} would have about {rows:,} rows, the table "
                                     f"has {self.engine.rows_of(info):,}", seconds)
            else:
                out.append(wish | {"rows": rows})
        return sorted(out, key=lambda wish: -wish["rows"])

    @staticmethod
    def can_serve(info, summary, wish):
        has = set(summary.dims)
        if not set(wish["dims"]) <= has:
            return False
        if (wish["day"] or wish["edges"]) and info.date not in has:
            return False
        if "docs" in wish["measures"] and has & info.detail_columns != set(wish["dims"]) & info.detail_columns:
            return False
        return all(where_from(measure, summary) for measure in wish["measures"])

    def _put_together(self, info, wishes):
        """Two wishes become one summary, when that one is not much bigger than the biggest of the two."""
        groups = []
        for wish in wishes:
            wish["wishes"] = [(tuple(wish["dims"]), wish["seconds"])]
            wish["seconds"] = wish["seconds"] * wish["times"]
            wish["heads"] = "docs" in wish["measures"]
            wish["line_columns"] = set(wish["dims"]) & info.detail_columns if isinstance(info, JoinedTables) else None
            for group in groups:
                if self._join_group(info, group, wish):
                    break
            else:
                groups.append(wish)
        return groups

    def _join_group(self, info, group, wish):
        if (group["heads"] or wish["heads"]) and group["line_columns"] != wish["line_columns"]:
            return False                # heads are only counted right with exactly their own line columns
        dims, day = sorted(set(group["dims"]) | set(wish["dims"])), group["day"] or wish["day"]
        rows = group["rows"]
        if dims != group["dims"] or day != group["day"]:
            rows = self._rows(info, dims, day)
        if not self._not_much_bigger(info, rows, group["rows"]):
            return False
        group.update(dims=dims, day=day, rows=rows, measures=sorted(set(group["measures"]) | set(wish["measures"])),
                     heads=group["heads"] or wish["heads"], edges=group["edges"] or wish["edges"],
                     seconds=group["seconds"] + wish["seconds"], wishes=group["wishes"] + wish["wishes"])
        return True

    def _make(self, info, group):
        if group["edges"] and not group["day"]:         # with the day, the memory can also answer half a month
            group["day"] = self._not_much_bigger(info, self._rows(info, group["dims"], True), group["rows"])
        dims = set(group["dims"]) | ({info.date} if group["day"] else set())
        with self.memory.lock:
            summary = self.memory.new_summary(info, sorted(dims), group["measures"], will_save=group["seconds"])
            self.memory.read_later(summary, self.engine.all_months(info))
            self.made_for[summary.id] = group["wishes"]
        return summary

    def _rows(self, info, dims, day):
        return self.engine.guess_groups(info, dims + ([info.date] if day else []), by_month=not day)

    def _not_much_bigger(self, info, rows, old_rows):
        return rows <= max(1.3 * old_rows, min(100_000, self.engine.max_rows(info, hard=True)))
