import test from "node:test";
import assert from "node:assert/strict";
import {DatabaseSync} from "node:sqlite";
import {readFileSync} from "node:fs";
import {categoryMenu,categoryDeliveryStatements,prepareCategoryDeliveryStatements,drainCategoryDeliveries} from "../src/category_alerts.js";
import {topics,topicFor,resolveItemTopics} from "../src/deal_topics.js";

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
  assert.deepEqual(topicFor("general","SPF50 선크림 50ml"),["beauty","beauty"]);
  assert.deepEqual(topicFor("general","접이식 캠핑의자"),["camp","camp"]);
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

  const homeMenu = await categoryMenu(db,"4");
  const homeRows = homeMenu.reply_markup.inline_keyboard;
  assert.equal(homeRows.slice(0,-1).flat().length,14);
  assert.ok(homeRows.every(r=>r.length <= 3));
  assert.equal(homeRows.at(-1)[0].callback_data,"categories:detail");
  const pickedBeauty = await categoryMenu(db,"4","main:beauty:1");
  assert.ok(pickedBeauty.reply_markup.inline_keyboard.flat().some(b=>b.text === "✅ 뷰티·화장품"));
  assert.match(pickedBeauty.text,/현재 1개 알림 켜짐 \(자동 저장됨\)/);
  const detailMenu = await categoryMenu(db,"4","detail");
  assert.equal(detailMenu.reply_markup.inline_keyboard.slice(0,-1).flat().length,5);
  sqlite.close();
});

test("정규식 경계 보정 및 오분류 방지 규칙을 검증한다", () => {
  assert.deepEqual(topicFor("general","슈페르바 학생 수능 손목시계"),[]);
  assert.deepEqual(topicFor("food","슈페르바 학생 수능 손목시계"),["food","food"]);
  assert.deepEqual(topicFor("general","포근한 우디우디 넥워머"),[]);
  assert.deepEqual(topicFor("general","티피링크 Wi-Fi 플러그"),[]);
  assert.deepEqual(topicFor("general","코멧 니트릴장갑"),[]);
  assert.deepEqual(topicFor("general","바세린 프로텍팅 젤리 멀티밤"),["beauty","beauty"]);
  assert.deepEqual(topicFor("general","강아지 샴푸"),["pet","pet.care"]);
  assert.deepEqual(topicFor("general","코멧 오리지널 유아용 아기 물티슈"),["living","living.baby"]);
});

test("Workers AI 폴백 분류가 미분류·상위분류를 보완하고 오류 시 안전하게 폴백한다", async () => {
  let aiCalls = 0;
  const mockSkipEnv = {
    AI: { run: async () => { aiCalls += 1; return { response: {} }; } },
  };
  const alreadyResolved = await resolveItemTopics(mockSkipEnv, [
    { category: "food", title: "제주 삼다수 2L" },
    { category: "general", title: "접이식 캠핑의자" },
  ]);
  assert.equal(aiCalls, 0);
  assert.deepEqual(alreadyResolved, [["food","food.water"],["camp","camp"]]);

  const batchEnv = {
    AI: {
      run: async (_model, payload) => {
        aiCalls += 1;
        assert.match(payload.messages[1].content, /초록매실/);
        assert.doesNotMatch(payload.messages[1].content, /제주 삼다수/);
        return {
          response: {
            results: [
              { id: 1, code: "food.water" },
              { id: 2, code: "food.pantry" },
              { id: 3, code: "clothes.top" },
            ],
          },
        };
      },
    },
  };
  const mixed = await resolveItemTopics(batchEnv, [
    { category: "food", title: "제주 삼다수 2L" },
    { category: "general", title: "초록매실 스파클링 제로 캔" },
    { category: "food", title: "스팸 클래식 200g" },
    { category: "general", title: "바사바사 강아지옷" },
  ]);
  assert.equal(aiCalls, 1);
  assert.deepEqual(mixed, [
    ["food","food.water"],
    ["food","food.water"],
    ["food","food.pantry"],
    ["pet","pet.care"],
  ]);

  const choicesEnv = {
    AI: {
      run: async () => ({
        choices: [{ message: { content: '```json\n{"results":[{"id":0,"code":"food.water"}]}\n```' } }],
      }),
    },
  };
  assert.deepEqual(
    await resolveItemTopics(choicesEnv, [{ category: "general", title: "초록매실 스파클링" }]),
    [["food","food.water"]],
  );

  const badCodeEnv = {
    AI: { run: async () => ({ response: { results: [{ id: 0, code: "unknown.topic" }] } }) },
  };
  assert.deepEqual(
    await resolveItemTopics(badCodeEnv, [{ category: "food", title: "스팸 클래식 200g" }]),
    [["food","food"]],
  );

  const throwEnv = {
    AI: { run: async () => { throw new Error("ai_down"); } },
  };
  assert.deepEqual(
    await resolveItemTopics(throwEnv, [
      { category: "general", title: "미분류 상품" },
      { category: "food", title: "스팸 클래식 200g" },
    ]),
    [[],["food","food"]],
  );

  const sqlite = new DatabaseSync(":memory:");
  sqlite.exec(readFileSync(new URL("../category_alerts.sql",import.meta.url),"utf8"));
  sqlite.exec("CREATE TABLE posted_messages(message_id INTEGER, posted_at TEXT)");
  const db = {
    prepare(sql) {
      const stmt = sqlite.prepare(sql);
      return {
        run: () => stmt.run(),
        all: () => ({results:stmt.all()}),
        first: () => stmt.get(),
        bind(...args) {
          return {run:() => stmt.run(...args),all:() => ({results:stmt.all(...args)}),first:() => stmt.get(...args)};
        },
      };
    },
    batch(statements) { return statements.map(statement=>statement.run()); },
  };
  let aiRunCount = 0;
  const zeroSubStmts = await prepareCategoryDeliveryStatements(
    {
      DB: db,
      AI: { run: async () => { aiRunCount += 1; return { response: { results: [{ id: 0, code: "food.water" }] } }; } },
    },
    { category_items: [{ category: "general", title: "초록매실 스파클링 제로 캔", deeplink: "https://example.com/drink0", caption: "drink0" }] },
    "@channel",
    76,
    new Date().toISOString(),
  );
  assert.equal(zeroSubStmts.length, 0);
  assert.equal(aiRunCount, 0);

  await categoryMenu(db, "10", "food.water:1");
  const stmts = await prepareCategoryDeliveryStatements(
    {
      DB: db,
      AI: { run: async () => { aiRunCount += 1; return { response: { results: [{ id: 0, code: "food.water" }] } }; } },
    },
    { category_items: [{ category: "general", title: "초록매실 스파클링 제로 캔", deeplink: "https://example.com/drink", caption: "drink" }] },
    "@channel",
    77,
    new Date().toISOString(),
  );
  assert.equal(aiRunCount, 1);
  db.batch(stmts);
  const delivered = [];
  await drainCategoryDeliveries({ DB: db }, async (_, method, args) => { delivered.push({ method, ...args }); });
  assert.equal(delivered.length, 1);
  assert.equal(delivered[0].chat_id, "10");
  sqlite.close();
});
