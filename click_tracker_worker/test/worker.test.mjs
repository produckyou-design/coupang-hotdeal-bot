import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import {
  classifySubId,
  formatChannelSplitBlock,
  formatDailySalesBlock,
  formatOrderSourceBadge,
  generateCoupangAuthHeader,
  summarizePartnerStats,
  summarizeTopItems,
} from "../src/coupang_api.js";
import {
  compareOffers,
  createPad,
  describeOffer,
  formatRate,
  makeFrac,
  naturalOffer,
  padApply,
  padScreen,
  parseOffer,
  waterRankings,
} from "../src/unit_compare.js";
import worker, { categoryDeliveryCounts, matchLinkAgainstRule, runDailyMaintenance, runScheduledDispatch } from "../src/index.js";
import {
  buildAnalyzerKeyboard,
  diagnoseCoupangUrl,
  extractCoupangUrlFromText,
  formatAlertConditionBadge,
  formatAnalyzerTelegram,
  formatTopItemsDashboardTelegram,
  handleTelegramUpdate,
  resolveCoupangProductIds,
} from "../src/telegram_bot.js";
import { buildLiveBoardPayload, buildMallDigestPayload, mapDisplayCategory, queryActiveChannelDeals } from "../src/live_deals.js";
import { topicFor } from "../src/deal_topics.js";
import { DatabaseSync } from "node:sqlite";

test("발송 결과 집계에서 예약 대기와 오래된 미확인 건을 구분하고 원본은 보존한다", async () => {
  const sqlite = new DatabaseSync(":memory:");
  const now = Date.UTC(2026,11,11);
  const hour = 3600000;
  try {
    sqlite.exec("CREATE TABLE category_deliveries(category, state, created_at, available_at)");
    const add = sqlite.prepare("INSERT INTO category_deliveries VALUES ('food', ?, ?, ?)");
    add.run("ready", now-hour, now+hour);
    add.run("sending", now-30*hour, now-hour);
    add.run("sending", now-30*hour, now-26*hour);
    const db = {prepare: sql => ({bind: (...args) => ({all: async () => ({results:sqlite.prepare(sql).all(...args)})})})};
    const {results} = await categoryDeliveryCounts(db, now-7*24*hour, now);
    assert.deepEqual(Object.fromEntries(results.map(r => [r.state, r.cnt])), {ready:1,sending:1,unconfirmed:1});
    assert.equal(sqlite.prepare("SELECT COUNT(*) AS n FROM category_deliveries WHERE state='sending'").get().n,2);
  } finally {
    sqlite.close();
  }
});

test("공개 채널에 실제 발송된 최근 원글만 한국 날짜와 함께 반환한다", async () => {
  const sqlite = new DatabaseSync(":memory:");
  try {
    sqlite.exec("CREATE TABLE posted_messages(chat_id TEXT, posted_at TEXT, items_json TEXT)");
    const add = sqlite.prepare("INSERT INTO posted_messages VALUES (?, ?, ?)");
    const now = new Date().toISOString();
    const items = JSON.stringify([
      {deal_id: "arca_1", product_id: "10"},
      {deal_id: "toss_deal_1", product_id: "99", source: "toss_dealbago"},
      {deal_id: "dealbago_2", product_id: "10", mall: "toss"},
    ]);
    add.run("@test", now, items);
    add.run("@test", now, items);
    add.run("@test", "2020-01-01T01:00:00Z", JSON.stringify([{deal_id: "expired"}]));
    add.run("private", now, JSON.stringify([{deal_id: "private"}]));
    const env = {
      TELEGRAM_PUBLIC_CHANNEL_ID: "@test",
      CLICK_TRACKER_API_KEY: "test-only",
      DB: {prepare: sql => ({bind: (...params) => ({all: () => ({results: sqlite.prepare(sql).all(...params)})})})},
    };
    const url = "https://test.invalid/api/posts/published-deal-ids?hours=72";
    assert.equal((await worker.fetch(new Request(url), env)).status, 401);
    const res = await worker.fetch(new Request(url, {headers: {Authorization: "Bearer test-only"}}), env);
    const day = new Date(Date.parse(now) + 9 * 3600000).toISOString().slice(0, 10).replaceAll("-", "");
    assert.deepEqual((await res.json()).items, [
      {deal_id: "arca_1", product_id: "10", posted_day: day, mall: "coupang"},
      {deal_id: "toss_deal_1", product_id: "99", posted_day: day, mall: "toss"},
      {deal_id: "dealbago_2", product_id: "10", posted_day: day, mall: "toss"},
    ]);
  } finally {
    sqlite.close();
  }
});

function createMockD1() {
  const store = {
    links: [],
    clicks: [],
    keyword_alerts: [],
    alert_prefs: new Map(),
    channel_stats: new Map(),
    channel_meta: new Map(),
    posted_messages: [],
    category_subscriptions: [],
    category_deliveries: [],
    bot_sessions: new Map(),
    nextAlertId: 1,
    nextClickId: 1,
  };

  function runQuery(sql, args, mode) {
    const s = sql.replace(/\s+/g, " ").trim();

    if (s.startsWith("SELECT COUNT(*) AS bot_users FROM bot_sessions")) {
      return { bot_users: store.bot_sessions.size };
    }
    if (s.startsWith("SELECT chat_id, category, since FROM category_subscriptions")) {
      return { results: [...store.category_subscriptions] };
    }
    if (s.startsWith("WITH deliveries AS")) {
      return {results: store.category_deliveries.filter(r => (r.available_at || r.created_at) >= args[1])
        .map(r => ({...r, cnt:1, kst_date:new Date((r.available_at || r.created_at) + 9*3600000).toISOString().slice(0,10)}))};
    }
    if (s.startsWith("SELECT id, chat_id, keyword, keyword_norm, max_price, min_discount, exclude_terms, hit_count, last_notified_at, created_at FROM keyword_alerts")) {
      return { results: [...store.keyword_alerts].reverse() };
    }
    if (s.startsWith("SELECT chat_id, paused, quiet_night FROM alert_prefs")) {
      return {
        results: Array.from(store.alert_prefs.entries()).map(([chat_id, p]) => ({
          chat_id,
          paused: Number(p?.paused || 0),
          quiet_night: Number(p?.quiet_night ?? 1),
        })),
      };
    }
    if (s.startsWith("SELECT message_id, all_closed, posted_at, items_json FROM posted_messages WHERE posted_at >= ?")) {
      const cutoff = String(args[0] || "");
      return { results: store.posted_messages.filter((p) => String(p.posted_at || "") >= cutoff) };
    }
    if (s.startsWith("SELECT product_id, source, title, sale_price") && s.includes("FROM links WHERE product_id IN")) {
      const want = new Set(args.map((a) => String(a)));
      return { results: store.links.filter((l) => want.has(String(l.product_id))) };
    }
    if (s.startsWith("SELECT state_json FROM bot_sessions")) {
      const row = store.bot_sessions.get(String(args[0]));
      return row ? { state_json: row } : null;
    }
    if (s.startsWith("INSERT INTO bot_sessions")) {
      store.bot_sessions.set(String(args[0]), String(args[1]));
      return { meta: { changes: 1 } };
    }
    if (s.startsWith("SELECT value FROM channel_meta WHERE key =")) {
      const m = /key = '([^']+)'/.exec(s);
      const key = m ? m[1] : String(args[0]);
      return store.channel_meta.has(key) ? { value: store.channel_meta.get(key) } : null;
    }
    if (s.startsWith("DELETE FROM channel_meta WHERE key LIKE 'source_funnel_%'")) {
      const cutoff = String(args[0]);
      let changes = 0;
      for (const k of Array.from(store.channel_meta.keys())) {
        if (k.startsWith("source_funnel_") && k < cutoff) {
          store.channel_meta.delete(k);
          changes += 1;
        }
      }
      return { meta: { changes } };
    }
    if (s.startsWith("INSERT INTO channel_meta")) {
      const m = /VALUES \('([^']+)'/.exec(s);
      const key = m ? m[1] : String(args[0]);
      const val = m ? String(args[0]) : String(args[1]);
      store.channel_meta.set(key, val);
      return { meta: { changes: 1 } };
    }
    if (s.startsWith("SELECT start_count, latest_count, peak_count FROM channel_stats")) {
      return store.channel_stats.get(String(args[0])) || null;
    }
    if (s.startsWith("INSERT INTO channel_stats")) {
      store.channel_stats.set(String(args[0]), {
        kst_date: String(args[0]),
        start_count: Number(args[1]),
        latest_count: Number(args[2]),
        peak_count: Number(args[3]),
      });
      return { meta: { changes: 1 } };
    }
    if (s.startsWith("UPDATE channel_stats")) {
      const row = store.channel_stats.get(String(args[2]));
      if (row) {
        row.latest_count = Number(args[0]);
        row.peak_count = Number(args[1]);
      }
      return { meta: { changes: row ? 1 : 0 } };
    }
    if (s.startsWith("SELECT kst_date, start_count, latest_count, peak_count FROM channel_stats")) {
      const list = Array.from(store.channel_stats.values()).sort((a, b) => b.kst_date.localeCompare(a.kst_date));
      return { results: list.slice(0, 7) };
    }
    if (s.startsWith("SELECT paused, quiet_night FROM alert_prefs")) {
      return store.alert_prefs.get(String(args[0])) || null;
    }
    if (s.startsWith("INSERT INTO alert_prefs")) {
      store.alert_prefs.set(String(args[0]), { paused: Number(args[1]), quiet_night: Number(args[2]) });
      return { meta: { changes: 1 } };
    }
    if (s.startsWith("DELETE FROM alert_prefs")) {
      const had = store.alert_prefs.delete(String(args[0]));
      return { meta: { changes: had ? 1 : 0 } };
    }
    if (s.startsWith("SELECT") && s.includes("FROM keyword_alerts WHERE chat_id = ? AND keyword_norm = ?")) {
      const hit = store.keyword_alerts.find((a) => a.chat_id === String(args[0]) && a.keyword_norm === String(args[1]));
      return hit || null;
    }
    if (s.startsWith("UPDATE keyword_alerts SET keyword =")) {
      const hit = store.keyword_alerts.find((a) => a.chat_id === String(args[4]) && a.keyword_norm === String(args[5]));
      if (hit) {
        hit.keyword = args[0];
        hit.max_price = args[1];
        hit.min_discount = args[2];
        hit.exclude_terms = args[3];
      }
      return { meta: { changes: hit ? 1 : 0 } };
    }
    if (s.startsWith("SELECT COUNT(*) AS cnt FROM keyword_alerts WHERE chat_id = ?")) {
      const cnt = store.keyword_alerts.filter((a) => a.chat_id === String(args[0])).length;
      return { cnt };
    }
    if (s.startsWith("INSERT OR IGNORE INTO keyword_alerts")) {
      const id = store.nextAlertId++;
      store.keyword_alerts.push({
        id,
        chat_id: String(args[0]),
        keyword: args[1],
        keyword_norm: args[2],
        max_price: Number(args[3]),
        min_discount: Number(args[4]),
        exclude_terms: args[5],
        hit_count: 0,
        last_notified_at: "",
        created_at: args[6],
      });
      return { meta: { last_row_id: id, changes: 1 } };
    }
    if (s.includes("FROM keyword_alerts a") && s.includes("WHERE a.chat_id = ?")) {
      const prefs = store.alert_prefs.get(String(args[0])) || { paused: 0, quiet_night: 1 };
      const rows = store.keyword_alerts
        .filter((a) => a.chat_id === String(args[0]))
        .map((a) => ({ ...a, paused: prefs.paused, quiet_night: prefs.quiet_night }));
      return { results: rows.slice(0, Number(args[1] || 10)) };
    }
    if (s.startsWith("SELECT keyword, keyword_norm,") && s.includes("FROM keyword_alerts WHERE chat_id = ?")) {
      return { results: store.keyword_alerts.filter((a) => a.chat_id === String(args[0])) };
    }
    if (s.startsWith("DELETE FROM keyword_alerts WHERE chat_id = ? AND id = ?")) {
      const before = store.keyword_alerts.length;
      store.keyword_alerts = store.keyword_alerts.filter((a) => !(a.chat_id === String(args[0]) && a.id === Number(args[1])));
      return { meta: { changes: before - store.keyword_alerts.length } };
    }
    if (s.startsWith("DELETE FROM keyword_alerts WHERE chat_id = ? AND keyword_norm = ?")) {
      const before = store.keyword_alerts.length;
      store.keyword_alerts = store.keyword_alerts.filter((a) => !(a.chat_id === String(args[0]) && a.keyword_norm === String(args[1])));
      return { meta: { changes: before - store.keyword_alerts.length } };
    }
    if (s.startsWith("DELETE FROM keyword_alerts WHERE chat_id = ?")) {
      const before = store.keyword_alerts.length;
      store.keyword_alerts = store.keyword_alerts.filter((a) => a.chat_id !== String(args[0]));
      return { meta: { changes: before - store.keyword_alerts.length } };
    }
    if (s.includes("COUNT(*) AS total_keywords")) {
      const users = new Set(store.keyword_alerts.map((a) => a.chat_id));
      const totalHits = store.keyword_alerts.reduce((acc, a) => acc + Number(a.hit_count || 0), 0);
      return { total_keywords: store.keyword_alerts.length, total_users: users.size, total_hits: totalHits };
    }
    if (s.includes("AS paused_users")) {
      const users = new Set(store.keyword_alerts.map((a) => a.chat_id));
      let p = 0;
      for (const u of users) if ((store.alert_prefs.get(u)?.paused || 0) === 1) p += 1;
      return { paused_users: p };
    }
    if (s.includes("GROUP BY keyword_norm")) {
      const map = new Map();
      for (const a of store.keyword_alerts) {
        const cur = map.get(a.keyword_norm) || { keyword: a.keyword, keyword_norm: a.keyword_norm, subscribers: 0, hits: 0 };
        cur.subscribers += 1;
        cur.hits += Number(a.hit_count || 0);
        map.set(a.keyword_norm, cur);
      }
      return { results: Array.from(map.values()) };
    }
    if (s.startsWith("SELECT code, product_id, title, source, sale_price")) {
      return {
        results: store.links.filter(
          (l) => l.created_at >= String(args[0]) && l.title !== "" && String(l.source || "") !== "user_watch_diag"
        ),
      };
    }
    if (s.startsWith("SELECT code, target_url, deal_id, product_id, source, track, title, sale_price, discount_rate")) {
      const want = new Set(args.map((a) => String(a)));
      return { results: store.links.filter((l) => want.has(String(l.code))) };
    }
    if (s.startsWith("SELECT target_url FROM links WHERE code = ?")) {
      const found = store.links.find((l) => String(l.code) === String(args[0]));
      return found ? { target_url: found.target_url } : null;
    }
    if (s.startsWith("INSERT INTO clicks")) {
      store.clicks.push({
        code: args[0],
        clicked_at: args[1],
        kst_date: args[2],
        kst_hour: args[3],
        is_mobile: args[4],
        country: args[5],
        ua_short: args[6],
      });
      return { meta: { changes: 1 } };
    }
    if (s.startsWith("INSERT INTO links")) {
      store.links.push({
        code: args[0],
        target_url: args[1],
        deal_id: args[2],
        product_id: args[3],
        source: args[4],
        track: args[5],
        title: args[6],
        sale_price: Number(args[7]),
        discount_rate: Number(args[8]),
        unit_info: args.length >= 13 ? String(args[9] || "") : "",
        shipping_label: args.length >= 13 ? String(args[10] || "") : "",
        option_key: args.length >= 13 ? String(args[11] || "") : "",
        created_at: args.length >= 13 ? String(args[12] || "") : String(args[9] || ""),
      });
      return { meta: { changes: 1 } };
    }
    if (s.startsWith("SELECT category FROM category_subscriptions WHERE chat_id")) {
      return { results: store.category_subscriptions.filter((r) => String(r.chat_id) === String(args[0])) };
    }
    if (s.startsWith("SELECT COUNT(DISTINCT chat_id) AS users, COUNT(*) AS subs FROM category_subscriptions")) {
      const users = new Set(store.category_subscriptions.map((r) => String(r.chat_id)));
      return { users: users.size, subs: store.category_subscriptions.length };
    }
    if (s.startsWith("SELECT category, COUNT(DISTINCT chat_id) AS users FROM category_subscriptions")) {
      const byCat = new Map();
      for (const r of store.category_subscriptions) {
        const set = byCat.get(r.category) || new Set();
        set.add(String(r.chat_id));
        byCat.set(r.category, set);
      }
      return {
        results: Array.from(byCat.entries())
          .map(([category, set]) => ({ category, users: set.size }))
          .sort((a, b) => b.users - a.users || a.category.localeCompare(b.category))
          .slice(0, 5),
      };
    }
    if (s.startsWith("SELECT state, COUNT(*) AS cnt FROM category_deliveries")) {
      const byState = new Map();
      const cutoff = Number(args[0] || 0);
      for (const r of store.category_deliveries) {
        if (Number(r.created_at || 0) >= cutoff) {
          byState.set(r.state, (byState.get(r.state) || 0) + 1);
        }
      }
      return { results: Array.from(byState.entries()).map(([state, cnt]) => ({ state, cnt })) };
    }
    if (s.startsWith("SELECT COUNT(*) AS total_24h")) {
      const cutoff = String(args[0] || "");
      const recent = store.posted_messages.filter((p) => String(p.posted_at || "") >= cutoff);
      return {
        total_24h: recent.length,
        closed_24h: recent.filter((p) => Number(p.all_closed || 0) === 1).length,
      };
    }
    if (s.startsWith("SELECT message_id, chat_id, caption, items_json, all_closed, posted_at FROM posted_messages WHERE message_id = ?")) {
      const mid = Number(args[0] || 0);
      return store.posted_messages.find((p) => Number(p.message_id || 0) === mid) || null;
    }
    if (s.startsWith("SELECT message_id, chat_id, caption, items_json, all_closed, posted_at FROM posted_messages")) {
      const chatId = String(args[0] || "");
      const cutoff = String(args[1] || "");
      const rows = store.posted_messages
        .filter((p) => String(p.chat_id || "") === chatId && Number(p.all_closed || 0) === 0 && String(p.posted_at || "") >= cutoff)
        .sort((a, b) => String(b.posted_at || "").localeCompare(String(a.posted_at || "")));
      return { results: rows.slice(0, 80) };
    }
    if (s.startsWith("SELECT items_json FROM posted_messages WHERE chat_id = ? AND strftime('%Y-%m-%d', posted_at, '+9 hours') = ?")) {
      const chatId = String(args[0] || "");
      const kstDay = String(args[1] || "");
      return {
        results: store.posted_messages.filter((p) => {
          if (String(p.chat_id || "") !== chatId || !p.posted_at) return false;
          const ms = Date.parse(String(p.posted_at));
          if (Number.isNaN(ms)) return false;
          const pKstDay = new Date(ms + 9 * 3600 * 1000).toISOString().slice(0, 10);
          return pKstDay === kstDay;
        }),
      };
    }
    if (s.startsWith("SELECT code FROM links WHERE product_id = ?")) {
      const hit = store.links
        .filter((l) => String(l.product_id || "") === String(args[0] || ""))
        .sort((a, b) => String(b.created_at || "").localeCompare(String(a.created_at || "")))[0];
      return hit ? { code: hit.code } : null;
    }
    if (s.startsWith("UPDATE links SET option_key = CASE WHEN COALESCE(option_key, '') = ''")) {
      const hit = store.links.find((l) => String(l.code || "") === String(args[1] || ""));
      if (hit && !hit.option_key) hit.option_key = String(args[0] || "");
      return { meta: { changes: hit ? 1 : 0 } };
    }
    if (s.startsWith("SELECT l.code, l.target_url, l.deal_id, l.product_id, l.source, l.title, l.sale_price, l.discount_rate, l.created_at")) {
      const cutoff = String(args[0] || "");
      const rows = store.links
        .filter((l) => String(l.created_at || "") >= cutoff && String(l.title || "") !== "" && String(l.source || "") !== "goldbox" && String(l.source || "") !== "user_watch_diag")
        .sort((a, b) => String(b.created_at || "").localeCompare(String(a.created_at || "")))
        .map((l) => ({
          ...l,
          clicks: store.clicks.filter((c) => c.code === l.code).length,
        }));
      return { results: rows.slice(0, 60) };
    }
    if (s.startsWith("SELECT code, target_url, deal_id, product_id, source, title, sale_price, discount_rate, shipping_label")) {
      const cutoff = String(args[0] || "");
      const rows = store.links
        .filter((l) => String(l.created_at || "") >= cutoff && String(l.source || "") !== "user_watch_diag")
        .sort((a, b) => String(b.created_at || "").localeCompare(String(a.created_at || "")));
      return { results: rows.slice(0, 250) };
    }
    if (s.startsWith("SELECT message_id, chat_id, items_json, all_closed, posted_at FROM posted_messages")) {
      const lim = Number(args[0] || 5);
      const sorted = [...store.posted_messages].sort((a, b) =>
        String(b.posted_at || "").localeCompare(String(a.posted_at || ""))
      );
      return { results: sorted.slice(0, lim) };
    }
    if (s.startsWith("SELECT COUNT(*) AS clicks, COUNT(DISTINCT code)")) {
      const dayClicks = store.clicks.filter((c) => c.kst_date === String(args[0]));
      return { clicks: dayClicks.length, unique_links: new Set(dayClicks.map((c) => c.code)).size };
    }
    if (s.startsWith("SELECT COUNT(*) AS clicks FROM clicks")) {
      return { clicks: store.clicks.filter((c) => c.kst_date >= String(args[0])).length };
    }
    if (s.startsWith("SELECT COUNT(*) AS total_links FROM links")) {
      return { total_links: store.links.length };
    }
    if (s.startsWith("SELECT items_json, all_closed FROM posted_messages")) {
      return { results: [] };
    }
    if (s.startsWith("DELETE FROM bot_sessions")) {
      const before = store.bot_sessions.size;
      store.bot_sessions.clear();
      return { meta: { changes: before } };
    }
    if (s.startsWith("DELETE FROM posted_messages")) {
      const before = store.posted_messages.length;
      store.posted_messages = store.posted_messages.filter((p) => p.posted_at >= String(args[0]));
      return { meta: { changes: before - store.posted_messages.length } };
    }
    if (s.startsWith("DELETE FROM clicks")) {
      const before = store.clicks.length;
      store.clicks = store.clicks.filter((c) => c.clicked_at >= String(args[0]));
      return { meta: { changes: before - store.clicks.length } };
    }
    if (s.startsWith("DELETE FROM links")) {
      const clickedCodes = new Set(store.clicks.map((c) => c.code));
      const before = store.links.length;
      store.links = store.links.filter((l) => !(l.created_at < String(args[0]) && !clickedCodes.has(l.code)));
      return { meta: { changes: before - store.links.length } };
    }
    if (mode === "all") return { results: [] };
    if (mode === "first") return null;
    return { meta: { changes: 0 } };
  }

  return {
    store,
    prepare(sql) {
      let bound = [];
      const stmt = {
        bind(...args) {
          bound = args;
          return stmt;
        },
        async first() {
          return runQuery(sql, bound, "first");
        },
        async all() {
          return runQuery(sql, bound, "all");
        },
        async run() {
          return runQuery(sql, bound, "run");
        },
      };
      return stmt;
    },
    async batch(stmts) {
      for (const st of stmts) await st.run();
      return [];
    },
  };
}

test("unit_compare.js parity with Python test_unit_compare.py", () => {
  assert.equal(
    compareOffers(parseOffer("8,900원 / 500ml×40 / 0원"), parseOffer("11,900원 / 1.5L×12 / 3,000원")),
    "🍯 배송비 포함 단가\n첫째 · 총 8,900원 · 1L당 445원\n둘째 · 총 14,900원 · 1L당 약 827.78원\n\n첫째 상품의 1L당 가격이 더 낮아요."
  );

  assert.equal(
    compareOffers(parseOffer("10,000원 / 1kg / 0원"), parseOffer("2,500원 / 250g / 0원")),
    "🍯 배송비 포함 단가\n첫째 · 총 10,000원 · 100g당 1,000원\n둘째 · 총 2,500원 · 100g당 1,000원\n\n두 상품의 단가가 같아요."
  );

  assert.equal(formatRate(makeFrac(1n, 200n)), "0.01원 미만");
  assert.equal(describeOffer(naturalOffer("생수 500ml 24병 7,200원")), "24병 · 7,200원 (상품값 기준 · 배송비 미확인)\n1병당 300원\n1L당 600원");

  const pad1 = createPad();
  for (const act of ["vml", "v500", "v40", "v12900"]) assert.equal(padApply(pad1, act, null), null);
  const first = padApply(pad1, "v0", null);
  assert.equal(first.total, 12900);
  const pad2 = createPad();
  const [unitPrompt] = padScreen(pad2, first);
  assert.match(unitPrompt, /둘째 상품/);
  assert.equal(padApply(pad2, "vL", first), null);
  assert.equal(padApply(pad2, "v1.5", first), null);
  assert.equal(padApply(pad2, "v12", first), null);
  assert.equal(padApply(pad2, "custom", first), null);
  for (const d of "11900") assert.equal(padApply(pad2, `d${d}`, first), null);
  assert.equal(padApply(pad2, "ok", first), null);
  const second = padApply(pad2, "v3000", first);
  assert.match(compareOffers(first, second), /첫째 상품의 1L당 가격이 더 낮아요/);

  const ranked = waterRankings([
    { categoryName: "식품", productName: "제주 삼다수 생수 2L, 12개", productPrice: 6790, isFreeShipping: true, productId: 1, productUrl: "https://link.coupang.com/a" },
    { categoryName: "생활용품", productName: "생수 공병 2L 10개", productPrice: 3000, isFreeShipping: true, productId: 2, productUrl: "https://link.coupang.com/b" },
  ]);
  assert.equal(ranked.length, 1);
  assert.equal(ranked[0][2], 12);
});

test("coupang_api.js HMAC header, classifySubId, summarizePartnerStats", async () => {
  const fixedDate = new Date("2026-11-28T01:02:03Z");
  const auth = await generateCoupangAuthHeader("ak_test", "sk_test", "GET", "/v2/test", "a=1&b=2", fixedDate);
  assert.match(auth, /^CEA algorithm=HmacSHA256, access-key=ak_test, signed-date=261128T010203Z, signature=[0-9a-f]{64}$/);
  assert.deepEqual(classifySubId("tgclien"), ["telegram", "클리앙"]);
  assert.deepEqual(classifySubId("tgjirum"), ["telegram", "지름알림"]);
  assert.deepEqual(classifySubId("tgdealbagonp"), ["telegram", "딜바고"]);
  const stats = summarizePartnerStats([{ date: "20261128", subId: "tgarca", click: 10, order: 2, cancel: 0, gmv: 20000, commission: 600 }]);
  const block = formatChannelSplitBlock(stats, "테스트 집계");
  assert.match(block, /텔레그램\(@HOTpang911\): 판매액 <b>20,000원<\/b> \/ 수익 <b>600원<\/b>/);
  const dailyBlock = formatDailySalesBlock(stats.daily);
  assert.match(dailyBlock, /11\/28: 판매액 <b>20,000원<\/b>/);
  assert.equal(formatOrderSourceBadge("tgclien"), "✈️텔레그램·클리앙");
  const untagged = summarizePartnerStats([{ date: "20261201", subId: "", click: 2 }]);
  assert.equal(untagged.total.clicks, 2);
  assert.equal(untagged.telegram.clicks, 0);
  assert.match(formatOrderSourceBadge(null), /출처 미확인/);
  assert.match(formatChannelSplitBlock(untagged, "실적"), /출처 미확인[^\n]*클릭 2회/);
});

