"""Panneau Telegram : commandes réservées au propriétaire enregistré. Aucun bouton d'achat, de wallet ou de retrait."""

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

from . import auth
from .db import counts, latest_verdict
from .paper_guard import assert_paper_mode

HELP_TEXT = (
    "Commandes :\n"
    "/start - accueil (enregistre le propriétaire)\n"
    "/help - cette aide\n"
    "/panel - panneau de pilotage en boutons\n"
    "/status - état du collecteur\n"
    "/stats - statistiques et dernier verdict\n"
    "/rules - règles de sécurité"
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
        return auth.get_or_register_owner(conn, update.effective_chat.id)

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
        await update.message.reply_text(
            "État du collecteur :\n" + "\n".join(f"- {k}: {v}" for k, v in c.items())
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
        if not auth.get_or_register_owner(conn, query.message.chat.id):
            await query.answer("Accès restreint.")
            return
        await query.answer()
        screen = query.data.split(":", 1)[1]
        if screen == "sante":
            c = counts(conn)
            text = "Écran Santé :\n" + "\n".join(f"- {k}: {v}" for k, v in c.items())
        elif screen == "alertes":
            v = latest_verdict(conn)
            if v and v["verdict"] == "confirmé":
                text = "Écran Alertes : alertes PAPER actives (verdict confirmé)."
            else:
                text = "Écran Alertes : verrouillées tant que le verdict n'est pas « confirmé »."
        else:
            text = RULES_TEXT
        await query.edit_message_text(text)

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("panel", panel))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("rules", rules))
    app.add_handler(CallbackQueryHandler(on_button))
    return app
