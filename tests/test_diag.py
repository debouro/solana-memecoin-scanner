import gzip
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from memebot import db, diag


class TestDiag(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.conn = db.connect(self.dir / "t.db")
        self.now = 1_800_000_000.0
        self.settings = SimpleNamespace(
            database_path=str(self.dir / "t.db"),
            journal_dir=str(self.dir),
            mcap_thresholds_usd=(12000.0,),
            min_coins_for_verdict=100,
            paper_only=True,
            allow_unvalidated_alerts=False,
            ws_alert_down_s=180.0,
            ws_alert_down_trades_s=240.0,
            pumpfun_api_urls=("https://pump.fun/api",),
            dexscreener_base_url="https://api.dexscreener.com",
            request_timeout_s=3.0,
        )

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _hour(self, ts):
        import datetime as _dt
        return _dt.datetime.fromtimestamp(ts, tz=_dt.timezone.utc).strftime("%Y%m%d%H")

    def _journal(self, events):
        with gzip.open(self.dir / f"{self._hour(self.now)}.jsonl.gz", "at", encoding="utf-8") as fh:
            for ev in events:
                fh.write(json.dumps(ev) + "\n")

    def test_build_diag_sections(self):
        db.insert_coin(self.conn, "A", "n", "s", "c", self.now - 60, curve_type="standard")
        db.insert_snapshot(self.conn, mint="A", ts=self.now - 60, trigger="mcap_12000",
                           mcap_usd=13000.0, price_usd=1e-6, holders=10, top10_weight=0.2, creator_share=0.05)
        db.add_gap(self.conn, mint="A", start_ts=self.now - 7200, end_ts=self.now - 3600, kind="restart_gap")
        db.set_meta(self.conn, "owner_chat_id", 42)
        self._journal([
            {"type": "new_token", "event": {"mint": "A"}, "ts": self.now - 30},
            {"type": "ws_stats", "stream": "tokens", "ts": self.now - 10},
            {"type": "rpc_batch_error", "error": "403", "ts": self.now - 5},
        ])
        with mock.patch("memebot.health.requests.get") as g, \
             mock.patch("memebot.diag.subprocess.run") as sr, \
             mock.patch("memebot.diag.shutil.disk_usage") as du:
            g.return_value.status_code = 200
            g.return_value.json.return_value = []
            sr.return_value.stdout = "abc1234\n"
            du.return_value = SimpleNamespace(free=50 * 10**9)
            txt = diag.build_diag(self.conn, self.settings, now=self.now)
        self.assertIn("/diag", txt)
        self.assertIn("PumpPortal WS tokens", txt)      # sources live
        self.assertIn("coins", txt) and self.assertIn("30min", txt)  # rythmes
        self.assertIn("rpc_batch_error: 1", txt)         # erreurs 1h
        self.assertIn("restart_gap", txt)                # trous
        self.assertIn("Prêt pour analyze", txt)          # readiness
        self.assertIn("PAPER ✅", txt)                    # sécurité
        self.assertLess(len(txt), 4096)                  # tient dans un message Telegram


if __name__ == "__main__":
    unittest.main()