test("Telegram webhook auth, chat_member +1/milestone, /alert, ComparePad, /status & cron", async () => {
  const db = createMockD1();
  db.store.channel_meta.set("member_count", "49");
  db.store.channel_meta.set("flyer_status", JSON.stringify({ date: "20261128", community_sent: 5, goldbox_sent: 1, waiting: 2 }));
  db.store.links.push({
    code: "c1",
    deal_id: "d1",
    product_id: "987654321",
    source: "clien",
    title: "애플 에어팟 프로 2세대",
    sale_price: 239000,
    discount_rate: 25,
    created_at: new Date().toISOString(),
  });

  const tgCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, opts = {}) => {
    const u = String(url);
    const body = opts.body ? JSON.parse(opts.body) : {};
    tgCalls.push({ url: u, body });
    if (u.endsWith("/getChatMemberCount")) {
      return new Response(JSON.stringify({ ok: true, result: 50 }), { status: 200 });
    }
    if (u.includes("api.github.com")) {
      return new Response(null, { status: 204 });
    }
    return new Response(JSON.stringify({ ok: true, result: { message_id: 700 + tgCalls.length } }), { status: 200 });
  };

  try {
    const env = {
      DB: db,
      TELEGRAM_BOT_TOKEN: "123:test",
      TELEGRAM_ADMIN_CHAT_ID: "999001",
      TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
      TELEGRAM_WEBHOOK_SECRET: "super-secret-token",
      CLICK_TRACKER_API_KEY: "api-key",
      GH_DISPATCH_TOKEN: "ghp_test",
    };

    // 1) Bad secret -> 401
    const badReq = new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
      method: "POST",
      headers: { "X-Telegram-Bot-Api-Secret-Token": "wrong", "Content-Type": "application/json" },
      body: JSON.stringify({ update_id: 1 }),
    });
    const badRes = await worker.fetch(badReq, env);
    assert.equal(badRes.status, 401);

    const postWebhook = async (update) => {
      const req = new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "X-Telegram-Bot-Api-Secret-Token": "super-secret-token", "Content-Type": "application/json" },
        body: JSON.stringify(update),
      });
      const res = await worker.fetch(req, env);
      assert.equal(res.status, 200);
    };

    const couponText = "/coupon 겨울 행사\n와우회원 2개 구매 시 10%, 최대 5천원\n2099-12-01\nhttps://link.coupang.com/a/sample";
    const couponCmd = (id, type, text) => postWebhook({
      update_id: 201, message: { message_id: 201, chat: { id, type }, from: { id }, text },
    });
    await couponCmd(3001, "private", couponText);
    await couponCmd(999001, "group", couponText);
    assert.ok(!tgCalls.some((c) => c.body.text?.includes("와우회원 2개")));
    await couponCmd(999001, "private", couponText);
    assert.ok(tgCalls.some((c) => c.body.chat_id === 999001 && c.body.text?.includes("와우회원 2개") && c.body.text.includes("수수료")));
    await couponCmd(999001, "private", couponText.replace("2099-12-01", "2000-02-30"));
    assert.match(tgCalls.at(-1).body.text, /종료일을 확인/);
    await couponCmd(999001, "private", couponText.replace("link.coupang.com", "link.coupang.com.example"));
    assert.match(tgCalls.at(-1).body.text, /형식으로 입력/);
    tgCalls.length = 0;

    // 1-b) Non-admin /start shows one-line input guide + compact menu + channel/share buttons
    await postWebhook({
      update_id: 9,
      message: { message_id: 9, chat: { id: 3001, type: "private" }, from: { id: 3001 }, text: "/start" },
    });
    const shopperStart = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 3001);
    assert.ok(shopperStart);
    assert.match(shopperStart.body.text, /채널 알림 끄고, 내가 살 것만 바로 받으세요/);
    assert.match(shopperStart.body.text, /@coupang_deal_hub_bot/);
    assert.match(shopperStart.body.text, /개인정보/);
    const shopperBtns = shopperStart.body.reply_markup.inline_keyboard.flat();
    const shopperUrls = shopperBtns.map((b) => b.url || "");
    const shopperCbs = shopperBtns.map((b) => b.callback_data || "");
    const shopperTexts = shopperBtns.map((b) => b.text || "");
    assert.ok(shopperUrls.includes("https://t.me/HOTpang911"));
    assert.ok(shopperUrls.some((u) => u.startsWith("https://t.me/share/url?url=https%3A%2F%2Ft.me%2FHOTpang911")));
    assert.ok(shopperCbs.includes("categories:menu"));
    assert.ok(shopperCbs.includes("alert:menu"));
    assert.ok(!shopperCbs.includes("compare:start"));
    assert.ok(!shopperTexts.some((t) => t.includes("단가 비교")));
    const kbPrompt = tgCalls.find(
      (c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 3001 && c.body.reply_markup?.keyboard
    );
    assert.ok(kbPrompt, "expected persistent shopper reply keyboard once on first start");
    assert.deepEqual(
      kbPrompt.body.reply_markup.keyboard[0].map((b) => b.text),
      ["🔥 오늘 쿠팡 핫딜", "💙 오늘 토스 핫딜"]
    );
    assert.deepEqual(
      kbPrompt.body.reply_markup.keyboard[1].map((b) => b.text),
      ["🔔 분야·품목 알림", "🔎 키워드 알림"]
    );

    tgCalls.length = 0;
    await postWebhook({
      update_id: 91,
      message: { message_id: 91, chat: { id: 3001, type: "private" }, from: { id: 3001 }, text: "🔔 분야·품목 알림" },
    });
    const catFromBtn = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 3001);
    assert.ok(catFromBtn);
    assert.match(catFromBtn.body.text, /자주 사는 3가지만 10초 만에 골라두세요/);
    assert.match(catFromBtn.body.text, /@coupang_deal_hub_bot/);
    assert.match(catFromBtn.body.text, /사칭/);
    assert.equal(db.store.keyword_alerts.filter((a) => a.chat_id === "3001" && a.keyword_norm.includes("분야")).length, 0);

    for (const label of ["🔎 키워드 알림", "🏷️ 특정 상품 알림"]) {
      tgCalls.length = 0;
      await postWebhook({
        update_id: 92,
        message: { message_id: 92, chat: { id: 3001, type: "private" }, from: { id: 3001 }, text: label },
      });
      const alertFromBtn = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 3001);
      assert.ok(alertFromBtn, `expected alert menu reply for ${label}`);
      assert.ok(alertFromBtn.body.reply_markup?.inline_keyboard);
      assert.equal(db.store.keyword_alerts.filter((a) => a.chat_id === "3001" && a.keyword_norm.includes("특정상품")).length, 0);
      assert.equal(db.store.keyword_alerts.filter((a) => a.chat_id === "3001" && a.keyword_norm.includes("키워드")).length, 0);
    }

    // 1-c) First-conversation 1-line input: 9천원 / 9,000원 / 9000원 all resolve to max_price=9000 (single keyword)
    for (const expr of ["삼다수 9천원 이하", "삼다수 9,000원 이하", "삼다수 9000원 이하"]) {
      tgCalls.length = 0;
      await postWebhook({
        update_id: 90,
        message: { message_id: 90, chat: { id: 3001, type: "private" }, from: { id: 3001 }, text: expr },
      });
      const regMsg = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 3001);
      assert.ok(regMsg, `expected confirm reply for ${expr}`);
      assert.match(regMsg.body.text, /배송비 포함 9,000원 이하/);
      const savedWater = db.store.keyword_alerts.filter((a) => a.chat_id === "3001" && a.keyword_norm === "삼다수");
      assert.equal(savedWater.length, 1);
      assert.equal(savedWater[0].max_price, 9000);
    }

    // Compound 만+천원 + natural unsubscribe + empty /alert compact keyboard (<=4 buttons)
    tgCalls.length = 0;
    await postWebhook({
      update_id: 91,
      message: { message_id: 91, chat: { id: 3001, type: "private" }, from: { id: 3001 }, text: "라면 1만 2천원 이하" },
    });
    const ramenRow = db.store.keyword_alerts.find((a) => a.chat_id === "3001" && a.keyword_norm === "라면");
    assert.ok(ramenRow);
    assert.equal(ramenRow.max_price, 12000);

    await postWebhook({
      update_id: 92,
      message: { message_id: 92, chat: { id: 3001, type: "private" }, from: { id: 3001 }, text: "삼다수 알림 해제" },
    });
    await postWebhook({
      update_id: 93,
      message: { message_id: 93, chat: { id: 3001, type: "private" }, from: { id: 3001 }, text: "라면 알림 해제" },
    });
    assert.equal(db.store.keyword_alerts.filter((a) => a.chat_id === "3001").length, 0);
    tgCalls.length = 0;

    // 2) Channel member +1 (49 -> 50 milestone)
    await postWebhook({
      update_id: 10,
      chat_member: {
        chat: { id: -10012345, username: "HOTpang911", type: "channel" },
        old_chat_member: { status: "left" },
        new_chat_member: { status: "member" },
      },
    });
    const dmCall = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 999001);
    assert.ok(dmCall);
    assert.match(dmCall.body.text, /50명 돌파/);

    // 3) Empty /alert has <= 4 buttons, then smart /alert registration + recent match
    tgCalls.length = 0;
    await postWebhook({
      update_id: 11,
      message: { message_id: 1, chat: { id: 3001, type: "private" }, from: { id: 3001 }, text: "/alert" },
    });
    const emptyAlertMsg = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 3001);
    assert.ok(emptyAlertMsg);
    assert.ok(emptyAlertMsg.body.reply_markup.inline_keyboard.flat().length <= 4);

    await postWebhook({
      update_id: 12,
      message: { message_id: 2, chat: { id: 3001, type: "private" }, from: { id: 3001 }, text: "에어팟 25만원이하 -케이스" },
    });
    const alertReply = tgCalls.filter((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 3001).at(-1);
    assert.ok(alertReply);
    assert.match(alertReply.body.text, /알림 등록 완료/);
    assert.match(alertReply.body.text, /최근 채널에 올라온 관련 핫딜/);

    // 4) Legacy compare:pad callback and /start compare gracefully open shopperMenu
    for (const [idx, upd] of [
      { update_id: 13, callback_query: { id: "cb1", from: { id: 3001 }, data: "compare:pad", message: { message_id: 50, chat: { id: 3001, type: "private" } } } },
      { update_id: 14, message: { message_id: 51, chat: { id: 3001, type: "private" }, from: { id: 3001 }, text: "/start compare" } },
    ].entries()) {
      tgCalls.length = 0;
      await postWebhook(upd);
      assert.ok(!tgCalls.some((c) => c.url.endsWith("/editMessageText")), `unexpected editMessageText on case ${idx}`);
      const menuReply = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 3001);
      assert.ok(menuReply, `expected shopperMenu on case ${idx}`);
      const cbs = menuReply.body.reply_markup.inline_keyboard.flat().map((b) => b.callback_data || "");
      assert.ok(cbs.includes("alert:menu"));
      assert.ok(!cbs.includes("compare:start"));
      assert.ok(!cbs.some((cb) => cb.startsWith("pad:")));
    }

    // 5) /status + /clicks admin
    tgCalls.length = 0;
    await postWebhook({
      update_id: 15,
      message: { message_id: 3, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "/status" },
    });
    const statusMsg = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 999001);
    assert.ok(statusMsg);
    assert.match(statusMsg.body.text, /전단지 현황/);
    assert.match(statusMsg.body.text, /대기 상품 2건/);

    // 6) Scheduled cron dispatch (KST daytime vs quiet hours)
    const kst1405Utc = new Date(Date.UTC(2026, 10, 28, 5, 5, 0)); // 14:05 KST
    const cronDay = await runScheduledDispatch(env, kst1405Utc);
    assert.equal(cronDay.ok, true);
    assert.equal(cronDay.status, 204);

    const kst0305Utc = new Date(Date.UTC(2026, 10, 27, 18, 5, 0)); // 03:05 KST -> skip
    const cronNightSkip = await runScheduledDispatch(env, kst0305Utc);
    assert.equal(cronNightSkip.skipped, true);

    const kst0320Utc = new Date(Date.UTC(2026, 10, 27, 18, 20, 0)); // 03:20 KST -> fire
    const cronNightRun = await runScheduledDispatch(env, kst0320Utc);
    assert.equal(cronNightRun.ok, true);
    assert.equal(cronNightRun.status, 204);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("runDailyMaintenance self-heals webhook & watchdog handles 3x dispatch failures and stale runner", async () => {
  const db = createMockD1();
  const nowDate = new Date("2026-11-28T04:00:00+09:00");
  db.store.bot_sessions.set("old_user", JSON.stringify({ mode: "" }));
  db.store.posted_messages.push({ message_id: 1, posted_at: "2026-10-01T00:00:00Z" });
  db.store.links.push({ code: "old1", created_at: "2024-01-01T00:00:00Z" });

  const calls = [];
  const origFetch = globalThis.fetch;
  let ghMode = "fail";
  globalThis.fetch = async (url, opts = {}) => {
    const u = String(url);
    const body = opts.body ? JSON.parse(opts.body) : {};
    calls.push({ u, body });
    if (u.endsWith("/getWebhookInfo")) {
      return new Response(JSON.stringify({ ok: true, result: { url: "", allowed_updates: [] } }), { status: 200 });
    }
    if (u.endsWith("/setWebhook")) {
      return new Response(JSON.stringify({ ok: true, result: true }), { status: 200 });
    }
    if (u.includes("api.github.com")) {
      if (ghMode === "fail") return new Response("Unauthorized", { status: 401 });
      return new Response(null, { status: 204 });
    }
    return new Response(JSON.stringify({ ok: true, result: { message_id: 901 } }), { status: 200 });
  };

  try {
    const env = {
      DB: db,
      TELEGRAM_BOT_TOKEN: "123:test",
      TELEGRAM_ADMIN_CHAT_ID: "999001",
      TELEGRAM_WEBHOOK_SECRET: "wh-sec",
      WORKER_BASE_URL: "https://hotpang-click.produckyou.workers.dev",
      GH_DISPATCH_TOKEN: "ghp_test",
    };

    // 1) Daily maintenance prunes D1 & self-heals webhook
    const maint = await runDailyMaintenance(env, nowDate);
    assert.equal(maint.ok, true);
    assert.equal(maint.webhookHealed, true);
    assert.equal(maint.pruned.sessions, 1);
    assert.equal(maint.pruned.posts, 1);
    assert.equal(maint.pruned.links, 1);
    assert.ok(calls.some((c) => c.u.endsWith("/setWebhook") && c.body.url === "https://hotpang-click.produckyou.workers.dev/telegram/webhook"));
    assert.ok(calls.some((c) => c.u.endsWith("/sendMessage") && /자동 복구/.test(c.body.text)));

    // 2) 3 consecutive dispatch failures -> alert DM, then recovery DM
    calls.length = 0;
    const dayTime = new Date("2026-11-28T10:05:00+09:00");
    await runScheduledDispatch(env, dayTime);
    await runScheduledDispatch(env, dayTime);
    assert.equal(calls.filter((c) => c.u.endsWith("/sendMessage")).length, 0);
    await runScheduledDispatch(env, dayTime);
    const failDm = calls.find((c) => c.u.endsWith("/sendMessage"));
    assert.ok(failDm);
    assert.match(failDm.body.text, /3회 연속/);

    // 4th fail throttled within 6h
    calls.length = 0;
    await runScheduledDispatch(env, dayTime);
    assert.equal(calls.filter((c) => c.u.endsWith("/sendMessage")).length, 0);

    // Recovery triggers recovery DM and resets streak
    calls.length = 0;
    ghMode = "ok";
    await runScheduledDispatch(env, dayTime);
    const recDm = calls.find((c) => c.u.endsWith("/sendMessage"));
    assert.ok(recDm);
    assert.match(recDm.body.text, /정상 복구/);
    assert.equal(db.store.channel_meta.get("dispatch_fail_streak"), "0");

    // 3) Stale flyer_status >= 90m triggers watchdog DM with its OWN metaKey (not suppressed by gh_dispatch)
    assert.ok(db.store.channel_meta.has("last_alert_gh_dispatch"));
    db.store.channel_meta.set(
      "flyer_status",
      JSON.stringify({ date: "20261128", community_sent: 1, goldbox_sent: 0, waiting: 0, updated_at: "2026-11-28T08:30:00Z" })
    );
    calls.length = 0;
    await runScheduledDispatch(env, new Date("2026-11-28T10:05:00Z"));
    const staleDm = calls.find((c) => c.u.endsWith("/sendMessage"));
    assert.ok(staleDm);
    assert.match(staleDm.body.text, /90분 이상/);
    assert.ok(db.store.channel_meta.has("last_alert_gha_stale"));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("reportCmd places daily performance summary at the very bottom", async () => {
  const db = createMockD1();
  db.store.channel_meta.set("member_count", "50");
  const tgCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, opts = {}) => {
    const u = String(url);
    const body = opts.body ? JSON.parse(opts.body) : {};
    tgCalls.push({ u, body });
    if (u.includes("/reports/commission")) {
      return new Response(
        JSON.stringify({
          rCode: "0",
          data: [
            { date: "20261126", subId: "tgarca", click: 5, order: 1, cancel: 0, gmv: 10000, commission: 300 },
            { date: "20261127", subId: "tgclien", click: 8, order: 2, cancel: 0, gmv: 45000, commission: 1350 },
          ],
        }),
        { status: 200 }
      );
    }
    if (u.includes("/reports/orders")) {
      return new Response(
        JSON.stringify({
          rCode: "0",
          data: [{ date: "20261127", subId: "tgclien", productName: "코멧 생수", quantity: 2, gmv: 45000, commission: 1350 }],
        }),
        { status: 200 }
      );
    }
    return new Response(JSON.stringify({ ok: true, result: { message_id: 801 } }), { status: 200 });
  };

  try {
    const env = {
      DB: db,
      TELEGRAM_BOT_TOKEN: "123:test",
      TELEGRAM_ADMIN_CHAT_ID: "999001",
      TELEGRAM_WEBHOOK_SECRET: "sec",
      COUPANG_ACCESS_KEY: "ak",
      COUPANG_SECRET_KEY: "sk",
    };
    const req = new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
      method: "POST",
      headers: { "X-Telegram-Bot-Api-Secret-Token": "sec", "Content-Type": "application/json" },
      body: JSON.stringify({
        update_id: 99,
        message: { message_id: 1, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "/report" },
      }),
    });
    const res = await worker.fetch(req, env);
    assert.equal(res.status, 200);
    const editCall = tgCalls.find((c) => c.u.endsWith("/editMessageText"));
    assert.ok(editCall);
    const txt = editCall.body.text;
    assert.ok(!txt.includes("오늘 출처별 수집 퍼널"));
    const idxSummary = txt.indexOf("판매액·수익 요약");
    const idxMonth = txt.indexOf("월 누적");
    assert.doesNotMatch(txt, /최근 7일|일별 판매액|실제 잘 팔린 품목|많이 클릭한 핫딜/);
    assert.equal(editCall.body.reply_markup.inline_keyboard[0][0].callback_data, "menu:weekly");
    const idxChan = txt.indexOf("채널별 분리 집계");
    const idxOrders = txt.indexOf("[최근 확정일 주문 품목]");
    const idxNote = txt.indexOf("※");
    const idxDaily = txt.indexOf("최근 확정일 실적 (2026.11.27)");
    assert.ok(
      idxSummary >= 0 &&
        idxMonth > idxSummary &&
        idxChan > idxMonth &&
        idxOrders > idxChan &&
        idxNote > idxOrders
    );
    assert.ok(idxDaily > idxNote, `expected daily section at bottom, got:\n${txt}`);
    assert.match(txt.slice(idxDaily), /구독자 <b>50명<\/b>/);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("reportCmd renders monthly cumulative previous->delta line for positive and negative days", async () => {
  const kstNow = new Date(Date.now() + 9 * 3600 * 1000);
  const ym = `${kstNow.getUTCFullYear()}${String(kstNow.getUTCMonth() + 1).padStart(2, "0")}`;
  const runReportWith = async (commData) => {
    const db = createMockD1();
    const tgCalls = [];
    const origFetch = globalThis.fetch;
    globalThis.fetch = async (url, opts = {}) => {
      const u = String(url);
      const body = opts.body ? JSON.parse(opts.body) : {};
      tgCalls.push({ u, body });
      if (u.includes("/reports/commission")) {
        return new Response(JSON.stringify({ rCode: "0", data: commData }), { status: 200 });
      }
      if (u.includes("/reports/orders")) {
        return new Response(JSON.stringify({ rCode: "0", data: [] }), { status: 200 });
      }
      return new Response(JSON.stringify({ ok: true, result: { message_id: 801 } }), { status: 200 });
    };
    try {
      const env = {
        DB: db,
        TELEGRAM_BOT_TOKEN: "123:test",
        TELEGRAM_ADMIN_CHAT_ID: "999001",
        TELEGRAM_WEBHOOK_SECRET: "sec",
        COUPANG_ACCESS_KEY: "ak",
        COUPANG_SECRET_KEY: "sk",
      };
      const req = new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "X-Telegram-Bot-Api-Secret-Token": "sec", "Content-Type": "application/json" },
        body: JSON.stringify({
          update_id: 199,
          message: { message_id: 2, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "/report" },
        }),
      });
      const res = await worker.fetch(req, env);
      assert.equal(res.status, 200);
      return tgCalls.find((c) => c.u.endsWith("/editMessageText")).body.text;
    } finally {
      globalThis.fetch = origFetch;
    }
  };

  const txtGrow = await runReportWith([
    { date: `${ym}02`, subId: "tgarca", click: 70, order: 15, cancel: 0, gmv: 206400, commission: 6200 },
    { date: `${ym}03`, subId: "tgarca", click: 48, order: 6, cancel: 0, gmv: 95200, commission: 2850 },
  ]);
  assert.ok(txtGrow.includes(`📅 ${ym.slice(4, 6)}/03 하루 실적`));
  assert.ok(txtGrow.includes("판매액 <b>95,200원</b> / 수익 <b>2,850원</b>"));
  assert.ok(txtGrow.indexOf(`📅 ${ym.slice(4, 6)}/03 하루 실적`) < txtGrow.indexOf("월 누적"));
  assert.ok(
    txtGrow.includes(
      `  ↳ 직전 206,400원 → <b>+95,200원</b> (수익 6,200원 → <b>+2,850원</b> · 주문 +6건 · ${ym.slice(4, 6)}/03 반영)`
    )
  );
  assert.ok(txtGrow.indexOf("월 누적") < txtGrow.indexOf("↳ 직전 206,400원"));

  const txtCancel = await runReportWith([
    { date: `${ym}02`, subId: "tgarca", click: 70, order: 15, cancel: 0, gmv: 206400, commission: 6200 },
    { date: `${ym}03`, subId: "tgarca", click: 10, order: 0, cancel: 1, gmv: -15000, commission: -450 },
  ]);
  assert.ok(
    txtCancel.includes(
      `  ↳ 직전 206,400원 → <b>-15,000원</b> (수익 6,200원 → <b>-450원</b> · ${ym.slice(4, 6)}/03 반영)`
    )
  );
});

