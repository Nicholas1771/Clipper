from __future__ import annotations

from datetime import date, datetime, timezone
import sys
import types
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import clipper_state


def valid_creator(**changes: Any) -> dict[str, Any]:
    return {
        "creator_id": "samplecreator",
        "streamer_name": "Sample Creator",
        "streamer_hashtag": "sample",
        "instagram_posts_per_day": 1,
        "instagram_min_posts_per_day": 0,
        "youtube_posts_per_day": 1,
        "youtube_min_posts_per_day": 0,
        "instagram_start_hour": 17,
        "instagram_end_hour": 19,
        "youtube_start_hour": 10,
        "youtube_end_hour": 12,
        "min_gap_minutes": 75,
        "youtube_source_mode": "shared",
        "youtube_source_days": 7,
        "youtube_category_id": "24",
        "source_hashtags": ["sampletag"],
        "lookback_hours": 4,
        "minimum_view_count": 1000,
        "require_source_kick_branding": False,
        "kick_branding_path": "clipper-editor/overlays/kick/sample.png",
        **changes,
    }


def valid_config() -> dict[str, Any]:
    return {
        "account_id": "sampleclips",
        "instagram_account_name": "Sample Clips",
        "youtube_account_name": "SampleTube",
        "instagram_user_id": "123456789",
        "caption_prefix": "Sample",
        "creators": [valid_creator()],
    }


def account_row(config: dict[str, Any], status: str = "active") -> tuple:
    normalized = clipper_state.validate_account_config(config)
    return (*(normalized[column] for column in clipper_state.ACCOUNT_COLUMNS), normalized["creators"], status)


def running_quotas(config: dict[str, Any]) -> list[tuple[str, int, float]]:
    normalized = clipper_state.validate_account_config(config)
    return [
        (creator["id"], creator["instagram_posts_per_day"], creator["youtube_posts_per_day"])
        for creator in clipper_state.effective_creators(normalized)
    ]


