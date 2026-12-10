"""TikTok Shop intelligence layer over pro100chok/tiktok-shop-scraper-usage (no cookies; run in the customer's account).
Real sales signal from TikTok itself: each product's lifetime "sold" count, and TikTok's best-seller search order (US)."""
from __future__ import annotations

import re
from urllib.parse import quote_plus, urlparse

from .. import marketplace as MP

NAME, LABEL, DOMAIN = "tiktok_shop", "TikTok Shop", "tiktok."
SOURCE_ACTOR = "pro100chok/tiktok-shop-scraper-usage"
REGIONS = ("us", "sg", "my", "th", "vn", "ph")
# TikTok Shop US referral fee ~8% (assumption, editable)
ECON_DEFAULTS = {"paymentFeePct": 8.0, "paymentFeeFixed": 0.0, "shippingCostPerOrder": 5.0, "productCostPct": 30.0}


def classify(raw: str, inp: dict):
    if not raw:
        return None, "empty input"
    if "tiktok." not in raw.lower():
        return (None, "not a TikTok Shop URL") if ("/" in raw or re.search(r"\.[a-z]{2,}$", raw)) else ("keyword", raw)
    u = urlparse(raw if "://" in raw else "https://" + raw)
    p = u.path.lower()
    if re.search(r"/(view/)?product/\d+|/pdp/", p):
        return "product", raw
    if "/store/" in p:
        return "shop", raw
    if "/c/" in p or "category" in p:
        return "category", raw
    return None, "unrecognised TikTok Shop URL: use a product, category or store URL, or put the idea in `keywords`"


def _region(opts):
    r = (opts.get("marketRegion") or "us").lower()
    return r if r in REGIONS else "us"


def market_key(kind, value, inp):
    if kind == "keyword":
        return f"https://www.tiktok.com/shop/s/{quote_plus(value)}?region={_region(inp)}"
    return "https://www.tiktok.com/shop#tracked" if kind == "product" else value


def run_input(kind, values, per, opts):
    reg = _region(opts)
    base = {"region": reg, "maxItems": per * len(values)}
    if kind == "keyword":
        return {**base, "scrapeType": "search", "searchKeywords": values, "maxItems": min(199, per) * len(values),
                "sortBy": "best_sellers" if reg == "us" else "relevance"}
    if kind == "product":
        return {**base, "scrapeType": "product", "productUrls": values, "maxItems": len(values)}
    if kind == "shop":
        return {**base, "scrapeType": "store", "storeUrls": values}
    return {**base, "scrapeType": "category", "categoryUrls": values}


def max_rows(kind, values, per, opts):
    return len(values) if kind == "product" else per * len(values)


def _first(r, *keys):
    for k in keys:
        if r.get(k) not in (None, "", []):
            return r[k]
    return None


def products(rows, kind, opts):
    out = []
    for i, r in enumerate(rows):
        pid = _first(r, "productId", "product_id", "id")
        if not pid or not _first(r, "title", "productName", "name"):
            continue                              # store / creator summary rows
        price = MP.num(_first(r, "currentPrice", "price", "salePrice"))
        full = MP.num(_first(r, "originalPrice", "listPrice"))
        sold = MP.num(_first(r, "salesVolume", "soldCount", "sold", "totalSold"))
        imgs = _first(r, "imageUrls", "images") or []
        imgs = imgs if isinstance(imgs, list) else [imgs]
        cat = _first(r, "categoryPath", "category")
        cat = cat[-1] if isinstance(cat, list) and cat else (cat.split(">")[-1].strip() if isinstance(cat, str) else None)
        pd = {"productId": str(pid), "soldCount": int(sold) if sold is not None else None,
              "seller": _first(r, "sellerName", "shopName"), "sellerId": _first(r, "sellerId", "shopId"),
              "searchRank": _first(r, "searchRank"), "region": _first(r, "storefront", "region"),
              "discountPercent": r.get("discountPercent"), "listPosition": i + 1}
        out.append(MP.product(pid=pid, title=_first(r, "title", "productName", "name"),
                              url=_first(r, "productUrl", "url") or f"https://www.tiktok.com/view/product/{pid}", price=price,
                              compare=full, vendor=pd["seller"], ptype=cat or r.get("query"), tags=r.get("tags") or [],
                              images=[i if isinstance(i, str) else (i or {}).get("url") for i in imgs],
                              body=str(_first(r, "description", "title") or ""), rating=MP.num(r.get("rating")),
                              reviews=MP.num(_first(r, "reviewCount", "reviews")), seller=pd["seller"], platform_data=pd))
    return out


def rankings(prods, kind, opts):
    depth = int(opts.get("maxRankDepth") or 100)
    sold = sorted((p for p in prods if p["platformData"].get("soldCount")), key=lambda p: -p["platformData"]["soldCount"])
    by_pos = sorted(prods, key=lambda p: MP.num(p["platformData"].get("searchRank")) or p["platformData"]["listPosition"])
    best_sort = kind == "keyword" and _region(opts) == "us"
    return [MP.ranking("units-sold", "Most units sold", [p["handle"] for p in sold], "store_sales_rank",
                       "TikTok Shop's own 'sold' count on each product", depth),
            MP.ranking("search", "Best sellers search" if best_sort else "Search results", [p["handle"] for p in by_pos],
                       "marketplace_search_rank", "TikTok Shop search sorted by best sellers" if best_sort
                       else "TikTok Shop search position", depth)]


def currency(rows, opts):
    return next((r.get("currency") for r in rows if r.get("currency")), None)


MP.install(globals())
