import { isMeasuredBasis, isTossOwnMeasuredBasis, formatShortBasis, formatPriceConditionLabel } from "./price_basis.js";
import {
  createDeeplink,
  formatChannelSplitBlock,
  formatDailySalesBlock,
  formatOrderSourceBadge,
  formatTopItemsSummaryBlock,
  getAllOrderReports,
  getClickReport,
  getCommissionReport,
  searchProducts,
  summarizePartnerStats,
  summarizeTopItems,
} from "./coupang_api.js";

import { dealPreview, firstDealPreview } from "./deal_preview.js";
import { categoryLabels, categoryMenu } from "./category_alerts.js";
import {guideWelcome,handleGuideTap} from "./alert_guide.js";
import {
  buildMallDigestPayload,
  queryActiveChannelDeals,
  isOfficialTossUrl,
  TOP_DISCLOSURE_HTML,
  TOSS_TOP_DISCLOSURE_HTML,
  DUAL_TOP_DISCLOSURE_HTML,
} from "./live_deals.js";
import { topicFor, topics } from "./deal_topics.js";

const ALERT_PRESETS = ["생수", "닭가슴살", "에어팟", "라면", "물티슈", "커피"];
const SEARCH_PRESETS = ["생수", "세제", "기저귀", "커피", "휴지", "간식"];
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
  coupang_reco: "추천상품(관측)",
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
  catbest_shadow: "카테고리베스트",
  it_seed_shadow: "시드감시(3%·효자)",
  direct_tracker: "쿠팡직접추적",
};
const JOINED_STATUSES = new Set(["member", "administrator", "creator"]);
const LEFT_STATUSES = new Set(["left", "kicked"]);

export function esc(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function sourceKr(code) {
  const key = String(code || "").trim().toLowerCase();
  return SOURCE_KR_MAP[key] || key || "기타";
}

function kstDateObj(nowDate = new Date()) {
  return new Date(nowDate.getTime() + 9 * 3600 * 1000);
}

function formatKstYmd(nowDate = new Date()) {
  const k = kstDateObj(nowDate);
  const y = k.getUTCFullYear();
  const m = String(k.getUTCMonth() + 1).padStart(2, "0");
  const d = String(k.getUTCDate()).padStart(2, "0");
  return `${y}${m}${d}`;
}

function formatKstMonthStartYmd(nowDate = new Date()) {
  const k = kstDateObj(nowDate);
  return `${k.getUTCFullYear()}${String(k.getUTCMonth() + 1).padStart(2, "0")}01`;
}

function formatKstHm(isoStr) {
  try {
    const dt = new Date(String(isoStr || ""));
    if (Number.isNaN(dt.getTime())) return "";
    const k = kstDateObj(dt);
    const m = String(k.getUTCMonth() + 1).padStart(2, "0");
    const d = String(k.getUTCDate()).padStart(2, "0");
    const hh = String(k.getUTCHours()).padStart(2, "0");
    const mm = String(k.getUTCMinutes()).padStart(2, "0");
    return `${m}/${d} ${hh}:${mm}`;
  } catch {
    return "";
  }
}

export function parseAdminChatId(env) {
  const raw = String(env?.TELEGRAM_ADMIN_CHAT_ID ?? "").trim();
  if (!raw || !/^-?\d+$/.test(raw)) return null;
  const parsed = Number.parseInt(raw, 10);
  if (!Number.isSafeInteger(parsed) || parsed === 0) return null;
  return parsed;
}

export function isAdmin(env, uid) {
  const adminId = parseAdminChatId(env);
  return adminId !== null && Number(uid) === adminId;
}

export function isAdminUpdate(env, user, chat) {
  if (parseAdminChatId(env) === null) return false;
  if (user && isAdmin(env, user.id)) return true;
  if (chat && isAdmin(env, chat.id)) return true;
  return false;
}

function normalizeKeyword(raw) {
  return String(raw || "").trim().replace(/\s+/g, "").toLowerCase();
}

function sanitizeExcludeTermsList(raw) {
  const parts = Array.isArray(raw) ? raw : String(raw || "").split(",");
  const clean = [];
  const seen = new Set();
  for (const p of parts) {
    const tok = String(p || "").trim().replace(/^-+/, "").replace(/\s+/g, " ");
    const norm = normalizeKeyword(tok);
    if (!norm || seen.has(norm)) continue;
    seen.add(norm);
    clean.push(tok.slice(0, 20));
    if (clean.length >= 8) break;
  }
  return clean;
}

function formatWonCompact(price) {
  if (price <= 0) return "";
  if (price >= 10000 && price % 10000 === 0) return `${Math.floor(price / 10000)}만↓`;
  if (price >= 10000 && price % 1000 === 0) return `${(price / 10000).toFixed(1)}만↓`;
  return `${price.toLocaleString("en-US")}원↓`;
}

function formatScopedAlertLabel(kw) {
  const raw = String(kw || "").trim();
  const low = raw.toLowerCase();
  if (low.startsWith("opt:")) {
    const rest = low.slice(4);
    const mPid = /^pid:([^:]+)/.exec(rest);
    const pidPart = mPid ? `#${mPid[1]}` : "";
    const mVol = /:vol:([^:]+)/.exec(rest);
    const mW = /:(?:wt|w):([^:]+)/.exec(rest);
    const mCnt = /:n(\d+)/.exec(rest);
    const spec = [mVol?.[1] || mW?.[1], mCnt ? `${mCnt[1]}개` : ""].filter(Boolean).join("×");
    if (pidPart && spec) return `📉 구성추적 ${pidPart} (${spec})`;
    if (pidPart) return `📉 옵션추적 ${pidPart}`;
    return "📉 구성추적";
  }
  if (low.startsWith("pid:")) return `📉 상품추적 #${raw.slice(4)}`;
  return raw;
}

function formatScopedDeleteLabel(kw) {
  const raw = String(kw || "").trim();
  const low = raw.toLowerCase();
  if (low.startsWith("opt:")) {
    const mPid = /^opt:pid:([^:]+)/.exec(low);
    return mPid ? `#${mPid[1].slice(0, 8)} 구성` : "구성추적";
  }
  if (low.startsWith("pid:")) return `#${raw.slice(4, 12)}`;
  return raw.length > 10 ? `${raw.slice(0, 9)}…` : raw;
}

export function formatAlertConditionBadge(row) {
  const kw = String(row?.keyword || "").trim();
  const parts = [];
  const maxP = Number.parseInt(String(row?.max_price || 0), 10) || 0;
  const minD = Number.parseInt(String(row?.min_discount || 0), 10) || 0;
  const excl = sanitizeExcludeTermsList(row?.exclude_terms || "");
  if (maxP > 0) parts.push(formatWonCompact(maxP));
  if (minD > 0) parts.push(`${minD}%↑`);
  for (const ex of excl.slice(0, 2)) parts.push(`-${ex}`);
  if (excl.length > 2) parts.push(`외 ${excl.length - 2}제외`);
  const dispKw = formatScopedAlertLabel(kw);
  return parts.length > 0 ? `${dispKw} (${parts.join(" · ")})` : dispKw;
}

const DISCOUNT_FILTER_RE = /(?:(?<=^)|(?<=\s))(?:>=\s*(\d{1,2})\s*%|(\d{1,2})\s*%\s*(?:이상|↑|\+|할인|초과))(?=\s|$)/i;
const MAN_CHEON_PRICE_FILTER_RE = /(?:(?<=^)|(?<=\s))(?:(?:~|<=|최대)\s*(\d+)\s*만\s*(\d+(?:\.\d+)?)\s*천\s*원?|(\d+)\s*만\s*(\d+(?:\.\d+)?)\s*천\s*원?\s*(?:이하|미만|까지|↓))(?=\s|$)/;
const MAN_PRICE_FILTER_RE = /(?:(?<=^)|(?<=\s))(?:(?:~|<=|최대)\s*(\d+(?:\.\d+)?)\s*만\s*원?|(\d+(?:\.\d+)?)\s*만\s*원?\s*(?:이하|미만|까지|↓))(?=\s|$)/;
const CHEON_PRICE_FILTER_RE = /(?:(?<=^)|(?<=\s))(?:(?:~|<=|최대)\s*(\d+(?:\.\d+)?)\s*천\s*원?|(\d+(?:\.\d+)?)\s*천\s*원?\s*(?:이하|미만|까지|↓))(?=\s|$)/;
const WON_PRICE_FILTER_RE = /(?:(?<=^)|(?<=\s))(?:(?:~|<=|최대)\s*(\d[\d,]{2,})\s*원?|(\d[\d,]{2,})\s*(?:원\s*(?:이하|미만|까지|↓)|(?:이하|미만|까지|↓)))(?=\s|$)/;
const EXCLUDE_TERM_RE = /(?:(?<=^)|(?<=\s))-([^\s,]+)/g;

export function splitAlertInputs(rawText) {
  return String(rawText || "")
    .split(/(?:[;\r\n]+|,(?!\d{3}(?:\D|$)))+/)
    .map((k) => k.trim())
    .filter(Boolean)
    .slice(0, 5);
}

export function parseAlertInput(rawText) {
  let text = String(rawText || "").trim().replace(/\s+/g, " ");
  let excludeTerms = [];
  let minDiscount = 0;
  let maxPrice = 0;

  const exclFound = Array.from(text.matchAll(EXCLUDE_TERM_RE)).map((m) => m[1]);
  if (exclFound.length > 0) {
    excludeTerms = sanitizeExcludeTermsList(exclFound);
    text = text.replace(EXCLUDE_TERM_RE, " ");
  }
  const mDisc = DISCOUNT_FILTER_RE.exec(text);
  if (mDisc) {
    const dVal = Number.parseInt(mDisc[1] || mDisc[2], 10);
    if (dVal >= 5 && dVal <= 90) minDiscount = dVal;
    text = text.replace(DISCOUNT_FILTER_RE, " ");
  }
  const mManCheon = MAN_CHEON_PRICE_FILTER_RE.exec(text);
  if (mManCheon) {
    const manPart = Number.parseInt(mManCheon[1] || mManCheon[3], 10);
    const cheonPart = Number.parseFloat(mManCheon[2] || mManCheon[4]);
    const pVal = Math.round(manPart * 10000 + cheonPart * 1000);
    if (pVal >= 1000 && pVal <= 100000000) maxPrice = pVal;
    text = text.replace(MAN_CHEON_PRICE_FILTER_RE, " ");
  }
  if (maxPrice === 0) {
    const mMan = MAN_PRICE_FILTER_RE.exec(text);
    if (mMan) {
      const pVal = Math.round(Number.parseFloat(mMan[1] || mMan[2]) * 10000);
      if (pVal >= 1000 && pVal <= 100000000) maxPrice = pVal;
      text = text.replace(MAN_PRICE_FILTER_RE, " ");
    }
  }
  if (maxPrice === 0) {
    const mCheon = CHEON_PRICE_FILTER_RE.exec(text);
    if (mCheon) {
      const pVal = Math.round(Number.parseFloat(mCheon[1] || mCheon[2]) * 1000);
      if (pVal >= 1000 && pVal <= 100000000) maxPrice = pVal;
      text = text.replace(CHEON_PRICE_FILTER_RE, " ");
    }
  }
  if (maxPrice === 0) {
    const mWon = WON_PRICE_FILTER_RE.exec(text);
    if (mWon) {
      const wVal = Number.parseInt((mWon[1] || mWon[2] || "").replaceAll(",", ""), 10);
      if (wVal >= 1000 && wVal <= 100000000) maxPrice = wVal;
      text = text.replace(WON_PRICE_FILTER_RE, " ");
    }
  }
  const keyword = text.trim().replace(/\s+/g, " ");
  return {
    keyword,
    keyword_norm: normalizeKeyword(keyword),
    max_price: maxPrice,
    min_discount: minDiscount,
    exclude_terms: excludeTerms,
  };
}

const CORE_MONITORED_SOURCES = ["arca", "ppomppu", "jirum", "dealbago", "lowchart"];

function buildChannelPostUrl(chatId, messageId) {
  const pub = String(chatId || "").trim();
  const mid = Number(messageId || 0);
  if (!pub.startsWith("@") || mid <= 0) return "";
  return `https://t.me/${pub.slice(1)}/${mid}`;
}

const SUBTOPIC_LABEL_MAP = (() => {
  const map = new Map();
  for (const [parent, children] of Object.entries(topics || {})) {
    for (const [subId, subLabel] of children) {
      map.set(`${parent}.${subId}`, subLabel);
    }
  }
  return map;
})();

function formatCategoryName(rawCat) {
  const raw = String(rawCat || "").trim();
  if (!raw) return "";
  const [parent, child] = raw.split(".");
  const parentLabel = categoryLabels.get(parent) || parent;
  if (!child) return parentLabel;
  const childLabel = SUBTOPIC_LABEL_MAP.get(raw) || child;
  return `${parentLabel} · ${childLabel}`;
}

function formatRecentPostLines(recentPosts, maxItems = 3) {
  const lines = [];
  for (const row of (recentPosts || []).slice(0, maxItems)) {
    const items = Array.isArray(row?.items) ? row.items : [];
    const first = items[0] || {};
    let title = String(first.short_title || first.clean_title || `게시물 #${row?.message_id || ""}`).trim();
    if (title.length > 22) title = `${title.slice(0, 21).trimEnd()}…`;
    const hm = formatKstHm(row?.posted_at || "");
    const timeTag = hm ? `[${hm}] ` : "";
    const closedTag = Number(row?.all_closed || 0) === 1 ? "[종료] " : "";
    const extraTag = items.length > 1 ? ` 외 ${items.length - 1}건` : "";
    const postUrl = buildChannelPostUrl(row?.chat_id, row?.message_id);
    const titleHtml = postUrl
      ? `<a href="${esc(postUrl)}">${esc(title)}</a>`
      : esc(title);
    const disc = Number(first.discount_rate || 0);
    const price = Number(first.sale_price || 0);
    const priceParts = [];
    if (disc > 0) priceParts.push(`${disc}%↓`);
    if (price > 0) priceParts.push(`${price.toLocaleString("en-US")}원`);
    const priceSuffix = priceParts.length > 0 ? ` · ${priceParts.join(" ")}` : "";
    lines.push(`  • ${timeTag}${closedTag}${titleHtml}${extraTag}${priceSuffix}`);
  }
  return lines;
}

function nextScheduledSlotLabel(nowDate = new Date()) {
  const k = kstDateObj(nowDate);
  const h = k.getUTCHours();
  if (h < 8) return "08시 1차 아침";
  if (h < 12) return "12시 2차 점심";
  if (h < 19) return "19시 3차 저녁";
  return "내일 08시 1차 아침";
}

function formatWaitingQueueBlock(waitingItems, waitingCount) {
  const items = Array.isArray(waitingItems) ? waitingItems : [];
  if (waitingCount <= 0 && items.length === 0) {
    return "\n\n⏳ <b>발송 대기 상품</b>\n  • 현재 대기 중인 상품이 없습니다.";
  }
  if (waitingCount > 0 && items.length === 0) {
    return "\n\n⏳ <b>발송 대기 상품</b>\n  • 대기 목록 동기화 중입니다. (다음 5분 주기 반영)";
  }
  const bucketLabels = [
    ["food", "🍽️ 식품"],
    ["living", "🏠 생활·잡화"],
    ["it", "💻 IT 단독"],
  ];
  const groups = new Map([["food", []], ["living", []], ["it", []]]);
  for (const it of items) {
    const b = it?.bucket === "food" || it?.bucket === "it" ? it.bucket : "living";
    groups.get(b).push(it);
  }
  const lines = [];
  let shown = 0;
  for (const [bKey, bTitle] of bucketLabels) {
    const list = groups.get(bKey) || [];
    if (list.length === 0 || shown >= 12) continue;
    lines.push(`${bTitle} (${list.length}건)`);
    for (const it of list) {
      if (shown >= 12) break;
      const rawTitle = String(it?.title || "").trim() || "쿠팡 핫딜";
      const title = rawTitle.length > 24 ? `${rawTitle.slice(0, 23).trimEnd()}…` : rawTitle;
      const rawUrl = String(it?.url || "").trim();
      const safeUrl = /^https:\/\/link\.coupang\.com\/(?:a\/[A-Za-z0-9]+$|re\/AFFSDP\?)/.test(rawUrl) ? rawUrl : "";
      const titleHtml = safeUrl ? `<a href="${esc(safeUrl)}">${esc(title)}</a>` : esc(title);
      const qTs = Number(it?.queued_at || 0);
      const hmFull = qTs > 0 ? formatKstHm(new Date(qTs * 1000).toISOString()) : "";
      const hhmm = hmFull ? (hmFull.split(" ")[1] || hmFull) : "";
      const timePrefix = hhmm ? `[${hhmm}] ` : "";
      const lowPrefix = it?.is_30d_low ? "🏆 " : "";
      const disc = Number(it?.discount_rate || 0);
      const sale = Number(it?.sale_price || 0);
      const priceParts = [];
      if (disc > 0) priceParts.push(`${disc}%↓`);
      if (sale > 0) priceParts.push(`${sale.toLocaleString("en-US")}원`);
      const priceHtml = priceParts.length > 0 ? ` · <b>${esc(priceParts.join(" "))}</b>` : "";
      const srcKey = String(it?.source || "").trim().toLowerCase();
      const srcLabel = DASHBOARD_SHORT_NAME[srcKey] || SOURCE_KR_MAP[srcKey] || srcKey;
      const metaParts = [];
      if (it?.shipping_label) metaParts.push(esc(it.shipping_label));
      if (srcLabel) metaParts.push(esc(srcLabel));
      const chartDays = Number(it?.chart_days || 0);
      if (chartDays >= 7) metaParts.push(`차트 ${chartDays}일`);
      const metaSuffix = metaParts.length > 0 ? ` (${metaParts.join(" · ")})` : "";
      lines.push(`  • ${timePrefix}${lowPrefix}${titleHtml}${priceHtml}${metaSuffix}`);
      shown += 1;
    }
  }
  const omitted = Math.max(0, Math.max(Number(waitingCount || 0), items.length) - shown);
  if (omitted > 0) {
    lines.push(`  • … 외 ${omitted.toLocaleString("en-US")}건`);
  }
  return `\n\n⏳ <b>발송 대기 상품</b>\n${lines.join("\n")}`;
}

const DASHBOARD_COMMUNITY_SOURCES = ["arca", "ruliweb", "ppomppu", "dealbada", "clien", "city", "eomisae", "coolenjoy", "fmkorea"];
const DASHBOARD_AGGREGATOR_SOURCES = ["jirum", "lowchart", "dealbago", "dealbago_comm", "whatdeal", "ohmyget", "dealspot"];
const DASHBOARD_API_SOURCES = [
  "goldbox_auto",
  "rank_surge",
  "direct_tracker",
  "unit_anomaly",
  "coupang_pl",
  "catbest_shadow",
  "it_seed_shadow",
];
const DASHBOARD_SHORT_NAME = {
  arca: "아카라이브",
  ruliweb: "루리웹",
  ppomppu: "뽐뿌",
  dealbada: "딜바다",
  clien: "클리앙",
  city: "씨티",
  eomisae: "어미새",
  coolenjoy: "쿨엔조이",
  fmkorea: "에펨코리아",
  jirum: "지름알림",
  lowchart: "로우차트",
  dealbago: "딜바고",
  dealbago_comm: "딜바고(커뮤)",
  whatdeal: "왓딜",
  ohmyget: "오마이겟",
  ohmyget_rss: "오마이겟(RSS)",
  hotdealmoeum: "핫딜모음",
  etoland: "이토랜드",
  dogdrip: "개드립",
  geniealert: "지니알림",
  dealspot: "딜스팟",
  goldbox_auto: "골드박스(자체)",
  rank_surge: "랭킹급등(자체)",
  direct_tracker: "직접 급락추적",
  unit_anomaly: "단가초저가(자체)",
  coupang_pl: "쿠팡PB(관측)",
  coupang_reco: "추천상품(관측)",
  catbest_shadow: "카테고리베스트",
  it_seed_shadow: "시드 감시",
};
const TECHNICAL_ERROR_REASON_LABELS = {
  list_timeout: "시간초과",
  list_connection_error: "연결오류",
  list_format_error: "구조변경",
  list_error: "목록오류",
  category_api_error: "카테고리API오류",
  seed_api_error: "시드API오류",
  detail_network_error: "상세오류",
  detail_transient: "상세일시실패",
  link_fail: "딥링크실패",
};

function findListHttpError(reasons) {
  if (!reasons || typeof reasons !== "object") return "";
  let bestCode = "";
  let bestCnt = 0;
  for (const [k, v] of Object.entries(reasons)) {
    const m = /^list_http_(\d+)$/.exec(String(k || ""));
    const cnt = Number(v || 0);
    if (m && cnt > bestCnt) {
      bestCnt = cnt;
      bestCode = `HTTP ${m[1]}`;
    }
  }
  return bestCode;
}

function classifySourceStatus(info) {
  const found = Number(info?.found || 0);
  const newCnt = Number(info?.new || 0);
  const priceOk = Number(info?.price_ok || 0);
  const passed = Number(info?.passed || 0);
  const blocked = Number(info?.blocked || 0);
  const reasons = info?.reasons && typeof info.reasons === "object" ? info.reasons : {};
  const httpErr = findListHttpError(reasons);

  let status = "idle";
  if (blocked > 0 && passed === 0 && priceOk === 0 && (found === 0 || Boolean(httpErr) || blocked >= Math.max(10, found))) {
    status = "blocked";
  } else if (blocked > 0) {
    status = "partial";
  } else if (found > 0 || passed > 0) {
    status = "ok";
  }
  return { found, newCnt, priceOk, passed, blocked, reasons, httpErr, status };
}

function summarizeSourceHealth(funnelToday) {
  const runs = Number(funnelToday?.runs || 0);
  const sources = funnelToday?.sources || {};
  const hardBlocked = [];
  const partialBlocked = [];
  const zeroFound = [];

  for (const [src, info] of Object.entries(sources)) {
    const st = classifySourceStatus(info);
    if (st.status === "blocked") {
      hardBlocked.push(`${sourceKr(src)}(${st.httpErr || `${st.blocked}회`})`);
    } else if (st.status === "partial") {
      partialBlocked.push(`${sourceKr(src)}(${st.blocked}회)`);
    }
  }
  if (runs >= 8) {
    for (const core of CORE_MONITORED_SOURCES) {
      const info = sources[core];
      if (!info || Number(info.found || 0) === 0) {
        zeroFound.push(sourceKr(core));
      }
    }
  }
  const issues = [];
  if (hardBlocked.length > 0) issues.push(`차단: ${hardBlocked.join(", ")}`);
  if (partialBlocked.length > 0) issues.push(`일부IP차단: ${partialBlocked.join(", ")}`);
  if (zeroFound.length > 0) issues.push(`0건: ${zeroFound.join(", ")}`);
  if (issues.length > 0) return `⚠️ 소스 점검 (${issues.join(" / ")})`;
  if (runs <= 0) return "⚪ 소스 점검: 오늘 수집 기록 대기 중";
  return "✅ 수집 소스 이상 없음";
}

function formatRunnerStateLine(label, runnerInfo, { healthyMax = 30, delayedMax = 75, nowDate = new Date() } = {}) {
  const updatedIso = String(runnerInfo?.updated_at || "");
  const runs = Number(runnerInfo?.runs || 0);
  const parsedMs = updatedIso ? Date.parse(updatedIso) : Number.NaN;
  if (!Number.isFinite(parsedMs)) {
    return `• ${label}: ⚪ 다음 주기 보고 대기`;
  }
  const minsAgo = Math.max(0, Math.round((nowDate.getTime() - parsedMs) / 60000));
  const hm = formatKstHm(updatedIso);
  const icon = minsAgo <= healthyMax ? "🟢" : minsAgo <= delayedMax ? "🟡" : "🔴";
  const runsPart = runs > 0 ? ` · ${runs.toLocaleString("en-US")}회` : "";
  return `• ${label}: ${icon} ${hm} (${minsAgo}분 전${runsPart})`;
}

function formatSourceMetricLine(src, info, kind = "web") {
  const name = DASHBOARD_SHORT_NAME[src] || sourceKr(src);
  const st = classifySourceStatus(info);
  const iconMap = { ok: "🟢", partial: "🟡", blocked: "🔴", idle: "⚪" };
  const icon = iconMap[st.status] || "⚪";
  const n = (v) => Number(v || 0).toLocaleString("en-US");

  if (kind === "api") {
    if (st.status === "idle") return `⚪ ${name} · 기록 대기`;
    if (src === "it_seed_shadow") {
      return `🟢 ${name} · 감시편입 <b>${n(st.passed || st.found)}</b>`;
    }
    if (src === "catbest_shadow") {
      return `🟢 ${name} · 관측 ${n(st.found)} → 급락 <b>${n(st.passed)}</b>`;
    }
    if (src === "goldbox_auto" || src === "rank_surge" || src === "unit_anomaly") {
      return `🟢 ${name} · 검증 ${n(st.found)} → 통과 <b>${n(st.passed)}</b>`;
    }
    return `🟢 ${name} · 검사 ${n(st.found)} → 통과 <b>${n(st.passed)}</b>`;
  }

  if (st.status === "blocked") {
    const errText = st.httpErr ? `${st.httpErr} 차단` : "차단";
    return `🔴 <b>${name}</b> · ${errText} (${n(st.blocked)}회)`;
  }
  if (st.status === "idle") {
    return `⚪ ${name} · 쿠팡글 0건`;
  }
  const partialTag = st.status === "partial" ? " <i>(해외IP 403·국내정상)</i>" : "";
  if (st.newCnt > 0 || st.passed > 0) {
    return `${icon} <b>${name}</b> · 신규 ${n(st.newCnt)} → 통과 <b>${n(st.passed)}</b>${partialTag}`;
  }
  return `${icon} ${name} · 정상 감시중 (신규 0)${partialTag}`;
}

export function formatSourceDashboardTelegram(funnel, { days = 1, nowDate = new Date() } = {}) {
  const safeDays = days === 3 || days === 7 ? days : 1;
  const periodLabel = safeDays === 1 ? "오늘" : `최근 ${safeDays}일`;
  const k = kstDateObj(nowDate);
  const nowStr = `${k.getUTCFullYear()}.${String(k.getUTCMonth() + 1).padStart(2, "0")}.${String(
    k.getUTCDate()
  ).padStart(2, "0")} ${String(k.getUTCHours()).padStart(2, "0")}:${String(k.getUTCMinutes()).padStart(2, "0")}`;

  const sources = funnel?.sources && typeof funnel.sources === "object" ? funnel.sources : {};
  const runners = funnel?.runners && typeof funnel.runners === "object" ? funnel.runners : {};
  const totalRuns = Number(funnel?.runs || 0);

  const allTracked = [...DASHBOARD_COMMUNITY_SOURCES, ...DASHBOARD_AGGREGATOR_SOURCES, ...DASHBOARD_API_SOURCES];
  let okCnt = 0;
  let partialCnt = 0;
  let blockedCnt = 0;
  let totalPassed = 0;
  const errorNotes = [];

  for (const src of allTracked) {
    const info = sources[src] || {};
    const st = classifySourceStatus(info);
    if (st.status === "ok") okCnt += 1;
    else if (st.status === "partial") partialCnt += 1;
    else if (st.status === "blocked") blockedCnt += 1;
    if (src !== "it_seed_shadow" && src !== "catbest_shadow") {
      totalPassed += st.passed;
    }
    for (const [rk, rv] of Object.entries(st.reasons)) {
      const cnt = Number(rv || 0);
      if (cnt <= 0) continue;
      let label = TECHNICAL_ERROR_REASON_LABELS[rk] || "";
      if (!label && /^list_http_(\d+)$/.test(rk)) {
        label = `HTTP${rk.slice("list_http_".length)}`;
      }
      if (label) {
        errorNotes.push({ cnt, text: `${DASHBOARD_SHORT_NAME[src] || sourceKr(src)} ${label}(${cnt})` });
      }
    }
  }

  const lines = [`🔎 <b>핫딜 수집 현황</b> (${periodLabel})`, ""];

  lines.push("⚙️ <b>수집 엔진 가동</b>");
  if (runners.gha || runners.kr) {
    lines.push(formatRunnerStateLine("☁️ 클라우드(5분)", runners.gha, { healthyMax: 25, delayedMax: 60, nowDate }));
    lines.push(formatRunnerStateLine("💻 한국PC(15분)", runners.kr, { healthyMax: 35, delayedMax: 75, nowDate }));
  } else {
    const hb = resolveHeartbeatState(funnel?.updated_at || "", nowDate);
    lines.push(
      `• 상태: <b>${hb.badge}</b> (${hb.timeLabel}) · 총 <b>${totalRuns.toLocaleString("en-US")}회</b> 실행`
    );
  }
  const summaryParts = [`통과 <b>${totalPassed.toLocaleString("en-US")}건</b>`, `정상 ${okCnt}`];
  if (partialCnt > 0) summaryParts.push(`부분차단 ${partialCnt}`);
  if (blockedCnt > 0) summaryParts.push(`차단 ${blockedCnt}`);
  lines.push(`• 요약: ${summaryParts.join(" · ")}`);

  lines.push("", "💬 <b>커뮤니티 직접 (7곳)</b>");
  for (const src of DASHBOARD_COMMUNITY_SOURCES) {
    lines.push(`• ${formatSourceMetricLine(src, sources[src] || {}, "web")}`);
  }

  lines.push("", "📡 <b>집계 · 가격차트 (3곳 · 한국PC)</b>");
  for (const src of DASHBOARD_AGGREGATOR_SOURCES) {
    lines.push(`• ${formatSourceMetricLine(src, sources[src] || {}, "web")}`);
    if (src === "jirum") {
      const routes = sources.jirum?.routes;
      if (routes && typeof routes === "object") {
        const topRoutes = Object.entries(routes)
          .map(([rk, rv]) => ({
            name: rk,
            newCnt: Number(rv?.new || 0),
            found: Number(rv?.found || 0),
          }))
          .filter((r) => r.newCnt > 0 || r.found > 0)
          .sort((a, b) => b.newCnt - a.newCnt || b.found - a.found)
          .slice(0, 4);
        if (topRoutes.length > 0) {
          const rStr = topRoutes.map((r) => `${esc(r.name)} ${r.newCnt > 0 ? r.newCnt : r.found}`).join(" · ");
          lines.push(`  └ <i>${rStr}</i>`);
        }
      }
    }
  }

  lines.push("", "🤖 <b>자체 감지 엔진 (쿠팡 API · 패턴)</b>");
  for (const src of DASHBOARD_API_SOURCES) {
    lines.push(`• ${formatSourceMetricLine(src, sources[src] || {}, "api")}`);
  }

  if (errorNotes.length > 0) {
    errorNotes.sort((a, b) => b.cnt - a.cnt);
    const topErrs = errorNotes.slice(0, 3).map((e) => esc(e.text)).join(" · ");
    lines.push("", `⚠️ <b>감지된 오류</b>: ${topErrs}`);
  }

  lines.push("", `<i>기준: ${nowStr} KST · 🟢정상 🟡일부차단 🔴차단 ⚪0건</i>`);
  return lines.join("\n");
}

function buildSourceDashboardKeyboard(days = 1) {
  const safeDays = days === 3 || days === 7 ? days : 1;
  return {
    inline_keyboard: [
      [
        { text: safeDays === 1 ? "✓ 오늘" : "오늘", callback_data: "sources:1" },
        { text: safeDays === 3 ? "✓ 3일" : "3일", callback_data: "sources:3" },
        { text: safeDays === 7 ? "✓ 7일" : "7일", callback_data: "sources:7" },
      ],
      [
        { text: "🔄 새로고침", callback_data: `sources:refresh:${safeDays}` },
        { text: "📡 운영 현황", callback_data: "menu:ops" },
      ],
    ],
  };
}

function resolveHeartbeatState(updatedIso, nowDate = new Date()) {
  const kstHour = kstDateObj(nowDate).getUTCHours();
  const isQuiet = kstHour >= 0 && kstHour < 7;
  const healthyMax = isQuiet ? 45 : 30;
  const delayedMax = isQuiet ? 90 : 60;
  const parsedMs = updatedIso ? Date.parse(updatedIso) : Number.NaN;
  if (!Number.isFinite(parsedMs)) {
    return { badge: "⚪ 기록 대기", timeLabel: "최근 기록 없음" };
  }
  const minsAgo = Math.max(0, Math.round((nowDate.getTime() - parsedMs) / 60000));
  const hm = formatKstHm(updatedIso);
  const timeLabel = `${hm ? `${hm} KST · ` : ""}${minsAgo}분 전`;
  if (minsAgo <= healthyMax) return { badge: "🟢 정상 가동", timeLabel };
  if (minsAgo <= delayedMax) return { badge: "🟡 응답 지연", timeLabel };
  return { badge: "🔴 미응답 점검 필요", timeLabel };
}

export function formatOpsDashboardTelegram(data, env, nowDate = new Date()) {
  const k = kstDateObj(nowDate);
  const todayYmd = formatKstYmd(nowDate);
  const nowStr = `${k.getUTCFullYear()}.${String(k.getUTCMonth() + 1).padStart(2, "0")}.${String(
    k.getUTCDate()
  ).padStart(2, "0")} ${String(k.getUTCHours()).padStart(2, "0")}:${String(k.getUTCMinutes()).padStart(2, "0")}`;

  const funnel = data?.funnel_today || {};
  const flyer = data?.flyer_status || {};
  const member = data?.member_stats || {};
  const alertStats = data?.alert_stats || {};
  const catStats = data?.category_stats || alertStats?.category_stats || {};
  const posts24h = data?.posts_24h || {};
  const recentPosts = Array.isArray(data?.recent_posts) ? data.recent_posts : [];

  const latestHbIso =
    [funnel?.updated_at, flyer?.updated_at]
      .filter(Boolean)
      .sort()
      .pop() || "";
  const hb = resolveHeartbeatState(latestHbIso, nowDate);
  const runs = Number(funnel?.runs || 0);

  const isTodayFlyer = String(flyer?.date || "") === todayYmd;
  const sentToday = isTodayFlyer ? Number(flyer?.community_sent || 0) : 0;
  const waitingCnt = flyer?.date ? Number(flyer?.waiting || 0) : null;
  const total24h = Number(posts24h?.total || 0);
  const closed24h = Number(posts24h?.closed || 0);

  const lines = [
    "📡 <b>핫팡 운영 현황</b>",
    "",
    "⚙️ <b>수집·발행 가동</b>",
    `• 상태: <b>${hb.badge}</b> (${hb.timeLabel}) · 오늘 실행 <b>${runs.toLocaleString("en-US")}회</b>`,
    `• 오늘 채널 발행: <b>${sentToday.toLocaleString("en-US")}건</b>${
      waitingCnt !== null ? ` · 전단지 대기 <b>${waitingCnt.toLocaleString("en-US")}건</b>` : ""
    }${total24h > 0 ? ` · 24시간 ${total24h.toLocaleString("en-US")}건 (종료 ${closed24h.toLocaleString("en-US")}건)` : ""}`,
    `• ${summarizeSourceHealth(funnel)}`,
  ];

  // Subscriber trend
  const mCnt = Number(member?.count || 0);
  const mNet = Number(member?.today_net || 0);
  const mNetStr = mNet > 0 ? `+${mNet.toLocaleString("en-US")}명` : mNet < 0 ? `${mNet.toLocaleString("en-US")}명` : "변동 없음";
  const hist = Array.isArray(member?.history) ? member.history : [];
  let weekNetStr = "";
  if (hist.length > 0 && mCnt > 0) {
    const oldest = hist[hist.length - 1];
    const baseStart = Number(oldest?.start_count ?? mCnt);
    const wNet = mCnt - baseStart;
    const wSign = wNet > 0 ? `+${wNet}` : `${wNet}`;
    weekNetStr = ` · ${hist.length}일 ${wSign}명`;
  }
  lines.push("", "👥 <b>채널 구독자</b>");
  if (mCnt > 0) {
    lines.push(`• 현재: <b>${mCnt.toLocaleString("en-US")}명</b> (오늘 ${mNetStr}${weekNetStr})`);
    const trendParts = hist.slice(0, 5).map((h) => {
      const d = String(h?.kst_date || "").slice(5).replace("-", "/");
      const lat = Number(h?.latest_count || 0);
      const st = Number(h?.start_count ?? lat);
      const diff = lat - st;
      const dStr = diff > 0 ? `+${diff}` : `${diff}`;
      return `${d} ${lat}(${dStr})`;
    });
    if (trendParts.length > 0) lines.push(`• 최근 추이: ${trendParts.join(" · ")}`);
  } else {
    lines.push("• 구독자 기록 대기 중");
  }

  // Alert subscriptions (Category + Keyword)
  const cUsers = Number(catStats?.users || 0);
  const cSubs = Number(catStats?.subs || 0);
  const cSent7 = Number(catStats?.sent_7d || 0);
  const cReady7 = Number(catStats?.ready_7d || 0);
  const cFail7 = Number(catStats?.failed_7d || 0);
  const catExtras = [];
  if (cReady7 > 0) catExtras.push(`대기 ${cReady7}`);
  if (catStats?.unconfirmed_7d) catExtras.push(`결과 미확인 ${catStats.unconfirmed_7d}`);
  if (cFail7 > 0) catExtras.push(`차단·실패 ${cFail7}`);
  const catExtraStr = catExtras.length > 0 ? ` (${catExtras.join(", ")})` : "";

  const kUsers = Number(alertStats?.total_users || 0);
  const kPaused = Number(alertStats?.paused_users || 0);
  const kCnt = Number(alertStats?.total_keywords || 0);
  const kHits = Number(alertStats?.total_hits || 0);
  const pauseStr = kPaused > 0 ? ` (일시정지 ${kPaused}명)` : "";

  lines.push(
    "",
    "🔔 <b>알림 구독</b>",
    `• 분야·품목 알림: <b>${cUsers.toLocaleString("en-US")}명</b> (${cSubs.toLocaleString("en-US")}개) · 7일 DM <b>${cSent7.toLocaleString("en-US")}건</b>${catExtraStr}`,
    foodDeliveryStatsLine(catStats),
    `• 특정 상품 키워드: <b>${kUsers.toLocaleString("en-US")}명</b> (${kCnt.toLocaleString("en-US")}개${pauseStr}) · 누적 DM <b>${kHits.toLocaleString("en-US")}건</b>`
  );

  // Channel reaction summary (7d)
  const rx = data?.reaction_summary;
  if (rx && typeof rx === "object") {
    const rxTotal = Number(rx.total_reactions || 0);
    const rxPos = Number(rx.positive_reactions || 0);
    const rxNeg = Number(rx.negative_reactions || 0);
    const rxPosts = Number(rx.reacted_posts || 0);
    lines.push("", "💬 <b>채널 리액션 (7일)</b>");
    if (rxTotal > 0) {
      lines.push(
        `• 총 <b>${rxTotal.toLocaleString("en-US")}회</b> (${rxPosts.toLocaleString("en-US")}건 게시물 · 👍/🔥 ${rxPos.toLocaleString("en-US")} · 👎 ${rxNeg.toLocaleString("en-US")})`
      );
      const topRx = Array.isArray(rx.top_posts) ? rx.top_posts[0] : null;
      if (topRx && topRx.title) {
        lines.push(`• 최다 반응: ${esc(topRx.title)} (${Number(topRx.total_count || 0)}회)`);
      }
    } else {
      lines.push("• 리액션 집계 대기 중");
    }
  }

  // Recent channel posts
  const recentLines = formatRecentPostLines(recentPosts, 3);
  if (recentLines.length > 0) {
    lines.push("", "📰 <b>최근 채널 발행</b>", ...recentLines);
  }

  lines.push("", `📅 조회 기준: ${nowStr} KST`);
  return lines.join("\n");
}

function formatAlertStatsTelegram(stats) {
  const cat = stats?.category_stats;
  const lines = [];
  if (cat) {
    const topCats = (cat.top_categories || [])
      .slice(0, 3)
      .map((c) => `${formatCategoryName(c.category)}(${Number(c.users || 0)})`)
      .filter(Boolean);
    lines.push(
      "📂 <b>분야·품목 알림 현황</b>",
      `• 구독자: <b>${Number(cat.users || 0).toLocaleString("en-US")}명</b> (구독 ${Number(cat.subs || 0).toLocaleString("en-US")}개) · 7일 DM <b>${Number(cat.sent_7d || 0).toLocaleString("en-US")}건</b>`
    );
    if (topCats.length > 0) {
      lines.push(`• 인기 분야: ${esc(topCats.join(" · "))}`);
    }
    lines.push("");
  }
  lines.push(
    "🔔 <b>맞춤 키워드 알림 현황</b>",
    `• 구독자: <b>${Number(stats?.total_users || 0).toLocaleString("en-US")}명</b> (일시정지 ${Number(stats?.paused_users || 0).toLocaleString("en-US")}명)`,
    `• 등록 키워드: <b>${Number(stats?.total_keywords || 0).toLocaleString("en-US")}개</b> | 누적 DM 발송: <b>${Number(stats?.total_hits || 0).toLocaleString("en-US")}건</b>`
  );
  const wm = stats?.watch_metrics;
  if (wm && (Number(wm.opened || 0) > 0 || Number(wm.registered || 0) > 0)) {
    const opened = Number(wm.opened || 0);
    const registered = Number(wm.registered || 0);
    const rate = opened > 0 ? Math.round((registered / opened) * 1000) / 10 : 0;
    lines.push(
      `• 전단지 원클릭 알림: 열람 <b>${opened.toLocaleString("en-US")}회</b> → 등록 <b>${registered.toLocaleString("en-US")}건</b> (${rate}%)`
    );
  }
  const topRows = (stats?.top_keywords || []).slice(0, 10);
  if (topRows.length > 0) {
    lines.push("\n🏆 <b>인기 등록 키워드 TOP</b>");
    topRows.forEach((r, idx) => {
      const kw = String(r.keyword || "").trim();
      const subs = Number(r.subscribers || 0);
      const hits = Number(r.hits || 0);
      lines.push(`  ${idx + 1}. <code>${esc(kw)}</code> — ${subs.toLocaleString("en-US")}명 (알림 ${hits.toLocaleString("en-US")}회)`);
    });
  }
  return lines.join("\n");
}

function calcWatchTargets(salePrice) {
  const base = Number.parseInt(String(salePrice || 0), 10) || 0;
  if (base < 1200) return [];
  const tiers = [5, 10, 15];
  const out = [];
  const seen = new Set();
  for (const pct of tiers) {
    const raw = Math.floor((base * (100 - pct)) / 100 / 100) * 100;
    const price = Math.max(1000, raw);
    if (price >= base || seen.has(price)) continue;
    seen.add(price);
    out.push({ pct, price });
  }
  return out;
}

function extractQuickAlertKeyword(title) {
  let cleaned = String(title || "")
    .replace(/\[[^\]]*\]|\([^)]*\)/g, " ")
    .replace(/\d+(?:[.,]\d+)?\s*(?:ml|mL|L|g|kg|개|입|병|팩|캔|매|롤|봉|포|정|캡슐|원|%|박스|box)\b/gi, " ")
    .replace(/\s+/g, " ")
    .trim();
  const tokens = cleaned.split(/\s+/).filter((t) => t.length >= 2 && !/^\d+$/.test(t));
  if (tokens.length === 0) return "";
  let candidate = tokens.slice(0, 2).join(" ");
  if (candidate.length > 18) candidate = tokens[0].slice(0, 18);
  return candidate.length >= 2 ? candidate : "";
}

