"""Runtime-agnostic orchestration: input -> discovery -> per-store analysis -> cross-store intelligence -> outputs.

Every runtime (Apify Actor, HTTP API, MCP server, x402 endpoint) supplies a `Context` with storage, output and
billing callbacks, so the same engine produces identical results everywhere."""
from __future__ import annotations

import asyncio
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from urllib.parse import unquote, urlparse

from . import __version__
from .core import ads as AD
from .core import alerts as AL
from .core import report as RP
from .core.assist import Budget, answer, llm_narrative
from .core.http import Http
from .core.tech import APPS
from .core.text import base_url, jaccard, tokens
from .intel import deep as D
from .intel import market as MK
from .intel import metrics as A
from .intel import research as RS
from .intel import signals as SG
from .intel import strategy as SY
from .intel.trust import trust_score
from . import platforms as PL
from .core import brand as BR
from .platforms.shopify import discover as DS

EV_STORE, EV_QUICK, EV_DEEP = "store-analysed", "product-quick", "product-deep"


@dataclass
class Context:
    http: Http
    kv_get: Callable[[str], Awaitable[Any]]
    kv_set: Callable[[str, Any], Awaitable[None]]
    push: Callable[[list[dict], str | None], Awaitable[int]]          # returns how many items were stored
    save_file: Callable[[str, str, str], Awaitable[str | None]] | None = None  # key, content, content type -> URL
    search: DS.Search | None = None
    fetch_ads: Callable[[str, int], Awaitable[list[dict]]] | None = None
    send_email: Callable[[str, str, str], Awaitable[None]] | None = None
    log: Callable[[str], None] = print
    now: datetime | None = None
    extras: dict = field(default_factory=dict)


# ------------------------------------------------------------------- input
def _list(v) -> list[str]:
    if not v:
        return []
    if isinstance(v, str):
        v = re.split(r"[\n,]+", v)
    out = []
    for x in v:
        x = (x.get("url") if isinstance(x, dict) else str(x)).strip()
        if x:
            out.append(x)
    return list(dict.fromkeys(out))


def normalize_input(inp: dict) -> dict:
    i = dict(inp or {})
    for k in ("stores", "productUrls", "collectionUrls", "brands", "keywords", "sameProductUrls", "alertRules", "alertTemplates"):
        i[k] = _list(i.get(k))
    i["level"] = (i.get("level") or "smart").lower()
    if i["level"] not in ("quick", "deep", "smart"):
        i["level"] = "smart"
    i["productsPerStore"] = max(1, int(i.get("productsPerStore") or 20))
    i["deepProducts"] = max(0, int(i.get("deepProducts") if i.get("deepProducts") is not None else 6))
    i["maxCatalogProducts"] = int(i.get("maxCatalogProducts") or 2500)
    i.setdefault("trackHistory", True)
    return i


def _split_url(u: str) -> tuple[str, str | None, str | None]:
    """https://x.com/collections/a/products/b -> (base, product_handle, collection_handle)."""
    p = urlparse(u if "://" in u else "https://" + u)
    path = unquote(p.path)
    ph = re.search(r"/products?/([^/?#]+)", path)   # Shopify /products/x, WooCommerce /product/x/
    ch = re.search(r"/(?:collections|product-category)/([^/?#]+)", path)
    return base_url(u), ph.group(1) if ph else None, ch.group(1) if ch and not ph else (ch.group(1) if ch else None)


# --------------------------------------------------------------- planning
async def plan_jobs(ctx: Context, inp: dict) -> tuple[dict[str, dict], list[dict]]:
    P = PL.get(inp.get("platform"))
    if hasattr(P, "plan_jobs"):      # marketplaces (Amazon…) plan by start URL, not by store domain
        return await P.plan_jobs(ctx, inp)
    jobs: dict[str, dict] = {}
    found: list[dict] = []

    def job(base, role, **kw):
        j = jobs.setdefault(base, {"base": base, "role": role, "focus": [], "collection": None, "keyword": None,
                                   "sources": []})
        if role == "mine":
            j["role"] = "mine"
        for k, v in kw.items():
            if k == "focus":
                j["focus"] += [h for h in v if h not in j["focus"]]
            elif v is not None:
                j[k] = v
        return j
    if inp.get("myStore"):
        job(base_url(inp["myStore"]), "mine")
    for s in inp["stores"]:
        b, ph, ch = _split_url(s)
        job(b, "competitor", focus=[ph] if ph else [], collection=ch)
    for u in inp["productUrls"]:
        b, ph, _ = _split_url(u)
        job(b, "competitor", focus=[ph] if ph else [])
    for u in inp["collectionUrls"]:
        b, _, ch = _split_url(u)
        job(b, "competitor", collection=ch)
    http = ctx.http
    for name in inp["brands"]:
        r = await DS.resolve_brand(http, name, ctx.search, check=P.is_store)
        found.append({"recordType": "discovery", "kind": "brand", **r})
        if r["store"]:
            job(r["store"], "brand")
    for kw in inp["keywords"]:
        r = await DS.stores_for_keyword(http, kw, ctx.search, int(inp.get("storesPerKeyword") or 5), check=P.is_store)
        found.append({"recordType": "discovery", "kind": "keyword", **r})
        for s in r["stores"]:
            job(s, "keyword_match", keyword=kw)
    for u in inp["sameProductUrls"]:
        b, ph, _ = _split_url(u)
        if not ph:
            found.append({"recordType": "discovery", "kind": "same_product", "input": u, "error": "not a product URL"})
            continue
        src = await P.product_json(http, b, (await _robots(http, b)), ph, [])
        job(b, "source", focus=[ph])
        if src:
            q = RS.search_terms(src)
            r = await DS.stores_for_keyword(http, q, ctx.search, int(inp.get("storesPerKeyword") or 5), check=P.is_store)
            found.append({"recordType": "discovery", "kind": "same_product", "input": u, "searchTerms": q, **r})
            for s in r["stores"]:
                if s != b:
                    job(s, "same_product_candidate", keyword=q, sources=[f"{b}|{ph}"])
    return jobs, found


