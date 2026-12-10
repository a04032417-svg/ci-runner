"""Etsy, TikTok Shop and eBay layers: source rows -> normalized products -> full engine, with real sales rankings."""
import asyncio
from datetime import datetime, timezone

from fixtures import FakeHttp
from test_engine import Sink

from commerce_intel.engine import run
from commerce_intel.platforms import marketplace as MP

T1, T2 = datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 2, tzinfo=timezone.utc)


def run_with(platform, rows, inp, now=T1, sink=None):
    sink = sink or Sink()
    calls = []

    async def call(actor, run_input, max_items, timeout_s, max_usd):
        calls.append((actor, run_input))
        return [dict(r) for r in rows]
    ctx = sink.ctx(FakeHttp({}), now)
    ctx.extras["call_actor"] = call
    asyncio.run(run(dict(inp, platform=platform), ctx))
    return sink, calls


def etsy_rows(price=24.0):
    base = {"currencyCode": "USD", "shopSales": 5400, "isBestseller": True, "createDate": 1700000000, "sourceQuery": "linen apron"}
    return [dict(base, listingId=1, title="Linen Apron Natural", listingUrl="https://www.etsy.com/listing/1", price=price,
                 inCartCount=40, boughtLast24h=6, quantity=12, image="https://i.etsystatic.com/a.jpg", shopName="LinenCo"),
            dict(base, listingId=2, title="Linen Apron Japanese Style", listingUrl="https://www.etsy.com/listing/2", price=39.0,
                 discountedPrice=31.2, inCartCount=80, boughtLast24h=2, quantity=3, image="https://i.etsystatic.com/b.jpg",
                 shopName="KyotoCloth"),
            dict(base, listingId=4, title="Linen Apron Natural Color", listingUrl="https://www.etsy.com/listing/4", price=21.0,
                 inCartCount=9, quantity=20, image="https://i.etsystatic.com/d.jpg", shopName="CopyCat", createDate=1760000000),
            dict(base, listingId=3, title="Cross Back Apron", listingUrl="https://www.etsy.com/listing/3", price=29.0,
                 inCartCount=5, quantity=50, image="https://i.etsystatic.com/c.jpg", shopName="LinenCo")]


def test_helpers():
    assert MP.num("1.2K sold") == 1200 and MP.num("$1,299.99") == 1299.99 and MP.num({"value": 3}) == 3
    assert MP.iso(1700000000).startswith("2023-11-14") and MP.iso("2025-02-01").startswith("2025-02-01")


def test_etsy():
    sink, calls = run_with("etsy", etsy_rows(), {"keywords": ["linen apron"], "productsPerStore": 4})
    assert calls[0][0] == "yumitori/etsy-listings-scraper" and calls[0][1]["queries"] == ["linen apron"]
    s = sink.of("store_summary")[0]
    assert s["platform"] == "etsy" and s["bestSellers"]["top"][0]["handle"] == "1"     # most bought in 24h
    p2 = next(p for p in sink.of("product") if p["handle"] == "2")
    assert p2["priceMin"] == 31.2 and p2["platformData"]["inCartCount"] == 80 and p2["createdAt"].startswith("2023")
    m = [g for g in sink.of("cross_store_match") if {r["seller"] for r in g["products"]} == {"linenco", "copycat"}]
    assert m, "the same product from two shops in one market must be matched"
    tagged = next(p for p in sink.of("product") if p["handle"] == "4")
    assert (tagged.get("trendOrigin") or {}).get("originSeller") == "linenco"
    run_with("etsy", etsy_rows(19.0), {"keywords": ["linen apron"], "productsPerStore": 4}, now=T2, sink=sink)
    assert [e for e in sink.of("change_event") if e.get("handle") == "1"]


def test_tiktok_shop():
    rows = [{"productId": "1729", "title": "Stanley Cup Dupe 40oz", "productUrl": "https://www.tiktok.com/view/product/1729",
             "currentPrice": "24.99", "originalPrice": "29.99", "currency": "USD", "salesVolume": "12.4K", "rating": 4.7,
             "reviewCount": 2100, "sellerName": "CupWorld", "imageUrls": ["https://p16.tiktokcdn.com/a.jpg"], "searchRank": 2},
            {"productId": "1730", "title": "Insulated Tumbler", "productUrl": "https://www.tiktok.com/view/product/1730",
             "currentPrice": "19.99", "currency": "USD", "salesVolume": "48K", "rating": 4.5, "reviewCount": 900,
             "sellerName": "Tumblr", "imageUrls": ["https://p16.tiktokcdn.com/b.jpg"], "searchRank": 1},
            {"type": "store", "estimatedGmv": {"totalEstimatedGmv": 1}}]
    sink, calls = run_with("tiktok_shop", rows, {"keywords": ["tumbler"], "productsPerStore": 2})
    assert calls[0][1]["scrapeType"] == "search" and calls[0][1]["sortBy"] == "best_sellers"
    s = sink.of("store_summary")[0]
    assert s["bestSellers"]["top"][0]["handle"] == "1730"                              # 48K sold beats 12.4K
    p = next(p for p in sink.of("product") if p["handle"] == "1729")
    assert p["platformData"]["soldCount"] == 12400 and p["reviews"]["reviews"] == 2100 and p["discountPctMax"]


def test_ebay_groups_sales():
    sale = {"soldCurrency": "USD", "category": "Graphics Cards", "condition": "Used", "url": "https://www.ebay.com/itm/1"}
    rows = [dict(sale, itemId=str(i), epid="999", title="NVIDIA RTX 4080 Founders Edition 16GB", soldPrice=str(900 + i * 10),
                 sellerUsername=f"s{i % 2}", endedAt=f"2026-11-{10 + i}") for i in range(5)]
    rows += [dict(sale, itemId="9", title="ASUS TUF RTX 4080 OC 16GB GDDR6X", soldPrice="1050", sellerUsername="z", endedAt="2026-11-20")]
    sink, calls = run_with("ebay", rows, {"keywords": ["rtx 4080"], "productsPerStore": 5})
    assert calls[0][0] == "caffein.dev/ebay-sold-listings" and calls[0][1]["keywords"] == ["rtx 4080"]
    prods = sink.of("product")
    fe = next(p for p in prods if p["handle"] == "epid-999")
    assert fe["platformData"]["unitsSold"] == 5 and fe["priceMin"] == 920 and fe["platformData"]["sellers"] == 2
    assert sink.of("store_summary")[0]["bestSellers"]["top"][0]["handle"] == "epid-999"


def test_bad_inputs_are_free():
    sink, _ = run_with("etsy", [], {"stores": ["https://www.etsy.com/shop/Foo"]})
    assert sink.of("discovery")[0]["error"] and not sink.charges
