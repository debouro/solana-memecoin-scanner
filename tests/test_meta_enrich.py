"""V2 (branche séparée) : source IPFS (failover gateways) + enrichissement offline des métadonnées
+ features meta:* dans le profil des gems."""

import tempfile
import unittest
from pathlib import Path

from memebot import db
from memebot.meta_enrich import coin_uri, enrich_coins
from memebot.profile import gem_profile
from memebot.sources.ipfs import IpfsGatewaySource, extract_cid

CID = "QmdWUtxhkHH2CRgASdpwMTXxrtUSqE9HXiwT9D4p7Ci92K"


class TestExtractCid(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(extract_cid(f"ipfs://{CID}"), CID)
        self.assertEqual(extract_cid(f"https://ipfs.io/ipfs/{CID}"), CID)
        self.assertEqual(extract_cid(f"https://gateway.pinata.cloud/ipfs/{CID}/meta.json"), CID)
        self.assertIsNone(extract_cid("https://example.com/rien"))
        self.assertIsNone(extract_cid(None))
        self.assertIsNone(extract_cid(""))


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
    def __init__(self, behavior):
        self.behavior = behavior
        self.calls = []

    def get(self, url, timeout=None):
        self.calls.append(url)
        for prefix, resp in self.behavior.items():
            if url.startswith(prefix):
                if isinstance(resp, Exception):
                    raise resp
                return resp
        raise RuntimeError("HTTP 429")


class TestIpfsFailover(unittest.TestCase):
    def test_failover_vers_le_gateway_suivant(self):
        sess = FakeSession({
            "https://gateway.pinata.cloud": RuntimeError("HTTP 429"),
            "https://ipfs.aleph.cloud": FakeResp({"name": "X"}),
        })
        src = IpfsGatewaySource(session=sess)
        self.assertEqual(src.fetch_json(f"ipfs://{CID}"), {"name": "X"})
        self.assertEqual(len(sess.calls), 2)

    def test_tout_down_leve_la_derniere_erreur(self):
        src = IpfsGatewaySource(["https://a.example", "https://b.example"], session=FakeSession({}))
        with self.assertRaises(RuntimeError):
            src.fetch_json(f"ipfs://{CID}")

    def test_uri_sans_cid(self):
        src = IpfsGatewaySource(session=FakeSession({}))
        with self.assertRaises(ValueError):
            src.fetch_json("https://example.com/page")


class FakeIpfs:
    def __init__(self, metas=None, fail=False):
        self.metas = metas or {}
        self.fail = fail
        self.uris = []

    def fetch_json(self, uri):
        self.uris.append(uri)
        if self.fail:
            raise RuntimeError("gateways down")
        return self.metas.get(uri, {})


class FakeJournal:
    def __init__(self):
        self.events = []

    def append(self, e):
        self.events.append(e)


class TestEnrichCoins(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_enrichit_seulement_les_coins_avec_uri_et_idempotent(self):
        uri = f"ipfs://{CID}"
        db.insert_coin(self.conn, "M1", "A", "A", "CR", 1000.0, social={"uri": uri})
        db.insert_coin(self.conn, "M2", "B", "B", "CR", 1001.0)  # pas de social_json -> ignoré
        ipfs = FakeIpfs(metas={uri: {"name": "A", "twitter": "@a", "telegram": "https://t.me/a",
                                     "website": "https://a.xyz", "description": "hello"}})
        journal = FakeJournal()
        out = enrich_coins(self.conn, ipfs, limit=100, sleep_s=0, journal=journal, log=lambda *a: None)
        self.assertEqual(out["ok"], 1)
        self.assertEqual(out["candidates"], 1)  # M2 non candidat (pas d'uri)
        row = self.conn.execute(
            "SELECT twitter, telegram, website, description FROM coin_meta WHERE mint='M1'"
        ).fetchone()
        self.assertEqual(row, ("@a", "https://t.me/a", "https://a.xyz", "hello"))
        self.assertEqual(coin_uri(self.conn, "M2"), None)
        # idempotent : 2e passage ne refait rien
        out2 = enrich_coins(self.conn, FakeIpfs(), limit=100, sleep_s=0, log=lambda *a: None)
        self.assertEqual(out2["candidates"], 0)
        self.assertTrue(any(e.get("type") == "meta_enrich_summary" for e in journal.events))

    def test_erreur_gateway_journalisee_sans_planter(self):
        uri = f"ipfs://{CID}"
        db.insert_coin(self.conn, "M1", "A", "A", "CR", 1000.0, social={"uri": uri})
        journal = FakeJournal()
        out = enrich_coins(self.conn, FakeIpfs(fail=True), limit=100, sleep_s=0, journal=journal, log=lambda *a: None)
        self.assertEqual(out["ok"], 0)
        self.assertEqual(out["errors"], 1)
        self.assertTrue(any(e.get("type") == "meta_error" and e["mint"] == "M1" for e in journal.events))
        # rien en base -> pourra être retenté plus tard (pas de marquage faux)
        self.assertIsNone(self.conn.execute("SELECT 1 FROM coin_meta WHERE mint='M1'").fetchone())


class TestProfileMetaFeatures(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _coin(self, mint, label, t_dec):
        db.insert_coin(self.conn, mint, "C", "C", "CR", 1000.0, curve_type="standard")
        db.insert_snapshot(self.conn, mint=mint, ts=t_dec, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=100,
                           top10_weight=0.2, creator_share=0.01, curve_progress=0.02)
        db.insert_label(self.conn, mint=mint, t_decision=t_dec, label=label,
                        entry_price_usd=1.0, exit_price_usd=2.0, exit_ts=t_dec + 60, pnl_pct=1.0)

    def test_meta_has_twitter_discrimine_et_apparait_dans_le_profil(self):
        # 4 gems avec twitter, 4 dead sans twitter -> meta:has_twitter doit être top lift
        for i in range(4):
            self._coin(f"G{i}", "gem", 1000.0 + i)
            self._coin(f"D{i}", "dead", 2000.0 + i)
            self.conn.execute(
                "INSERT INTO coin_meta(mint, twitter) VALUES (?,?)",
                (f"G{i}", f"@g{i}"),
            )
            self.conn.execute(
                "INSERT INTO coin_meta(mint, twitter) VALUES (?,?)",
                (f"D{i}", None),  # meta lue mais pas de twitter -> has_twitter = 0 (pas NULL)
            )
        self.conn.commit()
        rep = gem_profile(self.conn)
        names = [f["name"] for f in rep["features"]]
        self.assertIn("meta:has_twitter", names)
        top = rep["features"][0]
        self.assertEqual(top["name"], "meta:has_twitter")
        self.assertGreaterEqual(top["lift"], 2.0)

    def test_coin_sans_meta_lue_reste_null_pas_zero(self):
        self._coin("G0", "gem", 1000.0)
        self._coin("D0", "dead", 2000.0)
        # aucune ligne coin_meta -> aucune feature meta:* ne doit apparaître
        rep = gem_profile(self.conn)
        self.assertFalse(any(f["name"].startswith("meta:") for f in rep.get("features", [])))


if __name__ == "__main__":
    unittest.main()