async def _robots(http: Http, base: str):
    from .core.robots import Robots
    code, txt, _ = await http.get(base + "/robots.txt", accept="text/plain", tries=1)
    return Robots(txt if code == 200 else None, fetched=code == 200)


# ------------------------------------------------------------ store analysis
def _pre_score(p: dict, best: dict[str, int], home: set) -> float:
    m = p["_m"]
    s = 0.0
    r = best.get(p["handle"])
    if r:
        s += max(0, 60 - r)
    age = m.get("ageDaysSinceCreated")
    if age is not None:
        s += 25 if age <= 30 else 10 if age <= 90 else 0
    s += 5 if m.get("onSale") else 0
    s += 5 if r and m.get("variantsAvailable", 0) < m.get("variantsTotal", 0) else 0
    s += 8 if p["handle"] in home else 0
    return s


def _kw_match(p: dict, kw: str) -> bool:
    kt = tokens(kw)
    pt = tokens(f"{p.get('title')} {p.get('productType')} {' '.join(p.get('tags') or [])}")
    return bool(kt) and (kt <= pt or jaccard(kt, pt) >= 0.5 or len(kt & pt) >= max(2, len(kt) - 1))


async def analyze_store(ctx: Context, job: dict, inp: dict, now: datetime, budget: Budget) -> dict:
    t0 = time.monotonic()
    http, base = ctx.http, job["base"]
    budget_s = float(inp.get("maxSecondsPerStore") or 150)
    if hasattr(http, "deadline"):
        http.deadline[urlparse(base).netloc] = t0 + budget_s
        http.deadline["www." + urlparse(base).netloc] = t0 + budget_s
    opts = dict(inp, maxProductsPerStore=inp["maxCatalogProducts"], _job=job, _extras=ctx.extras, _log=ctx.log)
    P = PL.get(inp.get("platform"))
    st = await P.load_store(http, base, opts)
    base = st["base"]
    timings = {"catalog": round(time.monotonic() - t0, 1)}
    if hasattr(http, "deadline"):
        http.deadline[urlparse(base).netloc] = t0 + budget_s
    ctx.log(f"{base}: catalog {len(st['products'])} products in {timings['catalog']}s")
    if not st.get("supported", st.get("isShopify")):
        return {"error": {"recordType": "store_error", "input": job["base"], "store": base, "role": job["role"],
                          "status": f"not_{P.NAME}_or_unreachable", "productsStatus": st.get("productsStatus"),
                          "robotsSkipped": st["skipped"][:20]}}
    if budget.affordable(EV_STORE, 1) < 1:
        return {"error": {"recordType": "store_error", "input": job["base"], "store": base, "status": "budget_exhausted"}}
    budget.add(EV_STORE, 1)
    st["role"] = job["role"]
    ps = st["products"]
    for p in ps:
        p["_m"] = A.product_metrics(p, now)
    st["_discountShare"] = round(sum(1 for p in ps if p["_m"]["onSale"]) / len(ps), 3) if ps else None
    ranks: dict[str, dict[str, int]] = defaultdict(dict)
    st["_rankKinds"] = {r["collection"]: r["kind"] for r in st["rankings"]}
    st["_rankedCollections"] = set(st["_rankKinds"])
    for r in st["rankings"]:
        for i, h in enumerate(r["order"], 1):
            ranks[h][r["collection"]] = i
    sales = [r for r in st["rankings"] if r["kind"] == "store_sales_rank"] or st["rankings"]
    best_rank: dict[str, int] = {}
    for r in sales:
        for i, h in enumerate(r["order"], 1):
            best_rank[h] = min(best_rank.get(h, 10 ** 6), i)
    st["_bestRank"] = best_rank
    st["_complete"] = st["productsStatus"] not in ("robots_disallowed", "not_json") and 0 < len(ps) < inp["maxCatalogProducts"]
    by_h = {p["handle"]: p for p in ps}
    home = st["home"]
    home_order = home.get("homepageProductOrder") or []
    robots = st["_robots"]
    # ---- focus and selection
    focus = [h for h in job["focus"] if h]
    if job.get("collection"):
        hs = await P.collection_products(http, base, robots, job["collection"], max(inp["productsPerStore"] * 3, 60), st["skipped"])
        focus += [h for h in hs if h not in focus]
    for h in focus:
        if h not in by_h:
            extra = await P.product_json(http, base, robots, h, st["skipped"])
            if extra:
                extra["_m"] = A.product_metrics(extra, now)
                ps.append(extra)
                by_h[h] = extra
    pre = {p["handle"]: _pre_score(p, best_rank, set(home_order)) for p in ps}
    if focus:
        selected = [h for h in focus if h in by_h][: inp["productsPerStore"]]
    elif job.get("keyword"):
        selected = sorted((p["handle"] for p in ps if _kw_match(p, job["keyword"])), key=lambda h: -pre[h])[: inp["productsPerStore"]]
    else:
        selected = sorted(by_h, key=lambda h: (-pre[h], best_rank.get(h, 10 ** 6)))[: inp["productsPerStore"]]
    level = inp["level"]
    deep = selected if level == "deep" else selected[: inp["deepProducts"]] if level == "smart" else []
    if not getattr(P, "DEEP_PAGES", True):   # marketplaces: details come from the source Actor, no product pages to read
        deep = []
    # pages for deep products + a few best sellers for store-level signals when deep analysis is on
    page_handles = list(deep)
    if level != "quick":
        page_handles += [h for h in sorted(best_rank, key=best_rank.get)[:4] if h in by_h and h not in page_handles]
    timings["selection"] = round(time.monotonic() - t0, 1)
    await P.refine_products(http, base, robots, [by_h[h] for h in selected if h in by_h], st["skipped"])
    for h in selected:
        if h in by_h:
            by_h[h]["_m"] = A.product_metrics(by_h[h], now)
    htmls = await P.fetch_pages(http, base, robots, page_handles, st["skipped"],
                                urls={h: by_h[h].get("url") for h in page_handles if h in by_h})
    timings["productPages"] = round(time.monotonic() - t0, 1)
    st["_pages"] = {h: D.analyze_product_page(x) for h, x in htmls.items()}
    for h in deep:   # platforms with a reviews API add review texts the page itself may not render
        if h in st["_pages"] and h in by_h and not st["_pages"][h].get("reviewTexts"):
            st["_pages"][h]["reviewTexts"] = await P.review_texts(http, base, robots, by_h[h], st["skipped"])
    for h, pg in st["_pages"].items():
        units = (pg.get("liveStock") or {}).get("unitsExposed")
        if units is not None and h in by_h:
            by_h[h]["_liveUnits"] = units
    ratings = {h: pg["rating"] for h, pg in st["_pages"].items() if pg.get("rating")}
    for h, p in by_h.items():   # platforms whose catalogue carries ratings (WooCommerce) cover every product, not only deep ones
        if p.get("rating") and h not in ratings:
            ratings[h] = p["rating"]
    known = {a["name"] for a in home["apps"]}
    cat = {n: c for n, c, _ in APPS}
    page_apps = sorted({a for pg in st["_pages"].values() for a in pg.get("appsOnProductPage", [])} - known)
    home["apps"] = home["apps"] + [{"name": a, "category": cat.get(a), "seenOn": "product page"} for a in page_apps]
    # ---- economics and sourcing
    econ_a = {**D.DEFAULT_ECON, **getattr(P, "ECON_DEFAULTS", {}),
              **{k: float(v) for k, v in (inp.get("economics") or {}).items() if k in D.DEFAULT_ECON and v not in (None, "")}}
    econ_a.update({k: float(inp[k]) for k in ("reviewRatePctLow", "reviewRatePctHigh") if inp.get(k)})
    st["_econA"] = econ_a
    costs = inp.get("productCosts") or {}
    for p in ps:
        p["_src"] = D.sourcing(p, st["_pages"].get(p["handle"]))
        c = costs.get(p["handle"])
        p["_econ"] = D.economics(p["_m"]["priceMin"], econ_a, float(c) if c not in (None, "") else None)
    # ---- winning ads (optional; billed by the ads Actor in the customer's account)
    st["_adsByProduct"], ads_block = {}, None
    if ctx.fetch_ads and inp.get("adsIntelligence"):
        page_url = AD.facebook_page(st.get("_homeHtml", ""))
        target = page_url or AD.library_search_url((st.get("meta") or {}).get("name") or base.split("//")[1], inp.get("adsCountry", "ALL"))
        try:
            items = await ctx.fetch_ads(target, int(inp.get("maxAdsPerStore", 30)))
            ads = [a for a in (AD.normalize(i, now) for i in items) if a]
            wins = AD.winners(ads, float(inp.get("winnerMinDays", 14)))
            st["_adsByProduct"] = AD.per_product(ads)
            ads_block = {"source": "facebook_page" if page_url else "ad_library_keyword_search", "target": target,
                         "adsFound": len(ads), "activeAds": sum(1 for a in ads if a["isActive"]), "winningAds": wins[:15],
                         "formats": dict(Counter(a["format"] for a in ads if a["format"])),
                         "offersUsed": Counter(o for a in ads for o in (a["offers"] or [])).most_common(8)}
        except Exception as e:  # noqa: BLE001 - optional enrichment must not fail the store
            ads_block = {"error": f"{type(e).__name__}: {e}"[:200], "target": target}
    # ---- history / change detection
    key = "shop-" + re.sub(r"[^a-zA-Z0-9_-]", "-", base.replace("https://", ""))[:200]
    prev = await ctx.kv_get(key) if inp.get("trackHistory", True) else None
    state, events, hist = A.diff_store(prev, st, ranks, ratings, now, inp)
    st["_hist"], st["_state"], st["_prev"] = hist["products"], state, (prev if not hist["isFirstRun"] else None)
    vstates = {h: v.get("variants", {}) for h, v in state["products"].items()}
    for p in ps:
        p["_momentum"] = A.momentum(p, hist["products"].get(p["handle"], {}), now, st["_adsByProduct"].get(p["handle"]))
    # ---- store-level intelligence
    kpis = A.store_kpis(st, now)
    named = [c for c in st["collections"] if c.get("handle") not in ("all", "frontpage")]
    over_time = time.monotonic() - t0 > budget_s
    if over_time:
        st["skipped"].append({"path": "/collections/*", "rule": "skipped: store time budget reached (rate limits)"})
    members, scanned = ({}, 0) if over_time else await P.collection_members(http, base, robots, named, int(inp.get("leakScanCollections") or 20), st["skipped"])
    leaks = SG.leak_radar(ps, members, len(named), scanned, home_order, now)
    timings["leakScan"] = round(time.monotonic() - t0, 1)
    blogs = []
    for bh in (home.get("blogs") or [])[: 0 if over_time else 1]:
        b = await P.blog_feed(http, base, robots, bh, st["skipped"])
        if b:
            blogs.append(b)
    apps = home.get("apps") or []
    trust = trust_score(ps, st["_pages"], apps, kpis, vstates, events)
    tm = SG.time_machine(ps, now)
    intl = RS.footprint(st.get("meta"), home, apps)
    now_s = now.isoformat()
    events += RS.expansion_events((prev or {}).get("intl") if not hist["isFirstRun"] else None, intl, now_s)
    prev_leaks = set((prev or {}).get("leaks") or [])
    if not hist["isFirstRun"]:
        events += [{"type": "leak_detected", "handle": x["handle"], "title": x["title"], "url": x["url"], "detectedAt": now_s,
                    "confidence": x["confidence"]} for x in leaks["items"] if x["handle"] not in prev_leaks and x["confidence"] != "low"]
    stealable = SG.stealable_demand(ps, ranks, vstates, now)
    snapshots = list((prev or {}).get("snapshots") or []) if not hist["isFirstRun"] else []
    health = SY.store_health(kpis, tm, snapshots, trust, now)
    if snapshots and snapshots[-1].get("healthScore") is not None and snapshots[-1]["healthScore"] - health["score"] >= 10:
        events.append({"type": "health_dropped", "before": snapshots[-1]["healthScore"], "after": health["score"], "detectedAt": now_s})
    forecast = {"nextLaunch": SG.next_launch(ps, now),
                "nextSale": SG.next_sale(state.get("discountShareHistory"), now, st["_discountShare"])}
    marketing = RS.marketing_audit(home, blogs, ps, st["_pages"], now)
    titles = {p["handle"]: p.get("title") for p in ps}
    pvs = SY.pushed_vs_selling(home_order, best_rank, titles, st["_adsByProduct"])
    store_texts = [t for pg in st["_pages"].values() for t in pg.get("reviewTexts") or []]
    for e in events:
        e.setdefault("store", base)
        if e.get("handle") in best_rank:
            e["salesRank"] = best_rank[e["handle"]]
    st.update({"_selected": selected, "_deep": set(deep), "_events": events, "_ranks": ranks, "_vstates": vstates,
               "_leaks": leaks, "_stealable": stealable, "_ratings": ratings, "_key": key})
    meta = st.get("meta") or {}
    best = next((r for r in st["rankings"] if r["kind"] == "store_sales_rank" and r["collection"] == "all"),
                next((r for r in st["rankings"] if r["kind"] == "store_sales_rank"), next(iter(st["rankings"]), None)))
    top = []
    if best:
        for i, h in enumerate(best["order"][:20], 1):
            p = by_h.get(h)
            if p:
                top.append({"rank": i, "handle": h, "title": p["title"], "priceMin": p["_m"]["priceMin"], "onSale": p["_m"]["onSale"],
                            "soldOut": p["_m"]["soldOut"], "reviews": (ratings.get(h) or {}).get("reviews"), "url": p["url"]})
    hits = [{"handle": p["handle"], "title": p["title"], "createdAt": p.get("createdAt"), "bestRank": best_rank[p["handle"]]}
            for p in ps if p["handle"] in best_rank and (p["_m"]["ageDaysSinceCreated"] or 999) <= 30 and best_rank[p["handle"]] <= 20]
    hot = sorted((p for p in ps if p["_momentum"]["score"] >= 20), key=lambda p: -p["_momentum"]["score"])[:10]
    summary = {
        "recordType": "store_summary", "platform": P.NAME, "input": job["base"], "store": base, "status": "ok", "role": job["role"],
        "storeName": meta.get("name"), "myshopifyDomain": meta.get("myshopify_domain"), "country": meta.get("country"),
        "analysisLevel": level,
        "technology": {"theme": home.get("theme"), "apps": apps, "appsByCategory": dict(Counter(a["category"] for a in apps)),
                       "adPixels": home.get("pixels"), "runsPriceTests": any(a["category"] == "price_testing" for a in apps),
                       "runsAbTests": any(a["category"] == "ab_testing" for a in apps),
                       "bnpl": sorted({a["name"] for a in apps if a["category"] == "bnpl"} |
                                      ({"Shop Pay Installments"} if meta.get("offers_shop_pay_installments") else set())),
                       "storefrontCurrency": home.get("currency"), "locale": home.get("locale")},
        "freeShippingThreshold": home.get("freeShippingThreshold"),
        "bestSellers": {"source": best["kind"] if best else None, "collection": best["collection"] if best else None,
                        "evidence": best.get("sortEvidence") if best else None,
                        "explanation": {"store_sales_rank": "the platform's own sales order (see evidence)",
                                        "merchant_bestseller_list": "a collection the store itself labels as best sellers (merchant's order)"}
                        .get(best["kind"]) if best else "no ranking available without robots-disallowed sort URLs", "top": top},
        "rankedCollections": [{"collection": r["collection"], "title": r["title"], "kind": r["kind"], "products": len(r["order"])}
                              for r in st["rankings"]],
        "newHits": hits, "hotProducts": [{"handle": p["handle"], "title": p["title"], **p["_momentum"]} for p in hot],
        "reviewLeaders": sorted(({"handle": h, "title": by_h[h]["title"], **r} for h, r in ratings.items() if h in by_h),
                                key=lambda r: -r["reviews"])[:10],
        "kpis": kpis, "trust": trust, "health": health, "leakRadar": leaks, "stealableDemand": stealable,
        "forecast": forecast, "timeMachine": tm, "marketing": marketing, "international": intl,
        "complaints": RS.complaints(store_texts), "pushedVsSelling": pvs,
        "sourcingMix": dict(Counter(p["_src"]["likelySource"] for p in ps)),
        "unitEconomics": {"assumptions": econ_a, "bestSellers": [{"handle": t["handle"], "title": t["title"],
                                                                  **(by_h[t["handle"]]["_econ"] or {})} for t in top[:10]]},
        "winningAds": ads_block,
        "productPageTactics": dict(Counter(k for pg in st["_pages"].values() for k in pg.get("tactics", {}))),
        "changesSinceLastRun": None if hist["isFirstRun"] else dict(Counter(e["type"] for e in events)),
        "isFirstRun": hist["isFirstRun"], "trackingSince": hist["trackingSince"],
        "coverage": {"productsStatus": st["productsStatus"], "collectionsStatus": st["collectionsStatus"],
                     "catalogComplete": st["_complete"], "productsInCatalog": len(ps), "robotsTxtFound": st["robots"]["fetched"],
                     "skippedByRobotsTxt": st["skipped"][:25], "productPagesChecked": len(st["_pages"]),
                     "collectionsScannedForLeaks": scanned, "timingsSeconds": timings,
                     "rateLimitedByStore": (getattr(http, "limited", {}) or {}).get(base.split("//")[1], 0)},
        "receipt": {"fetchedAt": now_s, "source": base, "seconds": round(time.monotonic() - t0, 2), "engine": __version__},
    }
    if job.get("keyword"):
        summary["matchedKeyword"] = job["keyword"]
    st["_summary"] = summary
    state.update({"intl": intl, "leaks": [x["handle"] for x in leaks["items"]],
                  "snapshots": (snapshots + [SY.snapshot(summary, now_s)])[-60:]})
    if inp.get("trackHistory", True):
        await ctx.kv_set(key, state)
    return {"st": st}


