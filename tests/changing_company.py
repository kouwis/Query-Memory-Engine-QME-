"""A small company whose data never stands still: new invoices, cancelled ones, lines that move to another invoice,
new customers, corrected dates, emptied tables ... After every round all 40 questions are asked, and every answer is
compared with the one that PostgreSQL gives. It takes a few minutes.

    python tests/changing_company.py [rounds] [seed] [invoice lines]
"""
import random
import subprocess
import sys
import threading
import time
import traceback

import psycopg
from helpers import ADMIN_DSN, ROOT, dsn, fresh, same      # first: it says where the other modules are

from company_questions import all_questions

from qme import Engine, PostgresSource, Settings

SEED = int(sys.argv[2]) if len(sys.argv) > 2 else 1
COMPANY = f"qme_company_test{SEED}"
COMPANY_DSN = dsn(COMPANY)
COMPANY_TABLES = {"vbrp": "erdat", "vbrk": "fkdat", "mseg": "budat"}
ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 30
LINES = sys.argv[3] if len(sys.argv) > 3 else "40000"
DAYS = ["2024-01-01", "2024-02-29", "2025-06-30", "2025-12-31", "2026-01-01", "2026-03-31", "2026-11-30", "2026-12-20", "2027-01-05", "2023-12-31"]
CITIES = ["Cairo", "القاهرة", "", None, 'say "hi", ok', "O'Brien", "two\nlines"]


