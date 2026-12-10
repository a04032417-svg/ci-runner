"""WooCommerce adapter: public Store API (/wp-json/wc/store/v1) + storefront HTML, robots.txt-compliant.

Returns the same store bundle and normalized product dict as the Shopify adapter, so every intelligence
module works unchanged. WooCommerce gives a *real* sales ranking (orderby=popularity = total sales)."""
from __future__ import annotations

import html as _html
import json
import re
from collections import Counter
from urllib.parse import quote, urlparse

from ...core.http import Http
from ...core.robots import Robots
from ...core.text import base_url, sha, strip_html
from ..shopify.storefront import analyze_homepage as _shopify_home
from ..shopify.storefront import get_html

NAME = "woocommerce"
LABEL = "WooCommerce"
API = "/wp-json/wc/store/v1"
UPLOAD_DATE = re.compile(r"/wp-content/uploads/(20\d\d)/(\d\d)/")
SIZE = re.compile(r"^(size|sizes|pa_size|taille|talla|größe)$", re.I)
# merchandising categories that say nothing about what the product is
PROMO_CAT = re.compile(r"(back.?in.?stock|sale|new|arrival|best|gift|shop.?all|all.?products|featured|deal|clearance|"
                       r"collection|uncategori[sz]ed|trending|popular|bundle|holiday|christmas|black.?friday|for (him|her))", re.I)


def _txt(v) -> str:
    return _html.unescape(strip_html(v or "")).strip()


def _money(v, minor: int) -> float | None:
    try:
        return round(int(v) / (10 ** minor), 2) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _upload_month(src: str | None) -> str | None:
    m = UPLOAD_DATE.search(src or "")
    return f"{m.group(1)}-{m.group(2)}-01T00:00:00Z" if m else None


def _path(url: str) -> str:
    p = urlparse(url)
    return (p.path or "/") + (f"?{p.query}" if p.query else "")


def norm_product(p: dict, base: str) -> dict:
    pr = p.get("prices") or {}
    minor = int(pr.get("currency_minor_unit") or 2)
    price = _money(pr.get("price"), minor)
    regular = _money(pr.get("regular_price"), minor)
    rng = pr.get("price_range") or {}
    price = price or None
    if not price and rng.get("min_amount"):          # variable products: the parent price can be 0, the range is real
        price = _money(rng.get("min_amount"), minor)
        regular = regular or _money(rng.get("max_amount"), minor)
    compare = regular if regular and price is not None and regular > price else None
    imgs = [i for i in p.get("images") or [] if isinstance(i, dict)]
    dates = sorted(d for d in (_upload_month(i.get("src")) for i in imgs) if d)
    created = p.get("_date") or (dates[0] if dates else None)
    cats = [_txt(c.get("name")) for c in p.get("categories") or [] if isinstance(c, dict)]
    ptype = next((c for c in cats if c and not PROMO_CAT.search(c)), cats[0] if cats else None)
    attrs = [a for a in p.get("attributes") or [] if isinstance(a, dict) and a.get("has_variations")]
    opts = [a.get("name") for a in attrs]
    variants = []
    for v in p.get("variations") or []:   # list items: {id, attributes:[{name, value}]}
        vals = [a.get("value") for a in v.get("attributes") or []]
        variants.append({"id": v.get("id"), "title": " / ".join(x for x in vals if x) or "Variant", "sku": None,
                         "options": [x for x in vals if x], "price": price, "compareAt": compare,
                         "available": p.get("is_in_stock"), "grams": None, "approximate": True})
    if not variants:
        variants = [{"id": p.get("id"), "title": "Default", "sku": p.get("sku") or None, "options": [], "price": price,
                     "compareAt": compare, "available": p.get("is_in_stock"), "grams": None}]
    body = p.get("description") or p.get("short_description") or ""
    brands = [_txt(b.get("name")) for b in p.get("brands") or [] if isinstance(b, dict)]
    return {"id": p.get("id"), "handle": p.get("slug"), "title": _txt(p.get("name")), "vendor": brands[0] if brands else None,
            "productType": ptype, "tags": [_txt(t.get("name")) for t in p.get("tags") or [] if isinstance(t, dict)][:40],
            "categories": [c.get("slug") for c in p.get("categories") or [] if isinstance(c, dict)],
            "createdAt": created, "publishedAt": created, "updatedAt": p.get("_modified"),
            "createdAtApproximate": not p.get("_date") and bool(created),
            "url": p.get("permalink") or f"{base}/product/{p.get('slug')}/", "image": imgs[0].get("src") if imgs else None,
            "imageCount": len(imgs), "imageNames": [(i.get("src") or "").rsplit("/", 1)[-1].split("?")[0] for i in imgs[:4]],
            "images": [{"src": i.get("src"), "createdAt": _upload_month(i.get("src")), "alt": i.get("alt")} for i in imgs[:12]],
            "options": opts, "variants": variants, "bodyHash": sha(strip_html(body)), "bodyText": strip_html(body)[:3000],
            "rating": {"rating": float(p.get("average_rating") or 0), "reviews": int(p.get("review_count") or 0), "source": "store_api"}
            if p.get("review_count") else None,
            "_liveUnitsRaw": p.get("low_stock_remaining"), "_wcId": p.get("id"), "_currency": pr.get("currency_code")}


