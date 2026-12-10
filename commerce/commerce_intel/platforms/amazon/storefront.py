"""Amazon intelligence layer: runs a ready Apify Store Actor (junglee/amazon-crawler) in the customer's own account,
then turns its rows into the same normalized products and store bundle as the storefront adapters, so every
intelligence module (momentum, supplier radar, economics, trend origin, price wars, alerts…) works unchanged.

A "store" here is a market: one Amazon search, category or Best Sellers URL, or a list of product URLs/ASINs.
Sales ranking comes from Amazon itself: the Best Sellers list order and each product's Best Sellers Rank (BSR)."""
from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import quote_plus, urlparse

from ...core.robots import Robots
from ...core.text import sha, strip_html
from ..shopify.storefront import analyze_homepage as _empty_home

NAME = "amazon"
LABEL = "Amazon"
SOURCE_ACTOR = "junglee/amazon-crawler"
DEEP_PAGES = False   # every row already carries full product details (charged as product-quick)
ASIN = re.compile(r"(?:/dp/|/gp/product/|/product/|^)([A-Z0-9]{10})(?:[/?]|$)")
BESTSELLER_URL = re.compile(r"/(?:gp/bestsellers|zgbs|Best-Sellers|gp/new-releases|gp/movers-and-shakers)", re.I)
RANK_TEXT = re.compile(r"#?\s*([\d,.]+)\s+in\s+([^(#\n]+)", re.I)
BOUGHT = re.compile(r"([\d.,]+)\s*([kK])?\+?\s*bought", re.I)
DATE_FORMATS = ("%B %d, %Y", "%d %B %Y", "%b %d, %Y", "%d %b. %Y", "%d %b %Y", "%Y-%m-%d", "%d.%m.%Y")
# Amazon sellers pay a referral fee (~15% in most categories) and, with FBA, a per-unit fulfilment fee.
# Both are assumptions the customer can override in `economics`.
CURRENCY = {"amazon.com": "USD", "amazon.co.uk": "GBP", "amazon.de": "EUR", "amazon.fr": "EUR", "amazon.it": "EUR",
            "amazon.es": "EUR", "amazon.nl": "EUR", "amazon.com.be": "EUR", "amazon.ie": "EUR", "amazon.ca": "CAD",
            "amazon.com.au": "AUD", "amazon.co.jp": "JPY", "amazon.in": "INR", "amazon.com.mx": "MXN", "amazon.com.br": "BRL",
            "amazon.se": "SEK", "amazon.pl": "PLN", "amazon.com.tr": "TRY", "amazon.ae": "AED", "amazon.sa": "SAR",
            "amazon.sg": "SGD", "amazon.eg": "EGP"}
ECON_DEFAULTS = {"paymentFeePct": 15.0, "paymentFeeFixed": 0.0, "shippingCostPerOrder": 4.5, "productCostPct": 25.0}


def _domain(inp: dict) -> str:
    d = (inp.get("amazonDomain") or "amazon.com").strip().lower().replace("https://", "").replace("www.", "").strip("/")
    return d if d.startswith("amazon.") else "amazon.com"


def _is_amazon(u: str) -> bool:
    return "amazon." in (urlparse(u if "://" in u else "https://" + u).netloc or "")


def _num(v) -> float | None:
    if isinstance(v, dict):
        v = v.get("value") if "value" in v else v.get("amount")
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        m = re.search(r"\d[\d.,]*", v)
        if m:
            t = m.group(0)
            t = t.replace(",", "") if t.count(",") and (t.rfind(",") < t.rfind(".") or len(t.split(",")[-1]) == 3) else t.replace(".", "").replace(",", ".")
            try:
                return float(t)
            except ValueError:
                return None
    return None


def _date(v) -> str | None:
    if not v or not isinstance(v, str):
        return None
    v = v.strip().strip("‎‏")
    for f in DATE_FORMATS:
        try:
            return datetime.strptime(v, f).strftime("%Y-%m-%dT00:00:00Z")
        except ValueError:
            pass
    return None


def _attr(p: dict, *names: str):
    """Value of a product detail by label, wherever the source Actor put it."""
    low = [n.lower() for n in names]
    for k in names:
        if p.get(k) not in (None, "", []):
            return p[k]
    for key in ("attributes", "productDetails", "productOverview", "details", "manufacturerAttributes"):
        block = p.get(key)
        if isinstance(block, dict):
            for k, v in block.items():
                if str(k).strip().lower() in low:
                    return v
        if isinstance(block, list):
            for row in block:
                if isinstance(row, dict):
                    k = row.get("key") or row.get("name") or row.get("label")
                    if str(k or "").strip().lower() in low:
                        return row.get("value")
    return None


