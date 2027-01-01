"""Authenticated, write-capable Clipper dashboard API."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import gzip
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
import threading
from typing import Any
from urllib.parse import parse_qs, urlsplit

import psycopg2

from clipdashboard import admin, auth, data

logger = logging.getLogger("clipdashboard.admin")
PORT = 8051
MAX_BODY = 64 * 1024 * 1024
_queries = threading.BoundedSemaphore(3)
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def connect() -> Any:
    return psycopg2.connect(dbname=os.environ.get("CLIPPER_STATE_DB", "clipper_state"), connect_timeout=5)


def json_default(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(f"Cannot encode {type(value).__name__}.")


def _cookie(request: BaseHTTPRequestHandler, name: str) -> str | None:
    for item in request.headers.get("Cookie", "").split(";"):
        key, separator, value = item.strip().partition("=")
        if separator and key == name:
            return value
    return None


def _client(request: BaseHTTPRequestHandler) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    return forwarded.split(",", 1)[0].strip() or request.client_address[0]


def _same_origin(request: BaseHTTPRequestHandler) -> bool:
    origin = request.headers.get("Origin")
    if not origin:
        return False
    expected = request.headers.get("X-Forwarded-Host") or request.headers.get("Host") or ""
    return origin.rsplit("//", 1)[-1].split("/", 1)[0] == expected.split(":", 1)[0] or (
        origin.rsplit("//", 1)[-1].split("/", 1)[0] == expected
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "clipper-admin"
    sys_version = ""
    timeout = 15

    def _session(self) -> auth.Session | None:
        return auth.session(_cookie(self, "clipper_admin"))

    def _body(self) -> Any:
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= MAX_BODY:
            raise ValueError("A JSON request body is required.")
        try:
            body = json.loads(self.rfile.read(length))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("Request body must be valid JSON.") from error
        return body

    def _require_session(self, *, csrf: bool) -> auth.Session:
        current = self._session()
        if current is None:
            self.reply(HTTPStatus.UNAUTHORIZED, b'{"error":"Sign in required."}')
            raise AuthenticationError()
        if csrf and (
            not _same_origin(self) or not self.headers.get("X-CSRF-Token")
            or self.headers["X-CSRF-Token"] != current.csrf
        ):
            self.reply(HTTPStatus.FORBIDDEN, b'{"error":"Invalid request origin."}')
            raise AuthenticationError()
        return current

    def _first(self, query: dict[str, list[str]], name: str, default: str = "") -> str:
        return query.get(name, [default])[0][:100]

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        try:
            if url.path == "/api/admin/session":
                current = self._session()
                self.reply_json(HTTPStatus.OK, {
                    "authenticated": current is not None,
                    "csrf": current.csrf if current else "",
                    "username": current.username if current else "",
                })
                return
            current = self._require_session(csrf=False)
            if not _queries.acquire(timeout=10):
                raise TimeoutError("Busy.")
            try:
                connection = connect()
                try:
                    with connection.cursor() as cursor:
                        if url.path == "/api/admin/config":
                            value = admin.config(cursor)
                        elif url.path == "/api/admin/costs":
                            query = parse_qs(url.query)
                            now = datetime.now(timezone.utc)
                            value = data.costs(cursor, now, data.filters(
                                now,
                                self._first(query, "period", "30d"),
                                self._first(query, "account"),
                                self._first(query, "creator"),
                                self._first(query, "flow"),
                            ))
                        elif url.path == "/api/admin/tables":
                            value = data.tables(cursor, admin=True)
                        elif url.path == "/api/admin/table":
                            query = parse_qs(url.query)
                            page = self._first(query, "page", "0")
                            size = self._first(query, "page_size", "10")
                            value = data.table(
                                cursor,
                                self._first(query, "name"),
                                self._first(query, "sort"),
                                self._first(query, "direction"),
                                min(int(page), 10_000) if page.isdigit() else 0,
                                self._first(query, "q").replace("\x00", ""),
                                admin=True,
                                page_size=int(size) if size in {"10", "20", "50", "100"} else 10,
                            )
                        else:
                            self.reply(HTTPStatus.NOT_FOUND, b'{"error":"Not found."}')
                            return
                        self.reply_json(HTTPStatus.OK, value)
                finally:
                    connection.close()
            finally:
                _queries.release()
        except AuthenticationError:
            return
        except LookupError:
            self.reply(HTTPStatus.NOT_FOUND, b'{"error":"Not found."}')
        except TimeoutError:
            self.reply(HTTPStatus.SERVICE_UNAVAILABLE, b'{"error":"Busy; try again."}')
        except Exception:
            logger.exception("Admin request failed: %s", url.path)
            self.reply(HTTPStatus.INTERNAL_SERVER_ERROR, b'{"error":"Could not load admin data."}')

    def do_POST(self) -> None:
        url = urlsplit(self.path)
        try:
            body = self._body()
            if url.path == "/api/admin/login":
                if not isinstance(body, dict):
                    raise ValueError("Login must be an object.")
                username = body.get("username")
                password = body.get("password")
                if not isinstance(username, str) or not username or not isinstance(password, str) or not password:
                    raise ValueError("Username and password are required.")
                result = auth.login(username, password, _client(self))
                payload = json.dumps({"authenticated": True, "username": result.username, "csrf": result.csrf})
                self.reply(
                    HTTPStatus.OK, payload.encode(),
                    cookie=(
                        f"clipper_admin={result.token}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=28800"
                    ),
                )
                return
            current = self._require_session(csrf=True)
            if url.path == "/api/admin/logout":
                auth.logout(current.token)
                self.reply(
                    HTTPStatus.OK, b'{"authenticated":false}',
                    cookie="clipper_admin=; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=0",
                )
                return
            save = {
                "/api/admin/account": admin.save_account,
                "/api/admin/creator": admin.save_creator,
                "/api/admin/creators/bulk": admin.save_creators_bulk,
                "/api/admin/flow": admin.save_flow,
                "/api/admin/settings": admin.save_settings,
                "/api/admin/account/delete": admin.delete_account,
                "/api/admin/creator/delete": admin.delete_creator,
                "/api/admin/flow/delete": admin.delete_flow,
            }.get(url.path)
            if save is None:
                self.reply(HTTPStatus.NOT_FOUND, b'{"error":"Not found."}')
                return
            connection = connect()
            try:
                with connection:
                    with connection.cursor() as cursor:
                        value = save(cursor, current.username, body)
                self.reply_json(HTTPStatus.OK, value)
            finally:
                connection.close()
        except AuthenticationError:
            return
        except auth.AuthenticationError as error:
            self.reply(HTTPStatus.UNAUTHORIZED, json.dumps({"error": str(error)}).encode())
        except (ValueError, psycopg2.Error) as error:
            logger.info("Rejected admin request %s: %s", url.path, type(error).__name__)
            self.reply(HTTPStatus.BAD_REQUEST, json.dumps({"error": str(error)}).encode())
        except Exception:
            logger.exception("Admin mutation failed: %s", url.path)
            self.reply(HTTPStatus.INTERNAL_SERVER_ERROR, b'{"error":"Could not save the change."}')

    def reply_json(self, status: HTTPStatus, value: Any) -> None:
        self.reply(
            status,
            json.dumps(value, default=json_default, separators=(",", ":")).encode("utf-8"),
        )

    def reply(self, status: HTTPStatus, body: bytes, *, cookie: str | None = None) -> None:
        compress = len(body) > 1024 and "gzip" in self.headers.get("Accept-Encoding", "")
        if compress:
            body = gzip.compress(body, compresslevel=5)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if compress:
            self.send_header("Content-Encoding", "gzip")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        for name, value in HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


class AuthenticationError(RuntimeError):
    pass


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    logger.info("Dashboard admin API listening on %s:%s", *server.server_address)
    server.serve_forever()


if __name__ == "__main__":
    main()
