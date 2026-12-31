from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
import os
from pathlib import Path
import re
import shutil
import uuid
from typing import Any

from clipper_state import ACCOUNT_ID_PATTERN, PROVISIONED_STATUSES

PLATFORMS = ("instagram", "youtube")
SHARED_SCHEDULER_DAG_ID = "clipper_scheduler"
MAX_OVERLAY_IMAGE_BYTES = 4 * 1024 * 1024
OVERLAY_UPLOAD_DIR = Path("/var/lib/airflow/overlay-uploads")
_DATA_URI_PATTERN = re.compile(r"data:image/(png|jpeg);base64,(.*)\Z", re.DOTALL)
_UPLOAD_ID_PATTERN = re.compile(r"[0-9a-f]{32}\Z")


def scheduler_dag_id(account_id: str, platform: str) -> str:
    _validate_dag_id_parts(account_id, platform)
    return f"clipper_scheduler_{account_id}_{platform}"


def publish_clip_dag_id(account_id: str, platform: str) -> str:
    _validate_dag_id_parts(account_id, platform)
    return f"clipper_publish_clip_{account_id}_{platform}"


def youtube_preparation_dag_id(account_id: str) -> str:
    _validate_dag_id_parts(account_id, "youtube")
    return f"clipper_prepare_youtube_{account_id}"


def account_platform_dag_ids(account_id: str) -> tuple[str, ...]:
    if not isinstance(account_id, str) or not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise ValueError("Invalid account identifier.")
    return tuple(publish_clip_dag_id(account_id, platform) for platform in PLATFORMS) + (
        youtube_preparation_dag_id(account_id),
    )


def _validate_dag_id_parts(account_id: str, platform: str) -> None:
    if not isinstance(account_id, str) or not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise ValueError("Invalid account identifier.")
    if not isinstance(platform, str) or platform not in PLATFORMS:
        raise ValueError(f"Unsupported platform: {platform}.")


def account_config_for_run(
    dag_conf: Any,
    params: Any,
    get_account: Callable[[str], dict[str, Any] | None],
) -> dict[str, Any]:
    run_conf = dag_conf if isinstance(dag_conf, dict) else {}
    dag_params = params if isinstance(params, dict) else {}

    config = run_conf.get("account_config")
    if not isinstance(config, dict) or not config:
        config = dag_params.get("account_config")

    if not isinstance(config, dict) or not config:
        account_id = run_conf.get("account_id") or dag_params.get("account_id")
        if not isinstance(account_id, str) or not account_id.strip():
            raise ValueError(
                "Provide a complete account_config, or an account_id already registered in PostgreSQL."
            )
        account = get_account(account_id.strip().lower())
        if account is None:
            raise ValueError(f"Account {account_id} is not registered in PostgreSQL.")
        if account.get("status") not in {"pending", "failed", *PROVISIONED_STATUSES}:
            raise ValueError(f"Account {account_id} is not in a deployable state.")
        config = account.get("config")

    if not isinstance(config, dict) or not config:
        raise ValueError("account_config must be a non-empty object.")
    return config


