"""WooCommerce adapter: Store API catalogue -> same normalized products -> full engine (two runs, real sales rank)."""
import asyncio
from datetime import datetime, timezone

from fixtures import FakeHttp
from test_engine import Sink

from commerce_intel.engine import run
from commerce_intel.platforms.woocommerce.storefront import norm_product

API = "/wp-json/wc/store/v1"
HOME = ('<html><meta name="generator" content="WooCommerce 9.8.1"><link rel="stylesheet" href="/wp-content/themes/astra/style.css">'
        '<script src="/wp-content/plugins/woocommerce/a.js"></script><script src="/wp-content/plugins/klaviyo/k.js"></script>'
        '<link rel="alternate" type="application/rss+xml" href="/feed/"><a href="/product/desk-lamp/">Lamp</a></html>')


def wc(i, name, price, regular=None, stock=True, low=None, rating="4.5", reviews=12, cat="lighting", var=False):
    return {"id": i, "name": name, "slug": name.lower().replace(" ", "-"), "permalink": f"https://wooshop.com/product/{name.lower().replace(' ', '-')}/",
            "sku": f"SKU{i}", "description": "<p>Solid brass lamp with warm LED.</p>", "on_sale": bool(regular),
            "prices": {"currency_code": "USD", "currency_minor_unit": 2, "price": str(int(price * 100)),
                       "regular_price": str(int((regular or price) * 100)), "sale_price": str(int(price * 100))},
            "average_rating": rating, "review_count": reviews, "is_in_stock": stock, "low_stock_remaining": low,
            "images": [{"id": 1, "src": f"https://wooshop.com/wp-content/uploads/2025/0{i % 9 + 1}/img{i}.jpg", "alt": ""}],
            "categories": [{"id": 3, "name": cat.title(), "slug": cat}], "tags": [{"name": "brass"}],
            "attributes": [{"name": "Color", "has_variations": True}] if var else [],
            "variations": [{"id": i * 10 + 1, "attributes": [{"name": "Color", "value": "Gold"}]},
                           {"id": i * 10 + 2, "attributes": [{"name": "Color", "value": "Black"}]}] if var else []}


def host(cat, lamp=49.0):
    q = "?per_page=100&page=1"
    return {"/robots.txt": "User-agent: *\nDisallow: /wp-admin/\n", "/": HOME,
            "/wp-json/": {"name": "Woo Shop", "description": "Lamps &amp; lights"},
            f"{API}/products{q}&orderby=popularity&order=desc": cat,
            f"/wp-json/wp/v2/product{q}&_fields=id,date_gmt,modified_gmt": [
                {"id": p["id"], "date_gmt": "2025-02-01T10:00:00", "modified_gmt": "2026-11-30T10:00:00"} for p in cat],
            f"{API}/products/categories": [{"id": 3, "name": "Lighting", "slug": "lighting", "count": len(cat)}],
            f"{API}/products?type=variation&parent=1&per_page=100": [
                {"id": 11, "sku": "L-G", "variation": "Color: Gold", "is_in_stock": True, "low_stock_remaining": 3,
                 "prices": {"currency_minor_unit": 2, "price": str(int(lamp * 100)), "regular_price": "5900"}},
                {"id": 12, "sku": "L-B", "variation": "Color: Black", "is_in_stock": False, "low_stock_remaining": None,
                 "prices": {"currency_minor_unit": 2, "price": "5900", "regular_price": "5900"}}],
            f"{API}/products/reviews?product_id=1&per_page=60": [{"rating": 2, "review": "<p>Arrived broken, shipping took forever</p>"}],
            "/product/desk-lamp/": '<html><h1>Desk Lamp</h1><script type="application/ld+json">{"@type":"Product","name":"Desk Lamp"}</script></html>',
            "/feed/": "<rss><item><title>New lamps</title><pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate></item></rss>"}


def catalog(lamp_price=49.0):
    return [wc(1, "Desk Lamp", lamp_price, regular=59.0, low=4, var=True), wc(2, "Floor Lamp", 129.0),
            wc(3, "Wall Sconce", 39.0, stock=False, reviews=0)]


def test_norm_product_maps_store_api():
    p = norm_product(wc(1, "Desk Lamp", 49.0, regular=59.0, var=True), "https://wooshop.com")
    assert p["handle"] == "desk-lamp" and p["variants"][0]["price"] == 49.0 and p["variants"][0]["compareAt"] == 59.0
    assert p["options"] == ["Color"] and len(p["variants"]) == 2 and p["rating"]["reviews"] == 12
    assert p["createdAt"].startswith("2025-02") and p["url"].endswith("/product/desk-lamp/")


def test_woocommerce_two_runs():
    sink = Sink()
    inp = {"platform": "woocommerce", "stores": ["wooshop.com"], "level": "deep", "productsPerStore": 3, "deepProducts": 1,
           "alertTemplates": ["price_drops"]}
    t1 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    asyncio.run(run(dict(inp), sink.ctx(FakeHttp({"wooshop.com": host(catalog())}), t1)))
    s = sink.of("store_summary")[0]
    assert s["platform"] == "woocommerce" and s["status"] == "ok"
    prods = sink.of("product")
    assert [p["handle"] for p in prods][:1] == ["desk-lamp"]          # real total-sales order
    lamp = next(p for p in prods if p["handle"] == "desk-lamp")
    assert len(lamp["variants"]) == 2 and lamp["variants"][0]["sku"] == "L-G"   # refined per-variant data
    assert sink.charges["store-analysed"] == 1 and sink.charges["product-deep"] >= 1

    before = sum(sink.charges.values())
    t2 = datetime(2026, 12, 2, tzinfo=timezone.utc)
    asyncio.run(run(dict(inp), sink.ctx(FakeHttp({"wooshop.com": host(catalog(39.0), 39.0)}), t2)))
    changes = [c for c in sink.of("change_event") if c.get("handle") == "desk-lamp"]
    assert changes, "price drop on the second run must be detected"
    assert sum(sink.charges.values()) - before < 4      # monitoring: unchanged products are not charged again


def test_not_woocommerce():
    sink = Sink()
    asyncio.run(run({"platform": "woocommerce", "stores": ["plain.com"]},
                     sink.ctx(FakeHttp({"plain.com": {"/": "<html></html>"}}), datetime(2026, 12, 1, tzinfo=timezone.utc))))
    assert sink.of("store_error")[0]["status"] == "not_woocommerce_or_unreachable"
