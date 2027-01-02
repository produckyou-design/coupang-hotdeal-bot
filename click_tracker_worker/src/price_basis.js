// 수집처나 최저가 배지는 할인율 계산에 사용한 시세의 증거가 아니다.
const measured = new Set(["3주 평균", "30일 평균", "관측 평균", "30일 중앙값", "30일 관측 중앙값", "이전 관측 중앙값"]);
const TOSS_OWN_3W_RE = /^자체\s+3주\s+관측(?:\s+중앙값)?$/;
const TOSS_OWN_DAYS_RE = /^자체\s+(\d{1,3})일\s+관측(?:\s+중앙값)?$/;
const RECENT_OBS_MEDIAN_RE = /^최근\s*(\d{1,3})일\s*관측\s*중앙값$/;
const RECENT_OBS_AVG_RE = /^최근\s*(\d{1,3})일\s*관측\s*평균$/;
const DAYS_AVG_RE = /^(\d{1,3})일\s*평균$/;

export function isTossOwnMeasuredBasis(label) {
  const s = String(label || "").trim();
  if (TOSS_OWN_3W_RE.test(s)) return true;
  const m = TOSS_OWN_DAYS_RE.exec(s);
  return Boolean(m && Number(m[1]) >= 7);
}

export function formatShortBasis(label) {
  const s = String(label || "").trim();
  return s.replace(/\s+중앙값$/, "");
}

export function isMeasuredBasis(label) {
  const s = String(label || "").trim();
  if (measured.has(s) || isTossOwnMeasuredBasis(s)) return true;
  const mObs = RECENT_OBS_MEDIAN_RE.exec(s);
  if (mObs && Number(mObs[1]) >= 7) return true;
  const mObsAvg = RECENT_OBS_AVG_RE.exec(s);
  if (mObsAvg && Number(mObsAvg[1]) >= 7) return true;
  const mAvg = DAYS_AVG_RE.exec(s);
  return Boolean(mAvg && Number(mAvg[1]) >= 7);
}

export function formatPriceConditionLabel(raw) {
  const txt = String(raw || "").trim().toLowerCase();
  if (!txt) return "";
  const hasWow = txt.includes("wow") || txt.includes("와우");
  const hasCoupon = txt.includes("coupon") || txt.includes("쿠폰");
  if (hasWow && hasCoupon) return "와우·쿠폰 적용가";
  if (hasCoupon) return "쿠폰 적용가";
  if (hasWow) return "와우전용가";
  return "";
}

export function parsePriceConditionFromCaption(block) {
  const txt = String(block || "");
  if (!txt) return "";
  if (/와우\s*·\s*쿠폰(?:적용)?가|와우\s*회원\s*로그인[\s\S]{0,40}\[쿠폰받기\]/.test(txt)) {
    return "wow_coupon";
  }
  const hasCoupon = /쿠폰\s*적용가|\[쿠폰받기\]/.test(txt);
  const hasWow = /와우\s*전용가|와우\s*회원가/.test(txt);
  if (hasWow && hasCoupon) return "wow_coupon";
  if (hasCoupon) return "coupon";
  if (hasWow) return "wow";
  return "";
}
