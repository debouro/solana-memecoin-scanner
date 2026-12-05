"""Mise à jour + redémarrage des services depuis Telegram — réservé au propriétaire.

/maj : git pull --ff-only, puis redémarrage du collecteur (STOP propre + relance détachée)
et du bot (processus détaché qui attend 2 s, puis le processus courant s'éteint).
Les processus détachés reçoivent SSL_CERT_FILE (bundle certifi) automatiquement.
"""

import os
import signal
import subprocess
import time
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent


def plan_collect_restart(project_dir, stop_file="STOP", lock_file="memebot.lock"):
    """Chemins utilisés pour l'arrêt propre puis le redémarrage du collecteur."""
    return Path(project_dir) / stop_file, Path(project_dir) / lock_file


def spawn_detached(cmd, cwd, log_name, env=None):
    """Lance une commande détachée (nouvelle session, sortie dans <cwd>/<log_name>)."""
    cwd = Path(cwd)
    log = open(cwd / log_name, "ab")
    proc = subprocess.Popen(
        cmd, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
        start_new_session=True, env=env,
    )
    log.close()  # le fils garde son descripteur ; on ferme notre copie
    return proc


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


def _run_group(cmd, cwd, timeout_s, env=None):
    """subprocess avec timeout + KILL DU GROUPE DE PROCESSUS entier (start_new_session).

    Pourquoi : subprocess.run(timeout=...) ne tue que le fils direct ; si git (ou pip) a lancé
    des enfants (git fetch, git-remote-https, helper de credentials qui attend un prompt),
    communicate() bloque indéfiniment sur les pipes tenus par ces enfants -> /maj bloqué 30 min.
    Ici : stdin=DEVNULL + GIT_TERMINAL_PROMPT=0 (jamais de prompt interactif) et killpg sur timeout.
    Retourne (ok, sortie combinée).
    """
    run_env = dict(env if env is not None else os.environ)
    run_env.setdefault("GIT_TERMINAL_PROMPT", "0")
    proc = subprocess.Popen(
        cmd, cwd=str(cwd), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        start_new_session=True, env=run_env,  # proc.pid == pgid du groupe
    )
    try:
        out, _ = proc.communicate(timeout=timeout_s)
        return proc.returncode == 0, (out or "").strip()
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # tue git + fetch + remote-https + helpers
        except (ProcessLookupError, PermissionError):
            pass
        out, _ = proc.communicate()  # les pipes se ferment une fois tout le groupe mort
        return False, f"timeout après {timeout_s}s (groupe de processus tué)\n{(out or '').strip()}"


def pip_install(project_dir, timeout_s=300):
    """pip install -r requirements.txt (met à jour les dépendances après un /maj). Retourne (ok, sortie)."""
    import sys

    return _run_group(
        [sys.executable, "-m", "pip", "install", "-q", "-r", "requirements.txt"],
        project_dir, timeout_s,
    )


def git_pull(project_dir, timeout_s=60):
    """git pull --ff-only, sans prompt possible (credential.helper vide) et kill du groupe sur timeout."""
    return _run_group(
        ["git", "-c", "credential.helper=", "pull", "--ff-only"],
        project_dir, timeout_s,
    )


def certifi_env(base_env=None):
    """Environnement pour processus détachés, avec SSL_CERT_FILE pointant sur le bundle certifi."""
    env = dict(base_env if base_env is not None else os.environ)
    try:
        path = subprocess.check_output(
            ["python3", "-c", "import certifi; print(certifi.where())"],
            text=True, timeout=15,
        ).strip()
        if path:
            env["SSL_CERT_FILE"] = path
    except Exception:
        pass
    return env


def default_collect_cmd(project_dir):
    """Commande de relance par défaut : le python du venv s'il existe (dépendances installées),
    sinon python3 système."""
    venv_python = Path(project_dir) / ".venv" / "bin" / "python"
    if venv_python.exists():
        return [str(venv_python), "-m", "memebot.cli", "collect"]
    return ["python3", "-m", "memebot.cli", "collect"]


