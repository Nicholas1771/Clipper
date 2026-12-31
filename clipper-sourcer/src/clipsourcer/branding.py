from __future__ import annotations

from pathlib import Path
import sys


def has_source_kick_branding(video_path: Path, manifest: dict) -> bool:
    ai_source = str(Path(__file__).resolve().parents[3] / "clipper-ai" / "src")
    if ai_source not in sys.path:
        sys.path.insert(0, ai_source)
    from clipai.config import AppConfig
    from clipai.service import ClipAIService
    from common.job import current_account
    from common.runtime import load_runtime

    config = AppConfig.from_runtime(load_runtime(current_account()))
    return ClipAIService(config).source_has_kick_branding(video_path, manifest)
