"""Unit tests for deal_discovery expansion:
1) Lowchart 403/60m SPOF fix & Geniealert secondary option-level price-history oracle
2) Dealbago missing ?opt= unambiguous single-offer handling
3) Ohmyget v2 <article data-deal-id> + embedded JSON parser & 360m freshness window (Ohmyget/Whatdeal)
4) Geniealert discovery collector (list_geniealert_candidates / parse_geniealert_candidate)
"""
import json
import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import requests

import deal_discovery as dd

KST = timezone(timedelta(hours=9))


def _http_error(status_code: int) -> requests.HTTPError:
    resp = requests.Response()
    resp.status_code = status_code
    return requests.HTTPError(f"{status_code} Error", response=resp)


def _make_geniealert_html(
    *,
    pid: str = "1354128902",
    iid: str = "19307838551",
    vid: str = "86422158173",
    title: str = "풀무원 장칼국수 2인분, 439g, 2개",
    price: int = 7980,
    avg_p: int = 12839,
    min_p: int = 7980,
    max_p: int = 15460,
    obs_days: int = 184,
    obs_count: int = 166,
    obs_date_str: str = "2026년 12월 30일",
    obs_md_str: str = "12월 30일",
    availability: str = "https://schema.org/InStock",
    seller: str = "쿠팡",
    history_pairs=None,
) -> bytes:
    if history_pairs is None:
        base_dt = datetime(2026, 12, 30, 0, 0, tzinfo=KST)
        history_pairs = [
            [int((base_dt - timedelta(days=i)).timestamp() * 1000), price if i == 0 else avg_p]
            for i in range(14, -1, -1)
        ]
    prod_ld = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": title,
        "sku": pid,
        "image": ["https://thumbnail6.coupangcdn.com/thumbnails/remote/492x492ex/image/sample.png"],
        "offers": {
            "@type": "Offer",
            "price": str(price),
            "priceCurrency": "KRW",
            "url": f"https://geniealert.co.kr/goods/detail/{pid}?itemId={iid}&vendorItemId={vid}",
            "availability": availability,
            "seller": {"@type": "Organization", "name": seller},
        },
        "additionalProperty": [
            {"@type": "PropertyValue", "name": f"최근 {obs_days}일 최저가", "value": min_p},
            {"@type": "PropertyValue", "name": f"최근 {obs_days}일 최고가", "value": max_p},
            {"@type": "PropertyValue", "name": f"최근 {obs_days}일 평균가", "value": avg_p},
        ],
    }
    faq_ld = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": "지금 사도 괜찮은 가격인가요?",
                "acceptedAnswer": {"@type": "Answer", "text": f"{obs_date_str} 기준 {price:,}원이에요."},
            }
        ],
    }
    html = f"""
    <html><head>
      <script type="application/ld+json">{json.dumps(prod_ld, ensure_ascii=False)}</script>
      <script type="application/ld+json">{json.dumps(faq_ld, ensure_ascii=False)}</script>
    </head><body>
      <h1>{title}</h1>
      <div>쿠팡 판매가, {obs_md_str} 확인</div>
      <div>{obs_count}번 기록 기준</div>
      <script>var all = {json.dumps(history_pairs)};</script>
    </body></html>
    """
    return html.encode("utf-8")


def _make_dealbago_html(
    *,
    pid: str = "1354128902",
    iid: str = "19307838551",
    vid: str = "86422158173",
    title: str = "풀무원 장칼국수 2인분, 439g, 2개",
    price: int = 7980,
    shipping: str = "로켓배송",
    now: datetime = None,
    offers_obj=None,
    flight_vid: str = None,
    include_buy_link: bool = True,
) -> bytes:
    now_dt = now or datetime(2026, 12, 30, 23, 0, tzinfo=KST)
    hist_entries = ",".join(
        f'{{\\"observedAt\\":\\"{(now_dt - timedelta(days=d)).strftime("%Y-%m-%d")}T01:00:00Z\\",\\"price\\":{price if d == 0 else 12000}}}'
        for d in range(15, -1, -1)
    )
    if offers_obj is None:
        offers_obj = {
            "@type": "Offer",
            "price": price,
            "priceCurrency": "KRW",
            "availability": "https://schema.org/InStock",
            "url": f"https://dealbago.com/coupang/{pid}?opt={vid}",
        }
    prod_ld = {
        "@type": "Product",
        "name": title,
        "image": ["https://thumbnail6.coupangcdn.com/thumbnails/remote/492x492ex/image/sample.png"],
        "offers": offers_obj,
    }
    fv_json = ""
    if flight_vid is not None:
        fv_json = f'\\"productId\\":{pid},\\"vendorItemId\\":\\"{flight_vid}\\",'
    buy_a = (
        f'<a href="https://link.coupang.com/re/AFFSDP?pageKey={pid}&itemId={iid}&vendorItemId={vid}">쿠팡에서 구매하기</a>'
        if include_buy_link
        else ""
    )
    html = f"""
    <html><head>
      <script type="application/ld+json">{json.dumps(prod_ld, ensure_ascii=False)}</script>
      <script>self.__next_f.push([1,"{fv_json}\\"history\\":[{hist_entries}]"])</script>
    </head><body>
      <div><h1>{title}</h1><span>{shipping}</span></div>
      {buy_a}
    </body></html>
    """
    return html.encode("utf-8")