function isComparableOptionKey(optKey) {
  const k = String(optKey || "");
  return /:vid:|:iid:|:cfg:/i.test(k);
}

function parseShipFeeFromLabel(label) {
  const s = String(label || "").trim();
  if (!s || /무료|무배|와우/.test(s)) return 0;
  const m = /([\d,]+)\s*원/.exec(s);
  if (!m) return 0;
  const fee = Number.parseInt(m[1].replaceAll(",", ""), 10) || 0;
  return fee > 0 && fee < 100000 ? fee : 0;
}

async function showWatchCard(env, chat, origin, linkRow, dbOps, countOpened = true) {
  if (!linkRow) {
    await replyTo(env, chat.id, "해당 상품 정보를 찾지 못했어요. 아래 버튼에서 키워드 알림을 직접 등록해 보세요.", {
      reply_markup: { inline_keyboard: [[{ text: "🔎 키워드 알림 열기", callback_data: "alert:menu" }]] },
    });
    return;
  }
  if (countOpened && typeof dbOps?.bumpWatchMetric === "function") {
    await dbOps.bumpWatchMetric(env, "opened").catch(() => {});
  }
  const code = String(linkRow.code || "").trim();
  const title = String(linkRow.title || "상품").trim();
  const pid = String(linkRow.product_id || "").trim();
  const optKey = String(linkRow.option_key || "").trim();
  const salePrice = Number(linkRow.sale_price || 0);
  const unitInfo = String(linkRow.unit_info || "").trim();
  const shipLabel = String(linkRow.shipping_label || "").trim();
  const shipFee = parseShipFeeFromLabel(shipLabel);
  const totalPrice = salePrice > 0 ? salePrice + shipFee : 0;

  const metaParts = [];
  if (totalPrice > 0) {
    if (shipFee > 0) {
      metaParts.push(`현재 총액 <b>${totalPrice.toLocaleString("en-US")}원</b> (${salePrice.toLocaleString("en-US")}원+배송비)`);
    } else {
      metaParts.push(`현재가 <b>${totalPrice.toLocaleString("en-US")}원</b>`);
    }
  }
  if (shipLabel && shipFee === 0) metaParts.push(esc(shipLabel));
  if (unitInfo) metaParts.push(esc(unitInfo));

  const exactScoped = isComparableOptionKey(optKey);
  const lines = [
    "📉 <b>더 싸지면 알림 등록</b>",
    `• 상품: <b>${esc(title)}</b>`,
  ];
  if (metaParts.length > 0) lines.push(`• 구성: ${metaParts.join(" · ")}`);
  lines.push(
    "",
    exactScoped
      ? "원하는 가격(배송비 포함 총액 기준)을 고르면 지금보다 더 싸질 때 <b>이 구성 그대로</b> 바로 알려드릴게요."
      : "원하는 가격(배송비 포함 총액 기준)을 고르면 지금보다 더 싸질 때 바로 알려드릴게요."
  );

  const kbRows = [];
  if ((pid || exactScoped) && totalPrice >= 1200) {
    const targets = calcWatchTargets(totalPrice);
    for (const t of targets) {
      const cb = code ? `alert:watchc:${code}:${t.price}` : `alert:watch:${pid}:${t.price}`;
      kbRows.push([
        {
          text: `📉 ${t.price.toLocaleString("en-US")}원 이하 (-${t.pct}%)`,
          callback_data: cb,
        },
      ]);
    }
  }
  const quickKw = extractQuickAlertKeyword(title);
  if (quickKw) {
    const cb = safeCbStr("alert:add:", quickKw);
    if (cb) {
      kbRows.push([{ text: `🔔 '${quickKw}' 키워드 알림`, callback_data: cb }]);
    }
  }
  kbRows.push([{ text: "📋 내 알림 관리", callback_data: "alert:menu" }]);

  await replyTo(env, chat.id, lines.join("\n"), {
    parse_mode: "HTML",
    reply_markup: { inline_keyboard: kbRows },
  });
}

async function handleWatchDeepLink(env, chat, origin, codes, dbOps) {
  const rows = typeof dbOps?.getLinksByCodes === "function" ? await dbOps.getLinksByCodes(env, codes) : [];
  if (!rows || rows.length === 0) {
    await replyTo(env, chat.id, "해당 전단지 상품 정보를 찾지 못했어요. 아래 버튼에서 키워드 알림을 등록해 보세요.", {
      reply_markup: { inline_keyboard: [[{ text: "🔎 키워드 알림 열기", callback_data: "alert:menu" }]] },
    });
    return;
  }
  if (rows.length === 1) {
    await showWatchCard(env, chat, origin, rows[0], dbOps, true);
    return;
  }
  if (typeof dbOps?.bumpWatchMetric === "function") {
    await dbOps.bumpWatchMetric(env, "opened").catch(() => {});
  }
  const lines = ["📉 <b>더 싸지면 알림 · 상품 선택</b>", "더 싸지면 알림을 받을 상품을 골라 주세요."];
  const kbRows = [];
  rows.forEach((r, idx) => {
    let t = String(r.title || "상품").trim();
    if (t.length > 22) t = `${t.slice(0, 21).trimEnd()}…`;
    const p = Number(r.sale_price || 0);
    const priceTag = p > 0 ? ` (${p.toLocaleString("en-US")}원)` : "";
    lines.push(`${idx + 1}. <b>${esc(String(r.title || "상품"))}</b>${p > 0 ? ` · ${p.toLocaleString("en-US")}원` : ""}`);
    kbRows.push([{ text: `${idx + 1}. ${t}${priceTag}`, callback_data: `alert:pick:${r.code}` }]);
  });
  kbRows.push([{ text: "📋 내 알림 관리", callback_data: "alert:menu" }]);
  await replyTo(env, chat.id, lines.join("\n"), {
    parse_mode: "HTML",
    reply_markup: { inline_keyboard: kbRows },
  });
}

