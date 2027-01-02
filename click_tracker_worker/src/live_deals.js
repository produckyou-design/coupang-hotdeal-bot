import { isMeasuredBasis, isTossOwnMeasuredBasis, formatShortBasis, formatPriceConditionLabel, parsePriceConditionFromCaption } from "./price_basis.js";
import { topicFor } from "./deal_topics.js";

export const OFFICIAL_COUPANG_URL_RE = /^https:\/\/link\.coupang\.com\/(?:a\/[A-Za-z0-9_-]+|re\/AFFSDP\?)/;
export const OFFICIAL_TOSS_URL_RE = /^https:\/\/(?:toss\.shopping|toss\.im)\/(?:_m\/[A-Za-z0-9_-]+|t\/\d+\?.*referrer=affiliate)/;
export const OFFICIAL_DISCLOSURE = "이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다.";
export const TOSS_OFFICIAL_DISCLOSURE = "이 콘텐츠는 토스쇼핑 쉐어링크 활동의 일환으로, 링크를 통한 구매가 발생하면 일정 수수료를 지급받습니다.";
export const TOP_DISCLOSURE_HTML = `<blockquote><b>📢 ${OFFICIAL_DISCLOSURE}</b></blockquote>`;
export const TOSS_TOP_DISCLOSURE_HTML = `<blockquote><b>📢 ${TOSS_OFFICIAL_DISCLOSURE}</b></blockquote>`;
export const DUAL_TOP_DISCLOSURE_HTML = `<blockquote><b>📢 ${OFFICIAL_DISCLOSURE}</b>\n<b>📢 ${TOSS_OFFICIAL_DISCLOSURE}</b></blockquote>`;

const CATEGORY_ORDER = [
  ["food", "🥫 식품·음료"],
  ["living", "🧻 생활·욕실"],
  ["it", "🔌 가전·IT"],
  ["clothes", "👕 의류·잡화"],
  ["beauty", "✨ 뷰티"],
  ["etc", "📦 기타"],
];

const CATEGORY_LABELS = new Map(CATEGORY_ORDER);

