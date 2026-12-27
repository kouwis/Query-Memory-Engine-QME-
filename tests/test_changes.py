"""The data changes, tables are emptied, the program dies in the middle: the answers must stay right."""
import psycopg
import pytest
from helpers import cleaned as same
from helpers import fresh
from two_tables import QUESTIONS, make

from qme import Engine, PostgresSource, Settings

FILE = "qme_changes.duckdb"
NEW = "INSERT INTO s1 VALUES (%d, '2026-02-10', 'Cairo', 'TVs', 1, %d, 5, 'n', '')"


@pytest.fixture
def world(shop, way):
    """A database with two small tables, and an engine that follows them."""
    world = World(shop, way)
    yield world
    world.engine.stop_following()
    world.engine.close()
    world.write("DROP TABLE s1, s2")


class World:
    def __init__(self, dsn, way):
        self.dsn, self.file, self.way = dsn, fresh(FILE), way
        with psycopg.connect(dsn) as db:
            make(db)
        self.start()

    def start(self):
        self.engine = self.open(self.file)

    def open(self, file, follow=None):
        return Engine(PostgresSource(self.dsn), {"s1": "d", "s2": "d"}, Settings(memory_file=file),
                      follow_changes=self.way if follow is None else follow)

    def write(self, sql):
        with psycopg.connect(self.dsn, autocommit=True) as db:
            db.execute(sql)

    def check(self):
        """Ask everything, and compare it with PostgreSQL."""
        for question in QUESTIONS:
            for table in ("s1", "s2"):
                sql = question.format(t=table)
                answer = self.engine.ask(sql)
                rows, columns = self.engine.source.run(sql)
                assert answer.columns == columns
                assert "LIMIT" in sql or same(answer.rows) == same(rows), (sql, answer.came_from, answer.why)

    def die_in(self, thing, name, after=False):
        """Ask, and stop the program in the middle of the method thing.name."""
        real = getattr(thing, name)

        def die(*values):
            if after:
                real(*values)
            raise KeyboardInterrupt
        setattr(thing, name, die)
        with pytest.raises(KeyboardInterrupt):
            self.engine.ask(QUESTIONS[0].format(t="s1"))
        setattr(thing, name, real)


def test_stopped_in_the_middle(world):
    world.check()
    world.write(NEW % (900001, 31))
    world.die_in(world.engine.changes.list, "forget")         # the memory was written, PostgreSQL does not know it
    world.check()
    world.write(NEW % (900002, 33))
    world.die_in(world.engine.changes, "_add", after=True)      # the memory was not saved yet
    world.check()


def test_changes_while_closed(world):
    world.check()
    world.engine.close()
    world.write(NEW % (900003, 35))
    world.write("DELETE FROM s1 WHERE id = 5")
    world.write("UPDATE s2 SET d = '2027-08-01', city = 'Suez' WHERE id = 7")
    world.start()
    world.check()


def test_emptied_and_made_again(world):
    world.check()
    world.write("TRUNCATE s1")
    world.check()
    world.write(NEW % (900004, 35))
    world.check()
    world.write("TRUNCATE s1, s2")
    world.check()
    with psycopg.connect(world.dsn) as db:
        make(db)
    world.check()
    world.write("UPDATE s1 SET amount = 7, city = 'Suez' WHERE id < 50")
    world.write("DELETE FROM s2 WHERE id < 50")
    world.check()


def test_list_of_changes_is_gone(world):
    world.check()
    world.engine.changes.list.drop()
    world.write(NEW % (900005, 35))
    world.check()


def test_columns_and_big_load(world):
    world.check()
    world.write("ALTER TABLE s1 DROP COLUMN note")
    world.write("ALTER TABLE s1 ADD COLUMN more int DEFAULT 3")
    world.check()
    world.write("INSERT INTO s2 SELECT i, '2026-03-03', 'Giza', 'TVs', 1, 1, 1, 'n', '' FROM generate_series(2000001, 2201000) i")
    world.check()
    world.engine.quiet_work()
    world.check()


def test_old_databases_have_big_transaction_numbers():
    """PostgreSQL writes only the last 32 bits of a transaction number into its list of changes."""
    seen, big = PostgresSource.already_seen, 5 << 32
    moment = f"{big + 100}:{big + 105}:{big + 103}"             # 103 was still running, everything from 105 on is new
    assert seen({"writer": 90}, moment)
    assert not seen({"writer": 103}, moment)
    assert seen({"writer": 104}, moment)
    assert not seen({"writer": 105}, moment)
    assert seen({"writer": (1 << 32) - 3}, f"{big + 2}:{big + 5}:")
    assert not seen({"writer": 3}, f"{big - 2}:{big - 1}:")


