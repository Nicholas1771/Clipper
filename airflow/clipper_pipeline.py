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


def _source_clip(run: dict, runtime: Runtime) -> Path | None:
    run_id = run["run_id"]
    if run["platform"] == "instagram":
        from clippublisher.config import AppConfig as PublisherConfig
        from clippublisher.media_storage import validate_instagram_media

        validate_instagram_media(PublisherConfig.from_runtime(runtime, resolve_media_url=False))
    queue_dir = runtime.queue_dir
    run_dir_raw = run.get("queue_run_dir")
    run_dir = Path(run_dir_raw).resolve() if run_dir_raw else None
    if run_dir is not None and queue_dir.resolve() not in run_dir.parents:
        raise RuntimeError("Stored queue run directory is outside this account's queue.")

    if run_dir is None:
        from clipsourcer.config import AppConfig as SourcerConfig
        from clipsourcer.service import ClipSourcerService

        outcome = ClipSourcerService(SourcerConfig.from_runtime(runtime)).run_once()
        if outcome.status != "sourced" or outcome.result is None:
            stage = "skipped" if outcome.status in {"source_skipped", "skipped"} else "failed"
            reason = outcome.reason or f"Sourcing ended with status {outcome.status}."
            update_clip_run(run_id, stage=stage, error=reason)
            if stage == "failed":
                raise RuntimeError(reason)
            return None
        # The manifest is saved as <queue item>/source/<name>.json.
        run_dir = outcome.result.manifest_path.parent.parent.resolve()
        if queue_dir.resolve() not in run_dir.parents:
            raise RuntimeError("Sourcer produced a run directory outside its configured queue.")
    update_clip_run(run_id, stage="ai", queue_run_dir=str(run_dir))
    return run_dir


def _ai_clip(run: dict, runtime: Runtime, run_dir: Path) -> None:
    from clipai.config import AppConfig as AIConfig
    from clipai.service import ClipAIService

    if not ClipAIService(AIConfig.from_runtime(runtime)).process_once(run_dir):
        raise RuntimeError(f"ClipAI did not process the slot's queue item: {run_dir.name}")
    update_clip_run(run["run_id"], stage="editor", queue_run_dir=str(run_dir))


def _edit_clip(run: dict, runtime: Runtime, run_dir: Path) -> None:
    from clipeditor.service import ClipEditorService

    if not ClipEditorService(_editor_config(run, runtime)).process_once(run_dir):
        raise RuntimeError(f"ClipEditor did not process the slot's queue item: {run_dir.name}")


def _editor_config(run: dict, runtime: Runtime):
    from clipeditor.config import AppConfig as EditorConfig

    config = EditorConfig.from_runtime(runtime)
    youtube_name = runtime.account["youtube_account_name"]
    if run["platform"] == "youtube" and youtube_name:
        config = replace(config, watermark_text=youtube_name)
    return config


def _publish_clip(run: dict, runtime: Runtime, run_dir: Path, owner: str) -> None:
    run_id = run["run_id"]
    from clippublisher.config import AppConfig as PublisherConfig
    from clippublisher.runner import QueuePublisherRunner
    from common.run_store import begin_publish, confirm_publish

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
            and run.get("platform") == "youtube"
        ),
    ):
        raise RuntimeError(f"ClipPublisher did not publish the slot's queue item: {run_dir.name}")
    update_clip_run(run_id, stage="published", queue_run_dir=str(run_dir))


def _run_youtube_replay(run: dict, runtime: Runtime) -> None:
    from clippublisher.config import AppConfig
    from clippublisher.youtube_replay import YouTubeReplay
    from common.creators import config_for_run

    config = AppConfig.from_runtime(runtime, resolve_media_url=False)
    if run.get("queue_run_dir") and getattr(config, "creators", None):
        config = config_for_run(config, Path(run["queue_run_dir"]))
    local_now = datetime.now(ZoneInfo(config.timezone_name))
    replay = YouTubeReplay(config)
    if not run["source_clip_id"] or not run["queue_run_dir"]:
        update_clip_run(
            run["run_id"], stage="skipped",
            error="No eligible clip was assigned to this YouTube replay slot.",
        )
        return
    def mark_publishing(clip_id: str) -> None:
        update_clip_run(run["run_id"], stage="publishing", source_clip_id=clip_id)

    def mark_published() -> None:
        update_clip_run(run["run_id"], stage="published")

    if replay.process_due(
        local_now,
        run,
        on_upload_started=mark_publishing,
        on_upload_confirmed=mark_published,
    ):
        update_clip_run(run["run_id"], stage="published")
    else:
        current = get_clip_run(run["run_id"])
        if current and current["stage"] == "published":
            raise RuntimeError("YouTube upload succeeded but post-publish processing failed.")
        stage = "publish_uncertain" if current and current["stage"] == "publishing" else "failed"
        update_clip_run(
            run["run_id"],
            stage=stage,
            error="The scheduled YouTube replay could not be uploaded; no automatic retry is allowed.",
        )
        raise RuntimeError("The scheduled YouTube replay was not uploaded; inspect the logs.")
