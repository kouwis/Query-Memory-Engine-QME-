"""The dashboard shows what really happened, only for this computer, and it closes with the session."""
import json
import os
import select
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

import pytest
from helpers import ROOT, fresh

import qme

TABLES = {"sales": "sale_date"}


def get(url, **headers):
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=5) as answer:
        body = answer.read()
        return json.loads(body) if "json" in answer.headers["Content-Type"] else body.decode()


def post(url, values, **headers):
    request = urllib.request.Request(url, json.dumps(values).encode(), headers, method="POST")
    with urllib.request.urlopen(request, timeout=5) as answer:
        return json.loads(answer.read())


@pytest.fixture
def db(shop):
    with qme.connect(shop, TABLES, port=7801, memory_file=fresh("qme_dashboard.duckdb"), background=False,
                     least_extra_seconds=5) as db:
        yield db


def test_pages(db):
    db.ask("SELECT c15 AS city, SUM(amount) AS sales FROM sales GROUP BY c15", who="agent 1")
    db.ask("SELECT c15 AS city, SUM(amount) AS sales FROM sales GROUP BY c15", who="agent 2")
    assert "Query Memory Engine" in get(db.url)
    live = get(f"{db.url}/api/live")
    assert [q["came_from"] for q in live["done"]] == ["table", "memory"]
    assert live["done"][1]["title"] == "sales by city"
    assert get(f"{db.url}/api/live?after={live['done'][0]['id']}")["done"][0]["who"] == "agent 2"
    question = get(f"{db.url}/api/question?id={live['done'][0]['id']}")
    assert question["sql"].startswith("SELECT c15") and question["plan"]["bars"][0]["kind"] == "asked"

    summary = get(f"{db.url}/api/memory")["summaries"][0]
    assert summary["rows"] > 0 and summary["tables"] == ["sales"]
    post(f"{db.url}/api/forget", {"id": summary["id"]}, **{"X-QME": "1"})
    after = get(f"{db.url}/api/memory")
    assert after["summaries"] == [] and after["removed"][0]["reason"] == "you removed it"

    post(f"{db.url}/api/meaning", {"table": "sales", "column": "c15", "meaning": "town"}, **{"X-QME": "1"})
    lines = get(f"{db.url}/api/dictionary")["tables"][0]["lines"]
    assert {line["column"]: line["means"] for line in lines}["c15"] == "town"


def test_strangers_get_nothing(db):
    for request in (lambda: get(f"{db.url}/api/live", Host="somewhere.else"), lambda: post(f"{db.url}/api/forget", {"id": 1})):
        with pytest.raises(urllib.error.HTTPError) as problem:
            request()
        assert problem.value.code == 403
    assert db.dashboard.server.server_address[0] == "127.0.0.1"


def test_port_is_taken(shop):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 7821))
        other.listen()
        with qme.connect(shop, TABLES, port=7821, memory_file=fresh("qme_port.duckdb"), background=False) as db:
            assert db.url == "http://localhost:7822"


def test_closes_with_the_session(shop):
    db = qme.connect(shop, TABLES, port=7841, memory_file=fresh("qme_close.duckdb"))
    url = db.url
    assert get(f"{url}/api/live")["done"] == []
    db.close()
    db.close()                                          # twice is fine
    with pytest.raises(urllib.error.URLError):
        get(f"{url}/api/live")


def test_show_waits_in_a_script(shop, tmp_path):
    """The page must not disappear because the last line of the script was db.show()."""
    script, memory = tmp_path / "script.py", str(fresh("qme_show.duckdb"))
    script.write_text(f"""
import _thread, sys, threading, urllib.request, webbrowser
sys.path.insert(0, {str(ROOT)!r})
import qme

def look():
    print("the page:", urllib.request.urlopen(db.url, timeout=5).status, flush=True)
    _thread.interrupt_main()            # the same as Ctrl+C

webbrowser.open = lambda url: threading.Timer(2, look).start()
db = qme.connect({shop!r}, {TABLES!r}, port=7871, memory_file={memory!r})
db.show()
print("the next line")
""", encoding="utf-8")
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60)
    assert "the page: 200" in done.stdout and "the next line" in done.stdout, done.stdout + done.stderr
    assert done.returncode == 0 and not done.stderr, done.stderr


