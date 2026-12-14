"""Collecteur : enregistre la vie de chaque nouveau coin pump.fun, sans jamais décider d'acheter.

Arrêt propre : créer un fichier STOP. Une seule instance par machine (verrou).
"""

import asyncio
import json
import os
import time
from collections import deque
from pathlib import Path

from . import alerter, bonding, db, holders, txparse, watch
from .paper_guard import assert_paper_mode
from .sources.pumpfun_api import coin_to_event
from .tracker import CoinTracker, GapDetector


class InstanceLock:
    def __init__(self, path: str):
        self.path = Path(path)

    def acquire(self) -> bool:
        if self.path.exists():
            try:
                pid = int(self.path.read_text().strip())
            except ValueError:
                pid = None
            alive = False
            if pid is not None:
                try:
                    os.kill(pid, 0)
                    alive = True
                except ProcessLookupError:
                    alive = False
                except PermissionError:
                    alive = True
            if alive:
                return False
            self.path.unlink(missing_ok=True)  # verrou périmé (processus mort) : on le remplace
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return True
        except FileExistsError:
            return False

    def release(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


def next_backoff(current: float, max_backoff: float = 60.0) -> float:
    """Backoff exponentiel pour la reconnexion WebSocket."""
    return min(current * 2, max_backoff)


def route_event(event: dict):
    """Classe un événement PumpPortal : 'migration', 'new_token', 'trade' ou None.

    Un événement de création contient signature + mint + name + txType='create' :
    il ne faut PAS le confondre avec un trade.
    """
    tx_type = str(event.get("txType", "")).lower()
    if "migrat" in tx_type:
        return "migration"
    # Les VRAIS événements trade PumpPortal (subscribeTrade) portent txType buy/sell
    # MAIS AUSSI name/symbol/uri (métadonnées du token) -> il faut tester txType AVANT
    # le couple (mint, name), sinon tout trade est pris pour une création et jeté.
    if tx_type in ("buy", "sell"):
        return "trade"
    if tx_type == "create":
        return "new_token"
    # Repli sans txType : un trade porte solAmount/tokenAmount ; une création porte name.
    if event.get("solAmount") is not None or event.get("tokenAmount") is not None:
        return "trade"
    if event.get("mint") and event.get("name"):
        return "new_token"
    if event.get("signature") and event.get("mint"):
        return "trade"
    return None


def _rss_mb():
    """Mémoire RSS du processus en Mo (Linux), None sinon — sonde anti-OOM."""
    try:
        with open("/proc/self/status") as fh:
            for line in fh:
                if line.startswith("VmRSS"):
                    return int(line.split()[1]) / 1024.0
    except OSError:
        return None
    return None


def fetch_curves_robust(rpc, mints, on_error=None, batch: int = 100, sub: int = 10, max_workers: int = 8,
                        deadline_s: float = 25.0):
    """deadline_s : au-delà, on abandonne les retries (sinon des batchs en erreur en masse
    -> retries séquentiels x10 -> poll_active bloqué des heures, vu en live 09/12)."""
    import time as _t

    t0 = _t.time()
    """getMultipleAccounts par batchs de 100, appelés EN PARALLÈLE (moins de latence cumulée,
    donc des cycles plus courts et moins de risques de dépasser le seuil de trou).
    Si un batch échoue (429…), on le découpe en sous-batchs de 10.
    Retourne (out, failed) : out[mint] = bytes | None (None = compte absent),
    failed = ensemble des mints dont la lecture a ÉCHOUÉ (erreur RPC) — à ne JAMAIS confondre
    avec un compte absent (sinon fausse migration / faux trou)."""
    from concurrent.futures import ThreadPoolExecutor

    out = {}
    failed = set()
    chunks = [mints[i : i + batch] for i in range(0, len(mints), batch)]

    def work(chunk):
        try:
            return chunk, rpc.get_bonding_curves(chunk), None
        except Exception as exc:
            return chunk, None, exc

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(chunks)) or 1)) as ex:
        results = list(ex.map(work, chunks))
    for chunk, data, err in results:
        if err is None:
            out.update(data)
            continue
        if on_error:
            on_error(err)
        for j in range(0, len(chunk), sub):
            if _t.time() - t0 > deadline_s:
                failed.update(chunk[j:])  # deadline atteinte : on abandonne le reste du chunk
                break
            part = chunk[j : j + sub]
            try:
                out.update(rpc.get_bonding_curves(part))
            except Exception as exc2:
                if on_error:
                    on_error(exc2)
                failed.update(part)
    return out, failed


def backfill_curve_types(conn, rpc) -> dict:
    """Reclasse les coins dont le type de courbe est inconnu (collectés avant la preuve « standard »).

    Les comptes absents (courbe fermée, ex. migré) restent non classés : jamais deviné.
    """
    mints = [
        r[0]
        for r in conn.execute(
            "SELECT mint FROM coins WHERE curve_type IS NULL OR curve_type='unknown'"
        ).fetchall()
    ]
    errors = []
    curves, failed = fetch_curves_robust(rpc, mints, on_error=errors.append)
    out = {"a_traiter": len(mints), "standard": 0, "mayhem": 0, "unknown": 0,
           "sans_compte": 0, "erreurs_rpc": len(failed), "fausses_migrations_reparees": 0,
           "unknown_detail": {"supply_inconnue": 0, "produit_faux": 0, "parse_ko": 0}}
    for mint in mints:
        if mint in failed:
            continue  # erreur RPC : on ne conclut rien
        raw = curves.get(mint)
        if raw is None:
            out["sans_compte"] += 1
            continue
        try:
            bc = bonding.parse_bonding_curve(raw)
        except ValueError:
            bc = None
        if bc is None:
            ctype = "unknown"
            out["unknown_detail"]["parse_ko"] += 1
        else:
            ctype = bonding.classify_curve(bc)
            if ctype == "unknown":
                if bonding.curve_type(bc.token_total_supply) != "standard":
                    out["unknown_detail"]["supply_inconnue"] += 1
                else:
                    out["unknown_detail"]["produit_faux"] += 1
            if not bc.complete:
                # courbe présente et non clôturée : si le coin était marqué 'migrated' à cause
                # d'erreurs RPC, c'était une fausse migration -> on le restaure 'active'
                row = conn.execute("SELECT status FROM coins WHERE mint=?", (mint,)).fetchone()
                if row and row[0] == "migrated":
                    db.unmark_migrated(conn, mint)
                    out["fausses_migrations_reparees"] += 1
        db.set_curve_type(conn, mint, ctype)
        out[ctype] += 1
    return out


