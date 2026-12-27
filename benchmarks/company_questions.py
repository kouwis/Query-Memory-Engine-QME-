"""Forty questions that people in a company really ask, on the tables of company_data.py.

Where they come from: A and B are SQL projects that people published for SAP tables, C is an article for SAP users,
D is a question from the SAP forum. They were written again for these tables. E are the usual questions of analysts.
    A  github.com/moreno287/sap-erp-analytics
    B  github.com/beingbrute/Sales-Margin-Plant-Cost-Analytics
    C  blogs.sap.com/2018/04/02/efficient-running-percentage-bucketing-calculations-using-hana-window-functions
    D  archive.sap.com/discussions/thread/3180328
This list was written before the engine learned to answer it, and nothing was taken out because it was too hard.

Each question has two versions: the second asks the same kind of thing about something else.
"""
SIGN = "CASE WHEN k.vbtyp IN ('N', 'O') THEN -1 ELSE 1 END"         # credit notes and cancellations are subtracted

QUESTIONS = [
("Q01", "A", "sales, invoices and active customers per month", """
    SELECT DATE_TRUNC('month', k.fkdat) AS month, ROUND(SUM(p.netwr), 0) AS net_revenue,
           COUNT(DISTINCT k.vbeln) AS invoices, COUNT(DISTINCT k.kunag) AS active_customers
    FROM vbrk k JOIN vbrp p ON p.mandt = k.mandt AND p.vbeln = k.vbeln
    WHERE k.fksto IS NULL AND k.fkdat >= '{y}-01-01' AND k.fkdat < '{z}-01-01'
    GROUP BY 1 ORDER BY 1""", {"y": 2026, "z": 2027}, {"y": 2025, "z": 2026}),
("Q02", "A", "customers in classes A, B and C", """
    WITH rev AS (SELECT kunag AS customer, SUM(netwr) AS revenue FROM vbrk WHERE vbtyp = 'M' AND vkorg = '{o}' GROUP BY 1),
    ranked AS (SELECT *, SUM(revenue) OVER (ORDER BY revenue DESC, customer) / SUM(revenue) OVER () AS cum_share FROM rev)
    SELECT CASE WHEN cum_share <= 0.80 THEN 'A' WHEN cum_share <= 0.95 THEN 'B' ELSE 'C' END AS abc_class, COUNT(*) AS customers,
           ROUND(100 * COUNT(*) / SUM(COUNT(*)) OVER (), 1) AS pct_customers, ROUND(SUM(revenue), 0) AS revenue,
           ROUND(100 * SUM(revenue) / SUM(SUM(revenue)) OVER (), 1) AS pct_revenue
    FROM ranked GROUP BY 1 ORDER BY 1""", {"o": 1000}, {"o": 2000}),
("Q03", "C", "how many customers bring 80% of the sales of each region", """
    WITH sales AS (SELECT c.regio, k.kunag, SUM(k.netwr) AS total FROM vbrk k JOIN kna1 c ON c.mandt = k.mandt AND c.kunnr = k.kunag
                   WHERE k.vbtyp = 'M' AND EXTRACT(YEAR FROM k.fkdat) = {y} GROUP BY c.regio, k.kunag),
    running AS (SELECT regio, kunag, total, SUM(total) OVER (PARTITION BY regio ORDER BY total DESC, kunag) AS so_far,
                       SUM(total) OVER (PARTITION BY regio) AS region_total FROM sales)
    SELECT regio, COUNT(*) FILTER (WHERE so_far <= 0.8 * region_total) AS customers_for_80, COUNT(*) AS customers, MAX(region_total) AS region_total
    FROM running GROUP BY regio ORDER BY regio""", {"y": 2026}, {"y": 2025}),
("Q04", "B", "margin by product group and month", """
    SELECT to_char(k.fkdat, 'YYYY-MM') AS month, t.wgbez, SUM(p.netwr * {s}) AS net_sales, SUM((p.netwr - p.wavwr) * {s}) AS gross_margin,
           round(100 * SUM((p.netwr - p.wavwr) * {s}) / NULLIF(SUM(p.netwr * {s}), 0), 1) AS gross_margin_pct
    FROM vbrp p JOIN vbrk k ON k.mandt = p.mandt AND k.vbeln = p.vbeln
         JOIN t023t t ON t.mandt = p.mandt AND t.matkl = p.matkl AND t.spras = '{l}'
    WHERE k.fksto IS NULL AND k.fkdat BETWEEN '2026-01-01' AND '2026-12-31'
    GROUP BY 1, 2""", {"l": "E", "s": SIGN}, {"l": "A", "s": SIGN}),
("Q05", "B", "units invoiced and returned, by country", """
    SELECT c.land1, to_char(p.erdat, 'YYYY-MM') AS month, SUM(p.fkimg) FILTER (WHERE k.fkart = 'F2') AS units_invoiced,
           SUM(p.fkimg) FILTER (WHERE k.fkart IN ('RE', 'G2')) AS units_returned, SUM(p.kzwi1) AS gross_sales, SUM(p.kzwi1 - p.netwr) AS discount
    FROM vbrp p JOIN vbrk k USING (mandt, vbeln) JOIN kna1 c ON c.mandt = k.mandt AND c.kunnr = k.kunag
    WHERE p.erdat >= DATE '{y}-01-01' AND p.erdat < DATE '{y}-07-01' GROUP BY 1, 2""", {"y": 2026}, {"y": 2025}),
("Q06", "B", "share of each product type in its group", """
    SELECT m.matkl, m.mtart, SUM(p.fkimg) AS units, round(SUM(p.fkimg) / SUM(SUM(p.fkimg)) OVER (PARTITION BY m.matkl), 3) AS unit_share
    FROM vbrp p JOIN mara m ON m.mandt = p.mandt AND m.matnr = p.matnr
    WHERE p.werks LIKE '{w}%%' AND p.erdat >= '2026-07-01' AND p.erdat < '2026-10-01' GROUP BY m.matkl, m.mtart""", {"w": 1}, {"w": 2}),
("Q07", "E", "this year against last year, by sales organisation", """
    WITH m AS (SELECT vkorg, date_trunc('month', fkdat)::date AS month, SUM(CASE WHEN vbtyp IN ('N', 'O') THEN -netwr ELSE netwr END) AS sales
               FROM vbrk WHERE fkdat >= '2024-01-01' AND fkdat < '2027-01-01' AND vtweg = '{v}' GROUP BY 1, 2)
    SELECT a.vkorg, a.month, a.sales, b.sales AS year_before, round(100 * (a.sales - b.sales) / NULLIF(b.sales, 0), 1) AS growth_pct
    FROM m a LEFT JOIN m b ON b.vkorg = a.vkorg AND b.month = (a.month - INTERVAL '1 year')::date
    WHERE a.month >= '2025-01-01'""", {"v": 10}, {"v": 20}),
("Q08", "E", "three month moving average per plant", """
    SELECT werks, month, sales, round(AVG(sales) OVER (PARTITION BY werks ORDER BY month ROWS BETWEEN 2 PRECEDING AND CURRENT ROW), 2) AS moving_avg
    FROM (SELECT p.werks, date_trunc('month', p.erdat)::date AS month, SUM(p.netwr) AS sales FROM vbrp p
          WHERE p.pstyv = '{t}' GROUP BY 1, 2) x""", {"t": "TAN"}, {"t": "REN"}),
("Q09", "E", "ten best products of every plant in the last quarter", """
    SELECT * FROM (
        SELECT w.name1 AS plant, p.matnr, x.maktx, SUM(p.netwr) AS sales, SUM(p.fkimg) AS units,
               RANK() OVER (PARTITION BY p.werks ORDER BY SUM(p.netwr) DESC) AS place
        FROM vbrp p JOIN t001w w ON w.mandt = p.mandt AND w.werks = p.werks
             LEFT JOIN makt x ON x.mandt = p.mandt AND x.matnr = p.matnr AND x.spras = 'E'
        WHERE p.erdat >= '{a}' AND p.erdat < '{b}' GROUP BY w.name1, p.werks, p.matnr, x.maktx) t
    WHERE place <= 10""", {"a": "2026-10-01", "b": "2027-01-01"}, {"a": "2026-07-01", "b": "2026-10-01"}),
("Q10", "E", "sales against target, by sales office", """
    SELECT z.vkorg, z.vkbur, z.monat, z.zzwert AS target, COALESCE(s.sales, 0) AS sales, round(100 * COALESCE(s.sales, 0) / z.zzwert, 1) AS reached
    FROM zsd_ziel z LEFT JOIN (
        SELECT k.vkorg, p.vkbur, EXTRACT(MONTH FROM k.fkdat)::int AS monat, SUM(p.netwr) AS sales
        FROM vbrk k JOIN vbrp p ON p.mandt = k.mandt AND p.vbeln = k.vbeln
        WHERE k.fksto IS NULL AND k.vbtyp = 'M' AND EXTRACT(YEAR FROM k.fkdat) = {y} GROUP BY 1, 2, 3) s
    ON s.vkorg = z.vkorg AND s.vkbur = z.vkbur AND s.monat = z.monat WHERE z.gjahr = {y}""", {"y": 2026}, {"y": 2025}),
("Q11", "E", "sales in Egyptian pounds at the rate of the month", """
    SELECT k.vkorg, k.waerk, date_trunc('quarter', k.fkdat)::date AS quarter, SUM(k.netwr) AS in_currency, SUM(k.netwr * r.ukurs) AS in_egp
    FROM vbrk k JOIN tcurr r ON r.mandt = k.mandt AND r.kurst = 'M' AND r.fcurr = k.waerk AND r.tcurr = 'EGP' AND r.gdatu = date_trunc('month', k.fkdat)
    WHERE k.vbtyp = 'M' AND k.fkdat >= '{y}-01-01' AND k.fkdat < '2027-01-01' GROUP BY 1, 2, 3""", {"y": 2025}, {"y": 2024}),
("Q12", "E", "good customers who stopped buying", """
    SELECT c.kunnr, c.name1, x.last_invoice, x.sales FROM (
        SELECT kunag, MAX(fkdat) AS last_invoice, SUM(netwr) AS sales FROM vbrk WHERE vbtyp = 'M' GROUP BY kunag) x
    JOIN kna1 c ON c.mandt = '100' AND c.kunnr = x.kunag
    WHERE x.last_invoice < DATE '2026-12-25' - {d} ORDER BY x.sales DESC, c.kunnr LIMIT 50""", {"d": 90}, {"d": 180}),
("Q13", "E", "customers by recency, frequency and money", """
    WITH base AS (SELECT k.kunag, DATE '2026-12-31' - MAX(k.fkdat) AS recency, COUNT(DISTINCT k.vbeln) AS frequency, SUM(k.netwr) AS money
                  FROM vbrk k WHERE k.vbtyp = 'M' AND k.fksto IS NULL AND k.fkdat >= '{a}' AND k.fkdat < '2027-01-01' GROUP BY k.kunag),
    scored AS (SELECT kunag, NTILE(5) OVER (ORDER BY recency DESC, kunag) AS r, NTILE(5) OVER (ORDER BY frequency, kunag) AS f,
                      NTILE(5) OVER (ORDER BY money, kunag) AS m, money FROM base)
    SELECT r, f, m, COUNT(*) AS customers, round(AVG(money), 2) AS avg_money FROM scored GROUP BY r, f, m""", {"a": "2026-01-01"}, {"a": "2025-01-01"}),
("Q14", "E", "new customers per month and country", """
    SELECT date_trunc('month', f.first_day)::date AS month, c.land1, COUNT(*) AS new_customers
    FROM (SELECT mandt, kunag, MIN(fkdat) AS first_day FROM vbrk WHERE vkorg IN ({o}) GROUP BY mandt, kunag) f
    JOIN kna1 c ON c.mandt = f.mandt AND c.kunnr = f.kunag GROUP BY 1, 2""", {"o": "'1000', '2000'"}, {"o": "'3000', '5000'"}),
("Q15", "E", "how many customers come back, by the month they started", """
    WITH firsts AS (SELECT kunag, date_trunc('month', MIN(fkdat)) AS cohort FROM vbrk WHERE vbtyp = 'M' GROUP BY kunag),
    active AS (SELECT DISTINCT kunag, date_trunc('month', fkdat) AS month FROM vbrk WHERE vbtyp = 'M' AND vkorg = '{o}')
    SELECT f.cohort::date, (EXTRACT(YEAR FROM age(a.month, f.cohort)) * 12 + EXTRACT(MONTH FROM age(a.month, f.cohort)))::int AS months_later,
           COUNT(DISTINCT a.kunag) AS customers
    FROM firsts f JOIN active a USING (kunag) GROUP BY 1, 2""", {"o": 1000}, {"o": 2000}),
("Q16", "E", "product groups in columns by country", """
    SELECT p.matkl, SUM(CASE WHEN c.land1 = 'EG' THEN p.netwr ELSE 0 END) AS egypt, SUM(CASE WHEN c.land1 = 'SA' THEN p.netwr ELSE 0 END) AS saudi,
           SUM(CASE WHEN c.land1 NOT IN ('EG', 'SA') THEN p.netwr ELSE 0 END) AS others, COUNT(*) AS lines
    FROM vbrp p JOIN vbrk k ON k.mandt = p.mandt AND k.vbeln = p.vbeln JOIN kna1 c ON c.mandt = k.mandt AND c.kunnr = k.kunag
    WHERE k.fkdat >= '{y}-01-01' AND k.fkdat < '{y}-04-01' AND c.brsch IS NOT NULL GROUP BY p.matkl""", {"y": 2026}, {"y": 2025}),
("Q17", "E", "average invoice by channel and month", """
    SELECT k.vtweg, date_trunc('month', k.fkdat) AS month, COUNT(*) AS invoices, AVG(k.netwr) AS avg_invoice, MIN(k.netwr) AS smallest, MAX(k.netwr) AS biggest
    FROM vbrk k WHERE k.vbtyp = 'M' AND k.fksto IS NULL AND k.vkorg = '{o}' GROUP BY k.vtweg, date_trunc('month', k.fkdat)""", {"o": 1000}, {"o": 3000}),
("Q18", "E", "how many lines does an invoice have", """
    SELECT lines, COUNT(*) AS invoices, round(AVG(value), 2) AS avg_value
    FROM (SELECT vbeln, COUNT(*) AS lines, SUM(netwr) AS value FROM vbrp WHERE erdat >= '{a}' AND erdat < '{b}' GROUP BY vbeln) x
    GROUP BY lines ORDER BY lines""", {"a": "2026-11-01", "b": "2026-12-01"}, {"a": "2026-10-01", "b": "2026-11-01"}),
("Q19", "B", "products with many returns", """
    SELECT p.matnr, x.maktx, SUM(p.fkimg) FILTER (WHERE k.vbtyp = 'M') AS units_invoiced, SUM(p.fkimg) FILTER (WHERE k.vbtyp = 'O') AS units_returned,
           round(SUM(p.fkimg) FILTER (WHERE k.vbtyp = 'O') / NULLIF(SUM(p.fkimg) FILTER (WHERE k.vbtyp = 'M'), 0), 4) AS return_rate
    FROM vbrp p JOIN vbrk k ON k.mandt = p.mandt AND k.vbeln = p.vbeln JOIN makt x ON x.mandt = p.mandt AND x.matnr = p.matnr AND x.spras = 'E'
    WHERE k.fkdat >= '{y}-01-01' AND k.fkdat < '{z}-01-01' GROUP BY p.matnr, x.maktx
    HAVING SUM(p.fkimg) FILTER (WHERE k.vbtyp = 'M') >= 100 ORDER BY return_rate DESC NULLS LAST, p.matnr LIMIT 25""", {"y": 2026, "z": 2027}, {"y": 2025, "z": 2026}),
("Q20", "B", "sales groups that give too much discount", """
    SELECT p.vkgrp, SUM(p.kzwi1 - p.netwr) AS discount, round(100 * SUM(p.kzwi1 - p.netwr) / NULLIF(SUM(p.kzwi1), 0), 2) AS pct,
           COUNT(*) FILTER (WHERE p.zzf07 IS NOT NULL) AS lines_with_discount
    FROM vbrp p WHERE p.erdat BETWEEN '{a}' AND '{b}' GROUP BY p.vkgrp HAVING SUM(p.kzwi1 - p.netwr) > 0.07 * SUM(p.kzwi1)""",
    {"a": "2026-04-01", "b": "2026-06-30"}, {"a": "2026-01-01", "b": "2026-03-31"}),
("Q21", "B", "price of a product against the month before", """
    WITH m AS (SELECT matnr, date_trunc('month', erdat)::date AS month, SUM(netwr) / NULLIF(SUM(fkimg), 0) AS price, SUM(fkimg) AS units
               FROM vbrp WHERE matkl = '{g}' AND erdat >= '2026-01-01' AND erdat < '2027-01-01' GROUP BY 1, 2)
    SELECT matnr, month, round(price, 2) AS price, round(price - LAG(price) OVER (PARTITION BY matnr ORDER BY month), 2) AS change, units
    FROM m ORDER BY abs(price) DESC, matnr, month LIMIT 100""", {"g": "G007"}, {"g": "G021"}),
("Q22", "B", "why did the margin change: volume, price and cost", """
    WITH base AS (SELECT date_trunc('month', p.erdat)::date AS month, p.matkl, p.matnr, SUM(p.fkimg) AS u, SUM(p.netwr) AS n, SUM(p.wavwr) AS c
                  FROM vbrp p WHERE p.pstyv = 'TAN' AND p.erdat >= '{a}' AND p.erdat < '{c}' GROUP BY 1, 2, 3),
    pairs AS (SELECT COALESCE(x.matkl, y.matkl) AS matkl, COALESCE(x.u, 0) AS u1, COALESCE(y.u, 0) AS u0, x.n / NULLIF(x.u, 0) AS p1, y.n / NULLIF(y.u, 0) AS p0,
                     x.c / NULLIF(x.u, 0) AS c1, y.c / NULLIF(y.u, 0) AS c0
              FROM (SELECT * FROM base WHERE month = '{b}') x FULL JOIN (SELECT * FROM base WHERE month = '{a}') y ON y.matnr = x.matnr)
    SELECT matkl, round(SUM((u1 - u0) * (p0 - c0)), 0) AS volume, round(SUM(u1 * (p1 - p0)), 0) AS price, round(SUM(-u1 * (c1 - c0)), 0) AS cost
    FROM pairs GROUP BY matkl""", {"a": "2026-10-01", "b": "2026-11-01", "c": "2026-12-01"}, {"a": "2026-08-01", "b": "2026-09-01", "c": "2026-10-01"}),
("Q23", "E", "stock below the reorder point", """
    SELECT s.werks, s.matnr, s.stock, c.minbe, c.maabc FROM (
        SELECT mandt, werks, matnr, SUM(CASE WHEN shkzg = 'S' THEN menge ELSE -menge END) AS stock FROM mseg WHERE lgort <> '0088' GROUP BY mandt, werks, matnr) s
    JOIN marc c ON c.mandt = s.mandt AND c.matnr = s.matnr AND c.werks = s.werks
    WHERE s.stock < c.minbe AND c.maabc = '{x}'""", {"x": "A"}, {"x": "B"}),
("Q24", "B", "how many days does the stock last", """
    WITH sold AS (SELECT werks, matkl, SUM(fkimg) / 92 AS per_day FROM vbrp WHERE pstyv = 'TAN' AND erdat >= '{a}' AND erdat < '{b}' GROUP BY 1, 2),
    stock AS (SELECT g.werks, m.matkl, SUM(CASE g.shkzg WHEN 'S' THEN g.menge ELSE -g.menge END) AS qty
              FROM mseg g JOIN mara m ON m.mandt = g.mandt AND m.matnr = g.matnr WHERE g.budat < '{b}' GROUP BY 1, 2)
    SELECT werks, matkl, qty, round(per_day, 2) AS per_day, round(qty / NULLIF(per_day, 0), 1) AS days FROM stock JOIN sold USING (werks, matkl)""",
    {"a": "2026-07-01", "b": "2026-10-01"}, {"a": "2026-10-01", "b": "2027-01-01"}),
("Q25", "E", "products that nobody bought lately", """
    SELECT m.matnr, m.matkl, m.ersda FROM mara m
    WHERE m.lvorm IS NULL AND m.mtart = '{t}' AND NOT EXISTS (
        SELECT 1 FROM vbrp p WHERE p.mandt = m.mandt AND p.matnr = m.matnr AND p.erdat >= DATE '2026-12-25' - 60)""", {"t": "FERT"}, {"t": "HAWA"}),
("Q26", "E", "fast, slow and dead stock", """
    WITH moved AS (SELECT matnr, SUM(menge) AS qty, COUNT(*) AS times FROM mseg WHERE bwart = '601' AND budat >= '{a}' AND budat < '2027-01-01' GROUP BY matnr),
    share AS (SELECT m.matnr, COALESCE(v.qty, 0) AS qty, SUM(COALESCE(v.qty, 0)) OVER (ORDER BY COALESCE(v.qty, 0) DESC, m.matnr) / SUM(v.qty) OVER () AS cum
              FROM mara m LEFT JOIN moved v ON v.matnr = m.matnr)
    SELECT CASE WHEN qty = 0 THEN 'dead' WHEN cum <= 0.7 THEN 'fast' WHEN cum <= 0.9 THEN 'slow' ELSE 'very slow' END AS class, COUNT(*) AS products, SUM(qty) AS qty
    FROM share GROUP BY 1""", {"a": "2026-07-01"}, {"a": "2026-01-01"}),
("Q27", "E", "payment terms and who really pays", """
    SELECT k.zterm, c.ktokd, COUNT(*) AS invoices, COUNT(DISTINCT k.kunrg) AS payers, SUM(k.netwr + k.mwsbk) AS gross, AVG(k.netwr) AS average
    FROM vbrk k JOIN kna1 c ON c.mandt = k.mandt AND c.kunnr = k.kunrg WHERE k.fkdat >= '{y}-01-01' AND k.fkdat < '{z}-01-01' GROUP BY k.zterm, c.ktokd""",
    {"y": 2026, "z": 2027}, {"y": 2025, "z": 2026}),
("Q28", "E", "who cancels invoices", """
    SELECT ernam, COUNT(*) AS invoices, COUNT(*) FILTER (WHERE fksto = 'X') AS cancelled, SUM(CASE WHEN fksto = 'X' THEN netwr END) AS cancelled_value,
           round(100.0 * COUNT(*) FILTER (WHERE fksto = 'X') / COUNT(*), 2) AS pct
    FROM vbrk WHERE fkdat >= '{y}-01-01' AND fkdat < '{z}-01-01' GROUP BY ernam HAVING COUNT(*) >= 10 ORDER BY pct DESC, ernam LIMIT 15""",
    {"y": 2026, "z": 2027}, {"y": 2025, "z": 2026}),
("Q29", "B", "invoices of the last four days of a month", """
    SELECT to_char(k.fkdat, 'YYYY-MM') AS month, k.fkdat, COUNT(DISTINCT k.vbeln) AS invoices, round(SUM(p.netwr), 2) AS net_value
    FROM vbrk k JOIN vbrp p ON p.vbeln = k.vbeln AND p.mandt = k.mandt
    WHERE k.fkart = 'F2' AND k.fkdat >= '{y}-01-01' AND k.fkdat < '{z}-01-01'
      AND k.fkdat >= (date_trunc('month', k.fkdat) + INTERVAL '1 month - 4 days')::date GROUP BY 1, 2""", {"y": 2026, "z": 2027}, {"y": 2025, "z": 2026}),
("Q30", "B", "do the heads agree with the lines", """
    WITH heads AS (SELECT vkorg, to_char(fkdat, 'YYYY-MM') AS month, SUM(netwr) AS total FROM vbrk GROUP BY 1, 2),
    lines AS (SELECT k.vkorg, to_char(k.fkdat, 'YYYY-MM') AS month, SUM(p.netwr) AS total FROM vbrk k JOIN vbrp p ON p.mandt = k.mandt AND p.vbeln = k.vbeln GROUP BY 1, 2)
    SELECT COALESCE(h.vkorg, l.vkorg) AS vkorg, COALESCE(h.month, l.month) AS month, h.total AS heads, l.total AS lines,
           CASE WHEN abs(COALESCE(h.total, 0) - COALESCE(l.total, 0)) < {d} THEN 'Matched' ELSE 'Difference' END AS status
    FROM heads h FULL JOIN lines l ON l.vkorg = h.vkorg AND l.month = h.month""", {"d": 1}, {"d": 0.01}),
("Q31", "E", "daily sales of the last 90 days with a weekly average", """
    WITH d AS (SELECT fkdat, SUM(netwr) AS sales, COUNT(*) AS invoices FROM vbrk WHERE vkorg = '{o}' AND fkdat > DATE '2026-12-25' - 90 AND fkdat <= DATE '2026-12-25' GROUP BY fkdat)
    SELECT fkdat, sales, invoices, round(AVG(sales) OVER (ORDER BY fkdat ROWS BETWEEN 6 PRECEDING AND CURRENT ROW), 2) AS week_avg FROM d""", {"o": 1000}, {"o": 5000}),
("Q32", "D", "what did one customer buy last month", """
    SELECT p.matnr, x.maktx, SUM(p.fkimg) AS qty, SUM(p.netwr) AS value, AVG(p.netwr / NULLIF(p.fkimg, 0)) AS price, MAX(k.erdat) AS last_day
    FROM vbrk k JOIN vbrp p ON p.mandt = k.mandt AND p.vbeln = k.vbeln LEFT JOIN makt x ON x.mandt = p.mandt AND x.matnr = p.matnr AND x.spras = 'E'
    WHERE k.kunag = lpad('{c}', 10, '0') AND k.erdat >= '2026-11-01' AND k.erdat < '2026-12-01' GROUP BY p.matnr, x.maktx""", {"c": 7}, {"c": 40}),
("Q33", "E", "one invoice", """
    SELECT p.posnr, p.matnr, x.maktx, p.fkimg, p.netwr FROM vbrp p LEFT JOIN makt x ON x.mandt = p.mandt AND x.matnr = p.matnr AND x.spras = 'E'
    WHERE p.mandt = '100' AND p.vbeln = '{v}' ORDER BY p.posnr""", {"v": "0090123456"}, {"v": "0090200001"}),
("Q34", "E", "the twenty biggest invoices", """
    SELECT k.vbeln, k.fkdat, c.name1, k.netwr, k.waerk FROM vbrk k JOIN kna1 c ON c.mandt = k.mandt AND c.kunnr = k.kunag
    WHERE k.fkdat >= '{y}-01-01' AND k.fkdat < '{z}-01-01' ORDER BY k.netwr DESC, k.vbeln LIMIT 20""", {"y": 2026, "z": 2027}, {"y": 2025, "z": 2026}),
("Q35", "E", "the invoice in the middle, by channel", """
    SELECT vtweg, percentile_cont(0.5) WITHIN GROUP (ORDER BY netwr) AS median, percentile_cont(0.9) WITHIN GROUP (ORDER BY netwr) AS p90
    FROM vbrk WHERE fkdat >= '{a}' AND fkdat < '{b}' GROUP BY vtweg""", {"a": "2026-10-01", "b": "2027-01-01"}, {"a": "2026-07-01", "b": "2026-10-01"}),
("Q36", "E", "customers who buy from many product groups", """
    SELECT k.kunag, c.name1, COUNT(DISTINCT p.matkl) AS groups, SUM(p.netwr) AS sales
    FROM vbrk k JOIN vbrp p ON p.mandt = k.mandt AND p.vbeln = k.vbeln JOIN kna1 c ON c.mandt = k.mandt AND c.kunnr = k.kunag
    WHERE k.fkdat >= '{a}' AND k.fkdat < '{b}' GROUP BY k.kunag, c.name1 HAVING COUNT(DISTINCT p.matkl) >= 20 ORDER BY groups DESC, k.kunag LIMIT 100""",
    {"a": "2026-10-01", "b": "2027-01-01"}, {"a": "2026-07-01", "b": "2026-10-01"}),
("Q37", "E", "sales through the product hierarchy, with subtotals", """
    SELECT LEFT(m.prdha, 5) AS level1, SUBSTRING(m.prdha, 6, 5) AS level2, SUM(p.netwr) AS sales, COUNT(DISTINCT p.matnr) AS products
    FROM vbrp p JOIN mara m ON m.mandt = p.mandt AND m.matnr = p.matnr
    WHERE p.erdat >= '{a}' AND p.erdat < '{b}' GROUP BY ROLLUP (LEFT(m.prdha, 5), SUBSTRING(m.prdha, 6, 5))""", {"a": "2026-01-01", "b": "2027-01-01"}, {"a": "2025-01-01", "b": "2026-01-01"}),
("Q38", "E", "lines with missing master data", """
    SELECT date_trunc('month', p.erdat)::date AS month, COUNT(*) AS lines, COUNT(*) FILTER (WHERE m.matnr IS NULL) AS no_product,
           COUNT(*) - COUNT(p.prctr) AS no_profit_center, SUM(p.netwr) FILTER (WHERE m.matnr IS NULL OR p.prctr IS NULL) AS value_at_risk
    FROM vbrp p LEFT JOIN mara m ON m.mandt = p.mandt AND m.matnr = p.matnr WHERE p.erdat >= '{y}-01-01' AND p.erdat < '{z}-01-01' GROUP BY 1""",
    {"y": 2026, "z": 2027}, {"y": 2025, "z": 2026}),
("Q39", "E", "customer groups per sales area", """
    SELECT v.kdgrp, v.bzirk, k.vtweg, SUM(k.netwr) AS sales, COUNT(DISTINCT k.kunag) AS customers, round(SUM(k.netwr) / COUNT(DISTINCT k.kunag), 2) AS per_customer
    FROM vbrk k JOIN knvv v ON v.mandt = k.mandt AND v.kunnr = k.kunag AND v.vkorg = k.vkorg AND v.vtweg = k.vtweg AND v.spart = '00'
    WHERE k.vbtyp = 'M' AND k.fkdat >= '{y}-01-01' AND k.fkdat < '{z}-01-01' GROUP BY 1, 2, 3""", {"y": 2026, "z": 2027}, {"y": 2025, "z": 2026}),
("Q40", "E", "the manager's screen: today, this month, this year, last year", """
    SELECT (SELECT SUM(netwr) FROM vbrk WHERE fkdat = DATE '2026-12-{d}' AND vbtyp = 'M') AS today,
           (SELECT SUM(netwr) FROM vbrk WHERE fkdat BETWEEN DATE '2026-12-01' AND DATE '2026-12-{d}' AND vbtyp = 'M') AS this_month,
           (SELECT SUM(netwr) FROM vbrk WHERE fkdat BETWEEN DATE '2026-01-01' AND DATE '2026-12-{d}' AND vbtyp = 'M') AS this_year,
           (SELECT SUM(netwr) FROM vbrk WHERE fkdat BETWEEN DATE '2025-01-01' AND DATE '2025-12-{d}' AND vbtyp = 'M') AS last_year,
           (SELECT COUNT(DISTINCT kunag) FROM vbrk WHERE fkdat BETWEEN DATE '2026-12-01' AND DATE '2026-12-{d}') AS customers_this_month""", {"d": 24}, {"d": 23}),
]


def all_questions(version=0):
    """[(name, what it asks, sql)]. version 0 or 1."""
    return [(name, what, sql.replace("%%", "%").format(**values[version]).strip()) for name, _, what, sql, *values in QUESTIONS]
