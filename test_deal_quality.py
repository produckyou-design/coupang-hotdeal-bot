"""deal_quality·channel_performance·단가 중복·실측 배지·알림 제외어 회귀 테스트."""

import hashlib
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ["DEAL_PUSHER_LOG_FILE"] = ""

import channel_performance
import click_tracker
import deal_quality
import flyer_renderer
import growth_studio
import price_exchange
import price_history
import push_deals
from price_history import KST, PriceHistoryDB


class DealQualityUnitTests(unittest.TestCase):
    def test_headline_cleans_spec_examples_and_truncates_plus(self):
        cases = [
            ("못말리는신짱 당을 줄인 신짱 300g 2개", "못말리는신짱 당을 줄인 신짱 300g 2개"),
            ("지역별 상이) 연세우유 전용목장 흰우유 900ml 2개", "연세우유 전용목장 흰우유 900ml 2개"),
            ("로켓프레시)필라델피아 크림치즈 24개", "필라델피아 크림치즈 24개"),
            ("곰곰 논산 GAP 킹스베리 딸기 (XL) 550g", "곰곰 논산 GAP 킹스베리 딸기 550g"),
            ("유한락스 유한양행 폼스프레이 욕실용 세정제 900ml 2개", "유한락스 폼스프레이 욕실용 세정제 900ml 2개"),
            ("오브린 탁상용 디지털 시계 무소음 탁상시계, 화이트", "오브린 탁상용 디지털 시계 무소음 화이트"),
            ("마루코메 요리정의 맛 모듬 파 + 두부 + 미역 + 유부 36개", "마루코메 요리정의 맛 모듬 36개"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                out = deal_quality.headline(raw)
                self.assertEqual(out, expected)
                self.assertLessEqual(len(out), 28)

        trimmed = deal_quality.headline("브랜드아주긴이름 프리미엄 무첨가 전용 300g 2개", limit=22)
        self.assertLessEqual(len(trimmed), 22)
        self.assertTrue(trimmed.endswith("300g 2개"))
        self.assertNotIn("전용", trimmed)

    def test_guide_variants_and_compact(self):
        item = {"sale_price": 3290, "shipping_label": "무료배송"}
        self.assertEqual(
            deal_quality.guide(item, "쿠폰적용가"),
            "💡 상품 페이지 [쿠폰받기] → 결제창에서 3,290원 확인",
        )
        self.assertEqual(
            deal_quality.guide({"sale_price": 11940, "shipping_label": "와우 무료배송"}, "와우전용가"),
            "💡 와우 회원가입니다. 비회원 가격은 다를 수 있어요.",
        )
        self.assertEqual(
            deal_quality.guide({"sale_price": 3190, "shipping_label": "로켓와우 무료배송"}, "와우·쿠폰가"),
            "💡 와우 회원 로그인 → 상품 페이지 [쿠폰받기] → 결제창에서 3,190원 확인",
        )
        fresh = {"sale_price": 9970, "shipping_label": "로켓프레시 · 와우 15,000원 이상 무료배송"}
        self.assertEqual(
            deal_quality.guide(fresh, ""),
            "💡 프레시 상품은 할인 후 합계 15,000원 이상 주문 가능",
        )
        self.assertEqual(deal_quality.guide(item, ""), "")
        self.assertEqual(deal_quality.guide(item, "쿠폰적용가", compact=True), "")

    def test_checked_line_single_vs_batch_and_invalid(self):
        obs_ts = int(datetime(2026, 12, 21, 1, 30, tzinfo=KST).timestamp())
        batch_ts = int(datetime(2026, 12, 21, 18, 0, tzinfo=KST).timestamp())
        self.assertEqual(
            deal_quality.checked_line([{"observed_at": obs_ts, "batch_at": batch_ts}]),
            "확인 시각: 2026-12-21 01:30 KST (가격이 바뀌거나 품절될 수 있습니다)",
        )
        self.assertEqual(
            deal_quality.checked_line([{"observed_at": obs_ts, "batch_at": batch_ts}, {"observed_at": obs_ts}]),
            "확인 시각: 2026-12-21 18:00 KST (가격이 바뀌거나 품절될 수 있습니다)",
        )
        self.assertEqual(deal_quality.checked_line([]), "")
        self.assertEqual(deal_quality.checked_line([{"observed_at": 0}]), "")
        self.assertEqual(deal_quality.checked_line([{"observed_at": None}]), "")

    def test_hashtag_categories_priority_and_ambiguity(self):
        self.assertEqual(deal_quality.hashtag([{"clean_title": "롯데 빈츠 과자"}]), "#식품")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "유한락스 세정제"}]), "#생필품")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "필립스 드라이기"}]), "#가전")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "닥터지 선크림"}]), "#뷰티")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "하기스 기저귀"}]), "#유아")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "프리미엄 고양이모래"}]), "#반려")
        # 우선순위: 가전 > 식품, 반려 > 식품
        self.assertEqual(deal_quality.hashtag([{"clean_title": "전자동 커피머신"}]), "#가전")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "강아지 우유 200ml"}]), "#반려")
        # 혼합·미상 생략
        self.assertEqual(
            deal_quality.hashtag([{"clean_title": "롯데 빈츠 과자"}, {"clean_title": "유한락스 세정제"}]),
            "",
        )
        self.assertEqual(deal_quality.hashtag([{"clean_title": "무제 상품 A"}]), "")

    def test_proof_and_priority(self):
        today = datetime.now(KST).date().isoformat()
        tomorrow = (datetime.now(KST).date() + timedelta(days=1)).isoformat()
        self.assertEqual(deal_quality.proof({"review_count": 9, "rating_value": 4.9}), "")
        self.assertEqual(
            deal_quality.proof({"review_count": 95, "rating_value": 4.6, "verified_stock": 87, "verified_end_day": today}),
            "⭐4.6 · 리뷰 95건 · 재고 87개 · 오늘 마감",
        )
        self.assertEqual(
            deal_quality.proof({"review_count": 10, "rating_value": 4.5, "verified_stock": 100, "verified_end_day": tomorrow}),
            "⭐4.5 · 리뷰 10건",
        )
        self.assertEqual(deal_quality.proof({"verified_stock": 0}), "")

        low_score = deal_quality.priority({"discount_rate": 30, "review_count": 5, "rating_value": 5.0})
        self.assertAlmostEqual(low_score, 30.0, places=3)
        high_score = deal_quality.priority({
            "discount_rate": 30,
            "history_badge": "⚡ 30일 최저가!",
            "review_count": 10000,
            "rating_value": 4.8,
        })
        self.assertAlmostEqual(high_score, 30 + 20 + 20 + 5, places=3)

    def test_unit_offer_dedup_and_best_packs(self):
        now = 1_800_000_000.0
        base = {
            "clean_title": "오리온 포카칩 어니언맛, 66g, 4개",
            "sale_price": 3560,
            "shipping_fee": 0,
            "shipping_type": "conditional",
            "shipping_label": "로켓와우 무료배송",
            "price_condition": "",
            "discount_rate": 30,
        }
        pack5_same = dict(base, clean_title="오리온 포카칩 어니언맛, 66g, 5개", sale_price=4450)  # 890원/개
        pack5_drop3 = dict(pack5_same, sale_price=4300, discount_rate=33)  # 860원/개 (3.37%↓)
        pack5_half = dict(pack5_same, discount_rate=50)
        other_flavor = dict(pack5_same, clean_title="오리온 포카칩 오리지널맛, 66g, 5개")
        other_ship = dict(pack5_same, shipping_type="free", shipping_label="무료배송")
        other_cond = dict(pack5_same, price_condition="coupon")
        mixed = dict(base, clean_title="오리온 포카칩 어니언 + 오리지널 66g 4개")

        self.assertIsNone(deal_quality.unit_offer(mixed))
        self.assertIsNone(deal_quality.unit_offer(dict(base, clean_title="랜덤 스낵 66g 4개")))
        self.assertIsNone(deal_quality.unit_offer(dict(base, sale_price=500)))

        offer4 = deal_quality.unit_offer(base)
        self.assertIsNotNone(offer4)
        hist = [(*offer4, now - 3600)]
        self.assertTrue(deal_quality.duplicate(pack5_same, hist, now))
        self.assertFalse(deal_quality.duplicate(pack5_drop3, hist, now))
        self.assertFalse(deal_quality.duplicate(pack5_half, hist, now))
        self.assertFalse(deal_quality.duplicate(pack5_same, [(*offer4, now - 72 * 3600 - 1)], now))
        self.assertFalse(deal_quality.duplicate(other_flavor, hist, now))
        self.assertFalse(deal_quality.duplicate(other_ship, hist, now))
        self.assertFalse(deal_quality.duplicate(other_cond, hist, now))

        winners = deal_quality.best_packs([pack5_same, pack5_drop3, other_flavor])
        self.assertEqual(winners, [pack5_drop3, other_flavor])

        iso_recent = datetime.fromtimestamp(now - 600, KST).isoformat().replace("+09:00", "+09:00")
        iso_old = datetime.fromtimestamp(now - 73 * 3600, KST).isoformat()
        parsed = deal_quality.history_from_posts([
            dict(base, posted_at=iso_recent),
            dict(base, posted_at=iso_old),
            dict(base, posted_at="broken"),
        ], now)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0][0], offer4[0])

    def test_enrich_verified_samples_and_sparse_record_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = PriceHistoryDB(os.path.join(tmp, "ph.db"))
            now = datetime(2026, 12, 21, 12, 0, tzinfo=KST)
            key = "pid:1001:vid:2002"

            # 1) 5일/5회만 있으면 배지 차단 + 기존 최저 문구 제거
            for d in range(5):
                db.record_observation(
                    key, "1001", 10000 + d * 100, 10000 + d * 100,
                    shipping_type="free", source="arca", now=now - timedelta(days=d),
                )
            item = {
                "option_key": key, "shipping_type": "free", "obs_ship_type": "free",
                "sale_price": 10000, "shipping_fee": 0, "price_condition": "",
                "observed_low_label": "30일 최저가", "evidence_badge": "최저가!", "evidence_note": "최저 기록",
            }
            deal_quality.enrich(item, db, now)
            self.assertEqual(item["history_badge"], "")
            self.assertFalse(item["is_30d_low"])
            self.assertEqual(item["observed_low_label"], "")
            self.assertEqual(item["evidence_badge"], "")
            self.assertEqual(item["evidence_note"], "")

            # 2) 7일/10회 충족 시 ⚡ 7일 관측 최저가 부여
            for d in range(5, 7):
                db.record_observation(
                    key, "1001", 11000, 11000,
                    shipping_type="free", source="arca", now=now - timedelta(days=d),
                )
            for m in (1, 2, 3):
                db.record_observation(
                    key, "1001", 10500, 10500,
                    shipping_type="free", source="arca", now=now + timedelta(minutes=m * 5),
                )
            deal_quality.enrich(item, db, now)
            self.assertEqual(item["history_badge"], "⚡ 7일 관측 최저가")
            self.assertEqual(item["history_observed_days"], 7)
            self.assertTrue(item["is_30d_low"])
            self.assertIn("관측 최고 11,000원 · 7일 관측", item["history_proof"])

            # 3) 35일 이상이라도 관측이 2건뿐이면 역대가 금지
            sparse_key = "pid:1002:vid:2003"
            db.record_observation(
                sparse_key, "1002", 20000, 20000,
                shipping_type="free", source="arca", now=now - timedelta(days=35),
            )
            db.record_observation(
                sparse_key, "1002", 15000, 15000,
                shipping_type="free", source="arca", now=now,
            )
            sparse_item = {
                "option_key": sparse_key, "shipping_type": "free", "obs_ship_type": "free",
                "sale_price": 15000, "shipping_fee": 0, "price_condition": "",
            }
            deal_quality.enrich(sparse_item, db, now)
            self.assertEqual(sparse_item["history_badge"], "")
            self.assertFalse(sparse_item["is_30d_low"])

            # 4) 30일 이상 + 7일+ 관측 + 10회+ 표본이면 🏆 자체 관측 역대가
            rec_key = "pid:1003:vid:2004"
            for d in (35, 25, 20, 15, 10, 5, 1):
                db.record_observation(
                    rec_key, "1003", 20000 + d * 100, 20000 + d * 100,
                    shipping_type="free", source="arca", now=now - timedelta(days=d),
                )
            for m in (5, 10, 15):
                db.record_observation(
                    rec_key, "1003", 12000, 12000,
                    shipping_type="free", source="arca", now=now + timedelta(minutes=m),
                )
            rec_item = {
                "option_key": rec_key, "shipping_type": "free", "obs_ship_type": "free",
                "sale_price": 12000, "shipping_fee": 0, "price_condition": "",
            }
            deal_quality.enrich(rec_item, db, now)
            self.assertEqual(rec_item["history_badge"], "🏆 자체 관측 역대가 (8일)")
            self.assertEqual(rec_item["history_observed_days"], 8)
            self.assertFalse(rec_item["is_30d_low"])
            db.record_observation(
                rec_key, "1003", 12000, 12000,
                shipping_type="free", source="arca", now=now + timedelta(minutes=20),
            )
            deal_quality.enrich(rec_item, db, now)
            self.assertEqual(rec_item["history_badge"], "🏆 자체 관측 역대가 (8일)")
            self.assertTrue(rec_item["is_30d_low"])

            # 5) 쿠폰 조건 격리: 일반가 10회와 쿠폰가 1회는 서로 섞이지 않음
            coupon_item = dict(item, price_condition="coupon")
            deal_quality.enrich(coupon_item, db, now)
            self.assertEqual(coupon_item["history_badge"], "")

            # 6) 오늘 값이 이상치로 필터링되면 배지 미부여
            anom_key = "pid:1004:vid:2005"
            for d in range(1, 11):
                db.record_observation(
                    anom_key, "1004", 20000, 20000,
                    shipping_type="free", source="arca", now=now - timedelta(days=d),
                )
            db.record_observation(
                anom_key, "1004", 2000, 2000,
                shipping_type="free", source="arca", now=now,
            )
            anom_item = {
                "option_key": anom_key, "shipping_type": "free", "obs_ship_type": "free",
                "sale_price": 2000, "shipping_fee": 0, "price_condition": "",
            }
            deal_quality.enrich(anom_item, db, now)
            self.assertEqual(anom_item["history_badge"], "")

    def test_caption_format_overflow_and_growth_studio_compatibility(self):
        obs_ts = int(datetime(2026, 12, 21, 1, 30, tzinfo=KST).timestamp())
        posted_dt = datetime(2026, 12, 21, 1, 31, tzinfo=KST)
        binz = {
            "guide_v2": True,
            "clean_title": "롯데웰푸드 빈츠, 204g, 1개",
            "product_id": "123456",
            "option_key": "pid:123456:vid:654321",
            "category": "food",
            "source": "arca",
            "orig_price": 4924,
            "sale_price": 3290,
            "discount_rate": 33,
            "comparison_label": "3주 평균",
            "observed_days": 21,
            "shipping_fee": 0,
            "shipping_type": "free",
            "shipping_label": "무료배송",
            "price_condition": "coupon",
            "observed_at": obs_ts,
            "deeplink": "https://link.coupang.com/a/binzTest1",
            "history_badge": "",
            "history_proof": "",
        }
        caption, kb = flyer_renderer.format_flyer_caption_and_buttons([binz], include_bot_footer=True)
        self.assertIn("롯데웰푸드 빈츠 204g", caption)
        self.assertIn("💡 상품 페이지 [쿠폰받기] → 결제창에서 3,290원 확인", caption)
        self.assertIn("확인 시각: 2026-12-21 01:30 KST (가격이 바뀌거나 품절될 수 있습니다)", caption)
        self.assertIn("#식품", caption)
        self.assertEqual(caption.splitlines()[1], flyer_renderer.TOP_DISCLOSURE_HTML)
        self.assertEqual(caption.count(flyer_renderer.OFFICIAL_PARTNERS_DISCLOSURE), 1)
        self.assertIn("쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다.", caption)

        post = {
            "chat_id": "-1001",
            "message_id": 999,
            "posted_at": posted_dt.isoformat(),
            "all_closed": False,
            "caption": caption,
            "inline_kb": kb,
            "items": [binz],
        }
        self.assertIsNotNone(growth_studio.candidate(post, "-1001", posted_dt + timedelta(hours=1)))

        cap_over, _ = flyer_renderer.format_flyer_caption_and_buttons([binz], overflow_count=2)
        self.assertIn("<i>외 2건은 @HOTpang911 채널에서 확인하세요.</i>\n#식품\n", cap_over)


