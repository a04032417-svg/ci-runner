"""Sourcing intelligence: image fingerprints, factory-vs-trader score, landed cost per market, profit, order plan,
risk radar, upstream trend radar and factory price monitoring. Rule-based; every number states its assumption."""
from __future__ import annotations

import asyncio
import io
import re

from ..intel import deep as D

# ------------------------------------------------------------------ assumptions (all editable in the input)
FX_TO_USD = {"USD": 1.0, "CNY": 1 / 7.1, "EUR": 1.08, "GBP": 1.27, "SAR": 1 / 3.75, "AED": 1 / 3.6725, "CAD": 0.73, "AUD": 0.66,
             "JPY": 0.0067, "INR": 0.012, "MXN": 0.055, "BRL": 0.18, "TRY": 0.03, "EGP": 0.02, "SGD": 0.74}
# VAT / GST on imports; EU uses an average (17-27% by country). Duty is a placeholder: set your HS-code rate.
DESTINATIONS = {"US": {"vatPct": 0.0, "dutyPct": 10.0, "note": "extra China tariffs may apply by HS code; set dutyPct"},
                "EU": {"vatPct": 21.0, "dutyPct": 6.0, "note": "VAT varies 17-27% by country"},
                "UK": {"vatPct": 20.0, "dutyPct": 6.0, "note": None}, "SA": {"vatPct": 15.0, "dutyPct": 5.0, "note": None},
                "AE": {"vatPct": 5.0, "dutyPct": 5.0, "note": None}, "CA": {"vatPct": 5.0, "dutyPct": 8.0, "note": "plus provincial tax"},
                "AU": {"vatPct": 10.0, "dutyPct": 5.0, "note": None}}
FREIGHT_USD_PER_KG = {"express": 9.0, "air": 6.0, "sea": 1.5}
LEAD_DAYS = {"express": 7, "air": 12, "sea": 40}


def fx(cur: str | None, opts: dict) -> float:
    rates = dict(FX_TO_USD, **{k.upper(): float(v) for k, v in (opts.get("fxToUsd") or {}).items()})
    if opts.get("cnyPerUsd"):
        rates["CNY"] = 1 / float(opts["cnyPerUsd"])
    return rates.get((cur or "USD").upper(), 1.0)


def usd(v, cur, opts):
    return round(v * fx(cur, opts), 4) if v is not None else None


# ------------------------------------------------------------------ image fingerprints (difference hash, 64 bit)
def dhash(data: bytes) -> int | None:
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(data)).convert("L").resize((9, 8))
    except Exception:   # noqa: BLE001 - unreadable image or Pillow missing
        return None
    px = img.tobytes()
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
    return bits


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def _small(url: str) -> str:
    # alicdn serves resized copies; a small image is enough for a fingerprint
    return url + "_100x100.jpg" if "alicdn.com" in url and not re.search(r"_\d+x\d+\.", url) else url


async def fingerprints(urls: list[str], parallel: int = 6, timeout: float = 10.0) -> dict[str, int]:
    try:
        import httpx
    except ImportError:
        return {}
    out: dict[str, int] = {}
    sem = asyncio.Semaphore(parallel)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as c:
        async def one(u):
            async with sem:
                try:
                    r = await c.get(_small(u))
                    if r.status_code == 200 and len(r.content) < 3_000_000:
                        h = dhash(r.content)
                        if h is not None:
                            out[u] = h
                except Exception:   # noqa: BLE001
                    pass
        await asyncio.gather(*(one(u) for u in dict.fromkeys(u for u in urls if u)))
    return out


