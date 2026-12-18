"""News sentiment interface. Implement NewsProvider to plug in any news source or LLM."""
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class NewsItem:
    title: str
    publisher: str = ""
    link: str = ""
    published: Optional[str] = None  # ISO-8601
    sentiment: float = 0.0           # -1 (very bearish) .. +1 (very bullish)
    label: str = "neutral"           # bullish | bearish | neutral
    reason: str = ""                 # why this score (keywords matched, or the LLM's rationale)


@dataclass
class NewsSentiment:
    provider: str
    available: bool
    score: float = 0.0        # -1 .. +1, recency-weighted across items
    label: str = "neutral"
    confidence: float = 0.0   # 0 .. 1; scales news weight in the final score
    summary: str = ""
    items: List[NewsItem] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def label_for(score: float, threshold: float = 0.15) -> str:
    return "bullish" if score > threshold else ("bearish" if score < -threshold else "neutral")


class NewsProvider(ABC):
    name = "base"

    @abstractmethod
    def analyze(self, symbol: str, company: str) -> NewsSentiment:
        """Return the news sentiment for one stock. Must not raise for 'no news'."""