function formatMemberStatsLine(stats) {
  const cnt = Number(stats?.count || 0);
  if (!stats || cnt <= 0) return "";
  const net = Number(stats?.today_net || 0);
  const netStr = net > 0 ? `+${net.toLocaleString("en-US")}명` : net < 0 ? `${net.toLocaleString("en-US")}명` : "변동 없음";
  return `👥 <b>채널 구독자</b>: <b>${cnt.toLocaleString("en-US")}명</b> (오늘 ${netStr})`;
}

export function formatBotMemberGrowthDm(res) {
  const cnt = Number(res?.count || 0);
  const delta = Number(res?.delta || 0);
  const todayNet = Number(res?.today_net || 0);
  const milestone = Number(res?.milestone || 0);
  const netStr = todayNet >= 0 ? `+${todayNet.toLocaleString("en-US")}명` : `${todayNet.toLocaleString("en-US")}명`;
  const lines = [`🎉 <b>[오늘의 핫딜 구독자 +${delta.toLocaleString("en-US")}]</b> 현재 <b>${cnt.toLocaleString("en-US")}명</b>!`];
  if (milestone > 0) lines.push(`🎊 <b>${milestone.toLocaleString("en-US")}명 돌파!</b>`);
  lines.push(`• 오늘 순증: <b>${netStr}</b>`);
  return lines.join("\n");
}

export async function tgApi(env, method, payload = {}) {
  const token = String(env?.TELEGRAM_BOT_TOKEN || "").trim();
  if (!token) throw new Error("TELEGRAM_BOT_TOKEN missing");
  const res = await fetch(`https://api.telegram.org/bot${token}/${method}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  let data = {};
  try {
    data = await res.json();
  } catch {
    data = {};
  }
  if (!res.ok || data.ok === false) {
    const error = new Error(`Telegram ${method} failed (${res.status}): ${data.description || res.statusText}`);
    error.status = data.error_code || res.status;
    error.retryAfter = Number(data.parameters?.retry_after || 0);
    throw error;
  }
  return data.result;
}

function defaultSession() {
  return {
    mode: "",
    compare_first: null,
    has_compare_session: false,
    pad: null,
    last_offer: null,
    offer_message: null,
  };
}

async function loadSession(env, chatId) {
  try {
    const row = await env.DB.prepare("SELECT state_json FROM bot_sessions WHERE chat_id = ? LIMIT 1")
      .bind(String(chatId))
      .first();
    if (!row?.state_json) return defaultSession();
    return { ...defaultSession(), ...JSON.parse(String(row.state_json)) };
  } catch {
    return defaultSession();
  }
}

async function saveSession(env, chatId, session) {
  try {
    await env.DB.prepare(
      `INSERT INTO bot_sessions (chat_id, state_json, updated_at)
       VALUES (?, ?, ?)
       ON CONFLICT(chat_id) DO UPDATE SET state_json = excluded.state_json, updated_at = excluded.updated_at`
    )
      .bind(String(chatId), JSON.stringify(session), new Date().toISOString())
      .run();
  } catch (err) {
    console.error("saveSession failed", String(err));
  }
}

function clearCompare(session) {
  session.compare_first = null;
  session.has_compare_session = false;
  session.pad = null;
}

function formatUserDmStatsKeyboard(tab = "cat") {
  const safeTab = ["cat", "kw", "users", "trend"].includes(tab) ? tab : "cat";
  return {
    inline_keyboard: [
      [
        { text: safeTab === "cat" ? "✓ 분야·품목" : "분야·품목", callback_data: "ustats:cat" },
        { text: safeTab === "kw" ? "✓ 키워드" : "키워드", callback_data: "ustats:kw" },
        { text: safeTab === "users" ? "✓ 유저별" : "유저별", callback_data: "ustats:users" },
        { text: safeTab === "trend" ? "✓ 추이" : "추이", callback_data: "ustats:trend" },
      ],
      [
        { text: "🔄 새로고침", callback_data: `ustats:refresh:${safeTab}` },
        { text: "📡 운영 현황", callback_data: "menu:ops" },
      ],
    ],
  };
}

function formatIsoMd(isoStr) {
  const hm = formatKstHm(isoStr);
  return hm ? hm.split(" ")[0] : "";
}

function foodDeliveryStatsLine(stats = {}) {
  const count = (key) => Number(stats?.[key] || 0).toLocaleString("ko-KR");
  const legacy = stats?.food_legacy_rows ? ` · 이전 방식 ${count("food_legacy_rows")}행 별도` : "";
  return `• 식료품 전체 알림 · 표시 ${count("food_shown")}개 · 생략 ${count("food_omitted")}개${legacy}`;
}

export function formatUserDmStatsTelegram(data, { tab = "cat", nowDate = new Date() } = {}) {
  const safeTab = ["cat", "kw", "users", "trend"].includes(tab) ? tab : "cat";
  const tabTitleMap = {
    cat: "분야·품목 DM",
    kw: "키워드 DM",
    users: "유저별 DM 설정",
    trend: "성장 · DM 추이",
  };
  const k = kstDateObj(nowDate);
  const nowStr = `${k.getUTCFullYear()}.${String(k.getUTCMonth() + 1).padStart(2, "0")}.${String(
    k.getUTCDate()
  ).padStart(2, "0")} ${String(k.getUTCHours()).padStart(2, "0")}:${String(k.getUTCMinutes()).padStart(2, "0")}`;

  const n = (v) => Number(v || 0).toLocaleString("en-US");
  const botUsers = Number(data?.bot_users || 0);
  const alertUsers = Number(data?.alert_users_total || 0);
  const catUsers = Number(data?.category_users || 0);
  const catSubs = Number(data?.category_subs || 0);
  const kwUsers = Number(data?.keyword_users || 0);
  const kwCnt = Number(data?.keyword_count || 0);
  const kwPaused = Number(data?.keyword_paused_users || 0);
  const kwQuiet = Number(data?.keyword_quiet_users || 0);
  const kwHits = Number(data?.keyword_total_hits || 0);
  const dm7 = data?.dm_7d || {};
  const dmSent7 = Number(dm7.sent || 0);
  const dmBlocked7 = Number(dm7.blocked || 0);
  const dmFailed7 = Number(dm7.failed || 0);
  const convRate = botUsers > 0 ? Math.round((alertUsers * 1000) / botUsers) / 10 : 0;
  const avgPerUser = catUsers > 0 ? Math.round((catSubs * 10) / catUsers) / 10 : 0;

  const lines = [`📈 <b>유저 · DM 상세 통계</b> (${tabTitleMap[safeTab]})`, ""];

  if (safeTab === "cat") {
    const issueParts = [];
    if (dm7.unconfirmed) issueParts.push(`결과 미확인 ${n(dm7.unconfirmed)}`);
    if (dmBlocked7 > 0) issueParts.push(`차단 ${n(dmBlocked7)}`);
    if (dmFailed7 > 0) issueParts.push(`실패 ${n(dmFailed7)}`);
    const issueNote = issueParts.length > 0 ? ` (${issueParts.join(" · ")})` : "";
    lines.push(
      "🎯 <b>봇 · DM 알림 요약</b>",
      `• 봇 대화 유저: <b>${n(botUsers)}명</b> → 알림 등록 <b>${n(alertUsers)}명</b>${botUsers > 0 ? ` (${convRate}%)` : ""}`,
      `• 분야·품목 구독: <b>${n(catUsers)}명</b> · 총 <b>${n(catSubs)}개</b>${catUsers > 0 ? ` (인당 ${avgPerUser}개)` : ""}`,
      `• 특정 상품 키워드: <b>${n(kwUsers)}명</b> · <b>${n(kwCnt)}개</b> | 7일 분야 DM <b>${n(dmSent7)}건</b>${issueNote}`,
      foodDeliveryStatsLine(dm7)
    );

    const cats = Array.isArray(data?.categories) ? data.categories : [];
    lines.push("", `📂 <b>지정된 분야·품목 전체 (${n(cats.length)}종)</b>`);
    if (cats.length === 0) {
      lines.push("• 아직 지정된 분야·품목이 없습니다.");
    } else {
      for (const c of cats.slice(0, 20)) {
        const label = formatCategoryName(c.category);
        const u = Number(c.users || 0);
        const s7 = Number(c.sent_7d || 0);
        const b7 = Number(c.blocked_7d || 0);
        const dmPart = s7 > 0 ? ` · 7일 DM <b>${n(s7)}건</b>` : " · 7일 DM 0건";
        const blkPart = b7 > 0 ? ` (차단 ${b7})` : "";
        lines.push(`• <b>${esc(label)}</b> — ${n(u)}명${dmPart}${blkPart}`);
      }
      if (cats.length > 20) lines.push(`• 외 ${cats.length - 20}종 더 있음`);
    }
  } else if (safeTab === "kw") {
    lines.push(
      "🏷️ <b>특정 상품 키워드 DM 요약</b>",
      `• 구독자: <b>${n(kwUsers)}명</b> (일시정지 ${n(kwPaused)}명 · 야간무음 ${n(kwQuiet)}명)`,
      `• 등록 키워드: <b>${n(kwCnt)}개</b> · 누적 DM 발송 <b>${n(kwHits)}건</b>`
    );
    const wm = data?.watch_metrics;
    if (wm && (Number(wm.opened || 0) > 0 || Number(wm.registered || 0) > 0)) {
      const opened = Number(wm.opened || 0);
      const reg = Number(wm.registered || 0);
      const rate = opened > 0 ? Math.round((reg * 1000) / opened) / 10 : 0;
      lines.push(`• 전단지 원클릭: 열람 <b>${n(opened)}회</b> → 등록 <b>${n(reg)}건</b> (${rate}%)`);
    }

    const kws = Array.isArray(data?.keywords) ? data.keywords : [];
    lines.push("", `🏆 <b>등록 키워드 상세 (${n(kws.length)}종)</b>`);
    if (kws.length === 0) {
      lines.push("• 아직 등록된 특정 상품 키워드가 없습니다.");
    } else {
      kws.slice(0, 20).forEach((r, idx) => {
        const conds = Array.isArray(r.conditions) && r.conditions.length > 0 ? ` [${esc(r.conditions.join(", "))}]` : "";
        const md = formatIsoMd(r.latest_created_at);
        const mdTag = md ? ` · ${md}` : "";
        lines.push(
          `  ${idx + 1}. <code>${esc(r.keyword)}</code>${conds} — <b>${n(r.subscribers)}명</b> · DM ${n(r.hits)}회${mdTag}`
        );
      });
    }

    const recentKws = Array.isArray(data?.recent_keywords) ? data.recent_keywords : [];
    if (recentKws.length > 0) {
      lines.push("", "🕒 <b>최근 등록 키워드</b>");
      for (const rk of recentKws.slice(0, 5)) {
        const hm = formatKstHm(rk.created_at);
        const condParts = [];
        if (Number(rk.max_price || 0) > 0) condParts.push(`${n(rk.max_price)}원↓`);
        if (Number(rk.min_discount || 0) > 0) condParts.push(`${n(rk.min_discount)}%↑`);
        if (rk.exclude_terms) condParts.push(`-${String(rk.exclude_terms).split(",")[0].trim()}`);
        const cTag = condParts.length > 0 ? ` (${esc(condParts.join(" "))})` : "";
        lines.push(`• [${hm || "-"}] <code>${esc(rk.keyword)}</code>${cTag}`);
      }
    }
  } else if (safeTab === "users") {
    const profiles = Array.isArray(data?.user_profiles) ? data.user_profiles : [];
    lines.push(
      `👥 <b>알림 구독자별 DM 설정 (${n(alertUsers)}명 · 익명)</b>`,
      "<i>개인식별정보 없이 최근 설정순으로 조합만 표시합니다.</i>",
      ""
    );
    if (profiles.length === 0) {
      lines.push("• 아직 DM 알림을 설정한 유저가 없습니다.");
    } else {
      for (const p of profiles.slice(0, 15)) {
        const hm = formatKstHm(p.latest_at) || "-";
        const parts = [];
        const cats = Array.isArray(p.categories) ? p.categories : [];
        const kws = Array.isArray(p.keywords) ? p.keywords : [];
        if (cats.length > 0) {
          const names = cats.slice(0, 4).map((c) => formatCategoryName(c));
          const extra = cats.length > 4 ? ` 외 ${cats.length - 4}` : "";
          parts.push(`분야 ${cats.length}개(${esc(names.join("·"))}${extra})`);
        }
        if (kws.length > 0) {
          const kwText = kws.slice(0, 3).map((kItem) => esc(kItem)).join(", ");
          const extraKw = kws.length > 3 ? ` 외 ${kws.length - 3}` : "";
          parts.push(`키워드(${kwText}${extraKw})`);
        }
        const pauseBadge = p.paused ? " ⏸️" : "";
        lines.push(`${p.rank}. [${hm}]${pauseBadge} ${parts.join(" + ")}`);
      }
      if (profiles.length > 15) lines.push(`• 외 ${profiles.length - 15}명 더 있음`);
    }
  } else {
    // trend tab
    const member = data?.member_stats || {};
    const mCnt = Number(member.count || 0);
    const mNet = Number(member.today_net || 0);
    const mNetStr = mNet > 0 ? `+${n(mNet)}명` : mNet < 0 ? `${n(mNet)}명` : "변동 없음";
    lines.push("👥 <b>채널 구독자 최근 7일</b>");
    if (mCnt > 0) {
      lines.push(`• 현재 <b>${n(mCnt)}명</b> (오늘 ${mNetStr})`);
      const hist = Array.isArray(member.history) ? member.history : [];
      for (const h of hist.slice(0, 7)) {
        const d = String(h?.kst_date || "").slice(5).replace("-", "/");
        const lat = Number(h?.latest_count || 0);
        const st = Number(h?.start_count ?? lat);
        const diff = lat - st;
        const dStr = diff > 0 ? `+${diff}` : `${diff}`;
        lines.push(`  • ${d}: <b>${n(lat)}명</b> (${dStr})`);
      }
    } else {
      lines.push("• 구독자 기록 대기 중");
    }

    const dailyDm = Array.isArray(data?.daily_dm_7d) ? data.daily_dm_7d : [];
    lines.push("", `📨 <b>일별 분야 DM 발송 (7일 총 ${n(dmSent7)}건)</b>`);
    const activeDays = dailyDm.filter((d) => Number(d.sent || 0) > 0 || Number(d.blocked || 0) > 0 || Number(d.failed || 0) > 0);
    if (activeDays.length === 0) {
      lines.push("• 최근 7일 발송 기록 없음");
    } else {
      for (const d of activeDays) {
        const md = String(d.kst_date || "").slice(5).replace("-", "/");
        const extra = [];
        if (Number(d.blocked || 0) > 0) extra.push(`차단 ${d.blocked}`);
        if (Number(d.failed || 0) > 0) extra.push(`실패 ${d.failed}`);
        const exStr = extra.length > 0 ? ` (${extra.join("·")})` : "";
        lines.push(`  • ${md}: 발송 <b>${n(d.sent)}건</b>${exStr}`);
      }
    }

    const p7 = data?.posts_7d || {};
    const pCnt = Number(p7.posts || 0);
    const closedCnt = Number(p7.closed_posts || 0);
    const dealsCnt = Number(p7.deals || 0);
    const closePct = pCnt > 0 ? Math.round((closedCnt * 100) / pCnt) : 0;
    lines.push(
      "",
      "📣 <b>최근 7일 채널 발행</b>",
      `• 게시물 <b>${n(pCnt)}건</b> (상품 ${n(dealsCnt)}개 · 종료 ${n(closedCnt)}건/${closePct}%)`
    );
    const bySrc = Array.isArray(p7.by_source) ? p7.by_source : [];
    if (bySrc.length > 0) {
      const sText = bySrc.map((s) => `${DASHBOARD_SHORT_NAME[s.source] || sourceKr(s.source)} ${n(s.count)}`).join(" · ");
      lines.push(`• 출처 분포: ${esc(sText)}`);
    }
  }

  lines.push("", `<i>기준: ${nowStr} KST</i>`);
  return lines.join("\n");
}

function buildRemoteKeyboard() {
  return {
    keyboard: [
      [{ text: "📡 운영 현황" }, { text: "📉 종합 분석" }, { text: "🔎 수집 현황" }],
      [{ text: "📈 유저·DM 통계" }, { text: "📊 리포트" }, { text: "🔥 인기 품목" }],
      [{ text: "📰 전단지 현황" }, { text: "🔍 검색" }, { text: "🔔 키워드 알림" }],
    ],
    resize_keyboard: true,
    is_persistent: true,
  };
}

function buildShopperKeyboard() {
  return {
    keyboard: [
      [{ text: "🔥 오늘 쿠팡 핫딜" }, { text: "💙 오늘 토스 핫딜" }],
      [{ text: "🔔 분야·품목 알림" }, { text: "🔎 키워드 알림" }],
    ],
    resize_keyboard: true,
    is_persistent: true,
  };
}

async function clearAdminKeyboardAnchor(env, chatId, session) {
  const prevId = Number(session?.admin_kb_msg_id || 0);
  if (!prevId) return;
  session.admin_kb_msg_id = 0;
  await tgApi(env, "deleteMessage", { chat_id: chatId, message_id: prevId }).catch(() => {});
}

async function reopenAdminKeyboard(env, chat, user, session) {
  if (chat?.type !== "private" || !isAdmin(env, chat.id) || !isAdminUpdate(env, user, chat)) return;
  await clearAdminKeyboardAnchor(env, chat.id, session);
  const sent = await replyTo(env, chat.id, "👇 메뉴", {
    reply_markup: buildRemoteKeyboard(),
    disable_notification: true,
  }).catch(() => null);
  if (session) session.admin_kb_msg_id = Number(sent?.message_id || 0);
}

async function ensureShopperKeyboard(env, chatId, session) {
  if (!session || Number(session.shopper_kb_ver || 0) >= 2 || isAdmin(env, chatId)) return;
  session.shopper_kb_ver = 2;
  session.shopper_kb_sent = true;
  await replyTo(env, chatId, "👇 다음부터는 아래 버튼만 누르면 오늘 쿠팡·토스 핫딜과 맞춤 알림을 바로 쓸 수 있어요.", {
    reply_markup: buildShopperKeyboard(),
  });
}

async function sendTodayMallDigest(env, chatId, mall, { editMessageId = 0 } = {}) {
  const deals = await queryActiveChannelDeals(env, { hours: 36, limit: 80 });
  const digest = buildMallDigestPayload(deals, mall, env);
  const payload = {
    chat_id: chatId,
    text: digest.text,
    parse_mode: "HTML",
    disable_web_page_preview: true,
    reply_markup: digest.reply_markup,
  };
  if (editMessageId > 0) {
    try {
      await tgApi(env, "editMessageText", { message_id: editMessageId, ...payload });
    } catch (err) {
      if (!String(err).includes("message is not modified")) throw err;
    }
    return;
  }
  await tgApi(env, "sendMessage", payload);
}

function channelButtons(env) {
  const pub = String(env?.TELEGRAM_PUBLIC_CHANNEL_ID || "@HOTpang911").trim();
  if (/^@[A-Za-z0-9_]+$/.test(pub)) {
    const slug = pub.slice(1);
    const chUrl = `https://t.me/${slug}`;
    const shareUrl = `https://t.me/share/url?url=${encodeURIComponent(chUrl)}&text=${encodeURIComponent("쿠팡 생필품·식품 최저가 핫딜 실시간 알림방")}`;
    return [
      { text: "🔥 핫딜 채널 열기 ↗", url: chUrl },
      { text: "📤 채널 공유하기", url: shareUrl },
    ];
  }
  return [];
}

function safeCbStr(prefix, value, maxBytes = 64) {
  const raw = String(value || "").trim();
  const enc = new TextEncoder();
  const budget = Math.max(1, maxBytes - enc.encode(prefix).length);
  let out = "";
  let used = 0;
  for (const ch of raw) {
    const b = enc.encode(ch).length;
    if (used + b > budget) break;
    out += ch;
    used += b;
  }
  return prefix + out;
}

function formatRecentMatchesBlock(matches, header = "🔎 <b>최근 채널에 올라온 관련 핫딜</b>") {
  if (!matches || matches.length === 0) return [];
  const lines = ["", header];
  matches.slice(0, 5).forEach((m, idx) => {
    let title = String(m.title || "상품").trim();
    if (title.length > 32) title = `${title.slice(0, 31).trimEnd()}…`;
    const url = String(m.target_url || "").trim();
    const saleP = Number(m.sale_price || 0);
    const discR = Number(m.discount_rate || 0);
    const compL = String(m.comparison_label || "").trim();
    const hasMeas = isMeasuredBasis(compL);
    const rateS = discR > 0 && hasMeas ? `${compL} ${discR}%↓ ` : (discR > 0 && discR < 50 && !compL && Number(m.orig_price || 0) > saleP ? `정가대비 ${discR}%↓ ` : "");
    const priceS = saleP > 0 ? ` (${rateS}${saleP.toLocaleString("en-US")}원)` : "";
    if (url) {
      lines.push(`  ${idx + 1}. <a href="${esc(url)}">${esc(title)}</a>${esc(priceS)}`);
    } else {
      lines.push(`  ${idx + 1}. ${esc(title)}${esc(priceS)}`);
    }
  });
  return lines;
}

async function replyTo(env, chatId, text, extra = {}) {
  return tgApi(env, "sendMessage", { chat_id: chatId, text, ...extra });
}

async function showMenu(env, chatId, session) {
  session.mode = "";
  await clearAdminKeyboardAnchor(env, chatId, session);
  const links = channelButtons(env);
  let text = "🍯 꿀템봇 · 관리자 메뉴";
  if (links.length > 0) text += `\n<a href="${links[0].url}">핫딜 전단지 열기 ↗</a>`;
  text += "\n/coupon 으로 파트너스 행사 링크와 적용 조건을 담은 안내문을 만들 수 있습니다.";
  await replyTo(env, chatId, text, {
    reply_markup: buildRemoteKeyboard(),
    parse_mode: "HTML",
    disable_web_page_preview: true,
  });
}

async function shopperMenu(env, chatId, session = null) {
  if (session) session.mode = "alert_wait";
  let cats = [];
  let kws = [];
  if (env?.DB) {
    try {
      const catRes = await env.DB.prepare("SELECT category FROM category_subscriptions WHERE chat_id=?")
        .bind(String(chatId))
        .all();
      cats = (catRes?.results || []).map((r) => String(r?.category || "").trim()).filter(Boolean);
    } catch {
      cats = [];
    }
    try {
      const kwRes = await env.DB.prepare(
        "SELECT keyword, keyword_norm, COALESCE(max_price, 0) AS max_price FROM keyword_alerts WHERE chat_id = ?"
      )
        .bind(String(chatId))
        .all();
      kws = (kwRes?.results || []).map((r) => String(r?.keyword || "").trim()).filter(Boolean);
    } catch {
      kws = [];
    }
  }
  const hasAnySub = cats.length > 0 || kws.length > 0;
  const rows = [];
  const links = channelButtons(env);
  let bodyText = "";

  if (hasAnySub) {
    const summaryLines = [];
    if (cats.length > 0) {
      const catNames = cats.slice(0, 4).map((c) => formatCategoryName(c));
      const catExtra = cats.length > 4 ? ` 외 ${cats.length - 4}개` : "";
      summaryLines.push(`• 분야 알림: <b>${esc(catNames.join(", ") + catExtra)}</b> (${cats.length}개 켜짐)`);
    }
    if (kws.length > 0) {
      const kwNames = kws.slice(0, 3).map((k) => formatScopedAlertLabel(k));
      const kwExtra = kws.length > 3 ? ` 외 ${kws.length - 3}개` : "";
      summaryLines.push(`• 키워드 알림: <b>${esc(kwNames.join(", ") + kwExtra)}</b> (${kws.length}개)`);
    }
    if (cats.length > 0) {
      rows.push([{ text: "📦 내 분야 지금 핫딜 보기", callback_data: "categories:preview_new" }]);
    }
    rows.push([
      { text: "🔥 오늘 쿠팡 핫딜", callback_data: "today:coupang_new" },
      { text: "💙 오늘 토스 핫딜", callback_data: "today:toss_new" },
    ]);
    rows.push([
      { text: "🔔 분야 변경", callback_data: "categories:menu" },
      { text: "🔎 키워드 알림", callback_data: "alert:menu" },
    ]);
    if (links.length > 0) rows.push(links);
    bodyText =
      "🍯 <b>내 맞춤 알림이 켜져 있어요!</b>\n" +
      summaryLines.join("\n") +
      "\n\n<i>💡 원하는 키워드를 채팅으로 입력(예: <code>햇반</code>, <code>삼다수 -탄산수</code>), 쿠팡 링크를 보내면 시세를 확인해 드려요.</i>\n" +
      "🛡️ <i>공식 봇(@coupang_deal_hub_bot)과 운영자는 절대 금전·개인정보를 요구하지 않아요.</i>";
  } else {
    rows.push([
      { text: "🔥 오늘 쿠팡 핫딜", callback_data: "today:coupang_new" },
      { text: "💙 오늘 토스 핫딜", callback_data: "today:toss_new" },
    ]);
    rows.push([{ text: "🔔 자주 사는 분야 고르기", callback_data: "categories:menu" }]);
    rows.push([{ text: "🔎 키워드 알림", callback_data: "alert:menu" }]);
    if (links.length > 0) rows.push(links);
    bodyText =
      "🍯 <b>채널 알림 끄고, 내가 살 것만 바로 받으세요!</b>\n" +
      "아래에서 <b>자주 사는 분야</b>만 콕 눌러두면 특가가 뜰 때만 여기로 바로 알려드려요. (밤 11시~오전 8시 무음)\n\n" +
      "<i>💡 원하는 키워드를 채팅으로 입력(예: <code>햇반</code>, <code>삼다수 -탄산수</code>), 쿠팡 링크를 보내면 시세를 확인해 드려요.</i>\n" +
      "🛡️ <i>공식 봇(@coupang_deal_hub_bot)과 운영자는 절대 금전·개인정보를 요구하지 않아요.</i>";
  }
  await replyTo(env, chatId, bodyText, { reply_markup: { inline_keyboard: rows }, parse_mode: "HTML" });
  await ensureShopperKeyboard(env, chatId, session);
}

