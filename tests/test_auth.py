import tempfile
import unittest
from pathlib import Path

from memebot import auth, db


class TestAuth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_first_start_registers_owner(self):
        self.assertTrue(auth.get_or_register_owner(self.conn, 111))
        self.assertTrue(auth.get_or_register_owner(self.conn, 111))

    def test_other_chat_is_denied(self):
        auth.get_or_register_owner(self.conn, 111)
        self.assertFalse(auth.get_or_register_owner(self.conn, 222))


if __name__ == "__main__":
    unittest.main()
