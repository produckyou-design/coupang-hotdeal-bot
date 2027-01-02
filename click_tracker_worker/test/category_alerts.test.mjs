import test from "node:test";
import assert from "node:assert/strict";
import {DatabaseSync} from "node:sqlite";
import {readFileSync} from "node:fs";
import {categoryMenu,categoryDeliveryStatements,prepareCategoryDeliveryStatements,drainCategoryDeliveries,nextFoodDigestAvailableAt,buildFoodDigestMessage,claimReadyFoodDigests,ackFoodDigestDelivery,FOOD_DIGEST_MAX_ITEMS,FOOD_FLYER_GRACE_MS} from "../src/category_alerts.js";
import {handleTelegramUpdate} from "../src/telegram_bot.js";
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
  assert.deepEqual(topicFor("it","가쯔 쿡스 전자레인지 찜기, 다크그레이"),["living","living.storage"]);
  assert.deepEqual(topicFor("living","하늬홈 전자레인지 냉동밥용기"),["living","living.storage"]);
  assert.deepEqual(topicFor("it","삼성 전자레인지 23L"),["it","it.kitchen"]);
  assert.deepEqual(topicFor("general","산과들에 윤서의 달밤 30g 20봉"),["food","food.snack"]);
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
  const menuUser1 = await categoryMenu(db,"1");
  assert.equal(menuUser1.reply_markup.inline_keyboard.flat().filter(b=>b.text.startsWith("✅")).length,2);
  assert.match(menuUser1.text,/식료품 전체는 알림 폭탄 방지를 위해 하루 3번\(08·12·19시\) 모아 보내드려요/);
  enqueue(10,[food,clothes,it]);
  enqueue(10,[food,clothes,it]);
  await drainCategoryDeliveries(env,send);
  // clothes·it는 즉시 발송되고, 식료품 전체(food)는 08·12·19시 슬롯까지 대기
  assert.deepEqual(events.map(x=>[x.chat_id,x.caption,x.method]),[["1","jacket","sendPhoto"],["2","usb","sendPhoto"]]);
  await drainCategoryDeliveries(env,send,nextFoodDigestAvailableAt(Date.now()) + 1000);
  assert.deepEqual(events.map(x=>[x.chat_id,x.caption,x.method]),[["1","jacket","sendPhoto"],["2","usb","sendPhoto"],["1","coffee","sendPhoto"]]);
  enqueue(11,[food]);
  await categoryMenu(db,"1","food:0");
  await drainCategoryDeliveries(env,send,nextFoodDigestAvailableAt(Date.now()) + 1000);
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
  await drainCategoryDeliveries(env,send,nextFoodDigestAvailableAt(Date.now()) + 1000);
  assert.equal(events.at(-1).chat_id,"3");

  const homeMenu = await categoryMenu(db,"4");
  const homeRows = homeMenu.reply_markup.inline_keyboard;
  assert.equal(homeRows.slice(0,-1).flat().length,14);
  assert.ok(homeRows.every(r=>r.length <= 3));
  assert.equal(homeRows.at(-1)[0].callback_data,"categories:detail");
  assert.deepEqual(homeRows.at(-1)[1],{text:"🔎 키워드 알림",callback_data:"alert:menu"});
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

