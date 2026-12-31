from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
for path in ("airflow", "clipper-common/src", "clipper-publisher/src"):
    sys.path.insert(0, str(ROOT / path))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import clipper_preflight
import clipper_state
from common import runtime as runtime_module
from test_clipper_state import valid_config


class LoadRuntimeTests(unittest.TestCase):
    def test_requires_a_provisioned_matching_account(self):
        config = valid_config()
        for registered, allow_deploying, allowed in (
            (None, False, False),
            ({"status": "disabled", "config": config}, False, False),
            ({"status": "deploying", "config": config}, False, False),
            ({"status": "deploying", "config": config}, True, True),
            ({"status": "paused", "config": config}, False, True),
            ({"status": "active", "config": {**config, "account_id": "other"}}, False, False),
        ):
            with self.subTest(registered=registered and registered["status"], allow_deploying=allow_deploying), \
                 patch.object(clipper_state, "get_account", return_value=registered), \
                 patch.object(runtime_module, "load_settings", return_value={}), \
                 patch.object(runtime_module, "load_secrets", return_value={}):
                if allowed:
                    runtime = runtime_module.load_runtime("sampleclips", allow_deploying=allow_deploying)
                    self.assertEqual("sampleclips", runtime.account_id)
                else:
                    with self.assertRaises((ValueError, RuntimeError)):
                        runtime_module.load_runtime("sampleclips", allow_deploying=allow_deploying)


class PublishingPreflightTests(unittest.TestCase):
    def check(self, *, instagram=1, youtube=1.0, instagram_token="token", youtube_token="token",
              youtube_client_secret="secret"):
        publisher = SimpleNamespace(
            instagram_user_id="1", facebook_app_id="app", facebook_app_secret="secret",
            youtube_client_id="client", youtube_client_secret=youtube_client_secret,
        )
        runtime = SimpleNamespace(instagram_posts_per_day=instagram, youtube_posts_per_day=youtube)
        configs = ("clipscheduler", "clipsourcer", "clipai", "clipeditor")
        stubs = [patch(f"{name}.config.AppConfig.from_runtime") for name in configs]
        for stub in stubs:
            stub.start()
            self.addCleanup(stub.stop)
        with patch("clippublisher.config.AppConfig.from_runtime", return_value=publisher), \
             patch("common.credential_store.load_instagram_state", return_value={"access_token": instagram_token}), \
             patch("common.credential_store.load_youtube_state",
                   return_value={"refresh_token": youtube_token}) as youtube_state, \
             patch("clippublisher.media_storage.validate_instagram_media"), \
             patch("clippublisher.token_manager.resolve_publish_access_token"):
            clipper_preflight.check_publishing(runtime)
        return youtube_state

    def test_only_publishing_platforms_need_credentials(self):
        self.check(youtube=0, youtube_token="", youtube_client_secret="").assert_not_called()
        self.check(instagram=0, instagram_token="")

    def test_missing_credentials_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Instagram.*missing from PostgreSQL"):
            self.check(instagram_token=True)
        with self.assertRaisesRegex(ValueError, "YouTube publishing configuration"):
            self.check(youtube_client_secret="")
        with self.assertRaisesRegex(ValueError, "YouTube.*missing from PostgreSQL"):
            self.check(youtube_token="")


if __name__ == "__main__":
    unittest.main()
