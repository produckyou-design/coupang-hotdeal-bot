// 첫 번째 상품은 직전 관측 최저가를 갱신했고, 나머지는 둘러보기용이다.
const categories = [
  { name: "가전·IT", deals: [
    { name: "USB-C 충전기 65W", price:15000, previousLow:17900, terms:"무료배송 · 쿠폰 없이 적용" },
    { name: "무선 이어폰", price:58500 },
    { name: "27인치 모니터", price:169000 },
  ] },
  { name: "식품·음료", deals: [
    { name: "드립백 커피 30개", price:15600, previousLow:18000, quantity:30, unit:"개", terms:"무료배송 · 상품 쿠폰 적용가" },
    { name: "탄산수 20개", price:12800 },
  ] },
  { name: "생활용품", deals: [
    { name: "캡슐세제 60개", price:18000, previousLow:21900, quantity:60, unit:"개", terms:"와우회원 무료배송 · 회원가" },
    { name: "주방세제 리필 3개", price:11900 },
  ] },
  { name: "반려동물", deals: [
    { name: "고양이 모래 6L", price:16000, previousLow:17900, quantity:6, unit:"L", terms:"배송비 포함 · 쿠폰 없이 적용" },
    { name: "강아지 간식 4봉", price:14000 },
  ] },
];

const won = value => value.toLocaleString("ko-KR") + "원";
function dropLabel(deal) {
  if (!(deal.previousLow > deal.price && deal.price > 0)) return "";
  const percent = (deal.previousLow - deal.price) * 100 / deal.previousLow;
  return percent.toLocaleString("ko-KR", {maximumFractionDigits:1}) + "%↓";
}
const route = (page, id, subscriptions) => ["honeydemo", "v2", page, id, subscriptions].join(":");
export const firstDealPreview = route("home", 0, 0);

export function dealPreview(data) {
  // 이미 보낸 첫 목업도 새 화면으로 진입할 수 있게 한다.
  if (/^honeydemo:(filter|deals|alert):[0-3]:(15|30|50):[01]$/.test(data)) data = firstDealPreview;
  const match = /^honeydemo:v2:(home|list|sample|pick):([0-3]):(\d{1,2})$/.exec(data);
  if (!match) return null;
  const [, page, rawId, rawSubscriptions] = match;
  const id = Number(rawId);
  const subscriptions = Number(rawSubscriptions);
  if (subscriptions >= 1 << categories.length) return null;
  const follows = index => Boolean(subscriptions & (1 << index));
  const lines = ["🔔 <b>어떤 핫딜을 DM으로 받을까요?</b>",
    "분야를 누르면 켜지고, 다시 누르면 꺼져요."];
  if (subscriptions) {
    const selected = follows(id) ? id : categories.findIndex((_, index) => follows(index));
    const {name, deals} = categories[selected];
    const deal = deals.find(item => dropLabel(item));
    lines.push("", "<b>"+name+" 알림 예시</b>", deal.name+" · <b>"+won(deal.price)+" · "+dropLabel(deal)+"</b>",
      "동일 옵션의 지난 30일 관측 최저 "+won(deal.previousLow)+" 대비 "+won(deal.previousLow-deal.price)+" 절약",
      [deal.quantity && "1"+deal.unit+"당 "+won(Math.round(deal.price/deal.quantity)), deal.terms].filter(Boolean).join(" · "));
  } else if (page === "pick") {
    lines.push("", "받는 알림이 없어요.");
  }
  const choices = categories.map(({name}, index) => ({
    text:(follows(index) ? "✅ " : "▫️ ") + name,
    callback_data:route("pick", index, subscriptions ^ (1 << index)),
  }));
  const rows = [choices.slice(0,2), choices.slice(2)];
  return {text:lines.join("\n")+"\n\n<i>목업 · 예시 가격과 알림</i>",parse_mode:"HTML",reply_markup:{inline_keyboard:rows}};
}
