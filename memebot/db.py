"""Stockage SQLite. Règle générale : une donnée absente est enregistrée comme vide (NULL), jamais comme zéro."""

import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS coins (
    mint TEXT PRIMARY KEY,
    name TEXT,
    symbol TEXT,
    creator TEXT,
    created_at REAL,
    curve_type TEXT,
    social_json TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    migrated_at REAL,
    source TEXT,
    discovered_late INTEGER NOT NULL DEFAULT 0,
    dev_initial_buy_sol REAL,
    dev_initial_buy_tokens REAL
);
CREATE TABLE IF NOT EXISTS trades (
    signature TEXT NOT NULL,
    mint TEXT NOT NULL,
    ts REAL NOT NULL,
    side TEXT,
    sol_amount REAL,
    token_amount REAL,
    trader TEXT,
    is_creator INTEGER NOT NULL DEFAULT 0,
    is_bundle INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (signature, mint)
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mint TEXT NOT NULL,
    ts REAL NOT NULL,
    trigger TEXT NOT NULL,
    mcap_usd REAL,
    price_usd REAL,
    holders INTEGER,
    top10_weight REAL,
    creator_share REAL,
    curve_progress REAL,
    fees_paid_sol REAL,
    dust_wallet_pct REAL,
    mint_auth TEXT,
    freeze_auth TEXT,
    enrich_ok INTEGER,
    top10_weight_chain REAL,
    creator_share_chain REAL,
    fresh_holdings_pct REAL,
    unique_buyers INT,
    buy_count INT,
    sniper_buys INT,
    creator_prior_launches INT,
    seen_before_count INT,
    creator_rug_history INT,
    velocity_usd_min REAL,
    time_to_threshold_s REAL,
    holders_chain INT,
    dev_sold_pct REAL,
    rugcheck_score INT,
    rugcheck_risks TEXT
);
CREATE TABLE IF NOT EXISTS gaps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mint TEXT NOT NULL,
    start_ts REAL NOT NULL,
    end_ts REAL NOT NULL,
    kind TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS post_migration_prices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mint TEXT NOT NULL,
    ts REAL NOT NULL,
    offset_label TEXT NOT NULL,
    price_usd REAL,
    liquidity_usd REAL,
    volume_usd REAL
);
CREATE TABLE IF NOT EXISTS labels (
    mint TEXT PRIMARY KEY,
    t_decision REAL NOT NULL,
    label TEXT NOT NULL,
    entry_price_usd REAL,
    exit_price_usd REAL,
    exit_ts REAL,
    pnl_pct REAL
);
CREATE TABLE IF NOT EXISTS rug_eval (
    mint TEXT NOT NULL,
    tier TEXT NOT NULL,          -- ex: mcap_12000 ; une ligne par (coin, palier évalué)
    t_decision REAL NOT NULL,
    dd_15m REAL,
    creator_pos REAL,
    creator_sold_10m REAL,
    rug_true INTEGER NOT NULL,
    PRIMARY KEY (mint, tier)
);
CREATE TABLE IF NOT EXISTS signals (
    mint TEXT NOT NULL,
    as_of REAL NOT NULL,
    name TEXT NOT NULL,
    value REAL,
    PRIMARY KEY (mint, as_of, name)
);
CREATE TABLE IF NOT EXISTS verdicts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    computed_at REAL NOT NULL,
    verdict TEXT NOT NULL,
    details_json TEXT
);
CREATE TABLE IF NOT EXISTS watch_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    mint TEXT NOT NULL,
    threshold_usd REAL NOT NULL,
    created_at REAL NOT NULL,
    fired_at REAL,
    active INTEGER NOT NULL DEFAULT 1,
    direction TEXT NOT NULL DEFAULT 'up'
);
CREATE TABLE IF NOT EXISTS coin_meta (
    mint TEXT PRIMARY KEY,
    twitter TEXT,
    telegram TEXT,
    website TEXT,
    description TEXT,
    raw_json TEXT,
    source TEXT,
    fetched_ts REAL
);
CREATE TABLE IF NOT EXISTS coin_sigs (
    signature TEXT NOT NULL,
    mint TEXT NOT NULL,
    slot INTEGER,
    first_seen_ts REAL NOT NULL,
    PRIMARY KEY (signature, mint)
);
CREATE INDEX IF NOT EXISTS idx_trades_mint_ts ON trades(mint, ts);
CREATE INDEX IF NOT EXISTS idx_snapshots_mint_trigger ON snapshots(mint, trigger);
CREATE INDEX IF NOT EXISTS idx_gaps_mint ON gaps(mint);
CREATE INDEX IF NOT EXISTS idx_coin_sigs_mint_slot ON coin_sigs(mint, slot);
CREATE TABLE IF NOT EXISTS rug_labels (
    mint TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    verdict TEXT NOT NULL,          -- 'rug' | 'pas_rug' (clic humain certain à t0)
    ts REAL NOT NULL,
    PRIMARY KEY (mint, chat_id)
);
"""


def has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def connect(path: str | Path, init: bool = True) -> sqlite3.Connection:
    # check_same_thread=False : la boucle de backfill trades tourne en thread (asyncio.to_thread) ;
    # sqlite3 est compilé en mode sérialisé (threadsafety=3), la connexion reste sûre en WAL
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")  # 30 s :évite "database is locked" sous charge multi-threads
    if init:
        init_db(conn)
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """Ajoute les colonnes manquantes sur les bases créées avant leur introduction."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(watch_alerts)").fetchall()}
    if "direction" not in cols:
        conn.execute("ALTER TABLE watch_alerts ADD COLUMN direction TEXT NOT NULL DEFAULT 'up'")
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "snapshots" in tables:
        snap_cols = {r[1] for r in conn.execute("PRAGMA table_info(snapshots)").fetchall()}
        for col, decl in (("fees_paid_sol", "REAL"), ("dust_wallet_pct", "REAL"),
                          ("mint_auth", "TEXT"), ("freeze_auth", "TEXT"),
                          ("enrich_ok", "INTEGER"),
                          ("top10_weight_chain", "REAL"), ("creator_share_chain", "REAL"),
                          ("fresh_holdings_pct", "REAL"), ("unique_buyers", "INTEGER"),
                          ("buy_count", "INTEGER"), ("sniper_buys", "INTEGER"),
                          ("creator_prior_launches", "INTEGER"),
                          ("seen_before_count", "INTEGER"),
                          ("creator_rug_history", "INTEGER"),
                          ("velocity_usd_min", "REAL"),
                          ("time_to_threshold_s", "REAL"),
                          ("holders_chain", "INTEGER"),
                          ("dev_sold_pct", "REAL"),
                          ("rugcheck_score", "INTEGER"),
                          ("rugcheck_risks", "TEXT")):
            if col not in snap_cols:
                conn.execute(f"ALTER TABLE snapshots ADD COLUMN {col} {decl}")
    if "coins" in tables:
        coin_cols = {r[1] for r in conn.execute("PRAGMA table_info(coins)").fetchall()}
        for col, decl in (("source", "TEXT"), ("discovered_late", "INTEGER NOT NULL DEFAULT 0"),
                          ("dev_initial_buy_sol", "REAL"), ("dev_initial_buy_tokens", "REAL")):
            if col not in coin_cols:
                conn.execute(f"ALTER TABLE coins ADD COLUMN {col} {decl}")
    if "rug_eval" in tables:
        re_cols = {r[1] for r in conn.execute("PRAGMA table_info(rug_eval)").fetchall()}
        if "tier" not in re_cols:
            # table purement dérivée (recalculée par eval-rugs) : on la recrée avec le nouveau schéma
            conn.execute("DROP TABLE rug_eval")
            conn.execute(
                "CREATE TABLE rug_eval (mint TEXT NOT NULL, tier TEXT NOT NULL, t_decision REAL NOT NULL, "
                "dd_15m REAL, creator_pos REAL, creator_sold_10m REAL, rug_true INTEGER NOT NULL, "
                "PRIMARY KEY (mint, tier))"
            )


