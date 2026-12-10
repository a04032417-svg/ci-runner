"""Offline storefront fixtures shared by the tests."""
import json
import re
from urllib.parse import urlparse

ROBOTS = """User-agent: *
Disallow: /admin
Disallow: /collections/*sort_by*
Disallow: /*/collections/*sort_by*
Disallow: /policies/
Sitemap: https://shop-a.com/sitemap.xml

User-agent: Googlebot
Disallow: /nothing
"""
HOME = """<html><script>Shopify.shop = "shop-a.myshopify.com"; Shopify.theme = {"name":"Dawn","id":1,"schema_name":"Dawn",
"schema_version":"15.2.0","theme_store_id":887,"role":"main"}; Shopify.currency = {"active":"USD","rate":"1.0"};
Shopify.country = "US"; Shopify.locale = "en";</script>
<script src="https://static.klaviyo.com/onsite/js/klaviyo.js"></script><script src="https://cdn.judge.me/widget.js"></script>
<script src="https://cdn.intelligems.io/x.js"></script><script>!function(f,b,e,v,n,t,s){};fbq('init','1');</script>
<script src="https://analytics.tiktok.com/i18n/pixel/events.js"></script><script src="https://js.afterpay.com/afterpay-1.x.js"></script>
<div class="announcement">Free shipping on orders over $75 · Easy returns</div>
<form id="localization_form" action="/localization"><select><option value="US">US</option><option value="CA">CA</option>
<option value="GB">GB</option></select></form></html>"""
COL_ALL = '<select name="sort_by"><option value="manual">Featured</option><option value="best-selling" selected="selected">Best selling</option></select>'
COL_BEST = '<div>Our best sellers</div>'  # merchant list, no sort control
COL_NEW = '<select name="sort_by"><option value="created-descending" selected>Newest</option></select>'


def prod(i, title, price, compare=None, avail=(True, True, True), created="2025-01-01T00:00:00Z", ptype="Shoes",
         img=None, body="Comfortable shoe.", sku=None):
    return {"id": i, "handle": f"p{i}", "title": title, "body_html": f"<p>{body}</p>", "vendor": "A", "product_type": ptype,
            "tags": ["x"], "created_at": created, "published_at": created, "updated_at": created,
            "options": [{"name": "Size"}],
            "images": [{"src": img or f"https://cdn.shopify.com/files/p{i}-hero-image-main.jpg?v=1"}],
            "variants": [{"id": i * 10 + k, "title": s, "option1": s, "price": f"{price:.2f}",
                          "compare_at_price": f"{compare:.2f}" if compare else None, "available": a,
                          "sku": sku, "grams": 500} for k, (s, a) in enumerate(zip(("S", "M", "L"), avail))]}


def catalog_a():
    return [prod(1, "Runner Classic", 110), prod(2, "Runner Trail", 129.99, compare=149.99, avail=(True, False, True)),
            prod(3, "Wool Lounger", 95, created="2026-11-20T00:00:00Z"),
            prod(4, "Cloud Sock 3 Pack", 24.99, ptype="Socks",
                 img="https://cdn.shopify.com/files/S8a9f0c1d2e3f4a5b6c7d8e9f0a1b2c3dZ.jpg",
                 body="Package included: 1 x socks. 100% brand new and high quality", sku="CLDSOCK3")]


PRODUCT_PAGE = """<script type="application/ld+json">{"@context":"https://schema.org","@type":"Product","name":"Runner",
"aggregateRating":{"@type":"AggregateRating","ratingValue":"4.8","reviewCount":"%d"}}</script>"""


class FakeHttp:
    """Routes by host -> path?query. Unknown hosts/paths return 404 (like a real store)."""

    def __init__(self, hosts):
        self.hosts, self.requests, self.log = hosts, 0, []

    async def get(self, url, **kw):
        self.requests += 1
        self.log.append(url)
        u = urlparse(url)
        k = re.sub(r"limit=\d+", "limit=250", u.path + (("?" + u.query) if u.query else ""))
        v = (self.hosts.get(u.netloc) or {}).get(k)
        if v is None:
            return 404, None, url
        return 200, v if isinstance(v, str) else json.dumps(v), url


def routes(cat, best_order, reviews=120):
    r = {"/robots.txt": ROBOTS, "/meta.json": {"name": "Shop A", "myshopify_domain": "shop-a.myshopify.com",
                                               "currency": "USD", "country": "US", "published_products_count": len(cat),
                                               "ships_to_countries": ["US", "CA"], "offers_shop_pay_installments": True},
         "/": HOME,
         "/products.json?limit=250&page=1": {"products": cat},
         "/collections.json?limit=250&page=1": {"collections": [
             {"handle": "best-sellers", "title": "Best Sellers", "products_count": 2},
             {"handle": "new", "title": "New Arrivals", "products_count": 3}]},
         "/collections/all": COL_ALL, "/collections/best-sellers": COL_BEST, "/collections/new": COL_NEW,
         "/collections/all/products.json?limit=250&page=1": {"products": [{"handle": h} for h in best_order]},
         "/collections/best-sellers/products.json?limit=250&page=1": {"products": [{"handle": "p2"}, {"handle": "p1"}]},
         "/products/p1": PRODUCT_PAGE % reviews, "/products/p3": PRODUCT_PAGE % 3}
    return r
