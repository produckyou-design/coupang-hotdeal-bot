const COUPANG_DOMAIN = "https://api-gateway.coupang.com";

export function formatCoupangDatetime(nowDate = new Date()) {
  const yy = String(nowDate.getUTCFullYear()).slice(-2);
  const mm = String(nowDate.getUTCMonth() + 1).padStart(2, "0");
  const dd = String(nowDate.getUTCDate()).padStart(2, "0");
  const hh = String(nowDate.getUTCHours()).padStart(2, "0");
  const mi = String(nowDate.getUTCMinutes()).padStart(2, "0");
  const ss = String(nowDate.getUTCSeconds()).padStart(2, "0");
  return `${yy}${mm}${dd}T${hh}${mi}${ss}Z`;
}

export async function generateCoupangAuthHeader(
  accessKey,
  secretKey,
  method,
  path,
  queryString = "",
  nowDate = new Date()
) {
  const datetimeStr = formatCoupangDatetime(nowDate);
  const message = `${datetimeStr}${String(method || "GET").toUpperCase()}${path}${queryString}`;
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    enc.encode(String(secretKey || "")),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sigBuf = await crypto.subtle.sign("HMAC", key, enc.encode(message));
  const signature = Array.from(new Uint8Array(sigBuf))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  return `CEA algorithm=HmacSHA256, access-key=${accessKey}, signed-date=${datetimeStr}, signature=${signature}`;
}

