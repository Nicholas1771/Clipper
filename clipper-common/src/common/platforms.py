from __future__ import annotations

from pathlib import Path

from common.job import current_account

INSTAGRAM = "instagram"
YOUTUBE = "youtube"
PLATFORMS = (INSTAGRAM, YOUTUBE)
PLATFORM_LABELS = {INSTAGRAM: "Instagram", YOUTUBE: "YouTube"}


def normalize_platforms(value: object) -> list[str]:
    """Validate assigned platform names and return them in canonical order."""
    if not isinstance(value, list):
        raise ValueError("PostgreSQL scheduler state must include a platform list.")
    requested = {str(item).strip().lower() for item in value}
    unknown = requested - set(PLATFORMS)
    if unknown:
        raise ValueError(f"PostgreSQL scheduler state contains unknown platforms: {', '.join(sorted(unknown))}.")
    platforms = [platform for platform in PLATFORMS if platform in requested]
    if not platforms:
        raise ValueError("PostgreSQL scheduler state must assign at least one platform.")
    return platforms


def read_slot_platforms(queue_dir: Path) -> list[str]:
    """Platforms the scheduler assigned to the slot that is currently moving through the pipeline."""
    account = current_account()
    from common.run_state_store import load_stage_state
    state = load_stage_state(account, "scheduler", "scheduler")
    if not isinstance(state, dict):
        raise RuntimeError("PostgreSQL scheduler state is missing its platform assignment.")
    return normalize_platforms(state.get("platforms"))