def test_only_followed_when_asked(world):
    """follow_changes=False makes no list of changes in PostgreSQL, also when an earlier session did."""
    world.check()
    world.engine.stop_following()
    world.engine.close()
    world.write(NEW % (900006, 77))
    world.engine = world.open(world.file, follow=False)
    assert not world.engine.changes.left_behind()
    world.check()                       # the old memory is gone, because nobody told us about the new row
    assert not world.engine.changes.left_behind()
    world.engine.close()
    world.start()
    world.write(NEW % (900007, 78))
    world.check()
    assert world.engine.changes.left_behind()


def test_two_programs(world):
    """Another program with its own memory follows the same tables. Nobody may miss a change."""
    world.check()
    world.engine.close()
    world.write(NEW % (900008, 79))
    other = world.open(fresh("qme_other.duckdb"))
    other.ask(QUESTIONS[0].format(t="s1"))
    world.write(NEW % (900009, 80))
    world.start()                       # both are open now, and take turns
    for number in range(3):
        world.write(NEW % (900010 + number, 81))
        world.check()
        for question in QUESTIONS[:3]:
            sql = question.format(t="s1")
            assert same(other.ask(sql).rows) == same(other.source.run(sql)[0])
    other.close()


# ---------- only for the triggers
@pytest.fixture
def by_triggers(shop):
    world = World(shop, "triggers")
    world.check()
    yield world
    world.engine.stop_following()
    world.engine.close()
    world.write("DROP TABLE s1, s2")


def came_from(world, table="s1"):
    """Ask twice: the second answer has to come from the memory, and it has to be right."""
    sql = QUESTIONS[0].format(t=table)
    world.engine.ask(sql)
    answer = world.engine.ask(sql)
    assert same(answer.rows) == same(world.engine.source.run(sql)[0]), answer.why
    return answer.came_from


def test_every_kind_of_write(by_triggers):
    world = by_triggers
    row = "(%d, '2026-02-10', 'Cairo', 'TVs', 1, 50, 5, 'n', '')"
    for sql in [
        f"INSERT INTO s1 VALUES {row % 1} ON CONFLICT (id) DO UPDATE SET amount = 99, city = 'Tanta'",
        f"MERGE INTO s1 USING (VALUES (2), (900100)) v (i) ON id = i WHEN MATCHED AND i = 2 THEN DELETE "
        f"WHEN NOT MATCHED THEN INSERT VALUES {row % 900100}",
        "WITH gone AS (DELETE FROM s1 WHERE id BETWEEN 10 AND 20 RETURNING *) INSERT INTO s1 SELECT id + 910000, d, city, "
        "'Books', shop, amount, price, note, long FROM gone",
        f"BEGIN; INSERT INTO s1 VALUES {row % 900101}; SAVEPOINT a; INSERT INTO s1 VALUES {row % 900102}; ROLLBACK TO a; COMMIT",
        f"BEGIN; INSERT INTO s1 VALUES {row % 900103}; ROLLBACK",
        "UPDATE s1 SET amount = 1 WHERE false",
        f"SET session_replication_role = replica; INSERT INTO s1 VALUES {row % 900104}",
    ]:
        if "MERGE" in sql and world.engine.source.look("SHOW server_version_num")[0][0] < "150000":
            continue
        world.write(sql)
        assert came_from(world) == "memory", sql
    with psycopg.connect(world.dsn) as db, db.cursor().copy("COPY s1 FROM STDIN") as copy:
        copy.write_row((900105, "2026-02-11", "Giza", "TVs", 1, 60, 5, "n", ""))
    assert came_from(world) == "memory"
    world.check()


def test_somebody_touches_the_triggers(by_triggers):
    world = by_triggers
    world.write("ALTER TABLE s1 DISABLE TRIGGER ALL")
    world.write(NEW % (900200, 11))
    world.write("ALTER TABLE s1 ENABLE TRIGGER ALL")
    came_from(world)
    world.write("DROP TRIGGER qme_insert ON s1")
    world.write(NEW % (900201, 12))
    came_from(world)
    world.write("CREATE TABLE other (LIKE s1 INCLUDING ALL)")           # a common way to load: fill a new table and swap
    world.write("INSERT INTO other SELECT * FROM s1 WHERE id < 3000")
    world.write("BEGIN; ALTER TABLE s1 RENAME TO old; ALTER TABLE other RENAME TO s1; COMMIT")
    came_from(world)
    world.write(NEW % (900202, 13))
    assert came_from(world) == "memory"
    world.write("DROP SCHEMA qme_changes CASCADE")
    world.write(NEW % (900203, 14))
    came_from(world)
    world.write(NEW % (900204, 15))
    assert came_from(world) == "memory"
    world.write("DROP TABLE old")