def _decode_overlay_image(value: Any) -> tuple[bytes, str]:
    if not isinstance(value, str) or not value:
        raise ValueError("Each overlay image must be a base64-encoded PNG or JPEG string.")
    match = _DATA_URI_PATTERN.fullmatch(value)
    if match:
        extension = "png" if match.group(1) == "png" else "jpg"
        encoded = match.group(2)
    else:
        extension = ""
        encoded = value
    max_encoded_bytes = 4 * ((MAX_OVERLAY_IMAGE_BYTES + 2) // 3)
    if len(encoded) > max_encoded_bytes:
        raise ValueError("Each overlay image must be no larger than 4 MiB.")
    try:
        content = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("Overlay images must contain valid base64 data.") from error
    detected_extension = _overlay_extension(content)
    if extension and extension != detected_extension:
        raise ValueError("Overlay image data does not match its data-URI media type.")
    return content, detected_extension


def _overlay_extension(content: bytes) -> str:
    if len(content) > MAX_OVERLAY_IMAGE_BYTES:
        raise ValueError("Each overlay image must be no larger than 4 MiB.")
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if content.startswith(b"\xff\xd8\xff"):
        return "jpg"
    raise ValueError("Overlay images must be PNG or JPEG files.")


def prepare_overlay_upload(
    config: dict[str, Any],
    upload_root: Path = OVERLAY_UPLOAD_DIR,
) -> tuple[dict[str, Any], str | None]:
    prepared = dict(config)
    images = prepared.pop("overlay_images", None)
    if images is None:
        return prepared, None
    if not isinstance(images, dict) or not images:
        raise ValueError("overlay_images must map creator IDs to base64 PNG or JPEG images.")

    account_id = prepared.get("account_id")
    if not isinstance(account_id, str) or not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise ValueError("A valid account_id is required when overlay_images are supplied.")
    creators = prepared.get("creators")
    if not isinstance(creators, list):
        raise ValueError("creators must be a list when overlay_images are supplied.")
    creators_by_id = {
        creator.get("creator_id"): creator
        for creator in creators
        if isinstance(creator, dict) and isinstance(creator.get("creator_id"), str)
    }
    if not set(images).issubset(creators_by_id):
        raise ValueError("overlay_images may only include IDs present in creators.")

    if upload_root.is_symlink():
        raise ValueError("Overlay upload directory must not be a symlink.")
    upload_root.mkdir(parents=True, exist_ok=True)
    upload_id = uuid.uuid4().hex
    upload_dir = upload_root / upload_id
    upload_dir.mkdir(mode=0o700)
    try:
        for creator_id, value in images.items():
            if not isinstance(creator_id, str) or not ACCOUNT_ID_PATTERN.fullmatch(creator_id):
                raise ValueError("overlay_images keys must be valid creator IDs.")
            content, extension = _decode_overlay_image(value)
            creators_by_id[creator_id]["kick_branding_path"] = (
                f"clipper-editor/overlays/kick/accounts/{account_id}/{creator_id}.{extension}"
            )
            image_path = upload_dir / f"{creator_id}.{extension}"
            descriptor = os.open(image_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as image_file:
                image_file.write(content)
                image_file.flush()
                os.fsync(image_file.fileno())
        return prepared, upload_id
    except Exception:
        shutil.rmtree(upload_dir)
        raise


def install_overlay_upload(
    config: dict[str, Any],
    upload_id: str,
    upload_root: Path,
    repo_root: Path,
) -> None:
    if not _UPLOAD_ID_PATTERN.fullmatch(upload_id):
        raise ValueError("Invalid overlay upload identifier.")
    if upload_root.is_symlink():
        raise RuntimeError("Refusing to read overlays through a symlinked upload directory.")
    resolved_upload_root = upload_root.resolve(strict=True)
    upload_dir = resolved_upload_root / upload_id
    if upload_dir.is_symlink() or upload_dir.resolve(strict=True).parent != resolved_upload_root:
        raise RuntimeError("Overlay upload directory is missing or unsafe.")

    account_id = config["account_id"]
    repo_root = repo_root.resolve(strict=True)
    assets_path = repo_root
    for component in ("clipper-editor", "overlays", "kick"):
        assets_path = assets_path / component
        if assets_path.is_symlink():
            raise RuntimeError("Refusing to install overlays through a symlinked asset directory.")
    assets_root = assets_path.resolve(strict=True)
    if repo_root not in assets_root.parents:
        raise RuntimeError("Overlay asset directory resolves outside the application repository.")
    managed_root = assets_root / "accounts"
    if managed_root.is_symlink():
        raise RuntimeError("Refusing to write overlays through a symlinked assets directory.")
    managed_root.mkdir(exist_ok=True)
    account_root = managed_root / account_id
    if account_root.is_symlink():
        raise RuntimeError("Refusing to write overlays through a symlinked account asset directory.")
    account_root.mkdir(exist_ok=True)

    staged_names: set[str] = set()
    for creator in config["creators"]:
        creator_id = creator["creator_id"]
        staged_paths = [
            upload_dir / f"{creator_id}.{extension}"
            for extension in ("png", "jpg")
            if (upload_dir / f"{creator_id}.{extension}").exists()
        ]
        if not staged_paths:
            continue
        if len(staged_paths) != 1:
            raise RuntimeError(f"Creator {creator_id} has multiple uploaded overlay formats.")
        relative = Path(creator["kick_branding_path"])
        expected_parent = Path("clipper-editor") / "overlays" / "kick" / "accounts" / account_id
        if relative.parent != expected_parent or relative.suffix.lower() not in {".png", ".jpg"}:
            raise RuntimeError("Uploaded overlay configuration points outside its managed asset path.")
        name = f"{creator_id}{relative.suffix.lower()}"
        staged_path = staged_paths[0]
        if staged_path.name != name:
            raise RuntimeError(f"Uploaded overlay format does not match creator {creator_id}'s asset path.")
        if staged_path.is_symlink() or not staged_path.is_file():
            raise RuntimeError(f"Uploaded overlay for creator {creator_id} is not a regular file.")
        if staged_path.stat().st_size > MAX_OVERLAY_IMAGE_BYTES:
            raise RuntimeError(f"Uploaded overlay for creator {creator_id} exceeds the 4 MiB limit.")
        content = staged_path.read_bytes()
        extension = _overlay_extension(content)
        if relative.suffix.lower() != f".{extension}":
            raise RuntimeError(f"Uploaded overlay format does not match creator {creator_id}'s asset path.")
        target = account_root / name
        if target.is_symlink():
            raise RuntimeError(f"Refusing to overwrite a symlinked overlay asset: {target}.")
        temporary = account_root / f".{name}.{uuid.uuid4().hex}.tmp"
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            with os.fdopen(descriptor, "wb") as image_file:
                image_file.write(content)
                image_file.flush()
                os.fsync(image_file.fileno())
            os.chown(temporary, 1000, 1000)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        staged_names.add(name)

    actual_names = {path.name for path in upload_dir.iterdir()}
    if actual_names != staged_names:
        raise RuntimeError("Overlay upload contains unexpected or unreferenced files.")
