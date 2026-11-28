"""Propriétaire unique : le premier chat à envoyer /start est enregistré dans la base."""

from . import db


def get_or_register_owner(conn, chat_id: int) -> bool:
    """Retourne True si ce chat est (ou devient) le propriétaire du bot."""
    current = db.get_meta(conn, "owner_chat_id")
    if current is None:
        db.set_meta(conn, "owner_chat_id", chat_id)
        return True
    return int(current) == int(chat_id)
