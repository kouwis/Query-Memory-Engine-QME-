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
def world(shop, can_follow):
    """A database with two small tables, and an engine that follows them."""
    world = World(shop)
    yield world
    world.engine.stop_following()
    world.engine.close()
    world.write("DROP TABLE s1, s2")


class World:
    def __init__(self, dsn):
        self.dsn, self.file = dsn, fresh(FILE)
        with psycopg.connect(dsn) as db:
            make(db)
        self.start()

    def start(self):
        self.engine = Engine(PostgresSource(self.dsn), {"s1": "d", "s2": "d"}, Settings(memory_file=self.file), follow_changes=True)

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
    world.die_in(world.engine.source, "forget_changes")         # the memory was written, PostgreSQL does not know it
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
    world.write("ALTER TABLE s1 REPLICA IDENTITY FULL")
    world.write("ALTER TABLE s2 REPLICA IDENTITY FULL")
    world.check()


def test_list_of_changes_is_gone(world):
    world.check()
    world.write(f"SELECT pg_drop_replication_slot('{world.engine.source.slot}')")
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
    world.engine = Engine(PostgresSource(world.dsn), {"s1": "d", "s2": "d"}, Settings(memory_file=world.file))
    assert not world.engine.source.log_exists()
    world.check()                       # the old memory is gone, because nobody told us about the new row
    assert not world.engine.source.log_exists()
    world.engine.close()
    world.start()
    world.write(NEW % (900007, 78))
    world.check()
    assert world.engine.source.log_exists()
