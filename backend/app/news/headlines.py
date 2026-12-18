"""Built-in baseline: Yahoo Finance headlines scored with a finance keyword lexicon.

This is deliberately simple and is a placeholder for the LLM provider. Keyword
scoring misses sarcasm, context and magnitude, so its confidence is capped at 0.5.
"""
import re
import time
from datetime import datetime, timezone
from typing import List, Tuple

import yfinance as yf

from .base import NewsItem, NewsProvider, NewsSentiment, label_for

POSITIVE_PHRASES = [
    "beats estimates", "beat estimates", "raises guidance", "raised guidance", "price target raised",
    "record high", "all-time high", "strong demand", "buyback", "share repurchase", "upgraded to buy",
    "order win", "wins order", "bags order", "dividend hike", "record profit", "record revenue",
]
NEGATIVE_PHRASES = [
    "misses estimates", "missed estimates", "cuts guidance", "lowers guidance", "price target cut",
    "price target lowered", "downgraded to sell", "profit warning", "weak demand", "fair value cut",
    "class action", "data breach", "under investigation", "credit downgrade",
]
POSITIVE_WORDS = {
    "beat", "beats", "surge", "surges", "soar", "soars", "jump", "jumps", "rally", "rallies", "gain", "gains",
    "upgrade", "upgrades", "upgraded", "outperform", "outperforms", "record", "growth", "grows", "profit",
    "profits", "strong", "stronger", "bullish", "expands", "expansion", "approval", "approved", "wins", "win",
    "partnership", "acquire", "acquires", "rebound", "rebounds", "boost", "boosts", "optimistic", "upbeat",
    "accelerates", "breakthrough", "higher", "rises", "rise", "climbs", "positive", "robust",
}
NEGATIVE_WORDS = {
    "miss", "misses", "plunge", "plunges", "slump", "slumps", "fall", "falls", "drop", "drops", "decline",
    "declines", "downgrade", "downgrades", "downgraded", "underperform", "loss", "losses", "weak", "weaker",
    "bearish", "lawsuit", "probe", "fraud", "investigation", "recall", "layoffs", "layoff", "cut", "cuts",
    "default", "bankruptcy", "slowdown", "warning", "warns", "crash", "tumble", "tumbles", "sinks", "sink",
    "lower", "concern", "concerns", "risk", "risks", "penalty", "fine", "fined", "resigns", "scandal",
    "peak", "headwinds", "negative", "volatile", "selloff", "sell-off",
}
NEGATIONS = {"not", "no", "never", "without", "fails", "failed", "fail"}

_WORD = re.compile(r"[a-z][a-z\-']*")


def score_headline(text: str) -> Tuple[float, str]:
    t = text.lower()
    pos = [p for p in POSITIVE_PHRASES if p in t]
    neg = [p for p in NEGATIVE_PHRASES if p in t]
    for p in pos + neg:
        t = t.replace(p, " ")
    words = _WORD.findall(t)
    p_n, n_n = len(pos) * 2, len(neg) * 2
    hits = pos + neg
    for i, w in enumerate(words):
        flip = i > 0 and words[i - 1] in NEGATIONS
        if w in POSITIVE_WORDS:
            n_n, p_n = (n_n + 1, p_n) if flip else (n_n, p_n + 1)
            hits.append(("not " if flip else "") + w)
        elif w in NEGATIVE_WORDS:
            p_n, n_n = (p_n + 1, n_n) if flip else (p_n, n_n + 1)
            hits.append(("not " if flip else "") + w)
    if p_n + n_n == 0:
        return 0.0, ""
    return (p_n - n_n) / (p_n + n_n), ", ".join(hits[:6])


_SUFFIXES = re.compile(
    r"\b(limited|ltd|inc|incorporated|corp|corporation|plc|co|company|holdings|group|s\.?a|n\.?v|ag|se)\.?\s*$",
    re.IGNORECASE)


def clean_company(name: str) -> str:
    name = (name or "").replace(",", " ").strip()
    for _ in range(2):  # "Foo Holdings Ltd" -> "Foo"
        name = _SUFFIXES.sub("", name).strip()
    return name


def fetch_headlines(symbol: str, company: str, limit: int = 15) -> List[dict]:
    """Recent headlines that name the company or ticker, or are tagged with only a few tickers incl. this one."""
    base = symbol.split(".")[0].upper()
    name = clean_company(company)
    query = name if name and name.upper() != symbol.upper() else base
    raw = yf.Search(query, max_results=1, news_count=limit).news or []
    if not raw and query != base:
        raw = yf.Search(base, max_results=1, news_count=limit).news or []
    key_word = next((w for w in re.split(r"\W+", name) if len(w) > 2), base).lower()
    out = []
    for n in raw:
        title = (n.get("title") or "").lower()
        related = {r.split(".")[0].upper() for r in (n.get("relatedTickers") or [])}
        tagged = base in related and len(related) <= 3
        if tagged or key_word in title or re.search(rf"\b{re.escape(base.lower())}\b", title):
            out.append(n)
    return out


class HeadlineLexiconProvider(NewsProvider):
    name = "headlines (keyword baseline)"

    def analyze(self, symbol: str, company: str) -> NewsSentiment:
        try:
            raw = fetch_headlines(symbol, company)
        except Exception as e:  # network / Yahoo hiccup must not break the analysis
            return NewsSentiment(provider=self.name, available=False, summary=f"News fetch failed: {e}")
        if not raw:
            return NewsSentiment(provider=self.name, available=False, summary="No recent headlines found.")

        now = time.time()
        items, num, den, scored = [], 0.0, 0.0, 0
        for n in raw:
            s, why = score_headline(n.get("title", ""))
            ts = n.get("providerPublishTime")
            age_days = max(0.0, (now - ts) / 86400) if ts else 7.0
            w = 0.5 ** (age_days / 3.0)  # half-life of 3 days
            num += w * s
            den += w
            scored += s != 0
            items.append(NewsItem(
                title=n.get("title", ""), publisher=n.get("publisher", ""), link=n.get("link", ""),
                published=datetime.fromtimestamp(ts, tz=timezone.utc).isoformat() if ts else None,
                sentiment=round(s, 3), label=label_for(s), reason=why))
        score = num / den if den else 0.0
        conf = min(0.5, 0.1 * scored)
        lab = label_for(score)
        return NewsSentiment(
            provider=self.name, available=True, score=round(score, 3), label=lab, confidence=conf,
            summary=f"{len(items)} recent headlines, {scored} with sentiment keywords; overall {lab}.",
            items=items)