def same_product_groups(offers: list[dict], max_distance: int = 10) -> list[dict]:
    """Offers whose main photos are near-identical: the same product from different suppliers or platforms."""
    hs = [(o, o.get("_hash")) for o in offers if o.get("_hash") is not None]
    groups, used = [], set()
    for i, (o, h) in enumerate(hs):
        if i in used:
            continue
        members = [o] + [o2 for j, (o2, h2) in enumerate(hs) if j > i and j not in used and hamming(h, h2) <= max_distance]
        used |= {i} | {j for j, (o2, h2) in enumerate(hs) if j > i and hamming(h, h2) <= max_distance}
        if len({(m["source"], (m.get("supplier") or {}).get("name") or m["offerId"]) for m in members}) >= 2:
            priced = [m for m in members if m.get("unitUsd")]
            cheapest = min(priced, key=lambda m: m["unitUsd"]) if priced else None
            groups.append({"offers": [{"source": m["source"], "offerId": m["offerId"], "supplier": (m.get("supplier") or {}).get("name"),
                                       "unitUsd": m.get("unitUsd"), "url": m["url"]} for m in members],
                           "suppliers": len(members), "cheapest": cheapest and {"offerId": cheapest["offerId"], "source": cheapest["source"],
                                                                               "unitUsd": cheapest["unitUsd"]},
                           "priceSpreadPct": round((max(m["unitUsd"] for m in priced) / cheapest["unitUsd"] - 1) * 100, 1)
                           if cheapest and len(priced) > 1 else None})
            for m in members:
                m["_group"] = len(groups)
    return groups


# ------------------------------------------------------------------ relevance: is this offer really your product?
CJK = re.compile(r"[\u4e00-\u9fff]")


def tokens(q: str | None) -> list[str]:
    q = (q or "").lower()
    cjk = "".join(CJK.findall(q))
    return [w for w in re.findall(r"[a-z]{3,}", q)] + [cjk[i:i + 2] for i in range(len(cjk) - 1)]


def relevance(o: dict, target_kind: str, max_distance: int = 10) -> float:
    """1.0 identical photo; ~0.8 found by 1688 photo search; 0.7 similar photo; else share of the search words in the title.
    Below 0.5 the offer is kept for context but never chosen as best supplier."""
    d = o.get("imageDistance")
    if d is not None and d <= max_distance:
        return 1.0
    r = 0.0
    if o.get("via") == "image":
        r = 0.8 - 0.02 * min(10, max(0, int(o.get("similarityRank") or 1) - 1))
    if d is not None and d <= 20:
        r = max(r, 0.7)
    q = o.get("query")
    toks = tokens(q)
    if toks:
        text = f"{o.get('title') or ''} {o.get('titleEn') or ''}".lower()
        r = max(r, 0.8 * sum(t in text for t in toks) / len(toks))
        if o["source"] == "1688" and not CJK.search(q or "") and not o.get("titleEn"):
            r = max(r, 0.5 if target_kind == "keyword" else 0.3)   # 1688 translated an English query: trust it only for your own keyword
    return round(r, 2)


# ------------------------------------------------------------------ factory or trader
FACTORY_NAME = re.compile(r"厂|工厂|制造|实业|加工|manufactur|factory|industr", re.I)
TRADER_NAME = re.compile(r"贸易|商贸|进出口|电子商务|商行|trading|trade co|import|export|e-?commerce", re.I)
TRADE_HUB = re.compile(r"义乌|yiwu", re.I)


def factory_score(o: dict, cheapest_in_group: bool) -> dict:
    s, ev = 40, []
    sup = o.get("supplier") or {}
    name, typ = str(sup.get("name") or ""), str(sup.get("type") or "")

    def add(pts, why):
        nonlocal s
        s += pts
        ev.append(f"{'+' if pts > 0 else ''}{pts} {why}")
    if sup.get("isSuperFactory"):
        add(35, "platform 'super factory' badge")
    elif sup.get("isFactory"):
        add(25, "platform factory flag")
    if sup.get("inspected"):
        add(10, "factory inspected by the platform")
    if sup.get("verifiedManufacturer"):
        add(25, "Alibaba verified manufacturer")
    if re.search(r"生产|加工|制造|manufactur", typ, re.I):
        add(15, f"business type: {typ}")
    elif re.search(r"trad|经销|批发", typ, re.I):
        add(-20, f"business type: {typ}")
    if FACTORY_NAME.search(name):
        add(10, "factory word in company name")
    if TRADER_NAME.search(name):
        add(-20, "trading/e-commerce word in company name")
    if TRADE_HUB.search(str(sup.get("location") or "")):
        add(-10, "based in Yiwu (trading hub)")
    if (sup.get("years") or 0) >= 5:
        add(5, f"{sup['years']} years on the platform")
    if cheapest_in_group:
        add(10, "cheapest seller of this exact product (closest to the source)")
    if o["source"] == "taobao":
        add(-25, "Taobao/Tmall is retail, not a factory channel")
    s = max(0, min(100, s))
    return {"score": s, "verdict": "factory" if s >= 65 else "likely factory" if s >= 50 else "likely trader" if s >= 30 else "trader/retail",
            "evidence": ev}


