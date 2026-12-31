"""Offline tests. Run: cd marketing && python -m unittest discover -s tests -p 'test_carousel_editorial.py'."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from video_generator.carousel_editorial import normalize_carousel, prepare_carousel, source_carousel, render_carousel_slide
from video_generator.thumbnail import SNSThumbnailGenerator
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from content_adapter.adapter import ContentAdapter

class CarouselEditorialTest(unittest.TestCase):
    def setUp(self):
        self.source="NASDAQ +0.8% S&P 500 +0.4%. 금리 전망과 기업 실적"
        self.raw=[{"headline":"오늘의 시장","body":"금리 전망과 기업 실적"} for _ in range(6)]
        self.raw[1]["metrics"]=[
            {"label":"NASDAQ","value":"+0.8%","evidence":"NASDAQ +0.8%"},
            {"label":"S&P 500","value":"+0.4%","evidence":"S&P 500 +0.4%"},
            {"label":"NASDAQ","value":"+8%","evidence":"NASDAQ +8%"},
        ]

    def test_normalization_and_evidence(self):
        cards=normalize_carousel(self.raw,self.source)
        self.assertEqual([x["slide"] for x in cards],list(range(1,7)))
        self.assertEqual(len(cards[1]["metrics"]),2)
        self.assertEqual(normalize_carousel(self.raw[:3],self.source),[])
        self.raw[0]["headline"]="NASDAQ +8%"
        self.assertEqual(normalize_carousel(self.raw,self.source),[])

    def test_signed_numeric_boundary(self):
        self.raw[0]["headline"]="NASDAQ +0.8%"
        self.assertNotEqual(normalize_carousel(self.raw,self.source),[])
        self.raw[0]["headline"]="NASDAQ 0.8%"
        self.assertEqual(normalize_carousel(self.raw,self.source),[])

    def test_all_layouts(self):
        for count in (4,5,6):
            cards=normalize_carousel(self.raw[:count],self.source)
            for index,card in enumerate(cards,1):
                with self.subTest(count=count,index=index):
                    im=render_carousel_slide(None,card,index,count,"2026.12.29")
                    self.assertEqual(im.size,(1080,1350))
                    self.assertEqual(im.mode,"RGB")

    def test_full_generation_and_no_extra_background_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            g=object.__new__(SNSThumbnailGenerator)
            g.output_dir=tmp
            cards=normalize_carousel(self.raw,self.source)
            bg=Image.new("RGB",(500,500),"#20385A")
            with patch.object(g,"_generate_cf_bg",side_effect=AssertionError("network called")), patch.object(g,"_generate_flux_bg",side_effect=AssertionError("network called")):
                paths=g.generate_carousel(cards,"morning","test",bg)
                fallback_paths=g.generate_carousel(cards,"morning","fallback",None)
            self.assertEqual(len(fallback_paths),6)
            self.assertEqual(len(paths),6)
            for n,p in enumerate(paths,1):
                self.assertTrue(p.endswith(f"_{n:02}.jpg"))
                with Image.open(p) as im: self.assertEqual(im.size,(1080,1350))

    def test_incomplete_render_is_not_published(self):
        with tempfile.TemporaryDirectory() as tmp:
            g=object.__new__(SNSThumbnailGenerator)
            g.output_dir=tmp
            cards=normalize_carousel(self.raw,self.source)
            bg=Image.new("RGB",(500,500),"#20385A")
            def fail_third(image,card,index,total,source_date):
                if index==3: raise ValueError("forced failure")
                return render_carousel_slide(image,card,index,total,source_date)
            with patch("video_generator.thumbnail.render_carousel_slide",side_effect=fail_third):
                self.assertEqual(g.generate_carousel(cards,"morning","test",bg),[])
            self.assertEqual(list(Path(tmp).glob("*.jpg")),[])


class CarouselRecoveryTest(unittest.TestCase):
    SOURCE = ("미국 증시는 연말 차익실현 매물로 약세를 나타냈습니다. "
              "다우지수와 나스닥은 투자자의 위험 회피 흐름을 반영했습니다. "
              "반도체 업종은 개별 기업의 실적 전망에 따라 움직였습니다. "
              "신규 실업수당 발표를 앞두고 시장은 고용 흐름에 주목했습니다. "
              "기업 실적 전망과 통화정책은 향후 시장의 중요한 변수입니다. "
              "연말 거래량 변화에 따라 장중 변동성이 확대될 수 있습니다.")

    def test_missing_invalid_and_ungrounded_payloads_use_source_only(self):
        post = {"title": "연말 미국 증시", "summary": self.SOURCE, "full_text": self.SOURCE,
                "url": "https://seedsup.tistory.com/1", "tags": [], "mode": "evening"}
        invalid = [{"headline": "나스닥 +99%", "body": "근거 없는 수치"} for _ in range(6)]
        for raw in (None, [], [{"headline": "짧은 카드"}], invalid):
            with self.subTest(raw=type(raw).__name__):
                adapter = ContentAdapter("fixture")
                with patch.object(adapter, "_call_gemini", return_value={
                    "instagram_carousel": raw, "instagram_carousel_fallback": [{"headline": "untrusted"}],
                    "instagram_carousel_mode": "untrusted",
                }) as gemini:
                    content = adapter.generate_all(post)
                gemini.assert_called_once()
                self.assertEqual(content["instagram_carousel_mode"], "source")
                self.assertEqual(len(content["instagram_carousel"]), 6)
                self.assertEqual(content["instagram_carousel_fallback"], [])
                for card in content["instagram_carousel"]:
                    self.assertIn(card["body"], self.SOURCE)
                    self.assertTrue(card["source_excerpt"])
                    self.assertEqual(card["metrics"], [])
                    self.assertNotIn("99%", str(card))

    def test_valid_model_carousel_remains_primary_and_backup_is_local(self):
        raw = [{"headline":"오늘의 시장", "body":"연말 시장 흐름"} for _ in range(6)]
        post = {"title":"원고", "summary":self.SOURCE, "full_text":self.SOURCE, "tags":[]}
        adapter = ContentAdapter("fixture")
        with patch.object(adapter, "_call_gemini", return_value={"instagram_carousel": raw}) as gemini:
            content = adapter.generate_all(post)
        gemini.assert_called_once()
        self.assertEqual(content["instagram_carousel_mode"], "ai")
        self.assertEqual(content["instagram_carousel"], normalize_carousel(raw, self.SOURCE))
        self.assertEqual(len(content["instagram_carousel_fallback"]), 6)
        self.assertTrue(all(c["source_excerpt"] for c in content["instagram_carousel_fallback"]))

    def test_length_repair_retains_complete_grounded_sentences(self):
        raw = [{"headline": "정상 제목", "body": "미국 증시는 연말 차익실현 매물로 약세를 나타냈습니다."} for _ in range(4)]
        raw[0]["headline"] = "긴 제목 " * 12
        raw[0]["body"] = self.SOURCE
        cards = prepare_carousel(raw, self.SOURCE)
        self.assertEqual(len(cards), 4)
        self.assertEqual(cards[0]["headline"], "오늘의 시장 브리핑")
        self.assertEqual(cards[0]["body"], self.SOURCE.split(". ")[0] + ".")
        raw[0]["body"] += " 나스닥 +99%."
        self.assertEqual(prepare_carousel(raw, self.SOURCE), [])

    def test_source_fallback_has_no_invented_padding_or_partial_sentence(self):
        self.assertEqual(source_carousel("짧은 원문.", "원문이 부족합니다."), [])
        self.assertEqual(source_carousel(self.SOURCE, self.SOURCE, allow_excerpt=lambda _: False), [])
        cards = source_carousel(self.SOURCE, self.SOURCE + " 여기에서 잘린 미완성 문장")
        self.assertEqual(len({c["body"] for c in cards}), 6)
        self.assertTrue(all(c["body"].endswith(".") for c in cards))
        self.assertTrue(all(not c["compare"] for c in cards))

    def test_source_fallback_renders_in_existing_brand_layout(self):
        cards = source_carousel(self.SOURCE, self.SOURCE)
        for count in (4, 5, 6):
            for i, card in enumerate(cards[:count], 1):
                with self.subTest(count=count, slide=i):
                    im = render_carousel_slide(None, card, i, count)
                    self.assertEqual(im.size, (1080, 1350))

    def test_long_source_sentences_are_kept_whole_and_rendered(self):
        clauses = [
            "미국 증시는 연말 차익실현 매물이 나타난 가운데 투자자들이 기업 실적과 통화정책의 변화에 주목하면서 주요 업종별 흐름을 확인하고 있습니다.",
            "고용 지표 발표를 앞둔 시장에서는 경제 성장세와 소비 흐름을 함께 고려하며 주요 기업의 이익 전망과 변동성 확대 가능성을 살펴보고 있습니다.",
            "반도체 업종은 기술 투자 확대와 공급망 변화가 동시에 진행되는 가운데 개별 기업의 실적과 내년 사업 계획을 중심으로 평가받고 있습니다.",
            "연말 거래량이 줄어드는 시기에는 경제지표의 발표와 기업별 뉴스가 가격에 미치는 영향이 커질 수 있어 시장 참여자들이 이를 주시하고 있습니다.",
        ]
        cards = source_carousel("", " ".join(clauses))
        self.assertEqual([c["body"] for c in cards], clauses)
        for i, card in enumerate(cards, 1):
            self.assertEqual(render_carousel_slide(None, card, i, len(cards)).size, (1080,1350))

    def test_failed_primary_render_uses_source_once_without_extra_api(self):
        raw = [{"headline":"원래 카드", "body":"시장 분석"} for _ in range(4)]
        content = {"instagram_carousel": normalize_carousel(raw, ""), "instagram_carousel_mode": "ai",
                   "instagram_carousel_fallback": source_carousel(self.SOURCE, self.SOURCE)}
        with tempfile.TemporaryDirectory() as tmp:
            g = object.__new__(SNSThumbnailGenerator)
            g.output_dir = tmp
            def fail_ai(bg, card, index, count, source_date):
                if not card.get("source_excerpt") and index == 2:
                    raise ValueError("forced layout failure")
                return render_carousel_slide(bg, card, index, count, source_date)
            with patch("video_generator.thumbnail.render_carousel_slide", side_effect=fail_ai), \
                 patch.object(g, "_generate_cf_bg", side_effect=AssertionError("network called")), \
                 patch.object(g, "_generate_flux_bg", side_effect=AssertionError("network called")):
                paths = g.render_carousel_with_fallback(content, "evening", "test", None)
            self.assertEqual(content["instagram_carousel_mode"], "source_render_fallback")
            self.assertEqual(len(paths), 6)
            self.assertEqual(len(list(Path(tmp).glob("*.jpg"))), 6)

    def test_no_legacy_two_slide_layout_and_no_unvalidated_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            g = object.__new__(SNSThumbnailGenerator)
            g.output_dir = tmp
            with patch.object(g, "_generate_cf_bg", side_effect=AssertionError("network called")):
                self.assertEqual(g.generate_carousel([{}, {}], "morning", "short"), [])
            content = {"instagram_carousel": [], "instagram_carousel_fallback": []}
            self.assertEqual(g.render_carousel_with_fallback(content, "morning", "short", None), [])
            self.assertEqual(content["instagram_carousel_mode"], "unavailable")

if __name__=="__main__": unittest.main()

