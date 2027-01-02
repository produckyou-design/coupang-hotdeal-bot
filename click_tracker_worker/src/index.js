import { handleTelegramUpdate, parseAdminChatId, tgApi } from "./telegram_bot.js";
import { topicFor } from "./deal_topics.js";
import {
  prepareCategoryDeliveryStatements,
  drainCategoryDeliveries,
  claimReadyFoodDigests,
  ackFoodDigestDelivery,
} from "./category_alerts.js";
import {
  queryActiveChannelDeals,
  syncLiveDealsBoard,
  buildLiveBoardPayload,
  isOfficialTossUrl,
  OFFICIAL_DISCLOSURE,
  TOSS_OFFICIAL_DISCLOSURE,
} from "./live_deals.js";
import {
  acquireSearchBudget,
  completeSearchBudget,
  readSearchBudgetStatus,
} from "./search_budget.js";

const ALLOWED_HOSTS = new Set([
  "link.coupang.com",
  "www.coupang.com",
  "m.coupang.com",
  "coupang.com",
  "coupa.ng",
]);

const BOT_UA_RE =
  /telegrambot|twitterbot|facebookexternalhit|slackbot|discordbot|whatsapp|kakaotalk-scrap|googlebot|bingbot|yeti|daum|curl\/|python-requests|headlesschrome|bot|crawler|spider|preview|uptime|monitor|^mozilla\/5\.0\s*\(compatible\)$/i;

const MOBILE_UA_RE = /android|iphone|ipad|ipod|mobile/i;
const CODE_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";
const CHAT_ID_RE = /^-?\d{3,20}$/;
const MAX_KEYWORDS_PER_USER = 10;
const MEMBER_MILESTONES = [50, 100, 150, 200, 300, 500, 750, 1000, 1500, 2000, 3000, 5000, 10000];
const SOURCE_KR_MAP = {
  jirum: "지름알림",
  dealbago: "딜바고",
  dealbago_comm: "딜바고(커뮤니티)",
  whatdeal: "왓딜",
  ohmyget: "오마이겟",
  ohmyget_rss: "오마이겟(RSS)",
  hotdealmoeum: "핫딜모음",
  city: "씨티",
  eomisae: "어미새",
  coupang_pl: "쿠팡PB(관측)",
  dealspot: "딜스팟",
  lowchart: "로우차트 가격급락",
  arca: "아카라이브",
  ppomppu: "뽐뿌",
  ruliweb: "루리웹",
  dealbada: "딜바다",
  fmkorea: "에펨코리아",
  etoland: "이토랜드",
  dogdrip: "개드립",
  geniealert: "지니알림",
  toss_etoland: "토스(이토랜드)",
  toss_dogdrip: "토스(개드립)",
  toss_hotdealmoeum: "토스(핫딜모음)",
  coolenjoy: "쿨엔조이",
  clien: "클리앙",
  goldbox: "골드박스",
  goldbox_auto: "골드박스(자체)",
  rank_surge: "랭킹급등(자체)",
  unit_anomaly: "단가초저가(자체)",
  catbest_shadow: "카테고리베스트(관측)",
  coupang_reco: "추천상품(관측)",
  it_seed_shadow: "전분야 시드(관측)",
  direct_tracker: "쿠팡직접추적",
};

function publicCorsHeaders(cacheControl = "public, max-age=120") {
  return {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Cache-Control": cacheControl,
  };
}

function publicJsonResponse(payload, status = 200, cacheControl = "public, max-age=120") {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      "Content-Type": "application/json;charset=UTF-8",
      ...publicCorsHeaders(cacheControl),
    },
  });
}

const SYMMETRIC_ALIAS_GROUPS = [
  ["에어팟", "airpods", "airpod"],
  ["아이폰", "iphone"],
  ["아이패드", "ipad"],
  ["맥북", "macbook"],
  ["애플워치", "applewatch"],
  ["갤럭시", "galaxy"],
  ["버즈", "buds"],
  ["소니", "sony"],
  ["다이슨", "dyson"],
  ["로지텍", "logitech"],
  ["닌텐도", "nintendo"],
  ["플스", "플레이스테이션", "ps5", "playstation"],
  ["코카콜라", "cocacola"],
  ["펩시", "pepsi"],
  ["스타벅스", "starbucks"],
  ["네스프레소", "nespresso"],
  ["나이키", "nike"],
  ["아디다스", "adidas"],
  ["뉴발란스", "newbalance"],
  ["필립스", "philips"],
  ["브라운", "braun"],
  ["레고", "lego"],
  ["샤오미", "xiaomi"],
  ["앤커", "anker"],
];

const ONE_WAY_CATEGORY_EXPANSIONS = {
  생수: ["삼다수", "백산수", "아이시스", "탐사수", "몽베스트", "스파클", "평창수", "에비앙", "동원샘물"],
  즉석밥: ["햇반", "오뚜기밥", "비비고밥"],
  물티슈: ["베베숲", "브라운물티슈", "페넬로페", "순둥이", "도담이", "탐사물티슈"],
  기저귀: ["하기스", "팸퍼스", "마미포코", "보솜이"],
  화장지: ["휴지", "롤휴지", "두루마리", "크리넥스", "깨끗한나라", "잘풀리는집", "코디"],
  휴지: ["화장지", "롤휴지", "두루마리", "크리넥스", "깨끗한나라", "잘풀리는집", "코디"],
  제로콜라: ["코카콜라제로", "펩시제로"],
  프로틴: ["단백질", "셀렉스", "마이프로틴", "신타6", "옵티멈"],
  단백질: ["프로틴", "셀렉스", "마이프로틴", "신타6", "옵티멈"],
};

const TOKEN_VARIANT_MAP = (() => {
  const map = new Map();
  for (const group of SYMMETRIC_ALIAS_GROUPS) {
    const norms = group.map((g) => normalizeAlertKeyword(g)).filter(Boolean);
    for (const k of norms) {
      map.set(k, Array.from(new Set([...(map.get(k) || [k]), ...norms])));
    }
  }
  for (const [key, extras] of Object.entries(ONE_WAY_CATEGORY_EXPANSIONS)) {
    const kNorm = normalizeAlertKeyword(key);
    const eNorms = extras.map((g) => normalizeAlertKeyword(g)).filter(Boolean);
    map.set(kNorm, Array.from(new Set([...(map.get(kNorm) || [kNorm]), ...eNorms])));
  }
  return map;
})();

export function normalizeAlertKeyword(raw) {
  return String(raw || "").trim().replace(/\s+/g, "").toLowerCase();
}

function sanitizeExcludeTerms(raw) {
  const parts = Array.isArray(raw) ? raw : String(raw || "").split(",");
  const seen = new Set();
  const clean = [];
  for (const p of parts) {
    const t = String(p || "").trim().replace(/^-+/, "").replace(/\s+/g, " ");
    const n = normalizeAlertKeyword(t);
    if (!n || seen.has(n)) continue;
    seen.add(n);
    clean.push(t.slice(0, 20));
    if (clean.length >= 8) break;
  }
  return clean.join(", ").slice(0, 120);
}

function parseShippingFeeFromLabel(label) {
  const s = String(label || "").trim();
  if (!s || /무료|무배|와우/.test(s)) return 0;
  const m = /([\d,]+)\s*원/.exec(s);
  if (!m) return 0;
  const fee = Number.parseInt(m[1].replaceAll(",", ""), 10) || 0;
  return fee > 0 && fee < 100000 ? fee : 0;
}

export function matchLinkAgainstRule(linkRow, rule) {
  if (Number(rule?.paused || 0) === 1) return false;
  const titleNorm = normalizeAlertKeyword(linkRow?.title || "");
  const pidNorm = String(linkRow?.product_id || "").trim().toLowerCase();
  const optNorm = normalizeAlertKeyword(linkRow?.option_key || "");
  const rawKw = String(rule?.keyword || "").trim();
  const kwNorm = normalizeAlertKeyword(rule?.keyword_norm || rawKw);
  if (!kwNorm) return false;

  if (kwNorm.startsWith("opt:")) {
    const targetOpt = kwNorm.slice(4).trim();
    if (!optNorm || !targetOpt || optNorm !== targetOpt) return false;
  } else if (kwNorm.startsWith("pid:")) {
    const targetPid = kwNorm.slice(4).trim();
    if (!pidNorm || !targetPid || pidNorm !== targetPid) return false;
  } else {
    if (!titleNorm) return false;
    const tokens = (rawKw ? rawKw.split(/\s+/) : [String(rule?.keyword_norm || "")])
      .map((t) => normalizeAlertKeyword(t))
      .filter(Boolean);
    if (tokens.length === 0) return false;

    for (const tok of tokens) {
      const variants = TOKEN_VARIANT_MAP.get(tok) || [tok];
      if (!variants.some((v) => titleNorm.includes(v))) {
        return false;
      }
    }

    const exclRaw = String(rule?.exclude_terms || "");
    if (exclRaw) {
      const exclList = exclRaw.split(",").map((x) => normalizeAlertKeyword(x)).filter(Boolean);
      for (const ex of exclList) {
        if (titleNorm.includes(ex)) return false;
      }
    }
  }

  const maxPrice = Number(rule?.max_price || 0);
  const salePrice = Number(linkRow?.sale_price || 0);
  const effPrice = salePrice > 0 ? salePrice + parseShippingFeeFromLabel(linkRow?.shipping_label) : 0;
  if (maxPrice > 0 && (effPrice <= 0 || effPrice > maxPrice)) {
    return false;
  }

  const minDisc = Number(rule?.min_discount || 0);
  const discRate = Number(linkRow?.discount_rate || 0);
  if (minDisc > 0 && discRate < minDisc) {
    return false;
  }

  return true;
}

function jsonResponse(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      "Content-Type": "application/json;charset=UTF-8",
      "Cache-Control": "no-store",
    },
  });
}

function constantTimeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < a.length; i += 1) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return diff === 0;
}

function isAuthorized(request, env) {
  const expected = String((env && env.CLICK_TRACKER_API_KEY) || "").trim();
  if (!expected) {
    return false;
  }
  const authHeader = request.headers.get("Authorization") || "";
  if (!authHeader.startsWith("Bearer ")) {
    return false;
  }
  const provided = authHeader.slice(7).trim();
  return constantTimeEqual(provided, expected);
}

export function isAllowedCoupangUrl(rawUrl) {
  try {
    const parsed = new URL(String(rawUrl || "").trim());
    if (parsed.protocol !== "https:") {
      return false;
    }
    return ALLOWED_HOSTS.has(parsed.hostname.toLowerCase());
  } catch {
    return false;
  }
}

export function isBotRequest(request) {
  if (!request) {
    return true;
  }
  if (String(request.method || "").toUpperCase() === "HEAD") {
    return true;
  }
  const purpose = `${request.headers.get("purpose") || ""} ${request.headers.get("sec-purpose") || ""}`.toLowerCase();
  if (purpose.includes("prefetch")) {
    return true;
  }
  const ua = (request.headers.get("user-agent") || "").trim();
  if (!ua) {
    return true;
  }
  return BOT_UA_RE.test(ua);
}

export function toKstParts(dateInput = new Date()) {
  const kstMs = dateInput.getTime() + 9 * 3600 * 1000;
  const kst = new Date(kstMs);
  const year = kst.getUTCFullYear();
  const month = String(kst.getUTCMonth() + 1).padStart(2, "0");
  const day = String(kst.getUTCDate()).padStart(2, "0");
  return {
    kstDate: `${year}-${month}-${day}`,
    kstHour: kst.getUTCHours(),
  };
}

function generateCode(length = 8) {
  const bytes = new Uint8Array(length);
  crypto.getRandomValues(bytes);
  let out = "";
  for (let i = 0; i < length; i += 1) {
    out += CODE_ALPHABET[bytes[i] % CODE_ALPHABET.length];
  }
  return out;
}

function clampInt(raw, fallback, minVal, maxVal) {
  const parsed = Number.parseInt(String(raw ?? ""), 10);
  if (Number.isNaN(parsed)) {
    return fallback;
  }
  return Math.max(minVal, Math.min(maxVal, parsed));
}

async function handleCreateLink(request, env, origin) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }

  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }

  const targetUrl = String(body?.target_url || "").trim();
  if (!isAllowedCoupangUrl(targetUrl)) {
    return jsonResponse({ ok: false, error: "invalid_target_url" }, 400);
  }

  const dealId = String(body?.deal_id || "").trim().slice(0, 120);
  const productId = String(body?.product_id || "").trim().slice(0, 64);
  const source = String(body?.source || "").trim().slice(0, 32);
  const track = String(body?.track || "A").trim().slice(0, 8) || "A";
  const title = String(body?.title || "").trim().slice(0, 200);
  const salePrice = Math.max(0, Number.parseInt(String(body?.sale_price ?? 0), 10) || 0);
  const discountRate = Math.max(0, Number.parseInt(String(body?.discount_rate ?? 0), 10) || 0);
  const unitInfo = String(body?.unit_info || "").trim().slice(0, 64);
  const shippingLabel = String(body?.shipping_label || "").trim().slice(0, 48);
  const optionKey = String(body?.option_key || "").trim().slice(0, 120);

  if (dealId) {
    const existing = await env.DB.prepare(
      "SELECT code FROM links WHERE deal_id = ? AND target_url = ? LIMIT 1"
    )
      .bind(dealId, targetUrl)
      .first();
    if (existing && existing.code) {
      if (unitInfo || shippingLabel || optionKey) {
        await env.DB.prepare(
          `UPDATE links
           SET unit_info = CASE WHEN ? != '' THEN ? ELSE COALESCE(unit_info, '') END,
               shipping_label = CASE WHEN ? != '' THEN ? ELSE COALESCE(shipping_label, '') END,
               option_key = CASE WHEN ? != '' THEN ? ELSE COALESCE(option_key, '') END
           WHERE code = ?`
        )
          .bind(unitInfo, unitInfo, shippingLabel, shippingLabel, optionKey, optionKey, existing.code)
          .run()
          .catch(() => {});
      }
      return jsonResponse({
        ok: true,
        code: existing.code,
        short_url: `${origin}/r/${existing.code}`,
        target_url: targetUrl,
      });
    }
  }

  const createdAt = new Date().toISOString();
  let code = "";
  for (let attempt = 0; attempt < 5; attempt += 1) {
    const candidate = generateCode(8);
    try {
      await env.DB.prepare(
        `INSERT INTO links (
          code, target_url, deal_id, product_id, source, track,
          title, sale_price, discount_rate, unit_info, shipping_label, option_key, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
      )
        .bind(
          candidate,
          targetUrl,
          dealId,
          productId,
          source,
          track,
          title,
          salePrice,
          discountRate,
          unitInfo,
          shippingLabel,
          optionKey,
          createdAt
        )
        .run();
      code = candidate;
      break;
    } catch {
      // Retry on rare 8-char collision
    }
  }

  if (!code) {
    return jsonResponse({ ok: false, error: "code_generation_failed" }, 500);
  }

  return jsonResponse({
    ok: true,
    code,
    short_url: `${origin}/r/${code}`,
    target_url: targetUrl,
  });
}

async function handleRedirect(request, env, ctx, code) {
  if (!code || code.length > 32) {
    return jsonResponse({ ok: false, error: "not_found" }, 404);
  }

  const row = await env.DB.prepare("SELECT target_url FROM links WHERE code = ? LIMIT 1")
    .bind(code)
    .first();
  if (!row || !row.target_url) {
    return jsonResponse({ ok: false, error: "not_found" }, 404);
  }

  if (!isAllowedCoupangUrl(row.target_url)) {
    return jsonResponse({ ok: false, error: "invalid_target" }, 400);
  }

  if (!isBotRequest(request)) {
    const now = new Date();
    const { kstDate, kstHour } = toKstParts(now);
    const ua = (request.headers.get("user-agent") || "").trim();
    const isMobile = MOBILE_UA_RE.test(ua) ? 1 : 0;
    const country = String(request.cf?.country || "").slice(0, 8);
    const uaShort = ua.slice(0, 80);

    const writePromise = env.DB.prepare(
      `INSERT INTO clicks (code, clicked_at, kst_date, kst_hour, is_mobile, country, ua_short)
       VALUES (?, ?, ?, ?, ?, ?, ?)`
    )
      .bind(code, now.toISOString(), kstDate, kstHour, isMobile, country, uaShort)
      .run()
      .catch(() => {});

    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(writePromise);
    } else {
      await writePromise;
    }
  }

  return new Response(null, {
    status: 302,
    headers: {
      Location: row.target_url,
      "Cache-Control": "no-store, no-cache, must-revalidate",
    },
  });
}

async function queryClickStats(env, origin, days = 7, limit = 10) {
  const now = new Date();
  const todayKst = toKstParts(now).kstDate;
  const startKst = toKstParts(new Date(now.getTime() - (days - 1) * 86400 * 1000)).kstDate;

  const todaySummary = await env.DB.prepare(
    "SELECT COUNT(*) AS clicks, COUNT(DISTINCT code) AS unique_links FROM clicks WHERE kst_date = ?"
  )
    .bind(todayKst)
    .first();

  const periodClicksRow = await env.DB.prepare(
    "SELECT COUNT(*) AS clicks FROM clicks WHERE kst_date >= ?"
  )
    .bind(startKst)
    .first();

  const totalLinksRow = await env.DB.prepare("SELECT COUNT(*) AS total_links FROM links").first();

  const byDateRes = await env.DB.prepare(
    "SELECT kst_date AS date, COUNT(*) AS clicks FROM clicks WHERE kst_date >= ? GROUP BY kst_date ORDER BY kst_date DESC"
  )
    .bind(startKst)
    .all();

  const bySourceTodayRes = await env.DB.prepare(
    `SELECT COALESCE(NULLIF(l.source, ''), 'unknown') AS source, COUNT(*) AS clicks
     FROM clicks c JOIN links l ON c.code = l.code
     WHERE c.kst_date = ?
     GROUP BY COALESCE(NULLIF(l.source, ''), 'unknown')
     ORDER BY clicks DESC`
  )
    .bind(todayKst)
    .all();

  const bySourcePeriodRes = await env.DB.prepare(
    `SELECT COALESCE(NULLIF(l.source, ''), 'unknown') AS source, COUNT(*) AS clicks
     FROM clicks c JOIN links l ON c.code = l.code
     WHERE c.kst_date >= ?
     GROUP BY COALESCE(NULLIF(l.source, ''), 'unknown')
     ORDER BY clicks DESC`
  )
    .bind(startKst)
    .all();

  const topTodayRes = await env.DB.prepare(
    `SELECT l.code, l.deal_id, l.product_id, l.title, l.source, l.sale_price, l.discount_rate, COUNT(*) AS clicks
     FROM clicks c JOIN links l ON c.code = l.code
     WHERE c.kst_date = ?
     GROUP BY l.code, l.deal_id, l.product_id, l.title, l.source, l.sale_price, l.discount_rate
     ORDER BY clicks DESC, MAX(c.id) DESC
     LIMIT ?`
  )
    .bind(todayKst, limit)
    .all();

  const topPeriodRes = await env.DB.prepare(
    `SELECT l.code, l.deal_id, l.product_id, l.title, l.source, l.sale_price, l.discount_rate, COUNT(*) AS clicks
     FROM clicks c JOIN links l ON c.code = l.code
     WHERE c.kst_date >= ?
     GROUP BY l.code, l.deal_id, l.product_id, l.title, l.source, l.sale_price, l.discount_rate
     ORDER BY clicks DESC, MAX(c.id) DESC
     LIMIT ?`
  )
    .bind(startKst, limit)
    .all();

  const recentRes = await env.DB.prepare(
    `SELECT c.clicked_at, l.code, l.title, l.source, l.sale_price, l.discount_rate, c.is_mobile
     FROM clicks c JOIN links l ON c.code = l.code
     ORDER BY c.id DESC
     LIMIT 10`
  ).all();

  const closedDealIds = await getClosedDealIdsArray(env, 2);
  const attachShortUrl = (rows) =>
    (rows || []).map((r) => ({ ...r, short_url: r.code ? `${origin}/r/${r.code}` : "" }));

  return {
    ok: true,
    today_kst: todayKst,
    start_kst: startKst,
    days,
    today: {
      clicks: Number(todaySummary?.clicks || 0),
      unique_links: Number(todaySummary?.unique_links || 0),
    },
    period_total: {
      clicks: Number(periodClicksRow?.clicks || 0),
      total_links: Number(totalLinksRow?.total_links || 0),
    },
    by_date: byDateRes?.results || [],
    by_source_today: bySourceTodayRes?.results || [],
    by_source_period: bySourcePeriodRes?.results || [],
    top_today: attachShortUrl(topTodayRes?.results),
    top_period: attachShortUrl(topPeriodRes?.results),
    recent: recentRes?.results || [],
    closed_deal_ids: closedDealIds,
  };
}

async function handleStats(request, env, url) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const days = clampInt(url.searchParams.get("days"), 7, 1, 30);
  const limit = clampInt(url.searchParams.get("limit"), 10, 1, 30);
  const stats = await queryClickStats(env, url.origin, days, limit);
  return jsonResponse(stats);
}

async function readUserPrefs(env, chatId) {
  const row = await env.DB.prepare(
    "SELECT paused, quiet_night FROM alert_prefs WHERE chat_id = ? LIMIT 1"
  )
    .bind(chatId)
    .first();
  return {
    paused: Number(row?.paused ?? 0) === 1 ? 1 : 0,
    quiet_night: row ? (Number(row.quiet_night ?? 1) === 1 ? 1 : 0) : 1,
  };
}

async function findRecentMatches(env, origin, rules, days = 14, limit = 5) {
  if (!Array.isArray(rules) || rules.length === 0) return [];
  const startIso = new Date(Date.now() - days * 86400 * 1000).toISOString();
  const [res, closedDealIds] = await Promise.all([
    env.DB.prepare(
      `SELECT code, product_id, title, source, sale_price, discount_rate,
              COALESCE(deal_id, '') AS deal_id,
              COALESCE(unit_info, '') AS unit_info,
              COALESCE(target_url, '') AS target_url,
              COALESCE(shipping_label, '') AS shipping_label,
              COALESCE(option_key, '') AS option_key,
              created_at
       FROM links
       WHERE created_at >= ? AND title != '' AND COALESCE(source, '') != 'user_watch_diag'
       ORDER BY created_at DESC
       LIMIT 150`
    )
      .bind(startIso)
      .all(),
    getClosedDealIdsArray(env, Math.min(days, 14)),
  ]);
  const closedSet = new Set(closedDealIds);
  const rows = res?.results || [];
  const out = [];
  const seenCodes = new Set();
  const seenProductIds = new Set();
  for (const row of rows) {
    if (!row?.code || seenCodes.has(row.code)) continue;
    const dealId = String(row.deal_id || "").trim();
    if (dealId && closedSet.has(dealId)) continue;
    const productId = String(row.product_id || "").trim();
    if (productId && seenProductIds.has(productId)) continue;
    const matchedKws = [];
    for (const rule of rules) {
      if (matchLinkAgainstRule(row, rule)) {
        const kn = normalizeKeywordSafe(rule.keyword_norm || rule.keyword);
        let kwLabel = String(rule.keyword || "").trim();
        if (kn.startsWith("opt:")) {
          const mPid = /^opt:pid:([^:]+)/.exec(kn);
          kwLabel = mPid ? `구성가격하락(#${mPid[1]})` : "구성가격하락";
        } else if (kn.startsWith("pid:")) {
          kwLabel = `상품가격하락(#${kn.slice(4)})`;
        }
        if (kwLabel && !matchedKws.includes(kwLabel)) matchedKws.push(kwLabel);
      }
    }
    if (matchedKws.length > 0) {
      seenCodes.add(row.code);
      if (productId) seenProductIds.add(productId);
      out.push({
        code: row.code,
        short_url: `${origin}/r/${row.code}`,
        target_url: String(row.target_url || "").trim(),
        title: row.title || "",
        source: row.source || "",
        sale_price: Number(row.sale_price || 0),
        discount_rate: Number(row.discount_rate || 0),
        shipping_label: String(row.shipping_label || "").trim(),
        unit_info: String(row.unit_info || "").trim(),
        created_at: row.created_at || "",
        matched_keywords: matchedKws,
      });
      if (out.length >= limit) break;
    }
  }
  return out;
}

