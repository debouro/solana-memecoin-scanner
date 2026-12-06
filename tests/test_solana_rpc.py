import base64
import struct
import unittest

from memebot.bonding import SPL_TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID
from memebot.sources.solana_rpc import SolanaRpcSource
from tests.test_rpcclient import FakeResponse, FakeSession

PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
MINT = "So11111111111111111111111111111111111111112"


def mint_account(owner, mint_auth=bytes(32), freeze_auth=bytes(32), tags=(0, 0)):
    """Compte Mint (82 octets) : [0:4] tag mint_auth, [4:36] mint_auth, [36:44] supply,
    [44] decimals, [45] is_initialized, [46:50] tag freeze_auth, [50:82] freeze_auth.
    Le layout de base est identique en SPL Token et Token-2022 (extensions après 82)."""
    data = (struct.pack("<I", tags[0]) + mint_auth + struct.pack("<Q", 10**15)
            + bytes([6, 1]) + struct.pack("<I", tags[1]) + freeze_auth)
    assert len(data) == 82
    return {"owner": owner, "data": [base64.b64encode(data).decode(), "base64"]}


def make_source(account):
    payload = {"jsonrpc": "2.0", "id": 1, "result": {"value": account}}
    session = FakeSession([FakeResponse(200, payload)])
    return SolanaRpcSource(["https://x"], PROGRAM, 5.0, session=session)


class TestGetMintAuthorities(unittest.TestCase):
    def test_token2022_mint_auth_revoquees(self):
        # RÉGRESSION : les mints pump.fun sont en Token-2022 (TokenzQd...) — avant le fix,
        # get_mint_authorities levait ValueError -> mint_auth=None -> enrich_ok=0 -> coin
        # exclu des labels. Les deux autorités révoquées -> (None, None)
        src = make_source(mint_account(TOKEN_2022_PROGRAM_ID, tags=(0, 0)))
        self.assertEqual(src.get_mint_authorities(MINT), (None, None))

    def test_token2022_mint_auth_active(self):
        auth = bytes(range(32))
        src = make_source(mint_account(TOKEN_2022_PROGRAM_ID, mint_auth=auth, tags=(1, 0)))
        ma, fa = src.get_mint_authorities(MINT)
        self.assertIsNotNone(ma)   # pubkey base58 -> autorité active -> rug
        self.assertIsNone(fa)      # freeze révoquée

    def test_spl_token_mint_toujours_accepte(self):
        src = make_source(mint_account(SPL_TOKEN_PROGRAM_ID, tags=(0, 0)))
        self.assertEqual(src.get_mint_authorities(MINT), (None, None))

    def test_owner_inattendu_raise(self):
        src = make_source(mint_account("AutreProgramme111111111111111111111111111"))
        with self.assertRaises(ValueError):
            src.get_mint_authorities(MINT)
