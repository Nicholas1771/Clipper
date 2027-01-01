import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import requests

from clippublisher import instagram_client
from clippublisher import runner as runner_module
from clippublisher import youtube_replay as replay_module
from clippublisher.config import AppConfig
from clippublisher.youtube_replay import GRAPH_API_VERSION, YouTubeReplay
from common import run_store
from common.creators import Creator
from state_fakes import REPLAY_SLOTS, RUNS, install_postgres_state, register_run

NY = ZoneInfo("America/New_York")
TODAY = date(2026, 10, 14)
NOW = datetime(2026, 10, 14, 0, 30, tzinfo=NY)
YESTERDAY_NOON = datetime(2026, 10, 13, 12, 0, tzinfo=NY)


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or json.dumps(payload)

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def views(value):
    return FakeResponse(200, {"data": [{"name": "views", "period": "lifetime", "values": [{"value": value}]}]})


def archive(queue, name, *, clip_id, media_id="", when=YESTERDAY_NOON, youtube_id="", video=True, stage="published", folder="Archive"):
    run = queue / folder / name
    (run / "source").mkdir(parents=True)
    (run / "editor").mkdir()
    (run / "publisher").mkdir()
    (run / "source" / "clip.json").write_text(json.dumps({"clip_id": clip_id, "author_handle": "streamer", "text": f"text {clip_id}"}), encoding="utf-8")
    if video:
        (run / "editor" / "clip_edited.mp4").write_bytes(b"video")
    (run / "editor" / "youtube_description.txt").write_text(f"yt {clip_id}", encoding="utf-8")
    platform = "instagram" if media_id else "youtube"
    register_run(
        name, stage=stage, platform=platform, source_clip_id=clip_id, post_id=media_id or youtube_id,
        published_at=when if stage == "published" else None,
    )
    if media_id and youtube_id:
        REPLAY_SLOTS[f"used-{clip_id}"] = {
            "run_id": f"used-{clip_id}", "platform": "youtube", "stage": "published", "source_clip_id": clip_id,
            "kind": "clip", "local_date": when.date().isoformat(), "slot_at": when,
        }
    return run


def slot_id(hour, day=TODAY):
    return f"replay-{day.isoformat()}-{hour:02d}"


def schedule(*hours, day=TODAY):
    for hour in hours:
        REPLAY_SLOTS[slot_id(hour, day)] = {
            "run_id": slot_id(hour, day), "account_id": "test", "kind": "youtube_replay", "stage": "pending",
            "platform": "youtube", "local_date": day.isoformat(),
            "slot_at": datetime(day.year, day.month, day.day, hour, tzinfo=NY), "creator_id": "", "creator_name": "",
            "source_clip_id": None, "queue_run_dir": None, "post_id": None, "post_url": None, "published_at": None,
        }


def earlier_post(day, clip_id):
    schedule(9, day=day)
    REPLAY_SLOTS[slot_id(9, day)].update(stage="published", source_clip_id=clip_id)


def make_config(queue):
    config = mock.MagicMock(spec=AppConfig)
    config.creators = ()
    config.queue_dir = queue
    config.timezone_name = "America/New_York"
    config.instagram_insights_api_version = GRAPH_API_VERSION
    config.youtube_selection_mode = "instagram_top"
    config.youtube_posts_per_day = 10
    config.youtube_source_days = 1
    config.youtube_start_hour = 0
    config.youtube_end_hour = 24
    config.replay_profile = "test"
    return config


class ReplayTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.queue = Path(self._tmp.name) / "Queue"
        self.queue.mkdir()
        install_postgres_state(self)
        self.replay = YouTubeReplay(make_config(self.queue))
        self.views = {}
        self.get = mock.Mock(side_effect=self._fake_get)
        self.token = mock.Mock(return_value="ig-token")
        self.upload = mock.Mock(side_effect=lambda config, item, **kwargs: {"id": f"yt-{item.clip_id}", "url": f"https://youtube.com/shorts/yt-{item.clip_id}"})
        self.posted = mock.Mock()
        self.failed = mock.Mock()
        self.screen = mock.Mock()
        self.ig = mock.Mock(side_effect=AssertionError("Instagram must never be called"))
        forbidden = mock.Mock(side_effect=AssertionError("unexpected live HTTP call"))
        for patcher in [
            mock.patch.object(replay_module.requests, "get", self.get),
            mock.patch.object(requests, "post", forbidden),
            mock.patch.object(requests, "put", forbidden),
            mock.patch.object(replay_module, "resolve_publish_access_token", self.token),
            mock.patch.object(replay_module, "publish_to_youtube", self.upload),
            mock.patch.object(replay_module, "screen_youtube_content", self.screen),
            mock.patch.object(replay_module, "youtube_is_configured", lambda config: True),
            mock.patch.object(replay_module, "send_failure_alert", self.failed),
            mock.patch.object(runner_module, "send_posted_alert", self.posted),
            mock.patch.object(runner_module, "posted_alert_details", return_value="details"),
            mock.patch.object(instagram_client, "publish_to_instagram", self.ig),
            mock.patch.object(runner_module, "publish_to_instagram", self.ig),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)

    def _fake_get(self, url, params=None, timeout=None):
        self.assertEqual("views", params["metric"])
        self.assertEqual("ig-token", params["access_token"])
        self.assertIn(f"graph.facebook.com/{GRAPH_API_VERSION}/", url)
        media_id = url.split("/")[-2]
        value = self.views[media_id]
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, FakeResponse) else views(value)

    def prepare(self, *hours, now=NOW):
        if hours:
            schedule(*hours)
        return self.replay.prepare(now)

    def assigned(self, day=TODAY):
        slots = sorted((run for run in REPLAY_SLOTS.values() if run["local_date"] == day.isoformat()),
                       key=lambda run: run["slot_at"])
        return [run["source_clip_id"] for run in slots if run["source_clip_id"]]

    def slot(self, hour):
        return REPLAY_SLOTS[slot_id(hour)]

    def post(self, hour, *, now=None):
        """Run one slot the way the pipeline does."""
        run = self.slot(hour)

        def started(clip_id):
            run.update(stage="publishing", source_clip_id=clip_id)

        def confirmed():
            run["stage"] = "published"

        uploaded = self.replay.process_due(
            now or datetime(2026, 10, 14, hour, 1, tzinfo=NY), dict(run),
            on_upload_started=started, on_upload_confirmed=confirmed,
        )
        if uploaded:
            run["stage"] = "published"
        else:
            run["stage"] = "publish_uncertain" if run["stage"] == "publishing" else "failed"
        return uploaded


