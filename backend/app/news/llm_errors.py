"""Errors shared by the LLM clients (Groq and Claude)."""


class LLMError(Exception):
    """The request failed; the news reader falls back to keyword scoring."""


class LLMNotConfigured(LLMError):
    """No API key, or the key was rejected."""


class LLMRateLimited(LLMError):
    """The provider's rate limit was reached; calls pause until it resets."""
