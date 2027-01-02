import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import deal_algorithms as alg
import flyer_renderer as fr
import price_history as ph
import push_deals
import it_market
from PIL import Image


def setUpModule():
    """로컬 .env가 있어도 테스트용 상품·알림·발송 이력을 운영에 기록하지 않는다."""
    unittest.enterModuleContext(patch.dict(os.environ, {"DISABLE_LIVE_CLICK_TRACKER": "1"}))
    tmp = Path(unittest.enterModuleContext(tempfile.TemporaryDirectory()))
    paths = {key: str(tmp / key) for key in ("PRICE_DB_FILE", "SEEN_FILE", "QUEUE_FILE", "OCR_CACHE_FILE", "QUOTA_FILE")}
    unittest.enterModuleContext(patch.multiple(push_deals, **paths))


class ItMarketTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 13, 10, tzinfo=push_deals.KST)
        self.key = "pid:1234:vid:56"

    def test_exact_thresholds_and_low(self):
        for base, rate, save in [(49999, 20, 3000), (50000, 15, 10000),
                                  (299999, 15, 10000), (300000, 10, 30000),
                                  (999999, 10, 30000), (1000000, 8, 70000)]:
            with self.subTest(base=base):
                self.assertEqual(it_market.minimums(base), (rate, save))
                price = base - max(save, (base * rate + 99) // 100)
                self.assertFalse(it_market.reject_reason(base, price, price))
                self.assertTrue(it_market.reject_reason(base, price, price + 1))
        self.assertEqual(it_market.reject_reason(350450, 339480, 319000), "it_rate")
        self.assertEqual(it_market.reject_reason(55000, 46000, 46000), "it_savings")
        self.assertEqual(it_market.reject_reason(10000, 7400, 7400), "it_savings")
        self.assertFalse(it_market.reject_reason(500000, 450000, 450000))
        self.assertFalse(it_market.reject_reason(1200000, 1100000, 1100000))
        self.assertEqual(it_market.reject_reason(1200000, 1135000, 1135000), "it_rate")
        self.assertFalse(it_market.reject_reason(100000, 70000, 72100))
        self.assertEqual(it_market.reject_reason(100000, 70000, 72101), "it_above_low")

    def test_measured_days_exclude_seeds_other_options_shipping_and_today(self):
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "market.db"))
            for n in range(-1, 11):
                for key, ship, source in [(self.key, "free", "chart_seed" if n > 6 else "direct_tracker"),
                                          (self.key, "wow_free", "direct_tracker"),
                                          ("pid:1234:vid:57", "free", "direct_tracker")]:
                    db.record_observation(key, "1234", 100000, 100000, shipping_type=ship,
                                          source=source, now=self.now - timedelta(days=n))
            with patch.object(it_market, "external_snapshot", return_value=([], 0)) as external:
                args = db, self.key, "9", "free", 75000, self.now, None
                self.assertEqual(it_market.verify(*args, require_quote=False)[1], "it_no_market")
                external.assert_called_once()
                db.record_observation(self.key, "1234", 100000, 100000, shipping_type="free",
                                      source="direct_tracker", now=self.now - timedelta(days=11))
                proof, reason = it_market.verify(*args, require_quote=False)
                self.assertFalse(reason)
                self.assertEqual((proof["base"], proof["days"]), (100000, 7))
                external.assert_called_once()

    def test_external_option_shipping_and_condition_guard(self):
        for title in ("다이슨 스팟앤스크럽 Ai 로봇 청소기", "필립스 토스터기"):
            self.assertEqual(ph.classify_deal_category(title), "it")
            self.assertEqual(ph.classify_broad_field(title), "it")
        self.assertNotEqual(ph.classify_deal_category("로봇 청소기 리필 필터 3개"), "it")
        url = "https://dealbago.com/coupang/1234?opt=56"
        product = {"@type": "Product", "offers": {"priceCurrency": "KRW", "availability": "InStock",
                   "price": 74000, "url": url}}
        history = [{"price": 100000, "observedAt": (self.now - timedelta(days=n)).isoformat()}
                   for n in range(1, 9)]
        page = ('<div><h1>상품</h1>로켓배송</div>'
                '<a href="https://www.coupang.com/vp/products/1234?itemId=9&vendorItemId=56">보기</a>'
                f'<script type="application/ld+json">{json.dumps(product)}</script>'
                '<script>' + json.dumps({"history": history}) + '</script>')
        def verify(key=self.key, iid="9", shipping="wow_free", price=74000):
            return it_market.verify(None, key, iid, shipping, price, self.now, lambda _: page,
                                    require_quote=True)[1]
        self.assertFalse(verify())
        self.assertEqual(verify("pid:1234:vid:57"), "it_quote")
        self.assertEqual(verify(iid="10"), "it_quote")
        self.assertEqual(verify(shipping="free"), "it_quote")
        self.assertEqual(verify(price=64000), "it_quote")
        page = page.replace("InStock", "OutOfStock")
        self.assertEqual(verify(), "it_quote")

    def test_recheck_before_publication_and_breaking(self):
        points = [[(self.now.date() - timedelta(days=i)).isoformat(), 100000] for i in range(7, 0, -1)]
        proof = dict(key=self.key, date=self.now.date().isoformat(), base=100000,
                     low=100000, days=7, shipping="free", points=points)
        item = dict(category="it", source="direct_tracker", product_id="1234", option_key=self.key,
                    orig_price=100000, sale_price=80000, discount_rate=20, it_market=proof,
                    shipping_type="free", shipping_label="무료배송")
        def refresh(probe, _):
            probe["verified_live_price"] = 85001
        recheck_item = {**item, "sale_price": 85000, "discount_rate": 15}
        with patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **_: b), \
             patch.object(push_deals, "_refresh_posted_price", side_effect=refresh):
            self.assertEqual(push_deals._filter_surviving_queue_items([recheck_item], self.now), [])
        self.assertFalse(it_market.eligible({**item, "it_market": None}, self.now))
        self.assertFalse(it_market.eligible(item, self.now + timedelta(days=1)))
        self.assertFalse(it_market.breaking(item, "추천 50"))
        self.assertTrue(it_market.breaking({**item, "sale_price": 70000}, ""))
        self.assertTrue(it_market.breaking({**item, "sale_price": 600000,
                        "it_market": {**proof, "base": 750000, "low": 610000}}, ""))
        proof["low90"] = 81000
        self.assertFalse(it_market.breaking(item, ""))
        self.assertTrue(it_market.breaking(item, "추천 50"))


class DealAlgorithmsTests(unittest.TestCase):
    def setUp(self):
        self._orig_blocked_sources = set(push_deals._RUN_BLOCKED_SOURCES)
        push_deals._RUN_BLOCKED_SOURCES.clear()

    def tearDown(self):
        push_deals._RUN_BLOCKED_SOURCES.clear()
        push_deals._RUN_BLOCKED_SOURCES.update(self._orig_blocked_sources)

    def test_full_remote_slot_does_not_discard_eleven_local_candidates(self):
        # 12월 10일 오전과 같은 13건 중 2건 기발송, 나머지 11건의 회차별 발송을 재현한다.
        now = datetime(2026, 12, 10, 8, 3, tzinfo=push_deals.KST)
        ts = int(now.timestamp())
        rows = [{"deal_id": f"fixture_{i}", "product_id": str(12000 + i),
                 "source": "arca", "sale_price": 3500 if i != 2 else 87710,
                 "category": "food", "discount_rate": 30, "queued_at": ts - 60,
                 "collection_run": str(i // 4)} for i in range(13)]
        batches = []

        def send(batch, quota, **kwargs):
            self.assertEqual(len({it["collection_run"] for it in batch}), 1)
            batches.append([it["deal_id"] for it in batch])
            return len(batch), False

        with patch.object(push_deals, "save_flyer_queue"), \
             patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
             patch.object(push_deals, "_count_d1_slot_posts_sent", return_value=(2, 2, {"food", "living"})) as slots, \
             patch.object(push_deals, "_send_and_record_flyer_batch", side_effect=send):
            push_deals._remove_published_from_queue(rows, {"fixture_0", "fixture_1"})
            self.assertEqual(push_deals.flush_flyer_queue(rows, {}, now, ts), 11)
        slots.assert_not_called()
        self.assertEqual([len(batch) for batch in batches], [2, 4, 4, 1])
        self.assertEqual(len(set(sum(batches, []))), 11)
        self.assertEqual(rows, [])

    def test_purchase_signals_distinguish_orders_cancels_and_trigger_products(self):
        def item(order, pid, tag, gmv=8000):
            return {"orderId": order, "productId": pid, "productName": "농심 신라면 5봉",
                    "categoryName": "식품", "ctag": tag, "gmv": gmv}

        first = item(1, 1001, 5000)
        one = push_deals._build_purchase_profile([first, first, item(1, 1002, 5000)], [])
        self.assertEqual(one["products"]["1001"]["count"], 1)
        self.assertFalse(one["repeat_triggers"])
        self.assertFalse(one["top_fields"])

        rows = [first, item(2, 1002, 5000), item(3, 1003, 1003), item(4, 1004, 1004, 0),
                item(5, 1005, 1005), item(5, 1006, 1006), item(6, 1007, 1007)]
        profile = push_deals._build_purchase_profile(rows, [{"orderId": 5, "productId": 1005}, {"orderId": 6}])
        self.assertEqual(profile["top_fields"], {"food"})
        self.assertEqual(profile["direct_products"], {"1003", "1006"})
        self.assertEqual(profile["repeat_triggers"], {"5000": 2})
        self.assertEqual(set(profile["products"]), {"1001", "1002", "1003", "1006"})

        def score(pid):
            return alg.compute_demand_and_conversion_bonus(
                {"product_id": pid, "sale_price": 8500, "broad_field": "food"}, conversion_profile=profile)
        self.assertGreater(score(1003), score(5000))
        self.assertGreater(score(5000), score(1005))

    def test_run_demand_cached_and_fails_closed_without_leaking_orders(self):
        now = datetime(2026, 12, 12, 12, tzinfo=push_deals.KST)
        demand = push_deals._RunDemand(now)
        data = [{"orderId": "private-id", "productId": 1001, "productName": "커피", "gmv": 9000}]
        with patch.object(push_deals, "_RUN_DEMAND", demand), \
             patch.object(push_deals, "fetch_admin_user_stats", return_value={"demand_by_field": {"food": 10}}) as stats, \
             patch.object(push_deals.coupang_api, "get_order_report", return_value={"rCode": "0", "data": data}) as orders, \
             patch.object(push_deals.coupang_api, "get_cancel_report", side_effect=ValueError("private-id")) as cancels, \
             self.assertLogs(push_deals.logger, level="WARNING") as logs:
            for _ in range(3):
                push_deals._score_flyer_item({"clean_title": "커피", "broad_field": "food", "sale_price": 7000})
            self.assertEqual(demand.purchases(), {})
            self.assertIsNone(demand.orders)
        orders.assert_called_once_with(start_date="20261129", end_date="20261212")
        stats.assert_called_once()
        cancels.assert_called_once()
        self.assertNotIn("private-id", str(logs.output))

    def test_order_seeds_share_two_searches_and_reject_wrong_trigger_option(self):
        now = datetime(2026, 12, 12, 12, tzinfo=push_deals.KST)
        orders = [{"orderId": oid, "productId": 1001, "productName": "생수", "ctag": 2002, "gmv": 9000}
                  for oid in (1, 2)]
        def result(pid, vid):
            return {"productId": pid, "productName": "생수 2L 6개", "productPrice": 8000,
                    "isRocket": True, "productUrl": f"https://link.coupang.com/re/AFFSDP?pageKey={pid}&itemId=1&vendorItemId={vid}"}

        demand = push_deals._RunDemand(now)
        push_deals._reset_search_api_budget()
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(push_deals, "_RUN_DEMAND", demand), \
             patch.object(push_deals, "_read_purchase_reports", return_value=(orders, [])) as reports, \
             patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "lookup_link_sources_by_product_ids", return_value={
                 "2002": {"title": "삼다수 무라벨", "option_key": "pid:2002:vid:55"}}) as lookup, \
             patch.object(push_deals.coupang_api, "search_products", return_value={"rCode": "0", "data": [
                 result(1001, 11), result(2002, 33), result(2002, 55)]}) as search:
            db = ph.PriceHistoryDB(str(Path(tmp) / "demand.db"))
            seen = set()
            demand.purchases()
            summary = push_deals.sync_purchased_products_to_watchlist(seen, db, now_dt=now)
            self.assertEqual(summary["seeded"], 2)
            self.assertEqual(search.call_count, 2)
            reports.assert_called_once()
            lookup.assert_called_once_with(["2002"])
            watched = db.list_due_tracked_items(now=now)
            self.assertEqual([(x["option_key"], x["priority"]) for x in watched],
                             [("pid:1001:vid:11", 9), ("pid:2002:vid:55", 8)])
            self.assertEqual(seen, {"order_seed_20261212_s2"})

    def test_cached_sales_notification_respects_four_days_and_keeps_totals_out_of_logs(self):
        now = datetime.now(push_deals.KST)
        demand = push_deals._RunDemand(now)
        demand.orders = [{"date": (now - timedelta(days=age)).strftime("%Y%m%d"), "orderId": 99000 + age,
                          "productId": 1001, "productName": f"시험상품{age}", "gmv": 12345, "commission": 371}
                         for age in (1, 3, 4)]
        state = {"month": now.strftime("%Y%m"), "month_milestone_step": 0, "notified_order_hashes": ["old"]}
        with patch.object(push_deals, "_RUN_DEMAND", demand), \
             patch.object(push_deals, "SALES_BATCH_QUIET_SECONDS", 0), \
             patch.object(push_deals.coupang_api, "get_order_report") as api, \
             patch.object(push_deals.coupang_api, "get_commission_report", return_value={"data": []}), \
             patch.object(push_deals, "load_sales_tracker", return_value=state), \
             patch.object(push_deals, "save_sales_tracker"), patch.object(push_deals, "ADMIN_CHAT_ID", "999001"), \
             patch.object(push_deals, "lookup_link_sources_by_product_ids", return_value={}), \
             patch.object(push_deals, "send_telegram", return_value=True) as send, \
             self.assertLogs(push_deals.logger, level="INFO") as logs:
            push_deals.check_and_notify_sales()
        api.assert_not_called()
        self.assertIn("시험상품1", str(send.call_args))
        self.assertIn("시험상품3", str(send.call_args))
        self.assertNotIn("시험상품4", str(send.call_args))
        self.assertNotIn("24,690", str(logs.output))
        self.assertNotIn("시험상품", str(logs.output))

    def test_watchlist_priority_lifetime_and_extra_verified_matches(self):
        now = datetime(2026, 12, 12, 12, tzinfo=push_deals.KST)
        push_deals._reset_search_api_budget()
        with tempfile.TemporaryDirectory() as tmp, patch.object(push_deals, "save_seen"):
            db = ph.PriceHistoryDB(str(Path(tmp) / "watch.db"))
            key = "pid:2002:vid:55"
            db.upsert_tracked_item(key, "2002", "주방 세제", "주방세제", source="order_winner",
                                   priority=9, ttl_days=45, now=now)
            db.upsert_tracked_item(key, "2002", "주방 세제", "다른 키워드", source="catbest_shadow",
                                   priority=3, ttl_days=14, now=now)
            first = db.list_due_tracked_items(now=now)[0]
            self.assertEqual((first["source"], first["search_query"]), ("order_winner", "주방세제"))
            self.assertEqual(first["expires_at"], (now + timedelta(days=45)).isoformat())
            self.assertEqual(db.list_due_tracked_items(limit=0, now=now), [])
            db.upsert_tracked_item("pid:3003:vid:66", "3003", "주방 세제", "세제", priority=1, now=now)
            rows = [{"productId": pid, "productName": "주방 세제", "productPrice": 7000,
                     "isFreeShipping": True, "productUrl": f"https://link.coupang.com/re/AFFSDP?pageKey={pid}&itemId=1&vendorItemId={vid}"}
                    for pid, vid in ((2002, 55), (3003, 22), (3003, 66), (4004, 77))]
            with patch.object(push_deals.coupang_api, "search_products", return_value={"rCode": "0", "data": rows}) as search, \
                 patch.object(push_deals, "DIRECT_TRACKER_RECHECK_PER_SLOT", 1):
                r = push_deals.run_direct_coupang_price_tracker(set(), db, now_dt=now, alerts_cache=[])
            self.assertEqual((r["recheck_matched"], r["recheck_extra"], r["price_ok"], r["queued"]), (1, 1, 2, 0))
            search.assert_called_once()
            self.assertEqual(db.list_due_tracked_items(now=now), [])
            later = now + timedelta(days=46)
            db.upsert_tracked_item(key, "2002", "주방 세제", "새 검색", source="catbest_shadow", priority=3, now=later)
            self.assertEqual(db.list_due_tracked_items(now=later)[0]["priority"], 3)

    def test_everyday_seed_observes_low_price_only_for_matching_product(self):
        stats = {"demand_by_field": {"food": 13, "living": 10}, "supply_48h_by_field": {"food": 11, "living": 1}}
        profile = {"top_fields": {"food", "living"}}
        self.assertEqual(push_deals._everyday_query(0, stats, {}), "")
        self.assertEqual(push_deals._everyday_query(0, stats, profile), "크리넥스 화장지")
        self.assertEqual(len({push_deals._everyday_query(t, stats, profile) for t in range(10)}), 10)
        now = datetime(2026, 12, 12, 10, tzinfo=push_deals.KST)
        demand = push_deals._RunDemand(now)
        demand.profile = profile
        demand.stats = stats
        push_deals._reset_search_api_budget()
        def search(query, **kwargs):
            return {"rCode": "0", "data": [{"productName": name, "productId": pid, "productPrice": 4500,
                    "isRocket": True, "productUrl": f"https://link.coupang.com/re/AFFSDP?pageKey={page}&itemId=1&vendorItemId=11"}
                    for name, pid, page in [(query, 1001, 1001), ("무관한 제품", 1002, 1002), (query, 1003, 9999)]]}

        with tempfile.TemporaryDirectory() as tmp, patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "_RUN_DEMAND", demand), patch.object(push_deals, "HIGH_TICKET_SEED_DELAY_SEC", 0), \
             patch.object(push_deals.coupang_api, "search_products", side_effect=search) as api:
            db = ph.PriceHistoryDB(str(Path(tmp) / "everyday.db"))
            rows = []
            push_deals.run_high_ticket_seed_observe(set(), db, now_dt=now, alerts_cache=[{"keyword": f"키워드{i}"} for i in range(6)], observed_rows=rows)
            self.assertEqual(api.call_count, 2)
            self.assertIn(api.call_args_list[0].args[0], sum(push_deals.EVERYDAY_QUERIES.values(), ()))
            self.assertTrue(api.call_args_list[1].args[0].startswith("키워드"))
            self.assertEqual([row["productId"] for row in rows], [1001])

    def test_expired_arca_image_renews_only_the_original_file(self):
        url = "https://ac.arca.live/images/case.jpg"
        item = {"source": "arca", "source_url": "https://arca.live/b/hotdeal/123", "img_url": url + "?expires=100"}
        valid = url + "?expires=300&key=new"
        with patch.object(push_deals, "parse_arcalive_detail", return_value={"ocr_img_urls": [
            "https://ac.arca.live/other.jpg?expires=300", url + "?expires=110", valid
        ]}) as detail:
            push_deals._refresh_expired_arca_image(item, 150)
            self.assertEqual(item["img_url"], valid)
            push_deals._refresh_expired_arca_image(item, 155)
            detail.assert_called_once_with(item["source_url"])
        with patch.object(push_deals, "parse_arcalive_detail", return_value={"ocr_img_urls": []}):
            push_deals._refresh_expired_arca_image(item, 320)
            self.assertEqual(item["img_url"], valid)

    def test_expired_arca_image_renews_via_main_img_url_when_ocr_list_empty(self):
        url = "https://ac.arca.live/images/main.jpg"
        item = {"source": "arca", "source_url": "https://arca.live/b/hotdeal/456", "img_url": url + "?expires=100"}
        valid = url + "?expires=500&key=new"
        with patch.object(push_deals, "parse_arcalive_detail", return_value={"img_url": valid, "ocr_img_urls": []}):
            push_deals._refresh_expired_arca_image(item, 150)
        self.assertEqual(item["img_url"], valid)

    def test_verified_direct_drop_keeps_item_id_and_lowchart_bar_summary(self):
        now = datetime(2026, 12, 12, 7, 0, tzinfo=push_deals.KST)
        summary = {"highest": 25000, "mean": 17690, "lowest": 17450, "is_lowest": True}
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "keep_meta.db"))
            queue = []
            with patch.object(push_deals, "register_tracked_link", return_value="https://link.coupang.com/a/x1"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "_enqueue_immediate_category_dm"), \
                 patch.object(push_deals, "is_quiet_hours", return_value=True):
                ok = push_deals._enqueue_verified_direct_drop(
                    {
                        "deal_id": "direct_20261212_pid:7842509309:vid:90782940182",
                        "product_id": "7842509309",
                        "item_id": "18037772796",
                        "option_key": "pid:7842509309:vid:90782940182",
                        "source": "direct_tracker",
                        "clean_title": "리솔라 멸균 우유 1L 12개", "is_rocket": True,
                        "sale_price": 13600,
                        "shipping_type": "wow_free",
                        "shipping_label": "와우 무료배송",
                        "deeplink": "https://link.coupang.com/a/x1",
                    },
                    {
                        "tier": "verified_5d",
                        "base_price": 17690,
                        "drop_pct": 23,
                        "distinct_days": 3,
                        "price_range_summary": summary,
                        "external_chart": {"coupang_url": "https://www.coupang.com/vp/products/7842509309",
                                           "baseline_source": "lowchart", "comparison_price": 17690, "observed_min": 13600},
                    },
                    set(),
                    queue,
                    now_dt=now,
                    price_db=db,
                )
            self.assertTrue(ok)
            self.assertEqual(queue[0]["item_id"], "18037772796")
            self.assertEqual(queue[0]["price_range_summary"], summary)

    def test_pending_publication_has_search_budget_before_background_collection(self):
        with patch.object(push_deals, "COUPANG_SEARCH_BUDGET_PER_RUN", 2), patch.object(
            push_deals, "_SEARCH_API_CALLS_THIS_RUN", 0
        ), patch.object(push_deals, "_SEARCH_API_RESERVED_FOR_PUBLICATION", 0):
            push_deals._reserve_publication_lookups([{"source": "direct_tracker"}, {"source": "arca"}])
            self.assertTrue(push_deals._consume_search_api_budget("seed:1"))
            self.assertFalse(push_deals._consume_search_api_budget("seed:2"))
            self.assertTrue(push_deals._consume_search_api_budget("quote:1"))
            self.assertFalse(push_deals._consume_search_api_budget("quote:2"))

    def test_immediate_publication_groups_only_the_same_collection_run(self):
        now = datetime(2026, 12, 12, 14, 15, tzinfo=push_deals.KST)
        ts = int(now.timestamp())
        items = [
            dict(deal_id=str(n), queued_at=ts, discount_rate=50, hotdeal_score=80,
                 collection_run=run, source="arca")
            for n, run in enumerate(["", "", "older", "current", "current", "current", "current", "current"])
        ]
        items[2]["source"] = "dealbago"
        batches = []

        def send(batch, quota, **kwargs):
            batches.append([item["deal_id"] for item in batch])
            return len(batch), False

        with patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **kw: b), patch.object(
            push_deals, "_fetch_dealbago_live_price", side_effect=[0, 7000]
        ), patch.object(push_deals, "_send_and_record_flyer_batch", side_effect=send), patch.object(push_deals, "save_flyer_queue"):
            self.assertEqual(push_deals.flush_flyer_queue(items, {}, now, ts), 7)
            self.assertEqual(batches, [["0"], ["1"], ["3", "4", "5", "6"], ["7"]])
            self.assertEqual([i["deal_id"] for i in items], ["2"])
            self.assertEqual(push_deals.flush_flyer_queue(items, {}, now + timedelta(minutes=5), ts + 300), 1)
            self.assertEqual(batches[-1], ["2"])
            self.assertEqual(items, [])

    def test_verified_items_stay_together_after_other_candidates_fail(self):
        now = datetime(2026, 12, 12, 14, 15, tzinfo=push_deals.KST)
        ts = int(now.timestamp())
        items = [
            dict(deal_id=str(n), collection_run="one" if n < 5 else "two", source="dealbago",
                 discount_rate=50, hotdeal_score=100-n, orig_price=10000, sale_price=5000, queued_at=ts)
            for n in range(6)
        ]
        quotes = [5000, 0, 7500, 10000, 5000, 5000]
        batches = []

        def send(batch, quota, **kwargs):
            batches.append([item["deal_id"] for item in batch])
            return len(batch), False

        with patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **kw: b), patch.object(
            push_deals, "_fetch_dealbago_live_price", side_effect=lambda item: quotes[int(item["deal_id"])]
        ), patch.object(push_deals, "_send_and_record_flyer_batch", side_effect=send), patch.object(push_deals, "save_flyer_queue"):
            self.assertEqual(push_deals.flush_flyer_queue(items, {}, now, ts), 3)
        self.assertEqual(batches, [["0", "4"], ["5"]])
        self.assertEqual([item["deal_id"] for item in items], ["1"])

    def test_tool_search_uses_existing_slot_and_observes_only_identified_tools(self):
        now = datetime(2026, 12, 11, 14, tzinfo=push_deals.KST)
        keyword = "보쉬 전동드릴"
        tool_title = "보쉬 GSB 18V-25 해머 전동드릴 + 2.0Ah 배터리 + 액세서리 세트"

        def make_row(pid, title, **changes):
            return {
                "productId": pid, "productName": title, "productPrice": 72_000,
                "productUrl": f"https://link.coupang.com/re/AFFSDP?pageKey={pid}&itemId=1&vendorItemId={pid}9",
                "isRocket": False, "isFreeShipping": True, **changes,
            }

        rows = [
            make_row(101, "보쉬 전동드릴 배터리 + 충전기 세트"),
            make_row(102, tool_title + " 본체 미포함"),
            make_row(103, tool_title, isFreeShipping=False),
            make_row(104, tool_title, productUrl="https://link.coupang.com/a/test"),
        ]
        rows.extend(make_row(pid, tool_title) for pid in range(105, 111))

        def search(query, limit, sub_id):
            return {"data": {"productData": rows[:limit] if query == keyword else []}}

        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "tool.db"))
            seen = set()
            observed = []
            with patch.object(push_deals, "TOOL_SEARCH_SEEDS", ((keyword, 60_000),)), \
                 patch.object(push_deals, "HIGH_TICKET_IT_SEEDS", (("로보락 로봇청소기", 450_000), ("에어팟 프로", 200_000))), \
                 patch.object(push_deals, "HIGH_TICKET_SEED_DELAY_SEC", 0), \
                 patch.object(push_deals, "_consume_search_api_budget", return_value=True), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals.coupang_api, "search_products", side_effect=search) as api:
                result = push_deals.run_high_ticket_seed_observe(seen, db, now_dt=now, observed_rows=observed,
                                                                 alerts_cache=[], user_stats={})
                push_deals.run_high_ticket_seed_observe(seen, db, now_dt=now, observed_rows=observed,
                                                        alerts_cache=[], user_stats={})
            self.assertEqual([call.kwargs["limit"] for call in api.call_args_list], [5, 10])
            self.assertEqual(result["seeded"], 6)
            self.assertEqual([r["productId"] for r in observed], list(range(105, 111)))
            self.assertEqual({r["_broad_field"] for r in observed}, {"tools"})
            self.assertIsNone(push_deals._evaluate_direct_price_drop(db, "pid:105:vid:1059", "free", 72_000, "general", now))

    def test_target_field_seeds_keep_free_delivery_and_compare_only_verified_options(self):
        now = datetime(2026, 12, 10, 14, tzinfo=push_deals.KST)
        cases = (
            ("모나미 유성 볼펜 세트", 5000, "문구/오피스", "모나미 153 스틱 유성볼펜", 8300, "books"),
            ("보쉬 전동드릴", 60000, "생활용품", "보쉬 전동드릴 IXO 7 Flexi", 51900, "tools"),
            ("로얄캐닌 사료", 40000, "반려동물용품", "로얄캐닌 키튼 건식사료, 닭, 2kg", 35340, "pet"),
        )
        for kw, floor, category, name, price, expected in cases:
            with self.subTest(kw=kw), tempfile.TemporaryDirectory() as td:
                db = ph.PriceHistoryDB(str(Path(td) / "seed.db"))
                row = dict(productId=123, productName=name, categoryName=category, productPrice=price,
                           isRocket=False, isFreeShipping=True,
                           productUrl="https://link.coupang.com/re/AFFSDP?pageKey=123&itemId=4&vendorItemId=56")
                rows = [dict(row, isFreeShipping=False), dict(row, productUrl="", productName=name+" 테스트"),
                        dict(row, productName="중고 "+name), row]
                observed = []
                with patch.object(push_deals, "save_seen"), patch.object(push_deals, "_consume_search_api_budget", return_value=True), \
                     patch.object(push_deals.coupang_api, "search_products", return_value={"data": {"productData": rows}}):
                    result = push_deals.run_high_ticket_seed_observe(set(), db, now_dt=now,
                              observed_rows=observed, seeds=((kw, floor),))
                self.assertEqual(result["seeded"], 1)
                self.assertEqual(observed, [row])
                self.assertEqual(row["_broad_field"], expected)
                self.assertEqual(push_deals.alert_category({"broad_field": row["_broad_field"]}), expected)
                self.assertIsNone(push_deals._evaluate_direct_price_drop(db, "pid:123:vid:56", "free", price, "general", now))
                with db._connect() as conn:
                    stored = conn.execute("SELECT option_key, shipping_type, last_price FROM tracked_watchlist").fetchone()
                self.assertEqual(tuple(stored), ("pid:123:vid:56", "free", price))
                for days_ago in (1, 2, 3):
                    db.record_observation("pid:123:vid:56", "123", price * 2, price * 2,
                                          shipping_type="free", now=now - timedelta(days=days_ago))
                queue = []
                with patch.object(push_deals, "save_seen"), patch.object(push_deals, "save_flyer_queue"), \
                     patch.object(push_deals, "register_tracked_link"), \
                     patch.object(push_deals.coupang_api, "create_verified_product_link", return_value=""), \
                     patch.object(
                         push_deals.deal_discovery,
                         "lookup_api_verified_chart_baseline",
                         return_value={
                             "coupang_url": row["productUrl"],
                             "comparison_price": price * 2,
                             "observed_min": price,
                             "review_count": 300,
                             "rating_value": 4.7,
                             "baseline_source": "lowchart",
                             "observed_days": 21,
                         },
                     ), \
                     patch.object(push_deals, "_enqueue_immediate_category_dm") as enqueue:
                    push_deals.run_direct_coupang_price_tracker(set(), db, now_dt=now, category_rows=observed,
                                                               alerts_cache=[], flyer_queue=queue)
                enqueue.assert_called_once_with(queue[0])
                payload = push_deals._build_category_alert_payload(queue[0], caption_override=name)
                self.assertEqual((payload["category"], queue[0]["discount_rate"], queue[0]["deeplink"]),
                                 (expected, 50, row["productUrl"]))

    def test_specific_categories_take_priority_over_words_in_titles(self):
        self.assertEqual(ph.classify_broad_field("고양이가 되어 버린 날", "도서/음반"), "books")
        self.assertEqual(ph.classify_broad_field("키튼 닭 2kg", "반려/애완용품"), "pet")
        self.assertEqual(ph.classify_broad_field("로얄캐닌 사료"), "pet")
        self.assertEqual(ph.classify_broad_field("닭고기 스낵", "식품"), "food")
        self.assertEqual(ph.classify_broad_field("압착기", "공구/철물"), "tools")

    def test_dealbago_slot_compares_only_the_selected_vendor(self):
        import json
        from unittest.mock import Mock

        url = "https://dealbago.com/coupang/123?opt=222"
        item = dict(product_id="123", option_key="pid:123:vid:222", source_url=url, source="dealbago",
                    sale_price=10000, orig_price=20000, clean_title="테스트 생수 2L 12병", shipping_label="무료배송")
        def offer(vid, price, state="InStock"):
            return dict(price=price, priceCurrency="KRW", availability="https://schema.org/" + state,
                        url=f"https://www.coupang.com/vp/products/123?itemId=33&vendorItemId={vid}")
        def check(offers, item_changes=None, ship_text="무료배송"):
            record = json.dumps({"@type":"Product", "offers":offers})
            html = (f'<main><h1>생수</h1>{ship_text}</main><script type="application/ld+json">{record}</script>'
                    '<a href="https://www.coupang.com/vp/products/123?itemId=33&vendorItemId=222">쿠팡에서 구매하기</a>')
            queued = dict(item, **(item_changes or {}))
            retry = set()
            with patch.object(push_deals.requests, "get", return_value=Mock(text=html, status_code=200)), \
                 patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda q, **kw:q):
                result = push_deals._filter_surviving_queue_items([queued], datetime.now(push_deals.KST), retry_items=retry)
                closed = push_deals._is_source_post_closed("dealbago", url, queued["option_key"])
            return result, bool(retry), closed

        other = offer("111", 18000, "OutOfStock")
        target = offer("222", 9000)
        for offers in ([other,target], [target,other]):
            result, retry, closed = check(offers)
            self.assertEqual((result[0]["sale_price"], result[0]["discount_rate"]), (9000, 55))
            self.assertFalse(retry or closed)
        res_no_badge, retry_nb, _ = check([target], {"shipping_label": "와우 무료배송"}, ship_text="")
        self.assertEqual((res_no_badge[0]["sale_price"], res_no_badge[0]["discount_rate"]), (9000, 55))
        self.assertFalse(retry_nb)
        self.assertEqual(check([target], ship_text="유료배송")[:2], ([], True))
        self.assertEqual(check([target], ship_text="로켓배송")[:2], ([], True))
        self.assertEqual(check([other]), ([], True, None))
        self.assertEqual(check([target,offer("222", 12000)]), ([], True, None))
        self.assertEqual(check([offer("222", 11000)]), ([], False, False))
        self.assertEqual(check([offer("222", 11000, "SoldOut")]), ([], False, True))
        self.assertEqual(check([target], {"price_condition":"wow_coupon"})[:2], ([], True))

    def test_zero_supply_subscribed_fields_rotate(self):
        demand = {"beauty":5, "interior":7, "tools":3, "pet":2, "books":3, "food":12}
        def choose(turn):
            return push_deals._select_demand_weighted_seed(
                push_deals.HIGH_TICKET_IT_SEEDS, turn, demand, {"food":17},
                [{"category":"beauty", "sent_7d":10}],
            )[0]
        picks = [choose(turn) for turn in range(0, 32, 2)]
        self.assertEqual({ph.classify_broad_field(kw) for kw in picks}, {"interior", "tools", "pet", "books"})
        self.assertGreaterEqual(len({kw for kw in picks if ph.classify_broad_field(kw) == "books"}), 3)

    def test_context_head_noun_classification_and_unit_buckets(self):
        self.assertEqual(ph.classify_deal_category("참그린 식기세척기 액체세제 920ml"), "living")
        self.assertEqual(ph.classify_broad_field("참그린 식기세척기 액체세제 920ml"), "living")
        self.assertEqual(
            ph.classify_unit_bucket("참그린 식기세척기 액체세제 920ml", "per_100ml"),
            "dishwasher_detergent",
        )

        cream_title = "히이즈 쉐이빙프로 수염자국 케어 피부보호 저자극 면도크림, 1개, 300ml"
        self.assertEqual(ph.classify_deal_category(cream_title, "전기면도기 호환 PC 사용자 추천"), "living")
        self.assertNotEqual(ph.classify_broad_field(cream_title), "it")

        self.assertEqual(ph.classify_deal_category("에어프라이어 종이호일 대형 100매"), "living")
        self.assertEqual(ph.classify_deal_category("로봇청소기 호환 물걸레 패드 리필 10매"), "living")
        self.assertEqual(ph.classify_deal_category("LG 디오스 오브제컬렉션 식기세척기 12인용"), "it")
        self.assertEqual(ph.classify_deal_category("브라운 시리즈9 PRO 전기면도기"), "it")

    def test_cross_community_convergence_rescue_and_queue_score_upgrade(self):
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "cross.db"))
            seen = set()
            queue = []

            def make_detail(_url):
                return {
                    "coupang_url": "https://www.coupang.com/vp/products/881001?itemId=1&vendorItemId=2",
                    "body_text": "정가 20,000원 -> 특가 14,000원 무료배송",
                    "extracted_shipping": "무료배송",
                    "comment_texts": ["괜찮아 보입니다"],
                }

            with patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_ocr_cache"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 patch.object(push_deals, "enqueue_category_alerts", return_value=True), \
                 patch.object(push_deals, "ENABLE_ENURI_MARKET", False), \
                 patch.object(push_deals, "_fetch_discovery_page", return_value=b""), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/cross1"):
                ok1 = push_deals.process_deal(
                    {"id": "arca_881001", "title": "농심 신라면 20봉 14,000원", "link": "https://arca.live/b/hotdeal/1", "votes": 1, "downvotes": 0, "comments": 2},
                    make_detail,
                    "arca",
                    seen,
                    flyer_queue=queue,
                    ocr_cache={},
                )
                self.assertFalse(ok1)
                self.assertEqual(len(queue), 0)

                ok2 = push_deals.process_deal(
                    {"id": "ppom_881001", "title": "농심 신라면 20봉 14,000원", "link": "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=1", "votes": 2, "downvotes": 0, "comments": 2},
                    make_detail,
                    "ppomppu",
                    seen,
                    flyer_queue=queue,
                    ocr_cache={},
                )
                self.assertTrue(ok2)
                self.assertEqual(len(queue), 1)
                self.assertEqual(queue[0]["cross_source_count"], 2)

                # 이미 큐에 들어간 다른 상품에 타 커뮤니티가 재등장하면 중복 스킵하면서 큐 점수만 상향
                seen2 = set()
                queue2 = []

                def make_detail2(_url):
                    return {
                        "coupang_url": "https://www.coupang.com/vp/products/881002?itemId=11&vendorItemId=22",
                        "body_text": "정가 25,000원 -> 특가 15,000원 무료배송",
                        "extracted_shipping": "무료배송",
                        "comment_texts": [],
                    }

                ok_first = push_deals.process_deal(
                    {"id": "arca_881002", "title": "동원 참치 10캔 15,000원", "link": "https://arca.live/b/hotdeal/2", "votes": 3, "downvotes": 0, "comments": 2},
                    make_detail2,
                    "arca",
                    seen2,
                    flyer_queue=queue2,
                    ocr_cache={},
                )
                self.assertTrue(ok_first)
                before_score = queue2[0]["hotdeal_score"]
                opt = queue2[0]["option_key"]
                self.assertFalse(push_deals.is_product_recently_seen("881002", seen2))
                self.assertIsNone(db.get_last_published(opt))

                ok_second_dup = push_deals.process_deal(
                    {"id": "ruli_881002", "title": "동원 참치 10캔 15,000원", "link": "https://bbs.ruliweb.com/market/board/1020/read/2", "votes": 4, "downvotes": 0, "comments": 3},
                    make_detail2,
                    "ruliweb",
                    seen2,
                    flyer_queue=queue2,
                    ocr_cache={},
                )
                self.assertFalse(ok_second_dup)
                self.assertEqual(queue2[0]["cross_source_count"], 2)
                self.assertGreater(queue2[0]["hotdeal_score"], before_score)
                self.assertNotIn("ruli_881002", seen2)

                with patch.object(push_deals, "_is_source_post_closed", return_value=False), \
                     patch.object(push_deals, "_ensure_batch_price_history_points"), \
                     patch.object(push_deals, "render_hotdeal_flyer", return_value=b"photo"), \
                     patch.object(push_deals, "send_telegram_photo_bytes", side_effect=[False, True]), \
                     patch.object(push_deals, "_register_posted_batch"), patch.object(push_deals.time, "sleep"):
                    self.assertEqual(push_deals.flush_flyer_queue(queue2, {}, seen=seen2), 0)
                    self.assertEqual(len(queue2), 1)
                    self.assertIsNone(db.get_last_published(opt))
                    self.assertFalse(push_deals.is_product_recently_seen("881002", seen2))
                    self.assertEqual(push_deals.flush_flyer_queue(queue2, {}, seen=seen2), 1)
                    self.assertEqual(queue2, [])
                    self.assertEqual(db.get_last_published(opt)["sale_price"], 15000)
                    self.assertTrue(push_deals.is_product_recently_seen("881002", seen2))

    def test_jirum_only_closes_the_target_deal_and_all_its_offers(self):
        from types import SimpleNamespace
        url = "https://jirum-alarm.com/hotdeal/42614991"

        def closed(records):
            page = '<script type="application/ld+json">' + json.dumps(records) + '</script>'
            with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=page)):
                return push_deals._is_source_post_closed("jirum", url)

        sold = {"availability": "https://schema.org/OutOfStock"}
        live = {"availability": "https://schema.org/InStock"}
        target = {"@type": "Product", "url": url.replace("hotdeal", "products"), "offers": live}
        other = {"@type": "Product", "url": "/hotdeal/999", "offers": sold}
        self.assertFalse(closed([other, target]))
        self.assertFalse(closed([other]))
        self.assertFalse(closed([dict(target, offers=[sold, live])]))
        self.assertTrue(closed([dict(target, offers=sold), other]))

    def test_track_b4_unit_benchmark_rescue_and_overpriced_unit_veto(self):
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "unit_b4.db"))
            now_dt = datetime.now(ph.KST)
            for idx in range(1, 7):
                db.record_observation(
                    option_key=f"pid:{5000 + idx}:vid:{idx}",
                    product_id=str(5000 + idx),
                    total_price=19200,
                    sale_price=19200,
                    orig_price=24000,
                    shipping_type="wow_free",
                    category="food",
                    source="chart_seed",
                    metric_type="per_100ml",
                    metric_value=80.0,
                    unit_bucket="water",
                    now=now_dt - timedelta(days=idx),
                )

            rescued = push_deals.evaluate_deal_quality(
                {"votes": 2, "downvotes": 0, "comments": 1},
                "arca",
                {
                    "orig_price": 0,
                    "final_price": 13200,
                    "discount_rate": 0,
                    "shipping_fee": 0,
                    "shipping_type": "free",
                },
                "제주 삼다수 2L 12병",
                "와우 무료배송",
                option_key="pid:9901:vid:1",
                price_db=db,
            )
            self.assertTrue(rescued["passed"])
            self.assertEqual(rescued["track"], "B4")
            self.assertEqual(rescued["comparison_label"], "동종 평균단가")
            self.assertGreaterEqual(rescued["observed_disc_rate"], 22)

            overpriced_veto = push_deals.evaluate_deal_quality(
                {"votes": 2, "downvotes": 0, "comments": 3},
                "arca",
                {
                    "orig_price": 24000,
                    "final_price": 12000,
                    "discount_rate": 50,
                    "shipping_fee": 0,
                    "shipping_type": "free",
                },
                "무명 프리미엄 생수 2L 6병",
                "무료배송",
                option_key="pid:9902:vid:2",
                price_db=db,
            )
            self.assertFalse(overpriced_veto["passed"])
            self.assertEqual(overpriced_veto["reason"], "low_discount")
            self.assertGreaterEqual(overpriced_veto["unit_vs_median_ratio"], 1.15)

    def test_reaction_velocity_surge_and_comment_sentiment_guard(self):
        now_dt = datetime(2026, 12, 9, 14, 30, tzinfo=ph.KST)
        first_seen_at = (now_dt - timedelta(minutes=12)).isoformat()

        # 1) 하리보 8추천·7댓글(50%↓) 및 CZ410 3추천·25댓글(49%↓)은 급폭발/대란 속보 차단
        mild_vel = alg.compute_reaction_velocity(
            8,
            7,
            {"first_seen_at": first_seen_at, "first_votes": 3},
            now_dt=now_dt,
        )
        self.assertFalse(mild_vel["is_fast_surge"])
        haribo_item = {
            "source": "arca",
            "clean_title": "하리보 메가파티 젤리 14개입",
            "orig_price": 6980,
            "sale_price": 3490,
            "discount_rate": 50,
            "shipping_label": "로켓와우 무료배송",
            "deeplink": "https://link.coupang.com/a/haribo",
            "votes": 8,
            "comments": 7,
            "downvotes": 0,
            "is_fast_surge": mild_vel["is_fast_surge"],
        }
        self.assertFalse(push_deals._is_breaking_solo_eligible(haribo_item))
        cz410_item = {
            "source": "arca",
            "clean_title": "샌디스크 USB 3.0 플래시 드라이브 CZ410 (64GB)",
            "orig_price": 19600,
            "sale_price": 9900,
            "discount_rate": 49,
            "shipping_label": "로켓 무료배송",
            "deeplink": "https://link.coupang.com/a/cz410",
            "votes": 3,
            "comments": 25,
            "downvotes": 0,
        }
        self.assertFalse(push_deals._is_breaking_solo_eligible(cz410_item))

        # 2) 실제 단시간 급폭발(12분 만에 추천 2->16, 댓글 15)만 속보 허용 + 중복 [반값 할인] 문구 제거
        vel = alg.compute_reaction_velocity(
            16,
            15,
            {"first_seen_at": first_seen_at, "first_votes": 2},
            now_dt=now_dt,
        )
        self.assertTrue(vel["is_fast_surge"])
        self.assertEqual(vel["delta_votes"], 14)

        pos_sent = alg.analyze_comment_sentiment([
            "이건 진짜 역대가네요 탑승했습니다!",
            "바로 결제 완료했습니다 싸네요",
        ])
        self.assertEqual(pos_sent["positive_hits"], 2)
        self.assertEqual(pos_sent["trap_hits"], 0)

        surge_item = {
            "source": "arca",
            "clean_title": "농심 신라면 블랙 20봉",
            "orig_price": 25000,
            "sale_price": 12500,
            "discount_rate": 50,
            "unit_info": "봉당 625원",
            "shipping_label": "무료배송",
            "deeplink": "https://link.coupang.com/a/surge1",
            "votes": 16,
            "comments": 15,
            "downvotes": 0,
            "is_fast_surge": True,
            "positive_hits": 2,
            "trap_hits": 0,
        }
        self.assertTrue(push_deals._is_breaking_solo_eligible(surge_item))
        reason_txt = push_deals._build_breaking_reason(surge_item)
        self.assertEqual(reason_txt, "단시간 반응 급폭발 (추천 16 · 댓글 15)")
        surge_item["breaking_reason"] = reason_txt
        cap, _ = fr.format_flyer_caption_and_buttons([surge_item], batch_mode="breaking_solo")
        self.assertIn("📌 <b>속보 근거</b>: 단시간 반응 급폭발 (추천 16 · 댓글 15)", cap)
        self.assertNotIn("🚨<b>[반값 할인]</b>", cap)
        self.assertNotIn("50%↓ 반값]", cap)

        # 3) 바이럴/함정 댓글 1건만 있어도 대란 속보 즉시 차단 + 종합점수 대폭 감점
        one_trap = alg.analyze_comment_sentiment(["이거 바이럴 업자 같네요"])
        self.assertEqual(one_trap["trap_hits"], 1)
        self.assertFalse(
            push_deals._is_breaking_solo_eligible({
                **surge_item,
                "votes": 25,
                "comments": 35,
                "trap_hits": one_trap["trap_hits"],
                "positive_hits": 0,
            })
        )

        trap_sent = alg.analyze_comment_sentiment([
            "이거 바이럴 업자 같네요",
            "원래 상시가 정가 장난입니다 역대가 아님",
        ])
        self.assertEqual(trap_sent["trap_hits"], 2)
        self.assertEqual(trap_sent["positive_hits"], 0)
        trap_item = {**surge_item, "trap_hits": trap_sent["trap_hits"], "positive_hits": 0}
        self.assertFalse(push_deals._is_breaking_solo_eligible(trap_item))
        scored_ok = alg.compute_hotdeal_score({**surge_item, "is_recognized_brand": True})
        scored_trap = alg.compute_hotdeal_score({**trap_item, "is_recognized_brand": False})
        self.assertGreater(scored_ok["score"], scored_trap["score"] + 25)

        # 4) 다중 커뮤니티 교차 대란도 합산 규모가 충분할 때만 허용
        cross_ok = {
            **surge_item,
            "votes": 12,
            "comments": 10,
            "is_fast_surge": False,
            "cross_source_count": 2,
            "combined_votes": 22,
            "combined_comments": 16,
            "combined_downvotes": 0,
        }
        cross_weak = {
            **cross_ok,
            "votes": 6,
            "comments": 4,
            "combined_votes": 10,
            "combined_comments": 6,
        }
        self.assertTrue(push_deals._is_breaking_solo_eligible(cross_ok))
        self.assertFalse(push_deals._is_breaking_solo_eligible(cross_weak))

    @patch.object(push_deals, "ENABLE_SCHEDULED_FLYER_SLOTS", True)
    def test_supply_safe_slot_ranking_never_starves_and_demotes_viral_suspect(self):
        kst = push_deals.KST
        slot2_dt = datetime(2026, 12, 9, 12, 5, tzinfo=kst)
        slot2_ts = int(slot2_dt.timestamp())

        # 1) 소수 대기 1건이어도 절대 굶기지 않고 정상 송출
        modest_item = {
            "deal_id": "modest_1",
            "product_id": "71001",
            "source": "arca",
            "clean_title": "무명 국산 두부 300g 2모",
            "short_title": "국산 두부",
            "orig_price": 15000,
            "sale_price": 12000,
            "discount_rate": 20,
            "category": "food",
            "shipping_label": "무료배송",
            "votes": 2,
            "comments": 1,
            "deeplink": "https://link.coupang.com/a/m1",
            "queued_at": slot2_ts - 300,
        }
        q_small = [modest_item]
        quota_small = {"date": "20261209", "community_sent": 0, "goldbox_sent": 0, "flushed_slots": []}
        with patch.object(push_deals, "_count_d1_slot_posts_sent", return_value=(0, 0)), \
             patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **_kw: b), \
             patch.object(push_deals, "_is_source_post_closed", return_value=False), \
             patch.object(push_deals, "_refresh_posted_price"), \
             patch.object(push_deals, "render_hotdeal_flyer", return_value=b"PNG"), \
             patch.object(push_deals, "format_flyer_caption_and_buttons", return_value=("cap", [])), \
             patch.object(push_deals, "send_telegram_photo_bytes", return_value=True), \
             patch.object(push_deals, "_register_posted_batch"), \
             patch.object(push_deals, "save_flyer_queue"), \
             patch.object(push_deals, "save_post_quota"), \
             patch.object(push_deals.time, "sleep"):
            sent_small = push_deals.flush_flyer_queue(q_small, quota_small, now_dt=slot2_dt, now_ts=slot2_ts)
        self.assertEqual(sent_small, 1)

        # 2) 초과 후보 6건 시 종합 점수 상위 4건 선발, 바이럴 의심(추천0·댓글12·무명쿠폰) 최하위 탈락
        candidates = [
            {"deal_id": "g1", "product_id": "72001", "source": "arca", "clean_title": "코카콜라 제로 24캔", "orig_price": 24000, "sale_price": 14000, "discount_rate": 41, "comparison_label": "30일 평균", "observed_days": 30, "is_30d_low": True, "cross_source_count": 2, "votes": 10, "comments": 5, "category": "food", "shipping_label": "무료배송", "deeplink": "https://link.coupang.com/a/g1", "queued_at": slot2_ts - 600},
            {"deal_id": "g2", "product_id": "72002", "source": "ppomppu", "clean_title": "농심 신라면 20봉", "orig_price": 20000, "sale_price": 13000, "discount_rate": 35, "comparison_label": "3주 평균", "observed_days": 21, "votes": 8, "comments": 4, "category": "food", "shipping_label": "무료배송", "deeplink": "https://link.coupang.com/a/g2", "queued_at": slot2_ts - 500},
            {"deal_id": "g3", "product_id": "72003", "source": "arca", "clean_title": "오뚜기 진라면 40봉", "orig_price": 28000, "sale_price": 18000, "discount_rate": 35, "votes": 7, "comments": 3, "category": "food", "shipping_label": "무료배송", "deeplink": "https://link.coupang.com/a/g3", "queued_at": slot2_ts - 400},
            {"deal_id": "g4", "product_id": "72004", "source": "ruliweb", "clean_title": "동원 참치 10캔", "orig_price": 25000, "sale_price": 16500, "discount_rate": 34, "votes": 6, "comments": 3, "category": "food", "shipping_label": "무료배송", "deeplink": "https://link.coupang.com/a/g4", "queued_at": slot2_ts - 300},
            {"deal_id": "g5", "product_id": "72005", "source": "arca", "clean_title": "매일 두유 24팩", "orig_price": 20000, "sale_price": 15000, "discount_rate": 25, "votes": 3, "comments": 1, "category": "food", "shipping_label": "무료배송", "deeplink": "https://link.coupang.com/a/g5", "queued_at": slot2_ts - 200},
            {"deal_id": "viral_suspect", "product_id": "72006", "source": "ppomppu", "clean_title": "무명 건강기능 홍삼젤리 스틱 30포", "orig_price": 50000, "sale_price": 24000, "discount_rate": 52, "price_condition": "쿠폰할인", "votes": 0, "comments": 12, "trap_hits": 1, "category": "food", "shipping_label": "무료배송", "deeplink": "https://link.coupang.com/a/v1", "queued_at": slot2_ts - 100},
        ]
        sent_batches = []
        quota_big = {"date": "20261209", "community_sent": 0, "goldbox_sent": 0, "flushed_slots": []}
        with patch.object(push_deals, "_count_d1_slot_posts_sent", return_value=(0, 0)), \
             patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **_kw: b), \
             patch.object(push_deals, "_is_source_post_closed", return_value=False), \
             patch.object(push_deals, "_refresh_posted_price"), \
             patch.object(push_deals, "render_hotdeal_flyer", side_effect=lambda b, **_kw: sent_batches.append([x["deal_id"] for x in b]) or b"PNG"), \
             patch.object(push_deals, "format_flyer_caption_and_buttons", return_value=("cap", [])), \
             patch.object(push_deals, "send_telegram_photo_bytes", return_value=True), \
             patch.object(push_deals, "_register_posted_batch"), \
             patch.object(push_deals, "save_flyer_queue"), \
             patch.object(push_deals, "save_post_quota"), \
             patch.object(push_deals.time, "sleep"):
            sent_big = push_deals.flush_flyer_queue(candidates, quota_big, now_dt=slot2_dt, now_ts=slot2_ts)
        self.assertEqual(sent_big, 4)
        self.assertEqual(len(sent_batches), 1)
        self.assertEqual(len(sent_batches[0]), 4)
        self.assertNotIn("viral_suspect", sent_batches[0])
        self.assertIn("g1", sent_batches[0])
        self.assertEqual(len(candidates), 2)
        self.assertTrue(set(sent_batches[0]).isdisjoint(it["deal_id"] for it in candidates))

    @patch.object(push_deals, "ENABLE_SCHEDULED_FLYER_SLOTS", True)
    def test_cross_runner_slot_bucket_prioritizes_unsent_food_over_duplicate_living(self):
        kst = push_deals.KST
        slot3_start = datetime(2026, 12, 9, 19, 0, tzinfo=kst)
        slot3_dt = datetime(2026, 12, 9, 19, 3, tzinfo=kst)
        slot3_ts = int(slot3_dt.timestamp())

        fake_d1_rows = [
            {
                "message_id": 761,
                "posted_at": "2026-12-09T10:00:59.321Z",
                "caption": "🌙 <b>[3차 저녁 · 생활·잡화 핫딜] 코멧 자동 압축분무기 · 5,420원 (16%↓)</b>",
            }
        ]
        with patch.object(push_deals, "fetch_active_posted_messages", return_value=fake_d1_rows):
            b_cnt, it_cnt, sent_buckets = push_deals._count_d1_slot_posts_sent(slot3_start)
        self.assertEqual((b_cnt, it_cnt, sent_buckets), (1, 0, {"living"}))

        queue = [
            {
                "deal_id": "living_dup",
                "product_id": "91001",
                "source": "dealbago",
                "clean_title": "온더바디 플라워 휘핑 비누 8개입",
                "orig_price": 9376,
                "sale_price": 6900,
                "discount_rate": 40,
                "comparison_label": "3주 평균",
                "is_30d_low": True,
                "category": "living",
                "shipping_label": "와우 무료배송",
                "votes": 15,
                "comments": 10,
                "deeplink": "https://link.coupang.com/a/liv1",
                "queued_at": slot3_ts - 600,
            },
            {
                "deal_id": "food_1",
                "product_id": "91002",
                "source": "ruliweb",
                "clean_title": "불닭 소스 오리지널 200g 1통",
                "orig_price": 4200,
                "sale_price": 2930,
                "discount_rate": 30,
                "category": "food",
                "shipping_label": "로켓 무료배송",
                "votes": 2,
                "comments": 5,
                "deeplink": "https://link.coupang.com/a/food1",
                "queued_at": slot3_ts - 500,
            },
            {
                "deal_id": "food_2",
                "product_id": "91003",
                "source": "arca",
                "clean_title": "해태제과 계란 과자 45g 5개",
                "orig_price": 4850,
                "sale_price": 3780,
                "discount_rate": 22,
                "category": "food",
                "shipping_label": "로켓와우 무료배송",
                "votes": 1,
                "comments": 4,
                "deeplink": "https://link.coupang.com/a/food2",
                "queued_at": slot3_ts - 400,
            },
        ]
        sent_modes = []
        sent_batches = []
        quota = {"date": "20261209", "community_sent": 1, "goldbox_sent": 0, "flushed_slots": []}
        with patch.object(push_deals, "_count_d1_slot_posts_sent", return_value=(1, 0, {"living"})), \
             patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **_kw: b), \
             patch.object(push_deals, "_is_source_post_closed", return_value=False), \
             patch.object(push_deals, "_refresh_posted_price"), \
             patch.object(push_deals, "render_hotdeal_flyer", side_effect=lambda b, **_kw: sent_batches.append([x["deal_id"] for x in b]) or b"PNG"), \
             patch.object(push_deals, "format_flyer_caption_and_buttons", side_effect=lambda b, **kw: (sent_modes.append(kw.get("batch_mode", "")), ("cap", []))[1]), \
             patch.object(push_deals, "send_telegram_photo_bytes", return_value=True), \
             patch.object(push_deals, "_register_posted_batch"), \
             patch.object(push_deals, "save_flyer_queue"), \
             patch.object(push_deals, "save_post_quota"), \
             patch.object(push_deals.time, "sleep"):
            sent_n = push_deals.flush_flyer_queue(queue, quota, now_dt=slot3_dt, now_ts=slot3_ts)
        self.assertEqual(sent_n, 2)
        self.assertEqual(sent_modes, ["slot_3_food"])
        self.assertEqual(sent_batches, [["food_1", "food_2"]])
        self.assertEqual([it["deal_id"] for it in queue], ["living_dup"])


