"""Strategy layer: what the store pushes vs what really sells, store health, opportunity scores,
the store strategy map / clone blueprint, and 'what to do now' for each type of reader."""
from __future__ import annotations

from datetime import datetime
from statistics import median


# ------------------------------------------------------------ paid vs organic
def pushed_vs_selling(home_order: list[str], best_rank: dict[str, int], titles: dict[str, str],
                      ads_by_product: dict[str, dict]) -> dict | None:
    """Merchandised/advertised products vs Shopify's sales order: where the store spends attention vs where buyers go."""
    if not best_rank:
        return None
    featured = [h for h in (home_order or [])[:24] if h in titles]
    pushed = set(featured) | {h for h, a in (ads_by_product or {}).items() if a.get("activeAds")}
    pushed_not_selling = [{"handle": h, "title": titles.get(h), "salesRank": best_rank.get(h),
                           "pushedBy": ["homepage"] * (h in featured) + ["ads"] * bool((ads_by_product or {}).get(h))}
                          for h in pushed if best_rank.get(h) is None or best_rank[h] > 40]
    selling_unpushed = [{"handle": h, "title": titles.get(h), "salesRank": r} for h, r in sorted(best_rank.items(), key=lambda x: x[1])
                        if r <= 15 and h not in pushed]
    aligned = [h for h in pushed if best_rank.get(h) and best_rank[h] <= 15]
    return {"pushedButNotSelling": pushed_not_selling[:12], "sellingWithoutPush": selling_unpushed[:12],
            "pushedAndSelling": aligned[:12],
            "read": "pushed-but-not-selling = paid/placed demand the store is trying to create; "
                    "selling-without-push = organic winners (strong product-market fit)"}


# ------------------------------------------------------------------- health
def store_health(kpis: dict, tm: dict, snapshots: list[dict], trust: dict | None, now: datetime) -> dict:
    """0-100 health with trajectory: launches, stock, discount dependence, app churn and catalogue size over time."""
    sig, score = [], 60
    l30 = (kpis.get("launches") or {}).get("createdLast30Days") or 0
    so = (kpis.get("inventory") or {}).get("soldOutShare")
    disc = (kpis.get("promotions") or {}).get("discountedShare")
    trend = tm.get("launchTrend")

    def add(d, why):
        nonlocal score
        score += d
        sig.append({"impact": d, "signal": why})
    add(12 if l30 >= 4 else 6 if l30 >= 1 else -12, f"{l30} products launched in the last 30 days")
    if trend:
        add({"accelerating": 8, "steady": 3, "slowing": -8}[trend], f"launch pace is {trend} (90-day comparison)")
    if so is not None:
        add(-15 if so >= 0.5 else -6 if so >= 0.3 else 5, f"{round(so * 100)}% of products sold out")
    if disc is not None:
        add(-8 if disc >= 0.6 else 0 if disc >= 0.3 else 4, f"{round(disc * 100)}% of products discounted")
    if trust:
        add(-6 if trust.get("score", 100) < 55 else 3, f"trust score {trust.get('score')}")
    traj = None
    if len(snapshots) >= 2:
        a, b = snapshots[0], snapshots[-1]
        dp = (b.get("products") or 0) - (a.get("products") or 0)
        dapps = (b.get("apps") or 0) - (a.get("apps") or 0)
        dso = (b.get("soldOutShare") or 0) - (a.get("soldOutShare") or 0)
        if dp < 0 and dso > 0.1:
            add(-10, "catalogue shrinking while sell-outs rise")
        elif dp > 0:
            add(4, f"catalogue grew by {dp} products since tracking began")
        if dapps <= -3:
            add(-6, f"{-dapps} apps removed since tracking began (cost cutting?)")
        hs = [s.get("healthScore") for s in snapshots if s.get("healthScore") is not None]
        if len(hs) >= 2:
            traj = "improving" if hs[-1] - hs[0] >= 5 else "declining" if hs[0] - hs[-1] >= 5 else "stable"
    score = max(0, min(100, score))
    verdict = "thriving" if score >= 75 else "healthy" if score >= 60 else "stalling" if score >= 40 else "declining"
    return {"score": score, "verdict": verdict, "trajectory": traj, "signals": sig,
            "note": "trajectory appears after several monitored runs"}


# -------------------------------------------------------------- opportunities
def opportunity(p: dict, stores_selling: int, stealable: bool, trust_ok: bool) -> dict:
    mom = (p.get("_momentum") or {}).get("score", 0)
    econ = p.get("_econ") or {}
    margin = econ.get("contributionMarginPct") or 0
    comp = 100 if stores_selling <= 1 else 70 if stores_selling == 2 else 40 if stores_selling <= 4 else 10
    s = 0.40 * mom + 0.25 * max(0, min(100, margin * 1.6)) + 0.20 * comp + (10 if stealable else 0) + (5 if trust_ok else 0)
    return {"score": round(min(100, s)), "drivers": {"momentum": mom, "contributionMarginPct": margin,
                                                     "storesSellingIt": stores_selling, "stealableDemand": stealable}}


