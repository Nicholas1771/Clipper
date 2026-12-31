from __future__ import annotations

from pathlib import Path
from unittest import mock

import psycopg2

from clippublisher import queue as queue_module
from common import db, run_state_store
from common.job import job
from common.runtime import Runtime

QUEUE_STATES: dict[str, dict] = {}
STAGE_STATES: dict[tuple[str, str], dict] = {}
REPLAY_PLANS: dict[str, dict] = {}
REPLAY_HISTORIES: dict[str, dict] = {}


def install_postgres_state(test_case, replay_module=None):
    QUEUE_STATES.clear()
    STAGE_STATES.clear()
    REPLAY_PLANS.clear()
    REPLAY_HISTORIES.clear()
    test_case.enterContext(job("test"))
    # Anything not faked below must fail to connect instead of reaching a real database.
    test_case.enterContext(mock.patch.object(
        db, "connect", side_effect=psycopg2.OperationalError("unit tests have no database"),
    ))

    def load_queue(_account, run_id):
        return dict(QUEUE_STATES.get(run_id, {}))

    def save_queue(_account, run_id, phase, payload):
        QUEUE_STATES[run_id] = {**payload, "phase": phase}

    def load_stage(_account, run_id, stage):
        return dict(STAGE_STATES.get((run_id, stage), {}))

    def save_stage(_account, run_id, stage, status, payload):
        STAGE_STATES[(run_id, stage)] = {**payload, "status": status}

    patch_targets = [
        (run_state_store, "load_queue_state", load_queue),
        (run_state_store, "save_queue_state", save_queue),
        (run_state_store, "load_stage_state", load_stage),
        (run_state_store, "save_stage_state", save_stage),
        (queue_module, "load_queue_state", load_queue),
        (queue_module, "save_queue_state", save_queue),
        (queue_module, "save_stage_state", save_stage),
    ]
    if replay_module is not None:
        patch_targets.extend([
            (replay_module, "load_plan", lambda: REPLAY_PLANS.get("test")),
            (replay_module, "save_plan", lambda payload: REPLAY_PLANS.update({"test": payload})),
            (replay_module, "load_history", lambda: REPLAY_HISTORIES.get("test", {"version": 1, "entries": []})),
            (replay_module, "save_history", lambda payload: REPLAY_HISTORIES.update({"test": payload})),
        ])
    for target, name, replacement in patch_targets:
        test_case.enterContext(mock.patch.object(target, name, side_effect=replacement))

    STAGE_STATES[("scheduler", "scheduler")] = {
        "phase": "edited", "platforms": ["instagram"], "slot_index": 0,
        "total_slots": 1, "completed_slots": 0,
    }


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
        creators=(),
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


def register_run(run_id: str, *, phase="edited", creator_snapshot=None):
    QUEUE_STATES[run_id] = {
        "phase": phase,
        "creator_snapshot": creator_snapshot or {
            "name": "sample",
            "display_name": "Sample",
            "settings": {"STREAMER_NAME": "Sample", "STREAMER_HASHTAG": "sample"},
        },
    }
