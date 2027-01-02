import email.utils
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

import deal_discovery
import enuri_market
import ops_snapshot
import push_deals
import toss_sharelink
from price_history import PriceHistoryDB

KST = timezone(timedelta(hours=9))


class TestResilienceFailover(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.db_path = str(self.tmp_dir / "price_history.db")
        self.db = PriceHistoryDB(self.db_path)
        self._prev_blocked = set(push_deals._RUN_BLOCKED_SOURCES)
        self._prev_run_demand = push_deals._RUN_DEMAND
        push_deals._RUN_BLOCKED_SOURCES.clear()
        push_deals._RUN_DEMAND = None
        enuri_market.reset_run_state()
        toss_sharelink.reset_run_state()

    def tearDown(self):
        push_deals._RUN_BLOCKED_SOURCES.clear()
        push_deals._RUN_BLOCKED_SOURCES.update(self._prev_blocked)
        push_deals._RUN_DEMAND = self._prev_run_demand
        self._tmp.cleanup()

    def test_heartbeat_unconditional_in_run_deals_and_update_pc_heartbeat_retired(self):
        self.assertFalse(hasattr(push_deals, "update_pc_heartbeat"))
        with patch.object(push_deals, "_run_deals_inner") as m_inner, \
             patch.object(push_deals, "send_runner_heartbeat", return_value=True) as m_hb, \
             patch.object(toss_sharelink, "get_last_api_error", return_value="ACCESS_DENIED"), \
             patch.object(enuri_market, "get_run_health", return_value={"calls": 2, "blocked": 1}):
            def _fake_inner(local_kr_only, failover_state=None, _hb_state=None):
                self.assertTrue(local_kr_only)
                _hb_state["exit_stage"] = "complete"
                _hb_state["queue_waiting"] = 3
                _hb_state["sources"] = {"dealbago": {"found": 5, "passed": 1, "blocked": 0}}
                _hb_state["toss_sent_today"] = 4
                _hb_state["toss_night_sent"] = 1
                return []

            m_inner.side_effect = _fake_inner
            push_deals._run_deals(True)

        m_hb.assert_called_once()
        payload = m_hb.call_args[0][0]
        self.assertEqual(payload["runner"], "kr")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["exit_stage"], "complete")
        self.assertEqual(payload["queue_waiting"], 3)
        self.assertEqual(payload["sources"]["dealbago"]["passed"], 1)
        self.assertEqual(payload["toss_sent_today"], 4)
        self.assertEqual(payload["toss_night_sent"], 1)
        self.assertEqual(payload["toss_api_error"], "ACCESS_DENIED")
        self.assertEqual(payload["enuri_health"], {"calls": 2, "blocked": 1})

        # Exception path still sends heartbeat with ok=False
        with patch.object(push_deals, "_run_deals_inner", side_effect=RuntimeError("boom")), \
             patch.object(push_deals, "send_runner_heartbeat", return_value=True) as m_hb_err:
            with self.assertRaises(RuntimeError):
                push_deals._run_deals(False)
        self.assertFalse(m_hb_err.call_args[0][0]["ok"])
        self.assertEqual(m_hb_err.call_args[0][0]["runner"], "gha")

    def test_standby_only_stand_down_and_takeover(self):
        # Stand-down when primary KR PC is healthy
        with patch.object(push_deals, "BOT_TOKEN", "tok"), \
             patch.object(push_deals, "sys") as m_sys, \
             patch.object(push_deals, "_configure_local_kr_state_dir"), \
             patch.object(push_deals, "acquire_process_lock", return_value=True), \
             patch.object(push_deals, "fetch_failover_state", return_value={"kr_failover_active": False}), \
             patch.object(push_deals, "load_post_quota", return_value={"toss_sent": 2, "toss_night_sent": 1}), \
             patch.object(push_deals, "load_flyer_queue", return_value=[]), \
             patch.object(push_deals, "send_runner_heartbeat", return_value=True) as m_hb, \
             patch.object(push_deals, "_run_deals") as m_run, \
             patch("history_archive.begin") as m_arch:
            m_sys.argv = ["push_deals.py", "--standby-only"]
            push_deals.main()

        m_hb.assert_called_once()
        self.assertEqual(m_hb.call_args[0][0]["runner"], "kr_standby")
        self.assertEqual(m_hb.call_args[0][0]["exit_stage"], "standby_idle")
        m_run.assert_not_called()
        m_arch.assert_not_called()

        # Takeover when kr_failover_active=True
        fake_failover = {"kr_failover_active": True, "d1_toss_counts": {"today_sent": 3}}
        with patch.object(push_deals, "BOT_TOKEN", "tok"), \
             patch.object(push_deals, "sys") as m_sys, \
             patch.object(push_deals, "_configure_local_kr_state_dir"), \
             patch.object(push_deals, "acquire_process_lock", return_value=True), \
             patch.object(push_deals, "fetch_failover_state", return_value=fake_failover), \
             patch.object(push_deals, "_run_deals", return_value=[]) as m_run, \
             patch("history_archive.begin", return_value=None) as m_arch:
            m_sys.argv = ["push_deals.py", "--standby-only"]
            push_deals.main()

        m_arch.assert_called_once()
        m_run.assert_called_once_with(True, runner_tag="kr_standby", failover_state=fake_failover)

    def test_runner_source_expansion_and_backup_allowlists(self):
        dummy = lambda row: row
        with patch.object(push_deals, "get_price_db", return_value=self.db):
            gha_normal = [s for _, _, s in push_deals._build_runner_sources(False, dummy, kr_failover_active=False)]
            gha_failover = [s for _, _, s in push_deals._build_runner_sources(False, dummy, kr_failover_active=True)]
            kr_sources = [s for _, _, s in push_deals._build_runner_sources(True, dummy)]

        for s in ("hotdealmoeum", "ohmyget_rss"):
            self.assertIn(s, gha_normal)
            self.assertIn(s, gha_failover)
            self.assertIn(s, kr_sources)
        self.assertNotIn("etoland", gha_normal)
        self.assertIn("etoland", gha_failover)
        self.assertNotIn("geniealert", gha_failover)
        self.assertNotIn("fmkorea", gha_failover)

        self.assertEqual(push_deals.SOURCE_MIN_POLL_INTERVAL_MINUTES["hotdealmoeum"], 15)
        self.assertEqual(push_deals.SOURCE_MIN_POLL_INTERVAL_MINUTES["ohmyget_rss"], 30)
        for src in ("hotdealmoeum", "toss_hotdealmoeum", "ohmyget_rss"):
            self.assertIn(src, push_deals.SOURCE_LABEL_MAP)
        self.assertEqual(push_deals._TOSS_CLOSURE_SOURCE_MAP["toss_hotdealmoeum"], "hotdealmoeum")
        self.assertIn("hotdealmoeum", push_deals._PERSISTENT_HTTP_COOLDOWN_SOURCES)
        for host in ("hotdealmoeum.com", "www.hotdealmoeum.com", "bbasak.com", "www.bbasak.com", "city.kr", "www.city.kr"):
            self.assertIn(host, push_deals._TOSS_ALLOWED_HOSTS)
            self.assertIn(host, push_deals._DISCOVERY_ALLOWED_HOSTS)

    def test_toss_cross_runner_dedup_quota_merge_and_allowlist(self):
        quota = {"toss_sent": 1, "toss_night_sent": 0, "last_toss_ts": 100, "toss_slot_counts": {"afternoon": 1}}
        now_ts = int(datetime.now(KST).timestamp())
        failover = {
            "kr_failover_active": True,
            "d1_toss_counts": {
                "today_sent": push_deals.DAILY_MAX_TOSS_DEALS,
                "night_sent": 0,
                "last_ts": now_ts - 60,
                "slot_counts": {"afternoon": 1},
            },
        }
        with patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
             patch.object(toss_sharelink, "is_configured", return_value=True), \
             patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())) as m_hist, \
             patch.object(toss_sharelink, "collect_all_toss_deals", return_value=([], {})) as m_collect, \
             patch.object(toss_sharelink, "create_product_sharelink") as m_link, \
             patch.dict(os.environ, {"TOSS_CLOUD_SAFE_ONLY": "1"}):
            sent = push_deals.run_toss_deal_pipeline(
                set(), quota, price_db=self.db, local_kr_only=True, failover_state=failover
            )

        self.assertEqual(sent, 0)
        m_hist.assert_called_once_with(hours=push_deals.PRODUCT_DEDUP_HOURS)
        self.assertEqual(m_collect.call_args.kwargs["sources_allowlist"], set(toss_sharelink.CLOUD_SAFE_TOSS_SOURCES))
        m_link.assert_not_called()

    def test_toss_sales_tracker_hmac_only_d1_sync_and_daily_report_dedup(self):
        tracker_file = str(self.tmp_dir / "toss_sales_tracker.json")
        now_dt = datetime(2026, 12, 31, 23, 10, tzinfo=KST)
        saved_d1 = []

        already_hash = push_deals._hash_toss_order_id("ORD-ALREADY")
        remote_state = {
            "notified_order_hashes": [already_hash],
            "last_daily_report_date": "2026-12-30",
            "month": "2026-12",
            "month_milestone_step": 1,
        }
        orders = [
            {"orderProductId": "ORD-ALREADY", "productName": "기존 주문", "paymentAmount": 10000},
            {"orderProductId": "ORD-NEW-99", "productName": "신규 주문", "paymentAmount": 20000},
        ]
        with patch.object(push_deals, "TOSS_TRACKER_FILE", tracker_file), \
             patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
             patch.object(push_deals, "TOSS_REPORT_CHANNEL_ID", "-100999"), \
             patch.object(toss_sharelink, "is_configured", return_value=True), \
             patch.object(push_deals, "fetch_toss_sales_state", return_value=remote_state), \
             patch.object(push_deals, "save_toss_sales_state", side_effect=lambda p: saved_d1.append(p) or True), \
             patch.object(toss_sharelink, "fetch_toss_order_products", return_value=orders), \
             patch.object(toss_sharelink, "fetch_toss_performance", return_value={"summary": {"net_payment_amount": 150000}}), \
             patch.object(toss_sharelink, "format_toss_new_orders_message", return_value="new order msg") as m_fmt, \
             patch.object(push_deals, "send_telegram", return_value=True):
            # Seed local plaintext legacy id to verify stripping before D1 POST
            with open(tracker_file, "w", encoding="utf-8") as fh:
                json.dump({"notified_order_product_ids": ["LEGACY-PLAIN-1"]}, fh)
            sent = push_deals.check_and_notify_toss_sales(local_kr_only=True, now=now_dt)

        self.assertEqual(sent, 1)
        notified_orders = m_fmt.call_args[0][0]
        self.assertEqual([o["orderProductId"] for o in notified_orders], ["ORD-NEW-99"])
        self.assertTrue(saved_d1)
        d1_payload = saved_d1[-1]
        self.assertNotIn("notified_order_product_ids", d1_payload)
        self.assertNotIn("daily_summary_sent", d1_payload)
        self.assertNotIn("month_milestone_sent", d1_payload)
        self.assertNotIn("ORD-NEW-99", json.dumps(d1_payload))
        self.assertNotIn("LEGACY-PLAIN-1", json.dumps(d1_payload))
        self.assertIn(push_deals._hash_toss_order_id("ORD-NEW-99"), d1_payload["notified_order_hashes"])
        self.assertIn(push_deals._hash_toss_order_id("LEGACY-PLAIN-1"), d1_payload["notified_order_hashes"])

        # Local legacy string keys stay compatible locally, Worker empty dicts are ignored, and D1 POST omits them
        legacy_tracker = str(self.tmp_dir / "legacy_toss_tracker.json")
        with open(legacy_tracker, "w", encoding="utf-8") as fh:
            json.dump({"daily_summary_sent": "2026-12-30", "month_milestone_sent": "2026-12:1"}, fh)
        with patch.object(push_deals, "TOSS_TRACKER_FILE", legacy_tracker), \
             patch.object(push_deals, "fetch_toss_sales_state", return_value={
                 "daily_summary_sent": {},
                 "month_milestone_sent": {},
                 "last_daily_report_date": "2026-12-30",
                 "month": "2026-12",
                 "month_milestone_step": 2,
             }):
            merged = push_deals._load_merged_toss_sales_tracker()
        self.assertEqual(merged["daily_summary_sent"], "2026-12-30")
        self.assertEqual(merged["month_milestone_sent"], "2026-12:1")
        out_payload = push_deals._build_d1_toss_sales_payload(merged)
        self.assertNotIn("daily_summary_sent", out_payload)
        self.assertNotIn("month_milestone_sent", out_payload)
        self.assertEqual(out_payload["last_daily_report_date"], "2026-12-30")
        self.assertEqual(out_payload["month_milestone_step"], 2)

        empty_local_tracker = str(self.tmp_dir / "empty_toss_tracker.json")
        with patch.object(push_deals, "TOSS_TRACKER_FILE", empty_local_tracker), \
             patch.object(push_deals, "fetch_toss_sales_state", return_value={
                 "daily_summary_sent": {},
                 "month_milestone_sent": {},
             }):
            merged_empty = push_deals._load_merged_toss_sales_tracker()
        self.assertNotIn("daily_summary_sent", merged_empty)
        self.assertNotIn("month_milestone_sent", merged_empty)

        # D1 already records today's daily report -> standby must NOT resend
        remote_done = {"last_daily_report_date": "2026-12-31", "notified_order_hashes": []}
        with patch.object(push_deals, "TOSS_TRACKER_FILE", str(self.tmp_dir / "empty_tracker.json")), \
             patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
             patch.object(toss_sharelink, "is_configured", return_value=True), \
             patch.object(push_deals, "fetch_toss_sales_state", return_value=remote_done), \
             patch.object(push_deals, "send_telegram") as m_tg:
            rep_sent = push_deals.run_toss_daily_report_if_night(local_kr_only=True, now=now_dt)
        self.assertEqual(rep_sent, 0)
        m_tg.assert_not_called()

    def test_ruliweb_html_timeout_rss_fallback_and_clean_200_no_rss(self):
        fresh_pub = email.utils.format_datetime(datetime.now(timezone.utc) - timedelta(minutes=20))
        old_pub = email.utils.format_datetime(datetime.now(timezone.utc) - timedelta(hours=30))
        rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>[쿠팡] 신라면 20개 (5)</title>
            <link>https://bbs.ruliweb.com/market/board/1020/read/99112233</link>
            <pubDate>{fresh_pub}</pubDate>
          </item>
          <item>
            <title>[쿠팡] 종료된 상품</title>
            <link>https://bbs.ruliweb.com/market/board/1020/read/99112234</link>
            <pubDate>{fresh_pub}</pubDate>
          </item>
          <item>
            <title>[쿠팡] 오래된 상품</title>
            <link>https://bbs.ruliweb.com/market/board/1020/read/99112235</link>
            <pubDate>{old_pub}</pubDate>
          </item>
          <item>
            <title>[옥션] 타몰 상품</title>
            <link>https://bbs.ruliweb.com/market/board/1020/read/99112236</link>
            <pubDate>{fresh_pub}</pubDate>
          </item>
        </channel></rss>"""

        called_urls = []

        def _fake_get(url, **_kw):
            called_urls.append(url)
            if url == push_deals.RULIWEB_RSS_URL:
                return MagicMock(status_code=200, text=rss_xml)
            raise requests.exceptions.ConnectTimeout("timeout")

        with patch.object(push_deals.requests, "get", side_effect=_fake_get):
            rows = push_deals.collect_ruliweb_deals(max_pages=2)
        self.assertEqual(called_urls[-1], push_deals.RULIWEB_RSS_URL)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "ruliweb_99112233")
        self.assertEqual(rows[0]["comments"], 5)

        # Clean HTTP 200 HTML with 0 hits must NOT call RSS
        html_urls = []
        with patch.object(
            push_deals.requests,
            "get",
            side_effect=lambda u, **_kw: html_urls.append(u) or MagicMock(status_code=200, text="<html></html>"),
        ):
            empty_rows = push_deals.collect_ruliweb_deals(max_pages=1)
        self.assertEqual(empty_rows, [])
        self.assertNotIn(push_deals.RULIWEB_RSS_URL, html_urls)

    def test_source_health_auto_pause_probe_and_recovery(self):
        base_dt = datetime(2026, 12, 31, 13, 0, tzinfo=KST)
        for i in range(6):
            st = self.db.record_source_poll_result(
                "dealbago", ok=True, status_code=200, empty=True, stale=False, now=base_dt + timedelta(minutes=i)
            )
        self.assertEqual(st["empty_streak"], 6)
        self.db.set_source_cooldown("dealbago", 0, 120, reason="auto_pause_empty_or_stale", now=base_dt)
        cd = self.db.get_source_cooldown("dealbago", now=base_dt + timedelta(minutes=30))
        self.assertIsNotNone(cd)
        # After 2h cooldown expires, next probe succeeds and resets streak
        self.assertIsNone(self.db.get_source_cooldown("dealbago", now=base_dt + timedelta(minutes=125)))
        rec = self.db.record_source_poll_result(
            "dealbago", ok=True, status_code=200, empty=False, stale=False, now=base_dt + timedelta(minutes=125)
        )
        self.assertEqual(rec["empty_streak"], 0)
        self.assertEqual(rec["stale_streak"], 0)

    def test_seen_rows_never_auto_pause_and_explicit_stale_auto_pauses(self):
        # Helper checks for explicit stale/expired signals only (seen ignored)
        self.assertFalse(push_deals._is_row_explicitly_stale_or_expired({"id": "dealbago_1", "title": "신라면 20개", "age_minutes": 90}))
        self.assertFalse(push_deals._is_row_explicitly_stale_or_expired({"id": "dealbago_2", "title": "콜라 24캔", "age_minutes": None}))
        self.assertFalse(push_deals._is_row_explicitly_stale_or_expired({"id": "dealbago_3", "title": "생수 12개", "age_minutes": 48 * 60 - 1}))
        self.assertFalse(push_deals._is_row_explicitly_stale_or_expired({"id": "dealbago_4", "title": "생수 12개", "age_minutes": True}))
        self.assertFalse(push_deals._is_row_explicitly_stale_or_expired({"id": "dealbago_5", "title": "생수 12개", "age_minutes": "bad"}))
        self.assertTrue(push_deals._is_row_explicitly_stale_or_expired({"id": "dealbago_6", "title": "생수 12개", "age_minutes": 48 * 60}))
        self.assertTrue(push_deals._is_row_explicitly_stale_or_expired({"id": "dealbago_7", "title": "[종료] 생수 12개", "age_minutes": 10}))
        self.assertTrue(push_deals._is_row_explicitly_stale_or_expired({"id": "dealbago_8", "title": "생수 12개", "expired": True}))
        self.assertTrue(push_deals._is_row_explicitly_stale_or_expired({"id": "dealbago_9", "title": "생수 12개", "skip_reason": "expired"}))

        def _run_once(rows, seen_ids):
            with patch.object(push_deals, "load_seen", return_value=set(seen_ids)), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 patch.object(push_deals, "published_products", return_value=[]), \
                 patch.object(push_deals, "load_post_quota", return_value={"date": "20261231", "community_sent": 0, "goldbox_sent": 0}), \
                 patch.object(push_deals, "load_flyer_queue", return_value=[]), \
                 patch.object(push_deals, "load_ocr_cache", return_value={}), \
                 patch.object(push_deals, "get_price_db", return_value=self.db), \
                 patch.object(push_deals, "_sync_d1_published_into_price_db"), \
                 patch.object(push_deals, "sync_price_baselines_from_d1"), \
                 patch.object(push_deals, "list_keyword_alerts", return_value=[]), \
                 patch.object(push_deals, "is_quiet_hours", return_value=False), \
                 patch.object(push_deals, "ENABLE_TOSS_DEALS", False), \
                 patch.object(push_deals, "ENABLE_DEALSPOT_FEED", False), \
                 patch.object(push_deals, "dispatch_pending_food_digest_flyers"), \
                 patch.object(push_deals, "check_and_mark_closed_posts"), \
                 patch.object(push_deals, "_report_source_funnel_with_health"), \
                 patch.object(push_deals, "sync_price_baselines_to_d1"), \
                 patch.object(push_deals, "process_deal"), \
                 patch.object(self.db, "get_source_next_allowed", return_value=None), \
                 patch.object(push_deals, "_build_runner_sources", return_value=((lambda: rows, lambda r: r, "dealbago"),)):
                push_deals._run_deals_inner(True, failover_state={"kr_failover_active": False})

        # 7 daytime runs returning only already-seen healthy rows must keep stale_streak=0 and never auto-pause
        seen_healthy = [
            {"id": "dealbago_101", "title": "삼다수 2L 12병", "age_minutes": 95},
            {"id": "dealbago_102", "title": "코카콜라 제로 24캔", "age_minutes": None},
        ]
        for _ in range(7):
            _run_once(seen_healthy, {"dealbago_101", "dealbago_102"})
        ps = self.db.get_source_poll_state("dealbago")
        self.assertEqual(ps["stale_streak"], 0)
        self.assertEqual(ps["empty_streak"], 0)
        self.assertIsNone(self.db.get_source_cooldown("dealbago"))

        # 6 daytime runs returning only explicitly stale/closed rows must increment stale_streak and auto-pause for ~2h
        stale_rows = [
            {"id": "dealbago_201", "title": "오래된 상품", "age_minutes": 48 * 60},
            {"id": "dealbago_202", "title": "[종료] 마감된 상품", "age_minutes": 15},
        ]
        for i in range(5):
            _run_once(stale_rows, {"dealbago_201", "dealbago_202"})
            self.assertEqual(self.db.get_source_poll_state("dealbago")["stale_streak"], i + 1)
            self.assertIsNone(self.db.get_source_cooldown("dealbago"))
        _run_once(stale_rows, {"dealbago_201", "dealbago_202"})
        ps_paused = self.db.get_source_poll_state("dealbago")
        self.assertEqual(ps_paused["stale_streak"], 6)
        cd = self.db.get_source_cooldown("dealbago")
        self.assertIsNotNone(cd)
        self.assertEqual(cd["reason"], "auto_pause_empty_or_stale")

        # After cooldown clears, already-seen healthy rows cleanly reset stale_streak back to 0
        with patch.object(self.db, "get_source_cooldown", return_value=None):
            _run_once(seen_healthy, {"dealbago_101", "dealbago_102"})
        self.assertEqual(self.db.get_source_poll_state("dealbago")["stale_streak"], 0)

    def test_local_baseline_lookup_shipping_unconfirmed_and_oracle_flags(self):
        now_dt = datetime(2026, 12, 31, 12, 0, tzinfo=KST)
        opt_key = "pid:12345678:vid:87654321"
        for d in (1, 2, 3):
            self.db.record_observation(
                option_key=opt_key,
                product_id="12345678",
                total_price=20000,
                sale_price=20000,
                shipping_fee=0,
                orig_price=0,
                shipping_type="wow_free",
                category="food",
                source="goldbox_auto",
                now=now_dt - timedelta(days=d),
            )
        fn = push_deals._local_comparison_baseline_lookup(self.db)
        # 3-day / <10-sample observations must NOT return a local baseline label
        self.assertIsNone(fn("12345678", "11111111", "87654321", 12000, now_dt))
        for d in range(4, 11):
            self.db.record_observation(
                option_key=opt_key,
                product_id="12345678",
                total_price=20000,
                sale_price=20000,
                shipping_fee=0,
                orig_price=0,
                shipping_type="wow_free",
                category="food",
                source="goldbox_auto",
                now=now_dt - timedelta(days=d),
            )
        res = fn("12345678", "11111111", "87654321", 12000, now_dt)
        self.assertIsNotNone(res)
        self.assertEqual(res["comparison_price"], 20000)
        self.assertEqual(res["comparison_label"], "최근 10일 관측 중앙값")
        self.assertEqual(res["observed_days"], 10)
        self.assertEqual(res["sample_count"], 10)
        self.assertEqual(res["baseline_source"], "local_db")
        self.assertTrue(res["shipping_unconfirmed"])
        self.assertEqual(res["extracted_shipping"], "")

        push_deals._RUN_BLOCKED_SOURCES.update({"lowchart", "geniealert", "dealbago"})
        flags = push_deals._oracle_skip_flags(self.db)
        self.assertTrue(flags["skip_lowchart"])
        self.assertTrue(flags["skip_geniealert"])
        self.assertTrue(flags["skip_dealbago"])
        self.assertIsNotNone(flags["local_baseline_lookup"])

        # _verify_it_drop forwards skip_lowchart to it_market.verify
        with patch.object(push_deals.it_market, "verify", return_value=(None, "it_no_market")) as m_it:
            push_deals._verify_it_drop(self.db, opt_key, "11111111", "wow_free", 12000, now_dt, {})
        self.assertTrue(m_it.call_args.kwargs["skip_lowchart"])

    def test_goldbox_auto_cap_20_and_local_db_enuri_fake_discount_rejection(self):
        now_dt = datetime(2026, 12, 31, 12, 0, tzinfo=KST)
        rows = []
        for i in range(25):
            pid = 90000000 + i
            iid = 10000000 + i
            vid = 20000000 + i
            rows.append({
                "productId": pid,
                "productName": f"테스트 생수 2L 12개 #{i}",
                "productPrice": 10000,
                "productUrl": f"https://link.coupang.com/re/AFFSDP?pageKey={pid}&itemId={iid}&vendorItemId={vid}",
                "categoryName": "식품",
                "isRocket": True,
                "isFreeShipping": True,
            })
        fq = []
        with patch.object(push_deals.coupang_api, "get_goldbox_products", return_value={"rCode": "0", "data": rows}), \
             patch.object(deal_discovery, "lookup_api_verified_chart_baseline", return_value={"skip_reason": "no_baseline_yet"}) as m_lk, \
             patch.object(push_deals.enuri_market, "query_enuri_market", return_value={}), \
             patch.object(push_deals, "save_flyer_queue"), \
             patch.object(push_deals, "save_seen"):
            push_deals.run_goldbox_autonomous_scan(set(), self.db, fq, now_dt=now_dt)
        self.assertEqual(m_lk.call_count, 25)

        # local_db fallback rejects enuri fake discount
        opt_key = "pid:90000000:vid:20000000"
        for d in range(1, 11):
            self.db.record_observation(
                option_key=opt_key, product_id="90000000", total_price=20000, sale_price=20000,
                shipping_fee=0, orig_price=0, shipping_type="wow_free", category="food",
                source="goldbox_auto", now=now_dt - timedelta(days=d),
            )
        funnel = {}
        fq2 = []
        with patch.object(push_deals.coupang_api, "get_goldbox_products", return_value={"rCode": "0", "data": [rows[0]]}), \
             patch.object(push_deals, "_evaluate_direct_price_drop", return_value=None), \
             patch.object(deal_discovery, "lookup_api_verified_chart_baseline", return_value={"skip_reason": "no_baseline_yet"}), \
             patch.object(enuri_market, "query_enuri_market", return_value={"is_fake_discount": True, "matched_count": 3}), \
             patch.object(push_deals, "ENABLE_ENURI_MARKET", True), \
             patch.object(push_deals, "save_seen"):
            push_deals.run_goldbox_autonomous_scan(set(), self.db, fq2, now_dt=now_dt, funnel_by_source=funnel)
        self.assertEqual(fq2, [])
        self.assertEqual(funnel["goldbox_auto"]["reasons"]["enuri_fake_discount"], 1)

    def test_coupang_reco_lazy_shortlink_minting_and_day0_cap_4(self):
        now_dt = datetime(2026, 12, 31, 12, 0, tzinfo=KST)
        rows = []
        for i in range(6):
            pid = 81000000 + i
            iid = 11000000 + i
            vid = 21000000 + i
            rows.append({
                "productId": pid,
                "productName": f"해표 간장 840ml 4개 #{i}",
                "productPrice": 9740,
                "productImage": "https://img.coupang.com/test.jpg",
                "productUrl": f"https://link.coupang.com/re/AFFSDPWAC2?pageKey={pid}&itemId={iid}&vendorItemId={vid}",
                "categoryName": "식품",
                "isRocket": True,
                "isFreeShipping": True,
            })
        fq = []
        with patch.object(push_deals.coupang_api, "_request", return_value={"rCode": "0", "data": rows}), \
             patch.object(push_deals.coupang_api, "create_verified_product_link") as m_mint, \
             patch.object(deal_discovery, "lookup_api_verified_chart_baseline", return_value={"skip_reason": "no_baseline_yet"}) as m_lk, \
             patch.object(push_deals, "save_seen"):
            stat = push_deals.run_coupang_reco_observe(set(), self.db, now_dt=now_dt, flyer_queue=fq)
        self.assertEqual(stat["price_ok"], 6)
        self.assertEqual(m_lk.call_count, 4)
        m_mint.assert_not_called()

    def test_it_rate_prefilter_checks_minimums_before_verify(self):
        now_dt = datetime(2026, 12, 31, 12, 0, tzinfo=KST)
        opt_key = "pid:77000001:vid:88000001"
        for d in range(1, 9):
            self.db.record_observation(
                option_key=opt_key, product_id="77000001", total_price=100000, sale_price=100000,
                shipping_fee=0, orig_price=0, shipping_type="wow_free", category="it",
                source="catbest_shadow", now=now_dt - timedelta(days=d),
            )
        # 100k IT item needs >=20% & >=10k off -> 88k (12% off) must be pre-filtered without calling _verify_it_drop
        with patch.object(push_deals, "_verify_it_drop") as m_ver:
            out = push_deals._evaluate_direct_price_drop(
                self.db, opt_key, "wow_free", 88000, "it", now_dt=now_dt, item_id="12345"
            )
        self.assertIsNone(out)
        m_ver.assert_not_called()

    def test_skip_native_closure_and_report_source_funnel_with_health(self):
        post_etoland = {
            "message_id": 101, "chat_id": "@HOTpang911", "_check_protocol": 1,
            "items": [{"source": "toss_etoland", "mall": "toss", "source_url": "https://www.etoland.co.kr/b/hotdeal/view/1"}],
        }
        post_hdm = {
            "message_id": 102, "chat_id": "@HOTpang911", "_check_protocol": 1,
            "items": [{"source": "toss_hotdealmoeum", "mall": "toss", "source_url": "https://hotdealmoeum.com/deal/2"}],
        }
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
             patch.object(push_deals, "fetch_active_posted_messages", return_value=[post_etoland, post_hdm]), \
             patch.object(push_deals, "_is_source_post_closed", return_value=False) as m_closed:
            push_deals.check_and_mark_closed_posts(failover_active=False)
        m_closed.assert_not_called()

        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
             patch.object(push_deals, "fetch_active_posted_messages", return_value=[post_etoland, post_hdm]), \
             patch.object(push_deals, "_is_source_post_closed", return_value=False) as m_closed_fo:
            push_deals.check_and_mark_closed_posts(failover_active=True)
        self.assertEqual(m_closed_fo.call_count, 2)

        with patch.object(push_deals, "is_click_tracker_enabled", return_value=True), \
             patch("click_tracker._get_tracker_config", return_value=("https://tracker.example", "k")), \
             patch.object(push_deals.requests, "post", return_value=MagicMock(status_code=200)) as m_post:
            ok = push_deals._report_source_funnel_with_health(
                {"dealbago": {"found": 1, "new": 1, "price_ok": 1, "passed": 0, "blocked": 0, "reasons": {}}},
                date_str="2026-12-31",
                runner="gha",
                enuri_health={"calls": 5, "blocked": 5},
                source_health={"dealbago": {"empty_streak": 6, "stale_streak": 0}},
            )
        self.assertTrue(ok)
        body = m_post.call_args.kwargs["json"]
        self.assertEqual(body["enuri_health"], {"calls": 5, "blocked": 5})
        self.assertEqual(body["source_health"]["dealbago"]["empty_streak"], 6)

    def test_ops_snapshot_baseline_summary_and_config_files(self):
        now_dt = datetime(2026, 12, 31, 12, 0, tzinfo=KST)
        for d in (1, 2, 3, 4, 5):
            self.db.record_observation(
                option_key="pid:5550001:vid:6660001", product_id="5550001", total_price=15000, sale_price=15000,
                shipping_fee=0, orig_price=0, shipping_type="wow_free", category="food",
                source="goldbox_auto", now=now_dt - timedelta(days=d),
            )
        stats = ops_snapshot._collect_price_db_stats(self.db_path, now_dt=now_dt)
        self.assertEqual(stats["baseline_summary"]["price_observations"]["ge_3d"], 1)
        self.assertEqual(stats["baseline_summary"]["price_observations"]["ge_5d"], 1)
        self.assertEqual(stats["baseline_summary"]["comparison_prices"]["ge_3d"], 1)
        with patch.object(ops_snapshot, "_collect_channel_and_users", return_value=({}, {}, {})), \
             patch.object(ops_snapshot, "_collect_posts", return_value=({}, {})), \
             patch.object(ops_snapshot, "_collect_coupang_metrics", return_value=({}, {})), \
             patch.object(ops_snapshot, "_collect_toss_metrics", return_value=({}, {})), \
             patch.object(enuri_market, "get_run_health", return_value={"calls": 3, "parsed": 2}):
            snap = ops_snapshot.collect_snapshot(price_db_path=self.db_path, now_dt=now_dt)
        self.assertEqual(snap["enuri_health"]["calls"], 3)

        repo = Path(push_deals.BASE_DIR)
        vbs = (repo / "run_local_kr_pusher.vbs").read_text(encoding="utf-8")
        self.assertIn("rc = WshShell.Run(", vbs)
        self.assertIn("WScript.Quit rc", vbs)
        wf = (repo / ".github/workflows/deal_pusher.yml").read_text(encoding="utf-8")
        self.assertIn("timeout-minutes: 10", wf)
        self.assertNotIn("secrets.TOSS_SHARELINK_", wf)
        tests_wf = (repo / ".github/workflows/deal_tests.yml").read_text(encoding="utf-8")
        self.assertIn("test_resilience_failover", tests_wf)
        self.assertIn("test_price_exchange", tests_wf)

    def test_local_kr_403_cooldown_escalation_and_host_pacing(self):
        from types import SimpleNamespace

        # 1) Escalation tiers for persistent local 403 blocks
        self.assertEqual(push_deals._compute_403_cooldown_minutes("lowchart", 0), 360)
        self.assertEqual(push_deals._compute_403_cooldown_minutes("lowchart", 299), 360)
        self.assertEqual(push_deals._compute_403_cooldown_minutes("lowchart", 360), 720)
        self.assertEqual(push_deals._compute_403_cooldown_minutes("lowchart", 1079), 720)
        self.assertEqual(push_deals._compute_403_cooldown_minutes("lowchart", 1200), 1440)

        now_kst = datetime.now(KST)
        with patch.dict(os.environ, {}, clear=False), \
             patch.object(push_deals, "_RUN_BLOCKED_SOURCES", set()), \
             patch.object(push_deals, "get_price_db", return_value=self.db):
            os.environ.pop("GITHUB_ACTIONS", None)
            self.db.record_source_poll_result(
                "lowchart", ok=False, blocked=True, status_code=403, now=now_kst - timedelta(hours=6)
            )
            # Second 403 ~6h later -> 12h (720m) cooldown
            push_deals._record_source_http_block("lowchart", SimpleNamespace(status_code=403, headers={}))
            cd = self.db.get_source_cooldown("lowchart")
            self.assertIsNotNone(cd)
            until_dt = datetime.fromisoformat(cd["cooldown_until"])
            upd_dt = datetime.fromisoformat(cd["updated_at"])
            self.assertAlmostEqual((until_dt - upd_dt).total_seconds() / 60, 720, delta=2)

            # Persistent 403 >=18h -> 24h (1440m) cooldown
            self.db.clear_source_cooldown("lowchart")
            with self.db._connect() as conn:
                conn.execute(
                    "UPDATE source_poll_state SET blocked_since = ? WHERE source = ?",
                    ((now_kst - timedelta(hours=20)).isoformat(), "lowchart"),
                )
            push_deals._RUN_BLOCKED_SOURCES.clear()
            push_deals._record_source_http_block("lowchart", SimpleNamespace(status_code=403, headers={}))
            cd2 = self.db.get_source_cooldown("lowchart")
            self.assertIsNotNone(cd2)
            until_dt2 = datetime.fromisoformat(cd2["cooldown_until"])
            upd_dt2 = datetime.fromisoformat(cd2["updated_at"])
            self.assertAlmostEqual((until_dt2 - upd_dt2).total_seconds() / 60, 1440, delta=2)

        # Under GITHUB_ACTIONS, ephemeral single-run 403 behavior stays intact
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
             patch.object(push_deals, "_RUN_BLOCKED_SOURCES", set()), \
             patch.object(push_deals, "get_price_db", return_value=self.db):
            self.db.clear_source_cooldown("lowchart")
            push_deals._record_source_http_block("lowchart", SimpleNamespace(status_code=403, headers={}))
            self.assertIn("lowchart", push_deals._RUN_BLOCKED_SOURCES)
            self.assertIsNone(self.db.get_source_cooldown("lowchart"))

        # 2) Per-host pacing sleeps on back-to-back same-host requests, not across hosts, and skips on GHA
        now_box = [100.0]
        sleeps = []

        def fake_now():
            return now_box[0]

        def fake_sleep(sec):
            sleeps.append(sec)
            now_box[0] += sec

        with patch.dict(push_deals._LAST_HOST_REQUEST_TS, {}, clear=True), \
             patch.object(push_deals.random, "uniform", return_value=2.5):
            w1 = push_deals._pace_host_request("lowchart", force=True, now_fn=fake_now, sleep_fn=fake_sleep)
            self.assertEqual(w1, 0.0)
            now_box[0] += 0.3
            w2 = push_deals._pace_host_request("lowchart", force=True, now_fn=fake_now, sleep_fn=fake_sleep)
            self.assertAlmostEqual(w2, 2.2, delta=0.05)
            self.assertEqual(len(sleeps), 1)
            # Different host does not sleep
            w3 = push_deals._pace_host_request("jirum", force=True, now_fn=fake_now, sleep_fn=fake_sleep)
            self.assertEqual(w3, 0.0)
            self.assertEqual(len(sleeps), 1)

        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
             patch.dict(push_deals._LAST_HOST_REQUEST_TS, {"lowchart": 100.0}, clear=True):
            self.assertEqual(
                push_deals._pace_host_request("lowchart", now_fn=lambda: 100.1, sleep_fn=fake_sleep),
                0.0,
            )

        # 3) _oracle_skip_flags caps local uncached lowchart calls at _LOCAL_LOWCHART_MAX_CALLS_PER_RUN, not on GHA
        with patch.dict(os.environ, {}, clear=False), \
             patch.object(push_deals, "_RUN_BLOCKED_SOURCES", set()), \
             patch.dict(push_deals._RUN_HOST_REQUEST_COUNTS, {"lowchart": push_deals._LOCAL_LOWCHART_MAX_CALLS_PER_RUN}, clear=True):
            os.environ.pop("GITHUB_ACTIONS", None)
            self.db.clear_source_cooldown("lowchart")
            flags_local = push_deals._oracle_skip_flags(self.db)
            self.assertTrue(flags_local["skip_lowchart"])

        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
             patch.object(push_deals, "_RUN_BLOCKED_SOURCES", set()), \
             patch.dict(push_deals._RUN_HOST_REQUEST_COUNTS, {"lowchart": push_deals._LOCAL_LOWCHART_MAX_CALLS_PER_RUN}, clear=True):
            flags_gha = push_deals._oracle_skip_flags(self.db)
            self.assertFalse(flags_gha["skip_lowchart"])

    def test_auto_pause_empty_does_not_block_detail_or_cross_sources(self):
        # 1) _is_http_block_cooldown distinguishes HTTP blocks from quiet auto-pause (status_code=0)
        self.assertFalse(push_deals._is_http_block_cooldown(None))
        self.assertFalse(push_deals._is_http_block_cooldown({"status_code": 0, "reason": "auto_pause_empty_or_stale"}))
        self.assertFalse(push_deals._is_http_block_cooldown({"status_code": 0, "reason": "other"}))
        self.assertTrue(push_deals._is_http_block_cooldown({"status_code": 403, "reason": "http_403"}))
        self.assertTrue(push_deals._is_http_block_cooldown({"status_code": 429, "reason": "http_429"}))
        self.assertTrue(push_deals._is_http_block_cooldown({"status_code": 403, "reason": "run_block"}))

        now_dt = datetime.now(KST)
        ok_resp = MagicMock(status_code=200, content=b"<html>ok</html>", from_cache=False)

        # 2) auto_pause_empty_or_stale on ohmyget/ruliweb/dealbago allows detail/RSS/toss fetches & oracle flags
        with patch.object(push_deals, "_RUN_BLOCKED_SOURCES", set()), \
             patch.object(push_deals, "get_price_db", return_value=self.db), \
             patch.object(push_deals, "_http_get", return_value=ok_resp):
            self.db.set_source_cooldown("ohmyget", 0, 120, reason="auto_pause_empty_or_stale", now=now_dt)
            self.db.set_source_cooldown("ruliweb", 0, 120, reason="auto_pause_empty_or_stale", now=now_dt)
            self.db.set_source_cooldown("dealbago", 0, 120, reason="auto_pause_empty_or_stale", now=now_dt)

            self.assertEqual(push_deals._fetch_discovery_page("https://ohmyget.com/rss"), b"<html>ok</html>")
            self.assertEqual(
                push_deals._fetch_discovery_page("https://bbs.ruliweb.com/market/board/1020/read/1"),
                b"<html>ok</html>",
            )
            self.assertEqual(
                push_deals._fetch_toss_page("https://bbs.ruliweb.com/market/board/1020/read/1"),
                b"<html>ok</html>",
            )
            self.assertFalse(push_deals._oracle_skip_flags(self.db)["skip_dealbago"])
            self.assertIsNotNone(push_deals._is_discovery_blocked("ohmyget", self.db))
            self.assertIsNone(push_deals._is_discovery_blocked("dealbago_comm", self.db))

        # 3) Real HTTP 403 still blocks discovery fetch, oracle flag, and dealbago_comm cross-block
        with patch.dict(os.environ, {}, clear=False), \
             patch.object(push_deals, "_RUN_BLOCKED_SOURCES", set()), \
             patch.object(push_deals, "get_price_db", return_value=self.db), \
             patch.object(push_deals, "_http_get", return_value=ok_resp):
            os.environ.pop("GITHUB_ACTIONS", None)
            self.db.set_source_cooldown("lowchart", 403, 360, reason="http_403", now=now_dt)
            self.db.set_source_cooldown("dealbago", 403, 120, reason="http_403", now=now_dt)

            with self.assertRaisesRegex(push_deals.requests.RequestException, "출처 쿨다운 중"):
                push_deals._fetch_discovery_page("https://www.lowchart.com/price-drops")
            self.assertTrue(push_deals._oracle_skip_flags(self.db)["skip_dealbago"])
            self.assertIsNotNone(push_deals._is_discovery_blocked("dealbago_comm", self.db))

    def test_http_cache_filter_and_raw_posts_empty_guard(self):
        # 1) image/* and >512KB responses are rejected from HTTP cache
        img_resp = MagicMock(headers={"Content-Type": "image/jpeg", "Content-Length": "1024"}, _content=b"x" * 1024)
        big_resp = MagicMock(headers={"Content-Type": "text/html", "Content-Length": "600000"}, _content=b"a" * 600000)
        ok_resp = MagicMock(headers={"Content-Type": "text/html; charset=utf-8", "Content-Length": "5000"}, _content=b"<html>ok</html>")
        self.assertFalse(push_deals._http_cache_filter_fn(img_resp))
        self.assertFalse(push_deals._http_cache_filter_fn(big_resp))
        self.assertTrue(push_deals._http_cache_filter_fn(ok_resp))
        self.assertIn("btcdn.etoland.co.kr", push_deals._HTTP_CACHE_EXCLUDED_HOSTS)
        self.assertIn("cdn.dealbago.com", push_deals._HTTP_CACHE_EXCLUDED_HOSTS)

        # 2) KR PC lowchart interval floor >= 30 min
        self.assertGreaterEqual(push_deals._compute_source_next_interval_seconds("lowchart", local_kr_only=True), 1770)


if __name__ == "__main__":
    unittest.main()
