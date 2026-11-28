import tempfile
import time
import unittest
from pathlib import Path

from memebot import restart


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


if __name__ == "__main__":
    unittest.main()
