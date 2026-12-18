"""Stop-loss orders on Angel One as GTT ("good till triggered") rules.

Off unless ANGEL_ORDERS=1 in .env. Safety rules, enforced here and not only in the UI:
  * SELL only, for a stock in your Angel One demat holdings, quantity at most what you hold
  * trigger below the last traded price (it is a stop, not a sale at market)
  * limit price at or below the trigger (default 1% below, so a fast fall can still fill)
  * a preview is created first; placing needs that preview's id plus confirm=true,
    within 5 minutes, and is never retried on a network error (it could double-place)
  * every preview, order and cancellation is logged to userdata/orders.jsonl
    (order details only; no credentials)

API (Angel One SmartAPI, same session as prices and holdings):
  POST /rest/secure/angelbroking/gtt/v1/createRule   {tradingsymbol, symboltoken, exchange,
       producttype, transactiontype, price, qty, disclosedqty, triggerprice, timeperiod}
  POST /rest/secure/angelbroking/gtt/v1/ruleList     {status: [...], page, count}
  POST /rest/secure/angelbroking/gtt/v1/cancelRule   {id, symboltoken, exchange}
The official Python SDK sends create/modify/cancel under a "/gtt-service" prefix,
and some users report only the unprefixed path works; the other path is tried
only when the first answers "no route", which means nothing was placed.
"""
import hashlib
import math
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

import requests

from .. import config, userdata
from . import angel_one

CREATE = "/rest/secure/angelbroking/gtt/v1/createRule"
CANCEL = "/rest/secure/angelbroking/gtt/v1/cancelRule"
LIST = "/rest/secure/angelbroking/gtt/v1/ruleList"
ALT_PREFIX = "/gtt-service"
TICK = 0.05
PREVIEW_TTL = 300
DEFAULT_LIMIT_GAP = 0.01
LOG = "orders.jsonl"
_previews: Dict[str, Dict[str, Any]] = {}
_plock = threading.Lock()


class OrderError(Exception):
    pass


def enabled() -> bool:
    return bool(config.ANGEL_ORDERS and angel_one.available())


def status() -> Dict[str, Any]:
    return {"enabled": enabled(), "switch": config.ANGEL_ORDERS, "angel_configured": angel_one.available()}


def _tick_down(x: float) -> float:
    return round(math.floor(x / TICK + 1e-9) * TICK, 2)


def _log(kind: str, data: Dict[str, Any]) -> None:
    userdata.append_jsonl(LOG, [{"time": datetime.now().isoformat(timespec="seconds"), "kind": kind, **data}])


def _once(path: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """One authenticated request, no retry except a re-login when the session token was rejected
    (the request was not processed then)."""
    with angel_one._state.lock:
        angel_one._ensure_session()
        try:
            return angel_one._post(path, body)
        except angel_one.AngelError as e:
            if e.code in angel_one.TOKEN_ERRORS:
                angel_one._state.jwt = None
                angel_one._login()
                return angel_one._post(path, body)
            raise
        except requests.RequestException as e:
            raise OrderError(f"network error ({type(e).__name__}); check Angel One before trying again, "
                             f"the order may or may not have been placed") from None


def _gtt(path: str, body: Dict[str, Any]) -> Dict[str, Any]:
    try:
        return _once(path, body)
    except angel_one.AngelError as e:
        if "no route" in str(e).lower() or e.code == "HTTP404":
            return _once(ALT_PREFIX + path, body)
        raise


def _holding(symbol: str) -> Dict[str, Any]:
    for h in angel_one.holdings():
        if h["symbol"].upper() == symbol.upper():
            return h
    raise OrderError(f"{symbol} is not in your Angel One holdings")


def preview(symbol: str, trigger: float, limit: Optional[float] = None, qty: Optional[float] = None) -> Dict[str, Any]:
    """Validate and describe a stop-loss GTT. Nothing is sent to the broker."""
    if not enabled():
        raise OrderError("Orders are switched off. Set ANGEL_ORDERS=1 in .env (and Angel One credentials).")
    h = _holding(symbol)
    held = int(h["qty"])
    qty = int(qty or held)
    if not 0 < qty <= held:
        raise OrderError(f"quantity must be between 1 and your holding of {held}")
    ltp = h.get("ltp")
    trig = _tick_down(float(trigger))
    if trig <= 0:
        raise OrderError("trigger price must be positive")
    if ltp and trig >= ltp:
        raise OrderError(f"trigger {trig:.2f} must be below the last price {ltp:.2f} for a stop-loss")
    lim = _tick_down(float(limit) if limit else trig * (1 - DEFAULT_LIMIT_GAP))
    if lim > trig:
        raise OrderError("limit price must be at or below the trigger")
    found = angel_one.lookup(symbol)
    if not found:
        raise OrderError(f"could not find {symbol} in Angel One's instrument list")
    exchange, token, tsym = found
    order = {"tradingsymbol": tsym, "symboltoken": str(token), "exchange": exchange, "producttype": "DELIVERY",
             "transactiontype": "SELL", "price": lim, "qty": qty, "disclosedqty": qty, "triggerprice": trig,
             "timeperiod": 365}
    pid = hashlib.sha1(f"{order}{time.time()}".encode()).hexdigest()[:12]
    text = (f"SELL {qty} {tsym} on {exchange} if the price falls to {trig:.2f} (limit {lim:.2f}). "
            f"Valid for 365 days unless triggered or cancelled. Last price {ltp:.2f}." if ltp else
            f"SELL {qty} {tsym} on {exchange} if the price falls to {trig:.2f} (limit {lim:.2f}).")
    with _plock:
        _previews[pid] = {"order": order, "symbol": symbol.upper(), "expires": time.time() + PREVIEW_TTL}
    _log("preview", {"symbol": symbol.upper(), "order": order})
    return {"preview_id": pid, "order": order, "text": text, "holding_qty": held, "ltp": ltp,
            "expires_in": PREVIEW_TTL}


def place(preview_id: str, confirm: bool) -> Dict[str, Any]:
    if not confirm:
        raise OrderError("not confirmed")
    if not enabled():
        raise OrderError("Orders are switched off.")
    with _plock:
        p = _previews.pop(preview_id, None)
    if not p or p["expires"] < time.time():
        raise OrderError("this preview expired or was already used; create a new one")
    h = _holding(p["symbol"])             # re-check: holding may have changed since the preview
    if p["order"]["qty"] > int(h["qty"]):
        raise OrderError("you now hold fewer shares than the preview; create a new one")
    data = _gtt(CREATE, p["order"])
    rule_id = (data.get("data") or {}).get("id")
    _log("placed", {"symbol": p["symbol"], "order": p["order"], "rule_id": rule_id})
    return {"rule_id": rule_id, "order": p["order"], "message": data.get("message")}


def rules(status_list: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    if not enabled():
        return []
    data = _once(LIST, {"status": status_list or ["NEW", "ACTIVE", "SENTTOEXCHANGE"], "page": 1, "count": 50})
    return data.get("data") or []


def cancel(rule_id: str, symbol: str) -> Dict[str, Any]:
    if not enabled():
        raise OrderError("Orders are switched off.")
    found = angel_one.lookup(symbol)
    if not found:
        raise OrderError(f"could not find {symbol} in Angel One's instrument list")
    exchange, token, _ = found
    data = _gtt(CANCEL, {"id": str(rule_id), "symboltoken": str(token), "exchange": exchange})
    _log("cancelled", {"symbol": symbol.upper(), "rule_id": rule_id})
    return {"cancelled": rule_id, "message": data.get("message")}
