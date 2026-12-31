from __future__ import annotations

import re

from common.job import current_job


def environment_tag(environment: str) -> str:
    return "PROD" if environment.strip().upper() in {"PROD", "PRODUCTION"} else "LOCAL"


def platform_tag(platform: str) -> str:
    norm = platform.strip().lower() if platform else ""
    if norm in {"instagram", "ig"}:
        return "IG"
    if norm in {"youtube", "yt"}:
        return "YT"
    return "IG/YT"


def format_alert_subject(
    *,
    subject: str,
    platform: str = "",
    include_platform: bool | None = None,
    include_account: bool | None = None,
    environment: str = "PROD",
) -> str:
    account = current_job().account_name or "Clipper"
    rest = subject.strip()
    patterns = (
        r"^\[(?:PROD|LOCAL)\]\s*",
        r"^\[(?:IG|YT|IG/YT)\]\s*",
        rf"^\[?{re.escape(account)}\]?(?=\s|$)\s*",
        r"^\[?Clipper\]?(?=\s|$)\s*",
        r"^\[?(?:Instagram|YouTube)\]?(?=\s|$)\s*",
    )
    while True:
        original = rest
        for pattern in patterns:
            rest = re.sub(pattern, "", rest, flags=re.IGNORECASE).strip()
        if rest == original:
            break
    rest = re.sub(r"\s+(?:PROD|LOCAL)(?=\s|$)", "", rest, flags=re.IGNORECASE).strip()
    if not rest:
        rest = "Notification"

    is_schedule = bool(re.match(r"^(?:Clip\s+)?(?:Plan|Start|Started|Stop|Stopped|Report|Schedule)\b", rest, re.IGNORECASE))
    if include_platform is None:
        include_platform = not is_schedule
    if include_account is None:
        include_account = True
    parts = ["Clipper"]
    environment = environment_tag(environment)
    if environment != "PROD":
        parts.append(environment)
    if include_account:
        parts.append(account)
    if include_platform:
        parts.append(platform_tag(platform))
    parts.append(rest)
    return " | ".join(parts)
