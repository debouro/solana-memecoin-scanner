"""Garde-fou budgétaire Helius : suivi des crédits/jour + mode éco (skip des appels payants)."""
import sqlite3
import time
import unittest
from types import SimpleNamespace

from memebot import db
from memebot.collector import Collector
from tests.test_collector import FakeJournal, FakeDex, FakeGecko


def make_col(budget=28000):
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    db.init_db(conn)
    journal = FakeJournal()
    s = SimpleNamespace(
        paper_only=True, gap_threshold_s=60.0, ws_alert_down_s=60.0,
        mcap_thresholds_usd=(12000.0,), snapshot_offsets_s=(30.0,),
        stop_file="/tmp/memebot-test-stop-inexistant", telegram_bot_token="",
        request_timeout_s=5.0, allow_unvalidated_alerts=False, post_migration_offsets_s=(),
        helius_daily_budget_credits=budget, decision_tx_all=100,
    )
    col = Collector(s, conn, journal, None, None, FakeDex({}), FakeGecko())
    # faux RPC avec compteur d'usage
    col.rpc = SimpleNamespace(client=SimpleNamespace(usage={}))
    return col, conn, journal


def test_credits_helius_comptees_et_persistees():
    col, conn, journal = make_col(budget=100)
    ts = time.time()
    col.rpc.client.usage = {"getTransaction@helius": 10, "getSignaturesForAddress@helius": 2,
                            "getMultipleAccounts@alchemy": 50, "getTransaction@helius#err": 3}
    total = col._helius_credit_update(ts)
    # 10*1 + 2*10 = 30 (les #err et @alchemy ne comptent pas)
    assert total == 30.0
    assert col._helius_budget_left(ts) == 70.0
    # incrémental : rejouer le même snapshot n'ajoute rien
    assert col._helius_credit_update(ts) == 30.0
    col.rpc.client.usage["getTransaction@helius"] = 15
    assert col._helius_credit_update(ts) == 35.0


def test_mode_eco_quand_budget_atteint():
    col, conn, journal = make_col(budget=10)
    ts = time.time()
    col.rpc.client.usage = {"getTransaction@helius": 20}  # 20 crédits > budget 10
    assert col._helius_budget_left(ts) <= 0


def test_backfill_decision_skip_rpc_en_mode_eco():
    col, conn, journal = make_col(budget=10)
    ts = 1_800_000_000.0
    col.rpc.client.usage = {"getSignaturesForAddress@helius": 5}  # 50 crédits > 10
    mint = "ECO1"
    db.insert_coin(conn, mint, "E", "E", "creator1", ts - 60)

    def boom(*a, **k):
        raise AssertionError("mode éco = aucun appel RPC payant")
    col.rpc.recent_signatures_meta = boom
    col.rpc.get_transaction = boom
    col.logs_ws = None  # pas de couverture logs -> sinon coin_sigs serait lu
    n = col._backfill_mint_now(mint, "creator1", ts)
    assert n == 0
    skips = [e for e in journal.events if e.get("type") == "helius_budget_skip"]
    assert skips and skips[0]["where"] == "backfill_decision"


def test_backfill_decision_normal_quand_budget_ok():
    col, conn, journal = make_col(budget=100000)
    ts = 1_800_000_000.0
    mint = "OK1"
    db.insert_coin(conn, mint, "O", "O", "creator1", ts - 60)
    col.logs_ws = None
    calls = []
    def fake_sigs(m, limit=1000, until=None, prefer=None):
        calls.append(("sigs", limit))
        return [{"signature": f"sig{i}", "slot": 100 + i, "err": None} for i in range(5)]
    col.rpc.recent_signatures_meta = fake_sigs
    col.rpc.get_transaction = lambda sig, prefer=None: calls.append(("tx", sig)) or {}
    col._ingest_sigs = lambda *a, **k: 0
    n = col._backfill_mint_now(mint, "creator1", ts)
    assert calls and calls[0][0] == "sigs"  # appel normal autorisé


if __name__ == "__main__":
    unittest.main()
