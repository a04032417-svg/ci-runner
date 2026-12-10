"""eBay intelligence layer over caffein.dev/ebay-sold-listings (run in the customer's account).
Works from completed sales: every row is a real sale, so units sold, sell-through price and the sellers who move
volume are measured, not estimated. Listings of the same product (eBay product id or title) are grouped."""
from __future__ import annotations

import re
import statistics
from collections import Counter
from urllib.parse import parse_qs, quote_plus, urlparse

from .. import marketplace as MP

NAME, LABEL, DOMAIN = "ebay", "eBay", "ebay."
SOURCE_ACTOR = "caffein.dev/ebay-sold-listings"
SITES = ("ebay.com", "ebay.co.uk", "ebay.de", "ebay.fr", "ebay.it", "ebay.es", "ebay.ca", "ebay.com.au")
CURRENCY = {"ebay.com": "USD", "ebay.co.uk": "GBP", "ebay.de": "EUR", "ebay.fr": "EUR", "ebay.it": "EUR", "ebay.es": "EUR",
            "ebay.ca": "CAD", "ebay.com.au": "AUD"}
# eBay final value fee ~13.25% of the total + $0.40 per order (most categories; assumption, editable)
ECON_DEFAULTS = {"paymentFeePct": 13.25, "paymentFeeFixed": 0.4, "shippingCostPerOrder": 5.0, "productCostPct": 30.0}
STOP = {"new", "used", "free", "shipping", "the", "and", "for", "with", "of", "a", "an", "in", "fast", "lot", "brand", "nib", "nwt"}


def _site(opts):
    s = (opts.get("marketRegion") or "ebay.com").lower().replace("www.", "")
    return s if s in SITES else "ebay.com"


def classify(raw: str, inp: dict):
    if not raw:
        return None, "empty input"
    if re.fullmatch(r"\d{9,14}", raw):
        return "product", raw
    if "ebay." not in raw.lower():
        return (None, "not an eBay URL") if ("/" in raw or re.search(r"\.[a-z]{2,}$", raw)) else ("keyword", raw)
    u = urlparse(raw if "://" in raw else "https://" + raw)
    m = re.search(r"/itm/(?:[^/]+/)?(\d{9,14})", u.path)
    if m:
        return "product", m.group(1)
    q = parse_qs(u.query).get("_nkw")
    if q:
        return "keyword", q[0]
    m = re.search(r"/(?:str|usr)/([^/?#]+)", u.path)
    if m:
        return "shop", m.group(1)
    return None, "unrecognised eBay URL: use a search, item or seller URL, or put the idea in `keywords`"


def market_key(kind, value, inp):
    site = _site(inp)
    if kind == "keyword":
        return f"https://www.{site}/sch/i.html?_nkw={quote_plus(value)}&LH_Sold=1"
    if kind == "shop":
        return f"https://www.{site}/usr/{value}"
    return f"https://www.{site}/#tracked"


def _rows(opts):
    return max(20, min(int(opts.get("ebayMaxSales") or 100), 1000))


def run_input(kind, values, per, opts):
    base = {"ebaySite": _site(opts), "daysToScrape": max(1, min(90, int(opts.get("ebayDays") or 30)))}
    if kind == "product":
        return {**base, "itemUrls": values[:1000]}
    if kind == "shop":
        return {**base, "seller": values[0], "count": _rows(opts), "sortOrder": "endedRecently"}
    return {**base, "keywords": values[:6], "count": _rows(opts), "sortOrder": "endedRecently"}


def max_rows(kind, values, per, opts):
    return len(values) if kind == "product" else _rows(opts) * max(1, len(values))


def _key(r) -> str:
    if r.get("epid"):
        return f"epid-{r['epid']}"
    words = [w for w in re.findall(r"[a-z0-9]+", (r.get("title") or "").lower()) if w not in STOP][:7]
    return "t-" + MP.sha(" ".join(sorted(words)))[:12] if words else ""