def set_meta(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, None if value is None else str(value)),
    )
    conn.commit()


def get_meta(conn: sqlite3.Connection, key: str):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return None if row is None else row[0]


def insert_coin(conn, mint, name, symbol, creator, created_at, curve_type=None, social=None,
                source="ws_new_token", discovered_late=0, dev_initial_buy_sol=None,
                dev_initial_buy_tokens=None) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO coins(mint, name, symbol, creator, created_at, curve_type, social_json, "
        "source, discovered_late, dev_initial_buy_sol, dev_initial_buy_tokens) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            mint,
            name,
            symbol,
            creator,
            created_at,
            curve_type,
            json.dumps(social, ensure_ascii=False) if social is not None else None,
            source,
            int(bool(discovered_late)),
            dev_initial_buy_sol,
            dev_initial_buy_tokens,
        ),
    )
    conn.commit()


def insert_trade(conn, *, signature, mint, ts, side, sol_amount, token_amount, trader, is_creator=0, is_bundle=0, commit: bool = True) -> bool:
    """Retourne True si la ligne est insérée, False si c'est un doublon (dédup par signature).
    commit=False permet de grouper les commits (flux WS à haut débit : 1 commit par lot)."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO trades(signature, mint, ts, side, sol_amount, token_amount, trader, is_creator, is_bundle) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (signature, mint, ts, side, sol_amount, token_amount, trader, int(is_creator), int(is_bundle)),
    )
    if commit:
        conn.commit()
    return cur.rowcount > 0


def insert_coin_sig(conn, *, signature, mint, slot, ts, commit: bool = True) -> bool:
    """Signature vue via les logs WS du programme (logsSubscribe mentions=[courbe]).
    Idempotente (INSERT OR IGNORE). Retourne True si nouvelle signature."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO coin_sigs(signature, mint, slot, first_seen_ts) VALUES (?, ?, ?, ?)",
        (signature, mint, slot, ts),
    )
    if commit:
        conn.commit()
    return cur.rowcount > 0


