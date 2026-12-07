import asyncio
import unittest

from memebot import db
from tests.test_collector import FakeDex, FakeRpcPoll, make_collector


class TestRugTPlus30Tracking(unittest.TestCase):
    """Correction T->T+30 min : un coin flaggé 'rug' à la décision 12k$ reste sondé
    (prix via poll_active, trades via _poll_trades) pendant 30 min après la décision,
    pour que la ground truth (dd_15m / creator_sold_10m d'eval-rugs) reste calculable
    même sur les coins filtrés."""

    def _rug_coin(self, conn, mint, now, decision_age_s, mcap=12500.0):
        db.insert_coin(conn, mint, "C", "C", "cr", now - 60, curve_type="standard")
        db.set_status(conn, mint, "rug")
        db.insert_snapshot(conn, mint=mint, ts=now - decision_age_s, trigger="mcap_12000",
                           mcap_usd=mcap, price_usd=0.00001, holders=50,
                           top10_weight=0.2, creator_share=0.03)

    def test_poll_active_inclut_rug_avec_decision_recente(self):
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        now = 1_000_000.0
        db.insert_coin(conn, "ACTIVE", "C", "C", "cr", now - 60, curve_type="standard")
        self._rug_coin(conn, "RUG_RECENT", now, decision_age_s=600)    # décision il y a 10 min
        self._rug_coin(conn, "RUG_OLD", now, decision_age_s=3600)       # décision il y a 1 h
        asyncio.run(col.poll_active(now))
        self.assertIn("ACTIVE", col._tracked_mints)
        self.assertIn("RUG_RECENT", col._tracked_mints)   # < 30 min -> toujours suivi
        self.assertNotIn("RUG_OLD", col._tracked_mints)    # > 30 min -> sorti du suivi
        # le coin rug récent est réellement sondé (présent dans les appels batch)
        polled = set()
        for c in col.rpc.calls:
            polled.update(c)
        self.assertIn("RUG_RECENT", polled)
        # et il garde son statut 'rug' (pas de fausse migration / re-flag)
        status = conn.execute("SELECT status FROM coins WHERE mint='RUG_RECENT'").fetchone()[0]
        self.assertEqual(status, "rug")

    def test_poll_active_rug_au_dela_30_min_plus_suivi(self):
        # borne exacte : décision à ts-1800 pile -> encore inclus (ts > ts-1800 est strict,
        # on teste juste au-dessus et juste en-dessous de la fenêtre de 30 min)
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        now = 1_000_000.0
        self._rug_coin(conn, "RUG_1799", now, decision_age_s=1799)   # dans la fenêtre
        self._rug_coin(conn, "RUG_1801", now, decision_age_s=1801)   # hors fenêtre
        asyncio.run(col.poll_active(now))
        self.assertIn("RUG_1799", col._tracked_mints)
        self.assertNotIn("RUG_1801", col._tracked_mints)

    def test_poll_trades_inclut_rug_avec_decision_recente(self):
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        now = 1_000_000.0
        self._rug_coin(conn, "RUG_RECENT", now, decision_age_s=600)
        self._rug_coin(conn, "RUG_OLD", now, decision_age_s=3600)
        db.insert_coin(conn, "ACTIVE", "C", "C", "cr", now - 60, curve_type="standard")
        db.insert_snapshot(conn, mint="ACTIVE", ts=now - 60, trigger="mcap_6000",
                           mcap_usd=9000.0, price_usd=0.00001, holders=10,
                           top10_weight=0.2, creator_share=0.03)
        col._poll_trades(now)
        self.assertIn("RUG_RECENT", col.rpc.sig_mints)   # trades encore collectés
        self.assertIn("ACTIVE", col.rpc.sig_mints)
        self.assertNotIn("RUG_OLD", col.rpc.sig_mints)    # plus de backfill après 30 min
