"""Everything one account's pipeline needs, read from PostgreSQL."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys
from typing import Any

from common.creators import Creator, creators_from_config
from common.settings import load_secrets, load_settings

REPO_ROOT = Path(__file__).resolve().parents[3]


def _registry():
    airflow_dir = str(REPO_ROOT / "airflow")
    if airflow_dir not in sys.path:
        sys.path.insert(0, airflow_dir)
    import clipper_state

    return clipper_state


def resolve_path(root: Path, raw: str) -> Path:
    path = Path(raw).expanduser()
    return path if path.is_absolute() else root / path


@dataclass(frozen=True)
class Runtime:
    account: dict[str, Any]
    creators: tuple[Creator, ...]
    settings: dict[str, Any]
    secrets: dict[str, str]
    youtube_selection_mode: str = "shared"
    repo_root: Path = REPO_ROOT

    @property
    def account_id(self) -> str:
        return self.account["account_id"]

    @property
    def account_name(self) -> str:
        return self.account["instagram_account_name"] or self.account["youtube_account_name"]

    @property
    def queue_dir(self) -> Path:
        return resolve_path(self.repo_root, self.account["queue_dir"] or f"data/queue/{self.account_id}")

    @property
    def instagram_posts_per_day(self) -> int:
        return sum(creator.instagram_posts_per_day for creator in self.creators)

    @property
    def youtube_posts_per_day(self) -> float:
        return sum(creator.youtube_posts_per_day for creator in self.creators)


def load_runtime(account_id: str, *, allow_deploying: bool = False) -> Runtime:
    registry = _registry()
    registered = registry.get_account(account_id)
    if registered is None:
        raise ValueError(f"Account '{account_id}' is not registered in PostgreSQL.")
    allowed = set(registry.PROVISIONED_STATUSES) | ({"deploying"} if allow_deploying else set())
    if registered["status"] not in allowed:
        raise RuntimeError(f"Account '{account_id}' is not active.")
    account = registry.validate_account_config(registered["config"], repo_root=REPO_ROOT)
    if account["account_id"] != account_id:
        raise RuntimeError(f"Account registry configuration is inconsistent for '{account_id}'.")
    return build_runtime(account)


def build_runtime(
    account: dict[str, Any], *, settings: dict[str, Any] | None = None, secrets: dict[str, str] | None = None,
) -> Runtime:
    registry = _registry()
    return Runtime(
        account=account,
        creators=creators_from_config(registry.effective_creators(account)),
        settings=load_settings() if settings is None else settings,
        secrets=load_secrets() if secrets is None else secrets,
        youtube_selection_mode=registry.youtube_selection_mode(account),
    )
