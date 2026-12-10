"""Cross-store market intelligence: same product across stores, who started the trend, price wars,
competitive comparison and catalogue gaps against the customer's own store."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from statistics import median

from ..core.text import image_stem, jaccard, tokens
from .metrics import days, parse_dt


def _price_band(p: float | None) -> str | None:
    if p is None:
        return None
    for hi, name in ((15, "<15"), (30, "15-30"), (60, "30-60"), (100, "60-100"), (200, "100-200")):
        if p < hi:
            return name
    return "200+"


def _who(st: dict, p: dict) -> str:
    """Competitor identity: the store, or the seller inside a marketplace market."""
    return f"{st['base']}#{p['sellerKey']}" if p.get("sellerKey") else st["base"]


def match_products(stores: list[dict], min_title_overlap: float = 0.5, seeds: set | None = None) -> list[dict]:
    """Group the same product sold by different stores (same supplier photo, same SKU+title, or near-identical title)."""
    idx = defaultdict(list)
    for st in stores:
        for p in st["products"]:
            for n in (p.get("imageNames") or [])[:3]:
                k = image_stem(n)
                if k:
                    idx[("img", k)].append((st, p))
            v0 = (p.get("variants") or [{}])[0]
            if v0.get("sku") and len(v0["sku"]) >= 6:
                idx[("sku", v0["sku"].upper())].append((st, p))
    groups, seen = [], set()

    def add(basis, key, members):
        uniq = {}
        for st, p in members:   # on marketplaces each seller is a competitor even inside one market
            uniq.setdefault(_who(st, p), (st, p))
        if len(uniq) < 2:
            return
        mem = list(uniq.values())
        sig = tuple(sorted(f"{st['base']}|{p['handle']}" for st, p in mem))
        if sig in seen:
            return
        seen.add(sig)
        groups.append((basis, key, mem))

    for (basis, key), rows in idx.items():
        if basis == "sku":
            t0 = tokens(rows[0][1]["title"])
            rows = [r for r in rows if len(t0 & tokens(r[1]["title"])) >= 2]
        add("same_product_image" if basis == "img" else "same_sku_and_title", key, rows)
    # title similarity across stores (catches re-photographed copies)
    cand = [(st, p, tokens(p.get("title"))) for st in stores for p in st["products"]]
    by_tok = defaultdict(list)
    for i, (_, _, tk) in enumerate(cand):
        for w in tk:
            by_tok[w].append(i)
    for i, (st, p, tk) in enumerate(cand):
        if len(tk) < 3 or (seeds is not None and (st["base"], p["handle"]) not in seeds):
            continue
        near = Counter(j for w in tk if len(by_tok[w]) <= 400 for j in by_tok[w] if j != i)
        mem = [(st, p)]
        for j, _ in near.most_common(40):
            st2, p2, tk2 = cand[j]
            if _who(st2, p2) != _who(st, p) and jaccard(tk, tk2) >= min_title_overlap:
                mem.append((st2, p2))
        if len(mem) > 1:
            add("similar_title", " ".join(sorted(tk))[:60], mem)
    return [_group_record(b, k, m) for b, k, m in groups]


def _group_record(basis: str, key: str, members: list) -> dict:
    rows = []
    for st, p in members:
        m = p.get("_m") or {}
        rows.append({"store": st["base"], "storeName": (st.get("meta") or {}).get("name"), "seller": p.get("sellerKey"),
                     "handle": p["handle"],
                     "title": p.get("title"), "url": p.get("url"), "priceMin": m.get("priceMin"), "onSale": m.get("onSale"),
                     "createdAt": p.get("createdAt"), "currency": (st.get("meta") or {}).get("currency"),
                     "salesRank": (st.get("_bestRank") or {}).get(p["handle"])})
    same_cur = len({r["currency"] for r in rows}) == 1
    priced = [r for r in rows if r["priceMin"]]
    cheapest = min(priced, key=lambda r: r["priceMin"]) if priced and same_cur else None
    spread = round((max(r["priceMin"] for r in priced) / cheapest["priceMin"] - 1) * 100, 1) if cheapest else None
    return {"recordType": "cross_store_match", "matchBasis": basis, "matchKey": key[:60], "stores": len(rows),
            "products": rows, "cheapestStore": cheapest["store"] if cheapest else None, "priceSpreadPct": spread,
            "note": None if same_cur else "different currencies: prices not compared"}


def trend_origin(group: dict, now: datetime) -> dict | None:
    """Who launched the product first and who copied it, with lag and price at entry."""
    rows = [r for r in group["products"] if parse_dt(r.get("createdAt"))]
    if len(rows) < 2:
        return None
    rows.sort(key=lambda r: parse_dt(r["createdAt"]))
    first = parse_dt(rows[0]["createdAt"])
    chain = [{"store": r["store"], "seller": r.get("seller"), "handle": r["handle"], "listedAt": r["createdAt"][:10],
              "daysAfterOrigin": days(first, parse_dt(r["createdAt"])), "priceMin": r["priceMin"]} for r in rows]
    age = days(first, now)
    stage = "emerging" if age is not None and age <= 60 and len(rows) <= 3 else "spreading" if len(rows) <= 5 else "saturated"
    return {"originStore": rows[0]["store"], "originSeller": rows[0].get("seller"), "originDate": rows[0]["createdAt"][:10],
            "trendAgeDays": age,
            "storesSelling": len(rows), "stage": stage, "copyChain": chain,
            "read": {"emerging": "early: few sellers, room to enter", "spreading": "competition is growing; differentiate",
                     "saturated": "crowded: compete on brand, bundle or price"}[stage]}


def price_war(group: dict, histories: dict[str, list], econ_cost_pct: float) -> dict | None:
    """Detects repeated undercutting on the same product across stores (needs price history from earlier runs)."""
    cuts, last_prices = [], {}
    for r in group["products"]:
        who = r.get("seller") or r["store"]
        ph = histories.get(f"{r['store']}|{r['handle']}") or []
        for (_t0, a), (t1, b) in zip(ph, ph[1:]):
            if a and b and b < a:
                cuts.append({"store": who, "at": t1[:10], "from": a, "to": b})
        if r["priceMin"]:
            last_prices[who] = r["priceMin"]
    stores_cutting = {c["store"] for c in cuts}
    if len(stores_cutting) < 2 or len(cuts) < 3:
        return None
    floor = min(last_prices.values()) if last_prices else None
    return {"active": True, "rounds": len(cuts), "storesCutting": sorted(stores_cutting), "cuts": sorted(cuts, key=lambda c: c["at"])[-10:],
            "currentFloorPrice": floor, "estimatedUnitCostAtFloor": round(floor * econ_cost_pct / 100, 2) if floor else None,
            "read": "repeated cuts by several stores: margins are being competed away; avoid entering on price"}


def comparison(summaries: list[dict]) -> dict:
    rows = []
    for s in summaries:
        k = s.get("kpis") or {}
        rows.append({"store": s.get("store"), "name": s.get("storeName"), "role": s.get("role"),
                     "products": (k.get("catalog") or {}).get("productsFetched"),
                     "launchesLast30Days": (k.get("launches") or {}).get("createdLast30Days"),
                     "medianPrice": ((k.get("pricing") or {}).get("priceQuantiles") or {}).get("p50"),
                     "currency": (k.get("pricing") or {}).get("currency"),
                     "discountedShare": (k.get("promotions") or {}).get("discountedShare"),
                     "soldOutShare": (k.get("inventory") or {}).get("soldOutShare"),
                     "trustScore": (s.get("trust") or {}).get("score"), "healthScore": (s.get("health") or {}).get("score"),
                     "seoScore": (s.get("marketing") or {}).get("seoScore"),
                     "apps": len((s.get("technology") or {}).get("apps") or []),
                     "adPixels": (s.get("technology") or {}).get("adPixels"),
                     "dropshipping": (k.get("dropshippingSignals") or {}).get("level")})
    return {"recordType": "competitive_comparison", "stores": rows}


def catalog_gaps(mine: dict, competitors: list[dict], matches: list[dict]) -> dict:
    """What competitors sell that the customer's store does not, and where the customer is over/under-priced."""
    def types(st):
        return Counter((p.get("productType") or "untyped").strip().lower() for p in st["products"])

    def bands(st):
        return Counter(_price_band((p.get("_m") or {}).get("priceMin")) for p in st["products"])
    mt, mb = types(mine), bands(mine)
    ct, cb = Counter(), Counter()
    for c in competitors:
        for k in types(c):
            ct[k] += 1
        for k in bands(c):
            cb[k] += 1
    n = max(1, len(competitors))
    missing_types = [{"productType": k, "competitorsSelling": v, "share": round(v / n, 2)}
                     for k, v in ct.most_common() if k not in mt and k != "untyped" and v / n >= 0.5][:15]
    missing_bands = [{"priceBand": k, "competitorsSelling": v} for k, v in cb.most_common() if k and k not in mb and v / n >= 0.5]
    positioning = []
    for g in matches:
        mine_row = next((r for r in g["products"] if r["store"] == mine["base"]), None)
        others = [r["priceMin"] for r in g["products"] if r["store"] != mine["base"] and r["priceMin"]]
        if mine_row and mine_row["priceMin"] and others and not g.get("note"):
            med = median(others)
            diff = round((mine_row["priceMin"] / med - 1) * 100, 1)
            positioning.append({"handle": mine_row["handle"], "title": mine_row["title"], "myPrice": mine_row["priceMin"],
                                "competitorMedian": med, "diffPct": diff,
                                "position": "above market" if diff > 5 else "below market" if diff < -5 else "at market"})
    return {"missingProductTypes": missing_types, "missingPriceBands": missing_bands,
            "pricePositioning": sorted(positioning, key=lambda r: -abs(r["diffPct"]))[:50]}
