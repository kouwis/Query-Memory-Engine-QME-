"""The list of changes, written by small triggers. For a PostgreSQL that cannot be restarted.

    INSERT INTO sales ...   -> the trigger adds the new row to the table qme_changes.list
    DELETE FROM sales ...   -> it adds the old row, with a minus

The change and its line are saved together or not at all, because they belong to one transaction. We read the list
before every answer and delete what we have read. Everything is in the schema qme_changes, and drop() removes it.
"""
import json
import secrets
from datetime import date
from decimal import Decimal

import psycopg

from .errors import Busy, NotForMemory
from .list_from_log import TOO_MANY_CHANGES

# UNLOGGED: quicker to write. After a crash PostgreSQL empties such tables. Then `reader` is empty too, and we notice.
# TIME_ZONE: the writer may live in another time zone, but a day has to begin when it begins for us.
MAKE = f"""
CREATE SCHEMA IF NOT EXISTS qme_changes;
CREATE UNLOGGED TABLE IF NOT EXISTS qme_changes.list (
    number bigint GENERATED ALWAYS AS IDENTITY,
    writer xid8, schema_name text, table_name text,
    sign int,               -- +1: this row came, -1: it left, 0: only "something changed in this table"
    line json);
CREATE UNLOGGED TABLE IF NOT EXISTS qme_changes.reader (name text, database oid, made_by xid8);

CREATE OR REPLACE FUNCTION qme_changes.write_down() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp SET timezone = TIME_ZONE AS $$
#variable_conflict use_variable
DECLARE
    qme_rows bigint := 1;
    qme_with_rows boolean := TG_ARGV[0] = 'rows';
BEGIN
    IF TG_OP = 'INSERT' OR TG_OP = 'UPDATE' THEN
        SELECT COUNT(*) INTO qme_rows FROM (SELECT 1 FROM qme_new LIMIT {TOO_MANY_CHANGES}) x;
    ELSIF TG_OP = 'DELETE' THEN
        SELECT COUNT(*) INTO qme_rows FROM (SELECT 1 FROM qme_old LIMIT {TOO_MANY_CHANGES}) x;
    END IF;
    IF qme_rows = 0 THEN
        RETURN NULL;
    END IF;
    -- a big load, or nobody has read the list for a long time: one short line is enough
    IF TG_OP = 'TRUNCATE' OR NOT qme_with_rows OR qme_rows >= {TOO_MANY_CHANGES}
       OR pg_relation_size('qme_changes.list') > 256000000 THEN
        INSERT INTO qme_changes.list (writer, schema_name, table_name, sign)
        VALUES (pg_current_xact_id(), TG_TABLE_SCHEMA, TG_TABLE_NAME, 0);
        RETURN NULL;
    END IF;
    IF TG_OP = 'UPDATE' OR TG_OP = 'DELETE' THEN
        INSERT INTO qme_changes.list (writer, schema_name, table_name, sign, line)
        SELECT pg_current_xact_id(), TG_TABLE_SCHEMA, TG_TABLE_NAME, -1, row_to_json(qme_row.*) FROM qme_old qme_row;
    END IF;
    IF TG_OP = 'UPDATE' OR TG_OP = 'INSERT' THEN
        INSERT INTO qme_changes.list (writer, schema_name, table_name, sign, line)
        SELECT pg_current_xact_id(), TG_TABLE_SCHEMA, TG_TABLE_NAME, +1, row_to_json(qme_row.*) FROM qme_new qme_row;
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION qme_changes.write_down() FROM PUBLIC;
"""

EVENTS = {"insert": "REFERENCING NEW TABLE AS qme_new", "delete": "REFERENCING OLD TABLE AS qme_old",
          "update": "REFERENCING OLD TABLE AS qme_old NEW TABLE AS qme_new", "truncate": ""}

# our triggers of the table t that are switched on
TRIGGERS = """FROM pg_trigger g WHERE g.tgrelid = to_regclass(t) AND g.tgenabled = 'A'
              AND g.tgfoid = to_regprocedure('qme_changes.write_down()')"""


