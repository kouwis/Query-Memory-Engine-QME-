"""Two small tables with difficult values in them, and the questions that the change tests ask about them."""
CITIES = ["Cairo", "Giza", "O'Brien new-tuple: x", "", None, "null", "a[text]:'z'", 'say "hi", ok', "two\nlines", "cairo", " Cairo "]
KINDS = ["TVs", "Books", None, "a]:b"]


def make(db):
    db.execute("DROP TABLE IF EXISTS s1, s2")
    for t in ("s1", "s2"):
        db.execute(f'''CREATE TABLE {t} (id bigint PRIMARY KEY, d date, city text, "Kind Of" text, shop int,
                       amount int, price numeric(10,2), note text, long text)''')
        db.execute(f"CREATE INDEX ON {t} (d)")
        db.execute(f"""INSERT INTO {t} SELECT i, CASE WHEN i % 50 > 0 THEN DATE '2026-01-01' + (i % 300)::int END,
                       (ARRAY['Cairo','Giza','Aswan',NULL])[1 + i % 4], (ARRAY['TVs','Books',NULL])[1 + i % 3], i % 7,
                       CASE WHEN i % 11 > 0 THEN i % 100 END, (i % 1000) / 7.0, 'x', repeat('long', 900)
                       FROM generate_series(1, 6000) i""")


QUESTIONS = [
    "SELECT city, SUM(amount), COUNT(*) FROM {t} GROUP BY city",
    "SELECT EXTRACT(MONTH FROM d), EXTRACT(YEAR FROM d), SUM(amount), COUNT(amount), SUM(price) FROM {t} GROUP BY 1, 2",
    'SELECT "Kind Of", SUM(price) FROM {t} WHERE d >= \'2026-03-01\' AND d < \'2026-07-01\' GROUP BY 1',
    "SELECT shop, COUNT(*) FROM {t} WHERE d BETWEEN '2026-02-10' AND '2026-08-20' GROUP BY shop",
    "SELECT SUM(amount), COUNT(*) FROM {t} WHERE city = 'Cairo' OR city IS NULL",
    "SELECT COUNT(*) FROM {t} WHERE d IS NULL",
    "SELECT city, shop, SUM(amount) FROM {t} WHERE NOT (city = 'Giza') GROUP BY 1, 2",
    "SELECT date_trunc('quarter', d)::date, COUNT(*) FROM {t} GROUP BY 1",
    "SELECT date_trunc('month', d), SUM(amount) AS x FROM {t} WHERE city IN ('Cairo', '', 'null') GROUP BY 1 ORDER BY x DESC LIMIT 3",
    "SELECT SUM(amount), COUNT(amount) FROM {t} WHERE d > '2030-01-01'",
]
