import os
import subprocess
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
            proc = restart.spawn_detached(["/bin/sh", "-c", "echo hello-restart"], tmp, "test.log")
            proc.wait(timeout=5)
            content = (Path(tmp) / "test.log").read_text()
            self.assertIn("hello-restart", content)

    def test_wait_lock_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "memebot.lock"
            lock.touch()
            self.assertFalse(restart.wait_lock_release(lock, timeout_s=0.2, step_s=0.05))
            lock.unlink()
            self.assertTrue(restart.wait_lock_release(lock, timeout_s=1.0, step_s=0.05))

    def test_run_group_ok(self):
        ok, out = restart._run_group(["/bin/sh", "-c", "echo hello-group"], "/tmp", 10)
        self.assertTrue(ok)
        self.assertIn("hello-group", out)

    def test_run_group_timeout_tue_tout_le_groupe(self):
        # régression /maj bloqué 30 min : un fils + un petit-fils bloqués doivent être tués
        with tempfile.TemporaryDirectory() as tmp:
            t0 = time.time()
            ok, out = restart._run_group(
                ["/bin/sh", "-c", "sleep 60 & sleep 60"], tmp, 1,
            )
            elapsed = time.time() - t0
            self.assertFalse(ok)
            self.assertIn("timeout", out)
            self.assertLess(elapsed, 10)  # ne bloque PAS 60 s
            # plus aucun sleep 60 restant (le groupe entier a été tué)
            r = subprocess.run(["/bin/sh", "-c", "ps -eo args | grep '[s]leep 60' || true"],
                               capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), "")

    def test_collecteur_state_verrou_perime_pas_running(self):
        # régression faux 🟢 : verrou présent mais pid mort -> PAS "running"
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "t.db")
            lock = Path(tmp) / "memebot.lock"
            lock.write_text("4000000")  # pid inexistant
            self.assertEqual(restart.collecteur_state(conn, tmp, now=1_000_000.0), "down")
            lock.write_text(str(__import__("os").getpid()))  # pid vivant (ce test)
            self.assertEqual(restart.collecteur_state(conn, tmp, now=1_000_000.0), "running")
            conn.close()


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


def _git(cwd, *args):
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=str(cwd), check=True, capture_output=True,
    )


class TestGitPull(unittest.TestCase):
    def _make_repos(self, tmp):
        # origine = dépôt bare (sinon git refuse le push vers une branche checkout)
        _git(tmp, "init", "--bare", "origin.git")
        seed = Path(tmp) / "seed"
        _git(tmp, "clone", "origin.git", "seed")
        (seed / "f.txt").write_text("v1\n")
        _git(seed, "add", ".")
        _git(seed, "commit", "-m", "v1")
        _git(seed, "push", "origin", "HEAD")
        clone1 = Path(tmp) / "clone1"
        clone2 = Path(tmp) / "clone2"
        _git(tmp, "clone", "origin.git", "clone1")
        _git(tmp, "clone", "origin.git", "clone2")
        return seed, clone1, clone2

    def test_pull_fast_forward_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, clone1, clone2 = self._make_repos(tmp)
            (clone2 / "f.txt").write_text("v1\nv2\n")
            _git(clone2, "add", ".")
            _git(clone2, "commit", "-m", "v2")
            _git(clone2, "push")
            ok, out = restart.git_pull(clone1)
            self.assertTrue(ok, out)
            self.assertIn("v2", (clone1 / "f.txt").read_text())

    def test_pull_fails_when_not_fast_forward(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, clone1, clone2 = self._make_repos(tmp)
            (clone1 / "f.txt").write_text("local\n")
            _git(clone1, "add", ".")
            _git(clone1, "commit", "-m", "local")
            (clone2 / "f.txt").write_text("v1\nv2\n")
            _git(clone2, "add", ".")
            _git(clone2, "commit", "-m", "v2")
            _git(clone2, "push")
            ok, out = restart.git_pull(clone1)
            self.assertFalse(ok)

    def test_pull_fails_outside_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            ok, out = restart.git_pull(tmp)
            self.assertFalse(ok)
            self.assertTrue(out)


class TestStopCollect(unittest.TestCase):
    def test_stop_releases_lock(self):
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "memebot.lock"
            lock.touch()

            def release():
                time.sleep(0.5)
                lock.unlink()

            threading.Thread(target=release, daemon=True).start()
            self.assertTrue(restart.stop_collect(tmp, timeout_s=5.0))
            self.assertTrue((Path(tmp) / "STOP").exists())

    def test_stop_timeout_when_lock_never_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "memebot.lock").touch()
            self.assertFalse(restart.stop_collect(tmp, timeout_s=0.3))


