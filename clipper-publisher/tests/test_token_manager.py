import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import requests

from clippublisher import token_manager


class TokenReplacementTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "token.json"
        self.path.write_text('{"access_token": "old"}', encoding="utf-8")
        self.original = self.path.read_bytes()
        self.saved_state = {"access_token": "old"}
        load_state = mock.patch.object(
            token_manager, "load_instagram_state", side_effect=lambda: dict(self.saved_state)
        )
        def save(payload):
            self.saved_state.update(payload)
            # Mirrored to the file so "unchanged" assertions notice any save.
            self.path.write_text(json.dumps(payload), encoding="utf-8")

        save_state = mock.patch.object(token_manager, "save_instagram_state", side_effect=save)
        load_state.start()
        save_state.start()
        self.addCleanup(load_state.stop)
        self.addCleanup(save_state.stop)
        self.config = SimpleNamespace(
            facebook_app_id="123", facebook_app_secret="secret",
            instagram_user_id="ig-1",
        )
        self.debug = {
            "is_valid": True, "app_id": "123", "type": "USER", "expires_at": 4102444800,
            "scopes": [
                "instagram_basic", "instagram_content_publish",
                "pages_read_engagement", "pages_show_list",
            ],
        }
        self.page_debug = {
            "is_valid": True, "app_id": "123", "type": "PAGE", "expires_at": 0,
            "scopes": self.debug["scopes"],
        }
        self.page_response = SimpleNamespace(
            status_code=200,
            json=lambda: {
                "data": [{
                    "id": "page-1",
                    "access_token": "page-token",
                    "instagram_business_account": {"id": "ig-1"},
                }]
            },
        )

    def test_replacement_overrides_old_state_and_auto_refresh_setting(self):
        with mock.patch.object(
            token_manager, "_debug_token", side_effect=[self.debug, self.page_debug],
        ) as debug, \
             mock.patch.object(token_manager, "_token_request", return_value=self.page_response), \
             mock.patch.object(token_manager, "_exchange_for_long_lived") as exchange:
            result = token_manager.replace_access_token(self.config, " new ")
        self.assertEqual(result, "page-token")
        exchange.assert_not_called()
        self.assertEqual(debug.call_args_list, [mock.call(self.config, "new"), mock.call(self.config, "page-token")])
        saved = self.saved_state
        self.assertEqual(saved["access_token"], "page-token")
        self.assertEqual(saved["source"], "page_access_token")
        self.assertEqual(saved["token_type"], "PAGE")
        self.assertEqual(saved["page_id"], "page-1")
        self.assertNotIn("expires_at", saved)

    def test_short_lived_user_token_is_exchanged_before_page_lookup(self):
        short_user = {
            **self.debug,
            "expires_at": int((token_manager.datetime.now(token_manager.timezone.utc)
                               + token_manager.timedelta(hours=1)).timestamp()),
        }
        long_user = {
            **self.debug,
            "expires_at": int((token_manager.datetime.now(token_manager.timezone.utc)
                               + token_manager.timedelta(days=60)).timestamp()),
        }
        with mock.patch.object(
            token_manager, "_debug_token", side_effect=[short_user, long_user, self.page_debug],
        ) as debug, \
             mock.patch.object(token_manager, "_token_request", return_value=self.page_response), \
             mock.patch.object(
                 token_manager, "_exchange_for_long_lived",
                 return_value=("long-lived-user", token_manager.MIN_LONG_LIVED_TOKEN_SECONDS + 3600),
             ) as exchange:
            result = token_manager.replace_access_token(self.config, "short-user")
        self.assertEqual(result, "page-token")
        exchange.assert_called_once_with(self.config, "short-user")
        self.assertEqual(debug.call_args_list, [
            mock.call(self.config, "short-user"),
            mock.call(self.config, "long-lived-user"),
            mock.call(self.config, "page-token"),
        ])

    def test_user_token_without_scheduled_expiry_is_not_exchanged(self):
        non_expiring_user = {**self.debug, "expires_at": 0}
        with mock.patch.object(
            token_manager, "_debug_token", side_effect=[non_expiring_user, self.page_debug],
        ), \
             mock.patch.object(token_manager, "_token_request", return_value=self.page_response), \
             mock.patch.object(token_manager, "_exchange_for_long_lived") as exchange:
            result = token_manager.replace_access_token(self.config, "non-expiring-user")
        self.assertEqual(result, "page-token")
        exchange.assert_not_called()

    def test_expiring_page_token_does_not_replace_saved_state(self):
        finite_expiry = int((token_manager.datetime.now(token_manager.timezone.utc)
                             + token_manager.timedelta(days=60)).timestamp())
        with mock.patch.object(
            token_manager, "_debug_token", side_effect=[self.debug, {**self.page_debug, "expires_at": finite_expiry}],
        ), \
             mock.patch.object(token_manager, "_token_request", return_value=self.page_response):
            with self.assertRaisesRegex(RuntimeError, "scheduled expiry"):
                token_manager.replace_access_token(self.config, "new-user")
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_short_lived_exchange_preserves_saved_token(self):
        short_user = {
            **self.debug,
            "expires_at": int((token_manager.datetime.now(token_manager.timezone.utc)
                               + token_manager.timedelta(hours=1)).timestamp()),
        }
        with mock.patch.object(token_manager, "_debug_token", return_value=short_user), \
             mock.patch.object(token_manager, "_exchange_for_long_lived", return_value=("short-lived", 3600)):
            with self.assertRaisesRegex(RuntimeError, "less than 30 days"):
                token_manager.replace_access_token(self.config, "new")
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_resolve_validates_page_token_without_expiry_writes_or_exchange(self):
        expiring_debug = {
            "is_valid": True,
            "app_id": "123",
            "type": "PAGE",
            "expires_at": int((token_manager.datetime.now(token_manager.timezone.utc)
                               + token_manager.timedelta(days=5)).timestamp()),
        }
        with mock.patch.object(token_manager, "_debug_token", return_value=expiring_debug), \
             mock.patch.object(token_manager, "_exchange_for_long_lived") as exchange, \
             mock.patch.object(token_manager.logger, "warning") as warning:
            result = token_manager.resolve_publish_access_token(self.config)
        self.assertEqual(result, "old")
        exchange.assert_not_called()
        warning.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_resolve_rejects_invalid_user_token_before_publish(self):
        with mock.patch.object(token_manager, "_debug_token", return_value=self.debug):
            with self.assertRaisesRegex(token_manager.InstagramTokenError, "not a Facebook Page token"):
                token_manager.resolve_publish_access_token(self.config)

    def test_resolve_requires_credentials_to_validate_token(self):
        self.config.facebook_app_secret = ""
        with self.assertRaisesRegex(token_manager.InstagramTokenError, "required to validate"):
            token_manager.resolve_publish_access_token(self.config)

    def test_missing_postgres_token_does_not_fall_back_to_environment_config(self):
        self.saved_state.clear()
        with self.assertRaisesRegex(ValueError, "stored in PostgreSQL"):
            token_manager.resolve_publish_access_token(self.config)

    def test_valid_page_token_keeps_page_metadata_and_does_not_exchange(self):
        state = {
            "access_token": "page-token",
            "source": "page_access_token",
            "token_type": "PAGE",
            "page_id": "page-1",
        }
        self.saved_state = state
        page_debug = {**self.page_debug, "app_id": "123"}
        with mock.patch.object(token_manager, "_debug_token", return_value=page_debug), \
             mock.patch.object(token_manager, "_exchange_for_long_lived") as exchange:
            result = token_manager.resolve_publish_access_token(self.config)
        self.assertEqual(result, "page-token")
        exchange.assert_not_called()
        saved = self.saved_state
        self.assertEqual(saved["token_type"], "PAGE")
        self.assertEqual(saved["page_id"], "page-1")
        self.assertNotIn("expires_at", saved)

    def test_debug_expiry_shorter_than_exchange_response_preserves_saved_token(self):
        soon = int((token_manager.datetime.now(token_manager.timezone.utc) + token_manager.timedelta(days=2)).timestamp())
        short_user = {
            **self.debug,
            "expires_at": int((token_manager.datetime.now(token_manager.timezone.utc)
                               + token_manager.timedelta(hours=1)).timestamp()),
        }
        with mock.patch.object(token_manager, "_debug_token", side_effect=[short_user, {**self.debug, "expires_at": soon}]), \
             mock.patch.object(
                 token_manager, "_exchange_for_long_lived",
                 return_value=("short-lived", token_manager.MIN_LONG_LIVED_TOKEN_SECONDS + 3600),
             ):
            with self.assertRaisesRegex(RuntimeError, "Meta reports"):
                token_manager.replace_access_token(self.config, "new")
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_invalid_or_wrong_app_token_preserves_state(self):
        for debug in ({"is_valid": False}, {"is_valid": True, "app_id": "other"}):
            with self.subTest(debug=debug), \
                 mock.patch.object(token_manager, "_debug_token", return_value=debug), \
                 mock.patch.object(token_manager, "_exchange_for_long_lived") as exchange:
                with self.assertRaises(ValueError):
                    token_manager.replace_access_token(self.config, "new")
                exchange.assert_not_called()
                self.assertEqual(self.path.read_bytes(), self.original)

    def test_failed_exchange_does_not_leak_credentials_or_change_state(self):
        with mock.patch.object(token_manager, "_debug_token", return_value=self.debug), \
             mock.patch.object(token_manager.requests, "get", side_effect=requests.ConnectionError("secret-token-in-url")):
            with self.assertRaises(RuntimeError) as caught:
                token_manager.replace_access_token(self.config, "new")
        self.assertNotIn("secret-token", str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_invalid_exchanged_token_preserves_state(self):
        short_user = {
            **self.debug,
            "expires_at": int((token_manager.datetime.now(token_manager.timezone.utc)
                               + token_manager.timedelta(hours=1)).timestamp()),
        }
        with mock.patch.object(token_manager, "_debug_token", side_effect=[short_user, {"is_valid": False}]), \
             mock.patch.object(
                 token_manager, "_exchange_for_long_lived",
                 return_value=("bad", token_manager.MIN_LONG_LIVED_TOKEN_SECONDS + 3600),
             ):
            with self.assertRaises(RuntimeError):
                token_manager.replace_access_token(self.config, "new")
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_postgres_write_failure_is_not_hidden(self):
        with mock.patch.object(token_manager, "save_instagram_state", side_effect=OSError("database unavailable")):
            with self.assertRaises(OSError):
                token_manager._write_json({"access_token": "new"})
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_empty_token_or_missing_app_credentials_preserves_state(self):
        with self.assertRaises(ValueError):
            token_manager.replace_access_token(self.config, " ")
        self.config.facebook_app_secret = ""
        with self.assertRaises(ValueError):
            token_manager.replace_access_token(self.config, "new")
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_force_refresh_requires_newly_authorized_token(self):
        with mock.patch.object(token_manager, "_exchange_for_long_lived") as exchange:
            with self.assertRaisesRegex(RuntimeError, "Authorize a fresh user token"):
                token_manager.resolve_publish_access_token(self.config, force_refresh=True)
        exchange.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_explicit_renewal_missing_credentials_errors_instead_of_claiming_success(self):
        self.config.facebook_app_secret = ""
        with self.assertRaises(RuntimeError):
            token_manager.resolve_publish_access_token(self.config, force_refresh=True)
        self.assertEqual(self.path.read_bytes(), self.original)
