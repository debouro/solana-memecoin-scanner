# Guide d'installation sur un VPS (collecte propre de 14 jours)

Objectif : faire tourner le collecteur + le bot Telegram sur un petit VPS (rien à laisser
allumé chez soi), avec une **base neuve**, pour une collecte de 14 jours sans trou.

Le bot ne fait que des appels **sortants** (Telegram, RPC Solana, DexScreener, CoinGecko) :
**aucun port ouvert**, rien n'est exposé publiquement.

---

## 1. Louer le VPS

- Ubuntu **24.04 LTS**, 1 vCPU / 1–2 Go RAM / 20–40 Go disque (≈ 3–5 €/mois).
- À la création, choisis **clé SSH** (pas de mot de passe). Note l'IP et la clé publique.

## 2. Première connexion (sécurisée)

Sur ton Mac, la clé SSH (une seule fois) :

```bash
mkdir -p ~/.ssh && chmod 700 ~/.ssh
ssh-keygen -t ed25519 -C "macbook-theo"   # puis 3x Entrée (chemin par défaut, passphrase vide)
cat ~/.ssh/id_ed25519.pub                 # copie cette ligne (clé publique)
```

Première connexion au VPS (OVH envoie un mot de passe temporaire par e-mail ou via le lien
secret du panneau ; à la première connexion Ubuntu **force le changement de mot de passe**,
puis ferme la session : reconnecte-toi avec le nouveau mot de passe) :

```bash
ssh ubuntu@IP_DU_VPS
```

Alternative propre : dans le panneau OVH (**Hébergement → Serveurs privés virtuels (VPS)** →
cliquer sur le VPS → « … » → **Réinstaller**), choisir Ubuntu 24.04 et coller la clé publique
dans le champ prévu → plus de mot de passe du tout.

Sur le VPS, installer la clé publique (plus fiable que nano : un simple echo) et durcir SSH :

```bash
mkdir -p ~/.ssh && chmod 700 ~/.ssh
echo "ssh-ed25519 AAAA... macbook-theo" >> ~/.ssh/authorized_keys   # colle TA clé publique
chmod 600 ~/.ssh/authorized_keys
cat ~/.ssh/authorized_keys                                          # vérifier qu'elle est bien là
sudo sed -i -E 's/^#?PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
sudo sed -i -E 's/^#?PermitRootLogin.*/PermitRootLogin no/' /etc/ssh/sshd_config
sudo systemctl restart ssh        # sur Ubuntu le service s'appelle "ssh" (pas "sshd")
sudo systemctl is-active ssh
sudo apt update && sudo apt upgrade -y
```

On teste la clé AVANT de couper le mot de passe : depuis un nouvel onglet Mac,
`ssh -i ~/.ssh/id_ed25519 ubuntu@IP_DU_VPS` doit ouvrir la session sans mot de passe.

## 3. Installer les dépendances

```bash
sudo apt install -y python3.12 python3.12-venv python3-pip git sqlite3 ca-certificates
```

L'utilisateur de travail reste **`ubuntu`** (il a sudo) — pas besoin d'en créer un autre.

## 4. Cloner le repo et configurer

```bash
cd ~
git clone https://github.com/debouro/solana-memecoin-scanner.git
cd solana-memecoin-scanner
git checkout vibe/telegram-memebot-4774e3
python3.12 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

Créer le `.env` (jamais commité, jamais partagé — il contient le token Telegram) :

```bash
cat > .env <<'EOF'
TELEGRAM_BOT_TOKEN=le_token_de_BotFather
PAPER_ONLY=1
ALLOW_UNVALIDATED_ALERTS=0
EOF
```

Initialiser la base **neuve** :

```bash
python3 -m memebot.cli init-db
python3 -m memebot.cli validate
```

## 5. Services systemd (démarrage auto, survie au reboot)

`sudo nano /etc/systemd/system/memebot-collect.service` :

```ini
[Unit]
Description=Nirocall Radar memebot - collecteur (PAPER)
After=network-online.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/home/ubuntu/solana-memecoin-scanner
Environment=SSL_CERT_FILE=/home/ubuntu/solana-memecoin-scanner/.venv/lib/python3.12/site-packages/certifi/cacert.pem
ExecStart=/home/ubuntu/solana-memecoin-scanner/.venv/bin/python -m memebot.cli collect
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

`sudo nano /etc/systemd/system/memebot-bot.service` :

```ini
[Unit]
Description=Nirocall Radar memebot - bot Telegram (PAPER)
After=network-online.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/home/ubuntu/solana-memecoin-scanner
Environment=SSL_CERT_FILE=/home/ubuntu/solana-memecoin-scanner/.venv/lib/python3.12/site-packages/certifi/cacert.pem
ExecStart=/home/ubuntu/solana-memecoin-scanner/.venv/bin/python -m memebot.cli bot
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

Activer :

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now memebot-collect memebot-bot
sudo systemctl status memebot-collect memebot-bot   # doit dire active (running)
```

## 6. Premier démarrage Telegram

Dans Telegram, ouvre ton bot et envoie **`/start`** : comme la base est neuve, tu deviens
propriétaire (owner) automatiquement. Puis vérifie : **`/status`** (collecteur 🟢),
**`/progression`** (compteurs à zéro puis qui montent).

## 7. Pendant les 14 jours

- **Aucun changement de code** déployé sur le VPS pendant la collecte (les modifs restent
  dans la PR jusqu'à la fin).
- `/status`, `/progression`, `/daily` depuis Telegram pour surveiller.
- `/maj` fonctionne aussi sur le VPS si besoin (git pull + pip install + restart), mais à
  éviter pendant les 14 jours.
- L'alerte watchdog Telegram prévient si le collecteur meurt.
- Sauvegarde : `tar czf backup.tgz memebot.db journal/` à faire régulièrement sur le VPS,
  et la récupérer sur ton Mac avec `scp`.

## 8. À la fin des 14 jours

```bash
cd ~/solana-memecoin-scanner
. .venv/bin/activate
python3 -m memebot.cli validate
python3 -m memebot.cli analyze
```

Le verdict (confirmé / non confirmé / insuffisant) s'affiche ; `/progression` montre le détail.

---

## Rappels de sécurité

- Ne jamais partager le token BotFather ni le contenu du `.env`.
- Ne jamais ouvrir de port entrant sur le VPS (le bot n'en a pas besoin).
- `PAPER_ONLY=1` reste actif : aucune transaction, aucune clé privée, aucun achat — le bot
  ne fait qu'observer et notifier. Ce n'est pas un conseil financier.
