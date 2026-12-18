"""Minimal client for Groq's chat completions API (OpenAI-compatible), over plain HTTPS.

The news reader uses it when LLM_PROVIDER=groq (the default). It needs GROQ_API_KEY
(create one at https://console.groq.com/keys); the key is sent only to api.groq.com.

  * Answers are forced into the news reader's JSON schema with strict structured
    outputs on models that support it (gpt-oss, Qwen), JSON-object mode otherwise.
  * Groq's free plan has low per-minute and per-day limits. A 429 that asks for a
    short wait is retried; a longer one pauses all Groq calls until the limit resets,
    and the news reader uses keyword scoring meanwhile. When a response says no
    requests are left for the day, the pause starts before the next 429.
"""
import json
import os
import re
import threading
import time
from typing import Any, Dict, Optional, Tuple

import requests

from .llm_errors import LLMError, LLMNotConfigured, LLMRateLimited

API_URL = "https://api.groq.com/openai/v1/chat/completions"
TIMEOUT = 60
MAX_RETRIES = 2
MAX_WAIT = 20.0                       # longest 429 wait (seconds) worth sleeping through
STRICT_PREFIXES = ("openai/gpt-oss-", "qwen/", "meta-models/")   # json_schema with strict: true
_state: Dict[str, float] = {"blocked_until": 0.0}
_lock = threading.Lock()


def api_key() -> str:
    return os.getenv("GROQ_API_KEY", "").strip()


def configured() -> bool:
    return bool(api_key())


def blocked_for() -> float:
    """Seconds until Groq calls resume after a rate limit (0 when not paused)."""
    return max(0.0, _state["blocked_until"] - time.time())


def _block(seconds: float) -> None:
    with _lock:
        _state["blocked_until"] = max(_state["blocked_until"], time.time() + seconds)


def _duration(text: Optional[str]) -> Optional[float]:
    """Groq's reset headers look like '2m59.56s', '7.66s' or '1h2m'."""
    if not text:
        return None
    parts = re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", str(text))
    if not parts:
        try:
            return float(text)
        except ValueError:
            return None
    unit = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}
    return sum(float(v) * unit[u] for v, u in parts)


def _error_text(r: requests.Response) -> str:
    try:
        err = r.json().get("error") or {}
        return f"{err.get('code') or err.get('type') or 'error'}: {err.get('message', '')}"[:300]
    except ValueError:
        return r.text[:300]


def _body(model: str, system: str, user: str, schema: Dict[str, Any], effort: str, max_tokens: int,
          strict: bool) -> Dict[str, Any]:
    if strict:
        fmt = {"type": "json_schema", "json_schema": {"name": "news_scores", "strict": True, "schema": schema}}
    else:
        system = f"{system}\n\nAnswer with one JSON object that matches this JSON schema:\n{json.dumps(schema)}"
        fmt = {"type": "json_object"}
    body: Dict[str, Any] = {"model": model, "max_completion_tokens": max_tokens, "response_format": fmt,
                            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    m = model.lower()
    if m.startswith("openai/gpt-oss-"):
        body["include_reasoning"] = False          # reasoning still happens; only the answer comes back
        if effort in ("low", "medium", "high"):
            body["reasoning_effort"] = effort
    elif m.startswith("qwen/"):
        body["reasoning_format"] = "hidden"
        if effort in ("none", "low", "medium", "high"):
            body["reasoning_effort"] = effort
    return body


def _post(body: Dict[str, Any], key: str) -> requests.Response:
    delay = 2.0
    for attempt in range(MAX_RETRIES + 1):
        wait = blocked_for()
        if wait > 0:
            raise LLMRateLimited(f"Groq rate limit reached; calls resume in {wait / 60:.0f} min")
        try:
            r = requests.post(API_URL, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                              data=json.dumps(body), timeout=TIMEOUT)
        except requests.RequestException as e:
            if attempt == MAX_RETRIES:
                raise LLMError(f"network error: {type(e).__name__}") from None
            time.sleep(delay)
            delay *= 2
            continue
        if r.status_code == 429:
            wait = _duration(r.headers.get("retry-after")) or 60.0
            if wait <= MAX_WAIT and attempt < MAX_RETRIES:
                time.sleep(wait)
                continue
            _block(wait)
            raise LLMRateLimited(f"Groq rate limit reached; calls resume in {max(1.0, wait / 60):.0f} min")
        if r.status_code in (500, 502, 503, 504) and attempt < MAX_RETRIES:
            time.sleep(delay)
            delay *= 2
            continue
        if r.status_code == 200 and str(r.headers.get("x-ratelimit-remaining-requests", "")).strip() == "0":
            _block(_duration(r.headers.get("x-ratelimit-reset-requests")) or 60.0)   # daily requests used up
        return r
    raise LLMError("unreachable")


def _format_unsupported(r: requests.Response) -> bool:
    t = r.text.lower()
    return ("response_format" in t or "json_schema" in t) and ("support" in t or "invalid" in t)


def structured(model: str, system: str, user: str, schema: Dict[str, Any], effort: str = "low",
               max_tokens: int = 4000) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """One request whose answer must match `schema`. Returns (parsed JSON, usage)."""
    key = api_key()
    if not key:
        raise LLMNotConfigured("No Groq API key: set GROQ_API_KEY in .env (free at console.groq.com/keys).")
    strict = model.lower().startswith(STRICT_PREFIXES)
    r = _post(_body(model, system, user, schema, effort, max_tokens, strict), key)
    if r.status_code == 400 and strict and _format_unsupported(r):
        r = _post(_body(model, system, user, schema, effort, max_tokens, False), key)   # model without schema mode
    if r.status_code == 401:
        raise LLMNotConfigured(f"Groq rejected the API key ({_error_text(r)}).")
    if r.status_code != 200:
        raise LLMError(f"Groq API HTTP {r.status_code}: {_error_text(r)}")
    data = r.json()
    choice = (data.get("choices") or [{}])[0]
    if choice.get("finish_reason") == "length":
        raise LLMError("Groq's answer was cut off (length); try fewer items.")
    text = (choice.get("message") or {}).get("content") or ""
    try:
        parsed = json.loads(text)
    except ValueError:
        raise LLMError("Groq returned text that is not valid JSON.") from None
    u = data.get("usage") or {}
    return parsed, {"input_tokens": u.get("prompt_tokens"), "output_tokens": u.get("completion_tokens")}
