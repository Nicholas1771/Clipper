from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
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
    daily_report_time: str = "23:00"
    creators: tuple[Creator, ...] = ()

    def __post_init__(self) -> None:
        try:
            parsed = datetime.strptime(self.daily_report_time, "%H:%M")
            if parsed.strftime("%H:%M") != self.daily_report_time:
                raise ValueError
        except ValueError as error:
            raise ValueError("daily_report_time must be HH:MM in 24-hour time (00:00-23:59).") from error
        if self.youtube_selection_mode != "instagram_top" and not self.youtube_posts_per_day.is_integer():
            raise ValueError("Fractional YouTube quotas require source_youtube_from_instagram_ranked.")

    @classmethod
    def from_runtime(cls, runtime: Runtime) -> "AppConfig":
        account = runtime.account
        return cls(
            queue_dir=runtime.queue_dir,
            schedule_start_hour=account["instagram_start_hour"],
            schedule_end_hour=account["instagram_end_hour"],
            instagram_posts_per_day=runtime.instagram_posts_per_day,
            min_gap_minutes=account["min_gap_minutes"],
            timezone_name=account["timezone"],
            youtube_posts_per_day=float(runtime.youtube_posts_per_day),
            youtube_selection_mode=runtime.youtube_selection_mode,
            youtube_start_hour=account["youtube_start_hour"],
            youtube_end_hour=account["youtube_end_hour"],
            daily_report_time=runtime.settings["daily_report_time"],
            creators=runtime.creators,
        )