function parseWonText(raw) {
  const m = /(\d[\d,]*)\s*원/.exec(String(raw || ""));
  return m ? Number.parseInt(m[1].replaceAll(",", ""), 10) || 0 : 0;
}

function flattenJsonLdItems(node, out) {
  if (Array.isArray(node)) {
    for (const item of node) flattenJsonLdItems(item, out);
    return;
  }
  if (!node || typeof node !== "object") return;
  if (Array.isArray(node["@graph"])) {
    flattenJsonLdItems(node["@graph"], out);
  }
  out.push(node);
}

function parseJsonLdProducts(html) {
  const out = [];
  const re = /<script[^>]*type=["']application\/ld\+json["'][^>]*>([\s\S]*?)<\/script>/gi;
  let m;
  while ((m = re.exec(String(html || ""))) !== null) {
    try {
      const obj = JSON.parse(m[1].trim());
      flattenJsonLdItems(obj, out);
    } catch {
      // skip invalid json-ld
    }
  }
  return out;
}

export function extractCoupangUrlFromText(rawText) {
  const m = /https?:\/\/(?:(?:www\.|m\.|link\.)?coupang\.com|coupa\.ng)\/[^\s<>"')]+/i.exec(String(rawText || ""));
  return m ? m[0].trim().replace(/[.,!?\]）}]+$/, "") : "";
}

export async function resolveCoupangProductIds(rawUrl, fetchImpl = globalThis.fetch) {
  let targetUrl = String(rawUrl || "").trim();
  if (!targetUrl) return { pid: "", iid: "", vid: "", cleanUrl: "" };
  for (let hop = 0; hop < 4; hop += 1) {
    let parsed;
    try {
      parsed = new URL(targetUrl);
    } catch {
      break;
    }
    const host = parsed.hostname.toLowerCase();
    if ((host === "coupa.ng" || (host === "link.coupang.com" && parsed.pathname.startsWith("/a/"))) && typeof fetchImpl === "function") {
      try {
        const res = await fetchImpl(targetUrl, { method: "GET", redirect: "manual" });
        const loc = res?.headers?.get?.("location");
        if (loc) {
          targetUrl = new URL(loc, parsed.origin).toString();
          continue;
        }
      } catch {
        break;
      }
    }
    break;
  }
  let parsed;
  try {
    parsed = new URL(targetUrl);
  } catch {
    return { pid: "", iid: "", vid: "", cleanUrl: targetUrl };
  }
  const qs = parsed.searchParams;
  let pid = qs.get("pageKey") || "";
  if (!/^\d+$/.test(pid)) {
    const mPid = /\/products\/(\d+)/.exec(parsed.pathname);
    pid = mPid ? mPid[1] : "";
  }
  const iid = /^\d+$/.test(qs.get("itemId") || "") ? qs.get("itemId") : "";
  const vid = /^\d+$/.test(qs.get("vendorItemId") || "") ? qs.get("vendorItemId") : "";
  const cleanUrl = pid
    ? `https://www.coupang.com/vp/products/${pid}${iid ? `?itemId=${iid}${vid ? `&vendorItemId=${vid}` : ""}` : ""}`
    : targetUrl;
  return { pid, iid, vid, cleanUrl };
}

export async function diagnoseCoupangUrl(env, rawText, fetchImpl = globalThis.fetch, dbOps = null) {
  const rawUrl = extractCoupangUrlFromText(rawText);
  if (!rawUrl) return null;
  const { pid, iid, vid, cleanUrl } = await resolveCoupangProductIds(rawUrl, fetchImpl);

  let title = "";
  let price = 0;
  let avgPrice = 0;
  let minPrice = 0;
  let shipping = "";
  let isSoldOut = false;
  let obsDateMs = 0;
  if (pid && iid && typeof fetchImpl === "function") {
    try {
      const chartRes = await fetchImpl(`https://www.lowchart.com/${pid}-${iid}`, {
        headers: { "User-Agent": "Mozilla/5.0" },
      });
      if (chartRes?.ok) {
        const html = await chartRes.text();
        const jsonLdObjs = parseJsonLdProducts(html);
        const prodCandidates = jsonLdObjs.filter(
          (r) => r["@type"] === "Product" || (Array.isArray(r["@type"]) && r["@type"].includes("Product"))
        );
        const targetSku = `${pid}-${iid}`;
        const prod =
          prodCandidates.find((r) => String(r?.sku || "").trim() === targetSku) ||
          prodCandidates.find((r) => !String(r?.sku || "").trim()) ||
          null;
        if (prod) {
          title = String(prod.name || "").trim();
          const rawOffers = Array.isArray(prod.offers) ? prod.offers : prod.offers ? [prod.offers] : [];
          const offer = rawOffers.find((o) => o && typeof o === "object") || null;
          const avail = String(offer?.availability || "").split("/").pop() || "";
          if (avail === "OutOfStock" || avail === "SoldOut" || avail === "Discontinued") {
            isSoldOut = true;
          }
          const offerPrice = Number.parseInt(String(offer?.price ?? offer?.lowPrice ?? 0), 10) || 0;
          if (offerPrice >= 1000) price = offerPrice;
          const rawMod = String(prod.dateModified || offer?.dateModified || "").trim();
          if (rawMod) {
            const parsedMod = Date.parse(rawMod);
            if (Number.isFinite(parsedMod) && parsedMod > 0) obsDateMs = parsedMod;
          }
          for (const prop of prod.additionalProperty || []) {
            if (!prop || typeof prop !== "object") continue;
            if (prop.name === "관측 평균가") avgPrice = parseWonText(prop.value);
            else if (prop.name === "관측 최저가") minPrice = parseWonText(prop.value);
            else if (prop.name === "배송") shipping = String(prop.value || "").trim();
          }
        }
      }
    } catch {
      // fail-open to official deeplink
    }
  }
  if (shipping.includes("로켓프레시")) {
    if (price >= 15000) shipping = "로켓프레시 · 와우 무료배송";
    else if (price > 0) shipping = "로켓프레시 · 와우 15,000원 이상 무료배송";
  }

  let deeplink = "";
  try {
    const dlRes = await createDeeplink(env, [cleanUrl || rawUrl], "");
    const first = Array.isArray(dlRes?.data) ? dlRes.data[0] : null;
    const cand = String(first?.shortenUrl || first?.landingUrl || "").trim();
    if (cand.startsWith("https://link.coupang.com/")) deeplink = cand;
  } catch {
    // fallback cleanly below
  }
  if (!deeplink) {
    deeplink = rawUrl.startsWith("https://link.coupang.com/") ? rawUrl : cleanUrl;
  }

  if (pid && title && deeplink && typeof dbOps?.upsertWatchLinkMeta === "function") {
    const optionKey = vid ? `pid:${pid}:vid:${vid}` : iid ? `pid:${pid}:iid:${iid}` : "";
    await dbOps
      .upsertWatchLinkMeta(env, {
        productId: pid,
        optionKey,
        title,
        targetUrl: deeplink,
        salePrice: price,
      })
      .catch(() => {});
  }

  const lines = [
    "🔍 <b>쿠팡 최저가 진단</b>",
    "<blockquote><b>📢 이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다.</b></blockquote>",
  ];
  if (title) lines.push(`• 상품: <b>${esc(title)}</b>`);
  if (price >= 1000) {
    lines.push(`• 현재가: <b>${price.toLocaleString("en-US")}원</b>${shipping ? ` (${esc(shipping)})` : ""}`);
  }
  if (isSoldOut) {
    lines.push("• 판정: 🚫 <b>현재 품절 또는 판매 종료된 옵션이에요</b>");
  } else if (avgPrice >= 1000 && price >= 1000) {
    const diffPct = Math.round(((avgPrice - price) * 100) / avgPrice);
    const isSuspiciousSpike =
      (minPrice >= 1000 && avgPrice >= minPrice * 2.7 && diffPct >= 63) || diffPct >= 70;
    const minPart = minPrice >= 1000 ? ` · 최저가 ${minPrice.toLocaleString("en-US")}원` : "";
    lines.push(`• 최근 3주 평균: ${avgPrice.toLocaleString("en-US")}원${minPart}`);
    if (isSuspiciousSpike) {
      lines.push("• 판정: ⚠️ <b>최근 가격 변동폭이 커 3주 평균 비교 신뢰도가 낮아요</b>");
    } else if (diffPct >= 10) {
      lines.push(`• 판정: ✅ <b>3주 평균 대비 ${diffPct}% 저렴 — 지금 구매 추천</b>`);
    } else if (diffPct <= -5) {
      lines.push(`• 판정: ⏳ <b>3주 평균 대비 ${Math.abs(diffPct)}% 비쌈 — 가격 하락 알림을 추천해요</b>`);
    } else {
      lines.push("• 판정: ⚖️ <b>최근 3주 평균가 부근이에요</b>");
    }
  } else {
    lines.push("• 판정: ℹ️ 최근 3주 가격 추이 데이터가 부족해 공식 구매 링크만 준비했어요.");
  }
  if (obsDateMs > 0 && Date.now() - obsDateMs > 24 * 3600 * 1000) {
    const kd = kstDateObj(new Date(obsDateMs));
    lines.push(`• 시세 관측 기준: ${kd.getUTCMonth() + 1}/${kd.getUTCDate()} (변동 가능)`);
  }

  const kb = [[{ text: "🛒 쿠팡에서 바로 구매 ↗", style: "success", url: deeplink }]];
  if (pid && price >= 1200) {
    const targets = calcWatchTargets(price).slice(0, 2);
    if (targets.length > 0) {
      kb.push(
        targets.map((t) => ({
          text: `📉 -${t.pct}% (${t.price.toLocaleString("en-US")}원↓)`,
          callback_data: `alert:watch:${pid}:${t.price}`,
        }))
      );
    }
  }
  kb.push([{ text: "📋 내 알림 관리", callback_data: "alert:menu" }]);

  return {
    text: lines.join("\n"),
    reply_markup: { inline_keyboard: kb },
    deeplink,
    pid,
    price,
    avgPrice,
    minPrice,
  };
}

async function searchMenu(env, chatId, session, { chat = null, user = null } = {}) {
  session.mode = "search_wait";
  const btns = SEARCH_PRESETS.map((s) => ({ text: s, callback_data: `menu:find:${s}` }));
  await replyTo(env, chatId, "검색할 품목을 고르세요. 다른 상품은 이름을 입력해도 됩니다.", {
    reply_markup: { inline_keyboard: [btns.slice(0, 3), btns.slice(3)] },
  });
  await reopenAdminKeyboard(env, chat || { id: chatId, type: "private" }, user || { id: chatId }, session);
}

async function flyerStatus(env, chatId, user, chat, session, dbOps) {
  if (!isAdminUpdate(env, user, chat)) return;
  if (session.mode === "alert_wait") session.mode = "";
  const [st, recentPosts] = await Promise.all([
    dbOps.readFlyerStatus(env),
    typeof dbOps.queryRecentPosts === "function" ? dbOps.queryRecentPosts(env, 5).catch(() => []) : Promise.resolve([]),
  ]);
  const today = formatKstYmd();
  let sentText = "기록 확인 불가";
  let waitingText = "기록 확인 불가";
  let waitingCount = 0;
  if (st) {
    const sent = st.date === today ? Number(st.community_sent || 0) : 0;
    sentText = `${sent.toLocaleString("en-US")}건`;
    waitingCount = Number(st.waiting || 0);
    waitingText = `${waitingCount.toLocaleString("en-US")}건`;
  }
  const hmUpdated = st?.updated_at ? formatKstHm(st.updated_at) : "";
  const updatedLine = hmUpdated ? `\n마지막 갱신 ${hmUpdated} KST` : "";
  const waitingBlock = formatWaitingQueueBlock(st?.waiting_items, waitingCount);
  const recentLines = formatRecentPostLines(recentPosts, 5);
  const recentBlock = recentLines.length > 0 ? `\n\n📌 <b>최근 채널 발행</b>\n${recentLines.join("\n")}` : "";
  const undersupplied = Array.isArray(st?.undersupplied_fields) ? st.undersupplied_fields : [];
  const gapBlock = undersupplied.length > 0
    ? `\n\n⚠️ <b>공급 부족 분야 (48시간)</b>\n${undersupplied.slice(0, 6).map((g) => `• ${esc(g.field)}: 구독 ${Number(g.subscribers || 0)}명 · 발행 ${Number(g.supply_48h || 0)}건`).join("\n")}`
    : "";
  const budgetSt = st?.search_budget && typeof st.search_budget === "object" ? st.search_budget : null;
  const budgetLine = budgetSt
    ? `\n검색 API(직전 60분): ${Number(budgetSt.used_60m || 0)}/${Number(budgetSt.cap || 9)}회${budgetSt.cooling_down ? " (429 쿨다운 중)" : ""}`
    : "";
  await clearAdminKeyboardAnchor(env, chatId, session);
  await replyTo(
    env,
    chatId,
    `📰 오늘 전단지 현황 · 한국시간\n\n오늘 송출한 커뮤니티 상품 ${sentText}\n현재 전단지 대기 상품 ${waitingText} (다음 발송 ${nextScheduledSlotLabel()})${budgetLine}${updatedLine}${waitingBlock}${gapBlock}${recentBlock}`,
    {
      parse_mode: "HTML",
      disable_web_page_preview: true,
      reply_markup: buildRemoteKeyboard(),
    }
  );
}

function addAlertMessage(env, origin, uid, rawKw, dbOps, parseNatural = true, explicitMaxPrice = 0) {
  let parsed;
  if (parseNatural) {
    parsed = parseAlertInput(rawKw);
  } else {
    const clean = String(rawKw || "").trim().replace(/\s+/g, " ");
    parsed = { keyword: clean, keyword_norm: normalizeKeyword(clean), max_price: 0, min_discount: 0, exclude_terms: [] };
  }
  const kw = parsed.keyword;
  const maxPrice = explicitMaxPrice > 0 ? explicitMaxPrice : parsed.max_price;
  const minDisc = parsed.min_discount;
  const excl = parsed.exclude_terms || [];
  if (!kw || normalizeKeyword(kw).length < 2) {
    return Promise.resolve({ ok: false, message: "키워드는 2~24자로 입력해 주세요.", recent_matches: [] });
  }
  return dbOps.createOrUpdateAlert(env, origin, String(uid), kw, maxPrice, minDisc, excl.join(", ")).then((res) => {
    if (!res.ok) {
      if (res.error === "limit_exceeded") {
        return { ok: false, message: "키워드는 최대 10개까지 등록할 수 있어요. 기존 키워드를 지운 뒤 다시 등록해 주세요.", recent_matches: [] };
      }
      if (res.error === "invalid_keyword") {
        return { ok: false, message: "키워드는 2~24자로 입력해 주세요.", recent_matches: [] };
      }
      return { ok: false, message: "일시적인 오류로 등록하지 못했습니다.", recent_matches: [] };
    }
    const label = formatAlertConditionBadge(res);
    let msg;
    if (res.already_exists && res.updated) msg = `조건을 업데이트했어요: '${label}'`;
    else if (res.already_exists) msg = `이미 등록된 키워드예요: '${label}'`;
    else msg = `알림 등록 완료: '${label}' (${Number(res.count || 1)}/10)`;
    return { ...res, ok: true, message: msg };
  });
}

async function alertMenu(env, chat, uid, session, dbOps, { notice = "", recentMatches = null, editMessageObj = null } = {}) {
  if (chat?.type !== "private") {
    await replyTo(env, chat.id, "꿀템봇과의 개인 대화에서 알림 버튼을 눌러 설정해 주세요.");
    return;
  }
  clearCompare(session);
  session.mode = "alert_wait";

  const { alerts: rowsData, prefs } = await dbOps.listUserAlerts(env, String(uid));
  const keywords = rowsData.map((r) => String(r.keyword || "").trim()).filter(Boolean);
  const existingNorms = new Set(keywords.map((k) => normalizeKeyword(k)));
  const isPaused = Number(prefs.paused || 0) === 1;
  const quietNight = Number(prefs.quiet_night ?? 1) === 1;
  const statusStr = isPaused ? "⏸️ 일시정지됨" : "🟢 수신 중";
  const nightStr = quietNight ? "🌙 야간무음 ON(23~08시)" : "☀️ 야간무음 OFF";

  const lines = [];
  if (notice) lines.push(`ℹ️ ${esc(notice)}`, "");
  lines.push(`🔎 <b>키워드 알림 (${keywords.length}/10개)</b> · ${statusStr} · ${nightStr}`);
  if (rowsData.length > 0) {
    for (const r of rowsData) {
      if (!r.keyword) continue;
      const badge = formatAlertConditionBadge(r);
      const hits = Number(r.hit_count || 0);
      const hitS = hits > 0 ? ` <i>(누적 ${hits}회)</i>` : "";
      lines.push(`• <code>${esc(badge)}</code>${hitS}`);
    }
  } else {
    lines.push("아직 등록된 키워드가 없어요.");
  }
  if (recentMatches?.length) lines.push(...formatRecentMatchesBlock(recentMatches));
  lines.push(
    "",
    "💡 <b>원하는 키워드를 채팅으로 바로 입력하세요.</b> (예: <code>햇반</code>, <code>삼다수 -탄산수</code>)\n" +
      "• 끄려면 아래 ❌ 버튼을 누르거나 <code>햇반 알림 해제</code>라고 입력하면 돼요."
  );
  const text = lines.join("\n");

  const kbRows = [];
  if (rowsData.length > 0) {
    const delBtns = [];
    for (const r of rowsData) {
      const kw = String(r.keyword || "").trim();
      if (!kw) continue;
      const rid = Number(r.id || 0);
      const shortLbl = formatScopedDeleteLabel(kw);
      const cb = rid > 0 ? `alert:delid:${rid}` : safeCbStr("alert:del:", kw);
      delBtns.push({ text: `❌ ${shortLbl}`, callback_data: cb });
    }
    for (let i = 0; i < delBtns.length; i += 2) kbRows.push(delBtns.slice(i, i + 2));

    const addBtns = ALERT_PRESETS
      .filter((p) => !existingNorms.has(normalizeKeyword(p)))
      .map((p) => ({ text: `+ ${p}`, callback_data: `alert:add:${p}` }));
    for (let i = 0; i < addBtns.length; i += 3) kbRows.push(addBtns.slice(i, i + 3));

    const ctrlRow = [
      { text: "🔍 최근 매칭", callback_data: "alert:recent" },
      { text: isPaused ? "▶️ 알림 재개" : "⏸️ 일시정지", callback_data: "alert:toggle_pause" },
      { text: quietNight ? "☀️ 야간무음 끄기" : "🌙 야간무음 켜기", callback_data: "alert:toggle_quiet" },
    ];
    kbRows.push(ctrlRow);

    if (isAdmin(env, uid)) {
      kbRows.push([{ text: "📊 구독자 키워드 통계", callback_data: "alert:stats" }]);
    }
    kbRows.push([
      { text: "🗑️ 전체 삭제", callback_data: "alert:clear" },
      { text: "🏠 메뉴", callback_data: "compare:home" },
    ]);
  } else {
    kbRows.push(ALERT_PRESETS.slice(0, 3).map((p) => ({ text: `+ ${p}`, callback_data: `alert:add:${p}` })));
    const emptyFooter = [];
    if (isAdmin(env, uid)) emptyFooter.push({ text: "📊 구독자 키워드 통계", callback_data: "alert:stats" });
    emptyFooter.push({ text: "🏠 메뉴", callback_data: "compare:home" });
    kbRows.push(emptyFooter);
  }
  const markup = { inline_keyboard: kbRows };

  if (editMessageObj && !editMessageObj.photo) {
    try {
      await tgApi(env, "editMessageText", {
        chat_id: chat.id,
        message_id: editMessageObj.message_id,
        text,
        reply_markup: markup,
        parse_mode: "HTML",
        disable_web_page_preview: true,
      });
      return;
    } catch {
      // Fall through to replyTo
    }
  }
  await replyTo(env, chat.id, text, {
    reply_markup: markup,
    parse_mode: "HTML",
    disable_web_page_preview: true,
  });
  if (!editMessageObj && isAdmin(env, uid)) {
    await reopenAdminKeyboard(env, chat, { id: uid }, session);
  }
}

async function searchCmd(env, chat, user, keyword, session = null) {
  if (!isAdminUpdate(env, user, chat)) return;
  const msg = await replyTo(env, chat.id, `🔍 '${keyword}' 검색 중...`);
  const msgId = msg?.message_id;
  try {
    const res = await searchProducts(env, keyword, 5, String(env?.COUPANG_SUB_ID || "").trim());
    const items = Array.isArray(res?.data?.productData) ? res.data.productData : [];
    if (items.length === 0) {
      if (msgId) await tgApi(env, "editMessageText", { chat_id: chat.id, message_id: msgId, text: `❌ '${keyword}'에 대한 검색 결과가 없습니다.` });
      await reopenAdminKeyboard(env, chat, user, session);
      return;
    }
    if (msgId) {
      await tgApi(env, "editMessageText", {
        chat_id: chat.id,
        message_id: msgId,
        text: `🔎 <b>'${esc(keyword)}' 검색 결과 상위 5개</b>:`,
        parse_mode: "HTML",
      });
    }
    for (let i = 0; i < Math.min(5, items.length); i += 1) {
      const item = items[i];
      const pName = String(item.productName || "");
      const pPrice = Number.parseInt(String(item.productPrice || 0), 10) || 0;
      const pUrl = String(item.productUrl || "");
      const imgUrl = String(item.productImage || "");
      const caption = `[${i + 1}] <b>${esc(pName)}</b>\n💰 가격: <b>${pPrice.toLocaleString("en-US")}원</b>`;
      const markup = { inline_keyboard: [[{ text: "👉 쿠팡에서 보기", url: pUrl }]] };
      if (imgUrl) {
        try {
          await tgApi(env, "sendPhoto", { chat_id: chat.id, photo: imgUrl, caption, reply_markup: markup, parse_mode: "HTML" });
          continue;
        } catch {
          // Fall through to text message
        }
      }
      await replyTo(env, chat.id, caption, { reply_markup: markup, parse_mode: "HTML" });
    }
  } catch (err) {
    if (msgId) await tgApi(env, "editMessageText", { chat_id: chat.id, message_id: msgId, text: `❌ 검색 중 오류 발생: ${err.message}` }).catch(() => {});
  }
  await reopenAdminKeyboard(env, chat, user, session);
}

