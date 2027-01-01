import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { validDate, releaseAsset, readJson, readBounded } from "../dashboard/lib/security.js";
import { onRequest as middleware } from "../dashboard/functions/_middleware.js";
import { onRequestGet as proxy } from "../dashboard/functions/proxy-image.js";
import { onRequestGet as calendar } from "../dashboard/functions/api/calendar.js";
import { onRequestPost as content } from "../dashboard/functions/api/ingest/content.js";
import { onRequestPost as marketing } from "../dashboard/functions/api/ingest/marketing-result.js";
import { onRequestPost as progress } from "../dashboard/functions/api/ingest/marketing-progress.js";
import { onRequestPost as blogProgress } from "../dashboard/functions/api/ingest/blog-progress.js";
import { onRequestPost as cleanup } from "../dashboard/functions/api/ingest/cleanup.js";
import { onRequestPost as trigger } from "../dashboard/functions/api/marketing-trigger.js";

const base = "https://dashboard.invalid";
const image = "https://github.com/FuTrHolder/blogposting/releases/download/dashboard-assets/thumb_2026-12-29_morning_12.png";
const video = image.replace(/thumb_.*png/, "video_2026-12-29_morning_youtube.mp4");
const png = new Uint8Array([137,80,78,71,13,10,26,10,0,0,0,0]);
const auth = "Basic " + btoa("admin:fixture-password");
const slot = { post_date: "2026-12-29", mode: "morning" };
const req = (path, body, headers = {}) => new Request(base+path, { method:"POST", headers:{"content-type":"application/json","X-Ingest-Secret":"fixture",...headers}, body:JSON.stringify(body) });
const px = url => proxy({request:new Request(base+"/proxy-image?url="+encodeURIComponent(url))});
const DB = {prepare(){ return {bind(){return {run:async()=>({meta:{changes:1}})}}}}};
const env = {INGEST_SECRET:"fixture", DB};

test("real dates and project-only asset URLs", () => {
  assert.equal(validDate("2026-02-29"),false);
  assert.equal(validDate("2028-02-29"),true);
  assert.ok(releaseAsset(image,true));
  for(const url of [image.replace("https:","http:"),image.replace("FuTrHolder","other"),image.replace("github.com","github.com.evil.invalid"),image.replace(".png",".svg"),image+"?x=1","https://raw.githubusercontent.com/FuTrHolder/blogposting/main/test.png",image.replace("github.com","user@github.com"),image.replace("github.com","github.com:8443")])
    assert.equal(releaseAsset(url,true),null,url);
});

test("proxy accepts project PNG via legitimate redirect without forwarding credentials", async t => {
  let calls=[];
  t.mock.method(globalThis,"fetch",async (url,opts)=>{
    calls.push([url,opts]);
    if(calls.length===1) return new Response(null,{status:302,headers:{location:"https://release-assets.githubusercontent.com/example?sig=fixture"}});
    return new Response(png,{headers:{"Content-Type":"application/octet-stream"}});
  });
  const result=await px(image);
  assert.equal(result.status,200);
  assert.equal(result.headers.get("content-type"),"image/png");
  assert.equal(result.headers.get("cache-control"),"private, no-store");
  assert.deepEqual(new Uint8Array(await result.arrayBuffer()),png);
  assert.equal(calls.length,2);
  assert.ok(calls.every(([,o])=>!new Headers(o.headers).has("authorization") && o.redirect==="manual"));
});

