from __future__ import annotations

import logging
import math
import re
import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import requests

from clippublisher.config import AppConfig
from clippublisher.models import QueueItem
from clippublisher.queue import build_queue_item
from clippublisher.runner import original_title
from clippublisher.token_manager import resolve_publish_access_token
from clippublisher.youtube_client import (
    YouTubePolicyError,
    YouTubeScreeningError,
    is_configured as youtube_is_configured,
    publish_to_youtube,
    screen_youtube_content,
)
from common.alerts import send_failure_alert
from common import run_store
from common.creators import active_creator_name
from common.platforms import INSTAGRAM, YOUTUBE
from common.reporting import publish_usage_details

logger = logging.getLogger(__name__)

# v20.0 (used by the publish path) sunsets 2026-09-24 and lacks the unified "views" media metric (v22.0+).
GRAPH_API_VERSION = "v24.0"
INSIGHTS_URL = "https://graph.facebook.com/{version}/{media_id}/insights"
SCAN_DIRS = ("Archive", "processing")
# Meta error codes that are worth retrying later (throttling / temporary service issues).
TRANSIENT_GRAPH_CODES = {1, 2, 4, 17, 32, 341, 613, 80001, 80002}


class TransientInsightsError(RuntimeError):
    """Views could not be fetched for this candidate during the current ranking pass."""


class UnavailableInsightsError(RuntimeError):
    """Meta definitively has no views for this media; the candidate cannot be ranked."""


@dataclass(frozen=True)
class Candidate:
    clip_id: str
    media_id: str
    run_dir: Path
    published_at: datetime
    creator_id: str
    creator_name: str
    flow_name: str