function normalizeKeywordSafe(raw) {
  return normalizeAlertKeyword(raw);
}

async function listUserAlerts(env, chatId) {
  const res = await env.DB.prepare(
    `SELECT a.id, a.chat_id, a.keyword, a.keyword_norm,
            COALESCE(a.max_price, 0) AS max_price,
            COALESCE(a.min_discount, 0) AS min_discount,
            COALESCE(a.exclude_terms, '') AS exclude_terms,
            COALESCE(a.hit_count, 0) AS hit_count,
            COALESCE(a.last_notified_at, '') AS last_notified_at,
            a.created_at,
            COALESCE(p.paused, 0) AS paused,
            COALESCE(p.quiet_night, 1) AS quiet_night
     FROM keyword_alerts a
     LEFT JOIN alert_prefs p ON p.chat_id = a.chat_id
     WHERE a.chat_id = ?
     ORDER BY a.id ASC
     LIMIT ?`
  )
    .bind(chatId, MAX_KEYWORDS_PER_USER)
    .all();
  const prefs = await readUserPrefs(env, chatId);
  return { alerts: res?.results || [], prefs };
}

async function handleGetAlerts(request, env, url) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const chatId = String(url.searchParams.get("chat_id") || "").trim();
  if (chatId) {
    if (!CHAT_ID_RE.test(chatId)) {
      return jsonResponse({ ok: false, error: "invalid_chat_id" }, 400);
    }
    const data = await listUserAlerts(env, chatId);
    return jsonResponse({ ok: true, alerts: data.alerts, prefs: data.prefs });
  }
  const res = await env.DB.prepare(
    `SELECT a.id, a.chat_id, a.keyword, a.keyword_norm,
            COALESCE(a.max_price, 0) AS max_price,
            COALESCE(a.min_discount, 0) AS min_discount,
            COALESCE(a.exclude_terms, '') AS exclude_terms,
            COALESCE(a.hit_count, 0) AS hit_count,
            COALESCE(a.last_notified_at, '') AS last_notified_at,
            a.created_at,
            COALESCE(p.paused, 0) AS paused,
            COALESCE(p.quiet_night, 1) AS quiet_night
     FROM keyword_alerts a
     LEFT JOIN alert_prefs p ON p.chat_id = a.chat_id
     ORDER BY a.id ASC
     LIMIT 2000`
  ).all();
  return jsonResponse({ ok: true, alerts: res?.results || [] });
}

async function createOrUpdateAlert(env, origin, chatId, rawKeyword, rawMaxPrice = 0, rawMinDiscount = 0, rawExcludeTerms = "") {
  const keyword = String(rawKeyword || "").trim().replace(/\s+/g, " ");
  const keywordNorm = normalizeAlertKeyword(keyword);
  const isScopedRule = keywordNorm.startsWith("opt:") || keywordNorm.startsWith("pid:");
  if (keyword.length < 2 || keyword.length > (isScopedRule ? 120 : 24) || keywordNorm.length < 2) {
    return { ok: false, error: "invalid_keyword" };
  }

  const maxPrice = clampInt(rawMaxPrice, 0, 0, 100000000);
  const minDiscount = clampInt(rawMinDiscount, 0, 0, 95);
  const excludeTerms = sanitizeExcludeTerms(rawExcludeTerms || "");

  const existing = await env.DB.prepare(
    `SELECT id, keyword, COALESCE(max_price, 0) AS max_price,
            COALESCE(min_discount, 0) AS min_discount,
            COALESCE(exclude_terms, '') AS exclude_terms
     FROM keyword_alerts WHERE chat_id = ? AND keyword_norm = ? LIMIT 1`
  )
    .bind(chatId, keywordNorm)
    .first();

  if (existing && existing.keyword) {
    const changed =
      Number(existing.max_price || 0) !== maxPrice ||
      Number(existing.min_discount || 0) !== minDiscount ||
      String(existing.exclude_terms || "") !== excludeTerms ||
      String(existing.keyword || "") !== keyword;
    if (changed) {
      await env.DB.prepare(
        `UPDATE keyword_alerts
         SET keyword = ?, max_price = ?, min_discount = ?, exclude_terms = ?
         WHERE chat_id = ? AND keyword_norm = ?`
      )
        .bind(keyword, maxPrice, minDiscount, excludeTerms, chatId, keywordNorm)
        .run();
    }
    const cntRow = await env.DB.prepare(
      "SELECT COUNT(*) AS cnt FROM keyword_alerts WHERE chat_id = ?"
    )
      .bind(chatId)
      .first();
    const ruleObj = {
      keyword,
      keyword_norm: keywordNorm,
      max_price: maxPrice,
      min_discount: minDiscount,
      exclude_terms: excludeTerms,
      paused: 0,
    };
    const recentMatches = changed ? await findRecentMatches(env, origin, [ruleObj], 14, 3) : [];
    return {
      ok: true,
      id: Number(existing.id || 0),
      keyword: changed ? keyword : existing.keyword,
      keyword_norm: keywordNorm,
      max_price: maxPrice,
      min_discount: minDiscount,
      exclude_terms: excludeTerms,
      count: Number(cntRow?.cnt || 1),
      already_exists: true,
      updated: changed,
      recent_matches: recentMatches,
    };
  }

  const cntRow = await env.DB.prepare(
    "SELECT COUNT(*) AS cnt FROM keyword_alerts WHERE chat_id = ?"
  )
    .bind(chatId)
    .first();
  const currentCnt = Number(cntRow?.cnt || 0);
  if (currentCnt >= MAX_KEYWORDS_PER_USER) {
    return { ok: false, error: "limit_exceeded", max_keywords: MAX_KEYWORDS_PER_USER };
  }

  const createdAt = new Date().toISOString();
  const insRes = await env.DB.prepare(
    `INSERT OR IGNORE INTO keyword_alerts
      (chat_id, keyword, keyword_norm, max_price, min_discount, exclude_terms, hit_count, last_notified_at, created_at)
     VALUES (?, ?, ?, ?, ?, ?, 0, '', ?)`
  )
    .bind(chatId, keyword, keywordNorm, maxPrice, minDiscount, excludeTerms, createdAt)
    .run();

  const recentMatches = await findRecentMatches(
    env,
    origin,
    [
      {
        keyword,
        keyword_norm: keywordNorm,
        max_price: maxPrice,
        min_discount: minDiscount,
        exclude_terms: excludeTerms,
        paused: 0,
      },
    ],
    14,
    3
  );

  return {
    ok: true,
    id: Number(insRes?.meta?.last_row_id || 0),
    keyword,
    keyword_norm: keywordNorm,
    max_price: maxPrice,
    min_discount: minDiscount,
    exclude_terms: excludeTerms,
    count: currentCnt + 1,
    already_exists: false,
    updated: false,
    recent_matches: recentMatches,
  };
}

async function handleCreateAlert(request, env, origin) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  const chatId = String(body?.chat_id ?? "").trim();
  if (!CHAT_ID_RE.test(chatId)) {
    return jsonResponse({ ok: false, error: "invalid_chat_id" }, 400);
  }
  const result = await createOrUpdateAlert(
    env,
    origin,
    chatId,
    body?.keyword,
    body?.max_price,
    body?.min_discount,
    body?.exclude_terms
  );
  if (!result.ok) {
    return jsonResponse(result, 400);
  }
  return jsonResponse(result);
}

async function deleteUserAlert(env, chatId, { alertId = 0, keyword = "", removeAll = false, purgePrefs = false } = {}) {
  if (removeAll) {
    const info = await env.DB.prepare("DELETE FROM keyword_alerts WHERE chat_id = ?")
      .bind(chatId)
      .run();
    if (purgePrefs) {
      await env.DB.prepare("DELETE FROM alert_prefs WHERE chat_id = ?").bind(chatId).run();
    }
    return { ok: true, deleted: Number(info?.meta?.changes ?? 0) };
  }
  if (alertId > 0) {
    const info = await env.DB.prepare("DELETE FROM keyword_alerts WHERE chat_id = ? AND id = ?")
      .bind(chatId, alertId)
      .run();
    return { ok: true, deleted: Number(info?.meta?.changes ?? 0) };
  }
  const keywordNorm = normalizeAlertKeyword(keyword || "");
  if (!keywordNorm) {
    return { ok: false, error: "invalid_keyword" };
  }
  const info = await env.DB.prepare("DELETE FROM keyword_alerts WHERE chat_id = ? AND keyword_norm = ?")
    .bind(chatId, keywordNorm)
    .run();
  return { ok: true, deleted: Number(info?.meta?.changes ?? 0) };
}

async function handleDeleteAlert(request, env, url) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const chatId = String(url.searchParams.get("chat_id") || "").trim();
  if (!CHAT_ID_RE.test(chatId)) {
    return jsonResponse({ ok: false, error: "invalid_chat_id" }, 400);
  }
  const delAll = url.searchParams.get("all") === "1";
  if (delAll) {
    const purgePrefs = url.searchParams.get("purge_prefs") === "1";
    return jsonResponse(await deleteUserAlert(env, chatId, { removeAll: true, purgePrefs }));
  }
  const idParam = url.searchParams.get("id");
  if (idParam !== null && String(idParam).trim() !== "") {
    const alertId = clampInt(idParam, 0, 1, 2147483647);
    if (!alertId) {
      return jsonResponse({ ok: false, error: "invalid_id" }, 400);
    }
    return jsonResponse(await deleteUserAlert(env, chatId, { alertId }));
  }
  const res = await deleteUserAlert(env, chatId, { keyword: url.searchParams.get("keyword") || "" });
  if (!res.ok) return jsonResponse(res, 400);
  return jsonResponse(res);
}

async function updateUserAlertPrefs(env, chatId, { paused = undefined, quiet_night = undefined } = {}) {
  const cur = await readUserPrefs(env, chatId);
  const nextPaused = paused === undefined ? cur.paused : Number(Boolean(paused)) ? 1 : 0;
  const nextQuiet = quiet_night === undefined ? cur.quiet_night : Number(Boolean(quiet_night)) ? 1 : 0;
  const updatedAt = new Date().toISOString();

  await env.DB.prepare(
    `INSERT INTO alert_prefs (chat_id, paused, quiet_night, updated_at)
     VALUES (?, ?, ?, ?)
     ON CONFLICT(chat_id) DO UPDATE SET
       paused = excluded.paused,
       quiet_night = excluded.quiet_night,
       updated_at = excluded.updated_at`
  )
    .bind(chatId, nextPaused, nextQuiet, updatedAt)
    .run();

  return { paused: nextPaused, quiet_night: nextQuiet };
}

async function handleAlertPrefs(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  const chatId = String(body?.chat_id ?? "").trim();
  if (!CHAT_ID_RE.test(chatId)) {
    return jsonResponse({ ok: false, error: "invalid_chat_id" }, 400);
  }
  const prefs = await updateUserAlertPrefs(env, chatId, {
    paused: body?.paused,
    quiet_night: body?.quiet_night,
  });
  return jsonResponse({ ok: true, prefs });
}

async function handleAlertHits(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  const hits = Array.isArray(body?.hits) ? body.hits.slice(0, 100) : [];
  if (hits.length === 0) {
    return jsonResponse({ ok: true, updated: 0 });
  }
  const nowIso = new Date().toISOString();
  const stmts = [];
  for (const h of hits) {
    const cid = String(h?.chat_id ?? "").trim();
    const kn = normalizeAlertKeyword(h?.keyword_norm || h?.keyword || "");
    if (!CHAT_ID_RE.test(cid) || !kn) continue;
    stmts.push(
      env.DB.prepare(
        `UPDATE keyword_alerts
         SET hit_count = COALESCE(hit_count, 0) + 1, last_notified_at = ?
         WHERE chat_id = ? AND keyword_norm = ?`
      ).bind(nowIso, cid, kn)
    );
  }
  if (stmts.length > 0) {
    await env.DB.batch(stmts);
  }
  return jsonResponse({ ok: true, updated: stmts.length });
}

async function findUserRecentMatches(env, origin, chatId, days = 14, limit = 5) {
  const res = await env.DB.prepare(
    `SELECT keyword, keyword_norm,
            COALESCE(max_price, 0) AS max_price,
            COALESCE(min_discount, 0) AS min_discount,
            COALESCE(exclude_terms, '') AS exclude_terms
     FROM keyword_alerts WHERE chat_id = ? ORDER BY id ASC LIMIT ?`
  )
    .bind(chatId, MAX_KEYWORDS_PER_USER)
    .all();
  const rules = (res?.results || []).map((r) => ({ ...r, paused: 0 }));
  return findRecentMatches(env, origin, rules, days, limit);
}

async function handleRecentAlertMatches(request, env, url) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const days = clampInt(url.searchParams.get("days"), 14, 1, 30);
  const limit = clampInt(url.searchParams.get("limit"), 5, 1, 10);
  const chatId = String(url.searchParams.get("chat_id") || "").trim();

  if (chatId) {
    if (!CHAT_ID_RE.test(chatId)) {
      return jsonResponse({ ok: false, error: "invalid_chat_id" }, 400);
    }
    const matches = await findUserRecentMatches(env, url.origin, chatId, days, limit);
    return jsonResponse({ ok: true, matches });
  }

  const kw = String(url.searchParams.get("keyword") || "").trim().replace(/\s+/g, " ");
  const kn = normalizeAlertKeyword(kw);
  if (!kn) {
    return jsonResponse({ ok: false, error: "invalid_keyword" }, 400);
  }
  const rules = [
    {
      keyword: kw,
      keyword_norm: kn,
      max_price: clampInt(url.searchParams.get("max_price"), 0, 0, 100000000),
      min_discount: clampInt(url.searchParams.get("min_discount"), 0, 0, 95),
      exclude_terms: sanitizeExcludeTerms(url.searchParams.get("exclude_terms") || ""),
      paused: 0,
    },
  ];
  const matches = await findRecentMatches(env, url.origin, rules, days, limit);
  return jsonResponse({ ok: true, matches });
}

// 발송 성공은 완료 시각으로, 대기·실패는 해당 상태의 건수로 집계한다.
export function categoryDeliveryCounts(db, cutoffMs, nowMs = Date.now()) {
  // 발송 대상은 생성 후 24시간까지다. 마지막 예약 이후에도 하루 이상 지난 건은 결과를 확정할 수 없다.
  return db.prepare(`
    WITH deliveries AS (
      SELECT category,
        CASE WHEN state='sending' AND MAX(created_at, available_at) < ? THEN 'unconfirmed' ELSE state END AS report_state,
        CASE WHEN state IN ('ready','sending','cancelled') THEN created_at ELSE available_at END AS counted_at
      FROM category_deliveries
    )
    SELECT category, report_state AS state, date(counted_at / 1000, 'unixepoch', '+9 hours') AS kst_date, COUNT(*) AS cnt
    FROM deliveries WHERE counted_at >= ? GROUP BY category, report_state, kst_date
  `).bind(nowMs - 25 * 3600_000, cutoffMs).all().catch(() => ({ results: [] }));
}

function deliveryTotals(rows) {
  const totals = {sent:0, ready:0, unconfirmed:0, blocked:0, failed:0, food_shown:0, food_omitted:0, food_legacy_rows:0};
  for (const {category, state, cnt} of rows) {
    const n = Number(cnt);
    if (state === "sent" && category === "food") totals.food_legacy_rows += n;
    else if (state === "sent" || state === "food_message") totals.sent += n;
    else if (state === "ready" || state === "sending") totals.ready += n;
    else if (state === "blocked" || state === "failed" || state === "unconfirmed") totals[state] += n;
    if (state === "food_message" || state === "food_shown") totals.food_shown += n;
    if (state === "food_omitted") totals.food_omitted += n;
  }
  return totals;
}

async function queryCategoryAlertStats(env) {
  const empty = { users: 0, subs: 0, sent_7d: 0, ready_7d: 0, failed_7d: 0, top_categories: [] };
  try {
    const cutoffMs = Date.now() - 7 * 86400 * 1000;
    const [subSum, topCatRes, delivRes] = await Promise.all([
      env.DB.prepare(
        "SELECT COUNT(DISTINCT chat_id) AS users, COUNT(*) AS subs FROM category_subscriptions"
      )
        .first()
        .catch(() => null),
      env.DB.prepare(
        `SELECT category, COUNT(DISTINCT chat_id) AS users
         FROM category_subscriptions
         GROUP BY category
         ORDER BY users DESC, category ASC
         LIMIT 5`
      )
        .all()
        .catch(() => ({ results: [] })),
      categoryDeliveryCounts(env.DB, cutoffMs),
    ]);

    const totals = deliveryTotals(delivRes?.results || []);
    return {
      users: Number(subSum?.users || 0),
      subs: Number(subSum?.subs || 0),
      sent_7d: totals.sent,
      ready_7d: totals.ready,
      unconfirmed_7d: totals.unconfirmed,
      failed_7d: totals.failed + totals.blocked,
      food_shown: totals.food_shown,
      food_omitted: totals.food_omitted,
      food_legacy_rows: totals.food_legacy_rows,
      top_categories: (topCatRes?.results || []).map((r) => ({
        category: String(r?.category || "").trim(),
        users: Number(r?.users || 0),
      })),
    };
  } catch {
    return empty;
  }
}

async function queryRecentPosts(env, limit = 5) {
  const safeLimit = clampInt(limit, 5, 1, 20);
  try {
    const res = await env.DB.prepare(
      `SELECT message_id, chat_id, items_json, all_closed, posted_at
       FROM posted_messages
       ORDER BY posted_at DESC
       LIMIT ?`
    )
      .bind(safeLimit)
      .all()
      .catch(() => ({ results: [] }));
    return (res?.results || []).map((r) => {
      let items = [];
      try {
        items = JSON.parse(String(r?.items_json || "[]"));
      } catch {
        items = [];
      }
      return {
        message_id: Number(r?.message_id || 0),
        chat_id: String(r?.chat_id || "").trim(),
        all_closed: Number(r?.all_closed || 0),
        posted_at: String(r?.posted_at || "").trim(),
        items: Array.isArray(items) ? items : [],
      };
    });
  } catch {
    return [];
  }
}

async function queryAlertStats(env) {
  const [summary, pausedRow, topRes, watchMetrics, categoryStats] = await Promise.all([
    env.DB.prepare(
      `SELECT COUNT(*) AS total_keywords,
              COUNT(DISTINCT chat_id) AS total_users,
              COALESCE(SUM(hit_count), 0) AS total_hits
       FROM keyword_alerts`
    ).first(),
    env.DB.prepare(
      `SELECT COUNT(DISTINCT a.chat_id) AS paused_users
       FROM keyword_alerts a
       JOIN alert_prefs p ON p.chat_id = a.chat_id
       WHERE COALESCE(p.paused, 0) = 1`
    ).first(),
    env.DB.prepare(
      `SELECT MIN(keyword) AS keyword, keyword_norm,
              COUNT(DISTINCT chat_id) AS subscribers,
              COALESCE(SUM(hit_count), 0) AS hits
       FROM keyword_alerts
       GROUP BY keyword_norm
       ORDER BY subscribers DESC, hits DESC, MIN(id) ASC
       LIMIT 15`
    ).all(),
    readWatchMetrics(env),
    queryCategoryAlertStats(env),
  ]);

  return {
    ok: true,
    total_users: Number(summary?.total_users || 0),
    total_keywords: Number(summary?.total_keywords || 0),
    paused_users: Number(pausedRow?.paused_users || 0),
    total_hits: Number(summary?.total_hits || 0),
    top_keywords: topRes?.results || [],
    watch_metrics: watchMetrics,
    category_stats: categoryStats,
  };
}

const POSITIVE_REACTION_EMOJIS = new Set(["🔥", "👍", "❤", "❤️", "😍", "🎉", "👏", "🤩", "💯", "🙌", "🥰", "⚡", "🛒"]);
const NEGATIVE_REACTION_EMOJIS = new Set(["👎", "🤮", "💩", "😡", "🤬", "😢", "😭", "💔", "🤡"]);

export async function recordPostReactionCount(env, payload) {
  if (!payload || typeof payload !== "object") return false;
  const msgId = Number(payload.message_id || 0);
  const chatId = String(payload.chat?.id ?? payload.chat?.username ?? "").trim();
  if (!Number.isInteger(msgId) || msgId <= 0 || !chatId) return false;
  const rawList = Array.isArray(payload.reactions) ? payload.reactions : [];
  let totalCount = 0;
  let positiveCount = 0;
  let negativeCount = 0;
  const compact = [];
  for (const entry of rawList) {
    const cnt = Math.max(0, Math.floor(Number(entry?.total_count || 0)));
    if (cnt <= 0) continue;
    totalCount += cnt;
    const tObj = entry?.type && typeof entry.type === "object" ? entry.type : {};
    const emoji = tObj.type === "emoji" ? String(tObj.emoji || "") : String(tObj.custom_emoji_id || tObj.type || "other");
    if (POSITIVE_REACTION_EMOJIS.has(emoji)) positiveCount += cnt;
    else if (NEGATIVE_REACTION_EMOJIS.has(emoji)) negativeCount += cnt;
    compact.push({ e: emoji, c: cnt });
  }
  const nowIso = new Date().toISOString();
  try {
    await env.DB.prepare(
      `INSERT INTO post_reactions (
        message_id, chat_id, total_count, positive_count, negative_count, reactions_json, updated_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?)
      ON CONFLICT(message_id) DO UPDATE SET
        chat_id = excluded.chat_id,
        total_count = excluded.total_count,
        positive_count = excluded.positive_count,
        negative_count = excluded.negative_count,
        reactions_json = excluded.reactions_json,
        updated_at = excluded.updated_at`
    )
      .bind(msgId, chatId, totalCount, positiveCount, negativeCount, JSON.stringify(compact.slice(0, 20)), nowIso)
      .run();
    return true;
  } catch (err) {
    console.warn(JSON.stringify({ event: "post_reaction_save_error", message: String(err) }));
    return false;
  }
}

export async function queryReactionSummary(env, days = 7) {
  const safeDays = Math.max(1, Math.min(90, Math.floor(Number(days || 7))));
  const cutoff = new Date(Date.now() - safeDays * 86400 * 1000).toISOString();
  const empty = {
    days: safeDays,
    total_reactions: 0,
    positive_reactions: 0,
    negative_reactions: 0,
    reacted_posts: 0,
    top_posts: [],
  };
  try {
    const agg = await env.DB.prepare(
      `SELECT COALESCE(SUM(total_count), 0) AS total_reactions,
              COALESCE(SUM(positive_count), 0) AS positive_reactions,
              COALESCE(SUM(negative_count), 0) AS negative_reactions,
              COALESCE(SUM(CASE WHEN total_count > 0 THEN 1 ELSE 0 END), 0) AS reacted_posts
       FROM post_reactions
       WHERE updated_at >= ?`
    )
      .bind(cutoff)
      .first();
    const topRes = await env.DB.prepare(
      `SELECT r.message_id, r.total_count, r.positive_count, r.negative_count, r.updated_at,
              p.items_json, p.caption
       FROM post_reactions r
       LEFT JOIN posted_messages p ON p.message_id = r.message_id
       WHERE r.updated_at >= ? AND r.total_count > 0
       ORDER BY r.total_count DESC, r.updated_at DESC
       LIMIT 3`
    )
      .bind(cutoff)
      .all();
    const topPosts = [];
    for (const row of topRes?.results || []) {
      let title = "";
      let source = "";
      try {
        const items = JSON.parse(String(row.items_json || "[]"));
        if (Array.isArray(items) && items[0]) {
          title = String(items[0].short_title || items[0].clean_title || "").trim();
          source = String(items[0].source || "").trim();
        }
      } catch {
        // ignore malformed json
      }
      topPosts.push({
        message_id: Number(row.message_id || 0),
        title: title.slice(0, 40),
        source,
        total_count: Number(row.total_count || 0),
        positive_count: Number(row.positive_count || 0),
        negative_count: Number(row.negative_count || 0),
        updated_at: String(row.updated_at || ""),
      });
    }
    return {
      days: safeDays,
      total_reactions: Number(agg?.total_reactions || 0),
      positive_reactions: Number(agg?.positive_reactions || 0),
      negative_reactions: Number(agg?.negative_reactions || 0),
      reacted_posts: Number(agg?.reacted_posts || 0),
      top_posts: topPosts,
    };
  } catch {
    return empty;
  }
}

