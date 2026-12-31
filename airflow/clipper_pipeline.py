from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
for source in (
    "clipper-common",
    "clipper-sourcer",
    "clipper-ai",
    "clipper-editor",
    "clipper-publisher",
):
    sys.path.insert(0, str(REPO_ROOT / source / "src"))

from clipper_state import get_clip_run, update_clip_run
from common.runtime import Runtime


def _initialize_platform_state(run: dict, runtime: Runtime) -> Path:
    from common.run_state_store import save_stage_state

    payload = {
        "phase": "scheduled",
        "next_stage": "source",
        "scheduled_for": run["slot_at"].isoformat(),
        "creator": run["creator_id"],
        "creator_name": run["creator_name"],
        "platforms": run["platforms"],
        "airflow_run_id": run["run_id"],
        "airflow_account_id": run["account_id"],
        "updated_at": datetime.now(ZoneInfo(runtime.account["timezone"])).isoformat(),
    }
    save_stage_state(run["account_id"], "scheduler", "scheduler", "scheduled", payload)
    return runtime.queue_dir


def _find_sourced_run(queue_dir: Path, account_id: str, airflow_run_id: str) -> Path | None:
    from common.run_state_store import load_queue_state

    resolved_queue = queue_dir.resolve()
    if not queue_dir.is_dir():
        return None
    for candidate in queue_dir.iterdir():
        if not candidate.is_dir():
            continue
        state = load_queue_state(account_id, candidate.name)
        reporting = state.get("run_reporting") if isinstance(state, dict) else None
        if not isinstance(reporting, dict) or reporting.get("airflow_run_id") != airflow_run_id:
            continue
        resolved = candidate.resolve()
        if resolved.parent != resolved_queue:
            raise RuntimeError("Sourcer produced a run directory outside its configured queue.")
        return resolved
    return None


def _source_clip(run: dict, runtime: Runtime) -> Path | None:
    run_id = run["run_id"]
    if run["platforms"] == ["instagram"]:
        from clippublisher.config import AppConfig as PublisherConfig
        from clippublisher.media_storage import validate_instagram_media

        validate_instagram_media(PublisherConfig.from_runtime(runtime, resolve_media_url=False))
    queue_dir = _initialize_platform_state(run, runtime)
    run_dir_raw = run.get("queue_run_dir")
    run_dir = Path(run_dir_raw).resolve() if run_dir_raw else None
    if run_dir is not None and run_dir.parent != queue_dir.resolve():
        raise RuntimeError("Stored queue run directory is outside this account's queue.")

    if run_dir is None:
        run_dir = _find_sourced_run(queue_dir, run["account_id"], run_id)
    if run_dir is None:
        from clipsourcer.config import AppConfig as SourcerConfig
        from clipsourcer.service import ClipSourcerService

        outcome = ClipSourcerService(SourcerConfig.from_runtime(runtime)).run_once()
        if outcome.status != "sourced" or outcome.result is None:
            status = "skipped" if outcome.status in {"source_skipped", "skipped"} else "failed"
            update_clip_run(
                run_id,
                status=status,
                stage="source",
                error=outcome.reason or f"Sourcing ended with status {outcome.status}.",
            )
            if status == "failed":
                raise RuntimeError(outcome.reason or f"Sourcing ended with status {outcome.status}.")
            return None
        run_dir = _find_sourced_run(queue_dir, run["account_id"], run_id)
        if run_dir is None:
            raise RuntimeError("Sourcer reported success but its run metadata is missing.")
    update_clip_run(run_id, stage="ai", queue_run_dir=str(run_dir))
    return run_dir


def _ai_clip(run: dict, runtime: Runtime, run_dir: Path) -> None:
    run_id = run["run_id"]

    from clipai.config import AppConfig as AIConfig
    from clipai.service import ClipAIService

    if not ClipAIService(AIConfig.from_runtime(runtime)).process_once(run_dir):
        raise RuntimeError(f"ClipAI did not process the slot's queue item: {run_dir.name}")
    update_clip_run(run_id, stage="editor", queue_run_dir=str(run_dir))


def _edit_clip(run: dict, runtime: Runtime, run_dir: Path) -> None:
    from clipeditor.service import ClipEditorService

    if not ClipEditorService(_editor_config(run, runtime)).process_once(run_dir):
        raise RuntimeError(f"ClipEditor did not process the slot's queue item: {run_dir.name}")


def _editor_config(run: dict, runtime: Runtime):
    from clipeditor.config import AppConfig as EditorConfig

    config = EditorConfig.from_runtime(runtime)
    youtube_name = runtime.account["youtube_account_name"]
    if run["platforms"] == ["youtube"] and youtube_name:
        config = replace(config, watermark_text=youtube_name)
    return config


def _publish_clip(run: dict, runtime: Runtime, run_dir: Path, owner: str) -> None:
    run_id = run["run_id"]
    from clippublisher.config import AppConfig as PublisherConfig
    from clippublisher.runner import QueuePublisherRunner
    from common.seen_store import begin_publish, confirm_publish

    account_id = run["account_id"]

    def mark_publishing(clip_id: str) -> None:
        begin_publish(account_id, run_id, owner, clip_id, str(run_dir))

    def mark_published(clip_id: str) -> None:
        confirm_publish(account_id, run_id, owner, clip_id)

    if not QueuePublisherRunner(
        PublisherConfig.from_runtime(runtime, resolve_media_url=False)
    ).process_one_ready_item(
        run_dir=run_dir,
        on_publish_started=mark_publishing,
        on_publish_confirmed=mark_published,
        direct_youtube=(
            run.get("slot_key", "").startswith("platform-adhoc-")
            and run.get("platforms") == ["youtube"]
        ),
    ):
        raise RuntimeError(f"ClipPublisher did not publish the slot's queue item: {run_dir.name}")
    update_clip_run(run_id, status="success", stage="complete", queue_run_dir=str(run_dir))


def _run_youtube_replay(run: dict, runtime: Runtime) -> None:
    from clippublisher.config import AppConfig
    from clippublisher.youtube_replay import YouTubeReplay

    config = AppConfig.from_runtime(runtime, resolve_media_url=False)
    local_now = datetime.now(ZoneInfo(config.timezone_name))
    replay = YouTubeReplay(config)
    if replay.is_unassigned_slot(local_now, run["slot_at"]):
        update_clip_run(
            run["run_id"], status="skipped", stage="complete",
            error="No eligible clip was assigned to this YouTube replay slot.",
        )
        return
    def mark_publishing() -> None:
        update_clip_run(run["run_id"], status="publishing", stage="publisher")

    def mark_published() -> None:
        update_clip_run(run["run_id"], stage="publisher_confirmed")

    if replay.process_due(
        local_now,
        scheduled_slot=run["slot_at"],
        on_upload_started=mark_publishing,
        on_upload_confirmed=mark_published,
    ):
        update_clip_run(run["run_id"], status="success", stage="complete")
    else:
        current = get_clip_run(run["run_id"])
        if current and current.get("stage") == "publisher_confirmed":
            raise RuntimeError("YouTube upload succeeded but post-publish processing failed.")
        status = "publish_uncertain" if current and current["status"] == "publishing" else "failed"
        update_clip_run(
            run["run_id"],
            status=status,
            stage="publisher",
            error="The scheduled YouTube replay could not be uploaded; no automatic retry is allowed.",
        )
        raise RuntimeError("The scheduled YouTube replay was not uploaded; inspect the replay plan and logs.")
