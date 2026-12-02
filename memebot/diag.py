"""/diag — diagnostic complet de la collecte (lecture seule) : process, sources live,
rythmes, erreurs récentes, trous, base, prêt pour l'analyse, sécurité.
Conçu pour tenir dans un message Telegram (< 4096 caractères)."""

import shutil
import subprocess
import time
from pathlib import Path

from . import db, health
from .journal import Journal


def _rates(conn, now: float) -> dict:
    """Rythmes sur 30 min / 1 h / 24 h depuis la base (created_at / ts)."""
    out = {}
    for label, w in (("30min", 1800.0), ("1h", 3600.0), ("24h", 86400.0)):
        coins = conn.execute("SELECT COUNT(*) FROM coins WHERE created_at > ?", (now - w,)).fetchone()[0]
        trades = conn.execute("SELECT COUNT(*) FROM trades WHERE ts > ?", (now - w,)).fetchone()[0]
        snaps = conn.execute("SELECT COUNT(*) FROM snapshots WHERE ts > ?", (now - w,)).fetchone()[0]
        out[label] = (coins, trades, snaps)
    return out


def _error_summary(journal_dir, now: float, window_s: float = 3600.0, max_examples: int = 2) -> list:
    """Compteurs d'erreurs sur la fenêtre + derniers exemples."""
    wanted = ("ws_error", "ws_read_timeout", "rpc_batch_error", "backfill_error", "trade_tx_error")
    counts = {t: 0 for t in wanted}
    examples = []
    for ev in health._iter_events(journal_dir, now - window_s, now):
        t = ev.get("type")
        if t in counts:
            counts[t] += 1
            if len(examples) < max_examples * 3:
                examples.append(ev)
    lines = [f"{t}: {n}" for t, n in counts.items() if n]
    ex = [f"  · {e.get('type')} {str(e.get('error') or e.get('stream') or '')[:60]}" for e in examples[-max_examples:]]
    return lines + ex


def _gaps_summary(conn, now: float) -> list:
    total = conn.execute("SELECT COUNT(*) FROM gaps").fetchone()[0]
    # un trou = une ligne PAR COIN : on compte les épisodes distincts (start,end,kind) pour la durée
    episodes = conn.execute(
        "SELECT DISTINCT start_ts, end_ts, kind FROM gaps WHERE start_ts > ?", (now - 86400.0,)
    ).fetchall()
    dur24 = sum(e - s for s, e, _ in episodes)
    lines = [f"total: {total} lignes · dernières 24 h: {len(episodes)} épisode(s) de trou ({int(dur24 // 60)} min cumulées)"]
    row = conn.execute(
        "SELECT start_ts, end_ts, kind FROM gaps ORDER BY start_ts DESC LIMIT 1"
    ).fetchone()
    if row:
        s, e, kind = row
        lines.append(f"  dernier : {time.strftime('%H:%M', time.localtime(s))}→{time.strftime('%H:%M', time.localtime(e))} "
                     f"({int((e - s) // 60)} min, {kind})")
    return lines


def _process_info(conn, settings) -> list:
    from . import restart as restart_mod
    lines = []
    lock = Path(restart_mod.PROJECT_DIR) / "memebot.lock"
    state = restart_mod.collecteur_state(conn, restart_mod.PROJECT_DIR) if lock.exists() else "down"
    pid = restart_mod.lock_pid(lock)
    if pid:
        try:
            with open(f"/proc/{pid}/status") as fh:
                rss = next((int(l.split()[1]) / 1024 for l in fh if l.startswith("VmRSS")), None)
            lines.append(f"collecteur : {state} (pid {pid}" + (f", {rss:.0f} Mo RSS" if rss else "") + ")")
        except OSError:
            lines.append(f"collecteur : verrou présent mais pid {pid} illisible")
    else:
        lines.append(f"collecteur : {state}")
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=restart_mod.PROJECT_DIR,
                                capture_output=True, text=True, timeout=5).stdout.strip()
        lines.append(f"code : {commit}")
    except Exception:
        pass
    free_mb = shutil.disk_usage(str(Path(settings.database_path).parent or ".")).free / 1e6
    lines.append(f"disque libre : {free_mb:.0f} Mo")
    return lines


def build_diag(conn, settings, now: float = None) -> str:
    now = time.time() if now is None else now
    c = db.counts(conn)
    verdict = db.latest_verdict(conn)
    crossed = conn.execute(
        "SELECT COUNT(DISTINCT s.mint) FROM snapshots s JOIN coins co ON co.mint=s.mint "
        "WHERE s.trigger=? AND co.curve_type='standard'", (f"mcap_{int(settings.mcap_thresholds_usd[0])}",)
    ).fetchone()[0]

    parts = ["🩺 /diag — " + time.strftime("%d/%m %H:%M UTC", time.gmtime(now))]
    parts.append("⚙️ Process :\n" + "\n".join("- " + l for l in _process_info(conn, settings)))
    parts.append(health.build_health_section(settings, now))  # inclut déjà son titre « 🔌 Sources »
    rates = _rates(conn, now)
    src = health.source_counts(settings.journal_dir, now, window_s=3600.0)
    parts.append(
        "📈 Rythmes :\n"
        + "\n".join(f"- {k} : {v[0]} coins · {v[1]} trades · {v[2]} snapshots" for k, v in rates.items())
        + f"\n- coins/1h par source : PumpPortal {src['pumpportal_ws']} · API {src['http_backfill']} · DexScreener {src['dexscreener_boosts']}"
    )
    parts.append("🚨 Erreurs (1 h) :\n" + ("\n".join("- " + l for l in _error_summary(settings.journal_dir, now)) or "- aucune"))
    parts.append("🕳️ Trous :\n" + "\n".join("- " + l for l in _gaps_summary(conn, now)))
    non_std = conn.execute("SELECT COUNT(*) FROM coins WHERE curve_type IN ('mayhem','unknown') OR curve_type IS NULL").fetchone()[0]
    migrated = conn.execute("SELECT COUNT(*) FROM coins WHERE status='migrated'").fetchone()[0]
    jsize = Journal(settings.journal_dir).total_bytes() / 1e6 if Path(settings.journal_dir).is_dir() else 0.0
    dbsize = Path(settings.database_path).stat().st_size / 1e6 if Path(settings.database_path).exists() else 0.0
    parts.append(
        "💾 Base :\n"
        f"- coins {c['coins']} (standard analysables, {non_std} mayhem/inconnus, {migrated} migrés) · trades {c['trades']} · snapshots {c['snapshots']}\n"
        f"- labels {c['labels']} · signaux {c['signals']} · verdict {verdict['verdict'] if verdict else 'aucun'}\n"
        f"- taille : db {dbsize:.0f} Mo · journal {jsize:.0f} Mo"
    )
    parts.append(
        f"🎯 Prêt pour analyze : {crossed} coins ont franchi {settings.mcap_thresholds_usd[0] / 1000:.0f}k$ "
        f"(standard) — min requis {settings.min_coins_for_verdict}"
    )
    parts.append(
        "🔒 Sécurité :\n"
        f"- PAPER {'✅' if settings.paper_only else '🔴'} · alertes non validées {'🔴 ACTIVÉES' if settings.allow_unvalidated_alerts else '✅ verrouillées'}"
        f" · propriétaire {'✅' if db.get_meta(conn, 'owner_chat_id') else '🔴 non enregistré'}"
    )
    txt = "\n\n".join(parts)
    return txt[:4000] + "\n… (tronqué)" if len(txt) > 4000 else txt
