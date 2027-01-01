from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
import math
import random
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from clipscheduler.config import AppConfig
from common.platforms import INSTAGRAM, PLATFORMS, YOUTUBE
from common.creators import Creator

MIN_GAP_FLOOR_SECONDS = 60


@dataclass
class DayPlan:
    day: date
    slots: list[datetime]
    next_index: int = 0
    platforms: list[list[str]] = field(default_factory=list)
    youtube_slots: list[datetime] = field(default_factory=list)
    creators: list[str] = field(default_factory=list)
    creator_names: list[str] = field(default_factory=list)

    def platforms_for(self, index: int) -> list[str]:
        return list(self.platforms[index]) if 0 <= index < len(self.platforms) else [INSTAGRAM]


class ClipSchedulerRunner:
    """Build deterministic-shape schedule plans for persistence by Airflow."""

    def __init__(self, config: AppConfig, rng: random.Random | None = None) -> None:
        self.config = config
        self._tz = ZoneInfo(config.timezone_name)
        self._rng = rng or random.Random()

    def _schedule_window(self, day: date) -> tuple[datetime, datetime]:
        start_hour = self.config.schedule_start_hour
        end_hour = self.config.schedule_end_hour
        if not (0 <= start_hour < end_hour <= 24):
            raise ValueError("The posting window end hour must be later than its start hour (hours 0-24).")
        midnight = datetime(day.year, day.month, day.day, tzinfo=self._tz)
        start = midnight.replace(hour=start_hour)
        if end_hour == 24:
            next_day = day + timedelta(days=1)
            end = datetime(next_day.year, next_day.month, next_day.day, tzinfo=self._tz)
        else:
            end = midnight.replace(hour=end_hour)
        return start, end

    def _target_slot_count(self, *, remaining_fraction: float) -> int:
        posts_per_day = (
            sum(max(self._creator_quotas(creator)) for creator in self.config.creators)
            if self.config.creators else max(self._platform_quotas().values())
        )
        scaled = round(posts_per_day * max(0.0, min(1.0, remaining_fraction)))
        minimum = sum(
            max(creator.instagram_min_posts_per_day, creator.youtube_min_posts_per_day)
            for creator in self.config.creators
        )
        return max(0, max(scaled, minimum) if remaining_fraction > 0 else 0)

    def _creator_quotas(self, creator: Creator) -> tuple[int, float]:
        if self.config.youtube_selection_mode == "instagram_top":
            return creator.instagram_posts_per_day, 0
        return creator.instagram_posts_per_day, creator.youtube_posts_per_day

    def _creator_tickets(self) -> list[tuple[str, str, list[str]]]:
        tickets: list[tuple[str, str, list[str]]] = []
        for creator in self.config.creators:
            instagram, youtube = self._creator_quotas(creator)
            youtube_count = int(youtube)
            if youtube_count != youtube:
                raise ValueError("Fractional YouTube quotas require source_youtube_from_instagram_ranked.")
            count = max(instagram, youtube_count)
            instagram_slots = set(self._rng.sample(range(count), instagram))
            youtube_slots = set(self._rng.sample(range(count), youtube_count))
            for index in range(count):
                platforms = ([INSTAGRAM] if index in instagram_slots else []) + (
                    [YOUTUBE] if index in youtube_slots else []
                )
                tickets.append((creator.name, creator.display_name, platforms))
        return tickets

    def _assign_creators(self, plan: DayPlan) -> None:
        if not self.config.creators:
            return
        tickets = self._rng.sample(self._creator_tickets(), len(plan.slots))
        plan.creators = [ticket[0] for ticket in tickets]
        plan.creator_names = [ticket[1] for ticket in tickets]
        plan.platforms = [ticket[2] for ticket in tickets]

    def _generate_daily_slots(
        self, now: datetime, rng: random.Random | None = None, *, exact_count: int | None = None
    ) -> list[datetime]:
        """Generate stratified slots in the remaining local-day schedule window."""
        rng = rng or self._rng
        start, end = self._schedule_window(now.date())
        if now >= end:
            return []
        start_ts = start.timestamp()
        end_ts = end.timestamp()
        window_start_ts = max(start_ts, now.timestamp())
        remaining_fraction = (end_ts - window_start_ts) / (end_ts - start_ts)
        base_ts = math.ceil(window_start_ts)
        span = int(end_ts) - base_ts
        if span < 1:
            return []

        gap = max(MIN_GAP_FLOOR_SECONDS, self.config.min_gap_minutes * 60)
        max_count = (span - 1) // gap + 1
        target_count = exact_count if exact_count is not None else self._target_slot_count(
            remaining_fraction=remaining_fraction
        )
        if self.config.creators and remaining_fraction >= 1 and target_count > max_count:
            raise ValueError(
                f"{target_count} daily creator slots do not fit the account window with MIN_GAP_MINUTES="
                f"{self.config.min_gap_minutes}; widen the window or reduce the minimum gap."
            )
        count = min(target_count, max_count)
        if count <= 0:
            return []

        free = span - 1 - (count - 1) * gap
        slots = []
        for index in range(count):
            compressed = int((index + rng.random()) / count * free)
            slots.append(datetime.fromtimestamp(base_ts + compressed + index * gap, tz=self._tz))
        return slots

    def _platform_quotas(self) -> dict[str, float]:
        quotas = {
            INSTAGRAM: max(0, self.config.instagram_posts_per_day),
            YOUTUBE: max(0, self.config.youtube_posts_per_day),
        }
        if self.config.youtube_selection_mode == "instagram_top":
            return {INSTAGRAM: quotas[INSTAGRAM], YOUTUBE: 0}
        return quotas

    def _assign_platforms(self, count: int, rng: random.Random | None = None) -> list[list[str]]:
        rng = rng or self._rng
        assignments: list[list[str]] = [[] for _ in range(max(0, count))]
        quotas = self._platform_quotas()
        busiest = max(quotas.values())
        if count <= 0 or busiest <= 0:
            return assignments
        for platform in PLATFORMS:
            quota = quotas.get(platform, 0)
            if quota <= 0:
                continue
            share = min(count, max(1, count if quota == busiest else round(quota * min(1.0, count / busiest))))
            for index in sorted(rng.sample(range(count), share)):
                assignments[index].append(platform)
        return assignments

    def _generate_youtube_slots(self, now: datetime) -> list[datetime]:
        if self.config.youtube_selection_mode != "instagram_top":
            return []
        target_count = self._youtube_posts_today()
        if not target_count:
            return []
        window_config = replace(
            self.config,
            schedule_start_hour=self.config.youtube_start_hour,
            schedule_end_hour=self.config.youtube_end_hour,
            instagram_posts_per_day=target_count,
            youtube_posts_per_day=0,
            youtube_selection_mode="shared",
            creators=(),
        )
        runner = ClipSchedulerRunner(window_config, rng=self._rng)
        slots = runner._generate_daily_slots(now, exact_count=target_count)
        start, _ = runner._schedule_window(now.date())
        if self.config.creators and now <= start and len(slots) < target_count:
            raise ValueError(
                f"{target_count} daily YouTube creator slots do not fit the YouTube window with "
                f"MIN_GAP_MINUTES={self.config.min_gap_minutes}; widen the window or reduce the minimum gap."
            )
        return slots

    def _youtube_posts_today(self) -> int:
        quota = max(0.0, self.config.youtube_posts_per_day)
        target_count = math.floor(quota)
        remainder = quota - target_count
        if remainder and self._rng.random() < remainder:
            target_count += 1
        minimum = sum(creator.youtube_min_posts_per_day for creator in self.config.creators)
        return max(target_count, math.ceil(minimum))

    def _prepare_youtube_selection(self, now: datetime, config: Any) -> bool:
        publisher_root = Path(__file__).resolve().parents[3] / "clipper-publisher"
        source_root = str(publisher_root / "src")
        import sys

        if source_root not in sys.path:
            sys.path.insert(0, source_root)
        from clippublisher.youtube_replay import YouTubeReplay

        if config.queue_dir.resolve() != self.config.queue_dir.resolve():
            raise ValueError("Scheduler and publisher must use the same queue for YouTube selection.")
        if (config.youtube_selection_mode != self.config.youtube_selection_mode
                or not math.isclose(config.youtube_posts_per_day, self.config.youtube_posts_per_day)):
            raise ValueError("Scheduler and publisher YouTube selection settings do not match.")
        replay = YouTubeReplay(config)
        return replay.prepare(now)

    def build_day_plan(self, now: datetime) -> DayPlan:
        """Build a fresh day plan; the Airflow scheduler persists it in PostgreSQL."""
        slots = self._generate_daily_slots(now)
        plan = DayPlan(
            day=now.date(),
            slots=slots,
            platforms=self._assign_platforms(len(slots)),
            youtube_slots=self._generate_youtube_slots(now),
        )
        self._assign_creators(plan)
        return plan
