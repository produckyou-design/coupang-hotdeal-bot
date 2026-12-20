import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import requests

from history_archive import Archive, ArchiveError, begin, inspect_db, readonly
from price_history import PriceHistoryDB


class HistoryArchiveTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "price_history.db"
        self.db = PriceHistoryDB(str(self.path))
        self.now = datetime(2026, 12, 1, tzinfo=timezone(timedelta(hours=9)))
        self.db.record_observation("pid:1001:vid:1", "1", 2000, 2000, shipping_type="free", now=self.now)
        self.db.record_published("pid:1001:vid:1", "1", 2000, 2000, now=self.now)
        secrets = patch.dict(os.environ, CLICK_TRACKER_API_KEY="test", CLICK_TRACKER_BASE_URL="https://test.invalid")
        secrets.start()
        self.addCleanup(secrets.stop)
        self.payload = None
        self.metadata = {}
        mock = patch("history_archive.requests.request", side_effect=self.request)
        self.network = mock.start()
        self.addCleanup(mock.stop)

    def request(self, method, url, headers, **kwargs):
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(headers["Authorization"], "Bearer test")
        response = requests.Response()
        response._content_consumed = True
        if method == "PUT":
            self.assertEqual(headers["X-Previous"], self.metadata.get("ETag", "empty"))
            self.payload = kwargs["data"].read()
            self.metadata = {"ETag": headers["X-Digest"], "X-Digest": headers["X-Digest"],
                             "X-History": headers["X-History"]}
            response.status_code = 204
        else:
            response.status_code = 404 if self.payload is None else 200
            response.headers.update(self.metadata)
            response._content = self.payload
        return response

    def test_migrate_once_and_repeated_sales_survive(self):
        with self.db._connect() as conn:
            conn.execute("DROP TABLE publication_history")
        db = PriceHistoryDB(str(self.path))
        self.assertEqual(inspect_db(self.path), (1, 1, 1))
        for _ in range(2):
            db.record_published("pid:1001:vid:1", "1", 1700, 1700, now=self.now + timedelta(days=1))
        db.prune_old_records(now=self.now + timedelta(days=3000))
        self.assertEqual(PriceHistoryDB(str(self.path)).get_last_published("pid:1001:vid:1")["sale_price"], 1700)
        self.assertEqual(inspect_db(self.path), (1, 1, 2))

    def test_cache_miss_and_corrupt_disk(self):
        begin(self.path, "cloud")
        path = self.root / "cache.db"
        self.assertEqual(Archive(path, "cloud").prepare(), "restored")
        self.assertEqual(inspect_db(path), (1, 1, 1))
        path.write_bytes(b"broken")
        self.assertEqual(Archive(path, "cloud").prepare(), "restored")
        self.assertEqual(inspect_db(path), (1, 1, 1))
        self.assertEqual(next(self.root.glob(".history-recovery-*/cache.db")).read_bytes(), b"broken")

    def test_corrupt_response_cannot_replace_file(self):
        begin(self.path, "pc")
        self.payload = self.payload[:-4]
        path = self.root / "empty.db"
        path.touch()
        with self.assertRaises(ArchiveError):
            Archive(path, "pc").prepare()
        self.assertEqual(path.read_bytes(), b"")

    def test_disconnected_empty_database_never_bootstraps(self):
        with self.assertRaises(ArchiveError):
            begin(self.root / "missing.db", "pc")
        self.network.side_effect = requests.Timeout()
        self.assertIsNone(begin(self.path, "pc"))
        with self.assertRaises(sqlite3.OperationalError):
            begin(self.root / "missing.db", "pc")

    def test_stale_copy_restored_but_local_changes_protected(self):
        archive = begin(self.path, "cloud")
        old = self.root / "old.db"
        old.write_bytes(self.path.read_bytes())
        self.db.record_observation("pid:1001:vid:1", "1", 1800, 1800, shipping_type="free", now=self.now)
        archive.backup()
        self.assertEqual(Archive(old, "cloud").prepare(), "restored")
        with readonly(old) as db:
            self.assertEqual(db.execute("SELECT total_price FROM price_observations").fetchone()[0], 1800)
        PriceHistoryDB(str(old)).record_observation("pid:1001:vid:1", "1", 1600, 1600, shipping_type="free", now=self.now)
        self.db.record_published("b", "2", 4000, 4000, now=self.now)
        archive.backup()
        with self.assertRaises(ArchiveError):
            Archive(old, "cloud").prepare()
        self.assertEqual(inspect_db(old), (1, 1, 1))
