const fields = new Map([
  ["it","가전·IT"], ["food","식료품"], ["clothes","의류"],
  ["living","생활용품"], ["pet","반려동물"],
]);

export async function categoryMenu(db, chatId, action = "") {
  const [category, enabled] = action.split(":");
  if (fields.has(category) && enabled === "1") {
    await db.prepare("INSERT OR IGNORE INTO category_subscriptions VALUES (?, ?, ?)")
      .bind(chatId, category, new Date().toISOString()).run();
  } else if (fields.has(category) && enabled === "0") {
    await db.batch([
      db.prepare("DELETE FROM category_subscriptions WHERE chat_id=? AND category=?").bind(chatId,category),
      db.prepare("DELETE FROM category_deliveries WHERE chat_id=? AND category=? AND state='ready'").bind(chatId,category),
    ]);
  }
  const {results} = await db.prepare("SELECT category FROM category_subscriptions WHERE chat_id=?").bind(chatId).all();
  const selected = new Set(results.map(row => row.category));
  const buttons = Array.from(fields, ([key,name]) => ({
    text:(selected.has(key) ? "✅ " : "▫️ ") + name,
    callback_data:"categories:" + key + ":" + (selected.has(key) ? "0" : "1"),
  }));
  return {text:"🔔 어떤 핫딜을 DM으로 받을까요?\n\n체크한 분야의 새 핫딜이 올라오면 보내드려요. 다시 누르면 꺼져요.",
    reply_markup:{inline_keyboard:[buttons.slice(0,2),buttons.slice(2,4),buttons.slice(4)]}};
}

export function categoryDeliveryStatements(db, post, channel, messageId, postedAt) {
  const items = post.category_items || [];
  if (!Array.isArray(items) || !items.length) return [];
  const result = [];
  for (const item of items) {
    if (!fields.has(item.category) || !item.deeplink?.startsWith("https://")) continue;
    const buttons = {inline_keyboard:[[{text:"🛒 쿠팡에서 보기", url:item.deeplink}],
      [{text:"🔔 받는 분야 변경", callback_data:"categories:menu"}]]};
    const payload = items.length === 1
      ? {method:"copyMessage", args:{from_chat_id:channel,message_id:messageId,reply_markup:buttons}}
      : {method:item.photo ? "sendPhoto" : "sendMessage", args:{...(item.photo ? {photo:item.photo,caption:item.caption} : {text:item.caption}),
          parse_mode:"HTML",reply_markup:buttons}};
    result.push(db.prepare(`INSERT OR IGNORE INTO category_deliveries
      (chat_id,category,event_key,payload,available_at,created_at)
      SELECT chat_id,category,?,?,?,? FROM category_subscriptions WHERE category=? AND since <=
      COALESCE((SELECT posted_at FROM posted_messages WHERE message_id=?),?)`)
      .bind(channel+"/"+messageId+"/"+item.deeplink,JSON.stringify(payload),Date.now(),Date.now(),item.category,messageId,postedAt));
  }
  return result;
}

export async function drainCategoryDeliveries(env, telegram) {
  const db = env.DB;
  const now = Date.now();
  // 동시에 실행되는 즉시 발송과 예약 작업은 각자 확보한 행만 처리한다.
  const {results} = await db.prepare(`UPDATE category_deliveries SET state='sending'
    WHERE id IN (SELECT d.id FROM category_deliveries d JOIN category_subscriptions s
    ON d.chat_id=s.chat_id AND d.category=s.category WHERE d.state='ready' AND d.available_at<=?
    AND d.created_at>=? ORDER BY d.id LIMIT 8) RETURNING *`).bind(now,now-86400000).all();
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
