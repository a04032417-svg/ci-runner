"""China Sourcing Spy: sources -> fingerprints -> factory score -> landed cost -> profit -> order plan -> risks -> monitoring."""
import asyncio
import io
from datetime import datetime, timezone

from fixtures import FakeHttp
from test_engine import Sink

from commerce_intel.sourcing import intel as I
from commerce_intel.sourcing import run as R


def rows_for(actor, price=12.0):
    if actor.startswith("crawleast"):
        return [{"imageResult": {"imageUrl": "https://shop.example/brace.jpg", "results": [
            {"offerId": "111", "titleCn": "矫正带", "titleEn": "Posture corrector back brace", "imageUrl": "https://cbu01.alicdn.com/a.jpg",
             "price": {"min": price, "max": 15}, "quantityPrices": [{"minQuantity": 2, "price": price}, {"minQuantity": 500, "price": price - 3}],
             "moq": 2, "bookedCount": 900, "weightKg": 0.2, "city": "深圳", "supplierRepeatRate3m": 0.35,
             "supplier": {"companyName": "深圳市矫正用品厂", "isSuperFactory": True, "scores": {"service": 4.8}}},
            {"offerId": "222", "titleEn": "Posture corrector", "imageUrl": "https://cbu01.alicdn.com/b.jpg", "priceYuan": 18, "moq": 10,
             "supplier": {"companyName": "义乌市优品贸易有限公司"}, "city": "义乌"}]}}]
    if actor.startswith("zen-studio/1688"):
        return [{"offerId": "333", "title": "背部矫正带", "detailUrl": "https://detail.1688.com/offer/333.html", "images": ["https://cbu01.alicdn.com/c.jpg"],
                 "price": {"min": 9.5, "max": 11, "currency": "CNY"}, "minOrderQuantity": 50, "orderCount": 1200, "saledCount": 30000,
                 "province": "广东", "city": "东莞", "supplier": {"companyName": "东莞护具制造有限公司", "bizType": "生产加工", "foundedYear": 2012,
                                                              "flags": {"isFactory": True}}}]
    if actor.startswith("zen-studio/alibaba"):
        return [{"keyword": "x", "product": {"productId": "A1", "title": "Adjustable Posture Corrector", "url": "https://www.alibaba.com/p/A1",
                 "images": ["https://s.alicdn.com/d.jpg"], "price": "$1.80-2.50", "moq": "Min. order: 100 pieces"},
                 "supplier": {"companyId": "C1", "name": "Hebei Medical Trading Co., Ltd.", "country": "CN", "goldSupplierYears": 6}}]
    if actor.startswith("zen-studio/taobao"):
        return [{"itemId": "T1", "title": "矫正带", "url": "https://item.taobao.com/item.htm?id=T1", "mainPictureUrl": "https://img.alicdn.com/e.jpg",
                 "price": 25, "priceCurrency": "CNY", "totalSold": 5000, "shop": {"shopName": "护具旗舰店"}}]
    return []


def run_sourcing(inp, price=12.0, sink=None, now=datetime(2026, 12, 1, tzinfo=timezone.utc), hashes=None):
    sink = sink or Sink()
    calls = []

    async def call(actor, run_input, max_items, timeout_s, max_usd):
        calls.append((actor, run_input))
        return rows_for(actor, price)

    async def fake_fp(urls, **kw):
        return hashes or {}
    I.fingerprints, orig = fake_fp, I.fingerprints
    ctx = sink.ctx(FakeHttp({}), now)
    ctx.extras["call_actor"] = call
    try:
        report = asyncio.run(R.run(dict(inp), ctx))
    finally:
        I.fingerprints = orig
    return sink, calls, report


def test_dhash_and_hamming():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), (200, 10, 10)).save(buf, "PNG")
    h = I.dhash(buf.getvalue())
    assert h is not None and I.hamming(h, h) == 0