def bsr(p: dict) -> list[dict]:
    """Best Sellers Rank, normalized to [{rank, category}] from list, dict or text forms."""
    raw = p.get("bestsellerRanks") or p.get("bestSellersRank") or p.get("salesRank") or _attr(p, "Best Sellers Rank")
    out = []
    if isinstance(raw, list):
        for r in raw:
            if isinstance(r, dict):
                rank = _num(r.get("rank"))
                cat = r.get("category") or r.get("categoryName") or r.get("name")
                if rank and cat:
                    out.append({"rank": int(rank), "category": strip_html(str(cat)).strip()})
            elif isinstance(r, str):
                out += bsr({"bestsellerRanks": r})
    elif isinstance(raw, str):
        for m in RANK_TEXT.finditer(raw):
            n = _num(m.group(1))
            if n:
                out.append({"rank": int(n), "category": m.group(2).strip(" .")})
    return out


def bought_past_month(p: dict) -> int | None:
    v = p.get("monthlyPurchaseVolume") or p.get("boughtInPastMonth") or p.get("boughtPastMonth") or p.get("socialProofingText")
    if isinstance(v, (int, float)):
        return int(v)
    m = BOUGHT.search(str(v or ""))
    if not m:
        return None
    n = _num(m.group(1)) or 0
    return int(n * (1000 if m.group(2) else 1))


def norm_product(p: dict, base: str) -> dict:
    asin = p.get("asin") or (ASIN.search(p.get("url") or "") or [None, None])[1]
    price = _num(p.get("price"))
    lst = _num(p.get("listPrice") or p.get("retailPrice"))
    compare = lst if lst and price and lst > price else None
    crumbs = p.get("breadCrumbs") or p.get("breadcrumbs") or ""
    crumbs = [c.strip() for c in (crumbs if isinstance(crumbs, list) else re.split(r"\s*[›>]\s*", crumbs)) if c and c.strip()]
    imgs = p.get("highResolutionImages") or p.get("galleryThumbnails") or p.get("images") or []
    imgs = [i if isinstance(i, str) else (i or {}).get("url") or (i or {}).get("src") for i in imgs]
    imgs = [i for i in imgs if i] or ([p["thumbnailImage"]] if p.get("thumbnailImage") else [])
    created = _date(_attr(p, "dateFirstAvailable", "Date First Available", "Date first listed on Amazon"))
    feats = p.get("features") or []
    body = " ".join([strip_html(p.get("description") or "")] + [strip_html(f) for f in feats if isinstance(f, str)])
    stock_txt = str(p.get("inStockText") or "")
    m_units = re.search(r"only\s+(\d+)\s+left", stock_txt, re.I)
    seller = p.get("seller") if isinstance(p.get("seller"), dict) else {}
    variants = [{"id": asin, "title": "Default", "sku": asin, "options": [], "price": price, "compareAt": compare,
                 "available": p.get("inStock") if p.get("inStock") is not None else bool(price), "grams": None}]
    vattrs = p.get("variantAttributes") or []
    out = {"id": asin, "handle": asin, "title": strip_html(p.get("title") or ""), "vendor": p.get("brand") or None,
           "productType": crumbs[-1] if crumbs else None, "tags": crumbs[:-1][:10], "createdAt": created, "publishedAt": created,
           "updatedAt": None, "url": p.get("url") or f"{base}/dp/{asin}", "image": imgs[0] if imgs else None,
           "imageCount": len(imgs), "imageNames": [i.rsplit("/", 1)[-1].split("?")[0] for i in imgs[:4]],
           "images": [{"src": i, "createdAt": None, "alt": None} for i in imgs[:12]],
           "options": [a.get("key") or a.get("name") for a in vattrs if isinstance(a, dict)][:4],
           "variants": variants, "bodyHash": sha(body), "bodyText": body[:3000],
           "rating": {"rating": _num(p.get("stars")) or 0, "reviews": int(_num(p.get("reviewsCount")) or 0), "source": "amazon"}
           if p.get("reviewsCount") else None,
           "platformData": {"asin": asin, "bestSellersRank": bsr(p), "boughtPastMonth": bought_past_month(p),
                            "seller": {k: seller.get(k) for k in ("name", "id", "averageRating", "reviewsCount")} if seller else None,
                            "soldByAmazon": bool(re.search(r"amazon", str(seller.get("name") or ""), re.I)) if seller else None,
                            "variantAsins": len(p.get("variantAsins") or []), "delivery": p.get("delivery") or p.get("fastestDelivery"),
                            "starsBreakdown": p.get("starsBreakdown"), "answeredQuestions": p.get("answeredQuestions"),
                            "sponsored": p.get("isSponsored") or p.get("sponsored"), "amazonChoice": p.get("isAmazonChoice"),
                            "listPosition": p.get("_pos")}}
    out["sellerKey"] = str(seller.get("name") or p.get("brand") or "").strip().lower() or None
    if m_units:
        out["_liveUnits"] = int(m_units.group(1))
    return out


