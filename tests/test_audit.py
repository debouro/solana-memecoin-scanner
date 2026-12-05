import tempfile
import time
import unittest
from pathlib import Path

from memebot import audit, db


class FakeApi:
    def __init__(self, pages):
        self.pages = pages
        self.calls = 0

    def latest_coins(self, limit=100, offset=0):
        self.calls += 1
        return self.pages.get(offset, [])


class TestAudit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")
        self.now = time.time()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _coin(self, mint, age_s):
        return {"mint": mint, "created_timestamp": int((self.now - age_s) * 1000),
                "name": "n", "symbol": "s"}

    def test_missing_detected(self):
        api = FakeApi({0: [self._coin("A", 60), self._coin("B", 120)], 100: []})
        db.insert_coin(self.conn, "A", "n", "s", "c", self.now - 60)
        rep = audit.audit_coverage(self.conn, api, window_s=3600)
        self.assertEqual(rep["api_coins"], 2)
        self.assertEqual(rep["db_coins_window"], 1)
        self.assertEqual(rep["missing"], ["B"])

    def test_out_of_window_stops_paging(self):
        api = FakeApi({0: [self._coin("A", 10), self._coin("OLD", 7200)],
                       100: [self._coin("C", 5)]})
        rep = audit.audit_coverage(self.conn, api, window_s=3600)
        self.assertEqual(rep["api_coins"], 1)  # la page suivante n'est jamais lue
        self.assertEqual(api.calls, 1)

    def test_read_only(self):
        api = FakeApi({0: [self._coin("A", 10), self._coin("B", 20)], 100: []})
        before = self.conn.execute("SELECT COUNT(*) FROM coins").fetchone()[0]
        audit.audit_coverage(self.conn, api, window_s=3600)
        after = self.conn.execute("SELECT COUNT(*) FROM coins").fetchone()[0]
        self.assertEqual(before, after)

    def test_api_errors_do_not_crash(self):
        class FlakyApi:
            def __init__(self):
                self.calls = 0

            def latest_coins(self, limit=100, offset=0):
                self.calls += 1
                if offset == 0:
                    raise ValueError("page HTML (challenge)")
                if self.calls >= 3:
                    raise ValueError("429")
                return []

        rep = audit.audit_coverage(self.conn, FlakyApi(), window_s=3600)
        self.assertEqual(rep["api_coins"], 0)
        self.assertGreaterEqual(rep["api_errors"], 1)
        self.assertEqual(rep["missing"], [])

    def test_format_report(self):
        rep = {"window_s": 86400.0, "api_coins": 10, "db_coins_window": 8, "missing": ["m1", "m2"]}
        txt = audit.format_report(rep)
        self.assertIn("Manquants", txt)
        self.assertIn("m1", txt)


if __name__ == "__main__":
    unittest.main()
