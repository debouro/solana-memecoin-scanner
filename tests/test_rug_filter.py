import asyncio
import unittest

from memebot import bonding, db
from tests.test_collector import FakeDex, FakeRpcPoll, make_account, make_collector


class TestVelocityFilter(unittest.TestCase):
    def test_coin_sans_6k_en_5min_devient_dead(self):
        col, conn, journal = make_collector(FakeDex({}))
        mint = "SLOW"
        db.insert_coin(conn, mint, "S", "S", "cr", 1000.0, curve_type="standard")
        # courbe standard valide mais mcap faible (< 6k$)
        raw = make_account(30_000_000_000_000, 1_073_000_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 1000.0 + 100, raw)   # jeune : rien
        self.assertEqual(db.get_status(conn, mint) if hasattr(db, "get_status") else
                         conn.execute("SELECT status FROM coins WHERE mint=?", (mint,)).fetchone()[0], "active")
        col.process_coin(mint, 1000.0 + 301, raw)   # > 5 min, toujours < 6k$
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(status, "out")
        self.assertTrue(any(e.get("type") == "velocity_filter_out" for e in journal.events))

    def test_coin_atteignant_6k_rapidement_reste_actif(self):
        col, conn, journal = make_collector(FakeDex({}))
        mint = "FAST"
        db.insert_coin(conn, mint, "F", "F", "cr", 1000.0, curve_type="standard")
        # mcap via DexScreener fallback (courbe illisible) à 8000$ -> atteint le seuil
        col.dexscreener = FakeDex({mint: 8000.0})
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 1000.0 + 60, raw, dex_fallback=True)
        col.process_coin(mint, 1000.0 + 301, raw, dex_fallback=True)  # > 5 min mais a atteint 6k
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(status, "active")


class TestRugCheck(unittest.TestCase):
    def test_creator_share_eleve_flag_rug_au_12k(self):
        col, conn, journal = make_collector(FakeDex({}))
        mint = "RUG1"
        db.insert_coin(conn, mint, "R", "R", "creatorX", 1000.0, curve_type="standard")
        # trades : le créateur détient tout -> creator_share ~ 1.0
        db.insert_trade(conn, signature="s1", mint=mint, ts=1001.0, side="buy",
                        sol_amount=1.0, token_amount=1000.0, trader="creatorX", is_creator=1)
        col.dexscreener = FakeDex({mint: 13000.0})
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 2000.0, raw, dex_fallback=True)  # mcap dex 13k -> franchit 12k
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(status, "rug")
        self.assertTrue(any(e.get("type") == "rug_flagged" for e in journal.events))

    def test_coin_sain_pas_flag_rug(self):
        col, conn, journal = make_collector(FakeDex({}))
        mint = "OK1"
        db.insert_coin(conn, mint, "O", "O", "creatorY", 1000.0, curve_type="standard")
        for i in range(20):  # 20 petits acheteurs différents, créateur quasi rien
            db.insert_trade(conn, signature=f"s{i}", mint=mint, ts=1001.0 + i, side="buy",
                            sol_amount=0.1, token_amount=10.0, trader=f"w{i}", is_creator=0)
        col.dexscreener = FakeDex({mint: 13000.0})
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 10000.0, raw, dex_fallback=True)  # décision à t=10000, achats à t~1000 = vieux (> 1 h)
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(status, "active")


class TestRugModule(unittest.TestCase):
    def test_seuils(self):
        from memebot import rug
        r, why = rug.is_rug(creator_share=0.5, s=None)
        self.assertTrue(r)
        self.assertTrue(any("creator" in w for w in why))
        r, _ = rug.is_rug(creator_share=0.1, top10_weight=0.2, s=None)
        self.assertFalse(r)
        r, _ = rug.is_rug(bundle_buys=2, s=None)
        self.assertTrue(r)
        # autorités mint/freeze : "" = révoquée (ok), pubkey = active (rug), None = inconnu (ignoré)
        r, _ = rug.is_rug(mint_auth="", freeze_auth="", s=None)
        self.assertFalse(r)
        r, why = rug.is_rug(mint_auth="11111111111111111111111111111111", s=None)
        self.assertTrue(r)
        self.assertTrue(any("mint_auth" in w for w in why))
        r, why = rug.is_rug(freeze_auth="SomeFreezeAuthPubkey111111111111111111111", s=None)
        self.assertTrue(r)
        self.assertTrue(any("freeze_auth" in w for w in why))


if __name__ == "__main__":
    unittest.main()


