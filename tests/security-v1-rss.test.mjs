import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";
import { draftId, findPublishedPost } from "../dashboard/lib/match-post.js";
import { onRequestPost as trigger } from "../dashboard/functions/api/marketing-trigger.js";

const RSS = "https://seedsup.tistory.com/rss";
const DISPATCH = "https://api.github.com/repos/test/test/dispatches";
const post = { id: "2026-12-30_evening", post_date: "2026-12-30", mode: "evening", title: "검증용 원고", content: "<p>원고 샘플</p>" };
const id = await draftId(post);
const xml = `<rss><channel><item><title>검증용 발행 글</title><link>https://seedsup.tistory.com/1</link><pubDate>Wed, 30 Dec 2026 21:15:00 +0900</pubDate><description><![CDATA[<!-- seedsup:${id} -->본문]]></description></item></channel></rss>`;
const response = () => new Response(xml, { headers: { "Content-Type": "text/xml" } });

function fixture(t) {
  const db = new DatabaseSync(":memory:");
  t.after(() => db.close());
  db.exec(readFileSync(new URL("../dashboard/schema.sql", import.meta.url), "utf8"));
  db.prepare("INSERT INTO posts(id,post_date,mode,title,content) VALUES (?,?,?,?,?)").run(post.id, post.post_date, post.mode, post.title, post.content);
  const DB = { prepare(sql) {
    const stmt = db.prepare(sql.replace(/\?(\d+)/g, ":p$1"));
    return { bind(...args) {
      const params = Object.fromEntries(args.map((x, i) => ["p" + (i + 1), x]));
      return { first: () => stmt.get(params), run: () => ({ meta: stmt.run(params) }) };
    } };
  } };
  const env = { DB, GH_DISPATCH_TOKEN: "fake-secret-not-real", GITHUB_OWNER: "test", GITHUB_REPO: "test" };
  const run = (origin = "https://dashboard.invalid") => trigger({ env, request: new Request("https://dashboard.invalid/api/marketing-trigger", {
    method: "POST", headers: { "Content-Type": "application/json", Origin: origin },
    body: JSON.stringify({ post_date: post.post_date, mode: post.mode, draft_id: id }),
  }) });
  return { env, run, db, count: () => db.prepare("SELECT count(*) AS n FROM marketing_progress").get().n };
}

test("canonical same-host RSS redirect reaches matching post and dispatches exactly once", async t => {
  const { run, count } = fixture(t);
  const requests = [];
  t.mock.method(globalThis, "fetch", async (url, opts) => {
    requests.push({ url, opts });
    if (url === RSS) return new Response(null, { status: 301, headers: { Location: "/rss/" } });
    if (url === RSS + "/") return response();
    assert.equal(url, DISPATCH);
    return new Response(null, { status: 204 });
  });
  assert.equal((await run()).status, 200);
  assert.equal(count(), 1);
  assert.equal((await run()).status, 409);
  assert.equal(requests.filter(x => x.url === DISPATCH).length, 1);
  const feed = requests.filter(x => x.url !== DISPATCH);
  assert.ok(feed.every(x => x.opts.redirect === "manual" && !new Headers(x.opts.headers).has("Authorization")));
  assert.equal(feed[0].opts.signal, feed[1].opts.signal);
  const call = requests.find(x => x.url === DISPATCH);
  assert.equal(new Headers(call.opts.headers).get("Content-Type"), "application/json");
  assert.equal(JSON.parse(call.opts.body).client_payload.post_url, "https://seedsup.tistory.com/1");
});

