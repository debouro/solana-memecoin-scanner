import types
import unittest

from memebot.paper_guard import PaperModeViolation, assert_paper_mode


class TestPaperGuard(unittest.TestCase):
    def test_paper_mode_ok(self):
        assert_paper_mode(types.SimpleNamespace(paper_only=True))

    def test_trading_mode_refused(self):
        with self.assertRaises(PaperModeViolation):
            assert_paper_mode(types.SimpleNamespace(paper_only=False))


if __name__ == "__main__":
    unittest.main()
