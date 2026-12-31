from __future__ import annotations

import json
import logging
import math
import re
import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable
from typing import Any
from zoneinfo import ZoneInfo

import requests
from common.replay_store import load_history, save_history, load_plan, save_plan

from clippublisher.config import AppConfig
from clippublisher.models import QueueItem
from clippublisher.queue import _read_manifest, _ready_manifest_path, build_queue_item
from clippublisher.runner import original_title
from clippublisher.token_manager import read_access_token, resolve_publish_access_token
from clippublisher.youtube_client import (
    YouTubePolicyError,
    YouTubeScreeningError,
    is_configured as youtube_is_configured,
    publish_to_youtube,
    screen_youtube_content,
)
from common.alerts import send_failure_alert
from common.creators import active_creator_name, read_creator
from common.platforms import INSTAGRAM, YOUTUBE
from common.reporting import publish_usage_details

logger = logging.getLogger(__name__)

# v20.0 (used by the publish path) sunsets 2026-09-24 and lacks the unified "views" media metric (v22.0+).
GRAPH_API_VERSION = "v24.0"
INSIGHTS_URL = "https://graph.facebook.com/{version}/{media_id}/insights"
PLAN_VERSION = 1
SCAN_DIRS = ("Archive", "processing")
# Meta error codes that are worth retrying later (throttling / temporary service issues).
TRANSIENT_GRAPH_CODES = {1, 2, 4, 17, 32, 341, 613, 80001, 80002}

PLANNED = "pending"
ATTEMPTED = "attempted"
PUBLISHED = "published"
FAILED = "failed"


class TransientInsightsError(RuntimeError):
    """Views could not be fetched for this candidate during the current planning pass."""


class UnavailableInsightsError(RuntimeError):
    """Meta definitively has no views for this media; the candidate cannot be ranked."""


@dataclass(frozen=True)
class Candidate:
    clip_id: str
    media_id: str
    run_dir: Path
    published_at: datetime


