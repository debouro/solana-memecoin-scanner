import struct
import unittest

from memebot import bonding


def make_account(vtr, vsr, rtr, rsr, supply, complete=0):
    return struct.pack("<8s5QB", b"\x00" * 8, vtr, vsr, rtr, rsr, supply, complete)


class TestBonding(unittest.TestCase):
    def setUp(self):
        # courbe standard à la création : vtr-rtr = 73e12, vsr-rsr = 30 SOL
        self.vtr = 1_073_000_000_000_000
        self.vsr = 30_000_000_000  # 30 SOL en lamports
        self.rtr = 1_000_000_000_000_000
        self.bc = bonding.parse_bonding_curve(
            make_account(self.vtr, self.vsr, self.rtr, 0, bonding.STANDARD_SUPPLY_RAW)
        )

    def test_parse_fields(self):
        self.assertEqual(self.bc.virtual_token_reserves, self.vtr)
        self.assertEqual(self.bc.virtual_sol_reserves, self.vsr)
        self.assertEqual(self.bc.token_total_supply, bonding.STANDARD_SUPPLY_RAW)
        self.assertFalse(self.bc.complete)

    def test_parse_too_short(self):
        with self.assertRaises(ValueError):
            bonding.parse_bonding_curve(b"\x00" * 10)

    def test_curve_type(self):
        self.assertEqual(bonding.curve_type(bonding.STANDARD_SUPPLY_RAW), "standard")
        self.assertEqual(bonding.curve_type(bonding.MAYHEM_SUPPLY_RAW), "mayhem")
        self.assertEqual(bonding.curve_type(123), "unknown")

    def test_standard_curve_proven_at_launch(self):
        self.assertTrue(bonding.is_standard_curve(self.bc))
        self.assertEqual(bonding.classify_curve(self.bc), "standard")

    def test_mid_curve_standard_stays_proven(self):
        # après des achats, à produit constant : vtr*vsr = (supply + vtr-rtr) * (vsr-rsr)
        vtr = 1_000_000_000_000_000
        vsr = 32_190_000_000  # k / vtr avec k = 1.073e15 * 30e9
        bc = bonding.parse_bonding_curve(
            make_account(vtr, vsr, vtr - 73_000_000_000_000, vsr - 30_000_000_000,
                         bonding.STANDARD_SUPPLY_RAW)
        )
        self.assertTrue(bonding.is_standard_curve(bc))
        mcap_sol, _ = bonding.market_cap(bc, 100.0)
        self.assertAlmostEqual(mcap_sol, 32.19, places=6)

    def test_small_rounding_drift_is_tolerated(self):
        # dérive d'arrondi on-chain (quelques lamports) : la courbe reste standard prouvée
        bc = bonding.parse_bonding_curve(
            make_account(self.vtr, self.vsr + 500, self.rtr, 500, bonding.STANDARD_SUPPLY_RAW)
        )
        self.assertTrue(bonding.is_standard_curve(bc))

    def test_mayhem_supply_is_not_standard(self):
        # mayhem : offre 2 Md, un agent déplace la réserve de SOL -> mcap jamais calculée
        bc = bonding.parse_bonding_curve(
            make_account(2_146_000_000_000_000, 30_000_000_000,
                         2_000_000_000_000_000, 0, bonding.MAYHEM_SUPPLY_RAW)
        )
        self.assertFalse(bonding.is_standard_curve(bc))
        self.assertEqual(bonding.classify_curve(bc), "mayhem")
        self.assertEqual(bonding.market_cap(bc, 100.0), (None, None))
        self.assertIsNone(bonding.price_usd_per_token(bc, 100.0))

    def test_pork_pork_like_curve_rejected(self):
        # cas réel observé via test-rpc : écarts impossibles (réserve de SOL déplacée)
        bc = bonding.parse_bonding_curve(
            make_account(1_072_664_765_013_643, 159_695_752_586_648,
                         792_764_765_013_643, 49_893_386_247, bonding.STANDARD_SUPPLY_RAW)
        )
        self.assertFalse(bonding.is_standard_curve(bc))
        self.assertEqual(bonding.classify_curve(bc), "unknown")
        self.assertEqual(bonding.market_cap(bc, 100.0), (None, None))
        self.assertIsNone(bonding.price_usd_per_token(bc, 100.0))

    def test_moved_sol_reserve_rejected(self):
        # réserve de SOL déplacée par un agent (mayhem / hors SOL) : le produit constant casse
        bc = bonding.parse_bonding_curve(
            make_account(self.vtr, 159_695_752_586_648, self.rtr, 49_893_386_247, bonding.STANDARD_SUPPLY_RAW)
        )
        self.assertFalse(bonding.is_standard_curve(bc))

    def test_complete_standard_curve_classified_standard(self):
        # courbe migrée : réserves vidées, offre 1 Md -> standard (analysable post-migration)
        bc = bonding.parse_bonding_curve(
            make_account(0, 0, 0, 0, bonding.STANDARD_SUPPLY_RAW, complete=1)
        )
        self.assertFalse(bonding.is_standard_curve(bc))  # plus de réserves -> mcap vide
        self.assertEqual(bonding.classify_curve(bc), "standard")

    def test_market_cap_sol_and_usd(self):
        mcap_sol, mcap_usd = bonding.market_cap(self.bc, 100.0)
        expected_sol = self.vsr / self.vtr * bonding.STANDARD_SUPPLY_RAW / 1e9
        self.assertAlmostEqual(mcap_sol, expected_sol, places=9)
        self.assertAlmostEqual(mcap_usd, expected_sol * 100.0, places=6)

    def test_market_cap_unknown_type_is_none(self):
        bc = bonding.parse_bonding_curve(make_account(self.vtr, self.vsr, self.rtr, 0, 999))
        self.assertEqual(bonding.market_cap(bc, 100.0), (None, None))

    def test_market_cap_without_sol_price(self):
        mcap_sol, mcap_usd = bonding.market_cap(self.bc, None)
        self.assertIsNotNone(mcap_sol)
        self.assertIsNone(mcap_usd)

    def test_simulate_buy_keeps_constant_product(self):
        out = bonding.simulate_buy_sol(self.bc, 1.0)
        k = self.vtr * self.vsr
        new_vsr = self.vsr + 1_000_000_000
        self.assertAlmostEqual((self.vtr - out) * new_vsr, k, delta=k * 1e-9)

    def test_simulate_buy_slippage_and_fee_reduce_tokens(self):
        plain = bonding.simulate_buy_sol(self.bc, 1.0)
        with_slip = bonding.simulate_buy_sol(self.bc, 1.0, fee_pct=1.25, slippage_pct=10.0)
        self.assertLess(with_slip, plain)
        self.assertGreater(with_slip, 0.0)

    def test_curve_diag_supply_inconnue(self):
        bc = bonding.parse_bonding_curve(make_account(self.vtr, self.vsr, self.rtr, 0, 999))
        self.assertIn("supply=999", bonding.curve_diag(bc))

    def test_curve_diag_produit_faux(self):
        bc = bonding.parse_bonding_curve(
            make_account(1_072_664_765_013_643, 159_695_752_586_648,
                         792_764_765_013_643, 49_893_386_247, bonding.STANDARD_SUPPLY_RAW)
        )
        diag = bonding.curve_diag(bc)
        self.assertIn("produit constant faux", diag)
        self.assertIn("%", diag)

    def test_curve_diag_standard(self):
        self.assertNotIn("faux", bonding.curve_diag(self.bc))  # standard : pas de rejet à expliquer

    def test_price_usd_per_token(self):
        p = bonding.price_usd_per_token(self.bc, 100.0)
        expected = (self.vsr / self.vtr) * 1e6 / 1e9 * 100.0
        self.assertAlmostEqual(p, expected, places=12)


