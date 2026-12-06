import test from "node:test";
import assert from "node:assert/strict";
import samples from "../src/guide_samples.json" with {type:"json"};
import {categoryLabels} from "../src/category_alerts.js";
import {guideWelcome,guidePicker,handleGuideTap} from "../src/alert_guide.js";

test("첫 안내에서 여러 분야를 고르고 원하는 사진 DM 한 건만 체험한다", async ()=>{
  const rows = x=>x.reply_markup.inline_keyboard;
  const entries = [...categoryLabels];
  const allMask = (1 << entries.length) - 1;
  assert.equal(rows(guideWelcome())[0][0].callback_data,"guide:pick:0:0");
  const initRows = rows(guidePicker(0,0));
  assert.equal(initRows.flat().length,14);
  assert.ok(initRows.every(r=>r.length <= 3));
  for (const [i,[key,label]] of entries.entries()) {
    assert.ok(String(samples[key].url || "").startsWith("https://link.coupang.com/"));
    assert.ok(!String(samples[key].url || "").includes("subid="));
    assert.ok(!String(samples[key].url || "").includes("workers.dev"));
    const picker = guidePicker(allMask,i);
    assert.equal(rows(picker).flat().filter(b=>b.text.startsWith("✅")).length,entries.length);
    const example = rows(picker).at(-1)[0];
    assert.match(example.text,new RegExp(label));
    const calls=[];
    const send=async (_,method,args)=>{calls.push({method,args});};
    const query = {id:"q",from:{id:1},message:{chat:{id:1,type:"private"},message_id:2},data:example.callback_data};
    await handleGuideTap({TELEGRAM_ADMIN_CHAT_ID:"1"},send,query);
    assert.deepEqual(calls.map(c=>c.method),["answerCallbackQuery","editMessageReplyMarkup",samples[key].message?"copyMessage":"sendPhoto"]);
    assert.match(calls.at(-1).args.caption,/기준 예시 가격/);
    assert.equal(rows(calls.at(-1).args)[1][0].callback_data,"categories:menu");
    calls.length=0;
    await handleGuideTap({TELEGRAM_ADMIN_CHAT_ID:"9"},send,query);
    assert.deepEqual(calls.map(c=>c.method),["answerCallbackQuery"]);
  }
});
