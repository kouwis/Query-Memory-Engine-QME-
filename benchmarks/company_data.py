"""A made-up company to measure with.

    python benchmarks/company_data.py [invoice lines] [database]        1_000_000 lines in qme_company when you say nothing

The table and column names are the ones SAP uses, so nothing says what it is: KUNAG is the customer, FKIMG the quantity,
WAVWR the cost. ZZ... are columns that the company added. Every key has several columns. The data is made up, and it is
not clean on purpose: customers and products are very uneven, some invoices arrive late, some are cancelled, credit
notes are positive numbers that must be subtracted, some values are missing, and city names are written in many ways.

    VBRP  invoice lines      VBRK  invoice heads        MSEG  stock movements           <- the big ones
    KNA1  customers          KNVV  customer per sales area    MARA  products    MAKT  product names, two languages
    MARC  product per plant  T001W plants   T023T product groups   TCURR exchange rates   ZSD_ZIEL sales targets
"""
import os
import sys
import tempfile
import threading
import time

import duckdb
import psycopg
from psycopg.conninfo import make_conninfo

ADMIN_DSN = os.environ.get("QME_ADMIN_DSN", "host=localhost user=postgres dbname=postgres")
COMPANY = sys.argv[2] if len(sys.argv) > 2 else "qme_company"
COMPANY_DSN = make_conninfo(ADMIN_DSN, dbname=COMPANY)