export async function coupangRequest(env, method, path, params = null, data = null, options = {}) {
  const accessKey = String(env?.COUPANG_ACCESS_KEY || "").trim();
  const secretKey = String(env?.COUPANG_SECRET_KEY || "").trim();
  if (!accessKey || !secretKey) {
    throw new Error("쿠팡 ACCESS_KEY 또는 SECRET_KEY가 설정되지 않았습니다.");
  }

  let queryString = "";
  if (params && typeof params === "object") {
    const usp = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== null && v !== "") {
        usp.append(k, String(v));
      }
    }
    queryString = usp.toString();
  }

  const maxAttempts = Math.max(1, Number(options?.maxAttempts || 2));
  const retryOn429 = options?.retryOn429 !== false;
  const url = `${COUPANG_DOMAIN}${path}${queryString ? `?${queryString}` : ""}`;
  const jsonBody = data ? JSON.stringify(data) : undefined;
  let lastErr = null;

  for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
    const authHeader = await generateCoupangAuthHeader(accessKey, secretKey, method, path, queryString);
    try {
      const response = await fetch(url, {
        method: String(method || "GET").toUpperCase(),
        headers: {
          Authorization: authHeader,
          "Content-Type": "application/json;charset=UTF-8",
        },
        body: jsonBody,
      });

      if (response.status === 401) {
        const errTxt = (await response.text()).slice(0, 200);
        throw new Error(`쿠팡 API 401 (키 확인 필요) ${path}: ${errTxt}`);
      }
      if (response.status === 429) {
        const errTxt = (await response.text()).slice(0, 200);
        const err429 = new Error(`HTTP 429: ${errTxt}`);
        err429.status = 429;
        if (!retryOn429 || attempt + 1 >= maxAttempts) {
          throw err429;
        }
        lastErr = err429;
        await new Promise((resolve) => setTimeout(resolve, 400));
        continue;
      }
      if (response.status >= 500 && response.status < 600) {
        const errTxt = (await response.text()).slice(0, 200);
        lastErr = new Error(`HTTP ${response.status}: ${errTxt}`);
        if (attempt + 1 < maxAttempts) {
          await new Promise((resolve) => setTimeout(resolve, 400));
          continue;
        }
        break;
      }

      const text = await response.text();
      try {
        return JSON.parse(text);
      } catch {
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}: ${text.slice(0, 200)}`);
        }
        return { rCode: String(response.status), rMessage: text };
      }
    } catch (err) {
      if (String(err?.message || "").includes("401") || err?.status === 429 || attempt + 1 >= maxAttempts) {
        throw err;
      }
      lastErr = err;
      await new Promise((resolve) => setTimeout(resolve, 400));
    }
  }

  throw new Error(`쿠팡 API 실패 (${path}): ${lastErr?.message || lastErr}`);
}

import { acquireSearchBudget, completeSearchBudget } from "./search_budget.js";

export async function searchProducts(env, keyword, limit = 10, subId = "", meta = {}) {
  const safeLimit = Math.max(1, Math.min(50, Number.parseInt(String(limit ?? 10), 10) || 10));
  let ledgerId = 0;
  {
    const guard = await acquireSearchBudget(env, {
      caller: meta?.caller || "worker_bot",
      purpose: meta?.purpose || "verify",
      runner: meta?.runner || "worker",
      keyword,
      limit: safeLimit,
    });
    if (guard?.cached && guard.response) {
      return guard.response;
    }
    if (!guard?.allowed) {
      const reason = String(guard?.reason || "hourly_cap");
      const msg =
        reason === "cooldown_429"
          ? "쿠팡 검색 API 429 쿨다운 중입니다. 잠시 후 다시 시도해 주세요."
          : reason === "d1_error" || reason === "d1_unavailable"
            ? "검색 예산 확인 실패로 호출을 보류했습니다."
            : `검색 API 시간당 한도 보호 중입니다 (${guard?.used_60m ?? 0}/${guard?.cap ?? 9}회).`;
      const blockedErr = new Error(msg);
      blockedErr.blockedReason = reason;
      throw blockedErr;
    }
    ledgerId = Number(guard.ledger_id || 0);
  }

  const params = { keyword, limit: safeLimit };
  if (subId) params.subId = subId;
  try {
    const data = await coupangRequest(
      env,
      "GET",
      "/v2/providers/affiliate_open_api/apis/openapi/products/search",
      params,
      null,
      { maxAttempts: 1, retryOn429: false }
    );
    if (env?.DB) {
      await completeSearchBudget(env, {
        ledgerId,
        keyword,
        limit: safeLimit,
        httpStatus: 200,
        responseData: data,
      }).catch(() => {});
    }
    return data;
  } catch (err) {
    const is429 = err?.status === 429 || String(err?.message || "").includes("HTTP 429");
    if (env?.DB) {
      await completeSearchBudget(env, {
        ledgerId,
        keyword,
        limit: safeLimit,
        httpStatus: is429 ? 429 : 500,
        responseData: null,
      }).catch(() => {});
    }
    throw err;
  }
}

export async function createDeeplink(env, coupangUrls, subId = "") {
  const payload = { coupangUrls };
  if (subId) payload.subId = subId;
  return coupangRequest(
    env,
    "POST",
    "/v2/providers/affiliate_open_api/apis/openapi/v1/deeplink",
    null,
    payload
  );
}

export async function getOrderReport(env, startDate, endDate, page = 0, subId = "") {
  const params = { startDate, endDate, page };
  if (subId) params.subId = subId;
  return coupangRequest(
    env,
    "GET",
    "/v2/providers/affiliate_open_api/apis/openapi/v1/reports/orders",
    params
  );
}

export async function getAllOrderReports(env, startDate, endDate, maxPages = 5, subId = "") {
  const all = [];
  const pages = Math.max(1, Number(maxPages || 5) || 5);
  for (let pg = 0; pg < pages; pg += 1) {
    const res = await getOrderReport(env, startDate, endDate, pg, subId);
    const rows = Array.isArray(res?.data) ? res.data : [];
    if (rows.length === 0) break;
    all.push(...rows);
    if (rows.length < 100) break;
  }
  return all;
}

export async function getClickReport(env, startDate, endDate, subId = "") {
  const params = { startDate, endDate };
  if (subId) params.subId = subId;
  return coupangRequest(
    env,
    "GET",
    "/v2/providers/affiliate_open_api/apis/openapi/v1/reports/clicks",
    params
  );
}

export async function getCommissionReport(env, startDate, endDate, subId = "") {
  const params = { startDate, endDate };
  if (subId) params.subId = subId;
  return coupangRequest(
    env,
    "GET",
    "/v2/providers/affiliate_open_api/apis/openapi/v1/reports/commission",
    params
  );
}

export function classifySubId(subId) {
  const s = String(subId || "").trim().toLowerCase();
  // 기존 집계 키를 유지한다. 빈 subId의 실제 출처는 알 수 없다.
  if (!s) return ["poliwiki", "출처 미확인"];
  if (s.startsWith("tg") || s.startsWith("auto_") || s.startsWith("hotpang")) {
    if (s === "tgdirect") return ["telegram", "쿠팡 직접 추적"];
    if (s.includes("arca")) return ["telegram", "아카라이브"];
    if (s.includes("ruli")) return ["telegram", "루리웹"];
    if (s.includes("ppom")) return ["telegram", "뽐뿌"];
    if (s.includes("dealbada")) return ["telegram", "딜바다"];
    if (s.includes("fmkorea")) return ["telegram", "에펨코리아"];
    if (s.includes("coolenjoy")) return ["telegram", "쿨엔조이"];
    if (s.includes("jirum")) return ["telegram", "지름알림"];
    if (s.includes("dealbago_comm")) return ["telegram", "딜바고(커뮤니티)"];
    if (s.includes("dealbago")) return ["telegram", "딜바고"];
    if (s.includes("whatdeal")) return ["telegram", "왓딜"];
    if (s.includes("ohmyget")) return ["telegram", "오마이겟"];
    if (s.includes("city")) return ["telegram", "씨티"];
    if (s.includes("dealspot")) return ["telegram", "딜스팟"];
    if (s.includes("lowchart")) return ["telegram", "로우차트 가격급락"];
    if (s.includes("clien")) return ["telegram", "클리앙"];
    if (s.includes("gold")) return ["telegram", "골드박스"];
    if (s.includes("manual")) return ["telegram", "수동링크"];
    if (s.includes("search")) return ["telegram", "봇검색"];
    return ["telegram", "기타"];
  }
  return ["other", s];
}

function emptyStatBucket() {
  return { clicks: 0, orders: 0, cancels: 0, gmv: 0, commission: 0 };
}

function addCommRow(bucket, row) {
  bucket.clicks += Number.parseInt(String(row?.click || 0), 10) || 0;
  bucket.orders += Number.parseInt(String(row?.order || 0), 10) || 0;
  bucket.cancels += Number.parseInt(String(row?.cancel || 0), 10) || 0;
  bucket.gmv += Math.round(Number(row?.gmv || 0) || 0);
  bucket.commission += Math.round(Number(row?.commission || 0) || 0);
}

export function summarizePartnerStats(commRows, orderRows = null) {
  const total = emptyStatBucket();
  const telegram = emptyStatBucket();
  const poliwiki = emptyStatBucket();
  const other = emptyStatBucket();
  const tgSources = {};
  const byDate = {};
  const groups = { telegram, poliwiki, other };

  for (const row of commRows || []) {
    addCommRow(total, row);
    const d = String(row?.date || "").trim();
    if (d) {
      if (!byDate[d]) byDate[d] = emptyStatBucket();
      addCommRow(byDate[d], row);
    }
    const [grp, srcLabel] = classifySubId(row?.subId);
    addCommRow(groups[grp], row);
    if (grp === "telegram") {
      if (!tgSources[srcLabel]) tgSources[srcLabel] = emptyStatBucket();
      addCommRow(tgSources[srcLabel], row);
    }
  }

  const daily = Object.keys(byDate)
    .sort((a, b) => b.localeCompare(a))
    .map((date) => ({ date, ...byDate[date] }));

  const activeTgSources = {};
  for (const [k, val] of Object.entries(tgSources)) {
    if (val.clicks > 0 || val.orders > 0 || val.cancels > 0 || val.gmv > 0 || val.commission > 0) {
      activeTgSources[k] = {
        clicks: val.clicks,
        orders: val.orders,
        gmv: val.gmv,
        commission: val.commission,
      };
    }
  }

  let latestDate = "";
  for (const r of commRows || []) {
    const d = String(r?.date || "");
    if (d > latestDate) latestDate = d;
  }

  const latestTotal = emptyStatBucket();
  const latestTelegram = emptyStatBucket();
  const latestPoliwiki = emptyStatBucket();
  if (latestDate) {
    for (const row of commRows || []) {
      if (String(row?.date || "") !== latestDate) continue;
      addCommRow(latestTotal, row);
      const [grp] = classifySubId(row?.subId);
      if (grp === "telegram") addCommRow(latestTelegram, row);
      else if (grp === "poliwiki") addCommRow(latestPoliwiki, row);
    }
  }

  const taggedOrders = [];
  for (const it of orderRows || []) {
    const [grp, srcLabel] = classifySubId(it?.subId);
    taggedOrders.push({
      ...it,
      channel_group: grp,
      source_label: srcLabel,
    });
  }

  return {
    total,
    telegram,
    poliwiki,
    other,
    tg_sources: activeTgSources,
    latest_date: latestDate,
    latest_total: latestTotal,
    latest_telegram: latestTelegram,
    latest_poliwiki: latestPoliwiki,
    tagged_orders: taggedOrders,
    daily,
  };
}

export function formatOrderSourceBadge(subId) {
  const [grp, srcLabel] = classifySubId(subId);
  if (grp === "telegram") return `✈️텔레그램·${srcLabel}`;
  if (grp === "poliwiki") return "🔖출처 미확인";
  return `🔖${srcLabel}`;
}

export function formatChannelSplitBlock(stats, heading) {
  const tg = stats.telegram;
  const pw = stats.poliwiki;
  const ot = stats.other;
  const lines = [
    `📡 <b>${heading}</b>`,
    `• ✈️ 텔레그램(@HOTpang911): 판매액 <b>${tg.gmv.toLocaleString("en-US")}원</b> / 수익 <b>${tg.commission.toLocaleString("en-US")}원</b> (주문 ${tg.orders.toLocaleString("en-US")}건 · 클릭 ${tg.clicks.toLocaleString("en-US")}회)`,
  ];
  const tgSources = stats.tg_sources || {};
  const srcEntries = Object.entries(tgSources).sort(
    ([, a], [, b]) => b.gmv - a.gmv || b.orders - a.orders || b.clicks - a.clicks
  );
  if (srcEntries.length > 0) {
    const srcParts = srcEntries.map(([src, v]) =>
      v.orders > 0 || v.gmv !== 0
        ? `${src}: ${v.gmv.toLocaleString("en-US")}원(${v.orders.toLocaleString("en-US")}건·${v.clicks.toLocaleString("en-US")}클릭)`
        : `${src}: 0원(${v.clicks.toLocaleString("en-US")}클릭)`
    );
    lines.push(`  └ ${srcParts.join(", ")}`);
  }
  lines.push(
    `• 🔖 출처 미확인: 판매액 <b>${pw.gmv.toLocaleString("en-US")}원</b> / 수익 <b>${pw.commission.toLocaleString("en-US")}원</b> (주문 ${pw.orders.toLocaleString("en-US")}건 · 클릭 ${pw.clicks.toLocaleString("en-US")}회)`
  );
  if (ot.clicks !== 0 || ot.orders !== 0 || ot.gmv !== 0 || ot.commission !== 0) {
    lines.push(
      `• 🔖 기타 채널: 판매액 <b>${ot.gmv.toLocaleString("en-US")}원</b> / 수익 <b>${ot.commission.toLocaleString("en-US")}원</b> (주문 ${ot.orders.toLocaleString("en-US")}건 · 클릭 ${ot.clicks.toLocaleString("en-US")}회)`
    );
  }
  return lines.join("\n");
}

export function formatDailySalesBlock(dailyRows, heading = "최근 7일 일별 판매액", maxDays = 5) {
  const active = (dailyRows || []).filter(
    (row) =>
      Number(row?.orders || 0) > 0 ||
      Number(row?.cancels || 0) > 0 ||
      Number(row?.gmv || 0) !== 0 ||
      Number(row?.commission || 0) !== 0
  );
  if (active.length === 0) {
    return `📈 <b>${heading}</b>\n• 확정 판매 내역 없음`;
  }
  const lines = active.slice(0, maxDays).map((row) => {
    const dRaw = String(row?.date || "");
    const dFmt = dRaw.length === 8 ? `${dRaw.slice(4, 6)}/${dRaw.slice(6, 8)}` : dRaw;
    const cancels = Number(row?.cancels || 0);
    const cancelPart = cancels > 0 ? `·취소 ${cancels.toLocaleString("en-US")}` : "";
    const gmv = Number(row?.gmv || 0);
    const comm = Number(row?.commission || 0);
    const orders = Number(row?.orders || 0);
    const clicks = Number(row?.clicks || 0);
    return `• ${dFmt}: 판매액 <b>${gmv.toLocaleString("en-US")}원</b> / 수익 <b>${comm.toLocaleString("en-US")}원</b> (주문 ${orders.toLocaleString("en-US")}건${cancelPart} · 클릭 ${clicks.toLocaleString("en-US")}회)`;
  });
  return `📈 <b>${heading}</b>\n${lines.join("\n")}`;
}

export function summarizeTopItems(orderRows, clickRows = [], ctagMap = null) {
  const orders = Array.isArray(orderRows) ? orderRows : [];
  const clicks = Array.isArray(clickRows) ? clickRows : [];
  const totalOrderIds = new Set();
  const total = {
    clicks: 0,
    order_rows: 0,
    orders: 0,
    gmv: 0,
    commission: 0,
    direct_gmv: 0,
    basket_gmv: 0,
    direct_rows: 0,
    basket_rows: 0,
  };

  const catMap = new Map();
  const dealMap = new Map();
  const boughtMap = new Map();

  const ensureDeal = (ctag) => {
    if (!dealMap.has(ctag)) {
      dealMap.set(ctag, {
        ctag,
        clicks: 0,
        orderIds: new Set(),
        rows: 0,
        direct_rows: 0,
        basket_rows: 0,
        gmv: 0,
        commission: 0,
        directTitle: "",
        firstTitle: "",
      });
    }
    return dealMap.get(ctag);
  };

  for (const r of clicks) {
    const ctag = String(r?.ctag || "").trim();
    const clk = Number.parseInt(String(r?.click || 0), 10) || 0;
    if (clk <= 0) continue;
    total.clicks += clk;
    const b = ensureDeal(ctag);
    b.clicks += clk;
  }

  for (let idx = 0; idx < orders.length; idx += 1) {
    const it = orders[idx] || {};
    const ctag = String(it?.ctag || "").trim();
    const pid = String(it?.productId || "").trim();
    const oid = String(it?.orderId || `row_${idx}`);
    const qty = Math.max(1, Number.parseInt(String(it?.quantity ?? 1), 10) || 1);
    const gmv = Math.round(Number(it?.gmv || 0) || 0);
    const comm = Math.round(Number(it?.commission || 0) || 0);
    const category = String(it?.categoryName || "기타").trim() || "기타";
    const pname = String(it?.productName || "상품").trim() || "상품";
    const isDirect = Boolean(ctag && pid && ctag === pid);

    total.order_rows += 1;
    totalOrderIds.add(oid);
    total.gmv += gmv;
    total.commission += comm;
    if (isDirect) {
      total.direct_rows += 1;
      total.direct_gmv += gmv;
    } else {
      total.basket_rows += 1;
      total.basket_gmv += gmv;
    }

    if (!catMap.has(category)) {
      catMap.set(category, { category, rows: 0, quantity: 0, gmv: 0, commission: 0, share_pct: 0 });
    }
    const cBucket = catMap.get(category);
    cBucket.rows += 1;
    cBucket.quantity += qty;
    cBucket.gmv += gmv;
    cBucket.commission += comm;

    const dBucket = ensureDeal(ctag);
    dBucket.orderIds.add(oid);
    dBucket.rows += 1;
    dBucket.gmv += gmv;
    dBucket.commission += comm;
    if (isDirect) {
      dBucket.direct_rows += 1;
      if (!dBucket.directTitle) dBucket.directTitle = pname;
    } else {
      dBucket.basket_rows += 1;
    }
    if (!dBucket.firstTitle) dBucket.firstTitle = pname;

    if (!boughtMap.has(pname)) {
      boughtMap.set(pname, { product_name: pname, category, quantity: 0, rows: 0, gmv: 0, commission: 0 });
    }
    const pBucket = boughtMap.get(pname);
    pBucket.quantity += qty;
    pBucket.rows += 1;
    pBucket.gmv += gmv;
    pBucket.commission += comm;
  }

  total.orders = totalOrderIds.size;

  const by_category = Array.from(catMap.values())
    .map((c) => ({
      ...c,
      share_pct: total.gmv > 0 ? Math.max(0, Math.round((c.gmv / total.gmv) * 100)) : 0,
    }))
    .sort((a, b) => b.gmv - a.gmv || b.rows - a.rows);

  const by_trigger_deal = [];
  const by_clicks = [];
  const top_clicked_no_sale = [];
  const sourceAggMap = new Map();

  for (const [ctag, b] of dealMap.entries()) {
    const hit = ctag && ctagMap && typeof ctagMap === "object" ? ctagMap[ctag] : null;
    const is_mapped = Boolean(hit);
    const source = String(hit?.source || "").trim().toLowerCase();
    // 연관(장바구니) 구매 상품명으로 클릭한 원래 링크 이름을 덮어쓰지 않도록 직접구매·매핑 제목만 사용한다.
    const knownTitle = String(hit?.title || b.directTitle || "").trim();
    const title = knownTitle || (ctag ? `외부 링크 #${ctag}` : "출처 미확인");
    const ordersCnt = b.orderIds.size;
    const epc = b.clicks > 0 ? Math.round(b.commission / b.clicks) : 0;
    const entry = {
      ctag,
      title,
      has_known_title: Boolean(knownTitle),
      source,
      is_mapped,
      clicks: b.clicks,
      orders: ordersCnt,
      rows: b.rows,
      direct_rows: b.direct_rows,
      basket_rows: b.basket_rows,
      gmv: b.gmv,
      commission: b.commission,
      epc,
    };
    if (b.gmv > 0 || b.commission > 0 || b.rows > 0) {
      by_trigger_deal.push(entry);
    } else if (b.clicks > 0) {
      top_clicked_no_sale.push(entry);
    }
    if (b.clicks > 0) {
      by_clicks.push(entry);
    }

    const srcKey = source || (is_mapped ? "etc" : "external");
    if (!sourceAggMap.has(srcKey)) {
      sourceAggMap.set(srcKey, {
        source: srcKey,
        deals_clicked: 0,
        clicks: 0,
        orderIds: new Set(),
        gmv: 0,
        commission: 0,
      });
    }
    const sb = sourceAggMap.get(srcKey);
    if (b.clicks > 0) sb.deals_clicked += 1;
    sb.clicks += b.clicks;
    for (const oid of b.orderIds) sb.orderIds.add(oid);
    sb.gmv += b.gmv;
    sb.commission += b.commission;
  }

  by_trigger_deal.sort((a, b) => b.commission - a.commission || b.gmv - a.gmv || b.clicks - a.clicks || b.rows - a.rows);
  by_clicks.sort(
    (a, b) =>
      b.clicks - a.clicks ||
      Number(b.has_known_title) - Number(a.has_known_title) ||
      b.commission - a.commission ||
      b.gmv - a.gmv ||
      Number(b.is_mapped) - Number(a.is_mapped)
  );
  top_clicked_no_sale.sort((a, b) => Number(b.is_mapped) - Number(a.is_mapped) || b.clicks - a.clicks);

  const by_bought_product = Array.from(boughtMap.values()).sort(
    (a, b) => b.gmv - a.gmv || b.quantity - a.quantity || b.rows - a.rows
  );

  const by_source = Array.from(sourceAggMap.values())
    .map((s) => ({
      source: s.source,
      deals_clicked: s.deals_clicked,
      clicks: s.clicks,
      orders: s.orderIds.size,
      gmv: s.gmv,
      commission: s.commission,
    }))
    .sort((a, b) => b.commission - a.commission || b.gmv - a.gmv || b.clicks - a.clicks);

  return {
    total,
    by_category,
    by_trigger_deal,
    by_bought_product,
    by_clicks,
    by_source,
    top_clicked_no_sale,
  };
}

