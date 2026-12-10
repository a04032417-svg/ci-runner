"""Unit tests for the intelligence modules (no network)."""
from datetime import datetime, timezone

from fixtures import COL_ALL, COL_BEST, COL_NEW, HOME, PRODUCT_PAGE, ROBOTS, catalog_a, prod

from commerce_intel.core import alerts as AL
from commerce_intel.core.assist import Budget, intents
from commerce_intel.core.robots import Robots
from commerce_intel.core.text import extract_rating, image_stem
from commerce_intel.intel import deep as D
from commerce_intel.intel import market as MK
from commerce_intel.intel import metrics as A
from commerce_intel.intel import research as RS
from commerce_intel.intel import signals as SG
from commerce_intel.intel.trust import trust_score
from commerce_intel.platforms.shopify import discover as DS
from commerce_intel.platforms.shopify import storefront as S

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)


def norm(raw):
    p = S.norm_product(raw, "https://x.com")
    p["_m"] = A.product_metrics(p, NOW)
    return p


def test_robots_and_parsers():
    r = Robots(ROBOTS)
    assert not r.allowed("/collections/all?sort_by=best-selling") and r.allowed("/collections/all")
    assert Robots("User-agent: *\nDisallow: /a\nAllow: /a/b").allowed("/a/b/c")
    h = S.analyze_homepage(HOME)
    assert {"Klaviyo", "Judge.me", "Intelligems", "Afterpay"} <= {a["name"] for a in h["apps"]}
    assert h["freeShippingThreshold"]["amount"].startswith("$75") and h["marketSelectorCountries"] == 3
    assert S.detect_default_sort(COL_ALL)[0] == "best-selling" and S.detect_default_sort(COL_NEW)[0] == "created-descending"
    assert S.detect_default_sort(COL_BEST)[0] is None
    assert extract_rating(PRODUCT_PAGE % 57) == {"rating": 4.8, "reviews": 57, "source": "json-ld"}


def test_trust_flags():
    ps = [norm(prod(i, f"Item {i}", 20, compare=45)) for i in range(1, 7)]
    ps[0]["_src"] = {"likelySource": "aliexpress_dropship", "confidence": "high", "signals": ["x"]}
    pages = {"p1": {"liveStock": {"unitsLeftMessage": 3}, "tactics": {"urgency_countdown": "ends in"},
                    "statedOrigin": {"country": "Italy", "evidence": "Made in Italy"}},
             "p2": {"liveStock": {"unitsLeftMessage": 3}, "tactics": {"urgency_countdown": "ends in"}}}
    apps = [{"name": "FOMO", "category": "social_proof_popup"}, {"name": "Ali Reviews", "category": "imported_reviews"}]
    t = trust_score(ps, pages, apps, {"promotions": {"discountedShare": 1.0}}, {})
    flags = {f["flag"] for f in t["flags"]}
    assert {"social_proof_popups", "imported_reviews_app", "evergreen_countdown", "scripted_low_stock",
            "inflated_reference_prices", "always_on_sale", "origin_claim_conflict"} <= flags
    assert t["score"] < 40 and t["grade"] == "F"


def test_signals_leaks_velocity_forecast_time_machine():
    raw = prod(9, "Draft Jacket", 0, avail=(False, False, False), created="2026-11-28T00:00:00Z")
    raw["tags"] = ["coming soon"]
    lk = SG.leak_radar([norm(raw)], {"c": ["p1"]}, 1, 1, [], NOW)
    assert lk["items"][0]["confidence"] == "high" and {r["signal"] for r in lk["items"][0]["reasons"]} >= {
        "telling_tags", "new_and_not_yet_stocked", "placeholder_price", "not_in_any_collection"}
    v = SG.sales_velocity([["2026-12-01T00:00:00+00:00", 100], ["2026-12-02T00:00:00+00:00", 80],
                           ["2026-12-03T00:00:00+00:00", 90]], NOW)
    assert v["unitsSoldPerDay"] == 20.0 and v["daysToStockout"] == 4.5
    ps = [norm(prod(i, f"P{i}", 10, created=f"2026-{m:02d}-03T10:00:00Z")) for i, m in enumerate(range(1, 12), 1)]
    nl = SG.next_launch(ps, NOW)
    assert nl["rhythm"] == "monthly" and nl["prediction"] >= "2026-12-03" and nl["typicalHourStoreTime"] == 10
    ns = SG.next_sale([], NOW, 0.1)
    assert ns["basis"].startswith("retail calendar") and ns["nextRetailEvents"]
    raw2 = prod(20, "Winner", 30, created="2025-01-01T00:00:00Z")
    raw2["variants"][2]["created_at"] = "2025-03-01T00:00:00Z"
    tm = SG.time_machine([norm(raw2)], NOW)
    assert tm["variantExpansions"][0]["handle"] == "p20" and "p20" in tm["winnerSignals"]