class TestResolveCleanProductImage(unittest.TestCase):
    def test_build_image_search_keywords_keeps_model_and_capacity(self):
        queries = fr._build_image_search_keywords("샌디스크 USB 3.0 플래시 드라이브 CZ410 (64GB)")
        self.assertGreaterEqual(len(queries), 1)
        self.assertEqual(queries[0], "샌디스크 CZ410 64GB")
        self.assertIn("샌디스크 CZ410", queries)

    def test_rejects_mismatched_cz48_32gb_and_uses_fallback(self):
        class FakeApi:
            def search_products(self, keyword="", limit=10):
                return {
                    "data": {
                        "productData": [
                            {
                                "productId": 9838230889,
                                "productPrice": 15100,
                                "productName": "샌디스크 정품 USB메모리 32GB 울트라 CZ48 슬라이드형 USB 3.0 SDCZ48-032G-U46B",
                                "productImage": "https://example.com/wrong_cz48_32gb.jpg",
                            }
                        ]
                    }
                }

        downloaded = []

        def fake_dl(url):
            downloaded.append(url)
            color = (10, 20, 30) if "fallback" in url else (200, 10, 10)
            return Image.new("RGB", (60, 60), color)

        with patch.object(fr, "_download_clean_image", side_effect=fake_dl):
            img = fr.resolve_clean_product_image(
                FakeApi(),
                "8837782954",
                "샌디스크 USB 3.0 플래시 드라이브 CZ410 (64GB)",
                9900,
                "https://example.com/fallback_cz410.jpg",
            )
        self.assertEqual(downloaded, ["https://example.com/fallback_cz410.jpg"])
        self.assertEqual(img.getpixel((30, 30)), (10, 20, 30))

    def test_accepts_sdcz410_064g_part_number_without_exact_pid(self):
        class FakeApi:
            def search_products(self, keyword="", limit=10):
                return {
                    "data": {
                        "productData": [
                            {
                                "productId": 9838230889,
                                "productPrice": 15100,
                                "productName": "샌디스크 정품 USB메모리 32GB 울트라 CZ48 SDCZ48-032G-U46B",
                                "productImage": "https://example.com/wrong_32gb.jpg",
                            },
                            {
                                "productId": 2144227903,
                                "productPrice": 18500,
                                "productName": "샌디스크 크루저 울트라 시프트 3.0 USB SDCZ410-064G-G46",
                                "productImage": "https://example.com/matched_cz410_64gb.jpg",
                            },
                        ]
                    }
                }

        downloaded = []

        def fake_dl(url):
            downloaded.append(url)
            return Image.new("RGB", (60, 60), (40, 120, 200))

        with patch.object(fr, "_download_clean_image", side_effect=fake_dl):
            img = fr.resolve_clean_product_image(
                FakeApi(),
                "",
                "샌디스크 USB 3.0 플래시 드라이브 CZ410 (64GB)",
                9900,
                "https://example.com/fallback.jpg",
            )
        self.assertEqual(downloaded, ["https://example.com/matched_cz410_64gb.jpg"])
        self.assertEqual(img.getpixel((30, 30)), (40, 120, 200))

    def test_exact_product_id_wins_over_fuzzy_matches(self):
        class FakeApi:
            def search_products(self, keyword="", limit=10):
                return {
                    "data": {
                        "productData": [
                            {
                                "productId": 2144227903,
                                "productPrice": 18500,
                                "productName": "샌디스크 크루저 울트라 시프트 3.0 USB SDCZ410-064G-G46",
                                "productImage": "https://example.com/other_cz410.jpg",
                            },
                            {
                                "productId": 8837782954,
                                "productPrice": 9900,
                                "productName": "샌디스크 USB 3.0 플래시 드라이브 CZ410",
                                "productImage": "https://example.com/exact_8837782954.jpg",
                            },
                        ]
                    }
                }

        downloaded = []

        def fake_dl(url):
            downloaded.append(url)
            return Image.new("RGB", (60, 60), (5, 5, 5))

        with patch.object(fr, "_download_clean_image", side_effect=fake_dl):
            fr.resolve_clean_product_image(
                FakeApi(),
                "8837782954",
                "샌디스크 USB 3.0 플래시 드라이브 CZ410 (64GB)",
                9900,
                "https://example.com/fallback.jpg",
            )
        self.assertEqual(downloaded, ["https://example.com/exact_8837782954.jpg"])

    def test_storage_capacity_mismatch_without_model_code_and_speed_ignored(self):
        caps = fr._extract_storage_capacities("MOVESPEED T300 100MB/s 고속 마이크로SD카드(64GB)")
        self.assertEqual(caps, {"64gb"})
        self.assertIsNone(
            fr._score_product_image_candidate(
                "삼성 마이크로SD 카드 256GB",
                "삼성 마이크로SD 카드 64GB",
                24900,
                11000,
            )
        )

    def test_normal_consumable_title_still_matches(self):
        score = fr._score_product_image_candidate(
            "제주 삼다수 생수 2L 12개",
            "제주 삼다수 무라벨 생수 2L 12병",
            11000,
            11800,
        )
        self.assertIsNotNone(score)
        self.assertGreaterEqual(score, 40)


