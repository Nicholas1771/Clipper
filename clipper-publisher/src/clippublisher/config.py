from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from common.creators import Creator
from common.runtime import Runtime, resolve_path
from clippublisher.public_url import resolve_media_base_url


@dataclass(frozen=True)
class AppConfig:
    queue_dir: Path
    ready_stability_seconds: int
    instagram_user_id: str
    facebook_app_id: str
    facebook_app_secret: str
    media_base_url: str
    r2_account_id: str
    r2_access_key_id: str
    r2_secret_access_key: str
    r2_bucket_name: str
    r2_public_base_url: str
    r2_key_prefix: str
    caption_prefix: str
    streamer_hashtag: str
    timezone_name: str
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_privacy_status: str = "public"
    youtube_category_id: str = "24"
    s3_bucket_name: str = ""
    s3_region: str = ""
    s3_public_base_url: str = ""
    s3_key_prefix: str = "processing"
    instagram_insights_api_version: str = "v24.0"
    youtube_selection_mode: str = "shared"
    youtube_source_days: int = 7
    youtube_posts_per_day: float = 0
    youtube_start_hour: int = 10
    youtube_end_hour: int = 12
    replay_profile: str = "default"
    google_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash-lite"
    timeout_seconds: int = 180
    prompts_dir: Path | None = None
    creators: tuple[Creator, ...] = ()
    instagram_caption_file: Path | None = None
    instagram_cover_image: Path | None = None

    @classmethod
    def from_runtime(cls, runtime: Runtime, *, resolve_media_url: bool = True) -> "AppConfig":
        account, settings, secrets = runtime.account, runtime.settings, runtime.secrets
        queue_dir = runtime.queue_dir
        r2_public_base_url = settings["r2_public_base_url"].rstrip("/")
        s3_bucket_name = settings["s3_bucket_name"].strip()
        s3_region = settings["s3_region"].strip()
        media_base_url = settings["media_base_url"].strip().rstrip("/")
        if r2_public_base_url:
            media_base_url = r2_public_base_url
        elif resolve_media_url and not media_base_url and not (s3_bucket_name and s3_region):
            media_base_url = resolve_media_base_url(queue_dir)

        first_creator = runtime.creators[0] if runtime.creators else None
        creator_settings = first_creator.settings if first_creator else {}

        def optional_file(key: str) -> Path | None:
            raw = str(
                creator_settings.get(key, account.get(key.lower(), "")) or "",
            ).strip()
            if not raw:
                return None
            path = resolve_path(runtime.repo_root, raw)
            if not path.is_file():
                raise ValueError(f"{key.lower()} must point to an existing file: {path}")
            return path

        return cls(
            queue_dir=queue_dir,
            ready_stability_seconds=settings["ready_stability_seconds"],
            instagram_user_id=account["instagram_user_id"] or "",
            facebook_app_id=settings["facebook_app_id"],
            facebook_app_secret=secrets["facebook_app_secret"],
            media_base_url=media_base_url,
            r2_account_id=settings["r2_account_id"],
            r2_access_key_id=secrets["r2_access_key_id"],
            r2_secret_access_key=secrets["r2_secret_access_key"],
            r2_bucket_name=settings["r2_bucket_name"],
            r2_public_base_url=r2_public_base_url,
            r2_key_prefix=settings["r2_key_prefix"].strip("/"),
            caption_prefix=account["caption_prefix"] or "",
            streamer_hashtag="",
            timezone_name="America/New_York",
            youtube_client_id=settings["youtube_client_id"],
            youtube_client_secret=secrets["youtube_client_secret"],
            youtube_privacy_status="public",
            youtube_category_id=creator_settings.get("YOUTUBE_CATEGORY_ID", "24"),
            s3_bucket_name=s3_bucket_name,
            s3_region=s3_region,
            s3_public_base_url=settings["s3_public_base_url"].rstrip("/"),
            s3_key_prefix=(
                creator_settings.get("S3_KEY_PREFIX") or
                f"{runtime.account_id}/shared"
            ).strip("/"),
            instagram_insights_api_version=settings["instagram_insights_api_version"],
            youtube_selection_mode=runtime.youtube_selection_mode,
            youtube_source_days=int(creator_settings.get("YOUTUBE_SOURCE_DAYS", "7")),
            youtube_posts_per_day=float(runtime.youtube_posts_per_day),
            youtube_start_hour=first_creator.youtube_start_hour if first_creator else 8,
            youtube_end_hour=first_creator.youtube_end_hour if first_creator else 20,
            replay_profile=runtime.account_id,
            google_api_key=secrets["google_api_key"],
            gemini_model=settings["gemini_model"],
            timeout_seconds=settings["gemini_timeout_seconds"],
            prompts_dir=runtime.repo_root / "clipper-ai" / "ai-prompt",
            creators=runtime.creators,
            instagram_caption_file=optional_file("INSTAGRAM_CAPTION_FILE"),
            instagram_cover_image=optional_file("INSTAGRAM_COVER_IMAGE"),
        )