def get_unprocessed_coin_sigs(conn, mint: str, limit: int = 100) -> list:
    """Signatures vues en logs mais pas encore traduites en trades (getTransaction pas encore
    fait) -> historique complet à t0 pour la décision 12k$."""
    return [
        r[0]
        for r in conn.execute(
            "SELECT cs.signature FROM coin_sigs cs WHERE cs.mint=? "
            "AND NOT EXISTS (SELECT 1 FROM trades t WHERE t.signature=cs.signature AND t.mint=cs.mint) "
            "ORDER BY cs.slot ASC LIMIT ?",
            (mint, limit),
        ).fetchall()
    ]


def update_trade_flags(conn, *, signature, is_creator=None, is_bundle=None) -> None:
    """Complète les flags d'un trade déjà inséré (INSERT OR IGNORE ne met pas à jour).

    Sert au cas où le flux WS a inséré la signature en premier sans flags : quand le
    backfill RPC parse la transaction, on réécrit is_creator/is_bundle (upsert)."""
    sets, vals = [], []
    if is_creator is not None:
        sets.append("is_creator=?")
        vals.append(int(is_creator))
    if is_bundle is not None:
        sets.append("is_bundle=?")
        vals.append(int(is_bundle))
    if sets:
        conn.execute(
            f"UPDATE trades SET {', '.join(sets)} WHERE signature=?", (*vals, signature)
        )