def restart_collect(project_dir, stop_file="STOP", lock_file="memebot.lock", env=None,
                    log_name="collect.log", cmd=None, timeout_s=30.0,
                    term_wait_s=10.0, kill_wait_s=5.0) -> bool:
    """Arrêt du collecteur (STOP, puis SIGTERM, puis SIGKILL si besoin) et relance détachée.

    True si relancé. Le fichier STOP est supprimé avant la relance : sinon le nouveau
    collecteur le verrait au démarrage et s'arrêterait aussitôt.
    """
    stop_path, lock_path = plan_collect_restart(project_dir, stop_file, lock_file)
    if lock_path.exists() and not lock_pid_alive(lock_path):
        lock_path.unlink(missing_ok=True)  # verrou périmé (processus tué ex: pkill) : on le nettoie
    stop_path.touch()
    if not wait_lock_release(lock_path, timeout_s=timeout_s):
        pid = lock_pid(lock_path)
        if pid is not None:
            # le collecteur ne réagit pas au STOP (boucle WS bloquée) : SIGTERM propre, puis SIGKILL
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            if not wait_lock_release(lock_path, timeout_s=term_wait_s):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                wait_lock_release(lock_path, timeout_s=kill_wait_s)
        if lock_path.exists() and lock_pid_alive(lock_path):
            return False
        lock_path.unlink(missing_ok=True)
    stop_path.unlink(missing_ok=True)
    spawn_detached(cmd or default_collect_cmd(project_dir), project_dir, log_name, env=env)
    return True


def state_emoji(state: str) -> str:
    """Emoji d'état du collecteur : 🟢 actif, 🟡 redémarrage en cours, 🔴 arrêté."""
    return {"running": "🟢", "restarting": "🟡", "down": "🔴"}.get(state, "⚪")


def lock_pid(lock_path):
    """PID contenu dans le fichier verrou, ou None."""
    try:
        return int(Path(lock_path).read_text().strip())
    except (OSError, ValueError):
        return None


def lock_pid_alive(lock_path) -> bool:
    """True si le PID du fichier verrou correspond à un processus vivant (un zombie = mort)."""
    pid = lock_pid(lock_path)
    if pid is None:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # zombie : os.kill(pid, 0) réussit encore, mais le processus est mort
        out = subprocess.run(
            ["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True, timeout=5
        ).stdout.strip()
        if out.startswith("Z"):
            return False
    except Exception:
        pass
    return True


def collecteur_state(conn, project_dir, now=None, grace_s=120.0, lock_file="memebot.lock") -> str:
    """État du collecteur vu par le chien de garde : 'running', 'restarting' ou 'down'.

    - 'running' : le verrou memebot.lock est présent.
    - 'restarting' : pas de verrou mais un /restart, /maj ou /stop récent (< grace_s) — on attend.
    - 'down' : pas de verrou et aucun arrêt/redémarrage volontaire récent -> arrêt inattendu.
    """
    from . import db

    now = time.time() if now is None else now
    lock = Path(project_dir) / lock_file
    if lock.exists() and lock_pid_alive(lock):
        return "running"  # verrou présent ET pid vivant
    # verrou présent mais pid mort (processus tué ex: SIGKILL) = PAS actif : on ne doit pas
    # afficher un faux 🟢 pendant des heures
    for key in ("last_restart_collecteur", "last_stop_collecteur"):
        raw = db.get_meta(conn, key)
        if raw:
            try:
                if now - float(raw) <= grace_s:
                    return "restarting"
            except (TypeError, ValueError):
                pass
    return "down"


def stop_collect(project_dir, stop_file="STOP", lock_file="memebot.lock", timeout_s=30.0) -> bool:
    """Arrêt propre du collecteur via le fichier STOP. True si le verrou a été libéré."""
    stop_path, lock_path = plan_collect_restart(project_dir, stop_file, lock_file)
    stop_path.touch()
    return wait_lock_release(lock_path, timeout_s=timeout_s)


def restart_bot_detached(project_dir, delay_s=2, env=None, log_name="bot.log"):
    """Programme le redémarrage du bot dans un processus détaché (le courant devra s'éteindre)."""
    spawn_detached(
        ["/bin/sh", "-c", f"sleep {delay_s} && exec python3 -m memebot.cli bot"],
        project_dir, log_name, env=env,
    )
