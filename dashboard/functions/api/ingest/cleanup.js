import { readJson, inputFailure } from "../../../lib/security.js";
// POST /api/ingest/cleanup
// GitHub Actions(cleanup_assets.yml)가 매일 호출하는 D1 데이터 정리 엔드포인트.
// post_date가 보관 기간(기본 7일)보다 오래된 posts / marketing_results 행을 삭제해,
// 대시보드 상단 탭이 무한정 쌓이는 것을 방지합니다.
// GitHub Release 자산 정리(cleanup_release_assets.py)와 같은 주기로 함께 실행됩니다.
// /api/ingest/* 경로라 X-Ingest-Secret 헤더로 검증하고, Basic Auth는 우회합니다.

export async function onRequestPost(context) {
  const { request, env } = context;

  const secret = request.headers.get("X-Ingest-Secret") || "";
  if (!env.INGEST_SECRET || secret !== env.INGEST_SECRET) {
    return json({ error: "인증 실패" }, 401);
  }

  try {
    const body = await readJson(request, 8192);
    const retentionDays = body.retention_days === undefined ? 7 : Number(body.retention_days);
    if (!Number.isInteger(retentionDays) || retentionDays < 1 || retentionDays > 3650) return json({ error: "보관 기간은 1~3650일의 정수여야 합니다." }, 400);

    const cutoff = new Date();
    cutoff.setUTCDate(cutoff.getUTCDate() - retentionDays);
    const cutoffStr = cutoff.toISOString().slice(0, 10); // "YYYY-MM-DD"

    const postsResult = await env.DB.prepare(
      `DELETE FROM posts WHERE post_date < ?1`
    )
      .bind(cutoffStr)
      .run();

    const marketingResult = await env.DB.prepare(
      `DELETE FROM marketing_results WHERE post_date < ?1`
    )
      .bind(cutoffStr)
      .run();

    // 블로그 원고 진행 상태도 같은 보관 기간으로 정리 (테이블이 없어도 무시)
    let blogProgressDeleted = null;
    try {
      const bp = await env.DB.prepare(
        `DELETE FROM blog_progress WHERE post_date < ?1`
      )
        .bind(cutoffStr)
        .run();
      blogProgressDeleted = bp.meta?.changes ?? null;
    } catch (e) {
      console.warn("blog_progress 정리 건너뜀:", String(e));
    }

    return json({
      ok: true,
      deleted_blog_progress: blogProgressDeleted,
      cutoff: cutoffStr,
      retention_days: retentionDays,
      deleted_posts: postsResult.meta?.changes ?? null,
      deleted_marketing_results: marketingResult.meta?.changes ?? null,
    });
  } catch (err) {
    return inputFailure(err, json);
  }
}

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}
