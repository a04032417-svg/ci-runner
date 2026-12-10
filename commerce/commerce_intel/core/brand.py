"""Product branding per platform (report footer, alert headers, webhook source). Set once per run by the engine."""
from __future__ import annotations

from contextvars import ContextVar

PRODUCTS = {"shopify": {"name": "Shopify Spy", "slug": "shopify-spy"},
            "woocommerce": {"name": "WooCommerce Spy", "slug": "woocommerce-spy"},
            "amazon": {"name": "Amazon Spy", "slug": "amazon-spy"},
            "etsy": {"name": "Etsy Spy", "slug": "etsy-spy"},
            "tiktok_shop": {"name": "TikTok Shop Spy", "slug": "tiktok-shop-spy"},
            "ebay": {"name": "eBay Spy", "slug": "ebay-spy"},
            "sourcing": {"name": "China Sourcing Spy", "slug": "china-sourcing-spy"}}
_current: ContextVar[dict] = ContextVar("brand", default=PRODUCTS["shopify"])


def use(platform: str | None) -> None:
    _current.set(PRODUCTS.get((platform or "shopify").lower(), PRODUCTS["shopify"]))


def name() -> str:
    return _current.get()["name"]


def slug() -> str:
    return _current.get()["slug"]


def url() -> str:
    return f"https://apify.com/dar-data/{slug()}"
