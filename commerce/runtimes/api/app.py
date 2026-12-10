"""HTTP API for RapidAPI or any API marketplace. Run: uvicorn runtimes.api.app:app --host 0.0.0.0 --port 8080
Billing is done by the marketplace (plans / per-request); this server only enforces size limits."""
from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from commerce_intel import __version__
from commerce_intel.runtime.local import analyze

app = FastAPI(title="Shopify Spy API", version=__version__,
              description="Shopify competitor intelligence from public storefront data: best sellers, rising products, "
                          "leak radar, supplier radar, profit maths, trust score, forecasts, complaints, alerts.")


class AnalyzeRequest(BaseModel):
    platform: str = Field("shopify", description="Store platform: shopify | woocommerce (marketplaces run on Apify only)")
    stores: list[str] = Field(default_factory=list, description="Store domains or URLs")
    myStore: str | None = Field(None, description="Your own store, for gaps and price positioning")
    productUrls: list[str] = Field(default_factory=list)
    collectionUrls: list[str] = Field(default_factory=list)
    level: str = Field("smart", description="quick | deep | smart")
    productsPerStore: int = Field(20, ge=1, le=50)
    deepProducts: int = Field(6, ge=0, le=50)
    question: str | None = None
    economics: dict[str, float] | None = None
    productCosts: dict[str, float] | None = None
    alertTemplates: list[str] = Field(default_factory=list)
    alertRules: list[str] = Field(default_factory=list)
    webhookUrl: str | None = None


@app.get("/v1/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "version": __version__}


@app.post("/v1/analyze")
async def analyze_endpoint(req: AnalyzeRequest, x_rapidapi_proxy_secret: str | None = Header(default=None)) -> dict[str, Any]:
    import os
    secret = os.environ.get("RAPIDAPI_PROXY_SECRET")
    if secret and x_rapidapi_proxy_secret != secret:
        raise HTTPException(status_code=403, detail="requests must come through the API marketplace")
    if not (req.stores or req.productUrls or req.collectionUrls or req.myStore):
        raise HTTPException(status_code=422, detail="give at least one store, product URL or collection URL")
    out = await analyze(req.model_dump())
    return {"report": out["report"], "items": out["items"], "agentSummary": out["files"].get("AGENT_SUMMARY")}
