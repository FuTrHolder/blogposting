import json
import unittest
from datetime import date
from unittest.mock import patch

from content_generator import ContentGenerator, _market_context
from news_fetcher import NewsFetcher


def close(stamp, price):
    return dict(kind="regular", as_of=stamp, price=price, usable=True)


class QuoteDateTests(unittest.TestCase):
    def test_fresh_fallback_replaces_delayed_etf(self):
        fetcher = NewsFetcher("fixture")
        with (
            patch("news_fetcher._expected_last_session_date", return_value=date(2026, 12, 22)),
            patch("news_fetcher.time.sleep"),
            patch.object(fetcher, "_fetch_fear_greed", return_value={}),
            patch.object(fetcher, "_fetch_quote", side_effect=lambda _: close("2026-12-21", "123")),
            patch.object(fetcher, "_fetch_yahoo_quote", side_effect=lambda _: close("2026-12-22", "456")),
        ):
            quotes = fetcher.get_market_summary("morning")
        self.assertEqual(quotes["NASDAQ"]["price"], "456")
        self.assertNotIn("NASDAQ (QQQ ETF 기준)", quotes)

    def test_no_valid_close_stops_before_gemini(self):
        generator = ContentGenerator("fixture")
        for stamp in ["2026-12-21", "2026-12-23", "", "invalid"]:
            with self.subTest(stamp=stamp), patch.object(generator, "_call_gemini") as call:
                with self.assertRaisesRegex(ValueError, "사용 가능한 시세"):
                    generator.generate_post(
                        date="2026-12-23", us_market_date="2026년 12월 22일",
                        market_data={"NASDAQ": close(stamp, "123")}, news_list=[], mode="morning",
                    )
                call.assert_not_called()

    def test_partial_delay_notice_and_no_stale_numbers_in_prompt(self):
        generator = ContentGenerator("fixture")
        data = {
            "S&P 500": close("2026-12-22", "7500.00"),
            "NASDAQ": dict(close("2026-12-21", "19999.01"), change_pct="-8.75%", direction="급락"),
        }
        raw = json.dumps(dict(title="시장 리뷰", content="<p>" + "시장 흐름을 살펴봅니다. " * 40 + "</p>"))
        with patch.object(generator, "_call_gemini", return_value=raw) as call:
            post = generator.generate_post(
                date="2026-12-23", us_market_date="2026-12-22",
                market_data=data, news_list=[], mode="morning",
            )
        prompt = call.call_args.args[1]
        self.assertIn("미국 2026-12-22 정규장 종가", prompt)
        self.assertIn("7500.00", prompt)
        for value in ["19999.01", "-8.75%", "급락"]:
            self.assertNotIn(value, prompt)
        self.assertIn("NASDAQ (미국 기준일 2026-12-21)", post["content"])

    def test_evening_futures_survive_delayed_close(self):
        data = {
            "DOW": dict(close("2026-12-22", "111"), stale=True),
            "ETF": dict(close("2026-12-22", "222"), usable=False),
            "선물": dict(kind="futures", price="456", as_of="12-23 07:00 EST",
                       as_of_kst="12-23 21:00 KST", basis="선물"),
        }
        text, _ = _market_context(data, "evening", "2026-12-22")
        self.assertIn("종가 미확인", text)
        self.assertIn("12-23 21:00 KST", text)
        self.assertIn("456", text)
        self.assertNotIn("111", text)
        self.assertNotIn("222", text)
        with self.assertRaises(ValueError):
            _market_context(data, "morning", "2026-12-22")
