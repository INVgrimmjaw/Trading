"""Company fundamentals from Yahoo Finance, turned into a few plain flags.

Used as a guard, not a score: a BUY on a company that is losing money, shrinking
or heavily indebted gets a warning and its confidence capped at Medium. Free
fundamentals history is too short to backtest this over 2014-2024, so the rule is
NOT validated; each verdict's fundamentals quality is stored in the journal so its
effect can be measured on your own predictions over time.

Cached per symbol for 24 hours in backend/.cache/fundamentals.json.
"""
import json
import math
import threading
import time
from typing import Any, Dict, List, Optional

import yfinance as yf

from .. import config

CACHE_FILE = config.CACHE_DIR / "fundamentals.json"
TTL = 24 * 3600
_lock = threading.Lock()
_mem: Dict[str, Any] = {"data": None}
FINANCIAL_SECTORS = ("financial services", "financial", "banks", "insurance")


def _f(v: Any) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else x


def _load() -> Dict[str, Any]:
    if _mem["data"] is None:
        try:
            _mem["data"] = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _mem["data"] = {}
    return _mem["data"]


def _save() -> None:
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(_mem["data"]), encoding="utf-8")
    tmp.replace(CACHE_FILE)


def _row(df, names: List[str]) -> Optional[List[float]]:
    for n in names:
        if df is not None and n in getattr(df, "index", []):
            return [_f(v) for v in df.loc[n].tolist()]
    return None


def fetch(symbol: str) -> Dict[str, Any]:
    """Raw numbers from Yahoo (network)."""
    t = yf.Ticker(symbol)
    info = t.info or {}
    out: Dict[str, Any] = {
        "sector": info.get("sector"), "industry": info.get("industry"),
        "pe": _f(info.get("trailingPE")), "forward_pe": _f(info.get("forwardPE")), "pb": _f(info.get("priceToBook")),
        "debt_to_equity": _f(info.get("debtToEquity")),          # percent, as Yahoo reports it
        "roe": _f(info.get("returnOnEquity")), "profit_margin": _f(info.get("profitMargins")),
        "revenue_growth": _f(info.get("revenueGrowth")), "earnings_growth": _f(info.get("earningsQuarterlyGrowth")),
        "market_cap": _f(info.get("marketCap")), "dividend_yield": _f(info.get("dividendYield")),
    }
    try:
        q = t.quarterly_income_stmt
    except Exception:
        q = None
    ni = _row(q, ["Net Income", "Net Income Common Stockholders"])
    if ni:
        last4 = [x for x in ni[:4] if x is not None]
        out["ttm_net_income"] = sum(last4) if len(last4) == 4 else None
        out["quarters"] = [str(c)[:10] for c in list(q.columns)[:5]]
        out["net_income_q"] = ni[:5]
    return out


def get(symbol: str) -> Optional[Dict[str, Any]]:
    """Cached fundamentals plus flags, or None when nothing is available."""
    if not config.FUNDAMENTALS or symbol.startswith("^"):
        return None
    with _lock:
        hit = _load().get(symbol)
    if hit and time.time() - hit.get("t", 0) < TTL:
        raw = hit["raw"]
    else:
        try:
            raw = fetch(symbol)
        except Exception:
            raw = hit["raw"] if hit else None
        if raw is None:
            return None
        with _lock:
            _load()[symbol] = {"t": time.time(), "raw": raw}
            try:
                _save()
            except OSError:
                pass
    if not any(raw.get(k) is not None for k in ("pe", "roe", "profit_margin", "ttm_net_income", "revenue_growth")):
        return None
    return {**raw, **assess(raw)}


def assess(f: Dict[str, Any]) -> Dict[str, Any]:
    """Flags: red (a real problem), amber (worth knowing), green (a strength). Quality: weak / ok / strong."""
    flags: List[Dict[str, str]] = []
    fin = (f.get("sector") or "").lower() in FINANCIAL_SECTORS

    def add(level: str, key: str, text: str) -> None:
        flags.append({"level": level, "key": key, "text": text})

    ttm = f.get("ttm_net_income")
    margin = f.get("profit_margin")
    if (ttm is not None and ttm < 0) or (ttm is None and margin is not None and margin < 0):
        add("red", "losses", "Loss-making over the last four quarters")
    eg = f.get("earnings_growth")
    if eg is not None and eg <= -0.25:
        add("red", "profit_falling", f"Latest quarter's profit down {abs(eg) * 100:.0f}% on a year ago")
    elif eg is not None and eg <= -0.10:
        add("amber", "profit_falling", f"Latest quarter's profit down {abs(eg) * 100:.0f}% on a year ago")
    rg = f.get("revenue_growth")
    if rg is not None and rg <= -0.10:
        add("amber", "revenue_falling", f"Revenue down {abs(rg) * 100:.0f}% on a year ago")
    de = f.get("debt_to_equity")
    if de is not None and not fin:
        if de >= 200:
            add("red", "high_debt", f"High debt: {de / 100:.1f}x equity")
        elif de >= 100:
            add("amber", "high_debt", f"Debt {de / 100:.1f}x equity")
    pe = f.get("pe")
    if pe is not None and pe >= 80:
        add("amber", "expensive", f"Very expensive: P/E {pe:.0f}")
    roe = f.get("roe")
    if roe is not None and roe >= 0.15 and (eg is None or eg > 0) and (rg is None or rg > 0):
        add("green", "quality", f"ROE {roe * 100:.0f}% with growing sales and profit")
    reds = sum(1 for x in flags if x["level"] == "red")
    greens = sum(1 for x in flags if x["level"] == "green")
    quality = "weak" if reds >= 1 else ("strong" if greens and not any(x["level"] == "amber" for x in flags) else "ok")
    return {"flags": flags, "quality": quality}