test("proxy rejects external/invalid destinations before any second fetch", async t => {
  let calls=0;
  t.mock.method(globalThis,"fetch",async ()=>{calls++;return new Response(null,{status:302,headers:{location:"https://unapproved.invalid/image.png"}})});
  assert.equal((await px(image.replace("FuTrHolder","other"))).status,403);
  assert.equal(calls,0);
  assert.equal((await px(image)).status,502);
  assert.equal(calls,1);
});
test("proxy rejects endless redirects, HTML, fake raster and oversized images", async t => {
  let mode="loop", calls=0;
  t.mock.method(globalThis,"fetch",async ()=>{
    calls++;
    if(mode==="loop") return new Response(null,{status:302,headers:{location:"https://release-assets.githubusercontent.com/example"}});
    if(mode==="fake") return new Response("<html>fake</html>",{headers:{"Content-Type":"image/png"}});
    if(mode==="html") return new Response("<html>fake</html>",{headers:{"Content-Type":"text/html"}});
    return new Response(png,{headers:{"content-length":String(21*1024*1024)}});
  });
  assert.equal((await px(image)).status,502); assert.equal(calls,5);
  mode="fake"; assert.equal((await px(image)).status,415);
  mode="html"; assert.equal((await px(image)).status,415);
  mode="large"; assert.equal((await px(image)).status,413);
});
test("bounded stream rejects overflow regardless of Content-Length", async () => {
  await assert.rejects(readBounded(new Response("abcdefgh").body,4),e=>e.status===413);
  await assert.rejects(readJson(new Request(base,{method:"POST",body:"{}"})),e=>e.status===415);
  await assert.rejects(readJson(req("/x",[])),e=>e.status===400);
});

