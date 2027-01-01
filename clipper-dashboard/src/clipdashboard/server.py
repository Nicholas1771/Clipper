"""Read-only HTTP server for the dashboard. It listens on localhost; Caddy publishes it."""
from __future__ import annotations

from datetime import datetime, timezone
import gzip
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import psycopg2

from clipdashboard import data
from clipdashboard.redact import redact

logger = logging.getLogger("clipdashboard")
STATIC = Path(__file__).parent / "static"
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
    "Cache-Control": "no-store",
}
# A public page must not be able to use up the database connections or CPU that publishing needs.
PORT = 8050  # Caddy proxies to this port.
CACHE_SECONDS = 30
CACHE_ENTRIES = 100
_queries = threading.BoundedSemaphore(3)
_cache: dict[tuple, tuple[float, bytes]] = {}
_cache_lock = threading.Lock()


def connect() -> Any:
    connection = psycopg2.connect(
        dbname=os.environ.get("CLIPPER_STATE_DB", "clipper_state"), connect_timeout=5,
    )
    connection.set_session(readonly=True)
    return connection


def api(path: str, query: dict[str, list[str]]) -> tuple[tuple, Any]:
    """Return a cache key and a loader for one API path."""
    def first(name: str, default: str = "") -> str:
        return query.get(name, [default])[0][:100]

    now = datetime.now(timezone.utc)
    selection = data.filters(
        now, first("period", "today"), first("account"), first("creator"), first("flow"),
    )
    selected = (selection["period"], selection["account"], selection["creator"], selection["flow"])
    if path == "/api/overview":
        return (path, *selected), lambda cursor: data.overview(cursor, now, selection)
    if path == "/api/runs":
        return (path, *selected), lambda cursor: data.runs(cursor, selection)
    if path == "/api/clips":
        return (path, *selected), lambda cursor: data.clips(cursor, selection)
    if path == "/api/errors":
        return (path, *selected), lambda cursor: data.errors(cursor, selection)
    if path == "/api/tables":
        return (path,), data.tables
    if path == "/api/table":
        page = first("page", "0")
        arguments = (
            first("name"), first("sort"), first("direction"),
            min(int(page), 10_000) if page.isdigit() else 0, first("q").replace("\x00", ""),
        )
        size = first("page_size", "10")
        page_size = int(size) if size in {"10", "20", "50", "100"} else 10
        return (path, *arguments, page_size), lambda cursor: data.table(
            cursor, *arguments, page_size=page_size,
        )
    raise LookupError("Not found.")


def payload(path: str, query: dict[str, list[str]]) -> bytes:
    key, load = api(path, query)
    with _cache_lock:
        hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    if not _queries.acquire(timeout=10):
        raise TimeoutError("Busy.")
    try:
        connection = connect()
        try:
            with connection.cursor() as cursor:
                body = json.dumps(redact(load(cursor)), separators=(",", ":")).encode("utf-8")
        finally:
            connection.close()
    finally:
        _queries.release()
    with _cache_lock:
        if len(_cache) >= CACHE_ENTRIES:
            _cache.pop(min(_cache, key=lambda item: _cache[item][0]))
        _cache[key] = (time.monotonic(), body)
    return body


class Handler(BaseHTTPRequestHandler):
    server_version = "clipper"
    sys_version = ""
    timeout = 15

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        try:
            if url.path in FILES:
                name, content_type = FILES[url.path]
                self.reply(HTTPStatus.OK, content_type, (STATIC / name).read_bytes())
            else:
                self.reply(HTTPStatus.OK, "application/json", payload(url.path, parse_qs(url.query)))
        except LookupError:
            self.reply(HTTPStatus.NOT_FOUND, "application/json", b'{"error":"Not found."}')
        except TimeoutError:
            self.reply(HTTPStatus.SERVICE_UNAVAILABLE, "application/json", b'{"error":"Busy; try again."}')
        except Exception:
            logger.exception("Request failed: %s", url.path)
            self.reply(HTTPStatus.INTERNAL_SERVER_ERROR, "application/json", b'{"error":"Could not load data."}')

    do_HEAD = do_GET

    def reply(self, status: HTTPStatus, content_type: str, body: bytes) -> None:
        compress = len(body) > 1024 and "gzip" in self.headers.get("Accept-Encoding", "")
        if compress:
            body = gzip.compress(body, compresslevel=5)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if compress:
            self.send_header("Content-Encoding", "gzip")
        for name, value in HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    address = ("127.0.0.1", PORT)
    server = ThreadingHTTPServer(address, Handler)
    logger.info("Dashboard listening on %s:%s", *address)
    server.serve_forever()


if __name__ == "__main__":
    main()
