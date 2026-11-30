import test from "node:test";
import assert from "node:assert/strict";
import {DatabaseSync} from "node:sqlite";
import {readFileSync} from "node:fs";
import {categoryMenu,categoryDeliveryStatements,drainCategoryDeliveries} from "../src/category_alerts.js";

test("선택한 분야만 발송하고 재등록, 다중 분야, 해제, 발송 제한을 처리한다", async () => {
  const sqlite = new DatabaseSync(":memory:");
  sqlite.exec(readFileSync(new URL("../category_alerts.sql",import.meta.url),"utf8"));
  sqlite.exec("CREATE TABLE posted_messages(message_id INTEGER, posted_at TEXT)");
  const db = {
    prepare(sql) {
      const stmt = sqlite.prepare(sql);
      return {bind(...args) {
        return {run:() => stmt.run(...args),all:() => ({results:stmt.all(...args)}),first:() => stmt.get(...args)};
      }};
    },
    batch(statements) { return statements.map(statement=>statement.run()); },
  };
  const env={DB:db};
  const events=[];
  const send=async (_,method,args)=>{events.push({method,...args});};
  const offer=(category,id)=>({category,deeplink:"https://example.com/"+id,caption:id,photo:"https://example.com/photo.jpg"});
  const food=offer("food","coffee"), clothes=offer("clothes","jacket"), it=offer("it","usb");
  const enqueue=(id,items)=>db.batch(categoryDeliveryStatements(db,{category_items:items},"@channel",id,new Date().toISOString()));
  await categoryMenu(db,"1","food:1");
  await categoryMenu(db,"1","food:1");
  await categoryMenu(db,"1","clothes:1");
  await categoryMenu(db,"2","it:1");
  assert.equal((await categoryMenu(db,"1")).reply_markup.inline_keyboard.flat().filter(b=>b.text.startsWith("✅")).length,2);
  enqueue(10,[food,clothes,it]);
  enqueue(10,[food,clothes,it]);
  await drainCategoryDeliveries(env,send);
  assert.deepEqual(events.map(x=>[x.chat_id,x.caption,x.method]),[["1","coffee","sendPhoto"],["1","jacket","sendPhoto"],["2","usb","sendPhoto"]]);
  enqueue(11,[food]);
  await categoryMenu(db,"1","food:0");
  await drainCategoryDeliveries(env,send);
  assert.equal(events.length,3);
  enqueue(12,[clothes]);
  await drainCategoryDeliveries(env,()=>{throw Object.assign(Error(),{status:429,retryAfter:10});});
  assert.equal(sqlite.prepare("select state from category_deliveries where event_key like '%/12/%'").get().state,"ready");
  sqlite.exec("update category_deliveries set available_at=0 where state='ready'");
  await drainCategoryDeliveries(env,send);
  assert.equal(events.at(-1).method,"copyMessage");
  assert.equal(events.at(-1).reply_markup.inline_keyboard[0][0].url,clothes.deeplink);
  sqlite.close();
});
