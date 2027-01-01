from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re

import psycopg2

LOG_ROOT = Path("/var/lib/airflow/logs")
MAX_AGE = timedelta(days=30)
PATH_RE = re.compile(
    r"dag_id=(?P<dag>[^/]+)/run_id=(?P<run>[^/]+)/"
    r"task_id=(?P<task>[^/]+)/(?:map_index=[^/]+/)?"
    r"attempt=(?P<attempt>\d+)\.log"
)
FINAL_EXCEPTION_RE = re.compile(
    r"(?:^|\n)(?P<kind>[A-Za-z_][\w.]*[A-Za-z0-9_]):\s*(?P<detail>[^\n]+)"
)


def _category(dag: str, task: str) -> str:
    if dag == "clipper_scheduler" or dag.startswith("clipper_prepare_youtube_"):
        return "schedule"
    lowered = task.lower()
    if "ai" in lowered:
        return "ai"
    if "source" in lowered:
        return "search"
    if "clipper_publish" in dag or "publish" in lowered:
        return "runs"
    return "airflow"


def _identity(task: str, dag: str = "") -> tuple[str | None, str | None, str | None]:
    parts = task.split("__")
    account = parts[-2] if len(parts) >= 3 else None
    platform = parts[-1] if len(parts) >= 3 and parts[-1] in {"instagram", "youtube"} else None
    if account is None and dag.startswith("clipper_publish_clip_"):
        suffix = dag.removeprefix("clipper_publish_clip_")
        account, separator, platform = suffix.rpartition("_")
        if not separator or platform not in {"instagram", "youtube"}:
            account, platform = None, None
    elif account is None and dag.startswith("clipper_prepare_youtube_"):
        account, platform = dag.removeprefix("clipper_prepare_youtube_"), "youtube"
    return account, None, platform


def _failure(text: str) -> str | None:
    if "Task failed with exception" not in text:
        return None
    matches = list(FINAL_EXCEPTION_RE.finditer(text))
    if not matches:
        return None
    match = matches[-1]
    return f"{match.group('kind')}: {match.group('detail')}"[:8000]


def synchronize() -> int:
    now = datetime.now(timezone.utc)
    connection = psycopg2.connect(
        dbname=os.environ.get("CLIPPER_STATE_DB", "clipper_state"), connect_timeout=5,
    )
    written = 0
    try:
        with connection:
            with connection.cursor() as cursor:
                for path in LOG_ROOT.rglob("attempt=*.log"):
                    try:
                        modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
                        if now - modified > MAX_AGE:
                            continue
                        match = PATH_RE.search(str(path).replace("\\", "/"))
                        if not match:
                            continue
                        error = _failure(path.read_text(encoding="utf-8", errors="replace"))
                        if not error:
                            continue
                    except OSError:
                        continue
                    dag = match.group("dag")
                    task = match.group("task")
                    run_id = match.group("run")
                    account, creator, platform = _identity(task, dag)
                    cursor.execute(
                        "SELECT account_id, creator_id, platform "
                        "FROM clipper.clip WHERE run_id=%s AND stage <> 'rejected' LIMIT 1",
                        (run_id,),
                    )
                    clip_identity = cursor.fetchone()
                    if clip_identity:
                        account, creator, platform = clip_identity
                    cursor.execute(
                        "INSERT INTO clipper.error_event "
                        "(category, dag_id, task_id, dag_run_id, run_id, account_id, creator_id, "
                        "platform, stage, error, log_url, error_date, occurred_at) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                        "ON CONFLICT (dag_id, task_id, error_date) DO UPDATE SET "
                        "dag_run_id=EXCLUDED.dag_run_id, error=EXCLUDED.error, "
                        "occurred_at=GREATEST(clipper.error_event.occurred_at, EXCLUDED.occurred_at)",
                        (
                            _category(dag, task), dag, task, run_id, run_id, account, creator,
                            platform, task, error, str(path), modified.date(), modified,
                        ),
                    )
                    written += 1
    finally:
        connection.close()
    return written


def main() -> int:
    print(f"Synchronized {synchronize()} Airflow task failures.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
