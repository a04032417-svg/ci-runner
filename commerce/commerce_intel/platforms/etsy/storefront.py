"""Etsy intelligence layer over yumitori/etsy-listings-scraper (no proxy needed, run in the customer's account).
Real demand signals from Etsy itself: "in N carts", "bought in the last 24 hours", stock quantity, shop sales."""
from __future__ import annotations

import math
import re
from urllib.parse import parse_qs, quote_plus, urlparse

from .. import marketplace as MP

NAME, LABEL, DOMAIN = "etsy", "Etsy", "etsy."
SOURCE_ACTOR = "yumitori/etsy-listings-scraper"
# Etsy: 6.5% transaction fee + ~3% + $0.25 payment processing + $0.20 listing fee (assumptions, editable)
ECON_DEFAULTS = {"paymentFeePct": 9.5, "paymentFeeFixed": 0.45, "shippingCostPerOrder": 5.0, "productCostPct": 30.0}


def classify(raw: str, inp: dict):
    if not raw:
        return None, "empty input"
    if "etsy." not in raw.lower():
        return (None, "not an Etsy URL") if ("/" in raw or re.search(r"\.[a-z]{2,}$", raw)) else ("keyword", raw)
    u = urlparse(raw if "://" in raw else "https://" + raw)
    q = parse_qs(u.query).get("q")
    if q:
        return "keyword", q[0]
    m = re.search(r"/c/([^?#]+)", u.path)
    if m:
        return "keyword", m.group(1).strip("/").split("/")[-1].replace("-", " ")
    return None, "the Etsy source reads searches: put the product idea in `keywords` (shop and listing URLs are not supported)"


def market_key(kind, value, inp):
    return f"https://www.etsy.com/search?q={quote_plus(value)}"


def run_input(kind, values, per, opts):
    return {"queries": values[:50], "maxPages": max(1, min(30, math.ceil(per / 36))), "maxResults": per * len(values),
            "sort": opts.get("etsySort") or "score", "country": (opts.get("marketRegion") or "US").upper(),
            "includeAds": True, "includeInDemand": bool(opts.get("etsyBoughtLast24h", True)), "dedupeAcrossQueries": True}


def max_rows(kind, values, per, opts):
    return per * len(values)


def products(rows, kind, opts):
    out = []
    for i, r in enumerate(rows):
        price, full = MP.num(r.get("discountedPrice")), MP.num(r.get("price"))
        if not price:
            price, full = full, None
        pd = {k: r.get(k) for k in ("listingId", "inCartCount", "boughtLast24h", "quantity", "isScarce", "lastSaleDate",
                                     "shopName", "shopUrl", "shopRating", "shopRatingCount", "shopSales", "shopSince",
                                     "sellerLocation", "isBestseller", "isStarSeller", "isTopRated", "isHandmade", "isDigital",
                                     "isCustomizable", "isPersonalizable", "isMadeToOrder", "isFreeShipping", "minProcessingDays",
                                     "maxProcessingDays", "runningAds", "adSlot", "discountPct", "isShopWideSale")}
        pd["listPosition"] = i + 1
        out.append(MP.product(pid=r.get("listingId") or r.get("listingUrl"), title=r.get("title"), url=r.get("listingUrl"),
                              price=price, compare=full, available=(r.get("quantity") is None or MP.num(r.get("quantity")) != 0),
                              vendor=r.get("shopName"), ptype=r.get("sourceQuery"), created=MP.iso(r.get("createDate")),
                              images=[r.get("image")], body=r.get("title") or "", seller=r.get("shopName"), platform_data=pd,
                              live_units=MP.num(r.get("quantity")) if r.get("quantity") is not None else None))
    return out


def rankings(prods, kind, opts):
    depth = int(opts.get("maxRankDepth") or 100)
    pd = {p["handle"]: p["platformData"] for p in prods}
    bought = sorted((h for h in pd if (MP.num(pd[h].get("boughtLast24h")) or 0) > 0),
                    key=lambda h: (-(MP.num(pd[h].get("boughtLast24h")) or 0), -(MP.num(pd[h].get("inCartCount")) or 0)))
    carts = sorted((h for h in pd if (MP.num(pd[h].get("inCartCount")) or 0) > 0), key=lambda h: -(MP.num(pd[h]["inCartCount"]) or 0))
    return [MP.ranking("bought-24h", "Bought in the last 24 hours", bought, "store_sales_rank",
                       "Etsy shows how many people bought each listing in the last 24 hours", depth),
            MP.ranking("in-carts", "In shoppers' carts now", carts, "marketplace_demand_rank",
                       "Etsy shows how many shoppers have each listing in their cart", depth),
            MP.ranking("search", "Search results", [p["handle"] for p in prods], "marketplace_search_rank",
                       "Etsy search position (relevance and ads mixed)", depth)]


def currency(rows, opts):
    return next((r.get("currencyCode") for r in rows if r.get("currencyCode")), None)


MP.install(globals())