class Collector:
    def __init__(self, settings, conn, journal, pumpportal, rpc, dexscreener, coingecko, pumpfun_api=None):
        assert_paper_mode(settings)
        self.s = settings
        # plafond de getTransaction à la décision (crédits Helius) — env DECISION_TX_ALL
        self.DECISION_TX_ALL = int(getattr(settings, "decision_tx_all", 100))
        # Connexion SQLite PAR THREAD (WAL le permet) : la connexion partagée entre threads
        # causait des erreurs « cannot commit »/« another row available » en live 09/12.
        # La propriété `conn` retourne la connexion du thread courant (créée à la demande).
        import threading as _th
        self._tls = _th.local()
        self._db_path = conn.execute("PRAGMA database_list").fetchone()[2]
        # :memory: (tests) -> une seule connexion partagée ; fichier -> connexion par thread
        self._shared_conn = conn if (self._db_path in (":memory:", "") or "mode=memory" in self._db_path) else None
        self._tls.conn = conn  # thread principal
        self.journal = journal
        self.pumpportal = pumpportal
        self.rpc = rpc
        self.dexscreener = dexscreener
        self.coingecko = coingecko
        self.pumpfun_api = pumpfun_api  # backfill HTTP des nouveaux coins (panne WS PumpPortal)
        self.st_client = None
        st_key = getattr(settings, "solanatracker_api_key", "")
        if st_key:
            from .sources.solanatracker import SolanaTrackerClient
            self.st_client = SolanaTrackerClient(st_key, timeout_s=settings.request_timeout_s)
            self.st_client.on_request = self._st_count_request  # comptage budget mensuel (kind passé par le client)
        self._st_last = 0.0
        self._st_risk_cache = {}  # mint -> {"score":…, "flags": […], "ts":…} (risk inline gratuit)
        self._last_backfill_err_log = 0.0  # rate-limit du journal backfill_error (1/10 min max)
        # suivi des crédits Helius consommés (garde-fou budgétaire quotidien)
        self._usage_snapshot = {}
        self._helius_cr_last_log = 0.0
        self.trackers: dict = {}
        self.gap_detector = GapDetector(settings.gap_threshold_s)
        last_activity = db.last_activity_ts(conn)
        if last_activity is not None:
            # amorce le détecteur : un arrêt/redémarrage du process entre deux runs
            # sera détecté (et enregistré) au premier cycle, au lieu d'être invisible
            self.gap_detector.seed(last_activity)
        self._trade_cycle = 0
        self._sig_errs = {}  # mint -> nb d'erreurs getSignatures consécutives (stop après 3)
        self._poll_errs = {}  # mint -> nb d'erreurs poll consécutives (stop après 20)
        # process_coin tourne en threads (to_thread) : la connexion sqlite partagée n'est PAS
        # sûre en concurrent (erreurs « cannot commit », « another row available » vues en live)
        # -> on sérialise l'accès DB par un lock (la boucle asyncio reste non bloquée)
        self._cycle = 0
        self._curve_cycle = 0
        self._no_curve: dict = {}
        self._last_mcap: dict = {}  # dernière mcap connue par coin (pour prioriser le polling)
        self._mcap_hist: dict = {}  # mint -> deque[(ts, mcap_usd)] : tampon pour la vitesse (Montée)
        self._reached_velocity: set = set()  # mints ayant déjà atteint le seuil de vélocité (6k$)
        self._tracked_mints: set = set()  # coins suivis (filtre du flux WS trades)
        self._rss_last = 0.0
        self._usage_last = 0.0  # dernier journal rpc_usage
        self._sol_price = None
        self._sol_price_ts = 0.0
        self._stop = Path(settings.stop_file)
        self._ws_last_seen = {"tokens": None, "trades": None}  # None = aucun événement reçu pour l'instant
        self._started_at = time.time()
        self._ws_alerted = set()  # flux déjà signalé coupé (évite le spam)
        self._api_last_ok_ts = None  # dernière réponse JSON valide de l'API pump.fun
        self._api_alerted = False
        # Collecte 3 : logs WS par coin (0 crédit) — None si LOGS_WS_ENABLED=0
        self.logs_ws = None
        if getattr(settings, "logs_ws_enabled", False):
            from .sources.logs_ws import LogsSubscriber, curve_pda, ws_url_for
            helius = next((u for u in settings.solana_rpc_urls if "helius" in u), settings.solana_rpc_urls[0])
            self._curve_pda = lambda m: curve_pda(m, settings.pumpfun_program_id)
            self.logs_ws = LogsSubscriber(
                ws_url_for(helius), self._on_log_sig,
                max_subs=getattr(settings, "logs_ws_max_subs", 200),
                journal=journal, program_id=settings.pumpfun_program_id,
            )

    def sol_price_usd(self):
        now = time.time()
        if self._sol_price is None or now - self._sol_price_ts > 60:
            try:
                self._sol_price = self.coingecko.sol_price_usd()
                self._sol_price_ts = now
            except Exception as exc:
                # sans prix SOL, aucune mcap USD n'est calculable -> aucun franchissement détecté
                self._sol_price = None
                self._sol_price_ts = now
                self.journal.append({"type": "sol_price_error", "error": str(exc), "ts": now})
        return self._sol_price

    def _tracker(self, mint) -> CoinTracker:
        if mint not in self.trackers:
            t = CoinTracker(
                self.s.mcap_thresholds_usd, self.s.snapshot_offsets_s, self.s.mcap_thresholds_usd[0]
            )
            t.load_emitted(self.conn, mint)  # anti-lookahead : état déjà émis persisté en base
            self.trackers[mint] = t
        return self.trackers[mint]

    def handle_new_token(self, event: dict) -> None:
        mint = event.get("mint")
        if not mint:
            return
        pool = event.get("pool")
        if pool and pool != "pump":
            # pools non « pump » : comptés et ignorés, jamais suivis
            n = int(db.get_meta(self.conn, "ignored_non_pump_pools") or 0) + 1
            db.set_meta(self.conn, "ignored_non_pump_pools", n)
            self.journal.append({"type": "ignored_pool", "mint": mint, "pool": pool,
                                 "ts": event.get("timestamp") or time.time()})
            return
        curve_type = "mayhem" if event.get("is_mayhem_mode") else None  # flag WS : réserve de SOL déplacée par un agent
        uri = event.get("uri") or event.get("metadataUri")
        created = event.get("timestamp") or time.time()
        source = event.get("source") or "ws_new_token"
        # Achat initial du créateur — unités vérifiées 07/12 sur un vrai event PumpPortal :
        # initialBuy = TOKENS UI (ex. 265758513.89), solAmount = SOL dépensés (ex. 9.87).
        # NULL si absent (backfill/boosts) -> jamais 0.
        dev_buy_sol = event.get("solAmount")
        dev_buy_tokens = event.get("initialBuy")
        # Coin découvert tard (boosts DexScreener, ou backfill HTTP d'un coin déjà vieux de > 60 s
        # au moment de la découverte) : exclu du rug-check, des alertes et des labels.
        discovered_late = 0
        if source == "dexscreener_boosts":
            discovered_late = 1
        elif source == "http_backfill" and time.time() - created > 60:
            discovered_late = 1
        db.insert_coin(
            self.conn,
            mint,
            event.get("name"),
            event.get("symbol"),
            event.get("traderPublicKey"),
            created,
            curve_type=curve_type,
            social={"uri": uri} if uri else None,
            source=source,
            discovered_late=discovered_late,
            dev_initial_buy_sol=dev_buy_sol,
            dev_initial_buy_tokens=dev_buy_tokens,
        )
        if curve_type:
            db.set_curve_type(self.conn, mint, curve_type)  # prioritaire sur la preuve courbe
        self._tracked_mints.add(mint)  # suivi immédiat : les premiers trades WS ne seront pas filtrés
        self.journal.append({"type": "new_token", "mint": mint, "event": event})

    def handle_trade(self, event: dict, journal: bool = True) -> bool:
        mint = event.get("mint")
        signature = event.get("signature")
        if not mint or not signature:
            return False
        is_buy = event.get("isBuy")
        if is_buy is None:  # schéma réel subscribeTrade : txType "buy"/"sell", pas de isBuy
            is_buy = str(event.get("txType", "")).lower() == "buy"
        crow = self.conn.execute("SELECT creator FROM coins WHERE mint=?", (mint,)).fetchone()
        creator = crow[0] if crow else None
        trader = event.get("traderPublicKey")
        inserted = db.insert_trade(
            self.conn,
            signature=signature,
            mint=mint,
            ts=event.get("timestamp") or time.time(),
            side="buy" if is_buy else "sell",
            sol_amount=event.get("solAmount"),
            token_amount=event.get("tokenAmount"),
            trader=trader,
            is_creator=int(bool(creator) and trader == creator),  # flag créateur dès le WS
            commit=False,  # commit groupé par _flush_trades (borne la pression disque/mémoire)
        )
        if inserted and journal:
            self.journal.append({"type": "trade", "mint": mint, "event": event})
        return inserted

    def _flush_trades(self, events) -> int:
        """Insère un lot de trades WS en UNE transaction (1 seul commit) et journalise le lot."""
        n = 0
        for ev in events:
            if self.handle_trade(ev, journal=False):
                n += 1
        self.conn.commit()
        if n:
            self.journal.append({"type": "ws_trade_batch", "events": len(events),
                                 "inserted": n, "ts": time.time()})
        return n

    def handle_migration(self, event: dict) -> None:
        mint = event.get("mint")
        if not mint:
            return
        db.mark_migrated(self.conn, mint, event.get("timestamp") or time.time())
        self.journal.append({"type": "migration", "mint": mint, "event": event})

    def process_coin(self, mint: str, ts: float, raw, dex_fallback: bool = False) -> None:
        """Traite un coin à partir de ses données brutes (déjà fetchées en batch)."""
        if raw is None:
            # compte bonding curve absent (coin migré ou hors pump.fun) : repli DexScreener
            if not dex_fallback:
                return
            pair = self.dexscreener.token_prices([mint]).get(mint)
            if not pair:
                return
            mcap_usd = pair.get("marketCap")
            mcap_usd = float(mcap_usd) if mcap_usd is not None else None
            if mcap_usd is not None:
                for alert_id in watch.fire_due(self.conn, mint, mcap_usd, ts, self._watch_sender()):
                    self.journal.append({"type": "watch_alert_fired", "mint": mint,
                                         "alert_id": alert_id, "mcap_usd": mcap_usd, "ts": ts})
                # met à jour le tracker + écrit les snapshots (mcap DexScreener frais), sinon
                # la ground truth dd_15m des coins migrés reste aveugle (mcap gelé post-migration)
                for trigger in self._tracker(mint).update(ts, mcap_usd):
                    db.insert_snapshot(self.conn, mint=mint, ts=trigger.at_ts,
                                       trigger=trigger.label, mcap_usd=mcap_usd, price_usd=None,
                                       holders=None, top10_weight=None, creator_share=None)
            return
        try:
            bc = bonding.parse_bonding_curve(raw)
        except ValueError:
            return
        db.set_curve_type(self.conn, mint, bonding.classify_curve(bc))
        if bc.complete:
            # coin migré : le mcap calculé depuis la courbe est faussé -> DexScreener pour les alertes
            db.mark_migrated(self.conn, mint, ts)
            if dex_fallback:  # uniquement si une alerte /alerte active vise ce mint (sinon appel inutile)
                pair = self.dexscreener.token_prices([mint]).get(mint)
                mcap_dex = float(pair["marketCap"]) if pair and pair.get("marketCap") is not None else None
                if mcap_dex is not None:
                    for alert_id in watch.fire_due(self.conn, mint, mcap_dex, ts, self._watch_sender()):
                        self.journal.append({"type": "watch_alert_fired", "mint": mint,
                                             "alert_id": alert_id, "mcap_usd": mcap_dex, "ts": ts})
            return
        row = self.conn.execute("SELECT curve_type FROM coins WHERE mint=?", (mint,)).fetchone()
        mayhem = bool(row and row[0] == "mayhem")  # flag WS : mcap courbe non fiable, jamais devinée
        if mayhem:
            mcap_sol = mcap_usd = price_usd = curve_progress = None
        else:
            mcap_sol, mcap_usd = bonding.market_cap(bc, self.sol_price_usd())
            price_usd = bonding.price_usd_per_token(bc, self.sol_price_usd())
            curve_progress = None
            if bonding.is_standard_curve(bc):
                curve_progress = (
                    (bonding.STANDARD_VIRTUAL_TOKEN_RESERVES_0 - bc.virtual_token_reserves)
                    / bonding.STANDARD_VIRTUAL_TOKEN_RESERVES_0
                )
        if mcap_usd is None and dex_fallback:
            # courbe non standard prouvée : repli DexScreener, mais seulement pour les mints
            # avec alerte /alerte active (évite un appel DexScreener par coin à chaque cycle)
            pair = self.dexscreener.token_prices([mint]).get(mint)
            if pair and pair.get("marketCap") is not None:
                mcap_usd = float(pair["marketCap"])
                self.journal.append({"type": "curve_mcap_fallback_dex", "mint": mint,
                                     "mcap_usd": mcap_usd, "ts": ts})
        prev_mcap = self._last_mcap.get(mint)
        self._last_mcap[mint] = mcap_usd  # pour prioriser le prochain polling (seuils proches)
        if mcap_usd is not None:
            # tampon mcap pour la vitesse "Montée" (fenêtre ~60 s), zéro coût RPC
            self._mcap_hist.setdefault(mint, deque(maxlen=240)).append((ts, mcap_usd))
        self._apply_velocity_filter(mint, ts, mcap_usd)
        triggers = self._tracker(mint).update(ts, mcap_usd)
        # Filtre fees au palier (ex. 25k) : au franchissement, fees_paid_sol est lu on-chain
        # (1 getAccountInfo = 1 crédit) ; si fees < max -> statut 'out', le coin n'est plus suivi.
        tier = float(getattr(self.s, "fees_filter_tier_usd", 0.0) or 0.0)
        max_sol = float(getattr(self.s, "fees_filter_max_sol", -1.0))
        if (tier > 0 and max_sol >= 0 and not mayhem and not bc.complete
                and mcap_usd is not None and prev_mcap is not None and prev_mcap < tier <= mcap_usd):
            fees = None
            try:
                lamports = self.rpc.get_account_lamports(self.rpc.bonding_curve_address(mint))
                fees = bonding.fees_paid_sol(lamports, bc)
            except Exception as exc:
                self.journal.append({"type": "fees_filter_error", "mint": mint, "error": str(exc), "ts": ts})
            if fees is not None:
                db.insert_snapshot(self.conn, mint=mint, ts=ts, trigger=f"mcap_{int(tier)}_fees",
                                   mcap_usd=mcap_usd, price_usd=price_usd, holders=None,
                                   top10_weight=None, creator_share=None, fees_paid_sol=fees)
                self.journal.append({"type": "fees_filter", "mint": mint, "fees_paid_sol": fees,
                                     "tier_usd": tier, "ts": ts})
                if fees < max_sol:
                    cur = self.conn.execute("SELECT status FROM coins WHERE mint=?", (mint,)).fetchone()
                    if cur and cur[0] == "active":
                        db.set_status(self.conn, mint, "out")
                        db.set_meta(self.conn, f"out_reason_{mint}",
                                    f"fees {fees:.2f} SOL < {max_sol} au palier {int(tier)} USD")
                        self.journal.append({"type": "fees_filter_drop", "mint": mint,
                                             "fees_paid_sol": fees, "ts": ts})
        creator_row = self.conn.execute("SELECT creator FROM coins WHERE mint=?", (mint,)).fetchone()
        creator = creator_row[0] if creator_row else None
        decision_label = f"mcap_{int(self.s.mcap_thresholds_usd[0])}"
        is_decision = any(t.label == decision_label for t in triggers)
        if is_decision:
            # Backfill immédiat du coin AU franchissement de 12k$ : avoir les trades 6k->12k$
            # dans le snapshot de décision et le rug-check (le cycle de 120 s arriverait trop tard).
            try:
                self._backfill_mint_now(mint, creator, ts)
            except Exception as exc:
                self.journal.append({"type": "trade_poll_error", "mint": mint, "error": str(exc), "ts": ts})
        enrich = self._enrich_at_decision(mint, ts, bc) if is_decision else (None, None, None, None, None, None)
        fees_paid_sol, dust_wallet_pct, mint_auth, freeze_auth, chain, rugcheck = enrich
        tsignals = None
        rep = None
        velocity_usd_min = None
        time_to_thr = None
        dev_sold = None
        if is_decision:
            crow0 = self.conn.execute("SELECT created_at FROM coins WHERE mint=?", (mint,)).fetchone()
            created_at0 = crow0[0] if crow0 else None
            tsignals = self._trade_signals_at_decision(mint, creator, ts, created_at0)
            # Montée : (mcap actuelle - mcap d'il y a ~60 s) / minutes — depuis le tampon
            # mémoire (à la décision il n'y a qu'un snapshot, l'ancienne méthode donnait None)
            hist = self._mcap_hist.get(mint) or []
            if len(hist) >= 2 and mcap_usd is not None:
                target = ts - 60.0
                past = [h for h in hist if h[0] <= target]
                ref = past[-1] if past else hist[0]
                if ts - ref[0] >= 20:  # fenêtre minimale 20 s
                    dt_min = (ts - ref[0]) / 60.0
                    velocity_usd_min = (mcap_usd - ref[1]) / dt_min
            # âge au franchissement du seuil (un coin à 12k$ en quelques secondes = profil insider)
            time_to_thr = (ts - created_at0) if created_at0 else None
            # Phase 2.3 : part vendue de l'achat initial du dev (affichage + eval, PAS une règle
            # rug pour l'instant). initialBuy est en tokens UI (decimals 6) -> raw = UI * 1e6.
            cbal = (chain or {}).get("creator_balance_raw")
            irow = self.conn.execute(
                "SELECT dev_initial_buy_tokens FROM coins WHERE mint=?", (mint,)
            ).fetchone()
            if cbal is not None and irow and irow[0]:
                dev_sold = min(1.0, max(0.0, 1.0 - cbal / (irow[0] * 1_000_000)))
            # Réputation inter-coins STRICTEMENT point-in-time pour le rug-check live :
            # on remplit d'abord rug_eval pour les coins dont le rug est DÉJÀ connu à ts
            # (t_dec + 900 s <= ts), puis on calcule seen_before / creator_rug_history.
            from . import reputation, rug_eval
            rug_eval.ensure_known_before(self.conn, ts, tier=decision_label)
            rep = {
                "seen_before_count": reputation.seen_before_count(self.conn, mint, ts, tier=decision_label),
                "creator_rug_history": reputation.creator_rug_history(self.conn, creator, ts, tier=decision_label),
            }
            # Cross-check des fees : somme des SOL échangés x 1 % (fee pump.fun) depuis les trades
            # (fiable seulement avec l'historique COMPLET -> collecte 3, logs per-coin).
            fees_tr = self.conn.execute(
                "SELECT COALESCE(SUM(sol_amount),0) FROM trades WHERE mint=? AND ts<=? AND sol_amount IS NOT NULL",
                (mint, ts),
            ).fetchone()[0] or 0.0
            db.insert_signal(self.conn, mint, ts, "fees_trades_sol", fees_tr * 0.01)
        # enrich_ok=0 si l'enrichissement RPC a échoué (fees/auth None) -> le label de ce coin
        # sera EXCLU de l'analyse (donnée incomplète, pas un coin "sain"). dust peut être None
        # légitimement (pas de trades) : non bloquant.
        enrich_ok = (
            int(fees_paid_sol is not None and mint_auth is not None and freeze_auth is not None)
            if is_decision else None
        )
        for trigger in triggers:
            trows = self.conn.execute(
                "SELECT trader, side, token_amount FROM trades WHERE mint=? AND ts<=?",
                (mint, trigger.at_ts),
            ).fetchall()
            hstats = holders.compute_holder_stats(
                [{"trader": r[0], "side": r[1], "token_amount": r[2]} for r in trows],
                creator=creator,
            )
            is_dec = trigger.label == decision_label
            db.insert_snapshot(
                self.conn,
                mint=mint,
                ts=trigger.at_ts,
                trigger=trigger.label,
                mcap_usd=mcap_usd,
                price_usd=price_usd,
                holders=hstats["holders"],
                top10_weight=hstats["top10_weight"],
                creator_share=hstats["creator_share"],
                curve_progress=curve_progress,
                fees_paid_sol=fees_paid_sol if is_dec else None,
                dust_wallet_pct=dust_wallet_pct if is_dec else None,
                mint_auth=mint_auth if is_dec else None,
                freeze_auth=freeze_auth if is_dec else None,
                enrich_ok=enrich_ok if is_dec else None,
                top10_weight_chain=(chain or {}).get("top10_weight") if is_dec else None,
                creator_share_chain=(chain or {}).get("creator_share") if is_dec else None,
                fresh_holdings_pct=(tsignals or {}).get("fresh_holdings_pct") if is_dec else None,
                unique_buyers=(tsignals or {}).get("unique_buyers") if is_dec else None,
                buy_count=(tsignals or {}).get("buy_count") if is_dec else None,
                sniper_buys=(tsignals or {}).get("sniper_buys") if is_dec else None,
                creator_prior_launches=(tsignals or {}).get("creator_prior_launches") if is_dec else None,
                seen_before_count=(rep or {}).get("seen_before_count") if is_dec else None,
                creator_rug_history=(rep or {}).get("creator_rug_history") if is_dec else None,
                velocity_usd_min=velocity_usd_min if is_dec else None,
                time_to_threshold_s=time_to_thr if is_dec else None,
                holders_chain=(chain or {}).get("holders_chain") if is_dec else None,
                dev_sold_pct=dev_sold if is_dec else None,
                rugcheck_score=(rugcheck or {}).get("score") if is_dec else None,
                rugcheck_risks=(json.dumps((rugcheck or {}).get("risks")) if is_dec and rugcheck else None),
            )
            self.journal.append({"type": "snapshot", "mint": mint, "trigger": trigger.label,
                                 "mcap_usd": mcap_usd, "price_usd": price_usd, "ts": trigger.at_ts})
        if is_decision:
            self._rug_check_at_decision(mint, ts, triggers, fees_paid_sol=fees_paid_sol,
                                         dust_wallet_pct=dust_wallet_pct,
                                         mint_auth=mint_auth, freeze_auth=freeze_auth,
                                         top10_weight_chain=(chain or {}).get("top10_weight"),
                                         creator_share_chain=(chain or {}).get("creator_share"),
                                         fresh_holdings_pct=(tsignals or {}).get("fresh_holdings_pct"),
                                         seen_before_count=(rep or {}).get("seen_before_count"),
                                         creator_rug_history=(rep or {}).get("creator_rug_history"),
                                         rugcheck=rugcheck, time_to_thr_s=time_to_thr,
                                         dev_sold_pct=dev_sold)
            self._maybe_alert(mint, ts, mcap_usd, triggers)
        if mcap_usd is not None:
            for alert_id in watch.fire_due(self.conn, mint, mcap_usd, ts, self._watch_sender()):
                self.journal.append({"type": "watch_alert_fired", "mint": mint,
                                     "alert_id": alert_id, "mcap_usd": mcap_usd, "ts": ts})
    def _apply_velocity_filter(self, mint: str, ts: float, mcap_usd) -> None:
        """Filtre vélocité : un coin standard actif doit atteindre `velocity_mcap_usd` (6k$)
        dans les `velocity_window_s` (300 s) suivant sa création, sinon status='dead'
        (il sort de la liste 'active' -> plus sondé, plus suivi)."""
        if not getattr(self.s, "velocity_filter_enabled", True):
            return
        row = self.conn.execute(
            "SELECT created_at, status, curve_type FROM coins WHERE mint=?", (mint,)
        ).fetchone()
        if not row or row[1] != "active" or row[2] != "standard":
            return
        created_at = row[0] or ts
        mcap_goal = getattr(self.s, "velocity_mcap_usd", 6000.0)
        if (mcap_usd or 0.0) >= mcap_goal:
            self._reached_velocity.add(mint)
            return
        if mint in self._reached_velocity:
            return
        # persistant via snapshots (survit aux redémarrages, comme l'éligibilité du backfill) :
        # un coin qui a DÉJÀ atteint 6k$ ne doit pas repasser 'out' après un restart
        if self.conn.execute(
            "SELECT 1 FROM snapshots WHERE mint=? AND mcap_usd>=? LIMIT 1", (mint, mcap_goal)
        ).fetchone():
            self._reached_velocity.add(mint)
            return
        if ts - created_at >= getattr(self.s, "velocity_window_s", 300.0):
            db.set_status(self.conn, mint, "out")
            self.journal.append({"type": "velocity_filter_out", "mint": mint,
                                 "age_s": int(ts - created_at), "mcap_usd": mcap_usd, "ts": ts})

    def _enrich_at_decision(self, mint: str, ts: float, bc) -> tuple:
        """Enrichissement AU franchissement du seuil de décision (1 seul coin, ~2-4 appels RPC) :
        - fees_paid_sol : solde du compte bonding curve - rent - real_sol_reserves (vraies fees)
        - dust_wallet_pct : % des ~200 plus gros holders dont le wallet a un solde SOL dans
          [0.005, 0.1] (wallets 'dust' = bots de rug). Owners ON-CHAIN (DAS) prioritaires
          (Phase 2.2), repli sur les acheteurs de la table trades.
        - mint_auth / freeze_auth : autorités du SPL Mint ("" = révoquée, pubkey = active,
          None = inconnu) — 1 getAccountInfo sur le mint
        Retourne (fees_paid_sol, dust_wallet_pct, mint_auth, freeze_auth)."""
        fees = None
        try:
            lamports = self.rpc.get_account_lamports(self.rpc.bonding_curve_address(mint))
            fees = bonding.fees_paid_sol(lamports, bc)
        except Exception as exc:
            self.journal.append({"type": "enrich_error", "mint": mint, "field": "fees", "error": str(exc), "ts": ts})
        mint_auth = freeze_auth = None
        try:
            ma, fa = self.rpc.get_mint_authorities(mint)
            mint_auth, freeze_auth = (ma or ""), (fa or "")  # None (révoquée) -> ""
        except Exception as exc:
            self.journal.append({"type": "enrich_error", "mint": mint, "field": "mint_auth", "error": str(exc), "ts": ts})
        chain = None
        crow = self.conn.execute("SELECT creator FROM coins WHERE mint=?", (mint,)).fetchone()
        creator_ch = crow[0] if crow else None
        try:
            # Phase 2.1 : stats holders ON-CHAIN COMPLÈTES au même instant t via DAS
            # getProgramAccounts (Helius free, ~11 crédits) -> holders_chain en plus de
            # top10/creator_share. Repli : getTokenLargestAccounts (holders_chain NULL).
            from .audit_holders import chain_holder_stats, das_holder_stats
            # mode éco (budget Helius du jour atteint) : on saute le getProgramAccounts (~10 crédits)
            # et on prend directement le repli getTokenLargestAccounts (1 crédit)
            if self._helius_budget_left(ts) > 0:
                try:
                    chain = das_holder_stats(self.rpc, mint, creator_ch)
                    if chain.get("error"):
                        chain = None
                except Exception:
                    chain = None
            else:
                chain = None
                self.journal.append({"type": "helius_budget_skip", "mint": mint, "where": "das_holders", "ts": ts})
            if chain is None:
                chain = chain_holder_stats(self.rpc, mint, creator_ch)
                if chain.get("error"):
                    chain = None
        except Exception as exc:
            self.journal.append({"type": "enrich_error", "mint": mint, "field": "chain", "error": str(exc), "ts": ts})
            chain = None
        # Phase 2.2 : dust depuis les OWNERS on-chain (DAS) quand dispo, plus fiable que les
        # acheteurs trades (qui dépendent de la complétude du backfill)
        dust = None
        try:
            wallets = (chain or {}).get("owners_top")
            if not wallets:
                rows = self.conn.execute(
                    "SELECT trader, SUM(token_amount) s FROM trades WHERE mint=? AND ts<=? AND side='buy' "
                    "GROUP BY trader ORDER BY s DESC LIMIT 200",
                    (mint, ts),
                ).fetchall()
                wallets = [r[0] for r in rows if r[0]]
            if wallets:
                balances = self.rpc.get_wallet_balances(wallets)
                vals = [balances.get(w, 0) for w in wallets]
                dust = sum(1 for v in vals if 5_000_000 <= v <= 100_000_000) / len(vals)
        except Exception as exc:
            self.journal.append({"type": "enrich_error", "mint": mint, "field": "dust", "error": str(exc), "ts": ts})
        # RugCheck (HTTP gratuit, sans clé, 0 crédit RPC) — appelé UNIQUEMENT à la décision
        # (~160/jour). Non bloquant : en cas d'erreur -> None, jamais 0.
        rugcheck = None
        try:
            from .sources.rugcheck import fetch_summary
            rugcheck = fetch_summary(mint, timeout_s=self.s.request_timeout_s)
        except Exception as exc:
            self.journal.append({"type": "enrich_error", "mint": mint, "field": "rugcheck", "error": str(exc), "ts": ts})
        # Solana Tracker risk -> signaux st_risk_* (cache inline gratuit d'abord, appel
        # /tokens/{mint} en fallback UNIQUEMENT si budget mensuel restant > 0)
        if self.st_client is not None:
            risk, src = self._st_get_risk(mint, ts)
            if risk:
                if risk.get("score") is not None:
                    db.insert_signal(self.conn, mint, ts, "st_risk_score", risk["score"])
                if risk.get("flags"):
                    db.insert_signal(self.conn, mint, ts, "st_risk_flags", float(len(risk["flags"])))
                    db.set_meta(self.conn, f"st_risk_flags_{mint}", ";".join(risk["flags"])[:500])
                db.insert_signal(self.conn, mint, ts, "st_risk_source", {"inline_fresh": 1.0, "api": 2.0, "inline_stale": 3.0}.get(src, 0.0))
        return fees, dust, mint_auth, freeze_auth, chain, rugcheck

    def _trade_signals_at_decision(self, mint, creator, ts, created_at) -> dict:
        """Signaux insiders calculés depuis les trades à t_decision (point 3) :
        - fresh_holdings_pct : part de la supply détenue par des wallets dont le 1er achat
          date de moins d'1 h (fresh wallets = souvent des bots de rug)
        - unique_buyers / buy_count : ratio = wash trading (peu d'acheteurs pour bcp de trades)
        - sniper_buys : achats < 60 s après la création par des non-créateurs
        - creator_prior_launches : nb de tokens déjà lancés par ce créateur (table coins, gratuit)
        """
        trows = self.conn.execute(
            "SELECT trader, side, token_amount, ts FROM trades WHERE mint=? AND ts<=?",
            (mint, ts),
        ).fetchall()
        pos, first_buy = {}, {}
        buys = 0
        unique = set()
        snipers = 0
        for trader, side, amt, tts in trows:
            if amt is None or not trader:
                continue
            if side == "buy":
                buys += 1
                unique.add(trader)
                pos[trader] = pos.get(trader, 0.0) + amt
                first_buy[trader] = min(first_buy.get(trader, tts), tts)
                if trader != creator and created_at and created_at <= tts <= created_at + 60:
                    snipers += 1
            elif side == "sell":
                pos[trader] = max(0.0, pos.get(trader, 0.0) - amt)
        total = sum(v for v in pos.values() if v > 0)
        fresh = sum(v for w, v in pos.items()
                    if v > 0 and w in first_buy and ts - first_buy[w] <= 3600)
        fresh_pct = (fresh / total) if total > 0 else None
        prior = self.conn.execute(
            "SELECT COUNT(*) FROM coins WHERE creator=? AND mint<>?", (creator, mint)
        ).fetchone()[0] if creator else None
        return {
            "fresh_holdings_pct": fresh_pct,
            "unique_buyers": len(unique),
            "buy_count": buys,
            "sniper_buys": snipers,
            "creator_prior_launches": prior,
        }

    def _rug_check_at_decision(self, mint: str, ts: float, triggers,
                               fees_paid_sol=None, dust_wallet_pct=None,
                               mint_auth=None, freeze_auth=None,
                               top10_weight_chain=None, creator_share_chain=None,
                               fresh_holdings_pct=None, seen_before_count=None,
                               creator_rug_history=None, rugcheck=None,
                               time_to_thr_s=None, dev_sold_pct=None) -> None:
        """Au franchissement du seuil de décision (12k$) : rug-check avec les signaux
        connus à t_décision (holder stats depuis les trades + bundles). Si rug ->
        status='rug' (exclu des labels, plus sondé). Les champs enrichis (fees, dust)
        seront ajoutés au snapshot par le point 3 du plan."""
        from . import rug as rug_mod
        decision_label = f"mcap_{int(self.s.mcap_thresholds_usd[0])}"
        if not any(t.label == decision_label for t in triggers):
            return
        row = self.conn.execute(
            "SELECT creator, status, discovered_late FROM coins WHERE mint=?", (mint,)
        ).fetchone()
        if not row or row[1] != "active":
            return
        if row[2]:
            return  # coin découvert tard : pas de rug-check (données de lancement manquantes)
        creator = row[0]
        trows = self.conn.execute(
            "SELECT trader, side, token_amount, is_creator FROM trades WHERE mint=? AND ts<=?",
            (mint, ts),
        ).fetchall()
        hstats = holders.compute_holder_stats(
            [{"trader": r[0], "side": r[1], "token_amount": r[2], "is_creator": r[3]} for r in trows],
            creator=creator,
        )
        bundle_buys = self.conn.execute(
            "SELECT COUNT(*) FROM trades WHERE mint=? AND ts<=? AND is_bundle=1", (mint, ts)
        ).fetchone()[0]
        # Priorité aux stats ON-CHAIN (lues au même instant t), repli sur les stats trades :
        # top10/creator_share issues des trades dépendent de la complétude de l'historique.
        top10 = top10_weight_chain if top10_weight_chain is not None else hstats.get("top10_weight")
        creator_share = creator_share_chain if creator_share_chain is not None else hstats.get("creator_share")
        # Mode "rugcheck" : le verdict vient du score RugCheck (score >= seuil -> rug).
        # PAS de fallback : si RugCheck ne répond pas (score None) -> PAS de flag (test pur).
        # Rebasculer sur nos règles : RUG_MODE=own dans le .env.
        mode = getattr(self.s, "rug_mode", "own")
        rc_score = (rugcheck or {}).get("score")
        if mode == "rugcheck":
            thr = getattr(self.s, "rugcheck_rug_score", 50)
            if rc_score is None:
                is_rug, reasons = False, []
                self.journal.append({"type": "rugcheck_verdict", "mint": mint, "mode": "rugcheck_unavailable",
                                     "score": None, "rug": None, "ts": ts})
            else:
                is_rug = rc_score >= thr
                reasons = [f"rugcheck_score={rc_score}"] if is_rug else []
                self.journal.append({"type": "rugcheck_verdict", "mint": mint, "mode": "rugcheck",
                                     "score": rc_score, "rug": is_rug, "ts": ts})
        elif mode == "hybrid":
            # Mode hybrid (collecte 3), calibré sur eval-rugs 07/12 (371 coins, base 15,6 %) :
            # auth (règle dure) + same_slot_as_dev>=2 + launch_burst>=5 + seen_before>=1,
            # fresh_holdings désactivé par défaut (lift 0,83 = anti-prédictif sur données
            # partielles ; à réévaluer avec les logs complets). Les règles bruyantes qui
            # flaggaient des bangers (dust, creator_rug_hist, top10, creator_share, fees,
            # bundle, time_to_thr) sont désactivées ici, quelles que soient les valeurs du .env.
            import copy
            eff = copy.copy(self.s)
            eff.rug_dust_wallet_max = 2.0
            eff.rug_creator_rug_hist_min = 9999
            eff.rug_top10_max = 2.0
            eff.rug_creator_share_max = 2.0
            eff.rug_fees_min_sol = 0.0
            eff.rug_bundle_max = -1
            eff.rug_time_to_thr_max_s = -1.0
            eff.rug_same_slot_min = getattr(self.s, "rug_hybrid_same_slot_min", -1)
            eff.rug_launch_burst_min = getattr(self.s, "rug_hybrid_launch_burst_min", -1)
            eff.rug_launch_block_share_min = getattr(self.s, "rug_hybrid_launch_block_share_min", -1.0)
            eff.rug_seen_before_min = getattr(self.s, "rug_hybrid_seen_before_min", 1)
            eff.rug_fresh_holdings_max = getattr(self.s, "rug_hybrid_fresh_max", 2.0)
            eff.rug_dev_sold_min = getattr(self.s, "rug_hybrid_dev_sold_min", 50.0)  # ON (eval IC95 1,05-1,28)

            def _sig(name):
                r = self.conn.execute(
                    "SELECT value FROM signals WHERE mint=? AND name=? ORDER BY as_of DESC LIMIT 1",
                    (mint, name),
                ).fetchone()
                return r[0] if r else None

            is_rug, reasons = rug_mod.is_rug(
                creator_share=None, top10_weight=None, fees_paid_sol=None,
                dust_wallet_pct=None,
                mint_auth=mint_auth, freeze_auth=freeze_auth,
                fresh_holdings_pct=fresh_holdings_pct,
                seen_before_count=seen_before_count,
                bundle_buys=0,
                same_slot_as_dev=_sig("same_slot_as_dev"),
                launch_burst=_sig("launch_burst"),
                launch_block_share=_sig("launch_block_share"),
                dev_sold_pct=dev_sold_pct,
                time_to_thr_s=time_to_thr_s,
                s=eff,
            )
        else:
            is_rug, reasons = rug_mod.is_rug(
                creator_share=creator_share,
                top10_weight=top10,
                fees_paid_sol=fees_paid_sol,
                dust_wallet_pct=dust_wallet_pct,
                mint_auth=mint_auth,
                freeze_auth=freeze_auth,
                fresh_holdings_pct=fresh_holdings_pct,
                seen_before_count=seen_before_count,
                creator_rug_history=creator_rug_history,
                bundle_buys=bundle_buys,
                s=self.s,
            )
        if is_rug:
            db.set_status(self.conn, mint, "rug")
            db.set_meta(self.conn, f"rug_reasons_{mint}", ",".join(reasons))  # pour la notice alerte
            self.journal.append({"type": "rug_flagged", "mint": mint, "reasons": reasons, "ts": ts})

    def _notify_owner(self, text: str) -> None:
        token = self.s.telegram_bot_token
        owner = db.get_meta(self.conn, "owner_chat_id")
        if not token or not owner:
            return
        from .notify import send_telegram_message
        send_telegram_message(token, int(owner), text, timeout=self.s.request_timeout_s)

    def _check_ws_health(self, ts: float) -> None:
        """Alerte Telegram (une seule par épisode) si un flux WS est muet depuis
        plus de ws_alert_down_s, et message de rétablissement quand il revient."""
        base_down_s = getattr(self.s, "ws_alert_down_s", 180.0)
        for stream, last in self._ws_last_seen.items():
            down_s = getattr(self.s, "ws_alert_down_trades_s", base_down_s) if stream == "trades" else base_down_s
            if last is None:
                # pas encore de premier événement : on n'alerte que si le process tourne
                # depuis plus de 2x le seuil (démarrage lent du WS après un /maj)
                if ts - self._started_at < 2 * down_s:
                    continue
                silent = ts - self._started_at
                last_txt = "jamais reçu"
            else:
                silent = ts - last
                last_txt = time.strftime("%H:%M:%S", time.localtime(last))
            if silent > down_s and stream not in self._ws_alerted:
                self._ws_alerted.add(stream)
                self._notify_owner(
                    f"⚠️ Flux WS « {stream} » coupé depuis {int(silent)} s "
                    f"(dernier événement {last_txt})."
                )
                self.journal.append({"type": "ws_down_alert", "stream": stream,
                                     "silent_s": int(silent), "ts": ts})
            elif silent <= down_s and stream in self._ws_alerted:
                self._ws_alerted.discard(stream)
                self._notify_owner(f"✅ Flux WS « {stream} » de nouveau actif.")
                self.journal.append({"type": "ws_recovered", "stream": stream, "ts": ts})

    def _check_api_health(self, ts: float) -> None:
        """Alerte Telegram si l'API pump.fun (backfill) ne répond plus depuis > api_alert_down_s,
        et message de rétablissement quand elle répond à nouveau (une fois par épisode)."""
        down_s = getattr(self.s, "api_alert_down_s", 180.0)
        last = self._api_last_ok_ts
        if last is None:
            if ts - self._started_at < 2 * down_s:
                return  # démarrage : on attend avant de crier au loup
            silent = ts - self._started_at
        else:
            silent = ts - last
        if silent > down_s and not self._api_alerted:
            self._api_alerted = True
            self._notify_owner(
                f"⚠️ API pump.fun (backfill) indisponible depuis {int(silent)} s — "
                "si le WS PumpPortal coupe en même temps, les créations ne seront plus rattrapées."
            )
            self.journal.append({"type": "api_down_alert", "silent_s": int(silent), "ts": ts})
        elif silent <= down_s and self._api_alerted:
            self._api_alerted = False
            self._notify_owner("✅ API pump.fun (backfill) de nouveau disponible.")
            self.journal.append({"type": "api_recovered", "ts": ts})

    def _watch_sender(self):
        def send(chat_id, text_html, buttons):
            token = self.s.telegram_bot_token
            if not token:
                return
            from .notify import send_telegram_message
            send_telegram_message(token, int(chat_id), text_html, buttons, timeout=self.s.request_timeout_s)
        return send

    def _alert_sender(self):
        def send(mint, text_html, buttons):
            token = self.s.telegram_bot_token
            if not token:
                return
            from .notify import send_telegram_message
            # Si un supergroup + sujet d'alertes est configuré : poster là (et plus en privé)
            if getattr(self.s, "tg_group_id", 0) and getattr(self.s, "tg_alerts_topic_id", 0):
                send_telegram_message(token, int(self.s.tg_group_id), text_html, buttons,
                                      timeout=self.s.request_timeout_s,
                                      thread_id=int(self.s.tg_alerts_topic_id))
                return
            owner = db.get_meta(self.conn, "owner_chat_id")
            if not owner:
                return
            send_telegram_message(token, int(owner), text_html, buttons, timeout=self.s.request_timeout_s)
        return send

    def _maybe_alert(self, mint, ts, mcap_usd, triggers) -> None:
        row = self.conn.execute(
            "SELECT name, symbol, created_at, status FROM coins WHERE mint=?", (mint,)
        ).fetchone()
        # Coin déjà flagué rug à la décision -> PAS d'alerte Banger : une courte notice 🚫 à la place.
        if row and row[3] == "rug":
            reasons = db.get_meta(self.conn, f"rug_reasons_{mint}") or "?"
            self.journal.append({"type": "alert_suppressed_rug", "mint": mint, "reasons": reasons, "ts": ts})
            try:
                from .notify import send_telegram_message
                token = self.s.telegram_bot_token
                if token:
                    text = ("🚫 <b>Rug détecté à 12k$</b> — alerte Banger supprimée\n"
                            f"<code>{mint}</code>\nRaisons : {reasons}\n"
                            "PAPER - non validé — aucun ordre passé.")
                    send = self._alert_sender()
                    send(mint, text, [])
            except Exception as exc:
                self.journal.append({"type": "alert_error", "mint": mint, "error": str(exc), "ts": ts})
            return
        # Coin découvert tard ou enrichissement incomplet à la décision -> PAS d'alerte Banger :
        # une courte notice « données incomplètes » à la place.
        crow = self.conn.execute(
            "SELECT discovered_late FROM coins WHERE mint=?", (mint,)
        ).fetchone()
        if crow and crow[0]:
            self.journal.append({"type": "alert_suppressed_incomplete", "mint": mint,
                                 "reason": "discovered_late", "ts": ts})
            return
        dec_enrich = self.conn.execute(
            "SELECT enrich_ok FROM snapshots WHERE mint=? AND trigger=? ORDER BY ts LIMIT 1",
            (mint, f"mcap_{int(self.s.mcap_thresholds_usd[0])}"),
        ).fetchone()
        if dec_enrich and dec_enrich[0] == 0:
            self.journal.append({"type": "alert_suppressed_incomplete", "mint": mint,
                                 "reason": "enrich_ok=0", "ts": ts})
            try:
                from .notify import send_telegram_message
                token = self.s.telegram_bot_token
                if token:
                    text = ("\u26a0\ufe0f <b>Données incomplètes à 12k$</b> — alerte Banger supprimée\n"
                            f"<code>{mint}</code>\nEnrichissement RPC incomplet (fees/auth).\n"
                            "PAPER - non validé — aucun ordre passé.")
                    send = self._alert_sender()
                    send(mint, text, [])
            except Exception as exc:
                self.journal.append({"type": "alert_error", "mint": mint, "error": str(exc), "ts": ts})
            return
        snaps = self.conn.execute(
            "SELECT mcap_usd, holders, top10_weight, creator_share, ts, fees_paid_sol, dust_wallet_pct, mint_auth, freeze_auth, top10_weight_chain, creator_share_chain, velocity_usd_min, holders_chain, dev_sold_pct, rugcheck_score, rugcheck_risks, fresh_holdings_pct "
            "FROM snapshots WHERE mint=? ORDER BY ts DESC LIMIT 2",
            (mint,),
        ).fetchall()
        bundles = self.conn.execute(
            "SELECT COUNT(*) FROM trades WHERE mint=? AND is_bundle=1", (mint,)
        ).fetchone()[0]
        if db.get_meta(self.conn, f"trade_coverage_incomplete_{mint}") == "1":
            bundles = None  # couverture partielle -> « — » (jamais un comptage trompeur)
        # Montée : valeur stockée dans le snapshot de décision (tampon mcap), repli sur
        # l'ancienne méthode (2 derniers snapshots) si absente
        velocity_usd_min = snaps[0][11] if snaps else None
        if velocity_usd_min is None and len(snaps) == 2 and snaps[0][0] is not None and snaps[1][0] is not None:
            dt_min = (snaps[0][4] - snaps[1][4]) / 60.0
            if dt_min > 0:
                velocity_usd_min = (snaps[0][0] - snaps[1][0]) / dt_min
        last = snaps[0] if snaps else (None,) * 17
        threshold = self.s.mcap_thresholds_usd[0]
        info = {
            "name": row[0] if row else None,
            "symbol": row[1] if row else None,
            "created_at": row[2] if row else None,
            "age_s": (ts - row[2]) if row and row[2] else None,
            "now": ts,
            "mcap_usd": mcap_usd,
            "entry_x": (mcap_usd / threshold) if (mcap_usd and threshold) else None,
            "trigger": next((t.label for t in triggers), None),
            "t0_offset_s": 30,
            "volume_usd": None,
            "signal": "RALLY",
            "profile": "Rally",
            "zone_mcap_usd": threshold,
            "velocity_usd_min": velocity_usd_min,
            # holders on-chain (DAS) prioritaire, repli sur le comptage depuis les trades
            "holders": (last[12] if last[12] is not None else last[1]),
            "dev_sold_pct": last[13],
            "rugcheck_score": last[14],
            "rugcheck_risks": last[15],
            # priorité aux valeurs on-chain (même instant), repli sur les stats trades
            "top10_pct": ((last[9] if last[9] is not None else last[2]) * 100)
                         if (last[9] is not None or last[2] is not None) else None,
            "creator_share_pct": ((last[10] if last[10] is not None else last[3]) * 100)
                                 if (last[10] is not None or last[3] is not None) else None,
            "bundles_count": bundles,
            "dev_sold_max_pct": getattr(self.s, "dev_sold_max_pct", 50.0),
            "fees_paid_sol": last[5],
            "dust_wallet_pct": (last[6] * 100) if last[6] is not None else None,
            "fresh_holdings_pct": (last[16] * 100) if last[16] is not None else None,
            "mint_auth_revoked": (last[7] == "") if last[7] is not None else None,
            "freeze_auth_revoked": (last[8] == "") if last[8] is not None else None,
        }
        status = alerter.maybe_alert(self.conn, self.s, mint, info, self._alert_sender())
        self.journal.append({
            "type": "alert_sent" if status else "alert_locked",
            "mint": mint,
            "status": status,
            "ts": ts,
        })
        self._send_rugtest(mint, ts)

    def _send_rugtest(self, mint: str, ts: float) -> None:
        """Salon 'rug test' : message MINIMAL (nom + mint + 2 boutons Rug/Pas rug), sans aucun
        de nos signaux -> label humain non biaisé. 0 = désactivé. Un clic = certitude à t0."""
        topic = getattr(self.s, "tg_rugtest_topic_id", 0)
        group = getattr(self.s, "tg_group_id", 0)
        token = self.s.telegram_bot_token
        if not (topic and group and token):
            return
        row = self.conn.execute("SELECT name, symbol FROM coins WHERE mint=?", (mint,)).fetchone()
        title = " ".join(p for p in (row or ("", "")) if p) or mint[:12]
        try:
            from .notify import send_telegram_message
            send_telegram_message(
                token, int(group),
                f"🔬 <b>Rug test</b> · {title}\n<code>{mint}</code>",
                buttons=[[("🚫 Rug", f"cb:rugtest:rug:{mint}"), ("✅ Pas rug", f"cb:rugtest:pasrug:{mint}")]],
                timeout=self.s.request_timeout_s, thread_id=int(topic))
            self.journal.append({"type": "rugtest_sent", "mint": mint, "ts": ts})
        except Exception as exc:
            self.journal.append({"type": "alert_error", "mint": mint, "error": str(exc), "ts": ts})

    def poll_post_migration(self, ts: float) -> None:
        rows = self.conn.execute(
            "SELECT mint, migrated_at FROM coins WHERE status='migrated' AND migrated_at IS NOT NULL"
        ).fetchall()
        due = []
        for mint, migrated_at in rows:
            for off in self.s.post_migration_offsets_s:
                label = f"+{int(off)}s"
                done = self.conn.execute(
                    "SELECT 1 FROM post_migration_prices WHERE mint=? AND offset_label=?", (mint, label)
                ).fetchone()
                if not done and ts >= migrated_at + off:
                    due.append((mint, label, ts))
        for mint, label, at_ts in due:
            pairs = self.dexscreener.token_prices([mint])
            pair = pairs.get(mint)
            if not pair:
                continue
            db.insert_post_migration_price(
                self.conn,
                mint=mint,
                ts=at_ts,
                offset_label=label,
                price_usd=pair.get("priceUsd"),
                liquidity_usd=pair.get("liquidity", {}).get("usd") if pair.get("liquidity") else None,
                volume_usd=pair.get("volume", {}).get("h24") if pair.get("volume") else None,
            )
            self.journal.append({"type": "post_migration_price", "mint": mint, "offset": label,
                                 "price_usd": pair.get("priceUsd"), "ts": at_ts})

    CURVE_COINS_PER_CYCLE = 250  # round-robin : un cycle doit rester sous gap_threshold_s (60 s)
    CURVE_PRIORITY_CAP = 200     # plafond des coins prioritaires (jeunes < 2 h / proches du seuil) par cycle
    # Anti-latence : les coins très jeunes (< 15 min) sont TOUJOURS relus à chaque cycle,
    # même si le plafond prioritaire est atteint -> le franchissement de seuil est détecté
    # en temps réel (mcap on-chain depuis la bonding curve), pas au prochain round-robin.
    YOUNG_ALWAYS_WINDOW_S = 900
    YOUNG_ALWAYS_CAP = 200

    async def poll_active(self, ts: float) -> None:
        self._check_ws_health(ts)
        gap = self.gap_detector.mark(ts)
        if gap is not None:
            kind = "restart_gap" if self._cycle == 0 else "poll_gap"
            for (mint,) in self.conn.execute("SELECT mint FROM coins WHERE status='active'").fetchall():
                db.add_gap(self.conn, mint=mint, start_ts=gap[0], end_ts=gap[1], kind=kind)
            self.journal.append({"type": "gap", "start": gap[0], "end": gap[1], "ts": ts})
        # Correction T->T+30 min : les coins flaggés 'rug' avec une décision 12k$ récente
        # (< 30 min) restent sondés pour les PRIX -> la ground truth dd_15m d'eval-rugs
        # reste calculable même sur les coins qu'on a filtrés.
        decision_label = f"mcap_{int(self.s.mcap_thresholds_usd[0])}"
        tracked_rows = self.conn.execute(
            "SELECT mint, created_at, status FROM coins WHERE status='active' "
            "OR (status IN ('rug','migrated') AND mint IN (SELECT DISTINCT mint FROM snapshots WHERE trigger=? AND ts > ?)) "
            "ORDER BY created_at",
            (decision_label, ts - 1800),
        ).fetchall()
        # coins migrés avec décision récente : dex_fallback=True -> mcap DexScreener frais
        # chaque cycle -> la ground truth dd_15m voit le vrai dump post-migration
        migrated_recent = {r[0] for r in tracked_rows if r[2] == "migrated"}
        # coins blacklistés (20+ erreurs poll « bad parameter » : courbe invalide/inconnue)
        tracked_rows = [r for r in tracked_rows
                        if db.get_meta(self.conn, f"pollskip_{r[0]}") != "1"]
        tracked = [r[0] for r in tracked_rows]
        tracked_set = set(tracked)
        watch_only = [
            r[0] for r in self.conn.execute(
                "SELECT DISTINCT mint FROM watch_alerts WHERE active=1 AND fired_at IS NULL"
            ).fetchall()
            if r[0] not in tracked_set
        ]
        # priorité aux coins qui peuvent franchir un seuil bientôt : créés récemment (< 2 h)
        # ou déjà proches du premier seuil (dernière mcap >= 40 % du seuil) ; le reste en round-robin.
        # Avec un RPC lent, c'est ça qui garantit de ne pas rater les franchissements de 12k$.
        first_threshold = min(self.s.mcap_thresholds_usd) if self.s.mcap_thresholds_usd else 12000.0
        created_map = {r[0]: r[1] for r in tracked_rows}  # mint -> created_at (rows = mint, created_at, status)
        near = {m for m in tracked if (self._last_mcap.get(m) or 0.0) >= 0.4 * first_threshold}
        # jeunes d'abord, plafonnés : sinon au début tout est "récent" et le cycle ralentit (>60 s -> faux trous)
        recent = sorted(
            (r[0] for r in tracked_rows if r[1] and r[1] >= ts - 7200),
            key=lambda m: created_map[m],
            reverse=True,
        )
        young = sorted(
            (r[0] for r in tracked_rows if r[1] and r[1] >= ts - self.YOUNG_ALWAYS_WINDOW_S),
            key=lambda m: created_map[m],
            reverse=True,
        )
        priority = near | set(young[: self.YOUNG_ALWAYS_CAP]) | set(recent[: self.CURVE_PRIORITY_CAP])
        # round-robin sur le reste : avec des milliers de coins actifs, tout relire à chaque cycle
        # fait dépasser 60 s -> faux trous à chaque cycle
        start = self._curve_cycle % len(tracked) if tracked else 0
        self._curve_cycle += 1
        subset = (tracked[start:] + tracked[:start])[: self.CURVE_COINS_PER_CYCLE]
        watch_set = set(watch_only)
        dex_fallback_set = migrated_recent | watch_set  # mcap DexScreener frais pour migrés récents
        self._tracked_mints = set(tracked) | watch_set
        if self.logs_ws is not None:
            # Abonnements logs par coin suivi (1 WS, plafond max_subs) : priorité aux jeunes
            # et aux proches d'un seuil, puis le reste du tracked set.
            young_set = set(young)
            ordered = (young[: self.YOUNG_ALWAYS_CAP] + sorted(near)
                       + [m for m in tracked if m not in near and m not in young_set])
            self.logs_ws.sync([(m, self._curve_pda(m)) for m in ordered])
        mints = sorted(priority | set(subset) | watch_set)
        rss = _rss_mb()
        if rss and ts - self._rss_last > 60:
            self._rss_last = ts
            self.journal.append({"type": "rss_mb", "mb": round(rss, 1), "ts": ts})
        # compteurs d'appels RPC par méthode@endpoint (budget Helius/Alchemy sans dashboard)
        usage = getattr(getattr(self.rpc, "client", None), "usage", None)
        if usage and ts - self._usage_last > 300:
            self._usage_last = ts
            self.journal.append({"type": "rpc_usage", "calls": dict(usage), "ts": ts})
        # garde-fou crédits Helius du jour (mode éco si plafond atteint)
        self._helius_credit_update(ts)
        curves, failed = fetch_curves_robust(
            self.rpc, mints,
            on_error=lambda exc: self.journal.append({"type": "rpc_batch_error", "error": str(exc), "ts": ts}),
        )
        # process_coin en thread (semaphore 4) : le backfill de décision (~200 getTransaction
        # avec pacing) ne doit PAS geler la boucle asyncio -> sinon cycles > 60 s = faux trous
        sem = asyncio.Semaphore(4)

        async def _one(mint, raw, df):
            async with sem:
                try:
                    # connexion sqlite par thread (WAL) -> plus besoin de lock, process_coin
                    # tourne en thread sans bloquer la boucle asyncio
                    await asyncio.to_thread(self.process_coin, mint, ts, raw, dex_fallback=df)
                except Exception as exc:  # un coin en erreur ne bloque pas les autres
                    n = self._poll_errs.get(mint, 0) + 1
                    self._poll_errs[mint] = n
                    # anti-spam : on journalise la 1re erreur puis tous les 50 ;  après 5 erreurs
                    # "bad parameter" (courbe invalide, ex. entrée WS sans compte) on arrête de poller
                    if n == 1 or n % 50 == 0:
                        self.journal.append({"type": "poll_error", "mint": mint, "error": str(exc), "ts": ts})
                    if n >= 5 and "bad parameter" in str(exc):
                        db.set_meta(self.conn, f"pollskip_{mint}", "1")
                        self.journal.append({"type": "poll_skip", "mint": mint, "error": str(exc), "ts": ts})

        for mint in mints:
            if mint in failed:
                continue  # erreur RPC : on ne conclut RIEN (pas de fausse migration, pas de traitement)
            raw = curves.get(mint)
            if raw is None and mint in tracked_set:
                # courbe disparue de façon persistante = migration manquée par le flux WS
                n = self._no_curve.get(mint, 0) + 1
                self._no_curve[mint] = n
                if n >= 3:
                    db.mark_migrated(self.conn, mint, ts)
                    self.journal.append({"type": "migration_detected_no_curve", "mint": mint, "ts": ts})
            else:
                self._no_curve.pop(mint, None)
        # NON awaité : tâches de fond bornées par le semaphore -> le cycle de polling reste
        # court même quand un backfill de décision (~200 getTransaction) tourne en parallèle
        for m in mints:
            if m not in failed:
                asyncio.create_task(_one(m, curves.get(m), m in dex_fallback_set))
        try:
            self.poll_post_migration(ts)
        except Exception as exc:
            self.journal.append({"type": "post_migration_error", "error": str(exc), "ts": ts})
        self._cycle += 1

    # ---- budget Solana Tracker (quota mensuel, ex. 2500 req/mo gratuit) ----
    def _st_month_key(self, ts: float) -> str:
        import datetime
        return "st_req_" + datetime.datetime.utcfromtimestamp(ts).strftime("%Y-%m")

    def _st_count_request(self, kind: str = "risk") -> None:
        """Incrémente les compteurs de requêtes ST du mois en cours (persistés en meta) :
        total (hard cap = budget mensuel, JAMAIS dépassé) + part 'risk' (cap mou =
        budget - réserve backfill, pour laisser le filet prioritaire passer)."""
        key = self._st_month_key(time.time())
        try:
            cur = int(db.get_meta(self.conn, key) or 0)
            db.set_meta(self.conn, key, cur + 1)
            if kind == "risk":
                rkey = key + "_risk"
                db.set_meta(self.conn, rkey, int(db.get_meta(self.conn, rkey) or 0) + 1)
        except Exception:
            pass

    def _st_risk_budget_left(self, ts: float) -> int:
        """Requêtes /tokens/{mint} restantes ce mois-ci : jamais plus que le budget total,
        et au-delà de (budget - réserve backfill) on arrête le risk payant pour protéger
        le filet (qui, lui, n'est jamais bloqué)."""
        budget = int(getattr(self.s, "solanatracker_monthly_budget", 2500))
        reserve = int(getattr(self.s, "solanatracker_backfill_reserve", 2200))
        key = self._st_month_key(time.time())  # même base horaire que le compteur
        try:
            used = int(db.get_meta(self.conn, key) or 0)
            used_risk = int(db.get_meta(self.conn, key + "_risk") or 0)
        except Exception:
            used = used_risk = 0
        hard_left = max(0, budget - used)              # plafond absolu (protection backfill)
        soft_left = max(0, (budget - reserve) - used_risk)  # plafond mou pour le risk payant
        return min(hard_left, soft_left)

    def _st_get_risk(self, mint: str, ts: float):
        """Risk ST pour une décision, SANS dépasser le budget mensuel :
        1. cache inline (risk reçu gratuitement via /tokens/latest) si frais ;
        2. sinon appel /tokens/{mint} si budget restant > 0 ;
        3. sinon cache inline périmé en dernier recours ; 4. sinon None (jamais bloquant)."""
        ttl = float(getattr(self.s, "st_risk_cache_ttl_s", 1800.0))
        cached = self._st_risk_cache.get(mint)
        if cached and ts - cached.get("ts", 0) <= ttl:
            return cached, "inline_fresh"
        if self._st_risk_budget_left(ts) > 0:
            try:
                risk = self.st_client.token_risk(mint)
                if risk.get("score") is not None or risk.get("flags"):
                    entry = {"score": risk.get("score"), "flags": risk.get("flags") or [], "ts": ts}
                    self._st_risk_cache[mint] = entry
                    return entry, "api"
                return risk, "api"
            except Exception as exc:
                self.journal.append({"type": "enrich_error", "mint": mint, "field": "st_risk",
                                     "error": str(exc)[:200], "ts": ts})
                if cached:
                    return cached, "inline_stale"
                return None, "error"
        # budget épuisé -> pas d'appel payant, on prend le cache même périmé
        self.journal.append({"type": "st_risk_budget_exhausted", "mint": mint, "ts": ts})
        if cached:
            return cached, "inline_stale"
        return None, "budget_exhausted"

    def _backfill_solanatracker(self, ts: float) -> int:
        """Filet Solana Tracker (gratuit 2500 req/mo) : 1 appel / 20 min max, rattrape les
        créations pump.fun manquées par le WS throttlé. Source 'solanatracker_backfill' :
        PAS de discovered_late -> les coins restent éligibles aux alertes."""
        if self.st_client is None:
            return 0
        if ts - self._st_last < 1200.0:  # 20 min entre deux appels (quota mensuel)
            return 0
        self._st_last = ts
        n = 0
        try:
            events = self.st_client.latest_pumpfun_events(limit=100)
            self.journal.append({"type": "st_backfill_debug",
                                 "items": self.st_client.last_stats.get("items", 0),
                                 "matched": self.st_client.last_stats.get("matched", 0),
                                 "markers": self.st_client.last_stats.get("markers", [])[:20],
                                 "ts": ts})
            for ev in events:
                # risk inline reçu gratuitement avec le backfill -> cache pour les décisions
                r = ev.get("st_risk") or {}
                if r.get("score") is not None or r.get("flags"):
                    self._st_risk_cache[ev["mint"]] = {"score": r.get("score"),
                                                       "flags": r.get("flags") or [], "ts": ts}
                if ev.get("pool") and ev["pool"] != "pump":
                    continue
                if self.conn.execute("SELECT 1 FROM coins WHERE mint=?", (ev["mint"],)).fetchone():
                    continue
                self.handle_new_token(ev)
                n += 1
            self.journal.append({"type": "st_backfill_ok", "events": len(events), "inserted": n, "ts": ts})
        except Exception as exc:
            self.journal.append({"type": "st_backfill_error", "error": str(exc)[:200], "ts": ts})
        return n

    def backfill_new_tokens(self, ts: float) -> int:
        """Backfill HTTP des nouveaux coins via l'API frontend de pump.fun (fenêtre glissante).

        Rattrape les créations manquées quand le flux WS PumpPortal est down (HTTP 502) :
        on page les derniers coins créés jusqu'à sortir de la fenêtre, on insère uniquement
        ceux inconnus de la base (INSERT OR IGNORE -> idempotent, pas de doublon avec le WS).
        """
        if self.pumpfun_api is None or not getattr(self.s, "new_token_backfill_enabled", True):
            return self._backfill_solanatracker(ts)
        window = getattr(self.s, "new_token_backfill_window_s", 7200.0)
        limit = getattr(self.s, "new_token_backfill_limit", 100)
        max_pages = getattr(self.s, "new_token_backfill_max_pages", 10)
        n = 0
        try:
            for page in range(max_pages):
                coins = self.pumpfun_api.latest_coins(limit=limit, offset=page * limit)
                if not coins:
                    break
                events = [coin_to_event(c) for c in coins]
                for ev in events:
                    if not ev["mint"] or ev["timestamp"] < ts - window:
                        continue  # hors fenêtre : jamais inséré en masse
                    if self.conn.execute("SELECT 1 FROM coins WHERE mint=?", (ev["mint"],)).fetchone():
                        continue  # déjà connu (WS ou backfill précédent)
                    self.handle_new_token(ev)
                    n += 1
                if min(e["timestamp"] for e in events) < ts - window:
                    break  # tri DESC : les pages suivantes seront encore plus vieilles
        except Exception as exc:
            # API pump.fun down (530/404) : on journalise (rate-limité) mais on NE BLOQUE PAS
            # le filet Solana Tracker qui tourne juste après (toujours exécuté).
            self._log_backfill_error(exc, ts)
        # Filet de secours : tokens boostés DexScreener (l'API pump.fun peut bloquer une IP datacenter
        # en 530/502). created_at = 1ère observation (pas de timestamp dispo) -> point de décision tardif mais honnête.
        if getattr(self.s, "new_token_backfill_boosts", True) and self.dexscreener is not None:
            try:
                boosts = self.dexscreener.latest_boosted_mints(
                    limit=getattr(self.s, "new_token_backfill_boosts_limit", 25)
                )
            except Exception as exc:
                self.journal.append({"type": "backfill_boosts_error", "error": str(exc), "ts": ts})
                boosts = []
            for b in boosts:
                mint = b.get("mint")
                if not mint:
                    continue
                if self.conn.execute("SELECT 1 FROM coins WHERE mint=?", (mint,)).fetchone():
                    continue
                self.handle_new_token({
                    "mint": mint, "name": b.get("name"), "symbol": b.get("symbol"),
                    "traderPublicKey": None, "timestamp": ts, "pool": "pump",
                    "source": "dexscreener_boosts",
                })
                n += 1
        if n:
            self.journal.append({"type": "backfill_new_tokens", "inserted": n, "ts": ts})
        n += self._backfill_solanatracker(ts)
        return n

    # poids approximatifs en crédits Helius par méthode (getTransaction=1, gSFA=10, gPA=10...)
    HELIUS_CREDIT_WEIGHTS = {"getTransaction": 1, "getSignaturesForAddress": 10,
                            "getProgramAccounts": 10, "getAccountInfo": 1, "getMultipleAccounts": 2,
                            "getTokenLargestAccounts": 1, "getBalance": 1, "getTokenAccountBalance": 1}

    def _helius_credit_update(self, ts: float) -> float:
        """Accumule les crédits Helius consommés AUJOURD'HUI (diff du compteur d'usage RPC,
        persisté en meta helius_cr_YYYY-MM-DD). Retourne le total du jour."""
        import datetime
        usage = getattr(getattr(self.rpc, "client", None), "usage", None) or {}
        delta = 0
        snap = self._usage_snapshot
        for key, n in usage.items():
            if "@helius" not in key or "#" in key:
                continue
            method = key.split("@")[0]
            w = self.HELIUS_CREDIT_WEIGHTS.get(method, 1)
            delta += w * max(0, n - snap.get(key, 0))
        self._usage_snapshot = dict(usage)
        if delta <= 0:
            key = "helius_cr_" + datetime.datetime.utcfromtimestamp(ts).strftime("%Y-%m-%d")
            try:
                return float(db.get_meta(self.conn, key) or 0)
            except Exception:
                return 0.0
        key = "helius_cr_" + datetime.datetime.utcfromtimestamp(ts).strftime("%Y-%m-%d")
        try:
            cur = float(db.get_meta(self.conn, key) or 0)
            total = cur + delta
            db.set_meta(self.conn, key, round(total, 1))
        except Exception:
            total = delta
        if ts - self._helius_cr_last_log > 3600:
            self._helius_cr_last_log = ts
            budget = int(getattr(self.s, "helius_daily_budget_credits", 28000))
            self.journal.append({"type": "helius_credits", "today": round(total, 1),
                                 "budget": budget, "ts": ts})
        return total

    def _helius_budget_left(self, ts: float) -> float:
        budget = float(getattr(self.s, "helius_daily_budget_credits", 28000))
        return budget - self._helius_credit_update(ts)

    def _log_backfill_error(self, exc: Exception, ts: float) -> None:
        """Journalise backfill_error au max 1 fois / 10 min (évite le spam quand l'API est down)."""
        if ts - self._last_backfill_err_log >= 600.0:
            self._last_backfill_err_log = ts
            self.journal.append({"type": "backfill_error", "error": str(exc)[:200], "ts": ts})

    async def _backfill_loop(self) -> None:
        """Backfill HTTP des nouveaux coins en tâche à part : ne bloque JAMAIS le cycle de polling."""
        interval = getattr(self.s, "new_token_backfill_interval_s", 60.0)
        while not self._stop.exists():
            await asyncio.sleep(interval)
            if self._stop.exists():
                break
            try:
                await asyncio.to_thread(self.backfill_new_tokens, time.time())
                self._api_last_ok_ts = time.time()  # l'API a répondu (JSON valide)
            except Exception as exc:  # API down : on journalise, on réessaiera au prochain cycle
                self._log_backfill_error(exc, time.time())
            self._check_api_health(time.time())

    TRADE_COINS_PER_CYCLE = 15  # backfill ciblé (coins > 6k$) : budget crédits RPC (Helius 1M/mois)
    TRADE_SIG_LIMIT = 8
    TRADE_TX_PER_COIN = 2
    TRADE_INTERVAL_S = 120.0  # backfill trades en tâche à part : ne bloque JAMAIS le cycle de polling
    # Backfill IMMÉDIAT au franchissement du seuil de décision (12k$) : 1 seul coin, le flux WS
    # trades (free) étant quasi muet, on ne peut pas attendre le cycle de 120 s pour avoir les
    # trades 6k->12k$ au moment de la décision. Budget : 1 getSignaturesForAddress + <= 50 getTransaction,
    # routé sur alchemy (Helius free 1M/mo réservé au polling).
    DECISION_SIG_LIMIT = 1000  # 1 appel getSignaturesForAddress(limit=1000) à la décision (10 crédits Helius)
    DECISION_TX_BUDGET = 25    # getTransaction sur les 25 plus ANCIENNES + les 25 plus RÉCENTES
    DECISION_TX_ALL = 100      # collecte 3 (logs per-coin) : à la décision, on traduit JUSQU'À
                               # 100 signatures non vues (1 crédit/tx). 500 explosait le rate limit
                               # Helius (429 en rafale, vu en live 08/12) -> 100 + pacing.
                               # Surchargeable par env DECISION_TX_ALL.
                               # (achat créateur/snipers/bundles + la poussée 6k->12k$ ; le flux WS
                               # trades étant quasi muet, les récentes manqueraient sinon à t0)

    async def _trades_loop(self) -> None:
        """Backfill des trades on-chain en tâche séparée (le flux WS couvre le live).

        Ne doit pas tourner dans poll_active : une sweep RPC lente (>60 s) créerait un faux trou.
        """
        while not self._stop.exists():
            await asyncio.sleep(self.TRADE_INTERVAL_S)
            if self._stop.exists():
                break
            if self._helius_budget_left(time.time()) <= 0:
                # mode éco : on saute le cycle (getSignaturesForAddress=10 crédits/coin) —
                # le flux WS logs continue de fournir les trades gratuitement
                continue
            try:
                await asyncio.to_thread(self._poll_trades, time.time())
            except Exception as exc:
                self.journal.append({"type": "trade_loop_error", "error": str(exc), "ts": time.time()})

    def _backfill_mint_now(self, mint, creator, ts) -> int:
        """Backfill immédiat d'un coin AU franchissement du seuil de décision — Phase 2.4 :
        1 getSignaturesForAddress(limit=1000) routé sur HELIUS (1 crédit, ~40 CU économisés sur
        Alchemy), puis getTransaction (1 crédit Helius) UNIQUEMENT sur les ~25 signatures les
        PLUS ANCIENNES (achat du créateur, snipers, bundles) — les récentes sont déjà là via
        le flux WS ou seront rattrapées par le backfill périodique.
        sigs_total et launch_burst (nb de signatures dans les 3 premiers slots) sont gratuits
        et stockés dans `signals`. Si les 1000 signatures sont atteintes -> couverture
        incomplète (meta trade_coverage_incomplete_<mint>) -> bundles_count affiché « — ».

        Collecte 3 : si le coin est couvert par les logs WS (meta logs_cov + WS connectée),
        l'historique COMPLET est déjà en base (coin_sigs) -> 0 appel getSignaturesForAddress
        et on traduit TOUTES les signatures non encore vues à t0 (historique complet à t0)."""
        logs_cov = (db.get_meta(self.conn, f"logs_cov_{mint}") == "1"
                    and self.logs_ws is not None and self.logs_ws.connected)
        budget_skip = self._helius_budget_left(ts) <= 0
        if budget_skip:
            self.journal.append({"type": "helius_budget_skip", "mint": mint, "where": "backfill_decision", "ts": ts})
        if logs_cov:
            sigs_meta = [
                {"signature": s, "slot": sl, "err": None}
                for s, sl in self.conn.execute(
                    "SELECT signature, slot FROM coin_sigs WHERE mint=? ORDER BY slot ASC", (mint,)
                ).fetchall()
            ]
            # Les logs ne poussent qu'à partir de la souscription : on rattrape l'avant-souscription
            # (lancement !) avec 1 appel getSignaturesForAddress(until=plus vieille sig connue).
            # SKIP en mode éco (budget Helius du jour atteint) : 0 crédit, on se contente des logs.
            if sigs_meta and not budget_skip:
                try:
                    older = self.rpc.recent_signatures_meta(
                        mint, limit=self.DECISION_SIG_LIMIT, until=sigs_meta[0]["signature"], prefer="helius")
                    known = {s["signature"] for s in sigs_meta}
                    sigs_meta = [s for s in older if s.get("signature") not in known] + sigs_meta
                except Exception as exc:
                    self.journal.append({"type": "backfill_error", "error": str(exc), "ts": ts})
        elif not budget_skip:
            sigs_meta = self.rpc.recent_signatures_meta(mint, limit=self.DECISION_SIG_LIMIT, prefer="helius")
        else:
            sigs_meta = []  # mode éco : pas de getSignaturesForAddress payant
        sigs = [s["signature"] for s in sigs_meta if not s.get("err")]  # tx en erreur ignorées
        db.insert_signal(self.conn, mint, ts, "sigs_total", float(len(sigs_meta)))
        slots = [s.get("slot") or 0 for s in sigs_meta]
        launch_burst = sum(1 for sl in slots if sl <= min(slots) + 2) if slots else 0
        db.insert_signal(self.conn, mint, ts, "launch_burst", float(launch_burst))
        # Version RELATIVE (invariante d'échelle) : avec les logs complets, le burst absolu
        # monte avec la popularité du coin (67-110 sur des coins sains) -> c'est la PART du
        # burst dans le total des signatures qui discrimine.
        if sigs_meta:
            db.insert_signal(self.conn, mint, ts, "launch_block_share",
                             float(launch_burst) / float(len(sigs_meta)))
        complete = logs_cov or len(sigs_meta) < self.DECISION_SIG_LIMIT  # logs = historique toujours complet
        db.set_meta(self.conn, f"trade_coverage_incomplete_{mint}", "0" if complete else "1")
        new_sigs = [
            s for s in sigs
            if not self.conn.execute(
                "SELECT 1 FROM trades WHERE signature=? AND mint=?", (s, mint)
            ).fetchone()
        ]
        if budget_skip:
            targets = []  # mode éco : plus de getTransaction payant à la décision
        elif logs_cov:
            # coin_sigs triées slot ASC (plus anciennes d'abord) : on traduit TOUTES les
            # signatures non vues (historique COMPLET à t0), plafond DECISION_TX_ALL
            targets = new_sigs[: self.DECISION_TX_ALL]
        else:
            # les plus anciennes sont en FIN de liste (recent_signatures = récentes d'abord) :
            # on prend les 25 plus anciennes (lancement) + les 25 plus récentes (poussée vers 12k$)
            targets = list(dict.fromkeys(new_sigs[-self.DECISION_TX_BUDGET:] + new_sigs[: self.DECISION_TX_BUDGET]))
        inserted = self._ingest_sigs(mint, creator, targets, ts, len(targets), prefer="helius")
        # synthèse journalisée : localise les pertes (targets vs inserted vs erreurs)
        self.journal.append({"type": "backfill_decision", "mint": mint, "logs_cov": int(logs_cov),
                             "sigs_total": len(sigs_meta), "targets": len(targets),
                             "inserted": inserted, "ts": ts})
        if sigs and not logs_cov:
            db.set_meta(self.conn, f"tsig_{mint}", sigs[-1])  # le backfill périodique continue d'ici
            if complete:
                db.set_meta(self.conn, f"tsigdone_{mint}", "1")  # début d'historique atteint
        # Features "bloc de lancement" (MESURE uniquement, pas de règle live) : buyers distincts
        # dans les 3 premiers slots, et buyers dans le même slot que l'achat du créateur.
        self._launch_block_signals(mint, sigs_meta, ts)
        self.conn.commit()
        return inserted

    def _launch_block_signals(self, mint, sigs_meta, ts) -> None:
        """Calcule launch_block_buyers / same_slot_as_dev depuis les slots des signatures
        (getSignaturesForAddress) + les trades déjà parsés (signature -> trader). 0 crédit RPC.
        Stockés dans `signals`, évalués par eval-rugs — PAS de règle de rug live pour l'instant."""
        sig_slot = {s["signature"]: s.get("slot") or 0 for s in sigs_meta}
        rows = self.conn.execute(
            "SELECT signature, trader, is_creator FROM trades WHERE mint=?", (mint,)
        ).fetchall()
        with_slot = [(sig_slot[sig], trader, ic) for sig, trader, ic in rows
                     if trader and sig in sig_slot]
        if not with_slot:
            return
        first_slot = min(sl for sl, _, _ in with_slot)
        launch_buyers = len({t for sl, t, _ in with_slot if sl <= first_slot + 2})
        db.insert_signal(self.conn, mint, ts, "launch_block_buyers", float(launch_buyers))
        dev_slots = [sl for sl, _, ic in with_slot if ic]
        if dev_slots:
            dev_slot = min(dev_slots)
            same = len({t for sl, t, ic in with_slot if sl == dev_slot and not ic})
            db.insert_signal(self.conn, mint, ts, "same_slot_as_dev", float(same))

    def _on_log_sig(self, mint, signature, slot, err, ts, logs=None) -> None:
        """Réception d'une signature via les logs WS du programme (collecte 3, 0 crédit) :
        - on stocke la signature (coin_sigs) et on marque le coin couvert ;
        - si un log contient le TradeEvent Anchor (Program data: e445a52e...) -> on insère
          le trade AVEC ses montants exacts, 0 getTransaction (la sig est alors "traitée")."""
        if err:
            return  # transaction en erreur : ignorée (comme recent_signatures)
        db.insert_coin_sig(self.conn, signature=signature, mint=mint, slot=slot, ts=ts)
        if db.get_meta(self.conn, f"logs_cov_{mint}") != "1":
            db.set_meta(self.conn, f"logs_cov_{mint}", "1")
        from . import txparse
        for line in logs or []:
            ev = txparse.parse_trade_event_log(line, expected_mint=mint)
            if ev is None:
                continue
            crow = self.conn.execute("SELECT creator FROM coins WHERE mint=?", (mint,)).fetchone()
            creator = crow[0] if crow else None
            db.insert_trade(self.conn, signature=signature, mint=mint, ts=ts,
                            side=ev["side"], sol_amount=ev["sol_amount"],
                            token_amount=ev["token_amount"], trader=ev["trader"],
                            is_creator=int(ev["trader"] == creator) if creator else 0)
            break  # un TradeEvent par tx

    def _ingest_sigs(self, mint, creator, sigs, ts, budget, prefer="helius") -> int:
        """Télécharge et insère les trades des signatures `sigs` (max `budget` getTransaction).
        Gros budgets (backfill décision logs) : pacing + 1 retry sur 429 (Helius free ~10 rps,
        une rafale de 500 -> 429 constatés en live 08/12)."""
        inserted = 0
        big = budget > 50
        for i, sig in enumerate(sigs[:budget]):
            if big and i and i % 25 == 0:
                time.sleep(0.5)  # ménage le rate limit entre les rafales
            try:
                tx = self.rpc.get_transaction(sig, prefer=prefer)
            except Exception as exc:
                if "429" in str(exc):  # rate limit : on attend et on réessaie UNE fois
                    time.sleep(1.0)
                    try:
                        tx = self.rpc.get_transaction(sig, prefer=prefer)
                    except Exception as exc2:
                        self.journal.append({"type": "trade_tx_error", "mint": mint, "sig": sig,
                                             "error": str(exc2), "ts": ts})
                        continue
                else:
                    self.journal.append({"type": "trade_tx_error", "mint": mint, "sig": sig,
                                         "error": str(exc), "ts": ts})
                    continue
            if not tx:
                continue
            try:
                trades = txparse.parse_trade_tx(tx)
            except Exception as exc:  # une tx mal formée ne bloque pas la boucle
                self.journal.append({"type": "trade_parse_error", "mint": mint, "sig": sig,
                                     "error": str(exc), "ts": ts})
                continue
            for t in trades:
                if db.insert_trade(
                    self.conn, signature=sig, mint=mint, ts=tx.get("blockTime") or ts,
                    side=t["side"], sol_amount=t["sol_amount"], token_amount=t["token_amount"],
                    trader=t["trader"], is_creator=int(t["trader"] == creator),
                    is_bundle=int(t["is_bundle"]), commit=False,  # 1 commit par sweep
                ):
                    inserted += 1
                # upsert des flags : si le WS a inséré la signature en premier (sans flags),
                # le parse RPC complète is_creator/is_bundle (détection bundle non masquée)
                db.update_trade_flags(
                    self.conn, signature=sig,
                    is_creator=int(t["trader"] == creator), is_bundle=int(t["is_bundle"]),
                )
        return inserted

    def _poll_trades(self, ts: float) -> None:
        """Lecture des trades on-chain, UNIQUEMENT sur les coins « chauds » (créés < 2 h ou avec un
        instantané < 6 h), LES PLUS RÉCENTS D'ABORD : les vieux coins morts ne produiront plus
        d'appels getTransaction (429).

        Curseur de marche arrière (`until`, stocké en meta tsig_<mint>) : même si un coin n'est
        sondé que tardivement (round-robin), on remonte son historique signature par signature ->
        aucun trade de lancement n'est perdu (le flux WS trades peut être down)."""
        # Correction T->T+30 min : les coins 'rug' avec une décision 12k$ < 30 min restent
        # backfillés (trades) -> creator_sold_10m de la ground truth reste mesurable.
        decision_label = f"mcap_{int(self.s.mcap_thresholds_usd[0])}"
        rows = self.conn.execute(
            "SELECT mint, creator FROM coins WHERE (status IN ('active','migrated') OR mint IN "
            "(SELECT DISTINCT mint FROM snapshots WHERE trigger=? AND ts > ?)) "
            "AND (curve_type IS NULL OR curve_type='standard') AND ("
            "  created_at > ?"
            "  OR mint IN (SELECT DISTINCT mint FROM snapshots WHERE ts > ?)"
            ") ORDER BY created_at DESC",
            (decision_label, ts - 1800, ts - 7200, ts - 21600),
        ).fetchall()
        # Ciblage collecte 2 : on ne backfill les trades que des coins ayant franchi le seuil de
        # vélocité (6k$) — les autres sont 'out' et ne nous intéressent pas (économie de crédits RPC).
        # Éligibilité persistante : snapshot en base avec mcap >= 6k$ (survit aux redémarrages,
        # contrairement à _last_mcap qui est vide juste après un restart) OU mcap récente en mémoire.
        vel = getattr(self.s, "velocity_mcap_usd", 6000.0)
        rows = [
            r for r in rows
            if (self._last_mcap.get(r[0]) or 0.0) >= vel
            or self.conn.execute(
                "SELECT 1 FROM snapshots WHERE mint=? AND mcap_usd>=? LIMIT 1", (r[0], vel)
            ).fetchone()
        ]
        if not rows:
            return
        # Priorité backfill : les coins les PLUS PROCHES du seuil de décision (12k$) d'abord.
        # Le flux WS trades PumpPortal (free) est quasi muet (~1 event/min + read-timeouts),
        # donc le backfill est le filet principal : un coin qui franchit 6k$->12k$ vite doit être
        # sondé DANS le cycle courant, pas après les vieux coins froids.
        mints = [r[0] for r in rows]
        q = ",".join("?" * len(mints))
        best = dict(self.conn.execute(
            f"SELECT mint, MAX(mcap_usd) FROM snapshots WHERE mint IN ({q}) GROUP BY mint", mints
        ).fetchall())
        rows.sort(key=lambda r: -max(self._last_mcap.get(r[0]) or 0.0, best.get(r[0]) or 0.0))
        start = self._trade_cycle % len(rows)
        self._trade_cycle += 1
        subset = (rows[start:] + rows[:start])[: self.TRADE_COINS_PER_CYCLE]
        total_sigs = total_new = total_inserted = total_walked = 0
        logs_on = self.logs_ws is not None and self.logs_ws.connected
        for mint, creator in subset:
            # Collecte 3 : coin couvert par les logs WS -> signatures déjà en base (coin_sigs),
            # 0 appel getSignaturesForAddress (10 crédits économisés) ; on ne fait que les
            # getTransaction des signatures pas encore traduites. Pas de curseur `until` :
            # les logs donnent l'historique complet depuis la création.
            logs_path = logs_on and db.get_meta(self.conn, f"logs_cov_{mint}") == "1"
            if logs_path:
                sigs = db.get_unprocessed_coin_sigs(self.conn, mint, limit=self.TRADE_SIG_LIMIT)
            else:
                if db.get_meta(self.conn, f"tsigskip_{mint}"):
                    continue  # 3 erreurs consécutives -> on arrête de réessayer ce coin
                try:
                    sigs = self.rpc.recent_signatures(mint, limit=self.TRADE_SIG_LIMIT)
                except Exception as exc:
                    n = self._sig_errs.get(mint, 0) + 1
                    self._sig_errs[mint] = n
                    if n >= 3:
                        db.set_meta(self.conn, f"tsigskip_{mint}", "1")
                    self.journal.append({"type": "trade_poll_error", "mint": mint, "error": str(exc), "ts": ts})
                    continue
            total_sigs += len(sigs)
            new_sigs = [
                s for s in sigs
                if not self.conn.execute(
                    "SELECT 1 FROM trades WHERE signature=? AND mint=?", (s, mint)
                ).fetchone()
            ]
            total_new += len(new_sigs)
            total_inserted += self._ingest_sigs(mint, creator, new_sigs, ts, self.TRADE_TX_PER_COIN)
            if logs_path or not sigs:
                continue
            # curseur de marche arrière dans l'historique du coin
            cursor = db.get_meta(self.conn, f"tsig_{mint}")
            if cursor is None:
                db.set_meta(self.conn, f"tsig_{mint}", sigs[-1])  # signature la plus vieille du page récent
                if len(sigs) < self.TRADE_SIG_LIMIT:
                    db.set_meta(self.conn, f"tsigdone_{mint}", "1")  # historique déjà complet
                continue
            if db.get_meta(self.conn, f"tsigdone_{mint}"):
                continue  # début d'historique atteint, plus rien à remonter
            try:
                older = self.rpc.recent_signatures(mint, limit=self.TRADE_SIG_LIMIT, until=cursor)
            except Exception as exc:
                # "bad parameter" sur until -> le curseur ne doit JAMAIS bloquer en boucle :
                # après 3 erreurs on abandonne la marche arrière pour ce coin
                n = self._sig_errs.get(mint, 0) + 1
                self._sig_errs[mint] = n
                if n >= 3:
                    db.set_meta(self.conn, f"tsigdone_{mint}", "1")
                self.journal.append({"type": "trade_poll_error", "mint": mint, "until": cursor,
                                     "error": str(exc), "ts": ts})
                continue
            total_sigs += len(older)
            total_walked += len(older)
            new_older = [
                s for s in older
                if not self.conn.execute(
                    "SELECT 1 FROM trades WHERE signature=? AND mint=?", (s, mint)
                ).fetchone()
            ]
            total_new += len(new_older)
            total_inserted += self._ingest_sigs(mint, creator, new_older, ts, self.TRADE_TX_PER_COIN)
            if older:
                db.set_meta(self.conn, f"tsig_{mint}", older[-1])
                if len(older) < self.TRADE_SIG_LIMIT:
                    db.set_meta(self.conn, f"tsigdone_{mint}", "1")
        self.conn.commit()
        self.journal.append({"type": "trade_poll_summary", "coins": len(subset), "sigs": total_sigs,
                             "new": total_new, "inserted": total_inserted, "walked": total_walked,
                             "ts": ts})

    WS_READ_TIMEOUT_S = 180.0  # aucun événement pendant ce délai = connexion zombie -> on force la reconnexion

    async def _with_read_timeout(self, agen, timeout_s: float):
        """Itère les événements du flux ; lève TimeoutError si aucun événement pendant
        timeout_s (connexion ouverte mais muette), ce qui force la reconnexion."""
        it = agen.__aiter__()
        while True:
            try:
                yield await asyncio.wait_for(it.__anext__(), timeout_s)
            except StopAsyncIteration:
                return

    async def _ws_loop(self) -> None:
        """Flux créations + migrations. Le flux trades a sa propre connexion (_ws_trade_loop)."""
        backoff = 1.0
        n_events = 0
        last_stats = time.time()
        while not self._stop.exists():
            try:
                async for event in self._with_read_timeout(
                    self.pumpportal.subscribe(topics=("subscribeNewToken", "subscribeMigration")),
                    self.WS_READ_TIMEOUT_S,
                ):
                    if self._stop.exists():
                        break
                    n_events += 1
                    self._ws_last_seen["tokens"] = time.time()
                    kind = route_event(event)
                    if kind == "migration":
                        self.handle_migration(event)
                    elif kind == "trade":
                        self.handle_trade(event)
                    elif kind == "new_token":
                        self.handle_new_token(event)
                    now = time.time()
                    if now - last_stats >= 60:
                        self.journal.append({"type": "ws_stats", "stream": "tokens", "events": n_events, "ts": now})
                        n_events = 0
                        last_stats = now
                backoff = 1.0  # flux terminé proprement : on reconnecte tout de suite
                await asyncio.sleep(1.0)
            except asyncio.TimeoutError:  # connexion zombie (ouverte mais muette) : reconnexion forcée
                self.journal.append({"type": "ws_read_timeout", "stream": "tokens", "ts": time.time()})
                await asyncio.sleep(backoff)
                backoff = next_backoff(backoff, max_backoff=10.0)  # découverte critique : trou WS max 10 s
            except Exception as exc:  # connexion tombée : on note le trou et on reconnecte
                self.journal.append({
                    "type": "ws_error",
                    "stream": "tokens",
                    "error": f"{type(exc).__name__}: {exc}",
                    "ts": time.time(),
                })
                await asyncio.sleep(backoff)
                backoff = next_backoff(backoff, max_backoff=10.0)  # découverte critique : trou WS max 10 s

    async def _ws_trade_loop(self) -> None:
        """Flux trades sur une connexion dédiée : volume élevé, ne doit pas faire tomber le flux tokens.

        Bornes mémoire : on ne garde que les trades des coins suivis (filtrés), et les inserts
        sont groupés par lots de 100 (1 commit par lot au lieu d'un commit par trade)."""
        backoff = 1.0
        n_events = n_trades = 0
        last_stats = time.time()
        last_flush = time.time()  # flush temporel : un lot < 100 doit être commité même en flux faible
        pending = []

        async def periodic_flush():
            # Silence du flux (aucun événement) : commit quand même le pending toutes les 5 s,
            # sinon les derniers trades resteraient en mémoire jusqu'à la reconnexion (180 s).
            nonlocal n_trades, last_flush
            while not self._stop.exists():
                await asyncio.sleep(5.0)
                if pending:
                    n_trades += self._flush_trades(pending)
                    pending.clear()
                    last_flush = time.time()

        flusher = asyncio.create_task(periodic_flush())
        while not self._stop.exists():
            try:
                async for event in self._with_read_timeout(
                    self.pumpportal.subscribe(topics=("subscribeTrade",)),
                    self.WS_READ_TIMEOUT_S,
                ):
                    if self._stop.exists():
                        break
                    n_events += 1
                    self._ws_last_seen["trades"] = time.time()
                    # stats AVANT le filtre des coins suivis : ws_stats mesure la vie du flux, pas le volume utile
                    now = time.time()
                    if now - last_stats >= 60:
                        self.journal.append({"type": "ws_stats", "stream": "trades",
                                             "events": n_events, "inserted": n_trades, "ts": now})
                        n_events = n_trades = 0
                        last_stats = now
                    mint = event.get("mint")
                    if mint not in self._tracked_mints:
                        continue  # coin non suivi : on ignore (sinon le flux global ferait exploser la mémoire)
                    if route_event(event) == "trade":
                        pending.append(event)
                        # flush par lot de 100 OU toutes les 5 s : sinon en flux faible
                        # (< 100 events) les trades resteraient en mémoire, jamais commités
                        if len(pending) >= 100 or now - last_flush >= 5.0:
                            n_trades += self._flush_trades(pending)
                            pending.clear()
                            last_flush = now
                if pending:
                    n_trades += self._flush_trades(pending)
                    pending.clear()
                backoff = 1.0
                await asyncio.sleep(1.0)
            except asyncio.TimeoutError:  # connexion zombie (ouverte mais muette) : reconnexion forcée
                if pending:  # ne pas garder des trades non commités à travers la reconnexion
                    n_trades += self._flush_trades(pending)
                    pending.clear()
                self.journal.append({"type": "ws_read_timeout", "stream": "trades", "ts": time.time()})
                await asyncio.sleep(backoff)
                backoff = next_backoff(backoff, max_backoff=10.0)  # découverte critique : trou WS max 10 s
            except Exception as exc:
                if pending:
                    n_trades += self._flush_trades(pending)
                    pending.clear()
                self.journal.append({
                    "type": "ws_error",
                    "stream": "trades",
                    "error": f"{type(exc).__name__}: {exc}",
                    "ts": time.time(),
                })
                await asyncio.sleep(backoff)
                backoff = next_backoff(backoff, max_backoff=10.0)  # découverte critique : trou WS max 10 s
        flusher.cancel()  # la boucle principale ne sort que sur STOP

    async def _poll_loop(self) -> None:
        while not self._stop.exists():
            t0 = time.time()
            try:
                await self.poll_active(time.time())
            except Exception as exc:
                # JAMAIS laisser la boucle mourir silencieusement (vu en live 09/12 : poll loop
                # morte 1 h sans aucun symptôme hormis l'absence de snapshots)
                self.journal.append({"type": "poll_loop_error", "error": str(exc), "ts": time.time()})
            dt = time.time() - t0
            if dt > 90:  # watchdog : un cycle qui bloque > 90 s doit être visible
                self.journal.append({"type": "poll_slow", "duration_s": round(dt, 1), "ts": time.time()})
            await asyncio.sleep(self.s.poll_interval_s)

    @property
    def conn(self):
        """Connexion SQLite du thread courant (WAL : multi-connexions sûres).
        Base :memory: (tests) -> connexion partagée (une seule connexion possible)."""
        if self._shared_conn is not None:
            return self._shared_conn
        c = getattr(self._tls, "conn", None)
        if c is None:
            # init=False : le schéma est déjà en place (connexion principale) — évite une
            # prise de verrou écriture (init_db) à chaque nouveau thread -> "database is locked"
            c = db.connect(self._db_path, init=False)
            self._tls.conn = c
        return c

    async def _alive_loop(self) -> None:
        """Heartbeat : un event 'alive' toutes les 60 s -> doctor détecte toute boucle morte (< 3 min)."""
        while not self._stop.exists():
            await asyncio.sleep(60.0)
            self.journal.append({"type": "alive", "ts": time.time()})

    async def run(self) -> None:
        tasks = [
            asyncio.create_task(self._ws_loop()),
            asyncio.create_task(self._ws_trade_loop()),
            asyncio.create_task(self._poll_loop()),
            asyncio.create_task(self._trades_loop()),
            asyncio.create_task(self._alive_loop()),
        ]
        backfill_on = (self.pumpfun_api is not None and getattr(self.s, "new_token_backfill_enabled", True)) \
            or self.st_client is not None  # le filet ST tourne même si l'API pump.fun est désactivée
        if backfill_on:
            tasks.append(asyncio.create_task(self._backfill_loop()))
        if self.logs_ws is not None:
            tasks.append(asyncio.create_task(self.logs_ws.run(lambda: self._stop.exists())))

        async def watch_stop():
            # STOP doit être honoré même si une boucle WS est bloquée sans événement entrant
            while not self._stop.exists():
                await asyncio.sleep(1.0)
            for t in tasks:
                t.cancel()

        await asyncio.gather(*tasks, watch_stop(), return_exceptions=True)
