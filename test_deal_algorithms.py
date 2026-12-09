import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import deal_algorithms as alg
import flyer_renderer as fr
import price_history as ph
import push_deals
from PIL import Image


class DealAlgorithmsTests(unittest.TestCase):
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
        vel = alg.compute_reaction_velocity(
            9,
            13,
            {"first_seen_at": first_seen_at, "first_votes": 1},
            now_dt=now_dt,
        )
        self.assertTrue(vel["is_fast_surge"])
        self.assertEqual(vel["delta_votes"], 8)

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
            "sale_price": 14900,
            "discount_rate": 40,
            "shipping_label": "무료배송",
            "deeplink": "https://link.coupang.com/a/surge1",
            "votes": 9,
            "comments": 13,
            "downvotes": 0,
            "is_fast_surge": True,
            "positive_hits": 2,
            "trap_hits": 0,
        }
        self.assertTrue(push_deals._is_breaking_solo_eligible(surge_item))
        reason_txt = push_deals._build_breaking_reason(surge_item)
        self.assertEqual(reason_txt, "단시간 반응 급상승 (추천 9 · 댓글 13)")
        surge_item["breaking_reason"] = reason_txt
        cap, _ = fr.format_flyer_caption_and_buttons([surge_item], batch_mode="breaking_solo")
        self.assertIn("📌 <b>속보 근거</b>: 단시간 반응 급상승 (추천 9 · 댓글 13)", cap)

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
            {"deal_id": "g1", "product_id": "72001", "source": "arca", "clean_title": "코카콜라 제로 24캔", "orig_price": 24000, "sale_price": 14000, "discount_rate": 41, "comparison_label": "30일 평균", "is_30d_low": True, "cross_source_count": 2, "votes": 10, "comments": 5, "category": "food", "shipping_label": "무료배송", "deeplink": "https://link.coupang.com/a/g1", "queued_at": slot2_ts - 600},
            {"deal_id": "g2", "product_id": "72002", "source": "ppomppu", "clean_title": "농심 신라면 20봉", "orig_price": 20000, "sale_price": 13000, "discount_rate": 35, "comparison_label": "3주 평균", "votes": 8, "comments": 4, "category": "food", "shipping_label": "무료배송", "deeplink": "https://link.coupang.com/a/g2", "queued_at": slot2_ts - 500},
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
        self.assertEqual(candidates, [])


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


if __name__ == "__main__":
    unittest.main()
