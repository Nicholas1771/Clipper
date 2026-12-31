from datetime import date
import unittest

from clippublisher.youtube_replay import YouTubeReplay


def used(day, stage="published", kind="youtube_replay"):
    return {"local_date": day, "stage": stage, "kind": kind}


class ReplaySourceDateTests(unittest.TestCase):
    def test_backlog_covers_every_day_from_the_last_successful_youtube_post(self):
        history = [
            used("2026-10-10"),
            used("2026-10-11", "failed"),
            used("2026-10-12"),
            used("2026-10-14", kind="clip"),
        ]
        self.assertEqual(
            {date(2026, 10, day) for day in (12, 13, 14, 15)},
            YouTubeReplay._source_dates(history, date(2026, 10, 15)),
        )

    def test_a_post_yesterday_still_leaves_yesterday_to_source_from(self):
        history = [used("2026-10-15")]
        self.assertEqual({date(2026, 10, 15)}, YouTubeReplay._source_dates(history, date(2026, 10, 15)))

    def test_no_youtube_history_defaults_to_yesterday(self):
        self.assertEqual(
            {date(2026, 10, 15)},
            YouTubeReplay._source_dates([], date(2026, 10, 15)),
        )


if __name__ == "__main__":
    unittest.main()