def _require_aware(value: datetime, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")


def fetch_instagram_views(
    media_id: str, access_token: str, api_version: str, *, timeout: tuple[int, int] = (10, 60),
) -> int:
    url = INSIGHTS_URL.format(version=api_version, media_id=media_id)
    try:
        response = requests.get(url, params={"metric": "views", "access_token": access_token}, timeout=timeout)
    except requests.RequestException as error:
        raise TransientInsightsError(f"network error fetching views for media {media_id}") from error
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if response.status_code >= 400:
        error = payload.get("error") if isinstance(payload, dict) and isinstance(payload.get("error"), dict) else {}
        code = error.get("code")
        message = f"HTTP {response.status_code} for media {media_id}: code={code} {error.get('message') or response.text[:300]}"
        if response.status_code >= 500 or response.status_code == 429 or code in TRANSIENT_GRAPH_CODES or error.get("is_transient"):
            raise TransientInsightsError(message)
        if code in {10, 190, 200, 294} or response.status_code in {401, 403}:
            raise TransientInsightsError(f"access token rejected ({message}); fix the token, prepare will retry")
        raise UnavailableInsightsError(message)
    if not isinstance(payload, dict):
        raise TransientInsightsError(f"non-JSON insights response for media {media_id}: {response.text[:300]}")
    for metric in payload.get("data") or []:
        if not isinstance(metric, dict) or metric.get("name") != "views":
            continue
        values = metric.get("values")
        value = values[0].get("value") if isinstance(values, list) and values and isinstance(values[0], dict) else None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            break
        return value
    raise TransientInsightsError(f"insights response for media {media_id} has no 'views' value: {payload}")


class YouTubeReplay:
    """Replays recent Instagram clips to YouTube, preferring newer days and higher views.

    Each replay slot is a run row; the clip to repost is written onto it.
    """

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.account = config.replay_profile
        version = config.instagram_insights_api_version
        if not re.fullmatch(r"v\d+\.0", version) or int(version[1:-2]) < 23:
            raise ValueError("app_settings.instagram_insights_api_version must be v23.0 or newer (for example v24.0).")
        self.insights_api_version = version
        if not 0 <= config.youtube_start_hour < config.youtube_end_hour <= 24:
            raise ValueError("YouTube replay requires 0 <= start hour < end hour <= 24.")
        self.tz = ZoneInfo(config.timezone_name)

    # ----- candidate discovery -------------------------------------------------

    def _published_runs(self) -> list[tuple[Path, dict[str, Any]]]:
        records: list[tuple[Path, dict[str, Any]]] = []
        runs = run_store.folder_runs(self.account)
        bases = [
            self.config.queue_dir / folder
            for folder in SCAN_DIRS
        ] + [
            path
            for folder in SCAN_DIRS
            for path in self.config.queue_dir.glob(f"*/{folder}")
        ]
        for base in bases:
            if not base.is_dir():
                continue
            for run_dir in sorted(
                (path for path in base.rglob("*") if path.is_dir() and path.name in runs),
                key=lambda path: str(path),
            ):
                run = runs.get(run_dir.name)
                if run and run["stage"] == "published":
                    records.append((run_dir, run))
        return records

    def _alert_policy_rejection(self, item: QueueItem, error: YouTubePolicyError, action: str) -> None:
        run = run_store.run_for_folder(item.run_dir)
        creator = str(run["creator_name"] or "") if run else ""
        active_creator_name.set(creator)
        summary = " ".join(str(error).split())
        if len(summary) > 500:
            summary = summary[:497] + "..."
        try:
            send_failure_alert(
                app_name="ClipPublisher",
                error=YouTubePolicyError(summary),
                context="YouTube clip rejected by AI policy screening (not uploaded)",
                clip_id=item.clip_id,
                details=f"Creator: {creator or 'unknown'}\nAuthor: @{item.author_handle}\n{action}\n",
                title=original_title(item.manifest_path, item.caption),
                subject=f"Rejected - {item.clip_id}",
                platform="YouTube",
            )
        except Exception:
            logger.exception("YouTube rejection alert could not be sent for %s.", item.clip_id)

    def _collect(self, source_dates: set[date], skip_ids: set[str]) -> list[tuple[Candidate, QueueItem]]:
        found = 0
        ready: list[tuple[Candidate, QueueItem]] = []
        creators = {creator.name for creator in self.config.creators if creator.youtube_posts_per_day > 0}
        for run_dir, run in self._published_runs():
            if self.config.creators and run["creator_id"] not in creators:
                continue
            media_id = str(run["post_id"] or "") if run["platform"] == INSTAGRAM else ""
            published_at = run["published_at"]
            if not media_id or published_at is None:
                continue
            published_at = published_at.astimezone(self.tz)
            if published_at.date() not in source_dates:
                continue
            found += 1
            item = build_queue_item(run_dir, use_ai_summary=True)
            clip_id = str(run["source_clip_id"] or (item.clip_id if item else run_dir.name))
            if clip_id in skip_ids:
                logger.info("YouTube replay: %s (%s) is already on YouTube or taken; excluded.", clip_id, run_dir.name)
            elif item is None:
                logger.error("YouTube replay: %s (%s) has no local source manifest/editor video; excluded.", clip_id, run_dir)
            else:
                if not item.youtube_description:
                    logger.warning("YouTube replay: %s has no stored YouTube metadata; its title would fall back to the Instagram text.", clip_id)
                ready.append((
                    Candidate(
                        clip_id, media_id, run_dir, published_at, run["creator_id"], run["creator_name"],
                        run.get("flow_name") or "",
                    ), item,
                ))
        logger.info(
            "YouTube replay: found %s successful Instagram post(s) from %s through %s in %s; %s eligible for an Insights views request.",
            found, min(source_dates) if source_dates else "no days", max(source_dates) if source_dates else "no days",
            self.config.queue_dir, len(ready),
        )
        return ready

    # ----- ranking -------------------------------------------------

    def fetch_views(self, media_id: str, access_token: str) -> int:
        return fetch_instagram_views(media_id, access_token, self.insights_api_version)

    def _rank(
        self, local_now: datetime, count: int, *, skip_ids: set[str], creator_id: str = "",
        flow_name: str = "",
        notify_rejections: bool = False,
    ) -> list[dict[str, Any]] | None:
        """Up to `count` clips to repost, approved by the policy screen. None = cannot rank yet; retry later."""
        yesterday = local_now.date() - timedelta(days=1)
        used = run_store.used_youtube_runs(self.account)
        raw_source_days = getattr(self.config, "youtube_source_days", 7)
        source_days = raw_source_days if isinstance(raw_source_days, int) and not isinstance(raw_source_days, bool) else 7
        if creator_id:
            creator = next((
                item for item in self.config.creators
                if item.name == creator_id and (not flow_name or item.flow_name == flow_name)
            ), None)
            if creator is not None and isinstance(
                getattr(creator, "youtube_source_days", None), int,
            ):
                source_days = creator.youtube_source_days
        source_dates = {
            yesterday - timedelta(days=offset)
            for offset in range(max(1, source_days))
        }
        candidates = self._collect(source_dates, skip_ids | {run["source_clip_id"] for run in used})
        if creator_id:
            candidates = [(candidate, item) for candidate, item in candidates if candidate.creator_id == creator_id]
        if flow_name:
            candidates = [(candidate, item) for candidate, item in candidates
                          if not candidate.flow_name or candidate.flow_name == flow_name]
        ranked: list[dict[str, Any]] = []
        if candidates:
            try:
                access_token = resolve_publish_access_token(self.config)
            except Exception as error:
                logger.error("YouTube replay: could not resolve the Instagram access token (%s); will retry.", error)
                return None
            candidates_by_date: dict[date, list[tuple[Candidate, QueueItem]]] = {}
            for candidate, item in candidates:
                candidates_by_date.setdefault(candidate.published_at.date(), []).append((candidate, item))

            priority_rank = 0
            screening_unavailable = False
            for source_date in sorted(candidates_by_date, reverse=True):
                best: dict[str, tuple[dict[str, Any], QueueItem]] = {}
                transient_views_error: TransientInsightsError | None = None
                for candidate, item in candidates_by_date[source_date]:
                    try:
                        views = self.fetch_views(candidate.media_id, access_token)
                    except TransientInsightsError as error:
                        transient_views_error = error
                        logger.warning(
                            "YouTube replay: views unavailable for %s (%s); checking the remaining candidates for %s. %s",
                            candidate.clip_id, candidate.media_id, source_date, error,
                        )
                        continue
                    except UnavailableInsightsError as error:
                        logger.warning(
                            "YouTube replay: views unavailable for %s (%s); checking the remaining candidates. %s",
                            candidate.clip_id, candidate.media_id, error,
                        )
                        continue
                    logger.info("Instagram views: clip_id=%s media_id=%s views=%s", candidate.clip_id, candidate.media_id, views)
                    row = {
                        "clip_id": candidate.clip_id,
                        "media_id": candidate.media_id,
                        "queue_run_dir": str(candidate.run_dir),
                        "creator_id": candidate.creator_id,
                        "creator_name": candidate.creator_name,
                        "views": views,
                        "instagram_published_at": candidate.published_at.isoformat(),
                    }
                    current = best.get(candidate.clip_id)
                    if current is None or self._rank_key(row) < self._rank_key(current[0]):
                        best[candidate.clip_id] = (row, item)

                if transient_views_error is not None:
                    logger.error(
                        "YouTube replay: cannot rank all candidates from %s; nothing assigned and will retry. %s",
                        source_date, transient_views_error,
                    )
                    return None

                for row, item in sorted(best.values(), key=lambda candidate: self._rank_key(candidate[0])):
                    priority_rank += 1
                    row["rank"] = priority_rank
                    try:
                        screen_youtube_content(self.config, item)
                    except YouTubePolicyError as error:
                        logger.warning(
                            "YouTube replay: %s (%s) excluded by AI policy review; checking the next-ranked clip. %s",
                            row["clip_id"], item.run_dir.name, error,
                        )
                        if notify_rejections:
                            self._alert_policy_rejection(
                                item, error, "Excluded from selection; the next-ranked eligible clip will be considered.",
                            )
                    except YouTubeScreeningError as error:
                        screening_unavailable = True
                        logger.error(
                            "YouTube replay: screening unavailable for %s; checking the next-ranked clip. %s",
                            row["clip_id"], error,
                        )
                    else:
                        ranked.append(row)
                if self.config.creators and not creator_id:
                    available_quota = sum(
                        min(
                            sum(row["creator_id"] == creator.name for row in ranked),
                            math.ceil(max(0.0, creator.youtube_posts_per_day)),
                        )
                        for creator in self.config.creators
                    )
                else:
                    available_quota = len(ranked)
                if available_quota >= count:
                    break
            if screening_unavailable and not ranked:
                logger.error("YouTube replay: no candidate could be approved; nothing assigned and will retry.")
                return None

        if self.config.creators and not creator_id:
            selected = []
            for creator in self.config.creators:
                selected.extend(
                    [row for row in ranked if row["creator_id"] == creator.name]
                    [:math.ceil(creator.youtube_posts_per_day)]
                )
            random.SystemRandom().shuffle(selected)
            return selected[:count]
        return ranked[:count]

    @staticmethod
    def _rank_key(row: dict[str, Any]) -> tuple:
        return (-int(row["views"]), str(row["instagram_published_at"]), str(row["clip_id"]), str(row["media_id"]))

    @staticmethod
    def _source_dates(used: list[dict[str, Any]], yesterday: date) -> set[date]:
        published_dates = [
            date.fromisoformat(run["local_date"]) for run in used
            if run["kind"] == "youtube_replay" and run["stage"] == "published"
        ]
        # The day of the last upload is included: its Instagram posts were published after that upload was planned.
        # Clips already used are excluded later.
        current = max(published_dates) if published_dates else yesterday
        dates = set()
        while current <= yesterday:
            dates.add(current)
            current += timedelta(days=1)
        return dates

    # ----- public API -------------------------------------------------

    def prepare(self, now: datetime) -> bool:
        """Give today's open replay slots their clips. True = done; False = retry later."""
        _require_aware(now, "now")
        local_now = now.astimezone(self.tz)
        today = local_now.date()
        runs = run_store.replay_runs(self.account, today)
        open_runs = [run for run in runs if run["stage"] in {"pending", "queued"} and not run["source_clip_id"]]
        if not open_runs:
            logger.info("YouTube replay slots for %s need no clips.", today)
            return True
        quota = self.config.youtube_posts_per_day
        if not math.isfinite(quota) or quota <= 0:
            raise ValueError("YouTube replay slots require a positive, finite daily quota.")
        if any(not run["creator_id"] for run in open_runs):
            picks = self._rank(
                local_now, min(len(open_runs), math.ceil(quota)),
                skip_ids={run["source_clip_id"] for run in runs if run["source_clip_id"]},
                notify_rejections=True,
            )
            if picks is None:
                return False
            assignments = {
                run["run_id"]: picks[index] if index < len(picks) else None
                for index, run in enumerate(open_runs)
            }
            run_store.assign_replay_clips(assignments)
            logger.info("YouTube replay: %s of %s slot(s) on %s have a clip.", len(picks), len(open_runs), today)
            return True
        used = {run["source_clip_id"] for run in runs if run["source_clip_id"]}
        assignments: dict[str, dict[str, Any] | None] = {}
        for run in open_runs:
            picks = self._rank(
                local_now, 1, skip_ids=used, creator_id=run["creator_id"],
                flow_name=run.get("flow_name") or "", notify_rejections=True,
            )
            if picks is None:
                return False
            pick = picks[0] if picks else None
            assignments[run["run_id"]] = pick
            if pick:
                used.add(pick["clip_id"])
        run_store.assign_replay_clips(assignments)
        chosen = sum(pick is not None for pick in assignments.values())
        logger.info("YouTube replay: %s of %s slot(s) on %s have a clip.", chosen, len(open_runs), today)
        return True

    def process_due(
        self,
        now: datetime,
        run: dict[str, Any],
        *,
        on_upload_started: Callable[[str], None] | None = None,
        on_upload_confirmed: Callable[[], None] | None = None,
    ) -> bool:
        """Upload the clip of one replay slot once it is due."""
        _require_aware(now, "now")
        if (
            self.config.youtube_selection_mode != "instagram_top"
            or self.config.youtube_posts_per_day <= 0
        ):
            return False
        local_now = now.astimezone(self.tz)
        if local_now.hour >= self.config.youtube_end_hour:
            logger.warning("YouTube replay not uploading %s: posting window ended.", run["source_clip_id"])
            return False
        if local_now.hour < self.config.youtube_start_hour or run["slot_at"] > now:
            return False
        attempts = sum(
            other["stage"] in run_store.USED_STAGES
            for other in run_store.replay_runs(self.account, local_now.date())
        )
        if attempts >= self.config.youtube_posts_per_day:
            logger.info("YouTube replay daily attempt quota reached; no further uploads.")
            return False
        if any(other["source_clip_id"] == run["source_clip_id"] for other in run_store.used_youtube_runs(self.account)):
            logger.error("YouTube replay: %s is already on YouTube; not uploading again.", run["source_clip_id"])
            return False

        rejected: set[str] = set()
        approval = None
        while True:
            run_dir = Path(run["queue_run_dir"])
            active_creator_name.set(str(run["creator_name"] or ""))
            item = build_queue_item(run_dir, use_ai_summary=True) if run_dir.is_dir() else None
            valid_media = (
                item is not None
                and item.clip_id == run["source_clip_id"]
                and any(
                    run_dir.resolve().is_relative_to((self.config.queue_dir / folder).resolve())
                    for folder in SCAN_DIRS
                )
            )
            if not valid_media:
                break  # Existing upload failure handling records missing or mismatched media.
            try:
                approval = screen_youtube_content(self.config, item)
            except (YouTubePolicyError, YouTubeScreeningError) as error:
                policy = isinstance(error, YouTubePolicyError)
                log = logger.warning if policy else logger.error
                log("YouTube replay excluded %s before upload: %s", run["source_clip_id"], error)
                rejected.add(run["source_clip_id"])
                assigned = {
                    other["source_clip_id"] for other in run_store.replay_runs(self.account, local_now.date())
                    if other["source_clip_id"]
                }
                picks = self._rank(
                    local_now, 1, skip_ids=rejected | assigned, creator_id=run["creator_id"],
                    notify_rejections=True,
                )
                if not picks:
                    if policy:
                        self._alert_policy_rejection(
                            item, error, "No eligible replacement clip; this slot will not be uploaded.",
                        )
                    else:
                        # Not rejected, only unchecked: a later day may still post it.
                        run_store.release_clip(run["run_id"])
                    return False
                pick = picks[0]
                run_store.set_replay_clip(run["run_id"], pick)
                run = {**run, "source_clip_id": pick["clip_id"], "queue_run_dir": pick["queue_run_dir"]}
                if policy:
                    self._alert_policy_rejection(
                        item, error,
                        f"Trying next-ranked clip: {pick['clip_id']} ({pick['views']} Instagram views).",
                    )
                continue
            break

        clip_id = run["source_clip_id"]
        slot = run["slot_at"].astimezone(self.tz).isoformat()
        try:
            if item is None:
                raise RuntimeError(f"archived clip media is missing in {run_dir}")
            if not valid_media:
                raise RuntimeError("Replay media path or clip identity does not match the assigned clip.")
            if not youtube_is_configured(self.config):
                raise RuntimeError("YouTube is not configured (credentials or token file missing)")
            callbacks = {}
            if on_upload_started is not None:
                callbacks["on_upload_started"] = lambda: on_upload_started(clip_id)
            if on_upload_confirmed is not None:
                callbacks["on_upload_confirmed"] = on_upload_confirmed
            result = publish_to_youtube(self.config, item, approval=approval, **callbacks)
            if not isinstance(result, dict) or not result.get("id"):
                raise RuntimeError(f"YouTube upload returned no video id: {result}")
        except Exception as error:
            logger.error("YouTube replay upload failed for %s; it will not be retried: %s", clip_id, error)
            try:
                send_failure_alert(
                    app_name="ClipPublisher",
                    error=error,
                    context=f"YouTube replay upload failure for {run_dir.name} (not retried)",
                    clip_id=clip_id,
                    details=f"Slot: {slot}\nCreator: {run['creator_name'] or 'unknown'}\n"
                    + publish_usage_details(self.config.queue_dir, run_dir, replay=True),
                    subject=f"Fail [YT replay] - {clip_id}",
                    platform="YouTube",
                    title=original_title(item.manifest_path, item.caption) if item else "",
                )
            except Exception:
                logger.exception("YouTube replay failure alert could not be sent for %s.", clip_id)
            return False

        run_store.save_post(run["run_id"], str(result["id"]), str(result.get("url") or ""), datetime.now(self.tz))
        logger.info("YouTube replay uploaded %s: %s", clip_id, result.get("url") or result.get("id"))
        try:
            from clippublisher.runner import posted_alert_details, send_posted_alert

            send_posted_alert(
                clip_id=item.clip_id,
                author_handle=item.author_handle,
                platform=YOUTUBE,
                publish_result=result,
                details=posted_alert_details(self.config, item, replay=True),
                subject="Success [YT replay]",
            )
        except Exception:
            logger.exception("Could not send YouTube replay success alert for %s.", clip_id)
        return True