class Life:
    """What happens in a company. Every method is one kind of event."""

    def __init__(self, seed):
        self.r, self.db, self.n = random.Random(seed), psycopg.connect(COMPANY_DSN), 10_000_000 + seed * 1_000_000

    def some(self, what, table, n=1, where="TRUE"):
        rows = self.db.execute(f"SELECT {what} FROM {table} WHERE {where} ORDER BY hashtext({what.split(',')[0]}::text || %s) LIMIT %s",
                               [str(self.r.random()), n]).fetchall()
        return rows if n > 1 else rows[0] if rows else None

    def new_invoice(self, head=True, lines=True):
        r, self.n = self.r, self.n + 1
        number, day = f"{self.n:010}", r.choice(DAYS)
        if head:
            self.db.execute("""INSERT INTO vbrk SELECT mandt, %s, %s, %s, waerk, vkorg, vtweg, %s, kunrg, %s, %s, ernam, %s, %s, %s, zterm, bukrs, %s
                               FROM (SELECT * FROM vbrk ORDER BY hashtext(vbeln || %s) LIMIT 1) x""",
                            [number, r.choice(["F2", "RE", "G2", None]), r.choice(["M", "O", "N", None]), r.choice([f"{r.randint(1, 2000):010}", None, "new one"]),
                             day, day, r.choice([None, r.randint(-999, 99999) / 100]), 1.4, r.choice(["X", None, ""]), r.choice(["C15", None]), str(r.random())])
        for i in range(r.randint(1, 5) if lines else 0):
            self.line(number, (i + 1) * 10, day)
        return number, day

    def line(self, number, place, day):
        r = self.r
        self.db.execute("""INSERT INTO vbrp SELECT mandt, %s, %s, %s, %s, matkl, werks, pstyv, vkbur, vkgrp, prctr, %s, vrkme, %s, mwsbp, %s, kzwi1, aubel, zzf07, zzc22
                           FROM (SELECT * FROM vbrp ORDER BY hashtext(vbeln || %s) LIMIT 1) x ON CONFLICT DO NOTHING""",
                        [number, place, day, r.choice([f"M{r.randint(1, 1000):09}", None, "gone"]), r.choice([0, 1, 2.5, None]),
                         r.choice([None, r.randint(-999, 999999) / 100]), r.randint(0, 9999) / 100, str(r.random())])

    def cancelled(self):
        self.db.execute("UPDATE vbrk SET fksto = CASE WHEN fksto = 'X' THEN NULL ELSE 'X' END WHERE vbeln = ANY(%s)", [[v for v, in self.some("vbeln", "vbrk", 5)]])

    def head_changes(self):
        r = self.r
        self.db.execute("UPDATE vbrk SET fkdat = %s, kunag = %s, fkart = %s, netwr = netwr + 1.5 WHERE vbeln = %s",
                        [r.choice(DAYS), f"{r.randint(1, 2000):010}", r.choice(["F2", "G2"]), self.some("vbeln", "vbrk")[0]])

    def line_changes(self):
        r = self.r
        for v, p in self.some("vbeln, posnr", "vbrp", 5):
            what, value = r.choice([("netwr", r.randint(-999, 999999) / 100), ("netwr", None), ("matnr", f"M{r.randint(1, 1000):09}"), ("matkl", None), ("fkimg", 7),
                                    ("erdat", r.choice(DAYS)), ("wavwr", None), ("werks", "9999"), ("pstyv", "REN"), ("zzf07", None), ("aubel", "a[t]:'z', ")])
            self.db.execute(f"UPDATE vbrp SET {what} = %s WHERE vbeln = %s AND posnr = %s", [value, v, p])

    def line_moves(self):                       # to another invoice, or to one that does not exist (yet)
        v, p = self.some("vbeln, posnr", "vbrp")
        self.n += 1
        to = self.r.choice([self.some("vbeln", "vbrk")[0], f"{self.n:010}"])
        self.db.execute("UPDATE vbrp SET vbeln = %s, posnr = 990 WHERE vbeln = %s AND posnr = %s AND NOT EXISTS (SELECT 1 FROM vbrp WHERE vbeln = %s AND posnr = 990)", [to, v, p, to])

    def number_changes(self):
        self.n += 1
        old = self.some("vbeln", "vbrk")[0]
        self.db.execute("UPDATE vbrk SET vbeln = %s WHERE vbeln = %s", [f"{self.n:010}", old])
        if self.r.random() < .5:
            self.db.execute("UPDATE vbrp SET vbeln = %s WHERE vbeln = %s", [f"{self.n:010}", old])

    def deleted(self):
        v = self.some("vbeln", "vbrk")[0]
        what = self.r.random()
        if what < .7:
            self.db.execute("DELETE FROM vbrp WHERE vbeln = %s" + (" AND posnr = 10" if what < .3 else ""), [v])
        if what > .4:
            self.db.execute("DELETE FROM vbrk WHERE vbeln = %s", [v])

    def the_biggest_goes(self):                 # MIN and MAX have to be found again
        for t, order in (("vbrk", "netwr DESC NULLS LAST"), ("vbrk", "fkdat DESC"), ("vbrk", "netwr"), ("vbrp", "netwr DESC NULLS LAST")):
            self.db.execute(f"DELETE FROM {t} WHERE ctid = (SELECT ctid FROM {t} ORDER BY {order} LIMIT 1)")

    def comes_and_goes(self):                   # nobody asks in between: these values must leave no trace
        v, day, netwr = self.some("vbeln, fkdat, netwr", "vbrk")
        self.db.execute("UPDATE vbrk SET fkdat = '2027-01-31', netwr = 99999999 WHERE vbeln = %s", [v])
        self.db.execute("UPDATE vbrp SET netwr = 88888888 WHERE vbeln = %s AND posnr = 10", [v])
        number, _ = self.new_invoice()
        self.db.commit()
        self.db.execute("UPDATE vbrk SET fkdat = %s, netwr = %s WHERE vbeln = %s", [day, netwr, v])
        self.db.execute("UPDATE vbrp SET netwr = 5 WHERE vbeln = %s AND posnr = 10", [v])
        self.db.execute("DELETE FROM vbrk WHERE vbeln = %s", [number])

    def head_comes_later(self):
        number, day = self.new_invoice(head=False)
        self.db.commit()
        self.db.execute("INSERT INTO vbrk SELECT mandt, %s, fkart, vbtyp, waerk, vkorg, vtweg, kunag, kunrg, %s, erdat, ernam, netwr, mwsbk, fksto, zterm, bukrs, zzc15 FROM vbrk LIMIT 1", [number, day])

    def customer_changes(self):
        r = self.r
        self.db.execute("UPDATE kna1 SET land1 = %s, ort01 = %s, brsch = %s WHERE kunnr = ANY(%s)",
                        [r.choice(["EG", "SA", "DE", None]), r.choice(CITIES), r.choice(["RETL", None]), [k for k, in self.some("kunnr", "kna1", 20)]])
        if r.random() < .3:
            self.db.execute("DELETE FROM kna1 WHERE kunnr = %s", [self.some("kunnr", "kna1")[0]])
        if r.random() < .3:
            self.db.execute("INSERT INTO kna1 VALUES ('100', 'new one', 'New', 'EG', 'Giza', '01', 'RETL', 'KUNA', '2026-01-01') ON CONFLICT DO NOTHING")

    def product_changes(self):
        self.db.execute("UPDATE mara SET matkl = %s, mtart = %s WHERE matnr = ANY(%s)", ["G001", "HAWA", [m for m, in self.some("matnr", "mara", 20)]])
        self.db.execute("UPDATE makt SET maktx = %s WHERE matnr = %s", ["new, \"name\"", self.some("matnr", "makt")[0]])
        self.db.execute("UPDATE marc SET maabc = 'A', ekgrp = NULL WHERE matnr = %s", [self.some("matnr", "marc")[0]])

    def lists_change(self):
        self.db.execute("UPDATE tcurr SET ukurs = ukurs * 1.01 WHERE fcurr = %s", [self.r.choice(["USD", "SAR", "EUR"])])
        self.db.execute("UPDATE zsd_ziel SET zzwert = zzwert + 1000 WHERE monat = %s", [self.r.randint(1, 12)])
        self.db.execute("UPDATE t023t SET wgbez = 'other name' WHERE matkl = 'G00' || %s", [str(self.r.randint(1, 9))])

    def stock_moves(self):
        r = self.r
        for _ in range(5):
            self.n += 1
            self.db.execute("""INSERT INTO mseg SELECT mandt, %s, mjahr, zeile, %s, bwart, matnr, werks, lgort, %s, %s, dmbtr, ebeln
                               FROM (SELECT * FROM mseg ORDER BY hashtext(mblnr || %s) LIMIT 1) x""",
                            [f"{self.n:010}", r.choice(DAYS), r.choice(["S", "H"]), r.randint(1, 99), str(r.random())])
        self.db.execute("DELETE FROM mseg WHERE mblnr = %s", [self.some("mblnr", "mseg")[0]])
        self.db.execute("UPDATE mseg SET menge = menge + 1, budat = %s WHERE mblnr = %s", [r.choice(DAYS), self.some("mblnr", "mseg")[0]])

    def taken_back(self):
        self.db.commit()
        self.new_invoice()
        self.cancelled()
        self.db.rollback()

    def half_taken_back(self):
        self.db.execute("SAVEPOINT a")
        self.new_invoice()
        self.db.execute("ROLLBACK TO a")
        self.new_invoice()

    # ---------- big and rare
    def big_change(self):
        self.db.execute("UPDATE vbrp SET netwr = netwr + 0.01 WHERE posnr = 10")

    def big_load(self):
        self.n += 100_000
        self.db.execute("""INSERT INTO vbrk SELECT mandt, lpad((vbeln::bigint + %s)::text, 10, '0'), fkart, vbtyp, waerk, vkorg, vtweg, kunag, kunrg, fkdat + 3, erdat, ernam, netwr,
                           mwsbk, fksto, zterm, bukrs, zzc15 FROM vbrk WHERE vbeln ~ '^00900' ORDER BY vbeln LIMIT 1500 ON CONFLICT DO NOTHING""", [self.n])
        self.db.execute("""INSERT INTO vbrp SELECT mandt, lpad((vbeln::bigint + %s)::text, 10, '0'), posnr, erdat, matnr, matkl, werks, pstyv, vkbur, vkgrp, prctr, fkimg, vrkme, netwr,
                           mwsbp, wavwr, kzwi1, aubel, zzf07, zzc22 FROM vbrp WHERE vbeln ~ '^00900' ORDER BY vbeln LIMIT 4000 ON CONFLICT DO NOTHING""", [self.n])

    def emptied(self):
        t = self.r.choice(["mseg", "kna1", "vbrp", "vbrk", "tcurr"])
        self.db.execute(f"CREATE TEMP TABLE keep AS SELECT * FROM {t}")
        self.db.execute(f"TRUNCATE {t}")
        self.db.execute(f"INSERT INTO {t} SELECT * FROM keep WHERE hashtext(keep::text) % 10 <> 0")
        self.db.execute("DROP TABLE keep")

    def new_column(self):
        self.n += 1
        self.db.execute(f"ALTER TABLE {self.r.choice(['vbrk', 'vbrp', 'kna1'])} ADD COLUMN zz{self.n} int DEFAULT 3")

    OFTEN = [new_invoice, cancelled, head_changes, line_changes, line_moves, number_changes, deleted, the_biggest_goes, comes_and_goes, head_comes_later,
             customer_changes, product_changes, lists_change, stock_moves, taken_back, half_taken_back]
    RARE = [big_change, big_load, emptied, new_column]

    def go(self, rare=True):
        done = []
        for _ in range(self.r.randint(1, 6)):
            what = self.r.choice(self.RARE if rare and self.r.random() < .06 else self.OFTEN)
            for _ in range(self.r.randint(1, 4) if what in self.OFTEN else 1):
                what(self)
            done.append(what.__name__)
            if self.r.random() < .7:
                self.db.commit()
        self.db.commit()
        return done