def insert_snapshot(conn, *, mint, ts, trigger, mcap_usd, price_usd, holders, top10_weight, creator_share, curve_progress=None, fees_paid_sol=None, dust_wallet_pct=None, mint_auth=None, freeze_auth=None, enrich_ok=None, top10_weight_chain=None, creator_share_chain=None, fresh_holdings_pct=None, unique_buyers=None, buy_count=None, sniper_buys=None, creator_prior_launches=None, seen_before_count=None, creator_rug_history=None,
                velocity_usd_min=None, time_to_threshold_s=None, holders_chain=None,
                dev_sold_pct=None, rugcheck_score=None, rugcheck_risks=None) -> None:
    # Convention auth : pubkey (base58) si l'autorité est active, "" si révoquée, None si inconnu.
    conn.execute(
        "INSERT INTO snapshots(mint, ts, trigger, mcap_usd, price_usd, holders, top10_weight, creator_share, curve_progress, fees_paid_sol, dust_wallet_pct, mint_auth, freeze_auth, enrich_ok, top10_weight_chain, creator_share_chain, fresh_holdings_pct, unique_buyers, buy_count, sniper_buys, creator_prior_launches, seen_before_count, creator_rug_history, velocity_usd_min, time_to_threshold_s, holders_chain, dev_sold_pct, rugcheck_score, rugcheck_risks) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (mint, ts, trigger, mcap_usd, price_usd, holders, top10_weight, creator_share, curve_progress, fees_paid_sol, dust_wallet_pct, mint_auth, freeze_auth, enrich_ok, top10_weight_chain, creator_share_chain, fresh_holdings_pct, unique_buyers, buy_count, sniper_buys, creator_prior_launches, seen_before_count, creator_rug_history, velocity_usd_min, time_to_threshold_s, holders_chain, dev_sold_pct, rugcheck_score, rugcheck_risks),
    )
    conn.commit()


def gap_overlaps(conn, mint, start_ts, end_ts) -> bool:
    """True si un trou enregistré chevauche la fenêtre [start_ts, end_ts] pour ce coin."""
    row = conn.execute(
        "SELECT 1 FROM gaps WHERE mint=? AND start_ts < ? AND end_ts > ? LIMIT 1",
        (mint, end_ts, start_ts),
    ).fetchone()
    return row is not None


def last_activity_ts(conn):
    """Dernier timestamp d'activité connu (snapshots, trades, prix post-migration), ou None."""
    row = conn.execute("""
        SELECT MAX(ts) FROM (
            SELECT MAX(ts) AS ts FROM snapshots
            UNION ALL SELECT MAX(ts) FROM trades
            UNION ALL SELECT MAX(ts) FROM post_migration_prices
        )
    """).fetchone()
    return row[0] if row else None


def add_gap(conn, *, mint, start_ts, end_ts, kind) -> None:
    conn.execute(
        "INSERT INTO gaps(mint, start_ts, end_ts, kind) VALUES (?, ?, ?, ?)",
        (mint, start_ts, end_ts, kind),
    )
    conn.commit()


def set_status(conn, mint, status) -> None:
    """Statut libre : 'active', 'migrated', 'dead' (filtre vélocité), 'rug' (filtre anti-rug)."""
    conn.execute("UPDATE coins SET status=? WHERE mint=?", (status, mint))
    conn.commit()


def mark_migrated(conn, mint, migrated_at) -> None:
    # Ne JAMAIS écraser 'rug' (ou 'out') : un coin flaggé rug à 12k$ qui migre ensuite
    # doit rester exclu des labels (analyze exclut status IN ('out','rug')).
    conn.execute(
        "UPDATE coins SET status='migrated', migrated_at=? WHERE mint=? AND status='active'",
        (migrated_at, mint),
    )
    conn.commit()


def unmark_migrated(conn, mint) -> None:
    """Annule une migration (fausse positive, ex. erreurs RPC lues comme 'compte absent')."""
    conn.execute("UPDATE coins SET status='active', migrated_at=NULL WHERE mint=?", (mint,))
    conn.commit()


def set_curve_type(conn, mint, curve_type) -> None:
    """Enregistre le type de courbe une seule fois (standard prouvée / mayhem / unknown)."""
    conn.execute(
        "UPDATE coins SET curve_type=? WHERE mint=? AND (curve_type IS NULL OR curve_type='unknown')",
        (curve_type, mint),
    )
    conn.commit()


def insert_post_migration_price(conn, *, mint, ts, offset_label, price_usd, liquidity_usd, volume_usd) -> None:
    conn.execute(
        "INSERT INTO post_migration_prices(mint, ts, offset_label, price_usd, liquidity_usd, volume_usd) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (mint, ts, offset_label, price_usd, liquidity_usd, volume_usd),
    )
    conn.commit()


