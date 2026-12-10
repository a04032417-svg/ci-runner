"""Alerts without any automation platform: ready templates + rules written in plain language (English or Arabic),
delivered to a webhook, Slack, Discord, Telegram or email. Nothing here costs the tool owner anything."""
from __future__ import annotations

import re

import httpx
from . import brand

TEMPLATES: dict[str, dict] = {
    "new_launches": {"events": ["new_product"]},
    "price_drops": {"events": ["price_decrease"], "minChangePct": 5},
    "price_increases": {"events": ["price_increase"], "minChangePct": 5},
    "sales": {"events": ["sale_started", "store_wide_sale_started"]},
    "bestseller_stockouts": {"events": ["product_sold_out", "variant_sold_out"], "rankTop": 30},
    "restocks": {"events": ["product_restocked", "variant_restocked"], "rankTop": 50},
    "bestseller_moves": {"events": ["rank_up", "entered_ranking"], "rankTop": 20},
    "leaks": {"events": ["leak_detected"]},
    "tech_changes": {"events": ["app_added", "app_removed", "theme_changed"]},
    "expansion": {"events": ["new_shipping_countries", "new_languages", "new_country_domains", "new_markets_in_selector"]},
    "supplier_changes": {"events": ["supplier_signals_changed"]},
    "price_wars": {"events": ["price_war_detected"]},
    "health_drops": {"events": ["health_dropped"]},
}

_WORDS = [  # (regex over the rule text, events)
    (r"price war|حرب", ["price_war_detected"]),
    (r"(drop|cut|lower|reduc|decreas|cheaper|خفض|خفّض|انخفض|تخفيض السعر|نزل)", ["price_decrease"]),
    (r"(rais|increas|hike|more expensive|رفع|ارتفع|زاد)", ["price_increase"]),
    (r"(launch|new product|new arrival|drop[s]? new|إطلاق|منتج جديد|منتجات جديدة)", ["new_product"]),
    (r"(sold out|sells? out|selling out|out of stock|stock ?out|نفاد|نفد|نفذ)", ["product_sold_out", "variant_sold_out"]),
    (r"(restock|back in stock|عاد للمخزون|إعادة تخزين)", ["product_restocked", "variant_restocked"]),
    (r"(\bsale\b|discount|promo|تخفيضات|خصم|عروض)", ["sale_started", "store_wide_sale_started"]),
    (r"(best ?sell|rank|top seller|ترتيب|الأكثر مبيع)", ["rank_up", "entered_ranking"]),
    (r"(leak|upcoming|hidden|unreleased|تسريب|قادم|مخفي)", ["leak_detected"]),
    (r"(\bapp\b|apps|theme|تطبيق|ثيم)", ["app_added", "app_removed", "theme_changed"]),
    (r"(market|countr|expan|language|توسع|دولة|دول|لغة)", TEMPLATES["expansion"]["events"]),
    (r"(supplier|factory|مورد|مصنع)", ["supplier_signals_changed"]),
    (r"(health|dying|declin|صحة|احتضار|تراجع)", ["health_dropped"]),
]


def parse_rule(text: str) -> dict | None:
    """'notify me if a competitor drops the price of a product I sell by more than 10%' -> structured rule."""
    t = (text or "").strip()
    if not t:
        return None
    events: list[str] = []
    has_price = re.search(r"(price|سعر|أسعار)", t, re.I)
    if re.search(_WORDS[0][0], t, re.I):
        events = list(_WORDS[0][1])
    else:
        for rx, evs in _WORDS[1:]:
            if evs[0] in ("price_decrease", "price_increase") and not has_price:
                continue
            if re.search(rx, t, re.I):
                events += [e for e in evs if e not in events]
    qualifier_rank = any(e in events for e in ("rank_up", "entered_ranking"))
    if qualifier_rank and any(e in events for e in ("product_sold_out", "product_restocked", "price_decrease",
                                                     "price_increase", "sale_started")):
        events = [e for e in events if e not in ("rank_up", "entered_ranking")]  # "best seller" used as a filter
    if not events:
        return None
    rule: dict = {"events": events, "source": t}
    if qualifier_rank and "rank_up" not in events:
        rule["rankTop"] = 30
    pct = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|٪|percent|بالمئة|في المئة)", t, re.I)
    if pct:
        rule["minChangePct"] = float(pct.group(1))
    top = re.search(r"(?:top|أفضل|أول)\s*(\d+)", t, re.I)
    if top:
        rule["rankTop"] = int(top.group(1))
    if re.search(r"(i sell|my (?:products|catalog|store|items)|we sell|أبيعه|أبيعها|منتجاتي|متجري)", t, re.I):
        rule["onlyMyCatalog"] = True
    kws = re.findall(r"[\"“'«]([^\"”'»]{2,40})[\"”'»]", t)
    if kws:
        rule["keywords"] = kws
    return rule


