"""Trick detector and trust score: how honest is the store's selling pressure?

Every flag carries its evidence so a human (or an agent) can verify it."""
from __future__ import annotations

from collections import Counter

SEVERITY = {"high": 15, "medium": 8, "low": 4}
CHINA_SOURCES = {"aliexpress_dropship", "china_wholesale_1688", "cj_dropshipping", "temu", "zendrop"}


def _flag(out: list, code: str, severity: str, evidence, meaning: str):
    out.append({"flag": code, "severity": severity, "evidence": evidence, "meaning": meaning})


def trust_score(ps: list[dict], pages: dict[str, dict], apps: list[dict], kpis: dict, vstates: dict[str, dict],
                events: list[dict] | None = None) -> dict:
    flags: list[dict] = []
    positives: list[str] = []
    cats = Counter(a.get("category") for a in apps)
    names = lambda cat: sorted(a["name"] for a in apps if a.get("category") == cat)  # noqa: E731
    if cats.get("social_proof_popup"):
        _flag(flags, "social_proof_popups", "medium", names("social_proof_popup"),
              "'Someone in X just bought' pop-ups are often simulated; treat as marketing, not sales data")
    if cats.get("imported_reviews"):
        _flag(flags, "imported_reviews_app", "high", names("imported_reviews"),
              "app that imports reviews from marketplaces such as AliExpress; reviews may not come from this store's buyers")
    checked = [pg for pg in pages.values() if pg]
    timers = [h for h, pg in pages.items() if pg and "urgency_countdown" in pg.get("tactics", {})]
    if cats.get("urgency_timer") or (len(checked) >= 2 and len(timers) / len(checked) >= 0.5):
        _flag(flags, "evergreen_countdown", "medium", {"apps": names("urgency_timer"), "pagesWithTimer": timers[:5]},
              "countdowns on most product pages usually reset for every visitor")
    left = Counter(pg["liveStock"]["unitsLeftMessage"] for pg in checked
                   if (pg.get("liveStock") or {}).get("unitsLeftMessage") is not None)
    rep = [(n, c) for n, c in left.items() if c >= 2]
    if rep:
        _flag(flags, "scripted_low_stock", "high", {"sameNumberOnPages": dict(rep)},
              "the same 'only N left' number appears on several products, a sign of a scripted scarcity widget")
    ratios, n_disc = [], 0
    for p in ps:
        for v in p.get("variants") or []:
            if v.get("compareAt") and v.get("price") and v["compareAt"] > v["price"]:
                n_disc += 1
                ratios.append(v["compareAt"] / v["price"])
    high = [r for r in ratios if r >= 1.9]
    if n_disc >= 5 and len(high) / n_disc >= 0.3:
        _flag(flags, "inflated_reference_prices", "medium",
              {"discountedVariants": n_disc, "shareAtLeast2xCompareAt": round(len(high) / n_disc, 2)},
              "many 'was' prices are about double the selling price, typical of anchor pricing rather than real markdowns")
    inflated = [h for h, vs in vstates.items() if any((v or {}).get("inflatedReference") for v in vs.values())]
    if inflated:
        _flag(flags, "raised_before_discount", "high", inflated[:10],
              "compare-at price set above the price charged before the sale started (observed across runs)")
    disc_share = ((kpis or {}).get("promotions") or {}).get("discountedShare")
    if disc_share is not None and disc_share >= 0.6:
        _flag(flags, "always_on_sale", "medium", {"discountedShare": disc_share},
              "most of the catalogue is permanently discounted, so the 'sale' is the real price")
    rated = [pg["rating"] for pg in checked if (pg.get("rating") or {}).get("reviews", 0) >= 30]
    if len(rated) >= 3 and sum(1 for r in rated if r["rating"] >= 4.9) / len(rated) >= 0.6:
        _flag(flags, "unusually_perfect_ratings", "low", [r["rating"] for r in rated][:10],
              "most well-reviewed products sit at 4.9-5.0 stars, rarer for organic review profiles")
    texts = [t for pg in checked for t in pg.get("reviewTexts") or [] if t.get("rating")]
    if len(texts) >= 20 and not any(t["rating"] <= 3 for t in texts):
        _flag(flags, "no_critical_reviews_visible", "low", {"reviewsRead": len(texts)},
              "no review of 3 stars or less among the reviews shown; moderation is possible")
    for p in ps:
        pg = pages.get(p["handle"]) or {}
        src = p.get("_src") or {}
        origin = (pg.get("statedOrigin") or {}).get("country")
        if origin and src.get("likelySource") in CHINA_SOURCES and src.get("confidence") in ("high", "medium") \
                and origin.lower() not in ("china", "prc"):
            _flag(flags, "origin_claim_conflict", "high",
                  {"handle": p["handle"], "claims": pg["statedOrigin"]["evidence"], "signals": src.get("signals", [])[:3]},
                  "page claims a non-Chinese origin while sourcing signals point to a Chinese marketplace supplier")
            break
    long_ship = [h for h, pg in pages.items() if pg and (pg.get("deliveryPromise") or {}).get("maxDays", 0) >= 12]
    if long_ship:
        _flag(flags, "long_delivery_promise", "low", long_ship[:5], "delivery of 12+ days, typical of overseas dropshipping")
    bursts = [e for e in events or [] if e.get("type") == "new_reviews" and (e.get("added") or 0) >= 50]
    if bursts:
        _flag(flags, "review_burst", "medium", [{"handle": e["handle"], "added": e["added"]} for e in bursts[:5]],
              "a large batch of reviews appeared between two runs")
    if any("guarantee" in (pg.get("tactics") or {}) for pg in checked):
        positives.append("money-back or risk-free guarantee shown")
    if any((pg.get("quality") or {}).get("returnsInfo") for pg in checked):
        positives.append("returns or exchange information on product pages")
    if any(t.get("rating") and t["rating"] <= 3 for t in texts):
        positives.append("critical reviews are visible (not filtered out)")
    score = max(0, 100 - sum(SEVERITY[f["severity"]] for f in flags))
    grade = "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 55 else "D" if score >= 40 else "F"
    return {"score": score, "grade": grade, "flags": flags, "positives": positives,
            "pagesChecked": len(checked), "method": "rule-based signals from public storefront data; each flag lists evidence"}