async function opsStatusCmd(env, chat, user, dbOps, session = null) {
  if (!isAdminUpdate(env, user, chat)) return;
  const markup = {
    inline_keyboard: [
      [{ text: "🔄 새로고침", callback_data: "menu:ops" }, { text: "📉 종합 분석기", callback_data: "analyzer:open:summary" }],
      [{ text: "🔎 수집 현황", callback_data: "sources:open:1" }, { text: "📈 유저·DM 통계", callback_data: "ustats:open:cat" }],
      [{ text: "📊 파트너스 리포트", callback_data: "menu:report" }, { text: "🔥 매출·클릭 분석 (7일)", callback_data: "topitems:open:7" }],
    ],
  };
  try {
    let data;
    if (typeof dbOps?.queryOpsDashboard === "function") {
      data = await dbOps.queryOpsDashboard(env);
    } else {
      const [memberStats, flyerStatus, funnelToday, alertStats, recentPosts] = await Promise.all([
        typeof dbOps?.queryChannelMemberStats === "function" ? dbOps.queryChannelMemberStats(env).catch(() => null) : null,
        typeof dbOps?.readFlyerStatus === "function" ? dbOps.readFlyerStatus(env).catch(() => null) : null,
        typeof dbOps?.readSourceFunnelSummary === "function" ? dbOps.readSourceFunnelSummary(env, 1).catch(() => null) : null,
        typeof dbOps?.queryAlertStats === "function" ? dbOps.queryAlertStats(env).catch(() => null) : null,
        typeof dbOps?.queryRecentPosts === "function" ? dbOps.queryRecentPosts(env, 5).catch(() => []) : [],
      ]);
      data = {
        member_stats: memberStats,
        flyer_status: flyerStatus,
        funnel_today: funnelToday,
        alert_stats: alertStats,
        category_stats: alertStats?.category_stats || null,
        posts_24h: null,
        recent_posts: recentPosts || [],
      };
    }
    const text = formatOpsDashboardTelegram(data, env);
    await replyTo(env, chat.id, text, {
      reply_markup: markup,
      parse_mode: "HTML",
      disable_web_page_preview: true,
    });
  } catch {
    await replyTo(env, chat.id, "❌ 운영 현황을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.", { reply_markup: markup });
  }
  await reopenAdminKeyboard(env, chat, user, session);
}

const ANALYZER_REASON_KR_MAP = {
  low_discount: "할인율 미달",
  above_observed_low: "기존 최저가 초과",
  no_baseline_yet: "시세 기준선 부족",
  no_drop: "가격 변동 없음",
  stale_quote_wait: "시세 확인 대기",
  stale_quote: "시세 오래됨",
  stale_quote_lowchart_cooldown: "로우차트 휴식 대기",
  unverified_option: "옵션 확인 실패",
  wait_ambiguous_option: "옵션 모호 대기",
  unconfirmed_shipping: "배송비 미확인",
  unconfirmed_price: "가격 미확인",
  confirmed_price_mismatch: "가격 불일치",
  low_review_count: "리뷰 수 부족",
  low_rating: "평점 미달",
  low_review_trust: "리뷰 신뢰 미달",
  recent_duplicate: "최근 중복",
  coupang_72h_duplicate: "쿠팡 72h 중복",
  market_overpriced: "시세 대비 비쌈",
  insufficient_community_proof: "커뮤 검증 부족",
  lowchart_missing: "로우차트 미등록",
  price_manipulation_spike: "정가 부풀림 의심",
  it_rate: "IT 할인율 미달",
  it_quote: "IT 시세 미달",
  wait_low_reaction: "커뮤 반응 대기",
  no_link: "링크 없음",
  expired: "종료·품절",
  source_vendor_missing: "판매처 누락",
  link_fail: "링크 발급 실패",
  detail_network_error: "상세 네트워크 오류",
  detail_transient: "상세 일시 실패",
  cap_or_cooldown: "상한·쿨다운",
  duplicate: "중복 제외",
};

const ANALYZER_CAT_KR_MAP = {
  food: "식품",
  living: "생활·주방",
  it: "IT·가전",
  clothes: "패션·의류",
  beauty: "뷰티",
  pet: "반려동물",
  sports: "스포츠",
  camp: "캠핑",
  car: "자동차",
  interior: "인테리어",
  books: "도서",
  hobby: "취미",
  tools: "공구",
  garden: "원예",
  general: "기타",
};

function analyzerCatLabel(code) {
  const k = String(code || "").trim().toLowerCase();
  return ANALYZER_CAT_KR_MAP[k] || k || "기타";
}

function analyzerPctDelta(cur, prev) {
  const c = Number(cur || 0);
  const p = Number(prev || 0);
  if (p <= 0) return c > 0 ? "신규" : "-";
  const pct = Math.round(((c - p) / p) * 100);
  return pct > 0 ? `+${pct}%` : `${pct}%`;
}

function analyzerAgeMin(isoStr, nowDate = new Date()) {
  if (!isoStr) return null;
  const ms = Date.parse(String(isoStr));
  if (!Number.isFinite(ms)) return null;
  return Math.max(0, Math.round((nowDate.getTime() - ms) / 60000));
}

export function buildAnalyzerKeyboard(tab = "summary") {
  const safeTab = ["summary", "revenue", "funnel"].includes(tab) ? tab : "summary";
  return {
    inline_keyboard: [
      [
        { text: safeTab === "summary" ? "✓ 종합 진단" : "종합 진단", callback_data: "analyzer:summary" },
        { text: safeTab === "revenue" ? "✓ 수익·효율" : "수익·효율", callback_data: "analyzer:revenue" },
        { text: safeTab === "funnel" ? "✓ 병목·수집" : "병목·수집", callback_data: "analyzer:funnel" },
      ],
      [
        { text: "🔄 새로고침", callback_data: `analyzer:refresh:${safeTab}` },
        { text: "📡 운영 현황", callback_data: "menu:ops" },
      ],
    ],
  };
}

export function formatAnalyzerTelegram(data, { tab = "summary", nowDate = new Date() } = {}) {
  const safeTab = ["summary", "revenue", "funnel"].includes(tab) ? tab : "summary";
  const k = kstDateObj(nowDate);
  const nowStr = `${k.getUTCFullYear()}.${String(k.getUTCMonth() + 1).padStart(2, "0")}.${String(
    k.getUTCDate()
  ).padStart(2, "0")} ${String(k.getUTCHours()).padStart(2, "0")}:${String(k.getUTCMinutes()).padStart(2, "0")}`;
  const n = (v) => Number(v || 0).toLocaleString("en-US");

  const runners = data?.runners || {};
  const krAge = analyzerAgeMin(runners?.kr?.last_at, nowDate);
  const ghaAge = analyzerAgeMin(runners?.gha?.last_at, nowDate);
  const fo = runners?.failover || {};
  const budget = data?.search_budget || {};
  const enuri = data?.enuri_health || {};
  const member = data?.member_stats || {};
  const posts = data?.posts || {};
  const p7 = posts.this_7d || { total: 0, coupang: 0, toss: 0, closed: 0 };
  const pp7 = posts.prev_7d || { total: 0, coupang: 0, toss: 0, closed: 0 };
  const p24 = posts.last_24h || { total: 0, coupang: 0, toss: 0 };
  const cp7 = data?.coupang_this_7d || null;
  const cpp7 = data?.coupang_prev_7d || null;
  const toss7 = data?.toss_perf?.d7 || null;
  const tossSyncAge = analyzerAgeMin(data?.toss_perf?.updated_at, nowDate);
  const funnel = data?.funnel || {};
  const demandList = Array.isArray(data?.demand_by_category) ? data.demand_by_category : [];
  const supply48 = posts.supply_48h_by_category || {};

  const gaps = demandList
    .map((d) => ({
      category: String(d.category || ""),
      users: Number(d.users || 0),
      supply: Number(supply48[d.category] || 0),
    }))
    .filter((x) => x.users >= 2 && x.supply <= 1)
    .sort((a, b) => a.supply - b.supply || b.users - a.users);

  const reasons7 = Object.entries(funnel.this_7d_reasons || {})
    .filter(([rk, rv]) => Number(rv || 0) > 0 && !String(rk).startsWith("ua_"))
    .sort((a, b) => Number(b[1]) - Number(a[1]));
  const reasonTotal = reasons7.reduce((acc, [, rv]) => acc + Number(rv || 0), 0);

  if (safeTab === "revenue") {
    const lines = [
      "📉 <b>[종합 분석기 · 수익·효율]</b>",
      `<i>AI 미사용 · DB/API 실측 집계 (${nowStr} KST)</i>`,
      "",
      "⚔️ <b>쿠팡 vs 토스 (최근 7일)</b>",
    ];
    if (cp7) {
      const cpConv = cp7.clicks > 0 ? ((cp7.orders / cp7.clicks) * 100).toFixed(1) : "0.0";
      const cpPerPost = p7.coupang > 0 ? Math.round(cp7.commission / p7.coupang) : 0;
      lines.push(
        `• <b>쿠팡</b>: 발행 ${n(p7.coupang)} · 클릭 ${n(cp7.clicks)} · 주문 ${n(cp7.orders)} (<b>${cpConv}%</b>)`,
        `  ↳ 매출 ${n(cp7.gmv)}원 · 수익 <b>${n(cp7.commission)}원</b> (글당 <b>${n(cpPerPost)}원</b>)`
      );
    } else {
      lines.push(`• <b>쿠팡</b>: 발행 ${n(p7.coupang)}건 (실적 API 대기)`);
    }
    if (toss7) {
      const tConv = toss7.clicks > 0 ? ((toss7.orders / toss7.clicks) * 100).toFixed(1) : "0.0";
      const tPerPost = p7.toss > 0 ? Math.round(toss7.expected_commission / p7.toss) : 0;
      const syncLbl = tossSyncAge !== null ? ` · ${tossSyncAge}분 전 동기화` : "";
      lines.push(
        `• <b>토스</b>: 발행 ${n(p7.toss)} · 클릭 ${n(toss7.clicks)} · 주문 ${n(toss7.orders)} (<b>${tConv}%</b>)${syncLbl}`,
        `  ↳ 결제 ${n(toss7.gmv)}원 · 예상 <b>${n(toss7.expected_commission)}원</b> (글당 <b>${n(tPerPost)}원</b>)`
      );
    } else {
      lines.push(`• <b>토스</b>: 발행 ${n(p7.toss)}건 (한국 PC 7일 요약 동기화 대기)`);
    }

    const pb = posts.price_buckets_7d || {};
    const pbTotal = Math.max(1, Number(pb.under_10k || 0) + Number(pb.k10_30 || 0) + Number(pb.k30_100 || 0) + Number(pb.over_100k || 0));
    const fmtPb = (label, v) => `${label} ${n(v)}건(${Math.round((Number(v || 0) / pbTotal) * 100)}%)`;
    lines.push(
      "",
      "💰 <b>가격대별 발행 (최근 7일)</b>",
      `• ${fmtPb("1만↓", pb.under_10k)} · ${fmtPb("1~3만", pb.k10_30)}`,
      `• ${fmtPb("3~10만", pb.k30_100)} · ${fmtPb("10만+", pb.over_100k)}`
    );

    const ts = posts.time_slots_7d || {};
    lines.push(
      "",
      "🕒 <b>시간대별 발행 (최근 7일)</b>",
      `• 새벽(00-06) ${n(ts.dawn)} · 아침(06-11) ${n(ts.morning)}`,
      `• 낮(11-17) ${n(ts.day)} · 저녁(17-24) ${n(ts.evening)}`
    );

    const cats7 = (Array.isArray(posts.by_category_7d) ? posts.by_category_7d : []).slice(0, 6);
    lines.push("", "📦 <b>분야별 발행 TOP 6 (7일)</b>");
    if (cats7.length > 0) {
      for (const c of cats7) {
        const cnt = Number(c.count || 0);
        const cls = Number(c.closed || 0);
        const clsPct = cnt > 0 ? Math.round((cls / cnt) * 100) : 0;
        lines.push(`• ${esc(analyzerCatLabel(c.category))}: <b>${n(cnt)}건</b> (마감 ${clsPct}%)`);
      }
    } else {
      lines.push("• 집계 데이터 없음");
    }
    return lines.join("\n").slice(0, 3900);
  }

  if (safeTab === "funnel") {
    const todaySrc = funnel.today_sources || {};
    const todayRuns = Number(funnel.today_runs || 0);
    const warnings = [];
    for (const [src, info] of Object.entries(todaySrc)) {
      const blk = Number(info?.blocked || 0);
      const fnd = Number(info?.found || 0);
      const psd = Number(info?.passed || 0);
      if (blk > 0) {
        warnings.push(`🔴 <b>${esc(DASHBOARD_SHORT_NAME[src] || sourceKr(src))}</b> · 차단 ${n(blk)}회 (발견 ${n(fnd)})`);
      } else if (todayRuns >= 5 && fnd === 0 && psd === 0 && !["fmkorea", "dealspot", "it_seed_shadow"].includes(src)) {
        warnings.push(`⚪ ${esc(DASHBOARD_SHORT_NAME[src] || sourceKr(src))} · 오늘 0건`);
      }
    }

    const lines = [
      "📉 <b>[종합 분석기 · 병목·수집]</b>",
      `<i>AI 미사용 · DB/API 실측 집계 (${nowStr} KST)</i>`,
      "",
      `🚨 <b>주의·차단·0건 출처 (오늘 · ${n(todayRuns)}회 실행)</b>`,
    ];
    if (warnings.length > 0) {
      lines.push(...warnings.slice(0, 8));
    } else {
      lines.push("• 🟢 특이 차단/0건 출처 없음");
    }

    const src7 = Object.entries(funnel.this_7d_sources || {})
      .map(([src, info]) => ({
        src,
        found: Number(info?.found || 0),
        passed: Number(info?.passed || 0),
      }))
      .filter((x) => x.passed > 0 && !["catbest_shadow", "it_seed_shadow"].includes(x.src))
      .sort((a, b) => b.passed - a.passed || b.found - a.found)
      .slice(0, 6);
    lines.push("", "🏆 <b>출처별 통과 TOP 6 (7일)</b>");
    if (src7.length > 0) {
      for (const s of src7) {
        lines.push(`• ${esc(DASHBOARD_SHORT_NAME[s.src] || sourceKr(s.src))}: 발견 ${n(s.found)} → 통과 <b>${n(s.passed)}</b>`);
      }
    } else {
      lines.push("• 집계 데이터 없음");
    }

    lines.push("", "🧱 <b>주요 탈락 사유 TOP 6 (7일)</b>");
    if (reasons7.length > 0) {
      for (const [rk, rv] of reasons7.slice(0, 6)) {
        const cnt = Number(rv || 0);
        const pct = reasonTotal > 0 ? Math.round((cnt / reasonTotal) * 100) : 0;
        const lbl = ANALYZER_REASON_KR_MAP[rk] || TECHNICAL_ERROR_REASON_LABELS[rk] || rk;
        lines.push(`• ${esc(lbl)}: <b>${n(cnt)}건</b> (${pct}%)`);
      }
    } else {
      lines.push("• 집계 데이터 없음");
    }

    lines.push("", "🕳️ <b>수요 대비 공급 부족 (최근 48시간)</b>");
    if (gaps.length > 0) {
      for (const g of gaps.slice(0, 6)) {
        lines.push(`• ${esc(analyzerCatLabel(g.category))}: 알림 ${n(g.users)}명 · 공급 <b>${n(g.supply)}건</b>`);
      }
    } else {
      lines.push("• 🟢 구독자 많은 분야 모두 정상 공급 중");
    }
    return lines.join("\n").slice(0, 3900);
  }

  // Default: summary tab
  const krBadge = krAge === null ? "⚪ 미확인" : krAge <= 35 ? `🟢 ${krAge}분 전` : krAge <= 55 ? `🟡 ${krAge}분 전` : `🔴 ${krAge}분 전`;
  const ghaBadge = ghaAge === null ? "⚪ 미확인" : ghaAge <= 25 ? `🟢 ${ghaAge}분 전` : `🟡 ${ghaAge}분 전`;
  const foTxt = fo.active ? `비상전환 ON(${Number(fo.outage_minutes || 0)}분)` : "정상";
  const enuriTxt = enuri.blocked_flag || Number(enuri.blocked || 0) > 0 ? `차단 ${n(enuri.blocked)}` : "정상";
  const bUsed = Number(budget.used_60m ?? 0);
  const bCap = Number(budget.cap ?? 9);

  const lines = [
    "📉 <b>[종합 분석기 · 진단]</b>",
    `<i>AI 미사용 · 규칙 기반 자동 진단 (${nowStr} KST)</i>`,
    "",
    "🚦 <b>시스템 상태</b>",
    `• 한국PC ${krBadge} · 클라우드 ${ghaBadge} · ${foTxt}`,
    `• 검색 예산 <b>${n(bUsed)}/${n(bCap)}</b> · 에누리 ${enuriTxt}`,
    "",
    "📈 <b>주간 비교 (최근 7일 vs 직전 7일)</b>",
    `• 구독자: <b>${n(member.count)}명</b> (7일 ${Number(member.this_7d_net || 0) >= 0 ? "+" : ""}${n(member.this_7d_net)} · 직전 ${Number(member.prev_7d_net || 0) >= 0 ? "+" : ""}${n(member.prev_7d_net)})`,
    `• 발행: <b>${n(p7.total)}건</b> (${analyzerPctDelta(p7.total, pp7.total)}) — 쿠팡 ${n(p7.coupang)}(${analyzerPctDelta(p7.coupang, pp7.coupang)}) · 토스 ${n(p7.toss)}(${analyzerPctDelta(p7.toss, pp7.toss)})`,
  ];
  if (cp7) {
    lines.push(
      `• 쿠팡 수익: <b>${n(cp7.commission)}원</b> (${cpp7 ? analyzerPctDelta(cp7.commission, cpp7.commission) : "-"}) · 주문 ${n(cp7.orders)} · 클릭 ${n(cp7.clicks)}`
    );
  } else {
    lines.push("• 쿠팡 수익: API 조회 대기");
  }
  if (toss7) {
    lines.push(
      `• 토스 예상: <b>${n(toss7.expected_commission)}원</b> · 주문 ${n(toss7.orders)} · 클릭 ${n(toss7.clicks)}`
    );
  } else {
    lines.push("• 토스 예상: 한국 PC 요약 동기화 대기");
  }

  // Deterministic rule-based insights (max 4 bullets)
  const insights = [];
  if (krAge !== null && krAge > 55) {
    insights.push(`🔴 한국 PC 생존 신호 ${krAge}분 지연 — 전원/절전/스케줄러 확인 필요`);
  } else if (enuri.blocked_flag || Number(enuri.blocked || 0) > 0) {
    insights.push(`🟡 에누리 가격검증 차단(${n(enuri.blocked)}회) 감지`);
  } else {
    insights.push("🟢 러너·가격검증 정상 가동 중");
  }
  if (cp7 && toss7 && p7.coupang > 0 && p7.toss > 0) {
    const cpPP = Math.round(cp7.commission / p7.coupang);
    const tPP = Math.round(toss7.expected_commission / p7.toss);
    if (cpPP > 0 && tPP > 0) {
      if (tPP > cpPP * 1.2) {
        insights.push(`💡 글당 수익: 토스(${n(tPP)}원)가 쿠팡(${n(cpPP)}원) 대비 ${(tPP / cpPP).toFixed(1)}배`);
      } else if (cpPP > tPP * 1.2) {
        insights.push(`💡 글당 수익: 쿠팡(${n(cpPP)}원)이 토스(${n(tPP)}원) 대비 ${(cpPP / tPP).toFixed(1)}배`);
      } else {
        insights.push(`💡 글당 수익: 쿠팡(${n(cpPP)}원) · 토스(${n(tPP)}원) 유사 수준`);
      }
    }
  }
  if ((pp7.coupang >= 10 && p7.coupang <= pp7.coupang * 0.65) || p24.coupang <= 3) {
    insights.push(`🟡 쿠팡 발행 둔화 (최근 24h ${n(p24.coupang)}건 · 7일 ${n(p7.coupang)}건)`);
  }
  if (reasons7.length > 0 && reasonTotal > 0) {
    const [topRk, topCnt] = reasons7[0];
    const lbl = ANALYZER_REASON_KR_MAP[topRk] || TECHNICAL_ERROR_REASON_LABELS[topRk] || topRk;
    insights.push(`🧱 최대 탈락 원인: ${lbl} (${Math.round((Number(topCnt) / reasonTotal) * 100)}%)`);
  }
  const zeroGaps = gaps.filter((g) => g.users >= 4 && g.supply === 0);
  if (zeroGaps.length > 0 && insights.length < 4) {
    const names = zeroGaps.slice(0, 2).map((g) => `${analyzerCatLabel(g.category)}(${g.users}명)`).join("·");
    insights.push(`🕳️ 48h 공급 0건 분야: ${names}`);
  }

  lines.push("", "🧭 <b>자동 진단</b>");
  for (const tip of insights.slice(0, 4)) {
    lines.push(`• ${tip}`);
  }
  return lines.join("\n").slice(0, 3900);
}

async function analyzerCmd(env, chat, user, dbOps, { tab = "summary", editMessageObj = null, session = null } = {}) {
  if (!isAdminUpdate(env, user, chat)) return;
  const safeTab = ["summary", "revenue", "funnel"].includes(tab) ? tab : "summary";
  const markup = buildAnalyzerKeyboard(safeTab);
  try {
    const now = new Date();
    const todayStr = formatKstYmd(now);
    const d7Start = formatKstYmd(new Date(now.getTime() - 6 * 86400 * 1000));
    const prev7Start = formatKstYmd(new Date(now.getTime() - 13 * 86400 * 1000));
    const prev7End = formatKstYmd(new Date(now.getTime() - 7 * 86400 * 1000));

    const [baseData, commThisRes, commPrevRes] = await Promise.all([
      typeof dbOps?.queryAnalyzerData === "function" ? dbOps.queryAnalyzerData(env, now) : Promise.resolve({}),
      getCommissionReport(env, d7Start, todayStr).catch(() => null),
      safeTab === "summary" ? getCommissionReport(env, prev7Start, prev7End).catch(() => null) : Promise.resolve(null),
    ]);
    const cpThis = Array.isArray(commThisRes?.data) && commThisRes.data.length > 0
      ? summarizePartnerStats(commThisRes.data).total
      : null;
    const cpPrev = Array.isArray(commPrevRes?.data) && commPrevRes.data.length > 0
      ? summarizePartnerStats(commPrevRes.data).total
      : null;
    const merged = { ...(baseData || {}), coupang_this_7d: cpThis, coupang_prev_7d: cpPrev };
    const text = formatAnalyzerTelegram(merged, { tab: safeTab, nowDate: now });
    if (editMessageObj && !editMessageObj.photo) {
      try {
        await tgApi(env, "editMessageText", {
          chat_id: chat.id,
          message_id: editMessageObj.message_id,
          text,
          reply_markup: markup,
          parse_mode: "HTML",
          disable_web_page_preview: true,
        });
        return;
      } catch (err) {
        if (String(err?.message || "").toLowerCase().includes("message is not modified")) {
          return;
        }
      }
    }
    await replyTo(env, chat.id, text, {
      reply_markup: markup,
      parse_mode: "HTML",
      disable_web_page_preview: true,
    });
    await reopenAdminKeyboard(env, chat, user, session);
  } catch {
    await replyTo(env, chat.id, "❌ 종합 분석기를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.", { reply_markup: markup });
    await reopenAdminKeyboard(env, chat, user, session);
  }
}

async function sourcesStatusCmd(env, chat, user, dbOps, { days = 1, editMessageObj = null, session = null } = {}) {
  if (!isAdminUpdate(env, user, chat)) return;
  const safeDays = days === 3 || days === 7 ? days : 1;
  const markup = buildSourceDashboardKeyboard(safeDays);
  try {
    const funnel =
      typeof dbOps?.readSourceFunnelSummary === "function"
        ? await dbOps.readSourceFunnelSummary(env, safeDays)
        : null;
    const text = formatSourceDashboardTelegram(funnel || {}, { days: safeDays });
    if (editMessageObj && !editMessageObj.photo) {
      try {
        await tgApi(env, "editMessageText", {
          chat_id: chat.id,
          message_id: editMessageObj.message_id,
          text,
          reply_markup: markup,
          parse_mode: "HTML",
          disable_web_page_preview: true,
        });
        return;
      } catch (err) {
        if (String(err?.message || "").toLowerCase().includes("message is not modified")) {
          return;
        }
      }
    }
    await replyTo(env, chat.id, text, {
      reply_markup: markup,
      parse_mode: "HTML",
      disable_web_page_preview: true,
    });
    await reopenAdminKeyboard(env, chat, user, session);
  } catch {
    await replyTo(env, chat.id, "❌ 수집 현황을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.", { reply_markup: markup });
    await reopenAdminKeyboard(env, chat, user, session);
  }
}