def _require_aware(value: datetime, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")


def instagram_media_id(result: Any) -> str:
    """IG media id from a publish_state result: legacy single-IG dict or nested {"instagram": {...}}."""
    if not isinstance(result, dict):
        return ""
    nested = result.get("instagram")
    if isinstance(nested, dict):
        return str(nested.get("id") or "").strip()
    if "youtube" in result:
        return ""
    return str(result.get("id") or "").strip()


def youtube_video_id(result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    nested = result.get("youtube")
    return str(nested.get("id") or "").strip() if isinstance(nested, dict) else ""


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
    """Replays recent Instagram clips to YouTube, preferring newer days and higher views."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        version = config.instagram_insights_api_version
        if not re.fullmatch(r"v\d+\.0", version) or int(version[1:-2]) < 23:
            raise ValueError("app_settings.instagram_insights_api_version must be v23.0 or newer (for example v24.0).")
        self.insights_api_version = version
        if not 0 <= config.youtube_start_hour < config.youtube_end_hour <= 24:
            raise ValueError("YouTube replay requires 0 <= start hour < end hour <= 24.")
        self.tz = ZoneInfo(config.timezone_name)

    # ----- persistence -------------------------------------------------

    def _load_history(self) -> list[dict[str, Any]]:
        payload = load_history()
        entries = payload.get("entries") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            raise RuntimeError("YouTube replay history in PostgreSQL has an invalid structure.")
        return [entry for entry in entries if isinstance(entry, dict)]

    def _save_history(self, entries: list[dict[str, Any]]) -> None:
        save_history({"version": PLAN_VERSION, "entries": entries})

    def _upsert_history(self, record: dict[str, Any]) -> None:
        entries = self._load_history()
        key = (record.get("date"), record.get("clip_id"), record.get("slot"))
        entries = [entry for entry in entries if (entry.get("date"), entry.get("clip_id"), entry.get("slot")) != key]
        entries.append(record)
        self._save_history(entries)

    def _load_plan(self) -> Any:
        return load_plan()

    def _save_plan(self, plan: dict[str, Any]) -> None:
        save_plan(plan)

    def _matches_account(self, plan: dict[str, Any]) -> bool:
        return (
            plan.get("profile") == self.config.replay_profile
            and plan.get("instagram_user_id") == self.config.instagram_user_id
        )

    @staticmethod
    def _is_valid_plan(plan: Any, today: date) -> bool:
        if not isinstance(plan, dict) or plan.get("version") != PLAN_VERSION:
            return False
        if plan.get("date") != today.isoformat() or plan.get("status") != "complete":
            return False
        entries = plan.get("entries")
        if not isinstance(entries, list):
            return False
        for entry in entries:
            if not isinstance(entry, dict) or not all(entry.get(key) for key in ("slot", "clip_id", "run_dir", "status")):
                return False
            try:
                _require_aware(datetime.fromisoformat(str(entry["slot"])), "slot")
            except ValueError:
                return False
        return True

    # ----- candidate discovery -------------------------------------------------

    def _parse_timestamp(self, raw: Any, run_dir: Path) -> datetime | None:
        if not raw:
            return None
        try:
            value = datetime.fromisoformat(str(raw))
        except ValueError:
            logger.error("YouTube replay: unparseable publish timestamp %r in %s; skipping record.", raw, run_dir)
            return None
        if value.tzinfo is None:
            logger.warning("YouTube replay: naive publish timestamp %r in %s; assuming %s.", raw, run_dir, self.config.timezone_name)
            value = value.replace(tzinfo=self.tz)
        return value.astimezone(self.tz)

    def _publish_states(self) -> list[tuple[Path, dict[str, Any]]]:
        records: list[tuple[Path, dict[str, Any]]] = []
        from common.run_state_store import load_stage_state
        account = self.config.replay_profile
        for folder in SCAN_DIRS:
            base = self.config.queue_dir / folder
            if not base.is_dir():
                continue
            for run_dir in sorted((path for path in base.iterdir() if path.is_dir()), key=lambda path: path.name):
                state = load_stage_state(account, run_dir.name, "publisher")
                if isinstance(state, dict):
                    records.append((run_dir, state))
        return records

    @staticmethod
    def _clip_id(run_dir: Path, state: dict[str, Any], item: QueueItem | None) -> str:
        if item is not None:
            return item.clip_id
        manifest_path = _ready_manifest_path(run_dir)
        manifest = _read_manifest(manifest_path) if manifest_path is not None else {}
        return str(manifest.get("clip_id") or state.get("clip_id") or run_dir.name)

    def _alert_policy_rejection(self, item: QueueItem, error: YouTubePolicyError, action: str) -> None:
        creator = read_creator(item.run_dir).get("display_name", "")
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
                details=f"Creator: {creator or 'unknown (legacy item)'}\nAuthor: @{item.author_handle}\n{action}\n",
                title=original_title(item.manifest_path, item.caption),
                subject=f"Rejected - {item.clip_id}",
                platform="YouTube",
            )
        except Exception:
            logger.exception("YouTube rejection alert could not be sent for %s.", item.clip_id)

    def _collect(
        self, source_dates: set[date], history: list[dict[str, Any]],
    ) -> tuple[list[tuple[Candidate, QueueItem]], list[dict[str, Any]]]:
        if isinstance(source_dates, date):
            source_dates = {source_dates}
        excluded: list[dict[str, Any]] = []
        on_youtube = {str(entry.get("clip_id")) for entry in history if entry.get("clip_id")}
        found: list[tuple[Candidate, QueueItem | None, dict[str, Any]]] = []
        for run_dir, state in self._publish_states():
            if state.get("phase") != "published" or state.get("status") not in {"success", "partial"}:
                continue
            if self.config.creators:
                try:
                    creator = read_creator(run_dir).get("name")
                except RuntimeError as error:
                    # One incomplete run must not block the whole day's plan.
                    logger.error("YouTube replay: skipping %s: %s", run_dir.name, error)
                    continue
                if not any(c.name == creator and c.youtube_posts_per_day > 0 for c in self.config.creators):
                    continue
            item = build_queue_item(run_dir, use_ai_summary=True)
            clip_id = self._clip_id(run_dir, state, item)
            if youtube_video_id(state.get("result")):
                on_youtube.add(clip_id)
            media_id = instagram_media_id(state.get("result"))
            if not media_id:
                continue
            per_platform = state.get("published_at") if isinstance(state.get("published_at"), dict) else {}
            published_at = self._parse_timestamp(per_platform.get("instagram") or state.get("updated_at"), run_dir)
            if published_at is None or published_at.date() not in source_dates:
                continue
            found.append((Candidate(clip_id, media_id, run_dir, published_at), item, state))

        ready: list[tuple[Candidate, QueueItem]] = []
        for candidate, item, _ in found:
            reason = ""
            if candidate.clip_id in on_youtube:
                reason = "already_on_youtube"
                logger.info("YouTube replay: %s (%s) is already on YouTube; excluded.", candidate.clip_id, candidate.run_dir.name)
            elif item is None:
                reason = "missing_local_media"
                logger.error("YouTube replay: %s (%s) has no local source manifest/editor video; excluded.", candidate.clip_id, candidate.run_dir)
            if reason:
                excluded.append(self._excluded(candidate, reason))
            else:
                if not item.youtube_description:
                    logger.warning("YouTube replay: %s has no stored YouTube metadata; its title would fall back to the Instagram text.", candidate.clip_id)
                ready.append((candidate, item))
        logger.info(
            "YouTube replay: found %s successful Instagram post(s) from %s through %s in %s; %s eligible for an Insights views request.",
            len(found), min(source_dates) if source_dates else "no days", max(source_dates) if source_dates else "no days",
            self.config.queue_dir, len(ready),
        )
        return ready, excluded

    def _excluded(self, candidate: Candidate, reason: str) -> dict[str, Any]:
        return {
            "clip_id": candidate.clip_id,
            "media_id": candidate.media_id,
            "run_dir": self._relative(candidate.run_dir),
            "reason": reason,
        }

    def _relative(self, path: Path) -> str:
        try:
            return path.relative_to(self.config.queue_dir).as_posix()
        except ValueError:
            return str(path)

    # ----- insights -------------------------------------------------

    def fetch_views(self, media_id: str, access_token: str) -> int:
        return fetch_instagram_views(media_id, access_token, self.insights_api_version)

    # ----- public API -------------------------------------------------

    def validate_scheduled_slots(self, now: datetime, slots: list[datetime]) -> None:
        _require_aware(now, "now")
        for slot in slots:
            _require_aware(slot, "slot")
        plan = self._load_plan()
        if not self._is_valid_plan(plan, now.astimezone(self.tz).date()) or not self._matches_account(plan):
            raise RuntimeError("YouTube replay plan is invalid or belongs to another account.")
        saved = plan.get("slots")
        if not isinstance(saved, list):
            raise RuntimeError("YouTube replay plan has invalid slots.")
        try:
            parsed = [datetime.fromisoformat(value) for value in saved]
            for value in parsed:
                _require_aware(value, "slot")
        except (TypeError, ValueError) as error:
            raise RuntimeError("YouTube replay plan has invalid slots.") from error
        if len(set(slots)) != len(slots) or len(set(parsed)) != len(parsed) or set(parsed) != set(slots):
            raise RuntimeError("YouTube replay plan slots do not match the platform schedule.")

    def is_unassigned_slot(self, now: datetime, slot: datetime) -> bool:
        """Return true only for a valid saved slot with no assigned or historical clip."""
        _require_aware(now, "now")
        _require_aware(slot, "slot")
        plan = self._load_plan()
        if not self._is_valid_plan(plan, now.astimezone(self.tz).date()) or not self._matches_account(plan):
            return False
        slots = plan.get("slots")
        if not isinstance(slots, list):
            return False
        try:
            parsed_slots = [datetime.fromisoformat(value) for value in slots]
            for value in parsed_slots:
                _require_aware(value, "slot")
        except (TypeError, ValueError):
            return False
        if slot not in parsed_slots:
            return False
        if any(datetime.fromisoformat(str(entry["slot"])) == slot for entry in plan["entries"]):
            return False
        for entry in self._load_history():
            if entry.get("date") != now.astimezone(self.tz).date().isoformat():
                continue
            raw_slot = entry.get("slot")
            try:
                history_slot = datetime.fromisoformat(raw_slot)
                _require_aware(history_slot, "history slot")
            except (TypeError, ValueError):
                raise RuntimeError("YouTube replay history has an invalid slot; cannot classify it as unassigned.")
            if history_slot == slot:
                return False
        return True

    def prepare(self, now: datetime, slots: list[datetime]) -> bool:
        """Build today's ranked plan once. True = complete snapshot persisted (maybe empty); False = retry later."""
        _require_aware(now, "now")
        for slot in slots:
            _require_aware(slot, "slot")
        if slots and (not math.isfinite(self.config.youtube_posts_per_day) or self.config.youtube_posts_per_day <= 0):
            raise ValueError("YouTube replay slots require a positive, finite daily quota.")
        local_now = now.astimezone(self.tz)
        today = local_now.date()
        yesterday = today - timedelta(days=1)
        existing = self._load_plan()
        if self._is_valid_plan(existing, today):
            if not self._matches_account(existing):
                logger.error("YouTube replay plan belongs to another or unidentified account; preparation blocked.")
                return False
            logger.info("YouTube replay plan for %s is already complete; not re-ranking.", today)
            return True
        if existing is not None and (
            not isinstance(existing, dict) or existing.get("_corrupt") or existing.get("date") == today.isoformat()
        ):
            raise RuntimeError(f"YouTube replay plan for {today} is invalid; cannot safely rebuild it.")

        try:
            history = self._load_history()
        except RuntimeError as error:
            logger.error("YouTube replay prepare blocked: %s", error)
            return False

        plan = self._build_plan(
            local_now, slots, history, lambda: resolve_publish_access_token(self.config), notify_rejections=True,
        )
        if plan is None:
            return False
        self._save_plan(plan)
        logger.info("YouTube replay plan for %s saved: %s of %s ranked clip(s) scheduled from %s.", today, len(plan["entries"]), len(plan["entries"]) + len(plan["unscheduled"]), yesterday)
        return True

    def simulate(self, now: datetime, slots: list[datetime]) -> dict[str, Any] | None:
        """Rank exactly like prepare, but read-only: no plan/history/token writes and no token refresh."""
        _require_aware(now, "now")
        for slot in slots:
            _require_aware(slot, "slot")
        return self._build_plan(now.astimezone(self.tz), slots, self._load_history(), lambda: read_access_token(self.config))

    def _build_plan(
        self, local_now: datetime, slots: list[datetime], history: list[dict[str, Any]], token_fn,
        *, notify_rejections: bool = False,
    ) -> dict[str, Any] | None:
        today = local_now.date()
        yesterday = today - timedelta(days=1)
        max_slots = math.ceil(max(0.0, self.config.youtube_posts_per_day))
        ordered_slots = sorted(set(slots))[:max_slots]
        source_dates = self._source_dates(history, yesterday)
        if not ordered_slots:
            candidates, excluded = [], []
        else:
            candidates, excluded = self._collect(source_dates, history)
        ranked: list[dict[str, Any]] = []
        if candidates and ordered_slots:
            try:
                access_token = token_fn()
            except Exception as error:
                logger.error("YouTube replay prepare: could not resolve the Instagram access token (%s); will retry.", error)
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
                        reason = f"views_unavailable: {error}"
                        logger.warning(
                            "YouTube replay: views unavailable for %s (%s); checking the remaining candidates for %s. %s",
                            candidate.clip_id, candidate.media_id, source_date, error,
                        )
                        excluded.append(self._excluded(candidate, reason))
                        continue
                    except UnavailableInsightsError as error:
                        reason = f"views_unavailable: {error}"
                        logger.warning(
                            "YouTube replay: views unavailable for %s (%s); checking the remaining candidates. %s",
                            candidate.clip_id, candidate.media_id, error,
                        )
                        excluded.append(self._excluded(candidate, reason))
                        continue
                    logger.info("Instagram views: clip_id=%s media_id=%s views=%s", candidate.clip_id, candidate.media_id, views)
                    row = {
                        "clip_id": candidate.clip_id,
                        "media_id": candidate.media_id,
                        "run_dir": self._relative(candidate.run_dir),
                        "views": views,
                        "instagram_published_at": candidate.published_at.isoformat(),
                    }
                    if self.config.creators:
                        creator = read_creator(candidate.run_dir)
                        row["creator"] = creator["name"]
                        row["creator_name"] = creator["display_name"]
                    current = best.get(candidate.clip_id)
                    if current is None or self._rank_key(row) < self._rank_key(current[0]):
                        best[candidate.clip_id] = (row, item)

                if transient_views_error is not None:
                    logger.error(
                        "YouTube replay: cannot rank all candidates from %s; plan not finalized and will retry. %s",
                        source_date, transient_views_error,
                    )
                    return None

                day_ranked = sorted(best.values(), key=lambda candidate: self._rank_key(candidate[0]))
                for row, item in day_ranked:
                    priority_rank += 1
                    row["rank"] = priority_rank
                    try:
                        screen_youtube_content(self.config, item)
                    except YouTubePolicyError as error:
                        excluded.append({
                            "clip_id": row["clip_id"],
                            "media_id": row["media_id"],
                            "run_dir": row["run_dir"],
                            "reason": f"youtube_ai_policy: {error}",
                        })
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
                        excluded.append({
                            "clip_id": row["clip_id"],
                            "media_id": row["media_id"],
                            "run_dir": row["run_dir"],
                            "reason": f"youtube_screening_unavailable: {error}",
                        })
                        logger.error(
                            "YouTube replay: screening unavailable for %s; checking the next-ranked clip. %s",
                            row["clip_id"], error,
                        )
                    else:
                        ranked.append(row)
                if self.config.creators:
                    available_quota = sum(
                        min(
                            sum(row.get("creator") == creator.name for row in ranked),
                            math.ceil(max(0.0, creator.youtube_posts_per_day)),
                        )
                        for creator in self.config.creators
                    )
                else:
                    available_quota = len(ranked)
                if available_quota >= len(ordered_slots):
                    break
            if screening_unavailable and not ranked:
                logger.error("YouTube replay: no candidate could be approved; plan not finalized and will retry.")
                return None

        selected = ranked[:len(ordered_slots)]
        if self.config.creators:
            selected = []
            for creator in self.config.creators:
                selected.extend(
                    [row for row in ranked if row["creator"] == creator.name][:math.ceil(creator.youtube_posts_per_day)]
                )
            random.SystemRandom().shuffle(selected)
            selected = selected[:len(ordered_slots)]
        selected_ids = {row["clip_id"] for row in selected}
        reserves = [row for row in ranked if row["clip_id"] not in selected_ids]
        entries = [
            {
                **row,
                "slot": slot.astimezone(self.tz).isoformat(),
                "scheduled_for": slot.astimezone(self.tz).isoformat(),
                "status": PLANNED,
            }
            for index, (row, slot) in enumerate(zip(selected, ordered_slots))
        ]
        plan = {
            "version": PLAN_VERSION,
            "date": today.isoformat(),
            "profile": self.config.replay_profile,
            "instagram_user_id": self.config.instagram_user_id,
            "source_date": yesterday.isoformat(),
            "source_date_start": min(source_dates).isoformat() if source_dates else None,
            "source_date_end": max(source_dates).isoformat() if source_dates else None,
            "status": "complete",
            "prepared_at": local_now.isoformat(),
            "graph_api_version": self.insights_api_version,
            "slots": [slot.astimezone(self.tz).isoformat() for slot in ordered_slots],
            "entries": entries,
            "unscheduled": [row["clip_id"] for row in reserves],
            "reserves": [
                dict(row)
                for index, row in enumerate(reserves)
            ],
            "excluded": excluded,
        }
        return plan

    @staticmethod
    def _rank_key(row: dict[str, Any]) -> tuple:
        return (-int(row["views"]), str(row["instagram_published_at"]), str(row["clip_id"]), str(row["media_id"]))

    @staticmethod
    def _source_dates(history: list[dict[str, Any]], yesterday: date) -> set[date]:
        published_dates = []
        for entry in history:
            if entry.get("status") != PUBLISHED or not entry.get("date"):
                continue
            try:
                published_dates.append(date.fromisoformat(str(entry["date"])))
            except ValueError:
                logger.warning("Ignoring invalid YouTube history date %r.", entry.get("date"))
        # The day of the last upload is included: its Instagram posts were published after that upload was planned.
        # Clips already in history are excluded later.
        start = max(published_dates) if published_dates else yesterday
        dates = set()
        current = start
        while current <= yesterday:
            dates.add(current)
            current += timedelta(days=1)
        return dates

    def process_due(
        self,
        now: datetime,
        *,
        scheduled_slot: datetime | None = None,
        on_upload_started: Callable[[], None] | None = None,
        on_upload_confirmed: Callable[[], None] | None = None,
    ) -> bool:
        """Upload one due planned clip, optionally restricted to a scheduler slot."""
        _require_aware(now, "now")
        if scheduled_slot is not None:
            _require_aware(scheduled_slot, "scheduled_slot")
        if (
            self.config.youtube_selection_mode != "instagram_top"
            or self.config.youtube_posts_per_day <= 0
        ):
            return False
        local_now = now.astimezone(self.tz)
        today = local_now.date()
        plan = self._load_plan()
        if not self._is_valid_plan(plan, today):
            logger.debug("YouTube replay: no complete plan for %s; nothing to upload.", today)
            return False
        if not self._matches_account(plan):
            logger.error("YouTube replay plan belongs to another or unidentified account; upload blocked.")
            return False
        if local_now.hour >= self.config.youtube_end_hour:
            changed = False
            for entry in plan["entries"]:
                if entry.get("status") in {PLANNED, "planned"}:
                    entry["status"] = FAILED
                    entry["error"] = "missed_window: YouTube posting window has ended; not uploaded"
                    logger.warning("YouTube replay skipped %s: posting window ended.", entry["clip_id"])
                    changed = True
            if changed:
                self._save_plan(plan)
            return False
        if local_now.hour < self.config.youtube_start_hour:
            return False
        if sum(bool(entry.get("attempted_at")) for entry in plan["entries"]) >= self.config.youtube_posts_per_day:
            logger.info("YouTube replay daily attempt quota reached; no further uploads.")
            return False
        due = []
        for entry in plan["entries"]:
            if entry.get("status") not in {PLANNED, "planned"}:
                continue
            entry_slot = datetime.fromisoformat(str(entry["slot"]))
            if entry_slot > now:
                continue
            if scheduled_slot is not None and entry_slot != scheduled_slot:
                continue
            due.append(entry)
        if not due:
            return False
        entry = min(due, key=lambda value: (datetime.fromisoformat(str(value["slot"])), int(value.get("rank") or 0)))

        try:
            history = self._load_history()
        except RuntimeError as error:
            logger.error("YouTube replay upload blocked: %s", error)
            return False
        if sum(
            bool(record.get("attempted_at")) and record.get("date") == today.isoformat()
            for record in history
        ) >= self.config.youtube_posts_per_day:
            logger.info("YouTube replay daily history attempt quota reached; no further uploads.")
            return False
        if any(record.get("clip_id") == entry["clip_id"] for record in history):
            entry["status"] = FAILED
            entry["error"] = "duplicate: clip already in YouTube replay history"
            self._save_plan(plan)
            logger.error("YouTube replay: %s is already in history; not uploading again.", entry["clip_id"])
            return False

        approval = None
        while True:
            run_dir = self.config.queue_dir / entry["run_dir"]
            active_creator_name.set(str(entry.get("creator_name") or ""))
            item = build_queue_item(run_dir, use_ai_summary=True) if run_dir.is_dir() else None
            valid_media = (
                item is not None
                and item.clip_id == entry["clip_id"]
                and any(
                    run_dir.resolve().is_relative_to((self.config.queue_dir / folder).resolve())
                    for folder in SCAN_DIRS
                )
            )
            if not valid_media:
                break  # Existing upload failure handling records missing or mismatched media.
            try:
                approval = screen_youtube_content(self.config, item)
            except YouTubeScreeningError as error:
                reason = f"youtube_screening_unavailable: {error}"
                plan.setdefault("excluded", []).append({
                    "clip_id": entry["clip_id"],
                    "media_id": entry.get("media_id"),
                    "run_dir": entry["run_dir"],
                    "reason": reason,
                })
                logger.error("YouTube replay screening unavailable for %s; checking its next-ranked reserve. %s", entry["clip_id"], error)
                unavailable = {record.get("clip_id") for record in history}
                unavailable.update(row["clip_id"] for row in plan["entries"])
                reserves = plan.get("reserves", [])
                replacement = next(
                    (
                        reserves.pop(index)
                        for index, candidate in enumerate(reserves)
                        if candidate["clip_id"] not in unavailable
                        and candidate.get("creator") == entry.get("creator")
                    ),
                    None,
                )
                if replacement is None:
                    self._save_plan(plan)
                    return False
                entry.update(replacement)
                plan["unscheduled"] = [row["clip_id"] for row in reserves]
                self._save_plan(plan)
                continue
            except YouTubePolicyError as error:
                reason = f"youtube_ai_policy: {error}"
                plan.setdefault("excluded", []).append({
                    "clip_id": entry["clip_id"],
                    "media_id": entry.get("media_id"),
                    "run_dir": entry["run_dir"],
                    "reason": reason,
                })
                logger.warning("YouTube replay excluded %s before upload: %s", entry["clip_id"], error)
                unavailable = {record.get("clip_id") for record in history}
                unavailable.update(row["clip_id"] for row in plan["entries"])
                reserves = plan.get("reserves", [])
                replacement = None
                for index, candidate in enumerate(reserves):
                    if candidate["clip_id"] not in unavailable and candidate.get("creator") == entry.get("creator"):
                        replacement = reserves.pop(index)
                        break
                if replacement is None:
                    entry["status"] = FAILED
                    entry["error"] = reason
                    self._save_plan(plan)
                    self._alert_policy_rejection(
                        item, error, "No eligible reserve clips remain; this slot will not be uploaded.",
                    )
                    return False
                entry.update(replacement)
                plan["unscheduled"] = [row["clip_id"] for row in reserves]
                self._save_plan(plan)
                self._alert_policy_rejection(
                    item, error,
                    f"Trying next-ranked reserve: {replacement['clip_id']} ({replacement['views']} Instagram views).",
                )
                continue
            break

        record = {
            "date": plan["date"],
            "slot": entry["slot"],
            "scheduled_for": entry.get("scheduled_for") or entry["slot"],
            "clip_id": entry["clip_id"],
            "media_id": entry.get("media_id"),
            "run_dir": entry["run_dir"],
            "views": entry.get("views"),
        }

        entry["status"] = ATTEMPTED
        entry["attempted_at"] = local_now.isoformat()
        self._save_plan(plan)
        self._upsert_history({**record, "status": ATTEMPTED, "attempted_at": entry["attempted_at"]})

        try:
            if item is None:
                raise RuntimeError(f"archived clip media is missing in {run_dir}")
            resolved_run = run_dir.resolve()
            if not any(
                resolved_run.is_relative_to((self.config.queue_dir / folder).resolve())
                for folder in SCAN_DIRS
            ) or item.clip_id != entry["clip_id"]:
                raise RuntimeError("Replay media path or clip identity does not match the archived plan.")
            if not youtube_is_configured(self.config):
                raise RuntimeError("YouTube is not configured (credentials or token file missing)")
            callbacks = {}
            if on_upload_started is not None:
                callbacks["on_upload_started"] = on_upload_started
            if on_upload_confirmed is not None:
                callbacks["on_upload_confirmed"] = on_upload_confirmed
            result = publish_to_youtube(self.config, item, approval=approval, **callbacks)
            if not isinstance(result, dict) or not result.get("id"):
                raise RuntimeError(f"YouTube upload returned no video id: {result}")
        except Exception as error:
            entry["status"] = FAILED
            entry["error"] = str(error)
            self._save_plan(plan)
            self._upsert_history({**record, "status": FAILED, "attempted_at": entry["attempted_at"], "error": str(error)})
            logger.error("YouTube replay upload failed for %s; it will not be retried: %s", entry["clip_id"], error)
            try:
                send_failure_alert(
                    app_name="ClipPublisher",
                    error=error,
                    context=f"YouTube replay upload failure for {entry['run_dir']} (not retried)",
                    clip_id=entry["clip_id"],
                    details=f"Instagram views yesterday: {entry.get('views')}\nSlot: {entry['slot']}\n"
                    + f"Creator: {entry.get('creator_name') or 'unknown (legacy item)'}\n"
                    + publish_usage_details(self.config.queue_dir, run_dir, replay=True),
                    subject=f"Fail [YT replay #{entry.get('rank')}] - {entry['clip_id']}",
                    platform="YouTube",
                    title=original_title(item.manifest_path, item.caption) if item else "",
                )
            except Exception:
                logger.exception("YouTube replay failure alert could not be sent for %s.", entry["clip_id"])
            return False

        published_at = datetime.now(self.tz).isoformat()
        self._upsert_history({**record, "status": PUBLISHED, "attempted_at": entry["attempted_at"], "published_at": published_at, "youtube": result})
        entry["status"] = PUBLISHED
        entry["published_at"] = published_at
        entry["youtube"] = result
        self._save_plan(plan)
        logger.info("YouTube replay uploaded %s (rank %s, %s IG views): %s", entry["clip_id"], entry.get("rank"), entry.get("views"), result.get("url") or result.get("id"))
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
            logger.exception("Could not send YouTube replay success alert for %s.", entry["clip_id"])
        return True
