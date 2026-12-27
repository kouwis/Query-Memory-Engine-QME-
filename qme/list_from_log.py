"""The list of changes, read from PostgreSQL's own log (logical replication).

PostgreSQL writes every change into its log anyway. A "replication slot" tells it to keep the log until we have read it.
Nothing is added to your tables. It needs wal_level = 'logical', and before PostgreSQL 19 a restart to set that.
"""
import re
import secrets
import time
from datetime import date
from decimal import Decimal

from .errors import NotForMemory

TOO_MANY_CHANGES = 200_000      # after a big load it is faster to read the table again

# one column in the list looks like   name[type]:value
PIECE = re.compile(r"""("(?:[^"]|"")+"|\w+)\[.*?\]:('(?:[^']|'')*'|\S+)|new-tuple:""")

# our slots in this database. Only the newest one counts
OURS = "SELECT slot_name FROM pg_replication_slots WHERE left(slot_name, 4) = 'qme_' AND database = current_database()"


class ListFromLog:
    # what has to be true for a table, as SQL. t is its name
    READY = "(SELECT relreplident::text FROM pg_class WHERE oid = to_regclass(t))"

    def __init__(self, source):
        self.source, self.look = source, source.look
        self.others_changed = set()             # tables QME does not follow, but that changed
        self._read_until = None                 # how far we have read
        self._seconds_to_look, self._moved_at = 0.0, 0.0

    def why_not(self, infos):
        """None when it works here. Otherwise the reason, in words."""
        level, version, may, free = self.look(f"""
            SELECT current_setting('wal_level'), current_setting('server_version_num')::int,
                   (SELECT rolsuper OR rolreplication FROM pg_roles WHERE rolname = current_user)
                   OR EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rds_replication' AND pg_has_role(oid, 'MEMBER')),
                   (SELECT COUNT(*) FROM pg_replication_slots) < current_setting('max_replication_slots')::int
                   OR EXISTS ({OURS})""")[0]
        if level != "logical" and not (level == "replica" and version >= 190000):   # 19 switches it on by itself
            return "wal_level is not 'logical', and changing it needs a restart of PostgreSQL"
        if not may:
            return "the user may not use replication"
        if not free:
            return "all replication slots are in use (max_replication_slots)"
        return next(filter(None, (self.source.why_not_ordinary(self.source.table(info)) for info in infos)), None)

    # ---------- begin and stop
    @staticmethod
    def is_ready(mark):
        return mark == "f"

    def prepare(self, infos, tries=20):
        """PostgreSQL must write the old values of a changed row into its log, not only the key of the row."""
        for info in infos:
            sql = f"ALTER TABLE {self.source.table(info)} REPLICA IDENTITY FULL"
            self.source.when_free(lambda db, sql=sql: db.execute(sql), tries)

    def exists(self):
        """Does PostgreSQL still keep a list of changes for us, maybe from an earlier session?"""
        return bool(self.look(OURS))

    def start(self):
        """A new, empty list. Returns our place in it: "name of the slot/number".

        Every list has its own name. When another program starts one, the old list is gone, and its reader notices.
        """
        self.drop()
        name = f"qme_{re.sub(r'[^a-z0-9_]', '_', self.source.database_name().lower())[:40]}_{secrets.token_hex(4)}"
        self.look("SELECT pg_create_logical_replication_slot(%s, 'test_decoding')", [name])
        return f"{name}/0"

    def drop(self):
        self.look(f"SELECT pg_drop_replication_slot(slot_name) FROM ({OURS}) x")

    def watch(self, tables):
        """A question also reads these small tables. The log has their changes too. Returns the tables that are new to us."""
        for table in tables:
            reason = self.source.why_not_ordinary(self.source.full_name(*table))
            if reason:
                raise NotForMemory(f"cannot follow every table of this question: {reason}")
        return set()

    # ---------- read
    def read(self, infos, place, only_look=False):
        """Everything that was committed after our place: (changes, the new place, tables to forget).

        None: the list is gone, or there are too many changes. PostgreSQL keeps the list until forget().
        """
        start = time.perf_counter()
        slot, last = self._take_apart(place)
        status = self.look("SELECT wal_status FROM pg_replication_slots WHERE slot_name = %s", [slot])
        if not status or status[0][0] in (None, "lost"):
            return None
        until = self.look("SELECT pg_current_wal_flush_lsn()::text")[0][0]
        lines = self._lines(slot, until)
        if len(lines) >= TOO_MANY_CHANGES:
            return None

        by_name = {self._name_in_log(info): info for info in infos}
        found, forget, others = [], set(), set()
        transaction = []                                # the lines since the last BEGIN
        for number, writer, text in lines:
            if text.startswith("BEGIN"):
                transaction = []
            elif text.startswith("COMMIT"):
                if number > last:                       # the older ones are in the memory already
                    for info, by, line in transaction:
                        found += self._read_line(info, by, line)
                    last = number
            elif text.startswith("table "):
                name, _, rest = text[len("table "):].partition(": ")
                if name in by_name and rest.startswith("TRUNCATE"):
                    forget.add(by_name[name].key)
                elif name in by_name:
                    transaction.append((by_name[name], writer, rest))
                elif "TRUNCATE" in rest:                # one line may name several tables
                    forget |= {info.key for n, info in by_name.items() if n in name}
                    others |= {self._schema_and_name(n) for n in name.split(",")}
                else:
                    others.add(self._schema_and_name(name))
        if not only_look:
            self._read_until, self.others_changed = (slot, until), others
            self._seconds_to_look = time.perf_counter() - start
        return found, f"{slot}/{last}", forget

    def changed_since(self, place, seen):
        """{(schema, table)} that changed after our place, and that somebody at the moment `seen` could already see."""
        out = set()
        slot, last = self._take_apart(place)
        for number, writer, text in self._lines(slot, None):
            if number > last and text.startswith("table ") and self.source.already_seen({"writer": writer}, seen):
                out.add(self._schema_and_name(text[len("table "):].partition(": ")[0]))
        return out

    def _lines(self, slot, until):
        return self.look("""
            SELECT (lsn - '0/0')::bigint, xid::text::bigint, data
            FROM pg_logical_slot_peek_changes(%s, %s::pg_lsn, %s)""", [slot, until, TOO_MANY_CHANGES])

    def waiting_mb(self):
        """About how much was written since we read the list the last time."""
        found = self.look(f"""SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), confirmed_flush_lsn) / 1e6
                              FROM pg_replication_slots WHERE slot_name IN ({OURS})""")
        return float(found[0][0] or 0) if found else 0.0

    def nothing_new(self):
        """There were no changes, but looking took a while: PostgreSQL starts at an old place in its log. Move it."""
        if self._seconds_to_look > 0.03 and time.time() - self._moved_at > 20:
            self._moved_at = time.time()
            self.forget()

    def forget(self):
        """Tell PostgreSQL that we have everything up to here."""
        if self._read_until is not None:
            self.look("SELECT pg_replication_slot_advance(%s, %s)", list(self._read_until))

    # ---------- taking one line apart
    @staticmethod
    def _take_apart(place):
        slot, _, last = place.partition("/")
        return slot, int(last)

    @staticmethod
    def _schema_and_name(text):
        return tuple(text.strip().replace('"', "").split(".", 1))

    def _name_in_log(self, info):
        """The list writes simple names without "" and all others with them."""
        simple = re.compile(r"[a-z_][a-z0-9_$]*")
        return ".".join(n if simple.fullmatch(n) else self.source.name(n) for n in (info.schema, info.name))

    def _read_line(self, info, writer, text):
        """'INSERT: id[integer]:5 ...' -> [change]. An UPDATE is two changes: the old row leaves, the new one comes."""
        action, rest = text.split(":", 1)
        old, new = {}, {}
        row = new
        if action == "UPDATE" and rest.startswith(" old-key:"):
            row, rest = old, rest[len(" old-key:"):]
        for piece in PIECE.finditer(rest):
            name, value = piece.groups()
            if name is None:                            # the word new-tuple: the new values start here
                row = new
                continue
            if name[0] == '"':
                name = name[1:-1].replace('""', '"')
            if value == "unchanged-toast-datum":        # a long text that did not change
                row[name] = old.get(name)
            elif value != "null" and name in info.kinds:
                row[name] = self._value(info, name, value)

        def change(sign, values):
            return {"table": info.key, "sign": sign, "row": values, "writer": writer}
        if action == "INSERT":
            return [change(+1, new)]
        if action == "DELETE":
            return [change(-1, new)]
        return [change(-1, old), change(+1, new)]

    @staticmethod
    def _value(info, name, value):
        kind = info.kinds[name]
        if value[0] == "'":
            value = value[1:-1].replace("''", "'")
        if info.moment and name == info.date:
            value = value[:10]                          # '2026-02-10 14:30:00+02', in our own time zone
        convert = {"int": int, "decimal": Decimal, "date": date.fromisoformat}.get(kind, str)
        return convert(value)