def insert_label(conn, *, mint, t_decision, label, entry_price_usd, exit_price_usd, exit_ts, pnl_pct) -> None:
    conn.execute(
        "INSERT INTO labels(mint, t_decision, label, entry_price_usd, exit_price_usd, exit_ts, pnl_pct) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(mint) DO UPDATE SET t_decision=excluded.t_decision, label=excluded.label, "
        "entry_price_usd=excluded.entry_price_usd, exit_price_usd=excluded.exit_price_usd, "
        "exit_ts=excluded.exit_ts, pnl_pct=excluded.pnl_pct",
        (mint, t_decision, label, entry_price_usd, exit_price_usd, exit_ts, pnl_pct),
    )
    conn.commit()


def insert_signal(conn, mint, as_of, name, value) -> None:
    conn.execute(
        "INSERT INTO signals(mint, as_of, name, value) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(mint, as_of, name) DO UPDATE SET value=excluded.value",
        (mint, as_of, name, value),
    )
    conn.commit()


def insert_verdict(conn, computed_at, verdict, details) -> int:
    cur = conn.execute(
        "INSERT INTO verdicts(computed_at, verdict, details_json) VALUES (?, ?, ?)",
        (computed_at, verdict, json.dumps(details, ensure_ascii=False)),
    )
    conn.commit()
    return cur.lastrowid


def latest_verdict(conn):
    row = conn.execute(
        "SELECT computed_at, verdict, details_json FROM verdicts ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    return {"computed_at": row[0], "verdict": row[1], "details": json.loads(row[2])}


def add_watch_alert(conn, chat_id, mint, threshold_usd, created_at, direction="up") -> int:
    if direction not in ("up", "down"):
        raise ValueError(f"direction invalide: {direction}")
    cur = conn.execute(
        "INSERT INTO watch_alerts(chat_id, mint, threshold_usd, created_at, direction) VALUES (?, ?, ?, ?, ?)",
        (int(chat_id), mint, threshold_usd, created_at, direction),
    )
    conn.commit()
    return cur.lastrowid


def due_watch_alerts(conn, mint):
    """Alertes personnalisées actives et non déclenchées pour ce mint (le filtrage
    par direction/seuil se fait dans watch.is_due, au moment du polling)."""
    rows = conn.execute(
        "SELECT id, chat_id, mint, threshold_usd, created_at, direction FROM watch_alerts "
        "WHERE mint=? AND active=1 AND fired_at IS NULL ORDER BY threshold_usd",
        (mint,),
    ).fetchall()
    return [
        {"id": r[0], "chat_id": r[1], "mint": r[2], "threshold_usd": r[3],
         "created_at": r[4], "direction": r[5] or "up"}
        for r in rows
    ]


def mark_watch_fired(conn, alert_id, fired_at) -> None:
    conn.execute("UPDATE watch_alerts SET fired_at=?, active=0 WHERE id=?", (fired_at, alert_id))
    conn.commit()


def list_watch_alerts(conn, active_only=False):
    sql = "SELECT id, chat_id, mint, threshold_usd, created_at, fired_at, active, direction FROM watch_alerts"
    if active_only:
        sql += " WHERE active=1"
    sql += " ORDER BY id"
    return [
        {"id": r[0], "chat_id": r[1], "mint": r[2], "threshold_usd": r[3],
         "created_at": r[4], "fired_at": r[5], "active": r[6], "direction": r[7] or "up"}
        for r in conn.execute(sql).fetchall()
    ]


def counts(conn) -> dict:
    out = {}
    for table in ("coins", "trades", "snapshots", "gaps", "post_migration_prices", "labels", "signals", "verdicts"):
        out[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    return out


def insert_rug_label(conn: sqlite3.Connection, mint: str, chat_id: int, verdict: str, ts: float) -> None:
    """Label humain 'rug test' (boutons Telegram) : clic = certitude à t0."""
    conn.execute(
        "INSERT OR REPLACE INTO rug_labels(mint, chat_id, verdict, ts) VALUES (?,?,?,?)",
        (mint, chat_id, verdict, ts),
    )
    conn.commit()


def get_rug_labels(conn: sqlite3.Connection) -> dict:
    """{mint: verdict} — derniers labels humains (un clic = une certitude)."""
    return {m: v for m, v in conn.execute("SELECT mint, verdict FROM rug_labels").fetchall()}