class TestPriceFreshnessChartAndConditions(unittest.TestCase):
    def setUp(self):
        self._orig_blocked_sources = set(push_deals._RUN_BLOCKED_SOURCES)
        push_deals._RUN_BLOCKED_SOURCES.clear()

    def tearDown(self):
        push_deals._RUN_BLOCKED_SOURCES.clear()
        push_deals._RUN_BLOCKED_SOURCES.update(self._orig_blocked_sources)

    def test_recheck_uses_tail_terms_without_accepting_a_different_option(self):
        now = datetime(2026, 12, 12, 13, 1, tzinfo=push_deals.KST)
        item = {"clean_title": "탐사 고양이 간식 순살 닭가슴살 대용량", "source": "direct_tracker",
                "queued_at": int(now.timestamp()), "product_id": "101", "item_id": "202",
                "option_key": "pid:101:vid:303", "sale_price": 17000, "orig_price": 24000,
                "shipping_label": "와우 무료배송"}

        def offer(iid, vid, price):
            return {"productId": 101, "productUrl": "https://link.coupang.com/re/AFFSDP?"
                    f"pageKey=101&itemId={iid}&vendorItemId={vid}", "productPrice": price, "isRocket": True}

        responses = [{"rCode": "0", "data": rows} for rows in (
            [offer(222, 333, 37320), offer(222, 303, 13000)],
            [offer(202, 303, 19240), offer(222, 333, 37320)],
            [offer(202, 303, 17000)])]
        push_deals._reset_search_api_budget()
        with patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
             patch.object(push_deals.coupang_api, "search_products", side_effect=responses) as search:
            retry = set()
            check = push_deals._filter_surviving_queue_items
            self.assertEqual(check([item], now, retry_items=retry), [])
            self.assertIn(id(item), retry)
            retry.clear()
            self.assertEqual(check([item], now + timedelta(minutes=5), retry_items=retry), [])
            self.assertFalse(retry)
            self.assertEqual(check([item], now + timedelta(minutes=5), retry_items=retry), [item])
            self.assertEqual([c.args[0] for c in search.call_args_list],
                             ["탐사 고양이 간식 순살", "탐사 고양이 순살 닭가슴살", "탐사 고양이 순살 닭가슴살"])
            self.assertNotIn("_alternate_query", item)
        push_deals._reset_search_api_budget()

    def test_refresh_posted_price_sets_verified_live_price_even_when_unchanged(self):
        now = datetime(2026, 12, 10, 8, 5, tzinfo=push_deals.KST)
        item = {
            "source": "direct_tracker",
            "product_id": "555",
            "option_key": "pid:555:vid:999",
            "clean_title": "비비고 왕교자 1kg",
            "sale_price": 5090,
            "orig_price": 9970,
            "shipping_label": "와우 무료배송",
        }
        api_row = {
            "productId": 555,
            "productPrice": 5090,
            "isRocket": True,
            "isFreeShipping": False,
            "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=555&itemId=111&vendorItemId=999",
        }
        push_deals._reset_search_api_budget()
        with patch.object(push_deals.coupang_api, "search_products", return_value={"rCode": "0", "data": [api_row]}):
            push_deals._refresh_posted_price(item, now)
        self.assertEqual(item.get("verified_live_price"), 5090)
        self.assertNotIn("quoted_price", item)

    def test_filter_surviving_queue_items_fail_closed_and_live_price_sync(self):
        now_dt = datetime(2026, 12, 10, 8, 5, tzinfo=push_deals.KST)
        queue = [
            {
                "deal_id": "dt_unverified",
                "product_id": "101",
                "option_key": "pid:101:vid:1",
                "source": "direct_tracker",
                "clean_title": "서울우유 멸균우유 1L 10팩",
                "orig_price": 24000,
                "sale_price": 12000,
                "discount_rate": 50,
                "shipping_label": "와우 무료배송",
                "category": "food",
                "votes": 5,
                "comments": 2,
                "queued_at": int(now_dt.timestamp()) - 300,
            },
            {
                "deal_id": "dt_reverted",
                "product_id": "102",
                "option_key": "pid:102:vid:2",
                "source": "direct_tracker",
                "clean_title": "신라명과 식빵 2봉",
                "orig_price": 3600,
                "sale_price": 1800,
                "discount_rate": 50,
                "shipping_label": "와우 무료배송",
                "category": "food",
                "votes": 5,
                "comments": 2,
                "queued_at": int(now_dt.timestamp()) - 250,
            },
            {
                "deal_id": "dt_shifted_ok",
                "product_id": "103",
                "option_key": "pid:103:vid:3",
                "source": "direct_tracker",
                "clean_title": "풀무원 두부 300g 4개",
                "orig_price": 12000,
                "sale_price": 6000,
                "discount_rate": 50,
                "shipping_label": "와우 무료배송",
                "category": "food",
                "votes": 5,
                "comments": 2,
                "queued_at": int(now_dt.timestamp()) - 200,
            },
            {
                "deal_id": "db_reverted",
                "product_id": "104",
                "option_key": "pid:104:vid:4",
                "source": "dealbago",
                "source_url": "https://dealbago.com/coupang/104?opt=4",
                "clean_title": "동원 참치 10캔",
                "orig_price": 22000,
                "sale_price": 14000,
                "discount_rate": 36,
                "shipping_label": "무료배송",
                "category": "food",
                "votes": 6,
                "comments": 3,
                "queued_at": int(now_dt.timestamp()) - 100,
            },
        ]

        def fake_refresh(probe, _dt):
            did = probe.get("deal_id")
            if did == "dt_reverted":
                probe["verified_live_price"] = 3420
                probe["quoted_price"] = 3420
            elif did == "dt_shifted_ok":
                probe["verified_live_price"] = 5800
                probe["quoted_price"] = 5800
            # dt_unverified intentionally stays unverified (budget exhausted simulation)

        with patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **_kw: b), \
             patch.object(push_deals, "_is_source_post_closed", return_value=False), \
             patch.object(push_deals, "_refresh_posted_price", side_effect=fake_refresh), \
             patch.object(push_deals, "_fetch_dealbago_live_price", return_value=21500):
            surv = push_deals._filter_surviving_queue_items(queue, now_dt)

        self.assertEqual([x["deal_id"] for x in surv], ["dt_shifted_ok"])
        self.assertEqual(surv[0]["sale_price"], 5800)
        self.assertEqual(surv[0]["discount_rate"], 51)

    @patch.object(push_deals, "ENABLE_SCHEDULED_FLYER_SLOTS", True)
    def test_scheduled_slot_priority_and_empty_slot_kept_open(self):
        kst = push_deals.KST
        slot1_dt = datetime(2026, 12, 10, 8, 2, tzinfo=kst)
        slot1_ts = int(slot1_dt.timestamp())
        quota = {"date": "20261210", "community_sent": 0, "goldbox_sent": 0, "flushed_slots": []}
        queue = [{
            "deal_id": "dt_dead",
            "product_id": "201",
            "option_key": "pid:201:vid:1",
            "source": "direct_tracker",
            "clean_title": "비비고 만두 1kg",
            "orig_price": 10000,
            "sale_price": 5000,
            "discount_rate": 50,
            "shipping_label": "와우 무료배송",
            "queued_at": slot1_ts - 600,
        }]
        self.assertTrue(push_deals.should_flush_slot_before_background_observe(queue, quota, now_dt=slot1_dt))
        with patch.object(push_deals, "_count_d1_slot_posts_sent", return_value=(0, 0, set())), \
             patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **_kw: b), \
             patch.object(push_deals, "_refresh_posted_price"), \
             patch.object(push_deals, "save_flyer_queue"), \
             patch.object(push_deals, "save_post_quota"):
            sent = push_deals.flush_flyer_queue(queue, quota, now_dt=slot1_dt, now_ts=slot1_ts)
        self.assertEqual(sent, 0)
        self.assertEqual([it["deal_id"] for it in queue], ["dt_dead"])
        self.assertNotIn("20261210:1", quota["flushed_slots"])

    def test_check_and_mark_closed_posts_checks_two_items_on_fresh_post(self):
        now_utc_iso = (datetime.now(push_deals.KST) - timedelta(minutes=25)).isoformat()
        fresh_post = {
            "message_id": 888,
            "posted_at": now_utc_iso,
            "items": [
                {"source": "direct_tracker", "source_url": "", "product_id": "1", "deeplink": "https://link.coupang.com/a/1", "option_key": "pid:1:vid:11", "sale_price": 3000, "orig_price": 6000},
                {"source": "direct_tracker", "source_url": "", "product_id": "2", "deeplink": "https://link.coupang.com/a/2", "option_key": "pid:2:vid:22", "sale_price": 4000, "orig_price": 8000},
                {"source": "direct_tracker", "source_url": "", "product_id": "3", "deeplink": "https://link.coupang.com/a/3", "option_key": "pid:3:vid:33", "sale_price": 5000, "orig_price": 9000},
            ],
            "inline_kb": [
                [{"text": "1번", "url": "https://link.coupang.com/a/1"}],
                [{"text": "2번", "url": "https://link.coupang.com/a/2"}],
                [{"text": "3번", "url": "https://link.coupang.com/a/3"}],
            ],
        }
        checked_pids = []
        push_deals._reset_search_api_budget()
        with patch.object(push_deals, "fetch_active_posted_messages", return_value=[fresh_post]), \
             patch.object(push_deals, "_refresh_posted_price", side_effect=lambda it, _dt: checked_pids.append(it["product_id"])), \
             patch.object(push_deals, "update_posted_message", return_value=True):
            push_deals.check_and_mark_closed_posts(hours=24, min_recheck_min=30, limit=8)
        self.assertEqual(checked_pids, ["1", "2"])

    def test_price_condition_tags_caption_and_strip_d1_chart_points(self):
        self.assertEqual(fr.format_price_condition_tag({"price_condition": "coupon"}), "쿠폰적용가")
        self.assertEqual(fr.format_price_condition_tag({"price_condition": "wow"}), "와우전용가")
        self.assertEqual(fr.format_price_condition_tag({"price_condition": "wow_coupon"}), "와우·쿠폰가")
        self.assertEqual(fr.format_price_condition_tag({"price_condition": "쿠폰할인"}), "쿠폰적용가")

        deal = {
            "deal_id": "cond_1",
            "item_id": "778",
            "source": "arca",
            "source_url": "https://arca.live/b/hotdeal/901",
            "shipping_type": "wow_free",
            "collection_run": "first-run",
            "queued_at": 12345,
            "product_id": "777",
            "clean_title": "하리보 골드베렌 젤리 14개입",
            "short_title": "하리보 젤리",
            "orig_price": 5000,
            "sale_price": 3490,
            "discount_rate": 30,
            "shipping_label": "와우 무료배송",
            "price_condition": "wow_coupon",
            "deeplink": "https://link.coupang.com/a/haribo",
            "price_history_points": [["2026-12-01", 4900]] * 7,
        }
        cap, kb = fr.format_flyer_caption_and_buttons([deal])
        self.assertIn("와우·쿠폰가", cap)
        self.assertIn("가격·재고는 수시로 변동될 수 있습니다", cap)

        recorded = []
        with patch.object(push_deals, "register_posted_message", side_effect=lambda mid, cid, cap_s, items, kb_s, **_kw: recorded.append(items) or True), \
             patch.object(push_deals, "enqueue_category_alerts"):
            push_deals._register_posted_batch(901, cap, [deal], kb)
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0][0]["collection_run"], "first-run")
        self.assertEqual(recorded[0][0]["published_run"], push_deals._COLLECTION_RUN_ID)
        self.assertEqual(recorded[0][0]["queued_at"], 12345)
        self.assertNotIn("price_history_points", recorded[0][0])
        self.assertEqual(recorded[0][0]["price_condition"], "wow_coupon")

        with patch.object(push_deals, "fetch_active_posted_messages", return_value=[{"items": recorded[0]}]):
            recap, = push_deals.build_evening_best_candidates()
        for key in ("item_id", "source_url", "shipping_type"):
            self.assertEqual(recap[key], deal[key])

    def test_price_series_dealbago_low_sample_hide_and_single_card_chart(self):
        import deal_discovery as dd
        import io
        import numpy as np

        now_dt = datetime(2026, 12, 10, 9, 0, tzinfo=push_deals.KST)
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "series.db"))
            for i, p_val in enumerate([18900, 18500, 17900, 18200, 17700, 16900, 13540]):
                obs_dt = now_dt - timedelta(days=6 - i)
                db.record_observation(
                    option_key="pid:9001:vid:1",
                    product_id="9001",
                    total_price=p_val,
                    sale_price=p_val,
                    shipping_fee=0,
                    orig_price=0,
                    shipping_type="wow_free",
                    category="food",
                    source="direct_tracker",
                    now=obs_dt,
                )
            series = db.get_option_price_series("pid:9001:vid:1", shipping_type=("free", "wow_free"), days=30, now=now_dt)
            self.assertEqual(len(series), 7)
            self.assertEqual(series[-1][1], 13540)

            queue = []
            seen = set()
            drop_low_sample = {"tier": "verified_5d", "base_price": 17700, "drop_pct": 24, "distinct_days": 3, "is_new_low": False}
            drop_low_sample["external_chart"] = {
                "coupang_url": "https://www.coupang.com/vp/products/9001",
                "comparison_price": 18500, "baseline_source": "lowchart", "observed_min": 13540,
            }
            item_meta = {
                "deal_id": "d_3day", "is_rocket": True,
                "product_id": "9001",
                "option_key": "pid:9001:vid:1",
                "clean_title": "코카콜라 제로 355ml 24캔",
                "orig_price": 17700,
                "sale_price": 13540,
                "discount_rate": 24,
                "shipping_type": "wow_free",
                "shipping_label": "와우 무료배송",
                "deeplink": "https://link.coupang.com/a/coke",
            }
            with patch.object(push_deals, "register_tracked_link", return_value="https://link.coupang.com/a/coke"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "_enqueue_immediate_category_dm"):
                ok = push_deals._enqueue_verified_direct_drop(item_meta, drop_low_sample, seen, queue, now_dt=now_dt, price_db=db)
            self.assertTrue(ok)
            self.assertNotIn("3일 관측", queue[0]["observed_low_label"])
            self.assertEqual(queue[0]["comparison_label"], "")
            self.assertNotIn("30일", queue[0]["evidence_badge"])
            self.assertEqual(len(queue[0].get("price_history_points") or []), 7)

        # Single card renders chart ONLY for >= 7 varying points
        base_deal = {
            "clean_title": "코카콜라 제로 355ml 24캔",
            "orig_price": 17700,
            "sale_price": 13540,
            "discount_rate": 24,
            "comparison_label": "30일 평균",
            "observed_days": 30,
            "shipping_label": "와우 무료배송",
            "price_condition": "coupon",
        }
        fake_prod = Image.new("RGB", (300, 300), (200, 30, 30))
        hv, eb = fr.resolve_fonts()
        png_no_chart = fr._draw_single_rich_card(Image.new("RGB", (1560, 980)), dict(base_deal), fake_prod, hv, eb)
        png_short = fr._draw_single_rich_card(
            Image.new("RGB", (1560, 980)),
            dict(base_deal, price_history_points=series[:6]),
            fake_prod, hv, eb,
        )
        png_flat = fr._draw_single_rich_card(
            Image.new("RGB", (1560, 980)),
            dict(base_deal, price_history_points=[[f"2026-12-0{i+1}", 15000] for i in range(7)]),
            fake_prod, hv, eb,
        )
        png_with_chart = fr._draw_single_rich_card(
            Image.new("RGB", (1560, 980)),
            dict(base_deal, price_history_points=series),
            fake_prod, hv, eb,
        )
        self.assertEqual(np.array(Image.open(io.BytesIO(png_no_chart))).tobytes(), np.array(Image.open(io.BytesIO(png_short))).tobytes())
        self.assertEqual(np.array(Image.open(io.BytesIO(png_no_chart))).tobytes(), np.array(Image.open(io.BytesIO(png_flat))).tobytes())
        self.assertNotEqual(np.array(Image.open(io.BytesIO(png_no_chart))).tobytes(), np.array(Image.open(io.BytesIO(png_with_chart))).tobytes())

        # Dealbago returns price_history_points
        fake_hist = ",".join(
            f'{{\\"observedAt\\":\\"2026-12-{d:02d}T01:00:00Z\\",\\"price\\":{p}}}'
            for d, p in [
                (1, 18000), (2, 17800), (3, 17900), (4, 17700), (5, 17500),
                (6, 17700), (7, 17600), (8, 17400), (9, 17000), (10, 13540),
            ]
        )
        fake_html = (
            '<html><head>'
            '<script type="application/ld+json">'
            '{"@type":"Product","name":"코카콜라 제로 24캔","image":"https://thumbnail.coupangcdn.com/x.jpg",'
            '"offers":{"@type":"Offer","price":13540,"priceCurrency":"KRW","availability":"https://schema.org/InStock","url":"https://www.coupang.com/vp/products/9001?itemId=11&vendorItemId=22"}}'
            '</script>'
            f'<script>self.__next_f.push([1,"\\"history\\":[{fake_hist}] 로켓배송"])</script>'
            '</head><body>'
            '<div><h1>코카콜라 제로 24캔</h1><span>로켓배송</span></div>'
            '<a href="https://www.coupang.com/vp/products/9001?itemId=11&vendorItemId=22">구매</a>'
            '</body></html>'
        )
        db_res = dd._dealbago_detail("9001", "11", "22", 13540, lambda _u: fake_html, now_dt, prefetched_raw=fake_html)
        self.assertTrue(db_res.get("coupang_url"))
        self.assertGreaterEqual(len(db_res.get("price_history_points") or []), 10)

    def test_multicard_honest_charts_and_dealbago_series_expansion(self):
        import io
        import deal_discovery as dd
        import numpy as np

        now_dt = datetime(2026, 12, 10, 12, 30, tzinfo=push_deals.KST)

        # 1) _chart_detail_with_fallback preserves prefetched Dealbago history even when Lowchart passes first
        lowchart_ok_html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"Product","sku":"9001-11","name":"코카콜라 제로 24캔",'
            '"image":"https://thumbnail.coupangcdn.com/x.jpg",'
            '"offers":{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":13540},'
            '"aggregateRating":{"@type":"AggregateRating","ratingValue":4.8,"reviewCount":400},'
            '"description":"(12/10 기준)","additionalProperty":['
            '{"name":"관측 평균가","value":"18,000원"},'
            '{"name":"관측 최저가","value":"13,540원"},'
            '{"name":"관측 최고가","value":"18,500원"},'
            '{"name":"배송","value":"로켓배송"}]}</script>'
            '</head><body>3주 평균<a data-lc-vendor-item-id="22">쿠팡에서 보기</a></body></html>'
        )
        fake_hist = ",".join(
            f'{{\\"observedAt\\":\\"2026-12-{d:02d}T01:00:00Z\\",\\"price\\":{p}}}'
            for d, p in [
                (1, 18000), (2, 17900), (3, 18100), (4, 17800), (5, 17700),
                (6, 17900), (7, 17600), (8, 17500), (9, 17200), (10, 13540),
            ]
        )
        dealbago_ok_html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"Product","name":"코카콜라 제로 24캔","image":"https://thumbnail.coupangcdn.com/x.jpg",'
            '"offers":{"@type":"Offer","price":13540,"priceCurrency":"KRW","availability":"https://schema.org/InStock"}}'
            '</script>'
            f'<script>self.__next_f.push([1,"\\"history\\":[{fake_hist}] 로켓배송"])</script>'
            '</head><body><a href="https://www.coupang.com/vp/products/9001?itemId=11&vendorItemId=22">구매</a></body></html>'
        )
        fb_res = dd._chart_detail_with_fallback(
            "9001", "11", "22", 13540, lambda _u: lowchart_ok_html, now_dt, prefetched_dealbago_raw=dealbago_ok_html
        )
        self.assertEqual(fb_res.get("baseline_source"), "lowchart")
        self.assertGreaterEqual(len(fb_res.get("price_history_points") or []), 10)

        # 2) fetch_dealbago_chart_series enforces freshness, option match, and scale sanity
        self.assertEqual(
            len(dd.fetch_dealbago_chart_series("9001", "11", "22", 13540, lambda _u: dealbago_ok_html, now=now_dt)),
            10,
        )
        self.assertEqual(
            dd.fetch_dealbago_chart_series("9001", "11", "999999", 13540, lambda _u: dealbago_ok_html, now=now_dt),
            [],
        )
        self.assertEqual(
            dd.fetch_dealbago_chart_series("9001", "11", "22", 95000, lambda _u: dealbago_ok_html, now=now_dt),
            [],
        )
        stale_hist = ",".join(
            f'{{\\"observedAt\\":\\"2026-11-{d:02d}T01:00:00Z\\",\\"price\\":{p}}}'
            for d, p in [(10, 18000), (11, 17900), (12, 17800), (13, 17700), (14, 17600), (15, 17500), (16, 13540)]
        )
        stale_html = dealbago_ok_html.replace(fake_hist, stale_hist)
        self.assertEqual(
            dd.fetch_dealbago_chart_series("9001", "11", "22", 13540, lambda _u: stale_html, now=now_dt),
            [],
        )

        # 3) _ensure_batch_price_history_points enriches missing >=6-digit items via Dealbago and skips short test IDs
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "enrich.db"))
            b_items = [
                {
                    "product_id": "21183056",
                    "option_key": "pid:21183056:vid:22",
                    "sale_price": 13540,
                    "shipping_type": "wow_free",
                },
                {
                    "product_id": "1001",
                    "option_key": "pid:1001:vid:22",
                    "sale_price": 13540,
                    "shipping_type": "free",
                },
            ]
            fetches = []
            with patch.object(
                dd,
                "fetch_dealbago_chart_series",
                side_effect=lambda pid, *_a, **_kw: fetches.append(pid) or [[f"2026-12-0{i+1}", 17000 - i * 200] for i in range(8)],
            ):
                push_deals._ensure_batch_price_history_points(b_items, price_db=db, now_dt=now_dt)
            self.assertEqual(fetches, ["21183056"])
            self.assertEqual(len(b_items[0].get("price_history_points") or []), 9)
            self.assertEqual(b_items[0]["price_history_points"][-1], ["2026-12-10", 13540])
            self.assertIsNone(b_items[1].get("price_history_points"))

        # 4) 최소 48% 스팬 가드 기반 Y축 비율 계산 단위 검증 (16% 과장 방지, 24% 코카콜라, 43% 급락, 극단 하락 하한=0)
        lo16, hi16 = fr._compute_chart_y_bounds([10000, 10300, 9900, 8400], 10000)
        frac_16 = (8400 - lo16) / (hi16 - lo16)
        self.assertGreater(frac_16, 0.50)

        lo24, hi24 = fr._compute_chart_y_bounds([17700, 19400, 17500, 13540], 17700)
        frac_24 = (13540 - lo24) / (hi24 - lo24)
        self.assertGreaterEqual(frac_24, 0.20)
        self.assertLessEqual(frac_24, 0.42)

        lo43, hi43 = fr._compute_chart_y_bounds([29900, 30800, 29500, 17000], 29900)
        frac_43 = (17000 - lo43) / (hi43 - lo43)
        self.assertLess(frac_43, 0.22)
        self.assertLess(frac_43, frac_24)
        self.assertLess(frac_24, frac_16)

        lo_ext, hi_ext = fr._compute_chart_y_bounds([10000, 9500, 800], 10000)
        self.assertGreaterEqual(lo_ext, 0.0)
        self.assertGreater(hi_ext, 10000.0)

        # 5) 1, 2, 3, 4-card layouts render charts cleanly + honest min-span scaling separates 16% vs 45% drop heights
        series_16 = [[f"2026-12-{i+1:02d}", 10000 - (i % 2) * 200] for i in range(11)] + [["2026-12-12", 8400]]
        series_45 = [[f"2026-12-{i+1:02d}", 10000 - (i % 2) * 200] for i in range(11)] + [["2026-12-12", 5500]]
        d_base = {
            "product_id": "21183056",
            "clean_title": "테스트 상품 A 1kg",
            "orig_price": 10000,
            "comparison_label": "30일 평균",
            "observed_days": 30,
            "shipping_label": "와우 무료배송",
            "price_condition": "coupon",
        }
        d_16 = {**d_base, "sale_price": 8400, "discount_rate": 16, "price_history_points": series_16}
        d_45 = {**d_base, "sale_price": 5500, "discount_rate": 45, "price_history_points": series_45}
        d_plain = {**d_base, "sale_price": 8400, "discount_rate": 16}

        neutral_img = Image.new("RGB", (300, 300), (240, 240, 240))
        with patch.object(fr, "resolve_clean_product_image", return_value=neutral_img):
            # Single card min-span Y-axis check: 16% endpoint sits noticeably higher (smaller Y) than 45% endpoint
            png_16 = fr.render_hotdeal_flyer([d_16])
            png_45 = fr.render_hotdeal_flyer([d_45])
            arr_16 = np.array(Image.open(io.BytesIO(png_16)))
            arr_45 = np.array(Image.open(io.BytesIO(png_45)))
            # Region inside chart right half (x=[500..740], y=[190..350]) looking for crimson dot + rose pill text
            sub_16 = arr_16[190:350, 500:740]
            sub_45 = arr_45[190:350, 500:740]
            ys_16 = np.where((sub_16[:, :, 0] > 185) & (sub_16[:, :, 1] < 75) & (sub_16[:, :, 2] < 105))[0]
            ys_45 = np.where((sub_45[:, :, 0] > 185) & (sub_45[:, :, 1] < 75) & (sub_45[:, :, 2] < 105))[0]
            self.assertGreater(len(ys_16), 20)
            self.assertGreater(len(ys_45), 20)
            self.assertLess(float(ys_16.mean()) + 10.0, float(ys_45.mean()))

            # 30일 최저가 우상단 배지 토글 시 이미지 차이 검증
            png_16_low = fr.render_hotdeal_flyer([{**d_16, "is_30d_low": True}])
            self.assertNotEqual(
                np.array(Image.open(io.BytesIO(png_16))).tobytes(),
                np.array(Image.open(io.BytesIO(png_16_low))).tobytes(),
            )

            # 2-card, 3-card (wide + bottom 2), and 4-card layouts visibly differ when charts are attached
            for batch_charts, batch_plain in (
                ([d_16, d_45], [d_plain, {**d_plain, "sale_price": 5500, "discount_rate": 45}]),
                ([d_16, d_45, d_16], [d_plain, {**d_plain, "sale_price": 5500, "discount_rate": 45}, d_plain]),
                ([d_16, d_45, d_16, d_plain], [d_plain, {**d_plain, "sale_price": 5500, "discount_rate": 45}, d_plain, d_plain]),
            ):
                b_with = np.array(Image.open(io.BytesIO(fr.render_hotdeal_flyer(batch_charts)))).tobytes()
                b_without = np.array(Image.open(io.BytesIO(fr.render_hotdeal_flyer(batch_plain)))).tobytes()
                self.assertNotEqual(b_with, b_without)

    def test_serialize_waiting_flyer_items(self):
        q = [
            {
                "clean_title": "안전하지 않은 링크 세제 2L",
                "category": "living",
                "orig_price": 20000,
                "sale_price": 14000,
                "discount_rate": 30,
                "shipping_label": "무료배송",
                "source": "dealbago",
                "hotdeal_score": 71.0,
                "queued_at": 1796900100,
                "deeplink": "https://hotpang-click.example.workers.dev/r/bad",
                "price_history_points": [["2026-12-01", 20000], ["2026-12-10", 14000]],
            },
            {
                "clean_title": "리솔라 멸균 우유 1L 12개",
                "category": "food",
                "orig_price": 30601,
                "sale_price": 13600,
                "discount_rate": 55,
                "shipping_label": "로켓와우 무료배송",
                "source": "arca",
                "is_30d_low": True,
                "hotdeal_score": 92.5,
                "queued_at": 1796900200,
                "deeplink": "https://link.coupang.com/a/milk1",
                "price_history_points": [[f"2026-12-{i+1:02d}", 25000] for i in range(14)],
            },
            {
                "clean_title": "로지텍 무선 마우스",
                "category": "it",
                "orig_price": 50000,
                "sale_price": 35000,
                "discount_rate": 30,
                "shipping_label": "무료배송",
                "source": "ppomppu",
                "hotdeal_score": 80.0,
                "queued_at": 1796900150,
                "deeplink": "https://link.coupang.com/re/AFFSDP?pageKey=123",
            },
        ]
        out = push_deals._serialize_waiting_flyer_items(q, max_items=10)
        self.assertEqual([x["title"] for x in out], [
            "리솔라 멸균 우유 1L 12개",
            "로지텍 무선 마우스",
            "안전하지 않은 링크 세제 2L",
        ])
        self.assertEqual([x["bucket"] for x in out], ["food", "it", "living"])
        self.assertEqual(out[0]["url"], "https://link.coupang.com/a/milk1")
        self.assertEqual(out[1]["url"], "https://link.coupang.com/re/AFFSDP?pageKey=123")
        self.assertEqual(out[2]["url"], "")
        self.assertEqual(out[0]["chart_days"], 14)
        self.assertEqual(out[2]["chart_days"], 2)
        self.assertTrue(out[0]["is_30d_low"])

    def test_dealbago_21d_freshness_lowchart_summary_and_bar_chart(self):
        import io
        import json
        import numpy as np
        import deal_discovery as dd

        # 1) Dealbago 21d freshness window: 12d old series passes, 25d old series fails
        def make_db_html(last_day_offset):
            end_d = datetime(2026, 12, 11, tzinfo=push_deals.KST) - timedelta(days=last_day_offset)
            hist = [
                {"observedAt": (end_d - timedelta(days=i)).strftime("%Y-%m-%dT01:00:00Z"), "price": 12000 + (i % 3) * 400}
                for i in range(9, -1, -1)
            ]
            payload = json.dumps({"history": hist})
            return (
                '<a href="https://www.coupang.com/vp/products/9304032433?itemId=23695638878&vendorItemId=91009003594">buy</a>'
                f'<script>self.__next_f.push([1,{json.dumps(payload)}])</script>'
            )

        now_dt = datetime(2026, 12, 11, 9, 0, tzinfo=push_deals.KST)
        pts_12d = dd._extract_validated_dealbago_series(make_db_html(12), "9304032433", "23695638878", "91009003594", 8900, now_dt)
        pts_25d = dd._extract_validated_dealbago_series(make_db_html(25), "9304032433", "23695638878", "91009003594", 8900, now_dt)
        self.assertEqual(len(pts_12d), 10)
        self.assertEqual(pts_25d, [])

        # 2) fetch_lowchart_price_summary: valid below-mean returns summary, above/at-mean (#778 style) returns {}
        lc_html = (
            '<script>window.__LC_PRODUCT__ = '
            + json.dumps({
                "product_id": "7842509309",
                "item_id": "18037772796",
                "vendor_item_id": "90782940182",
                "modified_at": datetime.now(push_deals.KST).isoformat(),
                "factors": {"highest": 25000, "mean": 17690, "lowest": 17450, "is_lowest": False},
            })
            + ';</script>'
        )
        ok_sum = dd.fetch_lowchart_price_summary("7842509309", "18037772796", "90782940182", 13600, lambda _u: lc_html)
        self.assertEqual(ok_sum, {"highest": 25000, "mean": 17690, "lowest": 17450, "is_lowest": True})
        no_sum = dd.fetch_lowchart_price_summary("7842509309", "18037772796", "90782940182", 18000, lambda _u: lc_html)
        self.assertEqual(no_sum, {})

        # 3) Horizontal comparison bar chart visibly renders on 1, 2, 3, and 4-card layouts when line points are absent
        d_plain = {
            "product_id": "7842509309",
            "clean_title": "리솔라 멸균 우유 1L 12개",
            "orig_price": 30601,
            "sale_price": 13600,
            "discount_rate": 55,
            "comparison_label": "동종 평균단가",
            "shipping_label": "로켓와우 무료배송",
        }
        d_bar = {**d_plain, "price_range_summary": {"highest": 25000, "mean": 17690, "lowest": 17450, "is_lowest": True}}
        d_bar_vip = {
            "product_id": "8680030286",
            "clean_title": "삼성 비스포크 905L 4도어 냉장고",
            "orig_price": 2640000,
            "sale_price": 1015280,
            "discount_rate": 61,
            "shipping_label": "와우 무료배송",
            "price_range_summary": {"highest": 2199000, "mean": 1752159, "lowest": 1070000, "is_lowest": True},
        }
        d_plain_vip = {k: v for k, v in d_bar_vip.items() if k != "price_range_summary"}

        neutral_img = Image.new("RGB", (300, 300), (240, 240, 240))
        with patch.object(fr, "resolve_clean_product_image", return_value=neutral_img):
            for batch_bar, batch_no in (
                ([d_bar], [d_plain]),
                ([d_bar, d_bar_vip], [d_plain, d_plain_vip]),
                ([d_bar, d_bar_vip, d_bar], [d_plain, d_plain_vip, d_plain]),
                ([d_bar, d_bar_vip, d_bar, d_plain], [d_plain, d_plain_vip, d_plain, d_plain]),
            ):
                b_bar = np.array(Image.open(io.BytesIO(fr.render_hotdeal_flyer(batch_bar)))).tobytes()
                b_no = np.array(Image.open(io.BytesIO(fr.render_hotdeal_flyer(batch_no)))).tobytes()
                self.assertNotEqual(b_bar, b_no)

    def test_lowchart_reference_requires_seller_and_date_and_checks_own_low(self):
        import json
        import deal_discovery as dd

        now = datetime(2026, 12, 11, 12, tzinfo=push_deals.KST)
        pid, iid, vid = "123456", "234567", "345678"
        payload = {
            "product_id": pid, "item_id": iid, "vendor_item_id": vid,
            "modified_at": now.isoformat(), "price": 18000,
            "factors": {"highest": 20000, "mean": 18000, "lowest": 15000, "is_lowest": True},
        }

        def with_script(**changes):
            html = '<script>window.__LC_PRODUCT__ = ' + json.dumps({**payload, **changes}) + ';</script>'
            return dd._parse_lowchart_market_stats(html, pid, iid, vid, 16000, now)

        self.assertFalse(with_script()["price_range_summary"]["is_lowest"])
        for changes in ({"vendor_item_id": ""}, {"vendor_item_id": "777777"},
                        {"modified_at": ""}, {"modified_at": "날짜 불명"}):
            with self.subTest(changes=changes):
                self.assertEqual(with_script(**changes), {})

        def with_structured_data(description, seller):
            record = {"@type": "Product", "sku": f"{pid}-{iid}", "description": description,
                      "offers": {"price": 18000},
                      "additionalProperty": [{"name": "관측 평균가", "value": "18,000원"}]}
            html = f'<script type="application/ld+json">{json.dumps(record)}</script>{seller}'
            return dd._parse_lowchart_market_stats(html, pid, iid, vid, 16000, now)

        seller = f'<a data-lc-vendor-item-id="{vid}">쿠팡에서 보기</a>'
        self.assertEqual(with_structured_data("(12/11 기준)", seller)["comparison_price"], 18000)
        self.assertEqual(with_structured_data("(12/11 기준)", ""), {})
        self.assertEqual(with_structured_data("(11/11 기준)", seller), {})

    def test_usual_selling_price_baseline_blocks_msrp_illusion_and_rewrites_honest_discount(self):
        import json
        import deal_discovery as dd

        now_dt = datetime.now(push_deals.KST)

        def make_lc_html(pid, iid, vid, cur_p, mean_p, lo_p, hi_p, mod_days_ago=23, is_lowest=False):
            mod_dt = now_dt - timedelta(days=mod_days_ago)
            mod_iso = mod_dt.strftime("%Y-%m-%dT10:00:00")
            ld_obj = {
                "@type": "Product",
                "sku": f"{pid}-{iid}",
                "name": f"상품 {pid}",
                "description": f"({mod_dt.month}/{mod_dt.day} 기준)",
                "offers": {"priceCurrency": "KRW", "availability": "https://schema.org/InStock", "price": cur_p},
                "aggregateRating": {"@type": "AggregateRating", "ratingValue": 5.0, "reviewCount": 2050},
                "additionalProperty": [
                    {"name": "관측 평균가", "value": f"{mean_p:,}원"},
                    {"name": "관측 최저가", "value": f"{lo_p:,}원"},
                    {"name": "관측 최고가", "value": f"{hi_p:,}원"},
                    {"name": "배송", "value": "로켓배송"},
                ],
            }
            payload = {
                "product_id": pid,
                "item_id": iid,
                "vendor_item_id": vid,
                "price": cur_p,
                "modified_at": mod_iso,
                "rating": 5.0,
                "rating_total_count": 2050,
                "factors": {
                    "mean": mean_p,
                    "lowest": lo_p,
                    "highest": hi_p,
                    "is_lowest": is_lowest,
                },
            }
            return (
                f'<script type="application/ld+json">{json.dumps(ld_obj, ensure_ascii=False)}</script>'
                f'<script>window.__LC_PRODUCT__ = {json.dumps(payload)};</script>'
                f'3주 평균<a data-lc-vendor-item-id="{vid}">쿠팡에서 보기</a>'
            ).encode("utf-8")

        def make_db_html(pid, iid, vid, prices, last_days_ago=1):
            end_d = now_dt.date() - timedelta(days=last_days_ago)
            hist = [
                {
                    "observedAt": (end_d - timedelta(days=len(prices) - 1 - idx)).strftime("%Y-%m-%dT02:00:00Z"),
                    "price": pv,
                }
                for idx, pv in enumerate(prices)
            ]
            return (
                f'<a href="https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={vid}">구매</a>'
                f'<script>self.__next_f.push([1,{json.dumps(json.dumps({"history": hist}))}])</script>'
            ).encode("utf-8")

        lc_778 = make_lc_html("6475321711", "19666459355", "81397533126", 50840, 48967, 48540, 51880, mod_days_ago=23)
        def make_it_page(price, base=48967, pid="6475321711", iid="19666459355", vid="81397533126"):
            offer = {"price": price, "priceCurrency": "KRW", "availability": "InStock",
                     "url": f"https://dealbago.com/coupang/{pid}?opt={vid}"}
            ld = json.dumps({"@type": "Product", "offers": offer})
            return (f'<div><h1>상품</h1>무료배송</div><script type="application/ld+json">{ld}</script>'.encode()
                    + make_db_html(pid, iid, vid, [base] * 10 + [price], last_days_ago=0))

        lc_777 = make_it_page(1015280, 1752159, "8680030286", "25202863043", "92197070941")
        lc_775 = make_lc_html("7842509309", "18037772796", "90782940182", 17690, 17690, 17450, 25000, mod_days_ago=0)

        # 1) #778 로지텍 리프트 (메이저 브랜드 + 출고가 102,000원 -> 49,780원 51%↓) vs 실측 평소 판매가 48,967원 -> 즉시 차단
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "baseline.db"))
            seen_1 = set()
            queue_1 = []
            funnel_1 = {}
            with patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_ocr_cache"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 patch.object(push_deals, "_fetch_discovery_page", return_value=make_it_page(49780)), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/logi") as mock_dl:
                ok_778 = push_deals.process_deal(
                    {"id": "arca_778", "title": "로지텍 리프트 버티컬 에르고노믹 마우스 49,780원", "link": "https://arca.live/b/hotdeal/778", "votes": 12, "downvotes": 0, "comments": 8},
                    lambda _u: {
                        "coupang_url": "https://www.coupang.com/vp/products/6475321711?itemId=19666459355&vendorItemId=81397533126",
                        "body_text": "정가 102,000원 -> 특가 49,780원 (51%↓) 무료배송",
                        "extracted_shipping": "무료배송",
                    },
                    "arca",
                    seen_1,
                    flyer_queue=queue_1,
                    ocr_cache={},
                    funnel_stats=funnel_1,
                )
            self.assertFalse(ok_778)
            self.assertEqual(queue_1, [])
            self.assertEqual(funnel_1["arca"]["reasons"]["it_rate"], 1)
            mock_dl.assert_not_called()

            # 2) #778 미약 할인 (출고가 102,000원 -> 47,000원, 실측 평소 판매가 48,967원 대비 4%↓ < IT 25%) -> 차단
            seen_2 = set()
            queue_2 = []
            funnel_2 = {}
            with patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_ocr_cache"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 patch.object(push_deals, "_fetch_discovery_page", return_value=make_it_page(47000)), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/logi2") as mock_dl2:
                ok_mild = push_deals.process_deal(
                    {"id": "arca_778_mild", "title": "로지텍 리프트 버티컬 에르고노믹 마우스 47,000원", "link": "https://arca.live/b/hotdeal/7781", "votes": 10, "downvotes": 0, "comments": 5},
                    lambda _u: {
                        "coupang_url": "https://www.coupang.com/vp/products/6475321711?itemId=19666459355&vendorItemId=81397533126",
                        "body_text": "정가 102,000원 -> 특가 47,000원 무료배송",
                        "extracted_shipping": "무료배송",
                    },
                    "arca",
                    seen_2,
                    flyer_queue=queue_2,
                    ocr_cache={},
                    funnel_stats=funnel_2,
                )
            self.assertFalse(ok_mild)
            self.assertEqual(queue_2, [])
            self.assertEqual(funnel_2["arca"]["reasons"]["it_rate"], 1)
            mock_dl2.assert_not_called()

            # 3) #778 진짜 특가 (출고가 102,000원 -> 34,900원, 평소 판매가 48,967원 대비 28%↓ >= 25%) -> 평소 판매가 기준 교정 통과
            seen_3 = set()
            queue_3 = []
            with patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_ocr_cache"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "_enqueue_immediate_category_dm"), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 patch.object(push_deals, "_fetch_discovery_page", return_value=make_it_page(34900)), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/logi3"):
                ok_real = push_deals.process_deal(
                    {"id": "arca_778_real", "title": "로지텍 리프트 버티컬 에르고노믹 마우스 34,900원", "link": "https://arca.live/b/hotdeal/7782", "votes": 10, "downvotes": 0, "comments": 5},
                    lambda _u: {
                        "coupang_url": "https://www.coupang.com/vp/products/6475321711?itemId=19666459355&vendorItemId=81397533126",
                        "body_text": "정가 102,000원 -> 특가 34,900원 무료배송",
                        "extracted_shipping": "무료배송",
                    },
                    "arca",
                    seen_3,
                    flyer_queue=queue_3,
                    ocr_cache={},
                )
            self.assertTrue(ok_real)
            self.assertEqual(queue_3[0]["orig_price"], 48967)
            self.assertEqual(queue_3[0]["discount_rate"], 28)
            self.assertEqual(queue_3[0]["comparison_label"], "최근 10일 관측 중앙값")
            self.assertEqual(queue_3[0]["it_market"]["days"], 10)
            # 외부 차트와 자체 실측 배지의 증거 기준을 분리한다.
            self.assertFalse(queue_3[0]["is_30d_low"])
            self.assertEqual(queue_3[0]["history_badge"], "")

            # 4) #777 삼성 비스포크 (출고가 2,640,000원 -> 1,015,280원 61%↓) -> 평소 판매가 1,752,159원(42%↓) 교정 통과
            seen_4 = set()
            queue_4 = []
            with patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_ocr_cache"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "_enqueue_immediate_category_dm"), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 patch.object(push_deals, "is_quiet_hours", return_value=True), \
                 patch.object(push_deals, "_fetch_discovery_page", return_value=lc_777), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/bespoke"):
                ok_777 = push_deals.process_deal(
                    {"id": "ppom_777", "title": "삼성전자 비스포크 905L 4도어 냉장고 1,015,280원", "link": "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=777", "votes": 8, "downvotes": 0, "comments": 4},
                    lambda _u: {
                        "coupang_url": "https://www.coupang.com/vp/products/8680030286?itemId=25202863043&vendorItemId=92197070941",
                        "body_text": "정가 2,640,000원 -> 특가 1,015,280원 무료배송",
                        "extracted_shipping": "무료배송",
                    },
                    "ppomppu",
                    seen_4,
                    flyer_queue=queue_4,
                    ocr_cache={},
                )
            self.assertTrue(ok_777)
            self.assertEqual(queue_4[0]["orig_price"], 1752159)
            self.assertEqual(queue_4[0]["discount_rate"], 42)
            self.assertEqual(queue_4[0]["comparison_label"], "최근 10일 관측 중앙값")

            # 5) #775 리솔라 멸균우유 Track B 쿠폰가(정가 미표기 13,600원 vs 로우차트 현재가/평균 17,690원) -> 동종 단가 대신 3주 평균 23%↓ + fetch 1회만 호출
            lc_calls = []

            def fake_fetch_775(url):
                lc_calls.append(url)
                return lc_775

            seen_5 = set()
            queue_5 = []
            with patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_ocr_cache"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "_enqueue_immediate_category_dm"), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 patch.object(push_deals, "_fetch_discovery_page", side_effect=fake_fetch_775), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/risola"):
                ok_775 = push_deals.process_deal(
                    {"id": "arca_775", "title": "리솔라 멸균 우유 1L 12개 13,600원", "link": "https://arca.live/b/hotdeal/775", "votes": 10, "downvotes": 0, "comments": 5},
                    lambda _u: {
                        "coupang_url": "https://www.coupang.com/vp/products/7842509309?itemId=18037772796&vendorItemId=90782940182",
                        "body_text": "쿠폰 적용가 13,600원 로켓와우 무료배송",
                        "extracted_shipping": "와우 무료배송",
                    },
                    "arca",
                    seen_5,
                    flyer_queue=queue_5,
                    ocr_cache={},
                )
            self.assertTrue(ok_775)
            self.assertEqual(queue_5[0]["track"], "B")
            self.assertEqual(queue_5[0]["orig_price"], 17690)
            self.assertEqual(queue_5[0]["discount_rate"], 23)
            self.assertEqual(queue_5[0]["comparison_label"], "3주 평균")
            self.assertEqual(len([u for u in lc_calls if "lowchart.com" in u]), 1)

            # 6) Track B에서 평소 판매가 이상(18,000원 >= 평균 17,690원) 상품은 동종 단가(Track B4)로 구출되지 않고 차단
            for idx in range(1, 7):
                db.record_observation(
                    option_key=f"pid:{880000 + idx}:vid:{idx}",
                    product_id=str(880000 + idx),
                    total_price=28800,
                    sale_price=28800,
                    orig_price=36000,
                    shipping_type="wow_free",
                    category="food",
                    source="chart_seed",
                    metric_type="per_100ml",
                    metric_value=240.0,
                    unit_bucket="milk_soy",
                    now=now_dt - timedelta(days=idx),
                )
            seen_6 = set()
            queue_6 = []
            funnel_6 = {}
            with patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_ocr_cache"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 patch.object(push_deals, "_fetch_discovery_page", return_value=lc_775), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/milk_over") as mock_dl6:
                ok_over = push_deals.process_deal(
                    {"id": "arca_775_over", "title": "리솔라 멸균 우유 1L 12개 18,000원", "link": "https://arca.live/b/hotdeal/7751", "votes": 10, "downvotes": 0, "comments": 5},
                    lambda _u: {
                        "coupang_url": "https://www.coupang.com/vp/products/7842509309?itemId=18037772796&vendorItemId=90782940182",
                        "body_text": "18,000원 로켓와우 무료배송",
                        "extracted_shipping": "와우 무료배송",
                    },
                    "arca",
                    seen_6,
                    flyer_queue=queue_6,
                    ocr_cache={},
                    funnel_stats=funnel_6,
                )
            self.assertFalse(ok_over)
            self.assertEqual(queue_6, [])
            self.assertEqual(funnel_6["arca"]["reasons"]["low_discount"], 1)
            mock_dl6.assert_not_called()

        # 7) 로우차트 404 시 딜바고 30일 보합 이력 폴백 -> 차트 시계열은 비우고 comparison_price=49,000으로 가짜 반값 차단
        flat_db_html = make_db_html("6475321711", "19666459355", "81397533126", [49000] * 10, last_days_ago=1)

        def fetch_db_only(url):
            if "lowchart.com" in url:
                raise RuntimeError("404 Not Found")
            return flat_db_html

        ref_db = dd.lookup_market_price_reference("6475321711", "19666459355", "81397533126", 49500, fetch_db_only, now=now_dt)
        self.assertEqual(ref_db["comparison_price"], 49000)
        self.assertEqual(ref_db["observed_days"], 10)
        self.assertEqual(ref_db["comparison_label"], "10일 평균")
        self.assertNotIn("price_history_points", ref_db)
        ev_flat_block = push_deals.evaluate_deal_quality(
            {"votes": 12, "downvotes": 0, "comments": 8, **ref_db},
            "arca",
            {"orig_price": 100000, "final_price": 49500, "discount_rate": 50, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
            "로지텍 무선 마우스",
            "",
        )
        self.assertFalse(ev_flat_block["passed"])
        self.assertEqual(ev_flat_block["reason"], "it_option")
        self.assertEqual(ev_flat_block["baseline_price"], 0)

        # 8) 안전장치: 옵션(vid) 불일치, 10배 스케일 불일치, 90일 초과 노후 데이터 -> 빈 dict(fail-open)
        self.assertEqual(
            dd.lookup_market_price_reference("6475321711", "19666459355", "99999999999", 49780, lambda _u: lc_778, now=now_dt),
            {},
        )
        self.assertEqual(
            dd.lookup_market_price_reference("6475321711", "19666459355", "81397533126", 497800, lambda _u: lc_778, now=now_dt),
            {},
        )
        lc_stale = make_lc_html("6475321711", "19666459355", "81397533126", 50840, 48967, 48540, 51880, mod_days_ago=95)
        self.assertEqual(
            dd.lookup_market_price_reference("6475321711", "19666459355", "81397533126", 49780, lambda _u: lc_stale, now=now_dt),
            {},
        )

    def test_expanded_lowchart_dealbago_sources_and_jirum_coupon_rescue(self):
        import json
        import deal_discovery as dd

        now_dt = datetime(2026, 12, 13, 14, 15, tzinfo=push_deals.KST)

        # 1) Lowchart 3페이지(/price-drops, /below-usual, /) 스캔 + 중복 제거 + 순환 병합 + 일부 실패 내성
        def make_lc_list(rows):
            return "".join(
                f'<div class="rc-card"><a data-lc-cta-name="card_title">{t}</a>'
                f'<a class="rc-card-meta-link" href="/{pid}-{iid}" data-lc-vendor-item-id="{vid}">'
                f'<span class="d-cp-price">{pr:,} 원</span></a></div>'
                for pid, iid, vid, pr, t in rows
            ).encode("utf-8")

        lc_pages = {
            dd.LOWCHART + "/price-drops": make_lc_list([
                ("101", "201", "301", 10000, "급락1"),
                ("102", "202", "302", 11000, "급락2"),
                ("103", "203", "303", 12000, "급락3"),
            ]),
            dd.LOWCHART + "/below-usual": make_lc_list([
                ("102", "202", "302", 11000, "중복급락2"),
                ("201", "301", "401", 13000, "평소이하1"),
                ("202", "302", "402", 14000, "평소이하2"),
            ]),
            dd.LOWCHART + "/": make_lc_list([
                ("301", "401", "501", 15000, "홈최저1"),
                ("302", "402", "502", 16000, "홈최저2"),
            ]),
        }
        lc_merged = dd.list_price_drops(lambda u: lc_pages[u])
        self.assertEqual(
            [r["title"] for r in lc_merged],
            ["급락1", "급락2", "평소이하1", "홈최저1", "급락3", "평소이하2", "홈최저2"],
        )
        # /below-usual 500 에러 시에도 /price-drops 와 / 는 정상 병합
        def fetch_lc_partial(u):
            if "/below-usual" in u:
                raise RuntimeError("temporary 500")
            return lc_pages[u]

        lc_partial = dd.list_price_drops(fetch_lc_partial)
        self.assertEqual([r["title"] for r in lc_partial], ["급락1", "급락2", "홈최저1", "급락3", "홈최저2"])

        # 2) Dealbago 7개 핵심 카테고리 확장 + 상위 10개 이내 전 분야 고르게 포함
        def make_db_list(rows):
            return "".join(
                f'<a href="/coupang/{pid}?opt={vid}">{title} {pr:,}원 ▼ 22.0 %</a>'
                for pid, vid, pr, title in rows
            ).encode("utf-8")

        db_pages = {
            dd.DEALBAGO + "/coupang?dc=20": make_db_list([
                ("9001", "1", 10000, "메인1"),
                ("9002", "2", 11000, "메인2"),
                ("9003", "3", 12000, "메인3"),
            ]),
            dd.DEALBAGO + "/coupang?cat=1016&dc=10": make_db_list([("9101", "11", 50000, "IT상품")]),
            dd.DEALBAGO + "/coupang?cat=1012&dc=20": make_db_list([("9102", "12", 15000, "식품상품")]),
            dd.DEALBAGO + "/coupang?cat=1014&dc=20": make_db_list([("9103", "13", 16000, "생활상품")]),
            dd.DEALBAGO + "/coupang?cat=1013&dc=20": make_db_list([("9104", "14", 17000, "주방상품")]),
            dd.DEALBAGO + "/coupang?cat=1010&dc=20": make_db_list([("9105", "15", 18000, "뷰티상품")]),
            dd.DEALBAGO + "/coupang?cat=1024&dc=20": make_db_list([("9106", "16", 19000, "헬스상품")]),
            dd.DEALBAGO + "/coupang?cat=1029&dc=20": make_db_list([("9107", "17", 20000, "반려상품")]),
        }
        db_merged = dd.list_candidates("dealbago", lambda u: db_pages[u])
        self.assertEqual(
            [r["id"] for r in db_merged[:10]],
            [
                "dealbago_9001_1_10000",
                "dealbago_9002_2_11000",
                "dealbago_9101_11_50000",
                "dealbago_9102_12_15000",
                "dealbago_9103_13_16000",
                "dealbago_9104_14_17000",
                "dealbago_9105_15_18000",
                "dealbago_9106_16_19000",
                "dealbago_9107_17_20000",
                "dealbago_9003_3_12000",
            ],
        )

        # 3) 지름알림 3시간 이내 쿠폰·와우 특가 안전 구제 + 5단계 차단 가드 검증
        def make_jirum_page(price, hours_ago=0.5, vid="960111", body_extra=""):
            pub_iso = (now_dt - timedelta(hours=hours_ago)).isoformat()
            q = f"&vendorItemId={vid}" if vid else ""
            return (
                "<html><body><main>"
                "<script type=\"application/ld+json\">"
                + json.dumps({
                    "@type": "Product",
                    "name": "오레오 민트초코 샌드위치 쿠키 80g 6개",
                    "offers": {"priceCurrency": "KRW", "availability": "https://schema.org/InStock", "price": price, "seller": {"name": "쿠팡"}},
                }, ensure_ascii=False)
                + "</script>"
                "<script type=\"application/ld+json\">"
                + json.dumps({
                    "@type": "ItemPage",
                    "isBasedOn": "https://arca.live/b/hotdeal/192057311",
                    "datePublished": pub_iso,
                })
                + "</script>"
                f'<a href="https://link.coupang.com/re/AFFSDP?pageKey=6867928523&itemId=18627165326{q}">구매하러 가기</a>'
                f"<p>혹시 판매가 종료된 상품인가요? 제보하기</p>{body_extra}"
                "</main></body></html>"
            ).encode("utf-8")

        def make_lc_chart(cur_p=6510, avg_p=6974, lo_p=6220, hi_p=8100, vid="960111", rev=1668, rat=5.0, ship="로켓배송"):
            return (
                "<html><body>3주 평균"
                '<script type="application/ld+json">'
                + json.dumps({
                    "@type": "Product",
                    "sku": "6867928523-18627165326",
                    "name": "오레오 민트초코 샌드위치 쿠키, 80g, 6개",
                    "description": f"({now_dt.month}/{now_dt.day} 기준)",
                    "image": ["https://thumbnail6.coupangcdn.com/thumbnails/remote/492x492ex/image/oreo.jpg"],
                    "offers": {"priceCurrency": "KRW", "availability": "https://schema.org/InStock", "price": cur_p},
                    "aggregateRating": {"@type": "AggregateRating", "ratingValue": rat, "reviewCount": rev},
                    "additionalProperty": [
                        {"name": "관측 평균가", "value": f"{avg_p:,}원"},
                        {"name": "관측 최저가", "value": f"{lo_p:,}원"},
                        {"name": "관측 최고가", "value": f"{hi_p:,}원"},
                        {"name": "배송", "value": ship},
                    ],
                }, ensure_ascii=False)
                + f'</script><a data-lc-vendor-item-id="{vid}">쿠팡에서 보기</a>'
                + '<script>window.__LC_PRODUCT__ = '
                + json.dumps({
                    "product_id": "6867928523", "item_id": "18627165326", "vendor_item_id": vid,
                    "price": cur_p, "out_of_stock": False, "modified_at": (now_dt - timedelta(minutes=10)).isoformat(),
                })
                + ';</script></body></html>'
            ).encode("utf-8")

        j_url = "https://jirum-alarm.com/hotdeal/43278394"
        # 3a) 정상 구제: 정적 '판매가 종료된 상품인가요? 제보하기' 문구는 무시하고 wow_coupon + 차트 요약 반환
        rescued = dd.parse_candidate(
            j_url,
            lambda u: make_jirum_page(5810, hours_ago=0.2) if "jirum-alarm.com" in u else make_lc_chart(),
            push_deals.clean_coupang_url,
            now=now_dt,
            allow_coupon_rescue=True,
        )
        self.assertEqual(rescued["extracted_price"], 5810)
        self.assertEqual(rescued["comparison_price"], 6974)
        self.assertEqual(rescued["price_condition"], "wow_coupon")
        self.assertEqual(rescued["price_range_summary"]["mean"], 6974)

        # 3b) 기본값(allow_coupon_rescue=False) 은 기존대로 unconfirmed_price 유지
        default_rej = dd.parse_candidate(
            j_url,
            lambda u: make_jirum_page(5810, hours_ago=0.2) if "jirum-alarm.com" in u else make_lc_chart(),
            push_deals.clean_coupang_url,
            now=now_dt,
        )
        self.assertEqual(default_rej["skip_reason"], "confirmed_price_mismatch")

        # 3c) 판매자 누락은 리뷰 수 및 실험용 쿠폰 옵션과 무관하게 차단
        vid_missing_ok = dd.parse_candidate(
            j_url,
            lambda u: make_jirum_page(5810, vid="") if "jirum-alarm.com" in u else make_lc_chart(rev=102, rat=4.5, ship="무료배송"),
            push_deals.clean_coupang_url,
            now=now_dt,
            allow_coupon_rescue=True,
        )
        self.assertEqual(vid_missing_ok["skip_reason"], "source_vendor_missing")

        vid_missing_low_rev = dd.parse_candidate(
            j_url,
            lambda u: make_jirum_page(5810, vid="") if "jirum-alarm.com" in u else make_lc_chart(rev=99, rat=4.8),
            push_deals.clean_coupang_url,
            now=now_dt,
            allow_coupon_rescue=True,
        )
        self.assertEqual(vid_missing_low_rev["skip_reason"], "source_vendor_missing")

        # 3d) 차단 게이트: 다묶음 역전(reported>observed), >35% 격차, avg<observed 복귀, >60분 경과(expired), 커뮤니티 경고(unavailable_offer)
        for label, rep_p, hrs, body_ext, lc_kwargs, expected_skip in (
            ("higher_than_observed", 7200, 0.5, "", {}, "unconfirmed_price"),
            ("over_35pct_gap", 3000, 0.5, "", {}, "unconfirmed_price"),
            ("reverted_above_mean", 5810, 0.5, "", {"cur_p": 7100, "avg_p": 6974}, "unconfirmed_price"),
            ("older_than_60m", 5810, 1.2, "", {}, "expired"),
            ("older_than_3h", 5810, 3.5, "", {}, "expired"),
            ("negative_price", 5810, 0.5, "<p>가격 비싸요 1 · 싼 건 아니라는 댓글</p>", {}, "unavailable_offer"),
            ("negative_closed", 5810, 0.5, "<p>댓글에서 품절·종료·가격변동 언급이 있어요</p>", {}, "unavailable_offer"),
            ("negative_raised", 5810, 0.5, "<p>댓글에서 가격이 올랐다는 말이 있어요</p>", {}, "unavailable_offer"),
        ):
            with self.subTest(case=label):
                rej = dd.parse_candidate(
                    j_url,
                    lambda u, rp=rep_p, h=hrs, b=body_ext: make_jirum_page(rp, hours_ago=h, body_extra=b)
                    if "jirum-alarm.com" in u
                    else make_lc_chart(**lc_kwargs),
                    push_deals.clean_coupang_url,
                    now=now_dt,
                    allow_coupon_rescue=True,
                )
                self.assertEqual(rej["skip_reason"], expected_skip)

        # 3e) 프로덕션(parse_discovery_detail)은 allow_coupon_rescue=False 고정 -> 가격 불일치 차단
        cur_now = datetime.now(push_deals.KST)
        cur_jirum = (
            "<html><body><main>"
            '<script type="application/ld+json">'
            + json.dumps({
                "@type": "Product",
                "name": "오레오 민트초코 샌드위치 쿠키 80g 6개",
                "offers": {"priceCurrency": "KRW", "availability": "https://schema.org/InStock", "price": 5810, "seller": {"name": "쿠팡"}},
            }, ensure_ascii=False)
            + "</script>"
            '<script type="application/ld+json">'
            + json.dumps({
                "@type": "ItemPage",
                "isBasedOn": "https://arca.live/b/hotdeal/192057311",
                "datePublished": (cur_now - timedelta(minutes=15)).isoformat(),
            })
            + "</script>"
            '<a href="https://link.coupang.com/re/AFFSDP?pageKey=6867928523&itemId=18627165326&vendorItemId=960111">구매하러 가기</a>'
            "</main></body></html>"
        ).encode("utf-8")
        cur_chart = (
            "<html><body>3주 평균"
            '<script type="application/ld+json">'
            + json.dumps({
                "@type": "Product",
                "sku": "6867928523-18627165326",
                "name": "오레오 민트초코 샌드위치 쿠키, 80g, 6개",
                "description": f"({cur_now.month}/{cur_now.day} 기준)",
                "offers": {"priceCurrency": "KRW", "availability": "https://schema.org/InStock", "price": 6510},
                "additionalProperty": [
                    {"name": "관측 평균가", "value": "6,974원"},
                    {"name": "배송", "value": "로켓배송"},
                ],
            }, ensure_ascii=False)
            + '</script><a data-lc-vendor-item-id="960111">쿠팡에서 보기</a>'
            + '<script>window.__LC_PRODUCT__ = '
            + json.dumps({
                "product_id": "6867928523", "item_id": "18627165326", "vendor_item_id": "960111",
                "price": 6510, "out_of_stock": False, "modified_at": (cur_now - timedelta(minutes=10)).isoformat(),
            })
            + ';</script></body></html>'
        ).encode("utf-8")
        with patch.object(
            push_deals,
            "_fetch_discovery_page",
            side_effect=lambda u: cur_jirum if "jirum-alarm.com" in u else cur_chart,
        ):
            prod_res = push_deals.parse_discovery_detail(j_url)
        self.assertEqual(prod_res.get("skip_reason"), "confirmed_price_mismatch")

        # 4) 상향된 소액 기준: 16% 구제(5,810원 vs 6,974원)는 차단되고, 29%+(5,810원 vs 8,200원)는 wow_coupon 보존 통과
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "jirum_rescue.db"))
            q_jirum = []
            with patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_ocr_cache"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "_enqueue_immediate_category_dm"), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 patch.object(push_deals, "is_quiet_hours", return_value=True), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/oreo"):
                ok_low = push_deals.process_deal(
                    {"id": "jirum_43278394_low", "title": "오레오 민트초코 샌드위치 쿠키, 80g, 6개", "link": j_url, "votes": 0, "downvotes": 0, "comments": 0},
                    lambda _u: dict(rescued),
                    "jirum",
                    set(),
                    flyer_queue=q_jirum,
                    ocr_cache={},
                )
                self.assertFalse(ok_low)
                self.assertEqual(q_jirum, [])

                strong_rescued = dict(rescued, comparison_price=8200)
                ok_j = push_deals.process_deal(
                    {"id": "jirum_43278394", "title": "오레오 민트초코 샌드위치 쿠키, 80g, 6개", "link": j_url, "votes": 0, "downvotes": 0, "comments": 0},
                    lambda _u: dict(strong_rescued),
                    "jirum",
                    set(),
                    flyer_queue=q_jirum,
                    ocr_cache={},
                )
            self.assertTrue(ok_j)
            self.assertEqual(len(q_jirum), 1)
            self.assertEqual(q_jirum[0]["price_condition"], "wow_coupon")
            self.assertEqual(q_jirum[0]["orig_price"], 8200)
            self.assertEqual(q_jirum[0]["sale_price"], 5810)

    def test_it_consumable_separation_market_community_direct_cap_and_14d_dedup(self):
        import json

        # 1) 가전 키워드가 들어간 식품·소모품은 IT로 오분류되지 않고, 실제 가전은 IT 유지
        for non_it in (
            "삼육오점이사 전자레인지용 팝콘 달콤한맛 140g 6개",
            "에어프라이어용 종이호일 원형 100매",
            "스타벅스 에스프레소 캡슐 커피 10개입",
            "다우니 건조기 시트 120매",
            "창신리빙 냉장고 정리 수납 바구니 4개",
        ):
            self.assertNotEqual(ph.classify_deal_category(non_it), "it", non_it)
            self.assertNotEqual(ph.classify_broad_field(non_it), "it", non_it)

        for real_it in (
            "LG 전자레인지 23L MW23GD",
            "필립스 에어프라이어 6.2L NA230",
            "드롱기 에스프레소 커피머신 EC685",
        ):
            self.assertEqual(ph.classify_deal_category(real_it), "it", real_it)
            self.assertEqual(ph.classify_broad_field(real_it), "it", real_it)

        # 2) process_deal에서 it_option 탈락 시 pending_wait에 쌓지 않고 seen으로 영구 제외
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "it_opt.db"))
            seen_it = set()
            q_it = []
            with patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_ocr_cache"), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())):
                ok = push_deals.process_deal(
                    {"id": "ruliweb_it_noopt", "title": "삼성 갤럭시북5 프로", "link": "https://bbs.ruliweb.com/1", "votes": 3, "downvotes": 0, "comments": 2},
                    lambda _u: {
                        "coupang_url": "https://www.coupang.com/vp/products/990001",
                        "body_text": "1,290,000원 무료배송",
                        "extracted_price": 1290000,
                        "extracted_shipping": "무료배송",
                    },
                    "ruliweb",
                    seen_it,
                    flyer_queue=q_it,
                    ocr_cache={},
                )
            self.assertFalse(ok)
            self.assertIn("ruliweb_it_noopt", seen_it)
            with db._connect() as conn:
                pw_cnt = conn.execute("SELECT COUNT(*) FROM pending_wait_deals").fetchone()[0]
            self.assertEqual(pw_cnt, 0)

        # 3) 실측 시세 없는 표기정가 전용 딜은 반응 기준 미달 시 wait 유지,
        #    실측 시세 검증 완료 비IT 딜은 안전선(비추천/함정 0 · 확정 무료배송 · 동일 옵션) 하에서 대기 완화
        p_market = {"orig_price": 0, "final_price": 8000, "discount_rate": 0, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"}
        p_orig_only = {"orig_price": 11000, "final_price": 8000, "discount_rate": 27, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"}
        ev_orig_only_arca = push_deals.evaluate_deal_quality(
            {"votes": 1, "downvotes": 0, "comments": 0},
            "arca", p_orig_only, "오뚜기 진라면 10봉", "", option_key="pid:71000:vid:1",
        )
        self.assertFalse(ev_orig_only_arca["passed"])
        self.assertEqual(ev_orig_only_arca["reason"], "wait")
        ev_orig_only_ruli = push_deals.evaluate_deal_quality(
            {"votes": 2, "downvotes": 0, "comments": 1},
            "ruliweb", p_orig_only, "오뚜기 진라면 10봉", "", option_key="pid:71000:vid:2",
        )
        self.assertFalse(ev_orig_only_ruli["passed"])
        self.assertEqual(ev_orig_only_ruli["reason"], "wait")

        # 실측 시세 검증 + 유명 브랜드/고신뢰 리뷰 + 무료배송 + 동일 옵션 + 비추천/함정 0 -> votes=0도 통과
        for src, title, extra in (
            ("arca", "오뚜기 진라면 10봉", {}),
            ("ruliweb", "코멧 물티슈 100매 10팩", {}),
            ("dealbada", "환타 파인애플 350ml 24개", {}),
            ("arca", "KitKat F1 초콜릿 3p 36g 3개", {}),
            ("dealbada", "무명 프리미엄 생필품 세트", {"review_count": 350, "rating_value": 4.6}),
        ):
            with self.subTest(bypass_src=src, title=title):
                ev_ok = push_deals.evaluate_deal_quality(
                    {"comparison_price": 11000, "votes": 0, "downvotes": 0, "comments": 0, **extra},
                    src, p_market, title, "", option_key="pid:71001:vid:1",
                )
                self.assertTrue(ev_ok["passed"], f"{src}/{title}")

        # Track A + 실측 시세(comparison_price) 동시 검증 시에도 유명 브랜드는 추천 0건에서 통과
        ev_track_a_market = push_deals.evaluate_deal_quality(
            {"comparison_price": 11000, "votes": 0, "downvotes": 0, "comments": 0},
            "arca", p_orig_only, "오뚜기 진라면 10봉", "", option_key="pid:71001:vid:9",
        )
        self.assertTrue(ev_track_a_market["passed"])
        self.assertEqual(ev_track_a_market["track"], "A")

        # 미등록 브랜드(리뷰 부족): votes=0 & comments<=1 -> wait 유지, comments>=2 또는 (votes>=1 & comments>=1) -> 통과
        for bad_react in ({"votes": 0, "comments": 0}, {"votes": 0, "comments": 1}):
            ev_unreg_wait = push_deals.evaluate_deal_quality(
                {"comparison_price": 11000, "downvotes": 0, **bad_react},
                "arca", p_market, "무명 소모품 1개", "", option_key="pid:71005:vid:1",
            )
            self.assertFalse(ev_unreg_wait["passed"])
            self.assertEqual(ev_unreg_wait["wait_reason"], "wait_low_reaction")
        for ok_react in ({"votes": 0, "comments": 2}, {"votes": 1, "comments": 1}):
            ev_unreg_ok = push_deals.evaluate_deal_quality(
                {"comparison_price": 11000, "downvotes": 0, **ok_react},
                "dealbada", p_market, "무명 소모품 1개", "", option_key="pid:71005:vid:2",
            )
            self.assertTrue(ev_unreg_ok["passed"])

        # 차단 안전선: 비추천 1+, 함정 댓글 1+, 유료배송, 옵션 미확정, IT 상품은 우회 불가
        self.assertFalse(
            push_deals.evaluate_deal_quality(
                {"comparison_price": 11000, "votes": 1, "downvotes": 1, "comments": 1},
                "ruliweb", p_market, "오뚜기 진라면 10봉", "", option_key="pid:71003:vid:1",
            )["passed"]
        )
        self.assertFalse(
            push_deals.evaluate_deal_quality(
                {"comparison_price": 11000, "votes": 0, "downvotes": 0, "comments": 0},
                "arca", p_market, "오뚜기 진라면 10봉", "", option_key="pid:71003:vid:2",
                comment_texts=["바이럴 업자 정가 장난"],
            )["passed"]
        )
        self.assertFalse(
            push_deals.evaluate_deal_quality(
                {"comparison_price": 11000, "votes": 0, "downvotes": 0, "comments": 0},
                "arca", p_market, "오뚜기 진라면 10봉", "", option_key="pid:71004",
            )["passed"]
        )
        ev_paid_wait = push_deals.evaluate_deal_quality(
            {"comparison_price": 11000, "votes": 0, "downvotes": 0, "comments": 0},
            "arca",
            {"orig_price": 11000, "final_price": 5000, "discount_rate": 54, "shipping_fee": 3000, "shipping_type": "paid", "shipping_label": "배송비 3,000원"},
            "오뚜기 진라면 10봉", "", option_key="pid:71004:vid:2",
        )
        self.assertFalse(ev_paid_wait["passed"])
        ev_it_wait = push_deals.evaluate_deal_quality(
            {"comparison_price": 50000, "votes": 0, "downvotes": 0, "comments": 0},
            "arca",
            {"orig_price": 0, "final_price": 30000, "discount_rate": 0, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
            "로지텍 무선 마우스", "", option_key="pid:71006:vid:1",
        )
        self.assertFalse(ev_it_wait["passed"])
        self.assertEqual(ev_it_wait["wait_reason"], "wait_low_reaction")

        # 가격대별 최소 할인·절약액 경계 검증
        tier_cases = (
            ("u5k_reject_25", 3500, 4700, False),
            ("u5k_pass_32", 3400, 5000, True),
            ("5k_reject_15", 6080, 7189, False),
            ("5k_reject_20", 8000, 10000, False),
            ("5k_pass_28", 7200, 10000, True),
            ("10k_reject_17", 14500, 17485, False),
            ("10k_pass_23", 14500, 19000, True),
            ("20k_reject_17", 24000, 29000, False),
            ("20k_pass_20", 24000, 30000, True),
        )
        for lbl, cur_v, avg_v, exp_ok in tier_cases:
            with self.subTest(tier=lbl):
                ev_t = push_deals.evaluate_deal_quality(
                    {"comparison_price": avg_v, "votes": 3, "downvotes": 0, "comments": 2},
                    "arca",
                    {"orig_price": 0, "final_price": cur_v, "discount_rate": 0, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
                    "오뚜기 테스트 식품 1kg", "", option_key=f"pid:72000:vid:{cur_v}",
                )
                self.assertEqual(ev_t["passed"], exp_ok, lbl)
        self.assertFalse(
            push_deals.evaluate_deal_quality(
                {"votes": 1, "downvotes": 0, "comments": 0},
                "arca",
                {"orig_price": 10000, "final_price": 7500, "discount_rate": 25, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
                "무명 소모품 1개", "", option_key="pid:71005:vid:1",
            )["passed"]
        )

        # 4) direct_tracker 일일 상한(2건) 및 식품(22%+·2,000원+)·브랜드(25%+·2,500원+) 공개 큐 필터
        now_dt = datetime(2026, 12, 15, 14, 0, tzinfo=push_deals.KST)
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "dt_gate.db"))
            quota = push_deals.load_post_quota()
            quota.update({"date": now_dt.strftime("%Y%m%d"), "direct_tracker_sent": 0})
            queue = []
            with patch.object(push_deals, "register_tracked_link", return_value="https://link.coupang.com/a/dt"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "_enqueue_immediate_category_dm"), \
                 patch.object(push_deals, "is_quiet_hours", return_value=True):
                def _try_dt(pid, title, cur_p, base_p, drop_pct):
                    return push_deals._enqueue_verified_direct_drop(
                        {
                            "deal_id": f"direct_20261215_pid:{pid}:vid:{pid}",
                            "product_id": str(pid),
                            "option_key": f"pid:{pid}:vid:{pid}",
                            "source": "direct_tracker",
                            "clean_title": title,
                            "sale_price": cur_p,
                            "shipping_type": "wow_free",
                            "shipping_label": "와우 무료배송",
                            "deeplink": "https://link.coupang.com/a/dt",
                        },
                        {"tier": "verified_5d", "base_price": base_p, "drop_pct": drop_pct, "distinct_days": 7},
                        set(),
                        queue,
                        now_dt=now_dt,
                        price_db=db,
                        quota=quota,
                    )

                self.assertFalse(_try_dt(8101, "코멧 자동 압축분무기 2L", 5420, 6510, 16))
                self.assertFalse(_try_dt(8102, "도너랜드 천사점토 140g", 5370, 6630, 19))
                self.assertFalse(_try_dt(8103, "설향 딸기 대과 500g", 9240, 11500, 19))
                self.assertTrue(_try_dt(8104, "코카콜라 제로 355ml 24캔", 13540, 17700, 24))
                self.assertTrue(_try_dt(8105, "세타필 로션 473ml", 8920, 12380, 28))
                self.assertTrue(_try_dt(8106, "신라면 120g 20봉", 12000, 16000, 25))
                self.assertEqual(len(queue), 3)
                quota["direct_tracker_sent"] = push_deals.DAILY_MAX_DIRECT_TRACKER_DEALS
                cap_reasons = {}
                self.assertFalse(
                    push_deals._enqueue_verified_direct_drop(
                        {
                            "deal_id": "direct_20261215_pid:8107:vid:8107",
                            "product_id": "8107",
                            "option_key": "pid:8107:vid:8107",
                            "source": "direct_tracker",
                            "clean_title": "진라면 매운맛 120g 20봉",
                            "sale_price": 11000,
                            "shipping_type": "wow_free",
                            "shipping_label": "와우 무료배송",
                            "deeplink": "https://link.coupang.com/a/dt",
                        },
                        {"tier": "verified_5d", "base_price": 16000, "drop_pct": 31, "distinct_days": 7},
                        set(),
                        queue,
                        now_dt=now_dt,
                        price_db=db,
                        quota=quota,
                        reject_reasons=cap_reasons,
                    )
                )
                self.assertEqual(cap_reasons.get("dt_daily_cap"), 1)

        # 5) 14일 중복 차단, save_seen 14일 키 보존, :vid:/:iid: 동일가 재발송 차단
        today_kst = datetime.now(push_deals.KST)
        seen_14 = {
            f"cp_prod_9911_{(today_kst - timedelta(days=13)).strftime('%Y%m%d')}",
            f"cp_prod_9912_{(today_kst - timedelta(days=14)).strftime('%Y%m%d')}",
        }
        self.assertTrue(push_deals.is_product_recently_seen("9911", seen_14))
        self.assertFalse(push_deals.is_product_recently_seen("9912", seen_14))

        with tempfile.TemporaryDirectory() as td:
            seen_path = Path(td) / "seen_deals.json"
            big_seen = {f"arca_old_{i}" for i in range(4200)} | {f"d1_old_{i}" for i in range(650)} | set(seen_14)
            with patch.object(push_deals, "SEEN_FILE", str(seen_path)):
                push_deals.save_seen(big_seen)
            saved = set(json.loads(seen_path.read_text(encoding="utf-8")))
            recent_key = next(k for k in seen_14 if "9911" in k)
            expired_key = next(k for k in seen_14 if "9912" in k)
            self.assertIn(recent_key, saved)
            self.assertNotIn(expired_key, saved)
            self.assertEqual(len([k for k in saved if k.startswith("arca_old_")]), 4000)
            self.assertEqual(len([k for k in saved if k.startswith("d1_old_")]), 600)

        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "reentry14.db"))
            db.record_published("pid:7075:vid:111", "7075", 9000, 9000, now=today_kst - timedelta(days=1))
            self.assertFalse(push_deals._can_reenter_recent_product("7075", "pid:7075:iid:222", 9000, db)[0])
            ok_drop, pct = push_deals._can_reenter_recent_product("7075", "pid:7075:iid:222", 8500, db)
            self.assertTrue(ok_drop)
            self.assertGreaterEqual(pct, 5.0)

            db.record_published("pid:6714:vid:11", "6714", 4020, 4020, now=today_kst - timedelta(hours=6))
            self.assertTrue(push_deals._can_reenter_recent_product("6714", "pid:6714:vid:22", 8580, db)[0])
            self.assertFalse(push_deals._can_reenter_recent_product("6714", "pid:6714:vid:22", 4100, db)[0])

    def test_jirum_freshness_lowchart_stale_and_post_closure_monitor(self):
        from datetime import timezone
        from unittest.mock import Mock
        import deal_discovery as dd

        now_dt = datetime(2026, 12, 16, 9, 0, tzinfo=push_deals.KST)
        pid, iid, vid = "130180913", "17471737158", "84639394953"
        j_url = "https://jirum-alarm.com/hotdeal/43742816"

        def _mk_jirum(minutes_ago=30, comment=""):
            return (
                "<html><body><section class='offer-detail'>"
                '<script type="application/ld+json">'
                + json.dumps({
                    "@type": "Product",
                    "name": "서울우유 1급A우유, 2.3L, 2개",
                    "offers": {"priceCurrency": "KRW", "availability": "https://schema.org/InStock", "price": 7990, "seller": {"name": "쿠팡"}},
                }, ensure_ascii=False)
                + "</script>"
                '<script type="application/ld+json">'
                + json.dumps({
                    "@type": "ItemPage",
                    "isBasedOn": "https://arca.live/b/hotdeal/192100001",
                    "datePublished": (now_dt - timedelta(minutes=minutes_ago)).isoformat(),
                })
                + "</script>"
                f'<a href="https://link.coupang.com/re/AFFSDP?pageKey={pid}&itemId={iid}&vendorItemId={vid}">구매하러 가기</a>'
                f"</section><section class='feedback'>{comment}</section>"
                "<section><h2>비슷한 상품</h2><p>다른 딜 품절됐어요</p></section></body></html>"
            ).encode("utf-8")

        def _mk_lc(price=7990, avail="InStock", mod_minutes_ago=20, vid_val=vid,
                   out_of_stock=False, *, stamp_override=None, has_record=True, record_extra=None,
                   has_offers=True, offer_extra=None):
            mod_utc = (now_dt.astimezone(timezone.utc) - timedelta(minutes=mod_minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S.%f")
            record = {
                "_id": f"{pid}-{iid}", "product_id": pid, "item_id": iid, "vendor_item_id": vid_val,
                "price": price, "modified_at": mod_utc if stamp_override is None else stamp_override,
                "out_of_stock": out_of_stock,
            }
            record.update(record_extra or {})
            offer = {"priceCurrency": "KRW", "availability": f"https://schema.org/{avail}", "price": price}
            offer.update(offer_extra or {})
            return (
                '<html><body>3주 평균'
                '<script>{"sku":"8899-111","out_of_stock":true,"modified_at":"2020-01-01T00:00:00Z"}</script>'
                '<script type="application/ld+json">'
                + json.dumps({
                    "@type": "Product", "sku": f"{pid}-{iid}", "name": "서울우유 1급A우유, 2.3L, 2개",
                    "description": f"({now_dt.month}/{now_dt.day} 기준)",
                    **({"offers": offer} if has_offers else {}),
                    "additionalProperty": [
                        {"name": "관측 평균가", "value": "13,436원"}, {"name": "배송", "value": "로켓배송"},
                        {"name": "관측 최저가", "value": "7,990원"}, {"name": "관측 최고가", "value": "15,160원"},
                    ],
                    "aggregateRating": {"reviewCount": 500, "ratingValue": 4.8},
                })
                + "</script>"
                + ("<script>window.__LC_PRODUCT__ = " + json.dumps(record) + ";</script>" if has_record else "")
                + f'<a data-lc-product-id="{pid}-{iid}" data-lc-item-id="{iid}" data-lc-vendor-item-id="{vid_val}">쿠팡에서 보기</a>'
                + "</body></html>"
            ).encode("utf-8")

        def _mk_db(age_days=2, *, missing_vendor=False):
            first_day = now_dt.date() - timedelta(days=14 + age_days)
            rows = [
                {"price": price, "observedAt": f"{(first_day + timedelta(days=i)).isoformat()}T03:00:00Z"}
                for i, price in enumerate([13600] * 14 + [7990])
            ]
            inner = f'{{"productId":{pid},"vendorItemId":"{vid}"}}' + json.dumps({"history": rows})
            offer = {
                "@type": "Product", "name": "서울우유 1급A우유, 2.3L, 2개",
                "offers": {"priceCurrency": "KRW", "availability": "https://schema.org/InStock", "price": 7990},
            }
            vendor_param = "" if missing_vendor else f"&vendorItemId={vid}"
            return (
                '<html><body><div><h1>서울우유</h1><span>로켓배송</span>'
                f'<a href="https://link.coupang.com/re/AFFSDP?pageKey={pid}&itemId={iid}{vendor_param}">쿠팡에서 구매하기</a></div>'
                '<script type="application/ld+json">' + json.dumps(offer) + '</script>'
                '<script>self.__next_f.push([1,' + json.dumps(inner) + '])</script></body></html>'
            ).encode("utf-8")

        def evaluate(chart, *, comment="", age=20, fallback_age=2, source="jirum", missing_vendor=False):
            def fetch(url):
                if "jirum-alarm.com" in url:
                    return _mk_jirum(age, comment)
                if "lowchart.com" in url:
                    if isinstance(chart, Exception):
                        raise chart
                    return chart
                return _mk_db(fallback_age, missing_vendor=missing_vendor)

            f = Mock(side_effect=fetch)
            db_url = f"https://dealbago.com/coupang/{pid}" + ("" if missing_vendor else f"?opt={vid}")
            url = j_url if source == "jirum" else db_url
            result = dd.parse_candidate(url, f, push_deals.clean_coupang_url, now=now_dt)
            return result, sum("dealbago.com" in c.args[0] for c in f.call_args_list)

        selected_record = _mk_lc().split(b"<script>window.__LC_PRODUCT__ = ", 1)[1].split(b"</script>", 1)[0]
        for source in ("jirum", "dealbago"):
            for chart, reason in (
                (_mk_lc(price=13000), "confirmed_price_mismatch"),
                (_mk_lc(avail="OutOfStock"), "unavailable_offer"),
                (_mk_lc(out_of_stock=True), "unavailable_offer"),
                (_mk_lc(has_record=False), "unknown_quote_time"),
                (_mk_lc(price=13000, has_record=False), "unknown_quote_time"),
                (_mk_lc(out_of_stock=True).replace(b"application/ld+json", b"application/json"), "unverified_current_offer"),
                (_mk_lc(stamp_override="2026-12-32T01:00:00Z"), "unknown_quote_time"),
                (_mk_lc(stamp_override="not-a-date"), "unknown_quote_time"),
                (_mk_lc(record_extra={"modified_at": None}), "unknown_quote_time"),
                (_mk_lc(mod_minutes_ago=-5), "unknown_quote_time"),
                (_mk_lc(mod_minutes_ago=-15, price=13000), "unknown_quote_time"),
                (_mk_lc() + b"<script>window.__LC_PRODUCT__ = " + selected_record + b"</script>", "unknown_quote_time"),
                (_mk_lc(vid_val="999"), "unverified_option"),
                (_mk_lc(record_extra={"vendor_item_id": "999"}), "unknown_quote_time"),
                (_mk_lc(record_extra={"_id": "other"}), "unknown_quote_time"),
                (_mk_lc(record_extra={"item_id": "111"}), "unknown_quote_time"),
                (b"<html><body></body></html>", "unverified_current_offer"),
                (b"<html><title>Attention Required</title><body>Cloudflare</body></html>", "unverified_current_offer"),
            ):
                with self.subTest(source=source, reason=reason, html=chart[:90]):
                    result, db_fetches = evaluate(chart, source=source)
                    self.assertEqual(result["skip_reason"], reason)
                    self.assertEqual(db_fetches, int(source == "dealbago"))  # candidate input only

            self.assertEqual(evaluate(_mk_lc(mod_minutes_ago=60), source=source)[0]["baseline_source"], "lowchart")
            self.assertEqual(evaluate(_mk_lc(mod_minutes_ago=61), source=source)[0]["baseline_source"], "dealbago")
            self.assertEqual(evaluate(_mk_lc(mod_minutes_ago=61), source=source, fallback_age=3)[0]["skip_reason"], "stale_quote")
            # A recognizable but stale observation may use Dealbago; a broken observation may not.
            for chart in (
                _mk_lc(mod_minutes_ago=61, has_offers=False),
                _mk_lc(mod_minutes_ago=61, record_extra={"price": 13000}),
                _mk_lc(mod_minutes_ago=61, out_of_stock=None),
                _mk_lc(mod_minutes_ago=61, out_of_stock=True),  # JSON-LD still says InStock
                _mk_lc(mod_minutes_ago=61, avail="OutOfStock"),  # record still says InStock
                _mk_lc(mod_minutes_ago=61, avail="Unknown"),
                _mk_lc(mod_minutes_ago=61, record_extra={"price": None}),
                _mk_lc(mod_minutes_ago=61, offer_extra={"priceCurrency": "USD"}),
                _mk_lc(mod_minutes_ago=61, offer_extra={"price": True}),
                _mk_lc(mod_minutes_ago=61, offer_extra={"price": "7,990"}),
                _mk_lc(mod_minutes_ago=61, avail="OutOfStock", out_of_stock=True, offer_extra={"price": None}),
            ):
                with self.subTest(stale_invalid=True, source=source, chart=chart):
                    result, db_fetches = evaluate(chart, source=source)
                    self.assertEqual(result.get("skip_reason"), "unverified_current_offer")
                    self.assertEqual(db_fetches, int(source == "dealbago"))
            for chart in (
                _mk_lc(mod_minutes_ago=61, price=13000),  # consistent but stale higher price
                _mk_lc(mod_minutes_ago=61, offer_extra={"price": "7990"}),
                _mk_lc(mod_minutes_ago=61, avail="SoldOut", out_of_stock=True),
                _mk_lc(mod_minutes_ago=61, avail="OutOfStock", out_of_stock=True, price=None),
            ):
                with self.subTest(stale_coherent=True, source=source, chart=chart):
                    self.assertEqual(evaluate(chart, source=source)[0]["baseline_source"], "dealbago")
            fresh_sold_out = _mk_lc(avail="OutOfStock", out_of_stock=True, price=None)
            self.assertEqual(evaluate(fresh_sold_out, source=source)[0]["skip_reason"], "unavailable_offer")

            for status in (404, 410, 429, 503):
                missing = push_deals.requests.Response()
                missing.status_code = status
                with self.subTest(source=source, status=status):
                    self.assertEqual(
                        evaluate(push_deals.requests.HTTPError(response=missing), source=source)[0]["baseline_source"], "dealbago"
                    )
            self.assertEqual(
                evaluate(push_deals.requests.Timeout("fixture"), source=source)[0]["baseline_source"], "dealbago"
            )
            invalid = push_deals.requests.Response()
            invalid.status_code = 400
            with self.assertRaises(push_deals.requests.HTTPError):
                evaluate(push_deals.requests.HTTPError(response=invalid), source=source)

        self.assertEqual(evaluate(_mk_lc(mod_minutes_ago=60), age=60)[0]["extracted_price"], 7990)
        self.assertEqual(evaluate(_mk_lc(), age=61)[0]["skip_reason"], "expired")
        for chart in (_mk_lc(price=13000), _mk_lc(out_of_stock=True)):
            self.assertEqual(evaluate(chart, source="dealbago", missing_vendor=True)[0]["skip_reason"], "source_vendor_missing")

        for benign in ("품절 아님", "품절 임박", "품절이 풀렸어요", "다른 옵션은 품절이고 이건 재입고", "가격 올랐던 게 아님"):
            with self.subTest(benign=benign):
                self.assertEqual(evaluate(_mk_lc(), comment=benign)[0]["extracted_price"], 7990)
        for warning in (
            "가격 올랐음", "판매가 원복됐어요", "품절됐어요", "판매 종료", "종료됐어요", "가격 올라갔어요",
            "<p>다른 옵션은 저렴해요</p><p>이거 품절됐어요</p>",
            "<p>타 상품 비교해보니</p><p>품절됐어요</p>",
            "<p>다른 옵션은 품절이고 이건 품절됐어요</p>",
            "<p>가격 올랐음</p><p>아님 말고</p>",
            "<p>댓글에 ‘가격이 <strong>올랐어요</strong>’ 반응이 있어요</p>",
        ):
            with self.subTest(warning=warning):
                self.assertEqual(evaluate(_mk_lc(), comment=warning)[0]["skip_reason"], "unavailable_offer")

    def test_jirum_suppresses_recommendation_cards_not_adjacent_feedback(self):
        import deal_discovery as dd

        fixtures = (
            ("<section><h1>본품</h1></section><section><h2>‘생활·식품’에서 인기있는 상품</h2><div>판매종료 품절</div></section>", False),
            ("<section><h2>🔥 지금 인기 핫딜</h2><p>가격 올랐음</p></section>", False),
            ("<section><h2>이 상품과 비슷한 상품</h2><p>종료됐어요</p></section>", False),
            ("<div><div class='title'>비슷한 상품</div><p>품절</p></div>", False),
            ("<section><div class='main-detail'><p>방금 품절됐어요</p></div><div class='rec'><h2>비슷한 상품</h2><p>다른 상품</p></div></section>", True),
            ("<section><p>본품 품절됐어요</p><h2>비슷한 상품</h2><p>추천 글</p></section>", True),
            ("<section><h2>비슷한 상품</h2><div class='feedback'>본품 품절됐어요</div></section>", True),
            ("<section><p><strong>종료</strong>됐어요</p></section>", True),
            ("<p><strong>종료</strong>되었어요</p>", True),
            ("<p>가격 <strong>올라</strong>갔어요</p>", True),
            ("<p><strong>품</strong>절</p>", True),
            ("<p>다른 옵션은 있는데 방금 품절됐어요</p>", True),
            ("<p>다른 옵션은 살아있는데 지금 품절됐어요</p>", True),
            ("<p>다른 옵션은 저렴한데 여긴 품절됐어요</p>", True),
            ("<p>다른 옵션은 지금 품절됐고 본품은 재입고됐어요</p>", False),
            ("<p>다른 옵션은 품절이고 이건 품절됐어요</p>", True),
            ("<p>다른 옵션은 저렴해요</p><p>품절됐어요</p>", True),
            ("<p>가격 올랐음</p><p>아님 말고</p>", True),
            ("<p>다른 옵션도 품절됐어요</p>", True),
            ("<p>다른 옵션<strong>도</strong> 품절됐어요</p>", True),
            ("<p>다른 옵션도 품절 아님</p>", False),
            ("<p>다른 옵션만 품절됐고 본품은 재입고됐어요</p>", False),
            ("<p>다른 옵션만 품절인 줄 알았는데 본품도 품절됐어요</p>", True),
            ("<section><h1>본품</h1></section><section><div class='flex'><h2>생활·식품에서 인기있는 상품</h2><a href='#more'>더 보기 &gt;</a></div><div class='grid'><a href='#deal'>추천 우유 판매종료</a></div></section>", False),
            ("<section><header><h2>비슷한 상품</h2><a href='#more'>전체 보기</a></header><div class='grid'><article><h3>추천 우유</h3><span>판매종료</span></article></div></section>", False),
            ("<section><h2>비슷한 상품 &gt;</h2><div>판매종료</div></section>", False),
            ("<section><h2>비슷한 상품 »</h2><div>판매종료</div></section>", False),
            ("<section><div class='section-title'>비슷한 상품</div><ol><li><div role='heading' aria-level='3'>추천 딜</div><span>품절</span></li></ol></section>", False),
            ("<section><section><div class='flex'><h2>비슷한 상품</h2><a>더보기</a></div><div class='grid'><article><h3>추천 딜</h3><span>판매종료</span></article></div></section><div class='feedback'><p>본품 구매 가능</p></div></section>", False),
            ("<section><section><div class='flex'><h2>비슷한 상품</h2><a>더보기</a></div><div class='grid'><article><h3>추천 딜</h3><span>판매중</span></article></div></section><div class='feedback'><p>본품 품절</p></div></section>", True),
            ("<section><div class='flex'><h2>비슷한 상품</h2><a>더보기</a></div><div class='grid'><article><h3>추천 딜</h3><span>판매중</span></article></div><h2>구매 댓글</h2><p>본품 품절</p></section>", True),
            ("<section><div class='flex'><h2>비슷한 상품</h2><a>더보기</a></div><div class='grid'><article><h3>추천 딜</h3><span>판매중</span></article></div><div><h3>상품 재고 안내</h3><p>본품 품절</p></div></section>", True),
            ("<section><p>본품 가격 올라갔어요</p><div class='flex'><h2>비슷한 상품</h2><a>더보기</a></div><div class='grid'><article><h3>추천 딜</h3><span>판매중</span></article></div></section>", True),
        )
        for html, expected in fixtures:
            with self.subTest(html=html):
                self.assertEqual(dd._has_jirum_negative_warning(dd.BeautifulSoup(html, "html.parser")), expected)

    def test_jirum_relative_detail_link_masks_only_the_recommendation_card(self):
        import deal_discovery as dd

        def body(*, href="/products/2", card_status="판매종료", tail="", heading_level=2, attr=""):
            card = (f'<div class="flex gap-3"><a href="{href}" {attr}>'
                    f'<h3>추천 우유</h3><span>{card_status}</span></a></div>')
            return (f"<section><h1>서울우유</h1></section>"
                    f"<section><h{heading_level}>비슷한 상품</h{heading_level}>{card}{tail}</section>")

        fixtures = (
            (body(), False),  # actual shape reported by review
            (body(href="/hotdeal/42/"), False),
            (body(card_status="판매중", tail="<p>본품 품절됐어요</p>"), True),
            (body(tail="<p>본품 가격 올라갔어요</p>"), True),
            (body(card_status="판매중", tail="<div><h3>본품 상태</h3><p>품절</p></div>"), True),
            (body(card_status="판매중", tail="<div class='comments'>본품 품절</div>"), True),
            (body(heading_level=3), True),  # same level retains the original guard
            (body(href="/products/2/details"), True),
            (body(href="/products/2x"), True),
            (body(href="https://example.invalid/products/2"), True),
            (body(href="/notice", attr='data-product-id="2"'), True),
            ("<section><h2>상품 상태</h2><div class='flex'><a href='/products/2'>"
             "<h3>서울우유</h3><span>품절</span></a></div></section>", True),
        )
        for html, expected in fixtures:
            with self.subTest(html=html):
                self.assertEqual(dd._has_jirum_negative_warning(dd.BeautifulSoup(html, "html.parser")), expected)

    def test_unsaved_closure_keeps_next_run_due_without_bypassing_budget(self):
        link = "https://link.coupang.com/a/test"
        item = dict(source="dealbago", source_url="https://dealbago.com/coupang/123?opt=789",
                    product_id="123", item_id="456", option_key="pid:123:vid:789",
                    clean_title="테스트", sale_price=9000, orig_price=12000, shipping_label="무료배송", deeplink=link)
        selected = dict(message_id=150, _check_protocol=2)
        for mode, saved, expected_clock in (
            ("open", True, True), ("close", True, True), ("save_error", False, False),
            ("telegram_error", False, False), ("lease_margin", False, False),
        ):
            with self.subTest(mode=mode):
                claimed = dict(message_id=150, _lease_token="remote:token", items=[dict(item)],
                               inline_kb=[[dict(text="구매", url=link)]])
                with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
                     patch.object(push_deals, "fetch_active_posted_messages", return_value=[selected]), \
                     patch.object(push_deals, "claim_post_check", return_value=claimed), \
                     patch.object(push_deals, "_is_source_post_closed", return_value=mode != "open"), \
                     patch.object(push_deals, "_SEARCH_API_CALLS_THIS_RUN", 7), \
                     patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
                     patch.object(push_deals.time, "monotonic", side_effect=(0, 185 if mode == "lease_margin" else 1)), \
                     patch.object(push_deals.coupang_api, "search_products") as search, \
                     patch.object(push_deals, "record_post_check_attempt") as finish, \
                     patch.object(push_deals, "update_posted_message", return_value=saved) as save, \
                     patch.object(push_deals, "edit_telegram_reply_markup", return_value=mode != "telegram_error") as edit:
                    self.assertEqual(push_deals.check_and_mark_closed_posts(), int(mode == "close"))
                    finish.assert_called_once_with(150, scope="remote", lease_token="remote:token", attempted=expected_clock)
                    self.assertEqual(edit.called, mode not in ("open", "lease_margin"))
                    self.assertEqual(save.called, mode in ("close", "save_error"))
                    search.assert_not_called()

    def test_closure_uses_native_source_and_attempt_only_rotation(self):
        from unittest.mock import Mock

        url = "https://jirum-alarm.com/hotdeal/43745245"
        item = {
            "source": "jirum", "source_url": url, "product_id": "123", "item_id": "456",
            "option_key": "pid:123:vid:789", "clean_title": "테스트",
            "sale_price": 5930, "orig_price": 9144, "price_condition": "wow_coupon",
            "deeplink": "https://link.coupang.com/a/test",
        }
        post = {
            "message_id": 886, "chat_id": "@HOTpang911", "caption": "운영자 원본",
            "items": [dict(item)], "inline_kb": [[{"text": "구매", "url": item["deeplink"]}]],
        }
        for remote, native_closed, native_calls, attempt_calls, updates in (
            (False, False, 1, 1, 0), (False, None, 1, 1, 0),
            (False, True, 1, 0, 1), (True, False, 0, 0, 0),
        ):
            with self.subTest(remote=remote, native=native_closed):
                env = dict(os.environ)
                env.pop("GITHUB_ACTIONS", None)
                if remote:
                    env["GITHUB_ACTIONS"] = "true"
                with patch.dict(os.environ, env, clear=True), \
                     patch.object(push_deals, "fetch_active_posted_messages", return_value=[post]) as fetch, \
                     patch.object(push_deals, "_is_source_post_closed", return_value=native_closed) as native, \
                     patch.object(push_deals, "record_post_check_attempt") as stamp, \
                     patch.object(push_deals, "update_posted_message", return_value=True) as update, \
                     patch.object(push_deals, "edit_telegram_reply_markup", return_value=True) as button, \
                     patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
                     patch.object(push_deals.requests, "get") as direct_get, \
                     patch.object(push_deals.coupang_api, "search_products") as cp_search:
                    self.assertEqual(push_deals.check_and_mark_closed_posts(), updates)
                    self.assertEqual(native.call_count, native_calls)
                    self.assertEqual(stamp.call_count, attempt_calls)
                    self.assertEqual(update.call_count, updates)
                    self.assertEqual(button.call_count, updates)
                    direct_get.assert_not_called()
                    cp_search.assert_not_called()
                    self.assertEqual(fetch.call_args.kwargs["closure_order"], "remote" if remote else "local")
                    if updates:
                        self.assertTrue(update.call_args.kwargs["all_closed"])
                        self.assertNotIn("caption", update.call_args.kwargs)
                        self.assertEqual(button.call_args.args[2][0][0]["url"], item["deeplink"])

    def test_claimed_price_checks_do_not_touch_unused_clock_or_resync_unchanged_board(self):
        from unittest.mock import Mock
        import click_tracker

        link = "https://link.coupang.com/a/test"
        item = dict(source="direct_tracker", product_id="123", item_id="456", option_key="pid:123:vid:789",
                    clean_title="테스트", sale_price=9000, orig_price=12000, shipping_label="무료배송", deeplink=link)
        candidate = dict(message_id=150, _check_protocol=2)
        row = dict(productId=123, productPrice=9000, isFreeShipping=True,
                   productUrl="https://link.coupang.com/re/AFFSDP?pageKey=123&itemId=456&vendorItemId=789")
        for budget, extra, wanted in ((7, {}, False), (0, {"price_condition": "wow_coupon"}, False), (0, {}, True)):
            with self.subTest(budget=budget, extra=extra):
                claimed = dict(message_id=150, _lease_token="remote:token", items=[dict(item, **extra)],
                               inline_kb=[[dict(text="구매", url=link)]])
                with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
                     patch.object(push_deals, "fetch_active_posted_messages", return_value=[candidate]), \
                     patch.object(push_deals, "claim_post_check", return_value=claimed) as claim, \
                     patch.object(push_deals, "_SEARCH_API_CALLS_THIS_RUN", budget), \
                     patch.object(push_deals.coupang_api, "search_products", return_value={"rCode": "0", "data": [row]}) as search, \
                     patch.object(push_deals, "record_post_check_attempt") as finish, \
                     patch.object(push_deals, "update_posted_message", return_value=True) as save, \
                     patch.object(push_deals, "edit_telegram_reply_markup") as edit:
                    self.assertEqual(push_deals.check_and_mark_closed_posts(), 0)
                    claim.assert_called_once_with(150, "remote", 30)
                    finish.assert_called_once_with(150, scope="remote", lease_token="remote:token", attempted=wanted)
                    self.assertEqual(search.called, wanted)
                    self.assertEqual(save.called, wanted)
                    edit.assert_not_called()
                    if wanted:
                        self.assertIs(save.call_args.kwargs["sync_board"], False)

        with patch.object(click_tracker, "is_click_tracker_enabled", return_value=True), \
             patch.object(click_tracker, "_get_tracker_config", return_value=("https://test.invalid", "test")), \
             patch.object(click_tracker.requests, "get", return_value=Mock(status_code=200, json=lambda: {
                 "ok": True, "posts": [{"message_id": 1}],
             })):
            self.assertEqual(click_tracker.fetch_active_posted_messages(closure_order="remote"), [])
            self.assertEqual(click_tracker.fetch_active_posted_messages(), [{"message_id": 1}])

    def test_direct_drop_ev_badge_and_keyword_dm_price_condition(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = ph.PriceHistoryDB(str(Path(tmp) / "prices.db"))
            now_dt = datetime(2026, 12, 21, 19, 1, tzinfo=ph.KST)
            key = "pid:9716531366:vid:96005839410"
            for d in range(1, 23):
                db.record_observation(
                    key, "9716531366", 16980, 16980,
                    shipping_type="wow_free", source="direct_tracker", now=now_dt - timedelta(days=d),
                )
            db.record_observation(
                key, "9716531366", 13500, 13500,
                shipping_type="wow_free", source="direct_tracker", now=now_dt,
            )
            drop_info = {
                "tier": "verified_5d",
                "base_price": 16980,
                "drop_pct": 20,
                "distinct_days": 22,
                "is_new_low": True,
            }
            item_meta = {
                "deal_id": "d_hp_22",
                "is_rocket": True,
                "product_id": "9716531366",
                "option_key": key,
                "clean_title": "온종일화롯불 화롯불 포켓형 핫팩 100g 60개",
                "orig_price": 16980,
                "sale_price": 13500,
                "discount_rate": 20,
                "shipping_type": "wow_free",
                "shipping_label": "와우 무료배송",
                "deeplink": "https://link.coupang.com/a/jE1JXw8gQC",
            }
            queue = []
            with patch.object(push_deals, "register_tracked_link", return_value="https://link.coupang.com/a/jE1JXw8gQC"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "_enqueue_immediate_category_dm"):
                ok = push_deals._enqueue_verified_direct_drop(item_meta, drop_info, set(), queue, now_dt=now_dt, price_db=db)
            self.assertTrue(ok)
            self.assertEqual(queue[0]["evidence_badge"], "최근 22일 관측 중앙값 대비 20%↓")
            self.assertNotIn("30일 관측 최저가 20%↓", queue[0]["evidence_badge"])
            self.assertEqual(queue[0]["history_badge"], "⚡ 23일 관측 최저가")
            self.assertEqual(queue[0]["history_observed_days"], 23)
            self.assertEqual(queue[0]["observed_low_label"], "최근 22일 관측 중앙값 16,980원보다 20% 저렴")

        # 키워드 DM도 쿠폰 적용 조건을 가격 옆에 표시 + 캡션 복원 정규식이 새 제목 포맷(대비)을 지원
        sent_texts = []
        item_coupon = {
            "deal_id": "arca_953",
            "product_id": "2258070",
            "source": "arca",
            "clean_title": "오뚜기 진라면 순한맛 컵 65g, 6개",
            "orig_price": 6480,
            "sale_price": 3570,
            "discount_rate": 44,
            "comparison_label": "",
            "price_condition": "coupon",
            "shipping_label": "로켓와우 무료배송",
            "deeplink": "https://link.coupang.com/a/jE4CSq48jI",
        }
        alerts = [{"id": 1, "chat_id": "12345", "keyword": "진라면", "keyword_norm": "진라면", "quiet_night": False}]
        with patch.object(
            push_deals,
            "send_telegram",
            side_effect=lambda *args, **kw: sent_texts.append(kw.get("text") if "text" in kw else args[1]) or True,
        ), patch.object(push_deals, "record_alert_hits"):
            cnt = push_deals.notify_keyword_subscribers(item_coupon, alerts=alerts, now_ts=1797849734)
        self.assertEqual(cnt, 1)
        self.assertIn("3,570원</b> · 쿠폰적용가 · 100g당 915원 · 로켓와우 무료배송", sent_texts[0])

        fb = push_deals._extract_caption_item_fallback(
            "📉 <b>[30일 중앙값 대비 20%↓] 핫팩 13,500원</b>\n와우 무료배송",
            0, 1,
        )
        self.assertEqual(fb["comparison_label"], "30일 중앙값")

        cat_payload = push_deals._build_category_alert_payload(item_coupon)
        self.assertEqual(cat_payload["price_condition"], "coupon")

    def test_moncher_and_cream_foods_not_misclassified_as_beauty(self):
        import deal_quality

        food_titles = [
            "몽쉘 생크림 케이크 카카오, 408g",
            "하겐다즈 바닐라 아이스크림 파인트 473ml",
            "삼립 보름달 슈크림빵 6개입",
            "매일유업 매일 휘핑크림 1L",
            "청정원 폰타나 투스카니 화이트 크림 파스타 소스 430g",
            "오리온 초코파이 바나나 크림 12개입",
            "스타벅스 더블샷 바닐라 크림 라떼 200ml 12개",
        ]
        for title in food_titles:
            with self.subTest(food=title):
                self.assertEqual(ph.classify_deal_category(title), "food")
                self.assertEqual(ph.classify_broad_field(title), "food")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "몽쉘 생크림 케이크 카카오, 408g"}]), "#식품")

        beauty_titles = [
            "설화수 윤조에센스 6세대 세트",
            "닥터지 그린 마일드 업 선크림 50ml",
            "록시땅 시어버터 복숭아 핸드크림 75ml",
            "이니스프리 그린티 씨드 히알루론산 크림 50ml",
        ]
        for title in beauty_titles:
            with self.subTest(beauty=title):
                self.assertEqual(ph.classify_broad_field(title), "beauty")

    def test_dealbago_cdn_product_image_extracted_and_reused_without_search_api(self):
        import deal_discovery as dd
        import flyer_renderer as fr
        from PIL import Image

        self.assertTrue(dd._is_trusted_product_image_url("https://cdn.dealbago.com/coupang/8599839412-3c754cf40f.webp"))
        self.assertTrue(dd._is_trusted_product_image_url("https://thumbnail.coupangcdn.com/a.jpg"))
        self.assertFalse(dd._is_trusted_product_image_url("https://cdn.dealbago.com/brand/logo.webp"))
        self.assertFalse(dd._is_trusted_product_image_url("http://cdn.dealbago.com/coupang/8599839412-3c754cf40f.webp"))

        now_dt = datetime(2026, 12, 22, 12, 57, tzinfo=push_deals.KST)
        fake_hist = ",".join(
            f'{{\\"observedAt\\":\\"2026-12-{d:02d}T01:00:00Z\\",\\"price\\":{p}}}'
            for d, p in [
                (12, 6432), (13, 6432), (14, 6432), (15, 6432), (16, 6432),
                (17, 6432), (18, 6432), (19, 6432), (20, 6432), (21, 6432), (22, 3980),
            ]
        )
        cdn_img = "https://cdn.dealbago.com/coupang/8599839412-3c754cf40f.webp"
        fake_html = (
            '<html><head><script type="application/ld+json">'
            f'{{"@type":"Product","name":"코멧 결로방지 물흡수 테이프 5cm x 5m","image":["{cdn_img}"],'
            '"offers":{"@type":"Offer","price":3980,"priceCurrency":"KRW","availability":"https://schema.org/InStock",'
            '"url":"https://www.coupang.com/vp/products/8599839412?itemId=24936166071&vendorItemId=91942238877"}}'
            '</script>'
            f'<script>self.__next_f.push([1,"\\"history\\":[{fake_hist}] 로켓배송"])</script>'
            '</head><body><div><h1>코멧 결로방지 물흡수 테이프 5cm x 5m</h1><span>로켓배송</span></div>'
            '<a href="https://www.coupang.com/vp/products/8599839412?itemId=24936166071&vendorItemId=91942238877">구매</a>'
            '</body></html>'
        )
        db_res = dd._dealbago_detail("8599839412", "24936166071", "91942238877", 3980, lambda _u: fake_html, now_dt, prefetched_raw=fake_html)
        self.assertEqual(db_res.get("img_url"), cdn_img)

        # JSON-LD image가 없을 때도 본문 <img> 중 정확히 동일 pid 썸네일만 보조 추출 (로고·타상품 제외)
        html_no_ld_img = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"Product","name":"코멧 결로방지 물흡수 테이프 5cm x 5m",'
            '"offers":{"@type":"Offer","price":3980,"priceCurrency":"KRW","availability":"https://schema.org/InStock",'
            '"url":"https://www.coupang.com/vp/products/8599839412?itemId=24936166071&vendorItemId=91942238877"}}'
            '</script>'
            f'<script>self.__next_f.push([1,"\\"history\\":[{fake_hist}] 로켓배송"])</script>'
            '</head><body>'
            '<img src="https://cdn.dealbago.com/brand/logo.webp">'
            '<img src="https://cdn.dealbago.com/coupang/85998394120-other.webp">'
            f'<img src="{cdn_img}">'
            '<div><h1>코멧 결로방지 물흡수 테이프 5cm x 5m</h1><span>로켓배송</span></div>'
            '<a href="https://www.coupang.com/vp/products/8599839412?itemId=24936166071&vendorItemId=91942238877">구매</a>'
            '</body></html>'
        )
        db_res2 = dd._dealbago_detail("8599839412", "24936166071", "91942238877", 3980, lambda _u: html_no_ld_img, now_dt, prefetched_raw=html_no_ld_img)
        self.assertEqual(db_res2.get("img_url"), cdn_img)

        # flyer_renderer는 cdn.dealbago.com/coupang/ 이미지를 검색 API 호출 0회로 직접 재사용
        class NoCallApi:
            def __init__(self):
                self.called = 0

            def search_products(self, **_kw):
                self.called += 1
                raise AssertionError("search_products must not be called for trusted dealbago image")

        api = NoCallApi()
        sample_img = Image.new("RGB", (200, 200), (240, 240, 240))
        with patch.object(fr, "_download_clean_image", return_value=sample_img) as dl:
            got = fr.resolve_clean_product_image(
                api, "8599839412", "코멧 결로방지 물흡수 테이프 5cm x 5m", 3980, cdn_img
            )
        self.assertIs(got, sample_img)
        self.assertEqual(api.called, 0)
        dl.assert_called_once_with(cdn_img)

    def test_source_pacing_session_cooldown_overrides_and_block_duration(self):
        from types import SimpleNamespace

        # 1) source_poll_state: 성공/실패 카운트, 차단 시작 -> 지속 시간 -> 복구 시간, 다음 조회 허용 시각
        t0 = datetime(2026, 12, 23, 12, 0, tzinfo=push_deals.KST)
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "poll_state.db"))
            self.assertIsNone(db.get_source_next_allowed("jirum", now=t0))
            st_ok = db.record_source_poll_result("jirum", ok=True, next_interval_seconds=2700, status_code=200, now=t0)
            self.assertEqual((st_ok["ok_runs"], st_ok["fail_runs"], st_ok["block_events"]), (1, 0, 0))
            self.assertIsNotNone(db.get_source_next_allowed("jirum", now=t0 + timedelta(minutes=30)))
            self.assertIsNone(db.get_source_next_allowed("jirum", now=t0 + timedelta(minutes=46)))

            st_blk1 = db.record_source_poll_result("jirum", ok=False, blocked=True, status_code=403, now=t0 + timedelta(minutes=50))
            self.assertEqual(st_blk1["block_events"], 1)
            self.assertEqual(st_blk1["blocked_minutes"], 0)
            st_blk2 = db.record_source_poll_result("jirum", ok=False, blocked=True, status_code=403, now=t0 + timedelta(minutes=110))
            self.assertEqual(st_blk2["block_events"], 2)
            self.assertEqual(st_blk2["blocked_minutes"], 60)
            states = {r["source"]: r for r in db.list_source_poll_states(now=t0 + timedelta(minutes=140))}
            self.assertEqual(states["jirum"]["blocked_minutes"], 90)
            st_rec = db.record_source_poll_result("jirum", ok=True, next_interval_seconds=2700, status_code=200, now=t0 + timedelta(minutes=150))
            self.assertEqual(st_rec["recovered_minutes"], 100)
            self.assertEqual(st_rec["blocked_since"], "")
            self.assertEqual(st_rec["ok_runs"], 2)
            self.assertEqual(st_rec["fail_runs"], 2)

        # 2) _compute_source_next_interval_seconds: 소스별/러너별 범위 검증
        for src, base_min in (("dealbago", 15), ("lowchart", 20), ("jirum", 45)):
            with patch.object(push_deals.random, "randint", return_value=0):
                self.assertEqual(push_deals._compute_source_next_interval_seconds(src, local_kr_only=False), base_min * 60 - 30)
            with patch.object(push_deals.random, "randint", return_value=180):
                self.assertEqual(push_deals._compute_source_next_interval_seconds(src, local_kr_only=False), base_min * 60 + 150)
        self.assertEqual(push_deals._compute_source_next_interval_seconds("arca", local_kr_only=True), 0)
        with patch.object(push_deals.random, "randint", return_value=0):
            self.assertEqual(push_deals._compute_source_next_interval_seconds("ruliweb", local_kr_only=True), 15 * 60 - 30)
        with patch.object(push_deals.random, "randint", return_value=180):
            self.assertEqual(push_deals._compute_source_next_interval_seconds("ruliweb", local_kr_only=True), 15 * 60 + 150)
        self.assertGreater(push_deals._compute_source_next_interval_seconds("ruliweb", local_kr_only=False), 0)

        # 3) _record_source_http_block: jirum 403 -> 360분, dealbago 429 -> 60분 기본 / Retry-After 우선
        with tempfile.TemporaryDirectory() as td, \
             patch.dict(os.environ, {}, clear=False), \
             patch.object(push_deals, "_RUN_BLOCKED_SOURCES", set()):
            os.environ.pop("GITHUB_ACTIONS", None)
            db = ph.PriceHistoryDB(str(Path(td) / "cd_ovr.db"))
            with patch.object(push_deals, "get_price_db", return_value=db):
                push_deals._record_source_http_block("jirum", SimpleNamespace(status_code=403, headers={}))
                cd_j = db.get_source_cooldown("jirum")
                self.assertIsNotNone(cd_j)
                until_j = datetime.fromisoformat(cd_j["cooldown_until"])
                upd_j = datetime.fromisoformat(cd_j["updated_at"])
                self.assertAlmostEqual((until_j - upd_j).total_seconds() / 60, 360, delta=1)
                self.assertTrue(any(r["source"] == "jirum" and r["blocked_since"] for r in db.list_source_poll_states()))

                push_deals._record_source_http_block("dealbago", SimpleNamespace(status_code=429, headers={}))
                cd_d = db.get_source_cooldown("dealbago")
                self.assertIsNotNone(cd_d)
                until_d = datetime.fromisoformat(cd_d["cooldown_until"])
                upd_d = datetime.fromisoformat(cd_d["updated_at"])
                self.assertAlmostEqual((until_d - upd_d).total_seconds() / 60, 60, delta=1)

                push_deals._record_source_http_block("dealbago", SimpleNamespace(status_code=429, headers={"Retry-After": "900"}))
                cd_d2 = db.get_source_cooldown("dealbago")
                until_d2 = datetime.fromisoformat(cd_d2["cooldown_until"])
                upd_d2 = datetime.fromisoformat(cd_d2["updated_at"])
                self.assertAlmostEqual((until_d2 - upd_d2).total_seconds() / 60, 15, delta=1)

        # 4) _http_get: 최신 UA + Accept-Language, 미모킹 시 _HTTP_SESSION.get 사용, requests.get 모킹 존중
        self.assertIn("Chrome/134", push_deals.HEADERS["User-Agent"])
        self.assertIn("ko-KR", push_deals.HEADERS["Accept-Language"])
        with patch.object(push_deals._HTTP_SESSION, "get", return_value="sess-ok") as s_get:
            self.assertEqual(push_deals._http_get("https://example.com", timeout=5), "sess-ok")
            s_get.assert_called_once_with("https://example.com", timeout=5)
        with patch.object(push_deals.requests, "get", return_value="mock-ok") as r_get:
            self.assertEqual(push_deals._http_get("https://example.com", timeout=5), "mock-ok")
            r_get.assert_called_once_with("https://example.com", timeout=5)

    def test_it_market_lowchart_fallback_and_strict_guards(self):
        now = datetime(2026, 12, 23, 18, 0, tzinfo=push_deals.KST)
        key = "pid:9425919826:vid:94976518719"
        iid = "28019281812"

        def make_lc_html(
            *,
            price=200000,
            mean=260000,
            lowest=200000,
            highest=310000,
            deliv="로켓배송",
            out_of_stock=False,
            returned_only=False,
            availability="InStock",
            modified_at="2026-12-23T08:30:00",
            offer_price=None,
            jsonld_ship=None,
        ):
            rec = {
                "_id": f"9425919826-{iid}",
                "product_id": "9425919826",
                "item_id": iid,
                "vendor_item_id": "94976518719",
                "price": price,
                "out_of_stock": out_of_stock,
                "returned_only": returned_only,
                "deliv_type": deliv,
                "modified_at": modified_at,
                "factors": {"mean": mean, "lowest": lowest, "highest": highest},
            }
            ld = {
                "@context": "https://schema.org",
                "@type": "Product",
                "sku": f"9425919826-{iid}",
                "name": "LG전자 테스트 공기청정기",
                "offers": {
                    "priceCurrency": "KRW",
                    "price": price if offer_price is None else offer_price,
                    "availability": f"https://schema.org/{availability}",
                },
                "additionalProperty": [{"name": "배송", "value": deliv if jsonld_ship is None else jsonld_ship}],
            }
            return (
                f'<a data-lc-vendor-item-id="94976518719">쿠팡에서 보기</a>'
                f'<script type="application/ld+json">{json.dumps(ld)}</script>'
                f'<script>window.__LC_PRODUCT__ = {json.dumps(rec)};</script>'
            )

        # 1) 딜바고 429/오류 → 로우차트 폴백 성공 + _it_evidence 문구 정합성
        with patch.object(it_market, "external_snapshot", side_effect=RuntimeError("429")):
            proof, reason = it_market.verify(
                None, key, iid, "wow_free", 200000, now, lambda _: make_lc_html(), require_quote=True
            )
        self.assertEqual(reason, "")
        self.assertEqual(proof["source"], "lowchart")
        self.assertEqual(proof["days"], 21)
        self.assertEqual((proof["base"], proof["low"]), (260000, 200000))
        ev = push_deals._it_evidence(proof, 200000)
        self.assertEqual(ev["comparison_label"], "3주 평균")
        self.assertEqual(ev["observed_days"], 21)
        self.assertIn("3주 평균 260,000원보다 23% 저렴", ev["evidence_badge"])
        self.assertIn("로우차트 3주 평균 260,000원", ev["evidence_note"])
        item = {
            "category": "it", "source": "arca", "product_id": "9425919826", "item_id": iid,
            "option_key": key, "orig_price": 260000, "sale_price": 200000,
            "discount_rate": (260000 - 200000) * 100 // 260000, "it_market": proof,
            "shipping_type": "wow_free", "shipping_label": "와우회원 무료배송",
            "queued_at": int(now.timestamp()) - 300,
        }
        self.assertTrue(it_market.eligible(item, now))
        self.assertEqual(
            it_market.breaking({**item, "sale_price": 170000, "it_market": {**proof, "low": 170000}}, ""),
            "3주 평균 260,000원 대비 34%↓",
        )

        # 2) 딜바고가 신선한 반대 가격을 반환하면 로우차트로 절대 덮어쓰지 않는다
        fresh_hist = [(now.date() - timedelta(days=i), 260000) for i in range(10, 0, -1)]
        with patch.object(it_market, "external_snapshot", return_value=(fresh_hist, 240000)), \
             patch.object(it_market, "lowchart_snapshot") as lc_mock:
            _, reason_contra = it_market.verify(
                None, key, iid, "wow_free", 200000, now, lambda _: make_lc_html(), require_quote=True
            )
        self.assertEqual(reason_contra, "it_quote")
        lc_mock.assert_not_called()

        # 3) 딜바고가 오래된 이력(>1일)일 때도 로우차트 폴백 동작
        stale_hist = [(now.date() - timedelta(days=i), 260000) for i in range(10, 2, -1)]
        with patch.object(it_market, "external_snapshot", return_value=(stale_hist, 200000)):
            proof_s, reason_s = it_market.verify(
                None, key, iid, "wow_free", 200000, now, lambda _: make_lc_html(), require_quote=True
            )
        self.assertEqual(reason_s, "")
        self.assertEqual(proof_s["source"], "lowchart")

        # 4) 로우차트 엄격 가드 검증(반품, 품절, 배송불일치, stale, 스파이크, 가격불일치)
        bad_cases = (
            {"returned_only": True},
            {"out_of_stock": True},
            {"availability": "OutOfStock"},
            {"deliv": "무료배송"},
            {"modified_at": "2026-12-20T08:30:00"},
            {"lowest": 100000, "mean": 260000, "highest": 310000},
            {"offer_price": 210000},
        )
        for kwargs in bad_cases:
            stats, live = it_market.lowchart_snapshot(key, iid, "wow_free", now, lambda _: make_lc_html(**kwargs))
            self.assertIsNone(stats, kwargs)
            self.assertEqual(live, 0, kwargs)

        # 5) 큐 재확인 시 딜바고 예외 → 로우차트 폴백 통과 / 신선한 딜바고 반대 → 즉시 제외
        with patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **_: b), \
             patch.object(push_deals, "_fetch_discovery_page", return_value=make_lc_html()), \
             patch.object(it_market, "external_snapshot", side_effect=RuntimeError("429")):
            surv = push_deals._filter_surviving_queue_items([dict(item)], now)
        self.assertEqual(len(surv), 1)
        with patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **_: b), \
             patch.object(it_market, "external_snapshot", return_value=(fresh_hist, 240000)), \
             patch.object(it_market, "lowchart_snapshot") as lc_mock2:
            surv_contra = push_deals._filter_surviving_queue_items([dict(item)], now)
        self.assertEqual(surv_contra, [])
        lc_mock2.assert_not_called()

    def test_dealspot_list_parse_clean_link_and_fake_drop_rejection(self):
        import deal_discovery

        now = datetime(2026, 12, 23, 18, 0, tzinfo=push_deals.KST)
        now_ts = int(now.timestamp())
        self.assertEqual(len(deal_discovery.select_dealspot_rotation_paths(now)), 1)
        self.assertNotEqual(
            deal_discovery.select_dealspot_rotation_paths(now),
            deal_discovery.select_dealspot_rotation_paths(now + timedelta(minutes=30)),
        )

        list_html = """
        <article class="deal-results-card">
          <a class="deal-results-main" href="/deal/lg-purifier-9425919826/">
            <img alt="LG전자 퓨리케어 360 공기청정기 Hit 50㎡" src="https://ads-partners.coupang.com/image1/x.jpg"/>
          </a>
          <div>252,200원 30일 최저가 252,200원</div>
          <a class="deal-results-buy" href="https://link.coupang.com/re/AFFSDP?lptag=AF1855164&pageKey=9425919826&itemId=28019281812&vendorItemId=94976518719&traceid=abc">구매하기</a>
        </article>
        <article class="deal-results-card">
          <a class="deal-results-main" href="/deal/lg-purifier-9425919826/">
            <img alt="LG전자 퓨리케어 360 공기청정기 Hit 50㎡" src="https://ads-partners.coupang.com/image1/x.jpg"/>
          </a>
          <div>252,200원</div>
          <a class="deal-results-buy" href="https://link.coupang.com/re/AFFSDP?lptag=AF1855164&pageKey=9425919826&itemId=28019281812&vendorItemId=94976518719">구매하기</a>
        </article>
        """
        rows = deal_discovery.list_dealspot_candidates(lambda _: list_html, extra_paths=())
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["source"], "dealspot")
        self.assertEqual(row["listed_price"], 252200)
        self.assertEqual((row["product_id"], row["item_id"], row["vendor_item_id"]), ("9425919826", "28019281812", "94976518719"))

        hist_pts = json.dumps([
            {"t": now_ts - d * 86400, "p": 270000 - (d % 3) * 1000}
            for d in range(10, 0, -1)
        ])

        def make_detail_html(cur_price=252200, last_collected=None):
            lc = now_ts - 3600 if last_collected is None else last_collected
            return f"""
            <h1>LG전자 퓨리케어 360 공기청정기 Hit 50㎡</h1>
            <div id="kid-price-chart-v5-1" data-history='{hist_pts}' data-current-price="{cur_price}" data-last-collected="{lc}"></div>
            <a href="https://link.coupang.com/re/AFFSDP?lptag=AF1855164&pageKey=9425919826&itemId=28019281812&vendorItemId=94976518719">구매</a>
            """

        def make_lc_chart(price=252200, mean=248421, lowest=244960, highest=338000, mod="2026-12-23T08:38:32"):
            rec = {
                "_id": "9425919826-28019281812",
                "product_id": "9425919826",
                "item_id": "28019281812",
                "vendor_item_id": "94976518719",
                "price": price,
                "out_of_stock": False,
                "deliv_type": "로켓배송",
                "modified_at": mod,
                "factors": {"mean": mean, "lowest": lowest, "highest": highest},
            }
            ld = {
                "@context": "https://schema.org",
                "@type": "Product",
                "sku": "9425919826-28019281812",
                "name": "LG전자 퓨리케어 360 공기청정기 Hit 50㎡",
                "image": "https://thumbnail10.coupangcdn.com/thumbnails/remote/492x492ex/image/test.jpg",
                "description": f"관측 기준 ({now.month}/{now.day} 기준)",
                "aggregateRating": {"reviewCount": 400, "ratingValue": 4.8},
                "offers": {
                    "priceCurrency": "KRW",
                    "price": price,
                    "availability": "https://schema.org/InStock",
                },
                "additionalProperty": [
                    {"name": "배송", "value": "로켓배송"},
                    {"name": "관측 평균가", "value": f"{mean:,}원"},
                    {"name": "관측 최저가", "value": f"{lowest:,}원"},
                    {"name": "관측 최고가", "value": f"{highest:,}원"},
                ],
            }
            return (
                '<div>3주 평균</div>'
                '<a data-lc-vendor-item-id="94976518719">쿠팡에서 보기</a>'
                f'<script type="application/ld+json">{json.dumps(ld)}</script>'
                f'<script>window.__LC_PRODUCT__ = {json.dumps(rec)};</script>'
            )

        # 1) 실제 LG 공기청정기 가짜 할인 차단 (252,200 > 로우차트 3주 평균 248,421)
        def fake_fetch_drop(url):
            if "deal.korea-inc.com" in url:
                return make_detail_html(cur_price=252200)
            if "lowchart.com" in url:
                return make_lc_chart(price=252200, mean=248421, lowest=244960, highest=338000)
            raise RuntimeError("unexpected " + url)

        fake_res = deal_discovery.parse_dealspot_candidate(row, fake_fetch_drop, now=now)
        self.assertEqual(fake_res.get("skip_reason"), "low_discount")

        # 2) 진짜 하락 상품 통과 + 제휴 태그(lptag) 완전 제거 + 딜스팟 30일 시계열 보조 첨부
        real_row = {**row, "listed_price": 210000}

        def real_fetch(url):
            if "deal.korea-inc.com" in url:
                return make_detail_html(cur_price=210000)
            if "lowchart.com" in url:
                return make_lc_chart(price=210000, mean=275000, lowest=210000, highest=338000)
            raise RuntimeError("unexpected " + url)

        ok_res = deal_discovery.parse_dealspot_candidate(real_row, real_fetch, now=now)
        self.assertEqual(ok_res["coupang_url"], "https://www.coupang.com/vp/products/9425919826?itemId=28019281812&vendorItemId=94976518719")
        self.assertNotIn("lptag", ok_res["coupang_url"])
        self.assertEqual(ok_res["source"], "dealspot")
        self.assertEqual(ok_res["extracted_price"], 210000)
        self.assertEqual(ok_res["comparison_price"], 275000)
        self.assertTrue(len(ok_res.get("price_history_points") or []) >= 7)

        # 3) 수집 시각 24시간 초과 / 가격 불일치 차단
        stale_res = deal_discovery.parse_dealspot_candidate(
            real_row,
            lambda u: make_detail_html(cur_price=210000, last_collected=now_ts - 90000),
            now=now,
        )
        self.assertEqual(stale_res.get("skip_reason"), "stale_quote")
        mismatch_res = deal_discovery.parse_dealspot_candidate(
            {**row, "listed_price": 199000},
            lambda u: make_detail_html(cur_price=210000),
            now=now,
        )
        self.assertEqual(mismatch_res.get("skip_reason"), "unconfirmed_price")

        # 4) 로우차트 stale_quote 시 pre_search_filter 통과 + 검색 API 1회 검증으로 복구
        search_calls = []

        def stale_lc_fetch(url):
            if "deal.korea-inc.com" in url:
                return make_detail_html(cur_price=210000)
            if "lowchart.com" in url:
                return make_lc_chart(price=210000, mean=275000, lowest=210000, highest=338000, mod="2026-12-20T08:38:32")
            raise RuntimeError("dealbago_down")

        def mock_search(keyword, limit=10):
            search_calls.append(keyword)
            return {
                "rCode": "0",
                "data": {"productData": [{
                    "productId": 9425919826,
                    "productName": "LG전자 퓨리케어 360 공기청정기 Hit 50㎡",
                    "productPrice": 210000,
                    "isFreeShipping": True,
                    "isRocket": True,
                    "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=9425919826&itemId=28019281812&vendorItemId=94976518719",
                }]},
            }

        recovered = deal_discovery.parse_dealspot_candidate(
            real_row,
            stale_lc_fetch,
            live_price_search=mock_search,
            pre_search_filter=lambda d: True,
            now=now,
        )
        self.assertEqual(len(search_calls), 1)
        self.assertEqual(recovered.get("live_price_source"), "coupang_api")
        self.assertNotIn("lptag", recovered["coupang_url"])

    def test_dealbago_community_parser_and_category_rotations(self):
        import deal_discovery as dd

        now = datetime(2026, 12, 24, 1, 30, tzinfo=push_deals.KST)

        # 1) 딜바고 12개 분야 4회차 순환 (신규 1017~1021 포함)
        db_rounds = [
            dd.select_dealbago_rotation_paths(now + timedelta(minutes=30 * i))
            for i in range(4)
        ]
        self.assertEqual(len(set(db_rounds)), 4)
        all_db_cats = {p for r in db_rounds for p in r}
        for cat in ("1017", "1018", "1019", "1020", "1021"):
            self.assertTrue(any(f"cat={cat}" in p for p in all_db_cats), cat)

        # 2) 로우차트 8회차 순환 (출산/유아동 /c/221834 포함)
        lc_rounds = [
            dd.select_lowchart_rotation_paths(now + timedelta(minutes=30 * i))
            for i in range(8)
        ]
        self.assertEqual(len({r[2:] for r in lc_rounds}), 8)
        all_lc_paths = {p for r in lc_rounds for p in r[2:]}
        for path in ("/c/178155", "/c/317679", "/c/317677", "/c/183960", "/c/317678", "/c/221834", "/recent-movers"):
            self.assertIn(path, all_lc_paths)

        # 3) 딜바고 커뮤니티 목록 파싱: 쿠팡만 유지, 토스쇼핑·판매종료 제외
        list_html = """
        <a href="/deal/14693955">
          <span>상품권/포인트</span><span>토스쇼핑</span><span>아카라이브</span><span>무료배송</span>
          <p>토스 쿠팡이츠 배라 할인쿠폰</p><span>20,000원</span>
        </a>
        <a href="/deal/14695137">
          <span>식품/건강</span><span>쿠팡</span><span>펨코</span><span>무료배송</span>
          <h3>오뚜기 짜슐랭 145g, 20개</h3><span>12,100원</span>
        </a>
        <a href="/deal/14694487">
          <span>디지털/가전</span><span>쿠팡</span><span>어미새</span>
          <h3>벨킨 Qi2 15W 3in1 충전기</h3><span>58,300원</span>
        </a>
        <a href="/deal/14668336">
          <span>디지털/가전</span><span>쿠팡</span><span>퀘이사존</span>
          <h3>르젠 가열식 가습기</h3><span>57,800원</span>
        </a>
        <a href="/deal/14660000">
          <span>식품/건강</span><span>쿠팡</span><span>뽐뿌</span><span>판매종료</span>
          <h3>품절 상품</h3><span>9,900원</span>
        </a>
        """
        rows = dd.list_dealbago_community_candidates(lambda _: list_html, extra_paths=())
        self.assertEqual([r["id"] for r in rows], ["dealbago_comm_14695137", "dealbago_comm_14694487", "dealbago_comm_14668336"])
        self.assertEqual([r["origin"] for r in rows], ["펨코", "어미새", "퀘이사존"])

        # 4) 상세 파싱: 제휴 태그 제거 + 설명란 쿠팡상품번호로 itemId 복구 + 로우차트 교차검증
        def make_detail_html(
            *,
            seller="쿠팡",
            availability="InStock",
            price=12100,
            posted_dt=None,
            origin_url="https://www.fmkorea.com/10685634355",
            buy_url="https://link.coupang.com/re/AFFSDP?lptag=AF0935226&subid=dealbago&pageKey=6480900046&vendorItemId=90747448622&traceid=abc",
            desc="쿠팡상품번호: 6480900046 - 17909998359\n좋은 딜입니다",
        ):
            dt_iso = (now - timedelta(minutes=20) if posted_dt is None else posted_dt).isoformat()
            ld = {
                "@context": "https://schema.org",
                "@type": "Product",
                "name": "오뚜기 짜슐랭 145g, 20개",
                "description": desc,
                "offers": {
                    "priceCurrency": "KRW",
                    "price": price,
                    "availability": f"https://schema.org/{availability}",
                    "seller": {"@type": "Organization", "name": seller},
                },
            }
            return (
                f'<time datetime="{dt_iso}"></time>'
                f'<a href="{origin_url}">원본글 ↗</a>'
                f'<a href="{buy_url}">구매하기</a>'
                f'<script type="application/ld+json">{json.dumps(ld)}</script>'
            )

        def make_lc_page(*, price=12100, mean=18000, lowest=12100, highest=23700, mod_dt=None):
            from datetime import timezone
            m_dt = (now - timedelta(minutes=15) if mod_dt is None else mod_dt).astimezone(timezone.utc).replace(tzinfo=None).isoformat()
            rec = {
                "_id": "6480900046-17909998359",
                "product_id": "6480900046",
                "item_id": "17909998359",
                "vendor_item_id": "90747448622",
                "price": price,
                "out_of_stock": False,
                "deliv_type": "로켓배송",
                "modified_at": m_dt,
                "factors": {"mean": mean, "lowest": lowest, "highest": highest},
            }
            ld = {
                "@context": "https://schema.org",
                "@type": "Product",
                "sku": "6480900046-17909998359",
                "name": "오뚜기 짜슐랭 145g, 20개",
                "image": "https://thumbnail10.coupangcdn.com/thumbnails/remote/492x492ex/image/jj.jpg",
                "description": f"관측 기준 ({now.month}/{now.day} 기준)",
                "aggregateRating": {"reviewCount": 500, "ratingValue": 4.7},
                "offers": {
                    "priceCurrency": "KRW",
                    "price": price,
                    "availability": "https://schema.org/InStock",
                },
                "additionalProperty": [
                    {"name": "배송", "value": "로켓배송"},
                    {"name": "관측 평균가", "value": f"{mean:,}원"},
                    {"name": "관측 최저가", "value": f"{lowest:,}원"},
                    {"name": "관측 최고가", "value": f"{highest:,}원"},
                ],
            }
            return (
                '<div>3주 평균</div>'
                '<a data-lc-vendor-item-id="90747448622">쿠팡에서 보기</a>'
                f'<script type="application/ld+json">{json.dumps(ld)}</script>'
                f'<script>window.__LC_PRODUCT__ = {json.dumps(rec)};</script>'
            )

        def fetch_ok(url):
            if url == "https://dealbago.com/deal/14695137":
                return make_detail_html()
            if "lowchart.com/6480900046-17909998359" in url:
                return make_lc_page()
            raise RuntimeError("unexpected " + url)

        parsed = dd.parse_dealbago_community_candidate(
            "https://dealbago.com/deal/14695137", fetch_ok, lambda u: (u, ""), now=now
        )
        self.assertEqual(parsed["coupang_url"], "https://www.coupang.com/vp/products/6480900046?itemId=17909998359&vendorItemId=90747448622")
        self.assertNotIn("lptag", parsed["coupang_url"])
        self.assertNotIn("subid", parsed["coupang_url"])
        self.assertEqual(parsed["source"], "dealbago_comm")
        self.assertEqual(parsed["extracted_price"], 12100)

        # 5) 퀘이사존 제휴홍보 게시판, 120분 초과 만료, 비쿠팡 판매자 차단
        self.assertEqual(
            dd.parse_dealbago_community_candidate(
                "https://dealbago.com/deal/14668336",
                lambda _: make_detail_html(origin_url="https://quasarzone.com/bbs/qb_partnersaleinfo/views/302407"),
                lambda u: (u, ""),
                now=now,
            ).get("skip_reason"),
            "unverified_source",
        )
        self.assertEqual(
            dd.parse_dealbago_community_candidate(
                "https://dealbago.com/deal/14695137",
                lambda _: make_detail_html(posted_dt=now - timedelta(minutes=210)),
                lambda u: (u, ""),
                now=now,
            ).get("skip_reason"),
            "expired",
        )
        self.assertEqual(
            dd.parse_dealbago_community_candidate(
                "https://dealbago.com/deal/14695137",
                lambda _: make_detail_html(seller="토스쇼핑"),
                lambda u: (u, ""),
                now=now,
            ).get("skip_reason"),
            "unverified_source",
        )

        # 6) 로우차트 stale_quote → 검색 API 1회 검증 복구
        search_calls = []

        def fetch_stale(url):
            if url == "https://dealbago.com/deal/14695137":
                return make_detail_html()
            if "lowchart.com/6480900046-17909998359" in url:
                return make_lc_page(mod_dt=now - timedelta(days=2))
            raise RuntimeError("dealbago_down")

        def mock_search(keyword, limit=10):
            search_calls.append(keyword)
            return {
                "rCode": "0",
                "data": {"productData": [{
                    "productId": 6480900046,
                    "productName": "오뚜기 짜슐랭 145g, 20개",
                    "productPrice": 12100,
                    "isFreeShipping": True,
                    "isRocket": True,
                    "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=6480900046&itemId=17909998359&vendorItemId=90747448622",
                }]},
            }

        recovered = dd.parse_dealbago_community_candidate(
            "https://dealbago.com/deal/14695137",
            fetch_stale,
            lambda u: (u, ""),
            now=now,
            live_price_search=mock_search,
            pre_search_filter=lambda d: True,
        )
        self.assertEqual(len(search_calls), 1)
        self.assertEqual(recovered.get("live_price_source"), "coupang_api")
        self.assertEqual(recovered.get("source"), "dealbago_comm")

        # 7) 마감 감지(OutOfStock / 판매종료) + dealbago 쿨다운 상속
        from types import SimpleNamespace
        oos_resp = SimpleNamespace(status_code=200, text=make_detail_html(availability="OutOfStock"), headers={})
        with patch.object(push_deals, "_http_get", return_value=oos_resp):
            self.assertTrue(push_deals._is_source_post_closed("dealbago_comm", "https://dealbago.com/deal/14695137"))
        sold_resp = SimpleNamespace(status_code=200, text='<main><h1>[판매종료] 테스트 상품</h1></main>', headers={})
        with patch.object(push_deals, "_http_get", return_value=sold_resp):
            self.assertTrue(push_deals._is_source_post_closed("dealbago_comm", "https://dealbago.com/deal/14695137"))
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {}, clear=False), patch.object(push_deals, "_RUN_BLOCKED_SOURCES", set()):
            os.environ.pop("GITHUB_ACTIONS", None)
            db = ph.PriceHistoryDB(str(Path(td) / "cd_dbc.db"))
            db.set_source_cooldown("dealbago", 429, 60, reason="http_429")
            self.assertIsNotNone(push_deals._is_discovery_blocked("dealbago_comm", db))

        # 8) 최신 ID 우선 정렬 검증 (/ + /?q=쿠팡 혼합)
        older_search = """
        <a href="/deal/14500000">
          <span>식품/건강</span><span>쿠팡</span><span>뽐뿌</span>
          <h3>오래된 검색 결과</h3><span>5,000원</span>
        </a>
        <a href="/deal/14750000">
          <span>식품/건강</span><span>쿠팡</span><span>펨코</span>
          <h3>최신 검색 결과</h3><span>9,900원</span>
        </a>
        """
        sorted_rows = dd.list_dealbago_community_candidates(
            lambda u: older_search if "q=" in u else list_html,
            extra_paths=(),
        )
        self.assertEqual(
            [r["id"] for r in sorted_rows],
            ["dealbago_comm_14750000", "dealbago_comm_14695137", "dealbago_comm_14694487", "dealbago_comm_14668336", "dealbago_comm_14500000"],
        )

        # 9) Product JSON-LD가 없고 BreadcrumbList/h1만 있는 구형 글은 영구 unavailable_offer 처리
        old_no_product = (
            '<h1>아빠새) 쿠팡 팸퍼스 엔젤브리즈 기저귀</h1>'
            '<script type="application/ld+json">{"@context":"https://schema.org","@type":"BreadcrumbList","itemListElement":[]}</script>'
        )
        self.assertEqual(
            dd.parse_dealbago_community_candidate(
                "https://dealbago.com/deal/14519517",
                lambda _: old_no_product,
                lambda u: (u, ""),
                now=now,
            ),
            {"skip_reason": "unavailable_offer"},
        )

        # 10) _chart_detail_with_fallback: prefetched 딜바고가 영구 거절 사유를 반환하면 stale_quote 대신 그대로 반환
        with patch.object(dd, "_chart_detail", return_value={"skip_reason": "stale_quote"}), \
             patch.object(dd, "_dealbago_detail", return_value={"skip_reason": "above_observed_low"}):
            fb_perm = dd._chart_detail_with_fallback(
                "7665795963", "20435225557", "87516110646", 4380,
                lambda _: "", now, strict_automated=True, prefetched_dealbago_raw="<html></html>",
            )
            self.assertEqual(fb_perm, {"skip_reason": "above_observed_low"})

        # 11) parse_dealspot_candidate: 차트 기준선을 먼저 확인해 탈락 시 Search API 0회 호출, ds_points<7 이어도 복구
        ds_row = {
            "id": "dealspot_9425919826_28019281812_94976518719_210000",
            "source": "dealspot",
            "link": "https://deal.korea-inc.com/deal/lg-purifier-9425919826/",
            "title": "LG전자 퓨리케어 공기청정기",
            "product_id": "9425919826",
            "item_id": "28019281812",
            "vendor_item_id": "94976518719",
            "listed_price": 210000,
        }
        now_ts = int(now.timestamp())
        ds_short_html = (
            '<h1>LG전자 퓨리케어 공기청정기</h1>'
            f'<div id="kid-price-chart-v5-1" data-history=\'[{{"t":{now_ts - 86400},"p":270000}}]\' '
            f'data-current-price="210000" data-last-collected="{now_ts - 1800}"></div>'
            '<a href="https://link.coupang.com/re/AFFSDP?lptag=AF1855164&pageKey=9425919826&itemId=28019281812&vendorItemId=94976518719">구매</a>'
        )
        ds_calls = []
        with patch.object(dd, "_chart_detail_with_fallback", return_value={"skip_reason": "stale_quote"}), \
             patch.object(dd, "lookup_api_verified_chart_baseline", return_value={"skip_reason": "low_review_trust"}):
            res_ds_skip = dd.parse_dealspot_candidate(
                ds_row, lambda _: ds_short_html,
                live_price_search=lambda k, limit=10: ds_calls.append(k) or {},
                pre_search_filter=lambda _: True, now=now,
            )
            self.assertEqual(res_ds_skip.get("skip_reason"), "low_review_trust")
            self.assertEqual(ds_calls, [])

        with patch.object(dd, "_chart_detail_with_fallback", return_value={"skip_reason": "stale_quote"}), \
             patch.object(dd, "lookup_api_verified_chart_baseline", return_value={
                 "coupang_url": "https://www.coupang.com/vp/products/9425919826?itemId=28019281812&vendorItemId=94976518719",
                 "extracted_title": "LG전자 퓨리케어 공기청정기",
                 "comparison_price": 270000,
             }):
            res_ds_filt = dd.parse_dealspot_candidate(
                ds_row, lambda _: ds_short_html,
                live_price_search=lambda k, limit=10: ds_calls.append(k) or {},
                pre_search_filter=lambda _: False, now=now,
            )
            self.assertEqual(res_ds_filt.get("skip_reason"), "low_discount")
            self.assertEqual(ds_calls, [])

            res_ds_ok = dd.parse_dealspot_candidate(
                ds_row, lambda _: ds_short_html,
                live_price_search=lambda k, limit=10: ds_calls.append(k) or {
                    "rCode": "0",
                    "data": {"productData": [{
                        "productId": 9425919826, "productName": "LG전자 퓨리케어 공기청정기",
                        "productPrice": 210000, "isFreeShipping": True, "isRocket": True,
                        "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=9425919826&itemId=28019281812&vendorItemId=94976518719",
                    }]},
                },
                pre_search_filter=lambda _: True, now=now,
            )
            self.assertEqual(len(ds_calls), 1)
            self.assertEqual(res_ds_ok.get("live_price_source"), "coupang_api")
            self.assertEqual(res_ds_ok.get("source"), "dealspot")

        # 12) lookup_market_price_reference: iid가 비어 있고 pid+vid만 있어도 딜바고로 조회 성공
        fetched_urls = []
        with patch.object(dd, "_parse_dealbago_market_stats", return_value={"comparison_price": 15000, "baseline_source": "dealbago"}):
            ref = dd.lookup_market_price_reference(
                "123456", "", "987654", 10000,
                lambda u: fetched_urls.append(u) or "<html></html>", now=now,
            )
            self.assertEqual(ref.get("comparison_price"), 15000)
            self.assertEqual(fetched_urls, ["https://dealbago.com/coupang/123456?opt=987654"])

    def test_whatdeal_rss_share_parser_rapidocr_and_naver_market(self):
        from datetime import timezone
        from email.utils import format_datetime
        from types import SimpleNamespace
        import deal_discovery as dd
        import naver_market

        now = datetime(2026, 12, 25, 17, 0, tzinfo=push_deals.KST)
        pub_ok = format_datetime(now - timedelta(minutes=25))
        pub_old = format_datetime(now - timedelta(hours=5))

        rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>씨그램 레몬 무라벨, 350ml, 24개</title>
            <link>https://whatdeal.kr/share/fmkorea_10689771302/seagram</link>
            <description>10,010원 · 쿠팡 · 무료</description>
            <pubDate>{pub_ok}</pubDate>
          </item>
          <item>
            <title>배라 쿠폰</title>
            <link>https://whatdeal.kr/share/arca_999/eats</link>
            <description>15,000원 · 쿠팡이츠 · 무료</description>
            <pubDate>{pub_ok}</pubDate>
          </item>
          <item>
            <title>타몰 상품</title>
            <link>https://whatdeal.kr/share/ppomppu_888/naver</link>
            <description>12,000원 · 네이버 · 무료</description>
            <pubDate>{pub_ok}</pubDate>
          </item>
          <item>
            <title>오래된 쿠팡 딜</title>
            <link>https://whatdeal.kr/share/fmkorea_777/old</link>
            <description>9,900원 · 쿠팡 · 무료</description>
            <pubDate>{pub_old}</pubDate>
          </item>
          <item>
            <title>카시오 시계</title>
            <link>https://whatdeal.kr/share/fmkorea_10689846992/casio</link>
            <description>21,920원 · 쿠팡 해외직구 · 무료</description>
            <pubDate>{pub_ok}</pubDate>
          </item>
        </channel></rss>"""
        rows = dd.list_whatdeal_candidates(lambda _: rss_xml, now=now)
        self.assertEqual([r["id"] for r in rows], ["whatdeal_fmkorea_10689771302", "whatdeal_fmkorea_10689846992"])
        self.assertEqual(rows[0]["origin"], "에펨코리아")
        self.assertEqual(rows[0]["listed_price"], 10010)

        def make_share_html(
            *,
            ended=False,
            origin_url="https://www.fmkorea.com/10689771302",
            buy_url="https://link.coupang.com/a/jLsqw1aOKy",
            include_share_data=True,
        ):
            end_div = '<div class="ended-overlay"><span>종료된 딜</span></div>' if ended else ""
            sd = (
                f'<script>const _shareData={{id:"fmkorea_10689771302",url:"{buy_url}",title:"씨그램"}};</script>'
                if include_share_data else '<a href="/go/fmkorea_10689771302">구매하기</a>'
            )
            return f'{end_div}<a href="{origin_url}">원문</a>{sd}'

        def make_lc_html(mod_dt=None):
            m_dt = (now - timedelta(minutes=15) if mod_dt is None else mod_dt).astimezone(timezone.utc).replace(tzinfo=None).isoformat()
            rec = {
                "_id": "8609383737-24969418996",
                "product_id": "8609383737",
                "item_id": "24969418996",
                "vendor_item_id": "91587649353",
                "price": 10010,
                "out_of_stock": False,
                "deliv_type": "로켓배송",
                "modified_at": m_dt,
                "factors": {"mean": 14000, "lowest": 10010, "highest": 15900},
            }
            ld = {
                "@context": "https://schema.org",
                "@type": "Product",
                "sku": "8609383737-24969418996",
                "name": "씨그램 레몬 무라벨, 350ml, 24개",
                "image": "https://thumbnail10.coupangcdn.com/thumbnails/remote/492x492ex/image/sg.jpg",
                "description": f"관측 기준 ({now.month}/{now.day} 기준)",
                "aggregateRating": {"reviewCount": 500, "ratingValue": 4.8},
                "offers": {"priceCurrency": "KRW", "price": 10010, "availability": "https://schema.org/InStock"},
                "additionalProperty": [
                    {"name": "배송", "value": "로켓배송"},
                    {"name": "관측 평균가", "value": "14,000원"},
                    {"name": "관측 최저가", "value": "10,010원"},
                    {"name": "관측 최고가", "value": "15,900원"},
                ],
            }
            return (
                '<div>3주 평균</div><a data-lc-vendor-item-id="91587649353">쿠팡에서 보기</a>'
                f'<script type="application/ld+json">{json.dumps(ld)}</script>'
                f'<script>window.__LC_PRODUCT__ = {json.dumps(rec)};</script>'
            )

        clean_fn = lambda u: ("https://www.coupang.com/vp/products/8609383737?itemId=24969418996&vendorItemId=91587649353", "8609383737")
        wd_ok = dd.parse_whatdeal_candidate(
            rows[0],
            lambda u: make_share_html() if "whatdeal.kr" in u else make_lc_html(),
            clean_fn,
            now=now,
        )
        self.assertEqual(wd_ok["source"], "whatdeal")
        self.assertEqual(wd_ok["extracted_price"], 10010)
        self.assertEqual(wd_ok["coupang_url"], "https://www.coupang.com/vp/products/8609383737?itemId=24969418996&vendorItemId=91587649353")

        # 종료·제휴홍보·/go/ 전용 차단 + 마감 감지
        self.assertEqual(dd.parse_whatdeal_candidate(rows[0], lambda _: make_share_html(ended=True), clean_fn, now=now).get("skip_reason"), "unavailable_offer")
        self.assertEqual(dd.parse_whatdeal_candidate(rows[0], lambda _: make_share_html(include_share_data=False), clean_fn, now=now).get("skip_reason"), "no_link")
        self.assertEqual(dd.parse_whatdeal_candidate(rows[0], lambda _: make_share_html(origin_url="https://quasarzone.com/bbs/qb_partnersaleinfo/views/1"), clean_fn, now=now).get("skip_reason"), "unverified_source")
        self.assertEqual(dd.parse_whatdeal_candidate({"link": "https://whatdeal.kr/go/fmkorea_1"}, lambda _: "", clean_fn, now=now).get("skip_reason"), "unverified_source")
        with patch.object(push_deals, "_http_get", return_value=SimpleNamespace(status_code=200, text=make_share_html(ended=True), headers={})):
            self.assertTrue(push_deals._is_source_post_closed("whatdeal", rows[0]["link"]))

        # stale_quote → 검색 API 1회 검증 복구
        wd_calls = []
        wd_rec = dd.parse_whatdeal_candidate(
            rows[0],
            lambda u: make_share_html() if "whatdeal.kr" in u else (make_lc_html(now - timedelta(days=2)) if "lowchart.com" in u else (_ for _ in ()).throw(RuntimeError("down"))),
            clean_fn,
            now=now,
            live_price_search=lambda k, limit=10: wd_calls.append(k) or {
                "rCode": "0",
                "data": {"productData": [{
                    "productId": 8609383737, "productName": "씨그램 레몬 무라벨, 350ml, 24개",
                    "productPrice": 10010, "isFreeShipping": True, "isRocket": True,
                    "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=8609383737&itemId=24969418996&vendorItemId=91587649353",
                }]},
            },
            pre_search_filter=lambda _: True,
        )
        self.assertEqual(len(wd_calls), 1)
        self.assertEqual(wd_rec.get("live_price_source"), "coupang_api")
        self.assertEqual(wd_rec.get("source"), "whatdeal")

        # 2) RapidOCR 정렬·저신뢰도 제외·폴백 검증
        from PIL import Image
        fake_res = SimpleNamespace(
            boxes=[[[120, 40], [220, 40], [220, 60], [120, 60]], [[10, 42], [90, 42], [90, 60], [10, 60]], [[10, 10], [80, 10], [80, 25], [10, 25]]],
            txts=["15,100원", "44%", "노이즈"],
            scores=[0.95, 0.92, 0.2],
        )
        with patch.object(push_deals, "_get_rapidocr_engine", return_value=lambda arr, use_cls=False: fake_res):
            self.assertEqual(push_deals._ocr_lines_with_rapidocr(Image.new("RGB", (300, 100))), ["44% 15,100원"])
        with patch.object(push_deals, "_ocr_lines_with_rapidocr", return_value=None), \
             patch.dict("sys.modules", {"winocr": None, "pytesseract": SimpleNamespace(image_to_string=lambda img, lang="": "fallback ok\n")}):
            self.assertEqual(push_deals._ocr_single_image_lines(Image.new("RGB", (100, 100))), ["fallback ok"])

        # 3) 네이버 쇼핑 API 규격 불일치 차단 + 가짜 할인 차단 + 강한 특가 통과
        naver_market.reset_run_state()
        nm_fake = naver_market.query_naver_market(
            "테스트 세제 2L 2개",
            18000,
            fetch=lambda q: (200, {"items": [
                {"title": "<b>테스트</b> 세제 2L 1개", "lprice": "9000", "mallName": "네이버", "brand": "테스트"},
                {"title": "<b>테스트</b> 세제 2L 2개", "lprice": "15000", "mallName": "G마켓", "brand": "테스트"},
                {"title": "<b>테스트</b> 세제 2L 2개", "lprice": "15500", "mallName": "11번가", "brand": "테스트"},
            ]}),
        )
        self.assertEqual(nm_fake["matched_count"], 2)
        self.assertTrue(nm_fake["is_fake_discount"])
        self.assertFalse(nm_fake["is_strong_market_deal"])
        ev_fake = push_deals.evaluate_deal_quality(
            {"naver_market": nm_fake},
            "arca",
            {"orig_price": 30000, "final_price": 18000, "discount_rate": 40, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
            "무명브랜드 테스트 세제 2L 2개", "", option_key="pid:77701:vid:1",
        )
        self.assertFalse(ev_fake["passed"])
        self.assertEqual(ev_fake["reason"], "low_discount")

        naver_market.reset_run_state()
        nm_good = naver_market.query_naver_market(
            "신규브랜드 수분크림 50ml 2개",
            12000,
            fetch=lambda q: (200, {"items": [
                {"title": "신규브랜드 수분크림 50ml 2개", "lprice": "19000", "mallName": "올리브영"},
                {"title": "신규브랜드 수분크림 50ml 2개", "lprice": "21000", "mallName": "SSG"},
                {"title": "신규브랜드 수분크림 50ml 2개", "lprice": "20000", "mallName": "11번가"},
            ]}),
        )
        self.assertTrue(nm_good["is_strong_market_deal"])
        self.assertFalse(nm_good["is_fake_discount"])
        ev_good = push_deals.evaluate_deal_quality(
            {"naver_market": nm_good, "votes": 1, "comments": 2},
            "arca",
            {"orig_price": 30000, "final_price": 12000, "discount_rate": 60, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
            "신규브랜드 수분크림 50ml 2개", "", option_key="pid:77702:vid:2",
        )
        self.assertTrue(ev_good["passed"])
        self.assertNotIn("네이버", str(ev_good))

    def test_coupang_pl_enuri_city_rarity_and_rapidfuzz(self):
        import enuri_market
        import naver_market
        import coupang_api
        import flyer_renderer
        from types import SimpleNamespace

        # 1) RapidFuzz 매칭 정밀도: 공통 단어만 겹치는 엉뚱한 상품 차단, 동일 브랜드/규격 통과
        self.assertTrue(
            naver_market._items_compatible("로지텍 MX Master 3S 무선 마우스", "로지텍 MX Master 3S (정품)")
        )
        self.assertFalse(
            naver_market._items_compatible("로지텍 MX Master 3S 무선 마우스", "무선 마우스 장패드 대형 데스크매트")
        )
        self.assertGreaterEqual(
            naver_market.title_similarity_score("로지텍 MX Master 3S", "로지텍 MX Master 3S (정품)"), 80.0
        )

        # 2) 에누리 SSR Flight 파서 + 가짜 할인 차단 + 강한 특가 + 403 fail-open
        def _mk_enuri_html(items_list):
            payload = {"initProductList": {"items": items_list}}
            inner = json.dumps(payload, ensure_ascii=False)
            escaped = json.dumps(inner, ensure_ascii=False)
            return f'<html><script>self.__next_f.push([1,{escaped}])</script></html>'

        enuri_html_fake = _mk_enuri_html([
            {
                "id": "90177903",
                "type": "model",
                "name": "로지텍 MX Master 3S (정품)",
                "priceInfo": {"price": 120000},
                "mallCount": 42,
                "category": {"categoryName": "마우스"},
            },
            {
                "id": "90177904",
                "type": "normal",
                "name": "[해외] 로지텍 MX Master 3S (정품)",
                "priceInfo": {"price": 70000},
                "mallCount": 0,
            },
            {
                "id": "90177905",
                "type": "model",
                "name": "로지텍 MX Master 3S + MX Keys S COMBO (정품)",
                "priceInfo": {"price": 270000},
                "mallCount": 100,
            },
        ])
        parsed_en = enuri_market.parse_enuri_search_html(enuri_html_fake)
        self.assertEqual(len(parsed_en), 3)
        self.assertEqual(parsed_en[0]["price"], 120000)

        enuri_market.reset_run_state()
        em_fake = enuri_market.query_enuri_market(
            "로지텍 MX Master 3S (정품)",
            135000,
            fetch=lambda q: (200, enuri_html_fake),
        )
        self.assertEqual(em_fake["enuri_min_price"], 120000)
        self.assertEqual(em_fake["matched_count"], 1)
        self.assertTrue(em_fake["is_fake_discount"])
        self.assertFalse(em_fake["is_strong_market_deal"])
        ev_it_fake = push_deals.evaluate_deal_quality(
            {"enuri_market": em_fake, "votes": 10, "comments": 5},
            "arca",
            {"orig_price": 160000, "final_price": 135000, "discount_rate": 15, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
            "로지텍 MX Master 3S (정품)", "", option_key="pid:90177:vid:1",
        )
        self.assertFalse(ev_it_fake["passed"])
        self.assertEqual(ev_it_fake["reason"], "low_discount")

        enuri_market.reset_run_state()
        enuri_html_good = _mk_enuri_html([
            {"id": "1", "type": "model", "name": "신규브랜드 토너 200ml 2개", "priceInfo": {"price": 22000}, "mallCount": 12},
            {"id": "2", "type": "model", "name": "신규브랜드 토너 200ml 2개", "priceInfo": {"price": 24000}, "mallCount": 8},
        ])
        em_good = enuri_market.query_enuri_market(
            "신규브랜드 토너 200ml 2개",
            15000,
            fetch=lambda q: (200, enuri_html_good),
        )
        self.assertTrue(em_good["is_strong_market_deal"])
        self.assertFalse(em_good["is_fake_discount"])
        ev_em_good = push_deals.evaluate_deal_quality(
            {"enuri_market": em_good, "votes": 1, "comments": 2},
            "arca",
            {"orig_price": 30000, "final_price": 15000, "discount_rate": 50, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
            "신규브랜드 토너 200ml 2개", "", option_key="pid:90188:vid:2",
        )
        self.assertTrue(ev_em_good["passed"])
        self.assertNotIn("에누리", str(ev_em_good))

        enuri_market.reset_run_state()
        self.assertEqual(enuri_market.query_enuri_market("로지텍 마우스", 15000, fetch=lambda q: (403, "")), {})
        self.assertTrue(enuri_market._BLOCKED)
        self.assertEqual(enuri_market.query_enuri_market("다른 마우스", 15000, fetch=lambda q: (200, enuri_html_good)), {})

        # 3) coupangPL API + 무차감 로켓 전용 관측
        api_obj = coupang_api.CoupangPartnersAPI(access_key="k", secret_key="s")
        with patch.object(api_obj, "_request", return_value={"rCode": "0", "data": []}) as req_mock:
            api_obj.get_coupang_pl_products(limit=100, brand_id=1001)
            req_mock.assert_called_once_with(
                "GET",
                "/v2/providers/affiliate_open_api/apis/openapi/v1/products/coupangPL/1001",
                params={"limit": 100},
            )
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "pl_obs.db"))
            now_dt = datetime(2026, 12, 25, 14, 0, tzinfo=push_deals.KST)
            pl_rows = [
                {
                    "productId": 10101, "productName": "탐사 생수 2L 12개", "productPrice": 6990,
                    "isRocket": True, "categoryName": "식품",
                    "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=10101&itemId=202&vendorItemId=303",
                },
                {
                    "productId": 10102, "productName": "비로켓 잡화 상품", "productPrice": 15900,
                    "isRocket": False, "categoryName": "생활용품",
                    "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=10102&itemId=204&vendorItemId=305",
                },
            ]
            funnel = {}
            observed = []
            with patch.object(push_deals.coupang_api, "get_coupang_pl_products", return_value={"rCode": "0", "data": pl_rows}) as pl_mock, \
                 patch.object(push_deals, "save_seen"):
                stat = push_deals.run_coupang_pl_shadow_observe(
                    set(), db, now_dt=now_dt, funnel_by_source=funnel, observed_rows=observed
                )
            self.assertEqual(stat["found"], 1)
            self.assertEqual(stat["price_ok"], 1)
            self.assertEqual(len(observed), 1)
            self.assertEqual(funnel["coupang_pl"]["price_ok"], 1)
            self.assertGreaterEqual(pl_mock.call_count, 1)

        # 4) city.kr/ln 클린 목록·상세 파서·종료 감지
        city_list_html = (
            '<table><tbody>'
            '<tr class="notice"><td>공지</td><td></td><td></td><td></td><td><a href="/ln/1">공지 [쿠팡]</a></td><td>2020/01/01</td></tr>'
            '<tr><td>2</td><td></td><td></td><td>음식</td><td><a href="/ln/43701240">[쿠팡와우] 마가렛트 오리지널 352g 1개 (3,450원)</a></td><td>14:00</td></tr>'
            '<tr><td>3</td><td></td><td></td><td>음식</td><td><a href="/ln/43701241">[쿠팡이츠] 할인쿠폰</a></td><td>14:05</td></tr>'
            '<tr><td>4</td><td></td><td></td><td>음식</td><td><a href="/ln/43701242">[11번가] 캔디 (1,000원)</a></td><td>14:10</td></tr>'
            '</tbody></table>'
        )
        city_detail_html = (
            '<html><head><meta property="og:title" content="[쿠팡와우] 마가렛트 오리지널 352g 1개 (3,450원)"></head>'
            '<body><div class="xe_content">'
            '<a href="https://link.coupang.com/a/jJjUyMKb80">링크</a>'
            '<img src="/files/attach/sample.png">'
            '마가렛트 오리지널 352g 3,450원 무료배송</div>'
            '<div>추천 수 3 비추천 수 0</div></body></html>'
        )
        city_closed_html = (
            '<html><head><meta property="og:title" content="[종료] [쿠팡와우] 마가렛트 오리지널 352g"></head>'
            '<body><div class="xe_content">종료됨</div></body></html>'
        )
        with patch.object(push_deals, "_http_get", side_effect=[
            SimpleNamespace(status_code=200, text=city_list_html),
            SimpleNamespace(status_code=200, text=city_detail_html),
            SimpleNamespace(status_code=200, text=city_closed_html),
        ]), patch.object(push_deals, "_is_source_blocked_this_run", return_value=False):
            c_rows = push_deals.collect_city_deals()
            self.assertEqual([r["id"] for r in c_rows], ["city_43701240"])
            self.assertEqual(c_rows[0]["link"], "https://www.city.kr/ln/43701240")
            c_det = push_deals.parse_city_detail("https://www.city.kr/ln/43701240")
            self.assertEqual(c_det["coupang_url"], "https://link.coupang.com/a/jJjUyMKb80")
            self.assertEqual(c_det["img_url"], "https://www.city.kr/files/attach/sample.png")
            self.assertEqual(c_det["votes"], 3)
            self.assertTrue(push_deals._is_source_post_closed("city", "https://www.city.kr/ln/43701240"))

        # 5) 1일 오류 급락 격리(최신 급락은 보존) + 90일 희소성 계산 + 캡션 게이트(기본 OFF)
        glitched_rows = [
            ("2026-12-01", 10000, True),
            ("2026-12-02", 10000, True),
            ("2026-12-03", 6000, True),
            ("2026-12-04", 10000, True),
            ("2026-12-05", 10000, True),
            ("2026-12-06", 7200, True),
        ]
        cleaned = ph._filter_anomalous_price_days(glitched_rows)
        cleaned_dates = [d for d, _ in cleaned]
        self.assertNotIn("2026-12-03", cleaned_dates)
        self.assertIn("2026-12-06", cleaned_dates)

        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "rarity.db"))
            base_dt = datetime(2026, 12, 25, 12, 0, tzinfo=push_deals.KST)
            for d_ago in range(1, 20):
                db.record_observation(
                    option_key="pid:55501:vid:1",
                    product_id="55501",
                    total_price=16980 if d_ago > 1 else 13500,
                    sale_price=16980 if d_ago > 1 else 13500,
                    shipping_type="wow_free",
                    category="living",
                    source="direct_tracker",
                    now=base_dt - timedelta(days=d_ago),
                )
            r_stat = db.get_price_rarity("pid:55501:vid:1", "wow_free", 13500, now=base_dt)
            self.assertIsNotNone(r_stat)
            self.assertEqual(r_stat["observed_days"], 19)
            self.assertEqual(r_stat["days_at_or_below"], 1)
            self.assertIn("단 2번만 나온 가격", r_stat["rarity_label"])

            sample_item = [{
                "clean_title": "온종일화롯불 포켓형 핫팩 100g 60개",
                "short_title": "온종일화롯불 핫팩 60개",
                "orig_price": 16980,
                "sale_price": 13500,
                "discount_rate": 20,
                "comparison_label": "30일 중앙값",
                "deeplink": "https://link.coupang.com/a/hotpackSample",
                "shipping_label": "와우 무료배송",
                "rarity_label": r_stat["rarity_label"],
            }]
            with patch.dict(os.environ, {"ENABLE_RARITY_CAPTION_LINE": "0"}):
                cap_off, _ = flyer_renderer.format_flyer_caption_and_buttons(sample_item)
            with patch.dict(os.environ, {"ENABLE_RARITY_CAPTION_LINE": "1"}):
                cap_on, _ = flyer_renderer.format_flyer_caption_and_buttons(sample_item)
            self.assertNotIn("단 2번만 나온 가격", cap_off)
            self.assertIn("단 2번만 나온 가격", cap_on)

    def test_ohmyget_img_reuse_seed_budget_dealspot_rescue_and_title_clean(self):
        import deal_discovery as dd
        import json

        # 1) 제목 원글 말투 제거
        self.assertEqual(
            push_deals.clean_display_title("뜬금없는 일본산 코카콜라 제로 350ml 24개"),
            "일본산 코카콜라 제로 350ml 24개",
        )

        # 2) 로우차트/딜바고 trusted img_url 추출 및 process_deal 이미지 보완(검색 API 절약)
        now_dt = datetime.now(push_deals.KST).replace(hour=19, minute=0, second=0, microsecond=0)
        lc_img_url = "https://thumbnail6.coupangcdn.com/thumbnails/remote/492x492ex/image/coke.jpg"
        lc_html = (
            '<html><body>3주 평균<script type="application/ld+json">'
            + json.dumps({
                "@type": "Product",
                "sku": "777001-888001",
                "name": "코카콜라 제로 350ml 24개",
                "image": [lc_img_url],
                "description": f"({now_dt.month}/{now_dt.day} 기준)",
                "offers": {"priceCurrency": "KRW", "availability": "https://schema.org/InStock", "price": 17000},
                "aggregateRating": {"@type": "AggregateRating", "ratingValue": 4.9, "reviewCount": 500},
                "additionalProperty": [
                    {"name": "관측 평균가", "value": "19,000원"},
                    {"name": "관측 최저가", "value": "12,900원"},
                    {"name": "관측 최고가", "value": "21,000원"},
                    {"name": "배송", "value": "로켓배송"},
                ],
            }, ensure_ascii=False)
            + '</script><a data-lc-vendor-item-id="999001">쿠팡에서 보기</a></body></html>'
        )
        m_ref = dd.lookup_market_price_reference(
            "777001", "888001", "999001", 13000, lambda u: lc_html.encode("utf-8"), now=now_dt
        )
        self.assertEqual(m_ref.get("img_url"), lc_img_url)
        eval_d = {}
        push_deals._apply_market_baseline_to_eval_deal(eval_d, m_ref)
        self.assertEqual(eval_d.get("market_img_url"), lc_img_url)
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "img_reuse.db"))
            fq = []
            with patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_ocr_cache"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "_enqueue_immediate_category_dm"), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 patch.object(push_deals, "is_quiet_hours", return_value=True), \
                 patch.object(push_deals, "_fetch_discovery_page", return_value=lc_html.encode("utf-8")), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/cokeImg"):
                ok_img = push_deals.process_deal(
                    {"id": "arca_img_reuse_1", "title": "코카콜라 제로 350ml 24개 13,000원", "link": "https://arca.live/b/hotdeal/9911", "votes": 10, "downvotes": 0, "comments": 5},
                    lambda _u: {
                        "coupang_url": "https://www.coupang.com/vp/products/777001?itemId=888001&vendorItemId=999001",
                        "body_text": "정가 20,000원 -> 특가 13,000원 무료배송",
                        "img_url": "https://community.example/thumb.jpg",
                        "extracted_shipping": "무료배송",
                    },
                    "arca",
                    set(),
                    flyer_queue=fq,
                    ocr_cache={},
                )
            self.assertTrue(ok_img)
            self.assertEqual(fq[0]["img_url"], lc_img_url)

        # 3) it_seed_shadow budget_blocked는 seed_api_error가 아니라 budget_skipped로 집계하고 루프 중단
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "seed_budget.db"))
            funnel = {}
            with patch.object(push_deals, "_consume_search_api_budget", return_value=True), \
                 patch.object(push_deals, "_call_search_products", return_value={"rCode": "-1", "rMessage": "search_budget_blocked"}) as s_mock, \
                 patch.object(push_deals, "save_seen"):
                stat = push_deals.run_high_ticket_seed_observe(
                    set(),
                    db,
                    now_dt=now_dt,
                    funnel_by_source=funnel,
                    seeds=(("로지텍 마우스", 30000), ("삼성 모니터", 100000)),
                )
            self.assertEqual(s_mock.call_count, 1)
            self.assertEqual(stat.get("api_errors"), 0)
            self.assertEqual(stat.get("budget_skipped"), 1)
            self.assertNotIn("seed_api_error", funnel["it_seed_shadow"]["reasons"])
            self.assertEqual(funnel["it_seed_shadow"]["reasons"]["budget_skipped"], 1)

        # 4) ohmyget /mall/coupang 직링크 추출(/go/ 호출 0회) + fmkorea/지연 글 제외 + 검증
        om_list_html = (
            '<div>'
            '<div><span>생활</span><a href="/go/out?u=https%3A%2F%2Fwww.coupang.com%2Fvp%2Fproducts%2F8156868759%3FitemId%3D23240396420%26vendorItemId%3D90272828566&id=eomisae-217601797">생활</a>'
            '<a href="/go/out?u=https%3A%2F%2Fwww.coupang.com%2Fvp%2Fproducts%2F8156868759%3FitemId%3D23240396420%26vendorItemId%3D90272828566&id=eomisae-217601797">카시오 웨이브셉터 시계 54,000원</a>'
            '<span>53분전</span></div>'
            '<div><a href="/go/out?u=https%3A%2F%2Fwww.fmkorea.com%2F12345&id=fmkorea-12345">에펨 원글 링크 10,000원</a><span>방금전</span></div>'
            '<div><a href="/go/out?u=https%3A%2F%2Fwww.coupang.com%2Fvp%2Fproducts%2F999%3FitemId%3D1%26vendorItemId%3D2&id=eomisae-999">오래된 딜 15,000원</a><span>15시간전</span></div>'
            '</div>'
        )
        fetched_urls = []

        def _om_fetch(u):
            fetched_urls.append(u)
            if u == dd.OHMYGET_LIST_URL:
                return om_list_html.encode("utf-8")
            return (
                '<html><body>3주 평균<script type="application/ld+json">'
                + json.dumps({
                    "@type": "Product",
                    "sku": "8156868759-23240396420",
                    "name": "카시오 웨이브셉터 시계",
                    "description": f"({now_dt.month}/{now_dt.day} 기준)",
                    "offers": {"priceCurrency": "KRW", "availability": "https://schema.org/InStock", "price": 54000},
                    "aggregateRating": {"@type": "AggregateRating", "ratingValue": 4.8, "reviewCount": 400},
                    "additionalProperty": [
                        {"name": "관측 평균가", "value": "79,000원"},
                        {"name": "관측 최저가", "value": "54,000원"},
                        {"name": "관측 최고가", "value": "85,000원"},
                        {"name": "배송", "value": "로켓배송"},
                    ],
                }, ensure_ascii=False)
                + '</script><a data-lc-vendor-item-id="90272828566">쿠팡에서 보기</a>'
                + '<script>window.__LC_PRODUCT__='
                + json.dumps({
                    "product_id": "8156868759", "item_id": "23240396420", "vendor_item_id": "90272828566",
                    "price": 54000, "out_of_stock": False, "modified_at": (now_dt - timedelta(minutes=10)).isoformat(),
                })
                + ';</script></body></html>'
            ).encode("utf-8")

        om_rows = dd.list_ohmyget_candidates(_om_fetch)
        self.assertEqual([r["id"] for r in om_rows], ["ohmyget_eomisae-217601797"])
        self.assertEqual(om_rows[0]["listed_price"], 54000)
        self.assertEqual(om_rows[0]["origin"], "eomisae")
        om_det = dd.parse_ohmyget_candidate(om_rows[0], _om_fetch, push_deals.clean_coupang_url, now=now_dt)
        self.assertEqual(om_det["source"], "ohmyget")
        self.assertEqual(om_det["extracted_price"], 54000)
        self.assertFalse(any("/go/" in u or "/api/" in u for u in fetched_urls))

        # 5) dealspot 36시간 경과 건: API 미지정 시 stale_quote, API 검증 지정 시 live 가격 확인 후 구제(72시간 초과 차단)
        def _mk_ds_html(hours_ago):
            last_ts = int((now_dt - timedelta(hours=hours_ago)).timestamp())
            hist_json = json.dumps([
                {"t": int((now_dt - timedelta(days=5)).timestamp()), "p": 18000},
                {"t": int((now_dt - timedelta(days=2)).timestamp()), "p": 12000},
            ])
            return (
                f'<html><body><h1>테스트 세제 2L 2개</h1>'
                f'<a href="https://link.coupang.com/re/AFFSDP?pageKey=555111&itemId=222333&vendorItemId=444555">쿠팡</a>'
                f"<div id='kid-price-chart-v5-1' data-current-price='12000' data-last-collected='{last_ts}' data-history='{hist_json}'></div>"
                f'</body></html>'
            ).encode("utf-8")

        def _ds_lc_html(hours_ago=24):
            return (
                '<html><body>3주 평균<script type="application/ld+json">'
                + json.dumps({
                    "@type": "Product",
                    "sku": "555111-222333",
                    "name": "테스트 세제 2L 2개",
                    "description": f"({now_dt.month}/{now_dt.day} 기준)",
                    "offers": {"priceCurrency": "KRW", "availability": "https://schema.org/InStock", "price": 12000},
                    "aggregateRating": {"@type": "AggregateRating", "ratingValue": 4.8, "reviewCount": 350},
                    "additionalProperty": [
                        {"name": "관측 평균가", "value": "18,000원"},
                        {"name": "관측 최저가", "value": "12,000원"},
                        {"name": "관측 최고가", "value": "19,000원"},
                        {"name": "배송", "value": "로켓배송"},
                    ],
                }, ensure_ascii=False)
                + '</script><a data-lc-vendor-item-id="444555">쿠팡에서 보기</a>'
                + '<script>window.__LC_PRODUCT__='
                + json.dumps({
                    "product_id": "555111", "item_id": "222333", "vendor_item_id": "444555",
                    "price": 12000, "out_of_stock": False, "modified_at": (now_dt - timedelta(hours=hours_ago)).isoformat(),
                })
                + ';</script></body></html>'
            ).encode("utf-8")

        ds_row = {"id": "dealspot_1", "title": "테스트 세제 2L 2개", "link": "https://deal.korea-inc.com/deal/1", "listed_price": 12000}
        ds_no_api = dd.parse_dealspot_candidate(
            ds_row, lambda u: _mk_ds_html(36) if "korea-inc" in u else _ds_lc_html(24), now=now_dt
        )
        self.assertEqual(ds_no_api.get("skip_reason"), "stale_quote")

        api_calls = []
        ds_rescued = dd.parse_dealspot_candidate(
            ds_row,
            lambda u: _mk_ds_html(36) if "korea-inc" in u else _ds_lc_html(24),
            live_price_search=lambda kw, limit=10: (api_calls.append(kw) or {
                "rCode": "0",
                "data": {"productData": [{
                    "productId": 555111, "productName": "테스트 세제 2L 2개",
                    "productPrice": 12000, "isFreeShipping": True, "isRocket": True,
                    "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=555111&itemId=222333&vendorItemId=444555",
                }]},
            }),
            now=now_dt,
        )
        self.assertEqual(len(api_calls), 1)
        self.assertEqual(ds_rescued.get("live_price_source"), "coupang_api")
        self.assertEqual(ds_rescued.get("extracted_price"), 12000)

        ds_too_old = dd.parse_dealspot_candidate(
            ds_row,
            lambda u: _mk_ds_html(80) if "korea-inc" in u else _ds_lc_html(24),
            live_price_search=lambda kw, limit=10: self.fail("should not call API for >72h dealspot"),
            now=now_dt,
        )
        self.assertEqual(ds_too_old.get("skip_reason"), "stale_quote")

    def test_city_prefix_headline_spec_cross_recheck_goldbox_early_ohmyget_and_it_rescue(self):
        from types import SimpleNamespace
        import deal_discovery as dd
        import deal_quality as dq
        import it_market

        # 1) city.kr 빈 h1 + 일반 h1('핫딜 정보') + og:title 사이트 슬로건 제거 & 상품명 보존 + [종료] 감지
        city_html = (
            '<html><head><meta property="og:title" content="함께해서 즐거워지는곳 - 시티 - [쿠팡] 오뚜기 가뿐한끼 저당 매콤닭가슴살 카레, 130g, 4개"></head>'
            '<body><h1></h1><h1>핫딜 정보</h1><div class="xe_content">'
            '<a href="https://link.coupang.com/a/cityTest1">구매</a>'
            '오뚜기 가뿐한끼 3,800원 무료배송</div><div>추천 수 2</div></body></html>'
        )
        city_closed_html = (
            '<html><head><meta property="og:title" content="함께해서 즐거워지는곳 - 시티 - [종료] [쿠팡] 오뚜기 가뿐한끼 130g 4개"></head>'
            '<body><h1></h1><h1>핫딜 정보</h1><div class="xe_content">종료</div></body></html>'
        )
        with patch.object(push_deals, "_http_get", side_effect=[
            SimpleNamespace(status_code=200, text=city_html),
            SimpleNamespace(status_code=200, text=city_closed_html),
        ]):
            det = push_deals.parse_city_detail("https://www.city.kr/ln/16599999")
            self.assertIn("오뚜기 가뿐한끼", det["extracted_title"])
            self.assertNotIn("함께해서", det["extracted_title"])
            self.assertNotIn("시티", det["extracted_title"])
            self.assertTrue(push_deals._is_source_post_closed("city", "https://www.city.kr/ln/16599999"))

        cleaned_city = push_deals.clean_display_title(
            "함께해서 즐거워지는곳 - 시티 - [쿠팡] 오뚜기 가뿐한끼 저당 매콤닭가슴살 카레, 130g, 4개"
        )
        self.assertTrue(cleaned_city.startswith("오뚜기 가뿐한끼"))
        city_hl = dq.headline(
            "함께해서 즐거워지는곳 - 시티 - [쿠팡] 오뚜기 가뿐한끼 저당 매콤닭가슴살 카레, 130g, 4개"
        )
        self.assertIn("오뚜기 가뿐한끼", city_hl)
        self.assertNotIn("함께해서", city_hl)
        self.assertNotIn("시티", city_hl)

        # 2) #999 규격 중복 버그('26g x 26g') 및 말미 'x' 방지
        hl999 = dq.headline("일본 새우깡 카루비 캇파에비센 26g x 24봉지, 26g, 1개")
        self.assertNotIn("26g x 26g", hl999)
        self.assertFalse(hl999.rstrip().endswith(" x"))
        self.assertIn("24봉지", hl999)

        # 3) 교차 출처 딜바고 실시간가 상승(15%+) 시 캡션 보존·모음판 숨김 & ohmyget 품절 마감
        posts = [
            {
                "message_id": 910,
                "posted_at": datetime.now(push_deals.KST).isoformat(),
                "items": [{
                    "source": "arca",
                    "source_url": "https://arca.live/b/hotdeal/12345",
                    "product_id": "111222",
                    "option_key": "pid:111222:vid:333444",
                    "sale_price": 10000,
                    "orig_price": 15000,
                    "shipping_label": "로켓배송",
                    "deeplink": "https://link.coupang.com/a/abc1",
                }],
                "inline_kb": [[{"text": "사기", "url": "https://link.coupang.com/a/abc1"}]],
            },
            {
                "message_id": 911,
                "posted_at": datetime.now(push_deals.KST).isoformat(),
                "items": [{
                    "source": "ohmyget",
                    "source_url": "https://www.coupang.com/vp/products/555666?itemId=777&vendorItemId=888",
                    "product_id": "555666",
                    "option_key": "pid:555666:vid:888",
                    "sale_price": 20000,
                    "orig_price": 30000,
                    "shipping_label": "로켓배송",
                    "deeplink": "https://link.coupang.com/a/abc2",
                }],
                "inline_kb": [[{"text": "사기", "url": "https://link.coupang.com/a/abc2"}]],
            },
        ]
        synced_updates = []
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "ENABLE_CROSS_SOURCE_LIVE_PRICE_CHECK": "1"}), \
             patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
             patch.object(push_deals, "fetch_active_posted_messages", return_value=posts), \
             patch.object(push_deals, "_is_source_post_closed", return_value=False), \
             patch.object(push_deals, "_is_source_blocked_this_run", return_value=False), \
             patch.object(push_deals, "_fetch_dealbago_live_price", side_effect=[12000, -1]) as db_mock, \
             patch.object(push_deals, "edit_telegram_reply_markup", return_value=True) as kb_mock, \
             patch.object(push_deals, "edit_telegram_caption", return_value=True), \
             patch.object(push_deals, "update_posted_message", side_effect=lambda mid, **kw: (synced_updates.append((mid, kw)) or True)):
            push_deals.check_and_mark_closed_posts()
        self.assertEqual(db_mock.call_count, 2)
        self.assertEqual(kb_mock.call_count, 1)
        self.assertEqual(synced_updates[0][0], 910)
        self.assertFalse(synced_updates[0][1]["all_closed"])
        self.assertTrue(synced_updates[0][1]["items"][0]["price_mismatch"])
        self.assertEqual(synced_updates[0][1]["items"][0]["quoted_price"], 12000)
        self.assertEqual(synced_updates[1][0], 911)
        self.assertTrue(synced_updates[1][1]["all_closed"])
        self.assertTrue(synced_updates[1][1]["items"][0]["closed"])

        # 4) 한국 PC 07:00~07:39 골드박스 선점 윈도우 판정
        self.assertTrue(push_deals._should_run_kr_goldbox_early(datetime(2026, 12, 26, 7, 2, tzinfo=push_deals.KST)))
        self.assertFalse(push_deals._should_run_kr_goldbox_early(datetime(2026, 12, 26, 6, 55, tzinfo=push_deals.KST)))
        self.assertFalse(push_deals._should_run_kr_goldbox_early(datetime(2026, 12, 26, 7, 45, tzinfo=push_deals.KST)))

        # 5) ohmyget lowchart_missing -> market_baseline_lookup + API 확인 구제 / 가짜 할인 차단
        om_row = {
            "id": "ohmyget_eomisae-777",
            "title": "카시오 빈티지 시계 A168WA",
            "listed_price": 32000,
            "raw_coupang_url": "https://www.coupang.com/vp/products/8156868759?itemId=23240396420&vendorItemId=90272828566",
        }
        empty_html = b"<html><body>empty</body></html>"
        import requests as _req

        def _fetch_404_lc(u):
            if "lowchart.com" in str(u):
                raise _req.HTTPError(response=SimpleNamespace(status_code=404))
            return empty_html

        om_ok = dd.parse_ohmyget_candidate(
            om_row,
            _fetch_404_lc,
            push_deals.clean_coupang_url,
            market_baseline_lookup=lambda *_a: {"comparison_price": 45000, "comparison_label": "에누리 시세"},
            live_price_search=lambda kw, limit=10: {
                "rCode": "0",
                "data": {"productData": [{
                    "productId": 8156868759, "productName": "카시오 빈티지 시계 A168WA",
                    "productPrice": 32000, "isFreeShipping": True, "isRocket": True,
                    "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=8156868759&itemId=23240396420&vendorItemId=90272828566",
                }]},
            },
        )
        self.assertEqual(om_ok.get("source"), "ohmyget")
        self.assertEqual(om_ok.get("comparison_label"), "에누리 시세")
        self.assertEqual(om_ok.get("live_price_source"), "coupang_api")
        om_fake = dd.parse_ohmyget_candidate(
            om_row,
            _fetch_404_lc,
            push_deals.clean_coupang_url,
            market_baseline_lookup=lambda *_a: {"is_fake_discount": True},
            live_price_search=lambda *_a, **_k: self.fail("should not call API for fake discount"),
        )
        self.assertEqual(om_fake.get("skip_reason"), "low_discount")

        # 6) it_market.verify: 자체 DB 7일+ 이력이 있고 딜바고/로우차트 stale 시 API 확인 구제, 신선한 가격 충돌은 즉시 차단
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "it_rescue.db"))
            now_it = datetime(2026, 12, 25, 18, 0, tzinfo=push_deals.KST)
            for d_ago in range(1, 10):
                db.record_observation(
                    option_key="pid:99001:vid:88001",
                    product_id="99001",
                    total_price=100000 if d_ago > 1 else 79000,
                    sale_price=100000 if d_ago > 1 else 79000,
                    shipping_type="wow_free",
                    category="it",
                    source="direct_tracker",
                    now=now_it - timedelta(days=d_ago),
                )
            proof_ok, reason_ok = it_market.verify(
                db, "pid:99001:vid:88001", "77001", "wow_free", 78000, now_it,
                lambda _u: b"<html></html>",
                require_quote=True,
                title="로지텍 무선 마우스",
                live_price_search=lambda kw, limit=10: {
                    "rCode": "0",
                    "data": {"productData": [{
                        "productId": 99001, "productName": "로지텍 무선 마우스",
                        "productPrice": 78000, "isFreeShipping": True, "isRocket": True,
                        "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=99001&itemId=77001&vendorItemId=88001",
                    }]},
                },
            )
            self.assertEqual(reason_ok, "")
            self.assertEqual(proof_ok["base"], 100000)

            fresh_day = (now_it - timedelta(days=0)).date()
            with patch.object(it_market, "external_snapshot", return_value=([(fresh_day, 95000)], 95000)):
                _, reason_conflict = it_market.verify(
                    db, "pid:99001:vid:88001", "77001", "wow_free", 78000, now_it,
                    lambda _u: b"<html></html>",
                    require_quote=True,
                    title="로지텍 무선 마우스",
                    live_price_search=lambda *_a, **_k: self.fail("should not rescue fresh Dealbago price conflict"),
                )
            self.assertEqual(reason_conflict, "it_quote")

        # 6b) it_market.verify: 신규 IT(local_base=0)도 딜바고 stale 이력·로우차트(<=7일) 시 API 확인 구제, 기준 미달/신선 충돌은 0회 호출
        now_it2 = datetime(2026, 12, 28, 13, 0, tzinfo=push_deals.KST)
        stale_hist = [((now_it2 - timedelta(days=d)).date(), 100000) for d in range(3, 11)]
        ok_api_res = {
            "rCode": "0",
            "data": {"productData": [{
                "productId": 99102, "productName": "키크론 기계식 키보드",
                "productPrice": 78000, "isFreeShipping": True, "isRocket": True,
                "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=99102&itemId=77102&vendorItemId=88102",
            }]},
        }
        with patch.object(it_market, "external_snapshot", return_value=(stale_hist, 100000)), \
             patch.object(it_market, "lowchart_snapshot", return_value=(None, 0)):
            proof_new, reason_new = it_market.verify(
                None, "pid:99102:vid:88102", "77102", "wow_free", 78000, now_it2,
                lambda _u: b"<html></html>",
                require_quote=True,
                title="키크론 기계식 키보드",
                live_price_search=lambda kw, limit=10: ok_api_res,
            )
            self.assertEqual(reason_new, "")
            self.assertEqual(proof_new["base"], 100000)

            # 할인율 미달(95,000원 vs 100,000원)이면 Search API 호출 없이 it_rate 차단
            _, reason_pre = it_market.verify(
                None, "pid:99102:vid:88102", "77102", "wow_free", 95000, now_it2,
                lambda _u: b"<html></html>",
                require_quote=True,
                title="키크론 기계식 키보드",
                live_price_search=lambda *_a, **_k: self.fail("should not call API when discount fails pre-check"),
            )
            self.assertEqual(reason_pre, "it_rate")

        stale_lc = {
            "source": "lowchart", "mean": 100000, "lowest": 78000, "highest": 110000,
            "days": 21, "fresh_quote": False, "observed_date": (now_it2 - timedelta(days=3)).date().isoformat(),
        }
        with patch.object(it_market, "external_snapshot", side_effect=RuntimeError("db down")), \
             patch.object(it_market, "lowchart_snapshot", return_value=(stale_lc, 78000)):
            proof_lc, reason_lc = it_market.verify(
                None, "pid:99102:vid:88102", "77102", "wow_free", 78000, now_it2,
                lambda _u: b"<html></html>",
                require_quote=True,
                title="키크론 기계식 키보드",
                live_price_search=lambda kw, limit=10: ok_api_res,
            )
            self.assertEqual(reason_lc, "")
            self.assertEqual(proof_lc["source"], "lowchart")

        fresh_lc = dict(stale_lc, fresh_quote=True)
        with patch.object(it_market, "external_snapshot", side_effect=RuntimeError("db down")), \
             patch.object(it_market, "lowchart_snapshot", return_value=(fresh_lc, 95000)):
            _, reason_lc_conf = it_market.verify(
                None, "pid:99102:vid:88102", "77102", "wow_free", 78000, now_it2,
                lambda _u: b"<html></html>",
                require_quote=True,
                title="키크론 기계식 키보드",
                live_price_search=lambda *_a, **_k: self.fail("should not rescue fresh Lowchart conflict"),
            )
            self.assertEqual(reason_lc_conf, "it_quote")

        # 6c) 골드박스 여행·숙박·티켓 제외 (차트 조회 낭비 방지)
        with tempfile.TemporaryDirectory() as td_gb:
            db_gb = ph.PriceHistoryDB(str(Path(td_gb) / "gb_travel.db"))
            looked_up = []
            funnel_gb = {}
            rows_gb = [
                {"productId": 10000011381181, "productName": "★S20스테이 (콘도형)", "productPrice": 272300,
                 "isRocket": False, "isFreeShipping": True, "categoryName": "여행",
                 "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=10000011381181&itemId=1&vendorItemId=2"},
                {"productId": 999111222, "productName": "★특가★ 제주투어패스 24시간권", "productPrice": 17900,
                 "isRocket": False, "isFreeShipping": True, "categoryName": "티켓",
                 "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=999111222&itemId=3&vendorItemId=4"},
                {"productId": 7168704316, "productName": "파워에이드 제로 600ml 20개", "productPrice": 15900,
                 "isRocket": True, "isFreeShipping": True, "categoryName": "식품",
                 "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=7168704316&itemId=5&vendorItemId=6"},
            ]
            with patch.object(push_deals.coupang_api, "get_goldbox_products", return_value={"rCode": "0", "data": rows_gb}), \
                 patch.object(push_deals, "save_seen"):
                push_deals.run_goldbox_autonomous_scan(
                    set(), db_gb, [], funnel_by_source=funnel_gb,
                    now_dt=datetime(2026, 12, 28, 10, 0, tzinfo=push_deals.KST),
                    baseline_lookup=lambda pid, *_a, **_k: (looked_up.append(pid) or {"skip_reason": "no_baseline_yet"}),
                )
            self.assertEqual(looked_up, ["7168704316"])
            self.assertEqual(funnel_gb["goldbox_auto"]["reasons"]["travel_ticket_excluded"], 2)

        # 7) 90일 희소성 배지 기본값 ON 확인
        self.assertTrue(push_deals.ENABLE_RARITY_CAPTION_LINE)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ENABLE_RARITY_CAPTION_LINE", None)
            import flyer_renderer
            cap_def, _ = flyer_renderer.format_flyer_caption_and_buttons([{
                "clean_title": "온종일화롯불 포켓형 핫팩 100g 60개",
                "orig_price": 16980, "sale_price": 13500, "discount_rate": 20,
                "comparison_label": "30일 중앙값", "deeplink": "https://link.coupang.com/a/rDefault",
                "shipping_label": "와우 무료배송", "rarity_label": "최근 30일 중 단 2번만 나온 가격",
            }])
            self.assertIn("단 2번만 나온 가격", cap_def)

    def test_coupang_pl_brands_category_expansions_city_rss_and_eomisae(self):
        from types import SimpleNamespace
        import deal_discovery as dd

        # 1) coupangPL 1004(줌)·1006(곰곰) 포함, 1007(산업기계 오분류) 제외
        self.assertIn(1004, push_deals.COUPANG_PL_CLEAN_BRAND_IDS)
        self.assertIn(1006, push_deals.COUPANG_PL_CLEAN_BRAND_IDS)
        self.assertNotIn(1007, push_deals.COUPANG_PL_CLEAN_BRAND_IDS)

        # 2) 딜바고 커뮤니티 /baby, /car 추가 확인
        self.assertIn("/baby", dd.DEALBAGO_COMM_CATEGORY_PATHS)
        self.assertIn("/car", dd.DEALBAGO_COMM_CATEGORY_PATHS)

        # 3) 씨티 공식 RSS 파싱(24시간 초과 제외) + RSS 실패 시 HTML 폴백
        now_dt = datetime(2026, 12, 25, 21, 0, tzinfo=push_deals.KST)
        rss_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<rss version="2.0"><channel>'
            '<item><title>[쿠팡] 오뚜기 가뿐한끼 카레 4개 (3,800원)</title>'
            '<link>https://www.city.kr/ln/43701247</link>'
            '<pubDate>Fri, 25 Dec 2026 19:30:00 +0900</pubDate></item>'
            '<item><title>[쿠팡이츠] 할인쿠폰</title>'
            '<link>https://www.city.kr/ln/43701248</link>'
            '<pubDate>Fri, 25 Dec 2026 19:40:00 +0900</pubDate></item>'
            '<item><title>[쿠팡] 오래된 딜 (9,900원)</title>'
            '<link>https://www.city.kr/ln/43700001</link>'
            '<pubDate>Wed, 23 Dec 2026 10:00:00 +0900</pubDate></item>'
            '</channel></rss>'
        )
        rss_items = push_deals._parse_city_rss_items(rss_xml, now_dt=now_dt)
        self.assertEqual([it["id"] for it in rss_items], ["city_43701247"])

        html_fb = '<table><tbody><tr><td>1</td><td></td><td></td><td>식품</td><td><a href="/ln/43709999">[쿠팡와우] 햇반 12개 (10,900원)</a></td><td>20:10</td></tr></tbody></table>'
        with patch.object(push_deals, "_is_source_blocked_this_run", return_value=False), \
             patch.object(push_deals, "_http_get", side_effect=[
                 SimpleNamespace(status_code=503, text=""),
                 SimpleNamespace(status_code=200, text=html_fb),
             ]):
            fb_items = push_deals.collect_city_deals()
        self.assertEqual([it["id"] for it in fb_items], ["city_43709999"])

        # 4) 어미새 목록·상세(링크프라이스 제거, 이미지 정규화, 추천+샀어요 합산, 레벨제한, 종료 감지)
        eo_today = datetime.now(push_deals.KST).strftime("%y.%m.%d")
        eo_list_html = (
            '<div>'
            f'<div class="card_el n_ntc clear">국내, {eo_today} <a class="pjax" href="/os/217601797">쿠팡 웨이브셉터 5.4</a> <a class="pjax hx" href="/os/217601797">Read More</a></div>'
            f'<div class="card_el n_ntc clear">국내, {eo_today} <a class="pjax" href="/os/217601798">45분 뒤 전체 공개로 전환 (미달 조건 : 레벨)</a></div>'
            f'<div class="card_el n_ntc clear">광고 26.12.01 <a class="pjax" href="/os/213890217">쿠팡 list_ad_link</a></div>'
            '</div>'
        )
        eo_detail_html = (
            '<html><head><meta property="og:title" content="쿠팡 웨이브셉터 5.4 - 패션정보 - 어미새"></head>'
            '<body><article>'
            '<table><tr><td class="extra_url"><a class="dis_func_link" href="https://click.linkprice.com/click.php?m=coupang&amp;a=A100569737&amp;tu=https%3A%2F%2Fwww.coupang.com%2Fvp%2Fproducts%2F8156868759%3FitemId%3D23240396420%26vendorItemId%3D90272828566">https://www.coupang.com</a></td></tr></table>'
            '<div class="xe_content"><img src="//img.eomisae.co.kr/files/attach/sample.jpg">웨이브셉터 54,000원 무료배송</div>'
            '<div>추천 4 샀어요 3</div>'
            '<ul class="fdb_lst_ul"><li id="comment_1"><div class="xe_content">가격 좋네요</div></li></ul>'
            '</article></body></html>'
        )
        eo_gated_html = '<html><body><h3>45분 뒤 전체 공개로 전환 (미달 조건 : 레벨)</h3></body></html>'
        eo_closed_html = '<html><head><meta property="og:title" content="[종료] 쿠팡 웨이브셉터 5.4 - 패션정보 - 어미새"></head><body><h2>국내 [종료] 쿠팡 웨이브셉터 5.4</h2></body></html>'
        with patch.object(push_deals, "_is_source_blocked_this_run", return_value=False), \
             patch.object(push_deals, "_http_get", side_effect=[
                 SimpleNamespace(status_code=200, text=eo_list_html),
                 SimpleNamespace(status_code=200, text="<html></html>"),
                 SimpleNamespace(status_code=200, text=eo_detail_html),
                 SimpleNamespace(status_code=200, text=eo_gated_html),
                 SimpleNamespace(status_code=200, text=eo_closed_html),
             ]):
            eo_rows = push_deals.collect_eomisae_deals()
            self.assertEqual([r["id"] for r in eo_rows], ["eomisae_217601797"])
            eo_det = push_deals.parse_eomisae_detail("https://eomisae.co.kr/os/217601797")
            self.assertEqual(eo_det["extracted_title"], "쿠팡 웨이브셉터 5.4")
            self.assertEqual(
                eo_det["coupang_url"],
                "https://www.coupang.com/vp/products/8156868759?itemId=23240396420&vendorItemId=90272828566",
            )
            self.assertNotIn("linkprice", eo_det["coupang_url"].lower())
            self.assertEqual(eo_det["img_url"], "https://img.eomisae.co.kr/files/attach/sample.jpg")
            self.assertEqual(eo_det["votes"], 7)
            self.assertEqual(eo_det["comments"], 1)
            eo_gated = push_deals.parse_eomisae_detail("https://eomisae.co.kr/os/217601798")
            self.assertTrue(eo_gated.get("transient_error"))
            self.assertEqual(eo_gated.get("error_reason"), "level_gated")
            self.assertTrue(push_deals._is_source_post_closed("eomisae", "https://eomisae.co.kr/os/217601797"))

    def test_http_cache_dedup_bypass_error_noncache_and_prune(self):
        import io
        import requests
        from requests.adapters import BaseAdapter

        class _CountingAdapter(BaseAdapter):
            def __init__(self):
                super().__init__()
                self.calls = []
                self.status_map = {}

            def send(self, request, **kwargs):
                self.calls.append(request.url)
                status = self.status_map.get(request.url, 200)
                from urllib3.response import HTTPResponse
                resp = requests.Response()
                resp.status_code = status
                resp.url = request.url
                resp.request = request
                resp.headers["Content-Type"] = "text/html; charset=utf-8"
                body_b = f"ok-{len(self.calls)}".encode("utf-8")
                resp._content = body_b
                resp._content_consumed = True
                resp.raw = HTTPResponse(body=io.BytesIO(body_b), preload_content=False, status=status, headers=dict(resp.headers))
                return resp

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as td:
            cache_file = str(Path(td) / "http_cache.sqlite")
            sess = push_deals._create_http_session(cache_path=cache_file, enabled=True, expire_after=180)
            self.assertIsNotNone(push_deals._requests_cache)
            self.assertIsInstance(sess, push_deals._requests_cache.CachedSession)
            adapter = _CountingAdapter()
            adapter.status_map["https://dealbago.com/err403"] = 403
            adapter.status_map["https://dealbago.com/err429"] = 429
            sess.mount("https://", adapter)

            try:
                with patch.object(push_deals, "_HTTP_SESSION", sess), \
                     patch.dict(push_deals._HTTP_CACHE_STATS, {"hits": 0, "misses": 0}):
                    # 1) 동일 URL 2회 조회 시 2번째는 캐시 재사용(실제 요청 1회)
                    r1 = push_deals._http_get("https://dealbago.com/coupang/123")
                    r2 = push_deals._http_get("https://dealbago.com/coupang/123")
                    self.assertFalse(getattr(r1, "from_cache", False))
                    self.assertTrue(getattr(r2, "from_cache", False))
                    self.assertEqual(adapter.calls.count("https://dealbago.com/coupang/123"), 1)
                    self.assertEqual(push_deals._HTTP_CACHE_STATS["hits"], 1)

                    # 2) bypass_cache=True(또는 _http_get_fresh)는 무조건 서버 재조회
                    r3 = push_deals._http_get_fresh("https://dealbago.com/coupang/123")
                    self.assertFalse(getattr(r3, "from_cache", False))
                    self.assertEqual(adapter.calls.count("https://dealbago.com/coupang/123"), 2)

                    # 3) 403·429 응답은 캐시하지 않음
                    for err_url in ("https://dealbago.com/err403", "https://dealbago.com/err429"):
                        push_deals._http_get(err_url)
                        push_deals._http_get(err_url)
                        self.assertEqual(adapter.calls.count(err_url), 2)

                    # 4) 텔레그램·쿠팡 API·제휴 링크·Worker 도메인은 캐시 제외
                    for excl_url in (
                        "https://api.telegram.org/botTEST/getMe",
                        "https://api-gateway.coupang.com/v2/test",
                        "https://link.coupang.com/a/abc123",
                        "https://hotpang-click.produckyou.workers.dev/api/channel/status",
                    ):
                        push_deals._http_get(excl_url)
                        push_deals._http_get(excl_url)
                        self.assertEqual(adapter.calls.count(excl_url), 2, excl_url)

                    # 5) 정리 함수 오류 없이 동작
                    push_deals._prune_http_cache(max_age_hours=24)
            finally:
                sess.close()

    def test_food_category_expansion_and_headline_basis_consistency(self):
        import flyer_renderer as fr

        # 1) 콩물·유정란·골드파인 등 식품 오분류 방지
        for food_title in (
            "맑은물에 특등급 국산콩 콩물, 500ml",
            "조인 동물복지 백색 유정란",
            "델몬트 골드파인, 545g",
        ):
            self.assertEqual(ph.classify_deal_category(food_title), "food", food_title)

        # 2) 실측 시세가 있는 모든 제목 템플릿에 비교 기준 포함, 정가 전용은 제목 % 생략
        batch_cap, _ = fr.format_flyer_caption_and_buttons([
            {
                "clean_title": "일본산 코카콜라 제로 350ml 24개",
                "orig_price": 25821, "sale_price": 14950, "discount_rate": 42,
                "comparison_label": "3주 평균", "observed_days": 21, "shipping_label": "로켓 무료배송",
                "deeplink": "https://link.coupang.com/a/c1", "source": "arca",
            },
            {
                "clean_title": "롯데 파이노미 초콜릿파이 73g 10개",
                "orig_price": 22630, "sale_price": 14930, "discount_rate": 34,
                "comparison_label": "", "shipping_label": "로켓 무료배송",
                "deeplink": "https://link.coupang.com/a/c2", "source": "arca",
            },
        ])
        self.assertIn("3주 평균보다 42% 저렴", batch_cap.splitlines()[0])

        bait_cap, _ = fr.format_flyer_caption_and_buttons([{
            "clean_title": "오뚜기 가뿐한끼 카레 130g 4개",
            "orig_price": 6553, "sale_price": 3800, "discount_rate": 42,
            "comparison_label": "3주 평균", "observed_days": 21, "shipping_label": "무료배송",
            "deeplink": "https://link.coupang.com/a/c3", "source": "city",
        }])
        self.assertIn("3주 평균", bait_cap.splitlines()[0])
        self.assertIn("42%", bait_cap.splitlines()[0])

        half_cap, _ = fr.format_flyer_caption_and_buttons([{
            "clean_title": "연세우유 900ml 2개",
            "orig_price": 4800, "sale_price": 2200, "discount_rate": 54,
            "comparison_label": "30일 평균", "observed_days": 30, "shipping_label": "무료배송",
            "deeplink": "https://link.coupang.com/a/c4", "source": "arca",
        }])
        self.assertIn("30일 평균보다 54% 저렴", half_cap.splitlines()[0])

        raw_list_cap, _ = fr.format_flyer_caption_and_buttons([{
            "clean_title": "오리온 포카칩 오리지널 66g 5개",
            "orig_price": 10350, "sale_price": 4890, "discount_rate": 52,
            "comparison_label": "", "shipping_label": "와우 무료배송",
            "deeplink": "https://link.coupang.com/a/c5", "source": "arca",
        }])
        self.assertNotIn("%", raw_list_cap.splitlines()[0])

    def test_volume_bottleneck_fixes_dealbago_goldbox_ppomppu_eomisae(self):
        import deal_discovery as dd

        now_dt = datetime(2026, 12, 27, 15, 0, tzinfo=push_deals.KST)

        # 1) dealbago stale_quote는 strict_automated=True 유지한 채 live_price_search로 구제
        db_html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"Product","name":"테스트 식품","offers":{"price":10000,"priceCurrency":"KRW","availability":"https://schema.org/InStock"}}'
            '</script></head><body>'
            '<h1>테스트 식품</h1>'
            '<a href="https://link.coupang.com/re/AFFSDP?pageKey=55555&amp;itemId=66666&amp;vendorItemId=77777">구매</a>'
            '</body></html>'
        )
        baseline_ok = {
            "coupang_url": "https://www.coupang.com/vp/products/55555?itemId=66666&vendorItemId=77777",
            "extracted_title": "테스트 오뚜기 식품 1kg",
            "extracted_price": 10000,
            "comparison_price": 15000,
            "observed_min": 9800,
            "review_count": 200,
            "rating_value": 4.7,
        }
        seen_strict = []

        def fake_fb(pid, iid, vid, price, fetch, now, **kw):
            seen_strict.append((bool(kw.get("strict_automated")), bool(kw.get("api_verified_price"))))
            if kw.get("api_verified_price"):
                return dict(baseline_ok)
            return {"skip_reason": "stale_quote"}

        with patch.object(dd, "_chart_detail_with_fallback", side_effect=fake_fb), \
             patch.object(dd, "verify_live_offer_via_search", return_value={"ok": True, "shipping": "와우 무료배송"}):
            rescued = dd.parse_candidate(
                dd.DEALBAGO + "/coupang/55555",
                lambda _u: db_html,
                lambda u: (u, "55555"),
                now=now_dt,
                live_price_search=lambda kw, limit=10: {},
                pre_search_filter=lambda _d: True,
            )
        self.assertTrue(rescued.get("coupang_url"))
        self.assertEqual(rescued.get("live_price_source"), "coupang_api")
        self.assertEqual(seen_strict, [(True, False), (True, True)])

        # 2) goldbox_auto near_low_pct=108: 30일 최저가의 106%는 통과, 110%는 차단, 저리뷰는 차단
        self.assertEqual(push_deals.GOLDBOX_NEAR_LOW_PCT, 108)
        self.assertEqual(push_deals.DEALBAGO_MIN_DISCOUNT_RATE, 20)
        with tempfile.TemporaryDirectory() as tmp:
            db = ph.PriceHistoryDB(os.path.join(tmp, "gb.db"))
            base_row = lambda pid, price: {
                "productId": pid,
                "productName": f"오뚜기 진라면 매운맛 20봉 {pid}",
                "productPrice": price,
                "productUrl": f"https://link.coupang.com/re/AFFSDP?pageKey={pid}&itemId={pid}1&vendorItemId={pid}2",
                "isRocket": True,
                "isFreeShipping": True,
                "categoryName": "식품",
            }
            chart_fn = lambda pid, iid, vid, price, fetch, now=None: {
                "coupang_url": f"https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={vid}",
                "extracted_title": f"오뚜기 진라면 매운맛 20봉 {pid}",
                "comparison_price": 16000,
                "observed_min": 10000,
                "observed_days": 21,
                "review_count": 200,
                "rating_value": 4.7,
                "baseline_source": "lowchart",
                "comparison_label": "3주 평균",
            }
            q_pass = []
            with patch.object(push_deals.coupang_api, "get_goldbox_products", return_value={"data": [base_row("90001", 10600), base_row("90002", 11000), base_row("90003", 11300)]}), \
                 patch.object(push_deals, "_enqueue_verified_direct_drop", return_value=True) as m_enq, \
                 patch.object(push_deals, "_shorten_official_coupang_link", return_value="https://link.coupang.com/a/gb"), \
                 patch.object(push_deals.enuri_market, "query_enuri_market", return_value={}):
                res_gb = push_deals.run_goldbox_autonomous_scan(
                    set(), db, q_pass, now_dt=now_dt, baseline_lookup=chart_fn,
                )
            # 90001(10,600원 <= 108%), 90002(11,000원, 식품 31%↓ <= 112%) 통과; 90003(11,300원 > 112%)는 큐레이션 통과(무할인율 표기)
            self.assertGreaterEqual(res_gb["passed"], 2)
            self.assertEqual(m_enq.call_args_list[0].args[0]["product_id"], "90001")
            self.assertEqual(m_enq.call_args_list[1].args[0]["product_id"], "90002")

        # 3) eomisae 반응 완화, ppomppu 무근거 0추천 차단 유지(시세 검증 시 bypass 허용)
        self.assertTrue(push_deals._has_verified_reaction({"votes": 1, "comments": 2, "downvotes": 0}, "eomisae", "t", ""))
        self.assertFalse(push_deals._has_verified_reaction({"votes": 0, "comments": 12, "downvotes": 0}, "ppomppu", "t", ""))
        self.assertTrue(push_deals._has_verified_reaction({"votes": 3, "comments": 2, "downvotes": 0}, "ppomppu", "t", ""))
        # 일반 커뮤니티 비추·함정 0 + 추천 단독 통과 허용, 이토랜드(포인트작 고정 추천)는 제외
        for s_low in ("arca", "eomisae"):
            self.assertTrue(push_deals._has_verified_reaction({"votes": 4, "comments": 0, "downvotes": 0, "trap_hits": 0}, s_low, "t", ""), s_low)
            self.assertFalse(push_deals._has_verified_reaction({"votes": 3, "comments": 0, "downvotes": 0, "trap_hits": 0}, s_low, "t", ""), s_low)
        for s_std in ("ppomppu", "ruliweb", "coolenjoy", "clien", "dogdrip", "dealbada"):
            self.assertTrue(push_deals._has_verified_reaction({"votes": 5, "comments": 0, "downvotes": 0, "trap_hits": 0}, s_std, "t", ""), s_std)
            self.assertFalse(push_deals._has_verified_reaction({"votes": 4, "comments": 0, "downvotes": 0, "trap_hits": 0}, s_std, "t", ""), s_std)
        self.assertFalse(push_deals._has_verified_reaction({"votes": 10, "comments": 0, "downvotes": 1, "trap_hits": 0}, "arca", "t", ""))
        self.assertFalse(push_deals._has_verified_reaction({"votes": 10, "comments": 0, "downvotes": 0, "trap_hits": 1}, "ppomppu", "t", ""))
        self.assertFalse(push_deals._has_verified_reaction({"votes": 13, "comments": 0, "downvotes": 0, "trap_hits": 0}, "etoland", "t", ""))
        self.assertTrue(push_deals._has_market_verified_community_bypass(
            {"votes": 0, "comments": 2, "downvotes": 0},
            "무명 생필품 정리함",
            category="living",
            obs_ship_type="wow_free",
            option_key="pid:111:vid:333",
            is_ambig=False,
            has_real_market_baseline=True,
        ))

        # 4) eomisae 차트 시세 보강 + 실측 검증 바이패스(리뷰 150/4.4)
        ev_deal = {"comparison_price": 0}
        with patch.object(push_deals, "_lookup_and_attach_chart_baseline") as m_lk:
            push_deals._enrich_community_lowchart_comparison(
                ev_deal, "eomisae", {"final_price": 10000, "orig_price": 0},
                "https://www.coupang.com/vp/products/111?itemId=222&vendorItemId=333", "", None,
            )
        m_lk.assert_called_once()
        self.assertTrue(push_deals._has_market_verified_community_bypass(
            {"votes": 0, "comments": 0, "downvotes": 0, "review_count": 150, "rating_value": 4.4},
            "무명 생필품 정리함",
            category="living",
            obs_ship_type="wow_free",
            option_key="pid:111:vid:333",
            is_ambig=False,
            has_real_market_baseline=True,
        ))

    def test_ocr_fingerprint_strips_query_and_price_issue_no_concat(self):
        fp1 = push_deals._build_price_evidence_fingerprint(
            "테스트 상품", "본문", ["https://ac.arca.live/img/1.png?expires=100&key=aaa"]
        )
        fp2 = push_deals._build_price_evidence_fingerprint(
            "테스트 상품", "본문", ["https://ac.arca.live/img/1.png?expires=999&key=bbb"]
        )
        self.assertEqual(fp1, fp2)

        # 한 줄에 두 가격("44% 15,100원 27,000원")이 붙어도 거대 숫자로 이어 붙이지 않음
        issue_ok = push_deals._community_price_issue(
            "ppomppu", "상품 15,100원", {"extracted_price": 15100}, 15100,
            {"final_price": 15100, "discount_rate": 44, "orig_price": 27000}, "44% 15,100원 27,000원",
        )
        self.assertEqual(issue_ok, "")
        # 실제 3배 이상 불일치(44% 51,000원 vs 15,100원)는 계속 차단
        issue_bad = push_deals._community_price_issue(
            "ppomppu", "상품 15,100원", {"extracted_price": 15100}, 15100,
            {"final_price": 15100, "discount_rate": 44, "orig_price": 27000}, "44% 51,000원",
        )
        self.assertEqual(issue_bad, "image_mismatch")


if __name__ == "__main__":
    unittest.main()
