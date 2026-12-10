"""Deep product intelligence: product-page tactics and live stock signals,
sourcing signals, unit economics (break-even ROAS / max CPA) and demand
estimates. Every value carries its evidence or its stated assumption."""
from __future__ import annotations

import json
import re

from ..core.tech import detect_apps
from ..core.text import extract_rating, strip_html

# ------------------------------------------------------------ product page
TACTICS = {
    "urgency_countdown": r"(countdown|offer ends in|sale ends in|ends in\s*\d|hurry[,!]?\s|limited[- ]time offer)",
    "scarcity_low_stock": r"(only\s+\d+\s+(?:left|remaining|in stock)|low stock|almost (?:gone|sold out)|selling fast|few left)",
    "social_proof_live": r"(\d+\s+(?:people|others|customers)\s+(?:are\s+)?(?:viewing|looking|bought|purchased)|"
                         r"\d+\s+sold in (?:the )?last)",
    "bundle_or_quantity_break": r"(buy\s+\d+\s*(?:,\s*)?get|bundle\s*(?:&|and)\s*save|bogo|\bbuy more,? save|quantity (?:break|discount)|"
                                r"\d+\s*(?:pack|pcs)\s*[-–]\s*save|volume discount)",
    "free_gift": r"(free gift|gift with purchase|\bgwp\b)",
    "guarantee": r"(money[- ]back guarantee|\d+[- ]day (?:money[- ]back|returns?|guarantee|risk[- ]free|trial)|risk[- ]free)",
    "subscription_offer": r"(selling_plan|subscribe\s*(?:&|and)\s*save|subscription)",
    "bnpl_messaging": r"(afterpay|klarna|affirm|sezzle|shop pay installments|4 interest[- ]free (?:payments|installments))",
    "size_guide": r"(size (?:chart|guide)|fit guide|find your size)",
    "product_video": r"(<video\b|youtube\.com/embed|player\.vimeo\.com|\"media_type\"\s*:\s*\"(?:video|external_video)\")",
}
_TACTIC_RX = {k: re.compile(v, re.I) for k, v in TACTICS.items()}
DELIVERY = re.compile(r"((?:ships|dispatched|delivered|delivery|arrives?|shipping)\s+(?:in|within|takes)?\s*(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})"
                      r"\s*(?:business\s+|working\s+)?days)", re.I)
MADE_IN = re.compile(r"\b(?i:made|crafted|manufactured|produced|designed and made)\s+(?i:in)\s+(?:the\s+)?([A-Z][a-zA-Z]+(?:\s[A-Z][a-zA-Z]+)?)")
INV_QTY = re.compile(r"\"inventory_quantity\"\s*:\s*(-?\d+)")


def analyze_product_page(html: str) -> dict:
    if not html:
        return {}
    text = strip_html(html)[:60000]
    out = {"rating": extract_rating(html), "tactics": {}, "appsOnProductPage": [], "deliveryPromise": None,
           "statedOrigin": None, "liveStock": None}
    for k, rx in _TACTIC_RX.items():
        m = rx.search(html if k in ("subscription_offer", "product_video") else text)
        if m:
            src = html if k in ("subscription_offer", "product_video") else text
            out["tactics"][k] = src[max(0, m.start() - 30):m.end() + 30].replace("\n", " ")[:120]
    out["appsOnProductPage"] = sorted(a["name"] for a in detect_apps(html))
    d = DELIVERY.search(text)
    if d:
        out["deliveryPromise"] = {"minDays": int(d.group(2)), "maxDays": int(d.group(3)), "evidence": d.group(1)[:100]}
    mo = MADE_IN.search(text)
    if mo:
        out["statedOrigin"] = {"country": mo.group(1), "evidence": mo.group(0)}
    qty = [int(x) for x in INV_QTY.findall(html)]
    left = re.search(r"only\s+(\d+)\s+(?:left|remaining|in stock)", text, re.I)
    if qty:
        out["liveStock"] = {"unitsExposed": sum(q for q in qty if q > 0), "variantsWithQty": len(qty),
                            "source": "inventory_quantity in page data"}
    elif left:
        out["liveStock"] = {"unitsLeftMessage": int(left.group(1)), "source": "low-stock message on page"}
    out["reviewTexts"] = review_texts(html)
    out["quality"] = page_quality(html, text)
    return out


JDGM_REV = re.compile(r"(<div[^>]+class=['\"](?:[^'\"]*\s)?jdgm-rev(?=[\s'\"])[^>]*>.*?)"
                      r"(?=<div[^>]+class=['\"](?:[^'\"]*\s)?jdgm-rev(?=[\s'\"])|$)", re.S | re.I)


