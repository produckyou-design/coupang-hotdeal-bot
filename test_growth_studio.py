import copy
import io
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import flyer_renderer as flyer
import growth_studio as studio


class GrowthStudioTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 20, 20, 30, tzinfo=studio.KST)
        self.item = dict(clean_title="테스트 과자, 200g, 1개", category="food",
                         product_id="123", option_key="pid:123:vid:999", sale_price=3290,
                         orig_price=4924, comparison_label="3주 평균", observed_days=21, discount_rate=33,
                         shipping_type="conditional", shipping_fee=0, shipping_label="와우 무료배송",
                         price_condition="coupon", deeplink="https://link.coupang.com/a/test")
        cap, kb = flyer.format_flyer_caption_and_buttons([self.item], include_bot_footer=True)
        self.post = dict(items=[self.item], caption=cap, inline_kb=kb, posted_at=self.now.isoformat(),
                         message_id=100, chat_id="public")
        self.photo = Image.new("RGBA", (300, 300), "white")

    def test_credit_and_link_preserved_once(self):
        self.assertEqual(self.post["caption"].count("@HOTpang911"), 1)
        kb = self.post["inline_kb"]
        self.assertEqual(len(kb), 2)
        self.assertEqual(kb[0][0]["url"], self.item["deeplink"])
        self.assertTrue(kb[1][0]["url"].startswith("https://t.me/"))
        for count in range(1, 5):
            batch = [self.item] * count
            cap, _ = flyer.format_flyer_caption_and_buttons(batch, overflow_count=1)
            self.assertEqual(cap.count("@HOTpang911"), 1)
            self.assertIn("수수료", cap)
            self.assertLessEqual(len(cap), 1024)
            with patch.object(flyer, "resolve_clean_product_image", return_value=self.photo.convert("RGB")):
                image = flyer.render_hotdeal_flyer(batch)
                Image.open(io.BytesIO(image)).verify()

    def test_reject_mismatches_and_unverified_prices(self):
        self.assertIsNotNone(studio.candidate(self.post, "public", self.now))
        for change in (dict(closed=True), dict(shipping_label="무료 배송비 미정"),
                       dict(shipping_label="무료배송"), dict(shipping_fee=3000),
                       dict(option_key="pid:123:unknown"), dict(product_id="124"),
                       dict(price_condition="card"), dict(price_condition=""), dict(sale_price=3200),
                       dict(discount_rate=55), dict(comparison_label="정가"),
                       dict(deeplink="https://wrong.invalid/")):
            with self.subTest(change=change):
                post = dict(self.post, items=[dict(self.item, **change)])
                self.assertIsNone(studio.candidate(post, "public", self.now))
        for change in (dict(all_closed=True), dict(inline_kb=[]), dict(chat_id="private"),
                       dict(items=[self.item]*2), dict(posted_at="bad"), dict(caption="")):
            self.assertIsNone(studio.candidate(dict(self.post, **change), "public", self.now))
        self.assertIsNone(studio.candidate(self.post, "public", self.now + timedelta(days=4)))

    def test_only_exact_option_and_trusted_hosts(self):
        hit = dict(productId=123, productUrl="https://www.coupang.com/?vendorItemId=1234",
                   productImage="https://image.coupangcdn.com/product.png")
        search = lambda **kw: {"data": {"productData": [hit]}}
        with patch.object(studio.requests, "get") as get:
            self.assertIsNone(studio.product_photo(self.item, search))
            get.assert_not_called()
            hit.update(productUrl="https://www.coupang.com/?vendorItemId=999")
            resp = get.return_value.__enter__.return_value
            resp.is_redirect = True
            resp.headers = {"Location": "https://image.coupangcdn.com.not-allowed.invalid/image"}
            self.assertIsNone(studio.product_photo(self.item, search))
            self.assertEqual(get.call_count, 1)

    def test_idempotent_bounded_output_and_no_external_uploads(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(studio, "product_photo", return_value=self.photo), \
                patch.object(studio.requests, "post") as send:
            root = Path(tmp)
            posts = [dict(self.post, message_id=n) for n in range(101, 106)]
            before = copy.deepcopy(posts)
            for _ in range(5):
                studio.prepare_next(posts, "public", self.now, root=root)
            self.assertEqual(len(list(root.glob("*/card.png"))), 3)
            texts = [p.read_text(encoding="utf-8") for p in root.glob("*/share.txt")]
            self.assertEqual(len(set(texts)), 3)
            self.assertTrue(all("쿠폰적용가" in t and "게시 당시" in t and "https://t.me/" in t for t in texts))
            self.assertEqual(posts, before)
            send.assert_not_called()

    def test_search_backoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(studio, "requests") as http:
                calls = []

                def search(**kw):
                    calls.append(kw)
                    return {}

                for minute in (0, 10, 20, 30, 60, 120):
                    studio.prepare_next([self.post], "public", self.now + timedelta(minutes=minute), search, root)
                self.assertEqual(len(calls), 2)
                http.get.assert_not_called()

    def test_export_only_image_and_text_without_external_process(self):
        with tempfile.TemporaryDirectory() as tmp, patch("subprocess.Popen") as process:
            root = Path(tmp)
            deal = studio.candidate(self.post, "public", self.now)
            studio.export(deal, self.photo, root)
            process.assert_not_called()
            self.assertEqual({p.name for p in root.iterdir()}, {"card.png", "share.txt"})
            with Image.open(root / "card.png") as card:
                self.assertEqual(card.size, (1080, 1350))
                card.verify()

    def test_member_totals_reconcile_and_freeze_first_period(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def record(offset, count, prior=None):
                dt = self.now + timedelta(days=offset)
                rows = [dict(kst_date=dt.date().isoformat(), latest_count=count, chat_id="discard")]
                if prior:
                    rows.append(dict(kst_date=(dt.date()-timedelta(days=1)).isoformat(), latest_count=prior))
                studio.update_progress(lambda: dict(history=rows, count=count), dt, root)
            record(0, 100)
            studio.update_progress(lambda: self.fail("불필요한 재조회"), self.now, root)
            record(13, 155)
            record(14, 157, 156)
            record(15, 150)
            report = (root / "progress.md").read_text(encoding="utf-8")
            self.assertIn("목표 달성 · 156명 (+56명)", report)
            self.assertIn("현재 150명", report)
            self.assertNotIn("discard", (root / "members.json").read_text(encoding="utf-8"))
