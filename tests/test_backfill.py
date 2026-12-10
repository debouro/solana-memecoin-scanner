"""Backfill HTTP des nouveaux coins (API frontend pump.fun) : rattrape une panne du WS PumpPortal."""

import asyncio
import pathlib
import sqlite3
import tempfile
import time
import unittest
from types import SimpleNamespace

from memebot import db
from memebot.collector import Collector
from memebot.sources.pumpfun_api import coin_to_event


class FakeJournal:
    def __init__(self):
        self.events = []

    def append(self, e):
        self.events.append(e)


class FakeApi:
    """pages : {offset: [coin, ...]} ; lève si fail=True."""

    def __init__(self, pages=None, fail=False):
        self.pages = pages or {}
        self.fail = fail
        self.calls = []

    def latest_coins(self, limit=100, offset=0):
        self.calls.append((limit, offset))
        if self.fail:
            raise RuntimeError("HTTP 503 depuis frontend-api.pump.fun")
        return self.pages.get(offset, [])


def make_settings(**over):
    s = SimpleNamespace(
        paper_only=True, gap_threshold_s=60.0, mcap_thresholds_usd=(12000.0,),
        snapshot_offsets_s=(30.0,), stop_file="/tmp/memebot-test-stop-inexistant",
        telegram_bot_token="", request_timeout_s=5.0, allow_unvalidated_alerts=False,
        post_migration_offsets_s=(),
        new_token_backfill_enabled=True, new_token_backfill_interval_s=0.05,
        new_token_backfill_window_s=3600.0, new_token_backfill_limit=100,
        new_token_backfill_max_pages=5,
    )
    for k, v in over.items():
        setattr(s, k, v)
    return s


def make_collector(api, **over):
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    db.init_db(conn)
    journal = FakeJournal()
    col = Collector(make_settings(**over), conn, journal, None, None, None, None, pumpfun_api=api)
    return col, conn, journal


def coin(mint, created_s, **extra):
    c = {"mint": mint, "name": mint, "symbol": mint, "creator": "CR",
         "created_timestamp": int(created_s * 1000), "uri": "https://ipfs.io/ipfs/x"}
    c.update(extra)
    return c


class TestCoinToEvent(unittest.TestCase):
    def test_millisecondes_vers_secondes_et_mapping(self):
        ev = coin_to_event(coin("M1", 1_700_000_000.0, is_mayhem_mode=True))
        self.assertEqual(ev["timestamp"], 1_700_000_000.0)
        self.assertEqual(ev["traderPublicKey"], "CR")
        self.assertEqual(ev["pool"], "pump")
        self.assertEqual(ev["uri"], "https://ipfs.io/ipfs/x")
        self.assertTrue(ev["is_mayhem_mode"])
        self.assertEqual(ev["source"], "http_backfill")

    def test_uri_fallback_image_uri(self):
        c = coin("M2", 100.0)
        del c["uri"]
        c["image_uri"] = "https://img"
        self.assertEqual(coin_to_event(c)["uri"], "https://img")


