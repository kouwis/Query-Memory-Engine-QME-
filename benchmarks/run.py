"""Did it work? The 40 hard questions, without QME and with it. Run company_data.py first, it makes the data.

    python benchmarks/run.py [database]

    without       the table alone. Every question is asked twice, the better time counts
    first time    QME with an empty memory
    again         the same questions, after a quiet moment in which QME made its summaries
    other         the same subjects with other dates, countries and limits, nobody asked them before
    new day       after a day of work: new invoices, cancelled ones, corrected and deleted lines, a customer who moved
Every answer of QME is compared with the answer of the table.
"""
import json
import os
import sys
import time

import psycopg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]
from company_questions import all_questions
from helpers import dsn, fresh, same

from qme import Engine, PostgresSource, Settings

COMPANY_DSN = dsn(sys.argv[1] if len(sys.argv) > 1 else "qme_company")
COMPANY_TABLES = {"vbrp": "erdat", "vbrk": "fkdat", "mseg": "budat"}        # only the big ones


def bar(value, biggest, width=30):
    return "#" * max(1, round(width * value / biggest)) if biggest else ""


def table_alone(source, version, times, label):
    out = {}
    for name, what, sql in all_questions(version):
        best = None
        for _ in range(times):
            start = time.perf_counter()
            rows, columns = source.run(sql)
            took = time.perf_counter() - start
            best = took if best is None else min(best, took)
        out[name] = (best, rows, columns)
        print(f"\r  {label}: {name} {best:8.2f}s ", end="", flush=True)
    print(f"\r  {label}: {sum(t for t, _, _ in out.values()):.1f}s for {len(out)} questions")
    return out


def with_engine(engine, version, right, label):
    out = {}
    for name, what, sql in all_questions(version):
        engine.last_problem = None
        a = engine.ask(sql, who="analyst")
        good = same(a.rows, right[name][1]) and a.columns == right[name][2] and engine.last_problem is None
        out[name] = {"seconds": a.seconds, "from": a.came_from, "why": a.why, "right": good}
        print(f"\r  {label}: {name} {a.seconds:8.2f}s ", end="", flush=True)
        if not good:
            print("WRONG", a.why, repr(engine.last_problem or ""))
    print(f"\r  {label}: {sum(o['seconds'] for o in out.values()):.1f}s, from memory {sum(o['from'] == 'memory' for o in out.values())} of {len(out)}, "
          f"wrong {sum(not o['right'] for o in out.values())}")
    return out