test("sales state, source funnel, report funnel order, and flyer watch deep link conversion", async () => {
  const db = createMockD1();
  const tgCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, opts = {}) => {
    const u = String(url);
    const body = opts.body ? JSON.parse(opts.body) : {};
    tgCalls.push({ u, body });
    if (u.includes("/reports/commission") || u.includes("/reports/orders")) {
      return new Response(JSON.stringify({ rCode: "0", data: [] }), { status: 200 });
    }
    return new Response(JSON.stringify({ ok: true, result: { message_id: 901 } }), { status: 200 });
  };

  try {
    const env = {
      DB: db,
      CLICK_TRACKER_API_KEY: "api-sec",
      TELEGRAM_BOT_TOKEN: "123:test",
      TELEGRAM_ADMIN_CHAT_ID: "999001",
      TELEGRAM_WEBHOOK_SECRET: "sec",
      COUPANG_ACCESS_KEY: "ak",
      COUPANG_SECRET_KEY: "sk",
    };

    // 1) Private D1 sales state
    const hashHex = "a".repeat(64);
    let res = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/sales/state", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify({ month: "202611", month_milestone_step: 2, notified_order_hashes: [hashHex] }),
      }),
      env
    );
    assert.equal(res.status, 200);
    res = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/sales/state", {
        headers: { Authorization: "Bearer api-sec" },
      }),
      env
    );
    const salesJson = await res.json();
    assert.deepEqual(salesJson.state.notified_order_hashes, [hashHex]);
    assert.equal(salesJson.state.month, "202611");
    assert.equal(salesJson.state.month_milestone_step, 2);
    assert.equal(salesJson.state.pending_batch, null);

    // 1b) pending_batch allowlist (valid save, null reset, invalid sig rejected)
    const batchSig = "b".repeat(32);
    res = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/sales/state", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify({
          month: "202612",
          month_milestone_step: 7,
          notified_order_hashes: [hashHex],
          pending_batch: {
            sig: batchSig.toUpperCase(),
            first_seen_at: "2026-12-23T12:26:00+09:00",
            last_changed_at: "2026-12-23T12:26:00+09:00",
            reason: "incomplete_vs_comm",
            orderId: "SECRET-ORDER-123",
            gmv: 99999,
          },
        }),
      }),
      env
    );
    assert.equal(res.status, 200);
    res = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/sales/state", {
        headers: { Authorization: "Bearer api-sec" },
      }),
      env
    );
    let pbJson = await res.json();
    assert.deepEqual(pbJson.state.pending_batch, {
      sig: batchSig,
      first_seen_at: "2026-12-23T12:26:00+09:00",
      last_changed_at: "2026-12-23T12:26:00+09:00",
      reason: "incomplete_vs_comm",
    });

    res = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/sales/state", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify({
          month: "202612",
          pending_batch: {
            sig: "ORD-999-NOT-HEX",
            first_seen_at: "2026-12-23T12:26:00+09:00",
            last_changed_at: "2026-12-23T12:26:00+09:00",
            reason: "stabilizing",
          },
        }),
      }),
      env
    );
    assert.equal(res.status, 200);
    pbJson = await res.json();
    assert.equal(pbJson.state.pending_batch, null);

    res = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/sales/state", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify({ month: "202612", pending_batch: null }),
      }),
      env
    );
    assert.equal(res.status, 200);
    pbJson = await res.json();
    assert.equal(pbJson.state.pending_batch, null);

    // 2) Per-source funnel accumulation + /report placement
    const funnelDate = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10);
    for (let i = 0; i < 2; i += 1) {
      const fRes = await worker.fetch(
        new Request("https://hotpang-click.example.workers.dev/api/channel/funnel", {
          method: "POST",
          headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
          body: JSON.stringify({
            date: funnelDate,
            sources: {
              ruliweb: { found: 5, new: 2, price_ok: 1, passed: i, reasons: { low_discount: 1 } },
              ppomppu: {
                found: 2,
                new: 1,
                price_ok: 0,
                passed: 0,
                blocked: 1,
                reasons: {},
                routes: { pc: { found: 0, new: 0 }, mobile: { found: 1, new: 1 } },
              },
            },
          }),
        }),
        env
      );
      assert.equal(fRes.status, 200);
    }
    const gFunnel = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/channel/funnel?days=1", {
        headers: { Authorization: "Bearer api-sec" },
      }),
      env
    );
    const gfJson = await gFunnel.json();
    assert.equal(gfJson.runs, 2);
    assert.equal(gfJson.sources.ruliweb.found, 10);
    assert.equal(gfJson.sources.ruliweb.passed, 1);
    assert.equal(gfJson.sources.ruliweb.reasons.low_discount, 2);

    await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "X-Telegram-Bot-Api-Secret-Token": "sec", "Content-Type": "application/json" },
        body: JSON.stringify({
          update_id: 201,
          message: { message_id: 2, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "/report" },
        }),
      }),
      env
    );
    const repEdit = tgCalls.find((c) => c.u.endsWith("/editMessageText"));
    assert.ok(repEdit);
    const repTxt = repEdit.body.text;
    assert.ok(!repTxt.includes("오늘 출처별 수집 퍼널"));
    assert.ok(repTxt.includes("판매액·수익 요약"));
    assert.ok(repTxt.indexOf("판매액·수익 요약") < repTxt.indexOf("※"));

    // 3) Flyer one-click watch card + conversion tracking
    const linkRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/links", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify({
          target_url: "https://link.coupang.com/re/AFFSDP?lptag=AF123&pageKey=77777777",
          deal_id: "ppomppu_777",
          product_id: "77777777",
          source: "ppomppu",
          track: "A",
          title: "파워에이드 마운틴블라스트 900ml 12병",
          sale_price: 10970,
          discount_rate: 45,
          unit_info: "1L당 1,016원",
          shipping_label: "배송비 3,000원",
          option_key: "pid:77777777:cfg:vol:900ml:n12",
        }),
      }),
      env
    );
    const linkJson = await linkRes.json();
    assert.equal(linkJson.ok, true);

    tgCalls.length = 0;
    await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "X-Telegram-Bot-Api-Secret-Token": "sec", "Content-Type": "application/json" },
        body: JSON.stringify({
          update_id: 202,
          message: {
            message_id: 3,
            chat: { id: 555001, type: "private" },
            from: { id: 555001 },
            text: `/start w_${linkJson.code}`,
          },
        }),
      }),
      env
    );
    const watchSend = tgCalls.find((c) => c.u.endsWith("/sendMessage"));
    assert.ok(watchSend);
    assert.match(watchSend.body.text, /더 싸지면 알림 등록/);
    assert.match(watchSend.body.text, /배송비 포함 총액 기준/);
    assert.match(watchSend.body.text, /13,970원/);
    const watchBtns = (watchSend.body.reply_markup?.inline_keyboard || []).flat();
    const watchBtn = watchBtns.find((b) => String(b.callback_data || "").startsWith(`alert:watchc:${linkJson.code}:`));
    assert.ok(watchBtn);

    await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "X-Telegram-Bot-Api-Secret-Token": "sec", "Content-Type": "application/json" },
        body: JSON.stringify({
          update_id: 203,
          callback_query: {
            id: "cb-watch-1",
            from: { id: 555001 },
            message: { message_id: 901, chat: { id: 555001, type: "private" } },
            data: watchBtn.callback_data,
          },
        }),
      }),
      env
    );

    const savedRule = db.store.keyword_alerts.find((a) => a.chat_id === "555001");
    assert.ok(savedRule);
    assert.equal(savedRule.keyword_norm, "opt:pid:77777777:cfg:vol:900ml:n12");
    assert.equal(
      matchLinkAgainstRule(
        {
          product_id: "77777777",
          title: "파워에이드 900ml 12병",
          sale_price: 10000,
          shipping_label: "무료",
          option_key: "pid:77777777:cfg:vol:900ml:n12",
        },
        savedRule
      ),
      true
    );
    assert.equal(
      matchLinkAgainstRule(
        {
          product_id: "77777777",
          title: "파워에이드 900ml 6병",
          sale_price: 6000,
          shipping_label: "무료",
          option_key: "pid:77777777:cfg:vol:900ml:n6",
        },
        savedRule
      ),
      false
    );
    assert.equal(
      matchLinkAgainstRule(
        {
          product_id: "77777777",
          title: "파워에이드 900ml 12병",
          sale_price: 12000,
          shipping_label: "배송비 3,000원",
          option_key: "pid:77777777:cfg:vol:900ml:n12",
        },
        savedRule
      ),
      false
    );

    const aStatsRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/alerts/stats", {
        headers: { Authorization: "Bearer api-sec" },
      }),
      env
    );
    const aStatsJson = await aStatsRes.json();
    assert.equal(aStatsJson.watch_metrics.opened, 1);
    assert.equal(aStatsJson.watch_metrics.registered, 1);

    // 4) /r/ redirect preserves referrer and filters bare Mozilla/5.0 (compatible) crawler
    const botRedir = await worker.fetch(
      new Request(`https://hotpang-click.example.workers.dev/r/${linkJson.code}`, {
        headers: { "User-Agent": "Mozilla/5.0 (compatible)" },
      }),
      env
    );
    assert.equal(botRedir.status, 302);
    assert.equal(botRedir.headers.get("referrer-policy"), null);
    assert.equal(db.store.clicks.length, 0);

    const userRedir = await worker.fetch(
      new Request(`https://hotpang-click.example.workers.dev/r/${linkJson.code}`, {
        headers: { "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) Mobile/15E148" },
      }),
      env
    );
    assert.equal(userRedir.status, 302);
    assert.equal(userRedir.headers.get("referrer-policy"), null);
    assert.equal(db.store.clicks.length, 1);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("Admin /menu, 운영 현황, /report & findRecentMatches avoid live clicks and workers.dev links", async () => {
  const db = createMockD1();
  const now = new Date();
  const nowIso = now.toISOString();
  const kstNow = new Date(now.getTime() + 9 * 3600 * 1000);
  const kstDate = kstNow.toISOString().slice(0, 10);
  const todayYmd = kstDate.replaceAll("-", "");

  db.store.channel_meta.set("member_count", "72");
  db.store.channel_stats.set(kstDate, { kst_date: kstDate, start_count: 68, latest_count: 72, peak_count: 72 });
  db.store.channel_meta.set(
    "flyer_status",
    JSON.stringify({ date: todayYmd, community_sent: 6, goldbox_sent: 0, waiting: 1, updated_at: nowIso })
  );
  db.store.channel_meta.set(
    `source_funnel_${kstDate}`,
    JSON.stringify({
      date: kstDate,
      runs: 12,
      updated_at: nowIso,
      sources: {
        arca: { found: 10, new: 4, price_ok: 2, passed: 1, blocked: 0 },
        ppomppu: { found: 8, new: 3, price_ok: 2, passed: 1, blocked: 0 },
        jirum: { found: 6, new: 2, price_ok: 1, passed: 1, blocked: 0 },
        dealbago: { found: 5, new: 2, price_ok: 1, passed: 1, blocked: 0 },
        lowchart: { found: 4, new: 1, price_ok: 1, passed: 1, blocked: 0 },
      },
    })
  );
  db.store.category_subscriptions.push({ chat_id: "1001", category: "food" }, { chat_id: "1001", category: "living" });
  db.store.category_deliveries.push({ state: "sent", created_at: Date.now() });
  db.store.posted_messages.push({
    message_id: 592,
    chat_id: "@HOTpang911",
    all_closed: 0,
    posted_at: nowIso,
    items_json: JSON.stringify([{ short_title: "블루밍 삼파장 램프", discount_rate: 62, sale_price: 4650 }]),
  });
  db.store.links.push({
    code: "Ab12Cd34",
    target_url: "https://link.coupang.com/a/direct123",
    deal_id: "deal_1",
    product_id: "555",
    source: "dealbago",
    title: "생수 2L 12병",
    sale_price: 8900,
    discount_rate: 30,
    shipping_label: "와우 무료배송",
    option_key: "pid:555",
    created_at: nowIso,
  });

  const env = {
    DB: db,
    TELEGRAM_BOT_TOKEN: "bot-tok",
    TELEGRAM_WEBHOOK_SECRET: "wh-sec",
    TELEGRAM_ADMIN_CHAT_ID: "999001",
    TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
    CLICK_TRACKER_API_KEY: "api-sec",
    COUPANG_ACCESS_KEY: "ak",
    COUPANG_SECRET_KEY: "sk",
  };

  const tgCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.startsWith("https://api.telegram.org/")) {
      const body = init.body ? JSON.parse(init.body) : {};
      tgCalls.push({ url: u, body });
      return new Response(JSON.stringify({ ok: true, result: { message_id: 100 } }), { status: 200 });
    }
    if (u.startsWith("https://api-gateway.coupang.com/")) {
      return new Response(JSON.stringify({ rCode: "0", data: [] }), { status: 200 });
    }
    throw new Error(`Unexpected fetch: ${u}`);
  };

  async function postWebhook(payload) {
    return worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
        body: JSON.stringify(payload),
      }),
      env
    );
  }

  try {
    // 1) Admin /menu keyboard uses 📡 운영 현황 and removes ⚡ 실시간 클릭
    await postWebhook({
      update_id: 101,
      message: { message_id: 1, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "/menu" },
    });
    const menuMsg = tgCalls.find((c) => c.url.endsWith("/sendMessage"));
    assert.ok(menuMsg);
    const kbTexts = menuMsg.body.reply_markup.keyboard.flat().map((b) => b.text);
    assert.ok(kbTexts.includes("📡 운영 현황"));
    assert.ok(!kbTexts.includes("⚡ 실시간 클릭"));

    // 2) "📡 운영 현황", /ops, and legacy /clicks all render ops dashboard without 실시간 클릭
    for (const [idx, triggerText] of ["📡 운영 현황", "/ops", "/clicks"].entries()) {
      tgCalls.length = 0;
      await postWebhook({
        update_id: 102 + idx,
        message: { message_id: 10 + idx, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: triggerText },
      });
      const opsMsg = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 999001);
      assert.ok(opsMsg, `expected ops reply for ${triggerText}`);
      assert.match(opsMsg.body.text, /핫팡 운영 현황/);
      assert.match(opsMsg.body.text, /🟢 정상 가동/);
      assert.match(opsMsg.body.text, /오늘 실행 <b>12회<\/b>/);
      assert.match(opsMsg.body.text, /오늘 채널 발행: <b>6건<\/b>/);
      assert.match(opsMsg.body.text, /72명/);
      assert.match(opsMsg.body.text, /분야·품목 알림: <b>1명<\/b> \(2개\) · 7일 DM <b>1건<\/b>/);
      assert.match(opsMsg.body.text, /https:\/\/t\.me\/HOTpang911\/592/);
      assert.ok(!opsMsg.body.text.includes("실시간 클릭"));
    }

    // 3) Admin /report excludes 실시간 클릭 and includes subscriber + today's sent count
    tgCalls.length = 0;
    await postWebhook({
      update_id: 110,
      message: { message_id: 20, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "/report" },
    });
    const reportEdit = tgCalls.find((c) => c.url.endsWith("/editMessageText"));
    assert.ok(reportEdit);
    assert.match(reportEdit.body.text, /구독자 <b>72명<\/b>/);
    assert.match(reportEdit.body.text, /오늘 채널 발행 <b>6건<\/b>/);
    assert.ok(!reportEdit.body.text.includes("실시간 클릭"));

    // 4) Non-admin recent match alert emits direct target_url, never /r/ redirect
    tgCalls.length = 0;
    await postWebhook({
      update_id: 111,
      message: { message_id: 30, chat: { id: 3001, type: "private" }, from: { id: 3001 }, text: "생수" },
    });
    const matchReply = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 3001);
    assert.ok(matchReply);
    assert.ok(matchReply.body.text.includes("https://link.coupang.com/a/direct123"));
    assert.ok(!matchReply.body.text.includes("/r/Ab12Cd34"));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("GET /deals is disabled (404) & live deals board sync excludes closed items with direct Coupang URLs only", async () => {
  const db = createMockD1();
  const nowIso = new Date().toISOString();

  db.store.channel_meta.set("member_count", "74");
  db.store.posted_messages.push(
    {
      message_id: 660,
      chat_id: "@HOTpang911",
      all_closed: 0,
      posted_at: nowIso,
      caption: "",
      items_json: JSON.stringify([
        {
          deal_id: "arca_1",
          product_id: "111111",
          source: "arca",
          clean_title: "제주 삼다수 2L 12병",
          short_title: "제주 삼다수 2L",
          sale_price: 8900,
          discount_rate: 35,
          category: "food",
          shipping_label: "와우 무료배송",
          deeplink: "https://link.coupang.com/a/directSamda",
          closed: false,
        },
        {
          deal_id: "arca_2_closed_item",
          product_id: "222222",
          source: "arca",
          clean_title: "품절된 휴지 30롤",
          deeplink: "https://link.coupang.com/a/closedItem",
          closed: true,
        },
      ]),
    },
    {
      message_id: 659,
      chat_id: "@HOTpang911",
      all_closed: 1,
      posted_at: nowIso,
      caption: "",
      items_json: JSON.stringify([
        {
          deal_id: "lowchart_3_closed_post",
          product_id: "333333",
          source: "lowchart",
          clean_title: "가격오른 의자",
          deeplink: "https://link.coupang.com/a/closedPost",
          closed: true,
        },
      ]),
    }
  );

  const env = {
    DB: db,
    TELEGRAM_BOT_TOKEN: "bot-tok",
    TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
    CLICK_TRACKER_API_KEY: "api-sec",
    WORKER_BASE_URL: "https://hotpang-click.example.workers.dev",
  };

  const tgCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.startsWith("https://api.telegram.org/")) {
      const body = init.body ? JSON.parse(init.body) : {};
      tgCalls.push({ url: u, body });
      if (u.endsWith("/sendMessage")) {
        return new Response(JSON.stringify({ ok: true, result: { message_id: 777 } }), { status: 200 });
      }
      return new Response(JSON.stringify({ ok: true, result: true }), { status: 200 });
    }
    throw new Error(`Unexpected fetch: ${u}`);
  };

  try {
    // 1) Public /deals external web page is disabled (404)
    const pageRes = await worker.fetch(new Request("https://hotpang-click.example.workers.dev/deals"), env);
    assert.equal(pageRes.status, 404);

    // 2) Unauthorized live-board sync rejected
    const unauth = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/channel/live-board/sync", { method: "POST" }),
      env
    );
    assert.equal(unauth.status, 401);

    // 3) Create & silently pin live board
    const createRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/channel/live-board/sync", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify({ create_if_missing: true }),
      }),
      env
    );
    const createJson = await createRes.json();
    assert.equal(createJson.ok, true);
    assert.equal(createJson.action, "created");
    assert.equal(createJson.message_id, 777);
    assert.equal(db.store.channel_meta.get("live_deals_board_msg_id"), "777");
    const sentBoard = tgCalls.find((c) => c.url.endsWith("/sendMessage"));
    assert.ok(sentBoard);
    assert.equal(sentBoard.body.disable_notification, true);
    const boardLines = sentBoard.body.text.split("\n");
    assert.ok(boardLines[0].startsWith("🔥 <b>실시간 진행 핫딜 1건 ("));
    assert.ok(boardLines[0].endsWith("- 클릭시 이동</b>"));
    assert.ok(!sentBoard.body.text.includes("[광고]"));
    assert.ok(!sentBoard.body.text.includes("수수료"));
    assert.ok(!boardLines[1].startsWith("<i>품절"));
    assert.ok(boardLines[1].includes("이미지가 있는 해당 게시물로 이동"));
    assert.deepEqual(
      sentBoard.body.reply_markup.inline_keyboard[0].map((b) => b.text),
      ["🔥 오늘 쿠팡 핫딜", "💙 오늘 토스 핫딜"]
    );
    assert.ok(sentBoard.body.reply_markup.inline_keyboard[0][0].url.endsWith("?start=today_coupang"));
    assert.ok(sentBoard.body.reply_markup.inline_keyboard[0][1].url.endsWith("?start=today_toss"));
    assert.equal(sentBoard.body.reply_markup.inline_keyboard[1][0].text, "🔔 원하는 품목만 알림 받기");
    assert.ok(sentBoard.body.reply_markup.inline_keyboard[1][0].url.endsWith("?start=categories"));
    assert.ok(sentBoard.body.text.includes("https://t.me/HOTpang911/"));
    assert.ok(!sentBoard.body.text.includes("link.coupang.com"));
    assert.ok(!sentBoard.body.text.includes("toss.shopping"));
    assert.ok(!sentBoard.body.text.includes("workers.dev"));
    assert.ok(!JSON.stringify(sentBoard.body.reply_markup).includes("workers.dev"));
    assert.ok(tgCalls.some((c) => c.url.endsWith("/pinChatMessage") && c.body.message_id === 777));

    // 4) Unchanged sync skips Telegram edit
    tgCalls.length = 0;
    const skipRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/channel/live-board/sync", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify({}),
      }),
      env
    );
    assert.equal((await skipRes.json()).reason, "unchanged");
    assert.equal(tgCalls.length, 0);

    // 5) When active deal closes, next sync edits board message in-place via editMessageText
    db.store.posted_messages[0].all_closed = 1;
    const editRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/channel/live-board/sync", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify({}),
      }),
      env
    );
    const editJson = await editRes.json();
    assert.equal(editJson.action, "edited");
    assert.equal(editJson.count, 0);
    assert.ok(tgCalls.some((c) => c.url.endsWith("/editMessageText") && c.body.message_id === 777));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("Boost Worker upgrades: /api/public/feed (no workers.dev), disabled /deals & /deal/, queryActiveChannelDeals, bot URL diagnosis (0 search), and opt-in category preview", async () => {
  const { queryActiveChannelDeals } = await import("../src/live_deals.js");
  const { categoryDeliveryStatements } = await import("../src/category_alerts.js");
  const db = createMockD1();
  const nowIso = new Date().toISOString();

  db.store.links.push({
    code: "FeedCode1",
    target_url: "https://link.coupang.com/a/feedSamda",
    deal_id: "arca_feed_1",
    product_id: "111111",
    source: "arca",
    title: "치토스 바베큐맛 82g 6봉",
    sale_price: 5900,
    discount_rate: 41,
    unit_info: "봉당 983원",
    shipping_label: "로켓와우 무료배송",
    created_at: nowIso,
  });
  db.store.posted_messages.push(
    {
      message_id: 710,
      chat_id: "@HOTpang911",
      all_closed: 0,
      posted_at: nowIso,
      caption: "",
      items_json: JSON.stringify([
        {
          deal_id: "arca_feed_1",
          product_id: "111111",
          source: "arca",
          clean_title: "치토스 바베큐맛 82g 6봉",
          short_title: "치토스 6봉",
          orig_price: 10000,
          sale_price: 5900,
          discount_rate: 41,
          unit_info: "봉당 983원",
          img_url: "https://thumbnail6.coupangcdn.com/thumbnails/remote/492x492ex/image/cheetos.jpg",
          category: "food",
          shipping_label: "로켓와우 무료배송",
          deeplink: "https://link.coupang.com/a/feedSamda",
          closed: false,
        },
        {
          deal_id: "arca_chair_2",
          product_id: "222222",
          source: "arca",
          clean_title: "원목 화장대 의자 스툴",
          short_title: "화장대 의자",
          orig_price: 50000,
          sale_price: 29900,
          discount_rate: 40,
          category: "beauty",
          shipping_label: "무료배송",
          deeplink: "https://link.coupang.com/a/chairLive",
          closed: false,
        },
      ]),
    },
    {
      message_id: 709,
      chat_id: "@HOTpang911",
      all_closed: 1,
      posted_at: nowIso,
      caption: "",
      items_json: JSON.stringify([
        {
          deal_id: "arca_old_snack",
          product_id: "333333",
          source: "arca",
          clean_title: "프링글스 오리지널 12개",
          orig_price: 20000,
          sale_price: 9900,
          discount_rate: 50,
          category: "food",
          deeplink: "https://link.coupang.com/a/pringlesClosed",
          closed: true,
        },
      ]),
    }
  );
  db.store.category_subscriptions.push({ chat_id: "4001", category: "food" });

  const env = {
    DB: db,
    TELEGRAM_BOT_TOKEN: "bot-tok",
    TELEGRAM_WEBHOOK_SECRET: "wh-sec",
    TELEGRAM_ADMIN_CHAT_ID: "999001",
    TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
    CLICK_TRACKER_API_KEY: "api-sec",
    COUPANG_ACCESS_KEY: "ak",
    COUPANG_SECRET_KEY: "sk",
    WORKER_BASE_URL: "https://hotpang-click.example.workers.dev",
  };

  const fetchCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, opts = {}) => {
    const u = String(url);
    const body = opts.body ? JSON.parse(opts.body) : {};
    fetchCalls.push({ url: u, body, method: opts.method || "GET" });
    if (u.includes("/products/search")) {
      throw new Error("diagnoseCoupangUrl MUST NOT call products/search");
    }
    if (u === "https://link.coupang.com/a/shortDiag1") {
      return new Response("", {
        status: 302,
        headers: { location: "https://www.coupang.com/vp/products/887766?itemId=1122&vendorItemId=3344" },
      });
    }
    if (u === "https://www.lowchart.com/887766-1122") {
      return new Response(
        `<script type="application/ld+json">${JSON.stringify({
          "@type": "Product",
          name: "테스트 크리넥스 24롤",
          offers: { price: 12000 },
          additionalProperty: [
            { name: "관측 평균가", value: "20,000원" },
            { name: "관측 최저가", value: "11,000원" },
            { name: "배송", value: "로켓배송" },
          ],
        })}</script>`,
        { status: 200 }
      );
    }
    if (u.includes("/v1/deeplink")) {
      assert.equal(body.subId, undefined);
      assert.deepEqual(body.coupangUrls, ["https://www.coupang.com/vp/products/887766?itemId=1122&vendorItemId=3344"]);
      return new Response(
        JSON.stringify({ rCode: "0", data: [{ shortenUrl: "https://link.coupang.com/a/diag8877" }] }),
        { status: 200 }
      );
    }
    if (u.startsWith("https://api.telegram.org/")) {
      return new Response(JSON.stringify({ ok: true, result: { message_id: 888 } }), { status: 200 });
    }
    throw new Error(`Unexpected fetch: ${u}`);
  };

  try {
    // 1) /api/public/feed restores title alongside target_url without short_url / workers.dev
    const feedRes = await worker.fetch(new Request("https://hotpang-click.example.workers.dev/api/public/feed?limit=5"), env);
    assert.equal(feedRes.status, 200);
    const feedJson = await feedRes.json();
    assert.equal(feedJson.items[0].title, "치토스 바베큐맛 82g 6봉");
    assert.equal(feedJson.items[0].target_url, "https://link.coupang.com/a/feedSamda");
    assert.equal(feedJson.items[0].short_url, undefined);
    assert.ok(!JSON.stringify(feedJson).includes("workers.dev"));

    // 2) External /deals & /deal/ pages are disabled (404)
    const dealsRes = await worker.fetch(new Request("https://hotpang-click.example.workers.dev/deals?cat=living"), env);
    assert.equal(dealsRes.status, 404);

    const pOpen = await worker.fetch(new Request("https://hotpang-click.example.workers.dev/deal/710-0"), env);
    assert.equal(pOpen.status, 404);

    const pClosed = await worker.fetch(new Request("https://hotpang-click.example.workers.dev/deal/709-0"), env);
    assert.equal(pClosed.status, 404);

    // 3) queryActiveChannelDeals returns enriched metadata, excludes closed, and fixes category (화장대 의자 -> living)
    const activeDeals = await queryActiveChannelDeals(env, { hours: 36, limit: 40 });
    assert.equal(activeDeals.length, 2);
    assert.equal(activeDeals[0].unit_info, "봉당 983원");
    assert.ok(activeDeals[0].img_url.includes("cheetos.jpg"));
    assert.ok(activeDeals.every((d) => d.url.startsWith("https://link.coupang.com/a/")));
    const chairDeal = activeDeals.find((d) => d.title === "원목 화장대 의자 스툴");
    assert.ok(chairDeal);
    assert.equal(chairDeal.category, "living");

    // 4) categoryDeliveryStatements uses green CTA with discount+price
    const catStmts = categoryDeliveryStatements(
      db,
      {
        items: [{ deeplink: "https://link.coupang.com/a/feedSamda", clean_title: "치토스 6봉", sale_price: 5900, discount_rate: 41 }],
        category_items: [{ category: "food", title: "치토스 6봉", deeplink: "https://link.coupang.com/a/feedSamda", caption: "x" }],
      },
      "@HOTpang911",
      710,
      nowIso
    );
    assert.equal(catStmts.length, 1);

    // 5) On-demand categories:preview edits menu in-place (ZERO unsolicited push DM!)
    fetchCalls.length = 0;
    const cbRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
        body: JSON.stringify({
          update_id: 501,
          callback_query: {
            id: "cb-prev-1",
            from: { id: 4001 },
            message: { message_id: 321, chat: { id: 4001, type: "private" } },
            data: "categories:preview",
          },
        }),
      }),
      env
    );
    assert.equal(cbRes.status, 200);
    assert.equal(fetchCalls.filter((c) => c.url.endsWith("/sendMessage")).length, 0);
    const previewEdit = fetchCalls.find((c) => c.url.endsWith("/editMessageText") && c.body.chat_id === 4001);
    assert.ok(previewEdit);
    assert.ok(previewEdit.body.text.includes("치토스 6봉"));
    assert.equal(previewEdit.body.reply_markup.inline_keyboard[0][0].style, "success");
    assert.equal(previewEdit.body.reply_markup.inline_keyboard[0][0].url, "https://link.coupang.com/a/feedSamda");
    assert.ok(!JSON.stringify(previewEdit.body).includes("workers.dev"));

    // 5b) Non-admin /start -> shopperMenu contains ZERO workers.dev URLs
    fetchCalls.length = 0;
    const startRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
        body: JSON.stringify({
          update_id: 503,
          message: {
            message_id: 100,
            chat: { id: 4001, type: "private" },
            from: { id: 4001 },
            text: "/start",
          },
        }),
      }),
      env
    );
    assert.equal(startRes.status, 200);
    const startSend = fetchCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 4001);
    assert.ok(startSend);
    assert.ok(!JSON.stringify(startSend.body).includes("workers.dev"));

    // 6) Non-admin pastes Coupang URL -> 3-week lowchart diagnosis + green official deeplink (subId="" & 0 search)
    fetchCalls.length = 0;
    const diagRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
        body: JSON.stringify({
          update_id: 502,
          message: {
            message_id: 99,
            chat: { id: 4001, type: "private" },
            from: { id: 4001 },
            text: "이거 사도 되나요? https://link.coupang.com/a/shortDiag1",
          },
        }),
      }),
      env
    );
    assert.equal(diagRes.status, 200);
    const diagSend = fetchCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 4001);
    assert.ok(diagSend);
    assert.match(diagSend.body.text, /3주 평균 대비 40% 저렴/);
    assert.equal(diagSend.body.reply_markup.inline_keyboard[0][0].style, "success");
    assert.equal(diagSend.body.reply_markup.inline_keyboard[0][0].url, "https://link.coupang.com/a/diag8877");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("Admin-only 수집 현황 dashboard tracks GHA/KR runners, status badges, period switch, and blocks non-admins", async () => {
  const db = createMockD1();
  const env = {
    DB: db,
    TELEGRAM_BOT_TOKEN: "bot-tok",
    TELEGRAM_WEBHOOK_SECRET: "wh-sec",
    TELEGRAM_ADMIN_CHAT_ID: "999001",
    TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
    CLICK_TRACKER_API_KEY: "api-sec",
  };

  // 1) POST /api/channel/funnel with runner="gha" and runner="kr"
  const postFunnel = (body) =>
    worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/channel/funnel", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: "Bearer api-sec" },
        body: JSON.stringify(body),
      }),
      env
    );

  const ghaRes = await postFunnel({
    runner: "gha",
    sources: {
      arca: { found: 20, new: 4, price_ok: 3, passed: 2, blocked: 5 },
      direct_tracker: { found: 40, new: 39, price_ok: 40, passed: 3, blocked: 0 },
      unit_anomaly: { found: 18, new: 18, price_ok: 18, passed: 1, blocked: 0 },
      catbest_shadow: { found: 300, new: 300, price_ok: 300, passed: 2, blocked: 0 },
      it_seed_shadow: { found: 12, new: 12, price_ok: 12, passed: 12, blocked: 0 },
    },
  });
  assert.equal(ghaRes.status, 200);

  const krRes = await postFunnel({
    runner: "kr",
    sources: {
      fmkorea: { found: 2, new: 2, price_ok: 0, passed: 0, blocked: 40, reasons: { list_http_430: 4 } },
      clien: { found: 0, new: 0, price_ok: 0, passed: 0, blocked: 0 },
      jirum: {
        found: 50,
        new: 15,
        price_ok: 4,
        passed: 2,
        blocked: 0,
        routes: { 맘이베베: { found: 20, new: 8 }, 이토랜드: { found: 12, new: 5 } },
      },
      lowchart: { found: 30, new: 6, price_ok: 2, passed: 1, blocked: 0 },
      goldbox_auto: { found: 26, new: 10, price_ok: 2, passed: 2, blocked: 0 },
      rank_surge: { found: 14, new: 6, price_ok: 3, passed: 1, blocked: 0 },
    },
  });
  assert.equal(krRes.status, 200);

  const getFunnelRes = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/channel/funnel?days=1", {
      headers: { Authorization: "Bearer api-sec" },
    }),
    env
  );
  assert.equal(getFunnelRes.status, 200);
  const funnelJson = await getFunnelRes.json();
  assert.equal(funnelJson.runners.gha.runs, 1);
  assert.equal(funnelJson.runners.kr.runs, 1);

  const tgCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.startsWith("https://api.telegram.org/")) {
      const body = init.body ? JSON.parse(init.body) : {};
      tgCalls.push({ url: u, body });
      return new Response(JSON.stringify({ ok: true, result: { message_id: 222 } }), { status: 200 });
    }
    throw new Error(`Unexpected fetch: ${u}`);
  };

  const postWebhook = (payload) =>
    worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
        body: JSON.stringify(payload),
      }),
      env
    );

  try {
    // 2) Admin /menu keyboard includes 🔎 수집 현황
    await postWebhook({
      update_id: 601,
      message: { message_id: 1, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "/menu" },
    });
    const kbTexts = tgCalls.find((c) => c.url.endsWith("/sendMessage")).body.reply_markup.keyboard.flat().map((b) => b.text);
    assert.ok(kbTexts.includes("🔎 수집 현황"));

    // 3) Admin sends "🔎 수집 현황" -> renders both runners, partial arca, blocked fmkorea, jirum sub-routes, no workers.dev
    tgCalls.length = 0;
    await postWebhook({
      update_id: 602,
      message: { message_id: 2, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "🔎 수집 현황" },
    });
    const dashMsg = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 999001);
    assert.ok(dashMsg);
    assert.match(dashMsg.body.text, /핫딜 수집 현황.*오늘/);
    assert.match(dashMsg.body.text, /☁️ 클라우드\(5분\): 🟢/);
    assert.match(dashMsg.body.text, /💻 한국PC\(15분\): 🟢/);
    assert.match(dashMsg.body.text, /🟡 <b>아카라이브<\/b>.*해외IP 403·국내정상/);
    assert.match(dashMsg.body.text, /🔴 <b>에펨코리아<\/b>.*HTTP 430 차단/);
    assert.match(dashMsg.body.text, /⚪ 클리앙 · 쿠팡글 0건/);
    assert.match(dashMsg.body.text, /맘이베베 8 · 이토랜드 5/);
    assert.match(dashMsg.body.text, /직접 급락추적.*통과 <b>3<\/b>/);
    assert.match(dashMsg.body.text, /자체 감지 엔진/);
    assert.match(dashMsg.body.text, /골드박스\(자체\) · 검증 26 → 통과 <b>2<\/b>/);
    assert.match(dashMsg.body.text, /랭킹급등\(자체\) · 검증 14 → 통과 <b>1<\/b>/);
    assert.match(dashMsg.body.text, /단가초저가\(자체\) · 검증 18 → 통과 <b>1<\/b>/);
    assert.ok(!dashMsg.body.text.includes("workers.dev"));
    assert.equal(dashMsg.body.reply_markup.inline_keyboard[0][0].text, "✓ 오늘");

    // 4) Admin taps 3일 tab (sources:3) -> edits dashboard in-place
    tgCalls.length = 0;
    await postWebhook({
      update_id: 603,
      callback_query: {
        id: "cb-src-3",
        from: { id: 999001 },
        message: { message_id: 222, chat: { id: 999001, type: "private" } },
        data: "sources:3",
      },
    });
    const editCall = tgCalls.find((c) => c.url.endsWith("/editMessageText"));
    assert.ok(editCall);
    assert.match(editCall.body.text, /최근 3일/);
    assert.equal(editCall.body.reply_markup.inline_keyboard[0][1].text, "✓ 3일");

    // 5) Non-admin cannot open /수집 or sources:3 callback
    tgCalls.length = 0;
    await postWebhook({
      update_id: 604,
      message: { message_id: 3, chat: { id: 4001, type: "private" }, from: { id: 4001 }, text: "/수집" },
    });
    await postWebhook({
      update_id: 605,
      callback_query: {
        id: "cb-nonadmin-src",
        from: { id: 4001 },
        message: { message_id: 99, chat: { id: 4001, type: "private" } },
        data: "sources:3",
      },
    });
    assert.ok(!tgCalls.some((c) => c.url.endsWith("/sendMessage") && String(c.body.text || "").includes("핫딜 수집 현황")));
    assert.ok(!tgCalls.some((c) => c.url.endsWith("/editMessageText")));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("Admin-only 유저·DM 상세 통계 4탭 대시보드와 ctag 기반 텔레그램/외부 주문 판별이 정확히 동작한다", async () => {
  const db = createMockD1();
  const nowIso = new Date().toISOString();
  const nowMs = Date.now();
  const kstDate = new Date(nowMs + 9 * 3600 * 1000).toISOString().slice(0, 10);

  db.store.bot_sessions.set("1001", "{}");
  db.store.bot_sessions.set("1002", "{}");
  db.store.bot_sessions.set("1003", "{}");
  db.store.bot_sessions.set("1004", "{}");
  db.store.category_subscriptions.push(
    { chat_id: "1001", category: "food.water", since: nowIso },
    { chat_id: "1001", category: "living", since: nowIso },
    { chat_id: "1002", category: "living", since: nowIso }
  );
  db.store.category_deliveries.push(
    ...["food_message","food_shown","food_omitted","food_duplicate","sent"].map(state => (
      {category:"food", state, created_at:nowMs - 1000}
    )),
    { category: "food.water", state: "sent", created_at: nowMs - 1000 },
    { category: "living", state: "sent", created_at: nowMs - 2000 },
    { category: "living", state: "blocked", created_at: nowMs - 3000 }
  );
  db.store.keyword_alerts.push(
    {
      id: 1,
      chat_id: "1001",
      keyword: "닌텐도스위치2",
      keyword_norm: "닌텐도스위치2",
      max_price: 550000,
      min_discount: 10,
      exclude_terms: "케이스",
      hit_count: 2,
      last_notified_at: nowIso,
      created_at: nowIso,
    },
    {
      id: 2,
      chat_id: "1003",
      keyword: "우들 키즈워치",
      keyword_norm: "우들키즈워치",
      max_price: 0,
      min_discount: 0,
      exclude_terms: "",
      hit_count: 0,
      last_notified_at: "",
      created_at: nowIso,
    }
  );
  db.store.channel_meta.set("member_count", "105");
  db.store.channel_stats.set(kstDate, { kst_date: kstDate, start_count: 100, latest_count: 105, peak_count: 105 });
  db.store.posted_messages.push({
    message_id: 700,
    chat_id: "@HOTpang911",
    all_closed: 0,
    posted_at: nowIso,
    items_json: JSON.stringify([{ source: "arca", short_title: "프링글스" }]),
  });
  db.store.links.push({
    code: "tgLink1",
    target_url: "https://link.coupang.com/a/tgLink1",
    deal_id: "arca_1",
    product_id: "7196291921",
    source: "arca",
    title: "프링글스 3개",
    sale_price: 4580,
    discount_rate: 54,
    created_at: nowIso,
  });

  const env = {
    DB: db,
    TELEGRAM_BOT_TOKEN: "bot-tok",
    TELEGRAM_WEBHOOK_SECRET: "wh-sec",
    TELEGRAM_ADMIN_CHAT_ID: "999001",
    TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
    CLICK_TRACKER_API_KEY: "api-sec",
    COUPANG_ACCESS_KEY: "ak",
    COUPANG_SECRET_KEY: "sk",
  };

  // 1) Authenticated API endpoints work
  const apiRes = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/admin/user-stats", {
      headers: { Authorization: "Bearer api-sec" },
    }),
    env
  );
  assert.equal(apiRes.status, 200);
  const statsJson = await apiRes.json();
  assert.equal(statsJson.bot_users, 4);
  assert.equal(statsJson.alert_users_total, 3);
  assert.equal(statsJson.category_users, 2);
  assert.equal(statsJson.keyword_users, 2);
  assert.deepEqual(statsJson.dm_7d, {sent:3, ready:0, unconfirmed:0, blocked:1, failed:0, food_shown:2, food_omitted:1, food_legacy_rows:1});
  assert.ok(!JSON.stringify(statsJson.user_profiles).includes("1001")); // raw chat_id never exposed

  const byProdRes = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/links/by-products?ids=7196291921,6429602575", {
      headers: { Authorization: "Bearer api-sec" },
    }),
    env
  );
  assert.equal(byProdRes.status, 200);
  const byProdJson = await byProdRes.json();
  assert.equal(byProdJson.items["7196291921"].source, "arca");
  assert.equal(byProdJson.items["6429602575"], undefined);

  const tgCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.startsWith("https://api.telegram.org/")) {
      const body = init.body ? JSON.parse(init.body) : {};
      tgCalls.push({ url: u, body });
      return new Response(JSON.stringify({ ok: true, result: { message_id: 333 } }), { status: 200 });
    }
    if (u.includes("/reports/commission")) {
      return new Response(
        JSON.stringify({
          rCode: "0",
          data: [{ date: kstDate.replaceAll("-", ""), subId: "", click: 10, order: 3, cancel: 0, gmv: 26590, commission: 799 }],
        }),
        { status: 200 }
      );
    }
    if (u.includes("/reports/orders")) {
      return new Response(
        JSON.stringify({
          rCode: "0",
          data: [
            { date: kstDate.replaceAll("-", ""), subId: "", ctag: "7196291921", productId: 7196291921, productName: "프링글스", quantity: 1, gmv: 4580, commission: 138 },
            { date: kstDate.replaceAll("-", ""), subId: "", ctag: "7196291921", productId: 9726287091, productName: "스크래쳐", quantity: 1, gmv: 12120, commission: 364 },
            { date: kstDate.replaceAll("-", ""), subId: "", ctag: "6429602575", productId: 6429602575, productName: "고운발 크림", quantity: 1, gmv: 9890, commission: 297 },
          ],
        }),
        { status: 200 }
      );
    }
    throw new Error(`Unexpected fetch: ${u}`);
  };

  const postWebhook = (payload) =>
    worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
        body: JSON.stringify(payload),
      }),
      env
    );

  try {
    // 2) Admin opens "📈 유저·DM 통계" -> Korean subtopic name ("식료품 · 생수·음료") & all 4 tabs
    await postWebhook({
      update_id: 701,
      message: { message_id: 1, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "📈 유저·DM 통계" },
    });
    const catMsg = tgCalls.find((c) => c.url.endsWith("/sendMessage"));
    assert.ok(catMsg);
    assert.match(catMsg.body.text, /봇 대화 유저: <b>4명<\/b> → 알림 등록 <b>3명<\/b>/);
    assert.match(catMsg.body.text, /식료품 · 생수·음료/);
    assert.match(catMsg.body.text, /생활용품.*2명/);

    // 3) Tab switch to kw, users, trend
    for (const [cbData, pattern] of [
      ["ustats:kw", /닌텐도스위치2.*550,000원↓ 10%↑ -케이스/],
      ["ustats:users", /알림 구독자별 DM 설정.*3명 · 익명/],
      ["ustats:trend", /채널 구독자 최근 7일/],
    ]) {
      tgCalls.length = 0;
      await postWebhook({
        update_id: 702,
        callback_query: {
          id: `cb-${cbData}`,
          from: { id: 999001 },
          message: { message_id: 333, chat: { id: 999001, type: "private" } },
          data: cbData,
        },
      });
      const edit = tgCalls.find((c) => c.url.endsWith("/editMessageText"));
      assert.ok(edit, `expected edit for ${cbData}`);
      assert.match(edit.body.text, pattern);
      assert.ok(!edit.body.text.includes("1001"));
    }

    // 주간 조회에서만 주문 출처를 대조한다.
    tgCalls.length = 0;
    await postWebhook({
      update_id: 710,
      callback_query: { id: "weekly", from: { id: 999001 }, message: { message_id: 5, chat: { id: 999001, type: "private" } }, data: "menu:weekly" },
    });
    const repEdit = tgCalls.find((c) => c.url.endsWith("/editMessageText"));
    assert.ok(repEdit);
    assert.match(repEdit.body.text, /최근 7일 주문 출처 판별 \(ctag 대조\)/);
    assert.match(repEdit.body.text, /텔레그램\(@HOTpang911\): <b>2건 · 16,700원<\/b> \(수익 502원 · 직접 1 \/ 연관 1\)/);
    assert.match(repEdit.body.text, /외부 일반링크: <b>1건 · 9,890원<\/b>/);
    assert.match(repEdit.body.text, /✈️텔레그램·아카라이브\] 프링글스/);
    assert.match(repEdit.body.text, /✈️텔레그램·아카라이브·연관\] 스크래쳐/);
    assert.match(repEdit.body.text, /🔖외부 일반링크\] 고운발 크림/);

    // 5) Non-admin blocked from /유저통계 & ustats:kw
    tgCalls.length = 0;
    await postWebhook({
      update_id: 711,
      message: { message_id: 6, chat: { id: 4001, type: "private" }, from: { id: 4001 }, text: "/유저통계" },
    });
    await postWebhook({
      update_id: 712,
      callback_query: {
        id: "cb-nonadmin-ustats",
        from: { id: 4001 },
        message: { message_id: 99, chat: { id: 4001, type: "private" } },
        data: "ustats:kw",
      },
    });
    assert.ok(!tgCalls.some((c) => c.url.endsWith("/sendMessage") && String(c.body.text || "").includes("유저 · DM 상세 통계")));
    assert.ok(!tgCalls.some((c) => c.url.endsWith("/editMessageText")));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("v3 시세/단가 D1 동기화(/api/price-sync), demand_by_field, option_key 조회가 정확히 동작한다", async () => {
  const db = createMockD1();
  const nowIso = new Date().toISOString();
  const staleIso = new Date(Date.now() - 35 * 86400 * 1000).toISOString();
  const staleYmd = staleIso.slice(0, 10);
  const kstYmd = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10);

  db.store.category_subscriptions.push(
    { chat_id: "u1", category: "beauty", since: nowIso },
    { chat_id: "u2", category: "beauty", since: nowIso },
    { chat_id: "u1", category: "food.water", since: nowIso },
    { chat_id: "u2", category: "food.snack", since: nowIso }
  );
  db.store.posted_messages.push({
    message_id: 901,
    chat_id: "@HOTpang911",
    all_closed: 0,
    posted_at: nowIso,
    items_json: JSON.stringify([
      { source: "jirum", category: "food.water", short_title: "삼다수" },
      { source: "arca", category: "food.snack", short_title: "초코파이" },
    ]),
  });
  db.store.links.push({
    code: "optLink1",
    target_url: "https://link.coupang.com/a/optLink1",
    deal_id: "d_opt_1",
    product_id: "88112233",
    source: "arca",
    title: "에어팟 프로 2세대",
    sale_price: 259000,
    discount_rate: 20,
    option_key: "pid:88112233:vid:998877",
    created_at: nowIso,
  });

  const env = {
    DB: db,
    CLICK_TRACKER_API_KEY: "api-sec",
  };

  // 1) Auth guard on /api/price-sync
  const unauthRes = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/price-sync"),
    env
  );
  assert.equal(unauthRes.status, 401);

  // 2) POST /api/price-sync: merges + prunes >30d + caps 35/bucket
  const bulkSamples = {};
  for (let i = 0; i < 40; i += 1) {
    bulkSamples[`water|pid:300${i}:iid:1`] = {
      ok: `pid:300${i}:iid:1`,
      pid: `300${i}`,
      d: kstYmd,
      st: "wow_free",
      p: 10000 + i * 100,
      cat: "food",
      mt: "per_100ml",
      mv: 40 + i,
      ub: "water",
      ts: nowIso,
    };
  }
  bulkSamples["water|pid:9999:iid:1"] = {
    ok: "pid:9999:iid:1",
    pid: "9999",
    d: staleYmd,
    st: "wow_free",
    p: 9900,
    cat: "food",
    mt: "per_100ml",
    mv: 35,
    ub: "water",
    ts: staleIso,
  };

  const postRes1 = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/price-sync", {
      method: "POST",
      headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
      body: JSON.stringify({
        baselines: {
          "pid:7001:vid:1": { pid: "7001", st: "wow_free", cat: "beauty", avg: 25000, min: 19000, ub: "", mt: "", ts: nowIso },
          "pid:7002:vid:2": { pid: "7002", st: "free", cat: "food", avg: 15000, min: 12000, ub: "water", mt: "per_100ml", ts: staleIso },
        },
        unit_samples: bulkSamples,
      }),
    }),
    env
  );
  assert.equal(postRes1.status, 200);
  const p1Json = await postRes1.json();
  assert.equal(p1Json.baseline_count, 1);
  assert.equal(p1Json.unit_sample_count, 35);

  // Merge second baseline via second POST
  const postRes2 = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/price-sync", {
      method: "POST",
      headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
      body: JSON.stringify({
        baselines: {
          "pid:7003:vid:3": { pid: "7003", st: "free", cat: "it", avg: 199000, min: 175000, ts: nowIso },
        },
        unit_samples: {},
      }),
    }),
    env
  );
  assert.equal(postRes2.status, 200);
  const getSyncRes = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/price-sync", {
      headers: { Authorization: "Bearer api-sec" },
    }),
    env
  );
  assert.equal(getSyncRes.status, 200);
  const syncData = await getSyncRes.json();
  assert.equal(syncData.baselines["pid:7001:vid:1"].avg, 25000);
  assert.equal(syncData.baselines["pid:7003:vid:3"].avg, 199000);
  assert.equal(syncData.baselines["pid:7002:vid:2"], undefined);

  // 3) demand_by_field & supply_48h_by_field on /api/admin/user-stats
  const uStatsRes = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/admin/user-stats", {
      headers: { Authorization: "Bearer api-sec" },
    }),
    env
  );
  assert.equal(uStatsRes.status, 200);
  const uStats = await uStatsRes.json();
  assert.deepEqual(uStats.demand_by_field, { beauty: 2, food: 2 });
  assert.deepEqual(uStats.supply_48h_by_field, { food: 2 });

  // 4) option_key returned by /api/links/by-products
  const byProdRes = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/links/by-products?ids=88112233", {
      headers: { Authorization: "Bearer api-sec" },
    }),
    env
  );
  assert.equal(byProdRes.status, 200);
  const byProd = await byProdRes.json();
  assert.equal(byProd.items["88112233"].option_key, "pid:88112233:vid:998877");
});

