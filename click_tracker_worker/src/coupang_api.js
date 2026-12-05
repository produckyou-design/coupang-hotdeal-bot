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

export async function coupangRequest(env, method, path, params = null, data = null) {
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

  const url = `${COUPANG_DOMAIN}${path}${queryString ? `?${queryString}` : ""}`;
  const jsonBody = data ? JSON.stringify(data) : undefined;
  let lastErr = null;

  for (let attempt = 0; attempt < 2; attempt += 1) {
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
      if (response.status === 429 || (response.status >= 500 && response.status < 600)) {
        const errTxt = (await response.text()).slice(0, 200);
        lastErr = new Error(`HTTP ${response.status}: ${errTxt}`);
        if (attempt === 0) {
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
      if (String(err?.message || "").includes("401")) {
        throw err;
      }
      lastErr = err;
      if (attempt === 0) {
        await new Promise((resolve) => setTimeout(resolve, 400));
      }
    }
  }

  throw new Error(`쿠팡 API 실패 (${path}): ${lastErr?.message || lastErr}`);
}

export async function searchProducts(env, keyword, limit = 10, subId = "") {
  const params = { keyword, limit };
  if (subId) params.subId = subId;
  return coupangRequest(
    env,
    "GET",
    "/v2/providers/affiliate_open_api/apis/openapi/products/search",
    params
  );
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
    if (s.includes("dealbago")) return ["telegram", "딜바고"];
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
