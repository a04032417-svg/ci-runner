"""Shared machinery for marketplace intelligence layers (Etsy, TikTok Shop, eBay…).

A marketplace module declares what is specific to it and calls `install(globals())` at the end:
  NAME, LABEL, SOURCE_ACTOR, ECON_DEFAULTS, DOMAIN
  classify(raw, inp) -> (kind, value) | (None, reason)      kinds: keyword | product | category | shop
  market_key(kind, value, inp) -> stable display URL used as the "store" key (history, reports)
  run_input(kind, values, per, opts) -> input for the source Actor
  max_rows(kind, values, per, opts) -> how many rows the source Actor may return
  products(rows, kind, opts) -> normalized products (same dict as the storefront adapters)
  rankings(products, kind, opts) -> rankings (kind store_sales_rank when the order is a real sales signal)
  currency(rows, opts) -> ISO code
The source Actor runs in the customer's own Apify account (ctx.extras['call_actor']) and is billed there."""
from __future__ import annotations

import re
import sys
from datetime import datetime, timezone

from ..core.robots import Robots
from ..core.text import sha, strip_html

__all__ = ["num", "iso", "product", "ranking", "dedupe", "install", "sha"]
from .shopify.storefront import analyze_homepage as _empty_home

SUFFIX = {"k": 1e3, "m": 1e6, "b": 1e9}


# ------------------------------------------------------------------ helpers shared by the marketplaces
def num(v) -> float | None:
    """12.5 | "12.50" | "$1,299.99" | "1.2K sold" | {"value": 3} -> float."""
    if isinstance(v, dict):
        v = v.get("value", v.get("amount"))
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*([kKmMbB])?", str(v))
    if not m:
        return None
    try:
        n = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    return n * SUFFIX.get((m.group(2) or "").lower(), 1)


