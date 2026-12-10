"""MCP server: exposes the engine as tools for AI agents (stdio by default, or streamable-http).
Run: python -m runtimes.mcp.server   |   python -m runtimes.mcp.server http"""
from __future__ import annotations

import sys

from mcp.server.mcpserver import MCPServer

from commerce_intel.runtime.local import analyze

mcp = MCPServer("shopify-spy", title="Shopify Spy",
                instructions="Competitive intelligence for any Shopify store from public data: best sellers, rising and "
                             "unreleased products, suppliers, profit maths, trust score, forecasts and complaints.")


@mcp.tool(description="Analyse Shopify or WooCommerce stores and return store summaries, product intelligence and "
                      "cross-store matches. level: quick | smart | deep. "
                      "platform: shopify | woocommerce | amazon | etsy | tiktok_shop | ebay (marketplaces need the Apify runtime).")
async def analyze_stores(stores: list[str], level: str = "smart", products_per_store: int = 10, my_store: str | None = None,
                         question: str | None = None, platform: str = "shopify") -> dict:
    out = await analyze({"stores": stores, "level": level, "productsPerStore": products_per_store, "myStore": my_store,
                         "question": question, "trackHistory": True, "platform": platform})
    return {"agentSummary": out["files"].get("AGENT_SUMMARY"), "answer": out["report"].get("answer"),
            "products": [i for i in out["items"] if i.get("recordType") == "product"][:products_per_store * max(1, len(stores))]}


@mcp.tool(description="Answer a plain-language question about Shopify or WooCommerce stores (best sellers, rising products, "
                      "suppliers, profit, trust, upcoming launches) using live public data. "
                      "platform: shopify | woocommerce | amazon | etsy | tiktok_shop | ebay (marketplaces need the Apify runtime).")
async def ask(question: str, stores: list[str], platform: str = "shopify") -> dict:
    out = await analyze({"stores": stores, "level": "smart", "productsPerStore": 10, "question": question, "platform": platform})
    return out["report"].get("answer") or {}


if __name__ == "__main__":
    mcp.run("streamable-http" if len(sys.argv) > 1 and sys.argv[1] == "http" else "stdio")
