"""China Sourcing Spy: finds the Chinese factories behind a product and decides whether it can make money.

Pipeline per target product: resolve the product (URL, image or keyword) -> 1688 image search + 1688 / Alibaba / Taobao
keyword search (source Actors in the customer's account) -> image fingerprints -> same-product groups -> factory score ->
landed cost per market -> profit -> best first order -> risk radar -> source trend radar -> price monitoring and alerts."""
from __future__ import annotations

import asyncio
import html
import json
import re
from datetime import datetime, timezone
from urllib.parse import unquote, urlparse

from ..core import alerts as AL
from ..core import brand as BR
from ..core.assist import Budget
from ..core.text import sha, strip_html
from . import intel as I
from . import sources as S

PRICES = {"product-sourced": 0.02, "supplier-offer": 0.002}
EV_TARGET, EV_OFFER = "product-sourced", "supplier-offer"
IMG = re.compile(r"\.(jpe?g|png|webp|gif)(\?|$)|alicdn\.com|/images?/", re.I)
DEST_ALIAS = {"GB": "UK", "KSA": "SA", "UAE": "AE"}
HIST = ("source", "unitUsd", "moq", "stock", "sold", "sold30d", "title", "relevance")


def _list(v):
    return [x.strip() for x in (v if isinstance(v, list) else [v] if v else []) if isinstance(x, str) and x.strip()]


def _meta(page: str, *names) -> str | None:
    for n in names:
        m = re.search(r"<meta[^>]+(?:property|name|itemprop)=[\"']%s[\"'][^>]+content=[\"']([^\"']+)" % re.escape(n), page, re.I) or \
            re.search(r"<meta[^>]+content=[\"']([^\"']+)[\"'][^>]+(?:property|name|itemprop)=[\"']%s[\"']" % re.escape(n), page, re.I)
        if m:
            return html.unescape(m.group(1)).strip()
    return None


async def resolve(raw: str, ctx, inp: dict) -> dict:
    t = {"input": raw, "kind": "keyword", "title": None, "image": None, "sellPrice": None, "sellCurrency": inp.get("sellCurrency") or "USD",
         "url": None, "keyword": None}
    if not raw.startswith("http"):
        t["keyword"] = t["title"] = raw
        return t
    if IMG.search(urlparse(raw).path) or "alicdn.com" in raw:
        t.update(kind="image", image=raw)
        return t
    t.update(kind="url", url=raw)
    path = urlparse(raw).path
    try:
        if "/products/" in path:   # Shopify: the product JSON is public
            _, txt, _ = await ctx.http.get(raw.split("?")[0].rstrip("/") + ".json", tries=2)
            p = (json.loads(txt or "{}") or {}).get("product") or {}
            if p:
                v = (p.get("variants") or [{}])[0]
                t.update(title=p.get("title"), image=((p.get("images") or [{}])[0] or {}).get("src"), sellPrice=float(v.get("price") or 0) or None)
                return t
        _, page, _ = await ctx.http.get(raw, accept="text/html", tries=2)
        page = page or ""
        t["title"] = _meta(page, "og:title", "twitter:title") or (re.search(r"<title>(.*?)</title>", page, re.S | re.I) or [None, None])[1]
        t["image"] = _meta(page, "og:image", "twitter:image")
        price = _meta(page, "product:price:amount", "og:price:amount", "price")
        cur = _meta(page, "product:price:currency", "og:price:currency", "priceCurrency")
        if not price:
            m = re.search(r'"price"\s*:\s*"?(\d+(?:\.\d+)?)"?', page)
            price = m.group(1) if m else None
            m = re.search(r'"priceCurrency"\s*:\s*"([A-Z]{3})"', page)
            cur = cur or (m.group(1) if m else None)
        t["sellPrice"] = float(price) if price else None
        t["sellCurrency"] = cur or t["sellCurrency"]
        t["title"] = strip_html(t["title"] or "")[:200] or None
    except Exception as e:   # noqa: BLE001 - blocked pages fall back to the URL words
        t["resolveError"] = str(e)[:120]
    if not t["title"]:
        words = re.sub(r"[-_/]+", " ", unquote(path)).split()
        t["title"] = " ".join(w for w in words if not re.fullmatch(r"(dp|gp|product|products|item|itm|listing|p|[A-Z0-9]{10}|\d+)", w))[:120] or None
        t["note"] = "page not readable: searched with the words of the URL; add an image URL for exact matching"
    return t