async function handleChannelReactionsGet(request, env, url) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ error: "unauthorized" }, 401);
  }
  const days = Number(url.searchParams.get("days") || 7);
  return jsonResponse(await queryReactionSummary(env, days));
}

function kstDateUtcRange(kstDateYmd) {
  const startMs = Date.parse(`${kstDateYmd}T00:00:00+09:00`);
  if (!Number.isFinite(startMs)) return null;
  return {
    startIso: new Date(startMs).toISOString(),
    endIso: new Date(startMs + 86400 * 1000).toISOString(),
  };
}

async function queryOpsDashboard(env) {
  const cutoff24h = new Date(Date.now() - 86400 * 1000).toISOString();
  const [memberStats, flyerStatus, funnelToday, alertStats, posts24hRow, recentPosts, reactionSummary] =
    await Promise.all([
      queryChannelMemberStats(env).catch(() => null),
      readFlyerStatus(env).catch(() => null),
      readSourceFunnelSummary(env, 1).catch(() => null),
      queryAlertStats(env).catch(() => null),
      env.DB.prepare(
        `SELECT COUNT(*) AS total_24h,
                COALESCE(SUM(CASE WHEN all_closed = 1 THEN 1 ELSE 0 END), 0) AS closed_24h
         FROM posted_messages
         WHERE posted_at >= ?`
      )
        .bind(cutoff24h)
        .first()
        .catch(() => null),
      queryRecentPosts(env, 5).catch(() => []),
      queryReactionSummary(env, 7).catch(() => null),
    ]);

  return {
    member_stats: memberStats,
    flyer_status: flyerStatus,
    funnel_today: funnelToday,
    alert_stats: alertStats,
    category_stats: alertStats?.category_stats || null,
    posts_24h: {
      total: Number(posts24hRow?.total_24h || 0),
      closed: Number(posts24hRow?.closed_24h || 0),
    },
    recent_posts: recentPosts || [],
    reaction_summary: reactionSummary,
  };
}

async function queryDetailedUserDmStats(env) {
  const nowMs = Date.now();
  const cutoff7dMs = nowMs - 7 * 86400 * 1000;
  const cutoff7dIso = new Date(cutoff7dMs).toISOString();

  const [
    botUsersRow,
    catSubsRes,
    catDelivRes,
    kwRowsRes,
    prefsRes,
    memberStats,
    posts7dRes,
    watchMetrics,
  ] = await Promise.all([
    env.DB.prepare("SELECT COUNT(*) AS bot_users FROM bot_sessions")
      .first()
      .catch(() => null),
    env.DB.prepare("SELECT chat_id, category, since FROM category_subscriptions ORDER BY since DESC LIMIT 500")
      .all()
      .catch(() => ({ results: [] })),
    categoryDeliveryCounts(env.DB, cutoff7dMs),
    env.DB.prepare(
      `SELECT id, chat_id, keyword, keyword_norm, max_price, min_discount, exclude_terms, hit_count, last_notified_at, created_at
       FROM keyword_alerts
       ORDER BY id DESC
       LIMIT 500`
    )
      .all()
      .catch(() => ({ results: [] })),
    env.DB.prepare("SELECT chat_id, paused, quiet_night FROM alert_prefs")
      .all()
      .catch(() => ({ results: [] })),
    queryChannelMemberStats(env).catch(() => null),
    env.DB.prepare(
      "SELECT message_id, all_closed, posted_at, items_json FROM posted_messages WHERE posted_at >= ? ORDER BY posted_at DESC LIMIT 2000"
    )
      .bind(cutoff7dIso)
      .all()
      .catch(() => ({ results: [] })),
    readWatchMetrics(env).catch(() => ({ opened: 0, registered: 0, updated_at: "" })),
  ]);

  const catSubs = Array.isArray(catSubsRes?.results) ? catSubsRes.results : [];
  const catDelivs = Array.isArray(catDelivRes?.results) ? catDelivRes.results : [];
  const kwRows = Array.isArray(kwRowsRes?.results) ? kwRowsRes.results : [];
  const prefsRows = Array.isArray(prefsRes?.results) ? prefsRes.results : [];
  const posts7dRows = Array.isArray(posts7dRes?.results) ? posts7dRes.results : [];

  const prefsMap = new Map();
  for (const p of prefsRows) {
    const cid = String(p?.chat_id || "").trim();
    if (!cid) continue;
    prefsMap.set(cid, {
      paused: Number(p?.paused || 0) === 1,
      quiet_night: Number(p?.quiet_night ?? 1) === 1,
    });
  }

  // Per-category stats + per-user map
  const catMap = new Map();
  const userMap = new Map();
  const catUserSet = new Set();
  const fieldUserSets = new Map();
  const ensureCat = (code) => {
    if (!catMap.has(code)) {
      catMap.set(code, {
        category: code,
        users: 0,
        sent_7d: 0,
        blocked_7d: 0,
        failed_7d: 0,
        latest_since: "",
      });
    }
    return catMap.get(code);
  };
  const ensureUser = (cid) => {
    if (!userMap.has(cid)) {
      const pref = prefsMap.get(cid) || { paused: false, quiet_night: true };
      userMap.set(cid, {
        categories: [],
        keywords: [],
        paused: pref.paused,
        quiet_night: pref.quiet_night,
        latest_at: "",
      });
    }
    return userMap.get(cid);
  };

  for (const r of catSubs) {
    const cid = String(r?.chat_id || "").trim();
    const cat = String(r?.category || "").trim();
    const since = String(r?.since || "").trim();
    if (!cid || !cat) continue;
    catUserSet.add(cid);
    const field = cat.split(".")[0].toLowerCase();
    if (field) {
      if (!fieldUserSets.has(field)) fieldUserSets.set(field, new Set());
      fieldUserSets.get(field).add(cid);
    }
    const ce = ensureCat(cat);
    ce.users += 1;
    if (since && since > ce.latest_since) ce.latest_since = since;
    const ue = ensureUser(cid);
    if (!ue.categories.includes(cat)) ue.categories.push(cat);
    if (since && since > ue.latest_at) ue.latest_at = since;
  }

  // 7-day deliveries by category & by KST day
  const dm7d = deliveryTotals(catDelivs);
  const dailyMap = new Map();
  for (let i = 0; i < 7; i += 1) {
    const { kstDate } = toKstParts(new Date(nowMs - i * 86400 * 1000));
    dailyMap.set(kstDate, { kst_date: kstDate, sent: 0, blocked: 0, failed: 0 });
  }
  for (const d of catDelivs) {
    const cat = String(d?.category || "").trim();
    const totals = deliveryTotals([d]);
    const ce = cat ? ensureCat(cat) : null;
    if (ce) {
      ce.sent_7d += totals.sent;
      ce.blocked_7d += totals.blocked;
      ce.failed_7d += totals.failed;
    }
    const dayEntry = dailyMap.get(d.kst_date);
    if (dayEntry) {
      dayEntry.sent += totals.sent;
      dayEntry.blocked += totals.blocked;
      dayEntry.failed += totals.failed;
    }
  }

  // Keyword stats + per-user keywords
  const kwUserSet = new Set();
  const kwGroupMap = new Map();
  let kwTotalHits = 0;
  for (const r of kwRows) {
    const cid = String(r?.chat_id || "").trim();
    const kw = String(r?.keyword || "").trim();
    const norm = String(r?.keyword_norm || kw).trim().toLowerCase();
    if (!cid || !kw) continue;
    kwUserSet.add(cid);
    const hits = Number(r?.hit_count || 0);
    kwTotalHits += hits;
    const maxP = Number(r?.max_price || 0);
    const minD = Number(r?.min_discount || 0);
    const excl = String(r?.exclude_terms || "").trim();
    const createdAt = String(r?.created_at || "").trim();

    const condParts = [];
    if (maxP > 0) condParts.push(`${maxP.toLocaleString("en-US")}원↓`);
    if (minD > 0) condParts.push(`${minD}%↑`);
    if (excl) condParts.push(`-${excl.split(",")[0].trim()}`);
    const condStr = condParts.join(" ");

    if (!kwGroupMap.has(norm)) {
      kwGroupMap.set(norm, {
        keyword: kw,
        userSet: new Set(),
        hits: 0,
        conditions: new Set(),
        latest_created_at: "",
      });
    }
    const kg = kwGroupMap.get(norm);
    kg.userSet.add(cid);
    kg.hits += hits;
    if (condStr) kg.conditions.add(condStr);
    if (createdAt && createdAt > kg.latest_created_at) kg.latest_created_at = createdAt;

    const ue = ensureUser(cid);
    const kwLabel = condStr ? `${kw}(${condStr})` : kw;
    if (!ue.keywords.includes(kwLabel)) ue.keywords.push(kwLabel);
    if (createdAt && createdAt > ue.latest_at) ue.latest_at = createdAt;
  }

  let kwPausedUsers = 0;
  let kwQuietUsers = 0;
  for (const cid of kwUserSet) {
    const pref = prefsMap.get(cid) || { paused: false, quiet_night: true };
    if (pref.paused) kwPausedUsers += 1;
    if (pref.quiet_night) kwQuietUsers += 1;
  }

  const categories = Array.from(catMap.values())
    .filter((c) => c.users > 0 || c.sent_7d > 0 || c.blocked_7d > 0 || c.failed_7d > 0)
    .sort((a, b) => b.users - a.users || b.sent_7d - a.sent_7d || a.category.localeCompare(b.category));

  const keywords = Array.from(kwGroupMap.values())
    .map((g) => ({
      keyword: g.keyword,
      subscribers: g.userSet.size,
      hits: g.hits,
      conditions: Array.from(g.conditions).slice(0, 3),
      latest_created_at: g.latest_created_at,
    }))
    .sort((a, b) => b.subscribers - a.subscribers || b.hits - a.hits || b.latest_created_at.localeCompare(a.latest_created_at))
    .slice(0, 30);

  const recentKeywords = kwRows.slice(0, 8).map((r) => ({
    keyword: String(r?.keyword || "").trim(),
    max_price: Number(r?.max_price || 0),
    min_discount: Number(r?.min_discount || 0),
    exclude_terms: String(r?.exclude_terms || "").trim(),
    hit_count: Number(r?.hit_count || 0),
    created_at: String(r?.created_at || "").trim(),
  }));

  const userProfiles = Array.from(userMap.values())
    .sort((a, b) => b.latest_at.localeCompare(a.latest_at) || (b.categories.length + b.keywords.length) - (a.categories.length + a.keywords.length))
    .slice(0, 25)
    .map((u, idx) => ({
      rank: idx + 1,
      categories: u.categories,
      keywords: u.keywords,
      paused: u.paused,
      quiet_night: u.quiet_night,
      latest_at: u.latest_at,
    }));

  // 7-day & 24h published posts summary
  const cutoff24hMs = nowMs - 24 * 3600 * 1000;
  let posts7dCount = 0;
  let closed7dCount = 0;
  let deals7dCount = 0;
  let coupang7dPosts = 0;
  let toss7dPosts = 0;
  const cat7dCounts = {};
  const toss7dScores = [];
  const toss7dReviews = [];
  let toss7dBelow43 = 0;

  let posts24hCount = 0;
  let closed24hCount = 0;
  let coupang24hPosts = 0;
  let toss24hPosts = 0;
  const cat24hCounts = {};
  const toss24hScores = [];
  const toss24hReviews = [];
  let toss24hBelow43 = 0;

  const srcCounts = new Map();
  const cutoff48hMs = nowMs - 48 * 3600 * 1000;
  const supply48hByField = {};
  for (const p of posts7dRows) {
    posts7dCount += 1;
    const isClosed = Number(p?.all_closed || 0) === 1;
    if (isClosed) closed7dCount += 1;
    const postedMs = Date.parse(String(p?.posted_at || ""));
    const in48h = Number.isFinite(postedMs) && postedMs >= cutoff48hMs;
    const in24h = Number.isFinite(postedMs) && postedMs >= cutoff24hMs;
    if (in24h) {
      posts24hCount += 1;
      if (isClosed) closed24hCount += 1;
    }
    let items = [];
    try {
      items = JSON.parse(String(p?.items_json || "[]"));
    } catch {
      items = [];
    }
    const list = Array.isArray(items) ? items : [];
    const isTossPost = list.some(
      (it) => String(it?.mall || "").trim().toLowerCase() === "toss"
        || String(it?.source || "").trim().toLowerCase().startsWith("toss_")
    );
    if (isTossPost) {
      toss7dPosts += 1;
      if (in24h) toss24hPosts += 1;
      const firstToss = list.find(
        (it) => String(it?.mall || "").trim().toLowerCase() === "toss"
          || String(it?.source || "").trim().toLowerCase().startsWith("toss_")
      );
      const sc = Number(firstToss?.review_score || 0);
      const rv = Number(firstToss?.review_count || 0);
      if (sc > 0) {
        toss7dScores.push(sc);
        toss7dReviews.push(rv);
        if (sc < 4.3) toss7dBelow43 += 1;
        if (in24h) {
          toss24hScores.push(sc);
          toss24hReviews.push(rv);
          if (sc < 4.3) toss24hBelow43 += 1;
        }
      }
    } else {
      coupang7dPosts += 1;
      if (in24h) coupang24hPosts += 1;
    }

    const postCats = new Set();
    if (list.length > 0) {
      deals7dCount += list.length;
      for (const it of list) {
        const src = String(it?.source || "").trim().toLowerCase();
        if (src) srcCounts.set(src, Number(srcCounts.get(src) || 0) + 1);
        const rawC = String(it?.category || "").trim().toLowerCase();
        if (rawC) postCats.add(rawC);
        if (in48h) {
          const explicitBf = String(it?.broad_field || "").split(".")[0].trim().toLowerCase();
          const rawCat = rawC.split(".")[0];
          let field = explicitBf && explicitBf !== "general" ? explicitBf : "";
          if (!field) {
            const [inferred] = topicFor(rawCat || "general", String(it?.clean_title || it?.title || ""));
            field = String(inferred || rawCat || "").split(".")[0].trim().toLowerCase();
          }
          if (field) supply48hByField[field] = Number(supply48hByField[field] || 0) + 1;
        }
      }
    }
    if (postCats.size === 0) postCats.add("unknown");
    for (const c of postCats) {
      cat7dCounts[c] = Number(cat7dCounts[c] || 0) + 1;
      if (in24h) cat24hCounts[c] = Number(cat24hCounts[c] || 0) + 1;
    }
  }
  const summarizeRatingStats = (scores, reviews, below43) => ({
    rated_count: scores.length,
    avg_score: scores.length ? Math.round((scores.reduce((a, b) => a + b, 0) / scores.length) * 1000) / 1000 : 0,
    min_score: scores.length ? Math.round(Math.min(...scores) * 100) / 100 : 0,
    avg_reviews: reviews.length ? Math.round((reviews.reduce((a, b) => a + b, 0) / reviews.length) * 10) / 10 : 0,
    below_43_count: below43,
  });
  const bySource = Array.from(srcCounts.entries())
    .map(([source, count]) => ({ source, count }))
    .sort((a, b) => b.count - a.count)
    .slice(0, 6);
  const demandByField = {};
  for (const [f, setObj] of fieldUserSets.entries()) {
    demandByField[f] = setObj.size;
  }
  const undersuppliedFields = Object.entries(demandByField)
    .map(([field, subscribers]) => ({
      field,
      subscribers: Number(subscribers || 0),
      supply_48h: Number(supply48hByField[field] || 0),
    }))
    .filter((entry) => entry.subscribers >= 2 && entry.supply_48h <= 1)
    .sort((a, b) => (b.subscribers - a.subscribers) || (a.supply_48h - b.supply_48h));

  return {
    ok: true,
    bot_users: Number(botUsersRow?.bot_users || 0),
    alert_users_total: userMap.size,
    category_users: catUserSet.size,
    category_subs: catSubs.length,
    keyword_users: kwUserSet.size,
    keyword_count: kwRows.length,
    keyword_paused_users: kwPausedUsers,
    keyword_quiet_users: kwQuietUsers,
    keyword_total_hits: kwTotalHits,
    dm_7d: dm7d,
    categories,
    demand_by_field: demandByField,
    supply_48h_by_field: supply48hByField,
    undersupplied_fields: undersuppliedFields,
    keywords,
    recent_keywords: recentKeywords,
    user_profiles: userProfiles,
    daily_dm_7d: Array.from(dailyMap.values()),
    member_stats: memberStats,
    posts_24h: {
      posts: posts24hCount,
      coupang_posts: coupang24hPosts,
      toss_posts: toss24hPosts,
      closed_posts: closed24hCount,
      by_category: cat24hCounts,
      toss_rating_stats: summarizeRatingStats(toss24hScores, toss24hReviews, toss24hBelow43),
    },
    posts_7d: {
      posts: posts7dCount,
      coupang_posts: coupang7dPosts,
      toss_posts: toss7dPosts,
      closed_posts: closed7dCount,
      deals: deals7dCount,
      by_source: bySource,
      by_category: cat7dCounts,
      toss_rating_stats: summarizeRatingStats(toss7dScores, toss7dReviews, toss7dBelow43),
    },
    watch_metrics: watchMetrics,
  };
}

async function lookupLinkSourcesByProductIds(env, productIds) {
  const clean = Array.from(
    new Set(
      (Array.isArray(productIds) ? productIds : [])
        .map((v) => String(v || "").trim())
        .filter((v) => /^\d{4,20}$/.test(v))
    )
  ).slice(0, 40);
  if (clean.length === 0) return {};
  const placeholders = clean.map(() => "?").join(", ");
  const out = {};
  try {
    const res = await env.DB.prepare(
      `SELECT product_id, source, title, sale_price, COALESCE(option_key, '') AS option_key, created_at
       FROM links
       WHERE product_id IN (${placeholders})
       ORDER BY created_at DESC`
    )
      .bind(...clean)
      .all();
    for (const row of res?.results || []) {
      const pid = String(row?.product_id || "").trim();
      if (!pid || out[pid]) continue;
      out[pid] = {
        source: String(row?.source || "").trim().toLowerCase(),
        title: String(row?.title || "").trim(),
        sale_price: Number(row?.sale_price || 0),
        option_key: String(row?.option_key || "").trim(),
        created_at: String(row?.created_at || "").trim(),
      };
    }
  } catch (err) {
    console.warn("lookupLinkSourcesByProductIds failed", String(err));
  }
  return out;
}

async function handleLookupLinksByProducts(request, env, url) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const raw = String(url.searchParams.get("ids") || "");
  const ids = raw.split(",").map((s) => s.trim()).filter(Boolean);
  const items = await lookupLinkSourcesByProductIds(env, ids);
  return jsonResponse({ ok: true, items });
}

async function handleAdminUserStats(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  return jsonResponse(await queryDetailedUserDmStats(env));
}

async function handleAlertStats(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  return jsonResponse(await queryAlertStats(env));
}

async function getClosedDealIdsArray(env, days = 3) {
  const closed = new Set();
  try {
    const startIso = new Date(Date.now() - days * 86400 * 1000).toISOString();
    const res = await env.DB.prepare(
      "SELECT items_json, all_closed FROM posted_messages WHERE posted_at >= ? ORDER BY posted_at DESC LIMIT 80"
    )
      .bind(startIso)
      .all();
    for (const row of res?.results || []) {
      let items = [];
      try {
        items = JSON.parse(String(row.items_json || "[]"));
      } catch {
        items = [];
      }
      for (const it of items) {
        if ((it?.closed || Number(row.all_closed || 0) === 1) && it?.deal_id) {
          closed.add(String(it.deal_id));
        }
      }
    }
  } catch {
    // Fallback gracefully if posted_messages does not exist yet
  }
  return Array.from(closed);
}

async function recordChannelMemberCount(env, count) {
  const now = new Date();
  const nowIso = now.toISOString();
  const { kstDate } = toKstParts(now);

  const metaRow = await env.DB.prepare(
    "SELECT value FROM channel_meta WHERE key = 'member_count' LIMIT 1"
  ).first();
  const initialized = !metaRow;
  const prevCount = metaRow ? Number.parseInt(String(metaRow.value || "0"), 10) : null;
  const delta = prevCount === null || Number.isNaN(prevCount) ? 0 : count - prevCount;

  await env.DB.prepare(
    `INSERT INTO channel_meta (key, value, updated_at)
     VALUES ('member_count', ?, ?)
     ON CONFLICT(key) DO UPDATE SET
       value = excluded.value,
       updated_at = excluded.updated_at`
  )
    .bind(String(count), nowIso)
    .run();

  const todayRow = await env.DB.prepare(
    "SELECT start_count, latest_count, peak_count FROM channel_stats WHERE kst_date = ? LIMIT 1"
  )
    .bind(kstDate)
    .first();

  let todayStart = count;
  if (!todayRow) {
    todayStart = prevCount !== null && !Number.isNaN(prevCount) ? prevCount : count;
    await env.DB.prepare(
      `INSERT INTO channel_stats (kst_date, start_count, latest_count, peak_count, updated_at)
       VALUES (?, ?, ?, ?, ?)`
    )
      .bind(kstDate, todayStart, count, Math.max(todayStart, count), nowIso)
      .run();
  } else {
    todayStart = Number(todayRow.start_count ?? count);
    const peakCount = Math.max(Number(todayRow.peak_count ?? count), count);
    await env.DB.prepare(
      `UPDATE channel_stats
       SET latest_count = ?, peak_count = ?, updated_at = ?
       WHERE kst_date = ?`
    )
      .bind(count, peakCount, nowIso, kstDate)
      .run();
  }

  let milestone = 0;
  if (prevCount !== null && !Number.isNaN(prevCount) && delta > 0) {
    for (const m of MEMBER_MILESTONES) {
      if (prevCount < m && count >= m) {
        milestone = m;
      }
    }
  }

  return {
    ok: true,
    prev_count: prevCount === null ? count : prevCount,
    count,
    delta,
    today_start: todayStart,
    today_net: count - todayStart,
    milestone,
    initialized,
  };
}

async function handleChannelMembersPost(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  const rawCount = Number.parseInt(String(body?.count ?? ""), 10);
  if (Number.isNaN(rawCount) || rawCount < 0) {
    return jsonResponse({ ok: false, error: "invalid_count" }, 400);
  }
  return jsonResponse(await recordChannelMemberCount(env, rawCount));
}

async function queryChannelMemberStats(env) {
  const { kstDate } = toKstParts(new Date());
  const metaRow = await env.DB.prepare(
    "SELECT value FROM channel_meta WHERE key = 'member_count' LIMIT 1"
  ).first();
  const curCount = metaRow ? Number.parseInt(String(metaRow.value || "0"), 10) : 0;

  const todayRow = await env.DB.prepare(
    "SELECT start_count, latest_count, peak_count FROM channel_stats WHERE kst_date = ? LIMIT 1"
  )
    .bind(kstDate)
    .first();
  const todayStart = todayRow ? Number(todayRow.start_count ?? curCount) : curCount;

  const histRes = await env.DB.prepare(
    "SELECT kst_date, start_count, latest_count, peak_count FROM channel_stats ORDER BY kst_date DESC LIMIT 7"
  ).all();

  return {
    ok: true,
    count: curCount,
    today_start: todayStart,
    today_net: curCount - todayStart,
    history: histRes?.results || [],
  };
}

