// 수집처나 최저가 배지는 할인율 계산에 사용한 시세의 증거가 아니다.
const measured = new Set(["3주 평균", "30일 평균", "30일 중앙값", "30일 관측 중앙값", "이전 관측 중앙값"]);

export function isMeasuredBasis(label) {
  return measured.has(String(label || "").trim());
}