export function formatTopItemsSummaryBlock(
  summary,
  {
    heading = "🏆 실제 잘 팔린 품목 (매출 기준 · 최근 7일)",
    clickHeading = "👆 많이 클릭한 핫딜 (클릭 기준 · 최근 7일)",
    sourceLabelFn = null,
    escFn = null,
  } = {}
) {
  const escape =
    typeof escFn === "function"
      ? escFn
      : (v) => String(v ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
  if (!summary) return "";
  const n = (v) => Number(v || 0).toLocaleString("en-US");
  const sections = [];

  if (Number(summary?.total?.order_rows || 0) > 0) {
    const cleanHeading = String(heading || "🏆 실제 잘 팔린 품목 (매출 기준 · 최근 7일)").replace(/^🏆\s*/, "");
    const salesLines = [`🏆 <b>${escape(cleanHeading)}</b>`];

    const topCats = (summary.by_category || []).slice(0, 4);
    if (topCats.length > 0) {
      const catParts = topCats.map((c) => `${escape(c.category)} ${n(c.gmv)}원(${c.rows}건)`);
      salesLines.push(`• 분야별 매출: ${catParts.join(" · ")}`);
    }

    const topBought = (summary.by_bought_product || []).slice(0, 3);
    topBought.forEach((p, i) => {
      const rawP = String(p.product_name || "상품").trim();
      const truncP = rawP.length > 24 ? `${rawP.slice(0, 23).trimEnd()}…` : rawP;
      const catLabel = String(p.category || "기타").trim() || "기타";
      const qty = Number(p.quantity || 1);
      salesLines.push(
        `  ${i + 1}. ${escape(truncP)} (${escape(catLabel)}) — <b>${n(p.gmv)}원</b> (${n(qty)}개 · 수익 ${n(p.commission)}원)`
      );
    });
    sections.push(salesLines.join("\n"));
  }

  const topClicks = (summary.by_clicks || []).slice(0, 3);
  if (topClicks.length > 0) {
    const cleanClickHeading = String(clickHeading || "👆 많이 클릭한 핫딜 (클릭 기준 · 최근 7일)").replace(/^👆\s*/, "");
    const clickLines = [`👆 <b>${escape(cleanClickHeading)}</b>`];
    topClicks.forEach((d, i) => {
      const rawT = String(d.title || "상품").trim();
      const truncT = rawT.length > 24 ? `${rawT.slice(0, 23).trimEnd()}…` : rawT;
      const srcText = d.source
        ? typeof sourceLabelFn === "function"
          ? sourceLabelFn(d.source)
          : d.source
        : d.is_mapped
        ? "채널"
        : "외부";
      const dr = Number(d.direct_rows || 0);
      const br = Number(d.basket_rows || 0);
      const gmv = Number(d.gmv || 0);
      const outcome =
        dr > 0 && br > 0
          ? `직접구매 ${dr}·다른상품 ${br} → ${n(gmv)}원`
          : dr > 0
          ? `직접구매 ${dr} → ${n(gmv)}원`
          : br > 0
          ? `다른상품 ${br} → ${n(gmv)}원`
          : "구매 없음";
      clickLines.push(
        `  ${i + 1}. ${escape(truncT)} (${escape(srcText)}) — <b>${n(d.clicks)}클릭</b> (${outcome})`
      );
    });
    sections.push(clickLines.join("\n"));
  }

  return sections.join("\n\n");
}
