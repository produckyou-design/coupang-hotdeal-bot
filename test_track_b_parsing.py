"""실제 push_deals.process_deal을 거치는 Track B 파싱·구성키·대기열·관측 DB 회귀 테스트."""

import os
import tempfile
import unittest
from unittest.mock import patch

os.environ["DEAL_PUSHER_LOG_FILE"] = ""

import price_history
import push_deals


class TrackBParsingRegressionTests(unittest.TestCase):
    def test_package_math_is_independent_of_title_order_for_food_and_household(self):
        from itertools import permutations
        for name, spec, per_item, kind in (
            ("과일주스", "200ml", 200, "per_100ml"),
            ("생수", "1.5L", 1500, "per_100ml"),
            ("견과류", "125g", 125, "per_100g"),
            ("주방세제", "0.75L", 750, "per_100ml"),
            ("분말세제", "1.2kg", 1200, "per_100g"),
        ):
            for n in (2, 4, 8, 12, 24):
                for parts in permutations((f"{n}개", "1개입", spec)):
                    title = name + ", " + ", ".join(parts)
                    with self.subTest(title=title):
                        m = price_history.compute_effective_unit_metrics(title, 12000)
                        self.assertEqual(m["unit_count"], n)
                        self.assertEqual(m[kind], round(12000 * 100 / (n * per_item), 2))
                        self.assertEqual(m["per_unit"], 12000 / n)
        for title in ("물약병 12ml 100개", "종이컵 180ml 100개", "소분 용기 50ml 100개",
                      "테이크아웃 컵 300ml 100개", "위생 봉투 10리터 100매", "보관 용기 30ml 100개"):
            with self.subTest(title=title):
                m = price_history.compute_effective_unit_metrics(title, 5400)
                self.assertEqual(m["per_unit"], 54)
                self.assertIsNone(m["per_100ml"])
        self.assertEqual(price_history.compute_effective_unit_metrics(
            "꼬깔콘 군옥수수맛 지퍼백, 235g, 1개", 2700)["metric_type"], "per_100g")
        self.assertEqual(price_history.compute_effective_unit_metrics(
            "가나 아이스 초코 크럼블바 (냉동), 16개, 1개입, 80ml", 15930)["display_unit"], "100ml당 1,245원")
        for title in ("혼합 구성 10p, 400g, 10개", "주스 1+1 500ml", "세제 2L 4개 8개", "간식 200g 2개 (총 600g)"):
            self.assertFalse(price_history.compute_effective_unit_metrics(title, 12000))

    def test_ice_cream_pack_order_and_bag_capacity_never_change_denominator(self):
        from itertools import permutations
        import flyer_renderer

        ice = "빙그레 바밤바 아이스크림 (냉동)"
        bag = "청소해결사 튼튼한 마트 손잡이 봉투 흑색"
        for fields in permutations(("8개", "1개입", "70ml")):
            title = ice + ", " + ", ".join(fields)
            with self.subTest(title=title):
                result = price_history.compute_effective_unit_metrics(title, 4320)
                self.assertEqual(result["config_sig"], "vol:70ml:n8")
                self.assertEqual(result["per_100ml"], 771.43)
                self.assertEqual(result["per_unit"], 540)
                self.assertEqual(result["display_unit"], "100ml당 771원")
                self.assertEqual(flyer_renderer.extract_unit_part(title, "100ml당 6,171원", 4320),
                                 "100ml당 771원 · 8개")
        for fields in permutations(("100매입", "20L", "1개")):
            title = bag + " " + ", ".join(fields)
            with self.subTest(title=title):
                result = price_history.compute_effective_unit_metrics(title, 5300)
                self.assertEqual(result["metric_type"], "per_매")
                self.assertIsNone(result["per_100ml"])
                self.assertEqual(result["unit_count"], 100)
                self.assertEqual(result["display_unit"], "1매당 53원")
                self.assertEqual(flyer_renderer.extract_unit_part(title, "1L당 265원", 5300),
                                 "1매당 53원 · 100매")
        for spec in ("70ml×8개", "70mlX8", "8×70ml", "8개 70ml", "70ml, 4개입, 2개", "2팩, 4개입, 70ml",
                     "8개 총 560ml", "총 560ml 8개", "70ml 8개 (총 560ml)"):
            with self.subTest(spec=spec):
                self.assertEqual(price_history.compute_effective_unit_metrics(ice + " " + spec, 4320)["per_100ml"], 771.43)
        for spec in ("20L 50매 x 2팩", "50매입, 20리터, 2개", "2팩, 20L, 50매", "20L 100장", "20L 50매×2"):
            with self.subTest(spec=spec):
                self.assertEqual(price_history.compute_effective_unit_metrics(bag + " " + spec, 5300)["display_unit"], "1매당 53원")
        self.assertNotEqual(price_history.extract_config_signature(bag + " 20L 100매"),
                            price_history.extract_config_signature(bag + " 30L 100매"))

    def test_unknown_unit_suppressed_and_stale_labels_rechecked_at_dispatch(self):
        import flyer_renderer
        for title in ("봉투 20L", "쓰레기봉투 20L 2팩", "봉투 20L 30L 100매",
                      "아이스크림 70ml 8개 12개", "아이스크림 70ml 8개 (총 420ml)",
                      "아이스크림 70ml 8개 (총 6개)"):
            with self.subTest(title=title):
                self.assertFalse(price_history.compute_effective_unit_metrics(title, 5300))
                self.assertEqual(push_deals.compute_unit_pricing(title, 5300), "")
                self.assertEqual(flyer_renderer.format_intuitive_unit_label(title, 5300, "1L당 265원"), "")
        for title, sale, old, expected in (
            ("빙그레 바밤바 아이스크림 (냉동), 8개, 1개입, 70ml", 4320, "100ml당 6,171원", "100ml당 771원"),
            ("청소해결사 튼튼한 마트 손잡이 봉투 흑색 100매입, 20L, 1개", 5300, "1L당 265원", "1매당 53원"),
        ):
            item = dict(clean_title=title, sale_price=sale, orig_price=sale*2, discount_rate=50,
                        unit_info=old, source="jirum", deal_id="test", deeplink="https://link.coupang.com/a/test")
            self.assertIn(expected, push_deals.compute_unit_pricing(title, sale))
            payload = push_deals._build_category_alert_payload(item)
            self.assertEqual(payload["unit_info"], expected)
            self.assertIn(expected, payload["caption"])
            self.assertNotIn(old, payload["caption"])
            self.assertIn(expected, flyer_renderer.build_card_chip(title, sale*2, sale, old))
            with patch.object(push_deals, "register_posted_message", return_value=True) as save:
                push_deals._register_posted_batch(1, payload["caption"], [item], [])
            self.assertEqual(save.call_args.args[3][0]["unit_info"], expected)

    def test_lowchart_requires_same_offer_in_partner_search(self):
        import deal_discovery as discovery
        from unittest.mock import MagicMock, Mock
        from datetime import datetime

        listing = """
        <div class="rc-card"><a data-lc-cta-name="card_title">골프 점퍼</a>
        <a class="rc-card-meta-link" href="/123-456" data-lc-vendor-item-id="789">
        <span class="d-cp-price">39,000 원</span></a></div>"""
        row, = discovery.list_price_drops(lambda url: listing)
        self.assertEqual(row["id"], "lowchart_123-456_789_39000")
        chart = """
        <script type="application/ld+json">{"@type":"Product","sku":"123-456","name":"골프 점퍼",
        "offers":{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":39000},
        "aggregateRating":{"@type":"AggregateRating","ratingValue":4.7,"reviewCount":500},
        "description":"(12/2 기준)","additionalProperty":[
        {"name":"관측 평균가","value":"78,000원"},
        {"name":"관측 최저가","value":"39,000원"},
        {"name":"관측 최고가","value":"89,000원"},
        {"name":"배송","value":"로켓배송"}]}</script>3주 평균<a data-lc-vendor-item-id="789">쿠팡에서 보기</a>"""
        now = datetime(2026, 12, 2, 12, tzinfo=discovery.KST)
        url = "https://link.coupang.com/re/AFFSDP?pageKey=123&itemId=456&vendorItemId=789"
        def parse(**overrides):
            item = dict(productId=123, productPrice=39000, productUrl=url, isRocket=True)
            item.update(overrides)
            search = Mock(return_value={"rCode": "0", "data": {"productData": [item]}})
            return discovery.parse_price_drop(row, lambda _: chart, search, now)
        self.assertEqual(parse()["comparison_price"], 78000)
        self.assertEqual(parse(productUrl=url.replace("789", "333"))["skip_reason"], "unverified_option")
        self.assertEqual(parse(productPrice=46000)["skip_reason"], "unconfirmed_price")
        self.assertEqual(parse(isRocket=False)["skip_reason"], "unconfirmed_shipping")

    def test_new_product_link_preserves_affiliate_tags_and_options(self):
        product = "https://www.coupang.com/vp/products/123?itemId=456&vendorItemId=789"
        good = "https://link.coupang.com/re/AFFSDP?pageKey=123&itemId=456&vendorItemId=789&lptag=test&subid=tglowchartnp"
        api = push_deals.coupang_api
        for link in (good, good.replace("&lptag=test", ""), good.replace("tglowchartnp", "other"),
                     good.replace("789", "777"), good.replace("123", "124"), good.replace("/re/AFFSDP", "/a/test")):
            with self.subTest(link=link), patch.object(api, "create_deeplink", return_value={
                "rCode": "0", "data": [{"landingUrl": link, "shortenUrl": "https://link.coupang.com/a/test"}],
            }):
                if link == good:
                    self.assertEqual(
                        api.create_verified_product_link(product, "tglowchartnp"),
                        "https://link.coupang.com/a/test",
                    )
                else:
                    with self.assertRaises(ValueError):
                        api.create_verified_product_link(product, "tglowchartnp")

        no_sub = "https://link.coupang.com/re/AFFSDP?pageKey=123&itemId=456&vendorItemId=789&lptag=test"
        with patch.object(api, "create_deeplink", return_value={
            "rCode": "0", "data": [{"landingUrl": no_sub, "shortenUrl": ""}],
        }) as mock_dl:
            self.assertEqual(api.create_verified_product_link(product, ""), no_sub)
            mock_dl.assert_called_once_with([product], sub_id=None)

    def test_process_deal_marks_seen_on_link_validation_value_error(self):
        deal_perm = {"id": "arca_perm_link", "title": "테스트 생수 2L 12병", "link": "https://arca.live/b/hotdeal/1", "votes": 5, "downvotes": 0, "comments": 2}
        deal_trans = {"id": "arca_trans_link", "title": "테스트 생수 2L 12병", "link": "https://arca.live/b/hotdeal/2", "votes": 5, "downvotes": 0, "comments": 2}
        detail_fn = lambda pid: (lambda _u: {
            "coupang_url": f"https://www.coupang.com/vp/products/{pid}?itemId=11&vendorItemId=22",
            "body_text": "정가 20,000원 -> 특가 15,000원 무료배송",
            "extracted_title": "테스트 생수 2L 12병",
            "extracted_shipping": "무료배송",
        })
        seen_perm = set()
        with patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "_fetch_discovery_page", return_value=b""), \
             patch.object(push_deals.coupang_api, "create_verified_product_link", side_effect=ValueError("옵션 불일치")):
            self.assertFalse(push_deals.process_deal(deal_perm, detail_fn("90001"), "arca", seen_perm, flyer_queue=[], ocr_cache={}))
        self.assertIn("arca_perm_link", seen_perm)

        seen_trans = set()
        with patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "_fetch_discovery_page", return_value=b""), \
             patch.object(push_deals.coupang_api, "create_verified_product_link", side_effect=RuntimeError("network")):
            self.assertFalse(push_deals.process_deal(deal_trans, detail_fn("90002"), "arca", seen_trans, flyer_queue=[], ocr_cache={}))
        self.assertNotIn("arca_trans_link", seen_trans)

    def test_ppomppu_uses_article_product_and_real_title(self):
        from unittest.mock import MagicMock, Mock

        markup = """
        <aside><a href="https://www.coupang.com/vp/products/999">배너</a></aside>
        <div id="topTitle"><div class="topTitle-title"><h1>자석 밀폐 보관클립</h1></div>
        <li class="topTitle-link"><a href="https://s.ppomppu.co.kr/?idno=123">
        https://www.coupang.com/vp/products/123?itemId=456&amp;vendorItemId=789</a></li></div>
        <div class="board-contents">과자 봉지를 닫을 때 씁니다.</div>
        <script>var G_CMT_CNT = 0;</script>"""
        response = Mock(status_code=200, headers={}, text=markup)
        with patch.object(push_deals.requests, "get", return_value=response), patch.object(push_deals.time, "sleep"):
            parse = push_deals.parse_ppomppu_detail
            url = "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=123"
            detail = parse(url)
            self.assertEqual(detail["coupang_url"], "https://www.coupang.com/vp/products/123?itemId=456&vendorItemId=789")
            self.assertEqual(price_history.classify_deal_category("자석 밀폐 보관클립", detail["body_text"]), "living")
            response.text = markup.replace("<h1>", "<h1>[품절] ")
            self.assertIsNone(parse(url))
            response.text = markup.replace('class="topTitle-link"', 'class="광고"')
            self.assertIsNone(parse(url))

    def test_ppomppu_mobile_fallback_decodes_base64_link_box(self):
        import base64
        from unittest.mock import MagicMock, Mock

        full_url = "https://www.coupang.com/vp/products/9830784864?itemId=29445231728&vendorItemId=96354618192"
        b64 = base64.b64encode(full_url.encode("utf-8")).decode("ascii")
        mobile_markup = f"""
        <aside><a href="https://www.coupang.com/vp/products/999">배너</a></aside>
        <h4>[쿠팡] 오키지 다용도 자석 밀폐 보관클립 6개 (7,900원/무료)</h4>
        <div class="link-box"><a href="https://s.ppomppu.co.kr?idno=ppomppu_753513&amp;target={b64}">https://www.coupang.com/vp/products...</a></div>
        <div class="cont">개당 천원대라 괜찮네요.</div>
        <script>var G_CMT_CNT = 0;</script>"""
        blocked = Mock(status_code=403, headers={}, text="Forbidden")
        mobile_ok = Mock(status_code=200, headers={"content-type": "text/html; charset=euc-kr"}, text=mobile_markup)
        url = "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=753513"
        with patch.object(push_deals.requests, "get", side_effect=[blocked, mobile_ok]), patch.object(push_deals.time, "sleep"):
            detail = push_deals.parse_ppomppu_detail(url)
        self.assertIsNotNone(detail)
        self.assertEqual(detail["coupang_url"], full_url)

        desktop_short = f"""
        <div id="topTitle"><div class="topTitle-title"><h1>보관클립</h1></div>
        <li class="topTitle-link"><a href="https://s.ppomppu.co.kr?idno=753513&amp;target={b64}">구매링크</a></li></div>
        <div class="board-contents">좋습니다 (https://www.coupang.com/vp/products/111?itemId=222)</div>
        <script>var G_CMT_CNT = 0;</script>"""
        ok_resp = Mock(status_code=200, headers={"content-type": "text/html; charset=utf-8"}, text=desktop_short)
        with patch.object(push_deals.requests, "get", return_value=ok_resp), patch.object(push_deals.time, "sleep"):
            self.assertEqual(push_deals.parse_ppomppu_detail(url)["coupang_url"], full_url)
            ok_resp.text = desktop_short.replace('class="topTitle-link"', 'class="광고"')
            self.assertEqual(
                push_deals.parse_ppomppu_detail(url)["coupang_url"],
                "https://www.coupang.com/vp/products/111?itemId=222",
            )

    def test_ppomppu_failed_desktop_response_records_cooldown(self):
        import requests

        blocked = requests.Response()
        blocked.status_code = 403
        with patch.object(push_deals.requests, "get", return_value=blocked), \
             patch.object(push_deals, "_collect_ppomppu_mobile_and_rss", return_value=([], False, None, [], [])), \
             patch.object(push_deals, "_record_source_http_block") as record:
            self.assertEqual(push_deals.collect_ppomppu_deals(1), [])
        record.assert_called_once_with("ppomppu", blocked)

    def test_coupang_reversed_count_and_size_match_published_sunscreen(self):
        for title in ["선로션 SPF30 PA+++, 2개, 50ml", "선로션 SPF30 PA+++, 50ml, 2개"]:
            unit = price_history.compute_effective_unit_metrics(title, 9900)
            self.assertEqual(unit["per_100ml"], 9900)
            self.assertEqual(unit["per_unit"], 4950)
        self.assertEqual(price_history.compute_effective_unit_metrics("선로션, 50ml", 9900)["per_100ml"], 19800)

    def test_discovery_price_mismatch_has_bounded_rechecks(self):
        deal = {"id": "jirum_1", "title": "테스트 상품", "link": "https://example.test/deal"}
        seen = set()
        db = push_deals.get_price_db()
        parser = lambda _: {"skip_reason": "unconfirmed_price", "price_check": {
            "option": "123-456", "reported": 2800, "observed": 3160, "other_reasons": ["stale_quote"],
        }}
        def check():
            return push_deals.process_deal(deal, parser, "jirum", seen, ocr_cache={})
        with self.assertLogs(push_deals.logger, level="INFO") as messages:
            self.assertFalse(check())
        self.assertIn("옵션=123-456 제보가=2800 비교가=3160 추가 사유=stale_quote", "\n".join(messages.output))
        self.assertNotIn(deal["id"], seen)
        pending0 = db.get_pending_wait("jirum:jirum_1")
        self.assertEqual(push_deals._wait_recheck_min_minutes(pending0), 15)
        self.assertEqual(db.should_skip_wait_recheck("jirum:jirum_1", push_deals._wait_recheck_min_minutes(pending0))[1], "cooldown")
        with patch.object(db, "should_skip_wait_recheck", return_value=(False, "")):
            expected_backoffs = [25, 35, 45, 45]
            for expected_min in expected_backoffs:
                self.assertFalse(check())
                self.assertNotIn(deal["id"], seen)
                cur_pending = db.get_pending_wait("jirum:jirum_1")
                self.assertEqual(push_deals._wait_recheck_min_minutes(cur_pending), expected_min)
            self.assertFalse(check())
        self.assertIn(deal["id"], seen)
        self.assertIsNone(db.get_pending_wait("jirum:jirum_1"))

        perm_deal = {"id": "jirum_2", "title": "영구 탈락 상품", "link": "https://example.test/deal2"}
        perm_parser = lambda _: {"skip_reason": "unconfirmed_price", "price_check": {
            "option": "123-789", "reported": 2800, "observed": 3160, "other_reasons": ["unverified_option"],
        }}
        self.assertFalse(push_deals.process_deal(perm_deal, perm_parser, "jirum", seen, ocr_cache={}))
        self.assertIn(perm_deal["id"], seen)
        self.assertIsNone(db.get_pending_wait("jirum:jirum_2"))

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = self._tmp.name
        self._orig_globals = {
            "SEEN_FILE": push_deals.SEEN_FILE,
            "QUOTA_FILE": push_deals.QUOTA_FILE,
            "QUEUE_FILE": push_deals.QUEUE_FILE,
            "TRACKER_FILE": push_deals.TRACKER_FILE,
            "OCR_CACHE_FILE": push_deals.OCR_CACHE_FILE,
            "PRICE_DB_FILE": push_deals.PRICE_DB_FILE,
            "LOCK_FILE_PATH": push_deals.LOCK_FILE_PATH,
            "BOT_TOKEN": push_deals.BOT_TOKEN,
        }
        push_deals.SEEN_FILE = os.path.join(tmp, "seen_deals.json")
        push_deals.QUOTA_FILE = os.path.join(tmp, "post_quota.json")
        push_deals.QUEUE_FILE = os.path.join(tmp, "flyer_queue.json")
        push_deals.TRACKER_FILE = os.path.join(tmp, "sales_tracker.json")
        push_deals.OCR_CACHE_FILE = os.path.join(tmp, "ocr_cache.json")
        push_deals.PRICE_DB_FILE = os.path.join(tmp, "price_history.db")
        push_deals.LOCK_FILE_PATH = os.path.join(tmp, "deal_pusher.lock")
        push_deals._PRICE_DB_CACHE.clear()
        push_deals._PACK_HISTORY.clear()
        push_deals._POSTED_PRODUCTS.clear()
        self._orig_blocked_sources = set(push_deals._RUN_BLOCKED_SOURCES)
        push_deals._RUN_BLOCKED_SOURCES.clear()
        push_deals._reset_search_api_budget()
        push_deals.BOT_TOKEN = "test-token"
        self._orig_disable_tracker = os.environ.get("DISABLE_LIVE_CLICK_TRACKER")
        os.environ["DISABLE_LIVE_CLICK_TRACKER"] = "1"
        self._net_patches = [
            patch.object(push_deals, "send_telegram_photo_bytes", return_value=True),
            patch.object(push_deals, "send_telegram", return_value=True),
            patch.object(push_deals.coupang_api, "search_products", return_value={"data": []}),
            patch.object(push_deals, "register_tracked_link", side_effect=lambda url, **_kw: url),
            patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())),
        ]
        for p in self._net_patches:
            p.start()
        self.db = push_deals.get_price_db()

    def tearDown(self) -> None:
        for p in reversed(self._net_patches):
            p.stop()
        push_deals._PRICE_DB_CACHE.clear()
        push_deals._PACK_HISTORY.clear()
        push_deals._POSTED_PRODUCTS.clear()
        push_deals._RUN_BLOCKED_SOURCES.clear()
        push_deals._RUN_BLOCKED_SOURCES.update(self._orig_blocked_sources)
        if self._orig_disable_tracker is None:
            os.environ.pop("DISABLE_LIVE_CLICK_TRACKER", None)
        else:
            os.environ["DISABLE_LIVE_CLICK_TRACKER"] = self._orig_disable_tracker
        for k, v in self._orig_globals.items():
            setattr(push_deals, k, v)
        self._tmp.cleanup()

    def _run_process_deal(
        self,
        deal_id: str,
        title: str,
        body_text: str,
        product_id: str,
        extra_shipping: str = "무료배송",
        votes: int = 5,
        comments: int = 2,
        enable_track_b2: bool = True,
        source_name: str = "arca",
    ):
        seen = set()
        flyer_queue = []
        ocr_cache = {}

        def fake_detail(_url: str):
            return {
                "coupang_url": f"https://www.coupang.com/vp/products/{product_id}",
                "body_text": body_text,
                "img_url": None,
                "ocr_img_urls": [],
                "extracted_title": title,
                "extracted_shipping": extra_shipping,
            }

        deal = {
            "id": deal_id,
            "title": title,
            "link": f"https://arca.live/b/hotdeal/{product_id}",
            "votes": votes,
            "downvotes": 0,
            "comments": comments,
            "hits": 0,
        }
        with (
            patch.object(push_deals, "ENABLE_TRACK_B2_NO_ORIG_FOOD", enable_track_b2),
            patch.object(
                push_deals.coupang_api,
                "create_verified_product_link",
                return_value=f"https://link.coupang.com/a/{product_id}",
            ),
        ):
            ok = push_deals.process_deal(
                deal,
                fake_detail,
                source_name,
                seen,
                flyer_queue=flyer_queue,
                ocr_cache=ocr_cache,
            )
        return ok, seen, flyer_queue

    def _fetch_observations(self, product_id: str):
        with self.db._connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM price_observations WHERE product_id = ?",
                    (product_id,),
                ).fetchall()
            ]

    def test_case1_body_option_price_pairs_conflict_holds_wait(self):
        ok, seen, queue = self._run_process_deal(
            deal_id="arca_case1",
            title="생수 500ml 40병 9,900원",
            body_text="20병 9,900원 / 40병 17,900원\n무료배송",
            product_id="30001",
            extra_shipping="무료배송",
        )
        self.assertFalse(ok)
        self.assertEqual(len(queue), 0)
        self.assertNotIn("arca_case1", seen)
        self.assertEqual(len(self._fetch_observations("30001")), 0)

        wait_row = self.db.get_pending_wait("arca:arca_case1")
        self.assertIsNotNone(wait_row)
        self.assertEqual(wait_row["reason"], "wait")

    def test_community_image_conflict_waits_before_recording_or_sending(self):
        title = "콘칲, 70g, 16개 1,510원"
        with patch.object(push_deals, "get_or_extract_ocr_text", return_value=("44% 1 5,100원 (10g당 135원)", False)):
            ok, seen, queue = self._run_process_deal("arca_wrong", title, "무료배송", "30088")
        self.assertFalse(ok)
        self.assertFalse(queue)
        self.assertNotIn("arca_wrong", seen)
        self.assertFalse(self._fetch_observations("30088"))
        self.assertEqual(self.db.get_pending_wait("arca:arca_wrong")["reason"], "image_mismatch")
        self.assertFalse(push_deals._community_price_issue(
            "arca", title, {}, 15100, {"final_price": 15100}, "44% 1 5,100원 (10g당 135원)"))

    def test_ruliweb_uses_full_detail_title_and_rejects_unconfirmed_ocr(self):
        from unittest.mock import MagicMock
        title = "[쿠팡] 삼성 비스포크 905L 4도어 냉장고 (와우회원 1,015,280원/무료)"
        response = MagicMock(status_code=200, text=(
            f'<span class="subject_inner_text">{title}</span>'
            '<div class="view_content"><a href="https://www.coupang.com/vp/products/123?itemId=456">링크</a></div>'
        ))
        with patch.object(push_deals.requests, "get", return_value=response):
            detail = push_deals.parse_ruliweb_detail("https://bbs.ruliweb.com/market/board/1020/read/123")
        self.assertEqual(detail["extracted_title"], title)
        self.assertEqual(push_deals.parse_pricing_details(title, "", "9,900원")["final_price"], 1015280)
        with patch.object(push_deals, "get_or_extract_ocr_text", return_value=("9,900원", False)):
            ok, seen, queue = self._run_process_deal("ruliweb_cut", title.split("원/")[0] + "...",
                                                      "무료배송", "30089", source_name="ruliweb")
        self.assertFalse(ok)
        self.assertNotIn("ruliweb_cut", seen)
        self.assertFalse(queue)
        self.assertFalse(self._fetch_observations("30089"))

    def test_case2_purchase_limit_excluded_while_real_bundle_preserved(self):
        ok, seen, queue = self._run_process_deal(
            deal_id="arca_case2_limit",
            title="생수 500ml 20병 (1인 2박스 구매 제한) 12,900원",
            body_text="무료배송",
            product_id="30002",
            extra_shipping="무료배송",
        )
        self.assertTrue(ok)
        self.assertIn("arca_case2_limit", seen)
        self.assertEqual(len(queue), 1)
        item = queue[0]
        self.assertEqual(item["option_key"], "pid:30002:cfg:vol:500ml:n20")
        self.assertEqual(item["unit_info"], "1L당 1,290원")
        self.assertIn("1L당 1,290원", item["evidence_note"])
        self.assertIn("20병", item["chip"])
        self.assertNotIn("2박스", item["chip"])

        obs = self._fetch_observations("30002")
        self.assertEqual(len(obs), 1)
        self.assertEqual(obs[0]["option_key"], "pid:30002:cfg:vol:500ml:n20")
        self.assertEqual(obs[0]["shipping_type"], "free")
        self.assertEqual(obs[0]["total_price"], 12900)
        self.assertEqual(obs[0]["metric_type"], "per_100ml")
        self.assertAlmostEqual(obs[0]["metric_value"], 129.0, places=2)

        # 실제 묶음 구성 '500ml 20병 2박스' -> 40병(1L당 645원) 유지 검증
        ok_b, _seen_b, queue_b = self._run_process_deal(
            deal_id="arca_case2_bundle",
            title="생수 500ml 20병 2박스 12,900원",
            body_text="무료배송",
            product_id="30020",
            extra_shipping="무료배송",
        )
        self.assertTrue(ok_b)
        self.assertEqual(len(queue_b), 1)
        self.assertEqual(queue_b[0]["option_key"], "pid:30020:cfg:vol:500ml:n40")
        self.assertEqual(queue_b[0]["unit_info"], "1L당 645원")
        obs_b = self._fetch_observations("30020")
        self.assertEqual(len(obs_b), 1)
        self.assertEqual(obs_b[0]["option_key"], "pid:30020:cfg:vol:500ml:n40")
        self.assertAlmostEqual(obs_b[0]["metric_value"], 64.5, places=2)

    def test_case3_thousands_comma_volume_parsed_fully(self):
        ok, _seen, queue = self._run_process_deal(
            deal_id="arca_case3_comma",
            title="생수 1,500ml 12병 18,000원",
            body_text="무료배송",
            product_id="30003",
            extra_shipping="무료배송",
        )
        self.assertTrue(ok)
        self.assertEqual(len(queue), 1)
        item = queue[0]
        self.assertEqual(item["option_key"], "pid:30003:cfg:vol:1500ml:n12")
        self.assertEqual(item["unit_info"], "1L당 1,000원")
        self.assertIn("1L당 1,000원", item["evidence_note"])

        obs = self._fetch_observations("30003")
        self.assertEqual(len(obs), 1)
        self.assertEqual(obs[0]["option_key"], "pid:30003:cfg:vol:1500ml:n12")
        self.assertEqual(obs[0]["total_price"], 18000)
        self.assertEqual(obs[0]["metric_type"], "per_100ml")
        self.assertAlmostEqual(obs[0]["metric_value"], 100.0, places=2)

    def test_existing_duplicate_parenthetical_40_case_preserved(self):
        with patch.object(push_deals, "ALLOW_PAID_SHIPPING", True):
            ok, _seen, queue = self._run_process_deal(
                deal_id="arca_case4_dup",
                title="생수 500ml 40개 (40병) 9,900원",
                body_text="배송비 3,000원",
                product_id="30004",
                extra_shipping="배송비 3,000원",
            )
        self.assertTrue(ok)
        self.assertEqual(len(queue), 1)
        item = queue[0]
        self.assertEqual(item["option_key"], "pid:30004:cfg:vol:500ml:n40")
        self.assertEqual(item["shipping_fee"], 3000)
        self.assertEqual(item["unit_info"], "1L당 645원 (배송포함)")

        obs = self._fetch_observations("30004")
        self.assertEqual(len(obs), 1)
        self.assertEqual(obs[0]["option_key"], "pid:30004:cfg:vol:500ml:n40")
        self.assertEqual(obs[0]["shipping_type"], "paid")
        self.assertEqual(obs[0]["total_price"], 12900)
        self.assertAlmostEqual(obs[0]["metric_value"], 64.5, places=2)

    def test_single_body_restatement_passes_and_single_conflict_waits(self):
        ok_match, _s1, q_match = self._run_process_deal(
            deal_id="arca_match",
            title="생수 500ml 40병 17,900원",
            body_text="40병 17,900원 무료배송 (1병당 448원)",
            product_id="30005",
            extra_shipping="무료배송",
        )
        self.assertTrue(ok_match)
        self.assertEqual(len(q_match), 1)
        self.assertEqual(q_match[0]["option_key"], "pid:30005:cfg:vol:500ml:n40")

        ok_conf, _s2, q_conf = self._run_process_deal(
            deal_id="arca_single_conflict",
            title="생수 500ml 40병 9,900원",
            body_text="40병 17,900원 무료배송",
            product_id="30006",
            extra_shipping="무료배송",
        )
        self.assertFalse(ok_conf)
        self.assertEqual(len(q_conf), 0)
        self.assertEqual(len(self._fetch_observations("30006")), 0)
        self.assertIsNotNone(self.db.get_pending_wait("arca:arca_single_conflict"))

    def test_case_body_option_price_with_particles_and_gijun_holds_wait(self):
        for deal_id, pid, body_text in (
            (
                "arca_particle_pairs",
                "30007",
                "20병은 9,900원, 40병은 17,900원입니다.\n무료배송",
            ),
            (
                "arca_gijun_pairs",
                "30008",
                "20병 기준 9,900원 / 40병 기준 17,900원\n무료배송",
            ),
        ):
            with self.subTest(deal_id=deal_id):
                ok, seen, queue = self._run_process_deal(
                    deal_id=deal_id,
                    title="생수 500ml 40병 9,900원",
                    body_text=body_text,
                    product_id=pid,
                    extra_shipping="무료배송",
                )
                self.assertFalse(ok)
                self.assertEqual(len(queue), 0)
                self.assertNotIn(deal_id, seen)
                self.assertEqual(len(self._fetch_observations(pid)), 0)
                wait_row = self.db.get_pending_wait(f"arca:{deal_id}")
                self.assertIsNotNone(wait_row)
                self.assertEqual(wait_row["reason"], "wait")

        # 단일 구성 + 단가·배송비 병기 정상 문구 오탐 없음 확인
        with patch.object(push_deals, "ALLOW_PAID_SHIPPING", True):
            ok_clean, _s, q_clean = self._run_process_deal(
                deal_id="arca_gijun_single_ok",
                title="생수 500ml 40병 17,900원",
                body_text="40병 기준 17,900원 (1L당 1,045원, 배송비 3,000원)",
                product_id="30009",
                extra_shipping="배송비 3,000원",
            )
        self.assertTrue(ok_clean)
        self.assertEqual(len(q_clean), 1)
        self.assertEqual(q_clean[0]["option_key"], "pid:30009:cfg:vol:500ml:n40")
        self.assertEqual(q_clean[0]["unit_info"], "1L당 1,045원 (배송포함)")

    def test_case_paren_real_qty_preserved_alongside_purchase_limit(self):
        ok, seen, queue = self._run_process_deal(
            deal_id="arca_paren_qty_limit",
            title="생수 500ml (20병, 1인 2박스 구매 제한) 12,900원",
            body_text="무료배송",
            product_id="30010",
            extra_shipping="무료배송",
        )
        self.assertTrue(ok)
        self.assertIn("arca_paren_qty_limit", seen)
        self.assertEqual(len(queue), 1)
        item = queue[0]
        self.assertEqual(item["option_key"], "pid:30010:cfg:vol:500ml:n20")
        self.assertEqual(item["unit_info"], "1L당 1,290원")
        self.assertIn("1L당 1,290원", item["evidence_note"])
        self.assertIn("20병", item["chip"])
        self.assertNotIn("2박스", item["chip"])

        obs = self._fetch_observations("30010")
        self.assertEqual(len(obs), 1)
        self.assertEqual(obs[0]["option_key"], "pid:30010:cfg:vol:500ml:n20")
        self.assertEqual(obs[0]["shipping_type"], "free")
        self.assertEqual(obs[0]["total_price"], 12900)
        self.assertEqual(obs[0]["metric_type"], "per_100ml")
        self.assertAlmostEqual(obs[0]["metric_value"], 129.0, places=2)

    def test_adjacent_shipping_preserves_option_price_and_conflicts_wait(self):
        # 쉼표 유무 및 정순/역순 배송비 표기에 무관하게 옵션 가격 17,900원 보존 확인
        for snippet in (
            "40병 기준 17,900원 배송비 3,000원",
            "40병 기준 17,900원, 배송비 3,000원",
            "40병 기준 17,900원 (3,000원 배송비)",
            "40병 기준 17,900원, (3,000원 배송비)",
        ):
            with self.subTest(snippet=snippet):
                pairs = price_history._extract_option_price_pairs(snippet)
                self.assertEqual(pairs, [("cnt:병:40", "cnt_t1", 40, 17900)])

        with patch.object(push_deals, "ALLOW_PAID_SHIPPING", True):
            for deal_id, pid, title, body_text in (
                (
                    "arca_adj_conflict_1",
                    "30011",
                    "생수 500ml 40병 9,900원",
                    "40병 기준 17,900원 배송비 3,000원",
                ),
                (
                    "arca_adj_conflict_2",
                    "30012",
                    "생수 500ml 40병 3,000원",
                    "40병 기준 17,900원 배송비 3,000원",
                ),
                (
                    "arca_adj_conflict_3",
                    "30013",
                    "생수 500ml 40병 9,900원",
                    "20병 기준 9,900원 / 40병 기준 17,900원 (3,000원 배송비)",
                ),
            ):
                with self.subTest(deal_id=deal_id):
                    ok, seen, queue = self._run_process_deal(
                        deal_id=deal_id,
                        title=title,
                        body_text=body_text,
                        product_id=pid,
                        extra_shipping="",
                    )
                    self.assertFalse(ok)
                    self.assertEqual(len(queue), 0)
                    self.assertNotIn(deal_id, seen)
                    self.assertEqual(len(self._fetch_observations(pid)), 0)
                    wait_row = self.db.get_pending_wait(f"arca:{deal_id}")
                    self.assertIsNotNone(wait_row)
                    self.assertEqual(wait_row["reason"], "wait")

    def test_adjacent_shipping_matching_single_option_passes_comma_independent(self):
        variants = (
            ("arca_adj_ok_1", "30014", "생수 500ml 40병 17,900원", "40병 기준 17,900원 배송비 3,000원"),
            ("arca_adj_ok_2", "30015", "생수 500ml 40병 17,900원", "40병 기준 17,900원, 배송비 3,000원"),
            ("arca_adj_ok_3", "30016", "생수 500ml 40병 17,900원", "40병 기준 17,900원 (3,000원 배송비)"),
            ("arca_adj_ok_4", "30017", "생수 500ml 40병 17,900원", "40병 기준 17,900원, (3,000원 배송비)"),
            ("arca_adj_ok_5", "30018", "생수 500ml 40병 17,900원 배송비 3,000원", "40병 기준 17,900원 배송비 3,000원"),
        )
        with patch.object(push_deals, "ALLOW_PAID_SHIPPING", True):
            for deal_id, pid, title, body_text in variants:
                with self.subTest(deal_id=deal_id):
                    ok, seen, queue = self._run_process_deal(
                        deal_id=deal_id,
                        title=title,
                        body_text=body_text,
                        product_id=pid,
                        extra_shipping="",
                    )
                    self.assertTrue(ok)
                    self.assertIn(deal_id, seen)
                    self.assertEqual(len(queue), 1)
                    item = queue[0]
                    self.assertEqual(item["sale_price"], 17900)
                    self.assertEqual(item["shipping_fee"], 3000)
                    self.assertEqual(item["unit_info"], "1L당 1,045원 (배송포함)")
                    self.assertIn("1L당 1,045원", item["evidence_note"])
                    self.assertEqual(item["option_key"], f"pid:{pid}:cfg:vol:500ml:n40")
                    self.assertEqual(item["clean_title"], "생수 500ml 40병")

                    obs = self._fetch_observations(pid)
                    self.assertEqual(len(obs), 1)
                    self.assertEqual(obs[0]["option_key"], f"pid:{pid}:cfg:vol:500ml:n40")
                    self.assertEqual(obs[0]["total_price"], 20900)
                    self.assertEqual(obs[0]["sale_price"], 17900)
                    self.assertEqual(obs[0]["shipping_fee"], 3000)
                    self.assertEqual(obs[0]["shipping_type"], "paid")
                    self.assertAlmostEqual(obs[0]["metric_value"], 104.5, places=2)

    def test_self_check_compact_multiplier_and_1in1hoe_limit(self):
        ok1, _s1, q1 = self._run_process_deal(
            deal_id="arca_sc_compact_x",
            title="생수 500ml 20병x2 12,900원",
            body_text="무료배송",
            product_id="30021",
            extra_shipping="무료배송",
        )
        self.assertTrue(ok1)
        self.assertEqual(q1[0]["option_key"], "pid:30021:cfg:vol:500ml:n40")
        self.assertEqual(q1[0]["unit_info"], "1L당 645원")

        ok2, _s2, q2 = self._run_process_deal(
            deal_id="arca_sc_1in1hoe",
            title="생수 500ml 20병 (1인 1회 2박스 제한) 12,900원",
            body_text="무료배송",
            product_id="30022",
            extra_shipping="무료배송",
        )
        self.assertTrue(ok2)
        self.assertEqual(q2[0]["option_key"], "pid:30022:cfg:vol:500ml:n20")
        self.assertEqual(q2[0]["unit_info"], "1L당 1,290원")
        self.assertIn("20병", q2[0]["chip"])
        self.assertNotIn("2박스", q2[0]["chip"])

    def test_self_check_arrow_equals_weight_and_bundle_conflicts(self):
        for deal_id, pid, title, body_text in (
            ("arca_sc_arrow", "30023", "생수 500ml 40병 9,900원", "20병 -> 9,900원 / 40병 -> 17,900원"),
            ("arca_sc_eq", "30024", "생수 500ml 40병 9,900원", "20병 = 9,900원 / 40병 = 17,900원"),
            ("arca_sc_wt_only", "30025", "삼겹살 1kg", "500g 8,900원 무료배송"),
            ("arca_sc_bundle_conf", "30026", "생수 500ml 20병 2박스 12,900원", "40병 기준 17,900원 무료배송"),
        ):
            with self.subTest(deal_id=deal_id):
                ok, seen, queue = self._run_process_deal(
                    deal_id=deal_id,
                    title=title,
                    body_text=body_text,
                    product_id=pid,
                    extra_shipping="무료배송",
                )
                self.assertFalse(ok)
                self.assertEqual(len(queue), 0)
                self.assertNotIn(deal_id, seen)
                self.assertEqual(len(self._fetch_observations(pid)), 0)
                self.assertIsNotNone(self.db.get_pending_wait(f"arca:{deal_id}"))

        ok_match, _sm, qm = self._run_process_deal(
            deal_id="arca_sc_bundle_match",
            title="생수 500ml 20병 2박스 12,900원",
            body_text="40병 기준 12,900원 무료배송",
            product_id="30027",
            extra_shipping="무료배송",
        )
        self.assertTrue(ok_match)
        self.assertEqual(qm[0]["option_key"], "pid:30027:cfg:vol:500ml:n40")
        self.assertEqual(qm[0]["unit_info"], "1L당 645원")

    def test_p0_shipping_parens_plus_newline_and_extra_free(self):
        # (3,000원 배송비 별도) / 배송비 +3,000원 -> 판매가 17,900원 + 배송비 3,000원 보존 (ALLOW_PAID_SHIPPING 허용 시)
        with patch.object(push_deals, "ALLOW_PAID_SHIPPING", True):
            for did, pid, title in (
                ("arca_ship_paren_byul", "40001", "생수 500ml 40병 17,900원 (3,000원 배송비 별도)"),
                ("arca_ship_plus", "40002", "생수 500ml 40병 17,900원 배송비 +3,000원"),
            ):
                with self.subTest(did=did):
                    ok, _s, q = self._run_process_deal(
                        deal_id=did,
                        title=title,
                        body_text="40병 기준 17,900원",
                        product_id=pid,
                        extra_shipping="",
                    )
                    self.assertTrue(ok)
                    self.assertEqual(q[0]["sale_price"], 17900)
                    self.assertEqual(q[0]["shipping_fee"], 3000)
                    self.assertEqual(q[0]["unit_info"], "1L당 1,045원 (배송포함)")
                    obs = self._fetch_observations(pid)
                    self.assertEqual(len(obs), 1)
                    self.assertEqual(obs[0]["total_price"], 20900)

        p_byul = push_deals.parse_pricing_details("생수 500ml 40병 17,900원 배송비 별도", "")
        self.assertEqual(p_byul["sale_price"], 17900)
        self.assertEqual(p_byul["shipping_fee"], 0)
        self.assertEqual(p_byul["shipping_type"], "paid")

        p_nl = push_deals.parse_pricing_details("생수 500ml 40병 17,900원", "배송비\n3,000원")
        self.assertEqual(p_nl["sale_price"], 17900)
        self.assertEqual(p_nl["shipping_fee"], 3000)

        s_free = push_deals.parse_shipping_details("생수 500ml 40병 17,900원", "", extra_shipping="무료")
        self.assertEqual(s_free["shipping_type"], "free")

    def test_p0_limited_stock_and_1in_single_serving_preserved(self):
        ok1, _s1, q1 = self._run_process_deal(
            deal_id="arca_stock_limit",
            title="생수 500ml 20병 수량 한정 12,900원",
            body_text="무료배송",
            product_id="40003",
            extra_shipping="무료배송",
        )
        self.assertTrue(ok1)
        self.assertEqual(q1[0]["option_key"], "pid:40003:cfg:vol:500ml:n20")
        self.assertEqual(q1[0]["unit_info"], "1L당 1,290원")

        ok2, _s2, q2 = self._run_process_deal(
            deal_id="arca_1in_serving",
            title="육개장 1인 6봉 12,900원",
            body_text="무료배송",
            product_id="40004",
            extra_shipping="무료배송",
        )
        self.assertTrue(ok2)
        self.assertEqual(q2[0]["option_key"], "pid:40004:cfg:cnt:봉:n6")
        self.assertEqual(q2[0]["unit_info"], "1봉당 2,150원")

        for did, pid, title in (
            ("arca_lim_v1", "40005", "생수 500ml 20병 (1회 최대 2박스) 12,900원"),
            ("arca_lim_v2", "40006", "생수 500ml 20병 (1인: 2박스 제한) 12,900원"),
        ):
            with self.subTest(did=did):
                ok_v, _sv, q_v = self._run_process_deal(did, title, "무료배송", pid, "무료배송")
                self.assertTrue(ok_v)
                self.assertEqual(q_v[0]["option_key"], f"pid:{pid}:cfg:vol:500ml:n20")

    def test_p0_lookbehind_title_multipair_and_false_positive_guards(self):
        self.assertEqual(price_history.compute_effective_unit_metrics("사과 1kg,2kg 15,000원", 15000), {})
        ok_ms, _sms, q_ms = self._run_process_deal(
            deal_id="arca_multispec_nospace",
            title="사과 1kg,2kg 15,000원",
            body_text="무료배송",
            product_id="40007",
            extra_shipping="무료배송",
        )
        self.assertFalse(ok_ms)
        self.assertEqual(len(q_ms), 0)

        for did, pid, title, body in (
            ("arca_nospace_pairs", "40008", "생수 500ml 20병 9,900원", "20병 9,900원,40병 17,900원 무료배송"),
            ("arca_title_pairs", "40009", "생수 500ml 20병 9,900원, 40병 17,900원", "무료배송"),
        ):
            with self.subTest(did=did):
                ok_w, seen_w, q_w = self._run_process_deal(did, title, body, pid, "무료배송")
                self.assertFalse(ok_w)
                self.assertEqual(len(q_w), 0)
                self.assertNotIn(did, seen_w)
                self.assertEqual(len(self._fetch_observations(pid)), 0)
                self.assertIsNotNone(self.db.get_pending_wait(f"arca:{did}"))

        # 정상 딜 오탐 방지 ('1L에 1,045원', 할인쿠폰, Track A 할인 화살표)
        ok_e, _se, qe = self._run_process_deal(
            deal_id="arca_fp_per_e",
            title="생수 500ml 40병 17,900원",
            body_text="40병 17,900원, 1L에 1,045원 꼴 무료배송",
            product_id="40010",
            extra_shipping="무료배송",
        )
        self.assertTrue(ok_e)
        self.assertEqual(qe[0]["option_key"], "pid:40010:cfg:vol:500ml:n40")

        ok_cp, _sc, qcp = self._run_process_deal(
            deal_id="arca_fp_coupon",
            title="생수 500ml 40병 17,900원",
            body_text="40병 2,000원 할인쿠폰 적용 무료배송",
            product_id="40011",
            extra_shipping="무료배송",
        )
        self.assertTrue(ok_cp)
        self.assertEqual(qcp[0]["option_key"], "pid:40011:cfg:vol:500ml:n40")

        ok_ta, _sta, qta = self._run_process_deal(
            deal_id="arca_fp_track_a_arrow",
            title="생수 500ml 40병",
            body_text="40병 25,000원 -> 17,900원 무료배송 (28% 할인)",
            product_id="40012",
            extra_shipping="무료배송",
            votes=3,
            comments=3,
        )
        self.assertTrue(ok_ta)
        self.assertEqual(qta[0]["track"], "A")
        self.assertEqual(qta[0]["option_key"], "pid:40012:cfg:vol:500ml:n40")
        self.assertEqual(qta[0]["unit_info"], "1L당 895원")

    def test_p1_comma_counts_it_excl_wow_free_food_kw_and_dealbada_thumb(self):
        import flyer_renderer
        from unittest.mock import MagicMock

        ok_m, _sm, qm = self._run_process_deal(
            deal_id="arca_comma_1200",
            title="믹스커피 1,200포 12,000원",
            body_text="무료배송",
            product_id="40013",
            extra_shipping="무료배송",
        )
        self.assertTrue(ok_m)
        self.assertEqual(qm[0]["option_key"], "pid:40013:cfg:cnt:포:n1200")
        self.assertEqual(qm[0]["unit_info"], "1포당 10원")
        self.assertEqual(qm[0]["chip"], "1포당 10원 · 1,200포")
        self.assertEqual(flyer_renderer.extract_unit_part("물티슈 1,000매", "1매당 10원"), "1매당 10원 · 1,000매")

        self.assertEqual(
            price_history.compute_effective_unit_metrics("LG전자 2026 그램 AI 15 16G 1,515,700원", 1515700),
            {},
        )
        self.assertEqual(price_history.classify_deal_category("오리온 미쯔 황치즈 6p, 222g, 2개"), "food")

        # 호밍스 사골진곰탕: 댓글 4개만(votes=0)으로는 강화된 Track B2 보류 확인
        ok_h_wait, seen_hw, q_hw = self._run_process_deal(
            deal_id="arca_homings_comments_wait",
            title="호밍스 사골진곰탕, 500g, 5개 9,900원",
            body_text="와우 무료배송",
            product_id="40014",
            extra_shipping="와우 무료배송",
            votes=0,
            comments=4,
        )
        self.assertFalse(ok_h_wait)
        self.assertEqual(len(q_hw), 0)
        self.assertNotIn("arca_homings_comments_wait", seen_hw)
        self.assertIsNotNone(self.db.get_pending_wait("arca:arca_homings_comments_wait"))

        # 호밍스 사골진곰탕 + 추천 5개 · 댓글 4개 -> Track B2 통과
        ok_h, _sh, qh = self._run_process_deal(
            deal_id="arca_homings_comments",
            title="호밍스 사골진곰탕, 500g, 5개 9,900원",
            body_text="와우 무료배송",
            product_id="40014",
            extra_shipping="와우 무료배송",
            votes=5,
            comments=4,
        )
        self.assertTrue(ok_h)
        self.assertEqual(qh[0]["option_key"], "pid:40014:cfg:wt:500g:n5")
        self.assertEqual(qh[0]["votes"], 5)
        self.assertEqual(qh[0]["comments"], 4)
        self.assertEqual(qh[0]["evidence_badge"], "아카라이브 인기")
        self.assertIn("아카라이브 추천 5 · 댓글 4", qh[0]["evidence_note"])
        obs_h = self._fetch_observations("40014")
        self.assertEqual(len(obs_h), 1)
        self.assertEqual(obs_h[0]["shipping_type"], "wow_free")
        # free 기준과 wow_free 기준 격리 확인
        self.assertIsNone(self.db.get_observed_baseline("pid:40014:cfg:wt:500g:n5", shipping_type="free", min_days=1))

        # 딜바다 빈 썸네일 <a>가 앞서는 HTML에서도 정상 수집 확인
        html_thumb = """
        <html><body><table><tbody>
        <tr>
          <td class="td_thumb"><a href="//www.dealbada.com/bbs/board.php?bo_table=deal_domestic&wr_id=573001&page=1"></a></td>
          <td class="td_subject"><a href="//www.dealbada.com/bbs/board.php?bo_table=deal_domestic&wr_id=573001&page=1">[쿠팡] 케어웰 당뇨식 200ml 24개 (23,200원/무료)</a><span class="cnt_cmt">3</span></td>
          <td class="td_num">2,839</td>
          <td class="td_num_g">4 / 2</td>
        </tr>
        </tbody></table></body></html>
        """
        r_ok = MagicMock(status_code=200, text=html_thumb)
        r_empty = MagicMock(status_code=200, text="<html><body><table><tbody></tbody></table></body></html>")
        with patch.object(push_deals.requests, "get", side_effect=[r_ok, r_empty]):
            db_rows = push_deals.collect_dealbada_deals()
        self.assertEqual(len(db_rows), 1)
        self.assertEqual(db_rows[0]["id"], "dealbada_573001")
        self.assertEqual((db_rows[0]["votes"], db_rows[0]["downvotes"], db_rows[0]["comments"]), (4, 2, 3))
        r_ok.text = html_thumb.replace('<td class="td_num_g">4 / 2</td>', '')
        with patch.object(push_deals.requests, "get", side_effect=[r_ok, r_empty]):
            self.assertEqual(push_deals.collect_dealbada_deals()[0]["votes"], 0)

    def test_track_b2_strict_gate_source_and_caption_reaction(self):
        import flyer_renderer
        from PIL import Image
        from unittest.mock import MagicMock

        # 1) Track B2 인기 게이트 경계값 검증
        for src, v, c, dw in (
            ("arca", 2, 8, 0),      # 쫀떡궁합급 차단
            ("arca", 2, 3, 0),      # 리터스포트급 차단
            ("arca", 0, 4, 0),
            ("arca", 4, 9, 0),      # 추천 4 + 댓글 9 차단
            ("arca", 5, 2, 2),      # 비추 2 차단 (추천 8 미만)
            ("dealbada", 3, 3, 0),  # 딜바다 추천 3 차단
        ):
            with self.subTest(reject=(src, v, c, dw)):
                self.assertFalse(
                    push_deals._has_track_b_food_reaction(
                        {"votes": v, "comments": c, "downvotes": dw},
                        src,
                        "초콜릿 100g 2개",
                        "무료배송",
                    )
                )

        for src, v, c, dw in (
            ("arca", 5, 0, 0),
            ("arca", 3, 10, 0),
            ("arca", 8, 5, 2),
            ("dealbada", 4, 3, 0),
        ):
            with self.subTest(allow=(src, v, c, dw)):
                self.assertTrue(
                    push_deals._has_track_b_food_reaction(
                        {"votes": v, "comments": c, "downvotes": dw},
                        src,
                        "초콜릿 100g 2개",
                        "무료배송",
                    )
                )

        # 2) 한줄 반응 추출 및 비속어·부정·안내문구 필터 검증
        quote = push_deals.extract_best_reaction_quote(
            [
                "등록된 댓글이 없습니다.",
                "ㅁㅊ 싸긴하네 36개에 만원이면",
                "아 로켓아니네ㅜㅜ",
                "비싸네 거름",
                "이거 달달고소해서 맛있더라 가격 괜찮네",
            ],
            fallback_reaction="",
        )
        self.assertEqual(quote, "이거 달달고소해서 맛있더라 가격 괜찮네")

        fb_quote = push_deals.extract_best_reaction_quote(
            ["맛있어요", "링크 확인"],
            fallback_reaction="역대 최저가 단가 괜찮네요",
        )
        self.assertEqual(fb_quote, "역대 최저가 단가 괜찮네요")

        # 3) 상세 파서 comment_texts 추출 확인 (모킹 HTML, 네트워크 없음)
        arca_html = """
        <html><body>
          <table class="article-info">
            <tr><th>링크</th><td><a href="https://www.coupang.com/vp/products/50001">쿠팡</a></td></tr>
            <tr><th>상품명</th><td>배스킨라빈스 쫀떡궁합 파이 264g 3개</td></tr>
            <tr><th>가격</th><td>9,520원</td></tr>
          </table>
          <div class="article-body">총 36개 무료배송</div>
          <div class="comment-item"><div class="message"><div class="text">ㅁㅊ 싸긴하네 펼쳐보기▼</div></div></div>
          <div class="comment-item"><div class="message"><div class="text">이거 달달고소해서 맛있더라 가격 괜찮네 펼쳐보기▼</div></div></div>
        </body></html>
        """
        ruli_html = """
        <html><body>
          <div class="source_url"><a href="https://www.coupang.com/vp/products/50002">쿠팡</a></div>
          <div class="view_content">무료배송</div>
          <div class="comment_view">
            <div class="text_wrapper"><div class="text">이 글을 보지 않았다면 돈을 아꼈을 것인데!</div></div>
            <div class="text_wrapper"><div class="text">2개 사니까 단가 저렴하고 괜찮네요</div></div>
          </div>
        </body></html>
        """
        dealbada_html = """
        <html><body>
          <div id="bo_v_title">케어웰 당뇨식 200ml 24개</div>
          <div id="bo_v_link"><a href="https://www.coupang.com/vp/products/50003">쿠팡</a></div>
          <div id="bo_v_con">무료배송</div>
          <div id="bo_vc"><article><p>이 가격이면 쟁여둘만 하네요</p></article></div>
        </body></html>
        """
        with patch.object(push_deals.requests, "get", return_value=MagicMock(status_code=200, text=arca_html)):
            d_arca = push_deals.parse_arcalive_detail("https://arca.live/b/hotdeal/50001")
        self.assertEqual(d_arca["comment_texts"], ["ㅁㅊ 싸긴하네", "이거 달달고소해서 맛있더라 가격 괜찮네"])

        with patch.object(push_deals.requests, "get", return_value=MagicMock(status_code=200, text=ruli_html)):
            d_ruli = push_deals.parse_ruliweb_detail("https://bbs.ruliweb.com/market/board/1020/read/50002")
        self.assertEqual(d_ruli["comment_texts"], ["이 글을 보지 않았다면 돈을 아꼈을 것인데!", "2개 사니까 단가 저렴하고 괜찮네요"])

        with patch.object(push_deals.requests, "get", return_value=MagicMock(status_code=200, text=dealbada_html)):
            d_db = push_deals.parse_dealbada_detail("https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic&wr_id=50003")
        self.assertEqual(d_db["comment_texts"], ["이 가격이면 쟁여둘만 하네요"])
        for label, closed in [("품절임박", False), ("[종료]", True)]:
            heading = f"{label} 소닉케어 (45,900원/무료배송)"
            page = dealbada_html.replace('<div id="bo_v_title">케어웰 당뇨식 200ml 24개</div>',
                                        f'<h1 id="hd_h1">{heading} &gt; 국내핫딜</h1>')
            with patch.object(push_deals.requests, "get", return_value=MagicMock(status_code=200, text=page)):
                parsed = push_deals.parse_dealbada_detail("https://www.dealbada.com/1")
                self.assertEqual(push_deals._is_source_post_closed("dealbada", "https://www.dealbada.com/1"), closed)
            if closed:
                self.assertIsNone(parsed)
            else:
                self.assertEqual(parsed["extracted_title"], heading)

        # 4) process_deal이 comment_texts -> reaction_text, votes, comments, 출처 배지를 적재하는지 확인
        seen = set()
        queue = []
        ocr_cache = {}
        detail_stub = lambda _u: {
            "coupang_url": "https://www.coupang.com/vp/products/50004",
            "body_text": "무료배송",
            "img_url": None,
            "ocr_img_urls": [],
            "extracted_title": "베스킨라빈스 쫀떡궁합 파이, 264g, 3개",
            "extracted_price": 9520,
            "extracted_shipping": "무료배송",
            "comment_texts": d_arca["comment_texts"],
        }
        deal_obj = {
            "id": "arca_50004",
            "title": "베스킨라빈스 쫀떡궁합 파이, 264g, 3개 9,520원",
            "link": "https://arca.live/b/hotdeal/50004",
            "votes": 6,
            "downvotes": 0,
            "comments": 12,
            "hits": 0,
        }
        with (
            patch.object(push_deals, "ENABLE_TRACK_B2_NO_ORIG_FOOD", True),
            patch.object(
                push_deals.coupang_api,
                "create_verified_product_link",
                return_value="https://link.coupang.com/a/50004",
            ),
        ):
            ok_p = push_deals.process_deal(deal_obj, detail_stub, "arca", seen, flyer_queue=queue, ocr_cache=ocr_cache)
        self.assertTrue(ok_p)
        item = queue[0]
        self.assertEqual(item["votes"], 6)
        self.assertEqual(item["comments"], 12)
        self.assertEqual(item["evidence_badge"], "아카라이브 인기")
        self.assertIn("100g당 1,202원", item["evidence_note"])
        self.assertIn("아카라이브 추천 6 · 댓글 12", item["evidence_note"])
        self.assertEqual(item["reaction_text"], "이거 달달고소해서 맛있더라 가격 괜찮네")

        # 5) 캡션 군더더기(출처·추천·댓글·반응 문구) 제거 + 할인율 구간별 문구 + 4건 길이 제한 + 전단지 렌더링 검증
        cap_b2, _ = flyer_renderer.format_flyer_caption_and_buttons([item])
        for noise in ("아카라이브", "커뮤니티 반응", "추천 6", "댓글 12"):
            self.assertNotIn(noise, cap_b2)
        self.assertIn("9,520원", cap_b2)

        track_a_zero = {
            "clean_title": "QCY 무선 오픈형 이어폰 블루투스",
            "short_title": "QCY 오픈형",
            "source": "arca",
            "orig_price": 41400,
            "sale_price": 25900,
            "discount_rate": 37,
            "unit_info": "",
            "shipping_label": "로켓 무료배송",
            "deeplink": "https://link.coupang.com/a/50005",
            "votes": 0,
            "comments": 0,
            "reaction_text": "",
        }
        cap_a0, _ = flyer_renderer.format_flyer_caption_and_buttons([track_a_zero])
        self.assertNotIn("출처", cap_a0)
        self.assertNotIn("아카라이브", cap_a0)
        self.assertNotIn("추천 0", cap_a0)
        self.assertNotIn("댓글 0", cap_a0)

        # 78%는 반값 특가가 아니라 대폭 할인으로 표기 확인 (실측 시세 기준 있을 때만)
        mega_78 = {**track_a_zero, "orig_price": 25000, "sale_price": 5400, "discount_rate": 78, "comparison_label": "3주 평균", "observed_days": 21}
        cap_78, _ = flyer_renderer.format_flyer_caption_and_buttons([mega_78])
        self.assertIn("3주 평균보다 78% 저렴 · 대폭 할인", cap_78)
        self.assertNotIn("반값", cap_78)

        mega_65 = {**track_a_zero, "discount_rate": 65, "comparison_label": "3주 평균", "observed_days": 21}
        cap_65, _ = flyer_renderer.format_flyer_caption_and_buttons([mega_65])
        self.assertIn("3주 평균보다 65% 저렴 · 반값 이상", cap_65)

        mega_55 = {**track_a_zero, "discount_rate": 55, "comparison_label": "3주 평균", "observed_days": 21}
        cap_55, _ = flyer_renderer.format_flyer_caption_and_buttons([mega_55])
        self.assertIn("3주 평균보다 55% 저렴 · 반값", cap_55)
        self.assertEqual(cap_55.count("🍯 실시간 쿠팡 특가 @HOTpang911"), 1)
        self.assertNotIn("특가", cap_55.replace("🍯 실시간 쿠팡 특가 @HOTpang911", ""))

        # 실측 시세 없는 표기정가 52%(#942 포카칩 유형)는 전 지면(배지·캡션·버튼·키워드DM)에서 반값·52% 과장 차단
        fake_942 = {
            **track_a_zero,
            "clean_title": "오리온 포카칩 오리지널 66g 5개",
            "orig_price": 10350,
            "sale_price": 4890,
            "discount_rate": 52,
            "comparison_label": "",
        }
        self.assertFalse(flyer_renderer.is_half_off_mega(fake_942))
        self.assertEqual(flyer_renderer._deal_badge_style(fake_942)[0], "표기정가 특가")
        cap_942, kb_942 = flyer_renderer.format_flyer_caption_and_buttons([fake_942])
        self.assertNotIn("반값", cap_942)
        self.assertNotIn("52%↓", cap_942)
        self.assertIn("표기정가 대비", cap_942)
        self.assertNotIn("52%↓", kb_942[0][0]["text"])
        self.assertNotIn("🚨", kb_942[0][0]["text"])

        verbose_batch = [
            {
                **item,
                "clean_title": f"프리미엄 유기농 생수 대용량 특가 상품 패키지 테스트 {idx}번 500ml 40개입",
                "deeplink": f"https://link.coupang.com/a/very-long-slug-item-{idx}-abcdefghij",
                "reaction_text": "역대 최저가 수준이라 바로 여러 세트 쟁여뒀습니다 정말 가성비 좋네요",
            }
            for idx in range(1, 5)
        ]
        cap_4, btns_4 = flyer_renderer.format_flyer_caption_and_buttons(verbose_batch)
        self.assertLessEqual(len(cap_4), 1020)
        self.assertEqual(len(btns_4), 4)
        self.assertEqual(cap_4.count("<b>"), cap_4.count("</b>"))
        self.assertEqual(cap_4.count("<a "), cap_4.count("</a>"))

        white_img = Image.new("RGB", (200, 200), (255, 255, 255))
        with patch.object(flyer_renderer, "resolve_clean_product_image", return_value=white_img):
            png_1 = flyer_renderer.render_hotdeal_flyer([item])
            png_2 = flyer_renderer.render_hotdeal_flyer([item, track_a_zero])
            png_78 = flyer_renderer.render_hotdeal_flyer([mega_78])
        self.assertTrue(png_1.startswith(b"\x89PNG"))
        self.assertTrue(png_2.startswith(b"\x89PNG"))
        self.assertTrue(png_78.startswith(b"\x89PNG"))

    def test_default_min_20_percent_and_track_b2_disabled(self):
        from datetime import datetime, timedelta

        self.assertFalse(hasattr(push_deals, "ENABLE_GOLDBOX"))
        self.assertFalse(hasattr(push_deals, "GOLDBOX_PER_SLOT"))
        self.assertFalse(hasattr(push_deals, "run_goldbox_staggered"))
        self.assertFalse(hasattr(push_deals, "select_goldbox_bait_items"))
        self.assertEqual(push_deals.LOW_PRICE_BAIT_MAX_PRICE, 15_000)
        self.assertEqual(push_deals.LOW_PRICE_BAIT_MIN_RATE, 25)
        self.assertFalse(push_deals.ENABLE_TRACK_B2_NO_ORIG_FOOD)
        self.assertFalse(push_deals.ENABLE_COMMUNITY_HOT_NO_ORIG)
        self.assertEqual(
            push_deals.CATEGORY_MIN_DISCOUNT_MAP,
            {"food": 20, "living": 20, "it": 15, "general": 20},
        )
        self.assertEqual(push_deals.DEALBAGO_IT_MIN_DISCOUNT_RATE, 10)
        self.assertEqual(push_deals.MIN_HOTDEAL_DISCOUNT_RATE, 20)
        self.assertEqual(push_deals.DIRECT_TRACKER_VERIFY_MIN_DAYS, 3)
        self.assertEqual(push_deals.HIGH_TICKET_MIN_ORIG_PRICE, 300_000)

        # 1) 비활성 모드 회귀: 정가 없는 식품 딜은 추천이 많아도 송출 제외, 단 관측 DB에는 적재
        ok_b2, seen_b2, q_b2 = self._run_process_deal(
            deal_id="arca_b2_disabled_lemon",
            title="솔리몬 스퀴즈드 레몬즙, 1L, 1개 5,400원",
            body_text="무료배송",
            product_id="60001",
            extra_shipping="무료배송",
            votes=10,
            comments=20,
            enable_track_b2=False,
        )
        self.assertFalse(ok_b2)
        self.assertEqual(len(q_b2), 0)
        self.assertIn("arca_b2_disabled_lemon", seen_b2)
        self.assertEqual(len(self._fetch_observations("60001")), 1)

        # 2) 15~19% 및 소액 저절약 할인 차단 검증 (가격대별 상향 기준 + 유료배송 실결제 기준)
        for did, pid, title, body, ship in (
            ("arca_low_food_3", "60002", "솔리몬 스퀴즈드 레몬즙, 1L, 1개", "정가 5,880원 -> 특가 5,680원 무료배송", "무료배송"),
            ("arca_low_food_14", "60022", "국내산 생수 500ml 20병", "정가 10,000원 -> 특가 8,600원 무료배송", "무료배송"),
            ("arca_low_food_paid_14", "60023", "국내산 생수 500ml 20병", "정가 10,000원 -> 특가 8,600원 배송비 3,000원", "배송비 3,000원"),
            ("arca_low_living_14", "60004", "고밀도 순면 세면타월 10매", "정가 20,000원 -> 특가 17,200원 무료배송", "무료배송"),
            ("arca_low_general_12", "60024", "스마트폰 거치대 접이식", "정가 10,000원 -> 특가 8,800원 무료배송", "무료배송"),
            ("arca_low_it_9", "60005", "무선 기계식 키보드 텐키리스", "정가 200,000원 -> 특가 182,000원 무료배송", "무료배송"),
            ("arca_reject_food_18", "60025", "국내산 생수 500ml 20병", "정가 10,000원 -> 특가 8,200원 무료배송", "무료배송"),
            ("arca_reject_living_15", "60026", "고밀도 순면 세면타월 5매", "정가 15,000원 -> 특가 12,700원 와우 무료배송", "와우 무료배송"),
            ("arca_reject_food_18_over15k", "60003", "국내산 생수 500ml 40병", "정가 20,000원 -> 특가 16,400원 무료배송", "무료배송"),
            ("arca_reject_general_18", "60027", "스마트폰 거치대 접이식", "정가 10,000원 -> 특가 8,200원 무료배송", "무료배송"),
            ("arca_reject_small_20", "60029", "국내산 생수 500ml 12병", "정가 10,000원 -> 특가 8,000원 무료배송", "무료배송"),
            ("arca_reject_ultra_low_25", "60030", "오뚜기 컵라면 3개", "정가 5,000원 -> 특가 3,750원 무료배송", "무료배송"),
            ("arca_reject_mid_low_save", "60031", "고밀도 순면 세면타월 8매", "정가 12,000원 -> 특가 10,000원 무료배송", "무료배송"),
        ):
            with self.subTest(reject_low=did):
                ok_l, _sl, q_l = self._run_process_deal(
                    deal_id=did,
                    title=title,
                    body_text=body,
                    product_id=pid,
                    extra_shipping=ship,
                    votes=5,
                    comments=5,
                    enable_track_b2=False,
                )
                self.assertFalse(ok_l)
                self.assertEqual(len(q_l), 0)

        # 2-b) 가격대별 상향 기준 통과 검증 (<5천 30%+·1.5천↓ / 5천~1만 25%+·2천↓ / 1~2만 20%+·2.5천↓ / 2만+ 20%+·4천↓)
        for did, pid, title, body, ship, exp_rate in (
            ("arca_tier_u5k_32", "60032", "오뚜기 진라면 5봉", "정가 5,000원 -> 특가 3,400원 무료배송", "무료배송", 32),
            ("arca_tier_5k_28", "60033", "국내산 생수 500ml 20병", "정가 10,000원 -> 특가 7,200원 무료배송", "무료배송", 28),
            ("arca_tier_10k_25", "60034", "고밀도 순면 세면타월 10매", "정가 20,000원 -> 특가 15,000원 와우 무료배송", "와우 무료배송", 25),
            ("arca_tier_20k_20", "60035", "크리넥스 화장지 24롤", "정가 30,000원 -> 특가 24,000원 무료배송", "무료배송", 20),
            ("arca_allow_it_10", "60028", "애플티비 4K 3세대", "정가 200,000원 -> 특가 180,000원 무료배송", "무료배송", 10),
            ("arca_allow_it_14", "60005", "무선 기계식 키보드 텐키리스", "정가 200,000원 -> 특가 172,000원 무료배송", "무료배송", 14),
        ):
            with self.subTest(bait_allow=did):
                ok_bt, _sbt, q_bt = self._run_process_deal(
                    deal_id=did,
                    title=title,
                    body_text=body,
                    product_id=pid,
                    extra_shipping=ship,
                    votes=5,
                    comments=2,
                    enable_track_b2=False,
                )
                if did.startswith("arca_allow_it_"):
                    self.assertFalse(ok_bt)
                    self.assertEqual(q_bt, [])
                    continue
                self.assertTrue(ok_bt)
                self.assertEqual(q_bt[0]["track"], "A")
                self.assertEqual(q_bt[0]["discount_rate"], exp_rate)

        # 3) 1~2만원대 20%+ 할인(식품 포함)은 추천+댓글 반응 동반 시 정상 통과
        ok_f20, _sf20, q_f20 = self._run_process_deal(
            deal_id="arca_food_20_ok",
            title="국내산 생수 500ml 30병",
            body_text="정가 15,000원 -> 특가 12,000원 무료배송",
            product_id="60006",
            extra_shipping="무료배송",
            votes=2,
            comments=2,
            enable_track_b2=False,
        )
        self.assertTrue(ok_f20)
        self.assertEqual(q_f20[0]["track"], "A")
        self.assertEqual(q_f20[0]["discount_rate"], 20)

        # 4) 고가 IT도 동일 옵션의 시세가 없으면 정가와 추천 수만으로 통과하지 않는다.
        self.assertTrue(push_deals.ENABLE_RELAXED_VIP_SOLO)
        with patch.object(push_deals, "ENABLE_RELAXED_VIP_SOLO", False):
            for did, pid, title, body in (
                ("arca_ht_350k_ok", "60010", "프리미엄 로봇청소기 스테이션", "정가 350,000원 -> 특가 295,000원 무료배송"),
                ("arca_ht_315k_ok", "60014", "게이밍 4K OLED 모니터", "정가 350,000원 -> 특가 315,000원 무료배송"),
                ("arca_ht_1200k_ok", "60011", "삼성 갤럭시북 프로 16인치 노트북", "정가 1,200,000원 -> 특가 1,000,000원 무료배송"),
            ):
                with self.subTest(high_ticket_allow=did):
                    ok_ht, _sht, q_ht = self._run_process_deal(
                        deal_id=did,
                        title=title,
                        body_text=body,
                        product_id=pid,
                        extra_shipping="무료배송",
                        votes=2,
                        comments=2,
                        enable_track_b2=False,
                    )
                    self.assertFalse(ok_ht)
                    self.assertEqual(q_ht, [])

        for did, pid, body in (
            ("arca_ht_7pct_reject", "60012", "정가 350,000원 -> 특가 325,000원 무료배송"),
            ("arca_ht_28k_reject", "60013", "정가 350,000원 -> 특가 322,000원 무료배송"),
        ):
            with self.subTest(high_ticket_reject=did):
                ok_hr, _shr, q_hr = self._run_process_deal(
                    deal_id=did,
                    title="프리미엄 무선청소기 거치대 세트",
                    body_text=body,
                    product_id=pid,
                    extra_shipping="무료배송",
                    votes=5,
                    comments=5,
                    enable_track_b2=False,
                )
                self.assertFalse(ok_hr)
                self.assertEqual(len(q_hr), 0)

        # 5) Track B1 (관측 DB 중앙값 비교 — 7일·10회 이상) 역시 15% 이상 하락만 통과
        now_kst = datetime.now(push_deals.KST)
        for d_ago in range(2, 12):
            self.db.record_observation(
                option_key="pid:60020:cfg:vol:500ml:n40",
                product_id="60020",
                total_price=20000,
                sale_price=20000,
                shipping_type="free",
                category="food",
                source="arca",
                obs_date=(now_kst - timedelta(days=d_ago)).strftime("%Y-%m-%d"),
            )

        ok_b1_14, _sb14, q_b14 = self._run_process_deal(
            deal_id="arca_b1_14_reject",
            title="국내산 생수 500ml 40병 17,200원",
            body_text="무료배송",
            product_id="60020",
            extra_shipping="무료배송",
            votes=0,
            comments=0,
            enable_track_b2=False,
        )
        self.assertFalse(ok_b1_14)
        self.assertEqual(len(q_b14), 0)

        ok_b1_21, _sb21, q_b21 = self._run_process_deal(
            deal_id="arca_b1_21_ok",
            title="국내산 생수 500ml 40병 15,800원",
            body_text="무료배송",
            product_id="60020",
            extra_shipping="무료배송",
            votes=2,
            comments=2,
            enable_track_b2=False,
        )
        self.assertTrue(ok_b1_21)
        self.assertEqual(q_b21[0]["track"], "B")
        self.assertEqual(q_b21[0]["evidence_badge"], "최근 11일 관측 중앙값 21%↓")
        self.assertEqual(q_b21[0]["orig_price"], 20000)
        self.assertEqual(q_b21[0]["discount_rate"], 21)
        import flyer_renderer
        _cap_b21, kb_b21 = flyer_renderer.format_flyer_caption_and_buttons([q_b21[0]])
        self.assertIn("21%↓", kb_b21[0][0]["text"])

        now_ts = int(now_kst.timestamp())
        sample_q = [
            {"deal_id": "d0", "product_id": "p0", "discount_rate": 0, "queued_at": now_ts},
            {"deal_id": "d48", "product_id": "p48", "discount_rate": 48, "queued_at": now_ts},
        ]
        self.assertTrue(push_deals._prune_flyer_queue(sample_q, float(now_ts)))
        self.assertEqual([it["deal_id"] for it in sample_q], ["d48"])

    def test_ppomppu_comments_writer_body_and_smart_reaction_filter(self):
        import flyer_renderer
        from unittest.mock import MagicMock

        # 1) 뽐뿌 상세 + comment.php JSON 댓글 수집 (is_accuse 제외, HTML 태그 제거)
        ppom_html = """
        <html><body>
          <script>var G_CMT_CNT = 3;</script>
          <td class="board-contents">재질도 부드럽고 푹신하더라구요. 가격 메리트 있어서 재구매합니다.<br>https://www.coupang.com/vp/products/752343</td>
        </body></html>
        """
        ppom_cmt_json = {
            "comments": [
                {"is_accuse": 1, "memo": "<p>신고된 댓글</p>"},
                {"is_accuse": 0, "memo": "<p>쿠팡 아웃</p>"},
                {"is_accuse": 0, "memo": "<p>재구매했는데&nbsp;단가 저렴하고 좋네요</p>"},
            ]
        }

        def fake_get(url, **_kwargs):
            if "comment.php" in url:
                res = MagicMock(status_code=200)
                res.json.return_value = ppom_cmt_json
                return res
            res = MagicMock(status_code=200, text=ppom_html)
            return res

        with patch.object(push_deals.requests, "get", side_effect=fake_get):
            d_pp = push_deals.parse_ppomppu_detail("https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=752343")
        self.assertEqual(d_pp["comment_texts"], ["쿠팡 아웃", "재구매했는데 단가 저렴하고 좋네요"])
        q_pp = push_deals.extract_best_reaction_quote(d_pp["comment_texts"], body_text=d_pp["body_text"], max_len=40)
        self.assertEqual(q_pp, "재구매했는데 단가 저렴하고 좋네요")

        # 2) 글쓴이 추천 본문 추출 (댓글이 비어있거나 밈/잡담뿐일 때 작성자 추천의 글이 채택되어야 함)
        q_body = push_deals.extract_best_reaction_quote(
            ["병아리에게 미안해지는구나...", "이거 어때요?", "ㅋㅋㅋ"],
            body_text="정제알약 잘 못먹는 사람들이 먹기 괜찮음\n가격 괜찮은 듯",
            max_len=40,
        )
        self.assertEqual(q_body, "정제알약 잘 못먹는 사람들이 먹기 괜찮음")

        # 3) 되팔이/반쿠팡/부정/질문/잡담 필터 검증 -> 신호 없으면 빈 문자열
        q_noise = push_deals.extract_best_reaction_quote(
            [
                "쿠팡은 다른의견",
                "의견 다름",
                "쓰다가 버리는 용도인감 가격은 겁나 싸네",
                "쌈? 맛있음?",
                "오곡 코코볼",
            ],
            body_text="필요는 없는데 당근하면 20은 받지 않을까해서",
            max_len=40,
        )
        self.assertEqual(q_noise, "")

        # 4) 4건 전단지 묶음 캡션에서는 군더더기 반응/출처 없이 상품·할인가만 깔끔히 노출되는지 확인
        base_item = {
            "source": "ppomppu",
            "orig_price": 30000,
            "sale_price": 19900,
            "discount_rate": 34,
            "unit_info": "100g당 500원",
            "shipping_label": "로켓 무료배송",
            "votes": 4,
            "comments": 7,
            "reaction_text": "가성비 좋고 맛있어서 쟁여둡니다",
        }
        batch4 = [
            {
                **base_item,
                "clean_title": f"프리미엄 닭가슴살 스테이크 소포장 {i}호 1kg",
                "short_title": f"닭가슴살 {i}호",
                "deeplink": f"https://link.coupang.com/a/d{i}",
            }
            for i in range(1, 5)
        ]
        cap4, _ = flyer_renderer.format_flyer_caption_and_buttons(batch4)
        self.assertLessEqual(len(cap4), 1020)
        self.assertNotIn("가성비 좋고 맛있어서 쟁여둡니다", cap4)
        self.assertNotIn("뽐뿌", cap4)
        self.assertIn("34%↓", cap4)

    def test_track_a_30_percent_auto_passes_without_votes(self):
        # 커뮤니티 Track A는 30~99% 할인·역대가 키워드라도 추천+댓글 반응 모두 없으면 보류(wait)
        for disc, orig, final in ((30, 20000, 14000), (37, 29900, 18700), (99, 1000000, 10000)):
            with self.subTest(disc=disc):
                res = push_deals.evaluate_deal_quality(
                    {"votes": 0, "downvotes": 0, "comments": 0, "hits": 5000},
                    "arca",
                    {
                        "orig_price": orig,
                        "final_price": final,
                        "discount_rate": disc,
                        "shipping_fee": 0,
                        "shipping_type": "free",
                        "shipping_condition": "",
                    },
                    "역대가 꿀딜 코카콜라 제로 350ml 24개",
                    "무료배송",
                )
                self.assertFalse(res["passed"])
                self.assertEqual(res["reason"], "wait")

        # 적은 추천/댓글만 있으면 보류(wait), 아카라이브 비추 0·(추천 4+ 또는 댓글 8+)은 조기 통과
        for react in ({"votes": 3, "downvotes": 0, "comments": 0}, {"votes": 0, "downvotes": 0, "comments": 5}):
            res_partial = push_deals.evaluate_deal_quality(
                react,
                "arca",
                {"orig_price": 20000, "final_price": 13000, "discount_rate": 35, "shipping_fee": 0, "shipping_type": "free", "shipping_condition": ""},
                "테스트 식품 500g",
                "무료배송",
            )
            self.assertFalse(res_partial["passed"])
            self.assertEqual(res_partial["reason"], "wait")
        for ok_react in ({"votes": 4, "downvotes": 0, "comments": 0}, {"votes": 0, "downvotes": 0, "comments": 8}):
            res_surge = push_deals.evaluate_deal_quality(
                ok_react,
                "arca",
                {"orig_price": 20000, "final_price": 13000, "discount_rate": 35, "shipping_fee": 0, "shipping_type": "free", "shipping_condition": ""},
                "테스트 식품 500g",
                "무료배송",
            )
            self.assertTrue(res_surge["passed"])

        # 비추천 2건 이상 & 추천 < 비추*2 인 딜은 영구 제외(permanent)
        res_dw = push_deals.evaluate_deal_quality(
            {"votes": 0, "downvotes": 2, "comments": 0, "hits": 10},
            "arca",
            {
                "orig_price": 20000,
                "final_price": 13000,
                "discount_rate": 35,
                "shipping_fee": 0,
                "shipping_type": "free",
                "shipping_condition": "",
            },
            "테스트 식품 500g",
            "무료배송",
        )
        self.assertFalse(res_dw["passed"])
        self.assertEqual(res_dw["reason"], "permanent")

        # 20~29% 구간도 추천+댓글이 모두 충족해야 통과
        p25 = {
            "orig_price": 20000,
            "final_price": 15000,
            "discount_rate": 25,
            "shipping_fee": 0,
            "shipping_type": "free",
            "shipping_condition": "",
        }
        res_wait = push_deals.evaluate_deal_quality(
            {"votes": 1, "downvotes": 0, "comments": 0, "hits": 10},
            "arca",
            p25,
            "테스트 생수 2L 12병",
            "무료배송",
        )
        self.assertFalse(res_wait["passed"])
        self.assertEqual(res_wait["reason"], "wait")

        for ok_react in ({"votes": 2, "downvotes": 0, "comments": 1}, {"votes": 1, "downvotes": 0, "comments": 4}):
            res_ok = push_deals.evaluate_deal_quality(
                ok_react,
                "arca",
                p25,
                "테스트 생수 2L 12병",
                "무료배송",
            )
            self.assertTrue(res_ok["passed"])
            self.assertEqual(res_ok["track"], "A")

    def test_high_ticket_100k_10pct_and_community_hot_no_orig(self):
        import flyer_renderer

        # IT는 정가가 100만원을 넘어도 7~10% 할인만으로 통과하지 않는다.
        with patch.object(push_deals, "ENABLE_RELAXED_VIP_SOLO", False):
            ok_mini_wait, _smw, q_mini_wait = self._run_process_deal(
                deal_id="ppom_mini_no_react",
                title="HP 2026 옴니 데스크 미니 PC 16GB 512GB",
                body_text="정가 1,860,000원 -> 특가 1,660,000원 무료배송",
                product_id="70000",
                extra_shipping="무료배송",
                votes=0,
                comments=0,
                enable_track_b2=False,
            )
            self.assertFalse(ok_mini_wait)
            self.assertEqual(len(q_mini_wait), 0)

            for did, pid, title, body, exp_r in (
                ("ppom_mini_200k", "70001", "HP 2026 옴니 데스크 미니 PC 16GB 512GB", "정가 1,860,000원 -> 특가 1,660,000원 무료배송", 10),
                ("ppom_tv_70k", "70004", "LG전자 2026 올레드 evo 65인치 TV", "정가 1,000,000원 -> 특가 930,000원 무료배송", 7),
            ):
                ok_mini, _sm, q_mini = self._run_process_deal(
                    deal_id=did,
                    title=title,
                    body_text=body,
                    product_id=pid,
                    extra_shipping="무료배송",
                    votes=3,
                    comments=2,
                    enable_track_b2=False,
                )
                self.assertFalse(ok_mini)
                self.assertEqual(q_mini, [])

        # 6만원 절약(6%)은 여전히 차단
        ok_mini_no, _smn, q_mini_no = self._run_process_deal(
            deal_id="ppom_mini_60k_reject",
            title="데스크 미니 PC 16GB 256GB",
            body_text="정가 1,000,000원 -> 특가 940,000원 무료배송",
            product_id="70002",
            extra_shipping="무료배송",
            votes=3,
            comments=5,
            enable_track_b2=False,
        )
        self.assertFalse(ok_mini_no)
        self.assertEqual(len(q_mini_no), 0)

        # 기본 설정(할인율 0% 비활성화)에서는 정가 미표기 인기딜도 차단
        ok_cable_def, _scd, q_cable_def = self._run_process_deal(
            deal_id="ppom_toocki_default_reject",
            title="Toocki PD 60W C타입 고속충전 케이블 1m 5,400원",
            body_text="이전 할인가 대비 더 할인중이라 확실히 메리트 있습니다. 무료배송",
            product_id="70003",
            extra_shipping="무료배송",
            votes=3,
            comments=21,
            enable_track_b2=False,
            source_name="ppomppu",
        )
        self.assertFalse(ok_cable_def)
        self.assertEqual(len(q_cable_def), 0)

        # Option 3 (옵트인 시): 정가 미표기 + 커뮤니티 반응 높음 + 가치신호 확인 시 '반응 높음' 배지로 송출
        with patch.object(push_deals, "ENABLE_COMMUNITY_HOT_NO_ORIG", True):
            ok_cable, _sc, q_cable = self._run_process_deal(
                deal_id="ppom_toocki_hot",
                title="Toocki PD 60W C타입 고속충전 케이블 1m 5,400원",
                body_text="이전 할인가 대비 더 할인중이라 확실히 메리트 있습니다. 무료배송",
                product_id="70003",
                extra_shipping="무료배송",
                votes=3,
                comments=21,
                enable_track_b2=False,
                source_name="ppomppu",
            )
            self.assertTrue(ok_cable)
            self.assertEqual(q_cable[0]["track"], "B")
            self.assertEqual(q_cable[0]["evidence_badge"], "뽐뿌 반응 높음")
            cap_c, _ = flyer_renderer.format_flyer_caption_and_buttons([q_cable[0]])
            self.assertNotIn("뽐뿌", cap_c)
            self.assertNotIn("반응 높음", cap_c)
            self.assertNotIn("특가", cap_c.replace("🍯 실시간 쿠팡 특가 @HOTpang911", ""))
            self.assertIn("5,400원", cap_c)

            # 루리웹 멀티탭 (추천 3 · 댓글 6 · 본문 가격 인하 코멘트)
            ok_tab, _st, q_tab = self._run_process_deal(
                deal_id="ruli_tab_hot",
                title="브레넨스툴 수퍼솔리드 멀티탭 8구 2.5m 53,000원",
                body_text="예전에 네이버로 8만원쯤에 산거같은데 많이 내렸음 무료배송",
                product_id="70004",
                extra_shipping="무료배송",
                votes=3,
                comments=6,
                enable_track_b2=False,
                source_name="ruliweb",
            )
            self.assertTrue(ok_tab)
            self.assertEqual(q_tab[0]["evidence_badge"], "루리웹 반응 높음")

            # 가드레일 검증: 비추 포함(downvotes=1), 댓글만 많은 무추천(v=0, c=20), 밈/잡담뿐(v=3, c=6)은 모두 차단
            p0 = {
                "orig_price": 0,
                "final_price": 12000,
                "discount_rate": 0,
                "shipping_fee": 0,
                "shipping_type": "free",
                "shipping_condition": "",
            }
            r_dw = push_deals.evaluate_deal_quality(
                {"votes": 3, "downvotes": 1, "comments": 10},
                "arca",
                p0,
                "잡다한 전자제품 12,000원",
                "가성비 좋고 저렴함 무료배송",
            )
            self.assertFalse(r_dw["passed"])

            r_c_only = push_deals.evaluate_deal_quality(
                {"votes": 0, "downvotes": 0, "comments": 20},
                "ppomppu",
                p0,
                "논란 중인 상품 12,000원",
                "가성비 좋고 저렴함 무료배송",
            )
            self.assertFalse(r_c_only["passed"])

            r_meme = push_deals.evaluate_deal_quality(
                {"votes": 3, "downvotes": 0, "comments": 6},
                "arca",
                p0,
                "특수 굿즈 피규어 12,000원",
                "오곡 코코볼 무료배송",
                comment_texts=["ㅇㅇ", "ㅋㅋㅋ"],
            )
            self.assertFalse(r_meme["passed"])


class CommunitySupplyTest(unittest.TestCase):
    @staticmethod
    def response(html, status=200):
        from requests import Response

        res = Response()
        res.status_code = status
        res._content = ('<meta charset="utf-8">' + html).encode("utf-8")
        return res

    def test_fmkorea_list_and_structured_product(self):
        row = '<li class="li"><h3 class="title"><a href="/123"><span class="ellipsis-target">핫도그</span> [4]</a></h3><div class="hotdeal_info"><span><a>쿠팡와우</a></span></div></li>'
        with patch.object(
            push_deals.requests,
            "get",
            return_value=self.response(row + row.replace("쿠팡와우", "타사")),
        ):
            deals = push_deals.collect_fmkorea_deals()
        self.assertEqual(
            [(d["id"], d["comments"]) for d in deals], [("fmkorea_123", 4)]
        )

        price = "10,830원"
        link = "https://www.coupang.com/vp/products/91?itemId=31&amp;lptag=other"
        stamp = push_deals.datetime.now(push_deals.KST).strftime("%Y.%m.%d %H:%M")
        fields = {
            "쇼핑몰": "쿠팡와우",
            "상품명": "핫도그",
            "가격": price,
            "배송": "무료",
            "링크": f'<a href="{link}">구매</a>',
        }
        html = f'<div class="rd_hd"><h1>핫도그</h1><span class="date">{stamp}</span></div><table class="board">'
        html += (
            "".join(
                f"<tr><th>{name}</th><td>{value}</td></tr>"
                for name, value in fields.items()
            )
            + "</table>"
        )
        for detail, accepted in (
            (html, True),
            (html.replace(price, "카드에 따라 다름"), False),
            (html.replace("www.coupang.com", "www.coupang.com.example.net"), False),
        ):
            with (
                self.subTest(accepted=accepted),
                patch.object(
                    push_deals.requests, "get", return_value=self.response(detail)
                ),
            ):
                parsed = push_deals.parse_fmkorea_detail(deals[0]["link"])
                if accepted:
                    self.assertEqual(
                        parsed["coupang_url"],
                        "https://www.coupang.com/vp/products/91?itemId=31",
                    )
                    self.assertEqual(parsed["extracted_price"], 10830)
                    self.assertIn("와우", parsed["extracted_title"])
                else:
                    self.assertIsNone(parsed)
        with patch.object(push_deals.requests, "get", return_value=self.response(html.replace(stamp, "2020.01.01 10:00"))):
            self.assertEqual(push_deals.parse_fmkorea_detail(deals[0]["link"]), {"skip_reason": "expired"})

    def test_coolenjoy_list_link_and_local_date(self):
        from urllib.parse import quote

        url = "https://coolenjoy.net/bbs/jirum/13"
        row = f'<a class="na-subject" href="{url}">[쿠팡] 노트북</a>'
        with patch.object(
            push_deals.requests,
            "get",
            return_value=self.response(row + row + row.replace("쿠팡", "타사")),
        ):
            self.assertEqual(
                [d["id"] for d in push_deals.collect_coolenjoy_deals()],
                ["coolenjoy_13"],
            )
        stamp = push_deals.datetime.now(push_deals.KST).isoformat()
        link = quote(
            "https://www.coupang.com/vp/products/81?vendorItemId=41&lptag=third",
            safe="",
        )
        html = (
            f'<div id="bo_v_info"><time datetime="{stamp}"></time></div><div id="bo_v_title">[쿠팡] 노트북</div>'
            f'<div id="bo_v_con"><a href="https://coolenjoy.net/bbs/link2.php?linkp={link}">구매</a></div>'
        )
        with patch.object(push_deals.requests, "get", return_value=self.response(html)):
            self.assertEqual(
                push_deals.parse_coolenjoy_detail(url)["coupang_url"],
                "https://www.coupang.com/vp/products/81?vendorItemId=41",
            )
        with patch.object(
            push_deals.requests,
            "get",
            return_value=self.response(
                html.replace(stamp, "2020-01-01T00:00:00+09:00")
            ),
        ):
            self.assertEqual(push_deals.parse_coolenjoy_detail(url), {"skip_reason": "expired"})

    def test_cooldowns_survive_a_new_ci_run(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}),
        ):
            db = price_history.PriceHistoryDB(os.path.join(tmp, "history.db"))
            with (
                patch.object(push_deals, "_RUN_BLOCKED_SOURCES", set()),
                patch.object(push_deals, "get_price_db", return_value=db),
            ):
                for source, status, parser in (
                    ("fmkorea", 430, push_deals.parse_fmkorea_detail),
                    ("coolenjoy", 403, push_deals.parse_coolenjoy_detail),
                ):
                    with patch.object(
                        push_deals.requests,
                        "get",
                        return_value=self.response("", status),
                    ):
                        self.assertTrue(
                            parser("https://example.test/")["transient_error"]
                        )
                    push_deals._RUN_BLOCKED_SOURCES.clear()
                    self.assertEqual(
                        push_deals._is_source_blocked_this_run(source, db)[
                            "status_code"
                        ],
                        status,
                    )

    def test_list_failure_reasons(self):
        import requests

        for error, reason in (
            (requests.ConnectTimeout(), "list_timeout"),
            (requests.ConnectionError(), "list_connection_error"),
            (requests.HTTPError(response=self.response("", 503)), "list_http_503"),
            (ValueError(), "list_format_error"),
        ):
            self.assertEqual(push_deals._list_failure_reason(error), reason)


class TestUpgradesIntegration(unittest.TestCase):
    def test_published_category_payload_keeps_mixed_products_separate(self):
        from unittest.mock import patch
        items = [
            {"clean_title":"무지 반팔 티셔츠", "sale_price":12000, "category":"general"},
            {"clean_title":"제주 삼다수 2L", "sale_price":9800, "category":"food"},
            {"clean_title":"강아지 사료", "category":"food", "sale_price":19000},
            {"clean_title":"드럼 세탁기", "category":"living", "sale_price":500000},
        ]
        for index, item in enumerate(items):
            item["deeplink"] = f"https://example.com/{index}"
        with patch.object(push_deals, "register_posted_message", return_value=True) as register:
            push_deals._register_posted_batch(10,"묶음",items,[])
        payload = register.call_args.kwargs["category_items"]
        self.assertEqual([p["category"] for p in payload], ["clothes","food","pet","it"])
        self.assertIn("삼다수", payload[1]["caption"])
        self.assertNotIn("티셔츠", payload[1]["caption"])
        self.assertEqual(payload[1]["deeplink"],items[1]["deeplink"])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = self._tmp.name
        self._orig_state_files = {
            "SEEN_FILE": push_deals.SEEN_FILE,
            "QUEUE_FILE": push_deals.QUEUE_FILE,
            "QUOTA_FILE": push_deals.QUOTA_FILE,
            "OCR_CACHE_FILE": push_deals.OCR_CACHE_FILE,
            "PRICE_DB_FILE": push_deals.PRICE_DB_FILE,
        }
        push_deals.SEEN_FILE = os.path.join(tmp, "seen_deals.json")
        push_deals.QUEUE_FILE = os.path.join(tmp, "flyer_queue.json")
        push_deals.QUOTA_FILE = os.path.join(tmp, "post_quota.json")
        push_deals.OCR_CACHE_FILE = os.path.join(tmp, "ocr_cache.json")
        push_deals.PRICE_DB_FILE = os.path.join(tmp, "price_history.db")
        push_deals._PRICE_DB_CACHE.clear()
        push_deals._PACK_HISTORY.clear()
        push_deals._POSTED_PRODUCTS.clear()
        self._orig_blocked_sources = set(push_deals._RUN_BLOCKED_SOURCES)
        push_deals._RUN_BLOCKED_SOURCES.clear()
        push_deals._reset_search_api_budget()
        self._orig_disable = os.environ.get("DISABLE_LIVE_CLICK_TRACKER")
        os.environ["DISABLE_LIVE_CLICK_TRACKER"] = "1"
        self._tracker_patch = patch.object(
            push_deals, "register_tracked_link", side_effect=lambda url, **_kw: url
        )
        self._tracker_patch.start()

    def tearDown(self) -> None:
        self._tracker_patch.stop()
        push_deals._PRICE_DB_CACHE.clear()
        push_deals._PACK_HISTORY.clear()
        push_deals._POSTED_PRODUCTS.clear()
        push_deals._RUN_BLOCKED_SOURCES.clear()
        push_deals._RUN_BLOCKED_SOURCES.update(self._orig_blocked_sources)
        for k, v in self._orig_state_files.items():
            setattr(push_deals, k, v)
        if self._orig_disable is None:
            os.environ.pop("DISABLE_LIVE_CLICK_TRACKER", None)
        else:
            os.environ["DISABLE_LIVE_CLICK_TRACKER"] = self._orig_disable
        self._tmp.cleanup()

    def test_clien_collector_and_detail(self):
        from unittest.mock import MagicMock, patch

        list_html = """
        <div class="list_content">
          <div class="list_item symph_row" data-role="list-row" data-board-sn="18999001" data-comment-count="7">
            <div class="list_symph"><span>12</span></div>
            <div class="list_title">
              <a class="list_subject" href="/service/board/jirum/18999001">
                <span data-role="list-title-text">[쿠팡] 코멧 생수 2L 24병 (11,900원/무료)</span>
              </a>
              <span class="rSymph05">7</span>
            </div>
          </div>
          <div class="list_item symph_row" data-role="list-row" data-board-sn="18999002" data-comment-count="2">
            <div class="list_symph"><span>3</span></div>
            <div class="list_title">
              <a class="list_subject" href="/service/board/jirum/18999002">
                <span data-role="list-title-text">[네이버] 무선 마우스 특가 19,000원</span>
              </a>
            </div>
          </div>
        </div>
        """
        detail_html = """
        <div class="post_subject"><span>[쿠팡] 코멧 생수 2L 24병</span></div>
        <div class="post_content">
          <article>
            <div class="post_article">
              <a href="https://www.coupang.com/vp/products/123456789?itemId=111">구매링크</a>
              <img src="https://img.example.com/water.jpg" />
            </div>
          </article>
        </div>
        <div class="comment_view">역대가네요 바로 샀습니다</div>
        """

        list_resp = MagicMock(status_code=200, text=list_html)
        empty_resp = MagicMock(status_code=200, text='<div class="list_content"></div>')
        detail_resp = MagicMock(status_code=200, text=detail_html)

        with patch.object(push_deals.requests, "get", side_effect=[list_resp, empty_resp]) as mock_list_get:
            items = push_deals.collect_clien_deals(max_pages=2)
        self.assertEqual(mock_list_get.call_count, 2)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], "clien_18999001")
        self.assertEqual(items[0]["votes"], 12)
        self.assertEqual(items[0]["comments"], 7)

        with patch.object(push_deals.requests, "get", return_value=detail_resp):
            detail = push_deals.parse_clien_detail(items[0]["link"])
        self.assertIsNotNone(detail)
        self.assertIn("coupang.com/vp/products/123456789", detail["coupang_url"])
        self.assertIn("역대가네요 바로 샀습니다", detail["comment_texts"])

    def test_flyer_footer_30d_low_and_top_clicks_caption(self):
        import flyer_renderer

        sample_deals = [
            {
                "clean_title": "코멧 생수 2L 24병",
                "short_title": "코멧 생수 2L 24병",
                "source": "clien",
                "track": "A",
                "sale_price": 11900,
                "orig_price": 16900,
                "discount_rate": 30,
                "unit_info": "100ml당 24원",
                "shipping_label": "무료",
                "deeplink": "https://hotpang-click.produckyou.workers.dev/c/abcd1234",
                "is_30d_low": True,
                "observed_days": 30,
                "clicks": 42,
            }
        ]
        cap_default, kb_default = flyer_renderer.format_flyer_caption_and_buttons(sample_deals)
        self.assertIn("🏆<b>[30일 관측 최저가]</b>", cap_default)
        cap_no_days, _ = flyer_renderer.format_flyer_caption_and_buttons([{**sample_deals[0], "observed_days": 0}])
        self.assertIn("🏆<b>[관측 최저가]</b>", cap_no_days)
        self.assertNotIn("30일", cap_no_days)
        self.assertNotIn("클리앙", cap_default)
        self.assertEqual(len(kb_default), 1)

        cap_pub, kb_pub = flyer_renderer.format_flyer_caption_and_buttons(
            sample_deals,
            include_bot_footer=True,
            batch_mode="top_clicks",
        )
        self.assertIn("가장 많이 클릭한 쿠팡 핫딜 TOP", cap_pub)
        self.assertIn("👆 오늘 42회 클릭", cap_pub)
        self.assertEqual(len(kb_pub), 2)
        footer_texts = [b["text"] for row in kb_pub for b in row]
        self.assertFalse(any("키워드 알림" in t for t in footer_texts))
        self.assertFalse(any("더 싸지면 알림" in t for t in footer_texts))
        self.assertFalse(any("단가 비교" in t for t in footer_texts))

    def test_closed_post_keeps_channel_button_and_syncs_d1_only(self):
        first = "https://link.coupang.com/a/testA"
        second = "https://link.coupang.com/a/testB"
        other_button = {"text": "알림 받기", "url": "https://t.me/example"}
        keyboard = [[{"text": "🪙 생수 · 7,360원", "style": "success", "url": first},
                     {"text": "2️⃣ 세제 · 9,900원", "url": second}], [other_button]]
        items = [{"source": "dealbada", "source_url": "https://www.dealbada.com/1", "deeplink": first},
                 {"source": "dealbada", "source_url": "https://www.dealbada.com/2", "deeplink": second}]
        post = {"message_id": 123, "chat_id": "@test", "caption": "운영자 편집 전 캡션",
                "items": items, "inline_kb": keyboard}
        with patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", False), \
             patch.object(push_deals, "fetch_active_posted_messages", return_value=[post]), \
             patch.object(push_deals, "_is_source_post_closed",
                          side_effect=lambda src, url, option_key: url.endswith("/1")), \
             patch.object(push_deals, "BOT_TOKEN", "test"), \
             patch.object(push_deals.requests, "post") as telegram, \
             patch.object(push_deals, "update_posted_message", side_effect=[False, True]) as sync:
            self.assertEqual(push_deals.check_and_mark_closed_posts(), 0)
            self.assertEqual(push_deals.check_and_mark_closed_posts(), 1)

        telegram.assert_not_called()
        for call in sync.call_args_list:
            self.assertEqual(call.kwargs, {"items": [dict(items[0], closed=True), items[1]],
                             "inline_kb": keyboard, "all_closed": False})
        self.assertNotIn("closed", items[0])
        closed_items = [dict(it, closed=True) for it in items]
        kept = push_deals._posted_reply_markup(closed_items, keyboard)
        self.assertEqual(kept, keyboard)
        self.assertEqual(kept[0][0]["style"], "success")
        self.assertNotIn("특가 종료", str(kept))

    def test_verified_status_fallback_marks_restoration_without_caption_write(self):
        from types import SimpleNamespace
        link = "https://link.coupang.com/a/filter"
        item = dict(source="direct_tracker", product_id="123", option_key="pid:123:vid:789",
                    clean_title="에어컨 필터", sale_price=9400, orig_price=11900,
                    shipping_label="무료배송", deeplink=link)
        row = dict(productId=123, productPrice=11900, isFreeShipping=True,
                   productUrl="https://link.coupang.com/re/AFFSDP?pageKey=123&itemId=456&vendorItemId=789")
        other = {"text": "알림 받기", "url": "https://t.me/example"}
        post = dict(message_id=862, chat_id="@test", items=[item], caption="수동 편집 가능",
                    inline_kb=[[dict(text="1️⃣ 필터 · 9,400원", url=link, style="success")], [other]])
        push_deals._reset_search_api_budget()
        with patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
             patch.object(push_deals, "fetch_active_posted_messages", return_value=[post]), \
             patch.object(push_deals.coupang_api, "search_products", return_value=dict(rCode="0", data=[row])), \
             patch.object(push_deals, "BOT_TOKEN", "test"), \
             patch.object(push_deals.requests, "post", return_value=SimpleNamespace(json=lambda: {"ok": True})) as api, \
             patch.object(push_deals, "update_posted_message", return_value=True) as sync:
            self.assertEqual(push_deals.check_and_mark_closed_posts(), 1)
        self.assertTrue(api.call_args.args[0].endswith("/editMessageReplyMarkup"))
        keyboard = api.call_args.kwargs["json"]["reply_markup"]["inline_keyboard"]
        self.assertEqual(keyboard, [[dict(text="[마감] 1️⃣ 에어컨 필터 · 조회 11,900원", url=link)], [other]])
        self.assertNotIn("caption", sync.call_args.kwargs)
        self.assertEqual(sync.call_args.kwargs["items"][0]["sale_price"], 9400)

    def test_unconfirmed_price_never_relabels_existing_post(self):
        link = "https://link.coupang.com/a/filter"
        item = dict(source="direct_tracker", product_id="123", option_key="pid:123:vid:789",
                    clean_title="에어컨 필터", sale_price=9400, orig_price=11900, shipping_label="무료배송",
                    deeplink=link, verified_live_price=11900, quoted_price=11900, quote_time="12/15 07:50")
        post = dict(message_id=875, items=[item], inline_kb=[[dict(text="필터 · 9,400원", url=link)]])
        row = dict(productId=123, productPrice=11900, isFreeShipping=True,
                   productUrl="https://link.coupang.com/re/AFFSDP?pageKey=123&itemId=456&vendorItemId=789")
        bad = [dict(row, productUrl=row["productUrl"].replace("789", "654")), dict(row, isFreeShipping=False)]
        for details, rows in (({}, []), ({}, bad[:1]), ({}, bad[1:]),
                              ({"price_condition": "wow_coupon"}, [row]), ({"shipping_fee": 3000}, [row])):
            with self.subTest(details=details, rows=rows):
                local = dict(post, items=[dict(item, **details)])
                push_deals._reset_search_api_budget()
                with patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
                     patch.object(push_deals, "fetch_active_posted_messages", return_value=[local]), \
                     patch.object(push_deals.coupang_api, "search_products", return_value=dict(rCode="0", data=rows)) as search, \
                     patch.object(push_deals, "edit_telegram_reply_markup") as edit, \
                     patch.object(push_deals, "update_posted_message", return_value=True) as sync, \
                     patch.object(push_deals, "record_post_check_attempt") as attempt:
                    self.assertEqual(push_deals.check_and_mark_closed_posts(), 0)
                edit.assert_not_called()
                sync.assert_not_called()
                if details:
                    search.assert_not_called()
                    attempt.assert_not_called()
                else:
                    attempt.assert_called_once_with(875)

    def test_guarded_caption_update_preserves_manual_and_legacy_posts(self):
        link = "https://link.coupang.com/a/ice"
        item = dict(source="direct_tracker", product_id="123", option_key="pid:123:vid:789",
                    clean_title="바밤바 아이스크림 70ml×8", sale_price=4320, orig_price=8640, discount_rate=50,
                    shipping_label="무료배송", deeplink=link)
        cap, kb = push_deals.format_flyer_caption_and_buttons([item])
        with patch.object(push_deals, "register_posted_message", return_value=True) as register:
            push_deals._register_posted_batch(947, cap, [item], kb)
        recorded, = register.call_args.args[3]
        self.assertEqual(recorded["caption_template"], "auto-single-v1")
        row = dict(productId=123, productPrice=5600, isFreeShipping=True,
                   productUrl="https://link.coupang.com/re/AFFSDP?pageKey=123&itemId=456&vendorItemId=789")
        for case in ("owned", "manual", "legacy", "expired"):
            with self.subTest(case=case):
                current = cap + ("\n운영자가 수정함" if case == "manual" else "")
                registered = dict(recorded)
                if case == "legacy":
                    registered.pop("caption_template")
                post = dict(chat_id="@test", message_id=947, caption=cap, inline_kb=kb, items=[registered])
                current_price = 8640 if case == "expired" else 5600
                writes = []
                attempts = []
                def conditional_edit(chat, mid, expected, replacement, markup):
                    attempts.append((chat, mid))
                    if current != expected:
                        return False
                    writes.append(replacement)
                    return True
                push_deals._reset_search_api_budget()
                with patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
                     patch.object(push_deals, "fetch_active_posted_messages", return_value=[post]), \
                     patch.object(push_deals.coupang_api, "search_products",
                                  return_value=dict(rCode="0", data=[dict(row, productPrice=current_price)])), \
                     patch.object(push_deals, "edit_telegram_reply_markup", return_value=True) as fallback, \
                     patch.object(push_deals, "update_posted_message", return_value=True) as sync:
                    self.assertEqual(push_deals.check_and_mark_closed_posts(edit_caption_if_unchanged=conditional_edit), 1)
                if case in ("manual", "legacy"):
                    self.assertEqual(writes, [])
                    self.assertNotIn("caption", sync.call_args.kwargs)
                    fallback.assert_called_once()
                    if case == "legacy":
                        self.assertEqual(attempts, [])
                else:
                    fallback.assert_not_called()
                    self.assertEqual(sync.call_args.kwargs["caption"], writes[0])
                    self.assertNotIn("4,320원", writes[0])
                    if case == "owned":
                        self.assertIn("5,600원", writes[0])
                        self.assertIn("100ml당 1,000원", writes[0])
                    else:
                        self.assertIn("[마감]", writes[0])
                        self.assertIn("8,640원", writes[0])
                        self.assertNotIn(link, writes[0])

    def test_unpriced_and_ambiguous_broadcasts_do_not_echo_cached_unit_price(self):
        for item in (
            dict(clean_title="바밤바 아이스크림 70ml×8", sale_price=0, shipping_fee=3000),
            dict(clean_title="바밤바 아이스크림 70ml 8개 12개", sale_price=4320),
        ):
            with self.subTest(item=item):
                deal = dict(item, unit_info="100ml당 6,171원", deeplink="https://link.coupang.com/a/fake")
                caption, keyboard = push_deals.format_flyer_caption_and_buttons([deal])
                self.assertNotIn("6,171원", caption)
                self.assertNotIn("6,171원", str(keyboard))
                self.assertEqual(push_deals._verified_unit_info(deal), "")

    def test_update_button_with_same_offer_quote(self):
        from datetime import datetime
        item = dict(source="direct_tracker", product_id="123", short_title="전동칫솔", clean_title="전동칫솔",
                    deeplink="https://link.coupang.com/a/test", option_key="pid:123:vid:789",
                    shipping_label="무료배송", sale_price=55000, orig_price=100000)
        row = dict(productId=123, productPrice=65000, isFreeShipping=True,
                   productUrl="https://link.coupang.com/re/AFFSDP?pageKey=123&itemId=456&vendorItemId=789")
        options = [[dict(text="2️⃣ 전동칫솔 · 45%↓ 55,000원 ↗", url=item["deeplink"], style="success")]]
        post = dict(message_id=123, items=[item], inline_kb=options, caption="운영자 편집")
        with patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", False), \
             patch.object(push_deals, "fetch_active_posted_messages", return_value=[post]), \
             patch.object(push_deals.coupang_api, "search_products", return_value=dict(rCode="0", data=[row])), \
             patch.object(push_deals, "edit_telegram_reply_markup", side_effect=[False, True]) as edit, \
             patch.object(push_deals, "update_posted_message", return_value=True) as sync:
            self.assertEqual(push_deals.check_and_mark_closed_posts(), 0)
            sync.assert_not_called()
            self.assertEqual(push_deals.check_and_mark_closed_posts(), 1)
            self.assertNotIn("caption", sync.call_args.kwargs)
            updated, = sync.call_args.kwargs["items"]
            self.assertEqual(updated["sale_price"], 55000)
            self.assertEqual(updated["quoted_price"], 65000)
            self.assertFalse(sync.call_args.kwargs["all_closed"])
            button = edit.call_args.args[2][0][0]
            self.assertIn("2️⃣ 전동칫솔 · 쿠팡 조회 65,000원 (35%↓)", button["text"])
            self.assertEqual(button["url"], item["deeplink"])

        now = datetime.now(push_deals.KST)
        # 커뮤니티 딜(dealbada, arca, ruliweb, ppomppu)은 API 일반판매가 조회 및 버튼 덮어쓰기 금지
        for comm_src in ("dealbada", "arca", "ruliweb", "ppomppu"):
            comm_item = dict(item, source=comm_src, option_key="pid:123:iid:456", sale_price=45900, orig_price=80000)
            comm_kb = [[dict(text="2️⃣ 필립스 소닉케어 · 42%↓ 45,900원 ↗", url=comm_item["deeplink"], style="success")]]
            with patch.object(push_deals.coupang_api, "search_products") as mock_comm_search:
                push_deals._refresh_posted_price(comm_item, now)
                mock_comm_search.assert_not_called()
            self.assertNotIn("quoted_price", comm_item)
            stale_comm = dict(comm_item, quoted_price=53840, quote_time="12/06 01:33")
            kept_kb = push_deals._posted_reply_markup([stale_comm], comm_kb)
            self.assertEqual(kept_kb[0][0]["text"], "2️⃣ 필립스 소닉케어 · 42%↓ 45,900원 ↗")

        # direct_tracker는 복수 판매자/미정가 시 스킵, 단일 동일 옵션 55,000원 회복 시 갱신 확인
        dt_iid = dict(item, source="direct_tracker", option_key="pid:123:iid:456")
        other_seller = dict(row, productUrl=row["productUrl"].replace("789", "999"))
        for rows in ([row, other_seller], [dict(row, productPrice=None)], []):
            with patch.object(push_deals.coupang_api, "search_products", return_value=dict(rCode="0", data=rows)):
                push_deals._refresh_posted_price(dt_iid, now)
                self.assertNotIn("quoted_price", dt_iid)
        with patch.object(push_deals.coupang_api, "search_products", return_value=dict(rCode="0", data=[row])):
            push_deals._refresh_posted_price(dt_iid, now)
        dt_button = push_deals._posted_reply_markup([dt_iid], options)[0][0]
        self.assertIn("쿠팡 조회 65,000원", dt_button["text"])
        with patch.object(push_deals.coupang_api, "search_products",
                          return_value=dict(rCode="0", data=[dict(row, productPrice=55000)])):
            push_deals._refresh_posted_price(dt_iid, now)
        self.assertEqual(dt_iid["quoted_price"], 55000)

    def test_priority1_shipping_wow_and_unit_price_guards(self):
        import flyer_renderer
        from price_history import compute_effective_unit_metrics, has_ambiguous_option_or_price

        # 1) #684 비비고 왕교자 다중 옵션 제목 오계산(봉당 1,085원) 차단
        ambig_title = "비비고 왕교자1.05kg/8봉 53,280 1.4kg/5봉 43,400무배"
        self.assertEqual(has_ambiguous_option_or_price(ambig_title, "", sale_price=43400), (True, "ambiguous_option_price_pairs"))
        self.assertEqual(compute_effective_unit_metrics(ambig_title, 43400), {})
        self.assertEqual(push_deals.compute_unit_pricing(ambig_title, 43400), "")
        self.assertEqual(push_deals.compute_unit_pricing("비비고 만두 8봉 / 5봉", 43400), "")

        # 2) #681 코멧 위생롤백 600개입 x 2개 -> 100장당 773원 & 물티슈 100매당 단가
        bag_title = "코멧 위생롤백, 중(M)(25 x 35cm), 600개입, 2개"
        m_bag = compute_effective_unit_metrics(bag_title, 9270)
        self.assertEqual(m_bag["unit_count"], 1200)
        self.assertEqual(m_bag["display_unit"], "100장당 773원")
        self.assertEqual(m_bag["per_pack_display"], "100장당 773원")
        self.assertEqual(flyer_renderer.extract_unit_part(bag_title, m_bag["display_unit"], sale_price=9270), "100장당 773원 · 1,200장")

        m_wipe = compute_effective_unit_metrics("물티슈 100매입, 10개", 9900)
        self.assertEqual(m_wipe["unit_count"], 1000)
        self.assertEqual(m_wipe["display_unit"], "100매당 990원")

        # 3) 와우/쿠폰 조건 및 19,800원 미만 로켓와우 무료배송 조건 감지
        ship_wow = push_deals.parse_shipping_details("[쿠팡와우] 비비고 육개장 15,210원/무료")
        self.assertEqual(ship_wow["shipping_type"], "conditional")
        self.assertEqual(ship_wow["shipping_label"], "와우 무료배송")

        p_wow = push_deals.parse_pricing_details("[쿠팡] 소닉케어 (45,900원/무료)", "WOW! 와우할인가 45,900원")
        self.assertEqual(p_wow["sale_price"], 45900)
        self.assertEqual(p_wow["price_condition"], "wow")
        self.assertEqual(p_wow["shipping_label"], "와우 무료배송")

        # #691 디벨라 토마토 8,480원 (isRocket=True, isFreeShipping=False) -> 로켓와우 무료배송 보정
        p_info_691 = {"final_price": 8480, "shipping_fee": 0, "shipping_type": "free", "shipping_condition": "", "shipping_label": "무료배송"}
        api_rocket = {
            "rCode": "0",
            "data": {
                "productData": [
                    {"productId": 6732098127, "productPrice": 10600, "isRocket": True, "isFreeShipping": False,
                     "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=6732098127&vendorItemId=555"},
                ]
            },
        }
        with patch.object(push_deals.coupang_api, "search_products", return_value=api_rocket):
            upgraded = push_deals._refine_community_rocket_shipping(
                p_info_691, "arca", "6732098127", "디벨라 홀 토마토 통조림, 400g, 6개", "pid:6732098127:cfg:wt:400g:n6"
            )
        self.assertTrue(upgraded)
        self.assertEqual(p_info_691["shipping_type"], "conditional")
        self.assertEqual(p_info_691["shipping_label"], "로켓와우 무료배송")

        # 19,800원 이상이면 무료배송 유지
        p_info_hi = {"final_price": 45900, "shipping_fee": 0, "shipping_type": "free", "shipping_condition": "", "shipping_label": "무료배송"}
        with patch.object(push_deals.coupang_api, "search_products") as mock_hi:
            self.assertFalse(push_deals._refine_community_rocket_shipping(p_info_hi, "dealbada", "6239624318", "필립스 소닉케어 3100"))
            mock_hi.assert_not_called()
        self.assertEqual(p_info_hi["shipping_label"], "무료배송")

    def test_closed_post_without_purchase_button_syncs_only_metadata(self):
        item = {"source": "arca", "source_url": "https://arca.live/b/hotdeal/1", "deeplink": "https://link.coupang.com/a/test"}
        post = {"message_id": 123, "items": [item], "inline_kb": []}
        with patch.dict(os.environ, {"GITHUB_ACTIONS": ""}), \
             patch.object(push_deals, "fetch_active_posted_messages", return_value=[post]), \
             patch.object(push_deals, "_is_source_post_closed", return_value=True), \
             patch.object(push_deals.requests, "post") as telegram, \
             patch.object(push_deals, "update_posted_message", return_value=True) as sync:
            self.assertEqual(push_deals.check_and_mark_closed_posts(), 1)
        telegram.assert_not_called()
        sync.assert_called_once_with(123, items=[dict(item, closed=True)], inline_kb=[], all_closed=True)

    def test_only_confirmed_closure_of_main_product_counts(self):
        from types import SimpleNamespace

        self.assertFalse(push_deals._has_closure_comments(["품절 임박이래요", "오늘 마감 예정"]))
        self.assertTrue(push_deals._has_closure_comments(["이미 품절", "종료됐습니다"]))
        for source, html, expected in [
            ("dealbada", "<h1>[종료] 다른 글</h1><h2 id='bo_v_title'>품절임박</h2>", False),
            ("dealbada", "<h1>사이트 이름</h1><h2 id='bo_v_title'>[종료] 생수</h2>", True),
            ("dealbago", "<h1>생수</h1><aside>다른 상품 <span class='badge'>판매종료</span></aside>", False),
        ]:
            with self.subTest(source=source, html=html), patch.object(
                push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=html)
            ):
                self.assertEqual(push_deals._is_source_post_closed(source, "https://example.com/1"), expected)

    def test_posted_deal_stays_open_without_explicit_closure(self):
        from types import SimpleNamespace

        page = '<h1>소닉케어 3100</h1><p>일반가 53,840원</p>'
        items = [{"source": source, "source_url": "https://example.com/1", "sale_price": 45900,
                  "clean_title": "필립스 소닉케어 3100", "product_id": "6239624318"}
                 for source in ("direct_tracker", "goldbox", "dealbada", "jirum", "dealbago", "lowchart")]
        post = {"message_id": 690, "items": items}
        with patch.dict(os.environ, {"GITHUB_ACTIONS": ""}):
            for status in (200, 302, 403, 404, 410, 503):
                with self.subTest(status=status), patch.object(push_deals, "fetch_active_posted_messages", return_value=[post]), \
                     patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=status, text=page)), \
                     patch.object(push_deals.coupang_api, "search_products") as search, \
                     patch.object(push_deals, "edit_telegram_reply_markup") as edit, \
                     patch.object(push_deals, "update_posted_message", return_value=True) as sync, \
                     patch.object(push_deals, "record_post_check_attempt") as attempt:
                    self.assertEqual(push_deals.check_and_mark_closed_posts(), 0)
                    search.assert_not_called()
                    edit.assert_not_called()
                    sync.assert_not_called()
                    attempt.assert_called_once_with(690)

    def test_is_source_post_closed_extended_selectors(self):
        from unittest.mock import MagicMock, patch

        def _resp(html: str, status: int = 200):
            m = MagicMock()
            m.status_code = status
            m.text = html
            return m

        with patch.object(push_deals.requests, "get", return_value=_resp('<div id="topTitle"><span class="topTitle-end">종료</span></div>')):
            self.assertTrue(push_deals._is_source_post_closed("ppomppu", "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=1"))

        with patch.object(push_deals.requests, "get", return_value=_resp('<span class="subject_inner_text">[종료] 테스트 특가</span>')):
            self.assertTrue(push_deals._is_source_post_closed("ruliweb", "https://bbs.ruliweb.com/market/board/1020/read/1"))

        fm_cmts = "".join(f'<li class="xe_content">일반 댓글 {i}</li>' for i in range(25)) + (
            '<li class="xe_content">가격 정상화 됐네요</li>'
            '<li class="xe_content">품절이네요</li>'
        )
        with patch.object(push_deals.requests, "get", return_value=_resp(f'<div class="rd_hd"><h1>정상 제목</h1></div><ul class="fdb_lst_ul">{fm_cmts}</ul>')):
            self.assertFalse(push_deals._is_source_post_closed("fmkorea", "https://www.fmkorea.com/123"))

        cool_cmts = "".join(f'<div class="cmt_contents">일반 댓글 {i}</div>' for i in range(25)) + (
            '<div class="cmt_contents">품절되었습니다</div>'
            '<div class="cmt_contents">마감됐어요</div>'
        )
        with patch.object(push_deals.requests, "get", return_value=_resp(f'<div id="bo_v_title">정상 제목</div><div id="bo_vc">{cool_cmts}</div>')):
            self.assertFalse(push_deals._is_source_post_closed("coolenjoy", "https://coolenjoy.net/bbs/jirum/123"))

        with patch.object(push_deals.requests, "get", return_value=_resp("<h1>[종료] 필립스 소닉케어 3100</h1>")):
            self.assertTrue(push_deals._is_source_post_closed("dealbada", "https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic&wr_id=573171"))

    def test_run_top_clicks_recap_if_evening(self):
        from datetime import datetime, timezone, timedelta
        from unittest.mock import patch

        kst = timezone(timedelta(hours=9))
        seen = set()
        quota = {}

        self.assertFalse(push_deals.ENABLE_TOP_CLICKS_RECAP)

        # 비활성화 시 20:30여도 송출하지 않음
        with patch.object(push_deals, "ENABLE_TOP_CLICKS_RECAP", False), \
             patch.object(push_deals, "fetch_active_posted_messages") as mock_posts:
            res_disabled = push_deals.run_top_clicks_recap_if_evening(
                seen, quota, now_dt=datetime(2026, 11, 28, 20, 35, tzinfo=kst)
            )
        self.assertEqual(res_disabled, 0)
        mock_posts.assert_not_called()

        with patch.object(push_deals, "ENABLE_TOP_CLICKS_RECAP", True):
            # 20:10(20:25 이전)은 스킵
            with patch.object(push_deals, "fetch_active_posted_messages") as mock_posts:
                res_skip = push_deals.run_top_clicks_recap_if_evening(
                    seen, quota, now_dt=datetime(2026, 11, 28, 20, 10, tzinfo=kst)
                )
            self.assertEqual(res_skip, 0)
            mock_posts.assert_not_called()

            fake_posts = [
                {
                    "message_id": 900,
                    "all_closed": False,
                    "items": [
                        {"deal_id": "g1", "product_id": "10", "source": "goldbox", "clean_title": "골드박스 제외", "sale_price": 15000, "discount_rate": 50, "deeplink": "https://link.coupang.com/a/gb"},
                        {"deal_id": "c1", "product_id": "11", "source": "arca", "clean_title": "종료딜 제외", "sale_price": 15000, "discount_rate": 45, "closed": True, "deeplink": "https://link.coupang.com/a/closed"},
                        {"deal_id": "r1", "product_id": "12", "source": "arca", "clean_title": "단축URL 제외", "sale_price": 15000, "discount_rate": 45, "deeplink": "https://hotpang-click.produckyou.workers.dev/r/abc"},
                        {"deal_id": "j1", "product_id": "1001", "source": "jirum", "clean_title": "인기 상품 A", "orig_price": 30000, "sale_price": 15000, "discount_rate": 50, "unit_info": "개당 500원", "deeplink": "https://link.coupang.com/a/officialA"},
                        {"deal_id": "j1_dup", "product_id": "1001", "source": "ruliweb", "clean_title": "인기 상품 A 중복", "sale_price": 15000, "discount_rate": 40, "deeplink": "https://link.coupang.com/a/dupA"},
                        {"deal_id": "a2", "product_id": "1002", "source": "arca", "clean_title": "인기 상품 B", "orig_price": 40000, "sale_price": 22000, "discount_rate": 45, "deeplink": "https://link.coupang.com/a/officialB"},
                    ],
                }
            ]
            with patch.object(push_deals, "fetch_active_posted_messages", return_value=fake_posts), \
                 patch.object(push_deals, "render_hotdeal_flyer", return_value=b"PNG"), \
                 patch.object(push_deals, "send_telegram_photo_bytes", return_value=True) as mock_send, \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals.time, "sleep"):
                res_ok = push_deals.run_top_clicks_recap_if_evening(
                    seen, quota, now_dt=datetime(2026, 11, 28, 20, 35, tzinfo=kst)
                )
            self.assertEqual(res_ok, 1)
            self.assertIn("evening_best_20261128", seen)
            sent_caption = mock_send.call_args[0][2]
            sent_kb = mock_send.call_args[0][3]
            self.assertIn("로켓배송 마감 전 · 오늘의 베스트 핫딜 TOP", sent_caption)
            self.assertNotIn("골드박스 제외", sent_caption)
            self.assertNotIn("종료딜 제외", sent_caption)
            self.assertNotIn("단축URL 제외", sent_caption)
            btn_urls = [b.get("url", "") for row in sent_kb for b in row]
            self.assertIn("https://link.coupang.com/a/officialA", btn_urls)
            self.assertIn("https://link.coupang.com/a/officialB", btn_urls)
            self.assertFalse(any("/r/" in u for u in btn_urls))

    def test_price_history_prune_old_records(self):
        import tempfile
        from datetime import datetime, timezone, timedelta
        from pathlib import Path
        from price_history import PriceHistoryDB

        kst = timezone(timedelta(hours=9))
        now_dt = datetime(2026, 11, 28, 4, 5, tzinfo=kst)
        old_dt = now_dt - timedelta(days=150)

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test_prune.db")
            db = PriceHistoryDB(db_path)
            db.record_observation("pid:1001:vid:1", "1001", 10000, 10000, shipping_type="free", now=old_dt)
            db.record_observation("pid:1002:vid:2", "1002", 12000, 12000, shipping_type="free", now=now_dt)
            db.record_published("pid:1001:vid:1", "1001", 10000, 10000, now=old_dt)
            db.record_published("pid:1002:vid:2", "1002", 12000, 12000, now=now_dt)
            db.set_source_cooldown("arca", 403, 10, "old", now=old_dt)
            db.set_source_cooldown("clien", 429, 30, "active", now=now_dt)

            res = db.prune_old_records(days=120, now=now_dt)
            self.assertEqual(res["observations"], 0)
            self.assertEqual(res["published"], 0)
            self.assertEqual(db.get_last_published("pid:1001:vid:1")["sale_price"], 10000)
            with db._connect() as conn:
                for table in ("price_observations", "published_prices", "publication_history"):
                    self.assertEqual(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 2)
            self.assertEqual(res["cooldowns"], 1)
            self.assertIsNotNone(db.get_source_cooldown("clien", now=now_dt))
            self.assertIsNone(db.get_source_cooldown("arca", now=now_dt))

    def test_ci_403_ephemeral_run_block_and_ruliweb_timeout_break(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import MagicMock, patch
        import requests
        from price_history import PriceHistoryDB

        with tempfile.TemporaryDirectory() as tmpdir:
            db = PriceHistoryDB(str(Path(tmpdir) / "test_ci_cd.db"))
            # 1) Pre-existing cached 403/429 cooldowns are auto-cleared under GITHUB_ACTIONS
            db.set_source_cooldown("ppomppu", 403, 120, reason="http_403")
            db.set_source_cooldown("clien", 429, 30, reason="http_429")
            push_deals._RUN_BLOCKED_SOURCES.clear()
            with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
                self.assertIsNone(push_deals._is_source_blocked_this_run("ppomppu", db))
                self.assertIsNone(db.get_source_cooldown("ppomppu"))
                self.assertIsNone(push_deals._is_source_blocked_this_run("clien", db))
                self.assertIsNone(db.get_source_cooldown("clien"))

                # 2) New 403 & 429 under GITHUB_ACTIONS block only current run, NOT DB
                resp_403 = MagicMock(status_code=403)
                resp_429 = MagicMock(status_code=429)
                with patch.object(push_deals, "get_price_db", return_value=db):
                    push_deals._record_source_http_block("arca", resp_403)
                    push_deals._record_source_http_block("dealbada", resp_429)
                self.assertIsNotNone(push_deals._is_source_blocked_this_run("arca", db))
                self.assertIsNotNone(push_deals._is_source_blocked_this_run("dealbada", db))
                self.assertIsNone(db.get_source_cooldown("arca"))
                self.assertIsNone(db.get_source_cooldown("dealbada"))
                push_deals._RUN_BLOCKED_SOURCES.clear()
                self.assertIsNone(push_deals._is_source_blocked_this_run("arca", db))
                self.assertIsNone(push_deals._is_source_blocked_this_run("dealbada", db))

        # 3) Ruliweb ConnectTimeout breaks HTML loop on 1st URL and falls back to RSS once
        with patch.object(push_deals.requests, "get", side_effect=requests.exceptions.ConnectTimeout("timeout")) as mock_get:
            res = push_deals.collect_ruliweb_deals(max_pages=3)
        self.assertEqual(res, [])
        self.assertEqual(mock_get.call_count, 2)

    def test_honest_observed_low_badges_and_watch_deeplinks(self):
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        import flyer_renderer
        from price_history import PriceHistoryDB

        kst = timezone(timedelta(hours=9))
        base_dt = datetime.now(kst)
        p_info = {
            "orig_price": 20000,
            "final_price": 10970,
            "sale_price": 10970,
            "shipping_fee": 0,
            "shipping_type": "free",
            "shipping_condition": "",
            "discount_rate": 45,
        }
        deal_meta = {"votes": 5, "comments": 3, "url": "https://www.coupang.com/vp/products/77777777"}

        with tempfile.TemporaryDirectory() as tmpdir:
            db = PriceHistoryDB(str(Path(tmpdir) / "obs_tier.db"))
            for i in range(2):
                db.record_observation("pid:77777777:vid:12", "77777777", 12170, 12170, shipping_type="free", now=base_dt - timedelta(days=i + 1))
            res_2d = push_deals.evaluate_deal_quality(
                deal_meta, "ppomppu", p_info, "파워에이드 900ml 12병", "", option_key="pid:77777777:vid:12", price_db=db
            )
            self.assertFalse(res_2d["is_30d_low"])
            self.assertEqual(res_2d["observed_low_label"], "직전 관측가보다 1,200원↓ (2일)")

            for i in range(2, 7):
                db.record_observation("pid:77777777:vid:12", "77777777", 12500, 12500, shipping_type="free", now=base_dt - timedelta(days=i + 1))
            res_7d = push_deals.evaluate_deal_quality(
                deal_meta, "ppomppu", p_info, "파워에이드 900ml 12병", "", option_key="pid:77777777:vid:12", price_db=db
            )
            self.assertTrue(res_7d["is_30d_low"])
            self.assertEqual(res_7d["observed_low_label"], "7일 관측 최저가")

        single_short = [{
            "clean_title": "파워에이드 900ml 12병",
            "short_title": "파워에이드 900ml",
            "source": "ppomppu",
            "track": "A",
            "sale_price": 10970,
            "orig_price": 20000,
            "discount_rate": 45,
            "unit_info": "1L당 1,016원",
            "shipping_label": "무료",
            "deeplink": "https://hotpang-click.produckyou.workers.dev/r/pwr90012",
            "is_30d_low": False,
            "observed_low_label": "직전 관측가보다 1,200원↓ (2일)",
        }]
        cap1, kb1 = flyer_renderer.format_flyer_caption_and_buttons(single_short, include_bot_footer=True)
        self.assertIn("📉<b>[직전 관측가보다 1,200원↓ (2일)]</b>", cap1)
        self.assertEqual(len(kb1), 2)
        flat_urls_1 = [b.get("url", "") for row in kb1 for b in row]
        self.assertEqual(flat_urls_1[-1], "https://t.me/coupang_deal_hub_bot?start=categories")

        two_short = [
            single_short[0],
            {**single_short[0], "clean_title": "토레타 500ml 24병", "deeplink": "https://hotpang-click.produckyou.workers.dev/r/trt50024", "is_30d_low": True, "observed_low_label": "7일 관측 최저가", "observed_days": 7},
        ]
        cap2, kb2 = flyer_renderer.format_flyer_caption_and_buttons(two_short, include_bot_footer=True)
        self.assertIn("🏆<b>[7일 관측 최저가]</b>", cap2)
        self.assertEqual(len(kb2), 3)
        flat_urls_2 = [b.get("url", "") for row in kb2 for b in row]
        self.assertEqual(flat_urls_2[-1], flat_urls_1[-1])

    def test_track_b3_consumable_and_ppomppu_mobile_rss_fallbacks(self):
        from unittest.mock import MagicMock, patch

        p0_free = {
            "orig_price": 0,
            "final_price": 18900,
            "discount_rate": 0,
            "shipping_fee": 0,
            "shipping_type": "free",
            "shipping_condition": "",
        }
        # 0) 기본 설정(할인율 0% 비활성화)에서는 소비재 단가+반응 딜도 차단
        r_coke_def = push_deals.evaluate_deal_quality(
            {"votes": 1, "downvotes": 0, "comments": 6},
            "arca",
            p0_free,
            "코카콜라 제로 레몬라임, 190ml, 60개",
            "무료배송",
        )
        self.assertFalse(r_coke_def["passed"])

        # 1) (옵트인 시) Unit-priced consumables like Coca-Cola (v=1, c=6) and Quaker cereal (v=0, c=7) pass Track B3
        with patch.object(push_deals, "ENABLE_COMMUNITY_HOT_NO_ORIG", True):
            r_coke = push_deals.evaluate_deal_quality(
                {"votes": 1, "downvotes": 0, "comments": 6},
                "arca",
                p0_free,
                "코카콜라 제로 레몬라임, 190ml, 60개",
                "무료배송",
            )
            self.assertTrue(r_coke["passed"])
            self.assertEqual(r_coke["track"], "B")

            r_oat = push_deals.evaluate_deal_quality(
                {"votes": 0, "downvotes": 0, "comments": 7},
                "arca",
                {**p0_free, "final_price": 4900},
                "퀘이커 오트 그래놀라 시리얼 골든넛츠 350g",
                "무료배송",
            )
            self.assertTrue(r_oat["passed"])
            self.assertEqual(r_oat["track"], "B")

            r_laundry = push_deals.evaluate_deal_quality(
                {"votes": 0, "downvotes": 0, "comments": 15},
                "ppomppu",
                {**p0_free, "final_price": 4900},
                "[쿠팡] 우리에코 이염방지 세탁시트 100매 (4,900원/무료)",
                "장당 49원 무료배송",
            )
            self.assertEqual(r_laundry["category"], "living")
            self.assertTrue(r_laundry["passed"])
            self.assertEqual(r_laundry["track"], "B")

            r_powerade = push_deals.evaluate_deal_quality(
                {"votes": 3, "downvotes": 0, "comments": 0},
                "arca",
                {**p0_free, "final_price": 10970},
                "파워에이드 마운틴 블라스트, 900ml, 12개",
                "무료배송",
            )
            self.assertEqual(r_powerade["category"], "food")
            self.assertTrue(r_powerade["passed"])
            self.assertEqual(r_powerade["track"], "B")

            # 2) Non-unit generic item with votes=0 still rejected
            r_gen = push_deals.evaluate_deal_quality(
                {"votes": 0, "downvotes": 0, "comments": 20},
                "ppomppu",
                {**p0_free, "final_price": 12000},
                "논란 중인 상품 12,000원",
                "가성비 좋고 저렴함 무료배송",
            )
            self.assertFalse(r_gen["passed"])

        # 3) collect_ppomppu_deals falls back to mobile + RSS when desktop returns 403
        mobile_html = (
            '<a href="/new/bbs_view.php?id=ppomppu&no=752601">[쿠팡] 코멧 생수 2L 12병 (6,900원/무료)</a>'
        )
        rss_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            "<rss><channel><item>"
            "<title>[쿠팡] 곰곰 백미 10kg (24,900원/무배)</title>"
            "<link>https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&amp;no=752602</link>"
            "</item></channel></rss>"
        )
        seen_urls = []

        def fake_get(url, **_kw):
            seen_urls.append(url)
            resp = MagicMock()
            resp.headers = {"content-type": "text/html; charset=utf-8"}
            if "zboard.php" in url:
                resp.status_code = 403
                resp.text = "Forbidden"
            elif "m.ppomppu.co.kr/new/bbs_list.php" in url:
                resp.status_code = 200
                resp.text = mobile_html
            elif "rss.php" in url:
                resp.status_code = 200
                resp.text = rss_xml
            else:
                resp.status_code = 404
                resp.text = ""
            return resp

        with patch.object(push_deals.requests, "get", side_effect=fake_get), \
             patch.object(push_deals.time, "sleep"):
            got = push_deals.collect_ppomppu_deals(max_pages=2)
        got_ids = {d["id"] for d in got}
        self.assertEqual(got_ids, {"ppomppu_752601", "ppomppu_752602"})

        # 4) parse_ppomppu_detail falls back to mobile view when desktop returns 403
        def fake_detail_get(url, **_kw):
            resp = MagicMock()
            resp.headers = {"content-type": "text/html; charset=utf-8"}
            if "zboard/view.php" in url:
                resp.status_code = 403
                resp.text = "Forbidden"
            elif "m.ppomppu.co.kr/new/bbs_view.php" in url:
                resp.status_code = 200
                resp.text = '<div class="cont">무료배송 https://www.coupang.com/vp/products/888999</div>'
            else:
                resp.status_code = 200
                resp.text = "[]"
            return resp

        try:
            with patch.object(push_deals.requests, "get", side_effect=fake_detail_get), \
                 patch.object(push_deals.time, "sleep"):
                detail = push_deals.parse_ppomppu_detail("https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=752601")
            self.assertIsNotNone(detail)
            self.assertIn("888999", detail["coupang_url"])
        finally:
            push_deals._RUN_BLOCKED_SOURCES.clear()

        # 5) collect_ruliweb_deals requests plain board page before search URL
        ruli_urls = []

        def fake_ruli_get(url, **_kw):
            ruli_urls.append(url)
            resp = MagicMock(status_code=200, text="<html></html>")
            return resp

        with patch.object(push_deals.requests, "get", side_effect=fake_ruli_get):
            push_deals.collect_ruliweb_deals(max_pages=2)
        self.assertTrue(ruli_urls[0].endswith("?page=1"))
        self.assertIn("search_type=subject", ruli_urls[-1])

    def test_ppomppu_empty_200_fallback_routes_and_category_best_shadow(self):
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from unittest.mock import MagicMock, patch
        from price_history import PriceHistoryDB

        # 1) PC returns HTTP 200 with 0 coupang items -> still falls back to mobile + RSS & records routes
        mobile_html = '<a href="/new/bbs_view.php?id=ppomppu&no=752701">[쿠팡] 삼다수 2L 12병 (10,800원/무료)</a>'
        rss_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            "<rss><channel><item>"
            "<title>[쿠팡] 농심 신라면 20봉 (14,900원/무배)</title>"
            "<link>https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&amp;no=752702</link>"
            "</item></channel></rss>"
        )

        def fake_pc200_get(url, **_kw):
            resp = MagicMock()
            resp.headers = {"content-type": "text/html; charset=utf-8"}
            if "zboard.php" in url:
                resp.status_code = 200
                resp.text = "<html><body><table></table></body></html>"
            elif "m.ppomppu.co.kr" in url:
                resp.status_code = 200
                resp.text = mobile_html
            elif "rss.php" in url:
                resp.status_code = 200
                resp.text = rss_xml
            else:
                resp.status_code = 404
                resp.text = ""
            return resp

        with patch.object(push_deals.requests, "get", side_effect=fake_pc200_get), \
             patch.object(push_deals.time, "sleep"):
            got = push_deals.collect_ppomppu_deals(max_pages=1)
        self.assertEqual({d["id"] for d in got}, {"ppomppu_752701", "ppomppu_752702"})
        self.assertEqual(push_deals._LAST_PPOMPPU_ROUTE_IDS["pc"], [])
        self.assertEqual(push_deals._LAST_PPOMPPU_ROUTE_IDS["mobile"], ["ppomppu_752701"])
        self.assertEqual(push_deals._LAST_PPOMPPU_ROUTE_IDS["rss"], ["ppomppu_752702"])

        # 2) Category Best Shadow observes prices silently without calling Telegram send
        kst = timezone(timedelta(hours=9))
        now_dt = datetime(2026, 11, 28, 17, 15, tzinfo=kst)
        with tempfile.TemporaryDirectory() as tmpdir:
            db = PriceHistoryDB(str(Path(tmpdir) / "shadow.db"))
            opt_drop = "pid:9001:vid:8001"
            for d_ago in range(1, 6):
                db.record_observation(
                    opt_drop,
                    "9001",
                    20000,
                    20000,
                    shipping_type="wow_free",
                    category="food",
                    source="catbest_shadow",
                    now=now_dt - timedelta(days=d_ago),
                )

            api_payload = {
                "rCode": "0",
                "data": [
                    {
                        "productId": 9001,
                        "productName": "신선한 대란 30구",
                        "productPrice": 15000,
                        "isRocket": True,
                        "isFreeShipping": False,
                        "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=9001&itemId=7001&vendorItemId=8001",
                    },
                    {
                        "productId": 9002,
                        "productName": "코멧 키친타월 150매 6롤",
                        "productPrice": 6990,
                        "isRocket": True,
                        "isFreeShipping": True,
                        "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=9002&itemId=7002&vendorItemId=8002",
                    },
                ],
            }
            seen = set()
            funnel = {}
            with patch.object(push_deals.coupang_api, "get_best_category_products", return_value=api_payload), \
                 patch.object(push_deals, "CATEGORY_BEST_SHADOW_IDS", (1012,)), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "send_telegram_photo_bytes") as mock_tg:
                observed = []
                stat = push_deals.run_category_best_shadow_observe(seen, db, funnel_by_source=funnel, now_dt=now_dt, observed_rows=observed)
                self.assertEqual(stat["found"], 2)
                self.assertEqual(stat["price_ok"], 2)
                self.assertEqual(stat["passed"], 1)
                self.assertEqual(funnel["catbest_shadow"]["reasons"]["no_baseline_yet"], 1)
                mock_tg.assert_not_called()

                # Re-running in same 3h slot skips automatically
                stat2 = push_deals.run_category_best_shadow_observe(seen, db, funnel_by_source=funnel, now_dt=now_dt)
                self.assertEqual(stat2["found"], 0)
                with patch.object(push_deals.coupang_api, "get_goldbox_products") as mock_gb, \
                     patch.object(push_deals.coupang_api, "search_products") as search, \
                     patch.object(push_deals, "_notify_direct_drop_review") as review:
                    direct = push_deals.run_direct_coupang_price_tracker(seen, db, category_rows=observed, now_dt=now_dt)
                    self.assertEqual(direct["category_observed"], 2)
                    self.assertEqual(direct["passed"], 1)
                    review.assert_not_called()
                    search.assert_not_called()
                    mock_gb.assert_not_called()

    def test_direct_coupang_tracker_watchlist_and_newsroom(self):
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from unittest.mock import MagicMock, patch
        from price_history import PriceHistoryDB

        kst = timezone(timedelta(hours=9))
        now_dt = datetime(2026, 11, 28, 15, 0, tzinfo=kst)

        with tempfile.TemporaryDirectory() as tmpdir:
            db = PriceHistoryDB(str(Path(tmpdir) / "direct.db"))

            # 1) Watchlist cap + priority eviction + prior price stats
            for i in range(5):
                db.upsert_tracked_item(
                    f"pid:low{i}:vid:{i}",
                    f"low{i}",
                    f"일반 상품 {i}",
                    f"일반상품{i}",
                    priority=1,
                    last_price=10000,
                    max_items=3,
                    now=now_dt,
                )
            due_all = db.list_due_tracked_items(limit=10, now=now_dt)
            self.assertEqual(len(due_all), 3)

            # 2) Hotpack 2-day 39% early drop (only exact vid matches among 4 prices under same productId)
            opt_hotpack = "pid:9754897026:vid:888001"
            db.record_observation(
                opt_hotpack,
                "9754897026",
                15600,
                15600,
                shipping_type="wow_free",
                category="living",
                source="direct_tracker",
                now=now_dt - timedelta(days=2),
            )
            db.upsert_tracked_item(
                opt_hotpack,
                "9754897026",
                "하루온 포그미 붙이는핫팩",
                "하루온 포그미 붙이는핫팩",
                category="living",
                shipping_type="wow_free",
                source="catbest_shadow",
                priority=5,
                last_price=15600,
                max_items=40,
                now=now_dt - timedelta(days=2),
            )

            # High-ticket Category Best appliance (>50,000원, 5-day median 140,000 -> 97,820원)
            opt_bosch = "pid:555001:vid:999001"
            for d_ago in range(1, 6):
                db.record_observation(
                    opt_bosch,
                    "555001",
                    140000,
                    140000,
                    shipping_type="wow_free",
                    category="it",
                    source="direct_tracker",
                    now=now_dt - timedelta(days=d_ago),
                )

            cat_rows = [
                {
                    "productId": 555001,
                    "productName": "보쉬 전동드릴 세트",
                    "productPrice": 97820,
                    "isRocket": True,
                    "isFreeShipping": False,
                    "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=555001&itemId=1&vendorItemId=999001",
                }
            ]
            search_payload = {
                "rCode": "0",
                "data": {"productData": [
                    {
                        "productId": 9754897026,
                        "productName": "하루온 포그미 붙이는핫팩 대용량",
                        "productPrice": 35600,
                        "isRocket": True,
                        "isFreeShipping": False,
                        "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=9754897026&itemId=2&vendorItemId=888002",
                    },
                    {
                        "productId": 9754897026,
                        "productName": "하루온 포그미 붙이는핫팩",
                        "productPrice": 9500,
                        "isRocket": True,
                        "isFreeShipping": False,
                        "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=9754897026&itemId=1&vendorItemId=888001",
                    },
                ]},
            }
            alerts = [
                {
                    "id": 91,
                    "chat_id": "555777",
                    "keyword": f"opt:{opt_hotpack}",
                    "keyword_norm": f"opt:{opt_hotpack}",
                    "max_price": 10000,
                    "min_discount": 0,
                    "exclude_terms": "",
                    "paused": 0,
                }
            ]
            seen = set()
            funnel = {}
            sent_dms = []

            def fake_send_tg(**kwargs):
                sent_dms.append(kwargs)
                return True

            with patch.object(push_deals.coupang_api, "get_goldbox_products") as mock_gb, \
                 patch.object(push_deals.coupang_api, "search_products", return_value=search_payload), \
                 patch.object(push_deals, "send_telegram", side_effect=fake_send_tg), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "record_alert_hits"), \
                 patch.object(push_deals, "DIRECT_TRACKER_PUBLISH_MODE", "admin_review"), \
                 patch.object(push_deals, "REPORT_CHANNEL_ID", "999888"):
                res = push_deals.run_direct_coupang_price_tracker(
                    seen,
                    db,
                    alerts_cache=alerts,
                    notified_deal_ids=set(),
                    funnel_by_source=funnel,
                    category_rows=cat_rows,
                    now_dt=now_dt,
                )
            mock_gb.assert_not_called()

            self.assertEqual(res["price_ok"], 2)
            self.assertEqual(res["passed"], 2)
            self.assertEqual(res["alerts_sent"], 1)
            self.assertEqual(res["recheck_matched"], 1)
            self.assertEqual(res["recheck_attempts"], 1 + res["recheck_missed"])
            self.assertEqual(funnel["direct_tracker"]["passed"], 2)
            admin_texts = [d["text"] for d in sent_dms if str(d.get("chat_id")) == "999888"]
            user_texts = [d["text"] for d in sent_dms if str(d.get("chat_id")) == "555777"]
            self.assertTrue(any("직전 관측가 대비 39%↓ · 2회 관측" in t and "9,500원" in t for t in admin_texts))
            self.assertTrue(any("검증 급락 후보" in t and "97,820원" in t for t in admin_texts))
            self.assertEqual(len(user_texts), 1)
            self.assertIn("9,500원", user_texts[0])

            # 2-b) verified_public + flyer_queue: 3일+ 검증 급락만 공개 전단지 큐 적재, 초기 급락은 운영자 검수 DM 생략, 미하락 상품 일반 키워드 DM 차단
            self.assertEqual(push_deals.DIRECT_TRACKER_PUBLISH_MODE, "verified_public")
            self.assertFalse(push_deals.ENABLE_NEWSROOM_PROMO_ALERT)
            with db._connect() as conn:
                conn.execute("UPDATE tracked_watchlist SET last_checked_at = '' WHERE option_key = ?", (opt_hotpack,))
            pub_queue = []
            pub_dms = []
            pub_seen = set()
            alerts_with_plain = alerts + [
                {
                    "id": 92,
                    "chat_id": "666777",
                    "keyword": "평시상품",
                    "keyword_norm": "평시상품",
                    "max_price": 0,
                    "min_discount": 0,
                    "exclude_terms": "",
                    "paused": 0,
                }
            ]
            cat_rows_mixed = cat_rows + [
                {
                    "productId": 777002,
                    "productName": "평시상품 테스트 1개",
                    "productPrice": 19900,
                    "isRocket": True,
                    "isFreeShipping": True,
                    "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=777002&itemId=1&vendorItemId=777002",
                }
            ]
            with patch.object(push_deals.deal_discovery, "lookup_api_verified_chart_baseline", return_value={
                    "coupang_url": "https://www.coupang.com/vp/products/test", "baseline_source": "lowchart",
                    "comparison_price": 140000, "observed_min": 97820, "review_count": 320, "rating_value": 4.7,
                 }), patch.object(push_deals.coupang_api, "get_goldbox_products") as mock_gb_pub, \
                 patch.object(push_deals.coupang_api, "search_products", return_value=search_payload), \
                 patch.object(push_deals, "send_telegram", side_effect=lambda **kw: pub_dms.append(kw) or True), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "record_alert_hits"), \
                 patch.object(push_deals, "REPORT_CHANNEL_ID", "999888"):
                res_pub = push_deals.run_direct_coupang_price_tracker(
                    pub_seen,
                    db,
                    alerts_cache=alerts_with_plain,
                    notified_deal_ids=set(),
                    funnel_by_source=funnel,
                    category_rows=cat_rows_mixed,
                    now_dt=now_dt,
                    flyer_queue=pub_queue,
                )
            mock_gb_pub.assert_not_called()
            self.assertEqual(res_pub["queued"], 1)
            self.assertEqual(len(pub_queue), 1)
            self.assertEqual(pub_queue[0]["product_id"], "555001")
            self.assertEqual(pub_queue[0]["orig_price"], 140000)
            # 5일 관측만으로는 자체 관측 최저가 배지를 공표하지 않는다 (7일·10회 이상 필요).
            self.assertFalse(pub_queue[0]["is_30d_low"])
            self.assertEqual(pub_queue[0]["history_badge"], "")
            self.assertNotIn("최저가", pub_queue[0]["evidence_badge"])
            self.assertFalse(any(str(d.get("chat_id")) == "999888" for d in pub_dms))
            self.assertFalse(any(str(d.get("chat_id")) == "666777" for d in pub_dms))

            # 3) Newsroom promo radar sends promo only & filters CSR (when explicitly enabled)
            rss_xml = (
                '<?xml version="1.0" encoding="utf-8"?>'
                "<rss><channel>"
                "<item><title>[보도자료] 쿠팡, 임직원과 헌혈 봉사활동</title><link>https://news.coupang.com/archives/1/</link><pubDate>Fri, 27 Nov 2026 01:00:00 GMT</pubDate></item>"
                "<item><title>쿠팡, 가전·디지털 블랙프라이데이 최대 할인 기획전 진행</title><link>https://news.coupang.com/archives/2/</link><pubDate>Fri, 27 Nov 2026 01:00:00 GMT</pubDate></item>"
                "</channel></rss>"
            )
            nr_sent = []
            with patch.object(push_deals, "ENABLE_NEWSROOM_PROMO_ALERT", True), \
                 patch.object(push_deals.requests, "get", return_value=MagicMock(status_code=200, content=rss_xml.encode())), \
                 patch.object(push_deals, "send_telegram", side_effect=lambda **kw: nr_sent.append(kw) or True), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "REPORT_CHANNEL_ID", "999888"):
                c1 = push_deals.check_coupang_newsroom_promos(seen, now_dt=now_dt)
                c2 = push_deals.check_coupang_newsroom_promos(seen, now_dt=now_dt)
            self.assertEqual(c1, 1)
            self.assertEqual(c2, 0)
            self.assertIn("블랙프라이데이", nr_sent[0]["text"])
            self.assertEqual(nr_sent[0]["chat_id"], "999888")

    def test_flyer_caption_long_affsdp_urls_never_break_html(self):
        from html.parser import HTMLParser
        import flyer_renderer

        class _TagBalanceParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.stack = []

            def handle_starttag(self, tag, _attrs):
                self.stack.append(tag)

            def handle_endtag(self, tag):
                if not self.stack or self.stack[-1] != tag:
                    raise AssertionError(f"Mismatched closing tag </{tag}> (stack={self.stack})")
                self.stack.pop()

        items = []
        for i in range(4):
            url = (
                f"https://link.coupang.com/re/AFFSDP?lptag=AF1234567&pageKey={900000 + i}"
                f"&itemId={100000 + i}&vendorItemId={800000 + i}&traceid=V0-153-abcdef0123456789abcdef0123456789"
            )
            items.append({
                "deal_id": f"direct_{i}",
                "product_id": str(900000 + i),
                "source": "direct_tracker",
                "clean_title": f"쿠팡 테스트 상품 {i + 1} 500ml 20개입",
                "short_title": f"테스트상품{i + 1}",
                "orig_price": 20000,
                "sale_price": 14000,
                "discount_rate": 30,
                "unit_info": "100ml당 140원",
                "shipping_label": "와우 무료배송",
                "evidence_badge": "30일 관측가 30%↓",
                "deeplink": url,
            })

        caption, kb = flyer_renderer.format_flyer_caption_and_buttons(items, include_bot_footer=True)
        self.assertLessEqual(flyer_renderer._caption_visible_len(caption), 1024)
        self.assertTrue(caption.endswith("</i>"))
        p1 = _TagBalanceParser()
        p1.feed(caption)
        p1.close()
        self.assertEqual(p1.stack, [])
        self.assertEqual([b[0]["url"] for b in kb[:4]], [it["deeplink"] for it in items])

        # Extreme visible length (>1024 visible chars) falls back to balanced escaped plain text <= 1024 chars
        extreme = [{**it, "shipping_label": "무료배송 " + ("매우긴안내문구" * 40)} for it in items]
        ext_cap, _ = flyer_renderer.format_flyer_caption_and_buttons(extreme)
        self.assertLessEqual(flyer_renderer._caption_visible_len(ext_cap), 1024)
        p2 = _TagBalanceParser()
        p2.feed(ext_cap)
        p2.close()
        self.assertEqual(p2.stack, [])

    def test_ctr_upgrades_headline_per_pack_and_solo_bait(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from PIL import Image
        import flyer_renderer
        from price_history import PriceHistoryDB, compute_effective_unit_metrics

        # 1) 체감 묶음 단가 계산(per_pack_display)과 100ml/100g 하위 호환 유지 확인
        m_drink = compute_effective_unit_metrics("파워에이드 마운틴 블라스트, 900ml, 12병", 10970)
        self.assertEqual(m_drink["display_unit"], "1L당 1,016원")
        self.assertEqual(m_drink["per_pack_display"], "병당 914원")
        m_sheet = compute_effective_unit_metrics("우리에코 세탁시트 100매", 4900)
        self.assertEqual(m_sheet["per_pack_display"], "1매당 49원")

        # 2) 4건 묶음 전단지 첫 줄 대표상품 헤드라인 + 0% 버튼 묶음 단가 + 5줄 압축 버튼(하단 1줄) 확인
        batch4 = [
            {
                "clean_title": "코카콜라 제로 레몬라임, 190ml, 60캔",
                "short_title": "코카콜라 제로 60캔",
                "source": "arca",
                "orig_price": 0,
                "sale_price": 25030,
                "discount_rate": 0,
                "unit_info": "1L당 2,196원",
                "shipping_label": "무료배송",
                "deeplink": "https://hotpang-click.produckyou.workers.dev/r/coke60",
            },
            {
                "clean_title": "물레코비타 멸균우유 1L 12팩",
                "short_title": "물레코비타 멸균우유",
                "source": "ppomppu",
                "orig_price": 26800,
                "sale_price": 15660,
                "discount_rate": 41,
                "unit_info": "1L당 1,305원",
                "shipping_label": "로켓 무료배송",
                "deeplink": "https://hotpang-click.produckyou.workers.dev/r/milk12",
            },
            {
                "clean_title": "우리에코 세탁시트 100매",
                "short_title": "우리에코 세탁시트",
                "source": "ppomppu",
                "orig_price": 0,
                "sale_price": 4900,
                "discount_rate": 0,
                "unit_info": "1매당 49원",
                "shipping_label": "무료배송",
                "deeplink": "https://hotpang-click.produckyou.workers.dev/r/sheet1",
            },
            {
                "clean_title": "생수 500ml 20병",
                "short_title": "생수 500ml 20병",
                "source": "ruliweb",
                "orig_price": 10000,
                "sale_price": 7500,
                "discount_rate": 25,
                "comparison_label": "3주 평균",
                "unit_info": "1L당 750원",
                "shipping_label": "무료배송",
                "deeplink": "https://hotpang-click.produckyou.workers.dev/r/water20",
            },
        ]
        cap4, kb4 = flyer_renderer.format_flyer_caption_and_buttons(batch4, include_bot_footer=True)
        first_line = cap4.splitlines()[0]
        self.assertEqual(cap4.splitlines()[1], flyer_renderer.TOP_DISCLOSURE_HTML)
        self.assertIn("생수 500ml 20병", first_line)
        self.assertNotIn("41%↓", first_line)
        self.assertIn("캔당 417원", cap4)
        self.assertIn("1매당 49원", cap4)
        self.assertEqual(len(kb4), 5)  # 상품 4개와 맞춤 알림 버튼 한 줄
        self.assertIn("캔당 417원", kb4[0][0]["text"])
        self.assertIn("1매당 49원", kb4[2][0]["text"])
        all_btn_texts = [b["text"] for row in kb4 for b in row]
        self.assertFalse(any("더 싸지면 알림" in t for t in all_btn_texts))
        self.assertFalse(any("키워드 알림" in t for t in all_btn_texts))
        self.assertFalse(any("단가 비교" in t for t in all_btn_texts))

        # 3) 1만 원 이하 + 35%↑ 무배 초저가 미끼 상품 단독 즉시 송출 + 유배/1만원초과 제외
        self.assertTrue(flyer_renderer.is_low_price_solo_bait({
            "source": "ppomppu", "orig_price": 14800, "sale_price": 4660,
            "discount_rate": 68, "shipping_fee": 0, "shipping_type": "free",
        }))
        self.assertTrue(flyer_renderer.is_low_price_solo_bait({
            "source": "arca", "orig_price": 15000, "sale_price": 9000,
            "discount_rate": 40, "shipping_fee": 0, "shipping_type": "free",
        }))
        self.assertFalse(flyer_renderer.is_low_price_solo_bait({
            "source": "arca", "orig_price": 15000, "sale_price": 9000,
            "discount_rate": 40, "shipping_fee": 3000, "shipping_type": "paid",
        }))
        self.assertFalse(flyer_renderer.is_low_price_solo_bait({
            "source": "arca", "orig_price": 20000, "sale_price": 12000,
            "discount_rate": 40, "shipping_fee": 0, "shipping_type": "free",
        }))

        white_img = Image.new("RGB", (200, 200), (255, 255, 255))
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db = PriceHistoryDB(str(tmp / "ctr.db"))

            solo_sent = []
            with patch.object(push_deals, "SEEN_FILE", str(tmp / "seen.json")), \
                 patch.object(push_deals, "QUOTA_FILE", str(tmp / "quota.json")), \
                 patch.object(push_deals, "QUEUE_FILE", str(tmp / "queue.json")), \
                 patch.object(push_deals, "OCR_CACHE_FILE", str(tmp / "ocr.json")), \
                 patch.object(push_deals, "PRICE_DB_FILE", str(tmp / "ctr.db")), \
                 patch.object(push_deals, "LOCK_FILE_PATH", str(tmp / "lock")), \
                 patch.dict(push_deals._PRICE_DB_CACHE, {os.path.abspath(str(tmp / "ctr.db")): db}, clear=True), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_post_quota"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "is_quiet_hours", return_value=False), \
                 patch.object(flyer_renderer, "resolve_clean_product_image", return_value=white_img), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/solo40"), \
                 patch.object(push_deals, "register_tracked_link", side_effect=lambda u, **_k: "https://hotpang-click.produckyou.workers.dev/r/solo40"), \
                 patch.object(push_deals, "send_telegram_photo_bytes", side_effect=lambda _c, _p, cap, kb: solo_sent.append((cap, kb)) or True), \
                 patch.object(push_deals.time, "sleep"):
                self.assertFalse(push_deals.ENABLE_LOW_PRICE_SOLO_BAIT)
                q_solo = []
                ok_solo = push_deals.process_deal(
                    {"id": "arca_solo_40", "title": "스낵 초코파이 30봉 9,000원", "link": "https://arca.live/b/hotdeal/1", "votes": 2, "downvotes": 0, "comments": 2, "hits": 0},
                    lambda _u: {
                        "coupang_url": "https://www.coupang.com/vp/products/88001",
                        "body_text": "정가 15,000원 -> 특가 9,000원 무료배송",
                        "extracted_title": "스낵 초코파이 30봉",
                        "extracted_shipping": "무료배송",
                    },
                    "arca",
                    set(),
                    flyer_queue=q_solo,
                    ocr_cache={},
                )
                self.assertTrue(ok_solo)
                self.assertEqual(len(q_solo), 1)
                self.assertEqual(len(solo_sent), 0)

                with patch.object(push_deals, "ENABLE_LOW_PRICE_SOLO_BAIT", True):
                    q_solo_on = []
                    ok_solo_on = push_deals.process_deal(
                        {"id": "arca_solo_40_on", "title": "스낵 초코파이 30봉 9,000원", "link": "https://arca.live/b/hotdeal/2", "votes": 2, "downvotes": 0, "comments": 2, "hits": 0},
                        lambda _u: {
                            "coupang_url": "https://www.coupang.com/vp/products/88002",
                            "body_text": "정가 15,000원 -> 특가 9,000원 무료배송",
                            "extracted_title": "스낵 초코파이 30봉",
                            "extracted_shipping": "무료배송",
                        },
                        "arca",
                        set(),
                        flyer_queue=q_solo_on,
                        ocr_cache={},
                    )
                self.assertTrue(ok_solo_on)
                self.assertEqual(len(q_solo_on), 0)
                self.assertEqual(len(solo_sent), 1)
                self.assertIn("정가대비 40%↓", solo_sent[0][0])
                self.assertNotIn("🪙 <b>[초저가 40%↓]", solo_sent[0][0])

    def test_night_silent_channel_push_and_guide_share_button(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import MagicMock, patch
        import pin_channel_guide

        kst = timezone(timedelta(hours=9))
        night_dt = datetime(2026, 11, 29, 2, 30, tzinfo=kst)
        day_dt = datetime(2026, 11, 29, 14, 0, tzinfo=kst)

        self.assertTrue(push_deals._is_silent_channel_hours(night_dt))
        self.assertFalse(push_deals._is_silent_channel_hours(day_dt))

        post_calls = []
        ok_resp = MagicMock()
        ok_resp.json.return_value = {"ok": True, "result": {"message_id": 123}}
        with patch.object(push_deals.requests, "post", side_effect=lambda u, **kw: post_calls.append((u, kw)) or ok_resp), \
             patch.object(push_deals, "CHANNEL_ID", "@HOTpang911"), \
             patch.object(push_deals, "_is_silent_channel_hours", return_value=True):
            self.assertTrue(push_deals.send_telegram_photo_bytes("@HOTpang911", b"png", "<b>night</b>"))
            self.assertTrue(push_deals.send_telegram_photo_bytes("10001", b"png", "<b>admin</b>"))

        self.assertEqual(post_calls[0][1]["data"].get("disable_notification"), "true")
        self.assertNotIn("disable_notification", post_calls[1][1]["data"])

        post_calls.clear()
        with patch.object(push_deals.requests, "post", side_effect=lambda u, **kw: post_calls.append((u, kw)) or ok_resp), \
             patch.object(push_deals, "CHANNEL_ID", "@HOTpang911"), \
             patch.object(push_deals, "_is_silent_channel_hours", return_value=False):
            self.assertTrue(push_deals.send_telegram_photo_bytes("@HOTpang911", b"png", "<b>day</b>"))
        self.assertNotIn("disable_notification", post_calls[0][1]["data"])

        g_text, g_btns = pin_channel_guide.build_guide_payload()
        self.assertIn("오늘의 핫딜 안내", g_text)
        from flyer_renderer import format_flyer_caption_and_buttons
        sample_caption, buttons = format_flyer_caption_and_buttons([{
            "clean_title": "드립백 커피 30개", "sale_price": 15600,
            "deeplink": "https://example.com/deal",
        }], include_bot_footer=True)
        self.assertNotIn("?start=categories", sample_caption)
        self.assertEqual(buttons[0][0]["url"], "https://example.com/deal")
        alert = [{"text": "🔔 원하는 품목만 알림 받기", "url": "https://t.me/coupang_deal_hub_bot?start=categories"}]
        self.assertEqual(buttons[-1], alert)
        self.assertNotIn("키워드 알림", g_text)
        self.assertEqual(g_btns, [alert, [{"text": "🔗 채널 링크 복사", "copy_text": {"text": "https://t.me/HOTpang911"}}]])
        self.assertFalse(any("workers.dev" in str(b) for row in g_btns for b in row))

    def test_direct_drop_median_only_never_labeled_lowest_and_test_isolation(self):
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        import click_tracker
        import flyer_renderer
        from price_history import PriceHistoryDB

        self.assertFalse(click_tracker.is_click_tracker_enabled())

        kst = timezone(timedelta(hours=9))
        now_dt = datetime(2026, 11, 29, 10, 0, tzinfo=kst)

        with tempfile.TemporaryDirectory() as tmpdir:
            db = PriceHistoryDB(str(Path(tmpdir) / "median_test.db"))
            opt_key = "pid:900111:vid:111"
            # Past 10 distinct days: min=13,000, median=20,000
            prior_prices = [13000, 19000, 20000, 20000, 20000, 20000, 20000, 20000, 21000, 22000]
            for idx, p in enumerate(prior_prices, start=1):
                db.record_observation(
                    opt_key,
                    "900111",
                    p,
                    p,
                    shipping_type="wow_free",
                    category="food",
                    source="catbest_shadow",
                    now=now_dt - timedelta(days=idx),
                )

            # Case 1: current=15,000 (25% below median 20,000, NOT below historical min 13,000) -> NO "최저가"
            drop_mid = push_deals._evaluate_direct_price_drop(
                db, opt_key, "wow_free", 15000, "food", now_dt=now_dt
            )
            self.assertIsNotNone(drop_mid)
            self.assertEqual(drop_mid["tier"], "verified_5d")
            self.assertFalse(drop_mid["is_new_low"])
            self.assertNotIn("최저가", drop_mid["label"])
            self.assertIn("중앙값 20,000원보다 25% 저렴", drop_mid["label"])

            fq_mid = []
            enq_mid = push_deals._enqueue_verified_direct_drop(
                {
                    "product_id": "900111",
                    "option_key": opt_key,
                    "clean_title": "테스트 생수 2L 24병", "is_rocket": True,
                    "sale_price": 15000,
                    "shipping_label": "무료배송",
                    "deeplink": "https://link.coupang.com/re/AFFSDP?pageKey=900111",
                },
                drop_mid,
                set(),
                fq_mid,
                now_dt=now_dt,
            )
            self.assertTrue(enq_mid)
            self.assertFalse(fq_mid[0]["is_30d_low"])
            self.assertNotIn("최저가", fq_mid[0]["evidence_badge"])
            self.assertNotIn("최저가", fq_mid[0]["observed_low_label"])
            cap_mid, _ = flyer_renderer.format_flyer_caption_and_buttons(fq_mid, include_bot_footer=True)
            self.assertNotIn("최저가", cap_mid)
            self.assertIn("중앙값 20,000원보다 25% 저렴", cap_mid)

            # Case 2: current=12,000 (< historical min 13,000) -> YES "최저가"
            drop_low = push_deals._evaluate_direct_price_drop(
                db, opt_key, "wow_free", 12000, "food", now_dt=now_dt
            )
            self.assertIsNotNone(drop_low)
            self.assertTrue(drop_low["is_new_low"])
            self.assertIn("최저가", drop_low["label"])

            fq_low = []
            enq_low = push_deals._enqueue_verified_direct_drop(
                {
                    "product_id": "900112",
                    "option_key": opt_key,
                    "clean_title": "테스트 생수 2L 24병", "is_rocket": True,
                    "sale_price": 12000,
                    "shipping_label": "무료배송",
                    "deeplink": "https://link.coupang.com/re/AFFSDP?pageKey=900112",
                },
                drop_low,
                set(),
                fq_low,
                now_dt=now_dt,
            )
            self.assertTrue(enq_low)
            # 후보의 저가 신호만으로 자체 관측 최저가를 공표하지 않는다.
            self.assertFalse(fq_low[0]["is_30d_low"])
            self.assertNotIn("최저가", fq_low[0]["observed_low_label"])
            cap_low, _ = flyer_renderer.format_flyer_caption_and_buttons(fq_low, include_bot_footer=True)
            self.assertNotIn("관측 최저가", cap_low)

    def test_3day_direct_verify_and_local_kr_seen_hydration(self):
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from price_history import PriceHistoryDB

        kst = timezone(timedelta(hours=9))
        now_dt = datetime(2026, 11, 29, 10, 0, tzinfo=kst)

        with tempfile.TemporaryDirectory() as tmpdir:
            db = PriceHistoryDB(str(Path(tmpdir) / "d3.db"))
            opt_2d = "pid:800111:vid:111"
            for d_ago in (1, 2):
                db.record_observation(opt_2d, "800111", 20000, 20000, shipping_type="wow_free", category="food", now=now_dt - timedelta(days=d_ago))
            res_2d = push_deals._evaluate_direct_price_drop(db, opt_2d, "wow_free", 14000, "food", now_dt=now_dt)
            self.assertIsNotNone(res_2d)
            self.assertEqual(res_2d["tier"], "early_drop")

            opt_3d = "pid:800222:vid:222"
            for d_ago in (1, 2, 3):
                db.record_observation(opt_3d, "800222", 20000, 20000, shipping_type="wow_free", category="food", now=now_dt - timedelta(days=d_ago))
            res_3d = push_deals._evaluate_direct_price_drop(db, opt_3d, "wow_free", 14000, "food", now_dt=now_dt)
            self.assertIsNotNone(res_3d)
            self.assertEqual(res_3d["tier"], "verified_5d")
            self.assertEqual(res_3d["distinct_days"], 3)

    def test_only_posted_deals_removed_across_runners(self):
        import click_tracker
        from unittest.mock import MagicMock, Mock

        result = Mock()
        result.json.return_value = {"items": [{"deal_id": "arca_1", "product_id": "777888", "posted_day": "20261130"}]}
        with patch.object(click_tracker, "is_click_tracker_enabled", return_value=True), \
             patch.object(click_tracker.requests, "get", return_value=result) as get:
            ids, product_marks = click_tracker.fetch_published_deal_history()
        self.assertEqual(get.call_count, 1)
        self.assertTrue(get.call_args.args[0].endswith("/api/posts/published-deal-ids"))
        self.assertEqual(product_marks, {"cp_prod_777888_20261130"})
        queue = [{"deal_id": "arca_1", "product_id": "777888"}, {"deal_id": "arca_2", "product_id": "777888"}]
        with patch.object(push_deals, "save_flyer_queue") as save:
            push_deals._remove_published_from_queue(queue, ids)
            push_deals._remove_published_from_queue(queue, ids)
            save.assert_called_once_with(queue)
        self.assertEqual([item["deal_id"] for item in queue], ["arca_2"])


    def test_deal_discovery_and_comparison_label(self):
        import io
        from datetime import datetime, timedelta, timezone
        import requests
        from PIL import Image
        import deal_discovery
        import click_tracker
        import coupang_api
        import flyer_renderer

        kst = timezone(timedelta(hours=9))
        now = datetime(2026, 12, 1, 15, 0, tzinfo=kst)

        jirum_list_html = b"""
        <a data-product-id="41529037" href="/products/41529037">\xec\x8a\xa4\xed\x8c\xb8 \xed\x81\xb4\xeb\x9e\x98\xec\x8b\x9d \xc2\xb7 \xec\x96\xb4\xeb\xaf\xb8\xec\x83\x88 \xc2\xb7 1\xec\x8b\x9c\xea\xb0\x84\xec\xa0\x84</a>
        <a data-product-id="41529038" href="/products/41529038">\xec\xa2\x85\xeb\xa3\x8c \xc2\xb7 \xec\x96\xb4\xeb\xaf\xb8\xec\x83\x88 \xc2\xb7 \xed\x8c\x90\xeb\xa7\xa4\xec\xa2\x85\xeb\xa3\x8c</a>
        <a data-product-id="41529039" href="/products/41529039">\xea\xb8\xb0\xed\x83\x80 \xc2\xb7 \xec\x95\x8c\xec\x88\x98\xec\x97\x86\xec\x9d\x8c \xc2\xb7 1\xec\x8b\x9c\xea\xb0\x84\xec\xa0\x84</a>
        """
        jirum_rows = deal_discovery.list_candidates("jirum", lambda _u: jirum_list_html)
        self.assertEqual(len(jirum_rows), 1)
        self.assertEqual(jirum_rows[0]["id"], "jirum_41529037")
        self.assertEqual(jirum_rows[0]["origin"], "어미새")

        dealbago_list_html = b"""
        <a href="/coupang/9813894667">\xea\xb9\x80\xeb\xb0\xa5\xec\x84\xb8\xed\x8a\xb8 8,070\xec\x9b\x90 \xe2\x96\xbc</a>
        <a href="/coupang/9813894668">\xed\x8c\x90\xeb\xa7\xa4\xec\xa2\x85\xeb\xa3\x8c 5,000\xec\x9b\x90 \xe2\x96\xbc</a>
        """
        db_rows = deal_discovery.list_candidates("dealbago", lambda _u: dealbago_list_html)
        self.assertEqual(len(db_rows), 1)
        self.assertEqual(db_rows[0]["id"], "dealbago_9813894667_8070")

        cand_url = "https://jirum-alarm.com/products/41529037"
        cand_html = f"""
        <script type="application/ld+json">{{"@type":"Product","offers":{{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":8070,"seller":{{"name":"쿠팡"}}}}}}</script>
        <script type="application/ld+json">{{"@type":"ItemPage","isBasedOn":"https://eomisae.co.kr/os/1","datePublished":"2026-12-01T14:30:00+09:00"}}</script>
        <a href="https://link.coupang.com/re/AFFSDP?pageKey=9813894667&itemId=111222&vendorItemId=333444">구매하러 가기</a>
        """.encode("utf-8")

        def make_chart(price=8070, vid="333444", stamp="(12/1 기준)", avg="10,000원", minutes_ago=20):
            modified = (now - timedelta(minutes=minutes_ago)).isoformat()
            return f"""
            <html><body>
            <div>3주 평균</div>
            <script type="application/ld+json">{{
              "@type":"Product","sku":"9813894667-111222","name":"김밥세트 1개",
              "description":"{stamp} 가격",
              "image":["https://thumbnail6.coupangcdn.com/thumbnails/remote/492x492ex/image/sample.jpg"],
              "offers":{{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":{price}}},
              "additionalProperty":[{{"name":"관측 평균가","value":"{avg}"}},{{"name":"배송","value":"로켓배송"}}]
            }}</script>
            <a data-lc-vendor-item-id="{vid}">쿠팡에서 보기</a>
            <script>window.__LC_PRODUCT__ = {{"product_id":"9813894667","item_id":"111222","vendor_item_id":"{vid}",
                "price":{price},"out_of_stock":false,"modified_at":"{modified}"}};</script>
            </body></html>
            """.encode("utf-8")

        parsed = deal_discovery.parse_candidate(
            cand_url,
            lambda u: cand_html if "jirum-alarm.com" in u else make_chart(),
            push_deals.clean_coupang_url,
            now=now,
        )
        self.assertEqual(parsed["extracted_price"], 8070)
        self.assertEqual(parsed["comparison_price"], 10000)
        self.assertEqual(parsed["extracted_shipping"], "와우회원 무료배송")
        self.assertIn("vendorItemId=333444", parsed["coupang_url"])

        # Lowchart 404 -> permanent skip no_baseline_yet (no transient_error loop)
        resp_404 = requests.Response()
        resp_404.status_code = 404
        http_404 = requests.HTTPError("404 Not Found", response=resp_404)

        def fetch_chart_404(u):
            if "lowchart.com" in u:
                raise http_404
            return cand_html

        res_404 = deal_discovery.parse_candidate(cand_url, fetch_chart_404, push_deals.clean_coupang_url, now=now)
        self.assertEqual(res_404, {"skip_reason": "lowchart_missing"})

        def fetch_cand_404(_u):
            raise http_404

        res_cand_404 = deal_discovery.parse_candidate(cand_url, fetch_cand_404, push_deals.clean_coupang_url, now=now)
        self.assertEqual(res_cand_404, {"skip_reason": "unavailable_offer"})

        res_mismatch = deal_discovery.parse_candidate(
            cand_url,
            lambda u: cand_html if "jirum-alarm.com" in u else make_chart(price=9900),
            push_deals.clean_coupang_url,
            now=now,
        )
        self.assertEqual(res_mismatch, {"skip_reason": "confirmed_price_mismatch", "price_check": {
            "option": "9813894667-111222", "reported": 8070, "observed": 9900, "other_reasons": [],
        }})
        incomplete_chart = make_chart(price=9900, vid="999888", stamp="(11/28 기준)", avg="").replace(
            "로켓배송".encode(), "미확인".encode()
        )
        multiple = deal_discovery.parse_candidate(
            cand_url, lambda u: cand_html if u == cand_url else incomplete_chart,
            push_deals.clean_coupang_url, now=now,
        )
        self.assertEqual(multiple["skip_reason"], "unverified_option")
        missing_vendor = deal_discovery.parse_candidate(
            cand_url, lambda u: cand_html.replace(b"&vendorItemId=333444", b"") if u == cand_url else make_chart(price=9900),
            push_deals.clean_coupang_url, now=now,
        )
        self.assertEqual(missing_vendor, {"skip_reason": "source_vendor_missing"})

        res_stale = deal_discovery.parse_candidate(
            cand_url,
            lambda u: cand_html if "jirum-alarm.com" in u else make_chart(stamp="(11/28 기준)", minutes_ago=90),
            push_deals.clean_coupang_url,
            now=now,
        )
        self.assertEqual(res_stale, {"skip_reason": "stale_quote"})

        res_vid = deal_discovery.parse_candidate(
            cand_url,
            lambda u: cand_html if "jirum-alarm.com" in u else make_chart(vid="999888"),
            push_deals.clean_coupang_url,
            now=now,
        )
        self.assertEqual(res_vid, {"skip_reason": "unverified_option"})

        # evaluate_deal_quality comparison_label & observed_disc_rate preservation (5,000~9,999원은 25%+ & 2,000원+ 필요)
        eval_19 = push_deals.evaluate_deal_quality(
            {"votes": 0, "comments": 0, "comparison_price": 10000},
            "jirum",
            {"orig_price": 0, "final_price": 8070, "discount_rate": 0, "shipping_fee": 0, "shipping_label": "와우 무료배송", "shipping_type": "free"},
            "김밥세트 1개",
            "",
            option_key="pid:9813894667:vid:333444",
        )
        self.assertFalse(eval_19["passed"])
        self.assertEqual(eval_19["observed_disc_rate"], 19)

        eval_ok = push_deals.evaluate_deal_quality(
            {"votes": 0, "comments": 0, "comparison_price": 10000, "baseline_source": "lowchart", "observed_days": 21},
            "jirum",
            {"orig_price": 0, "final_price": 7200, "discount_rate": 0, "shipping_fee": 0, "shipping_label": "와우 무료배송", "shipping_type": "free"},
            "김밥세트 1개",
            "",
            option_key="pid:9813894667:vid:333444",
        )
        self.assertTrue(eval_ok["passed"])
        self.assertEqual(eval_ok["comparison_label"], "3주 평균")
        self.assertEqual(eval_ok["observed_disc_rate"], 28)

        eval_low = push_deals.evaluate_deal_quality(
            {"votes": 0, "comments": 0, "comparison_price": 9000},
            "dealbago",
            {"orig_price": 0, "final_price": 8200, "discount_rate": 0, "shipping_fee": 0, "shipping_label": "무료배송", "shipping_type": "free"},
            "김밥세트 1개",
            "",
            option_key="pid:9813894667:vid:333444",
        )
        self.assertFalse(eval_low["passed"])
        self.assertEqual(eval_low["observed_disc_rate"], 8)

        # flyer_renderer comparison_label + PNG card + source registries
        deal_item = {
            "clean_title": "일가집 김밥세트 525g",
            "orig_price": 10000,
            "sale_price": 8070,
            "discount_rate": 19,
            "comparison_label": "3주 평균",
            "observed_days": 21,
            "evidence_badge": "3주 평균 대비 19%↓",
            "evidence_note": "로우차트 동일 옵션 3주 평균 10,000원",
            "shipping_label": "와우 무료배송",
            "deeplink": "https://hotpang-click.produckyou.workers.dev/r/test",
            "img_url": "",
            "source": "dealbago",
        }
        cap, _kb = flyer_renderer.format_flyer_caption_and_buttons([deal_item], include_bot_footer=True)
        self.assertIn("3주 평균 <s>10,000원</s> → ", cap)
        white_img = Image.new("RGB", (240, 240), (245, 245, 245))
        with patch.object(flyer_renderer, "resolve_clean_product_image", return_value=white_img):
            png_bytes = flyer_renderer.render_hotdeal_flyer([deal_item])
        self.assertTrue(png_bytes.startswith(b"\x89PNG"))

        self.assertEqual(coupang_api.classify_sub_id("tgjirum"), ("telegram", "지름알림"))
        self.assertEqual(coupang_api.classify_sub_id("tgdealbagonp"), ("telegram", "딜바고"))
        self.assertEqual(click_tracker._source_kr("jirum"), "지름알림")
        self.assertEqual(click_tracker._source_kr("dealbago"), "딜바고")
        self.assertEqual(flyer_renderer.format_source_label("jirum"), "지름알림")

    def test_discovery_edge_cases_grid_prefix_and_funnel_labels(self):
        from datetime import datetime, timedelta, timezone
        from PIL import Image
        import deal_discovery
        import click_tracker
        import flyer_renderer

        kst = timezone(timedelta(hours=9))
        midnight_now = datetime(2026, 12, 2, 0, 15, tzinfo=kst)

        lp_html = """
        <script type="application/ld+json">{"@type":"Product","offers":{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":8070,"seller":{"name":"쿠팡"}}}</script>
        <script type="application/ld+json">{"@type":"ItemPage","isBasedOn":"https://eomisae.co.kr/os/1","datePublished":"2026-12-02T00:16:30+09:00"}</script>
        <a href="https://click.linkprice.com/click.php?m=coupang&tu=https%3A%2F%2Fwww.coupang.com%2Fvp%2Fproducts%2F9813894667%3FitemId%3D111222%26vendorItemId%3D333444">구매하러 가기</a>
        """.encode("utf-8")

        chart_midnight = """
        <html><body>
        <div>3주 평균</div>
        <script type="application/ld+json">{
          "@type":"Product","sku":"9813894667-111222","name":"김밥세트 1개",
          "description":"(12/1 기준) 가격",
          "image":"https://thumbnail6.coupangcdn.com/thumbnails/remote/492x492ex/image/single.jpg",
          "offers":{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":8070},
          "additionalProperty":[{"name":"관측 평균가","value":"10,000원"},{"name":"배송","value":"로켓배송"}]
        }</script>
        <a data-lc-vendor-item-id="333444">쿠팡에서 보기</a>
        <script>window.__LC_PRODUCT__ = {"product_id":"9813894667","item_id":"111222","vendor_item_id":"333444",
            "price":8070,"out_of_stock":false,"modified_at":"2026-12-01T23:45:00+09:00"};</script>
        </body></html>
        """.encode("utf-8")

        res_lp = deal_discovery.parse_candidate(
            "https://jirum-alarm.com/products/41529037",
            lambda u: lp_html if "jirum-alarm.com" in u else chart_midnight,
            push_deals.clean_coupang_url,
            now=midnight_now,
        )
        self.assertEqual(res_lp["extracted_price"], 8070)
        self.assertTrue(res_lp["img_url"].endswith("/single.jpg"))

        shortlink_html = """
        <script type="application/ld+json">{"@type":"Product","offers":{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":8070,"seller":{"name":"쿠팡"}}}</script>
        <script type="application/ld+json">{"@type":"ItemPage","isBasedOn":"https://eomisae.co.kr/os/1","datePublished":"2026-12-02T00:10:00+09:00"}</script>
        <a href="https://link.coupang.com/a/abc123">구매하러 가기</a>
        """.encode("utf-8")
        res_sl = deal_discovery.parse_candidate(
            "https://jirum-alarm.com/products/41529037",
            lambda _u: shortlink_html,
            lambda u: (u, ""),
            now=midnight_now,
        )
        self.assertTrue(res_sl.get("transient_error"))
        self.assertEqual(res_sl.get("error_reason"), "shortlink_resolve_failed")

        # Queue dedup by product_marks across runners
        queue = [
            {"deal_id": "arca_new_999", "product_id": "7566747125"},
            {"deal_id": "arca_other", "product_id": "9999999999"},
        ]
        with patch.object(push_deals, "save_flyer_queue"):
            push_deals._remove_published_from_queue(queue, set(), {"cp_prod_7566747125_20261201"})
        self.assertEqual([item["product_id"] for item in queue], ["9999999999"])

        # Grid card orig_prefix spy for 2-item and 4-item flyers
        deal_item = {
            "clean_title": "일가집 김밥세트 525g",
            "orig_price": 10000,
            "sale_price": 8070,
            "discount_rate": 19,
            "comparison_label": "3주 평균",
            "observed_days": 21,
            "evidence_note": "로우차트 동일 옵션 3주 평균 10,000원",
            "shipping_label": "와우 무료배송",
            "deeplink": "https://hotpang-click.produckyou.workers.dev/r/test",
            "img_url": "",
            "source": "dealbago",
        }
        seen_prefixes = []
        orig_draw_price_box = flyer_renderer._draw_price_box

        def spy_price_box(*args, **kwargs):
            seen_prefixes.append(kwargs.get("orig_prefix", ""))
            return orig_draw_price_box(*args, **kwargs)

        white_img = Image.new("RGB", (240, 240), (245, 245, 245))
        with patch.object(flyer_renderer, "resolve_clean_product_image", return_value=white_img), \
             patch.object(flyer_renderer, "_draw_price_box", side_effect=spy_price_box):
            flyer_renderer.render_hotdeal_flyer([dict(deal_item), dict(deal_item)])
            flyer_renderer.render_hotdeal_flyer([dict(deal_item), dict(deal_item), dict(deal_item), dict(deal_item)])
        self.assertEqual(seen_prefixes, ["3주 평균 "] * 6)

        funnel_txt = click_tracker.format_source_funnel_block({
            "runs": 2,
            "sources": {
                "fmkorea": {"found": 0, "new": 0, "price_ok": 0, "passed": 0, "blocked": 1, "reasons": {"list_http_430": 1}},
                "jirum": {"found": 5, "new": 5, "price_ok": 0, "passed": 0, "blocked": 0, "reasons": {"no_link": 3}},
            },
        })
        self.assertIn("목록HTTP430(1)", funnel_txt)
        self.assertIn("링크없음(3)", funnel_txt)

    def test_discovery_closure_detection_and_lowchart_batching(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        def _make_ld_html(price, availability="https://schema.org/InStock", title_tag="테스트", sku="1-2"):
            return (
                f"<html><head><title>{title_tag}</title>"
                f'<script type="application/ld+json">{{"@type":"Product","sku":"{sku}","offers":'
                f'{{"price":"{price}","priceCurrency":"KRW","availability":"{availability}"}}}}</script>'
                "</head><body></body></html>"
            )

        # 가격 상승만으로 종료하지 않고, 재고 근거의 옵션을 대조한다.
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=_make_ld_html(19900))):
            self.assertFalse(push_deals._is_source_post_closed("lowchart", "https://www.lowchart.com/1-2"))
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(
            status_code=200, text=_make_ld_html(12490, availability="https://schema.org/OutOfStock", sku="1-3"),
        )):
            self.assertFalse(push_deals._is_source_post_closed("lowchart", "https://www.lowchart.com/1-2"))

        with patch.object(
            push_deals.requests,
            "get",
            return_value=SimpleNamespace(status_code=200, text=_make_ld_html(12490, availability="https://schema.org/OutOfStock")),
        ):
            self.assertTrue(push_deals._is_source_post_closed("lowchart", "https://www.lowchart.com/1-2"))
            self.assertFalse(push_deals._is_source_post_closed("lowchart", "https://www.lowchart.com/1-2", "pid:1:vid:3"))

        with patch.object(
            push_deals.requests,
            "get",
            return_value=SimpleNamespace(status_code=200, text=_make_ld_html(5000, title_tag="[판매종료] 딸기")),
        ):
            self.assertTrue(push_deals._is_source_post_closed("jirum", "https://jirum-alarm.com/products/1"))

        with patch.object(
            push_deals.requests,
            "get",
            return_value=SimpleNamespace(
                status_code=200,
                text=(
                    '<html><head><title>딸기</title>'
                    '<script type="application/ld+json">{"@type":"Product","offers":'
                    '{"price":"5000","priceCurrency":"KRW","availability":"http://schema.org/InStock"}}</script>'
                    '</head><body><h1>딸기</h1><span class="badge">판매종료</span></body></html>'
                ),
            ),
        ):
            self.assertTrue(push_deals._is_source_post_closed("dealbago", "https://dealbago.com/coupang/1"))

        with patch.object(
            push_deals.requests,
            "get",
            return_value=SimpleNamespace(status_code=200, text=_make_ld_html(12490, availability="http://schema.org/OutOfStock")),
        ):
            self.assertTrue(push_deals._is_source_post_closed("lowchart", "https://www.lowchart.com/1-2"))

        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(
            status_code=200, text=_make_ld_html("", availability=""),
        )):
            self.assertFalse(push_deals._is_source_post_closed("lowchart", "https://www.lowchart.com/1-2"))

        # 2) 검증 전 단독 속보와 별개로 일반 전단은 수집 회차가 끝날 때 한 건이어도 처리
        for auto_src in ("lowchart", "dealbago"):
            q_auto = [
                {
                    "source": auto_src,
                    "orig_price": 40000,
                    "sale_price": 8000,
                    "discount_rate": 80,
                    "shipping_fee": 0,
                    "shipping_type": "free",
                    "queued_at": 1000,
                }
            ]
            with patch.object(push_deals, "ENABLE_SCHEDULED_FLYER_SLOTS", False):
                should_flush, reason = push_deals.should_flush_partial_queue(q_auto, now_ts=1000 + 20 * 60)
            self.assertTrue(should_flush)
            self.assertEqual(reason, "collection_run")

    def test_anti_price_manipulation_filters(self):
        import json as _json
        import tempfile
        from datetime import datetime
        from pathlib import Path
        import deal_discovery as discovery
        from price_history import PriceHistoryDB

        now = datetime(2026, 12, 4, 15, tzinfo=discovery.KST)

        def make_chart(cur, lo, avg, hi, rev=None, rat=None, is_atl=False):
            props = [
                {"name": "관측 평균가", "value": f"{avg:,}원"},
                {"name": "관측 최저가", "value": f"{lo:,}원"},
                {"name": "관측 최고가", "value": f"{hi:,}원"},
                {"name": "배송", "value": "로켓배송"},
            ]
            if is_atl:
                props.append({"name": "역대최저가", "value": "true"})
            prod = {
                "@type": "Product",
                "sku": "100-200",
                "name": "테스트 상품",
                "offers": {"priceCurrency": "KRW", "availability": "https://schema.org/InStock", "price": cur},
                "description": "(12/4 기준)",
                "additionalProperty": props,
            }
            if rev is not None or rat is not None:
                prod["aggregateRating"] = {"@type": "AggregateRating", "reviewCount": rev or 0, "ratingValue": rat or 0}
            return (
                f'<script type="application/ld+json">{_json.dumps(prod, ensure_ascii=False)}</script>'
                '3주 평균<a data-lc-vendor-item-id="300">쿠팡에서 보기</a>'
            )

        # 1) 10배 판매자 가격 뻥튀기 (#658 보비트섹 패턴) -> 차단
        res_spike = discovery._chart_detail(
            "100", "200", "300", 54990,
            lambda _u: make_chart(54990, 44900, 526332, 549900, rev=120, rat=4.6),
            now, strict_automated=True,
        )
        self.assertEqual(res_spike["skip_reason"], "price_manipulation_spike")

        # 2) 역대 최저가 대비 3% 초과 상승가 -> 차단
        res_above_lo = discovery._chart_detail(
            "100", "200", "300", 45900,
            lambda _u: make_chart(45900, 41310, 80000, 90000, rev=120, rat=4.6),
            now, strict_automated=True,
        )
        self.assertEqual(res_above_lo["skip_reason"], "above_observed_low")

        # 3) 70% 이상 과장 할인 (최고가 누락 시에도 2차 백스톱 차단) -> 차단
        res_ext = discovery._chart_detail(
            "100", "200", "300", 10000,
            lambda _u: make_chart(10000, 10000, 35000, 0, rev=200, rat=4.8, is_atl=True),
            now, strict_automated=True,
        )
        self.assertEqual(res_ext["skip_reason"], "price_manipulation_spike")

        for cur, lo, avg, hi, atl, expected in (
            (10500, 10000, 30000, 0, True, "price_manipulation_spike"),
            (13000, 10000, 16000, 20000, True, "above_observed_low"),
            (10301, 10000, 16000, 20000, False, "above_observed_low"),
            (10300, 10000, 16000, 20000, False, None),
        ):
            with self.subTest(cur=cur):
                detail = discovery._chart_detail(
                    "100", "200", "300", cur,
                    lambda _: make_chart(cur, lo, avg, hi, rev="1,050", rat=4.5, is_atl=atl),
                    now, strict_automated=True,
                )
                self.assertEqual(detail.get("skip_reason"), expected)

        # 딜바고 쿠팡 탭은 자동 가격추적 목록이다. 게시판 제보의 완화 기준이 적용되면 안 된다.
        listing = ('<script type="application/ld+json">{"@type":"Product","offers":'
                   '{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":10000}}</script>'
                   '<a href="https://www.coupang.com/vp/products/100?itemId=200&amp;vendorItemId=300">쿠팡에서 구매하기</a>')
        selected_product = '<script>window.__LC_PRODUCT__ = ' + _json.dumps({
            "_id": "100-200", "product_id": "100", "item_id": "200", "vendor_item_id": "300",
            "price": 10000, "out_of_stock": False, "modified_at": now.isoformat(),
        }) + ';</script>'
        result = discovery.parse_candidate(
            discovery.DEALBAGO + "/coupang/100",
            lambda url: listing if url.startswith(discovery.DEALBAGO) else make_chart(10000, 10000, 16000, 20000, rev=2, rat=5) + selected_product,
            push_deals.clean_coupang_url, now,
        )
        self.assertEqual(result.get("skip_reason"), "low_review_trust")

        # 4) 리뷰수/평점 부족 낚시용 신규 SKU -> 차단
        res_low_rev = discovery._chart_detail(
            "100", "200", "300", 12490,
            lambda _u: make_chart(12490, 12490, 24000, 26000, rev=7, rat=4.5, is_atl=True),
            now, strict_automated=True,
        )
        self.assertEqual(res_low_rev["skip_reason"], "low_review_trust")

        res_low_rat = discovery._chart_detail(
            "100", "200", "300", 12490,
            lambda _u: make_chart(12490, 12490, 24000, 26000, rev=100, rat=3.9, is_atl=True),
            now, strict_automated=True,
        )
        self.assertEqual(res_low_rat["skip_reason"], "low_review_trust")

        # 5) 정상 리뷰(257개, 5.0)·역대 최저가·과장 없는 상품 (#640 도블 패턴) -> 통과
        res_good = discovery._chart_detail(
            "100", "200", "300", 6600,
            lambda _u: make_chart(6600, 6600, 14561, 17060, rev=257, rat=5.0),
            now, strict_automated=True,
        )
        self.assertEqual(res_good["extracted_price"], 6600)
        self.assertEqual(res_good["comparison_price"], 14561)

        # 6) 사람 큐레이션(strict_automated=False)은 리뷰 없어도 정상가 통과, 10배 스파이크는 차단
        res_human_ok = discovery._chart_detail(
            "100", "200", "300", 8070,
            lambda _u: make_chart(8070, 8000, 11200, 12500),
            now, strict_automated=False,
        )
        self.assertEqual(res_human_ok["extracted_price"], 8070)
        res_human_spike = discovery._chart_detail(
            "100", "200", "300", 54990,
            lambda _u: make_chart(54990, 44900, 526332, 549900),
            now, strict_automated=False,
        )
        self.assertEqual(res_human_spike["skip_reason"], "price_manipulation_spike")

        # 7) 자체 PriceHistoryDB 3일+ 관측 중앙값이 lowchart 평균보다 낮으면 상한 캡
        with tempfile.TemporaryDirectory() as td:
            from datetime import timedelta as _td
            db = PriceHistoryDB(str(Path(td) / "ph.db"))
            now_kst = datetime.now(push_deals.KST)
            for d_ago in (1, 2, 3):
                db.record_observation(
                    "pid:999:vid:888", "999", 15000, 15000,
                    shipping_type="free", source="lowchart",
                    now=now_kst - _td(days=d_ago),
                )
            ev = push_deals.evaluate_deal_quality(
                {"title": "코멧 테스트 상품", "comparison_price": 50000},
                "lowchart",
                {"orig_price": 0, "final_price": 13500, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
                "코멧 테스트 상품", "",
                price_db=db,
                option_key="pid:999:vid:888",
            )
            self.assertFalse(ev["passed"])
            self.assertEqual(ev["baseline_price"], 15000)
            self.assertEqual(ev["observed_disc_rate"], 10)
            verified = push_deals.evaluate_deal_quality(
                {"comparison_price": 50000}, "lowchart",
                {"orig_price": 0, "final_price": 9000, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
                "코멧 테스트 상품", "", price_db=db, option_key="pid:999:vid:888",
            )
            self.assertTrue(verified["passed"])
            self.assertEqual(verified["baseline_price"], 15000)
            self.assertEqual(verified["comparison_label"], "")

    def test_price_manipulation_full_pipeline_hardening(self):
        import json as _json
        import tempfile
        from datetime import datetime, timedelta
        from pathlib import Path
        import deal_discovery as discovery
        import flyer_renderer
        from price_history import PriceHistoryDB

        now = datetime(2026, 12, 4, 15, tzinfo=discovery.KST)

        def make_chart(cur, lo, avg, hi, rev=200, rat=4.6):
            props = [
                {"name": "관측 평균가", "value": f"{avg:,}원"},
                {"name": "배송", "value": "로켓배송"},
            ]
            if lo is not None:
                props.append({"name": "관측 최저가", "value": f"{lo:,}원" if isinstance(lo, int) else str(lo)})
            if hi is not None:
                props.append({"name": "관측 최고가", "value": f"{hi:,}원" if isinstance(hi, int) else str(hi)})
            prod = {
                "@type": "Product",
                "sku": "100-200",
                "name": "테스트 상품",
                "offers": {"priceCurrency": "KRW", "availability": "https://schema.org/InStock", "price": cur},
                "description": "(12/4 기준)",
                "additionalProperty": props,
                "aggregateRating": {"@type": "AggregateRating", "reviewCount": rev, "ratingValue": rat},
            }
            return (
                f'<script type="application/ld+json">{_json.dumps(prod, ensure_ascii=False)}</script>'
                '3주 평균<a data-lc-vendor-item-id="300">쿠팡에서 보기</a>'
            )

        # 1) _parse_won_prop 말폼 방지 & 1,000원 미만 조기 차단
        self.assertEqual(discovery._parse_won_prop(",원"), 0)
        self.assertEqual(discovery._parse_won_prop("1,23원"), 0)
        self.assertEqual(discovery._parse_won_prop("12,345원"), 12345)
        self.assertEqual(
            discovery._chart_detail("100", "200", "300", 500, lambda _u: "", now, strict_automated=True),
            {"skip_reason": "unavailable_offer"},
        )

        # 2) strict_automated=True에서 최고가 누락·통계 모순·최저가 누락 가격불일치 사유 정확성
        res_no_max = discovery._chart_detail(
            "100", "200", "300", 10000,
            lambda _u: make_chart(10000, 10000, 20000, 0),
            now, strict_automated=True,
        )
        self.assertEqual(res_no_max["skip_reason"], "no_baseline_yet")

        res_inconsistent = discovery._chart_detail(
            "100", "200", "300", 10000,
            lambda _u: make_chart(10000, 20000, 15000, 25000),
            now, strict_automated=True,
        )
        self.assertEqual(res_inconsistent["skip_reason"], "no_baseline_yet")

        res_inconsistent2 = discovery._chart_detail(
            "100", "200", "300", 10000,
            lambda _u: make_chart(10000, 10000, 15000, 12000),
            now, strict_automated=True,
        )
        self.assertEqual(res_inconsistent2["skip_reason"], "no_baseline_yet")

        res_no_min_mismatch = discovery._chart_detail(
            "100", "200", "300", 10000,
            lambda _u: make_chart(12000, 0, 20000, 25000),
            now, strict_automated=True,
        )
        self.assertEqual(res_no_min_mismatch["skip_reason"], "unconfirmed_price")
        self.assertEqual(res_no_min_mismatch["price_check"]["other_reasons"], ["no_baseline_yet"])

        # 3) strict_automated=False(지름알림) 최고가 누락 우회 차단 및 정수 허용치
        for cur, lo, avg, hi, expected in (
            (10500, 10000, 32000, 0, "price_manipulation_spike"),
            (15000, 10000, 26000, 0, "above_observed_low"),
            (11001, 10000, 26000, 0, "above_observed_low"),
            (11000, 10000, 26000, 0, None),
            (11500, 10000, 15000, 18000, None),
        ):
            with self.subTest(strict=False, cur=cur, avg=avg, hi=hi):
                detail = discovery._chart_detail(
                    "100", "200", "300", cur,
                    lambda _u: make_chart(cur, lo, avg, hi),
                    now, strict_automated=False,
                )
                self.assertEqual(detail.get("skip_reason"), expected)

        # 4) DB 교차검증: free<->wow_free 공유 중앙값 상한, Track A 정가 뻥튀기, Track B1 스파이크, direct_tracker
        with tempfile.TemporaryDirectory() as td:
            db = PriceHistoryDB(str(Path(td) / "hardening.db"))
            now_kst = datetime.now(push_deals.KST)

            # (a) free로 3일 관측(15,000원) -> wow_free(와우 무료배송) lowchart 50,000원 평균 상한 캡
            opt_cross = "pid:91001:vid:111"
            for d_ago in (1, 2, 3):
                db.record_observation(
                    opt_cross, "91001", 15000, 15000,
                    shipping_type="free", source="direct_tracker",
                    now=now_kst - timedelta(days=d_ago),
                )
            ev_cross_fail = push_deals.evaluate_deal_quality(
                {"comparison_price": 50000}, "lowchart",
                {"orig_price": 0, "final_price": 13500, "shipping_fee": 0, "shipping_type": "conditional", "shipping_condition": "와우 무료배송", "shipping_label": "와우 무료배송"},
                "코멧 테스트 상품", "", option_key=opt_cross, price_db=db,
            )
            self.assertFalse(ev_cross_fail["passed"])
            self.assertEqual(ev_cross_fail["baseline_price"], 15000)
            ev_cross_ok = push_deals.evaluate_deal_quality(
                {"comparison_price": 50000}, "lowchart",
                {"orig_price": 0, "final_price": 9000, "shipping_fee": 0, "shipping_type": "conditional", "shipping_condition": "와우 무료배송", "shipping_label": "와우 무료배송"},
                "코멧 테스트 상품", "", option_key=opt_cross, price_db=db,
            )
            self.assertTrue(ev_cross_ok["passed"])
            self.assertEqual(ev_cross_ok["comparison_label"], "")

            # (b) Track A 가짜 정가 뻥튀기 차단(평소 50,000원 -> 정가 150,000원 적고 48,000원 판매) vs 실제 특가(35,000원)
            opt_msrp = "pid:91002:vid:222"
            for d_ago in (1, 2, 3):
                db.record_observation(
                    opt_msrp, "91002", 50000, 50000,
                    shipping_type="free", source="direct_tracker",
                    now=now_kst - timedelta(days=d_ago),
                )
            ev_fake_msrp = push_deals.evaluate_deal_quality(
                {"votes": 10, "comments": 5}, "arca",
                {"orig_price": 150000, "final_price": 48000, "discount_rate": 68, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
                "테스트 가방", "", option_key=opt_msrp, price_db=db,
            )
            self.assertFalse(ev_fake_msrp["passed"])
            self.assertEqual(ev_fake_msrp["reason"], "low_discount")
            ev_real_clear = push_deals.evaluate_deal_quality(
                {"votes": 10, "comments": 5}, "arca",
                {"orig_price": 150000, "final_price": 35000, "discount_rate": 76, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
                "테스트 가방", "", option_key=opt_msrp, price_db=db,
            )
            self.assertTrue(ev_real_clear["passed"])
            # #942 강화: 평소 실측가 50,000원 vs 표기정가 65,000원 → 48,000원(실할인 4%)은 과장 할인으로 차단,
            # 실제 50,000원 대비 24% 저렴한 38,000원은 통과
            ev_inflated_msrp = push_deals.evaluate_deal_quality(
                {"votes": 10, "comments": 5}, "arca",
                {"orig_price": 65000, "final_price": 48000, "discount_rate": 26, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
                "테스트 가방", "", option_key=opt_msrp, price_db=db,
            )
            self.assertFalse(ev_inflated_msrp["passed"])
            self.assertEqual(ev_inflated_msrp["reason"], "low_discount")
            ev_real_msrp = push_deals.evaluate_deal_quality(
                {"votes": 10, "comments": 5}, "arca",
                {"orig_price": 65000, "final_price": 38000, "discount_rate": 41, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
                "테스트 가방", "", option_key=opt_msrp, price_db=db,
            )
            self.assertTrue(ev_real_msrp["passed"])
            self.assertEqual(ev_real_msrp["comparison_label"], "")

            # (c) Track B1 스파이크 오염 DB 차단
            opt_b1 = "pid:91003:vid:333"
            for d_ago, pr in enumerate((10000, 10000, 40000, 40000, 40000), start=1):
                db.record_observation(
                    opt_b1, "91003", pr, pr,
                    shipping_type="free", source="arca",
                    now=now_kst - timedelta(days=d_ago),
                )
            ev_b1_spike = push_deals.evaluate_deal_quality(
                {"votes": 0, "comments": 0}, "arca",
                {"orig_price": 0, "final_price": 13000, "discount_rate": 0, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
                "테스트 용품", "", option_key=opt_b1, price_db=db,
            )
            self.assertFalse(ev_b1_spike["passed"])

            # (d) direct_tracker 스파이크·초대형 70%+ 하락 격리
            opt_dt_spike = "pid:91004:vid:444"
            for d_ago, pr in enumerate((10000, 40000, 40000), start=1):
                db.record_observation(
                    opt_dt_spike, "91004", pr, pr,
                    shipping_type="wow_free", source="direct_tracker",
                    now=now_kst - timedelta(days=d_ago),
                )
            self.assertIsNone(push_deals._evaluate_direct_price_drop(db, opt_dt_spike, "wow_free", 13000, "general", now_dt=now_kst))
            self.assertIsNone(push_deals._evaluate_direct_price_drop(db, opt_dt_spike, "wow_free", 10000, "general", now_dt=now_kst))

            opt_dt_ext = "pid:91005:vid:555"
            for d_ago in (1, 2, 3):
                db.record_observation(
                    opt_dt_ext, "91005", 50000, 50000,
                    shipping_type="wow_free", source="direct_tracker",
                    now=now_kst - timedelta(days=d_ago),
                )
            drop_ext = push_deals._evaluate_direct_price_drop(db, opt_dt_ext, "wow_free", 12000, "general", now_dt=now_kst)
            self.assertIsNotNone(drop_ext)
            self.assertEqual(drop_ext["tier"], "early_drop")

            opt_dt_2d = "pid:91006:vid:666"
            for d_ago, pr in enumerate((10000, 40000), start=1):
                db.record_observation(
                    opt_dt_2d, "91006", pr, pr,
                    shipping_type="wow_free", source="direct_tracker",
                    now=now_kst - timedelta(days=d_ago),
                )
            self.assertIsNone(push_deals._evaluate_direct_price_drop(db, opt_dt_2d, "wow_free", 13000, "general", now_dt=now_kst))

            opt_dt_good = "pid:91007:vid:777"
            for d_ago in (1, 2, 3):
                db.record_observation(
                    opt_dt_good, "91007", 20000, 20000,
                    shipping_type="wow_free", source="direct_tracker",
                    now=now_kst - timedelta(days=d_ago),
                )
            drop_good = push_deals._evaluate_direct_price_drop(db, opt_dt_good, "wow_free", 14000, "general", now_dt=now_kst)
            self.assertIsNotNone(drop_good)
            self.assertEqual(drop_good["tier"], "verified_5d")

        # 5) dealbago·jirum 단독 캡션은 '반값 할인' 대신 '3주 평균보다 N% 저렴' 정직 표기
        cap_db, _ = flyer_renderer.format_flyer_caption_and_buttons(
            [{
                "clean_title": "테스트 김밥세트",
                "orig_price": 40000,
                "sale_price": 18000,
                "discount_rate": 55,
                "comparison_label": "3주 평균",
                "observed_days": 21,
                "shipping_label": "무료배송",
                "deeplink": "https://link.coupang.com/a/test",
                "source": "dealbago",
            }],
            include_bot_footer=True,
        )
        self.assertIn("📉 <b>[3주 평균보다 55% 저렴]", cap_db)
        self.assertNotIn("반값 할인", cap_db.splitlines()[0])

    @patch.object(push_deals, "_fetch_discovery_page", return_value=b"")
    def test_high_ticket_it_seeds_require_measured_discount(self, _mock_fetch):
        import tempfile
        from datetime import datetime, timedelta
        from pathlib import Path
        import click_tracker
        from price_history import PriceHistoryDB

        # 1) _is_high_ticket_discount 경계값 검증
        self.assertTrue(push_deals._is_high_ticket_discount(300_000, 30_000, 10))
        self.assertTrue(push_deals._is_high_ticket_discount(375_000, 30_000, 8))
        self.assertFalse(push_deals._is_high_ticket_discount(375_000, 29_000, 7))
        self.assertFalse(push_deals._is_high_ticket_discount(299_000, 30_000, 10))
        self.assertTrue(push_deals._is_high_ticket_discount(1_000_000, 70_000, 7))
        self.assertFalse(push_deals._is_high_ticket_discount(1_000_000, 69_000, 6))

        # 2) 고가 IT는 평균가만으로 8% 및 6% 할인 모두 차단
        ev_it_ok = push_deals.evaluate_deal_quality(
            {"comparison_price": 1_500_000},
            "lowchart",
            {"orig_price": 0, "final_price": 1_380_000, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
            "Apple 맥북 에어 13 M5칩", "", option_key="pid:92001:vid:111",
        )
        self.assertFalse(ev_it_ok["passed"])

        ev_it_low = push_deals.evaluate_deal_quality(
            {"comparison_price": 1_500_000},
            "lowchart",
            {"orig_price": 0, "final_price": 1_410_000, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
            "Apple 맥북 에어 13 M5칩", "", option_key="pid:92001:vid:111",
        )
        self.assertFalse(ev_it_low["passed"])

        # 3) direct_tracker & IT 시드 관측 + 본체 필터링 + 검증 급락 큐 연계
        now_dt = datetime(2026, 12, 5, 18, 0, tzinfo=push_deals.KST)
        with tempfile.TemporaryDirectory() as td:
            db = PriceHistoryDB(str(Path(td) / "seeds.db"))
            # 과거 3일간 free로 1,590,000원 관측 후, 오늘은 wow_free(isRocket=True, isFreeShipping=False)로 1,470,000원(7%↓, 12만원 절약) 하락
            opt_robo = "pid:9360875400:vid:94735440608"
            for d_ago in (1, 2, 3):
                db.record_observation(
                    opt_robo, "9360875400", 1_590_000, 1_590_000,
                    shipping_type="free", category="it", source="it_seed_shadow",
                    now=now_dt - timedelta(days=d_ago),
                )
            drop_it = push_deals._evaluate_direct_price_drop(
                db, opt_robo, "wow_free", 1_470_000, "it", now_dt=now_dt,
            )
            self.assertIsNone(drop_it)
            # 동일 배송 7일 실측, 190만원 대비 22% 하락이면 실제 큐까지 통과한다.
            for d_ago in range(1, 8):
                db.record_observation(
                    opt_robo, "9360875400", 1_900_000, 1_900_000,
                    shipping_type="wow_free", category="it", source="it_seed_shadow",
                    now=now_dt - timedelta(days=d_ago),
                )

            def fake_search(kw, limit=5, sub_id=None):
                if kw == "로보락 로봇청소기":
                    return {
                        "rCode": "0",
                        "data": {"productData": [
                            {  # 제외 1: 로켓배송 아님(중고/3P)
                                "productId": 99901, "productName": "로보락 S10 로봇청소기",
                                "productPrice": 1_500_000, "isRocket": False, "isFreeShipping": True,
                                "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=99901&itemId=1&vendorItemId=1",
                            },
                            {  # 제외 2: 제외 키워드(중고)
                                "productId": 99902, "productName": "중고 로보락 S10 로봇청소기",
                                "productPrice": 900_000, "isRocket": True, "isFreeShipping": False,
                                "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=99902&itemId=1&vendorItemId=2",
                            },
                            {  # 제외 3: 호환 악세사리 + 가격 미달
                                "productId": 99903, "productName": "[호환] 로보락 더스트백 10매",
                                "productPrice": 19_900, "isRocket": True, "isFreeShipping": False,
                                "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=99903&itemId=1&vendorItemId=3",
                            },
                            {  # 채택 1: 로켓 본체 1 (과거 1,590,000 -> 오늘 1,470,000 하락!)
                                "productId": 9360875400, "productName": "로보락 S10 MaxV Ultra 로봇청소기",
                                "productPrice": 1_470_000, "isRocket": True, "isFreeShipping": False,
                                "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=9360875400&itemId=1&vendorItemId=94735440608",
                            },
                            {  # 채택 2: 로켓 본체 2
                                "productId": 9360875401, "productName": "로보락 Qrevo Curv 로봇청소기",
                                "productPrice": 1_190_000, "isRocket": True, "isFreeShipping": True,
                                "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=9360875401&itemId=1&vendorItemId=94735440609",
                            },
                            {  # 제외 4: HIGH_TICKET_SEED_MAX_PER_QUERY(2) 초과
                                "productId": 9360875402, "productName": "로보락 S9 로봇청소기",
                                "productPrice": 990_000, "isRocket": True, "isFreeShipping": False,
                                "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=9360875402&itemId=1&vendorItemId=94735440610",
                            },
                        ]},
                    }
                return {
                    "rCode": "0",
                    "data": {"productData": [
                        {
                            "productId": 9410641464, "productName": "Apple 맥북 에어 13 M5칩",
                            "productPrice": 1_890_000, "isRocket": True, "isFreeShipping": False,
                            "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=9410641464&itemId=1&vendorItemId=95034494572",
                        },
                    ]},
                }

            seen = set()
            funnel = {}
            observed_rows = []
            seeds = (("로보락 로봇청소기", 500_000), ("Apple 맥북 에어", 900_000))
            with patch.object(push_deals.coupang_api, "search_products", side_effect=fake_search), \
                 patch.object(push_deals, "HIGH_TICKET_SEED_DELAY_SEC", 0.0), \
                 patch.object(push_deals, "save_seen"):
                stat1 = push_deals.run_high_ticket_seed_observe(
                    seen, db, funnel_by_source=funnel, now_dt=now_dt, observed_rows=observed_rows, seeds=seeds,
                )
                stat2 = push_deals.run_high_ticket_seed_observe(
                    seen, db, funnel_by_source=funnel, now_dt=now_dt, observed_rows=observed_rows, seeds=seeds,
                )
            self.assertEqual(stat1["found"], 3)
            self.assertEqual(stat1["seeded"], 3)
            self.assertEqual(stat2["found"], 0)
            self.assertEqual(len(observed_rows), 3)
            with db._connect() as conn:
                wl = conn.execute("SELECT option_key, search_query, priority FROM tracked_watchlist ORDER BY option_key").fetchall()
            self.assertEqual(len(wl), 3)
            self.assertTrue(all(int(r["priority"]) == 4 for r in wl))

            # observed_rows가 direct_tracker로 이어져 verified_5d 전단지 큐에 즉시 적재되는지 확인
            queue = []
            with patch.object(push_deals.coupang_api, "search_products") as mock_search_dt, \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_flyer_queue"):
                dt_res = push_deals.run_direct_coupang_price_tracker(
                    seen, db, funnel_by_source=funnel, now_dt=now_dt, category_rows=observed_rows, flyer_queue=queue,
                )
            mock_search_dt.assert_not_called()
            self.assertEqual(dt_res["queued"], 1)
            self.assertEqual(queue[0]["product_id"], "9360875400")
            self.assertEqual(queue[0]["discount_rate"], 22)
            self.assertEqual(queue[0]["orig_price"], 1_900_000)

        funnel_txt = click_tracker.format_source_funnel_block({"runs": 1, "sources": funnel})
        self.assertIn("고가IT·가전시드(관측)", funnel_txt)

    def test_community_post_freshness_and_tail_closure_guard(self):
        import tempfile
        from datetime import datetime, timedelta
        from pathlib import Path
        from types import SimpleNamespace
        from bs4 import BeautifulSoup
        from price_history import PriceHistoryDB

        ref_now = datetime(2026, 12, 5, 19, 30, tzinfo=push_deals.KST)
        # 1) _is_post_fresh_within_hours 포맷별 정확도 검증
        self.assertFalse(push_deals._is_post_fresh_within_hours("2026.11.23 (09:48:28)", now=ref_now))
        self.assertTrue(push_deals._is_post_fresh_within_hours("2026.12.05 (18:00:00)", now=ref_now))
        self.assertTrue(push_deals._is_post_fresh_within_hours("17:43", now=ref_now))
        self.assertFalse(push_deals._is_post_fresh_within_hours("2026.12.03", now=ref_now))
        self.assertFalse(push_deals._is_post_fresh_within_hours("2026-12-03 17:20:44", now=ref_now))
        self.assertTrue(push_deals._is_post_fresh_within_hours("2026-12-05 13:00:47", now=ref_now))
        self.assertFalse(push_deals._is_post_fresh_within_hours("2026-12-03T10:00:00Z", now=ref_now))
        self.assertTrue(push_deals._is_post_fresh_within_hours("2026-12-05T09:00:00Z", now=ref_now))
        self.assertIsNone(push_deals._is_post_fresh_within_hours("", now=ref_now))
        self.assertIsNone(push_deals._is_post_fresh_within_hours("등록일 미상", now=ref_now))

        # 2) 루리웹 목록·상세 구버전(12일 전) 차단 및 오늘 글 허용
        now_live = datetime.now(push_deals.KST)
        old_dt = now_live - timedelta(days=12)
        today_time_str = now_live.strftime("%H:%M")
        old_date_str = old_dt.strftime("%Y.%m.%d")
        ruli_list_html = f"""
        <table><tbody>
          <tr class="table_body">
            <td><a class="subject_link" href="https://bbs.ruliweb.com/market/board/1020/read/109292">[쿠팡] 신라면 120g 5개</a></td>
            <td class="time">{old_date_str}</td>
          </tr>
          <tr class="table_body">
            <td><a class="subject_link" href="https://bbs.ruliweb.com/market/board/1020/read/109999">[쿠팡] 코멧 생수 2L 24개</a></td>
            <td class="time">{today_time_str}</td>
          </tr>
        </tbody></table>
        """
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=ruli_list_html)):
            ruli_rows = push_deals.collect_ruliweb_deals(max_pages=1)
        self.assertEqual([r["id"] for r in ruli_rows], ["ruliweb_109999"])

        old_reg = old_dt.strftime("%Y.%m.%d (%H:%M:%S)")
        new_reg = (now_live - timedelta(hours=1)).strftime("%Y.%m.%d (%H:%M:%S)")
        ruli_old_detail = f"""
        <span class="subject_inner_text">[쿠팡] 신라면 120g 5개</span>
        <span class="regdate">{old_reg}</span>
        <div class="source_url"><a href="https://www.coupang.com/vp/products/7958974?itemId=93553">링크</a></div>
        """
        ruli_new_detail = f"""
        <span class="subject_inner_text">[쿠팡] 코멧 생수 2L 24개</span>
        <span class="regdate">{new_reg}</span>
        <div class="source_url"><a href="https://www.coupang.com/vp/products/111222?itemId=333">링크</a></div>
        """
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=ruli_old_detail)):
            self.assertEqual(push_deals.parse_ruliweb_detail("https://bbs.ruliweb.com/market/board/1020/read/109292"), {"skip_reason": "expired"})
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=ruli_new_detail)):
            res_new = push_deals.parse_ruliweb_detail("https://bbs.ruliweb.com/market/board/1020/read/109999")
            self.assertIn("coupang.com/vp/products/111222", res_new["coupang_url"])

        # 3) 클리앙 오래된 글(2017년 / 2일 전) 목록 제외
        clien_old = (now_live - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
        clien_new = (now_live - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        clien_html = f"""
        <div class="list_item" data-role="list-row">
          <a href="/service/board/jirum/1001">[쿠팡] 2017년 고전 글</a>
          <span class="timestamp">2017-07-12 14:54:03</span>
        </div>
        <div class="list_item" data-role="list-row">
          <a href="/service/board/jirum/1002">[쿠팡] 이틀 전 종료 글</a>
          <span class="timestamp">{clien_old}</span>
        </div>
        <div class="list_item" data-role="list-row">
          <a href="/service/board/jirum/1003">[쿠팡] 오늘 올라온 핫딜</a>
          <span class="timestamp">{clien_new}</span>
        </div>
        """
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=clien_html)):
            clien_rows = push_deals.collect_clien_deals(max_pages=1)
        self.assertEqual([r["id"] for r in clien_rows], ["clien_1003"])

        # 4) 꼬리 최신 댓글 포함 수집 + 발행 전 댓글 종료 가드 (신라면 109292 패턴 재현)
        comments_15 = ["끝났나보네요?"] + [f"일반 잡담 댓글 {i}" for i in range(2, 12)] + ["끝났네요 ㅠ 뭣좀하다가 이제들어갔는데 ㅠ"] + ["다른 잡담 13", "잡담 14", "잡담 15"]
        cmt_html = "".join(f'<div class="comment_view"><div class="text_wrapper"><div class="text">{c}</div></div></div>' for c in comments_15)
        soup_cmt = BeautifulSoup(cmt_html, "html.parser")
        collected = push_deals._collect_comment_texts(soup_cmt, ".comment_view .text_wrapper .text", limit=10, include_tail=5)
        self.assertEqual(len(collected), 10)
        self.assertIn("끝났네요 ㅠ 뭣좀하다가 이제들어갔는데 ㅠ", collected)
        self.assertTrue(push_deals._has_closure_comments(collected))

        closed_ruli_html = f"""
        <html><body>
        <h4 class="subject"><span class="subject_text">[쿠팡] 신라면 120g 5개</span></h4>
        {cmt_html}
        </body></html>
        """
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=closed_ruli_html)):
            self.assertFalse(push_deals._is_source_post_closed("ruliweb", "https://bbs.ruliweb.com/market/board/1020/read/109292"))

        with tempfile.TemporaryDirectory() as td:
            db = PriceHistoryDB(str(Path(td) / "cmt.db"))
            seen = set()
            funnel = {}
            deal = {"id": "ruliweb_109292", "title": "[쿠팡] 신라면 120g 5개 (2,900원/와우무료)", "link": "https://bbs.ruliweb.com/market/board/1020/read/109292", "votes": 3, "downvotes": 0, "comments": 15}
            with patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_ocr_cache"), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link") as mock_dl:
                ok_proc = push_deals.process_deal(
                    deal,
                    lambda _u: {
                        "coupang_url": "https://www.coupang.com/vp/products/7958974?itemId=93553",
                        "body_text": "개당 580원",
                        "comment_texts": collected,
                    },
                    "ruliweb",
                    seen,
                    flyer_queue=[],
                    ocr_cache={},
                    funnel_stats=funnel,
                )
            self.assertFalse(ok_proc)
            self.assertIn("ruliweb_109292", seen)
            self.assertEqual(funnel["ruliweb"]["reasons"]["sold_out"], 1)
            mock_dl.assert_not_called()

    def test_free_shipping_only_blocks_paid_and_bait_shipping(self):
        import tempfile
        from pathlib import Path
        from price_history import PriceHistoryDB

        self.assertFalse(push_deals.ALLOW_PAID_SHIPPING)

        with tempfile.TemporaryDirectory() as td:
            db = PriceHistoryDB(str(Path(td) / "paid.db"))
            # 1) 유료배송·배송비 별도·착불·미충족 조건부 무료는 evaluate_deal_quality 및 process_deal에서 전면 차단
            paid_cases = (
                ("arca_ship_bait", "91001", "가짜특가 세제 1,900원", "정가 19,000원 -> 특가 1,900원 배송비 15,000원", "배송비 15,000원"),
                ("arca_ship_3000", "91002", "생수 500ml 20병 9,900원", "정가 15,000원 -> 특가 9,900원 배송비 3,000원", "배송비 3,000원"),
                ("arca_ship_sep", "91003", "생수 500ml 20병 9,900원", "정가 15,000원 -> 특가 9,900원 배송비 별도", "배송비 별도"),
                ("arca_ship_cod", "91004", "생수 500ml 20병 9,900원", "정가 15,000원 -> 특가 9,900원 착불", "착불"),
                ("arca_ship_unmet_thr", "91005", "생수 500ml 20병 9,900원", "정가 15,000원 -> 특가 9,900원 (29,800원 이상 무료배송)", "29,800원 이상 무료배송"),
                ("arca_ship_qty_thr", "91006", "생수 500ml 20병 9,900원", "정가 15,000원 -> 특가 9,900원 (2개 이상 무료배송)", "2개 이상 무료배송"),
            )
            for did, pid, title, body, ship in paid_cases:
                with self.subTest(paid_case=did):
                    seen: set = set()
                    queue: list = []
                    funnel: dict = {}
                    with patch.object(push_deals, "get_price_db", return_value=db), \
                         patch.object(push_deals, "save_seen"), \
                         patch.object(push_deals, "save_ocr_cache"), \
                         patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                         patch.object(push_deals.coupang_api, "create_verified_product_link") as mock_dl:
                        ok = push_deals.process_deal(
                            {"id": did, "title": title, "link": f"https://arca.live/b/hotdeal/{pid}", "votes": 5, "downvotes": 0, "comments": 3},
                            lambda _u, b=body, s=ship, p=pid: {"coupang_url": f"https://www.coupang.com/vp/products/{p}", "body_text": b, "extracted_shipping": s},
                            "arca",
                            seen,
                            flyer_queue=queue,
                            ocr_cache={},
                            funnel_stats=funnel,
                        )
                    self.assertFalse(ok)
                    self.assertEqual(queue, [])
                    self.assertIn(did, seen)
                    self.assertEqual(funnel["arca"]["reasons"]["paid_shipping"], 1)
                    mock_dl.assert_not_called()

            # 2) 원글엔 무료배송처럼 적혀도 쿠팡 API 조회 결과 전 옵션 isRocket=False & isFreeShipping=False면 유료배송 차단
            seen_api: set = set()
            queue_api: list = []
            funnel_api: dict = {}
            api_paid = {
                "rCode": "0",
                "data": {"productData": [{"productId": 91007, "productPrice": 12900, "isRocket": False, "isFreeShipping": False, "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=91007&vendorItemId=11"}]},
            }
            with patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_ocr_cache"), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 patch.object(push_deals.coupang_api, "search_products", return_value=api_paid), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/api91007"):
                ok_api = push_deals.process_deal(
                    {"id": "arca_api_paid", "title": "가짜무배 생수 500ml 20병 12,900원", "link": "https://arca.live/b/hotdeal/91007", "votes": 5, "downvotes": 0, "comments": 3},
                    lambda _u: {"coupang_url": "https://www.coupang.com/vp/products/91007", "body_text": "정가 20,000원 -> 12,900원", "extracted_shipping": "무료배송"},
                    "arca",
                    seen_api,
                    flyer_queue=queue_api,
                    ocr_cache={},
                    funnel_stats=funnel_api,
                )
            self.assertFalse(ok_api)
            self.assertEqual(queue_api, [])
            self.assertIn("arca_api_paid", seen_api)
            self.assertEqual(funnel_api["arca"]["reasons"]["paid_shipping"], 1)

            # 3) 무료배송 / 로켓무료 / 와우무료 / 금액충족 조건무배는 정상 통과
            free_cases = (
                ("arca_ok_free", "91011", "무료배송", ""),
                ("arca_ok_rocket", "91012", "로켓 무료배송", ""),
                ("arca_ok_wow", "91013", "와우 무료배송", ""),
                ("arca_ok_rwow", "91014", "로켓와우 무료배송", ""),
                ("arca_ok_met_thr", "91015", "29,800원 이상 무료배송", "정가 50,000원 -> 특가 35,000원"),
            )
            for did, pid, ship, custom_body in free_cases:
                with self.subTest(free_case=did):
                    p_info = push_deals.parse_pricing_details(
                        f"생수 500ml 20병",
                        custom_body or f"정가 20,000원 -> 특가 12,900원 {ship}",
                        "",
                        extra_shipping=ship,
                    )
                    ev = push_deals.evaluate_deal_quality(
                        {"votes": 5, "downvotes": 0, "comments": 3},
                        "arca",
                        p_info,
                        "생수 500ml 20병",
                        custom_body or ship,
                        price_db=db,
                    )
                    self.assertTrue(ev["passed"])

    def test_d1_single_source_cross_runner_dedup(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timedelta
        from price_history import PriceHistoryDB

        # 1) 단독 즉시 송출 직전 다른 러너가 D1에 먼저 올린 동일 상품이면 송출 차단
        with tempfile.TemporaryDirectory() as td:
            db = PriceHistoryDB(str(Path(td) / "dedup.db"))
            seen: set = set()
            funnel: dict = {}
            deal = {"id": "arca_dup_solo", "title": "스낵 초코파이 30봉 9,000원", "link": "https://arca.live/b/hotdeal/555", "votes": 22, "downvotes": 0, "comments": 12}
            with patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_ocr_cache"), \
                 patch.object(push_deals, "is_quiet_hours", return_value=False), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/solo555"), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=({"arca_dup_solo"}, {"cp_prod_880555_20261206"})), \
                 patch.object(push_deals, "send_telegram_photo_bytes") as mock_send:
                ok_solo = push_deals.process_deal(
                    deal,
                    lambda _u: {"coupang_url": "https://www.coupang.com/vp/products/880555", "body_text": "정가 20,000원 -> 특가 10,000원 무료배송", "extracted_shipping": "무료배송"},
                    "arca",
                    seen,
                    flyer_queue=[],
                    ocr_cache={},
                    funnel_stats=funnel,
                )
            self.assertFalse(ok_solo)
            mock_send.assert_not_called()
            self.assertEqual(funnel["arca"]["reasons"]["duplicate"], 1)

            # 2) flush_flyer_queue는 D1 기발행(deal_id / product_id) 제외 + allow_pid_reentry=True(5%+ 가격 하락) 재진입은 보존
            now_ts_val = 1_800_000_000
            q = [
                {"deal_id": "arca_old_dup", "product_id": "777001", "source": "arca", "clean_title": "생수 500ml 40병", "discount_rate": 41, "sale_price": 15120, "queued_at": now_ts_val - 60},
                {"deal_id": "ruliweb_same_pid_dup", "product_id": "777002", "source": "ruliweb", "clean_title": "몰티져스 465g", "discount_rate": 42, "sale_price": 14680, "queued_at": now_ts_val - 50},
                {"deal_id": "arca_drop_reentry", "product_id": "777003", "source": "arca", "clean_title": "코카콜라 제로 24개", "discount_rate": 46, "sale_price": 13900, "queued_at": now_ts_val - 40, "allow_pid_reentry": True},
            ]
            sent_batches = []
            with patch.object(push_deals, "fetch_published_deal_history", return_value=({"arca_old_dup"}, {"cp_prod_777002_20261206", "cp_prod_777003_20261206"})), \
                 patch.object(push_deals, "is_quiet_hours", return_value=False), \
                 patch.object(push_deals, "should_flush_partial_queue", return_value=(True, "test")), \
                 patch.object(push_deals, "render_hotdeal_flyer", return_value=b"PNG"), \
                 patch.object(push_deals, "format_flyer_caption_and_buttons", side_effect=lambda b, **_kw: ("CAP", [])), \
                 patch.object(push_deals, "send_telegram_photo_bytes", side_effect=lambda _c, _p, cap, kb: sent_batches.append((cap, kb)) or True), \
                 patch.object(push_deals, "_register_posted_batch"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "save_post_quota"), \
                 patch.object(push_deals.time, "sleep"):
                flushed = push_deals.flush_flyer_queue(q, {"community_sent": 0, "goldbox_sent": 0}, now_ts=now_ts_val, seen=seen, funnel_stats=funnel)
            self.assertEqual(flushed, 1)
            self.assertEqual(len(sent_batches), 1)
            self.assertEqual(q, [])

            # 3) _sync_d1_published_into_price_db로 타 러너 D1 발송 이력을 로컬 SQLite에 복원 -> 동일가 재발송 차단, 5%+ 하락만 허용
            db2 = PriceHistoryDB(str(Path(td) / "sync_d1.db"))
            now_kst = datetime.now(push_deals.KST)
            d1_posts = [
                {
                    "message_id": 551,
                    "posted_at": (now_kst - timedelta(hours=2)).isoformat(),
                    "items": [
                        {"deal_id": "arca_551", "product_id": "555", "option_key": "pid:555:vid:111", "sale_price": 15120, "closed": False},
                    ],
                }
            ]
            with patch.object(push_deals, "fetch_active_posted_messages", return_value=d1_posts):
                synced_cnt = push_deals._sync_d1_published_into_price_db(db2)
            self.assertEqual(synced_cnt, 1)
            self.assertFalse(push_deals._can_reenter_recent_product("555", "pid:555:vid:111", 15120, db2)[0])
            can_drop, pct = push_deals._can_reenter_recent_product("555", "pid:555:vid:111", 13900, db2)
            self.assertTrue(can_drop)
            self.assertGreaterEqual(pct, 5.0)

    def test_boost_jirum_origins_ruliweb_guard_and_lowchart_community_fallback(self):
        from datetime import datetime, timedelta
        from types import SimpleNamespace
        import deal_discovery
        import flyer_renderer

        # 1) deal_discovery ORIGINS expanded to 아카/뽐뿌/에펨코리아/루리웹/딜바다/빠삭/클리앙/쿨엔조이
        jirum_list = b"""
        <a data-product-id="42104550" href="/products/42104550">\xeb\xa0\x88\xeb\x85\xb8\xeb\xb2\x84 \xeb\x85\xb8\xed\x8a\xb8\xeb\xb6\x81 \xc2\xb7 \xec\x95\x84\xec\xb9\xb4 \xc2\xb7 1\xec\x8b\x9c\xea\xb0\x84\xec\xa0\x84</a>
        <a data-product-id="42105155" href="/products/42105155">\xed\x82\xa4\xed\x8a\xb8\xec\xba\xa3 \xec\xb4\x88\xec\xbd\x94\xeb\xb0\x94 \xc2\xb7 \xeb\xb9\xa0\xec\x82\xad \xc2\xb7 1\xec\x8b\x9c\xea\xb0\x84\xec\xa0\x84</a>
        <a data-product-id="42104548" href="/products/42104548">\xec\x83\x9d\xec\x88\x98 2L \xc2\xb7 \xeb\x94\x9c\xeb\xb0\x94\xeb\x8b\xa4 \xc2\xb7 1\xec\x8b\x9c\xea\xb0\x84\xec\xa0\x84</a>
        <a data-product-id="42104599" href="/products/42104599">\xeb\xaf\xb8\xec\xa7\x80\xec\x9b\x90 \xec\xb6\x9c\xec\xb2\x98 \xc2\xb7 \xec\x95\x8c\xec\x88\x98\xec\x97\x86\xec\x9d\x8c \xc2\xb7 1\xec\x8b\x9c\xea\xb0\x84\xec\xa0\x84</a>
        """
        cands = deal_discovery.list_candidates("jirum", lambda _u: jirum_list)
        self.assertEqual([c["origin"] for c in cands], ["아카", "빠삭", "딜바다"])

        # 2) is_high_ticket_mega realistic threshold (30만+ & 3만↓ & 8%↓)
        self.assertTrue(flyer_renderer.is_high_ticket_mega({"orig_price": 450_000, "sale_price": 390_000, "discount_rate": 13}))
        self.assertTrue(flyer_renderer.is_high_ticket_mega({"orig_price": 1_200_000, "sale_price": 1_100_000, "discount_rate": 8}))
        self.assertFalse(flyer_renderer.is_high_ticket_mega({"orig_price": 200_000, "sale_price": 150_000, "discount_rate": 25}))

        # 3) collect_ruliweb_deals: search page rejects notice/missing time/old date, accepts fresh row
        today_hhmm = datetime.now(push_deals.KST).strftime("%H:%M")
        search_html = f"""
        <table><tbody>
          <tr class="table_body notice"><td><a class="subject_link" href="https://bbs.ruliweb.com/market/board/1020/read/1">[쿠팡] 공지글</a></td><td class="time">{today_hhmm}</td></tr>
          <tr class="table_body"><td><a class="subject_link" href="https://bbs.ruliweb.com/market/board/1020/read/2">[쿠팡] 날짜누락</a></td></tr>
          <tr class="table_body"><td><a class="subject_link" href="https://bbs.ruliweb.com/market/board/1020/read/3">[쿠팡] 옛날글</a></td><td class="time">2026.11.20</td></tr>
          <tr class="table_body"><td><a class="subject_link" href="https://bbs.ruliweb.com/market/board/1020/read/4">[쿠팡] 신규 생수 2L 12병</a></td><td class="time">{today_hhmm}</td></tr>
        </tbody></table>
        """
        plain_html = "<table><tbody></tbody></table>"
        with patch.object(push_deals.requests, "get", side_effect=[
            SimpleNamespace(status_code=200, text=plain_html),
            SimpleNamespace(status_code=200, text=search_html),
        ]):
            r_rows = push_deals.collect_ruliweb_deals(max_pages=1)
        self.assertEqual([r["id"] for r in r_rows], ["ruliweb_4"])

        # 4) Community 0% deal recovers via Lowchart 3-week average with ZERO search_products calls
        now_kst = datetime.now(push_deals.KST)
        stamp = f"({now_kst.month}/{now_kst.day} 기준)"
        chart_html = f"""
        <html><body><div>3주 평균</div>
        <script type="application/ld+json">{{
          "@type":"Product","sku":"998877-665544","name":"크리넥스 화장지 24롤",
          "description":"{stamp} 가격",
          "offers":{{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":15900}},
          "additionalProperty":[{{"name":"관측 평균가","value":"23,900원"}},{{"name":"관측 최저가","value":"15,900원"}},{{"name":"배송","value":"로켓배송"}}]
        }}</script>
        <a data-lc-vendor-item-id="889900" href="https://www.coupang.com/vp/products/998877">쿠팡에서 보기</a>
        </body></html>
        """.encode("utf-8")
        seen = set()
        queue = []
        deal_0 = {"id": "arca_lowchart_fb", "title": "크리넥스 화장지 24롤 15,900원 무배", "link": "https://arca.live/b/hotdeal/555", "votes": 2, "downvotes": 0, "comments": 1}
        with patch.object(push_deals, "_fetch_discovery_page", return_value=chart_html), \
             patch.object(push_deals.coupang_api, "search_products") as mock_search, \
             patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/fb9988"), \
             patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "save_flyer_queue"):
            ok = push_deals.process_deal(
                deal_0,
                lambda _u: {
                    "coupang_url": "https://www.coupang.com/vp/products/998877?itemId=665544&vendorItemId=889900",
                    "body_text": "크리넥스 화장지 24롤 15,900원 로켓와우 무료배송",
                    "extracted_title": "크리넥스 화장지 24롤 15,900원 무배",
                    "extracted_shipping": "와우 무료배송",
                },
                "arca",
                seen,
                flyer_queue=queue,
                ocr_cache={},
            )
        self.assertTrue(ok)
        mock_search.assert_not_called()
        self.assertEqual(len(queue), 1)
        self.assertEqual(queue[0]["comparison_label"], "3주 평균")
        self.assertEqual(queue[0]["orig_price"], 23900)
        self.assertEqual(queue[0]["discount_rate"], 33)

    def test_boost_search_budget_cap_and_watchlist_model_match(self):
        import tempfile
        from datetime import datetime, timedelta
        from pathlib import Path
        from price_history import PriceHistoryDB

        # 1) Global search_products cap per run
        push_deals._reset_search_api_budget()
        allowed = [push_deals._consume_search_api_budget(f"c{i}") for i in range(10)]
        self.assertEqual(sum(1 for a in allowed if a), push_deals.COUPANG_SEARCH_BUDGET_PER_RUN)

        # 2) Model code prioritized in watchlist search query
        self.assertEqual(push_deals._build_watchlist_search_query("필립스 소닉케어 HX6800 칫솔 세트"), "필립스 HX6800")

        # 3) Fallback match by product_id + :cfg: when seller vendorItemId changes
        now_dt = datetime(2026, 12, 6, 12, 0, tzinfo=push_deals.KST)
        with tempfile.TemporaryDirectory() as td:
            db = PriceHistoryDB(str(Path(td) / "recheck.db"))
            old_opt = "pid:445566:vid:1111"
            for d_ago in range(5, 0, -1):
                db.record_observation("pid:445566:vid:2222", "445566", 20000, 20000, shipping_type="free", now=now_dt - timedelta(days=d_ago))
            db.upsert_tracked_item(
                old_opt,
                "445566",
                "코멧 생수 500ml 20병",
                "코멧 생수",
                category="food",
                shipping_type="free",
                source="direct_tracker",
                priority=5,
                last_price=20000,
                now=now_dt - timedelta(hours=6),
            )
            search_res = {
                "rCode": "0",
                "data": {"productData": [{
                    "productId": 445566,
                    "productName": "코멧 생수, 500ml, 20개",
                    "productPrice": 14000,
                    "isRocket": True,
                    "isFreeShipping": True,
                    "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=445566&itemId=99&vendorItemId=2222",
                }]},
            }
            push_deals._reset_search_api_budget()
            queue = []
            with patch.object(push_deals.coupang_api, "search_products", return_value=search_res), \
                 patch.object(push_deals, "_fetch_discovery_page", return_value=b""), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_flyer_queue"):
                res = push_deals.run_direct_coupang_price_tracker(
                    set(), db, category_rows=[], now_dt=now_dt, flyer_queue=queue,
                )
            self.assertEqual(res["recheck_matched"], 1)

    def test_collection_path_unblocking_fixes(self):
        from datetime import datetime, timedelta
        from types import SimpleNamespace
        import requests
        import deal_discovery

        # 1) Jirum accepts 이토랜드, viral '이토랜드 외 1 곳', and supplemental /trending/hot Coupang cards
        curation_html = b"""
        <a data-product-id="101" href="/products/101">\xec\x83\x9d\xec\x88\x98 \xc2\xb7 \xec\x9d\xb4\xed\x86\xa0\xeb\x9e\x9c\xeb\x93\x9c \xc2\xb7 1\xec\x8b\x9c\xea\xb0\x84\xec\xa0\x84</a>
        <a data-product-id="102" href="/products/102">\xeb\x9d\xbc\xeb\xa9\xb4 \xc2\xb7 \xec\x9d\xb4\xed\x86\xa0\xeb\x9e\x9c\xeb\x93\x9c \xec\x99\xb8 1 \xea\xb3\xb3 \xc2\xb7 1\xec\x8b\x9c\xea\xb0\x84\xec\xa0\x84</a>
        """
        trending_html = b"""
        <a data-product-id="103" href="/products/103">[\xec\xbf\xa0\xed\x8c\xa1] \xec\xb9\x98\xed\x86\xa0\xec\x8a\xa4 \xc2\xb7 \xeb\xbd\x90\xeb\xbf\x8c \xc2\xb7 10\xeb\xb6\x84\xec\xa0\x84</a>
        <a data-product-id="104" href="/products/104">[\xeb\x84\xa4\xec\x9d\xb4\xeb\xb2\x84] \xec\x9a\xb0\xec\x9c\xa0 \xc2\xb7 \xeb\xbd\x90\xeb\xbf\x8c \xc2\xb7 10\xeb\xb6\x84\xec\xa0\x84</a>
        """

        def _jirum_fetch(u: str) -> bytes:
            if "/curation/coupang" in u:
                return curation_html
            if "/trending/hot" in u:
                return trending_html
            return b""

        rows = deal_discovery.list_candidates("jirum", _jirum_fetch)
        self.assertEqual([(r["id"], r["origin"]) for r in rows], [
            ("jirum_101", "이토랜드"),
            ("jirum_102", "이토랜드"),
            ("jirum_103", "뽐뿌"),
        ])

        # 2) Afternoon check uses exact quote time (not the day label) and handles coupa.ng fallback anchor.
        cand_coupa = """
        <script type="application/ld+json">{"@type":"Product","offers":{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":9900,"seller":{"name":"쿠팡"}}}</script>
        <script type="application/ld+json">{"@type":"ItemPage","isBasedOn":"https://etoland.co.kr/b/hotdeal/1","datePublished":"2026-12-06T14:30:00+09:00"}</script>
        <a href="https://coupa.ng/cbTest1">쿠팡 바로가기</a>
        """.encode("utf-8")

        def _mk_chart(stamp: str, modified_at: str) -> bytes:
            return f"""
            <html><body><div>3주 평균</div>
            <script type="application/ld+json">{{
              "@type":"Product","sku":"778899-1122","name":"테스트 상품",
              "description":"({stamp} 기준)",
              "offers":{{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":9900}},
              "additionalProperty":[{{"name":"관측 평균가","value":"14,900원"}},{{"name":"배송","value":"로켓배송"}}]
            }}</script>
            <a data-lc-vendor-item-id="3344">쿠팡에서 보기</a>
            <script>window.__LC_PRODUCT__ = {{"product_id":"778899","item_id":"1122","vendor_item_id":"3344",
              "price":9900,"out_of_stock":false,"modified_at":"{modified_at}"}};</script>
            </body></html>
            """.encode("utf-8")

        now_afternoon = datetime(2026, 12, 6, 15, 0, tzinfo=deal_discovery.KST)

        def _fake_clean_coupa(u: str):
            if "coupa.ng/" in u:
                return ("https://www.coupang.com/vp/products/778899?itemId=1122&vendorItemId=3344", "778899")
            return (u, "")

        res_yest = deal_discovery.parse_candidate(
            "https://jirum-alarm.com/products/101",
            lambda u: cand_coupa if "jirum-alarm.com" in u else _mk_chart("12/5", "2026-12-06T14:40:00+09:00"),
            _fake_clean_coupa,
            now=now_afternoon,
        )
        self.assertEqual(res_yest["extracted_price"], 9900)
        res_old = deal_discovery.parse_candidate(
            "https://jirum-alarm.com/products/101",
            lambda u: cand_coupa if "jirum-alarm.com" in u else _mk_chart("12/3", "2026-12-03T15:00:00+09:00"),
            _fake_clean_coupa,
            now=now_afternoon,
        )
        self.assertEqual(res_old, {"skip_reason": "stale_quote"})

        # 3) clean_coupang_url resolves coupa.ng 302 Location & unquotes unsafelink
        hop_resp = SimpleNamespace(
            status_code=302,
            headers={"Location": "https://www.coupang.com/vp/products/556677?itemId=11&vendorItemId=22"},
        )
        with patch.object(push_deals.requests, "get", return_value=hop_resp):
            c_url, c_pid = push_deals.clean_coupang_url(
                "https://unsafelink.com/https%3A%2F%2Fcoupa.ng%2FcbTest1"
            )
        self.assertEqual(c_pid, "556677")
        self.assertEqual(c_url, "https://www.coupang.com/vp/products/556677?itemId=11&vendorItemId=22")

        # 4) parse_ruliweb_detail extracts link.coupang.com/a/... inside div.view_content
        ruli_html = """
        <html><body>
          <span class="subject_inner_text">[쿠팡] 코멧 칫솔</span>
          <div class="view_content"><a href="https://link.coupang.com/a/ruliShort1">구매링크</a></div>
        </body></html>
        """
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=ruli_html)):
            ruli_parsed = push_deals.parse_ruliweb_detail("https://bbs.ruliweb.com/market/board/1020/read/99")
        self.assertIsNotNone(ruli_parsed)
        self.assertEqual(ruli_parsed["coupang_url"], "https://link.coupang.com/a/ruliShort1")

        # 5) Coolenjoy strips ?sfl=... query strings & accepts 10h overnight post from yesterday
        cool_list = (
            '<a class="na-subject" href="https://coolenjoy.net/bbs/jirum/335?sfl=wr_subject&amp;stx=foo">[쿠팡] SSD 특가</a>'
            '<a class="na-subject" href="https://coolenjoy.net/bbs/jirum/336">[쿠팡플레이] 무료영화</a>'
        )
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, content=cool_list.encode("utf-8"))):
            c_rows = push_deals.collect_coolenjoy_deals()
        self.assertEqual([(r["id"], r["link"]) for r in c_rows], [("coolenjoy_335", "https://coolenjoy.net/bbs/jirum/335")])

        fixed_now = datetime(2026, 12, 6, 9, 30, tzinfo=push_deals.KST)
        yest_2330 = (fixed_now - timedelta(hours=10)).isoformat()
        cool_detail = (
            f'<div id="bo_v_info"><time datetime="{yest_2330}"></time></div>'
            '<div id="bo_v_title">[쿠팡] SSD 특가</div>'
            '<div id="bo_v_con"><a href="https://link.coupang.com/a/coolShort9">구매</a></div>'
        ).encode("utf-8")

        class _FakeDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now if tz else fixed_now.replace(tzinfo=None)

        with patch.object(push_deals, "datetime", _FakeDateTime), \
             patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, content=cool_detail)), \
             patch.object(push_deals, "clean_coupang_url", return_value=("https://www.coupang.com/vp/products/112233?itemId=1", "112233")):
            cool_parsed = push_deals.parse_coolenjoy_detail("https://coolenjoy.net/bbs/jirum/335")
        self.assertIsNotNone(cool_parsed)
        self.assertIn("112233", cool_parsed["coupang_url"])

        # 6) parse_ppomppu_detail falls back to m.ppomppu.co.kr on desktop Timeout
        m_html = (
            '<html><body><h4>제목</h4><div class="link-box">'
            '<a href="https://www.coupang.com/vp/products/334455?itemId=77">구매</a>'
            '</div><div class="board-contents">본문</div></body></html>'
        )
        with patch.object(push_deals.requests, "get", side_effect=[
            requests.Timeout("desktop timeout"),
            SimpleNamespace(status_code=200, text=m_html, headers={"content-type": "text/html; charset=utf-8"}, apparent_encoding="utf-8"),
        ]) as mock_pget, patch.object(push_deals.time, "sleep"), \
             patch.object(push_deals, "_fetch_ppomppu_comments", return_value=[]):
            pp_parsed = push_deals.parse_ppomppu_detail("https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=777888")
        self.assertEqual(mock_pget.call_count, 2)
        self.assertIn("m.ppomppu.co.kr/new/bbs_view.php", mock_pget.call_args_list[1][0][0])
        self.assertIsNotNone(pp_parsed)
        self.assertIn("334455", pp_parsed["coupang_url"])

    def test_order_winner_auto_seed_and_3pct_priority_ladder(self):
        import tempfile
        from datetime import datetime, timedelta
        from pathlib import Path
        from price_history import PriceHistoryDB

        now_dt = datetime(2026, 12, 6, 15, 0, tzinfo=push_deals.KST)

        # 1) At least 80% of HIGH_TICKET_IT_SEEDS are 3% non-IT categories
        non_it_seeds = [
            kw for kw, _ in push_deals.HIGH_TICKET_IT_SEEDS
            if push_deals.classify_deal_category(kw, "") != "it"
        ]
        self.assertGreaterEqual(len(non_it_seeds) / len(push_deals.HIGH_TICKET_IT_SEEDS), 0.80)

        with tempfile.TemporaryDirectory() as td:
            db = PriceHistoryDB(str(Path(td) / "order_winner.db"))
            orders_res = {
                "rCode": "0",
                "data": [
                    {"date": "20261205", "ctag": "6429602575", "productId": 6429602575, "productName": "웰빙헬스팜 명품 고운발 크림", "commissionRate": 3.0},
                    {"date": "20261205", "ctag": "6429602575", "productId": 6429602575, "productName": "웰빙헬스팜 명품 고운발 크림", "commissionRate": 3.0},
                    {"date": "20261205", "ctag": "6429602575", "productId": 6429602575, "productName": "웰빙헬스팜 명품 고운발 크림", "commissionRate": 3.0},
                    {"date": "20261205", "ctag": "6538464784", "productId": 7592628289, "productName": "[로켓프레시] 더미식 육즙새우교자 (냉동)", "commissionRate": 3.0},
                    {"date": "20261205", "ctag": "111000", "productId": 111000, "productName": "삼성전자 27인치 모니터", "commissionRate": 1.0},
                ],
            }

            def _fake_search(q: str, limit: int = 10, sub_id=None):
                if "고운발" in q:
                    return {"rCode": "0", "data": {"productData": [{
                        "productId": 6429602575, "productName": "웰빙헬스팜 명품 고운발 크림, 100ml, 1개",
                        "productPrice": 9890, "isRocket": True, "isFreeShipping": True,
                        "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=6429602575&itemId=11&vendorItemId=22",
                    }]}}
                if "새우교자" in q:
                    return {"rCode": "0", "data": {"productData": [{
                        "productId": 7592628289, "productName": "더미식 육즙새우교자, 315g, 4개",
                        "productPrice": 19800, "isRocket": True, "isFreeShipping": False,
                        "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=7592628289&itemId=33&vendorItemId=44",
                    }]}}
                if "락토핏" in q:
                    return {"rCode": "0", "data": {"productData": [{
                        "productId": 888001, "productName": "종근당 락토핏 골드 50포, 3통",
                        "productPrice": 28900, "isRocket": True, "isFreeShipping": True,
                        "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=888001&itemId=55&vendorItemId=66",
                    }]}}
                if "로보락" in q:
                    return {"rCode": "0", "data": {"productData": [{
                        "productId": 999001, "productName": "로보락 로봇청소기 S8",
                        "productPrice": 699000, "isRocket": True, "isFreeShipping": False,
                        "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=999001&itemId=77&vendorItemId=88",
                    }]}}
                return {"rCode": "0", "data": {"productData": []}}

            for idx, order in enumerate(orders_res["data"]):
                order.update(orderId=str(idx + 1), gmv=10_000)
            seen = set()
            obs_rows = []
            push_deals._reset_search_api_budget()
            with patch.object(push_deals.coupang_api, "get_order_report", return_value=orders_res), \
                 patch.object(push_deals.coupang_api, "get_cancel_report", return_value={"rCode": "0", "data": []}), \
                 patch.object(push_deals.coupang_api, "search_products", side_effect=_fake_search) as mock_search, \
                 patch.object(push_deals, "save_seen"):
                s1 = push_deals.sync_purchased_products_to_watchlist(seen, db, now_dt=now_dt, observed_rows=obs_rows)
            self.assertEqual(s1["candidates"], 3)
            self.assertEqual(s1["searched"], 2)
            self.assertEqual(s1["seeded"], 2)
            self.assertEqual(len(obs_rows), 2)
            # Ranked 3% repeat/3% orders ahead of 1% monitor
            searched_queries = [c.args[0] for c in mock_search.call_args_list]
            self.assertTrue(any("고운발" in q for q in searched_queries))
            self.assertTrue(any("새우교자" in q for q in searched_queries))
            self.assertFalse(any("모니터" in q for q in searched_queries))

            # Subsequent slot when all ordered pids are already priority>=8 -> 0 search calls
            only_seeded_orders = {
                "rCode": "0",
                "data": orders_res["data"][:4],
            }
            push_deals._reset_search_api_budget()
            with patch.object(push_deals.coupang_api, "get_order_report", return_value=only_seeded_orders), \
                 patch.object(push_deals.coupang_api, "get_cancel_report", return_value={"rCode": "0", "data": []}), \
                 patch.object(push_deals.coupang_api, "search_products") as mock_search_zero, \
                 patch.object(push_deals, "save_seen"):
                s2 = push_deals.sync_purchased_products_to_watchlist(seen, db, now_dt=now_dt + timedelta(hours=6))
            mock_search_zero.assert_not_called()
            self.assertEqual(s2["candidates"], 0)

            # Seed non-IT (priority=6) + IT (priority=4) and verify priority ladder: 9 > 6 > 4
            push_deals._reset_search_api_budget()
            with patch.object(push_deals.coupang_api, "search_products", side_effect=_fake_search), \
                 patch.object(push_deals, "HIGH_TICKET_SEED_DELAY_SEC", 0.0), \
                 patch.object(push_deals, "save_seen"):
                st = push_deals.run_high_ticket_seed_observe(
                    seen, db, now_dt=now_dt, seeds=(("종근당 락토핏 골드", 20_000), ("로보락 로봇청소기", 500_000)),
                )
            self.assertEqual(st["seeded"], 2)

            due = db.list_due_tracked_items(limit=10, now=now_dt)
            self.assertGreaterEqual(len(due), 4)
            self.assertEqual([int(r["priority"]) for r in due[:4]], [9, 9, 6, 4])
            self.assertEqual(due[0]["source"], "order_winner")

    def test_autonomous_v2_engines_patterns_and_diversity_mixer(self):
        import tempfile
        from datetime import datetime, timedelta
        from pathlib import Path
        from unittest.mock import patch
        from price_history import PriceHistoryDB, classify_broad_field, classify_unit_bucket, compute_effective_unit_metrics

        now_dt = datetime(2026, 12, 6, 14, 15, tzinfo=push_deals.KST)

        # 1) 14개 대분류 분류 + 쿠팡 카테고리 폴백 + 반려동물/가전 우선순위 검증
        self.assertEqual(classify_broad_field("설화수 윤조에센스 6세대 세트"), "beauty")
        self.assertEqual(classify_broad_field("레고 테크닉 포르쉐 911"), "hobby")
        self.assertEqual(classify_broad_field("지누스 그린티 메모리폼 매트리스"), "interior")
        self.assertEqual(classify_broad_field("로얄캐닌 인도어 고양이 사료 샴푸 겸용"), "pet")
        self.assertEqual(classify_broad_field("필립스 소닉케어 전동칫솔"), "it")
        self.assertEqual(classify_broad_field("이름모를신상품", coupang_category="자동차용품"), "car")
        self.assertEqual(classify_broad_field("퍼실 액체세제 의류용 2.7L"), "living")

        # 2) 동종 생필품 버킷 분류(모호한/이종 제외) 검증
        self.assertEqual(classify_unit_bucket("삼다수 무라벨 2L 12병", "per_100ml"), "water")
        self.assertEqual(classify_unit_bucket("트레비 탄산수 350ml 24캔", "per_100ml"), "sparkling_soda")
        self.assertEqual(classify_unit_bucket("코멧 물걸레 청소포 100매", "per_매"), "")
        self.assertEqual(classify_unit_bucket("베베앙 아기물티슈 100매 10팩", "per_매"), "wipes")

        with tempfile.TemporaryDirectory() as tmp:
            db = PriceHistoryDB(Path(tmp) / "test_v2.db")

            # 3) 패턴 C: 생수 표본 16종 구축(100ml당 70원~100원) -> 신규 생수 100ml당 40원 즉시 감지
            for i in range(16):
                price_i = 16800 + i * 300  # 24L 기준 100ml당 70~89원
                title_i = f"테스트생수{i} 2L 12병"
                um = compute_effective_unit_metrics(title_i, price_i)
                db.record_observation(
                    option_key=f"pid:9100{i}:iid:{i}",
                    product_id=f"9100{i}",
                    total_price=price_i,
                    sale_price=price_i,
                    shipping_type="wow_free",
                    category="food",
                    source="catbest_shadow",
                    metric_type=um["metric_type"],
                    metric_value=um["metric_value"],
                    unit_bucket="water",
                    now=now_dt - timedelta(days=1),
                )
            cheap_um = compute_effective_unit_metrics("가성비생수 2L 12병", 9600)  # 100ml당 40원
            anom = push_deals._evaluate_unit_price_anomaly(
                db, "가성비생수 2L 12병", 9600, cheap_um, "pid:99001:iid:1", now_dt=now_dt,
            )
            self.assertIsNotNone(anom)
            self.assertEqual(anom["source_override"], "unit_anomaly")
            self.assertGreaterEqual(anom["drop_pct"], 35)
            # 샘플 품목이나 6,000원 미만은 거부
            self.assertIsNone(
                push_deals._evaluate_unit_price_anomaly(
                    db, "생수 샘플 500ml 10병", 7000, compute_effective_unit_metrics("생수 500ml 10병", 7000), "pid:99002", now_dt=now_dt,
                )
            )
            self.assertIsNone(
                push_deals._evaluate_unit_price_anomaly(
                    db, "소량생수 2L 2병", 5000, compute_effective_unit_metrics("소량생수 2L 2병", 5000), "pid:99003", now_dt=now_dt,
                )
            )

            # 4) 패턴 D: 안정 정가 상품(15,000원+, 진폭 <= 1.25x)은 10~15%는 차단, 20%+·4,000원+ 돌파 시 verified_5d
            for d in range(1, 6):
                db.record_observation(
                    option_key="pid:88001:iid:1", product_id="88001",
                    total_price=30000 + (d % 2) * 1000, sale_price=30000 + (d % 2) * 1000,
                    shipping_type="wow_free", category="beauty", source="it_seed_shadow", now=now_dt - timedelta(days=d),
                )
            self.assertIsNone(
                push_deals._evaluate_direct_price_drop(db, "pid:88001:iid:1", "wow_free", 26900, "general", now_dt=now_dt)
            )
            self.assertIsNone(
                push_deals._evaluate_direct_price_drop(db, "pid:88001:iid:1", "wow_free", 25500, "general", now_dt=now_dt)
            )
            d_hit = push_deals._evaluate_direct_price_drop(db, "pid:88001:iid:1", "wow_free", 24000, "general", now_dt=now_dt)
            self.assertIsNotNone(d_hit)
            self.assertEqual(d_hit["tier"], "verified_5d")
            self.assertTrue(d_hit["is_new_low"])

            # 진폭이 큰 가격(15,000~35,000원) 상품은 패턴 D 제외
            for d, p in enumerate((15000, 35000, 30000, 30000, 30000), start=1):
                db.record_observation(
                    option_key="pid:88002:iid:1", product_id="88002",
                    total_price=p, sale_price=p, shipping_type="wow_free", category="living", now=now_dt - timedelta(days=d),
                )
            self.assertIsNone(
                push_deals._evaluate_direct_price_drop(db, "pid:88002:iid:1", "wow_free", 26000, "living", now_dt=now_dt)
            )

            # 5) 랭킹 기록·급등 감지 + 한국PC 골드박스/랭킹급등 0일차 당일 역검증
            r1 = db.record_and_detect_rank_surge(1010, "pid:77001:iid:1", "77001", rank=38, price=22000, now=now_dt - timedelta(hours=1))
            self.assertFalse(r1["has_category_history"])
            r2 = db.record_and_detect_rank_surge(1010, "pid:77001:iid:1", "77001", rank=5, price=15900, now=now_dt)
            self.assertEqual(r2["rank_delta"], 33)
            r3 = db.record_and_detect_rank_surge(1010, "pid:77002:iid:2", "77002", rank=12, price=39900, now=now_dt)
            self.assertTrue(r3["is_new_entry"] and r3["has_category_history"])

            gb_payload = {
                "rCode": "0",
                "data": [
                    {
                        "productId": 77111, "productName": "라로슈포제 시카플라스트 밤 B5+ 100ml",
                        "productPrice": 18900, "isRocket": True, "isFreeShipping": False, "categoryName": "뷰티",
                        "productUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF2356751&pageKey=77111&itemId=11&vendorItemId=22",
                    }
                ],
            }
            fake_chart = lambda pid, iid, vid, price, fetch, now=None: {
                "coupang_url": f"https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={vid}",
                "comparison_price": 26000, "observed_min": 18900, "review_count": 320, "rating_value": 4.8,
            }
            seen = set()
            q = []
            funnel = {}
            with patch.object(push_deals.coupang_api, "get_goldbox_products", return_value=gb_payload), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/shortGB771"), \
                 patch.object(push_deals, "register_tracked_link", return_value="https://hotpang-click.workers.dev/r/ignore"), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_flyer_queue"):
                gb_stat = push_deals.run_goldbox_autonomous_scan(
                    seen, db, q, funnel_by_source=funnel, now_dt=now_dt, baseline_lookup=fake_chart,
                )
            self.assertEqual(gb_stat["queued"], 1)
            self.assertEqual(q[0]["source"], "goldbox_auto")
            self.assertEqual(q[0]["broad_field"], "beauty")
            self.assertEqual(q[0]["deeplink"], "https://link.coupang.com/a/shortGB771")
            self.assertEqual(funnel["goldbox_auto"]["passed"], 1)

            rs_payload = {
                "rCode": "0",
                "data": [
                    {
                        "productId": 77002, "productName": "레고 테크닉 스포츠카 42161",
                        "productPrice": 39900, "isRocket": True, "isFreeShipping": False, "categoryName": "완구/취미",
                        "productUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF2356751&pageKey=77002&itemId=2&vendorItemId=3",
                    }
                ],
            }
            with patch.object(push_deals, "CATEGORY_BEST_SHADOW_IDS", (1010,)), \
                 patch.object(push_deals.coupang_api, "get_best_category_products", return_value=rs_payload), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/shortRS770"), \
                 patch.object(push_deals, "register_tracked_link", return_value="https://hotpang-click.workers.dev/r/ignore"), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_flyer_queue"):
                rs_stat = push_deals.run_rank_surge_cold_start_verify(
                    seen, db, q, funnel_by_source=funnel, now_dt=now_dt,
                    baseline_lookup=lambda pid, iid, vid, price, fetch, now=None: {
                        "coupang_url": f"https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={vid}",
                        "comparison_price": 55000, "observed_min": 39900, "review_count": 150, "rating_value": 4.9,
                    },
                )
            self.assertEqual(rs_stat["queued"], 1)
            self.assertEqual(q[-1]["source"], "rank_surge")
            self.assertEqual(q[-1]["broad_field"], "hobby")
            self.assertEqual(q[-1]["deeplink"], "https://link.coupang.com/a/shortRS770")

        # 6) 다양성 배합기(_select_diverse_flyer_batch): 4칸 중 동일 분야 최대 2칸 제한 & 부족 시 충원
        diverse_q = [
            {"product_id": "1", "clean_title": "삼다수 2L", "broad_field": "food", "discount_rate": 40, "queued_at": 1},
            {"product_id": "2", "clean_title": "진라면 20봉", "broad_field": "food", "discount_rate": 35, "queued_at": 2},
            {"product_id": "3", "clean_title": "햇반 24개", "broad_field": "food", "discount_rate": 30, "queued_at": 3},
            {"product_id": "4", "clean_title": "닥터지 크림", "broad_field": "beauty", "discount_rate": 25, "queued_at": 4},
            {"product_id": "5", "clean_title": "필립스 칫솔", "broad_field": "it", "discount_rate": 20, "queued_at": 5},
        ]
        picked = push_deals._select_diverse_flyer_batch(diverse_q, 4)
        self.assertEqual([p["product_id"] for p in picked], ["1", "2", "4", "5"])
        only_food = diverse_q[:3] + [{"product_id": "6", "clean_title": "비비고 만두", "broad_field": "food", "discount_rate": 28, "queued_at": 6}]
        self.assertEqual(len(push_deals._select_diverse_flyer_batch(only_food, 4)), 4)

    def test_autonomous_engine_v2_audit_hardening(self):
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        import deal_discovery
        import flyer_renderer
        from price_history import PriceHistoryDB, classify_unit_bucket, compute_effective_unit_metrics

        kst = timezone(timedelta(hours=9))
        now_dt = datetime(2026, 12, 6, 19, 30, tzinfo=kst)

        # 1) 종이컵·주방저울 등 비소모품/기기 단위가격 및 버킷 오분류 차단
        self.assertEqual(classify_unit_bucket("스파클 종이컵 185ml", "per_100ml"), "")
        cup_um = compute_effective_unit_metrics("스파클 종이컵 185ml, 100개", 3900)
        self.assertNotEqual(cup_um.get("metric_type"), "per_100ml")
        self.assertEqual(compute_effective_unit_metrics("홈플래닛 스테인레스 디지털 주방저울 1kg", 12900), {})

        with tempfile.TemporaryDirectory() as tmp:
            db = PriceHistoryDB(Path(tmp) / "audit_v2.db")

            # 2) 최초 스캔 회차 내 2~5위 자기오염 차단 (t0 내 모든 상품 has_category_history == False)
            t0 = now_dt - timedelta(minutes=20)
            for rk in range(1, 6):
                r_init = db.record_and_detect_rank_surge(
                    1013, f"pid:5100{rk}:iid:{rk}", f"5100{rk}", rank=rk, price=10000, now=t0,
                )
                self.assertFalse(r_init["has_category_history"])
                self.assertEqual(r_init["rank_delta"], 0)
            r_later = db.record_and_detect_rank_surge(
                1013, "pid:51999:iid:9", "51999", rank=3, price=9900, now=t0 + timedelta(minutes=10),
            )
            self.assertTrue(r_later["has_category_history"] and r_later["is_new_entry"])

            # 3) lookup_api_verified_chart_baseline: 최신 API 할인가 != 구 로우차트 가격 허용 & vid 불일치 거부
            stamp = (now_dt - timedelta(days=3)).strftime("%m/%d")
            chart_html = (
                '<html><body>3주 평균'
                '<a data-lc-vendor-item-id="22222">쿠팡에서 보기</a>'
                '<script type="application/ld+json">{"@type":"Product","sku":"8609383737-24969418996",'
                f'"name":"씨그램 레몬 무라벨, 350ml, 24개","description":"({stamp} 기준)",'
                '"offers":{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":"14900"},'
                '"aggregateRating":{"reviewCount":"25180","ratingValue":"5.0"},'
                '"additionalProperty":[{"name":"관측 평균가","value":"13,900원"},'
                '{"name":"관측 최저가","value":"9,900원"},{"name":"관측 최고가","value":"15,900원"},'
                '{"name":"배송","value":"로켓배송"}]}</script></body></html>'
            )
            ok_chart = deal_discovery.lookup_api_verified_chart_baseline(
                "8609383737", "24969418996", "22222", 9900, lambda _u: chart_html, now=now_dt,
            )
            self.assertTrue(ok_chart.get("coupang_url"))
            self.assertEqual(ok_chart.get("comparison_price"), 13900)
            bad_vid = deal_discovery.lookup_api_verified_chart_baseline(
                "8609383737", "24969418996", "99999", 9900, lambda _u: chart_html, now=now_dt,
            )
            self.assertEqual(bad_vid.get("skip_reason"), "unverified_option")

            # 4) 골드박스: 옵션 규격(extracted_title) 보강, 이용권 스킵, comparison_label=3주 평균
            gb_payload = {
                "rCode": "0",
                "data": [
                    {
                        "productId": 77991, "productName": "★한정수량★ [A].소인 종일권",
                        "productPrice": 32000, "isRocket": False, "isFreeShipping": True, "categoryName": "국내여행",
                        "productUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF2356751&pageKey=77991&itemId=11&vendorItemId=21",
                    },
                    {
                        "productId": 8609383737, "productName": "씨그램 레몬 무라벨",
                        "productPrice": 9900, "isRocket": True, "isFreeShipping": False, "categoryName": "식품",
                        "productUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF2356751&pageKey=8609383737&itemId=24969418996&vendorItemId=22222",
                    },
                ],
            }
            seen = set()
            q = []
            with patch.object(push_deals.coupang_api, "get_goldbox_products", return_value=gb_payload), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/shortC86"), \
                 patch.object(push_deals, "register_tracked_link", return_value="https://hotpang-click.workers.dev/r/ignore"), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_flyer_queue"):
                gb_res = push_deals.run_goldbox_autonomous_scan(
                    seen, db, q, now_dt=now_dt, baseline_lookup=lambda pid, iid, vid, p, f, now=None: ok_chart,
                )
            self.assertEqual(gb_res["found"], 1)
            self.assertEqual(len(q), 1)
            self.assertIn("350ml", q[0]["clean_title"])
            self.assertTrue(q[0]["unit_info"])
            self.assertEqual(q[0]["comparison_label"], "3주 평균")
            cap_gb, _ = flyer_renderer.format_flyer_caption_and_buttons(q, include_bot_footer=True)
            self.assertIn("3주 평균", cap_gb)
            self.assertNotIn("정상가", cap_gb)

            # 5) direct_tracker vs unit_anomaly 퍼널 passed 중복 집계 방지 & 사후 가격갱신 출처 등록
            self.assertEqual(
                push_deals._COUPANG_API_PRICE_REFRESH_SOURCES,
                {"direct_tracker", "goldbox_auto", "rank_surge", "unit_anomaly"},
            )
            for i in range(16):
                price_i = 16800 + i * 300
                title_i = f"표본생수{i} 2L 12병"
                um = compute_effective_unit_metrics(title_i, price_i)
                db.record_observation(
                    option_key=f"pid:9200{i}:iid:{i}", product_id=f"9200{i}",
                    total_price=price_i, sale_price=price_i, shipping_type="wow_free",
                    category="food", source="catbest_shadow",
                    metric_type=um["metric_type"], metric_value=um["metric_value"],
                    unit_bucket="water", now=now_dt - timedelta(days=1),
                )
            cat_rows = [{
                "productId": 99009, "productName": "신규생수 2L 12병", "productPrice": 9600,
                "isRocket": True, "isFreeShipping": False, "categoryName": "로켓프레시",
                "productUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF2356751&pageKey=99009&itemId=1&vendorItemId=9",
            }]
            funnel_out = {}
            q2 = []
            with patch.object(push_deals, "ENABLE_UNIT_ANOMALY_DETECTOR", True), \
                 patch.object(push_deals, "DIRECT_TRACKER_RECHECK_PER_SLOT", 0), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/shortUA9"), \
                 patch.object(push_deals, "register_tracked_link", return_value="https://hotpang-click.workers.dev/r/ignore"), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_flyer_queue"):
                push_deals.run_direct_coupang_price_tracker(
                    set(), db, funnel_by_source=funnel_out, now_dt=now_dt, category_rows=cat_rows, flyer_queue=q2,
                )
            self.assertEqual(funnel_out.get("unit_anomaly", {}).get("passed"), 1)
            self.assertEqual(funnel_out.get("direct_tracker", {}).get("passed", 0), 0)

    def test_autonomous_v3_sync_demand_pb_and_user_watch(self):
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from price_history import PriceHistoryDB, compute_effective_unit_metrics

        kst = timezone(timedelta(hours=9))
        now_dt = datetime(2026, 12, 6, 19, 30, tzinfo=kst)

        with tempfile.TemporaryDirectory() as tmp:
            kr_db = PriceHistoryDB(Path(tmp) / "kr.db")
            gha_db = PriceHistoryDB(Path(tmp) / "gha.db")

            # 1) KR PC -> D1 -> GHA 기준선 + 생필품 단가 표본 교차 동기화
            push_deals._seed_chart_baseline_if_empty(
                kr_db,
                "pid:61001:vid:11",
                "61001",
                "wow_free",
                "beauty",
                {},
                "",
                {"comparison_price": 30000, "observed_min": 24000},
                now_dt,
            )
            for i in range(16):
                price_i = 16800 + i * 300
                um = compute_effective_unit_metrics(f"표본생수{i} 2L 12병", price_i)
                kr_db.record_observation(
                    option_key=f"pid:6200{i}:iid:{i}",
                    product_id=f"6200{i}",
                    total_price=price_i,
                    sale_price=price_i,
                    shipping_type="wow_free",
                    category="food",
                    source="catbest_shadow",
                    metric_type=um["metric_type"],
                    metric_value=um["metric_value"],
                    unit_bucket="water",
                    now=now_dt - timedelta(days=1),
                )

            exported = kr_db.export_sync_payload(now=now_dt)
            self.assertIn("pid:61001:vid:11", exported["baselines"])
            self.assertEqual(len(exported["unit_samples"]), 16)

            imported = gha_db.import_sync_payload(exported, now=now_dt)
            self.assertEqual(imported["baselines_imported"], 1)
            self.assertEqual(imported["unit_samples_imported"], 16)

            # GHA DB가 0일차에도 곧바로 verified_5d 및 unit_anomaly를 감지
            drop_gha = push_deals._evaluate_direct_price_drop(
                gha_db, "pid:61001:vid:11", "wow_free", 22500, "beauty", now_dt=now_dt,
            )
            self.assertIsNotNone(drop_gha)
            self.assertEqual(drop_gha["tier"], "verified_5d")
            u_stats = gha_db.get_unit_bucket_stats("water", "per_100ml", days=30, min_samples=15, now=now_dt)
            self.assertIsNotNone(u_stats)
            self.assertEqual(u_stats["sample_count"], 16)

            # 2) 수요 기반 시드 선택 & 3슬롯 PB/수요 순환(검색 API 호출 추가 0건)
            pick = push_deals._select_demand_weighted_seed(
                push_deals.HIGH_TICKET_IT_SEEDS,
                5,
                {"beauty": 5, "food": 3},
                {"food": 12},
            )
            self.assertIsNotNone(pick)
            self.assertEqual(push_deals.classify_broad_field(pick[0]), "beauty")

            # slot_num=1 -> (dt.toordinal()*48 + 1) % 3 검증
            t_pb = datetime(2026, 12, 6, 0, 0, tzinfo=kst)
            base_idx = t_pb.toordinal() * 48
            pb_hour = ((3 - (base_idx % 3)) % 3)
            dt_pb = t_pb + timedelta(minutes=30 * pb_hour)
            dt_dm = t_pb + timedelta(minutes=30 * ((pb_hour + 1) % 3))

            searched_kws_pb: List[str] = []
            def _fake_pb_search(kw, limit=5, sub_id=None):
                searched_kws_pb.append(kw)
                return {
                    "rCode": "0",
                    "data": [
                        {
                            "productId": 63000 + j,
                            "productName": f"{kw} 세트 2L 6개 {j}",
                            "productPrice": 25000 + j * 1000,
                            "isRocket": True,
                            "isFreeShipping": False,
                            "productUrl": f"https://link.coupang.com/re/AFFSDP?pageKey={63000 + j}&itemId={j+1}&vendorItemId={j+10}",
                        }
                        for j in range(4)
                    ],
                }

            with patch.object(push_deals.coupang_api, "search_products", side_effect=_fake_pb_search), \
                 patch.object(push_deals, "save_seen"):
                push_deals._reset_search_api_budget()
                res_pb = push_deals.run_high_ticket_seed_observe(
                    set(), gha_db, now_dt=dt_pb, alerts_cache=[], user_stats={"demand_by_field": {"beauty": 5}, "supply_48h_by_field": {}},
                )
                self.assertEqual(len(searched_kws_pb), 2)
                self.assertEqual(searched_kws_pb[0], push_deals.COUPANG_PB_SEEDS[((dt_pb.toordinal() * 48 + dt_pb.hour * 2 + dt_pb.minute // 30) // 3) % len(push_deals.COUPANG_PB_SEEDS)][0])
                self.assertGreaterEqual(res_pb["seeded"], 4)

                searched_kws_dm: List[str] = []
                with patch.object(push_deals.coupang_api, "search_products", side_effect=lambda kw, **k: (searched_kws_dm.append(kw), {"rCode": "0", "data": []})[1]):
                    push_deals._reset_search_api_budget()
                    push_deals.run_high_ticket_seed_observe(
                        set(), gha_db, now_dt=dt_dm, alerts_cache=[], user_stats={"demand_by_field": {"beauty": 6, "food": 2}, "supply_48h_by_field": {"food": 10}},
                    )
                self.assertEqual(len(searched_kws_dm), 2)
                self.assertEqual(push_deals.classify_broad_field(searched_kws_dm[0]), "beauty")

            # 3) 쿠팡 PB 판별 정확도 + 카테고리 베스트 PB 우선순위 부스트
            for ok_t in ("탐사수 무라벨 2L 12병", "곰곰 닭가슴살 1kg", "코멧 순백 3겹 30롤", "홈플래닛 멀티탭 4구", "Bebeen 120 유아물티슈"):
                self.assertTrue(push_deals.is_coupang_pb_product(ok_t), ok_t)
            for no_t in ("우주탐사 레고 세트", "곰곰이 생각해보니"):
                self.assertFalse(push_deals.is_coupang_pb_product(no_t), no_t)

            cb_pb = {
                "rCode": "0",
                "data": [{
                    "productId": 64001, "productName": "코멧 순백 3겹 롤화장지 30m 30롤", "productPrice": 11900,
                    "isRocket": True, "isFreeShipping": False, "categoryName": "생활용품", "keyword": "생활용품", "rank": 1,
                    "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=64001&itemId=1&vendorItemId=2",
                }],
            }
            with patch.object(push_deals, "CATEGORY_BEST_SHADOW_IDS", (1013,)), \
                 patch.object(push_deals.coupang_api, "get_best_category_products", return_value=cb_pb), \
                 patch.object(push_deals, "save_seen"):
                push_deals.run_category_best_shadow_observe(set(), gha_db, now_dt=now_dt)
            with gha_db._connect() as conn:
                pb_wl = conn.execute("SELECT priority FROM tracked_watchlist WHERE product_id = '64001'").fetchone()
            self.assertEqual(int(pb_wl["priority"]), 5)

            # 4) 유저 opt:/pid: 알림 priority=10 승격/편입 & 목표가 도달 시 즉시 DM 발송
            watch_db = PriceHistoryDB(Path(tmp) / "watch.db")
            watch_db.upsert_tracked_item(
                "pid:65001:vid:11", "65001", "기존 상품", "기존 상품",
                category="it", priority=2, last_price=50000, now=now_dt - timedelta(hours=5),
            )
            alerts = [
                {"chat_id": "u1", "keyword": "opt:pid:65001:vid:11", "keyword_norm": "opt:pid:65001:vid:11", "max_price": 0, "min_discount": 0, "exclude_terms": "", "paused": 0, "quiet_night": 1},
                {"chat_id": "u2", "keyword": "pid:65002", "keyword_norm": "pid:65002", "max_price": 18000, "min_discount": 0, "exclude_terms": "", "paused": 0, "quiet_night": 0},
            ]
            d1_links = {
                "65002": {"source": "arca", "title": "알림 대상 65002 상품", "sale_price": 19900, "option_key": "pid:65002:vid:22"}
            }
            with patch.object(push_deals, "lookup_link_sources_by_product_ids", return_value=d1_links):
                w_res = push_deals.sync_user_watch_alerts_to_watchlist(watch_db, alerts, now_dt=now_dt)
            self.assertEqual(w_res["promoted"], 1)
            self.assertEqual(w_res["enrolled"], 1)
            due = watch_db.list_due_tracked_items(limit=2, min_recheck_hours=2, now=now_dt)
            self.assertTrue(all(int(d["priority"]) == 10 for d in due))

            # 재조회에서 65002가 목표가 18,000원 이하(17,500원 -> 일반 채널 기준 15% 미달)로 떨어지면 유저 DM 즉시 발송
            dm_sent: List[Dict[str, Any]] = []
            recheck_res = {
                "rCode": "0",
                "data": {"productData": [{
                    "productId": 65002, "productName": "알림 대상 65002 상품", "productPrice": 17500,
                    "isRocket": True, "isFreeShipping": False,
                    "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=65002&itemId=1&vendorItemId=22",
                }]},
            }
            with patch.object(push_deals.coupang_api, "search_products", return_value=recheck_res), \
                 patch.object(push_deals, "lookup_link_sources_by_product_ids", return_value=d1_links), \
                 patch.object(push_deals, "notify_keyword_subscribers", side_effect=lambda meta, **k: (dm_sent.append(meta), 1)[1]), \
                 patch.object(push_deals, "save_seen"):
                push_deals._reset_search_api_budget()
                push_deals.run_direct_coupang_price_tracker(
                    set(), watch_db, alerts_cache=alerts, now_dt=now_dt, category_rows=[], flyer_queue=[],
                )
            self.assertTrue(any(m.get("product_id") == "65002" and int(m.get("sale_price", 0)) == 17500 for m in dm_sent))

    def test_autonomous_v3_trap_guards_and_classifications(self):
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from price_history import (
            PriceHistoryDB,
            classify_broad_field,
            classify_deal_category,
            classify_unit_bucket,
            compute_effective_unit_metrics,
        )

        kst = timezone(timedelta(hours=9))
        now_dt = datetime(2026, 12, 6, 20, 0, tzinfo=kst)

        with tempfile.TemporaryDirectory() as tmpdir:
            db = PriceHistoryDB(str(Path(tmpdir) / "trap_guard.db"))
            opt_gap = "pid:77001:iid:1"
            # 17,000(15%↓)은 상향 기준(20%) 미달로 차단, 16,000(20%↓)도 과거 최저가 대비 +14.3% 비싸면 차단
            for idx, p in enumerate([14000, 20000, 20000, 20000, 20000, 20000, 21000], start=1):
                db.record_observation(
                    opt_gap, "77001", p, p, shipping_type="wow_free", category="living",
                    now=now_dt - timedelta(days=idx),
                )
            self.assertIsNone(
                push_deals._evaluate_direct_price_drop(db, opt_gap, "wow_free", 17000, "living", now_dt=now_dt)
            )
            self.assertIsNone(
                push_deals._evaluate_direct_price_drop(db, opt_gap, "wow_free", 16000, "living", now_dt=now_dt)
            )

            opt_near = "pid:77002:iid:2"
            # min=15,600, median=20,000 -> 16,000(20%↓)은 30일 최저가 +2.6% 근접이므로 통과
            for idx, p in enumerate([15600, 20000, 20000, 20000, 20000, 20000, 21000], start=1):
                db.record_observation(
                    opt_near, "77002", p, p, shipping_type="wow_free", category="living",
                    now=now_dt - timedelta(days=idx),
                )
            ok_near = push_deals._evaluate_direct_price_drop(db, opt_near, "wow_free", 16000, "living", now_dt=now_dt)
            self.assertIsNotNone(ok_near)

            # 신규 카테고리 최초 스캔 시 rank_delta=0 및 is_surge=False 보장
            first_scan = db.record_and_detect_rank_surge(1015, "pid:77003:iid:3", "77003", rank=5, price=9900, now=now_dt)
            self.assertFalse(first_scan["has_category_history"])
            self.assertEqual(first_scan["rank_delta"], 0)
            self.assertFalse(bool(first_scan["has_category_history"]) and (first_scan["is_new_entry"] or first_scan["rank_delta"] >= 25))

        self.assertEqual(classify_deal_category("샤오미 Xiaomi 미밴드 11 스마트밴드, 미드나이트 블랙"), "it")
        self.assertEqual(classify_broad_field("샤오미 Xiaomi 미밴드 11 스마트밴드, 미드나이트 블랙"), "it")
        unit_info = compute_effective_unit_metrics("석수 무라벨, 2L, 12개", 6760)
        self.assertEqual(unit_info.get("metric_type"), "per_100ml")
        self.assertEqual(classify_unit_bucket("석수 무라벨, 2L, 12개", unit_info.get("metric_type", "")), "water")

    def test_closed_detection_arca_ppomppu_jirum_clien_and_gha_skip(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        arca_search_html = """
        <div class="vrow hybrid"><div class="vrow-top">
          <a class="title hybrid-title" href="/b/hotdeal/190960872">종료 상품 <span class="comment-count">[2]</span></a>
          <span class="deal-close"></span>
        </div></div>
        <div class="vrow hybrid"><div class="vrow-top">
          <a class="title hybrid-title" href="/b/hotdeal/190960999">쿠팡 생수 2L 12병 <span class="comment-count">[1]</span></a>
        </div></div>
        """
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=arca_search_html, headers={})):
            found_arca = push_deals.collect_arcalive_deals()
        arca_ids = [d["id"] for d in found_arca]
        self.assertNotIn("arca_190960872", arca_ids)
        self.assertIn("arca_190960999", arca_ids)

        arca_closed_html = '<div class="title-row"><div class="title close-deal">뿌셔뿌셔</div></div>'
        arca_open_html = '<div class="title-row"><div class="title">뿌셔뿌셔</div></div>'
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=arca_closed_html, headers={})):
            self.assertIsNone(push_deals.parse_arcalive_detail("https://arca.live/b/hotdeal/191372440"))
            self.assertTrue(push_deals._is_source_post_closed("arca", "https://arca.live/b/hotdeal/191372440"))
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=arca_open_html, headers={})):
            self.assertFalse(push_deals._is_source_post_closed("arca", "https://arca.live/b/hotdeal/191396922"))

        pp_closed = '<div id="topTitle"><div class="topTitle-title"><h1>물티슈</h1></div></div><div id="header_box"><span class="top_cmt">품절 / 종결 / 취소된 게시물입니다.</span></div>'
        pp_open = '<div id="topTitle"><div class="topTitle-title"><h1>물티슈</h1></div></div><div id="header_box"></div>'
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=pp_closed, headers={"content-type": "text/html; charset=euc-kr"})):
            self.assertTrue(push_deals._is_source_post_closed("ppomppu", "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=754248"))
            self.assertIsNone(push_deals.parse_ppomppu_detail("https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=754248"))
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=pp_open, headers={"content-type": "text/html; charset=euc-kr"})):
            self.assertFalse(push_deals._is_source_post_closed("ppomppu", "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=754387"))

        jirum_disc = '<script type="application/ld+json">{"@type":"Product","offers":{"availability":"https://schema.org/Discontinued"}}</script><h1>테스트</h1>'
        jirum_rsc = '<h1>테스트</h1><script>self.__next_f.push([1,"{\\"id\\":\\"41983072\\",\\"isHot\\":false,\\"isEnd\\":true}"])</script>'
        jirum_other_ended = '<h1>테스트</h1><script>self.__next_f.push([1,"{\\"id\\":\\"99999999\\",\\"isEnd\\":true},{\\"id\\":\\"41983072\\",\\"isEnd\\":false}"])</script>'
        clien_closed = '<h3 class="post_subject"><span class="post_soldout">품절</span> 테스트 특가</h3>'
        for src, url, html in [
            ("jirum", "https://jirum-alarm.com/products/42131483", jirum_disc),
            ("jirum", "https://jirum-alarm.com/products/41983072", jirum_rsc),
            ("clien", "https://www.clien.net/service/board/jirum/19302792", clien_closed),
        ]:
            with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=html, headers={})):
                self.assertTrue(push_deals._is_source_post_closed(src, url), src)
        with patch.object(push_deals.requests, "get", return_value=SimpleNamespace(status_code=200, text=jirum_other_ended, headers={})):
            self.assertFalse(push_deals._is_source_post_closed("jirum", "https://jirum-alarm.com/products/41983072"))

        # GHA 환경에서는 해외 IP 차단 출처(arca/fmkorea/jirum/coolenjoy) 요청과 last_checked_at 덮어쓰기를 모두 건너뜀
        gha_post = {"message_id": 701, "items": [{"source": "arca", "source_url": "https://arca.live/b/hotdeal/1", "product_id": "1"}]}
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
             patch.object(push_deals, "fetch_active_posted_messages", return_value=[gha_post]), \
             patch.object(push_deals.requests, "get") as mock_req, \
             patch.object(push_deals, "update_posted_message") as mock_upd:
            self.assertEqual(push_deals.check_and_mark_closed_posts(), 0)
            mock_req.assert_not_called()
            mock_upd.assert_not_called()

    def test_seed_rotation_no_mod3_lock_exclusions_and_pb_accuracy(self):
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from unittest.mock import patch
        from price_history import PriceHistoryDB, classify_broad_field

        # 1) 80/80 시드 전부 non-'general' 분류 보장
        for kw, _ in push_deals.HIGH_TICKET_IT_SEEDS:
            self.assertNotEqual(classify_broad_field(kw), "general", kw)

        # 2) 자기차단 시드 예외 + 실제 리퍼 차단
        for seed_kw, title in [
            ("브리타 막스트라 필터", "브리타 막스트라 플러스 필터 6입"),
            ("앤커 보조배터리", "앤커 맥고 보조배터리 10000mAh"),
            ("아디다스 슬리퍼", "아디다스 아딜렛 아쿠아 슬리퍼"),
            ("홈플래닛 고속충전기", "홈플래닛 PD 65W 고속충전기"),
        ]:
            self.assertFalse(push_deals._is_excluded_autonomous_title(title, seed_kw), title)
        self.assertFalse(push_deals._is_excluded_autonomous_title("아디다스 아딜렛 슬리퍼", ""))
        self.assertTrue(push_deals._is_excluded_autonomous_title("아이폰 15 리퍼 S급", ""))
        self.assertTrue(push_deals._is_excluded_autonomous_title("공기청정기 호환 교체용 필터", ""))

        # 3) 1,000슬롯 회전에서 80/80 시드 도달, 부족 분야 3종 균등 순환, user_kws <= 1/3 슬롯 캡 확인
        kst = timezone(timedelta(hours=9))
        base_dt = datetime(2026, 12, 6, 0, 0, tzinfo=kst)
        alerts_3 = [{"keyword": k, "paused": 0} for k in ("닌텐도스위치2", "플레이스테이션5", "우들 키즈워치")]
        u_stats = {"demand_by_field": {"beauty": 4, "hobby": 4, "interior": 4}, "supply_48h_by_field": {"food": 10}}
        seed_hit: Set[str] = set()
        dw_fields: Dict[str, int] = {}
        user_kw_slots = 0

        with tempfile.TemporaryDirectory() as tmp:
            db = PriceHistoryDB(Path(tmp) / "rot.db")
            with patch.object(push_deals, "HIGH_TICKET_SEED_DELAY_SEC", 0.0), \
                 patch.object(push_deals, "save_seen"):
                for step in range(1000):
                    dt = base_dt + timedelta(minutes=30 * step)
                    slot_queries: List[str] = []
                    push_deals._reset_search_api_budget()
                    with patch.object(
                        push_deals.coupang_api, "search_products",
                        side_effect=lambda q, **k: (slot_queries.append(q), {"rCode": "0", "data": []})[1],
                    ):
                        push_deals.run_high_ticket_seed_observe(
                            set(), db, now_dt=dt, alerts_cache=alerts_3, user_stats=u_stats,
                        )
                    for q in slot_queries:
                        seed_hit.add(q)
                    if len(slot_queries) >= 2 and slot_queries[1] in ("닌텐도스위치2", "플레이스테이션5", "우들 키즈워치"):
                        user_kw_slots += 1
                    slot_idx = dt.toordinal() * 48 + dt.hour * 2 + dt.minute // 30
                    if slot_idx % 3 == 1 and slot_queries:
                        bf = classify_broad_field(slot_queries[0])
                        dw_fields[bf] = dw_fields.get(bf, 0) + 1

            expected_seeds = {kw for kw, _ in push_deals.HIGH_TICKET_IT_SEEDS}
            self.assertEqual(seed_hit & expected_seeds, expected_seeds)
            self.assertLessEqual(user_kw_slots, 340)
            for f in ("beauty", "hobby", "interior"):
                self.assertGreater(dw_fields.get(f, 0), 80, dw_fields)

            # 4) PB 쿼리에서 비PB 상품(석수)은 it_seed_shadow로만 저장
            t_pb = datetime(2026, 12, 6, 0, 0, tzinfo=kst)
            pb_slot = ((3 - ((t_pb.toordinal() * 48) % 3)) % 3)
            dt_pb = t_pb + timedelta(minutes=30 * pb_slot)
            non_pb_res = {
                "rCode": "0",
                "data": [{
                    "productId": 78001, "productName": "석수 무라벨, 2L, 12개", "productPrice": 25900,
                    "isRocket": True, "isFreeShipping": True,
                    "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=78001&itemId=1&vendorItemId=2",
                }],
            }
            push_deals._reset_search_api_budget()
            with patch.object(push_deals.coupang_api, "search_products", return_value=non_pb_res), \
                 patch.object(push_deals, "save_seen"):
                push_deals.run_high_ticket_seed_observe(set(), db, now_dt=dt_pb, alerts_cache=[])
            with db._connect() as conn:
                src_row = conn.execute("SELECT source FROM price_observations WHERE product_id = '78001'").fetchone()
            self.assertEqual(src_row["source"], "it_seed_shadow")

    def test_audit_fixes_container_bounds_click_tracker_funnel_goldbox_offset(self):
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from unittest.mock import patch
        import click_tracker
        from price_history import PriceHistoryDB, compute_effective_unit_metrics, is_valid_unit_bucket_value

        # 1) 비소모품 용기(물약병) ml 오파싱 차단
        bottle_u = compute_effective_unit_metrics("신도공업 일회용 물약병 12ml, 100개", 5400)
        self.assertNotEqual(bottle_u.get("metric_type"), "per_100ml")
        self.assertFalse(is_valid_unit_bucket_value("water", "per_100ml", 5237.84))
        self.assertTrue(is_valid_unit_bucket_value("water", "per_100ml", 35.0))

        # 2) 오염 표본 9055230703 차단 & d1_sync 재수출 방지
        kst = timezone(timedelta(hours=9))
        now_dt = datetime(2026, 12, 6, 21, 0, tzinfo=kst)
        with tempfile.TemporaryDirectory() as tmp:
            db = PriceHistoryDB(Path(tmp) / "sync_guard.db")
            db.record_observation(
                "pid:9055230703:vid:1", "9055230703", 9690, 9690,
                shipping_type="wow_free", metric_type="per_100ml", metric_value=5237.84,
                unit_bucket="water", source="catbest_shadow", now=now_dt,
            )
            db.record_observation(
                "pid:9055230704:vid:2", "9055230704", 7200, 7200,
                shipping_type="wow_free", metric_type="per_100ml", metric_value=30.0,
                unit_bucket="water", source="d1_sync", now=now_dt,
            )
            imp_bad = db.import_sync_payload({
                "unit_samples": {
                    "water|pid:9055230703:vid:1": {
                        "ok": "pid:9055230703:vid:1", "pid": "9055230703",
                        "d": now_dt.strftime("%Y-%m-%d"), "st": "wow_free", "p": 9690,
                        "mt": "per_100ml", "mv": 5237.84, "ub": "water", "ts": now_dt.isoformat(),
                    }
                }
            }, now=now_dt)
            self.assertEqual(imp_bad["unit_samples_imported"], 0)
            exp = db.export_sync_payload(now=now_dt)
            self.assertEqual(exp["unit_samples"], {})

            # 3) is_catbest -> direct_tracker 퍼널 사유 미오염
            funnel = {}
            with patch.object(push_deals, "DIRECT_TRACKER_RECHECK_PER_SLOT", 0), \
                 patch.object(push_deals, "save_seen"):
                push_deals.run_direct_coupang_price_tracker(
                    set(), db, funnel_by_source=funnel, now_dt=now_dt,
                    category_rows=[{
                        "productId": 88001, "productName": "샘플 과자 500g", "productPrice": 5000,
                        "isRocket": True, "isFreeShipping": True,
                        "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=88001&itemId=1&vendorItemId=2",
                    }],
                    flyer_queue=[],
                )
            self.assertEqual(funnel.get("direct_tracker", {}).get("reasons", {}), {})

            # 4) 골드박스 슬롯 오프셋 회전 (11~20번 상품 도달)
            gb_rows = [
                {
                    "productId": 91000 + i, "productName": f"골드박스 생필품 {i}", "productPrice": 15000,
                    "isRocket": True, "isFreeShipping": True,
                    "productUrl": f"https://link.coupang.com/re/AFFSDP?pageKey={91000 + i}&itemId={i}&vendorItemId={i}",
                }
                for i in range(20)
            ]
            probed_h0: List[str] = []
            probed_h2: List[str] = []
            with patch.object(push_deals.coupang_api, "get_goldbox_products", return_value={"rCode": "0", "data": gb_rows}), \
                 patch.object(push_deals, "save_seen"):
                push_deals.run_goldbox_autonomous_scan(
                    set(), db, [], now_dt=datetime(2026, 12, 6, 8, 0, tzinfo=kst),
                    baseline_lookup=lambda pid, *a, **k: (probed_h0.append(pid), {"skip_reason": "no_baseline_yet"})[1],
                )
                push_deals.run_goldbox_autonomous_scan(
                    set(), db, [], now_dt=datetime(2026, 12, 6, 10, 0, tzinfo=kst),
                    baseline_lookup=lambda pid, *a, **k: (probed_h2.append(pid), {"skip_reason": "no_baseline_yet"})[1],
                )
            self.assertEqual(len(probed_h0), 20)
            self.assertEqual(len(probed_h2), 20)
            self.assertEqual(set(probed_h0[:10]) & set(probed_h2[:10]), set())
            self.assertEqual(probed_h0[:10], probed_h2[10:])

        # 5) click_tracker._extract_cfg_sig_from_title & :wt: 라벨 포맷
        self.assertEqual(click_tracker._extract_cfg_sig_from_title("삼다수 2L 12병"), "vol:2000ml:n12")
        self.assertIn("500g×2개", click_tracker._format_opt_alert_label("opt:pid:1:wt:500g:n2"))

    def test_round2_remediation_regressions(self):
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from price_history import (
            PriceHistoryDB,
            classify_broad_field,
            classify_unit_bucket,
            compute_effective_unit_metrics,
        )

        # 1) laundry_detergent 오분류 차단 + 정탐 유지 & beauty 토너/요리에센스 가드
        for false_title in (
            "유기농 레드비트 주스 100ml 30포",
            "스파크 차량용 워셔액 1.8L 6개",
        ):
            self.assertEqual(classify_unit_bucket(false_title, "per_100ml"), "", false_title)
        self.assertEqual(classify_unit_bucket("아우라 퍼퓸 바디워시 500ml 2개", "per_100ml"), "shampoo_bodywash")
        for true_title in ("비트 실내건조 세탁세제 3L", "퍼실 파워젤 액체세제 2.7L"):
            self.assertEqual(classify_unit_bucket(true_title, "per_100ml"), "laundry_detergent", true_title)

        self.assertEqual(classify_broad_field("삼성 정품 레이저 토너 CLT-K404S"), "it")
        self.assertEqual(classify_broad_field("HP 정품 토너 107A"), "it")
        self.assertEqual(classify_broad_field("연두 요리에센스 진 500ml 2개"), "food")

        # 2) chart_seed metric_value=None unit_bucket 보존 + 조회시 범위 밖 표본 필터
        kst = timezone(timedelta(hours=9))
        now_dt = datetime(2026, 12, 6, 21, 0, tzinfo=kst)
        with tempfile.TemporaryDirectory() as tmp:
            db = PriceHistoryDB(Path(tmp) / "r2.db")
            db.record_observation(
                "pid:91001:vid:1", "91001", 8000, 8000,
                shipping_type="wow_free", metric_type="per_100ml", metric_value=None,
                unit_bucket="water", source="chart_seed", now=now_dt,
            )
            with db._connect() as conn:
                ub_row = conn.execute("SELECT unit_bucket FROM price_observations WHERE product_id='91001'").fetchone()
            self.assertEqual(ub_row["unit_bucket"], "water")

            # 기존 캐시 오염 행이 DB에 있어도 get_unit_bucket_stats에서 제외됨
            with db._connect() as conn:
                for idx, mv in enumerate((30.0, 35.0, 40.0, 5237.84), start=1):
                    conn.execute(
                        """INSERT INTO price_observations (
                            option_key, product_id, obs_date, shipping_type, total_price, sale_price,
                            shipping_fee, orig_price, category, source, metric_type, metric_value, unit_bucket, created_at
                        ) VALUES (?, ?, ?, 'wow_free', 9000, 9000, 0, 0, 'food', 'direct_tracker', 'per_100ml', ?, 'water', ?)""",
                        (f"pid:9200{idx}:vid:{idx}", f"9200{idx}", now_dt.strftime("%Y-%m-%d"), mv, now_dt.isoformat()),
                    )
                conn.commit()
            stats = db.get_unit_bucket_stats("water", "per_100ml", min_samples=3, now=now_dt)
            self.assertEqual(stats, {"sample_count": 3, "p10": 30.0, "p25": 30.0, "p50": 35.0})

            # 3) 시드 회전: 연속 중복 방지 + >=6 키워드 진행 + mod3==1 무중복 + mod3==0 지연 호출
            base_dt = datetime(2026, 12, 6, 8, 0, tzinfo=kst)
            prev_pair = None
            prev_q1 = None
            stats_calls = 0

            def _fake_stats():
                nonlocal stats_calls
                stats_calls += 1
                return {}

            with patch.object(push_deals, "HIGH_TICKET_SEED_DELAY_SEC", 0.0), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "fetch_admin_user_stats", side_effect=_fake_stats):
                for step in range(12):
                    dt = base_dt + timedelta(minutes=30 * step)
                    slot_q: List[str] = []
                    push_deals._reset_search_api_budget()
                    stats_before = stats_calls
                    with patch.object(
                        push_deals.coupang_api, "search_products",
                        side_effect=lambda q, **k: (slot_q.append(q), {"rCode": "0", "data": []})[1],
                    ):
                        push_deals.run_high_ticket_seed_observe(set(), db, now_dt=dt, alerts_cache=[])
                    self.assertEqual(len(slot_q), 2)
                    self.assertNotEqual(slot_q[0], slot_q[1])
                    if prev_pair is not None:
                        self.assertNotEqual(tuple(slot_q), prev_pair)
                    if prev_q1 is not None:
                        self.assertNotEqual(slot_q[1], prev_q1)
                    prev_pair = tuple(slot_q)
                    prev_q1 = slot_q[1]
                    slot_idx = dt.toordinal() * 48 + dt.hour * 2 + dt.minute // 30
                    if slot_idx % 3 == 0:
                        self.assertEqual(stats_calls, stats_before)
                self.assertLessEqual(stats_calls, 8)  # mod3==0 4회 제외

                kws_6 = [{"keyword": f"키워드{i}", "paused": 0} for i in range(6)]
                seen_kw_seq: List[str] = []
                for step in range(9):
                    dt = base_dt + timedelta(minutes=30 * step)
                    slot_q = []
                    push_deals._reset_search_api_budget()
                    with patch.object(
                        push_deals.coupang_api, "search_products",
                        side_effect=lambda q, **k: (slot_q.append(q), {"rCode": "0", "data": []})[1],
                    ):
                        push_deals.run_high_ticket_seed_observe(set(), db, now_dt=dt, alerts_cache=kws_6, user_stats={})
                    if slot_q[1].startswith("키워드"):
                        seen_kw_seq.append(slot_q[1])
                self.assertEqual(len(seen_kw_seq), 6)
                self.assertEqual(len(set(seen_kw_seq)), 6)

                # mod3==1 동일 슬롯 2쿼리 중복 0건
                u_stats_dup = {"demand_by_field": {"food": 10}, "supply_48h_by_field": {"it": 10}}
                for step in range(300):
                    dt = base_dt + timedelta(minutes=30 * step)
                    if (dt.toordinal() * 48 + dt.hour * 2 + dt.minute // 30) % 3 != 1:
                        continue
                    slot_q = []
                    push_deals._reset_search_api_budget()
                    with patch.object(
                        push_deals.coupang_api, "search_products",
                        side_effect=lambda q, **k: (slot_q.append(q), {"rCode": "0", "data": []})[1],
                    ):
                        push_deals.run_high_ticket_seed_observe(set(), db, now_dt=dt, alerts_cache=[], user_stats=u_stats_dup)
                    self.assertNotEqual(slot_q[0], slot_q[1])

            # 4) enriched_title 리퍼 제외 (골드박스/랭킹급등)
            gb_refurb = [{
                "productId": 95001, "productName": "갤럭시 버즈3 일반특가", "productPrice": 79000,
                "isRocket": True, "isFreeShipping": True,
                "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=95001&itemId=1&vendorItemId=2",
            }]
            with patch.object(push_deals.coupang_api, "get_goldbox_products", return_value={"rCode": "0", "data": gb_refurb}), \
                 patch.object(push_deals, "save_seen"):
                gb_res = push_deals.run_goldbox_autonomous_scan(
                    set(), db, [], now_dt=now_dt,
                    baseline_lookup=lambda *a, **k: {
                        "coupang_url": "https://www.coupang.com/vp/products/95001?itemId=1",
                        "extracted_title": "갤럭시 버즈3 리퍼 특가",
                        "comparison_price": 150000, "observed_min": 79000, "review_count": 50, "rating_value": 4.8,
                    },
                )
            self.assertEqual(gb_res["passed"], 0)

            rs_row = [{
                "productId": 95002, "productName": "테스트 에어프라이어", "productPrice": 79000,
                "isRocket": True, "isFreeShipping": True, "keyword": "1016", "categoryName": "가전디지털",
                "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=95002&itemId=1&vendorItemId=2",
            }]
            rs_flyer: List[Dict[str, Any]] = []
            with patch.object(push_deals.coupang_api, "get_best_category_products", return_value={"rCode": "0", "data": rs_row}), \
                 patch.object(db, "record_and_detect_rank_surge", return_value={"has_category_history": True, "rank_delta": 30, "is_new_entry": False}), \
                 patch.object(push_deals, "save_seen"):
                rs_res = push_deals.run_rank_surge_cold_start_verify(
                    set(), db, rs_flyer, now_dt=now_dt,
                    baseline_lookup=lambda *a, **k: {
                        "coupang_url": "https://www.coupang.com/vp/products/95002?itemId=1",
                        "extracted_title": "삼성 공기청정기 리퍼 S급",
                        "comparison_price": 150000, "observed_min": 79000, "review_count": 50, "rating_value": 4.8,
                    },
                )
            self.assertEqual(rs_res["passed"], 0)
            self.assertEqual(rs_flyer, [])

            # 5) _sync_d1_published_into_price_db 3일 경과 갱신
            old_dt = now_dt - timedelta(days=5)
            db.record_published("pid:96001:vid:1", "96001", 10000, 10000, track="B", now=old_dt)
            d1_posts = [{
                "posted_at": now_dt.isoformat(),
                "items": [{"product_id": "96001", "option_key": "pid:96001:vid:1", "sale_price": 12000}],
            }]
            with patch.object(push_deals, "fetch_active_posted_messages", return_value=d1_posts):
                self.assertEqual(push_deals._sync_d1_published_into_price_db(db), 1)
            self.assertEqual(int(db.get_last_published("pid:96001:vid:1")["sale_price"]), 12000)

        # 6) 종료 배지 우선 + GHA 혼합 배치 limit=15 & 미검증 skip
        with patch.object(
            push_deals.requests, "get",
            return_value=SimpleNamespace(status_code=200, text='<h3 class="post_subject"><span class="post_soldout">품절</span> 재입고 특가</h3>', headers={}),
        ):
            self.assertTrue(push_deals._is_source_post_closed("clien", "https://www.clien.net/service/board/jirum/1"))

        mixed_post = {
            "message_id": 777,
            "items": [
                {"source": "arca", "source_url": "https://arca.live/b/hotdeal/1", "product_id": "1"},
                {"source": "direct_tracker", "source_url": "https://www.coupang.com/vp/products/2", "product_id": "2", "deeplink": "https://link.coupang.com/a/d2", "option_key": "pid:2:vid:3"},
            ],
            "inline_kb": [[{"text": "구매", "url": "https://link.coupang.com/a/d2"}]],
        }
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
             patch.object(push_deals, "fetch_active_posted_messages", return_value=[mixed_post]) as fetch_mock, \
             patch.object(push_deals, "_is_source_post_closed", return_value=False), \
             patch.object(push_deals, "_refresh_posted_price"), \
             patch.object(push_deals, "update_posted_message") as upd_mock:
            self.assertEqual(push_deals.check_and_mark_closed_posts(), 0)
            fetch_mock.assert_called_once_with(hours=26, min_recheck_min=30, limit=15, closure_order="remote")
            upd_mock.assert_not_called()

    def test_summary_board_and_top4_parity_classification(self):
        from PIL import Image
        from unittest.mock import patch
        import flyer_renderer
        from price_history import classify_broad_field, classify_deal_category

        # 1) 과자·음료·생활용품·방한용품 세부 분류 정합성 (에이스 침대 오분류 방지 포함)
        for title, exp in [
            ("닥터유 다이제 오리지널, 351g, 2개", "food"),
            ("롯데웰푸드 프리미엄 가나 초콜릿", "food"),
            ("클룹 애사비소다 오리지널, 500ml, 24개", "food"),
            ("크리넥스 마이비데 키즈 40매 9팩", "living"),
            ("모노픽 겨울 방한 목토시 프리미엄 넥워머 1+1", "clothes"),
        ]:
            self.assertEqual(classify_broad_field(title), exp, title)
        self.assertEqual(classify_deal_category("닥터유 다이제 오리지널, 351g, 2개"), "food")
        self.assertNotEqual(classify_deal_category("에이스 침대 프레임 Q"), "food")

        # 2) TOP 4 후보 복원: legacy D1 items에서도 comparison_label/shipping_label/category 복원 + 카드/캡션/버튼 반영
        posts = [
            {
                "message_id": 701,
                "all_closed": False,
                "caption": "📉 <b>[3주 평균보다 56% 저렴] 도블 보드게임 11,000원</b>\n\n<b>1️⃣ <a href=\"https://link.coupang.com/a/dobble1\">도블 보드게임</a></b>\n   🔥<b>56%↓</b> 3주 평균 <s>25,000원</s> → <b>11,000원</b> · 와우 무료배송",
                "items": [{
                    "deal_id": "jirum_42131999",
                    "product_id": "990001",
                    "source": "jirum",
                    "clean_title": "도블 보드게임",
                    "short_title": "도블 보드게임",
                    "orig_price": 25000,
                    "sale_price": 11000,
                    "discount_rate": 56,
                    "observed_days": 21,
                    "category": "general",
                    "deeplink": "https://link.coupang.com/a/dobble1",
                    "closed": False,
                }],
            },
            {
                "message_id": 692,
                "all_closed": False,
                "caption": "📉 <b>[3주 평균보다 48% 저렴] 후버 착즙 오렌지주스 4,280원</b>\n\n<b>1️⃣ <a href=\"https://link.coupang.com/a/je4ThO1PYi\">후버 착즙 오렌지주스, 1L, 2개</a></b>\n   ⚡<b>48%↓</b> 3주 평균 <s>8,370원</s> → <b>4,280원</b> · 개당 2,140원 · 와우 무료배송",
                "items": [{
                    "deal_id": "jirum_42072565",
                    "product_id": "9257694089",
                    "source": "jirum",
                    "clean_title": "후버 착즙 오렌지주스, 1L, 2개",
                    "short_title": "후버 착즙 오렌지주스",
                    "orig_price": 8370,
                    "sale_price": 4280,
                    "discount_rate": 48,
                    "observed_days": 21,
                    "category": "food",
                    "shipping_label": "와우 무료배송",
                    "deeplink": "https://link.coupang.com/a/je4ThO1PYi",
                    "closed": False,
                }],
            },
            {
                "message_id": 693,
                "all_closed": False,
                "caption": "🚨 <b>[57%↓ 반값 할인] 스프라이트 제로 11,990원</b>",
                "items": [{
                    "deal_id": "arca_191347876",
                    "product_id": "9391860017",
                    "source": "arca",
                    "clean_title": "스프라이트 제로 사이다, 250ml, 30개",
                    "short_title": "스프라이트 제로 사이다",
                    "orig_price": 28300,
                    "sale_price": 11990,
                    "discount_rate": 57,
                    "category": "food",
                    "shipping_label": "로켓와우 무료배송",
                    "deeplink": "https://link.coupang.com/a/jfwNigrpUi",
                    "closed": False,
                }],
            },
        ]
        with patch.object(push_deals, "fetch_active_posted_messages", return_value=posts):
            cands = push_deals.build_evening_best_candidates(hours=36, max_items=4)
        self.assertEqual(len(cands), 3)
        by_pid = {c["product_id"]: c for c in cands}
        self.assertEqual(by_pid["990001"]["comparison_label"], "3주 평균")
        self.assertEqual(by_pid["990001"]["shipping_label"], "와우 무료배송")
        self.assertEqual(by_pid["990001"]["broad_field"], "hobby")
        self.assertEqual(by_pid["9257694089"]["comparison_label"], "3주 평균")
        self.assertEqual(by_pid["9257694089"]["unit_info"], "개당 2,140원")
        self.assertEqual(by_pid["9391860017"]["comparison_label"], "")

        cap, kb = flyer_renderer.format_flyer_caption_and_buttons(cands, include_bot_footer=True, batch_mode="evening_best")
        self.assertIn("3주 평균 <s>25,000원</s> → ", cap)
        self.assertIn("3주 평균 <s>8,370원</s> → ", cap)
        self.assertNotIn("도블 보드게임</a></b>\n   🚨<b>[반값 할인]", cap)
        self.assertIn("와우 무료배송", cap)
        self.assertIn("로켓와우 무료배송", cap)
        btn_texts = [b["text"] for row in kb for b in row]
        self.assertTrue(any("3주평균 56%↓" in t for t in btn_texts), btn_texts)
        self.assertTrue(any("3주평균 48%↓" in t for t in btn_texts), btn_texts)
        self.assertFalse(any("57%↓" in t for t in btn_texts), btn_texts)
        self.assertFalse(any("🚨스프라이트" in t for t in btn_texts), btn_texts)

        # PNG 카드 배지와 가격박스 prefix 확인
        self.assertEqual(flyer_renderer._deal_badge_style(by_pid["990001"])[0], "3주 평균 56%↓")
        seen_prefixes = []
        orig_box = flyer_renderer._draw_price_box

        def _spy_box(*args, **kwargs):
            seen_prefixes.append(kwargs.get("orig_prefix", ""))
            return orig_box(*args, **kwargs)

        white_img = Image.new("RGB", (240, 240), (245, 245, 245))
        with patch.object(flyer_renderer, "resolve_clean_product_image", return_value=white_img), \
             patch.object(flyer_renderer, "_draw_price_box", side_effect=_spy_box):
            png_bytes = flyer_renderer.render_hotdeal_flyer(cands)
        self.assertTrue(png_bytes.startswith(b"\x89PNG"))
        self.assertIn("3주 평균 ", seen_prefixes)

    @patch.object(push_deals, "_fetch_discovery_page", return_value=b"")
    def test_lowchart_strict_review_discount_and_daily_cap(self, _mock_fetch):
        import deal_discovery as discovery
        from datetime import datetime
        from unittest.mock import MagicMock, Mock

        listing = """
        <div class="rc-card"><a data-lc-cta-name="card_title">인기 주방세제</a>
        <a class="rc-card-meta-link" href="/555-666" data-lc-vendor-item-id="777">
        <span class="d-cp-price">10,000 원</span></a></div>"""
        row, = discovery.list_price_drops(lambda _u: listing)
        now = datetime(2026, 12, 8, 12, tzinfo=discovery.KST)

        def make_chart(rev, rat):
            return (
                '<script type="application/ld+json">'
                '{"@type":"Product","sku":"555-666","name":"인기 주방세제",'
                '"offers":{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":10000},'
                f'"aggregateRating":{{"@type":"AggregateRating","ratingValue":{rat},"reviewCount":{rev}}},'
                '"description":"(12/8 기준)","additionalProperty":['
                '{"name":"관측 평균가","value":"18,000원"},'
                '{"name":"관측 최저가","value":"10,000원"},'
                '{"name":"관측 최고가","value":"20,000원"},'
                '{"name":"배송","value":"로켓배송"}]}</script>3주 평균<a data-lc-vendor-item-id="777">쿠팡에서 보기</a>'
            )

        url = "https://link.coupang.com/re/AFFSDP?pageKey=555&itemId=666&vendorItemId=777"
        item = {"productId": 555, "productPrice": 10000, "productUrl": url, "isRocket": True}

        # 1) 리뷰수 300 미만 또는 평점 4.5 미만이면 쿠팡 검색 API 호출 없이 차단
        search_low_rev = Mock(return_value={"rCode": "0", "data": {"productData": [item]}})
        res_low_rev = discovery.parse_price_drop(row, lambda _u: make_chart(180, 4.7), search_low_rev, now)
        self.assertEqual(res_low_rev["skip_reason"], "low_review_trust")
        search_low_rev.assert_not_called()

        search_low_rat = Mock(return_value={"rCode": "0", "data": {"productData": [item]}})
        res_low_rat = discovery.parse_price_drop(row, lambda _u: make_chart(500, 4.4), search_low_rat, now)
        self.assertEqual(res_low_rat["skip_reason"], "low_review_trust")
        search_low_rat.assert_not_called()

        search_ok = Mock(return_value={"rCode": "0", "data": {"productData": [item]}})
        res_ok = discovery.parse_price_drop(row, lambda _u: make_chart(300, 4.5), search_ok, now)
        self.assertEqual(res_ok["comparison_price"], 18000)
        search_ok.assert_called_once()

        # 2) lowchart 일일 상한(4건, 14개 분야 순환)·할인율(28%+)·절약액(2,000원+)·식품/브랜드 전용·고가 예외 검증
        self.assertEqual(push_deals.DAILY_MAX_LOWCHART_DEALS, 4)
        self.assertEqual(push_deals.LOWCHART_MIN_DISCOUNT_RATE, 28)
        ev_30 = push_deals.evaluate_deal_quality(
            {"comparison_price": 20000},
            "lowchart",
            {"orig_price": 0, "final_price": 15000, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
            "오뚜기 진라면 5봉", "", option_key="pid:55501:vid:1",
        )
        self.assertFalse(ev_30["passed"])

        ev_small_save = push_deals.evaluate_deal_quality(
            {"comparison_price": 5000},
            "lowchart",
            {"orig_price": 0, "final_price": 3500, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
            "오뚜기 컵누들 1개", "", option_key="pid:55502:vid:2",
        )
        self.assertFalse(ev_small_save["passed"])

        ev_unbranded = push_deals.evaluate_deal_quality(
            {"comparison_price": 10000},
            "lowchart",
            {"orig_price": 0, "final_price": 6000, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
            "인기 주방세제 1L", "", option_key="pid:55503:vid:3",
        )
        self.assertFalse(ev_unbranded["passed"])

        ev_brand_pass = push_deals.evaluate_deal_quality(
            {"comparison_price": 10000},
            "lowchart",
            {"orig_price": 0, "final_price": 6500, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
            "코멧 주방세제 1L", "", option_key="pid:55503:vid:31",
        )
        self.assertTrue(ev_brand_pass["passed"])

        ev_food_pass = push_deals.evaluate_deal_quality(
            {"comparison_price": 10000},
            "lowchart",
            {"orig_price": 0, "final_price": 6500, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
            "국산 냉동 만두 1kg", "", option_key="pid:55503:vid:32",
        )
        self.assertTrue(ev_food_pass["passed"])

        ev_high_ticket = push_deals.evaluate_deal_quality(
            {"comparison_price": 1_500_000},
            "lowchart",
            {"orig_price": 0, "final_price": 1_380_000, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"},
            "Apple 맥북 에어 13 M5칩", "", option_key="pid:55504:vid:4",
        )
        self.assertFalse(ev_high_ticket["passed"])

        # 3) load_post_quota / save_post_quota + flush_flyer_queue에서 lowchart_sent 집계 확인
        slot = datetime.now(push_deals.KST).replace(hour=8, minute=5, second=0, microsecond=0)
        quota = push_deals.load_post_quota()
        quota["date"] = slot.strftime("%Y%m%d")
        self.assertEqual(quota["lowchart_sent"], 0)
        base_item = {
            "clean_title": "테스트 상품",
            "short_title": "테스트",
            "orig_price": 20000,
            "sale_price": 10000,
            "discount_rate": 50,
            "category": "living",
            "shipping_label": "무료배송",
            "deeplink": "https://link.coupang.com/a/lc1",
            "queued_at": int(slot.timestamp()) - 5000,
        }
        queue = [
            {**base_item, "deal_id": "lc_1", "product_id": "101", "source": "lowchart"},
            {**base_item, "deal_id": "arca_1", "product_id": "102", "source": "arca", "deeplink": "https://link.coupang.com/a/ar1"},
        ]
        with patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **_kw: b), \
             patch.object(push_deals, "_count_d1_slot_posts_sent", return_value=(0, 0)), \
             patch.object(push_deals, "_is_source_post_closed", return_value=False), \
             patch.object(push_deals, "render_hotdeal_flyer", return_value=b"PNG"), \
             patch.object(push_deals, "format_flyer_caption_and_buttons", return_value=("cap", [])), \
             patch.object(push_deals, "send_telegram_photo_bytes", return_value=True), \
             patch.object(push_deals, "_register_posted_batch"), \
             patch.object(push_deals, "save_flyer_queue"), \
             patch.object(push_deals.time, "sleep"):
            sent_n = push_deals.flush_flyer_queue(
                queue, quota, now_dt=slot, now_ts=slot.timestamp()
            )
        self.assertEqual(sent_n, 2)
        reloaded = push_deals.load_post_quota()
        self.assertEqual(reloaded["community_sent"], 2)
        self.assertEqual(reloaded["lowchart_sent"], 1)

    def test_strict_community_reaction_ppomppu_downvote_and_auto_guards(self):
        import tempfile
        import time as _time
        from datetime import datetime, timedelta
        from pathlib import Path
        from unittest.mock import MagicMock, Mock
        import deal_discovery as discovery
        from price_history import PriceHistoryDB

        self.assertFalse(push_deals.ENABLE_COMMUNITY_HOT_NO_ORIG)
        self.assertFalse(push_deals.ENABLE_TRACK_B2_NO_ORIG_FOOD)

        p77 = {
            "orig_price": 22000, "final_price": 4980, "discount_rate": 77,
            "shipping_fee": 0, "shipping_type": "free", "shipping_condition": "",
        }
        # 1) 할인 근거 없이 추천+댓글만으로는 절대 통과 불가 (ENABLE_COMMUNITY_HOT_NO_ORIG=False 유지)
        res_react_only = push_deals.evaluate_deal_quality(
            {"votes": 15, "downvotes": 0, "comments": 30},
            "arca",
            {"orig_price": 0, "final_price": 12000, "discount_rate": 0, "shipping_fee": 0, "shipping_type": "free", "shipping_condition": ""},
            "무명 생활용품 12,000원",
            "역대가 꿀딜 무료배송",
        )
        self.assertFalse(res_react_only["passed"])

        # 2) Track A -77%/-99%라도 추천+댓글 동반 없으면 wait, 비추 과다면 permanent
        for react, exp_reason in (
            ({"votes": 0, "downvotes": 0, "comments": 0, "hits": 5000}, "wait"),
            ({"votes": 5, "downvotes": 0, "comments": 0}, "wait"),
            ({"votes": 0, "downvotes": 0, "comments": 25}, "wait"),
            ({"votes": 6, "downvotes": 16, "comments": 22}, "permanent"),
            ({"votes": 0, "downvotes": 14, "comments": 25}, "permanent"),
            ({"votes": 1, "downvotes": 5, "comments": 7}, "permanent"),
            ({"votes": 0, "downvotes": 2, "comments": 5}, "permanent"),
        ):
            r = push_deals.evaluate_deal_quality(react, "ppomppu", p77, "꽃모양 양면수세미 12개", "역대가 꿀딜 무료배송")
            self.assertFalse(r["passed"])
            self.assertEqual(r["reason"], exp_reason)

        # 3) 출처별 엄격 추천+댓글 게이트
        src_cases = [
            ("arca", {"votes": 2, "downvotes": 0, "comments": 1}, True, "ok"),
            ("arca", {"votes": 1, "downvotes": 0, "comments": 4}, True, "ok"),
            ("arca", {"votes": 1, "downvotes": 0, "comments": 3}, False, "wait"),
            ("ruliweb", {"votes": 3, "downvotes": 0, "comments": 1}, True, "ok"),
            ("ruliweb", {"votes": 0, "downvotes": 0, "comments": 0, "hits": 5000}, False, "wait"),
            ("ruliweb", {"votes": 2, "downvotes": 0, "comments": 3}, False, "wait"),
            ("ppomppu", {"votes": 3, "downvotes": 0, "comments": 2}, True, "ok"),
            ("ppomppu", {"votes": 2, "downvotes": 0, "comments": 5}, False, "wait"),
            ("ppomppu", {"votes": 2, "downvotes": 1, "comments": 5}, False, "wait"),
            ("ppomppu", {"votes": 4, "downvotes": 2, "comments": 4}, False, "wait"),
            ("ppomppu", {"votes": 3, "downvotes": 1, "comments": 2}, True, "ok"),
            ("ppomppu", {"votes": 6, "downvotes": 2, "comments": 4}, True, "ok"),
            ("dealbada", {"votes": 3, "downvotes": 0, "comments": 1}, True, "ok"),
            ("clien", {"votes": 2, "downvotes": 0, "comments": 3}, True, "ok"),
            ("fmkorea", {"votes": 2, "downvotes": 0, "comments": 2}, False, "wait"),
        ]
        for src, react, exp_ok, exp_reason in src_cases:
            with self.subTest(src=src, react=react):
                res = push_deals.evaluate_deal_quality(react, src, p77, "오뚜기 테스트 상품 1kg", "무료배송")
                self.assertEqual(res["passed"], exp_ok)
                self.assertEqual(res["reason"], exp_reason)

        # 4) 커뮤니티 Track B (3주 평균 & 30일 DB 중앙값) 역시 반응 미달 시 wait, 반응 충족 시 통과
        p0 = {"orig_price": 0, "final_price": 12000, "discount_rate": 0, "shipping_fee": 0, "shipping_type": "free", "shipping_condition": ""}
        res_tb_wait = push_deals.evaluate_deal_quality({"comparison_price": 20000, "votes": 0, "comments": 0}, "arca", p0, "생필품 세트", "", option_key="pid:88001:vid:1")
        self.assertFalse(res_tb_wait["passed"])
        self.assertEqual(res_tb_wait["reason"], "wait")
        res_tb_ok = push_deals.evaluate_deal_quality({"comparison_price": 20000, "votes": 2, "comments": 1}, "arca", p0, "생필품 세트", "", option_key="pid:88001:vid:1")
        self.assertTrue(res_tb_ok["passed"])
        self.assertEqual(res_tb_ok["track"], "B")

        with tempfile.TemporaryDirectory() as tmp:
            db = PriceHistoryDB(Path(tmp) / "strict.db")
            now_dt = datetime.now(push_deals.KST)
            for d_ago in range(2, 12):
                db.record_observation("pid:88002:vid:2", "88002", 20000, 20000, shipping_type="free", source="arca", now=now_dt - timedelta(days=d_ago))
            res_b1_wait = push_deals.evaluate_deal_quality({"votes": 0, "comments": 0}, "ppomppu", {**p0, "final_price": 15000}, "생수 2L 12개", "", option_key="pid:88002:vid:2", price_db=db)
            self.assertFalse(res_b1_wait["passed"])
            self.assertEqual(res_b1_wait["reason"], "wait")
            res_b1_ok = push_deals.evaluate_deal_quality({"votes": 3, "comments": 2}, "ppomppu", {**p0, "final_price": 15000}, "생수 2L 12개", "", option_key="pid:88002:vid:2", price_db=db)
            self.assertTrue(res_b1_ok["passed"])
            self.assertEqual(res_b1_ok["track"], "B")

            # 5) clean_display_title '제목 : ' 제거 & parse_ppomppu_detail 추천/비추/댓글 추출 + process_deal 모바일 우회 차단
            self.assertEqual(push_deals.clean_display_title("제목 : [쿠팡] 고당도 타이벡 제주 감귤 5kg"), "고당도 타이벡 제주 감귤 5kg")
            mobile_ppom_html = """
            <html><body>
              <div class="view_content">정가 22,000원 -> 특가 4,980원 무료배송<br>https://www.coupang.com/vp/products/9751262128?itemId=1&vendorItemId=2</div>
              <span id="vote_list_btn_txt">6</span>
              <span id="vote_anti_list_btn_txt">16</span>
            </body></html>
            """
            cmt_json = {"comments": [{"is_accuse": 0, "memo": f"업자 글 비추 {idx}"} for idx in range(15)]}

            def fake_ppom_get(url, **_kw):
                if "comment.php" in url:
                    m = MagicMock(status_code=200)
                    m.json.return_value = cmt_json
                    return m
                if "www.ppomppu.co.kr" in url:
                    return MagicMock(status_code=403, headers={"content-type": "text/html"}, text="", apparent_encoding="euc-kr")
                return MagicMock(status_code=200, headers={"content-type": "text/html; charset=utf-8"}, text=mobile_ppom_html, apparent_encoding="utf-8")

            with patch.object(push_deals.requests, "get", side_effect=fake_ppom_get), \
                 patch.object(push_deals.time, "sleep"):
                pp_detail = push_deals.parse_ppomppu_detail("https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=754729")
            self.assertEqual(pp_detail["extracted_votes"], 6)
            self.assertEqual(pp_detail["extracted_downvotes"], 16)
            self.assertEqual(pp_detail["extracted_comments"], 15)

            seen_p = set()
            q_p = []
            funnel_p = {}
            with patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "_fetch_discovery_page", return_value=b""), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "coupang_api") as mock_api:
                mock_api.verify_and_create_link.return_value = ("https://link.coupang.com/a/mock975", {"productId": "9751262128", "productPrice": 4980, "isFreeShipping": True})
                ok_p = push_deals.process_deal(
                    {"id": "ppomppu_754729", "title": "[쿠팡] 폴라도레 수세미 (4,980원/무료)", "link": "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=754729", "votes": 0, "downvotes": 0, "comments": 0},
                    lambda _u: pp_detail,
                    "ppomppu",
                    seen_p,
                    flyer_queue=q_p,
                    ocr_cache={},
                    funnel_stats=funnel_p,
                )
            self.assertFalse(ok_p)
            self.assertEqual(q_p, [])
            self.assertEqual(funnel_p["ppomppu"]["reasons"].get("permanent"), 1)

            # 6) lookup_api_verified_chart_baseline, 골드박스, 랭킹급등 리뷰·스파이크 가드
            def chart_html_fn(cur, lo, avg, hi, rev, rat):
                return (
                    '<script type="application/ld+json">'
                    f'{{"@type":"Product","sku":"777-888","name":"인기 텀블러 500ml",'
                    f'"offers":{{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":{cur}}},'
                    f'"aggregateRating":{{"@type":"AggregateRating","ratingValue":{rat},"reviewCount":{rev}}},'
                    '"description":"(12/8 기준)","additionalProperty":['
                    f'{{"name":"관측 평균가","value":"{avg:,}원"}},'
                    f'{{"name":"관측 최저가","value":"{lo:,}원"}},'
                    f'{{"name":"관측 최고가","value":"{hi:,}원"}},'
                    '{"name":"배송","value":"로켓배송"}]}</script>3주 평균<a data-lc-vendor-item-id="999">쿠팡에서 보기</a>'
                )

            chart_now = datetime(2026, 12, 8, 12, 0, tzinfo=push_deals.KST)
            self.assertEqual(discovery.lookup_api_verified_chart_baseline("777", "888", "999", 10000, lambda _u: chart_html_fn(10000, 10000, 15000, 35000, 200, 4.7), now=chart_now)["skip_reason"], "price_manipulation_spike")
            self.assertEqual(discovery.lookup_api_verified_chart_baseline("777", "888", "999", 10000, lambda _u: chart_html_fn(10000, 10000, 28000, 29000, 200, 4.7), now=chart_now)["skip_reason"], "price_manipulation_spike")
            self.assertEqual(discovery.lookup_api_verified_chart_baseline("777", "888", "999", 11000, lambda _u: chart_html_fn(11000, 10000, 15000, 18000, 200, 4.7), now=chart_now)["skip_reason"], "above_observed_low")
            self.assertEqual(discovery.lookup_api_verified_chart_baseline("777", "888", "999", 10000, lambda _u: chart_html_fn(10000, 10000, 15000, 18000, 49, 4.7), now=chart_now)["skip_reason"], "low_review_trust")

            gb_rows = {
                "rCode": "0",
                "data": [{
                    "productId": 77101, "productName": "리뷰부족 상품", "productPrice": 18900, "isRocket": True, "isFreeShipping": True, "categoryName": "생활용품",
                    "productUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF2356751&pageKey=77101&itemId=1&vendorItemId=2",
                }, {
                    "productId": 77102, "productName": "평점미달 상품", "productPrice": 18900, "isRocket": True, "isFreeShipping": True, "categoryName": "생활용품",
                    "productUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF2356751&pageKey=77102&itemId=1&vendorItemId=2",
                }],
            }
            gb_funnel = {}
            with patch.object(push_deals.coupang_api, "get_goldbox_products", return_value=gb_rows), \
                 patch.object(push_deals, "save_seen"):
                gb_stat = push_deals.run_goldbox_autonomous_scan(
                    set(), db, [], funnel_by_source=gb_funnel, now_dt=now_dt,
                    baseline_lookup=lambda pid, *_a, **_k: {
                        "coupang_url": f"https://www.coupang.com/vp/products/{pid}?itemId=1",
                        "comparison_price": 26000, "observed_min": 18900,
                        "review_count": 40 if pid == "77101" else 200,
                        "rating_value": 4.8 if pid == "77101" else 4.2,
                    },
                )
            self.assertEqual(gb_stat["passed"], 0)
            self.assertEqual(gb_funnel["goldbox_auto"]["reasons"]["low_review_trust"], 2)

            rs_rows = {"rCode": "0", "data": [
                {"productId": 77201, "productName": "무명 급등템", "productPrice": 18900, "isRocket": True, "isFreeShipping": True, "categoryName": "생활용품",
                 "productUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF2356751&pageKey=77201&itemId=1&vendorItemId=2"},
                {"productId": 77202, "productName": "리뷰99 급등템", "productPrice": 18900, "isRocket": True, "isFreeShipping": True, "categoryName": "생활용품",
                 "productUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF2356751&pageKey=77202&itemId=1&vendorItemId=2"},
                {"productId": 77203, "productName": "통과 급등템", "productPrice": 18900, "isRocket": True, "isFreeShipping": True, "categoryName": "생활용품",
                 "productUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF2356751&pageKey=77203&itemId=1&vendorItemId=2"},
            ]}
            rs_q = []
            rs_funnel = {}
            with patch.object(push_deals, "CATEGORY_BEST_SHADOW_IDS", (1010,)), \
                 patch.object(push_deals.coupang_api, "get_best_category_products", return_value=rs_rows), \
                 patch.object(db, "record_and_detect_rank_surge", return_value={"has_category_history": True, "rank_delta": 30, "is_new_entry": False}), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/rs772"), \
                 patch.object(push_deals, "register_tracked_link", return_value="https://hotpang-click.workers.dev/r/ignore"), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_flyer_queue"):
                rs_stat = push_deals.run_rank_surge_cold_start_verify(
                    set(), db, rs_q, funnel_by_source=rs_funnel, now_dt=now_dt,
                    baseline_lookup=lambda pid, *_a, **_k: {
                        "coupang_url": f"https://www.coupang.com/vp/products/{pid}?itemId=1",
                        "comparison_price": 28000, "observed_min": 18900,
                        "review_count": 0 if pid == "77201" else (99 if pid == "77202" else 100),
                        "rating_value": 4.4,
                    },
                )
            self.assertEqual(rs_stat["passed"], 1)
            self.assertEqual([it["product_id"] for it in rs_q], ["77203"])
            self.assertEqual(rs_funnel["rank_surge"]["reasons"]["low_review_trust"], 2)

            # 7) dealbago 리뷰 150 / 평점 4.4 / 할인 25% / 절약 2,000원 및 일일 상한 5건(dealbago_sent) 검증
            db_cand_html = (
                '<script type="application/ld+json">'
                '{"@type":"Product","offers":{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":10000}}'
                '</script>'
                '<a href="https://link.coupang.com/re/AFFSDP?pageKey=991&itemId=2&vendorItemId=999">쿠팡에서 구매하기</a>'
            ).encode("utf-8")

            def make_db_chart(rev, rat):
                import json

                return (
                    '<script type="application/ld+json">'
                    '{"@type":"Product","sku":"991-2","name":"딜바고 테스트 상품",'
                    '"offers":{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":10000},'
                    f'"aggregateRating":{{"@type":"AggregateRating","ratingValue":{rat},"reviewCount":{rev}}},'
                    '"description":"(12/8 기준)","additionalProperty":['
                    '{"name":"관측 평균가","value":"15,000원"},'
                    '{"name":"관측 최저가","value":"10,000원"},'
                    '{"name":"관측 최고가","value":"16,000원"},'
                    '{"name":"배송","value":"로켓배송"}]}</script>3주 평균<a data-lc-vendor-item-id="999">쿠팡에서 보기</a>'
                    '<script>window.__LC_PRODUCT__ = '
                    + json.dumps({"_id": "991-2", "product_id": "991", "item_id": "2", "vendor_item_id": "999",
                                  "price": 10000, "out_of_stock": False, "modified_at": now_dt.isoformat()})
                    + ';</script>'
                )

            self.assertEqual(discovery.parse_candidate("https://dealbago.com/coupang/991", lambda u: db_cand_html if "dealbago.com" in u else make_db_chart(149, 4.8), push_deals.clean_coupang_url, now=now_dt)["skip_reason"], "low_review_trust")
            self.assertEqual(discovery.parse_candidate("https://dealbago.com/coupang/991", lambda u: db_cand_html if "dealbago.com" in u else make_db_chart(200, 4.3), push_deals.clean_coupang_url, now=now_dt)["skip_reason"], "low_review_trust")
            self.assertTrue(discovery.parse_candidate("https://dealbago.com/coupang/991", lambda u: db_cand_html if "dealbago.com" in u else make_db_chart(150, 4.4), push_deals.clean_coupang_url, now=now_dt).get("coupang_url"))

            self.assertFalse(push_deals.evaluate_deal_quality({"comparison_price": 10000}, "dealbago", {"orig_price": 0, "final_price": 7600, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"}, "테스트 상품", "", option_key="pid:9911:vid:1")["passed"])
            self.assertFalse(push_deals.evaluate_deal_quality({"comparison_price": 6000}, "dealbago", {"orig_price": 0, "final_price": 4100, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"}, "테스트 상품", "", option_key="pid:9912:vid:1")["passed"])
            self.assertTrue(push_deals.evaluate_deal_quality({"comparison_price": 10000}, "dealbago", {"orig_price": 0, "final_price": 7500, "shipping_fee": 0, "shipping_type": "free", "shipping_label": "무료배송"}, "테스트 상품", "", option_key="pid:9913:vid:1")["passed"])

            slot = datetime.now(push_deals.KST).replace(hour=8, minute=5, second=0, microsecond=0)
            retry_slot = slot + timedelta(minutes=5)
            quota = push_deals.load_post_quota()
            quota["date"] = slot.strftime("%Y%m%d")
            self.assertEqual(quota["dealbago_sent"], 0)
            q_db = [{
                "deal_id": "db_1", "product_id": "199", "source": "dealbago",
                "source_url": "https://dealbago.com/coupang/199?opt=2", "option_key": "pid:199:vid:2",
                "clean_title": "테스트 상품", "short_title": "테스트",
                "orig_price": 20000, "sale_price": 14000, "discount_rate": 30,
                "category": "living", "shipping_label": "무료배송",
                "deeplink": "https://link.coupang.com/a/db1", "queued_at": int(slot.timestamp()) - 5000,
            }]
            with patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **_kw: b), \
                 patch.object(push_deals, "_fetch_dealbago_live_price", side_effect=[0, 14000]), \
                 patch.object(push_deals, "_count_d1_slot_posts_sent", return_value=(0, 0)), \
                 patch.object(push_deals, "_is_source_post_closed", return_value=False), \
                 patch.object(push_deals, "render_hotdeal_flyer", return_value=b"PNG"), \
                 patch.object(push_deals, "format_flyer_caption_and_buttons", return_value=("cap", [])), \
                 patch.object(push_deals, "send_telegram_photo_bytes", return_value=True), \
                 patch.object(push_deals, "_register_posted_batch"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals.time, "sleep"):
                self.assertEqual(push_deals.flush_flyer_queue(q_db, quota, now_dt=slot, now_ts=slot.timestamp()), 0)
                self.assertEqual([row["deal_id"] for row in q_db], ["db_1"])
                self.assertEqual(push_deals.flush_flyer_queue(q_db, quota, now_dt=retry_slot, now_ts=retry_slot.timestamp()), 1)
            self.assertEqual(push_deals.load_post_quota()["dealbago_sent"], 1)

    def test_dynamic_wait_expiry_and_late_recheck_backoff(self):
        from datetime import datetime, timedelta

        kst = push_deals.KST
        self.assertEqual(push_deals._compute_wait_expire_minutes(datetime(2026, 12, 8, 1, 0, tzinfo=kst)), 570)
        self.assertEqual(push_deals._compute_wait_expire_minutes(datetime(2026, 12, 8, 4, 30, tzinfo=kst)), 360)
        self.assertEqual(push_deals._compute_wait_expire_minutes(datetime(2026, 12, 8, 7, 18, tzinfo=kst)), 360)
        self.assertEqual(push_deals._compute_wait_expire_minutes(datetime(2026, 12, 8, 8, 0, tzinfo=kst)), 240)
        self.assertEqual(push_deals._compute_wait_expire_minutes(datetime(2026, 12, 8, 15, 0, tzinfo=kst)), 240)

        now_dt = datetime(2026, 12, 8, 11, 0, tzinfo=kst)
        self.assertEqual(
            push_deals._wait_recheck_min_minutes(
                {"reason": "wait", "first_seen_at": (now_dt - timedelta(minutes=30)).isoformat()},
                now_dt=now_dt,
            ),
            8,
        )
        self.assertEqual(
            push_deals._wait_recheck_min_minutes(
                {"reason": "wait", "first_seen_at": (now_dt - timedelta(minutes=125)).isoformat()},
                now_dt=now_dt,
            ),
            30,
        )
        for idx, exp in enumerate((15, 25, 35, 45)):
            self.assertEqual(
                push_deals._wait_recheck_min_minutes({"reason": "unconfirmed_price", "recheck_count": idx}, now_dt=now_dt),
                exp,
            )
            self.assertEqual(
                push_deals._wait_recheck_min_minutes({"reason": "stale_quote", "recheck_count": idx}, now_dt=now_dt),
                exp,
            )

    @patch.object(push_deals, "_fetch_discovery_page", return_value=b"")
    def test_it_discount_10pct_classification_and_discovery_expansion(self, _mock_fetch):
        import deal_discovery
        from price_history import classify_deal_category

        # 1) IT 기기 vs 휴대폰 액세서리·일반 면도기 오분류 차단
        self.assertEqual(classify_deal_category("(쿠팡)아이폰 17 프로 256G (1,530,450원, 무배)"), "it")
        self.assertEqual(classify_deal_category("YOOVEI 호환 삼성 갤럭시 Z 폴드7 맥세이프 케이스"), "general")
        self.assertEqual(classify_deal_category("스마트폰 거치대 접이식"), "general")
        self.assertEqual(classify_deal_category("필립스 SkinIQ 5000 시리즈 전기면도기"), "it")
        self.assertEqual(classify_deal_category("질레트 면도기 5중날"), "living")

        # 2) Jirum /hotdeal/ (퀘이사존 포함) & Dealbago (?opt= 및 가전디지털 cat=1016&dc=10) 탐색 검증
        jirum_curation_hotdeal = """
        <a data-product-id="101" href="/products/101">생수 · 이토랜드 · 1시간전</a>
        <a href="/hotdeal/42380565">로지텍 무선 마우스 · 퀘이사존 · 10분 전 13,900원</a>
        <a href="/hotdeal/42380599">종료딜 · 퀘이사존 · 판매종료</a>
        """.encode("utf-8")
        j_rows = deal_discovery.list_candidates(
            "jirum",
            lambda u: jirum_curation_hotdeal if "/curation/coupang" in u else b"",
        )
        self.assertEqual(
            [(r["id"], r["origin"], r["link"]) for r in j_rows],
            [
                ("jirum_101", "이토랜드", "https://jirum-alarm.com/products/101"),
                ("jirum_42380565", "퀘이사존", "https://jirum-alarm.com/hotdeal/42380565"),
            ],
        )

        dealbago_main_html = """
        <a href="/coupang/111222">식품 곰곰 생수 10,000원 ▼ 26.0 %</a>
        <a href="/coupang/7388082101?opt=86216598150">가전디지털 로지텍 마우스 13,900원 ▼ 25.2 %</a>
        """.encode("utf-8")
        dealbago_it_html = """
        <a href="/coupang/9033906629?opt=73128473615">가전디지털 엑스박스 4세대 무선 컨트롤러 52,900원 ▼ 10.0 %</a>
        """.encode("utf-8")
        d_rows = deal_discovery.list_candidates(
            "dealbago",
            lambda u: dealbago_it_html if "cat=1016" in u else dealbago_main_html,
        )
        self.assertEqual(
            [(r["id"], r["link"]) for r in d_rows],
            [
                ("dealbago_111222_10000", "https://dealbago.com/coupang/111222"),
                ("dealbago_7388082101_86216598150_13900", "https://dealbago.com/coupang/7388082101?opt=86216598150"),
                ("dealbago_9033906629_73128473615_52900", "https://dealbago.com/coupang/9033906629?opt=73128473615"),
            ],
        )

        # 3) IT 9~10%는 발송 불가, 비-IT(식품) 18%도 기존 25% 미달
        base_p = {
            "orig_price": 0,
            "discount_rate": 0,
            "shipping_fee": 0,
            "shipping_type": "conditional",
            "shipping_condition": "와우 무료배송",
            "shipping_label": "와우 무료배송",
        }
        res_it_10 = push_deals.evaluate_deal_quality(
            {"comparison_price": 50000, "votes": 0, "downvotes": 0, "comments": 0},
            "dealbago",
            {**base_p, "final_price": 45000},
            "엑스박스 4세대 무선 컨트롤러",
            "",
            option_key="pid:9033906629:vid:73128473615",
        )
        self.assertFalse(res_it_10["passed"])
        self.assertEqual(res_it_10["category"], "it")

        res_it_9 = push_deals.evaluate_deal_quality(
            {"comparison_price": 50000, "votes": 0, "downvotes": 0, "comments": 0},
            "dealbago",
            {**base_p, "final_price": 45500},
            "엑스박스 4세대 무선 컨트롤러",
            "",
            option_key="pid:9033906629:vid:73128473615",
        )
        self.assertFalse(res_it_9["passed"])

        res_food_18 = push_deals.evaluate_deal_quality(
            {"comparison_price": 20000, "votes": 0, "downvotes": 0, "comments": 0},
            "dealbago",
            {**base_p, "final_price": 16400},
            "국내산 생수 500ml 40병",
            "",
            option_key="pid:555001:vid:111",
        )
        self.assertFalse(res_food_18["passed"])

    def test_title_hype_stripping_30d_header_and_price_reversion_guards(self):
        import flyer_renderer

        # 1) 과장 수식어(역대가·역대최저가·끌올) 제거 및 일반 제목 보존
        self.assertEqual(push_deals.clean_display_title("역대가 빅파이 거제유자"), "빅파이 거제유자")
        self.assertEqual(
            push_deals.clean_display_title("[쿠팡] 끌올) 역대최저가 오리온 빅파이 (3,480원/무배)"),
            "오리온 빅파이",
        )
        self.assertEqual(push_deals.clean_display_title("빅파이 거제유자 (역대가)"), "빅파이 거제유자")
        self.assertEqual(push_deals.clean_display_title("빅파이 거제유자 역대 최저가!"), "빅파이 거제유자")
        self.assertEqual(push_deals.clean_display_title("코멧 생수 2L 12병"), "코멧 생수 2L 12병")
        self.assertEqual(push_deals.clean_display_title("특가"), "특가")
        self.assertEqual(flyer_renderer.shorten_card_title("역대가 빅파이 거제유자", 16), "빅파이 거제유자")

        # 2) 관측 최저가 헤더에 항상 '30일' 관측 기간 표기
        item_low = {
            "deal_id": "dt_low_1",
            "product_id": "9052582961",
            "source": "direct_tracker",
            "clean_title": "오뚜기 흰밥",
            "short_title": "오뚜기 흰밥",
            "sale_price": 9000,
            "orig_price": 11930,
            "discount_rate": 24,
            "comparison_label": "30일 중앙값",
            "observed_days": 30,
            "shipping_label": "와우 무료배송",
            "category": "food",
            "is_30d_low": True,
            "observed_low_label": "9일 관측 최저가",
            "deeplink": "https://link.coupang.com/a/testRice",
        }
        cap1, _ = flyer_renderer.format_flyer_caption_and_buttons([item_low])
        self.assertIn("[30일 중앙값 대비 24%↓]", cap1)
        self.assertNotIn("[30일 관측 최저가 24%↓]", cap1)
        self.assertIn("9일 관측 최저가", cap1)
        item_low_2 = dict(
            item_low,
            deal_id="dt_low_2",
            product_id="9052582962",
            clean_title="코멧 생수",
            short_title="코멧 생수",
            deeplink="https://link.coupang.com/a/testWater",
        )
        cap2, _ = flyer_renderer.format_flyer_caption_and_buttons([item_low, item_low_2])
        self.assertIn("[30일 중앙값 대비 24%↓]", cap2)
        self.assertNotIn("[30일 관측 최저가]", cap2)

        # 3) _posted_reply_markup 가격 원복 버튼 표기 & 아직 할인 중이면 하락율 유지
        reverted_item = {
            "source": "direct_tracker",
            "clean_title": "오뚜기 흰밥",
            "short_title": "오뚜기 흰밥",
            "deeplink": "https://link.coupang.com/a/testRice",
            "orig_price": 11930,
            "sale_price": 9000,
            "quoted_price": 12000,
            "quote_time": "12/08 01:01",
            "closed": False,
        }
        still_disc_item = {
            "source": "direct_tracker",
            "clean_title": "전동칫솔",
            "short_title": "전동칫솔",
            "deeplink": "https://link.coupang.com/a/testBrush",
            "orig_price": 100000,
            "sale_price": 55000,
            "quoted_price": 65000,
            "quote_time": "12/08 01:01",
            "closed": False,
        }
        orig_kb = [[
            {"text": "1️⃣ 오뚜기 흰밥 · 24%↓ 9,000원 ↗", "url": "https://link.coupang.com/a/testRice", "style": "success"},
            {"text": "2️⃣ 전동칫솔 · 45%↓ 55,000원 ↗", "url": "https://link.coupang.com/a/testBrush", "style": "success"},
        ]]
        next_kb = push_deals._posted_reply_markup([reverted_item, still_disc_item], orig_kb)
        self.assertEqual(next_kb[0][0]["text"], "1️⃣ 오뚜기 흰밥 · 쿠팡 조회 12,000원 (가격 원복) · 12/08 01:01")
        self.assertEqual(next_kb[0][0]["url"], "https://link.coupang.com/a/testRice")
        self.assertEqual(next_kb[0][1]["text"], "2️⃣ 전동칫솔 · 쿠팡 조회 65,000원 (35%↓) · 12/08 01:01")

        # 4) 저녁 마감 앵콜 후보는 가격 원복된 상품을 제외한다
        mock_posts = [
            {
                "message_id": 714,
                "all_closed": 0,
                "caption": "",
                "items": [
                    {
                        "deal_id": "dt_reverted",
                        "product_id": "9052582961",
                        "source": "direct_tracker",
                        "clean_title": "오뚜기 흰밥",
                        "orig_price": 11930,
                        "sale_price": 9000,
                        "quoted_price": 12000,
                        "discount_rate": 24,
                        "deeplink": "https://link.coupang.com/a/testRice",
                        "closed": False,
                    },
                    {
                        "deal_id": "dt_active",
                        "product_id": "1234567",
                        "source": "direct_tracker",
                        "clean_title": "오뚜기 참치 10개",
                        "orig_price": 25000,
                        "sale_price": 15000,
                        "quoted_price": 15500,
                        "discount_rate": 40,
                        "deeplink": "https://link.coupang.com/a/testTuna",
                        "closed": False,
                    },
                ],
            }
        ]
        with patch.object(push_deals, "fetch_active_posted_messages", return_value=mock_posts):
            cands = push_deals.build_evening_best_candidates()
        self.assertEqual([c["product_id"] for c in cands], ["1234567"])

    def test_modern_flyer_badges_and_hook_headers(self):
        import flyer_renderer

        # 1) 이미지 배지: 촌스러운 '파격/알뜰' 제거 & 50%+ 메가 라벨 유지
        self.assertEqual(flyer_renderer._tier_badge(42)[0], "42%↓")
        self.assertEqual(flyer_renderer._tier_badge(22)[0], "22%↓")
        self.assertEqual(flyer_renderer._tier_badge(55)[0], "55% 반값할인")
        self.assertEqual(flyer_renderer._tier_badge(65)[0], "65% 반값이상")
        self.assertEqual(flyer_renderer._tier_badge(75)[0], "75% 대폭할인")

        base_d = {
            "source": "arca",
            "shipping_label": "무료배송",
            "deeplink": "https://link.coupang.com/a/testHook",
        }
        # 2) 5천원 미만 초소액 줍줍 (실측 시세 기준 있을 때만 할인율 병기)
        cap_cheap, _ = flyer_renderer.format_flyer_caption_and_buttons([{
            **base_d,
            "clean_title": "빅파이 거제유자",
            "orig_price": 4480,
            "sale_price": 3480,
            "discount_rate": 22,
            "comparison_label": "3주 평균",
            "observed_days": 21,
            "category": "food",
        }])
        self.assertTrue(cap_cheap.startswith("🪙 <b>[3천원대 줍줍] 빅파이 거제유자 · 3,480원 (3주 평균 대비 22%↓)</b>"))
        self.assertEqual(cap_cheap.splitlines()[1], flyer_renderer.TOP_DISCLOSURE_HTML)

        # 3) 40~49% 거의 반값 + 단위가격 체감 (실측 시세 기준 필수)
        cap_near_half, _ = flyer_renderer.format_flyer_caption_and_buttons([{
            **base_d,
            "clean_title": "코멧 생수 500ml, 40병",
            "orig_price": 20500,
            "sale_price": 11900,
            "discount_rate": 42,
            "comparison_label": "3주 평균",
            "observed_days": 21,
            "category": "food",
            "unit_info": "병당 298원",
        }])
        self.assertTrue(cap_near_half.startswith("🔥 <b>[거의 반값 · 3주 평균 대비 42%↓] 코멧 생수 500ml · 병당 298원</b>"))
        self.assertEqual(cap_near_half.splitlines()[1], flyer_renderer.TOP_DISCLOSURE_HTML)

        # 4) IT 기기 절약액 체감 (실측 시세 기준 필수)
        cap_it, _ = flyer_renderer.format_flyer_caption_and_buttons([{
            **base_d,
            "clean_title": "벨킨 45W 보조배터리",
            "orig_price": 73400,
            "sale_price": 61400,
            "discount_rate": 16,
            "comparison_label": "3주 평균",
            "observed_days": 21,
            "category": "it",
        }])
        self.assertTrue(cap_it.startswith("💻 <b>[IT · 1.2만원↓] 벨킨 45W 보조배터리 · 61,400원 (3주 평균 대비 16%↓)</b>"))
        self.assertEqual(cap_it.splitlines()[1], flyer_renderer.TOP_DISCLOSURE_HTML)

        # 5) 커뮤니티 높은 호응
        cap_hot, _ = flyer_renderer.format_flyer_caption_and_buttons([{
            **base_d,
            "clean_title": "무선 블루투스 수면 이어폰",
            "orig_price": 13200,
            "sale_price": 9900,
            "discount_rate": 25,
            "category": "living",
            "votes": 10,
            "comments": 3,
        }])
        self.assertTrue(cap_hot.startswith("🔥 <b>[지금 인기]"))
        self.assertEqual(cap_hot.splitlines()[1], flyer_renderer.TOP_DISCLOSURE_HTML)

        # 6) 일반 식품 묶음 (체감 단가 우선 — 실측 시세 기준 있을 때만 할인율 병기)
        cap_unit, _ = flyer_renderer.format_flyer_caption_and_buttons([{
            **base_d,
            "clean_title": "코멧 생수 500ml, 20병",
            "orig_price": 11900,
            "sale_price": 8900,
            "discount_rate": 25,
            "comparison_label": "3주 평균",
            "observed_days": 21,
            "category": "food",
            "votes": 2,
            "comments": 3,
        }])
        self.assertTrue(cap_unit.startswith("🔥 <b>코멧 생수 500ml · 병당 445원 (3주 평균 대비 25%↓)</b>"))
        self.assertEqual(cap_unit.splitlines()[1], flyer_renderer.TOP_DISCLOSURE_HTML)

    def test_dealbago_secondary_verifier_fallback_and_guards(self):
        import json
        from datetime import datetime, timedelta
        from urllib.parse import quote
        import requests
        import deal_discovery as discovery

        now_dt = datetime(2026, 12, 9, 15, 0, tzinfo=discovery.KST)

        def make_dealbago_html(
            pid="555111",
            iid="222",
            vid="999",
            cur_price=14500,
            prices=None,
            shipping_badge="🚀 로켓배송",
            flight_vid=None,
            wrap_linkprice=False,
        ):
            if prices is None:
                # 15일 관측 (최근 30일 내 평균 19,600원, 최저 14,500원)
                prices = [20000] * 14 + [14500]
            base_day = now_dt.date() - timedelta(days=len(prices) - 1)
            history_arr = [
                {"price": p, "observedAt": f"{(base_day + timedelta(days=i)).isoformat()}T03:00:00Z"}
                for i, p in enumerate(prices)
            ]
            f_vid = flight_vid or vid
            flight_inner = (
                f'["$","$L3e",null,{{"productId":{pid},"vendorItemId":"{f_vid}"}}],'
                f'["$","$L61",null,{{"history":{json.dumps(history_arr, ensure_ascii=False)}}}]'
            )
            flight_escaped = json.dumps(flight_inner, ensure_ascii=False)
            raw_link = (
                f"https://link.coupang.com/re/AFFSDP?lptag=AF0935226&subid=dealbago"
                f"&pageKey={pid}&itemId={iid}&vendorItemId={vid}"
            )
            buy_href = (
                f"https://click.linkprice.com/click.php?m=coupang&tu={quote(raw_link, safe='')}"
                if wrap_linkprice else raw_link
            )
            ld_prod = json.dumps({
                "@context": "https://schema.org",
                "@type": "Product",
                "name": "딜바고 검증 테스트 상품 1개",
                "image": ["https://thumbnail.coupangcdn.com/thumbnails/remote/640x640ex/image/retail/sample.jpg"],
                "offers": {"@type": "Offer", "price": cur_price, "priceCurrency": "KRW", "availability": "https://schema.org/InStock"},
            }, ensure_ascii=False)
            return (
                f'<html><body>'
                f'<div><span>{shipping_badge}</span><h1>딜바고 검증 테스트 상품 1개</h1>'
                f'<a href="{buy_href}">쿠팡에서 구매하기</a></div>'
                f'<script type="application/ld+json">{ld_prod}</script>'
                f'<script>self.__next_f.push([1,{flight_escaped}])</script>'
                f'</body></html>'
            ).encode("utf-8")

        def make_lowchart_html(cur=14500, lo=14500, avg=20000, hi=22000, rev=200, rat=4.7, vid="999"):
            return (
                '<script type="application/ld+json">'
                f'{{"@type":"Product","sku":"555111-222","name":"로우차트 테스트 상품",'
                f'"offers":{{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":{cur}}},'
                f'"aggregateRating":{{"@type":"AggregateRating","ratingValue":{rat},"reviewCount":{rev}}},'
                '"description":"(12/9 기준)","additionalProperty":['
                f'{{"name":"관측 평균가","value":"{avg:,}원"}},'
                f'{{"name":"관측 최저가","value":"{lo:,}원"}},'
                f'{{"name":"관측 최고가","value":"{hi:,}원"}},'
                '{"name":"배송","value":"로켓배송"}]}</script>3주 평균'
                f'<a data-lc-vendor-item-id="{vid}">쿠팡에서 보기</a>'
            ).encode("utf-8")

        jirum_cand = (
            '<script type="application/ld+json">{"@type":"Product","offers":{"priceCurrency":"KRW",'
            '"availability":"https://schema.org/InStock","price":14500,"seller":{"name":"쿠팡"}}}</script>'
            '<script type="application/ld+json">{"@type":"ItemPage","isBasedOn":"https://eomisae.co.kr/os/10",'
            '"datePublished":"2026-12-09T14:30:00+09:00"}</script>'
            '<a href="https://link.coupang.com/re/AFFSDP?pageKey=555111&itemId=222&vendorItemId=999">구매하러 가기</a>'
        ).encode("utf-8")

        resp_404 = requests.Response()
        resp_404.status_code = 404
        http_404 = requests.HTTPError("404 Not Found", response=resp_404)

        resp_429 = requests.Response()
        resp_429.status_code = 429
        http_429 = requests.HTTPError("429 Too Many Requests", response=resp_429)

        # 1) 지름알림 + 로우차트 404 -> 딜바고 30일 이력 폴백 성공
        db_html = make_dealbago_html(wrap_linkprice=True)
        res_404_fb = discovery.parse_candidate(
            "https://jirum-alarm.com/products/10",
            lambda u: jirum_cand if "jirum-alarm.com" in u else ((_ for _ in ()).throw(http_404) if "lowchart.com" in u else db_html),
            push_deals.clean_coupang_url,
            now=now_dt,
        )
        expected_avg = (20000 * 14 + 14500) // 15
        self.assertEqual(res_404_fb["baseline_source"], "dealbago")
        self.assertEqual(res_404_fb["comparison_label"], "15일 평균")
        self.assertEqual(res_404_fb["comparison_price"], expected_avg)
        self.assertEqual(res_404_fb["observed_min"], 14500)
        self.assertEqual(res_404_fb["observed_days"], 15)
        self.assertEqual(res_404_fb["extracted_shipping"], "와우회원 무료배송")

        # 2) 지름알림 + 로우차트 HTTP 429 일시 차단 -> 딜바고 폴백 성공
        res_429_fb = discovery.parse_candidate(
            "https://jirum-alarm.com/products/10",
            lambda u: jirum_cand if "jirum-alarm.com" in u else ((_ for _ in ()).throw(http_429) if "lowchart.com" in u else db_html),
            push_deals.clean_coupang_url,
            now=now_dt,
        )
        self.assertEqual(res_429_fb["baseline_source"], "dealbago")
        self.assertEqual(res_429_fb["comparison_label"], "15일 평균")

        # 3) 딜바고 후보 + 로우차트 404 -> 이미 받아둔 raw_page 재사용(딜바고 1회만 fetch) + strict 통과
        fetch_counts = {"dealbago": 0, "lowchart": 0}

        def fetch_once(u):
            if "dealbago.com" in u:
                fetch_counts["dealbago"] += 1
                return make_dealbago_html()
            fetch_counts["lowchart"] += 1
            raise http_404

        res_db_reuse = discovery.parse_candidate(
            "https://dealbago.com/coupang/555111?opt=999",
            fetch_once,
            push_deals.clean_coupang_url,
            now=now_dt,
        )
        self.assertEqual(fetch_counts["dealbago"], 1)
        self.assertEqual(fetch_counts["lowchart"], 1)
        self.assertEqual(res_db_reuse["baseline_source"], "dealbago")
        self.assertEqual(res_db_reuse["comparison_label"], "15일 평균")

        # 4) 로우차트 영구 품질 거부(리뷰부족/스파이크/최저가초과)는 딜바고 폴백으로 우회 금지
        for reason, lc_page in (
            ("low_review_trust", make_lowchart_html(rev=40, rat=4.8)),
            ("price_manipulation_spike", make_lowchart_html(lo=10000, avg=15000, hi=35000)),
            ("above_observed_low", make_lowchart_html(cur=14500, lo=10000, avg=20000, hi=22000)),
        ):
            called_db = {"cnt": 0}

            def fetch_no_bypass(u, page=lc_page, counter=called_db):
                if "dealbago.com" in u:
                    counter["cnt"] += 1
                    return db_html
                return page

            res_rej = discovery.lookup_api_verified_chart_baseline(
                "555111", "222", "999", 14500, fetch_no_bypass, now=now_dt,
            )
            self.assertEqual(res_rej["skip_reason"], reason)
            self.assertEqual(called_db["cnt"], 0)

        # 5) 딜바고 잘못된 ?opt=(다른 vendorItemId 200 기본 폴백) 거부 -> unverified_option
        res_wrong_opt = discovery._dealbago_detail(
            "555111", "222", "888888", 14500,
            lambda _u: make_dealbago_html(vid="999"),
            now_dt,
            strict_automated=True,
        )
        self.assertEqual(res_wrong_opt["skip_reason"], "unverified_option")

        # 6) 딜바고 표본 부족 / 스파이크 조작 / 30일 최저가 +3% 초과 / 비로켓 미확인 배송 거부
        res_short = discovery._dealbago_detail(
            "555111", "222", "999", 14500,
            lambda _u: make_dealbago_html(prices=[20000] * 10 + [14500]),
            now_dt,
            strict_automated=True,
        )
        self.assertEqual(res_short["skip_reason"], "no_baseline_yet")

        res_spike = discovery._dealbago_detail(
            "555111", "222", "999", 14500,
            lambda _u: make_dealbago_html(prices=[45000] * 14 + [14500]),
            now_dt,
            strict_automated=True,
        )
        self.assertEqual(res_spike["skip_reason"], "price_manipulation_spike")

        res_above_low = discovery._dealbago_detail(
            "555111", "222", "999", 14500,
            lambda _u: make_dealbago_html(cur_price=14500, prices=[13500] * 13 + [20000, 14500]),
            now_dt,
            strict_automated=True,
        )
        self.assertEqual(res_above_low["skip_reason"], "above_observed_low")

        res_no_ship = discovery._dealbago_detail(
            "555111", "222", "999", 14500,
            lambda _u: make_dealbago_html(shipping_badge="일반배송"),
            now_dt,
            strict_automated=True,
        )
        self.assertEqual(res_no_ship["skip_reason"], "unconfirmed_shipping")

        # 7) _is_discovery_blocked 쿨다운 분리 (lowchart·dealbago만 차단 시 geniealert가 살아 있으면 jirum 유지, 3개 모두 차단 시 jirum 차단)
        with tempfile.TemporaryDirectory() as td:
            db = price_history.PriceHistoryDB(os.path.join(td, "hist.db"))
            cd_now = datetime.now(discovery.KST)
            db.set_source_cooldown("lowchart", 429, 60, reason="http_429", now=cd_now)
            self.assertIsNone(push_deals._is_discovery_blocked("dealbago", db))
            self.assertIsNone(push_deals._is_discovery_blocked("jirum", db))
            db.set_source_cooldown("dealbago", 429, 60, reason="http_429", now=cd_now)
            self.assertIsNotNone(push_deals._is_discovery_blocked("dealbago", db))
            self.assertIsNone(push_deals._is_discovery_blocked("jirum", db))
            db.set_source_cooldown("geniealert", 429, 60, reason="http_429", now=cd_now)
            self.assertIsNotNone(push_deals._is_discovery_blocked("jirum", db))

            # 8) evaluate_deal_quality, goldbox_auto, rank_surge의 실제 관측 일수 평균 & 딜바고 폴백 연동
            ev_db = push_deals.evaluate_deal_quality(
                {"votes": 0, "comments": 0, "comparison_price": 20000, "comparison_label": "30일 평균", "observed_days": 30, "baseline_source": "dealbago"},
                "jirum",
                {"orig_price": 0, "final_price": 14500, "discount_rate": 0, "shipping_fee": 0, "shipping_label": "와우 무료배송", "shipping_type": "free"},
                "딜바고 폴백 테스트 1개",
                "",
                option_key="pid:555111:vid:999",
            )
            self.assertTrue(ev_db["passed"])
            self.assertEqual(ev_db["comparison_label"], "30일 평균")
            self.assertIn("딜바고 동일 옵션 30일 평균", ev_db["evidence_note"])

            gb_rows = {
                "rCode": "0",
                "data": [{
                    "productId": 88101,
                    "productName": "딜바고 폴백 골드박스 1개",
                    "productPrice": 18900,
                    "isRocket": True,
                    "isFreeShipping": True,
                    "categoryName": "생활용품",
                    "productUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF2356751&pageKey=88101&itemId=1&vendorItemId=2",
                }],
            }
            gb_q = []
            with patch.object(push_deals.coupang_api, "get_goldbox_products", return_value=gb_rows), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/gb881"), \
                 patch.object(push_deals, "register_tracked_link", return_value="https://hotpang-click.workers.dev/r/ignore"), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_flyer_queue"):
                gb_stat = push_deals.run_goldbox_autonomous_scan(
                    set(), db, gb_q, now_dt=now_dt,
                    baseline_lookup=lambda pid, *_a, **_k: {
                        "coupang_url": f"https://www.coupang.com/vp/products/{pid}?itemId=1&vendorItemId=2",
                        "comparison_price": 26000,
                        "comparison_label": "30일 평균",
                        "baseline_source": "dealbago",
                        "observed_days": 14,
                        "observed_min": 18900,
                        "review_count": 0,
                        "rating_value": 0.0,
                    },
                )
            self.assertEqual(gb_stat["passed"], 1)
            self.assertEqual(gb_q[0]["comparison_label"], "14일 평균")

            rs_rows = {
                "rCode": "0",
                "data": [{
                    "productId": 88201,
                    "productName": "딜바고 폴백 급등템 1개",
                    "productPrice": 18900,
                    "isRocket": True,
                    "isFreeShipping": True,
                    "categoryName": "생활용품",
                    "productUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF2356751&pageKey=88201&itemId=1&vendorItemId=2",
                }],
            }
            rs_q = []
            with patch.object(push_deals, "CATEGORY_BEST_SHADOW_IDS", (1010,)), \
                 patch.object(push_deals.coupang_api, "get_best_category_products", return_value=rs_rows), \
                 patch.object(db, "record_and_detect_rank_surge", return_value={"has_category_history": True, "rank_delta": 30, "is_new_entry": False}), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/rs882"), \
                 patch.object(push_deals, "register_tracked_link", return_value="https://hotpang-click.workers.dev/r/ignore"), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_flyer_queue"):
                rs_stat = push_deals.run_rank_surge_cold_start_verify(
                    set(), db, rs_q, now_dt=now_dt,
                    baseline_lookup=lambda pid, *_a, **_k: {
                        "coupang_url": f"https://www.coupang.com/vp/products/{pid}?itemId=1&vendorItemId=2",
                        "comparison_price": 28000,
                        "comparison_label": "30일 평균",
                        "baseline_source": "dealbago",
                        "observed_days": 14,
                        "observed_min": 18900,
                        "review_count": 0,
                        "rating_value": 0.0,
                    },
                )
            self.assertEqual(rs_stat["passed"], 1)
            self.assertEqual(rs_q[0]["comparison_label"], "14일 평균")

    @patch.object(push_deals, "ENABLE_SCHEDULED_FLYER_SLOTS", True)
    def test_scheduled_three_slots_category_split_brand_guard_and_dm_split(self):
        import tempfile
        from datetime import datetime
        from pathlib import Path
        from price_history import PriceHistoryDB

        kst = push_deals.KST
        q_dummy = [{"deal_id": "d1", "clean_title": "농심 신라면 20봉", "queued_at": 100}]

        # 1) 1·2·3차 정기 슬롯(08·12·19시, 각 45분 윈도우) 판별 및 중복 방지
        self.assertEqual(
            push_deals.should_flush_partial_queue(q_dummy, now_dt=datetime(2026, 12, 8, 7, 59, tzinfo=kst)),
            (False, "waiting_scheduled_slot"),
        )
        self.assertEqual(
            push_deals.should_flush_partial_queue(q_dummy, now_dt=datetime(2026, 12, 8, 8, 5, tzinfo=kst)),
            (True, "scheduled_slot_1"),
        )
        self.assertEqual(
            push_deals.should_flush_partial_queue(
                q_dummy,
                now_dt=datetime(2026, 12, 8, 8, 20, tzinfo=kst),
                quota={"flushed_slots": ["20261208:1"]},
            ),
            (False, "waiting_scheduled_slot"),
        )
        self.assertEqual(
            push_deals.should_flush_partial_queue(q_dummy, now_dt=datetime(2026, 12, 8, 12, 10, tzinfo=kst)),
            (True, "scheduled_slot_2"),
        )
        self.assertEqual(
            push_deals.should_flush_partial_queue(q_dummy, now_dt=datetime(2026, 12, 8, 19, 25, tzinfo=kst)),
            (True, "scheduled_slot_3"),
        )
        self.assertEqual(
            push_deals.should_flush_partial_queue(q_dummy, now_dt=datetime(2026, 12, 8, 19, 45, tzinfo=kst)),
            (False, "waiting_scheduled_slot"),
        )

        # 2) 비메이저 브랜드 정가 부풀리기/쿠폰 반값 방어
        fake_coupon = push_deals.evaluate_deal_quality(
            {"votes": 2, "downvotes": 0, "comments": 3},
            "ppomppu",
            {
                "orig_price": 36000,
                "final_price": 14760,
                "discount_rate": 59,
                "shipping_fee": 0,
                "shipping_type": "free",
                "price_condition": "쿠폰할인",
            },
            "클룹 제로소다 포도 355ml 24캔 쿠폰할인",
            "",
        )
        self.assertFalse(fake_coupon["passed"])
        self.assertEqual(fake_coupon["reason"], "wait")

        fake_vs_market = push_deals.evaluate_deal_quality(
            {"votes": 2, "downvotes": 0, "comments": 3, "comparison_price": 16000},
            "ppomppu",
            {
                "orig_price": 36000,
                "final_price": 14760,
                "discount_rate": 59,
                "shipping_fee": 0,
                "shipping_type": "free",
                "price_condition": "쿠폰할인",
            },
            "클룹 제로소다 포도 355ml 24캔",
            "",
        )
        self.assertFalse(fake_vs_market["passed"])
        self.assertEqual(fake_vs_market["reason"], "low_discount")

        adjusted_market = push_deals.evaluate_deal_quality(
            {
                "votes": 3,
                "downvotes": 0,
                "comments": 3,
                "comparison_price": 24000,
                "comparison_label": "30일 평균",
                "baseline_source": "lowchart",
            },
            "ruliweb",
            {
                "orig_price": 36000,
                "final_price": 14400,
                "discount_rate": 60,
                "shipping_fee": 0,
                "shipping_type": "free",
            },
            "모르는브랜드 제로소다 355ml 24캔",
            "",
        )
        self.assertTrue(adjusted_market["passed"])
        self.assertTrue(adjusted_market.get("use_market_baseline"))
        self.assertEqual(adjusted_market["baseline_price"], 24000)
        self.assertEqual(adjusted_market["observed_disc_rate"], 40)

        major_brand = push_deals.evaluate_deal_quality(
            {"votes": 2, "downvotes": 0, "comments": 2},
            "arca",
            {
                "orig_price": 30000,
                "final_price": 13500,
                "discount_rate": 55,
                "shipping_fee": 0,
                "shipping_type": "free",
            },
            "코카콜라 제로 355ml 24캔",
            "",
        )
        self.assertTrue(major_brand["passed"])

        # 3) 대란 속보 단독 기준: 단순 쿠팡 취소선 정가 제외, 커뮤니티 반응 폭발·시세 검증 고가 급락만 허용 + 근거 문구 필수
        import flyer_renderer as _fr

        self.assertFalse(push_deals._is_breaking_solo_eligible({
            "source": "ppomppu",
            "clean_title": "클룹 제로소다 355ml 24캔",
            "orig_price": 36000,
            "sale_price": 14760,
            "discount_rate": 59,
            "votes": 3,
            "comments": 4,
            "downvotes": 0,
        }))
        comm_boom_item = {
            "source": "arca",
            "clean_title": "코카콜라 제로 355ml 24캔",
            "orig_price": 22900,
            "sale_price": 11900,
            "discount_rate": 48,
            "comparison_label": "30일 평균",
            "unit_info": "캔당 495원",
            "shipping_label": "와우 무료배송",
            "deeplink": "https://link.coupang.com/a/coke24",
            "votes": 22,
            "comments": 34,
            "downvotes": 0,
        }
        self.assertTrue(push_deals._is_breaking_solo_eligible(comm_boom_item))
        comm_boom_item["breaking_reason"] = push_deals._build_breaking_reason(comm_boom_item)
        comm_cap, _ = _fr.format_flyer_caption_and_buttons([comm_boom_item], batch_mode="breaking_solo")
        self.assertIn("📌 <b>속보 근거</b>: 커뮤니티 반응 폭발 (추천 22 · 댓글 34)", comm_cap)

        self.assertFalse(push_deals._is_breaking_solo_eligible({
            "source": "arca",
            "clean_title": "코카콜라 제로 355ml 24캔",
            "orig_price": 30000,
            "sale_price": 12000,
            "discount_rate": 60,
            "votes": 20,
            "comments": 10,
            "downvotes": 5,
        }))
        # 단순 쿠팡 취소선 정가만 있는 유명 브랜드 노트북/옴니북3은 대란 속보 제외
        self.assertFalse(push_deals._is_breaking_solo_eligible({
            "source": "coolenjoy",
            "clean_title": "삼성전자 갤럭시북4 프로 16인치",
            "orig_price": 1500000,
            "sale_price": 1150000,
            "discount_rate": 23,
            "comparison_label": "",
            "votes": 4,
            "comments": 3,
            "downvotes": 0,
        }))
        self.assertFalse(push_deals._is_breaking_solo_eligible({
            "source": "arca",
            "clean_title": "HP옴니북3 16 R5 40 16GB 512GB",
            "orig_price": 1049000,
            "sale_price": 779000,
            "discount_rate": 25,
            "comparison_label": "",
            "votes": 2,
            "comments": 3,
            "downvotes": 0,
        }))
        # 실제 시세(30일 평균) 검증된 고가 급락이어도 커뮤니티 반응이 적으면 대란 속보 제외 (추천 폭발 시에만 허용 + 급락 근거 병기)
        verified_plunge_item = {
            "source": "coolenjoy",
            "clean_title": "삼성전자 갤럭시북4 프로 16인치 16GB 512GB",
            "orig_price": 1400000,
            "sale_price": 1190000,
            "discount_rate": 15,
            "comparison_label": "30일 평균",
            "observed_days": 30,
            "is_30d_low": True,
            "shipping_label": "와우 무료배송",
            "deeplink": "https://link.coupang.com/a/gbook16",
            "votes": 4,
            "comments": 3,
            "downvotes": 0,
        }
        self.assertFalse(push_deals._is_breaking_solo_eligible(verified_plunge_item))
        verified_plunge_boom_item = {
            **verified_plunge_item,
            "votes": 22,
            "comments": 18,
        }
        self.assertTrue(push_deals._is_breaking_solo_eligible(verified_plunge_boom_item))
        verified_plunge_boom_item["breaking_reason"] = push_deals._build_breaking_reason(verified_plunge_boom_item)
        plunge_cap, _ = _fr.format_flyer_caption_and_buttons([verified_plunge_boom_item], batch_mode="breaking_solo")
        self.assertIn("커뮤니티 반응 폭발 (추천 22 · 댓글 18)", plunge_cap)
        self.assertIn("최근 30일 평균(1,400,000원) 대비 21만원 급락 · 30일 관측 최저가", plunge_cap)

        self.assertFalse(push_deals._is_breaking_solo_eligible({
            "source": "ruliweb",
            "clean_title": "무명브랜드 프리미엄 가습기",
            "orig_price": 500000,
            "sale_price": 250000,
            "discount_rate": 50,
            "votes": 2,
            "comments": 1,
            "downvotes": 0,
        }))

        # 3-1) HP옴니북3·광동진한헛개차 분류 및 고가 시세 교정 검증
        self.assertEqual(push_deals.alert_category({"clean_title": "HP옴니북3 16 R5 40 16GB 512GB"}), "it")
        self.assertEqual(push_deals.alert_category({"clean_title": "광동진한헛개차 무라벨 그린, 330ml, 20개"}), "food")
        omnibook_eval = push_deals.evaluate_deal_quality(
            {
                "votes": 2,
                "downvotes": 0,
                "comments": 3,
                "comparison_price": 939000,
                "comparison_label": "3주 평균",
                "baseline_source": "jirum",
            },
            "arca",
            {
                "orig_price": 1049000,
                "final_price": 779000,
                "discount_rate": 25,
                "shipping_fee": 0,
                "shipping_type": "wow_free",
            },
            "HP옴니북3 16 R5 40 16GB 512GB",
            "",
        )
        self.assertFalse(omnibook_eval["passed"])
        self.assertEqual(omnibook_eval["reason"], "it_option")
        self.assertFalse(push_deals._is_breaking_solo_eligible({
            "source": "arca",
            "clean_title": "HP옴니북3 16 R5 40 16GB 512GB",
            "orig_price": omnibook_eval["baseline_price"],
            "sale_price": 779000,
            "discount_rate": omnibook_eval["observed_disc_rate"],
            "comparison_label": omnibook_eval.get("comparison_label", ""),
            "is_30d_low": False,
            "votes": 2,
            "comments": 3,
            "downvotes": 0,
        }))

        # 4) 1·2·3차 슬롯 flush: 식품/생활 묶음 분리 + IT 단독 최대 2건 + 품절·가격인상 제외 + 미선택 폐기
        slot1_dt = datetime(2026, 12, 8, 8, 5, tzinfo=kst)
        slot1_ts = int(slot1_dt.timestamp())
        base_fields = {
            "short_title": "상품",
            "shipping_label": "무료배송",
            "queued_at": slot1_ts - 600,
        }
        queue = [
            {**base_fields, "deal_id": "f1", "product_id": "1001", "source": "arca", "source_url": "https://arca.live/1", "clean_title": "농심 신라면 20봉", "orig_price": 20000, "sale_price": 13000, "discount_rate": 35, "votes": 10, "comments": 4, "deeplink": "https://link.coupang.com/a/f1"},
            {**base_fields, "deal_id": "f2", "product_id": "1002", "source": "arca", "source_url": "https://arca.live/2", "clean_title": "오뚜기 진라면 40봉", "orig_price": 30000, "sale_price": 19500, "discount_rate": 35, "votes": 9, "comments": 3, "deeplink": "https://link.coupang.com/a/f2"},
            {**base_fields, "deal_id": "f3", "product_id": "1003", "source": "arca", "source_url": "https://arca.live/3", "clean_title": "동원 참치 10캔", "orig_price": 25000, "sale_price": 16000, "discount_rate": 36, "votes": 8, "comments": 3, "deeplink": "https://link.coupang.com/a/f3"},
            {**base_fields, "deal_id": "f4", "product_id": "1004", "source": "arca", "source_url": "https://arca.live/4", "clean_title": "매일 두유 24팩", "orig_price": 22000, "sale_price": 14000, "discount_rate": 36, "votes": 7, "comments": 2, "deeplink": "https://link.coupang.com/a/f4"},
            {**base_fields, "deal_id": "f5_drop", "product_id": "1005", "source": "arca", "source_url": "https://arca.live/5", "clean_title": "무명 식품 양념소스 1kg", "orig_price": 15000, "sale_price": 10500, "discount_rate": 30, "votes": 1, "comments": 0, "deeplink": "https://link.coupang.com/a/f5"},
            {**base_fields, "deal_id": "l1_live", "product_id": "2001", "source": "ppomppu", "source_url": "https://ppom.kr/1", "clean_title": "다우니 섬유유연제 4L", "orig_price": 25000, "sale_price": 15000, "discount_rate": 40, "votes": 8, "comments": 4, "deeplink": "https://link.coupang.com/a/l1"},
            {**base_fields, "deal_id": "l2_closed", "product_id": "2002", "source": "ppomppu", "source_url": "https://closed.example/1", "clean_title": "크리넥스 화장지 30롤", "orig_price": 24000, "sale_price": 15000, "discount_rate": 37, "votes": 12, "comments": 5, "deeplink": "https://link.coupang.com/a/l2"},
            {**base_fields, "deal_id": "l3_priceup", "product_id": "2003", "source": "lowchart", "source_url": "https://lowchart.kr/1", "clean_title": "피죤 세탁세제 3L", "orig_price": 20000, "sale_price": 10000, "discount_rate": 50, "votes": 12, "comments": 5, "deeplink": "https://link.coupang.com/a/l3"},
            {**base_fields, "deal_id": "it1", "product_id": "3001", "source": "coolenjoy", "source_url": "https://cool.kr/1", "clean_title": "로지텍 MX 마스터 3S", "orig_price": 139000, "sale_price": 99000, "discount_rate": 28, "votes": 11, "comments": 6, "deeplink": "https://link.coupang.com/a/it1"},
            {**base_fields, "deal_id": "it2", "product_id": "3002", "source": "coolenjoy", "source_url": "https://cool.kr/2", "clean_title": "삼성전자 990 PRO SSD 2TB", "orig_price": 290000, "sale_price": 219000, "discount_rate": 24, "votes": 9, "comments": 5, "deeplink": "https://link.coupang.com/a/it2"},
            {**base_fields, "deal_id": "it3_drop", "product_id": "3003", "source": "coolenjoy", "source_url": "https://cool.kr/3", "clean_title": "무명 USB 허브 4포트", "orig_price": 25000, "sale_price": 18000, "discount_rate": 28, "votes": 1, "comments": 0, "deeplink": "https://link.coupang.com/a/it3"},
        ]
        sent_modes = []
        sent_captions = []

        def _fake_refresh(probe, _dt):
            if probe.get("deal_id") == "l3_priceup":
                probe["quoted_price"] = 12000

        with tempfile.TemporaryDirectory() as td:
            quota_path = Path(td) / "quota.json"
            queue_path = Path(td) / "queue.json"
            quota = {"date": "20261208", "community_sent": 0, "goldbox_sent": 0, "lowchart_sent": 0, "dealbago_sent": 0, "last_community_ts": 0, "flushed_slots": []}
            with patch.object(push_deals, "QUOTA_FILE", str(quota_path)), \
                 patch.object(push_deals, "QUEUE_FILE", str(queue_path)), \
                 patch.object(push_deals, "_count_d1_slot_posts_sent", return_value=(0, 0)), \
                 patch.object(push_deals, "_filter_d1_already_published", side_effect=lambda b, **_kw: b), \
                 patch.object(push_deals, "_is_source_post_closed", side_effect=lambda _s, url, **_kw: "closed.example" in url), \
                 patch.object(push_deals, "_refresh_posted_price", side_effect=_fake_refresh), \
                 patch.object(push_deals, "render_hotdeal_flyer", return_value=b"PNG"), \
                 patch.object(
                     push_deals,
                     "format_flyer_caption_and_buttons",
                     side_effect=lambda b, **kw: (sent_modes.append(kw.get("batch_mode", "")), ("CAP_" + str(kw.get("batch_mode", "")), []))[1],
                 ), \
                 patch.object(push_deals, "send_telegram_photo_bytes", side_effect=lambda _c, _p, cap, _kb, **opts: sent_captions.append(cap) or True), \
                 patch.object(push_deals, "_register_posted_batch"), \
                 patch.object(push_deals.time, "sleep"):
                sent_cnt = push_deals.flush_flyer_queue(
                    queue, quota, now_dt=slot1_dt, now_ts=slot1_ts
                )
        self.assertEqual(sent_cnt, 7)
        self.assertEqual(sent_modes, ["slot_1_food", "slot_1_living", "it_solo", "it_solo"])
        self.assertEqual(len(queue), 2)
        self.assertTrue({"l2_closed", "l3_priceup"}.isdisjoint(it["deal_id"] for it in queue))
        self.assertIn("20261208:1", quota["flushed_slots"])

        # 다른 실행기가 한도까지 송출한 경우에도 미발송 후보를 보존한다.
        slot2_dt = datetime(2026, 12, 8, 12, 5, tzinfo=kst)
        slot2_ts = int(slot2_dt.timestamp())
        q_full = [{**base_fields, "queued_at": slot2_ts - 300, "deal_id": "extra_1", "product_id": "9001", "source": "arca", "clean_title": "농심 너구리 20봉", "orig_price": 20000, "sale_price": 14000, "discount_rate": 30, "deeplink": "https://link.coupang.com/a/ex1"}]
        quota_done = {"date": "20261208", "community_sent": 0, "goldbox_sent": 0, "lowchart_sent": 0, "dealbago_sent": 0, "last_community_ts": 0, "flushed_slots": []}
        with patch.object(push_deals, "_count_d1_slot_posts_sent", return_value=(2, 2)), \
             patch.object(push_deals, "save_flyer_queue"), \
             patch.object(push_deals, "save_post_quota"):
            sent_zero = push_deals.flush_flyer_queue(
                q_full, quota_done, now_dt=slot2_dt, now_ts=slot2_ts
            )
        self.assertEqual(sent_zero, 0)
        self.assertEqual([it["deal_id"] for it in q_full], ["extra_1"])
        self.assertIn("20261208:2", quota_done["flushed_slots"])

        # 5) 큐 적재 시 즉시 분야 DM(enqueue_category_alerts) 호출 검증
        with tempfile.TemporaryDirectory() as td:
            db = PriceHistoryDB(str(Path(td) / "dm_split.db"))
            points = [(datetime.now(kst).date() - push_deals.timedelta(days=n), 139000)
                      for n in range(8, 0, -1)]
            enqueued_payloads = []
            fq = []
            with patch.object(push_deals.it_market, "external_snapshot", return_value=(points, 99000)), \
                 patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_ocr_cache"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/it99"), \
                 patch.object(push_deals, "enqueue_category_alerts", side_effect=lambda cat_items, **_kw: enqueued_payloads.append(cat_items) or True):
                ok_queued = push_deals.process_deal(
                    {"id": "arca_it_dm", "title": "로지텍 MX Master 3S 무선마우스 99,000원", "link": "https://arca.live/b/hotdeal/99", "votes": 5, "downvotes": 0, "comments": 3},
                    lambda _u: {"coupang_url": "https://www.coupang.com/vp/products/991100?itemId=1&vendorItemId=2", "body_text": "정가 139,000원 -> 특가 99,000원 무료배송", "extracted_shipping": "무료배송"},
                    "arca",
                    set(),
                    flyer_queue=fq,
                    ocr_cache={},
                )
        self.assertTrue(ok_queued)
        self.assertEqual(len(fq), 1)
        self.assertEqual(len(enqueued_payloads), 1)
        self.assertEqual(enqueued_payloads[0][0]["category"], "it")
        self.assertEqual(enqueued_payloads[0][0]["event_key"], "deal:arca_it_dm")

    def test_runner_source_split_and_gha_closed_post_checks(self):
        dummy_lowchart = lambda row: row
        gha_sources = [src for _, _, src in push_deals._build_runner_sources(False, dummy_lowchart)]
        with patch.object(push_deals, "ENABLE_FMKOREA_SOURCE", False):
            kr_default = [src for _, _, src in push_deals._build_runner_sources(True, dummy_lowchart)]
        self.assertNotIn("fmkorea", kr_default)
        with patch.object(push_deals, "ENABLE_FMKOREA_SOURCE", True):
            kr_sources = [src for _, _, src in push_deals._build_runner_sources(True, dummy_lowchart)]

        for s in ("dealbago", "dealbago_comm", "whatdeal", "ohmyget", "dealspot", "lowchart", "ruliweb", "dealbada", "clien"):
            self.assertIn(s, gha_sources)
        for s in ("arca", "ppomppu", "jirum", "fmkorea", "coolenjoy", "city", "eomisae"):
            self.assertNotIn(s, gha_sources)

        for s in ("arca", "jirum", "ppomppu", "fmkorea", "etoland", "dogdrip", "geniealert", "coolenjoy", "ruliweb", "clien", "city", "eomisae", "lowchart"):
            self.assertIn(s, kr_sources)
        for s in ("dealbago", "dealbago_comm", "whatdeal", "ohmyget", "dealspot"):
            self.assertNotIn(s, kr_sources)

        # GHA에서 lowchart·dealbago 종료 여부는 직접 점검하고, jirum·coolenjoy·arca·fmkorea는 스킵한다.
        for enabled_src, url in (
            ("lowchart", "https://www.lowchart.com/1234-5678"),
            ("dealbago", "https://dealbago.com/coupang/1234"),
        ):
            post = {"message_id": 801, "items": [{"source": enabled_src, "source_url": url, "product_id": "1234"}]}
            with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
                 patch.object(push_deals, "fetch_active_posted_messages", return_value=[post]), \
                 patch.object(push_deals, "_is_source_post_closed", return_value=False) as chk_mock, \
                 patch.object(push_deals, "update_posted_message") as upd_mock, \
                 patch.object(push_deals, "record_post_check_attempt") as attempt:
                self.assertEqual(push_deals.check_and_mark_closed_posts(), 0)
                chk_mock.assert_called_once_with(enabled_src, url, "")
                upd_mock.assert_not_called()
                attempt.assert_called_once_with(801)

        for blocked_src, url in (
            ("arca", "https://arca.live/b/hotdeal/1"),
            ("fmkorea", "https://www.fmkorea.com/1"),
            ("jirum", "https://jirum-alarm.com/products/1"),
            ("coolenjoy", "https://coolenjoy.net/bbs/jirum/1"),
        ):
            post = {"message_id": 802, "items": [{"source": blocked_src, "source_url": url, "product_id": "1"}]}
            with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
                 patch.object(push_deals, "fetch_active_posted_messages", return_value=[post]), \
                 patch.object(push_deals, "_is_source_post_closed") as chk_mock, \
                 patch.object(push_deals, "update_posted_message") as upd_mock, \
                 patch.object(push_deals, "record_post_check_attempt") as attempt:
                self.assertEqual(push_deals.check_and_mark_closed_posts(), 0)
                chk_mock.assert_not_called()
                upd_mock.assert_not_called()
                attempt.assert_not_called()

    def test_ci_ephemeral_403_handling_for_lowchart_and_dealbago(self):
        from types import SimpleNamespace

        for src in ("lowchart", "dealbago"):
            with tempfile.TemporaryDirectory() as td, \
                 patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
                 patch.object(push_deals, "_RUN_BLOCKED_SOURCES", set()):
                db = price_history.PriceHistoryDB(os.path.join(td, "ci_cd.db"))
                with patch.object(push_deals, "get_price_db", return_value=db):
                    # 1) HTTP 403은 현재 회차만 차단하고 DB 영구 쿨다운에는 기록하지 않는다.
                    push_deals._record_source_http_block(src, SimpleNamespace(status_code=403, headers={}))
                    self.assertIn(src, push_deals._RUN_BLOCKED_SOURCES)
                    self.assertIsNone(db.get_source_cooldown(src))

                    # 2) 캐시된 기존 HTTP 403 쿨다운은 다음 CI 회차 시작 시 자동 해제된다.
                    push_deals._RUN_BLOCKED_SOURCES.clear()
                    db.set_source_cooldown(src, 403, 120, reason="http_403")
                    self.assertIsNotNone(db.get_source_cooldown(src))
                    self.assertIsNone(push_deals._is_source_blocked_this_run(src, db))
                    self.assertIsNone(db.get_source_cooldown(src))

                    # 3) HTTP 429 속도 제한은 CI에서도 DB 쿨다운을 유지·기록한다.
                    push_deals._record_source_http_block(src, SimpleNamespace(status_code=429, headers={"Retry-After": "120"}))
                    push_deals._RUN_BLOCKED_SOURCES.clear()
                    cd_429 = push_deals._is_source_blocked_this_run(src, db)
                    self.assertIsNotNone(cd_429)
                    self.assertEqual(int(cd_429["status_code"]), 429)

    def test_high_discount_solo_option1_rules_rendering_and_dispatch(self):
        from datetime import datetime, timedelta, timezone
        import io
        from PIL import Image
        import flyer_renderer

        kst = timezone(timedelta(hours=9))
        base_dt = datetime(2026, 12, 10, 14, 0, tzinfo=kst)
        gen_series = [
            [(base_dt - timedelta(days=i)).strftime("%Y-%m-%d"), 19000 + (i % 3) * 300]
            for i in range(8, 0, -1)
        ] + [[base_dt.strftime("%Y-%m-%d"), 10800]]
        it_series = [
            [(base_dt - timedelta(days=i)).strftime("%Y-%m-%d"), 220000 + (i % 3) * 2000]
            for i in range(8, 0, -1)
        ] + [[base_dt.strftime("%Y-%m-%d"), 174000]]
        it_vip_series = [
            [(base_dt - timedelta(days=i)).strftime("%Y-%m-%d"), 359000 + (i % 3) * 3000]
            for i in range(8, 0, -1)
        ] + [[base_dt.strftime("%Y-%m-%d"), 273000]]

        gen_item = {
            "deal_id": "db_gen_1",
            "product_id": "1000001",
            "option_key": "pid:1000001:vid:2000001",
            "source": "dealbago",
            "clean_title": "농심 신라면 120g 20봉",
            "short_title": "농심 신라면 20봉",
            "orig_price": 19000,
            "sale_price": 10800,
            "discount_rate": 43,
            "comparison_label": "30일 평균",
            "observed_days": 30,
            "is_30d_low": True,
            "shipping_fee": 0,
            "shipping_type": "wow_free",
            "shipping_label": "와우 무료배송",
            "deeplink": "https://link.coupang.com/a/gen1",
            "is_recognized_brand": True,
            "review_count": 250,
            "rating_value": 4.8,
            "votes": 0,
            "downvotes": 0,
            "comments": 0,
            "trap_hits": 0,
            "price_history_points": gen_series,
        }
        self.assertTrue(push_deals._is_high_discount_solo_eligible(gen_item, quota={"high_discount_solo_sent": 0}))
        gen_item["high_discount_reason"] = flyer_renderer.build_high_discount_solo_reason(gen_item)
        gen_cap, gen_kb = flyer_renderer.format_flyer_caption_and_buttons(
            [gen_item], include_bot_footer=True, batch_mode="high_discount_solo"
        )
        self.assertIn("⚡ <b>[초특가 단독 · 30일 평균 대비 43%↓]", gen_cap)
        self.assertIn("📌 <b>특가 근거</b>:", gen_cap)
        self.assertNotIn("대란 속보", gen_cap)
        self.assertNotIn("workers.dev", str(gen_kb))
        gen_png = flyer_renderer.render_hotdeal_flyer([gen_item], batch_mode="high_discount_solo")
        self.assertEqual(Image.open(io.BytesIO(gen_png)).size, (780, 526))

        # 20만원+ & 20%↑ & 3만원↑ 고가·IT 초특가 단독 (22만원->17.4만원 / 35.9만원->27.3만원)
        for orig_v, sale_v, disc_v, ser_v, exp_save_txt in (
            (220000, 174000, 21, it_series, "4.6만원↓"),
            (359000, 273000, 24, it_vip_series, "8.6만원↓"),
        ):
            it_item = dict(
                gen_item,
                deal_id=f"dt_it_{orig_v}",
                source="direct_tracker",
                clean_title="삼성전자 갤럭시 버즈3 프로",
                short_title="삼성 갤럭시 버즈3 프로",
                orig_price=orig_v,
                sale_price=sale_v,
                discount_rate=disc_v,
                price_history_points=ser_v,
            )
            self.assertTrue(push_deals._is_high_discount_solo_eligible(it_item, quota={"high_discount_solo_sent": 0}))
            it_cap, _ = flyer_renderer.format_flyer_caption_and_buttons(
                [it_item], include_bot_footer=True, batch_mode="high_discount_solo"
            )
            self.assertIn(f"⚡ <b>[초특가 단독 · {exp_save_txt}]", it_cap)
            self.assertIn("📌 <b>특가 근거</b>:", it_cap)
            it_png = flyer_renderer.render_hotdeal_flyer([it_item], batch_mode="high_discount_solo")
            self.assertEqual(Image.open(io.BytesIO(it_png)).size, (780, 526))

        # 3) 차단 게이트 검증
        flat_series = [[(base_dt - timedelta(days=i)).strftime("%Y-%m-%d"), 19000] for i in range(8, 0, -1)]
        spike_series = list(gen_series)
        spike_series[2] = [spike_series[2][0], 60000]
        reject_cases = [
            ("unknown_brand", dict(gen_item, clean_title="무명 가짜반값 양말 10켤레", is_recognized_brand=False, review_count=10, rating_value=4.0)),
            ("raw_list_price", dict(gen_item, comparison_label="")),
            ("unit_anomaly", dict(gen_item, comparison_label="동종 평균단가")),
            ("short_chart", dict(gen_item, price_history_points=gen_series[:5])),
            ("flat_chart", dict(gen_item, price_history_points=flat_series)),
            ("price_spike", dict(gen_item, price_history_points=spike_series)),
            ("paid_shipping", dict(gen_item, shipping_fee=3000, shipping_label="배송비 3,000원")),
            ("low_general_rate", dict(gen_item, sale_price=11780, discount_rate=38)),
            ("low_general_savings", dict(gen_item, orig_price=5000, sale_price=2800, discount_rate=44, price_history_points=[[(base_dt - timedelta(days=i)).strftime("%Y-%m-%d"), 5000 + i * 10] for i in range(8, 0, -1)] + [[base_dt.strftime("%Y-%m-%d"), 2800]])),
            ("low_it_rate", dict(gen_item, orig_price=220000, sale_price=180400, discount_rate=18, price_history_points=it_series[:-1] + [[base_dt.strftime("%Y-%m-%d"), 180400]])),
            ("low_it_savings", dict(gen_item, orig_price=200000, sale_price=172000, discount_rate=14, price_history_points=it_series[:-1] + [[base_dt.strftime("%Y-%m-%d"), 172000]])),
        ]
        for label, bad_item in reject_cases:
            self.assertFalse(push_deals._is_high_discount_solo_eligible(bad_item, quota={"high_discount_solo_sent": 0}), label)
        self.assertFalse(push_deals._is_high_discount_solo_eligible(gen_item, quota={"high_discount_solo_sent": push_deals.DAILY_MAX_HIGH_DISCOUNT_SOLO}))

        # 4) 커뮤니티 반응 폭발 딜은 breaking_solo 우선, 일반 process_deal/자체발굴 40%↑는 high_discount_solo 즉시 송출
        with tempfile.TemporaryDirectory() as td:
            db = price_history.PriceHistoryDB(os.path.join(td, "solo_opt1.db"))
            quota_path = os.path.join(td, "quota.json")
            seen_path = os.path.join(td, "seen.json")
            queue_path = os.path.join(td, "queue.json")

            sent_modes = []
            def _fake_cap(deals, **_kw):
                sent_modes.append(_kw.get("batch_mode", ""))
                return ("CAP", [[{"text": "구매", "url": deals[0]["deeplink"]}]])

            quota = {"date": "20261210", "community_sent": 0, "goldbox_sent": 0, "lowchart_sent": 0, "dealbago_sent": 0, "high_discount_solo_sent": 0, "last_community_ts": 0, "flushed_slots": []}
            fq = []
            with patch.object(push_deals, "QUOTA_FILE", quota_path), \
                 patch.object(push_deals, "SEEN_FILE", seen_path), \
                 patch.object(push_deals, "QUEUE_FILE", queue_path), \
                 patch.object(push_deals, "get_price_db", return_value=db), \
                 patch.object(push_deals, "is_quiet_hours", return_value=False), \
                 patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 patch.object(push_deals, "register_tracked_link", side_effect=lambda u, **_kw: u), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/solo1"), \
                 patch.object(push_deals, "render_hotdeal_flyer", return_value=b"PNG"), \
                 patch.object(push_deals, "format_flyer_caption_and_buttons", side_effect=_fake_cap), \
                 patch.object(push_deals, "send_telegram_photo_bytes", return_value=True), \
                 patch.object(push_deals, "_register_posted_batch"), \
                 patch.object(push_deals, "notify_keyword_subscribers"), \
                 patch.object(push_deals.time, "sleep"):
                # 4a) 커뮤니티 반응 폭발은 breaking_solo 우선
                ok_brk = push_deals.process_deal(
                    {"id": "arca_frenzy_1", "title": "농심 신라면 120g 20봉 10,800원", "link": "https://arca.live/b/hotdeal/1", "votes": 25, "downvotes": 0, "comments": 15},
                    lambda _u: {
                        "coupang_url": "https://www.coupang.com/vp/products/111001?itemId=1&vendorItemId=2",
                        "body_text": "10,800원 무료배송",
                        "extracted_price": 10800,
                        "extracted_shipping": "와우 무료배송",
                        "comparison_price": 19000,
                        "comparison_label": "30일 평균",
                        "baseline_source": "dealbago",
                        "observed_min": 10800,
                        "observed_max": 19600,
                        "observed_days": 30,
                        "price_history_points": gen_series,
                    },
                    "arca",
                    set(),
                    flyer_queue=fq,
                    quota=quota,
                    ocr_cache={},
                )
                self.assertTrue(ok_brk)
                self.assertEqual(sent_modes[-1], "breaking_solo")
                self.assertEqual(quota["high_discount_solo_sent"], 0)
                self.assertEqual(fq, [])

                # 4b) 딜바고 43%↓ (커뮤니티 반응 0) -> high_discount_solo 즉시 발송
                ok_db = push_deals.process_deal(
                    {"id": "dealbago_111002_10800", "title": "농심 신라면 순한맛 120g 20봉", "link": "https://dealbago.com/coupang/111002", "votes": 0, "downvotes": 0, "comments": 0},
                    lambda _u: {
                        "coupang_url": "https://www.coupang.com/vp/products/111002?itemId=1&vendorItemId=3",
                        "extracted_title": "농심 신라면 순한맛 120g 20봉",
                        "extracted_price": 10800,
                        "extracted_shipping": "와우 무료배송",
                        "body_text": "",
                        "comparison_price": 19000,
                        "comparison_label": "30일 평균",
                        "baseline_source": "dealbago",
                        "observed_min": 10800,
                        "observed_max": 19600,
                        "observed_days": 30,
                        "review_count": 200,
                        "rating_value": 4.7,
                        "price_history_points": gen_series,
                    },
                    "dealbago",
                    set(),
                    flyer_queue=fq,
                    quota=quota,
                    ocr_cache={},
                )
                self.assertTrue(ok_db)
                self.assertEqual(sent_modes[-1], "high_discount_solo")
                self.assertEqual(quota["high_discount_solo_sent"], 1)
                self.assertEqual(quota["dealbago_sent"], 1)
                self.assertEqual(fq, [])

                # 4c) 자체 발굴(_enqueue_verified_direct_drop) 고가 IT 24%↓ -> high_discount_solo 즉시 발송
                ok_it = push_deals._enqueue_verified_direct_drop(
                    {
                        "deal_id": "gbauto_20261210_pid:111003:vid:4",
                        "product_id": "111003",
                        "option_key": "pid:111003:vid:4",
                        "source": "goldbox_auto",
                        "clean_title": "삼성전자 갤럭시 버즈3 프로",
                        "sale_price": 174000,
                        "shipping_type": "wow_free",
                        "shipping_label": "와우 무료배송",
                        "deeplink": "https://link.coupang.com/a/solo_it",
                    },
                    {
                        "tier": "verified_5d",
                        "source_override": "goldbox_auto",
                        "comparison_label": "30일 평균",
                        "base_price": 220000,
                        "min_price": 174000,
                        "is_new_low": True,
                        "drop_pct": 21,
                        "distinct_days": 30,
                        "price_history_points": it_series,
                        "review_count": 300,
                        "rating_value": 4.8,
                    },
                    set(),
                    fq,
                    now_dt=base_dt,
                    price_db=db,
                    quota=quota,
                )
                self.assertTrue(ok_it)
                self.assertEqual(sent_modes[-1], "high_discount_solo")
                self.assertEqual(quota["high_discount_solo_sent"], 2)
                self.assertEqual(fq, [])

    def test_coupang_option_echo_and_unit_anomaly_guards(self):
        import tempfile
        from datetime import datetime, timedelta
        from pathlib import Path
        import flyer_renderer
        from price_history import PriceHistoryDB, compute_effective_unit_metrics

        # 1) 쿠팡 반복 옵션 수량 중복 곱셈 방지 (예: 24입, 200ml, 24개 -> 576개 금지, 24개 유지)
        m_milk = compute_effective_unit_metrics("건국우유 멸균우유 200ml 24입, 200ml, 24개", 15610)
        self.assertEqual(m_milk["unit_count"], 24)
        self.assertEqual(m_milk["per_pack_display"], "개당 650원")
        self.assertEqual(m_milk["config_sig"], "vol:200ml:n24")
        self.assertEqual(m_milk["per_100ml"], 325.21)

        echo_cases = [
            ("서울우유 멸균우유 200ml 24개입, 200ml, 24개", 24, "개", "vol:200ml:n24"),
            ("매일유업 멸균우유 200ml 24팩, 200ml, 24개", 24, "팩", "vol:200ml:n24"),
            ("크리넥스 화장지 30롤, 30개", 30, "롤", "cnt:롤:n30"),
            ("카누 아메리카노 100포, 100개", 100, "포", "cnt:포:n100"),
            ("비타민C 60정, 60개", 60, "정", "cnt:정:n60"),
            ("비비고 왕교자 455g 2팩, 455g, 2개", 2, "팩", "wt:455g:n2"),
            ("비비고 만두 350g 4봉, 350g, 4팩", 4, "봉", "wt:350g:n4"),
            ("물티슈 100매입, 100개", 100, "매", "cnt:매:n100"),
        ]
        for title, exp_cnt, exp_lbl, exp_sig in echo_cases:
            with self.subTest(echo_title=title):
                m = compute_effective_unit_metrics(title, 15610)
                self.assertEqual(m["unit_count"], exp_cnt)
                self.assertEqual(m["pack_unit_label"], exp_lbl)
                self.assertEqual(m["config_sig"], exp_sig)

        # 2) 동일 규격·이중 수량 불일치 등 모호한 옵션 표기는 안전하게 비움({})
        for bad_title in (
            "건국우유 멸균우유 200ml 24입, 200ml, 48개",
            "건국우유 멸균우유 200ml 24입, 200ml, 12개",
            "매일유업 멸균우유 200ml 24팩, 200ml, 48개",
            "건국우유 멸균우유 200ml 24입, 48개",
            "비비고 왕교자 455g 2팩, 4개",
            "휴대용 물티슈 10매입, 10개",
        ):
            with self.subTest(bad_title=bad_title):
                self.assertEqual(compute_effective_unit_metrics(bad_title, 15610), {})

        # 3) 실제 다단 묶음 포장은 기존처럼 정상 곱셈 유지
        nested_cases = [
            ("물티슈 100매입, 10개", 1000),
            ("코카콜라 355ml 24캔, 355ml, 2박스", 48),
            ("건국우유 멸균우유 200ml 24입, 2박스", 48),
            ("건국우유 멸균우유 200ml 24입, 2개", 48),
            ("빙그레 바밤바 아이스크림 (냉동), 70ml, 4개입, 2개", 8),
            ("청소해결사 손잡이 봉투 50매입, 20리터, 2개", 100),
        ]
        for title, exp_cnt in nested_cases:
            with self.subTest(nested_title=title):
                self.assertEqual(compute_effective_unit_metrics(title, 15610)["unit_count"], exp_cnt)

        # 4) unit_anomaly / Track B4 단가 이상치·본인 평시이력·과도 괴리 차단
        now_dt = datetime.now(push_deals.KST)
        with tempfile.TemporaryDirectory() as tmp:
            db = PriceHistoryDB(Path(tmp) / "ua_guard.db")
            # milk_soy 표본 16종 (100ml당 250원 수준)
            for i in range(16):
                price_i = 12000 + (i % 4) * 200  # 200ml * 24 = 4800ml -> ~250원/100ml
                db.record_observation(
                    option_key=f"pid:8100{i}:vid:{i}",
                    product_id=f"8100{i}",
                    total_price=price_i,
                    sale_price=price_i,
                    shipping_type="wow_free",
                    category="food",
                    source="catbest_shadow",
                    metric_type="per_100ml",
                    metric_value=round(price_i * 100.0 / 4800.0, 2),
                    unit_bucket="milk_soy",
                    now=now_dt - timedelta(days=1),
                )

            # 4a) 건국우유 재현 케이스: 24개로 파싱됨 + 9일 평시 이력(15,640~15,610원) -> 차단
            milk_key = "pid:4884130139:vid:85948638545"
            for d in range(1, 10):
                p_d = 15640 if d == 9 else 15610
                db.record_observation(
                    option_key=milk_key,
                    product_id="4884130139",
                    total_price=p_d,
                    sale_price=p_d,
                    shipping_type="free",
                    category="food",
                    source="direct_tracker",
                    now=now_dt - timedelta(days=d),
                )
            with patch.object(push_deals, "ENABLE_UNIT_ANOMALY_DETECTOR", True):
                self.assertIsNone(
                    push_deals._evaluate_unit_price_anomaly(
                        db,
                        "건국우유 멸균우유 200ml 24입, 200ml, 24개",
                        15610,
                        m_milk,
                        milk_key,
                        now_dt=now_dt,
                    )
                )

                # 4b) 버킷 현실 하한 미만(13.55원/100ml < 20원)은 본인 이력이 없어도 즉시 차단
                self.assertIsNone(
                    push_deals._evaluate_unit_price_anomaly(
                        db,
                        "테스트 멸균우유 200ml 24개",
                        15610,
                        {"metric_type": "per_100ml", "metric_value": 13.55},
                        "pid:4884999001:vid:1",
                        now_dt=now_dt,
                    )
                )

                # 4c) 범위 내(25.0원/100ml >= 20원)지만 65% 초과(90%) 극단 괴리는 65%로 덮어쓰지 않고 탈락
                self.assertIsNone(
                    push_deals._evaluate_unit_price_anomaly(
                        db,
                        "초저가 의심 멸균우유 200ml 24개",
                        6000,
                        {"metric_type": "per_100ml", "metric_value": 25.0},
                        "pid:4884999002:vid:2",
                        now_dt=now_dt,
                    )
                )

                # 4d) 본인 이력이 5일 flat / 2일 flat이면 동종 평균단가로 구출/발굴 불가
                for opt_k, n_days in (("pid:4884999003:vid:3", 5), ("pid:4884999004:vid:4", 2)):
                    for d in range(1, n_days + 1):
                        db.record_observation(
                            option_key=opt_k,
                            product_id=opt_k.split(":")[1],
                            total_price=6000,
                            sale_price=6000,
                            shipping_type="wow_free",
                            category="food",
                            source="direct_tracker",
                            now=now_dt - timedelta(days=d),
                        )
                    self.assertIsNone(
                        push_deals._evaluate_unit_price_anomaly(
                            db,
                            "평시 멸균우유 200ml 24개",
                            6000,
                            compute_effective_unit_metrics("평시 멸균우유 200ml 24개", 6000),
                            opt_k,
                            now_dt=now_dt,
                        )
                    )
                    res_b4_flat = push_deals.evaluate_deal_quality(
                        {"votes": 3, "downvotes": 0, "comments": 1},
                        "arca",
                        {"orig_price": 0, "final_price": 6000, "discount_rate": 0, "shipping_fee": 0, "shipping_type": "free"},
                        "평시 멸균우유 200ml 24개",
                        "무료배송",
                        option_key=opt_k,
                        price_db=db,
                    )
                    self.assertFalse(res_b4_flat["passed"])

                # 4e) 극단 괴리(90%)는 Track B4에서도 통과 불가, 정상 49% 저렴한 신규 우유는 통과 유지
                res_b4_extreme = push_deals.evaluate_deal_quality(
                    {"votes": 5, "downvotes": 0, "comments": 2},
                    "arca",
                    {"orig_price": 0, "final_price": 6000, "discount_rate": 0, "shipping_fee": 0, "shipping_type": "free"},
                    "극단 괴리 멸균우유 200ml 120개",
                    "무료배송",
                    option_key="pid:4884999005:vid:5",
                    price_db=db,
                )
                self.assertFalse(res_b4_extreme["passed"])

                valid_milk_price = 6100  # 4800ml -> 127.08원/100ml (~50%↓ vs p50 ~256.25원)
                valid_um = compute_effective_unit_metrics("신규 가성비 멸균우유 200ml 24개", valid_milk_price)
                anom_ok = push_deals._evaluate_unit_price_anomaly(
                    db, "신규 가성비 멸균우유 200ml 24개", valid_milk_price, valid_um, "pid:4884999006:vid:6", now_dt=now_dt,
                )
                self.assertIsNotNone(anom_ok)
                self.assertEqual(anom_ok["drop_pct"], 50)

                res_b4_ok = push_deals.evaluate_deal_quality(
                    {"votes": 5, "downvotes": 0, "comments": 2},
                    "arca",
                    {"orig_price": 0, "final_price": valid_milk_price, "discount_rate": 0, "shipping_fee": 0, "shipping_type": "free"},
                    "신규 가성비 멸균우유 200ml 24개",
                    "무료배송",
                    option_key="pid:4884999006:vid:6",
                    price_db=db,
                )
                self.assertTrue(res_b4_ok["passed"])
                self.assertEqual(res_b4_ok["track"], "B4")
                self.assertEqual(res_b4_ok["observed_disc_rate"], 50)

        # 5) 동종 평균단가 추정치는 50%+ 반값 배너 테마 제외, 실측 30일 중앙값은 허용
        self.assertFalse(
            flyer_renderer.is_half_off_mega(
                {"orig_price": 30000, "sale_price": 15000, "discount_rate": 50, "comparison_label": "동종 평균단가"}
            )
        )
        self.assertFalse(
            flyer_renderer.is_half_off_mega(
                {"orig_price": 30000, "sale_price": 15000, "discount_rate": 50, "comparison_label": "30일 중앙값"}
            )
        )
        self.assertTrue(
            flyer_renderer.is_half_off_mega(
                {"orig_price": 30000, "sale_price": 15000, "discount_rate": 50, "comparison_label": "30일 중앙값", "observed_days": 30}
            )
        )

    def test_rocket_fresh_shipping_detection_and_labels(self):
        import tempfile
        from datetime import datetime, timedelta
        from pathlib import Path
        from unittest.mock import patch
        from bs4 import BeautifulSoup
        import deal_discovery as dd
        import flyer_renderer
        from price_history import (
            PriceHistoryDB,
            ROCKET_FRESH_FREE_LABEL,
            ROCKET_FRESH_MIN_ORDER_LABEL,
            normalize_observed_shipping_type,
        )

        # 1) #931 재현: 15,000원 미만 로켓프레시는 최소 주문 조건 문구로 정확히 표기되고 유료배송으로 오차단되지 않음
        p_931 = push_deals.parse_pricing_details(
            "로켓프레시)필라델피아 크림치즈 24개",
            "9,970원 로켓 무료배송",
            "",
            extra_shipping="무료",
        )
        self.assertEqual(p_931["shipping_type"], "conditional")
        self.assertEqual(p_931["shipping_label"], ROCKET_FRESH_MIN_ORDER_LABEL)
        self.assertEqual(p_931["shipping_condition"], ROCKET_FRESH_MIN_ORDER_LABEL)
        self.assertFalse(push_deals._is_paid_shipping_deal(p_931))
        self.assertEqual(
            normalize_observed_shipping_type(p_931["shipping_type"], 0, p_931["shipping_condition"]),
            "wow_free",
        )

        # 2) 15,000원 이상 로켓프레시는 무료배송 문구 유지, 부정 표현은 일반 무료배송 유지
        p_hi = push_deals.parse_pricing_details(
            "로켓프레시 생연어 1kg",
            "24,900원 무료배송",
            "",
            extra_shipping="무료",
        )
        self.assertEqual(p_hi["shipping_label"], ROCKET_FRESH_FREE_LABEL)
        self.assertFalse(push_deals._is_paid_shipping_deal(p_hi))

        p_neg = push_deals.parse_pricing_details(
            "치즈 24개 (로켓프레시 아님) 9,900원",
            "9,900원 무료배송",
            "",
            extra_shipping="무료",
        )
        self.assertEqual(p_neg["shipping_label"], "무료배송")

        # 3) 커뮤니티 API 배송 검증: categoryName='로켓프레시' 또는 isRocket+냉장/냉동 태그 승격
        for label_case, price_v, row_extra, title_v, exp_lbl in (
            ("cat_low", 9970, {"categoryName": "로켓프레시", "isRocket": True, "isFreeShipping": False}, "필라델피아 크림치즈 24개", ROCKET_FRESH_MIN_ORDER_LABEL),
            ("cat_high", 16500, {"categoryName": "로켓프레시", "isRocket": True, "isFreeShipping": False}, "생연어 필렛 500g", ROCKET_FRESH_FREE_LABEL),
            ("cold_low", 8900, {"categoryName": "식품", "isRocket": True, "isFreeShipping": False}, "하림 닭가슴살 (냉장) 1kg", ROCKET_FRESH_MIN_ORDER_LABEL),
        ):
            with self.subTest(api_case=label_case):
                p_mut = {"final_price": price_v, "shipping_fee": 0, "shipping_type": "rocket_free", "shipping_condition": "", "shipping_label": "로켓 무료배송"}
                mock_res = {
                    "rCode": "0",
                    "data": {"productData": [{
                        "productId": 7319954910,
                        "productPrice": price_v,
                        "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=7319954910&vendorItemId=75093491794",
                        **row_extra,
                    }]},
                }
                with patch.object(push_deals.coupang_api, "search_products", return_value=mock_res):
                    upgraded = push_deals._refine_community_rocket_shipping(
                        p_mut, "arca", "7319954910", title_v, "pid:7319954910:vid:75093491794"
                    )
                self.assertTrue(upgraded)
                self.assertEqual(p_mut["shipping_label"], exp_lbl)

        # 4) 딜바고/로우차트 배송 감지 + 냉동 태그 승격
        self.assertEqual(
            dd._detect_dealbago_shipping(BeautifulSoup("<div><h1>크림치즈</h1><span>로켓프레시</span></div>", "html.parser"), ""),
            "로켓프레시",
        )
        now_dt = datetime(2026, 12, 20, 10, 0, tzinfo=push_deals.KST)
        lc_html = (
            '<html><body>'
            '<a data-lc-product-id="7319954910-7803505057" data-lc-item-id="7803505057" data-lc-vendor-item-id="75093491794">쿠팡에서 보기</a>'
            '<div>3주 평균</div>'
            '<script>window.__LC_PRODUCT__ = {'
            '"product_id":"7319954910","item_id":"7803505057","vendor_item_id":"75093491794",'
            '"modified_at":"' + now_dt.isoformat() + '","price":9970,"out_of_stock":false'
            '};</script>'
            '<script type="application/ld+json">{'
            '"@type":"Product","sku":"7319954910-7803505057","name":"필라델피아 크림치즈 (냉장) 24개",'
            '"description":"최근 가격 (12/20 기준)",'
            '"offers":{"price":9970,"priceCurrency":"KRW","availability":"https://schema.org/InStock"},'
            '"additionalProperty":[{"name":"배송","value":"로켓배송"},{"name":"관측 최고가","value":"18,000원"},{"name":"관측 평균가","value":"15,520원"},{"name":"관측 최저가","value":"9,970원"}]'
            '}</script></body></html>'
        )
        lc_parsed = dd._chart_detail(
            "7319954910", "7803505057", "75093491794", 9970, lambda _u: lc_html, now_dt
        )
        self.assertEqual(lc_parsed.get("extracted_shipping"), "로켓프레시")

        # 5) 자율 추적기(run_direct_coupang_price_tracker) & _refresh_posted_price 호환성
        with tempfile.TemporaryDirectory() as tmp:
            db = PriceHistoryDB(Path(tmp) / "rf_tracker.db")
            opt_k = "pid:7319954910:vid:75093491794"
            for d in range(1, 6):
                db.record_observation(
                    option_key=opt_k, product_id="7319954910",
                    total_price=15520, sale_price=15520, shipping_type="wow_free",
                    category="food", source="catbest_shadow", now=now_dt - timedelta(days=d),
                )
            rf_rows = [{
                "productId": 7319954910,
                "productName": "필라델피아 크림치즈 (냉장) 24개",
                "productPrice": 9600,
                "isRocket": True,
                "isFreeShipping": False,
                "categoryName": "로켓프레시",
                "productUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF2356751&pageKey=7319954910&itemId=7803505057&vendorItemId=75093491794",
            }]
            fq = []
            alerts = [{"id": 1, "keyword_norm": "크림치즈", "keyword": "크림치즈", "paused": 0}]
            with patch.object(push_deals.deal_discovery, "lookup_api_verified_chart_baseline", return_value={
                    "coupang_url": "https://www.coupang.com/vp/products/test", "baseline_source": "lowchart",
                    "comparison_price": 15520, "observed_min": 9600, "review_count": 320, "rating_value": 4.7,
                 }) as lookup, patch.object(push_deals, "DIRECT_TRACKER_RECHECK_PER_SLOT", 0), \
                 patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/rf931"), \
                 patch.object(push_deals, "register_tracked_link", return_value="https://hotpang-click.workers.dev/r/ignore"), \
                 patch.object(push_deals, "notify_keyword_subscribers", return_value=1) as notify, \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "save_flyer_queue"):
                chart = lookup.return_value
                lookup.return_value = {}
                push_deals.run_direct_coupang_price_tracker(
                    set(), db, now_dt=now_dt, category_rows=rf_rows, flyer_queue=fq, alerts_cache=alerts,
                )
                notify.assert_not_called()
                self.assertFalse(fq)
                lookup.return_value = dict(chart, comparison_price=15000)
                push_deals.run_direct_coupang_price_tracker(
                    set(), db, now_dt=now_dt, category_rows=rf_rows, flyer_queue=fq, alerts_cache=alerts,
                )
                notify.assert_called_once()
                self.assertEqual(notify.call_args.args[0]["orig_price"], 15000)
                self.assertEqual(notify.call_args.args[0]["discount_rate"], 36)
                self.assertEqual(notify.call_args.args[0]["comparison_label"], fq[0]["comparison_label"])
            self.assertEqual(len(fq), 1)
            self.assertEqual(fq[0]["shipping_label"], ROCKET_FRESH_MIN_ORDER_LABEL)
            self.assertEqual(fq[0]["shipping_condition"], ROCKET_FRESH_MIN_ORDER_LABEL)

        # 가격 상승(15,000원 경계 초과) 시에도 로켓프레시 동일 배송군으로 _refresh_posted_price 정상 갱신
        posted_rf = {
            "source": "direct_tracker",
            "product_id": "7319954910",
            "item_id": "7803505057",
            "option_key": "pid:7319954910:vid:75093491794",
            "clean_title": "필라델피아 크림치즈 (냉장) 24개",
            "sale_price": 9600,
            "shipping_label": ROCKET_FRESH_MIN_ORDER_LABEL,
            "shipping_fee": 0,
            "price_condition": "",
        }
        up_res = {
            "rCode": "0",
            "data": {"productData": [{
                "productId": 7319954910,
                "productName": "필라델피아 크림치즈 (냉장) 24개",
                "productPrice": 15900,
                "isRocket": True,
                "isFreeShipping": False,
                "categoryName": "로켓프레시",
                "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=7319954910&itemId=7803505057&vendorItemId=75093491794",
            }]},
        }
        with patch.object(push_deals, "_consume_search_api_budget", return_value=True), \
             patch.object(push_deals.coupang_api, "search_products", return_value=up_res):
            push_deals._refresh_posted_price(posted_rf, now_dt)
        self.assertEqual(posted_rf.get("verified_live_price"), 15900)

        # 6) 캡션엔 전체 공식 문구, 이미지 칩엔 축약 문구 + 캡션 폴백 복원 검증
        cap, _ = flyer_renderer.format_flyer_caption_and_buttons([
            {
                "clean_title": "로켓프레시)필라델피아 크림치즈 24개",
                "sale_price": 9970,
                "orig_price": 15520,
                "discount_rate": 35,
                "comparison_label": "3주 평균",
                "shipping_label": ROCKET_FRESH_MIN_ORDER_LABEL,
                "deeplink": "https://link.coupang.com/a/jCc73Rp3iC",
            }
        ])
        self.assertIn(ROCKET_FRESH_MIN_ORDER_LABEL, cap)
        self.assertIn(
            "로켓프레시 · 와우 15,000원↑ 무료배송",
            flyer_renderer.build_card_chip("필라델피아 크림치즈 24개", 15520, 9970, shipping_label=ROCKET_FRESH_MIN_ORDER_LABEL),
        )
        self.assertEqual(
            push_deals._extract_caption_item_fallback(cap, 0, 1)["shipping_label"],
            ROCKET_FRESH_MIN_ORDER_LABEL,
        )

    def test_unit_parser_rejects_gsm_model_codes_gear_tiny_cosmetics_and_mixed_bundles(self):
        # 모델코드, 하중 기구, 평량(GSM), IT 용량, 초소용량 화장품, + 사은품/구성 혼합, 내포×중량×외포
        for title, price in (
            ("에코파워탭 국내 제조 LED 절전형 L자형 멀티탭 2구 EPM-402L", 5600),
            ("썬키 토크렌치 1/4 5~252NM STW-14G, 1개", 30450),
            ("핏룸 악력기 전자식 카운터 무소음 강도조절 ~120kg 운동기구", 9990),
            ("코멧 복사용지 75g", 34900),
            ("정직한패드 강아지 배변 반려견 두꺼운패드 80g", 25900),
            ("릴리바이레드 스키니 메스 브로우 펜슬 0.06g", 5400),
            ("브리즈문 캠핑 3중 방습 프리미엄 참나무 장작 + 우드 착화제 20g", 10410),
            ("AHC 리뉴에이지 토탈 4종 + 아이크림 20ml 기프트 세트", 40500),
            ("부르본 랑그레이스 초콜릿크림 맛 11개입, 100g, 3개", 8160),
            ("Apple 아이폰 17 Pro 자급제 256G", 1530450),
            ("라로슈포제 시카플라스트 멀티 리페어 크림 100ml + 화장솜 30p 세트", 44200),
        ):
            with self.subTest(title=title):
                self.assertEqual(price_history.compute_effective_unit_metrics(title, price), {})

        # GSM 평량은 무시하되 매수/개수 단가는 정상 계산
        wipes = price_history.compute_effective_unit_metrics(
            "델리아 슈프림 플러스 프리미엄 아기물티슈 캡형, 20개, 72매, 70g", 21800
        )
        self.assertEqual(wipes["metric_type"], "per_매")
        self.assertEqual(wipes["unit_count"], 1440)
        self.assertEqual(
            price_history.classify_unit_bucket("델리아 슈프림 플러스 프리미엄 아기물티슈 캡형, 20개, 72매, 70g", wipes["metric_type"]),
            "wipes",
        )
        paper = price_history.compute_effective_unit_metrics(
            "페이퍼원 디지털 프리미엄 복사용지 80g, A4, 2500개", 17400
        )
        self.assertEqual(paper["metric_type"], "per_개")
        self.assertEqual(paper["unit_count"], 2500)

        # 정상 식품·생필품 구성 계산 회귀 확인
        self.assertEqual(
            price_history.compute_effective_unit_metrics("빙그레 바밤바 아이스크림 (냉동), 70ml, 4개입, 2개", 4320)["per_100ml"],
            771.43,
        )
        self.assertEqual(
            price_history.compute_effective_unit_metrics("코카콜라 제로 355ml 24캔", 13540)["per_100ml"],
            158.92,
        )
        self.assertEqual(
            price_history.compute_effective_unit_metrics("리퀴드 실내건조 섬유유연제 4개, 2.5L", 7870)["per_100ml"],
            78.7,
        )
        self.assertEqual(
            price_history.compute_effective_unit_metrics("멸균우유 200ml 24입, 200ml, 24개", 15610)["per_100ml"],
            325.21,
        )

    def test_ocr_discount_applied_line_and_man_price_mismatch_and_history_quarantine(self):
        # 1) '20,400원 할인 적용됨 · 15시간 남음 52,300원 >' 줄이 판매가로 오인되지 않음
        for prefix in ("↓ ", ""):
            ocr = f"{prefix}20,400원 할인 적용됨 · 15시간 남음 52,300원 >\n46% 31,900원 59,800원\n무료배송"
            parsed = push_deals.parse_pricing_details(
                "[쿠팡] ns 타이토 오퍼레이션 나이트 스트라이커즈 3.2만", "", ocr
            )
            self.assertEqual(parsed["final_price"], 31900)
            self.assertEqual(parsed["orig_price"], 59800)

        # 2) 제목 '3.2만' vs OCR 20,400 -> title_man_mismatch
        issue = push_deals._community_price_issue(
            "ruliweb",
            "[쿠팡] ns 타이토 오퍼레이션 나이트 스트라이커즈 3.2만",
            {},
            0,
            {"final_price": 20400, "orig_price": 59800, "discount_rate": 46},
            "20,400원 할인 적용됨 · 15시간 남음 52,300원 >",
        )
        self.assertEqual(issue, "title_man_mismatch")
        ok_issue = push_deals._community_price_issue(
            "ruliweb",
            "[쿠팡] ns 타이토 오퍼레이션 나이트 스트라이커즈 3.2만",
            {},
            0,
            {"final_price": 31900, "orig_price": 59800, "discount_rate": 46},
            "46% 31,900원 59,800원",
        )
        self.assertEqual(ok_issue, "")

        # 3) 단일측 미검증 커뮤니티 3배+ 이상치는 관측 DB에 기록하지 않고 대기 격리
        from datetime import datetime, timedelta
        db = push_deals.get_price_db()
        now_dt = datetime.now(price_history.KST)
        key = "pid:999888777:vid:111222333"
        for age in (3, 2):
            db.record_observation(
                key, "999888777", 30000, 30000, shipping_type="free", source="catbest_shadow",
                now=now_dt - timedelta(days=age),
            )
        deal = {
            "id": "arca_anomaly_1",
            "title": "테스트 생수 2L 12병 5,000원 무료배송",
            "link": "https://arca.live/b/hotdeal/999888777",
            "votes": 5,
            "downvotes": 0,
            "comments": 2,
        }
        detail_fn = lambda _u: {
            "coupang_url": "https://www.coupang.com/vp/products/999888777?itemId=11&vendorItemId=111222333",
            "body_text": "특가 5,000원 무료배송",
            "extracted_title": "테스트 생수 2L 12병 5,000원 무료배송",
            "extracted_shipping": "무료배송",
        }
        seen = set()
        with patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "_enrich_community_lowchart_comparison"), \
             patch.object(push_deals, "_enrich_track_a_market_baseline"):
            self.assertFalse(push_deals.process_deal(deal, detail_fn, "arca", seen, flyer_queue=[], ocr_cache={}))
        self.assertEqual(db.get_pending_wait("arca:arca_anomaly_1")["reason"], "history_price_anomaly")
        with db._connect() as conn:
            prices = [r[0] for r in conn.execute("SELECT total_price FROM price_observations WHERE option_key=?", (key,)).fetchall()]
        self.assertEqual(prices, [30000, 30000])

    def test_missing_budget_never_sends_search(self):
        import coupang_api
        import click_tracker
        client = coupang_api.CoupangPartnersAPI(access_key="ak", secret_key="sk")
        for guard, module in [(None, click_tracker), (push_deals._UnifiedSearchGuard("pc"), push_deals)]:
            with patch.object(coupang_api, "_SEARCH_GUARD", guard), patch.object(client, "_request") as request:
                for reply in ({"ok": False}, {"allowed": True, "ok": True, "ledger_id": 0}):
                    with patch.object(module, "acquire_search_budget", return_value=reply):
                        for _ in range(2):
                            push_deals._reset_search_api_budget()
                            self.assertEqual(client.search_products("시험")["rCode"], "-1")
                request.assert_not_called()

    def test_mismatch_exact_threshold_and_recovery(self):
        item = {"sale_price": 10001, "closed": False}
        for price, hidden in [(11202, False), (11501, False), (11502, True),
                              (11002, True), (0, True), (11001, False)]:
            push_deals._update_price_mismatch(item, price)
            self.assertEqual(item["price_mismatch"], hidden)
            self.assertFalse(item["closed"])

    def test_price_mismatch_syncs_board_without_editing_channel(self):
        for was_hidden, live in [(False, 11500), (True, 10999)]:
            item = dict(source="dealbago", source_url="https://dealbago.com/coupang/111",
                        sale_price=10000, orig_price=20000, price_mismatch=was_hidden)
            post = dict(message_id=123, items=[item], inline_kb=[], _lease_token="lease", _check_protocol=2)
            with (
                patch.object(push_deals, "fetch_active_posted_messages", return_value=[post]),
                patch.object(push_deals, "claim_post_check", return_value=post),
                patch.object(push_deals, "record_post_check_attempt"),
                patch.object(push_deals, "_is_source_post_closed", return_value=False),
                patch.object(push_deals, "_fetch_dealbago_live_price", return_value=live),
                patch.object(push_deals, "edit_telegram_reply_markup") as buttons,
                patch.object(push_deals, "edit_telegram_caption") as caption,
                patch.object(push_deals, "update_posted_message", return_value=True) as sync,
            ):
                push_deals.check_and_mark_closed_posts()
            self.assertTrue(sync.call_args.kwargs["sync_board"])
            self.assertFalse(sync.call_args.kwargs["all_closed"])
            self.assertEqual(sync.call_args.kwargs["items"][0]["price_mismatch"], not was_hidden)
            buttons.assert_not_called()
            caption.assert_not_called()

    def test_specialty_review_gate(self):
        with patch.object(push_deals, "_is_recognized_retail_brand", return_value=False):
            allow = push_deals._lowchart_candidate_allowed
            good = {"review_count": 500, "rating_value": 4.6}
            for title in ["강아지 사료", "보습 로션", "형광펜 문구"]:
                self.assertTrue(allow(title, "general", good), title)
                self.assertFalse(allow(title, "general", dict(good, rating_value=4.59)))
                self.assertFalse(allow(title, "general", dict(good, review_count=499)))
                self.assertFalse(allow(title, "general", {}))
            self.assertFalse(allow("미등록 일회성 상품", "general", good))
            self.assertFalse(allow("노트북 SSD", "it", good))

    def test_discount_requires_actual_basis(self):
        import flyer_renderer as f
        for label in ("", "표기정가", "미확인"):
            row = dict(clean_title="포카칩 66g 5개", orig_price=10350, sale_price=4890,
                       source="lowchart", comparison_label=label, evidence_badge="30일 관측가 52%↓",
                       discount_rate=52, deeplink="https://link.coupang.com/a/test")
            self.assertFalse(f.is_half_off_mega(row))
            caption, buttons = f.format_flyer_caption_and_buttons([row])
            self.assertEqual(caption.count("표기정가"), 1)
            for text in [caption, buttons[0][0]["text"], f._deal_badge_style(row)[0]]:
                self.assertNotIn("52%", text)
                self.assertNotIn("반값", text)
            self.assertEqual(row["comparison_label"], label)
            self.assertTrue(f.is_half_off_mega(dict(row, comparison_label="30일 평균", observed_days=30)))

    def test_unified_search_guard_and_all_surface_discount_rules(self):
        import coupang_api
        import deal_discovery as dd
        from datetime import datetime
        from unittest.mock import MagicMock, Mock

        # 1) _UnifiedSearchGuard: 캐시 재사용(0차감), 429 즉시 중단, D1 장애 시 첫 요청부터 차단
        push_deals._reset_search_api_budget()
        guard = push_deals._UnifiedSearchGuard("pc")
        api_calls = []

        def fake_acquire(*_args, **_kwargs):
            return {"ok": True, "allowed": True, "cached": False, "ledger_id": 77, "used_60m": 1, "cap": 9}

        with patch.object(push_deals, "is_click_tracker_enabled", return_value=True), \
             patch.object(push_deals, "acquire_search_budget", side_effect=fake_acquire) as acq_mock, \
             patch.object(push_deals, "complete_search_budget") as cmp_mock:
            d1 = guard.acquire(keyword="포카칩 66g", limit=10, caller="jirum:poca")
            self.assertTrue(d1["allowed"])
            guard.complete(ledger_id=77, keyword="포카칩 66g", limit=10, http_status=200, response_data={"rCode": "0", "data": {"productData": []}})
            d1_cached = guard.acquire(keyword="  포카칩   66g ", limit=10, caller="image")
            self.assertTrue(d1_cached["cached"])
            self.assertEqual(acq_mock.call_count, 1)
            cmp_mock.assert_called_once()

            guard.complete(ledger_id=78, keyword="err", limit=10, http_status=429)
            d_after_429 = guard.acquire(keyword="other", limit=10, caller="verify")
            self.assertFalse(d_after_429["allowed"])
            self.assertEqual(d_after_429["reason"], "cooldown_429")

        # D1 장애 시 첫 요청부터 차단
        push_deals._reset_search_api_budget()
        with patch.object(push_deals, "is_click_tracker_enabled", return_value=True), \
             patch.object(push_deals, "acquire_search_budget", return_value={"ok": False, "allowed": False, "reason": "d1_unreachable"}):
            self.assertFalse(guard.acquire(keyword="k1", limit=10, caller="verify")["allowed"])
            f2 = guard.acquire(keyword="k2", limit=10, caller="verify")
            self.assertFalse(f2["allowed"])
            self.assertEqual(f2["reason"], "d1_fail_closed")

        # 2) coupang_api.search_products: 숨은 재시도 없이 1회만 호출
        client = coupang_api.CoupangPartnersAPI(access_key="ak", secret_key="sk")
        prev_guard = coupang_api.get_search_guard()
        try:
            mock_guard = Mock()
            mock_guard.acquire.return_value = {"ok": True, "allowed": True, "cached": False, "ledger_id": 11}
            coupang_api.set_search_guard(mock_guard)
            resp_429 = MagicMock(status_code=429, text="rate limit")
            with patch.object(coupang_api.requests, "request", return_value=resp_429) as req_mock:
                with self.assertRaises(RuntimeError):
                    client.search_products("생수", limit=10, caller="verify", purpose="verify")
                self.assertEqual(req_mock.call_count, 1)
                self.assertEqual(mock_guard.complete.call_args.kwargs["http_status"], 429)
        finally:
            coupang_api.set_search_guard(prev_guard)

        # 3) 로우차트 4회차 2개 분야 순환 선택 검증
        picked_rounds = [
            dd.select_lowchart_rotation_paths(datetime(2026, 12, 21, 10, m, tzinfo=dd.KST))
            for m in (0, 30)
        ] + [
            dd.select_lowchart_rotation_paths(datetime(2026, 12, 21, 11, m, tzinfo=dd.KST))
            for m in (0, 30)
        ]
        self.assertEqual(len({r[2:] for r in picked_rounds}), 4)
        for r in picked_rounds:
            self.assertEqual(len(r), 4)
            self.assertEqual(r[:2], ("/below-usual", "/"))

        # 4) 직접추적 탈락 사유 세분화 + 30일 최저가 보너스 슬롯
        reasons = {}
        ok_unrec = push_deals._enqueue_verified_direct_drop(
            {"product_id": "1001", "option_key": "pid:1001:vid:1", "clean_title": "무명 잡화 케이스", "sale_price": 8000, "deeplink": "https://link.coupang.com/a/u1", "category": "living"},
            {"tier": "verified_5d", "base_price": 16000, "drop_pct": 50, "distinct_days": 10, "is_new_low": True},
            set(), [], quota={"direct_tracker_sent": 0}, reject_reasons=reasons,
        )
        self.assertFalse(ok_unrec)
        self.assertEqual(reasons.get("dt_unrecognized_brand"), 1)

        # 5) 동일 제품군 연속 도배 방지 키
        self.assertEqual(
            push_deals._flyer_product_family_key("오리온 포카칩 어니언 66g 4개"),
            push_deals._flyer_product_family_key("포카칩 오리온 황치즈 60g 3개"),
        )


        # 6) 키워드 DM: 실측 시세 없는 52% 표기정가는 반값/52%↓ 미노출
        sent_dms = []
        fake_alerts = [{"id": 1, "chat_id": "999", "keyword": "포카칩", "keyword_norm": "포카칩", "max_price": 0, "min_discount": 0, "exclude_terms": ""}]
        with patch.object(push_deals, "list_keyword_alerts", return_value=fake_alerts), \
             patch.object(push_deals, "send_telegram", side_effect=lambda **_kw: sent_dms.append(_kw["text"]) or (True, 200, "")):
            push_deals.notify_keyword_subscribers(
                {
                    "deal_id": "kw_942", "product_id": "942", "source": "arca",
                    "clean_title": "오리온 포카칩 오리지널 66g 5개",
                    "orig_price": 10350, "sale_price": 4890, "discount_rate": 52,
                    "comparison_label": "", "deeplink": "https://link.coupang.com/a/poca942",
                },
                alerts=fake_alerts, notified_deal_ids=set(),
            )
        self.assertEqual(len(sent_dms), 1)
        self.assertIn("표기정가 대비", sent_dms[0])
        self.assertNotIn("52%↓", sent_dms[0])

        # 7) 지름알림 stale_quote + 15일 실측 기준선 + API 실시간 가격 일치 복구 / 불일치 차단
        now_j = datetime(2026, 12, 21, 12, 0, tzinfo=dd.KST)
        jirum_html = (
            '<script type="application/ld+json">{"@type":"ItemPage","isBasedOn":"https://arca.live/b/hotdeal/1","datePublished":"2026-12-21T11:50:00+09:00"}</script>'
            '<script type="application/ld+json">{"@type":"Product","offers":{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":4900,"seller":{"name":"쿠팡"}}}</script>'
            '<a href="https://link.coupang.com/re/AFFSDP?pageKey=777111&itemId=888222&vendorItemId=999333">구매하러 가기</a>'
        )
        stale_lc = (
            '<script type="application/ld+json">{"@type":"Product","sku":"777111-888222","name":"오뚜기 진라면 매운맛 5개",'
            '"offers":{"priceCurrency":"KRW","availability":"https://schema.org/InStock","price":4900},'
            '"aggregateRating":{"@type":"AggregateRating","ratingValue":4.8,"reviewCount":500},'
            '"description":"(12/18 기준)","additionalProperty":[{"name":"관측 평균가","value":"7,000원"},{"name":"관측 최저가","value":"4,900원"},{"name":"관측 최고가","value":"8,000원"},{"name":"배송","value":"로켓배송"}]}</script>'
            '<script>window.__LC_PRODUCT__={"product_id":"777111","item_id":"888222","vendor_item_id":"999333","price":4900,"out_of_stock":false,"modified_at":"2026-12-21T00:00:00Z"};</script>'
            '3주 평균<a data-lc-vendor-item-id="999333">쿠팡에서 보기</a>'
        )
        def fetch_j(u):
            if "jirum-alarm.com" in u:
                return jirum_html
            if "lowchart.com" in u:
                return stale_lc
            raise RuntimeError("not found")
        api_ok = Mock(return_value={"rCode": "0", "data": {"productData": [{"productId": 777111, "productPrice": 4900, "isRocket": True, "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=777111&itemId=888222&vendorItemId=999333"}]}})
        res_j_ok = dd.parse_candidate("https://jirum-alarm.com/products/1", fetch_j, lambda u: (u, "777111"), now=now_j, live_price_search=api_ok)
        self.assertEqual(res_j_ok["comparison_price"], 7000)
        self.assertEqual(res_j_ok["live_price_source"], "coupang_api")
        api_bad = Mock(return_value={"rCode": "0", "data": {"productData": [{"productId": 777111, "productPrice": 6900, "isRocket": True, "productUrl": "https://link.coupang.com/re/AFFSDP?pageKey=777111&itemId=888222&vendorItemId=999333"}]}})
        res_j_bad = dd.parse_candidate("https://jirum-alarm.com/products/1", fetch_j, lambda u: (u, "777111"), now=now_j, live_price_search=api_bad)
        self.assertEqual(res_j_bad["skip_reason"], "confirmed_price_mismatch")

        # 8) 로우차트 coherent stale_quote API 실시간 재검증 & pre_search_filter API 0회 절감
        lc_row = {"id": "lowchart_777111-888222_999333_4900", "link": "https://www.lowchart.com/777111-888222", "title": "오뚜기 진라면", "vendor_item_id": "999333", "listed_price": 4900}
        res_lc_ok = dd.parse_price_drop(lc_row, lambda _u: stale_lc, api_ok, now=now_j)
        self.assertEqual(res_lc_ok["comparison_price"], 7000)
        api_unused = Mock()
        res_lc_filt = dd.parse_price_drop(lc_row, lambda _u: stale_lc, api_unused, now=now_j, pre_search_filter=lambda _d: False)
        self.assertEqual(res_lc_filt["skip_reason"], "low_discount")
        api_unused.assert_not_called()

    def test_direct_tracker_butter_hotpack_unreg_and_queue_backoff(self):
        from datetime import datetime, timedelta
        from pathlib import Path
        from unittest.mock import Mock, patch
        import tempfile
        import price_history as ph
        import push_deals

        now_dt = datetime(2026, 12, 21, 18, 30, tzinfo=push_deals.KST)

        # 1) 식재료 분류 보강 + 화장품 시어버터 오분류 방지
        self.assertEqual(ph.classify_deal_category("프레지덩 미니 버터 200g", "", "식품"), "food")
        self.assertEqual(ph.classify_deal_category("에쉬레 무염 발효유 100g", "", "식품"), "food")
        self.assertEqual(ph.classify_deal_category("시어버터 핸드크림 50ml"), "living")

        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "dt_reg.db"))

            # 사례 1: 프레지덩 미니 버터 200g (9,980 -> 6,980, 30%↓, 3,000원, 5일 관측, 식품)
            butter_key = "pid:5001:vid:50011"
            for d_ago, p in ((5, 9980), (4, 9980), (3, 9980), (2, 9480), (1, 9980)):
                db.record_observation(
                    butter_key, "5001", p, p, shipping_type="wow_free",
                    category="food", source="direct_tracker", now=now_dt - timedelta(days=d_ago),
                )
            butter_drop = push_deals._evaluate_direct_price_drop(db, butter_key, "wow_free", 6980, "food", now_dt=now_dt)
            self.assertIsNotNone(butter_drop)
            self.assertEqual(butter_drop["drop_pct"], 30)
            self.assertEqual(butter_drop["save_won"], 3000)

            # 사례 2: 온종일화롯불 포켓형 핫팩 100g 60개 (16,980 -> 13,500, 20%↓, 3,480원, 22일 관측, 최저가 동일)
            hotpack_key = "pid:5002:vid:50022"
            for d_ago in range(22, 0, -1):
                p = 13500 if d_ago <= 3 else 16980
                db.record_observation(
                    hotpack_key, "5002", p, p, shipping_type="wow_free",
                    category="living", source="direct_tracker", now=now_dt - timedelta(days=d_ago),
                )
            hotpack_drop = push_deals._evaluate_direct_price_drop(db, hotpack_key, "wow_free", 13500, "living", now_dt=now_dt)
            self.assertIsNotNone(hotpack_drop)
            self.assertEqual(hotpack_drop["drop_pct"], 20)
            self.assertEqual(hotpack_drop["save_won"], 3480)

            # 대기열에 직접 추적 2건이 이미 있어도 direct_tracker_sent=0이면 통과
            queue = [
                {"source": "direct_tracker", "product_id": "9001", "option_key": "pid:9001:vid:1", "queued_at": int(now_dt.timestamp())},
                {"source": "direct_tracker", "product_id": "9002", "option_key": "pid:9002:vid:2", "queued_at": int(now_dt.timestamp())},
            ]
            quota = {"direct_tracker_sent": 0}
            with patch.object(push_deals, "register_tracked_link", return_value="https://link.coupang.com/a/reg"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "_enqueue_immediate_category_dm"), \
                 patch.object(push_deals, "is_quiet_hours", return_value=True):
                ok_butter = push_deals._enqueue_verified_direct_drop(
                    {
                        "deal_id": "direct_20261221_butter",
                        "product_id": "5001",
                        "item_id": "50010",
                        "option_key": butter_key,
                        "source": "direct_tracker",
                        "coupang_category": "식품",
                        "clean_title": "프레지덩 미니 버터 200g",
                        "sale_price": 6980,
                        "shipping_type": "wow_free",
                        "shipping_label": "와우 무료배송",
                        "is_rocket": True,
                        "deeplink": "https://link.coupang.com/a/butter",
                    },
                    butter_drop, set(), queue, now_dt=now_dt, price_db=db, quota=quota,
                    external_chart_lookup=Mock(return_value={
                        "coupang_url": "https://www.coupang.com/vp/products/5001",
                        "baseline_source": "dealbago", "comparison_price": 9737, "observed_min": 6980,
                    }),
                )
                self.assertTrue(ok_butter)
                self.assertEqual(queue[-1]["orig_price"], 9737)
                self.assertEqual(queue[-1]["comparison_label"], "관측 평균")
                self.assertEqual(queue[-1]["discount_rate"], 28)
                ok_hotpack = push_deals._enqueue_verified_direct_drop(
                    {
                        "deal_id": "direct_20261221_hotpack",
                        "product_id": "5002",
                        "item_id": "50020",
                        "option_key": hotpack_key,
                        "source": "direct_tracker",
                        "category": "living",
                        "clean_title": "온종일화롯불 포켓형 핫팩 100g 60개",
                        "sale_price": 13500,
                        "shipping_type": "wow_free",
                        "shipping_label": "와우 무료배송",
                        "is_rocket": True,
                        "deeplink": "https://link.coupang.com/a/hotpack",
                    },
                    hotpack_drop, set(), queue, now_dt=now_dt, price_db=db, quota=quota,
                )
                self.assertTrue(ok_hotpack)
                self.assertEqual(len(queue), 4)

                # 실제 발송 15건 도달 시 차단
                cap_r = {}
                self.assertFalse(
                    push_deals._enqueue_verified_direct_drop(
                        {
                            "product_id": "5003", "option_key": "pid:5003:vid:50033",
                            "source": "direct_tracker", "category": "food",
                            "clean_title": "서울우유 1L 2개", "sale_price": 4500,
                            "shipping_type": "wow_free", "shipping_label": "와우 무료배송",
                            "deeplink": "https://link.coupang.com/a/cap",
                        },
                        {"tier": "verified_5d", "base_price": 7000, "drop_pct": 35, "distinct_days": 10},
                        set(), queue, now_dt=now_dt, price_db=db,
                        quota={"direct_tracker_sent": 15}, reject_reasons=cap_r,
                    )
                )
                self.assertEqual(cap_r.get("dt_daily_cap"), 1)

                # 미등록 브랜드 검증 경계
                r_unreg = {}
                self.assertFalse(
                    push_deals._enqueue_verified_direct_drop(
                        {
                            "product_id": "5004", "item_id": "50040", "option_key": "pid:5004:vid:50044",
                            "source": "direct_tracker", "category": "living",
                            "clean_title": "무명 공방 수세미 10개", "sale_price": 8000,
                            "shipping_type": "free", "shipping_label": "무료배송", "is_rocket": False,
                            "deeplink": "https://link.coupang.com/a/u4",
                        },
                        {"tier": "verified_5d", "base_price": 12000, "drop_pct": 33, "distinct_days": 10, "min_price": 8000},
                        set(), [], now_dt=now_dt, price_db=db, quota={"direct_tracker_sent": 0}, reject_reasons=r_unreg,
                    )
                )
                self.assertEqual(r_unreg.get("dt_unrecognized_brand"), 1)

                r_short = {}
                self.assertFalse(
                    push_deals._enqueue_verified_direct_drop(
                        {
                            "product_id": "5005", "item_id": "50050", "option_key": "pid:5005:vid:50055",
                            "source": "direct_tracker", "category": "living",
                            "clean_title": "무명 리빙 수건 5장", "sale_price": 12000,
                            "shipping_type": "wow_free", "shipping_label": "와우 무료배송", "is_rocket": True,
                            "deeplink": "https://link.coupang.com/a/u5",
                        },
                        {"tier": "verified_5d", "base_price": 18000, "drop_pct": 33, "distinct_days": 5, "min_price": 12000},
                        set(), [], now_dt=now_dt, price_db=db, quota={"direct_tracker_sent": 0}, reject_reasons=r_short,
                    )
                )
                self.assertEqual(r_short.get("dt_short_history_unverified"), 1)

                # 로켓 3~6일 관측 + 외부 차트 확인 -> 보수적 min(base_p, ext_avg) 적용 후 통과
                q_short_ok = []
                ext_lookup = Mock(return_value={
                    "coupang_url": "https://www.coupang.com/vp/products/5005",
                    "comparison_price": 16000, "observed_min": 12000,
                    "review_count": 320, "rating_value": 4.7, "baseline_source": "lowchart", "observed_days": 21,
                })
                self.assertTrue(
                    push_deals._enqueue_verified_direct_drop(
                        {
                            "product_id": "5005", "item_id": "50050", "option_key": "pid:5005:vid:50055",
                            "source": "direct_tracker", "category": "living",
                            "clean_title": "무명 리빙 수건 5장", "sale_price": 12000,
                            "shipping_type": "wow_free", "shipping_label": "와우 무료배송", "is_rocket": True,
                            "deeplink": "https://link.coupang.com/a/u5",
                        },
                        {"tier": "verified_5d", "base_price": 18000, "drop_pct": 33, "distinct_days": 5, "min_price": 12000},
                        set(), q_short_ok, now_dt=now_dt, price_db=db, quota={"direct_tracker_sent": 0},
                        external_chart_lookup=ext_lookup,
                    )
                )
                self.assertEqual(q_short_ok[0]["orig_price"], 16000)
                self.assertEqual(q_short_ok[0]["discount_rate"], 25)
                self.assertEqual(q_short_ok[0]["review_count"], 320)

                # 일반 판매자 + 외부 차트(리뷰 200건, 평점 4.7) -> 통과
                q_3p_ok = []
                self.assertTrue(
                    push_deals._enqueue_verified_direct_drop(
                        {
                            "product_id": "5006", "item_id": "50060", "option_key": "pid:5006:vid:50066",
                            "source": "direct_tracker", "category": "living",
                            "clean_title": "무명 공방 수건 5장", "sale_price": 12000,
                            "shipping_type": "free", "shipping_label": "무료배송", "is_rocket": False,
                            "deeplink": "https://link.coupang.com/a/u6",
                        },
                        {
                            "tier": "verified_5d", "base_price": 16000, "drop_pct": 25, "distinct_days": 10, "min_price": 12000,
                            "external_chart": {
                                "coupang_url": "https://www.coupang.com/vp/products/5006",
                                "comparison_price": 16000, "observed_min": 12000,
                                "review_count": 200, "rating_value": 4.7, "baseline_source": "lowchart", "observed_days": 21,
                            },
                        },
                        set(), q_3p_ok, now_dt=now_dt, price_db=db, quota={"direct_tracker_sent": 0},
                    )
                )
                self.assertEqual(len(q_3p_ok), 1)

                # 로켓 7일+ 관측이나 최근 최저가 근접 아님 -> dt_not_recent_low 차단
                r_not_low = {}
                self.assertFalse(
                    push_deals._enqueue_verified_direct_drop(
                        {
                            "product_id": "5007", "item_id": "50070", "option_key": "pid:5007:vid:50077",
                            "source": "direct_tracker", "category": "living",
                            "clean_title": "무명 리빙 수납함", "sale_price": 12000,
                            "shipping_type": "wow_free", "shipping_label": "와우 무료배송", "is_rocket": True,
                            "deeplink": "https://link.coupang.com/a/u7",
                        },
                        {"tier": "verified_5d", "base_price": 16000, "drop_pct": 25, "distinct_days": 10, "min_price": 10000, "is_new_low": False},
                        set(), [], now_dt=now_dt, price_db=db, quota={"direct_tracker_sent": 0}, reject_reasons=r_not_low,
                    )
                )
                self.assertEqual(r_not_low.get("dt_not_recent_low"), 1)

            # 가격 조작 패턴(max >= min * 3) 차단 유지
            manip_key = "pid:5008:vid:50088"
            for d_ago, p in ((5, 10000), (4, 30000), (3, 15000), (2, 15000), (1, 15000)):
                db.record_observation(
                    manip_key, "5008", p, p, shipping_type="wow_free",
                    category="living", source="direct_tracker", now=now_dt - timedelta(days=d_ago),
                )
            self.assertIsNone(push_deals._evaluate_direct_price_drop(db, manip_key, "wow_free", 9000, "living", now_dt=now_dt))

        # 2) 대기열 2시간 TTL + 재조회 실패 3회 + API 예산 부족 분리 + 5분/15분/30분 백오프 + 저장 보장
        base_ts = int(now_dt.timestamp())
        def _mk_item(pid, queued_at=base_ts):
            return {
                "deal_id": f"dt_{pid}", "source": "direct_tracker", "product_id": str(pid),
                "item_id": f"{pid}1", "option_key": f"pid:{pid}:vid:{pid}2",
                "clean_title": "테스트 상품 100g 10개", "sale_price": 10000, "orig_price": 15000,
                "discount_rate": 33, "shipping_label": "와우 무료배송", "queued_at": queued_at,
                "collection_run": f"run_{pid}",
            }

        with patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
             patch.object(push_deals, "_log_small_deal"):
            # API 예산 소진 -> 실패 횟수 미증가 + queue_budget_wait 기록
            it_budget = _mk_item(7001)
            st_budget = {}
            retry_b = set()
            push_deals._reset_search_api_budget()
            with patch.object(push_deals.coupang_api, "search_products", return_value={"rCode": "-1", "rMessage": "search_budget_blocked", "_blocked_reason": "hourly_cap"}):
                out = push_deals._filter_surviving_queue_items([it_budget], now_dt, funnel_stats=st_budget, retry_items=retry_b)
            self.assertEqual(out, [])
            self.assertIn(id(it_budget), retry_b)
            self.assertEqual(it_budget.get("recheck_fail_count", 0), 0)
            self.assertEqual(st_budget["direct_tracker"]["reasons"]["queue_budget_wait"], 1)

            # 동일 옵션 미발견 1회(5분) -> 3분 뒤 API 0회 스킵 -> 5분 뒤 2회(15분) -> 15분 뒤 3회 제거
            it_miss = _mk_item(7002)
            st_miss = {}
            push_deals._reset_search_api_budget()
            with patch.object(push_deals.coupang_api, "search_products", return_value={"rCode": "0", "data": []}) as srch:
                r1 = set()
                push_deals._filter_surviving_queue_items([it_miss], now_dt, funnel_stats=st_miss, retry_items=r1)
                self.assertIn(id(it_miss), r1)
                self.assertEqual(it_miss["recheck_fail_count"], 1)
                self.assertEqual(srch.call_count, 1)

                r_skip = set()
                push_deals._filter_surviving_queue_items([it_miss], now_dt + timedelta(minutes=3), funnel_stats=st_miss, retry_items=r_skip)
                self.assertIn(id(it_miss), r_skip)
                self.assertEqual(srch.call_count, 1)

                r2 = set()
                push_deals._filter_surviving_queue_items([it_miss], now_dt + timedelta(minutes=5), funnel_stats=st_miss, retry_items=r2)
                self.assertIn(id(it_miss), r2)
                self.assertEqual(it_miss["recheck_fail_count"], 2)
                self.assertEqual(it_miss["recheck_next_at"], base_ts + 20 * 60)

                r3 = set()
                push_deals._filter_surviving_queue_items([it_miss], now_dt + timedelta(minutes=20), funnel_stats=st_miss, retry_items=r3)
                self.assertNotIn(id(it_miss), r3)
                self.assertEqual(st_miss["direct_tracker"]["reasons"]["queue_recheck_fail_drop"], 1)

            # 일시 오류 -> recheck_fail_count 미증가 + 5분/15분/30분 백오프
            it_err = _mk_item(7003)
            push_deals._reset_search_api_budget()
            with patch.object(push_deals.coupang_api, "search_products", side_effect=RuntimeError("timeout")):
                push_deals._filter_surviving_queue_items([it_err], now_dt, retry_items=set())
                self.assertEqual(it_err.get("recheck_fail_count", 0), 0)
                self.assertEqual(it_err["recheck_next_at"], base_ts + 5 * 60)
                push_deals._filter_surviving_queue_items([it_err], now_dt + timedelta(minutes=5), retry_items=set())
                self.assertEqual(it_err.get("recheck_fail_count", 0), 0)
                self.assertEqual(it_err["recheck_next_at"], base_ts + 20 * 60)
                push_deals._filter_surviving_queue_items([it_err], now_dt + timedelta(minutes=20), retry_items=set())
                self.assertEqual(it_err.get("recheck_fail_count", 0), 0)
                self.assertEqual(it_err["recheck_next_at"], base_ts + 50 * 60)

            # 2시간 경과 즉시 대기만료
            it_exp = _mk_item(7004, queued_at=base_ts - 2 * 3600)
            st_exp = {}
            r_exp = set()
            push_deals._filter_surviving_queue_items([it_exp], now_dt, funnel_stats=st_exp, retry_items=r_exp)
            self.assertNotIn(id(it_exp), r_exp)
            self.assertEqual(st_exp["direct_tracker"]["reasons"]["queue_expired"], 1)

            # flush_flyer_queue에서 retry 유지 시에도 save_flyer_queue 호출되어 백오프 메타 저장 보장
            it_save = _mk_item(7005)
            save_mock = Mock()
            with patch.object(push_deals, "save_flyer_queue", save_mock), \
                 patch.object(push_deals, "is_quiet_hours", return_value=False), \
                 patch.object(push_deals, "should_flush_partial_queue", return_value=(True, "immediate")), \
                 patch.object(push_deals.coupang_api, "search_products", return_value={"rCode": "0", "data": []}):
                push_deals.flush_flyer_queue([it_save], {"community_sent": 0, "goldbox_sent": 0}, now_dt=now_dt, now_ts=float(base_ts))
            self.assertEqual(it_save["recheck_fail_count"], 1)
            save_mock.assert_called()

    def test_direct_cross_check_short_food_and_seller_bypass(self):
        from unittest.mock import patch
        item = {
            "product_id": "123", "item_id": "12", "option_key": "pid:123:vid:13",
            "source": "direct_tracker", "clean_title": "무명 버터 500g", "category": "food",
            "is_rocket": True, "sale_price": 6980, "deeplink": "https://link.coupang.com/a/test",
            "shipping_label": "와우 무료배송", "shipping_type": "wow_free",
        }
        drop = {"tier": "verified_5d", "base_price": 9980, "drop_pct": 30, "distinct_days": 5}
        chart = {"coupang_url": "https://www.coupang.com/vp/products/123", "comparison_price": 9737,
                 "baseline_source": "dealbago", "observed_min": 6980, "observed_days": 15}
        with patch.object(push_deals, "register_tracked_link") as register:
            for meta, evidence, reason in (
                (item, drop, "dt_short_history_unverified"),
                (dict(item, is_rocket=False), dict(drop, distinct_days=12, external_chart=chart), "dt_unrecognized_brand"),
                (dict(item, is_rocket=False, category="living", sale_price=350000),
                 dict(drop, base_price=500000, distinct_days=12, external_chart=chart), "dt_unrecognized_brand"),
                (item, dict(drop, external_chart=dict(chart, comparison_price=7500)), "dt_external_below_min"),
            ):
                reasons, verified = {}, {}
                self.assertFalse(push_deals._enqueue_verified_direct_drop(
                    meta, evidence, set(), [], reject_reasons=reasons, verified_out=verified))
                self.assertEqual(reasons, {reason: 1})
                self.assertEqual(verified, {})
            register.assert_not_called()

    def test_old_direct_half_without_proof_never_consumes_search(self):
        from datetime import datetime
        now = datetime.now(push_deals.KST)
        old = {"deal_id": "legacy", "source": "direct_tracker", "clean_title": "제주삼다수 그린 무라벨",
               "queued_at": int(now.timestamp()), "sale_price": 15000, "orig_price": 30000, "discount_rate": 50}
        with patch.object(push_deals, "_filter_d1_already_published", return_value=[old]), patch.object(
                push_deals, "_refresh_posted_price") as refresh:
            self.assertEqual(push_deals._filter_surviving_queue_items([old], now), [])
            refresh.assert_not_called()

    def test_five_direct_tracker_hardening_fixes(self):
        from datetime import datetime, timedelta
        from pathlib import Path
        from unittest.mock import Mock, patch
        import tempfile
        import price_history as ph
        import push_deals

        now_dt = datetime(2026, 12, 21, 20, 15, tzinfo=push_deals.KST)

        # ① 검색 API 예산 부족 시 touch_tracked_item 미호출 + 오류 미집계 + 즉시 중단
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "bud.db"))
            due_wl = [
                {"option_key": "pid:10:vid:11", "product_id": "10", "title": "상품A", "search_query": "상품A", "priority": 5},
                {"option_key": "pid:20:vid:22", "product_id": "20", "title": "상품B", "search_query": "상품B", "priority": 5},
            ]
            push_deals._reset_search_api_budget()
            with patch.object(db, "list_due_tracked_items", return_value=due_wl), \
                 patch.object(db, "touch_tracked_item") as touch_mock, \
                 patch.object(push_deals, "sync_user_watch_alerts_to_watchlist"), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals.coupang_api, "search_products", return_value={"rCode": "-1", "rMessage": "search_budget_blocked", "_blocked_reason": "hourly_cap"}) as srch_mock:
                funnel = {}
                st = push_deals.run_direct_coupang_price_tracker(set(), db, now_dt=now_dt, category_rows=[], funnel_by_source=funnel)
            self.assertEqual(funnel["direct_tracker"]["reasons"]["recheck_budget_skipped"], 1)
            self.assertEqual(srch_mock.call_count, 1)
            self.assertEqual(st["recheck_attempts"], 0)
            self.assertEqual(st["recheck_errors"], 0)
            self.assertEqual(st["recheck_budget_skipped"], 1)
            touch_mock.assert_not_called()

        # ② 식품 오분류 차단 + 쿠팡 공식 카테고리 우선 판별
        self.assertEqual(ph.classify_deal_category("프레지덩 미니 버터", "", "식품"), "food")
        self.assertEqual(ph.classify_deal_category("아카시아꿀 500g"), "food")
        for non_food in (
            "버터 나이프",
            "꿀잠 베개",
            "꿀잠 수면안대",
            "버터플라이 탁구 라켓",
            "강아지 버터 쿠키",
            "시어버터 핸드크림",
        ):
            self.assertNotEqual(ph.classify_deal_category(non_food), "food", non_food)
        self.assertEqual(ph.classify_deal_category("꿀잠 베개", "", "홈인테리어"), "general")
        self.assertEqual(ph.classify_deal_category("스테인리스 버터 나이프", "", "주방용품"), "living")
        self.assertEqual(ph.classify_deal_category("강아지 버터 쿠키", "", "반려동물용품"), "general")

        # ③ 외부 평균가 보정 라벨 일치 & 규격 없는 반값 차단
        with tempfile.TemporaryDirectory() as td:
            db = ph.PriceHistoryDB(str(Path(td) / "ext_lbl.db"))
            with patch.object(push_deals, "register_tracked_link", return_value="https://link.coupang.com/a/ext"), \
                 patch.object(push_deals, "save_flyer_queue"), \
                 patch.object(push_deals, "save_seen"), \
                 patch.object(push_deals, "_enqueue_immediate_category_dm"), \
                 patch.object(push_deals, "is_quiet_hours", return_value=True):
                q_lbl = []
                ok_lbl = push_deals._enqueue_verified_direct_drop(
                    {
                        "product_id": "6001", "item_id": "60010", "option_key": "pid:6001:vid:60011",
                        "source": "direct_tracker", "category": "living",
                        "clean_title": "무명 리빙 매트", "sale_price": 12000,
                        "shipping_type": "wow_free", "shipping_label": "와우 무료배송", "is_rocket": True,
                        "deeplink": "https://link.coupang.com/a/m1",
                    },
                    {
                        "tier": "verified_5d", "base_price": 18000, "drop_pct": 33, "distinct_days": 5, "min_price": 12000,
                        "external_chart": {
                            "coupang_url": "https://www.coupang.com/vp/products/6001",
                            "comparison_price": 16000, "observed_min": 12000,
                            "review_count": 250, "rating_value": 4.6, "baseline_source": "lowchart", "observed_days": 21,
                        },
                    },
                    set(), q_lbl, now_dt=now_dt, price_db=db, quota={"direct_tracker_sent": 0},
                )
                self.assertTrue(ok_lbl)
                self.assertEqual(q_lbl[0]["comparison_label"], "3주 평균")
                self.assertIn("3주 평균", q_lbl[0]["evidence_badge"])
                self.assertNotIn("30일 중앙값", q_lbl[0]["observed_low_label"])

                # 용량/단가 없는 50% 반값(제주삼다수 케이스) 외부 근거 없으면 차단
                r_half = {}
                ok_half = push_deals._enqueue_verified_direct_drop(
                    {
                        "product_id": "6002", "item_id": "60020", "option_key": "pid:6002:vid:60022",
                        "source": "direct_tracker", "category": "food", "coupang_category": "식품",
                        "clean_title": "제주삼다수 그린 무라벨", "sale_price": 15000, "unit_info": "",
                        "shipping_type": "free", "shipping_label": "무료배송", "is_rocket": False,
                        "deeplink": "https://link.coupang.com/a/sam",
                    },
                    {"tier": "verified_5d", "base_price": 30000, "drop_pct": 50, "distinct_days": 9, "is_new_low": True},
                    set(), [], now_dt=now_dt, price_db=db, quota={"direct_tracker_sent": 0}, reject_reasons=r_half,
                )
                self.assertFalse(ok_half)
                self.assertEqual(r_half.get("dt_unverified_half_off"), 1)

                # ④ 미등록 일반 판매자 예외 제거 (딜바고 리뷰0/평점0 차단 + observed_min=0 차단)
                r_zero_rev = {}
                ok_zero_rev = push_deals._enqueue_verified_direct_drop(
                    {
                        "product_id": "6003", "item_id": "60030", "option_key": "pid:6003:vid:60033",
                        "source": "direct_tracker", "category": "living",
                        "clean_title": "무명 공방 컵 2개", "sale_price": 12000,
                        "shipping_type": "free", "shipping_label": "무료배송", "is_rocket": False,
                        "deeplink": "https://link.coupang.com/a/cup",
                    },
                    {
                        "tier": "verified_5d", "base_price": 16000, "drop_pct": 25, "distinct_days": 10, "min_price": 12000,
                        "external_chart": {
                            "coupang_url": "https://www.coupang.com/vp/products/6003",
                            "comparison_price": 16000, "observed_min": 12000,
                            "review_count": 0, "rating_value": 0.0, "baseline_source": "dealbago", "observed_days": 15,
                        },
                    },
                    set(), [], now_dt=now_dt, price_db=db, quota={"direct_tracker_sent": 0}, reject_reasons=r_zero_rev,
                )
                self.assertFalse(ok_zero_rev)
                self.assertEqual(r_zero_rev.get("dt_unrecognized_brand"), 1)

                r_no_min = {}
                ok_no_min = push_deals._enqueue_verified_direct_drop(
                    {
                        "product_id": "6004", "item_id": "60040", "option_key": "pid:6004:vid:60044",
                        "source": "direct_tracker", "category": "living",
                        "clean_title": "무명 공방 접시 2개", "sale_price": 12000,
                        "shipping_type": "free", "shipping_label": "무료배송", "is_rocket": False,
                        "deeplink": "https://link.coupang.com/a/plate",
                    },
                    {
                        "tier": "verified_5d", "base_price": 16000, "drop_pct": 25, "distinct_days": 10, "min_price": 10000, "is_new_low": False,
                        "external_chart": {
                            "coupang_url": "https://www.coupang.com/vp/products/6004",
                            "comparison_price": 16000, "observed_min": 0,
                            "review_count": 200, "rating_value": 4.7, "baseline_source": "lowchart", "observed_days": 21,
                        },
                    },
                    set(), [], now_dt=now_dt, price_db=db, quota={"direct_tracker_sent": 0}, reject_reasons=r_no_min,
                )
                self.assertFalse(ok_no_min)
                self.assertEqual(r_no_min.get("dt_not_recent_low"), 1)

        # ⑤ 최종 발송 직전 하루 15건 상한 재확인 (direct_tracker_sent=14 + 대기열 2건 -> 1건만 발송)
        base_ts = int(now_dt.timestamp())
        dt_q = [
            {
                "deal_id": "dt_cap_1", "source": "direct_tracker", "product_id": "8801",
                "option_key": "pid:8801:vid:1", "clean_title": "서울우유 1L 2개",
                "sale_price": 4500, "orig_price": 7000, "discount_rate": 35, "hotdeal_score": 80,
                "queued_at": base_ts, "collection_run": "cap_run", "deeplink": "https://link.coupang.com/a/c1",
            },
            {
                "deal_id": "dt_cap_2", "source": "direct_tracker", "product_id": "8802",
                "option_key": "pid:8802:vid:2", "clean_title": "오뚜기 진라면 5개",
                "sale_price": 3200, "orig_price": 5000, "discount_rate": 36, "hotdeal_score": 79,
                "queued_at": base_ts, "collection_run": "cap_run", "deeplink": "https://link.coupang.com/a/c2",
            },
        ]
        cap_quota = {"community_sent": 14, "goldbox_sent": 0, "direct_tracker_sent": 14}
        sent_batches = []
        with patch.object(push_deals, "_filter_surviving_queue_items", side_effect=lambda b, *_a, **_kw: list(b)), \
             patch.object(push_deals, "is_quiet_hours", return_value=False), \
             patch.object(push_deals, "should_flush_partial_queue", return_value=(True, "immediate")), \
             patch.object(push_deals, "save_flyer_queue"), \
             patch.object(push_deals, "_log_small_deal"), \
             patch.object(push_deals, "_send_and_record_flyer_batch", side_effect=lambda b, q, **_kw: (sent_batches.append([x["deal_id"] for x in b]), q.__setitem__("direct_tracker_sent", q["direct_tracker_sent"] + len(b)), (len(b), False))[-1]):
            n_sent = push_deals.flush_flyer_queue(dt_q, cap_quota, now_dt=now_dt, now_ts=float(base_ts))
        self.assertEqual(n_sent, 1)
        self.assertEqual(cap_quota["direct_tracker_sent"], 15)
        self.assertEqual(len(sent_batches), 1)
        self.assertEqual(len(sent_batches[0]), 1)

if __name__ == "__main__":
    unittest.main()
