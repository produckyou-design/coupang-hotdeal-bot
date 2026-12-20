import gzip
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from history_archive import ArchiveError
from price_exchange import export_prices, import_prices
from price_history import PriceHistoryDB, KST


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pc, self.cloud = [PriceHistoryDB(str(Path(tmp.name) / name)) for name in ["pc", "cloud"]]
        self.now = datetime(2026, 12, 20, tzinfo=KST)
        self.key = "pid:123:vid:456"

    def add(self, db, price, age=1, ship="free", source="arca", key=None):
        db.record_observation(key or self.key, "123", price, price, shipping_type=ship,
                              source=source, now=self.now - timedelta(days=age))

    def sync(self):
        data, count = export_prices(self.pc, "pc", self.now.date())
        self.assertEqual(import_prices(self.cloud, "pc", self.now.date(), data,
                                      hashlib.sha256(data).hexdigest()), count)
        return data

    def stats(self):
        return self.cloud.get_prior_price_stats(self.key, "free", now=self.now)

    def test_day_min_and_no_echo(self):
        self.add(self.pc, 20000)
        self.add(self.pc, 25000, 2)
        self.add(self.pc, 10000, 0)
        self.add(self.pc, 9000, 3, "wow_free")
        self.add(self.pc, 7000, 4, source="chart_seed")
        self.add(self.pc, 8000, 5, source="d1_sync")
        self.add(self.pc, 6000, 6, key="pid:123:cfg:test")
        self.add(self.pc, 5000, 31)
        self.add(self.cloud, 28000)
        self.sync()
        self.sync()
        stats = self.stats()
        self.assertEqual((stats["min_price"], stats["median_price"], stats["distinct_days"]), (20000, 22500, 2))
        self.assertEqual(self.cloud.get_observed_baseline(self.key, "free", now=self.now, min_days=2)["min_price"], 10000)
        series = self.cloud.get_option_price_series(self.key, "free", now=self.now, measured_only=True)
        self.assertEqual([p for _, p in series], [25000, 20000, 10000])
        self.assertEqual(export_prices(self.cloud, "cloud", self.now.date())[1], 1)

    def test_conflict_and_rollback(self):
        self.add(self.pc, 1510)
        self.add(self.cloud, 15100)
        self.add(self.pc, 8000, 2)
        payload = self.sync()
        self.assertEqual(self.stats()["prev_price"], 8000)
        for data in (payload, gzip.compress(json.dumps([1, "cloud", []]).encode())):
            with self.assertRaises(ArchiveError):
                import_prices(self.cloud, "pc", self.now.date(), data, "bad")
        self.assertEqual(self.stats()["distinct_days"], 1)
        with self.cloud._connect() as c:
            self.assertEqual(c.execute("SELECT total_price FROM price_observations").fetchone()[0], 15100)

    def test_seed_cannot_mask_or_overwrite_observation(self):
        self.add(self.cloud, 1000, source="chart_seed")
        self.add(self.pc, 14000)
        self.sync()
        self.assertEqual(self.stats()["prev_price"], 14000)
        self.add(self.cloud, 15000)
        self.add(self.cloud, 1200, source="d1_sync")
        data, count = export_prices(self.cloud, "cloud", self.now.date())
        self.assertEqual(count, 1)
        self.assertEqual(json.loads(gzip.decompress(data))[2][0][-2:], [15000, "arca"])

    def test_reviewed_corrections_preserve_audit_and_other_dates(self):
        from history_archive import _check_subset
        old = Path(self.pc.db_path).with_name("old.db")
        for key, ship, day, source, price in (
            ("pid:188563628:vid:3081976219", "free", "2026-12-05", "arca", 1510),
            ("pid:188563628:vid:3081976219", "free", "2026-12-06", "arca", 1510),
            ("pid:8680030286:iid:25197702923", "wow_free", "2026-12-11", "ruliweb", 9900),
        ):
            self.pc.record_observation(key, key.split(":")[1], price, price, shipping_type=ship,
                                       source=source, obs_date=day)
        old.write_bytes(Path(self.pc.db_path).read_bytes())
        self.sync()
        for _ in range(2):
            self.pc = PriceHistoryDB(self.pc.db_path)
        _check_subset(old, Path(self.pc.db_path))
        with self.pc._connect() as conn:
            self.assertEqual([r[0] for r in conn.execute("SELECT total_price FROM price_observations ORDER BY obs_date")],
                             [15100, 1510, 1015280])
            self.assertEqual(conn.execute("SELECT count(*) FROM price_corrections").fetchone()[0], 2)
        with self.cloud._connect() as conn:
            self.assertEqual([r[0] for r in conn.execute("SELECT total_price FROM peer_prices ORDER BY obs_date")],
                             [15100, 1510, 1015280])
