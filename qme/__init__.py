"""QME, the Query Memory Engine for PostgreSQL.

    import qme

    db = qme.connect("dbname=shop user=postgres", tables={"sales": "sale_date"})
    answer = db.ask("SELECT city, SUM(amount) FROM sales GROUP BY city")
    print(answer.rows, answer.came_from)
    db.show()           # opens the dashboard in the browser. A script waits here until you press Enter
    db.close()          # the dashboard closes too
"""
from .ai import AI
from .background import BackgroundWorker
from .engine import Answer, Engine
from .list_from_triggers import ListFromTriggers
from .postgres import PostgresSource
from .settings import Settings
from .version import __version__

__all__ = ["AI", "Answer", "Engine", "PostgresSource", "Settings", "__version__", "connect"]


def connect(dsn, tables, *, port=7777, dashboard=True, follow_changes=False, background=True, ai=None, **settings):
    """Start QME in front of a PostgreSQL database.

    dsn             how to reach the database, for example "host=localhost dbname=shop user=postgres"
    tables          the big tables with their date columns (date, timestamp or timestamptz): {"sales": "sale_date"}
    port            the dashboard is at http://localhost:7777. When the port is taken, the next free one is used
    dashboard       False: no dashboard
    follow_changes  True: every answer has all changes in it. PostgreSQL does not have to be restarted, see the README
    background      True: in quiet moments QME makes the summaries for hard questions, and cleans the memory
    ai              qme.AI(): it helps to understand cryptic column names
    settings        any setting of settings.py, for example memory_mb=1000
    """
    engine = Engine(PostgresSource(dsn), tables, Settings(**settings), ai, follow_changes)
    try:
        if not follow_changes:
            hours = engine.settings.max_minutes_without_log / 60
            print(f"QME: changes in the data are not followed, so an answer may be up to {hours:g} hours old. "
                  f"Use follow_changes=True to change that.")
            if engine.changes.left_behind():
                print("QME: an earlier session followed the changes, and that list still grows. "
                      "Call stop_following() to delete it.")
        elif isinstance(engine.changes.list, ListFromTriggers):
            print("QME: following every change with small triggers on your tables, without a restart of PostgreSQL. "
                  "stop_following() removes them.")
        if background:
            engine.background = BackgroundWorker(engine).start()
        if dashboard:
            from .dashboard import Dashboard
            engine.dashboard = Dashboard(engine, port).start()
            print(f"QME: the dashboard is at {engine.url} as long as this program runs", flush=True)
    except BaseException:
        engine.close()
        raise
    return engine
