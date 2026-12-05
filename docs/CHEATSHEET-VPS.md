# Antisèche VPS — commandes du quotidien

VPS : `vps-e8540eee.vps.ovh.ca` — IPv4 **139.99.104.215** — user **ubuntu** — clé SSH `~/.ssh/id_ed25519`

## Connexion (depuis le Mac)

```bash
ssh -i ~/.ssh/id_ed25519 ubuntu@139.99.104.215
```

Sur le VPS, toujours se placer dans le projet et activer l'environnement :

```bash
cd ~/solana-memecoin-scanner
. .venv/bin/activate
```

## Services (collecteur + bot)

```bash
sudo systemctl is-active memebot-collect memebot-bot          # active / inactive
sudo systemctl status memebot-collect memebot-bot --no-pager  # état détaillé
sudo journalctl -u memebot-collect -n 30 --no-pager           # 30 dernières lignes de logs
sudo journalctl -u memebot-collect -f                         # logs en temps réel (Ctrl+C pour quitter)
sudo journalctl -u memebot-bot -f
sudo systemctl restart memebot-collect memebot-bot            # redémarrer
sudo systemctl stop memebot-collect memebot-bot               # arrêter
```

## Données : audit + analyse (venv activé, dans ~/solana-memecoin-scanner)

```bash
python3 -m memebot.cli validate     # audit de cohérence de la base (lecture seule)
python3 -m memebot.cli analyze      # étiquettes + signaux + verdict (upsert, relançable à volonté)
python3 -m memebot.cli classify     # reclasser les types de courbe (batch RPC)
python3 -m memebot.cli daily-check  # rapport de santé de la collecte
python3 -m memebot.cli test-rpc <mint>   # diagnostic live d'un coin
```

Exemples SQLite :

```bash
sqlite3 memebot.db "SELECT COUNT(*) FROM coins"
sqlite3 memebot.db "SELECT COUNT(*) FROM trades"
sqlite3 memebot.db "SELECT mint, curve_type, status FROM coins LIMIT 10"
sqlite3 memebot.db "SELECT * FROM verdicts ORDER BY computed_at DESC LIMIT 3"
```

## Journal (événements bruts, par heure)

```bash
ls journal/
gzcat journal/2026120123.jsonl.gz | tail -20
gzcat journal/*.jsonl.gz | grep ws_stats | tail -5
```

## Mise à jour du code (SEULEMENT après les 14 jours de collecte !)

```bash
cd ~/solana-memecoin-scanner
git pull --ff-only
. .venv/bin/activate
pip install -r requirements.txt
sudo systemctl restart memebot-collect memebot-bot
```

(ou plus simplement depuis Telegram : `/maj`)

## Sauvegarde

```bash
cd ~/solana-memecoin-scanner
tar czf ~/backup-$(date +%F).tgz memebot.db journal/
```

Récupération sur le Mac :

```bash
scp -i ~/.ssh/id_ed25519 ubuntu@139.99.104.215:~/backup-*.tgz ~/Téléchargements/
```

## Commandes Telegram

`/start` (devenir owner sur une base neuve) · `/status` (🟢 collecteur + compteurs)
· `/progression` (dashboard) · `/fiche <mint>` · `/alerte <mint> <seuil>` (ex: `/alerte Abc… 25k`)
· `/maj` (git pull + pip + restart) · `/restart` · `/stop` · `/aide`

## Vérifier qu'il ne reste rien sur le Mac

```bash
pgrep -af memebot || echo "aucun processus memebot sur le Mac"
```

## Sécurité

- Connexion uniquement par clé SSH (mot de passe désactivé, root désactivé).
- Le token BotFather vit uniquement dans `.env` (chmod 600, jamais commité).
- Si le token a fuité (chat, capture) : BotFather → `/mybots` → API Token → **Revoke**, puis nouveau token dans `.env` + `sudo systemctl restart memebot-bot memebot-collect`.
- `PAPER_ONLY=1` : le bot n'achète jamais rien. Pas de conseil financier.

## Backfill HTTP des nouveaux coins (panne WS PumpPortal)

Si PumpPortal renvoie des `HTTP 502` (panne de leur côté), le flux WebSocket des créations est mort :
le collecteur réessaie tout seul, mais en attendant, un **backfill HTTP** interroge l'API publique du
frontend pump.fun (`/coins`, tri création DESC) toutes les 60 s et insère les coins inconnus de la
base (idempotent : aucun doublon quand le WS reviendra). **Failover** entre plusieurs miroirs
(`PUMPFUN_API_URLS`, défaut `frontend-api.pump.fun,frontend-api-v3.pump.fun`) + **filet de secours**
via les tokens boostés DexScreener (`NEW_TOKEN_BACKFILL_BOOSTS=0` pour désactiver le tout avec
`NEW_TOKEN_BACKFILL=0`).

Quel endpoint répond depuis le VPS ?

```bash
for u in "https://frontend-api.pump.fun/coins?offset=0&limit=3&sort=created_timestamp&order=DESC&includeNsfw=true" "https://frontend-api-v3.pump.fun/coins?offset=0&limit=3&sort=created_timestamp&order=DESC&includeNsfw=true"; do
  echo -n "$u -> "; curl -s -m 10 -A "Mozilla/5.0" -o /dev/null -w "%{http_code}\n" "$u"
done
curl -s -m 10 "https://api.dexscreener.com/token-boosts/latest/v1" | head -c 120; echo
zcat journal/*.jsonl.gz | grep ws_error | tail -3   # le WS PumpPortal est-il revenu ?
```

Vérifier que le backfill tourne et rattrape la panne :

```bash
zcat journal/*.jsonl.gz | grep -E 'backfill_new_tokens|backfill_error|backfill_boosts_error' | tail -5
sqlite3 memebot.db "SELECT COUNT(*) AS total, CAST(strftime('%s','now')-MAX(created_at) AS INT) AS age_dernier_coin_s FROM coins"
```

`age_dernier_coin_s` doit retomber sous ~120 s même pendant une panne WS (`ws_error ... HTTP 502`).

## Enrichissement des métadonnées IPFS (V2, après la collecte — branche vibe/v2-meta-enrich-4774e3)

Commande hors ligne à lancer à J+14 (ne touche pas au collecteur) :

```bash
python3 -m memebot.cli enrich-meta    # lit metadata_uri de chaque coin via gateways IPFS publics
python3 -m memebot.cli profile        # inclut alors les features meta:has_twitter/has_telegram/has_website/desc_len
```

Gateways utilisés (failover, round-robin) : `gateway.pinata.cloud`, `ipfs.aleph.cloud`,
`ipfs.filebase.io` (`ipfs.io`/`dweb.link` sont sunsetés depuis le 2026-09-21).
Réglages : `IPFS_GATEWAYS`, `META_ENRICH_LIMIT` (défaut 5000), `META_ENRICH_SLEEP_S` (défaut 0.2).
Sémantique : métadonnée immutable (création) → aucun lookahead ; coin sans meta lue = NULL, jamais 0.