test("readFlyerStatus 실제 SQLite posted_messages 합산 + 14분류 supply_48h_by_field + 오염표본 차단 + coupa.ng 진단 & 워치링크 연계", async () => {
  // 1) Real DatabaseSync SQLite: flyer_status=0일 때도 당일 posted_messages 합산 반환
  const sqlite = new DatabaseSync(":memory:");
  try {
    sqlite.exec(`
      CREATE TABLE channel_meta(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
      CREATE TABLE posted_messages(message_id INTEGER PRIMARY KEY, chat_id TEXT, items_json TEXT, all_closed INTEGER, posted_at TEXT);
    `);
    const nowIso = new Date().toISOString();
    const kstToday = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10).replaceAll("-", "");
    sqlite.prepare("INSERT INTO channel_meta VALUES (?, ?, ?)").run(
      "flyer_status",
      JSON.stringify({ date: kstToday, community_sent: 0, goldbox_sent: 0, waiting: 1, updated_at: nowIso }),
      nowIso
    );
    sqlite.prepare("INSERT INTO posted_messages VALUES (?, ?, ?, ?, ?)").run(
      700,
      "@HOTpang911",
      JSON.stringify([{ deal_id: "d1" }, { deal_id: "d2" }, { deal_id: "d3" }]),
      0,
      nowIso
    );
    sqlite.prepare("INSERT INTO posted_messages VALUES (?, ?, ?, ?, ?)").run(
      701,
      "@HOTpang911",
      JSON.stringify([{ deal_id: "d4" }]),
      0,
      nowIso
    );
    const wrapSqliteDb = {
      prepare: (sql) => ({
        first: () => sqlite.prepare(sql).get() || null,
        all: () => ({ results: sqlite.prepare(sql).all() }),
        run: () => ({ meta: sqlite.prepare(sql).run() }),
        bind: (...params) => ({
          first: () => sqlite.prepare(sql).get(...params) || null,
          all: () => ({ results: sqlite.prepare(sql).all(...params) }),
          run: () => ({ meta: sqlite.prepare(sql).run(...params) }),
        }),
      }),
    };
    const stRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/channel/status", {
        headers: { Authorization: "Bearer api-sec" },
      }),
      { DB: wrapSqliteDb, CLICK_TRACKER_API_KEY: "api-sec", TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911" }
    );
    assert.equal(stRes.status, 200);
    const stJson = await stRes.json();
    assert.equal(stJson.status.community_sent, 4);
    assert.equal(stJson.status.waiting, 1);

    // 날짜 경과 롤오버 시 goldbox_sent/waiting=0 초기화 + updated_at 보존
    const prevUpdIso = "2026-12-05T18:00:00Z";
    sqlite.prepare("UPDATE channel_meta SET value = ? WHERE key = 'flyer_status'").run(
      JSON.stringify({ date: "20200101", community_sent: 9, goldbox_sent: 3, waiting: 5, updated_at: prevUpdIso })
    );
    const rollRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/channel/status", {
        headers: { Authorization: "Bearer api-sec" },
      }),
      { DB: wrapSqliteDb, CLICK_TRACKER_API_KEY: "api-sec", TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911" }
    );
    const rollJson = await rollRes.json();
    assert.equal(rollJson.status.date, kstToday);
    assert.equal(rollJson.status.community_sent, 4);
    assert.equal(rollJson.status.goldbox_sent, 0);
    assert.equal(rollJson.status.waiting, 0);
    assert.equal(rollJson.status.updated_at, prevUpdIso);
  } finally {
    sqlite.close();
  }

  // 2) supply_48h_by_field 14분류 보정 + 오염 표본 차단 + diagnoseCoupangUrl(coupa.ng/품절/급등/워치메타)
  const db = createMockD1();
  const nowIso = new Date().toISOString();
  const kstYmd = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10);
  db.store.posted_messages.push({
    message_id: 950,
    chat_id: "@HOTpang911",
    all_closed: 0,
    posted_at: nowIso,
    items_json: JSON.stringify([
      { source: "arca", category: "general", broad_field: "beauty", clean_title: "선크림" },
      { source: "arca", category: "general", clean_title: "레고 테크닉" },
      { source: "arca", category: "living", clean_title: "원목 거실장" },
    ]),
  });

  const env = {
    DB: db,
    TELEGRAM_BOT_TOKEN: "bot-tok",
    TELEGRAM_WEBHOOK_SECRET: "wh-sec",
    TELEGRAM_ADMIN_CHAT_ID: "999001",
    TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
    CLICK_TRACKER_API_KEY: "api-sec",
    COUPANG_ACCESS_KEY: "ak",
    COUPANG_SECRET_KEY: "sk",
  };

  const uStatsRes = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/admin/user-stats", {
      headers: { Authorization: "Bearer api-sec" },
    }),
    env
  );
  const uStats = await uStatsRes.json();
  assert.deepEqual(uStats.supply_48h_by_field, { beauty: 1, hobby: 1, interior: 1 });

  // 오염 단가 표본(5237.84) 차단 & 정상(35.0) 유지
  const poisonPost = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/price-sync", {
      method: "POST",
      headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
      body: JSON.stringify({
        unit_samples: {
          "water|pid:9055230703:vid:93553714655": {
            ok: "pid:9055230703:vid:93553714655", pid: "9055230703", d: kstYmd, st: "wow_free",
            p: 9690, mt: "per_100ml", mv: 5237.84, ub: "water", ts: nowIso,
          },
          "water|pid:9055230799:vid:1": {
            ok: "pid:9055230799:vid:1", pid: "9055230799", d: kstYmd, st: "wow_free",
            p: 8400, mt: "per_100ml", mv: 35.0, ub: "water", ts: nowIso,
          },
        },
      }),
    }),
    env
  );
  const poisonJson = await poisonPost.json();
  assert.equal(poisonJson.unit_sample_count, 1);

  const tgSent = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u === "https://coupa.ng/testShort") {
      return new Response("", {
        status: 302,
        headers: { location: "https://www.coupang.com/vp/products/556677?itemId=11&vendorItemId=22" },
      });
    }
    if (u === "https://www.lowchart.com/556677-11") {
      return new Response(
        `<script type="application/ld+json">${JSON.stringify({
          "@type": "Product",
          sku: "556677-11",
          name: "삼다수 무라벨 2L 12병",
          offers: { price: 11000, availability: "https://schema.org/OutOfStock" },
          additionalProperty: [
            { name: "관측 평균가", value: "15,000원" },
            { name: "관측 최저가", value: "10,000원" },
          ],
        })}</script>`,
        { status: 200 }
      );
    }
    if (u.includes("/v1/deeplink")) {
      return new Response(
        JSON.stringify({ rCode: "0", data: [{ shortenUrl: "https://link.coupang.com/a/coupaNgOut" }] }),
        { status: 200 }
      );
    }
    if (u.startsWith("https://api.telegram.org/")) {
      tgSent.push(init.body ? JSON.parse(init.body) : {});
      return new Response(JSON.stringify({ ok: true, result: { message_id: 200 } }), { status: 200 });
    }
    throw new Error(`Unexpected fetch: ${u}`);
  };
  try {
    const wRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
        body: JSON.stringify({
          update_id: 901,
          message: { message_id: 55, chat: { id: 4002, type: "private" }, from: { id: 4002 }, text: "https://coupa.ng/testShort" },
        }),
      }),
      env
    );
    assert.equal(wRes.status, 200);
    assert.ok(tgSent.some((m) => String(m.text || "").includes("품절 또는 판매 종료")));
    const diagLinks = await (await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/links/by-products?ids=556677", {
        headers: { Authorization: "Bearer api-sec" },
      }),
      env
    )).json();
    assert.equal(diagLinks.items["556677"].title, "삼다수 무라벨 2L 12병");
    assert.equal(diagLinks.items["556677"].option_key, "pid:556677:vid:22");
    const pubFeed = await (await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/public/feed?limit=10"),
      env
    )).json();
    assert.ok(!pubFeed.items.some((it) => it.source === "user_watch_diag"));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("Round2 회귀: user_watch_diag 제외, baselines 오염차단, JSON-LD @graph/array, :wt:, KR 워치독 기준시각", async () => {
  const nowIso = new Date().toISOString();

  // 1) 실SQLite에서 /api/alerts/recent user_watch_diag 제외 검증
  const sqlite = new DatabaseSync(":memory:");
  try {
    sqlite.exec(`
      CREATE TABLE links(
        code TEXT PRIMARY KEY, target_url TEXT, deal_id TEXT, product_id TEXT,
        source TEXT, track TEXT, title TEXT, sale_price INTEGER, discount_rate INTEGER,
        unit_info TEXT, shipping_label TEXT, option_key TEXT, created_at TEXT
      );
    `);
    const ins = sqlite.prepare("INSERT INTO links VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)");
    ins.run("c1", "https://link.coupang.com/a/ok1", "arca_1", "1111", "arca", "A", "삼다수 2L 12병", 7000, 30, "", "무료배송", "pid:1111:vid:1", nowIso);
    ins.run("c2", "https://link.coupang.com/a/bad1", "watch_diag_2222", "2222", "user_watch_diag", "B", "삼다수 2L 12병", 9900, 0, "", "", "pid:2222:vid:2", nowIso);
    const dbSqlite = {
      prepare: (sql) => ({
        first: () => sqlite.prepare(sql).get() || null,
        all: () => ({ results: sqlite.prepare(sql).all() }),
        run: () => ({ meta: sqlite.prepare(sql).run() }),
        bind: (...params) => ({
          first: () => sqlite.prepare(sql).get(...params) || null,
          all: () => ({ results: sqlite.prepare(sql).all(...params) }),
          run: () => ({ meta: sqlite.prepare(sql).run(...params) }),
        }),
      }),
    };
    const recRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/alerts/recent?keyword=%EC%82%BC%EB%8B%A4%EC%88%98", {
        headers: { Authorization: "Bearer api-sec" },
      }),
      { DB: dbSqlite, CLICK_TRACKER_API_KEY: "api-sec" }
    );
    assert.equal(recRes.status, 200);
    const recJson = await recRes.json();
    assert.equal(recJson.matches.length, 1);
    assert.equal(recJson.matches[0].code, "c1");
  } finally {
    sqlite.close();
  }

  // 2) queryActiveChannelDeals user_watch_diag 제외 & /api/price-sync baselines 오염 차단
  const db = createMockD1();
  db.store.links.push({
    code: "wd1", target_url: "https://link.coupang.com/a/wd1", deal_id: "watch_diag_3333",
    product_id: "3333", source: "user_watch_diag", title: "삼다수 진단용", sale_price: 9000,
    discount_rate: 0, shipping_label: "", unit_info: "", created_at: nowIso,
  });
  const activeDeals = await queryActiveChannelDeals({ DB: db, TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911" });
  assert.ok(!activeDeals.some((d) => d.product_id === "3333"));

  const env = { DB: db, CLICK_TRACKER_API_KEY: "api-sec", COUPANG_ACCESS_KEY: "ak", COUPANG_SECRET_KEY: "sk" };
  const psRes = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/price-sync", {
      method: "POST",
      headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
      body: JSON.stringify({
        baselines: {
          "pid:9055230703:vid:1": { pid: "9055230703", st: "wow_free", cat: "living", avg: 9690, min: 9690, ub: "water", mt: "per_100ml", mv: 5237.84, ts: nowIso },
          "pid:9055230799:vid:1": { pid: "9055230799", st: "wow_free", cat: "food", avg: 8400, min: 7900, ub: "water", mt: "per_100ml", mv: 35.0, ts: nowIso },
        },
      }),
    }),
    env
  );
  assert.equal(psRes.status, 200);
  const psGet = await (await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/price-sync", { headers: { Authorization: "Bearer api-sec" } }),
    env
  )).json();
  assert.equal(psGet.baselines["pid:9055230703:vid:1"].ub, "");
  assert.equal(psGet.baselines["pid:9055230703:vid:1"].mv, null);
  assert.equal(psGet.baselines["pid:9055230799:vid:1"].ub, "water");
  assert.equal(psGet.baselines["pid:9055230799:vid:1"].mv, 35);

  // 3) diagnoseCoupangUrl JSON-LD @graph + mismatched sku skip + array offers & :wt: 라벨
  assert.ok(formatAlertConditionBadge({ keyword: "opt:pid:1:wt:500g:n2" }).includes("500g×2개"));
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u === "https://www.lowchart.com/778899-33") {
      return new Response(
        `<script type="application/ld+json">${JSON.stringify({
          "@graph": [
            { "@type": "Product", sku: "999999-1", name: "다른 추천상품", offers: { price: 1000 } },
            {
              "@type": "Product",
              sku: "778899-33",
              name: "다우니 섬유유연제 1L 3개",
              offers: [{ price: 12900, availability: "https://schema.org/OutOfStock" }],
            },
          ],
        })}</script>`,
        { status: 200 }
      );
    }
    if (u.includes("/v1/deeplink")) {
      return new Response(JSON.stringify({ rCode: "0", data: [{ shortenUrl: "https://link.coupang.com/a/graphOk" }] }), { status: 200 });
    }
    throw new Error(`Unexpected fetch: ${u}`);
  };
  try {
    const diag = await diagnoseCoupangUrl(env, "https://www.coupang.com/vp/products/778899?itemId=33&vendorItemId=44", globalThis.fetch);
    assert.ok(diag.text.includes("다우니 섬유유연제 1L 3개"));
    assert.ok(diag.text.includes("12,900원"));
    assert.ok(diag.text.includes("품절 또는 판매 종료"));
  } finally {
    globalThis.fetch = origFetch;
  }

  // 4) runScheduledDispatch가 readSourceFunnelSummary에 nowDate를 전달해 4시간 초과 KR 워치독 경보를 발송하는지 검증
  const synthNow = new Date("2025-05-10T05:00:00.000Z"); // 14:00 KST (비야간)
  const dbWd = createMockD1();
  dbWd.store.channel_meta.set(
    "source_funnel_2025-05-10",
    JSON.stringify({
      date: "2025-05-10",
      runs: 1,
      sources: {},
      runners: { kr: { runs: 1, updated_at: "2025-05-10T00:00:00.000Z" } },
      updated_at: "2025-05-10T00:00:00.000Z",
    })
  );
  const wdAlerts = [];
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.includes("/actions/workflows/")) return new Response(null, { status: 204 });
    if (u.startsWith("https://api.telegram.org/")) {
      wdAlerts.push(init.body ? JSON.parse(init.body) : {});
      return new Response(JSON.stringify({ ok: true, result: { message_id: 1 } }), { status: 200 });
    }
    throw new Error(`Unexpected fetch: ${u}`);
  };
  try {
    await runScheduledDispatch(
      { DB: dbWd, GH_DISPATCH_TOKEN: "gh-tok", TELEGRAM_BOT_TOKEN: "bot-tok", TELEGRAM_ADMIN_CHAT_ID: "999001" },
      synthNow
    );
    assert.ok(wdAlerts.some((m) => String(m.text || "").includes("KR Runner")));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("요약 고정글 정합성: 배송조건·3주 평균 기준·식품 카테고리(다이제) 복원 및 해시 반영", async () => {
  const db = createMockD1();
  const nowIso = new Date().toISOString();
  db.store.posted_messages.push(
    {
      message_id: 693,
      chat_id: "@HOTpang911",
      all_closed: 0,
      posted_at: nowIso,
      caption: "🚨 <b>[57%↓ 반값 할인] 스프라이트 제로 11,990원</b>\n\n<b>1️⃣ <a href=\"https://link.coupang.com/a/jfwNigrpUi\">스프라이트 제로 사이다, 250ml, 30개</a></b>\n   💥<b>57%↓</b> <s>28,300원</s> → <b>11,990원</b> · 개당 400원 · 로켓와우 무료배송",
      items_json: JSON.stringify([
        {
          deal_id: "arca_191347876",
          product_id: "9391860017",
          source: "arca",
          clean_title: "스프라이트 제로 사이다, 250ml, 30개",
          short_title: "스프라이트 제로 사이다",
          deeplink: "https://link.coupang.com/a/jfwNigrpUi",
          sale_price: 11990,
          discount_rate: 57,
          category: "food",
          shipping_label: "로켓와우 무료배송",
          closed: false,
        },
      ]),
    },
    {
      message_id: 704,
      chat_id: "@HOTpang911",
      all_closed: 0,
      posted_at: nowIso,
      caption: "🚨 <b>[59%↓ 반값 할인] 닥터유 다이제 오리지널 4,590원</b>\n\n<b>1️⃣ <a href=\"https://link.coupang.com/a/jgErfwNzCm\">닥터유 다이제 오리지널, 351g, 2개</a></b>\n   💥<b>59%↓</b> <s>11,740원</s> → <b>4,590원</b> · 개당 2,295원 · 로켓와우 무료배송",
      items_json: JSON.stringify([
        {
          deal_id: "arca_191429969",
          product_id: "24081123",
          source: "arca",
          clean_title: "닥터유 다이제 오리지널, 351g, 2개",
          short_title: "닥터유 다이제 오리지널",
          deeplink: "https://link.coupang.com/a/jgErfwNzCm",
          sale_price: 4590,
          discount_rate: 59,
          category: "general",
          broad_field: "general",
          shipping_label: "",
          closed: false,
        },
      ]),
    },
    {
      message_id: 692,
      chat_id: "@HOTpang911",
      all_closed: 0,
      posted_at: nowIso,
      caption: "📉 <b>[3주 평균보다 48% 저렴] 후버 착즙 오렌지주스 4,280원</b>\n\n<b>1️⃣ <a href=\"https://link.coupang.com/a/je4ThO1PYi\">후버 착즙 오렌지주스, 1L, 2개</a></b>\n   ⚡<b>48%↓</b> 3주 평균 <s>8,370원</s> → <b>4,280원</b> · 개당 2,140원 · 와우 무료배송",
      items_json: JSON.stringify([
        {
          deal_id: "jirum_42072565",
          product_id: "9257694089",
          source: "jirum",
          clean_title: "후버 착즙 오렌지주스, 1L, 2개",
          short_title: "후버 착즙 오렌지주스",
          deeplink: "https://link.coupang.com/a/je4ThO1PYi",
          sale_price: 4280,
          discount_rate: 48,
          category: "food",
          shipping_label: "와우 무료배송",
          closed: false,
        },
      ]),
    }
  );

  const env = { DB: db, TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911", TELEGRAM_BOT_USERNAME: "coupang_deal_hub_bot" };
  const deals = await queryActiveChannelDeals(env, { hours: 36, limit: 30 });
  const digest = deals.find((d) => d.product_id === "24081123");
  const hoover = deals.find((d) => d.product_id === "9257694089");
  assert.equal(digest.category, "food");
  assert.equal(digest.shipping_label, "로켓와우 무료배송");
  assert.equal(hoover.comparison_label, "3주 평균");

  const boardV4 = buildLiveBoardPayload(deals, env, new Date("2026-12-07T00:00:00Z"), { useV4: true });
  assert.ok(boardV4.text.includes("<b>🥫 식품·음료</b>"));
  assert.ok(!boardV4.text.includes("<b>📦 기타</b>"));
  // v4: 규격(250ml 30개, 351g 2개, 1L 2개) 보존 + 실측 시세 없는 50%+ 표기정가 할인율 숨김
  assert.ok(boardV4.text.includes("스프라이트 제로 사이다 250ml 30개</a> · <b>11,990원</b> · 로켓와우 무료배송"));
  assert.ok(boardV4.text.includes("닥터유 다이제 오리지널 351g 2개</a> · <b>4,590원</b> · 로켓와우 무료배송"));
  assert.ok(boardV4.text.includes("후버 착즙 오렌지주스 1L 2개</a> · <b>3주 평균 대비 48%↓ 4,280원</b> · 와우 무료배송"));

  const boardLegacy = buildLiveBoardPayload(deals, env, new Date("2026-12-07T00:00:00Z"), { useV4: false });
  assert.ok(boardLegacy.text.includes("스프라이트 제로 사이다</a> · <b>11,990원</b> · 로켓와우 무료배송"));
  const board = boardV4;

  const mutatedDeals = deals.map((d) => (d.product_id === "9391860017" ? { ...d, shipping_label: "무료배송" } : d));
  const mutatedBoard = buildLiveBoardPayload(mutatedDeals, env, new Date("2026-12-07T00:00:00Z"));
  assert.notEqual(board.hash, mutatedBoard.hash);
});

test("가격 원복 상품 모음판 제외 및 과장 수식어(역대가) 제목 정리 검증", async () => {
  const db = createMockD1();
  const nowIso = new Date().toISOString();
  db.store.posted_messages.push({
    message_id: 727,
    chat_id: "@HOTpang911",
    all_closed: 0,
    posted_at: nowIso,
    caption: "",
    items_json: JSON.stringify([
      {
        deal_id: "dt_reverted_714",
        product_id: "9052582961",
        source: "direct_tracker",
        clean_title: "오뚜기 흰밥",
        orig_price: 11930,
        sale_price: 9000,
        quoted_price: 12000,
        discount_rate: 24,
        category: "food",
        deeplink: "https://link.coupang.com/a/revertedRice",
        closed: false,
      },
      {
        deal_id: "dt_still_disc",
        product_id: "9052582962",
        source: "direct_tracker",
        clean_title: "코멧 생수",
        orig_price: 11930,
        sale_price: 9000,
        quoted_price: 9500,
        discount_rate: 24,
        category: "food",
        deeplink: "https://link.coupang.com/a/stillWater",
        closed: false,
      },
      {
        deal_id: "arca_191493794",
        product_id: "9794228951",
        source: "arca",
        clean_title: "역대가 빅파이 거제유자",
        orig_price: 4480,
        sale_price: 3480,
        discount_rate: 22,
        category: "food",
        deeplink: "https://link.coupang.com/a/jhVZSO0OxU",
        closed: false,
      },
      {
        deal_id: "arca_191493795",
        product_id: "9794228952",
        source: "arca",
        clean_title: "역대가? 숲에서자란 화고 선물세트",
        orig_price: 59070,
        sale_price: 24750,
        discount_rate: 58,
        category: "food",
        deeplink: "https://link.coupang.com/a/jhVZSO0OxV",
        closed: false,
      },
    ]),
  });

  const env = { DB: db, TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911" };
  const active = await queryActiveChannelDeals(env, { hours: 36, limit: 30 });
  assert.equal(active.length, 3);
  assert.equal(active.some((d) => d.product_id === "9052582961"), false);
  const discItem = active.find((d) => d.product_id === "9052582962");
  assert.ok(discItem);
  const bigpie = active.find((d) => d.product_id === "9794228951");
  assert.equal(bigpie?.title, "빅파이 거제유자");
  const hwago = active.find((d) => d.product_id === "9794228952");
  assert.equal(hwago?.title, "숲에서자란 화고 선물세트");
});

test("Admin-only 잘 나가는 품목(/top·🔥 인기 품목·/report 요약) 및 /api/category-digests 인증이 정확히 동작한다", async () => {
  const db = createMockD1();
  db.store.channel_meta.set("member_count", "117");
  db.store.links.push(
    { product_id: "6538464784", source: "jirum", title: "닌텐도 스위치 OLED 본체", sale_price: 490000 },
    { product_id: "8150927625", source: "ruliweb", title: "파워에이드 스칼렛 스톰 20개", sale_price: 13480 },
    { product_id: "9365274935", source: "ruliweb", title: "크라운산도 딸기크림치즈", sale_price: 7360 }
  );

  const sampleOrders = [
    { date: "20261205", orderId: 1001, ctag: "6538464784", productId: "5872656862", productName: "삼립 통밀식빵", categoryName: "로켓프레시", quantity: 6, gmv: 18900, commission: 567 },
    { date: "20261206", orderId: 1002, ctag: "8150927625", productId: "9052582961", productName: "오뚜기밥 24개", categoryName: "식품", quantity: 1, gmv: 22790, commission: 684 },
    { date: "20261206", orderId: 1003, ctag: "8150927625", productId: "8150927625", productName: "파워에이드 스칼렛 스톰", categoryName: "식품", quantity: 1, gmv: 13480, commission: 405 },
    { date: "20261202", orderId: 1000, ctag: "7337466404", productId: "7268061877", productName: "현대농산 국산 찹쌀", categoryName: "식품", quantity: 1, gmv: 13900, commission: 417 },
  ];
  const sampleClicks = [
    { date: "20261205", ctag: "6538464784", click: 6 },
    { date: "20261206", ctag: "9365274935", click: 5 },
    { date: "20261202", ctag: "7337466404", click: 4 },
    { date: "20261206", ctag: "8150927625", click: 2 },
  ];
  const ctagMap = {
    "6538464784": { source: "jirum", title: "닌텐도 스위치 OLED 본체" },
    "8150927625": { source: "ruliweb", title: "파워에이드 스칼렛 스톰 20개" },
    "9365274935": { source: "ruliweb", title: "크라운산도 딸기크림치즈" },
  };
  const sum = summarizeTopItems(sampleOrders, sampleClicks, ctagMap);
  assert.equal(sum.total.clicks, 17);
  assert.equal(sum.total.orders, 4);
  assert.equal(sum.total.gmv, 69070);
  assert.equal(sum.total.direct_gmv, 13480);
  assert.equal(sum.total.basket_gmv, 55590);
  assert.equal(sum.by_category[0].category, "식품");
  assert.equal(sum.by_bought_product[0].product_name, "오뚜기밥 24개");
  assert.equal(sum.by_trigger_deal[0].ctag, "8150927625");
  assert.equal(sum.by_clicks[0].ctag, "6538464784");
  const extClickEntry = sum.by_clicks.find((x) => x.ctag === "7337466404");
  assert.equal(extClickEntry?.title, "외부 링크 #7337466404");
  assert.equal(sum.top_clicked_no_sale[0].ctag, "9365274935");
  const rendered = formatTopItemsDashboardTelegram(sum, { days: 7 });
  assert.match(rendered, /품목별 매출·클릭 분석 · 최근 7일/);
  assert.match(rendered, /실제 많이 팔린 상품 TOP 5 \(매출 기준\)/);
  assert.match(rendered, /많이 클릭한 핫딜 TOP 5 \(클릭 기준\)/);
  assert.match(rendered, /클릭 유입으로 매출 난 링크 TOP 5/);
  assert.match(rendered, /클릭만 있고 구매 없는 상품 TOP 3/);
  assert.ok(
    rendered.indexOf("실제 많이 팔린 상품 TOP 5 (매출 기준)") < rendered.indexOf("많이 클릭한 핫딜 TOP 5 (클릭 기준)")
  );
  assert.match(rendered, /크라운산도/);

  const tgCalls = [];
  const coupangCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, opts = {}) => {
    const u = String(url);
    const body = opts.body ? JSON.parse(opts.body) : {};
    if (u.includes("api-gateway.coupang.com")) {
      coupangCalls.push(u);
      if (u.includes("/reports/commission")) {
        return new Response(
          JSON.stringify({ rCode: "0", data: [{ date: "20261206", subId: "", click: 8, order: 2, cancel: 0, gmv: 36270, commission: 1089 }] }),
          { status: 200 }
        );
      }
      if (u.includes("/reports/orders")) {
        return new Response(JSON.stringify({ rCode: "0", data: sampleOrders }), { status: 200 });
      }
      if (u.includes("/reports/clicks")) {
        return new Response(JSON.stringify({ rCode: "0", data: sampleClicks }), { status: 200 });
      }
    }
    tgCalls.push({ u, body });
    return new Response(JSON.stringify({ ok: true, result: { message_id: 950 } }), { status: 200 });
  };

  try {
    const env = {
      DB: db,
      TELEGRAM_BOT_TOKEN: "bot-tok",
      TELEGRAM_ADMIN_CHAT_ID: "999001",
      TELEGRAM_WEBHOOK_SECRET: "sec",
      CLICK_TRACKER_API_KEY: "api-sec",
      COUPANG_ACCESS_KEY: "ak",
      COUPANG_SECRET_KEY: "sk",
    };

    const postWh = (payload) =>
      worker.fetch(
        new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
          method: "POST",
          headers: { "X-Telegram-Bot-Api-Secret-Token": "sec", "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }),
        env
      );

    // 1) Non-admin /top & topitems callback are blocked cleanly (zero Coupang API calls)
    await postWh({ update_id: 801, message: { message_id: 1, chat: { id: 4001, type: "private" }, from: { id: 4001 }, text: "/top" } });
    await postWh({ update_id: 802, callback_query: { id: "cb-noadmin", from: { id: 4001 }, message: { message_id: 2, chat: { id: 4001, type: "private" } }, data: "topitems:open:7" } });
    assert.equal(coupangCalls.length, 0);

    for (const [uid, chatId, type] of [[4001, 4001, "private"], [999001, -123, "group"]]) {
      await postWh({ update_id: 900 + uid, callback_query: { id: "deny-week", from: { id: uid }, message: { message_id: 5, chat: { id: chatId, type } }, data: "menu:weekly" } });
      assert.equal(coupangCalls.length, 0);
    }

    // 2) Admin /top & topitems:30 callback render 7d/30d top items with ZERO workers.dev URLs
    tgCalls.length = 0;
    await postWh({ update_id: 803, message: { message_id: 3, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "/top" } });
    const topEdit7 = tgCalls.find((c) => c.u.endsWith("/editMessageText") && c.body.text?.includes("최근 7일"));
    assert.ok(topEdit7);
    assert.ok(topEdit7.body.text.includes("실제 많이 팔린 상품 TOP 5 (매출 기준)"));
    assert.ok(topEdit7.body.text.includes("오뚜기밥 24개"));
    assert.ok(topEdit7.body.text.includes("많이 클릭한 핫딜 TOP 5 (클릭 기준)"));
    assert.ok(!JSON.stringify(topEdit7.body).includes("workers.dev"));

    tgCalls.length = 0;
    await postWh({
      update_id: 804,
      callback_query: { id: "cb-top30", from: { id: 999001 }, message: { message_id: 950, chat: { id: 999001, type: "private" } }, data: "topitems:30" },
    });
    const topEdit30 = tgCalls.find((c) => c.u.endsWith("/editMessageText") && c.body.text?.includes("최근 30일"));
    assert.ok(topEdit30);
    assert.equal(topEdit30.body.reply_markup.inline_keyboard[0][1].text, "✓ 최근 30일");

    // 기본 리포트에는 주간 자료가 없고 버튼을 눌러야만 별도로 조회한다.
    tgCalls.length = 0;
    await postWh({ update_id: 805, message: { message_id: 5, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "/report" } });
    const base = tgCalls.find((c) => c.u.endsWith("/editMessageText"));
    assert.doesNotMatch(base.body.text, /최근 7일|일별 판매액|주문 출처 판별|실제 잘 팔린 품목/);
    const button = base.body.reply_markup.inline_keyboard[0][0];
    assert.equal(button.text, "📊 최근 7일 보기");
    tgCalls.length = 0;
    await postWh({ update_id: 806, callback_query: { id: "cb-week", from: { id: 999001 }, message: { message_id: 5, chat: { id: 999001, type: "private" } }, data: button.callback_data } });
    const repEdit = tgCalls.find((c) => c.u.endsWith("/editMessageText") && c.body.text?.includes("[최근 7일 실적]"));
    assert.ok(repEdit);
    const txt = repEdit.body.text;
    assert.doesNotMatch(txt, /월 누적|최근 확정일 실적/);
    assert.match(txt, /최근 7일 일별 판매액/);
    assert.ok(txt.includes("실제 잘 팔린 품목 (매출 기준 · 최근 7일)"));
    assert.ok(txt.includes("많이 클릭한 핫딜 (클릭 기준 · 최근 7일)"));
    const idxOrd = txt.indexOf("[최근 7일 주문 품목]");
    const idxSales = txt.indexOf("실제 잘 팔린 품목");
    const idxClicks = txt.indexOf("많이 클릭한 핫딜");
    const idxNote = txt.indexOf("※");
    assert.ok(idxSales > idxOrd);
    assert.ok(idxClicks > idxSales);
    assert.ok(idxNote > idxClicks);
    const salesSection = txt.slice(idxSales, idxClicks);
    const clicksSection = txt.slice(idxClicks, idxNote);
    assert.ok(salesSection.includes("오뚜기밥 24개"));
    assert.ok(!salesSection.includes("닌텐도 스위치 OLED 본체"));
    assert.ok(clicksSection.includes("닌텐도 스위치 OLED 본체"));
    assert.ok(clicksSection.includes("6클릭"));
    assert.ok(clicksSection.includes("간 1"));
    assert.equal(repEdit.body.reply_markup.inline_keyboard[0][0].callback_data, "topitems:open:7");

    // 4) /api/category-digests/claim & /ack require authorization
    const unauthClaim = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/category-digests/claim", { method: "POST" }),
      env
    );
    assert.equal(unauthClaim.status, 401);
    const ackRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/category-digests/ack", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify({ chat_id: "u1", row_ids: [], state: "sent" }),
      }),
      env
    );
    assert.equal(ackRes.status, 200);
    assert.equal((await ackRes.json()).ok, false);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("POST /api/alerts/category-enqueue 즉시 DM 분리 엔드포인트를 검증한다", async () => {
  const { DatabaseSync } = await import("node:sqlite");
  const { readFileSync } = await import("node:fs");
  const sqlite = new DatabaseSync(":memory:");
  sqlite.exec(readFileSync(new URL("../category_alerts.sql", import.meta.url), "utf8"));
  sqlite.exec("CREATE TABLE posted_messages(message_id INTEGER, posted_at TEXT)");
  const sqlDb = {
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
  sqlite.prepare("INSERT INTO category_subscriptions VALUES ('u_it', 'it', '2026-12-01T00:00:00Z')").run();
  sqlite.prepare("INSERT INTO category_subscriptions VALUES ('u_food', 'food', '2026-12-01T00:00:00Z')").run();

  const env = {
    DB: sqlDb,
    CLICK_TRACKER_API_KEY: "api-sec",
    ADMIN_API_TOKEN: "adm-sec",
    TELEGRAM_BOT_TOKEN: "bot-tok",
    TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
  };
  const tgSent = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    tgSent.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: { message_id: 101 } }), { status: 200 });
  };
  try {
    const unauth = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/alerts/category-enqueue", {
        method: "POST",
        body: JSON.stringify({ category_items: [{ category: "it" }] }),
      }),
      env
    );
    assert.equal(unauth.status, 401);

    const reqBody = {
      category_items: [
        {
          event_key: "deal:arca_it_1",
          category: "it",
          title: "로지텍 키보드",
          deeplink: "https://link.coupang.com/a/it1",
          photo: "https://thumbnail.coupangcdn.com/it1.jpg",
          caption: "IT 특가",
          sale_price: 59000,
          discount_rate: 20,
        },
        {
          event_key: "deal:arca_food_1",
          category: "food",
          title: "삼다수 2L",
          deeplink: "https://link.coupang.com/a/food1",
          photo: "https://thumbnail.coupangcdn.com/food1.jpg",
          caption: "식품 특가",
          sale_price: 12000,
          discount_rate: 25,
        },
      ],
    };
    const okRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/alerts/category-enqueue", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify(reqBody),
      }),
      env
    );
    assert.equal(okRes.status, 200);
    const bodyJson = await okRes.json();
    assert.equal(bodyJson.ok, true);
    assert.equal(bodyJson.enqueued, 2);

    // 비식품(it)은 즉시 sendPhoto 발송(copyMessage 아님), food 전체는 ready 대기
    assert.equal(tgSent.length, 1);
    assert.match(tgSent[0].url, /\/sendPhoto$/);
    assert.equal(tgSent[0].body.chat_id, "u_it");
    assert.equal(sqlite.prepare("SELECT state FROM category_deliveries WHERE chat_id='u_food'").get().state, "ready");
  } finally {
    globalThis.fetch = origFetch;
    sqlite.close();
  }
});

test("POST/GET /api/channel/status waiting_items 직렬화·링크 정화·날짜 롤오버 초기화 및 /status 대기 상품 목록 렌더링", async () => {
  const { DatabaseSync } = await import("node:sqlite");
  const sqlite = new DatabaseSync(":memory:");
  sqlite.exec(`
    CREATE TABLE channel_meta (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
    CREATE TABLE bot_sessions (chat_id TEXT PRIMARY KEY, state_json TEXT, updated_at TEXT);
    CREATE TABLE posted_messages (
      message_id INTEGER,
      chat_id TEXT,
      all_closed INTEGER,
      posted_at TEXT,
      items_json TEXT
    );
  `);
  const wrapDb = {
    prepare: (sql) => ({
      bind: (...params) => ({
        first: () => sqlite.prepare(sql).get(...params) || null,
        all: () => ({ results: sqlite.prepare(sql).all(...params) }),
        run: () => ({ meta: sqlite.prepare(sql).run(...params) }),
      }),
      first: () => sqlite.prepare(sql).get() || null,
      all: () => ({ results: sqlite.prepare(sql).all() }),
      run: () => ({ meta: sqlite.prepare(sql).run() }),
    }),
  };

  const tgCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, opts = {}) => {
    const body = opts.body ? JSON.parse(opts.body) : {};
    tgCalls.push({ url: String(url), body });
    return new Response(JSON.stringify({ ok: true, result: { message_id: 901 } }), { status: 200 });
  };

  try {
    const kstToday = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10).replaceAll("-", "");
    const env = {
      DB: wrapDb,
      CLICK_TRACKER_API_KEY: "api-sec",
      TELEGRAM_BOT_TOKEN: "123:test",
      TELEGRAM_ADMIN_CHAT_ID: "999001",
      TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
      TELEGRAM_WEBHOOK_SECRET: "wh-sec",
    };

    const postRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/channel/status", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify({
          date: kstToday,
          community_sent: 3,
          goldbox_sent: 0,
          waiting: 3,
          waiting_items: [
            {
              title: "리솔라 멸균 우유 1L 12개",
              bucket: "food",
              sale_price: 13600,
              orig_price: 30601,
              discount_rate: 55,
              shipping_label: "로켓와우 무료배송",
              source: "arca",
              is_30d_low: true,
              chart_days: 14,
              queued_at: 1796900200,
              url: "https://link.coupang.com/a/milk1",
            },
            {
              title: "위험 URL 세탁세제",
              bucket: "living",
              sale_price: 12000,
              discount_rate: 25,
              source: "dealbago",
              url: "https://hotpang-click.example.workers.dev/r/unsafe",
            },
            {
              title: "로지텍 게이밍 마우스",
              bucket: "it",
              sale_price: 39000,
              discount_rate: 32,
              source: "ppomppu",
              url: "https://link.coupang.com/re/AFFSDP?pageKey=555",
            },
          ],
        }),
      }),
      env
    );
    assert.equal(postRes.status, 200);
    const postJson = await postRes.json();
    assert.equal(postJson.status.waiting_items.length, 3);
    assert.equal(postJson.status.waiting_items[0].url, "https://link.coupang.com/a/milk1");
    assert.equal(postJson.status.waiting_items[1].url, "");

    const getRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/channel/status", {
        headers: { Authorization: "Bearer api-sec" },
      }),
      env
    );
    assert.equal(getRes.status, 200);
    const getJson = await getRes.json();
    assert.equal(getJson.status.waiting_items.length, 3);
    assert.equal(getJson.status.waiting_items[2].bucket, "it");

    // Admin /status webhook renders grouped waiting list with safe affiliate links only
    await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
        body: JSON.stringify({
          update_id: 777,
          message: { message_id: 10, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "/status" },
        }),
      }),
      env
    );
    const msg = tgCalls.find((c) => c.url.endsWith("/sendMessage"))?.body;
    assert.ok(msg);
    assert.match(msg.text, /현재 전단지 대기 상품 3건 \(다음 발송 /);
    assert.match(msg.text, /⏳ <b>발송 대기 상품<\/b>/);
    assert.match(msg.text, /🍽️ 식품 \(1건\)/);
    assert.match(msg.text, /🏠 생활·잡화 \(1건\)/);
    assert.match(msg.text, /💻 IT 단독 \(1건\)/);
    assert.match(msg.text, /🏆 <a href="https:\/\/link\.coupang\.com\/a\/milk1">리솔라 멸균 우유 1L 12개<\/a>/);
    assert.match(msg.text, /55%↓ 13,600원/);
    assert.match(msg.text, /차트 14일/);
    assert.doesNotMatch(msg.text, /workers\.dev\/r\/unsafe/);

    // Day rollover resets waiting_items when today's posted_messages exist
    sqlite.prepare(
      "INSERT INTO posted_messages (message_id, chat_id, all_closed, posted_at, items_json) VALUES (?, ?, 0, ?, ?)"
    ).run(500, "@HOTpang911", new Date().toISOString(), JSON.stringify([{ clean_title: "오늘발행" }]));
    const oldMeta = JSON.parse(sqlite.prepare("SELECT value FROM channel_meta WHERE key = 'flyer_status'").get().value);
    oldMeta.date = "20200101";
    sqlite.prepare("UPDATE channel_meta SET value = ? WHERE key = 'flyer_status'").run(JSON.stringify(oldMeta));
    const rollRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/channel/status", {
        headers: { Authorization: "Bearer api-sec" },
      }),
      env
    );
    const rollJson = await rollRes.json();
    assert.equal(rollJson.status.waiting, 0);
    assert.deepEqual(rollJson.status.waiting_items, []);
  } finally {
    globalThis.fetch = origFetch;
    sqlite.close();
  }
});

function closureFixture() {
  const sqlite = new DatabaseSync(":memory:");
  sqlite.exec(`
    CREATE TABLE posted_messages(message_id INTEGER PRIMARY KEY, chat_id TEXT, caption TEXT, items_json TEXT,
      inline_kb_json TEXT, all_closed INTEGER, posted_at TEXT, last_checked_at TEXT);
    CREATE TABLE channel_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE post_reactions(message_id INTEGER PRIMARY KEY, chat_id TEXT, total_count INTEGER,
      positive_count INTEGER, negative_count INTEGER, reactions_json TEXT, updated_at TEXT);
  `);
  const now = Date.now();
  const time = t => new Date(now - t * 60_000).toISOString();
  const insert = sqlite.prepare("INSERT INTO posted_messages VALUES (?, '@test', '관리자 원본', ?, '[]', 0, ?, '')");
  const add = (id, items, age) => {
    const withLinks = items.map(item => ({source_url: "https://test.invalid/" + id, ...item}));
    insert.run(id, JSON.stringify(withLinks), time(age));
  };
  const env = {
    CLICK_TRACKER_API_KEY: "test-only",
    DB: {prepare: sql => ({bind: (...params) => ({
      first: () => sqlite.prepare(sql).get(...params),
      all: () => ({results: sqlite.prepare(sql).all(...params)}),
      run: () => sqlite.prepare(sql).run(...params),
    })})},
  };
  const headers = {Authorization: "Bearer test-only"};
  let synced = 0;
  const ctx = {waitUntil: () => {synced++;}};
  const action = (name, body, auth = true) => worker.fetch(new Request("https://test.invalid/api/posts/" + name,
    {headers: auth ? headers : {}, method: "POST", body: JSON.stringify(body)}), env, ctx);
  const active = async suffix => (await (await worker.fetch(new Request(
    "https://test.invalid/api/posts/active?hours=24&min_recheck_min=30&limit=15" + suffix, {headers},
  ), env)).json());
  const claim = (id, scope) => action("check-claim", {message_id: id, scope});
  const release = (id, scope, token, attempted) => action("check-attempt", {
    message_id: id, scope, lease_token: token, attempted,
  });
  return {add, sqlite, action, active, claim, release, countSync: () => synced};
}

