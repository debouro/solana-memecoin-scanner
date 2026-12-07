"""Signaux calculés à l'instant de décision : aucun événement postérieur à `as_of` n'est lu."""

import time

SIGNAL_NAMES = (
    "time_to_threshold_s",
    "mcap_velocity_30s_usd",
    "mcap_velocity_120s_usd",
    "unique_buyers",
    "buy_sell_balance",
    "avg_buy_size_usd",
    "top_wallet_weight",
    "repeat_buyers",
    "creator_sell_usd",
    "bundles_count",
    "holders",
    "top10_weight",
    "curve_progress",
    "creator_prior_coins",
    "name_duplicates",
    "has_social",
    "hour_utc",
    "day_of_week_utc",   # 0=lundi .. 6=dimanche (dérivé gratuit du timestamp de décision)
    "is_us_session",     # 1 si 13h<=h<21h UTC (session US), sinon 0
    "weekend_utc",       # 1 si samedi/dimanche UTC
    "market_heat_crossings_1h",
)


def compute_signals(events: dict, as_of: float) -> dict:
    """Calcule les signaux pour un coin à l'instant `as_of`.

    events : {'created_ts', 'trades': [...], 'snapshots': [...], 'sol_price_usd',
              'creator_prior_coins', 'name_duplicates', 'has_social', 'crossings_last_hour'}
    Toute donnée absente vaut None (vide), jamais zéro.
    """
    trades = [t for t in events.get("trades", []) if t.get("ts") is not None and t["ts"] <= as_of]
    snaps = [s for s in events.get("snapshots", []) if s.get("ts") is not None and s["ts"] <= as_of]
    created = events.get("created_ts")
    sol_price = events.get("sol_price_usd")

    out = {name: None for name in SIGNAL_NAMES}

    if created is not None and created <= as_of:
        out["time_to_threshold_s"] = float(as_of - created)
    out["hour_utc"] = float(time.gmtime(as_of).tm_hour)
    _tm = time.gmtime(as_of)
    out["day_of_week_utc"] = float(_tm.tm_wday)
    out["is_us_session"] = 1.0 if 13 <= _tm.tm_hour < 21 else 0.0
    out["weekend_utc"] = 1.0 if _tm.tm_wday >= 5 else 0.0

    def velocity(window_s: float):
        recent = [
            s for s in snaps
            if as_of - window_s <= s["ts"] <= as_of and s.get("mcap_usd") is not None
        ]
        if len(recent) < 2:
            return None
        dt = recent[-1]["ts"] - recent[0]["ts"]
        if dt <= 0:
            return None
        return (recent[-1]["mcap_usd"] - recent[0]["mcap_usd"]) / dt

    out["mcap_velocity_30s_usd"] = velocity(30.0)
    out["mcap_velocity_120s_usd"] = velocity(120.0)

    buys = [t for t in trades if t.get("side") == "buy"]
    sells = [t for t in trades if t.get("side") == "sell"]
    if buys:
        traders = {t.get("trader") for t in buys if t.get("trader")}
        out["unique_buyers"] = float(len(traders))
        out["repeat_buyers"] = float(
            sum(1 for tr in traders if sum(1 for t in buys if t.get("trader") == tr) > 1)
        )
        amounts = []
        for t in buys:
            usd = t.get("usd_amount")
            if usd is None and t.get("sol_amount") is not None and sol_price:
                usd = t["sol_amount"] * sol_price
            if usd is not None:
                amounts.append(usd)
        if amounts:
            out["avg_buy_size_usd"] = sum(amounts) / len(amounts)
    buy_vol = sum(t.get("sol_amount") or 0.0 for t in buys)
    sell_vol = sum(t.get("sol_amount") or 0.0 for t in sells)
    if sell_vol > 0:
        out["buy_sell_balance"] = buy_vol / sell_vol
    creator_sell_sol = sum(t.get("sol_amount") or 0.0 for t in sells if t.get("is_creator"))
    if creator_sell_sol > 0 and sol_price:
        out["creator_sell_usd"] = creator_sell_sol * sol_price
    bundles = [t for t in trades if t.get("is_bundle")]
    if bundles:
        out["bundles_count"] = float(len(bundles))

    if snaps:
        last = max(snaps, key=lambda s: s["ts"])
        out["holders"] = float(last["holders"]) if last.get("holders") is not None else None
        out["top10_weight"] = last.get("top10_weight")
        out["curve_progress"] = last.get("curve_progress")

    hs = events.get("holder_stats")  # calculé depuis les trades à t_decision (prioritaire)
    if hs:
        if hs.get("holders") is not None:
            out["holders"] = float(hs["holders"])
        if hs.get("top10_weight") is not None:
            out["top10_weight"] = hs["top10_weight"]
        if hs.get("top_wallet_weight") is not None:
            out["top_wallet_weight"] = hs["top_wallet_weight"]

    if events.get("top_wallet_weight") is not None:
        out["top_wallet_weight"] = float(events["top_wallet_weight"])
    if events.get("creator_prior_coins") is not None:
        out["creator_prior_coins"] = float(events["creator_prior_coins"])
    if events.get("name_duplicates") is not None:
        out["name_duplicates"] = float(events["name_duplicates"])
    if events.get("has_social") is not None:
        out["has_social"] = 1.0 if events["has_social"] else 0.0
    if events.get("crossings_last_hour") is not None:
        out["market_heat_crossings_1h"] = float(events["crossings_last_hour"])
    return out
