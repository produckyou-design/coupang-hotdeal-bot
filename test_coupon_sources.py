import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

import requests

from coupon_sources import read_promotions

os.environ["DEAL_PUSHER_LOG_FILE"] = ""
import push_deals


NOW = datetime(2026, 11, 28, 15, tzinfo=timezone(timedelta(hours=9)))
DATE = "Wed, 25 Nov 2026 00:00:00 GMT"


def feed(*items):
    root = ET.Element("rss")
    channel = ET.SubElement(root, "channel")
    for title, url, body, date in items:
        item = ET.SubElement(channel, "item")
        for tag, value in (("title", title), ("link", url), ("description", body), ("pubDate", date)):
            ET.SubElement(item, tag).text = value
    return ET.tostring(root, encoding="utf-8")


class CouponSourcesTest(unittest.TestCase):
    def test_newsroom_conditions_and_expiry(self):
        url = "https://news.coupang.com/archives/23/"
        body = "<p>기획전을 12월 1일까지 진행한다.</p><p>행사 상품 2개 이상 구매 시 10% 쿠폰을 제공한다. 일본 상품에 7000원 쿠폰을 제공한다.</p>"
        xml = feed(("쿠팡 직구 기획전", url, body, DATE),
                   ("쿠팡 지난 기획전", url, "11월 27일까지 행사를 진행한다. 30% 할인 쿠폰을 제공한다.", DATE),
                   ("쿠팡 오래된 기획전", url, body, "Wed, 11 Nov 2026 00:00:00 GMT"),
                   ("쿠팡 직구 기획전", "https://news.coupang.com.example/archives/23/", body, DATE))
        rows = read_promotions("newsroom_coupon", xml, NOW)
        self.assertEqual(len(rows), 1)
        self.assertEqual(str(rows[0].ends_on), "2026-12-01")
        self.assertEqual(rows[0].benefits, ("행사 상품 2개 이상 구매 시 10% 쿠폰을 제공한다.", "일본 상품에 7000원 쿠폰을 제공한다."))

    def test_community_filters_and_canonical_link(self):
        url = "http://www.ppomppu.co.kr/zboard/view.php?id=coupon&no=10"
        recent = "Fri, 27 Nov 2026 06:00:00 GMT"
        body = "<p>와우회원 2만 원 이상 주문 시 5000원 쿠폰</p>"
        rows = read_promotions("ppomppu_coupon", feed(
            ("[쿠팡] 생활용품 장바구니 쿠폰", url + "&ref=unused", body, recent),
            ("[쿠팡이츠] 배달", url, body, recent),
            ("[쿠팡] 와우회원 쿠폰 (종료)", url, body, recent),
            ("[타사] 적립", url, body, recent),
            ("[쿠팡] 생활용품", url.replace("id=coupon", "id=ppomppu"), body, recent),
            ("[쿠팡] 생활용품", url, "쿠폰 소식 있나요?", recent)), NOW)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0].official)
        self.assertEqual(rows[0].url, url.replace("http:", "https:"))
        self.assertIn("2만 원 이상", rows[0].benefits[0])

    def test_feed_and_send_failure_retry_separately(self):
        coupon = ("쿠팡 세일", "https://news.coupang.com/archives/77/", "<p>2개 이상 주문 시 10% 쿠폰</p>", DATE)
        ok = Mock(content=feed(coupon))
        seen = set()
        with patch.object(push_deals, "ENABLE_NEWSROOM_PROMO_ALERT", True), \
             patch.object(push_deals, "PROMOTION_FEEDS", {"newsroom": "a", "newsroom_coupon": "b"}), \
             patch.object(push_deals, "REPORT_CHANNEL_ID", "review"), patch.object(push_deals, "save_seen"), \
             patch.object(push_deals.requests, "get", side_effect=[requests.Timeout(), ok, ok, ok]) as get, \
             patch.object(push_deals, "send_telegram", side_effect=[False, True]) as send:
            self.assertEqual(push_deals.check_coupang_newsroom_promos(seen, NOW), 0)
            self.assertEqual(push_deals.check_coupang_newsroom_promos(seen, NOW), 1)
            self.assertEqual(push_deals.check_coupang_newsroom_promos(seen, NOW), 0)
            self.assertEqual(get.call_count, 4)
            self.assertEqual(send.call_count, 2)
            self.assertTrue(all(k.kwargs["chat_id"] == "review" for k in send.call_args_list))