STOP = set("men men's mens women women's womens kids unisex new hot sale best 2024 2025 2026 the a an and with for of in "
           "black white grey gray natural light dark blue red green pink beige brown navy small medium large xl size sole "
           "pack set pcs piece pieces color colour style".split())


def _kw(text: str | None, n: int = 4) -> str | None:
    """Short generic search phrase: marketplaces return nothing for long, branded or colour-specific titles."""
    if not text:
        return None
    words = [w for w in re.sub(r"[|,:;()\[\]\-–/&+]+", " ", text).split() if w.lower() not in STOP and not re.search(r"\d", w)]
    return " ".join(words[:n]) or None


async def _source(call, actor, run_input, max_items, inp, norm):
    try:
        rows = await call(actor, run_input, max_items, int(inp.get("sourceTimeoutSecs") or 600), float(inp.get("sourceMaxUsd") or 1.0))
        return norm(rows), None
    except Exception as e:   # noqa: BLE001 - one failing source must not stop the others
        return [], f"{actor}: {str(e)[:160]}"


def _cn_kw(text: str | None, n: int = 10) -> str | None:
    """Chinese search phrase from the title of the closest 1688 photo match (1688 search works best in Chinese)."""
    cjk = "".join(I.CJK.findall(text or ""))
    return cjk[:n] or None


async def source_target(t: dict, call, inp: dict) -> tuple[list[dict], list[str]]:
    srcs = set(_list(inp.get("sources")) or S.ALL)
    per = max(3, min(int(inp.get("offersPerSource") or 10), 50))
    offers, errors = [], []
    if t.get("image") and "1688-image" in srcs:
        o, e = await _source(call, S.IMAGE_1688, S.input_1688_image([t["image"]], per, inp), per * 3, inp, S.norm_1688_image)
        offers += o
        errors += [e] if e else []
    top = sorted((o for o in offers if o.get("via") == "image"), key=lambda o: int(o.get("similarityRank") or 99))
    kw = (t.get("keyword") or _kw(t.get("title"))) or next((_kw(o.get("titleEn")) for o in top if o.get("titleEn")), None)
    cn = None if t.get("keyword") else next((_cn_kw(o.get("title")) for o in top if _cn_kw(o.get("title"))), None)
    t["searchKeyword"], t["searchKeywordCn"] = kw, cn
    jobs = []
    if (cn or kw) and "1688" in srcs:
        jobs.append((cn or kw, _source(call, S.KEYWORD_1688, S.input_1688(cn or kw, per, inp), per, inp, S.norm_1688)))
    if kw and "alibaba" in srcs:
        jobs.append((kw, _source(call, S.ALIBABA, S.input_alibaba(kw, per, inp), per, inp, S.norm_alibaba)))
    if kw and "taobao" in srcs:
        jobs.append((cn or kw, _source(call, S.TAOBAO, S.input_taobao(cn or kw, per, inp), max(10, per), inp, S.norm_taobao)))
    for (q, _), (o, e) in zip(jobs, await asyncio.gather(*(j for _, j in jobs))):
        offers += [dict(x, query=q) for x in o]
        errors += [e] if e else []
    seen, uniq = set(), []
    for o in offers:
        k = (o["source"], o["offerId"])
        if k not in seen:
            seen.add(k)
            uniq.append(o)
    return uniq, errors


