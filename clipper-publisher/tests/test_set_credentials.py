from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from common.job import current_job
from state_fakes import make_runtime

spec = importlib.util.spec_from_file_location("set_credentials", Path(__file__).resolve().parents[1] / "set_credentials.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class SetCredentialsTests(unittest.TestCase):
    def test_saves_valid_credential_for_selected_account(self):
        accounts = []
        with patch.object(sys, "argv", ["set_credentials", "sample", "youtube"]), \
             patch.object(module, "getpass", return_value='{"refresh_token":"token"}'), \
             patch.object(module, "save_youtube_state",
                          side_effect=lambda payload: accounts.append(current_job().account_id)) as save:
            module.main()
        save.assert_called_once_with({"refresh_token": "token"})
        self.assertEqual(["sample"], accounts)
        self.assertEqual("", current_job().account_id)

    def test_instagram_authorize_exchanges_hidden_token_for_the_selected_account(self):
        calls = []
        runtime = make_runtime(Path(__file__).resolve().parent)
        with patch.object(sys, "argv", ["set_credentials", "sample", "instagram", "--authorize"]), \
             patch.object(module, "getpass", return_value=" new-user-token "), \
             patch("common.runtime.load_runtime", return_value=runtime) as load, \
             patch("clippublisher.config.resolve_media_base_url",
                   side_effect=AssertionError("tunnel must not start")), \
             patch("clippublisher.token_manager.replace_access_token",
                   side_effect=lambda config, token: calls.append(
                       (current_job().account_id, config.instagram_user_id, config.facebook_app_secret, token))), \
             patch.object(module, "save_instagram_state") as save_pasted:
            module.main()
        load.assert_called_once_with("sample")
        self.assertEqual([("sample", "ig-1", "app-secret", "new-user-token")], calls)
        save_pasted.assert_not_called()

    def test_youtube_authorize_runs_oauth_with_the_stored_client(self):
        calls = []
        with patch.object(sys, "argv", ["set_credentials", "sample", "youtube", "--authorize"]), \
             patch("common.runtime.load_runtime", return_value=SimpleNamespace(
                 account={"youtube_client_id": "client"}, settings={},
             )), \
             patch("common.settings.load_secrets", return_value={"youtube_client_secret": "secret"}), \
             patch("clippublisher.youtube_auth.run_youtube_auth",
                   side_effect=lambda config: calls.append(
                       (current_job().account_id, config.youtube_client_id, config.youtube_client_secret))), \
             patch.object(module, "getpass") as prompt:
            module.main()
        self.assertEqual([("sample", "client", "secret")], calls)
        prompt.assert_not_called()

    def test_invalid_account_is_rejected_before_prompting(self):
        with patch.object(sys, "argv", ["set_credentials", "../other", "youtube"]), \
             patch.object(module, "getpass") as prompt:
            with self.assertRaisesRegex(ValueError, "account identifier"):
                module.main()
        prompt.assert_not_called()

    def test_rejects_invalid_credentials_before_saving(self):
        for value in ("not json", "[]", '{"access_token":false}', '{"access_token":"  "}'):
            with self.subTest(value=value), patch.object(sys, "argv", ["set_credentials", "sample", "instagram"]), \
                 patch.object(module, "getpass", return_value=value), \
                 patch.object(module, "save_instagram_state") as save:
                with self.assertRaises(ValueError):
                    module.main()
                save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
