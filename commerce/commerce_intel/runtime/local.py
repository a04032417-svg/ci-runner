"""Self-hosted runtime: the engine with file-based history and in-memory output.
Used by the HTTP API (RapidAPI), the MCP server and the x402 endpoint, so every channel returns the same data."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from ..core.http import Http
from ..engine import Context, run

STATE_DIR = Path(os.environ.get("COMMERCE_INTEL_STATE_DIR", ".state"))
# Paid enrichments that need Apify Actors are off in self-hosted channels unless an implementation is injected.
SAFE_LIMITS = {"productsPerStore": 50, "maxCatalogProducts": 5000, "storeConcurrency": 3}


def _key_path(key: str) -> Path:
    return STATE_DIR / (re.sub(r"[^A-Za-z0-9_.-]", "_", key) + ".json")


async def analyze(inp: dict, search=None, limits: dict | None = None) -> dict:
    """Runs the engine and returns {'report', 'items', 'files'}; nothing is charged here (the channel bills)."""
    lim = limits or SAFE_LIMITS
    inp = dict(inp or {})
    for k, mx in lim.items():
        if inp.get(k) is not None:
            inp[k] = min(int(inp[k]), mx)
    inp["adsIntelligence"] = False
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    items: list[dict] = []
    files: dict = {}

    async def kv_get(k):
        p = _key_path(k)
        return json.loads(p.read_text()) if p.exists() else None

    async def kv_set(k, v):
        _key_path(k).write_text(json.dumps(v))

    async def push(batch, event):
        items.extend(batch)
        return len(batch)

    async def save(key, content, ctype):
        files[key] = content
        return None
    http = Http(per_host=2)
    try:
        report = await run(inp, Context(http=http, kv_get=kv_get, kv_set=kv_set, push=push, save_file=save, search=search,
                                        log=lambda m: None))
    finally:
        await http.close()
    return {"report": report, "items": items, "files": files}
