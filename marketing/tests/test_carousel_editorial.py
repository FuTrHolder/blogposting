"""Offline tests. Run: cd marketing && python -m unittest discover -s tests -p 'test_carousel_editorial.py'."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from video_generator.carousel_editorial import normalize_carousel, render_carousel_slide
from video_generator.thumbnail import SNSThumbnailGenerator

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

if __name__=="__main__": unittest.main()
