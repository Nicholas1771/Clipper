"""Which account and run this process is working on, set by each entry point from its arguments."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
import re
from typing import Iterator

_ACCOUNT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\Z")


@dataclass(frozen=True)
class Job:
    account_id: str = ""
    account_name: str = ""
    run_id: str = ""


_job: ContextVar[Job] = ContextVar("clipper_job", default=Job())


def set_job(account_id: str, *, account_name: str = "", run_id: str = "") -> Token:
    if not isinstance(account_id, str) or not _ACCOUNT_ID.fullmatch(account_id):
        raise ValueError(f"Invalid account identifier: {account_id!r}")
    return _job.set(Job(account_id, account_name, run_id))


@contextmanager
def job(account_id: str, *, account_name: str = "", run_id: str = "") -> Iterator[Job]:
    token = set_job(account_id, account_name=account_name, run_id=run_id)
    try:
        yield _job.get()
    finally:
        _job.reset(token)


def current_job() -> Job:
    return _job.get()


def current_account() -> str:
    account_id = _job.get().account_id
    if not account_id:
        raise ValueError("No account is selected for this process.")
    return account_id
