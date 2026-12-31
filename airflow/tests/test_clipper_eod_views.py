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


class TopPostsTests(unittest.TestCase):
    def setUp(self):
        settings = patch.object(views, "load_settings", return_value={"instagram_insights_api_version": "v24.0"})
        settings.start()
        self.addCleanup(settings.stop)

    def test_discovery_ignores_youtube_and_resets_at_month_boundary(self):
        cutoff = dt("2026-02-02T23:00:00-05:00")
        rows = [
            ("a", "recent", {
                "phase": "published",
                "result": {"instagram": {"id": "ig"}, "youtube": {"id": "yt"}},
                "published_at": {"instagram": "2026-02-01T10:00:00-05:00", "youtube": "2026-02-02T09:00:00-05:00"},
            }, "clip", "Creator"),
            ("a", "old", {
                "phase": "published", "result": {"id": "old-ig"},
                "published_at": {"instagram": "2026-01-31T23:30:00-05:00"},
            }, "old", ""),
            ("a", "future", {
                "phase": "published", "result": {"id": "future-ig"},
                "published_at": {"instagram": "2026-02-03T00:00:00-05:00"},
            }, "future", ""),
            ("a", "youtube-only", {
                "phase": "published", "result": {"youtube": {"id": "youtube-only"}},
                "published_at": {"youtube": "2026-02-02T10:00:00-05:00"},
            }, "youtube-only", ""),
        ]
        found = views.discover_posts(rows, cutoff)
        self.assertEqual({("a", "instagram", "ig")}, set(found))

    def test_discovery_uses_elapsed_72_hours_across_dst(self):
        cutoff = dt("2026-03-10T23:00:00-04:00")
        rows = []
        for name, hours in (("inside", 72), ("outside", 73)):
            when = cutoff.astimezone(timezone.utc) - timedelta(hours=hours)
            rows.append(("a", name, {"phase": "published", "result": {"id": name},
                                     "published_at": {"instagram": when.isoformat()}}, name, ""))
        found = views.discover_posts(rows, cutoff)
        self.assertEqual({("a", "instagram", "inside")}, set(found))

    def test_ranking_threshold_tracking_stale_counts_and_failures(self):
        cutoff = dt("2026-12-28T23:00:00-05:00")
        old = dt("2026-12-10T12:00:00-05:00")
        last_check = dt("2026-12-27T23:00:00-05:00")
        posts = [
            views.Post("a", "instagram", "ig", "new", "Creator", cutoff),
            views.Post("a", "instagram", "exact", "not-qualified", "", cutoff),
            views.Post("a", "instagram", "tracked", "tracked", "", old, 1500, last_check),
            views.Post("a", "instagram", "gone", "unavailable", "", old, 1200, last_check),
            views.Post("a", "youtube", "yt", "youtube", "", old, 5000, last_check),
        ]
        def instagram(media, *args, **kwargs):
            if media == "gone":
                raise views.TransientInsightsError("unavailable")
            return {"ig": 2001, "exact": 1000, "tracked": 999}[media]

        with patch.object(views, "load_posts", return_value=({p.key: p for p in posts}, {"a": "token"})), \
             patch.object(views, "fetch_instagram_views", side_effect=instagram), \
             patch.object(views, "save_posts") as save:
            body = "\n".join(views.build_top_posts(["a"], cutoff))
        self.assertLess(body.index("2,001 views"), body.index("1,200 views"))
        self.assertIn("999 views", body)
        self.assertIn("last checked 2026-12-27 23:00 EST", body)
        self.assertIn("unavailable for 1 Instagram post", body)
        self.assertNotIn("not-qualified", body)
        self.assertNotIn("youtube", body.lower())
        saved = save.call_args.args[0]
        self.assertEqual({"new", "tracked"}, {post.clip_id for post in saved})

    def test_qualifying_post_remains_tracked_after_discovery_window(self):
        first = dt("2026-12-01T23:00:00-05:00")
        later = dt("2026-12-05T23:00:00-05:00")
        post = views.Post("a", "instagram", "ig", "clip", "", first)
        stored = {}

        def load(_accounts, cutoff):
            recent = {post.key: post} if cutoff == first else {}
            recent.update(stored)
            return recent, {"a": "token"}

        def save(posts, _cutoff):
            stored.update({item.key: item for item in posts})

        with patch.object(views, "load_posts", side_effect=load), \
             patch.object(views, "save_posts", side_effect=save), \
             patch.object(views, "fetch_instagram_views", side_effect=[1001, 3000]):
            views.build_top_posts(["a"], first)
            body = "\n".join(views.build_top_posts(["a"], later))
        self.assertIn("3,000 views", body)
        self.assertEqual(3000, stored[post.key].views)

    def test_tracked_posts_are_loaded_for_only_report_month(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.side_effect = [[], [], []]
        with patch.object(views, "connect_state_db", return_value=connection):
            views.load_posts(["a"], dt("2027-01-01T23:00:00-05:00"))
        statement, params = cursor.execute.call_args_list[1].args
        self.assertEqual("2027-01-01", params[0].isoformat())
        self.assertIn("platform = 'instagram'", statement)
        self.assertEqual(3, cursor.execute.call_count)


if __name__ == "__main__":
    unittest.main()