class TestBackfillNewTokens(unittest.TestCase):
    def test_insere_fenetre_dedoublonne_et_ignore_les_vieux(self):
        now = 1_796_000_000.0
        api = FakeApi(pages={0: [
            coin("NEW", now - 60),          # récent -> inséré
            coin("OLD", now - 7200),        # hors fenêtre (3600 s) -> ignoré
            coin("EXIST", now - 120),       # déjà en base -> pas de doublon
        ]})
        col, conn, journal = make_collector(api)
        db.insert_coin(conn, "EXIST", "C", "C", "cr", now - 120)
        n = col.backfill_new_tokens(now)
        self.assertEqual(n, 1)
        mints = {r[0] for r in conn.execute("SELECT mint FROM coins")}
        self.assertEqual(mints, {"EXIST", "NEW"})
        row = conn.execute("SELECT created_at, status FROM coins WHERE mint='NEW'").fetchone()
        self.assertAlmostEqual(row[0], now - 60, places=3)  # created_at fidèle à l'API
        self.assertEqual(row[1], "active")
        bf = [e for e in journal.events if e.get("type") == "backfill_new_tokens"]
        self.assertEqual(len(bf), 1)
        self.assertEqual(bf[0]["inserted"], 1)
        nt = [e for e in journal.events if e.get("type") == "new_token"]
        self.assertEqual([e["mint"] for e in nt], ["NEW"])

    def test_pagine_jusqua_la_fenetre_puis_sarrete(self):
        now = 1_796_000_000.0
        page0 = [coin(f"A{i}", now - i * 10) for i in range(100)]   # pleine, toute récente
        page1 = [coin("OLD1", now - 7200), coin("OLD2", now - 8000)]  # toute vieille -> stop
        api = FakeApi(pages={0: page0, 100: page1})
        col, conn, journal = make_collector(api)
        n = col.backfill_new_tokens(now)
        self.assertEqual(n, 100)
        self.assertEqual(api.calls, [(100, 0), (100, 100)])  # stop après la page vieille
        self.assertIsNone(conn.execute("SELECT 1 FROM coins WHERE mint='OLD1'").fetchone())

    def test_desactive_ne_fait_aucun_appel(self):
        api = FakeApi(pages={0: [coin("NEW", 1_796_000_000.0 - 60)]})
        col, conn, journal = make_collector(api, new_token_backfill_enabled=False)
        self.assertEqual(col.backfill_new_tokens(1_796_000_000.0), 0)
        self.assertEqual(api.calls, [])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM coins").fetchone()[0], 0)

    def test_sans_source_ne_fait_rien(self):
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        db.init_db(conn)
        col = Collector(make_settings(), conn, FakeJournal(), None, None, None, None)  # pas d'API
        self.assertEqual(col.backfill_new_tokens(1_796_000_000.0), 0)

    def test_erreur_api_journalisee_mais_filet_st_toujours_execute(self):
        # l'API pump.fun est down (530/404) -> l'erreur est journalisée ET le filet
        # Solana Tracker (appelé en dernier) DOIT quand même tourner
        from memebot.sources.solanatracker import SolanaTrackerClient
        col, conn, journal = make_collector(FakeApi(fail=True))
        col.st_client = SolanaTrackerClient("k")
        col._st_last = 0.0
        called = []
        def fake_latest(limit=100):
            called.append(limit)
            col.st_client.last_stats = {"items": 10, "matched": 3, "markers": ["pumpfun"]}
            return [{"mint": "STF1", "name": "A", "symbol": "A", "creator": "c", "timestamp": 1000.0,
                     "pool": "pump", "txType": "create", "source": "solanatracker_backfill"}]
        col.st_client.latest_pumpfun_events = fake_latest
        n = col.backfill_new_tokens(1_796_000_000.0)  # ne lève PLUS despite l'API down
        self.assertEqual(n, 1)
        self.assertEqual(called, [100])
        errs = [e for e in journal.events if e.get("type") == "backfill_error"]
        self.assertEqual(len(errs), 1)
        self.assertIsNotNone(conn.execute("SELECT 1 FROM coins WHERE mint='STF1'").fetchone())


