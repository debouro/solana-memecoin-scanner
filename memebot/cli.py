"""Point d'entrée : python3 -m memebot.cli <commande>.

Commandes : init-db, collect, bot, analyze, validate, profile, daily-check, test-rpc, classify, enrich-meta.
"""

import argparse
import logging

from .config import Settings
from .paper_guard import assert_paper_mode


def main(argv=None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # httpx logge les URL complètes (token Telegram compris) -> on coupe
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(prog="memebot")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-db", help="créer la base SQLite")
    sub.add_parser("collect", help="lancer le collecteur pump.fun (arrêt propre via fichier STOP)")
    sub.add_parser("bot", help="lancer le panneau Telegram")
    sub.add_parser("analyze", help="analyse hors ligne : étiquettes, signaux, verdict")
    sub.add_parser("daily-check", help="rapport de santé de la collecte")
    p_doc = sub.add_parser("doctor", help="diagnostic RAPIDE (10 s) : flux logs, snapshots, erreurs, alertes récentes")
    p_doc.add_argument("--db", default=None, help="chemin de la base (défaut: .env)")
    sub.add_parser("classify", help="reclasse le type de courbe des coins non classés (batch RPC, lecture seule)")
    sub.add_parser("validate", help="valide la cohérence de la base collectée (lecture seule, avant analyze)")
    sub.add_parser("profile", help="profil des gems : compare les features à t0 entre gems et dead (après analyze)")
    sub.add_parser("enrich-meta", help="enrichit HORS LIGNE les métadonnées IPFS des coins via gateways publics (après collecte)")
    p_test = sub.add_parser("test-rpc", help="diagnostic live : signatures + parsing d'une tx pour un mint")
    p_test.add_argument("mint")
    p_audit = sub.add_parser("audit", help="audit de complétude : API pump.fun vs base locale (lecture seule)")
    p_audit.add_argument("--window-hours", type=float, default=24.0)
    p_ah = sub.add_parser("audit-holders", help="audit holders : stats trades (t_decision) vs on-chain getTokenLargestAccounts (lecture seule)")
    p_ah.add_argument("--db", default=None, help="base à lire (défaut: celle du .env ; ex: une copie .backup)")
    p_ah.add_argument("--limit", type=int, default=50)
    p_ah.add_argument("--hours", type=float, default=6.0, help="fenêtre des dernières décisions 12k$ à auditer")
    p_er = sub.add_parser("eval-rugs", help="évalue chaque règle du filtre rug vs une vérité terrain indépendante (drawdown 15 min / dump créateur)")
    p_er.add_argument("--db", default=None, help="base à lire (défaut: celle du .env ; ex: une copie .backup)")
    p_er.add_argument("--tier", default="mcap_12000", help="palier de décision évalué (mcap_12000, mcap_15000, mcap_20000) — features recalculées point-in-time à ce palier")
    # --db uniforme sur les commandes d'analyse hors ligne (le .env écrase l'env hérité,
    # donc DATABASE_PATH=... ne marcherait pas : il faut un vrai flag)
    for _name in ("analyze", "daily-check", "classify", "validate", "profile", "audit"):
        sub.choices[_name].add_argument("--db", default=None,
                                        help="base à lire (défaut: celle du .env ; ex: une copie .backup)")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    assert_paper_mode(settings)

    if args.cmd == "init-db":
        from . import db

        db.connect(settings.database_path)
        print(f"Base initialisée : {settings.database_path}")
    elif args.cmd == "collect":
        import asyncio
        import signal

        def _on_sigterm(signum, frame):
            # arrêt propre sur SIGTERM (ex: pkill, systemd) : on quitte, le finally
            # libère le verrou. On ne pose PAS le fichier STOP : il resterait sur le
            # disque et bloquerait tous les redémarrages auto ultérieurs (crash-loop).
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, _on_sigterm)

        from . import db
        from .collector import Collector, InstanceLock
        from .journal import Journal
        from .sources.coingecko import CoinGeckoSource
        from .sources.dexscreener import DexScreenerSource
        from .sources.pumpfun_api import PumpFunApiSource
        from .sources.pumpportal_ws import PumpPortalSource
        from .sources.solana_rpc import SolanaRpcSource

        lock = InstanceLock("memebot.lock")
        if not lock.acquire():
            raise SystemExit("Une autre instance tourne déjà (fichier verrou memebot.lock présent).")
        try:
            conn = db.connect(settings.database_path)
            # version du code dans la base -> segmentation période par période des analyses
            import subprocess
            try:
                head = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                                      capture_output=True, text=True, timeout=5).stdout.strip()
            except Exception:
                head = "?"
            db.set_meta(conn, "code_head", head)
            db.set_meta(conn, "started_at", str(__import__("time").time()))
            collector = Collector(
                settings,
                conn,
                Journal(settings.journal_dir),
                PumpPortalSource(settings.pumpportal_ws_url),
                SolanaRpcSource(settings.solana_rpc_urls, settings.pumpfun_program_id, settings.request_timeout_s),
                DexScreenerSource(settings.dexscreener_base_url, settings.request_timeout_s, settings.dexscreener_max_addresses),
                CoinGeckoSource(settings.coingecko_base_url, settings.request_timeout_s),
                PumpFunApiSource(settings.pumpfun_api_urls, settings.request_timeout_s),
            )
            asyncio.run(collector.run())
        finally:
            lock.release()
    elif args.cmd == "bot":
        from . import db
        from .telegram_bot import build_application

        conn = db.connect(settings.database_path)
        build_application(settings, conn).run_polling()
    elif args.cmd == "analyze":
        from . import analyze, db

        conn = db.connect(args.db or settings.database_path)
        n_labels = analyze.run_labels(conn, settings)
        n_signals = analyze.run_signals(conn, settings)
        result = analyze.run_verdict(conn, settings)
        print(f"Étiquettes : {n_labels} | signaux : {n_signals} | verdict : {result.verdict.value}")
    elif args.cmd == "test-rpc":
        from . import txparse
        from .sources.solana_rpc import SolanaRpcSource

        rpc = SolanaRpcSource(settings.solana_rpc_urls, settings.pumpfun_program_id, settings.request_timeout_s)
        addr = rpc.bonding_curve_address(args.mint)
        print(f"bonding curve: {addr}")
        raw = rpc.get_bonding_curve(args.mint)
        print(f"compte bonding curve: {'présent' if raw else 'ABSENT'}")
        if raw:
            from memebot import bonding
            print(f"  len={len(raw)} head={raw[:8].hex()}")
            bc = bonding.parse_bonding_curve(raw)
            print(f"  vtr={bc.virtual_token_reserves} vsr={bc.virtual_sol_reserves} "
                  f"rtr={bc.real_token_reserves} rsr={bc.real_sol_reserves}")
            print(f"  supply={bc.token_total_supply} complete={bc.complete} "
                  f"type={bonding.classify_curve(bc)} standard_prouvee={bonding.is_standard_curve(bc)}")
            if not bonding.is_standard_curve(bc):
                print(f"  diag: {bonding.curve_diag(bc)}")
            mcap_sol, _ = bonding.market_cap(bc, None)
            print(f"  mcap calculee (SOL): {mcap_sol}")
        from .sources.coingecko import CoinGeckoSource
        from .sources.dexscreener import DexScreenerSource
        gecko = CoinGeckoSource(settings.coingecko_base_url, settings.request_timeout_s)
        dex = DexScreenerSource(settings.dexscreener_base_url, settings.request_timeout_s, settings.dexscreener_max_addresses)
        try:
            print(f"  SOL/USD (coingecko): {gecko.sol_price_usd()}")
        except Exception as exc:
            print(f"  coingecko ERREUR: {exc}")
        pair = dex.token_prices([args.mint]).get(args.mint)
        if pair:
            print(f"  dexscreener: priceUsd={pair.get('priceUsd')} marketCap={pair.get('marketCap')} "
                  f"liquidity={pair.get('liquidity')} dex={pair.get('dexId')}")
        else:
            print("  dexscreener: aucune paire")
        sigs = rpc.recent_signatures(args.mint, limit=5)
        print(f"signatures récentes: {len(sigs)}")
        for s in sigs[:3]:
            try:
                tx = rpc.get_transaction(s)
            except Exception as exc:
                print(f"  {s[:16]}... getTransaction ERREUR: {exc}")
                continue
            trades = txparse.parse_trade_tx(tx) if tx else []
            print(f"  {s[:16]}... -> {trades[:2] if trades else 'aucun trade pump.fun détecté'}")
        if sigs:
            try:
                tx = rpc.get_transaction(sigs[0])
            except Exception as exc:
                tx = None
            if tx:
                txobj = tx.get("transaction")
                if isinstance(txobj, list) and len(txobj) > 1 and isinstance(txobj[1], dict):
                    msg = txobj[1]
                elif isinstance(txobj, dict):
                    msg = txobj.get("message") or {}
                else:
                    msg = {}
                ixs = list((msg or {}).get("instructions", []))
                for inner in (tx.get("meta") or {}).get("innerInstructions", []):
                    ixs.extend(inner.get("instructions", []))
                progs = {}
                for ix in ixs:
                    progs[ix.get("programId")] = progs.get(ix.get("programId"), 0) + 1
                print(f"debug tx[0]: {len(ixs)} instructions, programIds: {progs}")
                for ix in ixs:
                    if ix.get("programId") == txparse.PUMPFUN_PROGRAM_ID:
                        for data in txparse.ix_data_candidates(ix):
                            print(f"  pumpfun ix data[:8]={data[:8].hex()} len={len(data)} "
                                  f"buy={data[:8] == txparse.BUY_DISCRIMINATOR} "
                                  f"sell={data[:8] == txparse.SELL_DISCRIMINATOR}")
                        break
    elif args.cmd == "audit":
        from . import audit, db
        from .sources.pumpfun_api import PumpFunApiSource

        conn = db.connect(args.db or settings.database_path)
        api = PumpFunApiSource(settings.pumpfun_api_urls, settings.request_timeout_s)
        report = audit.audit_coverage(conn, api, window_s=args.window_hours * 3600.0)
        print(audit.format_report(report))
    elif args.cmd == "audit-holders":
        from . import audit_holders, db
        from .sources.solana_rpc import SolanaRpcSource

        conn = db.connect(args.db or settings.database_path)
        rpc = SolanaRpcSource(settings.solana_rpc_urls, settings.pumpfun_program_id, settings.request_timeout_s)
        report = audit_holders.audit_holders(conn, rpc, limit=args.limit, hours=args.hours)
        print(audit_holders.format_report(report))
    elif args.cmd == "eval-rugs":
        from . import db, rug_eval

        conn = db.connect(args.db or settings.database_path)
        n = rug_eval.compute_ground_truth(conn, tier=args.tier)
        report = rug_eval.eval_rules(conn, tier=args.tier)
        print(rug_eval.format_report(report))
        print(f"(vérité terrain calculée sur {n} coins)")
        # section labels manuels (boutons Telegram 'rug test') si présents
        manual = rug_eval.manual_label_report(conn, tier=args.tier)
        if manual["n_labels"]:
            print()
            print(rug_eval.format_manual_report(manual))
    elif args.cmd == "daily-check":
        from . import db
        from .daily_check import daily_check, format_report

        conn = db.connect(args.db or settings.database_path)
        print(format_report(daily_check(conn, settings.journal_dir, args.db or settings.database_path)))
    elif args.cmd == "doctor":
        # Diagnostic rapide (~10 s) : ne lit que les 10 dernières minutes de journal + compteurs DB
        import time as _time
        from . import db
        from .journal import Journal

        conn = db.connect(args.db or settings.database_path)
        now = _time.time()
        dec_label = f"mcap_{int(settings.mcap_thresholds_usd[0])}"
        snaps_10m = conn.execute("SELECT COUNT(*) FROM snapshots WHERE ts > ?", (now - 600,)).fetchone()[0]
        dec_60m = conn.execute("SELECT COUNT(*) FROM snapshots WHERE trigger=? AND ts > ?",
                               (dec_label, now - 3600)).fetchone()[0]
        gaps_10m = conn.execute("SELECT COUNT(*) FROM gaps WHERE end_ts > ?", (now - 600,)).fetchone()[0]
        coins_10m = conn.execute("SELECT COUNT(*) FROM coins WHERE created_at > ?", (now - 600,)).fetchone()[0]
        errs = {"poll_error": 0, "trade_loop_error": 0, "alert_error": 0, "ws_error": 0,
                "logs_ws_down": 0, "poll_loop_error": 0}
        alerts_10m = 0
        last_ws_age = None
        last_alive = None
        for ev in Journal(settings.journal_dir).iter_events():
            t = ev.get("type")
            ts = ev.get("ts") or 0
            if t == "alive":
                last_alive = ts
                continue
            if ts < now - 600:
                continue
            if t in errs:
                errs[t] += 1
            elif t == "alert_sent":
                alerts_10m += 1
            elif t == "logs_ws_connected":
                last_ws_age = now - ts

        def mark(ok, msg):
            print(("✅ " if ok else "❌ ") + msg)

        print(f"--- doctor à {_time.strftime('%H:%M:%S', _time.localtime(now))} (fenêtre 10 min) ---")
        mark(coins_10m > 0, f"nouveaux coins: {coins_10m}")
        mark(snaps_10m > 0, f"snapshots: {snaps_10m}")
        if last_ws_age is not None:
            mark(last_ws_age < 600, f"logs WS reconnectée il y a {int(last_ws_age)} s")
        else:
            # pas de (re)connexion dans la fenêtre : OK si aucune déconnexion et heartbeat frais
            mark(errs["logs_ws_down"] == 0 and last_alive is not None and now - last_alive < 180,
                 "logs WS (connexion persistante, 0 down)" if errs["logs_ws_down"] == 0 else "logs WS down")
        mark(errs["logs_ws_down"] == 0, f"logs_ws_down: {errs['logs_ws_down']}")
        mark(errs["poll_error"] < 5, f"poll_error: {errs['poll_error']}")
        mark(errs["trade_loop_error"] == 0, f"trade_loop_error: {errs['trade_loop_error']}")
        mark(gaps_10m == 0, f"nouveaux trous: {gaps_10m}")
        mark(last_alive is not None and now - last_alive < 180,
             f"heartbeat alive il y a {int(now - last_alive) if last_alive else '?'} s" if last_alive else "pas de heartbeat (collecteur mort ?)")
        print(f"ℹ️ décisions 12k (60 min): {dec_60m} · alertes envoyées (10 min): {alerts_10m}")
    elif args.cmd == "validate":
        from . import db
        from .validate import format_report, validate_db

        conn = db.connect(args.db or settings.database_path)
        print(format_report(validate_db(conn)))
    elif args.cmd == "profile":
        from . import db
        from .profile import format_profile, gem_profile

        conn = db.connect(args.db or settings.database_path)
        print(format_profile(gem_profile(conn)))
    elif args.cmd == "enrich-meta":
        from . import db
        from .journal import Journal
        from .meta_enrich import enrich_coins
        from .sources.ipfs import IpfsGatewaySource

        conn = db.connect(settings.database_path)
        ipfs = IpfsGatewaySource(settings.ipfs_gateways, settings.request_timeout_s)
        enrich_coins(conn, ipfs, limit=settings.meta_enrich_limit,
                     sleep_s=settings.meta_enrich_sleep_s, journal=Journal(settings.journal_dir))
    elif args.cmd == "classify":
        from . import db
        from .collector import backfill_curve_types
        from .sources.solana_rpc import SolanaRpcSource

        conn = db.connect(args.db or settings.database_path)
        rpc = SolanaRpcSource(settings.solana_rpc_urls, settings.pumpfun_program_id, settings.request_timeout_s)
        stats = backfill_curve_types(conn, rpc)
        print(f"Coins à reclasser : {stats['a_traiter']}")
        print(f"  standard : {stats['standard']} · mayhem : {stats['mayhem']} · "
              f"unknown : {stats['unknown']} · sans compte courbe : {stats['sans_compte']} · "
              f"erreurs RPC : {stats['erreurs_rpc']} · fausses migrations réparées : {stats['fausses_migrations_reparees']}")
        d = stats["unknown_detail"]
        print(f"  détail unknown : supply inconnue={d['supply_inconnue']} · "
              f"produit constant faux={d['produit_faux']} · parse impossible={d['parse_ko']}")
        print("Les coins sans compte (migrés/fermés) restent non classés : jamais deviné.")
        from memebot import bonding
        for (mint,) in conn.execute(
            "SELECT mint FROM coins WHERE curve_type='unknown' ORDER BY created_at LIMIT 5"
        ).fetchall():
            try:
                raw = rpc.get_bonding_curve(mint)
            except Exception as exc:
                print(f"  {mint[:8]}… : erreur RPC ({exc})")
                continue
            if raw is None:
                print(f"  {mint[:8]}… : pas de compte")
                continue
            try:
                bc = bonding.parse_bonding_curve(raw)
                print(f"  {mint[:8]}… : len={len(raw)} head={raw[:8].hex()} "
                      f"vtr={bc.virtual_token_reserves} vsr={bc.virtual_sol_reserves} "
                      f"rtr={bc.real_token_reserves} rsr={bc.real_sol_reserves} "
                      f"supply={bc.token_total_supply} complete={bc.complete} "
                      f"-> {bonding.curve_diag(bc)}")
            except ValueError as exc:
                print(f"  {mint[:8]}… : len={len(raw)} head={raw[:8].hex()} -> parse impossible ({exc})")


if __name__ == "__main__":
    main()
