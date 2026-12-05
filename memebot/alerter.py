"""Garde-fou des alertes : verrouillées tant que le verdict n'est pas « confirmé »."""

from . import db
from .alerts import format_alert


def should_alert(conn, settings):
    """Retourne (autorisé, statut). 'non validé' si ALLOW_UNVALIDATED_ALERTS=1, sinon verrouillé."""
    v = db.latest_verdict(conn)
    verdict = v["verdict"] if v else None
    if verdict == "confirmé":
        return True, "confirmé"
    if getattr(settings, "allow_unvalidated_alerts", False):
        return True, "non validé"
    return False, "verrouillé : verdict non confirmé"


def maybe_alert(conn, settings, mint, info, send):
    """Envoie l'alerte si autorisé. send = callable(mint, texte_html, boutons).

    Retourne le statut utilisé si l'alerte est partie, None si elle est verrouillée.
    """
    ok, status = should_alert(conn, settings)
    if not ok:
        return None
    text, buttons = format_alert(mint, info, status=status)
    send(mint, text, buttons)
    return status