def test_other_people_write(by_triggers):
    """Somebody without any rights on our schema writes, and strange columns do not stop him."""
    world = by_triggers
    world.write("DROP ROLE IF EXISTS qme_writer")
    world.write("CREATE ROLE qme_writer")
    world.write("GRANT INSERT, SELECT ON s1 TO qme_writer")
    world.write("ALTER TABLE s1 ADD qme_row int, ADD qme_rows int, ADD x json, ADD writer text, ADD line float8, ADD t tstzrange")
    came_from(world)
    world.write("SET ROLE qme_writer; INSERT INTO s1 VALUES (900300, '2026-02-10', 'Cairo', 'TVs', 1, 50, 5, 'n', '', 1, 2, "
                "'{\"a\": \"\\u0000\"}', 'w', 'NaN', '[2026-01-01,)')")
    assert came_from(world) == "memory"
    world.write("REVOKE ALL ON s1 FROM qme_writer")
    world.write("DROP ROLE qme_writer")


def test_big_load_is_one_line(by_triggers):
    world = by_triggers
    world.engine.close()
    world.write("INSERT INTO s2 SELECT i, '2026-03-03', 'Giza', 'TVs', 1, 1, 1, 'n', '' FROM generate_series(2000001, 2201000) i")
    with psycopg.connect(world.dsn) as db:
        assert db.execute("SELECT COUNT(*), SUM(sign) FROM qme_changes.list").fetchone() == (1, 0)
    world.start()
    world.check()


def test_small_tables_change(by_triggers):
    """The names of the shops are in a small table that nobody told QME about."""
    world = by_triggers
    world.write("CREATE TABLE shops AS SELECT i AS id, 'Shop ' || i AS name, 'r' || i % 2 AS region FROM generate_series(0, 6) i")
    world.write("ALTER TABLE shops ADD PRIMARY KEY (id)")
    world.write("ANALYZE shops")
    world.engine.settings.times_faster = 0
    sql = "SELECT k.region, SUM(s.amount) / COUNT(*) FROM s1 s JOIN shops k ON k.id = s.shop GROUP BY k.region"
    places = []
    for change in [None, "UPDATE shops SET region = 'new' WHERE id = 3", "DELETE FROM shops WHERE id = 4", "TRUNCATE shops",
                   "INSERT INTO shops VALUES (1, 'a', 'b')", NEW % (900400, 1000)]:
        if change:
            world.write(change)
        for _ in range(2):
            world.engine.quiet_work()
            answer = world.engine.ask(sql)
            assert same(answer.rows) == same(world.engine.source.run(sql)[0]), (change, answer.came_from, answer.why)
        places.append(answer.came_from)
    assert places == ["memory"] * 6, (places, answer.why)
    world.write("DROP TABLE shops")


def test_nothing_stays_behind(by_triggers):
    world = by_triggers
    world.engine.stop_following()
    with psycopg.connect(world.dsn) as db:
        assert db.execute("SELECT COUNT(*) FROM pg_trigger WHERE tgname LIKE 'qme%'").fetchone()[0] == 0
        assert db.execute("SELECT to_regnamespace('qme_changes')").fetchone()[0] is None
    world.write(NEW % (900500, 11))


def test_rows_without_a_date(world):
    """Every fiftieth row has no date. A hard question must not forget them."""
    world.engine.settings.times_faster = 0
    for condition in ["d IS NULL", "d IS NULL OR d >= '2026-05-01'", "NOT (d < '2026-05-01')", "d IS DISTINCT FROM '2026-05-01'"]:
        sql = f"SELECT city, AVG(amount) FROM s1 WHERE {condition} GROUP BY city"
        for _ in range(3):
            answer = world.engine.ask(sql)
            assert same(answer.rows) == same(world.engine.source.run(sql)[0]), (sql, answer.came_from)
            world.engine.quiet_work()
        assert answer.came_from == "memory", answer.why


def test_half_a_summary_is_finished(by_triggers):
    """There is a summary with two of the months. A hard question about all of them: a quiet moment reads the others."""
    engine = by_triggers.engine
    engine.memory.rows("DELETE FROM notebook")
    for summary in engine.memory.summaries():
        engine.memory.drop(summary.id)
    engine.settings.times_faster = 0
    engine.ask("SELECT shop, SUM(amount), COUNT(*) FROM s1 WHERE d >= '2026-03-01' AND d < '2026-05-01' GROUP BY shop")
    sql = "SELECT shop, SUM(amount) / COUNT(*) FROM s1 GROUP BY shop"
    assert engine.ask(sql).came_from == "table"
    engine.quiet_work()
    answer = engine.ask(sql)
    assert answer.came_from == "memory" and same(answer.rows) == same(engine.source.run(sql)[0])