test("middleware enforces exact bypass and secure headers, login works",async()=>{
  const run=(path,init={})=>middleware({request:new Request(base+path,init),env:{DASHBOARD_USER:"admin",DASHBOARD_PASSWORD:"fixture-password"},next:async()=>new Response("ok",{headers:{"Cache-Control":"public,max-age=300"}})});
  assert.equal((await run("/api/ingest/unknown",{method:"POST"})).status,401);
  assert.equal((await run("/api/ingest/content")).status,401);
  assert.equal((await run("/api/ingest/content",{method:"POST"})).status,200); // endpoint separately authenticates
  const pub=await run("/api/calendar"); assert.equal(pub.status,200); assert.match(pub.headers.get("cache-control"),/public/);
  const logged=await run("/",{headers:{Authorization:auth}}); assert.equal(logged.status,200);
  assert.equal(logged.headers.get("cache-control"),"private, no-store");
  assert.match(logged.headers.get("content-security-policy"),/frame-ancestors 'none'/);
  assert.equal(logged.headers.get("x-content-type-options"),"nosniff");
  assert.equal((await run("/api/marketing-trigger",{method:"POST",headers:{Authorization:auth,Origin:"https://unapproved.invalid"}})).status,403);
  assert.equal((await run("/api/marketing-trigger",{method:"POST",headers:{Authorization:auth,Origin:base}})).status,200);
});
test("trigger rejects cross-origin before DB and accepts only valid slot", async()=>{
  const path="/api/marketing-trigger";
  assert.equal((await trigger({request:req(path,{...slot,draft_id:"test"},{Origin:"https://unapproved.invalid"}),env:{}})).status,403);
  assert.equal((await trigger({request:req(path,{...slot,post_date:"2026-02-30",draft_id:"test"},{Origin:base}),env:{}})).status,400);
});
test("calendar rejects invalid, reversed and oversized periods without any external access",async()=>{
  for(const query of ["days=32","days=0","days=1.5","from=2026-02-30","from=2026-01-01&to=2026-02-02","from=2026-12-29&to=2026-12-01"])
    assert.equal((await calendar({request:new Request(base+"/api/calendar?"+query)})).status,400,query);
});
test("calendar public normal date and canonical cache key",async t=>{
  const keys=[];
  const old = globalThis.caches;
  globalThis.caches = {default:{match:async key=>{keys.push(key.url);return new Response(JSON.stringify({source:"kr.investing.com",events:[]}));}}};
  t.after(()=>{ if (old === undefined) delete globalThis.caches; else globalThis.caches = old; });
  for(const query of ["from=2026-12-01&days=31&ignored=1","to=2026-12-31&from=2026-12-01"])
    assert.equal((await calendar({request:new Request(base+"/api/calendar?"+query)})).status,200);
  assert.equal(keys[0],keys[1]);
});
test("calendar refuses legacy synthetic cache and never invents dates on provider outage", async t => {
  const oldFetch = globalThis.fetch;
  const oldCaches = globalThis.caches;
  globalThis.fetch = async () => new Response("unavailable", {status: 503});
  globalThis.caches = {default: {match: async () => new Response(JSON.stringify({
    source: "fallback-schedule", events: [{event:"invented"}]
  }))}};
  t.after(() => {
    globalThis.fetch = oldFetch;
    if (oldCaches === undefined) delete globalThis.caches; else globalThis.caches = oldCaches;
  });
  const res = await calendar({request: new Request(base+"/api/calendar?days=7")});
  assert.equal(res.status, 503);
  const data = await res.json();
  assert.equal(data.source, "unavailable");
  assert.deepEqual(data.events, []);
});
test("ingest rejects invalid auth and malformed content but preserves standard client payload",async()=>{
  const path="/api/ingest/content";
  const payload={...slot,title:"오늘 시황",content:"<p>원고</p>",tags:["증시"],thumbnail_url:image};
  assert.equal((await content({request:req(path,payload,{"X-Ingest-Secret":"bad"}),env})).status,401);
  assert.equal((await content({request:req(path,{...payload,post_date:"2026-02-30"}),env})).status,400);
  assert.equal((await content({request:req(path,{...payload,thumbnail_url:"https://unknown.invalid/test.png"}),env})).status,400);
  assert.equal((await content({request:req(path,{...payload,content:"a".repeat(600000)}),env})).status,413);
  assert.equal((await content({request:req(path,payload),env})).status,200);
});
test("marketing ingest accepts real platform and Release asset links, rejects unsafe data",async()=>{
  const path="/api/ingest/marketing-result";
  const payload={...slot,platform:"youtube",status:"ok",url:"https://www.youtube.com/shorts/example",blog_url:"https://seedsup.tistory.com/1",thumbnail_url:image,video_url:video,message:"완료",content_text:"설명"};
  assert.equal((await marketing({request:req(path,payload),env})).status,200);
  for(const change of [{platform:"unknown"},{url:"javascript:void(0)"},{blog_url:"https://unapproved.invalid/"},{video_url:image},{status:"unknown"}])
    assert.equal((await marketing({request:req(path,{...payload,...change}),env})).status,400);
  assert.equal((await marketing({request:req(path,{...slot,platform:"tiktok",status:"ok",url:video,video_url:video}),env})).status,200);
});
test("progress endpoints and cleanup preserve normal payloads; reject invalid date/range",async()=>{
  for(const [handler,path] of [[progress,"/api/ingest/marketing-progress"],[blogProgress,"/api/ingest/blog-progress"]]){
    const payload={...slot,step:1,status:"running",message:"작업중"};
    assert.equal((await handler({request:req(path,payload),env})).status,200);
    assert.equal((await handler({request:req(path,{...payload,mode:"other"}),env})).status,400);
  }
  assert.equal((await cleanup({request:req("/api/ingest/cleanup",{retention_days:7}),env})).status,200);
  assert.equal((await cleanup({request:req("/api/ingest/cleanup",{retention_days:-1}),env})).status,400);
});
test("browser-side URL validation protects older saved records too",()=>{
  const ctx=vm.createContext({URL,document:{readyState:"loading",addEventListener(){}}});
  vm.runInContext(readFileSync(new URL("../dashboard/public/app.js",import.meta.url),"utf8"),ctx);
  assert.equal(ctx.safeMedia(image,true),image);
  assert.equal(ctx.safeMedia("javascript:void(0)"),"");
  assert.equal(ctx.safePublished("https://unapproved.invalid/"),"");
  assert.equal(ctx.safePublished("https://www.youtube.com/shorts/example"),"https://www.youtube.com/shorts/example");
});