def _make_lowchart_html(
    *,
    pid: str = "1354128902",
    iid: str = "19307838551",
    vid: str = "86422158173",
    price: int = 7980,
    avg_str: str = "12,800원",
    min_str: str = "7,980원",
    max_str: str = "15,400원",
    shipping: str = "로켓배송",
    minutes_ago: int = 10,
    now: datetime = None,
    omit_record: bool = False,
    omit_modified: bool = False,
) -> bytes:
    now_dt = now or datetime(2026, 12, 30, 23, 0, tzinfo=KST)
    mod_dt = (now_dt - timedelta(minutes=minutes_ago)).isoformat()
    ld = {
        "@type": "Product",
        "sku": f"{pid}-{iid}",
        "name": "테스트 상품",
        "description": f"({now_dt.month}/{now_dt.day} 기준)",
        "image": ["https://thumbnail6.coupangcdn.com/image/sample.png"],
        "offers": {"priceCurrency": "KRW", "availability": "https://schema.org/InStock", "price": price},
        "aggregateRating": {"reviewCount": 400, "ratingValue": 4.7},
        "additionalProperty": [
            {"name": "관측 평균가", "value": avg_str},
            {"name": "관측 최저가", "value": min_str},
            {"name": "관측 최고가", "value": max_str},
            {"name": "배송", "value": shipping},
        ],
    }
    rec_script = ""
    if not omit_record:
        rec = {"product_id": pid, "item_id": iid, "vendor_item_id": vid, "price": price, "out_of_stock": False}
        if not omit_modified:
            rec["modified_at"] = mod_dt
        rec_script = f"<script>window.__LC_PRODUCT__ = {json.dumps(rec)};</script>"
    return (
        f'<html><body><div>3주 평균</div><script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>'
        f'<a data-lc-vendor-item-id="{vid}">쿠팡에서 보기</a>{rec_script}</body></html>'
    ).encode("utf-8")


def _make_search_ok(pid: str, iid: str, vid: str, price: int, *, is_rocket: bool = True, is_free: bool = True):
    def _search(keyword: str, limit: int = 10):
        return {
            "rCode": "0",
            "data": {
                "productData": [
                    {
                        "productId": int(pid),
                        "productName": "풀무원 장칼국수 2인분, 439g, 2개",
                        "productPrice": price,
                        "productUrl": f"https://link.coupang.com/re/AFFSDP?pageKey={pid}&itemId={iid}&vendorItemId={vid}",
                        "isRocket": is_rocket,
                        "isFreeShipping": is_free,
                    }
                ]
            },
        }
    return _search


class TestLowchartSpofAndGeniealertOracle(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 30, 23, 0, tzinfo=KST)
        self.pid = "1354128902"
        self.iid = "19307838551"
        self.vid = "86422158173"

    def test_skip_lowchart_uses_dealbago_without_calling_lowchart(self):
        called = []

        def fetch(url: str):
            called.append(url)
            if "lowchart.com" in url:
                raise AssertionError("lowchart must not be fetched when skip_lowchart=True")
            if "dealbago.com" in url:
                return _make_dealbago_html(now=self.now)
            raise _http_error(404)

        res = dd._chart_detail_with_fallback(
            self.pid, self.iid, self.vid, 7980, fetch, self.now,
            strict_automated=True, discovery_quote=True, skip_lowchart=True,
        )
        self.assertEqual(res.get("baseline_source"), "dealbago")
        self.assertTrue(res.get("coupang_url"))
        self.assertFalse(any("lowchart.com" in u for u in called))

    def test_lowchart_403_falls_back_to_geniealert_without_faking_shipping(self):
        def fetch(url: str):
            if "lowchart.com" in url:
                raise _http_error(403)
            if "dealbago.com" in url:
                raise _http_error(404)
            if "geniealert.co.kr/goods/detail/" in url:
                return _make_geniealert_html()
            raise AssertionError(f"unexpected URL {url}")

        res_no_api = dd._chart_detail_with_fallback(
            self.pid, self.iid, self.vid, 7980, fetch, self.now,
            strict_automated=True, discovery_quote=True,
        )
        self.assertEqual(res_no_api.get("skip_reason"), "unconfirmed_shipping")
        self.assertTrue(res_no_api.get("needs_shipping_verification"))
        self.assertEqual(res_no_api.get("baseline_source"), "geniealert")

        res_api = dd._chart_detail_with_fallback(
            self.pid, self.iid, self.vid, 7980, fetch, self.now,
            strict_automated=True, api_verified_price=True,
        )
        self.assertEqual(res_api.get("baseline_source"), "geniealert")
        self.assertEqual(res_api.get("extracted_shipping"), "")
        self.assertTrue(res_api.get("shipping_unconfirmed"))
        self.assertEqual(res_api.get("comparison_price"), 12839)
        self.assertEqual(res_api.get("comparison_label"), "184일 평균")
        self.assertGreaterEqual(len(res_api.get("price_history_points") or []), 10)

    def test_lowchart_unverified_and_unknown_time_preserve_security_guard_and_mismatch_blocked(self):
        # Per existing regression invariant (test_deal_algorithms.py:2835-2890), HTTP 200
        # malformed/missing-record Lowchart HTML must NOT fall back to Dealbago/Geniealert.
        def fetch_unverified(url: str):
            if "lowchart.com" in url:
                return _make_lowchart_html(now=self.now, omit_record=True)
            raise AssertionError(f"should not fall back for HTTP 200 unverified Lowchart HTML: {url}")

        res_u = dd._chart_detail_with_fallback(
            self.pid, self.iid, self.vid, 7980, fetch_unverified, self.now, discovery_quote=True,
        )
        self.assertEqual(res_u.get("skip_reason"), "unknown_quote_time")

        # HTTP 200 Cloudflare interstitial -> unverified_current_offer (no fallback)
        def fetch_interstitial(url: str):
            if "lowchart.com" in url:
                return b"<html><title>Attention Required</title><body>Cloudflare</body></html>"
            raise AssertionError(f"should not fall back on HTTP 200 interstitial: {url}")

        res_cf = dd._chart_detail_with_fallback(
            self.pid, self.iid, self.vid, 7980, fetch_interstitial, self.now, discovery_quote=True,
        )
        self.assertEqual(res_cf.get("skip_reason"), "unverified_current_offer")

        # Fresh contradicting price on Lowchart MUST NOT be overturned by Dealbago/Geniealert
        def fetch_contradict(url: str):
            if "lowchart.com" in url:
                return _make_lowchart_html(now=self.now, price=11900)
            raise AssertionError(f"should not fall back for fresh contradiction: {url}")

        res_c = dd._chart_detail_with_fallback(
            self.pid, self.iid, self.vid, 7980, fetch_contradict, self.now, discovery_quote=True,
        )
        self.assertEqual(res_c.get("skip_reason"), "confirmed_price_mismatch")

    def test_parse_candidate_rescues_geniealert_shipping_via_search_api(self):
        jirum_url = "https://jirum-alarm.com/products/999001"
        jirum_html = (
            '<script type="application/ld+json">{"@type":"Product","offers":{"priceCurrency":"KRW",'
            '"availability":"https://schema.org/InStock","price":7980,"seller":{"name":"쿠팡"}}}</script>'
            '<script type="application/ld+json">{"@type":"ItemPage","isBasedOn":"https://eomisae.co.kr/os/1",'
            '"datePublished":"2026-12-30T22:45:00+09:00"}</script>'
            f'<a href="https://link.coupang.com/re/AFFSDP?pageKey={self.pid}&itemId={self.iid}&vendorItemId={self.vid}">구매하러 가기</a>'
        ).encode("utf-8")

        def fetch(url: str):
            if url == jirum_url:
                return jirum_html
            if "lowchart.com" in url:
                raise AssertionError("lowchart should be skipped")
            if "dealbago.com" in url:
                raise _http_error(404)
            if "geniealert.co.kr/goods/detail/" in url:
                return _make_geniealert_html()
            raise AssertionError(url)

        res = dd.parse_candidate(
            jirum_url, fetch, lambda u: (u, ""), now=self.now,
            live_price_search=_make_search_ok(self.pid, self.iid, self.vid, 7980),
            skip_lowchart=True,
        )
        self.assertEqual(res.get("live_price_source"), "coupang_api")
        self.assertEqual(res.get("extracted_shipping"), "무료배송")
        self.assertEqual(res.get("baseline_source"), "geniealert")

    def test_geniealert_robots_and_validation_guards(self):
        for bad in ("/cron/run", "/api/items", "/appapi/v1", "/push/send", "/go/123", "/goods/go/123", "/price/food/extra"):
            self.assertFalse(dd._is_allowed_geniealert_path(bad), bad)
        for good in ("/", "/price", "/price/household", "/price/pc-parts", "/goods/detail/1354128902"):
            self.assertTrue(dd._is_allowed_geniealert_path(good), good)

        # Wrong vid rejected
        res_vid = dd._geniealert_detail(
            self.pid, self.iid, "999999999", 7980,
            lambda u: _make_geniealert_html(vid=self.vid), self.now, api_verified_price=True,
        )
        self.assertEqual(res_vid.get("skip_reason"), "no_baseline_yet")

        # Spike bait rejected under strict_automated
        res_spike = dd._geniealert_detail(
            self.pid, self.iid, self.vid, 7980,
            lambda u: _make_geniealert_html(min_p=7980, avg_p=25000, max_p=30000),
            self.now, strict_automated=True, api_verified_price=True,
        )
        self.assertEqual(res_spike.get("skip_reason"), "price_manipulation_spike")

        # Above observed low rejected under strict_automated
        res_high = dd._geniealert_detail(
            self.pid, self.iid, self.vid, 9500,
            lambda u: _make_geniealert_html(price=9500, min_p=7980, avg_p=12839, max_p=15460),
            self.now, strict_automated=True, api_verified_price=True,
        )
        self.assertEqual(res_high.get("skip_reason"), "above_observed_low")

        # Stale date rejected
        res_stale = dd._geniealert_detail(
            self.pid, self.iid, self.vid, 7980,
            lambda u: _make_geniealert_html(obs_date_str="2026년 12월 1일", obs_md_str="12월 1일"),
            self.now, strict_automated=True, api_verified_price=False,
        )
        self.assertEqual(res_stale.get("skip_reason"), "stale_quote")

    def test_lookup_market_price_reference_geniealert_fallback(self):
        def fetch(url: str):
            if "lowchart.com" in url:
                raise AssertionError("lowchart skipped")
            if "dealbago.com" in url:
                raise _http_error(404)
            if "geniealert.co.kr/goods/detail/" in url:
                return _make_geniealert_html()
            raise AssertionError(url)

        ref = dd.lookup_market_price_reference(
            self.pid, self.iid, self.vid, 7980, fetch, now=self.now, skip_lowchart=True,
        )
        self.assertEqual(ref.get("baseline_source"), "geniealert")
        self.assertEqual(ref.get("comparison_price"), 12839)


