# CONTEXT.md — memebot (solana-memecoin-scanner)

**Lire ce fichier en premier à chaque session, avant toute modification.**
À la fin de chaque session, ajouter une entrée au journal de session ci-dessous.

## Règles absolues

- **Branche déployée sur le VPS** : `vibe/telegram-memebot-4774e3` (PR #2). Le VPS fait `git pull --ff-only` sur cette branche.
- **PR #3** (`vibe/v2-meta-enrich-4774e3`, enrichissement métadonnées IPFS) : brouillon — **ne JAMAIS merger ni déployer avant la fin de la collecte (J+14)**.
- **`GAP_THRESHOLD_S=180`** dans le `.env` du VPS : ne jamais modifier sans prévenir le propriétaire (évite les faux trous).
- Ne jamais exposer de secrets (`.env`, token Telegram, clés privées).

## Incident 2026-12-02 : trou de collecte de 5 h 47

- ~07:03:41 (heure FR) : le collecteur reçoit un SIGTERM ; le handler posait le fichier `STOP` → crash-loop systemd (`Restart=always`, 1982 restarts) → collecteur down jusqu'à 11:51:11 UTC.
- Le trou était **invisible dans `/progression`** : `GapDetector` garde son état en mémoire, un redémarrage du process n'écrit rien dans `gaps`.
- **Correctif** (commit `f5598c6`, PR #2) : `GapDetector` amorcé depuis la base au démarrage (`restart_gap`), relance via `.venv/bin/python`, le handler SIGTERM ne pose plus `STOP`.
- **Backfill** du trou du 02/12 : 32 554 lignes `restart_gap` dans `gaps`, 13 994 coins standard exclus de l'analyse via `gap_overlaps`.

## Procédure incident « collecteur arrêté tout seul » (alerte Telegram)

1. `grep -n -A20 "Traceback" collect.log | tail -60`
2. `sudo journalctl -u memebot-collect.service --since "2026-12-02 05:30 UTC" --no-pager | tail -30`
3. Mesurer le trou via le journal : dernier événement `ws_stats` avant / premier événement après, dans `journal/AAAAMMJJHH.jsonl.gz` (champ `ts` = epoch UTC, convertir avec `date -u -d @<ts>`).
4. Relancer avec `/restart collecteur` (relance via le venv depuis le fix).

## Archives et références

- Log complet de la session « Bot Telegram pour memecoins » (28 nov. → 2 déc. 2026) : `docs/SESSIONS/` (PDF + transcription + README). **Lire `docs/SESSIONS/README.md` avant toute grosse décision** : genèse du projet et décisions clés.
- **Références externes** (base fonctionnelle du projet, docs de la personne suivie sur Telegram) : `docs/REFERENCES/` — spec memebot V6 + cahier des charges Gemwave V3. Voir `docs/REFERENCES/README.md`.

## Journal de session

- **2026-12-02** : incident trou 5 h 47 (voir ci-dessus). Fix `f5598c6` poussé sur PR #2. Erreur corrigée : le fix avait d'abord été poussé sur la branche PR #3 → branche restaurée à `6779b72` (force-with-lease), fix cherry-pické sur PR #2. Backfill `restart_gap` effectué sur le VPS, `/maj` déployé, service actif. Règle ajoutée : ne jamais toucher à la PR #3 avant J+14. Session « Bot Telegram pour memecoins » archivée dans `docs/SESSIONS/`, PDF de référence (memebot V6, Gemwave V3) dans `docs/REFERENCES/`, skill Mistral `memebot` v3 créée. Prochaine session : dire « charge la skill memebot » → lire ce fichier + `docs/SESSIONS/README.md` + `docs/REFERENCES/README.md`.
- **2026-12-02 (soir)** : diagnostic collecte. Rythme normal retrouvé (~500–800 coins/h, ex 412/30 min) après le trou. `.env` VPS corrigé : `SOLANA_RPC_URLS=https://api.mainnet-beta.solana.com` (publicnode renvoie 403 sur les gros appels depuis une IP datacenter) et `PUMPFUN_API_URLS=https://pump.fun/api` (frontend-api = 530, frontend-api-v3 = 404). `rpc_batch_error` passé de ~200/h à ~34/h. Erreurs restantes acceptables : 429 sur getTransaction (backfill trades, le WS couvre le live). Ne PAS remettre publicnode ni les anciens miroirs pump.fun. Commande d'audit de complétude (lecture seule, sans risque pour le collecteur) : `python3 -m memebot.cli audit --window-hours 24` après `git pull`. **02/12 ~17h40 UTC : `pump.fun/api` challenge Cloudflare (HTML) pour l'IP du VPS** (intermittent : 200 parfois, challenge parfois) → backfill HTTP dégradé par moments, WS PumpPortal non touché (source principale saine), DexScreener boosts reste le 2e filet. Relancer l'audit quand l'API répond. Alertes : WS muet > `WS_ALERT_DOWN_S` (180 s ; trades `WS_ALERT_DOWN_TRADES_S` 600 s), API pump.fun down > `API_ALERT_DOWN_S` (180 s) — chacune avec ⚠️ puis ✅ au rétablissement.
- **2026-12-02 (soir)** : plan validé avec le propriétaire — analyse de validation le lendemain matin SUR UNE COPIE de la base (jamais sur la live) : `sqlite3 memebot.db ".backup /tmp/diag.db"` puis `DATABASE_PATH=/tmp/diag.db .venv/bin/python -m memebot.cli validate` puis `... analyze`. Objectif : vérifier la qualité des données (labels/signaux crédibles, coins du trou du 02/12 exclus), verdict attendu « insuffisant » (normal à ce stade). Ne JAMAIS lancer analyze sur la base live pendant la collecte.
- **2026-12-03 (matin)** : analyse de validation sur copie (`/tmp/diag.db`) : validate OK (0 orphelin), analyze → 633 labels (128 gem / 505 dead), 665 signaux, verdict « non confirmé » (attendu à ce stade). Exclusion des trous vérifiée : 0 label chevauchant le trou du 02/12. Données validées, collecte continue jusqu'à J+14.