# --------------------------------------------------------- strategy & blueprint
def blueprint(summary: dict, hero: list[dict]) -> dict:
    """Everything needed to understand (or rebuild) how this store makes money."""
    tech = summary.get("technology") or {}
    k = summary.get("kpis") or {}
    pr = k.get("pricing") or {}
    mk = summary.get("marketing") or {}
    apps = tech.get("apps") or []
    by_cat: dict[str, list] = {}
    for a in apps:
        by_cat.setdefault(a.get("category") or "other", []).append(a["name"])
    offer = []
    if summary.get("freeShippingThreshold"):
        offer.append(f"free shipping over {summary['freeShippingThreshold'].get('amount')}")
    if tech.get("bnpl"):
        offer.append("buy now, pay later: " + ", ".join(tech["bnpl"]))
    tac = summary.get("productPageTactics") or {}
    for t, label in (("bundle_or_quantity_break", "bundles / quantity breaks"), ("subscription_offer", "subscribe & save"),
                     ("guarantee", "risk-free guarantee"), ("free_gift", "free gift with purchase")):
        if t in tac:
            offer.append(label)
    if (mk.get("offers") or {}).get("welcomeOffer"):
        offer.append("email capture: " + mk["offers"]["welcomeOffer"])
    fl = summary.get("forecast", {}).get("nextLaunch") or {}
    steps = ["install the same theme family and the apps in each core category below",
             f"launch {len(hero[:5])} hero products first (listed below) with the same offer stack",
             "price on the same endings and anchors (see priceArchitecture)",
             f"keep a {fl.get('rhythm', 'regular')} launch rhythm" if fl.get("rhythm") else "set a regular launch rhythm",
             "advertise on the same channels: " + ", ".join(tech.get("adPixels") or ["(no pixels detected)"])]
    return {"theme": tech.get("theme"), "appsByCategory": by_cat, "adChannels": tech.get("adPixels"),
            "priceArchitecture": {"quantiles": pr.get("priceQuantiles"), "priceEndings": pr.get("priceEndings"),
                                  "commonPricePoints": pr.get("commonPricePoints"), "bandsByProductType": pr.get("bandsByProductType")},
            "offerStack": offer, "launchRhythm": fl.get("rhythm"), "heroProducts": hero[:10],
            "catalogStructure": {"collections": len(summary.get("rankedCollections") or []),
                                 "productTypes": (k.get("catalog") or {}).get("productTypes")},
            "contentMarketing": mk.get("contentMarketing"), "rebuildPlan": steps}


# ----------------------------------------------------------- what to do now
def actions(s: dict) -> dict:
    """Plain-language next steps per reader type; every item references data in the summary."""
    out = {"productHunter": [], "brandOwner": [], "agencyOrInvestor": [], "aiAgent": {}}
    opp = s.get("opportunities") or []
    for o in opp[:3]:
        out["productHunter"].append(f"Research '{o['title']}' (opportunity {o['score']}/100): "
                                    f"{o['drivers']['storesSellingIt']} store(s) sell it, momentum {o['drivers']['momentum']}.")
    for d in (s.get("stealableDemand") or [])[:2]:
        miss = d.get("missingSizes") or d.get("missingColors") or []
        out["productHunter"].append(f"'{d['title']}' (rank {d['salesRank']}) is out of {', '.join(map(str, miss[:5])) or 'some variants'}: "
                                    "capture that demand.")
    for lk in (s.get("leakRadar") or {}).get("items", [])[:2]:
        out["brandOwner"].append(f"Upcoming/hidden product spotted: '{lk['title']}' ({lk['confidence']} confidence).")
    ch = s.get("changesSinceLastRun") or {}
    if ch.get("price_decrease"):
        out["brandOwner"].append(f"{ch['price_decrease']} price cuts since the last run: review overlapping products.")
    fs = (s.get("forecast") or {}).get("nextLaunch") or {}
    if fs.get("prediction"):
        out["brandOwner"].append(f"Next launch expected around {fs['prediction']} ({fs.get('confidence')} confidence): "
                                 "schedule your own drop or ads before it.")
    for g in ((s.get("myStoreGaps") or {}).get("gapsByImpact") or [])[:2]:
        out["brandOwner"].append(f"Fix your product pages: {g['fix']} ({round(g['competitorsDoingIt'] * 100)}% of competitor pages do this).")
    h, t = s.get("health") or {}, s.get("trust") or {}
    if h:
        out["agencyOrInvestor"].append(f"Store health {h.get('score')}/100 ({h.get('verdict')}).")
    if t:
        out["agencyOrInvestor"].append(f"Trust {t.get('score')}/100 (grade {t.get('grade')}); "
                                       f"{len(t.get('flags') or [])} questionable selling tactics flagged.")
    km = (s.get("kpis") or {}).get("launches") or {}
    if km:
        out["agencyOrInvestor"].append(f"{km.get('createdLast30Days')} launches in 30 days; "
                                       f"catalogue of {(s.get('kpis') or {}).get('catalog', {}).get('productsFetched')} products.")
    out["aiAgent"] = {"topOpportunity": opp[0] if opp else None,
                      "bestSeller": ((s.get("bestSellers") or {}).get("top") or [None])[0],
                      "trustScore": t.get("score"), "healthScore": h.get("score"),
                      "nextLaunch": fs.get("prediction"), "leaks": (s.get("leakRadar") or {}).get("found")}
    return out


def snapshot(summary: dict, now_s: str) -> dict:
    k = summary.get("kpis") or {}
    return {"at": now_s, "products": (k.get("catalog") or {}).get("productsFetched"),
            "launches30": (k.get("launches") or {}).get("createdLast30Days"),
            "soldOutShare": (k.get("inventory") or {}).get("soldOutShare"),
            "discountShare": (k.get("promotions") or {}).get("discountedShare"),
            "apps": len((summary.get("technology") or {}).get("apps") or []),
            "healthScore": (summary.get("health") or {}).get("score"), "trustScore": (summary.get("trust") or {}).get("score")}


def median_or_none(xs):
    xs = [x for x in xs if x is not None]
    return median(xs) if xs else None