class TestDealbagoMissingOptFix(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 30, 23, 0, tzinfo=KST)
        self.pid = "9738764143"
        self.iid = "2001"
        self.vid = "3001"

    def test_single_offer_list_without_opt_passes(self):
        db_url = f"https://dealbago.com/coupang/{self.pid}"
        offers = [{
            "@type": "Offer",
            "price": 12000,
            "priceCurrency": "KRW",
            "availability": "https://schema.org/InStock",
            "url": f"https://dealbago.com/coupang/{self.pid}?opt={self.vid}",
        }]
        db_html = _make_dealbago_html(
            pid=self.pid, iid=self.iid, vid=self.vid, price=12000,
            now=self.now, offers_obj=offers, flight_vid=self.vid,
        )
        # Override history avg so price passes near-low check
        db_html = db_html.replace(b"12000", b"16000", 0)
        hist = ",".join(
            f'{{\\"observedAt\\":\\"{(self.now - timedelta(days=d)).strftime("%Y-%m-%d")}T01:00:00Z\\",\\"price\\":{12000 if d == 0 else 16000}}}'
            for d in range(15, -1, -1)
        )
        db_html = (
            f'<html><head><script type="application/ld+json">{json.dumps({"@type": "Product", "name": "테스트", "image": ["https://thumbnail6.coupangcdn.com/a.png"], "offers": offers})}</script>'
            f'<script>self.__next_f.push([1,"\\"productId\\":{self.pid},\\"vendorItemId\\":\\"{self.vid}\\",\\"history\\":[{hist}]"])</script></head>'
            f'<body><div><h1>테스트</h1><span>로켓배송</span></div>'
            f'<a href="https://link.coupang.com/re/AFFSDP?pageKey={self.pid}&itemId={self.iid}&vendorItemId={self.vid}">쿠팡에서 구매하기</a></body></html>'
        ).encode("utf-8")

        res = dd.parse_candidate(
            db_url, lambda u: db_html, lambda u: (u, ""), now=self.now, skip_lowchart=True,
        )
        self.assertEqual(res.get("baseline_source"), "dealbago")
        self.assertEqual(res.get("extracted_price"), 12000)

    def test_multi_distinct_vendor_offers_without_opt_still_rejected(self):
        db_url = f"https://dealbago.com/coupang/{self.pid}"
        offers = [
            {"@type": "Offer", "price": 12000, "priceCurrency": "KRW", "availability": "https://schema.org/InStock",
             "url": f"https://dealbago.com/coupang/{self.pid}?opt=3001"},
            {"@type": "Offer", "price": 14000, "priceCurrency": "KRW", "availability": "https://schema.org/InStock",
             "url": f"https://dealbago.com/coupang/{self.pid}?opt=3002"},
        ]
        db_html = _make_dealbago_html(
            pid=self.pid, iid=self.iid, vid=self.vid, price=12000, now=self.now, offers_obj=offers,
        )
        res = dd.parse_candidate(
            db_url, lambda u: db_html, lambda u: (u, ""), now=self.now, skip_lowchart=True,
        )
        self.assertEqual(res.get("skip_reason"), "unverified_option")

    def test_conflicting_flight_vid_without_opt_rejected(self):
        db_url = f"https://dealbago.com/coupang/{self.pid}"
        offers = [{
            "@type": "Offer", "price": 12000, "priceCurrency": "KRW", "availability": "https://schema.org/InStock",
            "url": f"https://dealbago.com/coupang/{self.pid}?opt=3001",
        }]
        db_html = _make_dealbago_html(
            pid=self.pid, iid=self.iid, vid="3001", price=12000,
            now=self.now, offers_obj=offers, flight_vid="9999",
        )
        res = dd.parse_candidate(
            db_url, lambda u: db_html, lambda u: (u, ""), now=self.now, skip_lowchart=True,
        )
        self.assertEqual(res.get("skip_reason"), "unverified_option")


