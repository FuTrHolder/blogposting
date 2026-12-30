import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { draftId, findPublishedPost } from "../dashboard/lib/match-post.js";
import { onRequestPost as trigger } from "../dashboard/functions/api/marketing-trigger.js";

const RSS = "https://seedsup.tistory.com/rss";
const DISPATCH = "https://api.github.com/repos/test/test/dispatches";
const post = { id: "2026-12-30_evening", post_date: "2026-12-30", mode: "evening", title: "검증용 원고", content: "<p>원고 샘플</p>" };
const id = await draftId(post);
const xml = `<rss><channel><item><title>검증용 발행 글</title><link>https://seedsup.tistory.com/1</link><pubDate>Wed, 30 Dec 2026 21:15:00 +0900</pubDate><description><![CDATA[<!-- seedsup:${id} -->본문]]></description></item></channel></rss>`;
const response = () => new Response(xml, { headers: { "Content-Type": "text/xml" } });

// SQLite locally does not implement D1's 50-byte LIKE/GLOB pattern limit.
function checkD1LiteralPatterns(sql) {
  for (const match of sql.matchAll(/\b(?:LIKE|GLOB)\s*'((?:''|[^'])*)'/gi)) {
    if (Buffer.byteLength(match[1].replaceAll("''", "'"), "utf8") > 50) {
      throw new Error("LIKE or GLOB pattern too complex: SQLITE_ERROR");
    }
  }
}

