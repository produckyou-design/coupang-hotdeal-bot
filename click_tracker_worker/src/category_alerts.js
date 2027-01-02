import { isMeasuredBasis, formatPriceConditionLabel, parsePriceConditionFromCaption } from "./price_basis.js";
import {broadFields,topics,topicFor,resolveItemTopics} from "./deal_topics.js";

const KST_OFFSET_MS = 9 * 3600 * 1000;
const FOOD_DIGEST_HOURS_KST = [8, 12, 19];
export const FOOD_DIGEST_MAX_ITEMS = 4;
export const FOOD_FLYER_GRACE_MS = 25 * 60 * 1000;
const DELIVERY_LOOKBACK_MS = 86400000;

export function nextFoodDigestAvailableAt(nowMs = Date.now()) {
  const baseMs = Number.isFinite(nowMs) ? nowMs : Date.now();
  const kst = new Date(baseMs + KST_OFFSET_MS);
  const y = kst.getUTCFullYear();
  const m = kst.getUTCMonth();
  const d = kst.getUTCDate();
  const hour = kst.getUTCHours();
  const nextHour = FOOD_DIGEST_HOURS_KST.find((h) => h > hour);
  if (nextHour !== undefined) {
    return Date.UTC(y, m, d, nextHour, 0, 0, 0) - KST_OFFSET_MS;
  }
  return Date.UTC(y, m, d + 1, FOOD_DIGEST_HOURS_KST[0], 0, 0, 0) - KST_OFFSET_MS;
}

