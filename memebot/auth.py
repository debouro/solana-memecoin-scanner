"""Propriétaire unique : le premier chat à envoyer /start est enregistré dans la base."""

from . import db


def get_or_register_owner(conn, chat_id: int) -> bool:
    """Retourne True si ce chat est (ou devient) le propriétaire du bot."""
    current = db.get_meta(conn, "owner_chat_id")
    if current is None:
        db.set_meta(conn, "owner_chat_id", chat_id)
        return True
    return int(current) == int(chat_id)


def get_or_register_owner_user(conn, user_id: int) -> bool:
    """Même idée que get_or_register_owner mais par USER id (utile dans les groupes :
    le callback vient du groupe, l'auteur est query.from_user)."""
    current = db.get_meta(conn, "owner_user_id")
    if current is None:
        db.set_meta(conn, "owner_user_id", user_id)
        return True
    return int(current) == int(user_id)