async function userDmStatsCmd(env, chat, user, dbOps, { tab = "cat", editMessageObj = null, session = null } = {}) {
  if (!isAdminUpdate(env, user, chat)) return;
  const safeTab = ["cat", "kw", "users", "trend"].includes(tab) ? tab : "cat";
  const markup = formatUserDmStatsKeyboard(safeTab);
  try {
    let text;
    if (typeof dbOps?.queryDetailedUserDmStats === "function") {
      const data = await dbOps.queryDetailedUserDmStats(env);
      text = formatUserDmStatsTelegram(data || {}, { tab: safeTab });
    } else if (typeof dbOps?.queryAlertStats === "function") {
      const st = await dbOps.queryAlertStats(env);
      text = st ? formatAlertStatsTelegram(st) : "❌ 통계를 불러오지 못했습니다.";
    } else {
      text = "❌ 통계를 불러오지 못했습니다.";
    }
    if (editMessageObj && !editMessageObj.photo) {
      try {
        await tgApi(env, "editMessageText", {
          chat_id: chat.id,
          message_id: editMessageObj.message_id,
          text,
          reply_markup: markup,
          parse_mode: "HTML",
          disable_web_page_preview: true,
        });
        return;
      } catch (err) {
        if (String(err?.message || "").toLowerCase().includes("message is not modified")) {
          return;
        }
      }
    }
    await replyTo(env, chat.id, text, {
      reply_markup: markup,
      parse_mode: "HTML",
      disable_web_page_preview: true,
    });
    await reopenAdminKeyboard(env, chat, user, session);
  } catch {
    await replyTo(env, chat.id, "❌ 유저·DM 통계를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.", { reply_markup: markup });
    await reopenAdminKeyboard(env, chat, user, session);
  }
}

function resolveOrderSourceBadgeWithCtag(order, ctagMap) {
  const sub = String(order?.subId || "").trim();
  if (sub) return formatOrderSourceBadge(sub);
  const ctag = String(order?.ctag || "").trim();
  const pid = String(order?.productId || "").trim();
  if (ctag && ctagMap && typeof ctagMap === "object") {
    const hit = ctagMap[ctag];
    if (hit) {
      const srcLabel = DASHBOARD_SHORT_NAME[hit.source] || sourceKr(hit.source || "채널");
      const suffix = pid && ctag === pid ? "" : "·연관";
      return `✈️텔레그램·${srcLabel}${suffix}`;
    }
    return "🔖외부 일반링크";
  }
  return formatOrderSourceBadge(sub);
}

function truncLabel(s, maxLen = 24) {
  const clean = String(s || "").replace(/\s+/g, " ").trim();
  if (clean.length <= maxLen) return clean;
  return `${clean.slice(0, maxLen - 1).trimEnd()}…`;
}

export function buildTopItemsKeyboard(days = 7) {
  const safeDays = Number(days) >= 15 ? 30 : 7;
  return {
    inline_keyboard: [
      [
        { text: safeDays === 7 ? "✓ 최근 7일" : "최근 7일", callback_data: "topitems:7" },
        { text: safeDays === 30 ? "✓ 최근 30일" : "최근 30일", callback_data: "topitems:30" },
      ],
      [
        { text: "🔄 새로고침", callback_data: `topitems:refresh:${safeDays}` },
        { text: "📊 파트너스 리포트", callback_data: "menu:report" },
      ],
    ],
  };
}

export function formatTopItemsDashboardTelegram(summary, { days = 7, nowDate = new Date() } = {}) {
  const safeDays = Number(days) >= 15 ? 30 : 7;
  const k = kstDateObj(nowDate);
  const nowLabel = `${k.getUTCFullYear()}.${String(k.getUTCMonth() + 1).padStart(2, "0")}.${String(
    k.getUTCDate()
  ).padStart(2, "0")} ${String(k.getUTCHours()).padStart(2, "0")}:${String(k.getUTCMinutes()).padStart(2, "0")}`;

  const t = summary?.total || {
    clicks: 0,
    orders: 0,
    order_rows: 0,
    gmv: 0,
    commission: 0,
    direct_gmv: 0,
    basket_gmv: 0,
  };
  const n = (v) => Number(v || 0).toLocaleString("en-US");
  const lines = [
    `🔥 <b>[품목별 매출·클릭 분석 · 최근 ${safeDays}일]</b>`,
    `📅 조회 기준: ${nowLabel} KST`,
    "",
    "💰 <b>전체 요약</b>",
    `• 총 판매액 <b>${n(t.gmv)}원</b> / 수익 <b>${n(t.commission)}원</b> (주문 ${n(t.orders)}건 · 클릭 ${n(t.clicks)}회)`,
  ];
  if (t.gmv > 0) {
    const directPct = Math.round((t.direct_gmv / t.gmv) * 100);
    const basketPct = Math.max(0, 100 - directPct);
    lines.push(
      `• 직접 구매 <b>${directPct}%</b> (${n(t.direct_gmv)}원) · 다른상품 연관 <b>${basketPct}%</b> (${n(t.basket_gmv)}원)`
    );
  }

  const cats = (summary?.by_category || []).slice(0, 5);
  lines.push("", "📦 <b>잘 팔린 분야 TOP 5 (매출 기준)</b>");
  if (cats.length > 0) {
    for (const c of cats) {
      lines.push(`• ${esc(c.category)}: <b>${n(c.gmv)}원</b> (${c.share_pct}% · ${n(c.rows)}건)`);
    }
  } else {
    lines.push("• 집계된 주문 내역 없음");
  }

  const bought = (summary?.by_bought_product || []).slice(0, 5);
  lines.push("", "🛒 <b>실제 많이 팔린 상품 TOP 5 (매출 기준)</b>");
  if (bought.length > 0) {
    bought.forEach((p, idx) => {
      lines.push(
        `  ${idx + 1}. ${esc(truncLabel(p.product_name, 24))} (${esc(p.category)}) — <b>${n(p.gmv)}원</b> (${n(p.quantity)}개 · 수익 ${n(p.commission)}원)`
      );
    });
  } else {
    lines.push("• 집계된 구매 상품 없음");
  }

  const topClicks = (summary?.by_clicks || []).slice(0, 5);
  lines.push("", "👆 <b>많이 클릭한 핫딜 TOP 5 (클릭 기준)</b>");
  if (topClicks.length > 0) {
    topClicks.forEach((d, idx) => {
      const srcLabel = d.source
        ? DASHBOARD_SHORT_NAME[d.source] || sourceKr(d.source)
        : d.is_mapped
        ? "채널"
        : "외부";
      const outcome =
        d.direct_rows > 0 && d.basket_rows > 0
          ? `직 ${d.direct_rows}·간 ${d.basket_rows} → ${n(d.gmv)}원`
          : d.direct_rows > 0
          ? `직 ${d.direct_rows} → ${n(d.gmv)}원`
          : d.basket_rows > 0
          ? `간 ${d.basket_rows} → ${n(d.gmv)}원`
          : "구매 없음";
      lines.push(
        `  ${idx + 1}. ${esc(truncLabel(d.title, 24))} (${esc(srcLabel)}) — <b>${n(d.clicks)}클릭</b> (${outcome})`
      );
    });
  } else {
    lines.push("• 집계된 클릭 내역 없음");
  }

  const deals = (summary?.by_trigger_deal || []).slice(0, 5);
  lines.push("", "🔗 <b>클릭 유입으로 매출 난 링크 TOP 5</b>");
  if (deals.length > 0) {
    deals.forEach((d, idx) => {
      const srcLabel = d.source
        ? DASHBOARD_SHORT_NAME[d.source] || sourceKr(d.source)
        : d.is_mapped
        ? "채널"
        : "외부";
      const splitTag =
        d.direct_rows > 0 && d.basket_rows > 0
          ? `직 ${d.direct_rows}·간 ${d.basket_rows}`
          : d.direct_rows > 0
          ? `직 ${d.direct_rows}`
          : `간 ${d.basket_rows}`;
      const clicksPart = d.clicks > 0 ? `${n(d.clicks)}클릭 · ` : "";
      lines.push(
        `  ${idx + 1}. ${esc(truncLabel(d.title, 24))} (${esc(srcLabel)}) — <b>${n(d.gmv)}원</b> · 수익 ${n(d.commission)}원 (${clicksPart}${splitTag})`
      );
    });
  } else {
    lines.push("• 집계된 링크 매출 없음");
  }

  const noSales = (summary?.top_clicked_no_sale || []).slice(0, 3);
  if (noSales.length > 0) {
    lines.push("", "👀 <b>클릭만 있고 구매 없는 상품 TOP 3</b>");
    noSales.forEach((x, idx) => {
      const srcLabel = x.source
        ? DASHBOARD_SHORT_NAME[x.source] || sourceKr(x.source)
        : x.is_mapped
        ? "채널"
        : "외부";
      lines.push(`  ${idx + 1}. ${esc(truncLabel(x.title, 24))} (${esc(srcLabel)}) — 클릭 <b>${n(x.clicks)}회</b>`);
    });
  }

  const srcs = (summary?.by_source || []).filter((s) => s.clicks > 0 || s.orders > 0 || s.gmv !== 0).slice(0, 6);
  if (srcs.length > 0) {
    lines.push("", "📡 <b>출처별 클릭·수익</b>");
    for (const s of srcs) {
      const label =
        s.source === "external"
          ? "외부 일반링크"
          : s.source === "etc"
          ? "기타"
          : DASHBOARD_SHORT_NAME[s.source] || sourceKr(s.source);
      lines.push(
        `• ${esc(label)}: 수익 <b>${n(s.commission)}원</b> (${n(s.gmv)}원 · ${n(s.orders)}건 · ${n(s.clicks)}클릭)`
      );
    }
  }

  lines.push("", "※ <i>쿠팡 파트너스 집계는 전날 실적이 다음 날 오후 3시경 반영됩니다.</i>");
  return lines.join("\n");
}

async function topItemsCmd(env, chat, user, dbOps, { days = 7, editMessageObj = null, session = null } = {}) {
  if (!isAdminUpdate(env, user, chat)) return;
  const safeDays = Number(days) >= 15 ? 30 : 7;
  let msgId = editMessageObj?.message_id || 0;
  if (!msgId) {
    const loading = await replyTo(env, chat.id, `🔥 잘 나가는 품목 (최근 ${safeDays}일) 분석 중...`);
    msgId = loading?.message_id || 0;
  }
  try {
    const now = new Date();
    const endDate = formatKstYmd(now);
    const startDate = formatKstYmd(new Date(now.getTime() - (safeDays - 1) * 86400 * 1000));
    const [orderRows, clickRes] = await Promise.all([
      getAllOrderReports(env, startDate, endDate, 5),
      getClickReport(env, startDate, endDate).catch(() => ({ data: [] })),
    ]);
    const clickRows = Array.isArray(clickRes?.data) ? clickRes.data : [];

    const orderedCtags = [];
    const seenCtag = new Set();
    for (const it of orderRows) {
      const ct = String(it?.ctag || "").trim();
      if (/^\d{4,20}$/.test(ct) && !seenCtag.has(ct)) {
        seenCtag.add(ct);
        orderedCtags.push(ct);
      }
    }
    const clickAgg = new Map();
    for (const r of clickRows) {
      const ct = String(r?.ctag || "").trim();
      if (!/^\d{4,20}$/.test(ct)) continue;
      clickAgg.set(ct, (clickAgg.get(ct) || 0) + (Number.parseInt(String(r?.click || 0), 10) || 0));
    }
    const sortedClickCtags = Array.from(clickAgg.entries())
      .sort((a, b) => b[1] - a[1])
      .map(([ct]) => ct)
      .filter((ct) => !seenCtag.has(ct));
    const targetCtags = orderedCtags.concat(sortedClickCtags).slice(0, 160);

    const ctagMap = {};
    if (targetCtags.length > 0 && typeof dbOps?.lookupLinkSourcesByProductIds === "function") {
      for (let i = 0; i < targetCtags.length; i += 40) {
        const chunk = targetCtags.slice(i, i + 40);
        const part = await dbOps.lookupLinkSourcesByProductIds(env, chunk).catch(() => null);
        if (part && typeof part === "object") {
          Object.assign(ctagMap, part);
        }
      }
    }

    const summary = summarizeTopItems(orderRows, clickRows, ctagMap);
    const text = formatTopItemsDashboardTelegram(summary, { days: safeDays, nowDate: now });
    const markup = buildTopItemsKeyboard(safeDays);
    if (msgId) {
      try {
        await tgApi(env, "editMessageText", {
          chat_id: chat.id,
          message_id: msgId,
          text,
          parse_mode: "HTML",
          reply_markup: markup,
        });
      } catch (err) {
        if (!String(err).includes("message is not modified")) throw err;
      }
    } else {
      await replyTo(env, chat.id, text, { parse_mode: "HTML", reply_markup: markup });
    }
  } catch (err) {
    if (msgId) {
      await tgApi(env, "editMessageText", {
        chat_id: chat.id,
        message_id: msgId,
        text: `❌ 인기 품목 조회 중 오류: ${esc(err.message)}`,
      }).catch(() => {});
    }
  }
  if (!editMessageObj) {
    await reopenAdminKeyboard(env, chat, user, session);
  }
}

async function reportCmd(env, chat, user, origin, dbOps, weekly = false, session = null) {
  if (chat.type !== "private" || !isAdmin(env, user?.id) || Number(chat.id) !== Number(user.id)) return;
  const msg = await replyTo(env, chat.id, "📊 파트너스 매출·실적 통계 조회 중...");
  const msgId = msg?.message_id;
  try {
    const now = new Date();
    const k = kstDateObj(now);
    const kMonth = k.getUTCMonth() + 1;
    const kDay = k.getUTCDate();
    const todayStr = formatKstYmd(now);
    const monthStart = formatKstMonthStartYmd(now);
    const weekStart = formatKstYmd(new Date(now.getTime() - 6 * 86400 * 1000));
    const needWeekFetch = weekly || weekStart < monthStart;
    const needPrevMonth = !weekly && kDay <= 3;

    let prevMonthStart = "";
    let prevMonthEnd = "";
    let prevMonthNum = 0;
    if (needPrevMonth) {
      const prevEndDate = new Date(Date.UTC(k.getUTCFullYear(), k.getUTCMonth(), 0));
      const py = prevEndDate.getUTCFullYear();
      const pm = String(prevEndDate.getUTCMonth() + 1).padStart(2, "0");
      const pd = String(prevEndDate.getUTCDate()).padStart(2, "0");
      prevMonthNum = prevEndDate.getUTCMonth() + 1;
      prevMonthStart = `${py}${pm}01`;
      prevMonthEnd = `${py}${pm}${pd}`;
    }

    const [commMonthRes, commWeekRes, prevMonthRes, orders, clickRes, flyerStatus, memberStats] = await Promise.all([
      weekly ? null : getCommissionReport(env, monthStart, todayStr),
      needWeekFetch ? getCommissionReport(env, weekStart, todayStr) : Promise.resolve(null),
      needPrevMonth ? getCommissionReport(env, prevMonthStart, prevMonthEnd).catch(() => null) : Promise.resolve(null),
      getAllOrderReports(env, weekStart, todayStr),
      weekly ? getClickReport(env, weekStart, todayStr).catch(() => ({ data: [] })) : null,
      dbOps.readFlyerStatus(env).catch(() => null),
      dbOps.queryChannelMemberStats(env).catch(() => null),
    ]);
    const clickRows = Array.isArray(clickRes?.data) ? clickRes.data : [];

    const commMonthRows = commMonthRes?.data || [];
    const commWeekRows = needWeekFetch
      ? commWeekRes?.data || []
      : commMonthRows.filter((r) => String(r?.date || "") >= weekStart);
    const prevMonthRows = prevMonthRes?.data || [];

    const mStats = summarizePartnerStats(commMonthRows);
    const wStats = summarizePartnerStats(commWeekRows, orders);
    const prevStats = prevMonthRows.length > 0 ? summarizePartnerStats(prevMonthRows) : null;

    const hasActivity = (b) =>
      b.clicks !== 0 || b.orders !== 0 || b.cancels !== 0 || b.gmv !== 0 || b.commission !== 0;

    const fmtPeriodLine = (label, b) => {
      const cancelPart = b.cancels > 0 ? `·취소 ${b.cancels.toLocaleString("en-US")}` : "";
      return `• <b>${label}</b>: 판매액 <b>${b.gmv.toLocaleString("en-US")}원</b> / 수익 <b>${b.commission.toLocaleString(
        "en-US"
      )}원</b> (주문 ${b.orders.toLocaleString("en-US")}건${cancelPart} · 클릭 ${b.clicks.toLocaleString("en-US")}회)`;
    };

    const fmtSignedWon = (v) =>
      v >= 0 ? `+${Number(v).toLocaleString("en-US")}원` : `${Number(v).toLocaleString("en-US")}원`;
    let monthGrowthLine = "";
    if (mStats.latest_date) {
      const lMd =
        mStats.latest_date.length === 8
          ? `${mStats.latest_date.slice(4, 6)}/${mStats.latest_date.slice(6, 8)}`
          : mStats.latest_date;
      const lt = mStats.latest_total || {};
      const lGmv = Number(lt.gmv || 0);
      const lComm = Number(lt.commission || 0);
      const lOrd = Number(lt.orders || 0);
      const lClk = Number(lt.clicks || 0);
      const prevGmv = Number(mStats.total.gmv || 0) - lGmv;
      const prevComm = Number(mStats.total.commission || 0) - lComm;
      if (lGmv !== 0 || lComm !== 0 || lOrd !== 0) {
        const ordPart = lOrd > 0 ? ` · 주문 +${lOrd.toLocaleString("en-US")}건` : "";
        monthGrowthLine = `  ↳ 직전 ${prevGmv.toLocaleString("en-US")}원 → <b>${fmtSignedWon(
          lGmv
        )}</b> (수익 ${prevComm.toLocaleString("en-US")}원 → <b>${fmtSignedWon(lComm)}</b>${ordPart} · ${lMd} 반영)`;
      } else if (lClk > 0) {
        monthGrowthLine = `  ↳ 직전 대비 변동 없음 (클릭 +${lClk.toLocaleString("en-US")}회 · ${lMd} 반영)`;
      }
    }

    const latestSrc = mStats.latest_date ? mStats : wStats;
    const summaryLines = [];
    if (latestSrc.latest_date) {
      const ldTop = latestSrc.latest_date;
      const lMdTop = ldTop.length === 8 ? `${ldTop.slice(4, 6)}/${ldTop.slice(6, 8)}` : ldTop;
      summaryLines.push(fmtPeriodLine(`📅 ${lMdTop} 하루 실적`, latestSrc.latest_total));
    }
    summaryLines.push(
      fmtPeriodLine(`${kMonth}월 누적 (${kMonth}/1~${kMonth}/${kDay})`, mStats.total)
    );
    if (monthGrowthLine) {
      summaryLines.push(monthGrowthLine);
    }
    if (prevStats && hasActivity(prevStats.total)) {
      summaryLines.push(fmtPeriodLine(`${prevMonthNum}월 확정 마감`, prevStats.total));
    }
    const summaryBlock = `💰 <b>판매액·수익 요약</b>\n${summaryLines.join("\n")}`;

    const channelBlock = weekly
      ? formatChannelSplitBlock(wStats, "채널별 분리 집계 (최근 7일)")
      : formatChannelSplitBlock(mStats, `${kMonth}월 누적 채널별 분리 집계`);

    const taggedOrders = wStats.tagged_orders
      .filter((it) => weekly || (latestSrc.latest_date && it.date === latestSrc.latest_date))
      .sort((a, b) => {
      const cmpDate = String(b.date || "").localeCompare(String(a.date || ""));
      if (cmpDate !== 0) return cmpDate;
      return Math.round(Number(b.gmv || 0)) - Math.round(Number(a.gmv || 0));
    });
    const orderCtags = Array.from(
      new Set(taggedOrders.map((it) => String(it?.ctag || "").trim()).filter((v) => /^\d{4,20}$/.test(v)))
    );
    const clickAgg = new Map();
    for (const r of clickRows) {
      const ct = String(r?.ctag || "").trim();
      const cVal = Number.parseInt(String(r?.click || 0), 10) || 0;
      if (/^\d{4,20}$/.test(ct) && cVal > 0) {
        clickAgg.set(ct, (clickAgg.get(ct) || 0) + cVal);
      }
    }
    const topClickCtags = Array.from(clickAgg.entries())
      .sort((a, b) => b[1] - a[1])
      .map(([ct]) => ct)
      .filter((ct) => !orderCtags.includes(ct));
    const lookupCtags = orderCtags.concat(topClickCtags).slice(0, 40);
    const ctagMap =
      lookupCtags.length > 0 && typeof dbOps?.lookupLinkSourcesByProductIds === "function"
        ? await dbOps.lookupLinkSourcesByProductIds(env, lookupCtags).catch(() => null)
        : null;

    let ctagSplitBlock = "";
    if (weekly && ctagMap && taggedOrders.length > 0) {
      let tgCnt = 0;
      let tgDirect = 0;
      let tgHalo = 0;
      let tgGmv = 0;
      let tgComm = 0;
      let extCnt = 0;
      let extGmv = 0;
      let extComm = 0;
      for (const it of taggedOrders) {
        const g = Math.round(Number(it.gmv || 0));
        const c = Math.round(Number(it.commission || 0));
        const sub = String(it.subId || "").trim().toLowerCase();
        const ctag = String(it.ctag || "").trim();
        const pid = String(it.productId || "").trim();
        const isTg = sub.startsWith("tg") || sub.startsWith("auto_") || sub.startsWith("hotpang") || Boolean(ctag && ctagMap[ctag]);
        if (isTg) {
          tgCnt += 1;
          tgGmv += g;
          tgComm += c;
          if (pid && ctag === pid) tgDirect += 1;
          else tgHalo += 1;
        } else {
          extCnt += 1;
          extGmv += g;
          extComm += c;
        }
      }
      const splitLines = [
        "🎯 <b>최근 7일 주문 출처 판별 (ctag 대조)</b>",
        `• ✈️ 텔레그램(@HOTpang911): <b>${tgCnt.toLocaleString("en-US")}건 · ${tgGmv.toLocaleString("en-US")}원</b> (수익 ${tgComm.toLocaleString("en-US")}원 · 직접 ${tgDirect} / 연관 ${tgHalo})`,
      ];
      if (extCnt > 0) {
        splitLines.push(
          `• 🔖 외부 일반링크: <b>${extCnt.toLocaleString("en-US")}건 · ${extGmv.toLocaleString("en-US")}원</b> (수익 ${extComm.toLocaleString("en-US")}원)`
        );
      }
      ctagSplitBlock = `${splitLines.join("\n")}\n\n`;
    }

    const grossGmv = taggedOrders.reduce((acc, it) => acc + Math.round(Number(it.gmv || 0)), 0);
    const orderLines = taggedOrders.slice(0, 5).map((it) => {
      const dRaw = String(it.date || "");
      const dFmt = dRaw.length === 8 ? `${dRaw.slice(4, 6)}/${dRaw.slice(6, 8)}` : dRaw;
      const pname = String(it.productName || "상품").slice(0, 28);
      const qty = Number(it.quantity || 1);
      const g = Math.round(Number(it.gmv || 0));
      const c = Math.round(Number(it.commission || 0));
      const srcBadge = resolveOrderSourceBadgeWithCtag(it, ctagMap);
      return `• [${dFmt}·${esc(srcBadge)}] ${esc(pname)} x${qty} (<b>${g.toLocaleString("en-US")}원</b> / 수익 ${c.toLocaleString("en-US")}원)`;
    });
    if (taggedOrders.length > 5) {
      orderLines.push(`• 외 ${taggedOrders.length - 5}건 추가`);
    }
    const orderTitle = weekly ? "최근 7일 주문 품목" : "최근 확정일 주문 품목";
    const ordersBlock =
      orderLines.length > 0
        ? `🛒 <b>[${orderTitle}]</b> (${taggedOrders.length.toLocaleString("en-US")}건 · 주문액 <b>${grossGmv.toLocaleString(
            "en-US"
          )}원</b>)\n${orderLines.join("\n")}`
        : `🛒 <b>[${orderTitle}]</b>\n• 확정 주문 내역 없음`;

    const dailyLines = [];
    if (latestSrc.latest_date) {
      const ld = latestSrc.latest_date;
      const lt = latestSrc.latest_total;
      const ltg = latestSrc.latest_telegram;
      const lpw = latestSrc.latest_poliwiki;
      const lFmt = ld.length === 8 ? `${ld.slice(0, 4)}.${ld.slice(4, 6)}.${ld.slice(6, 8)}` : ld;
      dailyLines.push(
        `📌 <b>최근 확정일 실적 (${lFmt})</b>`,
        `• 판매액 / 확정 수익: <b>${lt.gmv.toLocaleString("en-US")}원</b> / <b>${lt.commission.toLocaleString("en-US")}원</b>`,
        `• 주문/취소/클릭: <b>${lt.orders.toLocaleString("en-US")}건</b> / ${lt.cancels.toLocaleString("en-US")}건 / ${lt.clicks.toLocaleString("en-US")}회`
      );
      if (ltg.clicks + ltg.orders + lpw.clicks + lpw.orders > 0) {
        dailyLines.push(
          `• ✈️ 텔레그램: <b>${ltg.gmv.toLocaleString("en-US")}원</b> (${ltg.orders.toLocaleString(
            "en-US"
          )}건·수익 ${ltg.commission.toLocaleString("en-US")}원) · 🔖 출처 미확인: <b>${lpw.gmv.toLocaleString(
            "en-US"
          )}원</b> (${lpw.orders.toLocaleString("en-US")}건·수익 ${lpw.commission.toLocaleString("en-US")}원)`
        );
      }
    } else {
      dailyLines.push("📌 <b>최근 확정일 실적</b>: 집계 내역 없음");
    }

    const liveParts = [];
    const mCnt = Number(memberStats?.count || 0);
    if (mCnt > 0) {
      const net = Number(memberStats?.today_net || 0);
      const netStr = net > 0 ? `+${net.toLocaleString("en-US")}명` : net < 0 ? `${net.toLocaleString("en-US")}명` : "변동 없음";
      liveParts.push(`👥 구독자 <b>${mCnt.toLocaleString("en-US")}명</b> (오늘 ${netStr})`);
    }
    if (flyerStatus?.date === todayStr) {
      const sentCnt = Number(flyerStatus.community_sent || 0);
      liveParts.push(`📣 오늘 채널 발행 <b>${sentCnt.toLocaleString("en-US")}건</b>`);
    }
    if (liveParts.length > 0) {
      dailyLines.push(`• ${liveParts.join(" · ")}`);
    }
    const dailyBottomBlock = `━━━━━━━━━━━━━━━━━━\n${dailyLines.join("\n")}`;

    const topItemsBlock = weekly && formatTopItemsSummaryBlock(summarizeTopItems(taggedOrders, clickRows, ctagMap), {
      heading: "🏆 실제 잘 팔린 품목 (매출 기준 · 최근 7일)",
      clickHeading: "👆 많이 클릭한 핫딜 (클릭 기준 · 최근 7일)",
      sourceLabelFn: (s) => DASHBOARD_SHORT_NAME[s] || sourceKr(s),
      escFn: esc,
    });
    const topItemsSection = topItemsBlock ? `${topItemsBlock}\n\n` : "";

    const nowLabel = `${k.getUTCFullYear()}.${String(kMonth).padStart(2, "0")}.${String(kDay).padStart(2, "0")} ${String(
      k.getUTCHours()
    ).padStart(2, "0")}:${String(k.getUTCMinutes()).padStart(2, "0")}`;
    const note = "※ <i>쿠팡 API 실적은 D+1~D+2에 확정 집계됩니다.</i>";
    const reportText = (weekly ? [
      `📊 <b>[최근 7일 실적]</b> ${weekStart}~${todayStr} KST`,
      fmtPeriodLine("최근 7일", wStats.total),
      formatDailySalesBlock(wStats.daily, "최근 7일 일별 판매액", 7),
      channelBlock, ctagSplitBlock.trim(), ordersBlock, topItemsSection.trim(), note,
    ] : [
      `📊 <b>[쿠팡 파트너스 매출·실적 리포트]</b>\n📅 조회 기준: ${nowLabel} KST`,
      summaryBlock, channelBlock, ordersBlock, note, dailyBottomBlock,
    ]).filter(Boolean).join("\n\n");

    const reportMarkup = {
      inline_keyboard: [[
        weekly
          ? { text: "🔥 매출·클릭 분석 (7일)", callback_data: "topitems:open:7" }
          : { text: "📊 최근 7일 보기", callback_data: "menu:weekly" },
        { text: "🔥 30일 분석", callback_data: "topitems:open:30" },
      ]],
    };
    if (msgId) {
      await tgApi(env, "editMessageText", {
        chat_id: chat.id,
        message_id: msgId,
        text: reportText,
        parse_mode: "HTML",
        reply_markup: reportMarkup,
      });
    } else {
      await replyTo(env, chat.id, reportText, { parse_mode: "HTML", reply_markup: reportMarkup });
    }
  } catch (err) {
    if (msgId) await tgApi(env, "editMessageText", { chat_id: chat.id, message_id: msgId, text: `❌ 실적 조회 중 오류: ${esc(err.message)}` }).catch(() => {});
  }
  await reopenAdminKeyboard(env, chat, user, session);
}