function escHtml(raw) {
  return String(raw ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export function isOfficialCoupangUrl(rawUrl) {
  return OFFICIAL_COUPANG_URL_RE.test(String(rawUrl || "").trim());
}

export function isOfficialTossUrl(rawUrl) {
  return OFFICIAL_TOSS_URL_RE.test(String(rawUrl || "").trim());
}

const EXPLICIT_BEAUTY_RE = /(?:선|썬|수분|핸드|바디|아이|시카|보습|영양|재생|미백|탄력|진정|톤업|비비|cc|bb)\s*크림|선쿠션|선스틱|클렌징|파운데이션|립스틱|립틴트|립밤|마스카라|아이섀도|마스크\s*팩|토너\s*패드|토너|쿠션\s*팩트|바세린|멀티밤|시카밤|시카플라스트|향수|세럼|앰플|로션|미스트|아이브로우|블러셔|컨실러|화장품|스킨케어|메이크업|레티놀|(?:메이크업|화장품|코스메틱|뷰티)\s*파우치/i;
const PET_HINT_RE = /강아지|고양이|반려\s*[견묘동]|애견|애묘|캣타워|배변\s*패드|고양이\s*모래/;
const FOOD_PRIORITY_RE = /치토스|콘칲|콘칩|연두|프링글스|웰치스|오렌지주스|착즙|다이제|닥터유|비쵸비|칸쵸|롯데웰푸드|마카다미아|애사비|소다|에이드|미닛메이드|코코팜|빅토리아|토레타|몽쉘|생크림|휘핑크림|슈크림|아이스크림|크림치즈|크림빵|까르보나라|케이크|케익|초코파이|오예스|카스타드|티라미수|마카롱|와플|도넛|푸딩|단팥빵|콩물|국산콩|유정란|백색란|동물복지란|훈제란|구운란|특란|골드파인|파인애플|델몬트|오렌지|망고|키위|복숭아|블루베리|샤인머스켓|자두|체리|포도|레몬|수박|멜론|참외|곶감|아보카도|올리브유|식용유|카놀라유|참기름|들기름|육수|다시팩|다시다|간장게장|양념게장|게장|카레|생강청|유자청|레몬청|자몽청|과일청|매실청|분유|앱솔루트|압타밀|산양분유|(?:생|아이스|휘핑|슈|커스터드|바닐라|초코|버터|딸기|밀크|우유|치즈|연유|사워|코코넛|땅콩|헤이즐넛|쿠키앤|요거트)\s*크림|크림\s*(?:치즈|스프|파스타|빵|우동|소스|케이크|케익|파이|쿠키|비스킷|샌드|와플|롤|도넛|라떼|커피|소다|리조또|떡볶이|카레|슨)/;
const POLLUTED_SHORT_TITLE_RE = /함께해서\s*즐거워지는\s*곳|^(?:시티|CITY)\s*[-–—|:]/iu;

export function mapDisplayCategory(rawCategory, title) {
  const t = String(title || "");
  if (/위생롤백|위생백|롤백|지퍼백|물약병|공병|마이비데|비데\s*티슈|저울|탈취제|찜기|조리도구/.test(t)) return "living";
  if (/화장대|책상|의자|스툴|협탁|테이블/.test(t) && !/캠핑\s*(?:의자|체어|테이블)/.test(t)) return "living";
  if (!PET_HINT_RE.test(t) && !EXPLICIT_BEAUTY_RE.test(t) && FOOD_PRIORITY_RE.test(t)) return "food";
  const [parent] = topicFor(rawCategory, title);
  if (parent === "food") return "food";
  if (parent === "living" || parent === "baby" || parent === "pet" || parent === "interior") return "living";
  if (parent === "it" || parent === "kitchen" || parent === "auto") return "it";
  if (parent === "clothes") return "clothes";
  if (parent === "beauty") return "beauty";
  if (/딸기|사과|소스|돈까스|음료|포카리|토마토|과자|초코|비타|스낵|국물|멸치|크리스피|고구마|사이다|콜라|라면|만두|생수|커피|우유|두유|콩물|국산콩|유정란|백색란|동물복지란|훈제란|구운란|특란|골드파인|파인애플|델몬트|오렌지|망고|키위|복숭아|블루베리|샤인머스켓|자두|체리|포도|레몬|수박|멜론|참외|곶감|아보카도|올리브유|식용유|카놀라유|참기름|들기름|육수|다시팩|다시다|간장게장|양념게장|게장|단팥빵|카레|김치|유산균|영양제|삼겹|갈비|한돈|불고기|통닭|닭갈비|자몽|굴소스|링귀니|비스킷|쿠키|파이|빵|카스테라|오리온|크라운|해태|농심|오뚜기|삼양|팔도|빙그레|비비고|햇반|탄산|몽쉘|케이크|케익|생크림|휘핑크림|슈크림|아이스크림|크림치즈|카스타드|오예스|초코파이|티라미수|와플|도넛|생강청|유자청|레몬청|자몽청|과일청|매실청|분유|앱솔루트|압타밀|산양분유/.test(t)) return "food";
  if (/선크림|선스틱|스킨|로션|세럼|(?<!생|아이스|휘핑|슈|커스터드|바닐라|초코|버터|딸기|밀크|우유|치즈|연유|사워|코코넛)크림(?!\s*(?:치즈|스프|파스타|빵|우동|소스|케이크|케익|파이|쿠키|비스킷|샌드|와플|롤|도넛|라떼|커피|소다|리조또|떡볶이|카레|슨))|쿠션|클렌징|샴푸|트리트먼트|마스크팩|립틴트|립스틱|향수|데오|바디|뷰티|메이크업|레티놀|(?:메이크업|화장품|코스메틱|뷰티)\s*파우치/.test(t)) return "beauty";
  if (/점퍼|자켓|패딩|슬리퍼|운동화|스니커즈|티셔츠|바지|슬랙스|양말|속옷|가방|백팩|모자|복대|골프|아동화|의류|신발|넥워머|목토시|목도리|머플러|비니/.test(t)) return "clothes";
  if (/이어폰|충전기|보조배터리|키보드|마우스|모니터|노트북|패드|카메라|청소기|드라이기|고데기|매직기|면도기|선풍기|가습기|가전|블루투스|스피커|led/i.test(t)) return "it";
  if (/의자|스툴|협탁|테이블|매트리스|침대|수납|베개|이불|쿠션|램프|전구|수세미|세제|휴지|물티슈|기저귀|청소|욕실|행거|보관함|과실주|용기|박스|프라이팬|냄비|테팔|매직핸즈|궁중팬|에그팬|그릴팬|세트\s*팬|접시|인테리어/.test(t)) return "living";
  const rawLow = String(rawCategory || "").trim().toLowerCase();
  if (CATEGORY_LABELS.has(rawLow)) return rawLow;
  return "etc";
}

function parseCaptionFallback(caption, idx, itemCount) {
  const text = String(caption || "");
  if (!text) return { salePrice: 0, discountRate: 0, shippingLabel: "", comparisonLabel: "", priceCondition: "" };
  let block = text;
  if (itemCount > 1) {
    const marker = new RegExp(`<b>\\s*${idx + 1}[\\uFE0F\\u20E3]*([\\s\\S]*?)(?=<b>\\s*${idx + 2}[\\uFE0F\\u20E3]*|<i>※|확인 시각:|$)`);
    const m = marker.exec(text);
    if (m) block = m[0];
  }
  const mPrice = /→\s*(?:<b>)?([\d,]+)원(?:<\/b>)?/.exec(block) || /(?:<b>)?([\d,]+)원(?:<\/b>)?/.exec(block);
  const salePrice = mPrice ? Number.parseInt(mPrice[1].replaceAll(",", ""), 10) || 0 : 0;
  const mDisc = /(?:<b>)?(\d{1,2})%↓/.exec(block);
  const discountRate = mDisc ? Number.parseInt(mDisc[1], 10) || 0 : 0;
  let shippingLabel = "";
  const mPaidShip = /배송비\s*[\d,]+원/.exec(block);
  if (block.includes("로켓프레시 · 와우 15,000원 이상 무료배송")) shippingLabel = "로켓프레시 · 와우 15,000원 이상 무료배송";
  else if (block.includes("로켓프레시 · 와우 무료배송")) shippingLabel = "로켓프레시 · 와우 무료배송";
  else if (block.includes("로켓프레시")) shippingLabel = "로켓프레시 · 와우 15,000원 이상 무료배송";
  else if (block.includes("로켓와우 무료배송")) shippingLabel = "로켓와우 무료배송";
  else if (block.includes("로켓 무료배송")) shippingLabel = "로켓 무료배송";
  else if (block.includes("와우 무료배송")) shippingLabel = "와우 무료배송";
  else if (mPaidShip) shippingLabel = mPaidShip[0];
  else if (block.includes("조건부 무료배송")) shippingLabel = "조건부 무료배송";
  else if (block.includes("조건부 무료")) shippingLabel = "조건부 무료";
  else if (block.includes("무료배송")) shippingLabel = "무료배송";
  else if (block.includes("로켓배송")) shippingLabel = "로켓배송";

  let comparisonLabel = "";
  const COMP_BASIS_PAT = "(3주 평균|30일 평균|최근 \\d{1,3}일 관측 평균|최근 \\d{1,2}일 관측 중앙값|\\d{1,3}일 평균|관측 평균|30일 관측 중앙값|이전 관측 중앙값|30일 중앙값|동종 평균단가)";
  const mComp = new RegExp(`${COMP_BASIS_PAT}\\s*(?:[\\d,]+원\\s*)?(?:<s>|대비|보다)`).exec(block);
  if (mComp) {
    comparisonLabel = mComp[1];
  } else if (itemCount === 1) {
    const mHdrComp = new RegExp(`\\[${COMP_BASIS_PAT}(?:\\s*[\\d,]+원)?(?:보다| 대비)`).exec(text);
    if (mHdrComp) comparisonLabel = mHdrComp[1];
  }
  const priceCondition = parsePriceConditionFromCaption(block);
  return { salePrice, discountRate, shippingLabel, comparisonLabel, priceCondition };
}

function buildChannelPostUrl(chatId, messageId) {
  const ch = String(chatId || "").trim();
  const mid = Number(messageId || 0);
  if (!ch.startsWith("@") || mid <= 0) return "";
  return `https://t.me/${ch.slice(1)}/${mid}`;
}

function cleanBoardTitle(rawFullTitle, maxLen = 28) {
  let text = String(rawFullTitle || "").replace(/\s+/g, " ").trim();
  if (!text) return "";
  // 사이트 홍보 접두사(예: "함께해서 즐거워지는곳 - 시티 - ") 및 선두 괄호 접두사 제거
  for (let i = 0; i < 2; i += 1) {
    const cleaned = text
      .replace(/^(?:함께해서\s*즐거워지는\s*곳\s*[-–—|:]\s*)?(?:시티|CITY)\s*[-–—|:]\s*/iu, "")
      .replace(/^\[[^\]]{1,12}\]\s*/u, "")
      .replace(/^[^)]{1,12}\)\s*/u, "")
      .trim();
    if (cleaned === text) break;
    text = cleaned;
  }
  text = text
    .replace(
      /^(?:(?:역대가|역대\s*최저(?:가)?|역대급|최저가|초특가|꿀딜|핫딜|끌올|재입고|가격\s*인하|특가)(?:[?!？！~:\-/·|,\)\s]+|$))+/iu,
      ""
    )
    .replace(/\s+/g, " ")
    .trim();
  if (!text) return String(rawFullTitle || "").trim();

  // 브랜드+제조사 중복(예: "유한락스 유한양행") 및 연속 중복 토큰 축약
  text = text.replace(/\b유한락스\s+유한양행\b/g, "유한락스").replace(/(\S+)\s+\1(?=\s|$)/g, "$1");

  // '+' 수량 세트(예: "한돈 삼겹살 500g + 목살 500g", "딸기 2봉 + 블루베리 1봉 1세트")는 중복 규격을 제거·절단하지 않고 보존
  if (text.includes("+")) {
    const plusNorm = text.replace(/,\s*/g, " ").replace(/\s*\+\s*/g, " + ").replace(/\s+/g, " ").trim();
    const segs = plusNorm.split(" + ").map((s) => s.trim()).filter(Boolean);
    const segSpecRe = /\d+(?:\.\d+)?\s*(?:kg|g|ml|mL|L|l|개입|개|매|팩|입|봉|병|캔|롤|포|캡슐|구|정|박스|마리)(?![가-힣a-zA-Z])/;
    const quantCnt = segs.filter((s) => segSpecRe.test(s)).length;
    if (segs.length >= 2 && quantCnt >= 2) {
      const lastTokens = segs[segs.length - 1].split(/\s+/);
      if (lastTokens.length >= 2 && /^(?:1세트|1박스|1묶음)$/.test(lastTokens[lastTokens.length - 1]) && segSpecRe.test(lastTokens.slice(0, -1).join(" "))) {
        lastTokens.pop();
        segs[segs.length - 1] = lastTokens.join(" ");
      }
      const joinedSpaced = segs.join(" + ");
      if (joinedSpaced.length <= maxLen) return joinedSpaced;
      const joinedCompact = segs.join("+");
      if (joinedCompact.length <= maxLen) return joinedCompact;
      const trimmedSegs = segs.map((s) => s.replace(/\s+(?:듬뿍|프리미엄|국내산|오리지널|인기|추천|신상|한정|특가|더|강력한)(?=\s|$)/g, "").replace(/\s+/g, " ").trim());
      const joinedTrimmed = trimmedSegs.join("+");
      if (joinedTrimmed.length <= Math.max(maxLen, 32)) return joinedTrimmed;
      return `${joinedTrimmed.slice(0, Math.max(maxLen, 32) - 1).trimEnd()}…`;
    }
  }

  // 규격 토큰(용량/수량) 추출 후 끝에 보존
  const specRe = /\d+(?:\.\d+)?\s*(?:kg|g|ml|mL|L|l|개입|개|매|팩|입|봉|병|캔|롤|포|캡슐|구|정|박스|마리)(?![가-힣a-zA-Z])/g;
  const specMatches = [];
  for (const m of text.matchAll(specRe)) {
    const norm = m[0].replace(/\s+/g, "");
    if (!specMatches.includes(norm)) specMatches.push(norm);
  }
  const keepSpecs = specMatches.slice(-2);
  const specSuffix = keepSpecs.join(" ");

  // 쉼표 기반 쿠팡 상품명 정리 ("브랜드 상품명, 2개, 900ml" -> "브랜드 상품명 900ml 2개")
  const baseOnly = text
    .replace(/,\s*/g, " ")
    .replace(specRe, " ")
    .replace(/\s+/g, " ")
    .trim();

  const candidateFull = `${baseOnly}${specSuffix ? ` ${specSuffix}` : ""}`.trim();
  if (candidateFull.length <= maxLen && baseOnly) return candidateFull;
  if (!baseOnly) return specSuffix.slice(0, maxLen);

  const reserve = specSuffix ? specSuffix.length + 1 : 0;
  const budget = Math.max(6, maxLen - reserve);
  let cut = baseOnly;
  if (cut.length > budget) {
    const sliced = cut.slice(0, budget + 1);
    const lastSp = sliced.lastIndexOf(" ");
    if (lastSp >= 4) {
      cut = sliced.slice(0, lastSp).trim();
    } else {
      cut = baseOnly.slice(0, budget).trim();
    }
  }
  // 끝의 조사/수식어 잔재 정리
  cut = cut.replace(/\s+(?:용|형|의|및|과|와|을|를|은|는|이|가|로|으로)$/u, "").trim();
  if (!cut) cut = baseOnly.slice(0, budget).trim();
  return `${cut}${specSuffix ? ` ${specSuffix}` : ""}`.trim();
}