async def _get_json(http: Http, base: str, robots: Robots, path: str, skipped: list):
    if not robots.allowed(path):
        skipped.append({"path": path, "rule": robots.blocking_rule(path)})
        return "robots_disallowed", None
    status, text, _ = await http.get(base + path)
    try:
        return status, (json.loads(text) if text else None)
    except ValueError:
        return "not_json", None


async def _list(http: Http, base: str, robots: Robots, query: str, max_items: int, skipped: list) -> tuple[list, int | str]:
    items, page, status = [], 1, None
    size = 100 if max_items >= 100 else max(1, max_items)
    while len(items) < max_items:
        status, data = await _get_json(http, base, robots, f"{API}/products?per_page={size}&page={page}{query}", skipped)
        if not isinstance(data, list):
            break
        items.extend(data)
        if len(data) < size:
            break
        page += 1
    return items[:max_items], status


async def is_store(http: Http, base: str) -> bool:
    _, text, _ = await http.get(base + f"{API}/products?per_page=1", tries=1)
    try:
        return text is not None and isinstance(json.loads(text), list)
    except ValueError:
        return False


def analyze_homepage(html: str) -> dict:
    out = _shopify_home(html)              # apps, pixels, offers, SEO, socials and international signals are generic
    out.pop("isShopify", None)
    out.pop("shopifyEvidence", None)
    if not html:
        return out
    gen = re.search(r'<meta[^>]+name=["\']generator["\'][^>]+content=["\']WooCommerce ([\d.]+)', html, re.I)
    themes = Counter(re.findall(r"/wp-content/themes/([a-z0-9_\-]+)/", html, re.I))
    plugins = sorted(set(re.findall(r"/wp-content/plugins/([a-z0-9_\-]+)/", html, re.I)))
    out["theme"] = {"name": themes.most_common(1)[0][0]} if themes else None
    out["wooVersion"] = gen.group(1) if gen else None
    out["wordpressPlugins"] = plugins[:80]   # real installed plugins that load on the storefront
    known = {re.sub(r"[^a-z0-9]", "", a["name"].lower()) for a in out["apps"]}
    out["apps"] += [{"name": pl, "category": "wordpress_plugin"} for pl in plugins
                    if not any(k and (k in re.sub(r"[^a-z0-9]", "", pl) ) for k in known)][:60]
    order = []
    for h in re.findall(r'href=["\'](?:https?://[^/"\']+)?/product/([a-z0-9][a-z0-9\-%]*)/?["\']', html, re.I):
        if h not in order:
            order.append(h)
    out["homepageProductOrder"] = order[:60]
    blogs = ["feed"] if re.search(r'<link[^>]+type=["\']application/rss\+xml["\']', html, re.I) else None
    out["blogs"] = blogs
    return out