test("식료품 전체 알림은 KST 08·12·19시 슬롯마다 모음 DM으로 묶고, 1건·오버플로·429/403, 즉시 DM 분리(event_key 중복방지)를 처리한다", async () => {
  const kst = (isoLocal) => Date.parse(isoLocal + "+09:00");
  assert.equal(nextFoodDigestAvailableAt(kst("2026-12-08T07:30:00")), kst("2026-12-08T08:00:00"));
  assert.equal(nextFoodDigestAvailableAt(kst("2026-12-08T08:00:00")), kst("2026-12-08T12:00:00"));
  assert.equal(nextFoodDigestAvailableAt(kst("2026-12-08T12:00:00")), kst("2026-12-08T19:00:00"));
  assert.equal(nextFoodDigestAvailableAt(kst("2026-12-08T19:05:00")), kst("2026-12-09T08:00:00"));
  assert.equal(nextFoodDigestAvailableAt(kst("2026-12-09T01:30:00")), kst("2026-12-09T08:00:00"));

  const sqlite = new DatabaseSync(":memory:");
  sqlite.exec(readFileSync(new URL("../category_alerts.sql", import.meta.url), "utf8"));
  sqlite.exec("CREATE TABLE posted_messages(message_id INTEGER, posted_at TEXT)");
  sqlite.exec("CREATE TABLE bot_sessions(chat_id TEXT PRIMARY KEY, state_json TEXT, updated_at TEXT)");
  const db = {
    prepare(sql) {
      const stmt = sqlite.prepare(sql);
      return {
        run: () => stmt.run(),
        all: () => ({ results: stmt.all() }),
        first: () => stmt.get(),
        bind(...args) {
          return { run: () => stmt.run(...args), all: () => ({ results: stmt.all(...args) }), first: () => stmt.get(...args) };
        },
      };
    },
    batch(statements) { return statements.map((statement) => statement.run()); },
  };
  const env = { DB: db, TELEGRAM_BOT_TOKEN: "test-bot" };

  // 사용자별 구독: u_broad = food(전체), u_sub = food.coffee(세부), u_overflow = food(전체)
  await categoryMenu(db, "u_broad", "food:1");
  await categoryMenu(db, "u_sub", "food.coffee:1");
  await categoryMenu(db, "u_overflow", "food:1");
  sqlite.prepare("UPDATE category_subscriptions SET since=?").run("2026-12-07T00:00:00.000Z");

  const tEnqueue = kst("2026-12-08T08:15:00");
  const addFoodDeal = (mid, title, slug, price, disc, unit = "", img = "https://thumbnail.coupangcdn.com/sample.jpg") => {
    const url = `https://link.coupang.com/a/${slug}`;
    const orig = Math.round((price * 100) / Math.max(10, 100 - disc));
    const post = {
      items: [{
        product_id: String(10000 + mid),
        source: "arca",
        deeplink: url,
        clean_title: title,
        orig_price: orig,
        sale_price: price,
        discount_rate: disc,
        shipping_label: "로켓와우 무료배송",
        unit_info: unit,
        img_url: img,
      }],
      category_items: [{ category: "food", title, deeplink: url, photo: img, caption: `${title} ${price}원` }],
    };
    db.batch(categoryDeliveryStatements(db, post, "@HOTpang911", mid, new Date(tEnqueue - 1000).toISOString(), null, { nowMs: tEnqueue }));
  };

  // 1) 슬롯(12:00) 전: 세부 품목(커피)은 즉시 발송, 식료품 전체(food) 3건은 대기
  addFoodDeal(101, "맥심 모카골드 커피믹스 180T", "coffee1", 19900, 42, "개당 111원");
  addFoodDeal(102, "스팸 클래식 200g 9개", "spam1", 23100, 53, "100g당 1,283원");
  addFoodDeal(103, "오리온 무뚝뚝 고구마칩 14개", "chip1", 13860, 28, "봉당 990원");

  const sent = [];
  const telegram = async (_env, method, args) => { sent.push({ method, ...args }); };
  await drainCategoryDeliveries(env, telegram, kst("2026-12-08T11:55:00"));
  assert.equal(sent.length, 1);
  assert.equal(sent[0].chat_id, "u_sub");
  assert.equal(sent[0].method, "copyMessage");

  // 2a) 12:00 슬롯 ~ 25분 유예 구간: 워커는 건너뛰고 전단지 러너가 claimReadyFoodDigests로 확보 가능
  sent.length = 0;
  await drainCategoryDeliveries(env, telegram, kst("2026-12-08T12:05:00"));
  assert.equal(sent.length, 0);

  const claimedRes = await claimReadyFoodDigests(env, kst("2026-12-08T12:05:00"));
  assert.equal(claimedRes.batches.length, 2);
  const broadBatch = claimedRes.batches.find((b) => b.chat_id === "u_broad");
  assert.equal(broadBatch.items[0].deeplink, "https://link.coupang.com/a/spam1");
  assert.ok(broadBatch.items[0].orig_price > broadBatch.items[0].sale_price);
  assert.equal(broadBatch.items[0].img_url, "https://thumbnail.coupangcdn.com/sample.jpg");

  // u_broad는 전단지 발송 완료(ack sent), u_overflow는 ready로 복귀 후 25분 유예 만료 시 워커 폴백 sendPhoto 발송
  await ackFoodDigestDelivery(env, { chat_id: "u_broad", row_ids: broadBatch.row_ids, state: "sent" }, kst("2026-12-08T12:05:00"));
  const repeatedAck = await ackFoodDigestDelivery(env, {chat_id:"u_broad", row_ids:broadBatch.row_ids, state:"ready"});
  assert.equal(repeatedAck.updated, 0);
  const overBatch = claimedRes.batches.find((b) => b.chat_id === "u_overflow");
  await ackFoodDigestDelivery(env, { chat_id: "u_overflow", row_ids: overBatch.row_ids, state: "ready", retry_after_sec: 0 }, kst("2026-12-08T12:00:00"));

  sent.length = 0;
  await drainCategoryDeliveries(env, telegram, kst("2026-12-08T12:00:00") + FOOD_FLYER_GRACE_MS);
  assert.equal(sent.length, 1);
  const overMsg = sent[0];
  assert.equal(overMsg.chat_id, "u_overflow");
  assert.equal(overMsg.method, "sendPhoto");
  assert.equal(overMsg.disable_notification, false);
  assert.match(overMsg.caption, /🍽️ <b>\[식료품 핫딜 3건 모아보기\]<\/b>/);
  assert.match(overMsg.caption, /<s>[\d,]+원<\/s> → <b>/);
  assert.ok(overMsg.caption.includes("https://link.coupang.com/a/spam1"));
  assert.ok(!JSON.stringify(overMsg).includes("workers.dev"));
  assert.equal(overMsg.reply_markup.inline_keyboard[0][0].callback_data, "categories:menu:food");
  assert.equal(overMsg.reply_markup.inline_keyboard[0][1].url, "https://t.me/HOTpang911");
  assert.deepEqual(
    sqlite.prepare("SELECT state FROM category_deliveries WHERE chat_id='u_broad'").all().map((r) => r.state),
    ["food_shown", "food_message", "food_shown"]
  );
  assert.deepEqual(
    sqlite.prepare("SELECT state FROM category_deliveries WHERE chat_id='u_overflow'").all().map((r) => r.state),
    ["food_shown", "food_message", "food_shown"]
  );

  // 3) 7건 적재 시 할인율 순 상위 4건 + "외 3건은 @HOTpang911 채널에서 확인하세요." (유예 만료/비활성 시 워커 폴백)
  sqlite.exec("DELETE FROM category_deliveries");
  sqlite.exec("DELETE FROM category_subscriptions");
  await categoryMenu(db, "u_seven", "food:1");
  sqlite.prepare("UPDATE category_subscriptions SET since=?").run("2026-12-07T00:00:00.000Z");
  for (let i = 1; i <= 7; i += 1) {
    addFoodDeal(200 + i, `식품특가 ${i}번`, `seven_${i}`, 10000 + i * 100, 15 + i * 5, "", "");
  }
  sent.length = 0;
  await drainCategoryDeliveries(env, telegram, kst("2026-12-08T12:25:00"));
  assert.equal(sent.length, 1);
  assert.equal(sent[0].method, "sendMessage");
  assert.match(sent[0].text, new RegExp(`🍽️ <b>\\[식료품 핫딜 ${FOOD_DIGEST_MAX_ITEMS}건 모아보기\\]<\\/b>`));
  assert.ok(sent[0].text.includes("식품특가 7번"));
  assert.ok(!sent[0].text.includes("식품특가 1번"));
  assert.ok(sent[0].text.includes("외 3건은 @HOTpang911 채널에서 확인하세요."));
  const counts = sqlite.prepare("SELECT state, COUNT(*) AS n FROM category_deliveries WHERE chat_id='u_seven' GROUP BY state").all();
  assert.deepEqual(Object.fromEntries(counts.map(r => [r.state, r.n])), {food_message:1, food_shown:3, food_omitted:3});

  // 4) 1건만 대기 중이면 전단지 러너는 미확보(batches=[]) + 워커는 유예 없이 즉시 단건(copyMessage) 발송
  sqlite.exec("DELETE FROM category_deliveries");
  addFoodDeal(301, "단건 식료품 특가", "single1", 9900, 35);
  assert.equal((await claimReadyFoodDigests(env, kst("2026-12-08T12:00:00"))).batches.length, 0);
  sent.length = 0;
  await drainCategoryDeliveries(env, telegram, kst("2026-12-08T12:00:00"));
  assert.equal(sent.length, 1);
  assert.equal(sent[0].method, "copyMessage");

  // 5) 429 재시도 대기 & 403 차단 시 구독 해제 및 blocked 기록
  sqlite.exec("DELETE FROM category_deliveries");
  addFoodDeal(401, "재시도 식료품 A", "r1", 9900, 35, "", "");
  addFoodDeal(402, "재시도 식료품 B", "r2", 8900, 40, "", "");
  await drainCategoryDeliveries(env, async () => { throw Object.assign(Error("rate"), { status: 429, retryAfter: 30 }); }, kst("2026-12-08T12:25:00"));
  assert.deepEqual(
    sqlite.prepare("SELECT state, available_at FROM category_deliveries WHERE chat_id='u_seven'").all().map((r) => [r.state, r.available_at]),
    [["ready", kst("2026-12-08T12:25:30")], ["ready", kst("2026-12-08T12:25:30")]]
  );
  await drainCategoryDeliveries(env, async () => { throw Object.assign(Error("blocked"), { status: 403 }); }, kst("2026-12-08T12:55:00"));
  assert.deepEqual(
    sqlite.prepare("SELECT state FROM category_deliveries WHERE chat_id='u_seven'").all().map((r) => r.state),
    ["blocked", "blocked"]
  );
  assert.equal(sqlite.prepare("SELECT COUNT(*) AS c FROM category_subscriptions WHERE chat_id='u_seven'").get().c, 0);

  // 5b) messageId=0 즉시 DM 분리 적재 시 sendPhoto 사용 & 동일 event_key 채널 후속 등록은 중복 차단
  sqlite.exec("DELETE FROM category_deliveries");
  await categoryMenu(db, "u_it", "it:1");
  sqlite.prepare("UPDATE category_subscriptions SET since=?").run("2026-12-07T00:00:00.000Z");
  const evItem = {
    event_key: "deal:arca_it_99",
    category: "it",
    title: "로지텍 MX 마스터 3S",
    deeplink: "https://link.coupang.com/a/mx3s",
    photo: "https://thumbnail.coupangcdn.com/mx3s.jpg",
    caption: "<b>로지텍 MX 마스터 3S</b>",
    sale_price: 99000,
    discount_rate: 25,
  };
  db.batch(categoryDeliveryStatements(db, { category_items: [evItem] }, "@HOTpang911", 0, new Date(tEnqueue).toISOString(), null, { nowMs: tEnqueue }));
  db.batch(categoryDeliveryStatements(db, { category_items: [evItem] }, "@HOTpang911", 999, new Date(tEnqueue + 60000).toISOString(), null, { nowMs: tEnqueue + 60000 }));
  assert.equal(sqlite.prepare("SELECT COUNT(*) AS c FROM category_deliveries WHERE chat_id='u_it' AND event_key='deal:arca_it_99'").get().c, 1);
  sent.length = 0;
  await drainCategoryDeliveries(env, telegram, tEnqueue);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].chat_id, "u_it");
  assert.equal(sent[0].method, "sendPhoto");

  // 6) "🔔 세부 품목만 받기" 버튼(categories:menu:food) 클릭 시 모음 DM 덮어쓰지 않고 새 식료품 메뉴 전송
  const digestCheck = buildFoodDigestMessage([
    { title: "테스트 라면", sale_price: 5900, discount_rate: 40, shipping_label: "무료배송", deeplink: "https://link.coupang.com/a/test" },
  ]);
  assert.equal(digestCheck.reply_markup.inline_keyboard[0][0].callback_data, "categories:menu:food");

  const origFetch = globalThis.fetch;
  const tgCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    tgCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: { message_id: 901 } }), { status: 200 });
  };
  try {
    await handleTelegramUpdate(
      {
        update_id: 9001,
        callback_query: {
          id: "cb-food-sub",
          from: { id: 5555 },
          message: { message_id: 888, chat: { id: 5555, type: "private" } },
          data: "categories:menu:food",
        },
      },
      env,
      "https://hotpang-click.example.workers.dev",
      null
    );
  } finally {
    globalThis.fetch = origFetch;
  }
  const sendFoodMenu = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 5555);
  assert.ok(sendFoodMenu);
  assert.match(sendFoodMenu.body.text, /🔔 식료품 알림/);
  assert.ok(sendFoodMenu.body.reply_markup.inline_keyboard.flat().some((b) => b.callback_data === "categories:food.coffee:1"));
  assert.equal(tgCalls.some((c) => c.url.endsWith("/editMessageText")), false);

  sqlite.close();
});

