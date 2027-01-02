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

    def test_ruliweb_109690_correction_and_subset_check(self):
        from history_archive import _check_subset
        key = "pid:8957533803:vid:93188784266"
        old = Path(self.pc.db_path).with_name("old_rw.db")
        self.pc.record_observation(key, "8957533803", 20400, 20400, shipping_type="free",
                                   source="ruliweb", obs_date="2026-12-07")
        old.write_bytes(Path(self.pc.db_path).read_bytes())
        # Cloud copy already has correct 31,900
        self.cloud.record_observation(key, "8957533803", 31900, 31900, shipping_type="free",
                                      source="ruliweb", obs_date="2026-12-07")
        self.sync()
        for _ in range(2):
            self.pc = PriceHistoryDB(self.pc.db_path)
        _check_subset(old, Path(self.pc.db_path))
        with self.pc._connect() as conn:
            row = conn.execute(
                "SELECT total_price, orig_price FROM price_observations WHERE option_key=?", (key,)
            ).fetchone()
            self.assertEqual((row[0], row[1]), (31900, 59800))
            corr = conn.execute(
                "SELECT post, old_price, confirmed_price FROM price_corrections"
            ).fetchall()
            self.assertEqual([tuple(r) for r in corr], [("ruliweb_109690", 20400, 31900)])
        with self.cloud._connect() as conn:
            self.assertEqual(conn.execute("SELECT total_price FROM peer_prices").fetchone()[0], 31900)
            self.assertEqual(conn.execute("SELECT total_price FROM price_observations").fetchone()[0], 31900)
            self.assertEqual(conn.execute("SELECT count(*) FROM price_corrections").fetchone()[0], 0)

    def test_sanitize_historical_unit_metrics_and_subset_check(self):
        from history_archive import _check_subset
        # Seed legacy corrupted rows directly via SQL (bypassing new record_observation guards)
        with self.pc._connect() as conn:
            rows = [
                # OOB unit_bucket: 스파클 종이컵 185ml
                ("pid:9055230703:vid:93553714655", "9055230703", "2026-12-06", "free", 9690, 9690, 0, 0, "living", "catbest_shadow", "per_100ml", 5237.84, "water", "2026-12-06T10:00:00+09:00"),
                # Absurd metrics
                ("pid:8350616562:vid:91143810348", "8350616562", "2026-12-06", "wow_free", 9780, 9780, 0, 0, "general", "goldbox_auto", "per_100ml", 0.08, "", "2026-12-06T10:00:00+09:00"),
                ("pid:6991018799:vid:90069885265", "6991018799", "2026-12-06", "wow_free", 5600, 5600, 0, 0, "living", "catbest_shadow", "per_100ml", 1.39, "", "2026-12-06T10:00:00+09:00"),
                ("pid:7972519480:vid:93404213670", "7972519480", "2026-12-06", "wow_free", 9990, 9990, 0, 0, "general", "catbest_shadow", "per_100g", 8.32, "", "2026-12-06T10:00:00+09:00"),
                ("pid:7800453299:vid:85659198502", "7800453299", "2026-12-06", "wow_free", 5400, 5400, 0, 0, "general", "catbest_shadow", "per_100g", 9000000.0, "", "2026-12-06T10:00:00+09:00"),
                # 멸균우유 24x implied_qty outlier vs 3 consensus rows
                ("pid:4884130139:vid:85948638545", "4884130139", "2026-12-10", "free", 15610, 15610, 0, 0, "food", "it_seed_shadow", "per_100ml", 325.21, "milk_soy", "2026-12-10T10:00:00+09:00"),
                ("pid:4884130139:vid:85948638545", "4884130139", "2026-12-11", "free", 15610, 15610, 0, 0, "food", "it_seed_shadow", "per_100ml", 325.21, "milk_soy", "2026-12-11T10:00:00+09:00"),
                ("pid:4884130139:vid:85948638545", "4884130139", "2026-12-12", "free", 15610, 15610, 0, 0, "food", "it_seed_shadow", "per_100ml", 325.21, "milk_soy", "2026-12-12T10:00:00+09:00"),
                ("pid:4884130139:vid:85948638545", "4884130139", "2026-12-15", "free", 15610, 15610, 0, 0, "food", "direct_tracker", "per_100ml", 13.55, "", "2026-12-15T10:00:00+09:00"),
                # 코멧 종이컵 per_100ml vs per_개 conflict
                ("pid:8194763460:vid:95970214257", "8194763460", "2026-12-01", "wow_free", 9990, 9990, 0, 0, "living", "catbest_shadow", "per_100ml", 5400.0, "", "2026-12-01T10:00:00+09:00"),
                ("pid:8194763460:vid:95970214257", "8194763460", "2026-12-07", "wow_free", 9990, 9990, 0, 0, "living", "goldbox_auto", "per_개", 9.99, "", "2026-12-07T10:00:00+09:00"),
            ]
            conn.executemany(
                """INSERT INTO price_observations
                (option_key, product_id, obs_date, shipping_type, total_price, sale_price,
                 shipping_fee, orig_price, category, source, metric_type, metric_value, unit_bucket, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                rows,
            )
        old = Path(self.pc.db_path).with_name("old_metrics.db")
        old.write_bytes(Path(self.pc.db_path).read_bytes())
        db = PriceHistoryDB(self.pc.db_path)
        _check_subset(old, Path(self.pc.db_path))
        audit = db.audit_integrity()
        self.assertEqual(audit["oob_unit_bucket"], 0)
        self.assertEqual(audit["absurd_metrics"], 0)
        self.assertEqual(audit["implied_qty_conflicts"], 0)
        self.assertEqual(audit["total_rows"], len(rows))
        with db._connect() as conn:
            milk = conn.execute(
                "SELECT obs_date, metric_value, unit_bucket FROM price_observations WHERE option_key='pid:4884130139:vid:85948638545' ORDER BY obs_date"
            ).fetchall()
            self.assertEqual([(r[0], r[1], r[2]) for r in milk], [
                ("2026-12-10", 325.21, "milk_soy"),
                ("2026-12-11", 325.21, "milk_soy"),
                ("2026-12-12", 325.21, "milk_soy"),
                ("2026-12-15", None, ""),
            ])
            cup = conn.execute(
                "SELECT obs_date, metric_type, metric_value FROM price_observations WHERE option_key='pid:8194763460:vid:95970214257' ORDER BY obs_date"
            ).fetchall()
            self.assertEqual([(r[0], r[1], r[2]) for r in cup], [
                ("2026-12-01", "", None),
                ("2026-12-07", "per_개", 9.99),
            ])
            cup_w = conn.execute(
                "SELECT metric_type, metric_value, unit_bucket FROM price_observations WHERE option_key='pid:9055230703:vid:93553714655'"
            ).fetchone()
            self.assertEqual(tuple(cup_w), ("", None, ""))

    def test_record_observation_and_bucket_stats_reject_bad_metrics(self):
        key = "pid:4884130139:vid:85948638545"
        for age in (3, 2):
            self.pc.record_observation(
                key, "4884130139", 15610, 15610, shipping_type="wow_free", source="it_seed_shadow",
                metric_type="per_100ml", metric_value=325.21, unit_bucket="milk_soy",
                now=self.now - timedelta(days=age),
            )
        # Conflicting 24x implied quantity should keep total_price but clear metric_value & unit_bucket
        self.pc.record_observation(
            key, "4884130139", 15610, 15610, shipping_type="wow_free", source="direct_tracker",
            metric_type="per_100ml", metric_value=13.55, unit_bucket="milk_soy",
            now=self.now - timedelta(days=1),
        )
        # Absurd metric value should keep total_price but clear metric_value
        self.pc.record_observation(
            "pid:7800453299:vid:85659198502", "7800453299", 5400, 5400, shipping_type="wow_free",
            source="catbest_shadow", metric_type="per_100g", metric_value=9000000.0,
            now=self.now - timedelta(days=1),
        )
        with self.pc._connect() as conn:
            r1 = conn.execute(
                "SELECT total_price, metric_type, metric_value, unit_bucket FROM price_observations WHERE option_key=? AND obs_date=?",
                (key, (self.now - timedelta(days=1)).strftime("%Y-%m-%d")),
            ).fetchone()
            self.assertEqual(tuple(r1), (15610, "", None, ""))
            r2 = conn.execute(
                "SELECT total_price, metric_type, metric_value FROM price_observations WHERE option_key='pid:7800453299:vid:85659198502'"
            ).fetchone()
            self.assertEqual(tuple(r2), (5400, "", None))

        # get_unit_bucket_stats filters invalid rows before MIN per option_key
        for idx in range(3):
            self.pc.record_observation(
                f"pid:500{idx}:vid:1", f"500{idx}", 10000, 10000, shipping_type="free", source="catbest_shadow",
                metric_type="per_100ml", metric_value=40.0 + idx, unit_bucket="water",
                now=self.now - timedelta(days=1),
            )
        with self.pc._connect() as conn:
            conn.execute(
                """INSERT INTO price_observations
                (option_key, product_id, obs_date, shipping_type, total_price, sale_price,
                 shipping_fee, orig_price, category, source, metric_type, metric_value, unit_bucket, created_at)
                VALUES ('pid:5000:vid:1','5000',?,'free',10000,10000,0,0,'food','catbest_shadow','per_100ml',0.5,'water',?)""",
                ((self.now - timedelta(days=2)).strftime("%Y-%m-%d"), self.now.isoformat()),
            )
        st = self.pc.get_unit_bucket_stats("water", "per_100ml", min_samples=3, now=self.now)
        self.assertEqual(st["p50"], 41.0)
        self.assertEqual(st["sample_count"], 3)

    def test_single_day_outlier_and_chart_seed_isolation_preserve_real_drops(self):
        # 1) Isolated 1-day >=3x spike (68,900 + 7 days of 19,800) is isolated at query time
        spike_key = "pid:8369793508:vid:96458845018"
        self.pc.record_observation(spike_key, "8369793508", 68900, 68900, shipping_type="wow_free",
                                   source="catbest_shadow", now=self.now - timedelta(days=8))
        for age in range(7, 0, -1):
            self.pc.record_observation(spike_key, "8369793508", 19800, 19800, shipping_type="wow_free",
                                       source="catbest_shadow", now=self.now - timedelta(days=age))
        prior = self.pc.get_prior_price_stats(spike_key, "wow_free", now=self.now)
        self.assertEqual((prior["min_price"], prior["median_price"], prior["max_price"], prior["distinct_days"]),
                         (19800, 19800, 19800, 7))
        base = self.pc.get_observed_baseline(spike_key, "wow_free", now=self.now)
        self.assertEqual((base["min_price"], base["max_price"], base["distinct_days"]), (19800, 19800, 7))
        series = self.pc.get_option_price_series(spike_key, "wow_free", now=self.now)
        self.assertEqual([p for _, p in series], [19800] * 7)

        # 2) chart_seed 2x+ conflicting with 3+ measured days is ignored
        seed_key = "pid:205065505:vid:95520356413"
        self.pc.record_observation(seed_key, "205065505", 5020, 5020, shipping_type="wow_free",
                                   source="chart_seed", now=self.now - timedelta(days=5))
        for age in range(4, 0, -1):
            self.pc.record_observation(seed_key, "205065505", 10680, 10680, shipping_type="wow_free",
                                       source="catbest_shadow", now=self.now - timedelta(days=age))
        sp = self.pc.get_prior_price_stats(seed_key, "wow_free", now=self.now)
        self.assertEqual((sp["min_price"], sp["median_price"], sp["distinct_days"]), (10680, 10680, 4))

        # 3) Genuine 2.0x swing (삼다수) is NEVER excluded
        water_key = "pid:9725928327:vid:96037369200"
        for age in (6, 5, 4, 3):
            self.pc.record_observation(water_key, "9725928327", 19500, 19500, shipping_type="free",
                                       source="catbest_shadow", now=self.now - timedelta(days=age))
        self.pc.record_observation(water_key, "9725928327", 9750, 9750, shipping_type="free",
                                   source="catbest_shadow", now=self.now - timedelta(days=1))
        wp = self.pc.get_prior_price_stats(water_key, "free", now=self.now)
        self.assertEqual((wp["min_price"], wp["max_price"], wp["distinct_days"]), (9750, 19500, 5))

        # 4) Corroborated multi-day 3x+ drop is NEVER excluded
        multi_key = "pid:777:vid:1"
        for age in (6, 5, 4):
            self.pc.record_observation(multi_key, "777", 30000, 30000, shipping_type="free",
                                       source="catbest_shadow", now=self.now - timedelta(days=age))
        for age in (2, 1):
            self.pc.record_observation(multi_key, "777", 9000, 9000, shipping_type="free",
                                       source="catbest_shadow", now=self.now - timedelta(days=age))
        mp = self.pc.get_prior_price_stats(multi_key, "free", now=self.now)
        self.assertEqual((mp["min_price"], mp["max_price"], mp["distinct_days"]), (9000, 30000, 5))

        self.assertEqual(self.pc.audit_integrity()["isolated_3x_price_outliers"], 1)
        self.assertEqual(self.cloud.audit_integrity(), {
            "total_rows": 0, "oob_unit_bucket": 0, "absurd_metrics": 0, "implied_qty_conflicts": 0,
            "isolated_3x_price_outliers": 0, "chart_seed_2x_conflicts": 0, "peer_3x_conflicts": 0,
            "price_corrections": 0, "metric_corrections": 0,
            "samples": {
                "oob_unit_bucket": [], "absurd_metrics": [], "implied_qty_conflicts": [],
                "isolated_3x_price_outliers": [], "chart_seed_2x_conflicts": [], "peer_3x_conflicts": [],
            },
        })

    def test_verified_samples_sync_recovers_7_to_9_day_sample_count_and_product_lookup(self):
        # PC records 7 distinct days with multiple samples per day (total 14 >= 10)
        key = "pid:99887766:vid:11223344"
        for age in range(7, 0, -1):
            base_dt = self.now - timedelta(days=age)
            self.pc.record_observation(key, "99887766", 15000, 15000, shipping_type="wow_free", source="catbest_shadow", now=base_dt)
            self.pc.record_observation(key, "99887766", 15200, 15200, shipping_type="wow_free", source="catbest_shadow", now=base_dt + timedelta(hours=2))
        self.sync()
        stats = self.cloud.get_prior_price_stats(key, "wow_free", now=self.now)
        self.assertEqual(stats["distinct_days"], 7)
        self.assertGreaterEqual(stats["sample_count"], 14)
        base = self.cloud.get_observed_baseline(key, "wow_free", now=self.now, min_days=7)
        self.assertEqual(base["distinct_days"], 7)
        self.assertGreaterEqual(base["sample_count"], 14)
        # lookup_recent_option_for_product finds synced peer option key without Search API
        found = self.cloud.lookup_recent_option_for_product("99887766", now=self.now)
        self.assertIsNotNone(found)
        self.assertEqual(found["vendor_item_id"], "11223344")
