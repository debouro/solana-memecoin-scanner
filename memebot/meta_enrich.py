"""Enrichissement HORS LIGNE des métadonnées IPFS des coins (commande CLI `enrich-meta`).

Ne tourne PAS dans le collecteur : à lancer à la main après la collecte (ex: J+14), sur la base
collectée. La métadonnée IPFS d'un coin est immutable (fixée à la création) : la lire après coup
ne crée aucun biais temporel ni lookahead (elle était dispo avant la décision à 12k$).

Donnée manquante = NULL (jamais 0) : un coin sans metadata_uri ou sans meta lue reste absent
de coin_meta, et `profile` le traite comme "inconnu", pas comme "sans réseau social".
"""

import json
import time

from . import db
from .sources.ipfs import extract_cid

META_FIELDS = ("twitter", "telegram", "website", "description")


def coin_uri(conn, mint: str):
    row = conn.execute("SELECT social_json FROM coins WHERE mint=?", (mint,)).fetchone()
    if not row or not row[0]:
        return None
    try:
        return json.loads(row[0]).get("uri")
    except (ValueError, AttributeError):
        return None


def enrich_coins(conn, ipfs, *, limit: int = 5000, sleep_s: float = 0.2, journal=None, log=print) -> dict:
    """Lit les métadonnées IPFS des coins qui n'en ont pas encore (table coin_meta).

    - ne touche qu'aux coins dont social_json contient une uri IPFS (les autres restent NULL)
    - idempotent (INSERT OR REPLACE sur mint) : on peut relancer sans doublon
    - poli avec les gateways : sleep_s entre chaque appel
    """
    db.init_db(conn)  # s'assure que coin_meta existe (idempotent, aussi sur les vieilles bases)
    rows = conn.execute(
        "SELECT c.mint FROM coins c LEFT JOIN coin_meta m ON m.mint = c.mint "
        "WHERE m.mint IS NULL AND c.social_json LIKE '%uri%' "
        "ORDER BY c.created_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    n_ok = n_err = n_skip = 0
    for (mint,) in rows:
        uri = coin_uri(conn, mint)
        if not uri or not extract_cid(uri):
            n_skip += 1
            continue  # pas de CID exploitable -> reste NULL, on ne marque rien
        try:
            meta = ipfs.fetch_json(uri)
        except Exception as exc:
            n_err += 1
            if journal:
                journal.append({"type": "meta_error", "mint": mint, "error": str(exc), "ts": time.time()})
            continue
        if not isinstance(meta, dict):
            n_skip += 1
            continue
        conn.execute(
            "INSERT OR REPLACE INTO coin_meta"
            "(mint, twitter, telegram, website, description, raw_json, source, fetched_ts) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (mint, meta.get("twitter"), meta.get("telegram"), meta.get("website"),
             meta.get("description"), json.dumps(meta, ensure_ascii=False)[:4000], uri, time.time()),
        )
        conn.commit()
        n_ok += 1
        if journal:
            journal.append({"type": "meta_fetched", "mint": mint, "ts": time.time()})
        if sleep_s:
            time.sleep(sleep_s)
    if journal:
        journal.append({"type": "meta_enrich_summary", "ok": n_ok, "errors": n_err,
                        "skipped": n_skip, "candidates": len(rows), "ts": time.time()})
    log(f"enrich-meta : {n_ok} métadonnées OK, {n_err} erreurs, {n_skip} sans CID/JSON, "
        f"{len(rows)} candidats (limite {limit})")
    return {"ok": n_ok, "errors": n_err, "skipped": n_skip, "candidates": len(rows)}