def test_one_page_is_enough(shop, monkeypatch):
    """Three runs of the same script, and the page of the first run stays open: it shows the other two."""
    opened, stop, port = [], threading.Event(), 7881

    def page():                         # what static/app.js does
        while not stop.wait(1):
            try:
                get(f"http://localhost:{port}/api/live")
            except OSError:
                pass

    browser = threading.Thread(target=page, daemon=True)
    monkeypatch.setattr(webbrowser, "open", lambda url: (opened.append(url), browser.start()))
    for _ in range(3):
        with qme.connect(shop, TABLES, port=port, memory_file=fresh("qme_page.duckdb"), background=False) as db:
            db.show(wait=False)
            time.sleep(1.5)
    stop.set()                          # now the page is closed
    browser.join()
    assert opened == [f"http://localhost:{port}"]
    time.sleep(2)
    with qme.connect(shop, TABLES, port=port, memory_file=fresh("qme_page.duckdb"), background=False) as db:
        monkeypatch.setattr(webbrowser, "open", opened.append)
        db.show(wait=False)
    assert len(opened) == 2


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no pty")
def test_run_again_in_the_same_terminal(shop, tmp_path):
    """The command for the next run is typed while the first one still waits in show()."""
    import pty
    script, memory = tmp_path / "script.py", str(fresh("qme_again.duckdb"))
    script.write_text(f"""
import sys, webbrowser
sys.path.insert(0, {str(ROOT)!r})
import qme
webbrowser.open = lambda url: None
db = qme.connect({shop!r}, {TABLES!r}, port=7891, memory_file={memory!r})
print("rows:", len(db.ask("SELECT c15, SUM(amount) FROM sales GROUP BY c15").rows), flush=True)
db.show()
""", encoding="utf-8")
    keyboard, terminal = pty.openpty()
    shell = subprocess.Popen(["/bin/sh", "-i"], stdin=terminal, stdout=terminal, stderr=terminal, start_new_session=True)
    seen = ""

    def type_and_wait(command, times):
        nonlocal seen
        os.write(keyboard, command.encode() + b"\n")
        end = time.time() + 30
        while seen.count("the dashboard stays open") < times and time.time() < end:
            if select.select([keyboard], [], [], 0.2)[0]:
                seen += os.read(keyboard, 4096).decode(errors="replace")

    try:
        type_and_wait(f"{sys.executable} {script}", 1)
        type_and_wait(f"{sys.executable} {script}", 2)
        assert seen.count("the dashboard stays open") == 2 and "Traceback" not in seen, seen
        assert get("http://localhost:7891/api/live")["session"]
    finally:
        os.write(keyboard, b"\n")
        time.sleep(2)
        shell.kill()


def test_memory_file_in_use(shop):
    """Two programs, one memory file: say it in words."""
    memory = str(fresh("qme_used.duckdb"))
    code = f"import qme; qme.connect({shop!r}, {TABLES!r}, dashboard=False, memory_file={memory!r})"
    with qme.connect(shop, TABLES, dashboard=False, memory_file=memory):
        done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert "another program is using the memory" in done.stderr


def test_closes_when_python_ends(shop):
    """Nobody calls close(): the program just ends."""
    code = f"import qme; db = qme.connect({shop!r}, {TABLES!r}, port=7861, memory_file={fresh('qme_end.duckdb')!r}); print(db.url)"
    start = time.time()
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "http://localhost:7861" in done.stdout and not done.stderr, done.stderr
    assert time.time() - start < 20
    with pytest.raises(urllib.error.URLError):
        get("http://localhost:7861/")
