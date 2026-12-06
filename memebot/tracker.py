"""Détection pure des franchissements de seuils de market cap et des instantanés temporels."""

from dataclasses import dataclass


@dataclass(frozen=True)
class SnapshotTrigger:
    kind: str  # 'mcap' ou 'offset'
    label: str  # ex. 'mcap_12000' ou '+60s'
    at_ts: float


class CoinTracker:
    """Suit un coin et émet les instantanés prévus : seuils de mcap puis offsets après la décision."""

    def __init__(self, thresholds_usd, offsets_s, decision_threshold_usd: float):
        self.thresholds = tuple(sorted(thresholds_usd))
        self.offsets = tuple(sorted(offsets_s))
        self.decision_threshold = decision_threshold_usd
        self._prev_mcap = None
        self._t_decision = None
        self._emitted_mcap: set = set()
        self._emitted_offsets: set = set()

    def update(self, ts: float, mcap_usd):
        triggers = []
        if mcap_usd is not None:
            for th in self.thresholds:
                crossed = self._prev_mcap is None or self._prev_mcap < th
                if th not in self._emitted_mcap and crossed and mcap_usd >= th:
                    self._emitted_mcap.add(th)
                    triggers.append(SnapshotTrigger("mcap", f"mcap_{int(th)}", ts))
            if self._t_decision is None and mcap_usd >= self.decision_threshold:
                self._t_decision = ts
            self._prev_mcap = mcap_usd
        if self._t_decision is not None:
            for off in self.offsets:
                if off not in self._emitted_offsets and ts >= self._t_decision + off:
                    self._emitted_offsets.add(off)
                    triggers.append(SnapshotTrigger("offset", f"+{int(off)}s", ts))
        return triggers

    @property
    def t_decision(self):
        return self._t_decision

    def load_emitted(self, conn, mint) -> None:
        """Recharge depuis la base les triggers déjà émis (restart, /maj, crash).

        Sans ça, un coin déjà au-dessus de 12k$ réémettrait mcap_12000 avec
        t_decision = heure du redémarrage -> rug-check/enrichissement refaits avec des
        données postérieures au vrai franchissement (lookahead)."""
        for label, ts in conn.execute(
            "SELECT trigger, MIN(ts) FROM snapshots WHERE mint=? GROUP BY trigger", (mint,)
        ).fetchall():
            if label.startswith("mcap_"):
                try:
                    th = int(float(label[5:]))
                except ValueError:
                    continue
                self._emitted_mcap.add(float(th))
                if th == int(self.decision_threshold) and self._t_decision is None:
                    self._t_decision = ts
            elif label.startswith("+") and label.endswith("s"):
                try:
                    self._emitted_offsets.add(float(label[1:-1]))
                except ValueError:
                    pass


class GapDetector:
    """Détecte les trous : plus de `threshold_s` entre deux cycles."""

    def __init__(self, threshold_s: float = 60.0):
        self.threshold_s = threshold_s
        self._last_ts = None

    def seed(self, ts: float) -> None:
        """Amorce le détecteur avec un ts connu (dernier ts en base au redémarrage) :
        un arrêt du processus entre deux runs est alors détecté au premier cycle."""
        if self._last_ts is None:
            self._last_ts = ts

    def mark(self, ts: float):
        gap = None
        if self._last_ts is not None and ts - self._last_ts > self.threshold_s:
            gap = (self._last_ts, ts)
        self._last_ts = ts
        return gap
