from __future__ import annotations

from clipper_state import active_accounts


def load_platform_accounts() -> tuple[str, ...]:
    return tuple(active_accounts())