async function handleChannelMembersGet(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  return jsonResponse(await queryChannelMemberStats(env));
}

const OFFICIAL_COUPANG_LINK_RE = /^https:\/\/link\.coupang\.com\/(?:a\/[A-Za-z0-9_-]+$|re\/AFFSDP\?)/;

function sanitizeWaitingItems(rawItems) {
  if (!Array.isArray(rawItems)) return [];
  const out = [];
  for (const row of rawItems.slice(0, 20)) {
    if (!row || typeof row !== "object") continue;
    const title = String(row.title || "").trim().slice(0, 60);
    if (!title) continue;
    const rawBucket = String(row.bucket || "").trim().toLowerCase();
    const bucket = rawBucket === "food" || rawBucket === "it" ? rawBucket : "living";
    const rawUrl = String(row.url || "").trim();
    out.push({
      title,
      bucket,
      sale_price: clampInt(row.sale_price, 0, 0, 100000000),
      orig_price: clampInt(row.orig_price, 0, 0, 100000000),
      discount_rate: clampInt(row.discount_rate, 0, 0, 99),
      comparison_label: String(row.comparison_label || "").trim().slice(0, 20),
      shipping_label: String(row.shipping_label || "").trim().slice(0, 48),
      source: String(row.source || "").trim().slice(0, 24),
      is_30d_low: Boolean(row.is_30d_low),
      chart_days: clampInt(row.chart_days, 0, 0, 90),
      queued_at: clampInt(row.queued_at, 0, 0, 9999999999),
      url: OFFICIAL_COUPANG_LINK_RE.test(rawUrl) ? rawUrl : "",
    });
  }
  return out;
}

async function upsertFlyerStatus(env, payload) {
  const data = {
    date: String(payload?.date || "").trim().slice(0, 16),
    community_sent: clampInt(payload?.community_sent, 0, 0, 100000),
    goldbox_sent: clampInt(payload?.goldbox_sent, 0, 0, 100000),
    waiting: clampInt(payload?.waiting, 0, 0, 10000),
    waiting_items: sanitizeWaitingItems(payload?.waiting_items),
    updated_at: new Date().toISOString(),
  };
  await env.DB.prepare(
    `INSERT INTO channel_meta (key, value, updated_at)
     VALUES ('flyer_status', ?, ?)
     ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at`
  )
    .bind(JSON.stringify(data), data.updated_at)
    .run();
  return data;
}

async function countTodayPostedDeals(env, kstDateYmd) {
  const chatId = String(env?.TELEGRAM_PUBLIC_CHANNEL_ID || "").trim();
  const range = kstDateUtcRange(kstDateYmd);
  if (!chatId || !range) return 0;
  try {
    const res = await env.DB.prepare(
      `SELECT items_json FROM posted_messages
       WHERE chat_id = ? AND posted_at >= ? AND posted_at < ?`
    )
      .bind(chatId, range.startIso, range.endIso)
      .all();
    let total = 0;
    for (const row of res?.results || []) {
      try {
        const items = JSON.parse(String(row?.items_json || "[]"));
        if (Array.isArray(items)) total += items.length;
      } catch {
        // ignore malformed json
      }
    }
    return total;
  } catch {
    return 0;
  }
}

async function readFlyerStatusUpdatedAt(env) {
  try {
    const row = await env.DB.prepare("SELECT value FROM channel_meta WHERE key = 'flyer_status' LIMIT 1").first();
    if (!row?.value) return "";
    const parsed = JSON.parse(String(row.value));
    return String(parsed?.updated_at || "");
  } catch {
    return "";
  }
}

async function readFlyerStatus(env) {
  const { kstDate } = toKstParts(new Date());
  const todayYyyymmdd = kstDate.replaceAll("-", "");
  let parsed = null;
  try {
    const row = await env.DB.prepare("SELECT value FROM channel_meta WHERE key = 'flyer_status' LIMIT 1").first();
    if (row?.value) parsed = JSON.parse(String(row.value));
  } catch {
    parsed = null;
  }
  const postedToday = await countTodayPostedDeals(env, kstDate);
  if (!parsed && postedToday <= 0) return null;
  const base =
    parsed && typeof parsed === "object"
      ? { ...parsed, waiting_items: Array.isArray(parsed.waiting_items) ? parsed.waiting_items : [] }
      : { date: todayYyyymmdd, community_sent: 0, goldbox_sent: 0, waiting: 0, waiting_items: [], updated_at: "" };
  if (postedToday > 0) {
    const isSameDay = base.date === todayYyyymmdd;
    const storedToday = isSameDay ? Number(base.community_sent || 0) : 0;
    base.date = todayYyyymmdd;
    base.community_sent = Math.max(storedToday, postedToday);
    if (!isSameDay) {
      base.goldbox_sent = 0;
      base.waiting = 0;
      base.waiting_items = [];
    }
  }
  const searchBudget = await readSearchBudgetStatus(env).catch(() => null);
  base.undersupplied_fields = [];
  if (searchBudget) base.search_budget = searchBudget;
  return base;
}

async function handleChannelStatusPost(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  const status = await upsertFlyerStatus(env, body);
  return jsonResponse({ ok: true, status });
}

async function handleChannelStatusGet(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const status = await readFlyerStatus(env);
  return jsonResponse({ ok: true, status });
}

async function handleEnqueueCategoryAlerts(request, env, ctx) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  const catItems = Array.isArray(body?.category_items) ? body.category_items : [];
  if (!catItems.length) {
    return jsonResponse({ ok: true, enqueued: 0 });
  }
  const nowIso = new Date().toISOString();
  const channel = String(env.TELEGRAM_PUBLIC_CHANNEL_ID || "@HOTpang911");
  const deliveries = await prepareCategoryDeliveryStatements(env, body, channel, 0, nowIso);
  if (deliveries.length) {
    await env.DB.batch(deliveries);
    const drainJob = drainCategoryDeliveries(env, tgApi).catch((err) => {
      console.error(JSON.stringify({ event: "category_enqueue_drain_error", message: String(err) }));
    });
    if (ctx?.waitUntil) ctx.waitUntil(drainJob);
    else await drainJob;
  }
  return jsonResponse({ ok: true, enqueued: deliveries.length });
}

async function handleCreatePost(request, env, ctx) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  const messageId = clampInt(body?.message_id, 0, 1, 2147483647000);
  const chatId = String(body?.chat_id || "").trim();
  const caption = String(body?.caption || "");
  const items = Array.isArray(body?.items) ? body.items : [];
  const inlineKb = Array.isArray(body?.inline_kb) ? body.inline_kb : [];
  if (!messageId || !chatId) {
    return jsonResponse({ ok: false, error: "invalid_post" }, 400);
  }
  const nowIso = new Date().toISOString();
  await env.DB.prepare(
    `INSERT OR IGNORE INTO posted_messages
      (message_id, chat_id, caption, items_json, inline_kb_json, all_closed, posted_at, last_checked_at)
     VALUES (?, ?, ?, ?, ?, 0, ?, '')`
  )
    .bind(messageId, chatId, caption, JSON.stringify(items), JSON.stringify(inlineKb), nowIso)
    .run();

  if (chatId === env.TELEGRAM_PUBLIC_CHANNEL_ID) {
    const deliverJob = (async () => {
      const deliveries = await prepareCategoryDeliveryStatements(env, body, chatId, messageId, nowIso);
      if (deliveries.length) {
        await env.DB.batch(deliveries);
        await drainCategoryDeliveries(env, tgApi);
      }
      await syncLiveDealsBoard(env, tgApi).catch(() => {});
    })();
    if (ctx?.waitUntil) ctx.waitUntil(deliverJob);
    else await deliverJob;
  }

  return jsonResponse({ ok: true, message_id: messageId });
}

async function handlePublishedDealIds(request, env, url) {
  if (!isAuthorized(request, env)) return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  const hours = clampInt(url.searchParams.get("hours"), 336, 1, 336);
  const cutoff = new Date(Date.now() - hours * 3600000).toISOString();
  const result = await env.DB.prepare(
    `SELECT DISTINCT json_extract(item.value, '$.deal_id') AS deal_id,
            json_extract(item.value, '$.product_id') AS product_id,
            strftime('%Y%m%d', p.posted_at, '+9 hours') AS posted_day,
            CASE
              WHEN lower(trim(COALESCE(json_extract(item.value, '$.mall'), ''))) = 'toss'
                OR substr(lower(trim(COALESCE(json_extract(item.value, '$.deal_id'), ''))), 1, 5) = 'toss_'
                OR substr(lower(trim(COALESCE(json_extract(item.value, '$.source'), ''))), 1, 5) = 'toss_'
                THEN 'toss'
              ELSE 'coupang'
            END AS mall
     FROM posted_messages AS p, json_each(CASE WHEN json_valid(p.items_json) THEN p.items_json ELSE '[]' END) AS item
     WHERE p.chat_id = ? AND p.posted_at >= ?
       AND item.type = 'object'
       AND COALESCE(json_extract(item.value, '$.deal_id'), '') != ''`
  ).bind(env.TELEGRAM_PUBLIC_CHANNEL_ID, cutoff).all();
  return jsonResponse({ ok: true, items: result.results });
}

const FAILOVER_CLOSURE_SOURCES = [
  "etoland",
  "hotdealmoeum",
  "toss_etoland",
  "toss_whatdeal",
  "toss_dealbago",
  "toss_hotdealmoeum",
];
const REMOTE_BASE_CLOSURE_SOURCES = [
  "lowchart", "dealbago", "dealbago_comm", "whatdeal", "ohmyget", "ohmyget_rss",
  "geniealert", "dealspot", "dealbada", "ruliweb", "ppomppu", "clien",
  "toss_whatdeal", "toss_dealbago", "toss_ppomppu", "toss_ruliweb", "toss_clien",
  "toss_dealbada", "toss_ohmyget",
];
const LOCAL_CLOSURE_SOURCES = [
  "lowchart", "dealbago", "dealbago_comm", "whatdeal", "ohmyget", "ohmyget_rss",
  "hotdealmoeum", "geniealert", "city", "eomisae", "dealspot", "dealbada",
  "ruliweb", "ppomppu", "clien", "arca", "fmkorea", "etoland", "dogdrip",
  "jirum", "coolenjoy", "toss_jirum", "toss_whatdeal", "toss_dealbago",
  "toss_arca", "toss_ppomppu", "toss_eomisae", "toss_ruliweb", "toss_clien",
  "toss_dealbada", "toss_ohmyget", "toss_etoland", "toss_dogdrip", "toss_hotdealmoeum",
];

async function handleGetActivePosts(request, env, url) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const hours = clampInt(url.searchParams.get("hours"), 6, 1, 72);
  const minRecheckMin = clampInt(url.searchParams.get("min_recheck_min"), 20, 0, 120);
  const limit = clampInt(url.searchParams.get("limit"), 4, 1, 20);

  const nowMs = Date.now();
  const cutoffIso = new Date(nowMs - hours * 3600 * 1000).toISOString();
  const recheckCutoffIso = new Date(nowMs - minRecheckMin * 60 * 1000).toISOString();

  const scope = url.searchParams.get("closure_order");
  const scopeValid = isPostCheckScope(scope);
  const negPriorityCutoffIso = new Date(nowMs - Math.min(minRecheckMin, 5) * 60 * 1000).toISOString();
  const quoteAllowed = url.searchParams.get("allow_quote") !== "0";
  const failoverState = scope === "remote" ? await readKrFailoverState(env) : null;
  const srcList = scope === "remote"
    ? (failoverState?.active
      ? Array.from(new Set([...REMOTE_BASE_CLOSURE_SOURCES, ...FAILOVER_CLOSURE_SOURCES]))
      : REMOTE_BASE_CLOSURE_SOURCES)
    : LOCAL_CLOSURE_SOURCES;
  const eligibleNativeSrc = srcList.map((s) => `'${s}'`).join(",");
  const itemJson = "CASE WHEN item.type = 'object' THEN item.value ELSE '{}' END";
  const itemSource = `lower(trim(COALESCE(json_extract(${itemJson}, '$.source'), '')))`;
  const quote = quoteAllowed ? `
             OR (${itemSource} IN ('direct_tracker','goldbox_auto','rank_surge','unit_anomaly')
               AND COALESCE(json_extract(${itemJson}, '$.price_condition'), '') = ''
               AND COALESCE(json_extract(${itemJson}, '$.shipping_fee'), 0) IN (0, '')
               AND COALESCE(json_extract(${itemJson}, '$.product_id'), '') <> ''
               AND (json_extract(${itemJson}, '$.option_key') LIKE '%:vid:%'
                 OR json_extract(${itemJson}, '$.option_key') LIKE '%:iid:%')
               AND COALESCE(json_extract(${itemJson}, '$.deeplink'), '') <> ''
               AND EXISTS (
                 SELECT 1 FROM json_tree(CASE WHEN json_valid(p.inline_kb_json) THEN p.inline_kb_json ELSE '[]' END) AS button
                 WHERE button.key = 'url' AND button.atom = json_extract(${itemJson}, '$.deeplink')
               )
             )` : "";
  const checkable = `
       AND EXISTS (
         SELECT 1 FROM json_each(CASE WHEN json_valid(p.items_json) THEN p.items_json ELSE '[]' END) AS item
         WHERE item.type = 'object'
           AND COALESCE(json_extract(${itemJson}, '$.closed'), 0) = 0
           AND (
             (${itemSource} IN (${eligibleNativeSrc})
               AND (json_extract(${itemJson}, '$.source_url') LIKE 'https://%'
                 OR json_extract(${itemJson}, '$.source_url') LIKE 'http://%'))
             OR ((COALESCE(json_extract(${itemJson}, '$.ends_today'), 0) = 1
                  OR COALESCE(json_extract(${itemJson}, '$.deal_end_at'), '') <> '')
               AND (lower(trim(COALESCE(json_extract(${itemJson}, '$.mall'), ''))) = 'toss'
                 OR ${itemSource} LIKE 'toss_%'))
             ${quote}
           )
       )`;
  const soonEndIso = new Date(Date.now() + 2 * 3600 * 1000).toISOString();
  const negDue = `(COALESCE(pr.negative_count, 0) >= 1 AND COALESCE(pr.updated_at, '') > COALESCE(check_clock.updated_at, '') AND COALESCE(check_clock.updated_at, '') <= ?)`;
  const expiringDue = `EXISTS (
    SELECT 1 FROM json_each(CASE WHEN json_valid(p.items_json) THEN p.items_json ELSE '[]' END) AS ei
    WHERE ei.type = 'object'
      AND COALESCE(json_extract(ei.value, '$.closed'), 0) IN (0, 'false', '0')
      AND COALESCE(json_extract(ei.value, '$.deal_end_at'), '') != ''
      AND json_extract(ei.value, '$.deal_end_at') <= ?
  )`;
  const query = scopeValid ? env.DB.prepare(
    `SELECT p.message_id, p.chat_id, p.caption, p.items_json, p.inline_kb_json, p.all_closed, p.posted_at, p.last_checked_at
     FROM posted_messages AS p
     LEFT JOIN channel_meta AS check_clock ON check_clock.key = ? || p.message_id
     LEFT JOIN post_reactions AS pr ON pr.message_id = p.message_id
     WHERE p.all_closed = 0 AND p.posted_at >= ?
       AND (COALESCE(check_clock.updated_at, '') <= ? OR ${negDue})${checkable}
     ORDER BY CASE WHEN ${negDue} OR ${expiringDue} THEN 0 ELSE 1 END ASC, COALESCE(check_clock.updated_at, '') ASC, p.posted_at ASC, p.message_id ASC
     LIMIT ?`
  ).bind(postCheckClockKey(scope, ""), cutoffIso, recheckCutoffIso, negPriorityCutoffIso, negPriorityCutoffIso, soonEndIso, limit)
    : env.DB.prepare(
      `SELECT message_id, chat_id, caption, items_json, inline_kb_json, all_closed, posted_at, last_checked_at
       FROM posted_messages
       WHERE all_closed = 0 AND posted_at >= ?
         AND (last_checked_at = '' OR last_checked_at <= ?)
       ORDER BY posted_at DESC LIMIT ?`
    ).bind(cutoffIso, recheckCutoffIso, limit);
  const res = await query.all();
  return jsonResponse({ ok: true, ...(scopeValid ? { check_protocol: 2 } : {}), posts: (res?.results || []).map(readPostRow) });
}

const isPostCheckScope = scope => scope === "local" || scope === "remote";
const postCheckClockKey = (scope, messageId) => `post_check_clock:${scope}:${messageId}`;
const postCheckLeaseKey = messageId => `post_check_lease:${messageId}`;
const POST_CHECK_LEASE_MS = 4 * 60 * 1000;
const d1Changes = result => Number(result?.meta?.changes ?? result?.changes ?? 0);

function decodePostJson(raw) {
  try {
    const value = JSON.parse(String(raw || "[]"));
    return Array.isArray(value) ? value : [];
  } catch {
    return [];
  }
}

function readPostRow(row) {
  return {
    message_id: Number(row.message_id), chat_id: row.chat_id, caption: row.caption,
    items: decodePostJson(row.items_json), inline_kb: decodePostJson(row.inline_kb_json),
    all_closed: Number(row.all_closed || 0), posted_at: row.posted_at,
    last_checked_at: row.last_checked_at || "",
  };
}

async function releasePostCheckLease(env, messageId, token) {
  await env.DB.prepare("DELETE FROM channel_meta WHERE key = ? AND value = ?")
    .bind(postCheckLeaseKey(messageId), token).run();
}

async function handlePostCheckClaim(request, env) {
  if (!isAuthorized(request, env)) return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  let body;
  try { body = await request.json(); } catch { return jsonResponse({ ok: false, error: "invalid_json" }, 400); }
  const messageId = body?.message_id;
  const scope = body?.scope;
  if (!Number.isSafeInteger(messageId) || messageId < 1 || !isPostCheckScope(scope)) {
    return jsonResponse({ ok: false, error: "invalid_check" }, 400);
  }
  const now = Date.now();
  const nowIso = new Date(now).toISOString();
  const leaseCutoff = new Date(now - POST_CHECK_LEASE_MS).toISOString();
  const token = `${scope}:${crypto.randomUUID()}`;
  // Atomic even across Worker instances. Takeover is possible only after expiry.
  const result = await env.DB.prepare(
    `INSERT INTO channel_meta (key, value, updated_at) VALUES (?, ?, ?)
     ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
       WHERE channel_meta.updated_at <= ?`
  ).bind(postCheckLeaseKey(messageId), token, nowIso, leaseCutoff).run();
  if (!d1Changes(result)) return jsonResponse({ ok: false, error: "check_in_progress" }, 409);
  const row = await env.DB.prepare(
    "SELECT message_id, chat_id, caption, items_json, inline_kb_json, all_closed, posted_at, last_checked_at FROM posted_messages WHERE message_id = ?"
  ).bind(messageId).first();
  const clock = await env.DB.prepare("SELECT updated_at FROM channel_meta WHERE key = ?")
    .bind(postCheckClockKey(scope, messageId)).first();
  const minRecheckMin = clampInt(body?.min_recheck_min, 30, 0, 120);
  const due = new Date(now - minRecheckMin * 60 * 1000).toISOString();
  const negFloorIso = new Date(now - Math.min(minRecheckMin, 5) * 60 * 1000).toISOString();
  let pr = null;
  try {
    pr = await env.DB.prepare("SELECT negative_count, updated_at FROM post_reactions WHERE message_id = ?")
      .bind(messageId).first();
  } catch {
    pr = null;
  }
  const negUrgent = Number(pr?.negative_count || 0) >= 1
    && String(pr?.updated_at || "") > String(clock?.updated_at || "")
    && (!clock?.updated_at || clock.updated_at <= negFloorIso);
  if (!row || row.all_closed || (!negUrgent && clock?.updated_at && clock.updated_at > due)) {
    await releasePostCheckLease(env, messageId, token);
    return jsonResponse({ ok: false, error: "no_check_needed" }, 409);
  }
  return jsonResponse({ ok: true, token, post: readPostRow(row) });
}

async function handlePostCheckAttempt(request, env) {
  if (!isAuthorized(request, env)) return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  let body;
  try { body = await request.json(); } catch { return jsonResponse({ ok: false, error: "invalid_json" }, 400); }
  const messageId = body?.message_id;
  const scope = body?.scope;
  const token = body?.lease_token;
  if (!Number.isSafeInteger(messageId) || messageId < 1 || !isPostCheckScope(scope) || typeof token !== "string" || !token.startsWith(scope + ":")) {
    return jsonResponse({ ok: false, error: "invalid_check" }, 400);
  }
  if (body?.attempted === true) {
    const now = Date.now();
    await env.DB.prepare(
      `INSERT INTO channel_meta (key, value, updated_at)
       SELECT ?, '1', ? WHERE
         EXISTS (SELECT 1 FROM posted_messages WHERE message_id = ? AND all_closed = 0)
         AND EXISTS (SELECT 1 FROM channel_meta WHERE key = ? AND value = ? AND updated_at > ?)
       ON CONFLICT(key) DO UPDATE SET updated_at = excluded.updated_at`
    ).bind(postCheckClockKey(scope, messageId), new Date(now).toISOString(), messageId, postCheckLeaseKey(messageId),
      token, new Date(now - POST_CHECK_LEASE_MS).toISOString()).run();
  }
  await releasePostCheckLease(env, messageId, token);
  return jsonResponse({ ok: true, message_id: messageId });
}

function postItemIdentity(item, index) {
  return String(item?.deal_id || item?.deeplink || item?.option_key || `index:${index}`);
}

async function handleUpdatePost(request, env, ctx) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  const messageId = clampInt(body?.message_id, 0, 1, 2147483647000);
  if (!messageId) {
    return jsonResponse({ ok: false, error: "invalid_message_id" }, 400);
  }
  const existing = await env.DB.prepare(
    "SELECT caption, items_json, inline_kb_json, all_closed FROM posted_messages WHERE message_id = ? LIMIT 1"
  )
    .bind(messageId)
    .first();
  if (!existing) {
    return jsonResponse({ ok: false, error: "not_found" }, 404);
  }

  const nextCaption = body?.caption !== undefined ? String(body.caption) : existing.caption;
  const nextItemsJson =
    body?.items !== undefined ? JSON.stringify(Array.isArray(body.items) ? body.items : []) : existing.items_json;
  const nextKbJson =
    body?.inline_kb !== undefined
      ? JSON.stringify(Array.isArray(body.inline_kb) ? body.inline_kb : [])
      : existing.inline_kb_json;
  const nextAllClosed =
    body?.all_closed !== undefined ? (body.all_closed ? 1 : 0) : Number(existing.all_closed || 0);
  const beforeClosed = decodePostJson(existing.items_json).flatMap((item, index) => item?.closed ? [postItemIdentity(item, index)] : []);
  const afterClosed = new Set(decodePostJson(nextItemsJson).flatMap((item, index) => item?.closed ? [postItemIdentity(item, index)] : []));
  if ((Number(existing.all_closed || 0) && !nextAllClosed) || beforeClosed.some(id => !afterClosed.has(id))) {
    return jsonResponse({ ok: false, error: "cannot_reopen" }, 409);
  }
  if (Number(existing.all_closed || 0)) {
    return jsonResponse({ ok: false, error: "already_closed" }, 409);
  }
  const now = Date.now();
  const leaseCutoff = new Date(now - POST_CHECK_LEASE_MS).toISOString();
  const token = String(body?.lease_token || "");
  const leaseGuard = token
    ? "EXISTS (SELECT 1 FROM channel_meta WHERE key = ? AND updated_at > ? AND value = ?)"
    : "NOT EXISTS (SELECT 1 FROM channel_meta WHERE key = ? AND updated_at > ?)";
  const result = await env.DB.prepare(
    `UPDATE posted_messages
     SET caption = ?, items_json = ?, inline_kb_json = ?, all_closed = ?, last_checked_at = ?
     WHERE message_id = ? AND caption = ? AND items_json = ? AND inline_kb_json = ?
       AND all_closed = ? AND ${leaseGuard}`
  )
    .bind(nextCaption, nextItemsJson, nextKbJson, nextAllClosed, new Date(now).toISOString(), messageId,
      existing.caption, existing.items_json, existing.inline_kb_json, Number(existing.all_closed || 0),
      postCheckLeaseKey(messageId), leaseCutoff, ...(token ? [token] : []))
    .run();
  if (!d1Changes(result)) return jsonResponse({ ok: false, error: "post_changed" }, 409);

  if (nextAllClosed === 1 && typeof env.DB.batch === "function") {
    await env.DB.batch([
      env.DB.prepare("DELETE FROM channel_meta WHERE key = ?").bind(postCheckClockKey("local", messageId)),
      env.DB.prepare("DELETE FROM channel_meta WHERE key = ?").bind(postCheckClockKey("remote", messageId)),
      env.DB.prepare("DELETE FROM channel_meta WHERE key = ?").bind(postCheckLeaseKey(messageId)),
    ]).catch(() => {});
  }

  // Verified price metadata can change even if neither button text nor board fields did.
  if (!token || body?.sync_board !== false || beforeClosed.length !== afterClosed.size) {
    const boardSync = syncLiveDealsBoard(env, tgApi).catch(() => {});
    if (ctx?.waitUntil) ctx.waitUntil(boardSync);
  }
  return jsonResponse({ ok: true, message_id: messageId, all_closed: nextAllClosed });
}

