from .. import config
from .base import NewsItem, NewsProvider, NewsSentiment


class _NoNews(NewsProvider):
    name = "none"

    def analyze(self, symbol: str, company: str) -> NewsSentiment:
        return NewsSentiment(provider=self.name, available=False, summary="News analysis is turned off.")


def get_provider() -> NewsProvider:
    key = config.NEWS_PROVIDER.lower()
    if key == "llm":
        from .llm_provider import LLMNewsProvider
        return LLMNewsProvider()
    if key == "none":
        return _NoNews()
    if key == "headlines":
        from .headlines import HeadlineLexiconProvider
        return HeadlineLexiconProvider()
    from .official import OfficialNewsProvider
    return OfficialNewsProvider()


__all__ = ["NewsItem", "NewsProvider", "NewsSentiment", "get_provider"]
