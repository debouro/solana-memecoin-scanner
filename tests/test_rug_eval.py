import sqlite3
import tempfile
import unittest
from pathlib import Path

from memebot import db, rug_eval

MINT = "So11111111111111111111111111111111111111112"
CREATOR = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"


class TestGroundTruth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _coin(self, mint, creator=CREATOR):
        db.insert_coin(self.conn, mint, "N", "S", creator, 900.0, curve_type="standard")
        db.insert_snapshot(self.conn, mint=mint, ts=1000.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        # prix post-décision dans la fenêtre 15 min (sinon rug_true=-1 'inconnu', exclu de l'eval)
        db.insert_snapshot(self.conn, mint=mint, ts=1001.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)

    def test_drawdown_70pct_in_15m_is_rug(self):
        self._coin(MINT)
        # prix : 1.0 à t_dec, pic 1.0, puis chute à 0.25 -> dd = 75 %
        db.insert_snapshot(self.conn, mint=MINT, ts=1000.0, trigger="mcap_15000",
                           mcap_usd=15000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        db.insert_post_migration_price(self.conn, mint=MINT, ts=1100.0, offset_label="+100s",
                                        price_usd=0.25, liquidity_usd=None, volume_usd=None)
        n = rug_eval.compute_ground_truth(self.conn)
        self.assertEqual(n, 1)
        row = self.conn.execute("SELECT dd_15m, rug_true FROM rug_eval WHERE mint=?", (MINT,)).fetchone()
        self.assertAlmostEqual(row[0], 0.75, places=9)
        self.assertEqual(row[1], 1)

    def test_creator_dump_is_rug(self):
        self._coin(MINT)
        # créateur achète 1000 à t<=1000, revend 600 dans les 10 min après -> dump 60 %
        db.insert_trade(self.conn, signature="c1", mint=MINT, ts=950.0, side="buy",
                        sol_amount=1.0, token_amount=1000.0, trader=CREATOR)
        db.insert_trade(self.conn, signature="c2", mint=MINT, ts=1100.0, side="sell",
                        sol_amount=0.6, token_amount=600.0, trader=CREATOR)
        rug_eval.compute_ground_truth(self.conn)
        row = self.conn.execute(
            "SELECT creator_pos, creator_sold_10m, rug_true FROM rug_eval WHERE mint=?", (MINT,)
        ).fetchone()
        self.assertAlmostEqual(row[0], 1000.0)
        self.assertAlmostEqual(row[1], 600.0)
        self.assertEqual(row[2], 1)

    def test_none_token_amount_does_not_crash(self):
        # RÉGRESSION : un trade WS incomplet (token_amount NULL) ne doit pas faire planter
        self._coin(MINT)
        db.insert_trade(self.conn, signature="x1", mint=MINT, ts=950.0, side="buy",
                        sol_amount=1.0, token_amount=None, trader=CREATOR)
        db.insert_trade(self.conn, signature="x2", mint=MINT, ts=1100.0, side="sell",
                        sol_amount=0.5, token_amount=None, trader=CREATOR)
        n = rug_eval.compute_ground_truth(self.conn)
        self.assertEqual(n, 1)
        row = self.conn.execute("SELECT rug_true FROM rug_eval WHERE mint=?", (MINT,)).fetchone()
        self.assertEqual(row[0], 0)

    def test_healthy_coin_not_rug(self):
        self._coin(MINT)
        db.insert_post_migration_price(self.conn, mint=MINT, ts=1100.0, offset_label="+100s",
                                        price_usd=1.5, liquidity_usd=None, volume_usd=None)
        rug_eval.compute_ground_truth(self.conn)
        row = self.conn.execute("SELECT rug_true FROM rug_eval WHERE mint=?", (MINT,)).fetchone()
        self.assertEqual(row[0], 0)


class TestEvalRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_per_rule_confusion(self):
        # 2 coins : un rug (fees faibles), un sain (tout ok)
        for mint, fees, rug in ((MINT, 0.5, 1), ("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", 5.0, 0)):
            db.insert_coin(self.conn, mint, "N", "S", CREATOR, 900.0, curve_type="standard")
            db.insert_snapshot(self.conn, mint=mint, ts=1000.0, trigger="mcap_12000",
                               mcap_usd=12000.0, price_usd=1.0, holders=10,
                               top10_weight=0.1, creator_share=0.05,
                               fees_paid_sol=fees, dust_wallet_pct=0.1,
                               mint_auth="", freeze_auth="")
            db.insert_post_migration_price(self.conn, mint=mint, ts=1100.0, offset_label="+100s",
                                            price_usd=0.2 if rug else 1.5, liquidity_usd=None, volume_usd=None)
        rug_eval.compute_ground_truth(self.conn)
        report = rug_eval.eval_rules(self.conn)
        self.assertEqual(report["n"], 2)
        self.assertEqual(report["n_rug"], 1)
        fees = report["rules"]["fees<2 SOL"]
        self.assertEqual((fees["tp"], fees["fp"], fees["fn"], fees["tn"]), (1, 0, 0, 1))
        self.assertAlmostEqual(fees["precision"], 1.0)
        self.assertAlmostEqual(fees["recall"], 1.0)
        top10 = report["rules"]["top10>=55%"]
        self.assertEqual((top10["tp"], top10["fp"], top10["fn"], top10["tn"]), (0, 0, 1, 1))
        txt = rug_eval.format_report(report)
        self.assertIn("fees<2 SOL", txt)
        self.assertIn("lift", txt)
        self.assertIn("AUC", txt)


if __name__ == "__main__":
    unittest.main()


class TestEnsureKnownBefore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_lazy_point_in_time_et_idempotent(self):
        db.insert_coin(self.conn, MINT, "N", "S", CREATOR, 900.0, curve_type="standard")
        db.insert_snapshot(self.conn, mint=MINT, ts=1000.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        # dd 80 % dans les 15 min -> rug_true=1
        db.insert_snapshot(self.conn, mint=MINT, ts=1100.0, trigger="mcap_15000",
                           mcap_usd=13000.0, price_usd=0.2, holders=None,
                           top10_weight=None, creator_share=None)
        # PAS encore connu à t0=1899 (t_dec 1000 + horizon 900 > 1899) -> aucun lookahead
        self.assertEqual(rug_eval.ensure_known_before(self.conn, 1899.0), 0)
        self.assertIsNone(self.conn.execute("SELECT 1 FROM rug_eval WHERE mint=?", (MINT,)).fetchone())
        # connu à t0=1900
        self.assertEqual(rug_eval.ensure_known_before(self.conn, 1900.0), 1)
        row = self.conn.execute(
            "SELECT rug_true, t_decision FROM rug_eval WHERE mint=? AND tier='mcap_12000'", (MINT,)
        ).fetchone()
        self.assertEqual(row[0], 1)
        self.assertEqual(row[1], 1000.0)
        # idempotent
        self.assertEqual(rug_eval.ensure_known_before(self.conn, 5000.0), 0)


class TestEvalNewFeatures(unittest.TestCase):
    """Les nouvelles features (snapshot décision + signaux Phase 2.4) doivent apparaître
    dans le rapport eval-rugs avec leurs règles."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_nouvelles_regles_presentes(self):
        db.insert_coin(self.conn, MINT, "N", "S", CREATOR, 900.0, curve_type="standard")
        db.insert_snapshot(self.conn, mint=MINT, ts=1000.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None,
                           time_to_threshold_s=30.0, velocity_usd_min=-5.0, holders_chain=8)
        db.insert_snapshot(self.conn, mint=MINT, ts=1001.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        db.insert_signal(self.conn, MINT, 1000.0, "sigs_total", 150.0)
        db.insert_signal(self.conn, MINT, 1000.0, "launch_burst", 7.0)
        rug_eval.compute_ground_truth(self.conn)
        rep = rug_eval.eval_rules(self.conn, with_reputation=False)
        for name in ("time_to_thr<=60s", "velocity<0/min", "launch_burst>=5",
                     "sigs_total>=100", "holders_chain<20"):
            self.assertIn(name, rep["rules"])
            self.assertGreater(rep["rules"][name]["n_eval"], 0)
        self.assertEqual(rep["rules"]["time_to_thr<=60s"]["tp"] + rep["rules"]["time_to_thr<=60s"]["fp"], 1)

    def test_regle_dev_sold_dans_eval(self):
        db.insert_coin(self.conn, MINT, "N", "S", CREATOR, 900.0, curve_type="standard")
        db.insert_snapshot(self.conn, mint=MINT, ts=1000.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None, dev_sold_pct=0.8)
        db.insert_snapshot(self.conn, mint=MINT, ts=1001.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        rug_eval.compute_ground_truth(self.conn)
        rep = rug_eval.eval_rules(self.conn, with_reputation=False)
        self.assertIn("dev_sold>=50%", rep["rules"])
        self.assertEqual(rep["rules"]["dev_sold>=50%"]["tp"] + rep["rules"]["dev_sold>=50%"]["fp"], 1)


class TestCompositeRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_hybrid_composite_and_rug_restant(self):
        # hybrid live = auth seule (same_slot/launch/seen_before off, cassés par l'échelle des logs)
        # 2 rugs avec auth active, 1 sain avec auth révoquée
        coins = [("RUG1", 1, "PUBKEY1"), ("RUG2", 1, "PUBKEY2"), ("OK1", 0, "")]
        for mint, rug, auth in coins:
            db.insert_coin(self.conn, mint, "N", "S", "CR", 100.0, curve_type="standard")
            db.insert_snapshot(self.conn, mint=mint, ts=1000.0, trigger="mcap_12000",
                               mcap_usd=12000.0, price_usd=1.0, holders=10,
                               top10_weight=0.1, creator_share=0.05,
                               mint_auth=auth, freeze_auth="")
            db.insert_post_migration_price(self.conn, mint=mint, ts=1100.0, offset_label="+100s",
                                            price_usd=0.2 if rug else 2.0, liquidity_usd=None, volume_usd=None)
        rug_eval.compute_ground_truth(self.conn)
        report = rug_eval.eval_rules(self.conn)
        for name in ("hybrid", "hybrid+fresh15%", "hybrid+rugcheck>=50",
                     "same_slot>=2 seul", "launch_block_share>=50% seul",
                     "launch_block_share>=30%", "launch_block_share>=70%",
                     "same_slot_share>=50%", "same_slot_share>=70%"):
            self.assertIn(name, report["rules"])
        hyb = report["rules"]["hybrid"]
        self.assertEqual((hyb["tp"], hyb["fp"]), (2, 0))  # les 2 rugs flaggés, le sain non
        self.assertAlmostEqual(hyb["rug_restant"], 0.0)    # plus aucun rug parmi les non-flaggés
        # la colonne rug%rest est affichée
        txt = rug_eval.format_report(report)
        self.assertIn("rug%rest", txt)
        # règles unitaires fresh à plusieurs seuils présentes
        for name in ("fresh>=13%", "fresh>=15%", "fresh>=25%", "fresh>=50%"):
            self.assertIn(name, report["rules"])


class TestManualLabels(unittest.TestCase):
    def test_rug_labels_roundtrip_and_manual_report(self):
        import tempfile, os
        from memebot import db as dbmod
        tmp = tempfile.mkdtemp()
        conn = dbmod.connect(os.path.join(tmp, "t.db"))
        dbmod.insert_coin(conn, "M1", "N", "S", "C1", 100.0, curve_type="standard")
        dbmod.insert_coin(conn, "M2", "N", "S", "C2", 100.0, curve_type="standard")
        for m, t in (("M1", 1000.0), ("M2", 1000.0)):
            dbmod.insert_snapshot(conn, mint=m, ts=t, trigger="mcap_12000", mcap_usd=12000.0,
                                 price_usd=1.0, holders=10, top10_weight=None, creator_share=None)
        conn.execute("INSERT OR REPLACE INTO rug_eval(mint, tier, t_decision, dd_15m, creator_pos, creator_sold_10m, rug_true) VALUES ('M1','mcap_12000',1000.0,0.8,0.1,True,1)")
        conn.execute("INSERT OR REPLACE INTO rug_eval(mint, tier, t_decision, dd_15m, creator_pos, creator_sold_10m, rug_true) VALUES ('M2','mcap_12000',1000.0,0.1,0.1,False,0)")
        conn.commit()
        dbmod.insert_rug_label(conn, "M1", 42, "rug", 1001.0)
        dbmod.insert_rug_label(conn, "M2", 42, "pas_rug", 1001.0)
        labels = dbmod.get_rug_labels(conn)
        self.assertEqual(labels, {"M1": "rug", "M2": "pas_rug"})
        from memebot import rug_eval
        rep = rug_eval.manual_label_report(conn)
        self.assertEqual(rep["n_labels"], 2)
        self.assertEqual(rep["n_avec_auto"], 2)
        self.assertAlmostEqual(rep["accord_pct"], 100.0)  # auto et manuel d'accord ici
        txt = rug_eval.format_manual_report(rep)
        self.assertIn("Labels manuels", txt)
        conn.close()


class TestRugtestAlert(unittest.TestCase):
    def test_rugtest_message_sent_when_topic_configured(self):
        from tests.test_collector import make_collector, FakeDex, FakeRpcPoll
        import memebot.collector as C
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        col.s.tg_group_id = -100123
        col.s.tg_alerts_topic_id = 2
        col.s.tg_rugtest_topic_id = 7
        col.s.telegram_bot_token = "tok"
        sent = []
        orig = C.send_telegram_message if hasattr(C, "send_telegram_message") else None
        import memebot.notify as notify
        old = notify.send_telegram_message
        # le collecteur importe send_telegram_message localement -> on patch notify
        notify.send_telegram_message = lambda *a, **k: sent.append((a, k))
        try:
            col._send_rugtest("MINTX", 1000.0)
        finally:
            notify.send_telegram_message = old
        self.assertEqual(len(sent), 1)
        a, k = sent[0]
        self.assertEqual(k.get("thread_id"), 7)
        self.assertIn("MINTX", a[2])
        buttons = k.get("buttons")
        self.assertEqual(buttons[0][0][1], "cb:rugtest:rug:MINTX")
        self.assertEqual(buttons[0][1][1], "cb:rugtest:pasrug:MINTX")
        self.assertTrue(any(e.get("type") == "rugtest_sent" for e in journal.events))


class TestGroundTruthUnknown(unittest.TestCase):
    """Pas de données de prix post-décision -> rug_true=-1 (inconnu), JAMAIS 0 (pas rug)."""

    def _conn(self):
        import sqlite3
        from memebot import db
        conn = sqlite3.connect(":memory:")
        db.init_db(conn)
        return conn

    def test_sans_prix_dans_la_fenetre_rug_inconnu(self):
        from memebot.rug_eval import ground_truth_at, compute_ground_truth, eval_rules
        conn = self._conn()
        db.insert_coin(conn, "MUNK", "U", "U", "creator1", 1000.0)
        # décision à 2000, AUCUN snapshot après -> pas de prix observables
        conn.execute("INSERT INTO snapshots(mint, ts, trigger, mcap_usd) VALUES ('MUNK', 2000.0, 'mcap_12000', 12000.0)")
        conn.commit()
        rug, dd, cpos, csold = ground_truth_at(conn, "MUNK", 2000.0)
        assert rug == -1 and dd == 0.0
        compute_ground_truth(conn)
        row = conn.execute("SELECT rug_true FROM rug_eval WHERE mint='MUNK'").fetchone()
        assert row[0] == -1
        # l'eval exclut l'inconnu : 0 coin évalué
        rep = eval_rules(conn)
        assert rep["n"] == 0 and rep["n_unknown"] == 1

    def test_avec_prix_dans_la_fenetre_rug_calcule(self):
        from memebot.rug_eval import ground_truth_at
        conn = self._conn()
        db.insert_coin(conn, "MOK", "O", "O", "creator1", 1000.0)
        conn.execute("INSERT INTO snapshots(mint, ts, trigger, mcap_usd, price_usd) VALUES ('MOK', 2000.0, 'mcap_12000', 12000.0, 1.0)")
        conn.execute("INSERT INTO snapshots(mint, ts, trigger, mcap_usd, price_usd) VALUES ('MOK', 2100.0, 'mcap_12000', 3000.0, 0.2)")  # -80%
        conn.commit()
        rug, dd, _, _ = ground_truth_at(conn, "MOK", 2000.0)
        assert rug == 1 and dd >= 0.70


class TestGroundTruthMigrated(unittest.TestCase):
    """Coin migré : le dd se calcule sur mcap_usd (frais via DexScreener), pas sur le
    price_usd gelé de la courbe partie."""

    def test_migre_dump_mcap_detecte_comme_rug(self):
        import sqlite3
        from memebot import db
        from memebot.rug_eval import ground_truth_at
        conn = sqlite3.connect(":memory:")
        db.init_db(conn)
        db.insert_coin(conn, "MMIG", "M", "M", "creator1", 900.0, curve_type="standard")
        db.set_status(conn, "MMIG", "migrated")
        # prix courbe gelé à 1.0 (stale), mais mcap réelle s'effondre post-décision
        db.insert_snapshot(conn, mint="MMIG", ts=1000.0, trigger="mcap_12000",
                           mcap_usd=20000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        db.insert_snapshot(conn, mint="MMIG", ts=1100.0, trigger="mcap_12000",
                           mcap_usd=4000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)  # mcap -80%, prix gelé
        conn.commit()
        rug, dd, _, _ = ground_truth_at(conn, "MMIG", 1000.0)
        assert rug == 1 and dd >= 0.70  # détecté grâce au mcap, pas manqué à cause du prix gelé
        conn.close()
