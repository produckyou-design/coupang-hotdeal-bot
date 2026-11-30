import test from "node:test";
import assert from "node:assert/strict";
import {guideWelcome,guidePicker,handleGuideTap} from "../src/alert_guide.js";

test("첫 안내에서 여러 분야를 고르고 원하는 사진 DM 한 건만 체험한다", async ()=>{
  const rows = x=>x.reply_markup.inline_keyboard;
  assert.equal(rows(guideWelcome())[0][0].callback_data,"guide:pick:0:0");
  assert.equal(rows(guidePicker(0,0)).flat().length,5);
  for (const [i,label] of ["가전·IT","식료품","의류","생활용품","반려동물"].entries()) {
    const picker = guidePicker(31,i);
    assert.equal(rows(picker).flat().filter(b=>b.text.startsWith("✅")).length,5);
    const example = rows(picker).at(-1)[0];
    assert.match(example.text,new RegExp(label));
    const calls=[];
    const send=async (_,method,args)=>{calls.push({method,args});};
    const query = {id:"q",from:{id:1},message:{chat:{id:1,type:"private"},message_id:2},data:example.callback_data};
    await handleGuideTap({TELEGRAM_ADMIN_CHAT_ID:"1"},send,query);
    assert.deepEqual(calls.map(c=>c.method),["answerCallbackQuery","editMessageReplyMarkup",i===2?"sendPhoto":"copyMessage"]);
    assert.match(calls.at(-1).args.caption,/기준 예시 가격/);
    assert.equal(rows(calls.at(-1).args)[1][0].callback_data,"categories:menu");
    calls.length=0;
    await handleGuideTap({TELEGRAM_ADMIN_CHAT_ID:"9"},send,query);
    assert.deepEqual(calls.map(c=>c.method),["answerCallbackQuery"]);
  }
});
