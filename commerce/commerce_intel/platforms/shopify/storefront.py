"""Fetch a Shopify storefront's public data (robots.txt-compliant) and parse it."""
from __future__ import annotations

import json
import re
from urllib.parse import quote, urlparse

from ...core.http import Http
from ...core.robots import Robots
from ...core.tech import _PIX_RX, FREE_SHIP, detect_apps
from ...core.text import base_url, sha, strip_html

BEST_TITLE = re.compile(r"\b(best[\s-]?sell\w*|top[\s-]?sell\w*|bestseller\w*|most[\s-]?popular|fan[\s-]?favou?rites?|"
                        r"top[\s-]?rated|trending|most[\s-]?loved|customer[\s-]?favou?rites?)\b", re.I)
SORTS = ("manual", "best-selling", "title-ascending", "title-descending", "price-ascending", "price-descending",
         "created-ascending", "created-descending")


# --------------------------------------------------------------- technology
def analyze_homepage(html: str) -> dict:
    out = {"theme": None, "apps": [], "pixels": [], "freeShippingThreshold": None, "currency": None, "country": None,
           "locale": None, "marketSelectorCountries": None, "isShopify": False, "shopifyEvidence": None}
    if not html:
        return out
    m = re.search(r"Shopify\.theme\s*=\s*(\{.*?\})\s*;", html, re.S)
    if m:
        try:
            t = json.loads(m.group(1))
            out["theme"] = {"name": t.get("name"), "schemaName": t.get("schema_name"),
                            "schemaVersion": t.get("schema_version"), "themeStoreId": t.get("theme_store_id"),
                            "role": t.get("role")}
        except ValueError:
            out["theme"] = {"name": None}
    for key, rx in (("currency", r"Shopify\.currency\s*=\s*\{[^}]*\"active\"\s*:\s*\"([A-Z]{3})\""),
                    ("country", r"Shopify\.country\s*=\s*\"([A-Z]{2})\""), ("locale", r"Shopify\.locale\s*=\s*\"([\w-]+)\"")):
        mm = re.search(rx, html)
        if mm:
            out[key] = mm.group(1)
    for ev in ("cdn.shopify.com", "Shopify.shop", "myshopify.com", "shopify-section"):
        if ev in html:
            out["isShopify"], out["shopifyEvidence"] = True, ev
            break
    out["apps"] = detect_apps(html)
    out["pixels"] = [n for n, rx in _PIX_RX if rx.search(html)]
    loc = re.search(r"<form[^>]+localization[^>]*>(.*?)</form>", html, re.S | re.I)
    if loc:
        codes = set(re.findall(r"(?:value|data-value)=\"([A-Z]{2})\"", loc.group(1)))
        out["marketSelectorCountries"] = len(codes) or None
    text = strip_html(html)[:20000]
    out.update(homepage_marketing(html, text))
    fm = FREE_SHIP.search(text)
    if fm:
        out["freeShippingThreshold"] = {"amount": fm.group("amt").strip(), "evidence": text[max(0, fm.start() - 20):fm.end() + 20]}
    return out


CODE = re.compile(r"(?:use|enter|apply|with)\s+(?:the\s+)?(?:promo\s+|discount\s+)?code[:\s]+[\"'“]?([A-Z0-9][A-Z0-9_-]{2,19})\b", re.I)
WELCOME = re.compile(r"((?:get|enjoy|save|take|unlock)?\s*\d{1,2}\s?%\s*off\s+(?:your\s+)?(?:first|1st|next)\s+(?:order|purchase))", re.I)
SOCIAL = {"instagram": r"instagram\.com/([A-Za-z0-9_.]{2,40})", "tiktok": r"tiktok\.com/@([A-Za-z0-9_.]{2,40})",
          "facebook": r"facebook\.com/([A-Za-z0-9.\-]{3,60})", "youtube": r"youtube\.com/(?:@|c/|channel/)([A-Za-z0-9_\-]{2,60})",
          "pinterest": r"pinterest\.[a-z.]+/([A-Za-z0-9_]{2,40})", "x": r"(?:twitter|x)\.com/([A-Za-z0-9_]{2,30})"}


