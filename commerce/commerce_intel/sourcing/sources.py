"""Source Actors for China sourcing (run in the customer's own Apify account) and their normalizers.

Every source becomes the same offer dict:
  {source, offerId, title, titleEn, url, image, images, currency, priceMin, priceMax, tiers:[{minQty, price}], moq,
   sold, sold30d, repeatRate, stock, weightKg, rating, certifications, supplier:{name, id, type, isFactory,
   isSuperFactory, verifiedManufacturer, years, location, country, score}, sourceCompliance}"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from ..platforms.marketplace import num

IMAGE_1688 = "crawleast/1688-image-search-scraper"
KEYWORD_1688 = "zen-studio/1688-wholesale-scraper"
ALIBABA = "zen-studio/alibaba-scraper"
TAOBAO = "zen-studio/taobao-search-scraper"
ALL = ("1688-image", "1688", "alibaba", "taobao")
MARKET = {"US": "US", "GB": "UK", "UK": "UK", "AU": "AU"}


def _first(d, *keys):
    for k in keys:
        cur = d
        for part in k.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if cur not in (None, "", [], {}):
            return cur
    return None


def _tiers(raw, qty_keys=("minQuantity", "quantityMin", "min"), price_key="price") -> list[dict]:
    out = []
    for t in raw or []:
        if isinstance(t, dict):
            q, p = next((num(t.get(k)) for k in qty_keys if t.get(k) is not None), None), num(t.get(price_key))
            if p:
                out.append({"minQty": int(q or 1), "price": round(p, 4)})
    return sorted(out, key=lambda t: t["minQty"])


def _years(founded=None, years=None) -> int | None:
    if years is not None and num(years) is not None:
        return int(num(years))
    y = num(founded)
    if y and 1950 < y <= datetime.now(timezone.utc).year:
        return datetime.now(timezone.utc).year - int(y)
    return None


def _offer(source, oid, title, url, **kw) -> dict:
    base = {"source": source, "offerId": str(oid), "title": title, "titleEn": None, "url": url, "image": None, "images": [],
            "currency": "CNY", "priceMin": None, "priceMax": None, "tiers": [], "moq": None, "sold": None, "sold30d": None,
            "repeatRate": None, "stock": None, "weightKg": None, "rating": None, "certifications": [], "supplier": {},
            "sourceCompliance": None}
    base.update({k: v for k, v in kw.items() if v is not None})
    if not base["image"] and base["images"]:
        base["image"] = base["images"][0]
    if base["priceMin"] is None and base["tiers"]:
        base["priceMin"] = min(t["price"] for t in base["tiers"])
    return base


def _rate(v):
    n = num(v)
    return None if n is None else round(n / 100 if n > 1 else n, 3)


# ------------------------------------------------------------------ inputs
def input_1688_image(images: list[str], per: int, opts: dict) -> dict:
    return {"imageUrls": images[:20], "maxImages": min(20, len(images)), "maxResultsPerImage": max(1, min(20, per)),
            "enrichDetails": bool(opts.get("detailedOffers", True)),
            "targetMarket": MARKET.get((opts.get("destinations") or ["US"])[0], "global"), "maxTotalChargeUsd": float(opts.get("sourceMaxUsd") or 1.0)}


def input_1688(keyword: str, per: int, opts: dict) -> dict:
    return {"keywords": [keyword], "maxResults": per, "sortBy": "bestSelling", "includeSupplierIntelligence": True}


def input_alibaba(keyword: str, per: int, opts: dict) -> dict:
    dest = (opts.get("destinations") or ["US"])[0]
    return {"keywords": [keyword], "maxResults": per, "resultType": "products",
            "shipToCountry": "GB" if dest == "UK" else ("DE" if dest == "EU" else dest)}


def input_taobao(keyword: str, per: int, opts: dict) -> dict:
    return {"keyword": keyword, "maxItems": max(10, per), "sort": "sales", "enrichWithDetails": False}


# ------------------------------------------------------------------ normalizers
def norm_1688_image(rows: list[dict]) -> list[dict]:
    """The dataset holds one block per query image with matches in `results`; enriched runs may repeat a block (keep the last)."""
    blocks: dict[str, list] = {}
    for r in rows:
        blk = r.get("imageResult") if isinstance(r.get("imageResult"), dict) else r
        res = blk.get("results") or blk.get("matches")
        if isinstance(res, list):
            blocks[str(blk.get("imageUrl") or blk.get("image") or blk.get("index") or len(blocks))] = res
        elif r.get("offerId"):
            blocks.setdefault("_flat", []).append(r)
    out = []
    for res in blocks.values():
        for x in res:
            if not isinstance(x, dict) or not x.get("offerId"):
                continue
            sup = x.get("supplier") if isinstance(x.get("supplier"), dict) else {}
            price = x.get("price") if isinstance(x.get("price"), dict) else {}
            scores = sup.get("scores") if isinstance(sup.get("scores"), dict) else {}
            imgs = [i for i in (x.get("images") or []) if isinstance(i, str)] if isinstance(x.get("images"), list) else []
            card = str(sup.get("cardType") or "").lower()
            out.append(_offer("1688", x["offerId"], x.get("titleCn") or x.get("title"), x.get("detailUrl") or
                              f"https://detail.1688.com/offer/{x['offerId']}.html", via="image",
                              titleEn=x.get("titleEn"), image=x.get("imageUrl") or (imgs[0] if imgs else None), images=imgs,
                              priceMin=num(price.get("min")) or num(x.get("priceYuan")),
                              priceMax=num(price.get("max")), tiers=_tiers(x.get("quantityPrices")), moq=num(x.get("moq")),
                              sold30d=num(x.get("bookedCount")), repeatRate=_rate(x.get("supplierRepeatRate3m") or scores.get("repeatRate3m")),
                              stock=num((x.get("stock") or {}).get("total")) if isinstance(x.get("stock"), dict) else None,
                              weightKg=num(x.get("weightKg")), sourceCompliance=x.get("compliance"),
                              similarityRank=x.get("similarityRank"), dropshipPrice=num(x.get("consignPriceYuan")),
                              supplier={"name": sup.get("companyName") or sup.get("name"), "type": sup.get("sellerType") or card or None,
                                        "isFactory": sup.get("isFactory") or (card == "factory") or None,
                                        "isSuperFactory": sup.get("isSuperFactory") or x.get("isSuperFactory"),
                                        "inspected": sup.get("isFactoryInspected") or None,
                                        "years": _years(years=sup.get("years") or sup.get("yearsOnPlatform")),
                                        "location": x.get("city"), "country": "CN", "score": scores.get("service")}))
    return out


def norm_1688(rows: list[dict]) -> list[dict]:
    out = []
    for x in rows:
        if not x.get("offerId"):
            continue
        sup = x.get("supplier") if isinstance(x.get("supplier"), dict) else {}
        flags = sup.get("flags") if isinstance(sup.get("flags"), dict) else {}
        price = x.get("price") if isinstance(x.get("price"), dict) else {}
        out.append(_offer("1688", x["offerId"], x.get("title"), x.get("detailUrl") or f"https://detail.1688.com/offer/{x['offerId']}.html",
                          images=[i for i in (x.get("images") or []) if isinstance(i, str)], priceMin=num(price.get("min")),
                          priceMax=num(price.get("max")), tiers=_tiers(x.get("quantityPrices")), moq=num(x.get("minOrderQuantity")),
                          sold=num(x.get("saledCount")), sold30d=num(x.get("orderCount")),
                          repeatRate=_rate(x.get("offerRepurchaseRate") or x.get("repurchaseRate")),
                          rating=num(_first(x, "reviewSummary.rating")),
                          supplier={"name": sup.get("companyName"), "id": sup.get("memberId") or sup.get("loginId"),
                                    "type": sup.get("bizType") or sup.get("sellerType"), "isFactory": flags.get("isFactory"),
                                    "isSuperFactory": flags.get("isSuperFactory"), "years": _years(founded=sup.get("foundedYear")),
                                    "location": " ".join(p for p in (x.get("province"), x.get("city")) if p) or sup.get("address"),
                                    "country": "CN"}))
    return out


def _range(s):
    vals = [float(v) for v in re.findall(r"\d+(?:\.\d+)?", str(s or "").replace(",", ""))]
    return (min(vals), max(vals)) if vals else (None, None)


def norm_alibaba(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        p = r.get("product") if isinstance(r.get("product"), dict) else r
        if not p.get("productId"):
            continue
        det = r.get("detail") if isinstance(r.get("detail"), dict) else {}
        sup = r.get("supplier") if isinstance(r.get("supplier"), dict) else {}
        seller = det.get("seller") if isinstance(det.get("seller"), dict) else {}
        lo, hi = _range(p.get("price"))
        scores = p.get("scores") if isinstance(p.get("scores"), dict) else {}
        btype = str(seller.get("businessType") or "")
        out.append(_offer("alibaba", p["productId"], p.get("title"), p.get("url"), titleEn=p.get("title"),
                          images=[i for i in (p.get("images") or []) if isinstance(i, str)], currency=det.get("currency") or "USD",
                          priceMin=lo, priceMax=hi, tiers=_tiers(det.get("ladderPrices")), moq=num(det.get("moq") or p.get("moq")),
                          sold=num(_first(seller, "tradeHalfYear.ordCnt6m")), repeatRate=_rate(seller.get("reorderRate")),
                          rating=num(scores.get("review")), certifications=p.get("certifications") or det.get("certifications") or [],
                          supplier={"name": sup.get("name") or seller.get("name"), "id": sup.get("companyId") or seller.get("companyId"),
                                    "type": btype or None, "isFactory": "manufactur" in btype.lower() or None,
                                    "verifiedManufacturer": bool(seller.get("verifiedManufacturers")) or None,
                                    "years": _years(years=sup.get("goldSupplierYears") or seller.get("joinYears")),
                                    "location": sup.get("city"), "country": sup.get("country"), "score": num(sup.get("serviceScore"))}))
    return out


def norm_taobao(rows: list[dict]) -> list[dict]:
    out = []
    for x in rows:
        if not x.get("itemId"):
            continue
        shop = x.get("shop") if isinstance(x.get("shop"), dict) else {}
        pics = [i for i in ([x.get("mainPictureUrl")] + (x.get("pictures") or [])) if isinstance(i, str)]
        out.append(_offer("taobao", x["itemId"], x.get("titleOriginal") or x.get("title"), x.get("url"), titleEn=x.get("titleEn"),
                          images=pics, currency=x.get("priceCurrency") or "CNY", priceMin=num(x.get("couponPrice") or x.get("price")),
                          moq=1, sold=num(x.get("totalSold") or x.get("sales") or x.get("salesSignal")),
                          rating=num(x.get("sellerGoodrat")),
                          supplier={"name": shop.get("shopName"), "id": shop.get("shopId"), "type": "Tmall" if x.get("isTmall") else "Taobao",
                                    "location": x.get("location"), "country": "CN"}))
    return out