class AccountConfigTests(unittest.TestCase):
    def test_active_accounts_include_paused_and_reject_invalid_rows(self) -> None:
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        row = account_row(valid_config(), "paused")
        with patch.object(clipper_state, "connect_state_db", return_value=connection):
            cursor.fetchall.return_value = [row]
            self.assertEqual(["sampleclips"], clipper_state.active_accounts())
            self.assertEqual((["active", "paused"],), cursor.execute.call_args.args[1])
            broken = list(row)
            broken_creators = [dict(item) for item in row[len(clipper_state.ACCOUNT_COLUMNS)]]
            broken_creators[0]["creator_id"] = "bad/id"
            broken[len(clipper_state.ACCOUNT_COLUMNS)] = broken_creators
            cursor.fetchall.return_value = [tuple(broken)]
            with self.assertRaisesRegex(RuntimeError, "sampleclips is invalid"):
                clipper_state.active_accounts()

    def test_platform_without_an_account_name_is_never_published(self) -> None:
        config = valid_config()
        config["youtube_account_name"] = None
        self.assertEqual([("samplecreator", 1, 0.0)], running_quotas(config))
        # The configured quota is kept so naming the account again restores it.
        self.assertEqual(1, clipper_state.validate_account_config(config)["creators"][0]["youtube_posts_per_day"])

        config = valid_config()
        config["instagram_account_name"] = None
        self.assertEqual([("samplecreator", 0, 1.0)], running_quotas(config))

        config["youtube_account_name"] = ""
        with self.assertRaisesRegex(ValueError, "positive quota"):
            clipper_state.validate_account_config(config)

    def test_ranked_youtube_without_instagram_sources_like_instagram(self) -> None:
        config = valid_config()
        config["source_youtube_from_instagram_ranked"] = True
        config["creators"] = [valid_creator(
            youtube_posts_per_day=0.5, youtube_source_mode="instagram_top",
        )]
        ranked = clipper_state.validate_account_config(config)
        self.assertEqual("instagram_top", clipper_state.youtube_selection_mode(ranked))
        self.assertEqual([("samplecreator", 1, 0.5)], running_quotas(config))

        config["instagram_account_name"] = None
        fallback = clipper_state.validate_account_config(config)
        self.assertEqual("shared", clipper_state.youtube_selection_mode(fallback))
        self.assertEqual([("samplecreator", 0, 1.0)], running_quotas(config))

        config = valid_config()
        config["creators"] = [valid_creator(youtube_posts_per_day=0.5)]
        with self.assertRaisesRegex(ValueError, "Fractional"):
            clipper_state.validate_account_config(config)

    def test_same_creator_requires_distinct_flow_names(self) -> None:
        config = valid_config()
        first = config["creators"][0]
        first["flow_name"] = "primary-flow"
        config["creators"].append({
            **first, "flow_name": "secondary-flow",
        })
        normalized = clipper_state.validate_account_config(config)
        self.assertEqual(2, len(normalized["creators"]))
        config["creators"][1]["flow_name"] = config["creators"][0]["flow_name"]
        with self.assertRaisesRegex(ValueError, "flow_name"):
            clipper_state.validate_account_config(config)

    def test_long_legacy_identifiers_generate_valid_flow_name(self) -> None:
        config = valid_config()
        config["account_id"] = "a" * 48
        config["creators"][0]["creator_id"] = "b" * 48
        config["creators"][0].pop("flow_name", None)
        normalized = clipper_state.validate_account_config(config)
        self.assertLessEqual(len(normalized["creators"][0]["flow_name"]), 48)

    def test_creator_columns_become_run_settings(self) -> None:
        config = valid_config()
        config["creators"] = [valid_creator(
            source_hashtags=["one", "two"], download_video_files=True, authorized_download_profiles=["a", "b"],
            kick_branding_path=None,
        )]
        settings = clipper_state.effective_creators(clipper_state.validate_account_config(config))[0]["settings"]
        self.assertEqual("one,two", settings["SOURCE_HASHTAG"])
        self.assertEqual("1000", settings["MINIMUM_VIEW_COUNT"])
        self.assertEqual("4", settings["LOOKBACK_HOURS"])
        self.assertEqual("false", settings["DOWNLOAD_VIDEO_FILES"])
        self.assertEqual("", settings["AUTHORIZED_DOWNLOAD_PROFILES"])
        self.assertNotIn("OVERLAY_IMAGE_PATH", settings)

    def test_disabled_creator_platform_flow_has_no_quota(self) -> None:
        config = valid_config()
        config["creators"][0]["flows"] = {"instagram": False, "youtube": True}
        normalized = clipper_state.validate_account_config(config)
        self.assertEqual(
            [(creator["id"], creator["instagram_posts_per_day"], creator["youtube_posts_per_day"])
             for creator in clipper_state.effective_creators(normalized)],
            [("samplecreator", 0, 1.0)],
        )
        config["creators"][0]["flows"] = {"instagram": False, "youtube": False}
        fully_disabled = clipper_state.validate_account_config(config)
        self.assertEqual([(0, 0.0)], [
            (creator["instagram_posts_per_day"], creator["youtube_posts_per_day"])
            for creator in clipper_state.effective_creators(fully_disabled)
        ])

    def test_lookback_and_minimum_views_are_required_per_creator(self) -> None:
        for column in ("lookback_hours", "minimum_view_count"):
            config = valid_config()
            del config["creators"][0][column]
            with self.subTest(column=column), self.assertRaisesRegex(ValueError, column):
                clipper_state.validate_account_config(config)

    def test_rejects_unknown_keys_in_account_config(self) -> None:
        config = valid_config()
        config["instagram_access_token"] = "must-not-be-stored"
        with self.assertRaisesRegex(ValueError, "Unsupported account configuration keys"):
            clipper_state.validate_account_config(config)

    def test_rejects_unsafe_overlay_paths(self) -> None:
        config = valid_config()
        config["creators"] = [valid_creator(kick_branding_path="data/../secret.png")]
        with self.assertRaisesRegex(ValueError, "repository-relative overlay path"):
            clipper_state.validate_account_config(config)

    def test_rejects_account_names_that_could_escape_the_watermark_filter(self) -> None:
        config = valid_config()
        config["instagram_account_name"] = "x':fontfile=/etc/passwd"
        with self.assertRaisesRegex(ValueError, "instagram_account_name"):
            clipper_state.validate_account_config(config)

    def test_registration_inserts_a_pending_account_and_its_creators(self) -> None:
        connection = MagicMock()
        connection.__enter__.return_value = connection
        cursor = connection.cursor.return_value.__enter__.return_value
        normalized = clipper_state.validate_account_config(valid_config())
        creator_values = tuple(normalized["creators"][0][column] for column in clipper_state.CREATOR_COLUMNS)
        cursor.fetchone.side_effect = [None, creator_values]
        with patch.object(clipper_state, "connect_state_db", return_value=connection):
            clipper_state.register_new_account(valid_config())

        account = next(call for call in cursor.execute.call_args_list
                       if call.args[0].startswith("INSERT INTO clipper.account ("))
        creator = next(call for call in cursor.execute.call_args_list
                       if call.args[0].startswith("INSERT INTO clipper.creator ("))
        self.assertIn("INSERT INTO clipper.account (", account.args[0])
        self.assertIn("'pending'", account.args[0])
        self.assertEqual(len(clipper_state.ACCOUNT_COLUMNS), len(account.args[1]))
        self.assertIn("INSERT INTO clipper.creator", creator.args[0])
        self.assertEqual("samplecreator", creator.args[1][0])
        flow = next(call for call in cursor.execute.call_args_list
                    if call.args[0].startswith("INSERT INTO clipper.account_creator_flow"))
        self.assertEqual(("sampleclips", "samplecreator"), flow.args[1][:2])

    def test_registration_is_idempotent_and_only_revives_failed_accounts(self) -> None:
        for status, statements in (("active", 1), ("paused", 1), ("failed", 2)):
            connection = MagicMock()
            connection.__enter__.return_value = connection
            cursor = connection.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = account_row(valid_config(), status)
            with self.subTest(status=status), \
                 patch.object(clipper_state, "connect_state_db", return_value=connection):
                clipper_state.register_new_account(valid_config())
                self.assertEqual(statements, cursor.execute.call_count)
                changed = valid_config()
                changed["creators"][0]["min_gap_minutes"] = 80
                with self.assertRaisesRegex(ValueError, "already registered"):
                    clipper_state.register_new_account(changed)


