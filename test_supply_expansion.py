import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("COUPANG_ACCESS_KEY", "unit-test")
os.environ.setdefault("COUPANG_SECRET_KEY", "unit-test")

import enuri_market
import naver_market
import price_history as ph
import push_deals
import toss_sharelink


def _mock_resp(status_code=200, text="", content=None):
    resp = MagicMock()
    resp.status_code = status_code
    if content is None:
        content = text.encode("utf-8")
    elif not text:
        text = content.decode("utf-8", errors="replace")
    resp.content = content
    resp.text = text
    resp.headers = {"content-type": "text/html; charset=utf-8"}
    resp.raise_for_status = MagicMock(
        side_effect=None if status_code == 200 else push_deals.requests.HTTPError(f"HTTP {status_code}", response=resp)
    )
    return resp


class TestSupplyExpansion(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "test.db")
        self.db = ph.PriceHistoryDB(self.db_path)
        self.seen_path = str(Path(self._tmp.name) / "seen_deals.json")
        self._orig_blocked = set(push_deals._RUN_BLOCKED_SOURCES)
        push_deals._RUN_BLOCKED_SOURCES.clear()
        push_deals._reset_search_api_budget()

    def tearDown(self):
        push_deals._RUN_BLOCKED_SOURCES.clear()
        push_deals._RUN_BLOCKED_SOURCES.update(self._orig_blocked)
        push_deals._reset_search_api_budget()
        self._tmp.cleanup()

    def test_ohmyget_go_robots_txt_compliance(self):
        with patch.object(toss_sharelink.requests, "get", side_effect=AssertionError("must not fetch /go/")):
            self.assertIsNone(toss_sharelink._resolve_ohmyget_go_redirect("https://ohmyget.com/go/toss-deal-123"))

        now = datetime(2026, 12, 31, 1, 0, tzinfo=toss_sharelink.timezone.utc)
        posted = (now - timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
        html_doc = (
            '<html><body>'
            '<a href="/go/out?id=arca-1&amp;u=https%3A%2F%2Ftoss.shopping%2Ft%2F991122">구형 토스 사과 3kg 12,900원 무료배송 10분전</a>'
            '<article data-deal-id="toss-deal-7"><a href="/go/toss-deal-7">신형 토스 우유 1L 4팩 9,900원 무료배송</a></article>'
            '<script>{"id":"toss-deal-7","title":"신형 토스 우유 1L 4팩","price_label":"9,900원",'
            f'"posted_at":"{posted}","go_url":"/go/toss-deal-7"}}</script>'
            '</body></html>'
        )
        # 기본(go_resolver 미주입): /go/toss-deal-7은 조회하지 않고 구형 u=만 추출
        with patch.object(toss_sharelink.requests, "get", side_effect=AssertionError("must not fetch /go/")):
            rows_default = toss_sharelink.collect_ohmyget_toss_candidates(lambda _: html_doc, now=now)
        self.assertEqual([r["taca_id"] for r in rows_default], [991122])

        # 명시적 go_resolver 주입(테스트용): 신형 카드도 정상 파싱
        rows_injected = toss_sharelink.collect_ohmyget_toss_candidates(
            lambda _: html_doc,
            now=now,
            go_resolver=lambda u: "https://toss.shopping/t/778899" if u.endswith("/go/toss-deal-7") else None,
        )
        self.assertEqual(sorted(r["taca_id"] for r in rows_injected), [778899, 991122])

    def test_fmkorea_etoland_dogdrip_geniealert_wiring_and_labels(self):
        dummy = lambda x: x
        with patch.object(push_deals, "ENABLE_FMKOREA_SOURCE", False):
            kr_default = [s for _, _, s in push_deals._build_runner_sources(True, dummy)]
        self.assertNotIn("fmkorea", kr_default)
        with patch.object(push_deals, "ENABLE_FMKOREA_SOURCE", True):
            kr_sources = [s for _, _, s in push_deals._build_runner_sources(True, dummy)]
        gha_sources = [s for _, _, s in push_deals._build_runner_sources(False, dummy)]

        for s in ("fmkorea", "etoland", "dogdrip", "geniealert"):
            self.assertIn(s, kr_sources)
        self.assertNotIn("geniealert", gha_sources)

        class _SecResp:
            status_code = 200
            content = "<html><title>에펨코리아 보안 시스템</title><body>에펨코리아 보안 시스템</body></html>".encode("utf-8")
            text = "<html><title>에펨코리아 보안 시스템</title><body>에펨코리아 보안 시스템</body></html>"
            headers = {}

        with patch.object(push_deals, "_http_get", return_value=_SecResp()), \
             patch.object(push_deals, "_record_source_http_block") as m_blk:
            sec_out = push_deals.parse_fmkorea_detail("https://www.fmkorea.com/10705048970")
        self.assertEqual(sec_out, {"transient_error": True, "error_reason": "http_430"})
        self.assertEqual(m_blk.call_args[0][0], "fmkorea")
        self.assertEqual(m_blk.call_args[0][1].status_code, 430)

        self.assertEqual(push_deals.SOURCE_MIN_POLL_INTERVAL_MINUTES["fmkorea"], 15)
        self.assertEqual(push_deals.SOURCE_MIN_POLL_INTERVAL_MINUTES["etoland"], 15)
        self.assertEqual(push_deals.SOURCE_MIN_POLL_INTERVAL_MINUTES["dogdrip"], 15)
        self.assertEqual(push_deals.SOURCE_MIN_POLL_INTERVAL_MINUTES["geniealert"], 30)
        self.assertEqual(push_deals.SOURCE_403_COOLDOWN_OVERRIDES["fmkorea"], 360)

        for host, site in (
            ("geniealert.co.kr", "geniealert"),
            ("www.geniealert.co.kr", "geniealert"),
            ("etoland.co.kr", "etoland"),
            ("www.etoland.co.kr", "etoland"),
            ("dogdrip.net", "dogdrip"),
            ("www.dogdrip.net", "dogdrip"),
        ):
            self.assertEqual(push_deals._DISCOVERY_ALLOWED_HOSTS[host], site)
        for host, site in (
            ("etoland.co.kr", "etoland"),
            ("www.etoland.co.kr", "etoland"),
            ("dogdrip.net", "dogdrip"),
            ("www.dogdrip.net", "dogdrip"),
        ):
            self.assertEqual(push_deals._TOSS_ALLOWED_HOSTS[host], site)
        self.assertIn("geniealert.co.kr", push_deals._DISCOVERY_ALLOWED_HOSTS)
        self.assertIn("geniealert", push_deals._PERSISTENT_HTTP_COOLDOWN_SOURCES)
        for src in ("etoland", "dogdrip", "geniealert", "toss_etoland", "toss_dogdrip"):
            self.assertIn(src, push_deals.SOURCE_LABEL_MAP)
        self.assertEqual(push_deals._TOSS_CLOSURE_SOURCE_MAP["toss_etoland"], "etoland")
        self.assertEqual(push_deals._TOSS_CLOSURE_SOURCE_MAP["toss_dogdrip"], "dogdrip")

    def test_etoland_collector_full_slug_and_strict_wrid_body_scoping(self):
        slug = "쿠팡-풀무원-만두-1kg-9900원-9699123"
        list_html = f"""
        <html><body>
          <div class="row"><span class="badge">[쿠팡]</span>
            <a href="/b/hotdeal/view/{slug}?page=1">풀무원 만두 1kg 9,900원 무료배송 (12)</a>
            <span>18|210</span>
          </div>
          <div class="row"><a href="/b/hotdeal/view/오늘의-쿠팡-핫딜-best-10-9699692">오늘의 쿠팡 핫딜 BEST 10 (12월 30일) (35)</a></div>
          <div class="row"><a href="/b/hotdeal/view/쿠팡이츠-할인-9699001">[쿠팡이츠] 치킨 5,000원 할인</a></div>
          <div class="row"><a href="/b/hotdeal/view/종료-생수-9699002">[종료] [쿠팡] 생수 2L 12병</a></div>
        </body></html>
        """
        with patch.object(push_deals, "_http_get", return_value=_mock_resp(200, list_html)):
            rows = push_deals.collect_etoland_deals()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "etoland_9699123")
        self.assertEqual(rows[0]["link"], f"https://www.etoland.co.kr/b/hotdeal/view/{slug}")
        self.assertEqual(rows[0]["comments"], 12)
        self.assertEqual(rows[0]["votes"], 18)

        # 사이드바에 다른 wrId 쿠팡 링크만 있을 때 절대 혼입되지 않음
        leak_html = """
        <html><body>
          <aside><a href="/link/hotdeal?wrId=1111111">https://www.coupang.com/vp/products/999999?itemId=1&vendorItemId=2</a></aside>
          <main><h1>풀무원 만두 1kg</h1><div class="empty">링크 없음</div></main>
        </body></html>
        """
        with patch.object(push_deals, "_http_get", return_value=_mock_resp(200, leak_html)):
            self.assertIsNone(push_deals.parse_etoland_detail(rows[0]["link"]))

        ok_html = """
        <html><body>
          <aside><a href="/link/hotdeal?wrId=1111111">https://www.coupang.com/vp/products/999999?itemId=1&vendorItemId=2</a></aside>
          <main>
            <h1>풀무원 만두 1kg 9,900원 무료배송</h1>
            <div class="link-box">
              <a href="/link/hotdeal?wrId=9699123">https://www.coupang.com/vp/products/8307792707?itemId=23969820408&amp;vendorItemId=95509702916</a>
              <p>9,900원 무료배송 로켓배송</p>
            </div>
          </main>
        </body></html>
        """
        with patch.object(push_deals, "_http_get", return_value=_mock_resp(200, ok_html)):
            detail = push_deals.parse_etoland_detail(rows[0]["link"])
        self.assertIsNotNone(detail)
        self.assertIn("8307792707", detail["coupang_url"])
        self.assertEqual(detail["extracted_price"], 9900)
        self.assertIn("무료배송", detail["extracted_shipping"])

    def test_dogdrip_collector_and_body_scoped_detail(self):
        list_html = """
        <html><body><ul class="ed list">
          <li><a class="title-link" data-document-srl="742106458" href="/hotdeal/742106458?page=1">[쿠팡] 가습기 4L 176,000원 (무료)</a>
              <span class="ed vote-count">7</span><span class="comment-count">4</span></li>
          <li><a class="title-link" data-document-srl="742106459" href="/hotdeal/742106459">[네이버] 마우스 30,000원</a></li>
        </ul></body></html>
        """
        with patch.object(push_deals, "_http_get", return_value=_mock_resp(200, list_html)):
            rows = push_deals.collect_dogdrip_deals()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "dogdrip_742106458")
        self.assertEqual(rows[0]["link"], "https://www.dogdrip.net/hotdeal/742106458")
        self.assertEqual(rows[0]["votes"], 7)
        self.assertEqual(rows[0]["comments"], 4)

        sidebar_only = """
        <html><body>
          <aside><a href="https://www.coupang.com/vp/products/111111">사이드바 광고</a></aside>
          <table class="ed extra-value"><tr><th>쇼핑몰</th><td>네이버</td></tr></table>
          <div class="xe_content">본문 내용</div>
        </body></html>
        """
        with patch.object(push_deals, "_http_get", return_value=_mock_resp(200, sidebar_only)):
            self.assertIsNone(push_deals.parse_dogdrip_detail(rows[0]["link"]))

        detail_html = """
        <html><body>
          <aside><a href="https://www.coupang.com/vp/products/111111">사이드바 광고</a></aside>
          <table class="ed extra-value">
            <tr><th>링크</th><td><a href="https://www.coupang.com/vp/products/7675611263">상품</a></td></tr>
            <tr><th>쇼핑몰</th><td>쿠팡</td></tr>
            <tr><th>상품명</th><td>르젠 가열식 가습기 4L</td></tr>
            <tr><th>가격</th><td>176,000 원</td></tr>
            <tr><th>배송비</th><td>무료배송</td></tr>
          </table>
          <div class="xe_content">자동세척 기능 있음</div>
        </body></html>
        """
        with patch.object(push_deals, "_http_get", return_value=_mock_resp(200, detail_html)):
            detail = push_deals.parse_dogdrip_detail(rows[0]["link"])
        self.assertIsNotNone(detail)
        self.assertIn("7675611263", detail["coupang_url"])
        self.assertEqual(detail["extracted_price"], 176000)
        self.assertEqual(detail["extracted_shipping"], "무료배송")

    def test_category_best_ids_and_products_reco_observer(self):
        for cid in (1002, 1007, 1025, 1026):
            self.assertIn(cid, push_deals.CATEGORY_BEST_SHADOW_IDS)

        sample_reco = {
            "rCode": "0",
            "data": [{
                "productId": 8904044754,
                "productName": "해표 순알콩 국간장 840ml 4개",
                "productPrice": 9740,
                "productImage": "https://img.coupang.com/test.jpg",
                "productUrl": "https://link.coupang.com/re/AFFSDPWAC2?pageKey=8904044754&itemId=11223344&vendorItemId=55667788",
                "categoryName": "식품",
                "isRocket": True,
                "isFreeShipping": True,
            }],
        }
        observed = []
        funnel = {}
        now = datetime(2026, 12, 31, 12, 0, tzinfo=push_deals.KST)
        with patch.object(push_deals.coupang_api, "_request", return_value=sample_reco) as m_req, \
             patch.object(push_deals.coupang_api, "create_verified_product_link", return_value="https://link.coupang.com/a/abc123") as m_mint, \
             patch.object(push_deals, "save_seen"):
            stat = push_deals.run_coupang_reco_observe(
                set(), self.db, now_dt=now, funnel_by_source=funnel, observed_rows=observed,
            )
        m_req.assert_called_once()
        args, kwargs = m_req.call_args
        self.assertEqual(args[0], "GET")
        self.assertEqual(args[1], "/v2/providers/affiliate_open_api/apis/openapi/v1/products/reco")
        self.assertNotIn("subId", kwargs["params"])
        self.assertEqual(kwargs["params"]["imageSize"], "512x512")
        m_mint.assert_called_once_with(
            "https://www.coupang.com/vp/products/8904044754?itemId=11223344&vendorItemId=55667788",
            sub_id=None,
        )
        self.assertEqual(stat["price_ok"], 1)
        self.assertEqual(len(observed), 1)
        self.assertIn("AFFSDP", observed[0]["productUrl"])
        self.assertEqual(observed[0]["_official_short_url"], "https://link.coupang.com/a/abc123")
        pts = self.db.get_option_price_series("pid:8904044754:vid:55667788", shipping_type="rocket", days=7, now=now)
        self.assertTrue(pts or self.db.get_option_price_series("pid:8904044754:vid:55667788", shipping_type="free", days=7, now=now)
                        or self.db.get_option_price_series("pid:8904044754:vid:55667788", shipping_type="wow_free", days=7, now=now))

        # API 오류 시 fail-soft
        funnel_err = {}
        with patch.object(push_deals.coupang_api, "_request", side_effect=RuntimeError("boom")):
            stat_err = push_deals.run_coupang_reco_observe(set(), self.db, now_dt=now, funnel_by_source=funnel_err)
        self.assertEqual(stat_err["price_ok"], 0)
        self.assertEqual(funnel_err["coupang_reco"]["reasons"]["api_error"], 1)

    def test_lowchart_cooldown_jirum_gate_skip_flag_and_stale_quote_wait(self):
        push_deals._RUN_BLOCKED_SOURCES.add("lowchart")
        self.assertIsNone(push_deals._is_discovery_blocked("jirum", self.db))
        push_deals._RUN_BLOCKED_SOURCES.add("dealbago")
        self.assertIsNone(push_deals._is_discovery_blocked("jirum", self.db))
        push_deals._RUN_BLOCKED_SOURCES.add("geniealert")
        self.assertIsNotNone(push_deals._is_discovery_blocked("jirum", self.db))

        push_deals._RUN_BLOCKED_SOURCES.discard("dealbago")
        push_deals._RUN_BLOCKED_SOURCES.discard("geniealert")
        with patch.object(push_deals, "get_price_db", return_value=self.db), \
             patch.object(push_deals.deal_discovery, "parse_candidate", return_value={"skip_reason": "stale_quote"}) as m_pc:
            push_deals.parse_discovery_detail("https://dealbago.com/coupang/123")
            self.assertTrue(m_pc.call_args.kwargs["skip_lowchart"])

        # lowchart 쿨다운 중 stale_quote는 5회 재시도(stale_quote_wait) 하지 않고 즉시 종료
        seen = set()
        funnel = {}
        with patch.object(push_deals, "get_price_db", return_value=self.db), \
             patch.object(push_deals, "save_seen"):
            ok = push_deals.process_deal(
                {"id": "db_stale_1", "title": "테스트 상품", "link": "https://dealbago.com/coupang/1"},
                lambda _u: {"skip_reason": "stale_quote"},
                "dealbago",
                seen,
                ocr_cache={},
                funnel_stats=funnel,
            )
        self.assertFalse(ok)
        self.assertIn("db_stale_1", seen)
        self.assertIsNone(self.db.get_pending_wait("dealbago:db_stale_1"))
        self.assertEqual(funnel["dealbago"]["reasons"]["stale_quote_lowchart_cooldown"], 1)

    def test_ppomppu_image_mismatch_ad_skip_and_recheck_cap(self):
        # 광고/추천/단가 줄 무시
        self.assertEqual(
            push_deals._community_price_issue(
                "ppomppu", "생수 2L 12병 9,900원", {"extracted_price": 9900}, 9900,
                {"final_price": 9900, "discount_rate": 30, "orig_price": 14000},
                "추천 광고 50% 49,900원\n카드 무이자 40% 59,000원\n20% 35,000원/개",
            ),
            "",
        )
        # 1차 image_mismatch는 1회 재확인 대기, 2차(recheck_count>=1)는 영구 제외 + ocr_cache 정리
        row = {"id": "pp_im_1", "title": "테스트 음료 15,100원", "link": "https://www.ppomppu.co.kr/1", "votes": 5, "comments": 3}
        detail = {
            "coupang_url": "https://www.coupang.com/vp/products/555123",
            "extracted_title": "테스트 음료 15,100원",
            "extracted_price": 15100,
            "extracted_shipping": "무료배송",
            "body_text": "15,100원 (정가 27,000원, 44% 할인) 무료배송",
            "ocr_img_urls": ["https://img.example/1.png"],
        }
        seen = set()
        ocr_cache = {"pp_im_1": {"text": "44% 51,000원"}}
        funnel1 = {}
        with patch.object(push_deals, "get_price_db", return_value=self.db), \
             patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "save_ocr_cache"), \
             patch.object(push_deals, "get_or_extract_ocr_text", return_value=("44% 51,000원", False)):
            ok1 = push_deals.process_deal(row, lambda _u: detail, "ppomppu", seen, ocr_cache=ocr_cache, funnel_stats=funnel1)
        self.assertFalse(ok1)
        self.assertNotIn("pp_im_1", seen)
        self.assertEqual(funnel1["ppomppu"]["reasons"]["price_conflict"], 1)

        # DB 재확인 1회 누적 상태로 재호출(쿨다운 경과 모사) -> 영구 제외
        self.db.upsert_pending_wait("ppomppu:pp_im_1", "ppomppu", "pp_im_1", "pid:555123:cfg:x", row["link"], row["title"], "food", "image_mismatch", max_wait_minutes=240)
        funnel2 = {}
        with patch.object(push_deals, "get_price_db", return_value=self.db), \
             patch.object(self.db, "should_skip_wait_recheck", return_value=(False, "")), \
             patch.object(push_deals, "save_seen"), \
             patch.object(push_deals, "save_ocr_cache"), \
             patch.object(push_deals, "get_or_extract_ocr_text", return_value=("44% 51,000원", False)):
            ok2 = push_deals.process_deal(row, lambda _u: detail, "ppomppu", seen, ocr_cache=ocr_cache, funnel_stats=funnel2)
        self.assertFalse(ok2)
        self.assertIn("pp_im_1", seen)
        self.assertNotIn("pp_im_1", ocr_cache)
        self.assertIsNone(self.db.get_pending_wait("ppomppu:pp_im_1"))
        self.assertEqual(funnel2["ppomppu"]["reasons"]["price_conflict_dropped"], 1)

    def test_seen_deals_d1_partition_prevents_eviction(self):
        d1_keys = {f"d1_{i}" for i in range(800)}
        row_keys = {f"toss_row_{i}" for i in range(2000)}
        with patch.object(push_deals, "SEEN_FILE", self.seen_path):
            push_deals.save_seen(row_keys | d1_keys)
            with open(self.seen_path, "r", encoding="utf-8") as fh:
                saved = json.load(fh)
        saved_d1 = [k for k in saved if k.startswith("d1_")]
        saved_rows = [k for k in saved if k.startswith("toss_row_")]
        self.assertEqual(len(saved_d1), 600)
        self.assertEqual(len(saved_rows), 2000)

    def test_direct_tracker_it_rate_precheck_and_recheck_budget_reservation(self):
        now = datetime(2026, 12, 31, 12, 0, tzinfo=push_deals.KST)
        opt_key = "pid:900100:vid:11"
        for d_ago in range(8, 0, -1):
            self.db.record_observation(
                opt_key, "900100", 100_000, 100_000, shipping_type="rocket", category="it", now=now - timedelta(days=d_ago),
            )
        reasons = {}
        with patch.object(push_deals, "_verify_it_drop", side_effect=AssertionError("must not call _verify_it_drop")):
            res = push_deals._evaluate_direct_price_drop(
                self.db, opt_key, "rocket", 95_000, "it", now_dt=now, item_id="22", reasons=reasons,
            )
        self.assertIsNone(res)
        self.assertEqual(reasons, {})

        # 예약된 2개 검색 슬롯 보호 확인
        push_deals._reset_search_api_budget()
        push_deals._reserve_recheck_lookups(2)
        with patch.object(push_deals, "COUPANG_SEARCH_BUDGET_PER_RUN", 5):
            self.assertTrue(push_deals._consume_search_api_budget("seed:1"))
            self.assertTrue(push_deals._consume_search_api_budget("seed:2"))
            self.assertTrue(push_deals._consume_search_api_budget("seed:3"))
            self.assertFalse(push_deals._consume_search_api_budget("seed:4"))
            self.assertTrue(push_deals._consume_search_api_budget("recheck"))
            self.assertTrue(push_deals._consume_search_api_budget("recheck"))
            self.assertFalse(push_deals._consume_search_api_budget("recheck"))

    def test_unit_anomaly_min_samples_8_and_skip_reasons(self):
        self.assertEqual(push_deals.UNIT_ANOMALY_MIN_SAMPLES, 8)
        now = datetime(2026, 12, 31, 12, 0, tzinfo=push_deals.KST)
        reasons = {}
        # 표본 0개 -> ua_low_samples
        res_empty = push_deals._evaluate_unit_price_anomaly(
            self.db, "삼다수 생수 2L 6병", 6000,
            {"metric_type": "per_100ml", "metric_value": 50.0},
            "pid:10:vid:1", now_dt=now, reasons=reasons,
        )
        self.assertIsNone(res_empty)
        self.assertEqual(reasons["ua_low_samples"], 1)

        # 동일 버킷 표본 8개 적재(기존 15개 미만이어도 이제 감지 가능!)
        for idx in range(8):
            self.db.record_observation(
                f"pid:{7000 + idx}:vid:1", str(7000 + idx), 12000, 12000,
                shipping_type="free", category="food",
                metric_type="per_100ml", metric_value=100.0, unit_bucket="water",
                now=now - timedelta(days=1),
            )
        reasons2 = {}
        hit = push_deals._evaluate_unit_price_anomaly(
            self.db, "삼다수 생수 2L 6병", 6000,
            {"metric_type": "per_100ml", "metric_value": 50.0},
            "pid:9999:vid:1", now_dt=now, reasons=reasons2,
        )
        self.assertIsNotNone(hit)
        self.assertEqual(hit["pattern"], "unit_anomaly")
        self.assertEqual(hit["sample_count"], 8)

    def test_dealbada_dealspot_poll_intervals_and_toss_pipeline_wiring(self):
        dealbada_html = """
        <html><body>
          <div id="bo_v_title">케어웰 당뇨식 200ml 24개 (23,200원/무료)</div>
          <div id="bo_v_link"><a href="https://www.coupang.com/vp/products/50003">쿠팡</a></div>
          <div id="bo_v_con">무료배송</div>
        </body></html>
        """
        with patch.object(push_deals, "_http_get", return_value=_mock_resp(200, dealbada_html)):
            d_db = push_deals.parse_dealbada_detail("https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic&wr_id=50003")
        self.assertEqual(d_db["extracted_price"], 23200)
        self.assertEqual(d_db["extracted_shipping"], "무료배송")

        self.assertFalse(push_deals.ENABLE_DEALSPOT_FEED)
        self.assertGreater(push_deals._compute_source_next_interval_seconds("clien", local_kr_only=True), 0)
        self.assertGreater(push_deals._compute_source_next_interval_seconds("ruliweb", local_kr_only=True), 0)
        self.assertEqual(push_deals.TOSS_MAX_PER_RUN, 3)

        # run_toss_deal_pipeline: budget reservation + max_deals=20 + market_rejected log
        sample_deal = {
            "deal_id": "toss_777001",
            "row_id": "etoland_toss_777001",
            "taca_id": 777001,
            "clean_title": "테스트 식품 1kg",
            "sale_price": 15000,
            "market_rejected": "market_overpriced",
        }
        with patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
             patch.object(toss_sharelink, "is_configured", return_value=True), \
             patch.object(toss_sharelink, "collect_all_toss_deals", return_value=([sample_deal], {"etoland": 1})) as m_col, \
             patch.object(toss_sharelink, "enrich_toss_market_basis", side_effect=lambda d: d), \
             patch.object(enuri_market, "reserve_toss_budget") as m_en, \
             patch.object(naver_market, "reserve_toss_budget") as m_nv, \
             patch.object(push_deals, "save_seen"), \
             self.assertLogs(push_deals.logger, level="INFO") as cm:
            sent = push_deals.run_toss_deal_pipeline(set(), {"toss_sent": 0, "toss_night_sent": 0}, price_db=self.db, local_kr_only=True)
        self.assertEqual(sent, 0)
        self.assertEqual(m_col.call_args.kwargs["max_deals"], 20)
        m_en.assert_called_once_with(8)
        m_nv.assert_called_once_with(8)
        self.assertTrue(any("시세 제외" in line and "market_overpriced" in line for line in cm.output))


if __name__ == "__main__":
    unittest.main()
