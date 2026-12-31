from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import time
from typing import Any
from zoneinfo import ZoneInfo

from clipsourcer.litescrape_client import fetch_tiktok_items
from clipsourcer.config import AppConfig
from clipsourcer.downloads import download_video_file
from clipsourcer.models import ClipCandidate
from clipsourcer.scoring import has_minimum_views, is_recent, matches_keyword, rank_candidates, viral_score
from clipsourcer.storage import load_seen_ids, write_manifest, write_queue_state
from common.reporting import record_post, record_stage_failure, sourcing_run
from common.platforms import read_slot_platforms
from common.creators import config_for_creator, creator_payload
from common.job import current_account
from common import candidate_store
from clipsourcer.branding import has_source_kick_branding
from common.alerts import send_email_alert
from common.platforms import PLATFORM_LABELS


logger = logging.getLogger(__name__)

# One worker serves every account, so a slow sourcing run makes other posts miss their slots.
SOURCE_TIME_BUDGET_SECONDS = 8 * 60


def _log_play_count_distribution(candidates: list[ClipCandidate]) -> None:
    buckets = (
        "<1,000",
        "1,000-9,999",
        "10,000-99,999",
        "100,000-999,999",
        "1,000,000-9,999,999",
        ">=10,000,000",
    )
    thresholds = (1_000, 10_000, 100_000, 1_000_000, 10_000_000)
    counts = [0] * len(buckets)
    for candidate in candidates:
        bucket_index = next(
            (index for index, threshold in enumerate(thresholds) if candidate.plays < threshold),
            len(thresholds),
        )
        counts[bucket_index] += 1

    distribution = ", ".join(f"{label}: {count}" for label, count in zip(buckets, counts))
    logger.info("Search result play-count distribution (total=%s): %s", len(candidates), distribution)


def _log_candidate_diagnostics(
    candidates: list[ClipCandidate],
    *,
    origin: str,
    now: datetime,
    lookback_hours: int,
    keyword: str,
    minimum_view_count: int,
    seen_ids: set[str],
    ranked: list[tuple[ClipCandidate, float]],
    unseen_ranked: list[tuple[ClipCandidate, float]],
) -> None:
    eligible_positions = {candidate.clip_id: index for index, (candidate, _) in enumerate(ranked, start=1)}
    selection_positions = {
        candidate.clip_id: index for index, (candidate, _) in enumerate(unseen_ranked, start=1)
    }

    for candidate in candidates:
        recent = is_recent(candidate, now, lookback_hours)
        keyword_match = matches_keyword(candidate, keyword)
        meets_minimum_views = has_minimum_views(candidate, minimum_view_count)
        seen = candidate.clip_id in seen_ids
        rejected_by = [
            reason
            for condition, reason in (
                (not recent, "outside_lookback"),
                (not keyword_match, "keyword_mismatch"),
                (not meets_minimum_views, "below_min_views"),
                (seen, "already_seen"),
            )
            if condition
        ]
        text = " ".join(candidate.text.split())[:120]
        logger.debug(
            "%s candidate: id=%s author=%s views=%s likes=%s comments=%s shares=%s saves=%s "
            "posted=%s age_hours=%.2f viral_score=%.2f eligible_rank=%s selection_rank=%s "
            "recent=%s keyword_match=%s meets_min_views=%s (minimum=%s) seen=%s "
            "rejected_by=%s url=%s text=%r",
            origin,
            candidate.clip_id,
            candidate.author_handle or "unknown",
            candidate.plays,
            candidate.likes,
            candidate.comments,
            candidate.shares,
            candidate.saves,
            candidate.created_at.isoformat(),
            (now - candidate.created_at).total_seconds() / 3600,
            viral_score(candidate, now),
            eligible_positions.get(candidate.clip_id, "-"),
            selection_positions.get(candidate.clip_id, "-"),
            recent,
            keyword_match,
            meets_minimum_views,
            minimum_view_count,
            seen,
            ",".join(rejected_by) or "none",
            candidate.url,
            text,
        )