class ListFromTriggers:
    # "4.xyz": all four triggers are there. xyz changes when somebody switches one off and on again
    READY = f"""(SELECT COUNT(*) || '.' || COALESCE(md5(string_agg(g.oid || '.' || g.xmin, ',' ORDER BY g.oid)), '')
                {TRIGGERS} AND left(encode(g.tgargs, 'escape'), 4) = 'rows'
                AND EXISTS (SELECT 1 FROM pg_proc WHERE oid = g.tgfoid
                            AND 'TimeZone=' || current_setting('TimeZone') = ANY (proconfig)))"""

    def __init__(self, source):
        self.source, self.look = source, source.look
        self.others_changed = set()             # tables QME does not follow, but that changed
        self._read_until = None                 # the moment of the last read
        self._last_number = None                # the last line of the list that we have read
        self._deleted = 0                       # lines since the last VACUUM

    def why_not(self, infos):
        """None when it works here. Otherwise the reason, in words."""
        standby, user, database, may_create = self.look("""
            SELECT pg_is_in_recovery(), quote_ident(current_user), quote_ident(current_database()),
                   has_database_privilege(current_database(), 'CREATE')
                   OR EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'qme_changes' AND pg_has_role(nspowner, 'USAGE'))""")[0]
        if standby:
            return "this server is a read-only copy (a standby)"
        if not may_create:
            return ("the user may not make a schema. The owner of the database can allow it: "
                    f"GRANT CREATE ON DATABASE {database} TO {user}")
        for info in infos:
            reason = self._why_not_table(self.source.table(info))
            if reason:
                return reason
        return None

    def _why_not_table(self, table):
        reason = self.source.why_not_ordinary(table)
        if reason:
            return reason
        owner, copied = self.look("""
            SELECT pg_has_role(relowner, 'USAGE'), EXISTS (SELECT 1 FROM pg_subscription_rel WHERE srrelid = c.oid)
            FROM pg_class c WHERE c.oid = to_regclass(%s)""", [table])[0]
        if not owner:
            return f"the user does not own the table {table}"
        if copied:
            return f"{table} is filled by a subscription, and that does not call triggers"
        return None

    # ---------- begin and stop
    @staticmethod
    def is_ready(mark):
        return mark.startswith("4.")

    def prepare(self, infos, tries=20):
        """Make the list and the triggers. Reading goes on meanwhile, writing waits for a moment."""
        with self.source.changing() as db:
            db.execute("SELECT pg_advisory_xact_lock(7777)")            # two programs may start at the same moment
            zone = db.execute("SELECT quote_literal(current_setting('TimeZone'))").fetchone()[0]
            db.execute(MAKE.replace("TIME_ZONE", zone))
        for info in infos:
            self._add_triggers(self.source.table(info), "rows", tries)

    def _add_triggers(self, table, how, tries):
        """how: 'rows' writes down the rows, 'name' only that something changed."""
        def add(db):
            old = db.execute("SELECT tgname FROM pg_trigger WHERE tgrelid = %s::regclass AND NOT tgisinternal "
                             "AND left(tgname, 4) = 'qme_'", [table]).fetchall()
            for (name,) in old:
                db.execute(f"DROP TRIGGER {name} ON {table}")
            for event, rows in EVENTS.items():
                db.execute(f"CREATE TRIGGER qme_{event} AFTER {event} ON {table} {rows} "
                           f"FOR EACH STATEMENT EXECUTE FUNCTION qme_changes.write_down('{how}')")
                db.execute(f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER qme_{event}")
        self.source.when_free(add, tries)

    def exists(self):
        return self.look("SELECT to_regnamespace('qme_changes') IS NOT NULL")[0][0]

    def start(self):
        """A new, empty list. Returns our place in it: "name of the list/moment"."""
        name = secrets.token_hex(8)
        if self.look("SELECT to_regclass('qme_changes.reader') IS NULL")[0][0]:
            self.prepare([])
        with self.source.changing(wait_ms=300) as db:
            db.execute("DELETE FROM qme_changes.reader")
            db.execute("INSERT INTO qme_changes.reader SELECT %s, oid, pg_current_xact_id() FROM pg_database "
                       "WHERE datname = current_database()", [name])
            try:
                with db.transaction():
                    db.execute("TRUNCATE qme_changes.list")
            except psycopg.errors.LockNotAvailable:                     # somebody is writing just now
                db.execute("DELETE FROM qme_changes.list")
        moment = self.look("SELECT pg_current_snapshot()::text")[0][0]
        return f"{name}/{moment}"

    def drop(self):
        """Take everything away again. The triggers go with the schema."""
        def drop(db):
            db.execute("SET LOCAL client_min_messages = warning")
            db.execute("DROP SCHEMA IF EXISTS qme_changes CASCADE")
        self.source.when_free(drop)

    def watch(self, tables):
        """A question also reads these small tables. We only want to know when they change.
        Returns the tables that are new to us."""
        names = {self.source.full_name(*table): table for table in tables}
        found = self.look(f"SELECT t FROM unnest(%s::text[]) t WHERE (SELECT COUNT(*) {TRIGGERS}) < 4", [list(names)])
        for (name,) in found:
            reason = self._why_not_table(name)
            if reason:
                raise NotForMemory(f"cannot follow every table of this question: {reason}")
            try:
                self._add_triggers(name, "name", tries=1)
            except Busy:
                raise NotForMemory(f"{name} is busy, so QME cannot follow it yet") from None
        return {names[name] for (name,) in found}

    # ---------- read
    def read(self, infos, place, only_look=False):
        """Everything that was committed after our place: (changes, the new place, tables to forget).

        None: the list is gone, or there are too many changes. The lines stay there until forget().
        """
        name, _, moment = place.partition("/")
        try:
            # one SELECT, so the moment and the lines belong together. xmin: a restored backup is not our list
            lines = self.look("""
                SELECT r.now, c.number, c.writer::text, c.schema_name, c.table_name, c.sign, c.line::text
                FROM (SELECT pg_current_snapshot()::text AS now FROM qme_changes.reader
                      WHERE name = %s AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
                            AND xmin::text = (made_by::text::numeric %% 4294967296)::text) r
                     LEFT JOIN qme_changes.list c ON NOT pg_visible_in_snapshot(c.writer, %s::pg_snapshot)
                ORDER BY c.number LIMIT %s""", [name, moment, TOO_MANY_CHANGES])
        except (psycopg.errors.UndefinedTable, psycopg.errors.InvalidSchemaName):
            return None
        if not lines or len(lines) >= TOO_MANY_CHANGES:
            return None

        now = lines[0][0]
        by_name = {(info.schema, info.name): info for info in infos}
        found, forget, others = [], set(), set()
        for _, number, writer, schema, table, sign, line in lines:
            if number is None:                          # the LEFT JOIN found no lines
                continue
            info = by_name.get((schema, table))
            if info is None:
                others.add((schema, table))
            elif sign == 0:
                forget.add(info.key)
            else:
                found.append({"table": info.key, "sign": sign, "row": self._row(info, line),
                              "writer": int(writer) & 0xFFFFFFFF})
        is_new = lines[0][1] is not None
        if not only_look:
            self.others_changed = others
            if is_new:
                self._read_until, self._last_number = now, lines[-1][1]
        return found, f"{name}/{now}" if is_new else place, forget

    def changed_since(self, place, seen):
        """{(schema, table)} that changed after our place, and that somebody at the moment `seen` could already see."""
        return set(self.look("""
            SELECT DISTINCT schema_name, table_name FROM qme_changes.list
            WHERE NOT pg_visible_in_snapshot(writer, %s::pg_snapshot) AND pg_visible_in_snapshot(writer, %s::pg_snapshot)""",
                             [place.partition("/")[2], seen]))

    def waiting_mb(self):
        """About how much was written since we read the list the last time."""
        found = self.look("""SELECT last_value FROM pg_sequences
                             WHERE schemaname = 'qme_changes' AND sequencename = 'list_number_seq'""")
        if not found or found[0][0] is None:
            return 0.0
        if self._last_number is None:                   # the first look of this session
            first = self.look("SELECT MIN(number) FROM qme_changes.list")[0][0]
            self._last_number = found[0][0] if first is None else first - 1
        return max(0, found[0][0] - self._last_number) * 500 / 1e6      # a line has about 500 letters

    def nothing_new(self):
        """A quiet moment. Many deleted lines still take space, and every look would walk over them."""
        if self._deleted > 5000:
            self._deleted = 0
            self.source.run_alone("VACUUM qme_changes.list")

    def forget(self):
        """The memory has everything up to here, so delete it from the list."""
        if self._read_until is not None:
            self._deleted += self.look("""
                WITH gone AS (DELETE FROM qme_changes.list WHERE pg_visible_in_snapshot(writer, %s::pg_snapshot) RETURNING 1)
                SELECT COUNT(*) FROM gone""", [self._read_until])[0][0]

    @staticmethod
    def _row(info, line):
        """'{"id": 5, "city": "Cairo", ...}' -> the values as Python needs them."""
        convert = {"int": int, "decimal": Decimal, "date": date.fromisoformat, "text": str}
        row = {}
        for name, value in json.loads(line, parse_float=Decimal).items():
            if value is not None and name in info.kinds:
                if info.moment and name == info.date:
                    value = value[:10]                  # "2026-02-10T14:30:00+02:00"
                row[name] = convert.get(info.kinds[name], lambda same: same)(value)
        return row
