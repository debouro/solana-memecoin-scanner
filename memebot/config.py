import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv(path=None) -> None:
    """Charge un fichier .env (lignes KEY=VALUE) dans os.environ.

    Le fichier .env est la source de vérité du projet : il ÉCRASE les variables héritées
    de l'environnement (sinon un export accidentel dans un shell se propagerait à tous les
    processus relancés par /maj et .env serait ignoré).
    Appelé automatiquement à l'import : le token n'est jamais écrit dans le code.
    """
    candidates = [path] if path is not None else [Path(".env"), Path(__file__).resolve().parent.parent / ".env"]
    for candidate in candidates:
        if candidate is not None and Path(candidate).is_file():
            # dans un même fichier, la DERNIÈRE occurrence d'une clé gagne (comme python-dotenv)
            values = {}
            for line in Path(candidate).read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip().strip('"').strip("'")
            for key, value in values.items():
                if key:
                    os.environ[key] = value
            return


_load_dotenv()


def _env_str(name: str, default: str = "") -> str:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return float(raw)


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return int(raw)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    """Configuration lue dans les variables d'environnement (fichier .env)."""

    telegram_bot_token: str = _env_str("TELEGRAM_BOT_TOKEN")
    # Garde-fou crédits Helius (1M/mo, cycle ex. 5 déc -> 5 janv) : plafond QUOTIDIEN de crédits
    # estimée (getTransaction=1, getSignaturesForAddress=10, getProgramAccounts=10, etc.).
    # Au-delà, on passe en mode éco : plus de getTransaction/getSignatures/getProgramAccounts
    # payants (les logs WS continuent de fournir les trades gratuitement).
    helius_daily_budget_credits: int = _env_int("HELIUS_DAILY_BUDGET", 28000)
    # plafond de getTransaction Helius à chaque décision 12k (1 crédit/tx)
    decision_tx_all: int = _env_int("DECISION_TX_ALL", 100)
    # Solana Tracker Data API (gratuit 2500 req/mo) : filet de découverte des nouveaux coins pump.fun
    solanatracker_api_key: str = _env_str("SOLANATRACKER_API_KEY", "")
    # Garde-fou budgétaire : on ne dépasse JAMAIS le quota mensuel.
    # backfill = 1 req/20 min (~2160/mo) -> réserve dédiée ; le reste sert aux appels
    # /tokens/{mint} de fallback à la décision (le risk inline du backfill est gratuit).
    solanatracker_monthly_budget: int = _env_int("SOLANATRACKER_MONTHLY_BUDGET", 2500)
    solanatracker_backfill_reserve: int = _env_int("SOLANATRACKER_BACKFILL_RESERVE", 2200)
    # TTL du cache de risk inline (sait que /tokens/latest tourne toutes les 20 min max)
    st_risk_cache_ttl_s: float = _env_float("ST_RISK_CACHE_TTL_S", 1800.0)
    # Supergroup Moonpool : alertes postées dans le sujet dédié (0 = désactivé -> privé owner)
    tg_group_id: int = _env_int("TG_GROUP_ID", 0)
    tg_alerts_topic_id: int = _env_int("TG_ALERTS_TOPIC_ID", 0)
    tg_rugtest_topic_id: int = _env_int("TG_RUGTEST_TOPIC_ID", 0)  # salon "rug test" (0 = off)
    database_path: str = _env_str("DATABASE_PATH", "memebot.db")
    journal_dir: str = _env_str("JOURNAL_DIR", "journal")
    stop_file: str = _env_str("STOP_FILE", "STOP")

    paper_only: bool = _env_bool("PAPER_ONLY", True)
    allow_unvalidated_alerts: bool = _env_bool("ALLOW_UNVALIDATED_ALERTS", False)

    solana_rpc_url: str = _env_str("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
    solana_rpc_urls: tuple = tuple(
        u.strip()
        for u in _env_str(
            "SOLANA_RPC_URLS",
            # endpoints publics sans clé : ankr/drpc renvoient 403/400 -> retirés (ralentissaient tout)
            "https://api.mainnet-beta.solana.com,https://solana-rpc.publicnode.com",
        ).split(",")
        if u.strip()
    )
    pumpportal_ws_url: str = _env_str("PUMPPORTAL_WS_URL", "wss://pumpportal.fun/api/data")
    pumpfun_api_urls: tuple = tuple(
        u.strip()
        for u in _env_str(
            "PUMPFUN_API_URLS",
            # failover : si l'un renvoie 530/502 (incident ou blocage IP datacenter), on essaie le suivant
            "https://frontend-api.pump.fun,https://frontend-api-v3.pump.fun",
        ).split(",")
        if u.strip()
    )
    # Backfill HTTP des nouveaux coins via l'API frontend de pump.fun : rattrape les créations
    # manquées pendant une panne du WS PumpPortal. DÉSACTIVÉ par défaut depuis déc. 2026 :
    # l'API frontend pump.fun est morte (530/404) depuis +1 semaine, le filet Solana Tracker
    # fait le discovery à la place. NEW_TOKEN_BACKFILL=1 pour réactiver (test périodique).
    new_token_backfill_enabled: bool = _env_bool("NEW_TOKEN_BACKFILL", False)
    new_token_backfill_interval_s: float = _env_float("NEW_TOKEN_BACKFILL_INTERVAL_S", 60.0)
    new_token_backfill_window_s: float = _env_float("NEW_TOKEN_BACKFILL_WINDOW_S", 7200.0)
    new_token_backfill_limit: int = _env_int("NEW_TOKEN_BACKFILL_LIMIT", 100)
    new_token_backfill_max_pages: int = _env_int("NEW_TOKEN_BACKFILL_MAX_PAGES", 10)
    # Filet de secours DexScreener (tokens boostés) si l'API pump.fun est bloquée pour notre IP
    new_token_backfill_boosts: bool = _env_bool("NEW_TOKEN_BACKFILL_BOOSTS", True)
    new_token_backfill_boosts_limit: int = _env_int("NEW_TOKEN_BACKFILL_BOOSTS_LIMIT", 25)
    # Enrichissement HORS LIGNE des métadonnées IPFS (commande enrich-meta, après la collecte).
    # ipfs.io/dweb.link sont sunsetés (service-worker only) -> gateways Pinata/Aleph/Filebase.
    ipfs_gateways: tuple = tuple(
        u.strip()
        for u in _env_str(
            "IPFS_GATEWAYS",
            "https://gateway.pinata.cloud,https://ipfs.aleph.cloud,https://ipfs.filebase.io",
        ).split(",")
        if u.strip()
    )
    meta_enrich_limit: int = _env_int("META_ENRICH_LIMIT", 5000)
    meta_enrich_sleep_s: float = _env_float("META_ENRICH_SLEEP_S", 0.2)
    dexscreener_base_url: str = _env_str("DEXSCREENER_BASE_URL", "https://api.dexscreener.com")
    coingecko_base_url: str = _env_str("COINGECKO_BASE_URL", "https://api.coingecko.com/api/v3")

    pumpfun_program_id: str = _env_str(
        "PUMPFUN_PROGRAM_ID", "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
    )

    poll_interval_s: float = _env_float("POLL_INTERVAL_S", 5.0)
    gap_threshold_s: float = _env_float("GAP_THRESHOLD_S", 60.0)
    # Alerte Telegram si un flux WS (tokens/trades) est muet depuis plus de ce délai
    ws_alert_down_s: float = _env_float("WS_ALERT_DOWN_S", 180.0)  # 180 s : le WS gratuit coupe souvent, on n'alerte que sur un vrai silence
    # Seuil d'alerte spécifique au flux trades (plus bavard/instable) ; défaut = WS_ALERT_DOWN_S
    ws_alert_down_trades_s: float = _env_float("WS_ALERT_DOWN_TRADES_S", 600.0)  # flux trades très instable côté PumpPortal : 10 min avant alerte
    # Alerte Telegram si l'API pump.fun (backfill HTTP) ne répond plus depuis ce délai
    api_alert_down_s: float = _env_float("API_ALERT_DOWN_S", 180.0)

    mcap_thresholds_usd: tuple = (12000.0, 15000.0, 20000.0)
    # Filtre fees au palier 25k : au franchissement, fees_paid_sol (on-chain, 1 crédit) est lu ;
    # si fees < max -> le coin passe en statut 'out' (plus suivi). 0 = désactivé, -1 = off pour le max.
    fees_filter_tier_usd: float = _env_float("FEES_FILTER_TIER_USD", 25000.0)
    fees_filter_max_sol: float = _env_float("FEES_FILTER_MAX_SOL", 10.0)
    snapshot_offsets_s: tuple = (60.0, 120.0, 300.0, 600.0, 1800.0)
    post_migration_offsets_s: tuple = (300.0, 900.0, 3600.0, 21600.0, 86400.0)
    dexscreener_max_addresses: int = 30

    entry_delay_s: float = _env_float("ENTRY_DELAY_S", 40.0)
    ticket_usd: float = _env_float("TICKET_USD", 47.50)
    slippage_pct: float = _env_float("SLIPPAGE_PCT", 10.0)
    fee_pct_per_leg: float = _env_float("FEE_PCT_PER_LEG", 1.25)
    win_pct: float = _env_float("WIN_PCT", 100.0)
    loss_pct: float = _env_float("LOSS_PCT", -50.0)
    label_window_s: float = _env_float("LABEL_WINDOW_S", 3600.0)

    min_coins_for_verdict: int = _env_int("MIN_COINS_FOR_VERDICT", 100)
    min_winners_for_verdict: int = _env_int("MIN_WINNERS_FOR_VERDICT", 10)
    min_alerts_for_verdict: int = _env_int("MIN_ALERTS_FOR_VERDICT", 10)
    lift_min: float = _env_float("LIFT_MIN", 2.0)

    # Filtre de vélocité (collecte 2) — champs EXPLICITES : sans eux, getattr(s, ...) dans
    # collector.py/rug.py retombait toujours sur la valeur par défaut du code et le .env
    # était ignoré (bug trouvé le 07/12 : le recalibrage RUG_* n'était jamais appliqué).
    velocity_filter_enabled: bool = _env_bool("VELOCITY_FILTER_ENABLED", True)
    velocity_mcap_usd: float = _env_float("VELOCITY_MCAP_USD", 6000.0)
    velocity_window_s: float = _env_float("VELOCITY_WINDOW_S", 300.0)
    # Rug-check au franchissement du 1er seuil (12k$) -> status='rug'
    rug_creator_share_max: float = _env_float("RUG_CREATOR_SHARE_MAX", 0.25)
    rug_top10_max: float = _env_float("RUG_TOP10_MAX", 0.55)
    rug_fees_min_sol: float = _env_float("RUG_FEES_MIN_SOL", 2.0)
    rug_dust_wallet_max: float = _env_float("RUG_DUST_WALLET_MAX", 0.5)
    rug_fresh_holdings_max: float = _env_float("RUG_FRESH_HOLDINGS_MAX", 0.9)
    rug_bundle_max: int = _env_int("RUG_BUNDLE_MAX", 0)  # -1 = règle bundle désactivée (recalibrage 07/12 : AUC 0,29)
    rug_seen_before_min: int = _env_int("RUG_SEEN_BEFORE_MIN", 2)  # 9999 = désactivé (lift 0,65)
    rug_creator_rug_hist_min: int = _env_int("RUG_CREATOR_RUG_HIST_MIN", 1)  # gardé actif (lift 1,47)
    # Règles "bloc de lancement" (own, off par défaut) + seuils du mode HYBRID (collecte 3) :
    # hybrid = auth + same_slot + time_to_thr + fresh(15 %) ; règles bruyantes (dust,
    # creator_rug_hist, seen_before, top10, creator_share, fees, bundle) y sont désactivées.
    rug_dev_sold_min: float = _env_float("RUG_DEV_SOLD_MIN", -1.0)  # -1 = off (own mode)
    # Seuils >= : -1 = OFF (9999 ne marche plus : les compteurs dépassent 9999 avec les logs)
    rug_same_slot_min: int = _env_int("RUG_SAME_SLOT_MIN", -1)
    rug_time_to_thr_max_s: float = _env_float("RUG_TIME_TO_THR_MAX_S", -1.0)  # -1 = off
    rug_launch_burst_min: int = _env_int("RUG_LAUNCH_BURST_MIN", -1)
    rug_launch_block_share_min: float = _env_float("RUG_LAUNCH_BLOCK_SHARE_MIN", -1.0)
    # Seuils du mode HYBRID (collecte 3). eval 07/12 (371 coins, 58 rugs, base 15,6 %) :
    # same_slot>=2 -> lift 2,74 IC 1,17-2,10, rug%rest 0 % (n=21) ; launch_burst>=5 -> rug%rest 8,7 % ;
    # seen_before>=1 -> lift 1,38 IC 1,09-1,71 ; fresh>=15 % -> lift 0,83 (ANTI-prédictif sur données
    # partielles -> désactivé par défaut, à réévaluer avec les logs complets de la collecte 3)
    # same_slot>=2 cassé par l'échelle des logs complets (x86 sur coins sains, 9 faux flags
    # live 08/12) -> OFF en attendant le recalibrage J+3-5 (version relative same_slot_share)
    rug_hybrid_same_slot_min: int = _env_int("RUG_HYBRID_SAME_SLOT_MIN", -1)
    rug_hybrid_launch_burst_min: int = _env_int("RUG_HYBRID_LAUNCH_BURST_MIN", -1)
    rug_hybrid_launch_block_share_min: float = _env_float("RUG_HYBRID_LAUNCH_BLOCK_SHARE_MIN", -1.0)
    # seen_before OFF en hybrid : 2 faux flags live sur des bangers (x1 puis x5, 08/12).
    rug_hybrid_seen_before_min: int = _env_int("RUG_HYBRID_SEEN_BEFORE_MIN", 9999)
    rug_hybrid_fresh_max: float = _env_float("RUG_HYBRID_FRESH_MAX", 2.0)  # 2.0 = off (lift 0,83)
    # dev_sold>=50% activé en hybrid : seule règle avec lift 1,20 et IC95 1,05-1,28 (eval 09/12, 230 coins)
    rug_hybrid_dev_sold_min: float = _env_float("RUG_HYBRID_DEV_SOLD_MIN", 50.0)
    rug_hybrid_time_to_thr_max_s: float = _env_float("RUG_HYBRID_TIME_TO_THR_MAX_S", -1.0)  # off (IC 0,89-1,42)
    # Mode de décision rug à 12k$ : "own" = nos règles is_rug ; "rugcheck" = verdict RugCheck
    # (score >= RUGCHECK_RUG_SCORE -> rug). PAS de fallback en mode rugcheck : si RugCheck est
    # indisponible (score None) -> pas de flag (journal 'rugcheck_unavailable'). Revenir à nos
    # règles : RUG_MODE=own.
    rug_mode: str = _env_str("RUG_MODE", "own")
    rugcheck_rug_score: int = _env_int("RUGCHECK_RUG_SCORE", 50)
    # Affichage Profil A : le dev a vendu > DEV_SOLD_MAX_PCT % de son achat initial -> ❌
    dev_sold_max_pct: float = _env_float("DEV_SOLD_MAX_PCT", 50.0)

    # Collecte 3 : ingestion logs WS par coin (logsSubscribe mentions=[courbe], 1 connexion,
    # 0 crédit DAS) -> signatures temps réel (table coin_sigs), historique complet à t0.
    # Désactivé par défaut : activer avec LOGS_WS_ENABLED=1 au lancement de la collecte 3.
    logs_ws_enabled: bool = _env_bool("LOGS_WS_ENABLED", False)
    logs_ws_max_subs: int = _env_int("LOGS_WS_MAX_SUBS", 500)  # 200 -> 500 : couvrir plus de coins (moins de trous de logs)

    journal_keep_days: int = _env_int("JOURNAL_KEEP_DAYS", 60)
    journal_max_mb: int = _env_int("JOURNAL_MAX_MB", 12000)

    request_timeout_s: float = _env_float("REQUEST_TIMEOUT_S", 15.0)

    @classmethod
    def from_env(cls) -> "Settings":
        return cls()