class TestBackfillLoop(unittest.TestCase):
    def test_la_boucle_journalise_les_erreurs_et_sarrete_proprement(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stop = pathlib.Path(tmp.name) / "STOP"
        s = make_settings(stop_file=str(stop), new_token_backfill_interval_s=0.05)
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        db.init_db(conn)
        journal = FakeJournal()
        col = Collector(s, conn, journal, None, None, None, None, pumpfun_api=FakeApi(fail=True))

        async def run_once():
            task = asyncio.create_task(col._backfill_loop())
            await asyncio.sleep(0.15)  # laisse passer une itération
            stop.touch()
            await asyncio.wait_for(task, timeout=5)

        asyncio.run(run_once())
        self.assertTrue(any(e.get("type") == "backfill_error" for e in journal.events))

    def test_la_boucle_insere_les_coins_manques(self):
        now = time.time()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stop = pathlib.Path(tmp.name) / "STOP"
        s = make_settings(stop_file=str(stop), new_token_backfill_interval_s=0.05)
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        db.init_db(conn)
        journal = FakeJournal()
        api = FakeApi(pages={0: [coin("CATCHUP", now - 120)]})
        col = Collector(s, conn, journal, None, None, None, None, pumpfun_api=api)

        async def run_once():
            task = asyncio.create_task(col._backfill_loop())
            await asyncio.sleep(0.15)
            stop.touch()
            await asyncio.wait_for(task, timeout=5)

        asyncio.run(run_once())
        self.assertIsNotNone(conn.execute("SELECT 1 FROM coins WHERE mint='CATCHUP'").fetchone())


class FakeResp:
    def __init__(self, payload=None, status=200):
        self.payload = payload
        self.status = status

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")

    def json(self):
        return self.payload


class FakeSession:
    """behavior : {url_prefix: FakeResp ou Exception} ; enregistre les appels."""

    def __init__(self, behavior):
        self.behavior = behavior
        self.calls = []
        self.headers = {}

    def get(self, url, params=None, timeout=None):
        self.calls.append(url)
        for prefix, resp in self.behavior.items():
            if url.startswith(prefix):
                if isinstance(resp, Exception):
                    raise resp
                return resp
        raise RuntimeError(f"HTTP 530 pour {url}")


class TestApiFailover(unittest.TestCase):
    def test_failover_vers_le_second_miroir_si_530(self):
        from memebot.sources.pumpfun_api import PumpFunApiSource
        sess = FakeSession({
            "https://frontend-api.pump.fun": RuntimeError("HTTP 530"),
            "https://frontend-api-v3.pump.fun": FakeResp([{"mint": "M", "created_timestamp": 1_796_000_000_000}]),
        })
        src = PumpFunApiSource(["https://frontend-api.pump.fun", "https://frontend-api-v3.pump.fun"],
                               session=sess)
        out = src.latest_coins(limit=10, offset=0)
        self.assertEqual(out[0]["mint"], "M")
        self.assertEqual(len(sess.calls), 2)  # les deux miroirs ont été essayés

    def test_tout_down_leve_la_derniere_erreur(self):
        from memebot.sources.pumpfun_api import PumpFunApiSource
        sess = FakeSession({})  # tout -> 530
        src = PumpFunApiSource(["https://a.example", "https://b.example"], session=sess)
        with self.assertRaises(RuntimeError):
            src.latest_coins()
        self.assertEqual(len(sess.calls), 2)

    def test_round_robin_repartit_la_charge(self):
        from memebot.sources.pumpfun_api import PumpFunApiSource
        ok = FakeResp([])
        sess = FakeSession({"https://a.example": ok, "https://b.example": ok})
        src = PumpFunApiSource(["https://a.example", "https://b.example"], session=sess)
        src.latest_coins()
        src.latest_coins()
        self.assertEqual(sess.calls, ["https://a.example/coins", "https://b.example/coins"])


class FakeDexBoosts:
    def __init__(self, items):
        self.items = items
        self.calls = 0

    def latest_boosted_mints(self, limit=25):
        self.calls += 1
        return self.items[:limit]


class TestBoostsFallback(unittest.TestCase):
    def test_boosts_inserent_les_mints_inconnus_avec_source_dediee(self):
        now = 1_796_000_000.0
        api = FakeApi(pages={})  # API pump.fun down -> latest_coins lève... non : pages vide -> break
        dex = FakeDexBoosts([{"mint": "B1", "name": "Boost", "symbol": "BST"},
                             {"mint": "EXIST", "name": "X", "symbol": "X"}])
        col, conn, journal = make_collector(api)
        col.dexscreener = dex
        db.insert_coin(conn, "EXIST", "C", "C", "cr", now - 10)
        n = col.backfill_new_tokens(now)
        self.assertEqual(n, 1)
        row = conn.execute("SELECT created_at FROM coins WHERE mint='B1'").fetchone()
        self.assertAlmostEqual(row[0], now, places=3)  # created_at = 1ère observation
        nt = [e for e in journal.events if e.get("type") == "new_token"]
        self.assertEqual(nt[0]["event"]["source"], "dexscreener_boosts")
        # 2e passage : plus de doublon
        self.assertEqual(col.backfill_new_tokens(now), 0)

    def test_boosts_desactives(self):
        api = FakeApi(pages={})
        dex = FakeDexBoosts([{"mint": "B1"}])
        col, conn, journal = make_collector(api, new_token_backfill_boosts=False)
        col.dexscreener = dex
        self.assertEqual(col.backfill_new_tokens(1_796_000_000.0), 0)
        self.assertEqual(dex.calls, 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM coins").fetchone()[0], 0)

    def test_boosts_en_erreur_sont_journalises_sans_planter(self):
        class DexDown:
            def latest_boosted_mints(self, limit=25):
                raise RuntimeError("dexscreener down")

        col, conn, journal = make_collector(FakeApi(pages={}))
        col.dexscreener = DexDown()
        n = col.backfill_new_tokens(1_796_000_000.0)  # ne lève pas
        self.assertEqual(n, 0)
        self.assertTrue(any(e.get("type") == "backfill_boosts_error" for e in journal.events))


if __name__ == "__main__":
    unittest.main()


class TestSolanaTrackerBackfill(unittest.TestCase):
    def test_st_backfill_inserts_missing_pumpfun_only(self):
        from tests.test_collector import make_collector, FakeDex
        from memebot.sources.solanatracker import SolanaTrackerClient
        col, conn, journal = make_collector(FakeDex({}))
        col.st_client = SolanaTrackerClient("k")
        col._st_last = 0.0
        calls = []
        def fake_latest(limit=100):
            calls.append(limit)
            return [
                {"mint": "STNEW1", "name": "A", "symbol": "A", "creator": "c", "timestamp": 1000.0, "pool": "pump", "txType": "create", "source": "solanatracker_backfill"},
                {"mint": "NOTPUMP", "name": "B", "symbol": "B", "creator": "c", "timestamp": 1000.0, "pool": "raydium", "txType": "create", "source": "solanatracker_backfill"},
            ]
        col.st_client.latest_pumpfun_events = fake_latest
        n = col._backfill_solanatracker(2000.0)
        assert n == 1
        row = conn.execute("SELECT source, discovered_late FROM coins WHERE mint='STNEW1'").fetchone()
        assert row[0] == "solanatracker_backfill"
        assert row[1] == 0  # PAS discovered_late -> éligible aux alertes
        # rate-limit : 2e appel dans la même fenêtre -> 0
        assert col._backfill_solanatracker(2100.0) == 0
        assert len(calls) == 1


def test_st_token_risk_parsing(monkeypatch):
    from memebot.sources.solanatracker import SolanaTrackerClient
    c = SolanaTrackerClient("k")
    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"token": {"riskScore": 7.5, "riskFlags": ["LP not burned", "mint auth active"]}}
    monkeypatch.setattr(c.session, "get", lambda *a, **k: R())
    out = c.token_risk("MINT")
    assert out["score"] == 7.5
    assert out["flags"] == ["LP not burned", "mint auth active"]


def test_st_latest_real_schema(monkeypatch):
    # schéma réel observé : [{"token": {"mint": ..., "creation": {"creator":..., "timestamp":...}, "pools":[{"market":"pumpfun"}]}}]
    from memebot.sources.solanatracker import SolanaTrackerClient
    c = SolanaTrackerClient("k")
    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return [{"token": {"name": "X", "symbol": "X", "mint": "M1",
                               "creation": {"creator": "c1", "timestamp": 1_800_000_000_000},
                               "pools": [{"market": "pumpfun"}]}},
                    {"token": {"name": "Y", "symbol": "Y", "mint": "M2",
                               "creation": {"creator": "c2", "timestamp": 1_800_000_000_000},
                               "pools": [{"market": "raydium"}]}}]
    monkeypatch.setattr(c.session, "get", lambda *a, **k: R())
    evs = c.latest_pumpfun_events(limit=100)
    assert len(evs) == 1 and evs[0]["mint"] == "M1"
    assert evs[0]["traderPublicKey"] == "c1"
    assert evs[0]["timestamp"] == 1_800_000_000.0


def test_st_pump_filter_variantes_markers():
    from memebot.sources.solanatracker import _looks_pumpfun
    assert _looks_pumpfun({"market": "pump.fun"})
    assert _looks_pumpfun({"launchpad": "PumpFun"})
    assert _looks_pumpfun({"pools": [{"market": "pumpswap"}]})
    assert _looks_pumpfun({"pools": [{"name": "Pump.fun SOL/USDC"}]})
    assert _looks_pumpfun({"pools": [{"id": "abc-pumpfun-pool"}]})
    assert _looks_pumpfun({"pools": [{"nested": {"deep": "x-pump-y"}}]})  # fallback récursif
    assert not _looks_pumpfun({"pools": [{"market": "raydium"}]})
    assert not _looks_pumpfun({"market": "jupiter"})
    assert not _looks_pumpfun({})  # aucun marker -> exclu (évite de polluer avec tous les tokens Solana)
    # suffixe 'pump' du mint = signature pump.fun (pools/market souvent null dans /tokens/latest)
    assert _looks_pumpfun({"mint": "AbC123pump"})
    assert _looks_pumpfun({"mint": "AbC123PUMP"})
    assert not _looks_pumpfun({"mint": "AbC123bonk"})
    assert not _looks_pumpfun({"mint": "pumper123"})  # 'pump' au milieu ne compte pas


def test_st_parse_risk_payload_variantes():
    from memebot.sources.solanatracker import _parse_risk_payload
    assert _parse_risk_payload(None) == {"score": None, "flags": []}
    assert _parse_risk_payload(7) == {"score": 7.0, "flags": []}
    assert _parse_risk_payload({"score": 3, "flags": ["a", "b"]})["score"] == 3.0
    r = _parse_risk_payload({"riskScore": 8.5, "riskFlags": ["LP not burned"]})
    assert r["score"] == 8.5 and r["flags"] == ["LP not burned"]
    r = _parse_risk_payload({"risk": {"score": 6, "risks": ["mint auth"]}})
    assert r["score"] == 6.0 and r["flags"] == ["mint auth"]
    r = _parse_risk_payload({"risk": 4})
    assert r["score"] == 4.0


def test_st_latest_inclut_risk_inline_item(monkeypatch):
    from memebot.sources.solanatracker import SolanaTrackerClient
    c = SolanaTrackerClient("k")
    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return [{"token": {"mint": "M1pump", "creation": {"creator": "c", "timestamp": 1_800_000_000_000}},
                     "pools": [{"market": "pumpfun"}], "risk": {"score": 9, "risks": ["dev sold"]}}]
    monkeypatch.setattr(c.session, "get", lambda *a, **k: R())
    evs = c.latest_pumpfun_events()
    assert evs[0]["st_risk"]["score"] == 9.0 and evs[0]["st_risk"]["flags"] == ["dev sold"]


def _st_collector():
    from tests.test_collector import make_collector, FakeDex
    from memebot.sources.solanatracker import SolanaTrackerClient
    col, conn, journal = make_collector(FakeDex({}))
    col.st_client = SolanaTrackerClient("k")
    col.st_client.on_request = col._st_count_request
    col._st_last = 0.0
    return col, conn, journal


def test_st_risk_cache_frais_pas_dappel_api():
    col, conn, journal = _st_collector()
    col._st_risk_cache["M1"] = {"score": 9.0, "flags": ["x"], "ts": 1000.0}
    def boom(mint): raise AssertionError("ne doit pas appeler l'API")
    col.st_client.token_risk = boom
    risk, src = col._st_get_risk("M1", 1000.0 + 600)  # 10 min < TTL 1800s
    assert src == "inline_fresh" and risk["score"] == 9.0


def test_st_risk_fallback_api_si_pas_cache_et_budget_ok(monkeypatch):
    col, conn, journal = _st_collector()
    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"token": {"riskScore": 5.0, "riskFlags": ["f"]}}
    monkeypatch.setattr(col.st_client.session, "get", lambda *a, **k: R())
    risk, src = col._st_get_risk("M2", 1000.0)
    assert src == "api" and risk["score"] == 5.0
    assert col._st_risk_cache["M2"]["score"] == 5.0
    # compteur mensuel persisté (1 risk) — clé calculée sur l'heure réelle comme en prod
    import time as _time
    from memebot import db
    key = col._st_month_key(_time.time())
    assert int(db.get_meta(conn, key)) == 1
    assert int(db.get_meta(conn, key + "_risk")) == 1