def products(rows, kind, opts):
    days = max(1, min(90, int(opts.get("ebayDays") or 30)))
    if kind == "product":                          # item-details records
        out = []
        for r in rows:
            seller = r.get("seller") if isinstance(r.get("seller"), dict) else {}
            imgs = r.get("images") or []
            out.append(MP.product(pid=r.get("itemId") or r.get("id") or r.get("url"), title=r.get("title"), url=r.get("url"),
                                  price=MP.num(r.get("price")), available=r.get("listingStatus") not in ("sold", "ended_unsold"),
                                  vendor=seller.get("username"), ptype=(r.get("categoryPath") or "").split(">")[-1].strip() or None,
                                  images=imgs if isinstance(imgs, list) else [imgs],
                                  platform_data={"listingStatus": r.get("listingStatus"), "quantitySold": r.get("quantitySold"),
                                                 "bidCount": r.get("bidCount"), "sellerItemsSold": seller.get("itemsSold"),
                                                 "sellerFeedbackPercent": seller.get("feedbackPercent"), "endedDate": r.get("endedDate")}))
        return out
    groups: dict[str, list[dict]] = {}
    for r in rows:
        k = _key(r)
        if k:
            groups.setdefault(k, []).append(r)
    out = []
    for k, rs in groups.items():
        prices = [p for p in (MP.num(r.get("soldPrice")) for r in rs) if p]
        if not prices:
            continue
        title = Counter(r.get("title") for r in rs if r.get("title")).most_common(1)[0][0]
        sellers = Counter(r.get("sellerUsername") for r in rs if r.get("sellerUsername"))
        ended = sorted(r.get("endedAt") for r in rs if r.get("endedAt"))
        n = len(rs)
        pd = {"unitsSold": n, "windowDays": days, "soldPerDay": round(n / days, 2), "priceMedian": round(statistics.median(prices), 2),
              "priceMin": min(prices), "priceMax": max(prices), "sellers": len(sellers),
              "topSellers": [{"seller": s, "sales": c} for s, c in sellers.most_common(3)],
              "firstSaleInWindow": ended[0] if ended else None, "lastSale": ended[-1] if ended else None,
              "bestOfferShare": round(sum(1 for r in rs if r.get("isBestOfferAccepted")) / n, 2),
              "auctionShare": round(sum(1 for r in rs if "auction" in str(r.get("listingType") or r.get("buyingFormat") or "").lower()) / n, 2),
              "condition": Counter(r.get("condition") for r in rs if r.get("condition")).most_common(1)[0][0]
              if any(r.get("condition") for r in rs) else None, "epid": rs[0].get("epid"),
              "itemIds": [r.get("itemId") for r in rs[:10]]}
        cat = Counter(r.get("category") for r in rs if r.get("category")).most_common(1)
        out.append(MP.product(pid=k, title=title, url=rs[0].get("url"), price=pd["priceMedian"],
                              vendor=sellers.most_common(1)[0][0] if sellers else None, ptype=cat[0][0] if cat else None,
                              images=[rs[0].get("fullResThumbnailUrl") or rs[0].get("thumbnailUrl")], body=title, platform_data=pd))
    return out


def rankings(prods, kind, opts):
    depth = int(opts.get("maxRankDepth") or 100)
    if kind == "product":
        return [MP.ranking("tracked", "Tracked items", [p["handle"] for p in prods], "marketplace_search_rank", "your list", depth)]
    by_units = sorted(prods, key=lambda p: (-p["platformData"]["unitsSold"], -p["platformData"]["priceMedian"]))
    days = max(1, min(90, int(opts.get("ebayDays") or 30)))
    return [MP.ranking("units-sold", f"Most units sold (last {days} days)", [p["handle"] for p in by_units], "store_sales_rank",
                       f"completed eBay sales in the last {days} days, counted per product", depth)]


def currency(rows, opts):
    return CURRENCY.get(_site(opts)) or next((r.get("soldCurrency") for r in rows if r.get("soldCurrency")), None)


MP.install(globals())
