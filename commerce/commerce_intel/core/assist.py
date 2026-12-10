"""Billing budget, ask-a-question mode and optional LLM narrative with the customer's own API key."""
from __future__ import annotations

import json
import re

import httpx

PRICES = {"store-analysed": 0.01, "product-quick": 0.003, "product-deep": 0.03}


class Budget:
    """Keeps total charges under the customer's own ceiling (the platform also enforces its own limit)."""

    def __init__(self, max_usd: float | None, prices: dict | None = None):
        self.max = float(max_usd) if max_usd else None
        self.prices = prices or PRICES
        self.spent = 0.0
        self.counts: dict[str, int] = {}

    def affordable(self, event: str, n: int) -> int:
        if self.max is None:
            return n
        price = self.prices.get(event, 0)
        if price <= 0:
            return n
        return max(0, min(n, int((self.max - self.spent + 1e-9) // price)))

    def add(self, event: str, n: int):
        self.spent = round(self.spent + self.prices.get(event, 0) * n, 6)
        self.counts[event] = self.counts.get(event, 0) + n

    def receipt(self) -> dict:
        return {"events": self.counts, "totalUsd": round(self.spent, 4), "ceilingUsd": self.max, "prices": self.prices}


# ---------------------------------------------------------------- ask mode
INTENTS = [
    ("best_sellers", r"(best[\s-]?sell|top sell|sells? (?:the )?most|popular|الأكثر مبيع|أفضل المنتجات|الأعلى مبيع)"),
    ("rising", r"(rising|trending|hot|momentum|growing|صاعد|رائج|ترند|يصعد)"),
    ("new_launches", r"(new|launch|latest|recent|جديد|إطلاق|أحدث)"),
    ("upcoming", r"(upcoming|leak|hidden|next launch|coming soon|قادم|تسريب|مخفي|القادم)"),
    ("suppliers", r"(supplier|source|aliexpress|where .* from|wholesale|مورد|مصدر|من أين)"),
    ("profit", r"(profit|margin|roas|cpa|break[\s-]?even|cost|ربح|هامش|تكلفة|التعادل)"),
    ("trust", r"(trust|fake|scam|legit|honest|trick|ثقة|خدع|مزيف|احتيال)"),
    ("stock", r"(stock|sold out|inventory|available|مخزون|نفاد|متوفر)"),
    ("prices", r"(price|discount|sale|cheap|سعر|خصم|تخفيض|أرخص)"),
    ("opportunities", r"(opportunit|what (?:should|to) sell|gap|niche|فرص|ماذا أبيع|ثغر)"),
    ("tech", r"(app|theme|tech|pixel|stack|تطبيق|ثيم|تقني)"),
    ("health", r"(health|dying|declin|growing|doing|صحة|يتراجع|ينمو)"),
    ("complaints", r"(complain|review|hate|problem|شكاو|مراجع|تقييم|مشاكل)"),
    ("marketing", r"(seo|marketing|ads?|advert|email|تسويق|إعلان|سيو)"),
]


def intents(q: str) -> list[str]:
    found = [k for k, rx in INTENTS if re.search(rx, q or "", re.I)]
    return found or ["best_sellers", "rising", "opportunities"]


def answer(q: str, summaries: list[dict], records: dict[str, list[dict]]) -> dict:
    """Rule-based answer built only from data gathered in this run."""
    its = intents(q)
    parts = []
    for s in summaries:
        name = s.get("storeName") or s.get("store")
        lines = []
        for it in its:
            if it == "best_sellers":
                top = (s.get("bestSellers") or {}).get("top") or []
                if top:
                    lines.append("Best sellers: " + "; ".join(f"#{t['rank']} {t['title']} ({t['priceMin']})" for t in top[:5]))
            elif it == "rising":
                hot = s.get("hotProducts") or []
                if hot:
                    lines.append("Rising: " + "; ".join(f"{h['title']} (momentum {h['score']})" for h in hot[:5]))
            elif it == "new_launches":
                nl = s.get("newHits") or []
                l30 = ((s.get("kpis") or {}).get("launches") or {}).get("createdLast30Days")
                lines.append(f"{l30} launches in 30 days" + (": new best sellers " + "; ".join(h['title'] for h in nl[:4]) if nl else ""))
            elif it == "upcoming":
                lk = (s.get("leakRadar") or {}).get("items") or []
                fl = ((s.get("forecast") or {}).get("nextLaunch") or {}).get("prediction")
                lines.append(f"Next launch expected {fl}" if fl else "No launch rhythm detected")
                if lk:
                    lines.append("Possible unreleased products: " + "; ".join(f"{x['title']} ({x['confidence']})" for x in lk[:4]))
            elif it == "suppliers":
                lines.append("Sourcing mix: " + json.dumps(s.get("sourcingMix") or {}))
            elif it == "profit":
                ue = ((s.get("unitEconomics") or {}).get("bestSellers") or [])[:3]
                for u in ue:
                    lines.append(f"{u['title']}: break-even ROAS {u.get('breakEvenRoas')}, max CPA {u.get('maxCpaToBreakEven')}")
            elif it == "trust":
                t = s.get("trust") or {}
                lines.append(f"Trust {t.get('score')}/100 ({t.get('grade')}); flags: " +
                             ", ".join(f["flag"] for f in t.get("flags") or []) if t else "Trust not computed")
            elif it == "stock":
                sd = s.get("stealableDemand") or []
                so = ((s.get("kpis") or {}).get("inventory") or {}).get("soldOutShare")
                lines.append(f"Sold-out share {so}" + ("; best sellers out of stock: " + "; ".join(d['title'] for d in sd[:4]) if sd else ""))
            elif it == "prices":
                pr = (s.get("kpis") or {}).get("promotions") or {}
                lines.append(f"{round((pr.get('discountedShare') or 0) * 100)}% discounted, median discount {pr.get('medianDiscountPct')}%")
                ch = s.get("changesSinceLastRun") or {}
                if ch:
                    lines.append("Since last run: " + ", ".join(f"{k} {v}" for k, v in ch.items()))
            elif it == "opportunities":
                op = s.get("opportunities") or []
                if op:
                    lines.append("Top opportunities: " + "; ".join(f"{o['title']} ({o['score']}/100)" for o in op[:5]))
            elif it == "tech":
                te = s.get("technology") or {}
                lines.append("Apps: " + ", ".join(a["name"] for a in te.get("apps") or []) + f"; pixels: {te.get('adPixels')}")
            elif it == "health":
                h = s.get("health") or {}
                lines.append(f"Health {h.get('score')}/100, {h.get('verdict')}")
            elif it == "complaints":
                c = s.get("complaints") or {}
                if c.get("complaintThemes"):
                    lines.append("Top complaints: " + ", ".join(f"{t['theme']} ({t['mentions']})" for t in c["complaintThemes"][:4]))
            elif it == "marketing":
                m = s.get("marketing") or {}
                lines.append(f"SEO score {m.get('seoScore')}; ad channels {m.get('adChannels')}; offers {json.dumps((m.get('offers') or {}))[:200]}")
        parts.append({"store": s.get("store"), "storeName": name, "answer": lines})
    return {"question": q, "intents": its, "answers": parts, "method": "rule-based from this run's data"}


# ------------------------------------------------------------ customer LLM
async def llm_narrative(provider: str, api_key: str, model: str, question: str, context: dict, timeout: float = 60) -> dict:
    """Optional: narrative analysis with the customer's own key (their cost, their account)."""
    prompt = ("You are an e-commerce intelligence analyst. Using only the JSON data below, write a concise, specific "
              "answer with concrete next actions. Do not invent numbers.\n\nQuestion: " + (question or
              "What should I do next based on this competitive intelligence?") + "\n\nData:\n" + json.dumps(context)[:60000])
    try:
        async with httpx.AsyncClient(timeout=timeout) as c:
            if provider == "anthropic":
                r = await c.post("https://api.anthropic.com/v1/messages",
                                 headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
                                 json={"model": model, "max_tokens": 1200, "messages": [{"role": "user", "content": prompt}]})
                data = r.json()
                text = "".join(b.get("text", "") for b in data.get("content", []) if isinstance(b, dict))
            else:
                r = await c.post("https://api.openai.com/v1/chat/completions", headers={"Authorization": f"Bearer {api_key}"},
                                 json={"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 1200})
                data = r.json()
                text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "")
        if r.status_code >= 300 or not text:
            return {"ok": False, "status": r.status_code, "error": str(data.get("error") or data)[:300]}
        return {"ok": True, "provider": provider, "model": model, "text": text}
    except (httpx.HTTPError, ValueError) as e:
        return {"ok": False, "error": type(e).__name__}