class TestOhmygetV2AndAgeWindows(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 30, 23, 0, tzinfo=KST)

    def test_age_constants_widened(self):
        self.assertEqual(dd.OHMYGET_MAX_AGE_MINUTES, 360)
        self.assertEqual(dd.WHATDEAL_MAX_AGE_MINUTES, 270)

    def test_whatdeal_rss_accepts_4h_old_and_rejects_5h_old(self):
        def fmt(dt: datetime) -> str:
            return dt.strftime("%a, %d %b %Y %H:%M:%S +0900")

        rss = f"""<?xml version="1.0" encoding="UTF-8"?>
        <rss><channel>
          <item>
            <title>4시간 전 딜</title>
            <link>https://whatdeal.kr/share/ppomppu_1001</link>
            <description>10,400원 · 쿠팡 · 무료</description>
            <pubDate>{fmt(self.now - timedelta(hours=4))}</pubDate>
          </item>
          <item>
            <title>5시간 전 딜</title>
            <link>https://whatdeal.kr/share/ppomppu_1002</link>
            <description>10,400원 · 쿠팡 · 무료</description>
            <pubDate>{fmt(self.now - timedelta(hours=5))}</pubDate>
          </item>
        </channel></rss>""".encode("utf-8")
        rows = dd.list_whatdeal_candidates(lambda u: rss, now=self.now)
        self.assertEqual([r["id"] for r in rows], ["whatdeal_ppomppu_1001"])

    def test_ohmyget_v2_legacy_mass_and_community_cards(self):
        cp_url = "https://www.coupang.com/vp/products/9536213705?itemId=22524815698&vendorItemId=91575579364&lptag=AF999999"
        t_4h = (self.now - timedelta(hours=4)).astimezone(timezone.utc).isoformat()
        t_7h = (self.now - timedelta(hours=7)).astimezone(timezone.utc).isoformat()
        embedded = [
            {
                "id": "eomisae-218200261",
                "title": "믈레코비타 멸균우유 1L 12개",
                "mall_name": "쿠팡",
                "price_label": "12,600원",
                "go_url": f"/go/out?u={quote(cp_url, safe='')}&id=eomisae-218200261",
                "posted_at": t_4h,
            },
            {
                "id": "old-999",
                "title": "오래된 쿠팡 딜",
                "mall_name": "쿠팡",
                "price_label": "15,000원",
                "go_url": f"/go/out?u={quote(cp_url, safe='')}&id=old-999",
                "posted_at": t_7h,
            },
            {
                "id": "coupang-mass-188227098",
                "title": "코멧 아기물티슈 캡형",
                "mall_name": "쿠팡",
                "price_label": "10,890원",
                "go_url": "/go/coupang-mass-188227098",
                "posted_at": t_4h,
            },
            {
                "id": "fmkorea-10704230894",
                "title": "풀무원 모짜렐라 핫도그 80g 9개입",
                "mall_name": "쿠팡",
                "price_label": "9,980원",
                "go_url": "/go/out?u=https%3A%2F%2Fwww.fmkorea.com%2F10704230894&id=fmkorea-10704230894",
                "posted_at": t_4h,
            },
            {
                "id": "promo-1",
                "title": "멀티상품 기획전 쿠팡 우유",
                "mall_name": "쿠팡",
                "price_label": "12,600원",
                "go_url": f"/go/out?u={quote(cp_url, safe='')}&id=promo-1",
                "posted_at": t_4h,
            },
        ]
        html = (
            "<html><body>"
            f'<article data-deal-id="eomisae-218200261"><a href="/go/out?u={quote(cp_url, safe="")}&id=eomisae-218200261">믈레코비타 멸균우유 1L 12개</a><span>12,600원</span><span>4시간전</span></article>'
            '<article data-deal-id="coupang-mass-188227098"><a href="/go/coupang-mass-188227098">코멧 아기물티슈 캡형</a><span>10,890원</span><span>4시간전</span></article>'
            '<article data-deal-id="fmkorea-10704230894"><a href="/go/out?u=https%3A%2F%2Fwww.fmkorea.com%2F10704230894&id=fmkorea-10704230894">풀무원 모짜렐라 핫도그</a><a href="https://www.fmkorea.com/10704230894">원문 ↗</a><span>9,980원</span><span>4시간전</span></article>'
            f"<script>var d = {json.dumps(embedded, ensure_ascii=False)};</script>"
            "</body></html>"
        ).encode("utf-8")

        # Default: skips unresolved /go/coupang-mass-* and community links; strips lptag on direct Coupang URL
        rows_default = dd.list_ohmyget_candidates(lambda u: html, now=self.now)
        self.assertEqual([r["id"] for r in rows_default], ["ohmyget_eomisae-218200261"])
        self.assertNotIn("lptag", rows_default[0]["raw_coupang_url"])
        self.assertEqual(
            rows_default[0]["raw_coupang_url"],
            "https://www.coupang.com/vp/products/9536213705?itemId=22524815698&vendorItemId=91575579364",
        )

        # include_unresolved exposes mass/community safely without fetching /go/
        rows_all = dd.list_ohmyget_candidates(lambda u: html, now=self.now, include_unresolved=True)
        self.assertEqual(
            {r["id"] for r in rows_all},
            {"ohmyget_eomisae-218200261", "ohmyget_coupang-mass-188227098", "ohmyget_fmkorea-10704230894"},
        )

        # Resolvers convert mass + community links to canonical Coupang URLs; reject bad pid / non-Coupang
        rows_res = dd.list_ohmyget_candidates(
            lambda u: html,
            now=self.now,
            mass_resolver=lambda pid, title, price: f"https://www.coupang.com/vp/products/{pid}?itemId=11&vendorItemId=22&lptag=BAD",
            community_resolver=lambda u: "https://www.coupang.com/vp/products/777?itemId=88&vendorItemId=99&subid=bad",
        )
        by_id = {r["id"]: r for r in rows_res}
        self.assertEqual(
            by_id["ohmyget_coupang-mass-188227098"]["raw_coupang_url"],
            "https://www.coupang.com/vp/products/188227098?itemId=11&vendorItemId=22",
        )
        self.assertEqual(
            by_id["ohmyget_fmkorea-10704230894"]["raw_coupang_url"],
            "https://www.coupang.com/vp/products/777?itemId=88&vendorItemId=99",
        )

        # Non-Coupang affiliate URL rejected in parse_ohmyget_candidate
        bad_row = {"id": "ohmyget_x", "title": "bad", "listed_price": 10000, "raw_coupang_url": "https://click.linkprice.com/click.php?a=1"}
        self.assertEqual(
            dd.parse_ohmyget_candidate(bad_row, lambda u: b"", lambda u: (u, ""), now=self.now),
            {"skip_reason": "no_link"},
        )

        # Seen skips already-seen IDs
        rows_seen = dd.list_ohmyget_candidates(lambda u: html, now=self.now, seen={"ohmyget_eomisae-218200261"})
        self.assertEqual(rows_seen, [])


