import importlib
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

import gemini_client
from marketing.tistory_crawler.crawler import BlogPost, TistoryCrawler


def entry(number, title, published=time.struct_time((2026, 12, 19, 0, 15, 0, 5, 353, 0))):
    return dict(link=f"https://seedsup.tistory.com/{number}", title=title, published_parsed=published)


class SelectedPostTests(unittest.TestCase):
    def setUp(self):
        self.target = entry(1, "선택한 글")
        self.newer = entry(2, "최신 글")
        self.parser = Mock(return_value=BlogPost(
            "선택한 글", self.target["link"], "", "본문", "", [], "", "id", "morning",
        ))
        self.crawler = TistoryCrawler()
        self.crawler._load_feed = Mock(return_value=SimpleNamespace(entries=[self.newer, self.target]))
        self.crawler._parse_post = self.parser

    def test_title_matches_the_selected_post_even_when_not_latest(self):
        selected = self.crawler.get_selected_post("2026-12-19", "선택한 글", "")
        self.assertEqual(selected["url"], self.target["link"])
        self.parser.assert_called_once_with(self.target, self.crawler._make_post_id(self.target["link"]))

    def test_explicit_url_is_required_when_provided(self):
        self.assertIsNone(self.crawler.get_selected_post("2026-12-19", "선택한 글", self.newer["link"]))
        self.parser.assert_not_called()
        selected = self.crawler.get_selected_post("2026-12-19", "", self.target["link"] + "/")
        self.assertEqual(selected["url"], self.target["link"])

    def test_date_and_ambiguity_fail_before_article_fetch(self):
        self.assertIsNone(self.crawler.get_selected_post("2026-12-18", "선택한 글", ""))
        self.crawler._load_feed.return_value.entries.append(entry(3, "선택한 글"))
        self.assertIsNone(self.crawler.get_selected_post("2026-12-19", "선택한 글", ""))
        self.parser.assert_not_called()


class MarketingEntryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        dependencies = {
            "content_adapter.adapter": SimpleNamespace(ContentAdapter=Mock()),
            "video_generator.generator": SimpleNamespace(VideoGenerator=Mock()),
            "video_generator.thumbnail": SimpleNamespace(SNSThumbnailGenerator=Mock()),
            "platform_publishers.publishers": SimpleNamespace(PublisherDispatcher=Mock()),
            "state_manager": SimpleNamespace(GistStateManager=Mock()),
        }
        with patch.dict("sys.modules", dependencies):
            cls.module = importlib.import_module("marketing.main_marketing")

    def setUp(self):
        self.env = {
            "MARKETING_POST_DATE": "2026-12-19",
            "MARKETING_MODE": "evening",
            "MARKETING_POST_TITLE": "선택한 글",
            "GEMINI_API_KEY": "fixture",
        }

    def test_duplicate_closes_as_skipped_before_publish(self):
        pipeline = self.module
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(pipeline, "TistoryCrawler") as crawler,
            patch.object(pipeline, "GistStateManager") as state,
            patch.object(pipeline.dashboard_client, "push_marketing_progress", return_value=True) as progress,
            patch.object(pipeline, "ContentAdapter") as adapter,
            patch.object(pipeline, "PublisherDispatcher") as publisher,
        ):
            crawler.return_value.get_selected_post.return_value = {
                "post_id": "already-posted", "title": "선택한 글", "mode": "morning",
            }
            state.return_value.is_already_processed.return_value = True
            pipeline.main()
        crawler.return_value.get_selected_post.assert_called_once_with("2026-12-19", "선택한 글", "")
        crawler.return_value.get_post_as_dict.assert_not_called()
        self.assertEqual([c.kwargs["status"] for c in progress.call_args_list], ["running", "skipped"])
        self.assertEqual(progress.call_args.kwargs["mode"], "evening")
        adapter.assert_not_called()
        publisher.assert_not_called()

    def test_missing_target_fails_without_falling_back_or_publishing(self):
        pipeline = self.module
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(pipeline, "TistoryCrawler") as crawler,
            patch.object(pipeline.dashboard_client, "push_marketing_progress", return_value=True) as progress,
            patch.object(pipeline, "PublisherDispatcher") as publisher,
            self.assertRaises(SystemExit),
        ):
            crawler.return_value.get_selected_post.return_value = None
            pipeline.main()
        crawler.return_value.get_post_as_dict.assert_not_called()
        self.assertEqual(progress.call_args.kwargs["status"], "failed")
        publisher.assert_not_called()

    def test_selected_post_reaches_mock_publisher_with_selected_mode(self):
        pipeline = self.module
        selected = {"post_id": "selected", "title": "선택한 글",
                    "url": "https://seedsup.tistory.com/1", "mode": "morning"}
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(pipeline, "TistoryCrawler") as crawler,
            patch.object(pipeline, "GistStateManager") as state,
            patch.object(pipeline, "ContentAdapter") as adapter,
            patch.object(pipeline, "VideoGenerator") as video,
            patch.object(pipeline, "SNSThumbnailGenerator") as thumbnail,
            patch.object(pipeline, "PublisherDispatcher") as publisher,
            patch.object(pipeline.dashboard_client, "shorten_url", return_value=selected["url"]),
            patch.object(pipeline.dashboard_client, "push_marketing_progress", return_value=True) as progress,
            patch.object(pipeline, "_push_results_to_dashboard"),
        ):
            crawler.return_value.get_selected_post.return_value = selected.copy()
            state.return_value.is_already_processed.return_value = False
            adapter.return_value.generate_all.return_value = {"blog_url": selected["url"]}
            video.return_value.generate_with_text_only_fallback.return_value = None
            video.return_value.generate_tiktok_with_fallback.return_value = None
            video.return_value.last_tiktok_hashtags = []
            thumbnail.return_value.generate_all.return_value = {}
            publisher.return_value.publish_all.return_value = {"youtube": {"status": "ok"}}
            pipeline.main()
        adapter.return_value.generate_all.assert_called_once_with(dict(selected, mode="evening"))
        self.assertEqual(publisher.return_value.publish_all.call_args.kwargs["content"]["blog_url"], selected["url"])
        self.assertEqual(progress.call_args.kwargs["status"], "completed")

    def test_gemini_failure_keeps_the_post_eligible_for_retry(self):
        pipeline = self.module
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(pipeline, "TistoryCrawler") as crawler,
            patch.object(pipeline, "GistStateManager") as state,
            patch.object(pipeline, "ContentAdapter") as adapter,
            patch.object(pipeline, "PublisherDispatcher") as publisher,
            patch.object(pipeline.dashboard_client, "push_marketing_progress", return_value=True) as progress,
            self.assertRaises(SystemExit),
        ):
            crawler.return_value.get_selected_post.return_value = {
                "post_id": "selected", "title": "선택한 글", "mode": "morning",
            }
            state.return_value.is_already_processed.return_value = False
            adapter.return_value.generate_all.side_effect = gemini_client.GeminiError("timeout")
            pipeline.main()
        state.return_value.mark_as_processed.assert_not_called()
        self.assertEqual(progress.call_args.kwargs["status"], "failed")
        publisher.assert_not_called()


def gemini_response(status=200):
    return Mock(status_code=status, json=Mock(return_value={
        "candidates": [{"content": {"parts": [{"text": "{}"}]}}],
    }))


class GeminiFallbackTests(unittest.TestCase):
    def test_timeout_and_503_switch_models_without_sleeping(self):
        for first in (requests.ReadTimeout(), gemini_response(503)):
            with (
                self.subTest(first=first),
                patch.object(gemini_client.requests, "post", side_effect=[first, gemini_response()]) as post,
                patch.object(gemini_client.time, "sleep") as sleep,
            ):
                result = gemini_client.call_gemini_text("fixture", "", "", ["primary", "fallback"])
                self.assertEqual(result, "{}")
                self.assertIn("/models/primary:", post.call_args_list[0].args[0])
                self.assertIn("/models/fallback:", post.call_args_list[1].args[0])
                self.assertEqual(post.call_args_list[0].kwargs["timeout"], (5, 45))
                sleep.assert_not_called()

    def test_exhausted_budget_stops_before_the_next_request(self):
        with (
            patch.object(gemini_client.time, "monotonic", side_effect=[0, 0, 5, 5]),
            patch.object(gemini_client.requests, "post", side_effect=requests.ReadTimeout()) as post,
            self.assertRaisesRegex(gemini_client.GeminiError, "예산"),
        ):
            gemini_client.call_gemini_text("fixture", "", "", ["primary", "fallback"], retry_budget=5)
        post.assert_called_once()


if __name__ == "__main__":
    unittest.main()
