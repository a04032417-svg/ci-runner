"""Text and HTML helpers shared by every platform adapter."""
from __future__ import annotations

import hashlib
import html as _html
import json
import re
from urllib.parse import urlparse


def base_url(s: str) -> str:
    s = (s or "").strip()
    if "://" not in s:
        s = "https://" + s
    p = urlparse(s)
    return f"https://{p.netloc.lower()}"


def sha(s: str) -> str:
    return hashlib.sha256((s or "").encode()).hexdigest()[:16]


def strip_html(s: str | None) -> str:
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", s or "", flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", _html.unescape(t)).strip()


def extract_rating(html: str) -> dict | None:
    if not html:
        return None
    for block in re.findall(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", html, re.S | re.I):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for it in items:
            if not isinstance(it, dict):
                continue
            ar = it.get("aggregateRating")
            if isinstance(ar, dict):
                cnt = ar.get("reviewCount") or ar.get("ratingCount")
                try:
                    return {"rating": round(float(ar.get("ratingValue")), 2), "reviews": int(float(cnt)),
                            "source": "json-ld"}
                except (TypeError, ValueError):
                    pass
    for rx, src in ((r"data-average-rating=\"([\d.]+)\"[^>]*data-number-of-reviews=\"(\d+)\"", "judge.me"),
                    (r"data-number-of-reviews=\"(\d+)\"[^>]*data-average-rating=\"([\d.]+)\"", "judge.me-r"),
                    (r"data-rating=\"([\d.]+)\"[^>]*data-raters=\"(\d+)\"", "loox"),
                    (r"data-rating=\"([\d.]+)\"[^>]*data-count=\"(\d+)\"", "stamped")):
        m = re.search(rx, html)
        if m:
            a, b = m.group(1), m.group(2)
            if src == "judge.me-r":
                a, b = b, a
            try:
                return {"rating": round(float(a), 2), "reviews": int(b), "source": src.replace("-r", "")}
            except ValueError:
                pass
    return None


STOP = {"the", "and", "for", "with", "new", "set", "pack", "women", "womens", "men", "mens", "kids", "size", "color",
        "colour", "black", "white", "edition", "collection", "from", "your", "this", "that", "best", "sale", "free"}


def tokens(t: str | None) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", (t or "").lower()) if w not in STOP}


def image_stem(name: str) -> str | None:
    """Stable stem of an image file name, used to spot the same supplier photo across stores."""
    s = re.sub(r"\?.*$", "", (name or "").lower().rsplit("/", 1)[-1])
    s = re.sub(r"\.(jpe?g|png|webp|gif|avif)$", "", s)
    s = re.sub(r"_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", "", s)
    s = re.sub(r"_\d+x\d*$|_(?:large|grande|master|compact|small|medium)$", "", s)
    return s if len(s) >= 12 and not re.fullmatch(r"(img|image|photo|dsc|product|pic)[_-]?\d+", s) else None


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def clip(s: str | None, n: int) -> str | None:
    s = re.sub(r"\s+", " ", s or "").strip()
    return (s[: n - 1] + "…") if len(s) > n else (s or None)
