"""Your holdings: Angel One demat holdings (read-only, when configured) plus
positions you enter by hand (userdata/holdings.json) for other brokers or markets."""
import threading
import time
from datetime import date
from typing import Any, Dict, List, Optional

from . import userdata
from .data import angel_one

FILE = "holdings.json"
ANGEL_TTL = 300
_lock = threading.Lock()
_angel_cache: Dict[str, Any] = {"at": 0.0, "items": [], "error": None}


def manual() -> List[Dict[str, Any]]:
    return userdata.read_json(FILE, {"items": []}).get("items", [])


def add_manual(symbol: str, qty: float, avg_price: float, name: str = "") -> List[Dict[str, Any]]:
    symbol = symbol.strip().upper()
    if qty <= 0 or avg_price <= 0:
        raise ValueError("quantity and average price must be positive")
    with userdata.locked():
        cur = [h for h in manual() if h["symbol"] != symbol]
        cur.append({"symbol": symbol, "name": name or symbol, "qty": float(qty), "avg_price": float(avg_price),
                    "added": date.today().isoformat(), "source": "manual"})
        userdata.write_json(FILE, {"items": cur})
        return cur


def remove_manual(symbol: str) -> List[Dict[str, Any]]:
    symbol = symbol.strip().upper()
    with userdata.locked():
        cur = [h for h in manual() if h["symbol"] != symbol]
        userdata.write_json(FILE, {"items": cur})
        return cur


def _angel(refresh: bool) -> Dict[str, Any]:
    if not angel_one.available():
        return {"configured": False, "items": [], "error": None, "fetched": None}
    with _lock:
        if refresh or time.time() - _angel_cache["at"] > ANGEL_TTL:
            try:
                _angel_cache.update(items=angel_one.holdings(), error=None)
            except Exception as e:   # login or network trouble: keep the last good list
                _angel_cache["error"] = str(e) or type(e).__name__
            _angel_cache["at"] = time.time()
        return {"configured": True, "items": list(_angel_cache["items"]), "error": _angel_cache["error"],
                "fetched": _angel_cache["at"]}


def holdings(refresh: bool = False) -> Dict[str, Any]:
    """{"items": [{symbol, name, qty, avg_price, source, ...}], "angel": {configured, error, fetched}}."""
    a = _angel(refresh)
    items = a["items"] + manual()
    return {"items": items, "angel": {k: a[k] for k in ("configured", "error", "fetched")}}


def symbols() -> List[str]:
    seen, out = set(), []
    for h in holdings()["items"]:
        if h["symbol"] not in seen:
            seen.add(h["symbol"])
            out.append(h["symbol"])
    return out


def position(symbol: str) -> Optional[Dict[str, Any]]:
    """Combined quantity and average price across sources for one symbol."""
    rows = [h for h in holdings()["items"] if h["symbol"] == symbol.upper()]
    if not rows:
        return None
    qty = sum(r["qty"] for r in rows)
    avg = sum(r["qty"] * r["avg_price"] for r in rows) / qty if qty else 0.0
    return {"symbol": symbol.upper(), "qty": qty, "avg_price": avg, "sources": sorted({r["source"] for r in rows})}
