"""Garde-fou PAPER : le bot ne doit jamais passer d'ordre, ni détenir de wallet ou de clé."""


class PaperModeViolation(RuntimeError):
    """Levée si une tentative de désactiver le mode PAPER est détectée."""


def assert_paper_mode(settings) -> None:
    if not getattr(settings, "paper_only", False):
        raise PaperModeViolation(
            "Mode PAPER obligatoire : aucun ordre, aucun achat, aucun wallet, "
            "aucune clé privée. Le bot collecte et analyse uniquement."
        )
