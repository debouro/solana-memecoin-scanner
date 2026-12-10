import tempfile
import unittest
from pathlib import Path

from memebot import db


class TestDb(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_connect_autorise_les_threads_et_busy_timeout(self):
        # la boucle de backfill trades tourne en thread (asyncio.to_thread) : la connexion
        # ne doit pas planter en cross-thread, et doit attendre si verrouillée
        import sqlite3
        self.assertGreaterEqual(sqlite3.threadsafety, 1)
        self.assertEqual(self.conn.execute("PRAGMA busy_timeout").fetchone()[0], 30000)

        def write_from_thread():
            db.set_meta(self.conn, "from_thread", 1)

        import threading
        t = threading.Thread(target=write_from_thread)
        t.start()
        t.join(timeout=5)
        self.assertFalse(t.is_alive())
        self.assertEqual(db.get_meta(self.conn, "from_thread"), "1")

    def test_meta_roundtrip(self):
        self.assertIsNone(db.get_meta(self.conn, "owner_chat_id"))
        db.set_meta(self.conn, "owner_chat_id", 12345)
        self.assertEqual(db.get_meta(self.conn, "owner_chat_id"), "12345")
        db.set_meta(self.conn, "owner_chat_id", 999)
        self.assertEqual(db.get_meta(self.conn, "owner_chat_id"), "999")

    def test_last_activity_ts(self):
        self.assertIsNone(db.last_activity_ts(self.conn))
        db.insert_snapshot(self.conn, mint="m1", ts=1000.0, trigger="mcap_12000", mcap_usd=13000.0,
                           price_usd=1e-6, holders=10, top10_weight=0.2, creator_share=0.05)
        self.assertEqual(db.last_activity_ts(self.conn), 1000.0)
        db.insert_trade(self.conn, signature="s1", mint="m1", ts=1500.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader="t")
        self.assertEqual(db.last_activity_ts(self.conn), 1500.0)

    def test_insert_trade_sans_commit_visible_pour_la_connexion_courante(self):
        kwargs = dict(signature="sX", mint="m", ts=1.0, side="buy", sol_amount=1.0,
                      token_amount=1.0, trader="T")
        self.assertTrue(db.insert_trade(self.conn, commit=False, **kwargs))
        self.assertEqual(db.counts(self.conn)["trades"], 1)  # visible (même connexion)
        self.conn.commit()  # commit groupé ensuite

    def test_trade_dedup_by_signature(self):
        kwargs = dict(signature="sig1", mint="mintA", ts=1.0, side="buy", sol_amount=1.0,
                      token_amount=100.0, trader="T")
        self.assertTrue(db.insert_trade(self.conn, **kwargs))
        self.assertFalse(db.insert_trade(self.conn, **kwargs))
        self.assertEqual(db.counts(self.conn)["trades"], 1)

    def test_missing_data_stored_as_none(self):
        db.insert_snapshot(self.conn, mint="mintA", ts=1.0, trigger="mcap_12000",
                           mcap_usd=None, price_usd=None, holders=None,
                           top10_weight=None, creator_share=None)
        row = self.conn.execute("SELECT mcap_usd, holders FROM snapshots").fetchone()
        self.assertEqual(row, (None, None))

    def test_label_upsert(self):
        db.insert_label(self.conn, mint="m", t_decision=1.0, label="dead",
                        entry_price_usd=1.0, exit_price_usd=0.5, exit_ts=2.0, pnl_pct=-0.5)
        db.insert_label(self.conn, mint="m", t_decision=1.0, label="gem",
                        entry_price_usd=1.0, exit_price_usd=2.0, exit_ts=3.0, pnl_pct=0.9)
        row = self.conn.execute("SELECT label, pnl_pct FROM labels WHERE mint='m'").fetchone()
        self.assertEqual(row, ("gem", 0.9))

    def test_verdict_storage(self):
        self.assertIsNone(db.latest_verdict(self.conn))
        db.insert_verdict(self.conn, 1.0, "insuffisant", {"coins": 5})
        db.insert_verdict(self.conn, 2.0, "confirmé", {"coins": 200})
        latest = db.latest_verdict(self.conn)
        self.assertEqual(latest["verdict"], "confirmé")
        self.assertEqual(latest["details"], {"coins": 200})


if __name__ == "__main__":
    unittest.main()


class TestMarkMigrated(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_migration_ne_ecrase_pas_rug(self):
        # RÉGRESSION : un coin flaggé 'rug' à 12k$ puis migré doit rester 'rug'
        # (sinon analyze le réintègre dans les labels)
        db.insert_coin(self.conn, "M1", "N", "S", "c", 1000.0, curve_type="standard")
        db.set_status(self.conn, "M1", "rug")
        db.mark_migrated(self.conn, "M1", 2000.0)
        self.assertEqual(self.conn.execute("SELECT status FROM coins WHERE mint='M1'").fetchone()[0], "rug")

    def test_migration_ne_ecrase_pas_out(self):
        db.insert_coin(self.conn, "M2", "N", "S", "c", 1000.0, curve_type="standard")
        db.set_status(self.conn, "M2", "out")
        db.mark_migrated(self.conn, "M2", 2000.0)
        self.assertEqual(self.conn.execute("SELECT status FROM coins WHERE mint='M2'").fetchone()[0], "out")

    def test_active_devient_migrated(self):
        db.insert_coin(self.conn, "M3", "N", "S", "c", 1000.0, curve_type="standard")
        db.mark_migrated(self.conn, "M3", 2000.0)
        row = self.conn.execute("SELECT status, migrated_at FROM coins WHERE mint='M3'").fetchone()
        self.assertEqual(row, ("migrated", 2000.0))
