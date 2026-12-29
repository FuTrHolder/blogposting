import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";
import { draftId, matchPost } from "../dashboard/lib/match-post.js";
import { onRequestPost as trigger } from "../dashboard/functions/api/marketing-trigger.js";
import { onRequestGet as getPost } from "../dashboard/functions/api/posts.js";

const content = Array.from({ length: 75 }, (_, i) => "<p>시장 분석 자료 " + i + "번째 항목의 수치는 " + i * 3 + "입니다.</p>").join("");
const post = { id: "2026-12-23_morning", post_date: "2026-12-23", mode: "morning", title: "초안", content };
const id = await draftId(post);
const marker = "<!-- seedsup:" + id + " -->";
const item = (index, html, time = "09:15") =>
  "<item><title>수정한 제목 " + index + "</title><link>https://seedsup.tistory.com/" + index +
  "</link><pubDate>Wed, 23 Dec 2026 " + time + ":00 +0900</pubDate><description><![CDATA[" +
  html + "]]></description></item>";

test("unique identifier survives a rewrite and outranks similar text", async () => {
  const xml = item(1, content) + item(2, marker + "다른 내용", "21:00");
  const match = await matchPost(post, xml.replace("<![CDATA[" + marker + "다른 내용]]>", "&lt;!-- seedsup:" + id + " --&gt;다른 내용"));
  assert.equal(match.method, "id");
  assert.equal(match.selected.title, "수정한 제목 2");
  assert.notEqual(await draftId({ ...post, content: "다른 원고" }), id);
});

test("removed marker, edited body and HTML formatting still match", async () => {
  const edited = content.replaceAll("<p>", "<p class='new'>").slice(0, -170);
  const result = await matchPost(post, item(1, "최신 기사") + item(2, edited));
  assert.equal(result.method, "body");
  assert.equal(result.selected.title, "수정한 제목 2");
});

test("foreign IDs excluded, duplicate IDs and uncertain matches wait for selection", async () => {
  const foreign = marker.replace(id, "0".repeat(32));
  assert.deepEqual((await matchPost(post, item(1, foreign + content))).candidates, []);
  const duplicates = await matchPost(post, item(1, marker) + item(2, marker) + item(3, content));
  assert.deepEqual(duplicates.candidates.map(c => c.title), ["수정한 제목 1", "수정한 제목 2"]);
  for (const xml of [
    item(1, marker) + item(2, marker),
    item(1, content) + item(2, content.slice(60)),
    item(1, content, "21:00"),
    item(1, "제목과 본문 모두 변경"),
  ]) {
    const result = await matchPost(post, xml);
    assert.ok(result.candidates.length);
    assert.equal(result.selected, undefined);
  }
});

test("dashboard choice is bound to the current draft and feed; dispatch only once", async t => {
  const db = new DatabaseSync(":memory:");
  t.after(() => db.close());
  db.exec(readFileSync(new URL("../dashboard/schema.sql", import.meta.url), "utf8"));
  db.prepare("INSERT INTO posts(id,post_date,mode,title,content) VALUES (?,?,?,?,?)")
    .run(post.id, post.post_date, post.mode, post.title, content);
  const DB = { prepare(sql) {
    const statement = db.prepare(sql.replace(/\?(\d+)/g, ":p$1"));
    return { bind(...args) {
      const params = Object.fromEntries(args.map((arg, i) => ["p" + (i + 1), arg]));
      return { first: () => statement.get(params), run: () => ({ meta: statement.run(params) }) };
    }};
  }};
  const env = { DB, GH_DISPATCH_TOKEN: "fixture", GITHUB_OWNER: "test", GITHUB_REPO: "test" };
  const request = new Request("https://local.invalid/api/posts?date=2026-12-23&mode=morning");
  const draft = await (await getPost({ request, env })).json();
  assert.equal(draft.draft_id, id);
  assert.ok(draft.content.startsWith(marker));
  let xml = item(1, content) + item(2, content);
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    if (url === "https://seedsup.tistory.com/rss") {
      const types = new Headers(options.headers).get("accept")?.split(",").map(type => type.trim());
      if (!types?.includes("text/xml")) return new Response(null, { status: 406 });
      return new Response(xml, { headers: { "Content-Type": "text/xml;charset=UTF-8" } });
    }
    assert.equal(url, "https://api.github.com/repos/test/test/dispatches");
    calls.push(JSON.parse(options.body).client_payload);
    return new Response(null, { status: 204 });
  });
  const run = (candidate_key, draft_id = id) => trigger({
    env, request: new Request("https://local.invalid/", {
      method: "POST", headers: { "Content-Type": "application/json", Origin: "https://local.invalid" }, body: JSON.stringify({ post_date: post.post_date, mode: post.mode, draft_id, candidate_key }),
    }),
  });
  const pending = await (await run()).json();
  assert.ok(pending.selection_required);
  assert.equal(db.prepare("SELECT count(*) AS n FROM marketing_progress").get().n, 0);
  const key = pending.candidates[1].key;
  assert.equal((await run("forged")).status, 409);
  assert.equal((await run(key, "old-draft")).status, 409);
  xml = item(1, content) + item(2, content + "changed");
  assert.equal((await run(key)).status, 409);
  assert.equal(calls.length, 0);
  xml = item(1, content) + item(2, content);
  assert.equal((await run(key)).status, 200);
  assert.equal((await run(key)).status, 409);
  assert.deepEqual(calls, [{
    post_date: post.post_date, mode: post.mode, post_title: "수정한 제목 2", post_url: "https://seedsup.tistory.com/2",
  }]);
});
