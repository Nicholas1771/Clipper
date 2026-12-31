from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import platform

from common.creators import Creator
from common.runtime import Runtime, resolve_path


@dataclass(frozen=True)
class AppConfig:
    queue_dir: Path
    ready_stability_seconds: int
    overlay_image_path: Path | None
    watermark_font_file: Path | None
    watermark_font_name: str
    watermark_text: str
    title_prefix: str
    timezone_name: str
    source_contrast: float = 1.0
    source_sharpness: float = 0.0
    source_zoom: float = 1.01
    source_red_balance: float = 0.005
    source_blue_balance: float = -0.005
    watermark_top_y: float = 0.5
    watermark_bottom_y: float = 0.5
    kick_overlay_top_y: float = 0.1
    kick_overlay_bottom_y: float = 0.8
    watermark_opacity: float = 0.42
    watermark_size: float = 0.02
    trim_start_seconds: float = 0.0
    trim_end_seconds: float = 0.0
    audio_pitch_scale: float = 1.0
    creators: tuple[Creator, ...] = ()

    @classmethod
    def from_runtime(cls, runtime: Runtime) -> "AppConfig":
        settings = runtime.settings
        font_file = settings["watermark_font_file"]
        watermark_font_file = resolve_path(runtime.repo_root, font_file) if font_file else None
        if watermark_font_file is None or not watermark_font_file.exists():
            watermark_font_file = next((path for path in _default_font_candidates() if path.exists()), None)
        return cls(
            queue_dir=runtime.queue_dir,
            # The overlay comes from the run's creator (config_for_creator).
            overlay_image_path=None,
            watermark_font_file=watermark_font_file,
            watermark_font_name=settings["watermark_font_name"] or _default_font_name(),
            watermark_text=runtime.account_name,
            creators=runtime.creators,
            timezone_name=runtime.account["timezone"],
            **{
                name: settings[name]
                for name in (
                    "ready_stability_seconds", "title_prefix", "source_contrast", "source_sharpness",
                    "watermark_top_y", "watermark_bottom_y", "kick_overlay_top_y", "kick_overlay_bottom_y",
                    "watermark_opacity", "watermark_size", "trim_start_seconds", "trim_end_seconds",
                    "audio_pitch_scale",
                )
            },
        )


def _default_font_candidates() -> list[Path]:
    system_name = platform.system().lower()
    if system_name == "windows":
        windows_root = os.getenv("WINDIR", "").strip() or os.getenv("SystemRoot", "").strip()
        windows_dir = Path(windows_root) if windows_root else Path()
        return [
            windows_dir / "Fonts" / "ariali.ttf",
            windows_dir / "Fonts" / "arial.ttf",
        ]
    if system_name == "darwin":
        return [
            Path("/System/Library/Fonts/Supplemental/Arial Italic.ttf"),
            Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
        ]
    return [
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/opentype/dejavu/DejaVuSans-Oblique.ttf"),
    ]


def _default_font_name() -> str:
    system_name = platform.system().lower()
    if system_name == "darwin":
        return "Arial"
    if system_name == "windows":
        return "Arial"
    return "DejaVu Sans"
