"""Profil des gems : à partir des étiquettes (gem/dead), compare toutes les features
enregistrées à t0 (instantané de décision + signaux + métadonnées IPFS enrichies hors ligne)
entre gagnants et perdants, pour faire émerger les critères communs des gems (classés par lift).

Les features meta:* viennent de la table coin_meta (commande enrich-meta, métadonnée immutable
fixée à la création du coin) : elles étaient connues AVANT la décision à 12k$ -> aucun lookahead.
Un coin sans meta lue reste absent de ces features (NULL, jamais 0).
"""

from . import db


def gem_profile(conn) -> dict:
    labels = conn.execute("SELECT mint, label, pnl_pct, t_decision FROM labels").fetchall()
    if not labels:
        return {"error": "aucune étiquette pour le moment (l'analyse n'a pas encore tourné)"}
    labeled = {}
    for r in labels:
        if r[1] in ("gem", "dead"):
            labeled[r[0]] = {"label": r[1], "pnl": r[2], "t_dec": r[3]}
    total = len(labeled)
    winners = sum(1 for v in labeled.values() if v["label"] == "gem")
    baseline = winners / total if total else 0.0

    # instantané de décision (premier snapshot mcap_*) par coin
    dec = {}
    for mint, ts, mcap, holders, top10, creator, prog in conn.execute(
        "SELECT mint, ts, mcap_usd, holders, top10_weight, creator_share, curve_progress "
        "FROM snapshots WHERE trigger LIKE 'mcap_%' ORDER BY ts"
    ):
        if mint not in dec:
            dec[mint] = {"mcap_decision": mcap, "holders": holders, "top10": top10,
                         "dev_share": creator, "curve_progress": prog}

    # signaux à t0 (as_of = t_decision)
    feats = {m: dict(dec.get(m, {})) for m in labeled}
    for mint, as_of, name, value in conn.execute(
        "SELECT mint, as_of, name, value FROM signals"
    ):
        if mint in labeled and as_of is not None and labeled[mint]["t_dec"] is not None \
                and abs(as_of - labeled[mint]["t_dec"]) < 1.0 and value is not None:
            feats[mint][f"sig:{name}"] = value

    # métadonnées IPFS enrichies hors ligne (connues dès la création -> valides à t0).
    # Sémantique : une ligne coin_meta = métadonnée lue (champ NULL = "absent chez le créateur" -> 0) ;
    # un coin ABSENT de coin_meta = métadonnée inconnue -> feature laissée à NULL (jamais 0).
    if db.has_table(conn, "coin_meta"):
        for mint, tw, tg, web, desc in conn.execute(
            "SELECT mint, twitter, telegram, website, description FROM coin_meta"
        ):
            if mint not in labeled:
                continue
            feats[mint]["meta:has_twitter"] = 1.0 if tw else 0.0
            feats[mint]["meta:has_telegram"] = 1.0 if tg else 0.0
            feats[mint]["meta:has_website"] = 1.0 if web else 0.0
            feats[mint]["meta:desc_len"] = float(len(desc or ""))

    # stats par feature
    names = sorted({k for f in feats.values() for k in f})
    def _best_lift(pairs):
        # seuil médian, meilleur des deux côtés : (lift, direction, thr, precision)
        nums = [v for _, v in pairs]
        thr = sorted(nums)[len(nums) // 2]
        best = None
        for ge in (True, False):
            group = [m for m, v in pairs if (v >= thr) == ge]
            if not group or baseline <= 0:
                continue
            prec = sum(1 for m in group if labeled[m]["label"] == "gem") / len(group)
            lift = prec / baseline
            if best is None or lift > best[0]:
                best = (lift, ">= thr" if ge else "< thr", thr, prec)
        return best

    rows = []
    for name in names:
        vals = [(m, feats[m][name]) for m in labeled if feats[m].get(name) is not None]
        if len(vals) < 4:
            continue
        nums = [v for _, v in vals]
        if len(set(nums)) < 2:
            continue  # feature constante : aucun pouvoir discriminant
        gems = [v for m, v in vals if labeled[m]["label"] == "gem"]
        dead = [v for m, v in vals if labeled[m]["label"] == "dead"]
        best = _best_lift(vals)
        if best is None:
            continue
        lift, direction, thr, prec = best
        # IC95 bootstrap du lift (même porte que rug_eval : retenir si borne inf > 1)
        from .rug_eval import _bootstrap_ci
        lift_ci = _bootstrap_ci(vals, lambda s: (_best_lift(s) or (0.0,))[0], n_boot=200, seed=42)
        rows.append({
            "name": name,
            "coverage": len(vals),
            "mean_gem": sum(gems) / len(gems) if gems else None,
            "mean_dead": sum(dead) / len(dead) if dead else None,
            "seuil": thr,
            "direction": direction,
            "precision": prec,
            "lift": lift,
            "lift_ci": lift_ci,
        })
    rows.sort(key=lambda r: r["lift"], reverse=True)
    return {"total": total, "winners": winners, "baseline": baseline, "features": rows}


def format_profile(report: dict) -> str:
    if "error" in report:
        return f"🔬 Profil des gems : {report['error']}"
    lines = [
        f"🔬 Profil des gems — {report['winners']} gems / {report['total']} étiquetés "
        f"(hasard = {report['baseline'] * 100:.0f} %)",
        "Features classées par lift (seuil médian) :",
        "",
        f"{'feature':<28} {'couv.':>5} {'moy gem':>9} {'moy dead':>9} {'seuil':>10} {'lift':>5} {'IC95':>13}",
    ]
    for r in report["features"][:15]:
        mg = f"{r['mean_gem']:.3g}" if r["mean_gem"] is not None else "—"
        md = f"{r['mean_dead']:.3g}" if r["mean_dead"] is not None else "—"
        seuil = f"{r['direction']}{format(r['seuil'], '.4g')}"
        ci = r.get("lift_ci")
        ci_s = f"{ci[0]:.2f}-{ci[1]:.2f}" if ci and ci[0] is not None else "—"
        lines.append(
            f"{r['name'][:28]:<28} {r['coverage']:>5} {mg:>9} {md:>9} {seuil:>10} {r['lift']:>5.2f} {ci_s:>13}"
        )
    if report["features"]:
        top = report["features"][0]
        ci = top.get("lift_ci")
        ci_s = f", IC95 {ci[0]:.2f}-{ci[1]:.2f}" if ci and ci[0] is not None else ""
        lines += [
            "",
            f"🏆 Critère le plus discriminant : {top['name']} "
            f"({top['direction']} {top['seuil']:.4g}, lift {top['lift']:.2f}{ci_s})",
            "Porte de confiance (comme rug_eval) : retenir une feature seulement si IC95 du lift > 1.",
        ]
    else:
        lines.append("(aucune feature discriminante trouvée)")
    return "\n".join(lines)