# ---------------------------------------------------------- product records
def product_record(st: dict, p: dict, now: datetime, inp: dict, extra: dict) -> dict:
    m, h = p["_m"], p["handle"]
    hp = st["_hist"].get(h, {})
    vstate = st["_vstates"].get(h, {})
    page = st["_pages"].get(h)
    deep = h in st["_deep"]
    rec = {"recordType": "product", "analysisLevel": "deep" if deep else "quick", "store": st["base"],
           "storeName": (st.get("meta") or {}).get("name"), "storeRole": st["role"], "handle": h, "title": p["title"],
           "url": p["url"], "vendor": p.get("vendor"), "productType": p.get("productType"), "tags": p.get("tags"),
           "createdAt": p.get("createdAt"), "publishedAt": p.get("publishedAt"), "image": p.get("image"),
           "currency": (st.get("meta") or {}).get("currency"), **m,
           "salesRank": st["_bestRank"].get(h), "ranks": hp.get("ranks"), "momentum": p["_momentum"],
           "opportunity": extra.get("opportunity"), "storesSellingIt": extra.get("storesSelling", 1),
           "trendOrigin": extra.get("trendOrigin"), "priceWar": extra.get("priceWar"),
           "discountFlags": A.discount_flags(p, vstate, now), "availability": D.availability_index(m, page),
           "sourcing": p["_src"], "supplierRadar": RS.supplier_radar(p, p["_src"], m["priceMin"],
                                                                     (inp.get("productCosts") or {}).get(h)),
           "economics": p["_econ"],
           "demandEstimate": D.demand_estimate(hp.get("reviewVelocityPerDay"), m["priceMin"], st["_econA"]),
           "salesVelocity": SG.sales_velocity(hp.get("inventoryHistory"), now),
           "stealableDemand": next((d for d in st["_stealable"] if d["handle"] == h), None),
           "leakSignals": next((x for x in st["_leaks"]["items"] if x["handle"] == h), None),
           "firstSeenAt": hp.get("firstSeenAt"), "isNewSinceLastRun": hp.get("isNewSinceLastRun"),
           "changes": [e for e in st["_events"] if e.get("handle") == h][:20] or None, "fetchedAt": now.isoformat(),
           "variants": [dict(v, saleSince=(vstate.get(str(v["id"])) or {}).get("saleSince")) for v in p["variants"]]}
    if hp.get("reviews"):   # catalogues with ratings (WooCommerce, Amazon) give every product its review data
        rec.update({"reviews": hp.get("reviews"), "reviewVelocityPerDay": hp.get("reviewVelocityPerDay")})
    if deep and page:
        rec.update({"reviews": hp.get("reviews"), "reviewVelocityPerDay": hp.get("reviewVelocityPerDay"),
                    "pageTactics": page.get("tactics"), "deliveryPromise": page.get("deliveryPromise"),
                    "statedOrigin": page.get("statedOrigin"), "liveStock": page.get("liveStock"),
                    "appsOnPage": page.get("appsOnProductPage"), "complaints": RS.complaints(page.get("reviewTexts") or []),
                    "pageGrade": RS.grade_page(page, p), "ads": st["_adsByProduct"].get(h)})
    if inp.get("includeDescriptions"):
        rec["description"] = p.get("bodyText")
    if p.get("platformData"):
        rec["platformData"] = p["platformData"]
    return rec


