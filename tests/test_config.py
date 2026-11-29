import os
import tempfile
import unittest
from pathlib import Path

from memebot import config


class TestDotenv(unittest.TestCase):
    def test_load_dotenv_sets_missing_vars(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "TEST_DOTENV_KEY=valeur123\n# commentaire\nAUTRE=42\nVIDE=\n",
                encoding="utf-8",
            )
            os.environ.pop("TEST_DOTENV_KEY", None)
            os.environ.pop("AUTRE", None)
            os.environ.pop("VIDE", None)
            config._load_dotenv(env_file)
            self.assertEqual(os.environ["TEST_DOTENV_KEY"], "valeur123")
            self.assertEqual(os.environ["AUTRE"], "42")
            self.assertEqual(os.environ["VIDE"], "")
            os.environ.pop("TEST_DOTENV_KEY", None)
            os.environ.pop("AUTRE", None)
            os.environ.pop("VIDE", None)

    def test_dotenv_wins_over_inherited_env(self):
        # .env est la source de vérité : il écrase une variable héritée de l'environnement
        # (sinon un export dans un shell se propagerait à tous les processus relancés)
        os.environ["TEST_DOTENV_KEEP"] = "originale"
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text('TEST_DOTENV_KEEP="modifiee"\n', encoding="utf-8")
            config._load_dotenv(env_file)
            self.assertEqual(os.environ["TEST_DOTENV_KEEP"], "modifiee")
            os.environ.pop("TEST_DOTENV_KEEP", None)

    def test_missing_file_is_ignored(self):
        config._load_dotenv(Path("/nonexistent/.env"))  # ne doit pas lever d'erreur

    def test_last_occurrence_wins_in_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("TEST_DOTENV_DUP=0\nTEST_DOTENV_DUP=1\n", encoding="utf-8")
            os.environ.pop("TEST_DOTENV_DUP", None)
            config._load_dotenv(env_file)
            self.assertEqual(os.environ["TEST_DOTENV_DUP"], "1")
            os.environ.pop("TEST_DOTENV_DUP", None)


if __name__ == "__main__":
    unittest.main()
