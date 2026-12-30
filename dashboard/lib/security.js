// Shared, dependency-free validation for Pages Functions.
export class InputError extends Error {
  constructor(message, status = 400) { super(message); this.status = status; }
}
export function validDate(value) {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const time = Date.parse(value + "T00:00:00Z");
  return Number.isFinite(time) && new Date(time).toISOString().slice(0, 10) === value;
}
export function validSlot(date, mode) {
  return validDate(date) && ["morning", "evening"].includes(mode);
}
export function textField(value, max, required = false) {
  return typeof value === "string" && value.length <= max && (!required || value.trim().length > 0);
}
export function httpsUrl(value, hosts) {
  if (!textField(value, 4096, true)) return null;
  try {
    const u = new URL(value);
    return u.protocol === "https:" && !u.username && !u.password && !u.port &&
      (!hosts || hosts.includes(u.hostname)) ? u : null;
  } catch { return null; }
}
const REPO = "/futrholder/blogposting/releases/download/dashboard-assets/";
const MEDIA = /\.(?:png|jpe?g|webp|gif|mp4|mov|webm)$/i;
export function releaseAsset(value, imageOnly = false) {
  const u = httpsUrl(value, ["github.com"]);
  if (!u || u.search || u.hash || !u.pathname.toLowerCase().startsWith(REPO)) return null;
  const name = u.pathname.slice(REPO.length);
  if (!/^[a-zA-Z0-9_.-]{1,240}$/.test(name) || !MEDIA.test(name)) return null;
  if (imageOnly && !/\.(?:png|jpe?g|webp|gif)$/i.test(name)) return null;
  return u;
}
const PUBLISH_HOSTS = ["www.youtube.com", "youtube.com", "youtu.be", "www.facebook.com", "facebook.com",
  "www.instagram.com", "instagram.com", "www.threads.net", "threads.net", "www.threads.com", "threads.com",
  "www.tiktok.com", "tiktok.com"];
export function publishedUrl(value) { return httpsUrl(value, PUBLISH_HOSTS) || releaseAsset(value); }
export function blogUrl(value) { return httpsUrl(value, ["seedsup.tistory.com"]); }
export function optionalUrl(value, validator) { return value === "" || Boolean(validator(value)); }
export const PLATFORMS = ["youtube","facebook","instagram","threads","facebook_reels","instagram_reels","threads_reels","tiktok","kakao"];
export async function readBounded(stream, limit) {
  if (!stream) return new Uint8Array();
  const reader = stream.getReader();
  const chunks = [];
  let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > limit) {
        // Do not await cancellation of an untrusted stream.
        void reader.cancel().catch(() => {});
        throw new InputError("요청 또는 응답 크기 제한 초과", 413);
      }
      chunks.push(value);
    }
  } finally { reader.releaseLock(); }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
  return bytes;
}
export async function readJson(request, limit = 256 * 1024) {
  if (request.headers.get("content-type")?.split(";")[0].trim().toLowerCase() !== "application/json")
    throw new InputError("JSON 요청만 허용됩니다.", 415);
  const length = request.headers.get("content-length");
  if (length && (!/^\d+$/.test(length) || Number(length) > limit))
    throw new InputError("요청 크기 제한 초과", 413);
  const bytes = await readBounded(request.body, limit);
  let data;
  try { data = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes)); }
  catch { throw new InputError("올바른 JSON이 아닙니다."); }
  if (!data || typeof data !== "object" || Array.isArray(data)) throw new InputError("JSON 객체가 필요합니다.");
  return data;
}
export function inputFailure(err, json) {
  return err instanceof InputError ? json({ error: err.message }, err.status)
    : json({ error: "서버 처리 중 오류가 발생했습니다." }, 500);
}
export function sameOrigin(request) {
  try { return request.headers.get("origin") === new URL(request.url).origin; }
  catch { return false; }
}