@dataclass(frozen=True)
class SourcingResult:
    manifest_path: Path
    downloaded_video_path: Path | None


@dataclass(frozen=True)
class SourcingCycleOutcome:
    status: str
    reason: str | None = None
    result: SourcingResult | None = None


def load_json(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def save_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


class ClipSourcerService:
    def __init__(
        self,
        config: AppConfig,
        fetch_items: Callable[[AppConfig], list[dict]] = fetch_tiktok_items,
        *,
        branding_check: Callable[[Path, dict], bool] = has_source_kick_branding,
    ) -> None:
        self.config = config
        self._base_config = config
        self._creator: dict[str, Any] = {}
        self.branding_check = branding_check
        self.fetch_items = fetch_items
        self._tz = ZoneInfo(config.source_timezone_name)
        self._run_reporting: dict[str, Any] = {}
        self._deadline: float | None = None

    def _local_now(self) -> datetime:
        return datetime.now(self._tz)

    def _candidate_identity(self) -> tuple[str, str]:
        creator = self._creator.get("name")
        if not isinstance(creator, str) or not creator:
            raise RuntimeError("Candidate state requires an explicitly selected creator.")
        return current_account(), creator

    def _load_attempted_candidates(self) -> set[str]:
        return candidate_store.load_attempted_ids(*self._candidate_identity())

    def _reserve_candidate(self, clip_id: str, attempted_ids: set[str]) -> bool:
        reserved = candidate_store.reserve_candidate(*self._candidate_identity(), clip_id)
        attempted_ids.add(clip_id)
        return reserved

    def _candidate_cache_scope(self) -> str:
        scope_fields: dict[str, str | int] = {
            "provider": "litescrape",
            "target": self.config.source_hashtag,
        }
        if self.config.require_source_kick_branding:
            scope_fields["branding_gate_version"] = 1
        scope = json.dumps(
            scope_fields,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(scope.encode("utf-8")).hexdigest()

    def _passes_branding(self, candidate: ClipCandidate, video: Path) -> bool:
        """Screen one downloaded source. Detector errors discard the file but do not reject the clip."""
        try:
            return self.branding_check(video, candidate.raw_payload)
        except BaseException:
            video.unlink(missing_ok=True)
            raise

    def _load_candidate_cache(self, seen_ids: set[str], now: datetime) -> list[ClipCandidate]:
        payload = candidate_store.load_candidate_cache(*self._candidate_identity())
        if payload is None:
            return []
        if payload.get("scope") != self._candidate_cache_scope():
            logger.info("Candidate cache is absent or belongs to a different source; fetching fresh results.")
            return []

        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            raise RuntimeError("Candidate cache in PostgreSQL has no valid items list.")

        candidates: list[ClipCandidate] = []
        for item in raw_items:
            if not isinstance(item, dict):
                logger.warning("Ignoring malformed item in PostgreSQL candidate cache.")
                continue
            try:
                candidate = ClipCandidate.from_item(item)
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                logger.warning("Ignoring invalid cached candidate in PostgreSQL: %s", error)
                continue
            if candidate.clip_id in seen_ids or not is_recent(candidate, now, self.config.lookback_hours):
                continue
            candidates.append(candidate)
        return candidates

    def _save_candidate_cache(
        self, candidates: list[ClipCandidate], *, log_candidates: bool = True
    ) -> None:
        payload = {
            "scope": self._candidate_cache_scope(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "items": [candidate.raw_payload for candidate in candidates],
        }
        candidate_store.save_candidate_cache(*self._candidate_identity(), payload)
        logger.info("Candidate cache saved: size=%s clip(s).", len(candidates))
        if not log_candidates:
            return
        now = datetime.now(timezone.utc)
        for candidate in candidates:
            logger.info(
                "Saved candidate to cache: id=%s author=%s views=%s viral_score=%.2f posted=%s url=%s",
                candidate.clip_id,
                candidate.author_handle or "unknown",
                candidate.plays,
                viral_score(candidate, now),
                candidate.created_at.isoformat(),
                candidate.url,
            )

    def _save_remaining_candidates(
        self, ranked: list[tuple[ClipCandidate, float]], attempted_ids: set[str]
    ) -> None:
        self._save_candidate_cache(
            [candidate for candidate, _score in ranked if candidate.clip_id not in attempted_ids],
            log_candidates=False,
        )

    def _out_of_time(self) -> bool:
        return self._deadline is not None and time.monotonic() >= self._deadline

    def _update_scheduler_state(self, scheduler_state: dict[str, Any], **updates: Any) -> None:
        updated_scheduler_state = dict(scheduler_state)
        updated_scheduler_state.update(updates)
        from common.run_state_store import save_stage_state
        save_stage_state(current_account(), "scheduler", "scheduler", str(updated_scheduler_state.get("phase") or ""), updated_scheduler_state)

    def _mark_scheduler_source_failed(
        self,
        scheduler_state: dict[str, Any],
        *,
        attempts: int,
        reason: str,
    ) -> None:
        self._update_scheduler_state(
            scheduler_state,
            date=datetime.now(self._tz).date().isoformat(),
            phase="source_failed",
            next_stage="schedule_next",
            source_attempts=attempts,
            source_failure_reason=reason,
            updated_at=datetime.now(timezone.utc).isoformat(),
        )

    def _mark_scheduler_source_skipped(
        self,
        scheduler_state: dict[str, Any],
        *,
        attempts: int,
        reason: str,
    ) -> None:
        self._update_scheduler_state(
            scheduler_state,
            date=datetime.now(self._tz).date().isoformat(),
            phase="source_skipped",
            next_stage="schedule_next",
            source_attempts=attempts,
            source_skip_reason=reason,
            updated_at=datetime.now(timezone.utc).isoformat(),
        )

    def _attempt_sourcing(self, scheduler_state: dict[str, Any]) -> SourcingCycleOutcome:
        logger.info(
            "Starting sourcing cycle (creator=%s, hashtag=%s, lookback_hours=%s, min_views=%s).",
            self._creator.get("display_name") or "standalone",
            self.config.source_hashtag,
            self.config.lookback_hours,
            self.config.minimum_view_count,
        )
        seen_ids = load_seen_ids()
        logger.info("Loaded %s previously sourced clip ID%s.", len(seen_ids), "" if len(seen_ids) == 1 else "s")
        attempted_ids = self._load_attempted_candidates()
        excluded_ids = seen_ids | attempted_ids
        logger.info("Loaded %s previously attempted candidate IDs (separate from published seen history).", len(attempted_ids))
        now_utc = datetime.now(timezone.utc)
        candidates = self._load_candidate_cache(excluded_ids, now_utc)
        logger.info("Candidate cache size at sourcing start: %s unseen, unexpired clip(s).", len(candidates))
        origin = "Cached"
        if candidates:
            logger.info(
                "Using %s candidate%s from the persistent cache; skipping search.",
                len(candidates),
                "" if len(candidates) == 1 else "s",
            )
        else:
            logger.info("Candidate source: search; fetching new results because the cache is empty or unavailable.")
            raw_items = self.fetch_items(self.config)
            candidates = [ClipCandidate.from_item(item) for item in raw_items]
            origin = "Search"
            _log_play_count_distribution(candidates)

        ranked = rank_candidates(
            candidates,
            now=now_utc,
            lookback_hours=self.config.lookback_hours,
            keyword=self.config.keyword_filter,
            minimum_view_count=self.config.minimum_view_count,
            seen_ids=seen_ids,
        )
        unseen_ranked = [(candidate, score) for candidate, score in ranked if candidate.clip_id not in excluded_ids]
        if not unseen_ranked and origin == "Cached":
            logger.info("Candidate source: search; fetching new results because cached clips no longer pass eligibility filters.")
            raw_items = self.fetch_items(self.config)
            candidates = [ClipCandidate.from_item(item) for item in raw_items]
            origin = "Search"
            _log_play_count_distribution(candidates)
            ranked = rank_candidates(
                candidates,
                now=now_utc,
                lookback_hours=self.config.lookback_hours,
                keyword=self.config.keyword_filter,
                minimum_view_count=self.config.minimum_view_count,
                seen_ids=seen_ids,
            )
            unseen_ranked = [(candidate, score) for candidate, score in ranked if candidate.clip_id not in excluded_ids]

        _log_candidate_diagnostics(
            candidates,
            origin=origin,
            now=now_utc,
            lookback_hours=self.config.lookback_hours,
            keyword=self.config.keyword_filter,
            minimum_view_count=self.config.minimum_view_count,
            seen_ids=seen_ids,
            ranked=ranked,
            unseen_ranked=unseen_ranked,
        )
        logger.info(
            "Candidate gates: raw=%s -> ranked_eligible=%s -> unseen_ranked=%s.",
            len(candidates),
            len(ranked),
            len(unseen_ranked),
        )
        if not unseen_ranked:
            self._save_candidate_cache([])
            if not candidates:
                reason = "the source returned no candidates"
            elif not ranked:
                reason = "no candidates met the lookback, keyword, and minimum-view requirements"
            else:
                reason = "all eligible candidates were already seen or marked as attempted"
            logger.info("No eligible new clip found in this attempt: %s.", reason)
            return SourcingCycleOutcome(
                status="no_match",
                reason=reason,
            )

        if origin == "Search":
            self._save_candidate_cache([candidate for candidate, _score in unseen_ranked])
        download_failures: list[str] = []
        require_branding = self.config.require_source_kick_branding
        screening_errors = 0
        for best_candidate, score in unseen_ranked:
            if best_candidate.clip_id in attempted_ids:
                continue
            if self._out_of_time():
                download_failures.append("the sourcing time budget ran out before another clip could be tried")
                break
            # Branded sources are reserved only after screening, so a detector outage does not reject them.
            downloaded_video_path = None
            download_error: Exception | None = None
            if require_branding:
                try:
                    downloaded_video_path = download_video_file(self.config, best_candidate)
                except Exception as error:
                    download_error = error
                if downloaded_video_path is not None:
                    try:
                        branded = self._passes_branding(best_candidate, downloaded_video_path)
                    except Exception as error:
                        # One unscreenable clip must not block the rest; repeated errors mean the detector is down.
                        screening_errors += 1
                        if screening_errors >= 2:
                            raise
                        logger.warning("Could not screen clip %s for branding: %s", best_candidate.clip_id, error)
                        download_failures.append(f"clip {best_candidate.clip_id}: branding screening failed")
                        continue
                    if not branded:
                        downloaded_video_path.unlink(missing_ok=True)
                        logger.info("Skipping clip %s: required source Kick branding is absent.", best_candidate.clip_id)
                        download_failures.append(f"clip {best_candidate.clip_id}: required Kick branding is absent")
                        self._reserve_candidate(best_candidate.clip_id, attempted_ids)
                        self._save_remaining_candidates(unseen_ranked, attempted_ids)
                        continue
            if not self._reserve_candidate(best_candidate.clip_id, attempted_ids):
                logger.info("Skipping candidate %s because it was already reserved.", best_candidate.clip_id)
                if downloaded_video_path is not None:
                    downloaded_video_path.unlink(missing_ok=True)
                continue
            self._save_remaining_candidates(unseen_ranked, attempted_ids)
            if origin == "Cached":
                logger.info(
                    "Using candidate from cache: id=%s author=%s views=%s viral_score=%.2f posted=%s url=%s",
                    best_candidate.clip_id,
                    best_candidate.author_handle or "unknown",
                    best_candidate.plays,
                    score,
                    best_candidate.created_at.isoformat(),
                    best_candidate.url,
                )
            logger.info(
                "Trying clip %s by @%s with %s plays and viral score %s.",
                best_candidate.clip_id,
                best_candidate.author_handle,
                best_candidate.plays,
                score,
            )
            if not require_branding:
                try:
                    downloaded_video_path = download_video_file(self.config, best_candidate)
                except Exception as error:
                    download_error = error
            if download_error is not None:
                logger.warning("Skipping clip %s because video download failed: %s", best_candidate.clip_id, download_error)
                download_failures.append(f"clip {best_candidate.clip_id}: {download_error}")
                continue

            if (require_branding or self.config.download_video_files) and downloaded_video_path is None:
                logger.warning("Skipping clip %s because no source video file was produced.", best_candidate.clip_id)
                download_failures.append(f"clip {best_candidate.clip_id}: no source video file was produced")
                continue

            manifest_path = write_manifest(
                self.config.output_dir,
                best_candidate,
                score,
                downloaded_video_path=downloaded_video_path,
            )
            run_dir = manifest_path.parent
            source_dir = run_dir / "source"
            source_dir.mkdir(parents=True, exist_ok=True)
            if manifest_path.parent != source_dir:
                target_manifest = source_dir / manifest_path.name
                manifest_path.replace(target_manifest)
                manifest_path = target_manifest
            if downloaded_video_path is not None and downloaded_video_path.parent != source_dir:
                target_video = source_dir / downloaded_video_path.name
                downloaded_video_path.replace(target_video)
                downloaded_video_path = target_video
            write_queue_state(
                run_dir,
                phase="sourced",
                creator_snapshot=self._creator,
                run_reporting=self._run_reporting,
                next_stage="ai",
                source_manifest=(manifest_path.relative_to(run_dir)).as_posix(),
                source_video=(downloaded_video_path.relative_to(run_dir)).as_posix() if downloaded_video_path is not None else None,
                ready_for_next="ai",
            )
            if scheduler_state.get("phase") == "scheduled":
                self._update_scheduler_state(
                    scheduler_state,
                    date=datetime.now(self._tz).date().isoformat(),
                    phase="source_consumed",
                    next_stage="editor",
                    updated_at=datetime.now(timezone.utc).isoformat(),
                )
            logger.info("Saved manifest to %s.", manifest_path)
            if downloaded_video_path is not None:
                logger.info("Saved video to %s.", downloaded_video_path)
            logger.info("Completed sourcing cycle.")
            return SourcingCycleOutcome(
                status="sourced",
                result=SourcingResult(
                    manifest_path=manifest_path,
                    downloaded_video_path=downloaded_video_path,
                ),
            )

        failure_detail = "; ".join(download_failures) or "no candidate produced a valid downloadable clip"
        return SourcingCycleOutcome(
            status="no_match",
            reason=f"ranked candidates were present but none produced a valid downloadable clip: {failure_detail}",
        )

    def run_once(self) -> SourcingCycleOutcome:
        self.config = self._base_config
        self._creator = {}
        from common.run_state_store import load_stage_state
        account = current_account()
        state = load_stage_state(account, "scheduler", "scheduler")
        if self.config.creators:
            name = state.get("creator") if isinstance(state, dict) else None
            if not name and len(self.config.creators) > 1:
                raise ValueError("Multi-creator sourcing requires a scheduler slot with an assigned creator.")
            creator = next((creator for creator in self.config.creators if creator.name == name), None)
            if creator is None:
                if name:
                    raise ValueError(f"Scheduler assigned an unconfigured creator: {name}")
                creator = self.config.creators[0]
            self._creator = creator_payload(creator)
            self.config = config_for_creator(self.config, self._creator)
        with sourcing_run() as run_id:
            state = load_stage_state(account, "scheduler", "scheduler")
            if not isinstance(state, dict):
                state = {}
            scheduled_for = state.get("scheduled_for") or self._local_now().isoformat()
            platforms = read_slot_platforms(self.config.output_dir)
            self._run_reporting = {
                "run_id": run_id,
                "scheduled_for": scheduled_for,
                "platforms": platforms,
                "creator_id": self._creator.get("name", ""),
                "creator": self._creator.get("display_name", ""),
                "airflow_run_id": state.get("airflow_run_id", ""),
            }
            outcome = self._run_once()
            if outcome.status in {"source_failed", "source_skipped"}:
                post_status = "skipped" if outcome.status == "source_skipped" else "failed"
                record_post(
                    self.config.output_dir, scheduled_for, platforms, post_status, outcome.reason or "Sourcing failed",
                    creator=self._creator.get("display_name", ""),
                )
            if outcome.status == "source_failed":
                record_stage_failure(
                    self.config.output_dir,
                    "ClipSourcer",
                    RuntimeError(outcome.reason or "No eligible clip was sourced after the scheduled attempts."),
                    final=True,
                )
            elif outcome.status == "source_skipped":
                labels = [PLATFORM_LABELS.get(platform, platform) for platform in platforms]
                platform_text = ", ".join(labels)
                send_email_alert(
                    app_name="ClipSourcer",
                    subject="Skip - ClipSourcer",
                    body=(
                        "Publish Skip\n"
                        "Stage: ClipSourcer\n"
                        f"Scheduled for: {scheduled_for}\n"
                        f"Platforms: {platform_text or 'none'}\n"
                        f"Creator: {self._creator.get('display_name', 'unknown')}\n\n"
                        "Details\n"
                        f"{outcome.reason or 'No valid clip was sourced.'}\n"
                    ),
                    platform=labels[0] if len(labels) == 1 else "",
                )
            return outcome

    def _run_once(self) -> SourcingCycleOutcome:
        from common.run_state_store import load_stage_state
        scheduler_state = load_stage_state(current_account(), "scheduler", "scheduler")

        if not (isinstance(scheduler_state, dict) and scheduler_state.get("phase") == "scheduled"):
            reason = "waiting for the scheduler to assign a slot"
            logger.info("Skipping sourcing cycle: %s.", reason)
            return SourcingCycleOutcome(status="skipped", reason=reason)
        attempts = self.config.source_attempts_per_slot
        attempt_reasons: list[str] = []
        had_exception = False
        self._deadline = time.monotonic() + SOURCE_TIME_BUDGET_SECONDS
        for attempt_number in range(1, attempts + 1):
            if attempt_number > 1 and self._out_of_time():
                attempt_reasons.append("remaining attempts skipped: sourcing time budget ran out")
                break
            logger.info("Sourcing attempt %s/%s for the current scheduler slot.", attempt_number, attempts)
            try:
                outcome = self._attempt_sourcing(scheduler_state)
            except Exception as error:
                had_exception = True
                logger.warning("Sourcing attempt %s/%s failed with an exception: %s", attempt_number, attempts, error)
                attempt_reasons.append(f"attempt {attempt_number}: {type(error).__name__}: {error}")
                continue
            if outcome.status == "sourced":
                return outcome
            attempt_reasons.append(f"attempt {attempt_number}: {outcome.reason or outcome.status}")
            logger.info("Sourcing attempt %s/%s ended without a valid clip: %s", attempt_number, attempts, outcome.reason)

        failure_reason = (
            f"No eligible clip was sourced after {attempts} attempts. "
            + "; ".join(attempt_reasons)
        )
        if had_exception:
            self._mark_scheduler_source_failed(
                scheduler_state,
                attempts=attempts,
                reason=failure_reason,
            )
            logger.info("ClipSourcer failed after %s attempts; ending this scheduler slot.", attempts)
            return SourcingCycleOutcome(status="source_failed", reason=failure_reason)
        self._mark_scheduler_source_skipped(
            scheduler_state,
            attempts=attempts,
            reason=failure_reason,
        )
        logger.info("No valid clip was sourced after %s attempts; skipping this scheduler slot.", attempts)
        return SourcingCycleOutcome(status="source_skipped", reason=failure_reason)
