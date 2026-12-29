// Authenticated same-origin proxy for this project's raster Release assets only.
import { releaseAsset, httpsUrl, readBounded, InputError } from "../lib/security.js";
const REDIRECT_HOSTS = ["objects.githubusercontent.com", "release-assets.githubusercontent.com"];
const LIMIT = 20 * 1024 * 1024;
const TYPES = { jpg: "image/jpeg", jpeg: "image/jpeg", png: "image/png", gif: "image/gif", webp: "image/webp" };
function signatureMatches(bytes, type) {
  const prefix = (...values) => values.every((v, i) => bytes[i] === v);
  const ascii = (offset, text) => [...text].every((v,i) => bytes[offset+i] === v.charCodeAt(0));
  if (type === "image/jpeg") return prefix(255,216,255);
  if (type === "image/png") return prefix(137,80,78,71,13,10,26,10);
  if (type === "image/gif") return ascii(0,"GIF87a") || ascii(0,"GIF89a");
  if (type === "image/webp") return ascii(0,"RIFF") && ascii(8,"WEBP");
  return false;
}
export async function onRequestGet({ request }) {
  const target = releaseAsset(new URL(request.url).searchParams.get("url"), true);
  if (!target) return new Response("허용되지 않은 이미지 주소입니다.", { status: 403 });
  const type = TYPES[target.pathname.split(".").pop().toLowerCase()];
  const signal = AbortSignal.timeout(15000);
  try {
    let current = target;
    for (let hop = 0; hop <= 4; hop++) {
      const upstream = await fetch(current.href, { redirect: "manual", signal, headers: { Accept: "image/*, application/octet-stream" } });
      if (upstream.status >= 300 && upstream.status < 400) {
        const location = upstream.headers.get("location");
        if (upstream.body) void upstream.body.cancel().catch(() => {});
        if (!location || hop === 4) break;
        const next = new URL(location, current);
        if (!httpsUrl(next.href, REDIRECT_HOSTS)) break;
        current = next;
        continue;
      }
      if (!upstream.ok) break;
      const declared = upstream.headers.get("content-type")?.split(";")[0].trim().toLowerCase();
      if (declared && ![type, "application/octet-stream", "binary/octet-stream"].includes(declared)) {
        if (upstream.body) void upstream.body.cancel().catch(() => {});
        return new Response("지원하지 않는 이미지 형식입니다.", { status: 415 });
      }
      const length = upstream.headers.get("content-length");
      if (length && Number(length) > LIMIT) {
        if (upstream.body) void upstream.body.cancel().catch(() => {});
        return new Response("이미지 크기 제한 초과", { status: 413 });
      }
      const bytes = await readBounded(upstream.body, LIMIT);
      if (!signatureMatches(bytes, type)) return new Response("이미지 형식 검증 실패", { status: 415 });
      return new Response(bytes, { headers: {
        "Content-Type": type, "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
      } });
    }
  } catch (err) {
    if (err instanceof InputError) return new Response("이미지 크기 제한 초과", { status: 413 });
  }
  return new Response("원본 이미지를 가져오지 못했습니다.", { status: 502 });
}