function formatCompactUnitInfo(rawUnit) {
  const txt = String(rawUnit || "").replace(/<[^>]+>/g, "").replace(/\s+/g, " ").trim();
  if (!txt) return "";
  const m = /(?<!\d)(?:100g|100ml|100매|100장|1kg|1L|1?(?:개|매|장|봉|병|캔|롤|포|팩|캡슐|마리|정|알|구|입|통|박스))당\s*[\d,]+원/i.exec(txt);
  return m ? m[0] : (txt.length <= 16 ? txt : "");
}

function shortenLabel(raw, maxLen = 22) {
  const clean = String(raw || "")
    .replace(/\s+/g, " ")
    .trim();
  if (clean.length <= maxLen) return clean;
  return `${clean.slice(0, Math.max(1, maxLen - 1)).trimEnd()}…`;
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

function formatKstDate(isoOrMs) {
  const ms = typeof isoOrMs === "number" ? isoOrMs : Date.parse(String(isoOrMs || ""));
  if (!Number.isFinite(ms)) return "";
  const kst = new Date(ms + 9 * 3600 * 1000);
  return `${kst.getUTCFullYear()}-${String(kst.getUTCMonth() + 1).padStart(2, "0")}-${String(kst.getUTCDate()).padStart(2, "0")}`;
}

export async function queryActiveChannelDeals(env, { hours = 24, limit = 100, nowMs = Date.now() } = {}) {
  const safeHours = Math.max(1, Math.min(72, Number(hours) || 24));
  const safeLimit = Math.max(1, Math.min(100, Number(limit) || 100));
  const safeNowMs = Number.isFinite(Number(nowMs)) ? Number(nowMs) : Date.now();
  const todayKst = formatKstDate(safeNowMs);
  const cutoffIso = new Date(safeNowMs - safeHours * 3600 * 1000).toISOString();
  const linksCutoffIso = new Date(safeNowMs - (safeHours + 24) * 3600 * 1000).toISOString();
  const channelId = resolvePublicChannel(env);

  const safeQueryAll = (sql, ...params) => {
    try {
      return Promise.resolve(env.DB.prepare(sql).bind(...params).all()).catch(() => ({ results: [] }));
    } catch {
      return Promise.resolve({ results: [] });
    }
  };
  const [postsRes, linksRes, reactionsRes] = await Promise.all([
    safeQueryAll(
      `SELECT message_id, chat_id, caption, items_json, all_closed, posted_at
       FROM posted_messages
       WHERE chat_id = ? AND all_closed = 0 AND posted_at >= ?
       ORDER BY posted_at DESC
       LIMIT 200`,
      channelId,
      cutoffIso
    ),
    safeQueryAll(
      `SELECT code, target_url, deal_id, product_id, source, title, sale_price, discount_rate, shipping_label, unit_info, created_at
       FROM links
       WHERE created_at >= ? AND COALESCE(source, '') != 'user_watch_diag'
       ORDER BY created_at DESC
       LIMIT 250`,
      linksCutoffIso
    ),
    safeQueryAll(
      `SELECT message_id, positive_count, negative_count, total_count
       FROM post_reactions
       WHERE updated_at >= ?`,
      cutoffIso
    ),
  ]);

  const byDealId = new Map();
  const byProductId = new Map();
  for (const row of linksRes?.results || []) {
    const did = String(row?.deal_id || "").trim();
    const pid = String(row?.product_id || "").trim();
    if (did && !byDealId.has(did)) byDealId.set(did, row);
    if (pid && !byProductId.has(pid)) byProductId.set(pid, row);
  }
  const reactionsByMsgId = new Map();
  for (const row of reactionsRes?.results || []) {
    const mid = Number(row?.message_id || 0);
    if (mid > 0) {
      reactionsByMsgId.set(mid, {
        positive: Math.max(0, Number(row?.positive_count || 0)),
        negative: Math.max(0, Number(row?.negative_count || 0)),
      });
    }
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
      if (it.price_mismatch === true || String(it.price_check_status || "").toLowerCase() === "mismatch") {
        continue;
      }
      const quotedPrice = Number(it.quoted_price || 0);
      const origPrice = Number(it.orig_price || 0);
      if (quotedPrice >= 1000 && origPrice > 0 && quotedPrice >= origPrice) continue;

      const dealId = String(it.deal_id || "").trim();
      const productId = String(it.product_id || "").trim();
      const linkRow = (dealId && byDealId.get(dealId)) || (productId && byProductId.get(productId)) || null;

      const source = String(it.source || linkRow?.source || "").trim().toLowerCase();
      const dealEndAt = String(it.deal_end_at || "").trim();
      const endsToday = Boolean(it.ends_today);
      const postedKst = formatKstDate(post.posted_at);
      if (dealEndAt) {
        const endMs = Date.parse(dealEndAt);
        if (Number.isFinite(endMs) && safeNowMs > endMs) continue;
      }
      if ((source === "goldbox_auto" || source === "goldbox") && postedKst && todayKst && postedKst !== todayKst) {
        continue;
      }
      if (endsToday && !dealEndAt && postedKst && todayKst && postedKst !== todayKst) {
        continue;
      }

      const candidateUrl = [it.deeplink, linkRow?.target_url].find(
        (u) => isOfficialCoupangUrl(u) || isOfficialTossUrl(u)
      );
      if (!candidateUrl) continue;
      const mall = isOfficialTossUrl(candidateUrl) || String(it.mall || "").trim().toLowerCase() === "toss"
        ? "toss"
        : "coupang";

      const rawTitle = String(it.clean_title || linkRow?.title || it.short_title || "").trim();
      if (!rawTitle) continue;
      const title = cleanBoardTitle(rawTitle, 28) || rawTitle;

      const dedupKey = productId || dealId || title.toLowerCase();
      if (seenKeys.has(dedupKey)) continue;

      const fallback = parseCaptionFallback(post.caption, idx, items.length);
      const salePrice = Number(it.sale_price || 0) || Number(linkRow?.sale_price || 0) || fallback.salePrice;
      if (quotedPrice >= 1000 && salePrice >= 1000 && quotedPrice >= Math.round(salePrice * 1.15)) {
        continue;
      }
      seenKeys.add(dedupKey);
      const discountRate =
        Number(it.discount_rate || 0) || Number(linkRow?.discount_rate || 0) || fallback.discountRate;
      const shippingLabel = String(
        it.shipping_label || linkRow?.shipping_label || fallback.shippingLabel || ""
      ).trim();
      let shippingFee = Math.max(0, Number(it.shipping_fee || 0) || 0);
      if (shippingFee <= 0 && shippingLabel) {
        const mShipFee = /배송비\s*([\d,]+)\s*원/.exec(shippingLabel);
        if (mShipFee) shippingFee = Number.parseInt(mShipFee[1].replaceAll(",", ""), 10) || 0;
      }
      const totalPrice = salePrice > 0 ? salePrice + shippingFee : 0;
      const priceCondition = String(it.price_condition || fallback.priceCondition || "").trim();
      const priceConditionLabel = formatPriceConditionLabel(priceCondition);
      const comparisonLabel = String(it.comparison_label || fallback.comparisonLabel || "").trim();
      const rawImg = String(it.img_url || "").trim();
      const imgUrl = /^https:\/\/(?:[^/]+\.coupangcdn\.com\/|cdn\.dealbago\.com\/coupang\/|cdn\.jirum-alarm\.com\/community\/toss\/|(?:static|image)\.toss\.im\/)/i.test(rawImg) ? rawImg : "";
      const unitInfo = String(it.unit_info || linkRow?.unit_info || "").trim();
      const rawCat = it.broad_field || it.category;
      const category = mapDisplayCategory(rawCat, rawTitle);
      const [topicParent, topicCode] = topicFor(rawCat, rawTitle);

      const react = reactionsByMsgId.get(Number(post.message_id || 0)) || { positive: 0, negative: 0 };
      const rawShort = String(it.short_title || "").trim();
      const safeShort = rawShort && !POLLUTED_SHORT_TITLE_RE.test(rawShort) ? rawShort : "";
      deals.push({
        deal_id: dealId,
        product_id: productId,
        item_idx: idx,
        raw_title: rawTitle,
        title,
        board_title: title,
        short_title: safeShort || shortenLabel(title, 20),
        legacy_short_title: safeShort || shortenLabel(title, 20),
        category,
        category_label: CATEGORY_LABELS.get(category) || "📦 기타",
        topic_parent: topicParent || (["food", "living", "it", "clothes", "beauty"].includes(category) ? category : ""),
        topic_code: topicCode || "",
        orig_price: origPrice,
        sale_price: salePrice,
        shipping_fee: shippingFee,
        total_price: totalPrice,
        discount_rate: discountRate,
        comparison_label: comparisonLabel,
        comparison_price: Number(it.comparison_price || 0),
        own_obs_days: Number(it.own_obs_days || 0),
        review_score: Number(it.review_score || 0),
        review_count: Number(it.review_count || 0),
        shipping_label: shippingLabel,
        price_condition: priceCondition,
        price_condition_label: priceConditionLabel,
        unit_info: unitInfo,
        img_url: imgUrl,
        source,
        mall,
        url: String(candidateUrl).trim(),
        message_id: Number(post.message_id || 0),
        channel_post_url: buildChannelPostUrl(post.chat_id, post.message_id),
        posted_at: String(post.posted_at || "").trim(),
        ends_today: endsToday,
        deal_end_at: dealEndAt,
        positive_reactions: react.positive,
        negative_reactions: react.negative,
      });

      if (deals.length >= safeLimit) return deals;
    }
  }

  return deals;
}

