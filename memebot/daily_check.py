"""Contrôle quotidien : état de santé de la collecte (équivalent du daily_check du cahier des charges)."""

import shutil
import time
from pathlib import Path

from . import db


def daily_check(conn, journal_dir: str, database_path: str) -> dict:
    journal = Path(journal_dir)
    journal_mb = 0.0
    if journal.is_dir():
        journal_mb = sum(p.stat().st_size for p in journal.glob("*.jsonl.gz")) / (1024 * 1024)
    return {
        "at": time.time(),
        "counts": db.counts(conn),
        "owner_registered": db.get_meta(conn, "owner_chat_id") is not None,
        "latest_verdict": db.latest_verdict(conn),
        "journal_mb": round(journal_mb, 2),
        "disk_free_mb": round(shutil.disk_usage(str(Path(database_path).parent or ".")).free / (1024 * 1024), 2),
    }


def format_report(summary: dict) -> str:
    lines = [
        f"Contrôle du {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(summary['at']))} UTC",
        f"Propriétaire enregistré : {'oui' if summary['owner_registered'] else 'non'}",
        "Compteurs : " + ", ".join(f"{k}={v}" for k, v in summary["counts"].items()),
        f"Journal : {summary['journal_mb']} Mo",
        f"Disque libre : {summary['disk_free_mb']} Mo",
    ]
    verdict = summary["latest_verdict"]
    lines.append(f"Dernier verdict : {verdict['verdict'] if verdict else 'aucun'}")
    return "\n".join(lines)
