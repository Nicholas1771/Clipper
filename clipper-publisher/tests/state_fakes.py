from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import psycopg2

from common import db, run_store
from common.creators import Creator
from common.job import job
from common.runtime import Runtime

RUNS: dict[str, dict] = {}
REPLAY_SLOTS: dict[str, dict] = {}
CREATOR = Creator("sample", 1, 1.0, {"STREAMER_NAME": "Sample", "STREAMER_HASHTAG": "sample"})


def install_postgres_state(test_case):
    RUNS.clear()
    REPLAY_SLOTS.clear()
    test_case.enterContext(job("test", run_id="current"))
    # Anything not faked below must fail to connect instead of reaching a real database.
    test_case.enterContext(mock.patch.object(
        db, "connect", side_effect=psycopg2.OperationalError("unit tests have no database"),
    ))

    def all_runs():
        return [*RUNS.values(), *REPLAY_SLOTS.values()]

    def get_run(run_id):
        # "current" is the run of the most recently registered queue folder.
        if run_id == "current" and RUNS:
            return dict(list(RUNS.values())[-1])
        return next((dict(run) for run in all_runs() if run["run_id"] == run_id), None)

    def folder_runs(account=None):
        return {name: dict(run) for name, run in RUNS.items()}

    def update_run(run_id, **changes):
        for run in all_runs():
            if run["run_id"] == run_id:
                run.update({key: value for key, value in changes.items() if value is not None})

    def used_youtube_runs(_account):
        used = [
            dict(run) for run in all_runs()
            if run["platform"] == "youtube" and run["source_clip_id"] and run["stage"] in run_store.USED_STAGES
        ]
        return sorted(used, key=lambda run: run["slot_at"])

    def replay_runs(_account, day):
        slots = [dict(run) for run in REPLAY_SLOTS.values() if run["local_date"] == day.isoformat()]
        return sorted(slots, key=lambda run: run["slot_at"])

    def set_replay_clip(run_id, pick):
        REPLAY_SLOTS[run_id].update(
            source_clip_id=pick["clip_id"], queue_run_dir=pick["queue_run_dir"],
            creator_id=pick["creator_id"], creator_name=pick["creator_name"],
        )

    def assign_replay_clips(picks):
        for run_id, pick in picks.items():
            run = REPLAY_SLOTS[run_id]
            if run["stage"] not in {"pending", "queued"} or run["source_clip_id"]:
                continue
            if pick is None:
                run["stage"] = "skipped"
            else:
                set_replay_clip(run_id, pick)

    def release_clip(run_id):
        REPLAY_SLOTS[run_id].update(source_clip_id=None, queue_run_dir=None)

    for name, replacement in (
        ("get_run", get_run), ("folder_runs", folder_runs), ("update_run", update_run),
        ("used_youtube_runs", used_youtube_runs), ("replay_runs", replay_runs),
        ("assign_replay_clips", assign_replay_clips), ("set_replay_clip", set_replay_clip),
        ("release_clip", release_clip),
    ):
        test_case.enterContext(mock.patch.object(run_store, name, side_effect=replacement))


def make_runtime(repo_root: Path, *, account=None, settings=None) -> Runtime:
    return Runtime(
        account={
            "account_id": "sample", "instagram_account_name": "Sample", "youtube_account_name": None,
            "instagram_user_id": "ig-1", "queue_dir": "queue", "timezone": "UTC", "caption_prefix": None,
            "youtube_privacy_status": "public", "youtube_category_id": "24",
            "youtube_start_hour": 10, "youtube_end_hour": 12,
            "instagram_caption_file": None, "instagram_cover_image": None,
            **(account or {}),
        },
        creators=(CREATOR,),
        settings={
            "ready_stability_seconds": 0, "facebook_app_id": "app", "youtube_client_id": "client",
            "media_base_url": "", "r2_account_id": "", "r2_bucket_name": "", "r2_public_base_url": "",
            "r2_key_prefix": "processing", "s3_bucket_name": "", "s3_region": "", "s3_public_base_url": "",
            "s3_key_prefix": "processing", "instagram_insights_api_version": "v24.0",
            "gemini_model": "gemini-2.5-flash-lite", "gemini_timeout_seconds": 180,
            **(settings or {}),
        },
        secrets={
            "facebook_app_secret": "app-secret", "youtube_client_secret": "client-secret",
            "r2_access_key_id": "", "r2_secret_access_key": "", "google_api_key": "",
        },
        repo_root=repo_root,
    )


def register_run(name: str, *, stage="publisher", **changes):
    RUNS.pop(name, None)
    RUNS[name] = {
        "run_id": name, "account_id": "test", "slot_key": "instagram-000",
        "slot_at": datetime(2026, 10, 14, 12, tzinfo=timezone.utc), "kind": "clip", "stage": stage,
        "platform": "instagram", "creator_id": "sample", "creator_name": "Sample", "queue_run_dir": name,
        "source_clip_id": None, "post_id": None, "post_url": None, "published_at": None, "error": None,
        "local_date": "2026-10-14",
        **changes,
    }
