from __future__ import annotations

from datetime import datetime, timezone
import logging
from pathlib import Path
import re
import sys

from clipper_pipeline import (
    _ai_clip,
    _edit_clip,
    _publish_clip,
    _run_youtube_replay,
    _source_clip,
)
from clipper_state import (
    ACCOUNT_ID_PATTERN,
    SLOT_GRACE,
    connect_state_db,
    get_clip_run,
    is_platform_run,
    lock_account_controls,
    platform_is_stopped,
    update_clip_run,
)
from common.job import job
from common.logging_utils import configure_app_logging
from common.run_store import WORKING_STAGES
from common.runtime import load_runtime

logger = logging.getLogger("clipper.airflow.staged_pipeline")
STAGES = {"source", "ai", "editor", "publisher"}


def claim_stage_run(run_id: str, account_id: str, platform: str, owner: str) -> dict:
    if not ACCOUNT_ID_PATTERN.fullmatch(account_id) or platform not in {"instagram", "youtube"}:
        raise ValueError("Invalid account or platform.")
    if not re.fullmatch(r"[a-f0-9]{64}", owner):
        raise ValueError("Invalid pipeline execution owner.")
    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                lock_account_controls(cursor)
                cursor.execute(
                    "SELECT account_id, platform, kind, stage, slot_key, creator_id FROM clipper.clip "
                    "WHERE run_id = %s AND stage <> 'rejected' FOR UPDATE",
                    (run_id,),
                )
                row = cursor.fetchone()
                if row is None:
                    raise ValueError("Clip run does not exist.")
                account, run_platform, kind, stage, slot_key, creator_id = row
                if account != account_id or run_platform != platform:
                    raise ValueError("Run does not belong to the requested account and platform.")
                if not is_platform_run(slot_key):
                    raise ValueError("Legacy runs cannot be executed by a platform DAG.")
                if kind not in {"clip", "youtube_replay"} or (kind == "youtube_replay" and platform != "youtube"):
                    raise ValueError("Run kind does not match the platform.")
                if stage != "queued":
                    raise RuntimeError(f"Run cannot be claimed at stage {stage}.")
                if platform_is_stopped(cursor, account_id, platform):
                    raise RuntimeError(f"Account {account_id} is stopped or has no {platform} account.")
                if creator_id:
                    cursor.execute(
                        "SELECT CASE WHEN %s = 'instagram' THEN "
                        "f.instagram_enabled AND (f.instagram_start_date IS NULL OR "
                        "f.instagram_start_date <= (now() AT TIME ZONE a.timezone)::date) "
                        "ELSE f.youtube_enabled AND (f.youtube_start_date IS NULL OR "
                        "f.youtube_start_date <= (now() AT TIME ZONE a.timezone)::date) END "
                        "FROM clipper.account_creator_flow f JOIN clipper.account a USING (account_id) "
                        "WHERE f.account_id = %s AND f.creator_id = %s",
                        (platform, account_id, creator_id),
                    )
                    flow = cursor.fetchone()
                    if flow is None or not flow[0]:
                        raise RuntimeError(f"The {platform} flow for creator {creator_id} is not enabled.")
                cursor.execute(
                    "SELECT run_id FROM clipper.clip WHERE account_id = %s AND creator_id = %s "
                    "AND run_id <> %s AND stage = ANY(%s) LIMIT 1",
                    (account_id, creator_id, run_id, list(WORKING_STAGES)),
                )
                if cursor.fetchone() is not None:
                    raise RuntimeError(f"Creator {creator_id} already has active pipeline work for {account_id}.")
                cursor.execute(
                    "UPDATE clipper.clip SET stage = 'source', "
                    "execution_owner = %s, updated_at = now() "
                    "WHERE run_id = %s AND stage = 'queued' AND execution_owner IS NULL",
                    (owner, run_id),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("Run changed while being claimed.")
    finally:
        connection.close()
    run = get_clip_run(run_id)
    if run is None:
        raise RuntimeError("Claimed run disappeared.")
    return run


def assert_stage_owner(run_id: str, owner: str, stage: str) -> None:
    if not re.fullmatch(r"[a-f0-9]{64}", owner):
        raise ValueError("Invalid pipeline execution owner.")
    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                lock_account_controls(cursor)
                cursor.execute(
                    "SELECT execution_owner, stage FROM clipper.clip "
                    "WHERE run_id = %s AND stage <> 'rejected' FOR UPDATE",
                    (run_id,),
                )
                row = cursor.fetchone()
                if row is None or row[0] != owner:
                    raise RuntimeError("The pipeline run belongs to a different Airflow execution.")
                if row[1] != stage:
                    raise RuntimeError(f"The pipeline is no longer ready for stage {stage}.")
    finally:
        connection.close()


def execute_stage(run_id: str, account_id: str, platform: str, stage: str, owner: str) -> str:
    if stage not in STAGES:
        raise ValueError("Invalid pipeline stage.")
    run = get_clip_run(run_id)
    if run is None:
        raise ValueError("Clip run does not exist.")
    if run["account_id"] != account_id or run["platform"] != platform:
        raise ValueError("Run does not belong to the requested account and platform.")
    if not is_platform_run(run["slot_key"]):
        raise ValueError("Legacy runs cannot be executed by a platform DAG.")
    if run["stage"] == "skipped":
        return "skipped"
    if stage == "source":
        run = claim_stage_run(run_id, account_id, platform, owner)
    elif run["stage"] != stage:
        raise RuntimeError(f"Cannot execute {stage}: run is at {run['stage']}.")
    else:
        assert_stage_owner(run_id, owner, stage)

    try:
        if (
            stage == "source"
            # A replay slot already names its folder; a clip run only after sourcing.
            and (run["kind"] == "youtube_replay" or not run.get("queue_run_dir"))
            and not run["slot_key"].startswith("platform-adhoc-")
            and datetime.now(timezone.utc) - run["slot_at"].astimezone(timezone.utc) > SLOT_GRACE
        ):
            update_clip_run(run_id, stage="skipped", error="Slot expired before processing began.")
            return "skipped"
        runtime = load_runtime(account_id)
        with job(account_id, account_name=runtime.account_name, run_id=run_id):
            if run["kind"] == "youtube_replay":
                if stage != "source":
                    raise RuntimeError("Replay runs execute only in the source stage.")
                _run_youtube_replay(run, runtime)
                return "success"
            if stage == "source":
                return "running" if _source_clip(run, runtime) is not None else "skipped"
            raw_path = run.get("queue_run_dir")
            if not raw_path:
                raise RuntimeError("The pipeline has no persisted source directory.")
            run_dir = Path(raw_path).resolve()
            if run_dir.parent != runtime.queue_dir.resolve():
                raise RuntimeError("Persisted queue item is outside the account queue.")
            if stage == "ai":
                _ai_clip(run, runtime, run_dir)
            elif stage == "editor":
                _edit_clip(run, runtime, run_dir)
                update_clip_run(run_id, stage="publisher", queue_run_dir=str(run_dir))
            else:
                _publish_clip(run, runtime, run_dir, owner)
            return "success" if stage == "publisher" else "running"
    except Exception as error:
        current = get_clip_run(run_id)
        if current and current["stage"] in (*WORKING_STAGES, "published"):
            final = current["stage"]
            if final != "published":
                final = "publish_uncertain" if final == "publishing" else "failed"
            update_clip_run(run_id, stage=final, error=f"{type(error).__name__}: {error}")
        logger.exception("Pipeline stage %s failed for %s.", stage, run_id)
        raise


def main() -> int:
    configure_app_logging("ClipAirflowPipeline")
    if len(sys.argv) != 6:
        raise SystemExit("Usage: clipper_staged_pipeline.py <account-id> <platform> <stage> <run-id> <owner>")
    account_id, platform, stage, run_id, owner = sys.argv[1:]
    print(execute_stage(run_id, account_id, platform, stage, owner))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