def iso(v) -> str | None:
    """Epoch seconds/ms, ISO strings and common date formats -> ISO 8601 (UTC)."""
    if v in (None, "", 0):
        return None
    if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
        t = float(v)
        t = t / 1000 if t > 1e11 else t
        try:
            return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OverflowError, OSError, ValueError):
            return None
    s = str(v).strip()
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        pass
    for f in ("%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y", "%m/%d/%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, f).strftime("%Y-%m-%dT00:00:00Z")
        except ValueError:
            pass
    return None


def product(*, pid, title, url, price, compare=None, available=True, vendor=None, ptype=None, tags=None, created=None,
            images=None, body="", rating=None, reviews=None, platform_data=None, live_units=None, options=None,
            seller=None) -> dict:
    """The normalized product dict every intelligence module reads."""
    imgs = [i for i in (images or []) if isinstance(i, str) and i]
    pid = str(pid)
    p = {"id": pid, "handle": pid, "title": strip_html(title or ""), "vendor": vendor or None, "productType": ptype or None,
         "tags": [t for t in (tags or []) if t][:20], "createdAt": created, "publishedAt": created, "updatedAt": None,
         "url": url, "image": imgs[0] if imgs else None, "imageCount": len(imgs),
         "imageNames": [i.rsplit("/", 1)[-1].split("?")[0] for i in imgs[:4]],
         "images": [{"src": i, "createdAt": None, "alt": None} for i in imgs[:12]], "options": options or [],
         "variants": [{"id": pid, "title": "Default", "sku": pid, "options": [], "price": price,
                       "compareAt": compare if compare and price and compare > price else None, "available": available,
                       "grams": None}],
         "bodyHash": sha(body or ""), "bodyText": (body or "")[:3000],
         "rating": {"rating": rating or 0, "reviews": int(reviews), "source": "marketplace"} if reviews else None,
         "platformData": platform_data or {}, "sellerKey": str(seller).strip().lower() if seller else None}
    if live_units is not None:
        p["_liveUnits"] = int(live_units)
    return p


def ranking(key: str, title: str, order: list[str], kind: str, evidence: str, depth: int) -> dict | None:
    return {"collection": key, "title": title, "kind": kind, "defaultSort": key, "sortEvidence": evidence,
            "order": order[:depth]} if order else None


def dedupe(products: list[dict]) -> list[dict]:
    seen, out = set(), []
    for p in products:
        if p["handle"] and p["handle"] not in seen and p["title"]:
            seen.add(p["handle"])
            out.append(p)
    return out


# ------------------------------------------------------------------ planning: one job per market
async def _plan(M, ctx, inp: dict) -> tuple[dict[str, dict], list[dict]]:
    jobs: dict[str, dict] = {}
    notes: list[dict] = []

    def job(kind, value, role, label=None):
        key = M.market_key(kind, value, inp)
        # the source Actor already matched the keyword: keep it as a label so the engine does not filter again
        j = jobs.setdefault(key, {"base": key, "role": role, "focus": [], "collection": None, "keyword": None,
                                  "label": label or value, "sources": [], "market": {"kind": kind, "values": []}})
        if role == "mine":
            j["role"] = "mine"
        if value not in j["market"]["values"]:
            j["market"]["values"].append(value)

    def take(raw, role, products):
        kind, val = M.classify(raw.strip(), inp)
        if kind is None:
            notes.append({"recordType": "discovery", "kind": "input", "input": raw, "error": val})
        elif kind == "product":
            products.append(val)
        else:
            job(kind, val, role)

    tracked: list[str] = []
    for raw in inp.get("stores", []) + inp.get("collectionUrls", []):
        take(raw, "competitor", tracked)
    for raw in inp.get("productUrls", []) + inp.get("sameProductUrls", []):
        take(raw, "competitor", tracked)
    for kw in inp.get("keywords", []):
        job("keyword", kw.strip(), "keyword_match")
    for b in inp.get("brands", []):
        job("keyword", b.strip(), "brand")
    if inp.get("myStore"):
        take(inp["myStore"], "mine", tracked)
    if tracked:
        for u in tracked:
            job("product", u, "competitor", label="tracked products")
    if inp.get("findCompetitorsOf"):
        notes.append({"recordType": "discovery", "kind": "competitors", "input": inp["findCompetitorsOf"],
                      "note": f"on {M.LABEL}, put the product keyword in `keywords`: every seller ranking for it is a competitor"})
        inp["findCompetitorsOf"] = None
    return jobs, notes


def _empty(st: dict) -> dict:
    home = _empty_home("")
    home.pop("isShopify", None)
    home.pop("shopifyEvidence", None)
    home.update({"homepageProductOrder": [], "blogs": None})
    st.update({"home": home, "_homeHtml": "", "collections": [], "collectionsStatus": "n/a", "rankings": [], "products": []})
    return st


async def _load(M, http, raw: str, opts: dict) -> dict:
    job = opts.get("_job") or {}
    market = job.get("market") or {"kind": "keyword", "values": [raw]}
    kind, values = market["kind"], market["values"]
    st = _empty({"input": raw, "base": raw, "skipped": [], "platform": M.NAME, "robots": {"fetched": False, "rules": 0},
                 "_robots": Robots(None, fetched=False)})
    call = (opts.get("_extras") or {}).get("call_actor")
    if not call:
        st.update(supported=False, productsStatus="needs_apify_runtime")
        return st
    per = max(5, min(int(opts.get("productsPerStore") or 20) * 2, int(opts.get("maxCatalogProducts") or 100), 200))
    try:
        rows = await call(M.SOURCE_ACTOR, M.run_input(kind, values, per, opts), M.max_rows(kind, values, per, opts),
                          int(opts.get("sourceTimeoutSecs") or 600), float(opts.get("sourceMaxUsd") or 1.0))
    except Exception as e:   # noqa: BLE001 - reported to the customer as a store error
        st.update(supported=False, productsStatus=f"source_actor_failed: {str(e)[:200]}")
        return st
    rows = [r for r in rows if isinstance(r, dict) and not r.get("error")]
    prods = dedupe(M.products(rows, kind, opts))
    st["products"] = prods
    st["supported"] = bool(prods)
    st["productsStatus"] = 200 if prods else "no_products"
    cur = M.currency(rows, opts)
    st["meta"] = {"name": f"{M.LABEL} · {job.get('label') or values[0]}", "currency": cur, "platform": M.NAME,
                  "sourceActor": M.SOURCE_ACTOR}
    st["home"]["currency"] = cur
    st["rankings"] = [r for r in M.rankings(prods, kind, opts) if r]
    st["collections"] = [{"handle": r["collection"], "title": r["title"], "productsCount": len(r["order"])} for r in st["rankings"]]
    return st


async def _none(*a, **k):
    return None


async def _empty_list(*a, **k):
    return []


async def _empty_dict(*a, **k):
    return {}


async def _no_members(*a, **k):
    return {}, 0


def install(g: dict) -> None:
    """Gives a marketplace module the adapter interface the engine expects."""
    M = sys.modules[g["__name__"]]

    async def plan_jobs(ctx, inp):
        return await _plan(M, ctx, inp)

    async def load_store(http, raw, opts):
        return await _load(M, http, raw, opts)

    async def is_store(http, base):
        return M.DOMAIN in (base or "")

    g.update(plan_jobs=plan_jobs, load_store=load_store, is_store=is_store, refine_products=_none, product_json=_none,
             collection_products=_empty_list, fetch_pages=_empty_dict, collection_members=_no_members, blog_feed=_none,
             review_texts=_empty_list)
    g.setdefault("DEEP_PAGES", False)
