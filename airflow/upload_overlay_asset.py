from __future__ import annotations

import argparse
import os
from pathlib import Path
import uuid

from clipper_pipeline_setup import MAX_OVERLAY_IMAGE_BYTES, _overlay_extension


def upload_overlay(source: Path, repo_root: Path) -> str:
    if source.is_symlink() or not source.is_file():
        raise ValueError("Overlay source must be a regular file, not a symlink.")
    with source.open("rb") as image:
        content = image.read(MAX_OVERLAY_IMAGE_BYTES + 1)
    extension = _overlay_extension(content)

    root = repo_root.resolve(strict=True)
    directory = root
    for component in ("clipper-editor", "overlays", "kick", "uploads"):
        directory = directory / component
        if directory.is_symlink():
            raise ValueError("Overlay destination must not contain symlinks.")
        directory.mkdir(exist_ok=True)
        if not directory.is_dir():
            raise ValueError("Overlay destination is not a directory.")
    relative = Path("clipper-editor") / "overlays" / "kick" / "uploads" / f"{uuid.uuid4().hex}.{extension}"
    target = root / relative
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(descriptor, "wb") as image:
            image.write(content)
            image.flush()
            os.fsync(image.fileno())
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return relative.as_posix()


def main() -> None:
    parser = argparse.ArgumentParser(description="Install an overlay image outside Airflow DAG-run metadata.")
    parser.add_argument("image", type=Path, help="PNG or JPEG file already uploaded to this host")
    parser.add_argument("--repo-root", type=Path, default=Path("/home/ubuntu/Clipper"))
    args = parser.parse_args()
    print(upload_overlay(args.image, args.repo_root))


if __name__ == "__main__":
    main()
