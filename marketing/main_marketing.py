"""
마케팅 자동화 메인 스크립트 v8
변경사항 v8:
  - 카카오스토리채널: 공식 발행 API가 없어 자동 발행 대상에서는 제외되지만,
    kakao_post 캡션 + 블로그 URL을 대시보드(D1)에 status="skip"으로 저장해
    대시보드 상단 전용 박스에서 수동 복사할 수 있게 함
  - blog_url을 posts 테이블에도 반영 (main.py는 실제 발행 URL을 모르므로,
    이 파이프라인이 tistory_crawler로 확인한 실제 URL을 채워 넣음)

v7 유지:
  - 틱톡 전용 영상(1분+)을 대시보드(Cloudflare D1)에 업로드
      · dashboard_client.upload_media_get_public_url()로 GitHub Release에 업로드
      · dashboard_client.push_marketing_result()로 대시보드에 tiktok 결과 저장
      · 대시보드에서 영상 재생 및 다운로드 가능
  - YouTube/Facebook/Instagram/Threads 자동 발행

실행 흐름:
  1. 티스토리 RSS에서 선택한 글 확인
  2. Gist에서 처리 완료 내역 로드 → 중복 방지
  3. 이미 처리된 글이면 즉시 종료
  4. Gemini로 플랫폼별 콘텐츠 생성
  5a. 쇼츠/릴스용 영상 제작 (58초 이하, 속도 자동 조정)
  5b. 틱톡용 영상 제작 (1분+, 이탈률 개선판)
  6. SNS 썸네일 제작
  7. 발행용 공개 URL 확보 (GitHub Release 업로드)
  8. 기존 플랫폼 자동 발행 (YouTube/Facebook/Instagram/Threads)
  9. 틱톡 영상 → 대시보드 전용 업로드 (GitHub Release → D1)
  10. 카카오스토리채널 캡션 → 대시보드 전용 저장 (수동 게시용)
  11. 처리 완료 내역을 Gist에 저장
"""

import os
import re
import sys
import logging
from datetime import date, datetime, timezone, timedelta

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from tistory_crawler.crawler import TistoryCrawler
from content_adapter.adapter import ContentAdapter
from video_generator.generator import VideoGenerator
from video_generator.thumbnail import SNSThumbnailGenerator
from platform_publishers.publishers import PublisherDispatcher
from state_manager import GistStateManager
import dashboard_client

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))

# 플랫폼별 캡션 키 매핑 (대시보드 업로드용)
_PLATFORM_TEXT_KEY = {
    "youtube":          "blog_title",
    "facebook":         "facebook_post",
    "facebook_reels":   "facebook_post",
    "instagram":        "instagram_post",
    "instagram_reels":  "instagram_post",
    "threads":          "threads_post",
    "threads_reels":    "threads_post",
    "tiktok":           "tiktok_post",   # tiktok_post 없으면 x_post로 fallback
}
_PLATFORM_THUMB_KEY = {
    "youtube":          "facebook",
    "facebook":         "facebook",
    "facebook_reels":   "facebook",
    "instagram":        "instagram",
    "instagram_reels":  "instagram",
    "threads":          "threads",
    "threads_reels":    "threads",
    "tiktok":           "facebook",  # 틱톡은 썸네일 대신 tiktok_video가 메인
}
# 대시보드에 영상을 보여줘야 하는 플랫폼
_VIDEO_RESULT_PLATFORMS = {"youtube", "facebook_reels", "instagram_reels", "threads_reels", "tiktok"}

def _use_short_url_in_captions(content: dict, long_url: str, short_url: str) -> None:
    """
    Gemini가 캡션에 원본 장문 URL을 그대로 썼거나 "[블로그 URL]" 플레이스홀더를
    남겨둔 경우 모두 짧은 URL로 통일합니다. content["blog_url"] 자체(대시보드
    표시/기록용 원본)는 건드리지 않습니다 — 실제 발행 캡션 텍스트만 대상.
    """
    if not short_url or short_url == long_url:
        return

    def _replace(text: str) -> str:
        if long_url:
            text = text.replace(long_url, short_url)
        return text.replace("[블로그 URL]", short_url).replace("[Blog URL]", short_url)

    for key in ("facebook_post", "instagram_post", "threads_post",
                "x_post", "kakao_post", "tiktok_post"):
        text = content.get(key)
        if not text:
            continue
        content[key] = _replace(text)

    # threads_thread는 문자열이 아니라 배열이라 위 루프와 별도로 처리합니다.
    thread_items = content.get("threads_thread")
    if isinstance(thread_items, list) and thread_items:
        content["threads_thread"] = [
            _replace(str(t)) if str(t) else t for t in thread_items
        ]

