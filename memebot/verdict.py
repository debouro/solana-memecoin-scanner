"""Verdict hors ligne : un signal bat-il le hasard sur des coins jamais vus ?"""

import enum
from dataclasses import dataclass, field


class Verdict(str, enum.Enum):
    CONFIRMED = "confirmé"
    NOT_CONFIRMED = "non confirmé"
    INSUFFICIENT = "insuffisant"


@dataclass
class VerdictResult:
    verdict: Verdict
    baseline_precision: float | None
    best_signal: str | None
    best_lift: float | None
    net_paper_gain_pct: float | None
    details: dict = field(default_factory=dict)


def compute_verdict(labels: dict, signals: dict, *, min_coins: int, min_winners: int,
                    min_alerts: int, lift_min: float) -> VerdictResult:
    """labels : {mint: {'label': 'gem'|'dead', 'pnl_pct': float}}
    signals : {mint: {nom_signal: valeur}}

    Mesure principale : précision des meilleures alertes (top k) face au hasard,
    plus le gain paper net. « Insuffisant » si pas assez de coins étiquetés.
    """
    labeled = {m: v for m, v in labels.items() if v.get("label") in ("gem", "dead")}
    total = len(labeled)
    winners = sum(1 for v in labeled.values() if v["label"] == "gem")
    if total < min_coins or winners < min_winners:
        return VerdictResult(
            Verdict.INSUFFICIENT,
            (winners / total) if total else None,
            None, None, None,
            {"coins": total, "winners": winners},
        )
    baseline = winners / total
    names = set()
    for s in signals.values():
        names.update(s.keys())
    best = None
    for name in sorted(names):
        vals = {
            m: s.get(name)
            for m, s in signals.items()
            if m in labeled and s.get(name) is not None
        }
        if len(vals) < min_alerts:
            continue
        ranked = sorted(vals.items(), key=lambda kv: kv[1], reverse=True)
        k = max(min_alerts, len(ranked) // 10)
        top = ranked[:k]
        precision = sum(1 for m, _ in top if labeled[m]["label"] == "gem") / k
        if baseline <= 0:
            continue
        lift = precision / baseline
        net_gain = sum(labeled[m].get("pnl_pct") or 0.0 for m, _ in top)
        if best is None or lift > best[2] or (lift == best[2] and net_gain > best[3]):
            best = (name, precision, lift, net_gain, k)
    if best is None:
        return VerdictResult(
            Verdict.INSUFFICIENT, baseline, None, None, None,
            {"coins": total, "winners": winners},
        )
    name, precision, lift, net_gain, k = best
    # IC95 bootstrap du lift du signal retenu (multiple-testing : on prend le MAX sur ~21
    # signaux, le lift ponctuel est gonflé -> on exige la borne basse > 1, même porte que rug_eval)
    import random

    rng = random.Random(42)
    pool = [(m, labeled[m]["label"] == "gem") for m in labeled
            if signals.get(m, {}).get(name) is not None]

    def _lift_of(samp):
        vv = {m: signals[m].get(name) for m, _ in samp if signals.get(m, {}).get(name) is not None}
        if not vv:
            return 0.0
        kk = max(min_alerts, len(vv) // 10)
        topm = [m for m, _ in sorted(vv.items(), key=lambda kv: kv[1], reverse=True)[:kk]]
        gem = dict(samp)
        prec = sum(1 for m in topm if gem[m]) / kk
        base_s = sum(1 for _, g in samp if g) / len(samp)
        return prec / base_s if base_s > 0 else 0.0

    n = len(pool)
    boots = sorted(_lift_of([pool[rng.randrange(n)] for _ in range(n)]) for _ in range(200))
    lift_ci = (boots[int(0.025 * 200)], boots[int(0.975 * 200) - 1])
    verdict = (
        Verdict.CONFIRMED
        if (lift >= lift_min and net_gain > 0 and k >= min_alerts and lift_ci[0] > 1.0)
        else Verdict.NOT_CONFIRMED
    )
    return VerdictResult(
        verdict, baseline, name, lift, net_gain,
        {"coins": total, "winners": winners, "alerts": k, "precision": precision,
         "lift_ci": [lift_ci[0], lift_ci[1]]},
    )
