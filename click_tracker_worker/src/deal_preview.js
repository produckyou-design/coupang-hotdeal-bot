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

// 관리자에게 보내는 사진 목업. 링크는 운영 파트너스 계정에서 발급한 원본을 전달한다.
export function unitPricePreview(stage, purchaseUrl) {
  if (!/^https:\/\/link\.coupang\.com\/(?:a\/[A-Za-z0-9]+$|re\/AFFSDP\?)/.test(purchaseUrl || "")) return null;
  const buy = {text:"쿠팡에서 상품 보기 ↗", url:purchaseUrl};
  const screens = {
    start: {
      caption:"💧 <b>석수 무라벨 생수 2L · 24병</b>\n배송비 포함 18,000원 · <b>병당 750원</b>\n\n12병이든 24병이든 병당 700원 이하가 되면 알려드릴까요?",
      buttons:[{text:"🔔 병당 700원 이하 알림", callback_data:"unitdemo:save"}, buy],
    },
    save: {
      caption:"✅ <b>병당 700원 이하로 설정했어요</b>\n석수 무라벨 2L만 확인해요. 묶음 수량이 달라도 배송비를 더해 비교해요.",
      buttons:[{text:"📨 도착할 알림 보기", callback_data:"unitdemo:example"}, buy],
    },
    example: {
      caption:"🔔 <b>석수 2L가 병당 650원이에요</b>\n설정한 700원보다 병당 50원 저렴해요.\n\n24병 · <b>배송비 포함 15,600원</b>\n같은 24병의 직전 예시 가격 18,000원보다 2,400원↓ (13%)",
      buttons:[buy],
    },
  };
  const screen = Object.hasOwn(screens,stage) ? screens[stage] : null;
  return screen && {caption:screen.caption + "\n\n<i>목업 · 예시 가격 · 실제 구독 없음</i>\n쿠팡 파트너스 활동으로 구매 시 수수료를 제공받습니다.",
    parse_mode:"HTML", reply_markup:{inline_keyboard:screen.buttons.map(b => [b])}};
}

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