def a_day_of_work():
    """As many invoices as on a normal day, and everything else that happens on such a day."""
    with psycopg.connect(COMPANY_DSN) as db:
        last, number, many = db.execute("SELECT MAX(erdat), MAX(vbeln)::bigint, COUNT(*) / 1090 FROM vbrk").fetchone()
        db.execute("CREATE TEMP TABLE day AS SELECT vbeln, lpad((%s + row_number() OVER ())::text, 10, '0') AS new FROM vbrk WHERE erdat > %s::date - 7 LIMIT %s",
                   [number, last, many])
        done = {"new invoices": db.execute("""
            INSERT INTO vbrk SELECT mandt, new, fkart, vbtyp, waerk, vkorg, vtweg, kunag, kunrg, %s, %s, ernam, netwr, mwsbk, NULL, zterm, bukrs, zzc15
            FROM vbrk JOIN day USING (vbeln)""", [last, last]).rowcount}
        done["new lines"] = db.execute("""
            INSERT INTO vbrp SELECT mandt, new, posnr, %s, matnr, matkl, werks, pstyv, vkbur, vkgrp, prctr, fkimg, vrkme, netwr, mwsbp, wavwr, kzwi1, aubel, zzf07, zzc22
            FROM vbrp JOIN day USING (vbeln)""", [last]).rowcount
        old = f"SELECT lpad((90000000 + (hashint4(i + %s)::bigint + 2147483648) %% {many * 1000})::text, 10, '0') FROM generate_series(1, %s) i"
        done["cancelled"] = db.execute(f"UPDATE vbrk SET fksto = 'X' WHERE vbeln IN ({old})", [0, max(many // 50, 3)]).rowcount
        done["corrected lines"] = db.execute(f"UPDATE vbrp SET netwr = netwr + 1.25, fkimg = fkimg + 1 WHERE posnr = 10 AND vbeln IN ({old})", [1_000_000, max(many // 50, 3)]).rowcount
        gone = [v for v, in db.execute(old, [2_000_000, max(many // 200, 2)]).fetchall()]
        done["deleted lines"] = db.execute("DELETE FROM vbrp WHERE vbeln = ANY(%s)", [gone]).rowcount
        db.execute("DELETE FROM vbrk WHERE vbeln = ANY(%s)", [gone])
        done["stock movements"] = db.execute("""
            INSERT INTO mseg SELECT mandt, (mblnr::bigint + 90000000)::text, mjahr, zeile, %s, bwart, matnr, werks, lgort, shkzg, menge, dmbtr, ebeln
            FROM mseg WHERE budat = %s::date - 1 ON CONFLICT DO NOTHING""", [last, last]).rowcount
        done["customers who moved"] = db.execute("UPDATE kna1 SET land1 = CASE land1 WHEN 'EG' THEN 'SA' ELSE 'EG' END WHERE kunnr IN (SELECT kunnr FROM kna1 ORDER BY kunnr LIMIT 3)").rowcount
    return done


def main():
    source = PostgresSource(COMPANY_DSN)
    lines = source.look("SELECT reltuples::bigint FROM pg_class WHERE relname = 'vbrp'")[0][0]
    size = source.look("SELECT SUM(pg_total_relation_size(c)) / 1e6 FROM unnest(ARRAY['vbrp', 'vbrk', 'mseg']::regclass[]) c")[0][0]
    times = 1 if lines > 50_000_000 else 2
    print(f"{lines:,} invoice lines, the three big tables take {size:,.0f} MB\n\n1. without QME")
    table = [table_alone(source, v, times, label) for v, label in enumerate(("the questions", "the other version"))]

    print("\n2. with QME")
    file = fresh("qme_benchmark.duckdb")
    # the memory may have at most 30% of the size of the tables
    engine = Engine(source, COMPANY_TABLES, Settings(file, memory_mb=max(200, float(size) * .3)), follow_changes=True)
    result = {"lines": lines, "tables_mb": float(size), "first": with_engine(engine, 0, table[0], "first time, empty memory")}
    start = time.perf_counter()
    engine.quiet_work()
    made = engine.memory.summaries()
    result["quiet"] = time.perf_counter() - start
    result["summaries"] = [{"table": s.table, "columns": s.dims, "sums": s.measures, "rows": engine.memory.size_rows(s)} for s in engine.memory.summaries()]
    print(f"  a quiet moment: {result['quiet']:.1f}s for {len(made)} summaries")
    result["again"] = with_engine(engine, 0, table[0], "the same questions again")
    result["other"] = with_engine(engine, 1, table[1], "the other version")
    engine.memory.db.execute("CHECKPOINT")
    result["memory_mb"] = os.path.getsize(file) / 1e6
    print(f"  the memory is {result['memory_mb']:,.0f} MB, the tables are {size:,.0f} MB")

    start = time.perf_counter()
    engine.quiet_work()                         # what the second round has asked for
    result["quiet again"] = time.perf_counter() - start
    print(f"  one more quiet moment: {result['quiet again']:.1f}s")

    result["day"] = a_day_of_work()
    print("\n3. a day of work:", ", ".join(f"{n:,} {what}" for what, n in result["day"].items()))
    now = table_alone(source, 0, 1, "without QME")
    start = time.perf_counter()
    engine.quiet_work()                         # this is also the moment when QME reads what changed
    result["catch up"] = time.perf_counter() - start
    print(f"  QME reads the changes: {result['catch up']:.1f}s")
    result["new day"] = with_engine(engine, 0, now, "with QME")
    engine.close()

    result["table"] = {n: t for n, (t, _, _) in table[0].items()}
    result["table other"] = {n: t for n, (t, _, _) in table[1].items()}
    result["table new day"] = {n: t for n, (t, _, _) in now.items()}
    show(result)
    with open(f"company_{round(lines / 1e6)}M.json", "w") as f:
        json.dump(result, f, indent=1)
    bad = sum(not o["right"] for part in ("first", "again", "other", "new day") for o in result[part].values())
    print("every answer was right" if not bad else f"NOT OK: {bad} wrong answers")


def show(r):
    print(f"\n{'':5}{'without':>9}{'first':>9}{'again':>9}{'':>9}{'other':>9}{'new day':>9}   (seconds)")
    for name, what, _ in all_questions(0):
        t, a = r["table"][name], r["again"][name]
        faster = f"{t / a['seconds']:.0f}x" if t / a["seconds"] >= 1.95 else "same" if a["seconds"] < 1.2 * t + 0.03 else "SLOWER"
        print(f"{name:5}{t:9.3f}{r['first'][name]['seconds']:9.3f}{a['seconds']:9.3f}{faster:>9}{r['other'][name]['seconds']:9.3f}{r['new day'][name]['seconds']:9.3f}   "
              f"{what[:60]}{'' if a['from'] == 'memory' else '   [table: ' + a['why'][:60] + ']'}")
    total = {"without": sum(r["table"].values()), "first time": sum(o["seconds"] for o in r["first"].values()), "again": sum(o["seconds"] for o in r["again"].values())}
    print()
    for way, seconds in total.items():
        print(f"  {way:12}{seconds:9.1f}s  {bar(seconds, max(total.values()))}")
    for way, alone in (("other", "table other"), ("new day", "table new day")):
        print(f"  {way:12}{sum(o['seconds'] for o in r[way].values()):9.1f}s   the table alone {sum(r[alone].values()):.1f}s")


if __name__ == "__main__":
    main()
