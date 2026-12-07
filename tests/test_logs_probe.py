import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from memebot import db
from memebot.sources.solana_rpc import SolanaRpcSource
from tools.logs_probe import curve_pda, recent_decision_mints

PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
MINT = "So11111111111111111111111111111111111111112"


class TestLogsProbeHelpers(unittest.TestCase):
    def test_curve_pda_matches_rpc_source(self):
        rpc = SolanaRpcSource(["https://x"], PROGRAM)
        self.assertEqual(curve_pda(MINT, PROGRAM), rpc.bonding_curve_address(MINT))

    def test_recent_decision_mints_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "t.db")
            conn = sqlite3.connect(path)
            db.init_db(conn)
            now = time.time()
            for i, m in enumerate(["A", "B", "C"]):
                db.insert_coin(conn, m, "n", "s", "c", now - 100 + i)
                db.insert_snapshot(conn, mint=m, ts=now - 60 + i, trigger="mcap_12000",
                                   mcap_usd=12000.0, price_usd=1.0, holders=None,
                                   top10_weight=None, creator_share=None)
            # vieux snapshot (hors fenêtre 24 h) -> exclu
            db.insert_coin(conn, "OLD", "n", "s", "c", now - 100000)
            db.insert_snapshot(conn, mint="OLD", ts=now - 100000, trigger="mcap_12000",
                               mcap_usd=12000.0, price_usd=1.0, holders=None,
                               top10_weight=None, creator_share=None)
            conn.commit()
            conn.close()
            mints = recent_decision_mints(path, limit=10)
            self.assertEqual(sorted(mints), ["A", "B", "C"])  # OLD exclu (ts < now-24h)
            self.assertEqual(recent_decision_mints(path, limit=2), ["C", "B"])  # plus récents d'abord
