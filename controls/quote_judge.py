import json
import re


STRICT = ("You are a senior USPTO examiner deciding anticipation under 35 U.S.C. 102. A limitation is DISCLOSED only if the passages, "
          "read by a person of ordinary skill at the reference's date, describe every element of it expressly or necessarily (inherently), "
          "arranged as in the claim. Similar purpose or vague wording is not enough. Use ONLY the passages given.")
ADVERSARY = ("You are litigation counsel for the patent owner. For each limitation, look for the strongest honest reason the passages do NOT "
             "disclose it (missing element, different arrangement, different meaning of a term). Then give your final, fair verdict: "
             "concede DISCLOSED only when the passages leave no reasonable doubt. Use ONLY the passages given.")
SCHEMA = ('Answer with JSON only: {"limitations":[{"id":"<id>","verdict":"disclosed|partial|absent","passage":"<P-label>",'
          '"quote":"<exact words copied from that passage, max 40 words>","why":"<one sentence>"}],"overall":"<one sentence>"}')


def prompt(lims, cand):
    lines = [f"Reference: {cand['pn']} — {cand.get('title', '')} (date {cand.get('date')})", "", "Claim limitations and the reference's passages:"]
    for lim, ps in zip(lims, cand["passages"]):
        lines.append(f"\n[{lim['id']}] {lim['text']}")
        for j, p in enumerate(ps):
            lines.append(f"  P{lim['id']}.{j + 1} ({p.get('loc')}): {p['text']}")
    return "\n".join(lines) + "\n\n" + SCHEMA


def parse(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    raw = m.group(0)
    for fix in (raw, re.sub(r",\s*([}\]])", r"\1", raw)):
        try:
            return json.loads(fix)
        except ValueError:
            continue
    return None


def _norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def check(lims, cand, out):
    """Keep a disclosed verdict only when the quote matches the cited passage."""
    res = {}
    for v in (out or {}).get("limitations", []):
        res[str(v.get("id"))] = v
    rows = []
    for lim, ps in zip(lims, cand["passages"]):
        v = res.get(str(lim["id"]), {})
        verdict = str(v.get("verdict", "absent")).lower()
        q = _norm(v.get("quote"))
        cited = next((p for i, p in enumerate(ps, 1) if v.get("passage") == f"P{lim['id']}.{i}"), None)
        found = cited is not None and len(q.split()) >= 3 and f" {q} " in f" {_norm(cited['text'])} "
        if verdict == "disclosed" and not found:
            verdict = "unsupported"
        rows.append({"id": lim["id"], "verdict": verdict, "quote_ok": found, "quote": (v.get("quote") or "")[:300], "why": (v.get("why") or "")[:300]})
    return rows


def label(runs, lims):
    """runs: list of per-judge row lists. A limitation holds if every judge says disclosed with a verified quote."""
    body = [i for i, lim in enumerate(lims) if not lim.get("pre")]
    if not runs or not body:
        return "WEAK", []
    held = [all(r[i]["verdict"] == "disclosed" for r in runs) for i in range(len(lims))]
    gaps = [lims[i]["id"] for i in body if not held[i]]
    return ("VERIFIED" if not gaps else "NEAR" if len(gaps) == 1 else "WEAK"), gaps


def jobs_from(data, k=6, combos=3):
    """Candidates worth judging from one results/…/data.json (singles first, then refs inside the best combinations)."""
    lims = [{"id": lim["id"], "text": lim["text"], "pre": lim.get("pre", False)} for lim in data["limitations"]]
    top = data.get("top", [])
    picked = [d["pn"] for d in top[:k]]
    for c in data.get("combos", [])[:combos]:
        picked += [p for p in c["refs"] if p not in picked]
    by = {d["pn"]: d for d in top}
    cands = []
    for pn in picked:
        d = by.get(pn)
        if not d:
            continue
        ps = [(e or {}).get("alts") or ([{"loc": e["loc"], "text": e["quote"]}] if e else []) for e in d["ev"]]
        cands.append({"pn": pn, "title": d.get("title"), "date": d.get("date"), "url": d.get("url"), "passages": ps, "score": d.get("score")})
    return lims, cands


def judge(lims, cand, call, models):
    """Two judges on two models: strict examiner on models[0], adversarial counsel on models[1]."""
    runs, raw = [], []
    for system, model in ((STRICT, models[0]), (ADVERSARY, models[1])):
        out = call(system, prompt(lims, cand), model)
        if out is None:
            return None
        rows = check(lims, cand, parse(out))
        runs.append(rows)
        raw.append({"model": model, "role": "examiner" if system is STRICT else "owner-counsel", "rows": rows})
    lab, gaps = label(runs, lims)
    return {"pn": cand["pn"], "label": lab, "gaps": gaps, "judges": raw}


def combine(lims, verdicts, combos):
    """A combination holds when, limitation by limitation, some judged reference holds it for every judge."""
    by = {v["pn"]: v for v in verdicts if v}
    out = []
    for c in combos:
        vs = [by[p] for p in c["refs"] if p in by]
        if len(vs) < 2:
            continue
        held = []
        for i in range(len(lims)):
            held.append(any(all(j["rows"][i]["verdict"] == "disclosed" for j in v["judges"]) for v in vs))
        gaps = [lim["id"] for lim, h in zip(lims, held) if not h and not lim.get("pre")]
        out.append({"refs": c["refs"], "label": "VERIFIED" if not gaps else "NEAR" if len(gaps) == 1 else "WEAK", "gaps": gaps})
    return out
