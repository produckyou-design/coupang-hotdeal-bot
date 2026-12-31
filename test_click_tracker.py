"""Cloudflare Workers 실시간 클릭 트래커 클라이언트 및 push_deals 연동 테스트."""

import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ["DEAL_PUSHER_LOG_FILE"] = ""

_RUN_BOT_TESTS = os.getenv("RUN_BOT_TESTS") == "1"

import click_tracker
import push_deals


class ClickTrackerTests(unittest.TestCase):
    def test_untagged_partner_clicks_have_unknown_source(self):
        from coupang_api import format_channel_split_block, format_order_source_badge, summarize_partner_stats

        stats = summarize_partner_stats([{"date": "20261201", "click": 2, "subId": ""}])
        self.assertEqual(stats["total"]["clicks"], 2)
        self.assertEqual(stats["telegram"]["clicks"], 0)
        self.assertIn("출처 미확인", format_order_source_badge(None))
        self.assertRegex(format_channel_split_block(stats, "실적"), r"출처 미확인[^\n]*클릭 2회")

    def setUp(self) -> None:
        push_deals._reset_search_api_budget()
        self._env_backup = {
            "CLICK_TRACKER_BASE_URL": os.environ.get("CLICK_TRACKER_BASE_URL"),
            "CLICK_TRACKER_API_KEY": os.environ.get("CLICK_TRACKER_API_KEY"),
            "USE_CLICK_TRACKER_REDIRECT": os.environ.get("USE_CLICK_TRACKER_REDIRECT"),
            "COUPANG_SUB_ID": os.environ.get("COUPANG_SUB_ID"),
        }
        os.environ.pop("CLICK_TRACKER_BASE_URL", None)
        os.environ.pop("CLICK_TRACKER_API_KEY", None)
        os.environ.pop("USE_CLICK_TRACKER_REDIRECT", None)
        os.environ.pop("COUPANG_SUB_ID", None)

    def tearDown(self) -> None:
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_enabled_and_disabled_behavior(self):
        self.assertFalse(click_tracker.is_click_tracker_enabled())
        raw = "https://link.coupang.com/a/abc123"
        self.assertEqual(click_tracker.register_tracked_link(raw), raw)
        self.assertIsNone(click_tracker.fetch_click_stats())

        os.environ["CLICK_TRACKER_BASE_URL"] = "https://hotpang-click.example.workers.dev/"
        self.assertFalse(click_tracker.is_click_tracker_enabled())

        os.environ["CLICK_TRACKER_API_KEY"] = "secret-key"
        self.assertTrue(click_tracker.is_click_tracker_enabled())

    def test_register_tracked_link_success_and_fail_open(self):
        os.environ["CLICK_TRACKER_BASE_URL"] = "https://hotpang-click.example.workers.dev/"
        os.environ["CLICK_TRACKER_API_KEY"] = "secret-key"
        raw = "https://link.coupang.com/a/abc123"

        ok_res = MagicMock(status_code=200)
        ok_res.json.return_value = {
            "ok": True,
            "code": "Xy91abCD",
            "short_url": "https://hotpang-click.example.workers.dev/r/Xy91abCD",
        }
        with patch.object(click_tracker.requests, "post", return_value=ok_res) as mock_post:
            out = click_tracker.register_tracked_link(
                raw,
                deal_id="arca_100",
                product_id="999",
                source="arca",
                track="A",
                title="테스트 상품",
                sale_price=19900,
                discount_rate=35,
            )
        self.assertEqual(out, "https://hotpang-click.example.workers.dev/r/Xy91abCD")
        mock_post.assert_called_once()
        call_kwargs = mock_post.call_args.kwargs
        self.assertEqual(
            mock_post.call_args.args[0],
            "https://hotpang-click.example.workers.dev/api/links",
        )
        self.assertEqual(call_kwargs["headers"]["Authorization"], "Bearer secret-key")
        self.assertEqual(call_kwargs["json"]["target_url"], raw)
        self.assertEqual(call_kwargs["json"]["source"], "arca")

        err_res = MagicMock(status_code=500)
        with patch.object(click_tracker.requests, "post", return_value=err_res):
            self.assertEqual(click_tracker.register_tracked_link(raw), raw)

        with patch.object(click_tracker.requests, "post", side_effect=RuntimeError("timeout")):
            self.assertEqual(click_tracker.register_tracked_link(raw), raw)

    def test_fetch_and_format_click_stats(self):
        os.environ["CLICK_TRACKER_BASE_URL"] = "https://hotpang-click.example.workers.dev"
        os.environ["CLICK_TRACKER_API_KEY"] = "secret-key"

        stats_payload = {
            "ok": True,
            "today_kst": "2026-11-27",
            "days": 7,
            "today": {"clicks": 18, "unique_links": 4},
            "period_total": {"clicks": 92, "total_links": 21},
            "by_source_today": [
                {"source": "arca", "clicks": 12},
                {"source": "ppomppu", "clicks": 6},
            ],
            "top_today": [
                {
                    "code": "Abc12345",
                    "title": "삼성전자 <무선> 이어폰 특가",
                    "source": "arca",
                    "sale_price": 86000,
                    "clicks": 10,
                }
            ],
        }
        get_res = MagicMock(status_code=200)
        get_res.json.return_value = stats_payload
        with patch.object(click_tracker.requests, "get", return_value=get_res) as mock_get:
            got = click_tracker.fetch_click_stats(days=7, limit=5)
        self.assertEqual(got, stats_payload)
        self.assertEqual(
            mock_get.call_args.kwargs["headers"]["Authorization"],
            "Bearer secret-key",
        )

        msg = click_tracker.format_click_stats_telegram(got, top_n=3)
        self.assertIn("실시간 클릭 현황", msg)
        self.assertIn("18회", msg)
        self.assertIn("92회", msg)
        self.assertIn("아카라이브 12회", msg)
        self.assertIn("삼성전자 &lt;무선&gt; 이어폰 특가", msg)
        self.assertIn("86,000원", msg)

    def test_process_deal_click_tracker_integration(self):
        with tempfile.TemporaryDirectory() as tmp:
            orig_globals = {
                "SEEN_FILE": push_deals.SEEN_FILE,
                "QUOTA_FILE": push_deals.QUOTA_FILE,
                "QUEUE_FILE": push_deals.QUEUE_FILE,
                "TRACKER_FILE": push_deals.TRACKER_FILE,
                "OCR_CACHE_FILE": push_deals.OCR_CACHE_FILE,
                "PRICE_DB_FILE": push_deals.PRICE_DB_FILE,
                "LOCK_FILE_PATH": push_deals.LOCK_FILE_PATH,
                "BOT_TOKEN": push_deals.BOT_TOKEN,
            }
            try:
                push_deals.SEEN_FILE = os.path.join(tmp, "seen_deals.json")
                push_deals.QUOTA_FILE = os.path.join(tmp, "post_quota.json")
                push_deals.QUEUE_FILE = os.path.join(tmp, "flyer_queue.json")
                push_deals.TRACKER_FILE = os.path.join(tmp, "sales_tracker.json")
                push_deals.OCR_CACHE_FILE = os.path.join(tmp, "ocr_cache.json")
                push_deals.PRICE_DB_FILE = os.path.join(tmp, "price_history.db")
                push_deals.LOCK_FILE_PATH = os.path.join(tmp, "deal_pusher.lock")
                push_deals._PRICE_DB_CACHE.clear()
                push_deals.BOT_TOKEN = "test-token"

                def run_once(deal_id: str, pid: str):
                    seen = set()
                    queue = []
                    ocr_cache = {}
                    detail_fn = lambda _u: {
                        "coupang_url": f"https://www.coupang.com/vp/products/{pid}",
                        "body_text": "정가 20,000원 -> 특가 15,000원 무료배송",
                        "img_url": None,
                        "ocr_img_urls": [],
                        "extracted_title": "테스트 생수 500ml 20병",
                        "extracted_shipping": "무료배송",
                    }
                    deal = {
                        "id": deal_id,
                        "title": "테스트 생수 500ml 20병",
                        "link": f"https://arca.live/b/hotdeal/{pid}",
                        "votes": 5,
                        "downvotes": 0,
                        "comments": 2,
                        "hits": 0,
                    }
                    with (
                        patch.object(push_deals, "send_telegram_photo_bytes", return_value=True),
                        patch.object(click_tracker, "acquire_search_budget", return_value={"ok": False, "allowed": False}),
                        patch.object(
                            push_deals.coupang_api,
                            "create_verified_product_link",
                            return_value=f"https://link.coupang.com/a/{pid}",
                        ),
                    ):
                        ok = push_deals.process_deal(deal, detail_fn, "arca", seen, flyer_queue=queue, ocr_cache=ocr_cache)
                    return ok, queue

                # 1) 트래커 미설정 시 원본 쿠팡 딥링크 유지
                ok1, q1 = run_once("arca_trk_off", "71001")
                self.assertTrue(ok1)
                self.assertEqual(q1[0]["deeplink"], "https://link.coupang.com/a/71001")

                # 2) 기본 동작: D1 카탈로그(/api/links)는 적재하되 실제 링크는 공식 쿠팡 URL 직접 사용
                os.environ["CLICK_TRACKER_BASE_URL"] = "https://hotpang-click.example.workers.dev"
                os.environ["CLICK_TRACKER_API_KEY"] = "secret-key"
                ok_res = MagicMock(status_code=200)
                ok_res.json.return_value = {
                    "ok": True,
                    "code": "Tracked9",
                    "short_url": "https://hotpang-click.example.workers.dev/r/Tracked9",
                }
                with patch.object(click_tracker.requests, "post", return_value=ok_res) as mock_post:
                    ok2, q2 = run_once("arca_trk_on", "71002")
                self.assertTrue(ok2)
                self.assertEqual(mock_post.call_count, 2)
                post_urls = [c.args[0] for c in mock_post.call_args_list]
                self.assertTrue(post_urls[0].endswith("/api/links"))
                self.assertTrue(post_urls[1].endswith("/api/alerts/category-enqueue"))
                self.assertEqual(q2[0]["deeplink"], "https://link.coupang.com/a/71002")

                # 3) USE_CLICK_TRACKER_REDIRECT=1 일 때만 /r/ 단축 리다이렉트로 치환
                os.environ["USE_CLICK_TRACKER_REDIRECT"] = "1"
                with patch.object(click_tracker.requests, "post", return_value=ok_res):
                    ok3, q3 = run_once("arca_trk_redir", "71003")
                self.assertTrue(ok3)
                self.assertEqual(q3[0]["deeplink"], "https://hotpang-click.example.workers.dev/r/Tracked9")
            finally:
                push_deals._PRICE_DB_CACHE.clear()
                for k, v in orig_globals.items():
                    setattr(push_deals, k, v)

    @unittest.skipUnless(_RUN_BOT_TESTS, "local bot.py handler tests disabled in CI")
    def test_bot_clicks_cmd_and_remote_keyboard(self):
        try:
            import bot
        except Exception as exc:
            self.skipTest(f"bot module unavailable in this checkout: {exc}")
        if not hasattr(bot, "clicks_cmd"):
            self.skipTest("bot.clicks_cmd not present in this checkout")

        kb_texts = [btn.text for row in bot.build_remote_keyboard().keyboard for btn in row]
        self.assertIn("⚡ 실시간 클릭", kb_texts)

        stats_payload = {
            "ok": True,
            "today_kst": "2026-11-27",
            "days": 7,
            "today": {"clicks": 12, "unique_links": 3},
            "period_total": {"clicks": 45, "total_links": 10},
            "by_source_today": [{"source": "arca", "clicks": 12}],
            "top_today": [
                {
                    "code": "Xy91abCD",
                    "title": "테스트 생수 2L",
                    "source": "arca",
                    "sale_price": 9900,
                    "clicks": 8,
                }
            ],
            "recent": [
                {
                    "clicked_at": "2026-11-27T07:20:00Z",
                    "code": "Xy91abCD",
                    "title": "테스트 생수 2L",
                    "source": "arca",
                    "sale_price": 9900,
                    "is_mobile": 1,
                }
            ],
        }

        async def _run():
            admin_msg = SimpleNamespace(reply_text=AsyncMock())
            admin_id = bot.ADMIN_CHAT_ID or 12345
            admin_update = SimpleNamespace(
                effective_user=SimpleNamespace(id=admin_id),
                effective_chat=SimpleNamespace(id=admin_id),
                effective_message=admin_msg,
            )
            with (
                patch.object(bot, "ADMIN_CHAT_ID", admin_id),
                patch.object(bot, "is_click_tracker_enabled", return_value=True),
                patch.object(bot, "fetch_click_stats", return_value=stats_payload),
            ):
                await bot.clicks_cmd(admin_update, SimpleNamespace())

            self.assertEqual(admin_msg.reply_text.await_count, 1)
            sent_text = admin_msg.reply_text.await_args.args[0]
            markup = admin_msg.reply_text.await_args.kwargs["reply_markup"]
            cb_data = [b.callback_data for row in markup.inline_keyboard for b in row]
            self.assertIn("실시간 클릭 현황", sent_text)
            self.assertIn("아카라이브 12회", sent_text)
            self.assertIn("16:20", sent_text)
            self.assertIn("📱 테스트 생수 2L", sent_text)
            self.assertIn("menu:clicks", cb_data)

            # 비관리자는 차단되어야 함
            non_admin_msg = SimpleNamespace(reply_text=AsyncMock())
            non_admin_update = SimpleNamespace(
                effective_user=SimpleNamespace(id=admin_id + 1),
                effective_chat=SimpleNamespace(id=admin_id + 1),
                effective_message=non_admin_msg,
            )
            with patch.object(bot, "ADMIN_CHAT_ID", admin_id):
                await bot.clicks_cmd(non_admin_update, SimpleNamespace())
            self.assertEqual(non_admin_msg.reply_text.await_count, 0)

        asyncio.run(_run())

    def test_keyword_alerts_client_matcher_notifier_and_guide(self):
        import pin_channel_guide

        os.environ["CLICK_TRACKER_BASE_URL"] = "https://hotpang-click.example.workers.dev"
        os.environ["CLICK_TRACKER_API_KEY"] = "secret-key"

        ok_add = MagicMock(status_code=200, content=b"{}")
        ok_add.json.return_value = {"ok": True, "keyword": "삼다수", "count": 1, "already_exists": False}
        with patch.object(click_tracker.requests, "post", return_value=ok_add):
            ok, msg = click_tracker.add_keyword_alert(10001, "삼다수")
        self.assertTrue(ok)
        self.assertIn("삼다수", msg)

        ok_lim = MagicMock(status_code=400, content=b"{}")
        ok_lim.json.return_value = {"ok": False, "error": "limit_exceeded", "max_keywords": 10}
        with patch.object(click_tracker.requests, "post", return_value=ok_lim):
            ok2, msg2 = click_tracker.add_keyword_alert(10001, "생수")
        self.assertFalse(ok2)
        self.assertIn("10개", msg2)

        alerts_rows = [
            {"chat_id": "1001", "keyword": "생수", "keyword_norm": "생수"},
            {"chat_id": "1001", "keyword": "삼다수", "keyword_norm": "삼다수"},
            {"chat_id": "1002", "keyword": "에어팟", "keyword_norm": "에어팟"},
        ]
        ok_list = MagicMock(status_code=200)
        ok_list.json.return_value = {"ok": True, "alerts": alerts_rows}
        with patch.object(click_tracker.requests, "get", return_value=ok_list):
            got_list = click_tracker.list_keyword_alerts()
        self.assertEqual(len(got_list), 3)

        ok_del = MagicMock(status_code=200)
        ok_del.json.return_value = {"ok": True, "deleted": 1}
        with patch.object(click_tracker.requests, "delete", return_value=ok_del):
            self.assertTrue(click_tracker.remove_keyword_alert(1001, "삼다수"))

        # 유저 1001은 생수+삼다수 모두 매칭돼도 DM 1통으로 묶여야 함
        matched = click_tracker.match_alerts_for_title("제주 삼다수 생수 2L 12병", alerts_rows)
        self.assertEqual(matched, {"1001": ["생수", "삼다수"]})

        sample_item = {
            "clean_title": "제주 삼다수 생수 2L 12병",
            "orig_price": 15000,
            "sale_price": 10500,
            "discount_rate": 30,
            "shipping_label": "로켓 무료배송",
            "source": "arca",
            "deeplink": "https://hotpang-click.example.workers.dev/r/Abc123",
        }
        with patch.object(push_deals, "send_telegram", return_value=True) as mock_send:
            dm_cnt = push_deals.notify_keyword_subscribers(sample_item, alerts=alerts_rows)
        self.assertEqual(dm_cnt, 1)
        mock_send.assert_called_once()
        self.assertEqual(mock_send.call_args.kwargs["chat_id"], "1001")
        self.assertIn("생수, 삼다수", mock_send.call_args.kwargs["text"])
        self.assertIn("10,500원", mock_send.call_args.kwargs["text"])

        guide_text, guide_btns = pin_channel_guide.build_guide_payload()
        self.assertIn("오늘의 핫딜 안내", guide_text)
        self.assertIn("사칭·사기 주의", guide_text)
        self.assertIn("@coupang_deal_hub_bot", guide_text)
        self.assertEqual(guide_btns[-1], [{"text": "🔗 채널 링크 복사", "copy_text": {"text": "https://t.me/HOTpang911"}}])
        flat_urls = [b.get("url", "") for row in guide_btns for b in row]
        self.assertEqual(flat_urls.count("https://t.me/coupang_deal_hub_bot?start=categories"), 1)
        self.assertNotIn("https://t.me/coupang_deal_hub_bot?start=compare", flat_urls)
        self.assertNotIn("https://t.me/coupang_deal_hub_bot?start=water", flat_urls)

        if _RUN_BOT_TESTS:
            import bot

            async def _run_bot_alert():
                msg_mock = SimpleNamespace(reply_text=AsyncMock())
                upd = SimpleNamespace(
                    effective_chat=SimpleNamespace(type="private", id=1001),
                    effective_user=SimpleNamespace(id=1001),
                    effective_message=msg_mock,
                    callback_query=None,
                )
                ctx = SimpleNamespace(user_data={})
                with (
                    patch.object(bot, "is_click_tracker_enabled", return_value=True),
                    patch.object(bot, "list_keyword_alerts", return_value=[{"keyword": "삼다수", "keyword_norm": "삼다수"}]),
                ):
                    await bot.alert_menu(upd, ctx)
                sent = msg_mock.reply_text.await_args.args[0]
                self.assertIn("맞춤 키워드 알림 (1/10개)", sent)
                self.assertIn("삼다수", sent)

            asyncio.run(_run_bot_alert())

    def test_smart_keyword_parser_matcher_and_rich_dm(self):
        # 1) 자연어 조건 파서 검증
        p1 = click_tracker.parse_alert_input("에어팟 프로 25만원이하 -케이스 -이어팁")
        self.assertEqual(p1["keyword"], "에어팟 프로")
        self.assertEqual(p1["max_price"], 250000)
        self.assertEqual(p1["exclude_terms"], ["케이스", "이어팁"])

        p2 = click_tracker.parse_alert_input("닭가슴살 30%이상 1.5만원 이하")
        self.assertEqual(p2["keyword"], "닭가슴살")
        self.assertEqual(p2["min_discount"], 30)
        self.assertEqual(p2["max_price"], 15000)

        # 모델명 하이픈(-1000XM5)이나 용량(2L)은 조건/제외어로 오인하지 않아야 함
        p3 = click_tracker.parse_alert_input("소니 WH-1000XM5 35만원이하")
        self.assertEqual(p3["keyword"], "소니 WH-1000XM5")
        self.assertEqual(p3["max_price"], 350000)
        self.assertEqual(p3["exclude_terms"], [])

        p4 = click_tracker.parse_alert_input("삼다수 2L")
        self.assertEqual(p4["keyword"], "삼다수 2L")
        self.assertEqual(p4["max_price"], 0)

        for expr in ("삼다수 9천원 이하", "삼다수 9,000원 이하", "삼다수 9000원 이하"):
            p_k = click_tracker.parse_alert_input(expr)
            self.assertEqual(p_k["keyword"], "삼다수", expr)
            self.assertEqual(p_k["max_price"], 9000, expr)

        p5 = click_tracker.parse_alert_input("라면 1만 2천원 이하")
        self.assertEqual(p5["keyword"], "라면")
        self.assertEqual(p5["max_price"], 12000)

        # 2) 스마트 매칭 (복합어 AND, 동의어, 단방향 브랜드 격리, 제외어, 가격상한, 일시정지)
        smart_alerts = [
            {
                "id": 11,
                "chat_id": "2001",
                "keyword": "에어팟",
                "keyword_norm": "에어팟",
                "max_price": 250000,
                "min_discount": 20,
                "exclude_terms": "케이스",
                "paused": 0,
                "quiet_night": 1,
            },
            {
                "id": 12,
                "chat_id": "2002",
                "keyword": "생수",
                "keyword_norm": "생수",
                "paused": 0,
                "quiet_night": 0,
            },
            {
                "id": 13,
                "chat_id": "2003",
                "keyword": "백산수",
                "keyword_norm": "백산수",
                "paused": 0,
                "quiet_night": 1,
            },
            {
                "id": 14,
                "chat_id": "2004",
                "keyword": "삼다수",
                "keyword_norm": "삼다수",
                "paused": 1,
                "quiet_night": 1,
            },
        ]
        # 영문 AirPods + 가격상한 통과 -> 2001 매칭
        m1 = click_tracker.match_alerts_for_deal(
            "Apple AirPods 4 액티브 노이즈 캔슬링", smart_alerts, sale_price=199000, discount_rate=22
        )
        self.assertEqual(list(m1.keys()), ["2001"])
        self.assertEqual(m1["2001"]["alert_ids"], [11])

        # 제외어 '케이스' 포함 -> 2001 제외
        m2 = click_tracker.match_alerts_for_deal(
            "에어팟 프로 정품 실리콘 케이스", smart_alerts, sale_price=29000, discount_rate=35
        )
        self.assertEqual(m2, {})

        # 가격상한(250,000) 초과 -> 2001 제외
        m3 = click_tracker.match_alerts_for_deal(
            "애플 에어팟 프로 2세대", smart_alerts, sale_price=289000, discount_rate=20
        )
        self.assertEqual(m3, {})

        # '생수'는 '삼다수' 매칭(O), '백산수'는 '삼다수' 미매칭(X), 일시정지 2004 스킵
        m4 = click_tracker.match_alerts_for_deal(
            "제주 삼다수 2L 12병", smart_alerts, sale_price=10500, discount_rate=30
        )
        self.assertEqual(list(m4.keys()), ["2002"])

        # 3) 리치 DM 발송 + 사진 + 2단 버튼 + 야간 무음 + 403 자동 정리 + 중복 deal_id 차단
        alerts_copy = list(smart_alerts)
        sample_item = {
            "deal_id": "arca_dm_1",
            "clean_title": "Apple AirPods 4 노캔",
            "orig_price": 260000,
            "sale_price": 199000,
            "discount_rate": 23,
            "unit_info": "",
            "shipping_label": "로켓 무료배송",
            "reaction_text": "역대가 수준이라 바로 탔습니다",
            "img_url": "https://thumbnail.coupangcdn.com/sample.jpg",
            "source": "arca",
            "deeplink": "https://hotpang-click.example.workers.dev/r/Ap4",
        }
        # 403 차단 반환 시 자동 정리 호출 + alerts_copy에서 제거되어야 함
        sent_ids = set()
        with (
            patch.object(push_deals, "send_telegram", return_value=(False, 403, "Forbidden: bot was blocked by the user")) as mock_send,
            patch.object(push_deals, "remove_keyword_alert", return_value=True) as mock_remove,
            patch.object(push_deals, "record_alert_hits") as mock_hits,
        ):
            cnt = push_deals.notify_keyword_subscribers(sample_item, alerts=alerts_copy, notified_deal_ids=sent_ids)
        self.assertEqual(cnt, 0)
        mock_remove.assert_called_once_with("2001", remove_all=True, purge_prefs=True)
        self.assertNotIn("2001", [r["chat_id"] for r in alerts_copy])
        mock_hits.assert_not_called()
        # 동일 deal_id 재호출 시 중복 발송 방지
        self.assertIn("arca_dm_1", sent_ids)
        with patch.object(push_deals, "send_telegram") as mock_send2:
            self.assertEqual(push_deals.notify_keyword_subscribers(sample_item, alerts=smart_alerts, notified_deal_ids=sent_ids), 0)
            mock_send2.assert_not_called()

        # 정상 발송 시 사진 + 2단 버튼(alert:muteid:12) + hit 기록 검증
        sample_water = {
            "deal_id": "ppom_dm_2",
            "clean_title": "제주 삼다수 2L 12병",
            "orig_price": 15000,
            "sale_price": 10500,
            "discount_rate": 30,
            "unit_info": "100ml당 44원",
            "shipping_label": "로켓 무료배송",
            "reaction_text": "물 떨어졌는데 딱 좋네요",
            "img_url": "https://thumbnail.coupangcdn.com/water.jpg",
            "source": "ppomppu",
            "deeplink": "https://hotpang-click.example.workers.dev/r/Wtr2",
        }
        with (
            patch.object(push_deals, "send_telegram", return_value=(True, 0, "")) as mock_send_ok,
            patch.object(push_deals, "record_alert_hits", return_value=True) as mock_hits_ok,
        ):
            cnt2 = push_deals.notify_keyword_subscribers(sample_water, alerts=smart_alerts, notified_deal_ids=sent_ids)
        self.assertEqual(cnt2, 1)
        kw_call = mock_send_ok.call_args.kwargs
        self.assertEqual(kw_call["photo_url"], "https://thumbnail.coupangcdn.com/water.jpg")
        self.assertIn("100ml당 44원", kw_call["text"])
        self.assertIn("물 떨어졌는데 딱 좋네요", kw_call["text"])
        self.assertEqual(kw_call["inline_keyboard"][1][0]["callback_data"], "alert:muteid:12")
        self.assertEqual(kw_call["inline_keyboard"][1][1]["callback_data"], "alert:menu")
        mock_hits_ok.assert_called_once_with([("2002", "생수")])

        # 4) bot.py 스마트 메뉴 및 DM 원클릭 끄기 콜백 검증
        if _RUN_BOT_TESTS:
            import bot

            async def _run_smart_bot():
                msg_mock = SimpleNamespace(reply_text=AsyncMock())
                upd = SimpleNamespace(
                    effective_chat=SimpleNamespace(type="private", id=2001),
                    effective_user=SimpleNamespace(id=2001),
                    effective_message=msg_mock,
                    callback_query=None,
                )
                ctx = SimpleNamespace(user_data={})
                with (
                    patch.object(bot, "is_click_tracker_enabled", return_value=True),
                    patch.object(
                        bot,
                        "list_keyword_alerts_with_prefs",
                        return_value=(
                            [
                                {
                                    "id": 11,
                                    "keyword": "에어팟",
                                    "max_price": 250000,
                                    "min_discount": 20,
                                    "exclude_terms": "케이스",
                                    "hit_count": 3,
                                }
                            ],
                            {"paused": 0, "quiet_night": 1},
                        ),
                    ),
                ):
                    await bot.alert_menu(upd, ctx)
                sent_txt = msg_mock.reply_text.await_args.args[0]
                markup = msg_mock.reply_text.await_args.kwargs["reply_markup"]
                cb_list = [b.callback_data for row in markup.inline_keyboard for b in row]
                self.assertIn("25만↓ · 20%↑ · -케이스", sent_txt)
                self.assertIn("누적 3회", sent_txt)
                self.assertIn("alert:delid:11", cb_list)
                self.assertIn("alert:toggle_pause", cb_list)
                self.assertIn("alert:toggle_quiet", cb_list)

                # DM에서 '🔕 끄기' 콜백 테스트
                mute_reply = AsyncMock()
                cb_upd = SimpleNamespace(
                    effective_chat=SimpleNamespace(type="private", id=2001),
                    effective_user=SimpleNamespace(id=2001),
                    effective_message=SimpleNamespace(reply_text=mute_reply),
                    callback_query=SimpleNamespace(
                        data="alert:muteid:11",
                        answer=AsyncMock(),
                        message=None,
                    ),
                )
                with patch.object(bot, "remove_keyword_alert", return_value=True) as mock_rm_cb:
                    await bot.alert_callback(cb_upd, ctx)
                mock_rm_cb.assert_called_once_with(2001, alert_id=11)
                mute_reply.assert_awaited_once()

            asyncio.run(_run_smart_bot())


