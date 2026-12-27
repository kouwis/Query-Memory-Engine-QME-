"""Several programs change the data without a pause while several agents ask. Every answer must be right.

    python tests/stress.py [seconds] [seed]
"""
import multiprocessing
import random
import sys
import threading
import time
from decimal import Decimal

import psycopg
from helpers import cleaned as same
from helpers import dsn, fresh, make_database
from two_tables import CITIES, KINDS, QUESTIONS, make

from qme import Engine, PostgresSource, Settings

DSN = dsn("qme_test")

SECONDS = int(sys.argv[1]) if len(sys.argv) > 1 else 20
SEED = int(sys.argv[2]) if len(sys.argv) > 2 else 1
def writer(k, stop, commits, seed):
    r = random.Random(seed * 100 + k)
    db = psycopg.connect(DSN)
    ids, n = {"s1": [], "s2": []}, 10_000_000 * k
    while not stop.is_set():
        t = r.choice(["s1", "s2"])
        saved = {x: list(v) for x, v in ids.items()}
        day = None if r.random() < .05 else f"202{r.choice('6666667')}-{r.randint(1, 12):02}-{r.randint(1, 28):02}"
        for _ in range(r.randint(1, 5)):
            what = r.random()
            if what < .45 or not ids[t]:
                n += 1
                db.execute(f"INSERT INTO {t} VALUES (%s,%s,%s,%s,%s,%s,%s,'n',%s)", [n, day, r.choice(CITIES), r.choice(KINDS),
                           r.choice([1, 2, None]), r.choice([None, r.randint(-50, 999)]), Decimal(r.randint(0, 99999)) / 100, "z" * r.choice([1, 9000])])
                ids[t].append(n)
            elif what < .8:
                db.execute(f"UPDATE {t} SET amount=%s, city=%s, d=%s WHERE id=%s", [r.randint(1, 999), r.choice(CITIES), day, r.choice(ids[t] + [5])])
            else:
                db.execute(f"DELETE FROM {t} WHERE id=%s", [ids[t].pop(r.randrange(len(ids[t])))])
        if r.random() < .1:
            n += 1
            db.execute("SAVEPOINT a")
            db.execute(f"INSERT INTO {t} VALUES (%s, '2026-05-05', 'Giza', 'TVs', 1, 7, 1, 'n', '')", [-n])
            db.execute(r.choice(["ROLLBACK TO a", "RELEASE a"]))
        if r.random() < .15:
            db.rollback()
            ids = saved
        else:
            # every transaction also moves money between two rows: the total of shop 99 never changes
            a, b, x = r.randint(1, 40), r.randint(1, 40), r.randint(1, 30)
            db.execute("SELECT 1 FROM s1 WHERE id IN (%s, %s) ORDER BY id FOR UPDATE", [-a * 1000, -b * 1000])
            db.execute("UPDATE s1 SET amount = amount - %s WHERE id = %s", [x, -a * 1000])
            db.execute("UPDATE s1 SET amount = amount + %s, d = %s WHERE id = %s", [x, "2026-0%d-11" % r.randint(1, 9), -b * 1000])
            db.commit()
        with commits.get_lock():
            commits.value += 1
        if r.random() < .3:
            time.sleep(r.random() * .02)
    db.close()


def main():
    random.seed(SEED)
    make_database("qme_test")
    with psycopg.connect(DSN) as db:
        make(db)
        for i in range(1, 41):
            db.execute("INSERT INTO s1 VALUES (%s, '2026-02-03', 'Giza', 'TVs', 99, 1000, 1, 'm', '')", [-i * 1000])
    settings = Settings(memory_file=fresh("qme_stress.duckdb"), piece_seconds=random.choice([0, .5]), memory_mb=random.choice([.3, 200]), least_extra_seconds=random.choice([.0, .5, 5]),
                        wait_seconds=random.choice([.05, .3]), max_rows=random.choice([40, 500, 300_000]))
    engine = Engine(PostgresSource(DSN), {"s1": "d", "s2": "d"}, settings, follow_changes=True)
    plans, read_for = {}, engine.shared.read_for

    def counted(room):                          # which of the three plans for shared reads was used, how many times?
        try:
            return read_for(room)
        finally:
            name = (room.plan).split("->")[-1].strip()[:40]
            plans[name] = plans.get(name, 0) + 1
    engine.shared.read_for = counted
    bad, came, whys = [], {}, {}
    commits, asked = multiprocessing.Value("i", 0), [0]

    def agent(k, stop):
        r = random.Random(SEED * 1000 + k)
        while not stop.is_set():
            a = engine.ask("SELECT SUM(amount), COUNT(*) FROM s1 WHERE shop = 99", who=f"agent {k}")
            if a.rows != [(40000, 40)] and same(a.rows) != same([(40000, 40)]):
                bad.append(("money", a.rows, a.came_from, a.why))
            a = engine.ask(r.choice(QUESTIONS).format(t=r.choice(["s1", "s2"])), who=f"agent {k}")
            came[a.came_from] = came.get(a.came_from, 0) + 1
            if a.why:
                whys[a.why[:60]] = whys.get(a.why[:60], 0) + 1
            asked[0] += 1
            if r.random() < .03:
                engine.quiet_work()
            if r.random() < .02:
                for s in engine.memory.summaries()[:1]:
                    with engine.memory.lock:
                        engine.memory.drop(s.id)
            if r.random() < .004 and k == 0:
                with psycopg.connect(DSN) as db:
                    db.execute(r.choice(["TRUNCATE s2", "ALTER TABLE s2 ADD COLUMN IF NOT EXISTS extra int DEFAULT 5"]))

    end, rounds = time.time() + SECONDS, 0
    while time.time() < end:
        stop = multiprocessing.Event()          # the writers are other programs, like in real life
        threads = [multiprocessing.Process(target=writer, args=(k + 1 + rounds * 3, stop, commits, SEED)) for k in range(3)]
        threads += [threading.Thread(target=agent, args=(k, stop)) for k in range(4)]
        for t in threads:
            t.start()
        time.sleep(4)
        stop.set()
        for t in threads:
            t.join()
        rounds += 1
        for t in ("s1", "s2"):                  # everything is quiet now: compare with the table
            for question in QUESTIONS:
                question = question.format(t=t)
                for _ in range(2):
                    a = engine.ask(question)
                    direct, _ = engine.source.run(question)
                    if same(a.rows) != same(direct) and "LIMIT" not in question:
                        bad.append((question, a.came_from, a.why, same(a.rows)[:3], same(direct)[:3]))
    engine.stop_following()
    left = engine.memory.rows("SELECT COUNT(*) FROM summaries WHERE temp")[0][0]
    print(f"seed {SEED}: {commits.value} commits, {asked[0]} questions meanwhile {came}, {rounds} rounds, "
          f"temporary summaries left: {left}, wrong: {len(bad)}")
    print("  shared reads:", plans)
    print("  reasons:", whys, "| last problem:", repr(engine.last_problem)[:200])
    for b in bad[:5]:
        print("  WRONG", b)
    return not bad and (engine.last_problem is None or "lock timeout" in str(engine.last_problem))


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
