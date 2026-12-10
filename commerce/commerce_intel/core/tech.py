"""Storefront technology fingerprints: apps, pixels and offers (HTML-based, platform-agnostic)."""
from __future__ import annotations

import re

APPS = [  # (name, category, regex over homepage HTML)
    ("Judge.me", "reviews", r"judge\.me|jdgm"), ("Okendo", "reviews", r"okendo"), ("Yotpo", "reviews", r"yotpo"),
    ("Loox", "reviews", r"loox\.io|loox-rating"), ("Stamped", "reviews", r"stamped\.io"),
    ("Junip", "reviews", r"junip"), ("Reviews.io", "reviews", r"reviews\.io|reviewsio"),
    ("Klaviyo", "email_sms", r"klaviyo"), ("Attentive", "email_sms", r"attn\.tv|attentive"),
    ("Postscript", "email_sms", r"postscript\.io"), ("Omnisend", "email_sms", r"omnisend"),
    ("Privy", "popups", r"privy\.com"), ("Justuno", "popups", r"justuno"),
    ("ReCharge", "subscriptions", r"rechargecdn|rechargepayments|recharge\.com"), ("Skio", "subscriptions", r"skio\.com"),
    ("Smile.io", "loyalty", r"smile\.io|smile-ui"), ("LoyaltyLion", "loyalty", r"loyaltylion"),
    ("Rebuy", "upsell", r"rebuyengine|rebuy\.io"), ("Bold", "upsell", r"boldapps|boldcommerce"),
    ("Zipify", "upsell", r"zipify"), ("ReConvert", "upsell", r"reconvert"),
    ("PageFly", "page_builder", r"pagefly"), ("GemPages", "page_builder", r"gempages"), ("Shogun", "page_builder", r"shogun"),
    ("Gorgias", "support_chat", r"gorgias"), ("Tidio", "support_chat", r"tidio"), ("Zendesk", "support_chat", r"zdassets|zendesk"),
    ("Intercom", "support_chat", r"intercom"),
    ("Afterpay", "bnpl", r"afterpay"), ("Klarna", "bnpl", r"klarna"), ("Affirm", "bnpl", r"affirm\.com|affirm-"),
    ("Sezzle", "bnpl", r"sezzle"), ("Shop Pay Installments", "bnpl", r"shop-pay-installments|shopify-installments"),
    ("Intelligems", "price_testing", r"intelligems"), ("Shoplift", "ab_testing", r"shoplift"),
    ("Visually", "ab_testing", r"visually\.io"), ("Google Optimize", "ab_testing", r"googleoptimize"),
    ("Hotjar", "analytics", r"hotjar"), ("Lucky Orange", "analytics", r"luckyorange"),
    ("Triple Whale", "analytics", r"triplewhale|triple-pixel"), ("Elevar", "analytics", r"elevar"),
    ("Northbeam", "analytics", r"northbeam"), ("Littledata", "analytics", r"littledata"),
    ("Searchanise", "search", r"searchanise"), ("Boost Commerce", "search", r"boostcommerce|bc-sf-filter"),
    ("Algolia", "search", r"algolia"), ("Nosto", "personalisation", r"nosto"),
    ("Weglot", "translation", r"weglot"), ("Langify", "translation", r"langify"),
    ("Route", "shipping_protection", r"routeapp|route\.com"), ("Seel", "shipping_protection", r"seel\.com"),
    ("AfterShip", "tracking", r"aftership"), ("Loop Returns", "returns", r"loopreturns"),
    ("Okendo Quiz / Octane AI", "quiz", r"octaneai"), ("Swym Wishlist", "wishlist", r"swym"),
    # social-proof pop-ups and urgency widgets (inputs to the trust score)
    ("FOMO", "social_proof_popup", r"usefomo|fomo\.com/api|fomo-"), ("ProveSource", "social_proof_popup", r"provesrc"),
    ("Sales Pop", "social_proof_popup", r"salespop|beeketing"), ("Nudgify", "social_proof_popup", r"nudgify"),
    ("Hurrify", "urgency_timer", r"hurrify"), ("Hextom Countdown", "urgency_timer", r"hextom"),
    ("Essential Countdown", "urgency_timer", r"essential-countdown|essentialapps"),
    ("Vitals", "conversion_suite", r"vitals\.co|vitals-app|appsolve"),
    # sourcing / fulfilment apps (inputs to the supplier radar)
    ("DSers", "sourcing_app", r"dsers"), ("Spocket", "sourcing_app", r"spocket"), ("Zendrop", "sourcing_app", r"zendrop"),
    ("CJdropshipping", "sourcing_app", r"cjdropshipping"), ("Printful", "print_on_demand", r"printful"),
    ("Printify", "print_on_demand", r"printify"), ("Gelato", "print_on_demand", r"gelato\.com|gelatoapis"),
    ("Ali Reviews", "imported_reviews", r"alireviews|fireapps"), ("Rivyo", "imported_reviews", r"rivyo"),
    ("Kaching Bundles", "bundles", r"kaching"), ("Fast Bundle", "bundles", r"fastbundle"),
    ("Wiser Upsell", "upsell", r"wiser-?upsell|expertvillagemedia"),
]
PIXELS = [("Meta Pixel", r"connect\.facebook\.net|fbq\("), ("TikTok Pixel", r"analytics\.tiktok\.com|ttq\."),
          ("Google Ads / GA4", r"googletagmanager\.com/gtag|gtag\("), ("Google Tag Manager", r"googletagmanager\.com/gtm"),
          ("Pinterest Tag", r"s\.pinimg\.com/ct|pintrk\("), ("Snap Pixel", r"sc-static\.net|snaptr\("),
          ("Microsoft UET", r"bat\.bing\.com"), ("Reddit Pixel", r"redditstatic\.com|rdt\("),
          ("Twitter/X Pixel", r"static\.ads-twitter\.com|twq\(")]
_APP_RX = [(n, c, re.compile(r, re.I)) for n, c, r in APPS]
_PIX_RX = [(n, re.compile(r, re.I)) for n, r in PIXELS]
FREE_SHIP = re.compile(r"free\s+(?:standard\s+|express\s+|uk\s+|us\s+|domestic\s+)?(?:shipping|delivery)\s+"
                       r"(?:on|for|over|when you spend|with)?\s*(?:all\s+)?(?:orders?\s+)?(?:over|above|of|\+|from)?\s*"
                       r"(?P<amt>(?:[$€£¥]|[A-Z]{2,3}\$?)\s?\d[\d,.]*|\d[\d,.]*\s?(?:€|£|USD|EUR|GBP|AUD|CAD|SAR|AED))", re.I)


def _literals(rx: str) -> list[str] | None:
    parts = [p.replace("\\.", ".").replace("\\-", "-") for p in rx.split("|")]
    return parts if all(re.fullmatch(r"[a-z0-9.\-_ /]+", p) for p in parts) else None


_FAST = [(n, c, _literals(r), re.compile(r, re.I)) for n, c, r in APPS]


def detect_apps(html: str) -> list[dict]:
    """Literal fingerprints use fast substring checks on the lower-cased page; the rest use their regex."""
    low = (html or "").lower()
    out = []
    for n, c, lits, rx in _FAST:
        if (any(t in low for t in lits) if lits else rx.search(html or "")):
            out.append({"name": n, "category": c})
    return out
