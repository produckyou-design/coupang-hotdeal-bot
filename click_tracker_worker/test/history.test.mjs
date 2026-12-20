import test from "node:test";
import assert from "node:assert/strict";
import worker from "../src/index.js";
import history from "../../history_worker/index.mjs";

test("외부 요청은 인증을 거치고 백업 서비스에는 인증키를 넘기지 않는다", async () => {
  const url = "https://example.test/api/history/cloud/latest";
  let called = 0;
  const env = {
    CLICK_TRACKER_API_KEY: "fixture",
    PRICE_ARCHIVE: { fetch(target, options) {
      called++;
      assert.equal(options.headers.has("Authorization"), false);
      assert.equal(target, "https://history.internal/cloud/latest");
      return new Response(null);
    }},
  };
  assert.equal((await worker.fetch(new Request(url), env)).status, 401);
  assert.equal(called, 0);
  await worker.fetch(new Request(url, {headers: {Authorization: "Bearer fixture"}}), env);
  assert.equal(called, 1);
});

test("이력 축소, 동시 쓰기, 직접 삭제를 거부하고 보존본은 한 번만 만든다", async () => {
  const store = new Map();
  let sequence = 0;
  const env = {HISTORY: {
    head: key => store.get(key),
    get: key => store.get(key),
    put(key, body, options) {
      const etag = String(++sequence);
      const obj = {etag, httpEtag: '"' + etag + '"', customMetadata: options.customMetadata, body};
      store.set(key, obj);
      return obj;
    },
  }};
  const send = (previous, stats, method="PUT", key="cloud/latest") =>
    history.fetch(new Request("https://history.internal/" + key, {
      method, body: method === "PUT" ? "snapshot" : null,
      headers: {"X-History":stats,"X-Digest":"a".repeat(64),"X-Previous":previous},
    }), env);
  assert.equal((await send("empty","10,4,4")).status,204);
  assert.equal(store.size,3);
  const previous = store.get("latest/cloud.gz").httpEtag;
  assert.equal((await send("empty","11,4,5")).status,412);
  for (const stats of ["9,4,4","11,3,4","11,4,3"]) {
    assert.equal((await send(previous,stats)).status,409);
  }
  assert.equal((await send(previous,"11,4,5")).status,204);
  assert.equal(sequence,4);
  assert.equal((await send(previous,"11,4,5","DELETE")).status,405);
  assert.equal((await send(previous,"11,4,5","PUT","cloud/seed")).status,405);
  assert.equal((await send(previous,"11,4,5","HEAD","pc/latest")).status,404);
  assert.equal((await send("empty","100,0,0","PUT","pc/prices")).status,204);
  assert.equal(store.size,4);
  const receipt = store.get("prices/pc.gz").httpEtag;
  assert.equal((await send(receipt,"90,0,0","PUT","pc/prices")).status,204);
  assert.equal((await send("empty","100,0,0","HEAD","pc/latest")).status,404);
});