async def load_store(http: Http, raw: str, opts: dict) -> dict:
    base = base_url(raw)
    skipped: list = []
    st = {"input": raw, "base": base, "skipped": skipped, "platform": NAME}
    code, rtxt, final = await http.get(base + "/robots.txt", accept="text/plain", tries=2)
    if final and urlparse(final).netloc and urlparse(final).netloc != urlparse(base).netloc:
        base = f"https://{urlparse(final).netloc}"
        st["base"] = base
    robots = Robots(rtxt if code == 200 else None, fetched=code == 200)
    st["robots"] = {"fetched": robots.fetched, "rules": len(robots.rules)}
    st["_robots"] = robots
    _, site = await _get_json(http, base, robots, "/wp-json/", skipped)
    site = site if isinstance(site, dict) else {}
    home = await get_html(http, base, robots, "/", skipped)
    st["home"] = analyze_homepage(home or "")
    st["_homeHtml"] = (home or "")[:600_000]
    raw_products, pstatus = await _list(http, base, robots, "&orderby=popularity&order=desc",
                                        int(opts.get("maxProductsPerStore", 2500)), skipped)
    st["productsStatus"] = pstatus
    st["supported"] = bool(raw_products) or pstatus == 200
    # creation dates: the WordPress posts endpoint exposes them when the store allows it (one cheap pass)
    dates = {}
    if raw_products and opts.get("wooDates", True):
        for page in range(1, 1 + min(10, (len(raw_products) + 99) // 100)):
            _, rows = await _get_json(http, base, robots, f"/wp-json/wp/v2/product?per_page=100&page={page}&_fields=id,date_gmt,modified_gmt",
                                      skipped)
            if not isinstance(rows, list) or not rows:
                break
            dates.update({r.get("id"): r for r in rows if isinstance(r, dict)})
    for p in raw_products:
        d = dates.get(p.get("id"))
        if d:
            p["_date"] = (d.get("date_gmt") or "") + "Z" if d.get("date_gmt") else None
            p["_modified"] = (d.get("modified_gmt") or "") + "Z" if d.get("modified_gmt") else None
    st["products"] = [norm_product(p, base) for p in raw_products if p.get("slug")]
    for p in st["products"]:
        raw_units = p.pop("_liveUnitsRaw", None)
        if raw_units is not None:
            p["_liveUnits"] = int(raw_units)   # WooCommerce shows this only when stock is low: a real low-stock count
    cur = next((p.get("_currency") for p in st["products"] if p.get("_currency")), None)
    st["meta"] = {"name": _txt(site.get("name")) or None, "description": _txt(site.get("description")) or None,
                  "currency": cur, "published_products_count": None, "platform": NAME}
    st["home"]["currency"] = st["home"].get("currency") or cur
    _, cats = await _get_json(http, base, robots, f"{API}/products/categories", skipped)
    cats = cats if isinstance(cats, list) else []
    st["collections"] = [{"handle": c.get("slug"), "title": _txt(c.get("name")), "productsCount": c.get("count")}
                         for c in cats if isinstance(c, dict) and c.get("slug")]
    st["collectionsStatus"] = 200 if cats else "unavailable"
    # real sales ranking: the catalogue was read in total-sales order; top categories get their own ranking
    order = [p["handle"] for p in st["products"]]
    st["rankings"] = [{"collection": "all", "title": "All products", "kind": "store_sales_rank", "defaultSort": "popularity",
                       "sortEvidence": "WooCommerce Store API orderby=popularity (total sales)",
                       "order": order[: int(opts.get("maxRankDepth", 100))]}] if order else []
    by_cat: dict[str, list[str]] = {}
    for p in st["products"]:
        for c in p.get("categories") or []:
            by_cat.setdefault(c, []).append(p["handle"])
    for c in sorted(by_cat, key=lambda c: -len(by_cat[c]))[: int(opts.get("maxRankedCollections", 6))]:
        title = next((x["title"] for x in st["collections"] if x["handle"] == c), c)
        st["rankings"].append({"collection": c, "title": title, "kind": "store_sales_rank", "defaultSort": "popularity",
                               "sortEvidence": "total-sales order within the category", "order": by_cat[c][: int(opts.get("maxRankDepth", 100))]})
    return st


async def refine_products(http: Http, base: str, robots: Robots, products: list[dict], skipped: list) -> None:
    """Real per-variant price and stock for selected variable products (one request per product)."""
    for p in products:
        if not any(v.get("approximate") for v in p.get("variants") or []):
            continue
        _, rows = await _get_json(http, base, robots, f"{API}/products?type=variation&parent={p.get('_wcId')}&per_page=100", skipped)
        if not isinstance(rows, list) or not rows:
            continue
        vs, units = [], 0
        for r in rows:
            pr = r.get("prices") or {}
            minor = int(pr.get("currency_minor_unit") or 2)
            price, regular = _money(pr.get("price"), minor) or None, _money(pr.get("regular_price"), minor) or None   # 0 = unpriced
            vals = [a.get("value") for a in r.get("variation") if isinstance(a, dict)] if isinstance(r.get("variation"), list) \
                else [x.strip() for x in str(r.get("variation") or "").split(",") if x.strip()]
            vals = [v.split(":", 1)[-1].strip() for v in vals if v]
            vs.append({"id": r.get("id"), "title": " / ".join(vals) or r.get("name"), "sku": r.get("sku") or None, "options": vals,
                       "price": price, "compareAt": regular if regular and price is not None and regular > price else None,
                       "available": r.get("is_in_stock"), "grams": None})
            if r.get("low_stock_remaining") is not None:
                units += int(r["low_stock_remaining"])
        if not any(v["price"] for v in vs):
            continue                      # no priced variation: keep the catalogue price
        p["variants"] = vs
        if units:
            p["_liveUnits"] = units


async def product_json(http: Http, base: str, robots: Robots, handle: str, skipped: list) -> dict | None:
    _, rows = await _get_json(http, base, robots, f"{API}/products?slug={quote(handle)}", skipped)
    return norm_product(rows[0], base) if isinstance(rows, list) and rows else None


async def collection_products(http: Http, base: str, robots: Robots, handle: str, limit: int, skipped: list) -> list[str]:
    items, _ = await _list(http, base, robots, f"&category={quote(handle)}&orderby=popularity&order=desc", limit, skipped)
    return [p.get("slug") for p in items if p.get("slug")]


async def fetch_pages(http: Http, base: str, robots: Robots, handles: list[str], skipped: list, urls: dict | None = None) -> dict:
    res = {}
    for h in handles:
        path = _path(urls[h]) if urls and urls.get(h) else f"/product/{quote(h)}/"
        html = await get_html(http, base, robots, path, skipped)
        if html:
            res[h] = html[:800_000]
    return res


async def collection_members(http: Http, base: str, robots: Robots, collections: list[dict], limit: int,
                             skipped: list) -> tuple[dict[str, list[str]], int]:
    # categories come with every product in the Store API, so membership is known without extra requests
    return {}, 0


async def blog_feed(http: Http, base: str, robots: Robots, handle: str, skipped: list) -> dict | None:
    if not robots.allowed("/feed/"):
        return None
    _, text, _ = await http.get(base + "/feed/", accept="application/rss+xml", tries=2)
    if not text or "<rss" not in text:
        return None
    dates = re.findall(r"<pubDate>([^<]+)</pubDate>", text)
    from email.utils import parsedate_to_datetime
    iso = []
    for d in dates:
        try:
            iso.append(parsedate_to_datetime(d).isoformat())
        except (TypeError, ValueError):
            pass
    titles = [_txt(t) for t in re.findall(r"<item>.*?<title>(.*?)</title>", text, re.S)]
    return {"blog": "feed", "posts": len(iso), "published": iso[:50], "titles": titles[:10]}


async def review_texts(http: Http, base: str, robots: Robots, product: dict, skipped: list) -> list[dict]:
    _, rows = await _get_json(http, base, robots, f"{API}/products/reviews?product_id={product.get('_wcId')}&per_page=60", skipped)
    if not isinstance(rows, list):
        return []
    return [{"rating": r.get("rating"), "text": _txt(r.get("review"))[:600]} for r in rows if isinstance(r, dict) and r.get("review")]