def build_rules(templates: list[str] | None, custom: list | None) -> tuple[list[dict], list[str]]:
    rules, problems = [], []
    for name in templates or []:
        if name in TEMPLATES:
            rules.append(dict(TEMPLATES[name], name=name))
        else:
            problems.append(f"unknown alert template '{name}'")
    for c in custom or []:
        r = parse_rule(c) if isinstance(c, str) else c if isinstance(c, dict) and c.get("events") else None
        if r:
            rules.append(dict(r, name=r.get("name") or "custom"))
        else:
            problems.append(f"could not understand alert rule: {str(c)[:80]}")
    return rules, problems


def matches(rule: dict, e: dict) -> bool:
    if e.get("type") not in rule["events"]:
        return False
    if rule.get("minChangePct") is not None and e.get("changePct") is not None and abs(e["changePct"]) < rule["minChangePct"]:
        return False
    if rule.get("rankTop") and not (e.get("salesRank") and e["salesRank"] <= rule["rankTop"]):
        return False
    if rule.get("stores") and not any(s.lower() in (e.get("store") or "").lower() for s in rule["stores"]):
        return False
    if rule.get("onlyMyCatalog") and not e.get("inMyCatalog"):
        return False
    if rule.get("keywords") and not any(k.lower() in (e.get("title") or "").lower() for k in rule["keywords"]):
        return False
    return True


def select(rules: list[dict], events: list[dict]) -> list[dict]:
    out = []
    for e in events:
        hit = [r["name"] for r in rules if matches(r, e)]
        if hit:
            out.append(dict(e, matchedRules=hit))
    return out


def line(e: dict) -> str:
    store = (e.get("store") or "").replace("https://", "")
    t = e.get("type", "").replace("_", " ")
    what = f"'{e['title']}'" if e.get("title") else ""
    extra = ""
    if e.get("changePct") is not None:
        extra = f" {e['changePct']:+}% ({e.get('before')} → {e.get('after')})"
    elif e.get("added"):
        extra = f" {e['added'] if not isinstance(e['added'], list) else ', '.join(map(str, e['added'][:6]))}"
    elif e.get("app"):
        extra = f" {e['app']}"
    url = f" {e['url']}" if e.get("url") else ""
    return f"• [{store}] {t} {what}{extra}{url}".replace("  ", " ")


def message(alerts: list[dict], limit: int = 25) -> str:
    head = f"{brand.name()}: {len(alerts)} alert(s)"
    body = "\n".join(line(a) for a in alerts[:limit])
    more = f"\n…and {len(alerts) - limit} more in the dataset" if len(alerts) > limit else ""
    return f"{head}\n{body}{more}"


async def deliver(alerts: list[dict], dest: dict, send_email=None, timeout: float = 15) -> list[dict]:
    """Sends one digest per destination. Failures are reported, never raised."""
    if not alerts:
        return []
    text = message(alerts)
    status = []
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
        async def post(kind, url, payload):
            try:
                r = await c.post(url, json=payload)
                status.append({"channel": kind, "ok": r.status_code < 300, "status": r.status_code})
            except httpx.HTTPError as ex:
                status.append({"channel": kind, "ok": False, "error": type(ex).__name__})
        if dest.get("webhookUrl"):
            await post("webhook", dest["webhookUrl"], {"source": brand.slug(), "alerts": alerts[:200]})
        if dest.get("slackWebhookUrl"):
            await post("slack", dest["slackWebhookUrl"], {"text": text})
        if dest.get("discordWebhookUrl"):
            await post("discord", dest["discordWebhookUrl"], {"content": text[:1900]})
        if dest.get("telegramBotToken") and dest.get("telegramChatId"):
            await post("telegram", f"https://api.telegram.org/bot{dest['telegramBotToken']}/sendMessage",
                       {"chat_id": dest["telegramChatId"], "text": text[:4000], "disable_web_page_preview": True})
    if dest.get("email") and send_email:
        try:
            await send_email(dest["email"], f"{brand.name()}: {len(alerts)} alert(s)", text)
            status.append({"channel": "email", "ok": True})
        except Exception as ex:  # noqa: BLE001 - delivery must never break the run
            status.append({"channel": "email", "ok": False, "error": type(ex).__name__})
    return status
