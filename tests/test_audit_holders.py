import sqlite3
import struct
import unittest

from memebot import audit_holders, bonding, db, holders

MINT = "So11111111111111111111111111111111111111112"
CREATOR = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
OTHER = "11111111111111111111111111111111"
MINT_A = MINT
CR_A = CREATOR


def make_curve(vtr, vsr, rtr, rsr, supply, complete=0):
    return struct.pack("<8s5QB", b"\x00" * 8, vtr, vsr, rtr, rsr, supply, complete)


class FakeRpc:
    def __init__(self, curve_raw, accounts, ata_balances):
        self.curve_raw = curve_raw
        self.accounts = accounts          # {mint: [{"address", "amount_raw"}]}
        self.ata_balances = ata_balances  # {ata: int}

    def get_bonding_curve(self, mint):
        return self.curve_raw

    def bonding_curve_address(self, mint):
        # vraie dérivation PDA (sinon l'ATA du curve n'est pas dérivable dans les tests)
        from solders.pubkey import Pubkey
        return str(Pubkey.find_program_address(
            [b"bonding-curve", bytes(Pubkey.from_string(mint))],
            Pubkey.from_string("6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"),
        )[0])

    def get_token_largest_accounts(self, mint, limit=20, prefer=None):
        return self.accounts.get(mint, [])[:limit]

    def get_token_account_balance(self, ata, prefer=None):
        return self.ata_balances.get(ata, 0)

    def get_account_owner(self, addr, prefer=None):
        return getattr(self, "mint_owner", bonding.TOKEN_2022_PROGRAM_ID)


class TestChainHolderStats(unittest.TestCase):
    def test_excludes_curve_and_shares_over_sold_supply(self):
        supply = 1_000_000_000_000_000  # 1e9 tokens en raw (6 décimales)
        rtr = 800_000_000_000_000        # 800M raw invendus dans la curve -> vendus = 200M raw
        raw = make_curve(1_073_000_000_000_000, 30_000_000_000, rtr, 0, supply)
        # la supply invendue est détenue par l'ATA du PDA curve (pas par le PDA lui-même)
        curve_pda = FakeRpc(None, {}, {}).bonding_curve_address(MINT)
        curve_ata = bonding.token_account_address(curve_pda, MINT, bonding.TOKEN_2022_PROGRAM_ID)
        accounts = ([{"address": curve_ata, "amount_raw": rtr},
                     {"address": curve_pda, "amount_raw": 0}]
                    + [{"address": f"w{i}", "amount_raw": (20 - i) * 1_000_000_000_000} for i in range(12)])
        # top10 hors curve = w0..w9 = 20+19+...+11 = 155M raw ; vendus = 200M raw -> 0.775
        creator_ata = bonding.token_account_address(CREATOR, MINT, bonding.TOKEN_2022_PROGRAM_ID)
        rpc = FakeRpc(raw, {MINT: accounts}, {creator_ata: 5_000_000_000_000})  # 5M/200M = 0.025
        stats = audit_holders.chain_holder_stats(rpc, MINT, CREATOR)
        self.assertAlmostEqual(stats["top10_weight"], 155_000_000_000_000 / 200_000_000_000_000, places=9)
        self.assertAlmostEqual(stats["creator_share"], 0.025, places=9)
        self.assertIsNone(stats["error"])

    def test_ata_inexistant_compte_comme_zero(self):
        # RÉGRESSION : getTokenAccountBalance "could not find account" = solde 0, pas une erreur
        from memebot.rpcclient import RpcError
        supply = 1_000_000_000_000_000
        raw = make_curve(1_073_000_000_000_000, 30_000_000_000, 800_000_000_000_000, 0, supply)
        curve_pda = FakeRpc(None, {}, {}).bonding_curve_address(MINT)
        curve_ata = bonding.token_account_address(curve_pda, MINT, bonding.TOKEN_2022_PROGRAM_ID)
        accounts = [{"address": curve_ata, "amount_raw": 800_000_000_000_000},
                    {"address": "w0", "amount_raw": 200_000_000_000_000}]

        class RpcNoAta(FakeRpc):
            def get_token_account_balance(self, ata, prefer=None):
                raise RpcError("getTokenAccountBalance: Invalid param: could not find account")

        rpc = RpcNoAta(raw, {MINT: accounts}, {})
        stats = audit_holders.chain_holder_stats(rpc, MINT, CREATOR)
        self.assertEqual(stats["creator_share"], 0.0)
        self.assertIsNone(stats["error"])
        self.assertAlmostEqual(stats["top10_weight"], 1.0, places=9)

    def test_curve_ata_token2022_excluded(self):
        # RÉGRESSION : pump.fun -> mints Token-2022, l'ATA de la curve se dérive avec TokenzQd.
        # Si on ne l'exclut pas, top10 on-chain > 1 (impossible).
        supply = 1_000_000_000_000_000
        rtr = 800_000_000_000_000
        raw = make_curve(1_073_000_000_000_000, 30_000_000_000, rtr, 0, supply)
        curve_pda = FakeRpc(None, {}, {}).bonding_curve_address(MINT)
        curve_ata = bonding.token_account_address(curve_pda, MINT, bonding.TOKEN_2022_PROGRAM_ID)
        accounts = [{"address": curve_ata, "amount_raw": rtr},
                    {"address": "w0", "amount_raw": 150_000_000_000_000},
                    {"address": "w1", "amount_raw": 50_000_000_000_000}]
        rpc = FakeRpc(raw, {MINT: accounts}, {})  # mint_owner par défaut = Token-2022
        stats = audit_holders.chain_holder_stats(rpc, MINT, None)
        self.assertAlmostEqual(stats["top10_weight"], 1.0, places=9)  # (150+50)/200, pas > 1
        self.assertIsNone(stats["error"])

    def test_complete_curve_skipped(self):
        # courbe migrée (complete=True) : le pool DEX détient la supply -> stats illisibles, on saute
        raw = make_curve(0, 0, 0, 0, 1_000_000_000_000_000, complete=1)
        rpc = FakeRpc(raw, {MINT: []}, {})
        stats = audit_holders.chain_holder_stats(rpc, MINT, CREATOR)
        self.assertIsNone(stats["top10_weight"])
        self.assertIn("complete", stats["error"])

    def test_ata_derivation_deterministic(self):
        a1 = bonding.token_account_address(CREATOR, MINT)
        a2 = bonding.token_account_address(CREATOR, MINT)
        a3 = bonding.token_account_address(OTHER, MINT)
        self.assertEqual(a1, a2)
        self.assertNotEqual(a1, a3)
        self.assertNotEqual(a1, MINT)