def test_st_risk_budget_epuise_plus_dappel_api():
    col, conn, journal = _st_collector()
    from memebot import db
    import time as _time
    key = col._st_month_key(_time.time())  # même clé que le compteur interne
    db.set_meta(conn, key, 2500)          # budget 2500 atteint
    db.set_meta(conn, key + "_risk", 300)  # cap mou atteint aussi
    def boom(mint): raise AssertionError("budget épuisé = pas d'appel")
    col.st_client.token_risk = boom
    # sans cache -> None, jamais bloquant
    risk, src = col._st_get_risk("M3", 1000.0)
    assert risk is None and src == "budget_exhausted"
    # avec cache périmé -> réutilisé en dernier recours
    col._st_risk_cache["M3"] = {"score": 2.0, "flags": [], "ts": -100000.0}
    risk, src = col._st_get_risk("M3", 1000.0)
    assert src == "inline_stale" and risk["score"] == 2.0
    assert any(j.get("type") == "st_risk_budget_exhausted" for j in journal.events)


def test_st_backfill_alimente_cache_risk_inline():
    col, conn, journal = _st_collector()
    def fake_latest(limit=100):
        return [{"mint": "STC1", "name": "A", "symbol": "A", "creator": "c", "timestamp": 1000.0,
                 "pool": "pump", "txType": "create", "source": "solanatracker_backfill",
                 "st_risk": {"score": 8.0, "flags": ["dev dump"]}}]
    col.st_client.latest_pumpfun_events = fake_latest
    n = col._backfill_solanatracker(2000.0)
    assert n == 1
    assert col._st_risk_cache["STC1"]["score"] == 8.0