def open_engine(file):
    # times_faster=0: keep a summary for every question, also when it is not worth it. This is a test
    engine = Engine(PostgresSource(COMPANY_DSN), COMPANY_TABLES, Settings(file, memory_mb=1000, times_faster=0), follow_changes=True)
    return engine


class Check:
    def __init__(self):
        self.count, self.wrong, self.problems, self.lock = {}, 0, {}, threading.Lock()

    def one(self, engine, name, sql, right, a, note):
        ok = same(a.rows, right[0]) and a.columns == right[1]
        with self.lock:
            self.count[a.came_from] = self.count.get(a.came_from, 0) + 1
            if a.why.startswith("problem"):
                self.problems[a.why[:150]] = self.problems.get(a.why[:150], 0) + 1
            if not ok:
                self.wrong += 1
                print(f"WRONG {name} from {a.came_from} {note}")
                left, there = sorted(map(str, a.rows)), sorted(map(str, right[0]))
                print("   qme     ", [x for x in left if x not in there][:3], "\n   postgres", [x for x in there if x not in left][:3], len(left), len(there), flush=True)

    def all(self, engine, version, note=""):
        for name, _, sql in all_questions(version):
            self.one(engine, name, sql, engine.source.run(sql), engine.ask(sql, who="analyst"), note)