class TestRestartCollect(unittest.TestCase):
    def test_default_cmd_prefers_venv_python(self):
        # la relance par défaut doit utiliser le venv (dépendances installées), pas python3 système
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(restart.default_collect_cmd(tmp),
                             ["python3", "-m", "memebot.cli", "collect"])
            venv_bin = Path(tmp) / ".venv" / "bin"
            venv_bin.mkdir(parents=True)
            (venv_bin / "python").touch()
            self.assertEqual(restart.default_collect_cmd(tmp),
                             [str(venv_bin / "python"), "-m", "memebot.cli", "collect"])

    def test_stop_file_removed_before_relaunch(self):
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "memebot.lock"
            lock.touch()

            def release():
                time.sleep(0.5)
                lock.unlink()

            threading.Thread(target=release, daemon=True).start()
            ok = restart.restart_collect(tmp, cmd=["/bin/sh", "-c", "echo ok"], log_name="c.log")
            self.assertTrue(ok)
            self.assertFalse((Path(tmp) / "STOP").exists())  # STOP supprimé avant relance
            content = ""
            for _ in range(30):  # attendre que le fils écrive son log
                log_path = Path(tmp) / "c.log"
                if log_path.exists():
                    content = log_path.read_text()
                    if "ok" in content:
                        break
                time.sleep(0.1)
            self.assertIn("ok", content)

    def test_sigterm_fallback_when_collector_ignores_stop(self):
        # verrou tenu par un processus vivant qui ne lit pas STOP : SIGTERM -> il meurt -> relance OK
        with tempfile.TemporaryDirectory() as tmp:
            sleeper = subprocess.Popen(["/bin/sh", "-c", "sleep 60"])
            (Path(tmp) / "memebot.lock").write_text(str(sleeper.pid))
            ok = restart.restart_collect(tmp, cmd=["/bin/sh", "-c", "echo ok"], log_name="c.log",
                                         timeout_s=0.2, term_wait_s=3.0, kill_wait_s=1.0)
            self.assertTrue(ok)
            self.assertFalse((Path(tmp) / "STOP").exists())
            sleeper.wait(timeout=5)  # le SIGTERM l'a tué
            self.assertIsNotNone(sleeper.poll())


class TestCollecteurState(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.conn = db.connect(self.dir / "t.db")
        self.now = 1_000_000.0

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_running_when_lock_present_and_pid_alive(self):
        import os
        (self.dir / "memebot.lock").write_text(str(os.getpid()))  # pid vivant (ce test)
        self.assertEqual(restart.collecteur_state(self.conn, self.dir, now=self.now), "running")

    def test_stale_lock_dead_pid_is_not_running(self):
        # régression faux 🟢 : verrou présent mais processus mort -> down (pas "running")
        (self.dir / "memebot.lock").write_text("4000000")
        self.assertEqual(restart.collecteur_state(self.conn, self.dir, now=self.now), "down")

    def test_down_without_lock_and_without_recent_meta(self):
        self.assertEqual(restart.collecteur_state(self.conn, self.dir, now=self.now), "down")

    def test_restarting_within_grace_after_restart_meta(self):
        db.set_meta(self.conn, "last_restart_collecteur", self.now - 10)
        self.assertEqual(restart.collecteur_state(self.conn, self.dir, now=self.now, grace_s=120), "restarting")

    def test_down_when_meta_older_than_grace(self):
        db.set_meta(self.conn, "last_stop_collecteur", self.now - 500)
        self.assertEqual(restart.collecteur_state(self.conn, self.dir, now=self.now, grace_s=120), "down")


class TestStaleLock(unittest.TestCase):
    def _dead_pid(self):
        proc = subprocess.Popen(["/bin/sh", "-c", "exit 0"])
        proc.wait()
        return proc.pid

    def test_lock_pid_alive(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "memebot.lock"
            lock.write_text(str(os.getpid()))
            self.assertTrue(restart.lock_pid_alive(lock))
            lock.write_text(str(self._dead_pid()))
            self.assertFalse(restart.lock_pid_alive(lock))
            lock.write_text("pas-un-pid")
            self.assertFalse(restart.lock_pid_alive(lock))

    def test_instance_lock_ignores_stale_lock(self):
        from memebot.collector import InstanceLock
        with tempfile.TemporaryDirectory() as tmp:
            lock = InstanceLock(str(Path(tmp) / "memebot.lock"))
            Path(lock.path).write_text(str(self._dead_pid()))
            self.assertTrue(lock.acquire())  # verrou périmé -> remplacé
            self.assertEqual(Path(lock.path).read_text(), str(os.getpid()))
            lock2 = InstanceLock(str(lock.path))
            self.assertFalse(lock2.acquire())  # verrou vivant (nous) -> refusé
            lock.release()

    def test_restart_collect_cleans_stale_lock(self):
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "memebot.lock"
            lock.write_text(str(self._dead_pid()))  # verrou périmé, aucun processus vivant
            ok = restart.restart_collect(tmp, cmd=["/bin/sh", "-c", "echo ok"], log_name="c.log", timeout_s=2.0)
            self.assertTrue(ok)
            self.assertFalse((Path(tmp) / "STOP").exists())


class TestPipInstall(unittest.TestCase):
    def test_fails_cleanly_without_requirements_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            ok, out = restart.pip_install(tmp, timeout_s=30)
            self.assertFalse(ok)
            self.assertTrue(out)


class TestStateEmoji(unittest.TestCase):
    def test_mapping(self):
        self.assertEqual(restart.state_emoji("running"), "🟢")
        self.assertEqual(restart.state_emoji("restarting"), "🟡")
        self.assertEqual(restart.state_emoji("down"), "🔴")
        self.assertEqual(restart.state_emoji("inconnu"), "⚪")


class TestCertifiEnv(unittest.TestCase):
    def test_returns_dict_and_sets_ssl_cert_file_when_certifi_available(self):
        env = restart.certifi_env({})
        self.assertIsInstance(env, dict)
        try:
            import certifi  # noqa: F401
            self.assertIn("SSL_CERT_FILE", env)
        except ImportError:
            pass  # certifi absent : on ne plante pas


if __name__ == "__main__":
    unittest.main()