function plainTextUtf16Length(htmlText) {
  return String(htmlText || "")
    .replace(/<[^>]+>/g, "")
    .replaceAll("&amp;", "&")
    .replaceAll("&lt;", "<")
    .replaceAll("&gt;", ">")
    .replaceAll("&quot;", '"')
    .replaceAll("&#39;", "'")
    .length;
}

function countHtmlEntities(htmlText) {
  return (String(htmlText || "").match(/<(?:a|b|i|s|u|code|pre|blockquote)\b/gi) || []).length;
}

export function buildLiveBoardPayload(deals, env, nowDate = new Date(), { useV4 = true } = {}) {
  const botUsername = resolveBotUsername(env);
  const publicChannel = resolvePublicChannel(env);
  const todayKst = formatKstDate(nowDate.getTime());
  const isGoldboxSource = (d) => {
    const src = String(d?.source || "").trim().toLowerCase();
    return src === "goldbox_auto" || src === "goldbox";
  };
  const isExpiredGoldbox = (d) => {
    if (!isGoldboxSource(d)) return false;
    const pKst = formatKstDate(d?.posted_at);
    return Boolean(pKst && todayKst && pKst !== todayKst);
  };
  const isGoldboxItem = (d) => isGoldboxSource(d) && !isExpiredGoldbox(d);
  const list = (Array.isArray(deals) ? deals : []).filter((d) => !isExpiredGoldbox(d));
  const hm = formatKstHm(nowDate.getTime()) || "00:00";

  const boardScore = (d) =>
    Number(d.discount_rate || 0)
    + Math.min(20, Math.max(0, Number(d.positive_reactions || 0)) * 5)
    - Math.min(25, Math.max(0, Number(d.negative_reactions || 0)) * 10);

  const sortDeals = (arr) => {
    arr.sort((a, b) => (boardScore(b) - boardScore(a)) || (Number(b.discount_rate || 0) - Number(a.discount_rate || 0)) || (b.message_id - a.message_id));
  };

  const renderItemLine = (d, compactMode, fpParts, sectionTag = "") => {
    const isToss = String(d.mall || "").trim().toLowerCase() === "toss" || isOfficialTossUrl(d.url);
    const titleMax = compactMode ? (isToss ? 18 : 22) : (useV4 ? 28 : 20);
    const rawDisplayTitle = (useV4 || compactMode)
      ? (cleanBoardTitle(d.raw_title || d.board_title || d.title || d.short_title, titleMax) || shortenLabel(d.title || d.short_title, titleMax))
      : shortenLabel(d.legacy_short_title || d.short_title || d.title, 20);
    const displayTitle = isToss && !rawDisplayTitle.startsWith("[토스]")
      ? `[토스] ${rawDisplayTitle}`
      : rawDisplayTitle;
    const priceParts = [];
    const discRate = Number(d.discount_rate || 0);
    const compLabel = String(d.comparison_label || "").trim();
    const saleP = Number(d.sale_price || 0);
    const shipFee = Math.max(0, Number(d.shipping_fee || 0) || 0);
    const totalP = saleP > 0 ? saleP + shipFee : 0;
    const hasOwnTossMeas = isToss && isTossOwnMeasuredBasis(compLabel);
    const hasMeas = !isToss && isMeasuredBasis(compLabel);
    const hasOrig = Number(d.orig_price || 0) > totalP && totalP > 0;
    const showDisc = isToss
      ? (hasOwnTossMeas && discRate > 0)
      : (discRate > 0 && (hasMeas || (hasOrig && discRate < 50)));
    if (showDisc) {
      if (isToss) {
        priceParts.push(`${formatShortBasis(compLabel)} 대비 ${discRate}%↓`);
      } else {
        priceParts.push(hasMeas ? `${compLabel} 대비 ${discRate}%↓` : `정가대비 ${discRate}%↓`);
      }
    }
    if (saleP > 0) {
      priceParts.push(shipFee > 0 ? `총 ${totalP.toLocaleString("en-US")}원` : `${saleP.toLocaleString("en-US")}원`);
    }
    const compactUnit = (useV4 && !compactMode) ? formatCompactUnitInfo(d.unit_info) : "";
    const unitSuffix = compactUnit ? ` (${escHtml(compactUnit)})` : "";
    const condLabel = isToss ? "" : formatPriceConditionLabel(d.price_condition || d.price_condition_label);
    const condSuffix = condLabel ? ` · ${escHtml(condLabel)}` : "";
    const priceText = escHtml(priceParts.join(" "));
    const priceSuffix = priceParts.length > 0
      ? (compactMode ? ` · ${priceText}${unitSuffix}${condSuffix}` : ` · <b>${priceText}</b>${unitSuffix}${condSuffix}`)
      : condSuffix;
    const shipLabel = compactMode ? "" : String(d.shipping_label || "").trim();
    const shipSuffix = shipLabel ? ` · ${escHtml(shipLabel)}` : "";
    const postHref = String(d.channel_post_url || "").trim() || buildChannelPostUrl(publicChannel, d.message_id);
    const titlePart = postHref
      ? `<a href="${escHtml(postHref)}">${escHtml(displayTitle)}</a>`
      : escHtml(displayTitle);
    const secKey = sectionTag || d.category;
    fpParts.push(`${d.message_id}:${d.product_id}:${isToss ? "toss" : "cp"}:${secKey}:${saleP}:${shipFee}:${discRate}:${compLabel}:${compactUnit}:${condLabel}:${shipLabel}:${displayTitle}:${postHref}`);
    return `• ${titlePart}${priceSuffix}${shipSuffix}`;
  };

  const renderBoard = (items, compactMode) => {
    const goldboxItems = [];
    const regularItems = [];
    for (const d of items) {
      if (isGoldboxItem(d)) goldboxItems.push(d);
      else regularItems.push(d);
    }
    sortDeals(goldboxItems);

    const buckets = new Map(CATEGORY_ORDER.map(([k]) => [k, []]));
    for (const d of regularItems) {
      const key = buckets.has(d.category) ? d.category : "etc";
      buckets.get(key).push(d);
    }
    for (const arr of buckets.values()) {
      sortDeals(arr);
    }

    const bodySections = [];
    const fpParts = [];
    const shownCount = items.length;

    if (shownCount === 0) {
      bodySections.push("현재 진행 중인 핫딜을 정리하고 있어요. 새 특가가 올라오면 자동으로 채워집니다.");
    } else {
      if (goldboxItems.length > 0) {
        const gbLines = ["<b>🌟 오늘의 골드박스 (오늘 마감)</b>"];
        for (const d of goldboxItems) {
          gbLines.push(renderItemLine(d, compactMode, fpParts, "goldbox"));
        }
        bodySections.push(gbLines.join("\n"));
      }
      for (const [key, label] of CATEGORY_ORDER) {
        const pick = buckets.get(key) || [];
        if (pick.length === 0) continue;
        const lines = [`<b>${escHtml(label)}</b>`];
        for (const d of pick) {
          lines.push(renderItemLine(d, compactMode, fpParts, key));
        }
        bodySections.push(lines.join("\n"));
      }
    }

    const headerTitle =
      shownCount > 0
        ? `🔥 <b>실시간 진행 핫딜 ${shownCount}건 (${hm}) - 클릭시 이동</b>`
        : `🔥 <b>실시간 진행 핫딜 모음 (${hm}) - 클릭시 이동</b>`;
    const guideLine = "\n💡 <i>품절·가격원복 자동 제외 · 쿠팡·토스 오늘 핫딜은 아래 버튼으로 따로 보세요.</i>";
    const text =
      `${headerTitle}\n` +
      `<i>최근 24시간 · 상품명 터치 시 이미지가 있는 해당 게시물로 이동</i>\n\n` +
      `${bodySections.join("\n\n")}` +
      `${guideLine}`;

    return {
      text,
      fpParts,
      shown: shownCount,
      utf16: plainTextUtf16Length(text),
      entities: countHtmlEntities(text),
    };
  };

  let working = list.slice();
  let compactMode = working.length > 40;
  let rendered = renderBoard(working, compactMode);

  if (!compactMode && (rendered.utf16 > 3950 || rendered.entities > 95)) {
    compactMode = true;
    rendered = renderBoard(working, compactMode);
  }

  const isTossItem = (d) => String(d?.mall || "").trim().toLowerCase() === "toss" || isOfficialTossUrl(d?.url);
  const postedSortKey = (d) => {
    const ms = Date.parse(String(d?.posted_at || ""));
    return Number.isFinite(ms) ? ms : 0;
  };
  const findOldestDropIdx = (predicate) => {
    let dropIdx = -1;
    let oldestKey = Infinity;
    let oldestMid = Infinity;
    for (let i = 0; i < working.length; i += 1) {
      if (!predicate(working[i])) continue;
      const pk = postedSortKey(working[i]);
      const mid = Number(working[i]?.message_id || 0);
      if (pk < oldestKey || (pk === oldestKey && mid < oldestMid)) {
        oldestKey = pk;
        oldestMid = mid;
        dropIdx = i;
      }
    }
    return dropIdx;
  };
  while (working.length > 0 && (rendered.utf16 > 3950 || rendered.entities > 95)) {
    let dropIdx = findOldestDropIdx((d) => isTossItem(d));
    if (dropIdx === -1) dropIdx = findOldestDropIdx((d) => !isGoldboxItem(d));
    if (dropIdx === -1) dropIdx = findOldestDropIdx(() => true);
    if (dropIdx === -1) break;
    working.splice(dropIdx, 1);
    rendered = renderBoard(working, compactMode);
  }

  const { text, fpParts, shown } = rendered;
  const hasToss = working.some((d) => isTossItem(d));

  const reply_markup = {
    inline_keyboard: [
      [
        { text: "🔥 오늘 쿠팡 핫딜", url: `https://t.me/${botUsername}?start=today_coupang` },
        { text: "💙 오늘 토스 핫딜", url: `https://t.me/${botUsername}?start=today_toss` },
      ],
      [
        { text: "🔔 원하는 품목만 알림 받기", url: `https://t.me/${botUsername}?start=categories` },
      ],
    ],
  };

  return {
    text,
    reply_markup,
    hash: `${useV4 ? "idx11" : "idx9h"}${hasToss ? "toss" : ""}|${shown}|${compactMode ? "c" : "f"}|${fpParts.join("|")}`,
    count: shown,
    shown,
    compact_mode: compactMode,
    use_v4: Boolean(useV4),
  };
}

