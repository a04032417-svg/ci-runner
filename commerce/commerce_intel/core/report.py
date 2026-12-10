"""Shareable HTML report and a compact summary for AI agents."""
from __future__ import annotations

from html import escape

from . import brand

TOOL_URL = "https://apify.com/dar-data/shopify-spy"   # kept for compatibility; the live value is brand.url()
CSS = """body{font:14px/1.5 -apple-system,Segoe UI,Roboto,Arial,sans-serif;margin:0;background:#f6f7f9;color:#1d2330}
header{background:#111827;color:#fff;padding:22px 28px}header h1{margin:0;font-size:22px}header p{margin:4px 0 0;color:#cbd5e1}
main{max-width:1180px;margin:0 auto;padding:18px}section.store{background:#fff;border-radius:12px;padding:18px 22px;margin:0 0 22px;
box-shadow:0 1px 3px rgba(0,0,0,.06)}h2{margin:0 0 4px;font-size:20px}h3{margin:20px 0 8px;font-size:15px;color:#374151}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:12px 0}.kpi{background:#f3f4f6;
border-radius:10px;padding:10px 12px}.kpi b{display:block;font-size:20px}.kpi span{color:#6b7280;font-size:12px}
table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #eef0f3;
vertical-align:top}th{color:#6b7280;font-weight:600}.bar{background:#e5e7eb;border-radius:4px;height:8px;width:110px;display:inline-block}
.bar i{display:block;height:8px;border-radius:4px;background:#2563eb}.tag{display:inline-block;background:#eef2ff;color:#3730a3;
border-radius:999px;padding:1px 8px;margin:2px;font-size:12px}.warn{background:#fef2f2;color:#991b1b}.ok{background:#ecfdf5;color:#065f46}
ul{margin:6px 0 0 18px;padding:0}a{color:#2563eb;text-decoration:none}footer{text-align:center;color:#6b7280;font-size:12px;padding:16px}
.muted{color:#6b7280}"""


def _e(x) -> str:
    return escape("" if x is None else str(x))


def _bar(v, mx=100) -> str:
    try:
        w = max(0, min(100, round(float(v) / mx * 100)))
    except (TypeError, ValueError):
        return ""
    return f'<span class="bar"><i style="width:{w}%"></i></span> {_e(v)}'