# ------------------------------------------------------------------ cost, profit and order plan
def unit_price_at(o: dict, qty: int) -> float | None:
    price = o.get("priceMin")
    for t in o.get("tiers") or []:
        if qty >= t["minQty"]:
            price = t["price"]
    if o.get("tiers") and qty < o["tiers"][0]["minQty"]:
        price = o["tiers"][0]["price"]
    return price


def landed(unit_usd: float, weight_kg: float, dest: str, opts: dict) -> dict:
    d = dict(DESTINATIONS.get(dest, DESTINATIONS["US"]))
    d.update({k: float(v) for k, v in ((opts.get("destinationOverrides") or {}).get(dest) or {}).items() if k in ("vatPct", "dutyPct")})
    method = opts.get("shippingMethod") or "air"
    rate = float((opts.get("freightUsdPerKg") or {}).get(method) or FREIGHT_USD_PER_KG.get(method, 6.0))
    domestic = float(opts.get("chinaDomesticUsdPerUnit") or 0.3)
    freight = round(weight_kg * rate + domestic, 3)
    cif = unit_usd + freight
    duty = cif * d["dutyPct"] / 100
    vat = (cif + duty) * d["vatPct"] / 100 if opts.get("includeImportVat", True) else 0.0
    total = cif + duty + vat
    return {"destination": dest, "unitUsd": round(unit_usd, 3), "freightUsd": freight, "dutyUsd": round(duty, 3), "vatUsd": round(vat, 3),
            "landedUsd": round(total, 3), "method": method, "weightKg": weight_kg,
            "assumptions": {"freightUsdPerKg": rate, "dutyPct": d["dutyPct"], "vatPct": d["vatPct"], "note": d["note"]}}


def profit(sell_usd: float | None, landed_usd: float, opts: dict) -> dict | None:
    if not sell_usd:
        return None
    a = {"productCostPct": 0, "shippingCostPerOrder": float(opts.get("fulfillmentFeeUsd") or 4.5),
         "paymentFeePct": float(opts.get("marketplaceFeePct") or 15.0), "paymentFeeFixed": 0.0,
         "returnRatePct": float(opts.get("returnRatePct") or 5.0), "targetProfitPct": float(opts.get("targetProfitPct") or 15.0), "unitsPerOrder": 1}
    e = D.economics(sell_usd, a, landed_usd)
    if e:
        e["assumptions"] = {k: a[k] for k in ("shippingCostPerOrder", "paymentFeePct", "returnRatePct", "targetProfitPct")}
    return e


def order_plan(o: dict, sell_usd: float | None, dest: str, opts: dict) -> dict | None:
    """Best first order: candidate quantities = MOQ, every price break and the demand over lead time + cover days."""
    if not o.get("priceMin"):
        return None
    method = opts.get("shippingMethod") or "air"
    per_day = float(opts.get("expectedUnitsPerDay") or 3)
    demand = int(per_day * (LEAD_DAYS.get(method, 12) + float(opts.get("stockCoverDays") or 60)))
    capital = float(opts.get("capitalUsd") or 2000)
    moq = int(o.get("moq") or 1)
    cands = sorted({moq, demand, *[t["minQty"] for t in o.get("tiers") or []]})
    weight = float(o.get("weightKg") or opts.get("unitWeightKg") or 0.5)
    best = None
    for q in cands:
        q = max(q, moq)
        unit = usd(unit_price_at(o, q), o["currency"], opts)
        if not unit:
            continue
        lc = landed(unit, weight, dest, opts)["landedUsd"]
        cash = q * lc
        if cash > capital:
            continue
        margin = (profit(sell_usd, lc, opts) or {}).get("contributionPerOrder")
        sold = min(q, demand)
        value = (sold * margin if margin is not None else -lc * q) - max(0, q - demand) * lc * 0.2   # overstock risk 20%
        if best is None or value > best["_v"]:
            best = {"_v": value, "quantity": q, "unitLandedUsd": lc, "cashNeededUsd": round(cash, 2),
                    "daysOfStock": round(q / per_day, 1), "expectedProfitUsd": round(value, 2) if margin is not None else None}
    if not best:
        return {"quantity": None, "why": f"MOQ {moq} does not fit the capital of ${capital:,.0f} at this price"}
    best.pop("_v")
    best["why"] = (f"{per_day:g} sales/day × ({LEAD_DAYS.get(method, 12)} lead + {int(float(opts.get('stockCoverDays') or 60))} cover days) "
                   f"= {demand} units; MOQ {moq}; capital ${capital:,.0f}")
    return best


