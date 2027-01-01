import unittest
from unittest import mock
from datetime import datetime, timezone

from common.alerts import format_alert_subject, format_schedule_time, render_alert_html, send_email_alert
from common.job import job


def mail_settings(**overrides):
    return {
        "environment": "PROD", "alert_email_enabled": True, "alert_email_smtp_host": "smtp.example.com",
        "alert_email_smtp_port": 587, "alert_email_use_tls": True,
        "alert_email_from": "sender@example.com", "alert_email_to": "recipient@example.com",
        "alert_email_timeout_seconds": 20, **overrides,
    }


class AlertFormattingTests(unittest.TestCase):
    def subject(self, subject, *, account_name="CarootClips", **kwargs):
        with job("sample", account_name=account_name):
            return format_alert_subject(subject=subject, **kwargs)

    def test_dynamic_creator_headers_are_escaped_and_styled(self):
        html = render_alert_html("Summary\nDate: 2026-12-28\n\nSummary - <Creator> (account)\nAI calls: 1")
        self.assertIn('font-size:17px">Summary</th>', html)
        self.assertIn('font-size:17px">Summary - &lt;Creator&gt; (account)</th>', html)
        self.assertNotIn("<Creator>", html)

    def test_schedule_time_is_readable_and_timezone_aware(self):
        self.assertEqual("9:05 AM +0000", format_schedule_time(datetime(2026, 12, 28, 9, 5, tzinfo=timezone.utc)))
        with self.assertRaises(ValueError):
            format_schedule_time(datetime(2026, 12, 28, 9, 5))

    def test_airflow_failure_omits_production_tag(self):
        self.assertEqual(
            "Clipper | Airflow failure - example",
            format_alert_subject(subject="Airflow failure - example", include_account=False, include_platform=False),
        )

    def test_all_production_subjects_omit_production_tag(self):
        examples = (
            ("EOD Report", False, False, "Clipper | EOD Report"),
            ("Schedule regeneration", False, False, "Clipper | Schedule regeneration"),
            ("Success", True, True, "Clipper | CarootClips | IG | Success"),
            ("Fail - ClipAI", True, True, "Clipper | CarootClips | IG | Fail - ClipAI"),
        )
        for subject, include_account, include_platform, expected in examples:
            with self.subTest(subject=subject):
                self.assertEqual(expected, self.subject(
                    subject, platform="Instagram",
                    include_account=include_account, include_platform=include_platform,
                ))

    def test_prod_subjects_by_platform_and_kind(self):
        examples = (
            ("Success [1/5] - 7695703331800386838", "Instagram",
             "Clipper | CarootClips | IG | Success [1/5] - 7695703331800386838"),
            ("Success [1/1] - 7695703331800386838", "YouTube",
             "Clipper | CarootClips | YT | Success [1/1] - 7695703331800386838"),
            ("Fail [2/5] - 7695703331800386838", "Instagram",
             "Clipper | CarootClips | IG | Fail [2/5] - 7695703331800386838"),
            ("Schedule - 20261012", "Instagram", "Clipper | CarootClips | Schedule - 20261012"),
            ("Started - 20261012", "YouTube", "Clipper | CarootClips | Started - 20261012"),
            ("Fail - ClipAI", "", "Clipper | CarootClips | IG/YT | Fail - ClipAI"),
            ("Clipper CarootClips Fail - 123", "Instagram", "Clipper | CarootClips | IG | Fail - 123"),
        )
        for subject, platform, expected in examples:
            with self.subTest(subject=subject):
                self.assertEqual(expected, self.subject(subject, platform=platform))

    def test_local_environment_is_tagged(self):
        self.assertEqual(
            "Clipper | LOCAL | VrlClipMoments | YT | Success - 7695624055570943246",
            self.subject("Success - 7695624055570943246", account_name="VrlClipMoments",
                         platform="YouTube", environment="LOCAL"),
        )


class EmailAlertTests(unittest.TestCase):
    def send(self, settings, **kwargs):
        secrets = {"alert_email_username": "", "alert_email_password": ""}
        with mock.patch("common.alerts.load_settings", return_value=settings), \
             mock.patch("common.alerts.load_secrets", return_value=secrets), \
             mock.patch("common.alerts.smtplib.SMTP") as smtp:
            sent = send_email_alert(**{"app_name": "test", "subject": "Failure", "body": "Body", **kwargs})
        return sent, smtp

    def test_plain_alert_gets_block_html_by_default(self):
        _, smtp = self.send(mail_settings(), body="Error\nDetails: <failed>")
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        html = message.get_body(preferencelist=("html",)).get_content()
        self.assertIn("Error", html)
        self.assertIn("&lt;failed&gt;", html)

    def test_html_alert_keeps_plain_text_alternative(self):
        with job("sample", account_name="TestAccount"):
            sent, smtp = self.send(
                mail_settings(environment="LOCAL"), app_name="ClipPublisher", subject="Success - 123",
                body="Plain text", html_body="<p>Readable HTML</p>", platform="Instagram",
            )
        self.assertTrue(sent)
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual("Clipper | TestAccount | IG | Success - 123", message["Subject"])
        self.assertEqual("multipart/alternative", message.get_content_type())
        self.assertEqual("Plain text\n", message.get_body(preferencelist=("plain",)).get_content())
        self.assertEqual("<p>Readable HTML</p>\n", message.get_body(preferencelist=("html",)).get_content())

    def test_disabled_or_incomplete_database_settings_send_nothing(self):
        for changes in ({"alert_email_enabled": False}, {"alert_email_smtp_host": ""}, {"alert_email_to": ""}):
            with self.subTest(changes=changes):
                sent, smtp = self.send(mail_settings(**changes))
                self.assertFalse(sent)
                smtp.assert_not_called()

    def test_account_to_and_flow_cc_override_global_recipient(self):
        settings = mail_settings()
        with mock.patch("common.alerts._configured_recipients",
                        return_value=("owner@example.com", ["reviewer@example.com"])):
            _, smtp = self.send(settings)
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual("owner@example.com", message["To"])
        self.assertEqual("reviewer@example.com", message["Cc"])

    def test_unreadable_settings_do_not_raise(self):
        with mock.patch("common.alerts.load_settings", side_effect=RuntimeError("database down")), \
             mock.patch("common.alerts.smtplib.SMTP") as smtp, \
             self.assertLogs("common.alerts", level="WARNING"):
            self.assertFalse(send_email_alert(app_name="test", subject="Failure", body="Body"))
        smtp.assert_not_called()


if __name__ == "__main__":
    unittest.main()
