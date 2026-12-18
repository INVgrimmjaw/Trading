"""Pooled signal edges and score scale learned across a basket of stocks (app/calibrate.py).

Out-of-sample tests showed the pooled (all-markets) edges beat both per-market
edges and per-stock estimates, so scoring always uses the "global" prior. The
track record is reported for the stock's own market when available.
"""
import json
import os
from typing import Any, Dict, List, Optional

PRIORS_PATH = os.path.join(os.path.dirname(__file__), "priors.json")
_cache: Dict[str, Any] = {}


def market_for(symbol: str) -> str:
    s = symbol.upper()
    if s.endswith((".NS", ".BO")):
        return "india"
    if "." not in s and not s.startswith("^"):
        return "us"
    return "global"


def load() -> Optional[Dict[str, Any]]:
    """priors.json, re-read automatically when a calibration run replaces the file."""
    try:
        mtime = os.path.getmtime(PRIORS_PATH)
    except OSError:
        mtime = None
    if "data" not in _cache or _cache.get("mtime") != mtime:
        try:
            with open(PRIORS_PATH, "r", encoding="utf-8") as f:
                _cache["data"] = json.load(f)
        except (OSError, ValueError):
            _cache["data"] = None
        _cache["mtime"] = mtime
    return _cache["data"]


def edges(horizon_key: str) -> Optional[Dict[str, Any]]:
    """{sid: {bull: {edge, n, hit_rate}, bear: {...}}} or None if not calibrated."""
    data = load()
    return data.get("priors", {}).get(horizon_key, {}).get("global") if data else None


def scale(horizon_key: str) -> Optional[List[float]]:
    data = load()
    return data.get("scale", {}).get(horizon_key) if data else None


def meta() -> Optional[Dict[str, Any]]:
    data = load()
    return data.get("meta") if data else None


def track_record(symbol: str, horizon_key: str) -> Optional[Dict[str, Any]]:
    data = load()
    if not data:
        return None
    by_h = data.get("track_record", {}).get(horizon_key, {})
    m = market_for(symbol)
    rec = by_h.get(m) or by_h.get("global")
    if rec is not None:
        rec = {**rec, "market": m if m in by_h else "global"}
    return rec


def regime_scoring(horizon_key: str) -> Optional[Dict[str, Any]]:
    """How the regime-vs-global choice was made for this horizon (AUCs, adopted or not)."""
    m = meta() or {}
    return (m.get("regime_scoring") or {}).get(horizon_key)


def regime_edges(horizon_key: str) -> Optional[Dict[str, Any]]:
    """{regime: {sid: {bull: {edge, n}, bear: {...}}}} when calibration adopted per-regime edges, else None."""
    data = load()
    sel = regime_scoring(horizon_key)
    if not data or not sel or not sel.get("adopted"):
        return None
    return data.get("priors", {}).get(horizon_key, {}).get("regime")


def plan(horizon_key: str) -> Optional[Dict[str, Any]]:
    """Calibrated trade-plan rules and their record: {params, default_params, train, oos, default_oos, grid}."""
    data = load()
    return (data.get("plan") or {}).get(horizon_key) if data else None