# ------------------------------------------------------------------ risk radar
BRANDS = re.compile(r"\b(nike|adidas|puma|apple|iphone|airpods|samsung|sony|disney|marvel|pokemon|pok[eé]mon|hello kitty|sanrio|"
                    r"lego|barbie|mattel|hot wheels|harry potter|star wars|minecraft|fortnite|nintendo|playstation|xbox|chanel|gucci|"
                    r"louis vuitton|\blv\b|prada|dior|hermes|rolex|cartier|ray-?ban|oakley|north face|supreme|yeti|stanley|"
                    r"dyson|gopro|bose|beats|jbl|nfl|nba|fifa|ferrari|lamborghini|porsche|bmw|mercedes|tesla|coca-?cola|"
                    r"spiderman|spider-man|batman|frozen|mickey|minnie|peppa|paw patrol|squishmallow|labubu|crocs|ugg|"
                    r"michael kors|coach|pandora|swarovski|tiffany|olaplex|maybelline|l'?oreal)\b", re.I)
DG = [(re.compile(r"batter|lithium|li-?ion|rechargeable|power ?bank|电池|锂|充电宝", re.I), "battery: air/express limits (UN38.3, MSDS)"),
      (re.compile(r"liquid|oil|serum|perfume|fragrance|液体|精油|香水", re.I), "liquid: courier restrictions, may need MSDS"),
      (re.compile(r"powder|粉", re.I), "powder: inspected and often refused by air"),
      (re.compile(r"magnet|磁", re.I), "magnet: air shipping needs magnetic test"),
      (re.compile(r"aerosol|spray|喷雾", re.I), "aerosol: dangerous goods"),
      (re.compile(r"knife|blade|sword|刀|剑", re.I), "blade: restricted in some markets")]
CERTS = [(re.compile(r"\b(bluetooth|wireless|charger|usb|led|electronic|speaker|earbuds?|headphones?)\b|蓝牙|充电|电子|耳机", re.I),
          {"US": "FCC", "EU": "CE (RED/EMC), RoHS", "UK": "UKCA", "SA": "SASO via SABER", "AE": "ECAS/TDRA", "AU": "RCM"}),
         (re.compile(r"\b(kid|kids|child|children|baby|toy|toddler|infant)\b|儿童|玩具|婴儿|宝宝", re.I),
          {"US": "CPC (CPSIA)", "EU": "CE (EN 71)", "UK": "UKCA (EN 71)", "SA": "SASO via SABER", "AE": "ECAS", "AU": "AS/NZS ISO 8124"}),
         (re.compile(r"\b(cosmetics?|skin ?care|cream|lotion|makeup|lipstick|serum)\b|美妆|化妆|护肤", re.I),
          {"US": "FDA (MoCRA) registration", "EU": "CPNP + responsible person", "UK": "SCPN", "SA": "SFDA", "AE": "municipality approval"}),
         (re.compile(r"\b(cup|mug|bottle|tumbler|kitchen|food|lunch box|utensil|cutlery|bpa)\b|餐具|水杯|保温杯|厨房", re.I),
          {"US": "FDA food-contact", "EU": "LFGB / EU 1935/2004", "UK": "food-contact (UK 1935/2004)", "SA": "SFDA food-contact"}),
         (re.compile(r"medical|therap|pain relief|posture|brace|orthopedic|massage|医疗|矫正", re.I),
          {"US": "FDA device rules if medical claims", "EU": "MDR if medical claims", "SA": "SFDA medical device if claims"})]


