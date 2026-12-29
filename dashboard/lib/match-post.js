import { readBounded } from "./security.js";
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

export async function findPublishedPost(post) {
  const feed = await fetch(BLOG + "/rss", {
    // Tistory serves text/xml and returns 406 if the Accept list excludes it.
    headers: { Accept: "application/rss+xml, application/xml, text/xml" },
    signal: AbortSignal.timeout(10000),
    redirect: "error",
  });
  if (!feed.ok) throw new Error("티스토리 RSS 조회 실패 (HTTP " + feed.status + ")");
  return matchPost(post, new TextDecoder().decode(await readBounded(feed.body, 4 * 1024 * 1024)));
}