def homepage_marketing(html: str, text: str) -> dict:
    """Offers, SEO basics, international signals and merchandising order visible on the homepage."""
    def meta(name):
        m = re.search(r"<meta[^>]+(?:name|property)=[\"']%s[\"'][^>]+content=[\"']([^\"']*)" % name, html, re.I) or \
            re.search(r"<meta[^>]+content=[\"']([^\"']*)[\"'][^>]+(?:name|property)=[\"']%s[\"']" % name, html, re.I)
        return strip_html(m.group(1)) if m else None
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S | re.I)
    ann = re.search(r"<[^>]+class=[\"'][^\"']*announcement[^\"']*[\"'][^>]*>(.*?)</(?:div|section|p|a)>", html, re.S | re.I)
    featured, seen = [], set()
    for h in re.findall(r"href=[\"'](?:https?://[^/\"']+)?/(?:collections/[^/\"']+/)?products/([a-z0-9][a-z0-9\-]*)", html, re.I):
        if h not in seen:
            seen.add(h)
            featured.append(h)
    hreflang = sorted(set(re.findall(r"<link[^>]+hreflang=[\"']([a-zA-Z-]{2,8})[\"']", html)) - {"x-default"})
    alt_domains = sorted({d for d in re.findall(r"<link[^>]+hreflang=[^>]+href=[\"']https?://([^/\"']+)", html)})
    socials = {}
    for k, rx in SOCIAL.items():
        m = re.search(rx, html, re.I)
        if m and m.group(1).lower() not in ("sharer", "share", "intent", "pages", "tr", "plugins", "dialog", "home"):
            socials[k] = m.group(1)
    return {"seo": {"title": strip_html(title.group(1))[:200] if title else None, "metaDescription": meta("description"),
                    "h1": strip_html(h1.group(1))[:200] if h1 else None, "ogImage": bool(meta("og:image"))},
            "announcement": strip_html(ann.group(1))[:240] if ann else None,
            "discountCodes": sorted({c.upper() for c in CODE.findall(text)})[:8] or None,
            "welcomeOffer": (WELCOME.search(text).group(1).strip() if WELCOME.search(text) else None),
            "homepageProductOrder": featured[:60], "hreflangLocales": hreflang or None,
            "alternateDomains": alt_domains or None, "socialProfiles": socials or None,
            "blogs": sorted(set(re.findall(r"href=[\"'](?:https?://[^/\"']+)?/blogs/([a-z0-9\-]+)[\"'/]", html, re.I)))[:5] or None}


# ------------------------------------------------------------- collections
def detect_default_sort(html: str) -> tuple[str | None, str | None]:
    """Which sort the collection page renders by default (no sort_by in the URL)."""
    if not html:
        return None, None
    for rx in (r"\"default_sort_by\"\s*:\s*\"([a-z-]+)\"", r"data-default-sort(?:by|-by)?=\"([a-z-]+)\"",
               r"defaultSortBy[\"']?\s*[:=]\s*[\"']([a-z-]+)"):
        m = re.search(rx, html)
        if m and m.group(1) in SORTS:
            return m.group(1), m.group(0)[:80]
    for tag in re.findall(r"<option\b[^>]*>", html, re.I) + re.findall(r"<input\b[^>]*>", html, re.I):
        v = re.search(r"value=\"([a-z-]+)\"", tag)
        if v and v.group(1) in SORTS and re.search(r"\b(selected|checked)\b", tag, re.I):
            return v.group(1), tag[:120]
    m = re.search(r"\"sort_by\"\s*:\s*\"([a-z-]+)\"", html)
    if m and m.group(1) in SORTS:
        return m.group(1), m.group(0)
    return None, None


# ---------------------------------------------------------------- products
def norm_product(p: dict, base: str) -> dict:
    vs = []
    for v in p.get("variants") or []:
        def f(x):
            try:
                return round(float(x), 2) if x not in (None, "") else None
            except (TypeError, ValueError):
                return None
        vs.append({"id": v.get("id"), "title": v.get("title"), "sku": v.get("sku") or None,
                   "options": [o for o in (v.get("option1"), v.get("option2"), v.get("option3")) if o],
                   "price": f(v.get("price")), "compareAt": f(v.get("compare_at_price")),
                   "available": v.get("available"), "grams": v.get("grams"), "createdAt": v.get("created_at"),
                   "requiresShipping": v.get("requires_shipping"), "position": v.get("position")})
    imgs = p.get("images") or []
    first = (imgs[0].get("src") if imgs and isinstance(imgs[0], dict) else None)
    tags = p.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    body = p.get("body_html") or ""
    return {"id": p.get("id"), "handle": p.get("handle"), "title": p.get("title"), "vendor": p.get("vendor"),
            "productType": p.get("product_type") or None, "tags": tags[:40], "createdAt": p.get("created_at"),
            "publishedAt": p.get("published_at"), "updatedAt": p.get("updated_at"),
            "url": f"{base}/products/{p.get('handle')}", "image": first, "imageCount": len(imgs),
            "imageNames": [re.sub(r"\?.*$", "", (i.get("src") or "").rsplit("/", 1)[-1]) for i in imgs[:4] if isinstance(i, dict)],
            "images": [{"src": i.get("src"), "createdAt": i.get("created_at"), "updatedAt": i.get("updated_at"),
                        "alt": i.get("alt"), "width": i.get("width"), "height": i.get("height")}
                       for i in imgs[:12] if isinstance(i, dict)],
            "options": [o.get("name") for o in (p.get("options") or []) if isinstance(o, dict)],
            "variants": vs, "bodyHash": sha(strip_html(body)), "bodyText": strip_html(body)[:3000]}


