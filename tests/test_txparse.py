import struct
import unittest

from memebot import txparse


def make_tx(instructions, pre=10**9, post=10**9 - 500_005_000, keys=("Trader111",)):
    return {
        "blockTime": 1700000000,
        "meta": {
            "preBalances": [pre] + [0] * 5,
            "postBalances": [post] + [0] * 5,
            "innerInstructions": [],
        },
        "transaction": {
            "message": {
                "accountKeys": list(keys) + ["Other"] * 5,
                "instructions": instructions,
            }
        },
    }


def pump_ix(disc, a, b):
    return {"programId": txparse.PUMPFUN_PROGRAM_ID,
            "data": txparse.b58encode(disc + struct.pack("<QQ", a, b))}


class TestB58(unittest.TestCase):
    def test_roundtrip(self):
        for raw in (b"", b"\x00", b"\x00\x00abc", bytes(range(1, 40)), b"hello world"):
            self.assertEqual(txparse.b58decode(txparse.b58encode(raw)), raw)


class TestParseTradeTx(unittest.TestCase):
    def test_buy(self):
        tx = make_tx([pump_ix(txparse.BUY_DISCRIMINATOR, 1_000_000_000, 500_000_000)])
        trades = txparse.parse_trade_tx(tx)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual(t["side"], "buy")
        self.assertAlmostEqual(t["sol_amount"], 0.5, places=9)
        self.assertEqual(t["token_amount"], 1000.0)
        self.assertEqual(t["trader"], "Trader111")
        self.assertFalse(t["is_bundle"])

    def test_sell_uses_balance_delta(self):
        # le trader reçoit du SOL : post > pre -> vente
        tx = make_tx([pump_ix(txparse.SELL_DISCRIMINATOR, 2_000_000_000, 0)],
                     pre=10**9, post=10**9 + 300_000_000)
        trades = txparse.parse_trade_tx(tx)
        self.assertEqual(trades[0]["side"], "sell")
        self.assertAlmostEqual(trades[0]["sol_amount"], 0.3, places=9)

    def test_bundle_when_multiple_pump_instructions(self):
        tx = make_tx([
            pump_ix(txparse.BUY_DISCRIMINATOR, 1_000_000, 100_000_000),
            pump_ix(txparse.BUY_DISCRIMINATOR, 2_000_000, 200_000_000),
        ])
        trades = txparse.parse_trade_tx(tx)
        self.assertEqual(len(trades), 2)
        self.assertTrue(all(t["is_bundle"] for t in trades))

    def test_non_pump_tx_returns_empty(self):
        tx = make_tx([{"programId": "11111111111111111111111111111111", "data": txparse.b58encode(b"xx")}])
        self.assertEqual(txparse.parse_trade_tx(tx), [])

    def test_data_base64_and_pair_forms(self):
        import base64
        raw = txparse.BUY_DISCRIMINATOR + struct.pack("<QQ", 1_000_000, 100_000_000)
        # forme base64 (string)
        tx = make_tx([{"programId": txparse.PUMPFUN_PROGRAM_ID,
                       "data": base64.b64encode(raw).decode()}])
        self.assertEqual(txparse.parse_trade_tx(tx)[0]["side"], "buy")
        # forme paire [data, "base64"] (jsonParsed)
        tx = make_tx([{"programId": txparse.PUMPFUN_PROGRAM_ID,
                       "data": [base64.b64encode(raw).decode(), "base64"]}])
        self.assertEqual(txparse.parse_trade_tx(tx)[0]["side"], "buy")

    def test_ambiguous_string_decoded_by_discriminator(self):
        # une chaîne base64 peut parfois être décodée en base58 sans erreur (résultat faux) :
        # le discriminateur doit choisir le bon décodage
        import base64
        raw = txparse.BUY_DISCRIMINATOR + struct.pack("<QQ", 1_000_000, 100_000_000)
        b64 = base64.b64encode(raw).decode()
        tx = make_tx([{"programId": txparse.PUMPFUN_PROGRAM_ID, "data": b64}])
        trades = txparse.parse_trade_tx(tx)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["side"], "buy")

    def test_transaction_as_list_base64_format(self):
        # encodage base64/base58 : transaction = [signatures, message] (liste, pas dict)
        import base64
        raw = txparse.BUY_DISCRIMINATOR + struct.pack("<QQ", 1_000_000, 100_000_000)
        tx = make_tx([{"programId": txparse.PUMPFUN_PROGRAM_ID,
                       "data": base64.b64encode(raw).decode()}])
        tx["transaction"] = [["sig123"], tx["transaction"]["message"]]
        trades = txparse.parse_trade_tx(tx)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["side"], "buy")
        self.assertEqual(trades[0]["trader"], "Trader111")

    def test_jsonparsed_format(self):
        # format jsonParsed : transaction en dict, accountKeys en objets, data en paire [b64, "base64"]
        import base64
        raw = txparse.BUY_DISCRIMINATOR + struct.pack("<QQ", 1_000_000, 100_000_000)
        tx = {
            "blockTime": 1700000000,
            "meta": {"preBalances": [10**9] + [0] * 5, "postBalances": [10**9 - 100_000_000] + [0] * 5,
                     "innerInstructions": []},
            "transaction": {
                "signatures": ["sig1"],
                "message": {
                    "accountKeys": [{"pubkey": "Trader111", "signer": True, "writable": True}] + ["Other"] * 5,
                    "instructions": [{"programId": txparse.PUMPFUN_PROGRAM_ID, "accounts": [0, 1],
                                      "data": [base64.b64encode(raw).decode(), "base64"]}],
                },
            },
        }
        trades = txparse.parse_trade_tx(tx)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["side"], "buy")
        self.assertEqual(trades[0]["trader"], "Trader111")

    def test_fallback_on_sol_balance_delta_when_discriminator_unknown(self):
        # instruction pump.fun avec un discriminateur inconnu : le repli solde SOL détecte l'achat
        raw = bytes.fromhex("0830be07b644b7e5")  # 8 octets, pas buy/sell
        tx = make_tx([{"programId": txparse.PUMPFUN_PROGRAM_ID,
                       "data": txparse.b58encode(raw)}],
                     pre=10**9, post=10**9 - 500_005_000)  # le payeur perd 0.5 SOL + fee
        tx["meta"]["fee"] = 5000
        trades = txparse.parse_trade_tx(tx)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["side"], "buy")
        self.assertAlmostEqual(trades[0]["sol_amount"], 0.5, places=6)

    def test_sell_fallback_on_positive_delta(self):
        raw = bytes.fromhex("0830be07b644b7e5")
        tx = make_tx([{"programId": txparse.PUMPFUN_PROGRAM_ID,
                       "data": txparse.b58encode(raw)}],
                     pre=10**9, post=10**9 + 300_000_000)
        trades = txparse.parse_trade_tx(tx)
        self.assertEqual(trades[0]["side"], "sell")
        self.assertAlmostEqual(trades[0]["sol_amount"], 0.3, places=9)

    def test_fallback_uses_biggest_sol_delta_not_payer(self):
        # le payeur (keys[0]) ne bouge pas, mais un autre compte perd 0.7 SOL -> c'est l'acheteur
        raw = bytes.fromhex("0830be07b644b7e5")
        tx = make_tx([{"programId": txparse.PUMPFUN_PROGRAM_ID, "data": txparse.b58encode(raw)}],
                     keys=("Payer111", "Buyer222"))
        tx["meta"]["preBalances"] = [10**9, 10**9] + [0] * 4
        tx["meta"]["postBalances"] = [10**9 - 5000, 10**9 - 700_005_000] + [0] * 4
        tx["meta"]["fee"] = 5000
        # accountKeys doivent couvrir les indices utilisés
        tx["transaction"]["message"]["accountKeys"] = ["Payer111", "Buyer222"] + ["Other"] * 4
        trades = txparse.parse_trade_tx(tx)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["side"], "buy")
        self.assertEqual(trades[0]["trader"], "Buyer222")
        self.assertAlmostEqual(trades[0]["sol_amount"], 0.7, places=6)

    def test_inner_instructions_counted(self):
        tx = make_tx([], pre=10**9, post=10**9 - 100_000_000)
        tx["meta"]["innerInstructions"] = [
            {"index": 0, "instructions": [pump_ix(txparse.BUY_DISCRIMINATOR, 500_000, 100_000_000)]}
        ]
        trades = txparse.parse_trade_tx(tx)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["side"], "buy")


if __name__ == "__main__":
    unittest.main()
