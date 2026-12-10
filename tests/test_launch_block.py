import unittest

from memebot import db
from tests.test_collector import FakeDex, make_collector


class TestLaunchBlockSignals(unittest.TestCase):
    """launch_block_buyers / same_slot_as_dev : features de bloc de lancement, mesurées
    dans `signals` (0 crédit RPC), évaluées par eval-rugs — jamais de règle live pour l'instant."""

    def test_signals_calcules_depuis_slots(self):
        col, conn, journal = make_collector(FakeDex({}))
        mint = "LB1"
        db.insert_coin(conn, mint, "L", "L", "dev", 1000.0, curve_type="standard")
        # 5 signatures : dev au slot 100, 3 bots même slot, 1 buyer au slot 102 (dans les 3 premiers)
        sigs_meta = [
            {"signature": "s4", "slot": 103, "blockTime": None, "err": None},
            {"signature": "s3", "slot": 102, "blockTime": None, "err": None},
            {"signature": "s2", "slot": 100, "blockTime": None, "err": None},
            {"signature": "s1", "slot": 100, "blockTime": None, "err": None},
            {"signature": "s0", "slot": 100, "blockTime": None, "err": None},
        ]
        db.insert_trade(conn, signature="s0", mint=mint, ts=1000.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader="dev", is_creator=1)
        for sig, w in (("s1", "bot1"), ("s2", "bot2"), ("s3", "bot3")):
            db.insert_trade(conn, signature=sig, mint=mint, ts=1001.0, side="buy",
                            sol_amount=1.0, token_amount=100.0, trader=w)
        db.insert_trade(conn, signature="s4", mint=mint, ts=1002.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader="late1")
        col._launch_block_signals(mint, sigs_meta, 2000.0)
        sig = dict(conn.execute("SELECT name, value FROM signals WHERE mint=?", (mint,)).fetchall())
        # slots 100,100,100,102 <= 100+2 -> 4 buyers distincts (dev + 3 bots), late1 au slot 103 exclu
        self.assertEqual(sig["launch_block_buyers"], 4.0)
        # même slot que le dev (100), hors dev -> 2 bots (bot1, bot2 ; s3 est au slot 102)
        self.assertEqual(sig["same_slot_as_dev"], 2.0)

    def test_sans_trade_avec_slot_rien(self):
        col, conn, journal = make_collector(FakeDex({}))
        mint = "LB2"
        db.insert_coin(conn, mint, "L", "L", "dev", 1000.0, curve_type="standard")
        col._launch_block_signals(mint, [{"signature": "s0", "slot": 100}], 2000.0)
        self.assertIsNone(conn.execute(
            "SELECT 1 FROM signals WHERE mint=? AND name='launch_block_buyers'", (mint,)
        ).fetchone())


class TestEvalLaunchBlockRules(unittest.TestCase):
    def test_regles_presentes_dans_eval(self):
        import tempfile
        from pathlib import Path
        from memebot import rug_eval
        tmp = tempfile.TemporaryDirectory()
        conn = db.connect(Path(tmp.name) / "t.db")
        db.insert_coin(conn, "M", "N", "S", "C", 900.0, curve_type="standard")
        db.insert_snapshot(conn, mint="M", ts=1000.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        # prix post-décision dans la fenêtre 15 min (sinon rug_true=-1, exclu de l'eval)
        db.insert_snapshot(conn, mint="M", ts=1001.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        db.insert_signal(conn, "M", 1000.0, "launch_block_buyers", 8.0)
        db.insert_signal(conn, "M", 1000.0, "same_slot_as_dev", 3.0)
        rug_eval.compute_ground_truth(conn)
        rep = rug_eval.eval_rules(conn, with_reputation=False)
        self.assertIn("launch_block_buyers>=5", rep["rules"])
        self.assertIn("same_slot_as_dev>=2", rep["rules"])
        self.assertEqual(rep["rules"]["launch_block_buyers>=5"]["n_eval"], 1)
        conn.close()
        tmp.cleanup()