class TestEnrichAtDecision(unittest.TestCase):
    def test_snapshot_decision_enrichi_fees_et_dust(self):
        col, conn, journal = make_collector(FakeDex({}))
        mint = "ENR1"
        db.insert_coin(conn, mint, "E", "E", "creatorZ", 1000.0, curve_type="standard")
        for i in range(5):  # 5 wallets avec solde dust (0.05 SOL)
            db.insert_trade(conn, signature=f"b{i}", mint=mint, ts=1001.0, side="buy",
                            sol_amount=0.05, token_amount=10.0, trader=f"w{i}", is_creator=0)
        col.dexscreener = FakeDex({mint: 13000.0})
        col.rpc = FakeRpcPoll(curves={})
        col.rpc.lamports = 2_039_280 + 8_000_000_000  # rent + 8 SOL déposés (fees)
        col.rpc.wallet_balances = {f"w{i}": 50_000_000 for i in range(5)}  # 0.05 SOL -> dust
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 2000.0, raw, dex_fallback=True)
        row = conn.execute(
            "SELECT fees_paid_sol, dust_wallet_pct FROM snapshots WHERE mint=? AND trigger='mcap_12000'",
            (mint,),
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertAlmostEqual(row[0], 8.0, places=3)
        self.assertAlmostEqual(row[1], 1.0, places=3)

    def test_fees_faibles_flag_rug(self):
        col, conn, journal = make_collector(FakeDex({}))
        mint = "RUGF"
        db.insert_coin(conn, mint, "RF", "RF", "creatorF", 1000.0, curve_type="standard")
        for i in range(20):
            db.insert_trade(conn, signature=f"f{i}", mint=mint, ts=1001.0, side="buy",
                            sol_amount=0.1, token_amount=10.0, trader=f"v{i}", is_creator=0)
        col.dexscreener = FakeDex({mint: 13000.0})
        col.rpc = FakeRpcPoll(curves={})
        col.rpc.lamports = 2_039_280 + 1_000_000_000  # 1 SOL de fees < 2 SOL
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 2000.0, raw, dex_fallback=True)
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(status, "rug")
        ev = [e for e in journal.events if e.get("type") == "rug_flagged"]
        self.assertTrue(any("fees" in r for r in ev[0]["reasons"]))


class TestBackfillTradesCible(unittest.TestCase):
    def test_seuls_les_coins_ayant_atteint_6k_sont_backfilles(self):
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        now = 100000.0
        db.insert_coin(conn, "HOT", "H", "H", "cr", now - 100, curve_type="standard")   # a atteint 6k
        db.insert_coin(conn, "COLDP", "C", "C", "cr", now - 100, curve_type="standard")  # jamais 6k
        col._last_mcap["HOT"] = 9000.0
        col._last_mcap["COLDP"] = 1000.0
        col._poll_trades(now)
        self.assertIn("HOT", col.rpc.sig_mints)
        self.assertNotIn("COLDP", col.rpc.sig_mints)


class TestRugRateMetric(unittest.TestCase):
    def test_rug_rate_dans_progression(self):
        from memebot import progress
        col, conn, journal = make_collector(FakeDex({}))
        for i in range(9):
            db.insert_coin(conn, f"OK{i}", "C", "C", "cr", 900.0 + i, curve_type="standard")
        db.insert_coin(conn, "RUGX", "C", "C", "cr", 950.0, curve_type="standard")
        db.set_status(conn, "RUGX", "rug")
        db.insert_coin(conn, "OUTX", "C", "C", "cr", 951.0, curve_type="standard")
        db.set_status(conn, "OUTX", "out")
        # 2 franchissements de 12k$ (standard) -> taux = rugs / franchissements, pas rugs/(labels+rugs)
        for m in ("OK0", "OK1"):
            db.insert_snapshot(conn, mint=m, ts=1000.0, trigger="mcap_12000", mcap_usd=12000.0,
                               price_usd=1.0, holders=None, top10_weight=None, creator_share=None)
        stats = progress.progression(conn)
        self.assertEqual(stats["rugs"], 1)
        self.assertEqual(stats["out"], 1)
        self.assertEqual(stats["crossed_decision"], 2)
        self.assertAlmostEqual(stats["rug_rate_pct"], 50.0)  # 1 rug / 2 franchissements 12k$
        txt = progress.format_progression(stats)
        self.assertIn("taux de rug flaggé 50.0 %", txt)

    def test_rug_rate_sans_franchissement_ne_fait_pas_100pct(self):
        # RÉGRESSION : avec 0 franchissement 12k$ et 1 rug, l'ancien calcul rugs/(labels+rugs)
        # affichait 100 % (artefact). Nouveau : 0.0 si aucun dénominateur.
        from memebot import progress
        col, conn, journal = make_collector(FakeDex({}))
        db.insert_coin(conn, "RUGX", "C", "C", "cr", 950.0, curve_type="standard")
        db.set_status(conn, "RUGX", "rug")
        stats = progress.progression(conn)
        self.assertEqual(stats["rug_rate_pct"], 0.0)


