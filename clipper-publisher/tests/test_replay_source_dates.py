from datetime import date
import unittest

from clippublisher.youtube_replay import YouTubeReplay


class ReplaySourceDateTests(unittest.TestCase):
    def test_backlog_covers_every_day_from_the_last_successful_youtube_post(self):
        history = [
            {"date": "2026-10-10", "status": "published"},
            {"date": "2026-10-11", "status": "failed"},
            {"date": "2026-10-12", "status": "published"},
        ]
        self.assertEqual(
            {date(2026, 10, day) for day in (12, 13, 14, 15)},
            YouTubeReplay._source_dates(history, date(2026, 10, 15)),
        )

    def test_a_post_yesterday_still_leaves_yesterday_to_source_from(self):
        history = [{"date": "2026-10-15", "status": "published"}]
        self.assertEqual({date(2026, 10, 15)}, YouTubeReplay._source_dates(history, date(2026, 10, 15)))

    def test_no_youtube_history_defaults_to_yesterday(self):
        self.assertEqual(
            {date(2026, 10, 15)},
            YouTubeReplay._source_dates([], date(2026, 10, 15)),
        )


if __name__ == "__main__":
    unittest.main()