class TestUpgradesV2(unittest.TestCase):
    def setUp(self) -> None:
        push_deals._reset_search_api_budget()
        self._env_backup = {
            "CLICK_TRACKER_BASE_URL": os.environ.get("CLICK_TRACKER_BASE_URL"),
            "CLICK_TRACKER_API_KEY": os.environ.get("CLICK_TRACKER_API_KEY"),
            "USE_CLICK_TRACKER_REDIRECT": os.environ.get("USE_CLICK_TRACKER_REDIRECT"),
            "COUPANG_SUB_ID": os.environ.get("COUPANG_SUB_ID"),
        }
        os.environ.pop("CLICK_TRACKER_BASE_URL", None)
        os.environ.pop("CLICK_TRACKER_API_KEY", None)
        os.environ.pop("USE_CLICK_TRACKER_REDIRECT", None)
        os.environ.pop("COUPANG_SUB_ID", None)

    def tearDown(self) -> None:
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_pid_alert_matching_and_badge(self):
        badge = click_tracker.format_alert_condition_badge(
            {"keyword": "pid:77889900", "max_price": 28500, "min_discount": 20}
        )
        self.assertIn("상품추적 #77889900", badge)
        self.assertIn("20%↑", badge)

        alerts = [
            {
                "id": 31,
                "chat_id": "5001",
                "keyword": "pid:77889900",
                "max_price": 30000,
                "min_discount": 0,
                "last_notified_at": "",
            },
            {
                "id": 32,
                "chat_id": "5002",
                "keyword": "pid:77889900",
                "max_price": 20000,
                "min_discount": 0,
                "last_notified_at": "",
            },
        ]
        matched = click_tracker.match_alerts_for_deal(
            "전혀 다른 리네임 상품명 25,000원",
            alerts,
            sale_price=25000,
            discount_rate=15,
            product_id="77889900",
        )
        self.assertIn("5001", matched)
        self.assertNotIn("5002", matched)
        missed = click_tracker.match_alerts_for_deal(
            "다른 상품 25,000원",
            alerts,
            sale_price=25000,
            discount_rate=15,
            product_id="11223344",
        )
        self.assertEqual(missed, {})

    def test_format_member_stats_line(self):
        self.assertEqual(click_tracker.format_member_stats_line(None), "")
        self.assertEqual(click_tracker.format_member_stats_line({"count": 0, "today_net": 0}), "")
        self.assertIn("+3명", click_tracker.format_member_stats_line({"count": 52, "today_net": 3}))
        self.assertIn("-1명", click_tracker.format_member_stats_line({"count": 48, "today_net": -1}))
        self.assertIn("변동 없음", click_tracker.format_member_stats_line({"count": 49, "today_net": 0}))

    @unittest.skipUnless(_RUN_BOT_TESTS, "local bot.py handler tests disabled in CI")
    def test_bot_channel_member_update_and_watch_callback(self):
        import types
        from telegram import ChatMember
        from telegram.constants import ChatType
        import bot

        async def _run_member_and_watch():
            dm_mock = MagicMock()
            bot_obj = types.SimpleNamespace(
                get_chat_member_count=AsyncMock(return_value=50),
                send_message=AsyncMock(side_effect=dm_mock),
            )
            ctx = types.SimpleNamespace(bot=bot_obj)

            # 1) 입장 (+1, 50명 마일스톤) -> 관리자 DM 발송
            join_upd = types.SimpleNamespace(
                chat_member=types.SimpleNamespace(
                    chat=types.SimpleNamespace(id=-10012345, username="HOTpang911"),
                    old_chat_member=types.SimpleNamespace(status=ChatMember.LEFT),
                    new_chat_member=types.SimpleNamespace(status=ChatMember.MEMBER),
                )
            )
            with patch.object(bot, "PUBLIC_CHANNEL_ID", "@HOTpang911"), \
                 patch.object(bot, "_valid_admin_chat_id", return_value=999001), \
                 patch.object(
                     bot,
                     "report_channel_member_count",
                     return_value={"ok": True, "count": 50, "delta": 1, "today_net": 2, "milestone": 50},
                 ):
                await bot.on_channel_member_update(join_upd, ctx)
            bot_obj.send_message.assert_awaited_once()
            sent_txt = bot_obj.send_message.await_args.kwargs["text"]
            self.assertIn("+1", sent_txt)
            self.assertIn("50명 돌파", sent_txt)

            # 2) 이탈 (-1) -> 관리자 DM 미발송
            bot_obj.send_message.reset_mock()
            bot_obj.get_chat_member_count = AsyncMock(return_value=49)
            leave_upd = types.SimpleNamespace(
                chat_member=types.SimpleNamespace(
                    chat=types.SimpleNamespace(id=-10012345, username="HOTpang911"),
                    old_chat_member=types.SimpleNamespace(status=ChatMember.MEMBER),
                    new_chat_member=types.SimpleNamespace(status=ChatMember.LEFT),
                )
            )
            with patch.object(bot, "PUBLIC_CHANNEL_ID", "@HOTpang911"), \
                 patch.object(bot, "_valid_admin_chat_id", return_value=999001), \
                 patch.object(
                     bot,
                     "report_channel_member_count",
                     return_value={"ok": True, "count": 49, "delta": -1, "today_net": 1, "milestone": 0},
                 ):
                await bot.on_channel_member_update(leave_upd, ctx)
            bot_obj.send_message.assert_not_awaited()

            # 3) alert:watch:<pid>:<price> 콜백
            reply_mock = AsyncMock()
            cb_upd = types.SimpleNamespace(
                effective_user=types.SimpleNamespace(id=3001),
                effective_chat=types.SimpleNamespace(type=ChatType.PRIVATE),
                effective_message=types.SimpleNamespace(reply_text=reply_mock),
                callback_query=types.SimpleNamespace(
                    data="alert:watch:987654321:25000",
                    answer=AsyncMock(),
                    message=types.SimpleNamespace(reply_text=reply_mock),
                ),
            )
            with patch.object(bot, "add_keyword_alert_ex", return_value={"ok": True, "id": 77}) as mock_add_watch:
                await bot.alert_callback(cb_upd, ctx)
            mock_add_watch.assert_called_once_with(3001, "pid:987654321", max_price=25000, parse_natural=False)
            reply_mock.assert_awaited_once()

        asyncio.run(_run_member_and_watch())

    def test_push_deals_check_and_notify_channel_members(self):
        import push_deals

        with patch.object(push_deals, "ADMIN_CHAT_ID", "999001"), \
             patch.object(push_deals, "fetch_telegram_channel_member_count", return_value=51), \
             patch.object(
                 push_deals,
                 "report_channel_member_count",
                 return_value={"ok": True, "count": 51, "delta": 1, "today_net": 3, "milestone": 0},
             ), \
             patch.object(push_deals, "send_telegram", return_value=True) as mock_send:
            self.assertTrue(push_deals.check_and_notify_channel_members())
            mock_send.assert_called_once()
            self.assertIn("+1", mock_send.call_args.kwargs["text"])

        with patch.object(push_deals, "ADMIN_CHAT_ID", "999001"), \
             patch.object(push_deals, "fetch_telegram_channel_member_count", return_value=51), \
             patch.object(
                 push_deals,
                 "report_channel_member_count",
                 return_value={"ok": True, "count": 51, "delta": 0, "today_net": 3, "milestone": 0},
             ), \
             patch.object(push_deals, "send_telegram") as mock_send2:
            self.assertFalse(push_deals.check_and_notify_channel_members())
            mock_send2.assert_not_called()

    def test_report_flyer_status(self):
        with patch.dict(
            os.environ,
            {
                "CLICK_TRACKER_BASE_URL": "https://hotpang-click.example.workers.dev",
                "CLICK_TRACKER_API_KEY": "secret-key",
            },
            clear=False,
        ):
            ok_resp = MagicMock(status_code=200)
            with patch.object(click_tracker.requests, "post", return_value=ok_resp) as mock_post:
                ok = click_tracker.report_flyer_status("20261128", 12, 2, 3)
            self.assertTrue(ok)
            mock_post.assert_called_once()
            self.assertTrue(mock_post.call_args.args[0].endswith("/api/channel/status"))
            self.assertEqual(mock_post.call_args.kwargs["headers"]["Authorization"], "Bearer secret-key")
            self.assertEqual(
                mock_post.call_args.kwargs["json"],
                {"date": "20261128", "community_sent": 12, "goldbox_sent": 2, "waiting": 3},
            )

            sample_waiting = [{"title": "신라면 20봉", "bucket": "food", "sale_price": 12000, "discount_rate": 25}]
            with patch.object(click_tracker.requests, "post", return_value=ok_resp) as mock_post2:
                ok2 = click_tracker.report_flyer_status("20261128", 12, 2, 1, waiting_items=sample_waiting)
            self.assertTrue(ok2)
            self.assertEqual(mock_post2.call_args.kwargs["json"]["waiting_items"], sample_waiting)

            with patch.object(click_tracker.requests, "post", side_effect=RuntimeError("boom")):
                self.assertFalse(click_tracker.report_flyer_status("20261128", 12, 2, 3))

    def test_digest_errors_hide_recipient_and_api_details(self):
        recipient = "999001"
        failure = push_deals.requests.RequestException("bot-test-secret/sendPhoto")
        rejected = MagicMock(content=b"error")
        rejected.json.return_value = {"error_code": 400, "description": "private-response"}
        with patch.object(push_deals, "BOT_TOKEN", "test-token"), \
             patch.object(push_deals.requests, "post", side_effect=[failure, rejected]), \
             self.assertLogs(push_deals.logger, level="WARNING") as logs:
            send = push_deals._send_digest_flyer_photo
            self.assertEqual(send(recipient, b"image", "", []), ("ready", 120, ""))
            self.assertEqual(send(recipient, b"image", "", []), ("failed", 0, ""))
        output = "\n".join(logs.output)
        self.assertIn("RequestException", output)
        self.assertIn("400", output)
        for private in (recipient, "bot-test-secret", "private-response"):
            self.assertNotIn(private, output)

    def test_daily_report_places_daily_stats_at_bottom(self):
        import push_deals

        comm_rows = [
            {"date": "20261126", "subId": "tgarca", "click": 4, "order": 1, "cancel": 0, "gmv": 10000, "commission": 300},
            {"date": "20261127", "subId": "tgclien", "click": 9, "order": 2, "cancel": 0, "gmv": 30000, "commission": 900},
        ]
        order_rows = [
            {"date": "20261127", "subId": "tgclien", "productName": "코멧 생수", "quantity": 2, "gmv": 30000, "commission": 900},
        ]
        seen = set()
        with patch.object(push_deals.sys, "argv", ["push_deals.py", "--force-report"]), \
             patch.object(push_deals.coupang_api, "get_commission_report", return_value={"data": comm_rows}), \
             patch.object(push_deals.coupang_api, "get_order_report", return_value={"data": order_rows}), \
             patch.object(push_deals.coupang_api, "get_click_report", return_value={"data": []}), \
             patch.object(push_deals, "fetch_channel_member_stats", return_value={"count": 50, "today_net": 1}), \
             patch.object(push_deals, "load_post_quota", return_value={"date": __import__("datetime").datetime.now(push_deals.KST).strftime("%Y%m%d"), "community_sent": 4}), \
             patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "ADMIN_CHAT_ID", "999001"), \
             patch.object(push_deals, "send_telegram", return_value=True) as mock_send:
            with self.assertLogs(push_deals.logger, level="INFO") as logs:
                res = push_deals.run_daily_report_if_night(seen)

        self.assertEqual(res, 1)
        sent = mock_send.call_args.kwargs["text"]
        output = "\n".join(logs.output)
        self.assertIn("결산 리포트 전송 완료", output)
        self.assertNotIn("월판매=", output)
        self.assertNotIn("월수익=", output)
        self.assertNotRegex(output, r"\d원")
        self.assertIn("30,000", sent)
        self.assertNotIn("오늘 출처별 수집 퍼널", sent)
        self.assertNotIn("실시간 클릭", sent)
        self.assertNotRegex(sent, r"(?<![0-9])7일")
        self.assertNotIn("30일 분석", sent)
        self.assertNotIn("일별 판매액", sent)
        self.assertNotIn("[최근 7일 주문 품목]", sent)
        self.assertNotIn("실제 잘 팔린 품목", sent)
        self.assertNotIn("많이 클릭한 핫딜", sent)
        idx_summary = sent.index("판매액·수익 요약")
        idx_latest_top = sent.index("📅 11/27 하루 실적")
        idx_month = sent.index("월 누적")
        idx_latest_orders = sent.index("[11/27 판매 품목 전체]")
        idx_chan = sent.index("채널별 분리 집계")
        idx_note = sent.index("※")
        idx_daily = sent.index("최근 확정일 실적 (2026.11.27)")
        self.assertLess(idx_summary, idx_latest_top)
        self.assertLess(idx_latest_top, idx_month)
        self.assertLess(idx_month, idx_latest_orders)
        self.assertLess(idx_latest_orders, idx_chan)
        self.assertLess(idx_chan, idx_note)
        self.assertLess(idx_note, idx_daily)
        self.assertIn("코멧 생수", sent[idx_latest_orders:idx_chan])
        self.assertIn("구독자 <b>50명</b>", sent[idx_daily:])
        self.assertIn("오늘 채널 발행 <b>4건</b>", sent[idx_daily:])

    def test_daily_report_month_start_fallback_shows_recent_sales(self):
        from datetime import datetime as real_datetime
        import push_deals

        class FakeMonthStartDatetime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime(2026, 12, 1, 23, 5, tzinfo=tz)

        week_rows = [
            {"date": "20261128", "subId": "tgclien", "click": 4, "order": 1, "cancel": 0, "gmv": 30510, "commission": 916},
            {"date": "20261129", "subId": "", "click": 6, "order": 2, "cancel": 0, "gmv": 108270, "commission": 3249},
        ]
        prev_rows = week_rows + [
            {"date": "20261104", "subId": "", "click": 4, "order": 1, "cancel": 0, "gmv": 1490030, "commission": 44701},
        ]
        order_rows = [
            {"date": "20261129", "subId": "", "productName": "국산 신안새우젓", "quantity": 1, "gmv": 26800, "commission": 804},
        ]

        def _fake_comm(start_date, end_date):
            if start_date == "20261201":
                return {"data": []}
            if start_date == "20261125":
                return {"data": week_rows}
            if start_date == "20261101" and end_date == "20261130":
                return {"data": prev_rows}
            return {"data": []}

        seen = set()
        with patch.object(push_deals, "datetime", FakeMonthStartDatetime), \
             patch.object(push_deals.sys, "argv", ["push_deals.py", "--force-report"]), \
             patch.object(push_deals.coupang_api, "get_commission_report", side_effect=_fake_comm), \
             patch.object(push_deals.coupang_api, "get_order_report", return_value={"data": order_rows}), \
             patch.object(push_deals.coupang_api, "get_click_report", return_value={"data": []}), \
             patch.object(push_deals, "fetch_channel_member_stats", return_value={"count": 63, "today_net": 5}), \
             patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "ADMIN_CHAT_ID", "999001"), \
             patch.object(push_deals, "send_telegram", return_value=True) as mock_send:
            res = push_deals.run_daily_report_if_night(seen)

        self.assertEqual(res, 1)
        sent = mock_send.call_args.kwargs["text"]
        self.assertNotIn("오늘 출처별 수집 퍼널", sent)
        self.assertNotIn("실시간 클릭", sent)
        self.assertNotIn("최근 7일", sent)
        self.assertNotIn("138,780원", sent)
        self.assertIn("📅 11/29 하루 실적", sent)
        self.assertIn("108,270원", sent)
        self.assertIn("11월 확정 마감", sent)
        self.assertIn("1,628,810원", sent)
        self.assertIn("[11/29 판매 품목 전체]", sent)
        self.assertIn("국산 신안새우젓", sent)
        self.assertIn("채널별 분리 집계 (11월 확정 마감)", sent)
        self.assertIn("최근 확정일 실적 (2026.11.29)", sent)
        self.assertNotIn("집계된 내역 없음", sent)

    def test_hmac_sales_tracker_no_plaintext_order_id_and_funnel_helpers(self):
        import json
        import push_deals

        h1 = click_tracker.hash_order_key("20261128_987654321_123456", secret="my-secret")
        h2 = click_tracker.hash_order_key("20261128_987654321_123456", secret="other-secret")
        self.assertEqual(len(h1), 64)
        self.assertNotEqual(h1, h2)
        self.assertNotIn("987654321", h1)

        block = click_tracker.format_source_funnel_block({
            "runs": 5,
            "sources": {
                "ruliweb": {"found": 12, "new": 3, "price_ok": 1, "passed": 0, "reasons": {"low_discount": 1}},
                "ppomppu": {
                    "found": 3,
                    "new": 1,
                    "price_ok": 0,
                    "passed": 0,
                    "blocked": 2,
                    "reasons": {},
                    "routes": {"pc": {"found": 0, "new": 0}, "mobile": {"found": 2, "new": 1}, "rss": {"found": 1, "new": 0}},
                },
                "catbest_shadow": {"found": 20, "new": 18, "price_ok": 20, "passed": 1, "reasons": {"no_baseline_yet": 19}},
            },
        })
        self.assertIn("루리웹", block)
        self.assertIn("할인부족(1)", block)
        self.assertIn("뽐뿌", block)
        self.assertIn("차단 2회", block)
        self.assertIn("모바일 2/1", block)
        self.assertIn("카테고리베스트(관측)", block)
        self.assertIn("이력축적중(19)", block)

        saved_states = []
        with patch.object(push_deals, "is_click_tracker_enabled", return_value=True), \
             patch.object(push_deals, "fetch_sales_tracker_state", return_value={}), \
             patch.object(push_deals, "save_sales_tracker_state", side_effect=lambda st: saved_states.append(st) or True), \
             patch.object(push_deals.coupang_api, "get_order_report", return_value={"data": [{"date": "20261128", "orderId": "ORD999888", "productId": "555111"}]}), \
             patch.object(push_deals.coupang_api, "get_commission_report", return_value={"rCode": "0", "data": []}):
            push_deals.check_and_notify_sales()

        self.assertEqual(len(saved_states), 1)
        dumped = json.dumps(saved_states[0], ensure_ascii=False)
        self.assertNotIn("ORD999888", dumped)
        self.assertNotIn("notified_order_keys", saved_states[0])
        self.assertEqual(len(saved_states[0].get("notified_order_hashes", [])), 1)

    def test_option_exact_and_shipping_included_alert_matching(self):
        alerts = [
            {
                "id": 10,
                "chat_id": "1001",
                "keyword": "opt:pid:777:cfg:vol:900ml:n12",
                "keyword_norm": "opt:pid:777:cfg:vol:900ml:n12",
                "max_price": 10800,
                "min_discount": 0,
                "exclude_terms": "",
                "paused": 0,
            }
        ]
        # 1) Same pack (900ml x 12) + free shipping <= 10,800 matches
        m_ok = click_tracker.match_alerts_for_deal(
            "파워에이드 900ml 12병",
            alerts,
            sale_price=10500,
            product_id="777",
            option_key="pid:777:cfg:vol:900ml:n12",
            shipping_fee=0,
        )
        self.assertIn("1001", m_ok)

        # 2) Different pack (900ml x 6) of SAME productId does NOT match!
        m_diff_pack = click_tracker.match_alerts_for_deal(
            "파워에이드 900ml 6병",
            alerts,
            sale_price=6500,
            product_id="777",
            option_key="pid:777:cfg:vol:900ml:n6",
            shipping_fee=0,
        )
        self.assertEqual(m_diff_pack, {})

        # 3) Even without option_key passed, fallback config sig rejects 6병
        m_diff_fallback = click_tracker.match_alerts_for_deal(
            "파워에이드 900ml 6병",
            alerts,
            sale_price=6500,
            product_id="777",
        )
        self.assertEqual(m_diff_fallback, {})

        # 4) Shipping fee pushes total (9,000 + 3,000 = 12,000 > 10,800) over target -> NO match
        m_ship_over = click_tracker.match_alerts_for_deal(
            "파워에이드 900ml 12병",
            alerts,
            sale_price=9000,
            product_id="777",
            option_key="pid:777:cfg:vol:900ml:n12",
            shipping_fee=3000,
        )
        self.assertEqual(m_ship_over, {})

    def test_fetch_today_published_count_and_report_integration(self):
        os.environ["CLICK_TRACKER_BASE_URL"] = "https://hotpang-click.example.workers.dev"
        os.environ["CLICK_TRACKER_API_KEY"] = "secret-key"
        resp = MagicMock(status_code=200)
        resp.json.return_value = {
            "ok": True,
            "items": [
                {"deal_id": "d1", "product_id": "101", "posted_day": "20261206"},
                {"deal_id": "d1", "product_id": "101", "posted_day": "20261206"},
                {"deal_id": "d2", "product_id": "102", "posted_day": "20261206"},
                {"deal_id": "d_old", "product_id": "103", "posted_day": "20261205"},
                {"deal_id": "", "product_id": "104", "posted_day": "20261206"},
            ],
        }
        with patch.object(click_tracker.requests, "get", return_value=resp):
            self.assertEqual(click_tracker.fetch_today_published_count("20261206"), 2)
        with patch.object(click_tracker.requests, "get", side_effect=RuntimeError("boom")):
            self.assertIsNone(click_tracker.fetch_today_published_count("20261206"))

        # run_daily_report_if_night는 D1 당일 발행 건수를 load_post_quota(0)보다 우선 사용해야 함
        seen_rep = set()
        with patch.object(push_deals.sys, "argv", ["push_deals.py", "--force-report"]), \
             patch.object(push_deals.coupang_api, "get_commission_report", return_value={"data": []}), \
             patch.object(push_deals.coupang_api, "get_order_report", return_value={"data": []}), \
             patch.object(push_deals.coupang_api, "get_click_report", return_value={"data": []}), \
             patch.object(push_deals, "fetch_today_published_count", return_value=14), \
             patch.object(push_deals, "load_post_quota", return_value={"date": "20261206", "community_sent": 0}), \
             patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "ADMIN_CHAT_ID", "999001"), \
             patch.object(push_deals, "send_telegram", return_value=True) as mock_rep_send:
            push_deals.run_daily_report_if_night(seen_rep)
        self.assertIn("오늘 채널 발행 <b>14건</b>", mock_rep_send.call_args.kwargs["text"])

    def test_report_source_funnel_includes_runner_tag(self):
        os.environ["CLICK_TRACKER_BASE_URL"] = "https://hotpang-click.example.workers.dev"
        os.environ["CLICK_TRACKER_API_KEY"] = "secret-key"
        resp = MagicMock(status_code=200)
        with patch.object(click_tracker.requests, "post", return_value=resp) as mock_post:
            ok = click_tracker.report_source_funnel(
                {"arca": {"found": 5, "new": 1, "passed": 1}},
                date_str="2026-12-06",
                runner="kr",
            )
        self.assertTrue(ok)
        sent_json = mock_post.call_args.kwargs["json"]
        self.assertEqual(sent_json["runner"], "kr")
        self.assertEqual(sent_json["date"], "2026-12-06")

    def test_lookup_link_sources_and_ctag_order_badge(self):
        os.environ["CLICK_TRACKER_BASE_URL"] = "https://hotpang-click.example.workers.dev"
        os.environ["CLICK_TRACKER_API_KEY"] = "secret-key"
        resp = MagicMock(status_code=200)
        resp.json.return_value = {
            "ok": True,
            "items": {"7196291921": {"source": "arca", "title": "프링글스"}},
        }
        with patch.object(click_tracker.requests, "get", return_value=resp):
            found = click_tracker.lookup_link_sources_by_product_ids(["7196291921", "6429602575"])
        self.assertEqual(found["7196291921"]["source"], "arca")

        # 직접 구매 (ctag == productId)
        b_direct = push_deals._resolve_order_source_badge(
            {"subId": "", "ctag": "7196291921", "productId": 7196291921}, found
        )
        self.assertEqual(b_direct, "✈️텔레그램·아카라이브")
        # 연관 장바구니 구매 (ctag != productId)
        b_halo = push_deals._resolve_order_source_badge(
            {"subId": "", "ctag": "7196291921", "productId": 9726287091}, found
        )
        self.assertEqual(b_halo, "✈️텔레그램·아카라이브·연관")
        # 외부 일반링크 (D1 links에 없음)
        b_ext = push_deals._resolve_order_source_badge(
            {"subId": "", "ctag": "6429602575", "productId": 6429602575}, found
        )
        self.assertEqual(b_ext, "🔖외부 일반링크")
        # 조회 실패 시 기존 폴백 유지
        b_fail = push_deals._resolve_order_source_badge(
            {"subId": "", "ctag": "6429602575", "productId": 6429602575}, None
        )
        self.assertEqual(b_fail, "🔖출처 미확인")

    def test_top_selling_summary_and_food_digest_flyer_dispatch(self):
        import flyer_renderer
        from PIL import Image

        # 1) summarize_top_selling_items & run_daily_report_if_night 매출·클릭 분리 검증
        orders = [
            {"date": "20261205", "orderId": 11, "ctag": "6538464784", "productId": "5872656862", "productName": "삼립 식빵", "categoryName": "로켓프레시", "quantity": 6, "gmv": 18900, "commission": 567},
            {"date": "20261206", "orderId": 12, "ctag": "8150927625", "productId": "8150927625", "productName": "파워에이드 20개", "categoryName": "식품", "quantity": 1, "gmv": 13480, "commission": 405},
            {"date": "20261204", "orderId": 13, "ctag": "7337466404", "productId": "7268061877", "productName": "현대농산 국산 찹쌀", "categoryName": "식품", "quantity": 1, "gmv": 13900, "commission": 417},
        ]
        clicks = [
            {"date": "20261205", "ctag": "6538464784", "click": 6},
            {"date": "20261205", "ctag": "9999991111", "click": 5},
            {"date": "20261204", "ctag": "7337466404", "click": 4},
            {"date": "20261206", "ctag": "8150927625", "click": 2},
        ]
        ctag_sources = {
            "6538464784": {"source": "jirum", "title": "닌텐도 스위치 OLED"},
            "8150927625": {"source": "ruliweb", "title": "파워에이드 20개"},
            "9999991111": {"source": "arca", "title": "크라운산도 딸기크림"},
        }
        summary = push_deals.summarize_top_selling_items(orders, ctag_sources=ctag_sources, click_rows=clicks)
        self.assertEqual(summary["by_bought_product"][0]["product_name"], "삼립 식빵")
        self.assertEqual(summary["by_clicks"][0]["ctag"], "6538464784")
        ext_entry = next(x for x in summary["by_clicks"] if x["ctag"] == "7337466404")
        self.assertEqual(ext_entry["title"], "외부 링크 #7337466404")
        self.assertEqual(summary["top_clicked_no_sale"][0]["ctag"], "9999991111")
        top_block = push_deals.format_top_selling_summary_block(
            summary,
            heading="🏆 실제 잘 팔린 품목 (매출 기준 · 최근 7일)",
            source_label_map=push_deals.SOURCE_LABEL_MAP,
            click_heading="👆 많이 클릭한 핫딜 (클릭 기준 · 최근 7일)",
        )
        idx_top_sales = top_block.index("실제 잘 팔린 품목")
        idx_top_clicks = top_block.index("많이 클릭한 핫딜")
        self.assertLess(idx_top_sales, idx_top_clicks)
        self.assertIn("삼립 식빵", top_block[idx_top_sales:idx_top_clicks])
        self.assertNotIn("닌텐도 스위치 OLED", top_block[idx_top_sales:idx_top_clicks])
        self.assertIn("닌텐도 스위치 OLED", top_block[idx_top_clicks:])
        self.assertIn("크라운산도 딸기크림", top_block[idx_top_clicks:])
        self.assertIn("구매 없음", top_block[idx_top_clicks:])

        seen_rep = set()
        with patch.object(push_deals.sys, "argv", ["push_deals.py", "--force-report"]), \
             patch.object(push_deals.coupang_api, "get_commission_report", return_value={"data": [{"date": "20261206", "subId": "", "click": 17, "order": 3, "cancel": 0, "gmv": 46280, "commission": 1389}]}), \
             patch.object(push_deals.coupang_api, "get_order_report", return_value={"data": orders}), \
             patch.object(push_deals.coupang_api, "get_click_report", return_value={"data": clicks}), \
             patch.object(push_deals, "lookup_link_sources_by_product_ids", return_value=ctag_sources) as mock_lookup, \
             patch.object(push_deals, "fetch_channel_member_stats", return_value=None), \
             patch.object(push_deals, "fetch_today_published_count", return_value=None), \
             patch.object(push_deals, "load_post_quota", return_value={}), \
             patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "ADMIN_CHAT_ID", "999001"), \
             patch.object(push_deals, "send_telegram", return_value=True) as mock_send:
            push_deals.run_daily_report_if_night(seen_rep)
        lookup_ids = mock_lookup.call_args.args[0]
        self.assertEqual(lookup_ids, ["8150927625"])
        self.assertNotIn("9999991111", lookup_ids)
        rep_txt = mock_send.call_args.kwargs["text"]
        self.assertIn("🧾 <b>[12/06 판매 품목 전체]</b>", rep_txt)
        self.assertIn("파워에이드 20개", rep_txt)
        for hidden in ("최근 7일", "[최근 7일 주문 품목]", "실제 잘 팔린 품목", "많이 클릭한 핫딜", "크라운산도 딸기크림", "구매 없음"):
            self.assertNotIn(hidden, rep_txt)

        # 2) flyer_renderer food_digest 캡션·버튼 & PNG 렌더링 검증
        digest_items = [
            {
                "clean_title": "오뚜기 발아흑미 즉석잡곡밥, 210g, 12개",
                "short_title": "오뚜기 발아흑미밥",
                "product_id": "7518188257",
                "orig_price": 32160,
                "sale_price": 12980,
                "discount_rate": 59,
                "unit_info": "개당 1,082원",
                "shipping_label": "와우 무료배송",
                "deeplink": "https://link.coupang.com/a/d1",
                "category": "food",
            },
            {
                "clean_title": "닥터유 다이제 오리지널, 351g, 2개",
                "short_title": "닥터유 다이제 오리지널",
                "product_id": "24081123",
                "orig_price": 11740,
                "sale_price": 4590,
                "discount_rate": 59,
                "unit_info": "100g당 654원",
                "shipping_label": "로켓와우 무료배송",
                "deeplink": "https://link.coupang.com/a/d2",
                "category": "food",
            },
        ]
        cap, kb = flyer_renderer.format_flyer_caption_and_buttons(digest_items, batch_mode="food_digest", overflow_count=2)
        self.assertIn("🍽️ <b>[식료품 핫딜 2건 모아보기]</b>", cap)
        self.assertIn("<s>32,160원</s> → <b>12,980원</b>", cap)
        self.assertIn("외 2건은 @HOTpang911 채널에서 확인하세요.", cap)
        self.assertEqual(kb[-1][0]["callback_data"], "categories:menu:food")
        self.assertEqual(kb[-1][1]["url"], "https://t.me/HOTpang911")

        # 3) dispatch_pending_food_digest_flyers: PNG 1회 렌더링 + file_id 재사용 + sent/ready ack
        batches = [
            {"chat_id": "u1", "row_ids": [1, 2], "items": [{"title": d["clean_title"], **d} for d in digest_items], "overflow_count": 1, "is_quiet_night": False},
            {"chat_id": "u2", "row_ids": [3, 4], "items": [{"title": d["clean_title"], **d} for d in digest_items], "overflow_count": 1, "is_quiet_night": True},
        ]
        send_calls = []
        def fake_send_photo(chat_id, _png, _cap, _kb, *, file_id="", disable_notification=False):
            send_calls.append((chat_id, file_id, disable_notification))
            return ("sent", 0, "fid_cached_png") if not file_id else ("sent", 0, file_id)

        white_img = Image.new("RGB", (200, 200), (240, 240, 240))
        with patch.object(push_deals, "claim_ready_food_digests", return_value=batches), \
             patch.object(flyer_renderer, "resolve_clean_product_image", return_value=white_img), \
             patch.object(push_deals, "render_hotdeal_flyer", wraps=push_deals.render_hotdeal_flyer) as mock_render, \
             patch.object(push_deals, "_send_digest_flyer_photo", side_effect=fake_send_photo), \
             patch.object(push_deals, "ack_food_digest_delivery") as mock_ack, \
             patch.object(push_deals.time, "sleep"):
            sent_users = push_deals.dispatch_pending_food_digest_flyers()
        self.assertEqual(sent_users, 2)
        self.assertEqual(mock_render.call_count, 1)
        self.assertEqual(send_calls, [("u1", "", False), ("u2", "fid_cached_png", True)])
        self.assertEqual(mock_ack.call_count, 2)
        self.assertEqual(mock_ack.call_args_list[0].args, ("u1", [1, 2], "sent"))

    def test_monthly_cumulative_growth_delta_in_settlement_and_new_orders(self):
        from datetime import datetime as real_datetime
        import push_deals

        class FakeDec8Datetime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime(2026, 12, 8, 23, 5, tzinfo=tz)

        # 1) 밤 23시 결산 리포트: 직전 누적 -> +증가분(주문수 · 반영일) 표기
        comm_rows = [
            {"date": "20261206", "subId": "tgarca", "click": 36, "order": 5, "cancel": 0, "gmv": 80080, "commission": 2406},
            {"date": "20261207", "subId": "tgarca", "click": 42, "order": 3, "cancel": 0, "gmv": 95200, "commission": 2850},
        ]
        order_rows = [
            {"date": "20261207", "subId": "tgarca", "ctag": "111", "productName": "테스트 생수 2L", "quantity": 1, "gmv": 95200, "commission": 2850},
        ]
        with patch.object(push_deals, "datetime", FakeDec8Datetime), \
             patch.object(push_deals.sys, "argv", ["push_deals.py", "--force-report"]), \
             patch.object(push_deals.coupang_api, "get_commission_report", return_value={"data": comm_rows}), \
             patch.object(push_deals.coupang_api, "get_order_report", return_value={"data": order_rows}), \
             patch.object(push_deals.coupang_api, "get_click_report", return_value={"data": []}), \
             patch.object(push_deals, "lookup_link_sources_by_product_ids", return_value={}), \
             patch.object(push_deals, "fetch_channel_member_stats", return_value=None), \
             patch.object(push_deals, "fetch_today_published_count", return_value=None), \
             patch.object(push_deals, "load_post_quota", return_value={}), \
             patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "ADMIN_CHAT_ID", "999001"), \
             patch.object(push_deals, "send_telegram", return_value=True) as mock_send:
            res = push_deals.run_daily_report_if_night(set())
        self.assertEqual(res, 1)
        rep_txt = mock_send.call_args.kwargs["text"]
        self.assertIn("📅 12/07 하루 실적", rep_txt)
        self.assertIn("판매액 <b>95,200원</b> / 수익 <b>2,850원</b>", rep_txt)
        self.assertNotIn("최근 7일", rep_txt)
        self.assertNotIn("일별 판매액", rep_txt)
        self.assertLess(rep_txt.index("판매액·수익 요약"), rep_txt.index("📅 12/07 하루 실적"))
        self.assertIn(
            "↳ 직전 80,080원 → <b>+95,200원</b> (수익 2,406원 → <b>+2,850원</b> · 주문 +3건 · 12/07 반영)",
            rep_txt,
        )
        self.assertLess(rep_txt.index("📅 12/07 하루 실적"), rep_txt.index("12월 누적"))
        self.assertLess(rep_txt.index("12월 누적"), rep_txt.index("↳ 직전 80,080원"))
        self.assertLess(rep_txt.index("↳ 직전 80,080원"), rep_txt.index("[12/07 판매 품목 전체]"))

        # 2) 실시간 새 주문 집계 알림: 불완전 묶음은 보류하고, 최대 대기 경과 후 발송 시 이번 집계 + 하루 합계 표기
        new_orders = [
            {"date": "20261207", "orderId": 1001, "productId": 2, "ctag": "2", "productName": "풀무원 유부초밥", "quantity": 1, "gmv": 6490, "commission": 195},
        ]
        tracker_state = {"month": "202612", "month_milestone_step": 2, "notified_order_hashes": ["already_seen"]}
        saved_defer = []
        with patch.object(push_deals, "datetime", FakeDec8Datetime), \
             patch.object(push_deals.coupang_api, "get_order_report", return_value={"rCode": "0", "data": new_orders}), \
             patch.object(push_deals.coupang_api, "get_commission_report", return_value={
                 "rCode": "0",
                 "data": [
                     {"date": "20261206", "click": 70, "order": 15, "gmv": 220300, "commission": 6617},
                     {"date": "20261207", "click": 51, "order": 4, "gmv": 53420, "commission": 1606},
                 ],
             }), \
             patch.object(push_deals, "load_sales_tracker", return_value=dict(tracker_state)), \
             patch.object(push_deals, "save_sales_tracker", side_effect=lambda st: saved_defer.append(dict(st))), \
             patch.object(push_deals, "lookup_link_sources_by_product_ids", return_value={}), \
             patch.object(push_deals, "ADMIN_CHAT_ID", "999001"), \
             patch.object(push_deals, "REPORT_CHANNEL_ID", ""), \
             patch.object(push_deals, "send_telegram", return_value=True) as mock_send_defer:
            push_deals.check_and_notify_sales()
        mock_send_defer.assert_not_called()
        self.assertEqual(len(saved_defer), 1)
        self.assertEqual(saved_defer[0]["pending_batch"]["reason"], "incomplete_vs_comm")

        stale_state = {
            **tracker_state,
            "pending_batch": {
                **saved_defer[0]["pending_batch"],
                "first_seen_at": "2026-12-08T11:00:00+09:00",
                "last_changed_at": "2026-12-08T11:00:00+09:00",
            },
        }
        with patch.object(push_deals, "datetime", FakeDec8Datetime), \
             patch.object(push_deals.coupang_api, "get_order_report", return_value={"rCode": "0", "data": new_orders}), \
             patch.object(push_deals.coupang_api, "get_commission_report", return_value={
                 "rCode": "0",
                 "data": [
                     {"date": "20261206", "click": 70, "order": 15, "gmv": 220300, "commission": 6617},
                     {"date": "20261207", "click": 51, "order": 4, "gmv": 53420, "commission": 1606},
                 ],
             }), \
             patch.object(push_deals, "load_sales_tracker", return_value=stale_state), \
             patch.object(push_deals, "save_sales_tracker"), \
             patch.object(push_deals, "lookup_link_sources_by_product_ids", return_value={}), \
             patch.object(push_deals, "ADMIN_CHAT_ID", "999001"), \
             patch.object(push_deals, "REPORT_CHANNEL_ID", ""), \
             patch.object(push_deals, "send_telegram", return_value=True) as mock_send_ord:
            push_deals.check_and_notify_sales()
        order_texts = [c.kwargs["text"] for c in mock_send_ord.call_args_list]
        ord_txt = next(t for t in order_texts if "새 주문 집계" in t)
        self.assertIn("<b>쿠팡 새 주문 집계</b> (+1품목 · <b>6,490원</b> / 수익 <b>+195원</b>)", ord_txt)
        self.assertIn("• 이번 집계: <b>6,490원</b> (수익 <b>+195원</b>)", ord_txt)
        self.assertNotIn("방금 추가", ord_txt)
        self.assertIn("📊 <b>12/07 하루 합계</b>: 4건 · <b>53,420원</b> (수익 <b>1,606원</b> · 클릭 51)", ord_txt)
        self.assertIn(
            "🗓️ <b>12월 누적</b>:",
            ord_txt,
        )
        self.assertIn("직전 대비 <b>+53,420원 / +1,606원</b>", ord_txt)

    def test_sales_alert_and_daily_report_show_full_latest_day_items_and_trigger_deal(self):
        from datetime import datetime as real_datetime
        import push_deals

        class FakeDec9NightDatetime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime(2026, 12, 9, 23, 5, tzinfo=tz)

        dec8_orders = [
            {
                "date": "20261208",
                "orderId": 2001 + i,
                "productId": str(30000 + i),
                "ctag": str(30000 + i) if i == 0 else "191600841",
                "productName": f"테스트 판매상품 {i:02d}",
                "categoryName": "생활용품",
                "quantity": 1,
                "gmv": 35000 - i * 2000,
                "commission": max(30, (35000 - i * 2000) * 3 // 100),
            }
            for i in range(15)
        ]
        dec7_orders = [
            {
                "date": "20261207",
                "orderId": 1901,
                "productId": "8801",
                "ctag": "111268993",
                "productName": "코멧 니트릴장갑 블랙",
                "categoryName": "생활용품",
                "quantity": 1,
                "gmv": 25990,
                "commission": 780,
            },
            {
                "date": "20261207",
                "orderId": 1902,
                "productId": "8802",
                "ctag": "111268993",
                "productName": "풀무원 유부초밥",
                "categoryName": "식품",
                "quantity": 2,
                "gmv": 6490,
                "commission": 195,
            },
        ]
        ctag_sources = {
            "30000": {"source": "arca", "title": "테스트 판매상품 00"},
            "191600841": {"source": "arca", "title": "오리온 돌아온 썬 핫스파이시, 80g, 4개"},
            "111268993": {"source": "arca", "title": "코멧 생수"},
        }

        # 1) 새 주문 집계 알림: 12/08 15건 전체(20건 상한 내) + 금액 내림차순 + 경유/직접구매 힌트 표시 (단일 일자 전체 시 중복 합계줄 생략)
        tracker_state = {"month": "202612", "month_milestone_step": 4, "notified_order_hashes": ["already_seen"]}
        with patch.object(push_deals, "datetime", FakeDec9NightDatetime), \
             patch.object(push_deals, "SALES_BATCH_QUIET_SECONDS", 0), \
             patch.object(push_deals.coupang_api, "get_order_report", return_value={"rCode": "0", "data": dec8_orders}), \
             patch.object(push_deals.coupang_api, "get_commission_report", return_value={
                 "rCode": "0",
                 "data": [{"date": "20261208", "click": 30, "order": 12, "gmv": 315000, "commission": 9450}],
             }), \
             patch.object(push_deals, "load_sales_tracker", return_value=tracker_state), \
             patch.object(push_deals, "save_sales_tracker"), \
             patch.object(push_deals, "lookup_link_sources_by_product_ids", return_value=ctag_sources), \
             patch.object(push_deals, "ADMIN_CHAT_ID", "999001"), \
             patch.object(push_deals, "REPORT_CHANNEL_ID", ""), \
             patch.object(push_deals, "send_telegram", return_value=True) as mock_send_ord:
            push_deals.check_and_notify_sales()
        ord_txt = next(c.kwargs["text"] for c in mock_send_ord.call_args_list if "새 주문 집계" in c.kwargs["text"])
        self.assertNotIn("외 10건 추가", ord_txt)
        self.assertNotIn("방금 추가", ord_txt)
        self.assertNotIn("이번 집계", ord_txt)
        self.assertIn("12/08 하루 합계", ord_txt)
        for i in range(15):
            self.assertIn(f"테스트 판매상품 {i:02d}", ord_txt)
        self.assertIn("12/08 · 직접", ord_txt)
        self.assertIn("12/08 · 간접</b> <i>(유입: 오리온 돌아온 썬", ord_txt)
        self.assertNotIn(" x1", ord_txt)
        self.assertEqual(push_deals._clean_short_order_name("코멧 컴포트 컬러 마스크 새부리형 중형 (50매입, 화이트)", 24), "코멧 컴포트 컬러 마스크 새부리형 중형…")
        self.assertIn("테스트 판매상품 00", ord_txt)
        self.assertIn("테스트 판매상품 14", ord_txt)

        # 2) 밤 23시 일일 결산: [12/08 판매 품목 전체] 15건 전부 노출, 최근 7일·이전 일자 주문 미노출
        comm_rows = [
            {"date": "20261207", "subId": "", "click": 51, "order": 2, "cancel": 0, "gmv": 32480, "commission": 975},
            {"date": "20261208", "subId": "", "click": 30, "order": 12, "cancel": 0, "gmv": 315000, "commission": 9450},
        ]
        with patch.object(push_deals, "datetime", FakeDec9NightDatetime), \
             patch.object(push_deals.sys, "argv", ["push_deals.py", "--force-report"]), \
             patch.object(push_deals.coupang_api, "get_commission_report", return_value={"data": comm_rows}), \
             patch.object(push_deals.coupang_api, "get_order_report", return_value={"data": dec7_orders + dec8_orders}), \
             patch.object(push_deals.coupang_api, "get_click_report", return_value={"data": []}), \
             patch.object(push_deals, "lookup_link_sources_by_product_ids", return_value=ctag_sources), \
             patch.object(push_deals, "fetch_channel_member_stats", return_value=None), \
             patch.object(push_deals, "fetch_today_published_count", return_value=None), \
             patch.object(push_deals, "load_post_quota", return_value={}), \
             patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "ADMIN_CHAT_ID", "999001"), \
             patch.object(push_deals, "send_telegram", return_value=True) as mock_send_rep:
            res = push_deals.run_daily_report_if_night(set())
        self.assertEqual(res, 1)
        rep_txt = mock_send_rep.call_args.kwargs["text"]
        self.assertLessEqual(len(rep_txt), 4096)
        self.assertIn("🧾 <b>[12/08 판매 품목 전체]</b>", rep_txt)
        idx_latest = rep_txt.index("[12/08 판매 품목 전체]")
        idx_chan = rep_txt.index("채널별 분리 집계")
        self.assertLess(idx_latest, idx_chan)
        latest_part = rep_txt[idx_latest:idx_chan]
        for i in range(15):
            self.assertIn(f"테스트 판매상품 {i:02d}", latest_part)
        self.assertIn(" · 간(오리온 돌아온 썬)", latest_part)
        self.assertIn(" · 직", latest_part)
        for hidden in ("최근 7일", "[최근 7일 주문 품목]", "실제 잘 팔린 품목", "코멧 니트릴장갑 블랙", "풀무원 유부초밥"):
            self.assertNotIn(hidden, rep_txt)

    def test_sales_alert_batches_partial_coupang_settlement_into_single_message(self):
        from datetime import datetime as real_datetime
        import json
        import push_deals

        dec22_partial = [
            {"date": "20261222", "orderId": 8835329185684262, "productId": 7167674146, "ctag": "9052582961", "productName": "율고 자연을 담은 시간 순한 새치 염색샴푸", "quantity": 1, "gmv": 27720, "commission": 832},
            {"date": "20261222", "orderId": 8655327706982592, "productId": 1258945808, "ctag": "9052582961", "productName": "곰곰 소중한 우리쌀 밥", "quantity": 2, "gmv": 19990, "commission": 600},
        ]
        dec22_full = dec22_partial + [
            {"date": "20261222", "orderId": 8835329903526417, "productId": 9052582961, "ctag": "9052582961", "productName": "오뚜기 맛있는 오뚜기밥", "quantity": 10, "gmv": 50000, "commission": 1500},
            {"date": "20261222", "orderId": 8245327929730752, "productId": 9716531366, "ctag": "9716531366", "productName": "온종일화롯불 포켓형 핫팩", "quantity": 4, "gmv": 13500, "commission": 405},
            {"date": "20261222", "orderId": 8325328189404181, "productId": 8290454136, "ctag": "8290454136", "productName": "롯데제과 몽쉘 카카오 생크림 케이크", "quantity": 1, "gmv": 3600, "commission": 108},
        ]
        comm_rows = [
            {"date": "20261201", "click": 412, "order": 62, "gmv": 717370, "commission": 21549},
            {"date": "20261222", "click": 14, "order": 5, "gmv": 114810, "commission": 3445},
        ]

        def make_dt(minute: int):
            class FakeDt(real_datetime):
                @classmethod
                def now(cls, tz=None):
                    return real_datetime(2026, 12, 23, 12, minute, tzinfo=tz)
            return FakeDt

        # 시나리오 1: 12:26(2/5건) -> 12:31(5/5건, 변동직후) -> 12:36(5분경과) -> 12:41(10분경과, 단 1회 합본 + 마일스톤)
        state = {"month": "202612", "month_milestone_step": 7, "notified_order_hashes": ["a" * 64]}
        def save_state(st):
            nonlocal state
            state = json.loads(json.dumps(st))

        def run_at(minute: int, order_rows, demand_obj=None):
            with patch.object(push_deals, "datetime", make_dt(minute)), \
                 patch.object(push_deals, "_RUN_DEMAND", demand_obj), \
                 patch.object(push_deals.coupang_api, "get_order_report", return_value={"rCode": "0", "data": order_rows}) as mock_ord, \
                 patch.object(push_deals.coupang_api, "get_commission_report", return_value={"rCode": "0", "data": comm_rows}), \
                 patch.object(push_deals, "load_sales_tracker", side_effect=lambda: json.loads(json.dumps(state))), \
                 patch.object(push_deals, "save_sales_tracker", side_effect=save_state), \
                 patch.object(push_deals, "lookup_link_sources_by_product_ids", return_value={}), \
                 patch.object(push_deals, "ADMIN_CHAT_ID", "999001"), \
                 patch.object(push_deals, "REPORT_CHANNEL_ID", ""), \
                 patch.object(push_deals, "send_telegram", return_value=True) as mock_send:
                push_deals.check_and_notify_sales()
            return [c.kwargs["text"] for c in mock_send.call_args_list], mock_ord.call_count

        msgs_26, _ = run_at(26, dec22_partial)
        self.assertEqual(msgs_26, [])
        self.assertEqual(state["pending_batch"]["reason"], "incomplete_vs_comm")
        dumped_state = json.dumps(state, ensure_ascii=False)
        self.assertNotIn("8835329185684262", dumped_state)
        self.assertNotIn("율고", dumped_state)
        self.assertEqual(state["month_milestone_step"], 7)

        msgs_31, _ = run_at(31, dec22_full)
        self.assertEqual(msgs_31, [])
        self.assertEqual(state["pending_batch"]["reason"], "stabilizing")

        msgs_36, _ = run_at(36, dec22_full)
        self.assertEqual(msgs_36, [])

        msgs_41, _ = run_at(41, dec22_full)
        self.assertEqual(len(msgs_41), 2)
        ord_txt, mile_txt = msgs_41
        self.assertIn("(+5품목", ord_txt)
        for name in ("율고", "곰곰", "오뚜기밥", "핫팩", "몽쉘"):
            self.assertIn(name, ord_txt)
        self.assertNotIn("방금 추가", ord_txt)
        self.assertNotIn("이번 집계", ord_txt)
        self.assertIn("📊 <b>12/22 하루 합계</b>: 5건 · <b>114,810원</b>", ord_txt)
        self.assertIn("800,000원", mile_txt)
        self.assertIsNone(state.get("pending_batch"))
        self.assertEqual(state["month_milestone_step"], 8)

        # 시나리오 2: _RUN_DEMAND.orders 캐시가 2건만 들고 있어도 commission 5건보다 적으면 1회 즉시 재조회
        state = {"month": "202612", "month_milestone_step": 7, "notified_order_hashes": ["a" * 64]}
        stale_demand = push_deals._RunDemand(real_datetime(2026, 12, 23, 12, 26, tzinfo=push_deals.KST))
        stale_demand.orders = dec22_partial
        msgs_cached, ord_calls = run_at(26, dec22_full, demand_obj=stale_demand)
        self.assertEqual(msgs_cached, [])
        self.assertEqual(ord_calls, 1)
        self.assertEqual(state["pending_batch"]["reason"], "stabilizing")

        # 시나리오 3: 35분 최대 대기 초과 시 commission보다 적어도 누락 없이 발송 및 대기 해제
        state = {
            "month": "202612",
            "month_milestone_step": 7,
            "notified_order_hashes": ["a" * 64],
            "pending_batch": {
                "sig": "b" * 32,
                "first_seen_at": "2026-12-23T11:45:00+09:00",
                "last_changed_at": "2026-12-23T11:45:00+09:00",
                "reason": "incomplete_vs_comm",
            },
        }
        msgs_max, _ = run_at(21, dec22_partial)
        self.assertEqual(len(msgs_max), 2)
        self.assertIn("(+2품목", msgs_max[0])
        self.assertIn("이번 집계: <b>47,710원</b>", msgs_max[0])
        self.assertIsNone(state.get("pending_batch"))
        self.assertEqual(state["month_milestone_step"], 8)