export function buildMallDigestPayload(deals, mall, env, nowDate = new Date(), { maxItems = 12 } = {}) {
  const targetMall = String(mall || "").trim().toLowerCase() === "toss" ? "toss" : "coupang";
  const isTossTarget = targetMall === "toss";
  const list = Array.isArray(deals) ? deals : [];
  const filtered = list
    .filter((d) => {
      if (!d || !d.url) return false;
      const dIsToss = String(d.mall || "").trim().toLowerCase() === "toss" || isOfficialTossUrl(d.url);
      return isTossTarget ? (dIsToss && isOfficialTossUrl(d.url)) : (!dIsToss && isOfficialCoupangUrl(d.url));
    })
    .sort((a, b) => (Number(b.message_id || 0) - Number(a.message_id || 0)));

  const hm = formatKstHm(nowDate.getTime()) || "00:00";
  const pick = filtered.slice(0, Math.max(1, Math.min(20, Number(maxItems) || 12)));
  const buildText = (rows) => {
    const shown = rows.length;
    const header = isTossTarget
      ? (shown > 0 ? `💙 <b>오늘 진행중 토스 핫딜 (${shown}건)</b> · ${hm} 기준` : `💙 <b>오늘 진행중 토스 핫딜</b> · ${hm} 기준`)
      : (shown > 0 ? `🔥 <b>오늘 진행중 쿠팡 핫딜 (${shown}건)</b> · ${hm} 기준` : `🔥 <b>오늘 진행중 쿠팡 핫딜</b> · ${hm} 기준`);
    const disclosure = isTossTarget ? TOSS_TOP_DISCLOSURE_HTML : TOP_DISCLOSURE_HTML;
    const subline = isTossTarget
      ? "<i>상품명 터치 시 토스쇼핑으로 바로 이동 · 품절·종료 자동 제외</i>"
      : "<i>상품명 터치 시 쿠팡으로 바로 이동 · 품절·가격원복 자동 제외</i>";
    if (shown === 0) {
      const emptyMsg = isTossTarget
        ? "현재 진행 중인 토스 핫딜을 정리하고 있어요. 새 특가가 올라오면 바로 채워집니다."
        : "현재 진행 중인 쿠팡 핫딜을 정리하고 있어요. 새 특가가 올라오면 바로 채워집니다.";
      return [header, disclosure, subline, "", emptyMsg].join("\n");
    }
    const itemLines = [];
    rows.forEach((d, idx) => {
      let title = cleanBoardTitle(d.raw_title || d.board_title || d.title || d.short_title, 34) || shortenLabel(d.title || d.short_title, 34);
      if (isTossTarget) {
        title = title.replace(/쿠팡이츠|쿠팡|로켓프레시|로켓와우|로켓배송|로켓|와우/g, "").replace(/\s{2,}/g, " ").trim() || "토스쇼핑 특가";
      }
      const discRate = Number(d.discount_rate || 0);
      const compLabel = String(d.comparison_label || "").trim();
      const salePrice = Number(d.sale_price || 0);
      const shipFee = Math.max(0, Number(d.shipping_fee || 0) || 0);
      const totalPrice = salePrice > 0 ? salePrice + shipFee : 0;
      const origPrice = Number(d.orig_price || 0);
      const compactUnit = formatCompactUnitInfo(d.unit_info);
      const shipLabel = String(d.shipping_label || "").trim();
      const priceParts = [];
      const extras = [];
      if (isTossTarget) {
        if (isTossOwnMeasuredBasis(compLabel) && discRate > 0) {
          priceParts.push(`${formatShortBasis(compLabel)} 대비 ${discRate}%↓`);
        }
        if (salePrice > 0) priceParts.push(shipFee > 0 ? `총 ${totalPrice.toLocaleString("en-US")}원` : `${salePrice.toLocaleString("en-US")}원`);
        if (compactUnit) extras.push(compactUnit);
        const rCnt = Number(d.review_count || 0);
        const rScore = Number(d.review_score || 0);
        if (rCnt >= 10 && rScore > 0 && rScore <= 5) {
          extras.push(`★${rScore.toFixed(1)} (${rCnt.toLocaleString("en-US")})`);
        }
        if (shipLabel) {
          const cleanShip = shipLabel.replace(/쿠팡이츠|쿠팡|로켓프레시|로켓와우|로켓배송|로켓|와우/g, "").replace(/\s{2,}/g, " ").trim();
          if (cleanShip) extras.push(cleanShip);
        }
      } else {
        const hasMeas = isMeasuredBasis(compLabel);
        const hasOrig = origPrice > totalPrice && totalPrice > 0;
        if (discRate > 0 && hasMeas) {
          priceParts.push(`${compLabel} 대비 ${discRate}%↓`);
        } else if (discRate > 0 && discRate < 50 && hasOrig) {
          priceParts.push(`정가대비 ${discRate}%↓`);
        }
        if (salePrice > 0) priceParts.push(shipFee > 0 ? `총 ${totalPrice.toLocaleString("en-US")}원` : `${salePrice.toLocaleString("en-US")}원`);
        if (compactUnit) extras.push(compactUnit);
        const condLabel = formatPriceConditionLabel(d.price_condition || d.price_condition_label);
        if (condLabel) extras.push(condLabel);
        if (shipLabel) extras.push(shipLabel);
      }
      itemLines.push(`${idx + 1}. <a href="${escHtml(d.url)}">${escHtml(title)}</a>`);
      const mainLine = priceParts.length > 0 ? `<b>${escHtml(priceParts.join(" "))}</b>` : "";
      const extraSuffix = extras.length > 0 ? ` (${escHtml(extras.join(" · "))})` : "";
      if (mainLine || extraSuffix) {
        itemLines.push(`   ${mainLine}${mainLine ? extraSuffix : escHtml(extras.join(" · "))}`);
      }
    });
    return [header, disclosure, subline, "", ...itemLines].join("\n");
  };

  let rows = pick.slice();
  let text = buildText(rows);
  while (rows.length > 1 && text.length > 3800) {
    rows = rows.slice(0, rows.length - 1);
    text = buildText(rows);
  }
  const reply_markup = isTossTarget
    ? {
        inline_keyboard: [[
          { text: "🔥 오늘 쿠팡 핫딜 보기", callback_data: "today:coupang" },
          { text: "🔄 새로고침", callback_data: "today:toss" },
        ]],
      }
    : {
        inline_keyboard: [[
          { text: "💙 오늘 토스 핫딜 보기", callback_data: "today:toss" },
          { text: "🔄 새로고침", callback_data: "today:coupang" },
        ]],
      };
  return {
    text,
    reply_markup,
    count: filtered.length,
    shown: rows.length,
    mall: targetMall,
  };
}

