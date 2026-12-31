from dataclasses import replace
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

APP_ROOT = Path(__file__).resolve().parents[1]
for source_root in (APP_ROOT / "src", APP_ROOT.parent / "clipper-common" / "src"):
    if str(source_root) not in sys.path:
        sys.path.insert(0, str(source_root))

import requests

from clipsourcer import litescrape_client
from clipsourcer.config import AppConfig
from clipsourcer.litescrape_client import fetch_tiktok_items
from clipsourcer.models import ClipCandidate


def build_config() -> AppConfig:
    return AppConfig(
        litescrape_api_key="test-key", source_hashtag="blueface", keyword_filter="blueface",
        lookback_hours=48, minimum_view_count=10000, output_dir=Path("queue"),
        download_video_files=True, authorized_download_profiles=[], source_attempts_per_slot=3,
        source_timezone_name="America/New_York",
    )


def item(clip_id: str) -> dict:
    return {
        "id": clip_id, "desc": "#blueface", "createTime": int(time.time()) - 3600,
        "author": {"uniqueId": "someone"}, "stats": {"playCount": 20000}, "video": {"duration": 12},
        "challenges": [{"title": "blueface"}],
    }


def response(status: int = 200, items: tuple = (), cursor: str = "", has_more: bool = False) -> mock.Mock:
    result = mock.Mock(status_code=status, headers={})
    result.json.return_value = {"items": [item(i) for i in items], "cursor": cursor, "has_more": has_more}
    if status >= 400:
        result.raise_for_status.side_effect = requests.HTTPError(str(status))
    return result


@mock.patch.object(litescrape_client, "record_search_usage")
@mock.patch.object(litescrape_client.time, "sleep")
@mock.patch.object(litescrape_client.requests, "get")
class LitescrapeTests(unittest.TestCase):
    def test_follows_cursor_to_the_end_and_removes_duplicates(self, get, _sleep, usage) -> None:
        get.side_effect = [response(items=("1", "2"), cursor="30", has_more=True), response(items=("2", "3"), cursor="41")]

        items = fetch_tiktok_items(build_config())

        self.assertEqual([entry["id"] for entry in items], ["1", "2", "3"])
        self.assertEqual([call.kwargs["params"]["cursor"] for call in get.call_args_list], ["0", "30"])
        usage.assert_called_once_with(Path("queue"), 2)
        candidate = ClipCandidate.from_item(items[0])
        self.assertEqual(candidate.url, "https://www.tiktok.com/@someone/video/1")
        self.assertEqual((candidate.plays, candidate.hashtags), (20000, ["blueface"]))

    def test_retries_the_same_page(self, get, _sleep, _usage) -> None:
        get.side_effect = [response(503), requests.Timeout(), response(503), response(503), response(items=("1",))]

        self.assertEqual(len(fetch_tiktok_items(build_config())), 1)
        self.assertEqual([call.kwargs["params"]["cursor"] for call in get.call_args_list], ["0"] * 5)

    def test_keeps_earlier_pages_when_a_later_page_keeps_failing(self, get, _sleep, usage) -> None:
        get.side_effect = [response(items=("1",), cursor="30", has_more=True)] + [response(503)] * 5

        self.assertEqual(len(fetch_tiktok_items(build_config())), 1)
        usage.assert_called_once_with(Path("queue"), 1)

    def test_reads_every_listed_hashtag_and_keeps_results_if_one_fails(self, get, _sleep, usage) -> None:
        get.side_effect = [response(items=("1", "2")), response(items=("2", "3"))]
        config = replace(build_config(), source_hashtag="blueface, #chrisean")

        self.assertEqual([entry["id"] for entry in fetch_tiktok_items(config)], ["1", "2", "3"])
        self.assertEqual([call.kwargs["params"]["hashtag"] for call in get.call_args_list], ["blueface", "chrisean"])
        usage.assert_called_once_with(Path("queue"), 2)

        get.side_effect = [response(503)] * 5 + [response(items=("4",))]
        self.assertEqual([entry["id"] for entry in fetch_tiktok_items(config)], ["4"])

    def test_out_of_credits_fails_without_retrying(self, get, _sleep, _usage) -> None:
        get.return_value = response(402)

        with self.assertRaisesRegex(requests.HTTPError, "out of credits"):
            fetch_tiktok_items(build_config())
        self.assertEqual(get.call_count, 1)


if __name__ == "__main__":
    unittest.main()
