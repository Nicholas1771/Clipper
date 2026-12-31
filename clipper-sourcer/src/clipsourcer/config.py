from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from common.creators import Creator
from common.runtime import Runtime


@dataclass(frozen=True)
class AppConfig:
    litescrape_api_key: str
    source_hashtag: str
    keyword_filter: str
    lookback_hours: int
    minimum_view_count: int
    output_dir: Path
    download_video_files: bool
    authorized_download_profiles: list[str]
    source_attempts_per_slot: int
    source_timezone_name: str
    allow_download_bypass: bool = False
    require_source_kick_branding: bool = False
    creators: tuple[Creator, ...] = ()

    @classmethod
    def from_runtime(cls, runtime: Runtime) -> "AppConfig":
        if not runtime.secrets["litescrape_api_key"]:
            raise ValueError("SSM parameter /clipper/prod/shared/litescrape-api-key is required.")
        # Search and download settings come from the run's creator (config_for_creator).
        return cls(
            litescrape_api_key=runtime.secrets["litescrape_api_key"],
            source_hashtag="",
            keyword_filter="",
            lookback_hours=0,
            minimum_view_count=0,
            output_dir=runtime.queue_dir,
            download_video_files=False,
            authorized_download_profiles=[],
            source_attempts_per_slot=runtime.settings["source_attempts_per_slot"],
            source_timezone_name=runtime.account["timezone"],
            allow_download_bypass=runtime.settings["allow_download_bypass"],
            require_source_kick_branding=False,
            creators=runtime.creators,
        )
