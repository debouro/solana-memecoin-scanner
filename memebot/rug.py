"""Détection de rugs à l'instant de décision (aucun lookahead : que des données <= t_décision).

Seuils lus via getattr(settings, ...) avec défauts, ajustables dans le .env :
- rug_creator_share_max (0.25)   : part du créateur dans les holders au seuil
- rug_top10_max (0.55)           : poids du top 10
- rug_fees_min_sol (2.0)         : fees payés au franchissement de 12k$ (solde compte - rent - real_sol_reserves)
- rug_dust_wallet_max (0.5)      : % de holders avec un solde wallet 0.005-0.1 SOL
- rug_fresh_holdings_max (0.9)   : % de holders "fresh" (créés < 1 h)
- mint_auth / freeze_auth actifs : autorité non révoquée ("" = révoquée = ok, None = inconnu) -> rug
                                   (pump.fun révoque les deux à la création)
- bundle                       : achats bundle > rug_bundle_max (0) -> rug.
                                   DÉSACTIVABLE (RUG_BUNDLE_MAX=-1) : calibré par eval-rugs
                                   07/12 (270 coins, 25 rugs) — bundle>0 avait AUC 0,29 (anti-prédictif)
- pnl < -90 % (rétrospectif)     : chute brutale
- seen_before_count (rug_seen_before_min, 2)     : nb de premiers acheteurs déjà vus sur un
                                                   coin connu-rug AVANT t_décision (point-in-time)
- creator_rug_history (rug_creator_rug_hist_min, 1) : nb de coins déjà lancés par ce créateur
                                                   et connus-rug AVANT t_décision
"""


def is_rug(*, creator_share=None, top10_weight=None, fees_paid_sol=None,
           dust_wallet_pct=None, fresh_holdings_pct=None, bundle_buys=0,
           pnl_pct=None, s=None, mint_auth=None, freeze_auth=None,
           seen_before_count=None, creator_rug_history=None,
           same_slot_as_dev=None, time_to_thr_s=None, launch_burst=None,
           launch_block_share=None, dev_sold_pct=None) -> tuple:
    """Retourne (rug: bool, raisons: [str]).
    same_slot_as_dev / time_to_thr_s : règles "bloc de lancement" validées IC95>1 en shadow
    (lift 3,36 IC 1,00-1,83 et lift 1,51 IC 1,03-1,67) — désactivées par défaut
    (RUG_SAME_SLOT_MIN=9999, RUG_TIME_TO_THR_MAX_S=-1), activées en mode hybrid."""
    g = lambda name, default: getattr(s, name, default) if s is not None else default
    reasons = []
    if creator_share is not None and creator_share >= g("rug_creator_share_max", 0.25):
        reasons.append(f"creator_share={creator_share:.2f}")
    if top10_weight is not None and top10_weight >= g("rug_top10_max", 0.55):
        reasons.append(f"top10={top10_weight:.2f}")
    if fees_paid_sol is not None and fees_paid_sol < g("rug_fees_min_sol", 2.0):
        reasons.append(f"fees={fees_paid_sol:.2f}SOL")
    if dust_wallet_pct is not None and dust_wallet_pct >= g("rug_dust_wallet_max", 0.5):
        reasons.append(f"dust_wallets={dust_wallet_pct:.2f}")
    if fresh_holdings_pct is not None and fresh_holdings_pct >= g("rug_fresh_holdings_max", 0.9):
        reasons.append(f"fresh={fresh_holdings_pct:.2f}")
    if mint_auth:  # pubkey non vide -> autorité mint encore active
        reasons.append("mint_auth_active")
    if freeze_auth:  # idem pour freeze
        reasons.append("freeze_auth_active")
    if seen_before_count is not None and seen_before_count >= g("rug_seen_before_min", 2):
        reasons.append(f"seen_before x{seen_before_count}")
    if creator_rug_history is not None and creator_rug_history >= g("rug_creator_rug_hist_min", 1):
        reasons.append(f"creator_rug_hist x{creator_rug_history}")
    bmax = g("rug_bundle_max", 0)
    if bmax >= 0 and bundle_buys and bundle_buys > bmax:  # bmax < 0 = règle désactivée
        reasons.append(f"bundle x{bundle_buys}")
    # Règles à seuil >= : -1 = OFF (PAS 9999 : avec les logs complets les compteurs dépassent
    # 9999 -> bug live 08/12 : launch_burst x11631 flaggé avec "off"=9999)
    smin = g("rug_same_slot_min", -1)
    if smin >= 0 and same_slot_as_dev is not None and same_slot_as_dev >= smin:
        reasons.append(f"same_slot_as_dev x{same_slot_as_dev}")
    if time_to_thr_s is not None and 0 <= time_to_thr_s <= g("rug_time_to_thr_max_s", -1.0):
        reasons.append(f"time_to_thr={time_to_thr_s:.0f}s")
    # launch_burst ABSOLU : invalide avec les logs complets (burst 67-12455 sur coins sains)
    lmin = g("rug_launch_burst_min", -1)
    if lmin >= 0 and launch_burst is not None and launch_burst >= lmin:
        reasons.append(f"launch_burst x{launch_burst}")
    shmin = g("rug_launch_block_share_min", -1.0)
    if shmin >= 0 and launch_block_share is not None and launch_block_share >= shmin:
        reasons.append(f"launch_block_share={launch_block_share:.2f}")
    if pnl_pct is not None and pnl_pct < -0.9:
        reasons.append("pnl<-90%")
    # dev a vendu >= X % de son achat initial (eval 09/12 : lift 1,20 IC95 1,05-1,28 -> activé)
    dsmin = g("rug_dev_sold_min", -1.0)
    if dsmin >= 0 and dev_sold_pct is not None and dev_sold_pct * 100.0 >= dsmin:
        reasons.append(f"dev_sold>={dev_sold_pct*100:.0f}%")
    return bool(reasons), reasons
