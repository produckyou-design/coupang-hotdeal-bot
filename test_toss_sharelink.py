import io
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from PIL import Image

import push_deals
import toss_sharelink

KST = timezone(timedelta(hours=9))


class _FakeResponse:
    def __init__(self, status_code=200, json_data=None, content=b""):
        self.status_code = status_code
        self._json = json_data or {}
        self.content = content

    def json(self):
        return self._json


class _FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def post(self, url, data=None, json=None, headers=None, timeout=10):
        self.calls.append(("POST", url, data, json, headers))
        return self.handler("POST", url, data, json, headers)

    def get(self, url, headers=None, timeout=10):
        self.calls.append(("GET", url, None, None, headers))
        return self.handler("GET", url, None, None, headers)


class TossSharelinkTests(unittest.TestCase):
    def setUp(self):
        toss_sharelink.reset_run_state()
        toss_sharelink._MEM_ACCESS_TOKEN = ""
        toss_sharelink._MEM_TOKEN_EXPIRES_AT = 0.0
        for fn_name, ret in (
            ("fetch_failover_state", {}),
            ("fetch_toss_sales_state", {}),
            ("save_toss_sales_state", True),
            ("save_toss_perf_summary", True),
        ):
            p_m = mock.patch.object(push_deals, fn_name, return_value=ret)
            p_m.start()
            self.addCleanup(p_m.stop)

    def test_default_flag_off_and_url_helpers(self):
        self.assertFalse(push_deals.ENABLE_TOSS_DEALS)
        self.assertEqual(toss_sharelink.extract_toss_taca_id("https://toss.shopping/t/154662551?k=abc"), 154662551)
        self.assertEqual(toss_sharelink.extract_toss_taca_id("https://shopping.toss.im/products/98765"), 98765)
        self.assertIsNone(toss_sharelink.extract_toss_taca_id("https://link.coupang.com/a/abc"))
        self.assertIsNone(toss_sharelink.extract_toss_taca_id("https://toss.shopping/t/0"))
        self.assertTrue(toss_sharelink.is_official_toss_sharelink("https://toss.shopping/_m/lk6iFZf9"))
        self.assertTrue(toss_sharelink.is_official_toss_sharelink("https://toss.im/_m/abcDE"))
        self.assertTrue(
            toss_sharelink.is_official_toss_sharelink("https://toss.shopping/t/12345?k=aa&referrer=affiliate")
        )
        self.assertFalse(toss_sharelink.is_official_toss_sharelink("https://toss.shopping/t/12345"))
        self.assertFalse(toss_sharelink.is_official_toss_sharelink("https://hotpang-click.workers.dev/r/abc"))

    def test_token_cache_writes_only_cache_file_and_link_api_never_hits_products(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, "toss_token_cache.json")
            sess = _FakeSession(
                lambda method, url, data, body, headers: (
                    _FakeResponse(200, {"access_token": "tok_test_1", "expires_in": 3600})
                    if url == toss_sharelink.TOSS_TOKEN_URL
                    else _FakeResponse(
                        200,
                        {
                            "resultType": "SUCCESS",
                            "success": {
                                "tacaItemId": 777,
                                "shortUrl": "https://toss.shopping/_m/MockAb12",
                                "originUrl": "https://toss.shopping/t/12345?k=xyz&referrer=affiliate",
                            },
                        },
                    )
                )
            )
            env = {
                "TOSS_SHARELINK_ACCESS_KEY": "ak",
                "TOSS_SHARELINK_SECRET_KEY": "sk",
                "TOSS_SHARELINK_PUBLISHER_ID": "pub-uuid",
                "TOSS_SHARELINK_ACCESS_TOKEN": "",
                "TOSS_SHARELINK_TOKEN_EXPIRES_AT": "0",
            }
            with mock.patch.dict(os.environ, env, clear=False):
                res = toss_sharelink.create_product_sharelink(12345, session=sess, cache_path=cache_path)
                self.assertIsNotNone(res)
                self.assertEqual(res["short_url"], "https://toss.shopping/_m/MockAb12")
                self.assertTrue(os.path.exists(cache_path))
                with open(cache_path, "r", encoding="utf-8") as fh:
                    saved = json.load(fh)
                self.assertEqual(saved["access_token"], "tok_test_1")

                # 캐시 재사용 확인 (토큰 endpoint 추가 호출 없어야 함)
                res2 = toss_sharelink.create_product_sharelink(67890, session=sess, cache_path=cache_path)
                self.assertIsNotNone(res2)
                token_calls = [c for c in sess.calls if c[1] == toss_sharelink.TOSS_TOKEN_URL]
                self.assertEqual(len(token_calls), 1)
                self.assertFalse(any("/openapi/products/" in c[1] for c in sess.calls))

    def test_access_denied_fails_fast_for_rest_of_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, "tok.json")
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump({"access_token": "tok_ok", "expires_at": 9999999999}, fh)
            sess = _FakeSession(
                lambda *args: _FakeResponse(
                    200, {"resultType": "FAIL", "errorCode": "SHARELINK_OPENAPI_ACCESS_DENIED"}
                )
            )
            with mock.patch.dict(os.environ, {"TOSS_SHARELINK_PUBLISHER_ID": "pub-uuid"}, clear=False):
                self.assertIsNone(toss_sharelink.create_product_sharelink(111, session=sess, cache_path=cache_path))
                self.assertIsNone(toss_sharelink.create_product_sharelink(222, session=sess, cache_path=cache_path))
            self.assertEqual(len(sess.calls), 1)

    def test_jirum_candidate_and_detail_parsing_filters(self):
        home_html = """
        <a href="/products/1001">선착순특가 지그비 치약 117g 4개 토스쇼핑 하루만 9,900원 5,307명이 봤어요</a>
        <a href="/products/1002">9 초대박딜 47%↓ 떡국떡 1kg 3개 토스-타겟쿠폰 · 맘이베베 · 10분 전 4,990원</a>
        <a href="/products/1003">토스 쿠팡이츠 2만원 랜덤 쿠폰 0원</a>
        <a href="/products/1004">품절된 토스 우유 900ml 토스쇼핑 하루만 4,000원</a>
        """
        detail_ok = """
        <html><head>
        <meta property="og:image" content="https://cdn.jirum-alarm.com/community/toss/1001.webp" />
        <script type="application/ld+json">{
          "@type":"Product",
          "name":"지그비 고불소 치약 117g 4개입",
          "image":["https://cdn.jirum-alarm.com/community/toss/1001.webp"],
          "offers":{"price":"9900","availability":"https://schema.org/InStock"},
          "aggregateRating":{"ratingValue":"4.7","reviewCount":"110"},
          "additionalProperty":[{"name":"배송","value":"무료배송"}]
        }</script>
        </head><body>
        <h1>지그비 고불소 치약 117g 4개입</h1>
        <div>오늘 밤 12시 종료 · 0:00:00 남음</div>
        <div>방금 전 확인</div>
        <a href="https://toss.shopping/t/154662551?k=aaa&referrer=affiliate">구매하러 가기</a>
        </body></html>
        """
        pages = {
            "https://jirum-alarm.com/curation/toss": "",
            "https://jirum-alarm.com/": home_html,
            "https://jirum-alarm.com/trending/hot": "",
            "https://jirum-alarm.com/products/1001": detail_ok,
        }
        cands = toss_sharelink.collect_jirum_toss_candidates(lambda u: pages.get(u, ""))
        self.assertEqual([c["id"] for c in cands], ["jirum_toss_1001"])

        deal = toss_sharelink.parse_jirum_toss_detail(cands[0], lambda u: pages.get(u, ""))
        self.assertIsNotNone(deal)
        self.assertEqual(deal["taca_id"], 154662551)
        self.assertEqual(deal["sale_price"], 9900)
        self.assertEqual(deal["shipping_label"], "무료배송")
        self.assertTrue(deal["ends_today"])
        self.assertEqual(deal["review_count"], 110)

        # 이미지 사용 금지 표기 시 제외
        detail_ban = detail_ok.replace("방금 전 확인", "이미지 사용 금지 안내")
        self.assertIsNone(toss_sharelink.parse_jirum_toss_detail(cands[0], lambda u: detail_ban))

    def test_market_basis_and_caption_compliance(self):
        base_deal = {
            "deal_id": "toss_154662551",
            "taca_id": 154662551,
            "mall": "toss",
            "origin": "토스쇼핑 하루만",
            "clean_title": "지그비 고불소 치약 117g 4개입",
            "short_title": "지그비 치약 117g 4개입",
            "sale_price": 9900,
            "shipping_fee": 0,
            "total_price": 9900,
            "shipping_label": "무료배송",
            "unit_info": "개당 2,475원",
            "review_score": 4.7,
            "review_count": 110,
            "ends_today": True,
            "deeplink": "https://toss.shopping/_m/lk6iFZf9",
        }
        now = datetime(2026, 12, 27, 1, 30, tzinfo=KST)

        # 1) 과장 할인 차단
        fake_res = toss_sharelink.enrich_toss_market_basis(
            base_deal,
            enuri_query=lambda t, p: {"is_fake_discount": True},
            naver_query=lambda t, p: {},
        )
        self.assertEqual(fake_res.get("market_rejected"), "market_overpriced")
        self.assertFalse(toss_sharelink.is_toss_deal_eligible(fake_res)[0])

        # 2) 외부 시세 미일치 → 할인율 0%, 캡션에 % 미표기
        no_base = toss_sharelink.enrich_toss_market_basis(
            base_deal,
            enuri_query=lambda t, p: {"matched_count": 1, "enuri_median_price": 15000},
            naver_query=lambda t, p: {},
        )
        self.assertEqual(no_base["discount_rate"], 0)
        cap_plain, kb_plain = toss_sharelink.format_toss_caption_and_buttons(no_base, now_dt=now)
        lines_plain = cap_plain.splitlines()
        self.assertEqual(lines_plain[1], toss_sharelink.TOSS_TOP_DISCLOSURE_HTML)
        self.assertNotIn("%", cap_plain)
        for banned in ("쿠팡", "와우", "로켓", "workers.dev", "역대가", "30일 최저가"):
            self.assertNotIn(banned, cap_plain)
        self.assertEqual(kb_plain[0][0]["url"], "https://toss.shopping/_m/lk6iFZf9")

        # 3) 외부 시세 일치 시에도 내부 검증 플래그만 켜고 외부 %·시중가 필드는 절대 채우지 않음
        verified = toss_sharelink.enrich_toss_market_basis(
            base_deal,
            enuri_query=lambda t, p: {"matched_count": 3, "enuri_median_price": 16000, "enuri_min_price": 15000},
            naver_query=lambda t, p: {},
        )
        self.assertTrue(verified["market_verified_cheaper"])
        self.assertEqual(verified["comparison_label"], "")
        self.assertEqual(verified["discount_rate"], 0)
        self.assertEqual(verified["orig_price"], 0)
        # 호출자가 억지로 discount_rate·시중가를 넘겨도 캡션에 절대 %나 시중가가 나오지 않아야 함
        forced = dict(verified, discount_rate=48, orig_price=53910, comparison_label="시중가")
        cap_disc, _ = toss_sharelink.format_toss_caption_and_buttons(forced, now_dt=now)
        self.assertNotIn("%", cap_disc)
        self.assertNotIn("시중가", cap_disc)
        self.assertIn("특가 마감: 오늘(12/27) 밤 12시까지 유효", cap_disc)
        for banned in ("쿠팡", "와우", "로켓", "workers.dev", "역대가", "30일 최저가"):
            self.assertNotIn(banned, cap_disc)

    def test_unedited_thumbnail_preserves_dimensions_and_raw_jpeg(self):
        buf = io.BytesIO()
        Image.new("RGB", (320, 240), (20, 120, 240)).save(buf, format="JPEG")
        raw_jpg = buf.getvalue()
        sess = _FakeSession(lambda *args: _FakeResponse(200, content=raw_jpg))
        res = toss_sharelink.download_unedited_thumbnail("https://cdn.jirum-alarm.com/community/toss/x.jpg", session=sess)
        self.assertIsNotNone(res)
        self.assertEqual(res[0], raw_jpg)
        self.assertEqual(res[2], "image/jpeg")

        wbuf = io.BytesIO()
        Image.new("RGB", (320, 240), (200, 100, 50)).save(wbuf, format="WEBP")
        raw_webp = wbuf.getvalue()
        wsess = _FakeSession(lambda *args: _FakeResponse(200, content=raw_webp))
        wres = toss_sharelink.download_unedited_thumbnail("https://cdn.jirum-alarm.com/community/toss/x.webp", session=wsess)
        self.assertIsNotNone(wres)
        self.assertEqual(wres[2], "image/png")
        with Image.open(io.BytesIO(wres[0])) as converted:
            self.assertEqual(converted.size, (320, 240))

    def test_toss_keyword_dm_uses_toss_disclosure(self):
        sent = []

        def fake_send(**kwargs):
            sent.append(kwargs)
            return True, 0, ""

        alerts = [{
            "id": 1,
            "chat_id": "555001",
            "keyword": "치약",
            "keyword_norm": "치약",
            "quiet_night": False,
        }]
        toss_item = {
            "deal_id": "toss_154662551",
            "product_id": "154662551",
            "mall": "toss",
            "clean_title": "지그비 고불소 치약 117g 4개입",
            "sale_price": 9900,
            "orig_price": 0,
            "discount_rate": 0,
            "shipping_label": "무료배송",
            "img_url": "https://cdn.jirum-alarm.com/community/toss/1001.webp",
            "deeplink": "https://toss.shopping/_m/lk6iFZf9",
        }
        with mock.patch.object(push_deals, "send_telegram", side_effect=fake_send), mock.patch.object(
            push_deals, "record_alert_hits"
        ):
            cnt = push_deals.notify_keyword_subscribers(toss_item, alerts=alerts, notified_deal_ids=set())
        self.assertEqual(cnt, 1)
        self.assertIn(toss_sharelink.TOSS_OFFICIAL_DISCLOSURE, sent[0]["text"])
        self.assertNotIn("쿠팡 파트너스", sent[0]["text"])
        self.assertNotIn("alert:watch:", json.dumps(sent[0]["inline_keyboard"]))
        self.assertIsNone(sent[0]["photo_url"])
        self.assertEqual(
            sent[0]["link_preview_options"],
            {
                "is_disabled": False,
                "url": "https://toss.shopping/_m/lk6iFZf9",
                "prefer_small_media": True,
                "show_above_text": False,
            },
        )

    def test_resolve_shortlink_official_meta_and_option_b(self):
        class _RedirectResp:
            def __init__(self, status_code, headers=None, url="", text=""):
                self.status_code = status_code
                self.headers = headers or {}
                self.url = url
                self.text = text

        class _RedirectSess:
            def get(self, url, headers=None, timeout=8, allow_redirects=False):
                if url == "https://toss.shopping/_m/short1":
                    return _RedirectResp(302, {"Location": "https://toss.shopping/t/2385516257?k=abc"})
                if url == "https://toss.shopping/_m/bad":
                    return _RedirectResp(302, {"Location": "https://evil.example/t/999"})
                if url == "https://toss.shopping/t/2385516257":
                    return _RedirectResp(
                        200,
                        text=(
                            '<meta property="og:title" content="꿀돼지 삼겹살, 1kg, 3팩 | 토스쇼핑">'
                            '<meta property="og:description" content="리뷰 3,485개 · 평점 4.4점. 내일 도착 예정">'
                            '<meta property="og:image" content="https://shopping.toss.im/live/a.jpeg">'
                        ),
                    )
                return _RedirectResp(404)

        sess = _RedirectSess()
        self.assertEqual(toss_sharelink.resolve_toss_taca_id("https://toss.shopping/_m/short1", session=sess), 2385516257)
        self.assertIsNone(toss_sharelink.resolve_toss_taca_id("https://toss.shopping/_m/bad", session=sess))
        self.assertIsNone(toss_sharelink.resolve_toss_taca_id("https://example.com/t/123", session=sess))
        lp_url = "https://click.linkprice.com/click.php?url=https%3A%2F%2Ftoss.shopping%2Ft%2F112233"
        self.assertEqual(toss_sharelink.resolve_toss_taca_id(lp_url, session=sess), 112233)

        meta = toss_sharelink.fetch_toss_official_meta(2385516257, session=sess)
        self.assertEqual(meta["title"], "꿀돼지 삼겹살, 1kg, 3팩")
        self.assertEqual(meta["review_count"], 3485)
        self.assertEqual(meta["review_score"], 4.4)
        self.assertEqual(
            toss_sharelink.build_toss_link_preview_options("https://toss.shopping/_m/zzFfSzt5"),
            {
                "is_disabled": False,
                "url": "https://toss.shopping/_m/zzFfSzt5",
                "prefer_small_media": True,
                "show_above_text": False,
            },
        )

    def test_send_telegram_forwards_link_preview_options(self):
        captured = {}

        def fake_post(url, json=None, timeout=10):
            captured["url"] = url
            captured["json"] = json
            return _FakeResponse(200, {"ok": True, "result": {"message_id": 77}})

        opts = toss_sharelink.build_toss_link_preview_options("https://toss.shopping/_m/zzFfSzt5")
        with mock.patch.object(push_deals.requests, "post", side_effect=fake_post):
            ok = push_deals.send_telegram("12345", "테스트", link_preview_options=opts)
        self.assertTrue(ok)
        self.assertEqual(captured["json"]["link_preview_options"], opts)

    def test_collect_all_10_sources_dedup_and_isolation(self):
        now_dt = datetime(2026, 12, 27, 1, 30, tzinfo=timezone.utc)
        now_rfc = "Sun, 27 Dec 2026 01:00:00 +0000"
        pages = {
            "https://jirum-alarm.com/curation/toss": '<a href="/hotdeal/501">연탄불고기 1kg 토스 · 어미새 · 10분 전 7,000원</a>',
            "https://jirum-alarm.com/": "",
            "https://jirum-alarm.com/trending/hot": "",
            "https://jirum-alarm.com/hotdeal/501": (
                '<script type="application/ld+json">{"@type":"Product","name":"연탄불고기 1kg","offers":{"price":"7000","availability":"https://schema.org/InStock"},"additionalProperty":[{"name":"배송","value":"무료배송"}]}</script>'
                '<a href="https://toss.shopping/t/10001">구매</a>'
            ),
            "https://ohmyget.com/mall/toss": (
                '<div><a href="/go/out?id=ppomppu-901&amp;u=https%3A%2F%2Ftoss.shopping%2Ft%2F10002">사과 3kg 1박스</a><span>8,800원</span><span>무료배송</span><span>10분 전</span></div>'
                '<div><a href="/go/out?id=ppomppu-902&amp;u=https%3A%2F%2Ftoss.shopping%2Ft%2F10001">중복 불고기</a><span>7,000원</span><span>무료배송</span><span>10분 전</span></div>'
            ),
            "https://whatdeal.kr/rss.xml": (
                f'<rss><channel><item><title>한우 불고기 300g</title><description>12,900원 · 토스 · 무료배송</description><link>https://whatdeal.kr/share/toss_903/item</link><pubDate>{now_rfc}</pubDate></item></channel></rss>'
            ),
            "https://whatdeal.kr/share/toss_903/item": '<div class="content">무료배송 <a href="https://toss.shopping/t/10003">구매</a></div>',
            "https://eomisae.co.kr/os": '<a href="/os/8801">토스 오메가3 60정 9,900원 무료배송</a>',
            "https://eomisae.co.kr/fs": "",
            "https://eomisae.co.kr/os/8801": '<div class="xe_content">9,900원 무료배송 <a href="https://click.linkprice.com/click.php?url=https%3A%2F%2Ftoss.shopping%2Ft%2F10004">바로가기</a></div>',
            "https://www.ppomppu.co.kr/zboard/zboard.php?id=ppomppu": (
                '<table class="board_table">'
                '<tr class="baseList"><td><a class="baseList-title" href="view.php?id=pmarket&amp;no=9999">[토스] 광고스팸 15,000원 무료</a></td><td>00:30:00</td></tr>'
                '<tr class="baseList"><td><a class="baseList-title" href="view.php?id=ppomppu&amp;no=7701">[토스] 참치 10캔 (15,000원/무료)</a></td><td>'
                f'{now_dt.astimezone(KST):%H:%M:%S}</td></tr>'
                '</table>'
            ),
            "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=7701": '<div class="board-contents">15,000원 무료배송 <a href="https://toss.shopping/t/10005">링크</a></div>',
            "https://arca.live/b/hotdeal": '<a class="vrow column" href="/b/hotdeal/6601"><span>토스쇼핑</span> 물티슈 10팩 8,900원 무료배송</a>',
            "https://arca.live/b/hotdeal/6601": '<div class="article-body">8,900원 무료배송 <a href="https://toss.shopping/t/10006">링크</a></div>',
            "https://dealbago.com/food": '<a href="/deal/4401">토스쇼핑 뽐뿌 간장게장 2kg 29,230원 무료배송</a>',
            "https://dealbago.com/deal/4401": '<h1>간장게장 2kg</h1><a href="https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=7702">원글</a>',
            "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=7702": '<div>29,230원 무료배송 <a href="https://toss.shopping/t/10007">토스</a></div>',
            "https://bbs.ruliweb.com/market/board/1020": '<tr class="table_body"><td><a class="deco" href="/market/board/1020/read/3301">[토스] 라면 20봉 11,900원 무료배송</a></td></tr>',
            "https://bbs.ruliweb.com/market/board/1020/read/3301": '<div class="view_content">11,900원 무료배송 <a href="https://toss.shopping/t/10008">토스</a></div>',
            "https://www.clien.net/service/board/jirum": '<div class="list_item"><a class="list_subject" href="/service/board/jirum/2201">[토스] 두유 24팩 13,500원 무료배송</a></div>',
            "https://www.clien.net/service/board/jirum/2201": '<div class="post_article">13,500원 무료배송 <a href="https://toss.shopping/t/10009">토스</a></div>',
            "https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic": '<a href="https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic&amp;wr_id=1101">[토스] 휴지 30롤 16,900원 무료배송</a>',
            "https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic&wr_id=1101": '<div id="bo_v_con">16,900원 무료배송 <a href="https://toss.shopping/t/10010">토스</a></div>',
        }

        def fake_fetch(u):
            if u == "https://dealbago.com/living":
                raise RuntimeError("transient error")
            return pages.get(u, "")

        with mock.patch.object(toss_sharelink, "select_dealbago_toss_paths", return_value=("/food", "/living")):
            deals, counts = toss_sharelink.collect_all_toss_deals(
                fake_fetch,
                seen=set(),
                max_deals=20,
                per_source_limit=4,
                now=now_dt,
                resolver=lambda u: None,
                meta_fetcher=lambda tid: {"review_count": 50, "review_score": 4.7},
            )

        self.assertEqual(len(deals), 10)
        self.assertEqual(sorted(d["taca_id"] for d in deals), list(range(10001, 10011)))
        for src in ("jirum", "ohmyget", "whatdeal", "eomisae", "ppomppu", "arca", "dealbago", "ruliweb", "clien", "dealbada"):
            self.assertEqual(counts.get(src), 1, f"source={src} counts={counts}")

    def test_prelaunch_guards_quota_closure_isolation_and_low_rating(self):
        # 1) 평점 4.0 미만(리뷰 10건+)만 차단, 4.3점은 통과
        low_rated = {
            "taca_id": 684514509,
            "sale_price": 10900,
            "total_price": 10900,
            "market_verified_cheaper": True,
            "shipping_label": "무료배송",
            "review_count": 431,
            "review_score": 3.9,
        }
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(low_rated), (False, "low_rating"))
        ok_43 = dict(low_rated, review_score=4.3)
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(ok_43), (True, "verified_market_cheaper"))

        # 2) load_post_quota는 같은 날 toss_sent를 유지하고 다음 날 0으로 초기화
        today_str = datetime.now(KST).strftime("%Y%m%d")
        with tempfile.TemporaryDirectory() as tmp:
            qpath = os.path.join(tmp, "quota.json")
            with open(qpath, "w", encoding="utf-8") as fh:
                json.dump({"date": today_str, "toss_sent": 4, "community_sent": 2}, fh)
            with mock.patch.object(push_deals, "QUOTA_FILE", qpath):
                loaded = push_deals.load_post_quota()
            self.assertEqual(loaded["toss_sent"], 4)
            with open(qpath, "w", encoding="utf-8") as fh:
                json.dump({"date": "19990101", "toss_sent": 4}, fh)
            with mock.patch.object(push_deals, "QUOTA_FILE", qpath):
                reset_q = push_deals.load_post_quota()
            self.assertEqual(reset_q["toss_sent"], 0)

        # 3) check_and_mark_closed_posts는 toss_ohmyget 목록URL을 건너뛰고,
        #    toss_jirum은 매핑된 원글('jirum')로만 마감 검사(딜바고 시세 API 미호출) 후 edit_telegram_text로 갱신
        unmapped_post = {
            "message_id": 5000,
            "chat_id": "@HOTpang911",
            "caption": "💙 <b>[토스] 사과 3kg</b>\n" + toss_sharelink.TOSS_TOP_DISCLOSURE_HTML,
            "items": [{
                "deal_id": "toss_10002",
                "product_id": "10002",
                "mall": "toss",
                "source": "toss_unmapped",
                "source_url": "https://example.com/mall/toss",
                "deeplink": "https://toss.shopping/_m/zzFfSzt1",
                "sale_price": 8800,
                "caption_template": "auto-toss-v1",
                "closed": False,
            }],
            "inline_kb": [[{"text": "🛒 토스쇼핑 바로 보기 · 8,800원 ↗", "url": "https://toss.shopping/_m/zzFfSzt1", "style": "success"}]],
        }
        toss_post = {
            "message_id": 5001,
            "chat_id": "@HOTpang911",
            "caption": "💙 <b>[토스] 삼겹살 1kg 3팩</b>\n" + toss_sharelink.TOSS_TOP_DISCLOSURE_HTML + "\n본문",
            "items": [{
                "deal_id": "toss_2385516257",
                "product_id": "2385516257",
                "mall": "toss",
                "source": "toss_jirum",
                "source_url": "https://jirum-alarm.com/products/1",
                "deeplink": "https://toss.shopping/_m/zzFfSzt5",
                "short_title": "삼겹살 1kg 3팩",
                "sale_price": 27454,
                "caption_template": "auto-toss-v1",
                "closed": False,
            }],
            "inline_kb": [[{"text": "🛒 토스쇼핑 바로 보기 · 27,454원 ↗", "url": "https://toss.shopping/_m/zzFfSzt5", "style": "success"}]],
        }
        with mock.patch.object(push_deals, "fetch_active_posted_messages", return_value=[unmapped_post, toss_post]), \
             mock.patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
             mock.patch.object(push_deals, "_is_source_post_closed", return_value=True) as m_closed, \
             mock.patch.object(push_deals, "_fetch_dealbago_live_price") as m_db, \
             mock.patch.object(push_deals, "edit_telegram_text", return_value=True) as m_edit_text, \
             mock.patch.object(push_deals, "edit_telegram_caption") as m_edit_cap, \
             mock.patch.object(push_deals, "update_posted_message", return_value=True), \
             mock.patch.object(push_deals, "record_post_check_attempt"), \
             mock.patch.dict(os.environ, {"ENABLE_CROSS_SOURCE_LIVE_PRICE_CHECK": "1", "GITHUB_ACTIONS": ""}, clear=False):
            edited = push_deals.check_and_mark_closed_posts()
        self.assertEqual(edited, 1)
        m_closed.assert_called_once_with("jirum", "https://jirum-alarm.com/products/1", "")
        m_db.assert_not_called()
        m_edit_cap.assert_not_called()
        m_edit_text.assert_called_once()
        call_args = m_edit_text.call_args
        self.assertTrue(call_args.args[2].startswith("<b>[마감]</b> "))
        self.assertTrue(call_args.args[3][0][0]["text"].startswith("[마감] "))
        self.assertNotIn("style", call_args.args[3][0][0])
        self.assertEqual(
            call_args.kwargs["link_preview_options"],
            toss_sharelink.build_toss_link_preview_options("https://toss.shopping/_m/zzFfSzt5"),
        )

    def test_resolve_i_url_via_ssr_and_ohmyget_parsing(self):
        class _SsrResp:
            def __init__(self, status_code, text="", url=""):
                self.status_code = status_code
                self.headers = {}
                self.text = text
                self.url = url

        class _SsrSess:
            def get(self, url, headers=None, timeout=8, allow_redirects=False):
                if url == "https://toss.shopping/i/2693734195":
                    return _SsrResp(
                        200,
                        url=url,
                        text='<script>self.__next_f.push([1,"{\\"detail\\":{\\"tacaId\\":2696490175,\\"tacaItemId\\":2693734195}}"])</script>',
                    )
                return _SsrResp(404)

        sess = _SsrSess()
        self.assertEqual(
            toss_sharelink.resolve_toss_taca_id("https://toss.shopping/i/2693734195", session=sess),
            2696490175,
        )
        omg_html = (
            '<div><a href="/go/out?id=ppomppu-759084&amp;u=https%3A%2F%2Ftoss.shopping%2Fi%2F2693734195">'
            '탱글우드 차량용 무선충전 거치대 1개</a><span>19,900원</span><span>무료배송</span><span>10분 전</span></div>'
        )
        deals = toss_sharelink.collect_ohmyget_toss_candidates(
            lambda u: omg_html,
            resolver=lambda u: toss_sharelink.resolve_toss_taca_id(u, session=sess),
        )
        self.assertEqual(len(deals), 1)
        self.assertEqual(deals[0]["taca_id"], 2696490175)

    def test_jirum_price_property_and_fulltext_shipping_fallback(self):
        detail_price_prop = """
        <html><head><script type="application/ld+json">{
          "@type":"Product",
          "name":"초록매실 스파클링 제로 350ml 20개",
          "offers":{"price":"9800","availability":"https://schema.org/InStock"},
          "additionalProperty":[{"name":"가격","value":"9,800원(무료배송), 개당 490원"}]
        }</script></head><body>
        <a href="https://toss.shopping/t/58726303">구매</a>
        </body></html>
        """
        row = {"id": "jirum_toss_1", "link": "https://jirum-alarm.com/hotdeal/1", "label": "초록매실", "origin": "아카"}
        d1 = toss_sharelink.parse_jirum_toss_detail(row, lambda u: detail_price_prop)
        self.assertIsNotNone(d1)
        self.assertEqual(d1["shipping_label"], "무료배송")
        self.assertEqual(d1["shipping_fee"], 0)

        detail_text_only = """
        <html><head><script type="application/ld+json">{
          "@type":"Product",
          "name":"감자 5kg 1개",
          "offers":{"price":"9170","availability":"https://schema.org/InStock"}
        }</script></head><body>
        <div>9,170원 무료 배송</div>
        <a href="https://toss.shopping/t/2664025239">구매</a>
        </body></html>
        """
        d2 = toss_sharelink.parse_jirum_toss_detail(row, lambda u: detail_text_only)
        self.assertIsNotNone(d2)
        self.assertEqual(d2["shipping_label"], "무료배송")

    def test_fetch_official_meta_ssr_and_deal_enrichment_and_badges(self):
        detail_obj = {
            "tacaId": 58726303,
            "tacaItemId": 84334631,
            "name": "초록매실 스파클링 제로, 350ml, 20개",
            "mainImages": ["https://shopping.toss.im/live/main.png"],
            "deliveryInfo": {"arrivalType": "GUARANTEED"},
            "categoryRanking": {"categoryId": 27631, "categoryName": "기타탄산음료", "rank": 2},
            "lowestPriceGuaranteed": True,
            "review": {"rating": 4.8, "count": 11057},
            "merchant": {"name": "웅진식품", "isAuthorized": True, "isBestSeller": True},
        }
        payload = json.dumps({"detail": detail_obj, "deliveryText": "내일 도착 예정"}, ensure_ascii=False)
        escaped = json.dumps(payload, ensure_ascii=False)[1:-1]
        ssr_html = (
            '<html><head>'
            '<meta property="og:title" content="토스쇼핑">'
            '<meta property="og:description" content="리뷰 11,057개 · 평점 4.8점. 내일 도착 예정">'
            '</head><body>'
            f'<script>self.__next_f.push([1,"{escaped}"])</script>'
            '</body></html>'
        )

        class _MetaResp:
            status_code = 200
            text = ssr_html

        class _MetaSess:
            def get(self, url, headers=None, timeout=8):
                return _MetaResp()

        meta = toss_sharelink.fetch_toss_official_meta(58726303, session=_MetaSess())
        self.assertEqual(meta["taca_id"], 58726303)
        self.assertEqual(meta["taca_item_id"], 84334631)
        self.assertEqual(meta["title"], "초록매실 스파클링 제로, 350ml, 20개")
        self.assertTrue(meta["lowest_price_guaranteed"])
        self.assertEqual(meta["category_name"], "기타탄산음료")
        self.assertEqual(meta["category_rank"], 2)
        self.assertTrue(meta["is_authorized"])
        self.assertTrue(meta["is_best_seller"])
        self.assertEqual(meta["delivery_text"], "내일 도착 예정")
        self.assertTrue(meta["arrival_guaranteed"])

        # 공식 제목에서 단가 보강 + 공식 신뢰 신호 검증
        deal = toss_sharelink._build_toss_deal(
            taca_id=58726303,
            source="toss_jirum",
            origin="토스쇼핑 하루만",
            clean_title="초록매실 스파클링 제로",
            sale_price=9800,
            shipping_label="무료배송",
            shipping_fee=0,
            source_url="https://jirum-alarm.com/hotdeal/1",
            meta_fetcher=lambda tid: meta,
        )
        self.assertIsNotNone(deal)
        self.assertTrue(deal["unit_info"])
        self.assertEqual(deal["category"], "food")
        self.assertEqual(deal["option_key"], "toss:58726303:cfg:sku")
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(deal), (True, "toss_lowest_guaranteed"))

        # 최저가보장이 없더라도 리뷰수+공식 브랜드/베스트셀러/순위권이면 통과, 리뷰 0건 무검증/평점 미달은 차단
        deal_zero_rev = dict(deal, lowest_price_guaranteed=False, review_count=0, review_score=0.0)
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(deal_zero_rev), (False, "low_review_count"))
        deal_no_lpg = dict(deal, lowest_price_guaranteed=False, review_count=120, review_score=4.5)
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(deal_no_lpg), (True, "today_deal_trust"))
        deal_low_rev = dict(deal, review_count=50, review_score=3.8)
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(deal_low_rev), (False, "low_rating"))
        deal_over = dict(deal, market_rejected="market_overpriced")
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(deal_over), (False, "market_overpriced"))

        # 기본 캡션(show_official_badges 기본값 True)은 공식 배지 + 자체 이력 노출, False 지정 시 숨김
        deal["deeplink"] = "https://toss.shopping/_m/zzFfSzt5"
        deal["own_history_label"] = "자체 7일 관측 중앙값(12,000원) 대비 18%↓"
        now = datetime(2026, 12, 27, 11, 0, tzinfo=KST)
        cap_default, _ = toss_sharelink.format_toss_caption_and_buttons(deal, now_dt=now)
        self.assertIn("토스 최저가보장", cap_default)
        self.assertIn("공식 브랜드", cap_default)
        self.assertIn("내일 도착 예정", cap_default)
        self.assertIn("자체 7일 관측 중앙값(12,000원) 대비 18%↓", cap_default)
        for banned in ("쿠팡", "와우", "로켓", "workers.dev", "역대가", "30일 최저가"):
            self.assertNotIn(banned, cap_default)

        cap_plain, _ = toss_sharelink.format_toss_caption_and_buttons(deal, now_dt=now, show_official_badges=False)
        self.assertNotIn("토스 최저가보장", cap_plain)
        self.assertNotIn("공식 브랜드", cap_plain)
        self.assertNotIn("자체 7일", cap_plain)

    def test_own_db_price_history_and_unit_bucket_isolation(self):
        import price_history as ph

        with tempfile.TemporaryDirectory() as tmp:
            db = ph.PriceHistoryDB(os.path.join(tmp, "test.db"))
            base_deal = {
                "taca_id": 777001,
                "sale_price": 10000,
                "shipping_fee": 0,
                "total_price": 10000,
                "category": "food",
                "source": "toss_jirum",
            }
            now = datetime(2026, 12, 27, 11, 0, tzinfo=KST)

            # 6일치만 있으면 침묵 (7일 하한)
            for d in range(1, 7):
                day_dt = now - timedelta(days=d)
                toss_sharelink.record_toss_price_observation(dict(base_deal, sale_price=13000, total_price=13000), db, now=day_dt)
            res6 = toss_sharelink.attach_toss_own_price_history(base_deal, db, now=now)
            self.assertEqual(res6["own_obs_days"], 0)
            self.assertEqual(res6["own_history_label"], "")

            # 7일째 추가해도 표본이 7회(<10회)면 침묵
            toss_sharelink.record_toss_price_observation(dict(base_deal, sale_price=13000, total_price=13000), db, now=now - timedelta(days=7))
            res7_low_samples = toss_sharelink.attach_toss_own_price_history(base_deal, db, now=now)
            self.assertEqual(res7_low_samples["own_obs_days"], 0)
            self.assertEqual(res7_low_samples["own_history_label"], "")

            # 7일째에서 누적 표본 10회 이상(서로 다른 시각)이면 자체 중앙값 비교 활성화
            for d in (1, 2, 3):
                toss_sharelink.record_toss_price_observation(dict(base_deal, sale_price=13000, total_price=13000), db, now=now - timedelta(days=d) + timedelta(minutes=10))
            res7 = toss_sharelink.attach_toss_own_price_history(base_deal, db, now=now)
            self.assertEqual(res7["own_obs_days"], 7)
            self.assertEqual(res7["own_median_price"], 13000)
            self.assertEqual(res7["own_discount_rate"], 23)
            self.assertIn("자체 7일 관측 중앙값(13,000원) 대비 23%↓", res7["own_history_label"])

            # 방어 검증: toss: 키는 unit_bucket이 강제 삽입되어도 쿠팡 버킷 통계에서 제외
            db.record_observation(
                option_key="toss:999999:cfg:sku",
                product_id="toss_999999",
                total_price=1000,
                sale_price=1000,
                shipping_fee=0,
                shipping_type="free",
                category="food",
                source="toss_jirum",
                metric_type="per_100ml",
                metric_value=50.0,
                unit_bucket="water_pet",
                now=now,
            )
            for i in range(3):
                db.record_observation(
                    option_key=f"100{i}:vid:200{i}",
                    product_id=f"100{i}",
                    total_price=10000,
                    sale_price=10000,
                    shipping_fee=0,
                    shipping_type="free",
                    category="food",
                    source="dealbago",
                    metric_type="per_100ml",
                    metric_value=100.0 + i,
                    unit_bucket="water_pet",
                    now=now,
                )
            bstats = db.get_unit_bucket_stats("water_pet", "per_100ml", min_samples=3, now=now)
            self.assertIsNotNone(bstats)
            self.assertEqual(bstats["sample_count"], 3)
            self.assertGreaterEqual(bstats["p10"], 100.0)

    def test_fetch_toss_page_host_allowlist(self):
        fake_resp = mock.MagicMock(status_code=200, content=b"ok")
        allowed_urls = [
            "https://jirum-alarm.com/curation/toss",
            "https://ohmyget.com/mall/toss",
            "https://whatdeal.kr/rss.xml",
            "https://dealbago.com/food",
            "https://eomisae.co.kr/os",
            "https://www.ppomppu.co.kr/rss.php?id=ppomppu",
            "https://arca.live/b/hotdeal",
            "https://bbs.ruliweb.com/market/board/1020",
            "https://www.clien.net/service/board/jirum",
            "https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic",
        ]
        with mock.patch.object(push_deals, "_is_source_blocked_this_run", return_value=False), \
             mock.patch.object(push_deals, "_http_get", return_value=fake_resp), \
             mock.patch.object(push_deals, "get_price_db", return_value=None):
            for u in allowed_urls:
                self.assertEqual(push_deals._fetch_toss_page(u), b"ok")
            with self.assertRaises(ValueError):
                push_deals._fetch_toss_page("https://evil.example/toss")

    def test_reporting_api_pagination_validation_and_access_denied(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, "tok.json")
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump({"access_token": "tok_ok", "expires_at": 9999999999}, fh)

            seen_params = []

            def fake_get(url, params=None, headers=None, timeout=10):
                seen_params.append((url, dict(params or {})))
                if url == toss_sharelink.TOSS_PERFORMANCE_URL:
                    if not (params or {}).get("cursor"):
                        return _FakeResponse(200, {
                            "resultType": "SUCCESS",
                            "success": {
                                "summary": {
                                    "clickCount": 42,
                                    "soldQuantity": 3,
                                    "refundedQuantity": 1,
                                    "salesAmount": 60000,
                                    "discountAmount": 5000,
                                    "netPaymentAmount": 55000,
                                    "expectedCommissionAmount": 2750,
                                    "confirmedCommissionAmount": 1000,
                                    "lastUpdatedAt": "2026-12-27T12:00:00",
                                },
                                "items": [{"productId": 1, "productName": "상품A", "expectedCommissionAmount": 1500}],
                                "hasNext": True,
                                "nextCursor": "cur2",
                            },
                        })
                    return _FakeResponse(200, {
                        "resultType": "SUCCESS",
                        "success": {
                            "items": [{"productId": 2, "productName": "상품B", "expectedCommissionAmount": 1250}],
                            "hasNext": False,
                            "nextCursor": None,
                        },
                    })
                if url.startswith(toss_sharelink.TOSS_SETTLEMENTS_URL + "/"):
                    return _FakeResponse(200, {
                        "resultType": "SUCCESS",
                        "success": {
                            "summary": {
                                "orderProductCount": 2,
                                "productAmount": 30000,
                                "promotionCost": 2000,
                                "settlementBase": 28000,
                                "commissionAmount": 1400,
                                "latestConfirmedAt": "2026-12-26T18:00:00",
                            },
                            "items": [{"productId": 1, "productName": "상품A"}],
                            "hasNext": False,
                        },
                    })
                if url == toss_sharelink.TOSS_ORDER_PRODUCTS_URL:
                    if not (params or {}).get("cursor"):
                        return _FakeResponse(200, {
                            "resultType": "SUCCESS",
                            "success": {
                                "items": [{
                                    "orderProductId": 90071992547409931,
                                    "orderId": 90071992547409900,
                                    "productId": 58726303,
                                    "productName": "초록매실 제로",
                                    "attribution": "DIRECT",
                                    "quantity": 1,
                                    "refundedQuantity": 0,
                                    "commissionBaseAmount": 9800,
                                    "netExpectedCommissionAmount": 490,
                                    "orderedAt": "2026-12-27T11:30:00+09:00",
                                }],
                                "hasNext": True,
                                "nextCursor": "op2",
                            },
                        })
                    return _FakeResponse(200, {
                        "resultType": "SUCCESS",
                        "success": {
                            "items": [{
                                "orderProductId": "90071992547409932",
                                "orderId": "90071992547409901",
                                "productId": "1421767337",
                                "productName": "한돈 스테이크",
                                "attribution": "INDIRECT",
                                "quantity": 2,
                                "refundedQuantity": 1,
                                "commissionBaseAmount": 14020,
                                "netExpectedCommissionAmount": 350,
                                "orderedAt": "2026-12-27T11:45:00+09:00",
                            }],
                            "hasNext": False,
                        },
                    })
                return _FakeResponse(404)

            sess = _FakeSession(lambda *args: None)
            sess.get = fake_get

            # 31일 초과 및 잘못된 월 형식 차단
            self.assertIsNone(toss_sharelink.fetch_toss_performance("2026-11-01", "2026-12-27", session=sess, cache_path=cache_path))
            self.assertIsNone(toss_sharelink.fetch_toss_settlement("2026-13", session=sess, cache_path=cache_path))

            perf = toss_sharelink.fetch_toss_performance("2026-12-01", "2026-12-27", session=sess, cache_path=cache_path)
            self.assertEqual(perf["summary"]["click_count"], 42)
            self.assertEqual(perf["summary"]["net_payment_amount"], 55000)
            self.assertEqual(len(perf["items"]), 2)

            stl = toss_sharelink.fetch_toss_settlement("2026-12", session=sess, cache_path=cache_path)
            self.assertEqual(stl["summary"]["commission_amount"], 1400)
            self.assertEqual(len(stl["items"]), 1)

            orders = toss_sharelink.fetch_toss_order_products(
                "2026-12-27T00:00:00+09:00",
                "2026-12-27T12:00:00+09:00",
                session=sess,
                cache_path=cache_path,
            )
            self.assertEqual(len(orders), 2)
            self.assertIsInstance(orders[0]["orderProductId"], str)
            self.assertEqual(orders[0]["orderProductId"], "90071992547409931")

            # ACCESS_DENIED 즉시 중단
            denied_calls = []

            def denied_get(url, params=None, headers=None, timeout=10):
                denied_calls.append(url)
                return _FakeResponse(200, {"resultType": "FAIL", "errorCode": "SHARELINK_OPENAPI_ACCESS_DENIED"})

            denied_sess = _FakeSession(lambda *args: None)
            denied_sess.get = denied_get
            self.assertIsNone(toss_sharelink.fetch_toss_performance("2026-12-27", "2026-12-27", session=denied_sess, cache_path=cache_path))
            self.assertIsNone(toss_sharelink.fetch_toss_settlement("2026-12", session=denied_sess, cache_path=cache_path))
            self.assertEqual(len(denied_calls), 1)

    def test_format_toss_order_and_daily_report_messages(self):
        now = datetime(2026, 12, 2, 23, 5, tzinfo=KST)
        orders = [
            {
                "orderProductId": "111",
                "productName": "초록매실 스파클링 제로",
                "attribution": "DIRECT",
                "quantity": 1,
                "refundedQuantity": 0,
                "commissionBaseAmount": 9800,
                "netExpectedCommissionAmount": 490,
                "orderedAt": "2026-12-02T11:10:00+09:00",
            },
            {
                "orderProductId": "222",
                "productName": "한돈 스테이크 600g",
                "attribution": "INDIRECT",
                "quantity": 2,
                "refundedQuantity": 1,
                "commissionBaseAmount": 7010,
                "netExpectedCommissionAmount": 210,
                "orderedAt": "2026-12-02T15:20:00+09:00",
            },
        ]
        today_perf = {"summary": {"click_count": 12, "sold_quantity": 3, "refunded_quantity": 1, "net_payment_amount": 16810, "expected_commission": 700, "confirmed_commission": 0}}
        month_perf = {
            "summary": {"click_count": 50, "sold_quantity": 8, "refunded_quantity": 1, "net_payment_amount": 125000, "expected_commission": 4800, "confirmed_commission": 1200},
            "items": [
                {"productName": "한돈 스테이크", "attribution": "DIRECT", "soldQuantity": 5, "netPaymentAmount": 35050, "expectedCommissionAmount": 1750},
                {"productName": "초록매실", "attribution": "INDIRECT", "soldQuantity": 3, "netPaymentAmount": 29400, "expectedCommissionAmount": 900},
            ],
        }
        month_stl = {"summary": {"order_product_count": 2, "settlement_base": 24000, "commission_amount": 1200}}
        prev_stl = {"summary": {"order_product_count": 10, "settlement_base": 200000, "commission_amount": 10000}}

        new_msg = toss_sharelink.format_toss_new_orders_message(orders, today_perf=today_perf, month_perf=month_perf, now_dt=now)
        self.assertIn("토스쇼핑 새 주문 집계", new_msg)
        self.assertIn("·직]", new_msg)
        self.assertIn("·간]", new_msg)
        self.assertIn("환불1", new_msg)
        for banned in ("쿠팡", "쿠파스", "와우", "로켓", "workers.dev"):
            self.assertNotIn(banned, new_msg)

        rep_msg = toss_sharelink.format_toss_daily_report_message(
            today_perf=today_perf,
            month_perf=month_perf,
            month_settlement=month_stl,
            prev_settlement=prev_stl,
            prev_month_num=11,
            today_orders=orders,
            now_dt=now,
        )
        self.assertIn("토스쇼핑 일일·월간 매출 결산", rep_msg)
        self.assertIn("11월 확정 마감", rep_msg)
        self.assertIn("12월 누적 주요 상품 TOP 2", rep_msg)
        self.assertIn("[직]", rep_msg)
        for banned in ("쿠팡", "쿠파스", "와우", "로켓", "workers.dev"):
            self.assertNotIn(banned, rep_msg)

        sum_msg = toss_sharelink.format_toss_daily_summary_message(
            today_perf=today_perf,
            month_perf=month_perf,
            month_settlement=month_stl,
            prev_settlement=prev_stl,
            prev_month_num=11,
            today_orders=orders,
            now_dt=now,
        )
        self.assertIn("토스쇼핑 일일·월간 매출 결산", sum_msg)
        self.assertIn("주문 <b>2건</b>", sum_msg)
        self.assertIn("11월 확정 마감", sum_msg)
        self.assertNotIn("TOP 2", sum_msg)
        for banned in ("쿠팡", "쿠파스", "와우", "로켓", "workers.dev"):
            self.assertNotIn(banned, sum_msg)

    def test_check_and_notify_toss_sales_and_daily_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            tfile = os.path.join(tmp, "toss_sales_tracker.json")
            sent = []

            def fake_send(chat_id, text, **kwargs):
                sent.append((chat_id, text, kwargs.get("inline_keyboard")))
                return True

            orders = [
                {
                    "orderProductId": "101",
                    "productName": "감자 5kg",
                    "attribution": "DIRECT",
                    "quantity": 1,
                    "refundedQuantity": 0,
                    "refundStatus": "NONE",
                    "commissionBaseAmount": 9170,
                    "netExpectedCommissionAmount": 450,
                    "orderedAt": "2026-12-27T12:00:00+09:00",
                },
                {
                    "orderProductId": "102",
                    "productName": "취소된 주문",
                    "attribution": "DIRECT",
                    "quantity": 1,
                    "refundedQuantity": 1,
                    "refundStatus": "FULL",
                    "commissionBaseAmount": 5000,
                    "netExpectedCommissionAmount": 0,
                    "orderedAt": "2026-12-27T12:05:00+09:00",
                },
            ]
            t_perf = {"summary": {"click_count": 5, "sold_quantity": 1, "refunded_quantity": 0, "net_payment_amount": 9170, "expected_commission": 450, "confirmed_commission": 0}, "items": []}
            m_perf = {"summary": {"click_count": 10, "sold_quantity": 5, "refunded_quantity": 0, "net_payment_amount": 115000, "expected_commission": 5500, "confirmed_commission": 0}, "items": []}
            m_stl = {"summary": {"order_product_count": 0, "settlement_base": 0, "commission_amount": 0}, "items": []}
            now_noon = datetime(2026, 12, 27, 12, 30, tzinfo=KST)
            now_night = datetime(2026, 12, 27, 23, 10, tzinfo=KST)

            with mock.patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
                 mock.patch.object(push_deals, "TOSS_TRACKER_FILE", tfile), \
                 mock.patch.object(push_deals, "REPORT_CHANNEL_ID", "-100999"), \
                 mock.patch.object(push_deals, "TOSS_REPORT_CHANNEL_ID", ""), \
                 mock.patch.object(toss_sharelink, "is_configured", return_value=True), \
                 mock.patch.object(toss_sharelink, "fetch_toss_order_products", return_value=orders), \
                 mock.patch.object(toss_sharelink, "fetch_toss_performance", side_effect=lambda f, t: t_perf if f == t else m_perf), \
                 mock.patch.object(toss_sharelink, "fetch_toss_settlement", return_value=m_stl), \
                 mock.patch.object(push_deals, "save_settlement_report_snapshot", return_value=True) as mock_snap, \
                 mock.patch.object(push_deals, "send_telegram", side_effect=fake_send):
                # local_kr_only=False면 아무것도 하지 않음
                self.assertEqual(push_deals.check_and_notify_toss_sales(local_kr_only=False, now=now_noon), 0)
                self.assertEqual(push_deals.run_toss_daily_report_if_night(local_kr_only=False, now=now_night), 0)

                # 첫 실행: 활성 주문 1건 + 10만원 마일스톤 1건 (FULL 환불 102는 알림 없이 기록)
                self.assertEqual(push_deals.check_and_notify_toss_sales(local_kr_only=True, now=now_noon), 2)
                self.assertEqual(sent[0][0], "-100999")
                self.assertIn("감자 5kg", sent[0][1])
                self.assertNotIn("취소된 주문", sent[0][1])
                self.assertIn("마일스톤 달성", sent[1][1])

                # 두 번째 실행: 중복 발송 없음
                self.assertEqual(push_deals.check_and_notify_toss_sales(local_kr_only=True, now=now_noon), 0)

                # 밤 23시 전에는 결산 발송 안 함
                self.assertEqual(push_deals.run_toss_daily_report_if_night(local_kr_only=True, now=now_noon), 0)

                # 전용 채널 설정 시 우선 사용 + 밤 23시 1회만 발송 (스냅샷 저장 성공 -> 간결 요약 + 상세 버튼)
                with mock.patch.object(push_deals, "TOSS_REPORT_CHANNEL_ID", "-100777"):
                    self.assertEqual(push_deals.run_toss_daily_report_if_night(local_kr_only=True, now=now_night), 1)
                    self.assertEqual(sent[-1][0], "-100777")
                    self.assertIn("토스쇼핑 일일·월간 매출 결산", sent[-1][1])
                    self.assertIn("아래 버튼에서 확인", sent[-1][1])
                    self.assertEqual(sent[-1][2][0][0]["callback_data"], "settle:detail:toss:20261227")
                    self.assertEqual(mock_snap.call_args[0][0], "toss")
                    self.assertEqual(mock_snap.call_args[0][1], "20261227")
                    self.assertEqual(push_deals.run_toss_daily_report_if_night(local_kr_only=True, now=now_night), 0)

                # 스냅샷 저장 실패 시 전체 상세 본문으로 안전 폴백 (버튼 없음)
                with mock.patch.object(push_deals, "save_settlement_report_snapshot", return_value=False):
                    self.assertEqual(push_deals.run_toss_daily_report_if_night(local_kr_only=True, force=True, now=now_night), 1)
                    self.assertIn("오늘 주문 품목", sent[-1][1])
                    self.assertIsNone(sent[-1][2])

    def test_quota_exceeded_429_retry_and_food_keywords(self):
        import price_history as ph

        self.assertEqual(ph.classify_deal_category("셰프애찬 청양 맵짤이, 225g, 2개"), "food")
        self.assertEqual(ph.classify_deal_category("국내산 제주흑돼지왕구이, 양념구이, 1kg, 2개"), "food")
        self.assertEqual(ph.classify_deal_category("프리미엄 한돈 떡갈비 600g"), "food")

        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, "tok.json")
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump({"access_token": "tok_ok", "expires_at": 9999999999}, fh)

            class _Resp429:
                def __init__(self, status_code, body=None, headers=None):
                    self.status_code = status_code
                    self._body = body or {}
                    self.headers = headers or {}

                def json(self):
                    return self._body

            # 1) HTTP 429 → Retry-After 1회 재시도 후 성공
            post_calls = []

            def fake_post(url, json=None, headers=None, timeout=10):
                post_calls.append(json["tacaId"])
                if len(post_calls) == 1:
                    return _Resp429(429, headers={"Retry-After": "0.5"})
                if json["tacaId"] == 111:
                    return _Resp429(200, {
                        "resultType": "SUCCESS",
                        "success": {"shortUrl": "https://toss.shopping/_m/Ok111", "originUrl": "https://toss.shopping/t/111?referrer=affiliate"},
                    })
                return _Resp429(200, {"resultType": "FAIL", "errorCode": "SHARELINK_OPENAPI_QUOTA_EXCEEDED"})

            sess = _FakeSession(lambda *args: None)
            sess.post = fake_post
            sess.get = lambda url, params=None, headers=None, timeout=10: _Resp429(200, {
                "resultType": "SUCCESS",
                "success": {"summary": {"clickCount": 3}, "items": [], "hasNext": False},
            })
            with mock.patch.dict(os.environ, {"TOSS_SHARELINK_PUBLISHER_ID": "pub-uuid"}, clear=False), \
                 mock.patch.object(toss_sharelink.time, "sleep"):
                res_ok = toss_sharelink.create_product_sharelink(111, session=sess, cache_path=cache_path)
                self.assertIsNotNone(res_ok)
                self.assertEqual(len(post_calls), 2)

                # 2) QUOTA_EXCEEDED는 링크 발급만 중단하고 조회 API는 정상 동작해야 함
                self.assertIsNone(toss_sharelink.create_product_sharelink(222, session=sess, cache_path=cache_path))
                self.assertIsNone(toss_sharelink.create_product_sharelink(333, session=sess, cache_path=cache_path))
                self.assertEqual(post_calls, [111, 111, 222])
                perf = toss_sharelink.fetch_toss_performance("2026-12-27", "2026-12-27", session=sess, cache_path=cache_path)
                self.assertIsNotNone(perf)
                self.assertEqual(perf["summary"]["click_count"], 3)

    def test_toss_night_cap_keeps_recording_observations_and_quota_persistence(self):
        import price_history as ph

        self.assertEqual(push_deals.DAILY_MAX_TOSS_DEALS, 100)
        self.assertEqual(push_deals.NIGHT_MAX_TOSS_DEALS, 100)
        self.assertEqual(push_deals.TOSS_MAX_PER_RUN, 3)
        self.assertEqual(push_deals.TOSS_MIN_INTERVAL_MINUTES, 0)

        today_str = datetime.now(KST).strftime("%Y%m%d")
        with tempfile.TemporaryDirectory() as tmp:
            qpath = os.path.join(tmp, "quota.json")
            with open(qpath, "w", encoding="utf-8") as fh:
                json.dump({"date": today_str, "toss_sent": 2, "toss_night_sent": 2}, fh)
            with mock.patch.object(push_deals, "QUOTA_FILE", qpath):
                loaded = push_deals.load_post_quota()
            self.assertEqual(loaded["toss_sent"], 2)
            self.assertEqual(loaded["toss_night_sent"], 2)

            db = ph.PriceHistoryDB(os.path.join(tmp, "toss.db"))
            deal = {
                "deal_id": "toss_888001",
                "row_id": "jirum_toss_888001",
                "option_key": "toss:888001:cfg:sku",
                "product_id": "888001",
                "taca_id": 888001,
                "mall": "toss",
                "source": "toss_jirum",
                "origin": "아카",
                "clean_title": "테스트 식품 500g 2개",
                "short_title": "테스트 식품 500g 2개",
                "sale_price": 12000,
                "shipping_fee": 0,
                "total_price": 12000,
                "shipping_label": "무료배송",
                "unit_info": "개당 6,000원",
                "category": "food",
                "review_score": 4.7,
                "review_count": 100,
            }
            quota = {"date": today_str, "toss_sent": 2, "toss_night_sent": 2}
            with mock.patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
                 mock.patch.object(push_deals, "NIGHT_MAX_TOSS_DEALS", 2), \
                 mock.patch.object(push_deals, "TOSS_SLOT_CAPS", {"night": 2, "morning": 35, "afternoon": 35, "evening": 35}), \
                 mock.patch.object(push_deals, "QUOTA_FILE", qpath), \
                 mock.patch.object(push_deals, "_is_silent_channel_hours", return_value=True), \
                 mock.patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 mock.patch.object(push_deals, "published_products", return_value=[]), \
                 mock.patch.object(push_deals, "save_seen"), \
                 mock.patch.object(push_deals, "register_posted_message"), \
                 mock.patch.object(push_deals, "notify_keyword_subscribers"), \
                 mock.patch.object(toss_sharelink, "is_configured", return_value=True), \
                 mock.patch.object(toss_sharelink, "collect_all_toss_deals", return_value=([dict(deal)], {"jirum": 1})), \
                 mock.patch.object(toss_sharelink, "enrich_toss_market_basis", side_effect=lambda d: d), \
                 mock.patch.object(toss_sharelink, "create_product_sharelink", return_value={"short_url": "https://toss.shopping/_m/DayOk1"}) as m_link, \
                 mock.patch.object(push_deals, "send_telegram", return_value=True) as m_send:
                # 심야 상한(2/2) 도달: 송출은 중단하지만 관측 이력은 기록됨
                sent_night = push_deals.run_toss_deal_pipeline(set(), quota, price_db=db, local_kr_only=True)
                self.assertEqual(sent_night, 0)
                m_link.assert_not_called()
                m_send.assert_not_called()
                pts = db.get_option_price_series("toss:888001:cfg:sku", shipping_type="free", days=7)
                self.assertEqual(len(pts), 1)
                self.assertEqual(pts[0][1], 12000)

                # 주간(is_night=False)에는 동일 일일 누적 2/10 상태에서 정상 발송 가능
                with mock.patch.object(push_deals, "_is_silent_channel_hours", return_value=False):
                    sent_day = push_deals.run_toss_deal_pipeline(set(), quota, price_db=db, local_kr_only=True)
                self.assertEqual(sent_day, 1)
                self.assertEqual(quota["toss_sent"], 3)
                self.assertEqual(quota["toss_night_sent"], 2)

    def test_toss_title_cleanup_ranking_pacing_and_categories(self):
        import price_history as ph

        # 1) 말줄임 잘린 가격 제거 및 정상 용량·모델 수치 보존
        self.assertEqual(
            toss_sharelink._clean_toss_title("산과들에 윤서의 달밤 30g 20봉 9,..."),
            "산과들에 윤서의 달밤 30g 20봉",
        )
        self.assertEqual(
            toss_sharelink._clean_toss_title("산과들에 윤서의 달밤 30g 20봉 9,…"),
            "산과들에 윤서의 달밤 30g 20봉",
        )
        self.assertEqual(
            toss_sharelink._clean_toss_title("테스트 간식 30g 20봉 9,900원/무배"),
            "테스트 간식 30g 20봉",
        )
        self.assertEqual(
            toss_sharelink._clean_toss_title("비타민C 1,000"),
            "비타민C 1,000",
        )
        # 과장 접두사 뒤에 물음표(?)/전각 기호가 붙은 경우에도 깔끔히 제거
        self.assertEqual(
            push_deals.clean_display_title("역대가? 숲에서자란 국내산 프리미엄 산림조합중앙회 화고 선물세트"),
            "숲에서자란 국내산 프리미엄 산림조합중앙회 화고 선물세트",
        )
        import flyer_renderer
        self.assertFalse(
            flyer_renderer.shorten_card_title("역대가? 숲에서자란 국내산 프리미엄 산림조합중앙회 화고 선물세트").startswith("역대가")
        )
        self.assertEqual(
            toss_sharelink._clean_toss_title("역대가? 테스트 식품 500g 2개"),
            "테스트 식품 500g 2개",
        )

        # 2) #1043 / #1042 오분류 수정 및 실제 가전·뷰티 보존 확인
        self.assertEqual(ph.classify_deal_category("가쯔 쿡스 전자레인지 찜기, 다크그레이"), "living")
        self.assertEqual(ph.classify_broad_field("가쯔 쿡스 전자레인지 찜기, 다크그레이"), "living")
        self.assertEqual(ph.classify_deal_category("하늬홈 하루세끼 내열유리 전자레인지 냉동밥용기"), "living")
        self.assertEqual(ph.classify_deal_category("삼성 전자레인지 23L"), "it")
        self.assertEqual(ph.classify_deal_category("산과들에 윤서의 달밤 30g 20봉"), "food")
        self.assertEqual(ph.classify_broad_field("가히 멀티밤"), "beauty")

        # 3) 품질 정렬 검증 (최저가보장 > 공식/베스트 > 식품/생활 > 일반)
        low_item = {"deal_id": "toss_1", "category": "general", "review_count": 500, "review_score": 4.5, "views": 100}
        food_auth = {"deal_id": "toss_2", "category": "food", "is_authorized": True, "review_count": 200, "review_score": 4.6, "views": 100}
        lowest = {"deal_id": "toss_3", "category": "living", "lowest_price_guaranteed": True, "review_count": 50, "review_score": 4.4, "views": 50}
        ranked = toss_sharelink.rank_toss_candidates([low_item, food_auth, lowest])
        self.assertEqual([d["deal_id"] for d in ranked], ["toss_3", "toss_2", "toss_1"])

        # 4) 1회 1건 분산, 45분 쿨다운(이력은 계속 저장), 시간대별 상한(오전 3건 → 오후 허용)
        today_str = datetime.now(KST).strftime("%Y%m%d")

        def _mk_deal(tid: int, title: str, **extra):
            base = {
                "deal_id": f"toss_{tid}",
                "row_id": f"jirum_toss_{tid}",
                "option_key": f"toss:{tid}:cfg:sku",
                "product_id": str(tid),
                "taca_id": tid,
                "mall": "toss",
                "source": "toss_jirum",
                "origin": "아카",
                "clean_title": title,
                "short_title": title,
                "sale_price": 12000,
                "shipping_fee": 0,
                "total_price": 12000,
                "shipping_label": "무료배송",
                "unit_info": "개당 6,000원",
                "category": "food",
                "review_score": 4.7,
                "review_count": 100,
            }
            base.update(extra)
            return base

        with tempfile.TemporaryDirectory() as tmp:
            qpath = os.path.join(tmp, "quota.json")
            db = ph.PriceHistoryDB(os.path.join(tmp, "pace.db"))
            quota = {"date": today_str, "toss_sent": 0, "toss_night_sent": 0, "last_toss_ts": 0, "toss_slot_counts": {}}
            d_plain = _mk_deal(910001, "일반 간식 500g 2개", category="general", review_count=100)
            d_best = _mk_deal(910002, "최저가 식품 500g 2개", category="food", lowest_price_guaranteed=True, review_count=300)
            sent_titles = []

            class _FakeMorningDt(datetime):
                @classmethod
                def now(cls, tz=None):
                    return datetime(2026, 12, 28, 9, 0, tzinfo=tz or KST)

            class _FakeAfternoonDt(datetime):
                @classmethod
                def now(cls, tz=None):
                    return datetime(2026, 12, 28, 13, 0, tzinfo=tz or KST)

            def _fake_send(_chat, caption, **_kw):
                sent_titles.append(caption)
                return True

            with mock.patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
                 mock.patch.object(push_deals, "TOSS_MAX_PER_RUN", 1), \
                 mock.patch.object(push_deals, "TOSS_MIN_INTERVAL_MINUTES", 45), \
                 mock.patch.object(push_deals, "TOSS_SLOT_CAPS", {"night": 2, "morning": 3, "afternoon": 3, "evening": 4}), \
                 mock.patch.object(push_deals, "QUOTA_FILE", qpath), \
                 mock.patch.object(push_deals, "_is_silent_channel_hours", return_value=False), \
                 mock.patch.object(push_deals, "datetime", _FakeMorningDt), \
                 mock.patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 mock.patch.object(push_deals, "published_products", return_value=[]), \
                 mock.patch.object(push_deals, "save_seen"), \
                 mock.patch.object(push_deals, "register_posted_message"), \
                 mock.patch.object(push_deals, "notify_keyword_subscribers"), \
                 mock.patch.object(toss_sharelink, "is_configured", return_value=True), \
                 mock.patch.object(toss_sharelink, "collect_all_toss_deals", return_value=([dict(d_plain), dict(d_best)], {"jirum": 2})), \
                 mock.patch.object(toss_sharelink, "enrich_toss_market_basis", side_effect=lambda d: d), \
                 mock.patch.object(toss_sharelink, "create_product_sharelink", return_value={"short_url": "https://toss.shopping/_m/Pace1"}) as m_link, \
                 mock.patch.object(push_deals, "send_telegram", side_effect=_fake_send):
                # 1회차: 2건 중 최상위(d_best) 1건만 발송되고, 두 상품 모두 시세 DB에 기록됨
                sent1 = push_deals.run_toss_deal_pipeline(set(), quota, price_db=db, local_kr_only=True)
                self.assertEqual(sent1, 1)
                self.assertIn("최저가 식품", sent_titles[0])
                self.assertEqual(quota["toss_slot_counts"]["morning"], 1)
                self.assertGreater(quota["last_toss_ts"], 0)
                self.assertEqual(len(db.get_option_price_series("toss:910001:cfg:sku", shipping_type="free", days=7)), 1)
                self.assertEqual(len(db.get_option_price_series("toss:910002:cfg:sku", shipping_type="free", days=7)), 1)

                # 2회차(즉시): 45분 쿨다운으로 송출 0건이지만 관측은 유지
                d_new = _mk_deal(910003, "신규 식품 500g 2개")
                with mock.patch.object(toss_sharelink, "collect_all_toss_deals", return_value=([dict(d_new)], {"jirum": 1})):
                    sent_cool = push_deals.run_toss_deal_pipeline(set(), quota, price_db=db, local_kr_only=True)
                self.assertEqual(sent_cool, 0)
                self.assertEqual(m_link.call_count, 1)
                self.assertEqual(len(db.get_option_price_series("toss:910003:cfg:sku", shipping_type="free", days=7)), 1)

                # 오전 상한(3/3) 도달 + 쿨다운 경과 → 오전 송출 차단
                quota["toss_slot_counts"]["morning"] = 3
                quota["last_toss_ts"] = int(time.time()) - 3600
                sent_cap = push_deals.run_toss_deal_pipeline(set(), quota, price_db=db, local_kr_only=True)
                self.assertEqual(sent_cap, 0)

                # 오후 시간대로 전환되면 오전 상한과 무관하게 1건 발송 허용
                with mock.patch.object(push_deals, "datetime", _FakeAfternoonDt):
                    sent_pm = push_deals.run_toss_deal_pipeline(set(), quota, price_db=db, local_kr_only=True)
                self.assertEqual(sent_pm, 1)
                self.assertEqual(quota["toss_slot_counts"]["afternoon"], 1)

    def test_toss_tiered_rating_cutoffs_and_funnel_reporting(self):
        import price_history as ph

        self.assertEqual(toss_sharelink.toss_min_rating_for_reviews(0), 0.0)
        self.assertEqual(toss_sharelink.toss_min_rating_for_reviews(5), 4.5)
        self.assertEqual(toss_sharelink.toss_min_rating_for_reviews(41), 4.4)
        self.assertEqual(toss_sharelink.toss_min_rating_for_reviews(459), 4.3)
        self.assertEqual(toss_sharelink.toss_min_rating_for_reviews(3784), 4.2)

        def _base(**kw):
            d = {
                "taca_id": 777001,
                "sale_price": 12000,
                "total_price": 12000,
                "shipping_label": "무료배송",
                "unit_info": "개당 1,000원",
                "origin": "아카",
            }
            d.update(kw)
            return d

        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=0, review_score=0.0, is_authorized=True)), (False, "low_review_count"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=0, review_score=0.0, market_verified_cheaper=True)), (True, "verified_market_cheaper"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=5, review_score=4.4)), (False, "low_rating"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=5, review_score=4.8)), (False, "low_review_count"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=28, review_score=4.9, is_authorized=True)), (True, "trusted_brand_signal"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=31, review_score=4.7)), (False, "low_review_count"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=41, review_score=4.1)), (False, "low_rating"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=63, review_score=4.9, category="food")), (True, "community_signal"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=63, review_score=4.9, category="general")), (False, "insufficient_community_proof"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=150, review_score=4.5, category="beauty", views=200)), (True, "community_signal"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=149, review_score=4.5, category="it", views=200)), (False, "insufficient_community_proof"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=200, review_score=4.2, category="general", views=200)), (False, "low_rating"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=266, review_score=4.6, category="general", lowest_price_guaranteed=True)), (True, "toss_lowest_guaranteed"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=459, review_score=4.2)), (False, "low_rating"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=459, review_score=4.3, category="food")), (True, "community_signal"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=3784, review_score=4.1)), (False, "low_rating"))
        self.assertEqual(toss_sharelink.is_toss_deal_eligible(_base(review_count=3784, review_score=4.2, category="living")), (True, "community_signal"))

        today_str = datetime.now(KST).strftime("%Y%m%d")
        funnel = {}
        d_bad = _base(
            deal_id="toss_920001", row_id="j_920001", option_key="toss:920001:cfg:sku",
            product_id="920001", taca_id=920001, mall="toss", source="toss_jirum",
            clean_title="낮은평점 팬츠", short_title="낮은평점 팬츠", shipping_fee=0,
            category="general", review_count=41, review_score=4.1,
        )
        d_good = _base(
            deal_id="toss_920002", row_id="j_920002", option_key="toss:920002:cfg:sku",
            product_id="920002", taca_id=920002, mall="toss", source="toss_jirum",
            clean_title="고평점 화장지", short_title="고평점 화장지", shipping_fee=0,
            category="living", review_count=3784, review_score=4.3,
        )
        with tempfile.TemporaryDirectory() as tmp:
            db = ph.PriceHistoryDB(os.path.join(tmp, "funnel.db"))
            qpath = os.path.join(tmp, "quota.json")
            quota = {"date": today_str, "toss_sent": 0, "toss_night_sent": 0, "last_toss_ts": 0, "toss_slot_counts": {}}
            with mock.patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
                 mock.patch.object(push_deals, "QUOTA_FILE", qpath), \
                 mock.patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 mock.patch.object(push_deals, "published_products", return_value=[]), \
                 mock.patch.object(push_deals, "save_seen"), \
                 mock.patch.object(push_deals, "register_posted_message"), \
                 mock.patch.object(push_deals, "notify_keyword_subscribers"), \
                 mock.patch.object(toss_sharelink, "is_configured", return_value=True), \
                 mock.patch.object(toss_sharelink, "collect_all_toss_deals", return_value=([d_bad, d_good], {"jirum": 2})), \
                 mock.patch.object(toss_sharelink, "enrich_toss_market_basis", side_effect=lambda d: d), \
                 mock.patch.object(toss_sharelink, "create_product_sharelink", return_value={"short_url": "https://toss.shopping/_m/Fun1"}), \
                 mock.patch.object(push_deals, "send_telegram", return_value=True):
                sent = push_deals.run_toss_deal_pipeline(
                    set(), quota, price_db=db, local_kr_only=True, funnel_by_source=funnel
                )
        self.assertEqual(sent, 1)
        self.assertEqual(funnel["toss"]["found"], 2)
        self.assertEqual(funnel["toss"]["new"], 2)
        self.assertEqual(funnel["toss"]["price_ok"], 2)
        self.assertEqual(funnel["toss"]["passed"], 1)
        self.assertEqual(funnel["toss"]["reasons"]["low_rating"], 1)

    def test_ops_snapshot_record_daily_and_compare(self):
        import ops_snapshot
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            snap_file = os.path.join(tmp, "ops_snapshots.jsonl")
            db_file = os.path.join(tmp, "price.db")
            conn = sqlite3.connect(db_file)
            conn.execute("CREATE TABLE price_observations (option_key TEXT)")
            conn.executemany(
                "INSERT INTO price_observations (option_key) VALUES (?)",
                [("pid:1:vid:1",), ("toss:1:cfg:sku",), ("toss:2:cfg:sku",)],
            )
            conn.commit()
            conn.close()

            now1 = datetime(2026, 12, 28, 22, 30, tzinfo=KST)
            now2 = datetime(2026, 12, 28, 23, 15, tzinfo=KST)
            sample_posts_1 = [
                {"posted_at": "2026-12-28T10:00:00+09:00", "caption": "💙 <b>[토스] 팬츠</b>\n⭐4.1 · 리뷰 41건", "items": [{"mall": "toss", "category": "general"}]},
            ]
            sample_posts_2 = [
                {"posted_at": "2026-12-28T20:00:00+09:00", "caption": "💙 <b>[토스] 화장지</b>\n⭐4.6 · 리뷰 500건", "items": [{"mall": "toss", "category": "living"}]},
            ]
            with mock.patch("click_tracker.fetch_channel_member_stats", side_effect=[{"current_count": 172}, {"current_count": 175}]), \
                 mock.patch("click_tracker.fetch_admin_user_stats", return_value={"category_users": 20, "keyword_users": 3, "dm_sent_7d": 500, "dm_blocked_7d": 3}), \
                 mock.patch("click_tracker.fetch_search_budget_status", return_value={"ok": True, "used_60m": 3, "cap": 9, "by_purpose": {"verify": 2}}), \
                 mock.patch("click_tracker.fetch_active_posted_messages", side_effect=[sample_posts_1, sample_posts_2]), \
                 mock.patch("click_tracker.fetch_source_funnel", return_value={"runs": 5, "sources": {"toss": {"found": 10, "passed": 4, "reasons": {"low_rating": 2}}}}), \
                 mock.patch.object(ops_snapshot, "_collect_coupang_metrics", return_value=({"clicks": 10, "orders": 1, "cancels": 0, "gmv": 10000, "commission": 300, "direct_gmv": 10000, "basket_gmv": 0}, {"clicks": 50, "orders": 5, "cancels": 0, "gmv": 50000, "commission": 1500, "direct_gmv": 20000, "basket_gmv": 30000})), \
                 mock.patch.object(ops_snapshot, "_collect_toss_metrics", return_value=({"clicks": 8, "orders": 1, "gmv": 7000, "expected_commission": 350}, {"clicks": 8, "orders": 1, "gmv": 7000, "expected_commission": 350})):
                before = ops_snapshot.record_snapshot(tag="pre_test", snapshot_file=snap_file, price_db_path=db_file, now_dt=now1)
                self.assertFalse(ops_snapshot.record_daily_snapshot_if_due(now_dt=now1, snapshot_file=snap_file, price_db_path=db_file))
                self.assertTrue(ops_snapshot.record_daily_snapshot_if_due(now_dt=now2, snapshot_file=snap_file, price_db_path=db_file))
                self.assertFalse(ops_snapshot.record_daily_snapshot_if_due(now_dt=now2, snapshot_file=snap_file, price_db_path=db_file))

            snaps = ops_snapshot.load_snapshots(snapshot_file=snap_file)
            self.assertEqual(len(snaps), 2)
            after = snaps[-1]
            diff = ops_snapshot.compare_snapshots(before, after)
            self.assertEqual(diff["metrics"]["subscribers"]["delta"], 3.0)
            self.assertEqual(diff["metrics"]["toss_24h_below_43"]["delta"], -1.0)
            txt = ops_snapshot.format_comparison_text(before, after)
            self.assertIn("구독자: 172 -> 175 (+3)", txt)
            self.assertIn("토스 24h 4.3 미만 건수: 1 -> 0 (-1)", txt)

    def test_toss_own_history_tiers_caption_and_reobservation(self):
        import price_history as ph
        import push_deals

        with tempfile.TemporaryDirectory() as tmp:
            db = ph.PriceHistoryDB(os.path.join(tmp, "price.db"))
            now = datetime.now(KST).replace(hour=15, minute=0, second=0, microsecond=0)
            base_deal = {
                "deal_id": "toss_888001",
                "taca_id": 888001,
                "product_id": "888001",
                "mall": "toss",
                "source": "toss_jirum",
                "clean_title": "목우촌 주부9단 프랑크 소시지, 500g, 5개",
                "short_title": "목우촌 프랑크 소시지",
                "sale_price": 20000,
                "shipping_fee": 0,
                "shipping_label": "무료배송",
                "total_price": 20000,
                "unit_info": "개당 4,000원",
                "review_score": 4.8,
                "review_count": 2888,
                "category": "food",
                "deeplink": "https://toss.shopping/_m/OwnTier1",
                "short_url": "https://toss.shopping/_m/OwnTier1",
            }

            # 6일치: 0%, 기준 없음 (7일 하한)
            for d in range(1, 7):
                toss_sharelink.record_toss_price_observation(
                    dict(base_deal, sale_price=24000, total_price=24000), db, now=now - timedelta(days=d)
                )
            r6 = toss_sharelink.attach_toss_own_price_history(base_deal, db, now=now)
            self.assertEqual(r6["own_obs_days"], 0)
            self.assertEqual(r6.get("discount_rate", 0), 0)
            self.assertEqual(r6.get("comparison_label", ""), "")
            cap6, _ = toss_sharelink.format_toss_caption_and_buttons(r6, now_dt=now)
            self.assertIn("💙 <b>[토스] 목우촌 프랑크 소시지", cap6)
            self.assertNotIn("%↓", cap6)

            # 7일째 추가해도 누적 표본 7회(<10회)면 0%
            toss_sharelink.record_toss_price_observation(
                dict(base_deal, sale_price=24000, total_price=24000), db, now=now - timedelta(days=7)
            )
            r7_low = toss_sharelink.attach_toss_own_price_history(base_deal, db, now=now)
            self.assertEqual(r7_low["own_obs_days"], 0)

            # 7~20일치 + 누적 10회 이상(서로 다른 시각): 자체 7일 관측 중앙값
            for d in (1, 2, 3):
                toss_sharelink.record_toss_price_observation(
                    dict(base_deal, sale_price=24000, total_price=24000), db, now=now - timedelta(days=d) + timedelta(minutes=10)
                )
            r7 = toss_sharelink.attach_toss_own_price_history(base_deal, db, now=now)
            self.assertEqual(r7["own_obs_days"], 7)
            self.assertEqual(r7["comparison_label"], "자체 7일 관측 중앙값")
            self.assertEqual(r7["own_short_basis"], "자체 7일 관측")
            self.assertEqual(r7["discount_rate"], 17)
            self.assertEqual(r7["comparison_price"], 24000)
            cap7, _ = toss_sharelink.format_toss_caption_and_buttons(r7, now_dt=now)
            self.assertIn("💙 <b>[토스 · 자체 7일 관측 대비 17%↓]", cap7)
            self.assertIn("📉 <b>자체 7일 관측 중앙값</b> <s>24,000원</s> → <b>20,000원</b> (4,000원 절약 · 17%↓)", cap7)

            # 21일+치: 자체 3주 관측 중앙값
            for d in range(8, 22):
                toss_sharelink.record_toss_price_observation(
                    dict(base_deal, sale_price=24000, total_price=24000), db, now=now - timedelta(days=d)
                )
            r21 = toss_sharelink.attach_toss_own_price_history(base_deal, db, now=now)
            self.assertEqual(r21["own_obs_days"], 21)
            self.assertEqual(r21["comparison_label"], "자체 3주 관측 중앙값")
            self.assertEqual(r21["own_short_basis"], "자체 3주 관측")
            self.assertEqual(r21["discount_rate"], 17)
            cap21, _ = toss_sharelink.format_toss_caption_and_buttons(r21, now_dt=now)
            self.assertIn("💙 <b>[토스 · 자체 3주 관측 대비 17%↓]", cap21)
            self.assertIn("📉 <b>자체 3주 관측 중앙값</b> <s>24,000원</s> → <b>20,000원</b> (4,000원 절약 · 17%↓)", cap21)
            self.assertNotIn("쿠팡", cap21)
            self.assertNotIn("로켓", cap21)
            self.assertNotIn("와우", cap21)

            # save_seen: 레거시 toss_\d+ 정리 + toss_prod_{id}_{YYYYMMDD} 유지
            seen_path = os.path.join(tmp, "seen_deals.json")
            today_s = datetime.now(KST).strftime("%Y%m%d")
            old_s = (datetime.now(KST) - timedelta(days=push_deals.PRODUCT_DEDUP_DAYS + 2)).strftime("%Y%m%d")
            with mock.patch.object(push_deals, "SEEN_FILE", seen_path):
                push_deals.save_seen({
                    "toss_123456",
                    f"toss_prod_888001_{today_s}",
                    f"toss_prod_999002_{old_s}",
                    "jirum_toss_55",
                })
                with open(seen_path, encoding="utf-8") as fh:
                    saved = json.load(fh)
            self.assertNotIn("toss_123456", saved)
            self.assertIn(f"toss_prod_888001_{today_s}", saved)
            self.assertNotIn(f"toss_prod_999002_{old_s}", saved)
            self.assertIn("jirum_toss_55", saved)

            # 파이프라인: 이미 발행된 상품도 재관측 기록은 계속 쌓고, 72h 내 중복 발행만 차단
            seen_set = {"toss_888001"}
            quota = {"toss_sent": 0, "toss_night_sent": 0, "last_toss_ts": 0, "toss_slot_counts": {}}
            reg_items = []
            funnel = {}
            deal_re = dict(base_deal, row_id="jirum_toss_new_row_1", sale_price=19500, total_price=19500)
            reg_cat_items = []
            with mock.patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
                 mock.patch.object(push_deals, "DAILY_MAX_TOSS_DEALS", 10), \
                 mock.patch.object(push_deals, "NIGHT_MAX_TOSS_DEALS", 10), \
                 mock.patch.object(push_deals, "TOSS_MAX_PER_RUN", 2), \
                 mock.patch.object(push_deals, "TOSS_MIN_INTERVAL_MINUTES", 0), \
                 mock.patch.object(push_deals, "TOSS_SLOT_CAPS", {"night": 10, "morning": 10, "afternoon": 10, "evening": 10}), \
                 mock.patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 mock.patch.object(push_deals, "published_products", return_value=[]), \
                 mock.patch.object(push_deals, "save_seen"), \
                 mock.patch.object(push_deals, "save_post_quota"), \
                 mock.patch.object(push_deals, "register_posted_message", side_effect=lambda mid, cid, cap, items, kb, category_items=None: (reg_items.extend(items), reg_cat_items.extend(category_items or []))), \
                 mock.patch.object(push_deals, "notify_keyword_subscribers"), \
                 mock.patch.object(push_deals, "_LAST_SENT_MESSAGE_ID", 1999), \
                 mock.patch.object(toss_sharelink, "is_configured", return_value=True), \
                 mock.patch.object(toss_sharelink, "collect_all_toss_deals", return_value=([deal_re], {"jirum": 1})), \
                 mock.patch.object(toss_sharelink, "enrich_toss_market_basis", side_effect=lambda d: d), \
                 mock.patch.object(toss_sharelink, "create_product_sharelink", return_value={"short_url": "https://toss.shopping/_m/OwnTier2"}), \
                 mock.patch.object(push_deals, "send_telegram", return_value=True):
                sent_first = push_deals.run_toss_deal_pipeline(
                    seen_set, quota, price_db=db, local_kr_only=True, funnel_by_source=funnel
                )
            self.assertEqual(sent_first, 1)
            self.assertTrue(any(k.startswith("toss_prod_888001_") for k in seen_set))
            self.assertEqual(reg_items[0]["comparison_label"], "자체 3주 관측 중앙값")
            self.assertEqual(reg_items[0]["own_obs_days"], 21)
            self.assertEqual(reg_items[0]["own_discount_rate"], 19)
            self.assertEqual(reg_items[0]["comparison_price"], 24000)
            self.assertEqual(len(reg_cat_items), 1)
            self.assertEqual(reg_cat_items[0]["mall"], "toss")
            self.assertEqual(reg_cat_items[0]["photo"], "")

            # 같은 상품이 새 행으로 다시 들어오면 중복 발행은 막히고, 당일 관측 가격은 갱신된다
            deal_re2 = dict(base_deal, row_id="jirum_toss_new_row_2", sale_price=19000, total_price=19000)
            funnel2 = {}
            with mock.patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
                 mock.patch.object(push_deals, "DAILY_MAX_TOSS_DEALS", 10), \
                 mock.patch.object(push_deals, "NIGHT_MAX_TOSS_DEALS", 10), \
                 mock.patch.object(push_deals, "TOSS_MAX_PER_RUN", 2), \
                 mock.patch.object(push_deals, "TOSS_MIN_INTERVAL_MINUTES", 0), \
                 mock.patch.object(push_deals, "TOSS_SLOT_CAPS", {"night": 10, "morning": 10, "afternoon": 10, "evening": 10}), \
                 mock.patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 mock.patch.object(push_deals, "published_products", return_value=[]), \
                 mock.patch.object(push_deals, "save_seen"), \
                 mock.patch.object(push_deals, "save_post_quota"), \
                 mock.patch.object(toss_sharelink, "is_configured", return_value=True), \
                 mock.patch.object(toss_sharelink, "collect_all_toss_deals", return_value=([deal_re2], {"jirum": 1})), \
                 mock.patch.object(toss_sharelink, "enrich_toss_market_basis", side_effect=lambda d: d), \
                 mock.patch.object(push_deals, "send_telegram", return_value=True):
                sent_dup = push_deals.run_toss_deal_pipeline(
                    seen_set, quota, price_db=db, local_kr_only=True, funnel_by_source=funnel2
                )
            self.assertEqual(sent_dup, 0)
            self.assertEqual(funnel2["toss"]["reasons"]["recent_duplicate"], 1)
            today_rows = db.get_option_price_series("toss:888001:cfg:sku", shipping_type="free", days=2)
            self.assertTrue(any(p == 19000 for _, p in today_rows), f"Expected 19000 recorded in {today_rows}")

    def test_ends_today_toss_auto_closes_after_kst_midnight(self):
        import push_deals

        now_kst = datetime.now(KST)
        yesterday_utc = (now_kst - timedelta(days=1)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        today_utc = now_kst.replace(hour=0, minute=5, second=0, microsecond=0).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        if now_kst.hour == 0 and now_kst.minute < 5:
            today_utc = now_kst.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

        yday_post = {
            "message_id": 6001,
            "chat_id": "@HOTpang911",
            "posted_at": yesterday_utc,
            "caption": "💙 <b>[토스] 하루특가 어제 상품</b>\n" + toss_sharelink.TOSS_TOP_DISCLOSURE_HTML + "\n본문",
            "items": [{
                "deal_id": "toss_6001",
                "product_id": "6001",
                "mall": "toss",
                "source": "toss_jirum",
                "source_url": "https://jirum-alarm.com/6001",
                "deeplink": "https://toss.shopping/_m/Yday1",
                "short_title": "어제 상품",
                "sale_price": 9900,
                "ends_today": True,
                "caption_template": "auto-toss-v1",
                "closed": False,
            }],
            "inline_kb": [[{"text": "🛒 토스쇼핑 바로 보기 · 9,900원 ↗", "url": "https://toss.shopping/_m/Yday1", "style": "success"}]],
        }
        today_post = {
            "message_id": 6002,
            "chat_id": "@HOTpang911",
            "posted_at": today_utc,
            "caption": "💙 <b>[토스] 하루특가 오늘 상품</b>\n" + toss_sharelink.TOSS_TOP_DISCLOSURE_HTML + "\n본문",
            "items": [{
                "deal_id": "toss_6002",
                "product_id": "6002",
                "mall": "toss",
                "source": "toss_jirum",
                "source_url": "https://jirum-alarm.com/6002",
                "deeplink": "https://toss.shopping/_m/Today1",
                "short_title": "오늘 상품",
                "sale_price": 10900,
                "ends_today": True,
                "caption_template": "auto-toss-v1",
                "closed": False,
            }],
            "inline_kb": [[{"text": "🛒 토스쇼핑 바로 보기 · 10,900원 ↗", "url": "https://toss.shopping/_m/Today1", "style": "success"}]],
        }
        updated_posts = []
        with mock.patch.object(push_deals, "fetch_active_posted_messages", return_value=[yday_post, today_post]), \
             mock.patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
             mock.patch.object(push_deals, "_is_source_post_closed", return_value=False) as m_closed, \
             mock.patch.object(push_deals, "edit_telegram_text", return_value=True) as m_edit_text, \
             mock.patch.object(push_deals, "edit_telegram_caption"), \
             mock.patch.object(push_deals, "update_posted_message", side_effect=lambda mid, **kw: updated_posts.append((mid, kw.get("all_closed"), kw["items"][0]["closed"])) or True), \
             mock.patch.object(push_deals, "record_post_check_attempt"), \
             mock.patch.dict(os.environ, {"GITHUB_ACTIONS": ""}, clear=False):
            edited = push_deals.check_and_mark_closed_posts(limit=10)
        self.assertEqual(edited, 1)
        m_closed.assert_called_once_with("jirum", "https://jirum-alarm.com/6002", "")
        self.assertEqual(updated_posts, [(6001, True, True)])
        m_edit_text.assert_called_once()
        self.assertTrue(m_edit_text.call_args.args[2].startswith("<b>[마감]</b> "))

    def test_toss_shipping_total_unit_consistency_and_title_price_claim_cleanup(self):
        now = datetime(2026, 12, 30, 18, 0, tzinfo=KST)

        # 1) #1102 경성 모나카 유료배송 -> 헤더/본문/버튼 모두 총액 기준 일치
        monaka = toss_sharelink._build_toss_deal(
            taca_id=127819475,
            source="toss_jirum",
            origin="토스쇼핑",
            clean_title="경성 모나카 꿀밤 찹쌀 40g 18개",
            sale_price=14300,
            shipping_label="배송비 3,000원",
            shipping_fee=3000,
            source_url="https://jirum-alarm.com/products/33914908",
        )
        self.assertIsNotNone(monaka)
        self.assertEqual(monaka["unit_info"], "개당 961원")
        monaka["deeplink"] = "https://toss.shopping/_m/XmfegZqa"
        m_cap, m_kb = toss_sharelink.format_toss_caption_and_buttons(monaka, now_dt=now)
        self.assertIn("총 17,300원 (개당 961원)", m_cap)
        self.assertIn("총 17,300원</b> (상품 14,300원 + 배송비 3,000원)", m_cap)
        self.assertIn("총 17,300원 ↗", m_kb[0][0]["text"])

        # 2) #1028 한돈 300g 유료배송 -> 총 15,900원 (100g당 5,300원) & food
        pork = toss_sharelink._build_toss_deal(
            taca_id=10280001,
            source="toss_jirum",
            origin="토스쇼핑",
            clean_title="동물복지 한돈 뒷다리 찌개용 300g 1개",
            sale_price=10900,
            shipping_label="배송비 5,000원",
            shipping_fee=5000,
            source_url="https://jirum-alarm.com/products/1028",
        )
        self.assertEqual(pork["category"], "food")
        self.assertEqual(pork["unit_info"], "100g당 5,300원")
        pork["deeplink"] = "https://toss.shopping/_m/9nglzhEm"
        p_cap, _ = toss_sharelink.format_toss_caption_and_buttons(pork, now_dt=now)
        self.assertIn("총 15,900원 (100g당 5,300원)", p_cap)

        # 3) #1100 연탄불고기 한번더 7천원대 -> 가격 문구 제거, 공식 상품명 있으면 공식명 우선
        bulgogi_no_meta = toss_sharelink._build_toss_deal(
            taca_id=11000001,
            source="toss_jirum",
            origin="토스쇼핑",
            clean_title="연탄불고기 한번더 7천원대",
            sale_price=19470,
            shipping_label="무료배송",
            shipping_fee=0,
            source_url="https://jirum-alarm.com/products/1100",
        )
        self.assertEqual(bulgogi_no_meta["clean_title"], "연탄불고기")

        bulgogi_with_meta = toss_sharelink._build_toss_deal(
            taca_id=11000002,
            source="toss_jirum",
            origin="토스쇼핑",
            clean_title="연탄불고기 한번더 7천원대",
            sale_price=19470,
            shipping_label="무료배송",
            shipping_fee=0,
            source_url="https://jirum-alarm.com/products/1100",
            meta_fetcher=lambda tid: {"title": "한돈 연탄불고기 250g 4팩"},
        )
        self.assertEqual(bulgogi_with_meta["clean_title"], "한돈 연탄불고기 250g 4팩")

        # 4) 판매자 문구·가격 표현만 남은 빈 제목만 차단
        empty_deal = toss_sharelink._build_toss_deal(
            taca_id=11000003,
            source="toss_jirum",
            origin="토스쇼핑",
            clean_title="함께해서 즐거워지는곳 - 시티 - 초특가 7천원대",
            sale_price=19470,
            shipping_label="무료배송",
            shipping_fee=0,
            source_url="https://jirum-alarm.com/products/1100",
        )
        self.assertIsNone(empty_deal)

        # 5) #1175 사료측정저울 -> 단가 제거 & living & #1103 던킨 short_title 보존
        scale = toss_sharelink._build_toss_deal(
            taca_id=206931073,
            source="toss_whatdeal",
            origin="토스쇼핑",
            clean_title="그라모 사료측정저울, 블랙, 3kg, K83, 1개",
            sale_price=6900,
            shipping_label="무료배송",
            shipping_fee=0,
            source_url="https://whatdeal.kr/share/toss_194652013",
        )
        self.assertEqual(scale["unit_info"], "")
        self.assertEqual(scale["category"], "living")

        dunkin = toss_sharelink._build_toss_deal(
            taca_id=699641613,
            source="toss_jirum",
            origin="토스쇼핑",
            clean_title="던킨도너츠 미니도넛 딸기 듬뿍 2봉 + 블루베리 듬뿍 1봉 1세트",
            sale_price=15900,
            shipping_label="무료배송",
            shipping_fee=0,
            source_url="https://jirum-alarm.com/products/39102512",
        )
        self.assertEqual(dunkin["unit_info"], "1봉당 5,300원")
        for token in ("딸기", "2봉", "블루베리", "1봉"):
            self.assertIn(token, dunkin["short_title"], dunkin["short_title"])

    def test_official_title_unit_kept_rejected_seen_and_ops_snapshot_mapping(self):
        import ops_snapshot
        import price_history as ph
        import push_deals

        # 1) clean_title에 규격이 없고 official_title에만 규격이 있어도 원문 캡션과 deal 모두 단가 유지
        d_off = toss_sharelink._build_toss_deal(
            taca_id=19990001,
            source="toss_jirum",
            origin="토스쇼핑",
            clean_title="맛있는 간식 특가",
            sale_price=12900,
            shipping_label="무료배송",
            shipping_fee=0,
            source_url="https://jirum-alarm.com/19990001",
            meta_fetcher=lambda tid: {"title": "맛있는 간식 2봉"},
        )
        self.assertEqual(d_off["unit_info"], "1봉당 6,450원")
        d_off["deeplink"] = "https://toss.shopping/_m/OffUnit1"
        cap_off, _ = toss_sharelink.format_toss_caption_and_buttons(d_off, now_dt=datetime(2026, 12, 30, 19, 0, tzinfo=KST))
        self.assertIn("1봉당 6,450원", cap_off)
        self.assertEqual(d_off["unit_info"], "1봉당 6,450원")

        # 2) 유료배송 자체 관측 중앙값 비교 시 헤더·본문 own_line 모두 총액 기준 표기
        d_own_paid = dict(
            d_off,
            sale_price=10000,
            shipping_fee=3000,
            shipping_label="배송비 3,000원",
            own_obs_days=7,
            own_median_price=16000,
            own_discount_rate=19,
            own_comparison_label="자체 7일 관측 중앙값",
            own_short_basis="자체 7일 관측",
        )
        cap_op, _ = toss_sharelink.format_toss_caption_and_buttons(d_own_paid, now_dt=datetime(2026, 12, 30, 19, 0, tzinfo=KST))
        self.assertIn("총 13,000원", cap_op)
        self.assertIn("3,000원 절약", cap_op)

        # 3) 탈락 후보 row_id는 seen에 기록되어 다음 회차 재조회 방지
        seen_set = set()
        quota = {"toss_sent": 0, "toss_night_sent": 0, "last_toss_ts": 0, "toss_slot_counts": {}}
        bad_deal = {
            "deal_id": "toss_988881",
            "row_id": "dealbago_toss_bad1",
            "option_key": "toss:988881:cfg:sku",
            "product_id": "988881",
            "taca_id": 988881,
            "mall": "toss",
            "source": "toss_dealbago",
            "clean_title": "저평점 상품 1개",
            "short_title": "저평점 상품",
            "sale_price": 10000,
            "shipping_fee": 0,
            "total_price": 10000,
            "shipping_label": "무료배송",
            "category": "general",
            "review_score": 3.5,
            "review_count": 100,
        }
        with tempfile.TemporaryDirectory() as tmp:
            db = ph.PriceHistoryDB(os.path.join(tmp, "rej.db"))
            with mock.patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
                 mock.patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 mock.patch.object(push_deals, "published_products", return_value=[]), \
                 mock.patch.object(push_deals, "save_seen") as m_save, \
                 mock.patch.object(toss_sharelink, "is_configured", return_value=True), \
                 mock.patch.object(toss_sharelink, "collect_all_toss_deals", return_value=([bad_deal], {"dealbago": 1})), \
                 mock.patch.object(toss_sharelink, "enrich_toss_market_basis", side_effect=lambda d: d):
                push_deals.run_toss_deal_pipeline(seen_set, quota, price_db=db, local_kr_only=True)
        self.assertIn("dealbago_toss_bad1", seen_set)
        m_save.assert_called_once()

        # 4) ops_snapshot: Worker 키(today_net, history, bot_users, posts_7d) 매핑 검증
        with tempfile.TemporaryDirectory() as tmp:
            snap_file = os.path.join(tmp, "ops.jsonl")
            db_file = os.path.join(tmp, "p.db")
            with mock.patch("click_tracker.fetch_channel_member_stats", return_value={
                "count": 179, "today_net": 2,
                "history": [{"kst_date": "2026-12-24", "start_count": 172}, {"kst_date": "2026-12-30", "start_count": 177}],
            }), \
                 mock.patch("click_tracker.fetch_admin_user_stats", return_value={
                     "bot_users": 54, "category_users": 22, "keyword_users": 3,
                     "dm_7d": {"sent_7d": 620, "blocked_7d": 1},
                     "posts_7d": {"posts": 231, "closed_posts": 12},
                 }), \
                 mock.patch("click_tracker.fetch_search_budget_status", return_value={"ok": True, "used_60m": 3, "cap": 9, "by_purpose": {}}), \
                 mock.patch("click_tracker.fetch_active_posted_messages", return_value=[]), \
                 mock.patch("click_tracker.fetch_source_funnel", return_value={"runs": 1, "sources": {}}), \
                 mock.patch.object(ops_snapshot, "_collect_coupang_metrics", return_value=({}, {})), \
                 mock.patch.object(ops_snapshot, "_collect_toss_metrics", return_value=({}, {})):
                snap = ops_snapshot.collect_snapshot(tag="map_check", price_db_path=db_file)
            self.assertEqual(snap["channel"]["delta_24h"], 2)
            self.assertEqual(snap["channel"]["delta_7d"], 7)
            self.assertEqual(snap["users_dm"]["total_users"], 54)
            self.assertEqual(snap["posts_7d"]["total"], 231)
            self.assertEqual(snap["posts_7d"]["closed"], 12)
            self.assertIsInstance(snap["config"]["ENABLE_TOSS_DEALS"], bool)

    def test_jirum_home_priority_curation_cap_reject_out_ohmyget_v2_and_dealbago_seen(self):
        # 1) 지름알림: 홈(/) 우선 수집 + seen 제외 + /curation/toss 상한으로 /trending/hot 고갈 방지
        curation_html = "".join(
            f'<a href="/products/{200 + i}">큐레이션 상품 {i} 토스 · 토스쇼핑 · 10분 전 12,000원</a>'
            for i in range(10)
        )
        home_html = (
            '<a href="/products/101">선착순특가 이미본 하루만 상품 토스쇼핑 하루만 9,900원</a>'
            '<a href="/products/102">선착순특가 새 하루만 상품 500g 토스쇼핑 하루만 10,900원</a>'
        )
        hot_html = '<a href="/products/301">인기 토스 상품 1kg 토스 · 뽐뿌 · 15분 전 15,900원</a>'
        pages = {
            "https://jirum-alarm.com/": home_html,
            "https://jirum-alarm.com/curation/toss": curation_html,
            "https://jirum-alarm.com/trending/hot": hot_html,
        }
        cands = toss_sharelink.collect_jirum_toss_candidates(
            lambda u: pages.get(u, ""),
            max_items=6,
            seen={"jirum_toss_101", "jirum_toss_200"},
        )
        ids = [c["id"] for c in cands]
        self.assertEqual(ids[0], "jirum_toss_102")
        self.assertNotIn("jirum_toss_101", ids)
        self.assertNotIn("jirum_toss_200", ids)
        self.assertEqual(len([x for x in ids if x.startswith("jirum_toss_2")]), 3)
        self.assertIn("jirum_toss_301", ids)

        # 2) 지름알림 상세 reject_out: 배송비 누락/이미지 금지는 기록, 네트워크 오류/taca_id 누락은 미기록
        no_ship_html = (
            '<script type="application/ld+json">{"@type":"Product","name":"배송누락 상품","offers":{"price":"13650","availability":"https://schema.org/InStock"}}</script>'
            '<a href="https://toss.shopping/t/316452919">구매</a>'
        )
        ban_html = "<div>이미지 사용 금지</div>"
        no_taca_html = (
            '<script type="application/ld+json">{"@type":"Product","name":"링크없음 상품","offers":{"price":"13650","availability":"https://schema.org/InStock"}}</script>'
        )
        rejs = set()
        self.assertIsNone(toss_sharelink.parse_jirum_toss_detail(
            {"id": "jirum_toss_noship", "link": "https://jirum-alarm.com/products/1"},
            lambda u: no_ship_html,
            reject_out=rejs,
        ))
        self.assertIsNone(toss_sharelink.parse_jirum_toss_detail(
            {"id": "jirum_toss_ban", "link": "https://jirum-alarm.com/products/2"},
            lambda u: ban_html,
            reject_out=rejs,
        ))
        self.assertIsNone(toss_sharelink.parse_jirum_toss_detail(
            {"id": "jirum_toss_notaca", "link": "https://jirum-alarm.com/products/3"},
            lambda u: no_taca_html,
            reject_out=rejs,
        ))
        self.assertIsNone(toss_sharelink.parse_jirum_toss_detail(
            {"id": "jirum_toss_err", "link": "https://jirum-alarm.com/products/4"},
            lambda u: (_ for _ in ()).throw(RuntimeError("timeout")),
            reject_out=rejs,
        ))
        self.assertEqual(rejs, {"jirum_toss_noship", "jirum_toss_ban"})

        # 3) 신형 오마이겟 <article data-deal-id="toss-deal-N"> + embedded JSON 파싱·freshness·seen·호스트 가드
        now_dt = datetime(2026, 12, 30, 14, 0, tzinfo=timezone.utc)
        fresh_meta = json.dumps({
            "id": "toss-deal-1",
            "title": "새 파자마 세트 FREE 1개",
            "mall_name": "토스쇼핑",
            "price_label": "9,890원",
            "thumbnail_url": "https://shopping.toss.im/live/product/123/a.jpeg",
            "go_url": "/go/toss-deal-1",
            "posted_at": "2026-12-30T13:30:00.000Z",
        }, ensure_ascii=False).replace('"', "&#34;")
        stale_meta = json.dumps({
            "id": "toss-deal-2",
            "title": "오래된 파자마 세트",
            "mall_name": "토스쇼핑",
            "price_label": "8,890원",
            "go_url": "/go/toss-deal-2",
            "posted_at": "2026-12-30T01:00:00.000Z",
        }, ensure_ascii=False).replace('"', "&#34;")
        omg_v2 = (
            f'<article data-deal-id="toss-deal-1" data-meta="{fresh_meta}">'
            '<a href="/go/toss-deal-1">무료배송</a></article>'
            f'<article data-deal-id="toss-deal-2" data-meta="{stale_meta}">'
            '<a href="/go/toss-deal-2">무료배송</a></article>'
        )
        go_calls = []

        def fake_go(u):
            go_calls.append(u)
            return "https://toss.shopping/_m/XRvOTxTt"

        deals = toss_sharelink.collect_ohmyget_toss_candidates(
            lambda u: omg_v2,
            now=now_dt,
            go_resolver=fake_go,
            resolver=lambda u: 26681571,
            meta_fetcher=lambda tid: {"review_count": 100, "review_score": 4.8},
        )
        self.assertEqual(go_calls, ["https://ohmyget.com/go/toss-deal-1"])
        self.assertEqual(len(deals), 1)
        self.assertEqual(deals[0]["taca_id"], 26681571)
        self.assertNotIn("toss-deal-1", deals[0]["row_id"])
        self.assertEqual(deals[0]["img_url"], "https://shopping.toss.im/live/product/123/a.jpeg")

        # 이미 본 content-based row_id는 /go/ 호출 없이 건너뛴다.
        go_calls.clear()
        deals_dup = toss_sharelink.collect_ohmyget_toss_candidates(
            lambda u: omg_v2,
            now=now_dt,
            seen={deals[0]["row_id"]},
            go_resolver=fake_go,
            resolver=lambda u: 26681571,
        )
        self.assertEqual(deals_dup, [])
        self.assertEqual(go_calls, [])
        self.assertIsNone(toss_sharelink._resolve_ohmyget_go_redirect("https://evil.example/go/toss-deal-1"))

        # 4) 딜바고 seen 제외로 뒤쪽 신규 항목 수집
        db_html = (
            '<a href="/deal/1">토스쇼핑 뽐뿌 무료배송 이미본1 10,000원</a>'
            '<a href="/deal/2">토스쇼핑 뽐뿌 무료배송 이미본2 11,000원</a>'
            '<a href="/deal/3">토스쇼핑 뽐뿌 무료배송 새딜 12,000원</a>'
        )
        db_rows = toss_sharelink.collect_dealbago_toss_candidates(
            lambda u: db_html,
            extra_paths=("/digital",),
            max_items=1,
            seen={"dealbago_toss_1", "dealbago_toss_2"},
        )
        self.assertEqual([r["id"] for r in db_rows], ["dealbago_toss_3"])

        # 5) run_toss_deal_pipeline이 detail_rejects를 seen에 저장한다.
        import price_history as ph
        seen_set = set()
        quota = {"toss_sent": 0, "toss_night_sent": 0, "last_toss_ts": 0, "toss_slot_counts": {}}
        def fake_collect(*args, **kwargs):
            kwargs["rejected_row_ids"].add("jirum_toss_dead99")
            return [], {"jirum": 0}
        with tempfile.TemporaryDirectory() as tmp:
            db = ph.PriceHistoryDB(os.path.join(tmp, "rj.db"))
            with mock.patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
                 mock.patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 mock.patch.object(push_deals, "published_products", return_value=[]), \
                 mock.patch.object(push_deals, "save_seen") as m_save, \
                 mock.patch.object(toss_sharelink, "is_configured", return_value=True), \
                 mock.patch.object(toss_sharelink, "collect_all_toss_deals", side_effect=fake_collect):
                push_deals.run_toss_deal_pipeline(seen_set, quota, price_db=db, local_kr_only=True)
        self.assertIn("jirum_toss_dead99", seen_set)
        m_save.assert_called_once()

    def test_naver_and_enuri_market_pack_range_shipping_and_budget_helpers(self):
        import enuri_market
        import naver_market

        naver_market.reset_run_state()
        enuri_market.reset_run_state()

        # 1) naver_market: 마리/과/캡슐/켤레/장/통 + trailing 1개/1박스 무시 + 범위/다중옵션 차단
        self.assertEqual(naver_market._extract_pack_signature("메이지 얀얀 초콜릿맛 10개입 500g 1개"), (10, ("g", 500.0)))
        self.assertEqual(naver_market._extract_pack_signature("국내산 계혁명 염지 옛날통닭 600g 4마리"), (4, ("g", 600.0)))
        self.assertEqual(naver_market._extract_pack_signature("유한메디카 비타민D엔 60캡슐 6개"), (6, None))
        self.assertEqual(naver_market._extract_pack_signature("제주산 햇 콜라비 특품 10kg 30과 1박스"), (30, ("g", 10000.0)))
        self.assertEqual(naver_market._extract_pack_signature("양말 5켤레"), (5, None))
        self.assertEqual(naver_market._extract_pack_signature("물티슈 100장 10통"), (10, None))

        self.assertFalse(
            naver_market._items_compatible(
                "국내산 계혁명 염지 옛날통닭 600g 4마리",
                "소소락 에어프라이어 로스트 옛날통닭 600g 2마리/4마리/윙봉800g 선택",
            )
        )
        self.assertFalse(
            naver_market._items_compatible(
                "제주산 햇 콜라비 특품 10kg 1박스",
                "제주 콜라비 특품 보라색 무 2~10kg",
            )
        )
        self.assertTrue(
            naver_market._items_compatible(
                "비비고 사골곰탕 500g 18봉",
                "비비고 사골곰탕 500g 18개 진한 국물",
            )
        )

        # 2) 예산 분리(reserve_toss_budget / reset_run_budget) — 쿠팡 소진 후에도 토스 예산 보장 + 429 차단 유지
        naver_market._CALLS_THIS_RUN = naver_market.MAX_CALLS_PER_RUN
        self.assertEqual(naver_market.reserve_toss_budget(8), 8)
        self.assertEqual(naver_market._CALL_BUDGET, naver_market.MAX_CALLS_PER_RUN + 8)
        naver_market._RATE_LIMITED = True
        self.assertEqual(
            naver_market.query_naver_market("테스트 500g 2개", 10000, fetch=lambda q: (200, {"items": []})),
            {},
        )
        naver_market.reset_run_budget(5)
        self.assertEqual(naver_market._CALLS_THIS_RUN, 0)
        self.assertTrue(naver_market._RATE_LIMITED)
        naver_market.reset_run_state()

        # 3) enuri_market: 2건일 때 중앙값 앵커 + 배송비 포함 총액 버퍼 + 예산 헬퍼
        flight_2 = json.dumps({
            "initProductList": {
                "items": [
                    {"id": "1", "type": "normal", "name": "비비고 사골곰탕 500g 18개", "priceInfo": {"price": "10000"}, "mallCount": 1},
                    {"id": "2", "type": "normal", "name": "비비고 사골곰탕 500g 18봉", "priceInfo": {"price": "14000"}, "mallCount": 1},
                ]
            }
        }, ensure_ascii=False)
        enc = json.dumps(flight_2, ensure_ascii=False)[1:-1]
        enuri_html = f'<script>self.__next_f.push([1,"{enc}"])</script>'

        # 중앙값 12,000원 기준 * 1.05 = 12,600원 + 배송 버퍼 3,000원 = 15,600원
        res_ship_ok = enuri_market.query_enuri_market(
            "비비고 사골곰탕 500g 18봉",
            14900,
            shipping_fee=0,
            shipping_included_total=True,
            fetch=lambda q: (200, enuri_html),
        )
        self.assertEqual(res_ship_ok["enuri_median_price"], 12000)
        self.assertFalse(res_ship_ok["is_fake_discount"])

        res_ship_over = enuri_market.query_enuri_market(
            "비비고 사골곰탕 500g 18봉",
            16500,
            shipping_fee=0,
            shipping_included_total=True,
            fetch=lambda q: (200, enuri_html),
        )
        self.assertTrue(res_ship_over["is_fake_discount"])

        enuri_market._CALLS_THIS_RUN = enuri_market.MAX_CALLS_PER_RUN
        self.assertEqual(enuri_market.reserve_toss_budget(6), 6)
        enuri_market.reset_run_budget(4)
        self.assertEqual(enuri_market._CALLS_THIS_RUN, 0)
        enuri_market.reset_run_state()

    def test_toss_url_unwrap_ohmyget_720m_ssr_guard_and_ppomppu_board_filter(self):
        import base64

        # 1) s.ppomppu.co.kr base64 target= unwrap 및 get.toss.im / supertoss.page.link 스캔
        raw_target = "https://toss.shopping/t/555666777?k=abc"
        b64 = base64.b64encode(raw_target.encode("utf-8")).decode("ascii")
        s_url = f"https://s.ppomppu.co.kr/?idno=ppomppu_123&target={b64}"
        self.assertEqual(toss_sharelink.extract_toss_taca_id(s_url), 555666777)
        self.assertTrue(toss_sharelink._TOSS_LINK_SCAN_RE.search("https://get.toss.im/x/abc123"))
        self.assertTrue(toss_sharelink._TOSS_LINK_SCAN_RE.search("https://supertoss.page.link/abcDEF"))

        # 2) Ohmyget v2: 340분 경과 배치 카드도 SSR 실존 확인 시 통과, SSR 실패 시 차단
        now_dt = datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)
        batch_meta = json.dumps({
            "id": "toss-deal-10",
            "title": "배치 파자마 세트 FREE 1개",
            "mall_name": "토스쇼핑",
            "price_label": "9,890원",
            "go_url": "/go/toss-deal-10",
            "posted_at": "2026-12-30T09:20:00.000Z",
        }, ensure_ascii=False).replace('"', "&#34;")
        omg_html = f'<article data-deal-id="toss-deal-10" data-meta="{batch_meta}"><a href="/go/toss-deal-10">무료배송</a></article>'
        ok_deals = toss_sharelink.collect_ohmyget_toss_candidates(
            lambda u: omg_html,
            now=now_dt,
            go_resolver=lambda u: "https://toss.shopping/_m/Batch1",
            resolver=lambda u: 991100,
            meta_fetcher=lambda tid: {"taca_id": tid, "title": "배치 파자마 세트", "review_count": 80, "review_score": 4.7},
        )
        self.assertEqual(len(ok_deals), 1)
        dead_deals = toss_sharelink.collect_ohmyget_toss_candidates(
            lambda u: omg_html,
            now=now_dt,
            go_resolver=lambda u: "https://toss.shopping/_m/Batch1",
            resolver=lambda u: 991100,
            meta_fetcher=lambda tid: {},
        )
        self.assertEqual(dead_deals, [])

        # 3) 뽐뿌 zboard 목록: pmarket/social 차단 + id=ppomppu 통과 + seen 제외 + s.ppomppu.co.kr 상세 복원
        now_kst = datetime(2026, 12, 31, 0, 30, tzinfo=KST)
        board_html = (
            '<table>'
            '<tr class="baseList"><td><a class="baseList-title" href="view.php?id=pmarket&amp;no=304949">[토스] 광고 묶음 10,000원 무료</a></td><td>00:10:00</td></tr>'
            '<tr class="baseList"><td><a class="baseList-title" href="view.php?id=social&amp;no=51467">[토스] 50퍼 쿠폰 잡담</a></td><td>00:15:00</td></tr>'
            '<tr class="baseList"><td><a class="baseList-title" href="view.php?id=ppomppu&amp;no=759900">[토스] 이미본 딜 9,900원 무료</a></td><td>00:20:00</td></tr>'
            '<tr class="baseList"><td><a class="baseList-title" href="view.php?id=ppomppu&amp;no=759901">[토스] 새 딜 12,000원 무료</a></td><td>00:25:00</td></tr>'
            '<tr class="baseList"><td><a class="baseList-title" href="view.php?id=ppomppu&amp;no=759800">[토스] 어제 딜 12,000원 무료</a></td><td>26/12/29</td></tr>'
            '</table>'
        )
        cands = toss_sharelink.collect_ppomppu_toss_candidates(
            lambda u: board_html,
            seen={"ppomppu_toss_759900"},
            now=now_kst,
        )
        self.assertEqual([c["id"] for c in cands], ["ppomppu_toss_759901"])
        detail_html = f'<div class="board-contents">12,000원 무료배송 <a href="{s_url}">바로가기</a></div>'
        parsed = toss_sharelink.parse_ppomppu_toss_detail(cands[0], lambda u: detail_html)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["taca_id"], 555666777)

        # 4) dealbago reject_out 기록 확인
        rejs = set()
        self.assertIsNone(toss_sharelink.parse_dealbago_toss_detail(
            {"id": "dealbago_toss_999", "link": "https://dealbago.com/deal/999", "label": "토스 상품 9,900원"},
            lambda u: '<h1>토스 상품</h1><a href="https://toss.shopping/t/12345">구매</a>',
            reject_out=rejs,
        ))
        self.assertEqual(rejs, {"dealbago_toss_999"})

    def test_etoland_dogdrip_dealbago_oracle_and_lowest_trusted_badge(self):
        # 1) 이토랜드 BEST 10 RSC 모음글: 사이드바 URL은 무시하고 RSC <li> 안의 배송비 포함 항목만 추출
        roundup_html_chunk = (
            '<ul>'
            '<li><span>▶ 1위 비비고 사골곰탕, 500g, 18봉 18,620원</span> (배송비 포함 가격) '
            '(32,900원 43% 할인)<br><a href="https://toss.shopping/t/11878721">https://toss.shopping/t/11878721</a></li>'
            '<li><span>▶ 2위 배송미기재 상품, 1kg 9,900원</span><br>'
            '<a href="https://toss.shopping/t/22222222">https://toss.shopping/t/22222222</a></li>'
            '</ul>'
        )
        rsc_esc = json.dumps(roundup_html_chunk, ensure_ascii=False)[1:-1]
        etoland_list = (
            '<a href="/b/hotdeal/view/오늘의-토스쇼핑-핫딜-best-10-12월-30일-9699683">'
            '오늘의 토스쇼핑 핫딜 BEST 10 (12월 30일)</a>'
        )
        etoland_detail = (
            '<aside><a href="https://toss.shopping/t/99999999">사이드바 누수 상품 5,000원 무료배송</a></aside>'
            f'<script>self.__next_f.push([1,"{rsc_esc}"])</script>'
        )
        eto_cands = toss_sharelink.collect_etoland_toss_candidates(lambda u: etoland_list)
        self.assertEqual(len(eto_cands), 1)
        self.assertTrue(eto_cands[0]["is_roundup"])
        eto_deals = toss_sharelink.parse_etoland_toss_deals(eto_cands[0], lambda u: etoland_detail)
        self.assertEqual([d["taca_id"] for d in eto_deals], [11878721])
        self.assertEqual(eto_deals[0]["shipping_label"], "배송비 포함")
        self.assertEqual(eto_deals[0]["shipping_fee"], 0)
        self.assertEqual(eto_deals[0]["discount_rate"], 0)

        # 이토랜드 단건: wrId 일치 행만 사용 (사이드바 99999999 무시)
        eto_single_list = '<a href="/b/hotdeal/view/토스-물티슈-10팩-8900원-무료배송-777888">토스 물티슈 10팩 8,900원 무료배송</a>'
        eto_single_detail = (
            '<aside><a href="https://toss.shopping/t/99999999">사이드바</a></aside>'
            '<main><div><a href="/link/hotdeal?wrId=777888">https://toss.shopping/t/44455566</a><span>무료배송</span></div></main>'
        )
        s_cands = toss_sharelink.collect_etoland_toss_candidates(lambda u: eto_single_list)
        s_deals = toss_sharelink.parse_etoland_toss_deals(s_cands[0], lambda u: eto_single_detail)
        self.assertEqual([d["taca_id"] for d in s_deals], [44455566])

        # 2) 개드립: ul.ed.list > li + table.ed.extra-value (사이드바 누수 무시)
        dd_list = (
            '<ul class="ed list"><li>'
            '<a class="ed title-link" data-document-srl="741879483" href="https://www.dogdrip.net/741879483">'
            '[토스] 좋은느낌 유기농순면 울트라날개 16매 6팩 22,410원 (무료)</a>'
            '<span>10 분 전</span></li></ul>'
        )
        dd_detail = (
            '<aside><a href="https://toss.shopping/t/88888888">사이드바</a></aside>'
            '<table class="ed extra-value">'
            '<tr><td>링크</td><td>https://toss.shopping/t/12919259</td></tr>'
            '<tr><td>쇼핑몰</td><td>토스</td></tr>'
            '<tr><td>상품명</td><td>좋은느낌 유기농순면 울트라날개 16매 6팩</td></tr>'
            '<tr><td>가격</td><td>22,410 원</td></tr>'
            '<tr><td>배송비</td><td>무료</td></tr>'
            '</table><div class="xe_content">핫딜입니다</div>'
        )
        dd_cands = toss_sharelink.collect_dogdrip_toss_candidates(lambda u: dd_list)
        self.assertEqual([c["id"] for c in dd_cands], ["dogdrip_toss_741879483"])
        dd_deal = toss_sharelink.parse_dogdrip_toss_detail(dd_cands[0], lambda u: dd_detail)
        self.assertIsNotNone(dd_deal)
        self.assertEqual(dd_deal["taca_id"], 12919259)
        self.assertEqual(dd_deal["sale_price"], 22410)
        self.assertEqual(dd_deal["shipping_label"], "무료배송")

        # 3) 통합 수집기 12개 소스 검증 (etoland + dogdrip 포함, 기본 max_deals=20)
        pages_12 = {
            "https://etoland.co.kr/b/hotdeal/list": etoland_list,
            eto_cands[0]["link"]: etoland_detail,
            "https://www.dogdrip.net/hotdeal": dd_list,
            "https://www.dogdrip.net/741879483": dd_detail,
        }
        deals_12, counts_12 = toss_sharelink.collect_all_toss_deals(
            lambda u: pages_12.get(u, ""),
            meta_fetcher=lambda tid: {"review_count": 100, "review_score": 4.8},
        )
        self.assertEqual(counts_12["etoland"], 1)
        self.assertEqual(counts_12["dogdrip"], 1)
        self.assertEqual(sorted(d["taca_id"] for d in deals_12), [11878721, 12919259])

        # 4) 딜바고 /toss/{taca_id} 50일 이력 오라클: 호출 상한(4회) + 배송 검증 딜만 통과 신호(외부 % 미기재)
        now_utc = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
        hist_rows = [
            {"price": 20000, "observedAt": (now_utc - timedelta(days=i)).isoformat().replace("+00:00", "Z")}
            for i in range(1, 15)
        ]
        hist_rows.append({"price": 15900, "observedAt": now_utc.isoformat().replace("+00:00", "Z")})
        hist_payload = json.dumps({"history": hist_rows}, ensure_ascii=False)
        hist_esc = json.dumps(hist_payload, ensure_ascii=False)[1:-1]
        db_toss_html = f'<script>self.__next_f.push([1,"{hist_esc}"])</script>'

        toss_sharelink.reset_run_state()
        call_cnt = {"n": 0}

        def fake_db_fetch(u):
            call_cnt["n"] += 1
            return 200, db_toss_html

        h = toss_sharelink.fetch_dealbago_toss_history(11878721, fetch=fake_db_fetch, now=now_utc)
        self.assertEqual(h["point_count"], 15)
        self.assertEqual(h["min_30d"], 15900)
        for tid in (201, 202, 203, 204):
            toss_sharelink.fetch_dealbago_toss_history(tid, fetch=fake_db_fetch, now=now_utc)
        self.assertEqual(call_cnt["n"], toss_sharelink.DEALBAGO_TOSS_HISTORY_MAX_CALLS_PER_RUN)

        enriched = toss_sharelink.enrich_toss_market_basis(
            {
                "taca_id": 11878721,
                "clean_title": "비비고 깊은사골곰탕 500g 18봉",
                "sale_price": 15900,
                "shipping_fee": 0,
                "total_price": 15900,
                "shipping_label": "무료배송",
            },
            enuri_query=lambda t, p: {},
            naver_query=lambda t, p: {},
            dealbago_history_query=lambda tid: h,
        )
        self.assertTrue(enriched["market_verified_cheaper"])
        self.assertTrue(enriched["dealbago_oracle_verified"])
        self.assertEqual(enriched["discount_rate"], 0)
        self.assertEqual(enriched["orig_price"], 0)
        self.assertEqual(enriched["comparison_label"], "")

        # 배송 미검증 딜은 딜바고 이력 오라클을 호출하지 않음
        no_ship_deal = {
            "taca_id": 11878721,
            "clean_title": "비비고 깊은사골곰탕 500g 18봉",
            "sale_price": 15900,
            "shipping_fee": 0,
            "total_price": 15900,
            "shipping_label": "",
        }
        oracle_called = []
        enriched_no_ship = toss_sharelink.enrich_toss_market_basis(
            no_ship_deal,
            enuri_query=lambda t, p: {},
            naver_query=lambda t, p: {},
            dealbago_history_query=lambda tid: oracle_called.append(tid) or h,
        )
        self.assertEqual(oracle_called, [])
        self.assertFalse(enriched_no_ship["market_verified_cheaper"])

        # 5) lowest_price_guaranteed + (is_authorized or is_best_seller) when rating absent or >=4.5; keep low_rating strict
        base_lpg = {
            "taca_id": 2786436093,
            "sale_price": 9320,
            "total_price": 9320,
            "shipping_label": "무료배송",
            "lowest_price_guaranteed": True,
            "is_authorized": True,
            "category": "food",
        }
        self.assertEqual(
            toss_sharelink.is_toss_deal_eligible(dict(base_lpg, review_count=0, review_score=0.0)),
            (True, "toss_lowest_trusted_badge"),
        )
        self.assertEqual(
            toss_sharelink.is_toss_deal_eligible(dict(base_lpg, review_count=3, review_score=4.8)),
            (True, "toss_lowest_trusted_badge"),
        )
        self.assertEqual(
            toss_sharelink.is_toss_deal_eligible(dict(base_lpg, review_count=3, review_score=4.4)),
            (False, "low_rating"),
        )
        self.assertEqual(
            toss_sharelink.is_toss_deal_eligible(dict(base_lpg, is_authorized=False, is_best_seller=False, review_count=1, review_score=5.0)),
            (False, "low_review_count"),
        )

    def test_etoland_card_title_cleanup_matches_live_1210(self):
        dirty = "국내산 행복한 도라지배즙, 80ml, 100포 ( 1 ) 23,900원 · 토스 · 무료배송 식품 | 20분전 | 토스쇼핑 | 0 | 26"
        self.assertEqual(
            toss_sharelink._clean_etoland_card_title(dirty),
            "국내산 행복한 도라지배즙, 80ml, 100포",
        )
        slug = "국내산-행복한-도라지배즙-9701616"
        list_html = f'<a href="/b/hotdeal/view/{slug}">{dirty}</a>'
        rows = toss_sharelink.collect_etoland_toss_candidates(lambda u: list_html)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "국내산 행복한 도라지배즙, 80ml, 100포")
        self.assertIn("무료배송", rows[0]["label"])

        detail_html = (
            '<div class="board-view-content">23,900원 무료배송 '
            '<a href="https://toss.shopping/t/9990001">토스</a></div>'
        )
        deal = toss_sharelink.parse_etoland_toss_detail(
            rows[0],
            lambda u: detail_html,
            meta_fetcher=lambda tid: {"review_count": 100, "review_score": 4.8},
        )
        self.assertIsNotNone(deal)
        self.assertEqual(deal["clean_title"], "국내산 행복한 도라지배즙, 80ml, 100포")

        # 메타 보강 시 title에 가격/시각 잡음이 섞여 있으면 Toss 공식 SSR 제목으로 교체한다.
        built = toss_sharelink._build_toss_deal(
            taca_id=9990002,
            source="toss_etoland",
            origin="이토랜드",
            clean_title="도라지배즙 23,900원 | 20분전",
            sale_price=23900,
            shipping_label="무료배송",
            shipping_fee=0,
            source_url=f"https://etoland.co.kr/b/hotdeal/view/{slug}",
            meta_fetcher=lambda tid: {"title": "국내산 행복한 도라지배즙, 80ml, 100포", "review_count": 100, "review_score": 4.8},
        )
        self.assertEqual(built["clean_title"], "국내산 행복한 도라지배즙, 80ml, 100포")

    def test_get_last_api_error_across_token_link_and_reporting(self):
        self.assertEqual(toss_sharelink.get_last_api_error(), "")
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, "tok.json")
            env_key = {
                "TOSS_SHARELINK_ACCESS_KEY": "ak",
                "TOSS_SHARELINK_SECRET_KEY": "sk",
                "TOSS_SHARELINK_PUBLISHER_ID": "pub-uuid",
                "TOSS_SHARELINK_ACCESS_TOKEN": "",
                "TOSS_SHARELINK_TOKEN_EXPIRES_AT": "0",
            }
            # 1) Token HTTP 403 -> ACCESS_DENIED
            sess_tok_403 = _FakeSession(lambda *args: _FakeResponse(403, {"error": "forbidden"}))
            with mock.patch.dict(os.environ, env_key, clear=False):
                self.assertIsNone(toss_sharelink.get_access_token(session=sess_tok_403, cache_path=cache_path))
            self.assertEqual(toss_sharelink.get_last_api_error(), "ACCESS_DENIED")
            toss_sharelink.reset_run_state()
            self.assertEqual(toss_sharelink.get_last_api_error(), "")

            # 2) Token JSON QUOTA_EXCEEDED -> QUOTA_EXCEEDED
            sess_tok_quota = _FakeSession(
                lambda *args: _FakeResponse(429, {"errorCode": "SHARELINK_OPENAPI_QUOTA_EXCEEDED"})
            )
            with mock.patch.dict(os.environ, env_key, clear=False):
                self.assertIsNone(toss_sharelink.get_access_token(session=sess_tok_quota, cache_path=cache_path))
            self.assertEqual(toss_sharelink.get_last_api_error(), "QUOTA_EXCEEDED")
            toss_sharelink.reset_run_state()

            # 3) Link API QUOTA_EXCEEDED / ACCESS_DENIED / HTTP 403
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump({"access_token": "tok_ok", "expires_at": 9999999999}, fh)
            sess_link_quota = _FakeSession(
                lambda *args: _FakeResponse(
                    200, {"resultType": "FAIL", "errorCode": "SHARELINK_OPENAPI_QUOTA_EXCEEDED"}
                )
            )
            with mock.patch.dict(os.environ, env_key, clear=False):
                self.assertIsNone(toss_sharelink.create_product_sharelink(111, session=sess_link_quota, cache_path=cache_path))
                self.assertIsNone(toss_sharelink.create_product_sharelink(222, session=sess_link_quota, cache_path=cache_path))
            self.assertEqual(toss_sharelink.get_last_api_error(), "QUOTA_EXCEEDED")
            self.assertEqual(len(sess_link_quota.calls), 1)
            toss_sharelink.reset_run_state()

            class _BadJsonResp:
                status_code = 403
                headers = {}

                def json(self):
                    raise ValueError("not json")

            sess_link_403 = _FakeSession(lambda *args: _BadJsonResp())
            with mock.patch.dict(os.environ, env_key, clear=False):
                self.assertIsNone(toss_sharelink.create_product_sharelink(111, session=sess_link_403, cache_path=cache_path))
            self.assertEqual(toss_sharelink.get_last_api_error(), "ACCESS_DENIED")
            toss_sharelink.reset_run_state()

            # 4) Link API HTTP 429 with QUOTA_EXCEEDED body
            sess_link_429 = _FakeSession(
                lambda *args: _FakeResponse(429, {"errorCode": "SHARELINK_OPENAPI_QUOTA_EXCEEDED"})
            )
            with mock.patch.dict(os.environ, env_key, clear=False), \
                 mock.patch.object(toss_sharelink.time, "sleep"):
                self.assertIsNone(toss_sharelink.create_product_sharelink(111, session=sess_link_429, cache_path=cache_path))
            self.assertEqual(toss_sharelink.get_last_api_error(), "QUOTA_EXCEEDED")
            toss_sharelink.reset_run_state()

            # 5) Reporting API ACCESS_DENIED & QUOTA_EXCEEDED
            rep_denied = _FakeSession(lambda *args: None)
            rep_denied.get = lambda url, params=None, headers=None, timeout=10: _FakeResponse(
                200, {"resultType": "FAIL", "errorCode": "SHARELINK_OPENAPI_ACCESS_DENIED"}
            )
            with mock.patch.dict(os.environ, env_key, clear=False):
                self.assertIsNone(
                    toss_sharelink.fetch_toss_performance("2026-12-30", "2026-12-30", session=rep_denied, cache_path=cache_path)
                )
            self.assertEqual(toss_sharelink.get_last_api_error(), "ACCESS_DENIED")
            toss_sharelink.reset_run_state()

            rep_quota = _FakeSession(lambda *args: None)
            rep_quota.get = lambda url, params=None, headers=None, timeout=10: _FakeResponse(
                200, {"resultType": "FAIL", "error": {"errorCode": "SHARELINK_OPENAPI_QUOTA_EXCEEDED"}}
            )
            with mock.patch.dict(os.environ, env_key, clear=False):
                self.assertIsNone(
                    toss_sharelink.fetch_toss_settlement("2026-12", session=rep_quota, cache_path=cache_path)
                )
            self.assertEqual(toss_sharelink.get_last_api_error(), "QUOTA_EXCEEDED")

    def test_eomisae_rt_board_collected_and_parsed(self):
        rt_list = (
            '<a href="/rt/category/45720316">토스 카테고리</a>'
            '<a href="/rt/218318378#C_">토스 댓글 5</a>'
            '<a href="/rt/218318370">토스 이미본 상품 9,900원 무배</a>'
            '<a href="/rt/218318378">[토스] 오뚜기밥 가뿐한끼현미밥 150g 30개 19,900원 무료배송</a>'
            '<a href="/rt/218318379">[쿠팡] 무관 상품 10,000원</a>'
        )
        rt_detail = (
            '<div class="xe_content">19,900원 무료배송 '
            '<a href="https://toss.shopping/t/78216847">토스쇼핑</a></div>'
        )
        pages = {
            "https://eomisae.co.kr/os": "",
            "https://eomisae.co.kr/fs": "",
            "https://eomisae.co.kr/rt": rt_list,
            "https://eomisae.co.kr/rt/218318378": rt_detail,
        }
        cands = toss_sharelink.collect_eomisae_toss_candidates(
            lambda u: pages.get(u, ""),
            seen={"eomisae_toss_218318370"},
        )
        self.assertEqual([c["id"] for c in cands], ["eomisae_toss_218318378"])
        self.assertEqual(cands[0]["link"], "https://eomisae.co.kr/rt/218318378")

        deal = toss_sharelink.parse_eomisae_toss_detail(
            cands[0],
            lambda u: pages.get(u, ""),
            meta_fetcher=lambda tid: {"review_count": 100, "review_score": 4.8},
        )
        self.assertIsNotNone(deal)
        self.assertEqual(deal["taca_id"], 78216847)
        self.assertEqual(deal["sale_price"], 19900)
        self.assertEqual(deal["shipping_label"], "무료배송")

    def test_ruliweb_rss_fallback_on_error_or_empty_html(self):
        import hashlib

        now_utc = datetime(2026, 12, 31, 1, 30, tzinfo=timezone.utc)
        rss_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<rss version="2.0"><channel>'
            '<item><title>[토스] 라면 20봉 11,900원 무료배송</title>'
            '<link>https://bbs.ruliweb.com/market/board/1020/read/110294?from=rss</link>'
            '<pubDate>Thu, 31 Dec 2026 09:30:00 +0900</pubDate>'
            '<description>&lt;img src="https://i1.ruliweb.com/thumb/a.webp"&gt;</description></item>'
            '<item><title>[토스] 이미본 과자 9,900원 무배</title>'
            '<link>https://bbs.ruliweb.com/market/board/1020/read/110290</link>'
            '<pubDate>Thu, 31 Dec 2026 10:00:00 +0900</pubDate>'
            '<description>과자</description></item>'
            '<item><title>[토스] 오래된 딜 15,000원 무배</title>'
            '<link>https://bbs.ruliweb.com/market/board/1020/read/110200</link>'
            '<pubDate>Wed, 30 Dec 2026 10:00:00 +0900</pubDate>'
            '<description>오래됨</description></item>'
            '<item><title>무관 [에픽게임즈] 무료 게임</title>'
            '<link>https://bbs.ruliweb.com/market/board/1020/read/110299</link>'
            '<pubDate>Thu, 31 Dec 2026 10:00:00 +0900</pubDate>'
            '<description>무료</description></item>'
            '<item><title>비표준 링크 딜</title>'
            '<link>https://bbs.ruliweb.com/market/board/1020/custom-entry</link>'
            '<pubDate>Thu, 31 Dec 2026 10:10:00 +0900</pubDate>'
            '<description>토스 12,000원 무료배송</description></item>'
            '</channel></rss>'
        )
        expected_sha = hashlib.sha1(b"https://bbs.ruliweb.com/market/board/1020/custom-entry").hexdigest()[:12]

        # 1) HTML fetch raises -> RSS fallback
        def fetch_err(u):
            if u == "https://bbs.ruliweb.com/market/board/1020":
                raise RuntimeError("timeout")
            if u == toss_sharelink.RULIWEB_RSS_URL:
                return rss_xml
            return ""

        cands_err = toss_sharelink.collect_ruliweb_toss_candidates(
            fetch_err, seen={"ruliweb_toss_110290"}, now=now_utc
        )
        self.assertEqual([c["id"] for c in cands_err], ["ruliweb_toss_110294", f"ruliweb_toss_{expected_sha}"])
        self.assertEqual(cands_err[0]["link"], "https://bbs.ruliweb.com/market/board/1020/read/110294")

        # 2) HTML returns empty / no table rows -> RSS fallback
        calls_empty = []

        def fetch_empty(u):
            calls_empty.append(u)
            if u == "https://bbs.ruliweb.com/market/board/1020":
                return "<html><body><div>blocked</div></body></html>"
            if u == toss_sharelink.RULIWEB_RSS_URL:
                return rss_xml
            return ""

        cands_empty = toss_sharelink.collect_ruliweb_toss_candidates(
            fetch_empty, seen={"ruliweb_toss_110290"}, now=now_utc
        )
        self.assertEqual(calls_empty, ["https://bbs.ruliweb.com/market/board/1020", toss_sharelink.RULIWEB_RSS_URL])
        self.assertEqual([c["id"] for c in cands_empty], ["ruliweb_toss_110294", f"ruliweb_toss_{expected_sha}"])

        # 3) HTML has table rows -> RSS NOT called
        calls_html = []

        def fetch_html(u):
            calls_html.append(u)
            return '<tr class="table_body"><td><a class="deco" href="/market/board/1020/read/110294">[토스] 라면 11,900원 무배</a></td></tr>'

        cands_html = toss_sharelink.collect_ruliweb_toss_candidates(fetch_html, now=now_utc)
        self.assertEqual(calls_html, ["https://bbs.ruliweb.com/market/board/1020"])
        self.assertEqual([c["id"] for c in cands_html], ["ruliweb_toss_110294"])

        # 4) RSS row parses cleanly via parse_ruliweb_toss_detail
        detail_html = '<div class="view_content">11,900원 무료배송 <a href="https://toss.shopping/t/33445566">토스</a></div>'
        deal = toss_sharelink.parse_ruliweb_toss_detail(
            cands_err[0],
            lambda u: detail_html,
            meta_fetcher=lambda tid: {"review_count": 80, "review_score": 4.7},
        )
        self.assertIsNotNone(deal)
        self.assertEqual(deal["taca_id"], 33445566)
        self.assertEqual(deal["shipping_label"], "무료배송")

    def test_hotdealmoeum_toss_collector_detail_robots_and_no_fake_shipping(self):
        import hashlib

        now_utc = datetime(2026, 12, 30, 17, 0, tzinfo=timezone.utc)  # 2026-12-31 02:00 KST
        list_html = (
            '<div><a href="/deal/259770">오뚜기밥 가뿐한끼현미밥 150g 30개</a>'
            '<span>19,900원 · 토스쇼핑 · 어미새 · 2026-12-31 00:21</span></div>'
            '<div><a href="/deal/259700">이미본 상품 12,000원</a>'
            '<span>12,000원 · 토스쇼핑 · 어미새 · 2026-12-31 01:00</span></div>'
            '<div><a href="/deal/257370">오래된 컵라면 12개</a>'
            '<span>8,592원 · 토스쇼핑 · 어미새 · 2026-12-30 19:10</span></div>'
            '<div><a href="/deal/259800">가격 확인 필요 상품</a>'
            '<span>가격 확인 필요 · 토스쇼핑 · 어미새 · 2026-12-31 01:10</span></div>'
            '<div><a href="/deal/259810">배송비 미기재 상품</a>'
            '<span>14,000원 · 토스쇼핑 · 어미새 · 2026-12-31 01:20</span></div>'
            '<div><a href="/deal/custom-slug">비숫자 슬러그 토스 커피 100T</a>'
            '<span>15,900원 · 토스쇼핑 · 빠삭 · 2026-12-31 01:30</span></div>'
            '<div><a href="/api/deal/999">차단 API 경로</a>'
            '<span>9,900원 · 토스쇼핑 · 2026-12-31 01:30</span></div>'
            '<div><a href="/go/259999">차단 GO 경로</a>'
            '<span>9,900원 · 토스쇼핑 · 2026-12-31 01:30</span></div>'
        )
        rss_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<rss version="2.0"><channel>'
            '<item><title>오뚜기밥 중복</title><link>https://hotdealmoeum.com/deal/259770</link>'
            '<pubDate>Wed, 30 Dec 2026 15:30:00 GMT</pubDate><description>19,900원 · 토스쇼핑 · 어미새</description></item>'
            '<item><title>쿠팡 상품 무시</title><link>https://hotdealmoeum.com/deal/259955</link>'
            '<pubDate>Wed, 30 Dec 2026 16:00:00 GMT</pubDate><description>4,800원 · 쿠팡 · 시티</description></item>'
            '<item><title>토스 우유 900ml 4팩 9,900원</title><link>https://hotdealmoeum.com/deal/260001</link>'
            '<pubDate>Wed, 30 Dec 2026 16:10:00 GMT</pubDate><description>9,900원 · 토스쇼핑 · 맘이베베</description></item>'
            '<item><title>오래된 토스 상품</title><link>https://hotdealmoeum.com/deal/250001</link>'
            '<pubDate>Wed, 30 Dec 2026 10:00:00 GMT</pubDate><description>9,900원 · 토스쇼핑 · 맘이베베</description></item>'
            '<item><title>차단 GO 링크</title><link>https://hotdealmoeum.com/go/260099</link>'
            '<pubDate>Wed, 30 Dec 2026 16:20:00 GMT</pubDate><description>9,900원 · 토스쇼핑</description></item>'
            '</channel></rss>'
        )
        slug_sha = hashlib.sha1(b"/deal/custom-slug").hexdigest()[:12]

        detail_ok = (
            '<html><head><meta property="og:image" content="https://hotdealmoeum.com/i/a.webp"></head>'
            '<body><h1>오뚜기밥 가뿐한끼현미밥 150g 30개</h1>'
            '<p>19,900원 · 토스쇼핑 핫딜</p>'
            '<a href="https://hotdealmoeum.com/seller/toss">목록</a>'
            '<a href="https://blog.hotdealmoeum.com/">블로그</a>'
            '<a href="https://t.me/hotdealmoeum">텔레그램</a>'
            '<a href="https://dongnemart.com">동네마트</a>'
            '<a href="https://evil.example/go/out?id=1">GO 우회</a>'
            '<a href="https://evil.example/api/v1/deal">API 우회</a>'
            '<a href="https://eomisae.co.kr/rt/218318378">어미새 원문 보기</a>'
            '<div>지금 올라온 오뚜기 핫딜 품절 무료배송</div></body></html>'
        )
        orig_ok = (
            '<div class="xe_content">19,900원 배송비 3,000원 '
            '<a href="https://toss.shopping/t/78216847">바로가기</a></div>'
        )
        detail_no_ship = (
            '<html><body><h1>배송비 미기재 상품</h1>'
            '<a href="https://eomisae.co.kr/rt/218319999">어미새 원문 보기</a>'
            '<div>지금 올라온 비슷한 핫딜 무료배송</div></body></html>'
        )
        orig_no_ship = (
            '<div class="xe_content">14,000원 링크 '
            '<a href="https://toss.shopping/t/78219999">바로가기</a></div>'
        )

        fetched_urls = []
        pages = {
            toss_sharelink.HOTDEALMOEUM_TOSS_URL: list_html,
            toss_sharelink.HOTDEALMOEUM_RSS_URL: rss_xml,
            "https://hotdealmoeum.com/deal/259770": detail_ok,
            "https://eomisae.co.kr/rt/218318378": orig_ok,
            "https://hotdealmoeum.com/deal/259810": detail_no_ship,
            "https://eomisae.co.kr/rt/218319999": orig_no_ship,
        }

        def fake_fetch(u):
            fetched_urls.append(u)
            return pages.get(u, "")

        cands = toss_sharelink.collect_hotdealmoeum_toss_candidates(
            fake_fetch,
            max_items=8,
            seen={"hotdealmoeum_toss_259700"},
            now=now_utc,
        )
        self.assertEqual(
            [c["id"] for c in cands],
            ["hotdealmoeum_toss_259770", "hotdealmoeum_toss_259810", f"hotdealmoeum_toss_{slug_sha}", "hotdealmoeum_toss_260001"],
        )

        # 1) 안전한 원문 링크만 추적 + 검증 가격/배송 + 사이드바 품절/무료배송 누수 차단
        fetched_urls.clear()
        rejs = set()
        deal = toss_sharelink.parse_hotdealmoeum_toss_detail(
            cands[0],
            fake_fetch,
            meta_fetcher=lambda tid: {"review_count": 100, "review_score": 4.8},
            reject_out=rejs,
        )
        self.assertEqual(fetched_urls, ["https://hotdealmoeum.com/deal/259770", "https://eomisae.co.kr/rt/218318378"])
        self.assertIsNotNone(deal)
        self.assertEqual(deal["taca_id"], 78216847)
        self.assertEqual(deal["sale_price"], 19900)
        self.assertEqual(deal["shipping_fee"], 3000)
        self.assertEqual(deal["shipping_label"], "배송비 3,000원")
        self.assertEqual(deal["source"], "toss_hotdealmoeum")
        self.assertEqual(deal["img_url"], "https://hotdealmoeum.com/i/a.webp")
        self.assertEqual(rejs, set())

        # 2) 배송비 미기재 시 절대 무료배송 가정 금지 + reject_out 기록
        no_ship_deal = toss_sharelink.parse_hotdealmoeum_toss_detail(
            cands[1],
            fake_fetch,
            reject_out=rejs,
        )
        self.assertIsNone(no_ship_deal)
        self.assertIn("hotdealmoeum_toss_259810", rejs)

        # 3) detail URL 자체가 /api/ 또는 /go/면 fetch조차 하지 않음
        fetched_urls.clear()
        self.assertIsNone(
            toss_sharelink.parse_hotdealmoeum_toss_detail(
                {"id": "hotdealmoeum_toss_bad", "link": "https://hotdealmoeum.com/api/deal/1"},
                fake_fetch,
            )
        )
        self.assertIsNone(
            toss_sharelink.parse_hotdealmoeum_toss_detail(
                {"id": "hotdealmoeum_toss_bad2", "link": "https://hotdealmoeum.com/go/1"},
                fake_fetch,
            )
        )
        self.assertEqual(fetched_urls, [])

        # 4) collect_all_toss_deals 통합 연결 검증
        deals_all, counts_all = toss_sharelink.collect_all_toss_deals(
            fake_fetch,
            now=now_utc,
            sources_allowlist={"hotdealmoeum"},
            meta_fetcher=lambda tid: {"review_count": 100, "review_score": 4.8},
        )
        self.assertEqual(counts_all, {"hotdealmoeum": 1})
        self.assertEqual([d["taca_id"] for d in deals_all], [78216847])

    def test_cloud_safe_toss_sources_and_sources_allowlist(self):
        self.assertEqual(
            toss_sharelink.CLOUD_SAFE_TOSS_SOURCES,
            ("whatdeal", "dealbago", "ruliweb", "hotdealmoeum", "etoland", "eomisae"),
        )
        requested_urls = []

        def spy_fetch(u):
            requested_urls.append(u)
            return ""

        deals, counts = toss_sharelink.collect_all_toss_deals(
            spy_fetch,
            sources_allowlist=set(toss_sharelink.CLOUD_SAFE_TOSS_SOURCES),
        )
        self.assertEqual(deals, [])
        self.assertEqual(set(counts.keys()), set(toss_sharelink.CLOUD_SAFE_TOSS_SOURCES))
        for banned_host in ("jirum-alarm.com", "ohmyget.com", "ppomppu.co.kr", "arca.live", "clien.net", "dealbada.com", "dogdrip.net"):
            self.assertFalse(any(banned_host in u for u in requested_urls), f"unexpectedly fetched {banned_host}")

        # 빈 allowlist는 어떤 소스도 호출하지 않는다
        requested_urls.clear()
        empty_deals, empty_counts = toss_sharelink.collect_all_toss_deals(spy_fetch, sources_allowlist=set())
        self.assertEqual(empty_deals, [])
        self.assertEqual(empty_counts, {})
        self.assertEqual(requested_urls, [])

    def test_toss_deal_end_at_red_button_and_clean_order_format(self):
        # 1) Jirum dealEndAt parsing (escaped JSON inside Next.js RSC)
        html_esc = r'<script>self.__next_f.push([1,"{\"dealEndAt\":\"2027-01-01T00:00:00\",\"x\":1}"])</script>'
        self.assertEqual(toss_sharelink._extract_jirum_deal_end_at(html_esc), "2027-01-01T00:00:00+09:00")
        self.assertEqual(toss_sharelink._extract_jirum_deal_end_at("<html>no end</html>"), "")

        # 2) Deadline label formatting (no fabrication when missing)
        now_dt = datetime(2026, 12, 31, 12, 0, tzinfo=KST)
        h, b, btn = toss_sharelink._format_toss_deadline_labels({"deal_end_at": "2027-01-01T00:00:00+09:00"}, now_dt)
        self.assertIn("12/31 밤 12시 마감", h)
        self.assertEqual(b, "오늘(12/31) 밤 12시까지 유효")
        self.assertEqual(btn, "🚨 오늘 밤 12시 마감")

        h2, b2, btn2 = toss_sharelink._format_toss_deadline_labels({"deal_end_at": "2026-12-31T18:00:00+09:00"}, now_dt)
        self.assertEqual(h2, "🚨오늘 18:00 마감")
        self.assertEqual(b2, "오늘(12/31) 18:00까지 유효")

        h3, b3, btn3 = toss_sharelink._format_toss_deadline_labels({"deal_end_at": "2027-01-03T00:00:00+09:00"}, now_dt)
        self.assertEqual(h3, "🚨1/2 밤 12시 마감")
        self.assertEqual(b3, "1/2 밤 12시까지 유효")

        self.assertEqual(toss_sharelink._format_toss_deadline_labels({}, now_dt), ("", "", ""))
        self.assertEqual(toss_sharelink._format_toss_deadline_labels({"ends_today": True}, now_dt)[2], "🚨 오늘 밤 12시 마감")

        # 3) Caption shows deadline line even with 내일 도착 예정 + red button style="danger"
        base_deal = {
            "taca_id": 153699955,
            "clean_title": "국내산 행복한 도라지배즙, 80ml, 100포",
            "short_title": "국내산 행복한 도라지배즙 80ml 100포",
            "deeplink": "https://toss.shopping/_m/j4AcFQyA",
            "sale_price": 23900,
            "shipping_fee": 0,
            "shipping_label": "무료배송",
            "unit_info": "포당 239원",
            "review_score": 4.6,
            "review_count": 2811,
            "delivery_text": "내일 도착 예정",
        }
        cap_timed, kb_timed = toss_sharelink.format_toss_caption_and_buttons(
            dict(base_deal, deal_end_at="2027-01-01T00:00:00+09:00", ends_today=True),
            now_dt=now_dt,
        )
        self.assertIn("🚨 <b>특가 마감: 오늘(12/31) 밤 12시까지 유효</b>", cap_timed)
        self.assertIn("내일 도착 예정", cap_timed)
        self.assertEqual(kb_timed[0][0]["style"], "danger")
        self.assertIn("오늘 밤 12시 마감", kb_timed[0][0]["text"])

        cap_plain, kb_plain = toss_sharelink.format_toss_caption_and_buttons(dict(base_deal), now_dt=now_dt)
        self.assertNotIn("특가 마감", cap_plain)
        self.assertEqual(kb_plain[0][0]["style"], "success")

        # 4) Clean order name truncation strips dangling '('
        self.assertEqual(
            toss_sharelink._clean_short_toss_order_name("맛있는 국내산 감자 5kg 특상품 (산지직송, 무료배송)", 20),
            "맛있는 국내산 감자 5kg 특상품…",
        )

        # 5) check_and_mark_closed_posts closes Toss post once deal_end_at has passed
        expired_post = {
            "message_id": 2222,
            "chat_id": "@HOTpang911",
            "caption": cap_timed,
            "inline_kb": kb_timed,
            "all_closed": False,
            "posted_at": "2026-12-30T10:00:00+09:00",
            "items": [{
                "deal_id": "toss_153699955",
                "mall": "toss",
                "source": "toss_jirum",
                "deeplink": "https://toss.shopping/_m/j4AcFQyA",
                "deal_end_at": "2026-12-30T23:59:59+09:00",
                "caption_template": "auto-toss-v1",
                "closed": False,
            }],
        }
        with mock.patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
             mock.patch.object(push_deals, "fetch_active_posted_messages", return_value=[expired_post]), \
             mock.patch.object(push_deals, "edit_telegram_text", return_value=True) as m_edit, \
             mock.patch.object(push_deals, "update_posted_message", return_value=True) as m_upd:
            push_deals.check_and_mark_closed_posts()
        m_edit.assert_called_once()
        self.assertTrue(m_upd.call_args.kwargs["all_closed"])

    def test_structural_toss_expiry_throttle_gate_and_ops_snapshot(self):
        import ops_snapshot
        import price_history as ph
        import push_deals
        import sqlite3

        now_dt = datetime(2027, 1, 2, 13, 0, tzinfo=KST)
        # 1) parse_jirum_toss_detail rejects already-expired deal_end_at
        expired_html = (
            '<html><body>'
            '<script type="application/ld+json">'
            '{"@type":"Product","name":"만료 토스 특가 500g","offers":{"price":9900,"availability":"https://schema.org/InStock"}}'
            '</script>'
            '<script>self.__next_f.push([1,"{\\"dealEndAt\\":\\"2027-01-02T12:00:00+09:00\\"}"])</script>'
            '무료배송 방금 전 확인'
            '</body></html>'
        )
        rejs = set()
        self.assertIsNone(
            toss_sharelink.parse_jirum_toss_detail(
                {"id": "jirum_toss_exp", "link": "https://jirum-alarm.com/products/99", "is_today_deal": True},
                lambda _u: expired_html,
                reject_out=rejs,
                now_dt=now_dt,
            )
        )
        self.assertIn("jirum_toss_exp", rejs)

        # 2) _format_toss_deadline_labels does not fall back to ends_today when deal_end_at already passed
        self.assertEqual(
            toss_sharelink._format_toss_deadline_labels(
                {"deal_end_at": "2027-01-02T12:00:00+09:00", "ends_today": True},
                now_dt,
            ),
            ("", "", ""),
        )

        # 3) check_and_mark_closed_posts does NOT prematurely close future deal_end_at post even with ends_today=True
        future_end = (datetime.now(KST) + timedelta(hours=18)).isoformat(timespec="seconds")
        yday_posted = (datetime.now(KST) - timedelta(hours=2)).replace(hour=23, minute=0, second=0, microsecond=0)
        if yday_posted.date() >= datetime.now(KST).date():
            yday_posted = yday_posted - timedelta(days=1)
        future_post = {
            "message_id": 7777,
            "chat_id": "@HOTpang911",
            "caption": "💙 <b>[토스] 연장 특가</b>",
            "inline_kb": [],
            "all_closed": False,
            "posted_at": yday_posted.isoformat(timespec="seconds"),
            "items": [{
                "deal_id": "toss_7777",
                "mall": "toss",
                "source": "toss_jirum",
                "deeplink": "https://toss.shopping/_m/Future77",
                "deal_end_at": future_end,
                "ends_today": True,
                "caption_template": "auto-toss-v1",
                "closed": False,
            }],
        }
        with mock.patch.object(push_deals, "_ENABLE_CHANNEL_STATUS_BUTTONS", True), \
             mock.patch.object(push_deals, "fetch_active_posted_messages", return_value=[future_post]), \
             mock.patch.object(push_deals, "edit_telegram_text", return_value=True) as m_edit, \
             mock.patch.object(push_deals, "update_posted_message", return_value=True) as m_upd:
            push_deals.check_and_mark_closed_posts()
        m_edit.assert_not_called()
        if m_upd.called:
            self.assertFalse(m_upd.call_args.kwargs.get("all_closed"))

        # 4) _load_merged_toss_sales_tracker preserves perf_synced_at so 60m throttle actually works
        recent_sync = (now_dt - timedelta(minutes=15)).isoformat(timespec="seconds")
        with mock.patch.object(push_deals, "load_toss_sales_tracker", return_value={"perf_synced_at": recent_sync, "notified_order_hashes": []}), \
             mock.patch.object(push_deals, "fetch_toss_sales_state", return_value={"notified_order_hashes": []}):
            merged_tr = push_deals._load_merged_toss_sales_tracker()
        self.assertEqual(merged_tr.get("perf_synced_at"), recent_sync)
        with mock.patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
             mock.patch.object(toss_sharelink, "is_configured", return_value=True), \
             mock.patch.object(toss_sharelink, "fetch_toss_performance") as m_perf:
            synced = push_deals.sync_toss_perf_summary_to_d1(now_dt, tracker=merged_tr)
        self.assertFalse(synced)
        m_perf.assert_not_called()

        # 5) Toss publish loop runs pre-publish gate and records track="toss" in publication_history
        with tempfile.TemporaryDirectory() as tmp:
            db = ph.PriceHistoryDB(os.path.join(tmp, "toss_pub.db"))
            deal_ok = {
                "deal_id": "toss_9001",
                "taca_id": 9001,
                "product_id": "9001",
                "row_id": "jirum_toss_9001",
                "mall": "toss",
                "source": "toss_jirum",
                "clean_title": "테스트 생수 2L 12병",
                "short_title": "테스트 생수",
                "sale_price": 10000,
                "shipping_fee": 0,
                "shipping_label": "무료배송",
                "total_price": 10000,
                "review_score": 4.8,
                "review_count": 500,
                "category": "food",
                "lowest_price_guaranteed": True,
            }
            deal_bad = dict(deal_ok, deal_id="toss_9002", taca_id=9002, product_id="9002", row_id="jirum_toss_9002", own_obs_days=3, own_discount_rate=20, own_median_price=13000)
            funnel = {}
            with mock.patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
                 mock.patch.object(push_deals, "DAILY_MAX_TOSS_DEALS", 10), \
                 mock.patch.object(push_deals, "NIGHT_MAX_TOSS_DEALS", 10), \
                 mock.patch.object(push_deals, "TOSS_MAX_PER_RUN", 5), \
                 mock.patch.object(push_deals, "TOSS_MIN_INTERVAL_MINUTES", 0), \
                 mock.patch.object(push_deals, "TOSS_SLOT_CAPS", {"night": 10, "morning": 10, "afternoon": 10, "evening": 10}), \
                 mock.patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
                 mock.patch.object(push_deals, "published_products", return_value=[]), \
                 mock.patch.object(push_deals, "save_seen"), \
                 mock.patch.object(push_deals, "save_post_quota"), \
                 mock.patch.object(push_deals, "register_posted_message"), \
                 mock.patch.object(push_deals, "notify_keyword_subscribers"), \
                 mock.patch.object(push_deals, "_LAST_SENT_MESSAGE_ID", 8888), \
                 mock.patch.object(toss_sharelink, "is_configured", return_value=True), \
                 mock.patch.object(toss_sharelink, "collect_all_toss_deals", return_value=([deal_ok, deal_bad], {"jirum": 2})), \
                 mock.patch.object(toss_sharelink, "enrich_toss_market_basis", side_effect=lambda d: d), \
                 mock.patch.object(toss_sharelink, "create_product_sharelink", return_value={"short_url": "https://toss.shopping/_m/Pub9001"}), \
                 mock.patch.object(toss_sharelink, "format_toss_caption_and_buttons", side_effect=lambda d: (
                     ("💙 <b>[토스 · 30일 관측 중앙값(3일) 대비 20%↓] 나쁜딜</b>", []) if d["taca_id"] == 9002
                     else ("💙 <b>[토스] 테스트 생수 · 10,000원</b>\n" + toss_sharelink.TOSS_TOP_DISCLOSURE_HTML, [])
                 )), \
                 mock.patch.object(push_deals, "send_telegram", return_value=True):
                sent = push_deals.run_toss_deal_pipeline(set(), {"toss_sent": 0, "toss_night_sent": 0, "last_toss_ts": 0, "toss_slot_counts": {}}, price_db=db, local_kr_only=True, funnel_by_source=funnel)
            self.assertEqual(sent, 1)
            self.assertEqual(funnel["toss"]["reasons"].get("pre_publish_gate"), 1)
            with db._connect() as conn:
                rows = conn.execute("SELECT option_key, track FROM publication_history").fetchall()
            self.assertEqual([(r[0], r[1]) for r in rows], [("toss:9001:cfg:sku", "toss")])

            # 6) ops_snapshot uses complete D1 posts_24h/posts_7d and excludes track='D1' double-counts
            conn = sqlite3.connect(db.db_path)
            conn.execute(
                "INSERT INTO publication_history (option_key, product_id, published_at, sale_price, total_price, track) VALUES (?, ?, ?, ?, ?, ?)",
                ("pid:1:vid:1", "1", datetime.now(KST).isoformat(), 5000, 5000, "D1"),
            )
            conn.commit()
            conn.close()
            pub24, pub7 = ops_snapshot._collect_published_counts_from_db(datetime.now(KST), db.db_path)
            self.assertEqual(pub24["total"], 1)
            self.assertEqual(pub7["toss"], 1)
            with mock.patch("click_tracker.fetch_channel_member_stats", return_value={"current_count": 184}), \
                 mock.patch("click_tracker.fetch_admin_user_stats", return_value={
                     "category_users": 22, "keyword_users": 3, "dm_sent_7d": 700, "dm_blocked_7d": 1,
                     "posts_24h": {"posts": 25, "coupang_posts": 10, "toss_posts": 15, "closed_posts": 2, "by_category": {"food": 20, "living": 5}, "toss_rating_stats": {"rated_count": 15, "avg_score": 4.6, "min_score": 4.3, "avg_reviews": 400.0, "below_43_count": 0}},
                     "posts_7d": {"posts": 180, "coupang_posts": 60, "toss_posts": 120, "closed_posts": 18, "by_category": {"food": 130, "living": 50}, "toss_rating_stats": {"rated_count": 110, "avg_score": 4.55, "min_score": 4.2, "avg_reviews": 380.0, "below_43_count": 3}},
                 }), \
                 mock.patch("click_tracker.fetch_search_budget_status", return_value={"ok": True, "used_60m": 2, "cap": 9}), \
                 mock.patch("click_tracker.fetch_source_funnel", return_value={"runs": 1, "sources": {}}), \
                 mock.patch.object(ops_snapshot, "_collect_coupang_metrics", return_value=({}, {})), \
                 mock.patch.object(ops_snapshot, "_collect_toss_metrics", return_value=({}, {})):
                snap = ops_snapshot.collect_snapshot(price_db_path=db.db_path)
            self.assertEqual(snap["posts_7d"]["total"], 180)
            self.assertEqual(snap["posts_7d"]["coupang"] + snap["posts_7d"]["toss"], 180)
            self.assertEqual(snap["posts_24h"]["total"], 25)
            self.assertEqual(snap["posts_24h"]["coupang"], 10)
            self.assertEqual(snap["posts_24h"]["toss"], 15)

    def test_fail_object_error_code_roundup_block_and_link_fail_cache(self):
        # 1) fail dict parsing + link error kind classification
        toss_sharelink.reset_run_state()
        self.assertEqual(
            toss_sharelink._extract_toss_error_code({"resultType": "FAIL", "fail": {"errorCode": "PRODUCT_NOT_ELIGIBLE"}}),
            "PRODUCT_NOT_ELIGIBLE",
        )
        fake_resp = mock.Mock(status_code=200, json=lambda: {"resultType": "FAIL", "fail": {"errorCode": "UNSUPPORTED_PRODUCT"}})
        fake_sess = mock.Mock(post=lambda *a, **k: fake_resp)
        with mock.patch.dict(os.environ, {"TOSS_SHARELINK_PUBLISHER_ID": "pub-1"}), \
             mock.patch.object(toss_sharelink, "get_access_token", return_value="tok"):
            self.assertIsNone(toss_sharelink.create_product_sharelink(777001, session=fake_sess))
        self.assertEqual(toss_sharelink.get_last_link_error_kind(), "product_rejected")

        # 2) Roundup title blocked in _build_toss_deal and is_toss_deal_eligible
        self.assertIsNone(toss_sharelink._build_toss_deal(
            taca_id=123456, source="toss_etoland", origin="이토랜드",
            clean_title="오늘의 핫딜 BEST 10 (1월 1일)", sale_price=14454,
            shipping_label="무료배송", shipping_fee=0, source_url="https://etoland.co.kr/b/hotdeal/1",
        ))
        ok, reason = toss_sharelink.is_toss_deal_eligible({
            "taca_id": 123456, "clean_title": "오늘의 핫딜 BEST 10 (1월 1일)",
            "sale_price": 14454, "shipping_label": "무료배송", "review_count": 500, "review_score": 4.9,
        })
        self.assertFalse(ok)
        self.assertEqual(reason, "roundup_title")

        # 3) product_rejected writes 24h negative cache and skips subsequent API calls
        seen_set = set()
        now_dt = datetime.now(KST)
        cand = {
            "row_id": "jirum_toss_rej_1", "deal_id": "toss_777001", "taca_id": 777001,
            "product_id": "777001", "source": "toss_jirum", "origin": "지름알림",
            "clean_title": "농심 신라면 20봉", "sale_price": 15900, "total_price": 15900,
            "shipping_label": "무료배송", "shipping_fee": 0, "category": "food",
            "review_count": 500, "review_score": 4.8,
        }
        funnel1, funnel2 = {}, {}
        with mock.patch.object(push_deals, "ENABLE_TOSS_DEALS", True), \
             mock.patch.object(push_deals, "DAILY_MAX_TOSS_DEALS", 10), \
             mock.patch.object(push_deals, "TOSS_MAX_PER_RUN", 2), \
             mock.patch.object(push_deals, "TOSS_MIN_INTERVAL_MINUTES", 0), \
             mock.patch.object(push_deals, "TOSS_SLOT_CAPS", {"night": 10, "morning": 10, "afternoon": 10, "evening": 10}), \
             mock.patch.object(push_deals, "fetch_published_deal_history", return_value=(set(), set())), \
             mock.patch.object(push_deals, "published_products", return_value=[]), \
             mock.patch.object(push_deals, "save_seen"), \
             mock.patch.object(toss_sharelink, "is_configured", return_value=True), \
             mock.patch.object(toss_sharelink, "collect_all_toss_deals", return_value=([dict(cand)], {"jirum": 1})), \
             mock.patch.object(toss_sharelink, "enrich_toss_market_basis", side_effect=lambda d: d), \
             mock.patch.object(toss_sharelink, "create_product_sharelink", return_value=None) as m_link, \
             mock.patch.object(toss_sharelink, "get_last_link_error_kind", return_value="product_rejected"):
            push_deals.run_toss_deal_pipeline(seen_set, {"date": now_dt.strftime("%Y%m%d")}, local_kr_only=True, funnel_by_source=funnel1)
            self.assertEqual(m_link.call_count, 1)
            self.assertIn(f"toss_link_fail_777001_{now_dt:%Y%m%d}", seen_set)
            push_deals.run_toss_deal_pipeline(seen_set, {"date": now_dt.strftime("%Y%m%d")}, local_kr_only=True, funnel_by_source=funnel2)
            self.assertEqual(m_link.call_count, 1)
            self.assertEqual(funnel2["toss"]["reasons"].get("link_fail_cached"), 1)


if __name__ == "__main__":
    unittest.main()