class TestGeniealertDiscoveryCollector(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 30, 23, 0, tzinfo=KST)

    def test_rotation_paths_are_allowed(self):
        paths = dd.select_geniealert_rotation_paths(self.now)
        self.assertEqual(len(paths), 3)
        for p in paths:
            self.assertTrue(dd._is_allowed_geniealert_path(p), p)

    def test_list_geniealert_candidates_parses_and_filters(self):
        cat_html = """
        <table>
          <tr>
            <th scope="row"><a href="/goods/detail/1354128902?itemId=19307838551&amp;vendorItemId=86422158173">풀무원 장칼국수 2개</a></th>
            <td><span class="num">7,980</span>원</td>
            <td><span class="num">7,980</span>원<small>12월 30일</small></td>
            <td class="down">38% 쌈</td>
          </tr>
          <tr>
            <th scope="row"><a href="/goods/detail/1111111?itemId=222222">옵션누락 상품</a></th>
            <td><span class="num">9,900</span>원</td>
            <td><span class="num">9,900</span>원<small>12월 30일</small></td>
            <td class="down">20% 쌈</td>
          </tr>
          <tr>
            <th scope="row"><a href="/goods/detail/3333333?itemId=444444&amp;vendorItemId=555555">오래된 상품</a></th>
            <td><span class="num">15,000</span>원</td>
            <td><span class="num">15,000</span>원<small>8월 6일</small></td>
            <td class="down">20% 쌈</td>
          </tr>
        </table>
        """.encode("utf-8")
        fetched = []

        def fetch(url: str):
            fetched.append(url)
            return cat_html

        rows = dd.list_geniealert_candidates(
            fetch, extra_paths=("/api/blocked", "/price/household", "/go/bad"), now=self.now,
        )
        self.assertEqual(fetched, ["https://geniealert.co.kr/price/household"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["product_id"], "1354128902")
        self.assertEqual(rows[0]["listed_price"], 7980)
        self.assertEqual(rows[0]["discount_hint"], 38)

    def test_parse_geniealert_candidate_dealbago_and_api_paths(self):
        row = {
            "id": "geniealert_1354128902_19307838551_86422158173_7980",
            "source": "geniealert",
            "title": "풀무원 장칼국수 2인분, 439g, 2개",
            "link": "https://geniealert.co.kr/goods/detail/1354128902?itemId=19307838551&vendorItemId=86422158173",
            "product_id": "1354128902",
            "item_id": "19307838551",
            "vendor_item_id": "86422158173",
            "listed_price": 7980,
        }

        # 1) Dealbago confirms fresh price + shipping -> 0 search API calls
        def fetch_with_db(url: str):
            if "geniealert.co.kr" in url:
                return _make_geniealert_html()
            if "dealbago.com" in url:
                return _make_dealbago_html(now=self.now)
            raise AssertionError(url)

        search_called = []
        res_db = dd.parse_geniealert_candidate(
            row, fetch_with_db,
            live_price_search=lambda k, limit=10: search_called.append(k) or {},
            now=self.now,
        )
        self.assertEqual(search_called, [])
        self.assertEqual(res_db.get("source"), "geniealert")
        self.assertEqual(res_db.get("extracted_shipping"), "와우회원 무료배송")

        # 2) Dealbago 404 & no API -> unconfirmed_shipping (NEVER fake shipping!)
        def fetch_no_db(url: str):
            if "geniealert.co.kr" in url:
                return _make_geniealert_html()
            if "dealbago.com" in url:
                raise _http_error(404)
            raise AssertionError(url)

        res_unconf = dd.parse_geniealert_candidate(row, fetch_no_db, now=self.now)
        self.assertEqual(res_unconf.get("skip_reason"), "unconfirmed_shipping")
        self.assertTrue(res_unconf.get("needs_shipping_verification"))

        # 3) pre_search_filter False -> 0 API calls
        res_filt = dd.parse_geniealert_candidate(
            row, fetch_no_db,
            pre_search_filter=lambda _: False,
            live_price_search=lambda k, limit=10: search_called.append(k) or {},
            now=self.now,
        )
        self.assertEqual(res_filt.get("skip_reason"), "low_discount")
        self.assertEqual(search_called, [])

        # 4) Dealbago 404 + search API verifies live price + shipping
        res_api = dd.parse_geniealert_candidate(
            row, fetch_no_db,
            pre_search_filter=lambda _: True,
            live_price_search=_make_search_ok("1354128902", "19307838551", "86422158173", 7980),
            now=self.now,
        )
        self.assertEqual(res_api.get("source"), "geniealert")
        self.assertEqual(res_api.get("live_price_source"), "coupang_api")
        self.assertEqual(res_api.get("extracted_shipping"), "무료배송")
        self.assertFalse(res_api.get("shipping_unconfirmed"))

        # 5) Listed price mismatch rejected
        row_bad = dict(row, listed_price=6900)
        res_bad = dd.parse_geniealert_candidate(row_bad, fetch_no_db, now=self.now)
        self.assertEqual(res_bad.get("skip_reason"), "unconfirmed_price")


class TestOracleFlagsLocalFallbackAndNewCollectors(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 30, 23, 0, tzinfo=KST)
        self.pid = "1354128902"
        self.iid = "19307838551"
        self.vid = "86422158173"

    def test_skip_geniealert_and_skip_dealbago_and_return_priority_fix(self):
        called = []

        def fetch(url: str):
            called.append(url)
            if "lowchart.com" in url:
                raise AssertionError("lowchart skipped")
            if "dealbago.com" in url:
                raise AssertionError("dealbago skipped")
            if "geniealert.co.kr" in url:
                raise AssertionError("geniealert skipped")
            raise AssertionError(url)

        res_all_skip = dd._chart_detail_with_fallback(
            self.pid, self.iid, self.vid, 7980, fetch, self.now,
            skip_lowchart=True, skip_dealbago=True, skip_geniealert=True,
        )
        self.assertEqual(res_all_skip.get("skip_reason"), "lowchart_blocked")
        self.assertEqual(called, [])

        # 버그 수정 검증: skip_lowchart=True + dealbago unavailable + geniealert stale_quote -> stale_quote 반환
        def fetch_stale_ga(url: str):
            if "dealbago.com" in url:
                raise _http_error(503)
            if "geniealert.co.kr" in url:
                return _make_geniealert_html(obs_date_str="2026년 12월 1일", obs_md_str="12월 1일")
            raise AssertionError(url)

        res_prio = dd._chart_detail_with_fallback(
            self.pid, self.iid, self.vid, 7980, fetch_stale_ga, self.now,
            strict_automated=True, skip_lowchart=True,
        )
        self.assertEqual(res_prio.get("skip_reason"), "stale_quote")

        # discovery_quote=True: no_baseline_yet / unconfirmed_price 시 2차 오라클 정상 시세면 복구, 실패 시 원 사유 유지
        def fetch_lc_unconf_db_ok(url: str):
            if "lowchart.com" in url:
                return _make_lowchart_html(now=self.now, omit_record=False, price=11900, avg_str="12,800원")
            if "dealbago.com" in url:
                return _make_dealbago_html(now=self.now)
            raise _http_error(404)

        from unittest.mock import patch
        with patch.object(dd, "_chart_detail", return_value={"skip_reason": "unconfirmed_price", "price_check": {"other_reasons": []}}):
            res_rescued = dd._chart_detail_with_fallback(
                self.pid, self.iid, self.vid, 7980, fetch_lc_unconf_db_ok, self.now, discovery_quote=True,
            )
            self.assertEqual(res_rescued.get("baseline_source"), "dealbago")
            self.assertTrue(res_rescued.get("coupang_url"))

        with patch.object(dd, "_chart_detail", return_value={"skip_reason": "unconfirmed_price", "price_check": {"other_reasons": []}}):
            res_kept = dd._chart_detail_with_fallback(
                self.pid, self.iid, self.vid, 7980, lambda _u: (_ for _ in ()).throw(_http_error(404)),
                self.now, discovery_quote=True,
            )
            self.assertEqual(res_kept.get("skip_reason"), "unconfirmed_price")

        with patch.object(dd, "_chart_detail", return_value={"skip_reason": "no_baseline_yet"}):
            res_nb_rescued = dd._chart_detail_with_fallback(
                self.pid, self.iid, self.vid, 7980, fetch_lc_unconf_db_ok, self.now, discovery_quote=True,
            )
            self.assertEqual(res_nb_rescued.get("baseline_source"), "dealbago")

    def test_tier4_local_baseline_lookup_strictly_preserves_unconfirmed_shipping(self):
        import inspect

        local_calls = []

        def local_cb(pid, iid, vid, price, now):
            local_calls.append((pid, iid, vid, price))
            return {
                "comparison_price": 14000,
                "comparison_label": "로컬 10일 중앙값",
                "extracted_title": "풀무원 장칼국수 2인분",
                "extracted_shipping": "무료배송",  # 콜백이 임의로 넣어도 API 미확인 시 제거돼야 함
            }

        # 모든 호출자 시그니처에 skip_geniealert, skip_dealbago, local_baseline_lookup 지원 확인
        for fn in (
            dd._chart_detail_with_fallback,
            dd.parse_candidate,
            dd.lookup_chart_baseline,
            dd.lookup_api_verified_chart_baseline,
            dd.lookup_market_price_reference,
            dd.parse_dealspot_candidate,
            dd.parse_dealbago_community_candidate,
            dd.parse_whatdeal_candidate,
            dd.parse_ohmyget_candidate,
            dd.parse_hotdealmoeum_candidate,
        ):
            sig = inspect.signature(fn)
            for p_name in ("skip_lowchart", "skip_geniealert", "skip_dealbago", "local_baseline_lookup"):
                self.assertIn(p_name, sig.parameters, f"{fn.__name__} missing {p_name}")

        # 외부 오라클 성공 시 local_baseline_lookup 미호출
        res_ext = dd._chart_detail_with_fallback(
            self.pid, self.iid, self.vid, 7980,
            lambda u: _make_dealbago_html(now=self.now), self.now,
            skip_lowchart=True, local_baseline_lookup=local_cb,
        )
        self.assertEqual(res_ext.get("baseline_source"), "dealbago")
        self.assertEqual(local_calls, [])

        # 외부 오라클 전부 실패/차단 + api_verified_price=False -> unconfirmed_shipping 강제
        res_local_no_api = dd._chart_detail_with_fallback(
            self.pid, self.iid, self.vid, 7980,
            lambda u: (_ for _ in ()).throw(_http_error(404)), self.now,
            skip_lowchart=True, skip_dealbago=True, skip_geniealert=True,
            api_verified_price=False, local_baseline_lookup=local_cb,
        )
        self.assertEqual(len(local_calls), 1)
        self.assertEqual(res_local_no_api.get("skip_reason"), "unconfirmed_shipping")
        self.assertTrue(res_local_no_api.get("needs_shipping_verification"))
        self.assertTrue(res_local_no_api.get("shipping_unconfirmed"))
        self.assertEqual(res_local_no_api.get("extracted_shipping"), "")

        # api_verified_price=True 이어도 API 배송 미검증 시 shipping_unconfirmed=True 유지
        res_local_api = dd._chart_detail_with_fallback(
            self.pid, self.iid, self.vid, 7980,
            lambda u: (_ for _ in ()).throw(_http_error(404)), self.now,
            skip_lowchart=True, skip_dealbago=True, skip_geniealert=True,
            api_verified_price=True, local_baseline_lookup=local_cb,
        )
        self.assertEqual(res_local_api.get("baseline_source"), "local_db")
        self.assertTrue(res_local_api.get("shipping_unconfirmed"))
        self.assertEqual(res_local_api.get("extracted_shipping"), "")
        self.assertTrue(res_local_api.get("coupang_url"))

        # lookup_market_price_reference 및 기타 호출자 옵션 전달 확인
        ref = dd.lookup_market_price_reference(
            self.pid, self.iid, self.vid, 7980,
            lambda u: (_ for _ in ()).throw(AssertionError(f"should not fetch {u}")),
            now=self.now, skip_lowchart=True, skip_dealbago=True, skip_geniealert=True,
            local_baseline_lookup=local_cb,
        )
        self.assertEqual(ref.get("baseline_source"), "local_db")
        self.assertTrue(ref.get("shipping_unconfirmed"))
        self.assertEqual(ref.get("extracted_shipping"), "")

    def test_list_ohmyget_rss_candidates_robots_safe(self):
        def fmt(dt: datetime) -> str:
            return dt.strftime("%a, %d %b %Y %H:%M:%S +0900")

        rss = f"""<?xml version="1.0" encoding="UTF-8"?>
        <rss><channel>
          <item>
            <title>코멧 아기물티슈 캡형</title>
            <link>https://ohmyget.com/mall/coupang#coupang-mass-188227098</link>
            <description>특가가 10,890원</description>
            <pubDate>{fmt(self.now - timedelta(minutes=30))}</pubDate>
          </item>
          <item>
            <title>중복 PID</title>
            <link>https://ohmyget.com/mall/coupang#coupang-mass-188227098</link>
            <description>특가가 10,890원</description>
            <pubDate>{fmt(self.now - timedelta(minutes=40))}</pubDate>
          </item>
          <item>
            <title>토스 딜은 스킵</title>
            <link>https://ohmyget.com/mall/toss#toss-deal-991</link>
            <description>특가가 9,900원</description>
            <pubDate>{fmt(self.now - timedelta(minutes=20))}</pubDate>
          </item>
          <item>
            <title>오래된 쿠팡 딜</title>
            <link>https://ohmyget.com/mall/coupang#coupang-mass-222222222</link>
            <description>특가가 15,000원</description>
            <pubDate>{fmt(self.now - timedelta(hours=10))}</pubDate>
          </item>
          <item>
            <title>go 링크 금지 변환</title>
            <link>https://ohmyget.com/go/coupang-mass-333333333#coupang-mass-333333333</link>
            <description>특가가 12,000원</description>
            <pubDate>{fmt(self.now - timedelta(minutes=10))}</pubDate>
          </item>
        </channel></rss>""".encode("utf-8")

        fetched = []

        def fetch(u: str):
            fetched.append(u)
            return rss

        rows = dd.list_ohmyget_rss_candidates(fetch, max_items=10, now=self.now)
        self.assertEqual(fetched, [dd.OHMYGET_RSS_URL])
        self.assertEqual([r["product_id"] for r in rows], ["188227098", "333333333"])
        self.assertEqual(rows[0]["listed_price"], 10890)
        self.assertNotIn("/go/", rows[1]["link"])
        self.assertEqual(rows[1]["link"], "https://ohmyget.com/deal/coupang-mass-333333333")

    def test_hotdealmoeum_collector_and_parser_robots_and_no_fake_shipping(self):
        for bad in ("/api/deals", "/settings", "/bookmarks", "/alerts", "/go/123"):
            self.assertFalse(dd._is_allowed_hotdealmoeum_path(bad), bad)
        for good in ("/", "/seller/coupang", "/deal/259955", "/rss.xml"):
            self.assertTrue(dd._is_allowed_hotdealmoeum_path(good), good)

        list_html = """
        <html><body>
          <a href="/deal/259955">풀무원 장칼국수 2개 · 7,980원 · 쿠팡 · 시티 · 2026-12-30 22:30</a>
          <a href="/deal/259956">오래된 상품 · 9,900원 · 쿠팡 · 시티 · 2026-12-29 10:00</a>
          <a href="/deal/259957">품절 상품 · 9,900원 · 쿠팡 · 시티 · 2026-12-30 22:45</a>
          <a href="/api/should_skip">api 링크 · 9,900원 · 2026-12-30 22:45</a>
        </body></html>
        """.encode("utf-8")
        rows = dd.list_hotdealmoeum_candidates(lambda _u: list_html, max_items=10, now=self.now)
        self.assertEqual([r["id"] for r in rows], ["hotdealmoeum_259955"])
        self.assertEqual(rows[0]["listed_price"], 7980)

        # RSS 폴백 검증
        def fmt(dt: datetime) -> str:
            return dt.strftime("%a, %d %b %Y %H:%M:%S +0900")

        rss_fb = f"""<?xml version="1.0" encoding="UTF-8"?>
        <rss><channel>
          <item>
            <title>오뚜기 밥 24개</title>
            <link>https://hotdealmoeum.com/deal/259999</link>
            <description>19,900원 · 쿠팡 · 시티</description>
            <pubDate>{fmt(self.now - timedelta(minutes=25))}</pubDate>
          </item>
          <item>
            <title>네이버 상품</title>
            <link>https://hotdealmoeum.com/deal/259998</link>
            <description>19,900원 · 네이버 · 뽐뿌</description>
            <pubDate>{fmt(self.now - timedelta(minutes=25))}</pubDate>
          </item>
        </channel></rss>""".encode("utf-8")
        rss_rows = dd.list_hotdealmoeum_candidates(
            lambda u: rss_fb if u.endswith("/rss.xml") else (_ for _ in ()).throw(_http_error(503)),
            max_items=10, now=self.now,
        )
        self.assertEqual([r["id"] for r in rss_rows], ["hotdealmoeum_259999"])

        detail_html = """
        <html><head><title>풀무원 장칼국수</title></head><body>
          <a href="https://hotdealmoeum.com/seller/coupang">목록</a>
          <a href="https://t.me/HOTpang911">텔레그램</a>
          <a href="https://dongnemart.com/deal/1">동네마트</a>
          <a href="https://city.kr/ln/43735838">원문 보기</a>
        </body></html>
        """.encode("utf-8")
        city_html = (
            f'<html><body><a href="https://www.coupang.com/vp/products/{self.pid}?itemId={self.iid}&vendorItemId={self.vid}&lptag=AF12345">쿠팡</a></body></html>'
        ).encode("utf-8")

        def fetch_no_ship(url: str):
            if url == "https://hotdealmoeum.com/deal/259955":
                return detail_html
            if url == "https://city.kr/ln/43735838":
                return city_html
            if "geniealert.co.kr" in url:
                return _make_geniealert_html()
            if "dealbago.com" in url:
                raise _http_error(404)
            raise AssertionError(url)

        # 배송 확인 없이 무료배송 가짜 표기 금지
        res_unconf = dd.parse_hotdealmoeum_candidate(
            rows[0], fetch_no_ship, lambda u: (u.split("&lptag=")[0], self.pid),
            now=self.now, skip_lowchart=True,
        )
        self.assertEqual(res_unconf.get("skip_reason"), "unconfirmed_shipping")
        self.assertTrue(res_unconf.get("needs_shipping_verification"))

        # Search API로 실시간 가격 + 배송 검증 통과 & lptag 제거된 순수 쿠팡 URL
        res_ok = dd.parse_hotdealmoeum_candidate(
            rows[0], fetch_no_ship, lambda u: (u.split("&lptag=")[0], self.pid),
            live_price_search=_make_search_ok(self.pid, self.iid, self.vid, 7980),
            now=self.now, skip_lowchart=True,
        )
        self.assertEqual(res_ok.get("source"), "hotdealmoeum")
        self.assertEqual(res_ok.get("origin_url"), "https://city.kr/ln/43735838")
        self.assertNotIn("lptag", res_ok.get("coupang_url") or "")
        self.assertEqual(res_ok.get("extracted_shipping"), "무료배송")
        self.assertFalse(res_ok.get("shipping_unconfirmed"))
        self.assertEqual(res_ok.get("live_price_source"), "coupang_api")

    def test_hotdealmoeum_skips_kr_only_origins_on_cloud_only(self):
        row_city = {"id": "hotdealmoeum_284257", "link": "https://hotdealmoeum.com/deal/284257", "listed_price": 4980}
        row_ruli = {"id": "hotdealmoeum_284999", "link": "https://hotdealmoeum.com/deal/284999", "listed_price": 7980}
        detail_city = (
            '<html><head><title>카레</title></head><body>'
            '<a href="https://www.city.kr/ln/43741841">원문</a></body></html>'
        ).encode("utf-8")
        detail_ruli = (
            '<html><head><title>루리웹 딜</title></head><body>'
            '<a href="https://bbs.ruliweb.com/market/board/1020/read/1">원문</a></body></html>'
        ).encode("utf-8")
        called = []

        def fake_fetch(url: str):
            called.append(url)
            if url == "https://hotdealmoeum.com/deal/284257":
                return detail_city
            if url == "https://hotdealmoeum.com/deal/284999":
                return detail_ruli
            if "city.kr" in url or "ruliweb.com" in url:
                return b"<html><body>no coupang link</body></html>"
            raise AssertionError(url)

        # 1) Cloud mode skips city.kr without calling fetch on it
        called.clear()
        res_cloud_city = dd.parse_hotdealmoeum_candidate(
            row_city, fake_fetch, lambda u: (u, ""),
            now=self.now, skip_origin_hosts=dd.HOTDEALMOEUM_KR_ONLY_ORIGIN_HOSTS,
        )
        self.assertEqual(res_cloud_city, {"skip_reason": "kr_only_origin"})
        self.assertEqual(called, ["https://hotdealmoeum.com/deal/284257"])

        # 2) KR PC mode (skip_origin_hosts=None) still fetches city.kr
        called.clear()
        res_kr_city = dd.parse_hotdealmoeum_candidate(
            row_city, fake_fetch, lambda u: (u, ""),
            now=self.now, skip_origin_hosts=None,
        )
        self.assertEqual(res_kr_city, {"skip_reason": "no_link"})
        self.assertIn("https://www.city.kr/ln/43741841", called)

        # 3) Cloud mode still fetches cloud-accessible origins like ruliweb
        called.clear()
        res_cloud_ruli = dd.parse_hotdealmoeum_candidate(
            row_ruli, fake_fetch, lambda u: (u, ""),
            now=self.now, skip_origin_hosts=dd.HOTDEALMOEUM_KR_ONLY_ORIGIN_HOSTS,
        )
        self.assertEqual(res_cloud_ruli, {"skip_reason": "no_link"})
        self.assertIn("https://bbs.ruliweb.com/market/board/1020/read/1", called)


if __name__ == "__main__":
    unittest.main()
