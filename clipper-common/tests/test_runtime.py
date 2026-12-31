import sys
from types import ModuleType
import unittest
from unittest.mock import MagicMock, patch

from common import runtime, settings
from common.job import current_account, current_job, job


def account_config(**overrides):
    return {
        "account_id": "sample", "instagram_account_name": "Sample", "youtube_account_name": None,
        "instagram_user_id": "123", "timezone": "UTC", "min_gap_minutes": 60,
        "instagram_start_hour": 9, "instagram_end_hour": 17,
        "youtube_start_hour": 10, "youtube_end_hour": 12,
        "creators": [{
            "creator_id": "one", "streamer_name": "One", "streamer_hashtag": "one",
            "instagram_posts_per_day": 2, "youtube_posts_per_day": 1, "source_hashtags": ["one"],
            "lookback_hours": 48, "minimum_view_count": 0, "require_source_kick_branding": False,
        }],
        **overrides,
    }


class LoadRuntimeTests(unittest.TestCase):
    def setUp(self):
        registry = runtime._registry()
        get_account = patch.object(registry, "get_account", create=True)
        self.get_account = get_account.start()
        self.addCleanup(get_account.stop)
        for name, value in (("load_settings", {}), ("load_secrets", {})):
            item = patch.object(runtime, name, return_value=value)
            item.start()
            self.addCleanup(item.stop)

    def register(self, status, **overrides):
        self.get_account.return_value = {"status": status, "config": account_config(**overrides)}

    def test_only_provisioned_accounts_run_except_during_deployment(self):
        for status in ("active", "paused"):
            self.register(status)
            self.assertEqual("sample", runtime.load_runtime("sample").account_id)
        for status in ("pending", "deploying", "disabled", "failed"):
            self.register(status)
            with self.subTest(status=status), self.assertRaisesRegex(RuntimeError, "not active"):
                runtime.load_runtime("sample")
        self.register("deploying")
        self.assertEqual("sample", runtime.load_runtime("sample", allow_deploying=True).account_id)

    def test_unregistered_or_mismatched_account_is_rejected(self):
        self.get_account.return_value = None
        with self.assertRaisesRegex(ValueError, "not registered"):
            runtime.load_runtime("sample")
        self.register("active")
        with self.assertRaisesRegex(RuntimeError, "inconsistent"):
            runtime.load_runtime("other")

    def test_platform_without_an_account_gets_no_quota(self):
        self.register("active")
        loaded = runtime.load_runtime("sample")
        self.assertEqual((2, 0), (loaded.instagram_posts_per_day, loaded.youtube_posts_per_day))


class JobTests(unittest.TestCase):
    def test_nested_job_restores_the_previous_account(self):
        with job("first", account_name="First"):
            with job("second"):
                self.assertEqual("second", current_account())
            self.assertEqual(("first", "First"), (current_account(), current_job().account_name))
        with self.assertRaisesRegex(ValueError, "No account"):
            current_account()

    def test_path_like_account_identifier_is_rejected(self):
        for account_id in ("../other", "", None):
            with self.subTest(account_id=account_id), self.assertRaisesRegex(ValueError, "Invalid account"):
                with job(account_id):
                    pass


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.connection = MagicMock()
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        connect = patch.object(settings.db, "connect", return_value=self.connection)
        connect.start()
        self.addCleanup(connect.stop)

    def test_missing_settings_row_names_the_migrations(self):
        self.cursor.fetchone.return_value = None
        with self.assertRaisesRegex(RuntimeError, "app_settings is empty"):
            settings.load_settings()


class SecretsTests(unittest.TestCase):
    def load(self, get_parameter):
        class ClientError(Exception):
            def __init__(self, code):
                self.response = {"Error": {"Code": code}}

        boto3 = ModuleType("boto3")
        boto3.client = MagicMock()
        boto3.client.return_value.get_parameter.side_effect = lambda **kwargs: get_parameter(ClientError, **kwargs)
        exceptions = ModuleType("botocore.exceptions")
        exceptions.ClientError = ClientError
        modules = {"boto3": boto3, "botocore": ModuleType("botocore"), "botocore.exceptions": exceptions}
        with patch.dict(sys.modules, modules):
            return settings.load_secrets()

    def test_secrets_come_from_ssm_and_absent_ones_are_empty(self):
        def get_parameter(client_error, *, Name, WithDecryption):
            if Name.endswith("/r2-access-key-id"):
                raise client_error("ParameterNotFound")
            return {"Parameter": {"Value": Name.rsplit("/", 1)[-1] + "\n"}}

        secrets = self.load(get_parameter)
        self.assertEqual("google-api-key", secrets["google_api_key"])
        self.assertEqual("", secrets["r2_access_key_id"])

    def test_other_ssm_errors_are_not_treated_as_unset(self):
        def get_parameter(client_error, **kwargs):
            raise client_error("AccessDeniedException")

        with self.assertRaisesRegex(Exception, "") as caught:
            self.load(get_parameter)
        self.assertEqual("AccessDeniedException", caught.exception.response["Error"]["Code"])


if __name__ == "__main__":
    unittest.main()