function escapeHtml(s) {
  return String(s || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function truncateDigestTitle(title, maxLen = 42) {
  const clean = String(title || "식료품 핫딜").replace(/\s+/g, " ").trim();
  if (clean.length <= maxLen) return clean;
  return clean.slice(0, maxLen - 1).trimEnd() + "…";
}

function isPermanentCoupangImg(rawUrl) {
  return /^https:\/\/(?:[^/]+\.coupangcdn\.com\/|cdn\.dealbago\.com\/coupang\/)/i.test(String(rawUrl || "").trim());
}

export function isExpiredSignedUrl(rawUrl, nowMs = Date.now()) {
  const s = String(rawUrl || "").trim();
  if (!s) return false;
  let expiresRaw = "";
  try {
    const parsed = new URL(s);
    expiresRaw = parsed.searchParams.get("expires") || "";
  } catch {
    const m = /[?&]expires=(\d{10})(?:&|$)/.exec(s);
    expiresRaw = m ? m[1] : "";
  }
  if (!/^\d{10}$/.test(expiresRaw)) return false;
  const expiresSec = Number(expiresRaw);
  const nowSec = Math.floor((Number.isFinite(nowMs) ? nowMs : Date.now()) / 1000);
  return expiresSec <= nowSec + 60;
}

const OFFICIAL_DISCLOSURE = "이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다.";
const TOP_DISCLOSURE_HTML = `<blockquote><b>📢 ${OFFICIAL_DISCLOSURE}</b></blockquote>`;

export function buildFoodDigestMessage(items, { overflowCount = 0, nowMs = Date.now() } = {}) {
  const list = Array.isArray(items) ? items : [];
  const numIcons = ["1️⃣", "2️⃣", "3️⃣", "4️⃣"];
  const lines = [`🍽️ <b>[식료품 핫딜 ${list.length}건 모아보기]</b>`, TOP_DISCLOSURE_HTML, ""];
  let permPhoto = "";
  let fallbackPhoto = "";
  for (let i = 0; i < list.length; i += 1) {
    const item = list[i] || {};
    const shortTitle = truncateDigestTitle(item.title, 34);
    const origPrice = Number(item.orig_price || 0) || 0;
    const salePrice = Number(item.sale_price || 0) || 0;
    const shipFee = Math.max(0, Number(item.shipping_fee || 0) || 0);
    const totalPrice = salePrice > 0 ? salePrice + shipFee : 0;
    const dispPriceText = shipFee > 0 ? `총 ${totalPrice.toLocaleString("en-US")}원` : `${salePrice.toLocaleString("en-US")}원`;
    const discRate = Number(item.discount_rate || 0) || 0;
    const compLabel = String(item.comparison_label || "").trim();
    const condLabel = formatPriceConditionLabel(item.price_condition);
    const shipLabel = String(item.shipping_label || "").trim();
    const unitInfo = String(item.unit_info || "").trim();
    const imgUrl = String(item.img_url || "").trim();
    const deeplink = String(item.deeplink || "").trim();
    const itemIsToss = String(item.mall || "").toLowerCase() === "toss"
      || String(item.source || "").toLowerCase().startsWith("toss_")
      || deeplink.includes("toss.shopping");
    if (!itemIsToss) {
      if (!permPhoto && isPermanentCoupangImg(imgUrl)) {
        permPhoto = imgUrl;
      } else if (!fallbackPhoto && imgUrl.startsWith("https://") && !isExpiredSignedUrl(imgUrl, nowMs)) {
        fallbackPhoto = imgUrl;
      }
    }

    const icon = numIcons[i] || `${i + 1}.`;
    const hasMeasured = isMeasuredBasis(compLabel);
    const fireEmoji = hasMeasured && discRate >= 50 ? "🚨" : (hasMeasured ? "🔥" : "🏷️");
    let pricePart = "";
    if (hasMeasured && discRate > 0 && origPrice > totalPrice && salePrice > 0) {
      pricePart = `${fireEmoji}<b>${escapeHtml(compLabel)} ${discRate}%↓</b> <s>${origPrice.toLocaleString("en-US")}원</s> → <b>${dispPriceText}</b>`;
    } else if (hasMeasured && discRate > 0 && salePrice > 0) {
      pricePart = `${fireEmoji}<b>${escapeHtml(compLabel)} ${discRate}%↓</b> · <b>${dispPriceText}</b>`;
    } else if (!hasMeasured && origPrice > totalPrice && salePrice > 0) {
      if (discRate >= 50) {
        pricePart = `🏷️<b>표기정가 대비</b> <s>${origPrice.toLocaleString("en-US")}원</s> → <b>${dispPriceText}</b>`;
      } else if (discRate > 0) {
        pricePart = `🏷️<b>정가대비 ${discRate}%↓</b> <s>${origPrice.toLocaleString("en-US")}원</s> → <b>${dispPriceText}</b>`;
      } else {
        pricePart = `<b>${dispPriceText}</b>`;
      }
    } else if (salePrice > 0) {
      pricePart = `<b>${dispPriceText}</b>`;
    }

    const metaParts = [];
    if (pricePart) metaParts.push(pricePart);
    if (condLabel) metaParts.push(escapeHtml(condLabel));
    if (unitInfo) metaParts.push(escapeHtml(unitInfo));
    if (shipLabel) metaParts.push(escapeHtml(shipLabel));

    if (deeplink) {
      lines.push(`<b>${icon} <a href="${escapeHtml(deeplink)}">${escapeHtml(shortTitle)}</a></b>`);
    } else {
      lines.push(`<b>${icon} ${escapeHtml(shortTitle)}</b>`);
    }
    if (metaParts.length > 0) lines.push(`   ${metaParts.join(" · ")}`);
    if (deeplink) lines.push(`   👉 <a href="${escapeHtml(deeplink)}">쿠팡에서 바로 보기 ↗</a>`);
    lines.push("");
  }
  if (overflowCount > 0) {
    lines.push(`<i>외 ${overflowCount}건은 @HOTpang911 채널에서 확인하세요.</i>`);
  }

  const leadPhoto = permPhoto || fallbackPhoto;
  let text = lines.join("\n");
  const plainLen = text.replace(/<[^>]+>/g, "").length;
  if (leadPhoto && (plainLen > 960 || text.length > 1800)) {
    // Telegram sendPhoto caption 한도(1,024자) 안전 여유 유지
    text = text.replace(/\n   👉 <a href="[^"]*">쿠팡에서 바로 보기 ↗<\/a>/g, "");
  }

  return {
    text,
    ...(leadPhoto ? { photo: leadPhoto } : {}),
    parse_mode: "HTML",
    link_preview_options: { is_disabled: true },
    reply_markup: {
      inline_keyboard: [[
        { text: "🔔 세부 품목만 받기", callback_data: "categories:menu:food" },
        { text: "📢 채널 보기", url: "https://t.me/HOTpang911" },
      ]],
    },
  };
}

const fields = new Map([
  ["it","가전·IT"], ["food","식료품"], ["clothes","의류"],
  ["living","생활용품"], ["pet","반려동물"],
  ...[...broadFields].map(([key,[label]])=>[key,label]),
]);
export {fields as categoryLabels};

export async function categoryMenu(db, chatId, action = "") {
  const fromHome = action.startsWith("main:");
  const [key, value] = (fromHome ? action.slice(5) : action).split(":");
  const category = key === "open" ? value : key;
  const [parent] = (category || "").split(".");
  const children = topics[parent] || [];
  const valid = fields.has(parent) && (category === parent || children.some(([id])=>category === parent+"."+id));
  if (valid && key !== "open" && value === "1") {
    const remove = category === parent ? parent+".%" : parent;
    await db.batch([
      db.prepare("DELETE FROM category_subscriptions WHERE chat_id=? AND category LIKE ?").bind(chatId,remove),
      db.prepare("DELETE FROM category_deliveries WHERE chat_id=? AND category LIKE ? AND state='ready'").bind(chatId,remove),
      db.prepare("INSERT OR IGNORE INTO category_subscriptions VALUES (?, ?, ?)").bind(chatId,category,new Date().toISOString()),
    ]);
  } else if (valid && key !== "open" && value === "0") {
    await db.batch([
      db.prepare("DELETE FROM category_subscriptions WHERE chat_id=? AND category=?").bind(chatId,category),
      db.prepare("DELETE FROM category_deliveries WHERE chat_id=? AND category=? AND state='ready'").bind(chatId,category),
    ]);
  }
  const {results} = await db.prepare("SELECT category FROM category_subscriptions WHERE chat_id=?").bind(chatId).all();
  const selected = new Set(results.map(row => row.category));
  const rows = [];
  const grid = (buttons, columns=2) => {
    for (let i=0;i<buttons.length;i+=columns) rows.push(buttons.slice(i,i+columns));
  };
  const toggle = (id,name) => ({text:(selected.has(id) ? "✅ " : "▫️ ")+name,
    callback_data:"categories:"+id+":"+(selected.has(id) ? "0" : "1")});
  if (key==="detail") {
    grid([...fields].filter(([id])=>Object.hasOwn(topics,id)).map(([id,text])=>({text,callback_data:"categories:open:"+id})));
    rows.push([{text:"‹ 전체 분야",callback_data:"categories:home"}]);
    return {text:"어느 분야의 세부 품목을 고를까요?",reply_markup:{inline_keyboard:rows}};
  }
  if (valid && !fromHome && children.length) {
    rows.push([toggle(parent,fields.get(parent)+" 전체")]);
    grid(children.map(([id,name])=>toggle(parent+"."+id,name)));
    rows.push([{text:"‹ 다른 분야",callback_data:"categories:home"}]);
    const hint = selected.has(parent) ? "지금은 이 분야 전체를 받아요. 아래 품목을 누르면 그 품목만 받도록 바뀌어요."
      : "받을 품목을 체크하세요. 여러 개를 고를 수 있고, 다시 누르면 해제돼요.";
    return {text:"🔔 "+fields.get(parent)+" 알림\n\n"+hint,reply_markup:{inline_keyboard:rows}};
  }
  grid([...fields].map(([id,name])=>{
    const count = (topics[id] || []).filter(([sub])=>selected.has(id+"."+sub)).length;
    if (count) return {text:"✅ "+name+" · "+count+"개",callback_data:"categories:open:"+id};
    return {text:(selected.has(id) ? "✅ " : "")+name,callback_data:"categories:main:"+id+":"+(selected.has(id) ? "0" : "1")};
  }),3);
  rows.push([
    {text:"세부 품목 설정",callback_data:"categories:detail"},
    {text:"🔎 키워드 알림",callback_data:"alert:menu"},
  ]);
  if (selected.size > 0) {
    rows.push([{text:"📦 선택한 분야 지금 핫딜 보기",callback_data:"categories:preview"}]);
  }
  const formatSelectedLabel = (code) => {
    const [p, c] = String(code || "").split(".");
    const pLabel = fields.get(p) || p;
    if (!c) return pLabel;
    const hit = (topics[p] || []).find(([id]) => id === c);
    return hit ? `${pLabel}·${hit[1]}` : `${pLabel}·${c}`;
  };
  const selectedLabels = [...selected].map(formatSelectedLabel);
  const selectedSummaryLine = selectedLabels.length > 0
    ? `\n📌 켜진 알림: ${selectedLabels.slice(0, 6).join(", ")}${selectedLabels.length > 6 ? ` 외 ${selectedLabels.length - 6}개` : ""}`
    : "";
  const digestNote = selected.has("food")
    ? "\n🍽️ 식료품 전체는 알림 폭탄 방지를 위해 하루 3번(08·12·19시) 모아 보내드려요. (세부 품목은 즉시 발송)"
    : "";
  const summary = selected.size
    ? "✅ 현재 "+selected.size+"개 알림 켜짐 (자동 저장됨)"+selectedSummaryLine+"\n채널 알림을 꺼두셔도 체크한 품목 핫딜만 여기로 바로 알려드려요. (밤 11시~오전 8시 무음)"+digestNote+"\n\n다시 누르면 꺼져요."
    : "채널 알림은 꺼두셔도 됩니다.\n체크한 분야 핫딜이 뜰 때만 여기로 바로 알려드려요. (밤 11시~오전 8시 무음)\n\n" +
      "👇 아래에서 관심 분야를 눌러 바로 저장하세요. (세부 품목은 맨 아래 버튼)\n\n" +
      "🛡️ 공식 봇(@coupang_deal_hub_bot) 외 사칭 주의 · 금전·개인정보를 요구하지 않아요.";
  const heading = selected.size ? "🔔 어떤 분야의 핫딜을 받을까요?" : "🔔 자주 사는 3가지만 10초 만에 골라두세요!";
  return {text:heading+"\n\n"+summary,
    reply_markup:{inline_keyboard:rows}};
}

export function buildCategoryBuyButton(item, postItem) {
  const salePrice = Number(item?.sale_price || postItem?.sale_price || 0);
  const discRate = Number(item?.discount_rate || postItem?.discount_rate || 0);
  const isToss = String(item?.mall || postItem?.mall || "").trim().toLowerCase() === "toss"
    || String(item?.source || postItem?.source || "").trim().toLowerCase().startsWith("toss_")
    || String(item?.deeplink || "").includes("toss.shopping");
  const parts = [];
  if (discRate > 0) parts.push(`${discRate}%↓`);
  if (salePrice > 0) parts.push(`${salePrice.toLocaleString("en-US")}원`);
  const text = isToss
    ? (parts.length > 0 ? `💙 ${parts.join(" ")} 바로 보기 ↗` : "💙 토스에서 바로 보기 ↗")
    : (parts.length > 0 ? `🛒 ${parts.join(" ")} 바로 보기 ↗` : "🛒 쿠팡에서 바로 보기 ↗");
  return {text, style:"success", url:item.deeplink};
}

export function categoryDeliveryStatements(db, post, channel, messageId, postedAt, resolvedTopics = null, opts = {}) {
  const items = post.category_items || [];
  if (!Array.isArray(items) || !items.length) return [];
  const nowMs = Number.isFinite(opts?.nowMs) ? opts.nowMs : Date.now();
  const foodAvailAt = nextFoodDigestAvailableAt(nowMs);
  const msgIdNum = Number(messageId || 0);
  const useCopyBase = msgIdNum > 0 && items.length === 1;
  const result = [];
  for (let i = 0; i < items.length; i += 1) {
    const item = items[i];
    if (!item.deeplink?.startsWith("https://")) continue;
    const postItem = post.items?.find(entry=>entry.deeplink === item.deeplink);
    const title = item.title || postItem?.clean_title;
    const [parent,child] = Array.isArray(resolvedTopics) ? (resolvedTopics[i] || []) : topicFor(item.category,title);
    if (!parent) continue;
    const buttons = {inline_keyboard:[[buildCategoryBuyButton(item, postItem)],
      [{text:"🔔 받는 분야 변경", callback_data:"categories:menu"}]]};
    const isToss = String(item.mall || postItem?.mall || "").trim().toLowerCase() === "toss"
      || String(item.source || postItem?.source || "").trim().toLowerCase().startsWith("toss_")
      || String(item.deeplink || "").includes("toss.shopping");
    const meta = {
      mall: isToss ? "toss" : "coupang",
      deal_id: String(item.deal_id || postItem?.deal_id || "").trim(),
      option_key: String(item.option_key || postItem?.option_key || "").trim(),
      title: String(title || postItem?.clean_title || "").trim(),
      short_title: String(item.short_title || postItem?.short_title || "").trim(),
      product_id: String(item.product_id || postItem?.product_id || "").trim(),
      source: String(item.source || postItem?.source || "").trim(),
      orig_price: Number(item.orig_price || postItem?.orig_price || 0) || 0,
      sale_price: Number(item.sale_price || postItem?.sale_price || 0) || 0,
      discount_rate: Number(item.discount_rate || postItem?.discount_rate || 0) || 0,
      comparison_label: String(item.comparison_label || postItem?.comparison_label || "").trim(),
      price_condition: String(item.price_condition || postItem?.price_condition || "").trim(),
      shipping_label: String(item.shipping_label || postItem?.shipping_label || "").trim(),
      unit_info: String(item.unit_info || postItem?.unit_info || "").trim(),
      img_url: String(item.photo || postItem?.img_url || "").trim(),
      deeplink: item.deeplink,
    };
    const payload = useCopyBase
      ? {method:"copyMessage", args:{from_chat_id:channel,message_id:messageId,reply_markup:buttons}, meta}
      : {method:item.photo ? "sendPhoto" : "sendMessage", args:{...(item.photo ? {photo:item.photo,caption:item.caption} : {text:item.caption}),
          parse_mode:"HTML",reply_markup:buttons}, meta};
    const eventKey = String(item.event_key || "").trim() || (channel + "/" + messageId + "/" + item.deeplink);
    if (msgIdNum > 0) {
      result.push(db.prepare(`INSERT OR IGNORE INTO category_deliveries
        (chat_id,category,event_key,payload,available_at,created_at)
        SELECT chat_id,category,?,?,CASE WHEN category='food' THEN ? ELSE ? END,? FROM category_subscriptions WHERE category IN (?,?) AND since <=
        COALESCE((SELECT posted_at FROM posted_messages WHERE message_id=?),?)`)
        .bind(eventKey,JSON.stringify(payload),foodAvailAt,nowMs,nowMs,parent,child,messageId,postedAt));
    } else {
      result.push(db.prepare(`INSERT OR IGNORE INTO category_deliveries
        (chat_id,category,event_key,payload,available_at,created_at)
        SELECT chat_id,category,?,?,CASE WHEN category='food' THEN ? ELSE ? END,? FROM category_subscriptions WHERE category IN (?,?) AND since <= ?`)
        .bind(eventKey,JSON.stringify(payload),foodAvailAt,nowMs,nowMs,parent,child,postedAt));
    }
  }
  return result;
}

export async function prepareCategoryDeliveryStatements(env, post, channel, messageId, postedAt, opts = {}) {
  const items = post?.category_items || [];
  if (!Array.isArray(items) || !items.length) return [];
  const hasSub = await env.DB.prepare("SELECT 1 FROM category_subscriptions LIMIT 1").first();
  if (!hasSub) return [];
  const normalized = items.map(item => ({
    category: item?.category,
    title: item?.title || post.items?.find(entry=>entry.deeplink === item?.deeplink)?.clean_title || "",
  }));
  const resolved = await resolveItemTopics(env, normalized, opts);
  return categoryDeliveryStatements(env.DB, post, channel, messageId, postedAt, resolved, opts);
}

async function loadRecentPostState(db, nowMs = Date.now()) {
  const state = {
    closedMessageIds: new Set(),
    closedDealIds: new Set(),
    closedDeeplinks: new Set(),
    liveMetaByDealId: new Map(),
    liveMetaByDeeplink: new Map(),
    liveMetaByProductId: new Map(),
  };
  const mergeLive = (map, key, incoming) => {
    if (!key) return;
    const prev = map.get(key);
    if (!prev) {
      map.set(key, {
        option_key: incoming.option_key || "",
        price_condition: incoming.price_condition || "",
        shipping_label: incoming.shipping_label || "",
        unit_info: incoming.unit_info || "",
        img_url: incoming.img_url || "",
      });
      return;
    }
    if (!prev.option_key && incoming.option_key) prev.option_key = incoming.option_key;
    if (!prev.price_condition && incoming.price_condition) prev.price_condition = incoming.price_condition;
    if (!prev.shipping_label && incoming.shipping_label) prev.shipping_label = incoming.shipping_label;
    if (!prev.unit_info && incoming.unit_info) prev.unit_info = incoming.unit_info;
    if (!prev.img_url && incoming.img_url) prev.img_url = incoming.img_url;
  };
  const postsCutoffIso = new Date(nowMs - 48 * 3600 * 1000).toISOString();
  try {
    const res = await db.prepare(
      "SELECT message_id, all_closed, items_json FROM posted_messages WHERE posted_at >= ? ORDER BY posted_at DESC LIMIT 120"
    ).bind(postsCutoffIso).all();
    for (const row of res?.results || []) {
      const mid = Number(row?.message_id || 0);
      const allClosed = Number(row?.all_closed || 0) === 1;
      if (allClosed && mid > 0) state.closedMessageIds.add(mid);
      let items = [];
      try {
        items = JSON.parse(String(row?.items_json || "[]"));
      } catch {
        items = [];
      }
      if (!Array.isArray(items)) continue;
      for (const it of items) {
        if (!it || typeof it !== "object") continue;
        const did = String(it.deal_id || "").trim();
        const pid = String(it.product_id || "").trim();
        const dl = String(it.deeplink || "").trim();
        const quotedPrice = Number(it.quoted_price || 0);
        const origPrice = Number(it.orig_price || 0);
        const priceRestored = quotedPrice >= 1000 && origPrice > 0 && quotedPrice >= origPrice;
        if (it.closed || allClosed || priceRestored) {
          if (did) state.closedDealIds.add(did);
          if (dl) state.closedDeeplinks.add(dl);
        } else {
          const rawImg = String(it.img_url || "").trim();
          const meta = {
            option_key: String(it.option_key || "").trim(),
            price_condition: String(it.price_condition || "").trim(),
            shipping_label: String(it.shipping_label || "").trim(),
            unit_info: String(it.unit_info || "").trim(),
            img_url: isPermanentCoupangImg(rawImg) ? rawImg : "",
          };
          mergeLive(state.liveMetaByDealId, did, meta);
          mergeLive(state.liveMetaByDeeplink, dl, meta);
          mergeLive(state.liveMetaByProductId, pid, meta);
        }
      }
    }
  } catch {
    // Fail-open when posted_messages schema is minimal or unavailable
  }

  const linksCutoffIso = new Date(nowMs - 72 * 3600 * 1000).toISOString();
  try {
    const res = await db.prepare(
      `SELECT deal_id, product_id, target_url,
              COALESCE(option_key, '') AS option_key,
              COALESCE(shipping_label, '') AS shipping_label,
              COALESCE(unit_info, '') AS unit_info
       FROM links
       WHERE created_at >= ? AND COALESCE(source, '') != 'user_watch_diag'
       ORDER BY created_at DESC
       LIMIT 200`
    ).bind(linksCutoffIso).all();
    for (const row of res?.results || []) {
      const did = String(row?.deal_id || "").trim();
      const pid = String(row?.product_id || "").trim();
      const dl = String(row?.target_url || "").trim();
      if ((did && state.closedDealIds.has(did)) || (dl && state.closedDeeplinks.has(dl))) continue;
      const meta = {
        option_key: String(row?.option_key || "").trim(),
        shipping_label: String(row?.shipping_label || "").trim(),
        unit_info: String(row?.unit_info || "").trim(),
        img_url: "",
      };
      mergeLive(state.liveMetaByDealId, did, meta);
      mergeLive(state.liveMetaByDeeplink, dl, meta);
      mergeLive(state.liveMetaByProductId, pid, meta);
    }
  } catch {
    // Fail-open when links table is absent in minimal tests
  }
  return state;
}

function findLiveMetaForDelivery(meta, postState) {
  if (!postState || !meta) return null;
  return (
    (meta.deal_id && postState.liveMetaByDealId.get(meta.deal_id)) ||
    (meta.deeplink && postState.liveMetaByDeeplink.get(meta.deeplink)) ||
    (meta.product_id && postState.liveMetaByProductId.get(meta.product_id)) ||
    null
  );
}

function isDeliveryRowClosed(row, postState) {
  if (!postState || !row) return false;
  let parsed = {};
  try {
    parsed = JSON.parse(row.payload || "{}");
  } catch {
    parsed = {};
  }
  if (parsed?.method === "copyMessage") {
    const mid = Number(parsed?.args?.message_id || 0);
    if (mid > 0 && postState.closedMessageIds.has(mid)) return true;
  }
  const meta = parseDeliveryMeta(row);
  if (meta.deal_id && postState.closedDealIds.has(meta.deal_id)) return true;
  if (meta.deeplink && postState.closedDeeplinks.has(meta.deeplink)) return true;
  return false;
}

function enrichDigestMeta(meta, postState, nowMs = Date.now()) {
  const live = findLiveMetaForDelivery(meta, postState);
  let imgUrl = String(meta.img_url || "").trim();
  if (!imgUrl || isExpiredSignedUrl(imgUrl, nowMs)) {
    imgUrl = live?.img_url || "";
  }
  return {
    ...meta,
    option_key: meta.option_key || live?.option_key || "",
    price_condition: live?.price_condition || meta.price_condition || "",
    shipping_label: live?.shipping_label || meta.shipping_label || "",
    unit_info: meta.unit_info || live?.unit_info || "",
    img_url: imgUrl,
  };
}

function parseDeliveryMeta(row) {
  let parsed = {};
  try {
    parsed = JSON.parse(row.payload || "{}");
  } catch {
    parsed = {};
  }
  const meta = parsed?.meta && typeof parsed.meta === "object" ? parsed.meta : {};
  const args = parsed?.args && typeof parsed.args === "object" ? parsed.args : {};
  const buttons = args?.reply_markup?.inline_keyboard;
  const flatBtns = Array.isArray(buttons) ? buttons.flat() : [];
  const btnUrl = String(
    flatBtns.find((b) => typeof b?.url === "string" && b.url.startsWith("https://"))?.url || ""
  ).trim();
  const rawHtml = String(args.caption || args.text || "");
  const firstLine = String(rawHtml.split(/\r?\n/)[0] || "")
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  const fallbackText = rawHtml.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
  const eventKey = String(row?.event_key || "").trim();
  const eventDealId = eventKey.startsWith("deal:") ? eventKey.slice(5).trim() : "";
  return {
    row_id: row.id,
    deal_id: String(meta.deal_id || eventDealId || "").trim(),
    option_key: String(meta.option_key || "").trim(),
    title: String(meta.title || firstLine || fallbackText || "식료품 핫딜").trim(),
    short_title: String(meta.short_title || "").trim(),
    product_id: String(meta.product_id || "").trim(),
    source: String(meta.source || "").trim(),
    mall: String(meta.mall || (String(meta.source || "").toLowerCase().startsWith("toss_") ? "toss" : "coupang")).trim().toLowerCase(),
    orig_price: Number(meta.orig_price || 0) || 0,
    sale_price: Number(meta.sale_price || 0) || 0,
    discount_rate: Number(meta.discount_rate || 0) || 0,
    comparison_label: String(meta.comparison_label || "").trim(),
    price_condition: String(meta.price_condition || parsePriceConditionFromCaption(rawHtml) || "").trim(),
    shipping_label: String(meta.shipping_label || "").trim(),
    unit_info: String(meta.unit_info || "").trim(),
    img_url: String(meta.img_url || args.photo || "").trim(),
    deeplink: String(meta.deeplink || btnUrl || "").trim(),
    created_at: Number(row.created_at || 0) || 0,
  };
}

function dedupeAndSortDigestMetas(rows) {
  const parsedMetas = rows.map((r) => parseDeliveryMeta(r));
  const dedupMap = new Map();
  for (const m of parsedMetas) {
    const key = m.deeplink || m.title;
    const prev = dedupMap.get(key);
    if (
      !prev ||
      m.discount_rate > prev.discount_rate ||
      (m.discount_rate === prev.discount_rate && m.created_at > prev.created_at)
    ) {
      dedupMap.set(key, m);
    }
  }
  const deduped = Array.from(dedupMap.values());
  deduped.sort((a, b) => (b.discount_rate - a.discount_rate) || (b.created_at - a.created_at) || (a.row_id - b.row_id));
  return deduped;
}

export async function claimReadyFoodDigests(env, nowMs = Date.now(), limitUsers = 10) {
  const db = env.DB;
  const now = Number.isFinite(nowMs) ? nowMs : Date.now();
  const cutoff = now - DELIVERY_LOOKBACK_MS;
  const hour = new Date(now + KST_OFFSET_MS).getUTCHours();
  const isQuietNight = hour >= 23 || hour < 8;
  const safeLimit = Math.max(1, Math.min(25, Number(limitUsers || 10) || 10));

  const { results: foodUsers } = await db.prepare(`SELECT d.chat_id
    FROM category_deliveries d
    JOIN category_subscriptions s ON d.chat_id=s.chat_id AND d.category=s.category
    WHERE d.category='food' AND d.state='ready' AND d.available_at<=? AND d.created_at>=?
      AND COALESCE(json_extract(d.payload, '$.meta.mall'), 'coupang') != 'toss'
    GROUP BY d.chat_id
    HAVING COUNT(*) >= 2
    ORDER BY MIN(d.available_at) ASC, d.chat_id ASC
    LIMIT ?`).bind(now, cutoff, safeLimit).all();

  const postState = await loadRecentPostState(db, now);
  const batches = [];
  for (const u of (foodUsers || [])) {
    const chatId = u.chat_id;
    const { results: claimed } = await db.prepare(`UPDATE category_deliveries SET state='sending', available_at=?
      WHERE id IN (SELECT d.id FROM category_deliveries d JOIN category_subscriptions s
      ON d.chat_id=s.chat_id AND d.category=s.category WHERE d.chat_id=? AND d.category='food'
      AND d.state='ready' AND d.available_at<=? AND d.created_at>=?
      AND COALESCE(json_extract(d.payload, '$.meta.mall'), 'coupang') != 'toss' ORDER BY d.id) RETURNING *`)
      .bind(now, chatId, now, cutoff).all();
    if (!claimed || !claimed.length) continue;

    const current = await db.prepare("SELECT since FROM category_subscriptions WHERE chat_id=? AND category='food'")
      .bind(chatId).first();
    const sinceMs = current ? Date.parse(current.since) : NaN;
    const staleRows = [];
    const validRows = [];
    for (const row of claimed) {
      if (!current || (Number.isFinite(sinceMs) && sinceMs > row.created_at) || isDeliveryRowClosed(row, postState)) {
        staleRows.push(row);
      } else {
        validRows.push(row);
      }
    }
    if (staleRows.length) {
      await db.batch(
        staleRows.map((r) => db.prepare("UPDATE category_deliveries SET state='cancelled' WHERE id=?").bind(r.id))
      );
    }
    if (!validRows.length) continue;

    const deduped = dedupeAndSortDigestMetas(validRows).map((m) => enrichDigestMeta(m, postState, now));
    if (validRows.length === 1 || deduped.length <= 1) {
      // 단건은 기존 단건(copyMessage 전단지) 경로가 바로 처리하도록 복구
      await db.batch(
        validRows.map((r) =>
          db.prepare("UPDATE category_deliveries SET state='ready' WHERE id=?").bind(r.id)
        )
      );
      continue;
    }

    const topItems = deduped.slice(0, FOOD_DIGEST_MAX_ITEMS);
    const overflowCount = Math.max(0, deduped.length - FOOD_DIGEST_MAX_ITEMS);
    batches.push({
      chat_id: chatId,
      row_ids: validRows.map((r) => r.id),
      items: topItems,
      overflow_count: overflowCount,
      is_quiet_night: isQuietNight,
    });
  }
  return { batches };
}

// 한 건의 실제 발송과 그 안에서 노출·생략된 고유 상품을 각각 기록한다.
function foodSuccessStatements(db, rows, now) {
  const unique = dedupeAndSortDigestMetas(rows);
  const states = new Map(unique.map((item, i) => [
    item.row_id, i === 0 ? "food_message" : i < FOOD_DIGEST_MAX_ITEMS ? "food_shown" : "food_omitted",
  ]));
  return rows.map(row => db.prepare(
    "UPDATE category_deliveries SET state=?, available_at=? WHERE id=? AND state='sending'"
  ).bind(states.get(row.id) || "food_duplicate", now, row.id));
}

export async function ackFoodDigestDelivery(
  env,
  { chat_id, row_ids, state, retry_after_sec = 60 } = {},
  nowMs = Date.now()
) {
  const db = env.DB;
  const now = Number.isFinite(nowMs) ? nowMs : Date.now();
  const validStates = new Set(["sent", "ready", "blocked", "failed"]);
  const safeState = validStates.has(String(state || "")) ? String(state) : "failed";
  const cleanIds = Array.from(
    new Set((Array.isArray(row_ids) ? row_ids : []).map((v) => Number(v)).filter((n) => Number.isInteger(n) && n > 0))
  );
  if (!cleanIds.length) return { ok: false, updated: 0 };

  if (!chat_id) return { ok: false, updated: 0 };
  const claimed = await db.prepare(
    `SELECT * FROM category_deliveries WHERE chat_id=? AND category='food' AND state='sending'
     AND id IN (SELECT value FROM json_each(?)) ORDER BY id`
  ).bind(String(chat_id), JSON.stringify(cleanIds)).all();
  const rows = claimed.results || [];
  if (rows.length !== cleanIds.length) return { ok: true, updated: 0 };
  const nextAvail = safeState === "ready" ? now + Math.max(0, Number(retry_after_sec) || 0) * 1000 : now;
  const statements = safeState === "sent" ? foodSuccessStatements(db, rows, now) : rows.map(row => db.prepare(
    "UPDATE category_deliveries SET state=?, available_at=? WHERE id=? AND state='sending'"
  ).bind(safeState, nextAvail, row.id));
  if (safeState === "blocked") {
    statements.push(db.prepare("DELETE FROM category_subscriptions WHERE chat_id=?").bind(String(chat_id)));
  }
  await db.batch(statements);
  return { ok: true, updated: rows.length, state: safeState };
}

async function deliverSingleRow(env, db, telegram, row, now, isQuietNight, postState = null) {
  const current = await db.prepare("SELECT since FROM category_subscriptions WHERE chat_id=? AND category=?")
    .bind(row.chat_id,row.category).first();
  if (!current || Date.parse(current.since) > row.created_at || (postState && isDeliveryRowClosed(row, postState))) {
    await db.prepare("UPDATE category_deliveries SET state='cancelled' WHERE id=?").bind(row.id).run();
    return;
  }
  const {method,args} = JSON.parse(row.payload);
  let actualMethod = method;
  let body = {...args,chat_id:row.chat_id,disable_notification:isQuietNight};
  if (actualMethod === "sendPhoto" && isExpiredSignedUrl(body.photo, now)) {
    const live = findLiveMetaForDelivery(parseDeliveryMeta(row), postState);
    if (live?.img_url) {
      body = {...body, photo: live.img_url};
    } else {
      const {photo, caption, ...rest} = body;
      actualMethod = "sendMessage";
      body = {...rest, text: caption};
    }
  }
  let state = "sent", next = now;
  try {
    await telegram(env,actualMethod,body);
  } catch (err) {
    if (err.status === 429) {
      state = "ready";
      next = now+1000*Math.max(1,err.retryAfter || 60);
    } else if (err.status === 403) {
      await db.prepare("DELETE FROM category_subscriptions WHERE chat_id=?").bind(row.chat_id).run();
      state = "blocked";
    } else if (err.status === 400 && actualMethod === "sendPhoto") {
      const {photo,caption,...rest} = body;
      try { await telegram(env,"sendMessage",{...rest,text:caption}); }
      catch { state = "failed"; }
    } else {
      // 응답 유실 시 실제 발송 여부가 불명확하므로 중복 재발송하지 않는다.
      state = "failed";
    }
  }
  if (state === "sent" && row.category === "food") state = "food_message";
  await db.prepare("UPDATE category_deliveries SET state=?, available_at=? WHERE id=? AND state='sending'")
    .bind(state,next,row.id).run();
}

export async function drainCategoryDeliveries(env, telegram, nowMs = Date.now(), opts = {}) {
  const db = env.DB;
  const now = Number.isFinite(nowMs) ? nowMs : Date.now();
  const cutoff = now - DELIVERY_LOOKBACK_MS;
  const staleSendingCutoff = now - 15 * 60 * 1000;
  const flyerGraceMs = Number.isFinite(opts?.flyerGraceMs) ? opts.flyerGraceMs : FOOD_FLYER_GRACE_MS;
  const hour = new Date(now + KST_OFFSET_MS).getUTCHours();
  const isQuietNight = hour >= 23 || hour < 8;
  try {
    await db.batch([
      db.prepare(
        "UPDATE category_deliveries SET state = CASE WHEN created_at >= ? THEN 'ready' ELSE 'cancelled' END, available_at = ? WHERE state = 'sending' AND available_at < ?"
      ).bind(cutoff, now, staleSendingCutoff),
      db.prepare(
        "UPDATE category_deliveries SET state = 'cancelled' WHERE state = 'ready' AND created_at < ?"
      ).bind(cutoff),
    ]);
  } catch {
    // Minimal test schemas may omit batch/extra columns
  }
  const postState = await loadRecentPostState(db, now);

  // Phase 1: 세부 품목(food.coffee 등) 및 비식품 카테고리는 기존대로 즉시 발송
  // 동시에 실행되는 즉시 발송과 예약 작업은 각자 확보한 행만 처리한다.
  const {results} = await db.prepare(`UPDATE category_deliveries SET state='sending', available_at=?
    WHERE id IN (SELECT d.id FROM category_deliveries d JOIN category_subscriptions s
    ON d.chat_id=s.chat_id AND d.category=s.category WHERE d.category!='food' AND d.state='ready' AND d.available_at<=?
    AND d.created_at>=? ORDER BY d.id LIMIT 25) RETURNING *`).bind(now,now,cutoff).all();
  for (const row of results) {
    await deliverSingleRow(env, db, telegram, row, now, isQuietNight, postState);
  }

  // Phase 2: '식료품 전체(food)'는 다건일 때 전단지 PNG 러너가 먼저 가져가도록 유예(25분) 후 워커 폴백 발송
  const {results: foodUsers} = await db.prepare(`SELECT d.chat_id, COUNT(*) AS cnt, MIN(d.available_at) AS min_avail
    FROM category_deliveries d
    JOIN category_subscriptions s ON d.chat_id=s.chat_id AND d.category=s.category
    WHERE d.category='food' AND d.state='ready' AND d.available_at<=? AND d.created_at>=?
    GROUP BY d.chat_id
    ORDER BY min_avail ASC, d.chat_id ASC LIMIT 10`).bind(now,cutoff).all();

  for (const u of (foodUsers || [])) {
    if (Number(u.cnt || 0) >= 2 && (now - Number(u.min_avail || now)) < flyerGraceMs) {
      continue;
    }
    const chatId = u.chat_id;
    const {results: claimed} = await db.prepare(`UPDATE category_deliveries SET state='sending', available_at=?
      WHERE id IN (SELECT d.id FROM category_deliveries d JOIN category_subscriptions s
      ON d.chat_id=s.chat_id AND d.category=s.category WHERE d.chat_id=? AND d.category='food'
      AND d.state='ready' AND d.available_at<=? AND d.created_at>=? ORDER BY d.id) RETURNING *`)
      .bind(now,chatId,now,cutoff).all();
    if (!claimed || !claimed.length) continue;

    const current = await db.prepare("SELECT since FROM category_subscriptions WHERE chat_id=? AND category='food'")
      .bind(chatId).first();
    const sinceMs = current ? Date.parse(current.since) : NaN;
    const staleRows = [];
    const validRows = [];
    for (const row of claimed) {
      if (!current || (Number.isFinite(sinceMs) && sinceMs > row.created_at) || isDeliveryRowClosed(row, postState)) {
        staleRows.push(row);
      } else {
        validRows.push(row);
      }
    }
    if (staleRows.length) {
      await db.batch(
        staleRows.map((r) => db.prepare("UPDATE category_deliveries SET state='cancelled' WHERE id=?").bind(r.id))
      );
    }
    if (!validRows.length) continue;

    if (validRows.length === 1) {
      await deliverSingleRow(env, db, telegram, validRows[0], now, isQuietNight, postState);
      continue;
    }

    const deduped = dedupeAndSortDigestMetas(validRows).map((m) => enrichDigestMeta(m, postState, now));
    if (deduped.length <= 1) {
      await deliverSingleRow(env, db, telegram, validRows[0], now, isQuietNight, postState);
      const extraRows = validRows.slice(1);
      if (extraRows.length) {
        const firstAfter = await db.prepare("SELECT state, available_at FROM category_deliveries WHERE id=?")
          .bind(validRows[0].id).first();
        const extraState = firstAfter?.state === "food_message" ? "food_duplicate" : (firstAfter?.state || "failed");
        const extraAvail = firstAfter?.available_at ?? now;
        await db.batch(
          extraRows.map((r) =>
            db.prepare("UPDATE category_deliveries SET state=?, available_at=? WHERE id=?")
              .bind(extraState, extraAvail, r.id)
          )
        );
      }
      continue;
    }

    const topItems = deduped.slice(0, FOOD_DIGEST_MAX_ITEMS);
    const overflowCount = Math.max(0, deduped.length - FOOD_DIGEST_MAX_ITEMS);
    const digestPayload = buildFoodDigestMessage(topItems, { overflowCount, nowMs: now });

    let state = "sent", next = now;
    try {
      const { photo, text, link_preview_options, ...rest } = digestPayload;
      if (photo) {
        try {
          await telegram(env, "sendPhoto", {
            chat_id: chatId,
            photo,
            caption: text,
            ...rest,
            disable_notification: isQuietNight,
          });
        } catch (photoErr) {
          if (photoErr.status === 400) {
            await telegram(env, "sendMessage", {
              chat_id: chatId,
              text,
              link_preview_options,
              ...rest,
              disable_notification: isQuietNight,
            });
          } else {
            throw photoErr;
          }
        }
      } else {
        await telegram(env, "sendMessage", {
          chat_id: chatId,
          text,
          link_preview_options,
          ...rest,
          disable_notification: isQuietNight,
        });
      }
    } catch (err) {
      if (err.status === 429) {
        state = "ready";
        next = now + 1000 * Math.max(1, err.retryAfter || 60);
      } else if (err.status === 403) {
        await db.prepare("DELETE FROM category_subscriptions WHERE chat_id=?").bind(chatId).run();
        state = "blocked";
      } else {
        state = "failed";
      }
    }
    await db.batch(state === "sent" ? foodSuccessStatements(db, validRows, now) :
      validRows.map((r) =>
        db.prepare("UPDATE category_deliveries SET state=?, available_at=? WHERE id=?").bind(state, next, r.id)
      )
    );
  }
}