export function isTargetPublicChannel(env, chat) {
  if (!chat) return false;
  const pub = String(env?.TELEGRAM_PUBLIC_CHANNEL_ID || "@HOTpang911").trim();
  if (pub.startsWith("@")) {
    return String(chat.username || "").trim().toLowerCase() === pub.slice(1).toLowerCase();
  }
  return String(chat.id ?? "") === pub;
}

async function handleChatMemberUpdate(cm, env, dbOps) {
  if (!cm || !isTargetPublicChannel(env, cm.chat)) return;
  const oldSt = String(cm.old_chat_member?.status || "");
  const newSt = String(cm.new_chat_member?.status || "");
  const joined = LEFT_STATUSES.has(oldSt) && JOINED_STATUSES.has(newSt);
  const left = JOINED_STATUSES.has(oldSt) && LEFT_STATUSES.has(newSt);
  if (!joined && !left) return;

  let cnt;
  try {
    cnt = await tgApi(env, "getChatMemberCount", { chat_id: cm.chat.id });
  } catch (err) {
    console.warn("getChatMemberCount failed", String(err));
    return;
  }
  if (typeof cnt !== "number") return;

  const res = await dbOps.recordChannelMemberCount(env, cnt);
  const adminId = parseAdminChatId(env);
  if (!res || adminId === null) return;
  if (Number(res.delta || 0) > 0) {
    const kstHour = kstDateObj().getUTCHours();
    const quiet = kstHour >= 0 && kstHour < 7;
    try {
      await tgApi(env, "sendMessage", {
        chat_id: adminId,
        text: formatBotMemberGrowthDm(res),
        parse_mode: "HTML",
        disable_notification: quiet,
      });
    } catch (err) {
      console.warn("member growth DM failed", String(err));
    }
  }
}

async function handleCallbackQuery(query, env, origin, dbOps) {
  const data = String(query.data || "");
  const msg = query.message;
  const chat = msg?.chat;
  const user = query.from;
  const uid = user?.id;
  if (!chat || !uid) {
    await tgApi(env, "answerCallbackQuery", { callback_query_id: query.id }).catch(() => {});
    return;
  }

  if (data.startsWith("guide:")) {
    await handleGuideTap(env,tgApi,query);
    return;
  }
  if (data.startsWith("settle:")) {
    if (!isAdminUpdate(env, user, chat)) {
      await tgApi(env, "answerCallbackQuery", {
        callback_query_id: query.id,
        text: "관리자만 확인할 수 있어요.",
        show_alert: true,
      }).catch(() => {});
      return;
    }
    const m = /^settle:(detail|summary):(coupang|toss):(\d{8})$/.exec(data);
    if (!m) {
      await tgApi(env, "answerCallbackQuery", { callback_query_id: query.id }).catch(() => {});
      return;
    }
    const [, mode, mall, ymd] = m;
    const metaKey = `settlement_report_${mall}_${ymd}`;
    let snap = null;
    try {
      const row = await env.DB.prepare("SELECT value FROM channel_meta WHERE key = ? LIMIT 1")
        .bind(metaKey)
        .first();
      if (row?.value) snap = JSON.parse(String(row.value));
    } catch {
      snap = null;
    }
    const nextText = mode === "detail" ? String(snap?.detail_text || "").trim() : String(snap?.summary_text || "").trim();
    if (!nextText) {
      await tgApi(env, "answerCallbackQuery", {
        callback_query_id: query.id,
        text: "저장된 결산 상세 내역이 만료되었어요.",
        show_alert: true,
      }).catch(() => {});
      return;
    }
    await tgApi(env, "answerCallbackQuery", { callback_query_id: query.id }).catch(() => {});
    const nextBtn = mode === "detail"
      ? { text: "🔼 요약으로 접기", callback_data: `settle:summary:${mall}:${ymd}` }
      : { text: "📋 상세 내역 보기", callback_data: `settle:detail:${mall}:${ymd}` };
    try {
      await tgApi(env, "editMessageText", {
        chat_id: chat.id,
        message_id: msg.message_id,
        text: nextText,
        parse_mode: "HTML",
        disable_web_page_preview: true,
        reply_markup: { inline_keyboard: [[nextBtn]] },
      });
    } catch (err) {
      if (!String(err).includes("message is not modified")) throw err;
    }
    return;
  }
  if (data.startsWith("today:")) {
    await tgApi(env, "answerCallbackQuery", { callback_query_id: query.id }).catch(() => {});
    if (chat.type !== "private" || chat.id !== uid) return;
    const isNew = data === "today:coupang_new" || data === "today:toss_new";
    const mall = data.startsWith("today:toss") ? "toss" : "coupang";
    await sendTodayMallDigest(env, uid, mall, { editMessageId: isNew ? 0 : msg.message_id });
    return;
  }
  if (data.startsWith("categories:")) {
    await tgApi(env,"answerCallbackQuery",{callback_query_id:query.id}).catch(()=>{});
    if (chat.type !== "private" || chat.id !== uid) return;
    if (data === "categories:preview" || data === "categories:preview_new") {
      const [{ results: subRows }, activeDeals] = await Promise.all([
        env.DB.prepare("SELECT category FROM category_subscriptions WHERE chat_id=?").bind(String(uid)).all(),
        queryActiveChannelDeals(env, { hours: 36, limit: 80 }),
      ]);
      const subSet = new Set(
        (subRows || []).map((r) => String(r?.category || "").trim()).filter(Boolean)
      );
      const matched = (activeDeals || [])
        .filter((d) => {
          const [fbParent, fbCode] = topicFor(d.category, d.title);
          const tp = String(d.topic_parent || fbParent || "").trim();
          const tc = String(d.topic_code || fbCode || "").trim();
          if (tp || tc) {
            return Boolean((tp && subSet.has(tp)) || (tc && subSet.has(tc)));
          }
          return Boolean(d.category && subSet.has(d.category));
        })
        .sort(
          (a, b) =>
            (Number(b.discount_rate || 0) - Number(a.discount_rate || 0)) ||
            (Number(b.message_id || 0) - Number(a.message_id || 0))
        )
        .slice(0, 5);
      const lines = ["📦 <b>선택한 분야 · 지금 진행중 핫딜</b>"];
      const kb = [];
      if (matched.length === 0) {
        lines.push("", "현재 선택한 분야에 방금 올라온 진행중 핫딜이 없어요. 새 특가가 뜨면 알려드릴게요!");
      } else {
        const hasToss = matched.some((d) => String(d.mall || "").toLowerCase() === "toss" || isOfficialTossUrl(d.url));
        const hasCoupang = matched.some((d) => !(String(d.mall || "").toLowerCase() === "toss" || isOfficialTossUrl(d.url)));
        for (const d of matched) {
          const isToss = String(d.mall || "").toLowerCase() === "toss" || isOfficialTossUrl(d.url);
          const comp = String(d.comparison_label || "").trim();
          const hasOwnTossMeas = isToss && isTossOwnMeasuredBasis(comp);
          const hasMeas = !isToss && isMeasuredBasis(comp);
          const rawDisc = Number(d.discount_rate || 0);
          const shipFee = Math.max(0, Number(d.shipping_fee || 0) || 0);
          const totalP = d.sale_price > 0 ? d.sale_price + shipFee : 0;
          const hasOrig = Number(d.orig_price || 0) > totalP && totalP > 0;
          const disc = isToss
            ? (hasOwnTossMeas && rawDisc > 0 ? `${formatShortBasis(comp)} 대비 ${rawDisc}%↓ ` : "")
            : (rawDisc > 0 && hasMeas
              ? `${comp} 대비 ${rawDisc}%↓ `
              : (!hasMeas && hasOrig && rawDisc > 0 && rawDisc < 50 ? `정가대비 ${rawDisc}%↓ ` : ""));
          const price = d.sale_price > 0 ? (shipFee > 0 ? `총 ${totalP.toLocaleString("en-US")}원` : `${d.sale_price.toLocaleString("en-US")}원`) : "";
          const condLabel = isToss ? "" : formatPriceConditionLabel(d.price_condition || d.price_condition_label);
          const meta = [disc + price, condLabel, d.unit_info, d.shipping_label].filter((x) => String(x || "").trim()).join(" · ");
          const baseLabel = String(d.short_title || d.title || "상품").trim();
          const rawLabel = isToss && !baseLabel.startsWith("[토스]") ? `[토스] ${baseLabel}` : baseLabel;
          const btnLabel = rawLabel.length > 16 ? `${rawLabel.slice(0, 15).trimEnd()}…` : rawLabel;
          lines.push(`• <b>${esc(rawLabel)}</b>${meta ? ` (${esc(meta)})` : ""}`);
          kb.push([{
            text: `🛒 ${btnLabel}${price ? ` · ${disc}${price}` : ""} ↗`,
            style: "success",
            url: d.url,
          }]);
        }
        const previewDisclosure = hasToss
          ? (hasCoupang ? DUAL_TOP_DISCLOSURE_HTML : TOSS_TOP_DISCLOSURE_HTML)
          : TOP_DISCLOSURE_HTML;
        lines.splice(1, 0, previewDisclosure);
      }
      kb.push([
        { text: "🔄 새로고침", callback_data: "categories:preview" },
        { text: "‹ 분야 설정", callback_data: "categories:home" },
      ]);
      const payload = {
        chat_id: uid,
        text: lines.join("\n"),
        parse_mode: "HTML",
        disable_web_page_preview: true,
        reply_markup: { inline_keyboard: kb },
      };
      if (data === "categories:preview_new") {
        await tgApi(env, "sendMessage", payload);
      } else {
        try {
          await tgApi(env, "editMessageText", { message_id: msg.message_id, ...payload });
        } catch (err) {
          if (!String(err).includes("message is not modified")) throw err;
        }
      }
      return;
    }
    if (data === "categories:menu" || data === "categories:menu:food") {
      const action = data === "categories:menu:food" ? "open:food" : "menu";
      const menu = await categoryMenu(env.DB,String(uid),action);
      await tgApi(env,"sendMessage",{chat_id:uid,...menu});
    } else {
      const menu = await categoryMenu(env.DB,String(uid),data.slice("categories:".length));
      try { await tgApi(env,"editMessageText",{chat_id:uid,message_id:msg.message_id,...menu}); }
      catch (err) { if (!String(err).includes("message is not modified")) throw err; }
    }
    return;
  }
  if (data.startsWith("honeydemo:")) {
    const screen = dealPreview(data);
    await tgApi(env, "answerCallbackQuery", {callback_query_id:query.id}).catch(() => {});
    if (screen && chat.type === "private" && chat.id === uid && isAdmin(env,uid)) {
      try {
        await tgApi(env, "editMessageText", {chat_id:chat.id,message_id:msg.message_id,...screen});
      } catch (err) {
        if (!String(err).includes("message is not modified")) throw err;
      }
    }
    return;
  }
  const session = await loadSession(env, chat.id);
  const answerCb = (text = "", showAlert = false) =>
    tgApi(env, "answerCallbackQuery", { callback_query_id: query.id, ...(text ? { text } : {}), ...(showAlert ? { show_alert: true } : {}) }).catch(() => {});

  try {
    if (data.startsWith("publish:")) {
      await answerCb("수동 게시 버튼은 종료됐습니다.", true);
      return;
    }

    if (data.startsWith("compare:") || /^pad:[0-9a-f]{8}:/.test(data)) {
      await answerCb();
      if (chat.type === "private") {
        clearCompare(session);
        session.mode = "";
        if (!isAdmin(env, chat.id)) await shopperMenu(env, chat.id, session);
        else await showMenu(env, chat.id, session);
      } else if (isAdminUpdate(env, user, chat)) {
        await showMenu(env, chat.id, session);
      }
      await saveSession(env, chat.id, session);
      return;
    }

    if (data.startsWith("alert:")) {
      if (chat.type !== "private") {
        await answerCb();
        return;
      }
      let notice = "";
      let recentMatches = null;
      if (data === "alert:menu") {
        await answerCb();
      } else if (data.startsWith("alert:pick:")) {
        await answerCb();
        const code = data.slice("alert:pick:".length).trim();
        const rows = typeof dbOps?.getLinksByCodes === "function" ? await dbOps.getLinksByCodes(env, [code]) : [];
        await showWatchCard(env, chat, origin, rows?.[0] || null, dbOps, false);
        return;
      } else if (data.startsWith("alert:watchc:")) {
        const parts = data.split(":");
        const code = (parts[2] || "").trim();
        const watchP = Number.parseInt(parts[3] || "0", 10) || 0;
        if (!code || watchP < 1000) {
          await answerCb("상품 구성 정보가 올바르지 않습니다.");
          return;
        }
        const rows = typeof dbOps?.getLinksByCodes === "function" ? await dbOps.getLinksByCodes(env, [code]) : [];
        const linkRow = rows?.[0];
        if (!linkRow) {
          await answerCb("상품 정보를 찾지 못했습니다.");
          return;
        }
        const optKey = String(linkRow.option_key || "").trim();
        const pid = String(linkRow.product_id || "").trim();
        const useOpt = isComparableOptionKey(optKey);
        const alertKw = useOpt ? `opt:${optKey}` : pid ? `pid:${pid}` : "";
        if (!alertKw) {
          await answerCb("추적 가능한 상품 식별자가 없습니다.");
          return;
        }
        const resW = await addAlertMessage(env, origin, uid, alertKw, dbOps, false, watchP);
        await answerCb(resW.ok ? `배송비 포함 ${watchP.toLocaleString("en-US")}원 이하 알림 등록 완료!` : resW.message);
        if (resW.ok) {
          if (typeof dbOps?.bumpWatchMetric === "function") {
            await dbOps.bumpWatchMetric(env, "registered").catch(() => {});
          }
          const specParts = [linkRow.unit_info, linkRow.shipping_label].map((x) => String(x || "").trim()).filter(Boolean);
          const specLine = specParts.length > 0 ? `\n• 구성: ${esc(specParts.join(" · "))}` : "";
          await replyTo(
            env,
            chat.id,
            `📉 <b>${useOpt ? "더 싸지면 알림 등록 완료! (동일 구성)" : "더 싸지면 알림 등록 완료!"}</b>\n` +
              `• 상품: <b>${esc(String(linkRow.title || "상품"))}</b>${specLine}\n` +
              `• 배송비 포함 <b>${watchP.toLocaleString("en-US")}원 이하</b>로 내려가면 DM으로 바로 알려드릴게요.\n` +
              `• 관리 및 삭제는 아래 <b>📋 내 알림 관리</b> 버튼에서 할 수 있어요.`,
            {
              parse_mode: "HTML",
              reply_markup: { inline_keyboard: [[{ text: "📋 내 알림 관리", callback_data: "alert:menu" }]] },
            }
          );
        }
        return;
      } else if (data.startsWith("alert:watch:")) {
        const parts = data.split(":");
        const pid = (parts[2] || "").trim();
        const watchP = Number.parseInt(parts[3] || "0", 10) || 0;
        if (!pid || watchP < 1000) {
          await answerCb("상품 추적 정보가 올바르지 않습니다.");
          return;
        }
        const resW = await addAlertMessage(env, origin, uid, `pid:${pid}`, dbOps, false, watchP);
        await answerCb(resW.ok ? `${watchP.toLocaleString("en-US")}원 이하 하락 알림 등록 완료!` : resW.message);
        if (resW.ok) {
          if (typeof dbOps?.bumpWatchMetric === "function") {
            await dbOps.bumpWatchMetric(env, "registered").catch(() => {});
          }
          await replyTo(
            env,
            chat.id,
            `📉 <b>더 싸지면 알림 등록 완료!</b>\n` +
              `• 상품코드 <code>#${esc(pid)}</code> 이(가) <b>${watchP.toLocaleString("en-US")}원 이하</b>로 내려가면 DM으로 바로 알려드릴게요.\n` +
              `• 관리 및 삭제는 아래 <b>📋 내 알림 관리</b> 버튼에서 할 수 있어요.`,
            {
              parse_mode: "HTML",
              reply_markup: { inline_keyboard: [[{ text: "📋 내 알림 관리", callback_data: "alert:menu" }]] },
            }
          );
        }
        return;
      } else if (data.startsWith("alert:muteid:") || data.startsWith("alert:mute:")) {
        let removed = false;
        let doneMsg = "해당 키워드 알림을 껐어요.";
        if (data.startsWith("alert:muteid:")) {
          const rid = Number.parseInt(data.slice("alert:muteid:".length), 10) || 0;
          if (rid > 0) removed = await dbOps.deleteUserAlert(env, String(uid), { alertId: rid });
        } else {
          const kw = data.slice("alert:mute:".length);
          removed = await dbOps.deleteUserAlert(env, String(uid), { keyword: kw });
          doneMsg = `'${kw}' 키워드 알림을 껐어요.`;
        }
        await answerCb(removed ? doneMsg : "이미 삭제되었거나 찾지 못했어요.");
        if (removed) {
          await replyTo(env, chat.id, `🔕 ${doneMsg}\n아래 버튼에서 알림을 다시 관리할 수 있어요.`, {
            reply_markup: { inline_keyboard: [[{ text: "📋 알림 관리 열기", callback_data: "alert:menu" }]] },
          });
        }
        return;
      } else if (data === "alert:recent") {
        await answerCb();
        const matches = await dbOps.findUserRecentMatches(env, origin, String(uid), 14, 5);
        const text = matches.length
          ? formatRecentMatchesBlock(matches, "🔍 <b>최근 14일 내 키워드 매칭 핫딜</b>").join("\n").trim()
          : "🔍 최근 14일간 내 키워드와 매칭된 채널 핫딜이 아직 없어요.";
        const markup = { inline_keyboard: [[{ text: "⬅️ 키워드 관리", callback_data: "alert:menu" }]] };
        if (msg && !msg.photo) {
          try {
            await tgApi(env, "editMessageText", {
              chat_id: chat.id,
              message_id: msg.message_id,
              text,
              reply_markup: markup,
              parse_mode: "HTML",
              disable_web_page_preview: true,
            });
            return;
          } catch {}
        }
        await replyTo(env, chat.id, text, { reply_markup: markup, parse_mode: "HTML", disable_web_page_preview: true });
        return;
      } else if (data === "alert:stats") {
        if (!isAdmin(env, uid)) {
          await answerCb("관리자 전용 메뉴입니다.", true);
          return;
        }
        await answerCb();
        await userDmStatsCmd(env, chat, user, dbOps, { tab: "kw", editMessageObj: msg });
        return;
      } else if (data === "alert:toggle_pause") {
        await answerCb();
        const { prefs } = await dbOps.listUserAlerts(env, String(uid));
        const nextPaused = Number(prefs.paused || 0) !== 1;
        await dbOps.updateUserAlertPrefs(env, String(uid), { paused: nextPaused });
        notice = nextPaused ? "키워드 알림을 일시정지했어요." : "키워드 알림 수신을 재개했어요.";
      } else if (data === "alert:toggle_quiet") {
        await answerCb();
        const { prefs } = await dbOps.listUserAlerts(env, String(uid));
        const nextQuiet = Number(prefs.quiet_night ?? 1) !== 1;
        await dbOps.updateUserAlertPrefs(env, String(uid), { quiet_night: nextQuiet });
        notice = nextQuiet ? "야간 무음(23~08시)을 켰어요." : "야간 무음(23~08시)을 껐어요.";
      } else if (data.startsWith("alert:add:")) {
        await answerCb();
        const resAdd = await addAlertMessage(env, origin, uid, data.slice("alert:add:".length), dbOps);
        notice = resAdd.message || "";
        recentMatches = resAdd.recent_matches?.length ? resAdd.recent_matches : null;
      } else if (data.startsWith("alert:delid:")) {
        await answerCb();
        const rid = Number.parseInt(data.slice("alert:delid:".length), 10) || 0;
        const removed = rid > 0 ? await dbOps.deleteUserAlert(env, String(uid), { alertId: rid }) : false;
        notice = removed ? "키워드 알림을 삭제했어요." : "삭제하지 못했습니다.";
      } else if (data.startsWith("alert:del:")) {
        await answerCb();
        const kw = data.slice("alert:del:".length);
        const removed = await dbOps.deleteUserAlert(env, String(uid), { keyword: kw });
        notice = removed ? `'${kw}' 알림을 삭제했어요.` : "삭제하지 못했습니다.";
      } else if (data === "alert:clear") {
        await answerCb();
        const removed = await dbOps.deleteUserAlert(env, String(uid), { removeAll: true });
        notice = removed ? "등록된 키워드를 모두 삭제했어요." : "전체 삭제에 실패했습니다.";
      } else {
        await answerCb();
      }
      await alertMenu(env, chat, uid, session, dbOps, { notice, recentMatches, editMessageObj: msg });
      await saveSession(env, chat.id, session);
      return;
    }

    if (data.startsWith("ustats:")) {
      await answerCb();
      if (!isAdminUpdate(env, user, chat)) return;
      const parts = data.split(":");
      const isOpenNew = parts[1] === "open";
      const rawTab = isOpenNew || parts[1] === "refresh" ? parts[2] : parts[1];
      await userDmStatsCmd(env, chat, user, dbOps, {
        tab: rawTab || "cat",
        editMessageObj: isOpenNew ? null : msg,
        session,
      });
      if (isOpenNew) await saveSession(env, chat.id, session);
      return;
    }

    if (data.startsWith("analyzer:")) {
      await answerCb();
      if (!isAdminUpdate(env, user, chat)) return;
      const parts = data.split(":");
      const isOpenNew = parts[1] === "open";
      const rawTab = isOpenNew || parts[1] === "refresh" ? parts[2] : parts[1];
      await analyzerCmd(env, chat, user, dbOps, {
        tab: rawTab || "summary",
        editMessageObj: isOpenNew ? null : msg,
        session,
      });
      if (isOpenNew) await saveSession(env, chat.id, session);
      return;
    }

    if (data.startsWith("sources:")) {
      await answerCb();
      if (!isAdminUpdate(env, user, chat)) return;
      const parts = data.split(":");
      const isOpenNew = parts[1] === "open";
      const rawDays = isOpenNew || parts[1] === "refresh" ? parts[2] : parts[1];
      const days = Number.parseInt(String(rawDays || "1"), 10) || 1;
      await sourcesStatusCmd(env, chat, user, dbOps, {
        days,
        editMessageObj: isOpenNew ? null : msg,
        session,
      });
      if (isOpenNew) await saveSession(env, chat.id, session);
      return;
    }

    if (data.startsWith("topitems:")) {
      await answerCb();
      if (!isAdminUpdate(env, user, chat)) return;
      const parts = data.split(":");
      const isOpenNew = parts[1] === "open";
      const rawDays = isOpenNew || parts[1] === "refresh" ? parts[2] : parts[1];
      const days = Number.parseInt(String(rawDays || "7"), 10) >= 15 ? 30 : 7;
      await topItemsCmd(env, chat, user, dbOps, {
        days,
        editMessageObj: isOpenNew ? null : msg,
        session,
      });
      if (isOpenNew) await saveSession(env, chat.id, session);
      return;
    }

    if (data.startsWith("menu:")) {
      await answerCb();
      if (!isAdminUpdate(env, user, chat)) return;
      const action = data.slice("menu:".length);
      if (chat.type === "private") clearCompare(session);
      session.mode = "";
      if (action === "search") {
        await searchMenu(env, chat.id, session, { chat, user });
      } else if (action.startsWith("find:") && SEARCH_PRESETS.includes(action.slice(5))) {
        await searchCmd(env, chat, user, action.slice(5), session);
      } else if (action === "flyers") {
        await flyerStatus(env, chat.id, user, chat, session, dbOps);
      } else if (action === "ops" || action === "clicks") {
        await opsStatusCmd(env, chat, user, dbOps, session);
      } else if (action === "report" || action === "weekly") {
        await reportCmd(env, chat, user, origin, dbOps, action === "weekly", session);
      } else {
        await showMenu(env, chat.id, session);
      }
      await saveSession(env, chat.id, session);
      return;
    }

    await answerCb();
  } catch (err) {
    console.error("callback_error", String(err));
  }
}

