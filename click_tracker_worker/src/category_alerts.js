import {broadFields,topics,topicFor,resolveItemTopics} from "./deal_topics.js";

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
  rows.push([{text:"세부 품목 설정",callback_data:"categories:detail"}]);
  if (selected.size > 0) {
    rows.push([{text:"📦 선택한 분야 지금 핫딜 보기",callback_data:"categories:preview"}]);
  }
  const summary = selected.size
    ? "✅ 현재 "+selected.size+"개 알림 켜짐 (자동 저장됨)\n채널 알림을 꺼두셔도 체크한 품목 핫딜만 여기로 바로 알려드려요. (밤 11시~오전 8시 무음)\n\n다시 누르면 꺼져요."
    : "원하는 분야를 누르면 바로 저장돼요. 세부 품목(생수·라면·과자 등)만 고르려면 맨 아래 [세부 품목 설정]을 누르세요.\n\n" +
      "🛡️ 공식 봇(@coupang_deal_hub_bot) 외 사칭 주의 · 금전·개인정보를 요구하지 않아요.";
  return {text:"🔔 어떤 분야의 핫딜을 받을까요?\n\n"+summary,
    reply_markup:{inline_keyboard:rows}};
}

export function buildCategoryBuyButton(item, postItem) {
  const salePrice = Number(item?.sale_price || postItem?.sale_price || 0);
  const discRate = Number(item?.discount_rate || postItem?.discount_rate || 0);
  const parts = [];
  if (discRate > 0) parts.push(`${discRate}%↓`);
  if (salePrice > 0) parts.push(`${salePrice.toLocaleString("en-US")}원`);
  const text = parts.length > 0 ? `🛒 ${parts.join(" ")} 바로 보기 ↗` : "🛒 쿠팡에서 바로 보기 ↗";
  return {text, style:"success", url:item.deeplink};
}

export function categoryDeliveryStatements(db, post, channel, messageId, postedAt, resolvedTopics = null) {
  const items = post.category_items || [];
  if (!Array.isArray(items) || !items.length) return [];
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
    const payload = items.length === 1
      ? {method:"copyMessage", args:{from_chat_id:channel,message_id:messageId,reply_markup:buttons}}
      : {method:item.photo ? "sendPhoto" : "sendMessage", args:{...(item.photo ? {photo:item.photo,caption:item.caption} : {text:item.caption}),
          parse_mode:"HTML",reply_markup:buttons}};
    result.push(db.prepare(`INSERT OR IGNORE INTO category_deliveries
      (chat_id,category,event_key,payload,available_at,created_at)
      SELECT chat_id,category,?,?,?,? FROM category_subscriptions WHERE category IN (?,?) AND since <=
      COALESCE((SELECT posted_at FROM posted_messages WHERE message_id=?),?)`)
      .bind(channel+"/"+messageId+"/"+item.deeplink,JSON.stringify(payload),Date.now(),Date.now(),parent,child,messageId,postedAt));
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
  return categoryDeliveryStatements(env.DB, post, channel, messageId, postedAt, resolved);
}

export async function drainCategoryDeliveries(env, telegram) {
  const db = env.DB;
  const now = Date.now();
  // 동시에 실행되는 즉시 발송과 예약 작업은 각자 확보한 행만 처리한다.
  const {results} = await db.prepare(`UPDATE category_deliveries SET state='sending'
    WHERE id IN (SELECT d.id FROM category_deliveries d JOIN category_subscriptions s
    ON d.chat_id=s.chat_id AND d.category=s.category WHERE d.state='ready' AND d.available_at<=?
    AND d.created_at>=? ORDER BY d.id LIMIT 25) RETURNING *`).bind(now,now-86400000).all();
  for (const row of results) {
    const current = await db.prepare("SELECT since FROM category_subscriptions WHERE chat_id=? AND category=?")
      .bind(row.chat_id,row.category).first();
    if (!current || Date.parse(current.since) > row.created_at) {
      await db.prepare("UPDATE category_deliveries SET state='cancelled' WHERE id=?").bind(row.id).run();
      continue;
    }
    const {method,args} = JSON.parse(row.payload);
    const hour = (new Date().getUTCHours()+9)%24;
    const body = {...args,chat_id:row.chat_id,disable_notification:hour>=23 || hour<8};
    let state = "sent", next = now;
    try {
      await telegram(env,method,body);
    } catch (err) {
      if (err.status === 429) {
        state = "ready";
        next = Date.now()+1000*Math.max(1,err.retryAfter || 60);
      } else if (err.status === 403) {
        await db.prepare("DELETE FROM category_subscriptions WHERE chat_id=?").bind(row.chat_id).run();
        state = "blocked";
      } else if (err.status === 400 && method === "sendPhoto") {
        const {photo,caption,...rest} = body;
        try { await telegram(env,"sendMessage",{...rest,text:caption}); }
        catch { state = "failed"; }
      } else {
        // 응답 유실 시 실제 발송 여부가 불명확하므로 중복 재발송하지 않는다.
        state = "failed";
      }
    }
    await db.prepare("UPDATE category_deliveries SET state=?, available_at=? WHERE id=?")
      .bind(state,next,row.id).run();
  }
}