def _table(rows: list[dict], cols: list[tuple[str, str]], link: str | None = "url", limit: int = 12) -> str:
    if not rows:
        return '<p class="muted">Nothing to show.</p>'
    head = "".join(f"<th>{_e(h)}</th>" for _, h in cols)
    body = []
    for r in rows[:limit]:
        cells = []
        for k, _ in cols:
            v = r.get(k)
            if k == "title" and link and r.get(link):
                cells.append(f'<td><a href="{_e(r[link])}" target="_blank" rel="noopener">{_e(v)}</a></td>')
            elif k in ("score", "momentum") and isinstance(v, (int, float)):
                cells.append(f"<td>{_bar(v)}</td>")
            elif isinstance(v, list):
                cells.append(f"<td>{_e(', '.join(map(str, v[:6])))}</td>")
            else:
                cells.append(f"<td>{_e(v)}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    return f"<table><tr>{head}</tr>{''.join(body)}</table>"


def _list(items) -> str:
    items = [i for i in items or [] if i]
    return "<ul>" + "".join(f"<li>{_e(i)}</li>" for i in items) + "</ul>" if items else '<p class="muted">Nothing to show.</p>'


def store_html(s: dict) -> str:
    k = s.get("kpis") or {}
    t, h, mk = s.get("trust") or {}, s.get("health") or {}, s.get("marketing") or {}
    kp = [("Products", (k.get("catalog") or {}).get("productsFetched")),
          ("Launches (30d)", (k.get("launches") or {}).get("createdLast30Days")),
          ("Median price", ((k.get("pricing") or {}).get("priceQuantiles") or {}).get("p50")),
          ("Discounted", f"{round(((k.get('promotions') or {}).get('discountedShare') or 0) * 100)}%"),
          ("Trust", f"{t.get('score', '–')} {t.get('grade', '')}"), ("Health", f"{h.get('score', '–')} {h.get('verdict', '')}"),
          ("SEO", mk.get("seoScore"))]
    kpis = "".join(f'<div class="kpi"><b>{_e(v)}</b><span>{_e(n)}</span></div>' for n, v in kp)
    acts = s.get("actions") or {}
    tech = s.get("technology") or {}
    fc = s.get("forecast") or {}
    nl, ns = fc.get("nextLaunch") or {}, fc.get("nextSale") or {}
    parts = [f'<section class="store"><h2>{_e(s.get("storeName") or s.get("store"))}</h2>'
             f'<p class="muted"><a href="{_e(s.get("store"))}">{_e(s.get("store"))}</a> · role: {_e(s.get("role"))} · '
             f'{"first run (baseline)" if s.get("isFirstRun") else "monitoring since " + _e(s.get("trackingSince"))}</p>',
             f'<div class="kpis">{kpis}</div>',
             "<h3>What to do now</h3>" + _list(acts.get("productHunter", []) + acts.get("brandOwner", []) + acts.get("agencyOrInvestor", [])),
             "<h3>Best sellers</h3><p class='muted'>" + _e((s.get("bestSellers") or {}).get("explanation")) + "</p>" +
             _table((s.get("bestSellers") or {}).get("top") or [], [("rank", "#"), ("title", "Product"), ("priceMin", "Price"),
                                                                    ("onSale", "On sale"), ("soldOut", "Sold out"), ("reviews", "Reviews")]),
             "<h3>Opportunities</h3>" + _table(s.get("opportunities") or [], [("title", "Product"), ("score", "Opportunity"),
                                                                             ("storesSellingIt", "Stores selling"), ("priceMin", "Price")]),
             "<h3>Rising products</h3>" + _table(s.get("hotProducts") or [], [("title", "Product"), ("score", "Momentum"), ("level", "Level")], link=None),
             "<h3>Leak radar: unreleased or hidden products</h3>" + _table((s.get("leakRadar") or {}).get("items") or [],
                                                                           [("title", "Product"), ("confidence", "Confidence"), ("createdAt", "Created")]),
             "<h3>Demand you can capture (best sellers out of stock)</h3>" + _table(s.get("stealableDemand") or [],
                                                                                   [("title", "Product"), ("salesRank", "Rank"), ("missingSizes", "Missing sizes"),
                                                                                    ("missingColors", "Missing colours"), ("outForDays", "Days out")]),
             "<h3>Forecast</h3>" + _list([f"Next launch: {nl.get('prediction')} ({nl.get('confidence')}, {nl.get('rhythm')}, usually {nl.get('typicalWeekday')})"
                                          if nl.get("prediction") else nl.get("reason"),
                                          f"Next sale: {ns.get('prediction')} ({ns.get('basis')})" if ns else None]),
             "<h3>Trust check</h3>" + _list([f"[{f['severity']}] {f['flag'].replace('_', ' ')}: {f['meaning']}" for f in t.get("flags") or []] or
                                            ["No questionable tactics detected."]),
             "<h3>What customers complain about</h3>" + _list((s.get("complaints") or {}).get("improvementBrief")),
             "<h3>Pushed vs really selling</h3>" + _table(((s.get("pushedVsSelling") or {}).get("pushedButNotSelling")) or [],
                                                          [("title", "Pushed but not selling"), ("salesRank", "Sales rank"), ("pushedBy", "Pushed by")], link=None),
             "<h3>Technology</h3><p>" + " ".join(f'<span class="tag">{_e(a["name"])}</span>' for a in tech.get("apps") or []) +
             "</p><p class='muted'>Theme: " + _e((tech.get("theme") or {}).get("name")) + " · Ad pixels: " + _e(", ".join(tech.get("adPixels") or [])) + "</p>",
             "<h3>International footprint</h3>" + _list([f"{k}: {v}" for k, v in (s.get("international") or {}).items()
                                                         if v and k not in ("shipsTo",)]),
             "</section>"]
    return "".join(parts)


def html_report(summaries: list[dict], cross: list[dict], generated_at: str, title: str | None = None) -> str:
    title = title or f"{brand.name()} report"
    stores = "".join(store_html(s) for s in summaries if s.get("status") == "ok")
    trend_rows = [dict(g["trendOrigin"], title=g["products"][0]["title"]) for g in cross if g.get("trendOrigin")]
    cross_html = ""
    if cross:
        cross_html = ('<section class="store"><h2>Across stores</h2><h3>Same product, different stores</h3>' +
                      _table([{"title": g["products"][0]["title"], "stores": g["stores"], "cheapestStore": g.get("cheapestStore"),
                               "priceSpreadPct": g.get("priceSpreadPct"), "url": g["products"][0]["url"]} for g in cross],
                             [("title", "Product"), ("stores", "Stores"), ("cheapestStore", "Cheapest"), ("priceSpreadPct", "Spread %")]) +
                      "<h3>Who started the trend</h3>" +
                      _table(trend_rows, [("title", "Product"), ("originStore", "Origin"), ("originDate", "Since"),
                                          ("storesSelling", "Sellers"), ("stage", "Stage")], link=None) + "</section>")
    return (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{_e(title)}</title><style>{CSS}</style></head><body><header><h1>{_e(title)}</h1>"
            f"<p>Generated {_e(generated_at[:16].replace('T', ' '))} UTC from public storefront data</p></header><main>{stores}{cross_html}</main>"
            f"<footer>Generated by <a href='{brand.url()}'>{brand.name()}</a> · competitive intelligence from public data</footer></body></html>")


def agent_summary(summaries: list[dict], cross: list[dict], answer: dict | None) -> dict:
    """Small, fact-dense JSON an AI agent can read in one pass."""
    out = []
    for s in summaries:
        if s.get("status") != "ok":
            out.append({"store": s.get("store"), "status": s.get("status")})
            continue
        out.append({"store": s.get("store"), "name": s.get("storeName"), "role": s.get("role"),
                    "bestSellers": [{"rank": t["rank"], "title": t["title"], "price": t["priceMin"]}
                                    for t in ((s.get("bestSellers") or {}).get("top") or [])[:5]],
                    "topOpportunities": [{"title": o["title"], "score": o["score"]} for o in (s.get("opportunities") or [])[:5]],
                    "rising": [{"title": h["title"], "momentum": h["score"]} for h in (s.get("hotProducts") or [])[:5]],
                    "upcoming": [x["title"] for x in ((s.get("leakRadar") or {}).get("items") or [])[:5]],
                    "nextLaunch": ((s.get("forecast") or {}).get("nextLaunch") or {}).get("prediction"),
                    "trust": (s.get("trust") or {}).get("score"), "health": (s.get("health") or {}).get("score"),
                    "changes": s.get("changesSinceLastRun"), "actions": (s.get("actions") or {}).get("aiAgent")})
    return {"stores": out, "sameProductAcrossStores": len(cross),
            "trends": [g["trendOrigin"] for g in cross if g.get("trendOrigin")][:10], "answer": answer}
