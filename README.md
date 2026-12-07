# solana-memecoin-scanner

## memebot — bot Telegram de veille pump.fun (mode PAPER uniquement)

Bot inspiré d'une spécification externe (collecteur + analyse hors ligne + panneau Telegram).
Il **enregistre** la vie de chaque nouveau coin pump.fun avant migration, puis analyse **hors ligne**
si certains signaux repèrent les coins qui montent mieux que le hasard.

**Ce bot n'est pas un robot de trading** : aucun wallet, aucune clé, aucun ordre, aucun achat.
Aucune alerte d'entrée n'est envoyée tant que le verdict n'est pas « confirmé » (les alertes forcées
portent la mention « NON VALIDÉ »). **Ce n'est pas un conseil financier** : un memecoin peut tomber à zéro.

### Architecture

```
Sources gratuites ──► Collecteur ──► SQLite + journal brut rejouable ──► Analyse hors ligne ──► Verdict
 (PumpPortal WS,      (enregistre    (memebot.db + journal/*.jsonl.gz)      (étiquettes,          (confirmé /
  RPC Solana public,   seulement)                                     signaux, verdict)      non confirmé /
  DexScreener,                                                                             insuffisant)
  CoinGecko)                          ▲
                                      └── Panneau Telegram (/start /help /panel /status /stats /rules)
                                          propriétaire unique = premier chat à envoyer /start
```

- `memebot/bonding.py` : math de la bonding curve (parse, market cap, achat simulé à produit constant)
- `memebot/txparse.py` : parsing des transactions pump.fun (buy/sell, bundle) pour alimenter les signaux
- Poll batché : `getMultipleAccounts` (100 bonding curves/appel) + trades lus en round-robin
  via `getSignaturesForAddress` / `getTransaction`
- `memebot/tracker.py` : franchissements de seuils (12k/15k/20k $) et instantanés (+1, +2, +5, +10, +30 min)
- `memebot/labels.py` : étiquette « pépite » — entrée simulée 40 s après la décision, ticket 47,50 $, 10 % de slippage, 1,25 % de frais par jambe ; gagnant si +100 % avant −50 % en 1 h
- `memebot/signals.py` : signaux calculés à l'instant de décision uniquement (aucune donnée future)
- `memebot/verdict.py` : précision des meilleures alertes vs hasard + gain paper net
- Règle générale : une donnée absente est enregistrée comme vide, jamais comme zéro.

### Installation

1. Créer le bot via **@BotFather** sur Telegram (`/newbot`) et copier le token.
2. `cp .env.example .env` puis renseigner `TELEGRAM_BOT_TOKEN` (le token reste dans `.env`, jamais dans le code ; le fichier `.env` est lu automatiquement au démarrage et est ignoré par Git).
3. `pip install -r requirements.txt`

### Utilisation

```bash
python3 -m memebot.cli init-db        # créer la base
python3 -m memebot.cli collect        # collecteur (arrêt propre : créer un fichier STOP)
python3 -m memebot.cli bot            # panneau Telegram (owner = premier /start)
python3 -m memebot.cli analyze        # analyse hors ligne : étiquettes + signaux + verdict
python3 -m memebot.cli daily-check    # rapport de santé
```

Sur macOS avec Python installé depuis python.org, si une erreur SSL « CERTIFICATE_VERIFY_FAILED »
apparaît au lancement du collecteur, exécuter une fois :
`"/Library/Frameworks/Python.framework/Versions/3.12/bin/Install Certificates.command"`

Dans Telegram : `/start` puis `/help`, `/panel`, `/status`, `/stats`, `/rules`, `/alertdemo`,
`/progression` (compteurs de collecte : coins, franchissements du seuil de décision, migrés, trades,
instantanés, trous, étiquettes/gems, alertes actives, dernier verdict).

### Redémarrage depuis Telegram (propriétaire uniquement)

