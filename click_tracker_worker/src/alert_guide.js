import samples from "./guide_samples.json" with {type:"json"};
import {categoryLabels} from "./category_alerts.js";

const categories = [...categoryLabels];
const button = (text, callback_data) => ({text, callback_data});
const markup = rows => ({inline_keyboard:rows});
const safe = value => value.replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;");

export function guideWelcome() {
  return {
    text:"🍯 <b>꿀템봇 알림 가이드</b>\n\n식료품만 궁금하세요? 식료품을 체크해 두면 우유나 간식 핫딜이 올라올 때 이 대화로 알려드려요.\n\n사진, 가격, 구매 링크가 어떻게 오는지 먼저 체험해 보세요. 실제 알림은 체험 뒤에 켤 수 있어요.",
    parse_mode:"HTML", reply_markup:markup([[button("🔔 관심 분야 골라보기","guide:pick:0:0")]]),
  };
}

export function guidePicker(mask, last) {
  const choices = categories.map(([,label], i) => button(
    ((mask & (1 << i)) ? "✅ " : "▫️ ") + label, "guide:pick:"+(mask ^ (1 << i))+":"+i));
  const rows = [];
  for (let i = 0; i < choices.length; i += 3) rows.push(choices.slice(i, i + 3));
  if (mask) {
    const i = mask & (1 << last) ? last : categories.findIndex((_, n) => mask & (1 << n));
    rows.push([button(categories[i][1]+" 예시 DM 받아보기","guide:try:"+mask+":"+i)]);
  }
  return {text:"<b>어떤 핫딜을 받고 싶으세요?</b>\n여러 분야를 체크해 보세요. 다시 누르면 해제돼요.\n\n<i>체험용 선택 · 실제 구독에는 반영되지 않아요.</i>",
    parse_mode:"HTML",reply_markup:markup(rows)};
}

export async function handleGuideTap(env, telegram, query) {
  const chat = query.message?.chat;
  await telegram(env,"answerCallbackQuery",{callback_query_id:query.id}).catch(()=>{});
  if (chat?.type !== "private" || chat.id !== query.from?.id || String(chat.id)!==String(env.TELEGRAM_ADMIN_CHAT_ID)) return;
  const match = /^guide:(pick|try):(\d{1,5}):(\d{1,2})$/.exec(query.data);
  if (!match) return;
  const mask = Number(match[2]), last = Number(match[3]);
  if (last >= categories.length || mask >= (1 << categories.length)) return;
  const target = {chat_id:chat.id,message_id:query.message.message_id};
  if (match[1] === "pick") {
    try { await telegram(env,"editMessageText",{...target,...guidePicker(mask,last)}); }
    catch (err) { if (!String(err).includes("message is not modified")) throw err; }
    return;
  }
  if (!(mask & (1 << last))) return;
  const [key,label] = categories[last];
  const sample = samples[key];
  const done = markup([[button("다른 분야도 체험하기","guide:pick:"+mask+":"+last)]]);
  try { await telegram(env,"editMessageReplyMarkup",{...target,reply_markup:done}); }
  catch (err) { if (String(err).includes("message is not modified")) return; throw err; }
  const caption = "<blockquote><b>📢 이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다.</b></blockquote>\n" +
    "🔔 <b>"+label+" 핫딜 · 예시 DM</b>\n\n<b>"+safe(sample.title)+"</b>\n"+sample.priceLine+
    "\n\n<i>"+sample.date+" 기준 예시 가격</i>";
  const controls = markup([[{text:"🛒 쿠팡에서 보기",url:sample.url}], [button("🔔 실제로 받을 분야 설정","categories:menu")]]);
  const body = {chat_id:chat.id,caption,parse_mode:"HTML",reply_markup:controls};
  try {
    if (sample.message) await telegram(env,"copyMessage",{...body,from_chat_id:"@HOTpang911",message_id:sample.message});
    else await telegram(env,"sendPhoto",{...body,photo:sample.photo});
  } catch (err) {
    if (err.status !== 400) throw err;
    await telegram(env,"sendMessage",{chat_id:chat.id,text:caption,parse_mode:"HTML",reply_markup:controls});
  }
}
