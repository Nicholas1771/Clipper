from __future__ import annotations

from common.creators import config_for_run, read_creator

import json
import logging
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from clippublisher.config import AppConfig
from clippublisher.models import QueueItem
from common.alerts import render_alert_html, send_email_alert
from clippublisher.instagram_client import publish_to_instagram
from clippublisher.media_storage import validate_instagram_media
from clippublisher.queue import claim_item, discover_queue_items, is_item_ready, update_scheduler_publish_state
from clippublisher.youtube_client import is_configured as youtube_is_configured, publish_to_youtube
from common.job import current_account, current_job
from common.platforms import INSTAGRAM, PLATFORM_LABELS, YOUTUBE, read_slot_platforms
from clippublisher.token_manager import InstagramTokenError, resolve_publish_access_token
from common.reporting import publish_usage_details, read_run_reporting, record_post
from common.gemini_usage import gemini_usage


logger = logging.getLogger(__name__)

INSTAGRAM_TOP = "instagram_top"


def load_json(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def next_run_text(queue_dir: Path, tz_name: str, *, replay: bool = False) -> str:
    now = datetime.now(ZoneInfo(tz_name))
    try:
        from clipper_state import get_clip_run, get_next_scheduled_slot

        account, run_id = current_job().account_id, current_job().run_id
        if not account or not run_id:
            raise RuntimeError("The Airflow account and run ID are required to read the schedule.")
        run = get_clip_run(run_id)
        if run is None or run["account_id"] != account:
            raise RuntimeError("The Airflow run does not belong to the selected account.")
        platforms = run["platforms"]
        if not isinstance(platforms, list) or len(platforms) != 1 or platforms[0] not in {"instagram", "youtube"}:
            raise RuntimeError("The Airflow run must belong to exactly one platform.")
        platform = platforms[0]
        if replay and platform != "youtube":
            raise RuntimeError("A YouTube replay must belong to the YouTube platform.")
        next_slot = get_next_scheduled_slot(account, now, platform=platform)
    except Exception:
        logger.exception("Could not read the next PostgreSQL slot for the success alert.")
        return "unavailable (could not read the Airflow schedule)"
    if next_slot is None:
        return "none left today"
    return next_slot.astimezone(ZoneInfo(tz_name)).strftime("%Y-%m-%d %H:%M:%S")


def original_title(manifest_path: Path, fallback: str = "") -> str:
    manifest = load_json(manifest_path)
    if isinstance(manifest, dict):
        text = str(manifest.get("text") or "").strip()
        if text:
            return text
    return fallback


def alert_details(config: AppConfig, item: Any) -> str:
    return (
        f"Creator: {read_creator(item.run_dir).get('display_name') or getattr(config, 'streamer_hashtag', '') or 'unknown (legacy item)'}\n"
        f"Author: @{item.author_handle}\n"
        f"Next scheduled run: {next_run_text(config.queue_dir, config.timezone_name)}\n"
        f"{publish_usage_details(config.queue_dir, item.run_dir)}"
    )


def posted_alert_details(config: AppConfig, item: QueueItem, *, replay: bool = False) -> str:
    manifest = load_json(item.manifest_path)
    manifest = manifest if isinstance(manifest, dict) else {}
    engagement = manifest.get("engagement") or {}
    views = engagement.get("plays") if isinstance(engagement, dict) else None
    views_text = f"{views:,}" if isinstance(views, int) and not isinstance(views, bool) and views >= 0 else "unknown"
    age_text = "unknown"
    created_at = manifest.get("created_at")
    if created_at:
        try:
            created = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
            if created.tzinfo is None:
                raise ValueError("source timestamp has no timezone")
            hours = (datetime.now(timezone.utc) - created).total_seconds() / 3600
            if hours < 0:
                raise ValueError("source timestamp is in the future")
            age_text = f"{hours:.1f} hours"
        except ValueError as error:
            logger.warning("Could not calculate TikTok age for %s: %s", item.clip_id, error)
    if views_text == "unknown" or age_text == "unknown":
        logger.warning("Source views or age are unavailable for success alert %s.", item.clip_id)

    author = str(manifest.get("author_handle") or item.author_handle).lstrip("@")
    usage = publish_usage_details(config.queue_dir, item.run_dir, replay=replay, compact=True)
    lines = usage.splitlines()
    search = next((line for line in lines if line.startswith("Search requests: ")), "Search requests: unknown")
    cache = next((line.partition(": ")[2] for line in lines if line.startswith("Search cache count: ")), "unknown")
    try:
        metadata = read_run_reporting(item.run_dir)
        run_id = metadata.get("run_id") or f"clip:{item.run_dir.name}"
        ai = gemini_usage(config.queue_dir, run_id=run_id)
        ai_count = str(len(ai.rows)) if ai.rows else "unknown (no recorded usage)"
    except Exception:
        logger.exception("Could not read AI usage for success alert %s.", item.clip_id)
        ai_count = "unknown (usage journal could not be read)"
    return (
        f"Info\n"
        f"Creator: {read_creator(item.run_dir).get('display_name') or getattr(config, 'streamer_hashtag', '') or 'unknown (legacy item)'}\n"
        f"Cached Clip Count: {cache}\n"
        f"Next scheduled run: {next_run_text(config.queue_dir, config.timezone_name, replay=replay)}\n\n"
        f"Source\n"
        f"Clip ID: {item.clip_id}\n"
        f"Author: @{author}\n"
        f"Link: {manifest.get('url') or 'unknown'}\n"
        f"Views: {views_text}\n"
        f"Age: {age_text}\n"
        f"Caption: {str(manifest.get('text') or '').strip() or 'unavailable'}\n\n"
        f"Usage\n"
        f"{search}\n"
        f"AI requests: {ai_count}\n"
    )


def posted_alert_html(body: str) -> str:
    return render_alert_html(body)


def alert_subject(config: AppConfig, clip_id: str, outcome: str) -> str:
    from common.run_state_store import load_stage_state
    state = load_stage_state(current_account(), "scheduler", "scheduler")
    position = ""
    if isinstance(state, dict):
        slot_index = state.get("slot_index")
        total = state.get("total_slots") or len(state.get("slots") or [])
        if isinstance(slot_index, int) and slot_index >= 0 and total:
            position = f" [{slot_index + 1}/{total}]"
    return f"{outcome}{position}" if outcome == "Success" else f"{outcome}{position} - {clip_id}"


def send_posted_alert(*, clip_id: str, author_handle: str, platform: str = INSTAGRAM, publish_result: dict[str, Any] | None = None, details: str = "", title: str = "", subject: str | None = None) -> None:
    result = publish_result if isinstance(publish_result, dict) else {}
    subject = subject or "Success"
    if platform == YOUTUBE:
        line = f"YouTube video: {result.get('url') or result.get('id') or 'unknown'}"
    else:
        line = f"Instagram publish id: {result.get('id') or 'unknown'}"
    if details.startswith("Info\n"):
        body = details.replace("\n\nSource\n", f"\n{line}\n\nSource\n", 1)
    else:
        body = f"Info\n{line}\n{details or f'Clip ID: {clip_id}' + chr(10) + f'Author: @{author_handle}' + chr(10)}"
    if title:
        body += f"\nCaption: {title}\n"
    send_email_alert(
        app_name="ClipPublisher", subject=subject, body=body,
        html_body=posted_alert_html(body), platform=PLATFORM_LABELS.get(platform, platform),
    )


class QueuePublisherRunner:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._base_config = config

    def _shared_slot_platforms(self) -> list[str]:
        platforms = read_slot_platforms(self.config.queue_dir)
        if self.config.youtube_selection_mode == INSTAGRAM_TOP and YOUTUBE in platforms:
            # YouTube is fed only by the separate replay plan in this mode, never by the shared queue.
            logger.info("Ranked YouTube sourcing: the shared queue item will not be uploaded to YouTube.")
            platforms = [platform for platform in platforms if platform != YOUTUBE]
        return platforms

    def _archive_completed_item(self, run_dir: Path) -> Path:
        archive_dir = self.config.queue_dir / "Archive"
        archive_dir.mkdir(parents=True, exist_ok=True)
        destination = archive_dir / run_dir.name
        suffix = 1
        while destination.exists():
            destination = archive_dir / f"{run_dir.name}_{suffix}"
            suffix += 1
        try:
            run_dir.rename(destination)
        except (PermissionError, OSError):
            shutil.move(str(run_dir), str(destination))
        logger.info("Archived published clip %s to %s.", run_dir.name, destination)
        return destination

    def _quarantine_failed_item(self, claimed: Any, error: Exception) -> None:
        """A publish is attempted exactly once: park the failed item so it is never retried."""
        run_dir = claimed.run_dir
        try:
            from common.run_state_store import save_stage_state
            save_stage_state(current_account(), run_dir.name, "publisher", "error", {
                "phase": "failed",
                "error": str(error),
                "updated_at": datetime.now(ZoneInfo(self.config.timezone_name)).isoformat(),
            })
            archive_dir = self.config.queue_dir / "Archive"
            archive_dir.mkdir(parents=True, exist_ok=True)
            destination = archive_dir / f"{run_dir.name}_failed"
            suffix = 1
            while destination.exists():
                destination = archive_dir / f"{run_dir.name}_failed_{suffix}"
                suffix += 1
            shutil.move(str(run_dir), str(destination))
            logger.error("Publish failed once for %s; moved to %s and will not be retried.", run_dir.name, destination)
        except Exception:
            logger.exception("Could not quarantine failed publish item %s.", run_dir.name)

    def _publish_claimed(
        self, claimed: Any, platforms: list[str], instagram_access_token: str, *,
        on_publish_started: Callable[[], None] | None = None,
        on_publish_confirmed: Callable[[], None] | None = None,
    ) -> None:
        try:
            self._publish_claimed_item(
                claimed, platforms, instagram_access_token,
                on_publish_started=on_publish_started, on_publish_confirmed=on_publish_confirmed,
            )
        except InstagramTokenError:
            self._release_claim_after_auth_failure(claimed)
            raise
        except Exception:
            update_scheduler_publish_state(self.config, "publish_failed")
            raise
        update_scheduler_publish_state(self.config, "published")

    def _release_claim_after_auth_failure(self, claimed: Any) -> None:
        from common.run_state_store import load_queue_state, save_queue_state, save_stage_state
        account = current_account()
        queue_state = load_queue_state(account, claimed.run_dir.name)
        queue_state.update({"phase": "edited", "updated_at": time.time()})
        save_queue_state(account, claimed.run_dir.name, "edited", queue_state)
        save_stage_state(account, claimed.run_dir.name, "publisher", "blocked_invalid_token", {
            "phase": "edited",
            "status": "blocked_invalid_token",
            "updated_at": datetime.now(ZoneInfo(self.config.timezone_name)).isoformat(),
            "run_dir": claimed.run_dir.name,
            "clip_id": claimed.clip_id,
        })

        from common.run_state_store import load_stage_state, save_stage_state
        scheduler_state = load_stage_state(account, "scheduler", "scheduler")
        if isinstance(scheduler_state, dict):
            scheduler_state.update({
                "phase": "edited",
                "next_stage": "publish",
                "updated_at": datetime.now(ZoneInfo(self.config.timezone_name)).isoformat(),
            })
            save_stage_state(account, "scheduler", "scheduler", "edited", scheduler_state)

    def _publish_claimed_item(
        self, claimed: Any, platforms: list[str], instagram_access_token: str, *,
        on_publish_started: Callable[[], None] | None = None,
        on_publish_confirmed: Callable[[], None] | None = None,
    ) -> None:
        """Attempt each assigned platform once, independently. Raises only if every attempted platform failed."""
        self.config = config_for_run(self._base_config, claimed.run_dir)
        creator_name = str(read_creator(claimed.run_dir).get("display_name") or "")
        metadata = read_run_reporting(claimed.run_dir)
        from common.run_state_store import load_stage_state
        state = load_stage_state(current_account(), "scheduler", "scheduler")
        scheduled_for = metadata.get("scheduled_for") or state.get("scheduled_for") or datetime.now(ZoneInfo(self.config.timezone_name)).isoformat()
        results: dict[str, Any] = {}
        published_at: dict[str, str] = {}
        failures: dict[str, Exception] = {}
        skipped: list[str] = []
        for platform in platforms:
            try:
                if platform == INSTAGRAM:
                    callbacks = {}
                    if on_publish_started is not None:
                        callbacks["on_publish_started"] = on_publish_started
                    if on_publish_confirmed is not None:
                        callbacks["on_publish_confirmed"] = on_publish_confirmed
                    results[platform] = publish_to_instagram(
                        self.config, claimed, access_token=instagram_access_token, **callbacks
                    )
                elif platform == YOUTUBE:
                    if not youtube_is_configured(self.config):
                        logger.warning("YouTube is assigned to %s but not configured (credentials or token file missing); skipping.", claimed.run_dir.name)
                        skipped.append(platform)
                        record_post(self.config.queue_dir, scheduled_for, [platform], "skipped", "YouTube is not configured", creator=creator_name)
                        continue
                    callbacks = {}
                    if on_publish_started is not None:
                        callbacks["on_upload_started"] = on_publish_started
                    if on_publish_confirmed is not None:
                        callbacks["on_upload_confirmed"] = on_publish_confirmed
                    results[platform] = publish_to_youtube(self.config, claimed, **callbacks)
                else:
                    continue
                published_at[platform] = datetime.now(ZoneInfo(self.config.timezone_name)).isoformat()
                record_post(self.config.queue_dir, scheduled_for, [platform], "published", claimed.clip_id, creator=creator_name)
                logger.info("%s publish response for %s: %s", PLATFORM_LABELS.get(platform, platform), claimed.run_dir.name, results[platform])
            except Exception as error:
                if isinstance(error, InstagramTokenError):
                    raise
                failures[platform] = error
                logger.exception("%s publish failed for %s: %s", PLATFORM_LABELS.get(platform, platform), claimed.run_dir.name, error)
                record_post(self.config.queue_dir, scheduled_for, [platform], "failed", str(error), creator=creator_name)

        if not results:
            no_publish_error = next(iter(failures.values()), RuntimeError("No assigned platform completed a publish."))
            manifest = load_json(claimed.manifest_path)
            manifest = manifest if isinstance(manifest, dict) else {}
            failure_lines = [
                "Publish Failure",
                f"Stage: ClipPublisher",
                f"Scheduled for: {scheduled_for}",
                f"Platforms: {', '.join(PLATFORM_LABELS.get(name, name) for name in platforms)}",
                f"Creator: {creator_name or 'unknown'}",
                "",
                "Source",
                f"Clip ID: {claimed.clip_id}",
                f"Author: @{claimed.author_handle}",
                f"Link: {manifest.get('url') or 'unknown'}",
                "",
                "Error",
                f"Type: {type(no_publish_error).__name__}",
            ]
            failure_lines.extend(
                f"{PLATFORM_LABELS.get(name, name)}: {error}"
                for name, error in failures.items()
            )
            failure_lines.extend(
                f"{PLATFORM_LABELS.get(name, name)}: publish skipped because it is not configured"
                for name in skipped
            )
            if not failures and not skipped:
                failure_lines.append(f"Details: {no_publish_error}")
            failure_body = "\n".join(failure_lines) + "\n"
            email_platform = PLATFORM_LABELS.get(platforms[0], platforms[0]) if len(platforms) == 1 else ""
            send_email_alert(
                app_name="ClipPublisher",
                subject=alert_subject(self.config, claimed.clip_id, "Fail"),
                body=failure_body,
                html_body=render_alert_html(failure_body, section_titles={"Publish Failure", "Error"}),
                platform=email_platform,
            )
            setattr(no_publish_error, "_clipper_alert_sent", True)
            self._quarantine_failed_item(claimed, no_publish_error)
            raise no_publish_error

        from common.run_state_store import save_stage_state
        account = current_account()
        save_stage_state(account, claimed.run_dir.name, "publisher",
                         "partial" if failures else "success" if results else "skipped", {
            "phase": "published",
            "result": results.get(INSTAGRAM) if len(results) == 1 and INSTAGRAM in results else results,
            "errors": {name: str(error) for name, error in failures.items()},
            "skipped": skipped,
            "published_at": published_at,
            "updated_at": datetime.now(ZoneInfo(self.config.timezone_name)).isoformat(),
        })
        for platform, result in results.items():
            try:
                send_posted_alert(
                    clip_id=claimed.clip_id,
                    author_handle=claimed.author_handle,
                    platform=platform,
                    publish_result=result,
                    details=posted_alert_details(self.config, claimed),
                    subject=alert_subject(self.config, claimed.clip_id, "Success"),
                )
            except Exception:
                logger.exception("Could not send %s success alert for %s.", platform, claimed.clip_id)
        self._archive_completed_item(claimed.run_dir)

    def process_one_ready_item(
        self,
        *,
        run_dir: Path | None = None,
        on_publish_started: Callable[[str], None] | None = None,
        on_publish_confirmed: Callable[[str], None] | None = None,
        direct_youtube: bool = False,
    ) -> bool:
        if on_publish_started is None or on_publish_confirmed is None:
            raise RuntimeError("Clip publishing requires Airflow-owned PostgreSQL publish tracking.")
        if direct_youtube and run_dir is None:
            raise ValueError("A direct YouTube publish requires a specific item.")
        ready_items = []
        for item in discover_queue_items(self.config):
            if run_dir is not None and item.run_dir.resolve() != run_dir.resolve():
                continue
            if is_item_ready(item.run_dir, self.config.ready_stability_seconds):
                ready_items.append(item)

        if not ready_items:
            logger.info("No ready queue item found.")
            return False

        item = ready_items[0]
        publish_config = config_for_run(self._base_config, item.run_dir)
        # Capture the slot's platforms before publishing updates its scheduler state.
        if direct_youtube:
            platforms = read_slot_platforms(self.config.queue_dir)
            if platforms != [YOUTUBE]:
                raise ValueError("A direct YouTube publish requires a YouTube-only slot.")
        else:
            platforms = self._shared_slot_platforms()
        if len(platforms) != 1:
            raise ValueError("Airflow publication tracking requires exactly one platform.")
        if INSTAGRAM in platforms:
            validate_instagram_media(publish_config)
        instagram_access_token = resolve_publish_access_token(publish_config) if INSTAGRAM in platforms else ""
        claimed = claim_item(self.config, item)
        logger.info("Claimed ready queue item %s for publishing to %s.", claimed.run_dir.name, ", ".join(platforms))
        self._publish_claimed(
            claimed, platforms, instagram_access_token,
            on_publish_started=lambda: on_publish_started(claimed.clip_id),
            on_publish_confirmed=lambda: on_publish_confirmed(claimed.clip_id),
        )
        return True
