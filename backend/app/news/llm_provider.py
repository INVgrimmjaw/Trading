"""Plug-in point for your LLM news analysis.

To use it:
  1. Implement `score_with_llm` below (call your model, return one dict per item).
  2. Start the server with NEWS_PROVIDER=llm.

The rest of the app needs nothing else: the score you return is blended into
the final verdict with weight NEWS_WEIGHT x confidence, and the headlines and
rationales appear in the News panel.

Suggested prompt shape for each headline (or for a batch of them):
  "You are an equity analyst. For stock {symbol} ({company}), rate how this news
   affects the share price over the next {horizon} trading days, from -1 (very
   bearish) to +1 (very bullish), and give a one-sentence reason. Reply as JSON:
   {"sentiment": float, "reason": str}"
Ask the model to rate impact on the stock, not the tone of the text: "company
cuts 10% of staff" reads negative but is often taken as bullish for margins.
"""
import time
from datetime import datetime, timezone
from typing import Any, Dict, List

from .base import NewsItem, NewsProvider, NewsSentiment, label_for
from .filings import as_headlines, for_stock
from .headlines import fetch_headlines


class LLMNewsProvider(NewsProvider):
    name = "llm"

    def score_with_llm(self, symbol: str, company: str, headlines: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Return [{"sentiment": float -1..1, "reason": str}, ...], one per headline, same order.

        `headlines` items have: title, publisher, link, providerPublishTime (unix seconds).
        For Indian stocks the list starts with official NSE filings (publisher "NSE filing",
        kind "filing"; title is "SUBJECT: description"), followed by Yahoo headlines.
        You can also ignore them and fetch your own news here.
        """
        raise NotImplementedError("LLM news provider is not implemented yet. See app/news/llm_provider.py.")

    def overall_confidence(self, n_items: int) -> float:
        """How much to trust the aggregate. Raise this once you trust your model."""
        return min(0.9, 0.15 * n_items)

    def analyze(self, symbol: str, company: str) -> NewsSentiment:
        try:
            try:
                official = as_headlines(for_stock(symbol, company))
            except Exception:
                official = []
            raw = official + fetch_headlines(symbol, company)
            if not raw:
                return NewsSentiment(provider=self.name, available=False, summary="No recent headlines found.")
            scored = self.score_with_llm(symbol, company, raw)
        except NotImplementedError as e:
            return NewsSentiment(provider=self.name, available=False, summary=str(e))
        except Exception as e:
            return NewsSentiment(provider=self.name, available=False, summary=f"LLM news analysis failed: {e}")

        now = time.time()
        items, num, den = [], 0.0, 0.0
        for n, s in zip(raw, scored):
            val = max(-1.0, min(1.0, float(s.get("sentiment", 0.0))))
            ts = n.get("providerPublishTime")
            w = 0.5 ** ((max(0.0, now - ts) / 86400 if ts else 7.0) / 3.0)
            num, den = num + w * val, den + w
            items.append(NewsItem(
                title=n.get("title", ""), publisher=n.get("publisher", ""), link=n.get("link", ""),
                published=datetime.fromtimestamp(ts, tz=timezone.utc).isoformat() if ts else None,
                sentiment=round(val, 3), label=label_for(val), reason=s.get("reason", "")))
        score = num / den if den else 0.0
        return NewsSentiment(provider=self.name, available=True, score=round(score, 3), label=label_for(score),
                             confidence=self.overall_confidence(len(items)),
                             summary=f"{len(items)} headlines scored by LLM.", items=items)
