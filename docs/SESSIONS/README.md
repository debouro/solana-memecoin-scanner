# Archives des sessions

`log_session_BotTelegramPourMemecoins.pdf` (original) et `.md` (transcription texte, 271 pages) :
log complet de la session « Bot Telegram pour memecoins » (28 nov. → 2 déc. 2026).

## Résumé des décisions clés de cette session

- **Idée initiale abandonnée** : filtre memecoins « mcap > 50 000 $ puis variation ≥ 35 % » (PR #1, branche `vibe/solana-scanner-v2`, laissée intacte en standby) — ne fonctionnait pas.
- **Stratégie retenue** : reproduire la méthode du PDF « Nirocall Radar memebot V6 » (d'un ami, code non disponible) — collecte 14 jours des nouveaux coins pump.fun, mode **PAPER** (aucun ordre/achat/wallet), alertes verrouillées tant que le verdict n'est pas « confirmé ».
- **Moteur** : branche `vibe/telegram-memebot-4774e3` (PR #2), bot codé from scratch à partir du PDF.
- **Méthode d'analyse** : entrée simulée 40 s après la décision (seuil 12k$), ticket 47,50 $, slippage 10 %, frais 1,25 %/jambe, gagnant si +100 % avant −50 % en 1 h ; 18 signaux calculés UNIQUEMENT à l'instant de décision (anti-fuite) ; verdict = confirmé / non confirmé / insuffisant (au départ : « insuffisant »).
- **Format d'alerte** : 🔒 Banger Alert, badge « PAPER - non validé », bouton « Chart » (DexScreener) uniquement — aucun bouton d'achat.
- **Fin de collecte** : `python3 -m memebot.cli analyze` → étiquettes + signaux + verdict ; les vraies alertes ne partent que si verdict « confirmé ».
- **PR #3** (`vibe/v2-meta-enrich-4774e3`) : enrichissement métadonnées IPFS, **brouillon à ne PAS merger/déployer avant J+14**.