# ── 키워드 추출 헬퍼 ───────────────────────────────────────────────────────

def _extract_bg_keywords(post: dict, content: dict) -> list[str]:
    thumb_prompt = content.get("thumbnail_prompt", "")
    if thumb_prompt:
        words         = re.findall(r"[a-zA-Z]+", thumb_prompt)
        english_words = [w for w in words if len(w) > 3][:5]
        if english_words:
            return english_words

    tags  = post.get("tags", [])
    title = post.get("title", "")
    text  = " ".join(tags) + " " + title

    keyword_map = {
        "나스닥": "nasdaq stock market",
        "S&P":   "S&P 500 trading",
        "반도체": "semiconductor technology",
        "빅테크": "big tech silicon valley",
        "연준":   "federal reserve wall street",
        "금리":   "interest rate finance",
        "AI":    "artificial intelligence technology",
        "엔비디아": "nvidia gpu technology",
        "애플":   "apple technology",
        "테슬라":  "tesla electric vehicle",
        "주식":   "stock market trading floor",
        "마감":   "wall street closing bell",
        "유가":   "oil energy market",
    }
    for ko, en in keyword_map.items():
        if ko in text:
            return en.split()

    mode = post.get("mode", "morning")
    return (["stock market", "nasdaq", "wall street"]
            if mode == "morning"
            else ["city night", "finance", "market"])


def _push_results_to_dashboard(
    post_date: str,
    mode: str,
    content: dict,
    media_paths: dict,
    results: dict,
):
    """채널별 발행 결과를 Cloudflare 대시보드에 업로드합니다. 실패해도 무시하고 진행."""
    for platform, result in results.items():
        text_key  = _PLATFORM_TEXT_KEY.get(platform)
        thumb_key = _PLATFORM_THUMB_KEY.get(platform)

        # 캡션 텍스트
        content_text = ""
        if text_key:
            content_text = content.get(text_key, "")
            # tiktok_post 없으면 x_post → instagram_post 순으로 fallback
            if platform == "tiktok" and not content_text:
                content_text = content.get("x_post", "") or content.get("instagram_post", "")[:280]

        # threads는 답글 체인(threads_thread)이 있으면 대시보드에도 전체
        # 체인을 순서대로 보여줍니다 (실제 발행 여부와 무관하게 "무엇을
        # 보내려 했는지" 확인용 — 부분 실패 시 진단에도 도움).
        if platform == "threads":
            thread_items = content.get("threads_thread")
            if isinstance(thread_items, list) and len(thread_items) >= 2:
                content_text = "\n\n─────\n\n".join(str(t) for t in thread_items)

        # 썸네일 경로: 실제 캐러셀 게시 성공 시에만 첫 장을 대표 이미지로 사용.
        # 실제로 Meta에 전달했던 공개 URL을 다시 쓰고, 필요 시 동일 첫 장을 재업로드합니다.
        thumbnail_path = media_paths.get(thumb_key) if thumb_key else None
        thumbnail_public_url = ""
        if (platform == "instagram" and result.get("status") == "ok"
                and result.get("media_type") == "carousel"):
            carousel_paths = media_paths.get("instagram_carousel")
            carousel_urls = content.get("instagram_carousel_urls")
            thumbnail_path = (carousel_paths[0] if isinstance(carousel_paths, list)
                              and carousel_paths and isinstance(carousel_paths[0], str) else None)
            if (isinstance(carousel_urls, list) and len(carousel_urls) >= 2
                    and isinstance(carousel_urls[0], str)):
                thumbnail_public_url = carousel_urls[0]

        # 영상 경로 (플랫폼에 따라 쇼츠 vs 틱톡 구분)
        video_path = None
        if platform in _VIDEO_RESULT_PLATFORMS:
            if platform == "tiktok":
                video_path = media_paths.get("tiktok_video")
            else:
                video_path = media_paths.get("video")

        dashboard_client.push_marketing_result(
            post_date=post_date,
            mode=mode,
            platform=platform,
            status=result.get("status", ""),
            message=result.get("message", ""),
            url=result.get("url", ""),
            content_text=content_text,
            thumbnail_path=thumbnail_path,
            thumbnail_public_url=thumbnail_public_url,
            video_path=video_path,
            blog_url=content.get("blog_url", ""),
        )

    # ── 카카오스토리채널: 자동 발행 대상이 아니므로 results에는 없지만,
    # 대시보드 상단 전용 박스에 본문+블로그링크를 수동 복사용으로 표시하기
    # 위해 kakao_post 캡션만 별도로 대시보드에 저장합니다. status는 항상
    # "skip"으로 기록해(발행을 시도한 적이 없으므로 ok/error가 아님) 마케팅
    # 카드 그리드에는 노출되지 않고(app.js가 platform === "kakao"는
    # 필터링), 상단 카카오 박스가 이 content_text를 읽어와 표시합니다.
    kakao_text = content.get("kakao_post", "")
    if kakao_text:
        blog_url = content.get("blog_url", "")
        if blog_url:
            kakao_text = kakao_text.replace("[블로그 URL]", blog_url)
            kakao_text = kakao_text.replace("[Blog URL]", blog_url)
        dashboard_client.push_marketing_result(
            post_date=post_date,
            mode=mode,
            platform="kakao",
            status="skip",
            message="수동 게시 대기 (카카오스토리채널 공식 API 미지원)",
            url="",
            content_text=kakao_text,
            thumbnail_path=media_paths.get("facebook"),
            video_path=None,
            blog_url=content.get("blog_url", ""),
        )


