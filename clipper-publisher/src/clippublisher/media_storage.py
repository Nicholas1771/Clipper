from __future__ import annotations

from pathlib import Path
from urllib.parse import quote, urljoin

import boto3

from clippublisher.config import AppConfig
from clippublisher.models import QueueItem


def _relative_media_path(config: AppConfig, item: QueueItem, path: Path) -> str:
    try:
        return path.relative_to(config.queue_dir).as_posix()
    except ValueError:
        return path.relative_to(item.run_dir.parent).as_posix()


def is_r2_enabled(config: AppConfig) -> bool:
    return all(
        [
            config.r2_account_id,
            config.r2_access_key_id,
            config.r2_secret_access_key,
            config.r2_bucket_name,
            config.r2_public_base_url,
        ]
    )


def is_s3_enabled(config: AppConfig) -> bool:
    return bool(config.s3_bucket_name and config.s3_region)


def is_remote_storage_enabled(config: AppConfig) -> bool:
    return is_r2_enabled(config) or is_s3_enabled(config)


def validate_instagram_media(config: AppConfig) -> None:
    if not config.media_base_url and not is_remote_storage_enabled(config):
        raise ValueError("Instagram publishing requires a configured public media URL or remote media storage.")


def upload_video_and_get_url(config: AppConfig, item: QueueItem) -> str:
    return upload_media_and_get_url(config, item, item.video_path, content_type="video/mp4")


def upload_media_and_get_url(config: AppConfig, item: QueueItem, path: Path, *, content_type: str) -> str:
    relative_path = _relative_media_path(config, item, path)
    if is_r2_enabled(config):
        bucket = config.r2_bucket_name
        prefix = config.r2_key_prefix
        region_name = "auto"
        endpoint_url = f"https://{config.r2_account_id}.r2.cloudflarestorage.com"
        client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=config.r2_access_key_id,
            aws_secret_access_key=config.r2_secret_access_key,
            region_name=region_name,
        )
        public_base_url = config.r2_public_base_url.rstrip("/")
    elif is_s3_enabled(config):
        bucket = config.s3_bucket_name
        prefix = config.s3_key_prefix
        client = boto3.client("s3", region_name=config.s3_region)
        public_base_url = config.s3_public_base_url.rstrip("/") or (
            f"https://{bucket}.s3.{config.s3_region}.amazonaws.com"
        )
    else:
        raise ValueError("Neither R2 nor S3 media storage is configured.")

    key = f"{prefix}/{relative_path}" if prefix else relative_path
    key = key.lstrip("/")

    with path.open("rb") as handle:
        client.upload_fileobj(
            handle,
            bucket,
            key,
            ExtraArgs={"ContentType": content_type},
        )

    encoded_key = "/".join(quote(part) for part in key.split("/"))
    return urljoin(f"{public_base_url}/", encoded_key)