function fixture(t) {
  const db = new DatabaseSync(":memory:");
  t.after(() => db.close());
  db.exec(readFileSync(new URL("../dashboard/schema.sql", import.meta.url), "utf8"));
  db.prepare("INSERT INTO posts(id,post_date,mode,title,content) VALUES (?,?,?,?,?)").run(post.id, post.post_date, post.mode, post.title, post.content);
  const DB = { prepare(sql) {
    checkD1LiteralPatterns(sql);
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
  assert.equal(body.code, "GITHUB_CONNECTION");
  assert.equal(body.uncertain, true);
  assert.match(body.error, /재실행을 차단/);
  assert.doesNotMatch(body.error, /raw token/);
  assert.equal(dispatched, 1);
  assert.equal(db.prepare("SELECT status FROM marketing_progress").get().status, "dispatch_unknown");
  db.prepare("UPDATE marketing_progress SET updated_at = datetime('now', '-2 hours')").run();
  assert.equal((await run()).status, 409);
  assert.equal(dispatched, 1);
});

test("GitHub timeout is distinct from HTTP 504 and never retries", async t => {
  const { run, db } = fixture(t);
  const timeout = AbortSignal.timeout.bind(AbortSignal);
  t.mock.method(AbortSignal, "timeout", ms => ms === 15000 ? AbortSignal.abort() : timeout(ms));
  let calls = 0;
  t.mock.method(globalThis, "fetch", async (url, opts) => {
    if (url === RSS) return response();
    calls++;
    opts.signal.throwIfAborted();
  });
  const res = await run();
  assert.equal(res.status, 504);
  assert.equal((await res.json()).code, "GITHUB_TIMEOUT");
  assert.equal(db.prepare("SELECT status FROM marketing_progress").get().status, "dispatch_unknown");
  assert.equal((await run()).status, 409);
  assert.equal(calls, 1);
});

for (const status of [301, 302, 307, 500, 502, 504, 200]) {
  test(`GitHub HTTP ${status} is distinguished and locked without following or retrying`, async t => {
    const { run, db } = fixture(t);
    let calls = 0;
    t.mock.method(globalThis, "fetch", async (url, opts) => {
      if (url === RSS) return response();
      calls++;
      assert.equal(url, DISPATCH);
      assert.equal(opts.redirect, "manual");
      return new Response("secret upstream body", { status, headers: { Location: "https://foreign.invalid/private" } });
    });
    const res = await run();
    const body = await res.json();
    assert.equal(body.code, status < 400 && status >= 300 ? "GITHUB_REDIRECT_BLOCKED" : "GITHUB_HTTP_UNCERTAIN");
    assert.equal(body.status, status);
    assert.equal(body.uncertain, true);
    assert.doesNotMatch(JSON.stringify(body), /secret upstream|foreign.invalid/);
    assert.equal(db.prepare("SELECT status FROM marketing_progress").get().status, "dispatch_unknown");
    assert.equal((await run()).status, 409);
    assert.equal(calls, 1);
  });
}

test("definitive GitHub rejection is actionable and no automatic retry occurs", async t => {
  const { run, db } = fixture(t);
  let calls = 0;
  t.mock.method(globalThis, "fetch", async url => {
    if (url === RSS) return response();
    calls++;
    return new Response("sensitive provider body", { status: 401 });
  });
  const data = await (await run()).json();
  assert.equal(data.code, "GITHUB_REJECTED");
  assert.equal(data.status, 401);
  assert.equal(data.uncertain, false);
  assert.doesNotMatch(JSON.stringify(data), /sensitive provider body|fake-secret/);
  assert.equal(db.prepare("SELECT status FROM marketing_progress").get().status, "failed");
  assert.equal(calls, 1);
});

test("legacy V1.2 ambiguous failure and old pending/accepted locks cannot be retried automatically", async t => {
  const { run, db } = fixture(t);
  t.mock.method(globalThis, "fetch", async url => {
    assert.equal(url, RSS);
    return response();
  });
  for (const [status, message] of [
    ["failed", "GitHub Actions 실행 요청 실패: HTTP 500"],
    ["failed", "GitHub Actions 실행 요청 실패: HTTP 502"],
    ["failed", "GitHub Actions 실행 요청 실패: HTTP 504"],
    ["failed", "GitHub Actions 실행 요청 실패: HTTP 599"],
    ["dispatch_pending", "pending"],
    ["dispatch_accepted", "accepted"],
  ]) {
    db.prepare("INSERT OR REPLACE INTO marketing_progress(id,post_date,mode,status,message,updated_at) VALUES(?,?,?,?,?,datetime('now','-2 hours'))").run(post.id,post.post_date,post.mode,status,message);
    assert.equal((await run()).status, 409);
  }
});

test("concurrent requests send at most one dispatch; accepted lock survives queue delay", async t => {
  const { run, db } = fixture(t);
  let calls = 0;
  t.mock.method(globalThis, "fetch", async url => {
    if (url === RSS) return response();
    calls++;
    await new Promise(r => setTimeout(r, 10));
    return new Response(null, { status: 204 });
  });
  const results = await Promise.all([run(), run()]);
  assert.deepEqual(results.map(r => r.status).sort(), [200, 409]);
  assert.equal(calls, 1);
  assert.equal(db.prepare("SELECT status FROM marketing_progress").get().status, "dispatch_accepted");
  db.prepare("UPDATE marketing_progress SET updated_at = datetime('now', '-2 hours')").run();
  assert.equal((await run()).status, 409);
  assert.equal(calls, 1);
});

test("late failure cannot overwrite workflow progress received before the response", async t => {
  const { run, db } = fixture(t);
  t.mock.method(globalThis, "fetch", async url => {
    if (url === RSS) return response();
    db.prepare("UPDATE marketing_progress SET status='running',step=3,message='workflow progress'").run();
    return new Response(null, { status: 502 });
  });
  assert.equal((await run()).status, 502);
  const row = db.prepare("SELECT status,step,message FROM marketing_progress").get();
  assert.equal(row.status, "running");
  assert.equal(row.step, 3);
  assert.equal(row.message, "workflow progress");
});

test("post-dispatch DB failure leaves fail-closed pending lock", async t => {
  const { run, db, env } = fixture(t);
  const original = env.DB.prepare;
  env.DB.prepare = sql => {
    if (sql.includes("UPDATE marketing_progress\n")) throw new Error("private database details");
    return original(sql);
  };
  let calls = 0;
  t.mock.method(globalThis, "fetch", async url => {
    if (url === RSS) return response();
    calls++;
    return new Response(null, { status: 204 });
  });
  const result = await run();
  assert.equal(result.status, 500);
  const body = await result.json();
  assert.equal(body.uncertain, true);
  assert.doesNotMatch(JSON.stringify(body), /private database details/);
  assert.equal(db.prepare("SELECT status FROM marketing_progress").get().status, "dispatch_pending");
  assert.equal((await run()).status, 409);
  assert.equal(calls, 1);
});

test("malformed repository environment fails before any network or state change", async t => {
  const { run, env, count } = fixture(t);
  env.GITHUB_OWNER = "owner/other";
  t.mock.method(globalThis, "fetch", async () => assert.fail("must not fetch"));
  const res = await run();
  assert.equal(res.status, 500);
  assert.equal((await res.json()).code, "GITHUB_CONFIG");
  assert.equal(count(), 0);
});

test("dashboard restores uncertain locks from D1 without browser storage; other slots remain usable", async () => {
  const button = { disabled: false };
  const status = { textContent: "" };
  const ctx = vm.createContext({
    URL, console, localStorage: { getItem: () => null, removeItem() {} },
    document: { readyState: "loading", addEventListener() {}, getElementById: id => id === "trigger-btn" ? button : status },
  });
  vm.runInContext(readFileSync(new URL("../dashboard/public/app.js", import.meta.url), "utf8"), ctx);
  vm.runInContext(`
    currentDate = "2026-12-30"; currentMode = "evening";
    currentHasPost = true; currentDraftId = "fixture";
    updateMarketingProgress = () => {};
    fetchMarketingProgress = async (date, mode) =>
      mode === "evening" ? {exists:true,status:"dispatch_unknown",message:"unknown"} : {exists:false,status:"idle"};
  `, ctx);
  await vm.runInContext("initMarketingProgress()", ctx);
  assert.equal(button.disabled, true);
  assert.match(status.textContent, /중복 실행/);
  vm.runInContext('currentMode = "morning"', ctx);
  await vm.runInContext("initMarketingProgress()", ctx);
  assert.equal(button.disabled, false);
  vm.runInContext('fetchMarketingProgress = async () => {throw Error("offline")}', ctx);
  await vm.runInContext("initMarketingProgress()", ctx);
  assert.equal(button.disabled, true);
});

test("D1 50-byte pattern guard reproduces reported error and accepts ASCII status matcher", () => {
  const old = "GitHub Actions 실행 요청 실패: HTTP 5[0-9][0-9]";
  assert.equal(Buffer.byteLength(old, "utf8"), 53);
  assert.throws(() => checkD1LiteralPatterns("SELECT 'fixture' GLOB '" + old + "'"), /pattern too complex/);
  assert.doesNotThrow(() => checkD1LiteralPatterns("SELECT '502' GLOB '5[0-9][0-9]'"));
  assert.doesNotThrow(() => checkD1LiteralPatterns("SELECT 'fixture' GLOB '" + "a".repeat(50) + "'"));
  assert.throws(() => checkD1LiteralPatterns("SELECT 'fixture' LIKE '" + "a".repeat(51) + "'"), /pattern too complex/);
});

test("D1-compatible guard keeps exact legacy failures locked but allows reviewed or definite rejection states", async t => {
  const { run, db } = fixture(t);
  let dispatches = 0;
  t.mock.method(globalThis, "fetch", async url => {
    if (url === RSS) return response();
    dispatches++;
    return new Response(null, { status: 204 });
  });
  // Exercise every genuine 5xx legacy code, including both ends of the range.
  for (let code = 500; code <= 599; code++) {
    db.prepare("INSERT OR REPLACE INTO marketing_progress(id,post_date,mode,status,message) VALUES(?,?,?,?,?)")
      .run(post.id, post.post_date, post.mode, "failed", "GitHub Actions 실행 요청 실패: HTTP " + code);
    assert.equal((await run()).status, 409);
  }
  assert.equal(dispatches, 0);
  // The prior user-approved review message should permit exactly one new dispatch.
  db.prepare("UPDATE marketing_progress SET status='failed', message=? WHERE id=?").run(
    "관리자 확인 완료: 기존 HTTP 502, 미실행 및 미게시 확인", post.id);
  assert.equal((await run()).status, 200);
  assert.equal((await run()).status, 409);
  assert.equal(dispatches, 1);
});