test("마감된 채널 딜 자동 취소 및 식료품 모음 메타·option_key 보강과 만료 서명 이미지 치환", async () => {
  const kst = (isoLocal) => Date.parse(isoLocal + "+09:00");
  const sqlite = new DatabaseSync(":memory:");
  sqlite.exec(readFileSync(new URL("../category_alerts.sql", import.meta.url), "utf8"));
  sqlite.exec(`
    CREATE TABLE posted_messages(message_id INTEGER, all_closed INTEGER, items_json TEXT, posted_at TEXT);
    CREATE TABLE links(deal_id TEXT, product_id TEXT, target_url TEXT, option_key TEXT, shipping_label TEXT, unit_info TEXT, source TEXT, created_at TEXT);
  `);
  const db = {
    prepare(sql) {
      const stmt = sqlite.prepare(sql);
      return {
        run: () => stmt.run(),
        all: () => ({ results: stmt.all() }),
        first: () => stmt.get(),
        bind(...args) {
          return {
            run: () => stmt.run(...args),
            all: () => ({ results: stmt.all(...args) }),
            first: () => stmt.get(...args),
          };
        },
      };
    },
    batch(statements) { return statements.map((s) => s.run()); },
  };
  const env = { DB: db };
  const tEnqueue = kst("2026-12-20T09:00:00");
  const tSlot = kst("2026-12-20T12:00:00");
  const tNow = kst("2026-12-20T12:30:00");
  const expiredSec = Math.floor(tNow / 1000) - 300;
  const expiredImg = `https://ac.arca.live/20261220/old.png?expires=${expiredSec}&key=abc`;
  const permFoodImg = "https://thumbnail.coupangcdn.com/live1.jpg";
  const permItImg = "https://thumbnail.coupangcdn.com/it1.jpg";

  await categoryMenu(db, "u_food", "food:1");
  await categoryMenu(db, "u_it", "it:1");
  sqlite.prepare("UPDATE category_subscriptions SET since=?").run("2026-12-19T00:00:00.000Z");

  const menuFood = await categoryMenu(db, "u_food");
  assert.match(menuFood.text, /📌 켜진 알림: 식료품/);

  sqlite.prepare("INSERT INTO posted_messages VALUES (?, ?, ?, ?)").run(
    701,
    1,
    JSON.stringify([{ deal_id: "arca_closed_1", product_id: "900", deeplink: "https://link.coupang.com/a/closed1", closed: true }]),
    new Date(tEnqueue).toISOString()
  );
  sqlite.prepare("INSERT INTO posted_messages VALUES (?, ?, ?, ?)").run(
    702,
    0,
    JSON.stringify([{
      deal_id: "arca_live_1",
      product_id: "111",
      deeplink: "https://link.coupang.com/a/live1",
      option_key: "pid:111:vid:222",
      shipping_label: "로켓프레시 · 와우 15,000원 이상 무료배송",
      unit_info: "개당 1,000원",
      img_url: permFoodImg,
      closed: false,
    }]),
    new Date(tEnqueue).toISOString()
  );
  sqlite.prepare("INSERT INTO links VALUES (?, ?, ?, ?, ?, ?, ?, ?)").run(
    "arca_live_2",
    "333",
    "https://link.coupang.com/a/live2",
    "pid:333:vid:444",
    "와우 무료배송",
    "100g당 500원",
    "arca",
    new Date(tEnqueue).toISOString()
  );

  // IT 단건용 채널 게시물 (700 마감, 703 영구이미지 대체)
  sqlite.prepare("INSERT INTO posted_messages VALUES (?, ?, ?, ?)").run(
    700,
    1,
    JSON.stringify([{ deal_id: "it_closed_1", product_id: "700", deeplink: "https://link.coupang.com/a/itclosed", closed: true }]),
    new Date(tEnqueue).toISOString()
  );
  sqlite.prepare("INSERT INTO posted_messages VALUES (?, ?, ?, ?)").run(
    703,
    0,
    JSON.stringify([{
      deal_id: "it_live_replaced",
      product_id: "703",
      deeplink: "https://link.coupang.com/a/itlive",
      img_url: permItImg,
      closed: false,
    }]),
    new Date(tEnqueue).toISOString()
  );

  const mkFood = (eventKey, title, url, disc) => ({
    event_key: eventKey,
    category: "food",
    title,
    deeplink: url,
    photo: expiredImg,
    sale_price: 9970,
    orig_price: 15000,
    discount_rate: disc,
    shipping_label: "로켓 무료배송",
    caption: title,
  });

  db.batch(categoryDeliveryStatements(db, {
    category_items: [
      mkFood("deal:arca_closed_1", "마감된 식품", "https://link.coupang.com/a/closed1", 60),
      mkFood("deal:arca_live_1", "필라델피아 크림치즈", "https://link.coupang.com/a/live1", 35),
      mkFood("deal:arca_live_2", "신선식품 특가", "https://link.coupang.com/a/live2", 28),
    ],
  }, "@HOTpang911", 0, new Date(tEnqueue).toISOString(), null, { nowMs: tEnqueue }));

  // 1) claimReadyFoodDigests: 마감 건 자동 cancelled + option_key/배송/이미지 보강 + 만료 이미지 제거
  const claimed = await claimReadyFoodDigests(env, tNow);
  assert.equal(claimed.batches.length, 1);
  const batch = claimed.batches[0];
  assert.equal(batch.chat_id, "u_food");
  assert.equal(batch.items.length, 2);
  assert.equal(batch.items[0].deal_id, "arca_live_1");
  assert.equal(batch.items[0].option_key, "pid:111:vid:222");
  assert.equal(batch.items[0].shipping_label, "로켓프레시 · 와우 15,000원 이상 무료배송");
  assert.equal(batch.items[0].img_url, permFoodImg);
  assert.equal(batch.items[1].deal_id, "arca_live_2");
  assert.equal(batch.items[1].option_key, "pid:333:vid:444");
  assert.equal(batch.items[1].unit_info, "100g당 500원");
  assert.equal(batch.items[1].img_url, "");
  assert.equal(
    sqlite.prepare("SELECT state FROM category_deliveries WHERE event_key='deal:arca_closed_1'").get().state,
    "cancelled"
  );

  // 2) 워커 폴백 sendPhoto는 만료 서명 이미지 대신 영구 쿠팡 이미지를 선택
  await ackFoodDigestDelivery(env, { chat_id: "u_food", row_ids: batch.row_ids, state: "ready", retry_after_sec: 0 }, tSlot);
  sqlite.prepare("UPDATE category_deliveries SET available_at=? WHERE event_key IN ('deal:arca_live_1','deal:arca_live_2')").run(tSlot);

  // 3) IT 단건: 마감 copyMessage 차단, 대체 없는 만료 이미지는 sendMessage, 대체 있는 만료 이미지는 영구 이미지 sendPhoto
  db.batch(categoryDeliveryStatements(db, {
    category_items: [{ event_key: "deal:it_closed_1", category: "it", title: "마감 IT", deeplink: "https://link.coupang.com/a/itclosed", caption: "x" }],
  }, "@HOTpang911", 700, new Date(tEnqueue).toISOString(), null, { nowMs: tNow }));
  db.batch(categoryDeliveryStatements(db, {
    category_items: [
      { event_key: "deal:it_expired_img", category: "it", title: "만료 이미지 IT", deeplink: "https://link.coupang.com/a/itexp", photo: expiredImg, caption: "만료 IT" },
      { event_key: "deal:it_live_replaced", category: "it", title: "대체 이미지 IT", deeplink: "https://link.coupang.com/a/itlive", photo: expiredImg, caption: "대체 IT" },
    ],
  }, "@HOTpang911", 0, new Date(tEnqueue).toISOString(), null, { nowMs: tNow }));

  const sent = [];
  await drainCategoryDeliveries(env, async (_e, method, args) => { sent.push({ method, ...args }); }, tNow);

  const foodMsg = sent.find((m) => m.chat_id === "u_food");
  assert.ok(foodMsg);
  assert.equal(foodMsg.method, "sendPhoto");
  assert.equal(foodMsg.photo, permFoodImg);
  assert.ok(!foodMsg.caption.includes("마감된 식품"));
  const foodLines = foodMsg.caption.split("\n");
  assert.ok(foodLines[0].startsWith("🍽️ <b>[식료품 핫딜"));
  assert.equal(foodLines[1], "<blockquote><b>📢 이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다.</b></blockquote>");

  assert.equal(
    sqlite.prepare("SELECT state FROM category_deliveries WHERE event_key='deal:it_closed_1'").get().state,
    "cancelled"
  );
  const itExp = sent.find((m) => m.chat_id === "u_it" && m.text === "만료 IT");
  assert.ok(itExp);
  assert.equal(itExp.method, "sendMessage");
  const itLive = sent.find((m) => m.chat_id === "u_it" && m.caption === "대체 IT");
  assert.ok(itLive);
  assert.equal(itLive.method, "sendPhoto");
  assert.equal(itLive.photo, permItImg);

  sqlite.close();
});

