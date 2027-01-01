// POST /api/marketing-trigger
// 대시보드의 "마케팅 실행" 버튼이 호출. GitHub repository_dispatch로
// marketing_automation.yml을 원격 트리거합니다.
//
// 필요한 Cloudflare Pages 환경변수 (Settings > Environment variables):
//   GH_DISPATCH_TOKEN : repo 스코프를 가진 GitHub PAT (Secret)
//   GITHUB_OWNER      : 예) FuTrHolder
//   GITHUB_REPO       : 예) blogposting

import { InputError, readJson, inputFailure, validSlot, sameOrigin } from "../../lib/security.js";
import { PublishedFeedError, draftId, findPublishedPost } from "../../lib/match-post.js";

const STAGE_ERRORS = {
  request: "마케팅 실행 요청을 처리하지 못했습니다.",
  draft_db: "대시보드 원고를 데이터베이스에서 조회하지 못했습니다.",
  draft_id: "원고 식별 정보를 확인하지 못했습니다.",
  rss_match: "티스토리 발행 글을 분석하지 못했습니다.",
  lock: "마케팅 실행 상태를 데이터베이스에 기록하지 못했습니다.",
  dispatch: "GitHub Actions 실행 요청을 확인하지 못했습니다. 재실행 전 Actions 기록을 확인하세요.",
  dispatch_failure_record: "GitHub 요청 결과를 저장하지 못했습니다. 실행 여부 확인 전 재실행을 차단합니다. GitHub Actions 기록을 확인하세요.",
};

