"""Time-based intelligence from public catalogue data: leak radar, stealable demand, sales velocity,
launch / sale forecasts and the time machine (store history rebuilt from public timestamps)."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from statistics import mean, median, pstdev

from .metrics import days, parse_dt

LEAK_TAG = re.compile(r"(coming[\s_-]?soon|pre[\s_-]?order|pre[\s_-]?launch|upcoming|launch|hidden|draft|test|wholesale|"
                      r"\bb2b\b|\bvip\b|private|secret|staff|internal|sample|members?[\s_-]?only|early[\s_-]?access)", re.I)
LEAK_NAME = re.compile(r"\b(test|copy|draft|sample|do[\s-]not|placeholder|dummy)\b", re.I)
SIZE_OPT = re.compile(r"^(size|sizes|shoe size|ring size|taille|größe|talla)$", re.I)
COLOR_OPT = re.compile(r"^(colou?r|colors?|shade|finish|farbe|couleur)$", re.I)


# ------------------------------------------------------------------ leak radar
def leak_radar(ps: list[dict], members: dict[str, list[str]], named_collections: int, scanned: int,
               home_order: list[str], now: datetime) -> dict:
    """Products that exist publicly but are not merchandised yet: upcoming launches, tests, hidden offers."""
    in_col = {h for hs in members.values() for h in hs}
    full_scan = scanned > 0 and scanned >= named_collections
    home = set(home_order or [])
    items = []
    for p in ps:
        if re.search(r"gift\s*card", f"{p.get('productType')} {p.get('title')}", re.I):
            continue
        reasons, strong = [], 0
        tags = [t for t in p.get("tags") or [] if LEAK_TAG.search(t)]
        if tags:
            reasons.append({"signal": "telling_tags", "evidence": tags[:5]})
            strong += 1
        nm = LEAK_NAME.search(f"{p.get('handle')} {p.get('title')}")
        if nm:
            reasons.append({"signal": "draft_or_test_name", "evidence": nm.group(0)})
        m = p.get("_m") or {}
        age = m.get("ageDaysSinceCreated")
        if age is not None and age <= 30 and m.get("variantsTotal") and not m.get("variantsAvailable"):
            reasons.append({"signal": "new_and_not_yet_stocked", "evidence": f"created {age} days ago, 0 variants available"})
            strong += 1
        price = m.get("priceMin")
        if price is not None and (price <= 0 or price >= 10000):
            reasons.append({"signal": "placeholder_price", "evidence": price})
        if full_scan and p["handle"] not in in_col and p["handle"] not in home:
            reasons.append({"signal": "not_in_any_collection", "evidence": f"absent from all {scanned} collections and the homepage"})
            strong += 1
        pub, cr = parse_dt(p.get("publishedAt")), parse_dt(p.get("createdAt"))
        if pub and cr and (pub - cr).days >= 30 and days(pub, now) is not None and days(pub, now) <= 7:
            reasons.append({"signal": "launched_after_long_preparation", "evidence": f"created {cr.date()}, published {pub.date()}"})
        if not reasons:
            continue
        conf = "high" if strong >= 2 else "medium" if strong == 1 else "low"
        items.append({"handle": p["handle"], "title": p.get("title"), "url": p.get("url"), "createdAt": p.get("createdAt"),
                      "priceMin": price, "image": p.get("image"), "confidence": conf, "reasons": reasons})
    order = {"high": 0, "medium": 1, "low": 2}
    items.sort(key=lambda x: (order[x["confidence"]], -(parse_dt(x["createdAt"]) or now).timestamp()))
    return {"items": items[:30], "found": len(items),
            "coverage": {"collectionsScanned": scanned, "namedCollections": named_collections, "fullCollectionScan": full_scan},
            "explanation": "public products that look unreleased, hidden from navigation, or reserved (pre-launch, wholesale, tests)"}


# ------------------------------------------------------------ stealable demand
def _opt_values(p: dict, v: dict) -> dict:
    out = {}
    for name, val in zip(p.get("options") or [], v.get("options") or []):
        if SIZE_OPT.match(name or ""):
            out["size"] = val
        elif COLOR_OPT.match(name or ""):
            out["color"] = val
    return out


def stealable_demand(ps: list[dict], ranks: dict[str, dict], vstates: dict[str, dict], now: datetime,
                     top: int = 50) -> list[dict]:
    """Best sellers with sizes/colours out of stock: shoppers want them now and cannot buy them here."""
    rows = []
    for p in ps:
        r = ranks.get(p["handle"])
        if not r:
            continue
        best = min(r.values())
        if best > top:
            continue
        out = [v for v in p.get("variants") or [] if v.get("available") is False]
        if not out:
            continue
        vs = vstates.get(p["handle"]) or {}
        since = [parse_dt((vs.get(str(v["id"])) or {}).get("soldOutAt")) for v in out]
        longest = max((days(s, now) or 0 for s in since if s), default=None)
        opts = defaultdict(set)
        for v in out:
            for k, val in _opt_values(p, v).items():
                opts[k].add(val)
        share = len(out) / max(1, len(p.get("variants") or []))
        score = round((1 - (best - 1) / top) * 60 + min(30, longest or 0) + 10 * share, 1)
        rows.append({"handle": p["handle"], "title": p.get("title"), "url": p.get("url"), "salesRank": best,
                     "variantsOut": len(out), "variantsTotal": len(p.get("variants") or []),
                     "missingSizes": sorted(opts.get("size", []))[:20] or None,
                     "missingColors": sorted(opts.get("color", []))[:20] or None,
                     "outForDays": longest, "score": score,
                     "play": "stock these exact sizes/colours and target shoppers searching for this product"})
    return sorted(rows, key=lambda r: -r["score"])[:15]


# -------------------------------------------------------------- sales velocity
def sales_velocity(inventory_history: list[list], now: datetime) -> dict | None:
    """Units sold per day from live stock counts seen on product pages across runs (restocks ignored)."""
    pts = [(parse_dt(t), q) for t, q in inventory_history or [] if q is not None]
    pts = [(t, q) for t, q in pts if t]
    if len(pts) < 2:
        return None
    sold, span = 0, 0.0
    for (t0, q0), (t1, q1) in zip(pts, pts[1:]):
        d = (t1 - t0).total_seconds() / 86400
        if d <= 0:
            continue
        if q1 <= q0:
            sold += q0 - q1
            span += d
    if span < 0.25:
        return None
    rate = sold / span
    last = pts[-1][1]
    return {"unitsSoldPerDay": round(rate, 2), "observedDays": round(span, 1), "unitsInStockNow": last,
            "daysToStockout": round(last / rate, 1) if rate > 0 and last > 0 else None,
            "basis": "change in live inventory shown on the product page between runs"}


# ------------------------------------------------------------------ forecasts
def next_launch(ps: list[dict], now: datetime) -> dict:
    created = [parse_dt(p.get("createdAt")) for p in ps]
    created = [c for c in created if c and (now - c).days <= 365]
    drop_days = sorted({c.date() for c in created})
    if len(drop_days) < 3:
        return {"prediction": None, "reason": "fewer than 3 launch days in the last year"}
    gaps = [(b - a).days for a, b in zip(drop_days, drop_days[1:])]
    med = max(1, round(median(gaps)))
    cv = (pstdev(gaps) / mean(gaps)) if mean(gaps) else 9
    nxt = drop_days[-1] + timedelta(days=med)
    while nxt < now.date():
        nxt += timedelta(days=med)
    per_day = Counter(c.date() for c in created)
    wd = Counter(c.strftime("%A") for c in created).most_common(1)[0][0]
    hr = Counter(c.hour for c in created).most_common(1)[0][0]
    rhythm = "daily" if med <= 1 else "several per week" if med <= 4 else "weekly" if med <= 9 else \
        "every two weeks" if med <= 18 else "monthly" if med <= 40 else "irregular / seasonal"
    return {"prediction": nxt.isoformat(), "confidence": "high" if cv < 0.5 else "medium" if cv < 1 else "low",
            "rhythm": rhythm, "medianDaysBetweenLaunches": med, "lastLaunch": drop_days[-1].isoformat(),
            "typicalWeekday": wd, "typicalHourStoreTime": hr,
            "productsPerLaunchMedian": median(per_day.values()), "launchDaysObserved": len(drop_days)}


def _nth_weekday(y: int, m: int, wd: int, n: int) -> date:
    d = date(y, m, 1)
    d += timedelta(days=(wd - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def retail_calendar(year: int) -> list[tuple[date, str]]:
    thanks = _nth_weekday(year, 11, 3, 4)
    return sorted([(date(year, 1, 1), "New Year sales"), (date(year, 2, 14), "Valentine's Day"),
                   (_nth_weekday(year, 5, 6, 2), "Mother's Day (US)"), (_nth_weekday(year, 6, 6, 3), "Father's Day (US)"),
                   (date(year, 7, 1), "Summer sale season"), (date(year, 8, 15), "Back to school"),
                   (date(year, 11, 11), "Singles' Day"), (thanks + timedelta(days=1), "Black Friday"),
                   (thanks + timedelta(days=4), "Cyber Monday"), (date(year, 12, 26), "Boxing Day")])


def next_sale(discount_share_history: list[list], now: datetime, current_share: float | None) -> dict:
    hist = [(parse_dt(t), s) for t, s in discount_share_history or []]
    hist = [(t, s) for t, s in hist if t and s is not None]
    starts = []
    if len(hist) >= 3:
        base = median(s for _, s in hist)
        on = False
        for t, s in hist:
            if s >= base + 0.2 and not on:
                starts.append(t)
                on = True
            elif s < base + 0.1:
                on = False
    upcoming = [(d, n) for y in (now.year, now.year + 1) for d, n in retail_calendar(y) if d >= now.date()][:3]
    out = {"onSaleNow": bool(current_share is not None and current_share >= 0.4), "discountedShareNow": current_share,
           "nextRetailEvents": [{"date": d.isoformat(), "event": n, "inDays": (d - now.date()).days} for d, n in upcoming]}
    if len(starts) >= 2:
        gap = median([(b - a).days for a, b in zip(starts, starts[1:])])
        nxt = starts[-1] + timedelta(days=gap)
        out.update({"prediction": nxt.date().isoformat(), "basis": "observed store-wide sales", "salesObserved": len(starts),
                    "medianDaysBetweenSales": gap})
    else:
        out.update({"prediction": upcoming[0][0].isoformat() if upcoming else None,
                    "basis": "retail calendar (needs 2+ observed store-wide sales for a store-specific forecast)"})
    return out


# --------------------------------------------------------------- time machine
def time_machine(ps: list[dict], now: datetime) -> dict:
    """Store history rebuilt from public timestamps on the first run (no waiting for a second run)."""
    created = [(p, parse_dt(p.get("createdAt"))) for p in ps]
    created = [(p, c) for p, c in created if c]
    by_month = Counter(c.strftime("%Y-%m") for _, c in created)
    months = sorted(by_month)[-24:]
    cum, total, growth = 0, 0, []
    for m in sorted(by_month):
        cum += by_month[m]
        if m in months:
            growth.append({"month": m, "launched": by_month[m], "catalogSize": cum})
        total = cum
    last90 = sum(1 for _, c in created if 0 <= (now - c).days <= 90)
    prev90 = sum(1 for _, c in created if 90 < (now - c).days <= 180)
    trend = None if not (last90 or prev90) else "accelerating" if last90 > prev90 * 1.25 else \
        "slowing" if last90 < prev90 * 0.75 else "steady"
    expansions, refreshes, prep = [], [], []
    for p, c in created:
        later = [parse_dt(v.get("createdAt")) for v in p.get("variants") or []]
        later = [x for x in later if x and (x - c).days >= 7]
        if later:
            expansions.append({"handle": p["handle"], "title": p.get("title"), "variantsAddedLater": len(later),
                               "lastAddedAt": max(later).date().isoformat()})
        imgs = [parse_dt(i.get("createdAt")) for i in p.get("images") or []]
        imgs = [x for x in imgs if x and (x - c).days >= 14]
        if imgs:
            refreshes.append({"handle": p["handle"], "title": p.get("title"), "imagesAddedLater": len(imgs),
                              "lastAddedAt": max(imgs).date().isoformat()})
        pub = parse_dt(p.get("publishedAt"))
        if pub and pub >= c:
            prep.append((pub - c).days)
    evergreen = sorted(((p, c) for p, c in created if (now - c).days >= 730 and (p.get("_m") or {}).get("variantsAvailable")),
                       key=lambda x: x[1])[:10]
    expansions.sort(key=lambda r: -r["variantsAddedLater"])
    refreshes.sort(key=lambda r: -r["imagesAddedLater"])
    return {"catalogGrowth": growth, "productsDatable": total, "launchesLast90Days": last90, "launchesPrevious90Days": prev90,
            "launchTrend": trend, "medianDaysCreatedToPublished": median(prep) if prep else None,
            "variantExpansions": expansions[:15], "imageRefreshes": refreshes[:15],
            "evergreenProducts": [{"handle": p["handle"], "title": p.get("title"), "since": c.date().isoformat()}
                                  for p, c in evergreen],
            "winnerSignals": sorted({r["handle"] for r in expansions[:15]} | {r["handle"] for r in refreshes[:15]}),
            "explanation": "merchants add sizes/colours and re-shoot photos for products that sell; "
                           "launch counts are rebuilt from product creation dates"}