test("식료품 모음 DM과 분야 알림 메타에 price_condition(쿠폰 적용가)이 보존·표시된다", () => {
  const digest = buildFoodDigestMessage([
    {
      title: "오뚜기 진라면 순한맛 컵 65g, 6개",
      orig_price: 6480,
      sale_price: 3570,
      discount_rate: 44,
      price_condition: "coupon",
      shipping_label: "로켓와우 무료배송",
      deeplink: "https://link.coupang.com/a/jE4CSq48jI",
    },
  ]);
  assert.ok(digest.text.includes("3,570원</b> · 쿠폰 적용가 · 로켓와우 무료배송"));

  const sqlite = new DatabaseSync(":memory:");
  sqlite.exec(readFileSync(new URL("../category_alerts.sql", import.meta.url), "utf8"));
  sqlite.exec("CREATE TABLE posted_messages(message_id INTEGER, posted_at TEXT)");
  const db = {
    prepare(sql) {
      const stmt = sqlite.prepare(sql);
      return {
        bind(...args) {
          return {
            run: () => stmt.run(...args),
            all: () => ({ results: stmt.all(...args) }),
            first: () => stmt.get(...args),
          };
        },
      };
    },
    batch(statements) {
      return statements.map((s) => s.run());
    },
  };
  sqlite.prepare("INSERT INTO category_subscriptions(chat_id, category, since) VALUES ('u1', 'food', '2026-01-01T00:00:00Z')").run();
  const stmts = categoryDeliveryStatements(
    db,
    {
      category_items: [
        {
          event_key: "deal:jin_coupon",
          category: "food",
          title: "오뚜기 진라면 순한맛 컵 65g, 6개",
          sale_price: 3570,
          price_condition: "coupon",
          shipping_label: "로켓와우 무료배송",
          deeplink: "https://link.coupang.com/a/jE4CSq48jI",
          caption: "x",
        },
      ],
    },
    "@HOTpang911",
    953,
    "2026-12-21T10:42:00Z"
  );
  db.batch(stmts);
  const row = sqlite.prepare("SELECT payload FROM category_deliveries WHERE event_key='deal:jin_coupon'").get();
  const parsed = JSON.parse(row.payload);
  assert.equal(parsed.meta.price_condition, "coupon");
  sqlite.close();
});

