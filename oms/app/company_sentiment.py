"""Retrospective, publication-day analysis of public headlines."""
import os
import re
from collections import defaultdict
from pathlib import Path

from .market_tone import load, predict


def mention(title, symbol, name):
    alias = re.split(r"\s+(?:inc|incorporated|corp|corporation|plc|ltd|class|company|co|limited)\b", name, flags=re.I)[0].strip(" ,.")
    for part in re.split(r"\b(?:but|while|whereas|however)\b|;|,\s+and\s+", title, flags=re.I):
        ticker = re.search(r"(?<![\w.-])" + re.escape(symbol) + r"(?!\w)", part)
        if (ticker and (len(symbol) >= 3 or part[:ticker.start()].endswith("$"))) or (
                len(alias) >= 3 and alias.upper() != symbol and
                re.search(r"\b" + re.escape(alias) + r"\b", part, re.I)):
            return part.strip(" ,")
    return None


def history(points, stories, now):
    """Compare signals through the previous UTC day with subsequent close-to-close moves."""
    daily = defaultdict(list)
    for story in stories:
        if story.get("company_score") is not None and story["published"] <= now:
            daily[int(story["published"] // 86400)].append(story)
    rows = []
    for i, (t, price) in enumerate(points):
        day = int(t // 86400)
        start = int(points[i-1][0] // 86400) if i else day - 1
        scores = [v for d, values in daily.items() if start <= d < day for v in values]
        if not scores:
            continue
        move = None
        if price and i+1 < len(points) and points[i+1][0] // 86400 < now // 86400:
            move = 100 * (points[i+1][1] / price - 1)
        rows.append(dict(time=t, count=len(scores), score=sum(s["company_score"] for s in scores)/len(scores),
                         evidence=[s["item_id"] for s in scores], move=move))
    return rows


def analyze(snapshot):
    symbol = snapshot["symbol"]
    quote = snapshot["quote"] or {}
    name = quote.get("name") or symbol
    stories = (snapshot["stories"] or []) + (snapshot.get("archive") or [])
    matched = []
    issuer = "issuer:" + name.casefold()
    security = "security:" + symbol
    edges = []

    def link(kind, source, target, evidence):
        edges.append(dict(kind=kind, source=source, target=target, review="proposed",
                          evidence=evidence, seen=snapshot["fetched"]))

    for story in stories:
        clause = mention(story.get("headline", story["title"]), symbol, name)
        if clause:
            story["clause"] = clause
            matched.append(story)
            if quote:
                link("story_issuer", story["item_id"], issuer, story["url"])
    if matched and quote:
        link("issuer_security", issuer, security, name)
        link("security_listing", security, "yahoo:" + symbol, symbol)
    snapshot["relationships"] = edges
    if matched and os.getenv("FINBERT_DIR"):
        try:
            from .finbert import classify
            for story, probs in zip(matched, classify([s["clause"] for s in matched]), strict=True):
                story.update(company_score=probs[2]-probs[0], company_method="FinBERT",
                             company_label=["Negative", "Neutral", "Positive"][probs.index(max(probs))])
        except Exception:
            snapshot["finbert_unavailable"] = True
    path = os.getenv("NEWSENT_TONE_MODEL")
    for story in matched:
        if "company_score" in story:
            continue
        if story["modeled"] and "probabilities" not in story:
            story.update(company_score=story["score"], company_method=story["method"])
        elif path:
            try:
                file = Path(path)
                probs = predict(load(file, file.stat().st_mtime_ns), story["clause"])
                story.update(company_score=probs[2]-probs[0], company_method="PhraseBank",
                             company_label=["Negative", "Neutral", "Positive"][probs.index(max(probs))])
            except (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError):
                pass
    snapshot["history"] = history(quote.get("points", []), stories, snapshot["fetched"])
