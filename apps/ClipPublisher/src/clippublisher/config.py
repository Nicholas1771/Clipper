from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os

from common.env import load_app_env, looks_like_windows_path, parse_bool
from common.creators import Creator, configured_creators
from clippublisher.public_url import resolve_media_base_url

@dataclass(frozen=True)
class AppConfig:
    queue_dir: Path
    poll_interval_seconds: int
    ready_stability_seconds: int
    instagram_user_id: str
    instagram_access_token: str
    facebook_app_id: str
    facebook_app_secret: str
    token_state_file: Path
    auto_refresh_token: bool
    refresh_buffer_days: int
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
    youtube_token_file: Path = Path("data/state/youtube_token.json")
    youtube_privacy_status: str = "public"
    youtube_category_id: str = "24"
    s3_bucket_name: str = ""
    s3_region: str = ""
    s3_public_base_url: str = ""
    s3_key_prefix: str = "processing"
    instagram_insights_api_version: str = "v24.0"
    youtube_selection_mode: str = "shared"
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
    def from_repo_root(cls, repo_root: Path, *, resolve_media_url: bool = True) -> "AppConfig":
        root_dir = load_app_env(repo_root)

        queue_raw = os.getenv("QUEUE_DIR", "data/queue").strip()
        if os.name != "nt" and looks_like_windows_path(queue_raw):
            queue_raw = "data/queue"
        queue_dir = Path(queue_raw).expanduser()
        if not queue_dir.is_absolute():
            queue_dir = root_dir / queue_dir

        token_state_raw = os.getenv("TOKEN_STATE_FILE", str(root_dir / "data" / "publisher_token_state.json")).strip()
        if os.name != "nt" and looks_like_windows_path(token_state_raw):
            token_state_raw = "data/publisher_token_state.json"
        token_state_file = Path(token_state_raw).expanduser()
        if not token_state_file.is_absolute():
            token_state_file = root_dir / token_state_file
        r2_public_base_url = os.getenv("R2_PUBLIC_BASE_URL", "").strip().rstrip("/")
        s3_bucket_name = os.getenv("S3_BUCKET_NAME", "").strip()
        s3_region = os.getenv("S3_REGION", "").strip()
        s3_public_base_url = os.getenv("S3_PUBLIC_BASE_URL", "").strip().rstrip("/")
        media_base_url = os.getenv("MEDIA_BASE_URL", "").strip().rstrip("/")
        if r2_public_base_url:
            media_base_url = r2_public_base_url
        elif resolve_media_url and not media_base_url and not (s3_bucket_name and s3_region):
            media_base_url = resolve_media_base_url(queue_dir)

        youtube_token_raw = os.getenv("YOUTUBE_TOKEN_FILE", "data/state/youtube_token.json").strip()
        if os.name != "nt" and looks_like_windows_path(youtube_token_raw):
            youtube_token_raw = "data/state/youtube_token.json"
        youtube_token_file = Path(youtube_token_raw).expanduser()
        if not youtube_token_file.is_absolute():
            youtube_token_file = root_dir / youtube_token_file

        prompts_dir = Path(os.getenv("AI_PROMPTS_DIR", "data/prompts")).expanduser()
        if not prompts_dir.is_absolute():
            prompts_dir = root_dir / prompts_dir

        def optional_file(setting: str) -> Path | None:
            raw = os.getenv(setting, "").strip()
            if not raw:
                return None
            path = Path(raw).expanduser()
            if not path.is_absolute():
                path = root_dir / path
            if not path.is_file():
                raise ValueError(f"{setting} must point to an existing file: {path}")
            return path

        return cls(
            instagram_caption_file=optional_file("INSTAGRAM_CAPTION_FILE"),
            instagram_cover_image=optional_file("INSTAGRAM_COVER_IMAGE"),
            creators=configured_creators(root_dir),
            prompts_dir=prompts_dir,
            google_api_key=os.getenv("GOOGLE_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite").strip() or "gemini-2.5-flash-lite",
            timeout_seconds=int(os.getenv("TIMEOUT_SECONDS", "180")),
            youtube_selection_mode=os.getenv("YOUTUBE_SELECTION_MODE", "shared").strip().lower() or "shared",
            youtube_posts_per_day=float(os.getenv("YOUTUBE_POSTS_PER_DAY", "").strip() or "0"),
            youtube_start_hour=int(os.getenv("YOUTUBE_SCHEDULE_START_HOUR", "10")),
            youtube_end_hour=int(os.getenv("YOUTUBE_SCHEDULE_END_HOUR", "12")),
            replay_profile=os.getenv("CLIPPER_PROFILE", "default").strip().lower() or "default",
            instagram_insights_api_version=os.getenv("INSTAGRAM_INSIGHTS_API_VERSION", "v24.0").strip() or "v24.0",
            youtube_client_id=os.getenv("YOUTUBE_CLIENT_ID", "").strip(),
            youtube_client_secret=os.getenv("YOUTUBE_CLIENT_SECRET", "").strip(),
            youtube_token_file=youtube_token_file,
            youtube_privacy_status=os.getenv("YOUTUBE_PRIVACY_STATUS", "public").strip().lower() or "public",
            youtube_category_id=os.getenv("YOUTUBE_CATEGORY_ID", "24").strip() or "24",
            s3_bucket_name=s3_bucket_name,
            s3_region=s3_region,
            s3_public_base_url=s3_public_base_url,
            s3_key_prefix=os.getenv("S3_KEY_PREFIX", "processing").strip().strip("/"),
            queue_dir=queue_dir,
            poll_interval_seconds=int(os.getenv("POLL_INTERVAL_SECONDS", "60")),
            ready_stability_seconds=int(os.getenv("READY_STABILITY_SECONDS", "5")),
            instagram_user_id=os.getenv("INSTAGRAM_USER_ID", "").strip(),
            instagram_access_token=os.getenv("INSTAGRAM_ACCESS_TOKEN", "").strip(),
            facebook_app_id=os.getenv("FACEBOOK_APP_ID", "").strip(),
            facebook_app_secret=os.getenv("FACEBOOK_APP_SECRET", "").strip(),
            token_state_file=token_state_file,
            auto_refresh_token=parse_bool(os.getenv("AUTO_REFRESH_TOKEN", "true")),
            refresh_buffer_days=int(os.getenv("REFRESH_BUFFER_DAYS", "10")),
            media_base_url=media_base_url,
            r2_account_id=os.getenv("R2_ACCOUNT_ID", "").strip(),
            r2_access_key_id=os.getenv("R2_ACCESS_KEY_ID", "").strip(),
            r2_secret_access_key=os.getenv("R2_SECRET_ACCESS_KEY", "").strip(),
            r2_bucket_name=os.getenv("R2_BUCKET_NAME", "").strip(),
            r2_public_base_url=r2_public_base_url,
            r2_key_prefix=os.getenv("R2_KEY_PREFIX", "processing").strip().strip("/"),
            caption_prefix=os.getenv("CAPTION_PREFIX", "").strip(),
            streamer_hashtag=os.getenv("STREAMER_HASHTAG", "").strip().lstrip("#"),
            timezone_name=os.getenv("TIMEZONE_NAME", "America/New_York").strip(),
        )