test("마감 시도는 같은 글에서도 로컬·원격을 독립 순환하며 운영본 상태와 핀을 보존한다", async () => {
  const f = closureFixture();
  try {
    for (let n = 1; n <= 16; n++) f.add(n, [{source: "dealbago", closed: false}], 60 - n);
    f.add(17, [{source: "jirum", closed: false}], 60);
    f.add(18, [{source: "arca", closed: false}, {source: "dealbago", closed: false}], 61);
    const mids = async scope => (await f.active(scope)).posts.map(p => p.message_id);
    assert.deepEqual(await mids(""), [16, 15, 14, 13, 12, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2]);
    assert.equal((await f.active("&closure_order=remote")).check_protocol, 2);
    assert.deepEqual(await mids("&closure_order=remote"), [18, ...Array.from({length: 14}, (_, i) => i+1)]);
    assert.equal((await f.action("check-claim", {message_id: 18, scope: "remote"}, false)).status, 401);
    const first = await f.claim(18, "remote");
    assert.equal(first.status, 200);
    const remote = (await first.json()).token;
    assert.equal((await f.claim(18, "local")).status, 409);
    const before = f.sqlite.prepare("SELECT * FROM posted_messages WHERE message_id = 18").get();
    assert.equal((await f.release(18, "remote", remote, true)).status, 200);
    assert.deepEqual(f.sqlite.prepare("SELECT * FROM posted_messages WHERE message_id = 18").get(), before);
    assert.equal(f.countSync(), 0);
    assert.deepEqual(await mids("&closure_order=remote"), Array.from({length: 15}, (_, i) => i+1));
    assert.deepEqual((await mids("&closure_order=local")).slice(0, 2), [18, 17]);
    const second = await f.claim(18, "local");
    assert.equal(second.status, 200);
    const local = (await second.json()).token;
    assert.equal((await f.release(18, "remote", local, true)).status, 400);
    await f.release(18, "local", local, false);
    assert.equal(f.sqlite.prepare("SELECT COUNT(*) AS n FROM channel_meta WHERE key = 'post_check_clock:local:18'").get().n, 0);
    assert.equal((await mids("&closure_order=local"))[0], 18);

    const direct = {source: "direct_tracker", product_id: "123", option_key: "pid:123:vid:789",
      deeplink: "https://link.coupang.com/a/test", closed: false};
    f.add(21, [direct], 80);
    f.add(22, [{...direct, price_condition: "wow_coupon"}], 82);
    f.add(23, [{...direct, shipping_fee: 3000}], 84);
    f.add(24, [direct], 86); // no purchase button to refresh
    f.add(25, [{...direct, shipping_fee: "유료배송"}], 88);
    for (const id of [21, 22, 23, 25]) {
      f.sqlite.prepare("UPDATE posted_messages SET inline_kb_json = ? WHERE message_id = ?")
        .run(JSON.stringify([[{url: direct.deeplink}]]), id);
    }
    assert.equal((await mids("&closure_order=remote"))[0], 21);
    assert.equal((await mids("&closure_order=remote&allow_quote=0"))[0], 1);
    assert.ok(!(await mids("&closure_order=remote")).some(id => id >= 22));
  } finally { f.sqlite.close(); }
});

test("마감의 부분·전체 상태가 오래된 다른 실행의 저장으로 되살아나지 않는다", async () => {
  const f = closureFixture();
  try {
    const arca = {source: "arca", deal_id: "a1", source_url: "https://test.invalid/101", closed: false};
    const portable = {source: "direct_tracker", deal_id: "d2", source_url: "https://test.invalid/101", closed: false};
    f.add(101, [arca, portable], 40);
    const local = (await (await f.claim(101, "local")).json()).token;
    assert.equal((await f.claim(101, "remote")).status, 409);
    const stale = {message_id: 101, items: [arca, portable], all_closed: false};
    assert.equal((await f.action("update", stale)).status, 409);
    const after = [{...arca, closed: true}, portable];
    assert.equal((await f.action("update", {...stale, items: after, lease_token: local})).status, 200);
    await f.release(101, "local", local, true);
    assert.equal((await f.action("update", stale)).status, 409);
    assert.deepEqual(JSON.parse(f.sqlite.prepare("SELECT items_json FROM posted_messages WHERE message_id = 101").get().items_json), after);

    const remoteClaim = await f.claim(101, "remote");
    assert.equal(remoteClaim.status, 200);
    const fresh = await remoteClaim.json();
    assert.equal(fresh.post.items[0].closed, true);
    const syncing = f.countSync();
    assert.equal((await f.action("update", {...stale, items: after, lease_token: fresh.token, sync_board: false})).status, 200);
    assert.equal(f.countSync(), syncing);

    const done = [{...arca, closed: true}, {...portable, closed: true}];
    assert.equal((await f.action("update", {...stale, items: done, lease_token: fresh.token, all_closed: true})).status, 200);
    await f.release(101, "remote", fresh.token, true);
    assert.equal(f.sqlite.prepare("SELECT COUNT(*) AS n FROM channel_meta WHERE key = 'post_check_clock:remote:101'").get().n, 0);
    assert.equal((await f.action("update", stale)).status, 409);
    assert.equal(f.sqlite.prepare("SELECT all_closed FROM posted_messages WHERE message_id = 101").get().all_closed, 1);
    const closedBefore = f.sqlite.prepare("SELECT * FROM posted_messages WHERE message_id = 101").get();
    const syncBefore = f.countSync();
    assert.equal((await f.action("update", {message_id: 101})).status, 409);
    assert.deepEqual(f.sqlite.prepare("SELECT * FROM posted_messages WHERE message_id = 101").get(), closedBefore);
    assert.equal(f.countSync(), syncBefore);
    assert.equal((await f.claim(101, "local")).status, 409);
  } finally { f.sqlite.close(); }
});

test("로켓프레시 최소주문 배송 조건이 링크·대기현황·고정글에서 잘리지 않고 복원된다", async () => {
  const { DatabaseSync } = await import("node:sqlite");
  const { buildLiveBoardPayload, queryActiveChannelDeals } = await import("../src/live_deals.js");
  const sqlite = new DatabaseSync(":memory:");
  try {
    sqlite.exec(`
      CREATE TABLE links (
        code TEXT PRIMARY KEY,
        target_url TEXT NOT NULL,
        deal_id TEXT DEFAULT '',
        product_id TEXT DEFAULT '',
        source TEXT DEFAULT '',
        track TEXT DEFAULT 'A',
        title TEXT DEFAULT '',
        sale_price INTEGER DEFAULT 0,
        discount_rate INTEGER DEFAULT 0,
        unit_info TEXT DEFAULT '',
        shipping_label TEXT DEFAULT '',
        option_key TEXT DEFAULT '',
        created_at TEXT NOT NULL
      );
      CREATE TABLE channel_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
      CREATE TABLE posted_messages (
        message_id INTEGER PRIMARY KEY,
        chat_id TEXT NOT NULL,
        caption TEXT NOT NULL DEFAULT '',
        items_json TEXT NOT NULL DEFAULT '[]',
        inline_kb_json TEXT NOT NULL DEFAULT '[]',
        all_closed INTEGER NOT NULL DEFAULT 0,
        posted_at TEXT NOT NULL,
        last_checked_at TEXT DEFAULT ''
      );
    `);
    const d1 = {
      prepare(sql) {
        const exec = (params) => ({
          bind: (...args) => exec(args),
          first: async () => sqlite.prepare(sql).get(...params) ?? null,
          all: async () => ({ results: sqlite.prepare(sql).all(...params) }),
          run: async () => {
            const r = sqlite.prepare(sql).run(...params);
            return { meta: { changes: Number(r.changes || 0) } };
          },
        });
        return exec([]);
      },
    };
    const env = { DB: d1, CLICK_TRACKER_API_KEY: "api-sec", TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911" };
    const rfMinLbl = "로켓프레시 · 와우 15,000원 이상 무료배송";
    const rfFreeLbl = "로켓프레시 · 와우 무료배송";

    const linkRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/links", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify({
          target_url: "https://link.coupang.com/a/jCc73Rp3iC",
          deal_id: "arca_931",
          product_id: "7319954910",
          source: "arca",
          title: "로켓프레시)필라델피아 크림치즈 24개",
          sale_price: 9970,
          discount_rate: 35,
          shipping_label: rfMinLbl,
        }),
      }),
      env
    );
    assert.equal(linkRes.status, 200);
    const savedLink = sqlite.prepare("SELECT shipping_label FROM links WHERE deal_id = 'arca_931'").get();
    assert.equal(savedLink.shipping_label, rfMinLbl);

    const statusRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/channel/status", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify({
          date: "20261220",
          community_sent: 1,
          goldbox_sent: 0,
          waiting: 1,
          waiting_items: [{
            title: "로켓프레시)필라델피아 크림치즈 24개",
            bucket: "food",
            sale_price: 9970,
            discount_rate: 35,
            shipping_label: rfMinLbl,
            url: "https://link.coupang.com/a/jCc73Rp3iC",
          }],
        }),
      }),
      env
    );
    assert.equal(statusRes.status, 200);
    const statusJson = await statusRes.json();
    assert.equal(statusJson.status.waiting_items[0].shipping_label, rfMinLbl);

    const nowIso = new Date().toISOString();
    sqlite.prepare(
      "INSERT INTO posted_messages (message_id, chat_id, caption, items_json, inline_kb_json, all_closed, posted_at) VALUES (?, ?, ?, ?, ?, 0, ?)"
    ).run(
      931,
      "@HOTpang911",
      `🔥 <b>필라델피아</b>\n   <b>35%↓</b> 3주 평균 <s>15,520원</s> → <b>9,970원</b> · ${rfMinLbl}`,
      JSON.stringify([{
        deal_id: "arca_931",
        product_id: "7319954910",
        clean_title: "로켓프레시)필라델피아 크림치즈 24개",
        short_title: "필라델피아 크림치즈",
        sale_price: 9970,
        orig_price: 15520,
        discount_rate: 35,
        comparison_label: "3주 평균",
        category: "food",
        deeplink: "https://link.coupang.com/a/jCc73Rp3iC",
        closed: false,
      }]),
      "[]",
      nowIso
    );
    sqlite.prepare(
      "INSERT INTO posted_messages (message_id, chat_id, caption, items_json, inline_kb_json, all_closed, posted_at) VALUES (?, ?, ?, ?, ?, 0, ?)"
    ).run(
      932,
      "@HOTpang911",
      `🔥 <b>생연어</b>\n   <b>30%↓</b> 3주 평균 <s>35,000원</s> → <b>24,500원</b> · ${rfFreeLbl}`,
      JSON.stringify([{
        deal_id: "arca_932",
        product_id: "7319954911",
        clean_title: "로켓프레시 생연어 1kg",
        short_title: "로켓프레시 생연어",
        sale_price: 24500,
        orig_price: 35000,
        discount_rate: 30,
        comparison_label: "3주 평균",
        category: "food",
        deeplink: "https://link.coupang.com/a/salmon1",
        closed: false,
      }]),
      "[]",
      nowIso
    );

    const active = await queryActiveChannelDeals(env, { hours: 36, limit: 10 });
    const board = buildLiveBoardPayload(active, env, new Date());
    assert.ok(board.text.includes(rfMinLbl));
    assert.ok(board.text.includes(rfFreeLbl));
  } finally {
    sqlite.close();
  }
});

