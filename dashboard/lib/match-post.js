import { InputError, readBounded } from "./security.js";
const BLOG = "https://seedsup.tistory.com";
const DAY = 86400000;
const MARKER = /<!--\s*seedsup:([a-f0-9]{32})\s*-->/gi;

async function fingerprint(fields) {
  const data = new TextEncoder().encode(JSON.stringify(fields));
  const hash = await crypto.subtle.digest("SHA-256", data);
  return Array.from(new Uint8Array(hash, 0, 16), byte => byte.toString(16).padStart(2, "0")).join("");
}

// Stable across refreshes, distinct for a new draft in the same dashboard slot.
export function draftId(post) {
  return fingerprint([post.id, post.title, post.content]);
}

function decode(text) {
  const entities = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ", middot: "·" };
  return text.replace(/&(#x[\da-f]+|#\d+|\w+);/gi, (raw, key) => {
    if (!key.startsWith("#")) return Object.hasOwn(entities, key) ? entities[key] : raw;
    const number = key[1].toLowerCase() === "x" ? parseInt(key.slice(2), 16) : Number(key.slice(1));
    return number <= 0x10ffff ? String.fromCodePoint(number) : raw;
  });
}

// Tistory RSS 2.0 emits escaped HTML in description. Preserve HTML comments.
function field(item, tag) {
  const value = item.match(new RegExp("<" + tag + "(?:\\s[^>]*)?>([\\s\\S]*?)</" + tag + ">", "i"))?.[1].trim() || "";
  return value.startsWith("<![CDATA[") && value.endsWith("]]>")
    ? value.slice(9, -3) : decode(value);
}

function bodyText(html) {
  const article = html.split(/<h[23]\b[^>]*>\s*(?:관련\s*포스트|함께\s*보면\s*좋은\s*글|추천\s*포스트)/i, 1)[0];
  return decode(article.replace(/<!--[\s\S]*?-->|<blockquote\b[^>]*>[\s\S]*?<\/blockquote>|<[^>]*>/gi, " "))
    .normalize("NFKC").toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
}

function grams(text) {
  const result = new Set();
  for (let index = 0; index + 5 <= text.length; index++) result.add(text.slice(index, index + 5));
  return result;
}

function similarity(original, text) {
  const other = grams(text);
  let shared = 0;
  for (const part of other) if (original.has(part)) shared++;
  return original.size && other.size ? 2 * shared / (original.size + other.size) : 0;
}

export async function matchPost(post, xml) {
  const id = await draftId(post);
  const original = grams(bodyText(post.content));
  const candidates = [];
  const seen = new Set();
  for (const [, item] of xml.matchAll(/<item\b[^>]*>([\s\S]*?)<\/item>/gi)) {
    const link = field(item, "link");
    if (!link.startsWith(BLOG + "/") || seen.has(link)) continue;
    const url = new URL(link);
    if (url.origin !== BLOG || !/^\/(?:entry\/[^/]+|\d+)\/?$/.test(url.pathname)) continue;
    const title = decode(field(item, "title")).trim();
    const published = Date.parse(field(item, "pubDate"));
    if (!title || !Number.isFinite(published)) continue;
    const kst = new Date(published + 9 * 3600000).toISOString();
    const day = kst.slice(0, 10);
    const mode = Number(kst.slice(11, 13)) < 15 ? "morning" : "evening";
    const html = field(item, "description");
    const markers = [...html.matchAll(MARKER)].map(match => match[1].toLowerCase());
    if (markers.some(marker => marker !== id)) continue;
    const exact = markers.includes(id);
    if (!exact && Math.abs(Date.parse(day) - Date.parse(post.post_date)) > DAY) continue;
    seen.add(link);
    const text = bodyText(html);
    const score = similarity(original, text);
    candidates.push({
      title, link, published: kst.slice(0, 16).replace("T", " "), score, exact,
      sameSlot: day === post.post_date && mode === post.mode,
      substantial: original.size >= 150 && text.length >= 200,
      key: await fingerprint([id, link, title, published, html]),
    });
  }
  candidates.sort((a, b) => Number(b.exact) - Number(a.exact) || b.score - a.score);
  const [best, next] = candidates;
  if (best?.exact && !next?.exact) return { selected: best, method: "id" };
  if (best?.exact) return { candidates: candidates.filter(item => item.exact) };
  // Similarity alone is insufficient for short, off-slot or near-tied articles.
  if (best && best.sameSlot && best.substantial &&
      best.score >= 0.80 && best.score - (next?.score || 0) >= 0.12) {
    return { selected: best, method: "body" };
  }
  return { candidates };
}

