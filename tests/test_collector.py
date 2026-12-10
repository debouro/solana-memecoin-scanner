import asyncio
import sqlite3
import struct
import time
import unittest
from types import SimpleNamespace

from memebot import bonding, db
from memebot.collector import (
    Collector,
    backfill_curve_types,
    fetch_curves_robust,
    next_backoff,
    route_event,
)


def make_account(vtr, vsr, rtr, rsr, supply, complete=0):
    return struct.pack("<8s5QB", b"\x00" * 8, vtr, vsr, rtr, rsr, supply, complete)


class TestBackoff(unittest.TestCase):
    def test_backoff_grows_and_is_capped(self):
        self.assertEqual(next_backoff(1.0), 2.0)
        self.assertEqual(next_backoff(2.0), 4.0)
        self.assertEqual(next_backoff(45.0), 60.0)
        self.assertEqual(next_backoff(100.0), 60.0)


class TestRouteEvent(unittest.TestCase):
    def test_create_event_is_new_token_not_trade(self):
        # un événement de création contient signature + mint : il ne doit pas être pris pour un trade
        event = {
            "signature": "5abc...",
            "mint": "PumpMint111",
            "txType": "create",
            "name": "MyCoin",
            "symbol": "MYC",
            "traderPublicKey": "Creator",
        }
        self.assertEqual(route_event(event), "new_token")

    def test_migration_event(self):
        self.assertEqual(route_event({"txType": "migrate", "mint": "M"}), "migration")

    def test_trade_event(self):
        event = {"signature": "9xyz", "mint": "PumpMint111", "txType": "buy", "isBuy": True}
        self.assertEqual(route_event(event), "trade")

    def test_trade_event_with_token_metadata_is_trade(self):
        # RÉGRESSION : les vrais événements subscribeTrade PumpPortal incluent name/symbol/uri
        # -> ils ne doivent PAS être pris pour des créations (bug « reçus N / insérés 0 »)
        event = {"signature": "sigT", "mint": "PumpMint111", "txType": "buy",
                 "solAmount": "0.5", "tokenAmount": "1000", "traderPublicKey": "T",
                 "name": "MyCoin", "symbol": "MYC", "uri": "ipfs://...", "timestamp": 100}
        self.assertEqual(route_event(event), "trade")

    def test_create_event_with_name_is_new_token(self):
        event = {"signature": "sigC", "mint": "M", "txType": "create", "name": "Coin", "symbol": "C"}
        self.assertEqual(route_event(event), "new_token")

    def test_trade_without_txtype_but_solamount(self):
        self.assertEqual(route_event({"signature": "s", "mint": "M", "solAmount": "1"}), "trade")
        self.assertEqual(route_event({"mint": "M", "tokenAmount": "5"}), "trade")

    def test_create_without_txtype_but_with_name(self):
        self.assertEqual(route_event({"mint": "M", "name": "Coin"}), "new_token")

    def test_unknown_event(self):
        self.assertIsNone(route_event({}))
        self.assertIsNone(route_event({"hello": "world"}))


class FakeDex:
    def __init__(self, mcaps):
        self.mcaps = mcaps
        self.calls = 0

    def token_prices(self, mints):
        self.calls += 1
        return {m: {"marketCap": self.mcaps.get(m)} for m in mints}


class FakeGecko:
    def sol_price_usd(self):
        return 100.0


class FakeGeckoDown:
    def sol_price_usd(self):
        raise ConnectionError("CERTIFICATE_VERIFY_FAILED")


class FakeJournal:
    def __init__(self):
        self.events = []

    def append(self, e):
        self.events.append(e)


def make_collector(dex, stop_file="/tmp/memebot-test-stop-inexistant"):
    conn = sqlite3.connect(":memory:", check_same_thread=False)  # _trades_loop tourne en to_thread
    db.init_db(conn)
    journal = FakeJournal()
    s = SimpleNamespace(
        paper_only=True,
        gap_threshold_s=60.0,
        ws_alert_down_s=60.0,
        mcap_thresholds_usd=(12000.0, 15000.0, 20000.0),
        snapshot_offsets_s=(30.0,),
        stop_file=stop_file,
        telegram_bot_token="",
        request_timeout_s=5.0,
        allow_unvalidated_alerts=False,
        post_migration_offsets_s=(),
    )
    return Collector(s, conn, journal, None, None, dex, FakeGecko()), conn, journal


