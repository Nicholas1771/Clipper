"""Hide anything that looks like a credential before it leaves the server."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import re
from typing import Any

HIDDEN = "[hidden]"
SECRET_KEY = re.compile(
    r"access_token|refresh_token|(^|_)token$|secret|passw|authorization|api_?key|credential$|cookie", re.IGNORECASE
)
# Written to be valid both in Python and in PostgreSQL, so searches can run on redacted text.
SECRET_VALUE = (
    r"EAA[A-Za-z0-9]{20,}"
    r"|IG[A-Za-z0-9_-]{60,}"
    r"|ya29\.[A-Za-z0-9_-]+"
    r"|1//[A-Za-z0-9_-]{20,}"
    r"|AIza[A-Za-z0-9_-]{30,}"
    r"|GOCSPX-[A-Za-z0-9_-]+"
    r"|apify_api_[A-Za-z0-9]+"
    r"|(AKIA|ASIA)[A-Z0-9]{16}"
    r"|[Bb]earer +[A-Za-z0-9._~+/=-]{8,}"
    r"|(token|secret|password|key|signature|sig|X-Amz-[A-Za-z-]+)=[^&\s\"'\\]+"
    r"|[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}"
)
_VALUE = re.compile(SECRET_VALUE)


def redact(value: Any) -> Any:
    """Return a JSON-safe copy of a database value with secrets removed."""
    if isinstance(value, dict):
        return {
            key: HIDDEN if SECRET_KEY.search(str(key)) and item not in (None, "") else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return _VALUE.sub(HIDDEN, value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _VALUE.sub(HIDDEN, str(value))
