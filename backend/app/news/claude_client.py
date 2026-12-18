"""Minimal client for the Anthropic Messages API (Claude), over plain HTTPS.

The official `anthropic` SDK is the normal choice, but on this machine Windows
Application Control blocks one of its compiled dependencies, so the app talks
to the documented REST endpoint with `requests` instead.

Credentials, first match wins:
  1. ANTHROPIC_API_KEY            (sent as x-api-key)
  2. ANTHROPIC_AUTH_TOKEN         (sent as a Bearer token)
  3. `ant auth login` profile     (short-lived token from `ant auth print-credentials --access-token`)
The key never leaves this module except in the request header to api.anthropic.com.
"""
import json
import os
import shutil
import subprocess
import time
from typing import Any, Dict, Optional, Tuple

import requests

from .llm_errors import LLMError, LLMNotConfigured   # noqa: F401  (re-exported for callers)

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2026-10-21"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
RETRY_STATUS = {429, 500, 502, 503, 504, 529}
MAX_RETRIES = 2
TIMEOUT = 120
_ant_token: Dict[str, Any] = {"value": None, "at": 0.0}


def _ant_access_token() -> Optional[str]:
    """Token from the `ant` CLI's login profile, cached for 10 minutes."""
    if _ant_token["value"] and time.time() - _ant_token["at"] < 600:
        return _ant_token["value"]
    exe = shutil.which("ant")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "auth", "print-credentials", "--access-token"], capture_output=True, text=True,
                           timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    tok = r.stdout.strip() if r.returncode == 0 else ""
    if not tok or " " in tok:
        return None
    _ant_token.update(value=tok, at=time.time())
    return tok


def credentials() -> Tuple[Optional[str], Optional[str]]:
    """(header name, value) or (None, None)."""
    key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if key:
        return "x-api-key", key
    tok = os.getenv("ANTHROPIC_AUTH_TOKEN", "").strip()
    if tok:
        return "Authorization", f"Bearer {tok}"
    tok = _ant_access_token()
    if tok:
        return "Authorization", f"Bearer {tok}"
    return None, None


def configured() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY", "").strip() or os.getenv("ANTHROPIC_AUTH_TOKEN", "").strip()
                or shutil.which("ant"))


def _post(body: Dict[str, Any], header: str, value: str, betas: Optional[str]) -> requests.Response:
    headers = {"content-type": "application/json", "anthropic-version": API_VERSION, header: value}
    if betas:
        headers["anthropic-beta"] = betas
    delay = 2.0
    for attempt in range(MAX_RETRIES + 1):
        try:
            r = requests.post(API_URL, headers=headers, data=json.dumps(body), timeout=TIMEOUT)
        except requests.RequestException as e:
            if attempt == MAX_RETRIES:
                raise LLMError(f"network error: {type(e).__name__}") from None
            time.sleep(delay)
            delay *= 2
            continue
        if r.status_code in RETRY_STATUS and attempt < MAX_RETRIES:
            try:
                wait = float(r.headers.get("retry-after") or delay)
            except ValueError:
                wait = delay
            time.sleep(min(wait, 30))
            delay *= 2
            continue
        return r
    raise LLMError("unreachable")


def _error_text(r: requests.Response) -> str:
    try:
        err = r.json().get("error") or {}
        return f"{err.get('type', 'error')}: {err.get('message', '')}"[:300]
    except ValueError:
        return r.text[:300]


def structured(model: str, system: str, user: str, schema: Dict[str, Any], effort: str = "low",
               max_tokens: int = 8000) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """One request whose answer must match `schema` (structured outputs). Returns (parsed JSON, usage).

    Refused requests are re-run on a fallback model by the API itself (server-side fallbacks)."""
    header, value = credentials()
    if not header:
        raise LLMNotConfigured("No Claude credentials: set ANTHROPIC_API_KEY in .env (or run `ant auth login`).")
    body = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": user}],
        "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        "fallbacks": "default",
    }
    r = _post(body, header, value, FALLBACK_BETA)
    if r.status_code == 400 and "fallback" in r.text.lower():
        body.pop("fallbacks")   # model or account without server-side fallbacks
        r = _post(body, header, value, None)
    if r.status_code == 401:
        raise LLMNotConfigured(f"Claude rejected the credentials ({_error_text(r)}).")
    if r.status_code != 200:
        raise LLMError(f"Claude API HTTP {r.status_code}: {_error_text(r)}")
    data = r.json()
    stop = data.get("stop_reason")
    if stop == "refusal":
        cat = (data.get("stop_details") or {}).get("category")
        raise LLMError(f"Claude declined this request (category: {cat}).")
    if stop == "max_tokens":
        raise LLMError("Claude's answer was cut off (max_tokens); try fewer items.")
    text = next((b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text"), "")
    try:
        parsed = json.loads(text)
    except ValueError:
        raise LLMError("Claude returned text that is not valid JSON.") from None
    return parsed, data.get("usage") or {}
