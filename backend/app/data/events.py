"""Upcoming company events that can move a price regardless of the chart.

Currently: the next quarterly results (earnings) date, from Yahoo Finance's
calendar. Technical signals say nothing about how results will land, so the
engine warns and caps confidence when results fall inside the trade horizon.
Cached on disk for 12 hours per symbol.
"""
import json
import threading
import time
from datetime import date, datetime
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd
import yfinance as yf

from .. import config

TTL = 12 * 3600
_lock = threading.Lock()


def _cache_path():
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return config.CACHE_DIR / "events.json"


def _read_cache() -> Dict[str, Any]:
    try:
        return json.loads(_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _to_date(v: Any) -> Optional[date]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return pd.Timestamp(v).date()
    except Exception:
        return None


def _fetch(symbol: str) -> Dict[str, Any]:
    cal = yf.Ticker(symbol).calendar or {}
    dates = cal.get("Earnings Date") if isinstance(cal, dict) else None
    if dates is None:
        return {"results_date": None}
    if not isinstance(dates, (list, tuple)):
        dates = [dates]
    ds = sorted(d for d in (_to_date(x) for x in dates) if d)
    if not ds:
        return {"results_date": None}
    return {"results_date": ds[0].isoformat(),
            "results_window": [ds[0].isoformat(), ds[-1].isoformat()] if len(ds) > 1 else None}


def next_results(symbol: str) -> Optional[Dict[str, Any]]:
    """{"results_date": "YYYY-MM-DD" | None, ...} or None if the lookup failed."""
    sym = symbol.upper()
    with _lock:
        cache = _read_cache()
        hit = cache.get(sym)
        if hit and time.time() - hit.get("fetched", 0) < TTL:
            return hit
    try:
        data = {**_fetch(sym), "fetched": time.time(), "source": "Yahoo Finance calendar"}
    except Exception:
        return hit  # stale is better than nothing
    with _lock:
        cache = _read_cache()
        cache[sym] = data
        tmp = _cache_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(cache), encoding="utf-8")
        tmp.replace(_cache_path())
    return data


def business_days_until(day: str, today: Optional[date] = None) -> int:
    today = today or date.today()
    target = date.fromisoformat(day)
    return int(np.busday_count(today, target)) if target >= today else -int(np.busday_count(target, today))


def guard(symbol: str, horizon_days: int, as_of: Optional[date] = None) -> Optional[Dict[str, Any]]:
    """Results-date info for the response; `within_horizon` true when results land inside the trade."""
    info = next_results(symbol)
    if not info or not info.get("results_date"):
        return None
    days = business_days_until(info["results_date"], as_of)
    if days < 0:
        return None
    return {"results_date": info["results_date"], "results_window": info.get("results_window"),
            "business_days": days, "within_horizon": days <= horizon_days, "source": info.get("source")}