def main():
    subprocess.run([sys.executable, str(ROOT / "benchmarks" / "company_data.py"), LINES, COMPANY], check=True, stdout=subprocess.DEVNULL)
    file, check, life, start = fresh(f"{COMPANY}.duckdb"), Check(), Life(SEED), time.time()
    engine = open_engine(file)
    for v in (0, 1):
        check.all(engine, v, "at the beginning")
    engine.quiet_work()
    check.count.clear()
    for v in (0, 1):
        check.all(engine, v, "after a quiet moment")
    print("no changes:", check.count, "wrong:", check.wrong)
    check.count.clear()

    # 1. change, ask, compare
    for n in range(ROUNDS):
        done = life.go()
        if life.r.random() < .1:                # the program stops and starts again
            engine.close()
            engine = open_engine(file)
            done.append("RESTART")
        check.all(engine, n % 2, f"round {n}, after {done}")
        if engine.last_problem:
            traceback.print_exception(engine.last_problem)
            engine.last_problem = None
        if life.r.random() < .4:
            engine.quiet_work()
    print(f"{ROUNDS} rounds of changes:", check.count, "wrong:", check.wrong, "problems:", check.problems, f"{time.time() - start:.0f}s", flush=True)

    # 2. change and ask at the same time. When nothing was committed meanwhile, the answer must be the same
    check.count.clear()
    stop, commits, lives = threading.Event(), [0, 0], [Life(SEED + 10), Life(SEED + 11)]

    def write(k):
        while not stop.is_set():
            commits[k] += 1                     # odd: something may be on its way
            try:
                lives[k].go(rare=k == 0)
            except psycopg.Error:               # two writers wanted the same rows
                lives[k].db.rollback()
            commits[k] += 1
            time.sleep(1 + lives[k].r.random() * 3)

    def ask(seed):
        r = random.Random(seed)
        questions = all_questions(0) + all_questions(1)
        while not stop.is_set():
            name, _, sql = r.choice(questions)
            for _ in range(20):
                before = list(commits)
                a = engine.ask(sql, who="analyst")
                right = engine.source.run(sql)
                if before == commits and not any(c % 2 for c in before):
                    check.one(engine, name, sql, right, a, "while others write")
                    break

    def quiet():
        while not stop.is_set():
            engine.quiet_work(only_one=True)
            time.sleep(1)
    threads = [threading.Thread(target=f, args=a) for f, a in [(write, (0,)), (write, (1,)), (ask, (1,)), (ask, (2,)), (ask, (3,)), (quiet, ())]]
    for t in threads:
        t.start()
    time.sleep(ROUNDS)
    stop.set()
    for t in threads:
        t.join()
    print("at the same time:", check.count, f"wrong: {check.wrong}, {sum(commits) // 2} rounds of writing", "problems:", check.problems, flush=True)
    if engine.last_problem:
        traceback.print_exception(engine.last_problem)
    check.count.clear()
    for v in (0, 1):
        check.all(engine, v, "at the end")
    print("at the end:", check.count, "wrong:", check.wrong, f"{time.time() - start:.0f}s")
    engine.stop_following()             # a list that nobody reads keeps the disk busy
    engine.close()
    for one in [life, *lives]:
        one.db.close()
    with psycopg.connect(ADMIN_DSN, autocommit=True) as db:
        db.execute(f'DROP DATABASE "{COMPANY}"')
    fresh(file)
    sys.exit(bool(check.wrong or check.problems))


if __name__ == "__main__":
    main()
