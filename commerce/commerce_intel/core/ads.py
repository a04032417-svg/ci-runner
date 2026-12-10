"""Winning-ad intelligence from the public Meta Ad Library (fetched through an
Apify Store Actor the user runs in their own account). Long-running active
ads are the ones advertisers keep paying for: those are the 'winners'."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from urllib.parse import quote, urlparse

FB_PAGE = re.compile(r"https?://(?:www\.|m\.)?facebook\.com/(?!sharer|share|dialog|tr\b|plugins|groups/|events/|"
                     r"profile\.php\?id=0)([A-Za-z0-9.\-_]{3,80})/?[\"'?]", re.I)
OFFER = re.compile(r"(\d{1,2}\s?%\s?off|free shipping|buy\s+\d+\s*get|bogo|\$\d+\s?off|limited time|sale|"
                   r"new arrival|back in stock|bundle)", re.I)


def facebook_page(html: str) -> str | None:
    for m in FB_PAGE.finditer(html or ""):
        slug = m.group(1)
        if slug.lower() not in ("facebook", "pages", "home.php", "login", "watch", "ads"):
            return f"https://www.facebook.com/{slug}"
    return None


def library_search_url(term: str, country: str = "ALL") -> str:
    return ("https://www.facebook.com/ads/library/?active_status=active&ad_type=all&country="
            f"{country}&q={quote(term)}&search_type=keyword_unordered&media_type=all")


def _g(d: dict, *keys):
    for k in keys:
        cur = d
        for part in k.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if cur not in (None, "", []):
            return cur
    return None


def _ts(v) -> datetime | None:
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)) or str(v).isdigit():
            n = float(v)
            return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, tz=timezone.utc)
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OSError):
        return None


def normalize(item: dict, now: datetime) -> dict | None:
    snap = item.get("snapshot") if isinstance(item.get("snapshot"), dict) else {}
    body = _g(snap, "body.text", "body") or _g(item, "adText", "body", "ad_creative_body")
    if isinstance(body, dict):
        body = body.get("text")
    cards = snap.get("cards") or []
    if not body and cards and isinstance(cards[0], dict):
        body = cards[0].get("body")
    title = _g(snap, "title", "link_title") or (cards[0].get("title") if cards and isinstance(cards[0], dict) else None)
    link = _g(snap, "link_url", "linkUrl") or (cards[0].get("link_url") if cards and isinstance(cards[0], dict) else None) \
        or _g(item, "linkUrl", "link_url")
    start = _ts(_g(item, "startDate", "start_date", "adDeliveryStartTime", "ad_delivery_start_time"))
    end = _ts(_g(item, "endDate", "end_date", "adDeliveryStopTime"))
    active = _g(item, "isActive", "is_active")
    if active is None:
        active = end is None or end > now
    if not body and not title:
        return None
    days = round(((end if end and end < now else now) - start).total_seconds() / 86400, 1) if start else None
    handle = None
    if link and "/products/" in link:
        handle = urlparse(link).path.split("/products/", 1)[1].strip("/").split("/")[0] or None
    return {"adId": str(_g(item, "adArchiveID", "adArchiveId", "ad_archive_id", "id") or ""),
            "pageName": _g(item, "pageName", "page_name") or _g(snap, "page_name"),
            "text": (body or "")[:1500], "headline": (title or "")[:200] or None,
            "cta": _g(snap, "cta_text", "ctaText") or _g(item, "ctaText"), "landingUrl": link, "productHandle": handle,
            "startedAt": start.isoformat() if start else None, "isActive": bool(active), "runningDays": days,
            "versions": _g(item, "collationCount", "collation_count") or 1,
            "platforms": _g(item, "publisherPlatform", "publisher_platform", "publisherPlatforms"),
            "offers": sorted({m.group(0).lower() for m in OFFER.finditer(f"{body or ''} {title or ''}")})[:6] or None,
            "format": "video" if snap.get("videos") else "carousel" if len(cards) > 1 else "image" if snap.get("images") else None}


def winners(ads: list[dict], min_days: float = 14) -> list[dict]:
    seen, out = set(), []
    for a in sorted(ads, key=lambda a: (-(a["runningDays"] or 0), -(a["versions"] or 1))):
        key = re.sub(r"\W+", " ", (a["text"] or a["headline"] or "").lower())[:160]
        if key in seen:
            continue
        seen.add(key)
        reasons = []
        if a["isActive"] and (a["runningDays"] or 0) >= min_days:
            reasons.append(f"active for {int(a['runningDays'])} days")
        if (a["versions"] or 1) >= 3:
            reasons.append(f"{a['versions']} versions running (scaling)")
        if reasons:
            out.append(dict(a, winnerReasons=reasons))
    return out


def per_product(ads: list[dict]) -> dict[str, dict]:
    res: dict[str, dict] = {}
    for a in ads:
        h = a.get("productHandle")
        if not h:
            continue
        r = res.setdefault(h, {"activeAds": 0, "longestRunningDays": 0, "versions": 0})
        r["activeAds"] += 1 if a["isActive"] else 0
        r["longestRunningDays"] = max(r["longestRunningDays"], a["runningDays"] or 0)
        r["versions"] += a["versions"] or 1
    return res