# ---------------------------------------------------------------------- run
async def run(inp: dict, ctx: Context) -> dict:
    now = ctx.now or datetime.now(timezone.utc)
    inp = normalize_input(inp)
    BR.use(inp.get("platform"))
    budget = Budget(inp.get("maxBudgetUsd"))
    t0 = time.monotonic()
    jobs, discovery = await plan_jobs(ctx, inp)
    if discovery:
        await ctx.push(discovery, None)
    sem = asyncio.Semaphore(int(inp.get("storeConcurrency") or 3))
    results: dict[str, dict] = {}

    async def one(j):
        async with sem:
            try:
                results[j["base"]] = await analyze_store(ctx, j, inp, now, budget)
            except Exception as e:  # noqa: BLE001 - one failing store must not stop the others
                results[j["base"]] = {"error": {"recordType": "store_error", "input": j["base"], "status": "failed",
                                                "error": f"{type(e).__name__}: {e}"[:300]}}
            r = results.get(j["base"]) or {}
            tm = ((r.get("st") or {}).get("_summary") or {}).get("coverage", {}).get("timingsSeconds")
            ctx.log(f"analysed {j['base']} {tm or (r.get('error') or {}).get('status')} http={ctx.http.stats() if hasattr(ctx.http, 'stats') else ''}")
    await asyncio.gather(*(one(j) for j in jobs.values()))
    target = inp.get("findCompetitorsOf")
    if target:
        tb = base_url(target)
        if tb not in results:
            await one({"base": tb, "role": "mine", "focus": [], "collection": None, "keyword": None, "sources": []})
        tst = (results.get(tb) or {}).get("st")
        if tst:
            comp = await DS.competitors_of(ctx.http, tb, tst["products"], ctx.search, int(inp.get("competitorsToFind") or 5),
                                           check=PL.get(inp.get("platform")).is_store)
            discovery.append({"recordType": "discovery", "kind": "competitors", "store": tb, **comp})
            await ctx.push([discovery[-1]], None)
            await asyncio.gather(*(one({"base": c, "role": "competitor", "focus": [], "collection": None, "keyword": None,
                                        "sources": []}) for c in comp["competitors"] if c not in results))
    stores = [r["st"] for r in results.values() if r.get("st")]
    errors = [r["error"] for r in results.values() if r.get("error")]
    # ---- cross-store intelligence
    extra: dict[tuple, dict] = defaultdict(dict)
    groups: list[dict] = []
    mine = next((s for s in stores if s["role"] == "mine"), None)
    # two stores, or one marketplace market with several sellers
    if len(stores) >= 2 or any(p.get("sellerKey") for s in stores for p in s["products"][:50]):
        seeds = {(s["base"], h) for s in stores for h in s["_selected"]}
        if mine:
            seeds |= {(mine["base"], p["handle"]) for p in mine["products"][:300]}
        groups = MK.match_products(stores, seeds=seeds)
        histories = {f"{s['base']}|{h}": hp.get("priceHistory") for s in stores for h, hp in s["_hist"].items()}
        cost_pct = D.DEFAULT_ECON["productCostPct"]
        for g in groups:
            g["trendOrigin"] = MK.trend_origin(g, now)
            g["priceWar"] = MK.price_war(g, histories, cost_pct)
            mine_in = bool(mine) and any(r["store"] == mine["base"] for r in g["products"])
            for r in g["products"]:
                k = (r["store"], r["handle"])
                extra[k]["storesSelling"] = max(extra[k].get("storesSelling", 1), g["stores"])
                if g["trendOrigin"]:
                    extra[k]["trendOrigin"] = {kk: g["trendOrigin"][kk] for kk in ("originStore", "originSeller", "originDate", "stage", "storesSelling")}
                if g["priceWar"]:
                    extra[k]["priceWar"] = True
                if mine_in:
                    extra[k]["inMyCatalog"] = True
            if g["priceWar"]:
                owner = next((s for s in stores if s["base"] == g["products"][0]["store"]), stores[0])
                owner["_events"].append({"type": "price_war_detected", "store": owner["base"], "title": g["products"][0]["title"],
                                         "handle": g["products"][0]["handle"], "stores": g["stores"],
                                         "rounds": g["priceWar"]["rounds"], "detectedAt": now.isoformat()})
    for s in stores:  # opportunities need cross-store counts
        stealable_h = {d["handle"] for d in s["_stealable"]}
        ok_trust = (s["_summary"]["trust"] or {}).get("score", 0) >= 55
        rows = []
        for h in s["_selected"]:
            p = next(p for p in s["products"] if p["handle"] == h)
            k = (s["base"], h)
            extra[k]["opportunity"] = SY.opportunity(p, extra[k].get("storesSelling", 1), h in stealable_h, ok_trust)
            rows.append({"handle": h, "title": p["title"], "url": p["url"], "priceMin": p["_m"]["priceMin"],
                         "score": extra[k]["opportunity"]["score"], "storesSellingIt": extra[k].get("storesSelling", 1),
                         "drivers": extra[k]["opportunity"]["drivers"]})
        s["_summary"]["opportunities"] = sorted(rows, key=lambda r: -r["score"])[:10]
        for e in s["_events"]:
            if extra.get((s["base"], e.get("handle")), {}).get("inMyCatalog"):
                e["inMyCatalog"] = True
    if mine and len(stores) >= 2:
        comps = [s for s in stores if s is not mine]
        gaps = MK.catalog_gaps(mine, comps, groups)
        my_pages = [RS.grade_page(pg, next((p for p in mine["products"] if p["handle"] == h), {})) for h, pg in mine["_pages"].items()]
        their = [RS.grade_page(pg, next((p for p in c["products"] if p["handle"] == h), {})) for c in comps for h, pg in c["_pages"].items()]
        gaps.update(RS.compare_pages([g for g in my_pages if g], [g for g in their if g]) or {})
        mine["_summary"]["myStoreGaps"] = gaps
    for s in stores:
        hero = []
        for t in (s["_summary"]["bestSellers"]["top"] or [])[:10]:
            p = next((p for p in s["products"] if p["handle"] == t["handle"]), None)
            if p:
                hero.append({"handle": p["handle"], "title": p["title"], "priceMin": p["_m"]["priceMin"],
                             "likelySource": p["_src"]["likelySource"],
                             "supplierRadar": RS.supplier_radar(p, p["_src"], p["_m"]["priceMin"])["links"],
                             "breakEvenRoas": (p["_econ"] or {}).get("breakEvenRoas")})
        s["_summary"]["strategyBlueprint"] = SY.blueprint(s["_summary"], hero)
        s["_summary"]["actions"] = SY.actions(s["_summary"])
    # ---- outputs: summaries (store fee), products (quick/deep), free records
    pushed = Counter()
    for s in stores:
        n = await ctx.push([s["_summary"]], EV_STORE)
        pushed[EV_STORE] += n
        first = s["_summary"]["isFirstRun"]
        changed = {e.get("handle") for e in s["_events"] if e.get("handle")}
        out_h = list(s["_selected"])
        if not first:  # monitoring: charge only for products that changed (or are new)
            new = [e["handle"] for e in s["_events"] if e.get("type") == "new_product"]
            out_h = [h for h in dict.fromkeys(out_h + new) if h in changed][: inp["productsPerStore"]]
        by_h = {p["handle"]: p for p in s["products"]}
        for ev_name, hs in ((EV_DEEP, [h for h in out_h if h in s["_deep"]]), (EV_QUICK, [h for h in out_h if h not in s["_deep"]])):
            hs = hs[: budget.affordable(ev_name, len(hs))]
            recs = [product_record(s, by_h[h], now, inp, extra[(s["base"], h)]) for h in hs if h in by_h]
            if recs:
                n = await ctx.push(recs, ev_name)
                budget.add(ev_name, n)
                pushed[ev_name] += n
        s["_summary"]["productsDelivered"] = {"deep": pushed[EV_DEEP], "quick": pushed[EV_QUICK]}
        if s["_events"] and inp.get("emitChangeEvents", True):
            await ctx.push([dict(e, recordType="change_event") for e in s["_events"]], None)
    if errors:
        await ctx.push(errors, None)
    free = []
    if groups:
        free += groups[:500]
        free.append(MK.comparison([s["_summary"] for s in stores]))
    for u in inp["sameProductUrls"]:
        b, ph, _ = _split_url(u)
        mine_groups = [g for g in groups if any(r["store"] == b and r["handle"] == ph for r in g["products"])]
        free.append({"recordType": "same_product_result", "input": u,
                     "matches": [r for g in mine_groups for r in g["products"] if not (r["store"] == b and r["handle"] == ph)],
                     "storesSearched": [s["base"] for s in stores if s["base"] != b]})
    if free:
        await ctx.push(free, None)
    # ---- alerts
    rules, rule_problems = AL.build_rules(inp.get("alertTemplates"), inp.get("alertRules"))
    all_events = [e for s in stores for e in s["_events"]]
    fired = AL.select(rules, all_events) if rules else []
    dest = {k: inp.get(k) for k in ("webhookUrl", "slackWebhookUrl", "discordWebhookUrl", "telegramBotToken", "telegramChatId")}
    dest["email"] = inp.get("alertEmail")
    delivery = await AL.deliver(fired, dest, ctx.send_email) if fired else []
    # ---- ask mode, optional LLM, reports
    summaries = [s["_summary"] for s in stores]
    ans = answer(inp["question"], summaries, {}) if inp.get("question") else None
    if inp.get("llmApiKey") and inp.get("llmModel"):
        ctxdata = RP.agent_summary(summaries, groups, ans)
        nar = await llm_narrative(inp.get("llmProvider") or "openai", inp["llmApiKey"], inp["llmModel"], inp.get("question"), ctxdata)
        if ans is not None:
            ans["narrative"] = nar
        else:
            ans = {"question": None, "narrative": nar}
    files = {}
    if ctx.save_file:
        files["report"] = await ctx.save_file("REPORT", RP.html_report(summaries, groups, now.isoformat()), "text/html")
        files["agentSummary"] = await ctx.save_file("AGENT_SUMMARY", RP.agent_summary(summaries, groups, ans), "application/json")
        if ans:
            files["answer"] = await ctx.save_file("ANSWER", ans, "application/json")
    report = {"engine": __version__, "startedAt": now.isoformat(), "seconds": round(time.monotonic() - t0, 2),
              "http": ctx.http.stats() if hasattr(ctx.http, "stats") else None,
              "storesRequested": len(jobs), "storesAnalysed": len(stores), "storeErrors": len(errors),
              "level": inp["level"], "billing": budget.receipt(), "pushed": dict(pushed),
              "alerts": {"rules": len(rules), "fired": len(fired), "delivery": delivery, "problems": rule_problems},
              "files": files, "answer": ans}
    if ctx.save_file:
        await ctx.save_file("RUN_REPORT", report, "application/json")
    return report