def test_research_complaints_radar_grader():
    c = RS.complaints([{"rating": 2, "text": "Runs small, sizing is off"}, {"rating": 1, "text": "Took weeks to arrive"},
                       {"rating": 5, "text": "Super comfy and true to size"}])
    assert c["complaintThemes"][0]["theme"] in ("sizing", "shipping") and c["criticalReviews"] == 2
    rad = RS.supplier_radar({"title": "Bamboo Sock 3 Pack XL", "image": "https://cdn/x.jpg"}, {"likelySource": "aliexpress_dropship"}, 20)
    assert "Bamboo+Sock" in rad["links"]["aliexpress"] and rad["estimatedSupplierCost"]["high"] == 6.0
    page = D.analyze_product_page('<video src="a.mp4"></video><li>a</li><li>b</li><li>c</li> free shipping, 30-day returns'
                                  '<script type="application/ld+json">{"@type":"Product"}</script>')
    g = RS.grade_page(page, norm(prod(1, "Shoe", 50)))
    assert 0 < g["score"] < 100 and any(f["check"] == "size guide" for f in g["fixes"])


def test_market_matching_and_gaps():
    a = {"base": "https://a.com", "meta": {"currency": "USD"}, "products": [norm(prod(1, "Cloud Bamboo Sock Pack", 25, created="2026-01-01T00:00:00Z"))]}
    b = {"base": "https://b.com", "meta": {"currency": "USD"}, "products": [norm(prod(2, "Cloud Bamboo Sock Pack", 20, created="2025-06-01T00:00:00Z")),
                                                                         norm(prod(3, "Wool Beanie", 15, ptype="Hats"))]}
    groups = MK.match_products([a, b])
    g = next(x for x in groups if x["matchBasis"] == "similar_title")
    assert g["cheapestStore"] == "https://b.com" and g["priceSpreadPct"] == 25.0
    to = MK.trend_origin(g, NOW)
    assert to["originStore"] == "https://b.com" and to["copyChain"][1]["daysAfterOrigin"] > 180
    gaps = MK.catalog_gaps(a, [b], groups)
    assert gaps["missingProductTypes"][0]["productType"] == "hats" and gaps["pricePositioning"][0]["position"] == "above market"
    war = MK.price_war(g, {"https://a.com|p1": [["2026-11-01", 30], ["2026-11-10", 27], ["2026-11-20", 25]],
                           "https://b.com|p2": [["2026-11-05", 24], ["2026-11-15", 20]]}, 30)
    assert war["rounds"] == 3 and war["currentFloorPrice"] == 20


def test_alert_rules_budget_and_intents():
    assert AL.parse_rule("alert me when a top 20 best seller sells out") == {
        "events": ["product_sold_out", "variant_sold_out"], "source": "alert me when a top 20 best seller sells out", "rankTop": 20}
    r = AL.parse_rule("نبهني إذا خفض منافس سعر منتج أبيعه أكثر من 15٪")
    assert r["events"] == ["price_decrease"] and r["minChangePct"] == 15 and r["onlyMyCatalog"]
    assert AL.matches(r, {"type": "price_decrease", "changePct": -20, "inMyCatalog": True})
    assert not AL.matches(r, {"type": "price_decrease", "changePct": -20})
    b = Budget(0.02)
    assert b.affordable("store-analysed", 5) == 2
    b.add("store-analysed", 1)
    assert b.affordable("product-quick", 10) == 3
    assert intents("ما هي المنتجات الأكثر مبيعا")[0] == "best_sellers"


def test_discovery_helpers_and_stems():
    assert DS.brand_guesses("Allbirds")[0] == "allbirds.com" and "get-allbirds.com" not in DS.brand_guesses("Allbirds")
    assert DS.NOT_STORES.search("www.amazon.com") and not DS.NOT_STORES.search("shop-b.com")
    assert DS.store_keywords([norm(prod(i, "Bamboo Sock Pack", 10, ptype="Socks")) for i in range(3)]) == ["socks", "bamboo sock"]
    assert image_stem("https://cdn.shopify.com/x/S8a9f0c1d2e3f4a5b6c7d8e9f0a1b2c3dZ_600x.jpg?v=2") == "s8a9f0c1d2e3f4a5b6c7d8e9f0a1b2c3dz"
    assert catalog_a()
