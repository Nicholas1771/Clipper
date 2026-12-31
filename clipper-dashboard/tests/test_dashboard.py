from __future__ import annotations

from datetime import date, datetime, timezone
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
try:
    from clipdashboard import admin, admin_server, auth, data, server
    from clipdashboard.redact import HIDDEN, redact
except ImportError:
    data = None


@unittest.skipIf(data is None, "psycopg2 is not installed")
class DashboardTests(unittest.TestCase):
    def test_secrets_are_removed_but_usage_counts_are_kept(self):
        secret = "EAAB" + "x1" * 20
        value = redact({
            "access_token": "abc", "client_secret": "def", "promptTokenCount": 12,
            "error": f"GET https://graph.facebook.com/v1?access_token={secret} failed for me@example.com",
            "nested": [{"note": f"Bearer {secret}"}],
        })
        self.assertEqual((HIDDEN, HIDDEN, 12), (value["access_token"], value["client_secret"], value["promptTokenCount"]))
        self.assertNotIn(secret, json.dumps(value))
        self.assertNotIn("me@example.com", value["error"])

    def test_periods_start_on_monday_and_new_york_midnight(self):
        starts = data.period_starts(datetime(2026, 12, 31, 3, 0, tzinfo=timezone.utc))
        self.assertEqual(
            (date(2026, 12, 30), date(2026, 12, 28), date(2026, 12, 1), date(2026, 1, 1)),
            tuple(starts[name] for name in data.PERIODS),
        )
        self.assertEqual(3, data.hosting_days(date(2026, 12, 30), date(2026, 12, 28), date(2026, 10, 10)))
        self.assertEqual(2, data.hosting_days(date(2026, 12, 30), date(2026, 1, 1), date(2026, 12, 29)))

    def test_table_view_rejects_unlisted_tables_and_columns(self):
        cursor = MagicMock()
        with patch.object(data, "readable_tables", return_value=["clip"]):
            with self.assertRaises(LookupError):
                data.table(cursor, "removed_table", "", "", 0, "")
            with patch.object(data, "rows", return_value=[{"name": "run_id"}]), self.assertRaises(LookupError):
                data.table(cursor, "clip", "run_id; DROP TABLE x", "asc", 0, "")
        cursor.execute.assert_not_called()

    def test_server_is_read_only_and_redacts_responses(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_port}"
        server._cache.clear()

        with patch.object(server, "connect"), \
             patch.object(data, "clips", return_value=[{"refresh_token": "secret-value"}]):
            with urlopen(base + "/api/clips") as response:
                self.assertEqual([{"refresh_token": HIDDEN}], json.load(response))
                self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])
        for request, status in (
            (Request(base + "/api/clips", method="POST", data=b"{}"), 501),
            (Request(base + "/api/unknown"), 404),
            (Request(base + "/../data.py"), 404),
        ):
            with self.subTest(url=request.full_url), self.assertRaises(HTTPError) as error:
                urlopen(request)
            self.assertEqual(status, error.exception.code)

    def test_admin_login_requires_session_and_validates_csrf(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), admin_server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_port}"
        auth._sessions.clear()
        auth._attempts.clear()
        with patch.object(auth, "credentials", return_value=("owner", "correct-horse")):
            with self.assertRaises(HTTPError) as unauthorized:
                urlopen(base + "/api/admin/config")
            self.assertEqual(401, unauthorized.exception.code)
            request = Request(
                base + "/api/admin/login", method="POST",
                data=json.dumps({"username": "owner", "password": "correct-horse"}).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request) as response:
                logged = json.load(response)
                cookie = response.headers["Set-Cookie"]
            self.assertTrue(logged["authenticated"])
            self.assertIn("HttpOnly", cookie)
            self.assertIn("Secure", cookie)
            token = cookie.split(";", 1)[0]
            bad = Request(
                base + "/api/admin/account", method="POST", data=b"{}",
                headers={"Cookie": token, "Content-Type": "application/json",
                         "Origin": base, "X-CSRF-Token": "wrong"},
            )
            with self.assertRaises(HTTPError) as forbidden:
                urlopen(bad)
            self.assertEqual(403, forbidden.exception.code)

    def test_admin_forms_validate_typed_account_and_creator_fields(self):
        account = admin.account_payload({
            "account_id": "sample", "instagram_account_name": "Sample",
            "youtube_account_name": None, "status": "active",
            "source_youtube_from_instagram_ranked": False, "instagram_user_id": "ig",
            "instagram_caption_file": None, "instagram_cover_image": None, "caption_prefix": None,
            "youtube_privacy_status": "public", "youtube_category_id": "24",
            "timezone": "America/New_York", "instagram_start_hour": 10, "instagram_end_hour": 22,
            "youtube_start_hour": 8, "youtube_end_hour": 20, "min_gap_minutes": 60,
            "queue_dir": None, "s3_key_prefix": None, "platform_start_date": None,
        })
        self.assertEqual("active", account["status"])
        with self.assertRaisesRegex(ValueError, "timezone"):
            admin.account_payload({**account, "timezone": "Not/AZone"})
        creator = {
            "creator_id": "one", "streamer_name": "One", "streamer_hashtag": "one", "source_hashtags": ["one"],
            "keyword_filter": None, "lookback_hours": 48, "minimum_view_count": 1000,
            "download_video_files": True, "authorized_download_profiles": ["profile"],
            "require_source_kick_branding": True, "kick_branding_path": None,
        }
        self.assertEqual(["profile"], admin.creator_payload(creator)["authorized_download_profiles"])

    def test_app_settings_are_typed_and_reject_out_of_range_values(self):
        settings = {
            "environment": "PROD", "source_attempts_per_slot": 3, "allow_download_bypass": False,
            "gemini_model": "gemini", "watermark_model": "watermark", "kick_placement_model": "kick",
            "context_model": "context", "gemini_timeout_seconds": 180, "title_prefix": "Clip",
            "source_contrast": 1, "source_sharpness": 0, "watermark_top_y": 0.5,
            "watermark_bottom_y": 0.5, "watermark_opacity": 0.42, "watermark_size": 0.02,
            "watermark_font_file": None, "watermark_font_name": None, "kick_overlay_top_y": 0.1,
            "kick_overlay_bottom_y": 0.8, "trim_start_seconds": 0, "trim_end_seconds": 0,
            "audio_pitch_scale": 1, "ready_stability_seconds": 0, "facebook_app_id": "",
            "youtube_client_id": "", "instagram_insights_api_version": "v24.0",
            "post_view_threshold": 1000, "media_base_url": "", "r2_account_id": "",
            "r2_bucket_name": "", "r2_public_base_url": "", "r2_key_prefix": "processing",
            "s3_bucket_name": "", "s3_region": "", "s3_public_base_url": "", "s3_key_prefix": "processing",
            "alert_email_enabled": True, "alert_email_smtp_host": "", "alert_email_smtp_port": 587,
            "alert_email_use_tls": True, "alert_email_from": "", "alert_email_to": "",
            "alert_email_timeout_seconds": 20,
        }
        self.assertEqual(1000, admin.settings_payload(settings)["post_view_threshold"])
        with self.assertRaisesRegex(ValueError, "alert_email_smtp_port"):
            admin.settings_payload({**settings, "alert_email_smtp_port": 70000})

    def test_disabling_flow_updates_clip_table_not_run_view(self):
        cursor = MagicMock()
        cursor.fetchone.side_effect = [
            ({"enabled": True},),
            None,
            ("sample", "creator", 1, 0, False, False, None, None),
        ]
        admin.save_flow(cursor, "admin", {
            "account_id": "sample", "creator_id": "creator", "instagram_posts_per_day": 1,
            "youtube_posts_per_day": 0, "instagram_enabled": False, "youtube_enabled": False,
            "instagram_start_date": None, "youtube_start_date": None,
        })
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertTrue(any("UPDATE clipper.clip SET stage = 'skipped'" in statement for statement in statements))
        self.assertTrue(all("stage <> 'rejected'" not in statement or "clipper.clip" in statement
                            for statement in statements))


if __name__ == "__main__":
    unittest.main()
