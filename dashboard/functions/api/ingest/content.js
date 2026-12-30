import { readJson, inputFailure, validSlot, textField, optionalUrl, releaseAsset } from "../../../lib/security.js";
// POST /api/ingest/content
// GitHub Actions(daily_email.yml)가 블로그 본문 + 썸네일 URL(GitHub Release 링크)을
// JSON으로 전송하는 엔드포인트. 제목·본문·태그·썸네일은 항상 한 세트로 통째로 교체됩니다
// (재실행 시 이전 실행의 썸네일이 새 원고에 남지 않도록 부분 갱신을 하지 않음). X-Ingest-Secret 헤더로 검증합니다 (Cloudflare Access 불필요).

export async function onRequestPost(context) {
  const { request, env } = context;

  const secret = request.headers.get("X-Ingest-Secret") || "";
  if (!env.INGEST_SECRET || secret !== env.INGEST_SECRET) {
    return json({ error: "인증 실패" }, 401);
  }

  try {
    const body = await readJson(request, 512 * 1024);
    const postDate = body.post_date;
    const mode = body.mode;
    const title = body.title || "";
    const content = body.content || "";
    const tags = Array.isArray(body.tags) ? body.tags : [];
    const thumbnailUrl = body.thumbnail_url || "";

    if (!validSlot(postDate, mode) || !textField(title, 2000, true) || !textField(content, 300000, true) ||
        !Array.isArray(body.tags) || tags.length > 100 || tags.some(tag => !textField(tag, 200, true)) ||
        !optionalUrl(thumbnailUrl, url => releaseAsset(url, true))) {
      return json({ error: "원고 날짜·모드·제목·본문·태그 또는 이미지 URL이 올바르지 않습니다." }, 400);
    }

    const id = `${postDate}_${mode}`;

    await env.DB.prepare(
      `INSERT INTO posts (id, post_date, mode, title, content, tags, thumbnail_url)
       VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)
       ON CONFLICT(id) DO UPDATE SET
         title = excluded.title,
         content = excluded.content,
         tags = excluded.tags,
         thumbnail_url = excluded.thumbnail_url`
    )
      .bind(id, postDate, mode, title, content, JSON.stringify(tags), thumbnailUrl)
      .run();

    return json({ ok: true, id, thumbnail_url: thumbnailUrl });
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
