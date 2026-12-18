"""Which LLM reads the news: Groq (default) or Claude, chosen with LLM_PROVIDER."""
from typing import Any, Dict, Tuple

from .. import config
from . import claude_client, groq_client
from .llm_errors import LLMError, LLMNotConfigured, LLMRateLimited   # noqa: F401  (re-exported)

PROVIDERS = {
    "groq": {"label": "Groq", "model": "openai/gpt-oss-120b", "key": "GROQ_API_KEY",
             "where": "free at https://console.groq.com/keys"},
    "claude": {"label": "Claude", "model": "claude-opus-5-5", "key": "ANTHROPIC_API_KEY",
               "where": "from https://console.anthropic.com, or run `ant auth login`"},
}


def provider() -> str:
    p = (config.LLM_PROVIDER or "groq").strip().lower()
    return p if p in PROVIDERS else "groq"


def label() -> str:
    return PROVIDERS[provider()]["label"]


def model() -> str:
    return config.LLM_MODEL or PROVIDERS[provider()]["model"]


def key_name() -> str:
    return PROVIDERS[provider()]["key"]


def configured() -> bool:
    return groq_client.configured() if provider() == "groq" else claude_client.configured()


def missing_key_text() -> str:
    p = PROVIDERS[provider()]
    return f"No {p['label']} API key: set {p['key']} in .env ({p['where']})."


def rate_limited_for() -> float:
    return groq_client.blocked_for() if provider() == "groq" else 0.0


def structured(system: str, user: str, schema: Dict[str, Any], n_items: int) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Ask the configured LLM for JSON matching `schema` about `n_items` news items."""
    if provider() == "groq":
        # Groq's free plan counts tokens per minute, so the answer budget stays small.
        return groq_client.structured(model(), system, user, schema, effort=config.LLM_EFFORT,
                                      max_tokens=min(6000, 1000 + 150 * n_items))
    return claude_client.structured(model(), system, user, schema, effort=config.LLM_EFFORT,
                                    max_tokens=min(16000, 2000 + 300 * n_items))
