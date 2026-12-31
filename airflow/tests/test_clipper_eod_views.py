from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "airflow", ROOT / "clipper-common" / "src", ROOT / "clipper-publisher" / "src"):
    sys.path.insert(0, str(path))

import clipper_eod_views as views


def dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


def post(run_id, published_at, views_=None, checked_at=None, post_id=None):
    return views.Post("a", run_id, run_id if post_id is None else post_id, "", run_id, "", published_at,
                      views_, checked_at)


class TopPostsTests(unittest.TestCase):
    def setUp(self):
        settings = patch.object(views, "load_settings", return_value={
            "instagram_insights_api_version": "v24.0", "post_view_threshold": 1000,
        })
        settings.start()
        self.addCleanup(settings.stop)

    def test_discovery_skips_unpublishable_rows_and_resets_at_month_boundary(self):
        cutoff = dt("2026-02-02T23:00:00-05:00")
        rows = [
            post("recent", dt("2026-02-01T10:00:00-05:00")),
            post("old", dt("2026-01-31T23:30:00-05:00")),
            post("old-tracked", dt("2026-01-31T23:30:00-05:00"), 5000),
            post("future", dt("2026-02-03T00:00:00-05:00")),
            post("no-media", dt("2026-02-02T10:00:00-05:00"), post_id=""),
        ]
        self.assertEqual({"recent"}, set(views.discover_posts(rows, cutoff)))

    def test_discovery_uses_elapsed_72_hours_across_dst(self):
        cutoff = dt("2026-03-10T23:00:00-04:00")
        rows = [
            post(name, cutoff.astimezone(timezone.utc) - timedelta(hours=hours))
            for name, hours in (("inside", 72), ("outside", 73))
        ]
        self.assertEqual({"inside"}, set(views.discover_posts(rows, cutoff)))

    def test_ranking_threshold_tracking_stale_counts_and_failures(self):
        cutoff = dt("2026-12-28T23:00:00-05:00")
        old = dt("2026-12-10T12:00:00-05:00")
        last_check = dt("2026-12-27T23:00:00-05:00")
        posts = [
            post("new", cutoff),
            post("not-qualified", cutoff),
            post("tracked", old, 1500, last_check),
            post("unavailable", old, 1200, last_check),
        ]

        def instagram(media, *args, **kwargs):
            if media == "unavailable":
                raise views.TransientInsightsError("unavailable")
            return {"new": 2001, "not-qualified": 1000, "tracked": 999}[media]

        with patch.object(views, "load_posts", return_value=({p.run_id: p for p in posts}, {"a": "token"})), \
             patch.object(views, "fetch_instagram_views", side_effect=instagram), \
             patch.object(views, "save_posts") as save:
            body = "\n".join(views.build_top_posts(["a"], cutoff))
        self.assertLess(body.index("2,001 views"), body.index("1,200 views"))
        self.assertIn("999 views", body)
        self.assertIn("last checked 2026-12-27 23:00 EST", body)
        self.assertIn("unavailable for 1 Instagram post", body)
        self.assertNotIn("not-qualified", body)
        self.assertEqual({"new", "tracked"}, {item.run_id for item in save.call_args.args[0]})

    def test_views_are_saved_on_the_run(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        checked = dt("2026-12-28T23:00:00-05:00")
        with patch.object(views, "connect_state_db", return_value=connection):
            views.save_posts([post("run-1", checked, 4200, checked)])
        statement, params = cursor.execute.call_args.args
        self.assertIn("post_view_count", statement)
        self.assertEqual((4200, checked, "run-1", checked), params)


if __name__ == "__main__":
    unittest.main()
