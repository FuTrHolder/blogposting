"""Offline A-plan regression tests; never contact Instagram, GitHub or D1."""
import importlib.util
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import dashboard_client

ROOT = Path(__file__).resolve().parents[1]
COVER = "https://github.com/FuTrHolder/blogposting/releases/download/dashboard-assets/carousel_instagram_evening_20261229_2109_01.jpg"
SECOND = COVER.replace("_01.jpg", "_02.jpg")


def load_module(name, path, dependencies):
    # Load real production functions while stubbing unrelated integrations.
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict("sys.modules", dependencies):
        spec.loader.exec_module(module)
    return module


class InstagramDashboardCoverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pipeline = load_module("cover_test_pipeline", "marketing/main_marketing.py", {
            "tistory_crawler.crawler": SimpleNamespace(TistoryCrawler=Mock()),
            "content_adapter.adapter": SimpleNamespace(ContentAdapter=Mock()),
            "video_generator.generator": SimpleNamespace(VideoGenerator=Mock()),
            "video_generator.thumbnail": SimpleNamespace(SNSThumbnailGenerator=Mock()),
            "platform_publishers.publishers": SimpleNamespace(PublisherDispatcher=Mock()),
            "state_manager": SimpleNamespace(GistStateManager=Mock()),
        })
        cls.publisher = load_module("cover_test_publisher", "marketing/platform_publishers/publishers.py", {
            "google.oauth2.credentials": SimpleNamespace(Credentials=Mock()),
            "googleapiclient.discovery": SimpleNamespace(build=Mock()),
            "googleapiclient.http": SimpleNamespace(MediaFileUpload=Mock()),
        })

    def setUp(self):
        self.content = {"instagram_carousel_urls": [COVER, SECOND]}
        self.paths = {"instagram": "legacy.jpg",
                      "instagram_carousel": ["cover.jpg", "second.jpg"]}
        self.ig = object.__new__(self.publisher.InstagramPublisher)
        self.ig.account_id = "test"
        self.ig.access_token = "fixture"
        self.ig._publish_carousel = Mock()
        self.ig._resolve_image_url = Mock(return_value="fallback")
        self.ig._publish_image = Mock(return_value={"status": "ok", "message": "single"})

    def test_publisher_marks_only_successful_carousel(self):
        self.ig._publish_carousel.return_value = {"status": "ok", "message": "carousel"}
        result = self.ig.publish(self.content, self.paths)
        self.assertEqual(result["media_type"], "carousel")
        self.ig._publish_image.assert_not_called()

    def test_publisher_single_fallback_not_marked(self):
        self.ig._publish_carousel.return_value = {"status": "error", "message": "failed"}
        result = self.ig.publish(self.content, self.paths)
        self.assertEqual(result["status"], "ok")
        self.assertNotIn("media_type", result)
        self.assertIn("단일 이미지 대체 게시 성공", result["message"])
        self.assertIn("carousel_publish_failed", result["message"])
        self.ig._publish_image.assert_called_once()

    def test_source_carousel_is_marked_as_carousel_not_single_image(self):
        self.ig._publish_carousel.return_value = {"status": "ok", "message": "carousel"}
        result = self.ig.publish({**self.content, "instagram_carousel_mode": "source"}, self.paths)
        self.assertEqual(result["media_type"], "carousel")
        self.assertIn("원문 기반 캐러셀", result["message"])
        self.ig._publish_image.assert_not_called()

    def test_missing_carousel_reports_explicit_reason_for_single_image(self):
        result = self.ig.publish({"instagram_carousel_mode": "unavailable"}, self.paths)
        self.assertEqual(result["status"], "ok")
        self.assertIn("unavailable", result["message"])
        self.ig._publish_carousel.assert_not_called()
        self.ig._publish_image.assert_called_once()

    def test_successful_carousel_uses_exact_first_slide(self):
        with patch.object(dashboard_client, "push_marketing_result") as push:
            self.pipeline._push_results_to_dashboard(
                "2026-12-29", "evening", self.content, self.paths,
                {"instagram": {"status": "ok", "media_type": "carousel"}},
            )
        self.assertEqual(push.call_args.kwargs["thumbnail_path"], "cover.jpg")
        self.assertEqual(push.call_args.kwargs["thumbnail_public_url"], COVER)

    def test_legacy_and_failed_carousel_keep_original_path(self):
        for result in ({"status": "ok"}, {"status": "error", "media_type": "carousel"},
                       {"status": "skip"}):
            with self.subTest(result=result), patch.object(dashboard_client, "push_marketing_result") as push:
                self.pipeline._push_results_to_dashboard(
                    "2026-12-29", "evening", self.content, self.paths, {"instagram": result},
                )
                self.assertEqual(push.call_args.kwargs["thumbnail_path"], "legacy.jpg")
                self.assertEqual(push.call_args.kwargs["thumbnail_public_url"], "")

    def test_other_platform_ignores_carousel(self):
        with patch.object(dashboard_client, "push_marketing_result") as push:
            self.pipeline._push_results_to_dashboard(
                "2026-12-29", "evening", self.content, {**self.paths, "facebook": "fb.jpg"},
                {"facebook": {"status": "ok", "media_type": "carousel"}},
            )
        self.assertEqual(push.call_args.kwargs["thumbnail_path"], "fb.jpg")
        self.assertEqual(push.call_args.kwargs["thumbnail_public_url"], "")


class DashboardCoverUploadTests(unittest.TestCase):
    def setUp(self):
        self.env = {"DASHBOARD_API_URL": "https://dashboard.example.invalid",
                    "GITHUB_REPOSITORY": "FuTrHolder/blogposting"}

    def test_reuse_valid_release_cover_without_upload(self):
        with (patch.dict(os.environ, self.env, clear=True),
              patch.object(dashboard_client, "_upload_asset") as upload,
              patch.object(dashboard_client.requests, "post") as post):
            self.assertTrue(dashboard_client.push_marketing_result(
                "2026-12-29", "evening", "instagram", "ok", "success",
                thumbnail_path="cover.jpg", thumbnail_public_url=COVER,
            ))
        upload.assert_not_called()
        self.assertEqual(post.call_args.kwargs["json"]["thumbnail_url"], COVER)

    def test_reject_nonproject_or_noncover_urls(self):
        with patch.dict(os.environ, self.env, clear=True):
            for url in (COVER.replace("github.com", "evil.example"),
                        COVER.replace("FuTrHolder", "other"), SECOND,
                        COVER + "?token=invalid", COVER.replace("https:", "http:"),
                        COVER.replace("github.com", "user@github.com")):
                with self.subTest(url=url):
                    self.assertFalse(dashboard_client._is_carousel_cover_release_url(url))

    def test_invalid_url_uploads_local_cover_not_foreign_url(self):
        with (patch.dict(os.environ, self.env, clear=True),
              patch.object(dashboard_client, "_upload_asset", return_value="local-cover-url") as upload,
              patch.object(dashboard_client.requests, "post") as post):
            self.assertTrue(dashboard_client.push_marketing_result(
                "2026-12-29", "evening", "instagram", "ok", "success",
                thumbnail_path="cover.jpg", thumbnail_public_url="https://evil.example/cover.jpg",
            ))
        upload.assert_called_once_with("cover.jpg", "thumb_2026-12-29_evening_instagram.jpg")
        self.assertEqual(post.call_args.kwargs["json"]["thumbnail_url"], "local-cover-url")


if __name__ == "__main__":
    unittest.main()