async def fetch_json_pages(http: Http, base: str, robots: Robots, path: str, key: str, max_items: int,
                           skipped: list) -> tuple[list, int | str]:
    items, page, status = [], 1, None
    size = 250 if max_items >= 250 else max(1, max_items)
    while len(items) < max_items:
        pq = f"{path}?limit={size}&page={page}"
        if not robots.allowed(pq):
            skipped.append({"path": pq, "rule": robots.blocking_rule(pq)})
            return items, "robots_disallowed"
        status, text, _ = await http.get(base + pq)
        if text is None:
            break
        try:
            batch = json.loads(text).get(key) or []
        except ValueError:
            status = "not_json"
            break
        items.extend(batch)
        if len(batch) < size:
            break
        page += 1
    return items[:max_items], status


async def get_html(http: Http, base: str, robots: Robots, path: str, skipped: list) -> str | None:
    if not robots.allowed(path):
        skipped.append({"path": path, "rule": robots.blocking_rule(path)})
        return None
    _, text, _ = await http.get(base + path, accept="text/html", tries=2, max_bytes=6_000_000)
    return text


async def load_store(http: Http, raw: str, opts: dict) -> dict:
    base = base_url(raw)
    skipped: list = []
    st = {"input": raw, "base": base, "skipped": skipped}
    code, rtxt, final = await http.get(base + "/robots.txt", accept="text/plain", tries=2)
    if final and urlparse(final).netloc and urlparse(final).netloc != urlparse(base).netloc:
        base = f"https://{urlparse(final).netloc}"  # follow canonical domain
        st["base"] = base
    robots = Robots(rtxt if code == 200 else None, fetched=code == 200)
    st["robots"] = {"fetched": robots.fetched, "rules": len(robots.rules)}
    st["_robots"] = robots
    meta = None
    if robots.allowed("/meta.json"):
        c, t, _ = await http.get(base + "/meta.json")
        try:
            meta = json.loads(t) if t else None
        except ValueError:
            meta = None
    st["meta"] = meta
    home = await get_html(http, base, robots, "/", skipped)
    st["home"] = analyze_homepage(home or "")
    st["_homeHtml"] = (home or "")[:600_000]
    raw_products, pstatus = await fetch_json_pages(http, base, robots, "/products.json", "products",
                                                   int(opts.get("maxProductsPerStore", 2500)), skipped)
    st["productsStatus"] = pstatus
    st["isShopify"] = bool(meta and meta.get("myshopify_domain")) or st["home"]["isShopify"] or bool(raw_products)
    st["products"] = [norm_product(p, base) for p in raw_products if p.get("handle")]
    cols, cstatus = [], None
    if opts.get("analyzeCollections", True):
        cols, cstatus = await fetch_json_pages(http, base, robots, "/collections.json", "collections", 1000, skipped)
    st["collections"] = [{"handle": c.get("handle"), "title": c.get("title"), "productsCount": c.get("products_count"),
                          "updatedAt": c.get("updated_at"), "publishedAt": c.get("published_at")} for c in cols]
    st["collectionsStatus"] = cstatus
    st["rankings"] = await rank_collections(http, base, robots, st, opts, skipped)
    return st


async def rank_collections(http: Http, base: str, robots: Robots, st: dict, opts: dict, skipped: list) -> list[dict]:
    """Best-seller rankings without sort_by URLs: read each candidate collection's
    default sort from its page; if it is best-selling, its product order IS
    Shopify's sales ranking. Best-seller-named collections are merchant lists."""
    cands = [c for c in st["collections"] if c.get("handle") and BEST_TITLE.search(f"{c['title']} {c['handle']}")]
    handles = ["all"] + [c["handle"] for c in cands]
    for c in sorted(st["collections"], key=lambda c: -(c.get("productsCount") or 0)):
        if len(handles) >= int(opts.get("maxRankedCollections", 6)) + 1:
            break
        if c.get("handle") and c["handle"] not in handles:
            handles.append(c["handle"])
    out = []
    for h in handles[: int(opts.get("maxRankedCollections", 6)) + 1]:
        if out and _throttled(http, base):   # the store asked us to slow down: keep what we have
            skipped.append({"path": f"/collections/{h}", "rule": "skipped: store rate-limited this run"})
            continue
        html = await get_html(http, base, robots, f"/collections/{quote(h)}", skipped)
        sort, ev = detect_default_sort(html or "")
        title = next((c["title"] for c in st["collections"] if c["handle"] == h), "All products" if h == "all" else h)
        named_best = bool(BEST_TITLE.search(f"{title} {h}"))
        if sort == "best-selling":
            kind = "store_sales_rank"
        elif named_best and sort in (None, "manual"):
            kind = "merchant_bestseller_list"
        else:
            continue
        items, status = await fetch_json_pages(http, base, robots, f"/collections/{quote(h)}/products.json", "products",
                                               int(opts.get("maxRankDepth", 100)), skipped)
        if not items:
            continue
        out.append({"collection": h, "title": title, "kind": kind, "defaultSort": sort, "sortEvidence": ev,
                    "order": [p.get("handle") for p in items if p.get("handle")]})
        if html:
            st.setdefault("collectionHtml", {})[h] = html[:400_000]
    return out


