"""Default news provider: official NSE filings, insider trades and Yahoo Finance headlines.

Filings come straight from the company via the exchange, so material ones
(orders, buybacks, defaults, auditor exits...) count 1.5x a headline, as do
open-market trades by promoters, directors and KMP (app/news/insider.py). All are
recency-weighted with a 3-day half-life. Non-Indian stocks get headlines only.
"""
import time
from datetime import datetime, timezone
from typing import List

from . import filings, insider
from .base import NewsItem, NewsProvider, NewsSentiment, label_for
from .headlines import fetch_headlines, score_headline

HALF_LIFE_DAYS = 3.0


def _weight(ts, now: float) -> float:
    age = max(0.0, (now - ts) / 86400) if ts else 7.0
    return 0.5 ** (age / HALF_LIFE_DAYS)


def _iso(ts) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat() if ts else None


class OfficialNewsProvider(NewsProvider):
    name = "NSE filings + headlines"

    def analyze(self, symbol: str, company: str) -> NewsSentiment:
        now = time.time()
        items: List[NewsItem] = []
        num = den = 0.0
        scored = material = 0
        errors = []
        try:
            fl = filings.for_stock(symbol, company)
        except Exception as e:
            fl, errors = [], errors + [f"filings: {e}"]
        for f in fl:
            s = float(f["sentiment"])
            w = _weight(f.get("ts"), now) * (1.5 if f["material"] else 1.0)
            if s:
                num, den = num + w * s, den + w
                scored += 1
                material += f["material"]
            items.append(NewsItem(title=f"{f['subject']}: {f['text']}" if f.get("subject") else f["text"],
                                  publisher="NSE filing", link=f["link"], published=_iso(f.get("ts")),
                                  sentiment=round(s, 3), label=label_for(s), reason=f["reason"]))
        try:
            ins = insider.as_news(symbol)
        except Exception as e:
            ins, errors = [], errors + [f"insider trades: {e}"]
        for x in ins:
            s = float(x["sentiment"])
            ts = x.get("providerPublishTime")
            if s:
                w = _weight(ts, now) * 1.5
                num, den = num + w * s, den + w
                scored += 1
                material += 1
            items.append(NewsItem(title=x["title"], publisher=x["publisher"], link=x["link"], published=_iso(ts),
                                  sentiment=round(s, 3), label=label_for(s), reason=x["reason"]))
        try:
            heads = fetch_headlines(symbol, company)
        except Exception as e:
            heads, errors = [], errors + [f"headlines: {e}"]
        for n in heads:
            s, why = score_headline(n.get("title", ""))
            ts = n.get("providerPublishTime")
            if s:
                w = _weight(ts, now)
                num, den = num + w * s, den + w
                scored += 1
            items.append(NewsItem(title=n.get("title", ""), publisher=n.get("publisher", ""),
                                  link=n.get("link", ""), published=_iso(ts), sentiment=round(s, 3),
                                  label=label_for(s), reason=why))
        if not items:
            msg = "No recent filings or headlines found."
            if errors:
                msg += " (" + "; ".join(errors) + ")"
            return NewsSentiment(provider=self.name, available=False, summary=msg)
        items.sort(key=lambda i: i.published or "", reverse=True)
        score = num / den if den else 0.0
        conf = min(0.6, 0.15 * material + 0.08 * (scored - material))
        lab = label_for(score)
        n_f = len(fl)
        summary = (f"{n_f} exchange filing{'s' if n_f != 1 else ''}, "
                   f"{len(ins)} insider filing{'s' if len(ins) != 1 else ''} ({material} material in all) and "
                   f"{len(heads)} headline{'s' if len(heads) != 1 else ''}; overall {lab}.")
        return NewsSentiment(provider=self.name, available=True, score=round(score, 3), label=lab,
                             confidence=conf, summary=summary, items=items[:25])