def risks(text: str, dests: list[str], offers: list[dict]) -> dict:
    flags, certs = [], {}
    m = BRANDS.search(text or "")
    if m:
        flags.append({"risk": "brand_or_character", "evidence": m.group(0),
                      "why": "branded or licensed name: counterfeit / IP takedown risk on Amazon, Shopify and customs seizure"})
    for rx, why in DG:
        mm = rx.search(text or "")
        if mm:
            flags.append({"risk": "shipping_restricted", "evidence": mm.group(0), "why": why})
    for rx, per in CERTS:
        if rx.search(text or ""):
            for d in dests:
                if per.get(d):
                    certs.setdefault(d, []).append(per[d])
    for o in offers[:10]:   # what the source itself flags
        c = o.get("sourceCompliance") if isinstance(o.get("sourceCompliance"), dict) else {}
        for f in c.get("riskFlags") or []:
            flags.append({"risk": "source_flag", "evidence": str(f)[:80], "why": "flagged by the 1688 source data"})
    seen, uniq = set(), []
    for f in flags:
        if (f["risk"], f["evidence"].lower()) not in seen:
            seen.add((f["risk"], f["evidence"].lower()))
            uniq.append(f)
    level = "high" if any(f["risk"] == "brand_or_character" for f in uniq) else "medium" if uniq else "low"
    return {"level": level, "flags": uniq[:12], "certifications": {d: sorted(set(v)) for d, v in certs.items()}}


# ------------------------------------------------------------------ upstream trend radar (source demand)
def trend(offers: list[dict], prev: dict) -> list[dict]:
    """Which offers sell most at the source, and which are accelerating since the last run."""
    rows = []
    for o in offers:
        if o["source"] not in ("1688", "taobao"):
            continue
        now = o.get("sold30d") or o.get("sold")
        if not now:
            continue
        before = ((prev.get(f"{o['source']}:{o['offerId']}") or {}).get("sold30d") or (prev.get(f"{o['source']}:{o['offerId']}") or {}).get("sold"))
        rows.append({"source": o["source"], "offerId": o["offerId"], "title": o.get("titleEn") or o.get("title"), "url": o["url"],
                     "demand": now, "demandBasis": "30-day orders" if o.get("sold30d") else "total sold",
                     "repeatRate": o.get("repeatRate"), "growthPct": round((now / before - 1) * 100, 1) if before else None})
    rows.sort(key=lambda r: (-(r["growthPct"] or 0), -r["demand"]))
    for r in rows:
        r["signal"] = "rising at the source" if (r["growthPct"] or 0) >= 20 else "selling at the source"
    return rows[:15]


# ------------------------------------------------------------------ factory price monitoring
def diff_offers(prev: dict, offers: list[dict], min_pct: float) -> list[dict]:
    ev = []
    best_before = min((v["unitUsd"] for v in prev.values() if v.get("unitUsd") and (v.get("relevance") or 0) >= 0.5), default=None)
    for o in offers:
        k = f"{o['source']}:{o['offerId']}"
        old = prev.get(k)
        base = {"offerId": o["offerId"], "source": o["source"], "title": o.get("titleEn") or o.get("title"), "url": o["url"],
                "supplier": (o.get("supplier") or {}).get("name")}
        if not old:
            if prev and best_before and o.get("unitUsd") and (o.get("relevance") or 0) >= 0.5 and o["unitUsd"] < best_before * 0.95:
                ev.append(dict(base, type="new_cheaper_supplier", before=best_before, after=o["unitUsd"],
                               changePct=round((o["unitUsd"] / best_before - 1) * 100, 1)))
            continue
        if old.get("unitUsd") and o.get("unitUsd"):
            pct = round((o["unitUsd"] / old["unitUsd"] - 1) * 100, 1)
            if abs(pct) >= min_pct:
                ev.append(dict(base, type="factory_price_drop" if pct < 0 else "factory_price_rise", before=old["unitUsd"],
                               after=o["unitUsd"], changePct=pct))
        if old.get("moq") and o.get("moq") and old["moq"] != o["moq"]:
            ev.append(dict(base, type="moq_change", before=old["moq"], after=o["moq"]))
        if (old.get("stock") or 0) > 0 and o.get("stock") == 0:
            ev.append(dict(base, type="factory_out_of_stock"))
    live = {f"{o['source']}:{o['offerId']}" for o in offers}
    for k, v in prev.items():
        if k not in live and (v.get("relevance") or 0) >= 0.8 and v.get("source") in {o["source"] for o in offers}:
            ev.append({"type": "offer_gone", "offerId": k.split(":", 1)[1], "source": v.get("source"), "title": v.get("title")})
    return ev
