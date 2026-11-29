"""Redémarrage des services (collecteur / bot) depuis Telegram — réservé au propriétaire.

Le collecteur s'arrête proprement via le fichier STOP puis est relancé détaché
(session propre, logs dans collect.log). Le bot se relance via un processus
détaché qui attend 2 s, puis le processus courant s'éteint.
"""

import subprocess
import time
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent


def plan_collect_restart(project_dir, stop_file="STOP", lock_file="memebot.lock"):
    """Chemins utilisés pour l'arrêt propre puis le redémarrage du collecteur."""
    return Path(project_dir) / stop_file, Path(project_dir) / lock_file


def spawn_detached(cmd, cwd, log_name):
    """Lance une commande détachée (nouvelle session, sortie dans <cwd>/<log_name>)."""
    cwd = Path(cwd)
    log = open(cwd / log_name, "ab")
    return subprocess.Popen(
        cmd, cwd=str(cwd), stdout=log, stderr=subprocess.STDOUT, start_new_session=True
    )


def wait_lock_release(lock_path, timeout_s=30.0, step_s=1.0) -> bool:
    """Attend que le verrou du collecteur disparaisse (arrêt propre terminé)."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if not Path(lock_path).exists():
            return True
        time.sleep(step_s)
    return not Path(lock_path).exists()


def pending_restarts(conn, now=None, window_s=300.0) -> dict:
    """Redémarrages récents non encore confirmés : {'bot': ts_raw, 'collecteur': ts_raw}.

    Un redémarrage est « en attente » si last_restart_<cible> existe, n'est pas encore
    acquitté (last_restart_<cible>_ack) et date de moins de window_s secondes.
    """
    from . import db

    now = time.time() if now is None else now
    out = {}
    for target in ("bot", "collecteur"):
        raw = db.get_meta(conn, f"last_restart_{target}")
        ack = db.get_meta(conn, f"last_restart_{target}_ack")
        if not raw or ack == raw:
            continue
        try:
            ts = float(raw)
        except (TypeError, ValueError):
            continue
        if now - ts <= window_s:
            out[target] = raw
    return out