async function handleMessage(msg, env, origin, dbOps) {
  const chat = msg.chat;
  const user = msg.from;
  const uid = user?.id || 0;
  const rawText = String(msg.text || "").trim();
  if (!chat || !rawText) return;

  if (rawText === "/start guidepreview" || rawText === "/guidepreview") {
    if (chat.type === "private" && chat.id === uid && isAdmin(env,uid))
      await tgApi(env,"sendMessage",{chat_id:uid,...guideWelcome()});
    return;
  }
  if (rawText === "/start today_coupang" || rawText === "/coupang" || rawText === "/start today_toss" || rawText === "/toss") {
    if (chat.type === "private" && chat.id === uid) {
      const mall = rawText.includes("toss") ? "toss" : "coupang";
      await sendTodayMallDigest(env, uid, mall);
      const sess = await loadSession(env, chat.id);
      if (!isAdmin(env, chat.id)) {
        const prevVer = Number(sess.shopper_kb_ver || 0);
        await ensureShopperKeyboard(env, chat.id, sess);
        if (Number(sess.shopper_kb_ver || 0) !== prevVer) await saveSession(env, chat.id, sess);
      }
    }
    return;
  }
  if (rawText === "/categories" || rawText === "/start categories" || rawText === "/start dealpreview") {
    if (chat.type === "private" && chat.id === uid) {
      await tgApi(env,"sendMessage",{chat_id:uid,...await categoryMenu(env.DB,String(uid))});
      const sess = await loadSession(env, chat.id);
      if (!isAdmin(env, chat.id)) {
        const prevVer = Number(sess.shopper_kb_ver || 0);
        await ensureShopperKeyboard(env, chat.id, sess);
        if (Number(sess.shopper_kb_ver || 0) !== prevVer) await saveSession(env, chat.id, sess);
      }
    }
    return;
  }
  if (rawText === "/dealpreview") {
    if (chat.type === "private" && chat.id === uid && isAdmin(env,uid)) {
      await tgApi(env,"sendMessage",{chat_id:chat.id,...dealPreview(firstDealPreview)});
    }
    return;
  }
  const session = await loadSession(env, chat.id);

  // Slash commands
  if (rawText.startsWith("/")) {
    const firstSpace = rawText.search(/\s/);
    const rawCmd = (firstSpace === -1 ? rawText : rawText.slice(0, firstSpace)).slice(1);
    const cmd = rawCmd.split("@")[0].toLowerCase();
    const argText = firstSpace === -1 ? "" : rawText.slice(firstSpace + 1).trim();
    const args = argText ? argText.split(/\s+/) : [];

    if (cmd === "coupon" || cmd === "쿠폰") {
      if (chat.type !== "private" || !isAdmin(env, uid) || Number(chat.id) !== uid) return;
      const fields = argText.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
      const [title, terms, until, link] = fields;
      const usage = "파트너스의 ‘이벤트/프로모션 링크’에서 행사와 조건을 확인한 뒤 다음 형식으로 입력하세요.\n\n/coupon 행사명\n할인과 적용 조건 (대상·최소금액·한도 등)\n종료일 YYYY-MM-DD\n파트너스에서 복사한 행사 단축 링크";
      if (fields.length !== 4 || title.length > 150 || terms.length > 1200 ||
          !/^https:\/\/(?:link\.coupang\.com\/a\/|coupa\.ng\/)[A-Za-z0-9_-]+$/.test(link)) {
        await replyTo(env, chat.id, usage);
        return;
      }
      const expiry = until.replace(/^종료일\s*/, "");
      const day = new Date(expiry + "T00:00:00Z");
      if (!/^\d{4}-\d{2}-\d{2}$/.test(expiry) || !Number.isFinite(day.getTime()) ||
          day.toISOString().slice(0, 10) !== expiry || expiry.replaceAll("-", "") < formatKstYmd()) {
        await replyTo(env, chat.id, "종료일을 확인해 주세요. 한국 시간 기준 오늘 이후의 유효한 날짜를 YYYY-MM-DD로 입력하세요.");
        return;
      }
      await replyTo(env, chat.id, [
        "🎟️ " + title,
        "📢 이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다.",
        terms, "행사 종료일 · " + expiry, link,
      ].join("\n"), { disable_web_page_preview: true });
      return;
    }

    if (cmd === "start") {
      if (chat.type === "private") {
        session.mode = "";
        if (argText === "alert") {
          await alertMenu(env, chat, uid, session, dbOps);
          await saveSession(env, chat.id, session);
          return;
        }
        if (argText.startsWith("w_") || argText.startsWith("wf_")) {
          const rawCodes = argText.startsWith("wf_") ? argText.slice(3) : argText.slice(2);
          const codes = rawCodes.split("_").filter(Boolean);
          await handleWatchDeepLink(env, chat, origin, codes, dbOps);
          await saveSession(env, chat.id, session);
          return;
        }
        clearCompare(session);
        if (!isAdmin(env, chat.id)) {
          await shopperMenu(env, chat.id, session);
          await saveSession(env, chat.id, session);
          return;
        }
      }
      if (!isAdminUpdate(env, user, chat)) {
        await replyTo(env, chat.id, "🍯 꿀템봇입니다. 개인 대화에서 원하는 분야·품목 버튼으로 맞춤 알림을 받아보세요.");
        return;
      }
      await showMenu(env, chat.id, session);
      await saveSession(env, chat.id, session);
      return;
    }

    if (cmd === "menu" || cmd === "help") {
      if (chat.type === "private") {
        clearCompare(session);
        session.mode = "";
        if (!isAdmin(env, chat.id)) {
          await shopperMenu(env, chat.id, session);
          await saveSession(env, chat.id, session);
          return;
        }
      }
      if (!isAdminUpdate(env, user, chat)) return;
      await showMenu(env, chat.id, session);
      await saveSession(env, chat.id, session);
      return;
    }

    if (cmd === "compare" || cmd === "water" || cmd === "cancel") {
      if (chat.type === "private") {
        clearCompare(session);
        session.mode = "";
        if (!isAdmin(env, chat.id)) await shopperMenu(env, chat.id, session);
        else await showMenu(env, chat.id, session);
        await saveSession(env, chat.id, session);
      }
      return;
    }

    if (cmd === "alert" || cmd === "alerts") {
      await alertMenu(env, chat, uid, session, dbOps);
      await saveSession(env, chat.id, session);
      return;
    }

    if (cmd === "status") {
      await flyerStatus(env, chat.id, user, chat, session, dbOps);
      await saveSession(env, chat.id, session);
      return;
    }

    if (cmd === "search") {
      if (!isAdminUpdate(env, user, chat)) return;
      if (args.length === 0) await searchMenu(env, chat.id, session, { chat, user });
      else await searchCmd(env, chat, user, argText, session);
      await saveSession(env, chat.id, session);
      return;
    }

    if (["ops", "운영", "clicks", "click", "클릭"].includes(cmd)) {
      await opsStatusCmd(env, chat, user, dbOps, session);
      await saveSession(env, chat.id, session);
      return;
    }

    if (["sources", "funnel", "수집", "퍼널"].includes(cmd)) {
      const daysArg = Number.parseInt(String(args[0] || "1"), 10);
      const days = daysArg === 3 || daysArg === 7 ? daysArg : 1;
      await sourcesStatusCmd(env, chat, user, dbOps, { days, session });
      await saveSession(env, chat.id, session);
      return;
    }

    if (cmd === "report" || cmd === "stats") {
      await reportCmd(env, chat, user, origin, dbOps, false, session);
      await saveSession(env, chat.id, session);
      return;
    }
    if (["dmstats", "userstats", "dm", "유저통계", "알림통계", "품목통계"].includes(cmd)) {
      const tabArg = String(args[0] || "cat").trim().toLowerCase();
      await userDmStatsCmd(env, chat, user, dbOps, { tab: tabArg, session });
      await saveSession(env, chat.id, session);
      return;
    }

    if (["top", "top30", "bestsellers", "인기품목", "품목분석"].includes(cmd)) {
      const days = cmd === "top30" || String(args[0] || "").trim() === "30" ? 30 : 7;
      await topItemsCmd(env, chat, user, dbOps, { days, session });
      await saveSession(env, chat.id, session);
      return;
    }

    if (cmd === "통계") {
      await reportCmd(env, chat, user, origin, dbOps, false, session);
      await saveSession(env, chat.id, session);
      return;
    }
    if (cmd === "알림") {
      await alertMenu(env, chat, uid, session, dbOps);
      await saveSession(env, chat.id, session);
      return;
    }
  }

  // Plain text handling
  const remoteBtns = new Set([
    "📡 운영 현황",
    "📉 종합 분석",
    "🔎 수집 현황",
    "📈 유저·DM 통계",
    "🔥 인기 품목",
    "📰 전단지 현황",
    "⚡ 실시간 클릭",
    "📊 리포트",
    "🔍 검색",
    "🔔 키워드 알림",
  ]);
  const isRemoteBtn = isAdmin(env, uid) && remoteBtns.has(rawText);

  if (chat.type === "private") {
    if (["🔥 오늘 쿠팡 핫딜", "오늘 쿠팡 핫딜"].includes(rawText) && chat.id === uid) {
      await sendTodayMallDigest(env, uid, "coupang");
      return;
    }
    if (["💙 오늘 토스 핫딜", "오늘 토스 핫딜"].includes(rawText) && chat.id === uid) {
      await sendTodayMallDigest(env, uid, "toss");
      return;
    }
    if (["🔔 분야·품목 알림", "분야·품목 알림", "분야 알림"].includes(rawText) && chat.id === uid) {
      await tgApi(env, "sendMessage", { chat_id: uid, ...await categoryMenu(env.DB, String(uid)) });
      return;
    }
    if (["🔎 키워드 알림", "🏷️ 특정 상품 알림", "특정 상품 알림", "🔔 키워드 알림", "키워드 알림", "/알림", "알림"].includes(rawText)) {
      await alertMenu(env, chat, uid, session, dbOps);
      await saveSession(env, chat.id, session);
      return;
    }
    if (rawText === "🏠 메뉴") {
      clearCompare(session);
      session.mode = "";
      if (!isAdmin(env, chat.id)) await shopperMenu(env, chat.id, session);
      else await showMenu(env, chat.id, session);
      await saveSession(env, chat.id, session);
      return;
    }
    if (isRemoteBtn) {
      clearCompare(session);
      session.mode = "";
    }
    if (session.has_compare_session) {
      clearCompare(session);
      await saveSession(env, chat.id, session);
    }
    const mUnsub = /^(.+?)\s*(?:알림\s*(?:해제|삭제|취소|끄기)|알림해제|알림삭제|알림끄기)$/.exec(rawText);
    if (mUnsub && !isRemoteBtn && !rawText.includes("://")) {
      const targetKw = mUnsub[1].trim();
      const delRes = targetKw ? await dbOps.deleteUserAlert(env, String(uid), { keyword: targetKw }) : null;
      const removed = Boolean(
        typeof delRes === "boolean" ? delRes : delRes?.ok && Number(delRes?.deleted ?? 1) > 0
      );
      const chBtn = channelButtons(env).slice(0, 1);
      await replyTo(
        env,
        chat.id,
        removed
          ? `✅ '<code>${esc(targetKw)}</code>' 알림을 해제했어요.`
          : `ℹ️ 등록된 '<code>${esc(targetKw)}</code>' 알림을 찾지 못했어요.`,
        {
          parse_mode: "HTML",
          reply_markup: { inline_keyboard: [[{ text: "📋 내 알림 관리", callback_data: "alert:menu" }, ...chBtn]] },
        }
      );
      session.mode = "alert_wait";
      await saveSession(env, chat.id, session);
      return;
    }
    if ((session.mode === "alert_wait" || (!isAdmin(env, uid) && !isRemoteBtn)) && !isRemoteBtn && !rawText.includes("://")) {
      const kws = splitAlertInputs(rawText);
      if (kws.length > 0) {
        const results = [];
        const collectedRecent = [];
        const seenCodes = new Set();
        for (const kw of kws) {
          const resAdd = await addAlertMessage(env, origin, uid, kw, dbOps);
          results.push(resAdd);
          for (const rm of resAdd.recent_matches || []) {
            const code = String(rm.code || "");
            if (code && !seenCodes.has(code)) {
              seenCodes.add(code);
              collectedRecent.push(rm);
            }
          }
        }
        if (!isAdmin(env, uid)) {
          const lines = [];
          const hasOk = results.some((r) => r.ok);
          if (hasOk) lines.push("✅ <b>알림 등록 완료</b>");
          for (const r of results) {
            if (!r.ok) {
              lines.push(`⚠️ ${esc(r.message || "키워드를 확인해 주세요. 예) 삼다수 9천원 이하")}`);
              continue;
            }
            const condParts = [];
            const mp = Number(r.max_price || 0);
            const md = Number(r.min_discount || 0);
            const ex = sanitizeExcludeTermsList(r.exclude_terms || "");
            if (mp > 0) condParts.push(`배송비 포함 ${mp.toLocaleString("en-US")}원 이하`);
            if (md > 0) condParts.push(`${md}% 이상 할인`);
            if (ex.length > 0) condParts.push(`제외: ${ex.join(", ")}`);
            const condSuffix = condParts.length > 0 ? ` · <b>${esc(condParts.join(" · "))}</b>` : "";
            const bodyPhrase = condSuffix ? `${condSuffix}로 등록했어요.` : " 알림을 등록했어요.";
            const stateNote = r.already_exists && !r.updated ? " (이미 등록됨)" : "";
            lines.push(`• <code>${esc(String(r.keyword || ""))}</code>${bodyPhrase}${stateNote}`);
          }
          if (collectedRecent.length > 0) {
            lines.push(...formatRecentMatchesBlock(collectedRecent.slice(0, 3)));
          }
          const chBtn = channelButtons(env).slice(0, 1);
          await replyTo(env, chat.id, lines.join("\n"), {
            parse_mode: "HTML",
            disable_web_page_preview: true,
            reply_markup: { inline_keyboard: [[{ text: "📋 내 알림 관리", callback_data: "alert:menu" }, ...chBtn]] },
          });
          session.mode = "alert_wait";
          await saveSession(env, chat.id, session);
          return;
        }
        await alertMenu(env, chat, uid, session, dbOps, {
          notice: results.map((r) => r.message || "").filter(Boolean).join(" / "),
          recentMatches: collectedRecent.slice(0, 3),
        });
        await saveSession(env, chat.id, session);
        return;
      }
    }
    if (!isAdmin(env, uid) && extractCoupangUrlFromText(rawText)) {
      const diag = await diagnoseCoupangUrl(env, rawText, globalThis.fetch, dbOps);
      if (diag) {
        await replyTo(env, chat.id, diag.text, {
          parse_mode: "HTML",
          disable_web_page_preview: true,
          reply_markup: diag.reply_markup,
        });
        return;
      }
    }
    if (!isAdmin(env, uid)) {
      await shopperMenu(env, chat.id, session);
      await saveSession(env, chat.id, session);
      return;
    }
  }

  if (!isAdminUpdate(env, user, chat)) {
    await replyTo(env, chat.id, `안녕하세요! 오늘의 핫 꿀템 알리미입니다. 🍯\n(사용자 ID: <code>${uid}</code>)`, { parse_mode: "HTML" });
    return;
  }

  if (rawText === "📰 전단지 현황") {
    session.mode = "";
    await flyerStatus(env, chat.id, user, chat, session, dbOps);
    await saveSession(env, chat.id, session);
    return;
  }
  if (["📡 운영 현황", "운영 현황", "⚡ 실시간 클릭", "실시간 클릭", "클릭", "/클릭"].includes(rawText)) {
    session.mode = "";
    await opsStatusCmd(env, chat, user, dbOps, session);
    await saveSession(env, chat.id, session);
    return;
  }
  if (["📉 종합 분석", "종합 분석", "분석기", "/분석"].includes(rawText)) {
    session.mode = "";
    await analyzerCmd(env, chat, user, dbOps, { tab: "summary", session });
    await saveSession(env, chat.id, session);
    return;
  }
  if (["🔎 수집 현황", "수집 현황", "수집", "/수집"].includes(rawText)) {
    session.mode = "";
    await sourcesStatusCmd(env, chat, user, dbOps, { days: 1, session });
    await saveSession(env, chat.id, session);
    return;
  }
  if (["📈 유저·DM 통계", "유저·DM 통계", "유저통계", "알림통계", "품목통계", "/유저통계", "/알림통계"].includes(rawText)) {
    session.mode = "";
    await userDmStatsCmd(env, chat, user, dbOps, { tab: "cat", session });
    await saveSession(env, chat.id, session);
    return;
  }
  if (["🔍 검색", "검색"].includes(rawText)) {
    await searchMenu(env, chat.id, session, { chat, user });
    await saveSession(env, chat.id, session);
    return;
  }
  if (["📊 리포트", "리포트", "통계", "/통계"].includes(rawText)) {
    session.mode = "";
    await reportCmd(env, chat, user, origin, dbOps, false, session);
    await saveSession(env, chat.id, session);
    return;
  }
  if (["🔥 인기 품목", "인기 품목", "잘나가는품목", "인기상품", "/인기품목"].includes(rawText)) {
    session.mode = "";
    await topItemsCmd(env, chat, user, dbOps, { days: 7, session });
    await saveSession(env, chat.id, session);
    return;
  }
  if (["🏠 메뉴", "메뉴"].includes(rawText)) {
    await showMenu(env, chat.id, session);
    await saveSession(env, chat.id, session);
    return;
  }

  if (session.mode === "search_wait") {
    session.mode = "";
    await searchCmd(env, chat, user, rawText, session);
    await saveSession(env, chat.id, session);
    return;
  }

  const urls = rawText.match(/https?:\/\/[^\s]+coupang\.com\/[^\s]+/g);
  if (!urls || urls.length === 0) {
    await showMenu(env, chat.id, session);
    await saveSession(env, chat.id, session);
    return;
  }

  session.mode = "";
  await saveSession(env, chat.id, session);
  const targetUrl = urls[0];
  const customNote = rawText.replace(targetUrl, "").trim() || null;
  const statusMsg = await replyTo(env, chat.id, "🔗 쿠팡 파트너스 딥링크 생성 중...");
  const sMsgId = statusMsg?.message_id;
  try {
    const res = await createDeeplink(env, [targetUrl], String(env?.COUPANG_SUB_ID || "").trim());
    const data = res?.data || [];
    if (!data.length) {
      if (sMsgId) await tgApi(env, "editMessageText", { chat_id: chat.id, message_id: sMsgId, text: "❌ 딥링크 생성 실패 (응답 데이터 없음)" });
      return;
    }
    const deeplink = data[0].shortenUrl || data[0].landingUrl;
    const noteStr = customNote ? `\n📦 <b>입력된 수량/메모</b>: <code>${esc(customNote)}</code>` : "";
    const previewText = `✅ <b>파트너스 딥링크 변환 완료!</b>\n\n🔗 <b>단축 딥링크</b>: ${esc(deeplink)}${noteStr}`;
    const markup = { inline_keyboard: [[{ text: "👉 링크 열기", url: deeplink }]] };
    if (sMsgId) {
      await tgApi(env, "editMessageText", { chat_id: chat.id, message_id: sMsgId, text: previewText, reply_markup: markup, parse_mode: "HTML" });
    } else {
      await replyTo(env, chat.id, previewText, { reply_markup: markup, parse_mode: "HTML" });
    }
    await reopenAdminKeyboard(env, chat, user, session);
    await saveSession(env, chat.id, session);
  } catch (err) {
    if (sMsgId) await tgApi(env, "editMessageText", { chat_id: chat.id, message_id: sMsgId, text: `❌ 딥링크 생성 중 오류 발생: ${esc(err.message)}` }).catch(() => {});
  }
}

export async function handleTelegramUpdate(update, env, origin, dbOps) {
  if (!update || typeof update !== "object") return;
  if (update.message_reaction_count) {
    if (typeof dbOps?.recordPostReactionCount === "function") {
      await dbOps.recordPostReactionCount(env, update.message_reaction_count);
    }
    return;
  }
  if (update.chat_member) {
    await handleChatMemberUpdate(update.chat_member, env, dbOps);
    return;
  }
  if (update.callback_query) {
    await handleCallbackQuery(update.callback_query, env, origin, dbOps);
    return;
  }
  if (update.message) {
    await handleMessage(update.message, env, origin, dbOps);
  }
}
