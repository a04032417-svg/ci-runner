"""Shared Apify runtime for every platform Actor (Shopify Spy, WooCommerce Spy, ...). Logic lives in the engine."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from apify import Actor

from ..core.http import Http
from ..engine import Context, run

SEARCH_ACTOR = "apify/google-search-scraper"
ADS_ACTOR = "apify/facebook-ads-scraper"
MAIL_ACTOR = "apify/send-mail"


async def _call(actor_id: str, run_input: dict, max_items: int, timeout_s: int, max_usd: float) -> list[dict]:
    """Runs another Store Actor in the customer's own account (capped at max_usd) and returns its dataset items."""
    r = await Actor.call(actor_id, run_input=run_input, timeout=timedelta(seconds=timeout_s),
                         max_total_charge_usd=Decimal(str(max(0.5, max_usd))), logger=None)
    if r is None:
        raise RuntimeError(f"{actor_id} did not start")
    ds = getattr(r, "default_dataset_id", None) or getattr(r, "defaultDatasetId", None)
    if "SUCCEEDED" not in str(getattr(r, "status", "")).upper() or not ds:
        raise RuntimeError(f"{actor_id} finished with status {getattr(r, 'status', None)}")
    res = await Actor.apify_client.dataset(ds).list_items(limit=max_items * 2)
    return list(res.items)


async def main(platform: str = "shopify") -> None:
    async with Actor:
        inp = await Actor.get_input() or {}
        inp["platform"] = platform
        history = await Actor.open_key_value_store(name=inp.get("historyStoreName") or f"{platform}-spy-history")
        out_kv = await Actor.open_key_value_store()
        http = Http(per_host=int(inp.get("requestsInParallelPerStore") or 1), min_gap=0.5)

        async def push(items: list[dict], event: str | None) -> int:
            if not items:
                return 0
            res = await Actor.push_data(items, charged_event_name=event)
            if event is None or res is None:
                return len(items)
            return res.charged_count if (res.charged_count or res.event_charge_limit_reached) else len(items)

        async def save_file(key: str, content, content_type: str) -> str | None:
            await out_kv.set_value(key, content, content_type=content_type)
            return await out_kv.get_public_url(key)

        async def search(query: str, limit: int) -> list[str]:
            try:
                items = await _call(SEARCH_ACTOR, {"queries": query, "resultsPerPage": min(limit, 100), "maxPagesPerQuery": 1},
                                    10, int(inp.get("searchTimeoutSecs") or 180), float(inp.get("searchMaxUsd") or 0.5))
            except Exception as e:  # noqa: BLE001
                Actor.log.warning(f"web search failed: {e}")
                return []
            urls: list[str] = []
            for it in items:
                for r in it.get("organicResults") or []:
                    if r.get("url"):
                        urls.append(r["url"])
            return urls[: limit * max(1, query.count(chr(10)) + 1)]

        async def fetch_ads(target: str, limit: int) -> list[dict]:
            return await _call(inp.get("adsActor") or ADS_ACTOR,
                               {"startUrls": [{"url": target}], "resultsLimit": limit, "activeStatus": "active"},
                               limit, int(inp.get("adsTimeoutSecs") or 300), float(inp.get("adsMaxUsd") or 0.5))

        async def send_email(to: str, subject: str, text: str) -> None:
            await Actor.call(MAIL_ACTOR, run_input={"to": to, "subject": subject, "text": text}, wait=timedelta(seconds=60))

        ctx = Context(http=http, kv_get=history.get_value, kv_set=history.set_value, push=push, save_file=save_file,
                      search=search if inp.get("allowWebSearch", True) else None,
                      fetch_ads=fetch_ads if inp.get("adsIntelligence") else None,
                      send_email=send_email if inp.get("alertEmail") else None, log=Actor.log.info,
                      extras={"call_actor": _call})   # marketplaces run ready Store Actors in the customer's account
        await Actor.set_status_message("Sourcing products…" if platform == "sourcing" else "Analysing stores…")
        try:
            if platform == "sourcing":
                from ..sourcing.run import run as sourcing_run
                report = await sourcing_run(inp, ctx)
            else:
                report = await run(inp, ctx)
        finally:
            await http.close()
        if platform == "sourcing":
            await Actor.set_status_message(f"Done: {len(report.get('targets') or [])} product(s) sourced, "
                                           f"{len(report.get('errors') or [])} source warning(s)")
        else:
            await Actor.set_status_message(f"Done: {report['storesAnalysed']} store(s) analysed, "
                                           f"{sum(report['pushed'].values())} paid records, {report['alerts']['fired']} alert(s)")

