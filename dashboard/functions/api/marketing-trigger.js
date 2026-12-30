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
  dispatch_failure_record: "GitHub 요청 실패 상태를 저장하지 못했습니다. 재실행 전 Actions 기록을 확인하세요.",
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
    const rawToken = env.GH_DISPATCH_TOKEN || "";
    const owner = env.GITHUB_OWNER || "";
    const repo = env.GITHUB_REPO || "";

    const missing = [];
    if (!rawToken) missing.push("GH_DISPATCH_TOKEN");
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

    // 앞뒤 공백/줄바꿈 제거
    const token = rawToken.trim();
    const hadWhitespace = token !== rawToken;

    const progressId = `${postDate}_${mode}`;

    // GitHub Actions가 첫 번째 progress 신호를 보내기 전에
    // 브라우저가 새로고침되어도 "대기 중"으로 돌아가지 않도록
    // D1에 먼저 step 0 / running 상태를 기록합니다.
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
    const lock = await env.DB.prepare(
      `INSERT INTO marketing_progress
         (id, post_date, mode, step, status, message, updated_at)
       SELECT ?1, ?2, ?3, 0, 'running', ?4, datetime('now')
       FROM posts WHERE id = ?1 AND title = ?5 AND content = ?6
       ON CONFLICT(id) DO UPDATE SET
         step = 0,
         status = 'running',
         message = excluded.message,
         updated_at = datetime('now')
       WHERE marketing_progress.status != 'running'
          OR marketing_progress.updated_at < datetime('now', '-35 minutes')`
    )
      .bind(progressId, postDate, mode, "GitHub Actions 실행 요청 중...", post.title, post.content)
      .run();
    if (!lock.meta.changes) {
      return json({ error: "이미 실행 중이거나 원고가 변경되었습니다. 새로고침해 주세요." }, 409);
    }

    // ── GitHub Actions 실행 ─────────────────────────────────────────────────
    stage = "dispatch";
    const resp = await fetch(
      `https://api.github.com/repos/${owner}/${repo}/dispatches`,
      {
        method: "POST",
        redirect: "error",
        signal: AbortSignal.timeout(15000),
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
    ).catch(() => new Response("GitHub 연결 실패", { status: 502 }));

    // ── GitHub dispatch 실패 ────────────────────────────────────────────────
    if (!resp.ok) {
      const errText = `GitHub Actions 실행 요청 실패: HTTP ${resp.status}`;

      let hint = "";

      if (resp.status === 401) {
        // 보안: 토큰 값(일부 포함)은 절대 응답에 노출하지 않습니다.
        hint =
          (hadWhitespace
            ? " → 토큰 앞뒤 공백/줄바꿈은 자동 제거했으나 여전히 실패했습니다. "
            : " → ") +
          `https://github.com/settings/tokens 에서 이 토큰이 아직 유효한지(만료/취소 여부) 확인하세요. ` +
          `저장소(${owner}/${repo})가 조직 소유라면 해당 토큰의 SSO 인증(Authorize) 상태도 확인하세요.`;
      } else if (resp.status === 404) {
        hint =
          ` → GITHUB_OWNER(${owner})/GITHUB_REPO(${repo}) 값이 정확한지, ` +
          `토큰이 이 저장소에 대한 repo 스코프 권한을 가졌는지 확인하세요.`;
      }

      // D1에도 실패 상태 기록 (진행률이 running에 영구히 멈추는 것을 방지)
      stage = "dispatch_failure_record";
      await env.DB.prepare(
        `UPDATE marketing_progress
         SET status = 'failed', message = ?1, updated_at = datetime('now')
         WHERE id = ?2`
      )
        .bind(`GitHub Actions 실행 요청 실패: HTTP ${resp.status}`, progressId)
        .run();

      if (resp.status === 502 || resp.status === 504) hint += " → 재실행 전 GitHub Actions 기록에서 이미 시작된 작업이 없는지 확인하세요.";
      return json({ error: errText + hint, status: resp.status, code: "GITHUB_DISPATCH" }, 502);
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
    return json({ error: STAGE_ERRORS[stage], code: "STAGE_" + stage.toUpperCase() }, 500);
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