export async function syncLiveDealsBoard(
  env,
  tgApi,
  { force = false, createIfMissing = false, nowDate = new Date() } = {}
) {
  const channelId = resolvePublicChannel(env);
  const [idRow, hashRow, v4Row] = await Promise.all([
    env.DB.prepare("SELECT value FROM channel_meta WHERE key = 'live_deals_board_msg_id' LIMIT 1")
      .first()
      .catch(() => null),
    env.DB.prepare("SELECT value FROM channel_meta WHERE key = 'live_deals_board_hash' LIMIT 1")
      .first()
      .catch(() => null),
    env.DB.prepare("SELECT value FROM channel_meta WHERE key = 'live_board_v4_enabled' LIMIT 1")
      .first()
      .catch(() => null),
  ]);

  let msgId = Number.parseInt(String(idRow?.value || "0"), 10) || 0;
  const prevHash = String(hashRow?.value || "");
  const useV4 = String(v4Row?.value || "0") === "1";

  if (msgId <= 0 && !createIfMissing) {
    return { ok: true, skipped: true, reason: "board_not_initialized" };
  }

  const deals = await queryActiveChannelDeals(env, { hours: 24, limit: 100, nowMs: nowDate.getTime() });
  const payload = buildLiveBoardPayload(deals, env, nowDate, { useV4 });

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
