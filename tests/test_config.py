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


class TestRugEnvSettings(unittest.TestCase):
    def test_rug_vars_du_env_sont_lues(self):
        # RÉGRESSION 07/12 : Settings n'avait AUCUN champ rug_* -> getattr(s, 'rug_*', default)
        # dans rug.py retournait toujours le défaut du code, le .env RUG_* était ignoré
        import importlib
        import os
        import memebot.config as cfg
        os.environ["RUG_BUNDLE_MAX"] = "-1"
        os.environ["RUG_FEES_MIN_SOL"] = "0"
        os.environ["RUG_SEEN_BEFORE_MIN"] = "9999"
        try:
            importlib.reload(cfg)
            s = cfg.Settings()
            self.assertEqual(s.rug_bundle_max, -1)
            self.assertEqual(s.rug_fees_min_sol, 0.0)
            self.assertEqual(s.rug_seen_before_min, 9999)
            self.assertEqual(s.rug_creator_rug_hist_min, 1)   # défaut : gardé actif
            self.assertEqual(s.rug_dust_wallet_max, 0.5)       # défaut
            self.assertTrue(s.velocity_filter_enabled)
            self.assertEqual(s.velocity_mcap_usd, 6000.0)
        finally:
            for k in ("RUG_BUNDLE_MAX", "RUG_FEES_MIN_SOL", "RUG_SEEN_BEFORE_MIN"):
                os.environ.pop(k, None)
            importlib.reload(cfg)


class TestGetattrSettingsCoverage(unittest.TestCase):
    def test_every_getattr_on_settings_exists_as_field(self):
        # RÉGRESSION (bug RUG_* 07/12) : un getattr(s, "x", défaut) sur un champ INEXISTANT
        # de Settings retournait silencieusement le défaut -> le .env était ignoré.
        # Tout nom lu via getattr sur l'objet settings DOIT être un champ dataclass de Settings.
        import dataclasses
        import re
        from memebot.config import Settings
        fields = {f.name for f in dataclasses.fields(Settings)}
        pkg = Path(__file__).resolve().parent.parent / "memebot"
        pat = re.compile(r"""getattr\((?:self\.s|s|settings),\s*["']([a-z_0-9]+)["']""")
        used = set()
        for py in sorted(pkg.rglob("*.py")):
            used.update(pat.findall(py.read_text(encoding="utf-8")))
        missing = used - fields
        self.assertTrue(used, "le scan n'a rien trouvé (pattern cassé ?)")
        self.assertEqual(missing, set(),
                         f"getattr sur Settings sans champ correspondant : {sorted(missing)}")