def test_st_latest_schema_reel_pools_au_niveau_item(monkeypatch):
    # schéma RÉEL observé sur /tokens/latest : pools/risk au niveau item (pas dans token),
    # description "Pump AMM" dans token
    from memebot.sources.solanatracker import SolanaTrackerClient
    c = SolanaTrackerClient("k")
    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return [
                {"token": {"name": "Quantum Pepe", "symbol": "QEPE", "mint": "AAspYspump",
                           "description": "Pump AMM",
                           "creation": {"creator": "c1", "created_tx": "tx1"}},
                 "pools": [{"market": "pumpfun"}], "risk": {"score": 3}, "events": {}, "buys": 5},
                {"token": {"name": "Other", "symbol": "OTH", "mint": "BBBraydium1",
                           "description": "Raydium pool",
                           "creation": {"creator": "c2", "created_tx": "tx2"}},
                 "pools": [{"market": "raydium"}], "risk": {"score": 1}},
            ]
    monkeypatch.setattr(c.session, "get", lambda *a, **k: R())
    evs = c.latest_pumpfun_events()
    assert len(evs) == 1 and evs[0]["mint"] == "AAspYspump"
    assert evs[0]["traderPublicKey"] == "c1"
    assert c.last_stats["items"] == 2 and c.last_stats["matched"] == 1