class ClipRunStateTests(unittest.TestCase):
    def test_next_youtube_slot_only_uses_platform_schedule(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        when = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
        cursor.fetchone.return_value = (when,)
        with patch.object(clipper_state, "connect_state_db", return_value=connection):
            self.assertEqual(when, clipper_state.get_next_scheduled_slot("sample", when, platform="youtube"))
        query, values = cursor.execute.call_args.args
        self.assertNotIn("youtube_replay", query)
        self.assertEqual(("youtube-%", "youtube"), values[-2:])
        connection.close.assert_called_once()

    def test_ad_hoc_clip_run_is_unique_and_platform_scoped(self):
        connection = MagicMock()
        connection.__enter__.return_value = connection
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = None
        extras = types.ModuleType("psycopg2.extras")
        extras.Json = lambda value: value  # type: ignore[attr-defined]
        psycopg2 = types.ModuleType("psycopg2")
        psycopg2.extras = extras  # type: ignore[attr-defined]
        with patch.dict(sys.modules, {"psycopg2": psycopg2, "psycopg2.extras": extras}), \
             patch.object(clipper_state, "connect_state_db", return_value=connection):
            run_id = clipper_state.create_ad_hoc_clip_run(
                account_id="sampleclips",
                local_date=date(2026, 10, 14),
                slot_at=datetime(2026, 10, 14, 17, tzinfo=timezone.utc),
                creator_id="samplecreator",
                creator_name="Sample Creator",
                platform="instagram",
            )

        self.assertRegex(run_id, r"^sampleclips-20261014-platform-adhoc-[0-9a-f]{32}$")
        query, values = cursor.execute.call_args.args
        self.assertIn("'clip', 'queued'", query)
        self.assertEqual("sampleclips", values[1])
        self.assertEqual("instagram", values[5])


if __name__ == "__main__":
    unittest.main()