async function handleLiveBoardSync(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body = {};
  try {
    const raw = await request.text();
    if (raw) body = JSON.parse(raw);
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  if (body?.enable_v4 === true || body?.enable_v4 === false) {
    await env.DB.prepare(
      `INSERT INTO channel_meta (key, value, updated_at)
       VALUES ('live_board_v4_enabled', ?, ?)
       ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at`
    )
      .bind(body.enable_v4 ? "1" : "0", new Date().toISOString())
      .run();
  }
  if (body?.preview_v4 === true) {
    const deals = await queryActiveChannelDeals(env, { hours: 36, limit: 30 });
    const preview = buildLiveBoardPayload(deals, env, new Date(), { useV4: true });
    return jsonResponse({ ok: true, preview: true, ...preview });
  }
  const res = await syncLiveDealsBoard(env, tgApi, {
    force: Boolean(body?.force),
    createIfMissing: Boolean(body?.create_if_missing),
  });
  return jsonResponse(res);
}

async function handleSearchBudgetAcquire(request, env, ctx = null) {
  if (!isAuthorized(request, env)) return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  let body = {};
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  const res = await acquireSearchBudget(env, {
    caller: body?.caller,
    purpose: body?.purpose,
    runner: body?.runner,
    keyword: body?.keyword,
    limit: body?.limit,
    ctx,
  });
  return jsonResponse(res, res.ok ? 200 : 503);
}

async function handleSearchBudgetComplete(request, env) {
  if (!isAuthorized(request, env)) return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  let body = {};
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  const res = await completeSearchBudget(env, {
    ledgerId: body?.ledger_id,
    keyword: body?.keyword,
    limit: body?.limit,
    httpStatus: body?.http_status,
    responseData: body?.response_data ?? null,
  });
  return jsonResponse(res, res.ok ? 200 : 500);
}

async function handleSearchBudgetStatus(request, env) {
  if (!isAuthorized(request, env)) return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  try {
    const status = await readSearchBudgetStatus(env);
    return jsonResponse(status);
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err?.message || err) }, 503);
  }
}

function xmlEsc(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&apos;");
}

async function handlePublicRssFeed(env) {
  const chRaw = String(env?.TELEGRAM_PUBLIC_CHANNEL_ID || "@HOTpang911").trim();
  const chSlug = chRaw.startsWith("@") ? chRaw.slice(1) : "HOTpang911";
  const chUrl = `https://t.me/${chSlug}`;
  const deals = await queryActiveChannelDeals(env, { hours: 72, limit: 30 }).catch(() => []);
  const disclosure = "이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다.";
  const itemsXml = deals
    .map((d) => {
      const isToss = String(d.mall || "").toLowerCase() === "toss" || isOfficialTossUrl(d.url);
      const msgId = Number(d.message_id || 0);
      const itemLink = msgId > 0 ? `${chUrl}/${msgId}` : chUrl;
      const baseTitleRaw = String(d.clean_title || d.title || d.short_title || (isToss ? "토스쇼핑 특가" : "쿠팡 핫딜")).trim();
      const baseTitle = isToss && !baseTitleRaw.startsWith("[토스]") ? `[토스] ${baseTitleRaw}` : baseTitleRaw;
      const salePrice = Number(d.sale_price || 0);
      const discRate = Number(d.discount_rate || 0);
      const compLabel = String(d.comparison_label || "").trim();
      const showDisc = isToss ? false : discRate >= 3;
      const priceTag = salePrice >= 1000 ? `${salePrice.toLocaleString("en-US")}원` : "";
      const discTag = showDisc ? `${discRate}%↓ ` : "";
      const fullTitle = [baseTitle, `${discTag}${priceTag}`.trim()].filter(Boolean).join(" · ");
      const descParts = [isToss ? TOSS_OFFICIAL_DISCLOSURE : disclosure];
      const meta = [
        priceTag ? `가격: ${priceTag}` : "",
        showDisc ? `할인: ${discRate}%↓` : "",
        d.unit_info ? `단가: ${String(d.unit_info)}` : "",
        d.shipping_label ? `배송: ${String(d.shipping_label)}` : "",
      ].filter(Boolean);
      if (meta.length > 0) descParts.push(meta.join(" · "));
      descParts.push(`텔레그램에서 보기: ${itemLink}`);
      const pubMs = Date.parse(String(d.posted_at || ""));
      const pubDate = Number.isFinite(pubMs) ? new Date(pubMs).toUTCString() : new Date().toUTCString();
      const cat = String(d.category || "").trim();
      return [
        "    <item>",
        `      <title>${xmlEsc(fullTitle)}</title>`,
        `      <link>${xmlEsc(itemLink)}</link>`,
        `      <guid isPermaLink="true">${xmlEsc(itemLink)}</guid>`,
        `      <pubDate>${xmlEsc(pubDate)}</pubDate>`,
        cat ? `      <category>${xmlEsc(cat)}</category>` : "",
        `      <description>${xmlEsc(descParts.join("\n"))}</description>`,
        "    </item>",
      ]
        .filter(Boolean)
        .join("\n");
    })
    .join("\n");

  const xml = [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<rss version="2.0">',
    "  <channel>",
    `    <title>${xmlEsc(`오늘의 핫딜 (@${chSlug})`)}</title>`,
    `    <link>${xmlEsc(chUrl)}</link>`,
    `    <description>${xmlEsc(`실시간 검증된 쿠팡 특가 피드 (@${chSlug})`)}</description>`,
    "    <language>ko</language>",
    `    <lastBuildDate>${xmlEsc(new Date().toUTCString())}</lastBuildDate>`,
    itemsXml,
    "  </channel>",
    "</rss>",
  ].join("\n");

  return new Response(xml, {
    status: 200,
    headers: {
      "Content-Type": "application/rss+xml; charset=UTF-8",
      ...publicCorsHeaders("public, max-age=300"),
    },
  });
}

async function handlePublicFeed(env, url) {
  const limit = clampInt(url.searchParams.get("limit"), 6, 1, 12);
  const days = clampInt(url.searchParams.get("days"), 3, 1, 7);
  const startIso = new Date(Date.now() - days * 86400 * 1000).toISOString();

  const [linksRes, closedDealIds, memberRow] = await Promise.all([
    env.DB.prepare(
      `SELECT l.code, l.target_url, l.deal_id, l.product_id, l.source, l.title, l.sale_price, l.discount_rate, l.created_at,
              COUNT(c.id) AS clicks
       FROM links l
       LEFT JOIN clicks c ON c.code = l.code
       WHERE l.created_at >= ?
         AND l.title != ''
         AND COALESCE(l.source, '') NOT IN ('goldbox', 'user_watch_diag')
       GROUP BY l.code, l.target_url, l.deal_id, l.product_id, l.source, l.title, l.sale_price, l.discount_rate, l.created_at
       ORDER BY l.created_at DESC
       LIMIT 60`
    )
      .bind(startIso)
      .all(),
    getClosedDealIdsArray(env, days),
    env.DB.prepare("SELECT value FROM channel_meta WHERE key = 'member_count' LIMIT 1")
      .first()
      .catch(() => null),
  ]);

  const closedSet = new Set(closedDealIds);
  const seenKeys = new Set();
  const items = [];
  for (const r of linksRes?.results || []) {
    const did = String(r.deal_id || "").trim();
    if (did && closedSet.has(did)) continue;
    const dedupKey = String(r.product_id || r.code || "").trim();
    if (!dedupKey || seenKeys.has(dedupKey)) continue;
    seenKeys.add(dedupKey);
    const src = String(r.source || "").trim().toLowerCase();
    items.push({
      code: r.code,
      title: String(r.title || ""),
      target_url: String(r.target_url || ""),
      source: src,
      source_kr: SOURCE_KR_MAP[src] || src || "커뮤니티",
      sale_price: Number(r.sale_price || 0),
      discount_rate: Number(r.discount_rate || 0),
      clicks: Number(r.clicks || 0),
      created_at: r.created_at || "",
    });
    if (items.length >= limit) break;
  }

  return publicJsonResponse({
    ok: true,
    updated_at: new Date().toISOString(),
    channel_url: "https://t.me/HOTpang911",
    member_count: memberRow ? Number.parseInt(String(memberRow.value || "0"), 10) || 0 : 0,
    items,
  });
}

