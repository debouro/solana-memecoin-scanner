import os
import tempfile
import time
import unittest
from pathlib import Path

from memebot.journal import Journal


class TestJournal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = Journal(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_and_replay(self):
        self.journal.append({"type": "new_token", "mint": "A"})
        self.journal.append({"type": "trade", "mint": "A", "ts": 123.0})
        events = sorted(self.journal.iter_events(), key=lambda e: e["ts"])
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["ts"], 123.0)
        self.assertEqual(events[0]["type"], "trade")
        self.assertEqual(events[1]["type"], "new_token")
        self.assertGreater(events[1]["ts"], 123.0)  # ts ajouté automatiquement

    def test_enforce_limits_removes_old_files(self):
        old = Path(self.tmp.name) / "202001010000.jsonl.gz"
        old.write_bytes(b"x")
        old_ts = time.time() - 90 * 86400
        os.utime(old, (old_ts, old_ts))
        self.journal.append({"type": "recent"})
        summary = self.journal.enforce_limits(keep_days=60, max_mb=12000)
        self.assertEqual(summary["removed_files"], 1)
        self.assertEqual(len(list(self.journal.iter_events())), 1)

    def test_enforce_limits_warns_near_cap(self):
        self.journal.append({"type": "x"})
        summary = self.journal.enforce_limits(keep_days=60, max_mb=0)
        self.assertTrue(summary["warning"])


if __name__ == "__main__":
    unittest.main()
