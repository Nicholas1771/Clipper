from __future__ import annotations

INSTAGRAM = "instagram"
YOUTUBE = "youtube"
PLATFORMS = (INSTAGRAM, YOUTUBE)
PLATFORM_LABELS = {INSTAGRAM: "Instagram", YOUTUBE: "YouTube"}


def normalize_platforms(value: object) -> list[str]:
    """Validate assigned platform names and return them in canonical order."""
    if not isinstance(value, list):
        raise ValueError("A run must include a platform list.")
    requested = {str(item).strip().lower() for item in value}
    unknown = requested - set(PLATFORMS)
    if unknown:
        raise ValueError(f"A run has unknown platforms: {', '.join(sorted(unknown))}.")
    platforms = [platform for platform in PLATFORMS if platform in requested]
    if not platforms:
        raise ValueError("A run must have at least one platform.")
    return platforms