def analyse(t: dict, offers: list[dict], hashes: dict, inp: dict) -> dict:
    dests = [DEST_ALIAS.get(d.upper(), d.upper()) for d in _list(inp.get("destinations"))] or ["US", "SA", "AE", "UK", "EU"]
    main = dests[0]
    sell_usd = float(inp["sellPriceUsd"]) if inp.get("sellPriceUsd") else (
        round(t["sellPrice"] * I.fx(t.get("sellCurrency"), inp), 2) if t.get("sellPrice") else None)
    th = hashes.get(t.get("image") or "")
    for o in offers:
        o["unitUsd"] = I.usd(I.unit_price_at(o, int(o.get("moq") or 1)), o["currency"], inp)
        o["_hash"] = hashes.get(o.get("image") or "")
        if th is not None and o["_hash"] is not None:
            o["imageDistance"] = I.hamming(th, o["_hash"])
            o["matchesYourProduct"] = o["imageDistance"] <= int(inp.get("maxImageDistance") or 10)
    # what the product IS, from 1688's own photo search: keyword hits that share none of these words are homonyms
    # ("wool runner" shoe vs "wool runner" rug), so they cannot become the best supplier
    vocab = {w for o in sorted((o for o in offers if o.get("via") == "image"), key=lambda o: int(o.get("similarityRank") or 99))[:3]
             for w in re.findall(r"[a-z]{4,}", (o.get("titleEn") or "").lower()) if w not in STOP}
    for o in offers:
        o["relevance"] = I.relevance(o, t.get("kind"), int(inp.get("maxImageDistance") or 10))
        if vocab and t.get("kind") != "keyword" and o.get("via") != "image" and o["relevance"] < 1 and o["source"] != "1688" \
                and not vocab & set(re.findall(r"[a-z]{4,}", f"{o.get('titleEn') or ''} {o.get('title') or ''}".lower())):
            o["relevance"] = min(o["relevance"], 0.45)
    groups = I.same_product_groups(offers)
    cheapest = {g["cheapest"]["offerId"] for g in groups if g.get("cheapest")}
    weight_default = float(inp.get("unitWeightKg") or 0.5)
    rel = [o for o in offers if o["relevance"] >= 0.5]
    lowest = min((o["unitUsd"] for o in rel if o.get("unitUsd") and o["source"] != "taobao"), default=None)
    for o in offers:
        o["factory"] = I.factory_score(o, o["offerId"] in cheapest)
        if o.get("unitUsd"):
            o["landed"] = I.landed(o["unitUsd"], float(o.get("weightKg") or weight_default), main, inp)
            o["profit"] = I.profit(sell_usd, o["landed"]["landedUsd"], inp)
        price_s = min(100, 100 * lowest / o["unitUsd"]) if lowest and o.get("unitUsd") else 0
        o["rankScore"] = round(0.40 * o["relevance"] * 100 + 0.25 * price_s + 0.25 * o["factory"]["score"]
                               + 0.10 * min(100, (o.get("repeatRate") or 0) * 300) - (30 if o["source"] == "taobao" else 0), 1)
    ranked = sorted((o for o in offers if o.get("unitUsd")), key=lambda o: -o["rankScore"])
    relevant = [o for o in ranked if o["relevance"] >= 0.5]
    best = relevant[0] if relevant else None
    factory_pick = next((o for o in relevant if o["factory"]["score"] >= 50), None)
    exact = [o.get("titleEn") or "" for o in ranked if o.get("matchesYourProduct")]
    text = " ".join(filter(None, [t.get("title"), t.get("searchKeyword")] + (exact or [o.get("titleEn") or "" for o in ranked[:3]])))
    per_dest = []
    if best:
        w = float(best.get("weightKg") or weight_default)
        for d in dests:
            lc = I.landed(best["unitUsd"], w, d, inp)
            per_dest.append(dict(lc, profit=I.profit(sell_usd, lc["landedUsd"], inp)))
    prices = sorted(o["unitUsd"] for o in relevant if o["source"] != "taobao")
    return {"dests": dests, "sellUsd": sell_usd, "groups": groups, "ranked": ranked, "relevant": relevant, "best": best, "factoryPick": factory_pick,
            "perDestination": per_dest, "orderPlan": I.order_plan(best, sell_usd, main, inp) if best else None,
            "risk": I.risks(text, dests, offers),
            "priceRange": {"lowUsd": prices[0], "medianUsd": prices[len(prices) // 2], "highUsd": prices[-1]} if prices else None}


def _brief(o: dict | None) -> dict | None:
    if not o:
        return None
    return {"source": o["source"], "offerId": o["offerId"], "title": o.get("titleEn") or o.get("title"), "url": o["url"], "unitUsd": o.get("unitUsd"),
            "moq": o.get("moq"), "supplier": (o.get("supplier") or {}).get("name"), "factory": o["factory"]["verdict"],
            "factoryScore": o["factory"]["score"], "matchesYourProduct": o.get("matchesYourProduct"),
            "landedUsd": (o.get("landed") or {}).get("landedUsd"), "relevance": o.get("relevance")}


def offer_record(t: dict, o: dict) -> dict:
    keep = ("source", "offerId", "title", "titleEn", "url", "image", "currency", "priceMin", "priceMax", "tiers", "moq", "sold", "sold30d",
            "repeatRate", "stock", "weightKg", "rating", "certifications", "supplier", "unitUsd", "factory", "imageDistance",
            "matchesYourProduct", "relevance", "via", "query", "landed", "profit", "rankScore")
    return {"recordType": "supplier_offer", "target": t["input"], "targetTitle": t.get("title"), **{k: o.get(k) for k in keep},
            "sameProductGroup": o.get("_group")}


async def run(inp: dict, ctx) -> dict:
    now = ctx.now or datetime.now(timezone.utc)
    BR.use("sourcing")
    budget = Budget(inp.get("maxBudgetUsd"), prices=PRICES)
    call = (ctx.extras or {}).get("call_actor")
    targets = _list(inp.get("products")) + _list(inp.get("productUrls")) + _list(inp.get("imageUrls")) + _list(inp.get("keywords"))
    targets = list(dict.fromkeys(targets))[: int(inp.get("maxProducts") or 20)]
    report = {"generatedAt": now.isoformat(), "targets": [], "errors": []}
    if not call:
        await ctx.push([{"recordType": "error", "status": "needs_apify_runtime"}], None)
        return report
    if not targets:
        await ctx.push([{"recordType": "error", "status": "no_input", "hint": "add product URLs, image URLs or keywords"}], None)
        return report
    comp = [await resolve(u, ctx, inp) for u in _list(inp.get("competitorProductUrls"))]
    fired = []
    for raw in targets:
        t = await resolve(raw, ctx, inp)
        offers, errors = await source_target(t, call, inp)
        report["errors"] += errors
        imgs = [t.get("image")] + [o.get("image") for o in offers[:80]] + [c.get("image") for c in comp]
        hashes = await I.fingerprints([u for u in imgs if u]) if inp.get("imageFingerprints", True) else {}
        a = analyse(t, offers, hashes, inp)
        key = "sourcing-" + sha((t.get("url") or t.get("image") or t.get("keyword") or raw).lower())[:16]
        prev = (await ctx.kv_get(key)) or {} if inp.get("trackHistory", True) else {}
        prev_offers = prev.get("offers") or {}
        events = I.diff_offers(prev_offers, offers, float(inp.get("minPriceChangePct") or 3))
        trend = I.trend(offers, prev_offers)
        comp_matches = []
        for c in comp:
            ch = hashes.get(c.get("image") or "")
            if ch is None:
                continue
            hits = sorted((o for o in offers if o.get("_hash") is not None and I.hamming(ch, o["_hash"]) <= 10),
                          key=lambda o: o.get("unitUsd") or 9e9)
            if hits:
                comp_matches.append({"competitor": c["input"], "competitorTitle": c.get("title"), "likelySources": [_brief(o) for o in hits[:5]],
                                     "read": "same product photo found at these suppliers: the competitor most likely buys here"})
        summary = {"recordType": "sourcing_summary", "target": t["input"], "title": t.get("title"), "image": t.get("image"),
                   "searchKeyword": t.get("searchKeyword"), "searchKeywordCn": t.get("searchKeywordCn"), "sellPriceUsd": a["sellUsd"],
                   "offersFound": len(offers), "relevantOffers": len(a["relevant"]),
                   "offersBySource": {s: sum(1 for o in offers if o["source"] == s) for s in ("1688", "alibaba", "taobao")},
                   "exactMatches": sum(1 for o in offers if o.get("matchesYourProduct")),
                   "bestSupplier": _brief(a["best"]), "bestFactory": _brief(a["factoryPick"]),
                   "cheapest": _brief(min((o for o in a["relevant"] if o["source"] != "taobao"), key=lambda o: o["unitUsd"], default=None)),
                   "sourcePriceRangeUsd": a["priceRange"], "landedCostByMarket": a["perDestination"], "firstOrder": a["orderPlan"],
                   "sameProductGroups": a["groups"][:10], "risk": a["risk"], "sourceTrend": trend, "competitorSources": comp_matches,
                   "changesSinceLastRun": events, "isFirstRun": not prev_offers,
                   "note": t.get("note") or (None if a["relevant"] else "no offer matched this product confidently; add a clear product photo or a short keyword"),
                   "fxAssumption": {"cnyPerUsd": round(1 / I.fx("CNY", inp), 3)}, "errors": errors or None, "fetchedAt": now.isoformat()}
        if budget.affordable(EV_TARGET, 1) < 1:
            report["errors"].append("budget exhausted")
            break
        await ctx.push([summary], EV_TARGET)
        budget.add(EV_TARGET, 1)
        changed = {e.get("offerId") for e in events}
        rows = [offer_record(t, o) for o in a["ranked"][: int(inp.get("offersPerProduct") or 30)]
                if not prev_offers or f"{o['source']}:{o['offerId']}" not in prev_offers or o["offerId"] in changed]
        n = budget.affordable(EV_OFFER, len(rows))
        if n:
            stored = await ctx.push(rows[:n], EV_OFFER)
            budget.add(EV_OFFER, stored)
        if events and inp.get("emitChangeEvents", True):
            await ctx.push([dict(e, recordType="change_event", target=t["input"]) for e in events], None)
        if inp.get("trackHistory", True):
            await ctx.kv_set(key, {"offers": {f"{o['source']}:{o['offerId']}": {k: o.get(k) for k in HIST}
                                              for o in offers}, "updatedAt": now.isoformat()})
        fired += [dict(e, store="China sourcing") for e in events if e["type"] in ("factory_price_drop", "new_cheaper_supplier", "factory_out_of_stock", "moq_change")]
        report["targets"].append({k: summary[k] for k in ("target", "title", "sellPriceUsd", "offersFound", "exactMatches", "bestSupplier",
                                                           "bestFactory", "firstOrder", "risk")} | {"marketProfit": [
                                                               {"destination": d["destination"], "landedUsd": d["landedUsd"],
                                                                "contribution": (d.get("profit") or {}).get("contributionPerOrder"),
                                                                "breakEvenRoas": (d.get("profit") or {}).get("breakEvenRoas")} for d in a["perDestination"]]})
    dest = {k: inp.get(k) for k in ("webhookUrl", "slackWebhookUrl", "discordWebhookUrl", "telegramBotToken", "telegramChatId")}
    dest["email"] = inp.get("alertEmail")
    report["alertsDelivered"] = await AL.deliver(fired, dest, ctx.send_email) if fired else []
    report["billing"] = budget.receipt()
    if ctx.save_file:
        await ctx.save_file("AGENT_SUMMARY", json.dumps(report, ensure_ascii=False, default=str), "application/json")
        await ctx.save_file("REPORT", html_report(report), "text/html")
    return report


def html_report(r: dict) -> str:
    rows = []
    for t in r["targets"]:
        b, f, op = t.get("bestSupplier") or {}, t.get("bestFactory") or {}, t.get("firstOrder") or {}
        mk = "".join(f"<li>{html.escape(str(m['destination']))}: landed ${m['landedUsd']}, contribution {m['contribution']}, "
                     f"break-even ROAS {m['breakEvenRoas']}</li>" for m in t.get("marketProfit") or [])
        rows.append(f"<section><h2>{html.escape(str(t.get('title') or t['target']))}</h2>"
                    f"<p>{t['offersFound']} offers, {t['exactMatches']} exact photo matches. Sell price: ${t.get('sellPriceUsd')}</p>"
                    f"<p><b>Best supplier:</b> <a href='{html.escape(str(b.get('url')))}'>{html.escape(str(b.get('supplier')))}</a> "
                    f"(${b.get('unitUsd')}, MOQ {b.get('moq')}, {b.get('factory')})</p>"
                    f"<p><b>Best factory:</b> {html.escape(str(f.get('supplier')))} (score {f.get('factoryScore')})</p>"
                    f"<p><b>First order:</b> {op.get('quantity')} units, cash ${op.get('cashNeededUsd')}</p><ul>{mk}</ul>"
                    f"<p><b>Risk:</b> {(t.get('risk') or {}).get('level')}</p></section>")
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>{BR.name()} report</title><style>body{{font-family:system-ui;"
            f"max-width:900px;margin:auto;padding:16px}}section{{border:1px solid #ddd;border-radius:8px;padding:12px;margin:12px 0}}</style>"
            f"</head><body><h1>{BR.name()} report</h1>{''.join(rows)}<footer>Generated by <a href='{BR.url()}'>{BR.name()}</a></footer></body></html>")