class ChannelPerformanceAndExchangeTests(unittest.TestCase):
    def test_channel_performance_views_and_update(self):
        html_page = """
        <div class="tgme_widget_message" data-post="HOTpang911/105">
          <span class="tgme_widget_message_views">1.2K</span>
        </div>
        <div class="tgme_widget_message" data-post="HOTpang911/104">
          <span class="tgme_widget_message_views">2M</span>
        </div>
        <div class="tgme_widget_message" data-post="HOTpang911/103">
          <span class="tgme_widget_message_views">45</span>
        </div>
        <div class="tgme_widget_message" data-post="HOTpang911/102">
          <span class="tgme_widget_message_views">bad</span>
        </div>
        """
        self.assertEqual(channel_performance.read_views(html_page), {105: 1200, 104: 2000000, 103: 45})

        pages = [
            MagicMock(content=b'<div class="tgme_widget_message" data-post="HOTpang911/200"><span class="tgme_widget_message_views">30</span></div>'),
            MagicMock(content=b'<div class="tgme_widget_message" data-post="HOTpang911/150"><span class="tgme_widget_message_views">40</span></div>'),
        ]
        for p in pages:
            p.raise_for_status.return_value = None
        with patch.object(channel_performance.requests, "get", side_effect=pages):
            self.assertEqual(channel_performance.views_for([150], pages=3), {200: 30, 150: 40})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = datetime(2026, 12, 21, 15, 0, tzinfo=KST)
            (root / "members.json").write_text(json.dumps({
                "days": {
                    "2026-12-20": 100,
                    "2026-12-18": 100,
                }
            }), encoding="utf-8")
            posts = [
                # 25시간 전 -> 24~26h 평균 포함, 주문 취소됨 -> 없음
                {"message_id": 501, "posted_at": (now - timedelta(hours=25)).isoformat(), "product_id": "111"},
                # 60시간 전 -> 평균 제외, 주문 일치
                {"message_id": 502, "posted_at": (now - timedelta(hours=60)).isoformat(), "product_id": "222"},
                # 조회 누락 -> 0으로 세지 않음
                {"message_id": 503, "posted_at": (now - timedelta(hours=25)).isoformat(), "product_id": "333"},
            ]

            def fake_orders(_now):
                orders = [
                    {"date": "20261220", "orderId": "o1", "productId": "111"},
                    {"date": "20261219", "orderId": "o2", "productId": "222"},
                ]
                cancels = [{"orderId": "o1", "productId": "111"}]
                return orders, cancels

            channel_performance.update(
                posts, fake_orders, now, root=root, fetch_views=lambda _ids: {501: 40, 502: 80}, force=True
            )
            md = (root / "performance.md").read_text(encoding="utf-8")
            self.assertIn("게시 후 24~26시간에 확인한 1개 글의 평균 조회 40.0회 · 평균 조회율 40.0%", md)
            self.assertIn("| [#501](https://t.me/HOTpang911/501) | 2026-12-20 | 25.0시간 | 40 | 40.0% | 집계 대기 |", md)
            self.assertIn("| [#502](https://t.me/HOTpang911/502) | 2026-12-19 | 60.0시간 | 80 | — | 일치 |", md)
            self.assertNotIn("#503", md)

    def test_click_tracker_excludes_and_published_products(self):
        alerts = [
            {"chat_id": "u1", "keyword": "opt:pid:111:vid:222", "exclude_terms": "매운맛", "paused": 0},
            {"chat_id": "u2", "keyword": "pid:111", "exclude_terms": "리퍼", "paused": 0},
            {"chat_id": "u3", "keyword": "pid:111", "exclude_terms": "", "paused": 0},
        ]
        matched = click_tracker.match_alerts_for_deal(
            "농심 신라면 매운맛 리퍼 20개",
            alerts,
            sale_price=10000,
            product_id="111",
            option_key="pid:111:vid:222",
        )
        self.assertEqual(list(matched.keys()), ["u3"])

        resp_ok = MagicMock(json=lambda: {"items": [{"message_id": 1, "clean_title": "테스트 2개"}]})
        resp_ok.raise_for_status.return_value = None
        with patch.object(click_tracker, "is_click_tracker_enabled", return_value=True), \
             patch.object(click_tracker, "_get_tracker_config", return_value=("https://example.invalid", "k")), \
             patch.object(click_tracker.requests, "get", return_value=resp_ok):
            self.assertEqual(len(click_tracker.published_products()), 1)

        with patch.object(click_tracker, "is_click_tracker_enabled", return_value=True), \
             patch.object(click_tracker, "_get_tracker_config", return_value=("https://example.invalid", "k")), \
             patch.object(click_tracker.requests, "get", side_effect=click_tracker.requests.Timeout("t")):
            self.assertEqual(click_tracker.published_products(), [])

    def test_price_exchange_preserves_older_peer_prices(self):
        with tempfile.TemporaryDirectory() as tmp:
            pc = PriceHistoryDB(os.path.join(tmp, "pc.db"))
            cloud = PriceHistoryDB(os.path.join(tmp, "cloud.db"))
            today = datetime(2026, 12, 20, tzinfo=KST)
            old_day = (today - timedelta(days=45)).date().isoformat()
            with cloud._connect() as conn:
                conn.execute(
                    "INSERT INTO peer_prices (option_key, shipping_type, obs_date, total_price, source) VALUES (?,?,?,?,?)",
                    ("pid:123:vid:456", "free", old_day, 15000, "arca"),
                )
            pc.record_observation("pid:123:vid:456", "123", 12000, 12000, shipping_type="free", source="arca", now=today - timedelta(days=2))
            data, count = price_exchange.export_prices(pc, "pc", today.date())
            self.assertEqual(count, 1)
            price_exchange.import_prices(cloud, "pc", today.date(), data, hashlib.sha256(data).hexdigest())
            with cloud._connect() as conn:
                days = [r[0] for r in conn.execute("SELECT obs_date FROM peer_prices ORDER BY obs_date")]
            self.assertEqual(days, [old_day, (today - timedelta(days=2)).date().isoformat()])


class PushDealsQualityIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = self._tmp.name
        self._orig = {
            "SEEN_FILE": push_deals.SEEN_FILE,
            "QUOTA_FILE": push_deals.QUOTA_FILE,
            "QUEUE_FILE": push_deals.QUEUE_FILE,
            "OCR_CACHE_FILE": push_deals.OCR_CACHE_FILE,
            "PRICE_DB_FILE": push_deals.PRICE_DB_FILE,
        }
        push_deals.SEEN_FILE = os.path.join(tmp, "seen.json")
        push_deals.QUOTA_FILE = os.path.join(tmp, "quota.json")
        push_deals.QUEUE_FILE = os.path.join(tmp, "queue.json")
        push_deals.OCR_CACHE_FILE = os.path.join(tmp, "ocr.json")
        push_deals.PRICE_DB_FILE = os.path.join(tmp, "ph.db")
        push_deals._PRICE_DB_CACHE.clear()
        push_deals._PACK_HISTORY.clear()
        push_deals._POSTED_PRODUCTS.clear()
        push_deals._RUN_BLOCKED_SOURCES.clear()

    def tearDown(self):
        push_deals._PRICE_DB_CACHE.clear()
        push_deals._PACK_HISTORY.clear()
        push_deals._POSTED_PRODUCTS.clear()
        push_deals._RUN_BLOCKED_SOURCES.clear()
        for k, v in self._orig.items():
            setattr(push_deals, k, v)
        self._tmp.cleanup()

    def test_silent_hours_and_bundle_notification_flag(self):
        self.assertTrue(push_deals._is_silent_channel_hours(datetime(2026, 12, 21, 23, 0, tzinfo=KST)))
        self.assertTrue(push_deals._is_silent_channel_hours(datetime(2026, 12, 21, 7, 59, tzinfo=KST)))
        self.assertFalse(push_deals._is_silent_channel_hours(datetime(2026, 12, 21, 8, 0, tzinfo=KST)))
        self.assertFalse(push_deals._is_silent_channel_hours(datetime(2026, 12, 21, 22, 59, tzinfo=KST)))

        calls = []
        base_item = {
            "deal_id": "d1", "product_id": "1", "option_key": "pid:1:vid:1", "source": "arca",
            "clean_title": "롯데 빈츠 과자 204g 1개", "orig_price": 5000, "sale_price": 3000,
            "discount_rate": 40, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송",
            "deeplink": "https://link.coupang.com/a/test1",
        }
        second_item = dict(base_item, deal_id="d2", product_id="2", option_key="pid:2:vid:2", clean_title="오리온 포카칩 66g 2개")
        quota = {"community_sent": 0, "goldbox_sent": 0}
        with patch.object(push_deals, "render_hotdeal_flyer", return_value=b"png"), \
             patch.object(push_deals, "format_flyer_caption_and_buttons", return_value=("CAP", [])), \
             patch.object(push_deals, "send_telegram_photo_bytes", side_effect=lambda *a, **kw: calls.append(kw) or True), \
             patch.object(push_deals, "_register_posted_batch"), \
             patch.object(push_deals, "_ensure_batch_price_history_points"):
            push_deals._send_and_record_flyer_batch([dict(base_item)], quota, cur_ts=time.time())
            push_deals._send_and_record_flyer_batch([dict(base_item), dict(second_item)], quota, cur_ts=time.time())
        self.assertNotIn("disable_notification", calls[0])
        self.assertIs(calls[1].get("disable_notification"), True)

    def test_solo_flyer_guarantees_guide_v2_and_observed_at(self):
        captured = []
        item = {
            "deal_id": "solo1", "product_id": "5001", "option_key": "pid:5001:vid:6001",
            "source": "lowchart", "clean_title": "연세우유 900ml 2개",
            "orig_price": 4900, "sale_price": 2200, "discount_rate": 55,
            "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송",
            "deeplink": "https://link.coupang.com/a/solo1",
        }
        with patch.object(push_deals, "_filter_d1_already_published", return_value=True), \
             patch.object(push_deals, "build_high_discount_solo_reason", return_value="반값"), \
             patch.object(push_deals, "_ensure_batch_price_history_points"), \
             patch.object(push_deals, "render_hotdeal_flyer", return_value=b"png"), \
             patch.object(push_deals, "format_flyer_caption_and_buttons", side_effect=lambda b, **_kw: captured.append(dict(b[0])) or ("CAP", [])), \
             patch.object(push_deals, "send_telegram_photo_bytes", return_value=True), \
             patch.object(push_deals, "_register_posted_batch"), \
             patch.object(push_deals, "save_seen"):
            status = push_deals._send_verified_solo_flyer(
                item, solo_mode="high_discount_solo", source_name="lowchart", deal_id="solo1",
                product_id="5001", option_key="pid:5001:vid:6001", total_price=2200, sale_price=2200,
                track="B", seen=set(), price_db=None,
            )
        self.assertEqual(status, "sent")
        self.assertTrue(captured[0]["guide_v2"])
        self.assertIsInstance(captured[0]["observed_at"], int)
        self.assertGreater(captured[0]["observed_at"], 0)

    def test_process_deal_copies_review_and_marks_duplicate_unit_seen(self):
        fq = []
        seen = set()
        quota = {"community_sent": 0, "goldbox_sent": 0, "high_discount_solo_sent": 0}
        gen_series = [
            {"date": (datetime.now(KST).date() - timedelta(days=i)).isoformat(), "price": 19000}
            for i in range(1, 15)
        ]
        detail_4 = {
            "coupang_url": "https://www.coupang.com/vp/products/222001?itemId=1&vendorItemId=2",
            "extracted_title": "오리온 포카칩 어니언맛, 66g, 4개",
            "extracted_price": 3560,
            "extracted_shipping": "로켓와우 무료배송",
            "body_text": "",
            "comparison_price": 6600,
            "comparison_label": "3주 평균",
            "baseline_source": "lowchart",
            "observed_min": 3560,
            "observed_max": 6800,
            "observed_days": 21,
            "review_count": 321,
            "rating_value": 4.8,
            "price_history_points": gen_series,
        }
        detail_5 = dict(
            detail_4,
            coupang_url="https://www.coupang.com/vp/products/222002?itemId=1&vendorItemId=3",
            extracted_title="오리온 포카칩 어니언맛, 66g, 5개",
            extracted_price=4450,
            comparison_price=8250,
        )
        with patch.object(push_deals.coupang_api, "create_verified_product_link", side_effect=lambda u, _s: "https://link.coupang.com/a/mock" + u[-1]), \
             patch.object(push_deals, "register_tracked_link", side_effect=lambda u, **_kw: u), \
             patch.object(push_deals, "_verify_community_shipping_via_api", return_value="ok"), \
             patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "is_quiet_hours", return_value=True):
            ok_first = push_deals.process_deal(
                {"id": "lowchart_222001_3560", "title": "오리온 포카칩 어니언맛, 66g, 4개", "link": "https://lowchart.com/p/222001", "votes": 0, "downvotes": 0, "comments": 0},
                lambda _u: detail_4,
                "lowchart",
                seen,
                flyer_queue=fq,
                quota=quota,
                ocr_cache={},
            )
            self.assertTrue(ok_first)
            self.assertEqual(len(fq), 1)
            self.assertEqual(fq[0]["review_count"], 321)
            self.assertAlmostEqual(fq[0]["rating_value"], 4.8, places=2)

            # 직전 게시 4개입과 동일 단가(890원/개)인 5개입 -> duplicate_unit 차단 + seen 등록
            push_deals._remember_packs([fq[0]])
            ok_dup = push_deals.process_deal(
                {"id": "lowchart_222002_4450", "title": "오리온 포카칩 어니언맛, 66g, 5개", "link": "https://lowchart.com/p/222002", "votes": 0, "downvotes": 0, "comments": 0},
                lambda _u: detail_5,
                "lowchart",
                seen,
                flyer_queue=fq,
                quota=quota,
                ocr_cache={},
            )
            self.assertFalse(ok_dup)
            self.assertIn("lowchart_222002_4450", seen)

    def test_prefix_mid_specs_and_expanded_hashtags(self):
        self.assertEqual(deal_quality.strip_prefix("지역별 상이) 연세우유 900ml 2개"), "연세우유 900ml 2개")
        self.assertEqual(deal_quality.strip_prefix("로켓프레시)필라델피아 크림치즈 24개"), "필라델피아 크림치즈 24개")
        self.assertEqual(deal_quality.strip_prefix("서울/경기) 한돈 등뼈"), "한돈 등뼈")
        self.assertEqual(deal_quality.strip_prefix("1) 번들 상품"), "1) 번들 상품")
        self.assertEqual(deal_quality.strip_prefix("바밤바 (냉동)"), "바밤바 (냉동)")

        self.assertEqual(deal_quality.headline("올가홀푸드 발아 보리차, 500g, 1개입, 1개"), "올가홀푸드 발아 보리차 500g")
        ziplock = deal_quality.headline("NIUFLY 두꺼운 슬라이더 지퍼백 3종 세트 60매 다회용 스탠딩 지퍼백")
        self.assertLessEqual(len(ziplock), 28)
        self.assertTrue(ziplock.endswith("60매"))
        babamba = deal_quality.headline("빙그레 바밤바 아이스크림 (냉동), 8개, 1개입, 70ml")
        self.assertEqual(babamba, "빙그레 바밤바 아이스크림 (냉동) 70ml 8개")

        self.assertEqual(deal_quality.hashtag([{"clean_title": "올가홀푸드 발아 보리차, 500g, 1개입, 1개"}]), "#식품")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "신지모루 45W GaN 초고속 충전기"}]), "#가전")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "다슈 포 맨 헤어왁스, 100ml"}]), "#뷰티")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "깨끗한나라 천연펄프 키친타올"}]), "#생필품")
        # 오분류 방지
        self.assertEqual(deal_quality.hashtag([{"clean_title": "브랜드 오리지널 패딩"}]), "")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "르까프 후드 바라클라바"}]), "")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "이몽 뜨왈드주이 엄마 턱받이 앞치마"}]), "")

        # 본문 1️⃣ 링크 줄과 버튼(캐시된 short_title 포함)에서 괄호 접두사 제거
        obs_ts = int(datetime(2026, 12, 21, 1, 30, tzinfo=KST).timestamp())
        for raw_title, cached_short, prefix in (
            ("지역별 상이) 연세우유 전용목장 흰우유 900ml 2개", "지역별 상이) 연세우유", "지역별 상이)"),
            ("로켓프레시)필라델피아 크림치즈 24개", "로켓프레시)필라델피아", "로켓프레시)"),
        ):
            item = {
                "guide_v2": True,
                "clean_title": raw_title,
                "short_title": cached_short,
                "orig_price": 10000,
                "sale_price": 5000,
                "discount_rate": 50,
                "comparison_label": "3주 평균",
                "shipping_fee": 0,
                "shipping_type": "free",
                "shipping_label": "무료배송",
                "observed_at": obs_ts,
                "deeplink": "https://link.coupang.com/a/prefixTest1",
            }
            cap, kb = flyer_renderer.format_flyer_caption_and_buttons([item], include_bot_footer=True)
            self.assertNotIn(prefix, cap)
            self.assertNotIn(prefix, kb[0][0]["text"])

    def test_persistent_keyword_dm_dedup_72h(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "dm.db")
            db = PriceHistoryDB(db_path)
            t0 = 1_800_000_000.0
            alerts = [{"id": 1, "chat_id": "777", "keyword": "포카칩", "keyword_norm": "포카칩", "paused": 0}]
            item4 = {
                "deal_id": "lc_1", "product_id": "101", "option_key": "pid:101:vid:1",
                "clean_title": "지역별 상이) 오리온 포카칩 어니언맛, 66g, 4개",
                "orig_price": 5100, "sale_price": 3560, "discount_rate": 30,
                "shipping_fee": 0, "shipping_type": "conditional", "shipping_label": "로켓와우 무료배송",
                "price_condition": "", "deeplink": "https://link.coupang.com/a/p4", "source": "lowchart",
            }
            item5_same = dict(
                item4, deal_id="lc_2", product_id="102", option_key="pid:102:vid:2",
                clean_title="오리온 포카칩 어니언맛, 66g, 5개", sale_price=4450, orig_price=6400, discount_rate=30,
            )
            item5_drop = dict(item5_same, deal_id="lc_3", sale_price=4300, discount_rate=33)
            item5_half = dict(item5_same, deal_id="lc_4", sale_price=4450, discount_rate=50)

            with patch.object(push_deals, "send_telegram", return_value=(True, 0, "")) as mock_tg, \
                 patch.object(push_deals, "record_alert_hits"):
                self.assertEqual(push_deals.notify_keyword_subscribers(item4, alerts=alerts, price_db=db, now_ts=t0), 1)
                self.assertNotIn("지역별 상이)", mock_tg.call_args.kwargs["text"])

            # DB를 새로 열어도 72시간 내 동일 단가(890원/개) 차단 유지
            db2 = PriceHistoryDB(db_path)
            with patch.object(push_deals, "send_telegram", return_value=(True, 0, "")) as mock_tg2, \
                 patch.object(push_deals, "record_alert_hits"):
                self.assertEqual(push_deals.notify_keyword_subscribers(item5_same, alerts=alerts, price_db=db2, now_ts=t0 + 3600), 0)
                mock_tg2.assert_not_called()
                # 72시간 경과 후 허용
                self.assertEqual(push_deals.notify_keyword_subscribers(item5_same, alerts=alerts, price_db=db2, now_ts=t0 + 72 * 3600 + 1), 1)

            # 단위가격 3% 이상 하락 시 허용
            db3 = PriceHistoryDB(db_path)
            with patch.object(push_deals, "send_telegram", return_value=(True, 0, "")), \
                 patch.object(push_deals, "record_alert_hits"):
                self.assertEqual(push_deals.notify_keyword_subscribers(item5_drop, alerts=alerts, price_db=db3, now_ts=t0 + 72 * 3600 + 60), 1)

            # 50% 이상 반값 구간 신규 진입 시 허용
            db4 = PriceHistoryDB(db_path)
            with patch.object(push_deals, "send_telegram", return_value=(True, 0, "")), \
                 patch.object(push_deals, "record_alert_hits"):
                self.assertEqual(push_deals.notify_keyword_subscribers(item5_half, alerts=alerts, price_db=db4, now_ts=t0 + 72 * 3600 + 120), 1)

    def test_pinned_guide_and_morning_digest_builders(self):
        import morning_digest
        import pin_channel_guide

        guide_text, guide_btns = pin_channel_guide.build_guide_payload()
        self.assertEqual(guide_text.splitlines()[1], flyer_renderer.TOP_DISCLOSURE_HTML)
        for tok in ("오늘의 핫딜 안내", "선별 기준", "알림 안내", "23~08시", "사칭·사기 주의", "쿠팡 파트너스"):
            self.assertIn(tok, guide_text)
        flat_urls = [b.get("url", "") for row in guide_btns for b in row]
        self.assertFalse(any("workers.dev" in u for u in flat_urls))

        self.assertFalse(morning_digest.ENABLE_MORNING_DIGEST)
        self.assertFalse(morning_digest.should_run(datetime(2026, 12, 21, 8, 24, tzinfo=KST)))
        self.assertTrue(morning_digest.should_run(datetime(2026, 12, 21, 8, 25, tzinfo=KST)))
        self.assertTrue(morning_digest.should_run(datetime(2026, 12, 21, 9, 5, tzinfo=KST)))
        self.assertFalse(morning_digest.should_run(datetime(2026, 12, 21, 9, 6, tzinfo=KST)))
        self.assertFalse(morning_digest.should_run(datetime(2026, 12, 21, 8, 30, tzinfo=KST), last_sent_date="2026-12-21"))

        now = datetime(2026, 12, 21, 8, 30, tzinfo=KST)
        # 세 섹션 모두 비면 ("", [])
        self.assertEqual(morning_digest.build_digest_message([], {}, now), ("", []))

        posts = [
            {
                "message_id": 950,
                "posted_at": datetime(2026, 12, 21, 7, 10, tzinfo=KST).isoformat(),
                "all_closed": 0,
                "items": [{"product_id": "1", "source": "goldbox_auto", "clean_title": "골드박스 우유 900ml 2개", "sale_price": 3900, "discount_rate": 40, "closed": False}],
            },
            {
                "message_id": 949,
                "posted_at": datetime(2026, 12, 21, 1, 0, tzinfo=KST).isoformat(),
                "all_closed": 0,
                "items": [{"product_id": "2", "source": "arca", "clean_title": "진행중 쿠키 120g 3개", "sale_price": 6510, "discount_rate": 44, "closed": False}],
            },
            {
                "message_id": 940,
                "posted_at": datetime(2026, 12, 20, 15, 0, tzinfo=KST).isoformat(),
                "all_closed": 0,
                "items": [{"product_id": "3", "source": "lowchart", "clean_title": "어제 인기 라면 20봉", "sale_price": 9900, "discount_rate": 35, "closed": False}],
            },
        ]
        msg, btns = morning_digest.build_digest_message(posts, {940: 120}, now)
        self.assertEqual(msg.splitlines()[1], flyer_renderer.TOP_DISCLOSURE_HTML)
        for tok in ("오늘 골드박스", "진행 중 주요 특가", "어제 조회 상위 3개", "조회 120", "확인 시각: 2026-12-21 08:30 KST (가격이 바뀌거나 품절될 수 있습니다)", "쿠팡 파트너스"):
            self.assertIn(tok, msg)
        self.assertNotIn("workers.dev", msg)
        self.assertEqual(btns[0][0]["url"], "https://t.me/coupang_deal_hub_bot?start=categories")

        # 골드박스 없는 날은 해당 섹션만 생략
        msg_no_gb, _ = morning_digest.build_digest_message(posts[1:], {940: 120}, now)
        self.assertNotIn("오늘 골드박스", msg_no_gb)
        self.assertIn("진행 중 주요 특가", msg_no_gb)
        self.assertIn("어제 조회 상위 3개", msg_no_gb)

    @patch.dict(os.environ, {"GITHUB_ACTIONS": "true"})
    def test_cloud_leaves_arca_closure_to_pc(self):
        post = {"message_id": 201, "items": [
            {"source": "arca", "source_url": "https://arca.live/b/hotdeal/1"}]}
        with patch.object(push_deals, "fetch_active_posted_messages", return_value=[post]), \
             patch.object(push_deals, "_is_source_post_closed") as check, \
             patch.object(push_deals, "update_posted_message") as update:
            self.assertEqual(push_deals.check_and_mark_closed_posts(), 0)
        check.assert_not_called()
        update.assert_not_called()

    # 아카라이브 원글을 점검하는 한국 PC 실행 환경을 명시한다.
    @patch.dict(os.environ, {"GITHUB_ACTIONS": ""})
    def test_closed_caption_option_b_and_templates(self):
        self.assertEqual(push_deals._prepend_closed_caption_tag("🔥 <b>제목</b>\n본문"), "<b>[마감]</b> 🔥 <b>제목</b>\n본문")
        disc = flyer_renderer.TOP_DISCLOSURE_HTML
        self.assertEqual(
            push_deals._prepend_closed_caption_tag(f"{disc}\n🔥 <b>제목</b>\n본문"),
            f"{disc}\n<b>[마감]</b> 🔥 <b>제목</b>\n본문",
        )
        self.assertEqual(push_deals._prepend_closed_caption_tag(f"{disc}\n<b>[마감]</b> 🔥 <b>제목</b>"), "")
        self.assertEqual(push_deals._prepend_closed_caption_tag(f"{disc}\n[마감] 제목"), "")
        self.assertEqual(push_deals._prepend_closed_caption_tag("<b>[마감]</b> 🔥 <b>제목</b>"), "")
        self.assertEqual(push_deals._prepend_closed_caption_tag("[마감] 제목"), "")
        self.assertEqual(push_deals._prepend_closed_caption_tag(""), "")
        self.assertEqual(push_deals._prepend_closed_caption_tag("x" * 1020), "")

        item1 = {
            "source": "arca", "source_url": "https://arca.live/b/hotdeal/1",
            "product_id": "111", "option_key": "pid:111:vid:1",
            "clean_title": "롯데 빈츠 204g 1개", "short_title": "롯데 빈츠",
            "sale_price": 3290, "orig_price": 4924, "discount_rate": 33,
            "shipping_label": "무료배송", "deeplink": "https://link.coupang.com/a/c1",
        }
        item2 = dict(
            item1, source_url="https://arca.live/b/hotdeal/2", product_id="222",
            option_key="pid:222:vid:2", clean_title="오리온 포카칩 66g 5개",
            short_title="오리온 포카칩", deeplink="https://link.coupang.com/a/c2",
        )
        # _register_posted_batch 템플릿 표식 검증
        cap_solo, kb_solo = flyer_renderer.format_flyer_caption_and_buttons([item1], batch_mode="high_discount_solo")
        cap_batch, kb_batch = flyer_renderer.format_flyer_caption_and_buttons([item1, item2])
        with patch.object(push_deals, "register_posted_message", return_value=True) as reg:
            push_deals._register_posted_batch(10, cap_solo, [item1], kb_solo, batch_mode="high_discount_solo")
            self.assertEqual(reg.call_args.args[3][0]["caption_template"], "auto-single-v1")
            push_deals._register_posted_batch(11, cap_batch, [item1, item2], kb_batch)
            self.assertEqual([x["caption_template"] for x in reg.call_args.args[3]], ["auto-batch-v1", "auto-batch-v1"])
            push_deals._register_posted_batch(12, cap_solo + "\n수동 메모", [item1], kb_solo, batch_mode="high_discount_solo")
            self.assertNotIn("caption_template", reg.call_args.args[3][0])

        # 1) 자동 단건 글 전체 마감 -> edit_telegram_caption 호출 + 회색 [마감] 버튼 유지 + D1 caption 저장
        reg_single = dict(item1, caption_template="auto-single-v1")
        kb_single = [[{"text": "1️⃣ 롯데 빈츠 · 33%↓ 3,290원 ↗", "url": item1["deeplink"], "style": "success"}]]
        post_single = {"message_id": 201, "chat_id": "@test", "caption": cap_solo, "items": [reg_single], "inline_kb": kb_single}
        with patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
             patch.object(push_deals, "fetch_active_posted_messages", return_value=[post_single]), \
             patch.object(push_deals, "_is_source_post_closed", return_value=True), \
             patch.object(push_deals, "edit_telegram_caption", return_value=True) as edit_cap, \
             patch.object(push_deals, "edit_telegram_reply_markup") as edit_kb, \
             patch.object(push_deals, "update_posted_message", return_value=True) as sync:
            self.assertEqual(push_deals.check_and_mark_closed_posts(), 1)
        edit_cap.assert_called_once()
        edit_kb.assert_not_called()
        sent_cap = edit_cap.call_args.args[2]
        sent_kb = edit_cap.call_args.args[3]
        self.assertEqual(sent_cap, f"<b>[마감]</b> {cap_solo}")
        self.assertEqual(sent_cap.splitlines()[1], flyer_renderer.TOP_DISCLOSURE_HTML)
        self.assertTrue(sent_kb[0][0]["text"].startswith("[마감] "))
        self.assertNotIn("style", sent_kb[0][0])
        self.assertEqual(sent_kb[0][0]["url"], item1["deeplink"])
        self.assertEqual(sync.call_args.kwargs["caption"], sent_cap)
        self.assertTrue(sync.call_args.kwargs["all_closed"])

        # 2) 자동 묶음 글 중 1개만 마감(부분 마감) -> 본문 미수정, 버튼만 수정
        reg_b1 = dict(item1, caption_template="auto-batch-v1")
        reg_b2 = dict(item2, caption_template="auto-batch-v1")
        kb_b = [[
            {"text": "1️⃣ 롯데 빈츠 · 33%↓ 3,290원 ↗", "url": item1["deeplink"], "style": "success"},
            {"text": "2️⃣ 오리온 포카칩 · 33%↓ 3,290원 ↗", "url": item2["deeplink"], "style": "success"},
        ]]
        post_part = {"message_id": 202, "chat_id": "@test", "caption": cap_batch, "items": [reg_b1, reg_b2], "inline_kb": kb_b}
        with patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
             patch.object(push_deals, "fetch_active_posted_messages", return_value=[post_part]), \
             patch.object(push_deals, "_is_source_post_closed", side_effect=lambda _s, u, _o: u.endswith("/1")), \
             patch.object(push_deals, "edit_telegram_caption") as edit_cap_p, \
             patch.object(push_deals, "edit_telegram_reply_markup", return_value=True) as edit_kb_p, \
             patch.object(push_deals, "update_posted_message", return_value=True) as sync_p:
            self.assertEqual(push_deals.check_and_mark_closed_posts(), 1)
        edit_cap_p.assert_not_called()
        edit_kb_p.assert_called_once()
        self.assertNotIn("caption", sync_p.call_args.kwargs)
        self.assertFalse(sync_p.call_args.kwargs["all_closed"])

        # 3) 자동 묶음 글 전체 마감 -> 본문 첫 줄 [마감] + 두 버튼 모두 [마감]
        post_full = {"message_id": 203, "chat_id": "@test", "caption": cap_batch, "items": [dict(reg_b1), dict(reg_b2)], "inline_kb": kb_b}
        with patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
             patch.object(push_deals, "fetch_active_posted_messages", return_value=[post_full]), \
             patch.object(push_deals, "_is_source_post_closed", return_value=True), \
             patch.object(push_deals, "edit_telegram_caption", return_value=True) as edit_cap_f, \
             patch.object(push_deals, "edit_telegram_reply_markup") as edit_kb_f, \
             patch.object(push_deals, "update_posted_message", return_value=True) as sync_f:
            self.assertEqual(push_deals.check_and_mark_closed_posts(), 1)
        edit_cap_f.assert_called_once()
        edit_kb_f.assert_not_called()
        self.assertTrue(sync_f.call_args.kwargs["all_closed"])
        self.assertTrue(all(b["text"].startswith("[마감] ") for b in edit_cap_f.call_args.args[3][0]))

        # 4) 수동·구형 글(caption_template 없음) -> 본문 미수정, 버튼만 수정
        post_legacy = {"message_id": 204, "chat_id": "@test", "caption": "수동 글", "items": [dict(item1)], "inline_kb": kb_single}
        with patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
             patch.object(push_deals, "fetch_active_posted_messages", return_value=[post_legacy]), \
             patch.object(push_deals, "_is_source_post_closed", return_value=True), \
             patch.object(push_deals, "edit_telegram_caption") as edit_cap_l, \
             patch.object(push_deals, "edit_telegram_reply_markup", return_value=True) as edit_kb_l, \
             patch.object(push_deals, "update_posted_message", return_value=True) as sync_l:
            self.assertEqual(push_deals.check_and_mark_closed_posts(), 1)
        edit_cap_l.assert_not_called()
        edit_kb_l.assert_called_once()
        self.assertNotIn("caption", sync_l.call_args.kwargs)

        # 5) edit_telegram_caption 실패 시 edit_telegram_reply_markup 폴백
        post_fb = {"message_id": 205, "chat_id": "@test", "caption": cap_solo, "items": [dict(reg_single)], "inline_kb": kb_single}
        with patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
             patch.object(push_deals, "fetch_active_posted_messages", return_value=[post_fb]), \
             patch.object(push_deals, "_is_source_post_closed", return_value=True), \
             patch.object(push_deals, "edit_telegram_caption", return_value=False) as edit_cap_fb, \
             patch.object(push_deals, "edit_telegram_reply_markup", return_value=True) as edit_kb_fb, \
             patch.object(push_deals, "update_posted_message", return_value=True) as sync_fb:
            self.assertEqual(push_deals.check_and_mark_closed_posts(), 1)
        edit_cap_fb.assert_called_once()
        edit_kb_fb.assert_called_once()
        self.assertNotIn("caption", sync_fb.call_args.kwargs)

    def test_top_disclosure_banner_and_truncation(self):
        import io
        from PIL import Image

        item = {
            "source": "arca",
            "product_id": "111",
            "option_key": "pid:111:vid:1",
            "clean_title": "테스트 상품 500ml 2개",
            "orig_price": 10000,
            "sale_price": 6000,
            "discount_rate": 40,
            "shipping_label": "무료배송",
            "deeplink": "https://link.coupang.com/a/topdisc1",
        }
        photo = Image.new("RGB", (300, 300), "white")
        with patch.object(flyer_renderer, "resolve_clean_product_image", return_value=photo):
            single_png = flyer_renderer.render_hotdeal_flyer([item])
            multi_png = flyer_renderer.render_hotdeal_flyer([item, {**item, "product_id": "222"}])

        with Image.open(io.BytesIO(single_png)) as im1:
            self.assertEqual(im1.size, (780, 526))
            r, g, b = im1.getpixel((10, 10))
            self.assertTrue(r > 240 and 230 < g < 250 and 185 < b < 215, (r, g, b))
            rb, gb, bb = im1.getpixel((10, 515))
            self.assertTrue(rb < 60 and gb < 60 and bb < 80, (rb, gb, bb))
        with Image.open(io.BytesIO(multi_png)) as im2:
            self.assertEqual(im2.size, (900, 576))
            r, g, b = im2.getpixel((10, 10))
            self.assertTrue(r > 240 and 230 < g < 250 and 185 < b < 215, (r, g, b))
            rb, gb, bb = im2.getpixel((10, 565))
            self.assertTrue(rb < 60 and gb < 60 and bb < 80, (rb, gb, bb))

        extreme = [{**item, "shipping_label": "무료배송 " + ("긴안내" * 300)} for _ in range(4)]
        ext_cap, _ = flyer_renderer.format_flyer_caption_and_buttons(extreme)
        self.assertEqual(ext_cap.splitlines()[1], flyer_renderer.TOP_DISCLOSURE_HTML)
        self.assertLessEqual(len(ext_cap), 1020)
        self.assertLessEqual(flyer_renderer._caption_visible_len(ext_cap), 1020)

    def test_hotpack_headline_separates_median_discount_from_observed_low_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = PriceHistoryDB(str(Path(tmp) / "prices.db"))
            now = datetime(2026, 12, 21, 19, 1, tzinfo=KST)
            key = "pid:9716531366:vid:96005839410"
            for d in range(1, 23):
                p = 17970 if d == 10 else 16980
                db.record_observation(
                    key, "9716531366", p, p,
                    shipping_type="wow_free", source="direct_tracker", now=now - timedelta(days=d),
                )
            db.record_observation(
                key, "9716531366", 13500, 13500,
                shipping_type="wow_free", source="direct_tracker", now=now,
            )
            item = {
                "source": "direct_tracker",
                "product_id": "9716531366",
                "option_key": key,
                "clean_title": "온종일화롯불 화롯불 포켓형 핫팩 100g",
                "orig_price": 16980,
                "sale_price": 13500,
                "discount_rate": 20,
                "comparison_label": "최근 23일 관측 중앙값",
                "shipping_type": "wow_free",
                "obs_ship_type": "wow_free",
                "shipping_label": "와우 무료배송",
                "shipping_fee": 0,
                "price_condition": "",
                "deeplink": "https://link.coupang.com/a/jE1JXw8gQC",
            }
            deal_quality.enrich(item, db, now)
            self.assertEqual(item["history_badge"], "⚡ 23일 관측 최저가")
            self.assertEqual(item["history_observed_days"], 23)
            self.assertTrue(item["is_30d_low"])
            self.assertEqual(item["history_proof"], "관측 최고 17,970원 · 23일 관측")
            cap, _ = flyer_renderer.format_flyer_caption_and_buttons([item])
            self.assertIn("[최근 23일 관측 중앙값 대비 20%↓]", cap)
            self.assertIn("최근 23일 관측 중앙값 <s>16,980원</s>", cap)
            self.assertNotIn("[30일 관측 최저가 20%↓]", cap)
            self.assertIn("⚡ 23일 관측 최저가", cap)
            self.assertNotIn("⚡ 30일 최저가!", cap)
            self.assertIn("관측 최고 17,970원 · 23일 관측", cap)

            # 30일 전 기간 관측이 있지만 40일 전 더 싼 기록이 있으면 역대가 대신 ⚡ 30일 관측 최저가 표기
            key30 = "pid:9716531367:vid:96005839411"
            db.record_observation(
                key30, "9716531367", 12000, 12000,
                shipping_type="wow_free", source="direct_tracker", now=now - timedelta(days=40),
            )
            for d in range(1, 30):
                db.record_observation(
                    key30, "9716531367", 17000, 17000,
                    shipping_type="wow_free", source="direct_tracker", now=now - timedelta(days=d),
                )
            db.record_observation(
                key30, "9716531367", 13500, 13500,
                shipping_type="wow_free", source="direct_tracker", now=now,
            )
            item30 = {**item, "product_id": "9716531367", "option_key": key30}
            deal_quality.enrich(item30, db, now)
            self.assertEqual(item30["history_badge"], "⚡ 30일 관측 최저가")
            self.assertEqual(item30["history_observed_days"], 30)

    def test_unit_math_plus_bundles_scale_exclusion_and_hashtags(self):
        import price_history as ph
        import push_deals

        # 1) #1162 통닭 600g 4마리 14,900원 -> 100g당 621원
        chicken = "국내산 계혁명 염지 옛날통닭 600g 4마리"
        u_chicken = flyer_renderer.format_intuitive_unit_label(chicken, 14900)
        self.assertEqual(u_chicken, "100g당 621원")
        self.assertTrue(ph.verify_displayed_unit_price("100g당 621원", chicken, 14900))
        self.assertFalse(ph.verify_displayed_unit_price("100g당 2,483원", chicken, 14900))

        # 2) #1170 닭갈비 500g 1팩 + 500g 1팩 9,800원 -> 100g당 980원 (+ 제목 보존)
        dak = "봄내 춘천닭갈비 500g 1팩 + 간장닭갈비 500g 1팩"
        self.assertEqual(flyer_renderer.format_intuitive_unit_label(dak, 9800), "100g당 980원")
        self.assertTrue(ph.verify_displayed_unit_price("100g당 980원", dak, 9800))
        self.assertFalse(ph.verify_displayed_unit_price("100g당 1,960원", dak, 9800))
        self.assertEqual(flyer_renderer.format_intuitive_unit_label("닭갈비 500g+500g", 9800), "100g당 980원")
        dak_hl = deal_quality.headline(dak, limit=24)
        self.assertEqual(dak_hl.count("500g"), 2)
        self.assertIn("+", dak_hl)

        # 3) #1175 그라모 사료측정저울 3kg -> 단가 없음 & 식품 아님
        scale = "그라모 사료측정저울, 블랙, 3kg, K83, 1개"
        self.assertEqual(flyer_renderer.format_intuitive_unit_label(scale, 6900), "")
        self.assertFalse(ph.verify_displayed_unit_price("1kg당 2,300원", scale, 6900))
        self.assertEqual(ph.classify_deal_category(scale), "living")

        # 4) #1103 던킨도너츠 미니도넛 딸기 듬뿍 2봉 + 블루베리 듬뿍 1봉 1세트 -> 1봉당 5,300원 & 구성 보존
        dunkin = "던킨도너츠 미니도넛 딸기 듬뿍 2봉 + 블루베리 듬뿍 1봉 1세트"
        self.assertEqual(flyer_renderer.format_intuitive_unit_label(dunkin, 15900), "1봉당 5,300원")
        dunkin_hl = deal_quality.headline(dunkin, limit=24)
        for token in ("딸기", "2봉", "블루베리", "1봉"):
            self.assertIn(token, dunkin_hl, f"missing {token} in {dunkin_hl}")
        self.assertNotIn("딸기 듬뿍 1봉", dunkin_hl)

        # 5) #1032, #1043 해시태그 오분류 차단 (#생필품, NOT #가전)
        self.assertEqual(deal_quality.hashtag([{"clean_title": "가성비가브랜드다 더 강력한 냉장고 탈취제 참숯 300g 4개"}]), "#생필품")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "가쯔 쿡스 전자레인지 찜기 1L 2개"}]), "#생필품")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "LG전자 디오스 냉장고 870L"}]), "#가전")
        self.assertEqual(deal_quality.hashtag([{"clean_title": "삼성 전자레인지 23L"}]), "#가전")

        # 6) #1028 한돈 뒷다리 -> food & 유료배송 총액 일관성
        pork = "동물복지 한돈 뒷다리 찌개용 300g 1개"
        self.assertEqual(ph.classify_deal_category(pork), "food")
        self.assertEqual(flyer_renderer.format_intuitive_unit_label(pork, 10900, shipping_fee=5000), "100g당 5,300원")
        self.assertTrue(ph.verify_displayed_unit_price("100g당 5,300원", pork, 15900))
        self.assertFalse(ph.verify_displayed_unit_price("100g당 5,300원", pork, 10900))

        # 7) 쿠팡 유료배송 캡션 총액 표기
        paid_item = {
            "clean_title": pork,
            "sale_price": 10900,
            "shipping_fee": 5000,
            "shipping_label": "배송비 5,000원",
            "deeplink": "https://link.coupang.com/a/paidTest1",
        }
        cp_cap, _ = flyer_renderer.format_flyer_caption_and_buttons([paid_item])
        self.assertIn("총 15,900원", cp_cap)
        self.assertIn("상품 10,900원 + 배송비 5,000원", cp_cap)
        self.assertIn("100g당 5,300원", cp_cap)

        # 8) clean_display_title 가격 표현 제거 & 홍보 문구만 남은 제목은 toss에서 차단
        self.assertEqual(push_deals.clean_display_title("연탄불고기 한번더 7천원대"), "연탄불고기")

        # 9) 쿠팡 유료배송 +세트 버튼 총액/구성 보존 & 정가 역전(8,500원 -> 총 9,900원) 차단
        ramen = {
            "clean_title": "오뚜기 진라면 매운맛 5봉 + 순한맛 5봉",
            "sale_price": 6900,
            "orig_price": 8500,
            "discount_rate": 18,
            "comparison_label": "30일 평균",
            "observed_days": 30,
            "shipping_fee": 3000,
            "shipping_label": "배송비 3,000원",
            "deeplink": "https://link.coupang.com/a/ramen_paid",
        }
        r_cap, r_kb = flyer_renderer.format_flyer_caption_and_buttons([ramen])
        self.assertNotIn("<s>8,500원</s>", r_cap)
        self.assertIn("총 9,900원", r_cap)
        self.assertIn("1봉당 990원", r_cap)
        btn_txt = r_kb[0][0]["text"]
        self.assertIn("총 9,900원", btn_txt)
        self.assertNotIn("18%↓", btn_txt)
        self.assertIn("5봉", btn_txt)
        self.assertIn("+", btn_txt)

        # 10) _extract_caption_item_fallback 단가 정규식(100매당/100장당/1봉당/마리당/팩당)
        for sample in ("100매당 1,250원", "100장당 980원", "1봉당 5,300원", "마리당 3,725원", "팩당 4,900원"):
            fb = push_deals._extract_caption_item_fallback(f"상품 · {sample} · 무료배송", 0, 1)
            self.assertEqual(fb.get("unit_info"), sample)

    def test_observed_median_label_and_pre_publish_gate(self):
        # 1) 지시문 통과 테스트 케이스 1: 관측 3일, 중앙값 8,200원, 정가 8,200원, 현재가 5,540원
        out1 = flyer_renderer.format_comparison_summary(
            sale_price=5540, observed_days=3, median_price=8200, list_price=8200
        )
        self.assertEqual(out1, "정가대비 32%↓")
        self.assertNotIn("30일", out1)
        self.assertNotIn("중앙값", out1)

        # 2) 지시문 통과 테스트 케이스 2: 관측 12일, 중앙값 9,000원, 정가 10,000원, 현재가 6,300원
        out2 = flyer_renderer.format_comparison_summary(
            sale_price=6300, observed_days=12, median_price=9000, list_price=10000
        )
        self.assertEqual(out2, "최근 12일 관측 중앙값 9,000원보다 30% 저렴 · 정가대비 37%↓")

        # 3) 지시문 통과 테스트 케이스 3: 관측 35일, 중앙값 9,000원, 현재가 6,300원
        out3 = flyer_renderer.format_comparison_summary(
            sale_price=6300, observed_days=35, median_price=9000
        )
        self.assertEqual(out3, "30일 관측 중앙값 9,000원보다 30% 저렴")

        # 4) 관측 횟수(sample_count) 하한: 8일이어도 총 8회(<10회)면 라벨 생성 금지
        self.assertEqual(flyer_renderer.format_observed_median_label(8, 8), "")
        self.assertEqual(flyer_renderer.format_observed_median_label(8, 10), "최근 8일 관측 중앙값")
        self.assertEqual(flyer_renderer.format_observed_median_label(30, 10), "30일 관측 중앙값")
        self.assertEqual(flyer_renderer.format_observed_median_label(3, 20), "")

        # 5) 동일 기준값(list_price == median_price)이면 관측 12일이어도 정가대비만 표기
        out_same = flyer_renderer.format_comparison_summary(
            sale_price=5540, observed_days=12, sample_count=12, median_price=8200, list_price=8200
        )
        self.assertEqual(out_same, "정가대비 32%↓")

        # 6) 게시 전 검사 게이트 (a): #1499 유형 ('30일' + 관측 3일 / 괄호 일수) 차단
        cap_1499 = (
            "🔥 <b>유아동 목돌이 · 5,540원</b>\n"
            "<blockquote><b>📢 고지</b></blockquote>\n"
            "<b>1️⃣ 유아동 목돌이</b>\n"
            "   📉<b>[30일 관측 중앙값(3일)보다 32% 저렴]</b> <s>8,200원</s> → <b>5,540원</b>"
        )
        ok_a1, _, notes_a1 = flyer_renderer.validate_and_sanitize_caption_before_publish(
            cap_1499, [{"observed_days": 3, "sale_price": 5540, "orig_price": 8200}]
        )
        self.assertFalse(ok_a1)
        self.assertIn("obs_30d_under_7d", notes_a1)

        cap_30d_3d = (
            "🔥 <b>테스트 상품 · 5,540원</b>\n"
            "   📉<b>[30일 관측 중앙값 8,200원보다 32% 저렴]</b> <s>8,200원</s> → <b>5,540원</b>"
        )
        ok_a2, _, notes_a2 = flyer_renderer.validate_and_sanitize_caption_before_publish(
            cap_30d_3d, [{"observed_days": 3, "sale_price": 5540, "orig_price": 8200}]
        )
        self.assertFalse(ok_a2)
        self.assertIn("obs_30d_under_7d", notes_a2)

        # 7) 게시 전 검사 게이트 (b): 관측 대비 % 있는데 기준값 금액(원) 없으면 차단
        cap_no_amt = (
            "🔥 <b>테스트 상품 · 6,300원</b>\n"
            "   📉<b>[최근 12일 관측 중앙값보다 30% 저렴]</b> <b>6,300원</b>"
        )
        ok_b, _, notes_b = flyer_renderer.validate_and_sanitize_caption_before_publish(
            cap_no_amt, [{"observed_days": 12, "sale_price": 6300, "orig_price": 9000}]
        )
        self.assertFalse(ok_b)
        self.assertIn("obs_pct_missing_baseline_amount", notes_b)

        # 8) 게시 전 검사 게이트 (c): 같은 기준값 관측 % + 정가대비 % -> 관측 표기 제거 후 게시 허용
        cap_dup = (
            "🔥 <b>테스트 상품 · 5,540원</b>\n"
            "   📉<b>[최근 12일 관측 중앙값 8,200원보다 32% 저렴]</b> 🏷️<b>정가대비 32%↓</b> <s>8,200원</s> → <b>5,540원</b>"
        )
        ok_c, fixed_c, notes_c = flyer_renderer.validate_and_sanitize_caption_before_publish(
            cap_dup, [{"observed_days": 12, "sale_price": 5540, "baseline_price": 8200, "list_price": 8200}]
        )
        self.assertTrue(ok_c)
        self.assertIn("sanitized_duplicate_obs_list_basis", notes_c)
        self.assertNotIn("관측 중앙값", fixed_c)
        self.assertIn("정가대비 32%↓", fixed_c)

        # 9) #1499 실제 입력을 format_flyer_caption_and_buttons에 넣어도 '30일'·'중앙값'·가짜 '정가대비' 없음
        item_1499 = {
            "clean_title": "유아동 국내생산 부드러운 양면 털 쁘띠 퍼 목돌이",
            "sale_price": 5540,
            "orig_price": 8200,
            "discount_rate": 32,
            "comparison_label": "30일 관측 중앙값(3일)",
            "observed_days": 3,
            "deeplink": "https://link.coupang.com/a/jYfFi4GtXw",
        }
        c_1499, _ = flyer_renderer.format_flyer_caption_and_buttons([item_1499])
        self.assertNotIn("30일", c_1499)
        self.assertNotIn("중앙값", c_1499)
        self.assertNotIn("정가대비", c_1499)
        ok_1499, _, _ = flyer_renderer.validate_and_sanitize_caption_before_publish(c_1499, [item_1499])
        self.assertTrue(ok_1499)

    def test_pre_publish_gate_false_positives_png_parity_and_queue_non_blocking(self):
        from PIL import Image
        import push_deals
        import toss_sharelink

        # 1) high_discount_solo (괄호 금액) 통과
        hd_item = {
            "source": "arca",
            "clean_title": "소니 무선 헤드폰",
            "orig_price": 300000,
            "sale_price": 210000,
            "discount_rate": 30,
            "comparison_label": "30일 평균",
            "observed_days": 30,
            "shipping_label": "무료배송",
            "deeplink": "https://link.coupang.com/a/hdTest1",
        }
        hd_cap, _ = flyer_renderer.format_flyer_caption_and_buttons([hd_item], include_bot_footer=True, batch_mode="high_discount_solo")
        ok_hd, _, notes_hd = flyer_renderer.validate_and_sanitize_caption_before_publish(hd_cap, [hd_item])
        self.assertTrue(ok_hd, notes_hd)

        # 2) breaking_solo (IT 3주 평균) 통과 및 기준 금액 표기
        brk_item = {
            "source": "arca",
            "category": "it",
            "clean_title": "LG 모니터 27인치",
            "orig_price": 260000,
            "sale_price": 170000,
            "discount_rate": 34,
            "comparison_label": "3주 평균",
            "observed_days": 21,
            "breaking_reason": "3주 평균 대비 34%↓",
            "shipping_label": "와우 무료배송",
            "deeplink": "https://link.coupang.com/a/brkTest1",
        }
        brk_cap, _ = flyer_renderer.format_flyer_caption_and_buttons([brk_item], include_bot_footer=True, batch_mode="breaking_solo")
        self.assertIn("260,000원", brk_cap)
        ok_brk, _, notes_brk = flyer_renderer.validate_and_sanitize_caption_before_publish(brk_cap, [brk_item])
        self.assertTrue(ok_brk, notes_brk)

        # 3) same_list_basis: 헤더·본문 모두 관측 라벨 제거 + 게이트 통과
        same_item = {
            "source": "arca",
            "clean_title": "코멧 휴지 30롤",
            "orig_price": 10000,
            "list_price": 10000,
            "sale_price": 6300,
            "discount_rate": 37,
            "comparison_label": "최근 12일 관측 중앙값",
            "observed_days": 12,
            "shipping_label": "무료배송",
            "deeplink": "https://link.coupang.com/a/sameTest1",
        }
        same_cap, _ = flyer_renderer.format_flyer_caption_and_buttons([same_item], include_bot_footer=True)
        self.assertNotIn("관측 중앙값", same_cap)
        self.assertIn("정가대비 37%↓", same_cap)
        ok_same, _, notes_same = flyer_renderer.validate_and_sanitize_caption_before_publish(same_cap, [same_item])
        self.assertTrue(ok_same, notes_same)

        # 4) 다건 묶음(same_list_basis + diff_list_basis): 2번 상품의 유효 관측 중앙값 태그 보존
        diff_item = {
            "source": "arca",
            "clean_title": "신라면 20개입",
            "orig_price": 15000,
            "list_price": 18000,
            "sale_price": 10000,
            "discount_rate": 33,
            "comparison_label": "최근 12일 관측 중앙값",
            "observed_days": 12,
            "shipping_label": "무료배송",
            "deeplink": "https://link.coupang.com/a/diffTest2",
        }
        multi_cap, _ = flyer_renderer.format_flyer_caption_and_buttons([same_item, diff_item], include_bot_footer=True)
        ok_multi, fixed_multi, notes_multi = flyer_renderer.validate_and_sanitize_caption_before_publish(
            multi_cap, [same_item, diff_item]
        )
        self.assertTrue(ok_multi, notes_multi)
        self.assertIn("최근 12일 관측 중앙값 15,000원보다 33% 저렴", fixed_multi)

        # 5) 상품명에 '30일분' 포함 + observed_days=3 -> 오탐 차단 금지
        lacto = {
            "source": "arca",
            "clean_title": "종근당건강 락토핏 골드 30일분",
            "orig_price": 12000,
            "sale_price": 8900,
            "discount_rate": 25,
            "comparison_label": "",
            "observed_days": 3,
            "shipping_label": "무료배송",
            "deeplink": "https://link.coupang.com/a/lacto30d",
        }
        lacto_cap, _ = flyer_renderer.format_flyer_caption_and_buttons([lacto], include_bot_footer=True)
        ok_lacto, _, notes_lacto = flyer_renderer.validate_and_sanitize_caption_before_publish(lacto_cap, [lacto])
        self.assertTrue(ok_lacto, notes_lacto)

        # 6) 유료배송 orig_p <= sale_p + shipping_fee -> 헤더·본문·PNG 배지 일관성
        paid_rev = {
            "source": "arca",
            "clean_title": "라면 10봉",
            "orig_price": 8500,
            "sale_price": 6900,
            "discount_rate": 18,
            "comparison_label": "30일 평균",
            "observed_days": 30,
            "shipping_fee": 3000,
            "shipping_label": "배송비 3,000원",
            "deeplink": "https://link.coupang.com/a/paidRev1",
        }
        pr_cap, _ = flyer_renderer.format_flyer_caption_and_buttons([paid_rev], include_bot_footer=True)
        ok_pr, _, notes_pr = flyer_renderer.validate_and_sanitize_caption_before_publish(pr_cap, [paid_rev])
        self.assertTrue(ok_pr, notes_pr)
        badge_lbl, _, _, _ = flyer_renderer._deal_badge_style(paid_rev)
        self.assertEqual(badge_lbl, "핫딜")

        # 7) 토스 괄호 기준 금액 own_history_label 통과
        toss_d = {
            "taca_id": 12345,
            "clean_title": "소시지 500g 5개",
            "short_title": "소시지 500g 5개",
            "sale_price": 10000,
            "shipping_fee": 0,
            "shipping_label": "무료배송",
            "deeplink": "https://toss.shopping/_m/TestOwn1",
            "own_obs_days": 12,
            "own_history_label": "자체 12일 관측 중앙값(13,000원) 대비 23%↓",
        }
        t_cap, _ = toss_sharelink.format_toss_caption_and_buttons(toss_d)
        ok_t, _, notes_t = flyer_renderer.validate_and_sanitize_caption_before_publish(t_cap, [toss_d])
        self.assertTrue(ok_t, notes_t)

        # 8) PNG _display_deal 시세 라벨 마킹 & _deal_badge_style <7d 무표기
        disp_enuri = flyer_renderer._display_deal({**lacto, "comparison_label": "에누리 시세"})
        self.assertTrue(disp_enuri.get("_invalid_obs_label"))
        self.assertEqual(flyer_renderer._deal_badge_style(disp_enuri)[0], "핫딜")

        # 9) PNG 2/3건 카드 유료배송 총액 및 _invalid_obs_label 렌더 정상 동작 확인
        photo = Image.new("RGB", (300, 300), "white")
        with patch.object(flyer_renderer, "resolve_clean_product_image", return_value=photo):
            with patch.object(flyer_renderer, "_draw_price_box", wraps=flyer_renderer._draw_price_box) as m_box:
                flyer_renderer.render_hotdeal_flyer([paid_rev, disp_enuri])
                flyer_renderer.render_hotdeal_flyer([paid_rev, disp_enuri, lacto])
        called_args = [(c.args[2], c.args[3], c.kwargs.get("orig_prefix", "")) for c in m_box.call_args_list]
        self.assertTrue(any(sale == 9900 for _, sale, _ in called_args), called_args)
        self.assertTrue(any(orig == 0 and pref == "" for orig, _, pref in called_args), called_args)

        # 10) flush_flyer_queue: 게이트 차단 배치가 제거되고 뒤 코호트 송출을 막지 않는다 (scheduled & collection_run)
        now_dt = datetime(2027, 1, 2, 12, 5, tzinfo=KST)
        bad_it = {**lacto, "deal_id": "bad_1", "product_id": "1111", "category": "living", "collection_run": "run_1", "queued_at": int(now_dt.timestamp()) - 100}
        good_it = {**lacto, "deal_id": "good_2", "product_id": "2222", "category": "living", "collection_run": "run_2", "queued_at": int(now_dt.timestamp()) - 100}
        q_coll = [bad_it, good_it]
        quota_coll = {"date": "20270102", "community_sent": 0, "goldbox_sent": 0, "direct_tracker_sent": 0, "flushed_slots": []}
        with patch.object(push_deals, "ENABLE_SCHEDULED_FLYER_SLOTS", False), \
             patch.object(push_deals, "should_flush_partial_queue", return_value=(True, "collection_run")), \
             patch.object(push_deals, "_filter_surviving_queue_items", side_effect=lambda b, *_a, **_kw: list(b)), \
             patch.object(push_deals, "render_hotdeal_flyer", return_value=b"PNG"), \
             patch.object(push_deals, "format_flyer_caption_and_buttons", side_effect=lambda b, **_kw: (
                 ("bad 30일 관측 중앙값(3일)", []) if b[0]["deal_id"] == "bad_1" else ("🔥 <b>정상</b>\n" + flyer_renderer.TOP_DISCLOSURE_HTML, [])
             )), \
             patch.object(push_deals, "send_telegram_photo_bytes", return_value=True), \
             patch.object(push_deals, "_register_posted_batch"), \
             patch.object(push_deals, "save_flyer_queue"), \
             patch.object(push_deals, "save_post_quota"), \
             patch.object(push_deals, "save_seen"), \
             patch.object(push_deals.time, "sleep"):
            sent_coll = push_deals.flush_flyer_queue(q_coll, quota_coll, now_dt=now_dt, now_ts=now_dt.timestamp(), seen=set())
        self.assertEqual(sent_coll, 1)
        self.assertEqual(q_coll, [])

        bad_slot = {**bad_it, "deal_id": "bad_slot_1", "product_id": "3333", "category": "food"}
        good_slot = {**good_it, "deal_id": "good_slot_2", "product_id": "4444", "clean_title": "크리넥스 화장지 30롤", "category": "living"}
        q_slot = [bad_slot, good_slot]
        quota_slot = {"date": "20270102", "community_sent": 0, "goldbox_sent": 0, "direct_tracker_sent": 0, "flushed_slots": []}
        with patch.object(push_deals, "ENABLE_SCHEDULED_FLYER_SLOTS", True), \
             patch.object(push_deals, "should_flush_partial_queue", return_value=(True, "scheduled_slot_2")), \
             patch.object(push_deals, "_get_active_scheduled_slot", return_value=(2, "점심", "20270102_2", now_dt)), \
             patch.object(push_deals, "_count_d1_slot_posts_sent", return_value=(0, 0, set())), \
             patch.object(push_deals, "_filter_surviving_queue_items", side_effect=lambda b, *_a, **_kw: list(b)), \
             patch.object(push_deals, "render_hotdeal_flyer", return_value=b"PNG"), \
             patch.object(push_deals, "format_flyer_caption_and_buttons", side_effect=lambda b, **_kw: (
                 ("bad 30일 관측 중앙값(3일)", []) if b[0]["deal_id"] == "bad_slot_1" else ("🔥 <b>정상</b>\n" + flyer_renderer.TOP_DISCLOSURE_HTML, [])
             )), \
             patch.object(push_deals, "send_telegram_photo_bytes", return_value=True), \
             patch.object(push_deals, "_register_posted_batch"), \
             patch.object(push_deals, "save_flyer_queue"), \
             patch.object(push_deals, "save_post_quota"), \
             patch.object(push_deals, "save_seen"), \
             patch.object(push_deals.time, "sleep"):
            sent_slot = push_deals.flush_flyer_queue(q_slot, quota_slot, now_dt=now_dt, now_ts=now_dt.timestamp(), seen=set())
        self.assertEqual(sent_slot, 1)
        self.assertEqual(q_slot, [])

        # 11) _send_verified_solo_flyer 게이트 차단 -> "gate_blocked" 반환
        with patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **_kw: b), \
             patch.object(push_deals, "_refresh_expired_arca_image"), \
             patch.object(push_deals, "_ensure_batch_price_history_points"), \
             patch.object(push_deals, "render_hotdeal_flyer", return_value=b"PNG"), \
             patch.object(push_deals, "format_flyer_caption_and_buttons", return_value=("30일 관측 중앙값(3일)", [])), \
             patch.object(push_deals, "save_seen"):
            solo_res = push_deals._send_verified_solo_flyer(
                {**hd_item, "deal_id": "solo_bad", "product_id": "5555"},
                solo_mode="high_discount_solo",
                source_name="arca",
                deal_id="solo_bad",
                product_id="5555",
                option_key="pid:5555:vid:1",
                total_price=210000,
                sale_price=210000,
                track="A",
                seen=set(),
                price_db=None,
            )
        self.assertEqual(solo_res, "gate_blocked")

        # 12) _register_posted_batch: 보정된 캡션에도 caption_template 유지
        reg_items = []
        with patch.object(push_deals, "format_flyer_caption_and_buttons", return_value=(
            "🔥 <b>테스트 · 5,540원</b>\n   📉<b>[최근 12일 관측 중앙값 8,200원보다 32% 저렴]</b> 🏷️<b>정가대비 32%↓</b> <s>8,200원</s> → <b>5,540원</b>",
            [],
        )), patch.object(push_deals, "register_posted_message", side_effect=lambda mid, cid, cap, items, kb, **_kw: reg_items.extend(items)):
            san_cap = "🔥 <b>테스트 · 5,540원</b>\n   🏷️<b>정가대비 32%↓</b> <s>8,200원</s> → <b>5,540원</b>"
            push_deals._register_posted_batch(1234, san_cap, [{**lacto, "product_id": "6666", "list_price": 8200, "orig_price": 8200, "sale_price": 5540}], [], batch_mode="")
        self.assertEqual(reg_items[0].get("caption_template"), "auto-single-v1")

        # 13) notify_keyword_subscribers: 유료배송 총액 표기
        sent_dms = []
        with patch.object(push_deals, "send_telegram", side_effect=lambda chat_id, text, **kw: (sent_dms.append((text, kw)), True)[1]):
            push_deals.notify_keyword_subscribers(
                {**paid_rev, "deal_id": "kw_paid_1", "product_id": "7777"},
                alerts=[{"chat_id": "10001", "keyword": "라면", "paused": 0, "quiet_night": 0}],
                notified_deal_ids=set(),
            )
        self.assertEqual(len(sent_dms), 1)
        self.assertIn("총 9,900원", sent_dms[0][0])
        self.assertNotIn("<s>8,500원</s>", sent_dms[0][0])
        self.assertIn("총 9,900원", sent_dms[0][1]["inline_keyboard"][0][0]["text"])

        # 14) save_seen: other_keys가 상한(4000)을 넘겨도 report_YYYYMMDD 마일스톤 키 보호
        with tempfile.TemporaryDirectory() as td:
            sp = str(Path(td) / "seen.json")
            bulk = {f"arca_{i}" for i in range(4200)} | {"report_20270101", "evening_best_20270101"}
            with patch.object(push_deals, "SEEN_FILE", sp):
                push_deals.save_seen(bulk)
                loaded = json.loads(Path(sp).read_text(encoding="utf-8"))
            self.assertIn("report_20270101", loaded)
            self.assertIn("evening_best_20270101", loaded)

    def test_full_remediation_regressions(self):
        import it_market
        from price_history import PriceHistoryDB, compute_effective_unit_metrics
        # 1) deal_quality.enrich: 2 distinct days spanning 8 days with 10 samples must NOT trigger low badge
        with tempfile.TemporaryDirectory() as td:
            db = PriceHistoryDB(str(Path(td) / "ph.db"))
            now = datetime(2027, 1, 2, 12, 0, tzinfo=KST)
            key = "pid:123456:vid:789012"
            for age in (8, 0):
                for m in range(5):
                    db.record_observation(
                        key, "123456", 12000, 12000, shipping_type="wow_free",
                        source="direct_tracker", now=now - timedelta(days=age, minutes=m * 5),
                    )
            item = {
                "clean_title": "테스트 상품", "option_key": key, "sale_price": 12000,
                "shipping_fee": 0, "shipping_type": "wow_free", "obs_ship_type": "wow_free",
                "price_condition": "",
            }
            deal_quality.enrich(item, db, now)
            self.assertFalse(item["is_30d_low"])
            self.assertEqual(item["history_badge"], "")

        # 2) Single-unit 1L / 100g / 1개 suppresses redundant display_unit while keeping analytics metric
        m_1l = compute_effective_unit_metrics("아베스트 스페인산 아보카도 오일 1L", 17900)
        self.assertEqual(m_1l["display_unit"], "")
        self.assertEqual(m_1l["metric_type"], "per_100ml")
        self.assertEqual(flyer_renderer.format_intuitive_unit_label("아베스트 스페인산 아보카도 오일 1L", 17900), "")
        m_2l = compute_effective_unit_metrics("아베스트 스페인산 아보카도 오일 1L 2병", 32000)
        self.assertEqual(m_2l["display_unit"], "1L당 16,000원")
        m_100g = compute_effective_unit_metrics("국산 참깨 100g", 5500)
        self.assertEqual(m_100g["display_unit"], "")
        m_1ea = compute_effective_unit_metrics("스테인리스 냄비 1개", 29000)
        self.assertEqual(m_1ea.get("display_unit", ""), "")

        # 3) IT evidence uses exact day count (12 days -> 최근 12일 관측 중앙값) + won amount
        ev = push_deals._it_evidence({"source": "db", "base": 200000, "low": 160000, "days": 12}, 150000)
        self.assertEqual(ev["comparison_label"], "최근 12일 관측 중앙값")
        self.assertNotIn("30일", ev["evidence_badge"])
        self.assertIn("200,000원", ev["evidence_badge"])
        self.assertNotIn("(", ev["evidence_note"])
        self.assertFalse(flyer_renderer._is_valid_comparison_label("30일 관측 중앙값", 12))
        self.assertTrue(flyer_renderer._is_valid_comparison_label("30일 관측 중앙값", 30))
        it_brk = it_market.breaking(
            {"sale_price": 130000, "it_market": {"source": "db", "base": 200000, "low": 130000, "days": 12}}, ""
        )
        self.assertIn("최근 12일 관측 중앙값 200,000원", it_brk)

        # 4) Goldbox curated card passes pre-publish gate honestly without fake %↓
        gb_item = {
            "source": "goldbox_auto", "is_goldbox_curated": True, "clean_title": "농심 신라면 20봉",
            "orig_price": 0, "sale_price": 15900, "discount_rate": 0, "comparison_label": "",
            "shipping_label": "로켓배송", "deeplink": "https://link.coupang.com/a/gbcurated",
        }
        badge_txt, *_ = flyer_renderer._deal_badge_style(gb_item)
        self.assertEqual(badge_txt, "오늘의 골드박스")
        cap, _ = flyer_renderer.format_flyer_caption_and_buttons([gb_item])
        self.assertIn("오늘의 골드박스", cap)
        self.assertNotIn("%↓", cap)
        ok, _, notes = flyer_renderer.validate_and_sanitize_caption_before_publish(cap, [gb_item])
        self.assertTrue(ok, notes)

        # 5) Roundup title blocked globally in evaluate_deal_quality
        r_res = push_deals.evaluate_deal_quality(
            {"votes": 10, "comments": 10}, "etoland",
            {"orig_price": 30000, "final_price": 15000, "discount_rate": 50, "shipping_fee": 0, "shipping_type": "free"},
            "오늘의 핫딜 BEST 10 (1월 1일)", "무료배송",
        )
        self.assertFalse(r_res["passed"])
        self.assertEqual(r_res["reason"], "permanent")

    def test_goldbox_daily_option_a_and_toss_categorization(self):
        # 1) 분류 보강: 토스 실측 '기타' 5건 + 오분류 가드 + category_name 폴백
        self.assertEqual(price_history.classify_broad_field("슈틸루스터 무선 듀얼 빗고데기 1개"), "it")
        self.assertEqual(price_history.classify_broad_field("테팔 IH 매직핸즈 컬렉션 트라이미 3P 세트 팬"), "living")
        self.assertEqual(price_history.classify_broad_field("김소형원방 생강청 500ml 2개"), "food")
        self.assertEqual(price_history.classify_broad_field("레오파드 호피 대용량 메이크업 파우치 P640 1개"), "beauty")
        self.assertEqual(price_history.classify_broad_field("앱솔루트 시작부터 프리미엄 명작 1 800g 1개"), "food")
        self.assertEqual(price_history.classify_broad_field("앱솔루트 시작부터 프리미엄 명작 1 800g 1개", "출산/유아동"), "food")
        self.assertEqual(price_history.classify_broad_field("샘표 요리에센스 연두 순 320ml"), "food")
        self.assertEqual(price_history.classify_broad_field("테팔 무선청소기 에어포스 360"), "it")
        self.assertEqual(
            push_deals.alert_category({"clean_title": "무제 토스 특가", "category_name": "식품"}),
            "food",
        )

        # 2) goldbox_daily 전용 캡션 + PNG 렌더링 + 게시 전 게이트 통과
        gb_batch = [
            {
                "deal_id": "gb_1", "product_id": "8527004003", "source": "goldbox_auto",
                "is_goldbox_curated": True, "clean_title": "피지 모락셀라 세탁세제 코튼향",
                "orig_price": 0, "sale_price": 15950, "discount_rate": 0, "comparison_label": "",
                "shipping_label": "로켓배송", "deeplink": "https://link.coupang.com/a/gb1",
                "collection_run": "run_opt_a", "queued_at": 1700000000,
            },
            {
                "deal_id": "gb_2", "product_id": "8314804599", "source": "goldbox_auto",
                "is_goldbox_curated": True, "clean_title": "블랑카우 BHA 여드름 바디워시",
                "orig_price": 0, "sale_price": 16250, "discount_rate": 0, "comparison_label": "",
                "shipping_label": "로켓배송", "deeplink": "https://link.coupang.com/a/gb2",
                "collection_run": "run_opt_a", "queued_at": 1700000001,
            },
        ]
        cap, _ = flyer_renderer.format_flyer_caption_and_buttons(gb_batch, batch_mode="goldbox_daily")
        lines = cap.splitlines()
        self.assertTrue(lines[0].startswith("🌟 <b>[오늘의 골드박스]"), lines[0])
        self.assertIn("(오늘 마감)</b>", lines[0])
        self.assertEqual(lines[1], flyer_renderer.TOP_DISCLOSURE_HTML)
        ok, _, notes = flyer_renderer.validate_and_sanitize_caption_before_publish(cap, gb_batch)
        self.assertTrue(ok, notes)
        png = flyer_renderer.render_hotdeal_flyer(gb_batch, coupang_api=None, batch_mode="goldbox_daily")
        self.assertTrue(png.startswith(b"\x89PNG"))

        # 3) flush_flyer_queue: 같은 회차라도 goldbox_auto와 일반 커뮤니티 딜을 분리 발송
        reg_item = {
            "deal_id": "arca_1", "product_id": "111222333", "source": "arca",
            "clean_title": "코카콜라 오리지널 490ml 24개", "orig_price": 30000, "sale_price": 21990,
            "discount_rate": 27, "shipping_label": "무료배송", "deeplink": "https://link.coupang.com/a/reg1",
            "collection_run": "run_opt_a", "queued_at": 1700000002,
        }
        queue = [dict(gb_batch[0]), dict(reg_item), dict(gb_batch[1])]
        sent_calls = []

        def fake_send(batch, quota, **kwargs):
            sent_calls.append(([it["deal_id"] for it in batch], kwargs.get("batch_mode", "")))
            return len(batch), False

        with tempfile.TemporaryDirectory() as tmp:
            q_path = os.path.join(tmp, "q.json")
            with patch.object(push_deals, "QUEUE_FILE", q_path), \
                 patch.object(push_deals, "ENABLE_SCHEDULED_FLYER_SLOTS", False), \
                 patch.object(push_deals, "is_quiet_hours", return_value=False), \
                 patch.object(push_deals, "_prune_flyer_queue", return_value=False), \
                 patch.object(push_deals, "_filter_surviving_queue_items", side_effect=lambda items, *a, **kw: list(items)), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "_send_and_record_flyer_batch", side_effect=fake_send):
                n = push_deals.flush_flyer_queue(queue, {"community_sent": 0, "goldbox_sent": 0}, now_dt=datetime(2027, 1, 2, 12, 0, tzinfo=KST))
        self.assertEqual(n, 3)
        self.assertEqual(len(sent_calls), 2)
        by_mode = {mode: sorted(ids) for ids, mode in sent_calls}
        self.assertEqual(by_mode.get("goldbox_daily"), ["gb_1", "gb_2"])
        self.assertEqual(by_mode.get(""), ["arca_1"])

        # 4) _register_posted_batch: goldbox_auto 항목에 ends_today / deal_end_at 기본 부여
        captured = {}

        def fake_reg(mid, ch, cap_txt, compact_items, kb, category_items=None):
            captured["items"] = compact_items
            return True

        with patch.object(push_deals, "register_posted_message", side_effect=fake_reg):
            push_deals._register_posted_batch(5555, cap, gb_batch, [], batch_mode="goldbox_daily")
        self.assertEqual(len(captured["items"]), 2)
        for ci in captured["items"]:
            self.assertTrue(ci["ends_today"])
            self.assertTrue(ci["deal_end_at"].endswith("T23:59:59+09:00"))

    def test_goldbox_curated_survives_prune_and_queue_filter(self):
        now_dt = datetime(2027, 1, 2, 16, 0, tzinfo=KST)
        now_ts = int(now_dt.timestamp())
        gb_living = {
            "deal_id": "gb_cur_living", "product_id": "8527004003", "option_key": "pid:8527004003:vid:1",
            "source": "goldbox_auto", "is_goldbox_curated": True, "category": "living",
            "clean_title": "피지 모락셀라 세탁세제 코튼향", "orig_price": 0, "sale_price": 15950,
            "discount_rate": 0, "shipping_label": "로켓배송", "deeplink": "https://link.coupang.com/a/gbliv",
            "collection_run": "run_gb_fix", "queued_at": now_ts - 120, "observed_at": now_ts - 120,
        }
        gb_it = {
            "deal_id": "gb_cur_it", "product_id": "9715279193", "option_key": "pid:9715279193:vid:2",
            "source": "goldbox_auto", "is_goldbox_curated": True, "category": "it", "broad_field": "it",
            "clean_title": "한성컴퓨터 4K UHD QLED 이동형 스마트 TV 스탠드 세트", "orig_price": 0, "sale_price": 469000,
            "discount_rate": 0, "shipping_label": "로켓배송", "deeplink": "https://link.coupang.com/a/gbit",
            "collection_run": "run_gb_fix", "queued_at": now_ts - 120, "observed_at": now_ts - 120,
        }
        gb_stale = {
            "deal_id": "gb_cur_stale", "product_id": "8314804599", "option_key": "pid:8314804599:vid:3",
            "source": "goldbox_auto", "is_goldbox_curated": True, "category": "living",
            "clean_title": "블랑카우 BHA 여드름 기능성 바디워시", "orig_price": 0, "sale_price": 16250,
            "discount_rate": 0, "shipping_label": "로켓배송", "deeplink": "https://link.coupang.com/a/gbstale",
            "collection_run": "run_gb_fix", "queued_at": now_ts - 900, "observed_at": now_ts - 900,
        }
        non_curated_zero = {
            "deal_id": "arca_zero", "product_id": "111000111", "source": "arca",
            "clean_title": "무할인 커뮤니티 글", "orig_price": 0, "sale_price": 10000,
            "discount_rate": 0, "queued_at": now_ts - 60,
        }

        # 1) _prune_flyer_queue: curated 0% 유지, 일반 0% 제거
        prune_q = [dict(gb_living), dict(gb_it), dict(non_curated_zero)]
        changed = push_deals._prune_flyer_queue(prune_q, float(now_ts))
        self.assertTrue(changed)
        self.assertEqual([x["deal_id"] for x in prune_q], ["gb_cur_living", "gb_cur_it"])

        # 2) _filter_surviving_queue_items: 신선한 비IT/IT curated는 Search API 호출 0회로 생존, 15분 경과는 재조회
        refreshed_ids = []

        def fake_refresh(probe, _dt):
            refreshed_ids.append(probe["deal_id"])
            probe["verified_live_price"] = probe["sale_price"]

        with patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **_kw: list(b)), \
             patch.object(push_deals, "_is_source_post_closed", return_value=False), \
             patch.object(push_deals, "_refresh_posted_price", side_effect=fake_refresh) as mock_ref:
            surv = push_deals._filter_surviving_queue_items([dict(gb_living), dict(gb_it)], now_dt)
            self.assertEqual([x["deal_id"] for x in surv], ["gb_cur_living", "gb_cur_it"])
            mock_ref.assert_not_called()

            surv_stale = push_deals._filter_surviving_queue_items([dict(gb_stale)], now_dt)
            self.assertEqual([x["deal_id"] for x in surv_stale], ["gb_cur_stale"])
            self.assertEqual(refreshed_ids, ["gb_cur_stale"])

        # 3) flush_flyer_queue: 실제 _prune_flyer_queue + 실제 _filter_surviving_queue_items로 goldbox_daily 발송 성공
        sent_calls = []

        def fake_send(batch, quota, **kwargs):
            sent_calls.append(([it["deal_id"] for it in batch], kwargs.get("batch_mode", "")))
            return len(batch), False

        flush_q = [dict(gb_living), dict(gb_it), dict(non_curated_zero)]
        with tempfile.TemporaryDirectory() as tmp:
            q_path = os.path.join(tmp, "q.json")
            with patch.object(push_deals, "QUEUE_FILE", q_path), \
                 patch.object(push_deals, "ENABLE_SCHEDULED_FLYER_SLOTS", False), \
                 patch.object(push_deals, "is_quiet_hours", return_value=False), \
                 patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **_kw: list(b)), \
                 patch.object(push_deals, "_is_source_post_closed", return_value=False), \
                 patch.object(push_deals, "_refresh_posted_price") as mock_ref2, \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "_send_and_record_flyer_batch", side_effect=fake_send):
                n = push_deals.flush_flyer_queue(
                    flush_q, {"community_sent": 0, "goldbox_sent": 0}, now_dt=now_dt, now_ts=float(now_ts)
                )
            mock_ref2.assert_not_called()
        self.assertEqual(n, 2)
        self.assertEqual(sent_calls, [(["gb_cur_living", "gb_cur_it"], "goldbox_daily")])

    def test_observed_average_period_parity_and_gate(self):
        from datetime import datetime, timedelta
        import deal_discovery as dd

        # 1) 지시문 테스트 케이스 1 (#1524): 관측 28일, 평균 9,615원, 현재가 5,950원
        out_28 = flyer_renderer.format_comparison_summary(
            sale_price=5950, observed_days=28, average_price=9615
        )
        self.assertEqual(out_28, "28일 평균 9,615원보다 38% 저렴")
        self.assertNotIn("30일", out_28)

        item_1524 = {
            "source": "dealbago",
            "clean_title": "신지모루 IPX8 스마트폰 방수팩",
            "orig_price": 9615,
            "sale_price": 5950,
            "discount_rate": 38,
            "comparison_label": "30일 평균",
            "observed_days": 28,
            "history_observed_days": 28,
            "is_30d_low": True,
            "shipping_label": "와우 무료배송",
            "deeplink": "https://link.coupang.com/a/item1524",
        }
        cap_1524, kb_1524 = flyer_renderer.format_flyer_caption_and_buttons([item_1524])
        self.assertIn("28일 평균", cap_1524)
        self.assertNotIn("30일", cap_1524)
        self.assertIn("28일 평균", kb_1524[0][0]["text"])
        self.assertNotIn("30일", kb_1524[0][0]["text"])
        badge_1524 = flyer_renderer._deal_badge_style(item_1524)[0]
        self.assertIn("28일 평균", badge_1524)
        self.assertNotIn("30일", badge_1524)
        ok_1524, _, notes_1524 = flyer_renderer.validate_and_sanitize_caption_before_publish(cap_1524, [item_1524])
        self.assertTrue(ok_1524, notes_1524)

        # 2) 지시문 테스트 케이스 2 (#1502): 관측 일수 없음, 평균 13,201원, 현재가 9,620원
        out_none = flyer_renderer.format_comparison_summary(
            sale_price=9620, observed_days=0, average_price=13201
        )
        self.assertEqual(out_none, "관측 평균 13,201원보다 27% 저렴")
        self.assertNotIn("30일 평균", out_none)

        item_1502 = {
            "source": "arca",
            "clean_title": "갈아만든배 238ml 24캔",
            "orig_price": 13201,
            "sale_price": 9620,
            "discount_rate": 27,
            "comparison_label": "30일 평균",
            "shipping_label": "무료배송",
            "deeplink": "https://link.coupang.com/a/item1502",
        }
        cap_1502, kb_1502 = flyer_renderer.format_flyer_caption_and_buttons([item_1502])
        self.assertIn("관측 평균", cap_1502)
        self.assertNotIn("30일 평균", cap_1502)
        self.assertIn("관측 평균", kb_1502[0][0]["text"])
        self.assertNotIn("30일 평균", kb_1502[0][0]["text"])
        badge_1502 = flyer_renderer._deal_badge_style(item_1502)[0]
        self.assertIn("관측 평균", badge_1502)
        self.assertNotIn("30일 평균", badge_1502)
        ok_1502, _, notes_1502 = flyer_renderer.validate_and_sanitize_caption_before_publish(cap_1502, [item_1502])
        self.assertTrue(ok_1502, notes_1502)

        # 3) 지시문 테스트 케이스 3: 관측 35일, 평균 9,000원, 현재가 6,300원
        out_35 = flyer_renderer.format_comparison_summary(
            sale_price=6300, observed_days=35, average_price=9000
        )
        self.assertEqual(out_35, "30일 평균 9,000원보다 30% 저렴")

        # 4) 게시 전 게이트 차단 케이스
        bad_exceed_cap = (
            "📉 <b>[30일 평균보다 38% 저렴] 신지모루 방수팩 5,950원</b>\n"
            "<blockquote><b>📢 고지</b></blockquote>\n"
            "<b>1️⃣ 신지모루 방수팩</b>\n"
            "   🔥<b>38%↓</b> 30일 평균 <s>9,615원</s> → <b>5,950원</b>"
        )
        ok_exc, _, notes_exc = flyer_renderer.validate_and_sanitize_caption_before_publish(
            bad_exceed_cap, [{"observed_days": 28, "sale_price": 5950, "orig_price": 9615}]
        )
        self.assertFalse(ok_exc)
        self.assertIn("obs_period_exceeds_days", notes_exc)

        bad_miss_cap = (
            "📉 <b>[30일 평균보다 27% 저렴] 갈아만든배 9,620원</b>\n"
            "<blockquote><b>📢 고지</b></blockquote>\n"
            "<b>1️⃣ 갈아만든배</b>\n"
            "   🔥<b>27%↓</b> 30일 평균 <s>13,201원</s> → <b>9,620원</b>"
        )
        ok_miss, _, notes_miss = flyer_renderer.validate_and_sanitize_caption_before_publish(
            bad_miss_cap, [{"sale_price": 9620, "orig_price": 13201}]
        )
        self.assertFalse(ok_miss)
        self.assertIn("obs_period_missing_days", notes_miss)

        # '3주 평균' 검증 (14일->초과 차단, 일수 없음->누락 차단, 21일->통과)
        cap_3w = (
            "📉 <b>[3주 평균보다 25% 저렴] 테스트 15,000원</b>\n"
            "<blockquote><b>📢 고지</b></blockquote>\n"
            "<b>1️⃣ 테스트</b>\n"
            "   🔥<b>25%↓</b> 3주 평균 <s>20,000원</s> → <b>15,000원</b>"
        )
        ok_3w_14, _, n_3w_14 = flyer_renderer.validate_and_sanitize_caption_before_publish(
            cap_3w, [{"observed_days": 14, "sale_price": 15000, "orig_price": 20000}]
        )
        self.assertFalse(ok_3w_14)
        self.assertIn("obs_period_exceeds_days", n_3w_14)
        ok_3w_0, _, n_3w_0 = flyer_renderer.validate_and_sanitize_caption_before_publish(
            cap_3w, [{"sale_price": 15000, "orig_price": 20000}]
        )
        self.assertFalse(ok_3w_0)
        self.assertIn("obs_period_missing_days", n_3w_0)
        ok_3w_21, _, n_3w_21 = flyer_renderer.validate_and_sanitize_caption_before_publish(
            cap_3w, [{"observed_days": 21, "sale_price": 15000, "orig_price": 20000}]
        )
        self.assertTrue(ok_3w_21, n_3w_21)

        # '관측 평균' 기준 금액 유무 검증
        cap_obs_ok = (
            "🔥 <b>갈아만든배 9,620원</b>\n"
            "<blockquote><b>📢 고지</b></blockquote>\n"
            "<b>1️⃣ 갈아만든배</b>\n"
            "   📉<b>[관측 평균 13,201원보다 27% 저렴]</b> <s>13,201원</s> → <b>9,620원</b>"
        )
        ok_oo, _, n_oo = flyer_renderer.validate_and_sanitize_caption_before_publish(
            cap_obs_ok, [{"sale_price": 9620, "orig_price": 13201}]
        )
        self.assertTrue(ok_oo, n_oo)

        cap_obs_nowon = (
            "🔥 <b>갈아만든배 9,620원</b>\n"
            "<blockquote><b>📢 고지</b></blockquote>\n"
            "<b>1️⃣ 갈아만든배</b>\n"
            "   📉<b>[관측 평균보다 27% 저렴]</b> <b>9,620원</b>"
        )
        ok_onw, _, n_onw = flyer_renderer.validate_and_sanitize_caption_before_publish(
            cap_obs_nowon, [{"sale_price": 9620, "orig_price": 13201}]
        )
        self.assertFalse(ok_onw)
        self.assertIn("obs_pct_missing_baseline_amount", n_onw)

        # 다건 묶음에서 2번 상품이 14일 관측인데 '30일 평균' 표기 시 차단
        cap_multi_bad = (
            "🔥 <b>테스트A 5,000원 외 1건</b>\n"
            "<blockquote><b>📢 고지</b></blockquote>\n"
            "<b>1️⃣ 테스트A</b>\n"
            "   🏷️<b>정가대비 20%↓</b> <s>6,250원</s> → <b>5,000원</b>\n"
            "<b>2️⃣ 테스트B</b>\n"
            "   🔥<b>30%↓</b> 30일 평균 <s>10,000원</s> → <b>7,000원</b>"
        )
        ok_mb, _, n_mb = flyer_renderer.validate_and_sanitize_caption_before_publish(
            cap_multi_bad,
            [
                {"observed_days": 30, "sale_price": 5000, "orig_price": 6250},
                {"observed_days": 14, "sale_price": 7000, "orig_price": 10000},
            ],
        )
        self.assertFalse(ok_mb)
        self.assertIn("obs_period_exceeds_days", n_mb)

        # 상품명 '30일분' + observed_days 없음 -> 오탐 금지
        cap_30d_servings = (
            "🔥 <b>종근당 락토핏 30일분 · 8,900원</b>\n"
            "<blockquote><b>📢 고지</b></blockquote>\n"
            "<b>1️⃣ 종근당 락토핏 30일분</b>\n"
            "   <b>8,900원</b> · 무료배송"
        )
        ok_srv, _, n_srv = flyer_renderer.validate_and_sanitize_caption_before_publish(
            cap_30d_servings, [{"sale_price": 8900, "orig_price": 0}]
        )
        self.assertTrue(ok_srv, n_srv)

        # 5) deal_discovery._dealbago_detail 실제 관측 일수 라벨 일치 확인 (28일 vs 30일)
        now_dt = datetime(2027, 1, 2, 18, 0, tzinfo=dd.KST)

        def _make_db_page(n_days: int) -> bytes:
            base_day = now_dt.date() - timedelta(days=n_days - 1)
            history_arr = [
                {
                    "price": 5950 if i == n_days - 1 else 9615,
                    "observedAt": f"{(base_day + timedelta(days=i)).isoformat()}T03:00:00Z",
                }
                for i in range(n_days)
            ]
            flight_inner = (
                f'["$","$L3e",null,{{"productId":555111,"vendorItemId":"999"}}],'
                f'["$","$L61",null,{{"history":{json.dumps(history_arr, ensure_ascii=False)}}}]'
            )
            flight_escaped = json.dumps(flight_inner, ensure_ascii=False)
            buy_href = (
                "https://link.coupang.com/re/AFFSDP?lptag=AF0935226&subid=dealbago"
                "&pageKey=555111&itemId=222&vendorItemId=999"
            )
            ld_prod = json.dumps(
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "신지모루 방수팩",
                    "image": ["https://thumbnail.coupangcdn.com/thumbnails/remote/230x230ex/image/test.jpg"],
                    "offers": {
                        "@type": "Offer",
                        "price": 5950,
                        "priceCurrency": "KRW",
                        "availability": "https://schema.org/InStock",
                    },
                },
                ensure_ascii=False,
            )
            return (
                f'<html><body>'
                f'<div><span>🚀 로켓배송</span><h1>신지모루 방수팩</h1>'
                f'<a href="{buy_href}">쿠팡에서 구매하기</a></div>'
                f'<script type="application/ld+json">{ld_prod}</script>'
                f'<script>self.__next_f.push([1,{flight_escaped}])</script>'
                f'</body></html>'
            ).encode("utf-8")

        res_28 = dd._dealbago_detail(
            "555111", "222", "999", 5950, lambda _u: _make_db_page(28), now_dt, strict_automated=True
        )
        self.assertEqual(res_28["observed_days"], 28)
        self.assertEqual(res_28["comparison_label"], "28일 평균")
        res_30 = dd._dealbago_detail(
            "555111", "222", "999", 5950, lambda _u: _make_db_page(30), now_dt, strict_automated=True
        )
        self.assertEqual(res_30["observed_days"], 30)
        self.assertEqual(res_30["comparison_label"], "30일 평균")


if __name__ == "__main__":
    unittest.main()
