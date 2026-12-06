import { topicFor } from "./deal_topics.js";

const OFFICIAL_COUPANG_URL_RE = /^https:\/\/link\.coupang\.com\/(?:a\/[A-Za-z0-9_-]+|re\/AFFSDP\?)/;

const CATEGORY_ORDER = [
  ["food", "🥫 식품·음료"],
  ["living", "🧻 생활·욕실"],
  ["it", "🔌 가전·IT"],
  ["clothes", "👕 의류·잡화"],
  ["beauty", "✨ 뷰티"],
  ["etc", "📦 기타"],
];

const CATEGORY_LABELS = new Map(CATEGORY_ORDER);
const SHORT_CATEGORY_LABELS = new Map([
  ["food", "🥫 식품"],
  ["living", "🧻 생활"],
  ["it", "🔌 가전"],
  ["clothes", "👕 의류"],
  ["beauty", "✨ 뷰티"],
  ["etc", "📦 기타"],
]);

function escHtml(raw) {
  return String(raw ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function isOfficialCoupangUrl(rawUrl) {
  return OFFICIAL_COUPANG_URL_RE.test(String(rawUrl || "").trim());
}

function mapDisplayCategory(rawCategory, title) {
  const t = String(title || "");
  if (/위생롤백|위생백|롤백|지퍼백/.test(t)) return "living";
  if (/화장대|책상|의자|스툴|협탁|테이블/.test(t) && !/캠핑\s*(?:의자|체어|테이블)/.test(t)) return "living";
  if (/치토스|콘칲|콘칩|연두|프링글스|웰치스|오렌지주스|착즙/.test(t)) return "food";
  const [parent] = topicFor(rawCategory, title);
  if (parent === "food") return "food";
  if (parent === "living" || parent === "baby" || parent === "pet" || parent === "interior") return "living";
  if (parent === "it" || parent === "kitchen" || parent === "auto") return "it";
  if (parent === "clothes") return "clothes";
  if (parent === "beauty") return "beauty";
  if (/딸기|사과|소스|돈까스|음료|포카리|토마토|과자|초코|비타|스낵|국물|멸치|크리스피|고구마|사이다|콜라|라면|만두|생수|커피|우유|두유|김치|유산균|영양제|삼겹|갈비|자몽|굴소스|링귀니/.test(t)) return "food";
  if (/선크림|선스틱|스킨|로션|세럼|크림|쿠션|클렌징|샴푸|트리트먼트|마스크팩|립틴트|립스틱|향수|데오|바디|뷰티/.test(t)) return "beauty";
  if (/점퍼|자켓|패딩|슬리퍼|운동화|스니커즈|티셔츠|바지|슬랙스|양말|속옷|가방|백팩|모자|복대|골프|아동화|의류|신발/.test(t)) return "clothes";
  if (/이어폰|충전기|보조배터리|키보드|마우스|모니터|노트북|패드|카메라|청소기|드라이기|면도기|선풍기|가습기|가전|블루투스|스피커|led/i.test(t)) return "it";
  if (/의자|스툴|협탁|테이블|매트리스|침대|수납|베개|이불|쿠션|램프|전구|수세미|세제|휴지|물티슈|기저귀|청소|욕실|행거|보관함|과실주|용기|박스|프라이팬|냄비|접시|인테리어/.test(t)) return "living";
  const rawLow = String(rawCategory || "").trim().toLowerCase();
  if (CATEGORY_LABELS.has(rawLow)) return rawLow;
  return "etc";
}

function parseCaptionFallback(caption, idx, itemCount) {
  const text = String(caption || "");
  if (!text) return { salePrice: 0, discountRate: 0, shippingLabel: "" };
  let block = text;
  if (itemCount > 1) {
    const marker = new RegExp(`<b>\\s*${idx + 1}[\\uFE0F\\u20E3]*([\\s\\S]*?)(?=<b>\\s*${idx + 2}[\\uFE0F\\u20E3]*|<i>※|$)`);
    const m = marker.exec(text);
    if (m) block = m[0];
  }
  const mPrice = /→\s*(?:<b>)?([\d,]+)원(?:<\/b>)?/.exec(block) || /(?:<b>)?([\d,]+)원(?:<\/b>)?/.exec(block);
  const salePrice = mPrice ? Number.parseInt(mPrice[1].replaceAll(",", ""), 10) || 0 : 0;
  const mDisc = /(?:<b>)?(\d{1,2})%↓/.exec(block);
  const discountRate = mDisc ? Number.parseInt(mDisc[1], 10) || 0 : 0;
  let shippingLabel = "";
  if (block.includes("와우 무료배송")) shippingLabel = "와우 무료배송";
  else if (block.includes("무료배송")) shippingLabel = "무료배송";
  return { salePrice, discountRate, shippingLabel };
}

function buildChannelPostUrl(chatId, messageId) {
  const ch = String(chatId || "").trim();
  const mid = Number(messageId || 0);
  if (!ch.startsWith("@") || mid <= 0) return "";
  return `https://t.me/${ch.slice(1)}/${mid}`;
}

function shortenLabel(raw, maxLen = 22) {
  const clean = String(raw || "")
    .replace(/\s+/g, " ")
    .trim();
  if (clean.length <= maxLen) return clean;
  return `${clean.slice(0, Math.max(1, maxLen - 1)).trimEnd()}…`;
}

function resolveWorkerBaseUrl(env) {
  return String(env?.WORKER_BASE_URL || "https://hotpang-click.produckyou.workers.dev").replace(/\/+$/, "");
}

function resolveBotUsername(env) {
  return String(env?.TELEGRAM_BOT_USERNAME || "coupang_deal_hub_bot").trim().replace(/^@/, "");
}

function resolvePublicChannel(env) {
  return String(env?.TELEGRAM_PUBLIC_CHANNEL_ID || "@HOTpang911").trim() || "@HOTpang911";
}

function formatKstHm(isoOrMs) {
  const ms = typeof isoOrMs === "number" ? isoOrMs : Date.parse(String(isoOrMs || ""));
  if (!Number.isFinite(ms)) return "";
  const kst = new Date(ms + 9 * 3600 * 1000);
  return `${String(kst.getUTCHours()).padStart(2, "0")}:${String(kst.getUTCMinutes()).padStart(2, "0")}`;
}

export async function queryActiveChannelDeals(env, { hours = 36, limit = 40 } = {}) {
  const safeHours = Math.max(1, Math.min(72, Number(hours) || 36));
  const safeLimit = Math.max(1, Math.min(80, Number(limit) || 40));
  const cutoffIso = new Date(Date.now() - safeHours * 3600 * 1000).toISOString();
  const linksCutoffIso = new Date(Date.now() - (safeHours + 24) * 3600 * 1000).toISOString();
  const channelId = resolvePublicChannel(env);

  const [postsRes, linksRes] = await Promise.all([
    env.DB.prepare(
      `SELECT message_id, chat_id, caption, items_json, all_closed, posted_at
       FROM posted_messages
       WHERE chat_id = ? AND COALESCE(all_closed, 0) = 0 AND posted_at >= ?
       ORDER BY posted_at DESC
       LIMIT 80`
    )
      .bind(channelId, cutoffIso)
      .all()
      .catch(() => ({ results: [] })),
    env.DB.prepare(
      `SELECT code, target_url, deal_id, product_id, source, title, sale_price, discount_rate, shipping_label, unit_info, created_at
       FROM links
       WHERE created_at >= ?
       ORDER BY created_at DESC
       LIMIT 250`
    )
      .bind(linksCutoffIso)
      .all()
      .catch(() => ({ results: [] })),
  ]);

  const byDealId = new Map();
  const byProductId = new Map();
  for (const row of linksRes?.results || []) {
    const did = String(row?.deal_id || "").trim();
    const pid = String(row?.product_id || "").trim();
    if (did && !byDealId.has(did)) byDealId.set(did, row);
    if (pid && !byProductId.has(pid)) byProductId.set(pid, row);
  }

  const seenKeys = new Set();
  const deals = [];

  for (const post of postsRes?.results || []) {
    let items = [];
    try {
      items = JSON.parse(String(post?.items_json || "[]"));
    } catch {
      items = [];
    }
    if (!Array.isArray(items) || items.length === 0) continue;

    for (let idx = 0; idx < items.length; idx += 1) {
      const it = items[idx];
      if (!it || it.closed) continue;

      const dealId = String(it.deal_id || "").trim();
      const productId = String(it.product_id || "").trim();
      const linkRow = (dealId && byDealId.get(dealId)) || (productId && byProductId.get(productId)) || null;

      const candidateUrl = [it.deeplink, linkRow?.target_url].find((u) => isOfficialCoupangUrl(u));
      if (!candidateUrl) continue;

      const title = String(it.clean_title || linkRow?.title || it.short_title || "").trim();
      if (!title) continue;

      const dedupKey = productId || dealId || title.toLowerCase();
      if (seenKeys.has(dedupKey)) continue;
      seenKeys.add(dedupKey);

      const fallback = parseCaptionFallback(post.caption, idx, items.length);
      const salePrice = Number(it.sale_price || 0) || Number(linkRow?.sale_price || 0) || fallback.salePrice;
      const discountRate =
        Number(it.discount_rate || 0) || Number(linkRow?.discount_rate || 0) || fallback.discountRate;
      const shippingLabel = String(
        it.shipping_label || linkRow?.shipping_label || fallback.shippingLabel || ""
      ).trim();
      const rawImg = String(it.img_url || "").trim();
      const imgUrl = /^https:\/\/[^/]+\.coupangcdn\.com\//i.test(rawImg) ? rawImg : "";
      const unitInfo = String(it.unit_info || linkRow?.unit_info || "").trim();
      const origPrice = Number(it.orig_price || 0);
      const category = mapDisplayCategory(it.category, title);

      deals.push({
        deal_id: dealId,
        product_id: productId,
        item_idx: idx,
        title,
        short_title: String(it.short_title || shortenLabel(title, 20)).trim(),
        category,
        category_label: CATEGORY_LABELS.get(category) || "📦 기타",
        orig_price: origPrice,
        sale_price: salePrice,
        discount_rate: discountRate,
        shipping_label: shippingLabel,
        unit_info: unitInfo,
        img_url: imgUrl,
        source: String(it.source || linkRow?.source || "").trim().toLowerCase(),
        url: String(candidateUrl).trim(),
        message_id: Number(post.message_id || 0),
        channel_post_url: buildChannelPostUrl(post.chat_id, post.message_id),
        posted_at: String(post.posted_at || "").trim(),
      });

      if (deals.length >= safeLimit) return deals;
    }
  }

  return deals;
}

export function buildLiveBoardPayload(deals, env, nowDate = new Date()) {
  const botUsername = resolveBotUsername(env);
  const list = Array.isArray(deals) ? deals : [];
  const hm = formatKstHm(nowDate.getTime()) || "00:00";

  const buckets = new Map(CATEGORY_ORDER.map(([k]) => [k, []]));
  for (const d of list) {
    const key = buckets.has(d.category) ? d.category : "etc";
    buckets.get(key).push(d);
  }
  for (const arr of buckets.values()) {
    arr.sort((a, b) => (Number(b.discount_rate || 0) - Number(a.discount_rate || 0)) || (b.message_id - a.message_id));
  }

  const maxTotal = 12;
  const maxPerCat = 4;
  const selectedByCat = new Map();
  let shown = 0;

  // 1차로 각 분야당 최대 2건씩 균형 배분, 남은 슬롯은 할인율 순 보충
  for (const [key] of CATEGORY_ORDER) {
    if (shown >= maxTotal) break;
    const arr = buckets.get(key) || [];
    const pick = arr.slice(0, Math.min(2, maxTotal - shown));
    if (pick.length > 0) {
      selectedByCat.set(key, pick);
      shown += pick.length;
    }
  }
  for (const [key] of CATEGORY_ORDER) {
    if (shown >= maxTotal) break;
    const arr = buckets.get(key) || [];
    const cur = selectedByCat.get(key) || [];
    while (cur.length < Math.min(maxPerCat, arr.length) && shown < maxTotal) {
      cur.push(arr[cur.length]);
      selectedByCat.set(key, cur);
      shown += 1;
    }
  }
  for (const [key] of CATEGORY_ORDER) {
    if (shown >= maxTotal) break;
    const arr = buckets.get(key) || [];
    const cur = selectedByCat.get(key) || [];
    while (cur.length < arr.length && shown < maxTotal) {
      cur.push(arr[cur.length]);
      selectedByCat.set(key, cur);
      shown += 1;
    }
  }

  const bodySections = [];
  const fpParts = [];
  const footer = "<i>※ 쿠팡 파트너스 활동으로 일정액의 수수료를 제공받습니다.</i>";

  if (shown === 0) {
    bodySections.push("현재 진행 중인 핫딜을 정리하고 있어요. 새 특가가 올라오면 자동으로 채워집니다.");
  } else {
    for (const [key, label] of CATEGORY_ORDER) {
      const pick = selectedByCat.get(key) || [];
      if (pick.length === 0) continue;
      const lines = [`<b>${escHtml(label)}</b>`];
      for (const d of pick) {
        const shortT = shortenLabel(d.short_title || d.title, 20);
        const priceParts = [];
        if (Number(d.discount_rate || 0) > 0) priceParts.push(`${Number(d.discount_rate)}%↓`);
        if (Number(d.sale_price || 0) > 0) priceParts.push(`${Number(d.sale_price).toLocaleString("en-US")}원`);
        const priceSuffix = priceParts.length > 0 ? ` · <b>${escHtml(priceParts.join(" "))}</b>` : "";
        lines.push(`• <a href="${escHtml(d.url)}">${escHtml(shortT)}</a>${priceSuffix}`);
        fpParts.push(`${d.message_id}:${d.product_id}:${d.sale_price}:${d.discount_rate}:${d.url}`);
      }
      bodySections.push(lines.join("\n"));
    }
  }

  const overflowLine =
    list.length > shown
      ? `\n외 <b>${list.length - shown}건</b>의 진행중 특가는 채널에서 바로 확인하세요.`
      : "";

  let text =
    `🔥 <b>지금 진행 중인 핫딜 모음</b> (${hm} 갱신 · 총 ${list.length}건)\n` +
    `<i>품절·가격원복 딜은 자동 제외되며, 상품명을 누르면 쿠팡으로 바로 이동합니다.</i>\n\n` +
    `${bodySections.join("\n\n")}` +
    `${overflowLine ? `\n${overflowLine}` : ""}\n\n` +
    `${footer}`;

  if (text.length > 3200) {
    text =
      `🔥 <b>지금 진행 중인 핫딜 모음</b> (${hm} 갱신 · 총 ${list.length}건)\n\n` +
      `최신 진행중 핫딜은 채널 메시지와 아래 맞춤 알림 봇에서 확인하세요.\n\n` +
      `${footer}`;
  }

  const reply_markup = {
    inline_keyboard: [
      [{ text: "🔔 원하는 품목만 알림 받기", url: `https://t.me/${botUsername}?start=categories` }],
    ],
  };

  return {
    text,
    reply_markup,
    hash: `${list.length}|${fpParts.join("|")}`,
    count: list.length,
    shown,
  };
}

export function buildTelegramLiveDealsView(
  deals,
  {
    cat = "all",
    sort = "recent",
    page = 0,
    pageSize = 5,
    cbPrefix = "live:",
    previewBadge = false,
    nowDate = new Date(),
  } = {}
) {
  const list = Array.isArray(deals) ? deals : [];
  const hm = formatKstHm(nowDate.getTime()) || "00:00";

  const counts = { all: list.length };
  for (const [k] of CATEGORY_ORDER) counts[k] = 0;
  for (const d of list) {
    const k = counts[d?.category] !== undefined ? d.category : "etc";
    counts[k] += 1;
  }

  const activeCat = CATEGORY_LABELS.has(cat) && counts[cat] > 0 ? cat : "all";
  const activeSort = sort === "discount" || sort === "price" ? sort : "recent";
  const sortLabels = { recent: "최신순", discount: "할인순", price: "저가순" };

  const filtered = list
    .filter((d) => activeCat === "all" || (counts[d?.category] !== undefined ? d.category : "etc") === activeCat)
    .slice()
    .sort((a, b) => {
      if (activeSort === "discount") {
        return (Number(b.discount_rate || 0) - Number(a.discount_rate || 0)) || ((Number(b.message_id || 0)) - (Number(a.message_id || 0)));
      }
      if (activeSort === "price") {
        const pa = Number(a.sale_price || 0) > 0 ? Number(a.sale_price) : 999999999;
        const pb = Number(b.sale_price || 0) > 0 ? Number(b.sale_price) : 999999999;
        return (pa - pb) || ((Number(b.message_id || 0)) - (Number(a.message_id || 0)));
      }
      return (Number(b.message_id || 0)) - (Number(a.message_id || 0));
    });

  const safePageSize = Math.max(1, Math.min(8, Number(pageSize) || 5));
  const totalPages = Math.max(1, Math.ceil(filtered.length / safePageSize));
  const parsedPage = Number.parseInt(String(page ?? 0), 10);
  const safePage = Math.max(0, Math.min(Number.isFinite(parsedPage) ? parsedPage : 0, totalPages - 1));
  const startIdx = safePage * safePageSize;
  const pageItems = filtered.slice(startIdx, startIdx + safePageSize);

  const catTitle = activeCat === "all" ? "전체" : (CATEGORY_LABELS.get(activeCat) || "📦 기타");
  const lines = [];
  if (previewBadge) {
    lines.push("<i>[관리자 DM 목업 미리보기 · 버튼 직접 클릭 가능]</i>");
  }
  lines.push(`🔥 <b>지금 진행 중인 핫딜 · ${escHtml(catTitle)}</b> (${filtered.length}건)`);
  lines.push(`<i>품절·가격원복 자동 제외 · ${hm} 기준 · ${sortLabels[activeSort]}</i>`, "");

  const inline_keyboard = [];
  if (pageItems.length === 0) {
    lines.push("현재 진행 중인 핫딜이 없어요. 새 특가가 올라오면 바로 채워집니다.");
  } else {
    for (let i = 0; i < pageItems.length; i += 1) {
      const d = pageItems[i];
      const num = startIdx + i + 1;
      const disc = Number(d.discount_rate || 0) > 0 ? `${Number(d.discount_rate)}%↓` : "";
      const price = Number(d.sale_price || 0) > 0 ? `${Number(d.sale_price).toLocaleString("en-US")}원` : "";
      const priceMeta = [disc, price].filter(Boolean).join(" ");
      const details = [priceMeta, d.unit_info, d.shipping_label]
        .map((x) => String(x || "").trim())
        .filter(Boolean)
        .map((x) => escHtml(x));
      const postUrl = String(d.channel_post_url || "").trim();
      const postLink = postUrl.startsWith("https://t.me/") ? `<a href="${escHtml(postUrl)}">사진·원글</a>` : "";
      const detailLine = [...details, postLink].filter(Boolean).join(" · ");

      lines.push(`<b>${num}. ${escHtml(shortenLabel(d.title, 34))}</b>`);
      if (detailLine) lines.push(`   ${detailLine}`);

      if (isOfficialCoupangUrl(d.url)) {
        const btnTitle = shortenLabel(d.short_title || d.title, 15);
        inline_keyboard.push([{
          text: `🛒 ${btnTitle}${priceMeta ? ` · ${priceMeta}` : ""} ↗`,
          style: "success",
          url: String(d.url).trim(),
        }]);
      }
    }
  }
  lines.push("", "<i>※ 쿠팡 파트너스 활동으로 일정액의 수수료를 제공받습니다.</i>");

  if (totalPages > 1) {
    const navRow = [];
    if (safePage > 0) {
      navRow.push({ text: "◀ 이전", callback_data: `${cbPrefix}${activeCat}:${activeSort}:${safePage - 1}` });
    }
    navRow.push({ text: `${safePage + 1} / ${totalPages}`, callback_data: `${cbPrefix}noop` });
    if (safePage + 1 < totalPages) {
      navRow.push({ text: "다음 ▶", callback_data: `${cbPrefix}${activeCat}:${activeSort}:${safePage + 1}` });
    }
    inline_keyboard.push(navRow);
  }

  inline_keyboard.push(
    [
      ["recent", "🆕 ", "최신순"],
      ["discount", "🔥 ", "할인순"],
      ["price", "💰 ", "저가순"],
    ].map(([sKey, icon, label]) => ({
      text: `${activeSort === sKey ? "✅ " : icon}${label}`,
      callback_data: `${cbPrefix}${activeCat}:${sKey}:0`,
    }))
  );

  const catTabs = [["all", "전체", list.length]];
  for (const [k] of CATEGORY_ORDER) {
    if (counts[k] > 0) {
      catTabs.push([k, SHORT_CATEGORY_LABELS.get(k) || k, counts[k]]);
    }
  }
  for (let i = 0; i < catTabs.length; i += 3) {
    inline_keyboard.push(
      catTabs.slice(i, i + 3).map(([cKey, cLabel, cCount]) => ({
        text: cKey === activeCat
          ? `✅ ${cLabel.replace(/^[^가-힣A-Za-z0-9]+\s+/, "")} ${cCount}`
          : `${cLabel} ${cCount}`,
        callback_data: `${cbPrefix}${cKey}:${activeSort}:0`,
      }))
    );
  }

  inline_keyboard.push([
    { text: "🔄 새로고침", callback_data: `${cbPrefix}${activeCat}:${activeSort}:${safePage}:r` },
    { text: "🔔 맞춤 알림 설정", callback_data: "categories:menu" },
  ]);

  return {
    text: lines.join("\n"),
    parse_mode: "HTML",
    disable_web_page_preview: true,
    reply_markup: { inline_keyboard },
  };
}

export async function syncLiveDealsBoard(
  env,
  tgApi,
  { force = false, createIfMissing = false, nowDate = new Date() } = {}
) {
  const channelId = resolvePublicChannel(env);
  const [idRow, hashRow] = await Promise.all([
    env.DB.prepare("SELECT value FROM channel_meta WHERE key = 'live_deals_board_msg_id' LIMIT 1")
      .first()
      .catch(() => null),
    env.DB.prepare("SELECT value FROM channel_meta WHERE key = 'live_deals_board_hash' LIMIT 1")
      .first()
      .catch(() => null),
  ]);

  let msgId = Number.parseInt(String(idRow?.value || "0"), 10) || 0;
  const prevHash = String(hashRow?.value || "");

  if (msgId <= 0 && !createIfMissing) {
    return { ok: true, skipped: true, reason: "board_not_initialized" };
  }

  const deals = await queryActiveChannelDeals(env, { hours: 36, limit: 30 });
  const payload = buildLiveBoardPayload(deals, env, nowDate);

  if (msgId > 0 && !force && prevHash === payload.hash) {
    return { ok: true, skipped: true, reason: "unchanged", message_id: msgId, count: payload.count };
  }

  const saveMeta = async (key, val) => {
    await env.DB.prepare(
      `INSERT INTO channel_meta (key, value, updated_at)
       VALUES (?, ?, ?)
       ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at`
    )
      .bind(key, String(val), new Date().toISOString())
      .run();
  };

  if (msgId > 0) {
    try {
      await tgApi(env, "editMessageText", {
        chat_id: channelId,
        message_id: msgId,
        text: payload.text,
        parse_mode: "HTML",
        disable_web_page_preview: true,
        reply_markup: payload.reply_markup,
      });
      await saveMeta("live_deals_board_hash", payload.hash);
      return { ok: true, action: "edited", message_id: msgId, count: payload.count, shown: payload.shown };
    } catch (err) {
      const errStr = String(err || "").toLowerCase();
      if (errStr.includes("message is not modified")) {
        await saveMeta("live_deals_board_hash", payload.hash);
        return { ok: true, action: "not_modified", message_id: msgId, count: payload.count, shown: payload.shown };
      }
      if (!createIfMissing || !errStr.includes("message to edit not found")) {
        throw err;
      }
      msgId = 0;
    }
  }

  if (createIfMissing) {
    const sent = await tgApi(env, "sendMessage", {
      chat_id: channelId,
      text: payload.text,
      parse_mode: "HTML",
      disable_web_page_preview: true,
      disable_notification: true,
      reply_markup: payload.reply_markup,
    });
    const newId = Number(sent?.message_id || 0);
    if (newId > 0) {
      await tgApi(env, "pinChatMessage", {
        chat_id: channelId,
        message_id: newId,
        disable_notification: true,
      }).catch(() => {});
      await Promise.all([
        saveMeta("live_deals_board_msg_id", newId),
        saveMeta("live_deals_board_hash", payload.hash),
      ]);
    }
    return { ok: true, action: "created", message_id: newId, count: payload.count, shown: payload.shown };
  }

  return { ok: true, skipped: true, reason: "no_action" };
}

export async function queryDealByPermalink(env, messageId, idx = 0) {
  const mid = Number.parseInt(String(messageId || 0), 10) || 0;
  const itemIdx = Number.parseInt(String(idx || 0), 10) || 0;
  if (mid <= 0 || itemIdx < 0) return null;
  const post = await env.DB.prepare(
    `SELECT message_id, chat_id, caption, items_json, all_closed, posted_at
     FROM posted_messages
     WHERE message_id = ? LIMIT 1`
  )
    .bind(mid)
    .first()
    .catch(() => null);
  if (!post) return null;
  let items = [];
  try {
    items = JSON.parse(String(post.items_json || "[]"));
  } catch {
    items = [];
  }
  const it = Array.isArray(items) ? items[itemIdx] : null;
  if (!it) return null;
  const url = String(it.deeplink || "").trim();
  if (!isOfficialCoupangUrl(url)) return null;
  const title = String(it.clean_title || it.short_title || "").trim();
  if (!title) return null;
  const fallback = parseCaptionFallback(post.caption, itemIdx, items.length);
  const rawImg = String(it.img_url || "").trim();
  const imgUrl = /^https:\/\/[^/]+\.coupangcdn\.com\//i.test(rawImg) ? rawImg : "";
  const category = mapDisplayCategory(it.category, title);
  return {
    deal_id: String(it.deal_id || "").trim(),
    product_id: String(it.product_id || "").trim(),
    item_idx: itemIdx,
    title,
    short_title: String(it.short_title || shortenLabel(title, 20)).trim(),
    category,
    category_label: CATEGORY_LABELS.get(category) || "📦 기타",
    orig_price: Number(it.orig_price || 0),
    sale_price: Number(it.sale_price || 0) || fallback.salePrice,
    discount_rate: Number(it.discount_rate || 0) || fallback.discountRate,
    shipping_label: String(it.shipping_label || fallback.shippingLabel || "").trim(),
    unit_info: String(it.unit_info || "").trim(),
    img_url: imgUrl,
    url,
    closed: Boolean(post.all_closed) || Boolean(it.closed),
    message_id: Number(post.message_id || mid),
    channel_post_url: buildChannelPostUrl(post.chat_id, post.message_id || mid),
    posted_at: String(post.posted_at || "").trim(),
  };
}

export function renderActiveDealsHtml(
  deals,
  memberCount = 0,
  env = {},
  nowDate = new Date(),
  { initCat = "all", initQuery = "" } = {}
) {
  const list = Array.isArray(deals) ? deals : [];
  const hm = formatKstHm(nowDate.getTime()) || "";
  const baseUrl = resolveWorkerBaseUrl(env);
  const channelUrl = `https://t.me/${resolvePublicChannel(env).replace(/^@/, "")}`;
  const botUrl = `https://t.me/${resolveBotUsername(env)}?start=categories`;
  const counts = { all: list.length };
  for (const [k] of CATEGORY_ORDER) counts[k] = 0;
  for (const d of list) {
    const k = counts[d.category] !== undefined ? d.category : "etc";
    counts[k] += 1;
  }
  const initialCat = CATEGORY_LABELS.has(initCat) && counts[initCat] > 0 ? initCat : "all";

  const tabsHtml = [
    `<button class="tab ${initialCat === "all" ? "active" : ""}" data-cat="all">전체 <span>${counts.all}</span></button>`,
    ...CATEGORY_ORDER.filter(([k]) => counts[k] > 0).map(
      ([k, label]) => `<button class="tab ${initialCat === k ? "active" : ""}" data-cat="${escHtml(k)}">${escHtml(label)} <span>${counts[k]}</span></button>`
    ),
  ].join("");

  const safeJson = JSON.stringify(list).replaceAll("<", "\\u003c");
  const safeBaseJson = JSON.stringify(baseUrl).replaceAll("<", "\\u003c");
  const safeInitCatJson = JSON.stringify(initialCat).replaceAll("<", "\\u003c");
  const memberBadge = Number(memberCount || 0) > 0 ? ` · 구독자 ${Number(memberCount).toLocaleString("en-US")}명` : "";

  return `<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>🔥 오늘의 쿠팡 핫딜 — 진행중 모음</title>
  <meta property="og:type" content="website" />
  <meta property="og:title" content="🔥 오늘의 쿠팡 핫딜 — 지금 살 수 있는 특가 ${list.length}건" />
  <meta property="og:description" content="유료배송·품절 딜을 자동 제외한 실시간 쿠팡 핫딜 모음판" />
  <meta property="og:url" content="${escHtml(baseUrl)}/deals" />
  <style>
    :root {
      --bg: #f6f7fb;
      --card: #ffffff;
      --ink: #111827;
      --muted: #6b7280;
      --line: #e5e7eb;
      --red: #dc2626;
      --red-soft: #fee2e2;
      --green: #059669;
      --green-dark: #047857;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font-family: -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Pretendard", "Malgun Gothic", sans-serif;
      line-height: 1.45;
    }
    .wrap { max-width: 720px; margin: 0 auto; padding-bottom: 48px; }
    header {
      position: sticky;
      top: 0;
      z-index: 20;
      background: rgba(255, 255, 255, 0.96);
      backdrop-filter: blur(8px);
      border-bottom: 1px solid var(--line);
      padding: 14px 16px 10px;
    }
    .top-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
    h1 { margin: 0; font-size: 18px; font-weight: 800; letter-spacing: -0.02em; }
    .meta { font-size: 12px; color: var(--muted); margin-top: 2px; }
    .ch-btn {
      flex-shrink: 0;
      text-decoration: none;
      background: #111827;
      color: #fff;
      font-size: 12px;
      font-weight: 700;
      padding: 7px 11px;
      border-radius: 999px;
    }
    .controls { display: flex; gap: 8px; margin-top: 10px; }
    .controls input {
      flex: 1;
      min-width: 0;
      border: 1px solid var(--line);
      border-radius: 10px;
      padding: 8px 12px;
      font-size: 14px;
      background: #f9fafb;
    }
    .controls select {
      border: 1px solid var(--line);
      border-radius: 10px;
      padding: 8px 10px;
      font-size: 13px;
      background: #fff;
      font-weight: 600;
    }
    .tabs {
      display: flex;
      gap: 6px;
      overflow-x: auto;
      padding: 10px 0 2px;
      scrollbar-width: none;
    }
    .tabs::-webkit-scrollbar { display: none; }
    .tab {
      flex-shrink: 0;
      border: 1px solid var(--line);
      background: #fff;
      color: #374151;
      padding: 6px 11px;
      border-radius: 999px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
    }
    .tab span { color: var(--muted); font-weight: 500; margin-left: 2px; }
    .tab.active { background: var(--ink); color: #fff; border-color: var(--ink); }
    .tab.active span { color: #d1d5db; }
    .list { padding: 12px 14px; display: grid; gap: 10px; }
    .card {
      background: var(--card);
      border: 1px solid var(--line);
      border-radius: 14px;
      padding: 13px 14px;
      box-shadow: 0 1px 2px rgba(17, 24, 39, 0.04);
    }
    .card-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
    .cat-pill { font-size: 11px; font-weight: 700; color: #374151; background: #f3f4f6; padding: 3px 8px; border-radius: 999px; }
    .time { font-size: 11px; color: var(--muted); }
    .card-body { display: flex; gap: 12px; align-items: flex-start; margin-bottom: 10px; }
    .thumb {
      width: 72px;
      height: 72px;
      object-fit: cover;
      border-radius: 10px;
      border: 1px solid var(--line);
      flex-shrink: 0;
      background: #f9fafb;
    }
    .card-info { flex: 1; min-width: 0; }
    .title { font-size: 15px; font-weight: 700; color: var(--ink); margin: 0 0 6px; word-break: keep-all; }
    .price-row { display: flex; align-items: baseline; flex-wrap: wrap; gap: 6px; }
    .disc { background: var(--red-soft); color: var(--red); font-size: 13px; font-weight: 800; padding: 2px 7px; border-radius: 6px; }
    .orig { font-size: 13px; color: var(--muted); text-decoration: line-through; }
    .price { font-size: 18px; font-weight: 800; color: var(--ink); }
    .unit { font-size: 12px; color: #0369a1; background: #e0f2fe; padding: 2px 7px; border-radius: 6px; font-weight: 600; }
    .ship { font-size: 12px; color: var(--green); font-weight: 600; }
    .actions { display: flex; gap: 8px; }
    .buy-btn {
      flex: 1;
      text-align: center;
      text-decoration: none;
      background: var(--green);
      color: #fff;
      font-size: 14px;
      font-weight: 700;
      padding: 9px 12px;
      border-radius: 10px;
    }
    .buy-btn:hover { background: var(--green-dark); }
    .post-btn, .share-btn {
      text-decoration: none;
      border: 1px solid var(--line);
      color: #4b5563;
      font-size: 13px;
      font-weight: 600;
      padding: 9px 11px;
      border-radius: 10px;
      background: #fff;
      cursor: pointer;
    }
    .empty { text-align: center; padding: 48px 16px; color: var(--muted); font-size: 14px; }
    footer { padding: 14px 18px; font-size: 12px; color: var(--muted); text-align: center; }
    footer a { color: #374151; font-weight: 600; }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="top-row">
        <div>
          <h1>🔥 지금 진행 중인 핫딜</h1>
          <div class="meta">품절·가격원복 자동 제외 · ${list.length}건 (${escHtml(hm)} 기준${escHtml(memberBadge)})</div>
        </div>
        <a class="ch-btn" href="${escHtml(botUrl)}" target="_blank" rel="noopener">🔔 맞춤 알림</a>
      </div>
      <div class="controls">
        <input id="q" type="search" value="${escHtml(initQuery)}" placeholder="상품명 검색 (예: 생수, 딸기, 의자)" />
        <select id="sort">
          <option value="recent">최신순</option>
          <option value="discount">할인율순</option>
          <option value="price">낮은가격순</option>
        </select>
      </div>
      <div class="tabs" id="tabs">${tabsHtml}</div>
    </header>
    <main class="list" id="list"></main>
    <footer>
      ※ 쿠팡 파트너스 활동으로 일정액의 수수료를 제공받습니다.<br />
      공식 채널 <a href="${escHtml(channelUrl)}" target="_blank" rel="noopener">@HOTpang911</a> · 공식 봇 <a href="${escHtml(botUrl)}" target="_blank" rel="noopener">@coupang_deal_hub_bot</a> (사칭·금전 요구 주의)
    </footer>
  </div>
  <script id="deals-data" type="application/json">${safeJson}</script>
  <script>
    const DEALS = JSON.parse(document.getElementById("deals-data").textContent || "[]");
    const BASE_URL = ${safeBaseJson};
    const listEl = document.getElementById("list");
    const qEl = document.getElementById("q");
    const sortEl = document.getElementById("sort");
    const tabsEl = document.getElementById("tabs");
    let activeCat = ${safeInitCatJson};

    function esc(s) {
      return String(s || "").replace(/[&<>"']/g, (c) => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));
    }
    function relTime(iso) {
      const ms = Date.parse(iso || "");
      if (!Number.isFinite(ms)) return "";
      const min = Math.max(0, Math.floor((Date.now() - ms) / 60000));
      if (min < 60) return min + "분 전";
      const hr = Math.floor(min / 60);
      if (hr < 24) return hr + "시간 전";
      return Math.floor(hr / 24) + "일 전";
    }
    function render() {
      const kw = (qEl.value || "").trim().toLowerCase();
      const sortBy = sortEl.value;
      let rows = DEALS.filter((d) => (activeCat === "all" || d.category === activeCat) && (!kw || (d.title || "").toLowerCase().includes(kw)));
      rows = rows.slice().sort((a, b) => {
        if (sortBy === "discount") return (b.discount_rate || 0) - (a.discount_rate || 0) || (b.message_id - a.message_id);
        if (sortBy === "price") return ((a.sale_price || 999999999) - (b.sale_price || 999999999)) || (b.message_id - a.message_id);
        return (b.message_id || 0) - (a.message_id || 0);
      });
      if (!rows.length) {
        listEl.innerHTML = '<div class="empty">조건에 맞는 진행중 핫딜이 없습니다.</div>';
        return;
      }
      listEl.innerHTML = rows.map((d) => {
        const thumbHtml = d.img_url ? '<img class="thumb" src="' + esc(d.img_url) + '" alt="" loading="lazy" />' : "";
        const discHtml = d.discount_rate > 0 ? '<span class="disc">' + d.discount_rate + '%↓</span>' : "";
        const origHtml = d.orig_price > d.sale_price && d.sale_price > 0 ? '<span class="orig">' + Number(d.orig_price).toLocaleString("en-US") + '원</span>' : "";
        const priceHtml = d.sale_price > 0 ? '<span class="price">' + Number(d.sale_price).toLocaleString("en-US") + '원</span>' : "";
        const unitHtml = d.unit_info ? '<span class="unit">' + esc(d.unit_info) + '</span>' : "";
        const shipHtml = d.shipping_label ? '<span class="ship">· ' + esc(d.shipping_label) + '</span>' : "";
        const postBtn = d.channel_post_url ? '<a class="post-btn" href="' + esc(d.channel_post_url) + '" target="_blank" rel="noopener">채널 글</a>' : "";
        const shareUrl = d.message_id > 0 ? (BASE_URL + "/deal/" + d.message_id + "-" + (d.item_idx || 0)) : "";
        const shareBtn = shareUrl ? '<button type="button" class="share-btn" data-share="' + esc(shareUrl) + '">🔗 공유</button>' : "";
        return '<article class="card">' +
          '<div class="card-top"><span class="cat-pill">' + esc(d.category_label) + '</span><span class="time">' + esc(relTime(d.posted_at)) + '</span></div>' +
          '<div class="card-body">' + thumbHtml + '<div class="card-info"><h2 class="title">' + esc(d.title) + '</h2>' +
          '<div class="price-row">' + discHtml + origHtml + priceHtml + unitHtml + shipHtml + '</div></div></div>' +
          '<div class="actions"><a class="buy-btn" href="' + esc(d.url) + '" target="_blank" rel="noopener">쿠팡에서 바로 구매 ↗</a>' + postBtn + shareBtn + '</div>' +
          '</article>';
      }).join("");
    }
    listEl.addEventListener("click", (e) => {
      const btn = e.target.closest(".share-btn");
      if (!btn) return;
      const u = btn.dataset.share || "";
      if (!u) return;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(u).then(() => { btn.textContent = "✅ 복사됨"; setTimeout(() => { btn.textContent = "🔗 공유"; }, 1600); }).catch(() => {});
      }
    });
    tabsEl.addEventListener("click", (e) => {
      const btn = e.target.closest(".tab");
      if (!btn) return;
      activeCat = btn.dataset.cat || "all";
      for (const t of tabsEl.querySelectorAll(".tab")) t.classList.toggle("active", t === btn);
      render();
    });
    qEl.addEventListener("input", render);
    sortEl.addEventListener("change", render);
    render();
  </script>
</body>
</html>`;
}

export function renderDealPermalinkHtml(deal, alternatives = [], env = {}) {
  const baseUrl = resolveWorkerBaseUrl(env);
  const channelUrl = `https://t.me/${resolvePublicChannel(env).replace(/^@/, "")}`;
  const botUrl = `https://t.me/${resolveBotUsername(env)}?start=categories`;
  const canonicalUrl = `${baseUrl}/deal/${deal.message_id}-${deal.item_idx || 0}`;
  const priceText = deal.sale_price > 0 ? `${Number(deal.sale_price).toLocaleString("en-US")}원` : "특가";
  const discText = deal.discount_rate > 0 ? `${deal.discount_rate}%↓ ` : "";
  const ogTitle = `${deal.closed ? "[종료] " : "🔥 "}${deal.title} — ${discText}${priceText}`;
  const ogDesc = [deal.unit_info, deal.shipping_label || "무료/로켓배송", "@HOTpang911 오늘의 핫딜"].filter(Boolean).join(" · ");
  const ogImgMeta = deal.img_url ? `\n  <meta property="og:image" content="${escHtml(deal.img_url)}" />` : "";
  const imgBlock = deal.img_url ? `<img class="hero-img" src="${escHtml(deal.img_url)}" alt="${escHtml(deal.title)}" />` : "";
  const closedBanner = deal.closed
    ? `<div class="closed-banner">⚠️ 이 특가는 종료되었거나 가격이 변동됐어요. 아래 대체 핫딜을 확인해 보세요!</div>`
    : "";
  const altsHtml = (Array.isArray(alternatives) ? alternatives : []).length > 0
    ? `<section class="alts"><h3>🔥 지금 살 수 있는 비슷한 핫딜</h3>${alternatives
        .map((a) => {
          const ap = a.sale_price > 0 ? `${Number(a.sale_price).toLocaleString("en-US")}원` : "";
          const ad = a.discount_rate > 0 ? `${a.discount_rate}%↓ ` : "";
          return `<div class="alt-row"><div class="alt-title">${escHtml(a.title)}</div><div class="alt-meta">${escHtml(ad + ap)}${a.unit_info ? ` · ${escHtml(a.unit_info)}` : ""}</div><a class="buy-btn" href="${escHtml(a.url)}" target="_blank" rel="noopener">쿠팡에서 보기 ↗</a></div>`;
        })
        .join("")}</section>`
    : "";

  return `<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>${escHtml(ogTitle)}</title>
  <meta property="og:type" content="product" />
  <meta property="og:title" content="${escHtml(ogTitle)}" />
  <meta property="og:description" content="${escHtml(ogDesc)}" />
  <meta property="og:url" content="${escHtml(canonicalUrl)}" />${ogImgMeta}
  <style>
    * { box-sizing: border-box; }
    body { margin: 0; background: #f6f7fb; color: #111827; font-family: -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Pretendard", sans-serif; line-height: 1.45; }
    .wrap { max-width: 560px; margin: 24px auto; padding: 0 14px 40px; }
    .card { background: #fff; border: 1px solid #e5e7eb; border-radius: 16px; padding: 18px; box-shadow: 0 2px 6px rgba(0,0,0,0.04); }
    .hero-img { width: 100%; max-height: 280px; object-fit: contain; border-radius: 12px; background: #f9fafb; margin-bottom: 14px; }
    .cat { font-size: 12px; font-weight: 700; color: #374151; background: #f3f4f6; display: inline-block; padding: 3px 9px; border-radius: 999px; margin-bottom: 8px; }
    h1 { font-size: 18px; margin: 0 0 10px; word-break: keep-all; }
    .price-row { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; margin-bottom: 14px; }
    .disc { background: #fee2e2; color: #dc2626; font-weight: 800; font-size: 14px; padding: 3px 8px; border-radius: 6px; }
    .orig { color: #6b7280; text-decoration: line-through; font-size: 14px; }
    .price { font-size: 22px; font-weight: 800; }
    .unit { font-size: 12px; color: #0369a1; background: #e0f2fe; padding: 2px 7px; border-radius: 6px; font-weight: 600; }
    .ship { font-size: 13px; color: #059669; font-weight: 700; }
    .closed-banner { background: #fef3c7; color: #92400e; padding: 10px 12px; border-radius: 10px; font-size: 13px; font-weight: 700; margin-bottom: 14px; }
    .buy-btn { display: block; text-align: center; text-decoration: none; background: #059669; color: #fff; font-weight: 800; font-size: 15px; padding: 12px 14px; border-radius: 10px; }
    .sub-actions { display: flex; gap: 8px; margin-top: 10px; }
    .sub-btn { flex: 1; text-align: center; text-decoration: none; border: 1px solid #e5e7eb; background: #fff; color: #374151; font-size: 13px; font-weight: 600; padding: 9px 10px; border-radius: 10px; }
    .alts { margin-top: 18px; }
    .alts h3 { font-size: 15px; margin: 0 0 10px; }
    .alt-row { background: #fff; border: 1px solid #e5e7eb; border-radius: 12px; padding: 12px; margin-bottom: 10px; }
    .alt-title { font-weight: 700; font-size: 14px; margin-bottom: 4px; }
    .alt-meta { font-size: 13px; color: #059669; font-weight: 700; margin-bottom: 8px; }
    footer { margin-top: 18px; text-align: center; font-size: 12px; color: #6b7280; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      ${closedBanner}
      ${imgBlock}
      <span class="cat">${escHtml(deal.category_label)}</span>
      <h1>${escHtml(deal.title)}</h1>
      <div class="price-row">
        ${deal.discount_rate > 0 ? `<span class="disc">${deal.discount_rate}%↓</span>` : ""}
        ${deal.orig_price > deal.sale_price && deal.sale_price > 0 ? `<span class="orig">${Number(deal.orig_price).toLocaleString("en-US")}원</span>` : ""}
        ${deal.sale_price > 0 ? `<span class="price">${Number(deal.sale_price).toLocaleString("en-US")}원</span>` : ""}
        ${deal.unit_info ? `<span class="unit">${escHtml(deal.unit_info)}</span>` : ""}
        ${deal.shipping_label ? `<span class="ship">· ${escHtml(deal.shipping_label)}</span>` : ""}
      </div>
      <a class="buy-btn" href="${escHtml(deal.url)}" target="_blank" rel="noopener">🛒 쿠팡에서 ${deal.closed ? "현재가 확인" : "바로 구매"} ↗</a>
      <div class="sub-actions">
        <a class="sub-btn" href="${escHtml(baseUrl)}/deals">📱 진행중 핫딜 모음</a>
        <a class="sub-btn" href="${escHtml(channelUrl)}" target="_blank" rel="noopener">🔥 채널 바로가기</a>
        <a class="sub-btn" href="${escHtml(botUrl)}" target="_blank" rel="noopener">🔔 맞춤 알림</a>
      </div>
    </div>
    ${altsHtml}
    <footer>※ 쿠팡 파트너스 활동으로 일정액의 수수료를 제공받습니다. · @HOTpang911</footer>
  </div>
</body>
</html>`;
}
