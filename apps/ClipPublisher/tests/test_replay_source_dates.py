from datetime import date
import unittest

from clippublisher.youtube_replay import YouTubeReplay


class ReplaySourceDateTests(unittest.TestCase):
    def test_backlog_includes_every_day_since_last_successful_youtube_post(self):
        history = [
            {"date": "2026-10-10", "status": "published"},
            {"date": "2026-10-11", "status": "failed"},
            {"date": "2026-10-12", "status": "published"},
        ]
        self.assertEqual(
            {date(2026, 10, 13), date(2026, 10, 14), date(2026, 10, 15)},
            YouTubeReplay._source_dates(history, date(2026, 10, 15)),
        )

    def test_no_youtube_history_defaults_to_yesterday(self):
        self.assertEqual(
            {date(2026, 10, 15)},
            YouTubeReplay._source_dates([], date(2026, 10, 15)),
        )


if __name__ == "__main__":
    unittest.main()
