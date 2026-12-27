"""The smallest program with QME. Change the two lines at the top to your own database and table."""
import qme

DSN = "host=localhost dbname=shop user=postgres"
TABLES = {"sales": "sale_date"}                 # your big table, and its date column

db = qme.connect(DSN, tables=TABLES)            # the dashboard is now at http://localhost:7777

question = "SELECT date_trunc('month', sale_date) AS month, COUNT(*) AS sales FROM sales GROUP BY 1 ORDER BY 1"
for time in ("the first time", "the second time"):
    answer = db.ask(question)
    print(f"{time}: {answer.seconds:.2f} s, from {answer.came_from}")

input("Open http://localhost:7777 and look around. Press Enter to stop. ")
db.close()                                      # the dashboard closes too
