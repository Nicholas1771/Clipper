from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from common.creators import Creator
from common.runtime import Runtime

_PLACEMENT_SETTINGS = (
    "kick_overlay_top_y", "kick_overlay_bottom_y", "watermark_top_y", "watermark_bottom_y",
    "watermark_size", "watermark_opacity",
)


@dataclass(frozen=True)
class AppConfig:
    queue_dir: Path
    google_api_key: str
    gemini_model: str
    timeout_seconds: int
    timezone_name: str
    prompts_dir: Path | None = None
    overlay_reference_image_path: Path | None = None
    watermark_model: str = "gemini-2.5-flash"
    kick_placement_model: str = "gemini-2.5-flash"
    context_model: str = "gemini-2.5-flash"
    streamer_name: str = ""
    youtube_selection_mode: str = "shared"
    kick_overlay_top_y: float = 0.1
    kick_overlay_bottom_y: float = 0.8
    watermark_top_y: float = 0.5
    watermark_bottom_y: float = 0.5
    watermark_size: float = 0.02
    watermark_opacity: float = 0.42
    creators: tuple[Creator, ...] = ()

    @classmethod
    def from_runtime(cls, runtime: Runtime) -> "AppConfig":
        settings = runtime.settings
        prompts_dir = runtime.repo_root / "clipper-ai" / "ai-prompt"
        return cls(
            queue_dir=runtime.queue_dir,
            google_api_key=runtime.secrets["google_api_key"],
            gemini_model=settings["gemini_model"],
            timeout_seconds=settings["gemini_timeout_seconds"],
            timezone_name=runtime.account["timezone"],
            prompts_dir=prompts_dir if prompts_dir.exists() else None,
            watermark_model=settings["watermark_model"],
            kick_placement_model=settings["kick_placement_model"],
            context_model=settings["context_model"],
            youtube_selection_mode=runtime.youtube_selection_mode,
            creators=runtime.creators,
            **{name: settings[name] for name in _PLACEMENT_SETTINGS},
        )