async def fetch_pages(http: Http, base: str, robots: Robots, handles: list[str], skipped: list, urls: dict | None = None) -> dict:
    res = {}
    for h in handles:
        html = await get_html(http, base, robots, f"/products/{quote(h)}", skipped)
        if html:
            res[h] = html[:800_000]
    return res


async def collection_members(http: Http, base: str, robots: Robots, collections: list[dict], limit: int,
                             skipped: list) -> tuple[dict[str, list[str]], int]:
    """Product handles per collection (first page only) for up to `limit` collections; used by the leak radar."""
    out, scanned = {}, 0
    named = [c for c in collections if c.get("handle") not in (None, "all", "frontpage")]
    if not named or len(named) > limit:   # a partial scan cannot prove a product is hidden: skip the heavy requests
        return out, 0
    for c in sorted(collections, key=lambda c: -(c.get("productsCount") or 0)):
        h = c.get("handle")
        if not h or h in ("all", "frontpage") or scanned >= limit:
            continue
        if _throttled(http, base):
            return {}, 0   # incomplete scans cannot prove anything: give up politely
        items, _ = await fetch_json_pages(http, base, robots, f"/collections/{quote(h)}/products.json", "products", 250, skipped)
        scanned += 1
        out[h] = [p.get("handle") for p in items if p.get("handle")]
    return out, scanned


async def blog_feed(http: Http, base: str, robots: Robots, handle: str, skipped: list) -> dict | None:
    path = f"/blogs/{quote(handle)}.atom"
    if not robots.allowed(path):
        skipped.append({"path": path, "rule": robots.blocking_rule(path)})
        return None
    _, text, _ = await http.get(base + path, accept="application/atom+xml", tries=2)
    if not text or "<feed" not in text:
        return None
    dates = re.findall(r"<published>([^<]+)</published>", text)
    titles = [strip_html(t) for t in re.findall(r"<entry>.*?<title[^>]*>(.*?)</title>", text, re.S)]
    return {"blog": handle, "posts": len(dates), "published": dates[:50], "titles": titles[:10]}


async def product_json(http: Http, base: str, robots: Robots, handle: str, skipped: list) -> dict | None:
    path = f"/products/{quote(handle)}.json"
    if not robots.allowed(path):
        skipped.append({"path": path, "rule": robots.blocking_rule(path)})
        return None
    _, text, _ = await http.get(base + path)
    try:
        p = json.loads(text).get("product") if text else None
    except ValueError:
        return None
    return norm_product(p, base) if p and p.get("handle") else None


async def is_shopify(http: Http, base: str) -> bool:
    _, text, _ = await http.get(base + "/products.json?limit=1", tries=1)
    try:
        return text is not None and isinstance(json.loads(text).get("products"), list)
    except (ValueError, AttributeError):
        return False


def _throttled(http, base: str) -> bool:
    return bool(getattr(http, "throttled", None)) and http.throttled(base)


# ---- uniform adapter interface (same names in every platform module)
NAME = "shopify"
LABEL = "Shopify"
is_store = is_shopify


async def collection_products(http: Http, base: str, robots: Robots, handle: str, limit: int, skipped: list) -> list[str]:
    items, _ = await fetch_json_pages(http, base, robots, f"/collections/{quote(handle)}/products.json", "products", limit, skipped)
    return [p.get("handle") for p in items if p.get("handle")]


async def refine_products(http: Http, base: str, robots: Robots, products: list[dict], skipped: list) -> None:
    """Shopify's catalogue already carries every variant; nothing to add."""
    return None


async def review_texts(http: Http, base: str, robots: Robots, product: dict, skipped: list) -> list[dict]:
    return []   # Shopify review apps render on the product page; the page analyser reads them there