class TestAuditHolders(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        db.init_db(self.conn)

    def _coin(self, mint, creator="cr", status="active", curve_type="standard", t_dec=1000.0):
        db.insert_coin(self.conn, mint, "N", "S", creator, 900.0, curve_type=curve_type)
        if status != "active":
            db.set_status(self.conn, mint, status)
        db.insert_snapshot(self.conn, mint=mint, ts=t_dec, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)

    def test_compares_trades_vs_chain_and_skips_migrated(self):
        now = 2000.0
        self._coin(MINT_A, creator=CR_A)
        # trades : 2 acheteurs, crA = 50% du total
        db.insert_trade(self.conn, signature="t1", mint=MINT_A, ts=950.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader=CR_A)
        db.insert_trade(self.conn, signature="t2", mint=MINT_A, ts=960.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader="w1")
        self._coin("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", status="migrated")  # migré -> sauté
        supply = 1_000_000_000_000_000
        rtr = 800_000_000_000_000
        raw = make_curve(1_073_000_000_000_000, 30_000_000_000, rtr, 0, supply)
        curve_pda = FakeRpc(None, {}, {}).bonding_curve_address(MINT_A)
        curve_ata = bonding.token_account_address(curve_pda, MINT_A, bonding.TOKEN_2022_PROGRAM_ID)
        accounts = [{"address": curve_ata, "amount_raw": rtr},
                    {"address": "ataC", "amount_raw": 100_000_000_000_000},   # 100M
                    {"address": "ataW", "amount_raw": 100_000_000_000_000}]   # 100M -> top10=1.0
        ata_c = bonding.token_account_address(CR_A, MINT_A, bonding.TOKEN_2022_PROGRAM_ID)
        rpc = FakeRpc(raw, {MINT_A: accounts}, {ata_c: 100_000_000_000_000})
        report = audit_holders.audit_holders(self.conn, rpc, limit=50, hours=1.0, now=now)
        self.assertEqual(report["summary"]["n"], 1)  # BBB migré exclu
        row = report["rows"][0]
        self.assertEqual(row["mint"], MINT_A)
        self.assertAlmostEqual(row["creator_trades"], 0.5, places=9)   # 100/200
        self.assertAlmostEqual(row["creator_chain"], 0.5, places=9)    # 100M/200M
        self.assertAlmostEqual(row["top10_trades"], 1.0, places=9)
        self.assertAlmostEqual(row["top10_chain"], 1.0, places=9)
        self.assertEqual(report["summary"]["n_creator_diff_gt_10pct"], 0)
        txt = audit_holders.format_report(report)
        self.assertIn(MINT_A[:12], txt)
        self.assertIn("corr", txt)


if __name__ == "__main__":
    unittest.main()
