"""Supplier radar, complaint mining, marketing & SEO audit, product-page grader and international footprint."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from statistics import median
from urllib.parse import quote, quote_plus

from ..core.text import STOP, clip
from .metrics import parse_dt

# --------------------------------------------------------------- supplier radar
NOISE = re.compile(r"\b(\d+\s?(?:pcs|pack|pc|ml|oz|cm|mm|in|inch|g|kg)|xs|s|m|l|xl|xxl|xxxl|\d+xl|size|new|hot|sale|"
                   r"free shipping|202\d|official|authentic|genuine)\b", re.I)
# typical supplier cost as a share of the retail price, by sourcing class (rule of thumb, shown as a range)
COST_SHARE = {"aliexpress_dropship": (0.15, 0.30), "china_wholesale_1688": (0.08, 0.20), "cj_dropshipping": (0.18, 0.32),
              "zendrop": (0.20, 0.35), "spocket": (0.30, 0.50), "print_on_demand": (0.35, 0.55), "temu": (0.15, 0.30),
              "dropship_marketplace": (0.30, 0.50), "wholesale_marketplace": (0.40, 0.55), "overseas_fulfilment": (0.15, 0.35)}


def search_terms(p: dict) -> str:
    title = NOISE.sub(" ", p.get("title") or "")
    vendor = (p.get("vendor") or "").lower()
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]{2,}", title) if w.lower() not in STOP and w.lower() != vendor]
    if p.get("productType") and len(words) < 3:
        words.append(p["productType"])
    return " ".join(words[:6]).strip() or (p.get("title") or "")[:60]


def supplier_radar(p: dict, src: dict | None, price: float | None, supplier_price: float | None = None) -> dict:
    q = search_terms(p)
    qp = quote_plus(q)
    img = p.get("image")
    links = {"aliexpress": f"https://www.aliexpress.com/wholesale?SearchText={qp}",
             "alibaba": f"https://www.alibaba.com/trade/search?SearchText={qp}",
             "1688": f"https://s.1688.com/selloffer/offer_search.htm?keywords={qp}",
             "temu": f"https://www.temu.com/search_result.html?search_key={qp}"}
    if img:
        iu = quote(img.split("?")[0], safe="")
        links.update({"googleLensByImage": f"https://lens.google.com/uploadbyurl?url={iu}",
                      "yandexByImage": f"https://yandex.com/images/search?rpt=imageview&url={iu}",
                      "bingVisualSearch": f"https://www.bing.com/images/search?view=detailv2&iss=sbi&q=imgurl:{iu}"})
    out = {"searchTerms": q, "links": links}
    cls = (src or {}).get("likelySource")
    if price and cls in COST_SHARE:
        lo, hi = COST_SHARE[cls]
        out["estimatedSupplierCost"] = {"low": round(price * lo, 2), "high": round(price * hi, 2), "basis": cls,
                                        "note": "rule-of-thumb range for this sourcing class; confirm with the links above"}
    if supplier_price and price:
        out["yourSupplierPrice"] = supplier_price
        out["grossMarkup"] = round(price / supplier_price, 2) if supplier_price else None
    return out


# ------------------------------------------------------------- complaint miner
THEMES = {
    "sizing": r"(runs? (?:small|large|big|tight)|too (?:small|big|tight|loose|short|long)|size (?:up|down)|sizing|doesn'?t fit|didn'?t fit|wrong size)",
    "quality": r"(cheap(?:ly)?(?: made)?|poor quality|bad quality|flimsy|fell apart|broke|broken|ripped|torn|defect|low quality)",
    "durability": r"(after (?:a|one|two|\d+) (?:day|week|month|wash)s?|wore out|faded|peel(?:ed|ing)|pilling|stopped working|lasted)",
    "shipping": r"(took (?:weeks|forever|a month)|never (?:arrived|received)|late delivery|slow shipping|shipping (?:was|took)|lost (?:package|in transit))",
    "not_as_pictured": r"(not as (?:pictured|described|shown)|looks? (?:nothing|different)|different (?:colou?r|than (?:the )?pictures?)|misleading)",
    "comfort": r"(uncomfortable|hurts?|painful|itch(?:y|es)|blisters?|stiff|scratchy)",
    "smell": r"(smell(?:s|ed)?|odou?r|chemical)",
    "value": r"(overpriced|not worth|waste of money|too expensive|rip[\s-]?off)",
    "service": r"(no (?:response|reply)|customer service|refund|never responded|scam|support was)",
    "packaging": r"(damaged (?:on arrival|box|package)|packaging|arrived (?:damaged|broken))",
}
PRAISE = {"comfort": r"(comfortable|comfy|soft|cozy)", "quality": r"(great quality|well made|high quality|sturdy|durable)",
          "fit": r"(true to size|fits perfectly|perfect fit)", "looks": r"(beautiful|gorgeous|looks great|stylish|cute)",
          "value": r"(worth (?:it|every)|great value|good price)", "shipping": r"(fast shipping|arrived quickly|quick delivery)"}
_T = {k: re.compile(v, re.I) for k, v in THEMES.items()}
_P = {k: re.compile(v, re.I) for k, v in PRAISE.items()}
FIX = {"sizing": "publish a precise size chart and fit notes (true to size / size up)",
       "quality": "upgrade materials or supplier and show close-up and stress-test photos",
       "durability": "choose a sturdier supplier variant and offer a longer guarantee",
       "shipping": "use faster fulfilment (local warehouse) and state real delivery times",
       "not_as_pictured": "use real, unedited product photos and customer photos",
       "comfort": "add padding/softer materials and describe the feel honestly",
       "smell": "air out stock or switch to a supplier with certified materials",
       "value": "add bundle value or reposition the price tier",
       "service": "promise and keep a fast response and refund policy",
       "packaging": "use protective packaging and mention it on the page"}


def complaints(texts: list[dict]) -> dict | None:
    if not texts:
        return None
    neg = [t for t in texts if (t.get("rating") or 5) <= 3 or (t.get("rating") is None and _neg_words(t["text"]))]
    themes, praise = [], Counter()
    for k, rx in _T.items():
        hits = [t for t in texts if rx.search(t["text"]) and (t.get("rating") or 3) <= 3]
        if hits:
            themes.append({"theme": k, "mentions": len(hits), "shareOfReviewsRead": round(len(hits) / len(texts), 3),
                           "examples": [clip(h["text"], 100) for h in hits[:2]], "fix": FIX[k]})
    for k, rx in _P.items():
        praise[k] = sum(1 for t in texts if rx.search(t["text"]) and (t.get("rating") or 5) >= 4)
    themes.sort(key=lambda t: -t["mentions"])
    return {"reviewsRead": len(texts), "criticalReviews": len(neg), "criticalShare": round(len(neg) / len(texts), 3),
            "complaintThemes": themes, "praiseThemes": [{"theme": k, "mentions": v} for k, v in praise.most_common() if v],
            "improvementBrief": [f"{t['fix']} ({t['mentions']} complaints about {t['theme'].replace('_', ' ')})" for t in themes[:4]]}


def _neg_words(s: str) -> bool:
    return bool(re.search(r"\b(disappoint|terrible|awful|horrible|worst|returned|return(?:ing)? it|unhappy|poor)\w*", s, re.I))


# ------------------------------------------------------------- marketing & SEO
def marketing_audit(home: dict, blogs: list[dict], ps: list[dict], pages: dict[str, dict], now: datetime) -> dict:
    seo = home.get("seo") or {}
    checks = []

    def chk(name, ok, detail=None):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
    t = seo.get("title") or ""
    d = seo.get("metaDescription") or ""
    chk("homepage title 30-65 chars", 30 <= len(t) <= 65, len(t))
    chk("meta description 70-160 chars", 70 <= len(d) <= 160, len(d))
    chk("homepage H1 present", seo.get("h1"))
    chk("social share image (og:image)", seo.get("ogImage"))
    alts = [i for p in ps for i in p.get("images") or []]
    alt_cov = round(sum(1 for i in alts if i.get("alt")) / len(alts), 2) if alts else None
    chk("product image alt text ≥ 70%", alt_cov is not None and alt_cov >= 0.7, alt_cov)
    words = [len((p.get("bodyText") or "").split()) for p in ps]
    chk("median description ≥ 120 words", words and median(words) >= 120, median(words) if words else None)
    schema = [pg.get("quality", {}).get("hasProductSchema") for pg in pages.values() if pg]
    chk("Product structured data on product pages", schema and all(schema), f"{sum(map(bool, schema))}/{len(schema)}" if schema else None)
    kw = Counter(w for p in ps for w in re.findall(r"[a-z]{4,}", (p.get("title") or "").lower()) if w not in STOP)
    posts = [parse_dt(x) for b in blogs for x in b.get("published", [])]
    posts = [x for x in posts if x]
    last = max(posts) if posts else None
    blog = {"blogs": [b["blog"] for b in blogs], "posts": len(posts),
            "postsLast90Days": sum(1 for x in posts if (now - x).days <= 90),
            "daysSinceLastPost": (now - last).days if last else None,
            "recentTitles": [t for b in blogs for t in b.get("titles", [])][:5]} if blogs else None
    score = round(100 * sum(c["ok"] for c in checks) / len(checks))
    return {"seoScore": score, "seoChecks": checks, "titleKeywords": [{"term": w, "products": n} for w, n in kw.most_common(15)],
            "medianImagesPerProduct": median([p.get("imageCount") or 0 for p in ps]) if ps else None,
            "offers": {"announcement": home.get("announcement"), "discountCodesVisible": home.get("discountCodes"),
                       "welcomeOffer": home.get("welcomeOffer"), "freeShippingThreshold": home.get("freeShippingThreshold")},
            "contentMarketing": blog, "socialProfiles": home.get("socialProfiles"), "adChannels": home.get("pixels")}


# ------------------------------------------------------------ product-page grader
def _checks(page: dict, p: dict) -> list[tuple[str, int, bool, str]]:
    q = page.get("quality") or {}
    tac = page.get("tactics") or {}
    r = page.get("rating") or {}
    apparel = any(re.match(r"(size|sizes)$", o or "", re.I) for o in p.get("options") or [])
    words = len((p.get("bodyText") or "").split())
    rows = [("5+ product images", 8, (p.get("imageCount") or 0) >= 5, "add lifestyle, detail, scale and in-use photos (5-8 total)"),
            ("product video", 7, "product_video" in tac, "add a 15-30s demo video"),
            ("10+ reviews shown", 9, (r.get("reviews") or 0) >= 10, "collect and display reviews with photos"),
            ("rating 4.3+", 6, (r.get("rating") or 0) >= 4.3, "fix the top complaint themes to lift the rating"),
            ("description 150+ words", 6, words >= 150, "expand the description: benefits, materials, use cases"),
            ("scannable bullet points", 4, (q.get("bulletPoints") or 0) >= 3, "add 3-6 benefit bullets"),
            ("shipping info on page", 6, bool(q.get("shippingInfo")), "state delivery time and cost next to the button"),
            ("returns / guarantee", 7, bool(q.get("returnsInfo")) or "guarantee" in tac, "show the returns policy or a guarantee"),
            ("trust badges", 3, bool(q.get("trustBadges")), "add secure-checkout and payment badges"),
            ("buy-now-pay-later messaging", 4, "bnpl_messaging" in tac, "show instalment pricing for higher-priced items"),
            ("bundle / quantity break", 5, "bundle_or_quantity_break" in tac, "offer a 2-3 pack or quantity discount to lift AOV"),
            ("Product structured data", 5, bool(q.get("hasProductSchema")), "add Product JSON-LD with price, stock and rating"),
            ("meta description 70-160 chars", 4, 70 <= (q.get("metaDescriptionLength") or 0) <= 160, "write a specific meta description"),
            ("title tag 20-70 chars", 3, 20 <= (q.get("titleLength") or 0) <= 70, "tighten the page title"),
            ("image alt text 80%+", 3, (q.get("imageAltCoverage") or 0) >= 0.8, "describe each image in alt text"),
            ("FAQ section", 3, bool(q.get("faq")), "answer the top 5 pre-purchase questions on the page"),
            ("indexable by search engines", 7, not q.get("noindex"), "remove the noindex robots meta tag")]
    if apparel:
        rows.append(("size guide", 7, "size_guide" in tac, "add a size chart and fit notes"))
    return rows


def grade_page(page: dict | None, p: dict) -> dict | None:
    if not page:
        return None
    rows = _checks(page, p)
    total = sum(w for _, w, _, _ in rows)
    got = sum(w for _, w, ok, _ in rows if ok)
    return {"score": round(100 * got / total), "passed": [n for n, _, ok, _ in rows if ok],
            "fixes": [{"check": n, "impact": w, "fix": f} for n, w, ok, f in sorted(rows, key=lambda r: -r[1]) if not ok]}


def compare_pages(mine: list[dict], theirs: list[dict]) -> dict | None:
    """My product pages against competitors' best pages: what they do that I don't, by impact."""
    if not mine or not theirs:
        return None
    t_pass = Counter(c for g in theirs for c in g["passed"])
    gaps = {}
    for g in mine:
        for f in g["fixes"]:
            share = t_pass[f["check"]] / len(theirs)
            if share >= 0.5:
                gaps[f["check"]] = dict(f, competitorsDoingIt=round(share, 2))
    return {"myMedianScore": median(g["score"] for g in mine), "competitorMedianScore": median(g["score"] for g in theirs),
            "gapsByImpact": sorted(gaps.values(), key=lambda f: -(f["impact"] * f["competitorsDoingIt"]))}


# ------------------------------------------------------------ international
def footprint(meta: dict | None, home: dict, apps: list[dict]) -> dict:
    meta = meta or {}
    ships = meta.get("ships_to_countries") or []
    return {"shipsToCountries": len(ships) or None, "shipsTo": sorted(ships)[:250] or None,
            "baseCurrency": meta.get("currency"), "storefrontCurrency": home.get("currency"),
            "marketSelectorCountries": home.get("marketSelectorCountries"), "locales": home.get("hreflangLocales"),
            "alternateDomains": home.get("alternateDomains"),
            "translationApps": sorted(a["name"] for a in apps if a.get("category") == "translation") or None}


def expansion_events(prev: dict | None, cur: dict, now_s: str) -> list[dict]:
    if not prev:
        return []
    ev = []
    for key, kind in (("shipsTo", "new_shipping_countries"), ("locales", "new_languages"), ("alternateDomains", "new_country_domains")):
        added = sorted(set(cur.get(key) or []) - set(prev.get(key) or []))
        if added and prev.get(key) is not None:
            ev.append({"type": kind, "added": added[:50], "detectedAt": now_s})
    if (cur.get("marketSelectorCountries") or 0) > (prev.get("marketSelectorCountries") or 0) and prev.get("marketSelectorCountries"):
        ev.append({"type": "new_markets_in_selector", "before": prev["marketSelectorCountries"],
                   "after": cur["marketSelectorCountries"], "detectedAt": now_s})
    return ev