test("봇 고도화: categories:preview 세부품목/분야 정확매칭, findRecentMatches 마감제외·중복제거, shopperMenu 맞춤요약, diagnoseCoupangUrl 보정", async () => {
  const sqlite = new DatabaseSync(":memory:");
  try {
    sqlite.exec(`
      CREATE TABLE category_subscriptions(chat_id TEXT, category TEXT, since TEXT, PRIMARY KEY(chat_id, category));
      CREATE TABLE keyword_alerts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, keyword TEXT, keyword_norm TEXT,
        max_price INTEGER, min_discount INTEGER, exclude_terms TEXT, hit_count INTEGER, last_notified_at TEXT, created_at TEXT
      );
      CREATE TABLE alert_prefs(chat_id TEXT PRIMARY KEY, paused INTEGER, quiet_night INTEGER, updated_at TEXT);
      CREATE TABLE bot_sessions(chat_id TEXT PRIMARY KEY, state_json TEXT, updated_at TEXT);
      CREATE TABLE channel_meta(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
      CREATE TABLE posted_messages(
        message_id INTEGER PRIMARY KEY, chat_id TEXT, caption TEXT, items_json TEXT,
        inline_kb_json TEXT, all_closed INTEGER, posted_at TEXT, last_checked_at TEXT
      );
      CREATE TABLE links(
        code TEXT PRIMARY KEY, target_url TEXT, deal_id TEXT, product_id TEXT,
        source TEXT, track TEXT, title TEXT, sale_price INTEGER, discount_rate INTEGER,
        unit_info TEXT, shipping_label TEXT, option_key TEXT, created_at TEXT
      );
    `);
    const db = {
      prepare(sql) {
        const stmt = sqlite.prepare(sql);
        return {
          run: () => { const info = stmt.run(); return Promise.resolve({ meta: { changes: Number(info.changes || 0), last_row_id: Number(info.lastInsertRowid || 0) } }); },
          all: () => Promise.resolve({ results: stmt.all() }),
          first: () => Promise.resolve(stmt.get() || null),
          bind: (...args) => ({
            run: () => { const info = stmt.run(...args); return Promise.resolve({ meta: { changes: Number(info.changes || 0), last_row_id: Number(info.lastInsertRowid || 0) } }); },
            all: () => Promise.resolve({ results: stmt.all(...args) }),
            first: () => Promise.resolve(stmt.get(...args) || null),
          }),
        };
      },
      batch(stmts) { return Promise.all(stmts.map((s) => s.run())); },
    };
    const env = {
      DB: db,
      TELEGRAM_BOT_TOKEN: "bot-tok",
      TELEGRAM_WEBHOOK_SECRET: "wh-sec",
      TELEGRAM_ADMIN_CHAT_ID: "999001",
      TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
      CLICK_TRACKER_API_KEY: "api-sec",
      COUPANG_ACCESS_KEY: "ak",
      COUPANG_SECRET_KEY: "sk",
    };

    const nowIso = new Date().toISOString();
    const olderIso = new Date(Date.now() - 60_000).toISOString();
    const insPost = sqlite.prepare(
      "INSERT INTO posted_messages (message_id, chat_id, caption, items_json, inline_kb_json, all_closed, posted_at, last_checked_at) VALUES (?, ?, ?, ?, '[]', ?, ?, '')"
    );
    const addPost = (mid, item, allClosed = 0, postedAt = nowIso) => {
      insPost.run(mid, "@HOTpang911", item.clean_title, JSON.stringify([item]), allClosed, postedAt);
    };
    addPost(801, { deal_id: "d_p1", product_id: "1001", clean_title: "크리넥스 화장지 24롤", short_title: "크리넥스 24롤", sale_price: 14000, discount_rate: 20, category: "living", deeplink: "https://link.coupang.com/a/p1" });
    addPost(802, { deal_id: "d_p2", product_id: "1002", clean_title: "잘풀리는집 휴지 30롤", short_title: "잘풀리는집 30롤", sale_price: 12000, discount_rate: 40, category: "living", deeplink: "https://link.coupang.com/a/p2" });
    addPost(803, { deal_id: "d_w1", product_id: "1003", clean_title: "캡슐 세제 60입", short_title: "캡슐 세제", sale_price: 15000, discount_rate: 50, category: "living", deeplink: "https://link.coupang.com/a/w1" });
    addPost(804, { deal_id: "d_pet", product_id: "1004", clean_title: "고양이 사료 5kg", short_title: "고양이 사료", sale_price: 25000, discount_rate: 60, category: "pet", deeplink: "https://link.coupang.com/a/pet1" });
    addPost(805, { deal_id: "d_int", product_id: "1005", clean_title: "침대 매트리스 퀸", short_title: "침대 매트리스", sale_price: 199000, discount_rate: 70, category: "interior", deeplink: "https://link.coupang.com/a/int1" });

    // findRecentMatches용 links + 마감된 deal_id
    addPost(806, { deal_id: "arca_closed", product_id: "2000", clean_title: "삼다수 2L 12병 마감", deeplink: "https://link.coupang.com/a/samc", closed: true }, 1);
    const insLink = sqlite.prepare("INSERT INTO links VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)");
    insLink.run("lc1", "https://link.coupang.com/a/samc", "arca_closed", "2000", "arca", "A", "삼다수 2L 12병 마감", 7900, 35, "L당 329원", "와우 무료배송", "pid:2000:vid:1", nowIso);
    insLink.run("ld1", "https://link.coupang.com/a/samold", "arca_dup_old", "1111", "arca", "A", "삼다수 2L 6병 구형", 5200, 20, "L당 433원", "무료배송", "pid:1111:vid:1", olderIso);
    insLink.run("ld2", "https://link.coupang.com/a/samnew", "arca_dup_new", "1111", "arca", "A", "삼다수 2L 6병 신형", 4900, 25, "L당 408원", "와우 무료배송", "pid:1111:vid:1", nowIso);

    sqlite.prepare("INSERT INTO category_subscriptions VALUES (?, ?, ?)").run("u_paper", "living.paper", nowIso);
    sqlite.prepare("INSERT INTO category_subscriptions VALUES (?, ?, ?)").run("u_living", "living", nowIso);

    // 1) findRecentMatches excludes closed deal_id and deduplicates same product_id
    const recRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/alerts/recent?keyword=%EC%82%BC%EB%8B%A4%EC%88%98", {
        headers: { Authorization: "Bearer api-sec" },
      }),
      env
    );
    assert.equal(recRes.status, 200);
    const recJson = await recRes.json();
    assert.equal(recJson.matches.length, 1);
    assert.equal(recJson.matches[0].code, "ld2");
    assert.equal(recJson.matches[0].shipping_label, "와우 무료배송");
    assert.equal(recJson.matches[0].unit_info, "L당 408원");

    const tgCalls = [];
    const origFetch = globalThis.fetch;
    globalThis.fetch = async (url, init = {}) => {
      const u = String(url);
      if (u.startsWith("https://api.telegram.org/")) {
        tgCalls.push({ url: u, body: init.body ? JSON.parse(init.body) : {} });
        return new Response(JSON.stringify({ ok: true, result: { message_id: 500 } }), { status: 200 });
      }
      if (u === "https://link.coupang.com/a/h1") return new Response("", { status: 302, headers: { location: "https://coupa.ng/h2" } });
      if (u === "https://coupa.ng/h2") return new Response("", { status: 302, headers: { location: "https://link.coupang.com/a/h3" } });
      if (u === "https://link.coupang.com/a/h3") return new Response("", { status: 302, headers: { location: "https://www.coupang.com/vp/products/123456?itemId=77&vendorItemId=88" } });
      if (u === "https://www.lowchart.com/123456-77") {
        return new Response(
          `<script type="application/ld+json">${JSON.stringify({
            "@type": "Product",
            sku: "123456-77",
            name: "로켓프레시 우유",
            dateModified: "2020-01-01T00:00:00.000Z",
            offers: { price: 9970 },
            additionalProperty: [{ name: "배송", value: "로켓프레시" }],
          })}</script>`,
          { status: 200 }
        );
      }
      if (u === "https://www.lowchart.com/123456-99") {
        return new Response(
          `<script type="application/ld+json">${JSON.stringify({
            "@type": "Product",
            sku: "123456-99",
            name: "로켓프레시 생연어",
            offers: { price: 24500 },
            additionalProperty: [{ name: "배송", value: "로켓프레시" }],
          })}</script>`,
          { status: 200 }
        );
      }
      if (u.includes("/v1/deeplink")) {
        return new Response(JSON.stringify({ rCode: "0", data: [{ shortenUrl: "https://link.coupang.com/a/diagrf" }] }), { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${u}`);
    };

    const postWh = (payload) =>
      worker.fetch(
        new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
          body: JSON.stringify(payload),
        }),
        env
      );

    try {
      // 2) categories:preview exact matching for sub-topic (living.paper) & parent (living)
      tgCalls.length = 0;
      await postWh({
        update_id: 1001,
        callback_query: { id: "cb-p", from: { id: "u_paper" }, message: { message_id: 10, chat: { id: "u_paper", type: "private" } }, data: "categories:preview" },
      });
      assert.equal(tgCalls.filter((c) => c.url.endsWith("/sendMessage")).length, 0);
      const paperEdit = tgCalls.find((c) => c.url.endsWith("/editMessageText"));
      assert.ok(paperEdit);
      assert.ok(paperEdit.body.text.includes("잘풀리는집 30롤"));
      assert.ok(paperEdit.body.text.includes("크리넥스 24롤"));
      assert.ok(paperEdit.body.text.indexOf("잘풀리는집 30롤") < paperEdit.body.text.indexOf("크리넥스 24롤"));
      assert.ok(!paperEdit.body.text.includes("캡슐 세제"));
      assert.ok(!paperEdit.body.text.includes("고양이 사료"));
      assert.ok(!paperEdit.body.text.includes("침대 매트리스"));
      assert.ok(paperEdit.body.reply_markup.inline_keyboard.flat().some((b) => b.text === "🔄 새로고침"));

      tgCalls.length = 0;
      await postWh({
        update_id: 1002,
        callback_query: { id: "cb-l", from: { id: "u_living" }, message: { message_id: 11, chat: { id: "u_living", type: "private" } }, data: "categories:preview" },
      });
      const livEdit = tgCalls.find((c) => c.url.endsWith("/editMessageText"));
      assert.ok(livEdit);
      assert.ok(livEdit.body.text.includes("캡슐 세제"));
      assert.ok(livEdit.body.text.includes("잘풀리는집 30롤"));
      assert.ok(!livEdit.body.text.includes("고양이 사료"));
      assert.ok(!livEdit.body.text.includes("침대 매트리스"));

      // 3) shopperMenu new vs returning + alertMenu simplified copy
      tgCalls.length = 0;
      await postWh({ update_id: 1003, message: { message_id: 1, chat: { id: "u_new", type: "private" }, from: { id: "u_new" }, text: "/start" } });
      const newMenu = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === "u_new");
      assert.ok(newMenu);
      assert.match(newMenu.body.text, /자주 사는 분야/);
      assert.ok(!newMenu.body.text.includes("목표가 알림"));
      assert.ok(!JSON.stringify(newMenu.body).includes("workers.dev"));

      tgCalls.length = 0;
      await postWh({ update_id: 1004, message: { message_id: 2, chat: { id: "u_paper", type: "private" }, from: { id: "u_paper" }, text: "/start" } });
      const retMenu = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === "u_paper");
      assert.ok(retMenu);
      assert.match(retMenu.body.text, /내 맞춤 알림이 켜져 있어요/);
      assert.match(retMenu.body.text, /생활용품 · 휴지·물티슈/);
      assert.ok(!retMenu.body.text.includes("목표가 알림"));
      assert.ok(!JSON.stringify(retMenu.body).includes("workers.dev"));
      assert.ok(retMenu.body.reply_markup.inline_keyboard.flat().some((b) => b.callback_data === "categories:preview_new" && b.text === "📦 내 분야 지금 핫딜 보기"));

      tgCalls.length = 0;
      await postWh({
        update_id: 1005,
        callback_query: { id: "cb-pn", from: { id: "u_paper" }, message: { message_id: 12, chat: { id: "u_paper", type: "private" } }, data: "categories:preview_new" },
      });
      const prevNewSend = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === "u_paper");
      assert.ok(prevNewSend);
      assert.ok(prevNewSend.body.text.includes("잘풀리는집 30롤"));

      tgCalls.length = 0;
      await postWh({ update_id: 1006, message: { message_id: 3, chat: { id: "u_new", type: "private" }, from: { id: "u_new" }, text: "/alert" } });
      const alertMsg = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === "u_new");
      assert.ok(alertMsg);
      assert.ok(!alertMsg.body.text.includes("삼다수 9천원 이하"));
      assert.ok(alertMsg.body.text.includes("원하는 키워드를 채팅으로 바로 입력하세요"));

      // 4) extractCoupangUrlFromText, 3-hop redirect, Rocket Fresh shipping & stale dateModified
      assert.equal(extractCoupangUrlFromText("이거 어때요? https://link.coupang.com/a/abc123!"), "https://link.coupang.com/a/abc123");
      assert.equal(extractCoupangUrlFromText("확인(https://link.coupang.com/a/abc123)."), "https://link.coupang.com/a/abc123");
      const resolved = await resolveCoupangProductIds("https://link.coupang.com/a/h1", globalThis.fetch);
      assert.equal(resolved.pid, "123456");
      assert.equal(resolved.iid, "77");
      assert.equal(resolved.vid, "88");

      const diagUnder = await diagnoseCoupangUrl(env, "https://link.coupang.com/a/h1!", globalThis.fetch);
      assert.ok(diagUnder.text.includes("로켓프레시 · 와우 15,000원 이상 무료배송"));
      assert.ok(diagUnder.text.includes("시세 관측 기준: 1/1 (변동 가능)"));
      const diagOver = await diagnoseCoupangUrl(env, "https://www.coupang.com/vp/products/123456?itemId=99", globalThis.fetch);
      assert.ok(diagOver.text.includes("로켓프레시 · 와우 무료배송"));
      assert.ok(!diagOver.text.includes("시세 관측 기준:"));
    } finally {
      globalThis.fetch = origFetch;
    }
  } finally {
    sqlite.close();
  }
});

test("D1 통합 검색 예산(직전 60분 9회·캐시·429 차단·Fail-Closed), 모음판 v4 정제·가격불일치 제외, 식료품 DM 할인율 통제", async () => {
  const { acquireSearchBudget, completeSearchBudget, readSearchBudgetStatus, SEARCH_BUDGET_HARD_CAP } =
    await import("../src/search_budget.js");
  const { buildFoodDigestMessage } = await import("../src/category_alerts.js");
  const { searchProducts } = await import("../src/coupang_api.js");
  const sqlite = new DatabaseSync(":memory:");
  try {
    sqlite.exec(`
      CREATE TABLE channel_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
      CREATE TABLE search_api_ledger (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts_ms INTEGER NOT NULL, caller TEXT NOT NULL, purpose TEXT NOT NULL,
        runner TEXT NOT NULL, keyword_hash TEXT DEFAULT '', http_status INTEGER DEFAULT 0
      );
      CREATE TABLE search_api_cache (
        cache_key TEXT PRIMARY KEY, response_json TEXT NOT NULL,
        expires_at_ms INTEGER NOT NULL, created_at_ms INTEGER NOT NULL
      );
      CREATE TABLE posted_messages (
        message_id INTEGER PRIMARY KEY, chat_id TEXT NOT NULL, caption TEXT NOT NULL,
        items_json TEXT NOT NULL, inline_kb_json TEXT NOT NULL, all_closed INTEGER DEFAULT 0,
        posted_at TEXT NOT NULL, last_checked_at TEXT DEFAULT ''
      );
      CREATE TABLE links (
        code TEXT PRIMARY KEY, target_url TEXT NOT NULL, deal_id TEXT DEFAULT '',
        product_id TEXT DEFAULT '', source TEXT DEFAULT '', track TEXT DEFAULT 'A',
        title TEXT DEFAULT '', sale_price INTEGER DEFAULT 0, discount_rate INTEGER DEFAULT 0,
        unit_info TEXT DEFAULT '', shipping_label TEXT DEFAULT '', option_key TEXT DEFAULT '',
        created_at TEXT NOT NULL
      );
    `);
    const makeD1 = (db) => ({
      prepare(sql) {
        const stmt = db.prepare(sql);
        const makeExec = (args) => ({
          async first() { return stmt.get(...args) ?? null; },
          async all() { return { results: stmt.all(...args) }; },
          async run() {
            const info = stmt.run(...args);
            return { success: true, meta: { changes: Number(info.changes || 0), last_row_id: Number(info.lastInsertRowid || 0) } };
          },
        });
        return { ...makeExec([]), bind(...args) { return makeExec(args); } };
      },
      async batch(stmts) {
        const out = [];
        for (const s of stmts) out.push(await s.run());
        return out;
      },
    });
    const env = { DB: makeD1(sqlite), COUPANG_ACCESS_KEY: "ak", COUPANG_SECRET_KEY: "sk", TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911" };
    const t0 = Date.UTC(2026, 11, 21, 8, 0, 0);

    // 1) 캐시 히트는 0차감, 미스는 원자적 차감
    const a1 = await acquireSearchBudget(env, { caller: "jirum:milk", purpose: "discovery", runner: "pc", keyword: "연세우유 900ml", limit: 10, nowMs: t0 });
    assert.equal(a1.allowed, true);
    assert.equal(a1.cached, false);
    assert.equal(a1.used_60m, 1);
    const sampleRes = { rCode: "0", data: { productData: [{ productId: 1, productPrice: 2200 }] } };
    await completeSearchBudget(env, { ledgerId: a1.ledger_id, keyword: "연세우유 900ml", limit: 10, httpStatus: 200, responseData: sampleRes, nowMs: t0 });

    const a1Cached = await acquireSearchBudget(env, { caller: "worker_bot", purpose: "verify", runner: "worker", keyword: "  연세우유   900ml ", limit: 10, nowMs: t0 + 60_000 });
    assert.equal(a1Cached.allowed, true);
    assert.equal(a1Cached.cached, true);
    assert.deepEqual(a1Cached.response, sampleRes);

    // 2) direct_tracker 상한(3회, used_60m < 7) 및 보조 이미지 검색 차단(used >= 5)
    const dt1 = await acquireSearchBudget(env, { caller: "dt:1", purpose: "direct_tracker", runner: "cloud", keyword: "kw2", limit: 10, nowMs: t0 + 2000 });
    assert.equal(dt1.allowed, true);
    const dt2 = await acquireSearchBudget(env, { caller: "dt:2", purpose: "direct_tracker", runner: "cloud", keyword: "kw2b", limit: 10, nowMs: t0 + 2200 });
    assert.equal(dt2.allowed, true);
    const dt3 = await acquireSearchBudget(env, { caller: "dt:3", purpose: "direct_tracker", runner: "cloud", keyword: "kw2c", limit: 10, nowMs: t0 + 2400 });
    assert.equal(dt3.allowed, true);
    const dtBlocked = await acquireSearchBudget(env, { caller: "dt:extra", purpose: "direct_tracker", runner: "cloud", keyword: "dt_over", limit: 10, nowMs: t0 + 3000 });
    assert.equal(dtBlocked.allowed, false);
    assert.equal(dtBlocked.reason, "purpose_cap");
    // Now used_60m = 4 (1 discovery + 3 direct_tracker)
    const d2 = await acquireSearchBudget(env, { caller: "d:2", purpose: "discovery", runner: "pc", keyword: "kw3", limit: 10, nowMs: t0 + 4000 });
    assert.equal(d2.allowed, true);
    const imgBlocked = await acquireSearchBudget(env, { caller: "image", purpose: "image", runner: "cloud", keyword: "imgkw", limit: 10, nowMs: t0 + 5000 });
    assert.equal(imgBlocked.allowed, false);
    assert.equal(imgBlocked.reason, "purpose_cap");

    // 3) 총 9회 하드캡 초과 차단 (1 discovery + 3 dt + 1 discovery + 4 verify = 9회)
    const d3 = await acquireSearchBudget(env, { caller: "d:3", purpose: "discovery", runner: "pc", keyword: "kw4", limit: 10, nowMs: t0 + 6000 });
    assert.equal(d3.allowed, true);
    const d4 = await acquireSearchBudget(env, { caller: "d:4", purpose: "discovery", runner: "pc", keyword: "kw5", limit: 10, nowMs: t0 + 7000 });
    assert.equal(d4.allowed, true);
    const discBlocked = await acquireSearchBudget(env, { caller: "d:extra", purpose: "discovery", runner: "pc", keyword: "disc_over", limit: 10, nowMs: t0 + 8000 });
    assert.equal(discBlocked.allowed, false);
    assert.equal(discBlocked.reason, "purpose_cap");
    for (let i = 8; i <= 9; i += 1) {
      const r = await acquireSearchBudget(env, { caller: `v:${i}`, purpose: "verify", runner: "pc", keyword: `kw${i}`, limit: 10, nowMs: t0 + i * 1000 });
      assert.equal(r.allowed, true, `verify slot ${i} should pass`);
    }
    const capBlocked = await acquireSearchBudget(env, { caller: "extra", purpose: "verify", runner: "cloud", keyword: "kw_over", limit: 10, nowMs: t0 + 20_000 });
    assert.equal(capBlocked.allowed, false);
    assert.equal(capBlocked.reason, "hourly_cap");
    const stNow = await readSearchBudgetStatus(env, t0 + 20_000);
    assert.equal(stNow.used_60m, 9);

    // 3b) direct_tracker는 used_60m < 7(예: 6회)에서는 허용, >= 7회에서는 purpose_cap 차단 (하드캡 9 유지)
    sqlite.exec("DELETE FROM search_api_ledger");
    for (let i = 1; i <= 4; i += 1) {
      const r = await acquireSearchBudget(env, { caller: `vv:${i}`, purpose: "verify", runner: "pc", keyword: `vkw${i}`, limit: 10, nowMs: t0 + 30_000 + i * 1000 });
      assert.equal(r.allowed, true);
    }
    assert.equal((await acquireSearchBudget(env, { caller: "dd:1", purpose: "discovery", runner: "pc", keyword: "dkw1", limit: 10, nowMs: t0 + 35_000 })).allowed, true);
    const dtAt5 = await acquireSearchBudget(env, { caller: "dt:at5", purpose: "direct_tracker", runner: "cloud", keyword: "dt_at5", limit: 10, nowMs: t0 + 36_000 });
    assert.equal(dtAt5.allowed, true);
    assert.equal(dtAt5.used_60m, 6);
    const dtAt6 = await acquireSearchBudget(env, { caller: "dt:at6", purpose: "direct_tracker", runner: "cloud", keyword: "dt_at6", limit: 10, nowMs: t0 + 36_500 });
    assert.equal(dtAt6.allowed, true);
    assert.equal(dtAt6.used_60m, 7);
    const dtReservedBlocked = await acquireSearchBudget(env, { caller: "dt:at7", purpose: "direct_tracker", runner: "cloud", keyword: "dt_at7", limit: 10, nowMs: t0 + 37_000 });
    assert.equal(dtReservedBlocked.allowed, false);
    assert.equal(dtReservedBlocked.reason, "purpose_cap");
    // Remaining 2 slots (7 -> 9) stay open for verify/discovery up to hard cap 9
    assert.equal((await acquireSearchBudget(env, { caller: "vv:5", purpose: "verify", runner: "pc", keyword: "vkw5", limit: 10, nowMs: t0 + 38_000 })).allowed, true);
    assert.equal((await acquireSearchBudget(env, { caller: "dd:2", purpose: "discovery", runner: "pc", keyword: "dkw2", limit: 10, nowMs: t0 + 39_000 })).allowed, true);
    const dtHardCap = await acquireSearchBudget(env, { caller: "vv:10", purpose: "verify", runner: "pc", keyword: "vkw10", limit: 10, nowMs: t0 + 40_000 });
    assert.equal(dtHardCap.allowed, false);
    assert.equal(dtHardCap.reason, "hourly_cap");

    // 4) 429 발생 시 전역 60분 쿨다운 + searchProducts 숨은 재시도 없음(1회 fetch)
    sqlite.exec("DELETE FROM search_api_ledger");
    const origFetch = globalThis.fetch;
    let fetchCount = 0;
    globalThis.fetch = async () => {
      fetchCount += 1;
      return new Response("too many", { status: 429 });
    };
    try {
      await assert.rejects(() => searchProducts(env, "rate_limit_kw", 10), /429/);
      assert.equal(fetchCount, 1);
      const after429 = await acquireSearchBudget(env, { caller: "after", purpose: "verify", runner: "pc", keyword: "other_kw", limit: 10 });
      assert.equal(after429.allowed, false);
      assert.equal(after429.reason, "cooldown_429");
    } finally {
      globalThis.fetch = origFetch;
    }

    // 5) D1 장애 시 Fail-Closed (무제한 호출 방지)
    const brokenEnv = { DB: { prepare() { throw new Error("d1 down"); } } };
    const failClosed = await acquireSearchBudget(brokenEnv, { caller: "x", purpose: "verify", runner: "pc", keyword: "kw", limit: 10 });
    assert.equal(failClosed.allowed, false);
    assert.equal(failClosed.reason, "d1_error");

    // 6) 모음판 v4 제목 정제·규격 보존·단가 병기·가격불일치 제외
    const nowIso = new Date().toISOString();
    sqlite.prepare("INSERT INTO posted_messages VALUES (?, ?, ?, ?, ?, 0, ?, '')").run(
      950,
      "@HOTpang911",
      "테스트",
      JSON.stringify([
        {
          deal_id: "d_milk", product_id: "111", source: "arca",
          clean_title: "지역별 상이) 연세우유 전용목장 흰우유, 900ml, 2개",
          short_title: "지역별 상이) 연세우유",
          deeplink: "https://link.coupang.com/a/milkOk",
          orig_price: 4842, sale_price: 2200, discount_rate: 54,
          comparison_label: "3주 평균", unit_info: "개당 1,100원", shipping_label: "무료배송",
          closed: false,
        },
        {
          deal_id: "d_mismatch", product_id: "222", source: "dealbago",
          clean_title: "마이디어 냉장고 150L",
          deeplink: "https://link.coupang.com/a/fridgeMm",
          orig_price: 221271, sale_price: 191900, discount_rate: 13,
          price_mismatch: true, price_check_status: "mismatch",
          closed: false,
        },
        {
          deal_id: "d_poca", product_id: "333", source: "arca",
          clean_title: "오리온 포카칩 오리지널 66g 5개",
          deeplink: "https://link.coupang.com/a/pocaFake",
          orig_price: 10350, sale_price: 4890, discount_rate: 52,
          comparison_label: "", unit_info: "개당 978원", shipping_label: "와우 무료배송",
          closed: false,
        },
      ]),
      "[]",
      nowIso
    );
    const active = await queryActiveChannelDeals(env, { hours: 36, limit: 20 });
    assert.equal(active.some((d) => d.product_id === "222"), false);
    const v4 = buildLiveBoardPayload(active, env, new Date("2026-12-21T08:00:00Z"), { useV4: true });
    assert.ok(v4.text.includes("연세우유 전용목장 흰우유 900ml 2개"));
    assert.ok(!v4.text.includes("지역별 상이)"));
    assert.ok(v4.text.includes("개당 1,100원"));
    assert.ok(v4.text.includes("3주 평균 대비 54%↓ 2,200원"));
    assert.ok(!v4.text.includes("52%↓"));
    assert.ok(v4.text.startsWith("🔥 <b>실시간 진행 핫딜"));
    assert.ok(v4.text.includes("- 클릭시 이동</b>"));
    assert.ok(!v4.text.includes("[광고]"));
    assert.ok(!v4.text.includes("link.coupang.com"));
    assert.ok(v4.text.includes("https://t.me/HOTpang911/"));

    // 7) 식료품 다이제스트 DM: 실측 없는 52% 과장 수치 및 🚨 차단, 실측 55%는 허용
    const digest = buildFoodDigestMessage([
      { title: "포카칩 표기정가", orig_price: 10350, sale_price: 4890, discount_rate: 52, comparison_label: "", deeplink: "https://link.coupang.com/a/f1" },
      { title: "실측 반값 우유", orig_price: 4842, sale_price: 2200, discount_rate: 55, comparison_label: "3주 평균", deeplink: "https://link.coupang.com/a/f2" },
    ]);
    assert.ok(digest.text.includes("표기정가 대비"));
    assert.ok(!digest.text.includes("52%↓"));
    assert.ok(digest.text.includes("🚨<b>3주 평균 55%↓</b>"));
  } finally {
    sqlite.close();
  }
});

test("D1 미연결 시 검색을 차단하고 실제 시세 근거만 인정한다", async () => {
  const { searchProducts } = await import("../src/coupang_api.js");
  const { isMeasuredBasis } = await import("../src/price_basis.js");
  await assert.rejects(searchProducts({}, "테스트"), e => e.blockedReason === "d1_unavailable");
  for (const label of ["", "표기정가", "미확인", "동종 평균단가"]) {
    assert.equal(isMeasuredBasis(label), false);
  }
  for (const label of ["3주 평균", "30일 평균", "30일 중앙값", "30일 관측 중앙값", "이전 관측 중앙값"]) {
    assert.equal(isMeasuredBasis(label), true);
  }
});

test("가격 조건(쿠폰/와우) 표기가 모음판·캡션 복원·봇 미리보기에 일관되게 반영되고 대비 제목을 복원한다", async () => {
  const { formatPriceConditionLabel, parsePriceConditionFromCaption } = await import("../src/price_basis.js");

  assert.equal(formatPriceConditionLabel("coupon"), "쿠폰 적용가");
  assert.equal(formatPriceConditionLabel("wow"), "와우전용가");
  assert.equal(formatPriceConditionLabel("wow_coupon"), "와우·쿠폰 적용가");
  assert.equal(formatPriceConditionLabel(""), "");
  assert.equal(parsePriceConditionFromCaption("쿠폰적용가 · 로켓와우 무료배송"), "coupon");
  assert.equal(parsePriceConditionFromCaption("💡 상품 페이지 [쿠폰받기] → 결제창에서 3,570원 확인"), "coupon");
  assert.equal(parsePriceConditionFromCaption("와우·쿠폰가"), "wow_coupon");
  assert.equal(parsePriceConditionFromCaption("와우전용가"), "wow");

  const db = createMockD1();
  const nowIso = new Date().toISOString();
  db.store.posted_messages.push(
    {
      message_id: 953,
      chat_id: "@HOTpang911",
      all_closed: 0,
      posted_at: nowIso,
      caption: "🪙 <b>[3천원대 줍줍] 오뚜기 진라면 순한맛 컵 65g 6개 · 3,570원</b>",
      items_json: JSON.stringify([
        {
          deal_id: "arca_192924826",
          product_id: "2258070",
          source: "arca",
          clean_title: "오뚜기 진라면 순한맛 컵 65g, 6개",
          short_title: "오뚜기 진라면 순한맛 컵",
          deeplink: "https://link.coupang.com/a/jE4CSq48jI",
          orig_price: 6480,
          sale_price: 3570,
          discount_rate: 44,
          comparison_label: "",
          category: "food",
          shipping_label: "로켓와우 무료배송",
          price_condition: "coupon",
          closed: false,
        },
      ]),
    },
    {
      message_id: 954,
      chat_id: "@HOTpang911",
      all_closed: 0,
      posted_at: nowIso,
      caption: "📉 <b>[30일 중앙값 대비 20%↓] 핫팩 13,500원</b>\n💡 상품 페이지 [쿠폰받기] → 결제창에서 13,500원 확인",
      items_json: JSON.stringify([
        {
          deal_id: "direct_hp_954",
          product_id: "9716531366",
          source: "direct_tracker",
          clean_title: "온종일화롯불 핫팩 100g",
          short_title: "온종일화롯불 핫팩",
          deeplink: "https://link.coupang.com/a/jE1JXw8gQC",
          orig_price: 16980,
          sale_price: 13500,
          discount_rate: 20,
          category: "living",
          shipping_label: "와우 무료배송",
          closed: false,
        },
      ]),
    }
  );
  const env = { DB: db, TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911", TELEGRAM_BOT_USERNAME: "coupang_deal_hub_bot", TELEGRAM_BOT_TOKEN: "tok" };
  const deals = await queryActiveChannelDeals(env, { hours: 36, limit: 20 });
  const jin = deals.find((d) => d.product_id === "2258070");
  const hp = deals.find((d) => d.product_id === "9716531366");
  assert.equal(jin.price_condition, "coupon");
  assert.equal(jin.price_condition_label, "쿠폰 적용가");
  assert.equal(hp.price_condition, "coupon");
  assert.equal(hp.comparison_label, "30일 중앙값");

  const boardLegacy = buildLiveBoardPayload(deals, env, new Date("2026-12-21T12:00:00Z"), { useV4: false });
  assert.ok(boardLegacy.text.includes("3,570원</b> · 쿠폰 적용가 · 로켓와우 무료배송"));
  const boardV4 = buildLiveBoardPayload(deals, env, new Date("2026-12-21T12:00:00Z"), { useV4: true });
  assert.ok(boardV4.text.includes("3,570원</b> · 쿠폰 적용가 · 로켓와우 무료배송"));
  assert.ok(boardV4.text.includes("30일 중앙값 대비 20%↓ 13,500원</b> · 쿠폰 적용가 · 와우 무료배송"));

  const wowCouponBoard = buildLiveBoardPayload(
    [{ ...jin, price_condition: "wow_coupon", price_condition_label: "" }],
    env,
    new Date("2026-12-21T12:00:00Z"),
    { useV4: false }
  );
  assert.ok(wowCouponBoard.text.includes("와우·쿠폰 적용가"));
  const wowOnlyBoard = buildLiveBoardPayload(
    [{ ...jin, price_condition: "wow", price_condition_label: "" }],
    env,
    new Date("2026-12-21T12:00:00Z"),
    { useV4: false }
  );
  assert.ok(wowOnlyBoard.text.includes("와우전용가"));

  const mutatedHash = buildLiveBoardPayload(
    deals.map((d) => (d.product_id === "2258070" ? { ...d, price_condition: "", price_condition_label: "" } : d)),
    env,
    new Date("2026-12-21T12:00:00Z"),
    { useV4: false }
  ).hash;
  assert.notEqual(boardLegacy.hash, mutatedHash);

  // categories:preview에도 쿠폰 적용가 표기 확인
  db.store.category_subscriptions = [{ chat_id: "1001", category: "food", since: "" }];
  const whEnv = { ...env, TELEGRAM_WEBHOOK_SECRET: "wh-sec" };
  const sent = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    const body = init?.body ? JSON.parse(init.body) : {};
    sent.push({ url: String(url), body });
    return new Response(JSON.stringify({ ok: true, result: { message_id: 1 } }), { status: 200 });
  };
  try {
    const res = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
        body: JSON.stringify({
          update_id: 95301,
          callback_query: {
            id: "cb1",
            data: "categories:preview",
            from: { id: 1001 },
            message: { chat: { id: 1001, type: "private" }, message_id: 50 },
          },
        }),
      }),
      whEnv
    );
    assert.equal(res.status, 200);
  } finally {
    globalThis.fetch = origFetch;
  }
  const previewCall = sent.find((c) => c.url.includes("editMessageText") || c.url.includes("sendMessage"));
  assert.ok(previewCall);
  assert.ok(previewCall.body.text.includes("쿠폰 적용가"));
});

test("몽쉘(#956) 및 생크림·크림류 식품이 기존 beauty 저장값에서도 식품·음료로 보정되고 뷰티 상품은 유지된다", async () => {
  const { mapDisplayCategory } = await import("../src/live_deals.js");
  const { topicFor } = await import("../src/deal_topics.js");

  const foodTitles = [
    "몽쉘 생크림 케이크 카카오, 408g",
    "하겐다즈 바닐라 아이스크림 파인트 473ml",
    "삼립 보름달 슈크림빵 6개입",
    "매일유업 매일 휘핑크림 1L",
    "청정원 폰타나 투스카니 화이트 크림 파스타 소스 430g",
    "오리온 초코파이 바나나 크림 12개입",
    "스타벅스 더블샷 바닐라 크림 라떼 200ml 12개",
  ];
  for (const t of foodTitles) {
    assert.equal(mapDisplayCategory("beauty", t), "food", `beauty->food: ${t}`);
    assert.equal(mapDisplayCategory("", t), "food", `empty->food: ${t}`);
    assert.equal(topicFor("beauty", t)[0], "food", `topicFor(beauty): ${t}`);
  }

  const beautyTitles = [
    "설화수 윤조에센스 6세대 세트",
    "닥터지 그린 마일드 업 선크림 50ml",
    "록시땅 시어버터 복숭아 핸드크림 75ml",
    "이니스프리 그린티 씨드 히알루론산 크림 50ml",
  ];
  for (const t of beautyTitles) {
    assert.equal(mapDisplayCategory("beauty", t), "beauty", `stay beauty: ${t}`);
    assert.equal(topicFor("beauty", t)[0], "beauty", `topicFor stay beauty: ${t}`);
  }

  // 실제 D1 #956 형태(beauty/beauty로 잘못 저장된 기존 레코드)가 모음판에서 식품·음료 섹션으로 이동하는지 검증
  const db = createMockD1();
  db.store.posted_messages.push({
    message_id: 956,
    chat_id: "@HOTpang911",
    all_closed: 0,
    posted_at: new Date().toISOString(),
    caption: "🪙 <b>[3천원대 줍줍] 몽쉘 생크림 케이크 카카오 408g · 3,600원</b>",
    items_json: JSON.stringify([
      {
        deal_id: "arca_192916158",
        product_id: "8290454136",
        source: "arca",
        clean_title: "몽쉘 생크림 케이크 카카오, 408g",
        short_title: "몽쉘 생크림 케이크",
        deeplink: "https://link.coupang.com/a/jFSfU6NhuK",
        orig_price: 5200,
        sale_price: 3600,
        discount_rate: 30,
        category: "beauty",
        broad_field: "beauty",
        shipping_label: "로켓프레시 · 와우 15,000원 이상 무료배송",
        closed: false,
      },
    ]),
  });
  const env = { DB: db, TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911", TELEGRAM_BOT_USERNAME: "coupang_deal_hub_bot" };
  const deals = await queryActiveChannelDeals(env, { hours: 36, limit: 20 });
  assert.equal(deals[0].category, "food");
  const board = buildLiveBoardPayload(deals, env, new Date("2026-12-22T00:30:00Z"), { useV4: false });
  assert.ok(board.text.includes("<b>🥫 식품·음료</b>"));
  assert.ok(board.text.includes("몽쉘 생크림 케이크"));
  assert.ok(!board.text.includes("<b>✨ 뷰티</b>"));
});

test("queryActiveChannelDeals는 cdn.dealbago.com/coupang/ 썸네일을 보존하고 브랜드 로고는 차단한다", async () => {
  const db = createMockD1();
  const nowIso = new Date().toISOString();
  const goodImg = "https://cdn.dealbago.com/coupang/8599839412-3c754cf40f.webp";
  const badImg = "https://cdn.dealbago.com/brand/logo.webp";
  db.store.posted_messages.push(
    {
      message_id: 958,
      chat_id: "@HOTpang911",
      all_closed: 0,
      posted_at: nowIso,
      caption: "",
      items_json: JSON.stringify([
        {
          deal_id: "dealbago_8599839412_3980",
          product_id: "8599839412",
          source: "dealbago",
          clean_title: "코멧 결로방지 물흡수 테이프 5cm x 5m",
          deeplink: "https://link.coupang.com/a/jGgAiflbFc",
          sale_price: 3980,
          orig_price: 6432,
          discount_rate: 38,
          comparison_label: "30일 평균",
          img_url: goodImg,
          closed: false,
        },
        {
          deal_id: "dealbago_logo_test",
          product_id: "9999999",
          source: "dealbago",
          clean_title: "테스트 로고 차단 상품",
          deeplink: "https://link.coupang.com/a/testLogoBlock",
          sale_price: 5000,
          img_url: badImg,
          closed: false,
        },
      ]),
    }
  );
  const env = { DB: db, TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911", TELEGRAM_BOT_USERNAME: "coupang_deal_hub_bot" };
  const deals = await queryActiveChannelDeals(env, { hours: 36, limit: 20 });
  assert.equal(deals.find((d) => d.product_id === "8599839412").img_url, goodImg);
  assert.equal(deals.find((d) => d.product_id === "9999999").img_url, "");
});

test("관리자 메뉴판이 전단지 현황에는 직접 유지되고 인라인 응답 뒤에는 자동 재오픈되며 일반 유저에는 노출되지 않는다", async () => {
  const db = createMockD1();
  const env = {
    DB: db,
    TELEGRAM_BOT_TOKEN: "bot-tok",
    TELEGRAM_WEBHOOK_SECRET: "wh-sec",
    TELEGRAM_ADMIN_CHAT_ID: "999001",
    TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
    TELEGRAM_BOT_USERNAME: "coupang_deal_hub_bot",
  };
  let nextMsgId = 500;
  const tgCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    const u = String(url);
    const body = init?.body ? JSON.parse(init.body) : {};
    tgCalls.push({ url: u, body });
    if (u.endsWith("/sendMessage")) {
      nextMsgId += 1;
      return new Response(JSON.stringify({ ok: true, result: { message_id: nextMsgId, chat: { id: body.chat_id } } }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response(JSON.stringify({ ok: true, result: true }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  const postWh = (update) =>
    worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
        body: JSON.stringify(update),
      }),
      env
    );

  try {
    // 1) 관리자 "📰 전단지 현황": sendMessage 딱 1건, inline_keyboard 없이 8버튼 ReplyKeyboardMarkup 직접 부착
    await postWh({
      update_id: 9101,
      message: { message_id: 1, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "📰 전단지 현황" },
    });
    const flyerSends = tgCalls.filter((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 999001);
    assert.equal(flyerSends.length, 1);
    assert.match(flyerSends[0].body.text, /전단지 현황/);
    assert.equal(flyerSends[0].body.reply_markup?.is_persistent, true);
    assert.equal(flyerSends[0].body.reply_markup?.keyboard?.flat().length, 9);
    assert.equal(flyerSends[0].body.reply_markup?.inline_keyboard, undefined);

    // 2) 관리자 "📡 운영 현황": 1번째는 인라인 대시보드, 2번째는 무음 "👇 메뉴" + 9버튼 메뉴판 재오픈
    tgCalls.length = 0;
    await postWh({
      update_id: 9102,
      message: { message_id: 2, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "📡 운영 현황" },
    });
    const opsSends = tgCalls.filter((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 999001);
    assert.equal(opsSends.length, 2);
    assert.match(opsSends[0].body.text, /핫팡 운영 현황/);
    assert.ok(Array.isArray(opsSends[0].body.reply_markup?.inline_keyboard));
    assert.equal(opsSends[1].body.text, "👇 메뉴");
    assert.equal(opsSends[1].body.disable_notification, true);
    assert.equal(opsSends[1].body.reply_markup?.is_persistent, true);
    assert.equal(opsSends[1].body.reply_markup?.keyboard?.flat().length, 9);
    const savedAnchorId = nextMsgId;

    // 3) 관리자 다시 "📰 전단지 현황" 누르면 직전 "👇 메뉴" 앵커 삭제 후 전단지 1건만 깔끔하게 전송
    tgCalls.length = 0;
    await postWh({
      update_id: 9103,
      message: { message_id: 3, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "📰 전단지 현황" },
    });
    const delCalls = tgCalls.filter((c) => c.url.endsWith("/deleteMessage") && c.body.chat_id === 999001);
    assert.equal(delCalls.length, 1);
    assert.equal(delCalls[0].body.message_id, savedAnchorId);
    const flyerSends2 = tgCalls.filter((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 999001);
    assert.equal(flyerSends2.length, 1);
    assert.equal(flyerSends2[0].body.reply_markup?.keyboard?.flat().length, 9);

    // 4) 일반 유저가 "🔎 키워드 알림" 눌러도 관리자 메뉴판/"👇 메뉴" 절대 미노출
    tgCalls.length = 0;
    await postWh({
      update_id: 9104,
      message: { message_id: 4, chat: { id: 4001, type: "private" }, from: { id: 4001 }, text: "🔎 키워드 알림" },
    });
    const userSends = tgCalls.filter((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 4001);
    assert.ok(userSends.length >= 1);
    assert.ok(!userSends.some((c) => c.body.text === "👇 메뉴"));
    assert.ok(!userSends.some((c) => c.body.reply_markup?.keyboard?.flat().some((b) => b.text === "📡 운영 현황")));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("채널 message_reaction_count 웹훅 집계와 운영 현황 표시 및 webhook self-heal이 동작한다", async () => {
  const reactions = new Map();
  const posts = new Map([[951, { message_id: 951, items_json: JSON.stringify([{ short_title: "핫팩 60개", source: "direct_tracker" }]), caption: "핫팩" }]]);
  const db = {
    prepare(sql) {
      const s = String(sql);
      return {
        bind(...args) {
          return {
            async run() {
              if (s.includes("INSERT INTO post_reactions")) {
                const [message_id, chat_id, total_count, positive_count, negative_count, reactions_json, updated_at] = args;
                reactions.set(message_id, { message_id, chat_id, total_count, positive_count, negative_count, reactions_json, updated_at });
              }
              return { success: true };
            },
            async first() {
              if (s.includes("FROM post_reactions")) {
                let total_reactions = 0, positive_reactions = 0, negative_reactions = 0, reacted_posts = 0;
                for (const r of reactions.values()) {
                  total_reactions += r.total_count;
                  positive_reactions += r.positive_count;
                  negative_reactions += r.negative_count;
                  if (r.total_count > 0) reacted_posts += 1;
                }
                return { total_reactions, positive_reactions, negative_reactions, reacted_posts };
              }
              return null;
            },
            async all() {
              if (s.includes("FROM post_reactions r")) {
                const results = Array.from(reactions.values())
                  .sort((a, b) => b.total_count - a.total_count)
                  .slice(0, 3)
                  .map((r) => ({ ...r, ...(posts.get(r.message_id) || {}) }));
                return { results };
              }
              return { results: [] };
            },
          };
        },
        async first() { return null; },
        async all() { return { results: [] }; },
      };
    },
  };
  const env = {
    DB: db,
    CLICK_TRACKER_API_KEY: "api-key",
    TELEGRAM_BOT_TOKEN: "bot-tok",
    TELEGRAM_WEBHOOK_SECRET: "wh-sec",
    TELEGRAM_ADMIN_CHAT_ID: "999001",
    WORKER_BASE_URL: "https://hotpang-click.example.workers.dev",
  };
  const res = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
      body: JSON.stringify({
        update_id: 9201,
        message_reaction_count: {
          chat: { id: -100123456, type: "channel" },
          message_id: 951,
          date: Math.floor(Date.now() / 1000),
          reactions: [
            { type: { type: "emoji", emoji: "🔥" }, total_count: 5 },
            { type: { type: "emoji", emoji: "👎" }, total_count: 1 },
          ],
        },
      }),
    }),
    env
  );
  assert.equal(res.status, 200);
  const saved = reactions.get(951);
  assert.equal(saved.total_count, 6);
  assert.equal(saved.positive_count, 5);
  assert.equal(saved.negative_count, 1);

  const rxRes = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/channel/reactions?days=7", {
      headers: { Authorization: "Bearer api-key" },
    }),
    env
  );
  assert.equal(rxRes.status, 200);
  const rxData = await rxRes.json();
  assert.equal(rxData.total_reactions, 6);
  assert.equal(rxData.reacted_posts, 1);
  assert.equal(rxData.top_posts[0].title, "핫팩 60개");

  const tgCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    const u = String(url);
    const body = init?.body ? JSON.parse(init.body) : {};
    tgCalls.push({ url: u, body });
    if (u.endsWith("/getWebhookInfo")) {
      return new Response(JSON.stringify({ ok: true, result: { url: "https://hotpang-click.example.workers.dev/telegram/webhook", allowed_updates: ["message", "callback_query", "chat_member"] } }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response(JSON.stringify({ ok: true, result: { message_id: 700, chat: { id: body.chat_id } } }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  try {
    await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
        body: JSON.stringify({
          update_id: 9202,
          message: { message_id: 1, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "📡 운영 현황" },
        }),
      }),
      env
    );
    const opsMsg = tgCalls.find((c) => c.url.endsWith("/sendMessage") && /핫팡 운영 현황/.test(c.body.text || ""));
    assert.ok(opsMsg);
    assert.match(opsMsg.body.text, /채널 리액션 \(7일\)/);
    assert.match(opsMsg.body.text, /핫팩 60개/);

    await runDailyMaintenance(env);
    const sw = tgCalls.find((c) => c.url.endsWith("/setWebhook"));
    assert.ok(sw, "missing message_reaction_count must trigger setWebhook self-heal");
    assert.ok(sw.body.allowed_updates.includes("message_reaction_count"));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("외부 전용 GET /rss.xml 피드가 진행중 채널 딜만 t.me 링크와 공식 고지로 반환한다", async () => {
  const nowIso = new Date().toISOString();
  const db = createMockD1();
  db.store.posted_messages.push(
    {
      message_id: 991,
      chat_id: "@HOTpang911",
      all_closed: 0,
      posted_at: nowIso,
      caption: "테스트 활성 딜",
      items_json: JSON.stringify([{
        deal_id: "d_rss_1",
        product_id: "7001",
        clean_title: "오뚜기 진라면 매운맛 20봉",
        short_title: "진라면 매운맛 20봉",
        sale_price: 11900,
        discount_rate: 25,
        unit_info: "봉당 595원",
        shipping_label: "와우 무료배송",
        category: "food",
        deeplink: "https://link.coupang.com/a/rssLive1",
        closed: false,
      }]),
    },
    {
      message_id: 992,
      chat_id: "@HOTpang911",
      all_closed: 1,
      posted_at: nowIso,
      caption: "[마감] 테스트 마감 딜",
      items_json: JSON.stringify([{
        deal_id: "d_rss_2",
        product_id: "7002",
        clean_title: "마감된 상품",
        sale_price: 9900,
        deeplink: "https://link.coupang.com/a/rssClosed",
        closed: true,
      }]),
    }
  );
  const env = { DB: db, TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911" };
  const res = await worker.fetch(new Request("https://hotpang-click.example.workers.dev/rss.xml"), env);
  assert.equal(res.status, 200);
  assert.match(res.headers.get("Content-Type") || "", /application\/rss\+xml/i);
  const xml = await res.text();
  assert.match(xml, /<rss version="2\.0">/);
  assert.match(xml, /https:\/\/t\.me\/HOTpang911\/991/);
  assert.match(xml, /이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다\./);
  assert.match(xml, /진라면 매운맛 20봉/);
  assert.doesNotMatch(xml, /마감된 상품/);
  assert.doesNotMatch(xml, /\/r\//);
  assert.doesNotMatch(xml, /workers\.dev/);
});

test("시티 홍보 접두사 제거, 반응 기반 모음판 정렬 및 부정 반응 우선 재점검", async () => {
  // 1) live_deals: 시티 접두사 제거 + 긍정 반응 상위 배치 / 부정 반응 하향 배치
  const nowIso = new Date().toISOString();
  const env = {
    TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
    TELEGRAM_BOT_USERNAME: "coupang_deal_hub_bot",
  };
  const board = buildLiveBoardPayload([
    {
      deal_id: "d_city",
      product_id: "1002",
      category: "food",
      title: "함께해서 즐거워지는곳 - 시티 - [쿠팡] 오뚜기 가뿐한끼 저당 매콤닭가슴살 카레, 130g, 4개",
      board_title: "함께해서 즐거워지는곳 - 시티 - [쿠팡] 오뚜기 가뿐한끼 저당 매콤닭가슴살 카레, 130g, 4개",
      orig_price: 6553,
      sale_price: 3800,
      discount_rate: 42,
      comparison_label: "3주 평균",
      shipping_label: "무료배송",
      url: "https://link.coupang.com/a/cityBoard",
      message_id: 1002,
      positive_reactions: 0,
      negative_reactions: 2,
    },
    {
      deal_id: "d_loved",
      product_id: "1003",
      category: "food",
      title: "신라면 매운맛 20봉",
      board_title: "신라면 매운맛 20봉",
      orig_price: 16000,
      sale_price: 11200,
      discount_rate: 30,
      comparison_label: "30일 중앙값",
      shipping_label: "와우 무료배송",
      url: "https://link.coupang.com/a/lovedBoard",
      message_id: 1003,
      positive_reactions: 4,
      negative_reactions: 0,
    },
  ], env, new Date(nowIso));
  assert.ok(!board.text.includes("함께해서"));
  assert.ok(board.text.includes("오뚜기 가뿐한끼"));
  assert.ok(board.text.indexOf("신라면 매운맛") < board.text.indexOf("오뚜기 가뿐한끼"));

  // 2) closureFixture: 부정 반응이 새겼고 마지막 점검 후 5분 경과 시 최우선 반환 + claim 허용
  const f = closureFixture();
  try {
    f.add(10, [{ source: "dealbago", closed: false }], 60);
    f.add(11, [{ source: "dealbago", closed: false }], 50);
    const oldCheckIso = new Date(Date.now() - 10 * 60_000).toISOString();
    const freshNegIso = new Date(Date.now() - 1 * 60_000).toISOString();
    f.sqlite.prepare("INSERT INTO channel_meta VALUES (?, '1', ?)").run("post_check_clock:remote:11", oldCheckIso);
    f.sqlite.prepare("INSERT INTO post_reactions VALUES (11, '@test', 2, 0, 2, '[]', ?)").run(freshNegIso);
    const res = await f.active("&closure_order=remote");
    assert.equal(res.posts[0].message_id, 11);
    const claimRes = await f.claim(11, "remote");
    assert.equal(claimRes.status, 200);
  } finally {
    f.sqlite.close();
  }
});

test("콩물·유정란·골드파인은 식품으로 분류되고 구버전 모음판도 오염된 시티 short_title을 버린다", async () => {
  const db = createMockD1();
  const nowIso = new Date().toISOString();
  db.store.posted_messages.push(
    {
      message_id: 1001, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: "d_soy", product_id: "9001", clean_title: "맑은물에 특등급 국산콩 콩물, 500ml",
        orig_price: 10021, sale_price: 4950, discount_rate: 50, comparison_label: "30일 평균",
        shipping_label: "와우 무료배송", category: "general", deeplink: "https://link.coupang.com/a/soy1",
      }]),
    },
    {
      message_id: 1005, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: "d_egg", product_id: "9002", clean_title: "조인 동물복지 백색 유정란",
        orig_price: 13400, sale_price: 9000, discount_rate: 33, comparison_label: "30일 평균",
        shipping_label: "와우 무료배송", category: "general", deeplink: "https://link.coupang.com/a/egg1",
      }]),
    },
    {
      message_id: 1006, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: "d_pine", product_id: "9003", clean_title: "델몬트 골드파인, 545g",
        orig_price: 8500, sale_price: 5850, discount_rate: 31, comparison_label: "30일 평균",
        shipping_label: "와우 무료배송", category: "general", deeplink: "https://link.coupang.com/a/pine1",
      }]),
    },
    {
      message_id: 1002, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: "d_city_old", product_id: "9004",
        clean_title: "함께해서 즐거워지는곳 - 시티 - [쿠팡] 오뚜기 가뿐한끼 저당 매콤닭가슴살 카레, 130g, 4개",
        short_title: "함께해서 즐거워지는곳",
        orig_price: 6553, sale_price: 3800, discount_rate: 42, comparison_label: "3주 평균",
        shipping_label: "무료배송", category: "food", deeplink: "https://link.coupang.com/a/cityOld",
      }]),
    }
  );
  const env = { DB: db, TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911", TELEGRAM_BOT_USERNAME: "coupang_deal_hub_bot" };
  const deals = await queryActiveChannelDeals(env, { hours: 36, limit: 20 });
  for (const pid of ["9001", "9002", "9003", "9004"]) {
    const row = deals.find((d) => d.product_id === pid);
    assert.ok(row, pid);
    assert.equal(row.category, "food", pid);
  }
  const legacyBoard = buildLiveBoardPayload(deals, env, new Date(nowIso), { useV4: false });
  assert.ok(!legacyBoard.text.includes("함께해서"));
  assert.ok(legacyBoard.text.includes("오뚜기 가뿐한끼"));
  assert.ok(!legacyBoard.text.includes("📦 기타"));
});

test("토스·쿠팡 혼합 모음판은 양사 공식 고지 2줄을 표기하고 미추적 토스 URL을 차단한다", async () => {
  const db = createMockD1();
  const nowIso = new Date().toISOString();
  db.store.posted_messages.push(
    {
      message_id: 2001, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: "cp_1", product_id: "8001", clean_title: "오리온 포카칩 66g 4개",
        orig_price: 6600, sale_price: 3560, discount_rate: 46, comparison_label: "3주 평균",
        shipping_label: "와우 무료배송", category: "food", deeplink: "https://link.coupang.com/a/cpMix1",
      }]),
    },
    {
      message_id: 2002, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: "toss_999111", product_id: "999111", mall: "toss",
        clean_title: "지그비 치약 117g 4개입", orig_price: 16000, sale_price: 9900, discount_rate: 38,
        comparison_label: "시중가", unit_info: "개당 2,475원", shipping_label: "무료배송",
        category: "living", deeplink: "https://toss.shopping/_m/TestAb12",
      }]),
    },
    {
      message_id: 2003, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: "toss_raw_222", product_id: "222222", mall: "toss",
        clean_title: "미추적 상품", sale_price: 5000, discount_rate: 0,
        shipping_label: "무료배송", category: "etc", deeplink: "https://toss.shopping/t/222222",
      }]),
    },
    {
      message_id: 2004, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: "toss_nodisc_333", product_id: "333333", mall: "toss",
        clean_title: "팔도 도시락 12개", orig_price: 12000, sale_price: 5395, discount_rate: 55,
        comparison_label: "정가", unit_info: "개당 450원", shipping_label: "무료배송",
        category: "food", deeplink: "https://toss.shopping/_m/TestCd34",
      }]),
    }
  );
  const env = { DB: db, TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911", TELEGRAM_BOT_USERNAME: "coupang_deal_hub_bot" };

  // 쿠팡 단독 모음판은 기존 문구 그대로 유지
  const cpOnly = await queryActiveChannelDeals({
    DB: (() => {
      const d2 = createMockD1();
      d2.store.posted_messages.push(db.store.posted_messages[0]);
      return d2;
    })(),
    TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
    TELEGRAM_BOT_USERNAME: "coupang_deal_hub_bot",
  }, { hours: 36, limit: 20 });
  const cpBoard = buildLiveBoardPayload(cpOnly, env, new Date(nowIso), { useV4: true });
  assert.ok(cpBoard.text.includes("https://t.me/HOTpang911/2001"));
  assert.ok(!cpBoard.text.includes("link.coupang.com"));
  assert.ok(!cpBoard.text.includes("toss.shopping"));
  assert.ok(!cpBoard.text.includes("[광고]"));
  assert.ok(!cpBoard.text.includes("수수료"));

  // 혼합 모음판 검증
  const deals = await queryActiveChannelDeals(env, { hours: 36, limit: 20 });
  assert.ok(deals.some((d) => d.product_id === "999111" && d.mall === "toss"));
  assert.ok(deals.some((d) => d.product_id === "333333" && d.mall === "toss"));
  assert.ok(!deals.some((d) => d.product_id === "222222"), "미추적 toss.shopping/t URL은 차단돼야 함");

  const mixedBoard = buildLiveBoardPayload(deals, env, new Date(nowIso), { useV4: true });
  assert.ok(mixedBoard.text.includes("https://t.me/HOTpang911/2001"));
  assert.ok(mixedBoard.text.includes("https://t.me/HOTpang911/2002"));
  assert.ok(mixedBoard.text.includes("https://t.me/HOTpang911/2004"));
  assert.ok(!mixedBoard.text.includes("link.coupang.com"));
  assert.ok(!mixedBoard.text.includes("toss.shopping"));
  assert.ok(!mixedBoard.text.includes("[광고]"));
  assert.ok(!mixedBoard.text.includes("수수료"));
  assert.ok(mixedBoard.text.includes("이미지가 있는 해당 게시물로 이동"));
  assert.ok(mixedBoard.text.includes("[토스] 지그비 치약"));
  assert.ok(!mixedBoard.text.includes("시중가 대비 38%↓"), "토스 상품은 어떤 경우에도 할인율 %를 표시하면 안 됨");
  assert.ok(!mixedBoard.text.includes("38%↓"), "토스 상품은 %를 표시하면 안 됨");
  assert.ok(mixedBoard.text.includes("[토스] 팔도 도시락"));
  assert.ok(!mixedBoard.text.includes("정가대비 55%↓"), "토스 상품은 미검증 정가대비 %를 표시하면 안 됨");

  // 아보카도 오일·다시다·간장게장·단팥빵 식품 분류 검증
  const foodDb = createMockD1();
  for (const [mid, pid, title] of [
    [3001, "7001", "페페브루노 스페인산 아보카도 오일 1L"],
    [3002, "7002", "다시다 명품골드 조개 300g"],
    [3003, "7003", "서해안 간장게장 2kg"],
    [3004, "7004", "단팥빵 95g 10개"],
  ]) {
    foodDb.store.posted_messages.push({
      message_id: mid, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: `fd_${pid}`, product_id: pid, clean_title: title,
        sale_price: 10000, shipping_label: "무료배송", category: "general",
        deeplink: "https://toss.shopping/_m/FoodTest1", mall: "toss",
      }]),
    });
  }
  const foodRows = await queryActiveChannelDeals({ DB: foodDb, TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911" }, { hours: 36, limit: 20 });
  for (const pid of ["7001", "7002", "7003", "7004"]) {
    assert.equal(foodRows.find((r) => r.product_id === pid)?.category, "food", pid);
  }
});

test("단일 고정글 몰별 오늘 핫딜 모음 + 토스 자체 관측 기준 표기(미검증 시중가/정가 차단)", async () => {
  const db = createMockD1();
  const nowIso = new Date().toISOString();
  db.store.posted_messages.push(
    {
      message_id: 5001, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: "cp_m1", product_id: "50001", clean_title: "동원샘물 무라벨 2L 24개",
        orig_price: 13000, sale_price: 8240, discount_rate: 37, comparison_label: "30일 중앙값",
        shipping_label: "무료배송", category: "food", deeplink: "https://link.coupang.com/a/cpDigest1",
      }]),
    },
    {
      message_id: 5002, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: "toss_50002", product_id: "50002", mall: "toss",
        clean_title: "목우촌 주부9단 프랑크 소시지 500g 5개",
        sale_price: 20000, discount_rate: 17, comparison_label: "자체 3주 관측 중앙값",
        comparison_price: 24100, own_obs_days: 21, unit_info: "개당 4,000원",
        review_score: 4.8, review_count: 2888, shipping_label: "무료배송",
        category: "food", deeplink: "https://toss.shopping/_m/TsDigest1",
      }]),
    },
    {
      message_id: 5003, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: "toss_50003", product_id: "50003", mall: "toss",
        clean_title: "삼육두유 검은콩 190ml 40개",
        sale_price: 20660, discount_rate: 35, comparison_label: "시중가",
        unit_info: "개당 516원", review_score: 4.6, review_count: 102,
        shipping_label: "무료배송", category: "food", deeplink: "https://toss.shopping/_m/TsDigest2",
      }]),
    },
    {
      message_id: 5004, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: "toss_50004", product_id: "50004", mall: "toss",
        clean_title: "스파클 생수 무라벨 2L 24개",
        sale_price: 11990, discount_rate: 12, comparison_label: "자체 7일 관측 중앙값",
        comparison_price: 13600, own_obs_days: 7, unit_info: "개당 500원",
        review_score: 4.8, review_count: 100251, shipping_label: "무료배송",
        category: "food", deeplink: "https://toss.shopping/_m/TsDigest3",
      }]),
    }
  );
  db.store.category_subscriptions.push({ chat_id: "u_mix", category: "food" });

  const env = {
    DB: db,
    TELEGRAM_BOT_TOKEN: "tok",
    TELEGRAM_ADMIN_CHAT_ID: "999",
    TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
    TELEGRAM_BOT_USERNAME: "coupang_deal_hub_bot",
    TELEGRAM_WEBHOOK_SECRET: "wh-sec",
  };
  const tgCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const sUrl = String(url);
    if (sUrl.startsWith("https://api.telegram.org/")) {
      const body = init.body ? JSON.parse(init.body) : {};
      tgCalls.push({ url: sUrl, body });
      return new Response(JSON.stringify({ ok: true, result: { message_id: 42 } }), { status: 200 });
    }
    return origFetch(url, init);
  };
  try {
    const postWh = (update) => worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
        body: JSON.stringify(update),
      }),
      env
    );

    // 1) pinned board allows own Toss observed basis, blocks unverified "시중가"
    const active = await queryActiveChannelDeals(env, { hours: 36, limit: 40 });
    const board = buildLiveBoardPayload(active, env, new Date(nowIso), { useV4: true });
    assert.ok(board.text.includes("자체 3주 관측 대비 17%↓"));
    assert.ok(board.text.includes("자체 7일 관측 대비 12%↓"));
    assert.ok(!board.text.includes("35%↓"), "토스 미검증 시중가 할인율은 계속 차단돼야 함");
    assert.equal(board.reply_markup.inline_keyboard.length, 2);
    assert.ok(!board.text.includes("workers.dev"));
    assert.ok(!JSON.stringify(board.reply_markup).includes("workers.dev"));

    // 2) /start today_coupang
    tgCalls.length = 0;
    await postWh({
      update_id: 9001,
      message: { message_id: 1, chat: { id: 4001, type: "private" }, from: { id: 4001 }, text: "/start today_coupang" },
    });
    const cpSend = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 4001 && c.body.text.includes("오늘 진행중 쿠팡 핫딜"));
    assert.ok(cpSend);
    assert.ok(cpSend.body.text.includes("이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다."));
    assert.ok(cpSend.body.text.includes("https://link.coupang.com/a/cpDigest1"));
    assert.ok(!cpSend.body.text.includes("toss.shopping"));
    assert.ok(!cpSend.body.text.includes("workers.dev"));
    assert.equal(cpSend.body.reply_markup.inline_keyboard[0][0].callback_data, "today:toss");
    const kb2 = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 4001 && c.body.reply_markup?.keyboard);
    assert.ok(kb2, "expected 2-row persistent keyboard");
    assert.equal(kb2.body.reply_markup.keyboard.length, 2);

    // 3) inline switch to Toss digest (today:toss)
    tgCalls.length = 0;
    await postWh({
      update_id: 9002,
      callback_query: { id: "cb-t", from: { id: 4001 }, message: { message_id: 42, chat: { id: 4001, type: "private" } }, data: "today:toss" },
    });
    const tsEdit = tgCalls.find((c) => c.url.endsWith("/editMessageText") && c.body.chat_id === 4001);
    assert.ok(tsEdit);
    assert.ok(tsEdit.body.text.includes("오늘 진행중 토스 핫딜 (3건)"));
    assert.ok(tsEdit.body.text.includes("이 콘텐츠는 토스쇼핑 쉐어링크 활동의 일환으로, 링크를 통한 구매가 발생하면 일정 수수료를 지급받습니다."));
    assert.ok(tsEdit.body.text.includes("자체 3주 관측 대비 17%↓"));
    assert.ok(tsEdit.body.text.includes("자체 7일 관측 대비 12%↓"));
    assert.ok(!tsEdit.body.text.includes("35%↓"), "시중가 미검증 % 차단");
    assert.ok(!tsEdit.body.text.includes("link.coupang.com"));
    assert.ok(!tsEdit.body.text.includes("쿠팡"));
    assert.ok(!tsEdit.body.text.includes("로켓"));
    assert.ok(!tsEdit.body.text.includes("와우"));
    assert.ok(!tsEdit.body.text.includes("workers.dev"));
    assert.equal(tsEdit.body.reply_markup.inline_keyboard[0][0].callback_data, "today:coupang");

    // 4) plain text keyboard button triggers Toss digest
    tgCalls.length = 0;
    await postWh({
      update_id: 9003,
      message: { message_id: 2, chat: { id: 4001, type: "private" }, from: { id: 4001 }, text: "💙 오늘 토스 핫딜" },
    });
    const tsBtn = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === 4001 && c.body.text.includes("오늘 진행중 토스 핫딜"));
    assert.ok(tsBtn);

    // 5) categories:preview displays own Toss basis and blocks unverified "시중가"
    tgCalls.length = 0;
    await postWh({
      update_id: 9004,
      callback_query: { id: "cb-cp", from: { id: "u_mix" }, message: { message_id: 55, chat: { id: "u_mix", type: "private" } }, data: "categories:preview_new" },
    });
    const catPrev = tgCalls.find((c) => c.url.endsWith("/sendMessage") && c.body.chat_id === "u_mix");
    assert.ok(catPrev);
    assert.ok(catPrev.body.text.includes("자체 3주 관측 대비 17%↓"));
    assert.ok(!catPrev.body.text.includes("35%↓"));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("결산 리포트 스냅샷 저장 API와 관리자 전용 상세/요약 토글 버튼(채널·DM)이 정확히 동작한다", async () => {
  const db = createMockD1();
  const env = {
    DB: db,
    CLICK_TRACKER_API_KEY: "api-sec",
    API_SECRET: "api-sec",
    TELEGRAM_BOT_TOKEN: "tok",
    TELEGRAM_ADMIN_CHAT_ID: "999",
    TELEGRAM_WEBHOOK_SECRET: "wh-sec",
  };
  const tgCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const sUrl = String(url);
    if (sUrl.startsWith("https://api.telegram.org/")) {
      const body = init.body ? JSON.parse(init.body) : {};
      tgCalls.push({ url: sUrl, body });
      return new Response(JSON.stringify({ ok: true, result: true }), { status: 200 });
    }
    return origFetch(url, init);
  };
  try {
    // 1) Unauthorized POST blocked (401)
    const unauth = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/admin/settlement-report", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mall: "toss", date_key: "20261229", summary_text: "요약", detail_text: "상세" }),
      }),
      env
    );
    assert.equal(unauth.status, 401);

    // 2) Authorized POST saves into channel_meta
    const saveRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/admin/settlement-report", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify({
          mall: "toss",
          date_key: "20261229",
          summary_text: "💙 요약 본문 2건",
          detail_text: "💙 상세 내역 전체 목록",
        }),
      }),
      env
    );
    assert.equal(saveRes.status, 200);
    const saveJson = await saveRes.json();
    assert.equal(saveJson.ok, true);
    assert.equal(saveJson.key, "settlement_report_toss_20261229");
    assert.ok(db.store.channel_meta.has("settlement_report_toss_20261229"));

    const postWh = (update) => worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wh-sec" },
        body: JSON.stringify(update),
      }),
      env
    );

    // 3) Non-admin rejected with alert and no edit
    tgCalls.length = 0;
    await postWh({
      update_id: 9101,
      callback_query: {
        id: "cb-nonadmin",
        from: { id: 555 },
        message: { message_id: 70, chat: { id: -10012345, type: "supergroup" } },
        data: "settle:detail:toss:20261229",
      },
    });
    assert.ok(tgCalls.some((c) => c.url.endsWith("/answerCallbackQuery") && c.body.show_alert === true));
    assert.ok(!tgCalls.some((c) => c.url.endsWith("/editMessageText")));

    // 4) Admin expands detail in -100 report supergroup
    tgCalls.length = 0;
    await postWh({
      update_id: 9102,
      callback_query: {
        id: "cb-det",
        from: { id: 999 },
        message: { message_id: 70, chat: { id: -10012345, type: "supergroup" } },
        data: "settle:detail:toss:20261229",
      },
    });
    const detEdit = tgCalls.find((c) => c.url.endsWith("/editMessageText"));
    assert.ok(detEdit);
    assert.equal(detEdit.body.chat_id, -10012345);
    assert.equal(detEdit.body.message_id, 70);
    assert.equal(detEdit.body.text, "💙 상세 내역 전체 목록");
    assert.equal(detEdit.body.reply_markup.inline_keyboard[0][0].text, "🔼 요약으로 접기");
    assert.equal(detEdit.body.reply_markup.inline_keyboard[0][0].callback_data, "settle:summary:toss:20261229");

    // 5) Admin collapses back to summary
    tgCalls.length = 0;
    await postWh({
      update_id: 9103,
      callback_query: {
        id: "cb-sum",
        from: { id: 999 },
        message: { message_id: 70, chat: { id: -10012345, type: "supergroup" } },
        data: "settle:summary:toss:20261229",
      },
    });
    const sumEdit = tgCalls.find((c) => c.url.endsWith("/editMessageText"));
    assert.ok(sumEdit);
    assert.equal(sumEdit.body.text, "💙 요약 본문 2건");
    assert.equal(sumEdit.body.reply_markup.inline_keyboard[0][0].text, "📋 상세 내역 보기");
    assert.equal(sumEdit.body.reply_markup.inline_keyboard[0][0].callback_data, "settle:detail:toss:20261229");

    // 6) Missing/expired snapshot returns alert
    tgCalls.length = 0;
    await postWh({
      update_id: 9104,
      callback_query: {
        id: "cb-exp",
        from: { id: 999 },
        message: { message_id: 70, chat: { id: 999, type: "private" } },
        data: "settle:detail:coupang:20260101",
      },
    });
    assert.ok(tgCalls.some((c) => c.url.endsWith("/answerCallbackQuery") && c.body.show_alert === true && c.body.text.includes("만료")));
    assert.ok(!tgCalls.some((c) => c.url.endsWith("/editMessageText")));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("토스 마감 조회 자격(local/remote 및 ends_today)이 정확히 필터링된다", async () => {
  const f = closureFixture();
  try {
    f.add(201, [{ source: "toss_jirum", mall: "toss", source_url: "https://jirum-alarm.com/1", closed: false }], 10);
    f.add(202, [{ source: "toss_whatdeal", mall: "toss", source_url: "https://whatdeal.co.kr/1", closed: false }], 11);
    f.add(203, [{ source: "toss_arca", mall: "toss", source_url: "https://arca.live/b/hotdeal/1", closed: false }], 12);
    f.add(204, [{ source: "toss_dealbago", mall: "toss", source_url: "https://dealbago.com/1", closed: false }], 13);
    f.add(205, [{ source: "toss_unknown", mall: "toss", source_url: "", ends_today: true, closed: false }], 14);
    f.add(206, [{ source: "toss_unknown", mall: "toss", source_url: "", ends_today: false, closed: false }], 15);

    const mids = async (scope) => (await f.active(scope)).posts.map((p) => p.message_id).sort((a, b) => a - b);
    assert.deepEqual(await mids("&closure_order=local"), [201, 202, 203, 204, 205]);
    assert.deepEqual(await mids("&closure_order=remote"), [202, 204, 205]);
  } finally {
    f.sqlite.close();
  }
});

test("고정 목차판 #946은 55건 전건을 내부 링크로 표시하고 텔레그램 한도 내로 압축·정리한다", async () => {
  const nowMs = Date.parse("2026-12-30T08:00:00.000Z");
  const cats = ["food", "living", "it", "clothes", "beauty", "etc"];
  const deals55 = [];
  for (let i = 0; i < 55; i += 1) {
    const isToss = i >= 15;
    deals55.push({
      deal_id: `${isToss ? "toss" : "cp"}_${i}`,
      product_id: `p_${i}`,
      title: isToss ? `토스 특가 상품 테스트 이름 ${i} 500g 3개` : `쿠팡 검증 핫딜 테스트 상품 ${i} 1L 2병`,
      category: cats[i % cats.length],
      sale_price: 9900 + i * 100,
      discount_rate: isToss ? 0 : 25 + (i % 20),
      comparison_label: isToss ? "" : "30일 중앙값",
      shipping_label: "무료배송",
      mall: isToss ? "toss" : "coupang",
      url: isToss ? `https://toss.shopping/_m/Test${i}` : `https://link.coupang.com/a/Test${i}`,
      message_id: 3000 + i,
      channel_post_url: `https://t.me/HOTpang911/${3000 + i}`,
      posted_at: new Date(nowMs - (55 - i) * 60 * 1000).toISOString(),
    });
  }
  const env = { TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911", TELEGRAM_BOT_USERNAME: "coupang_deal_hub_bot" };
  const board55 = buildLiveBoardPayload(deals55, env, new Date(nowMs), { useV4: true });
  const plainLen = (html) => html.replace(/<[^>]+>/g, "").replaceAll("&amp;", "&").replaceAll("&lt;", "<").replaceAll("&gt;", ">").length;
  const entityCnt = (html) => (html.match(/<(?:a|b|i|s|u|code|pre|blockquote)\b/gi) || []).length;

  assert.equal(board55.count, 55);
  assert.equal(board55.shown, 55);
  assert.equal(board55.compact_mode, true);
  assert.ok(board55.text.includes("실시간 진행 핫딜 55건"));
  assert.ok(board55.text.includes("최근 24시간 · 상품명 터치 시 이미지가 있는 해당 게시물로 이동"));
  assert.ok(!/외\s*(?:<b>)?\d+건/.test(board55.text));
  assert.ok(!board55.text.includes("link.coupang.com"));
  assert.ok(!board55.text.includes("toss.shopping"));
  assert.equal((board55.text.match(/https:\/\/t\.me\/HOTpang911\/30\d\d/g) || []).length, 55);
  assert.ok(plainLen(board55.text) <= 3950, `utf16=${plainLen(board55.text)}`);
  assert.ok(entityCnt(board55.text) <= 95, `entities=${entityCnt(board55.text)}`);

  // 95건 초과 입력 시 오래된 토스부터 안전하게 줄여 한도 준수 + 헤더 건수 = 실제 표시 건수
  const deals95 = [];
  for (let i = 0; i < 95; i += 1) {
    const isToss = i >= 15;
    deals95.push({
      ...deals55[i % 55],
      deal_id: `ov_${i}`,
      product_id: `op_${i}`,
      mall: isToss ? "toss" : "coupang",
      url: isToss ? `https://toss.shopping/_m/Ov${i}` : `https://link.coupang.com/a/Ov${i}`,
      message_id: 4000 + i,
      channel_post_url: `https://t.me/HOTpang911/${4000 + i}`,
      posted_at: new Date(nowMs - (95 - i) * 60 * 1000).toISOString(),
    });
  }
  const board95 = buildLiveBoardPayload(deals95, env, new Date(nowMs), { useV4: true });
  assert.ok(board95.shown < 95);
  assert.equal(board95.count, board95.shown);
  assert.ok(board95.text.includes(`실시간 진행 핫딜 ${board95.shown}건`));
  assert.ok(plainLen(board95.text) <= 3950, `utf16=${plainLen(board95.text)}`);
  assert.ok(entityCnt(board95.text) <= 95, `entities=${entityCnt(board95.text)}`);
  assert.ok(!/외\s*(?:<b>)?\d+건/.test(board95.text));
});