class TestFeesPaidSol(unittest.TestCase):
    def _bc(self, rsr):
        vtr = 1_073_000_000_000_000
        vsr = 30_000_000_000
        return bonding.parse_bonding_curve(
            make_account(vtr, vsr, 1_000_000_000_000_000, rsr, bonding.STANDARD_SUPPLY_RAW)
        )

    def test_fees_egale_solde_moins_rent_moins_real(self):
        # doc pump (sept. 2025) : les fees restent SUR le compte de la curve
        # solde = rent + real_sol_reserves + fees  ->  fees = solde - rent - real
        rsr = 54_000_000_000  # 54 SOL de réserves réelles
        bc = self._bc(rsr)
        lamports = bonding.RENT_EXEMPT_CURVE_LAMPORTS + rsr + 2_300_000_000  # + 2.3 SOL de fees
        self.assertAlmostEqual(bonding.fees_paid_sol(lamports, bc), 2.3, places=9)

    def test_fees_zero_quand_solde_egal_real_plus_rent(self):
        rsr = 10_000_000_000
        bc = self._bc(rsr)
        lamports = bonding.RENT_EXEMPT_CURVE_LAMPORTS + rsr
        self.assertEqual(bonding.fees_paid_sol(lamports, bc), 0.0)

    def test_fees_none_si_lamports_none(self):
        self.assertIsNone(bonding.fees_paid_sol(None, self._bc(0)))

    def test_sans_bc_borne_haute_solde_moins_rent(self):
        # compat : sans bc, on retourne solde - rent (borne haute, trompeuse mais jamais None)
        lamports = bonding.RENT_EXEMPT_CURVE_LAMPORTS + 5_000_000_000
        self.assertAlmostEqual(bonding.fees_paid_sol(lamports), 5.0, places=9)


class TestParseMintAuthorities(unittest.TestCase):
    def _mint_account(self, mint_tag, mint_pk, freeze_tag, freeze_pk):
        # layout SPL Mint : [0:4] tag, [4:36] pk, [36:44] supply, [44] decimals, [45] init, [46:50] tag, [50:82] pk
        return struct.pack("<I32sQBBI32s", mint_tag, mint_pk, 10**15, 6, 1, freeze_tag, freeze_pk)

    def test_authorities_presentes(self):
        from memebot.txparse import b58encode
        ma, fa = bytes(range(1, 33)), bytes(range(33, 65))
        data = self._mint_account(1, ma, 1, fa)
        got_ma, got_fa = bonding.parse_mint_authorities(data)
        self.assertEqual(got_ma, b58encode(ma))
        self.assertEqual(got_fa, b58encode(fa))

    def test_authorities_revoquees(self):
        data = self._mint_account(0, b"\x00" * 32, 0, b"\x00" * 32)
        self.assertEqual(bonding.parse_mint_authorities(data), (None, None))

    def test_buffer_trop_court(self):
        with self.assertRaises(ValueError):
            bonding.parse_mint_authorities(b"\x00" * 10)


if __name__ == "__main__":
    unittest.main()