class TestRpcRouting(unittest.TestCase):
    def test_prefer_helius_pour_les_trades(self):
        from memebot.rpcclient import RpcClient
        calls = []

        class FakeSession:
            def post(self, url, json=None, timeout=None):
                calls.append(url)
                class R:
                    status_code = 200
                    def raise_for_status(self): pass
                    def json(self): return {"result": []}
                return R()

        c = RpcClient(["https://api.mainnet-beta.solana.com",
                       "https://mainnet.helius-rpc.com/?api-key=K",
                       "https://solana-mainnet.g.alchemy.com/v2/Y"], FakeSession())
        c.post("getSignaturesForAddress", ["x"], prefer="helius")
        c.post("getMultipleAccounts", ["x"], prefer="alchemy")
        self.assertIn("helius", calls[0])
        self.assertIn("alchemy", calls[1])


class TestBackfillEligibilityPersistante(unittest.TestCase):
    def test_eligibilite_via_snapshot_survit_au_restart(self):
        # après un redémarrage, _last_mcap est vide : l'éligibilité doit venir des snapshots en base
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        now = 100000.0
        db.insert_coin(conn, "HOT", "H", "H", "cr", now - 3600, curve_type="standard")
        db.insert_snapshot(conn, mint="HOT", ts=now - 100, trigger="mcap_12000",
                           mcap_usd=13000.0, price_usd=1e-5, holders=10,
                           top10_weight=0.2, creator_share=0.05)
        db.insert_coin(conn, "COLD", "C", "C", "cr", now - 3600, curve_type="standard")
        # PAS de _last_mcap renseigné (simule un restart)
        col._poll_trades(now)
        self.assertIn("HOT", col.rpc.sig_mints)
        self.assertNotIn("COLD", col.rpc.sig_mints)


class TestAlertRoutingTopic(unittest.TestCase):
    def test_alert_part_dans_le_sujet_quand_configure(self):
        import types
        from unittest import mock
        from memebot import alerter
        col, conn, journal = make_collector(FakeDex({}))
        col.s = types.SimpleNamespace(**{**vars(col.s), "tg_group_id": -1005945856120,
                                         "tg_alerts_topic_id": 2, "telegram_bot_token": "T",
                                         "request_timeout_s": 5.0, "allow_unvalidated_alerts": True})
        db.set_meta(conn, "owner_chat_id", 42)
        sent = []
        with mock.patch("memebot.notify.requests.post") as p:
            p.return_value.status_code = 200
            p.return_value.json.return_value = {"ok": True}
            sender = col._alert_sender()
            sender("MINT", "<b>fiche</b>", [[("Chart", "https://dexscreener.com/solana/MINT")]])
            payload = p.call_args.kwargs["json"]
            sent.append(payload)
        self.assertEqual(sent[0]["chat_id"], -1005945856120)
        self.assertEqual(sent[0]["message_thread_id"], 2)

    def test_sans_config_reste_en_prive(self):
        import types
        from unittest import mock
        col, conn, journal = make_collector(FakeDex({}))
        col.s = types.SimpleNamespace(**{**vars(col.s), "tg_group_id": 0, "tg_alerts_topic_id": 0,
                                         "telegram_bot_token": "T", "request_timeout_s": 5.0})
        db.set_meta(conn, "owner_chat_id", 42)
        with mock.patch("memebot.notify.requests.post") as p:
            p.return_value.status_code = 200
            p.return_value.json.return_value = {"ok": True}
            col._alert_sender()("M", "x", None)
            self.assertEqual(p.call_args.kwargs["json"]["chat_id"], 42)
            self.assertNotIn("message_thread_id", p.call_args.kwargs["json"])


class TestRugReputationRules(unittest.TestCase):
    def test_seen_before_et_creator_rug_hist_flaggent_rug(self):
        from memebot import rug
        r, why = rug.is_rug(seen_before_count=2, s=None)
        self.assertTrue(r)
        self.assertTrue(any("seen_before" in w for w in why))
        r, why = rug.is_rug(creator_rug_history=1, s=None)
        self.assertTrue(r)
        self.assertTrue(any("creator_rug_hist" in w for w in why))

    def test_sous_les_seuils_pas_rug(self):
        from memebot import rug
        r, _ = rug.is_rug(seen_before_count=1, creator_rug_history=0, s=None)
        self.assertFalse(r)

    def test_seuils_ajustables_via_settings(self):
        from memebot import rug
        class S:
            rug_seen_before_min = 3
            rug_creator_rug_hist_min = 2
        r, _ = rug.is_rug(seen_before_count=2, creator_rug_history=1, s=S())
        self.assertFalse(r)

    def test_bundle_desactivable_via_rug_bundle_max(self):
        # recalibrage eval-rugs 07/12 : bundle>0 est anti-prédictif (AUC 0,29) -> RUG_BUNDLE_MAX=-1
        from memebot import rug
        r, why = rug.is_rug(bundle_buys=5, s=None)
        self.assertTrue(r)  # défaut : bundle > 0 -> rug (comportement historique)
        class S:
            rug_bundle_max = -1
        r, _ = rug.is_rug(bundle_buys=5, s=S())
        self.assertFalse(r)