test("토스 분야 알림 Option B(파란 버튼·PNG 모음 제외)와 sending 복구·좀비 ready 정리", async () => {
  const sqlite = new DatabaseSync(":memory:");
  sqlite.exec(`
    CREATE TABLE category_subscriptions(chat_id TEXT NOT NULL, category TEXT NOT NULL, since TEXT NOT NULL, PRIMARY KEY(category, chat_id));
    CREATE TABLE category_deliveries(id INTEGER PRIMARY KEY, chat_id TEXT NOT NULL, category TEXT NOT NULL, event_key TEXT NOT NULL,
      payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'ready', available_at INTEGER NOT NULL, created_at INTEGER NOT NULL, UNIQUE(chat_id, event_key));
    CREATE TABLE posted_messages(message_id INTEGER PRIMARY KEY, all_closed INTEGER DEFAULT 0, posted_at TEXT, items_json TEXT);
    CREATE TABLE links(code TEXT PRIMARY KEY, deal_id TEXT, product_id TEXT, target_url TEXT, option_key TEXT, shipping_label TEXT, unit_info TEXT, created_at TEXT);
  `);
  const db = {
    prepare(sql) {
      const stmt = sqlite.prepare(sql);
      return {
        bind(...args) {
          return {
            run: () => { const r = stmt.run(...args); return { meta: { changes: Number(r.changes || 0) } }; },
            all: () => ({ results: stmt.all(...args) }),
            first: () => stmt.get(...args),
          };
        },
        run: () => { const r = stmt.run(); return { meta: { changes: Number(r.changes || 0) } }; },
        all: () => ({ results: stmt.all() }),
        first: () => stmt.get(),
      };
    },
    batch(stmts) {
      return stmts.map((s) => s.run());
    },
  };
  const nowMs = Date.now();
  sqlite.prepare("INSERT INTO category_subscriptions VALUES ('u1', 'food', '2026-01-01T00:00:00Z')").run();
  const stmts = categoryDeliveryStatements(
    db,
    {
      category_items: [
        {
          event_key: "deal:toss_1", mall: "toss", source: "toss_jirum", category: "food",
          title: "토스 만두 1kg", sale_price: 9900, deeplink: "https://toss.shopping/_m/abc", caption: "toss",
        },
      ],
    },
    "@HOTpang911",
    2001,
    new Date(nowMs).toISOString(),
    [["food", "food.instant"]],
    { nowMs }
  );
  db.batch(stmts);
  const tossRow = sqlite.prepare("SELECT payload FROM category_deliveries WHERE event_key='deal:toss_1'").get();
  const tossPayload = JSON.parse(tossRow.payload);
  assert.equal(tossPayload.meta.mall, "toss");
  assert.match(tossPayload.args.reply_markup.inline_keyboard[0][0].text, /^💙/);

  // 2nd toss food row -> claimReadyFoodDigests must exclude Toss from PNG digest
  sqlite.prepare("INSERT INTO category_deliveries VALUES (2, 'u1', 'food', 'deal:toss_2', ?, 'ready', ?, ?)").run(
    tossRow.payload, nowMs - 1000, nowMs - 1000
  );
  sqlite.prepare("UPDATE category_deliveries SET available_at=? WHERE id=1").run(nowMs - 1000);
  const claimed = await claimReadyFoodDigests({ DB: db }, nowMs);
  assert.equal(claimed.batches.length, 0);

  // Stuck 'sending' (>15m) recovers to 'ready'; zombie 'ready' (>24h) cancels
  sqlite.prepare("INSERT INTO category_subscriptions VALUES ('u1', 'living', '2026-01-01T00:00:00Z')").run();
  sqlite.prepare("INSERT INTO category_deliveries VALUES (3, 'u1', 'living', 'deal:stuck', ?, 'sending', ?, ?)").run(
    JSON.stringify({ method: "sendMessage", args: { text: "ok" }, meta: { mall: "coupang" } }),
    nowMs - 20 * 60 * 1000, nowMs - 25 * 60 * 1000
  );
  sqlite.prepare("INSERT INTO category_deliveries VALUES (4, 'u1', 'living', 'deal:zombie', ?, 'ready', ?, ?)").run(
    JSON.stringify({ method: "sendMessage", args: { text: "old" }, meta: { mall: "coupang" } }),
    nowMs - 26 * 3600 * 1000, nowMs - 26 * 3600 * 1000
  );
  const sent = [];
  await drainCategoryDeliveries({ DB: db }, async (_e, method, body) => { sent.push({ method, body }); }, nowMs);
  assert.equal(sqlite.prepare("SELECT state FROM category_deliveries WHERE id=3").get().state, "sent");
  assert.equal(sqlite.prepare("SELECT state FROM category_deliveries WHERE id=4").get().state, "cancelled");
  sqlite.close();
});