test("저울·탈취제·찜기·한돈 카테고리가 오분류 없이 정확히 매핑된다", () => {
  assert.equal(mapDisplayCategory("food", "그라모 사료측정저울, 블랙, 3kg, K83, 1개"), "living");
  assert.equal(mapDisplayCategory("it", "가성비가브랜드다 더 강력한 냉장고 탈취제 참숯 300g 4개"), "living");
  assert.equal(mapDisplayCategory("it", "가쯔 쿡스 전자레인지 찜기, 다크그레이, 1L, 2개"), "living");
  assert.equal(mapDisplayCategory("general", "동물복지 한돈 뒷다리 찌개용 300g 1개"), "food");

  assert.deepEqual(topicFor("pet", "그라모 사료측정저울, 블랙, 3kg, K83, 1개"), ["pet", "pet.care"]);
  assert.deepEqual(topicFor("it", "가성비가브랜드다 더 강력한 냉장고 탈취제 참숯 300g 4개"), ["living", "living.wash"]);
  assert.deepEqual(topicFor("it", "가쯔 쿡스 전자레인지 찜기, 다크그레이, 1L, 2개"), ["living", "living.storage"]);
  assert.notEqual(topicFor("it", "LG전자 디오스 냉장고 870L")[0], "living");
});

test("live_deals 100매당·마리당·+세트·유료배송 총액 및 toss_ohmyget 마감 자격·쿠팡 링크 _- 검증", async () => {
  const nowIso = new Date().toISOString();
  const db = createMockD1();
  db.store.posted_messages.push(
    {
      message_id: 6001, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: "cp_wt", product_id: "60001", clean_title: "베베숲 물티슈 100매 10팩",
        sale_price: 12500, shipping_fee: 0, unit_info: "100매당 1,250원",
        shipping_label: "무료배송", category: "living", deeplink: "https://link.coupang.com/a/abc_12-XY",
      }]),
    },
    {
      message_id: 6002, chat_id: "@HOTpang911", all_closed: 0, posted_at: nowIso, caption: "",
      items_json: JSON.stringify([{
        deal_id: "toss_ch", product_id: "60002", mall: "toss", source: "toss_ohmyget",
        clean_title: "한돈 삼겹살 500g + 목살 500g",
        sale_price: 14900, shipping_fee: 3000, unit_info: "마리당 1,990원 (배송포함)",
        shipping_label: "배송비 3,000원", category: "food", deeplink: "https://toss.shopping/_m/OhMy12",
      }]),
    }
  );
  const env = { DB: db, TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911", TELEGRAM_BOT_USERNAME: "coupang_deal_hub_bot" };
  const deals = await queryActiveChannelDeals(env, { hours: 24, limit: 80 });
  const board = buildLiveBoardPayload(deals, env, new Date(nowIso), { useV4: true });
  assert.ok(board.text.includes("100매당 1,250원"), `missing 100매당: ${board.text}`);
  assert.ok(!board.text.includes("(매당 1,250원)"), "100x corruption must not occur");
  assert.ok(board.text.includes("마리당 1,990원"), `missing 마리당: ${board.text}`);
  assert.ok(board.text.includes("총 17,900원"), `missing total price: ${board.text}`);
  assert.ok(board.text.includes("500g") && board.text.includes("+") && board.text.match(/500g/g).length >= 2, board.text);

  const digest = buildMallDigestPayload(deals, "toss", env, new Date(nowIso));
  assert.ok(digest.text.includes("총 17,900원"), digest.text);
  assert.ok(digest.text.includes("마리당 1,990원"), digest.text);
  assert.ok(digest.text.includes("한돈 삼겹살 500g + 목살 500g"), digest.text);

  // 40건 초과 compactMode에서도 유료배송 상품은 총액 표기 유지
  const manyDeals = Array.from({ length: 42 }, (_, i) => ({
    ...deals[1],
    deal_id: `m_${i}`,
    product_id: `mp_${i}`,
    message_id: 7000 + i,
    shipping_fee: i === 0 ? 3000 : 0,
    sale_price: 10000,
    channel_post_url: `https://t.me/HOTpang911/${7000 + i}`,
  }));
  const compactBoard = buildLiveBoardPayload(manyDeals, env, new Date(nowIso), { useV4: true });
  assert.equal(compactBoard.compact_mode, true);
  assert.ok(compactBoard.text.includes("총 13,000원"), compactBoard.text);

  // toss_ohmyget closure eligibility (local & remote)
  const f = closureFixture();
  try {
    f.add(301, [{ source: "toss_ohmyget", mall: "toss", source_url: "https://ohmyget.com/deal/1", closed: false }], 10);
    assert.deepEqual((await f.active("&closure_order=local")).posts.map((p) => p.message_id), [301]);
    assert.deepEqual((await f.active("&closure_order=remote")).posts.map((p) => p.message_id), [301]);
  } finally {
    f.sqlite.close();
  }

  // /api/channel/status waiting_items preserves _- in official link.coupang.com/a/...
  const statusEnv = { DB: db, CLICK_TRACKER_API_KEY: "api-sec", API_SECRET: "api-sec" };
  const stRes = await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/channel/status", {
      method: "POST",
      headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
      body: JSON.stringify({
        date: "20261230",
        waiting_items: [{ title: "테스트", bucket: "food", sale_price: 5000, url: "https://link.coupang.com/a/ab_CD-12" }],
      }),
    }),
    statusEnv
  );
  assert.equal(stRes.status, 200);
  const stGet = await (await worker.fetch(
    new Request("https://hotpang-click.example.workers.dev/api/channel/status", {
      headers: { Authorization: "Bearer api-sec" },
    }),
    statusEnv
  )).json();
  assert.equal(stGet.status.waiting_items[0].url, "https://link.coupang.com/a/ab_CD-12");
});

function createSqliteD1(sqlite) {
  sqlite.exec(`
    CREATE TABLE IF NOT EXISTS channel_meta (
      key TEXT PRIMARY KEY,
      value TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS posted_messages (
      message_id INTEGER PRIMARY KEY,
      chat_id TEXT NOT NULL,
      caption TEXT NOT NULL,
      items_json TEXT NOT NULL,
      inline_kb_json TEXT NOT NULL,
      all_closed INTEGER DEFAULT 0,
      posted_at TEXT NOT NULL,
      last_checked_at TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS post_reactions (
      message_id INTEGER PRIMARY KEY,
      positive_count INTEGER DEFAULT 0,
      negative_count INTEGER DEFAULT 0,
      updated_at TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS bot_sessions (chat_id TEXT PRIMARY KEY, state_json TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS clicks (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL, clicked_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS links (code TEXT PRIMARY KEY, created_at TEXT NOT NULL);
  `);
  return {
    prepare(sql) {
      const stmt = sqlite.prepare(sql);
      const exec = (args) => ({
        async first() { return stmt.get(...args) ?? null; },
        async all() { return { results: stmt.all(...args) }; },
        async run() {
          const info = stmt.run(...args);
          return { success: true, meta: { changes: Number(info.changes || 0), last_row_id: Number(info.lastInsertRowid || 0) } };
        },
      });
      return { ...exec([]), bind(...args) { return exec(args); } };
    },
    async batch(stmts) {
      const out = [];
      for (const s of stmts) out.push(await s.run());
      return out;
    },
  };
}

test("heartbeat/failover/recovery, toss API alert cooldown, d1_toss_counts, and toss sales state", async () => {
  const sqlite = new DatabaseSync(":memory:");
  const origFetch = globalThis.fetch;
  const tgCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.startsWith("https://api.telegram.org/")) {
      tgCalls.push({ u, body: init.body ? JSON.parse(init.body) : {} });
      return new Response(JSON.stringify({ ok: true, result: { message_id: 1 } }), { status: 200 });
    }
    throw new Error(`Unexpected fetch: ${u}`);
  };
  try {
    const env = {
      DB: createSqliteD1(sqlite),
      CLICK_TRACKER_API_KEY: "sec-key",
      TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
      TELEGRAM_BOT_TOKEN: "123:tok",
      TELEGRAM_ADMIN_CHAT_ID: "999001",
    };
    const auth = { Authorization: "Bearer sec-key", "Content-Type": "application/json" };
    const req = (path, method = "GET", body = null, headers = auth) =>
      worker.fetch(
        new Request(`https://test.invalid${path}`, {
          method,
          headers,
          body: body === null ? null : (typeof body === "string" ? body : JSON.stringify(body)),
        }),
        env
      );

    // 1) Auth checks
    assert.equal((await req("/api/runner/heartbeat", "POST", { runner: "kr" }, { "Content-Type": "application/json" })).status, 401);
    assert.equal((await req("/api/runner/failover", "GET", null, {})).status, 401);
    assert.equal((await req("/api/toss/sales/state", "GET", null, {})).status, 401);
    assert.equal((await req("/api/toss/sales/state", "POST", {}, { "Content-Type": "application/json" })).status, 401);
    assert.equal((await req("/api/runner/heartbeat", "POST", { runner: "unknown" })).status, 400);

    // 2) Heartbeat persistence & standby_alive & d1_toss_counts (today KST)
    const nowMs = Date.now();
    const kstNow = new Date(nowMs + 9 * 3600 * 1000);
    const kstYmd = kstNow.toISOString().slice(0, 10);
    const kstMidnightUtcMs = Date.parse(`${kstYmd}T00:00:00+09:00`);
    const nightIso = new Date(kstMidnightUtcMs + 2 * 3600 * 1000).toISOString(); // 02:00 KST
    const morningIso = new Date(kstMidnightUtcMs + 10 * 3600 * 1000).toISOString(); // 10:00 KST
    const eveningIso = new Date(kstMidnightUtcMs + 19 * 3600 * 1000).toISOString(); // 19:00 KST
    const yesterdayIso = new Date(kstMidnightUtcMs - 3600 * 1000).toISOString(); // prev KST day 23:00

    const addPost = sqlite.prepare("INSERT INTO posted_messages VALUES (?, ?, 'cap', ?, '[]', 0, ?, '')");
    addPost.run(1, "@HOTpang911", JSON.stringify([{ source: "toss_dealbago", deal_id: "toss_1" }]), nightIso);
    addPost.run(2, "@HOTpang911", JSON.stringify([{ mall: "toss", source: "whatdeal", deal_id: "w_2" }]), morningIso);
    addPost.run(3, "@HOTpang911", JSON.stringify([{ source: "toss_hotdealmoeum", deal_id: "toss_3" }]), eveningIso);
    addPost.run(4, "@HOTpang911", JSON.stringify([{ source: "arca", deal_id: "arca_4" }]), morningIso);
    addPost.run(5, "@HOTpang911", JSON.stringify([{ source: "toss_dealbago", deal_id: "toss_prev" }]), yesterdayIso);
    addPost.run(6, "@other", JSON.stringify([{ source: "toss_dealbago", deal_id: "toss_other" }]), morningIso);

    const hbKr = await (await req("/api/runner/heartbeat", "POST", {
      runner: "kr",
      ok: true,
      exit_stage: "done",
      queue_waiting: 2,
      toss_sent_today: 3,
      toss_night_sent: 1,
      ts: new Date(nowMs - 10 * 60 * 1000).toISOString(),
    })).json();
    assert.equal(hbKr.ok, true);
    assert.equal(hbKr.recovered, false);

    const hbStandby = await (await req("/api/runner/heartbeat", "POST", {
      runner: "kr_standby",
      ok: true,
      ts: new Date(nowMs - 5 * 60 * 1000).toISOString(),
    })).json();
    assert.equal(hbStandby.ok, true);

    const fo = await (await req("/api/runner/failover")).json();
    assert.equal(fo.ok, true);
    assert.equal(fo.kr_failover_active, false);
    assert.equal(fo.standby_alive, true);
    assert.ok(fo.stale_minutes >= 9 && fo.stale_minutes <= 12);
    assert.deepEqual(fo.d1_toss_counts, {
      today_sent: 3,
      night_sent: 1,
      last_ts: Math.floor(Date.parse(eveningIso) / 1000),
      slot_counts: { night: 1, morning: 1, evening: 1 },
    });

    // 3) Recovery clears kr_failover_state.active and sends ONE Korean DM with outage duration
    sqlite.prepare("INSERT OR REPLACE INTO channel_meta VALUES ('kr_failover_state', ?, ?)").run(
      JSON.stringify({
        active: true,
        activated_at: new Date(nowMs - 20 * 60 * 1000).toISOString(),
        last_kr_heartbeat_at: new Date(nowMs - 75 * 60 * 1000).toISOString(),
      }),
      new Date(nowMs).toISOString()
    );
    tgCalls.length = 0;
    const rec = await (await req("/api/runner/heartbeat", "POST", {
      runner: "kr",
      ok: true,
      ts: new Date(nowMs).toISOString(),
    })).json();
    assert.equal(rec.recovered, true);
    assert.equal(rec.failover_active, false);
    assert.equal(tgCalls.length, 1);
    assert.match(tgCalls[0].body.text, /자동 복구/);
    assert.match(tgCalls[0].body.text, /1시간 15분/);

    // Duplicate heartbeat does NOT re-send recovery DM
    tgCalls.length = 0;
    const rec2 = await (await req("/api/runner/heartbeat", "POST", { runner: "kr", ok: true })).json();
    assert.equal(rec2.recovered, false);
    assert.equal(tgCalls.length, 0);

    // 4) toss_api_error separate 12h cooldown alerts per code
    tgCalls.length = 0;
    const e1 = await (await req("/api/runner/heartbeat", "POST", { runner: "kr", ok: false, toss_api_error: "ACCESS_DENIED" })).json();
    const e1Dup = await (await req("/api/runner/heartbeat", "POST", { runner: "kr", ok: false, toss_api_error: "ACCESS_DENIED" })).json();
    const e2 = await (await req("/api/runner/heartbeat", "POST", { runner: "kr", ok: false, toss_api_error: "QUOTA_EXCEEDED" })).json();
    assert.equal(e1.toss_alert_sent, true);
    assert.equal(e1Dup.toss_alert_sent, false);
    assert.equal(e2.toss_alert_sent, true);
    assert.equal(tgCalls.length, 2);
    assert.ok(sqlite.prepare("SELECT value FROM channel_meta WHERE key = 'last_alert_toss_api_access_denied'").get());
    assert.ok(sqlite.prepare("SELECT value FROM channel_meta WHERE key = 'last_alert_toss_api_quota_exceeded'").get());

    // 5) Toss sales state validation, plaintext stripping, size limit
    assert.equal((await req("/api/toss/sales/state", "POST", "[]")).status, 400);
    assert.equal((await req("/api/toss/sales/state", "POST", JSON.stringify({ pad: "x".repeat(33000) }))).status, 413);
    const validHash = "abcdef0123456789abcdef0123456789";
    const saved = await (await req("/api/toss/sales/state", "POST", {
      notified_order_hashes: [validHash.toUpperCase(), validHash, "bad-id"],
      notified_order_product_ids: ["PLAIN-ORDER-123"],
      last_daily_report_date: "2026-12-30",
      month: "2026-12",
      month_milestone_step: 4,
      milestone_retry_pending: true,
      daily_summary_sent: { "2026-12-30": true, bad: true },
      month_milestone_sent: { "2026-12": 4 },
    })).json();
    assert.equal(saved.ok, true);
    assert.deepEqual(saved.state.notified_order_hashes, [validHash]);
    assert.equal("notified_order_product_ids" in saved.state, false);
    assert.equal(saved.state.last_daily_report_date, "2026-12-30");
    assert.equal(saved.state.month_milestone_step, 4);
    assert.deepEqual(saved.state.daily_summary_sent, { "2026-12-30": true });
    const loaded = await (await req("/api/toss/sales/state")).json();
    assert.deepEqual(loaded.state.notified_order_hashes, [validHash]);
    assert.equal(loaded.state.milestone_retry_pending, true);
  } finally {
    globalThis.fetch = origFetch;
    sqlite.close();
  }
});

test("handleGetActivePosts expands remote closure sources during KR failover and supports new sources", async () => {
  const f = closureFixture();
  try {
    f.add(401, [{ source: "etoland", source_url: "https://example.com/1", closed: false }], 10);
    f.add(402, [{ source: "hotdealmoeum", source_url: "https://example.com/2", closed: false }], 10);
    f.add(403, [{ source: "toss_etoland", source_url: "https://example.com/3", closed: false }], 10);
    f.add(404, [{ source: "toss_hotdealmoeum", source_url: "https://example.com/4", closed: false }], 10);
    f.add(405, [{ source: "ohmyget_rss", source_url: "https://example.com/5", closed: false }], 10);

    const localIds = (await f.active("&closure_order=local")).posts.map((p) => p.message_id).sort((a, b) => a - b);
    assert.deepEqual(localIds, [401, 402, 403, 404, 405]);

    const remoteNormal = (await f.active("&closure_order=remote")).posts.map((p) => p.message_id).sort((a, b) => a - b);
    assert.deepEqual(remoteNormal, [405]);

    f.sqlite.prepare("INSERT OR REPLACE INTO channel_meta VALUES ('kr_failover_state', ?, ?)").run(
      JSON.stringify({ active: true, activated_at: new Date().toISOString() }),
      new Date().toISOString()
    );
    const remoteFailover = (await f.active("&closure_order=remote")).posts.map((p) => p.message_id).sort((a, b) => a - b);
    assert.deepEqual(remoteFailover, [401, 402, 403, 404, 405]);
  } finally {
    f.sqlite.close();
  }
});

