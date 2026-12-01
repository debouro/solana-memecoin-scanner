"""Journal brut rejouable : un fichier JSONL compressé (gzip) par heure UTC."""

import datetime as _dt
import gzip
import json
import threading
import time
from pathlib import Path


def _file_for(directory: Path, ts: float) -> Path:
    hour = _dt.datetime.fromtimestamp(ts, tz=_dt.timezone.utc).strftime("%Y%m%d%H")
    return directory / f"{hour}.jsonl.gz"


class Journal:
    def __init__(self, directory: str | Path):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()  # appends possibles depuis plusieurs threads (batchs parallèles)

    def append(self, event: dict) -> Path:
        event = dict(event)
        event.setdefault("ts", time.time())
        path = _file_for(self.directory, event["ts"])
        line = json.dumps(event, ensure_ascii=False) + "\n"
        with self._lock:
            with gzip.open(path, "at", encoding="utf-8") as fh:
                fh.write(line)
        return path

    def iter_events(self):
        for path in sorted(self.directory.glob("*.jsonl.gz")):
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        yield json.loads(line)

    def total_bytes(self) -> int:
        return sum(p.stat().st_size for p in self.directory.glob("*.jsonl.gz"))

    def enforce_limits(self, keep_days: int, max_mb: int) -> dict:
        """Supprime les fichiers hors rétention ; avertit près du plafond de stockage."""
        now = time.time()
        removed = 0
        for path in sorted(self.directory.glob("*.jsonl.gz")):
            age_days = (now - path.stat().st_mtime) / 86400.0
            if age_days > keep_days:
                path.unlink()
                removed += 1
        size_mb = self.total_bytes() / (1024 * 1024)
        return {
            "removed_files": removed,
            "size_mb": round(size_mb, 2),
            "max_mb": max_mb,
            "warning": size_mb >= 0.8 * max_mb,
        }
