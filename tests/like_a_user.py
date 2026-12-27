"""What a person does with QME on a new computer, from connect() to close(), with the 40 questions of benchmarks/.

Run benchmarks/company_data.py first. Then:

    python tests/like_a_user.py [database] [memory in MB, or "default"]

It prints how long PostgreSQL alone needs, how long QME needs, and whether an answer is wrong. It also opens the
dashboard in Chrome, closes the session, and starts again with the same memory file.
"""
import json
import platform
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent.parent / "benchmarks")]
import run
from company_questions import all_questions

import qme

MEMORY = {} if len(sys.argv) < 3 or sys.argv[2] == "default" else {"memory_mb": int(sys.argv[2])}
OUT = Path("windows_results")
FILE = "qme_memory.duckdb"
AGAIN = """
import sys, time, qme
start = time.perf_counter()
with qme.connect(sys.argv[1], {tables}, memory_file={file!r}, follow_changes=True, **{memory}) as db:
    connected = time.perf_counter() - start
    answer = db.ask(sys.stdin.read())
    print(f"NEW PROGRAM: connected in {{connected:.1f}}s, the first answer in {{answer.seconds:.2f}}s from {{answer.came_from}}")
"""


def leave_alone(db, most=3 * 3600):
    """Nobody asks anything until the background work is done. Returns how long that took."""
    start, calm = time.time(), None
    while time.time() - start < most:
        if db.saving or db.memory.wishes() or db._left_for_later():
            calm = None
        elif calm is None:
            calm = time.time()
        elif time.time() - calm > 8:
            if db.last_problem:
                print(f"  A PROBLEM IN THE BACKGROUND: {db.last_problem!r}")
            return calm - start
        time.sleep(0.5)
    print("  THE BACKGROUND WORK DID NOT END")
    return most


def photos(url, name):
    """The four tabs of the dashboard, in the Chrome of this computer."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as play:
        browser = play.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        problems = []
        page.on("pageerror", lambda problem: problems.append(str(problem)))
        for tab in ("live", "memory", "questions", "dictionary"):
            page.goto(f"{url}/#{tab}")
            page.wait_for_timeout(2500)
            page.screenshot(path=str(OUT / f"{name}_{tab}.png"), full_page=tab != "dictionary")
            print(f"  dashboard, {tab}: {page.inner_text('h1')}")
        took = page.evaluate("""async () => { const times = []; for (let i = 0; i < 20; i++) {
            const start = performance.now(); await (await fetch('api/live?after=0')).json(); times.push(performance.now() - start); }
            return times.sort((a, b) => a - b)[10]; }""")
        print(f"  the page asks QME, and has the answer after {took:.0f} ms")
        browser.close()
    print(f"  dashboard problems: {problems}")


def is_open(url):
    try:
        return urllib.request.urlopen(url, timeout=3).status == 200
    except OSError:
        return False


def main():
    OUT.mkdir(exist_ok=True)
    print(platform.platform(), "Python", platform.python_version(), "QME", qme.__version__, qme.__file__)
    source = qme.PostgresSource(run.COMPANY_DSN)
    print(source.look("SELECT version()")[0][0])
    lines = source.look("SELECT COUNT(*) FROM vbrp")[0][0]
    size = float(source.look("SELECT SUM(pg_total_relation_size(c)) / 1e6 FROM unnest(ARRAY['vbrp', 'vbrk', 'mseg']::regclass[]) c")[0][0])
    print(f"{lines:,} invoice lines, the three big tables take {size:,.0f} MB, memory: {MEMORY or 'default'}\n\n1. PostgreSQL alone", flush=True)
    times = 1 if lines > 50_000_000 else 2
    right = [run.table_alone(source, version, times, label) for version, label in enumerate(("the 40 questions", "with other dates"))]

    print("\n2. QME", flush=True)
    start = time.perf_counter()
    db = qme.connect(run.COMPANY_DSN, run.COMPANY_TABLES, memory_file=FILE, follow_changes=True, **MEMORY)
    print(f"  connected in {time.perf_counter() - start:.1f}s, dashboard {db.url}, open: {is_open(db.url)}")
    result = {"lines": lines, "tables_mb": size, "memory": MEMORY, "computer": platform.platform()}
    result["first"] = run.with_engine(db, 0, right[0], "first time, empty memory")
    result["background"] = leave_alone(db)
    print(f"  the background work took {result['background']:.0f}s", flush=True)
    result["again"] = run.with_engine(db, 0, right[0], "the same questions again")
    result["other"] = run.with_engine(db, 1, right[1], "with other dates")
    result["memory_mb"] = sum(line["mb"] for line in db.cleaner.report())
    print(f"  {len(db.memory.summaries())} summaries, {result['memory_mb']:,.0f} MB, problems: {db.last_problem!r}", flush=True)
    photos(db.url, f"{round(lines / 1e6)}M")

    print("\n3. close, and start again")
    url = db.url
    db.close()
    print(f"  dashboard open after close(): {is_open(url)}")
    code = AGAIN.format(tables=run.COMPANY_TABLES, file=FILE, memory=MEMORY)
    done = subprocess.run([sys.executable, "-c", code, run.COMPANY_DSN], input=all_questions(0)[0][2], capture_output=True, text=True)
    print("  " + done.stdout.strip().splitlines()[-1] if done.returncode == 0 else done.stderr[-2000:], flush=True)

    db = qme.connect(run.COMPANY_DSN, run.COMPANY_TABLES, memory_file=FILE, follow_changes=True, **MEMORY)
    print("\n4. a day of work:", ", ".join(f"{n:,} {what}" for what, n in run.a_day_of_work().items()), flush=True)
    now = run.table_alone(source, 0, 1, "PostgreSQL alone")
    leave_alone(db)
    result["new day"] = run.with_engine(db, 0, now, "QME")
    db.stop_following()
    db.close()

    for name, answers in (("alone", right[0]), ("alone other", right[1]), ("alone new day", now)):
        result[name] = {question: seconds for question, (seconds, _, _) in answers.items()}
    (OUT / f"{round(lines / 1e6)}M_{MEMORY.get('memory_mb', 'default')}.json").write_text(json.dumps(result, indent=1))
    print(f"\n{'':4}{'alone':>9}{'first':>9}{'again':>9}{'other':>9}{'new day':>9}  (seconds)")
    for name, what, _ in all_questions(0):
        again = result["again"][name]
        print(f"{name:4}{result['alone'][name]:9.2f}{result['first'][name]['seconds']:9.2f}{again['seconds']:9.2f}{result['other'][name]['seconds']:9.2f}"
              f"{result['new day'][name]['seconds']:9.2f}  {again['from']:7}{what[:58]}{'  [' + again['why'][:70] + ']' if again['why'] else ''}")
    rounds = [result[part] for part in ("first", "again", "other", "new day")]
    print(f"\n{sum(len(part) for part in rounds)} answers compared with PostgreSQL, wrong: {sum(not a['right'] for part in rounds for a in part.values())}")


if __name__ == "__main__":
    main()