LINES = int(sys.argv[1].replace("_", "")) if len(sys.argv) > 1 else 1_000_000
HEADS = LINES * 31 // 100                    # 3.2 lines in an invoice
MOVES = LINES * 15 // 100
CUSTOMERS = max(2_000, min(200_000, LINES // 100))
PRODUCTS = max(1_000, min(50_000, LINES // 200))
DAYS = 1090                                 # 2024-01-01 to 2026-12-25
CHUNK = 1_000_000                           # invoices in one file

TABLES = {
    "vbrk": """mandt varchar(3) NOT NULL, vbeln varchar(10) NOT NULL, fkart varchar(4), vbtyp varchar(1), waerk varchar(5),
        vkorg varchar(4), vtweg varchar(2), kunag varchar(10), kunrg varchar(10), fkdat date NOT NULL, erdat date, ernam varchar(12),
        netwr numeric(15,2), mwsbk numeric(13,2), fksto varchar(1), zterm varchar(4), bukrs varchar(4), zzc15 varchar(6)""",
    "vbrp": """mandt varchar(3) NOT NULL, vbeln varchar(10) NOT NULL, posnr int NOT NULL, erdat date NOT NULL, matnr varchar(18),
        matkl varchar(9), werks varchar(4), pstyv varchar(4), vkbur varchar(4), vkgrp varchar(3), prctr varchar(10),
        fkimg numeric(13,3), vrkme varchar(3), netwr numeric(15,2), mwsbp numeric(13,2), wavwr numeric(13,2),
        kzwi1 numeric(13,2), aubel varchar(10), zzf07 int, zzc22 varchar(3)""",
    "mseg": """mandt varchar(3) NOT NULL, mblnr varchar(10) NOT NULL, mjahr int NOT NULL, zeile int NOT NULL, budat date NOT NULL,
        bwart varchar(3), matnr varchar(18), werks varchar(4), lgort varchar(4), shkzg varchar(1), menge numeric(13,3),
        dmbtr numeric(13,2), ebeln varchar(10)""",
    "kna1": """mandt varchar(3) NOT NULL, kunnr varchar(10) NOT NULL, name1 varchar(60), land1 varchar(3), ort01 varchar(35),
        regio varchar(3), brsch varchar(4), ktokd varchar(4), erdat date""",
    "knvv": """mandt varchar(3) NOT NULL, kunnr varchar(10) NOT NULL, vkorg varchar(4) NOT NULL, vtweg varchar(2) NOT NULL,
        spart varchar(2) NOT NULL, kdgrp varchar(2), bzirk varchar(6), vkbur varchar(4), zterm varchar(4)""",
    "mara": """mandt varchar(3) NOT NULL, matnr varchar(18) NOT NULL, mtart varchar(4), matkl varchar(9), spart varchar(2),
        meins varchar(3), ersda date, brgew numeric(13,3), prdha varchar(18), lvorm varchar(1)""",
    "makt": "mandt varchar(3) NOT NULL, matnr varchar(18) NOT NULL, spras varchar(1) NOT NULL, maktx varchar(60)",
    "marc": """mandt varchar(3) NOT NULL, matnr varchar(18) NOT NULL, werks varchar(4) NOT NULL, maabc varchar(1), ekgrp varchar(3),
        minbe numeric(13,3), plifz int""",
    "t001w": "mandt varchar(3) NOT NULL, werks varchar(4) NOT NULL, name1 varchar(40), ort01 varchar(35), land1 varchar(3)",
    "t023t": "mandt varchar(3) NOT NULL, spras varchar(1) NOT NULL, matkl varchar(9) NOT NULL, wgbez varchar(40)",
    "tcurr": """mandt varchar(3) NOT NULL, kurst varchar(4) NOT NULL, fcurr varchar(5) NOT NULL, tcurr varchar(5) NOT NULL,
        gdatu date NOT NULL, ukurs numeric(9,5)""",
    "zsd_ziel": """mandt varchar(3) NOT NULL, vkorg varchar(4) NOT NULL, vkbur varchar(4) NOT NULL, gjahr int NOT NULL,
        monat int NOT NULL, zzwert numeric(15,2)""",
}
KEYS = {"vbrk": "mandt, vbeln", "vbrp": "mandt, vbeln, posnr", "mseg": "mandt, mblnr, mjahr, zeile", "kna1": "mandt, kunnr",
        "knvv": "mandt, kunnr, vkorg, vtweg, spart", "mara": "mandt, matnr", "makt": "mandt, matnr, spras",
        "marc": "mandt, matnr, werks", "t001w": "mandt, werks", "t023t": "mandt, spras, matkl",
        "tcurr": "mandt, kurst, fcurr, tcurr, gdatu", "zsd_ziel": "mandt, vkorg, vkbur, gjahr, monat"}
INDEXES = ["vbrk (fkdat)", "vbrk (kunag)", "vbrp (erdat)", "vbrp (matnr)", "mseg (budat)", "mseg (matnr, werks)"]


def u(*what):
    """A number from 0 to 1 that looks random, but is the same every time."""
    return f"(hash({', '.join(map(str, what))}) % 1000003 / 1000003.0)"


def one_of(number, *words):
    words = [w if w is None else f"'{w}'" for w in words]
    return f"([{', '.join('NULL' if w is None else w for w in words)}])[1 + ({number})::int % {len(words)}]"


def customer(i, seed):      # a few customers buy most of it
    return f"(1 + floor({CUSTOMERS} * pow({u(i, seed)}, 3)))::bigint"


def product(i, j, seed):
    return f"(1 + floor({PRODUCTS} * pow({u(i, j, seed)}, 2.5)))::bigint"


# everything about an invoice comes from its number, so its lines can be made without asking for the head
HEAD = f"""
    SELECT i, lpad((90000000 + i)::varchar, 10, '0') AS vbeln, {customer('{}', 1).replace('{}', 'i')} AS cust,
           -- more and more invoices every year. One in a hundred arrives late, with an old date
           (DATE '2024-01-01' + (({DAYS} * pow(i / {HEADS}.0, 0.85))::int - CASE WHEN {u('i', 2)} < 0.01 THEN (60 * {u('i', 3)})::int ELSE 0 END)) AS d,
           CASE WHEN {u('i', 4)} < .880 THEN 'F2' WHEN {u('i', 4)} < .940 THEN 'RE' WHEN {u('i', 4)} < .960 THEN 'G2'
                WHEN {u('i', 4)} < .975 THEN 'S1' ELSE 'ZF5' END AS fkart,
           {u('i', 5)} AS r5, {u('i', 6)} AS r6, 1 + floor(pow({u('i', 7)}, 2) * 8)::int AS lines
    FROM range(%d, %d) t(i)"""
HEAD_MORE = """
    SELECT *, GREATEST(d, DATE '2024-01-01') AS day, ['1000','1000','2000','3000','5000'][1 + (hash(cust, 11) % 5)::int] AS vkorg,
           CASE fkart WHEN 'RE' THEN 'O' WHEN 'G2' THEN 'O' WHEN 'S1' THEN 'N' ELSE 'M' END AS vbtyp FROM head"""


def line(what):
    return f"""
    SELECT i, vbeln, j, day, cust, vkorg, vbtyp, r5, m, qty, price, round(qty * price, 2) AS gross,
           round(qty * price * (1 - disc), 2) AS net, round(qty * price * (0.55 + 0.3 * {u('m', 21)}), 2) AS cost, disc
    FROM (SELECT *, {product('i', 'j', 12)} AS m, (1 + floor(pow({u('i', 'j', 13)}, 4) * 60))::decimal(13,3) AS qty,
                 [0, 0, 0, 0.03, 0.05, 0.10, 0.15, 0.25][1 + (hash(i, j, 14) % 8)::int] AS disc FROM head2, range(1, lines + 1) t(j))
         JOIN (SELECT k AS mm, round(5 + 900 * pow({u('k', 15)}, 3), 2)::decimal(9,2) AS price FROM range(1, {PRODUCTS} + 1) p(k)) ON mm = m"""


SELECTS = {
    "vbrk": f"""WITH head AS ({HEAD}), head2 AS ({HEAD_MORE}), line AS ({line('')}),
        total AS (SELECT i AS ii, SUM(net) AS net FROM line GROUP BY 1)
        SELECT '100', vbeln, fkart, vbtyp, CASE vkorg WHEN '1000' THEN 'EGP' WHEN '2000' THEN 'SAR' WHEN '3000' THEN CASE WHEN r6 < .4 THEN 'USD' ELSE 'AED' END ELSE 'EUR' END,
               vkorg, {one_of('hash(i, 31) % 10', '10', '10', '10', '10', '10', '20', '20', '20', '30', '30')}, lpad(cust::varchar, 10, '0'),
               lpad((CASE WHEN r6 < .9 THEN cust ELSE 1 + cust // 7 END)::varchar, 10, '0'), day + (r6 * 3)::int * (r6 > .8)::int, day,
               'USER' || lpad((hash(i, 32) % 90)::varchar, 3, '0'), net, round(net * 0.14, 2), CASE WHEN r5 < .015 THEN 'X' END,
               {one_of('hash(cust, 33) % 5', 'Z000', 'Z015', 'Z030', 'Z030', 'Z060')}, vkorg, {one_of('hash(i, 34) % 9', 'C01', 'C02', 'C02', 'c02', 'C07', 'C15', '', None, None)}
        FROM head2 JOIN total ON ii = i ORDER BY i""",
    "vbrp": f"""WITH head AS ({HEAD}), head2 AS ({HEAD_MORE}), line AS ({line('')})
        SELECT '100', vbeln, j * 10, day, 'M' || lpad(m::varchar, 9, '0'), CASE WHEN hash(m, 41) % 200 > 0 THEN 'G' || lpad((hash(m, 40) % 60)::varchar, 3, '0') END,
               vkorg[1] || lpad((hash(i, 42) % 6)::varchar, 3, '0'), CASE WHEN vbtyp = 'O' THEN 'REN' ELSE 'TAN' END,
               vkorg[1] || lpad((hash(cust, 43) % 10)::varchar, 3, '0'), lpad((hash(cust, 44) % 120)::varchar, 3, '0'),
               CASE WHEN hash(i, j, 45) % 33 > 0 THEN 'PC' || lpad((hash(m, 46) % 80)::varchar, 6, '0') END,
               qty, 'ST', net, round(net * 0.14, 2), cost, gross, lpad((50000000 + i - (hash(i, 47) % 40)::bigint)::varchar, 10, '0'),
               CASE WHEN disc > 0 THEN (hash(i, j, 48) % 12)::int END, {one_of('hash(i, j, 49) % 6', 'A1', 'A1', 'B7', 'B9', 'X0', None)}
        FROM line ORDER BY i, j""",
    "mseg": f"""SELECT '100', lpad((4900000000 + i // 4)::varchar, 10, '0'), year(d), 1 + (i %% 4)::int, d, bw,
               'M' || lpad(m::varchar, 9, '0'), one || lpad((hash(i // 4, 52) %% 6)::varchar, 3, '0'), {one_of('hash(i, 53) %% 4', '0001', '0001', '0002', '0088')},
               CASE WHEN bw IN ('101', '653', '561') THEN 'S' ELSE 'H' END, q, round(q * (3 + 500 * pow({u('m', 21)}, 3)), 2), CASE WHEN bw = '101' THEN lpad((4500000000 + i // 9)::varchar, 10, '0') END
        FROM (SELECT i, (DATE '2024-01-01' + ({DAYS} * (i // 4 * 4) / {MOVES}.0)::int) AS d, {product('i', 1, 54)} AS m, {one_of('hash(i, 55) %% 4', '1', '2', '3', '5')} AS one,
                     {one_of('hash(i, 56) %% 10', '101', '101', '101', '601', '601', '601', '601', '653', '551', '561')} AS bw,
                     (1 + floor(pow({u('i', 57)}, 3) * 200))::decimal(13,3) AS q FROM range(%d, %d) t(i)) ORDER BY i""",
}
CITY = one_of("hash(i, 62) % 12", "Cairo", "CAIRO", "cairo ", "القاهرة", "Giza", "الجيزة", "Alexandria", "Alex.", "Riyadh", "الرياض", "Dubai", None)
SMALL = {
    "kna1": f"""SELECT '100', lpad(i::varchar, 10, '0'), CASE WHEN hash(i, 61) % 3 = 0 THEN 'شركة ' ELSE 'Company ' END || (hash(i, 60) % {CUSTOMERS})::varchar,
        {one_of('hash(i, 63) % 9', 'EG', 'EG', 'EG', 'SA', 'SA', 'AE', 'DE', 'KW', 'JO')}, {CITY}, lpad((hash(i, 64) % 27)::varchar, 2, '0'),
        {one_of('hash(i, 65) % 7', 'RETL', 'WHSL', 'PHAR', 'FOOD', 'CONS', 'GOVT', None)}, {one_of('hash(i, 66) % 4', 'KUNA', 'KUNA', 'ZEXP', 'CPD')},
        DATE '2018-01-01' + (hash(i, 67) % 2900)::int FROM range(1, {CUSTOMERS} + 1) t(i)""",
    "knvv": f"""SELECT DISTINCT ON (c, o, v, s) '100', c, o, v, s, {one_of('hash(i, 71) % 8', '01', '01', '02', '03', '04', '05', '09', None)}, 'B' || lpad((hash(i, 72) % 30)::varchar, 3, '0'),
        o[1] || lpad((hash(i, 43) % 10)::varchar, 3, '0'), {one_of('hash(i, 33) % 5', 'Z000', 'Z015', 'Z030', 'Z030', 'Z060')}
        FROM (SELECT i, lpad(i::varchar, 10, '0') AS c, ['1000','1000','2000','3000','5000'][1 + (hash(i, 11) % 5)::int] AS o, unnest(['10', '20', '30']) AS v, '00' AS s
              FROM range(1, {CUSTOMERS} + 1) t(i)) WHERE hash(i, v, 73) % 10 > 1""",
    "mara": f"""SELECT '100', 'M' || lpad(m::varchar, 9, '0'), {one_of('hash(m, 81) % 5', 'FERT', 'FERT', 'HAWA', 'HAWA', 'ROH')},
        CASE WHEN hash(m, 41) % 200 > 0 THEN 'G' || lpad((hash(m, 40) % 60)::varchar, 3, '0') END, lpad((hash(m, 82) % 6)::varchar, 2, '0'), {one_of('hash(m, 83) % 3', 'ST', 'KG', 'KAR')},
        DATE '2015-01-01' + (hash(m, 84) % 4000)::int, round(0.1 + 40 * {u('m', 85)}, 3), lpad((hash(m, 86) % 9)::varchar, 5, '0') || lpad((hash(m, 87) % 40)::varchar, 5, '0') || lpad((hash(m, 88) % 300)::varchar, 8, '0'),
        CASE WHEN hash(m, 89) % 50 = 0 THEN 'X' END FROM range(1, {PRODUCTS} + 1 - {PRODUCTS} // 100) t(m)""",   # 1% of the products have no master data
    "makt": f"""SELECT '100', 'M' || lpad(m::varchar, 9, '0'), s, CASE s WHEN 'E' THEN 'Product ' ELSE 'منتج ' END || m
        FROM range(1, {PRODUCTS} + 1) t(m), (VALUES ('E'), ('A')) l(s) WHERE s = 'E' OR hash(m, 91) % 5 > 0""",
    "marc": f"""SELECT '100', 'M' || lpad(m::varchar, 9, '0'), o || lpad(w::varchar, 3, '0'), {one_of('hash(m, w, o, 92) % 5', 'A', 'B', 'B', 'C', None)},
        'E' || lpad((hash(m, 93) % 25)::varchar, 2, '0'), (hash(m, w, 94) % 400)::decimal(13,3), (3 + hash(m, 95) % 60)::int
        FROM range(1, {PRODUCTS} + 1) t(m), range(0, 6) p(w), (VALUES ('1'), ('2'), ('3'), ('5')) l(o) WHERE hash(m, w, o, 96) % 10 < 4""",
    "t001w": """SELECT '100', o || lpad(w::varchar, 3, '0'), 'Plant ' || o || '-' || w, (['Cairo','Giza','Riyadh','Jeddah','Dubai','Berlin'])[1 + w], (['EG','SA','AE','DE'])[n]
        FROM range(0, 6) p(w), (VALUES ('1', 1), ('2', 2), ('3', 3), ('5', 4)) l(o, n)""",
    "t023t": """SELECT '100', s, 'G' || lpad(g::varchar, 3, '0'), CASE s WHEN 'E' THEN 'Group ' ELSE 'مجموعة ' END || g FROM range(0, 60) t(g), (VALUES ('E'), ('A')) l(s)""",
    "tcurr": """SELECT '100', 'M', c, 'EGP', d::date, round(r * (1 + (hash(c, d) % 100) / 1500.0), 5)
        FROM (VALUES ('EGP', 1.0), ('SAR', 13.1), ('AED', 13.4), ('USD', 49.2), ('EUR', 53.8)) l(c, r), generate_series(DATE '2024-01-01', DATE '2026-12-01', INTERVAL 1 MONTH) g(d)""",
    "zsd_ziel": f"""SELECT '100', o || '000', o || lpad(b::varchar, 3, '0'), y, m, round({LINES} * (0.5 + {u('o', 'b', 'y', 'm', 99)}), 2)
        FROM (VALUES ('1'), ('2'), ('3'), ('5')) l(o), range(0, 10) p(b), range(2024, 2027) q(y), range(1, 13) z(m) WHERE hash(b, y, m, 98) % 25 > 0""",
}


def load(name, sql):
    """DuckDB makes the rows, Postgres takes them from a file."""
    path = tempfile.mktemp(suffix=".csv")
    db = duckdb.connect()
    db.execute("SET threads = 1")
    try:
        db.execute(f"COPY ({sql}) TO '{path}' (FORMAT csv, HEADER false, FORCE_QUOTE *)" if name != "x" else sql)
        with psycopg.connect(COMPANY_DSN) as pg, open(path, "rb") as file:
            # everything is in quotes, so that an empty text stays different from a missing one
            with pg.cursor().copy(f"COPY {name} FROM STDIN (FORMAT csv, NULL '')") as copy:
                while block := file.read(1 << 20):
                    copy.write(block)
    finally:
        db.close()
        if os.path.exists(path):
            os.unlink(path)


def main():
    start = time.perf_counter()
    with psycopg.connect(ADMIN_DSN, autocommit=True) as db:
        # an engine that worked on the old data left a list of changes behind
        db.execute("SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots WHERE database = %s AND NOT active", [COMPANY])
        db.execute(f"DROP DATABASE IF EXISTS {COMPANY} WITH (FORCE)")
        db.execute(f"CREATE DATABASE {COMPANY} ENCODING 'UTF8' TEMPLATE template0")
        # what a careful administrator would set: more memory for a big question, and two helpers for it
        for setting in ("work_mem = '128MB'", "max_parallel_workers_per_gather = 2", "random_page_cost = 1.1", "maintenance_work_mem = '1GB'"):
            db.execute(f"ALTER DATABASE {COMPANY} SET {setting}")
    with psycopg.connect(COMPANY_DSN) as db:
        for name, columns in TABLES.items():
            db.execute(f"CREATE TABLE {name} ({columns})")

    work = [(name, sql) for name, sql in SMALL.items()]
    for low in range(1, HEADS + 1, CHUNK):
        high = min(low + CHUNK, HEADS + 1)
        work += [("vbrk", SELECTS["vbrk"].replace("%d, %d", f"{low}, {high}")), ("vbrp", SELECTS["vbrp"].replace("%d, %d", f"{low}, {high}"))]
    for low in range(0, MOVES, 4 * CHUNK):
        work.append(("mseg", SELECTS["mseg"].replace("%d, %d", f"{low}, {min(low + 4 * CHUNK, MOVES)}").replace("%%", "%")))
    work.reverse()
    problems = []

    def loader():
        while work and not problems:
            try:
                load(*work.pop())
            except Exception as problem:
                problems.append(problem)
    threads = [threading.Thread(target=loader) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if problems:
        raise problems[0]
    print(f"rows are in after {time.perf_counter() - start:.0f}s, now the keys and indexes")
    with psycopg.connect(COMPANY_DSN, autocommit=True) as db:
        for name, key in KEYS.items():
            db.execute(f"ALTER TABLE {name} ADD PRIMARY KEY ({key})")
        for index in INDEXES:
            db.execute(f"CREATE INDEX ON {index}")
        db.execute("VACUUM ANALYZE")
        for name in TABLES:
            rows, size = db.execute(f"SELECT COUNT(*), pg_size_pretty(pg_total_relation_size('{name}')) FROM {name}").fetchone()
            print(f"  {name:9} {rows:>12,} rows  {size:>8}   key ({KEYS[name]})")
    print(f"made in {time.perf_counter() - start:.0f}s")


if __name__ == "__main__":
    main()
