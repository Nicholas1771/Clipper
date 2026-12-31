from datetime import datetime, timezone
import os
from pathlib import Path
import re
import time
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
from uuid import uuid4

from clipsourcer import litescrape_client
from clipsourcer.litescrape_client import fetch_tiktok_items
from clipsourcer.service import ClipSourcerService
from common import candidate_store, reporting_store
from common.creators import Creator
from common.job import job
from common.reporting import search_usage
from test_scoring import build_config


def page(*ids: str, cursor: str = "", has_more: bool = False) -> mock.Mock:
    items = [{
        "id": clip_id, "desc": "sample clip", "createTime": int(time.time()),
        "author": {"uniqueId": "example"}, "stats": {"playCount": 50000},
    } for clip_id in ids]
    response = mock.Mock(status_code=200, headers={})
    response.json.return_value = {"items": items, "cursor": cursor, "has_more": has_more}
    return response


@unittest.skipUnless(os.environ.get("CLIPPER_TEST_DATABASE"), "Requires an isolated PostgreSQL test database")
class SearchUsageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database = os.environ["CLIPPER_TEST_DATABASE"]
        if not re.fullmatch(r"clipper_sourcer_test_[a-f0-9]{32}", database) or os.environ.get("CLIPPER_STATE_DB") != database:
            raise RuntimeError("Tests require an isolated sourcer test database.")

    def setUp(self):
        self.account = "test" + uuid4().hex
        self.enterContext(job(self.account))
        with reporting_store._connection() as db, db.cursor() as cursor:
            cursor.execute(
                "INSERT INTO clipper.account (account_id, instagram_account_name, status, timezone, "
                "instagram_start_hour, instagram_end_hour, youtube_start_hour, youtube_end_hour, min_gap_minutes) "
                "VALUES (%s, %s, 'active', 'UTC', 9, 17, 10, 12, 60)",
                (self.account, self.account),
            )
            cursor.execute(
                "INSERT INTO clipper.creator (creator_id, streamer_name, streamer_hashtag, "
                "source_hashtags, lookback_hours, "
                "minimum_view_count, require_source_kick_branding) "
                "VALUES ('creator', 'Creator', 'creator', ARRAY['sample'], 4, 0, false) "
                "ON CONFLICT (creator_id) DO NOTHING",
            )
            cursor.execute(
                "INSERT INTO clipper.account_creator_flow "
                "(account_id, creator_id, instagram_posts_per_day, youtube_posts_per_day) "
                "VALUES (%s, 'creator', 1, 0)",
                (self.account,),
            )

    def schedule_run(self):
        run_id = uuid4().hex
        with reporting_store._connection() as db, db.cursor() as cursor:
            cursor.execute(
                "INSERT INTO clipper.clip (run_id, account_id, local_date, slot_key, slot_at, kind, stage, "
                "platform, creator_id, creator_name) VALUES (%s, %s, current_date, %s, now(), 'clip', 'source', "
                "'instagram', 'creator', 'Creator')",
                (run_id, self.account, run_id),
            )
        return run_id

    def test_each_successful_page_is_counted_and_failed_searches_are_free(self):
        with TemporaryDirectory() as tmp:
            config = build_config(Path(tmp))
            pages = [page("1", cursor="30", has_more=True), page("2")]
            with job(self.account, run_id="counted"), \
                 mock.patch.object(litescrape_client.requests, "get", side_effect=pages):
                fetch_tiktok_items(config)
            self.assertEqual(2, search_usage(config.output_dir, run_id="counted").requests)

            with job(self.account, run_id="failed"), mock.patch.object(litescrape_client.time, "sleep"), \
                 mock.patch.object(litescrape_client.requests, "get", side_effect=litescrape_client.requests.Timeout):
                with self.assertRaises(litescrape_client.requests.Timeout):
                    fetch_tiktok_items(config)
            usage = search_usage(config.output_dir, run_id="failed")
            self.assertEqual((0, 0), (usage.requests, usage.unknown_calls))

    def test_search_usage_is_kept_per_run_and_cache_hit_has_zero_requests(self):
        with TemporaryDirectory() as tmp:
            config = build_config(
                Path(tmp), creators=(Creator("creator", 1, 0.0, {"STREAMER_NAME": "Creator"}),)
            )
            with mock.patch.object(litescrape_client.requests, "get", return_value=page("1", "2")) as get:
                first_id, second_id = self.schedule_run(), self.schedule_run()
                with job(self.account, run_id=first_id):
                    first = ClipSourcerService(config).run_once()
                with job(self.account, run_id=second_id):
                    second = ClipSourcerService(config).run_once()
            self.assertEqual(1, get.call_count)
            self.assertEqual("sourced", first.status)
            self.assertEqual("sourced", second.status)
            self.assertEqual(1, search_usage(config.output_dir, run_id=first_id).requests)
            self.assertEqual(0, search_usage(config.output_dir, run_id=second_id).requests)
            self.assertEqual([], candidate_store.load_candidate_cache(self.account, "creator")["items"])
