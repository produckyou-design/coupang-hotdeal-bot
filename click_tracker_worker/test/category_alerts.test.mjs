import test from "node:test";
import assert from "node:assert/strict";
import {DatabaseSync} from "node:sqlite";
import {readFileSync} from "node:fs";
import {categoryMenu,categoryDeliveryStatements,drainCategoryDeliveries} from "../src/category_alerts.js";
import {topics,topicFor} from "../src/deal_topics.js";

test("메뉴의 모든 세부 품목이 대표 상품명을 같은 발송 키로 분류한다", ()=>{
  const examples = {
    it:{acc:"아이폰 무선충전기",kitchen:"커피머신",home:"세탁기",pc:"노트북",mobile:"아이폰 17",audio:"스피커"},
    food:{health:"멀티비타민",snack:"계란과자",meal:"치즈 라면",coffee:"원두 커피",water:"제주 삼다수",dairy:"멸균우유",fresh:"한우 등심",pantry:"백간장"},
    clothes:{shoes:"러닝화",outer:"경량 패딩",under:"양말",sport:"트레이닝 팬츠",bottom:"청바지",top:"면 티셔츠"},
    living:{baby:"아기 물티슈",paper:"화장지",wash:"캡슐 세제",care:"칫솔",storage:"이동식 트롤리"},
    pet:{food:"고양이 사료",treat:"고양이 간식",care:"고양이 모래"},
  };
  for (const [parent,children] of Object.entries(topics)) {
    for (const [id] of children) assert.deepEqual(topicFor(parent,examples[parent][id]),[parent,parent+"."+id]);
  }
  assert.deepEqual(topicFor("general","모델 X234"),[]);
  assert.deepEqual(topicFor("general","남성 러닝화"),["clothes","clothes.shoes"]);
});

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
  const settings = await categoryMenu(db,"3","open:food");
  assert.ok(settings.reply_markup.inline_keyboard.flat().some(b=>b.callback_data==="categories:food.coffee:1"));
  await categoryMenu(db,"3","food:1");
  await categoryMenu(db,"3","food.coffee:1");
  await categoryMenu(db,"3","food.dairy:1");
  const selected = () => sqlite.prepare("SELECT category FROM category_subscriptions WHERE chat_id='3' ORDER BY category").all().map(x=>x.category);
  assert.deepEqual(selected(),["food.coffee","food.dairy"]);
  const drinks = [{...food,title:"콜롬비아 원두 커피"}, {...offer("food","water"),title:"삼다수 생수"},
    {...offer("food","milk"),title:"멸균우유 12개"}];
  enqueue(14,drinks);
  await drainCategoryDeliveries(env,send);
  assert.deepEqual(events.filter(x=>x.chat_id==="3").map(x=>x.caption),["coffee","milk"]);
  await categoryMenu(db,"3","food.dairy:0");
  assert.deepEqual(selected(),["food.coffee"]);
  await categoryMenu(db,"3","food:1");
  assert.deepEqual(selected(),["food"]);
  enqueue(15,[{...food,title:"분류하기 어려운 식료품"}]);
  await drainCategoryDeliveries(env,send);
  assert.equal(events.at(-1).chat_id,"3");
  sqlite.close();
});