- `/restart collecteur` : arrêt propre via le fichier `STOP`, attente de la libération du verrou,
  puis relance détachée du collecteur (logs dans `collect.log` ; l'onglet terminal se libère).
- `/restart bot` : une copie détachée du bot est lancée (logs dans `bot.log`), puis le bot courant
  s'éteint — il redevient disponible ~2 s plus tard.

Si le Mac est éteint, rien ne redémarre tout seul (prévoir une tâche planifiée système, ex. launchd, plus tard).

Les processus relancés par `/restart` ou `/maj` tournent **vraiment détachés** (nouvelle session,
`stdin=DEVNULL`, logs dans `bot.log`/`collect.log`) : fermer un onglet Terminal ne les tue plus.

### Arrêt depuis Telegram

- `/stop collecteur` : arrêt propre via le fichier `STOP` (attente de la libération du verrou).
- `/stop bot` : le bot s'éteint après avoir répondu (relançable avec `/restart bot` ou `/maj`).

Après un `/restart` ou un `/maj`, les services tournent **détachés** (plus d'onglet titré « …bot »/« …collect ») :
vérifier avec `ps aux | grep "memebot.cli" | grep -v grep`, logs dans `bot.log` / `collect.log`.

### Alertes de seuil personnalisées : `/alerte <mint>`

1. Envoie `/alerte <mint>` au bot.
2. Le bot demande le seuil au clavier : réponds par un nombre (`25000`, `25k`, `1.5m`…).
3. Le bot compare le **marketcap actuel** du coin (via son mint) au seuil : la direction est
   déduite automatiquement — seuil > mcap actuel → 📈 **hausse** (mcap ≥ seuil, un saut
   11k → 13k déclenche quand même l'alerte à 12k) ; seuil < mcap actuel → 📉 **baisse** (mcap ≤ seuil).
4. Dès que le collecteur constate la condition, tu reçois :
   `💰 Nom (SYM) est monté à 25.0K $ de MarketCap !` (hausse) ou
   `💰 Nom (SYM) a chuté à 25.0K $ de MarketCap !` (baisse), puis `CA : <mint>` (+ bouton 📈 Chart).

Chaque alerte ne se déclenche qu'une fois ; plusieurs seuils par coin sont possibles.
`/alertes` liste tes alertes actives. Ce sont des notifications PAPER (aucun ordre, pas un conseil financier).

**N'importe quel mint Solana fonctionne** (pas besoin que le collecteur le connaisse) : le collecteur
surveille automatiquement les mints ayant une alerte active — via la bonding curve pour un coin
pump.fun en cours, via DexScreener (marketCap) pour un coin déjà migré.

### Chien de garde du collecteur

Toutes les 60 s, le bot vérifie que le collecteur tourne (verrou `memebot.lock`). S'il s'est
arrêté **sans** `/maj`, `/restart collecteur` ou `/stop collecteur` récent, tu reçois :
`⚠️ Le collecteur s'est arrêté tout seul…` (une seule fois tant qu'il reste arrêté), puis
`✅ Collecteur de nouveau actif` quand il repart.

### Mise à jour du code depuis Telegram : `/maj`

`/maj` (propriétaire uniquement) fait tout d'un coup :
1. `git pull --ff-only` — récupère les dernières modifications (si ça échoue, rien n'est redémarré et l'erreur est renvoyée) ;
2. redémarre le **collecteur** (arrêt propre via `STOP`, relance détachée, logs `collect.log`) ;
3. redémarre le **bot** (relance détachée, logs `bot.log`, ~2 s d'indisponibilité).

`SSL_CERT_FILE` (bundle certifi) est injecté automatiquement dans les nouveaux processus :
plus besoin de l'exporter à la main. Le `.env` local n'est pas touché par `git pull` (ignoré par Git).
Après un `/maj`, le bot confirme le redémarrage (« ✅ Bot redémarré avec succès… »).

### Alertes (format Telegram)

Quand un coin franchit le seuil de décision (12k $), une alerte formatée est envoyée au propriétaire :
titre du coin, 🚨 « Banger Alert », badge **PAPER** (ou **PAPER - non validé**), arbre ├└ (âge, market cap),
mint en bloc code, marketcap/volume, et un seul bouton **📈 Chart** (DexScreener) — aucun bouton d'achat.

**Verrou** : aucune alerte tant que le dernier verdict n'est pas « confirmé » (voir `memebot/alerter.py`) ;
les alertes forcées (`ALLOW_UNVALIDATED_ALERTS=1`) portent la mention « non validé ».
Commande de test : `/alertdemo` (envoie un exemple uniquement si les alertes sont déverrouillées).

### Tests

```bash
python3 -m unittest discover -s tests -t . -v   # ou : pytest tests/ -q
```

360+ tests hors ligne (aucun réseau requis) couvrent la math de la bonding curve, les seuils,
l'étiquetage, les signaux (anti-fuite de données futures), le verdict, la base, le journal,
le garde-fou PAPER, l'enregistrement du propriétaire et le verrouillage des alertes.

### Limites connues

- Le verdict peut rester « insuffisant » longtemps : les gagnants sont rares.
- Un PC qui dort ou un réseau coupé font perdre des données (trous notés, jamais comblés à zéro).
- Les sources gratuites ont des limites (DexScreener : 30 adresses/appel).
