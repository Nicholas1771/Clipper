from __future__ import annotations

from datetime import date, datetime, timezone
import os
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "airflow", ROOT / "clipper-publisher", ROOT / "clipper-common" / "src"):
    sys.path.insert(0, str(path))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import clipper_adhoc
import clipper_platform_accounts
import clipper_platform_activation as activation
import clipper_preflight
import clipper_schedule_utils
import clipper_state
from common.job import job
from common.runtime import load_runtime
from common.settings import load_settings
from test_clipper_state import valid_config


@unittest.skipUnless(os.environ.get("CLIPPER_TEST_DATABASE"), "Requires an isolated PostgreSQL test database")
class AccountRegistryIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database = os.environ["CLIPPER_TEST_DATABASE"]
        if not re.fullmatch(r"clipper_registry_test_[a-f0-9]{32}", database) or os.environ.get("CLIPPER_STATE_DB") != database:
            raise RuntimeError("Tests require an isolated registry test database.")

    def add_account(self, account_id: str, *, status: str):
        config = valid_config()
        config["account_id"] = account_id
        config["instagram_account_name"] = f"ig_{account_id}"
        config["youtube_account_name"] = f"yt_{account_id}"
        clipper_state.register_new_account(config)
        self.set_status(account_id, status)

    def execute(self, query: str, values: tuple = ()):
        connection = clipper_state.connect_state_db()
        try:
            with connection, connection.cursor() as cursor:
                cursor.execute(query, values)
        finally:
            connection.close()

    def set_status(self, account_id: str, status: str):
        self.execute("UPDATE clipper.account SET status = %s WHERE account_id = %s", (status, account_id))

    def configure_publishing(self):
        # The airflow role can only read app_settings.
        settings = {
            **load_settings(), "facebook_app_id": "app", "youtube_client_id": "client",
            "media_base_url": "https://example.invalid",
        }
        settings_patch = patch("common.runtime.load_settings", return_value=settings)
        settings_patch.start()
        self.addCleanup(settings_patch.stop)
        secrets = dict.fromkeys(
            ("facebook_app_secret", "youtube_client_secret", "google_api_key", "litescrape_api_key"), "secret")
        secrets.update(dict.fromkeys(("r2_access_key_id", "r2_secret_access_key"), ""))
        patcher = patch("common.runtime.load_secrets", return_value=secrets)
        patcher.start()
        self.addCleanup(patcher.stop)

    def preflight(self, account_id: str):
        runtime = load_runtime(account_id, allow_deploying=True)
        with job(account_id, account_name=runtime.account_name), \
             patch("clippublisher.token_manager.resolve_publish_access_token") as resolve:
            clipper_preflight.check_publishing(runtime)
        return resolve

    def test_preflight_reads_the_stored_credentials(self):
        import set_credentials

        self.configure_publishing()
        account = "provision" + uuid4().hex[:12]
        self.add_account(account, status="deploying")
        try:
            with self.assertRaisesRegex(ValueError, "Instagram.*missing from PostgreSQL"):
                self.preflight(account)
            for platform, payload in (
                ("instagram", '{"access_token": "instagram"}'),
                ("youtube", '{"refresh_token": "youtube"}'),
            ):
                with patch.object(sys, "argv", ["set_credentials", account, platform]), \
                     patch.object(set_credentials, "getpass", return_value=payload):
                    set_credentials.main()
            self.preflight(account).assert_called_once()
        finally:
            self.set_status(account, "disabled")

    def test_selects_database_accounts_and_creates_ad_hoc_run(self):
        suffix = uuid4().hex[:12]
        active = "active" + suffix
        disabled = "disabled" + suffix
        self.add_account(active, status="active")
        self.add_account(disabled, status="disabled")
        self.assertIn(active, clipper_schedule_utils.selected_accounts("all"))
        self.assertNotIn(disabled, clipper_schedule_utils.selected_accounts("all"))
        self.assertIn(active, clipper_platform_accounts.load_platform_accounts())
        self.assertNotIn(disabled, clipper_platform_accounts.load_platform_accounts())
        with self.assertRaisesRegex(ValueError, "not active"):
            clipper_adhoc.create_run(disabled, "samplecreator", "instagram")
        run_id = clipper_adhoc.create_run(active, "samplecreator", "instagram")
        run = clipper_state.get_clip_run(run_id)
        self.assertEqual(active, run["account_id"])
        self.assertEqual("samplecreator", run["creator_id"])
        self.assertEqual("Sample Creator", run["creator_name"])
        self.assertEqual("instagram", run["platform"])
        self.assertEqual("queued", run["stage"])

    def test_disabled_creator_flow_removes_it_from_runtime_and_ad_hoc_work(self):
        account = "flow" + uuid4().hex[:12]
        self.add_account(account, status="active")
        self.execute(
            "UPDATE clipper.account_creator_flow SET instagram_enabled = false "
            "WHERE account_id = %s AND creator_id = 'samplecreator'",
            (account,),
        )
        runtime = load_runtime(account)
        self.assertEqual(0, runtime.instagram_posts_per_day)
        with self.assertRaisesRegex(ValueError, "not configured"):
            clipper_adhoc.create_run(account, "samplecreator", "instagram")
        self.execute(
            "UPDATE clipper.account_creator_flow SET instagram_enabled = true "
            "WHERE account_id = %s AND creator_id = 'samplecreator'",
            (account,),
        )
        self.assertEqual(1, load_runtime(account).instagram_posts_per_day)

    def test_global_creator_can_have_independent_account_pipelines(self):
        first = "first" + uuid4().hex[:12]
        second = "second" + uuid4().hex[:12]
        self.add_account(first, status="active")
        self.add_account(second, status="active")
        with clipper_state.connect_state_db() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM clipper.creator WHERE creator_id = 'samplecreator'")
            self.assertEqual(1, cursor.fetchone()[0])
            cursor.execute(
                "SELECT account_id FROM clipper.account_creator_flow "
                "WHERE creator_id = 'samplecreator' AND account_id = ANY(%s) ORDER BY account_id",
                ([first, second],),
            )
            self.assertEqual(sorted((first, second)), [row[0] for row in cursor.fetchall()])

    def test_stop_start_and_activation_use_the_account_row(self):
        account = "dynamic" + uuid4().hex[:12]
        self.add_account(account, status="active")
        try:
            self.assertEqual([account], clipper_state.set_accounts_paused([account], True))
            self.assertEqual("paused", clipper_state.get_account(account)["status"])
            self.assertIn(account, clipper_platform_accounts.load_platform_accounts())
            with self.assertRaisesRegex(RuntimeError, "is stopped"):
                clipper_adhoc.create_run(account, "samplecreator", "instagram")
            self.assertEqual([account], clipper_state.set_accounts_paused([account], False))
            self.assertEqual("active", clipper_state.get_account(account)["status"])
            connection = clipper_state.connect_state_db()
            try:
                with connection, connection.cursor() as cursor:
                    self.assertFalse(clipper_state.platform_is_stopped(cursor, account, "youtube"))
                    cursor.execute("UPDATE clipper.account SET youtube_account_name = NULL WHERE account_id = %s",
                                   (account,))
                    self.assertTrue(clipper_state.platform_is_stopped(cursor, account, "youtube"))
                    self.assertFalse(clipper_state.platform_is_stopped(cursor, account, "instagram"))
            finally:
                connection.close()

            self.assertFalse(clipper_state.platform_workflows_active(account, date(2030, 1, 1)))
            with patch.object(activation, "selected_accounts", return_value=[account]), \
                 patch.object(activation, "account_configs",
                              return_value={account: MagicMock(timezone_name="UTC")}):
                result = activation.schedule_cutover(account, datetime(2026, 12, 29, tzinfo=timezone.utc))
            self.assertEqual("2026-12-30", result[0]["start_date"])
            self.assertTrue(clipper_state.platform_workflows_active(account, date(2026, 12, 30)))
        finally:
            self.set_status(account, "disabled")


if __name__ == "__main__":
    unittest.main()