def test_full_sourcing_pipeline():
    hashes = {"https://shop.example/brace.jpg": 0b1010, "https://cbu01.alicdn.com/a.jpg": 0b1011, "https://cbu01.alicdn.com/b.jpg": 0b1010,
              "https://cbu01.alicdn.com/c.jpg": (1 << 63) - 1}
    inp = {"products": ["https://shop.example/brace.jpg"], "keywords": [], "sellPriceUsd": 29.99, "destinations": ["US", "SA"],
           "capitalUsd": 1500, "expectedUnitsPerDay": 4}
    sink, calls, rep = run_sourcing(inp, hashes=hashes)
    assert [c[0] for c in calls][0] == "crawleast/1688-image-search-scraper" and len(calls) == 4   # image first, then 3 keyword sources
    s = sink.of("sourcing_summary")[0]
    assert s["exactMatches"] == 2 and s["bestSupplier"]["offerId"] == "111" and s["bestFactory"]["factory"] in ("factory", "likely factory")
    o111 = next(o for o in sink.of("supplier_offer") if o["offerId"] == "111")
    o222 = next(o for o in sink.of("supplier_offer") if o["offerId"] == "222")
    assert o111["factory"]["score"] > o222["factory"]["score"] and "Yiwu" in " ".join(o222["factory"]["evidence"])
    us = next(d for d in s["landedCostByMarket"] if d["destination"] == "US")
    sa = next(d for d in s["landedCostByMarket"] if d["destination"] == "SA")
    assert sa["vatUsd"] > 0 and us["vatUsd"] == 0 and us["profit"]["breakEvenRoas"]
    assert s["firstOrder"]["quantity"] and s["firstOrder"]["cashNeededUsd"] <= 1500
    assert any("FDA" in c for c in s["risk"]["certifications"].get("US", [])) or s["risk"]["flags"] is not None
    assert s["sourceTrend"] and s["sameProductGroups"]
    assert sink.charges["product-sourced"] == 1 and sink.charges["supplier-offer"] >= 4
    # second run: factory price drops -> event, only changed offers are charged again
    before = sink.charges["supplier-offer"]
    run_sourcing(inp, price=9.0, sink=sink, now=datetime(2026, 12, 2, tzinfo=timezone.utc), hashes=hashes)
    ev = [e for e in sink.of("change_event") if e["type"] == "factory_price_drop"]
    assert ev and ev[0]["offerId"] == "111"
    assert sink.charges["supplier-offer"] - before == 1


def test_risk_radar_and_keyword_input():
    r = I.risks("Disney Frozen kids rechargeable night light", ["US", "EU"], [])
    kinds = {f["risk"] for f in r["flags"]}
    assert r["level"] == "high" and {"brand_or_character", "shipping_restricted"} <= kinds and "CPC (CPSIA)" in r["certifications"]["US"]
    sink, calls, _ = run_sourcing({"keywords": ["posture corrector"], "sources": ["1688", "alibaba"]})
    assert [c[0] for c in calls] == ["zen-studio/1688-wholesale-scraper", "zen-studio/alibaba-scraper"]


def test_image_search_enriched_shape_and_keyword():
    from commerce_intel.sourcing import sources as S
    rows = [{"type": "imageResult", "queryImage": {"url": "https://x/y.png"}, "status": "ok", "results": [
        {"offerId": "9", "titleCn": "鞋", "titleEn": "Wool sneakers", "images": ["https://cbu01.alicdn.com/z.jpg"], "price": {"min": 15.4, "max": 17.4},
         "supplierRepeatRate3m": 0.27, "isSuperFactory": True, "supplier": {"companyName": "鞋厂", "cardType": "factory", "isFactoryInspected": True,
                                                                             "scores": {"repeatRate3m": "26.85%"}}}]}]
    o = S.norm_1688_image(rows)[0]
    assert o["image"].endswith("z.jpg") and o["supplier"]["isFactory"] and o["supplier"]["isSuperFactory"] and o["supplier"]["inspected"]
    assert R._kw("Men's Wool Runner - Natural Grey (Light Grey Sole)") == "Wool Runner"
    assert I.risks("rubber-soled wool sneakers", ["US"], [])["certifications"] == {}
    wig = {"source": "1688", "title": "假发批发", "query": "羊毛跑鞋", "imageDistance": 37}
    rug = {"source": "alibaba", "title": "Wool Jute Kilim Rug", "query": "wool runner", "imageDistance": 25}
    shoe = {"source": "1688", "title": "羊毛跑鞋男", "query": "羊毛跑鞋", "via": "keyword"}
    assert I.relevance(wig, "url") < 0.5 and I.relevance(rug, "url") < 0.5 and I.relevance(shoe, "url") >= 0.5


def test_homonym_offer_is_not_best_supplier():
    rows = {"crawleast/1688-image-search-scraper": [{"results": [
                {"offerId": "1", "titleEn": "Men's Casual Sneakers Breathable Shoes", "images": ["https://cbu01.alicdn.com/s.jpg"],
                 "price": {"min": 30}, "similarityRank": 1, "supplier": {"companyName": "鞋厂", "cardType": "factory"}}]}],
            "zen-studio/alibaba-scraper": [{"product": {"productId": "R1", "title": "Modern Wool Runner Rug", "url": "https://a/r",
                                                       "price": "$3.50"}, "supplier": {"name": "Rug Co"}}]}

    async def call(actor, run_input, max_items, timeout_s, max_usd):
        return rows.get(actor, [])
    sink = Sink()
    ctx = sink.ctx(FakeHttp({}), datetime(2026, 12, 1, tzinfo=timezone.utc))
    ctx.extras["call_actor"] = call

    async def fp(urls, **kw):
        return {}
    I.fingerprints, orig = fp, I.fingerprints
    try:
        asyncio.run(R.run({"products": ["https://cdn.example/runner.png"], "sources": ["1688-image", "alibaba"], "sellPriceUsd": 110}, ctx))
    finally:
        I.fingerprints = orig
    s = sink.of("sourcing_summary")[0]
    assert s["bestSupplier"]["offerId"] == "1" and s["sourcePriceRangeUsd"]["lowUsd"] > 3.5
