"""Metrics, history diff, change events and scores. Pure functions, no I/O."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from statistics import median

SIZE_OPT = re.compile(r"^(size|sizes|taille|größe|grosse|talla|taglia|maat|shoe size|us size|uk size|eu size)$", re.I)
COLOR_OPT = re.compile(r"^(colou?r|couleur|farbe|color way|colorway|shade)$", re.I)
AE_IMG = re.compile(r"^(?:[SH][0-9a-f]{30,34}[a-z0-9]?|HTB1[\w]{20,}|U[0-9a-f]{30,})(?:_[\w-]+)?\.(?:jpe?g|png|webp)$", re.I)
AE_TEXT = re.compile(r"(due to the (?:light and screen|different (?:monitor|display))|please allow \d+-\d+ ?(?:cm|mm) "
                     r"(?:error|difference)|package includ(?:ed|es)\s*:|1\s*x\s+\w+.{0,40}\n?.*?100% brand new|"
                     r"100% brand new and high quality|manual measurement)", re.I)
ENDINGS = (".99", ".95", ".90", ".00", ".50")


def parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def days(a: datetime | None, b: datetime) -> float | None:
    return round((b - a).total_seconds() / 86400, 1) if a else None


def pct(a: float, b: float) -> float | None:
    return round((b - a) / a * 100, 1) if a else None


def quantiles(xs: list[float]) -> dict | None:
    if not xs:
        return None
    xs = sorted(xs)
    q = lambda p: xs[min(len(xs) - 1, int(p * (len(xs) - 1) + 0.5))]
    return {"p10": q(0.1), "p50": q(0.5), "p90": q(0.9), "n": len(xs)}


# ------------------------------------------------------------ per product
def product_metrics(p: dict, now: datetime) -> dict:
    vs = p["variants"]
    prices = [v["price"] for v in vs if v["price"] is not None]
    disc = [round((v["compareAt"] - v["price"]) / v["compareAt"] * 100, 1) for v in vs
            if v["price"] is not None and v["compareAt"] and v["compareAt"] > v["price"]]
    avail = [v for v in vs if v["available"]]
    opt_names = p.get("options") or []
    by_opt = {}
    for idx, name in enumerate(opt_names[:3]):
        if SIZE_OPT.match(name or "") or COLOR_OPT.match(name or ""):
            vals = defaultdict(lambda: [0, 0])
            for v in vs:
                if idx < len(v["options"]):
                    vals[v["options"][idx]][0] += 1
                    vals[v["options"][idx]][1] += 0 if v["available"] else 1
            by_opt[name] = {k: {"variants": a, "soldOut": s} for k, (a, s) in vals.items()}
    created = parse_dt(p.get("createdAt"))
    return {
        "priceMin": min(prices) if prices else None, "priceMax": max(prices) if prices else None,
        "onSale": bool(disc), "discountPctMax": max(disc) if disc else 0.0,
        "variantsTotal": len(vs), "variantsAvailable": len(avail),
        "availableShare": round(len(avail) / len(vs), 3) if vs else None,
        "soldOut": bool(vs) and not avail, "optionAvailability": by_opt or None,
        "ageDaysSinceCreated": days(created, now),
    }


# ------------------------------------------------------------------- history
def diff_store(prev: dict | None, st: dict, ranks: dict[str, dict[str, int]], ratings: dict, now: datetime,
               opts: dict) -> tuple[dict, list[dict], dict]:
    """Returns (new_state, events, per_product_history)."""
    now_s = now.isoformat()
    first = prev is None or prev.get("version") != 2
    prev = {} if first else prev
    pp = prev.get("products", {})
    events: list[dict] = []
    hist: dict[str, dict] = {}
    new_products = {}
    min_move = float(opts.get("minPriceChangePct", 0.5))

    def ev(kind, p, **kw):
        events.append(dict({"type": kind, "handle": p.get("handle"), "title": p.get("title"), "url": p.get("url"),
                            "detectedAt": now_s}, **kw))

    for p in st["products"]:
        h, old = p["handle"], pp.get(p["handle"])
        m = p["_m"]
        vstate, hp = {}, {"firstSeenAt": now_s if not old else old.get("firstSeenAt"),
                          "isNewSinceLastRun": bool(not first and not old)}
        for v in p["variants"]:
            vid = str(v["id"])
            ov = (old or {}).get("variants", {}).get(vid)
            on_sale = bool(v["compareAt"] and v["price"] is not None and v["compareAt"] > v["price"])
            if on_sale and ov and ov.get("saleSince"):
                since, baseline = ov["saleSince"], ov.get("saleSinceIsBaseline", False)
            elif on_sale and ov and not first:
                since, baseline = now_s, False          # sale start observed
            elif on_sale:
                since, baseline = now_s, True           # already on sale when tracking began
            else:
                since, baseline = None, False
            s = {"price": v["price"], "compareAt": v["compareAt"], "available": v["available"], "saleSince": since,
                 "saleSinceIsBaseline": baseline, "lastPriceChangeAt": (ov or {}).get("lastPriceChangeAt"),
                 "soldOutAt": (ov or {}).get("soldOutAt")}
            if ov and not first:
                if ov["price"] and v["price"] is not None and abs(pct(ov["price"], v["price"]) or 0) >= min_move:
                    ch = pct(ov["price"], v["price"])
                    ev("price_increase" if ch > 0 else "price_decrease", p, variant=v["title"], variantId=vid,
                       before=ov["price"], after=v["price"], changePct=ch)
                    s["lastPriceChangeAt"] = now_s
                was_sale = bool(ov.get("compareAt") and ov.get("price") is not None and ov["compareAt"] > ov["price"])
                if on_sale and not was_sale:
                    inflated = bool(ov.get("compareAt") and v["compareAt"] > ov["compareAt"]) or \
                        bool(ov.get("price") and v["compareAt"] > ov["price"] * 1.02)
                    ev("sale_started", p, variant=v["title"], variantId=vid, price=v["price"], compareAt=v["compareAt"],
                       previousPrice=ov.get("price"), referencePriceInflated=inflated,
                       note="compare-at price is above the price charged before the sale" if inflated else None)
                    s["inflatedReference"] = inflated
                elif was_sale and not on_sale:
                    ev("sale_ended", p, variant=v["title"], variantId=vid, price=v["price"])
                if ov.get("available") and not v["available"]:
                    s["soldOutAt"] = now_s
                    ev("variant_sold_out", p, variant=v["title"], variantId=vid, options=v["options"])
                elif ov.get("available") is False and v["available"]:
                    s["soldOutAt"] = None
                    ev("variant_restocked", p, variant=v["title"], variantId=vid, options=v["options"])
            elif old and not ov and not first:
                ev("variant_added", p, variant=v["title"], variantId=vid, options=v["options"], price=v["price"])
            if ov and "inflatedReference" in ov and on_sale:
                s["inflatedReference"] = ov["inflatedReference"]
            vstate[vid] = s
        # product-level transitions
        if old and not first:
            if old.get("soldOut") is False and m["soldOut"]:
                ev("product_sold_out", p, daysSinceFirstSeen=days(parse_dt(old.get("firstSeenAt")), now))
            elif old.get("soldOut") and not m["soldOut"]:
                ev("product_restocked", p)
            for f, kind in (("title", "title_changed"), ("bodyHash", "description_changed"), ("image", "main_image_changed")):
                if old.get(f) and old.get(f) != p.get(f):
                    ev(kind, p, before=old.get(f) if f != "bodyHash" else None,
                       after=p.get(f) if f != "bodyHash" else None)
            if old.get("publishedAt") and p.get("publishedAt") and old["publishedAt"] != p["publishedAt"]:
                ev("republished", p, before=old["publishedAt"], after=p["publishedAt"])
        elif not first and not old:
            ev("new_product", p, publishedAt=p.get("publishedAt"), createdAt=p.get("createdAt"), priceMin=m["priceMin"],
               productType=p.get("productType"))
        # ranks
        prank = (old or {}).get("ranks", {})
        cur = ranks.get(h, {})
        rk = {}
        for col, r in cur.items():
            before = prank.get(col)
            rk[col] = {"rank": r, "previous": before, "change": (before - r) if before else None,
                       "kind": st["_rankKinds"].get(col)}
            if not first and before is None and old:
                ev("entered_ranking", p, collection=col, rank=r)
            elif before and abs(before - r) >= int(opts.get("minRankMove", 5)):
                ev("rank_up" if r < before else "rank_down", p, collection=col, before=before, after=r)
        if not first:
            for col, before in prank.items():
                if col not in cur and col in st["_rankedCollections"]:
                    ev("left_ranking", p, collection=col, before=before)
        # reviews
        rv = ratings.get(h)
        rhist = list((old or {}).get("reviewHistory", []))
        vel = None
        if rv:
            rhist.append([now_s, rv["reviews"]])
            rhist = rhist[-12:]
            if len(rhist) >= 2:
                d0, c0 = parse_dt(rhist[0][0]), rhist[0][1]
                span = days(d0, now)
                if span and span >= 0.5:
                    vel = round((rv["reviews"] - c0) / span, 2)
            if old and (old.get("reviews") or {}).get("reviews") is not None and rv["reviews"] > old["reviews"]["reviews"]:
                ev("new_reviews", p, added=rv["reviews"] - old["reviews"]["reviews"], total=rv["reviews"], rating=rv["rating"])
        elif old and old.get("reviews"):
            rv = dict(old["reviews"], stale=True)
        hp.update({"ranks": rk or None, "reviews": rv, "reviewVelocityPerDay": vel})
        # price / live-stock history and supplier signature (inputs to price-war, sales-velocity and supplier-change intel)
        ph = list((old or {}).get("priceHistory", []))
        if m["priceMin"] is not None and (not ph or ph[-1][1] != m["priceMin"]):
            ph.append([now_s, m["priceMin"]])
        ih = list((old or {}).get("inventoryHistory", []))
        if p.get("_liveUnits") is not None:
            ih.append([now_s, p["_liveUnits"]])
        sig = supplier_signature(p)
        if old and not first and old.get("sig"):
            diff = {k: [old["sig"].get(k), sig.get(k)] for k in sig if old["sig"].get(k) != sig.get(k)
                    and old["sig"].get(k) is not None and sig.get(k) is not None}
            if "vendor" in diff or len(diff) >= 2:
                ev("supplier_signals_changed", p, changes=diff)
        hp.update({"priceHistory": ph[-20:], "inventoryHistory": ih[-12:]})
        hist[h] = hp
        new_products[h] = {"id": p["id"], "title": p["title"], "bodyHash": p["bodyHash"], "image": p["image"],
                           "publishedAt": p.get("publishedAt"), "firstSeenAt": hp["firstSeenAt"], "lastSeenAt": now_s,
                           "soldOut": m["soldOut"], "variants": vstate, "ranks": cur, "reviews": rv,
                           "reviewHistory": rhist, "url": p["url"], "priceHistory": ph[-20:],
                           "inventoryHistory": ih[-12:], "sig": sig, "createdAt": p.get("createdAt")}
    if not first:
        cur_h = {p["handle"] for p in st["products"]}
        for h, old in pp.items():
            if h not in cur_h and st.get("_complete"):
                events.append({"type": "product_removed", "handle": h, "title": old.get("title"), "url": old.get("url"),
                               "detectedAt": now_s, "firstSeenAt": old.get("firstSeenAt"),
                               "daysListed": days(parse_dt(old.get("firstSeenAt")), now)})
            elif h not in cur_h:
                new_products[h] = old  # partial fetch: keep, do not claim removal
        pc = prev.get("collections", {})
        cc = {c["handle"]: c for c in st["collections"]}
        if st.get("collectionsStatus") not in ("robots_disallowed",):
            for h, c in cc.items():
                if h not in pc:
                    events.append({"type": "new_collection", "handle": h, "title": c["title"], "detectedAt": now_s,
                                   "productsCount": c.get("productsCount"),
                                   "url": f"{st['base']}/collections/{h}"})
            for h, c in pc.items():
                if h not in cc and cc:
                    events.append({"type": "collection_removed", "handle": h, "title": c.get("title"), "detectedAt": now_s})
        ot, nt = prev.get("tech", {}), _tech_snapshot(st)
        for a in set(nt["apps"]) - set(ot.get("apps", [])):
            events.append({"type": "app_added", "app": a, "detectedAt": now_s})
        for a in set(ot.get("apps", [])) - set(nt["apps"]):
            events.append({"type": "app_removed", "app": a, "detectedAt": now_s})
        if ot.get("theme") and nt["theme"] and ot["theme"] != nt["theme"]:
            events.append({"type": "theme_changed", "before": ot["theme"], "after": nt["theme"], "detectedAt": now_s})
    share_hist = list(prev.get("discountShareHistory", []))
    share = st["_discountShare"]
    if share is not None:
        if share_hist and share - share_hist[-1][1] >= 0.2:
            events.append({"type": "store_wide_sale_started", "discountedShareBefore": share_hist[-1][1],
                           "discountedShareNow": share, "detectedAt": now_s})
        elif share_hist and share_hist[-1][1] - share >= 0.2:
            events.append({"type": "store_wide_sale_ended", "discountedShareBefore": share_hist[-1][1],
                           "discountedShareNow": share, "detectedAt": now_s})
        share_hist = (share_hist + [[now_s, share]])[-60:]
    state = {"version": 2, "firstRunAt": prev.get("firstRunAt") or now_s, "lastRunAt": now_s, "products": new_products,
             "collections": {c["handle"]: {"title": c["title"], "productsCount": c.get("productsCount")} for c in st["collections"]}
             or prev.get("collections", {}), "tech": _tech_snapshot(st), "discountShareHistory": share_hist}
    return state, events, {"isFirstRun": first, "trackingSince": state["firstRunAt"], "products": hist}


_ALI = re.compile(r"^(?:[SH][0-9a-f]{30,34}[a-z0-9]?|HTB1\w{20,}|U[0-9a-f]{30,})", re.I)


def supplier_signature(p: dict) -> dict:
    """Coarse fingerprint of where a product comes from; a change suggests a supplier or factory switch."""
    v0 = (p.get("variants") or [{}])[0]
    sku = v0.get("sku") or ""
    img = ((p.get("imageNames") or [""])[0] or "").rsplit(".", 1)[0]
    return {"vendor": (p.get("vendor") or "").strip().lower() or None,
            "skuPattern": re.sub(r"9+", "9", re.sub(r"[A-Za-z]+", "A", re.sub(r"\d", "9", sku)))[:12] or None,
            "imagePattern": None if not img else "aliexpress_hash" if _ALI.match(img)
            else "hash" if re.fullmatch(r"[0-9a-f_-]{20,}", img, re.I) else "descriptive",
            "grams": v0.get("grams") or None}


def _tech_snapshot(st: dict) -> dict:
    h = st.get("home") or {}
    return {"apps": sorted(a["name"] for a in h.get("apps") or []), "theme": (h.get("theme") or {}).get("name")}


# -------------------------------------------------------------------- scores
def momentum(p: dict, hp: dict, now: datetime, ad: dict | None = None) -> dict:
    reasons = []

    def add(code, w, detail):
        reasons.append({"code": code, "weight": w, "detail": detail})

    ranks = hp.get("ranks") or {}
    sales_ranks = [(c, r) for c, r in ranks.items() if r.get("kind") == "store_sales_rank"]
    best = min((r["rank"] for _, r in sales_ranks), default=None)
    if best is not None:
        if best <= 10:
            add("top10_store_sales_rank", 30, f"#{best} in the store's own best-selling order")
        elif best <= 30:
            add("top30_store_sales_rank", 15, f"#{best} in the store's own best-selling order")
    for c, r in ranks.items():
        if r.get("change") and r["change"] >= 5:
            add("climbing", 15, f"up {r['change']} places in {c}")
            break
    created_age = p["_m"].get("ageDaysSinceCreated")
    young = (created_age is not None and created_age <= 30)
    if young and best is not None and best <= 20:
        add("new_launch_already_bestseller", 20, f"created {int(created_age)} days ago, #{best}")
    vel = hp.get("reviewVelocityPerDay")
    if vel is not None:
        if vel >= 1:
            add("fast_review_growth", 20, f"{vel} new reviews per day")
        elif vel >= 0.2:
            add("steady_review_growth", 10, f"{vel} new reviews per day")
    m = p["_m"]
    if m["variantsTotal"] >= 3 and 0.3 <= 1 - (m["availableShare"] or 1) < 1:
        add("sizes_or_colours_selling_out", 10, f"{m['variantsTotal'] - m['variantsAvailable']} of {m['variantsTotal']} variants sold out")
    if ad:
        if ad.get("longestRunningDays", 0) >= 14 and ad.get("activeAds"):
            add("ad_running_long", 20, f"ad active for {int(ad['longestRunningDays'])} days")
        if ad.get("versions", 0) >= 3:
            add("ad_scaling", 10, f"{ad['versions']} ad versions")
    score = min(100, sum(r["weight"] for r in reasons))
    return {"score": score, "level": "hot" if score >= 50 else "warm" if score >= 20 else "normal", "reasons": reasons}


def discount_flags(p: dict, vstate: dict, now: datetime, permanent_days: int = 60) -> dict:
    flags, ev = [], None
    for v in p["variants"]:
        s = vstate.get(str(v["id"])) or {}
        if s.get("saleSince") and not s.get("saleSinceIsBaseline"):
            d = days(parse_dt(s["saleSince"]), now)
            if d is not None and d >= permanent_days:
                flags.append("permanent_sale")
                ev = f"on sale continuously for {int(d)} days"
                break
        if s.get("inflatedReference"):
            flags.append("reference_price_inflated")
            ev = "compare-at price set above the previous selling price when the sale started"
            break
    return {"flags": sorted(set(flags)), "evidence": ev}


# --------------------------------------------------------------- store level
def store_kpis(st: dict, now: datetime) -> dict:
    ps = st["products"]
    ms = [p["_m"] for p in ps]
    prices = [m["priceMin"] for m in ms if m["priceMin"] is not None]
    disc = [m["discountPctMax"] for m in ms if m["onSale"]]
    created = [parse_dt(p.get("createdAt")) for p in ps]
    c7 = sum(1 for d in created if d and (now - d).days <= 7)
    c30 = sum(1 for d in created if d and (now - d).days <= 30)
    recent = sorted(d for d in created if d and (now - d).days <= 180)
    gaps = [(b - a).total_seconds() / 86400 for a, b in zip(recent, recent[1:]) if (b - a).total_seconds() > 3600]
    wd = Counter(d.strftime("%A") for d in recent)
    by_type = defaultdict(list)
    for p, m in zip(ps, ms):
        if m["priceMin"] is not None:
            by_type[p.get("productType") or "(none)"].append(m["priceMin"])
    endings = Counter()
    for x in prices:
        s = f"{x:.2f}"
        endings[next((e for e in ENDINGS if s.endswith(e)), "other")] += 1
    size_curve = defaultdict(lambda: [0, 0])
    color_curve = defaultdict(lambda: [0, 0])
    for m in ms:
        for name, vals in (m.get("optionAvailability") or {}).items():
            tgt = size_curve if SIZE_OPT.match(name) else color_curve
            for val, c in vals.items():
                k = val.strip().upper() if tgt is size_curve else val.strip().lower()
                tgt[k][0] += c["variants"]
                tgt[k][1] += c["soldOut"]

    def curve(d, n=12):
        rows = [{"value": k, "variants": a, "soldOutShare": round(s / a, 3)} for k, (a, s) in d.items() if a >= 5]
        return sorted(rows, key=lambda r: -r["soldOutShare"])[:n] or None

    img_names = [n for p in ps for n in p.get("imageNames", [])[:2]]
    ae_imgs = [n for n in img_names if AE_IMG.match(n)]
    ae_txt = [p for p in ps if AE_TEXT.search(p.get("bodyText") or "")]
    tags = Counter(t for p in ps for t in p.get("tags", []))
    vendors = Counter(p.get("vendor") for p in ps if p.get("vendor"))
    meta = st.get("meta") or {}
    return {
        "catalog": {"productsFetched": len(ps), "productsPublished": meta.get("published_products_count"),
                    "coverage": round(len(ps) / meta["published_products_count"], 3) if meta.get("published_products_count") else None,
                    "variants": sum(m["variantsTotal"] for m in ms), "collections": len(st["collections"]) or meta.get("published_collections_count"),
                    "productTypes": Counter(p.get("productType") or "(none)" for p in ps).most_common(10),
                    "topVendors": vendors.most_common(8), "topTags": tags.most_common(15)},
        "launches": {"createdLast7Days": c7, "createdLast30Days": c30,
                     "medianDaysBetweenLaunches": round(median(gaps), 1) if gaps else None,
                     "launchWeekdays": wd.most_common()},
        "pricing": {"currency": meta.get("currency") or (st.get("home") or {}).get("currency"),
                    "priceQuantiles": quantiles(prices),
                    "bandsByProductType": {t: quantiles(v) for t, v in sorted(by_type.items(), key=lambda kv: -len(kv[1]))[:8]},
                    "priceEndings": {k: round(v / len(prices), 3) for k, v in endings.most_common()} if prices else None,
                    "commonPricePoints": Counter(prices).most_common(8)},
        "promotions": {"discountedShare": st["_discountShare"], "medianDiscountPct": round(median(disc), 1) if disc else None,
                       "maxDiscountPct": max(disc) if disc else None,
                       "storeWideSale": bool(st["_discountShare"] is not None and st["_discountShare"] >= 0.4)},
        "inventory": {"soldOutProducts": sum(1 for m in ms if m["soldOut"]),
                      "soldOutShare": round(sum(1 for m in ms if m["soldOut"]) / len(ms), 3) if ms else None,
                      "availableVariantShare": round(sum(m["variantsAvailable"] for m in ms) / max(1, sum(m["variantsTotal"] for m in ms)), 3),
                      "sizeDemandCurve": curve(size_curve), "colourDemandCurve": curve(color_curve)},
        "dropshippingSignals": {
            "aliexpressStyleImageShare": round(len(ae_imgs) / len(img_names), 3) if img_names else None,
            "supplierCopyShare": round(len(ae_txt) / len(ps), 3) if ps else None,
            "evidence": (ae_imgs[:2] + [p["handle"] for p in ae_txt[:2]]) or None,
            "level": "high" if (img_names and len(ae_imgs) / len(img_names) >= 0.3) or (ps and len(ae_txt) / len(ps) >= 0.3)
            else "medium" if (img_names and len(ae_imgs) / len(img_names) >= 0.1) or (ps and len(ae_txt) / len(ps) >= 0.1) else "low",
            "note": "signals from image file names and supplier-style copy, not proof"},
    }
