import test from "node:test";
import assert from "node:assert/strict";
import {dealPreview,firstDealPreview,unitPricePreview} from "../src/deal_preview.js";
import {handleTelegramUpdate} from "../src/telegram_bot.js";

test("단가 목업은 관리자 개인 대화에서만 사진과 원본 구매 링크를 유지한다", async t => {
  const url = "https://link.coupang.com/a/mock";
  const initial = unitPricePreview("start",url);
  assert.equal(unitPricePreview("start","https://example.com/r/mock"),null);
  const env = {TELEGRAM_ADMIN_CHAT_ID:"42",TELEGRAM_BOT_TOKEN:"test"};
  const calls = [];
  t.mock.method(globalThis,"fetch",async (path,req) => {
    calls.push([String(path).split("/").at(-1), JSON.parse(req.body)]);
    return Response.json({ok:true,result:true});
  });
  const message = {chat:{id:42,type:"private"},message_id:12,photo:[{file_id:"image"}],reply_markup:initial.reply_markup};
  const tap = (data,id=42) => handleTelegramUpdate({callback_query:{id:"tap",message,from:{id},data}},env);
  await tap("unitdemo:save",43);
  await tap("unitdemo:save");
  await tap("unitdemo:example");
  assert.deepEqual(calls.map(c=>c[0]),["answerCallbackQuery","answerCallbackQuery","editMessageCaption","answerCallbackQuery","sendPhoto"]);
  assert.equal(calls.at(-1)[1].photo,"image");
  assert.equal(calls.at(-1)[1].reply_markup.inline_keyboard[0][0].url,url);
  assert.match(calls.at(-1)[1].caption,/650원/);
});

test("같은 분야 버튼으로 즉시 켜고 끄며 선택한 분야의 알림을 미리 본다", () => {
  const open = payload => dealPreview(payload);
  const rows = page => page.reply_markup.inline_keyboard;
  const click = (page,row,column=0) => open(rows(page)[row][column].callback_data);
  const home = open(firstDealPreview);
  assert.equal(rows(home).flat().length,4);
  assert.doesNotMatch(JSON.stringify(home),/%/);
  const food = click(home,0,1);
  assert.match(food.text,/드립백 커피/);
  assert.doesNotMatch(food.text,/이어폰/);
  assert.equal(rows(food).flat().length,4);
  assert.equal(rows(food)[0][1].text,"✅ 식품·음료");
  assert.match(food.text,/드립백 커피 30개 · <b>15,600원 · 13\.3%↓/);
  assert.match(food.text,/30일 관측 최저 18,000원 대비 2,400원 절약/);
  assert.match(food.text,/1개당 520원 · 무료배송 · 상품 쿠폰 적용가/);
  assert.doesNotMatch(JSON.stringify(food.reply_markup),/%/);
  assert.equal(food.text.match(/%↓/g).length,1);
  const both = click(food,0,0);
  assert.deepEqual(rows(both)[0].map(b=>b.text),["✅ 가전·IT","✅ 식품·음료"]);
  const foodOff = click(both,0,1);
  assert.deepEqual(rows(foodOff)[0].map(b=>b.text),["✅ 가전·IT","▫️ 식품·음료"]);
  assert.match(click(foodOff,0).text,/받는 알림이 없어요/);
  assert.deepEqual(open("honeydemo:v2:sample:1:2"),food);
  assert.deepEqual(open("honeydemo:filter:0:30:0"),home);
  assert.equal(open("honeydemo:v2:home:0:16"),null);
  assert.equal(open("honeydemo:filter:9:30:0"),null);
});

test("운영 구독 저장소 접근 없이 관리자 개인 대화의 목업 메시지만 편집한다", async t => {
  const calls = [];
  t.mock.method(globalThis,"fetch",async (url,req)=>{
    calls.push([String(url).split("/").at(-1),JSON.parse(req.body)]);
    return Response.json({ok:true,result:true});
  });
  const env = {TELEGRAM_ADMIN_CHAT_ID:"42",TELEGRAM_BOT_TOKEN:"test"};
  const message = {message_id:15,chat:{id:42,type:"private"},from:{id:42},text:"/dealpreview"};
  const tap = (msg,uid) => ({callback_query:{id:"preview",data:firstDealPreview,message:msg,from:{id:uid}}});
  await handleTelegramUpdate({message},env);
  await handleTelegramUpdate(tap(message,42),env);
  assert.deepEqual(calls.map(x=>x[0]),["sendMessage","answerCallbackQuery","editMessageText"]);
  assert.equal(calls.at(-1)[1].message_id,15);
  calls.length = 0;
  await handleTelegramUpdate(tap(message,8),env);
  await handleTelegramUpdate(tap({...message,chat:{id:-1,type:"group"}},42),env);
  assert.deepEqual(calls.map(x=>x[0]),["answerCallbackQuery","answerCallbackQuery"]);
});
