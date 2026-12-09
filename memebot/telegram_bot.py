"""Panneau Telegram : commandes réservées au propriétaire enregistré. Aucun bouton d'achat, de wallet ou de retrait."""

import asyncio
import os
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from . import auth, db, restart as restart_mod
from .alerts import fmt_usd
from .db import counts, get_meta, latest_verdict, set_meta
from .paper_guard import assert_paper_mode

HELP_TEXT = (
    "Commandes :\n"
    "/start - accueil (enregistre le propriétaire)\n"
    "/help - cette aide\n"
    "/panel - panneau de pilotage en boutons\n"
    "/status - état du collecteur\n"
    "/stats - statistiques et dernier verdict\n"
    "/rules - règles de sécurité\n"
    "/alertdemo - exemple d'alerte formatée (si déverrouillé)\n"
    "/restart collecteur|bot - redémarre un service (propriétaire uniquement)\n"
    "/stop collecteur|bot - arrête un service proprement (propriétaire uniquement)\n"
    "/maj - git pull + redémarre collecteur et bot (propriétaire uniquement)\n"
    "/alerte <mint> - notification de seuil de marketcap (saisie au clavier, hausse 📈 ou baisse 📉)\n"
    "/alertes - liste tes alertes de seuil personnalisées\n"
    "/fiche <mint> - fiche détaillée d'un coin (données collectées + lecture live)\n"
    "/progression - compteurs de la collecte (coins, 12k$, trades, verdict…)\n"
    "/diag - diagnostic complet (process, sources, rythmes, erreurs, trous, base, sécurité)"
)

RULES_TEXT = (
    "Règles du bot (mode PAPER) :\n"
    "- Aucun ordre, aucun achat, aucun wallet, aucune clé privée.\n"
    "- Seul le propriétaire enregistré (premier /start) peut commander le bot.\n"
    "- Aucune alerte d'entrée tant que le verdict n'est pas « confirmé ».\n"
    "- Ce bot n'est pas un conseil financier : un memecoin peut tomber à zéro."
)


