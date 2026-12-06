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

## PLAN COLLECTE 2 (validé avec le propriétaire le 05/12)
Contexte : collecte 1 arrêtée et archivée (run1.db) — trop de rugs non filtrables faute de données holders/trades. Nouvelle collecte avec données enrichies.

**RPC (free tiers combinés, lecture seule)** :
- `SOLANA_RPC_URLS=https://api.mainnet-beta.solana.com, https://mainnet.helius-rpc.com/?api-key=<HELIUS_KEY>, https://solana-mainnet.g.alchemy.com/v2/<ALCHEMY_KEY>`
- Routage : polling mcap on-chain (batch `getMultipleAccounts`, ~200 coins/5s ≈ 35k appels/jour) → **Alchemy** (30M CU/mois, 15 req/s — OK). Backfill trades → **Helius** (1M crédits/mois, getSignaturesForAddress=10 crédits). Public = secours.
- Comptes : Helius free créé (clé « Pixiespring"), Alchemy free à créer (dashboard.alchemy.com/signup, app Solana mainnet). Tatum écarté (100k crédits lifetime).

**Latence de détection (fix prioritaire)** : mcap pré-migration calculé **on-chain** depuis la bonding curve (réserves virtuelles × supply) via getMultipleAccounts, pas via DexScreener → snapshots au vrai timestamp de franchissement.

**Backfill trades ciblé** : uniquement les coins pump.fun avec mcap ≥ 6000$ dans les **30 min** suivant la création (filtre 10 min rejeté : mesures échantillonnées surestiment le délai — contre-exemple vérifié EyRE...pump gem à +7min mesuré mais <1min réel ; à 30 min on ne perd que 1,9% des coins 12k). ~15 coins/cycle.

**Snapshots enrichis au seuil 12k$** (au moment T, pas de fuite) : holders, creator_share, top10_weight (getTokenLargestAccounts), fees_paid_sol (solde compte bonding curve), dust_wallet_pct (scan top ~200 holders, getMultipleAccounts).

**Flag rug dans analyze** (exclusion échantillon verdict) : creator_share>25% OU top10>55% OU fees_paid<4 SOL OU fresh_holdings>seuil calibré OU dust_wallet_pct>seuil calibré OU bundle OU pnl<-90%. Objectif : ≤10% de rugs parmi les labels (collecte 1: ~10% de pnl<-90%).
- **2026-12-05 (nuit)** : collecte 1 arrêtée (STOP) et archivée (run1.db / run1-journal). Clés free prêtes : Helius (créée), Alchemy (à créer demain). Demain : le propriétaire propose un filtre de surveillance des jeunes coins (création → seuil) ; puis implémentation du plan collecte 2.
- **2026-12-05 (matin)** : filtre de surveillance validé pour la collecte 2 (branche `vibe/collecte2-filtres-52e2b2`, PR #2 laissée intacte) : (1) coin pump.fun doit atteindre 6k$ en ≤ **5 min** (pas 3 min : latence de mesure) → sinon `status='dead'` et on arrête de le suivre ; (2) au franchissement de 12k$, rug-check à t_décision (creator_share/top10/fees/trades fresh+dust/bundle) → `status='rug'`, exclu des labels ; (3) la règle 24k$/1h est déjà la définition du label gem/dead — on arrête de suivre après la fenêtre de 1h (comportement existant).
- **2026-12-05 (soir)** : nom du bot/groupe retenu : **Moonpool**. Groupe Telegram à créer en supergroup avec sujets #calls #dashboard #progression #chat ; routage des commandes par sujet à implémenter plus tard sur vibe/collecte2-filtres-52e2b2 (IDs des topics à fournir). Indépendant du VPS, gratuit.
- **2026-12-05 (nuit, fix fees)** : `fees_paid_sol` corrigé = `solde compte − rent − real_sol_reserves` (les fees sont conservées SUR le compte de la bonding curve depuis la MAJ pump de sept. 2025, vérifié on-chain : écart solde−rent vs real_sol_reserves = fees, ex. Nomo 1,6044−0,9156=0,69 SOL). L'ancienne formule (solde−rent) mesurait les réserves réelles + fees (~56 SOL à 12k$), pas les fees. Seuil rug `fees < 4 SOL` conservé mais ATTENTION : à 12k$ les vraies fees ≈ 1,25 % du volume (~0,5–2 SOL) → le seuil 4 SOL risque de flaguer la plupart des coins ; à recalibrer avec les vraies données. Fiche alerte : lignes Fees/Dust wallets actives depuis 0d00336.
- **2026-12-05 (nuit, seuil fees)** : `rug_fees_min_sol` abaissé de 4.0 à **2.0 SOL** (décision proprio, avec vraies fees ~0,5–2 SOL à 12k$). Même seuil côté fiche (`FEES_RULE_MIN_SOL=2.0`) et `.env.example` (`RUG_FEES_MIN_SOL=2.0`).
- **2026-12-06 (anti-alerte rug)** : le rug-check à 12k$ utilise en PRIORITÉ top10/creator_share ON-CHAIN (même instant), repli trades. Et un coin flagué `rug` ne reçoit PLUS l'alerte Banger : une courte notice 🚫 avec les raisons est postée à la place (`alert_suppressed_rug` dans le journal).
- **2026-12-06 (holders on-chain à t_decision)** : au franchissement 12k$, le collecteur enregistre aussi `top10_weight_chain`/`creator_share_chain` (getTokenLargestAccounts, ATA curve/créateur dérivées avec le PROGRAMME DU MINT — pump.fun est en Token-2022 TokenzQd, d'où les top10>1 / crea=0 avant cae43a6). `audit-holders` préfère ces valeurs stockées (même instant que les trades) à la lecture live. Coût ~12 crédits/coin 12k$.
- **2026-12-06 (audit holders, point 1 revue)** : nouvelle commande `audit-holders` (`python3 -m memebot.cli audit-holders --db <copie> --limit 50 --hours 6`) : compare creator_share/top10 calculés depuis les trades (à t_decision) vs lus on-chain (`getTokenLargestAccounts`, compte curve exclu, parts sur la supply vendue = total_supply − real_token_reserves ; creator via ATA). Coût ~11 crédits/coin (audit only). ATTENTION : lecture on-chain à l'instant de l'audit, pas à t_decision → n'auditer que les décisions récentes (--hours).
- **2026-12-06 (revue croisée, 4 correctifs)** : (1) anti-lookahead restart : `CoinTracker.load_emitted` recharge triggers/t_decision depuis `snapshots` à la création du tracker, et le filtre vélocité est persisté via snapshots (`_reached_velocity`) ; (2) flags trades : `handle_trade` pose `is_creator` dès le WS, et le backfill RPC fait un **upsert** `db.update_trade_flags` (is_bundle non masqué par le WS) ; (3) `_backfill_mint_now` remonte l'historique (pagination `until`, 4 pages × 50 sigs, budget 100 getTransaction sur alchemy) pour attraper les premiers trades (créateur/bundles) à la décision ; (4) `snapshots.enrich_ok` (0 si fees/auth None) → `analyze.run_labels` exclut ces coins des labels. 295 tests OK.
- **2026-12-06 (backfill immédiat à 12k$)** : au franchissement du seuil de décision, le coin est backfillé tout de suite (`_backfill_mint_now` : 1 getSignaturesForAddress limit 50 + ≤ 50 getTransaction, routé **alchemy** pour préserver Helius free) → les trades 6k→12k$ sont présents DANS le snapshot de décision et le rug-check. Le backfill périodique (120 s, 15 coins/cycle, priorité « plus proche de 12k$ d'abord ») reste le filet pour l'historique complet (pagination `until`).
- **2026-12-06 (priorité backfill)** : le flux WS trades PumpPortal free est quasi muet (~1 event/min + read-timeouts 180 s) → le backfill RPC est le filet principal. `_poll_trades` trie maintenant les coins éligibles par **mcap la plus proche du seuil 12k$ d'abord** (max(_last_mcap, MAX(snapshots.mcap_usd))) au lieu de « plus récent d'abord » → la fenêtre 6k→12k$ est sondée dans le cycle courant. Note : `ws_stats.inserted=0` est normal si le backfill a déjà inséré les mêmes signatures (dédup INSERT OR IGNORE).
- **2026-12-06 (fix flush WS trades)** : 2e cause d'« insérés 0 » : le lot `pending` n'était vidé qu'à 100 événements ou à la fermeture du flux → en flux faible, les trades restaient en mémoire non commités. Fix : flush toutes les 5 s (check à chaque événement + tâche `periodic_flush`) + flush sur reconnexion (timeout/erreur). Test de régression flux faible (288 tests OK).
- **2026-12-06 (fix flux WS trades « insérés 0 »)** : les vrais événements `subscribeTrade` de PumpPortal incluent `name`/`symbol`/`uri` → `route_event` les classait en « new_token » (test `(mint and name)`) → trades jetés avant insertion. Fix : `txType` buy/sell testé AVANT le couple (mint, name). 2e bug : `handle_trade` utilisait `isBuy` (absent du vrai schéma) → tous les trades WS en « sell » ; fix : fallback sur `txType`. + `handle_new_token` ajoute le mint à `_tracked_mints` immédiatement. Tests de régression ajoutés (287 tests OK).
- **2026-12-06 (mint/freeze auth)** : enrichissement 12k$ + 1 `getAccountInfo` sur le mint (~1 crédit/coin, < 2k crédits/mo — négligeable) → colonnes `snapshots.mint_auth`/`freeze_auth` ("" = révoquée, pubkey = active, NULL = inconnu). Rug-check : autorité active → `status='rug'`. Fiche Auditor : `└ Mint ✅ · Freeze ✅` (avant : « n/a avant migration »). `bonding.parse_mint_authorities` parse le compte SPL Mint (COption).