# ------------------------------------------------------------------ planning (one job per market)
def _search_url(domain: str, q: str) -> str:
    return f"https://www.{domain}/s?k={quote_plus(q)}"


async def plan_jobs(ctx, inp: dict) -> tuple[dict[str, dict], list[dict]]:
    dom = _domain(inp)
    jobs: dict[str, dict] = {}
    notes: list[dict] = []

    def job(key, role, urls, keyword=None):
        # Amazon already matched the keyword, so the engine must not filter the results again: keep it as a label only
        j = jobs.setdefault(key, {"base": key, "role": role, "focus": [], "collection": None, "keyword": None,
                                  "label": keyword, "sources": [], "startUrls": []})
        if role == "mine":
            j["role"] = "mine"
        j["startUrls"] += [u for u in urls if u not in j["startUrls"]]
        return j

    product_urls = []
    for raw in inp.get("stores", []) + inp.get("collectionUrls", []):
        u = raw if "://" in raw else "https://" + raw
        if not _is_amazon(u):
            notes.append({"recordType": "discovery", "kind": "input", "input": raw, "error": "not an Amazon URL"})
        elif ASIN.search(urlparse(u).path or ""):
            product_urls.append(u)
        else:
            job(u, "competitor", [u])
    for raw in inp.get("productUrls", []) + inp.get("sameProductUrls", []):
        u = raw.strip()
        if re.fullmatch(r"[A-Z0-9]{10}", u):
            u = f"https://www.{dom}/dp/{u}"
        product_urls.append(u if "://" in u else "https://" + u)
    if product_urls:
        job(f"https://www.{dom}/#products", "competitor", product_urls)
    for kw in inp.get("keywords", []):
        job(_search_url(dom, kw), "keyword_match", [_search_url(dom, kw)], keyword=kw)
    for b in inp.get("brands", []):
        job(_search_url(dom, b), "brand", [_search_url(dom, b)], keyword=b)
    if inp.get("myStore"):
        m = inp["myStore"]
        u = m if _is_amazon(m) else _search_url(dom, m)
        job(u if "://" in u else "https://" + u, "mine", [u if "://" in u else "https://" + u])
    if inp.get("findCompetitorsOf"):
        notes.append({"recordType": "discovery", "kind": "competitors", "input": inp["findCompetitorsOf"],
                      "note": "on Amazon, put the product keyword in `keywords`: every seller ranking for it is a competitor"})
        inp["findCompetitorsOf"] = None
    return jobs, notes


# ------------------------------------------------------------------ the store bundle
def _empty(st: dict) -> dict:
    home = _empty_home("")
    home.pop("isShopify", None)
    home.pop("shopifyEvidence", None)
    home.update({"homepageProductOrder": [], "blogs": None})
    st.update({"home": home, "_homeHtml": "", "collections": [], "collectionsStatus": "n/a", "rankings": [], "products": []})
    return st


async def is_store(http, base: str) -> bool:
    return _is_amazon(base)