class TestProcessCoinCurveFallback(unittest.TestCase):
    def test_inconsistent_curve_falls_back_to_dexscreener_for_watch_alerts(self):
        mint = "mint1"
        dex = FakeDex({mint: 11000.0})
        col, conn, journal = make_collector(dex)
        db.insert_coin(conn, mint, "Pork Pork", "PORK", "creator1", 1000.0)
        alert_id = db.add_watch_alert(conn, 42, mint, 10000.0, 1000.0, direction="up")
        # vtr absurde -> mcap courbe illisible (mcap_sol >> vsr)
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 2000.0, raw, dex_fallback=True)  # mint avec alerte /alerte active
        fallback = [e for e in journal.events if e.get("type") == "curve_mcap_fallback_dex"]
        self.assertEqual(len(fallback), 1)
        self.assertEqual(fallback[0]["mcap_usd"], 11000.0)
        fired = [e for e in journal.events if e.get("type") == "watch_alert_fired"]
        self.assertEqual([e["alert_id"] for e in fired], [alert_id])
        self.assertEqual(fired[0]["mcap_usd"], 11000.0)
        self.assertEqual(db.due_watch_alerts(conn, mint), [])

    def test_inconsistent_curve_dex_mcap_drives_tracker_snapshot(self):
        mint = "mint2"
        dex = FakeDex({mint: 13000.0})
        col, conn, journal = make_collector(dex)
        db.insert_coin(conn, mint, "Coin", "CN", "creator2", 1000.0)
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 2000.0, raw, dex_fallback=True)
        row = conn.execute(
            "SELECT trigger, mcap_usd FROM snapshots WHERE mint=?", (mint,)
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], "mcap_12000")
        self.assertEqual(row[1], 13000.0)

    def test_consistent_curve_does_not_call_dexscreener(self):
        mint = "mint3"
        dex = FakeDex({mint: 999999.0})
        col, conn, journal = make_collector(dex)
        db.insert_coin(conn, mint, "Ok", "OK", "creator3", 1000.0)
        # courbe standard prouvée à la création (vtr-rtr=73e12, vsr-rsr=30 SOL)
        raw = make_account(1_073_000_000_000_000, 30_000_000_000,
                           1_000_000_000_000_000, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 2000.0, raw)
        self.assertEqual(dex.calls, 0)
        self.assertEqual([e for e in journal.events if e.get("type") == "curve_mcap_fallback_dex"], [])
        row = conn.execute("SELECT mcap_usd FROM snapshots WHERE mint=?", (mint,)).fetchone()
        self.assertIsNone(row)  # mcap ~ 2796 $ < 12000 : aucun seuil franchi
        ctype = conn.execute("SELECT curve_type FROM coins WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(ctype, "standard")

    def test_non_standard_curve_labelled_unknown_and_uses_dex(self):
        # cas réel Pork Pork (test-rpc) : écarts virtuels impossibles -> type 'unknown', mcap DexScreener
        mint = "mint4"
        dex = FakeDex({mint: 11000.0})
        col, conn, journal = make_collector(dex)
        db.insert_coin(conn, mint, "Pork Pork", "PORK", "creator4", 1000.0)
        raw = make_account(1_072_664_765_013_643, 159_695_752_586_648,
                           792_764_765_013_643, 49_893_386_247, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 2000.0, raw, dex_fallback=True)
        ctype = conn.execute("SELECT curve_type FROM coins WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(ctype, "unknown")
        self.assertEqual(
            [e["mcap_usd"] for e in journal.events if e.get("type") == "curve_mcap_fallback_dex"],
            [11000.0],
        )

    def test_mayhem_curve_labelled_mayhem_and_mcap_none(self):
        mint = "mint5"
        dex = FakeDex({mint: None})
        col, conn, journal = make_collector(dex)
        db.insert_coin(conn, mint, "May", "MAY", "creator5", 1000.0)
        raw = make_account(2_146_000_000_000_000, 30_000_000_000,
                           2_000_000_000_000_000, 0, bonding.MAYHEM_SUPPLY_RAW)
        col.process_coin(mint, 2000.0, raw)  # pas d'alerte /alerte -> aucun appel DexScreener
        ctype = conn.execute("SELECT curve_type FROM coins WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(ctype, "mayhem")
        self.assertEqual(dex.calls, 0)
        self.assertEqual([e for e in journal.events if e.get("type") == "curve_mcap_fallback_dex"], [])
        row = conn.execute("SELECT mcap_usd FROM snapshots WHERE mint=?", (mint,)).fetchone()
        self.assertIsNone(row)

    def test_non_standard_without_watch_makes_no_dex_call(self):
        # régression : le fallback DexScreener ne doit pas être appelé pour chaque coin non standard
        mint = "mint6"
        dex = FakeDex({mint: 11000.0})
        col, conn, journal = make_collector(dex)
        db.insert_coin(conn, mint, "Pork", "PRK", "creator6", 1000.0)
        raw = make_account(1_072_664_765_013_643, 159_695_752_586_648,
                           792_764_765_013_643, 49_893_386_247, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 2000.0, raw, dex_fallback=False)
        self.assertEqual(dex.calls, 0)
        self.assertEqual([e for e in journal.events if e.get("type") == "curve_mcap_fallback_dex"], [])
        ctype = conn.execute("SELECT curve_type FROM coins WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(ctype, "unknown")


class FakeRpcCurves:
    def __init__(self, data):
        self.data = data

    def get_bonding_curves(self, mints):
        return {m: self.data.get(m) for m in mints}


class TestBackfillCurveTypes(unittest.TestCase):
    def test_backfill_reclasse_uniquement_les_non_classes(self):
        conn = sqlite3.connect(":memory:")
        db.init_db(conn)
        db.insert_coin(conn, "Std", "S", "S", "C", 1.0)                          # NULL -> à reclasser
        db.insert_coin(conn, "May2", "M2", "M2", "C", 2.0)                       # NULL -> à reclasser
        db.insert_coin(conn, "Gone", "G", "G", "C", 3.0)                         # NULL, compte absent
        db.insert_coin(conn, "Deja", "D", "D", "C", 4.0, curve_type="standard")  # déjà classé : ignoré
        raw_std = make_account(1_073_000_000_000_000, 30_000_000_000,
                               1_000_000_000_000_000, 0, bonding.STANDARD_SUPPLY_RAW)
        raw_may = make_account(2_146_000_000_000_000, 30_000_000_000,
                               2_000_000_000_000_000, 0, bonding.MAYHEM_SUPPLY_RAW)
        rpc = FakeRpcCurves({"Std": raw_std, "May2": raw_may, "Gone": None})
        out = backfill_curve_types(conn, rpc)
        self.assertEqual(out["a_traiter"], 3)
        self.assertEqual(out["standard"], 1)
        self.assertEqual(out["mayhem"], 1)
        self.assertEqual(out["sans_compte"], 1)
        self.assertEqual(out["erreurs_rpc"], 0)
        get = lambda m: conn.execute("SELECT curve_type FROM coins WHERE mint=?", (m,)).fetchone()[0]
        self.assertEqual(get("Std"), "standard")
        self.assertEqual(get("May2"), "mayhem")
        self.assertIsNone(get("Gone"))       # jamais deviné
        self.assertEqual(get("Deja"), "standard")  # inchangé

    def test_backfill_detail_unknown(self):
        conn = sqlite3.connect(":memory:")
        db.init_db(conn)
        db.insert_coin(conn, "BadK", "B", "B", "C", 1.0)   # supply 1 Md mais produit faux
        db.insert_coin(conn, "BadS", "S", "S", "C", 2.0)   # supply ni 1 Md ni 2 Md
        db.insert_coin(conn, "Short", "H", "H", "C", 3.0)  # compte trop court
        raw_badk = make_account(1_072_664_765_013_643, 159_695_752_586_648,
                                792_764_765_013_643, 49_893_386_247, bonding.STANDARD_SUPPLY_RAW)
        raw_bads = make_account(1_073_000_000_000_000, 30_000_000_000,
                                1_000_000_000_000_000, 0, 999)
        rpc = FakeRpcCurves({"BadK": raw_badk, "BadS": raw_bads, "Short": b"\x00" * 20})
        out = backfill_curve_types(conn, rpc)
        self.assertEqual(out["unknown"], 3)
        self.assertEqual(out["unknown_detail"], {"supply_inconnue": 1, "produit_faux": 1, "parse_ko": 1})

    def test_backfill_repare_les_fausses_migrations(self):
        # coin marqué 'migrated' à cause d'erreurs RPC, mais sa courbe existe et n'est pas clôturée
        conn = sqlite3.connect(":memory:")
        db.init_db(conn)
        db.insert_coin(conn, "Fake", "F", "F", "C", 1.0)  # curve_type NULL
        db.mark_migrated(conn, "Fake", 2.0)
        raw_std = make_account(1_073_000_000_000_000, 30_000_000_000,
                               793_100_000_000_000, 0, bonding.STANDARD_SUPPLY_RAW)
        out = backfill_curve_types(conn, FakeRpcCurves({"Fake": raw_std}))
        self.assertEqual(out["fausses_migrations_reparees"], 1)
        self.assertEqual(out["standard"], 1)
        row = conn.execute("SELECT status, curve_type FROM coins WHERE mint='Fake'").fetchone()
        self.assertEqual(row[0], "active")
        self.assertEqual(row[1], "standard")

    def test_backfill_ne_touche_pas_une_vraie_migration(self):
        # courbe clôturée (complete=1) : la migration est réelle, on ne restaure pas
        conn = sqlite3.connect(":memory:")
        db.init_db(conn)
        db.insert_coin(conn, "Real", "R", "R", "C", 1.0)
        db.mark_migrated(conn, "Real", 2.0)
        raw_done = make_account(0, 0, 0, 0, bonding.STANDARD_SUPPLY_RAW, complete=1)
        out = backfill_curve_types(conn, FakeRpcCurves({"Real": raw_done}))
        self.assertEqual(out["fausses_migrations_reparees"], 0)
        row = conn.execute("SELECT status FROM coins WHERE mint='Real'").fetchone()
        self.assertEqual(row[0], "migrated")


class FakeRpcPoll:
    def __init__(self, curves=None, fail_big=False):
        self.curves = curves or {}
        self.fail_big = fail_big
        self.calls = []
        self.sig_calls = 0
        self.sig_mints = []
        self.sig_until = []          # curseur `until` de chaque appel (None = page récente)
        self.sig_pages = {}          # {mint: {"__recent__"|until: [sigs]}}
        self.tx_calls = []

    def bonding_curve_address(self, mint):
        # vraie dérivation PDA si le mint est un pubkey valide, sinon fallback lisible
        try:
            from solders.pubkey import Pubkey
            return str(Pubkey.find_program_address(
                [b"bonding-curve", bytes(Pubkey.from_string(mint))],
                Pubkey.from_string("6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"),
            )[0])
        except Exception:
            return "curve-" + mint

    def get_account_lamports(self, addr):
        return getattr(self, "lamports", None)

    def get_mint_authorities(self, mint):
        # défaut : autorités révoquées ("", "") comme sur pump.fun standard
        return getattr(self, "mint_auths", ("", ""))

    def get_wallet_balances(self, pubkeys):
        return getattr(self, "wallet_balances", {w: 50_000_000 for w in pubkeys})

    def get_bonding_curves(self, mints):
        self.calls.append(list(mints))
        if self.fail_big and len(mints) > 10:
            raise RuntimeError("429 Too Many Requests")
        return {m: self.curves.get(m) for m in mints}

    def recent_signatures_meta(self, mint, limit=100, until=None, prefer=None):
        self.sig_calls += 1
        self.sig_mints.append(mint)
        self.sig_until.append(until)
        self.sig_prefers = getattr(self, "sig_prefers", []) + [prefer]
        entries = self.sig_pages.get(mint, {}).get(until if until else "__recent__", [])
        n = len(entries)
        # slot croissant avec la récence : le plus ancien (fin de liste) a le plus petit slot
        return [{"signature": s, "slot": 1_000_000 + (n - 1 - i), "blockTime": None, "err": None}
                for i, s in enumerate(entries)]

    def recent_signatures(self, mint, limit=100, until=None, prefer=None):
        return [e["signature"] for e in self.recent_signatures_meta(mint, limit=limit, until=until, prefer=prefer)
                if not e.get("err")]

    def get_transaction(self, sig, prefer=None):
        self.tx_calls.append(sig)
        return getattr(self, "txs", {}).get(sig)  # None par défaut : rien d'inséré, appel tracé

    def get_bonding_curve(self, mint):
        return self.curves.get(mint)

    def get_account_owner(self, addr, prefer=None):
        return getattr(self, "mint_owner", bonding.TOKEN_2022_PROGRAM_ID)

    def get_token_largest_accounts(self, mint, limit=20, prefer=None):
        return getattr(self, "largest_accounts", {}).get(mint, [])[:limit]

    def get_token_accounts_by_mint(self, mint, token_program=None, limit=1000, prefer=None):
        # défaut : DAS "vide" -> le code retombe sur getTokenLargestAccounts
        return getattr(self, "token_accounts", {}).get(mint, [])

    def get_token_account_balance(self, ata, prefer=None):
        return getattr(self, "ata_balances", {}).get(ata, 0)


class TestFetchCurvesRobust(unittest.TestCase):
    def test_batch_en_echec_est_decoupe_en_sous_batchs(self):
        raw = make_account(1_073_000_000_000_000, 30_000_000_000,
                           1_000_000_000_000_000, 0, bonding.STANDARD_SUPPLY_RAW)
        rpc = FakeRpcPoll(curves={f"m{i}": raw for i in range(25)}, fail_big=True)
        errors = []
        out, failed = fetch_curves_robust(rpc, [f"m{i}" for i in range(25)], on_error=errors.append)
        self.assertEqual(len(out), 25)
        self.assertTrue(all(v is not None for v in out.values()))
        self.assertEqual(failed, set())  # sous-batchs OK -> aucune erreur restante
        self.assertTrue(errors)  # le batch de 100 a échoué puis a été découpé

    def test_echec_total_met_none_dans_failed_pas_sans_compte(self):
        class AlwaysFail:
            def get_bonding_curves(self, mints):
                raise RuntimeError("rpc down")

        out, failed = fetch_curves_robust(AlwaysFail(), ["a", "b", "c"])
        self.assertEqual(out, {})  # rien de conclu
        self.assertEqual(failed, {"a", "b", "c"})  # erreur RPC, PAS "compte absent"

    def test_batchs_appeles_en_parallele(self):
        # 5 batchs x 50 ms : en séquentiel = 250 ms, en parallèle ≈ 50-100 ms
        import time
        raw = make_account(1_073_000_000_000_000, 30_000_000_000,
                           793_100_000_000_000, 0, bonding.STANDARD_SUPPLY_RAW)

        class SlowRpc:
            def get_bonding_curves(self, mints):
                time.sleep(0.05)
                return {m: raw for m in mints}

        mints = [f"m{i}" for i in range(500)]  # 5 batchs de 100
        t0 = time.time()
        out, failed = fetch_curves_robust(SlowRpc(), mints)
        elapsed = time.time() - t0
        self.assertEqual(len(out), 500)
        self.assertEqual(failed, set())
        self.assertLess(elapsed, 0.2)  # parallèle : bien sous les 250 ms séquentiels


class TestSolPrice(unittest.TestCase):
    def test_sol_price_en_echec_renvoie_none_et_journalise(self):
        # sans prix SOL, mcap_usd = None -> aucun franchissement détecté (jamais deviné)
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        db.init_db(conn)
        journal = FakeJournal()
        import types
        s = types.SimpleNamespace(paper_only=True, gap_threshold_s=60.0,
                                  mcap_thresholds_usd=(12000.0,), snapshot_offsets_s=(30.0,),
                                  stop_file="/tmp/x", telegram_bot_token="", request_timeout_s=5.0,
                                  allow_unvalidated_alerts=False, post_migration_offsets_s=())
        col = Collector(s, conn, journal, None, None, FakeDex({}), FakeGeckoDown())
        self.assertIsNone(col.sol_price_usd())
        self.assertTrue(any(e.get("type") == "sol_price_error" for e in journal.events))


class TestHandleNewToken(unittest.TestCase):
    def test_mayhem_flag_sets_curve_type_and_uri(self):
        col, conn, journal = make_collector(FakeDex({}))
        col.handle_new_token({"mint": "M1", "name": "May", "symbol": "MAY",
                              "traderPublicKey": "C", "timestamp": 100.0, "pool": "pump",
                              "is_mayhem_mode": True, "uri": "https://ipfs.io/ipfs/x"})
        row = conn.execute("SELECT curve_type, social_json FROM coins WHERE mint='M1'").fetchone()
        self.assertEqual(row[0], "mayhem")
        self.assertIn("https://ipfs.io/ipfs/x", row[1])

    def test_standard_create_leaves_curve_type_null(self):
        col, conn, journal = make_collector(FakeDex({}))
        col.handle_new_token({"mint": "M2", "name": "Std", "symbol": "STD", "pool": "pump",
                              "is_mayhem_mode": False, "timestamp": 100.0})
        row = conn.execute("SELECT curve_type FROM coins WHERE mint='M2'").fetchone()
        self.assertIsNone(row[0])  # la preuve viendra de la courbe (jamais deviné)

    def test_non_pump_pool_counted_and_ignored(self):
        col, conn, journal = make_collector(FakeDex({}))
        col.handle_new_token({"mint": "M3", "name": "X", "pool": "raydium", "timestamp": 100.0})
        col.handle_new_token({"mint": "M4", "name": "Y", "pool": "pump.fun", "timestamp": 101.0})
        n = conn.execute("SELECT COUNT(*) FROM coins").fetchone()[0]
        self.assertEqual(n, 0)  # aucun suivi
        self.assertEqual(db.get_meta(conn, "ignored_non_pump_pools"), "2")
        self.assertTrue(any(e.get("type") == "ignored_pool" for e in journal.events))

    def test_mayhem_flag_wins_over_curve_proof(self):
        # coin mayhem (flag WS) dont la courbe passe encore la preuve à la création : mcap reste vide
        mint = "M5"
        dex = FakeDex({})
        col, conn, journal = make_collector(dex)
        col.handle_new_token({"mint": mint, "name": "May", "pool": "pump",
                              "is_mayhem_mode": True, "timestamp": 100.0})
        raw = make_account(1_073_000_000_000_000, 30_000_000_000,
                           793_100_000_000_000, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 200.0, raw)
        self.assertEqual(dex.calls, 0)  # pas de fallback DexScreener sans alerte
        self.assertEqual([e for e in journal.events if e.get("type") == "curve_mcap_fallback_dex"], [])
        row = conn.execute("SELECT mcap_usd FROM snapshots WHERE mint=?", (mint,)).fetchone()
        self.assertIsNone(row)
        ctype = conn.execute("SELECT curve_type FROM coins WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(ctype, "mayhem")


class TestWsTradeLoopFiltrageEtBatch(unittest.TestCase):
    def test_filtre_les_mints_non_suivis_et_commit_par_lot(self):
        import pathlib
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stop = pathlib.Path(tmp.name) / "STOP"
        col, conn, journal = make_collector(FakeDex({}), stop_file=str(stop))
        col.pumpportal = FakePortal([
            {"txType": "buy", "mint": "SUIVI", "signature": "s1", "isBuy": True,
             "solAmount": 1.0, "traderPublicKey": "T", "timestamp": 5.0},
            {"txType": "buy", "mint": "INCONNU", "signature": "s2", "isBuy": True,
             "solAmount": 9.0, "traderPublicKey": "X", "timestamp": 6.0},
        ])
        col._tracked_mints = {"SUIVI"}

        async def run():
            task = asyncio.create_task(col._ws_trade_loop())
            await asyncio.sleep(0.2)
            stop.touch()
            await asyncio.wait_for(task, timeout=5)

        asyncio.run(run())
        n = conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
        self.assertEqual(n, 1)  # seul le mint suivi est inséré
        row = conn.execute("SELECT mint FROM trades").fetchone()
        self.assertEqual(row[0], "SUIVI")
        # pas de journal par trade, mais un résumé de lot
        self.assertFalse(any(e.get("type") == "trade" for e in journal.events))
        self.assertTrue(any(e.get("type") == "ws_trade_batch" for e in journal.events))

    def test_flush_periodique_en_flux_faible(self):
        # RÉGRESSION : connexion ouverte + < 100 événements -> le trade doit être commité
        # dans les ~5 s (flusher périodique), pas retenu en mémoire jusqu'à la reconnexion
        import pathlib
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stop = pathlib.Path(tmp.name) / "STOP"
        col, conn, journal = make_collector(FakeDex({}), stop_file=str(stop))

        class SlowPortal:
            def subscribe(self, topics=("subscribeTrade",)):
                async def gen():
                    yield {"txType": "buy", "mint": "SUIVI", "signature": "s1", "solAmount": 1.0,
                           "traderPublicKey": "T", "timestamp": 5.0, "name": "N", "symbol": "S"}
                    await asyncio.sleep(8)  # connexion ouverte, plus aucun événement, puis fin
                return gen()

        col.pumpportal = SlowPortal()
        col._tracked_mints = {"SUIVI"}

        async def run():
            task = asyncio.create_task(col._ws_trade_loop())
            await asyncio.sleep(6.5)  # > 5 s du flusher
            n = conn.execute("SELECT COUNT(*) FROM trades WHERE mint='SUIVI'").fetchone()[0]
            stop.touch()
            await asyncio.wait_for(task, timeout=15)
            return n

        n = asyncio.run(run())
        self.assertEqual(n, 1)  # commité SANS attendre la fin de connexion ni 100 événements

    def test_velocity_filter_persists_across_restart(self):
        # un coin qui a DÉJÀ atteint 6k$ (snapshot en base) ne repasse pas 'out' après un restart
        import time
        col, conn, journal = make_collector(FakeDex({}))
        now = time.time()
        db.insert_coin(conn, "V", "C", "C", "cr", now - 10000, curve_type="standard")
        db.insert_snapshot(conn, mint="V", ts=now - 9000, trigger="mcap_6000",
                           mcap_usd=6500.0, price_usd=0.00001, holders=None,
                           top10_weight=None, creator_share=None)
        col._reached_velocity = set()  # restart : mémoire vide
        col._apply_velocity_filter("V", now, 5000.0)  # retombé sous 6k$, âge > 300 s
        status = conn.execute("SELECT status FROM coins WHERE mint='V'").fetchone()[0]
        self.assertEqual(status, "active")

    def test_ws_trade_sets_is_creator(self):
        col, conn, journal = make_collector(FakeDex({}))
        db.insert_coin(conn, "M", "N", "S", "CreatorX", 1.0)
        col.handle_trade({"signature": "sigC", "mint": "M", "txType": "buy",
                          "solAmount": 1.0, "tokenAmount": 10.0,
                          "traderPublicKey": "CreatorX", "timestamp": 100.0})
        row = conn.execute("SELECT is_creator FROM trades WHERE signature='sigC'").fetchone()
        self.assertEqual(row[0], 1)

    def test_rpc_backfill_completes_bundle_flag_of_ws_trade(self):
        # RÉGRESSION : un trade arrivé d'abord par le WS (sans flags) doit voir son flag
        # is_bundle complété quand le backfill RPC parse la transaction (upsert)
        from memebot import txparse
        from tests.test_txparse import make_tx, pump_ix
        col, conn, journal = make_collector(FakeDex({}))
        mint = "B1"
        db.insert_coin(conn, mint, "B", "B", "cr", 1000.0, curve_type="standard")
        db.insert_trade(conn, signature="sigB1", mint=mint, ts=1005.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader="T", is_bundle=0)  # via WS
        col.rpc = FakeRpcPoll(curves={})
        col.rpc.txs = {"sigB1": make_tx([
            pump_ix(txparse.BUY_DISCRIMINATOR, 1_000_000, 100_000_000),
            pump_ix(txparse.BUY_DISCRIMINATOR, 2_000_000, 200_000_000),  # 2 achats = bundle
        ])}
        col._ingest_sigs(mint, "cr", ["sigB1"], 1010.0, 10)
        row = conn.execute("SELECT is_bundle FROM trades WHERE signature='sigB1'").fetchone()
        self.assertEqual(row[0], 1)  # flag complété par le RPC malgré le doublon WS

    def test_decision_backfill_walks_back_to_first_trades(self):
        # Phase 2.4 : 1 appel getSignaturesForAddress(limit=1000) sur HELIUS, puis getTransaction
        # UNIQUEMENT sur les 25 signatures les plus ANCIENNES (achat créateur/snipers/bundles)
        import time
        from memebot import txparse
        from tests.test_txparse import make_tx, pump_ix
        col, conn, journal = make_collector(FakeDex({}))
        mint = "H1"
        db.insert_coin(conn, mint, "H", "H", "cr", 1000.0, curve_type="standard")
        col.rpc = FakeRpcPoll(curves={})
        sigs = [f"s{i}" for i in range(60)]  # s0 = plus ancienne, s59 = plus récente
        col.rpc.sig_pages = {mint: {"__recent__": list(reversed(sigs))}}  # récentes d'abord
        col.rpc.txs = {s: make_tx([pump_ix(txparse.BUY_DISCRIMINATOR, 1_000_000, 100_000_000)]) for s in sigs}
        now = time.time()
        for s in sigs:
            col.rpc.txs[s]["blockTime"] = now - 10
        n = col._backfill_mint_now(mint, "cr", now)
        self.assertEqual(n, 50)  # 25 plus anciennes + 25 plus récentes
        self.assertEqual(sorted(col.rpc.tx_calls), sorted(sigs[:25] + sigs[-25:]))
        self.assertEqual(col.rpc.sig_prefers, ["helius"])  # routé Helius (1 crédit vs ~40 CU Alchemy)
        self.assertEqual(db.get_meta(conn, f"tsig_{mint}"), "s0")   # curseur sur la plus ancienne
        self.assertEqual(db.get_meta(conn, f"tsigdone_{mint}"), "1")  # 60 < 1000 -> historique complet
        sig = dict(conn.execute("SELECT name, value FROM signals WHERE mint=?", (mint,)).fetchall())
        self.assertEqual(sig["sigs_total"], 60.0)
        self.assertEqual(sig["launch_burst"], 3.0)  # 3 premiers slots

    def test_backfill_coverage_incomplete_si_1000_sigs(self):
        # Phase 2.4 : si les 1000 signatures sont atteintes -> couverture incomplète (flag meta)
        import time
        col, conn, journal = make_collector(FakeDex({}))
        mint = "H2"
        db.insert_coin(conn, mint, "H", "H", "cr", 1000.0, curve_type="standard")
        col.rpc = FakeRpcPoll(curves={})
        col.rpc.sig_pages = {mint: {"__recent__": [f"s{i}" for i in range(1000)]}}
        col.rpc.txs = {}
        col._backfill_mint_now(mint, "cr", time.time())
        self.assertEqual(db.get_meta(conn, f"trade_coverage_incomplete_{mint}"), "1")
        self.assertIsNone(db.get_meta(conn, f"tsigdone_{mint}"))

    def test_decision_stores_chain_holder_stats(self):
        # à la décision 12k$, les stats holders on-chain (même instant) sont stockées dans le snapshot
        import time
        col, conn, journal = make_collector(FakeDex({}))
        mint = "So11111111111111111111111111111111111111112"  # pubkey valide (dérivation ATA)
        creator = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"  # pubkey valide
        db.insert_coin(conn, mint, "C", "C", creator, 1000.0, curve_type="standard")
        col.rpc = FakeRpcPoll(curves={})
        col.rpc.mint_owner = bonding.TOKEN_2022_PROGRAM_ID
        rtr = 800_000_000_000_000
        col.rpc.curves[mint] = make_account(1_073_000_000_000_000, 30_000_000_000, rtr, 0,
                                            bonding.STANDARD_SUPPLY_RAW)
        curve_pda = col.rpc.bonding_curve_address(mint)
        curve_ata = bonding.token_account_address(curve_pda, mint, bonding.TOKEN_2022_PROGRAM_ID)
        creator_ata = bonding.token_account_address(creator, mint, bonding.TOKEN_2022_PROGRAM_ID)
        col.rpc.largest_accounts = {mint: [
            {"address": curve_ata, "amount_raw": rtr},
            {"address": "w0", "amount_raw": 150_000_000_000_000},
            {"address": "w1", "amount_raw": 50_000_000_000_000},
        ]}
        col.rpc.ata_balances = {creator_ata: 40_000_000_000_000}  # 40/200 = 0.2
        col.dexscreener = FakeDex({mint: 13000.0})
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, time.time(), raw, dex_fallback=True)
        row = conn.execute(
            "SELECT top10_weight_chain, creator_share_chain FROM snapshots "
            "WHERE mint=? AND trigger='mcap_12000'", (mint,)
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertAlmostEqual(row[0], 1.0, places=9)   # (150+50)/200
        self.assertAlmostEqual(row[1], 0.2, places=9)   # 40/200


class TestMaybeAlertRugSuppression(unittest.TestCase):
    MINT = "So11111111111111111111111111111111111111112"

    def _col_with_capture(self):
        col, conn, journal = make_collector(FakeDex({}))
        sent = []
        col._alert_sender = lambda: (lambda m, text, buttons: sent.append((m, text)))
        col.s.allow_unvalidated_alerts = True
        return col, conn, journal, sent

    def _dec_snapshot(self, conn, mint):
        db.insert_snapshot(conn, mint=mint, ts=2000.0, trigger="mcap_12000", mcap_usd=12000.0,
                           price_usd=1.0, holders=None, top10_weight=None, creator_share=None)

    def test_rug_coin_gets_no_banger_alert(self):
        # RÉGRESSION : un coin flagué rug à 12k$ ne doit PAS recevoir l'alerte Banger,
        # seulement une courte notice 🚫 avec les raisons
        col, conn, journal, sent = self._col_with_capture()
        col.s.telegram_bot_token = "fake-token"  # sinon la notice 🚫 n'est pas envoyée
        db.insert_coin(conn, self.MINT, "R", "R", "cr", 1000.0, curve_type="standard")
        db.set_status(conn, self.MINT, "rug")
        db.set_meta(conn, f"rug_reasons_{self.MINT}", "fees=0.50SOL,bundle x2")
        self._dec_snapshot(conn, self.MINT)
        col._maybe_alert(self.MINT, 2000.0, 12000.0, [SimpleNamespace(label="mcap_12000")])
        self.assertTrue(any(e.get("type") == "alert_suppressed_rug" for e in journal.events))
        self.assertEqual(len(sent), 1)
        self.assertIn("Rug détecté", sent[0][1])
        self.assertIn("fees=0.50SOL", sent[0][1])
        self.assertNotIn("Banger Alert", sent[0][1])

    def test_non_rug_coin_gets_banger_alert(self):
        col, conn, journal, sent = self._col_with_capture()
        db.insert_coin(conn, self.MINT, "G", "G", "cr", 1000.0, curve_type="standard")
        self._dec_snapshot(conn, self.MINT)
        col._maybe_alert(self.MINT, 2000.0, 12000.0, [SimpleNamespace(label="mcap_12000")])
        self.assertFalse(any(e.get("type") == "alert_suppressed_rug" for e in journal.events))
        self.assertEqual(len(sent), 1)
        self.assertIn("Banger Alert", sent[0][1])


class TestTradeSignalsAtDecision(unittest.TestCase):
    MINT = "So11111111111111111111111111111111111111112"
    CREATOR = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"

    def test_signals(self):
        col, conn, journal = make_collector(FakeDex({}))
        created = 1000.0
        db.insert_coin(conn, self.MINT, "N", "S", self.CREATOR, created, curve_type="standard")
        # un autre token lancé par le même créateur -> historique = 1
        db.insert_coin(conn, "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "O", "O",
                       self.CREATOR, 500.0, curve_type="standard")
        # créateur achète à t=1000 ; bot "frais" achète à t=5500 (dans l'heure avant t_dec=6000) ;
        # sniper achète à t=1010 (dans les 60 s) ; vieux wallet achète à t=100
        db.insert_trade(conn, signature="a", mint=self.MINT, ts=1000.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader=self.CREATOR)
        db.insert_trade(conn, signature="b", mint=self.MINT, ts=2000.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader="oldWallet")
        db.insert_trade(conn, signature="c", mint=self.MINT, ts=1010.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader="sniper1")
        db.insert_trade(conn, signature="d", mint=self.MINT, ts=5500.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader="freshBot")
        # wash : 2ème achat du même bot
        db.insert_trade(conn, signature="e", mint=self.MINT, ts=5600.0, side="buy",
                        sol_amount=1.0, token_amount=50.0, trader="freshBot")
        sig = col._trade_signals_at_decision(self.MINT, self.CREATOR, 6000.0, created)
        self.assertAlmostEqual(sig["fresh_holdings_pct"], 150.0 / 450.0, places=9)  # freshBot 150/450
        self.assertEqual(sig["unique_buyers"], 4)
        self.assertEqual(sig["buy_count"], 5)
        self.assertEqual(sig["sniper_buys"], 1)  # sniper1 à t=1010 <= 1000+60
        self.assertEqual(sig["creator_prior_launches"], 1)


class TestRss(unittest.TestCase):
    def test_rss_mb_lit_proc(self):
        from memebot.collector import _rss_mb
        rss = _rss_mb()
        if rss is not None:  # Linux
            self.assertGreater(rss, 1.0)


class TestHandleTrade(unittest.TestCase):
    def test_ws_trade_event_is_inserted(self):
        col, conn, journal = make_collector(FakeDex({}))
        db.insert_coin(conn, "M", "N", "S", "C", 1.0)
        ok = col.handle_trade({"signature": "sig1", "mint": "M", "txType": "buy", "isBuy": True,
                               "solAmount": 0.5, "tokenAmount": 1000.0,
                               "traderPublicKey": "T", "timestamp": 100.0})
        self.assertTrue(ok)
        row = conn.execute(
            "SELECT side, sol_amount, token_amount, trader FROM trades WHERE signature='sig1' AND mint='M'"
        ).fetchone()
        self.assertEqual(tuple(row), ("buy", 0.5, 1000.0, "T"))
        # doublon (même signature) : pas réinséré
        ok2 = col.handle_trade({"signature": "sig1", "mint": "M", "txType": "buy", "isBuy": True})
        self.assertFalse(ok2)
        n = conn.execute("SELECT COUNT(*) FROM trades WHERE signature='sig1'").fetchone()[0]
        self.assertEqual(n, 1)

    def test_ws_trade_side_from_txtype_when_isbuy_missing(self):
        # schéma réel subscribeTrade : txType buy/sell, pas de champ isBuy
        col, conn, journal = make_collector(FakeDex({}))
        db.insert_coin(conn, "M", "N", "S", "C", 1.0)
        col.handle_trade({"signature": "sigB", "mint": "M", "txType": "buy",
                          "solAmount": 0.5, "tokenAmount": 1000.0, "traderPublicKey": "T"})
        col.handle_trade({"signature": "sigS", "mint": "M", "txType": "sell",
                          "solAmount": 0.2, "tokenAmount": 400.0, "traderPublicKey": "T"})
        sides = dict(conn.execute("SELECT signature, side FROM trades").fetchall())
        self.assertEqual(sides, {"sigB": "buy", "sigS": "sell"})

    def test_new_token_is_tracked_immediately(self):
        col, conn, journal = make_collector(FakeDex({}))
        self.assertNotIn("NEW1", col._tracked_mints)
        col.handle_new_token({"mint": "NEW1", "name": "N", "symbol": "S",
                              "traderPublicKey": "C", "signature": "sigC", "txType": "create",
                              "timestamp": 1.0})
        self.assertIn("NEW1", col._tracked_mints)


class FakePortal:
    def __init__(self, events):
        self.events = events
        self.topics_seen = []

    def subscribe(self, topics=("subscribeNewToken", "subscribeMigration")):
        self.topics_seen.append(tuple(topics))

        async def gen():
            for e in self.events:
                yield e

        return gen()


class FakePortalZombie:
    """Flux qui envoie un événement puis reste muet (connexion zombie)."""

    def __init__(self, events):
        self.events = events

    def subscribe(self, topics=("subscribeNewToken",)):
        async def gen():
            for e in self.events:
                yield e
            await asyncio.sleep(3600)  # plus rien : simule une connexion ouverte mais muette

        return gen()


class TestWsLoops(unittest.TestCase):
    def _collector_with_stop(self, tmp):
        import pathlib
        stop = pathlib.Path(tmp) / "STOP"
        return make_collector(FakeDex({}), stop_file=str(stop)), stop

    def test_ws_read_timeout_force_reconnexion(self):
        # flux muet après 1 événement -> ws_read_timeout journalisé -> reconnexion
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        (col, conn, journal), stop = self._collector_with_stop(tmp.name)
        col.pumpportal = FakePortalZombie([{"txType": "buy", "mint": "M", "signature": "s1", "isBuy": True}])
        col.WS_READ_TIMEOUT_S = 0.2

        async def run():
            task = asyncio.create_task(col._ws_trade_loop())
            await asyncio.sleep(0.6)  # laisse le timeout se déclencher
            stop.touch()
            await asyncio.wait_for(task, timeout=5)

        asyncio.run(run())
        self.assertTrue(any(e.get("type") == "ws_read_timeout" and e.get("stream") == "trades"
                            for e in journal.events))

    def test_ws_trade_loop_connexion_dediee_et_insertion(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        (col, conn, journal), stop = self._collector_with_stop(tmp.name)
        col.pumpportal = FakePortal([
            {"txType": "buy", "mint": "M", "signature": "s1", "isBuy": True,
             "solAmount": 1.0, "traderPublicKey": "T", "timestamp": 5.0},
            {"txType": "sell", "mint": "M", "signature": "s2", "isBuy": False, "timestamp": 6.0},
        ])
        col._tracked_mints = {"M"}

        async def run():
            task = asyncio.create_task(col._ws_trade_loop())
            await asyncio.sleep(0.2)
            stop.touch()
            await asyncio.wait_for(task, timeout=5)

        asyncio.run(run())
        self.assertEqual(col.pumpportal.topics_seen, [("subscribeTrade",)])
        n = conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
        self.assertEqual(n, 2)

    def test_ws_loop_tokens_ne_souscrit_pas_aux_trades(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        (col, conn, journal), stop = self._collector_with_stop(tmp.name)
        col.pumpportal = FakePortal([
            {"txType": "create", "mint": "M", "name": "C", "symbol": "C", "pool": "pump",
             "traderPublicKey": "CR", "timestamp": 5.0},
        ])

        async def run():
            task = asyncio.create_task(col._ws_loop())
            await asyncio.sleep(0.2)
            stop.touch()
            await asyncio.wait_for(task, timeout=5)

        asyncio.run(run())
        self.assertEqual(col.pumpportal.topics_seen, [("subscribeNewToken", "subscribeMigration")])
        n = conn.execute("SELECT COUNT(*) FROM coins").fetchone()[0]
        self.assertEqual(n, 1)


class TestPollActive(unittest.TestCase):
    def test_poll_active_ne_lance_plus_le_backfill_trades(self):
        # régression : le backfill trades dans poll_active créait des cycles > 60 s -> faux trous
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        for i in range(3):
            db.insert_coin(conn, f"T{i}", "C", "C", "cr", float(i))
        for k in range(13):  # plus que l'ancien seuil de 12 cycles
            asyncio.run(col.poll_active(1000.0 + 5 * k))
        self.assertEqual(col.rpc.sig_calls, 0)

    def test_trades_loop_sweep_a_part_puis_stop(self):
        import pathlib
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stop = pathlib.Path(tmp.name) / "STOP"
        col, conn, journal = make_collector(FakeDex({}), stop_file=str(stop))
        import time
        db.insert_coin(conn, "T1", "C", "C", "cr", time.time() - 60)  # coin "chaud" (créé < 2 h)
        col.rpc = FakeRpcPoll(curves={})
        col._last_mcap["T1"] = 9000.0  # a franchi 6k$ -> éligible au backfill ciblé
        col.TRADE_INTERVAL_S = 0.05

        async def run_once():
            task = asyncio.create_task(col._trades_loop())
            await asyncio.sleep(0.12)  # laisse passer une sweep
            stop.touch()
            await asyncio.wait_for(task, timeout=5)

        asyncio.run(run_once())
        self.assertGreaterEqual(col.rpc.sig_calls, 1)  # le backfill tourne hors du cycle de polling

    def test_round_robin_et_migration_si_courbe_disparue(self):
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})  # aucune courbe -> comptes absents
        for i in range(5):
            db.insert_coin(conn, f"M{i}", "C", "C", "cr", -100000.0 + i)  # vieux coins -> round-robin seul
        col.CURVE_COINS_PER_CYCLE = 2
        asyncio.run(col.poll_active(100.0))
        self.assertEqual(sum(len(c) for c in col.rpc.calls), 2)  # round-robin : 2 coins/cycle
        for k in range(1, 8):
            asyncio.run(col.poll_active(100.0 + 5 * k))
        # après 3 lectures sans compte par coin : marqués migrés (migration manquée par le WS)
        n = conn.execute("SELECT COUNT(*) FROM coins WHERE status='migrated'").fetchone()[0]
        self.assertEqual(n, 5)
        self.assertTrue(any(e.get("type") == "migration_detected_no_curve" for e in journal.events))

    def test_poll_active_priorise_recents_et_proches_du_seuil(self):
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        now = 100000.0
        for i in range(5):
            db.insert_coin(conn, f"OLD{i}", "C", "C", "cr", now - 10000)  # vieux -> round-robin
        for i in range(3):
            db.insert_coin(conn, f"NEW{i}", "C", "C", "cr", now - 60)      # récents -> prioritaires
        col._last_mcap["OLD0"] = 5000.0  # >= 40 % de 12000 -> prioritaire aussi
        col.CURVE_COINS_PER_CYCLE = 2
        asyncio.run(col.poll_active(now))
        polled = set()
        for c in col.rpc.calls:
            polled.update(c)
        for i in range(3):
            self.assertIn(f"NEW{i}", polled)  # récents sondés même avec un cap à 2
        self.assertIn("OLD0", polled)         # proche du seuil sondé aussi
        self.assertLessEqual(len(polled), 2 + 4)

    def test_priorite_plafonnee_quand_tout_est_recent(self):
        # au début de la collecte, tous les coins sont "récents" : le set prioritaire doit être
        # plafonné (sinon le cycle ralentit -> faux trous)
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        now = 100000.0
        for i in range(10):
            # récents mais hors fenêtre "young always" (900 s) : le cap prioritaire s'applique
            db.insert_coin(conn, f"R{i}", "C", "C", "cr", now - 1000 - i)
        col.CURVE_COINS_PER_CYCLE = 2
        col.CURVE_PRIORITY_CAP = 3
        asyncio.run(col.poll_active(now))
        polled = set()
        for c in col.rpc.calls:
            polled.update(c)
        self.assertLessEqual(len(polled), 3 + 2)  # cap priorité + round-robin
        # les plus récents d'abord
        self.assertIn("R0", polled)

    def test_tres_jeunes_coins_toujours_sondes_meme_hors_round_robin(self):
        # anti-latence : un coin < 15 min est relu à CHAQUE cycle, même si le round-robin
        # (CURVE_COINS_PER_CYCLE) ne l'atteint pas -> détection de seuil en temps réel
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        now = 100000.0
        for i in range(6):
            db.insert_coin(conn, f"OLD{i}", "C", "C", "cr", now - 10000)  # vieux -> round-robin
        db.insert_coin(conn, "YOUNG", "C", "C", "cr", now - 30)          # très jeune
        col.CURVE_COINS_PER_CYCLE = 2
        asyncio.run(col.poll_active(now))
        polled = set()
        for c in col.rpc.calls:
            polled.update(c)
        self.assertIn("YOUNG", polled)  # jeune sondé même avec un round-robin de 2

    def test_erreur_rpc_ne_provoque_pas_de_fausse_migration(self):
        # régression : un 429 ne doit PAS être lu comme "courbe disparue = migré"
        class RpcDown:
            def get_bonding_curves(self, mints):
                raise RuntimeError("429 Too Many Requests")

            def recent_signatures(self, mint, limit=100):
                return []

        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = RpcDown()
        for i in range(3):
            db.insert_coin(conn, f"E{i}", "C", "C", "cr", float(i))
        for k in range(5):
            asyncio.run(col.poll_active(100.0 + 5 * k))
        n = conn.execute("SELECT COUNT(*) FROM coins WHERE status='migrated'").fetchone()[0]
        self.assertEqual(n, 0)
        self.assertFalse(any(e.get("type") == "migration_detected_no_curve" for e in journal.events))

    def test_poll_trades_ne_sonde_que_les_coins_chauds(self):
        # régression 429 : les vieux coins morts (>2 h sans snapshot récent) ne doivent plus
        # recevoir d'appels getSignatures/getTransaction, qui étaient tous rejetés en 429
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        now = 1_000_000.0
        # vieux coin mort : créé il y a > 2 h ET dernier snapshot il y a > 6 h -> PAS chaud
        db.insert_coin(conn, "OLD_DEAD", "C", "C", "cr", now - 10000)
        db.insert_snapshot(conn, mint="OLD_DEAD", ts=now - 30000, trigger="mcap_12000",
                           mcap_usd=12500.0, price_usd=0.00001, holders=50,
                           top10_weight=0.2, creator_share=0.03)
        # vieux coin mais snapshot récent (< 6 h) -> chaud
        db.insert_coin(conn, "OLD_HOT", "C", "C", "cr", now - 10000)
        db.insert_snapshot(conn, mint="OLD_HOT", ts=now - 60, trigger="mcap_12000",
                           mcap_usd=12500.0, price_usd=0.00001, holders=50,
                           top10_weight=0.2, creator_share=0.03)
        # coin créé il y a < 2 h -> chaud même sans snapshot
        db.insert_coin(conn, "NEW", "C", "C", "cr", now - 60)
        # coin récent mais déjà migré -> jamais sondé
        db.insert_coin(conn, "MIG", "C", "C", "cr", now - 60)
        db.mark_migrated(conn, "MIG", now - 10)
        col._last_mcap["OLD_HOT"] = 9000.0
        col._last_mcap["NEW"] = 9000.0
        col._poll_trades(now)
        self.assertNotIn("OLD_DEAD", col.rpc.sig_mints)
        self.assertIn("OLD_HOT", col.rpc.sig_mints)
        self.assertIn("NEW", col.rpc.sig_mints)
        self.assertNotIn("MIG", col.rpc.sig_mints)
        self.assertEqual(sorted(col.rpc.sig_mints), ["NEW", "OLD_HOT"])

    def test_poll_trades_closest_to_12k_first(self):
        # avec un seul coin sondé par sweep, c'est celui le PLUS PROCHE du seuil de décision
        # (12k$) qui doit passer en premier -> fenêtre 6k->12k$ couverte dans le cycle courant
        import time
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        now = time.time()
        db.insert_coin(conn, "OLD", "C", "C", "cr", now - 10000)
        db.insert_snapshot(conn, mint="OLD", ts=now - 60, trigger="mcap_12000",
                           mcap_usd=12500.0, price_usd=0.00001, holders=50,
                           top10_weight=0.2, creator_share=0.03)  # chaud via snapshot, mcap 12.5k
        db.insert_coin(conn, "NEW", "C", "C", "cr", now - 60)
        col._last_mcap["OLD"] = 9000.0
        col._last_mcap["NEW"] = 9000.0
        col.TRADE_COINS_PER_CYCLE = 1
        col._poll_trades(now)
        self.assertEqual(col.rpc.sig_mints, ["OLD"])  # 12.5k > 9k -> OLD d'abord
        # si le coin récent est plus proche du seuil, c'est lui qui passe
        col2, conn2, _ = make_collector(FakeDex({}))
        col2.rpc = FakeRpcPoll(curves={})
        db.insert_coin(conn2, "OLD2", "C", "C", "cr", now - 10000)
        db.insert_snapshot(conn2, mint="OLD2", ts=now - 60, trigger="mcap_12000",
                           mcap_usd=7000.0, price_usd=0.00001, holders=50,
                           top10_weight=0.2, creator_share=0.03)
        db.insert_coin(conn2, "NEW2", "C", "C", "cr", now - 60)
        col2._last_mcap["OLD2"] = 7000.0
        col2._last_mcap["NEW2"] = 11500.0
        col2.TRADE_COINS_PER_CYCLE = 1
        col2._poll_trades(now)
        self.assertEqual(col2.rpc.sig_mints, ["NEW2"])

    def test_poll_trades_walks_back_history_with_until_cursor(self):
        # régression perte de trades de lancement : même sondé tard, on remonte l'historique (until)
        import time
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        now = time.time()
        db.insert_coin(conn, "HOT", "C", "C", "cr", now - 60)
        col.rpc.sig_pages = {"HOT": {
            "__recent__": ["s4", "s3"],
            "s3": ["s2", "s1"],
            "s1": ["s0"],
        }}
        col.TRADE_SIG_LIMIT = 2
        col._last_mcap["HOT"] = 9000.0
        col._poll_trades(now)          # sweep 1 : page récente, curseur posé sur s3
        col._poll_trades(now + 120)    # sweep 2 : remonte jusqu'à s3 -> s2, s1
        col._poll_trades(now + 240)    # sweep 3 : remonte jusqu'à s1 -> s0, page partielle -> done
        col._poll_trades(now + 360)    # sweep 4 : historique épuisé -> plus d'appel until
        self.assertIn("s3", col.rpc.sig_until)
        self.assertIn("s1", col.rpc.sig_until)
        self.assertEqual(col.rpc.sig_until.count(None), 4)  # 4 pages récentes, 2 pages until
        self.assertEqual(db.get_meta(conn, "tsig_HOT"), "s0")
        self.assertEqual(db.get_meta(conn, "tsigdone_HOT"), "1")
        self.assertEqual(sorted(set(col.rpc.tx_calls)), ["s0", "s1", "s2", "s3", "s4"])
        summary = [e for e in journal.events if e.get("type") == "trade_poll_summary"]
        self.assertEqual(summary[-2]["walked"], 1)  # sweep 3 remonte jusqu'à s0 (page partielle -> done)
        self.assertEqual(summary[-1]["walked"], 0)  # sweep 4 : historique épuisé, plus rien à remonter

    def test_decision_triggers_immediate_backfill(self):
        # au franchissement de 12k$, le coin est backfillé IMMÉDIATEMENT (pas au cycle 120 s) :
        # les trades 6k->12k$ doivent être présents DANS le snapshot de décision
        import time
        from memebot import txparse
        from tests.test_txparse import make_tx, pump_ix
        col, conn, journal = make_collector(FakeDex({}))
        mint = "DEC1"
        db.insert_coin(conn, mint, "D", "D", "creatorD", 1000.0, curve_type="standard")
        col.rpc = FakeRpcPoll(curves={})
        now = time.time()
        col.rpc.sig_pages = {mint: {"__recent__": ["sigA", "sigB"]}}
        tx_a = make_tx([pump_ix(txparse.BUY_DISCRIMINATOR, 1_000_000_000, 500_000_000)])
        tx_b = make_tx([pump_ix(txparse.BUY_DISCRIMINATOR, 2_000_000_000, 900_000_000)])
        tx_a["blockTime"] = now - 30
        tx_b["blockTime"] = now - 10
        col.rpc.txs = {"sigA": tx_a, "sigB": tx_b}
        col.dexscreener = FakeDex({mint: 13000.0})
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, now, raw, dex_fallback=True)  # mcap 13k$ via DexScreener -> décision
        n = conn.execute("SELECT COUNT(*) FROM trades WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(n, 2)  # backfill immédiat fait à la décision
        self.assertIn(mint, col.rpc.sig_mints)
        # et le snapshot de décision a calculé les holders depuis ces trades
        row = conn.execute(
            "SELECT holders FROM snapshots WHERE mint=? AND trigger='mcap_12000'", (mint,)
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertGreaterEqual(row[0], 1)


class TestRestartGap(unittest.TestCase):
    def test_gap_du_redemarrage_enregistre_au_premier_cycle(self):
        # régression : un arrêt du process (crash/restart) n'était jamais enregistré dans gaps
        import sqlite3
        from types import SimpleNamespace
        from memebot.collector import Collector
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        db.init_db(conn)
        db.insert_coin(conn, "T1", "C", "C", "cr", 900.0)
        db.insert_snapshot(conn, mint="T1", ts=1000.0, trigger="mcap_12000", mcap_usd=13000.0,
                           price_usd=1e-6, holders=10, top10_weight=0.2, creator_share=0.05)
        s = SimpleNamespace(paper_only=True, gap_threshold_s=60.0,
                            mcap_thresholds_usd=(12000.0,), snapshot_offsets_s=(30.0,),
                            stop_file="/tmp/memebot-test-stop-inexistant",
                            telegram_bot_token="", request_timeout_s=5.0,
                            allow_unvalidated_alerts=False, post_migration_offsets_s=())
        col = Collector(s, conn, FakeJournal(), None, FakeRpcPoll(curves={}), FakeDex({}), FakeGecko())
        self.assertEqual(col.gap_detector._last_ts, 1000.0)  # amorcé depuis la base
        asyncio.run(col.poll_active(1000.0 + 3600.0))  # reprise 1 h après l'arrêt
        rows = conn.execute("SELECT mint, kind, start_ts, end_ts FROM gaps").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "T1")
        self.assertEqual(rows[0][1], "restart_gap")
        self.assertEqual((rows[0][2], rows[0][3]), (1000.0, 4600.0))

    def test_reprise_rapide_aucun_trou(self):
        import sqlite3
        from types import SimpleNamespace
        from memebot.collector import Collector
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        db.init_db(conn)
        db.insert_coin(conn, "T1", "C", "C", "cr", 900.0)
        db.insert_snapshot(conn, mint="T1", ts=1000.0, trigger="mcap_12000", mcap_usd=13000.0,
                           price_usd=1e-6, holders=10, top10_weight=0.2, creator_share=0.05)
        s = SimpleNamespace(paper_only=True, gap_threshold_s=60.0,
                            mcap_thresholds_usd=(12000.0,), snapshot_offsets_s=(30.0,),
                            stop_file="/tmp/memebot-test-stop-inexistant",
                            telegram_bot_token="", request_timeout_s=5.0,
                            allow_unvalidated_alerts=False, post_migration_offsets_s=())
        col = Collector(s, conn, FakeJournal(), None, FakeRpcPoll(curves={}), FakeDex({}), FakeGecko())
        asyncio.run(col.poll_active(1030.0))  # reprise sous le seuil : pas de trou
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM gaps").fetchone()[0], 0)


class TestWsHealthAlert(unittest.TestCase):
    def test_alert_once_then_recovery(self):
        col, conn, journal = make_collector(FakeDex({}))
        sent = []
        col._notify_owner = sent.append  # remplace l'envoi Telegram
        col._ws_last_seen = {"tokens": 1000.0, "trades": 1000.0}
        col._check_ws_health(1000.0 + 120)  # 120 s de silence > seuil 60
        self.assertEqual(len(sent), 2)  # un message par flux
        self.assertTrue(any("tokens" in m for m in sent))
        col._check_ws_health(1000.0 + 130)  # toujours coupé : pas de doublon
        self.assertEqual(len(sent), 2)
        self.assertEqual(len([e for e in journal.events if e["type"] == "ws_down_alert"]), 2)
        col._ws_last_seen = {"tokens": 1130.0, "trades": 1000.0}  # tokens revenu
        col._check_ws_health(1130.0)
        self.assertEqual(len(sent), 3)  # message de rétablissement
        self.assertIn("de nouveau actif", sent[-1])
        self.assertTrue(any(e["type"] == "ws_recovered" for e in journal.events))

    def test_no_alert_when_no_event_yet_but_process_young(self):
        # après un /maj, le 1er événement WS peut mettre >60 s à arriver : pas de fausse alerte
        col, conn, journal = make_collector(FakeDex({}))
        sent = []
        col._notify_owner = sent.append
        col._ws_last_seen = {"tokens": None, "trades": None}
        col._started_at = 1000.0
        col._check_ws_health(1000.0 + 100)  # process jeune (< 2x60 s) : on attend
        self.assertEqual(sent, [])
        col._check_ws_health(1000.0 + 200)  # process vieux, toujours rien reçu : alerte
        self.assertEqual(len(sent), 2)
        self.assertIn("jamais reçu", sent[0])

    def test_api_health_alert_et_recovery(self):
        col, conn, journal = make_collector(FakeDex({}))
        sent = []
        col._notify_owner = sent.append
        col._started_at = 1000.0
        col._api_last_ok_ts = 1000.0
        col._check_api_health(1000.0 + 30)  # OK, sous le seuil (180 s par défaut)
        self.assertEqual(sent, [])
        col._check_api_health(1000.0 + 200)  # panne > 180 s -> alerte
        self.assertEqual(len(sent), 1)
        self.assertIn("API pump.fun", sent[0])
        col._check_api_health(1000.0 + 210)  # toujours down : pas de doublon
        self.assertEqual(len(sent), 1)
        col._api_last_ok_ts = 1210.0  # l'API répond à nouveau
        col._check_api_health(1210.0 + 5)  # recovery
        self.assertEqual(len(sent), 2)
        self.assertIn("de nouveau disponible", sent[1])
        self.assertTrue(any(e["type"] == "api_down_alert" for e in journal.events))
        self.assertTrue(any(e["type"] == "api_recovered" for e in journal.events))

    def test_trades_specific_threshold(self):
        # WS_ALERT_DOWN_TRADES_S=240 : le flux trades tolère 240 s de silence avant alerte
        col, conn, journal = make_collector(FakeDex({}))
        col.s.ws_alert_down_trades_s = 600.0  # ws_alert_down_s=60 dans le namespace de test
        sent = []
        col._notify_owner = sent.append
        col._ws_last_seen = {"tokens": 1000.0, "trades": 1000.0}
        col._check_ws_health(1000.0 + 200)  # tokens alerte (200>60), trades non (200<600)
        self.assertEqual(len(sent), 1)
        self.assertIn("tokens", sent[0])
        col._check_ws_health(1000.0 + 650)  # trades aussi
        self.assertEqual(len(sent), 2)
        self.assertIn("trades", sent[1])

    def test_no_alert_when_healthy(self):
        col, conn, journal = make_collector(FakeDex({}))
        sent = []
        col._notify_owner = sent.append
        col._ws_last_seen = {"tokens": 1000.0, "trades": 1000.0}
        col._check_ws_health(1000.0 + 30)  # sous le seuil
        self.assertEqual(sent, [])


class TestMaybeAlertInfo(unittest.TestCase):
    def test_fees_dust_transmitted_to_alert_info(self):
        # la fiche d'alerte doit contenir fees_paid_sol + dust_wallet_pct du dernier snapshot
        from memebot import collector as collector_mod
        col, conn, journal = make_collector(FakeDex({}))
        now = 1_000_000.0
        db.insert_coin(conn, "MINT_A", "Coin", "COIN", "cr", now - 60)
        db.insert_snapshot(conn, mint="MINT_A", ts=now - 30, trigger="mcap_12000",
                           mcap_usd=12100.0, price_usd=0.00001, holders=120,
                           top10_weight=0.2, creator_share=0.03,
                           fees_paid_sol=12.5, dust_wallet_pct=0.32)
        captured = {}
        orig = collector_mod.alerter.maybe_alert
        def fake_maybe_alert(c, s, mint, info, send):
            captured["info"] = info
            return "sent"
        collector_mod.alerter.maybe_alert = fake_maybe_alert
        try:
            col._maybe_alert("MINT_A", now, 12100.0, [SimpleNamespace(label="mcap_12000")])
        finally:
            collector_mod.alerter.maybe_alert = orig
        info = captured["info"]
        self.assertEqual(info["fees_paid_sol"], 12.5)
        self.assertAlmostEqual(info["dust_wallet_pct"], 32.0)  # fraction -> %

    def test_fees_dust_none_when_snapshot_has_none(self):
        from memebot import collector as collector_mod
        col, conn, journal = make_collector(FakeDex({}))
        now = 1_000_000.0
        db.insert_coin(conn, "MINT_B", "Coin", "COIN", "cr", now - 60)
        db.insert_snapshot(conn, mint="MINT_B", ts=now - 30, trigger="mcap_12000",
                           mcap_usd=12100.0, price_usd=0.00001, holders=None,
                           top10_weight=None, creator_share=None)
        captured = {}
        orig = collector_mod.alerter.maybe_alert
        collector_mod.alerter.maybe_alert = lambda c, s, mint, info, send: captured.setdefault("info", info) or "sent"
        try:
            col._maybe_alert("MINT_B", now, 12100.0, [SimpleNamespace(label="mcap_12000")])
        finally:
            collector_mod.alerter.maybe_alert = orig
        self.assertIsNone(captured["info"]["fees_paid_sol"])
        self.assertIsNone(captured["info"]["dust_wallet_pct"])


if __name__ == "__main__":
    unittest.main()


class TestReputationAtDecision(unittest.TestCase):
    """Rug-check live câblé sur la réputation inter-coins point-in-time (reputation.py) :
    un coin est flaggé rug si son créateur a déjà un coin connu-rug AVANT la décision
    (creator_rug_history), ou si >= 2 de ses premiers acheteurs ont déjà acheté un
    coin connu-rug AVANT la décision (seen_before_count)."""
    MINT = "RepX111111111111111111111111111111111111111"
    CREATOR = "creatorRep"

    def _prior_rug(self, conn, mint, creator, t_dec=1000.0):
        db.insert_coin(conn, mint, "P", "P", creator, t_dec - 100, curve_type="standard")
        db.insert_snapshot(conn, mint=mint, ts=t_dec, trigger="mcap_12000", mcap_usd=12000.0,
                           price_usd=1.0, holders=None, top10_weight=None, creator_share=None)
        # dd 80 % dans les 15 min -> rug_true=1 (vérité terrain indépendante des features)
        db.insert_snapshot(conn, mint=mint, ts=t_dec + 100, trigger="mcap_15000", mcap_usd=13000.0,
                           price_usd=0.2, holders=None, top10_weight=None, creator_share=None)

    def _decide(self, col, conn, mint, ts=2000.0):
        col.dexscreener = FakeDex({mint: 13000.0})
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, ts, raw, dex_fallback=True)

    def _rep_cols(self, conn, mint):
        return conn.execute(
            "SELECT seen_before_count, creator_rug_history FROM snapshots "
            "WHERE mint=? AND trigger='mcap_12000'", (mint,)
        ).fetchone()

    def test_creator_rug_history_flag_rug_et_stocke(self):
        col, conn, journal = make_collector(FakeDex({}))
        self._prior_rug(conn, "PriorRug1", self.CREATOR, t_dec=1000.0)  # connu à t0 >= 1900
        db.insert_coin(conn, self.MINT, "X", "X", self.CREATOR, 1500.0, curve_type="standard")
        self._decide(col, conn, self.MINT, ts=2000.0)
        row = self._rep_cols(conn, self.MINT)
        self.assertIsNotNone(row)
        self.assertEqual(row[1], 1)  # creator_rug_history = 1
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (self.MINT,)).fetchone()[0]
        self.assertEqual(status, "rug")
        self.assertIn("creator_rug_hist", db.get_meta(conn, f"rug_reasons_{self.MINT}"))

    def test_seen_before_flag_rug(self):
        col, conn, journal = make_collector(FakeDex({}))
        self._prior_rug(conn, "PriorRugA", "otherCreatorA", t_dec=1000.0)
        self._prior_rug(conn, "PriorRugB", "otherCreatorB", t_dec=1000.0)
        db.insert_trade(conn, signature="pa", mint="PriorRugA", ts=950.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader="insider1")
        db.insert_trade(conn, signature="pb", mint="PriorRugB", ts=950.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader="insider2")
        db.insert_coin(conn, self.MINT, "X", "X", "freshCreator", 1500.0, curve_type="standard")
        # premiers acheteurs de X (dans les 10 min après création) déjà vus sur des rugs connus
        db.insert_trade(conn, signature="x1", mint=self.MINT, ts=1510.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader="insider1")
        db.insert_trade(conn, signature="x2", mint=self.MINT, ts=1520.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader="insider2")
        self._decide(col, conn, self.MINT, ts=2000.0)
        row = self._rep_cols(conn, self.MINT)
        self.assertEqual(row[0], 2)  # seen_before_count = 2
        self.assertEqual(row[1], 0)  # créateur inconnu de la base
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (self.MINT,)).fetchone()[0]
        self.assertEqual(status, "rug")
        self.assertIn("seen_before", db.get_meta(conn, f"rug_reasons_{self.MINT}"))

    def test_pas_de_lookahead_rug_trop_recent_pas_compte(self):
        # le coin précédent a rugué à t_dec=1500 : à t0=2000 son résultat n'est PAS
        # encore connu (1500+900 > 2000) -> creator_rug_history doit rester 0
        col, conn, journal = make_collector(FakeDex({}))
        self._prior_rug(conn, "PriorRugRecent", self.CREATOR, t_dec=1500.0)
        db.insert_coin(conn, self.MINT, "X", "X", self.CREATOR, 1500.0, curve_type="standard")
        self._decide(col, conn, self.MINT, ts=2000.0)
        row = self._rep_cols(conn, self.MINT)
        self.assertEqual(row[1], 0)  # anti-lookahead : le rug récent n'est pas compté


class TestPhase1Brief(unittest.TestCase):
    """Brief Phase 1 (coût RPC nul) : Montée depuis le tampon mcap, time_to_threshold_s,
    dev_initial_buy, discovered_late, suppression d'alerte sur données incomplètes."""
    MINT = "Phase1Mint111111111111111111111111111111111"

    def _col(self):
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        col.rpc.lamports = 2_039_280 + 8_000_000_000  # 8 SOL de fees -> enrich_ok=1
        return col, conn, journal

    def test_velocity_from_mcap_hist_et_time_to_threshold(self):
        col, conn, journal = self._col()
        db.insert_coin(conn, self.MINT, "P", "P", "cr", 1000.0, curve_type="standard")
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.dexscreener = FakeDex({self.MINT: 11000.0})
        col.process_coin(self.MINT, 1900.0, raw, dex_fallback=True)   # tampon mcap, sous 12k
        col.dexscreener = FakeDex({self.MINT: 13000.0})
        col.process_coin(self.MINT, 1960.0, raw, dex_fallback=True)   # franchit 12k$ à t=1960
        row = conn.execute(
            "SELECT velocity_usd_min, time_to_threshold_s FROM snapshots "
            "WHERE mint=? AND trigger='mcap_12000'", (self.MINT,)
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertAlmostEqual(row[0], 2000.0, delta=1.0)   # (13000-11000) / 1 min
        self.assertAlmostEqual(row[1], 960.0)               # ts - created_at

    def test_dev_initial_buy_et_discovered_late(self):
        col, conn, journal = self._col()
        # unités vérifiées 07/12 : initialBuy = tokens UI, solAmount = SOL dépensés
        col.handle_new_token({"mint": "WS1", "name": "A", "symbol": "A", "traderPublicKey": "cr",
                               "timestamp": 1000.0, "pool": "pump", "initialBuy": 265758513.89,
                               "solAmount": 9.876543208})
        row = conn.execute(
            "SELECT source, discovered_late, dev_initial_buy_sol, dev_initial_buy_tokens "
            "FROM coins WHERE mint='WS1'").fetchone()
        self.assertEqual(row[0], "ws_new_token")
        self.assertEqual(row[1], 0)
        self.assertAlmostEqual(row[2], 9.876543208)     # SOL
        self.assertAlmostEqual(row[3], 265758513.89)     # tokens UI
        # boosts DexScreener -> découvert tard
        col.handle_new_token({"mint": "B1", "timestamp": time.time(), "pool": "pump",
                               "source": "dexscreener_boosts"})
        self.assertEqual(conn.execute("SELECT discovered_late FROM coins WHERE mint='B1'").fetchone()[0], 1)
        # backfill HTTP : coin vieux de > 60 s -> late ; récent -> non
        col.handle_new_token({"mint": "H1", "timestamp": time.time() - 600, "pool": "pump",
                               "source": "http_backfill"})
        col.handle_new_token({"mint": "H2", "timestamp": time.time() - 10, "pool": "pump",
                               "source": "http_backfill"})
        self.assertEqual(conn.execute("SELECT discovered_late FROM coins WHERE mint='H1'").fetchone()[0], 1)
        self.assertEqual(conn.execute("SELECT discovered_late FROM coins WHERE mint='H2'").fetchone()[0], 0)

    def test_discovered_late_pas_de_rug_check_ni_alerte(self):
        col, conn, journal = self._col()
        now = time.time()
        col.handle_new_token({"mint": self.MINT, "name": "L", "symbol": "L", "traderPublicKey": "crX",
                               "timestamp": now - 3600, "pool": "pump", "source": "http_backfill"})
        # créateur détient tout -> aurait été rug, mais découvert tard -> pas de rug-check
        db.insert_trade(conn, signature="s1", mint=self.MINT, ts=now - 3599, side="buy",
                        sol_amount=1.0, token_amount=1000.0, trader="crX", is_creator=1)
        col.dexscreener = FakeDex({self.MINT: 13000.0})
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(self.MINT, now, raw, dex_fallback=True)
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (self.MINT,)).fetchone()[0]
        self.assertEqual(status, "active")
        self.assertFalse(any(e.get("type") == "rug_flagged" for e in journal.events))
        self.assertTrue(any(e.get("type") == "alert_suppressed_incomplete"
                            and e.get("reason") == "discovered_late" for e in journal.events))

    def test_enrich_ok_0_supprime_alerte_banger(self):
        col, conn, journal = self._col()
        def boom(mint):
            raise ValueError("RPC down")
        col.rpc.get_mint_authorities = boom
        db.insert_coin(conn, self.MINT, "E", "E", "cr", 1000.0, curve_type="standard")
        col.dexscreener = FakeDex({self.MINT: 13000.0})
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(self.MINT, 2000.0, raw, dex_fallback=True)
        row = conn.execute(
            "SELECT enrich_ok FROM snapshots WHERE mint=? AND trigger='mcap_12000'", (self.MINT,)
        ).fetchone()
        self.assertEqual(row[0], 0)
        self.assertTrue(any(e.get("type") == "alert_suppressed_incomplete"
                            and e.get("reason") == "enrich_ok=0" for e in journal.events))
        self.assertFalse(any(e.get("type") == "alert_sent" for e in journal.events))


class TestDasHoldersChain(unittest.TestCase):
    """Phase 2.1 : holders_chain (nb de holders on-chain) lu via DAS getProgramAccounts à la
    décision (Helius free, ~11 crédits), stocké dans le snapshot ; repli getTokenLargestAccounts."""
    MINT = "So11111111111111111111111111111111111111112"
    CREATOR = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"

    def _col(self, rtr=800_000_000_000_000):
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        col.rpc.lamports = 2_039_280 + 8_000_000_000
        col.rpc.curves[self.MINT] = make_account(1_073_000_000_000_000, 30_000_000_000, rtr, 0,
                                                  bonding.STANDARD_SUPPLY_RAW)
        db.insert_coin(conn, self.MINT, "C", "C", self.CREATOR, 1000.0, curve_type="standard")
        col.dexscreener = FakeDex({self.MINT: 13000.0})
        return col, conn, journal

    def _decide(self, col):
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(self.MINT, 2000.0, raw, dex_fallback=True)

    def test_holders_chain_via_das_stocke(self):
        col, conn, journal = self._col()
        curve_pda = col.rpc.bonding_curve_address(self.MINT)
        curve_ata = bonding.token_account_address(curve_pda, self.MINT, bonding.TOKEN_2022_PROGRAM_ID)
        # supply vendue = 1e15 - 8e14 = 2e14 ; 3 holders + la curve (exclue)
        col.rpc.token_accounts = {self.MINT: [
            {"owner": curve_ata, "amount_raw": 800_000_000_000_000},
            {"owner": self.CREATOR, "amount_raw": 100_000_000_000_000},
            {"owner": "w1", "amount_raw": 60_000_000_000_000},
            {"owner": "w2", "amount_raw": 40_000_000_000_000},
        ]}
        self._decide(col)
        row = conn.execute(
            "SELECT holders_chain, top10_weight_chain, creator_share_chain FROM snapshots "
            "WHERE mint=? AND trigger='mcap_12000'", (self.MINT,)
        ).fetchone()
        self.assertEqual(row[0], 3)                        # curve exclue
        self.assertAlmostEqual(row[1], 1.0, places=9)      # (100+60+40)/200
        self.assertAlmostEqual(row[2], 0.5, places=9)      # 100/200

    def test_repli_largest_accounts_si_das_indisponible(self):
        col, conn, journal = self._col()
        def boom(mint, **kw):
            raise RuntimeError("DAS 402")
        col.rpc.get_token_accounts_by_mint = boom
        rtr = 800_000_000_000_000
        curve_pda = col.rpc.bonding_curve_address(self.MINT)
        curve_ata = bonding.token_account_address(curve_pda, self.MINT, bonding.TOKEN_2022_PROGRAM_ID)
        col.rpc.largest_accounts = {self.MINT: [
            {"address": curve_ata, "amount_raw": rtr},
            {"address": "w0", "amount_raw": 150_000_000_000_000},
            {"address": "w1", "amount_raw": 50_000_000_000_000},
        ]}
        self._decide(col)
        row = conn.execute(
            "SELECT holders_chain, top10_weight_chain FROM snapshots "
            "WHERE mint=? AND trigger='mcap_12000'", (self.MINT,)
        ).fetchone()
        self.assertIsNone(row[0])                          # pas de DAS -> NULL, pas 0
        self.assertAlmostEqual(row[1], 1.0, places=9)      # repli getTokenLargestAccounts OK

    def test_dust_depuis_owners_das(self):
        # Phase 2.2 : dust_wallet_pct calculé sur les owners on-chain (DAS), pas les trades
        col, conn, journal = self._col()
        curve_pda = col.rpc.bonding_curve_address(self.MINT)
        curve_ata = bonding.token_account_address(curve_pda, self.MINT, bonding.TOKEN_2022_PROGRAM_ID)
        col.rpc.token_accounts = {self.MINT: [
            {"owner": curve_ata, "amount_raw": 800_000_000_000_000},
            {"owner": self.CREATOR, "amount_raw": 100_000_000_000_000},
            {"owner": "w1", "amount_raw": 60_000_000_000_000},
            {"owner": "w2", "amount_raw": 40_000_000_000_000},
        ]}
        # seul w1 est "dust" (0.05 SOL dans [0.005, 0.1]) ; la curve est exclue de la liste
        col.rpc.wallet_balances = {self.CREATOR: 500_000_000, "w1": 50_000_000, "w2": 500_000_000}
        self._decide(col)
        row = conn.execute(
            "SELECT dust_wallet_pct FROM snapshots WHERE mint=? AND trigger='mcap_12000'", (self.MINT,)
        ).fetchone()
        self.assertAlmostEqual(row[0], 1 / 3, places=9)

    def test_dev_sold_pct_depuis_das_et_initial_buy(self):
        # Phase 2.3 : dev_sold_pct = 1 - solde créateur actuel / achat initial.
        # initialBuy = tokens UI (265758513.89 -> raw = *1e6) ; solde DAS en raw.
        col, conn, journal = self._col()
        # achat initial du dev : 100M UI = 1e14 raw ; il lui reste 25M UI = 2.5e13 raw -> vendu 75 %
        conn.execute("UPDATE coins SET dev_initial_buy_tokens=? WHERE mint=?", (100_000_000.0, self.MINT))
        curve_pda = col.rpc.bonding_curve_address(self.MINT)
        curve_ata = bonding.token_account_address(curve_pda, self.MINT, bonding.TOKEN_2022_PROGRAM_ID)
        col.rpc.token_accounts = {self.MINT: [
            {"owner": curve_ata, "amount_raw": 800_000_000_000_000},
            {"owner": self.CREATOR, "amount_raw": 25_000_000_000_000},
            {"owner": "w1", "amount_raw": 175_000_000_000_000},
        ]}
        self._decide(col)
        row = conn.execute(
            "SELECT dev_sold_pct FROM snapshots WHERE mint=? AND trigger='mcap_12000'", (self.MINT,)
        ).fetchone()
        self.assertAlmostEqual(row[0], 0.75, places=9)

    def test_dev_initial_buy_mapping_unites(self):
        # unités vérifiées 07/12 : initialBuy = tokens UI, solAmount = SOL
        col, conn, journal = self._col()
        col.handle_new_token({"mint": "WS2", "traderPublicKey": "cr", "timestamp": 1000.0,
                               "pool": "pump", "initialBuy": 265758513.89, "solAmount": 9.876543208})
        row = conn.execute(
            "SELECT dev_initial_buy_sol, dev_initial_buy_tokens FROM coins WHERE mint='WS2'"
        ).fetchone()
        self.assertAlmostEqual(row[0], 9.876543208)        # SOL
        self.assertAlmostEqual(row[1], 265758513.89)        # tokens UI


class TestMigratedGroundTruth(unittest.TestCase):
    """Coin migré avec décision récente : resondé avec fallback DexScreener -> le tracker
    (snapshot mcap) est mis à jour, donc la ground truth dd_15m voit le dump post-migration."""

    def test_process_coin_migre_met_a_jour_tracker_via_dex(self):
        mint = "MIG1"
        dex = FakeDex({mint: 4000.0})  # mcap post-migration effondrée (était 20k)
        col, conn, journal = make_collector(dex)
        db.insert_coin(conn, mint, "M", "M", "creator1", 900.0)
        db.set_status(conn, mint, "migrated")
        db.insert_snapshot(conn, mint=mint, ts=1000.0, trigger="mcap_12000",
                           mcap_usd=20000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        col.process_coin(mint, 1100.0, None, dex_fallback=True)  # courbe partie, fallback dex
        snap = conn.execute(
            "SELECT mcap_usd FROM snapshots WHERE mint=? AND ts=1100.0", (mint,)).fetchone()
        assert snap is not None and snap[0] == 4000.0

    def test_poll_active_inclut_migres_recents(self):
        mint = "MIG2"
        col, conn, journal = make_collector(FakeDex({}))
        db.insert_coin(conn, mint, "M", "M", "creator1", 900.0)
        db.set_status(conn, mint, "migrated")
        db.insert_snapshot(conn, mint=mint, ts=1_800_000_000.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        import asyncio
        asyncio.run(col.poll_active(1_800_000_100.0))  # décision il y a 100 s < 30 min -> resondé
        # le mint doit être dans la liste trackée (sinon plus de snapshots post-décision)
        assert mint in (col._tracked_mints or set())