def review_texts(html: str, limit: int = 60) -> list[dict]:
    """Public review bodies that the storefront renders server-side (Judge.me widget, schema.org Review)."""
    out = []
    for blk in JDGM_REV.findall(html)[:limit]:
        body = re.search(r"jdgm-rev__body[^>]*>(.*?)</div>", blk, re.S | re.I)
        rating = re.search(r"data-score=['\"](\d)['\"]", blk)
        if body:
            out.append({"rating": int(rating.group(1)) if rating else None, "text": strip_html(body.group(1))[:600]})
    if len(out) < limit:
        for blockj in re.findall(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", html, re.S | re.I):
            try:
                data = json.loads(blockj.strip())
            except ValueError:
                continue
            items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
            for it in items:
                for r in (it.get("review") or []) if isinstance(it, dict) else []:
                    if not isinstance(r, dict):
                        continue
                    body = r.get("reviewBody") or r.get("description")
                    rr = r.get("reviewRating") if isinstance(r.get("reviewRating"), dict) else {}
                    try:
                        score = int(float(rr.get("ratingValue"))) if rr.get("ratingValue") is not None else None
                    except (TypeError, ValueError):
                        score = None
                    if body:
                        out.append({"rating": score, "text": strip_html(str(body))[:600]})
    return out[:limit]


def page_quality(html: str, text: str) -> dict:
    """Raw facts the page grader scores (structure, media, trust and SEO)."""
    imgs = re.findall(r"<img\b[^>]*>", html, re.I)
    with_alt = sum(1 for i in imgs if re.search(r"alt=['\"][^'\"]{3,}['\"]", i))
    desc = re.search(r"<meta[^>]+name=['\"]description['\"][^>]+content=['\"]([^'\"]*)", html, re.I)
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    return {"hasProductSchema": bool(re.search(r"\"@type\"\s*:\s*\"Product\"", html)),
            "metaDescriptionLength": len(desc.group(1)) if desc else 0,
            "titleLength": len(strip_html(title.group(1))) if title else 0,
            "imagesOnPage": len(imgs), "imageAltCoverage": round(with_alt / len(imgs), 2) if imgs else None,
            "bulletPoints": len(re.findall(r"<li\b", html, re.I)),
            "faq": bool(re.search(r"\b(faq|frequently asked)\b", text, re.I)),
            "trustBadges": bool(re.search(r"(secure checkout|ssl|trusted|trust badge|guaranteed safe)", text, re.I)),
            "shippingInfo": bool(re.search(r"(free shipping|ships? (?:in|within)|delivery|dispatch)", text, re.I)),
            "returnsInfo": bool(re.search(r"(return|exchange|refund)", text, re.I)),
            "noindex": bool(re.search(r"<meta[^>]+name=['\"]robots['\"][^>]+noindex", html, re.I)),
            "wordCount": len(text.split())}


# ---------------------------------------------------------------- sourcing
SUPPLIER_VENDORS = {"zendrop": "zendrop", "cjdropshipping": "cj_dropshipping", "cj dropshipping": "cj_dropshipping",
                    "dsers": "aliexpress_dropship", "aliexpress": "aliexpress_dropship", "spocket": "spocket",
                    "printful": "print_on_demand", "printify": "print_on_demand", "gelato": "print_on_demand",
                    "teelaunch": "print_on_demand", "gooten": "print_on_demand", "spod": "print_on_demand",
                    "syncee": "dropship_marketplace", "autods": "aliexpress_dropship", "modalyst": "dropship_marketplace",
                    "doba": "dropship_marketplace", "faire": "wholesale_marketplace", "temu": "temu"}
IMG_SIGNS = [("aliexpress_dropship", re.compile(r"^(?:[SH][0-9a-f]{30,34}[a-z0-9]?|HTB1\w{20,}|U[0-9a-f]{30,})", re.I)),
             ("china_wholesale_1688", re.compile(r"O1CN01\w{10,}|^TB[12]\w{15,}", re.I)),
             ("print_on_demand", re.compile(r"(mockup|printful|printify|gelato|unisex[-_]heavy[-_]blend|bella[-_]canvas)", re.I)),
             ("cj_dropshipping", re.compile(r"(cjdropshipping|^cj[-_]?\w{6,})", re.I))]
SKU_SIGNS = [("cj_dropshipping", re.compile(r"^CJ[A-Z]{2,4}\d{6,}", re.I)),
             ("aliexpress_dropship", re.compile(r"^\d{2,3}:\d{3,}(#[^;]+)?(;\d+:\d+)*$|^\d{14,}$")),
             ("print_on_demand", re.compile(r"^(PF|PRINTIFY|GLT)[-_]", re.I))]
COPY_SIGN = re.compile(r"(due to the (?:light and screen|different (?:monitor|display))|please allow \d+-\d+ ?(?:cm|mm)|"
                       r"package includ(?:ed|es)\s*:|100% brand new|manual measurement|asian size)", re.I)
LONG_SHIP = re.compile(r"(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*(?:business\s+|working\s+)?days", re.I)


def sourcing(p: dict, page: dict | None = None) -> dict:
    sig, score = [], {}

    def add(src, w, why):
        sig.append({"source": src, "signal": why})
        score[src] = score.get(src, 0) + w

    v = (p.get("vendor") or "").lower()
    for k, src in SUPPLIER_VENDORS.items():
        if k in v:
            add(src, 3, f"vendor field is '{p.get('vendor')}'")
    for n in p.get("imageNames", [])[:4]:
        for src, rx in IMG_SIGNS:
            if rx.search(n):
                add(src, 2, f"image file name '{n[:40]}'")
                break
    for var in p.get("variants", [])[:3]:
        sku = (var.get("sku") or "").strip()
        for src, rx in SKU_SIGNS:
            if sku and rx.search(sku):
                add(src, 2, f"SKU '{sku[:30]}'")
                break
    body = p.get("bodyText") or ""
    m = COPY_SIGN.search(body)
    if m:
        add("aliexpress_dropship", 2, f"supplier-style copy: '{m.group(0)}'")
    longest = max((int(b) for _, b in LONG_SHIP.findall(body)), default=0)
    if page and page.get("deliveryPromise"):
        longest = max(longest, page["deliveryPromise"]["maxDays"])
    if longest >= 12:
        add("overseas_fulfilment", 1, f"delivery promise up to {longest} days")
    stated = (page or {}).get("statedOrigin")
    if not score:
        return {"likelySource": "own_brand_or_unknown", "confidence": "low", "signals": [], "statedOrigin": stated}
    best = max(score, key=score.get)
    conf = "high" if score[best] >= 4 else "medium" if score[best] >= 2 else "low"
    return {"likelySource": best, "confidence": conf, "signals": sig[:6], "statedOrigin": stated,
            "note": "signals from public data (vendor, file names, SKU, copy, delivery promise), not proof"}


# --------------------------------------------------------------- economics
DEFAULT_ECON = {"productCostPct": 30.0, "shippingCostPerOrder": 5.0, "paymentFeePct": 2.9, "paymentFeeFixed": 0.30,
                "returnRatePct": 5.0, "targetProfitPct": 15.0, "unitsPerOrder": 1.0}


def economics(price: float | None, a: dict, unit_cost: float | None = None) -> dict | None:
    if not price:
        return None
    upo = a.get("unitsPerOrder") or 1.0
    revenue = price * upo
    cogs = (unit_cost if unit_cost is not None else price * a["productCostPct"] / 100) * upo
    fees = revenue * a["paymentFeePct"] / 100 + a["paymentFeeFixed"]
    returns = revenue * a["returnRatePct"] / 100
    contrib = revenue - cogs - a["shippingCostPerOrder"] - fees - returns
    target = contrib - revenue * a["targetProfitPct"] / 100
    return {"orderValue": round(revenue, 2), "unitCost": round(cogs / upo, 2),
            "unitCostSource": "your product cost" if unit_cost is not None else f"{a['productCostPct']}% of price (assumption)",
            "contributionPerOrder": round(contrib, 2), "contributionMarginPct": round(contrib / revenue * 100, 1),
            "maxCpaToBreakEven": round(contrib, 2) if contrib > 0 else 0.0,
            "breakEvenRoas": round(revenue / contrib, 2) if contrib > 0 else None,
            "maxCpaForTargetProfit": round(target, 2) if target > 0 else 0.0,
            "targetRoas": round(revenue / target, 2) if target > 0 else None,
            "viable": contrib > 0}


def demand_estimate(review_velocity: float | None, price: float | None, a: dict) -> dict | None:
    if not review_velocity or review_velocity <= 0:
        return None
    lo_rate, hi_rate = a.get("reviewRatePctHigh", 3.0) / 100, a.get("reviewRatePctLow", 1.0) / 100
    lo, hi = review_velocity / lo_rate, review_velocity / hi_rate
    out = {"ordersPerDay": [round(lo, 1), round(hi, 1)],
           "assumption": f"{a.get('reviewRatePctLow', 1.0)}–{a.get('reviewRatePctHigh', 3.0)}% of buyers leave a review"}
    if price:
        out["revenuePerDay"] = [round(lo * price), round(hi * price)]
    return out


def availability_index(m: dict, page: dict | None) -> dict:
    share = m.get("availableShare")
    idx = round((share or 0) * 100)
    low = (page or {}).get("liveStock")
    level = "sold_out" if m.get("soldOut") else "low" if idx < 40 or (low and (low.get("unitsLeftMessage") or 99) <= 5) \
        else "partial" if idx < 100 else "full"
    return {"index": idx, "level": level, "variantsAvailable": m.get("variantsAvailable"),
            "variantsTotal": m.get("variantsTotal"), "liveStock": low}
