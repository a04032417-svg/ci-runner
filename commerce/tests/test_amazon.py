"""Amazon layer: rows from the source Actor -> normalized products -> full engine (BSR rankings, two runs, no deep charges)."""
import asyncio
from datetime import datetime, timezone

from fixtures import FakeHttp
from test_engine import Sink

from commerce_intel.engine import run
from commerce_intel.platforms.amazon.storefront import bought_past_month, bsr, norm_product


def row(asin, title, price, rank, stars=4.4, reviews=1200, list_price=None, brand="POSTUREFIX", stock="In Stock"):
    return {"asin": asin, "title": title, "url": f"https://www.amazon.com/dp/{asin}", "brand": brand,
            "price": {"value": price, "currency": "$"}, "listPrice": {"value": list_price, "currency": "$"} if list_price else None,
            "stars": stars, "reviewsCount": reviews, "breadCrumbs": "Health & Household › Braces › Back Braces",
            "thumbnailImage": f"https://m.media-amazon.com/images/I/{asin}._AC_.jpg", "inStock": True, "inStockText": stock,
            "features": ["Adjustable straps", "Breathable fabric"], "description": "Posture corrector for men and women",
            "seller": {"name": "FixCo Store", "id": "A1", "averageRating": 4.8},
            "bestsellerRanks": [{"rank": rank, "category": "Back Braces"}, {"rank": rank * 40, "category": "Health & Household"}],
            "attributes": [{"key": "Date First Available", "value": "March 3, 2023"}], "monthlyPurchaseVolume": "2K+ bought in past month"}


def source(price_a=29.99):
    rows = [row("B0AAAAAAA1", "Posture Corrector Pro", price_a, 3, list_price=39.99),
            row("B0AAAAAAA2", "Back Brace Classic", 19.99, 1, stock="Only 4 left in stock - order soon."),
            row("B0AAAAAAA3", "Upper Back Straightener", 24.5, 12, brand="ZQKLM"), {"error": "blocked", "url": "x"}]
    calls = []

    async def call(actor, run_input, max_items, timeout_s, max_usd):
        calls.append((actor, run_input))
        return [dict(r) for r in rows]
    return call, calls


def test_parsers():
    assert bsr({"bestsellerRanks": "#1,234 in Kitchen & Dining (See Top 100) #5 in Spatulas"}) == [
        {"rank": 1234, "category": "Kitchen & Dining"}, {"rank": 5, "category": "Spatulas"}]
    assert bought_past_month({"monthlyPurchaseVolume": "2K+ bought in past month"}) == 2000
    p = norm_product(row("B0AAAAAAA1", "X", 29.99, 3, list_price=39.99), "https://www.amazon.com")
    assert p["variants"][0]["compareAt"] == 39.99 and p["createdAt"].startswith("2023-03-03") and p["productType"] == "Back Braces"


def test_amazon_two_runs():
    sink = Sink()
    call, calls = source()
    inp = {"platform": "amazon", "keywords": ["posture corrector"], "level": "smart", "productsPerStore": 3}
    ctx = sink.ctx(FakeHttp({}), datetime(2026, 12, 1, tzinfo=timezone.utc))
    ctx.extras["call_actor"] = call
    asyncio.run(run(dict(inp), ctx))
    assert calls[0][0] == "junglee/amazon-crawler"
    assert calls[0][1]["categoryOrProductUrls"] == [{"url": "https://www.amazon.com/s?k=posture+corrector"}]
    s = sink.of("store_summary")[0]
    assert s["platform"] == "amazon" and s["status"] == "ok"
    prods = sink.of("product")
    assert len(prods) == 3                              # Amazon's own matches are not filtered again
    assert s["bestSellers"]["top"][0]["handle"] == "B0AAAAAAA2"   # BSR #1 in Back Braces leads the sales ranking
    a2 = next(p for p in prods if p["handle"] == "B0AAAAAAA2")
    assert a2["salesRank"] == 1 and a2["platformData"]["boughtPastMonth"] == 2000
    assert all(p["analysisLevel"] == "quick" for p in prods) and not sink.charges.get("product-deep")
    assert prods[0]["economics"]["breakEvenRoas"]      # Amazon fee assumptions applied

    before = sum(sink.charges.values())
    call2, _ = source(24.99)
    ctx2 = sink.ctx(FakeHttp({}), datetime(2026, 12, 2, tzinfo=timezone.utc))
    ctx2.extras["call_actor"] = call2
    asyncio.run(run(dict(inp), ctx2))
    assert [e for e in sink.of("change_event") if e.get("handle") == "B0AAAAAAA1"], "price drop must be detected"
    assert sum(sink.charges.values()) - before < 3


def test_amazon_without_runtime():
    sink = Sink()
    asyncio.run(run({"platform": "amazon", "keywords": ["mug"]}, sink.ctx(FakeHttp({}), datetime(2026, 12, 1, tzinfo=timezone.utc))))
    e = sink.of("store_error")[0]
    assert e["status"] == "not_amazon_or_unreachable" and e["productsStatus"] == "needs_apify_runtime" and not sink.charges