test("runScheduledDispatch: once-per-day maint, !ghToken watchdog, KR 55m failover, drought alerts, oracle alert", async () => {
  const sqlite = new DatabaseSync(":memory:");
  const origFetch = globalThis.fetch;
  const origDate = globalThis.Date;
  const tgCalls = [];
  let ghCalls = 0;
  let webhookGetCount = 0;
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.includes("/getWebhookInfo")) {
      webhookGetCount += 1;
      return new Response(JSON.stringify({ ok: true, result: { url: "https://hotpang-click.produckyou.workers.dev/telegram/webhook", allowed_updates: ["message", "callback_query", "chat_member", "message_reaction_count"] } }), { status: 200 });
    }
    if (u.includes("api.github.com")) {
      ghCalls += 1;
      return new Response(null, { status: 204 });
    }
    if (u.startsWith("https://api.telegram.org/")) {
      tgCalls.push({ u, body: init.body ? JSON.parse(init.body) : {} });
      return new Response(JSON.stringify({ ok: true, result: { message_id: 1 } }), { status: 200 });
    }
    throw new Error(`Unexpected fetch: ${u}`);
  };
  try {
    const db = createSqliteD1(sqlite);
    const baseEnv = {
      DB: db,
      CLICK_TRACKER_API_KEY: "sec-key",
      TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
      TELEGRAM_BOT_TOKEN: "123:tok",
      TELEGRAM_ADMIN_CHAT_ID: "999001",
      TELEGRAM_WEBHOOK_SECRET: "wh-sec",
    };

    // 1) Never false-alarm KR offline before any heartbeat exists
    await runScheduledDispatch(baseEnv, new Date("2026-12-30T05:05:00Z")); // 14:05 KST, missing GH token
    assert.equal(tgCalls.length, 1);
    assert.match(tgCalls[0].body.text, /GH_DISPATCH_TOKEN/);
    assert.equal(sqlite.prepare("SELECT value FROM channel_meta WHERE key = 'kr_failover_state'").get(), undefined);
    // Throttled within 12h
    tgCalls.length = 0;
    await runScheduledDispatch(baseEnv, new Date("2026-12-30T05:10:00Z"));
    assert.equal(tgCalls.length, 0);

    // 2) Daily maintenance runs ONCE per KST day at hour 4 even when :00 was missed
    const envWithGh = { ...baseEnv, GH_DISPATCH_TOKEN: "gh-tok" };
    webhookGetCount = 0;
    await runScheduledDispatch(envWithGh, new Date("2026-12-29T19:05:00Z")); // 2026-12-30 04:05 KST
    assert.equal(webhookGetCount, 1);
    await runScheduledDispatch(envWithGh, new Date("2026-12-29T19:10:00Z")); // 04:10 KST -> skip maint & quiet GH
    assert.equal(webhookGetCount, 1);
    assert.equal(ghCalls, 0);
    await runScheduledDispatch(envWithGh, new Date("2026-12-30T19:15:00Z")); // 2026-12-31 04:15 KST -> next day runs once
    assert.equal(webhookGetCount, 2);

    // 3) KR offline >= 55m triggers failover even when !ghToken AND during quiet hours (03:05 KST)
    sqlite.prepare("INSERT OR REPLACE INTO channel_meta VALUES ('kr_heartbeat', ?, ?)").run(
      JSON.stringify({ runner: "kr", ok: true, queue_waiting: 4, ts: "2026-12-30T17:05:00Z" }),
      "2026-12-30T17:05:00Z"
    );
    tgCalls.length = 0;
    await runScheduledDispatch(baseEnv, new Date("2026-12-30T18:05:00Z")); // 03:05 KST, 60m stale, no GH token
    const foRow = JSON.parse(sqlite.prepare("SELECT value FROM channel_meta WHERE key = 'kr_failover_state'").get().value);
    assert.equal(foRow.active, true);
    const krDm = tgCalls.find((c) => /KR Runner/.test(c.body.text));
    assert.ok(krDm);
    assert.match(krDm.body.text, /4건/);
    assert.match(krDm.body.text, /토스 딜은 잠시 중단/);

    // Standby alive changes Toss note
    sqlite.prepare("DELETE FROM channel_meta WHERE key = 'last_alert_kr_offline'").run();
    sqlite.prepare("INSERT OR REPLACE INTO channel_meta VALUES ('kr_standby_heartbeat', ?, ?)").run(
      JSON.stringify({ runner: "kr_standby", ok: true, ts: "2026-12-30T18:00:00Z" }),
      "2026-12-30T18:00:00Z"
    );
    tgCalls.length = 0;
    await runScheduledDispatch(envWithGh, new Date("2026-12-30T18:05:00Z"));
    const krDmStandby = tgCalls.find((c) => /KR Runner/.test(c.body.text));
    assert.ok(krDmStandby);
    assert.match(krDmStandby.body.text, /대기 서버가 정상/);

    // 4) Daytime (09:00-23:00 KST) 4h drought alerts for Coupang & Toss separately; silent at night
    const addPost = sqlite.prepare("INSERT INTO posted_messages VALUES (?, '@HOTpang911', 'cap', ?, '[]', 0, ?, '')");
    addPost.run(10, JSON.stringify([{ source: "arca", deal_id: "a1" }]), "2026-12-31T00:00:00Z"); // 09:00 KST
    addPost.run(11, JSON.stringify([{ source: "toss_dealbago", deal_id: "toss_1" }]), "2026-12-31T00:00:00Z");
    sqlite.prepare("DELETE FROM channel_meta WHERE key = 'last_alert_kr_offline'").run();
    tgCalls.length = 0;
    await runScheduledDispatch(envWithGh, new Date("2026-12-31T14:30:00Z")); // 23:30 KST (outside 09-23)
    assert.ok(!tgCalls.some((c) => /발송 공백/.test(c.body.text)));

    tgCalls.length = 0;
    await runScheduledDispatch(envWithGh, new Date("2026-12-31T05:00:00Z")); // 14:00 KST (5h drought)
    assert.ok(tgCalls.some((c) => /쿠팡 발송 공백/.test(c.body.text)));
    assert.ok(tgCalls.some((c) => /토스 발송 공백/.test(c.body.text)));
    assert.ok(sqlite.prepare("SELECT value FROM channel_meta WHERE key = 'last_alert_drought_coupang'").get());
    assert.ok(sqlite.prepare("SELECT value FROM channel_meta WHERE key = 'last_alert_drought_toss'").get());

    // 5) POST /api/channel/funnel enuri_health >= 5 & daytime Tier-1 streak >= 6 alert ONCE (12h cooldown)
    const fakeNowMs = Date.parse("2026-12-31T05:00:00Z"); // 14:00 KST
    globalThis.Date = class extends origDate {
      constructor(...args) {
        if (args.length === 0) super(fakeNowMs);
        else super(...args);
      }
      static now() { return fakeNowMs; }
    };
    const postFunnel = (body) =>
      worker.fetch(
        new Request("https://test.invalid/api/channel/funnel", {
          method: "POST",
          headers: { Authorization: "Bearer sec-key", "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }),
        envWithGh
      );
    tgCalls.length = 0;
    const fLow = await (await postFunnel({ runner: "kr", enuri_health: { blocked: 2, redesign_hits: 1 }, source_health: { dealbago: { empty_streak: 5 } } })).json();
    assert.equal(fLow.oracle_alert_sent, false);
    assert.equal(tgCalls.length, 0);

    const fHigh = await (await postFunnel({
      runner: "kr",
      enuri_health: { blocked: 3, redesign_hits: 2 },
      source_health: { dealbago: { empty_streak: 6, stale_streak: 0 } },
    })).json();
    assert.equal(fHigh.oracle_alert_sent, true);
    assert.equal(tgCalls.length, 1);
    assert.match(tgCalls[0].body.text, /에누리 시세 조회/);
    assert.match(tgCalls[0].body.text, /딜바고/);
    assert.ok(sqlite.prepare("SELECT value FROM channel_meta WHERE key = 'last_alert_oracle_health'").get());

    tgCalls.length = 0;
    const fCool = await (await postFunnel({ runner: "kr", enuri_health: { blocked: 9 } })).json();
    assert.equal(fCool.oracle_alert_sent, false);
    assert.equal(tgCalls.length, 0);
  } finally {
    globalThis.Date = origDate;
    globalThis.fetch = origFetch;
    sqlite.close();
  }
});

test("토스 실적 요약 API 인증·정제 및 관리자 전용 AI 없는 종합 분석기 3탭", async () => {
  const sqlite = new DatabaseSync(":memory:");
  sqlite.exec("CREATE TABLE channel_meta (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)");
  const env = {
    CLICK_TRACKER_API_KEY: "sec-key",
    TELEGRAM_ADMIN_CHAT_ID: "999001",
    TELEGRAM_BOT_TOKEN: "tok",
    DB: {
      prepare: (sql) => ({
        bind: (...args) => ({
          first: async () => sqlite.prepare(sql).get(...args) ?? null,
          all: async () => ({ results: sqlite.prepare(sql).all(...args) }),
          run: async () => sqlite.prepare(sql).run(...args),
        }),
      }),
    },
  };

  try {
    // 1) Auth & sanitize POST/GET /api/toss/perf-summary
    const unauth = await worker.fetch(new Request("https://test.invalid/api/toss/perf-summary"), env);
    assert.equal(unauth.status, 401);

    const postRes = await worker.fetch(
      new Request("https://test.invalid/api/toss/perf-summary", {
        method: "POST",
        headers: { Authorization: "Bearer sec-key", "Content-Type": "application/json" },
        body: JSON.stringify({
          date_kst: "2026-12-31",
          d7: { clicks: 70, orders: 13, gmv: 112585, expected_commission: 4746 },
          mtd: { clicks: 70, orders: 13, gmv: 112585, expected_commission: 4746, confirmed_commission: 0 },
          secret_leak: "must_be_dropped",
        }),
      }),
      env
    );
    assert.equal(postRes.status, 200);
    const postJson = await postRes.json();
    assert.equal(postJson.summary.d7.expected_commission, 4746);
    assert.equal("secret_leak" in postJson.summary, false);

    const getRes = await worker.fetch(
      new Request("https://test.invalid/api/toss/perf-summary", { headers: { Authorization: "Bearer sec-key" } }),
      env
    );
    const getJson = await getRes.json();
    assert.equal(getJson.summary.d7.clicks, 70);

    // 2) Format all 3 analyzer tabs deterministically
    const nowDt = new Date("2026-12-31T03:40:00Z"); // 12:40 KST
    const sample = {
      runners: {
        kr: { last_at: "2026-12-31T03:32:00Z", ok: true },
        gha: { last_at: "2026-12-31T03:36:00Z", ok: true },
        failover: { active: false, outage_minutes: 0 },
      },
      search_budget: { used_60m: 5, cap: 9, cooling_down: false },
      enuri_health: { calls: 10, blocked: 0, blocked_flag: false },
      member_stats: { count: 179, today_net: 2, this_7d_net: 10, prev_7d_net: 6 },
      toss_perf: {
        updated_at: "2026-12-31T03:30:00Z",
        d7: { clicks: 70, orders: 13, gmv: 112585, expected_commission: 4746 },
        mtd: { clicks: 70, orders: 13, gmv: 112585, expected_commission: 4746, confirmed_commission: 0 },
      },
      coupang_this_7d: { clicks: 80, orders: 11, gmv: 252090, commission: 7569 },
      coupang_prev_7d: { clicks: 90, orders: 8, gmv: 180000, commission: 5400 },
      posts: {
        this_7d: { total: 300, coupang: 80, toss: 220, closed: 20 },
        prev_7d: { total: 200, coupang: 140, toss: 60, closed: 30 },
        last_48h: { total: 90, coupang: 15, toss: 75 },
        last_24h: { total: 45, coupang: 2, toss: 43 },
        price_buckets_7d: { under_10k: 90, k10_30: 150, k30_100: 50, over_100k: 10 },
        time_slots_7d: { dawn: 50, morning: 80, day: 100, evening: 70 },
        by_category_7d: [{ category: "food", count: 150, closed: 15 }, { category: "living", count: 60, closed: 5 }],
        supply_48h_by_category: { food: 30, interior: 0 },
      },
      demand_by_category: [{ category: "interior", users: 7 }, { category: "food", users: 18 }],
      funnel: {
        today_runs: 20,
        today_sources: { lowchart: { found: 0, new: 0, passed: 0, blocked: 4 }, clien: { found: 0, new: 0, passed: 0, blocked: 0 } },
        this_7d_sources: { dealbago: { found: 5000, passed: 12 }, toss: { found: 900, passed: 180 } },
        this_7d_reasons: { low_discount: 300, stale_quote_wait: 100 },
      },
    };

    const sumTxt = formatAnalyzerTelegram(sample, { tab: "summary", nowDate: nowDt });
    assert.match(sumTxt, /종합 분석기 · 진단/);
    assert.match(sumTxt, /AI 미사용/);
    assert.match(sumTxt, /한국PC 🟢 8분 전/);
    assert.match(sumTxt, /쿠팡 수익.*7,569원/);
    assert.match(sumTxt, /토스 예상.*4,746원/);
    assert.match(sumTxt, /글당 수익/);
    assert.match(sumTxt, /할인율 미달/);

    const revTxt = formatAnalyzerTelegram(sample, { tab: "revenue", nowDate: nowDt });
    assert.match(revTxt, /수익·효율/);
    assert.match(revTxt, /쿠팡 vs 토스/);
    assert.match(revTxt, /13\.8%/); // coupang 11/80
    assert.match(revTxt, /18\.6%/); // toss 13/70
    assert.match(revTxt, /가격대별 발행/);
    assert.match(revTxt, /시간대별 발행/);
    assert.match(revTxt, /식품/);

    const funTxt = formatAnalyzerTelegram(sample, { tab: "funnel", nowDate: nowDt });
    assert.match(funTxt, /병목·수집/);
    assert.match(funTxt, /로우차트.*차단 4회/);
    assert.match(funTxt, /클리앙.*오늘 0건/);
    assert.match(funTxt, /인테리어: 알림 7명/);

    const kb = buildAnalyzerKeyboard("revenue");
    assert.equal(kb.inline_keyboard[0][1].text, "✓ 수익·효율");
    assert.equal(kb.inline_keyboard[1][0].callback_data, "analyzer:refresh:revenue");

    // 3) Non-admin user must be strictly blocked from analyzer command and callback
    const origFetch = globalThis.fetch;
    const tgCalls = [];
    globalThis.fetch = async (_url, init) => {
      tgCalls.push(JSON.parse(String(init?.body || "{}")));
      return new Response(JSON.stringify({ ok: true, result: { message_id: 1 } }), { status: 200 });
    };
    try {
      let queried = false;
      const fakeDbOps = {
        queryAnalyzerData: async () => { queried = true; return sample; },
        createOrUpdateAlert: async () => ({ ok: true, isNew: true, total: 1 }),
        listUserAlerts: async () => ({ alerts: [], prefs: {} }),
      };
      await handleTelegramUpdate(
        { message: { message_id: 1, chat: { id: 12345, type: "private" }, from: { id: 12345 }, text: "📉 종합 분석" } },
        env,
        "https://test.invalid",
        fakeDbOps
      );
      assert.equal(queried, false);
      assert.ok(!tgCalls.some((c) => /종합 분석기/.test(String(c.text || ""))));

      await handleTelegramUpdate(
        { callback_query: { id: "cb1", from: { id: 12345 }, data: "analyzer:summary", message: { message_id: 2, chat: { id: 12345, type: "private" } } } },
        env,
        "https://test.invalid",
        fakeDbOps
      );
      assert.equal(queried, false);
    } finally {
      globalThis.fetch = origFetch;
    }
  } finally {
    sqlite.close();
  }
});

test("구조 감사 회귀: price_basis 7일 하한, live_deals 파싱, deal_end_at 마감 자격, posts_24h/7d 완전집계, analyzer enuri/다건/세부토픽", async () => {
  const { isMeasuredBasis, isTossOwnMeasuredBasis } = await import("../src/price_basis.js");
  assert.equal(isMeasuredBasis("최근 12일 관측 중앙값"), true);
  assert.equal(isMeasuredBasis("14일 평균"), true);
  assert.equal(isMeasuredBasis("28일 평균"), true);
  assert.equal(isMeasuredBasis("최근 12일 관측 평균"), true);
  assert.equal(isMeasuredBasis("관측 평균"), true);
  assert.equal(isMeasuredBasis("자체 7일 관측 중앙값"), true);
  assert.equal(isTossOwnMeasuredBasis("자체 7일 관측 중앙값"), true);
  assert.equal(isMeasuredBasis("최근 3일 관측 중앙값"), false);
  assert.equal(isMeasuredBasis("3일 평균"), false);
  assert.equal(isMeasuredBasis("최근 5일 관측 평균"), false);
  assert.equal(isMeasuredBasis("자체 5일 관측 중앙값"), false);
  assert.equal(isTossOwnMeasuredBasis("자체 5일 관측"), false);
  assert.equal(isMeasuredBasis("30일 관측 중앙값(3일)"), false);

  const sqlite = new DatabaseSync(":memory:");
  try {
    sqlite.exec(`
      CREATE TABLE posted_messages(message_id INTEGER PRIMARY KEY, chat_id TEXT, caption TEXT, items_json TEXT,
        inline_kb_json TEXT, all_closed INTEGER, posted_at TEXT, last_checked_at TEXT);
      CREATE TABLE channel_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
      CREATE TABLE post_reactions(message_id INTEGER PRIMARY KEY, chat_id TEXT, total_count INTEGER,
        positive_count INTEGER, negative_count INTEGER, reactions_json TEXT, updated_at TEXT);
      CREATE TABLE links(code TEXT PRIMARY KEY, target_url TEXT, deal_id TEXT, product_id TEXT, source TEXT,
        title TEXT, sale_price INTEGER, discount_rate INTEGER, shipping_label TEXT, unit_info TEXT, created_at TEXT);
      CREATE TABLE category_subscriptions(chat_id TEXT, category TEXT, since TEXT);
      CREATE TABLE category_deliveries(id INTEGER PRIMARY KEY, chat_id TEXT, category TEXT, state TEXT, created_at INTEGER);
      CREATE TABLE keyword_alerts(id INTEGER PRIMARY KEY, chat_id TEXT, keyword TEXT, keyword_norm TEXT,
        max_price INTEGER, min_discount INTEGER, exclude_terms TEXT, hit_count INTEGER, last_notified_at TEXT, created_at TEXT);
      CREATE TABLE alert_prefs(chat_id TEXT PRIMARY KEY, paused INTEGER, quiet_night INTEGER);
      CREATE TABLE bot_sessions(chat_id TEXT PRIMARY KEY, state_json TEXT, updated_at TEXT);
      CREATE TABLE channel_stats(kst_date TEXT PRIMARY KEY, start_count INTEGER, latest_count INTEGER);
    `);
    const nowIso = new Date().toISOString();
    // 1) live_deals caption fallback parses "최근 12일 관측 중앙값 9,000원보다"
    sqlite.prepare(
      "INSERT INTO posted_messages VALUES (101, '@HOTpang911', ?, ?, '[]', 0, ?, '')"
    ).run(
      "🔥 <b>테스트 라면 10봉 · 6,300원</b>\n<blockquote><b>📢 고지</b></blockquote>\n<b>1️⃣ <a href=\"https://link.coupang.com/a/ramen12\">신라면 10봉</a></b>\n   📉<b>[최근 12일 관측 중앙값 9,000원보다 30% 저렴]</b> <b>6,300원</b> · 무료배송",
      JSON.stringify([
        {
          deal_id: "d101_a",
          product_id: "101",
          clean_title: "신라면 10봉",
          deeplink: "https://link.coupang.com/a/ramen12",
          sale_price: 6300,
          orig_price: 9000,
          discount_rate: 30,
          category: "food",
          source: "arca",
        },
        {
          deal_id: "d101_b",
          product_id: "102",
          clean_title: "크리넥스 화장지 30롤",
          deeplink: "https://link.coupang.com/a/tissue12",
          sale_price: 25000,
          orig_price: 35000,
          discount_rate: 28,
          category: "living",
          source: "arca",
        },
      ]),
      nowIso
    );
    // 2) Toss post with ends_today=0 and deal_end_at != ''
    sqlite.prepare(
      "INSERT INTO posted_messages VALUES (102, '@HOTpang911', '💙 [토스] 연장딜', ?, '[]', 0, ?, '')"
    ).run(
      JSON.stringify([
        {
          deal_id: "toss_102",
          mall: "toss",
          source: "toss_jirum",
          clean_title: "토스 과자 세트",
          deeplink: "https://toss.shopping/_m/EndAt102",
          sale_price: 12000,
          category: "food",
          review_score: 4.7,
          review_count: 200,
          ends_today: false,
          deal_end_at: new Date(Date.now() + 86400 * 1000).toISOString(),
        },
      ]),
      nowIso
    );
    // Subtopic demand (food.meal) should match item 1's inferred subtopic from multi-item post 101
    sqlite.prepare("INSERT INTO category_subscriptions VALUES ('u1', 'food.meal', ?), ('u2', 'food.meal', ?)").run(nowIso, nowIso);
    // Heartbeat carries enuri_health
    sqlite.prepare("INSERT INTO channel_meta VALUES ('kr_heartbeat', ?, ?)").run(
      JSON.stringify({ ok: true, ts: nowIso, enuri_health: { calls: 9, blocked: 4, blocked_flag: true } }),
      nowIso
    );
    // 320 older closed posts to verify LIMIT 300 truncation is gone
    const insOld = sqlite.prepare("INSERT INTO posted_messages VALUES (?, '@HOTpang911', '구글', ?, '[]', 1, ?, '')");
    const twoDaysAgo = new Date(Date.now() - 48 * 3600 * 1000).toISOString();
    for (let i = 0; i < 320; i += 1) {
      insOld.run(2000 + i, JSON.stringify([{ deal_id: `o${i}`, mall: "coupang", source: "arca", sale_price: 5000, category: "living" }]), twoDaysAgo);
    }

    const db = {
      prepare: (sql) => ({
        first: async () => sqlite.prepare(sql).get() || null,
        all: async () => ({ results: sqlite.prepare(sql).all() }),
        run: async () => {
          const r = sqlite.prepare(sql).run();
          return { meta: { changes: r.changes } };
        },
        bind: (...params) => ({
          first: async () => sqlite.prepare(sql).get(...params) || null,
          all: async () => ({ results: sqlite.prepare(sql).all(...params) }),
          run: async () => {
            const r = sqlite.prepare(sql).run(...params);
            return { meta: { changes: r.changes } };
          },
        }),
      }),
    };
    const env = {
      DB: db,
      TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911",
      CLICK_TRACKER_API_KEY: "api-sec",
      TELEGRAM_BOT_TOKEN: "123:test",
      TELEGRAM_ADMIN_CHAT_ID: "999001",
      TELEGRAM_WEBHOOK_SECRET: "wh-sec",
    };

    const { queryActiveChannelDeals } = await import("../src/live_deals.js");
    const activeDeals = await queryActiveChannelDeals(env, { hours: 24, limit: 20 });
    const ramenDeal = activeDeals.find((d) => d.deal_id === "d101_a");
    assert.ok(ramenDeal);
    assert.equal(ramenDeal.comparison_label, "최근 12일 관측 중앙값");

    const actRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/posts/active?hours=24&min_recheck_min=0&limit=10&closure_order=local", {
        headers: { Authorization: "Bearer api-sec" },
      }),
      env
    );
    const actJson = await actRes.json();
    assert.ok(actJson.posts.some((p) => p.message_id === 102), "deal_end_at != ''인 토스 글이 마감 점검 대상에 포함돼야 함");

    const statsRes = await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/admin/user-stats", {
        headers: { Authorization: "Bearer api-sec" },
      }),
      env
    );
    const statsJson = await statsRes.json();
    assert.equal(statsJson.posts_7d.posts, 322);
    assert.equal(statsJson.posts_7d.coupang_posts, 321);
    assert.equal(statsJson.posts_7d.toss_posts, 1);
    assert.equal(statsJson.posts_24h.posts, 2);
    assert.equal(statsJson.posts_24h.coupang_posts, 1);
    assert.equal(statsJson.posts_24h.toss_posts, 1);

    // 3) Admin webhook /analyzer reads enuri_health from heartbeat fallback, counts all items in multi-item flyer, and matches subtopic supply (food.meal)
    const origFetch = globalThis.fetch;
    const tgMsgs = [];
    globalThis.fetch = async (url, init) => {
      if (String(url).includes("/sendMessage")) tgMsgs.push(JSON.parse(String(init?.body || "{}")));
      return new Response(JSON.stringify({ ok: true, result: { message_id: 900 } }), { status: 200 });
    };
    try {
      await worker.fetch(
        new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
          method: "POST",
          headers: { "X-Telegram-Bot-Api-Secret-Token": "wh-sec", "Content-Type": "application/json" },
          body: JSON.stringify({
            update_id: 1,
            message: { message_id: 10, chat: { id: 999001, type: "private" }, from: { id: 999001 }, text: "📉 종합 분석" },
          }),
        }),
        env
      );
      await worker.fetch(
        new Request("https://hotpang-click.example.workers.dev/telegram/webhook", {
          method: "POST",
          headers: { "X-Telegram-Bot-Api-Secret-Token": "wh-sec", "Content-Type": "application/json" },
          body: JSON.stringify({
            update_id: 2,
            callback_query: { id: "cb_an", from: { id: 999001 }, data: "analyzer:funnel", message: { message_id: 900, chat: { id: 999001, type: "private" } } },
          }),
        }),
        env
      );
    } finally {
      globalThis.fetch = origFetch;
    }
    const allTxt = tgMsgs.map((m) => String(m.text || "")).join("\n");
    assert.match(allTxt, /에누리.*차단/);

    const anJson = await (await worker.fetch(
      new Request("https://hotpang-click.example.workers.dev/api/channel/funnel", {
        method: "POST",
        headers: { Authorization: "Bearer api-sec", "Content-Type": "application/json" },
        body: JSON.stringify({ runner: "kr", sources: { arca: { found: 1 } }, enuri_health: { calls: 12, blocked: 5, blocked_flag: true } }),
      }),
      env
    )).json();
    assert.equal(anJson.funnel.enuri_health.blocked, 5);
  } finally {
    sqlite.close();
  }
});

test("D1 인덱스 실행계획, 반응 60초 디바운스, 공백 경보 0건 몰 감지 검증", async () => {
  const schemaSql = readFileSync(new URL("../schema.sql", import.meta.url), "utf8");
  const sqlite = new DatabaseSync(":memory:");
  try {
    sqlite.exec(schemaSql);
    const planActive = sqlite.prepare(
      "EXPLAIN QUERY PLAN SELECT message_id FROM posted_messages WHERE all_closed = 0 AND posted_at >= '2027-01-01'"
    ).all().map((r) => r.detail).join(" | ");
    assert.match(planActive, /USING.*INDEX idx_posted_messages_active/);
    const planLinks = sqlite.prepare(
      "EXPLAIN QUERY PLAN SELECT code FROM links WHERE product_id = '123' ORDER BY created_at DESC LIMIT 1"
    ).all().map((r) => r.detail).join(" | ");
    assert.match(planLinks, /USING.*INDEX idx_links_product_created/);
    const planSubs = sqlite.prepare(
      "EXPLAIN QUERY PLAN SELECT category FROM category_subscriptions WHERE chat_id = '1'"
    ).all().map((r) => r.detail).join(" | ");
    assert.match(planSubs, /USING.*INDEX idx_cat_subs_chat/);
    const planDeliv = sqlite.prepare(
      "EXPLAIN QUERY PLAN DELETE FROM category_deliveries WHERE created_at < 1798000000000"
    ).all().map((r) => r.detail).join(" | ");
    assert.match(planDeliv, /USING.*INDEX idx_cat_deliv_created/);

    const db = {
      prepare(sql) {
        const stmt = sqlite.prepare(sql);
        return {
          bind(...args) {
            return {
              run: () => { const r = stmt.run(...args); return { meta: { changes: Number(r.changes || 0), last_row_id: Number(r.lastInsertRowid || 0) } }; },
              all: () => ({ results: stmt.all(...args) }),
              first: () => stmt.get(...args) || null,
            };
          },
          run: () => { const r = stmt.run(); return { meta: { changes: Number(r.changes || 0), last_row_id: Number(r.lastInsertRowid || 0) } }; },
          all: () => ({ results: stmt.all() }),
          first: () => stmt.get() || null,
        };
      },
      batch: (stmts) => stmts.map((s) => s.run()),
    };
    const now = new Date("2027-01-02T05:00:00Z"); // 14:00 KST (daytime)
    sqlite.prepare("INSERT INTO posted_messages VALUES (1, '@HOTpang911', 'c', ?, '[]', 0, ?, '')").run(
      JSON.stringify([{ deal_id: "arca_1", mall: "coupang", source: "arca" }]),
      new Date(now.getTime() - 30 * 60 * 1000).toISOString()
    );
    const tgCalls = [];
    const origFetch = globalThis.fetch;
    globalThis.fetch = async (url, init) => {
      if (String(url).includes("api.telegram.org")) {
        tgCalls.push(JSON.parse(String(init?.body || "{}")));
        return new Response(JSON.stringify({ ok: true, result: { message_id: 99 } }), { status: 200 });
      }
      return new Response("", { status: 204 });
    };
    try {
      await runScheduledDispatch(
        { DB: db, TELEGRAM_BOT_TOKEN: "tok", TELEGRAM_ADMIN_CHAT_ID: "999", TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911", GH_DISPATCH_TOKEN: "gh" },
        now
      );
    } finally {
      globalThis.fetch = origFetch;
    }
    assert.ok(tgCalls.some((c) => String(c.text || "").includes("[토스 발송 공백 알림]")));
  } finally {
    sqlite.close();
  }
});

test("옵션 A 골드박스 상단 분리·자정 만료·토스 기타 5건 분류 검증", async () => {
  // 1) 실측 토스 '기타' 5건 분류 교정 + 오분류 가드
  assert.equal(mapDisplayCategory("general", "슈틸루스터 무선 듀얼 빗고데기 1개"), "it");
  assert.equal(mapDisplayCategory("general", "테팔 IH 매직핸즈 컬렉션 트라이미 3P 세트 팬"), "living");
  assert.equal(mapDisplayCategory("general", "김소형원방 생강청 500ml 2개"), "food");
  assert.equal(mapDisplayCategory("general", "레오파드 호피 대용량 메이크업 파우치 P640 1개"), "beauty");
  assert.equal(mapDisplayCategory("general", "앱솔루트 시작부터 프리미엄 명작 1 800g 1개"), "food");
  assert.equal(mapDisplayCategory("general", "샘표 요리에센스 연두 순 320ml"), "food");
  assert.equal(mapDisplayCategory("general", "테팔 무선청소기 에어포스 360"), "it");

  assert.deepEqual(topicFor("general", "슈틸루스터 무선 듀얼 빗고데기 1개"), ["it", "it.home"]);
  assert.deepEqual(topicFor("general", "테팔 IH 매직핸즈 컬렉션 트라이미 3P 세트 팬"), ["living", "living.storage"]);
  assert.deepEqual(topicFor("general", "김소형원방 생강청 500ml 2개"), ["food", "food.coffee"]);
  assert.deepEqual(topicFor("general", "레오파드 호피 대용량 메이크업 파우치 P640 1개"), ["beauty", "beauty"]);
  assert.deepEqual(topicFor("general", "앱솔루트 시작부터 프리미엄 명작 1 800g 1개"), ["food", "food.dairy"]);
  assert.notEqual(topicFor("general", "샘표 요리에센스 연두 순 320ml")[0], "beauty");

  // 2) buildLiveBoardPayload: 오늘 골드박스 상단 분리·중복 제거·내부 링크·어제 골드박스 제외
  const nowDate = new Date("2027-01-02T06:00:00Z"); // 2027-01-02 15:00 KST
  const todayIso = "2027-01-02T00:30:00Z"; // 2027-01-02 09:30 KST
  const yesterdayIso = "2027-01-01T14:00:00Z"; // 2027-01-01 23:00 KST
  const envBase = { TELEGRAM_PUBLIC_CHANNEL_ID: "@HOTpang911", TELEGRAM_BOT_USERNAME: "coupang_deal_hub_bot" };
  const rawDeals = [
    {
      deal_id: "gb_today",
      product_id: "9001",
      title: "피지 모락셀라 세탁세제 코튼향",
      raw_title: "피지 모락셀라 세탁세제 코튼향",
      category: "living",
      sale_price: 15950,
      discount_rate: 0,
      source: "goldbox_auto",
      mall: "coupang",
      url: "https://link.coupang.com/a/gbToday",
      message_id: 2100,
      channel_post_url: "https://t.me/HOTpang911/2100",
      shipping_label: "로켓배송",
      posted_at: todayIso,
    },
    {
      deal_id: "gb_yday",
      product_id: "9002",
      title: "어제 골드박스 상품",
      raw_title: "어제 골드박스 상품",
      category: "living",
      sale_price: 9900,
      discount_rate: 0,
      source: "goldbox_auto",
      mall: "coupang",
      url: "https://link.coupang.com/a/gbYday",
      message_id: 2050,
      channel_post_url: "https://t.me/HOTpang911/2050",
      posted_at: yesterdayIso,
    },
    {
      deal_id: "reg_food",
      product_id: "9003",
      title: "코카콜라 오리지널 490ml 24개",
      raw_title: "코카콜라 오리지널 490ml 24개",
      category: "food",
      sale_price: 21990,
      orig_price: 30000,
      discount_rate: 27,
      source: "arca",
      mall: "coupang",
      url: "https://link.coupang.com/a/regFood",
      message_id: 2101,
      channel_post_url: "https://t.me/HOTpang911/2101",
      posted_at: todayIso,
    },
  ];
  const board = buildLiveBoardPayload(rawDeals, envBase, nowDate, { useV4: true });
  const gbIdx = board.text.indexOf("<b>🌟 오늘의 골드박스 (오늘 마감)</b>");
  const foodIdx = board.text.indexOf("<b>🥫 식품·음료</b>");
  assert.ok(gbIdx > 0, board.text);
  assert.ok(foodIdx > gbIdx, "골드박스 구역이 식품·음료보다 앞에 있어야 함");
  assert.equal(board.text.split("피지 모락셀라").length - 1, 1, "골드박스 항목 중복 노출 금지");
  assert.ok(!board.text.includes("어제 골드박스 상품"), "어제 골드박스 자동 제외");
  assert.equal(board.count, 2);
  assert.ok(board.text.includes("https://t.me/HOTpang911/2100"));
  assert.ok(!board.text.includes("link.coupang.com"));
  assert.ok(!board.text.includes("수수료를 제공받습니다"));
  assert.ok(!board.text.includes("[광고]"));
  assert.ok(board.hash.startsWith("idx11"));

  // 3) queryActiveChannelDeals: deal_end_at 만료, 어제 goldbox_auto, 어제 ends_today 제외 / 오늘 항목 유지
  const schemaSql = readFileSync(new URL("../schema.sql", import.meta.url), "utf8");
  const sqlite = new DatabaseSync(":memory:");
  try {
    sqlite.exec(schemaSql);
    const ins = sqlite.prepare(
      "INSERT INTO posted_messages VALUES (?, '@HOTpang911', 'c', ?, '[]', 0, ?, '')"
    );
    ins.run(3001, JSON.stringify([{
      deal_id: "gb_ok", product_id: "3001", source: "goldbox_auto", mall: "coupang",
      clean_title: "오늘 골드박스", deeplink: "https://link.coupang.com/a/gbOk",
      sale_price: 12000, ends_today: true, deal_end_at: "2027-01-02T23:59:59+09:00", closed: false,
    }]), todayIso);
    ins.run(3002, JSON.stringify([{
      deal_id: "gb_old", product_id: "3002", source: "goldbox_auto", mall: "coupang",
      clean_title: "어제 골드박스", deeplink: "https://link.coupang.com/a/gbOld",
      sale_price: 12000, closed: false,
    }]), yesterdayIso);
    ins.run(3003, JSON.stringify([{
      deal_id: "toss_exp", product_id: "3003", source: "toss_jirum", mall: "toss",
      clean_title: "만료 토스딜", deeplink: "https://toss.shopping/_m/exp1",
      sale_price: 8900, deal_end_at: "2027-01-02T14:00:00+09:00", closed: false,
    }]), todayIso);
    ins.run(3004, JSON.stringify([{
      deal_id: "toss_yday", product_id: "3004", source: "toss_jirum", mall: "toss",
      clean_title: "어제 오늘만할인 토스", deeplink: "https://toss.shopping/_m/yday1",
      sale_price: 8900, ends_today: true, deal_end_at: "", closed: false,
    }]), yesterdayIso);
    ins.run(3005, JSON.stringify([{
      deal_id: "toss_ok", product_id: "3005", source: "toss_jirum", mall: "toss",
      clean_title: "진행중 토스딜", deeplink: "https://toss.shopping/_m/ok1",
      sale_price: 8900, ends_today: true, deal_end_at: "2027-01-02T23:59:59+09:00", closed: false,
    }]), todayIso);

    const db = {
      prepare(sql) {
        const stmt = sqlite.prepare(sql);
        return {
          bind(...args) {
            return {
              all: () => ({ results: stmt.all(...args) }),
              first: () => stmt.get(...args) || null,
            };
          },
          all: () => ({ results: stmt.all() }),
          first: () => stmt.get() || null,
        };
      },
    };
    const active = await queryActiveChannelDeals(
      { DB: db, ...envBase },
      { hours: 24, limit: 20, nowMs: nowDate.getTime() }
    );
    const ids = active.map((d) => d.deal_id).sort();
    assert.deepEqual(ids, ["gb_ok", "toss_ok"]);
  } finally {
    sqlite.close();
  }
});