export async function onRequestPost(context) {
  const { request, env } = context;
  let stage = "request";

  try {
    if (!sameOrigin(request)) return json({ error: "다른 출처의 요청은 허용되지 않습니다." }, 403);
    const body = await readJson(request, 8192);

    const postDate = body.post_date;
    const mode = body.mode;

    if (!validSlot(postDate, mode) || typeof body.draft_id !== "string" || body.draft_id.length > 128 || (body.candidate_key !== undefined && (typeof body.candidate_key !== "string" || body.candidate_key.length > 128))) {
      return json({ error: "post_date, mode는 필수입니다." }, 400);
    }

    // ── 환경변수 확인 ───────────────────────────────────────────────────────
    const token = (env.GH_DISPATCH_TOKEN || "").trim();
    const owner = (env.GITHUB_OWNER || "").trim();
    const repo = (env.GITHUB_REPO || "").trim();

    const missing = [];
    if (!token) missing.push("GH_DISPATCH_TOKEN");
    if (!owner) missing.push("GITHUB_OWNER");
    if (!repo) missing.push("GITHUB_REPO");

    if (missing.length > 0) {
      return json(
        {
          error:
            `Cloudflare Pages 환경변수가 비어있습니다: ${missing.join(", ")}. ` +
            `Settings > Environment variables에서 값을 추가한 뒤, ` +
            `Production 환경에도 설정됐는지 확인하고 재배포(Retry deployment)하세요.`,
        },
        500
      );
    }

    // Reject malformed configured path segments before any outbound request.
    if (!/^[A-Za-z0-9-]{1,39}$/.test(owner) || !/^[A-Za-z0-9_.-]{1,100}$/.test(repo) || repo === "." || repo === "..") {
      return json({ error: "GitHub 저장소 환경변수 형식을 확인하세요.", code: "GITHUB_CONFIG" }, 500);
    }

    const progressId = `${postDate}_${mode}`;

    // GitHub Actions가 첫 번째 progress 신호를 보내기 전에
    // 브라우저가 새로고침되어도 "대기 중"으로 돌아가지 않도록
    // D1에 먼저 step 0 / dispatch_pending 상태를 기록합니다.
    if (!env.DB) {
      return json({ error: "D1 바인딩(DB)이 설정되지 않았습니다." }, 500);
    }

    stage = "draft_db";
    const post = await env.DB.prepare(
      "SELECT id, post_date, mode, title, content FROM posts WHERE id = ?1"
    ).bind(progressId).first();
    if (!post?.title?.trim() || !post.content?.trim()) {
      return json({ error: "선택한 탭에 배포할 원고가 없습니다." }, 404);
    }

    stage = "draft_id";
    if (body.draft_id !== await draftId(post)) {
      return json({ error: "원고가 변경되었습니다. 새로고침 후 다시 확인하세요." }, 409);
    }

    stage = "rss_match";
    const match = await findPublishedPost(post);
    let selected = match.selected;
    if (body.candidate_key) {
      // Re-read the feed and bind the choice to this exact revision of both articles.
      selected = match.candidates?.find(item => item.key === body.candidate_key);
      if (!selected) {
        return json({ error: "후보 글이 바뀌었습니다. 다시 조회해 주세요." }, 409);
      }
    }
    if (!selected) {
      if (!match.candidates.length) {
        return json({ error: "발행 글을 찾지 못했습니다. 티스토리 공개 발행과 RSS 반영 여부를 확인하세요." }, 404);
      }
      return json({ ok: true, selection_required: true, candidates: match.candidates });
    }

    stage = "lock";
    const attempt = "GitHub Actions 실행 요청 중... (" + crypto.randomUUID() + ")";
    // D1 limits LIKE/GLOB patterns to 50 UTF-8 bytes. Compare the exact
    // Korean legacy prefix separately, and use only the 11-byte ASCII pattern.
    const lock = await env.DB.prepare(
      `INSERT INTO marketing_progress
         (id, post_date, mode, step, status, message, updated_at)
       SELECT ?1, ?2, ?3, 0, 'dispatch_pending', ?4, datetime('now')
       FROM posts WHERE id = ?1 AND title = ?5 AND content = ?6
       ON CONFLICT(id) DO UPDATE SET
         step = 0,
         status = 'dispatch_pending',
         message = excluded.message,
         updated_at = datetime('now')
       WHERE marketing_progress.status NOT IN ('dispatch_pending', 'dispatch_unknown', 'dispatch_accepted')
         AND NOT (marketing_progress.status = 'failed'
           AND substr(COALESCE(marketing_progress.message, ''), 1, length('GitHub Actions 실행 요청 실패: HTTP ')) = 'GitHub Actions 실행 요청 실패: HTTP '
           AND substr(COALESCE(marketing_progress.message, ''), length('GitHub Actions 실행 요청 실패: HTTP ') + 1) GLOB '5[0-9][0-9]')
         AND (marketing_progress.status != 'running'
              OR marketing_progress.updated_at < datetime('now', '-50 minutes'))`
    )
      .bind(progressId, postDate, mode, attempt, post.title, post.content)
      .run();
    if (!lock.meta.changes) {
      return json({ error: "이미 실행 중이거나 실행 여부가 불확실하거나 원고가 변경되었습니다. GitHub Actions와 진행 상태를 확인하세요.", code: "DISPATCH_LOCKED" }, 409);
    }

    // ── GitHub Actions 실행 ─────────────────────────────────────────────────
    stage = "dispatch";
    const signal = AbortSignal.timeout(15000);
    let resp;
    let issue;
    try {
      resp = await fetch(
        `https://api.github.com/repos/${owner}/${repo}/dispatches`,
        {
          method: "POST",
          // Inspect the status only; never follow a redirect with the token.
          redirect: "manual",
          signal,
          headers: {
            Authorization: `Bearer ${token}`,
            Accept: "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "blogposting-dashboard",
          },
          body: JSON.stringify({
            event_type: "dashboard-marketing-trigger",
            client_payload: {
              post_date: postDate, mode, post_title: selected.title, post_url: selected.link,
            },
          }),
        }
      );
    } catch {
      issue = signal.aborted
        ? { code: "GITHUB_TIMEOUT", message: "GitHub 연결 시간(15초)을 초과했습니다.", http: 504 }
        : { code: "GITHUB_CONNECTION", message: "Cloudflare에서 GitHub에 연결하지 못했습니다.", http: 502 };
    }
    // No response body or redirect Location is read, logged or returned.
    if (resp?.body) void resp.body.cancel().catch(() => {});
    const accepted = resp?.status === 204;
    if (!issue && !accepted) {
      const status = resp.status;
      const rejected = [400, 401, 403, 404, 422, 429].includes(status);
      const hints = {
        401: "토큰의 만료 또는 취소 여부를 확인하세요.",
        403: "토큰의 저장소 권한 또는 API 제한 여부를 확인하세요.",
        404: "저장소 환경변수 및 토큰의 저장소 접근 권한을 확인하세요.",
        422: "GitHub 요청 형식 또는 API 제한 여부를 확인하세요.",
        429: "GitHub API 요청 제한을 확인하세요.",
      };
      const redirect = status >= 300 && status < 400;
      issue = {
        code: redirect ? "GITHUB_REDIRECT_BLOCKED" : rejected ? "GITHUB_REJECTED" : "GITHUB_HTTP_UNCERTAIN",
        message: `GitHub 실행 요청 응답: HTTP ${status}.` +
          (redirect ? " 주소 이동은 보안 정책으로 차단했습니다." : hints[status] ? " " + hints[status] : ""),
        upstream: status, http: status === 504 ? 504 : 502, rejected,
      };
    }
    const uncertain = !accepted && !issue.rejected;
    const status = accepted ? "dispatch_accepted" : uncertain ? "dispatch_unknown" : "failed";
    const message = accepted ? "GitHub 요청 접수(204). 실행 시작 신호를 기다립니다."
      : issue.message + (uncertain ? " 실행 여부가 불확실하여 재실행을 차단합니다. GitHub Actions 기록을 확인하세요." : "");
    // Compare-and-set: a callback can arrive before the HTTP response. Never
    // overwrite its newer progress or a different attempt.
    stage = "dispatch_failure_record";
    await env.DB.prepare(
      `UPDATE marketing_progress
       SET status = ?1, message = ?2, updated_at = datetime('now')
       WHERE id = ?3 AND status = 'dispatch_pending' AND message = ?4`
    ).bind(status, message, progressId, attempt).run();

    if (!accepted) {
      console.warn("[marketing-trigger]", issue.code, issue.upstream ?? "NO_HTTP_RESPONSE");
      return json({ error: message, code: issue.code, status: issue.upstream, uncertain }, issue.http);
    }

    return json({ ok: true, post_date: postDate, mode, id: progressId, title: selected.title });
  } catch (err) {
    if (err instanceof PublishedFeedError) {
      console.warn("[marketing-trigger]", err.code);
      return json({ error: err.message, code: err.code }, err.status);
    }
    if (err instanceof InputError) return inputFailure(err, json);
    // Never log or echo raw exception text, request bodies, or credentials.
    console.warn("[marketing-trigger]", "STAGE_" + stage.toUpperCase());
    return json({ error: STAGE_ERRORS[stage], code: "STAGE_" + stage.toUpperCase(), uncertain: stage === "dispatch" || stage === "dispatch_failure_record" || stage === "lock" }, 500);
  }
}

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
    },
  });
}