export class PublishedFeedError extends InputError {
  constructor(code, message, status = 502) { super(message, status); this.code = code; }
}

// Only the existing Tistory RSS endpoint (including a canonical trailing slash)
// may be followed; never forward to a different origin or arbitrary path.
const RSS_PATHS = new Set(["/rss", "/rss/"]);
const RSS_REDIRECTS = new Set([301, 302, 303, 307, 308]);
const RSS_LIMIT = 4 * 1024 * 1024;
const MAX_REDIRECTS = 2;

function rssRedirect(location, current) {
  if (!location || location.length > 4096) return null;
  try {
    const url = new URL(location, current);
    return url.origin === BLOG && !url.username && !url.password && !url.port &&
      !url.search && !url.hash && RSS_PATHS.has(url.pathname) ? url.href : null;
  } catch { return null; }
}

function rssConnectionError(signal) {
  return signal.aborted
    ? new PublishedFeedError("RSS_TIMEOUT", "티스토리 RSS 조회 시간이 초과되었습니다. 잠시 후 RSS 반영 여부를 확인하세요.", 504)
    : new PublishedFeedError("RSS_CONNECTION", "티스토리 RSS에 연결하지 못했습니다. 티스토리 공개 발행 및 연결 상태를 확인하세요.");
}

export async function findPublishedPost(post) {
  const signal = AbortSignal.timeout(10000); // one total deadline for the whole fetch chain
  let current = BLOG + "/rss";
  const seen = new Set([current]);
  for (let hop = 0; hop <= MAX_REDIRECTS; hop++) {
    let feed;
    try {
      feed = await fetch(current, {
        // Tistory serves text/xml and returns 406 if the Accept list excludes it.
        headers: { Accept: "application/rss+xml, application/xml, text/xml" },
        signal, redirect: "manual",
      });
    } catch { throw rssConnectionError(signal); }

    if (feed.status >= 300 && feed.status < 400) {
      if (feed.body) void feed.body.cancel().catch(() => {});
      const next = RSS_REDIRECTS.has(feed.status) ? rssRedirect(feed.headers.get("location"), current) : null;
      if (!next || seen.has(next) || hop === MAX_REDIRECTS)
        throw new PublishedFeedError("RSS_REDIRECT_BLOCKED", "티스토리 RSS 주소 이동이 보안 정책에 의해 차단되었습니다. 관리자 확인이 필요합니다.");
      seen.add(next);
      current = next;
      continue;
    }
    if (!feed.ok) {
      if (feed.body) void feed.body.cancel().catch(() => {});
      throw new PublishedFeedError("RSS_HTTP", `티스토리 RSS 조회 실패 (HTTP ${feed.status}). 공개 발행 및 RSS 상태를 확인하세요.`);
    }
    let bytes;
    try {
      const length = feed.headers.get("content-length");
      if (length && Number(length) > RSS_LIMIT) {
        if (feed.body) void feed.body.cancel().catch(() => {});
        throw new InputError("RSS size limit", 413);
      }
      bytes = await readBounded(feed.body, RSS_LIMIT);
    } catch (err) {
      if (err instanceof InputError && err.status === 413)
        throw new PublishedFeedError("RSS_TOO_LARGE", "티스토리 RSS 응답이 허용 크기(4MiB)를 초과했습니다. 관리자 확인이 필요합니다.");
      throw rssConnectionError(signal);
    }
    return matchPost(post, new TextDecoder().decode(bytes));
  }
  throw new PublishedFeedError("RSS_REDIRECT_BLOCKED", "티스토리 RSS 주소 이동이 보안 정책에 의해 차단되었습니다.");
}
