# Références externes du projet

Documents de la personne suivie sur Telegram ("Niro" / projet **Gemwave**, ex-« Nirocall Radar memebot »), qui sont la base fonctionnelle de notre bot. Code source non disponible : notre collecteur/bot (branche `vibe/telegram-memebot-4774e3`) reproduit cette méthode.

| Fichier | Contenu |
| --- | --- |
| `memebot-v6.0.0.pdf` (6 p.) | Spec « Nirocall Radar memebot V6 » (13/11/2026) : collecteur pump.fun en mode PAPER, collecte 14 jours, journal rejouable, trous par coin, étiquette « pépite » (entrée 40 s après 12k$, ticket 47,50 $, +100 % avant −50 % en 1 h), 18 signaux à t0 uniquement (anti-fuite), verdict confirmé/non confirmé/insuffisant, alertes verrouillées tant que non « confirmé ». Verdict au 13/11 : « insuffisant ». |
| `Gemwave_Cahier_des_charges.pdf` (14 p.) | Cahier des charges complet V3 (01/12/2026) : règles non négociables (aucune clé de wallet, mode PAPER, secrets en .env uniquement, règle gelée hash `dffc2b8638e253f6`, journal en ajout seul), architecture 3 processus, collecteur V6.3.1, moteur de calls (6 filtres profil A à t0+30 s), fenêtre de mesure 14 j (28/11 20:32:53 → 12/12 20:32:53), hébergement VPS, budget, risques. |
| `Gemwave_Presentation.pdf` | Présentation du projet Gemwave (contexte d'origine). |

## Ce que notre projet en reprend

- Mode PAPER strict, propriétaire unique (premier `/start`), aucune alerte tant que le verdict n'est pas « confirmé » (badge « non validé » si forcé).
- Collecte des nouveaux coins pump.fun + trous marqués par coin + exclusion des coins impactés de l'analyse (`gaps` / `gap_overlaps`).
- Analyse hors ligne après la collecte : `python3 -m memebot.cli analyze` → étiquettes, signaux, verdict.
