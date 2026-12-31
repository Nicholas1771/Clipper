"""Check that a registered account can run every pipeline stage before it is activated."""
from __future__ import annotations

from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
for app in ("clipper-common", "clipper-scheduler", "clipper-sourcer", "clipper-ai", "clipper-editor",
            "clipper-publisher"):
    sys.path.insert(0, str(REPO_ROOT / app / "src"))

from common.job import job
from common.runtime import Runtime, load_runtime


def check_publishing(runtime: Runtime) -> None:
    from clipai.config import AppConfig as AIConfig
    from clipeditor.config import AppConfig as EditorConfig
    from clippublisher.config import AppConfig as PublisherConfig
    from clipscheduler.config import AppConfig as SchedulerConfig
    from clipsourcer.config import AppConfig as SourcerConfig

    SchedulerConfig.from_runtime(runtime)
    SourcerConfig.from_runtime(runtime)
    AIConfig.from_runtime(runtime)
    EditorConfig.from_runtime(runtime)
    publisher = PublisherConfig.from_runtime(runtime, resolve_media_url=False)

    if runtime.instagram_posts_per_day:
        from common.credential_store import load_instagram_state

        if not all((publisher.instagram_user_id, publisher.facebook_app_id, publisher.facebook_app_secret)):
            raise ValueError("Instagram publishing configuration is incomplete.")
        token = load_instagram_state().get("access_token")
        if not isinstance(token, str) or not token.strip():
            raise ValueError("Instagram publishing credential state is missing from PostgreSQL.")
        from clippublisher.media_storage import validate_instagram_media
        from clippublisher.token_manager import resolve_publish_access_token

        validate_instagram_media(publisher)
        resolve_publish_access_token(publisher)
    if runtime.youtube_posts_per_day:
        from common.credential_store import load_youtube_state

        if not all((publisher.youtube_client_id, publisher.youtube_client_secret)):
            raise ValueError("YouTube publishing configuration is incomplete.")
        token = load_youtube_state().get("refresh_token")
        if not isinstance(token, str) or not token.strip():
            raise ValueError("YouTube publishing credential state is missing from PostgreSQL.")


def main() -> int:
    if len(sys.argv) != 2 or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", sys.argv[1]):
        raise SystemExit("Usage: clipper_preflight.py <account-id>")
    runtime = load_runtime(sys.argv[1], allow_deploying=True)
    with job(runtime.account_id, account_name=runtime.account_name):
        check_publishing(runtime)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