def test_st_latest_filtre_suffixe_pump_quand_pools_null(monkeypatch):
    # payload réel observé : pools=null, market=None, seul le suffixe du mint indique pump.fun
    from memebot.sources.solanatracker import SolanaTrackerClient
    c = SolanaTrackerClient("k")
    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return [{"token": {"name": "A", "symbol": "A", "mint": "XYZpump",
                               "creation": {"creator": "c1", "timestamp": 1_800_000_000_000}}},
                    {"token": {"name": "B", "symbol": "B", "mint": "ABCbonk",
                               "creation": {"creator": "c2", "timestamp": 1_800_000_000_000}}}]
    monkeypatch.setattr(c.session, "get", lambda *a, **k: R())
    evs = c.latest_pumpfun_events()
    assert len(evs) == 1 and evs[0]["mint"] == "XYZpump"
    assert evs[0]["source"] == "solanatracker_backfill"
    assert c.last_stats["matched"] == 1 and c.last_stats["items"] == 2


def test_st_latest_stats_markers_debug(monkeypatch):
    from memebot.sources.solanatracker import SolanaTrackerClient
    c = SolanaTrackerClient("k")
    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return [{"token": {"mint": "M1", "creation": {"creator": "c", "timestamp": 1_800_000_000_000},
                               "pools": [{"market": "pumpfun"}]}},
                    {"token": {"mint": "M2", "creation": {"creator": "c", "timestamp": 1_800_000_000_000},
                               "pools": [{"market": "raydium"}]}}]
    monkeypatch.setattr(c.session, "get", lambda *a, **k: R())
    evs = c.latest_pumpfun_events()
    assert len(evs) == 1
    assert c.last_stats["items"] == 2
    assert c.last_stats["matched"] == 1
    assert "pumpfun" in c.last_stats["markers"] and "raydium" in c.last_stats["markers"]


def test_st_backfill_journalise_debug_stats():
    from tests.test_collector import make_collector, FakeDex
    from memebot.sources.solanatracker import SolanaTrackerClient
    col, conn, journal = make_collector(FakeDex({}))
    col.st_client = SolanaTrackerClient("k")
    col._st_last = 0.0
    def fake_latest(limit=100):
        col.st_client.last_stats = {"items": 50, "matched": 12, "markers": ["pumpfun", "raydium"]}
        return [{"mint": "STDBG1", "name": "A", "symbol": "A", "creator": "c",
                 "timestamp": 1000.0, "pool": "pump", "txType": "create", "source": "solanatracker_backfill"}]
    col.st_client.latest_pumpfun_events = fake_latest
    n = col._backfill_solanatracker(2000.0)
    assert n == 1
    dbg = [j for j in journal.events if j.get("type") == "st_backfill_debug"]
    ok = [j for j in journal.events if j.get("type") == "st_backfill_ok"]
    assert dbg and dbg[0]["items"] == 50 and dbg[0]["matched"] == 12
    assert "pumpfun" in dbg[0]["markers"]
    assert ok and ok[0]["inserted"] == 1
