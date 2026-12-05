"""État des sources de collecte pour /status : compteurs par source (journal, dernière heure)
et statut live (ping HTTP pour l'API pump.fun et DexScreener, fraîcheur WS depuis le journal).
Lecture seule."""

import gzip
import json
import time
from pathlib import Path

import requests


def _journal_files_covering(journal_dir: Path, since_ts: float, now_ts: float) -> list:
    """Fichiers horaires du journal couvrant [since_ts, now_ts] (inclus)."""
    import datetime as _dt
    start = _dt.datetime.fromtimestamp(since_ts, tz=_dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
    end = _dt.datetime.fromtimestamp(now_ts, tz=_dt.timezone.utc)
    files = []
    h = start
    while h <= end:
        p = journal_dir / f"{h.strftime('%Y%m%d%H')}.jsonl.gz"
        if p.exists():
            files.append(p)
        h += _dt.timedelta(hours=1)
    return sorted(files)


def _iter_events(journal_dir, since_ts: float, now_ts: float = None):
    now_ts = time.time() if now_ts is None else now_ts
    for p in _journal_files_covering(Path(journal_dir), since_ts, now_ts):
        try:
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        try:
                            ev = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if ev.get("ts", 0) >= since_ts:
                            yield ev
        except OSError:
            continue


def source_counts(journal_dir, now: float, window_s: float = 3600.0) -> dict:
    """Nb de nouveaux coins par source sur la fenêtre : pumpportal_ws / http_backfill / dexscreener_boosts."""
    counts = {"pumpportal_ws": 0, "http_backfill": 0, "dexscreener_boosts": 0}
    for ev in _iter_events(journal_dir, now - window_s, now):
        if ev.get("type") != "new_token":
            continue
        src = ev.get("event", {}).get("source") or "pumpportal_ws"
        counts[src] = counts.get(src, 0) + 1
    return counts


def ws_freshness(journal_dir, now: float) -> dict:
    """Âge (s) du dernier événement WS par flux, d'après le journal : {stream: age_s}."""
    last = {}
    errors = 0
    for ev in _iter_events(journal_dir, now - 3600.0, now):
        if ev.get("type") == "ws_stats":
            last[ev.get("stream", "?")] = max(last.get(ev.get("stream", "?"), 0), ev["ts"])
        elif ev.get("type") == "ws_error":
            errors += 1
    return {s: now - ts for s, ts in last.items()}, errors


def http_ping(url: str, timeout_s: float = 5.0, expect_json: bool = False) -> tuple:
    """(ok, détail) : GET léger, lecture seule. expect_json=True exige un corps JSON valide
    (sinon un challenge Cloudflare en HTTP 200/HTML passerait pour un succès)."""
    t0 = time.time()
    try:
        r = requests.get(url, timeout=timeout_s)
        ms = int((time.time() - t0) * 1000)
        if r.status_code != 200:
            return False, f"HTTP {r.status_code} en {ms} ms"
        if expect_json:
            try:
                r.json()  # corps complet (tronquer casserait le parsing des grosses réponses)
            except ValueError:
                return False, f"HTTP 200 mais corps non-JSON (challenge ?) en {ms} ms"
        return True, f"HTTP 200 en {ms} ms"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {str(exc)[:80]}"


def rpc_ping(url: str, timeout_s: float = 5.0) -> tuple:
    """Ping RPC (getHealth, 1 crédit) : (ok, détail)."""
    t0 = time.time()
    try:
        r = requests.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "getHealth"}, timeout=timeout_s)
        ms = int((time.time() - t0) * 1000)
        if r.status_code != 200:
            return False, f"HTTP {r.status_code} en {ms} ms"
        data = r.json()
        if data.get("error"):
            return False, f"erreur RPC ({str(data['error'])[:50]}) en {ms} ms"
        return data.get("result") == "ok", f"{'ok' if data.get('result') == 'ok' else data.get('result')} en {ms} ms"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {str(exc)[:60]}"


def _rpc_label(url: str) -> str:
    from urllib.parse import urlparse
    host = urlparse(url).netloc
    if "helius" in host:
        return "Helius"
    if "alchemy" in host:
        return "Alchemy"
    if "tatum" in host:
        return "Tatum"
    return host


def build_health_section(settings, now: float = None, conn=None) -> str:
    now = time.time() if now is None else now
    counts = source_counts(settings.journal_dir, now)
    fresh, ws_errors = ws_freshness(settings.journal_dir, now)

    def fmt_age(age):
        return "aucun evt sur 1 h" if age is None else f"il y a {int(age)} s"

    lines = ["🔌 Sources (dernière heure) :"]
    base_thr = getattr(settings, "ws_alert_down_s", 180.0)
    for stream in ("tokens", "trades"):
        age = fresh.get(stream)
        thr = getattr(settings, "ws_alert_down_trades_s", base_thr) if stream == "trades" else base_thr
        # aucun ws_stats sur la fenêtre = le flux est muet depuis au moins 1 h -> 🔴
        state = "🟢 actif" if (age is not None and age <= thr) else "🔴 muet"
        lines.append(f"- PumpPortal WS {stream} : {state} (dernier evt {fmt_age(age)})")
    if ws_errors:
        lines.append(f"  · {ws_errors} erreur(s) WS sur 1 h (reconnexions)")

    api_url = (settings.pumpfun_api_urls[0] if settings.pumpfun_api_urls else "") + \
        "/coins?limit=1&offset=0&sort=created_timestamp&order=DESC&includeNsfw=true"
    ok, detail = http_ping(api_url, timeout_s=settings.request_timeout_s, expect_json=True)
    lines.append(f"- API pump.fun (backfill) : {'🟢' if ok else '🔴'} {detail}")

    dex_url = f"{settings.dexscreener_base_url}/token-boosts/latest/v1"
    ok, detail = http_ping(dex_url, timeout_s=settings.request_timeout_s, expect_json=True)
    lines.append(f"- DexScreener (boosts) : {'🟢' if ok else '🔴'} {detail}")

    for url in getattr(settings, "solana_rpc_urls", ()) or ():
        ok, detail = rpc_ping(url, timeout_s=settings.request_timeout_s)
        lines.append(f"- RPC {_rpc_label(url)} : {'🟢' if ok else '🔴'} {detail}")

    lines.append(f"· coins/1h : PumpPortal {counts['pumpportal_ws']} · API pump.fun {counts['http_backfill']} · DexScreener {counts['dexscreener_boosts']}")
    if conn is not None:
        t1h = conn.execute("SELECT COUNT(*) FROM trades WHERE ts > ?", (now - 3600,)).fetchone()[0]
        lines.append(f"· trades/1h (WS + backfill RPC Helius) : {t1h}")
    return "\n".join(lines)