class PrepareTests(ReplayTestCase):
    def test_open_slot_with_zero_quota_is_an_error(self):
        self.replay.config.youtube_posts_per_day = 0
        with self.assertRaisesRegex(ValueError, "quota"):
            self.prepare(9)
        self.token.assert_not_called()

    def test_day_without_slots_needs_nothing(self):
        self.assertTrue(self.prepare())
        self.get.assert_not_called()

    def test_slots_without_a_clip_are_skipped(self):
        archive(self.queue, "a", clip_id="a", media_id="ma")
        self.views = {"ma": 1}
        self.assertTrue(self.prepare(9, 10))
        self.assertEqual(["a"], self.assigned())
        self.assertEqual(["pending", "skipped"], [self.slot(9)["stage"], self.slot(10)["stage"]])
        self.assertEqual(str(self.queue / "Archive" / "a"), self.slot(9)["queue_run_dir"])

    def creator_archives(self):
        self.replay.config.creators = (
            Creator("one", 2, 1, {"STREAMER_NAME": "One"}),
            Creator("two", 2, 1, {"STREAMER_NAME": "Two"}),
        )
        self.replay.config.youtube_posts_per_day = 2
        for creator, scores in (("one", (100, 80)), ("two", (1000, 900))):
            for suffix, score in zip(("a", "b"), scores):
                name = creator + suffix
                archive(self.queue, name, clip_id=name, media_id=name)
                RUNS[name].update(creator_id=creator, creator_name=creator.title())
                self.views[name] = score

    def test_creator_youtube_quotas_do_not_allow_global_top_clips_to_take_over(self):
        self.creator_archives()
        self.assertTrue(self.prepare(9, 10))
        self.assertEqual({"onea", "twoa"}, set(self.assigned()))
        self.assertEqual({"One", "Two"}, {self.slot(9)["creator_name"], self.slot(10)["creator_name"]})

    def test_run_of_an_unconfigured_creator_is_skipped_without_blocking_others(self):
        self.creator_archives()
        RUNS["twoa"]["creator_id"] = "removed"
        self.assertTrue(self.prepare(9, 10))
        self.assertEqual({"onea", "twob"}, set(self.assigned()))

    def test_creator_without_eligible_posts_does_not_donate_quota(self):
        self.creator_archives()
        for name in ("onea", "oneb"):
            RUNS.pop(name)
        self.assertTrue(self.prepare(9, 10))
        self.assertEqual(["twoa"], self.assigned())

    def test_rejected_creator_slot_is_replaced_from_the_same_creator(self):
        self.creator_archives()
        with mock.patch.object(replay_module.random.SystemRandom, "shuffle", side_effect=lambda rows: rows.sort(key=lambda row: row["creator_id"])):
            self.assertTrue(self.prepare(9, 10))

        def screen(config, item):
            if item.clip_id == "onea":
                raise replay_module.YouTubePolicyError("blocked")

        self.screen.side_effect = screen
        self.assertTrue(self.post(9))
        self.assertEqual("oneb", self.upload.call_args.args[1].clip_id)

    def test_policy_rejection_picks_the_next_ranked_clip_and_alerts_once(self):
        for name, score in (("risky", 1000), ("next", 800), ("third", 700)):
            archive(self.queue, name, clip_id=name, media_id=f"m-{name}")
            self.views[f"m-{name}"] = score

        def screen(config, item):
            if item.clip_id == "risky":
                raise replay_module.YouTubePolicyError("AI identified credential phishing.")

        self.screen.side_effect = screen
        self.assertTrue(self.prepare(9))
        self.assertEqual(["next"], self.assigned())
        self.failed.assert_called_once()
        alert = self.failed.call_args.kwargs
        self.assertEqual("YouTube", alert["platform"])
        self.assertEqual("Rejected - risky", alert["subject"])
        self.assertIn("credential phishing", str(alert["error"]))
        self.assertIn("next-ranked", alert["details"])

    def test_policy_alert_failure_does_not_prevent_next_candidate_selection(self):
        archive(self.queue, "a", clip_id="a", media_id="ma")
        archive(self.queue, "b", clip_id="b", media_id="mb")
        self.views = {"ma": 20, "mb": 10}

        def screen(config, item):
            if item.clip_id == "a":
                raise replay_module.YouTubePolicyError("AI found a policy concern.")

        self.screen.side_effect = screen
        self.failed.side_effect = RuntimeError("SMTP unavailable")
        with self.assertLogs(replay_module.logger, "ERROR"):
            self.assertTrue(self.prepare(9))
        self.assertEqual(["b"], self.assigned())

    def test_all_screening_outages_leave_the_slots_open(self):
        archive(self.queue, "a", clip_id="a", media_id="ma")
        self.views = {"ma": 10}
        self.screen.side_effect = replay_module.YouTubeScreeningError("AI unavailable")
        with self.assertLogs(replay_module.logger, "ERROR"):
            self.assertFalse(self.prepare(9))
        self.assertEqual("pending", self.slot(9)["stage"])
        self.assertEqual([], self.assigned())

    def test_views_are_fetched_per_day_before_ranked_screening_and_older_day_is_fallback(self):
        earlier_post(YESTERDAY_NOON.date() - timedelta(days=2), "earlier")
        self.replay.config.youtube_source_days = 2
        archive(self.queue, "new_top", clip_id="new-top", media_id="m-new-top")
        archive(self.queue, "new_next", clip_id="new-next", media_id="m-new-next")
        archive(self.queue, "old_top", clip_id="old-top", media_id="m-old-top", when=YESTERDAY_NOON - timedelta(days=1))
        self.views = {"m-new-top": 100, "m-new-next": 50, "m-old-top": 1000}
        events = []
        original_get = self.get.side_effect

        def tracked_get(url, params=None, timeout=None):
            events.append(f"views:{url.split('/')[-2]}")
            return original_get(url, params=params, timeout=timeout)

        def screen(config, item):
            events.append(f"screen:{item.clip_id}")
            if item.clip_id == "new-top":
                raise replay_module.YouTubeScreeningError("invalid decision")
            if item.clip_id == "new-next":
                raise replay_module.YouTubePolicyError("blocked")

        self.get.side_effect = tracked_get
        self.screen.side_effect = screen
        with self.assertLogs(replay_module.logger, "ERROR"):
            self.assertTrue(self.prepare(9))
        self.assertEqual(
            ["views:m-new-next", "views:m-new-top", "screen:new-top", "screen:new-next",
             "views:m-old-top", "screen:old-top"],
            events,
        )
        self.assertEqual(["old-top"], self.assigned())

    def test_older_dates_are_not_checked_when_newest_date_fills_the_slot(self):
        earlier_post(YESTERDAY_NOON.date() - timedelta(days=2), "earlier")
        archive(self.queue, "new", clip_id="new", media_id="m-new")
        archive(self.queue, "old", clip_id="old", media_id="m-old", when=YESTERDAY_NOON - timedelta(days=1))
        self.views = {"m-new": 20, "m-old": 1000}
        self.assertTrue(self.prepare(9))
        self.assertEqual(["new"], self.assigned())
        self.assertEqual(["m-new"], [call.args[0].split("/")[-2] for call in self.get.call_args_list])

    def test_insights_version_is_configurable_and_publish_version_is_unchanged(self):
        config = make_config(self.queue)
        config.instagram_insights_api_version = "v23.0"
        replay = YouTubeReplay(config)
        self.get.side_effect = None
        self.get.return_value = views(7)
        self.assertEqual(7, replay.fetch_views("m1", "ig-token"))
        self.assertEqual("https://graph.facebook.com/v23.0/m1/insights", self.get.call_args.args[0])
        for version in ("v20.0", "v22.0", "latest", "v24.0/other"):
            config.instagram_insights_api_version = version
            with self.assertRaises(ValueError):
                YouTubeReplay(config)

    def test_no_yesterday_posts_skips_the_slots_without_api_calls(self):
        archive(self.queue, "old", clip_id="old", media_id="m-old", when=YESTERDAY_NOON - timedelta(days=1))
        self.assertTrue(self.prepare(9, 15))
        self.assertEqual(["skipped", "skipped"], [self.slot(9)["stage"], self.slot(15)["stage"]])
        self.get.assert_not_called()
        self.token.assert_not_called()

    def test_yesterday_uses_configured_timezone_boundaries(self):
        archive(self.queue, "a", clip_id="late", media_id="m1", when=datetime(2026, 10, 13, 23, 59, tzinfo=NY))
        archive(self.queue, "b", clip_id="today", media_id="m2", when=datetime(2026, 10, 14, 0, 10, tzinfo=NY))
        archive(self.queue, "c", clip_id="utc-before", media_id="m3", when=datetime(2026, 10, 13, 3, 30, tzinfo=timezone.utc))
        archive(self.queue, "d", clip_id="utc-early", media_id="m4", when=datetime(2026, 10, 13, 4, 30, tzinfo=timezone.utc))
        self.views = {"m1": 10, "m4": 20}
        # The scheduler may pass UTC; "today" is still evaluated in the publisher timezone.
        self.assertTrue(self.prepare(9, 10, 11, now=NOW.astimezone(timezone.utc)))
        self.assertEqual(["utc-early", "late"], self.assigned())
        self.assertEqual({"m1", "m4"}, {call.args[0].split("/")[-2] for call in self.get.call_args_list})

    def test_replay_discovers_creator_scoped_archive_folders(self):
        creator_queue = self.queue / "creator"
        creator_queue.mkdir()
        archive(creator_queue, "nested", clip_id="nested", media_id="m-nested")
        self.views = {"m-nested": 10}
        self.assertTrue(self.prepare(9))
        self.assertEqual(["nested"], self.assigned())

    def test_ranks_by_views_with_deterministic_ties_exclusions_and_cap(self):
        archive(self.queue, "r1", clip_id="low", media_id="m-low")
        archive(self.queue, "r2", clip_id="tie-b", media_id="m-tb")
        archive(self.queue, "r3", clip_id="tie-a", media_id="m-ta")
        archive(self.queue, "r4", clip_id="tie-early", media_id="m-te", when=YESTERDAY_NOON - timedelta(hours=1))
        archive(self.queue, "r5", clip_id="top", media_id="m-top", folder="processing")
        archive(self.queue, "r6", clip_id="both", media_id="m-both", youtube_id="yt-already")
        archive(self.queue, "r7", clip_id="novideo", media_id="m-nv", video=False)
        archive(self.queue, "r8", clip_id="history", media_id="m-h")
        archive(self.queue, "r9", clip_id="yt-only", youtube_id="yt2")
        archive(self.queue, "r10_failed", clip_id="failed", media_id="m-f", stage="failed")
        archive(self.queue, "r11", clip_id="partial-ig", media_id="m-p")
        archive(self.queue, "r12", clip_id="top", media_id="m-top-dup")
        earlier_post(YESTERDAY_NOON.date(), "history")
        self.views = {"m-low": 1, "m-tb": 50, "m-ta": 50, "m-te": 50, "m-top": 900, "m-top-dup": 100, "m-p": 7}

        self.assertTrue(self.prepare(18, 15, 12, 9))
        self.assertEqual(["top", "tie-early", "tie-a", "tie-b"], self.assigned())
        fetched = {call.args[0].split("/")[-2] for call in self.get.call_args_list}
        for media_id in ("m-both", "m-nv", "m-f", "m-h"):
            self.assertNotIn(media_id, fetched)

    def test_missing_transient_views_retries_after_checking_every_candidate_that_day(self):
        archive(self.queue, "a", clip_id="ok", media_id="m1")
        archive(self.queue, "b", clip_id="nometric", media_id="m2")
        archive(self.queue, "c", clip_id="unsupported", media_id="m3")
        self.views = {
            "m1": 3,
            "m2": FakeResponse(200, {"data": []}),
            "m3": FakeResponse(400, {"error": {"code": 100, "message": "metric not supported"}}),
        }
        with self.assertLogs(replay_module.logger, "WARNING") as logs:
            self.assertFalse(self.prepare(9, 10, 11))
        self.assertEqual([], self.assigned())
        self.assertTrue(any("nometric" in line for line in logs.output))
        self.assertEqual({"m1", "m2", "m3"}, {call.args[0].split("/")[-2] for call in self.get.call_args_list})
        self.screen.assert_not_called()
        self.views["m2"] = 10
        self.assertTrue(self.prepare())
        self.assertEqual(["nometric", "ok"], self.assigned())

    def test_transient_insights_error_leaves_slots_open_then_retry_succeeds(self):
        archive(self.queue, "a", clip_id="c1", media_id="m1")
        archive(self.queue, "b", clip_id="c2", media_id="m2")
        schedule(9, 10)
        for transient in (
            FakeResponse(500, {"error": {"code": 2, "message": "service"}}),
            FakeResponse(400, {"error": {"code": 4, "message": "rate"}}),
            requests.ConnectionError("down"),
            FakeResponse(400, {"error": {"code": 190, "message": "expired"}}),
            FakeResponse(400, {"error": {"code": 10, "message": "permission denied"}}),
            FakeResponse(403, {"error": {"code": 200, "message": "permission denied"}}),
        ):
            self.views = {"m1": 10, "m2": transient}
            with self.assertLogs(replay_module.logger, "ERROR"):
                self.assertFalse(self.prepare())
            self.assertEqual([], self.assigned())
        self.views = {"m1": 10, "m2": 20}
        self.assertTrue(self.prepare())
        self.assertEqual(["c2", "c1"], self.assigned())

    def test_token_failure_returns_false(self):
        archive(self.queue, "a", clip_id="c1", media_id="m1")
        self.token.side_effect = ValueError("INSTAGRAM_ACCESS_TOKEN is required")
        with self.assertLogs(replay_module.logger, "ERROR"):
            self.assertFalse(self.prepare(9))
        self.get.assert_not_called()

    def test_assigned_slots_are_never_reranked(self):
        archive(self.queue, "a", clip_id="c1", media_id="m1")
        archive(self.queue, "b", clip_id="c2", media_id="m2")
        self.views = {"m1": 10, "m2": 20}
        self.assertTrue(self.prepare(9, 10))
        self.get.reset_mock()
        self.views = {"m1": 999, "m2": 1}
        self.assertTrue(YouTubeReplay(make_config(self.queue)).prepare(NOW + timedelta(hours=5)))
        self.assertEqual(["c2", "c1"], self.assigned())
        self.get.assert_not_called()

    def test_database_write_failure_is_explicit(self):
        schedule(9)
        with mock.patch.object(run_store, "assign_replay_clips", side_effect=OSError("database unavailable")):
            with self.assertRaisesRegex(OSError, "database unavailable"):
                self.replay.prepare(NOW)

    def test_requires_aware_datetimes(self):
        with self.assertRaises(ValueError):
            self.replay.prepare(NOW.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            self.replay.process_due(NOW.replace(tzinfo=None), {})


class ProcessDueTests(ReplayTestCase):
    def prepared(self):
        archive(self.queue, "run_a", clip_id="a", media_id="ma")
        archive(self.queue, "run_b", clip_id="b", media_id="mb")
        archive(self.queue, "run_c", clip_id="c", media_id="mc")
        self.views = {"ma": 30, "mb": 20, "mc": 10}
        self.assertTrue(self.prepare(9, 12, 15))

    def one_slot(self, *clips):
        for clip_id, score in zip(clips, (30, 20, 10)):
            archive(self.queue, f"run_{clip_id}", clip_id=clip_id, media_id=f"m{clip_id}")
            self.views[f"m{clip_id}"] = score
        self.replay.config.youtube_posts_per_day = 1
        self.assertTrue(self.prepare(9))

    def test_publish_time_ai_rejection_uses_the_next_ranked_clip_without_spending_quota(self):
        self.one_slot("a", "b", "c")

        def screen(config, item):
            if item.clip_id in ("a", "b"):
                raise replay_module.YouTubePolicyError("AI found targeted harassment.")

        self.screen.side_effect = screen
        self.assertTrue(self.post(9))
        self.upload.assert_called_once()
        self.assertEqual("c", self.upload.call_args.args[1].clip_id)
        self.assertEqual("c", self.slot(9)["source_clip_id"])
        self.assertEqual(str(self.queue / "Archive" / "run_c"), self.slot(9)["queue_run_dir"])
        self.assertEqual({"a", "b"}, {call.kwargs["clip_id"] for call in self.failed.call_args_list})
        self.assertIn("next-ranked clip: c (10 Instagram views)", self.failed.call_args.kwargs["details"])

    def test_publish_time_ai_outage_without_a_replacement_keeps_the_clip_eligible(self):
        self.one_slot("a")
        self.screen.side_effect = replay_module.YouTubeScreeningError("AI unavailable")
        with self.assertLogs(replay_module.logger, "ERROR"):
            self.assertFalse(self.post(9))
        self.assertIsNone(self.slot(9)["source_clip_id"])
        self.upload.assert_not_called()
        self.failed.assert_not_called()

    def test_publish_time_ai_outage_uses_the_next_ranked_clip(self):
        self.one_slot("a", "b")

        def screen(config, item):
            if item.clip_id == "a":
                raise replay_module.YouTubeScreeningError("AI unavailable")

        self.screen.side_effect = screen
        self.assertTrue(self.post(9))
        self.assertEqual("b", self.upload.call_args.args[1].clip_id)

    def test_publish_time_ai_rejection_without_a_replacement_does_not_upload(self):
        self.one_slot("a")
        self.screen.side_effect = replay_module.YouTubePolicyError("AI found a policy violation.")
        self.assertFalse(self.post(9))
        self.assertEqual("failed", self.slot(9)["stage"])
        self.upload.assert_not_called()
        self.failed.assert_called_once()
        self.assertIn("No eligible replacement", self.failed.call_args.kwargs["details"])

    def test_slot_that_is_not_due_is_not_uploaded(self):
        self.prepared()
        self.assertFalse(self.post(9, now=datetime(2026, 10, 14, 8, 59, tzinfo=NY)))
        self.upload.assert_not_called()

    def test_uploads_due_clip_to_youtube_only_with_archived_metadata(self):
        self.prepared()
        stage_at_notify = []
        self.posted.side_effect = lambda **kwargs: stage_at_notify.append(dict(self.slot(9)))

        def upload(config, item, **kwargs):
            kwargs["on_upload_started"]()
            kwargs["on_upload_confirmed"]()
            return {"id": "yt-a", "url": "https://youtube.com/shorts/yt-a"}

        self.upload.side_effect = upload
        self.assertTrue(self.post(9))
        item = self.upload.call_args.args[1]
        self.assertEqual("a", item.clip_id)
        self.assertEqual(self.queue / "Archive" / "run_a" / "editor" / "clip_edited.mp4", item.video_path)
        self.assertEqual("yt a", item.youtube_description)
        self.ig.assert_not_called()
        self.assertEqual("youtube", self.posted.call_args.kwargs["platform"])
        # The post is durable before anyone is told the upload succeeded.
        self.assertEqual(("published", "yt-a"), (stage_at_notify[0]["stage"], stage_at_notify[0]["post_id"]))

    def test_run_is_marked_publishing_with_its_clip_before_upload(self):
        self.prepared()
        events = []

        def upload(config, item, **kwargs):
            kwargs["on_upload_started"]()
            events.append((self.slot(12)["stage"], self.slot(12)["source_clip_id"], item.clip_id))
            return {"id": "yt-b"}

        self.upload.side_effect = upload
        self.assertTrue(self.post(12))
        self.assertEqual([("publishing", "b", "b")], events)

    def test_crash_during_upload_never_posts_that_clip_again(self):
        self.prepared()

        def upload(config, item, **kwargs):
            kwargs["on_upload_started"]()
            raise KeyboardInterrupt

        self.upload.side_effect = upload
        with self.assertRaises(KeyboardInterrupt):
            self.post(9)
        self.upload.reset_mock(side_effect=True)
        self.slot(12).update(source_clip_id="a", queue_run_dir=self.slot(9)["queue_run_dir"])
        with self.assertLogs(replay_module.logger, "ERROR"):
            self.assertFalse(self.post(12))
        self.upload.assert_not_called()

    def test_failure_alerts_once_and_later_slots_continue(self):
        self.prepared()
        self.upload.side_effect = [RuntimeError("quota exceeded"), {"id": "yt-b", "url": "u"}]
        with self.assertLogs(replay_module.logger, "ERROR"):
            self.assertFalse(self.post(9))
        self.failed.assert_called_once()
        self.assertEqual("YouTube", self.failed.call_args.kwargs["platform"])
        self.assertTrue(self.post(12))
        self.assertEqual(["failed", "published", "pending"], [self.slot(hour)["stage"] for hour in (9, 12, 15)])

    def test_missing_archive_media_fails_without_upload(self):
        self.prepared()
        (self.queue / "Archive" / "run_a" / "editor" / "clip_edited.mp4").unlink()
        with self.assertLogs(replay_module.logger, "ERROR"):
            self.assertFalse(self.post(9))
        self.upload.assert_not_called()
        self.failed.assert_called_once()

    def test_unconfigured_youtube_is_an_explicit_failure(self):
        self.prepared()
        with mock.patch.object(replay_module, "youtube_is_configured", lambda config: False), self.assertLogs(replay_module.logger, "ERROR"):
            self.assertFalse(self.post(9))
        self.upload.assert_not_called()
        self.failed.assert_called_once()

    def test_clip_already_on_youtube_is_not_uploaded(self):
        self.prepared()
        earlier_post(YESTERDAY_NOON.date(), "a")
        with self.assertLogs(replay_module.logger, "ERROR"):
            self.assertFalse(self.post(9))
        self.upload.assert_not_called()

    def test_notification_failure_does_not_undo_success(self):
        self.prepared()
        self.posted.side_effect = RuntimeError("smtp down")
        self.assertTrue(self.post(9))

    def test_published_clip_is_excluded_from_next_days_ranking(self):
        self.prepared()
        self.assertTrue(self.post(9))
        # The same clip posted to IG again the next day must not be replayed twice.
        archive(self.queue, "run_a_again", clip_id="a", media_id="ma2", when=datetime(2026, 10, 14, 12, 0, tzinfo=NY))
        self.views = {"ma2": 999}
        tomorrow = TODAY + timedelta(days=1)
        schedule(9, day=tomorrow)
        self.assertTrue(self.replay.prepare(NOW + timedelta(days=1)))
        self.assertEqual([], self.assigned(tomorrow))

    def test_nothing_is_uploaded_after_the_posting_window(self):
        self.replay.config.youtube_start_hour = 10
        self.replay.config.youtube_end_hour = 12
        archive(self.queue, "a", clip_id="a", media_id="ma")
        self.views = {"ma": 30}
        self.assertTrue(self.prepare(11))
        self.assertFalse(self.post(11, now=datetime(2026, 10, 14, 12, 0, tzinfo=NY)))
        self.upload.assert_not_called()

    def test_disabled_quota_and_shared_mode_block_uploads(self):
        self.prepared()
        self.replay.config.youtube_posts_per_day = 0
        self.assertFalse(self.post(9))
        self.replay.config.youtube_posts_per_day = 1
        self.replay.config.youtube_selection_mode = "shared"
        self.assertFalse(self.post(9))
        self.upload.assert_not_called()

    def test_quota_caps_the_days_attempts(self):
        self.prepared()
        self.replay.config.youtube_posts_per_day = 1
        self.assertTrue(self.post(9))
        self.assertFalse(self.post(15))
        self.upload.assert_called_once()

    def test_replay_uses_archived_ai_summary_without_youtube_metadata(self):
        from clippublisher.queue import build_queue_item
        from clippublisher.youtube_client import build_title

        self.prepared()
        run = self.queue / "Archive" / "run_a"
        (run / "editor" / "youtube_description.txt").unlink()
        (run / "ai").mkdir()
        summary = "Archived AI highlight.\n\nMore detail.\n\n#clutch"
        (run / "ai" / "summary.txt").write_text(summary, encoding="utf-8")
        self.assertTrue(self.post(9))
        item = self.upload.call_args.args[1]
        self.assertEqual(summary, item.description)
        self.assertEqual("", item.youtube_description)
        config = make_config(self.queue)
        config.creators = (Creator("sample", 1, 1.0, {"STREAMER_NAME": "Sample"}),)
        config.streamer_hashtag = ""
        self.assertEqual("Archived AI highlight. #clutch", build_title(config, item))
        self.assertEqual("", build_queue_item(run).description)
        (run / "editor" / "description.txt").write_text("Preferred editor metadata", encoding="utf-8")
        self.assertEqual("Preferred editor metadata", build_queue_item(run, use_ai_summary=True).description)


if __name__ == "__main__":
    unittest.main()
