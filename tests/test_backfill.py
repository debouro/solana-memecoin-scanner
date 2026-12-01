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

    def test_erreur_api_propage_pour_etre_journalisee_par_la_boucle(self):
        col, conn, journal = make_collector(FakeApi(fail=True))
        with self.assertRaises(RuntimeError):
            col.backfill_new_tokens(1_796_000_000.0)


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


if __name__ == "__main__":
    unittest.main()