async def load_store(http, raw: str, opts: dict) -> dict:
    job = opts.get("_job") or {}
    starts = job.get("startUrls") or [raw]
    st = _empty({"input": raw, "base": raw, "skipped": [], "platform": NAME, "robots": {"fetched": False, "rules": 0},
                 "_robots": Robots(None, fetched=False)})
    call = (opts.get("_extras") or {}).get("call_actor")
    if not call:
        st.update(supported=False, productsStatus="needs_apify_runtime")
        return st
    per_url = max(5, min(int(opts.get("productsPerStore") or 20) * 2, int(opts.get("maxCatalogProducts") or 100), 200))
    run_input = {"categoryOrProductUrls": [{"url": u} for u in starts], "maxItemsPerStartUrl": per_url,
                 "scrapeProductDetails": True, "maxOffers": 0, "scrapeSellers": False}
    if opts.get("amazonLanguage"):
        run_input["language"] = opts["amazonLanguage"]
    try:
        rows = await call(SOURCE_ACTOR, run_input, per_url * len(starts), int(opts.get("amazonTimeoutSecs") or 600),
                          float(opts.get("amazonMaxUsd") or 1.0))
    except Exception as e:   # noqa: BLE001 - reported to the customer as a store error
        st.update(supported=False, productsStatus=f"source_actor_failed: {str(e)[:200]}")
        return st
    good = [r for r in rows if isinstance(r, dict) and not r.get("error") and (r.get("asin") or r.get("url"))]
    seen, prods = set(), []
    for i, r in enumerate(good):
        r["_pos"] = i + 1
        p = norm_product(r, f"https://www.{urlparse(starts[0]).netloc.replace('www.', '')}")
        if p["handle"] and p["handle"] not in seen:
            seen.add(p["handle"])
            prods.append(p)
    st["products"] = prods
    st["supported"] = bool(prods)
    st["productsStatus"] = 200 if prods else "no_products"
    host = urlparse(starts[0]).netloc.lower().replace("www.", "")
    sym = next((r["price"].get("currency") for r in good if isinstance(r.get("price"), dict) and r["price"].get("currency")), None)
    cur = CURRENCY.get(host) or sym          # the source gives a symbol ("$"); the marketplace gives the ISO code
    label = job.get("label") or (urlparse(raw).path.strip("/").split("/")[0] if "#products" not in raw else "tracked products")
    st["meta"] = {"name": f"Amazon · {label}", "currency": cur, "platform": NAME, "sourceActor": SOURCE_ACTOR}
    st["home"]["currency"] = cur
    depth = int(opts.get("maxRankDepth") or 100)
    order = [p["handle"] for p in prods]
    is_best = any(BESTSELLER_URL.search(u) for u in starts)
    by_cat: dict[str, list[tuple[int, str]]] = {}
    for p in prods:
        for r in p["platformData"]["bestSellersRank"]:
            by_cat.setdefault(r["category"], []).append((r["rank"], p["handle"]))
    for cat in sorted(by_cat, key=lambda c: -len(by_cat[c]))[: int(opts.get("maxRankedCollections") or 6)]:
        ranked = sorted(by_cat[cat])
        st["rankings"].append({"collection": re.sub(r"[^a-z0-9]+", "-", cat.lower()).strip("-"), "title": cat,
                               "kind": "store_sales_rank", "defaultSort": "best_sellers_rank",
                               "sortEvidence": "Amazon Best Sellers Rank on each product page", "order": [h for _, h in ranked][:depth],
                               "bsr": {h: r for r, h in ranked}})
    # real sales ranks (BSR) lead; the list position follows
    if order and "#products" not in raw:
        st["rankings"].append({"collection": "list", "title": "Best Sellers list" if is_best else "Search results",
                               "kind": "store_sales_rank" if is_best else "marketplace_search_rank",
                               "defaultSort": "bestsellers" if is_best else "relevance",
                               "sortEvidence": "Amazon Best Sellers list order (updated hourly by Amazon)" if is_best
                               else "Amazon search result position (relevance, sales and ads mixed)", "order": order[:depth]})
    st["collections"] = [{"handle": r["collection"], "title": r["title"], "productsCount": len(r["order"])} for r in st["rankings"]]
    return st


# ------------------------------------------------------------------ the rest of the adapter interface
async def refine_products(http, base, robots, products, skipped) -> None:
    return None


async def product_json(http, base, robots, handle, skipped):
    return None


async def collection_products(http, base, robots, handle, limit, skipped) -> list[str]:
    return []


async def fetch_pages(http, base, robots, handles, skipped, urls=None) -> dict:
    return {}   # product details already come from the source Actor; Amazon pages are not fetched directly


async def collection_members(http, base, robots, collections, limit, skipped):
    return {}, 0


async def blog_feed(http, base, robots, handle, skipped):
    return None


async def review_texts(http, base, robots, product, skipped) -> list[dict]:
    return []
