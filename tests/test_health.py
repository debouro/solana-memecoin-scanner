import gzip
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from memebot import health


def _write_hour_file(journal_dir: Path, hour: str, events: list) -> None:
    with gzip.open(journal_dir / f"{hour}.jsonl.gz", "at", encoding="utf-8") as fh:
        for ev in events:
            fh.write(json.dumps(ev) + "\n")


class TestHealth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.now = 1_800_000_000.0

    def tearDown(self):
        self.tmp.cleanup()

    def _hour(self, ts):
        import datetime as _dt
        return _dt.datetime.fromtimestamp(ts, tz=_dt.timezone.utc).strftime("%Y%m%d%H")

    def test_source_counts(self):
        h = self._hour(self.now)
        _write_hour_file(self.dir, h, [
            {"type": "new_token", "event": {"mint": "a"}, "ts": self.now - 10},          # WS
            {"type": "new_token", "event": {"mint": "b", "source": "http_backfill"}, "ts": self.now - 20},
            {"type": "new_token", "event": {"mint": "c", "source": "dexscreener_boosts"}, "ts": self.now - 30},
            {"type": "new_token", "event": {"mint": "old"}, "ts": self.now - 7200},        # hors fenêtre
            {"type": "snapshot", "ts": self.now - 5},
        ])
        counts = health.source_counts(self.dir, self.now)
        self.assertEqual(counts, {"pumpportal_ws": 1, "http_backfill": 1, "dexscreener_boosts": 1})

    def test_ws_freshness(self):
        h = self._hour(self.now)
        _write_hour_file(self.dir, h, [
            {"type": "ws_stats", "stream": "tokens", "ts": self.now - 15},
            {"type": "ws_stats", "stream": "trades", "ts": self.now - 200},
            {"type": "ws_error", "stream": "tokens", "ts": self.now - 5},
        ])
        fresh, errors = health.ws_freshness(self.dir, self.now)
        self.assertEqual(fresh["tokens"], 15)
        self.assertEqual(fresh["trades"], 200)
        self.assertEqual(errors, 1)

    def test_http_ping(self):
        with mock.patch("memebot.health.requests.get") as g:
            g.return_value.status_code = 200
            ok, detail = health.http_ping("https://x.test")
            self.assertTrue(ok)
            self.assertIn("HTTP 200", detail)
        with mock.patch("memebot.health.requests.get", side_effect=TimeoutError("slow")):
            ok, detail = health.http_ping("https://x.test")
            self.assertFalse(ok)

    def test_build_health_section(self):
        h = self._hour(self.now)
        _write_hour_file(self.dir, h, [
            {"type": "new_token", "event": {"mint": "a"}, "ts": self.now - 10},
            {"type": "ws_stats", "stream": "tokens", "ts": self.now - 12},
        ])
        s = SimpleNamespace(journal_dir=str(self.dir), ws_alert_down_s=60.0,
                            pumpfun_api_urls=("https://pump.fun/api",),
                            dexscreener_base_url="https://api.dexscreener.com",
                            solana_rpc_urls=("https://api.mainnet-beta.solana.com",
                                             "https://mainnet.helius-rpc.com/?api-key=X",
                                             "https://solana-mainnet.g.alchemy.com/v2/Y"),
                            request_timeout_s=3.0)
        import sqlite3
        from memebot import db as _db
        conn = _db.connect(":memory:")
        _db.insert_trade(conn, signature="t1", mint="m", ts=self.now - 10, side="buy",
                         sol_amount=1.0, token_amount=2.0, trader="w")
        with mock.patch("memebot.health.requests.get") as g, \
             mock.patch("memebot.health.requests.post") as p:
            g.return_value.status_code = 200
            p.return_value.status_code = 200
            p.return_value.json.return_value = {"result": "ok"}
            txt = health.build_health_section(s, now=self.now, conn=conn)
        self.assertIn("PumpPortal WS tokens", txt)
        self.assertIn("PumpPortal 1", txt)  # 1 coin/1h via WS
        self.assertIn("API pump.fun", txt)
        self.assertIn("DexScreener", txt)
        self.assertIn("RPC Helius", txt)
        self.assertIn("RPC Alchemy", txt)
        self.assertIn("api.mainnet-beta.solana.com", txt)
        self.assertIn("trades/1h", txt)
        # le flux trades n'a aucune stat dans le journal -> affiché muet, pas "actif"
        self.assertIn("WS trades : 🔴 muet (dernier evt aucun evt sur 1 h)", txt)


if __name__ == "__main__":
    unittest.main()