async function upsertWatchLinkMeta(env, meta) {
  const pid = String(meta?.productId || "").trim();
  const title = String(meta?.title || "").trim().slice(0, 200);
  const targetUrl = String(meta?.targetUrl || "").trim();
  if (!/^\d{4,20}$/.test(pid) || !title || !isAllowedCoupangUrl(targetUrl)) {
    return false;
  }
  const optionKey = String(meta?.optionKey || "").trim().slice(0, 120);
  const salePrice = Math.max(0, Number.parseInt(String(meta?.salePrice ?? 0), 10) || 0);
  try {
    const existing = await env.DB.prepare("SELECT code FROM links WHERE product_id = ? ORDER BY created_at DESC LIMIT 1")
      .bind(pid)
      .first();
    if (existing && existing.code) {
      if (optionKey) {
        await env.DB.prepare(
          "UPDATE links SET option_key = CASE WHEN COALESCE(option_key, '') = '' THEN ? ELSE option_key END WHERE code = ?"
        )
          .bind(optionKey, existing.code)
          .run()
          .catch(() => {});
      }
      return true;
    }
    const createdAt = new Date().toISOString();
    for (let attempt = 0; attempt < 5; attempt += 1) {
      const candidate = generateCode(8);
      try {
        await env.DB.prepare(
          `INSERT INTO links (
            code, target_url, deal_id, product_id, source, track,
            title, sale_price, discount_rate, unit_info, shipping_label, option_key, created_at
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
        )
          .bind(candidate, targetUrl, `watch_diag_${pid}`, pid, "user_watch_diag", "B", title, salePrice, 0, "", "", optionKey, createdAt)
          .run();
        return true;
      } catch {
        // Retry on rare 8-char collision
      }
    }
  } catch (err) {
    console.warn("upsertWatchLinkMeta failed", String(err));
  }
  return false;
}

const dbOps = {
  queryClickStats,
  queryAlertStats,
  recordChannelMemberCount,
  queryChannelMemberStats,
  recordPostReactionCount: async (env, payload) => {
    const saved = await recordPostReactionCount(env, payload);
    if (saved) {
      const nowMs = Date.now();
      const prevRaw = await readChannelMeta(env, "live_board_reaction_sync_ms").catch(() => "");
      const prevMs = Number.parseInt(String(prevRaw || "0"), 10) || 0;
      if (nowMs - prevMs >= 60 * 1000) {
        await writeChannelMeta(env, "live_board_reaction_sync_ms", String(nowMs), new Date(nowMs).toISOString()).catch(() => {});
        await syncLiveDealsBoard(env, tgApi).catch(() => {});
      }
    }
    return saved;
  },
  queryReactionSummary,
  listUserAlerts,
  createOrUpdateAlert,
  deleteUserAlert,
  updateUserAlertPrefs,
  findUserRecentMatches,
  readFlyerStatus,
  getLinksByCodes,
  bumpWatchMetric,
  readWatchMetrics,
  readSourceFunnelSummary,
  queryRecentPosts,
  queryOpsDashboard,
  queryAnalyzerData,
  queryDetailedUserDmStats,
  lookupLinkSourcesByProductIds,
  upsertWatchLinkMeta,
  syncLiveDealsBoard: (env, opts = {}) => syncLiveDealsBoard(env, tgApi, opts),
};

async function handleTelegramWebhook(request, env, ctx, origin) {
  const expectedSecret = String(env?.TELEGRAM_WEBHOOK_SECRET || "").trim();
  if (!expectedSecret) {
    return jsonResponse({ ok: false, error: "webhook_not_configured" }, 401);
  }
  const providedSecret = String(request.headers.get("X-Telegram-Bot-Api-Secret-Token") || "").trim();
  if (!constantTimeEqual(providedSecret, expectedSecret)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }

  let update;
  try {
    update = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }

  const work = handleTelegramUpdate(update, env, origin, dbOps).catch((err) => {
    console.error(JSON.stringify({ event: "telegram_webhook_error", message: String(err) }));
  });
  if (ctx && typeof ctx.waitUntil === "function") {
    ctx.waitUntil(work);
    return jsonResponse({ ok: true });
  }
  await work;
  return jsonResponse({ ok: true });
}

async function readChannelMeta(env, key) {
  try {
    const row = await env.DB.prepare("SELECT value FROM channel_meta WHERE key = ? LIMIT 1").bind(key).first();
    return row ? String(row.value || "") : null;
  } catch {
    return null;
  }
}

async function writeChannelMeta(env, key, value, nowIso = new Date().toISOString()) {
  try {
    await env.DB.prepare(
      `INSERT INTO channel_meta (key, value, updated_at)
       VALUES (?, ?, ?)
       ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at`
    )
      .bind(key, String(value), nowIso)
      .run();
  } catch (err) {
    console.warn("writeChannelMeta failed", key, String(err));
  }
}

const LINK_CODE_RE = /^[A-Za-z0-9]{4,32}$/;

async function getLinksByCodes(env, codes = []) {
  const cleanCodes = [];
  const seen = new Set();
  for (const raw of Array.isArray(codes) ? codes : []) {
    const c = String(raw || "").trim();
    if (!LINK_CODE_RE.test(c) || seen.has(c)) continue;
    seen.add(c);
    cleanCodes.push(c);
    if (cleanCodes.length >= 6) break;
  }
  if (cleanCodes.length === 0) return [];
  const placeholders = cleanCodes.map(() => "?").join(", ");
  const res = await env.DB.prepare(
    `SELECT code, target_url, deal_id, product_id, source, track, title,
            sale_price, discount_rate,
            COALESCE(unit_info, '') AS unit_info,
            COALESCE(shipping_label, '') AS shipping_label,
            COALESCE(option_key, '') AS option_key,
            created_at
     FROM links
     WHERE code IN (${placeholders})`
  )
    .bind(...cleanCodes)
    .all();
  const byCode = new Map();
  for (const row of res?.results || []) {
    byCode.set(String(row.code), row);
  }
  return cleanCodes.map((c) => byCode.get(c)).filter(Boolean);
}

async function readWatchMetrics(env) {
  try {
    const raw = await readChannelMeta(env, "watch_deep_link_metrics");
    if (!raw) return { opened: 0, registered: 0, updated_at: "" };
    const parsed = JSON.parse(raw);
    return {
      opened: Math.max(0, Number.parseInt(String(parsed?.opened ?? 0), 10) || 0),
      registered: Math.max(0, Number.parseInt(String(parsed?.registered ?? 0), 10) || 0),
      updated_at: String(parsed?.updated_at || ""),
    };
  } catch {
    return { opened: 0, registered: 0, updated_at: "" };
  }
}

async function bumpWatchMetric(env, field) {
  if (field !== "opened" && field !== "registered") return null;
  const cur = await readWatchMetrics(env);
  const nowIso = new Date().toISOString();
  const next = {
    opened: Number(cur.opened || 0) + (field === "opened" ? 1 : 0),
    registered: Number(cur.registered || 0) + (field === "registered" ? 1 : 0),
    updated_at: nowIso,
  };
  await writeChannelMeta(env, "watch_deep_link_metrics", JSON.stringify(next), nowIso);
  return next;
}

function sanitizeSalesState(raw) {
  const obj = raw && typeof raw === "object" ? raw : {};
  const hashesIn = Array.isArray(obj.notified_order_hashes) ? obj.notified_order_hashes : [];
  const hashSet = new Set();
  const hashes = [];
  for (const h of hashesIn) {
    const s = String(h || "").trim();
    if (!/^[a-f0-9]{16,128}$/i.test(s) || hashSet.has(s)) continue;
    hashSet.add(s);
    hashes.push(s.toLowerCase());
  }
  const cappedHashes = hashes.length > 500 ? hashes.slice(-500) : hashes;
  const dailySummary = {};
  if (obj.daily_summary_sent && typeof obj.daily_summary_sent === "object") {
    for (const [k, v] of Object.entries(obj.daily_summary_sent)) {
      if (/^\d{8}$/.test(String(k))) dailySummary[String(k)] = Boolean(v);
    }
  }
  const monthMilestone = {};
  if (obj.month_milestone_sent && typeof obj.month_milestone_sent === "object") {
    for (const [k, v] of Object.entries(obj.month_milestone_sent)) {
      if (/^\d{6}$/.test(String(k))) {
        monthMilestone[String(k)] = Math.max(0, Number.parseInt(String(v ?? 0), 10) || 0);
      }
    }
  }
  let pendingBatch = null;
  if (obj.pending_batch && typeof obj.pending_batch === "object") {
    const pb = obj.pending_batch;
    const sig = String(pb.sig || "").trim().toLowerCase();
    const firstSeenAt = String(pb.first_seen_at || "").trim();
    const lastChangedAt = String(pb.last_changed_at || "").trim();
    const reason = String(pb.reason || "").trim().slice(0, 40);
    if (
      /^[a-f0-9]{16,64}$/.test(sig)
      && firstSeenAt.length > 0
      && firstSeenAt.length <= 40
      && lastChangedAt.length > 0
      && lastChangedAt.length <= 40
    ) {
      pendingBatch = {
        sig,
        first_seen_at: firstSeenAt,
        last_changed_at: lastChangedAt,
        reason,
      };
    }
  }
  return {
    notified_order_hashes: cappedHashes,
    month: /^\d{6}$/.test(String(obj.month || "")) ? String(obj.month) : "",
    month_milestone_step: Math.max(0, Number.parseInt(String(obj.month_milestone_step ?? 0), 10) || 0),
    milestone_retry_pending: Boolean(obj.milestone_retry_pending),
    daily_summary_sent: dailySummary,
    month_milestone_sent: monthMilestone,
    pending_batch: pendingBatch,
    updated_at: String(obj.updated_at || new Date().toISOString()),
  };
}

async function handleSalesStateGet(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const raw = await readChannelMeta(env, "sales_tracker_state");
  let state = sanitizeSalesState({});
  if (raw) {
    try {
      state = sanitizeSalesState(JSON.parse(raw));
    } catch {
      state = sanitizeSalesState({});
    }
  }
  return jsonResponse({ ok: true, state });
}

async function handleSalesStatePost(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  const next = sanitizeSalesState({ ...(body || {}), updated_at: new Date().toISOString() });
  await writeChannelMeta(env, "sales_tracker_state", JSON.stringify(next), next.updated_at);
  return jsonResponse({ ok: true, state: next });
}

const MAX_JSON_STATE_BYTES = 32768;

async function readBoundedJsonObject(request, maxBytes = MAX_JSON_STATE_BYTES) {
  const cl = Number.parseInt(request.headers.get("content-length") || "", 10);
  if (Number.isFinite(cl) && cl > maxBytes) {
    return { ok: false, status: 413, error: "payload_too_large" };
  }
  let rawText = "";
  try {
    rawText = await request.text();
  } catch {
    return { ok: false, status: 400, error: "invalid_json" };
  }
  if (new TextEncoder().encode(rawText).byteLength > maxBytes) {
    return { ok: false, status: 413, error: "payload_too_large" };
  }
  let parsed;
  try {
    parsed = JSON.parse(rawText);
  } catch {
    return { ok: false, status: 400, error: "invalid_json" };
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return { ok: false, status: 400, error: "invalid_payload" };
  }
  return { ok: true, body: parsed };
}

function sanitizeTossSalesState(raw) {
  const obj = raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
  const hashesIn = Array.isArray(obj.notified_order_hashes) ? obj.notified_order_hashes : [];
  const hashSet = new Set();
  const hashes = [];
  for (const h of hashesIn) {
    const s = String(h || "").trim().toLowerCase();
    if (!/^[a-f0-9]{16,128}$/.test(s) || hashSet.has(s)) continue;
    hashSet.add(s);
    hashes.push(s);
  }
  const cappedHashes = hashes.length > 500 ? hashes.slice(-500) : hashes;
  const dailySummary = {};
  if (obj.daily_summary_sent && typeof obj.daily_summary_sent === "object" && !Array.isArray(obj.daily_summary_sent)) {
    for (const [k, v] of Object.entries(obj.daily_summary_sent)) {
      const key = String(k);
      if (/^\d{8}$/.test(key) || /^\d{4}-\d{2}-\d{2}$/.test(key)) {
        dailySummary[key] = Boolean(v);
      }
    }
  }
  const monthMilestone = {};
  if (obj.month_milestone_sent && typeof obj.month_milestone_sent === "object" && !Array.isArray(obj.month_milestone_sent)) {
    for (const [k, v] of Object.entries(obj.month_milestone_sent)) {
      const key = String(k);
      if (/^\d{6}$/.test(key) || /^\d{4}-\d{2}$/.test(key)) {
        monthMilestone[key] = Math.max(0, Number.parseInt(String(v ?? 0), 10) || 0);
      }
    }
  }
  const rawLastDaily = String(obj.last_daily_report_date || "").trim();
  const lastDailyReportDate = /^\d{4}-\d{2}-\d{2}$/.test(rawLastDaily) || /^\d{8}$/.test(rawLastDaily) ? rawLastDaily : "";
  const rawMonth = String(obj.month || "").trim();
  const month = /^\d{4}-\d{2}$/.test(rawMonth) || /^\d{6}$/.test(rawMonth) ? rawMonth : "";
  return {
    notified_order_hashes: cappedHashes,
    last_daily_report_date: lastDailyReportDate,
    month,
    month_milestone_step: Math.max(0, Number.parseInt(String(obj.month_milestone_step ?? 0), 10) || 0),
    milestone_retry_pending: Boolean(obj.milestone_retry_pending),
    daily_summary_sent: dailySummary,
    month_milestone_sent: monthMilestone,
    updated_at: String(obj.updated_at || new Date().toISOString()),
  };
}

function sanitizeTossPerfSummary(obj) {
  const src = obj && typeof obj === "object" ? obj : {};
  const d7 = src.d7 && typeof src.d7 === "object" ? src.d7 : {};
  const mtd = src.mtd && typeof src.mtd === "object" ? src.mtd : {};
  return {
    date_kst: String(src.date_kst || "").slice(0, 16),
    updated_at: String(src.updated_at || new Date().toISOString()),
    d7: {
      clicks: clampInt(d7.clicks, 0, 0, 10_000_000),
      orders: clampInt(d7.orders, 0, 0, 1_000_000),
      gmv: clampInt(d7.gmv, 0, 0, 10_000_000_000),
      expected_commission: clampInt(d7.expected_commission, 0, 0, 1_000_000_000),
    },
    mtd: {
      clicks: clampInt(mtd.clicks, 0, 0, 10_000_000),
      orders: clampInt(mtd.orders, 0, 0, 1_000_000),
      gmv: clampInt(mtd.gmv, 0, 0, 10_000_000_000),
      expected_commission: clampInt(mtd.expected_commission, 0, 0, 1_000_000_000),
      confirmed_commission: clampInt(mtd.confirmed_commission, 0, 0, 1_000_000_000),
    },
  };
}

async function readTossPerfSummary(env) {
  const raw = await readChannelMeta(env, "toss_perf_summary");
  if (!raw) return null;
  try {
    return sanitizeTossPerfSummary(JSON.parse(raw));
  } catch {
    return null;
  }
}

async function handleTossPerfSummaryGet(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const summary = await readTossPerfSummary(env);
  return jsonResponse({ ok: true, summary: summary || {} });
}

async function handleTossPerfSummaryPost(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const parsed = await readBoundedJsonObject(request, 16384);
  if (!parsed.ok) {
    return jsonResponse({ ok: false, error: parsed.error }, parsed.status);
  }
  const next = sanitizeTossPerfSummary({ ...parsed.body, updated_at: new Date().toISOString() });
  await writeChannelMeta(env, "toss_perf_summary", JSON.stringify(next), next.updated_at);
  return jsonResponse({ ok: true, summary: next });
}

async function queryAnalyzerData(env, nowDate = new Date()) {
  const nowMs = nowDate.getTime();
  const kstDayStr = (daysAgo) => {
    const k = new Date(nowMs + 9 * 3600 * 1000 - daysAgo * 86400 * 1000);
    return `${k.getUTCFullYear()}-${String(k.getUTCMonth() + 1).padStart(2, "0")}-${String(k.getUTCDate()).padStart(2, "0")}`;
  };
  const funnelKeys = [];
  for (let i = 0; i < 14; i += 1) funnelKeys.push(`source_funnel_${kstDayStr(i)}`);
  const cutoff14dIso = new Date(nowMs - 14 * 86400 * 1000).toISOString();
  const cutoff7dMs = nowMs - 7 * 86400 * 1000;
  const cutoff48hMs = nowMs - 48 * 3600 * 1000;
  const cutoff24hMs = nowMs - 24 * 3600 * 1000;
  const placeholders = funnelKeys.map(() => "?").join(",");

  const [krHb, ghaHb, foState, tossPerf, budget, memberStats, funnelRes, postsRes, demandRes, statsRes] =
    await Promise.all([
      readJsonMeta(env, "kr_heartbeat").catch(() => null),
      readJsonMeta(env, "gha_heartbeat").catch(() => null),
      readKrFailoverState(env).catch(() => ({ active: false, outage_minutes: 0, reason: "" })),
      readTossPerfSummary(env).catch(() => null),
      readSearchBudgetStatus(env).catch(() => null),
      queryChannelMemberStats(env).catch(() => null),
      env.DB.prepare(`SELECT key, value FROM channel_meta WHERE key IN (${placeholders})`)
        .bind(...funnelKeys)
        .all()
        .catch(() => ({ results: [] })),
      env.DB.prepare(
        `SELECT posted_at, all_closed, items_json FROM posted_messages WHERE posted_at >= ? ORDER BY message_id DESC LIMIT 2000`
      )
        .bind(cutoff14dIso)
        .all()
        .catch(() => ({ results: [] })),
      env.DB.prepare(
        `SELECT category, COUNT(DISTINCT chat_id) AS users FROM category_subscriptions GROUP BY category`
      )
        .all()
        .catch(() => ({ results: [] })),
      env.DB.prepare(
        `SELECT kst_date, start_count, latest_count FROM channel_stats ORDER BY kst_date DESC LIMIT 14`
      )
        .all()
        .catch(() => ({ results: [] })),
    ]);

  // 1) Aggregate funnels: today (0), this_7d (0..6), prev_7d (7..13)
  const funnelByKey = new Map();
  for (const row of funnelRes?.results || []) {
    try {
      const obj = JSON.parse(String(row.value || "{}"));
      if (obj && typeof obj === "object") funnelByKey.set(String(row.key), obj);
    } catch {
      // ignore malformed funnel row
    }
  }
  const addSources = (target, srcObj) => {
    if (!srcObj || typeof srcObj !== "object") return;
    for (const [src, info] of Object.entries(srcObj)) {
      if (!info || typeof info !== "object") continue;
      if (!target[src]) target[src] = { found: 0, new: 0, passed: 0, blocked: 0 };
      target[src].found += Number(info.found || 0);
      target[src].new += Number(info.new || 0);
      target[src].passed += Number(info.passed || 0);
      target[src].blocked += Number(info.blocked || 0);
    }
  };
  let todayRuns = 0;
  let this7Runs = 0;
  const todaySources = {};
  const this7Sources = {};
  const prev7Sources = {};
  const this7Reasons = {};
  let latestEnuri = {};
  for (let i = 0; i < 14; i += 1) {
    const fObj = funnelByKey.get(funnelKeys[i]);
    if (!fObj) continue;
    const runs = Number(fObj.runs || 0);
    if (i === 0) {
      todayRuns = runs;
      addSources(todaySources, fObj.sources);
      if (fObj.enuri_health && typeof fObj.enuri_health === "object") latestEnuri = fObj.enuri_health;
    }
    if (i < 7) {
      this7Runs += runs;
      addSources(this7Sources, fObj.sources);
      if (fObj.sources && typeof fObj.sources === "object") {
        for (const info of Object.values(fObj.sources)) {
          if (!info?.reasons || typeof info.reasons !== "object") continue;
          for (const [rk, rv] of Object.entries(info.reasons)) {
            this7Reasons[rk] = (this7Reasons[rk] || 0) + Number(rv || 0);
          }
        }
      }
    } else {
      addSources(prev7Sources, fObj.sources);
    }
  }

  // 2) Aggregate posted_messages
  const pThis7 = { total: 0, coupang: 0, toss: 0, closed: 0 };
  const pPrev7 = { total: 0, coupang: 0, toss: 0, closed: 0 };
  const p48h = { total: 0, coupang: 0, toss: 0 };
  const p24h = { total: 0, coupang: 0, toss: 0 };
  const priceBuckets7 = { under_10k: 0, k10_30: 0, k30_100: 0, over_100k: 0 };
  const timeSlots7 = { dawn: 0, morning: 0, day: 0, evening: 0 };
  const catMap7 = new Map();
  const supply48ByCat = {};

  for (const row of postsRes?.results || []) {
    const postedMs = Date.parse(String(row.posted_at || ""));
    if (!Number.isFinite(postedMs)) continue;
    let items = [];
    try {
      const parsed = JSON.parse(String(row.items_json || "[]"));
      if (Array.isArray(parsed)) items = parsed;
    } catch {
      items = [];
    }
    const first = items[0] && typeof items[0] === "object" ? items[0] : {};
    const isToss = items.some(
      (it) => it && typeof it === "object" && (
        String(it.mall || "").trim().toLowerCase() === "toss"
        || String(it.source || "").trim().toLowerCase().startsWith("toss")
      )
    );
    const isClosed = Number(row.all_closed || 0) === 1;
    const itemList = items.filter((it) => it && typeof it === "object");

    if (postedMs >= cutoff7dMs) {
      pThis7.total += 1;
      if (isToss) pThis7.toss += 1;
      else pThis7.coupang += 1;
      if (isClosed) pThis7.closed += 1;
      const kstHour = new Date(postedMs + 9 * 3600 * 1000).getUTCHours();
      if (kstHour < 6) timeSlots7.dawn += 1;
      else if (kstHour < 11) timeSlots7.morning += 1;
      else if (kstHour < 17) timeSlots7.day += 1;
      else timeSlots7.evening += 1;
      for (const it of (itemList.length ? itemList : [first])) {
        const totalPrice = Math.max(0, Number(it.sale_price || 0) + Number(it.shipping_fee || 0));
        if (totalPrice > 0) {
          if (totalPrice < 10000) priceBuckets7.under_10k += 1;
          else if (totalPrice < 30000) priceBuckets7.k10_30 += 1;
          else if (totalPrice < 100000) priceBuckets7.k30_100 += 1;
          else priceBuckets7.over_100k += 1;
        }
        const cat = String(it.category || "general").trim().toLowerCase() || "general";
        const curCat = catMap7.get(cat) || { category: cat, count: 0, closed: 0 };
        curCat.count += 1;
        if (isClosed || Boolean(it.closed)) curCat.closed += 1;
        catMap7.set(cat, curCat);
      }
    } else {
      pPrev7.total += 1;
      if (isToss) pPrev7.toss += 1;
      else pPrev7.coupang += 1;
      if (isClosed) pPrev7.closed += 1;
    }
    if (postedMs >= cutoff48hMs) {
      p48h.total += 1;
      if (isToss) p48h.toss += 1;
      else p48h.coupang += 1;
      for (const it of (itemList.length ? itemList : [first])) {
        const cat = String(it.category || "general").trim().toLowerCase() || "general";
        const explicitBf = String(it.broad_field || "").split(".")[0].trim().toLowerCase();
        const keys = new Set([cat]);
        if (explicitBf && explicitBf !== "general") keys.add(explicitBf);
        const [parentTopic, childTopic] = topicFor(
          (explicitBf && explicitBf !== "general") ? explicitBf : cat.split(".")[0],
          String(it.clean_title || it.title || "")
        );
        if (parentTopic) keys.add(String(parentTopic).toLowerCase());
        if (childTopic) keys.add(String(childTopic).toLowerCase());
        for (const k of keys) {
          if (k) supply48ByCat[k] = (supply48ByCat[k] || 0) + 1;
        }
      }
    }
    if (postedMs >= cutoff24hMs) {
      p24h.total += 1;
      if (isToss) p24h.toss += 1;
      else p24h.coupang += 1;
    }
  }
  if (!Object.keys(latestEnuri || {}).length) {
    if (krHb?.enuri_health && Object.keys(krHb.enuri_health).length) {
      latestEnuri = krHb.enuri_health;
    } else if (ghaHb?.enuri_health && Object.keys(ghaHb.enuri_health).length) {
      latestEnuri = ghaHb.enuri_health;
    }
  }

  // 3) Subscriber net change (7d vs prev 7d)
  const statRows = Array.isArray(statsRes?.results) ? statsRes.results : [];
  let this7Net = 0;
  let prev7Net = 0;
  statRows.forEach((sr, idx) => {
    const diff = Number(sr.latest_count || 0) - Number(sr.start_count ?? sr.latest_count ?? 0);
    if (idx < 7) this7Net += diff;
    else prev7Net += diff;
  });

  const demandByCat = (demandRes?.results || []).map((r) => ({
    category: String(r.category || "general").toLowerCase(),
    users: Number(r.users || 0),
  }));

  return {
    generated_at: new Date(nowMs).toISOString(),
    runners: {
      kr: {
        last_at: String(krHb?.ts || krHb?.updated_at || ""),
        ok: krHb ? Boolean(krHb.ok !== false) : null,
        exit_stage: String(krHb?.exit_stage || ""),
        queue_waiting: Number(krHb?.queue_waiting || 0),
      },
      gha: {
        last_at: String(ghaHb?.ts || ghaHb?.updated_at || ""),
        ok: ghaHb ? Boolean(ghaHb.ok !== false) : null,
        exit_stage: String(ghaHb?.exit_stage || ""),
        queue_waiting: Number(ghaHb?.queue_waiting || 0),
      },
      failover: {
        active: Boolean(foState?.active),
        outage_minutes: Number(foState?.outage_minutes || 0),
        reason: String(foState?.reason || ""),
      },
    },
    search_budget: {
      used_60m: Number(budget?.used_60m ?? 0),
      cap: Number(budget?.cap ?? 9),
      cooling_down: Boolean(budget?.cooling_down),
    },
    enuri_health: latestEnuri,
    member_stats: {
      count: Number(memberStats?.count || 0),
      today_net: Number(memberStats?.today_net || 0),
      this_7d_net: this7Net,
      prev_7d_net: prev7Net,
    },
    toss_perf: tossPerf,
    posts: {
      this_7d: pThis7,
      prev_7d: pPrev7,
      last_48h: p48h,
      last_24h: p24h,
      price_buckets_7d: priceBuckets7,
      time_slots_7d: timeSlots7,
      by_category_7d: Array.from(catMap7.values()).sort((a, b) => b.count - a.count),
      supply_48h_by_category: supply48ByCat,
    },
    demand_by_category: demandByCat,
    funnel: {
      today_runs: todayRuns,
      today_sources: todaySources,
      this_7d_runs: this7Runs,
      this_7d_sources: this7Sources,
      this_7d_reasons: this7Reasons,
      prev_7d_sources: prev7Sources,
    },
  };
}

async function handleTossSalesStateGet(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const raw = await readChannelMeta(env, "toss_sales_tracker_state");
  let state = sanitizeTossSalesState({});
  if (raw) {
    try {
      state = sanitizeTossSalesState(JSON.parse(raw));
    } catch {
      state = sanitizeTossSalesState({});
    }
  }
  return jsonResponse({ ok: true, state });
}

async function handleTossSalesStatePost(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const parsed = await readBoundedJsonObject(request, MAX_JSON_STATE_BYTES);
  if (!parsed.ok) {
    return jsonResponse({ ok: false, error: parsed.error }, parsed.status);
  }
  const next = sanitizeTossSalesState({ ...parsed.body, updated_at: new Date().toISOString() });
  await writeChannelMeta(env, "toss_sales_tracker_state", JSON.stringify(next), next.updated_at);
  return jsonResponse({ ok: true, state: next });
}

async function handleSettlementReportPost(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  const mall = String(body?.mall || "").trim().toLowerCase();
  const dateKey = String(body?.date_key || "").trim();
  const summaryText = String(body?.summary_text || "").trim().slice(0, 4096);
  const detailText = String(body?.detail_text || "").trim().slice(0, 4096);
  if ((mall !== "coupang" && mall !== "toss") || !/^\d{8}$/.test(dateKey) || !summaryText || !detailText) {
    return jsonResponse({ ok: false, error: "invalid_payload" }, 400);
  }
  const nowIso = new Date().toISOString();
  const key = `settlement_report_${mall}_${dateKey}`;
  const payload = { mall, date_key: dateKey, summary_text: summaryText, detail_text: detailText, updated_at: nowIso };
  await writeChannelMeta(env, key, JSON.stringify(payload), nowIso);
  return jsonResponse({ ok: true, key });
}

const VALID_SYNC_SHIP_TYPES = new Set(["free", "wow_free", "paid"]);
const OPT_KEY_COMP_RE = /:(?:vid|iid|cfg):/;
const ISO_YMD_RE = /^\d{4}-\d{2}-\d{2}$/;
const UNIT_BUCKET_BOUNDS = {
  "water|per_100ml": [5, 400],
  "sparkling_soda|per_100ml": [10, 600],
  "milk_soy|per_100ml": [20, 800],
  "coffee_rtd|per_100ml": [30, 1500],
  "laundry_detergent|per_100ml": [20, 1500],
  "wipes|per_매": [3, 200],
  "wipes|per_100매": [300, 15000],
  "tissue_roll|per_롤": [100, 3000],
  "ramen|per_봉": [200, 4000],
  "ramen|per_개": [200, 4000],
  "instant_rice|per_개": [400, 5000],
  "instant_rice|per_100g": [150, 2500],
  "chicken_breast|per_100g": [300, 5000],
  "diaper|per_매": [50, 1500],
  "diaper|per_개": [50, 1500],
  "pet_litter|per_100g": [30, 2000],
  "pet_pad|per_매": [15, 600],
  "pet_pad|per_100매": [1500, 40000],
  "coffee_capsule|per_캡슐": [100, 2500],
  "coffee_capsule|per_개": [100, 2500],
  "protein_powder|per_100g": [500, 15000],
  "wet_cat_treat|per_개": [100, 3000],
  "wet_cat_treat|per_포": [100, 3000],
};

function isValidUnitBucketValue(ub, mt, mvRaw) {
  if (!ub || !mt || !Number.isFinite(mvRaw) || mvRaw <= 0) return false;
  const bounds = UNIT_BUCKET_BOUNDS[`${ub}|${mt}`];
  if (!bounds) return true;
  return mvRaw >= bounds[0] && mvRaw <= bounds[1];
}

function sanitizeAndMergePriceSync(existing, incoming, nowIso = new Date().toISOString()) {
  const nowMs = Date.parse(nowIso) || Date.now();
  const cutoffMs = nowMs - 30 * 86400 * 1000;
  const cutoffDate = toKstParts(new Date(cutoffMs)).kstDate;

  const baseMap = new Map();
  const absorbBaselines = (obj) => {
    if (!obj || typeof obj !== "object") return;
    for (const [rawKey, v] of Object.entries(obj)) {
      const optKey = String(rawKey || "").trim();
      if (!optKey || optKey.length > 120 || !OPT_KEY_COMP_RE.test(optKey) || !v || typeof v !== "object") continue;
      const st = String(v.st || "").trim().toLowerCase();
      if (!VALID_SYNC_SHIP_TYPES.has(st)) continue;
      const avg = clampInt(v.avg, 0, 0, 100000000);
      const minP = clampInt(v.min, 0, 0, 100000000);
      if (avg < 1000) continue;
      const rawTs = String(v.ts || nowIso).trim();
      const tsMs = Date.parse(rawTs);
      if (Number.isFinite(tsMs) && tsMs < cutoffMs) continue;
      const ts = Number.isFinite(tsMs) ? rawTs : nowIso;
      let ub = String(v.ub || "").trim().slice(0, 32);
      const mt = String(v.mt || "").trim().slice(0, 24);
      const mvRaw = Number(v.mv);
      let mv = Number.isFinite(mvRaw) && mvRaw > 0 ? Math.round(mvRaw * 10000) / 10000 : null;
      if (ub && mv !== null && !isValidUnitBucketValue(ub, mt, mv)) {
        ub = "";
        mv = null;
      }
      const entry = {
        pid: String(v.pid || "").trim().slice(0, 24),
        st,
        cat: String(v.cat || "general").trim().slice(0, 24) || "general",
        avg,
        min: minP >= 1000 ? minP : avg,
        ub,
        mt,
        mv,
        ts,
      };
      const prev = baseMap.get(optKey);
      if (!prev || ts >= prev.ts) {
        baseMap.set(optKey, entry);
      }
    }
  };
  absorbBaselines(existing?.baselines);
  absorbBaselines(incoming?.baselines);
  const sortedBases = Array.from(baseMap.entries())
    .sort((a, b) => b[1].ts.localeCompare(a[1].ts))
    .slice(0, 300);
  const baselines = {};
  for (const [k, v] of sortedBases) baselines[k] = v;

  const sampleMap = new Map();
  const absorbSamples = (obj) => {
    if (!obj || typeof obj !== "object") return;
    for (const [rawKey, v] of Object.entries(obj)) {
      if (!v || typeof v !== "object") continue;
      const ub = String(v.ub || "").trim().slice(0, 32);
      const ok = String(v.ok || "").trim();
      const d = String(v.d || "").trim();
      const st = String(v.st || "").trim().toLowerCase();
      const p = clampInt(v.p, 0, 0, 100000000);
      const mt = String(v.mt || "").trim().slice(0, 24);
      const mvRaw = Number(v.mv);
      if (
        !ub ||
        !ok ||
        ok.length > 120 ||
        !OPT_KEY_COMP_RE.test(ok) ||
        !ISO_YMD_RE.test(d) ||
        d < cutoffDate ||
        (st !== "free" && st !== "wow_free") ||
        p < 1000 ||
        !isValidUnitBucketValue(ub, mt, mvRaw)
      ) {
        continue;
      }
      const rawTs = String(v.ts || nowIso).trim();
      const tsMs = Date.parse(rawTs);
      if (Number.isFinite(tsMs) && tsMs < cutoffMs) continue;
      const ts = Number.isFinite(tsMs) ? rawTs : nowIso;
      const canonKey = `${ub}|${ok}`.slice(0, 160) || String(rawKey || "").slice(0, 160);
      const entry = {
        ok,
        pid: String(v.pid || "").trim().slice(0, 24),
        d,
        st,
        p,
        cat: String(v.cat || "general").trim().slice(0, 24) || "general",
        mt,
        mv: Math.round(mvRaw * 10000) / 10000,
        ub,
        ts,
      };
      const prev = sampleMap.get(canonKey);
      if (!prev || d > prev.d || (d === prev.d && ts >= prev.ts)) {
        sampleMap.set(canonKey, entry);
      }
    }
  };
  absorbSamples(existing?.unit_samples);
  absorbSamples(incoming?.unit_samples);

  const byBucket = new Map();
  for (const [k, v] of sampleMap.entries()) {
    if (!byBucket.has(v.ub)) byBucket.set(v.ub, []);
    byBucket.get(v.ub).push([k, v]);
  }
  const pooled = [];
  for (const arr of byBucket.values()) {
    arr.sort((a, b) => b[1].d.localeCompare(a[1].d) || b[1].ts.localeCompare(a[1].ts));
    pooled.push(...arr.slice(0, 35));
  }
  pooled.sort((a, b) => b[1].d.localeCompare(a[1].d) || b[1].ts.localeCompare(a[1].ts));
  const unit_samples = {};
  for (const [k, v] of pooled.slice(0, 560)) unit_samples[k] = v;

  return { baselines, unit_samples, updated_at: nowIso };
}

async function handlePriceSyncGet(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const raw = await readChannelMeta(env, "price_baseline_sync");
  let parsed = {};
  if (raw) {
    try {
      parsed = JSON.parse(raw);
    } catch {
      parsed = {};
    }
  }
  const nowIso = String(parsed?.updated_at || new Date().toISOString());
  const clean = sanitizeAndMergePriceSync(parsed, null, nowIso);
  return jsonResponse({
    ok: true,
    baselines: clean.baselines,
    unit_samples: clean.unit_samples,
    updated_at: String(parsed?.updated_at || ""),
  });
}

async function handlePriceSyncPost(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  const raw = await readChannelMeta(env, "price_baseline_sync");
  let existing = {};
  if (raw) {
    try {
      existing = JSON.parse(raw);
    } catch {
      existing = {};
    }
  }
  const nowIso = new Date().toISOString();
  const next = sanitizeAndMergePriceSync(existing, body, nowIso);
  await writeChannelMeta(env, "price_baseline_sync", JSON.stringify(next), nowIso);
  return jsonResponse({
    ok: true,
    baseline_count: Object.keys(next.baselines).length,
    unit_sample_count: Object.keys(next.unit_samples).length,
    updated_at: nowIso,
  });
}

function mergeSourceFunnelEntry(existingSources, incomingSources) {
  const out = {};
  const srcObj = existingSources && typeof existingSources === "object" ? existingSources : {};
  for (const [src, vals] of Object.entries(srcObj)) {
    if (!vals || typeof vals !== "object") continue;
    const copiedRoutes = {};
    if (vals.routes && typeof vals.routes === "object") {
      for (const [rk, rv] of Object.entries(vals.routes)) {
        if (!rv || typeof rv !== "object") continue;
        copiedRoutes[rk] = { found: Number(rv.found || 0), new: Number(rv.new || 0) };
      }
    }
    out[src] = {
      found: Number(vals.found || 0),
      new: Number(vals.new || 0),
      price_ok: Number(vals.price_ok || 0),
      passed: Number(vals.passed || 0),
      blocked: Number(vals.blocked || 0),
      reasons: vals.reasons && typeof vals.reasons === "object" ? { ...vals.reasons } : {},
      ...(Object.keys(copiedRoutes).length > 0 ? { routes: copiedRoutes } : {}),
    };
  }
  const incObj = incomingSources && typeof incomingSources === "object" ? incomingSources : {};
  for (const [rawSrc, rawVals] of Object.entries(incObj)) {
    const src = String(rawSrc || "").trim().toLowerCase().slice(0, 32);
    if (!src || !rawVals || typeof rawVals !== "object") continue;
    if (!out[src]) {
      out[src] = { found: 0, new: 0, price_ok: 0, passed: 0, blocked: 0, reasons: {} };
    }
    out[src].found += Math.max(0, Number.parseInt(String(rawVals.found ?? 0), 10) || 0);
    out[src].new += Math.max(0, Number.parseInt(String(rawVals.new ?? 0), 10) || 0);
    out[src].price_ok += Math.max(0, Number.parseInt(String(rawVals.price_ok ?? 0), 10) || 0);
    out[src].passed += Math.max(0, Number.parseInt(String(rawVals.passed ?? 0), 10) || 0);
    out[src].blocked += Math.max(0, Number.parseInt(String(rawVals.blocked ?? 0), 10) || 0);
    const incReasons = rawVals.reasons && typeof rawVals.reasons === "object" ? rawVals.reasons : {};
    for (const [rk, rv] of Object.entries(incReasons)) {
      const reasonKey = String(rk || "").trim().slice(0, 48);
      if (!reasonKey) continue;
      out[src].reasons[reasonKey] = Number(out[src].reasons[reasonKey] || 0) + Math.max(0, Number.parseInt(String(rv ?? 0), 10) || 0);
    }
    const incRoutes = rawVals.routes && typeof rawVals.routes === "object" ? rawVals.routes : null;
    if (incRoutes) {
      if (!out[src].routes) out[src].routes = {};
      for (const [rtName, rtVals] of Object.entries(incRoutes)) {
        const rKey = String(rtName || "").trim().toLowerCase().slice(0, 16);
        if (!rKey || !rtVals || typeof rtVals !== "object") continue;
        if (!out[src].routes[rKey]) out[src].routes[rKey] = { found: 0, new: 0 };
        out[src].routes[rKey].found += Math.max(0, Number.parseInt(String(rtVals.found ?? 0), 10) || 0);
        out[src].routes[rKey].new += Math.max(0, Number.parseInt(String(rtVals.new ?? 0), 10) || 0);
      }
    }
  }
  return out;
}

function mergeRunnerStats(existingRunners, incomingRunners) {
  const out = {};
  const copyInto = (obj) => {
    if (!obj || typeof obj !== "object") return;
    for (const [rawKey, rawVal] of Object.entries(obj)) {
      const key = String(rawKey || "").trim().toLowerCase();
      if (key !== "gha" && key !== "kr") continue;
      if (!rawVal || typeof rawVal !== "object") continue;
      if (!out[key]) out[key] = { runs: 0, updated_at: "" };
      out[key].runs += Math.max(0, Number.parseInt(String(rawVal.runs ?? 0), 10) || 0);
      const ts = String(rawVal.updated_at || "");
      if (ts && ts > out[key].updated_at) out[key].updated_at = ts;
    }
  };
  copyInto(existingRunners);
  copyInto(incomingRunners);
  return out;
}

async function handleChannelFunnelPost(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400);
  }
  const nowDate = new Date();
  const { kstDate } = toKstParts(nowDate);
  const dateKey = /^\d{4}-\d{2}-\d{2}$/.test(String(body?.date || "")) ? String(body.date) : kstDate;
  const metaKey = `source_funnel_${dateKey}`;
  let cur = { date: dateKey, runs: 0, sources: {}, runners: {}, updated_at: "" };
  const raw = await readChannelMeta(env, metaKey);
  if (raw) {
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") {
        cur = {
          date: dateKey,
          runs: Number(parsed.runs || 0),
          sources: parsed.sources || {},
          runners: parsed.runners || {},
          enuri_health: parsed.enuri_health && typeof parsed.enuri_health === "object" ? parsed.enuri_health : {},
          updated_at: String(parsed.updated_at || ""),
        };
      }
    } catch {}
  }
  const addRuns = Math.max(1, Number.parseInt(String(body?.runs ?? 1), 10) || 1);
  const nowIso = nowDate.toISOString();
  const runnerKey = String(body?.runner || "").trim().toLowerCase();
  const incomingRunners =
    runnerKey === "gha" || runnerKey === "kr"
      ? { [runnerKey]: { runs: addRuns, updated_at: nowIso } }
      : {};
  const incomingEnuri = sanitizeCompactStatsMap(body?.enuri_health || body?.source_health?.enuri_market, 16);
  const next = {
    date: dateKey,
    runs: cur.runs + addRuns,
    sources: mergeSourceFunnelEntry(cur.sources, body?.sources),
    runners: mergeRunnerStats(cur.runners, incomingRunners),
    enuri_health: Object.keys(incomingEnuri).length ? incomingEnuri : (cur.enuri_health || {}),
    updated_at: nowIso,
  };
  await writeChannelMeta(env, metaKey, JSON.stringify(next), nowIso);
  const oracleAlertSent = await evaluateOracleAndSourceHealthAlert(
    env,
    {
      enuriHealth: body?.enuri_health || body?.source_health?.enuri_market || null,
      sourceHealth: body?.source_health || null,
    },
    nowDate
  );
  return jsonResponse({ ok: true, funnel: next, oracle_alert_sent: oracleAlertSent });
}

async function readSourceFunnelSummary(env, days = 1, nowDate = new Date()) {
  const safeDays = clampInt(days, 1, 1, 7);
  const nowMs = nowDate.getTime();
  const keys = [];
  for (let i = 0; i < safeDays; i += 1) {
    const { kstDate } = toKstParts(new Date(nowMs - i * 86400 * 1000));
    keys.push(`source_funnel_${kstDate}`);
  }
  let totalRuns = 0;
  let mergedSources = {};
  let mergedRunners = {};
  let latestUpdated = "";
  for (const key of keys) {
    const raw = await readChannelMeta(env, key);
    if (!raw) continue;
    try {
      const parsed = JSON.parse(raw);
      totalRuns += Number(parsed?.runs || 0);
      mergedSources = mergeSourceFunnelEntry(mergedSources, parsed?.sources);
      mergedRunners = mergeRunnerStats(mergedRunners, parsed?.runners);
      if (parsed?.updated_at && String(parsed.updated_at) > latestUpdated) {
        latestUpdated = String(parsed.updated_at);
      }
    } catch {}
  }
  return {
    days: safeDays,
    date: toKstParts(new Date(nowMs)).kstDate,
    runs: totalRuns,
    sources: mergedSources,
    runners: mergedRunners,
    updated_at: latestUpdated,
  };
}

async function handleChannelFunnelGet(request, env, url) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const days = clampInt(url.searchParams.get("days"), 1, 1, 7);
  const funnel = await readSourceFunnelSummary(env, days);
  return jsonResponse({ ok: true, ...funnel });
}

const KR_FAILOVER_STALE_MS = 55 * 60 * 1000;
const KR_STANDBY_ALIVE_MS = 55 * 60 * 1000;
const GHA_STALE_MS = 90 * 60 * 1000;
const DROUGHT_WINDOW_MS = 4 * 3600 * 1000;
const ALERT_COOLDOWN_6H_MS = 6 * 3600 * 1000;
const ALERT_COOLDOWN_12H_MS = 12 * 3600 * 1000;
const TIER1_HEALTH_SOURCES = ["dealbago", "jirum", "etoland", "whatdeal"];

const ALERT_META_GH_DISPATCH = "last_alert_gh_dispatch";
const ALERT_META_GHA_STALE = "last_alert_gha_stale";
const ALERT_META_KR_OFFLINE = "last_alert_kr_offline";
const ALERT_META_MISSING_GH_TOKEN = "last_alert_missing_gh_token";
const ALERT_META_DROUGHT_COUPANG = "last_alert_drought_coupang";
const ALERT_META_DROUGHT_TOSS = "last_alert_drought_toss";
const ALERT_META_ORACLE_HEALTH = "last_alert_oracle_health";

const RUNNER_HEARTBEAT_KEYS = {
  kr: "kr_heartbeat",
  kr_standby: "kr_standby_heartbeat",
  gha: "gha_heartbeat",
};

function sanitizeCompactStatsMap(raw, maxEntries = 40) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const out = {};
  let count = 0;
  for (const [rawKey, rawVal] of Object.entries(raw)) {
    if (count >= maxEntries) break;
    const key = String(rawKey || "").trim().toLowerCase().slice(0, 32);
    if (!key) continue;
    if (typeof rawVal === "number" && Number.isFinite(rawVal)) {
      out[key] = Math.max(0, Math.min(1_000_000, Math.trunc(rawVal)));
      count += 1;
    } else if (typeof rawVal === "boolean") {
      out[key] = rawVal;
      count += 1;
    } else if (typeof rawVal === "string") {
      out[key] = rawVal.trim().slice(0, 64);
      count += 1;
    } else if (rawVal && typeof rawVal === "object" && !Array.isArray(rawVal)) {
      const inner = {};
      let innerCount = 0;
      for (const [ik, iv] of Object.entries(rawVal)) {
        if (innerCount >= 16) break;
        const innerKey = String(ik || "").trim().toLowerCase().slice(0, 32);
        if (!innerKey) continue;
        if (typeof iv === "number" && Number.isFinite(iv)) {
          inner[innerKey] = Math.max(0, Math.min(1_000_000, Math.trunc(iv)));
          innerCount += 1;
        } else if (typeof iv === "boolean") {
          inner[innerKey] = iv;
          innerCount += 1;
        } else if (typeof iv === "string") {
          inner[innerKey] = iv.trim().slice(0, 64);
          innerCount += 1;
        }
      }
      out[key] = inner;
      count += 1;
    }
  }
  return out;
}

async function readJsonMeta(env, key) {
  const raw = await readChannelMeta(env, key);
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

async function readKrFailoverState(env) {
  const obj = await readJsonMeta(env, "kr_failover_state");
  return {
    active: Boolean(obj?.active),
    activated_at: String(obj?.activated_at || ""),
    recovered_at: String(obj?.recovered_at || ""),
    last_kr_heartbeat_at: String(obj?.last_kr_heartbeat_at || ""),
    queue_waiting: clampInt(obj?.queue_waiting, 0, 0, 10000),
    outage_minutes: clampInt(obj?.outage_minutes, 0, 0, 1_000_000),
    reason: String(obj?.reason || "").slice(0, 64),
  };
}

function formatKoreanDuration(minutesRaw) {
  const total = Math.max(0, Math.round(Number(minutesRaw) || 0));
  if (total < 60) return `${total}분`;
  const h = Math.floor(total / 60);
  const m = total % 60;
  return m === 0 ? `${h}시간` : `${h}시간 ${m}분`;
}

function sanitizeRunnerHeartbeat(body, nowDate = new Date()) {
  const runner = String(body?.runner || "").trim().toLowerCase();
  if (!Object.prototype.hasOwnProperty.call(RUNNER_HEARTBEAT_KEYS, runner)) {
    return null;
  }
  const nowMs = nowDate.getTime();
  const nowIso = nowDate.toISOString();
  const rawTs = String(body?.ts || "").trim();
  const parsedTs = rawTs ? Date.parse(rawTs) : Number.NaN;
  const ts = Number.isFinite(parsedTs) && parsedTs <= nowMs + 5 * 60 * 1000
    ? new Date(parsedTs).toISOString()
    : nowIso;
  const rawErr = String(body?.toss_api_error || "").trim().toUpperCase().replace(/[^A-Z0-9_]/g, "").slice(0, 48);
  return {
    runner,
    ok: body?.ok === undefined ? true : Boolean(body.ok),
    exit_stage: String(body?.exit_stage || "").trim().slice(0, 64),
    queue_waiting: clampInt(body?.queue_waiting, 0, 0, 10000),
    sources: sanitizeCompactStatsMap(body?.sources, 40),
    toss_sent_today: clampInt(body?.toss_sent_today, 0, 0, 10000),
    toss_night_sent: clampInt(body?.toss_night_sent, 0, 0, 10000),
    toss_api_error: rawErr,
    enuri_health: sanitizeCompactStatsMap(body?.enuri_health, 16),
    ts,
    received_at: nowIso,
  };
}

async function readD1TossCounts(env, nowDate = new Date()) {
  const empty = { today_sent: 0, night_sent: 0, last_ts: 0, slot_counts: {} };
  try {
    const { kstDate } = toKstParts(nowDate);
    const range = kstDateUtcRange(kstDate);
    if (!range) return empty;
    const chatId = String(env?.TELEGRAM_PUBLIC_CHANNEL_ID || "@HOTpang911").trim();
    const res = await env.DB.prepare(
      `SELECT p.posted_at AS posted_at
       FROM posted_messages AS p,
            json_each(CASE WHEN json_valid(p.items_json) THEN p.items_json ELSE '[]' END) AS item
       WHERE p.chat_id = ?
         AND p.posted_at >= ? AND p.posted_at < ?
         AND item.type = 'object'
         AND (
           lower(trim(COALESCE(json_extract(item.value, '$.mall'), ''))) = 'toss'
           OR substr(lower(trim(COALESCE(json_extract(item.value, '$.deal_id'), ''))), 1, 5) = 'toss_'
           OR substr(lower(trim(COALESCE(json_extract(item.value, '$.source'), ''))), 1, 5) = 'toss_'
         )`
    ).bind(chatId, range.startIso, range.endIso).all();
    let todaySent = 0;
    let nightSent = 0;
    let lastTs = 0;
    const slotCounts = {};
    for (const row of res?.results || []) {
      const ms = Date.parse(String(row?.posted_at || ""));
      if (!Number.isFinite(ms)) continue;
      const kstHour = new Date(ms + 9 * 3600 * 1000).getUTCHours();
      let slot = "morning";
      if (kstHour >= 23 || kstHour < 8) {
        slot = "night";
        nightSent += 1;
      } else if (kstHour >= 12 && kstHour < 18) {
        slot = "afternoon";
      } else if (kstHour >= 18) {
        slot = "evening";
      }
      slotCounts[slot] = Number(slotCounts[slot] || 0) + 1;
      todaySent += 1;
      lastTs = Math.max(lastTs, Math.floor(ms / 1000));
    }
    return { today_sent: todaySent, night_sent: nightSent, last_ts: lastTs, slot_counts: slotCounts };
  } catch {
    return empty;
  }
}

async function handleRunnerHeartbeatPost(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const parsed = await readBoundedJsonObject(request, MAX_JSON_STATE_BYTES);
  if (!parsed.ok) {
    return jsonResponse({ ok: false, error: parsed.error }, parsed.status);
  }
  const nowDate = new Date();
  const nowMs = nowDate.getTime();
  const nowIso = nowDate.toISOString();
  const hb = sanitizeRunnerHeartbeat(parsed.body, nowDate);
  if (!hb) {
    return jsonResponse({ ok: false, error: "invalid_runner" }, 400);
  }
  await writeChannelMeta(env, RUNNER_HEARTBEAT_KEYS[hb.runner], JSON.stringify(hb), nowIso);

  let recovered = false;
  let failoverState = await readKrFailoverState(env);
  if (hb.runner === "kr" && failoverState.active && hb.ok) {
    const baseMs = Date.parse(failoverState.last_kr_heartbeat_at || failoverState.activated_at || "");
    const hbMs = Date.parse(hb.ts);
    const outageMinutes = Number.isFinite(baseMs) && Number.isFinite(hbMs)
      ? Math.max(0, Math.round((hbMs - baseMs) / 60000))
      : 0;
    failoverState = {
      active: false,
      activated_at: "",
      recovered_at: nowIso,
      last_kr_heartbeat_at: hb.ts,
      queue_waiting: 0,
      outage_minutes: outageMinutes,
      reason: "",
    };
    await writeChannelMeta(env, "kr_failover_state", JSON.stringify(failoverState), nowIso);
    recovered = true;
    const adminId = parseAdminChatId(env);
    if (adminId !== null && String(env?.TELEGRAM_BOT_TOKEN || "").trim()) {
      const durationText = formatKoreanDuration(outageMinutes);
      await tgApi(env, "sendMessage", {
        chat_id: adminId,
        text: `✅ <b>[자동 복구]</b> 한국 PC 수집기가 다시 정상 작동합니다.\n• 중단 시간: 약 <b>${durationText}</b>\n• 클라우드 임시 전환을 해제하고 원래 운영으로 복귀했습니다.`,
        parse_mode: "HTML",
      }).catch(() => {});
    }
  }

  let tossAlertSent = false;
  if (hb.toss_api_error === "ACCESS_DENIED" || hb.toss_api_error === "QUOTA_EXCEEDED") {
    const codeLower = hb.toss_api_error.toLowerCase();
    const runnerLabel = hb.runner === "kr_standby" ? "대기 서버" : (hb.runner === "gha" ? "클라우드" : "한국 PC");
    const msg = hb.toss_api_error === "ACCESS_DENIED"
      ? `🚨 <b>[토스 API 접근 거부]</b> 토스 셰어링크에서 <code>ACCESS_DENIED</code> 오류가 발생했습니다.\n• 발송기(${runnerLabel})의 고정 IP 등록 상태와 키를 확인해 주세요.`
      : `⚠️ <b>[토스 API 한도 초과]</b> 토스 셰어링크에서 <code>QUOTA_EXCEEDED</code> 오류가 발생했습니다.\n• 발송기(${runnerLabel}) 호출량과 일일 한도 초기화를 확인해 주세요.`;
    tossAlertSent = await sendWatchdogAlert(
      env,
      msg,
      nowMs,
      ALERT_COOLDOWN_12H_MS,
      `last_alert_toss_api_${codeLower}`
    );
  }

  return jsonResponse({
    ok: true,
    runner: hb.runner,
    heartbeat: hb,
    recovered,
    failover_active: failoverState.active,
    toss_alert_sent: tossAlertSent,
  });
}

async function handleRunnerFailoverGet(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const nowDate = new Date();
  const nowMs = nowDate.getTime();
  const [krHb, standbyHb, failoverState, d1TossCounts] = await Promise.all([
    readJsonMeta(env, "kr_heartbeat"),
    readJsonMeta(env, "kr_standby_heartbeat"),
    readKrFailoverState(env),
    readD1TossCounts(env, nowDate),
  ]);
  const lastKrAt = String(krHb?.ts || krHb?.received_at || "");
  const lastKrMs = lastKrAt ? Date.parse(lastKrAt) : Number.NaN;
  const staleMinutes = Number.isFinite(lastKrMs) ? Math.max(0, Math.floor((nowMs - lastKrMs) / 60000)) : null;

  const lastStandbyAt = String(standbyHb?.ts || standbyHb?.received_at || "");
  const lastStandbyMs = lastStandbyAt ? Date.parse(lastStandbyAt) : Number.NaN;
  const standbyAlive = Number.isFinite(lastStandbyMs) && (nowMs - lastStandbyMs) < KR_STANDBY_ALIVE_MS;

  return jsonResponse({
    ok: true,
    kr_failover_active: failoverState.active,
    last_kr_heartbeat_at: lastKrAt,
    stale_minutes: staleMinutes,
    standby_alive: standbyAlive,
    last_standby_heartbeat_at: lastStandbyAt,
    d1_toss_counts: d1TossCounts,
  });
}

async function evaluateOracleAndSourceHealthAlert(env, { enuriHealth = null, sourceHealth = null } = {}, nowDate = new Date()) {
  const nowMs = nowDate.getTime();
  const { kstHour } = toKstParts(nowDate);
  const isDaytime = kstHour >= 9 && kstHour < 23;
  const issues = [];

  if (enuriHealth && typeof enuriHealth === "object" && !Array.isArray(enuriHealth)) {
    const blocked = Math.max(0, Number.parseInt(String(enuriHealth.blocked ?? 0), 10) || 0);
    const redesignHits = Math.max(0, Number.parseInt(String(enuriHealth.redesign_hits ?? 0), 10) || 0);
    const blockedStreak = Math.max(0, Number.parseInt(String(enuriHealth.blocked_streak ?? 0), 10) || 0);
    const redesignStreak = Math.max(0, Number.parseInt(String(enuriHealth.redesign_streak ?? 0), 10) || 0);
    const enuriCount = Math.max(blockedStreak, redesignStreak, blocked + redesignHits);
    if (enuriCount >= 5) {
      issues.push(`• 에누리 시세 조회 차단/구조변경 감지 (<b>${enuriCount}회</b>)`);
    }
  }

  if (isDaytime && sourceHealth && typeof sourceHealth === "object" && !Array.isArray(sourceHealth)) {
    for (const src of TIER1_HEALTH_SOURCES) {
      const sh = sourceHealth[src];
      if (!sh || typeof sh !== "object" || Array.isArray(sh)) continue;
      const emptyStreak = Math.max(0, Number.parseInt(String(sh.empty_streak ?? 0), 10) || 0);
      const staleStreak = Math.max(0, Number.parseInt(String(sh.stale_streak ?? 0), 10) || 0);
      if (emptyStreak >= 6 || staleStreak >= 6) {
        const label = SOURCE_KR_MAP[src] || src;
        issues.push(`• 주요 수집처 <b>${label}</b> 연속 무응답/중복 (빈결과 ${emptyStreak}회 · 오래된글 ${staleStreak}회)`);
      }
    }
  }

  if (issues.length === 0) return false;
  const msg = `⚠️ <b>[수집·시세 점검 알림]</b>\n${issues.join("\n")}\n• 수집처 구조 변경이나 차단 여부를 확인해 주세요.`;
  return sendWatchdogAlert(env, msg, nowMs, ALERT_COOLDOWN_12H_MS, ALERT_META_ORACLE_HEALTH);
}

async function sendWatchdogAlert(env, message, nowMs = Date.now(), throttleMs = ALERT_COOLDOWN_6H_MS, metaKey = ALERT_META_GH_DISPATCH) {
  const adminId = parseAdminChatId(env);
  if (adminId === null || !String(env?.TELEGRAM_BOT_TOKEN || "").trim()) return false;
  const lastIso = await readChannelMeta(env, metaKey);
  if (lastIso) {
    const lastMs = Date.parse(lastIso);
    if (!Number.isNaN(lastMs) && nowMs - lastMs < throttleMs) {
      return false;
    }
  }
  await writeChannelMeta(env, metaKey, new Date(nowMs).toISOString(), new Date(nowMs).toISOString());
  try {
    await tgApi(env, "sendMessage", {
      chat_id: adminId,
      text: message,
      parse_mode: "HTML",
    });
    return true;
  } catch (err) {
    console.warn("sendWatchdogAlert failed", String(err));
    return false;
  }
}

export async function runDailyMaintenance(env, nowDate = new Date()) {
  const nowMs = nowDate.getTime();
  const cutoff30d = new Date(nowMs - 30 * 86400 * 1000).toISOString();
  const cutoff14d = new Date(nowMs - 14 * 86400 * 1000).toISOString();
  const cutoff365d = new Date(nowMs - 365 * 86400 * 1000).toISOString();

  const pruned = { sessions: 0, posts: 0, clicks: 0, links: 0, funnels: 0, deliveries: 0, reactions: 0 };
  const funnelCutoffKey = `source_funnel_${toKstParts(new Date(nowMs - 14 * 86400 * 1000)).kstDate}`;
  const cutoff14dMs = nowMs - 14 * 86400 * 1000;
  const staleLedgerCutoffMs = nowMs - 2 * 3600 * 1000;
  try {
    const rSess = await env.DB.prepare("DELETE FROM bot_sessions WHERE updated_at < ?").bind(cutoff30d).run();
    const rPost = await env.DB.prepare("DELETE FROM posted_messages WHERE posted_at < ?").bind(cutoff14d).run();
    await env.DB.prepare("DELETE FROM channel_meta WHERE key GLOB 'post_check_*' AND updated_at < ?")
      .bind(cutoff14d).run();
    await env.DB.prepare(
      `DELETE FROM channel_meta
       WHERE key GLOB 'post_check_clock:*'
         AND instr(substr(key, 18), ':') > 0
         AND CAST(substr(key, instr(substr(key, 18), ':') + 18) AS INTEGER)
             NOT IN (SELECT message_id FROM posted_messages WHERE all_closed = 0)`
    ).run().catch(() => {});
    await env.DB.prepare("DELETE FROM channel_meta WHERE key GLOB 'settlement_report_*' AND updated_at < ?")
      .bind(cutoff30d).run().catch(() => {});
    const rDeliv = await env.DB.prepare("DELETE FROM category_deliveries WHERE created_at < ?")
      .bind(cutoff14dMs).run().catch(() => ({ meta: { changes: 0 } }));
    const rReact = await env.DB.prepare("DELETE FROM post_reactions WHERE updated_at < ?")
      .bind(cutoff14d).run().catch(() => ({ meta: { changes: 0 } }));
    await env.DB.prepare("DELETE FROM search_api_ledger WHERE ts_ms < ?")
      .bind(staleLedgerCutoffMs).run().catch(() => {});
    await env.DB.prepare("DELETE FROM search_api_cache WHERE expires_at_ms <= ?")
      .bind(nowMs).run().catch(() => {});
    const rClicks = await env.DB.prepare("DELETE FROM clicks WHERE clicked_at < ?").bind(cutoff365d).run();
    const rLinks = await env.DB.prepare(
      "DELETE FROM links WHERE created_at < ? AND code NOT IN (SELECT DISTINCT code FROM clicks)"
    )
      .bind(cutoff365d)
      .run();
    const rFunnels = await env.DB.prepare(
      "DELETE FROM channel_meta WHERE key GLOB 'source_funnel_*' AND key < ?"
    )
      .bind(funnelCutoffKey)
      .run()
      .catch(() => ({ meta: { changes: 0 } }));
    pruned.sessions = Number(rSess?.meta?.changes || 0);
    pruned.posts = Number(rPost?.meta?.changes || 0);
    pruned.clicks = Number(rClicks?.meta?.changes || 0);
    pruned.links = Number(rLinks?.meta?.changes || 0);
    pruned.funnels = Number(rFunnels?.meta?.changes || 0);
    pruned.deliveries = Number(rDeliv?.meta?.changes || 0);
    pruned.reactions = Number(rReact?.meta?.changes || 0);
  } catch (err) {
    console.warn(JSON.stringify({ event: "d1_prune_error", message: String(err) }));
  }

  let webhookHealed = false;
  const botToken = String(env?.TELEGRAM_BOT_TOKEN || "").trim();
  const whSecret = String(env?.TELEGRAM_WEBHOOK_SECRET || "").trim();
  if (botToken && whSecret) {
    try {
      const baseUrl = String(env?.WORKER_BASE_URL || "https://hotpang-click.produckyou.workers.dev").replace(/\/+$/, "");
      const expectedUrl = `${baseUrl}/telegram/webhook`;
      const info = await tgApi(env, "getWebhookInfo", {});
      const allowed = Array.isArray(info?.allowed_updates) ? info.allowed_updates : [];
      if (
        info?.url !== expectedUrl ||
        !allowed.includes("chat_member") ||
        !allowed.includes("message") ||
        !allowed.includes("message_reaction_count")
      ) {
        await tgApi(env, "setWebhook", {
          url: expectedUrl,
          secret_token: whSecret,
          allowed_updates: ["message", "callback_query", "chat_member", "message_reaction_count"],
          drop_pending_updates: false,
        });
        webhookHealed = true;
        console.warn(JSON.stringify({ event: "webhook_self_healed", prev_url: info?.url || "" }));
        const adminId = parseAdminChatId(env);
        if (adminId !== null) {
          await tgApi(env, "sendMessage", {
            chat_id: adminId,
            text: "🛠️ <b>[자동 복구]</b> Telegram Webhook 설정이 유실되어 자동으로 재등록했습니다.",
            parse_mode: "HTML",
          }).catch(() => {});
        }
      }
    } catch (err) {
      console.warn(JSON.stringify({ event: "webhook_check_error", message: String(err) }));
    }
  }

  console.log(JSON.stringify({ event: "daily_maintenance", pruned, webhookHealed }));
  return { ok: true, pruned, webhookHealed };
}

async function evaluateWatchdogs(env, nowDate = new Date()) {
  const nowMs = nowDate.getTime();
  const { kstHour } = toKstParts(nowDate);

  // 1) GHA stale runner watchdog (>= 90 min since last flyer_status / gha_heartbeat)
  try {
    const [flyerUpdatedAt, ghaHb] = await Promise.all([
      readFlyerStatusUpdatedAt(env),
      readJsonMeta(env, "gha_heartbeat"),
    ]);
    const flyerMs = flyerUpdatedAt ? Date.parse(String(flyerUpdatedAt)) : Number.NaN;
    const ghaHbMs = ghaHb?.ts ? Date.parse(String(ghaHb.ts)) : Number.NaN;
    const latestGhaMs = Math.max(
      Number.isFinite(flyerMs) ? flyerMs : -1,
      Number.isFinite(ghaHbMs) ? ghaHbMs : -1
    );
    if (latestGhaMs >= 0 && nowMs - latestGhaMs >= GHA_STALE_MS) {
      const staleMin = Math.floor((nowMs - latestGhaMs) / 60000);
      await sendWatchdogAlert(
        env,
        `⚠️ <b>[자동 감시 경고]</b> 핫딜 수집기(GitHub Actions)가 <b>90분 이상</b>(약 ${formatKoreanDuration(staleMin)}) 실행 보고가 없습니다. Actions 로그를 확인해 주세요.`,
        nowMs,
        ALERT_COOLDOWN_6H_MS,
        ALERT_META_GHA_STALE
      );
    }
  } catch (err) {
    console.warn("stale watchdog check failed", String(err));
  }

  // 2) KR PC offline watchdog & failover activation (>= 55 min since last heartbeat; never false-alarm before first heartbeat)
  try {
    const [krHb, standbyHb, failoverState] = await Promise.all([
      readJsonMeta(env, "kr_heartbeat"),
      readJsonMeta(env, "kr_standby_heartbeat"),
      readKrFailoverState(env),
    ]);
    let lastKrAt = String(krHb?.ts || krHb?.received_at || "");
    let queueWaiting = clampInt(krHb?.queue_waiting, 0, 0, 10000);
    if (!lastKrAt) {
      const funnelRecent = await readSourceFunnelSummary(env, 2, nowDate);
      lastKrAt = String(funnelRecent?.runners?.kr?.updated_at || "");
    }
    const krMs = lastKrAt ? Date.parse(lastKrAt) : Number.NaN;
    if (Number.isFinite(krMs) && nowMs - krMs >= KR_FAILOVER_STALE_MS) {
      const staleMin = Math.floor((nowMs - krMs) / 60000);
      const lastStandbyAt = String(standbyHb?.ts || standbyHb?.received_at || "");
      const standbyMs = lastStandbyAt ? Date.parse(lastStandbyAt) : Number.NaN;
      const standbyAlive = Number.isFinite(standbyMs) && (nowMs - standbyMs) < KR_STANDBY_ALIVE_MS;

      if (!failoverState.active) {
        const nextFailover = {
          active: true,
          activated_at: nowDate.toISOString(),
          recovered_at: "",
          last_kr_heartbeat_at: new Date(krMs).toISOString(),
          queue_waiting: queueWaiting,
          outage_minutes: staleMin,
          reason: "kr_heartbeat_stale",
        };
        await writeChannelMeta(env, "kr_failover_state", JSON.stringify(nextFailover), nowDate.toISOString());
      }

      const queueNote = queueWaiting > 0
        ? `\n• PC에 대기 중이던 상품: <b>${queueWaiting}건</b> (복구 전까지 지연될 수 있음)`
        : "";
      const tossNote = standbyAlive
        ? "\n• 고정 IP 대기 서버가 정상이라 토스 딜 수집을 이어갑니다."
        : "\n• 고정 IP 대기 서버가 없어 <b>토스 딜은 잠시 중단</b>됩니다.";
      await sendWatchdogAlert(
        env,
        `⚠️ <b>[자동 감시 경고]</b> 한국 PC 수집기(KR Runner)가 <b>55분 이상</b>(약 ${formatKoreanDuration(staleMin)}) 응답이 없어 클라우드 임시 전환을 켰습니다.${queueNote}${tossNote}\n• PC 전원·인터넷·작업 스케줄러를 확인해 주세요.`,
        nowMs,
        ALERT_COOLDOWN_6H_MS,
        ALERT_META_KR_OFFLINE
      );
    }
  } catch (err) {
    console.warn("kr watchdog check failed", String(err));
  }

  // 3) Daytime (09:00-23:00 KST) 4h drought alerts for Coupang and Toss separately
  if (kstHour >= 9 && kstHour < 23) {
    try {
      const chatId = String(env?.TELEGRAM_PUBLIC_CHANNEL_ID || "@HOTpang911").trim();
      const droughtScanCutoffIso = new Date(nowMs - 48 * 3600 * 1000).toISOString();
      const hasAnyPost = await env.DB.prepare(
        "SELECT 1 FROM posted_messages WHERE chat_id = ? LIMIT 1"
      ).bind(chatId).first();
      if (hasAnyPost) {
        const res = await env.DB.prepare(
          `SELECT
             CASE
               WHEN lower(trim(COALESCE(json_extract(item.value, '$.mall'), ''))) = 'toss'
                 OR substr(lower(trim(COALESCE(json_extract(item.value, '$.deal_id'), ''))), 1, 5) = 'toss_'
                 OR substr(lower(trim(COALESCE(json_extract(item.value, '$.source'), ''))), 1, 5) = 'toss_'
                 THEN 'toss'
               ELSE 'coupang'
             END AS mall,
             MAX(p.posted_at) AS last_posted_at
           FROM posted_messages AS p,
                json_each(CASE WHEN json_valid(p.items_json) THEN p.items_json ELSE '[]' END) AS item
           WHERE p.chat_id = ?
             AND p.posted_at >= ?
             AND item.type = 'object'
           GROUP BY mall`
        ).bind(chatId, droughtScanCutoffIso).all();
        const latestByMall = { coupang: null, toss: null };
        for (const row of res?.results || []) {
          const mall = String(row?.mall || "");
          if (mall !== "coupang" && mall !== "toss") continue;
          const ms = Date.parse(String(row?.last_posted_at || ""));
          if (Number.isFinite(ms)) latestByMall[mall] = ms;
        }
        for (const mall of ["coupang", "toss"]) {
          const lastMs = latestByMall[mall];
          if (lastMs !== null && nowMs - lastMs < DROUGHT_WINDOW_MS) continue;
          const gapText = lastMs !== null
            ? formatKoreanDuration(Math.floor((nowMs - lastMs) / 60000))
            : "48시간 이상";
          if (mall === "coupang") {
            await sendWatchdogAlert(
              env,
              `⚠️ <b>[쿠팡 발송 공백 알림]</b> 낮 시간대인데 쿠팡 핫딜이 <b>4시간 이상</b>(약 ${gapText}) 올라오지 않았습니다.\n• 수집처 차단 여부와 시세 기준을 확인해 주세요.`,
              nowMs,
              ALERT_COOLDOWN_6H_MS,
              ALERT_META_DROUGHT_COUPANG
            );
          } else {
            await sendWatchdogAlert(
              env,
              `⚠️ <b>[토스 발송 공백 알림]</b> 낮 시간대인데 토스 핫딜이 <b>4시간 이상</b>(약 ${gapText}) 올라오지 않았습니다.\n• 한국 PC 상태와 토스 API 응답을 확인해 주세요.`,
              nowMs,
              ALERT_COOLDOWN_6H_MS,
              ALERT_META_DROUGHT_TOSS
            );
          }
        }
      }
    } catch (err) {
      console.warn("drought watchdog check failed", String(err));
    }
  }
}

export async function runScheduledDispatch(env, nowDate = new Date()) {
  const kst = new Date(nowDate.getTime() + 9 * 3600 * 1000);
  const kstHour = kst.getUTCHours();
  const kstMinute = kst.getUTCMinutes();
  const { kstDate } = toKstParts(nowDate);
  const nowMs = nowDate.getTime();

  if (kstHour === 4) {
    const lastMaintDate = await readChannelMeta(env, "last_maintenance_date");
    if (lastMaintDate !== kstDate) {
      await runDailyMaintenance(env, nowDate)
        .then(async (res) => {
          if (res?.ok) {
            await writeChannelMeta(env, "last_maintenance_date", kstDate, nowDate.toISOString());
          }
        })
        .catch((err) => {
          console.warn(JSON.stringify({ event: "daily_maintenance_error", message: String(err) }));
        });
    }
  }

  // Always run watchdogs & KR failover evaluation on every */5 tick, before quiet-hours or token checks
  await evaluateWatchdogs(env, nowDate);

  const ghToken = String(env?.GH_DISPATCH_TOKEN || "").trim();
  if (!ghToken) {
    await sendWatchdogAlert(
      env,
      "🚨 <b>[설정 누락 경고]</b> 클라우드 수집기 호출용 <code>GH_DISPATCH_TOKEN</code>이 비어 있습니다.\n• Cloudflare Worker 환경 변수 설정을 확인해 주세요.",
      nowMs,
      ALERT_COOLDOWN_12H_MS,
      ALERT_META_MISSING_GH_TOKEN
    );
    console.warn(JSON.stringify({ event: "cron_dispatch", skipped: true, reason: "missing_gh_token" }));
    return { ok: false, skipped: true, reason: "missing_gh_token" };
  }

  if (kstHour >= 0 && kstHour < 7 && kstMinute % 20 !== 0) {
    console.log(JSON.stringify({ event: "cron_dispatch", skipped: true, reason: "quiet_hours", kstHour, kstMinute }));
    return { ok: true, skipped: true, reason: "quiet_hours", kstHour, kstMinute };
  }

  const owner = String(env?.GH_REPO_OWNER || "produckyou-design").trim();
  const repo = String(env?.GH_REPO_NAME || "coupang-hotdeal-bot").trim();
  const wf = String(env?.GH_WORKFLOW_FILE || "deal_pusher.yml").trim();
  const dispatchUrl = `https://api.github.com/repos/${owner}/${repo}/actions/workflows/${wf}/dispatches`;

  let res = null;
  let lastErr = null;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      res = await fetch(dispatchUrl, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${ghToken}`,
          Accept: "application/vnd.github+json",
          "Content-Type": "application/json",
          "User-Agent": "hotpang-click-worker",
          "X-GitHub-Api-Version": "2022-11-28",
        },
        body: JSON.stringify({ ref: "main" }),
      });
      if (res.ok || (res.status !== 429 && res.status < 500)) {
        break;
      }
      if (attempt === 0) {
        await new Promise((resolve) => setTimeout(resolve, 1500));
      }
    } catch (err) {
      lastErr = err;
      if (attempt === 0) {
        await new Promise((resolve) => setTimeout(resolve, 1500));
      }
    }
  }

  const ok = Boolean(res && res.ok);
  const status = res ? res.status : 0;
  const prevStreakRaw = await readChannelMeta(env, "dispatch_fail_streak");
  const prevStreak = Number.parseInt(prevStreakRaw || "0", 10) || 0;

  if (ok) {
    if (prevStreak > 0) {
      await writeChannelMeta(env, "dispatch_fail_streak", "0", nowDate.toISOString());
    }
    if (prevStreak >= 3) {
      const adminId = parseAdminChatId(env);
      if (adminId !== null && String(env?.TELEGRAM_BOT_TOKEN || "").trim()) {
        await tgApi(env, "sendMessage", {
          chat_id: adminId,
          text: "✅ <b>[자동 복구]</b> GitHub Actions 스케줄 트리거가 정상 복구되었습니다.",
          parse_mode: "HTML",
        }).catch(() => {});
      }
    }
  } else {
    const nextStreak = prevStreak + 1;
    await writeChannelMeta(env, "dispatch_fail_streak", String(nextStreak), nowDate.toISOString());
    if (nextStreak >= 3) {
      const authHint =
        status === 401 || status === 403
          ? "\n• <code>GH_DISPATCH_TOKEN</code> 만료 또는 권한 오류일 수 있습니다. PAT 갱신을 확인하세요."
          : "";
      const errDetail = lastErr ? ` (${String(lastErr)})` : ` (HTTP ${status})`;
      await sendWatchdogAlert(
        env,
        `🚨 <b>[자동 감시 경고]</b> GitHub Actions 스케줄 호출이 <b>${nextStreak}회 연속</b> 실패했습니다.${errDetail}${authHint}`,
        nowMs,
        ALERT_COOLDOWN_6H_MS,
        ALERT_META_GH_DISPATCH
      );
    }
  }

  console.log(JSON.stringify({ event: "cron_dispatch", ok, status, kstHour, kstMinute }));
  return { ok, status, kstHour, kstMinute };
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const method = String(request.method || "GET").toUpperCase();
    const path = url.pathname;

    if (method === "GET" && path === "/health") {
      return jsonResponse({ ok: true, service: "hotpang-click" });
    }
    if (method === "POST" && path === "/telegram/webhook") {
      return handleTelegramWebhook(request, env, ctx, url.origin);
    }
    if (path === "/api/public/feed") {
      if (method === "OPTIONS") {
        return new Response(null, { status: 204, headers: publicCorsHeaders("public, max-age=86400") });
      }
      if (method === "GET") return handlePublicFeed(env, url);
    }
    if (method === "GET" && path === "/rss.xml") {
      return handlePublicRssFeed(env);
    }
    if (method === "POST" && path === "/api/links") {
      return handleCreateLink(request, env, url.origin);
    }
    if (method === "GET" && path === "/api/admin/user-stats") {
      return handleAdminUserStats(request, env);
    }
    if (method === "GET" && path === "/api/links/by-products") {
      return handleLookupLinksByProducts(request, env, url);
    }
    if (method === "GET" && path === "/api/stats") {
      return handleStats(request, env, url);
    }
    if (path === "/api/channel/members") {
      if (method === "GET") return handleChannelMembersGet(request, env);
      if (method === "POST") return handleChannelMembersPost(request, env);
    }
    if (path === "/api/channel/status") {
      if (method === "GET") return handleChannelStatusGet(request, env);
      if (method === "POST") return handleChannelStatusPost(request, env);
    }
    if (path === "/api/channel/funnel") {
      if (method === "GET") return handleChannelFunnelGet(request, env, url);
      if (method === "POST") return handleChannelFunnelPost(request, env);
    }
    if (method === "GET" && path === "/api/channel/reactions") {
      return handleChannelReactionsGet(request, env, url);
    }
    if (path === "/api/sales/state") {
      if (method === "GET") return handleSalesStateGet(request, env);
      if (method === "POST") return handleSalesStatePost(request, env);
    }
    if (path === "/api/toss/sales/state") {
      if (method === "GET") return handleTossSalesStateGet(request, env);
      if (method === "POST") return handleTossSalesStatePost(request, env);
    }
    if (path === "/api/toss/perf-summary") {
      if (method === "GET") return handleTossPerfSummaryGet(request, env);
      if (method === "POST") return handleTossPerfSummaryPost(request, env);
    }
    if (method === "POST" && path === "/api/runner/heartbeat") {
      return handleRunnerHeartbeatPost(request, env);
    }
    if (method === "GET" && path === "/api/runner/failover") {
      return handleRunnerFailoverGet(request, env);
    }
    if (method === "POST" && path === "/api/admin/settlement-report") {
      return handleSettlementReportPost(request, env);
    }
    if (path.startsWith("/api/history/")) {
      if (!isAuthorized(request, env)) return new Response(null, {status: 401});
      if (!env.PRICE_ARCHIVE) return new Response(null, {status: 503});
      const headers = new Headers();
      for (const name of ["X-Previous", "X-History", "X-Digest"]) {
        if (request.headers.has(name)) headers.set(name, request.headers.get(name));
      }
      return env.PRICE_ARCHIVE.fetch("https://history.internal/" + path.slice("/api/history/".length), {
        method, headers, body: method === "PUT" ? request.body : null,
      });
    }
    if (path === "/api/price-sync") {
      if (method === "GET") return handlePriceSyncGet(request, env);
      if (method === "POST") return handlePriceSyncPost(request, env);
    }
    if (method === "POST" && path === "/api/posts") {
      return handleCreatePost(request, env, ctx);
    }
    if (method === "GET" && path === "/api/posts/active") {
      return handleGetActivePosts(request, env, url);
    }
    if (method === "GET" && path === "/api/posts/published-deal-ids") {
      return handlePublishedDealIds(request, env, url);
    }
    if (method === "POST" && path === "/api/channel/live-board/sync") {
      return handleLiveBoardSync(request, env);
    }
    if (method === "POST" && path === "/api/search-budget/acquire") {
      return handleSearchBudgetAcquire(request, env, ctx);
    }
    if (method === "POST" && path === "/api/search-budget/complete") {
      return handleSearchBudgetComplete(request, env);
    }
    if (method === "GET" && path === "/api/search-budget/status") {
      return handleSearchBudgetStatus(request, env);
    }
    if (method === "POST" && path === "/api/posts/check-claim") {
      return handlePostCheckClaim(request, env);
    }
    if (method === "POST" && path === "/api/posts/check-attempt") {
      return handlePostCheckAttempt(request, env);
    }
    if (method === "POST" && path === "/api/posts/update") {
      return handleUpdatePost(request, env, ctx);
    }
    if (path === "/api/alerts") {
      if (method === "GET") return handleGetAlerts(request, env, url);
      if (method === "POST") return handleCreateAlert(request, env, url.origin);
      if (method === "DELETE") return handleDeleteAlert(request, env, url);
    }
    if (method === "POST" && path === "/api/alerts/prefs") {
      return handleAlertPrefs(request, env);
    }
    if (method === "POST" && path === "/api/alerts/hits") {
      return handleAlertHits(request, env);
    }
    if (method === "POST" && path === "/api/alerts/category-enqueue") {
      return handleEnqueueCategoryAlerts(request, env, ctx);
    }
    if (method === "GET" && path === "/api/alerts/recent") {
      return handleRecentAlertMatches(request, env, url);
    }
    if (method === "GET" && path === "/api/alerts/stats") {
      return handleAlertStats(request, env);
    }
    if (method === "POST" && path === "/api/category-digests/claim") {
      if (!isAuthorized(request, env)) {
        return jsonResponse({ ok: false, error: "unauthorized" }, 401);
      }
      const res = await claimReadyFoodDigests(env);
      return jsonResponse({ ok: true, batches: res.batches });
    }
    if (method === "POST" && path === "/api/category-digests/ack") {
      if (!isAuthorized(request, env)) {
        return jsonResponse({ ok: false, error: "unauthorized" }, 401);
      }
      let body = {};
      try {
        body = await request.json();
      } catch {
        return jsonResponse({ ok: false, error: "invalid_json" }, 400);
      }
      const res = await ackFoodDigestDelivery(env, body);
      return jsonResponse({ ok: Boolean(res.ok), updated: res.updated, state: res.state });
    }
    if ((method === "GET" || method === "HEAD") && path.startsWith("/r/")) {
      const code = path.slice(3).split("/")[0];
      return handleRedirect(request, env, ctx, code);
    }

    return jsonResponse({ ok: false, error: "not_found" }, 404);
  },

  async scheduled(controller, env, ctx) {
    const scheduledMs = controller?.scheduledTime || Date.now();
    const nowDate = new Date(scheduledMs);
    const kstMinute = new Date(scheduledMs + 9 * 3600 * 1000).getUTCMinutes();
    const tasks = [
      runScheduledDispatch(env, nowDate),
      drainCategoryDeliveries(env, tgApi),
    ];
    if (kstMinute % 15 === 0) {
      tasks.push(syncLiveDealsBoard(env, tgApi, { nowDate }).catch(() => {}));
    }
    const job = Promise.all(tasks).catch((err) => {
      console.error(JSON.stringify({ event: "cron_dispatch_error", message: String(err) }));
    });
    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(job);
    } else {
      await job;
    }
  },
};
