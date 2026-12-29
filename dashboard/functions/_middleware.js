import { sameOrigin } from "../lib/security.js";
const INGEST = new Set(["/api/ingest/content","/api/ingest/marketing-result","/api/ingest/marketing-progress","/api/ingest/blog-progress","/api/ingest/cleanup"]);
const CSP = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; img-src 'self' data: blob:; media-src 'self' https://github.com https://objects.githubusercontent.com https://release-assets.githubusercontent.com; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'";
function protect(response, publicCalendar = false) {
  const headers = new Headers(response.headers);
  headers.set("X-Content-Type-Options", "nosniff");
  headers.set("X-Frame-Options", "DENY");
  headers.set("Referrer-Policy", "no-referrer");
  headers.set("Permissions-Policy", "camera=(), microphone=(), geolocation=()");
  if (!headers.has("Content-Security-Policy")) headers.set("Content-Security-Policy", CSP);
  if (!publicCalendar) headers.set("Cache-Control", "private, no-store");
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
}
export async function onRequest(context) {
  const { request, env, next } = context;
  const url = new URL(request.url);
  const calendar = url.pathname === "/api/calendar" && ["GET", "OPTIONS"].includes(request.method);
  if (calendar || (INGEST.has(url.pathname) && request.method === "POST"))
    return protect(await next(), calendar);
  if (!env.DASHBOARD_USER || !env.DASHBOARD_PASSWORD)
    return protect(new Response("대시보드 계정이 아직 설정되지 않았습니다.", { status: 503 }));
  const header = request.headers.get("Authorization") || "";
  let authenticated = false;
  if (header.length <= 8192 && header.startsWith("Basic ")) {
    try {
      const raw = atob(header.slice(6));
      let decoded = raw;
      try { decoded = new TextDecoder("utf-8", { fatal: true }).decode(Uint8Array.from(raw, c => c.charCodeAt(0))); } catch { /* legacy Latin-1 clients */ }
      const sep = decoded.indexOf(":");
      authenticated = sep >= 0 && decoded.slice(0, sep) === env.DASHBOARD_USER && decoded.slice(sep+1) === env.DASHBOARD_PASSWORD;
    } catch { /* invalid credentials */ }
  }
  if (!authenticated) return protect(new Response("인증이 필요합니다.", { status: 401, headers: { "WWW-Authenticate": 'Basic realm="seedsup dashboard", charset="UTF-8"' } }));
  if (!["GET","HEAD","OPTIONS"].includes(request.method) && !sameOrigin(request))
    return protect(new Response("다른 출처의 요청은 허용되지 않습니다.", { status: 403 }));
  return protect(await next());
}
