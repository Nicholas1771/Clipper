from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
import threading
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

REGION = "us-east-2"
PREFIX = "/clipper/prod/shared/"
SESSION_HOURS = 8
MAX_ATTEMPTS = 5
ATTEMPT_WINDOW = timedelta(minutes=15)

_sessions: dict[str, dict[str, Any]] = {}
_sessions_lock = threading.Lock()
_attempts: dict[str, list[datetime]] = {}
_attempts_lock = threading.Lock()
_credentials: tuple[str, str, datetime] | None = None
_credentials_lock = threading.Lock()


class AuthenticationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Session:
    token: str
    csrf: str
    username: str


def credentials() -> tuple[str, str]:
    global _credentials
    now = datetime.now(timezone.utc)
    with _credentials_lock:
        if _credentials and now < _credentials[2]:
            return _credentials[0], _credentials[1]
    try:
        client = boto3.client("ssm", region_name=REGION)
        values = {
            name: client.get_parameter(
                Name=PREFIX + name, WithDecryption=True,
            )["Parameter"]["Value"].strip()
            for name in ("dashboard-admin-username", "dashboard-admin-password")
        }
    except (BotoCoreError, ClientError, KeyError, TypeError) as error:
        raise AuthenticationError("The dashboard admin credentials are unavailable in SSM.") from error
    username = values["dashboard-admin-username"]
    password = values["dashboard-admin-password"]
    if not username or not password:
        raise AuthenticationError("The dashboard admin credentials are empty in SSM.")
    with _credentials_lock:
        _credentials = (username, password, now + timedelta(minutes=5))
    return username, password


def _client_attempts(client: str) -> list[datetime]:
    now = datetime.now(timezone.utc)
    with _attempts_lock:
        recent = [when for when in _attempts.get(client, []) if now - when < ATTEMPT_WINDOW]
        _attempts[client] = recent
        return list(recent)


def login(username: str, password: str, client: str) -> Session:
    if len(_client_attempts(client)) >= MAX_ATTEMPTS:
        raise AuthenticationError("Too many login attempts; try again later.")
    expected_username, expected_password = credentials()
    valid_user = hmac.compare_digest(username.encode(), expected_username.encode())
    valid_password = hmac.compare_digest(
        hashlib.sha256(password.encode()).digest(),
        hashlib.sha256(expected_password.encode()).digest(),
    )
    with _attempts_lock:
        recent = [when for when in _attempts.get(client, []) if datetime.now(timezone.utc) - when < ATTEMPT_WINDOW]
        if not valid_user or not valid_password:
            recent.append(datetime.now(timezone.utc))
            _attempts[client] = recent
            raise AuthenticationError("Invalid username or password.")
        _attempts.pop(client, None)
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    with _sessions_lock:
        _sessions[token] = {
            "csrf": csrf,
            "username": expected_username,
            "expires_at": datetime.now(timezone.utc) + timedelta(hours=SESSION_HOURS),
        }
    return Session(token, csrf, expected_username)


def session(token: str | None) -> Session | None:
    if not token:
        return None
    now = datetime.now(timezone.utc)
    with _sessions_lock:
        stored = _sessions.get(token)
        if not stored:
            return None
        if stored["expires_at"] <= now:
            _sessions.pop(token, None)
            return None
        return Session(token, stored["csrf"], stored["username"])


def logout(token: str | None) -> None:
    if not token:
        return
    with _sessions_lock:
        _sessions.pop(token, None)
