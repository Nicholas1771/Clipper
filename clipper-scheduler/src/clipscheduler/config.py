from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from common.creators import Creator
from common.runtime import Runtime


@dataclass(frozen=True)
class AppConfig:
    queue_dir: Path
    schedule_start_hour: int
    schedule_end_hour: int
    instagram_posts_per_day: int
    min_gap_minutes: int
    timezone_name: str
    youtube_posts_per_day: float = 0
    youtube_selection_mode: str = "shared"
    youtube_start_hour: int = 10
    youtube_end_hour: int = 12
    creators: tuple[Creator, ...] = ()

    def __post_init__(self) -> None:
        if self.youtube_selection_mode != "instagram_top" and not self.youtube_posts_per_day.is_integer():
            raise ValueError("Fractional YouTube quotas require source_youtube_from_instagram_ranked.")

    @classmethod
    def from_runtime(cls, runtime: Runtime) -> "AppConfig":
        creators = runtime.creators
        return cls(
            queue_dir=runtime.queue_dir,
            schedule_start_hour=min((creator.instagram_start_hour for creator in creators), default=10),
            schedule_end_hour=max((creator.instagram_end_hour for creator in creators), default=22),
            instagram_posts_per_day=runtime.instagram_posts_per_day,
            min_gap_minutes=min((creator.min_gap_minutes for creator in creators), default=60),
            timezone_name="America/New_York",
            youtube_posts_per_day=float(runtime.youtube_posts_per_day),
            youtube_selection_mode=runtime.youtube_selection_mode,
            youtube_start_hour=min((creator.youtube_start_hour for creator in creators), default=8),
            youtube_end_hour=max((creator.youtube_end_hour for creator in creators), default=20),
            creators=creators,
        )