test("foreign, unsafe, arbitrary-path, credential and loop redirects are denied before dispatch or DB writes", async t => {
  const { run, count } = fixture(t);
  let location, calls = 0;
  t.mock.method(globalThis, "fetch", async () => { calls++; return new Response(null, { status: 302, headers: { Location: location } }); });
  for (location of ["https://foreign.invalid/rss", "http://seedsup.tistory.com/rss", "https://seedsup.tistory.com/private", "https://user@seedsup.tistory.com/rss", "https://seedsup.tistory.com:8443/rss", "/rss?token=fixture", "/rss#fragment", "/rss"]) {
    calls = 0;
    const res = await run();
    assert.equal(res.status, 502);
    assert.equal((await res.json()).code, "RSS_REDIRECT_BLOCKED");
    assert.equal(calls, 1);
    assert.equal(count(), 0);
  }
  location = "/rss/"; calls = 0;
  assert.equal((await run()).status, 502);
  assert.equal(calls, 2); // loop is detected without additional fetch
  assert.equal(count(), 0);
});

test("RSS HTTP failure and connection exception are distinguished without exposing raw exception or token", async t => {
  const { run, count } = fixture(t);
  let http = true;
  t.mock.method(globalThis, "fetch", async () => { if (http) return new Response(null, { status: 406 }); throw new Error("private raw fake-secret-not-real"); });
  let res = await run();
  assert.equal(res.status, 502);
  assert.equal((await res.json()).code, "RSS_HTTP");
  http = false;
  res = await run();
  assert.equal(res.status, 502);
  const error = await res.json();
  assert.equal(error.code, "RSS_CONNECTION");
  assert.doesNotMatch(JSON.stringify(error), /fake-secret|private raw/);
  assert.equal(count(), 0);
});

test("RSS actual body and declared size remain bounded", async t => {
  let declared = true;
  t.mock.method(globalThis, "fetch", async () => declared
    ? new Response("fixture", { headers: { "Content-Length": String(5 * 1024 * 1024) } })
    : new Response(new Uint8Array(4 * 1024 * 1024 + 1)));
  await assert.rejects(findPublishedPost(post), e => e.code === "RSS_TOO_LARGE");
  declared = false;
  await assert.rejects(findPublishedPost(post), e => e.code === "RSS_TOO_LARGE");
});

test("RSS deadline is reported separately from other connection failures", async t => {
  t.mock.method(AbortSignal, "timeout", () => AbortSignal.abort());
  t.mock.method(globalThis, "fetch", async (_url, opts) => { opts.signal.throwIfAborted(); });
  await assert.rejects(findPublishedPost(post), e => e.code === "RSS_TIMEOUT" && e.status === 504);
});

test("direct RSS still works; cross-origin request is rejected without fetching", async t => {
  const { run, count } = fixture(t);
  let calls = 0;
  t.mock.method(globalThis, "fetch", async () => { calls++; return response(); });
  assert.equal((await run("https://foreign.invalid")).status, 403);
  assert.equal(calls, 0);
  assert.equal(count(), 0);
  assert.equal((await findPublishedPost(post)).selected.link, "https://seedsup.tistory.com/1");
});

test("database exception gets a safe stage code without exposing secrets", async t => {
  const { run, env } = fixture(t);
  env.DB = { prepare() { throw new Error("sensitive database detail fake-secret-not-real"); } };
  t.mock.method(globalThis, "fetch", async () => assert.fail("must not fetch"));
  const result = await run();
  assert.equal(result.status, 500);
  const data = await result.json();
  assert.equal(data.code, "STAGE_DRAFT_DB");
  assert.doesNotMatch(JSON.stringify(data), /sensitive|fake-secret/);
});

test("GitHub connection failure reports uncertainty without retrying dispatch", async t => {
  const { run, db } = fixture(t);
  let dispatched = 0;
  t.mock.method(globalThis, "fetch", async url => {
    if (url === RSS) return response();
    dispatched++; throw new Error("raw token info");
  });
  const res = await run();
  assert.equal(res.status, 502);
  const body = await res.json();
  assert.equal(body.code, "GITHUB_DISPATCH");
  assert.match(body.error, /재실행 전 GitHub Actions/);
  assert.doesNotMatch(body.error, /raw token/);
  assert.equal(dispatched, 1);
  assert.equal(db.prepare("SELECT status FROM marketing_progress").get().status, "failed");
});
