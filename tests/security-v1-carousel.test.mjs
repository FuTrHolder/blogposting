import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { releaseAsset } from "../dashboard/lib/security.js";
import { onRequest as middleware } from "../dashboard/functions/_middleware.js";
import { onRequestPost as ingest } from "../dashboard/functions/api/ingest/marketing-result.js";
import { onRequestGet as proxy } from "../dashboard/functions/proxy-image.js";

const ROOT = "https://github.com/FuTrHolder/blogposting/releases/download/dashboard-assets/";
const COVER = ROOT + "carousel_instagram_morning_20261230_0921_01.jpg";
const FALLBACK = ROOT + "thumb_2026-12-30_morning_instagram.jpg";
const BASE = "https://dashboard.invalid";
const PATH = "/api/ingest/marketing-result";
const payload = {
  post_date: "2026-12-30", mode: "morning", platform: "instagram",
  status: "ok", message: "캐러셀 게시 성공 (6장)",
  url: "https://www.instagram.com/p/fixture/", content_text: "검증용 캡션",
  thumbnail_url: COVER, video_url: "", blog_url: "https://seedsup.tistory.com/1",
};

function mockIngest() {
  const writes = [];
  const DB = { prepare(sql) { return { bind(...values) { return { async run() {
    writes.push({ sql, values }); return { meta: { changes: 1 } };
  } }; } }; } };
  const env = { DB, INGEST_SECRET: "fixture" };
  const send = (body, secret = "fixture") => {
    const request = new Request(BASE + PATH, { method: "POST", headers: {
      "Content-Type": "application/json", "X-Ingest-Secret": secret,
    }, body: JSON.stringify(body) });
    return middleware({ request, env, next: () => ingest({ request, env }) });
  };
  return { writes, send };
}

test("Instagram carousel success: middleware and ingest preserve exact first-slide Release URL", async () => {
  const { writes, send } = mockIngest();
  assert.ok(releaseAsset(COVER, true));
  assert.equal((await send(payload)).status, 200);
  assert.match(writes[0].sql, /INSERT INTO marketing_results/);
  assert.equal(writes[0].values[7], COVER);
  assert.equal(writes[0].values[8], "");
});

test("Instagram single-image fallback remains compatible with the same API", async () => {
  const { writes, send } = mockIngest();
  assert.equal((await send({ ...payload, thumbnail_url: FALLBACK, message: "이미지 피드 게시 성공" })).status, 200);
  assert.equal(writes[0].values[7], FALLBACK);
});

test("Carousel results reject foreign asset links and missing ingest authorization before DB writes", async () => {
  const { writes, send } = mockIngest();
  for (const url of [COVER.replace("FuTrHolder", "other"), COVER.replace("github.com", "foreign.invalid"), COVER + "?token=fixture", COVER.replace(".jpg", ".svg")]) {
    assert.equal((await send({ ...payload, thumbnail_url: url })).status, 400);
  }
  assert.equal((await send(payload, "bad-secret")).status, 401);
  assert.equal(writes.length, 0);
});

test("Carousel JPEG proxy follows only approved simulated GitHub redirect and verifies signature", async t => {
  const bytes = new Uint8Array([255, 216, 255, 224, 0, 0]); // header fixture, not a decoded image
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, opts) => {
    calls.push({ url, opts });
    return calls.length === 1
      ? new Response(null, { status: 302, headers: { location: "https://release-assets.githubusercontent.com/fixture?sig=test" } })
      : new Response(bytes, { headers: { "Content-Type": "image/jpeg" } });
  });
  const result = await proxy({ request: new Request(BASE + "/proxy-image?url=" + encodeURIComponent(COVER)) });
  assert.equal(result.status, 200);
  assert.equal(result.headers.get("content-type"), "image/jpeg");
  assert.equal(result.headers.get("cache-control"), "private, no-store");
  assert.deepEqual(new Uint8Array(await result.arrayBuffer()), bytes);
  assert.equal(calls.length, 2);
  assert.ok(calls.every(({ opts }) => opts.redirect === "manual" && !new Headers(opts.headers).has("authorization")));
});

test("Carousel proxy rejects spoofed JPEG response", async t => {
  t.mock.method(globalThis, "fetch", async () => new Response("not a JPEG", { headers: { "Content-Type": "image/jpeg" } }));
  assert.equal((await proxy({ request: new Request(BASE + "/proxy-image?url=" + encodeURIComponent(COVER)) })).status, 415);
});

test("Existing carousel and fallback image URLs pass browser validation; foreign source fails", () => {
  const ctx = vm.createContext({ URL, document: { readyState: "loading", addEventListener() {} } });
  vm.runInContext(readFileSync(new URL("../dashboard/public/app.js", import.meta.url), "utf8"), ctx);
  assert.equal(ctx.safeMedia(COVER, true), COVER);
  assert.equal(ctx.safeMedia(FALLBACK, true), FALLBACK);
  assert.equal(ctx.safeMedia(COVER.replace("FuTrHolder", "other"), true), "");
});
