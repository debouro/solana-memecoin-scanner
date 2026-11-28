"""Formatage des alertes PAPER (aucun ordre n'est jamais passé)."""


def build_alert(mint: str, signal_details: dict, *, verdict, allow_unvalidated: bool):
    """Retourne le message d'alerte, ou None si les alertes sont verrouillées.

    Tant que le verdict n'est pas « confirmé », aucune alerte n'est envoyée ;
    si allow_unvalidated est vrai, le message porte la mention « NON VALIDÉ ».
    """
    if verdict != "confirmé":
        if not allow_unvalidated:
            return None
        prefix = "⚠️ NON VALIDÉ (aucun signal confirmé à ce jour) — "
    else:
        prefix = ""
    lines = [f"{prefix}Alerte PAPER (aucun ordre passé) : {mint}"]
    for key in sorted(signal_details):
        value = signal_details[key]
        if value is not None:
            lines.append(f"- {key}: {value}")
    lines.append("Ce message n'est pas un conseil financier.")
    return "\n".join(lines)
