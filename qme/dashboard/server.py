"""The web server of the dashboard. It runs inside your Python program and stops with it.

    http://localhost:7777               the page itself, from the folder static/
    http://localhost:7777/api/live      what happens right now, as JSON (see pages.py)
"""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import parse_qs, urlparse

from .pages import Pages

STATIC = Path(__file__).parent / "static"
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml",
         ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8"}
FILES = {"/" + path.relative_to(STATIC).as_posix(): path for path in STATIC.rglob("*") if path.is_file()}
FILES["/"] = STATIC / "index.html"


class Dashboard:
    def __init__(self, engine, port=7777):
        self.server = open_server(port)
        self.server.pages = Pages(engine)
        self.port = self.server.server_address[1]
        self.url = f"http://localhost:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.1,), name="qme dashboard", daemon=True)

    def start(self):
        self.started = time.time()
        self.thread.start()
        return self

    def is_open(self):
        """Is the page open in a browser? An open page asks for news every second, also while QME is not running.
        So a page of the last run is heard soon after the start. We listen for two seconds."""
        while True:
            if time.time() - self.server.last_look < 2:
                return True
            if time.time() - self.started > 2:
                return False
            time.sleep(0.05)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    last_look = 0                               # when a page asked for news the last time
    allow_reuse_address = os.name != "nt"       # the same port again after a restart. On Windows it would mean: share it

    def server_bind(self):
        """Without the step of HTTPServer that looks up the name of this computer: on some Macs it takes half a minute."""
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def open_server(port):
    """The port you asked for, or the next free one. 127.0.0.1: only this computer can open the page."""
    for number in range(port, port + 20):
        try:
            return Server(("127.0.0.1", number), Handler)
        except OSError:
            continue                    # somebody else uses this port
    raise OSError(f"no free port between {port} and {port + 19}")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not self.comes_from_here():
            return self.send(403, {"error": "open the dashboard at http://localhost"})
        address = urlparse(self.path)
        if address.path in FILES:
            path = FILES[address.path]
            return self.send_bytes(200, path.read_bytes(), TYPES.get(path.suffix, "application/octet-stream"))
        if address.path == "/api/live":
            self.server.last_look = time.time()
        values = {name: some[0] for name, some in parse_qs(address.query).items()}
        self.answer(self.server.pages.read.get(address.path), values)

    def do_POST(self):
        # another web page can send us a form, but it cannot add this header
        if not self.comes_from_here() or self.headers.get("X-QME") != "1":
            return self.send(403, {"error": "only the dashboard may do this"})
        size = min(int(self.headers.get("Content-Length") or 0), 10_000)
        try:
            values = json.loads(self.rfile.read(size))
        except ValueError:
            return self.send(400, {"error": "this is not JSON"})
        self.answer(self.server.pages.change.get(self.path), values)

    def comes_from_here(self):
        """The page must be opened as localhost. Any other name is a trick of another website."""
        name = (self.headers.get("Host") or "").split(":")[0]
        return name in ("localhost", "127.0.0.1")

    def answer(self, function, values):
        if function is None:
            return self.send(404, {"error": "there is nothing here"})
        try:
            self.send(200, function(**values))
        except (KeyError, TypeError, ValueError) as problem:
            self.send(400, {"error": str(problem)})
        except Exception as problem:            # for example: the memory was closed a moment ago
            self.send(500, {"error": str(problem)})

    def send(self, status, data):
        self.send_bytes(status, json.dumps(data, default=str).encode(), "application/json")

    def send_bytes(self, status, data, kind):
        try:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionError):
            pass                                # the browser was closed

    def log_message(self, *_):
        """Do not print a line for every request."""