# ── 메인 ──────────────────────────────────────────────────────────────────

def main():
    force     = os.environ.get("FORCE_CRAWL", "false").lower() == "true"
    now_kst = datetime.now(KST)
    timestamp = now_kst.strftime("%Y%m%d_%H%M")

    post_date_str = os.environ.get("MARKETING_POST_DATE", "").strip()
    mode = os.environ.get("MARKETING_MODE", "").strip()
    title = os.environ.get("MARKETING_POST_TITLE", "").strip()
    target_url = os.environ.get("MARKETING_POST_URL", "").strip()

    try:
        valid_date = date.fromisoformat(post_date_str).isoformat() == post_date_str
    except ValueError:
        valid_date = False
    if not valid_date or mode not in {"morning", "evening"}:
        sys.exit("마케팅 대상 원고의 날짜와 모드를 확인하세요.")

    def report_status(status: str, message: str, step: int = 0) -> bool:
        return dashboard_client.push_marketing_progress(
            post_date=post_date_str, mode=mode, step=step,
            status=status, message=message,
        )

    if not (title or target_url):
        message = "마케팅 대상 원고의 제목 또는 티스토리 URL이 필요합니다."
        report_status("failed", message)
        sys.exit(message)

    report_status("running", "선택한 티스토리 글 확인 중...")
    post = TistoryCrawler().get_selected_post(post_date_str, title, target_url)
    if not post:
        message = "티스토리 RSS에서 선택한 글을 하나로 확인할 수 없습니다."
        report_status("failed", message)
        sys.exit(message)
    post["mode"] = mode

    state = GistStateManager()
    state.load()
    state.add_log("RUN_START", f"마케팅 자동화 시작 (force={force})")

    post_id      = post.get("post_id", "")
    post_title   = post.get("title", "")
    post_url     = post.get("url", "")
    blog_content = post.get("full_text", "") or post.get("summary", "")

    logger.info(f"  → 최신 글: {post_title}")
    logger.info(f"  → post_id: {post_id}")
    logger.info(f"  → URL: {post_url}")
    logger.info(f"  → 본문 길이: {len(blog_content)}자")

    # ── Gist 중복 체크 ────────────────────────────────────────────────────
    already_processed = state.is_already_processed(post_id)
    if not force and already_processed:
        msg = f"이미 처리된 포스트. 종료. (post_id: {post_id})"
        logger.info(f"⏭️  {msg}")
        state.add_log("SKIP_DUPLICATE", msg, post_id=post_id, post_title=post_title)
        state.save()
        if not report_status("skipped", "건너뜀: 이미 배포 처리된 글입니다.", step=1):
            sys.exit("중복 실행을 건너뛰었으나 대시보드 상태 저장에 실패했습니다.")
        return

    if force and already_processed:
        logger.warning(f"⚠️  force=true 이므로 재실행: {post_title}")
        state.add_log("FORCE_RERUN", f"force=true로 재실행: {post_title}",
                      post_id=post_id, post_title=post_title, level="WARNING")

    state.add_log("PROCESS_START", f"포스트 처리 시작: {post_title}",
                  post_id=post_id, post_title=post_title)
    logger.info(f"  → 모드: {post['mode']} | 새 글 처리 시작")

    dashboard_client.push_marketing_progress(
        post_date=post_date_str,
        mode=post["mode"],
        step=1,
        status="running",
        message="티스토리 포스트 확인 완료",
    )

    # ── 2. 멀티플랫폼 콘텐츠 생성 ────────────────────────────────────────
    logger.info("[2/7] Gemini 콘텐츠 어댑터 실행 중...")
    try:
        adapter = ContentAdapter(api_key=os.environ["GEMINI_API_KEY"])
        content = adapter.generate_all(post)
        content["blog_thumbnail_url"] = post.get("thumbnail_url", "")

        # 캡션용 단축 URL 확보 (dashboard/D1의 blog_url 원본 필드는 그대로 유지)
        short_url = dashboard_client.shorten_url(post_url)
        content["short_blog_url"] = short_url
        _use_short_url_in_captions(content, post_url, short_url)

        logger.info("  → 플랫폼별 텍스트 생성 완료")
        state.add_log("CONTENT_GENERATED", "Gemini 콘텐츠 생성 완료", post_id=post_id)

        dashboard_client.push_marketing_progress(
            post_date=post_date_str,
            mode=post["mode"],
            step=2,
            status="running",
            message="플랫폼별 콘텐츠 생성 완료",
        )

    except Exception as e:
        msg = f"Gemini 콘텐츠 생성 실패: {e}"
        logger.error(f"  → {msg}")
        state.add_log("CONTENT_FAILED", msg, post_id=post_id,
                      post_title=post_title, level="ERROR")
        state.save()

        dashboard_client.push_marketing_progress(
            post_date=post_date_str,
            mode=post["mode"],
            step=1,
            status="failed",
            message=f"콘텐츠 생성 실패: {e}",
        )

        sys.exit(1)

    bg_keywords = _extract_bg_keywords(post, content)
    logger.info(f"  → 배경 이미지 키워드: {bg_keywords}")

    # ── 3. 영상 생성 ─────────────────────────────────────────────────────
    video_gen = VideoGenerator(output_dir="videos")

    # 3a. 쇼츠/릴스용 영상 (58초 이하, 속도 자동 조정)
    logger.info("[3a/7] 쇼츠/릴스용 영상 생성 중... (58초 이하)")
    video_path = None
    try:
        shorts_filename = f"shorts_{post['mode']}_{timestamp}.mp4"
        video_path      = video_gen.generate_with_text_only_fallback(
            script=content.get("youtube_script", []),
            mode=post["mode"],
            filename=shorts_filename,
            thumbnail_url=post.get("thumbnail_url", ""),
            blog_url=post.get("url", ""),
            bg_keywords=bg_keywords,
            blog_content=blog_content,
            blog_title=post_title,
        )
        logger.info(f"  → 쇼츠 영상 저장: {video_path}")
        state.add_log("SHORTS_VIDEO_GENERATED", f"쇼츠 생성: {video_path}", post_id=post_id)
    except Exception as e:
        logger.warning(f"  → 쇼츠 영상 생성 실패 (계속): {e}")
        state.add_log("SHORTS_VIDEO_FAILED", str(e), post_id=post_id, level="WARNING")

    # 3b. 틱톡용 영상 (1분+, 이탈률 개선판: 짧은 세그먼트 + 여성 목소리 + 해시태그)
    logger.info("[3b/7] 틱톡용 영상 생성 중... (1분+, 이탈률 개선 버전)")
    tiktok_video_path = None
    try:
        tiktok_filename   = f"tiktok_{post['mode']}_{timestamp}.mp4"
        tiktok_video_path = video_gen.generate_tiktok_with_fallback(
            script=content.get("tiktok_script", content.get("youtube_script", [])),
            mode=post["mode"],
            filename=tiktok_filename,
            thumbnail_url=post.get("thumbnail_url", ""),
            blog_url=post.get("url", ""),
            # bg_keywords를 쇼츠와 공유하지 않고 비워서, generate_tiktok() 내부의
            # PEXELS_KEYWORDS_TIKTOK(더 역동적인 톤)이 적용되도록 함 — 채널별
            # 배경 차별화(쇼츠는 차분한 정보 전달 톤, 틱톡은 화제성 있는 톤)
            bg_keywords=None,
            blog_content=blog_content,
            blog_title=post_title,
        )
        logger.info(f"  → 틱톡 영상 저장: {tiktok_video_path}")
        state.add_log("TIKTOK_VIDEO_GENERATED", f"틱톡 생성: {tiktok_video_path}",
                      post_id=post_id)

        # 영상 생성 과정에서 함께 만들어진 해시태그를 캡션에 자동 반영
        # (검색 유입 개선 — content_adapter가 만든 tiktok_post/x_post 캡션
        #  끝에 아직 해시태그가 없으면 추가)
        generated_tags = getattr(video_gen, "last_tiktok_hashtags", [])
        if generated_tags:
            tag_line = " ".join(f"#{t}" for t in generated_tags)
            for key in ("tiktok_post", "x_post"):
                existing = content.get(key, "")
                if existing and "#" not in existing:
                    content[key] = f"{existing}\n\n{tag_line}"
            content["tiktok_hashtags"] = generated_tags
            logger.info(f"  → 틱톡 해시태그 반영: {generated_tags}")
    except Exception as e:
        logger.warning(f"  → 틱톡 영상 생성 실패 (계속): {e}")
        state.add_log("TIKTOK_VIDEO_FAILED", str(e), post_id=post_id, level="WARNING")


    dashboard_client.push_marketing_progress(
        post_date=post_date_str,
        mode=post["mode"],
        step=3,
        status="running",
        message="영상 생성 완료",
    )

    # ── 4. SNS 썸네일 생성 ───────────────────────────────────────────────
    logger.info("[4/7] SNS 썸네일 생성 중...")
    thumb_paths = {}
    try:
        thumb_gen = SNSThumbnailGenerator(
            hf_token=os.environ.get("HF_API_TOKEN", ""),
            output_dir="images",
        )
        thumb_paths = thumb_gen.generate_all(
            title=post["title"],
            mode=post["mode"],
            thumbnail_url=post.get("thumbnail_url", ""),
            blog_url="seedsup.tistory.com",
            timestamp=timestamp,
            content=content,
            image_prompt=content.get("thumbnail_prompt", ""),
        )
        logger.info(f"  → 썸네일 {len(thumb_paths)}개 생성 완료")
        state.add_log("THUMBNAILS_GENERATED", f"썸네일 {len(thumb_paths)}개", post_id=post_id)
    except Exception as e:
        logger.warning(f"  → 썸네일 생성 실패: {e}")
        state.add_log("THUMBNAILS_FAILED", str(e), post_id=post_id, level="WARNING")


    dashboard_client.push_marketing_progress(
        post_date=post_date_str,
        mode=post["mode"],
        step=4,
        status="running",
        message="SNS 썸네일 생성 완료",
    )

    media_paths = {**thumb_paths}
    if video_path:
        media_paths["video"]        = video_path
    if tiktok_video_path:
        media_paths["tiktok_video"] = tiktok_video_path

    # ── 5. 발행용 공개 URL 확보 (GitHub Release 업로드) ──────────────────
    # Threads/Instagram Reels/Facebook Reels가 사용할 공개 URL
    logger.info("[5/7] 발행용 공개 URL 확보 중 (GitHub Release 업로드)...")
    # Never trust a model-generated/stale carousel URL list.
    content.pop("instagram_carousel_urls", None)
    try:
        if thumb_paths.get("threads"):
            url = dashboard_client.upload_media_get_public_url(
                thumb_paths["threads"],
                f"sns_threads_{post['mode']}_{timestamp}.jpg"
            )
            if url:
                content["threads_thumbnail_url"] = url

        if thumb_paths.get("instagram"):
            url = dashboard_client.upload_media_get_public_url(
                thumb_paths["instagram"],
                f"sns_instagram_{post['mode']}_{timestamp}.jpg"
            )
            if url:
                content["instagram_thumbnail_url"] = url

        if video_path:
            url = dashboard_client.upload_media_get_public_url(
                video_path,
                f"reels_{post['mode']}_{timestamp}.mp4"
            )
            if url:
                content["video_public_url"] = url

        # v7: 인스타그램 캐러셀 슬라이드 이미지들도 공개 URL 확보 (Instagram
        # Graph API는 로컬 파일을 받지 않고 공개 URL만 받으므로, 릴스/썸네일과
        # 번호가 표시된 캐러셀은 모든 슬라이드 URL이 확보된 경우에만 발행합니다.
        # 일부 누락 시 InstagramPublisher의 기존 단일 이미지 폴백을 사용합니다.
        carousel_local_paths = media_paths.get("instagram_carousel") or []
        if carousel_local_paths:
            carousel_urls = []
            for idx, p in enumerate(carousel_local_paths, start=1):
                url = dashboard_client.upload_media_get_public_url(
                    p, f"carousel_instagram_{post['mode']}_{timestamp}_{idx:02d}.jpg"
                )
                if url:
                    carousel_urls.append(url)
            if len(carousel_urls) == len(carousel_local_paths) and len(carousel_urls) >= 2:
                content["instagram_carousel_urls"] = carousel_urls
                logger.info(f"  → 인스타그램 캐러셀 공개 URL {len(carousel_urls)}장 확보")
            else:
                content.pop("instagram_carousel_urls", None)
                content["instagram_carousel_mode"] = "upload_incomplete"
                logger.warning(
                    f"  → 인스타그램 캐러셀 URL {len(carousel_urls)}장만 확보돼 "
                    "단일 이미지 방식으로 폴백됩니다"
                )

        acquired = [k for k in (
            "threads_thumbnail_url", "instagram_thumbnail_url", "video_public_url",
            "instagram_carousel_urls",
        ) if content.get(k)]
        logger.info(f"  → 확보된 공개 URL: {acquired or '없음'}")
        state.add_log("PUBLIC_URLS_READY", f"공개 URL: {acquired or '없음'}", post_id=post_id)

        dashboard_client.push_marketing_progress(
            post_date=post_date_str,
            mode=post["mode"],
            step=5,
            status="running",
            message="발행용 공개 URL 확보 완료",
        )

    except Exception as e:
        if media_paths.get("instagram_carousel") and not content.get("instagram_carousel_urls"):
            content["instagram_carousel_mode"] = "upload_incomplete"
        logger.warning(f"  → 공개 URL 확보 중 예외 (계속): {e}")
        state.add_log("PUBLIC_URLS_FAILED", str(e), post_id=post_id, level="WARNING")

    # ── 6. 기존 플랫폼 발행 (YouTube/Facebook/Instagram/Threads/Kakao) ───
    logger.info(
        "[6/7] 플랫폼 발행 중 "
        "(YouTube/Facebook/Instagram/Threads/Kakao)..."
    )

    dispatcher = PublisherDispatcher()

    try:
        results = dispatcher.publish_all(
            content=content,
            media_paths=media_paths,
        )

    except Exception as e:
        logger.exception(
            "  → 플랫폼 발행 전체 단계에서 예외 발생"
        )

        dashboard_client.push_marketing_progress(
            post_date=post_date_str,
            mode=post["mode"],
            step=5,
            status="failed",
            message=f"플랫폼 발행 단계 실패: {e}",
        )

        state.add_log(
            "PUBLISH_FAILED",
            f"플랫폼 발행 단계 실패: {e}",
            post_id=post_id,
            post_title=post_title,
            level="ERROR",
        )

        state.save()

        sys.exit(1)

    # ── 틱톡 영상 대시보드 업로드 (발행 결과로 기록) ──────────────────────
    # TikTok은 공식 API 미지원으로 직접 발행 불가.
    # 대신 틱톡 영상을 GitHub Release에 올리고 대시보드 D1에 기록해두면
    # 대시보드에서 영상 재생 및 다운로드 버튼으로 수동 업로드 가능.
    if tiktok_video_path:
        logger.info("  → 틱톡 영상 GitHub Release 업로드 중...")
        try:
            tiktok_public_url = dashboard_client.upload_media_get_public_url(
                tiktok_video_path,
                f"tiktok_{post['mode']}_{timestamp}.mp4"
            )
            if tiktok_public_url:
                results["tiktok"] = {
                    "status":  "ok",
                    "url":     tiktok_public_url,
                    "message": f"대시보드 업로드 완료 (수동 TikTok 업로드 필요) → {tiktok_public_url[:60]}...",
                }
                logger.info(f"  → 틱톡 영상 업로드 완료: {tiktok_public_url[:60]}...")
            else:
                results["tiktok"] = {
                    "status":  "error",
                    "url":     "",
                    "message": "GitHub Release 업로드 실패 (DASHBOARD_API_URL 또는 GH_RELEASE_TOKEN 확인)",
                }
                logger.warning("  → 틱톡 영상 업로드 실패")
        except Exception as e:
            results["tiktok"] = {"status": "error", "url": "", "message": str(e)}
            logger.warning(f"  → 틱톡 영상 업로드 예외: {e}")
    else:
        results["tiktok"] = {
            "status":  "skip",
            "url":     "",
            "message": "틱톡 영상 생성 실패 또는 미생성",
        }


    dashboard_client.push_marketing_progress(
        post_date=post_date_str,
        mode=post["mode"],
        step=6,
        status="running",
        message="플랫폼 발행 처리 완료",
    )

    # ── 결과 요약 ─────────────────────────────────────────────────────────
    logger.info("\n" + "=" * 60)
    logger.info("발행 결과 요약")
    logger.info("=" * 60)
    ok_count    = sum(1 for r in results.values() if r["status"] == "ok")
    skip_count  = sum(1 for r in results.values() if r["status"] == "skip")
    error_count = sum(1 for r in results.values() if r["status"] == "error")

    for platform, result in results.items():
        icon = {"ok": "✅", "skip": "⏭️", "error": "❌"}.get(result["status"], "?")
        msg  = result.get("message", "")
        url  = result.get("url", "")
        logger.info(f"  {icon} {platform.upper()}: {msg} {url}")

    logger.info(f"\n성공: {ok_count} | 건너뜀: {skip_count} | 실패: {error_count}")

    # ── 처리 완료 기록 ────────────────────────────────────────────────────
    state.mark_as_processed(post_id, post_title, post_url, results)
    state.add_log(
        "PROCESS_DONE",
        f"처리 완료 (성공: {ok_count}, 건너뜀: {skip_count}, 실패: {error_count})",
        post_id=post_id, post_title=post_title,
    )
    state.save()

    # ── 7. Cloudflare 대시보드에 채널별 결과 업로드 ───────────────────────
    logger.info("[7/7] Cloudflare 대시보드 업로드 중...")
    try:
        _push_results_to_dashboard(
            post_date=post_date_str,
            mode=post["mode"],
            content=content,
            media_paths=media_paths,
            results=results,
        )
        logger.info("  → 대시보드 업로드 완료 (DASHBOARD_API_URL 미설정 시 건너뜀)")

        dashboard_client.push_marketing_progress(
            post_date=post_date_str,
            mode=post["mode"],
            step=7,
            status="completed",
            message="마케팅 워크플로우 완료",
        )

    except Exception as e:
        logger.warning(f"  → 대시보드 업로드 예외 (무시하고 종료): {e}")

        dashboard_client.push_marketing_progress(
            post_date=post_date_str,
            mode=post["mode"],
            step=6,
            status="failed",
            message=f"대시보드 결과 업로드 실패: {e}",
        )

    logger.info("=" * 60)
    logger.info("마케팅 자동화 완료")
    logger.info("=" * 60)

    if error_count > 0 and ok_count == 0 and skip_count == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()


