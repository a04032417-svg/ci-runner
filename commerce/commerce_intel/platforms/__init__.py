"""Platform adapters. Each module exposes the same interface (see shopify/storefront.py, end of file)."""
from __future__ import annotations

import importlib

PLATFORMS = {"shopify": "commerce_intel.platforms.shopify.storefront",
             "woocommerce": "commerce_intel.platforms.woocommerce.storefront",
             "amazon": "commerce_intel.platforms.amazon.storefront",
             "etsy": "commerce_intel.platforms.etsy.storefront",
             "tiktok_shop": "commerce_intel.platforms.tiktok_shop.storefront",
             "ebay": "commerce_intel.platforms.ebay.storefront"}


def get(name: str | None):
    return importlib.import_module(PLATFORMS.get((name or "shopify").lower(), PLATFORMS["shopify"]))
