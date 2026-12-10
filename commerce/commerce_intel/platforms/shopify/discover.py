"""Discovery: brand name -> store, product keyword -> stores that sell it, store -> competitors.

Web search is supplied by the runtime (on Apify: a search Actor run in the customer's own account)."""
from __future__ import annotations

import asyncio
import re
from collections import Counter
from typing import Awaitable, Callable
from urllib.parse import urlparse

from ...core.http import Http
from ...core.text import STOP
from .storefront import is_shopify

Search = Callable[[str, int], Awaitable[list[str]]]
NOT_STORES = re.compile(r"(amazon\.|ebay\.|etsy\.|walmart\.|aliexpress\.|alibaba\.|temu\.|shein\.|target\.com|bestbuy\.|"
                        r"facebook\.|instagram\.|tiktok\.|youtube\.|pinterest\.|reddit\.|twitter\.|x\.com|wikipedia\.|"
                        r"quora\.|medium\.com|google\.|bing\.|yahoo\.|linkedin\.|trustpilot\.|shopify\.com|myshopify\.com/admin|"
                        r"apps\.apple|play\.google|noon\.|wish\.com|dhgate\.|mercadolibre\.|rakuten\.|zalando\.)", re.I)


def domain(url: str) -> str | None:
    try:
        d = urlparse(url if "://" in url else "https://" + url).netloc.lower()
    except ValueError:
        return None
    return d or None


def brand_guesses(name: str) -> list[str]:
    s = re.sub(r"[^a-z0-9 ]", "", (name or "").lower()).strip()
    if not s:
        return []
    joined, dashed = s.replace(" ", ""), s.replace(" ", "-")
    out = []
    for base in dict.fromkeys([joined, dashed]):
        out += [f"{base}.com", f"shop{base}.com", f"{base}.co", f"{base}.shop", f"{base}.store", f"get{base}.com", f"{base}.co.uk"]
    return list(dict.fromkeys(out))


async def _verify(http: Http, domains: list[str], limit: int, parallel: int = 6, check=is_shopify) -> list[str]:
    sem = asyncio.Semaphore(parallel)
    found: list[str] = []

    async def one(d):
        async with sem:
            if len(found) < limit and await check(http, f"https://{d}"):
                found.append(d)
    await asyncio.gather(*(one(d) for d in domains))
    order = {d: i for i, d in enumerate(domains)}
    return sorted(found, key=lambda d: order[d])[:limit]


async def resolve_brand(http: Http, name: str, search: Search | None, check=is_shopify) -> dict:
    if "." in name and " " not in name.strip():
        d = domain(name)
        return {"input": name, "store": f"https://{d}" if d and await check(http, f"https://{d}") else None, "method": "domain"}
    hit = await _verify(http, brand_guesses(name), 1, check=check)
    if hit:
        return {"input": name, "store": f"https://{hit[0]}", "method": "domain_guess"}
    if search:
        urls = await search(f"{name} official online store", 10)
        doms = [d for d in dict.fromkeys(domain(u) for u in urls) if d and not NOT_STORES.search(d)]
        hit = await _verify(http, doms, 1, check=check)
        if hit:
            return {"input": name, "store": f"https://{hit[0]}", "method": "web_search"}
    return {"input": name, "store": None, "method": "not_found"}


async def stores_for_keyword(http: Http, keyword: str, search: Search | None, limit: int = 5, check=is_shopify) -> dict:
    if not search:
        return {"keyword": keyword, "stores": [], "note": "web search is not available in this runtime"}
    # one search run with both queries (newline-separated) is faster and cheaper than two runs
    urls = await search(f"{keyword} inurl:products\nbuy {keyword} online shop", 20)
    doms = [d for d in dict.fromkeys(domain(u) for u in urls) if d and not NOT_STORES.search(d)]
    found = await _verify(http, doms[: limit * 4], limit, check=check)
    return {"keyword": keyword, "stores": [f"https://{d}" for d in found], "candidatesChecked": min(len(doms), limit * 4)}


def store_keywords(products: list[dict], n: int = 2) -> list[str]:
    """Most characteristic product terms of a store, used to look for its competitors."""
    types = Counter((p.get("productType") or "").strip().lower() for p in products if p.get("productType"))
    terms = Counter()
    for p in products:
        words = [w for w in re.findall(r"[a-z]{4,}", (p.get("title") or "").lower()) if w not in STOP]
        for a, b in zip(words, words[1:]):
            terms[f"{a} {b}"] += 1
    out = [t for t, c in types.most_common(n) if c >= 2]
    out += [t for t, c in terms.most_common(n * 3) if c >= 3][: max(0, n - len(out))]
    return out[:n] or [w for w, _ in terms.most_common(1)]


async def competitors_of(http: Http, base: str, products: list[dict], search: Search | None, limit: int = 5,
                         check=is_shopify) -> dict:
    kws = store_keywords(products)
    me = domain(base)
    seen: Counter = Counter()
    for kw in kws:
        res = await stores_for_keyword(http, kw, search, limit + 2, check=check)
        for s in res["stores"]:
            if domain(s) != me:
                seen[s] += 1
    return {"keywords": kws, "competitors": [s for s, _ in seen.most_common(limit)]}