class TestFailoverClientStateAndHealth(unittest.TestCase):
    def setUp(self) -> None:
        self._env_backup = {
            "CLICK_TRACKER_BASE_URL": os.environ.get("CLICK_TRACKER_BASE_URL"),
            "CLICK_TRACKER_API_KEY": os.environ.get("CLICK_TRACKER_API_KEY"),
        }
        os.environ.pop("CLICK_TRACKER_BASE_URL", None)
        os.environ.pop("CLICK_TRACKER_API_KEY", None)

    def tearDown(self) -> None:
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_runner_heartbeat_failover_and_toss_sales_state_helpers(self):
        # 미설정 시 fail-soft
        self.assertFalse(click_tracker.send_runner_heartbeat({"runner": "kr", "ok": True}))
        self.assertEqual(click_tracker.fetch_failover_state(), {})
        self.assertEqual(click_tracker.fetch_toss_sales_state(), {})
        self.assertFalse(click_tracker.save_toss_sales_state({"last_daily_report_date": "20261230"}))

        os.environ["CLICK_TRACKER_BASE_URL"] = "https://hotpang-click.example.workers.dev/"
        os.environ["CLICK_TRACKER_API_KEY"] = "secret-key"

        ok_hb = MagicMock(status_code=200)
        ok_hb.json.return_value = {"ok": True}
        with patch.object(click_tracker.requests, "post", return_value=ok_hb) as mock_post:
            self.assertTrue(click_tracker.send_runner_heartbeat({"runner": "kr", "ok": True, "queue_waiting": 1}))
        self.assertEqual(mock_post.call_args.args[0], "https://hotpang-click.example.workers.dev/api/runner/heartbeat")
        self.assertEqual(mock_post.call_args.kwargs["headers"]["Authorization"], "Bearer secret-key")

        with patch.object(click_tracker.requests, "post", side_effect=RuntimeError("boom")):
            self.assertFalse(click_tracker.send_runner_heartbeat({"runner": "kr"}))
        with patch.object(click_tracker.requests, "post", return_value=MagicMock(status_code=502)):
            self.assertFalse(click_tracker.send_runner_heartbeat({"runner": "kr"}))

        fo_payload = {
            "ok": True,
            "kr_failover_active": True,
            "stale_minutes": 62,
            "d1_toss_counts": {"today_sent": 4, "night_sent": 1, "last_ts": 1000, "slot_counts": {"09": 2}},
        }
        ok_fo = MagicMock(status_code=200)
        ok_fo.json.return_value = fo_payload
        with patch.object(click_tracker.requests, "get", return_value=ok_fo) as mock_get:
            self.assertEqual(click_tracker.fetch_failover_state(), fo_payload)
        self.assertEqual(mock_get.call_args.args[0], "https://hotpang-click.example.workers.dev/api/runner/failover")
        with patch.object(click_tracker.requests, "get", side_effect=OSError("down")):
            self.assertEqual(click_tracker.fetch_failover_state(), {})

        ok_ts = MagicMock(status_code=200)
        ok_ts.json.return_value = {"ok": True, "state": {"last_daily_report_date": "20261230", "hashes": ["abc"]}}
        with patch.object(click_tracker.requests, "get", return_value=ok_ts) as mock_get:
            self.assertEqual(
                click_tracker.fetch_toss_sales_state(),
                {"last_daily_report_date": "20261230", "hashes": ["abc"]},
            )
        self.assertEqual(mock_get.call_args.args[0], "https://hotpang-click.example.workers.dev/api/toss/sales/state")
        with patch.object(click_tracker.requests, "post", return_value=ok_hb) as mock_post:
            self.assertTrue(click_tracker.save_toss_sales_state({"hashes": ["abc"]}))
        self.assertEqual(mock_post.call_args.args[0], "https://hotpang-click.example.workers.dev/api/toss/sales/state")
        self.assertFalse(click_tracker.save_toss_sales_state("not-a-dict"))  # type: ignore[arg-type]

    def test_fetch_published_deal_history_separates_toss_and_coupang_pids(self):
        os.environ["CLICK_TRACKER_BASE_URL"] = "https://hotpang-click.example.workers.dev"
        os.environ["CLICK_TRACKER_API_KEY"] = "secret-key"

        resp = MagicMock(status_code=200)
        resp.json.return_value = {
            "ok": True,
            "items": [
                {"deal_id": "arca_100", "product_id": "12345", "posted_day": "20261230", "mall": "coupang"},
                {"deal_id": "ppom_101", "product_id": "67890", "posted_day": "20261230"},
                {"deal_id": "toss_arca_200", "product_id": "12345", "posted_day": "20261230"},
                {"deal_id": "custom_201", "product_id": "55555", "posted_day": "20261230", "mall": "toss"},
            ],
        }
        with patch.object(click_tracker.requests, "get", return_value=resp):
            deals, marks = click_tracker.fetch_published_deal_history(hours=336)
        self.assertEqual(deals, {"arca_100", "ppom_101", "toss_arca_200", "custom_201"})
        self.assertEqual(
            marks,
            {
                "cp_prod_12345_20261230",
                "cp_prod_67890_20261230",
                "toss_prod_12345_20261230",
                "toss_prod_55555_20261230",
            },
        )

    def test_deal_pusher_ci_state_accepts_optional_toss_quota_fields(self):
        import deal_pusher_ci_state as ci_state

        legacy = {"date": "20261230", "community_sent": 2, "flushed_slots": ["10"]}
        ci_state._quota_valid(legacy)

        with_toss = {
            **legacy,
            "toss_sent": 5,
            "toss_night_sent": 2,
            "last_toss_ts": 1700000000,
            "toss_slot_counts": {"09": 2, "23": 3},
        }
        ci_state._quota_valid(with_toss)

        for bad in (
            {**legacy, "toss_sent": -1},
            {**legacy, "toss_night_sent": "2"},
            {**legacy, "last_toss_ts": 12.5},
            {**legacy, "toss_slot_counts": ["bad"]},
            {**legacy, "toss_slot_counts": {"": 1}},
            {**legacy, "toss_slot_counts": {"09": -2}},
            {**legacy, "toss_slot_counts": {"09": True}},
        ):
            with self.assertRaises(ci_state.StateSyncError):
                ci_state._quota_valid(bad)

    def test_price_exchange_toss_keys_unit_metrics_legacy_migration_and_summaries(self):
        import gzip
        import hashlib
        import json
        import sqlite3
        from datetime import datetime, timedelta
        import price_exchange
        import price_history as ph

        now_dt = datetime(2026, 12, 30, 12, 0, tzinfo=ph.KST)
        with tempfile.TemporaryDirectory() as tmp:
            pc_path = os.path.join(tmp, "pc.db")
            gha_path = os.path.join(tmp, "gha.db")

            # 레거시 스키마(peer_prices 5컬럼, source_poll_state에 empty_streak/stale_streak 없음) 생성 후 마이그레이션 검증
            conn = sqlite3.connect(gha_path)
            conn.executescript("""
                CREATE TABLE peer_prices (
                    option_key TEXT NOT NULL,
                    shipping_type TEXT NOT NULL,
                    obs_date TEXT NOT NULL,
                    total_price INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    PRIMARY KEY (option_key, shipping_type, obs_date)
                ) WITHOUT ROWID;
                CREATE TABLE source_poll_state (
                    source TEXT PRIMARY KEY,
                    last_polled_at TEXT NOT NULL,
                    next_allowed_at TEXT NOT NULL,
                    ok_runs INTEGER NOT NULL DEFAULT 0,
                    fail_runs INTEGER NOT NULL DEFAULT 0,
                    block_events INTEGER NOT NULL DEFAULT 0,
                    blocked_since TEXT NOT NULL DEFAULT '',
                    last_status INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
            """)
            conn.close()

            pc = ph.PriceHistoryDB(pc_path)
            gha = ph.PriceHistoryDB(gha_path)

            # Toss option key + Coupang unit_bucket rows (3일 이상)
            for age in (1, 2, 3, 4, 5):
                pc.record_observation(
                    "toss:987654:cfg:sku", "987654", 19900, 19900,
                    shipping_type="free", source="toss_arca", now=now_dt - timedelta(days=age),
                )
            for idx in range(5):
                pc.record_observation(
                    f"pid:800{idx}:vid:1", f"800{idx}", 10000, 10000,
                    shipping_type="free", source="catbest_shadow",
                    metric_type="per_100ml", metric_value=40.0 + idx, unit_bucket="water",
                    now=now_dt - timedelta(days=1),
                )
            # 로컬에도 동일 option_key/obs_date 및 3일 이력 추가
            for age in (1, 2, 3):
                gha.record_observation(
                    "pid:8000:vid:1", "8000", 10000, 10000,
                    shipping_type="free", source="catbest_shadow",
                    metric_type="per_100ml", metric_value=39.0, unit_bucket="water",
                    now=now_dt - timedelta(days=age),
                )

            data, count = price_exchange.export_prices(pc, "pc", now_dt.date())
            self.assertEqual(count, 10)
            decoded = json.loads(gzip.decompress(data))[2]
            toss_rows = [r for r in decoded if r[0] == "toss:987654:cfg:sku"]
            self.assertEqual(len(toss_rows), 5)
            self.assertEqual(len(toss_rows[0]), 5)
            unit_rows = [r for r in decoded if r[0].startswith("pid:800")]
            self.assertEqual(len(unit_rows[0]), 8)
            self.assertEqual(unit_rows[0][5:], ["per_100ml", 40.0, "water"])

            digest = hashlib.sha256(data).hexdigest()
            self.assertEqual(price_exchange.import_prices(gha, "pc", now_dt.date(), data, digest), 10)

            # get_unit_bucket_stats: local(1개 옵션, 39.0) + peer(4개 신규 옵션, 41..44) => 5개 옵션 통합
            u_stats = gha.get_unit_bucket_stats("water", "per_100ml", min_samples=5, now=now_dt)
            self.assertIsNotNone(u_stats)
            self.assertEqual(u_stats["sample_count"], 5)
            self.assertEqual(u_stats["p50"], 42.0)

            # 구버전 5필드 아카이브도 정상 import
            old_payload = gzip.compress(
                json.dumps([1, "pc", [["pid:777:vid:1", "free", now_dt.date().isoformat(), 15000, "arca"]]]).encode()
            )
            self.assertEqual(
                price_exchange.import_prices(gha, "pc", now_dt.date(), old_payload, hashlib.sha256(old_payload).hexdigest()),
                1,
            )

            # comparison_baseline_summary 검증
            summary = gha.comparison_baseline_summary(days=30, now=now_dt)
            self.assertEqual(summary["price_observations"]["ge_3d"], 1)
            self.assertEqual(summary["price_observations"]["ge_5d"], 0)
            # old_payload import가 peer_prices를 교체했으므로 재적재 후 toss 5d 반영 확인
            price_exchange.import_prices(gha, "pc", now_dt.date(), data, digest)
            summary2 = gha.comparison_baseline_summary(days=30, now=now_dt)
            self.assertEqual(summary2["peer_prices"]["ge_3d"], 1)
            self.assertEqual(summary2["peer_prices"]["ge_5d"], 1)
            self.assertEqual(summary2["comparison_prices"]["ge_3d"], 2)
            self.assertEqual(summary2["comparison_prices"]["ge_5d"], 1)

            # source_poll_state empty_streak / stale_streak 검증
            st1 = gha.record_source_poll_result("dealbago", ok=True, empty=True, stale=False, now=now_dt)
            self.assertEqual((st1["empty_streak"], st1["stale_streak"]), (1, 0))
            st2 = gha.record_source_poll_result("dealbago", ok=True, empty=True, stale=True, now=now_dt)
            self.assertEqual((st2["empty_streak"], st2["stale_streak"]), (2, 1))
            st3 = gha.record_source_poll_result("dealbago", ok=True, empty=False, stale=False, now=now_dt)
            self.assertEqual((st3["empty_streak"], st3["stale_streak"]), (0, 0))
            got_st = gha.get_source_poll_state("dealbago", now=now_dt)
            self.assertEqual((got_st["empty_streak"], got_st["stale_streak"]), (0, 0))

    def test_enuri_market_health_telemetry_and_warnings(self):
        import enuri_market

        enuri_market.reset_run_state()
        ok_html = (
            'self.__next_f.push([1,"\\"initProductList\\":{\\"items\\":[{\\"id\\":\\"1\\",\\"type\\":\\"model\\",'
            '\\"name\\":\\"로지텍 G102 마우스\\",\\"priceInfo\\":{\\"price\\":\\"20000\\"},\\"mallCount\\":15},'
            '{\\"id\\":\\"2\\",\\"type\\":\\"model\\",\\"name\\":\\"로지텍 G102 마우스\\",\\"priceInfo\\":{\\"price\\":\\"21000\\"},\\"mallCount\\":12}]}"])'
        )
        res = enuri_market.query_enuri_market("로지텍 G102 마우스", 15000, fetch=lambda _q: (200, ok_html))
        self.assertTrue(res.get("is_strong_market_deal"))

        with self.assertLogs(enuri_market.logger, level="WARNING") as cm_redesign:
            empty_res = enuri_market.query_enuri_market("삼성전자 모니터", 200000, fetch=lambda _q: (200, "<html>no flight</html>"))
        self.assertEqual(empty_res, {})
        self.assertTrue(any("initProductList" in line for line in cm_redesign.output))

        with self.assertLogs(enuri_market.logger, level="WARNING") as cm_blk:
            blk_res = enuri_market.query_enuri_market("애플 에어팟", 200000, fetch=lambda _q: (403, ""))
        self.assertEqual(blk_res, {})
        self.assertTrue(any("403" in line for line in cm_blk.output))

        health = enuri_market.get_run_health()
        self.assertEqual(health["calls"], 3)
        self.assertEqual(health["parsed"], 1)
        self.assertEqual(health["blocked"], 1)
        self.assertTrue(health["blocked_flag"])
        self.assertEqual(health["redesign_hits"], 1)
        self.assertEqual(health["empty_streak"], 2)

        enuri_market.reset_run_budget(5)
        health_after_budget = enuri_market.get_run_health()
        self.assertTrue(health_after_budget["blocked_flag"])
        self.assertEqual(health_after_budget["calls"], 3)
        enuri_market.reset_run_state()
        self.assertEqual(enuri_market.get_run_health()["calls"], 0)
        self.assertFalse(enuri_market.get_run_health()["blocked_flag"])

    def test_it_market_verify_skip_lowchart(self):
        from datetime import datetime
        import it_market
        import price_history as ph

        now_dt = datetime(2026, 12, 30, 12, 0, tzinfo=ph.KST)
        with patch.object(it_market, "external_snapshot", side_effect=RuntimeError("dealbago down")), \
             patch.object(it_market, "lowchart_snapshot", side_effect=AssertionError("lowchart must be skipped")) as mock_lc:
            proof, reason = it_market.verify(
                None,
                "pid:12345:vid:67890",
                "11111",
                "wow_free",
                199000,
                now_dt,
                lambda _u: b"",
                require_quote=True,
                skip_lowchart=True,
            )
        mock_lc.assert_not_called()
        self.assertEqual(proof, {})
        self.assertEqual(reason, "it_lookup")


if __name__ == "__main__":
    unittest.main()
