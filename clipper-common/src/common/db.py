"""Connections to the Clipper state database."""
from __future__ import annotations

import os
from typing import Any

# CLIPPER_STATE_DB only lets tests point at a disposable database; libpq's PG* variables also apply.
DEFAULT_DATABASE = "clipper_state"


def connect(**options: Any):
    try:
        import psycopg2
    except ImportError as error:
        raise RuntimeError("psycopg2 is required to access the Clipper state database.") from error
    return psycopg2.connect(
        dbname=os.environ.get("CLIPPER_STATE_DB", DEFAULT_DATABASE), connect_timeout=5, **options,
    )