def build_application(settings, conn):
    assert_paper_mode(settings)
    if not settings.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN manquant : le définir dans le fichier .env (jamais dans le code).")

    app = Application.builder().token(settings.telegram_bot_token).build()

    def is_owner(update: Update) -> bool:
        ok = auth.get_or_register_owner(conn, update.effective_chat.id)
        # enregistre aussi l'user id (pour les callbacks dans les groupes)
        if update.effective_user is not None:
            auth.get_or_register_owner_user(conn, update.effective_user.id)
        return ok

    async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not is_owner(update):
            await update.message.reply_text("Accès restreint : seul le propriétaire enregistré peut utiliser ce bot.")
            return
        await update.message.reply_text("Bienvenue sur le panneau memebot (mode PAPER uniquement).\n" + HELP_TEXT)

    async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if is_owner(update):
            await update.message.reply_text(HELP_TEXT)

    async def rules(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if is_owner(update):
            await update.message.reply_text(RULES_TEXT)

    async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not is_owner(update):
            return
        c = counts(conn)
        state = restart_mod.collecteur_state(conn, restart_mod.PROJECT_DIR)
        etat = {"running": "actif (verrou présent, pid vivant)", "restarting": "redémarrage en cours…", "down": "ARRÊTÉ"}[state]
        from .health import build_health_section
        health_txt = await asyncio.to_thread(build_health_section, settings, None, conn)
        await update.message.reply_text(
            f"Collecteur : {restart_mod.state_emoji(state)} {etat}\n"
            "Compteurs :\n" + "\n".join(f"- {k}: {v}" for k, v in c.items())
            + "\n" + health_txt
        )

    async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not is_owner(update):
            return
        v = latest_verdict(conn)
        verdict_txt = v["verdict"] if v else "aucun verdict pour l'instant"
        labeled = counts(conn)["labels"]
        await update.message.reply_text(
            f"Coins étiquetés : {labeled}\nDernier verdict : {verdict_txt}"
        )

    async def panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not is_owner(update):
            return
        keyboard = [
            [
                InlineKeyboardButton("Santé", callback_data="screen:sante"),
                InlineKeyboardButton("Alertes", callback_data="screen:alertes"),
            ],
            [InlineKeyboardButton("Règles", callback_data="screen:rules")],
        ]
        await update.message.reply_text(
            "Panneau de pilotage :", reply_markup=InlineKeyboardMarkup(keyboard)
        )

    async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        if query.data.startswith("rugtest:"):
            # Boutons du salon « rug test » : rugtest:<verdict>:<mint> — un clic = certitude à t0
            # Autorisé par USER id (le clic vient du GROUPE, pas du chat privé de l'owner)
            if not auth.get_or_register_owner_user(conn, query.from_user.id):
                await query.answer("Accès restreint.")
                return
            _, verdict, mint = query.data.split(":", 2)
            db.insert_rug_label(conn, mint, query.from_user.id, verdict, time.time())
            await query.answer(f"✅ Label enregistré : {verdict}")
            await query.edit_message_text(
                query.message.text + f"\n\n🏷️ <b>{'🚫 RUG' if verdict == 'rug' else '✅ PAS RUG'}</b> (confirmé)"
            )
            return
        if not auth.get_or_register_owner(conn, query.message.chat.id):
            await query.answer("Accès restreint.")
            return
        await query.answer()
        screen = query.data.split(":", 1)[1]
        if screen == "sante":
            c = counts(conn)
            state = restart_mod.collecteur_state(conn, restart_mod.PROJECT_DIR)
            text = (
                f"Écran Santé — Collecteur : {restart_mod.state_emoji(state)} {state}\n"
                + "\n".join(f"- {k}: {v}" for k, v in c.items())
            )
        elif screen == "alertes":
            v = latest_verdict(conn)
            if v and v["verdict"] == "confirmé":
                text = "Écran Alertes : alertes PAPER actives (verdict confirmé)."
            else:
                text = "Écran Alertes : verrouillées tant que le verdict n'est pas « confirmé »."
        else:
            text = RULES_TEXT
        await query.edit_message_text(text)

    async def alertdemo(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Envoie un exemple d'alerte formatée (uniquement si les alertes sont déverrouillées)."""
        if not is_owner(update):
            return
        from .alerter import should_alert
        from .alerts import format_alert
        from .notify import send_telegram_message

        ok, status = should_alert(conn, settings)
        if not ok:
            await update.message.reply_text(
                "Alertes verrouillées : verdict non « confirmé » et "
                f"ALLOW_UNVALIDATED_ALERTS={int(bool(settings.allow_unvalidated_alerts))} "
                "dans le bot en cours (redémarre le bot après une modif du .env : /restart bot)."
            )
            return
        info = {
            "name": "DemoCoin", "symbol": "DEMO", "created_at": None, "age_s": 180,
            "mcap_usd": 15200.0, "entry_x": 1.27, "trigger": "mcap_12000",
            "t0_offset_s": 30, "volume_usd": 16800.0, "signal": "RALLY", "profile": "Rally",
            "zone_mcap_usd": 12100.0, "velocity_usd_min": 3700.0, "creator_share_pct": 3.46,
            "bundles_count": 0, "holders": 156, "top10_pct": 26.9,
        }
        text, buttons = format_alert("DemoMint111111111111111111111111111111111", info, status=status)
        send_telegram_message(settings.telegram_bot_token, update.effective_chat.id, text, buttons)

    async def restart_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """/restart collecteur|bot — réservé au propriétaire. Le collecteur s'arrête via STOP
        puis est relancé détaché ; le bot se relance via un processus détaché puis s'éteint."""
        if not is_owner(update):
            return
        args = context.args or []
        if not args or args[0] not in ("collecteur", "bot"):
            await update.message.reply_text("Usage : /restart collecteur  |  /restart bot")
            return
        target = args[0]
        env = await asyncio.to_thread(restart_mod.certifi_env)
        if target == "collecteur":
            released = await asyncio.to_thread(
                restart_mod.restart_collect, restart_mod.PROJECT_DIR, settings.stop_file, env=env
            )
            set_meta(conn, "last_restart_collecteur", round(time.time(), 3))
            await update.message.reply_text(
                "Collecteur redémarré ✅ (logs : collect.log)"
                if released
                else "⚠️ Arrêt propre non confirmé sous 30 s : collecteur non relancé."
            )
        else:
            set_meta(conn, "last_restart_bot", round(time.time(), 3))
            await update.message.reply_text("Redémarrage du bot dans 2 s…")
            restart_mod.restart_bot_detached(restart_mod.PROJECT_DIR, env=env)
            await asyncio.sleep(1)
            os._exit(0)

    async def maj(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """/maj — met à jour le code (git pull --ff-only) puis redémarre collecteur + bot.

        Les processus détachés reçoivent SSL_CERT_FILE automatiquement : plus besoin
        de l'exporter à la main. Si git pull échoue, rien n'est redémarré.
        """
        if not is_owner(update):
            return
        await update.message.reply_text("⏳ /maj : git pull --ff-only en cours…")
        ok, out = await asyncio.to_thread(restart_mod.git_pull, restart_mod.PROJECT_DIR)
        if not ok:
            tail = out[-400:] if out else "(aucune sortie)"
            await update.message.reply_text(f"❌ git pull a échoué, rien n'est redémarré :\n<code>{tail}</code>", parse_mode="HTML")
            return
        pip_ok, pip_out = await asyncio.to_thread(restart_mod.pip_install, restart_mod.PROJECT_DIR)
        env = await asyncio.to_thread(restart_mod.certifi_env)
        now = round(time.time(), 3)
        set_meta(conn, "last_restart_collecteur", now)
        set_meta(conn, "last_restart_bot", now)
        collect_ok = await asyncio.to_thread(
            restart_mod.restart_collect, restart_mod.PROJECT_DIR, settings.stop_file, env=env
        )
        summary = out.splitlines()[-1] if out else ""
        pip_line = "✅ Dépendances à jour (pip)" if pip_ok else f"⚠️ pip install a échoué : {pip_out[-200:] if pip_out else ''}"
        await update.message.reply_text(
            f"✅ Code mis à jour : {summary}\n{pip_line}\n"
            + ("✅ Collecteur redémarré (collect.log)\n" if collect_ok else "⚠️ Collecteur non relancé (voir collect.log)\n")
            + "🔄 Bot redémarré dans 2 s…"
        )
        restart_mod.restart_bot_detached(restart_mod.PROJECT_DIR, env=env)
        await asyncio.sleep(1)
        os._exit(0)

    async def alerte_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """/alerte <mint> — démarre le dialogue : le bot demande le seuil au clavier."""
        if not is_owner(update):
            return
        args = context.args or []
        chat_id = update.effective_chat.id
        if not args:
            set_meta(conn, f"pending_watch_alert:{chat_id}", None)
            await update.message.reply_text(
                "Usage : /alerte <mint> — puis entre le seuil de marketcap en $ au clavier "
                "(exemples : 25000, 25k, 1.5m)."
            )
            return
        mint = args[0].strip()
        set_meta(conn, f"pending_watch_alert:{chat_id}", mint)
        coin = conn.execute("SELECT name, symbol FROM coins WHERE mint=?", (mint,)).fetchone()
        label = f"{coin[0]} ({coin[1]})" if coin else mint
        note = "" if coin else "\n(Coin pas encore suivi par le collecteur : il sera surveillé automatiquement.)"
        await update.message.reply_text(
            f"À quel seuil de marketcap (en $) veux-tu être notifié pour {label} ?\n"
            "Réponds par un nombre, ex : 25000 ou 25k. (/alerte pour annuler)" + note
        )

    async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Saisie clavier du seuil après /alerte <mint>."""
        if not is_owner(update):
            return
        from .watch import parse_threshold

        chat_id = update.effective_chat.id
        mint = get_meta(conn, f"pending_watch_alert:{chat_id}")
        if not mint:
            return
        threshold = parse_threshold(update.message.text)
        if threshold is None:
            await update.message.reply_text(
                "Seuil invalide. Réponds par un nombre, ex : 25000 ou 25k. (/alerte pour annuler)"
            )
            return
        set_meta(conn, f"pending_watch_alert:{chat_id}", None)
        # direction auto : on compare le marketcap actuel du coin au seuil demandé
        from .price import current_market_cap_usd
        from .sources.coingecko import CoinGeckoSource
        from .sources.dexscreener import DexScreenerSource
        from .sources.solana_rpc import SolanaRpcSource

        rpc = SolanaRpcSource(settings.solana_rpc_urls, settings.pumpfun_program_id, settings.request_timeout_s)
        dexscreener = DexScreenerSource(settings.dexscreener_base_url, settings.request_timeout_s, settings.dexscreener_max_addresses)
        coingecko = CoinGeckoSource(settings.coingecko_base_url, settings.request_timeout_s)
        mcap_now = await asyncio.to_thread(current_market_cap_usd, mint, rpc, dexscreener, coingecko)
        direction = "down" if (mcap_now is not None and mcap_now > threshold) else "up"
        alert_id = db.add_watch_alert(conn, chat_id, mint, threshold, time.time(), direction=direction)
        arrow = "📈 hausse (mcap ≥ seuil)" if direction == "up" else "📉 baisse (mcap ≤ seuil)"
        now_txt = f", mcap actuel : {fmt_usd(mcap_now)}" if mcap_now is not None else ", mcap actuel inconnu (hausse par défaut)"
        await update.message.reply_text(
            f"✅ Alerte #{alert_id} enregistrée : {arrow} à {fmt_usd(threshold)} pour <code>{mint}</code> ({now_txt}).",
            parse_mode="HTML",
        )

    async def diag_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """/diag — diagnostic complet de la collecte (lecture seule)."""
        if not is_owner(update):
            return
        from .diag import build_diag
        txt = await asyncio.to_thread(build_diag, conn, settings)
        await update.message.reply_text(txt)

    async def progression_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """/progression — compteurs de la collecte (coins, franchissements 12k$, trades, verdict…)."""
        if not is_owner(update):
            return
        from .progress import format_progression, progression

        stats = progression(conn, settings.mcap_thresholds_usd[0])
        await update.message.reply_text(format_progression(stats, settings.mcap_thresholds_usd[0]))

    async def alertes_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """/alertes — liste les alertes de seuil personnalisées actives."""
        if not is_owner(update):
            return
        rows = db.list_watch_alerts(conn, active_only=True)
        if not rows:
            await update.message.reply_text(
                "Aucune alerte de seuil active. Crée-en une avec /alerte <mint>."
            )
            return
        lines = ["Tes alertes de seuil actives :"]
        for r in rows:
            state = "✅ déclenchée" if r["fired_at"] else "⏳ en attente"
            arrow = "📈" if r.get("direction", "up") == "up" else "📉"
            lines.append(f"#{r['id']} · {arrow} <code>{r['mint'][:12]}…</code> · seuil {fmt_usd(r['threshold_usd'])} · {state}")
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")

    async def fiche_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """/fiche <mint> — fiche détaillée d'un coin : données collectées + marketcap live."""
        if not is_owner(update):
            return
        args = context.args or []
        if not args:
            await update.message.reply_text("Usage : /fiche <mint>")
            return
        mint = args[0].strip()
        from .fiche import build_fiche
        from .price import current_market_cap_usd_with_source
        from .sources.coingecko import CoinGeckoSource
        from .sources.dexscreener import DexScreenerSource
        from .sources.solana_rpc import SolanaRpcSource

        rpc = SolanaRpcSource(settings.solana_rpc_urls, settings.pumpfun_program_id, settings.request_timeout_s)
        dexscreener = DexScreenerSource(settings.dexscreener_base_url, settings.request_timeout_s, settings.dexscreener_max_addresses)
        coingecko = CoinGeckoSource(settings.coingecko_base_url, settings.request_timeout_s)
        mcap_now, mcap_source = await asyncio.to_thread(
            current_market_cap_usd_with_source, mint, rpc, dexscreener, coingecko
        )
        text, buttons = build_fiche(conn, mint, mcap_now=mcap_now, mcap_source=mcap_source)
        from .notify import send_telegram_message
        send_telegram_message(settings.telegram_bot_token, update.effective_chat.id, text, buttons)

    async def stop_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """/stop collecteur|bot — réservé au propriétaire. Le collecteur s'arrête via STOP ;
        le bot s'éteint après avoir répondu (relançable avec /restart bot ou /maj)."""
        if not is_owner(update):
            return
        args = context.args or []
        if not args or args[0] not in ("collecteur", "bot"):
            await update.message.reply_text("Usage : /stop collecteur  |  /stop bot")
            return
        if args[0] == "collecteur":
            set_meta(conn, "last_stop_collecteur", round(time.time(), 3))
            ok = await asyncio.to_thread(restart_mod.stop_collect, restart_mod.PROJECT_DIR, settings.stop_file)
            await update.message.reply_text(
                "✅ Collecteur arrêté proprement (fichier STOP)."
                if ok
                else "⚠️ Le collecteur ne libère pas son verrou sous 30 s — voir collect.log / ps."
            )
        else:
            await update.message.reply_text("Arrêt du bot… (relançable ensuite avec /restart bot ou /maj)")
            await asyncio.sleep(1)
            os._exit(0)

    async def _on_startup(app):
        """Confirme les redémarrages récents : le nouveau bot prévient le propriétaire
        qu'il est bien revenu après /restart bot ; pour /restart collecteur, on vérifie
        15 s plus tard que le verrou du collecteur est bien présent."""
        from .db import get_meta, set_meta
        from .restart import pending_restarts

        pending = pending_restarts(conn)
        if not pending:
            return
        owner = get_meta(conn, "owner_chat_id")
        for target, raw in pending.items():
            ts = float(raw)
            when_str = time.strftime("%H:%M:%S", time.gmtime(ts))
            if target == "bot" and owner:
                await app.bot.send_message(
                    int(owner),
                    f"✅ Bot redémarré avec succès (redémarrage demandé à {when_str}).",
                )
            set_meta(conn, f"last_restart_{target}_ack", raw)
            if target == "collecteur":
                async def confirm_collect(bot, _raw=raw):
                    # attend jusqu'à 60 s : avec systemd Restart=always, le service peut être
                    # relancé en parallèle du processus spawné par /maj -> course au verrou
                    lock = restart_mod.PROJECT_DIR / "memebot.lock"
                    owner_now = get_meta(conn, "owner_chat_id")
                    for _ in range(12):
                        if lock.exists():
                            break
                        await asyncio.sleep(5)
                    if owner_now:
                        msg = (
                            "✅ Collecteur bien relancé après /restart collecteur "
                            "(verrou actif, logs : collect.log)."
                            if lock.exists()
                            else "⚠️ /restart collecteur : aucun verrou collecteur détecté — consulter collect.log."
                        )
                        await bot.send_message(int(owner_now), msg)
                    set_meta(conn, "last_restart_collecteur_ack", _raw)

                if app.job_queue is not None:
                    async def job(context, _raw=raw):
                        await confirm_collect(context.bot, _raw)

                    app.job_queue.run_once(job, when=15)
                else:
                    # python-telegram-bot sans l'extra [job-queue] : confirmation immédiate
                    await confirm_collect(app.bot, raw)

    async def watchdog(context: ContextTypes.DEFAULT_TYPE):
        """Chien de garde (toutes les 60 s) : alerte si le collecteur est arrêté sans
        /maj, /restart ou /stop récent. Une seule alerte tant qu'il reste arrêté."""
        from .db import get_meta, set_meta
        from .restart import collecteur_state

        state = collecteur_state(conn, restart_mod.PROJECT_DIR)
        owner = get_meta(conn, "owner_chat_id")
        if not owner:
            return
        if state == "running":
            if get_meta(conn, "collecteur_down_notified"):
                set_meta(conn, "collecteur_down_notified", None)
                await context.bot.send_message(int(owner), "✅ Collecteur de nouveau actif (verrou présent).")
        elif state == "down" and not get_meta(conn, "collecteur_down_notified"):
            set_meta(conn, "collecteur_down_notified", round(time.time(), 3))
            await context.bot.send_message(
                int(owner),
                "⚠️ Le collecteur s'est arrêté tout seul (aucun /maj, /restart collecteur ni /stop récent).\n"
                "Consulte collect.log — relance avec /restart collecteur.",
            )

    app.post_init = _on_startup
    if app.job_queue is not None:
        app.job_queue.run_repeating(watchdog, interval=60, first=10)

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("panel", panel))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("rules", rules))
    app.add_handler(CommandHandler("alertdemo", alertdemo))
    app.add_handler(CommandHandler("restart", restart_cmd))
    app.add_handler(CommandHandler("stop", stop_cmd))
    app.add_handler(CommandHandler("maj", maj))
    app.add_handler(CommandHandler("alerte", alerte_cmd))
    app.add_handler(CommandHandler("alertes", alertes_cmd))
    app.add_handler(CommandHandler("fiche", fiche_cmd))
    app.add_handler(CommandHandler("progression", progression_cmd))
    app.add_handler(CommandHandler("diag", diag_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(CallbackQueryHandler(on_button))
    return app
