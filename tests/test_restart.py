import tempfile
import time
import unittest
from pathlib import Path

from memebot import db, restart


class TestRestart(unittest.TestCase):
    def test_plan_paths(self):
        stop, lock = restart.plan_collect_restart("/tmp/proj", "STOP", "memebot.lock")
        self.assertEqual(stop, Path("/tmp/proj/STOP"))
        self.assertEqual(lock, Path("/tmp/proj/memebot.lock"))

    def test_spawn_detached_writes_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            restart.spawn_detached(["/bin/sh", "-c", "echo hello-restart"], tmp, "test.log")
            time.sleep(1.0)
            content = (Path(tmp) / "test.log").read_text()
            self.assertIn("hello-restart", content)

    def test_wait_lock_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "memebot.lock"
            lock.touch()
            self.assertFalse(restart.wait_lock_release(lock, timeout_s=0.2, step_s=0.05))
            lock.unlink()
            self.assertTrue(restart.wait_lock_release(lock, timeout_s=1.0, step_s=0.05))


class TestPendingRestarts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")
        self.now = 1_000_000.0

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_recent_unacked_restart_is_pending(self):
        db.set_meta(self.conn, "last_restart_bot", self.now - 5)
        pending = restart.pending_restarts(self.conn, now=self.now)
        self.assertIn("bot", pending)

    def test_acked_or_old_restart_is_not_pending(self):
        db.set_meta(self.conn, "last_restart_bot", self.now - 5)
        db.set_meta(self.conn, "last_restart_bot_ack", str(self.now - 5))
        db.set_meta(self.conn, "last_restart_collecteur", self.now - 1000)
        pending = restart.pending_restarts(self.conn, now=self.now, window_s=300)
        self.assertEqual(pending, {})

    def test_invalid_value_ignored(self):
        db.set_meta(self.conn, "last_restart_bot", "pas-un-nombre")
        self.assertEqual(restart.pending_restarts(self.conn, now=self.now), {})


if __name__ == "__main__":
    unittest.main()
